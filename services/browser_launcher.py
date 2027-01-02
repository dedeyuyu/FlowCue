# -*- coding: utf-8 -*-
"""
🚀 浏览器分身启动与分批启停波次调度器 (Browser Launcher & Wave Scheduler)

支持：
1. 按分身配置（exe_path + --user-data-dir + --profile-directory + target_url）无感拉起已登录浏览器。
2. 先通过 WebSocket RPC 通知扩展关闭窗口，再以 Win32 WM_CLOSE 按分身精确关窗兜底。
3. `BrowserWaveScheduler`：将海量分身按 `wave_size`（默认 10）切分为多个波次：
   打开本波 → 等待插件连线 → 触发 wave_ready 分配并执行任务 → 任务完成后关闭本波窗口 → 自动下一波。
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Iterable

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from models.browser_manager_model import (
    BrowserManagerModel,
    attach_launch_profile_tag,
    is_allowed_browser_launch_url,
)

logger = logging.getLogger(__name__)

_ACTIVE_CLIENT_STATUSES = {
    "running",
    "generating",
    "uploading",
    "submitting",
    "downloading",
    "busy",
    "processing",
    "queued",
    "working",
    "preparing",
}

_PLATFORM_DISPLAY_LABELS = {
    "flow": "Flow视频",
    "runninghub": "RunningHub视频",
    "chatgpt": "GPT生图",
    "colab": "Colab算力",
    "pixverse": "PixVerse视频",
    "dola": "Dola视频",
    "muse": "Muse视频",
    "vids": "Vids视频",
    "gemini": "Gemini视频/配乐",
}


def _norm_platform_name(platform: str) -> str:
    raw = str(platform or "").strip().lower()
    if raw in ("runninghub", "rh"):
        return "runninghub"
    if raw in ("chatgpt", "gpt"):
        return "chatgpt"
    if raw in ("colab", "colab_h3"):
        return "colab"
    if raw == "pixverse":
        return "pixverse"
    if raw in ("dola", "seedance"):
        return "dola"
    if raw == "muse":
        return "muse"
    if raw == "vids":
        return "vids"
    if raw in ("gemini", "gemini_music"):
        return "gemini"
    return "flow"


# 非 Flow 平台：分批/单窗调度器必须按平台严格隔离客户端，绝不能把 Dola / PixVerse 等页面当作 Flow 窗口认领
_NON_FLOW_CLIENT_PLATFORMS = ("runninghub", "chatgpt", "gpt", "pixverse", "dola", "seedance", "muse", "colab", "colab_h3", "gemini", "gemini_music", "vids")


def _is_client_actively_busy(client: dict | None) -> bool:
    if not isinstance(client, dict):
        return False
    st = str(client.get("status") or "").strip().lower()
    if st in _ACTIVE_CLIENT_STATUSES:
        return True
    if client.get("busy"):
        return True
    try:
        if int(client.get("active_tasks") or 0) > 0:
            return True
    except (TypeError, ValueError):
        pass
    return False


def find_other_platform_busy_profiles(
    model: BrowserManagerModel | None,
    plugin_server,
    own_platform: str,
) -> dict[str, list[str]]:
    """探测在线插件中「其他平台正在运行/生成中」的浏览器分身，避免自动分批撞车或误关窗。"""
    busy_map: dict[str, list[str]] = {}
    if not model or not plugin_server:
        return busy_map
    own_norm = _norm_platform_name(own_platform)
    try:
        clients = list(plugin_server.get_online_clients() or [])
    except Exception:
        return busy_map
    for c in clients:
        if not _is_client_actively_busy(c):
            continue
        c_plat = _norm_platform_name(c.get("platform") or c.get("mode") or "flow")
        if c_plat == own_norm:
            continue
        prof = None
        try:
            prof = model.match_client_to_profile(c)
        except Exception:
            prof = None
        pid = str((prof or {}).get("id") or "").strip()
        if not pid:
            continue
        lbl = f"{_PLATFORM_DISPLAY_LABELS.get(c_plat, c_plat)}(运行中)"
        busy_map.setdefault(pid, [])
        if lbl not in busy_map[pid]:
            busy_map[pid].append(lbl)
    return busy_map


class BrowserProfileLeaseManager(QObject):
    """
    跨页签共享的「浏览器分身占用锁 / 自动错开管理器」。
    用于协调「🎬 故事视频」「🤖 全局托管」「🎨 GPT 生图」在同时运行分批启停或手动生成时：
    1. 自动错开已被其他模块占用的浏览器分身，避免双边抽到同一个分身；
    2. 全部分身暂时忙碌时支持自动排队等待并即时唤醒接力；
    3. 关窗前提供二次安全互锁，绝不误关正在执行另一平台任务的浏览器窗口。
    """

    leases_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lock = threading.RLock()
        # profile_id -> {owner_id -> {"owner_id", "owner_label", "platform", "acquired_at"}}
        self._leases: dict[str, dict[str, dict]] = {}

    def acquire_available(
        self,
        profiles: list[dict],
        count: int,
        *,
        owner_id: str,
        owner_label: str,
        platform: str = "",
        extra_busy_reasons: dict[str, list[str]] | None = None,
    ) -> tuple[list[dict], list[dict], list[str]]:
        """
        从候选分身列表中原子挑选最多 `count` 个未被其他模块占用的空闲分身并立即上锁。
        返回 `(acquired_profiles, busy_skipped_profiles, conflict_owner_labels)`。
        """
        want = max(0, int(count or 0))
        oid = str(owner_id or "").strip()
        olabel = str(owner_label or oid or "任务调度").strip()
        plat = _norm_platform_name(platform) if platform else ""
        extra_map = extra_busy_reasons or {}

        acquired: list[dict] = []
        busy_skipped: list[dict] = []
        conflict_labels: list[str] = []
        changed = False
        now = time.time()

        with self._lock:
            for prof in (profiles or []):
                if not isinstance(prof, dict):
                    continue
                pid = str(prof.get("id") or "").strip()
                holders = self._leases.get(pid) or {}
                other_holders = [info for k, info in holders.items() if k != oid]
                extra_lbls = list(extra_map.get(pid) or [])

                if other_holders or extra_lbls:
                    busy_skipped.append(prof)
                    for h in other_holders:
                        lbl = str(h.get("owner_label") or h.get("owner_id") or "").strip()
                        if lbl and lbl not in conflict_labels:
                            conflict_labels.append(lbl)
                    for lbl in extra_lbls:
                        if lbl and lbl not in conflict_labels:
                            conflict_labels.append(lbl)
                    continue

                if len(acquired) < want:
                    acquired.append(prof)
                    if pid and oid:
                        self._leases.setdefault(pid, {})[oid] = {
                            "owner_id": oid,
                            "owner_label": olabel,
                            "platform": plat,
                            "acquired_at": now,
                        }
                        changed = True

        if changed:
            self.leases_changed.emit()
        return acquired, busy_skipped, conflict_labels

    def acquire_profiles(
        self,
        profile_ids: Iterable[str],
        *,
        owner_id: str,
        owner_label: str,
        platform: str = "",
    ) -> list[str]:
        """登记非分批（如手动全局开始）正在使用的一组浏览器分身，防止其他页签分批误选或误关。"""
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        olabel = str(owner_label or oid).strip()
        plat = _norm_platform_name(platform) if platform else ""
        now = time.time()
        added: list[str] = []
        changed = False
        with self._lock:
            for raw_pid in (profile_ids or []):
                pid = str(raw_pid or "").strip()
                if not pid:
                    continue
                slot = self._leases.setdefault(pid, {})
                prev = slot.get(oid)
                slot[oid] = {
                    "owner_id": oid,
                    "owner_label": olabel,
                    "platform": plat,
                    "acquired_at": now,
                }
                added.append(pid)
                if prev is None or prev.get("owner_label") != olabel:
                    changed = True
        if changed:
            self.leases_changed.emit()
        return added

    def release_profiles(self, profile_ids: Iterable[str], *, owner_id: str) -> int:
        oid = str(owner_id or "").strip()
        if not oid:
            return 0
        released = 0
        with self._lock:
            for raw_pid in (profile_ids or []):
                pid = str(raw_pid or "").strip()
                holders = self._leases.get(pid)
                if holders and oid in holders:
                    del holders[oid]
                    released += 1
                    if not holders:
                        self._leases.pop(pid, None)
        if released > 0:
            self.leases_changed.emit()
        return released

    def release_owner(self, owner_id: str) -> int:
        oid = str(owner_id or "").strip()
        if not oid:
            return 0
        released = 0
        with self._lock:
            for pid in list(self._leases.keys()):
                holders = self._leases.get(pid)
                if holders and oid in holders:
                    del holders[oid]
                    released += 1
                    if not holders:
                        self._leases.pop(pid, None)
        if released > 0:
            self.leases_changed.emit()
        return released

    def other_owners(self, profile_id: str, *, exclude_owner_id: str = "") -> list[dict]:
        pid = str(profile_id or "").strip()
        ex = str(exclude_owner_id or "").strip()
        if not pid:
            return []
        with self._lock:
            holders = self._leases.get(pid) or {}
            return [dict(v) for k, v in holders.items() if k != ex]

    def get_profile_owners(self, profile_id: str) -> list[dict]:
        pid = str(profile_id or "").strip()
        if not pid:
            return []
        with self._lock:
            holders = self._leases.get(pid) or {}
            return [dict(v) for v in holders.values()]

    def is_leased_by_other(self, profile_id: str, *, owner_id: str = "") -> bool:
        return bool(self.other_owners(profile_id, exclude_owner_id=owner_id))

    def get_all_leases(self) -> dict[str, list[dict]]:
        with self._lock:
            return {pid: [dict(v) for v in holders.values()] for pid, holders in self._leases.items() if holders}

    def clear_all(self) -> None:
        had = False
        with self._lock:
            had = bool(self._leases)
            self._leases.clear()
        if had:
            self.leases_changed.emit()


_GLOBAL_LEASE_LOCK = threading.Lock()
_GLOBAL_LEASE_MANAGER: BrowserProfileLeaseManager | None = None


def get_browser_lease_manager() -> BrowserProfileLeaseManager:
    global _GLOBAL_LEASE_MANAGER
    with _GLOBAL_LEASE_LOCK:
        if _GLOBAL_LEASE_MANAGER is None:
            _GLOBAL_LEASE_MANAGER = BrowserProfileLeaseManager()
        return _GLOBAL_LEASE_MANAGER


def is_profile_safe_to_close(
    profile: dict | None,
    *,
    owner_id: str = "",
    own_platform: str = "",
    plugin_server=None,
    model: BrowserManagerModel | None = None,
    lease_manager: BrowserProfileLeaseManager | None = None,
) -> tuple[bool, str]:
    """
    关窗前双重安全互锁校验：
    1) 若该浏览器分身当前被其他模块（如故事视频 / GPT生图 / 全局托管）持有占用锁 -> 禁止关窗；
    2) 若在线插件检测到该分身存在其他平台正在运行/生成/下载中的任务 -> 禁止关窗。
    """
    pid = str((profile or {}).get("id") or "").strip()
    lm = lease_manager if lease_manager is not None else get_browser_lease_manager()
    if pid and lm is not None:
        others = lm.other_owners(pid, exclude_owner_id=owner_id)
        if others:
            labels = []
            for o in others:
                lbl = str(o.get("owner_label") or o.get("owner_id") or "").strip()
                if lbl and lbl not in labels:
                    labels.append(lbl)
            return False, "、".join(labels) or "其他任务"

    if plugin_server and own_platform:
        own_norm = _norm_platform_name(own_platform)
        prof_iid = str((profile or {}).get("instance_id") or "").strip().lower()
        prof_email = str((profile or {}).get("email") or "").strip().lower()
        try:
            online = list(plugin_server.get_online_clients() or [])
        except Exception:
            online = []
        for c in online:
            if not _is_client_actively_busy(c):
                continue
            c_plat = _norm_platform_name(c.get("platform") or c.get("mode") or "flow")
            if c_plat == own_norm:
                continue
            same_prof = False
            if model is not None and pid:
                try:
                    mp = model.match_client_to_profile(c)
                    if mp and mp.get("id") == pid:
                        same_prof = True
                except Exception:
                    pass
            if not same_prof and prof_iid and str(c.get("instance_id") or "").strip().lower() == prof_iid:
                same_prof = True
            if not same_prof and prof_email and str(c.get("email") or "").strip().lower() == prof_email:
                same_prof = True
            if same_prof:
                return False, f"{_PLATFORM_DISPLAY_LABELS.get(c_plat, c_plat)}(正在执行)"

    return True, ""


def build_launch_command(
    profile: dict,
    target_url: str,
    *,
    attach_profile_tag: bool = False,
    window_rect: tuple[int, int, int, int] | None = None,
) -> list[str]:
    """构造 Chromium 分身启动命令行列表（不经过 shell）。"""
    exe_path = str((profile or {}).get("exe_path") or "").strip()
    user_data_dir = str((profile or {}).get("user_data_dir") or "").strip()
    profile_dir = str((profile or {}).get("profile_dir") or "").strip()
    url = str(target_url or "").strip()
    pid = str((profile or {}).get("id") or "").strip()
    if attach_profile_tag and url and pid:
        url = attach_launch_profile_tag(url, pid)

    cmd = [exe_path]
    if user_data_dir:
        cmd.append(f"--user-data-dir={user_data_dir}")
    if profile_dir:
        cmd.append(f"--profile-directory={profile_dir}")
    cmd.extend([
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-background-timer-throttling",
    ])
    if (
        isinstance(window_rect, (tuple, list))
        and len(window_rect) == 4
        and int(window_rect[2]) > 0
        and int(window_rect[3]) > 0
    ):
        wx, wy, ww, wh = (int(window_rect[0]), int(window_rect[1]), int(window_rect[2]), int(window_rect[3]))
        cmd.append(f"--window-position={wx},{wy}")
        cmd.append(f"--window-size={ww},{wh}")
    if url:
        if not is_allowed_browser_launch_url(url):
            raise ValueError(f"安全拦截：浏览器启动目标 URL 协议不受支持 ({url[:80]})")
        cmd.append(url)
    return cmd


def launch_browser_profile(
    profile: dict,
    target_url: str,
    *,
    attach_profile_tag: bool = True,
    use_dock: bool = True,
    owner_id: str = "",
    owner_label: str = "",
    profile_label: str = "",
    platform: str = "",
    plugin_server=None,
    allow_reuse_existing: bool = True,
    force_new: bool = False,
) -> tuple[bool, str]:
    """异步独立进程拉起指定浏览器分身并打开目标网页（强约束单身份单实例 + 全局 4/8 宫格 DIP 坐标 + 原窗跳链复用）。"""
    exe_path = str((profile or {}).get("exe_path") or "").strip()
    if not exe_path or not Path(exe_path).is_file():
        return False, f"浏览器程序不存在：{exe_path or '(空)'}"

    pid = str((profile or {}).get("id") or "").strip()
    prof_label = str(
        profile_label
        or (profile or {}).get("remark")
        or (profile or {}).get("display_name")
        or (profile or {}).get("profile_dir")
        or pid
    ).strip()

    from services.browser_coordinator import get_profile_instance_guard

    guard = get_profile_instance_guard()
    guard_acquired = False
    if pid and not force_new:
        allowed, g_reason, existing_cid = guard.try_begin_launch(
            pid,
            owner_id=owner_id,
            platform=platform,
            plugin_server=plugin_server,
        )
        if not allowed:
            if g_reason == "already_online" and existing_cid:
                if (
                    allow_reuse_existing
                    and plugin_server is not None
                    and callable(getattr(plugin_server, "navigate_client_tab", None))
                ):
                    nav_url = attach_launch_profile_tag(target_url, pid) if (attach_profile_tag and target_url and pid) else target_url
                    plugin_server.navigate_client_tab(existing_cid, nav_url)
                    if use_dock and owner_id:
                        try:
                            from services.browser_dock_manager import get_browser_dock_manager

                            _dk = get_browser_dock_manager()
                            if _dk is not None and _dk.enabled:
                                _dk.acquire_slot(
                                    pid,
                                    owner_id=owner_id,
                                    owner_label=owner_label,
                                    profile_label=prof_label,
                                    platform=platform,
                                    client_id=existing_cid,
                                    instance_id=str((profile or {}).get("instance_id") or ""),
                                )
                        except Exception:
                            pass
                    if callable(getattr(plugin_server, "snap_and_zoom_client", None)):
                        try:
                            plugin_server.snap_and_zoom_client(existing_cid, allow_assign=False, raise_no_activate=True, retries=False)
                        except Exception:
                            pass
                    return True, f"已复用在线窗口 [{prof_label}] 原地跳转 → {target_url}"
                return False, f"身份 [{prof_label}] 已打开，禁止重复多开"
            if g_reason == "already_launching":
                return False, f"身份 [{prof_label}] 正在启动中，禁止重复多开"
            if g_reason == "closing_in_progress":
                return False, f"身份 [{prof_label}] 正在关闭确认中，请稍后再开"
        guard_acquired = True

    slot_idx = None
    window_rect = None
    if use_dock:
        try:
            from services.browser_dock_manager import get_browser_dock_manager

            dock = get_browser_dock_manager()
            if dock is not None and dock.enabled:
                slot_idx, window_rect = dock.acquire_slot(
                    pid,
                    owner_id=owner_id,
                    owner_label=owner_label,
                    profile_label=prof_label,
                    platform=platform,
                    instance_id=str((profile or {}).get("instance_id") or ""),
                )
                if slot_idx is not None and hasattr(dock, "get_slot_rect_dip"):
                    try:
                        window_rect = dock.get_slot_rect_dip(slot_idx)
                    except Exception:
                        pass
        except Exception as exc:
            logger.debug(f"dock acquire_slot skipped on launch: {exc}")

    try:
        cmd = build_launch_command(
            profile,
            target_url,
            attach_profile_tag=attach_profile_tag,
            window_rect=window_rect,
        )
    except Exception:
        if guard_acquired and pid:
            guard.mark_closed(pid)
        raise
    creationflags = 0
    if sys.platform == "win32":
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            close_fds=True,
        )
        slot_tag = f" [工位 #{slot_idx + 1}]" if slot_idx is not None else ""
        return True, f"已启动 {Path(exe_path).name} ({profile.get('profile_dir') or 'Default'}){slot_tag}"
    except OSError as exc:
        if guard_acquired and pid:
            guard.mark_closed(pid)
        if slot_idx is not None and not owner_id:
            try:
                from services.browser_dock_manager import get_browser_dock_manager

                get_browser_dock_manager().release_slot_by_profile(pid)
            except Exception:
                pass
        return False, f"启动失败：{exc}"


def close_browser_profile(profile: dict, plugin_server=None, client_id: str = "") -> tuple[bool, str]:
    """直通后台关闭本分身，并将关窗确认/Win32 强关兜底完全放到后台线程（绝不阻塞 Qt UI 主线程）。"""
    pid = str((profile or {}).get("id") or "").strip()
    slot_hwnd = 0
    try:
        from services.browser_dock_manager import get_browser_dock_manager

        dock = get_browser_dock_manager()
        if pid:
            slot = dock.get_slot_for_profile(pid)
            if slot is not None:
                slot_hwnd = int(slot.get("hwnd") or 0)
    except Exception:
        pass

    from services.browser_coordinator import get_profile_instance_guard

    guard = get_profile_instance_guard()
    if pid or client_id:
        guard.mark_closing(pid, client_id=client_id, hwnd=slot_hwnd, timeout_sec=6.0)

    sent_rpc = False
    token = "FLOWCLOSE-" + uuid.uuid4().hex[:10]
    if plugin_server and client_id:
        try:
            sent_rpc = bool(plugin_server.close_client_browser(client_id, token))
        except Exception:
            sent_rpc = False

    prof_copy = dict(profile or {})

    def _async_verify_and_force_close():
        try:
            from services import browser_closer as bc

            if sent_rpc:
                deadline = time.monotonic() + 2.2
                while time.monotonic() < deadline:
                    hwnd_gone = (not slot_hwnd) or (not bc.window_exists(slot_hwnd))
                    ws_gone = (
                        plugin_server is None
                        or not client_id
                        or (callable(getattr(plugin_server, "get_client", None)) and plugin_server.get_client(client_id) is None)
                    )
                    if hwnd_gone and ws_gone:
                        guard.mark_closed(pid, client_id=client_id)
                        return
                    time.sleep(0.25)

            forced = False
            if slot_hwnd and bc.window_exists(slot_hwnd):
                forced = bool(bc.close_window(slot_hwnd))
            if not forced:
                forced_cnt = bc.close_windows_for_profile(
                    str(prof_copy.get("profile_dir") or ""),
                    str(prof_copy.get("user_data_dir") or ""),
                    str(prof_copy.get("email") or ""),
                    instance_id=str(prof_copy.get("instance_id") or ""),
                    remark=str(prof_copy.get("remark") or prof_copy.get("display_name") or ""),
                )
                forced = forced_cnt > 0
            if forced:
                time.sleep(0.4)
        except Exception as exc:
            logger.warning(f"后台关窗兜底异常: {exc}")
        finally:
            guard.mark_closed(pid, client_id=client_id)

    try:
        from services import browser_closer as bc

        bc.submit_win32_window_job(_async_verify_and_force_close)
    except Exception:
        guard.mark_closed(pid, client_id=client_id)

    try:
        if pid:
            from services.browser_dock_manager import get_browser_dock_manager

            dock = get_browser_dock_manager()
            slot = dock.get_slot_for_profile(pid)
            if slot is not None and not slot.get("reopening") and not str(slot.get("owner_id") or "").startswith("wave_"):
                dock.release_slot_by_profile(pid)
    except Exception:
        pass

    if sent_rpc:
        return True, "已发送后台直关指令并启动异步关窗确认"
    return True, "已投递后台异步关窗兜底任务"


class BrowserWaveScheduler(QObject):
    """分批启停浏览器波次状态机调度器（内置跨模块分身占用锁自动错开与关窗防误杀保护）。"""

    IDLE = "IDLE"
    WAITING_LEASE = "WAITING_LEASE"
    LAUNCHING_WAVE = "LAUNCHING_WAVE"
    WAITING_CONNECT = "WAITING_CONNECT"
    RUNNING_WAVE = "RUNNING_WAVE"
    CLOSING_WAVE = "CLOSING_WAVE"
    FINISHED = "FINISHED"

    log_signal = pyqtSignal(str)
    status_changed = pyqtSignal(str)
    wave_ready = pyqtSignal(int, int, list, list)  # (wave_idx, total_waves, matched_cids, wave_profiles)
    client_ready = pyqtSignal(str, dict)            # 单窗滚动模式：(client_id, profile)
    slot_closed = pyqtSignal(str, str, str)         # 单窗滚动模式：(client_id, profile_id, reason)
    replacement_ready = pyqtSignal(str, str, dict)  # (tag, new_cid, new_profile)
    replacement_exhausted = pyqtSignal(str, str)    # (tag, reason)
    all_finished = pyqtSignal(bool, str)  # (success, summary)

    def __init__(
        self,
        model: BrowserManagerModel,
        plugin_server=None,
        launcher_fn=None,
        closer_fn=None,
        lease_manager: BrowserProfileLeaseManager | None = None,
        dock_manager=None,
        owner_label: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self.model = model
        self.plugin_server = plugin_server
        self.launcher_fn = launcher_fn or launch_browser_profile
        self.closer_fn = closer_fn or close_browser_profile
        self.lease_manager = lease_manager if lease_manager is not None else get_browser_lease_manager()
        if dock_manager is None:
            from services.browser_dock_manager import get_browser_dock_manager

            dock_manager = get_browser_dock_manager()
        self.dock_manager = dock_manager
        self._owner_id = f"wave_{uuid.uuid4().hex[:10]}"
        self.owner_label = str(owner_label or "").strip()

        self.state = self.IDLE
        self.platform = "flow"
        self.waves: list[list[dict]] = []
        self.wave_idx = 0
        self.total_waves = 0
        self.stagger_sec = 1.8
        self.connect_timeout_sec = 60.0
        self.auto_close_wave = True
        self.cooldown_sec = 3.0

        self._cur_wave_profiles: list[dict] = []
        self._leased_cur_pids: list[str] = []
        self._launch_queue: list[dict] = []
        self._wave_matched: dict[str, str] = {}  # profile_id -> client_id
        self._pre_wave_cids: set[str] = set()
        self._wait_started_at = 0.0
        self._stop_after_close = False
        self._remaining_profiles: list[dict] = []
        self._max_browsers_fn = None
        self._profile_filter_fn = None
        self.wave_size = 10
        self._last_lease_wait_log_at = 0.0
        self._last_dock_wait_log_at = 0.0
        self._lease_resume_pending = False
        self._fair_yield_until = 0.0

        self._launch_timer = QTimer(self)
        self._launch_timer.setSingleShot(True)
        self._launch_timer.timeout.connect(self._launch_next_in_wave)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(1000)
        self._poll_timer.timeout.connect(self._poll_wave_connections)

        self._cooldown_timer = QTimer(self)
        self._cooldown_timer.setSingleShot(True)
        self._cooldown_timer.timeout.connect(self._after_wave_cooldown)

        self._lease_wait_timer = QTimer(self)
        self._lease_wait_timer.setInterval(2500)
        self._lease_wait_timer.timeout.connect(self._on_lease_wait_tick)

        # 波次内失败分身即时关闭 + 单槽热补位队列
        self._wave_initial_count: int = 0
        self._replacement_launch_queue: list[dict] = []
        self._pending_replacements: list[dict] = []
        self._replace_launch_timer = QTimer(self)
        self._replace_launch_timer.setSingleShot(True)
        self._replace_launch_timer.timeout.connect(self._launch_next_replacement)
        self._replace_poll_timer = QTimer(self)
        self._replace_poll_timer.setInterval(1000)
        self._replace_poll_timer.timeout.connect(self._poll_replacement_connections)

        # 单浏览器动态滑动窗口模式（rolling_pool=True）：wave_size 作为「最大同时在线浏览器上限」，单窗完成即关、空位即补
        self._rolling_pool: bool = False
        self._rolling_launch_queue: list[dict] = []
        self._rolling_connecting: list[dict] = []
        self._rolling_active: dict[str, dict] = {}       # pid -> {"profile": dict, "pid": str, "cid": str}
        self._rolling_cid_to_pid: dict[str, str] = {}    # cid -> pid
        self._rolling_reserve_profiles: list[dict] = []  # Phase-2 Pro/高积分兜底池（仅首轮池全部用完且仍有剩余任务才启用）
        self._rolling_reserve_announced: bool = False
        self._rolling_requeue_counts: dict[str, int] = {}
        self._rolling_requeue_ready_at: dict[str, float] = {}
        self._rolling_launched_total: int = 0
        self._rolling_completed_total: int = 0
        self._rolling_launch_timer = QTimer(self)
        self._rolling_launch_timer.setSingleShot(True)
        self._rolling_launch_timer.timeout.connect(self._launch_next_rolling)
        self._rolling_poll_timer = QTimer(self)
        self._rolling_poll_timer.setInterval(1000)
        self._rolling_poll_timer.timeout.connect(self._poll_rolling_connections)
        self._rolling_requeue_timer = QTimer(self)
        self._rolling_requeue_timer.setSingleShot(True)
        self._rolling_requeue_timer.timeout.connect(self._rolling_fill_slots)

        if self.lease_manager is not None:
            self.lease_manager.leases_changed.connect(self._on_leases_changed)
        if self.dock_manager is not None and hasattr(self.dock_manager, "slots_changed"):
            self.dock_manager.slots_changed.connect(self._on_leases_changed)

    def _dock_free_slots(self) -> int | None:
        if self.dock_manager is None or not getattr(self.dock_manager, "enabled", False):
            return None
        if self.plugin_server is not None and hasattr(self.dock_manager, "prune_stale_non_wave_slots"):
            try:
                all_online = list(self.plugin_server.get_online_clients() or [])
                online_cids = {str(c.get("client_id") or "").strip() for c in all_online if c.get("client_id")}
                self.dock_manager.prune_stale_non_wave_slots(online_cids)
            except Exception:
                pass
        reclaim_unowned = bool(str(self._owner_id or "").startswith("wave_"))
        try:
            return int(self.dock_manager.available_slot_count(include_reclaimable_unowned=reclaim_unowned))
        except TypeError:
            return int(self.dock_manager.available_slot_count())

    def _set_dock_waiting(self, waiting: bool) -> None:
        if self.dock_manager is None:
            return
        try:
            if waiting:
                if hasattr(self.dock_manager, "register_waiter"):
                    self.dock_manager.register_waiter(self._owner_id)
            else:
                if hasattr(self.dock_manager, "unregister_waiter"):
                    self.dock_manager.unregister_waiter(self._owner_id)
        except Exception:
            pass

    def _is_client_owned_by_other_scheduler(
        self,
        client_info: dict,
        *,
        allowed_pids: set[str] | None = None,
    ) -> bool:
        """检查在线客户端是否已归属其他并发调度器（全局托管 / 故事视频 / 全自动生图），防止同平台并发抢窗。"""
        if not isinstance(client_info, dict):
            return False
        cid = str(client_info.get("client_id") or "").strip()
        if cid and self.dock_manager is not None and hasattr(self.dock_manager, "get_slot_for_client"):
            try:
                slot = self.dock_manager.get_slot_for_client(cid)
            except Exception:
                slot = None
            if isinstance(slot, dict):
                slot_owner = str(slot.get("owner_id") or "").strip()
                if slot_owner and slot_owner != self._owner_id:
                    return True
                slot_pid = str(slot.get("profile_id") or "").strip()
                if slot_pid and allowed_pids is not None and slot_pid not in allowed_pids:
                    if self.lease_manager is not None and self.lease_manager.is_leased_by_other(slot_pid, owner_id=self._owner_id):
                        return True
        lpid = str(client_info.get("launch_profile_id") or "").strip()
        if lpid:
            if allowed_pids is not None and lpid not in allowed_pids:
                return True
            if self.lease_manager is not None and self.lease_manager.is_leased_by_other(lpid, owner_id=self._owner_id):
                return True
        try:
            mp = self.model.match_client_to_profile(client_info)
        except Exception:
            mp = None
        mp_id = str((mp or {}).get("id") or "").strip()
        if mp_id:
            if allowed_pids is not None and mp_id not in allowed_pids:
                return True
            if self.lease_manager is not None and self.lease_manager.is_leased_by_other(mp_id, owner_id=self._owner_id):
                return True
        return False

    def _call_launcher(self, prof: dict, target_url: str, *, allow_reuse_existing: bool = True) -> tuple[bool, str]:
        if self.launcher_fn is launch_browser_profile:
            prof_label = str(
                (prof or {}).get("remark")
                or (prof or {}).get("display_name")
                or (prof or {}).get("profile_dir")
                or (prof or {}).get("id")
                or ""
            ).strip()
            return launch_browser_profile(
                prof,
                target_url,
                owner_id=self._owner_id,
                owner_label=self._effective_owner_label(),
                profile_label=prof_label,
                platform=self.platform,
                plugin_server=self.plugin_server,
                allow_reuse_existing=allow_reuse_existing,
            )
        return self.launcher_fn(prof, target_url)

    def _sync_coordinator_register(self, *, has_demand: bool = True, desired_max: int | None = None) -> None:
        try:
            from services.browser_coordinator import get_browser_coordinator

            coord = get_browser_coordinator()
            d_max = int(self.wave_size if desired_max is None else desired_max)
            coord.register_module(
                self._owner_id,
                owner_label=self._effective_owner_label(),
                platform=self.platform,
                desired_max=max(0, d_max),
                active_count_fn=self.rolling_active_count,
                has_demand=bool(has_demand),
            )
        except Exception:
            pass

    def _sync_coordinator_unregister(self) -> None:
        try:
            from services.browser_coordinator import get_browser_coordinator

            get_browser_coordinator().unregister_module(self._owner_id)
        except Exception:
            pass

    def _reserve_dock_slots_for_profiles(self, profiles: list[dict]) -> tuple[list[dict], list[dict]]:
        """为即将启动的分身原子分配全局固定工位，超出全局 4/8 上限的退回排队并释放租约。"""
        if self.dock_manager is None or not getattr(self.dock_manager, "enabled", False):
            return list(profiles), []
        reserved: list[dict] = []
        overflow: list[dict] = []
        overflow_pids: list[str] = []
        owner_lbl = self._effective_owner_label()
        for prof in (profiles or []):
            pid = str(prof.get("id") or "").strip()
            prof_lbl = str(
                prof.get("remark")
                or prof.get("display_name")
                or prof.get("profile_dir")
                or pid
            ).strip()
            slot_idx, _rect = self.dock_manager.acquire_slot(
                pid,
                owner_id=self._owner_id,
                owner_label=owner_lbl,
                profile_label=prof_lbl,
                platform=self.platform,
                instance_id=str(prof.get("instance_id") or ""),
            )
            if slot_idx is not None:
                reserved.append(prof)
            else:
                overflow.append(prof)
                if pid:
                    overflow_pids.append(pid)
        if overflow_pids and self.lease_manager is not None:
            self.lease_manager.release_profiles(overflow_pids, owner_id=self._owner_id)
        return reserved, overflow

    def _effective_owner_label(self) -> str:
        if self.owner_label:
            return self.owner_label
        plat = _norm_platform_name(self.platform)
        return _PLATFORM_DISPLAY_LABELS.get(plat, plat)

    def _release_cur_wave_leases(self):
        if self.lease_manager is not None and self._leased_cur_pids:
            pids = list(self._leased_cur_pids)
            self._leased_cur_pids = []
            self.lease_manager.release_profiles(pids, owner_id=self._owner_id)
        else:
            self._leased_cur_pids = []

    def _on_leases_changed(self):
        if self._rolling_pool and self.state in (self.RUNNING_WAVE, self.WAITING_LEASE):
            if time.monotonic() < float(getattr(self, "_fair_yield_until", 0.0) or 0.0):
                return
            if not self._lease_resume_pending:
                self._lease_resume_pending = True
                # 正在苦等空位的模块（0 在线）优先 30ms 唤醒，已在运行的模块 110ms 后再补位，杜绝信号连接顺序偏袒
                delay_ms = 30 if self.rolling_active_count() == 0 else 110
                QTimer.singleShot(delay_ms, self._try_resume_from_lease_wait)
            return
        if self.state != self.WAITING_LEASE or self._lease_resume_pending:
            return
        self._lease_resume_pending = True
        QTimer.singleShot(30, self._try_resume_from_lease_wait)

    def _on_lease_wait_tick(self):
        if self._rolling_pool and self.state in (self.RUNNING_WAVE, self.WAITING_LEASE):
            self._try_resume_from_lease_wait()
            return
        if self.state != self.WAITING_LEASE:
            self._lease_wait_timer.stop()
            return
        self._try_resume_from_lease_wait()

    def _try_resume_from_lease_wait(self):
        self._lease_resume_pending = False
        if self._rolling_pool and self.state in (self.RUNNING_WAVE, self.WAITING_LEASE):
            if time.monotonic() < float(getattr(self, "_fair_yield_until", 0.0) or 0.0):
                return
            self._rolling_fill_slots()
            return
        if self.state != self.WAITING_LEASE:
            return
        self._start_next_wave()

    def is_rolling_pool(self) -> bool:
        return bool(self._rolling_pool and self.is_active())

    def rolling_active_count(self) -> int:
        return len(self._rolling_launch_queue) + len(self._rolling_connecting) + len(self._rolling_active)

    def rolling_status_snapshot(self) -> dict:
        return {
            "active_online": len(self._rolling_active),
            "connecting": len(self._rolling_connecting),
            "launching": len(self._rolling_launch_queue),
            "total_slots": self.rolling_active_count(),
            "max_online": int(self.wave_size or 1),
            "remaining_pool": len(self._remaining_profiles),
            "reserve_pool": len(self._rolling_reserve_profiles),
            "launched_total": int(self._rolling_launched_total),
            "completed_total": int(self._rolling_completed_total),
        }

    def is_active(self) -> bool:
        return self.state not in (self.IDLE, self.FINISHED)

    def _set_state(self, new_state: str, text: str = ""):
        self.state = new_state
        if text:
            self.status_changed.emit(text)

    def _online_platform_clients(self) -> list[dict]:
        if not self.plugin_server:
            return []
        try:
            all_clients = list(self.plugin_server.get_online_clients() or [])
        except Exception:
            return []
        plat = self.platform
        if plat == "runninghub":
            return [
                c for c in all_clients
                if not c.get("secondary_tab")
                and (c.get("platform") == "runninghub" or c.get("mode") == "runninghub")
            ]
        if plat in ("chatgpt", "gpt"):
            return [
                c for c in all_clients
                if not c.get("secondary_tab")
                and (c.get("platform") in ("chatgpt", "gpt") or c.get("mode") in ("chatgpt", "gpt"))
            ]
        if plat == "pixverse":
            return [
                c for c in all_clients
                if not c.get("secondary_tab")
                and (str(c.get("platform") or "").lower() == "pixverse" or str(c.get("mode") or "").lower() == "pixverse")
            ]
        if plat in ("dola", "seedance"):
            return [
                c for c in all_clients
                if not c.get("secondary_tab")
                and (str(c.get("platform") or "").lower() in ("dola", "seedance") or str(c.get("mode") or "").lower() in ("dola", "seedance"))
            ]
        if plat == "muse":
            return [
                c for c in all_clients
                if not c.get("secondary_tab")
                and (str(c.get("platform") or "").lower() == "muse" or str(c.get("mode") or "").lower() == "muse")
            ]
        if plat == "vids":
            return [
                c for c in all_clients
                if not c.get("secondary_tab")
                and (str(c.get("platform") or "").lower() == "vids" or str(c.get("mode") or "").lower() == "vids")
            ]
        if plat in ("colab", "colab_h3", "gemini", "gemini_music"):
            want = ("colab", "colab_h3") if plat.startswith("colab") else ("gemini", "gemini_music")
            return [
                c for c in all_clients
                if not c.get("secondary_tab")
                and (str(c.get("platform") or "").lower() in want or str(c.get("mode") or "").lower() in want)
            ]
        return [
            c for c in all_clients
            if not c.get("secondary_tab")
            and str(c.get("platform") or "flow").lower() not in _NON_FLOW_CLIENT_PLATFORMS
        ]

    def _query_max_browsers(self) -> int | None:
        fn = self._max_browsers_fn
        if not callable(fn):
            return None
        try:
            val = fn()
            if val is None:
                return None
            return max(0, int(val))
        except Exception:
            return None

    def start(
        self,
        profiles: list[dict],
        *,
        wave_size: int = 10,
        platform: str = "flow",
        stagger_sec: float = 1.8,
        connect_timeout_sec: float = 60.0,
        auto_close_wave: bool = True,
        cooldown_sec: float = 3.0,
        max_browsers_fn=None,
        profile_filter_fn=None,
        owner_label: str = "",
        rolling_pool: bool = False,
    ) -> bool:
        clean_profiles = [dict(p) for p in (profiles or []) if isinstance(p, dict) and p.get("enabled", True)]
        if callable(profile_filter_fn):
            clean_profiles = [p for p in clean_profiles if profile_filter_fn(p)]
        if not clean_profiles:
            self.log_signal.emit("⚠️ 调度启动失败：所选浏览器分身池为空。")
            return False

        self.stop(silent=True)
        size = max(1, int(wave_size or 10))
        self.wave_size = size
        self.platform = str(platform or "flow").strip().lower()
        if str(owner_label or "").strip():
            self.owner_label = str(owner_label).strip()
        self.stagger_sec = max(0.0, float(stagger_sec))
        self.connect_timeout_sec = max(2.0, float(connect_timeout_sec))
        self.auto_close_wave = bool(auto_close_wave)
        self.cooldown_sec = max(0.0, float(cooldown_sec))
        self._max_browsers_fn = max_browsers_fn
        self._profile_filter_fn = profile_filter_fn
        self._remaining_profiles = list(clean_profiles)
        self._last_lease_wait_log_at = 0.0
        self._rolling_pool = bool(rolling_pool)

        init_need = self._query_max_browsers()
        if init_need is not None and init_need <= 0:
            self.log_signal.emit("ℹ️ 当前已无待执行任务，无需打开浏览器。")
            self._remaining_profiles = []
            self._rolling_pool = False
            return False

        if self._rolling_pool:
            self.waves = []
            self.total_waves = 1
            self.wave_idx = 1
            self._stop_after_close = False
            self._rolling_launch_queue = []
            self._rolling_connecting = []
            self._rolling_active = {}
            self._rolling_cid_to_pid = {}
            self._rolling_reserve_profiles = []
            self._rolling_reserve_announced = False
            self._rolling_requeue_counts = {}
            self._rolling_requeue_ready_at = {}
            self._rolling_launched_total = 0
            self._rolling_completed_total = 0
            self._cur_wave_profiles = []
            self._leased_cur_pids = []
            self._wave_matched = {}
            init_open = min(size, len(clean_profiles), init_need) if init_need is not None else min(size, len(clean_profiles))
            task_hint = f"，当前待执行 {init_need} 条" if init_need is not None else ""
            self._set_state(
                self.RUNNING_WAVE,
                f"🚀 单窗动态并发运行中（上限 {size} 个 · 正在启动首批 {init_open} 个浏览器）",
            )
            self.log_signal.emit(
                f"🌊 启动单窗动态并发调度：共 {len(clean_profiles)} 个可用分身{task_hint}，"
                f"最大同时在线 {size} 个浏览器（单窗独立运行、完成或异常立即单独关窗并秒补下一个，完单自动关窗={'是' if self.auto_close_wave else '否'}）"
            )
            self._sync_coordinator_register(has_demand=True, desired_max=init_open)
            self._rolling_fill_slots()
            return True

        eff_total = min(len(clean_profiles), init_need) if init_need is not None else len(clean_profiles)
        self.waves = [clean_profiles[i:i + size] for i in range(0, eff_total, size)]
        self.total_waves = len(self.waves)
        self.wave_idx = 0
        self._stop_after_close = False

        task_hint = f"，当前待执行 {init_need} 条" if init_need is not None else ""
        first_wave_cnt = min(size, eff_total)
        self.log_signal.emit(
            f"🌊 启动分批启停：共 {len(clean_profiles)} 个可用分身{task_hint}，分 {self.total_waves} 批"
            f"（每批上限 {size}，首批启动 {first_wave_cnt} 个，目标平台={self.platform}，完批自动关窗={'是' if self.auto_close_wave else '否'}）"
        )
        self._sync_coordinator_register(has_demand=True, desired_max=first_wave_cnt)
        self._start_next_wave()
        return True

    def _start_next_wave(self):
        self._lease_wait_timer.stop()
        if callable(self._profile_filter_fn):
            self._remaining_profiles = [p for p in self._remaining_profiles if self._profile_filter_fn(p)]

        if not self._remaining_profiles:
            self._finish_all(True, f"🎉 全部 {self.wave_idx}/{max(self.wave_idx, self.total_waves)} 批浏览器波次已执行完成")
            return

        need = self._query_max_browsers()
        if need is not None:
            if need <= 0:
                self._remaining_profiles = []
                self.waves = []
                self._finish_all(True, f"🎉 分批启停执行完成（共完成 {self.wave_idx}/{max(self.wave_idx, self.total_waves)} 批）")
                return
            take = min(self.wave_size, len(self._remaining_profiles), need)
            rem_cap = min(len(self._remaining_profiles), need)
            rem_waves = max(1, (rem_cap + self.wave_size - 1) // self.wave_size)
            self.total_waves = self.wave_idx + rem_waves
        else:
            take = min(self.wave_size, len(self._remaining_profiles))
            rem_waves = max(1, (len(self._remaining_profiles) + self.wave_size - 1) // self.wave_size)
            self.total_waves = self.wave_idx + rem_waves

        dock_free = self._dock_free_slots()
        if dock_free is not None:
            if dock_free <= 0:
                self._set_dock_waiting(True)
                cap = self.dock_manager.max_slots
                usage_txt = self.dock_manager.describe_usage() if hasattr(self.dock_manager, "describe_usage") else ""
                usage_part = f"（当前占用：{usage_txt}）" if usage_txt else ""
                self._set_state(
                    self.WAITING_LEASE,
                    f"⏳ 等待屏幕工位：全局 {cap} 宫格已满{usage_part}，等待任一窗口关闭后自动接力...",
                )
                now_mono = time.monotonic()
                if self._last_dock_wait_log_at <= 0.0 or (now_mono - self._last_dock_wait_log_at) >= 30.0:
                    self._last_dock_wait_log_at = now_mono
                    self.log_signal.emit(
                        f"⏳ 全局 {cap} 宫格工位已满{usage_part}，已进入自动排队等待（可点顶栏工位切更大宫格模式，如全屏 8/12/16 宫格）..."
                    )
                self._lease_wait_timer.start()
                return
            if dock_free < take:
                self._set_dock_waiting(True)
                cap = self.dock_manager.max_slots
                from services.browser_dock_manager import get_dock_mode_label
                mode_lbl = get_dock_mode_label(self.dock_manager.mode)
                usage_txt = self.dock_manager.describe_usage() if hasattr(self.dock_manager, "describe_usage") else ""
                usage_part = f"（已占用：{usage_txt}）" if usage_txt else ""
                self.log_signal.emit(
                    f"⚠️ [工位限流] 本批想开 {take} 个浏览器，但当前「{mode_lbl}」全局仅剩 {dock_free}/{cap} 个空位{usage_part}，"
                    f"先开 {dock_free} 个，其余自动排队；点顶栏工位切更大宫格（如全屏 12/16 宫格）可同时跑更多窗口！"
                )
                take = dock_free
            else:
                self._set_dock_waiting(False)
                self._last_dock_wait_log_at = 0.0

        extra_busy = find_other_platform_busy_profiles(self.model, self.plugin_server, self.platform)
        if self.lease_manager is not None:
            acquired, busy_skipped, busy_labels = self.lease_manager.acquire_available(
                self._remaining_profiles,
                take,
                owner_id=self._owner_id,
                owner_label=self._effective_owner_label(),
                platform=self.platform,
                extra_busy_reasons=extra_busy,
            )
        else:
            acquired = self._remaining_profiles[:take]
            busy_skipped = []
            busy_labels = []

        if acquired:
            acquired, dock_overflow = self._reserve_dock_slots_for_profiles(acquired)
            if dock_overflow:
                self._set_dock_waiting(True)
            if not acquired:
                self._set_dock_waiting(True)
                cap = self.dock_manager.max_slots
                self._set_state(
                    self.WAITING_LEASE,
                    f"⏳ 等待屏幕工位：全局 {cap} 宫格已满，等待任一窗口关闭后自动接力...",
                )
                self._lease_wait_timer.start()
                return

        if not acquired:
            who = "、".join(busy_labels) if busy_labels else "其他任务"
            wait_cnt = len(busy_skipped) or len(self._remaining_profiles)
            self._set_state(
                self.WAITING_LEASE,
                f"⏳ 等待空闲分身：{wait_cnt} 个分身正被「{who}」占用...",
            )
            now_mono = time.monotonic()
            if self._last_lease_wait_log_at <= 0.0 or (now_mono - self._last_lease_wait_log_at) >= 30.0:
                self._last_lease_wait_log_at = now_mono
                self.log_signal.emit(
                    f"⏳ 当前剩余 {wait_cnt} 个可用分身正被「{who}」占用，已进入自动错开排队等待（对方释放后立即接力）..."
                )
            self._lease_wait_timer.start()
            return

        self._last_lease_wait_log_at = 0.0
        acquired_id_set = {p.get("id") for p in acquired if p.get("id")}
        acquired_obj_set = {id(p) for p in acquired}
        self._remaining_profiles = [
            p for p in self._remaining_profiles
            if id(p) not in acquired_obj_set and (not p.get("id") or p.get("id") not in acquired_id_set)
        ]

        self.wave_idx += 1
        self._cur_wave_profiles = list(acquired)
        self._wave_initial_count = len(acquired)
        self._leased_cur_pids = [str(p.get("id") or "").strip() for p in acquired if p.get("id")]
        self.waves = (
            [self._remaining_profiles[i:i + self.wave_size] for i in range(0, len(self._remaining_profiles), self.wave_size)]
            if self._remaining_profiles else []
        )
        # 按实际取到的数量更新总批数估计
        rem_left = len(self._remaining_profiles)
        if need is not None:
            rem_left = min(rem_left, max(0, need - len(acquired)))
        self.total_waves = self.wave_idx + ((rem_left + self.wave_size - 1) // self.wave_size if rem_left > 0 else 0)

        self._launch_queue = list(self._cur_wave_profiles)
        self._wave_matched = {}
        self._pre_wave_cids = {c.get("client_id", "") for c in self._online_platform_clients() if c.get("client_id")}
        self._set_state(
            self.LAUNCHING_WAVE,
            f"🚀 第 {self.wave_idx}/{self.total_waves} 批：正在启动 {len(self._launch_queue)} 个浏览器...",
        )
        if busy_skipped:
            who = "、".join(busy_labels) if busy_labels else "其他任务"
            self.log_signal.emit(
                f"🔀 [第 {self.wave_idx}/{self.total_waves} 批] 已自动错开 {len(busy_skipped)} 个正被「{who}」占用的分身，"
                f"本批选用 {len(self._launch_queue)} 个空闲分身..."
            )
        elif need is not None and len(self._launch_queue) < min(self.wave_size, len(self._launch_queue) + len(self._remaining_profiles)):
            self.log_signal.emit(
                f"🚀 [第 {self.wave_idx}/{self.total_waves} 批] 当前待执行任务仅 {need} 条（分批上限 {self.wave_size}），按需启动 {len(self._launch_queue)} 个浏览器分身..."
            )
        else:
            self.log_signal.emit(f"🚀 [第 {self.wave_idx}/{self.total_waves} 批] 开始启动 {len(self._launch_queue)} 个浏览器分身...")
        self._launch_next_in_wave()

    def _launch_next_in_wave(self):
        if self.state != self.LAUNCHING_WAVE:
            return
        if not self._launch_queue:
            self._wait_started_at = time.monotonic()
            self._set_state(
                self.WAITING_CONNECT,
                f"⏳ 第 {self.wave_idx}/{self.total_waves} 批：等待插件上线 (0/{len(self._cur_wave_profiles)})...",
            )
            self._poll_timer.start()
            self._poll_wave_connections()
            return

        prof = self._launch_queue.pop(0)
        target_url = self.model.get_effective_url(prof, self.platform)
        label = prof.get("remark") or prof.get("display_name") or prof.get("profile_dir") or prof.get("id")
        ok, msg = self._call_launcher(prof, target_url)
        if ok:
            self.log_signal.emit(f"   🌐 已拉起 [{label}] → {target_url}")
        else:
            self.log_signal.emit(f"   ❌ 拉起 [{label}] 失败：{msg}")

        delay_ms = max(0, int(round(self.stagger_sec * 1000))) if self._launch_queue else 150
        self._launch_timer.start(delay_ms)

    def _poll_wave_connections(self):
        if self.state != self.WAITING_CONNECT:
            self._poll_timer.stop()
            return

        online = self._online_platform_clients()
        used_cids = set(self._wave_matched.values())
        cur_wave_pid_set = {p.get("id") for p in self._cur_wave_profiles if p.get("id")}

        # 1) 先用 BrowserManagerModel 精确匹配 (instance_id / user_data_dir+profile_dir / email)
        for prof in self._cur_wave_profiles:
            pid = prof.get("id") or ""
            if not pid or pid in self._wave_matched:
                continue
            for c in online:
                cid = c.get("client_id", "")
                if not cid or cid in used_cids:
                    continue
                if self._is_client_owned_by_other_scheduler(c, allowed_pids=cur_wave_pid_set):
                    continue
                matched_prof = self.model.match_client_to_profile(c)
                if matched_prof and matched_prof.get("id") == pid:
                    self._wave_matched[pid] = cid
                    used_cids.add(cid)
                    break

        # 2) 再按“本波启动后新上线的同平台扩展”补充兜底绑定（绝不抢占明显属于其他并发波次分身的客户端）
        new_cids = []
        for c in online:
            cid = c.get("client_id", "")
            if not cid or cid in self._pre_wave_cids or cid in used_cids:
                continue
            if self._is_client_owned_by_other_scheduler(c, allowed_pids=cur_wave_pid_set):
                continue
            mp = self.model.match_client_to_profile(c)
            if mp and mp.get("id") and mp.get("id") not in cur_wave_pid_set:
                continue
            new_cids.append(cid)
        for prof in self._cur_wave_profiles:
            if not new_cids:
                break
            pid = prof.get("id") or ""
            if pid and pid not in self._wave_matched:
                cid = new_cids.pop(0)
                self._wave_matched[pid] = cid
                used_cids.add(cid)

        ready_cnt = len(self._wave_matched)
        total_cnt = len(self._cur_wave_profiles)
        elapsed = time.monotonic() - self._wait_started_at
        rem = max(0, int(round(self.connect_timeout_sec - elapsed)))
        self.status_changed.emit(
            f"⏳ 第 {self.wave_idx}/{self.total_waves} 批：等待上线 {ready_cnt}/{total_cnt}（超时剩余 {rem}s）"
        )

        if ready_cnt >= total_cnt or (elapsed >= self.connect_timeout_sec and ready_cnt >= 1):
            self._poll_timer.stop()
            if ready_cnt < total_cnt:
                unmatched = [p for p in list(self._cur_wave_profiles) if (p.get("id") or "") not in self._wave_matched]
                if unmatched:
                    self.log_signal.emit(
                        f"⚠️ [第 {self.wave_idx}/{self.total_waves} 批] 有 {len(unmatched)} 个浏览器连接超时，已立即关闭释放以便热补位"
                    )
                    for up in unmatched:
                        self._close_single_wave_profile(up, "", reason="首批上线超时")
            cids = list(self._wave_matched.values())
            if self.dock_manager is not None:
                for m_pid, m_cid in list(self._wave_matched.items()):
                    m_prof = next((p for p in self._cur_wave_profiles if p.get("id") == m_pid), None)
                    self.dock_manager.bind_client(
                        m_cid,
                        profile_id=m_pid,
                        instance_id=str((m_prof or {}).get("instance_id") or ""),
                        platform=self.platform,
                        allow_assign=False,
                    )
                    if self.plugin_server and callable(getattr(self.plugin_server, "snap_and_zoom_client", None)):
                        try:
                            self.plugin_server.snap_and_zoom_client(m_cid, allow_assign=False, raise_no_activate=True, retries=True)
                        except Exception:
                            pass
            self._set_state(
                self.RUNNING_WAVE,
                f"⚡ 第 {self.wave_idx}/{self.total_waves} 批运行中（{len(cids)}/{total_cnt} 个分身已连接）",
            )
            self.log_signal.emit(
                f"✅ [第 {self.wave_idx}/{self.total_waves} 批] 已就绪 {len(cids)}/{total_cnt} 个浏览器，开始分配并执行本批任务..."
            )
            self.wave_ready.emit(self.wave_idx, self.total_waves, cids, list(self._cur_wave_profiles))
            return

        if elapsed >= self.connect_timeout_sec and ready_cnt == 0:
            self._poll_timer.stop()
            self.log_signal.emit(f"⚠️ [第 {self.wave_idx}/{self.total_waves} 批] 等待 {int(self.connect_timeout_sec)}s 无浏览器连接，跳过本批")
            self.notify_wave_tasks_done(stop_after_close=False)

    def has_pending_replacements(self) -> bool:
        return bool(self._replacement_launch_queue or self._pending_replacements)

    def has_remaining_profiles(self) -> bool:
        if callable(self._profile_filter_fn):
            self._remaining_profiles = [p for p in self._remaining_profiles if self._profile_filter_fn(p)]
        return bool(self._remaining_profiles)

    def _clear_replacements(self):
        self._replace_launch_timer.stop()
        self._replace_poll_timer.stop()
        self._replacement_launch_queue = []
        self._pending_replacements = []

    def _find_wave_profile_for_cid(self, cid: str) -> tuple[dict | None, str]:
        target_cid = str(cid or "").strip()
        if not target_cid:
            return None, ""
        for pid, matched_cid in list(self._wave_matched.items()):
            if matched_cid == target_cid:
                prof = next((p for p in self._cur_wave_profiles if p.get("id") == pid), None)
                if prof is not None:
                    return prof, pid
        if self.plugin_server and callable(getattr(self.plugin_server, "get_client", None)):
            c_info = self.plugin_server.get_client(target_cid)
            if isinstance(c_info, dict) and self.model:
                mp = self.model.match_client_to_profile(c_info)
                if mp and mp.get("id"):
                    prof = next((p for p in self._cur_wave_profiles if p.get("id") == mp["id"]), None)
                    if prof is not None:
                        return prof, str(mp["id"])
        return None, ""

    def _close_single_wave_profile(self, prof: dict | None, cid: str = "", *, reason: str = "") -> bool:
        if not isinstance(prof, dict):
            return False
        pid = str(prof.get("id") or "").strip()
        label = prof.get("remark") or prof.get("display_name") or prof.get("profile_dir") or pid or cid
        closed_ok = False
        safe, busy_reason = is_profile_safe_to_close(
            prof,
            owner_id=self._owner_id,
            own_platform=self.platform,
            plugin_server=self.plugin_server,
            model=self.model,
            lease_manager=self.lease_manager,
        )
        if not safe:
            self.log_signal.emit(
                f"🛡️ [即时补位] 保护分身 [{label}]：正被「{busy_reason}」使用，跳过关窗以防中断其他模块"
            )
        else:
            ok, _msg = self.closer_fn(prof, self.plugin_server, cid or self._wave_matched.get(pid, ""))
            closed_ok = bool(ok)
        self._cur_wave_profiles = [p for p in self._cur_wave_profiles if p.get("id") != pid]
        if pid:
            self._wave_matched.pop(pid, None)
            if pid in self._leased_cur_pids:
                self._leased_cur_pids = [x for x in self._leased_cur_pids if x != pid]
            if self.lease_manager is not None:
                self.lease_manager.release_profiles([pid], owner_id=self._owner_id)
            if self.dock_manager is not None:
                self.dock_manager.release_slot_by_profile(
                    pid,
                    owner_id=self._owner_id,
                    client_id=cid or self._wave_matched.get(pid, ""),
                )
        return closed_ok

    def _acquire_one_replacement_profile(self) -> tuple[dict | None, str]:
        if callable(self._profile_filter_fn):
            self._remaining_profiles = [p for p in self._remaining_profiles if self._profile_filter_fn(p)]
        if not self._remaining_profiles:
            return None, "所选浏览器池内已无剩余可用账号/额度"
        dock_free = self._dock_free_slots()
        if dock_free is not None and dock_free <= 0:
            return None, f"全局 {self.dock_manager.max_slots} 宫格工位已满，暂无法额外补位"
        extra_busy = find_other_platform_busy_profiles(self.model, self.plugin_server, self.platform)
        if self.lease_manager is not None:
            acquired, busy_skipped, busy_labels = self.lease_manager.acquire_available(
                self._remaining_profiles,
                1,
                owner_id=self._owner_id,
                owner_label=self._effective_owner_label(),
                platform=self.platform,
                extra_busy_reasons=extra_busy,
            )
        else:
            acquired = self._remaining_profiles[:1]
            busy_skipped = []
            busy_labels = []
        if not acquired:
            who = "、".join(busy_labels) if busy_labels else "其他任务"
            return None, f"剩余 {len(busy_skipped) or len(self._remaining_profiles)} 个分身均正被「{who}」占用"
        acquired, _dock_overflow = self._reserve_dock_slots_for_profiles(acquired)
        if not acquired:
            return None, f"全局 {self.dock_manager.max_slots} 宫格工位已满，暂无法额外补位"
        new_prof = acquired[0]
        new_pid = str(new_prof.get("id") or "").strip()
        self._remaining_profiles = [
            p for p in self._remaining_profiles
            if id(p) != id(new_prof) and (not new_pid or p.get("id") != new_pid)
        ]
        self._cur_wave_profiles.append(new_prof)
        if new_pid and new_pid not in self._leased_cur_pids:
            self._leased_cur_pids.append(new_pid)
        return new_prof, ""

    def close_and_replace_client(
        self,
        old_cid: str,
        *,
        tag: str = "",
        reason: str = "",
        close_old: bool = True,
        request_replacement: bool = True,
    ) -> dict:
        """波次运行中立即关闭单个失败/不可用浏览器，并从剩余池中即时拉起 1 个新浏览器接续任务。"""
        rep_tag = str(tag or old_cid or f"rep_{uuid.uuid4().hex[:8]}").strip()
        if self.state != self.RUNNING_WAVE:
            return {"closed": False, "replacing": False, "exhausted": True, "reason": "当前波次未处于运行状态", "tag": rep_tag}

        closed_ok = False
        old_label = old_cid or rep_tag
        if close_old and old_cid:
            old_prof, _old_pid = self._find_wave_profile_for_cid(old_cid)
            if old_prof is not None:
                old_label = old_prof.get("remark") or old_prof.get("display_name") or old_prof.get("profile_dir") or old_cid
                closed_ok = self._close_single_wave_profile(old_prof, old_cid, reason=reason)

        if not request_replacement:
            if closed_ok:
                why = f"（{reason}）" if reason else ""
                self.log_signal.emit(f"🧹 [即时回收] 已关闭异常浏览器 [{old_label}]{why}")
            return {"closed": closed_ok, "replacing": False, "exhausted": False, "reason": "", "tag": rep_tag}

        new_prof, fail_reason = self._acquire_one_replacement_profile()
        if new_prof is None:
            self.log_signal.emit(f"⚠️ [即时补位] {fail_reason}，无法再为 [{old_label}] 开启新浏览器接续")
            self.replacement_exhausted.emit(rep_tag, fail_reason)
            return {"closed": closed_ok, "replacing": False, "exhausted": True, "reason": fail_reason, "tag": rep_tag}

        new_pid = str(new_prof.get("id") or "").strip()
        new_label = new_prof.get("remark") or new_prof.get("display_name") or new_prof.get("profile_dir") or new_pid
        why = f"（{reason}）" if reason else ""
        if close_old and old_cid:
            self.log_signal.emit(
                f"🔄 [即时补位] 关闭异常分身 [{old_label}]{why}，立即开启新分身 [{new_label}] 接续任务（备选池剩 {len(self._remaining_profiles)} 个）"
            )
        else:
            self.log_signal.emit(
                f"🔄 [即时补位] 立即开启新分身 [{new_label}] 接续失败任务{why}（备选池剩 {len(self._remaining_profiles)} 个）"
            )
        self._replacement_launch_queue.append({
            "tag": rep_tag,
            "old_cid": old_cid,
            "profile": new_prof,
            "pid": new_pid,
            "reason": reason,
        })
        if not self._replace_launch_timer.isActive():
            self._launch_next_replacement()
        return {
            "closed": closed_ok,
            "replacing": True,
            "exhausted": False,
            "reason": "",
            "tag": rep_tag,
            "new_profile": new_prof,
        }

    def _launch_next_replacement(self):
        if self.state != self.RUNNING_WAVE:
            self._clear_replacements()
            return
        if not self._replacement_launch_queue:
            return
        entry = self._replacement_launch_queue.pop(0)
        prof = entry["profile"]
        pid = entry["pid"]
        tag = entry["tag"]
        label = prof.get("remark") or prof.get("display_name") or prof.get("profile_dir") or pid
        pre_cids = {c.get("client_id", "") for c in self._online_platform_clients() if c.get("client_id")}
        target_url = self.model.get_effective_url(prof, self.platform)
        ok, msg = self._call_launcher(prof, target_url)
        if ok:
            self.log_signal.emit(f"   🌐 [补位启动] 已拉起 [{label}] → {target_url}")
            entry["pre_cids"] = pre_cids
            entry["launched_at"] = time.monotonic()
            self._pending_replacements.append(entry)
            if not self._replace_poll_timer.isActive():
                self._replace_poll_timer.start()
            self._poll_replacement_connections()
        else:
            self.log_signal.emit(f"   ❌ [补位启动] 拉起 [{label}] 失败：{msg}，尝试下一个备选分身...")
            self._close_single_wave_profile(prof, "", reason="拉起失败")
            nxt_prof, fail_reason = self._acquire_one_replacement_profile()
            if nxt_prof is not None:
                self._replacement_launch_queue.insert(0, {
                    "tag": tag,
                    "old_cid": entry.get("old_cid", ""),
                    "profile": nxt_prof,
                    "pid": str(nxt_prof.get("id") or "").strip(),
                    "reason": entry.get("reason", ""),
                })
            else:
                self.replacement_exhausted.emit(tag, fail_reason or f"补位分身拉起失败: {msg}")

        if self._replacement_launch_queue:
            delay_ms = max(0, int(round(self.stagger_sec * 1000)))
            self._replace_launch_timer.start(delay_ms)

    def _poll_replacement_connections(self):
        if self.state != self.RUNNING_WAVE or not self._pending_replacements:
            self._replace_poll_timer.stop()
            return

        online = self._online_platform_clients()
        used_cids = set(self._wave_matched.values())
        cur_wave_pid_set = {p.get("id") for p in self._cur_wave_profiles if p.get("id")}
        now_mono = time.monotonic()

        still_pending: list[dict] = []
        ready_emits: list[tuple[str, str, dict]] = []
        retry_tags: list[tuple[dict, str]] = []
        matched_map: dict[int, str] = {}

        # Pass 1: Exact match via BrowserManagerModel across all pending replacements first
        for idx, entry in enumerate(self._pending_replacements):
            pid = entry["pid"]
            for c in online:
                cid = c.get("client_id", "")
                if not cid or cid in used_cids:
                    continue
                if self._is_client_owned_by_other_scheduler(c, allowed_pids=cur_wave_pid_set):
                    continue
                mp = self.model.match_client_to_profile(c)
                if mp and mp.get("id") == pid:
                    matched_map[idx] = cid
                    used_cids.add(cid)
                    break

        # Pass 2: Fallback for remaining entries (never steal a client matching another profile or other scheduler)
        for idx, entry in enumerate(self._pending_replacements):
            if idx in matched_map:
                continue
            pid = entry["pid"]
            pre_cids = entry.get("pre_cids") or set()
            for c in online:
                cid = c.get("client_id", "")
                if not cid or cid in pre_cids or cid in used_cids:
                    continue
                if self._is_client_owned_by_other_scheduler(c, allowed_pids={pid}):
                    continue
                mp = self.model.match_client_to_profile(c)
                if mp and mp.get("id") and mp.get("id") != pid:
                    continue
                matched_map[idx] = cid
                used_cids.add(cid)
                break

        for idx, entry in enumerate(self._pending_replacements):
            prof = entry["profile"]
            pid = entry["pid"]
            tag = entry["tag"]
            matched_cid = matched_map.get(idx, "")
            if matched_cid:
                self._wave_matched[pid] = matched_cid
                if self.dock_manager is not None:
                    self.dock_manager.bind_client(
                        matched_cid,
                        profile_id=pid,
                        instance_id=str(prof.get("instance_id") or ""),
                        platform=self.platform,
                        allow_assign=False,
                    )
                    if self.plugin_server and callable(getattr(self.plugin_server, "snap_and_zoom_client", None)):
                        try:
                            self.plugin_server.snap_and_zoom_client(matched_cid, allow_assign=False, raise_no_activate=True, retries=True)
                        except Exception:
                            pass
                ready_emits.append((tag, matched_cid, prof))
            elif (now_mono - float(entry.get("launched_at") or now_mono)) >= self.connect_timeout_sec:
                retry_tags.append((entry, "补位浏览器上线超时"))
            else:
                still_pending.append(entry)

        self._pending_replacements = still_pending
        if not self._pending_replacements:
            self._replace_poll_timer.stop()

        for tag, new_cid, new_prof in ready_emits:
            label = new_prof.get("remark") or new_prof.get("display_name") or new_prof.get("profile_dir") or new_cid
            self.log_signal.emit(f"✅ [即时补位] 新分身 [{label}] 已上线 ({new_cid})，立即接续任务！")
            self.replacement_ready.emit(tag, new_cid, new_prof)

        for entry, why in retry_tags:
            prof = entry["profile"]
            tag = entry["tag"]
            label = prof.get("remark") or prof.get("display_name") or prof.get("profile_dir") or entry["pid"]
            self.log_signal.emit(f"⚠️ [即时补位] 新分身 [{label}] {why}，关闭并切换下一个备选分身...")
            self._close_single_wave_profile(prof, "", reason=why)
            nxt_prof, fail_reason = self._acquire_one_replacement_profile()
            if nxt_prof is not None:
                self._replacement_launch_queue.append({
                    "tag": tag,
                    "old_cid": entry.get("old_cid", ""),
                    "profile": nxt_prof,
                    "pid": str(nxt_prof.get("id") or "").strip(),
                    "reason": entry.get("reason", ""),
                })
                if not self._replace_launch_timer.isActive():
                    self._launch_next_replacement()
            else:
                self.replacement_exhausted.emit(tag, fail_reason or why)

    # ── 单浏览器动态滑动窗口调度（rolling_pool=True）───────────────
    def _clear_rolling_state(self):
        self._rolling_launch_timer.stop()
        self._rolling_poll_timer.stop()
        self._rolling_requeue_timer.stop()
        self._rolling_pool = False
        self._rolling_launch_queue = []
        self._rolling_connecting = []
        self._rolling_active = {}
        self._rolling_cid_to_pid = {}
        self._rolling_reserve_profiles = []
        self._rolling_reserve_announced = False
        self._rolling_requeue_counts = {}
        self._rolling_requeue_ready_at = {}
        self._rolling_launched_total = 0
        self._rolling_completed_total = 0

    def _rolling_occupied_pids(self) -> set[str]:
        pids = set(self._rolling_active.keys())
        for e in self._rolling_connecting:
            if e.get("pid"):
                pids.add(str(e["pid"]))
        for p in self._rolling_launch_queue:
            if p.get("id"):
                pids.add(str(p["id"]))
        return pids

    def _rolling_status_text(self) -> str:
        snap = self.rolling_status_snapshot()
        res_tail = f" · 兜底 {snap['reserve_pool']}" if snap.get("reserve_pool", 0) > 0 else ""
        return (
            f"⚡ 单窗并发中：在线 {snap['active_online']} / 启动连线 {snap['launching'] + snap['connecting']}"
            f"（上限 {snap['max_online']} · 已完窗 {snap['completed_total']} · 待备选 {snap['remaining_pool']}{res_tail}）"
        )

    def _rolling_fill_slots(self) -> int:
        if not self._rolling_pool or self.state not in (self.RUNNING_WAVE, self.WAITING_LEASE):
            return 0
        self._lease_wait_timer.stop()
        self._rolling_requeue_timer.stop()

        if callable(self._profile_filter_fn):
            self._remaining_profiles = [p for p in self._remaining_profiles if self._profile_filter_fn(p)]
            self._rolling_reserve_profiles = [p for p in self._rolling_reserve_profiles if self._profile_filter_fn(p)]

        occupied = self._rolling_occupied_pids()
        if occupied:
            self._remaining_profiles = [
                p for p in self._remaining_profiles
                if not p.get("id") or str(p.get("id")) not in occupied
            ]
            self._rolling_reserve_profiles = [
                p for p in self._rolling_reserve_profiles
                if not p.get("id") or str(p.get("id")) not in occupied
            ]

        active_cnt = self.rolling_active_count()
        need = self._query_max_browsers()
        free_slots = max(0, int(self.wave_size or 1) - active_cnt)

        if need is not None and need <= 0:
            self._set_dock_waiting(False)
            try:
                from services.browser_coordinator import get_browser_coordinator
                get_browser_coordinator().update_demand(self._owner_id, desired_max=active_cnt, has_demand=False)
            except Exception:
                pass
            if active_cnt == 0:
                self._finish_all(
                    True,
                    f"🎉 单窗动态并发执行完成（共调度 {self._rolling_launched_total} 个浏览器，完成 {self._rolling_completed_total} 个）",
                )
            else:
                self._set_state(self.RUNNING_WAVE, self._rolling_status_text())
            return 0

        if free_slots <= 0:
            self._set_dock_waiting(False)
            self._set_state(self.RUNNING_WAVE, self._rolling_status_text())
            return 0

        if need is not None:
            in_flight_unassigned = len(self._rolling_launch_queue) + len(self._rolling_connecting)
            extra_need = max(0, need - in_flight_unassigned)
            want = min(free_slots, extra_need)
        else:
            want = free_slots

        if want <= 0:
            self._set_dock_waiting(False)
            try:
                from services.browser_coordinator import get_browser_coordinator
                get_browser_coordinator().update_demand(self._owner_id, desired_max=active_cnt, has_demand=False)
            except Exception:
                pass
            if active_cnt == 0:
                self._finish_all(
                    True,
                    f"🎉 单窗动态并发执行完成（共调度 {self._rolling_launched_total} 个浏览器，完成 {self._rolling_completed_total} 个）",
                )
            else:
                self._set_state(self.RUNNING_WAVE, self._rolling_status_text())
            return 0

        # 严格两阶段：只要首轮主池（含普通免费号与未用过首轮的账号）尚有待启分身，绝不提前动用高积分兜底池！
        use_reserve = False
        if self._remaining_profiles:
            source_pool = self._remaining_profiles
        elif self._rolling_reserve_profiles:
            # 若仍有首轮窗口处于启动/连线中，先等它们连线认领完首轮任务，再决定是否真正需要动用兜底池
            if self._rolling_launch_queue or self._rolling_connecting:
                self._set_state(self.RUNNING_WAVE, self._rolling_status_text())
                return 0
            source_pool = self._rolling_reserve_profiles
            use_reserve = True
        else:
            source_pool = []

        now_mono = time.monotonic()
        ready_cands: list[dict] = []
        min_delay_sec: float | None = None
        for p in source_pool:
            pid = str(p.get("id") or "").strip()
            ready_at = float(self._rolling_requeue_ready_at.get(pid, 0.0) or 0.0)
            if ready_at > now_mono:
                wait_s = ready_at - now_mono
                if min_delay_sec is None or wait_s < min_delay_sec:
                    min_delay_sec = wait_s
            else:
                ready_cands.append(p)

        if not ready_cands:
            self._set_dock_waiting(False)
            if min_delay_sec is not None:
                self._rolling_requeue_timer.start(max(150, int(round(min_delay_sec * 1000)) + 80))
                self._set_state(self.RUNNING_WAVE, self._rolling_status_text())
                return 0
            try:
                from services.browser_coordinator import get_browser_coordinator
                get_browser_coordinator().update_demand(self._owner_id, desired_max=active_cnt, has_demand=False)
            except Exception:
                pass
            if active_cnt == 0:
                self._finish_all(
                    True,
                    f"🎉 单窗动态并发执行完成（共调度 {self._rolling_launched_total} 个浏览器，完成 {self._rolling_completed_total} 个）",
                )
            else:
                self._set_state(self.RUNNING_WAVE, self._rolling_status_text())
            return 0

        take = min(want, len(ready_cands))
        # 更新全局协调器需求，执行「方案 A：动态均分保底 + 空闲自动借用」
        try:
            from services.browser_coordinator import get_browser_coordinator

            coord = get_browser_coordinator()
            cap_now = int(self.dock_manager.max_slots) if (self.dock_manager is not None and getattr(self.dock_manager, "enabled", False)) else int(self.wave_size or 4)
            desired_now = min(int(self.wave_size or 1), active_cnt + want)
            coord.update_demand(self._owner_id, desired_max=desired_now, has_demand=True)
            q_info = coord.compute_effective_quota(self._owner_id, cap=cap_now)
            eff_quota = int(q_info.get("effective_quota") or cap_now)
            manual_q = q_info.get("manual_quota")
            if self.dock_manager is not None and getattr(self.dock_manager, "enabled", False):
                allow_extra_by_quota = max(0, eff_quota - active_cnt)
                if allow_extra_by_quota < take:
                    if allow_extra_by_quota <= 0 and active_cnt >= eff_quota:
                        if manual_q is not None or coord.should_yield_to_starved_peer(self._owner_id, cap=cap_now):
                            self._set_dock_waiting(True)
                            if self._last_dock_wait_log_at <= 0.0 or (now_mono - self._last_dock_wait_log_at) >= 30.0:
                                self._last_dock_wait_log_at = now_mono
                                reason_tag = f"手动锁配额 {manual_q} 格" if manual_q is not None else f"多模块动态均分保底 {eff_quota}/{cap_now} 格"
                                self.log_signal.emit(
                                    f"⚖️ [工位均衡] 当前按「{reason_tag}」分配（本模块已占 {active_cnt} 格），其余空位优先让给兄弟模块！"
                                )
                            self._lease_wait_timer.start()
                            if active_cnt == 0:
                                self._set_state(self.WAITING_LEASE, f"⏳ 工位均衡等待中（当前配额 {eff_quota}/{cap_now} 格）...")
                            return 0
                    elif allow_extra_by_quota > 0 and (manual_q is not None or coord.should_yield_to_starved_peer(self._owner_id, cap=cap_now)):
                        take = allow_extra_by_quota
        except Exception:
            pass

        serial_cold = self._is_serial_cold_launch_platform()
        if serial_cold:
            if self._rolling_connecting or self._rolling_launch_queue:
                self._set_state(self.RUNNING_WAVE, self._rolling_status_text())
                return 0
            take = min(take, 1)

        dock_clamped = False
        dock_free = self._dock_free_slots()
        if dock_free is not None:
            if dock_free <= 0:
                self._set_dock_waiting(True)
                cap = self.dock_manager.max_slots
                from services.browser_dock_manager import get_dock_mode_label
                mode_lbl = get_dock_mode_label(self.dock_manager.mode)
                usage_txt = self.dock_manager.describe_usage() if hasattr(self.dock_manager, "describe_usage") else ""
                usage_part = f"（当前占用：{usage_txt}）" if usage_txt else ""
                if active_cnt == 0:
                    self._set_state(
                        self.WAITING_LEASE,
                        f"⏳ 全局 {cap} 宫格工位已满{usage_part}，排队等待窗口释放...",
                    )
                if self._last_dock_wait_log_at <= 0.0 or (now_mono - self._last_dock_wait_log_at) >= 30.0:
                    self._last_dock_wait_log_at = now_mono
                    self.log_signal.emit(
                        f"⏳ [单窗调度] 当前「{mode_lbl}」全局 {cap} 个工位已满{usage_part}，已排队等待任一窗口释放后秒补"
                        + ("（点击顶栏工位切更大宫格如全屏 8/12/16 宫格可多开更多工位！）" if cap < 16 else "")
                    )
                self._lease_wait_timer.start()
                return 0
            if dock_free < take:
                dock_clamped = True
                self._set_dock_waiting(True)
                cap = self.dock_manager.max_slots
                from services.browser_dock_manager import get_dock_mode_label
                mode_lbl = get_dock_mode_label(self.dock_manager.mode)
                usage_txt = self.dock_manager.describe_usage() if hasattr(self.dock_manager, "describe_usage") else ""
                usage_part = f"（当前占用：{usage_txt}）" if usage_txt else ""
                if self._last_dock_wait_log_at <= 0.0 or (now_mono - self._last_dock_wait_log_at) >= 30.0:
                    self._last_dock_wait_log_at = now_mono
                    self.log_signal.emit(
                        f"⚠️ [工位限流] 本模块计划同时开 {want} 个浏览器，但当前「{mode_lbl}」仅剩 {dock_free}/{cap} 个空位{usage_part}，"
                        f"本次先开 {dock_free} 个，其余 {take - dock_free} 个排队等待！"
                        + ("如需同时跑满并发，请点击顶栏工位按钮切更大宫格（如全屏 12/16 宫格）或暂停固定工位。" if cap < 16 else "")
                    )
                take = dock_free
            else:
                self._set_dock_waiting(False)
                self._last_dock_wait_log_at = 0.0

        extra_busy = find_other_platform_busy_profiles(self.model, self.plugin_server, self.platform)
        if self.lease_manager is not None:
            acquired, busy_skipped, busy_labels = self.lease_manager.acquire_available(
                ready_cands,
                take,
                owner_id=self._owner_id,
                owner_label=self._effective_owner_label(),
                platform=self.platform,
                extra_busy_reasons=extra_busy,
            )
        else:
            acquired = ready_cands[:take]
            busy_skipped = []
            busy_labels = []

        if acquired:
            acquired, dock_overflow = self._reserve_dock_slots_for_profiles(acquired)
            if dock_overflow:
                self._set_dock_waiting(True)
            if not acquired:
                self._set_dock_waiting(True)
                cap = self.dock_manager.max_slots
                if active_cnt == 0:
                    self._set_state(
                        self.WAITING_LEASE,
                        f"⏳ 全局 {cap} 宫格工位已满，排队等待窗口释放...",
                    )
                self._lease_wait_timer.start()
                return 0

        if not acquired:
            if min_delay_sec is not None:
                self._rolling_requeue_timer.start(max(150, int(round(min_delay_sec * 1000)) + 80))
            who = "、".join(busy_labels) if busy_labels else "其他任务"
            wait_cnt = len(busy_skipped) or len(ready_cands)
            if active_cnt == 0:
                self._set_state(
                    self.WAITING_LEASE,
                    f"⏳ 等待空闲分身：{wait_cnt} 个分身正被「{who}」占用...",
                )
            if self._last_lease_wait_log_at <= 0.0 or (now_mono - self._last_lease_wait_log_at) >= 30.0:
                self._last_lease_wait_log_at = now_mono
                self.log_signal.emit(
                    f"⏳ [单窗调度] 当前备选 {wait_cnt} 个分身正被「{who}」占用，自动错开等待释放后立即补位..."
                )
            self._lease_wait_timer.start()
            return 0

        self._last_lease_wait_log_at = 0.0
        acq_ids = {str(p.get("id") or "").strip() for p in acquired if p.get("id")}
        acq_objs = {id(p) for p in acquired}
        if use_reserve:
            self._rolling_reserve_profiles = [
                p for p in self._rolling_reserve_profiles
                if id(p) not in acq_objs and (not p.get("id") or str(p.get("id")).strip() not in acq_ids)
            ]
            if not self._rolling_reserve_announced:
                self._rolling_reserve_announced = True
                self.log_signal.emit(
                    "💎 [高积分兜底启用] 全部账号首轮免费额度已调度完毕，仍有剩余待生成任务，现按单轮积分上限从高积分兜底池轮流补刀！"
                )
        else:
            self._remaining_profiles = [
                p for p in self._remaining_profiles
                if id(p) not in acq_objs and (not p.get("id") or str(p.get("id")).strip() not in acq_ids)
            ]
        for prof in acquired:
            pid = str(prof.get("id") or "").strip()
            self._rolling_requeue_ready_at.pop(pid, None)
            self._cur_wave_profiles.append(prof)
            if pid and pid not in self._leased_cur_pids:
                self._leased_cur_pids.append(pid)
            self._rolling_launch_queue.append(prof)

        if min_delay_sec is not None and (free_slots - len(acquired)) > 0:
            self._rolling_requeue_timer.start(max(150, int(round(min_delay_sec * 1000)) + 80))
        if (busy_skipped or dock_clamped) and (free_slots - len(acquired)) > 0:
            self._lease_wait_timer.start()

        self._set_state(self.RUNNING_WAVE, self._rolling_status_text())
        if not self._rolling_launch_timer.isActive():
            self._launch_next_rolling()
        return len(acquired)

    def _is_serial_cold_launch_platform(self) -> bool:
        """Muse 启动期间若被遮住未激活会一直转圈：强制串行闭环（打开 → 激活/点击 → 归位 → 连接就绪 → 再开下一个）。"""
        return str(self.platform or "").strip().lower() == "muse"

    def _wake_connecting_muse_window(self, entry: dict) -> None:
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        prof = entry.get("profile") or {}
        pid = str(entry.get("pid") or "").strip()
        pdir = str(prof.get("profile_dir") or "").strip()
        ud = str(prof.get("user_data_dir") or "").strip()
        iid = str(prof.get("instance_id") or "").strip()
        rect = None
        if self.dock_manager is not None and pid:
            try:
                slot = self.dock_manager.get_slot_for_profile(pid)
                if isinstance(slot, dict) and slot.get("slot_index") is not None:
                    rect = self.dock_manager.get_slot_rect(int(slot["slot_index"]))
            except Exception:
                rect = None

        def _do_wake():
            try:
                from services import browser_closer as bc
                hits = []
                if iid:
                    hits = bc.find_windows_by_title_token(f"[{iid}")
                if not hits and pdir:
                    hits = bc.find_windows_by_profile_dir(pdir, ud)
                if hits:
                    bc.activate_and_click_window(hits[0], rect=rect)
            except Exception:
                pass

        try:
            from services import browser_closer as bc
            bc.submit_win32_window_job(_do_wake)
        except Exception:
            pass

    def _launch_next_rolling(self):
        if not self._rolling_pool or self.state not in (self.RUNNING_WAVE, self.WAITING_LEASE):
            return
        if not self._rolling_launch_queue:
            return
        serial_cold = self._is_serial_cold_launch_platform()
        if serial_cold and self._rolling_connecting:
            # 严格等待上一台 Muse 完成「打开 → 激活 → 归位 → 连接就绪」后再拉起下一台
            return
        prof = self._rolling_launch_queue[0]
        if self.stagger_sec > 0.0 and self.launcher_fn is launch_browser_profile:
            try:
                from services.browser_coordinator import get_browser_coordinator

                allowed_cold, retry_after = get_browser_coordinator().try_acquire_cold_launch_permit(
                    max_concurrent_launching=(1 if serial_cold else 2),
                    min_gap_sec=(
                        max(2.2, float(self.stagger_sec or 2.2))
                        if serial_cold
                        else max(1.8, float(self.stagger_sec or 2.2))
                    ),
                )
                if not allowed_cold:
                    self._rolling_launch_timer.start(max(250, int(round(retry_after * 1000))))
                    return
            except Exception:
                pass
        self._rolling_launch_queue.pop(0)
        pid = str(prof.get("id") or "").strip()
        label = prof.get("remark") or prof.get("display_name") or prof.get("profile_dir") or pid
        pre_cids = {c.get("client_id", "") for c in self._online_platform_clients() if c.get("client_id")}
        target_url = self.model.get_effective_url(prof, self.platform)
        ok, msg = self._call_launcher(prof, target_url)
        if ok:
            self._rolling_launched_total += 1
            self._rolling_connecting.append({
                "profile": prof,
                "pid": pid,
                "launched_at": time.monotonic(),
                "pre_cids": pre_cids,
                "matched_cid": "",
                "matched_at": 0.0,
                "wake_attempts": 0,
                "last_wake_at": 0.0,
            })
            serial_note = "（串行等激活连接就绪后再开下一个）" if serial_cold else ""
            self.log_signal.emit(
                f"   🌐 [单窗启动 #{self._rolling_launched_total}] 已拉起 [{label}] → {target_url}{serial_note}"
                f"（当前槽位 {self.rolling_active_count()}/{self.wave_size}，池余 {len(self._remaining_profiles)}）"
            )
            self._set_state(self.RUNNING_WAVE, self._rolling_status_text())
            if not self._rolling_poll_timer.isActive():
                self._rolling_poll_timer.start()
            self._poll_rolling_connections()
        else:
            self.log_signal.emit(f"   ❌ [单窗启动] 拉起 [{label}] 失败：{msg}，立即跳过并补开下一个分身")
            self._release_single_rolling_slot(pid, prof, cid="", close_browser=False, reason="拉起失败")
            self._rolling_fill_slots()

        if (
            not serial_cold
            and self._rolling_launch_queue
            and self._rolling_pool
            and self.state in (self.RUNNING_WAVE, self.WAITING_LEASE)
        ):
            delay_ms = max(0, int(round(self.stagger_sec * 1000)))
            if delay_ms > 0:
                self._rolling_launch_timer.start(delay_ms)
            else:
                self._launch_next_rolling()

    def _poll_rolling_connections(self):
        if not self._rolling_pool or self.state not in (self.RUNNING_WAVE, self.WAITING_LEASE) or not self._rolling_connecting:
            self._rolling_poll_timer.stop()
            return

        online = self._online_platform_clients()
        used_cids = set(self._rolling_cid_to_pid.keys())
        now_mono = time.monotonic()

        matched_map: dict[int, str] = {}
        connecting_pids = {str(e.get("pid") or "").strip() for e in self._rolling_connecting if e.get("pid")}
        # Pass 1: 精确匹配（instance_id / launch_profile_id / email），绝不抢占其他并发调度器已绑定的窗口
        for idx, entry in enumerate(self._rolling_connecting):
            pid = entry["pid"]
            for c in online:
                cid = str(c.get("client_id") or "")
                if not cid or cid in used_cids:
                    continue
                if self._is_client_owned_by_other_scheduler(c, allowed_pids=connecting_pids):
                    continue
                mp = self.model.match_client_to_profile(c)
                if mp and str(mp.get("id") or "") == pid:
                    matched_map[idx] = cid
                    used_cids.add(cid)
                    break

        # Pass 2: 兜底匹配本窗拉起后新上线的同平台客户端（绝不抢占属于其他分身或其他并发模块的客户端）
        for idx, entry in enumerate(self._rolling_connecting):
            if idx in matched_map:
                continue
            pid = entry["pid"]
            pre_cids = entry.get("pre_cids") or set()
            for c in online:
                cid = str(c.get("client_id") or "")
                if not cid or cid in pre_cids or cid in used_cids:
                    continue
                if self._is_client_owned_by_other_scheduler(c, allowed_pids={pid}):
                    continue
                mp = self.model.match_client_to_profile(c)
                if mp and mp.get("id") and str(mp.get("id")) != pid:
                    continue
                matched_map[idx] = cid
                used_cids.add(cid)
                break

        still_connecting: list[dict] = []
        ready_emits: list[tuple[str, dict]] = []
        timed_out: list[dict] = []
        serial_cold = self._is_serial_cold_launch_platform()
        online_by_cid = {str(c.get("client_id") or ""): c for c in online if c.get("client_id")}

        for idx, entry in enumerate(self._rolling_connecting):
            pid = entry["pid"]
            prof = entry["profile"]
            cid = matched_map.get(idx, "") or str(entry.get("matched_cid") or "")
            if cid and cid in online_by_cid:
                if not entry.get("matched_cid"):
                    entry["matched_cid"] = cid
                    entry["matched_at"] = now_mono
                    if self.dock_manager is not None:
                        self.dock_manager.bind_client(
                            cid,
                            profile_id=pid,
                            instance_id=str(prof.get("instance_id") or ""),
                            platform=self.platform,
                            allow_assign=False,
                        )
                        if self.plugin_server and callable(getattr(self.plugin_server, "snap_and_zoom_client", None)):
                            try:
                                self.plugin_server.snap_and_zoom_client(cid, allow_assign=False, raise_no_activate=True, retries=False)
                            except Exception:
                                pass
                c_obj = online_by_cid[cid]
                if serial_cold:
                    muse_unusable = (c_obj.get("logged_in") is False) or (c_obj.get("muse_cooldown") is True)
                    page_ready = c_obj.get("page_ready", True) is not False
                    matched_elapsed = now_mono - float(entry.get("matched_at") or now_mono)
                    if not (page_ready or muse_unusable or matched_elapsed >= 12.0):
                        if now_mono - float(entry.get("last_wake_at") or 0.0) >= 3.5:
                            entry["last_wake_at"] = now_mono
                            entry["wake_attempts"] = int(entry.get("wake_attempts") or 0) + 1
                            if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                                try:
                                    self.plugin_server.send_rpc_action(
                                        cid, "locate_browser", {"seconds": 2, "silent": True, "wake_hydrate": True}
                                    )
                                    self.plugin_server.send_rpc_action(cid, "get_points", {})
                                except Exception:
                                    pass
                            self._wake_connecting_muse_window(entry)
                        still_connecting.append(entry)
                        continue
                self._rolling_active[pid] = {"profile": prof, "pid": pid, "cid": cid}
                self._rolling_cid_to_pid[cid] = pid
                self._wave_matched[pid] = cid
                if self.dock_manager is not None and not serial_cold:
                    self.dock_manager.bind_client(
                        cid,
                        profile_id=pid,
                        instance_id=str(prof.get("instance_id") or ""),
                        platform=self.platform,
                        allow_assign=False,
                    )
                    if self.plugin_server and callable(getattr(self.plugin_server, "snap_and_zoom_client", None)):
                        try:
                            self.plugin_server.snap_and_zoom_client(cid, allow_assign=False, raise_no_activate=True, retries=True)
                        except Exception:
                            pass
                ready_emits.append((cid, prof))
            elif (now_mono - float(entry.get("launched_at") or now_mono)) >= self.connect_timeout_sec:
                timed_out.append(entry)
            else:
                if (
                    serial_cold
                    and not entry.get("matched_cid")
                    and (now_mono - float(entry.get("launched_at") or now_mono)) >= 2.5
                    and (now_mono - float(entry.get("last_wake_at") or 0.0)) >= 3.5
                    and int(entry.get("wake_attempts") or 0) < 4
                ):
                    entry["last_wake_at"] = now_mono
                    entry["wake_attempts"] = int(entry.get("wake_attempts") or 0) + 1
                    self._wake_connecting_muse_window(entry)
                still_connecting.append(entry)

        self._rolling_connecting = still_connecting
        if not self._rolling_connecting:
            self._rolling_poll_timer.stop()

        if ready_emits or timed_out:
            self._set_state(self.RUNNING_WAVE, self._rolling_status_text())

        for cid, prof in ready_emits:
            label = prof.get("remark") or prof.get("display_name") or prof.get("profile_dir") or cid
            self.log_signal.emit(
                f"✅ [单窗就绪] 分身 [{label}] 已连线 ({cid})，立即独立派发任务"
                f"（在线 {len(self._rolling_active)}/{self.wave_size}，池余 {len(self._remaining_profiles)}）"
            )
            self.client_ready.emit(cid, prof)

        if timed_out:
            for entry in timed_out:
                prof = entry["profile"]
                pid = entry["pid"]
                label = prof.get("remark") or prof.get("display_name") or prof.get("profile_dir") or pid
                self.log_signal.emit(
                    f"⚠️ [单窗超时] 分身 [{label}] 等待 {int(self.connect_timeout_sec)}s 未连线，"
                    "立即单独关闭该窗口并开启下一个分身补位（不影响其他正在运行的浏览器）"
                )
                self._release_single_rolling_slot(pid, prof, cid="", close_browser=True, reason="上线超时")
            self._rolling_fill_slots()
        elif (
            serial_cold
            and not self._rolling_connecting
            and self._rolling_pool
            and self.state in (self.RUNNING_WAVE, self.WAITING_LEASE)
        ):
            if self._rolling_launch_queue and not self._rolling_launch_timer.isActive():
                # 上一台 Muse 已完成「打开 → 激活 → 归位 → 连接就绪」，立即启动队列中的下一台 Muse！
                if self.stagger_sec > 0.0:
                    self._rolling_launch_timer.start(400)
                else:
                    self._launch_next_rolling()
            elif ready_emits and (self._remaining_profiles or self._rolling_reserve_profiles):
                if self.stagger_sec > 0.0:
                    QTimer.singleShot(400, self._rolling_fill_slots)
                else:
                    self._rolling_fill_slots()

    def _release_single_rolling_slot(
        self,
        pid: str,
        prof: dict | None,
        *,
        cid: str = "",
        close_browser: bool = True,
        reason: str = "",
    ) -> bool:
        pid_s = str(pid or "").strip()
        cid_s = str(cid or "").strip()
        if pid_s:
            act = self._rolling_active.pop(pid_s, None)
            if act:
                if not cid_s:
                    cid_s = str(act.get("cid") or "")
                if prof is None:
                    prof = act.get("profile")
            self._rolling_connecting = [e for e in self._rolling_connecting if str(e.get("pid") or "") != pid_s]
            self._rolling_launch_queue = [p for p in self._rolling_launch_queue if str(p.get("id") or "") != pid_s]
            self._cur_wave_profiles = [p for p in self._cur_wave_profiles if str(p.get("id") or "") != pid_s]
            prev_cid = self._wave_matched.pop(pid_s, "")
            if prev_cid and not cid_s:
                cid_s = prev_cid
        if cid_s:
            self._rolling_cid_to_pid.pop(cid_s, None)

        closed_ok = False
        if close_browser and isinstance(prof, dict):
            label = prof.get("remark") or prof.get("display_name") or prof.get("profile_dir") or pid_s or cid_s
            safe, busy_reason = is_profile_safe_to_close(
                prof,
                owner_id=self._owner_id,
                own_platform=self.platform,
                plugin_server=self.plugin_server,
                model=self.model,
                lease_manager=self.lease_manager,
            )
            if not safe:
                self.log_signal.emit(
                    f"🛡️ [单窗保护] 分身 [{label}] 正被「{busy_reason}」使用，跳过关窗以防中断其他模块"
                )
            else:
                ok, _msg = self.closer_fn(prof, self.plugin_server, cid_s)
                closed_ok = bool(ok)

        if pid_s:
            if pid_s in self._leased_cur_pids:
                self._leased_cur_pids = [x for x in self._leased_cur_pids if x != pid_s]
            if self.lease_manager is not None:
                self.lease_manager.release_profiles([pid_s], owner_id=self._owner_id)
            if self.dock_manager is not None:
                self.dock_manager.release_slot_by_profile(pid_s, owner_id=self._owner_id, client_id=cid_s, force=True)
        elif cid_s and self.dock_manager is not None:
            self.dock_manager.release_slot_by_client(cid_s, force=True)
        self.slot_closed.emit(cid_s, pid_s, str(reason or ""))
        return closed_ok

    def complete_single_client(
        self,
        cid: str = "",
        *,
        pid: str = "",
        reason: str = "任务完成",
        close_browser: bool | None = None,
        requeue_profile: bool = False,
        max_requeues: int | None = None,
        requeue_to_reserve: bool = False,
    ) -> dict:
        """
        单窗动态并发核心接口：
        任意 1 个浏览器完成任务、达今日额度、未登录或遇到异常时，立即单独关闭该 1 个浏览器并释放其租约，
        同时立即从备选池开启下一个浏览器顶上，始终维持 <= max_online 个并发在线，绝不拖累其他浏览器！
        """
        if not self._rolling_pool or self.state not in (self.RUNNING_WAVE, self.WAITING_LEASE):
            return {"closed": False, "already_closed": True, "requeued": False, "launched": 0}

        cid_s = str(cid or "").strip()
        pid_s = str(pid or "").strip()
        if not pid_s and cid_s:
            pid_s = str(self._rolling_cid_to_pid.get(cid_s) or "").strip()
        if not pid_s and cid_s and self.plugin_server and callable(getattr(self.plugin_server, "get_client", None)):
            try:
                c_live = self.plugin_server.get_client(cid_s)
                if isinstance(c_live, dict):
                    lpid = str(c_live.get("launch_profile_id") or "").strip()
                    if lpid and (lpid in self._rolling_active or any(str(e.get("pid") or "") == lpid for e in self._rolling_connecting)):
                        pid_s = lpid
                    elif self.model is not None:
                        mp = self.model.match_client_to_profile(c_live)
                        mp_id = str((mp or {}).get("id") or "").strip()
                        if mp_id and (mp_id in self._rolling_active or any(str(e.get("pid") or "") == mp_id for e in self._rolling_connecting)):
                            pid_s = mp_id
            except Exception:
                pass
        prof = None
        if pid_s and pid_s in self._rolling_active:
            entry = self._rolling_active[pid_s]
            prof = entry.get("profile")
            if not cid_s:
                cid_s = str(entry.get("cid") or "")
        if prof is None and pid_s:
            for e in self._rolling_connecting:
                if str(e.get("pid") or "") == pid_s:
                    prof = e.get("profile")
                    break
        if prof is None and cid_s:
            prof, found_pid = self._find_wave_profile_for_cid(cid_s)
            if found_pid and not pid_s:
                pid_s = found_pid

        if prof is None and not pid_s:
            if close_browser is True and cid_s:
                try:
                    if self.plugin_server and callable(getattr(self.plugin_server, "close_client_browser", None)):
                        self.plugin_server.close_client_browser(cid_s)
                except Exception:
                    pass
                if self.dock_manager is not None:
                    self.dock_manager.release_slot_by_client(cid_s, force=True)
            return {"closed": False, "already_closed": True, "requeued": False, "launched": 0}

        label = (
            (prof.get("remark") or prof.get("display_name") or prof.get("profile_dir") or pid_s or cid_s)
            if isinstance(prof, dict) else (pid_s or cid_s)
        )
        should_close = self.auto_close_wave if close_browser is None else bool(close_browser)
        closed_ok = self._release_single_rolling_slot(
            pid_s,
            prof,
            cid=cid_s,
            close_browser=should_close,
            reason=reason,
        )
        self._rolling_completed_total += 1

        requeued = False
        if requeue_profile and isinstance(prof, dict) and pid_s:
            rq_cnt = int(self._rolling_requeue_counts.get(pid_s, 0) or 0)
            still_eligible = (not callable(self._profile_filter_fn)) or bool(self._profile_filter_fn(prof))
            eff_max_rq = 2 if max_requeues is None else int(max_requeues)
            within_cap = (eff_max_rq <= 0) or (rq_cnt < eff_max_rq)
            if within_cap and still_eligible:
                self._rolling_requeue_counts[pid_s] = rq_cnt + 1
                requeue_delay = max(4.0 if self.platform == "flow" else 2.5, float(self.cooldown_sec or 3.0))
                self._rolling_requeue_ready_at[pid_s] = time.monotonic() + requeue_delay
                if requeue_to_reserve:
                    self._rolling_reserve_profiles = [
                        x for x in self._rolling_reserve_profiles if str(x.get("id") or "").strip() != pid_s
                    ]
                    self._rolling_reserve_profiles.append(dict(prof))
                else:
                    self._remaining_profiles.append(dict(prof))
                requeued = True

        why = f"（{reason}）" if reason else ""
        action_word = "已单独关闭" if should_close else "已结束回收（按配置保留窗口）"
        res_cnt = len(self._rolling_reserve_profiles)
        pool_tail = f"池余 {len(self._remaining_profiles)}" + (f" · 兜底 {res_cnt}" if res_cnt > 0 else "")
        if requeued and requeue_to_reserve:
            self.log_signal.emit(
                f"💎 [高积分兜底候补] {action_word} [{label}]{why}，本轮额已完成，剩余高积分已排入兜底池（全部普通号首轮用尽后才启用；"
                f"当前槽位 {self.rolling_active_count()}/{self.wave_size}，{pool_tail}）"
            )
        elif requeued:
            self.log_signal.emit(
                f"♻️ [单窗回收] {action_word} [{label}]{why}，该账号仍有剩余额度，已排回队列末尾稍后新开干净窗口"
                f"（当前槽位 {self.rolling_active_count()}/{self.wave_size}，{pool_tail}）"
            )
        else:
            self.log_signal.emit(
                f"🧹 [单窗完成] {action_word} [{label}]{why}"
                f"（当前槽位 {self.rolling_active_count()}/{self.wave_size}，{pool_tail}）"
            )

        # 跨模块公平让位：若当前有其他模块（如故事视频 / 全自动生图 / 全局托管）正在排队等待全局工位，
        # 主动让出 150ms 窗口（同时屏蔽自身 slots_changed 抢先唤醒），让等待中的兄弟模块（30ms 唤醒）优先接走刚释放的空位，
        # 彻底杜绝先初始化的模块 0ms/50ms 连续回抢饿死其他模块！
        other_waiting = bool(
            self.dock_manager is not None
            and getattr(self.dock_manager, "enabled", False)
            and hasattr(self.dock_manager, "has_other_waiters")
            and self.dock_manager.has_other_waiters(self._owner_id)
        )
        if other_waiting:
            launched = 0
            self._fair_yield_until = time.monotonic() + 0.15
            self._rolling_requeue_timer.start(165)
        else:
            launched = self._rolling_fill_slots()
        return {
            "closed": closed_ok,
            "already_closed": False,
            "requeued": requeued,
            "launched": launched,
            "pid": pid_s,
            "cid": cid_s,
        }

    def recheck_rolling_slots(self) -> int:
        if not self._rolling_pool or self.state not in (self.RUNNING_WAVE, self.WAITING_LEASE):
            return 0
        return self._rolling_fill_slots()

    def get_profile_for_client(self, cid: str) -> tuple[dict | None, str]:
        """根据在线/刚断开的 client_id 查找当前调度器对应的浏览器分身配置与 profile_id。"""
        cid_s = str(cid or "").strip()
        if not cid_s:
            return None, ""
        pid_s = str(self._rolling_cid_to_pid.get(cid_s) or "").strip()
        if pid_s:
            act = self._rolling_active.get(pid_s)
            if isinstance(act, dict) and isinstance(act.get("profile"), dict):
                return act["profile"], pid_s
            for e in self._rolling_connecting:
                if str(e.get("pid") or "").strip() == pid_s and isinstance(e.get("profile"), dict):
                    return e["profile"], pid_s
        for p_key, act in list(self._rolling_active.items()):
            if isinstance(act, dict) and str(act.get("cid") or "").strip() == cid_s:
                return act.get("profile"), str(p_key)
        return self._find_wave_profile_for_cid(cid_s)

    def close_client_for_reopen(self, cid: str, *, reason: str = "") -> dict:
        """
        关窗重开重试专用（保留槽位与占用锁，绝不提前丢弃原分身）：
        仅关闭当前异常浏览器，等待调用方冷却后原位重开同一分身。
        """
        cid_s = str(cid or "").strip()
        prof, pid_s = self.get_profile_for_client(cid_s)
        if not isinstance(prof, dict):
            return {"closed": False, "protected": False, "profile": None, "pid": pid_s, "reason": "未找到分身配置"}

        label = prof.get("remark") or prof.get("display_name") or prof.get("profile_dir") or pid_s or cid_s
        safe, busy_reason = is_profile_safe_to_close(
            prof,
            owner_id=self._owner_id,
            own_platform=self.platform,
            plugin_server=self.plugin_server,
            model=self.model,
            lease_manager=self.lease_manager,
        )
        if not safe:
            self.log_signal.emit(
                f"🛡️ [关窗重开保护] 分身 [{label}] 正被「{busy_reason}」使用，跳过关窗以防中断其他模块"
            )
            return {"closed": False, "protected": True, "profile": prof, "pid": pid_s, "reason": busy_reason}

        # 关窗重开前标记工位为 reopening，确保重开后回到完全相同的固定工位
        if self.dock_manager is not None:
            self.dock_manager.mark_reopening(pid_s, client_id=cid_s)

        ok, msg = self.closer_fn(prof, self.plugin_server, cid_s)
        if cid_s:
            self._rolling_cid_to_pid.pop(cid_s, None)
        if pid_s:
            if self._rolling_pool:
                if pid_s in self._rolling_active and isinstance(self._rolling_active[pid_s], dict):
                    self._rolling_active[pid_s]["cid"] = ""
                    self._rolling_active[pid_s]["reopening"] = True
                else:
                    self._rolling_active[pid_s] = {"profile": prof, "pid": pid_s, "cid": "", "reopening": True}
            if self._wave_matched.get(pid_s) == cid_s:
                self._wave_matched[pid_s] = ""
        why = f"（{reason}）" if reason else ""
        self.log_signal.emit(f"🔄 [关窗重开] 已关闭异常浏览器 [{label}]{why}，等待冷却后重新打开该浏览器重试...")
        return {"closed": bool(ok), "protected": False, "profile": prof, "pid": pid_s, "reason": str(msg or "")}

    def relaunch_reopen_profile(self, pid: str, prof: dict, *, target_url: str = "") -> tuple[bool, str]:
        """重新拉起同一分身浏览器用于关窗重开重试。"""
        if not isinstance(prof, dict):
            return False, "分身配置无效"
        url = str(target_url or "").strip() or (
            self.model.get_effective_url(prof, self.platform) if self.model else ""
        )
        ok, msg = self._call_launcher(prof, url, allow_reuse_existing=False)
        return bool(ok), str(msg or "")

    def bind_reopened_client(self, pid: str, prof: dict, new_cid: str) -> None:
        """将重开后重新连线的新 client_id 绑定回原分身槽位，确保后续完单或跳过时能正常回收关窗。"""
        pid_s = str(pid or "").strip()
        cid_s = str(new_cid or "").strip()
        if not pid_s or not cid_s or not isinstance(prof, dict):
            return
        if self._rolling_pool:
            self._rolling_active[pid_s] = {"profile": prof, "pid": pid_s, "cid": cid_s, "reopening": False}
            self._rolling_cid_to_pid[cid_s] = pid_s
        self._wave_matched[pid_s] = cid_s
        if not any(str(p.get("id") or "").strip() == pid_s for p in self._cur_wave_profiles):
            self._cur_wave_profiles.append(prof)

    def abort_reopen_slot(
        self,
        pid: str,
        prof: dict | None,
        *,
        cid: str = "",
        close_browser: bool = True,
        reason: str = "",
    ) -> None:
        """重开失败或连线超时时释放该保留槽位，避免卡死并发计数或泄露分身占用锁。"""
        if self._rolling_pool:
            self._release_single_rolling_slot(
                pid, prof, cid=cid, close_browser=close_browser, reason=reason
            )
            if self.dock_manager is not None and pid:
                self.dock_manager.release_slot_by_profile(str(pid), owner_id=self._owner_id, force=True)
            self._rolling_completed_total += 1
            if self.state in (self.RUNNING_WAVE, self.WAITING_LEASE):
                self._rolling_fill_slots()
            return
        if isinstance(prof, dict):
            pid_s = str(pid or prof.get("id") or "").strip()
            if close_browser:
                self._close_single_wave_profile(prof, cid, reason=reason)
            else:
                self._cur_wave_profiles = [p for p in self._cur_wave_profiles if str(p.get("id") or "").strip() != pid_s]
                if pid_s:
                    self._wave_matched.pop(pid_s, None)
                    if pid_s in self._leased_cur_pids:
                        self._leased_cur_pids = [x for x in self._leased_cur_pids if x != pid_s]
                    if self.lease_manager is not None:
                        self.lease_manager.release_profiles([pid_s], owner_id=self._owner_id)
            if self.dock_manager is not None and pid_s:
                self.dock_manager.release_slot_by_profile(pid_s, owner_id=self._owner_id, force=True)

    def notify_wave_tasks_done(self, stop_after_close: bool = False):
        if self._rolling_pool:
            # 单窗滚动模式下由 complete_single_client 逐窗回收与补位；若被兜底调用则只触发一次空位/结束复检
            self.recheck_rolling_slots()
            return
        if self.state not in (self.RUNNING_WAVE, self.WAITING_CONNECT):
            return
        self._poll_timer.stop()
        self._clear_replacements()
        self._stop_after_close = bool(stop_after_close)

        if self.auto_close_wave:
            self._set_state(
                self.CLOSING_WAVE,
                f"🧹 第 {self.wave_idx}/{self.total_waves} 批已完成，正在关闭本批 {len(self._cur_wave_profiles)} 个浏览器...",
            )
            closed_cnt = 0
            protected_cnt = 0
            for prof in self._cur_wave_profiles:
                pid = prof.get("id") or ""
                cid = self._wave_matched.get(pid, "")
                safe, busy_reason = is_profile_safe_to_close(
                    prof,
                    owner_id=self._owner_id,
                    own_platform=self.platform,
                    plugin_server=self.plugin_server,
                    model=self.model,
                    lease_manager=self.lease_manager,
                )
                if not safe:
                    protected_cnt += 1
                    label = prof.get("remark") or prof.get("display_name") or prof.get("profile_dir") or pid
                    self.log_signal.emit(
                        f"🛡️ [第 {self.wave_idx}/{self.total_waves} 批] 保护分身 [{label}]：正被「{busy_reason}」使用，已跳过关窗以防中断其他任务"
                    )
                    continue
                ok, _msg = self.closer_fn(prof, self.plugin_server, cid)
                if ok:
                    closed_cnt += 1
            prot_note = f"（已保护跳过 {protected_cnt} 个正被其他模块使用的分身）" if protected_cnt > 0 else ""
            self.log_signal.emit(
                f"🧹 [第 {self.wave_idx}/{self.total_waves} 批] 已向 {closed_cnt}/{len(self._cur_wave_profiles)} 个浏览器发送关闭指令{prot_note}"
            )
        else:
            self.log_signal.emit(f"ℹ️ [第 {self.wave_idx}/{self.total_waves} 批] 本批完成（按配置保留浏览器窗口）")

        delay_ms = max(50, int(round(self.cooldown_sec * 1000)))
        self._cooldown_timer.start(delay_ms)

    def _after_wave_cooldown(self):
        if self.state not in (self.CLOSING_WAVE, self.RUNNING_WAVE, self.WAITING_CONNECT):
            return
        # 冷却结束后立即释放本批浏览器占用锁与固定工位，允许其他并发模块接力使用
        self._release_cur_wave_leases()
        if self.dock_manager is not None:
            self.dock_manager.release_owner(self._owner_id)
        rem_need = self._query_max_browsers()
        if self._stop_after_close or not self._remaining_profiles or (rem_need is not None and rem_need <= 0):
            self.total_waves = max(self.wave_idx, self.total_waves if (not self._stop_after_close and rem_need is None) else self.wave_idx)
            msg = f"🎉 分批启停执行完成（共完成 {self.wave_idx}/{self.total_waves} 批）"
            self._finish_all(True, msg)
            return
        self._start_next_wave()

    def _finish_all(self, ok: bool, summary: str):
        self._launch_timer.stop()
        self._poll_timer.stop()
        self._cooldown_timer.stop()
        self._lease_wait_timer.stop()
        self._clear_replacements()
        self._clear_rolling_state()
        self._wave_initial_count = 0
        self._lease_resume_pending = False
        if self.lease_manager is not None:
            self.lease_manager.release_owner(self._owner_id)
        if self.dock_manager is not None:
            self.dock_manager.release_owner(self._owner_id)
        self._sync_coordinator_unregister()
        self._leased_cur_pids = []
        self._cur_wave_profiles = []
        self._wave_matched = {}
        self.waves = []
        self._remaining_profiles = []
        self._max_browsers_fn = None
        self._profile_filter_fn = None
        self._set_state(self.FINISHED, summary)
        self.log_signal.emit(summary)
        self.all_finished.emit(ok, summary)

    def stop_new_launches_only(self):
        """优雅收尾停止：仅停止启动新浏览器与排队补位，保留已在线运行中的分身直到在途视频完成或报错后自然回收。"""
        self._launch_timer.stop()
        self._rolling_launch_timer.stop()
        self._lease_wait_timer.stop()
        self._rolling_requeue_timer.stop()
        self._replace_launch_timer.stop()
        self._lease_resume_pending = False
        self._remaining_profiles = []
        self._rolling_reserve_profiles = []
        self._rolling_launch_queue = []
        self._launch_queue = []
        self._replacement_launch_queue = []
        self._pending_replacements = []
        self._set_dock_waiting(False)
        try:
            active_cnt = len(self._rolling_active) if getattr(self, "_rolling_pool", False) else len(self._wave_matched)
            get_browser_coordinator().update_demand(self._owner_id, desired_max=active_cnt, has_demand=False)
        except Exception:
            pass
        if self.is_active():
            self._set_state(self.RUNNING_WAVE, "⏳ 优雅收尾中：不再启动新浏览器，等待在途任务完成后回收")
            self.log_signal.emit("⏳ [优雅收尾] 已停止新浏览器启动与补位排队，保留当前运行中的窗口等待收尾")

    def stop(self, silent: bool = False):
        was_active = self.is_active()
        self._launch_timer.stop()
        self._poll_timer.stop()
        self._cooldown_timer.stop()
        self._lease_wait_timer.stop()
        self._clear_replacements()
        self._clear_rolling_state()
        self._wave_initial_count = 0
        self._lease_resume_pending = False
        if self.lease_manager is not None:
            self.lease_manager.release_owner(self._owner_id)
        if self.dock_manager is not None:
            self.dock_manager.release_owner(self._owner_id)
        self._sync_coordinator_unregister()
        self._leased_cur_pids = []
        self._cur_wave_profiles = []
        self._wave_matched = {}
        self.waves = []
        self._remaining_profiles = []
        self._max_browsers_fn = None
        self._profile_filter_fn = None
        self._launch_queue = []
        self._set_state(self.IDLE, "分批启停待机" if not was_active else "⏹ 分批启停已停止")
        if was_active and not silent:
            self.log_signal.emit("⏹ 已停止分批启停波次调度")
