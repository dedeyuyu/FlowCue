# -*- coding: utf-8 -*-
"""
Headless (Zero-PyQt6) Global Hosted Mode Orchestrator (`Flow` / `Vids` / `Flow→Vids Dual`) for FlowCue v3.0.

Key guarantees (100% parity with user rules):
  1. Flow mode: 0/1 Knapsack batch packing using exact 720P + 360P tiered points (`3s=3..10s=10, 11s=12..15s=20`).
  2. Vids mode: Strictly deduplicated segment allocation (25/browser normal, 150/browser Pro),
     opens ONLY `ceil(pending / quota)` browsers, marks monthly cooldown ONLY when a browser is assigned
     a full 25/150 quota, and binds every clip to its exact `<project_dir>/downloads/videos/<seg_key>.mp4` path!
  3. Dual mode (`dual`): Prioritizes Flow; once Flow tasks/browsers exhaust, seamlessly transitions to Vids.
  4. Single-Window Rolling & Multi-Browser Parallel timeouts:
     - Page load ready: 30s
     - Image upload: 60s
     - Detected generation error fail-fast: 5s (closes failed Browser A and rotates directly to Browser B!)
     - Normal generation max wait: 90s
  5. Post-task live Flow credit refresh (`get_points`) + persistence into `BrowserManagerModel.record_flow_points`!
  6. Clear Flow Media (`clear_flow_media`) strictly targets `platform="flow"` ONLY — NEVER clears Vids media!
  7. Single-task prompt integrity (`single_prompt=True`): newlines NEVER split a segment into multiple tasks!
"""
from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime
import math
from pathlib import Path
import re
import time
import uuid
from typing import Any

from backend.async_plugin_gateway import AsyncPluginGateway
from backend.browser_lease import BrowserProfileLeaseManager
from backend.event_bus import UIEventBus
from backend.headless_browser_ops import close_profile_os_sync, launch_profile_sync
from models.browser_manager_model import (
    BrowserManagerModel,
    DEFAULT_VIDS_NORMAL_MONTHLY_LIMIT,
    DEFAULT_VIDS_PRO_MONTHLY_LIMIT,
)
from models.config_manager import ConfigManager
from models.project_model import ProjectModel, parse_image_index
from models.storage_manager import StorageManager
from models.template_manager import TemplateManager
from services.text_processor import TextProcessor
from services.video_checker import VideoChecker

_IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
_PURE_IDX_RE = re.compile(r"^(?:FC)?0*(\d+)$", re.IGNORECASE)


def _list_project_images(project_path: Path) -> list[Path]:
    dl = project_path / "downloads"
    if not dl.is_dir():
        return []
    try:
        imgs = [p for p in dl.iterdir() if p.is_file() and p.suffix.lower() in _IMG_EXTS]
    except OSError:
        return []
    imgs.sort(key=lambda x: x.name)
    return imgs


def _match_image(explicit_name: str, all_imgs: list[Path]) -> Path | None:
    raw = str(explicit_name or "").strip().strip('"\'')
    if not raw or not all_imgs:
        return None
    clean = Path(raw.replace("\\", "/")).name.strip()
    if not clean:
        return None
    for img in all_imgs:
        if img.name == clean or img.name.lower() == clean.lower():
            return img
    stem = Path(clean).stem.lower()
    for img in all_imgs:
        if img.stem.lower() == stem:
            return img
    idx = parse_image_index(clean)
    if idx is None:
        m = _PURE_IDX_RE.match(stem or clean)
        if m:
            idx = int(m.group(1))
    if idx is not None:
        for img in all_imgs:
            if parse_image_index(img.name) == idx:
                return img
    return None


def _resolve_seg_image(idx: int, seg: dict[str, Any], all_imgs: list[Path]) -> str:
    if not all_imgs:
        return ""
    exp = str(seg.get("image_name") or "").strip()
    if exp:
        m = _match_image(exp, all_imgs)
        if m:
            return m.name
    for rn in ProjectModel.get_segment_reference_images(seg):
        m = _match_image(rn, all_imgs)
        if m:
            return m.name
    seg_key = str(seg.get("segment_key") or "").strip()
    km = re.match(r"^0*(\d+)", seg_key)
    eff_num = int(km.group(1)) if km else (idx + 1)
    s1, s2 = str(eff_num), f"{eff_num:02d}"
    for img in all_imgs:
        st = img.stem
        if st in (s1, s2) or st.startswith((f"{s1}_", f"{s2}_", f"{s1}-", f"{s2}-")):
            return img.name
    return all_imgs[0].name if len(all_imgs) == 1 else all_imgs[(eff_num - 1) % len(all_imgs)].name


def _compose_prompt(seg: dict[str, Any], tpl_content: str, motion_content: str, clean_text: str) -> str:
    custom_p = str(seg.get("custom_prompt") or "").strip()
    if custom_p:
        base = custom_p
    else:
        tpl_s = str(tpl_content or "{spanish_text}")
        mot_s = str(motion_content or "")
        base = re.sub(r" +", " ", tpl_s.replace("{spanish_text}", clean_text).replace("{camera_motion}", mot_s)).strip()
    constraints = str(seg.get("rework_constraints") or "").strip()
    if constraints and constraints not in base:
        sep = "\n" if "\n" in base else " "
        base = f"{base}{sep}{constraints}".strip()
    return base


def pack_points_knapsack(items: list[dict[str, Any]], capacity: int, max_items: int = 0) -> list[dict[str, Any]]:
    """Exact 0/1 knapsack packing maximizing points utilization under capacity & optional max_items."""
    cap = int(capacity or 0)
    if cap <= 0 or not items:
        return []
    eligible = [(i, int(it.get("points") or 0), it) for i, it in enumerate(items) if 0 < int(it.get("points") or 0) <= cap]
    if not eligible:
        # Handle 0-point models (e.g., Lower Priority 0pt) cleanly
        zeros = [it for it in items if int(it.get("points") or 0) == 0]
        return zeros[:max_items] if max_items > 0 else zeros
    eligible.sort(key=lambda x: (-x[1], x[0]))
    if sum(x[1] for x in eligible) <= cap and (max_items <= 0 or len(eligible) <= max_items):
        return [x[2] for x in eligible]

    dp: list[tuple[tuple[int, ...], tuple[int, ...]] | None] = [None] * (cap + 1)
    dp[0] = ((), ())
    for pos, (_i, cost, _it) in enumerate(eligible):
        for w in range(cap, cost - 1, -1):
            prev = dp[w - cost]
            if prev is None:
                continue
            if max_items > 0 and len(prev[1]) + 1 > max_items:
                continue
            cand = prev[0] + (cost,)
            cur = dp[w]
            if cur is None or cand > cur[0]:
                dp[w] = (cand, prev[1] + (pos,))
    for w in range(cap, 0, -1):
        if dp[w] is not None:
            return [eligible[p][2] for p in dp[w][1]]
    return []


class HostedOrchestrator:
    """Headless async orchestrator for Global Hosted Mode (Flow / Vids / Dual)."""

    def __init__(
        self,
        data_dir: Path,
        config_manager: ConfigManager,
        template_manager: TemplateManager,
        bm_model: BrowserManagerModel,
        gateway: AsyncPluginGateway,
        event_bus: UIEventBus,
        browser_leases: BrowserProfileLeaseManager | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.cm = config_manager
        self.tm = template_manager
        self.bm = bm_model
        self.gateway = gateway
        self.event_bus = event_bus
        self.browser_leases = browser_leases

        self._engine: str = "flow"  # "flow" | "vids" | "dual" | "muse"
        self._flow_group: str = "Flow分组"
        self._vids_group: str = "Vids分组"
        self._muse_group: str = "Muse分组"
        self._max_parallel_browsers: int = 5
        self._single_window_mode: bool = False
        self._low_points_first: bool = True
        self._max_tasks_per_browser: int = 0
        self._split_by_project: bool = False
        self._active_workspace_base: str = ""
        self._launched_profile_ids: set[str] = set()

        # Anti-sleep cruise & pre-upload state
        self._cruise_running: bool = False
        self._cruise_mode: str = "once"
        self._cruise_task: asyncio.Task[None] | None = None
        self._preupload_state: dict[str, Any] = {"status": "idle", "total": 0, "done": 0, "failed": [], "flipped": 0}

        # Tuned timeouts matching user specification
        self._page_load_timeout_sec: int = 30
        self._upload_timeout_sec: int = 60
        self._fail_fast_wait_sec: int = 5
        self._normal_gen_timeout_sec: int = 90

        self._batches: list[dict[str, Any]] = []
        self._is_running: bool = False
        self._stop_requested: bool = False
        self._active_by_batch: dict[str, dict[str, Any]] = {}
        self._logs: deque[dict[str, Any]] = deque(maxlen=300)

        self.gateway.add_hosted_listener(self._on_gateway_event)
        self.gateway.add_client_listener(self._on_client_change)

    def _log(self, text: str, level: str = "info") -> None:
        entry = {"ts": datetime.now().strftime("%H:%M:%S"), "level": level, "text": str(text)}
        self._logs.append(entry)
        self.event_bus.publish_threadsafe("hosted_log", {"entry": entry})

    def _publish_state(self) -> None:
        self.event_bus.publish_threadsafe("hosted_state", self.get_snapshot())

    def shutdown(self) -> None:
        self._stop_requested = True
        self._is_running = False
        self._cruise_running = False
        if self._cruise_task and not self._cruise_task.done():
            self._cruise_task.cancel()
        self._cruise_task = None
        if self.browser_leases:
            self.browser_leases.release_all("hosted_mode")

    def get_snapshot(self) -> dict[str, Any]:
        flow_clients = self.gateway.get_online_clients(platform="flow")
        vids_clients = self.gateway.get_online_clients(platform="vids")
        muse_clients = self.gateway.get_online_clients(platform="muse")
        all_clients = flow_clients + vids_clients + muse_clients
        enriched_clients = []
        for c in all_clients:
            prof = self.bm.match_client_to_profile(c)
            pid = str((prof or {}).get("id") or "")
            row = dict(c)
            row["profile_name"] = (prof or {}).get("display_name") or c.get("profile") or ""
            row["profile_id"] = pid
            row["groups"] = list((prof or {}).get("groups") or [])
            row["leased_by"] = self.browser_leases.get_owner(pid) if (self.browser_leases and pid) else ""
            enriched_clients.append(row)

        return {
            "is_running": self._is_running,
            "engine": self._engine,
            "flow_group": self._flow_group,
            "vids_group": self._vids_group,
            "muse_group": self._muse_group,
            "max_parallel_browsers": self._max_parallel_browsers,
            "single_window_mode": self._single_window_mode,
            "low_points_first": self._low_points_first,
            "max_tasks_per_browser": self._max_tasks_per_browser,
            "split_by_project": self._split_by_project,
            "active_workspace_base": self._active_workspace_base,
            "cruise_running": self._cruise_running,
            "cruise_mode": self._cruise_mode,
            "preupload_state": dict(self._preupload_state),
            "timeouts": {
                "page_load_sec": self._page_load_timeout_sec,
                "upload_sec": self._upload_timeout_sec,
                "fail_fast_sec": self._fail_fast_wait_sec,
                "normal_gen_sec": self._normal_gen_timeout_sec,
            },
            "online_clients": enriched_clients,
            "online_flow_count": len(flow_clients),
            "online_vids_count": len(vids_clients),
            "online_muse_count": len(muse_clients),
            "batches": self._batches,
            "logs": list(self._logs)[-100:],
        }

    def update_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        if "engine" in cfg and cfg["engine"] in ("flow", "vids", "dual", "muse"):
            self._engine = str(cfg["engine"])
        if "flow_group" in cfg:
            self._flow_group = str(cfg["flow_group"] or "")
        if "vids_group" in cfg:
            self._vids_group = str(cfg["vids_group"] or "")
        if "muse_group" in cfg:
            self._muse_group = str(cfg["muse_group"] or "")
        if "max_parallel_browsers" in cfg:
            self._max_parallel_browsers = max(1, min(30, int(cfg["max_parallel_browsers"] or 5)))
        if "single_window_mode" in cfg:
            self._single_window_mode = bool(cfg["single_window_mode"])
        if "low_points_first" in cfg:
            self._low_points_first = bool(cfg["low_points_first"])
        if "max_tasks_per_browser" in cfg:
            self._max_tasks_per_browser = max(0, min(200, int(cfg["max_tasks_per_browser"] or 0)))
        if "split_by_project" in cfg:
            self._split_by_project = bool(cfg["split_by_project"])
        if "active_workspace_base" in cfg:
            self._active_workspace_base = str(cfg["active_workspace_base"] or "")
        if "page_load_sec" in cfg:
            self._page_load_timeout_sec = max(10, min(120, int(cfg["page_load_sec"] or 30)))
        if "upload_sec" in cfg:
            self._upload_timeout_sec = max(15, min(180, int(cfg["upload_sec"] or 60)))
        if "fail_fast_sec" in cfg:
            self._fail_fast_wait_sec = max(2, min(60, int(cfg["fail_fast_sec"] or 5)))
        if "normal_gen_sec" in cfg:
            self._normal_gen_timeout_sec = max(30, min(300, int(cfg["normal_gen_sec"] or 90)))
        self._publish_state()
        return self.get_snapshot()

    def _collect_pending_tasks_for_projects(self, project_paths: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
        """Collects strictly deduplicated pending tasks across all given project paths with exact 360P/720P points."""
        self.cm.load()
        self.tm.load_all()
        tasks: list[dict[str, Any]] = []
        warnings: list[str] = []
        seen_keys: set[tuple[str, str]] = set()

        default_mode = getattr(self.cm, "default_generation_mode", "VIDEO_FRAMES")
        default_aspect = getattr(self.cm, "default_aspect_ratio", "9:16")
        default_model = getattr(self.cm, "default_video_model", ConfigManager.DEFAULT_VIDEO_MODEL)
        task_interval = getattr(self.cm, "task_interval", 5)

        for raw_path in project_paths:
            pdir = Path(raw_path)
            if not pdir.is_dir():
                continue
            pm = ProjectModel(pdir)
            if not pm.spanish_segments:
                continue
            videos_dir = pdir / "downloads" / "videos"
            downloads_dir = pdir / "downloads"
            all_imgs = _list_project_images(pdir)
            pid_str = pm.project_id or pdir.name
            short_n = f"{pm.index:02d}_{(pm.col1_name or pid_str)[:10]}"

            for idx, seg in enumerate(pm.spanish_segments):
                seg_key = ProjectModel.get_segment_key(seg, idx)
                dedup_k = (str(pdir.resolve()).lower(), seg_key.lower())
                if dedup_k in seen_keys:
                    continue
                target_mp4 = (videos_dir / f"{seg_key}.mp4").resolve()
                if target_mp4.is_file() and target_mp4.stat().st_size > 0:
                    continue
                seen_keys.add(dedup_k)

                tpl = self.tm.get_template(seg.get("template_id") or pm.selected_template_id or "")
                mot = self.tm.get_motion(seg.get("motion_id") or pm.selected_motion_id or "")
                clean_text = TextProcessor.remove_punctuation(seg.get("text") or "")
                final_prompt = _compose_prompt(seg, tpl["content"] if tpl else "{spanish_text}", mot["content"] if mot else "", clean_text)

                img_name = _resolve_seg_image(idx, seg, all_imgs)
                local_img = str((downloads_dir / img_name).resolve()) if img_name and (downloads_dir / img_name).is_file() else ""
                if not local_img:
                    warnings.append(f"{pid_str} #{seg_key}: 未找到关联首帧图片")

                is_edge = idx == 0 or idx == len(pm.spanish_segments) - 1
                dur = int(seg.get("duration") or self.cm.get_duration_for_length(len(clean_text), is_edge=is_edge, model=default_model))
                eff_res = ConfigManager.resolve_segment_resolution(seg, idx, project_model=pm, config_manager=self.cm)
                res_code = ConfigManager.to_flow_resolution_code(eff_res)
                pts = int(self.cm.get_points_for_duration(dur, model=default_model, resolution=eff_res))

                mode = seg.get("mode") if (seg.get("mode_overridden") and seg.get("mode") in ("VIDEO_FRAMES", "VIDEO_REFERENCES")) else default_mode
                ref_names = ProjectModel.get_segment_reference_images(seg)
                ref_objs = []
                if mode == "VIDEO_REFERENCES":
                    for rn in ref_names:
                        m = _match_image(rn, all_imgs)
                        if m and m.is_file():
                            ref_objs.append({"name": m.name, "displayName": m.name, "local_image_path": str(m.resolve()), "path": str(m.resolve())})

                task_obj: dict[str, Any] = {
                    "task_uid": f"{pid_str}::{seg_key}",
                    "project_id": pid_str,
                    "project_dir": str(pdir.resolve()),
                    "project_short": short_n,
                    "segment_index": idx + 1,
                    "segment_no": seg_key,
                    "prompt": final_prompt,
                    "single_prompt": True,  # Strict rule: newlines NEVER split into multiple tasks!
                    "mode": mode,
                    "aspect_ratio": default_aspect,
                    "model": default_model,
                    "resolution": res_code,
                    "resolution_label": eff_res,
                    "duration": dur,
                    "points": pts,
                    "interval": task_interval,
                    "image_name": img_name,
                    "local_image_path": local_img,
                    "download_path": str(target_mp4),
                    "target_video_path": str(target_mp4),
                }
                if ref_objs:
                    task_obj["reference_images"] = ref_objs
                    task_obj["image_name"] = ref_objs[0]["name"]
                    task_obj["local_image_path"] = ref_objs[0]["local_image_path"]
                if pm.enable_end_frame or getattr(self.cm, "enable_end_frame", False):
                    end_n = str(seg.get("end_image_name") or "").strip()
                    if end_n and (downloads_dir / end_n).is_file():
                        task_obj["end_image_name"] = end_n
                        task_obj["end_local_image_path"] = str((downloads_dir / end_n).resolve())
                        task_obj["mode"] = "VIDEO_FRAMES"
                tasks.append(task_obj)

        return tasks, warnings

    def confirm_preview(
        self,
        project_paths: list[str],
        *,
        engine: str | None = None,
        vids_quota_per_browser: int = DEFAULT_VIDS_NORMAL_MONTHLY_LIMIT,
    ) -> dict[str, Any]:
        """Pre-flight Step 3 confirmation summary with 16:9 aspect-ratio & missing-image/preset warnings."""
        tasks, img_warnings = self._collect_pending_tasks_for_projects(project_paths)
        eng = (engine or self._engine or "flow").strip().lower()
        ratio_warnings: list[str] = []
        default_ar = str(getattr(self.cm, "default_aspect_ratio", "9:16") or "9:16")
        if default_ar == "16:9":
            ratio_warnings.append("⚠️ 当前全局画幅为 16:9 横屏模式，请确认是否符合口播竖屏目标！")
        preset_warnings: list[str] = []
        for t in tasks:
            if not str(t.get("prompt") or "").strip():
                preset_warnings.append(f"{t['project_id']} #{t['segment_no']}: 提示词为空或未选预设")
        total_pts = sum(int(t.get("points") or 0) for t in tasks)
        return {
            "ok": True,
            "engine": eng,
            "default_aspect_ratio": default_ar,
            "is_landscape_16_9": default_ar == "16:9",
            "total_tasks": len(tasks),
            "total_points": total_pts,
            "estimated_batches": (
                math.ceil(len(tasks) / max(1, int(vids_quota_per_browser or 25)))
                if eng == "vids"
                else math.ceil(total_pts / max(10, int(getattr(self.cm, "max_batch_points", 50) or 50)))
                if tasks else 0
            ),
            "ratio_warnings": ratio_warnings,
            "preset_warnings": preset_warnings[:20],
            "image_warnings": img_warnings[:20],
        }

    def allocate_projects(
        self,
        project_paths: list[str],
        *,
        engine: str | None = None,
        vids_quota_per_browser: int = DEFAULT_VIDS_NORMAL_MONTHLY_LIMIT,
    ) -> dict[str, Any]:
        eng = (engine or self._engine or "flow").strip().lower()
        if eng not in ("flow", "vids", "dual", "muse"):
            eng = "flow"
        self._engine = eng

        all_tasks, warnings = self._collect_pending_tasks_for_projects(project_paths)
        if not all_tasks:
            self._batches = []
            self._publish_state()
            return {"ok": True, "batches": [], "total_tasks": 0, "warnings": warnings, "message": "所选项目所有片段均已生成完成，无待分配任务"}

        batches: list[dict[str, Any]] = []
        if eng == "muse":
            cap = self._max_tasks_per_browser if self._max_tasks_per_browser > 0 else 10
            groups_by_proj: dict[str, list[dict[str, Any]]] = {}
            if self._split_by_project:
                for t in all_tasks:
                    groups_by_proj.setdefault(t["project_id"], []).append(t)
            else:
                groups_by_proj["__ALL__"] = all_tasks
            b_idx = 0
            for _pk, plist in groups_by_proj.items():
                for i in range(0, len(plist), cap):
                    chunk = plist[i : i + cap]
                    b_idx += 1
                    projs = sorted({t["project_short"] for t in chunk})
                    batches.append({
                        "batch_id": f"muse_{b_idx:02d}_{uuid.uuid4().hex[:6]}",
                        "label": f"Muse-{b_idx:02d} ({len(chunk)}条)",
                        "engine": "muse",
                        "project_summary": projs[0] if len(projs) == 1 else f"多项 ({len(projs)}个)",
                        "segment_summary": ", ".join(t["segment_no"] for t in chunk[:12]),
                        "task_count": len(chunk),
                        "total_points": 0,
                        "quota_limit": cap,
                        "quota_full": False,
                        "assigned_client": "",
                        "status": "pending",
                        "done_count": 0,
                        "fail_count": 0,
                        "tasks": chunk,
                    })
            self._log(f"📋 [Muse 分配] 共 {len(all_tasks)} 条待生成任务 -> {len(batches)} 批")
        elif eng == "vids":
            # Vids engine: strictly deduplicated chunks of `quota` (25 normal / 150 pro).
            # Required browsers = ceil(len(all_tasks) / quota) — NEVER opens excess browsers!
            quota = max(1, int(vids_quota_per_browser or DEFAULT_VIDS_NORMAL_MONTHLY_LIMIT))
            needed_browsers = math.ceil(len(all_tasks) / quota)
            for b_idx in range(needed_browsers):
                chunk = all_tasks[b_idx * quota : (b_idx + 1) * quota]
                if not chunk:
                    break
                bid = f"vids_{b_idx + 1:02d}_{uuid.uuid4().hex[:6]}"
                projs = sorted({t["project_short"] for t in chunk})
                batches.append({
                    "batch_id": bid,
                    "label": f"Vids-{b_idx + 1:02d} ({len(chunk)}个)",
                    "engine": "vids",
                    "project_summary": projs[0] if len(projs) == 1 else f"多项 ({len(projs)}个)",
                    "segment_summary": ", ".join(f"{t['segment_no']}" for t in chunk[:15]) + ("..." if len(chunk) > 15 else ""),
                    "task_count": len(chunk),
                    "total_points": 0,
                    "quota_limit": quota,
                    "quota_full": len(chunk) >= quota,  # ONLY mark monthly cooldown if full 25/150!
                    "assigned_client": "",
                    "status": "pending",
                    "done_count": 0,
                    "fail_count": 0,
                    "tasks": chunk,
                })
            self._log(
                f"📋 [Vids 分配] 共 {len(all_tasks)} 条不重复待生成任务 -> 仅需 {len(batches)} 个浏览器"
                f"（满 {quota} 条才标月冷却，未满批次不标记冷却）"
            )
        else:
            # Flow or Dual (Flow first): 0/1 Knapsack optimal packing using exact 720P + 360P points!
            max_pts = max(10, int(getattr(self.cm, "max_batch_points", 50) or 50))
            max_sub = int(self._max_tasks_per_browser or getattr(self.cm, "max_subtasks_per_batch", 10) or 0)
            buckets: list[list[dict[str, Any]]] = []
            if self._split_by_project:
                by_p: dict[str, list[dict[str, Any]]] = {}
                for t in all_tasks:
                    by_p.setdefault(t["project_id"], []).append(t)
                buckets = list(by_p.values())
            else:
                buckets = [list(all_tasks)]
            b_idx = 0
            for bucket in buckets:
                remaining = list(bucket)
                while remaining:
                    picked = pack_points_knapsack(remaining, max_pts, max_items=max_sub)
                    if not picked:
                        picked = [remaining[0]]
                    picked_uids = {t["task_uid"] for t in picked}
                    remaining = [t for t in remaining if t["task_uid"] not in picked_uids]
                    b_idx += 1
                    bid = f"flow_{b_idx:02d}_{uuid.uuid4().hex[:6]}"
                    projs = sorted({t["project_short"] for t in picked})
                    tot_pts = sum(int(t.get("points") or 0) for t in picked)
                    batches.append({
                        "batch_id": bid,
                        "label": f"第 {b_idx} 批 ({len(picked)}条 · {tot_pts}分)",
                        "engine": "flow",
                        "project_summary": projs[0] if len(projs) == 1 else f"多项 ({len(projs)}个)",
                        "segment_summary": ", ".join(f"{t['segment_no']}({t['resolution_label']})" for t in picked),
                        "task_count": len(picked),
                        "total_points": tot_pts,
                        "quota_limit": max_pts,
                        "quota_full": False,
                        "assigned_client": "",
                        "status": "pending",
                        "done_count": 0,
                        "fail_count": 0,
                        "tasks": picked,
                    })
            self._log(
                f"📋 [{'双引擎(先Flow后Vids)' if eng == 'dual' else 'Flow'} 分配] "
                f"共 {len(all_tasks)} 条待生成任务 -> 精确凑单 {len(batches)} 批（含 360P 独立计分）"
            )

        self._batches = batches
        self._publish_state()
        return {
            "ok": True,
            "engine": eng,
            "total_tasks": len(all_tasks),
            "batch_count": len(batches),
            "batches": batches,
            "warnings": warnings[:20],
        }

    def clear_batches(self) -> dict[str, Any]:
        self._batches = []
        self._publish_state()
        return {"ok": True}

    async def preupload_batches(self, *, flip_failed: bool = False) -> dict[str, Any]:
        """Step 2 pre-upload unique images across pending Flow batches (optional horizontal flip retry)."""
        flow_clients = self.gateway.get_online_clients(platform="flow")
        if not flow_clients:
            return {"ok": False, "error": "当前没有在线 Flow 浏览器可执行预上传"}
        unique_imgs: list[str] = []
        seen: set[str] = set()
        for b in self._batches:
            if b.get("engine") != "flow" or b.get("status") != "pending":
                continue
            for t in b.get("tasks") or []:
                lp = str(t.get("local_image_path") or "").strip()
                if lp and lp not in seen and Path(lp).is_file():
                    seen.add(lp)
                    unique_imgs.append(lp)

        flipped_cnt = 0
        upload_list = list(unique_imgs)
        if flip_failed and self._preupload_state.get("failed"):
            from PIL import Image
            flip_dir = self.data_dir / "_preupload_flipped"
            flip_dir.mkdir(parents=True, exist_ok=True)
            upload_list = []
            for fp in list(self._preupload_state.get("failed") or []):
                p = Path(str(fp))
                if not p.is_file():
                    continue
                out_f = flip_dir / f"flip_{p.name}"
                try:
                    with Image.open(p) as im:
                        im.transpose(Image.FLIP_LEFT_RIGHT).save(out_f)
                    upload_list.append(str(out_f.resolve()))
                    flipped_cnt += 1
                except Exception:
                    pass

        sent = 0
        if upload_list:
            for c in flow_clients[: max(1, min(len(flow_clients), self._max_parallel_browsers))]:
                cid = str(c.get("client_id") or "")
                ok = await self.gateway.send_rpc_action_async(cid, "preupload_images", {"upload_paths": upload_list})
                if ok:
                    sent += 1
        self._preupload_state = {
            "status": "done" if sent > 0 else "idle",
            "total": len(upload_list),
            "done": len(upload_list) if sent > 0 else 0,
            "failed": [] if sent > 0 else list(self._preupload_state.get("failed") or []),
            "flipped": flipped_cnt,
            "sent_clients": sent,
        }
        self._log(f"📤 步骤2预上传：已推送 {len(upload_list)} 张图片至 {sent} 台 Flow 浏览器（翻转重试 {flipped_cnt} 张）")
        self._publish_state()
        return {"ok": True, **self._preupload_state}

    async def start_cruise(self, *, mode: str = "once", group: str = "", interval_min: int = 10) -> dict[str, Any]:
        """Anti-sleep lightweight keepalive ping across online tabs (never touches Classic 2.1.47)."""
        m = str(mode or "once").strip().lower()
        if m == "stop":
            return await self.stop_cruise()
        self._cruise_mode = "loop" if m == "loop" else "once"
        self._cruise_running = True

        async def _ping_once() -> int:
            clients = self.gateway.get_online_clients()
            pinged = 0
            for c in clients:
                if group and group not in ("全部", "__ALL__"):
                    prof = self.bm.match_client_to_profile(c)
                    if group not in list((prof or {}).get("groups") or []):
                        continue
                cid = str(c.get("client_id") or "")
                if cid and await self.gateway.send_rpc_action_async(cid, "keepalive_ping", {}):
                    pinged += 1
            self._log(f"🛰️ 防休眠巡航已唤醒 {pinged} 个在线浏览器标签")
            return pinged

        if self._cruise_mode == "once":
            pinged = await _ping_once()
            self._cruise_running = False
            self._publish_state()
            return {"ok": True, "running": False, "mode": "once", "pinged": pinged}

        if self._cruise_task and not self._cruise_task.done():
            self._cruise_task.cancel()

        wait_s = max(60, int(interval_min or 10) * 60)

        async def _loop():
            try:
                while self._cruise_running:
                    await _ping_once()
                    self._publish_state()
                    await asyncio.sleep(wait_s)
            except asyncio.CancelledError:
                pass
            finally:
                self._cruise_running = False
                self._publish_state()

        self._cruise_task = asyncio.get_running_loop().create_task(_loop())
        self._publish_state()
        return {"ok": True, "running": True, "mode": "loop", "interval_min": wait_s // 60}

    async def stop_cruise(self) -> dict[str, Any]:
        self._cruise_running = False
        if self._cruise_task and not self._cruise_task.done():
            self._cruise_task.cancel()
        self._cruise_task = None
        self._log("🛑 已停止防休眠循环巡航")
        self._publish_state()
        return {"ok": True, "running": False}

    async def sync_window_titles(self) -> dict[str, Any]:
        clients = self.gateway.get_online_clients()
        synced = 0
        for c in clients:
            prof = self.bm.match_client_to_profile(c)
            if not prof:
                continue
            title = str(prof.get("notes") or prof.get("display_name") or "").strip()
            cid = str(c.get("client_id") or "")
            if cid and title:
                ok = await self.gateway.send_rpc_action_async(cid, "set_window_title", {"title": title})
                if ok:
                    synced += 1
        self._log(f"🏷️ 已同步 {synced} 个在线窗口标题（按备注/分身名）")
        return {"ok": True, "synced": synced}

    async def clear_flow_media_only(self) -> dict[str, Any]:
        """Strictly clears media on Flow (`flow.google.com`) online tabs ONLY — NEVER touches Vids tabs!"""
        flow_clients = self.gateway.get_online_clients(platform="flow")
        sent = 0
        for c in flow_clients:
            cid = str(c.get("client_id") or "")
            if cid and str(c.get("platform") or "flow").lower() == "flow":
                ok = await self.gateway.send_rpc_action_async(cid, "clear_media", {})
                if ok:
                    sent += 1
        self._log(f"🧹 已向 {sent} 个 Flow 在线浏览器发送清理媒体指令（已严格排除 Vids 页面）")
        return {"ok": True, "sent_flow_clients": sent}

    async def start_execution(self) -> dict[str, Any]:
        if self._is_running:
            return {"ok": False, "error": "全局托管正在运行中"}
        pending = [b for b in self._batches if b["status"] == "pending"]
        if not pending:
            return {"ok": False, "error": "没有待执行的托管批次，请先勾选项目并点击「分配任务」"}

        self._is_running = True
        self._stop_requested = False
        dispatched = await self._dispatch_available_batches()
        if dispatched == 0:
            self._is_running = False
            self._publish_state()
            return {"ok": False, "error": "当前没有匹配的在线可用浏览器，请先在「浏览器管理」中打开 Flow / Vids 浏览器"}

        self._publish_state()
        return {"ok": True, "dispatched_batches": dispatched}

    async def stop_execution(self) -> dict[str, Any]:
        self._stop_requested = True
        stopped = 0
        for bid, binfo in list(self._active_by_batch.items()):
            self._active_by_batch.pop(bid, None)
            cid = str(binfo.get("client_id") or "")
            pid = str(binfo.get("profile_id") or "")
            if cid:
                await self.gateway.send_rpc_action_async(cid, "stop_tasks", {"batch_id": bid})
                stopped += 1
            if pid and self.browser_leases:
                self.browser_leases.release(pid, "hosted_mode")
            for b in self._batches:
                if b["batch_id"] == bid and b["status"] == "running":
                    b["status"] = "pending"
                    b["assigned_client"] = ""
        if self.browser_leases:
            self.browser_leases.release_all("hosted_mode")
        self._is_running = False
        self._log(f"⏹ 已停止全局托管（通知 {stopped} 个运行中的浏览器）")
        self._publish_state()
        return {"ok": True, "stopped": stopped}

    async def _dispatch_available_batches(self) -> int:
        if not self._is_running or self._stop_requested:
            return 0
        busy_cids = {str(v.get("client_id") or "") for v in self._active_by_batch.values()}
        dispatched = 0

        for batch in self._batches:
            if batch["status"] != "pending":
                continue
            target_plat = batch["engine"]
            clients = [
                c for c in self.gateway.get_online_clients(platform=target_plat)
                if str(c.get("client_id") or "") not in busy_cids and str(c.get("status") or "idle") != "busy"
            ]

            # Dual engine fallback: if Flow batch has no Flow browser with enough points, switch remaining to Vids!
            if not clients and self._engine == "dual" and target_plat == "flow":
                vids_clients = [
                    c for c in self.gateway.get_online_clients(platform="vids")
                    if str(c.get("client_id") or "") not in busy_cids and str(c.get("status") or "idle") != "busy"
                ]
                if vids_clients:
                    target_plat = "vids"
                    batch["engine"] = "vids"
                    clients = vids_clients
                    self._log(f"🔄 批次 {batch['label']} 无可用 Flow 浏览器，双引擎自动接力切换至 Vids！")

            # Low-points-first priority sorting for Flow accounts
            if target_plat == "flow" and self._low_points_first:
                clients.sort(key=lambda c: (0 if c.get("points_known") else 1, int(c.get("remaining_points") or 999999)))

            # Filter out profiles leased by another module, Vids-exhausted, or insufficient Flow points
            chosen = None
            chosen_pid = ""
            for c in clients:
                prof = self.bm.match_client_to_profile(c)
                pid = str((prof or {}).get("id") or "")
                if pid and self.browser_leases and self.browser_leases.is_leased(pid, exclude_owner="hosted_mode"):
                    continue
                if target_plat == "vids" and prof:
                    vst, _rem, _r, _l = self.bm.get_vids_status(prof)
                    if vst == "exhausted":
                        continue
                if target_plat == "flow" and c.get("points_known"):
                    if int(c.get("remaining_points") or 0) < int(batch.get("total_points") or 0):
                        continue
                chosen = c
                chosen_pid = pid
                break
            if not chosen:
                continue

            cid = str(chosen["client_id"])
            if chosen_pid and self.browser_leases:
                self.browser_leases.acquire(chosen_pid, "hosted_mode")
            has_imgs = any(bool(t.get("local_image_path") or t.get("reference_image_paths")) for t in batch["tasks"])
            ok = await self.gateway.send_run_tasks_to_client_async(
                cid,
                batch["batch_id"],
                batch["tasks"],
                clear_existing=True,
                clear_before_run=(target_plat == "flow" and not has_imgs),
                fail_fast_sec=self._fail_fast_wait_sec,
                max_wait_sec=self._normal_gen_timeout_sec,
                page_ready_timeout_sec=self._page_load_timeout_sec,
            )
            if ok:
                batch["status"] = "running"
                batch["assigned_client"] = cid
                busy_cids.add(cid)
                self._active_by_batch[batch["batch_id"]] = {
                    "client_id": cid,
                    "profile_id": chosen_pid,
                    "engine": target_plat,
                    "started_at": time.monotonic(),
                    "quota_full": bool(batch.get("quota_full")),
                }
                # Vids monthly cooldown rule: ONLY mark monthly exhausted when assigned a FULL 25/150 batch!
                if target_plat == "vids" and bool(batch.get("quota_full")):
                    prof = self.bm.match_client_to_profile(chosen)
                    if prof:
                        self.bm.mark_vids_monthly_exhausted(prof, reason=f"满额执行 {batch['task_count']} 条 Vids 任务")
                        self._log(f"🗓️ [{cid}] 已满额分配 {batch['task_count']} 条 Vids 任务，标记本月额度已用完（下月自动解封）")
                self._log(f"🚀 已派发 {batch['label']} -> [{cid}] ({target_plat.upper()})")
                dispatched += 1

        return dispatched

    async def _on_client_change(self, event: str, client_snap: dict[str, Any]) -> None:
        # Automatically persist Flow credits & remembered URLs into BrowserManagerModel!
        try:
            if event in ("connected", "updated"):
                self.bm.sync_client_identity(client_snap)
                self.bm.remember_client_url(client_snap, force=False)
                if str(client_snap.get("platform") or "flow").lower() == "flow" and client_snap.get("points_known"):
                    pts = int(client_snap.get("remaining_points") or 0)
                    self.bm.record_flow_points(client_snap, pts)
        except Exception:
            pass
        self._publish_state()

    async def _on_gateway_event(self, payload: dict[str, Any]) -> None:
        ev_type = str(payload.get("type") or "")
        cid = str(payload.get("client_id") or "")
        msg = payload.get("message") if isinstance(payload.get("message"), dict) else {}
        bid = str(msg.get("batch_id") or "")

        if ev_type == "hosted_task_status":
            st = str(msg.get("status") or "").lower()
            for b in self._batches:
                if b["batch_id"] == bid:
                    if st in ("success", "done"):
                        b["done_count"] = int(b.get("done_count") or 0) + 1
                    elif st == "failed":
                        b["fail_count"] = int(b.get("fail_count") or 0) + 1
                    break
            self._publish_state()
            return

        if ev_type in ("hosted_batch_finished", "execution_report"):
            binfo = self._active_by_batch.pop(bid, None)
            if binfo and binfo.get("profile_id") and self.browser_leases:
                self.browser_leases.release(str(binfo["profile_id"]), "hosted_mode")
            # Refresh live Flow points right after completion/failure & persist into BrowserManagerModel!
            if binfo and binfo.get("engine") == "flow" and cid:
                if msg.get("remaining_points") is not None:
                    try:
                        cinfo = self.gateway.get_client(cid) or {"client_id": cid}
                        self.bm.record_flow_points(cinfo, int(msg["remaining_points"]))
                    except Exception:
                        pass
                else:
                    await self.gateway.send_rpc_action_async(cid, "get_points", {})

            for b in self._batches:
                if b["batch_id"] == bid:
                    b["status"] = "done" if int(b.get("fail_count") or 0) == 0 else "partial"
                    break
            self._log(f"✅ [{cid}] 批次 {bid} 执行结束")
            if self._is_running and not self._stop_requested:
                more = await self._dispatch_available_batches()
                if more == 0 and not self._active_by_batch:
                    self._is_running = False
                    self._log("🏁 全局托管全部批次执行完毕！")
            self._publish_state()
