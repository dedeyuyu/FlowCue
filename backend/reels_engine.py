# -*- coding: utf-8 -*-
"""
Zero-PyQt6 VideoKit Batch Reels Host Engine & Multi-Workspace Merged Scanner
for FlowCue v3.0 (Milestone 3).

Responsibilities:
  1. Resolve installed VideoKit runtime (`%LOCALAPPDATA%\\FlowCue\\runtime\\videokit`)
     and `services/reels_electron_bootstrap.js`.
  2. Read real `%APPDATA%\\videokit\\videokit-presets\\local-storage-presets.json`
     subtitle & overlay presets + maintain dual backup (`%APPDATA%\\FlowCue\\reels-presets-backup`)
     and 14-day rolling daily snapshots.
  3. Scan ALL configured `project_workspaces` for merged videos + `.srt` + `处理片段清单.json`
     (`merged_words`, `duration`) and enrich with `reels_card_helper.build_reels_card_overlays`.
  4. Spawn and control the native VideoKit Electron process over authenticated loopback HTTP
     (`X-FlowCue-Ctrl-Token`), with Win32 HWND docking/popout and UDP click-to-focus support.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any

import requests

from models.project_model import ProjectModel
from models.storage_manager import StorageManager
from services.ffmpeg_helper import FFmpegHelper
from services.reels_card_helper import build_reels_card_overlays

_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_REELS_PREF_KEY = "v3_batch_reels_tasks"


def _pick_free_port(preferred: int = 0) -> int:
    if preferred > 0:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", preferred))
                return preferred
        except OSError:
            pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def resolve_videokit_root() -> str:
    env_root = str(os.environ.get("VIDEOKIT_ROOT") or "").strip()
    if env_root and os.path.isfile(os.path.join(env_root, "src", "index.html")):
        return env_root
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    roaming_app = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    candidates = [
        os.path.join(local_app, "FlowCue", "runtime", "videokit"),
        os.path.join(local_app, "FlowCue", "runtime", "videokit", "videokit"),
        os.path.join(local_app, "FlowCue", "runtime", "FlowCue-VideoKit-Runtime-win64"),
        os.path.join(local_app, "FlowCue", "videokit"),
        os.path.join(roaming_app, "FlowCue", "runtime", "videokit"),
    ]
    for c in candidates:
        if os.path.isfile(os.path.join(c, "src", "index.html")):
            return c
    return os.path.join(local_app, "FlowCue", "runtime", "videokit")


def resolve_videokit_electron_exe(vk_root: str) -> str:
    if not vk_root:
        return ""
    cand = os.path.join(vk_root, "node_modules", "electron", "dist", "electron.exe")
    return cand if os.path.isfile(cand) else ""


def resolve_bootstrap_js() -> str:
    candidates: list[str] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            candidates.append(os.path.join(meipass, "services", "reels_electron_bootstrap.js"))
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        candidates.append(os.path.join(exe_dir, "_internal", "services", "reels_electron_bootstrap.js"))
        candidates.append(os.path.join(exe_dir, "services", "reels_electron_bootstrap.js"))
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.append(os.path.join(repo_root, "services", "reels_electron_bootstrap.js"))
    for c in candidates:
        if os.path.isfile(c):
            return c
    return candidates[0] if candidates else ""


def get_preset_paths(appdata_override: str | Path | None = None) -> dict[str, str]:
    appdata = (
        Path(appdata_override)
        if appdata_override is not None
        else Path(os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming"))
    )
    primary_dir = appdata / "videokit" / "videokit-presets"
    backup_dir = appdata / "FlowCue" / "reels-presets-backup"
    snapshots_dir = backup_dir / "snapshots"
    templates_dir = appdata / "videokit" / "videokit-templates"
    return {
        "primary_dir": str(primary_dir),
        "primary_file": str(primary_dir / "local-storage-presets.json"),
        "backup_dir": str(backup_dir),
        "backup_file": str(backup_dir / "local-storage-presets.json"),
        "snapshots_dir": str(snapshots_dir),
        "templates_dir": str(templates_dir),
    }


def _extract_entries_dict(raw_obj: Any) -> dict[str, Any]:
    if not isinstance(raw_obj, dict):
        return {}
    if isinstance(raw_obj.get("values"), dict):
        return dict(raw_obj["values"])
    if isinstance(raw_obj.get("entries"), dict):
        return dict(raw_obj["entries"])
    return dict(raw_obj)


def _safe_parse_json_maybe(val: Any) -> Any:
    if isinstance(val, str):
        s = val.strip()
        if s.startswith("{") or s.startswith("["):
            try:
                return json.loads(s)
            except Exception:
                return val
    return val


def read_real_videokit_presets(appdata_override: str | Path | None = None) -> dict[str, Any]:
    paths = get_preset_paths(appdata_override)
    p_file = Path(paths["primary_file"])
    b_file = Path(paths["backup_file"])
    primary_exists = p_file.is_file()
    backup_exists = b_file.is_file()

    target = p_file if primary_exists else (b_file if backup_exists else None)
    entries: dict[str, Any] = {}
    if target is not None:
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            entries = _extract_entries_dict(raw)
        except Exception:
            entries = {}

    subtitle_presets: list[str] = []
    overlay_presets: list[str] = []

    def _add_sub(name: Any) -> None:
        nm = str(name or "").strip()
        if nm and nm not in subtitle_presets:
            subtitle_presets.append(nm)

    def _add_ov(name: Any) -> None:
        nm = str(name or "").strip()
        if nm and nm not in overlay_presets:
            overlay_presets.append(nm)

    sub_obj = _safe_parse_json_maybe(entries.get("reels_subtitle_presets"))
    if isinstance(sub_obj, dict):
        presets_map = sub_obj.get("presets")
        if isinstance(presets_map, dict):
            for k in presets_map.keys():
                _add_sub(k)
        elif isinstance(presets_map, list):
            for it in presets_map:
                _add_sub(it.get("name") if isinstance(it, dict) else it)
        def_name = sub_obj.get("default")
        if isinstance(def_name, str):
            _add_sub(def_name)

    style_obj = _safe_parse_json_maybe(entries.get("reels_style_presets"))
    if isinstance(style_obj, dict):
        for k in style_obj.keys():
            _add_sub(k)
    elif isinstance(style_obj, list):
        for it in style_obj:
            _add_sub(it.get("name") if isinstance(it, dict) else it)

    for ok in ("reels_overlay_presets", "reels_overlay_group_presets"):
        ov_obj = _safe_parse_json_maybe(entries.get(ok))
        if isinstance(ov_obj, dict):
            for k in ov_obj.keys():
                _add_ov(k)
        elif isinstance(ov_obj, list):
            for it in ov_obj:
                _add_ov(it.get("name") if isinstance(it, dict) else it)

    return {
        "subtitle_presets": subtitle_presets,
        "overlay_presets": overlay_presets,
        "raw_keys_count": len(entries),
        "primary_exists": primary_exists,
        "backup_exists": backup_exists,
        "paths": paths,
    }


def backup_presets_with_snapshots(
    retention_days: int = 14,
    appdata_override: str | Path | None = None,
    today_str: str | None = None,
) -> dict[str, Any]:
    paths = get_preset_paths(appdata_override)
    p_file = Path(paths["primary_file"])
    b_file = Path(paths["backup_file"])
    snap_dir = Path(paths["snapshots_dir"])
    p_file.parent.mkdir(parents=True, exist_ok=True)
    b_file.parent.mkdir(parents=True, exist_ok=True)
    snap_dir.mkdir(parents=True, exist_ok=True)

    synced_action = "none"

    def _is_valid_json(fp: Path) -> bool:
        try:
            json.loads(fp.read_text(encoding="utf-8"))
            return True
        except Exception:
            return False

    p_ok = p_file.is_file() and _is_valid_json(p_file)
    b_ok = b_file.is_file() and _is_valid_json(b_file)
    source: Path | None = None

    if p_ok and not b_ok:
        shutil.copy2(str(p_file), str(b_file))
        synced_action = "primary_to_backup"
        source = p_file
    elif b_ok and not p_ok:
        shutil.copy2(str(b_file), str(p_file))
        synced_action = "backup_to_primary"
        source = b_file
    elif p_ok and b_ok:
        pm, ps = p_file.stat().st_mtime, p_file.stat().st_size
        bm, bs = b_file.stat().st_mtime, b_file.stat().st_size
        if pm >= bm and ps >= int(bs * 0.5):
            shutil.copy2(str(p_file), str(b_file))
            synced_action = "primary_to_backup"
            source = p_file
        elif bm > pm and bs > ps:
            shutil.copy2(str(b_file), str(p_file))
            synced_action = "backup_to_primary"
            source = b_file
        else:
            source = p_file

    snapshot_created = ""
    if source is not None and source.is_file():
        stamp = today_str or datetime.now().strftime("%Y-%m-%d")
        snap_file = snap_dir / f"presets-{stamp}.json"
        shutil.copy2(str(source), str(snap_file))
        snapshot_created = str(snap_file)

    # Prune snapshots older than retention_days
    cutoff = datetime.now() - timedelta(days=max(1, int(retention_days)))
    pruned = 0
    snapshots: list[dict[str, Any]] = []
    for f in sorted(snap_dir.glob("presets-*.json"), reverse=True):
        try:
            date_part = f.stem.replace("presets-", "")
            dt = datetime.strptime(date_part, "%Y-%m-%d")
            if dt < cutoff:
                f.unlink(missing_ok=True)
                pruned += 1
                continue
        except ValueError:
            pass
        try:
            st = f.stat()
            snapshots.append({"name": f.name, "path": str(f), "size_bytes": st.st_size, "mtime": st.st_mtime})
        except OSError:
            pass

    return {
        "ok": True,
        "synced_action": synced_action,
        "snapshot_created": snapshot_created,
        "pruned_count": pruned,
        "snapshots": snapshots,
        "paths": paths,
    }


def scan_merged_projects(ctx: Any) -> list[dict[str, Any]]:
    """Scans ALL configured project_workspaces for merged MP4 + SRT + 处理片段清单.json."""
    cm = ctx.config_manager
    cm.load()
    title_cards_dir = str(getattr(cm, "reels_title_cards_dir", "") or "").strip()
    phone_cards_dir = str(getattr(cm, "reels_phone_cards_dir", "") or "").strip()

    raw_ws = list(getattr(cm, "project_workspaces", None) or getattr(cm, "workspaces", None) or [])
    active_bp = ctx.resolve_active_workspace_base_path()
    active_ws_id = str(getattr(cm, "active_workspace_id", "") or "")

    workspaces: list[dict[str, str]] = []
    seen_bp: set[str] = set()
    if active_bp and os.path.isdir(active_bp):
        matched_w = next(
            (w for w in raw_ws if isinstance(w, dict) and str(w.get("base_path") or w.get("path") or "").strip() and os.path.normcase(os.path.abspath(str(w.get("base_path") or w.get("path")))) == os.path.normcase(os.path.abspath(active_bp))),
            None,
        )
        workspaces.append({
            "id": str((matched_w or {}).get("id") or active_ws_id or "ws_default"),
            "name": str((matched_w or {}).get("name") or Path(active_bp).name or "默认工作区"),
            "base_path": active_bp,
        })
        seen_bp.add(os.path.normcase(os.path.abspath(active_bp)))

    for idx_w, w in enumerate(raw_ws):
        if not isinstance(w, dict):
            continue
        wbp = str(w.get("base_path") or w.get("path") or "").strip()
        if not wbp or not os.path.isdir(wbp):
            continue
        norm = os.path.normcase(os.path.abspath(wbp))
        if norm in seen_bp:
            continue
        seen_bp.add(norm)
        workspaces.append({
            "id": str(w.get("id") or f"ws_{idx_w}"),
            "name": str(w.get("name") or Path(wbp).name or f"工作区{idx_w + 1}"),
            "base_path": wbp,
        })

    multi_ws = len(workspaces) > 1
    found: list[dict[str, Any]] = []
    seen_projects: set[str] = set()

    for ws in workspaces:
        sm = StorageManager(ctx.data_dir, initial_base_path=ws["base_path"], persist_global=False)
        tag = ws["name"] if multi_ws else "项目"
        for p in sm.list_projects():
            p_path = str(p.get("path") or "") if isinstance(p, dict) else str(p)
            if not p_path or not os.path.isdir(p_path):
                continue
            norm_p = os.path.normcase(os.path.abspath(p_path))
            if norm_p in seen_projects:
                continue
            seen_projects.add(norm_p)
            merged_dir = os.path.join(p_path, "merged_output")
            if not os.path.isdir(merged_dir):
                continue

            pm_obj = None
            try:
                pm_obj = ProjectModel(Path(p_path))
            except Exception:
                pm_obj = None
            title = str((p.get("id") if isinstance(p, dict) else "") or os.path.basename(p_path))

            try:
                files = sorted(os.listdir(merged_dir))
            except OSError:
                continue

            for fname in files:
                if not fname.lower().endswith(".mp4"):
                    continue
                v_path = os.path.join(merged_dir, fname)
                if not os.path.isfile(v_path):
                    continue
                base_stem = os.path.splitext(fname)[0]
                srt_path = os.path.join(merged_dir, f"{base_stem}.srt")
                if not os.path.isfile(srt_path):
                    continue
                proj_name = base_stem.replace("_成片", "")
                cand_manifests = [
                    os.path.join(merged_dir, "_工程", "处理片段", "处理片段清单.json"),
                    os.path.join(merged_dir, f"{base_stem}-工程", "处理片段", "处理片段清单.json"),
                    os.path.join(merged_dir, f"{proj_name}-工程", "处理片段", "处理片段清单.json"),
                ]
                manifest_path = next((cm_p for cm_p in cand_manifests if os.path.isfile(cm_p)), "")
                segments: list[dict[str, Any]] = []
                merged_words: list[dict[str, Any]] = []
                duration = 0.0
                if manifest_path:
                    try:
                        m_data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
                        duration = float(m_data.get("total_duration") or m_data.get("output_duration") or 0.0)
                        segments = list(m_data.get("clips") or [])
                        merged_words = list(m_data.get("merged_words") or [])
                    except Exception:
                        pass

                cards_info: dict[str, Any] = {}
                card_overlays: list[dict[str, Any]] = []
                if pm_obj is not None:
                    try:
                        cards_info = build_reels_card_overlays(
                            pm_obj,
                            title_cards_dir=title_cards_dir,
                            phone_cards_dir=phone_cards_dir,
                            merged_words=merged_words,
                            srt_path=srt_path,
                            video_duration=duration,
                        )
                        card_overlays = list(cards_info.get("overlays") or [])
                    except Exception:
                        cards_info = {}
                        card_overlays = []

                ctx.path_guard.grant_file(v_path)
                found.append({
                    "label": f"[{tag}] {title} ({fname})",
                    "project_name": proj_name,
                    "project_dir": str(Path(p_path).resolve()),
                    "workspace_id": ws["id"],
                    "workspace_name": ws["name"],
                    "video_path": str(Path(v_path).resolve()),
                    "srt_path": str(Path(srt_path).resolve()),
                    "manifest_path": manifest_path,
                    "output_dir": str(Path(merged_dir).resolve()),
                    "duration": duration,
                    "segments": segments,
                    "words": merged_words,
                    "cards_info": cards_info,
                    "reels_card_overlays": card_overlays,
                })
    return found


class HeadlessReelsEngine:
    """Zero-PyQt6 native VideoKit Electron host manager with Win32 HWND docking."""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self._lock = threading.RLock()
        self.proc: subprocess.Popen | None = None
        self.vite_port = 0
        self.ctrl_port = 0
        self.ctrl_token = ""
        self.hwnd = 0
        self.ready = False
        self.docked = True
        self._saved_style: int | None = None
        self._saved_ex_style: int | None = None
        self._pending_tasks: list[dict[str, Any]] = []
        self._udp_sock: socket.socket | None = None
        self._udp_port = 0
        self._udp_stop = threading.Event()
        self._watcher_stop = threading.Event()
        self._start_focus_udp_listener()

    def _start_focus_udp_listener(self) -> None:
        if sys.platform != "win32":
            return
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("127.0.0.1", 0))
            sock.settimeout(0.5)
            self._udp_sock = sock
            self._udp_port = int(sock.getsockname()[1])

            def _loop() -> None:
                while not self._udp_stop.is_set():
                    try:
                        data, _ = sock.recvfrom(64)
                        if data and self.hwnd and self.docked:
                            self._focus_embedded_hwnd()
                    except socket.timeout:
                        continue
                    except OSError:
                        break

            threading.Thread(target=_loop, daemon=True, name="ReelsFocusUDP").start()
        except Exception:
            self._udp_sock = None
            self._udp_port = 0

    def _find_chromium_render_hwnd(self, parent_hwnd: int) -> int:
        if not parent_hwnd or sys.platform != "win32":
            return parent_hwnd
        user32 = ctypes.windll.user32
        found = [0]
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lp):
            buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, buf, 128)
            cls_name = buf.value or ""
            if "Chrome_RenderWidgetHostHWND" in cls_name:
                found[0] = int(hwnd)
                return False
            if found[0] == 0 and "Intermediate D3D Window" not in cls_name:
                found[0] = int(hwnd)
            return True

        try:
            user32.EnumChildWindows(wintypes.HWND(parent_hwnd), enum_proc(_cb), 0)
        except Exception:
            pass
        return found[0] if found[0] else parent_hwnd

    def _focus_embedded_hwnd(self) -> None:
        if sys.platform != "win32" or not self.hwnd or not self.docked:
            return
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            cur_tid = kernel32.GetCurrentThreadId()
            elec_tid = user32.GetWindowThreadProcessId(wintypes.HWND(self.hwnd), None)
            if elec_tid and elec_tid != cur_tid:
                user32.AttachThreadInput(elec_tid, cur_tid, True)
                user32.AttachThreadInput(cur_tid, elec_tid, True)
            target = self._find_chromium_render_hwnd(self.hwnd)
            user32.SetFocus(wintypes.HWND(target or self.hwnd))
        except Exception:
            pass

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def ctrl_request(
        self,
        method: str,
        endpoint: str,
        payload: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> tuple[bool, dict[str, Any], str]:
        if not self.is_running() or not self.ctrl_port:
            return False, {}, "VideoKit 引擎未运行"
        url = f"http://127.0.0.1:{self.ctrl_port}{endpoint}"
        headers = {"X-FlowCue-Ctrl-Token": self.ctrl_token} if self.ctrl_token else {}
        try:
            if method.upper() == "GET":
                resp = requests.get(url, headers=headers, timeout=timeout)
            else:
                resp = requests.post(url, json=payload or {}, headers=headers, timeout=timeout)
            data = resp.json() if resp.content else {}
            ok = resp.status_code == 200 and bool(data.get("ok", True))
            return ok, data, "" if ok else str(data.get("error") or f"HTTP {resp.status_code}")
        except Exception as exc:
            return False, {}, str(exc)

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self.is_running():
                return self.get_status()
            vk_root = resolve_videokit_root()
            electron_exe = resolve_videokit_electron_exe(vk_root)
            bootstrap_js = resolve_bootstrap_js()
            if not electron_exe or not os.path.isfile(electron_exe):
                return {"ok": False, "runtime_installed": False, "error": "尚未安装 VideoKit 运行环境"}
            if not bootstrap_js or not os.path.isfile(bootstrap_js):
                return {"ok": False, "runtime_installed": False, "error": "未找到 reels_electron_bootstrap.js"}

            self.vite_port = _pick_free_port(5179)
            self.ctrl_port = _pick_free_port(5180)
            self.ctrl_token = secrets.token_hex(24)
            self.hwnd = 0
            self.ready = False
            self.docked = True
            self._saved_style = None
            self._saved_ex_style = None
            self._watcher_stop.clear()

            env = os.environ.copy()
            env["VIDEOKIT_ROOT"] = vk_root
            env["VITE_PORT"] = str(self.vite_port)
            env["FLOWCUE_CTRL_PORT"] = str(self.ctrl_port)
            env["FLOWCUE_CTRL_TOKEN"] = self.ctrl_token
            env["FLOWCUE_FOCUS_UDP_PORT"] = str(self._udp_port)
            env["FLOWCUE_HIDE_UNTIL_EMBED"] = "1"
            ff = FFmpegHelper.get_ffmpeg_path()
            fp = FFmpegHelper.get_ffprobe_path()
            if ff and os.path.isfile(ff):
                env["FFMPEG_PATH"] = ff
            if fp and os.path.isfile(fp):
                env["FFPROBE_PATH"] = fp
            env.pop("ELECTRON_RUN_AS_NODE", None)

            try:
                self.proc = subprocess.Popen(
                    [electron_exe, bootstrap_js],
                    cwd=vk_root,
                    env=env,
                    creationflags=_SUBPROCESS_FLAGS,
                )
            except Exception as exc:
                return {"ok": False, "runtime_installed": True, "error": str(exc)}

            threading.Thread(target=self._watch_until_ready, daemon=True, name="ReelsEngineWatch").start()
            return {"ok": True, "runtime_installed": True, "running": True, "ready": False}

    def _watch_until_ready(self) -> None:
        deadline = time.time() + 45.0
        while not self._watcher_stop.is_set() and self.is_running() and time.time() < deadline:
            ok, data, _ = self.ctrl_request("GET", "/status", timeout=1.5)
            if ok and data.get("ready") and data.get("hwnd"):
                self.ready = True
                self.hwnd = int(data["hwnd"])
                try:
                    backup_presets_with_snapshots()
                except Exception:
                    pass
                try:
                    self.sync_gladia_keys()
                except Exception:
                    pass
                try:
                    self.sync_archived_tasks()
                except Exception:
                    pass
                self._flush_pending_tasks()
                self.ctx.event_bus.publish_threadsafe("reels_engine_status", self.get_status())
                return
            time.sleep(0.45)

    def get_status(self) -> dict[str, Any]:
        vk_root = resolve_videokit_root()
        electron_exe = resolve_videokit_electron_exe(vk_root)
        installed = bool(electron_exe and os.path.isfile(electron_exe))
        running = self.is_running()
        extra: dict[str, Any] = {}
        if running and self.ctrl_port:
            ok, data, _ = self.ctrl_request("GET", "/status", timeout=1.2)
            if ok:
                extra = data
                if data.get("hwnd"):
                    self.hwnd = int(data["hwnd"])
                if data.get("ready"):
                    self.ready = True
        return {
            "ok": True,
            "runtime_installed": installed,
            "videokit_root": vk_root,
            "running": running,
            "ready": bool(self.ready and running and self.hwnd > 0),
            "hwnd": int(self.hwnd) if running else 0,
            "docked": bool(self.docked),
            "vite_port": int(self.vite_port),
            "ctrl_port": int(self.ctrl_port),
            "task_count": int(extra.get("taskCount") or 0),
            "is_exporting": bool(extra.get("isExporting") or False),
            "limit_under_3min": bool(extra.get("limitUnder3Min", True)),
            "slim_mode": bool(extra.get("slimMode", True)),
            "preset_paths": get_preset_paths(),
        }

    def host_window(
        self,
        *,
        parent_hwnd: int = 0,
        x: int = 0,
        y: int = 0,
        width: int = 800,
        height: int = 600,
        visible: bool = True,
        docked: bool = True,
    ) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "仅 Windows 支持原生 HWND 嵌入托管"}
        if not self.hwnd or not self.is_running():
            return {"ok": False, "error": "VideoKit 窗口尚未就绪"}
        user32 = ctypes.windll.user32
        hwnd = wintypes.HWND(self.hwnd)

        GWL_STYLE = -16
        GWL_EXSTYLE = -20
        WS_CAPTION = 0x00C00000
        WS_THICKFRAME = 0x00040000
        WS_MINIMIZEBOX = 0x00020000
        WS_MAXIMIZEBOX = 0x00010000
        WS_SYSMENU = 0x00080000
        WS_CHILD = 0x40000000
        WS_OVERLAPPEDWINDOW = 0x00CF0000
        WS_VISIBLE = 0x10000000
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_APPWINDOW = 0x00040000
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        SWP_SHOWWINDOW = 0x0040
        SW_HIDE = 0
        SW_SHOW = 5
        SW_MAXIMIZE = 3

        try:
            if self._saved_style is None:
                self._saved_style = int(user32.GetWindowLongW(hwnd, GWL_STYLE))
            if self._saved_ex_style is None:
                self._saved_ex_style = int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE))

            if docked:
                if parent_hwnd <= 0:
                    return {"ok": False, "error": "缺少父窗口 HWND"}
                new_style = (self._saved_style & ~(WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU)) | WS_CHILD
                user32.SetWindowLongW(hwnd, GWL_STYLE, new_style)
                user32.SetParent(hwnd, wintypes.HWND(parent_hwnd))
                self.docked = True
                if visible and width > 20 and height > 20:
                    user32.SetWindowPos(
                        hwnd, 0, int(x), int(y), int(width), int(height),
                        SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW,
                    )
                    user32.ShowWindow(hwnd, SW_SHOW)
                else:
                    user32.ShowWindow(hwnd, SW_HIDE)
            else:
                user32.SetParent(hwnd, wintypes.HWND(0))
                restore_style = (self._saved_style or WS_OVERLAPPEDWINDOW) | WS_OVERLAPPEDWINDOW | WS_VISIBLE
                user32.SetWindowLongW(hwnd, GWL_STYLE, restore_style)
                restore_ex = ((self._saved_ex_style or 0) & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW
                user32.SetWindowLongW(hwnd, GWL_EXSTYLE, restore_ex)
                self.docked = False
                if visible:
                    user32.SetWindowPos(hwnd, 0, 100, 70, 1280, 820, SWP_NOZORDER | SWP_SHOWWINDOW)
                    user32.ShowWindow(hwnd, SW_MAXIMIZE)
                    user32.SetForegroundWindow(hwnd)
                else:
                    user32.ShowWindow(hwnd, SW_HIDE)
            return {"ok": True, "docked": self.docked, "visible": visible, "hwnd": self.hwnd}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def sync_gladia_keys(self) -> dict[str, Any]:
        cm = self.ctx.config_manager
        cm.load()
        raw_keys = getattr(cm, "gladia_api_keys", None) or getattr(cm, "gladia_keys", None) or []
        keys = list(dict.fromkeys(str(k or "").strip() for k in raw_keys if str(k or "").strip()))
        if not keys:
            return {"ok": True, "syncedCount": 0}
        ok, data, err = self.ctrl_request("POST", "/sync-keys", {"gladia_keys": keys}, timeout=10.0)
        return data if ok else {"ok": False, "error": err}

    def sync_archived_tasks(self) -> dict[str, Any]:
        items = scan_merged_projects(self.ctx)
        ok, data, err = self.ctrl_request("POST", "/sync-archived-tasks", {"items": items, "tasks": items}, timeout=20.0)
        return data if ok else {"ok": False, "error": err}

    def push_spliced_outputs(self, ctx: Any, project_dirs: list[Path]) -> dict[str, Any]:
        """Pushes freshly spliced projects into BOTH local v3 Reels task store AND running VideoKit."""
        all_merged = scan_merged_projects(ctx)
        wanted = {os.path.normcase(str(p.resolve())) for p in project_dirs}
        matched = [it for it in all_merged if os.path.normcase(str(Path(it["project_dir"]).resolve())) in wanted]
        if not matched:
            return {"ok": True, "pushed": 0}

        # 1. Upsert into v3 lightweight queue so it's immediately visible even without VideoKit
        tasks = list(ctx.state_db.get_pref(_REELS_PREF_KEY, []) or [])
        existing_vp = {os.path.normcase(str(t.get("video_path") or "")) for t in tasks}
        from services.reels_card_helper import parse_srt_segments
        for it in matched:
            vp = it["video_path"]
            norm_vp = os.path.normcase(vp)
            if norm_vp in existing_vp:
                continue
            existing_vp.add(norm_vp)
            srt_p = it.get("srt_path") or ""
            srt_segs = parse_srt_segments(srt_p) if srt_p and os.path.isfile(srt_p) else []
            sub_txt = Path(srt_p).read_text(encoding="utf-8", errors="ignore") if srt_p and os.path.isfile(srt_p) else ""
            ci = it.get("cards_info") or {}
            tasks.append({
                "id": f"reel_{secrets.token_hex(4)}",
                "name": it.get("project_name") or Path(vp).stem,
                "video_path": vp,
                "source_type": "workspace",
                "subtitle_path": srt_p,
                "subtitle_text": sub_txt,
                "srt_segments": srt_segs,
                "subtitle_preset": "默认白字黑边",
                "title_card_path": str(ci.get("title_card_path") or ""),
                "title_card_end_sec": float(ci.get("title_card_end_sec") or 6.0),
                "trim_leading_subtitles": True,
                "phone_card_path": str(ci.get("phone_card_path") or ""),
                "phone_card_start_sec": float(ci.get("phone_card_start_sec") or 30.0),
                "export_status": "idle",
                "export_path": "",
            })
        ctx.state_db.set_pref(_REELS_PREF_KEY, tasks)

        # 2. Push into live VideoKit Electron host if running
        if self.ready and self.is_running():
            self.ctrl_request("POST", "/load-tasks-batch", {"tasks": matched}, timeout=30.0)
        else:
            self._pending_tasks.extend(matched)
        return {"ok": True, "pushed": len(matched)}

    def _flush_pending_tasks(self) -> None:
        if not self._pending_tasks or not self.ready:
            return
        batch = list(self._pending_tasks)
        self._pending_tasks.clear()
        self.ctrl_request("POST", "/load-tasks-batch", {"tasks": batch}, timeout=30.0)

    def restart(self) -> dict[str, Any]:
        self.stop_process()
        time.sleep(0.25)
        return self.start()

    def stop_process(self) -> None:
        self._watcher_stop.set()
        proc = self.proc
        self.proc = None
        self.ready = False
        self.hwnd = 0
        if proc is not None:
            try:
                if proc.poll() is None:
                    if sys.platform == "win32":
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=_SUBPROCESS_FLAGS,
                        )
                    else:
                        proc.terminate()
            except Exception:
                pass

    def shutdown(self) -> None:
        self.stop_process()
        self._udp_stop.set()
        if self._udp_sock is not None:
            try:
                self._udp_sock.close()
            except Exception:
                pass
            self._udp_sock = None
