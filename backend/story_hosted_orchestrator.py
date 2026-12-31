# -*- coding: utf-8 -*-
"""
Zero-PyQt6 Multi-Platform Story Video Hosted Orchestrator for FlowCue v3.0 (Milestone 4).
Supports all 5 browser platforms: `muse`, `flow`, `dola`, `pixverse`, `runninghub`.

Capabilities:
  - Listens to `AsyncPluginGateway` events (`hosted_task_status`, `hosted_batch_finished`,
    `manual_download_request`, `execution_report`, `video_completed`).
  - Auto-downloads completed videos via `services/story_video_service.download_story_video`
    with fallback to `adopt_downloaded_videos_for_project`.
  - Auto-upgrades previously `rework` segments to `🔄 已返修` via `mark_project_segment_reworked`.
  - Records moderation / platform-limit blocks (`[平台限制]`, `platform_block_count`) in `edit_notes.json`.
  - Writes back Flow points, platform cooldowns, and not-logged-in flags to `BrowserManagerModel`.
  - Independent per-platform Single-Window Dynamic Rolling Pool with failure retry + profile quarantine.
  - RunningHub Anti-Sleep Cruise daemon.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import os
from pathlib import Path
import threading
import time
from typing import Any

from backend.headless_browser_ops import close_profile_os_sync, launch_profile_sync
from models import story_edit_notes as sen
from models import story_project_model as spm
from services import story_video_service as svs

STORY_PLATFORMS = ("muse", "flow", "dola", "pixverse", "runninghub")
_MODERATION_TOKENS = (
    "blocked",
    "moderation",
    "policy",
    "violation",
    "content-violation",
    "sensitive",
    "nsfw",
    "unsafe",
    "审核拦截",
    "违规",
    "敏感",
    "平台限制",
)
_COOLDOWN_TOKENS = (
    "cooldown",
    "limit reached",
    "quota",
    "rate limit",
    "冷却",
    "额度已满",
    "今日已满",
    "次数已用完",
)
_LOGIN_TOKENS = (
    "not logged in",
    "login required",
    "sign in",
    "未登录",
    "请先登录",
)


def _norm_platform(raw: str) -> str:
    p = str(raw or "flow").strip().lower()
    if p in ("seedance", "dola"):
        return "dola"
    if p in ("px", "pixverse"):
        return "pixverse"
    if p in ("rh", "runninghub"):
        return "runninghub"
    if p == "muse":
        return "muse"
    return "flow"


def _looks_moderation_error(msg: str) -> bool:
    low = str(msg or "").lower()
    return any(tok in low for tok in _MODERATION_TOKENS)


def _looks_cooldown_error(msg: str) -> bool:
    low = str(msg or "").lower()
    return any(tok in low for tok in _COOLDOWN_TOKENS)


def _looks_login_error(msg: str) -> bool:
    low = str(msg or "").lower()
    return any(tok in low for tok in _LOGIN_TOKENS)


def record_platform_block(proj_dir: str | Path, seg_name: str, reason: str = "") -> bool:
    """Increments `platform_block_count` and appends `[平台限制]` note on a segment in `edit_notes.json`."""
    pdir = Path(proj_dir)
    if not pdir.is_dir() or not seg_name:
        return False
    notes = sen.load_project_edit_notes(pdir)
    entry = sen.ensure_segment_entry(notes, seg_name)
    cur_cnt = max(0, int(entry.get("platform_block_count") or 0)) + 1
    entry["platform_block_count"] = cur_cnt
    tag = "[平台限制]"
    r_txt = str(reason or "触发平台审核拦截").strip()
    old_note = str(entry.get("rework_note") or entry.get("edit_note") or "").strip()
    add_line = f"{tag} {r_txt}" if tag not in r_txt else r_txt
    if add_line not in old_note:
        merged = f"{old_note}\n{add_line}".strip() if old_note else add_line
    else:
        merged = old_note
    sen.set_segment_note(notes, seg_name, note_mode="rework", rework_note=merged, review_status="rework")
    sen.save_project_edit_notes(pdir, notes)
    return True


def clear_platform_block(proj_dir: str | Path, seg_name: str) -> bool:
    pdir = Path(proj_dir)
    if not pdir.is_dir() or not seg_name:
        return False
    notes = sen.load_project_edit_notes(pdir)
    entry = sen.ensure_segment_entry(notes, seg_name)
    entry["platform_block_count"] = 0
    for fld in ("rework_note", "edit_note", "segment_note"):
        val = str(entry.get(fld) or "")
        if "[平台限制]" in val:
            cleaned = "\n".join(ln for ln in val.splitlines() if "[平台限制]" not in ln).strip()
            entry[fld] = cleaned
    sen.save_project_edit_notes(pdir, notes)
    return True


class StoryHostedOrchestrator:
    def __init__(
        self,
        data_dir: Path,
        config_manager: Any,
        bm_model: Any,
        gateway: Any,
        event_bus: Any,
        path_guard: Any,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.config_manager = config_manager
        self.bm_model = bm_model
        self.gateway = gateway
        self.event_bus = event_bus
        self.path_guard = path_guard
        self._lock = threading.RLock()

        self._pools: dict[str, dict[str, Any]] = {
            plat: {
                "running": False,
                "stop_flag": False,
                "group": "",
                "pro_group": "",
                "max_parallel": 2,
                "single_window": True,
                "project_dirs": [],
                "queue": [],           # list[dict] pending task batches or tasks
                "in_flight": {},       # client_id -> {profile_id, tasks, batch_id}
                "completed_count": 0,
                "failed_count": 0,
                "blocked_count": 0,
                "fail_counts": {},     # profile_id -> consecutive fails
                "quarantined": [],     # list[str] profile_ids
                "active_clients": [],  # list[str]
                "logs": [],
            }
            for plat in STORY_PLATFORMS
        }
        self._task_meta: dict[str, dict[str, Any]] = {}  # task_id -> {project_dir, segment_name, clean_stem, platform, target_path}
        self._rh_cruise_stop = threading.Event()
        self._rh_cruise_thread: threading.Thread | None = None

        self.gateway.add_hosted_listener(self._on_hosted_event)
        self.gateway.add_client_listener(self._on_client_event)

    def _log(self, plat: str, level: str, text: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            p = self._pools.get(_norm_platform(plat))
            if p is not None:
                p["logs"].append({"ts": ts, "level": level, "text": text})
                if len(p["logs"]) > 200:
                    p["logs"] = p["logs"][-200:]
        self.event_bus.publish_threadsafe("story_hosted_update", self.get_snapshot())

    def get_snapshot(self) -> dict[str, Any]:
        online_by_plat = self.gateway.get_status_dict().get("by_platform") or {}
        with self._lock:
            pools_out = {}
            for plat, p in self._pools.items():
                pools_out[plat] = {
                    "running": bool(p["running"]),
                    "group": p["group"],
                    "pro_group": p["pro_group"],
                    "max_parallel": int(p["max_parallel"]),
                    "single_window": bool(p["single_window"]),
                    "queue_count": len(p["queue"]),
                    "in_flight_count": len(p["in_flight"]),
                    "completed_count": int(p["completed_count"]),
                    "failed_count": int(p["failed_count"]),
                    "blocked_count": int(p["blocked_count"]),
                    "quarantined_count": len(p["quarantined"]),
                    "active_clients": list(p["active_clients"]),
                    "online_count": int(online_by_plat.get(plat) or 0),
                    "logs": list(p["logs"][-60:]),
                }
            cruise_on = bool(self._rh_cruise_thread is not None and self._rh_cruise_thread.is_alive() and not self._rh_cruise_stop.is_set())
            return {"platforms": pools_out, "rh_cruise_running": cruise_on, "online_by_platform": online_by_plat}

    def _build_tasks_for_platform(self, plat: str, project_dirs: list[str], *, pro_group: str = "") -> list[dict[str, Any]]:
        valid_projects = []
        for raw_d in project_dirs:
            pdir = Path(raw_d)
            if pdir.is_dir():
                valid_projects.append(spm.scan_story_project(pdir))
        if not valid_projects:
            return []
        if plat == "muse":
            built = spm.build_muse_tasks_payload(valid_projects, only_incomplete=True)
        elif plat == "dola":
            built = spm.build_dola_tasks_payload(valid_projects, only_incomplete=True)
        elif plat == "pixverse":
            built = spm.build_pixverse_tasks_payload(valid_projects, only_incomplete=True)
        elif plat == "runninghub":
            built = spm.build_runninghub_tasks_payload(valid_projects, only_incomplete=True)
        else:
            built = spm.build_story_tasks_payload(valid_projects, only_incomplete=True, platform_filter="flow")
        tasks = list(built.get("tasks") or []) if isinstance(built, dict) else []
        for t in tasks:
            tid = str(t.get("task_id") or t.get("id") or "")
            pdir_s = str(t.get("project_dir") or "")
            seg_name = str(t.get("segment_name") or t.get("name") or "")
            clean_stem = str(t.get("clean_stem") or spm.build_clean_video_stem(seg_name))
            target_p = str(t.get("target_video_path") or (Path(pdir_s) / "videos" / f"{clean_stem}.mp4" if pdir_s else ""))
            if tid:
                self._task_meta[tid] = {
                    "project_dir": pdir_s,
                    "segment_name": seg_name,
                    "clean_stem": clean_stem,
                    "platform": plat,
                    "target_path": target_p,
                }
        return tasks

    def start_rolling_pool(
        self,
        platform: str,
        project_dirs: list[str],
        *,
        group: str = "",
        pro_group: str = "",
        max_parallel: int = 2,
        single_window: bool = True,
    ) -> dict[str, Any]:
        plat = _norm_platform(platform)
        tasks = self._build_tasks_for_platform(plat, project_dirs, pro_group=pro_group)
        if not tasks:
            return {"ok": False, "error": f"所选项目没有待生成的 {plat.upper()} 分镜"}

        with self._lock:
            pool = self._pools[plat]
            if pool["running"]:
                return {"ok": False, "error": f"{plat.upper()} 滚动池已在运行中"}
            pool.update({
                "running": True,
                "stop_flag": False,
                "group": group,
                "pro_group": pro_group,
                "max_parallel": max(1, min(8, int(max_parallel or 2))),
                "single_window": bool(single_window),
                "project_dirs": list(project_dirs),
                "completed_count": 0,
                "failed_count": 0,
                "blocked_count": 0,
                "fail_counts": {},
                "quarantined": [],
                "in_flight": {},
                "active_clients": [],
            })

            # Group Flow tasks by 0/1 knapsack 50pt guard if online/profile clients exist
            if plat == "flow":
                fake_clients = []
                for pr in self._eligible_profiles(plat, group, pro_group):
                    pts = int(pr.get("flow_points") if pr.get("flow_points") is not None else 50)
                    fake_clients.append({"client_id": str(pr.get("id") or pr.get("profile_dir")), "remaining_points": pts, "points_known": True})
                if fake_clients:
                    assigned, unassigned = spm.allocate_flow_story_tasks_by_points(
                        tasks, fake_clients, self.config_manager, max_points_per_account=50, allow_pro_fallback=bool(pro_group)
                    )
                    batches = [list(a.get("tasks") or []) for a in assigned if a.get("tasks")]
                    if unassigned:
                        for t in unassigned:
                            batches.append([t])
                    pool["queue"] = batches
                else:
                    pool["queue"] = [[t] for t in tasks]
            else:
                pool["queue"] = [[t] for t in tasks]

        self._log(plat, "info", f"已启动 {plat.upper()} {'单窗动态并发滚动池' if single_window else '在线并发派单'}（共 {len(tasks)} 段 / {len(pool['queue'])} 批）")

        if single_window:
            if plat == "muse":
                self.start_rh_cruise()
            threading.Thread(target=self._rolling_loop, args=(plat,), daemon=True, name=f"StoryPool-{plat}").start()
        else:
            threading.Thread(target=self._dispatch_online_now, args=(plat,), daemon=True, name=f"StoryDisp-{plat}").start()
        return {"ok": True, "platform": plat, "task_count": len(tasks), "batch_count": len(pool["queue"])}

    def stop_rolling_pool(self, platform: str) -> dict[str, Any]:
        plat = _norm_platform(platform)
        with self._lock:
            pool = self._pools[plat]
            pool["stop_flag"] = True
            pool["running"] = False
            pool["queue"] = []
        self._log(plat, "warn", f"已停止 {plat.upper()} 滚动池")
        return {"ok": True}

    def _eligible_profiles(self, plat: str, group: str, pro_group: str = "") -> list[dict[str, Any]]:
        try:
            self.bm_model.load()
        except Exception:
            pass
        all_p = list(getattr(self.bm_model, "profiles", None) or [])
        with self._lock:
            quarantined = set(self._pools[plat]["quarantined"])
        now_ts = time.time()
        out = []
        for pr in all_p:
            pid = str(pr.get("id") or pr.get("profile_dir") or "")
            if not pid or pid in quarantined:
                continue
            groups = set(pr.get("groups") or [])
            if group and group not in groups and (not pro_group or pro_group not in groups):
                continue
            cd_until = float(pr.get(f"{plat}_cooldown_until") or 0.0)
            if cd_until > now_ts:
                continue
            out.append(pr)
        return out

    def _dispatch_online_now(self, plat: str) -> None:
        pool = self._pools[plat]
        clients = self.gateway.get_online_clients(platform=plat)
        if not clients:
            self._log(plat, "error", f"当前无在线 {plat.upper()} 浏览器连接")
            with self._lock:
                pool["running"] = False
            return
        idx = 0
        while not pool["stop_flag"]:
            with self._lock:
                if not pool["queue"]:
                    break
                batch = pool["queue"].pop(0)
            c = clients[idx % len(clients)]
            idx += 1
            cid = str(c["client_id"])
            batch_id = f"story_{plat}_{int(time.time())}_{idx}"
            loop = getattr(self.gateway, "_loop", None)
            if loop is not None:
                coro = (
                    self.gateway.send_run_tasks_to_client_async(cid, batch_id, batch)
                    if plat in ("flow", "vids") and hasattr(self.gateway, "send_run_tasks_to_client_async")
                    else self.gateway.send_tasks_to_client_async(cid, batch_id, batch)
                )
                asyncio.run_coroutine_threadsafe(coro, loop)
                with self._lock:
                    pool["in_flight"][cid] = {"profile_id": "", "tasks": batch, "batch_id": batch_id}
                    if cid not in pool["active_clients"]:
                        pool["active_clients"].append(cid)
                self._log(plat, "info", f"已派发 {len(batch)} 段至 {cid}")
        with self._lock:
            if not pool["in_flight"]:
                pool["running"] = False

    def _rolling_loop(self, plat: str) -> None:
        pool = self._pools[plat]
        try:
            while not pool["stop_flag"]:
                with self._lock:
                    if not pool["queue"] and not pool["in_flight"]:
                        break
                    need = pool["max_parallel"] - len(pool["in_flight"])
                    if need <= 0 or not pool["queue"]:
                        pass
                # 1. Try existing idle online clients first
                online = self.gateway.get_online_clients(platform=plat)
                busy_cids = set(pool["in_flight"].keys())
                idle_online = [c for c in online if c.get("client_id") not in busy_cids]
                for c in idle_online:
                    with self._lock:
                        if not pool["queue"] or len(pool["in_flight"]) >= pool["max_parallel"]:
                            break
                        batch = pool["queue"].pop(0)
                    cid = str(c["client_id"])
                    batch_id = f"story_{plat}_{int(time.time() * 1000) % 100000}"
                    loop = getattr(self.gateway, "_loop", None)
                    if loop is not None:
                        if plat == "muse" and hasattr(self.gateway, "cruise_activate_client_async"):
                            asyncio.run_coroutine_threadsafe(self.gateway.cruise_activate_client_async(cid), loop)
                        asyncio.run_coroutine_threadsafe(
                            self.gateway.send_tasks_to_client_async(cid, batch_id, batch),
                            loop,
                        )
                        with self._lock:
                            pool["in_flight"][cid] = {"profile_id": str(c.get("launch_profile_id") or ""), "tasks": batch, "batch_id": batch_id}
                            if cid not in pool["active_clients"]:
                                pool["active_clients"].append(cid)
                        self._log(plat, "info", f"滚动派发 {len(batch)} 段 → {cid}")

                # 2. Launch new profiles if still below max_parallel & queue non-empty
                with self._lock:
                    still_need = pool["max_parallel"] - len(pool["in_flight"])
                    has_q = bool(pool["queue"])
                if still_need > 0 and has_q:
                    in_use_pids = {v.get("profile_id") for v in pool["in_flight"].values() if v.get("profile_id")}
                    cands = [p for p in self._eligible_profiles(plat, pool["group"], pool["pro_group"]) if str(p.get("id") or "") not in in_use_pids]
                    if cands:
                        pr = cands[0]
                        pid = str(pr.get("id") or "")
                        url = str(pr.get(f"{plat}_url") or "")
                        self._log(plat, "info", f"拉起 {plat.upper()} 浏览器分身: {pr.get('display_name') or pid}")
                        launch_profile_sync(pr, target_url=url, launch_profile_id=pid)
                        time.sleep(3.0)
                    elif not online:
                        self._log(plat, "warn", f"无可用 {plat.upper()} 候选账号，停止补位")
                        break
                time.sleep(2.0)
        finally:
            with self._lock:
                pool["running"] = False
            self._log(plat, "info", f"{plat.upper()} 滚动池已结束（成功 {pool['completed_count']} · 失败 {pool['failed_count']} · 拦截 {pool['blocked_count']}）")

    def _on_client_event(self, ev_type: str, info: dict[str, Any]) -> None:
        if ev_type == "disconnected":
            cid = str(info.get("client_id") or "")
            plat = _norm_platform(str(info.get("platform") or ""))
            with self._lock:
                pool = self._pools.get(plat)
                if pool and cid in pool["in_flight"]:
                    slot = pool["in_flight"].pop(cid)
                    if cid in pool["active_clients"]:
                        pool["active_clients"].remove(cid)
                    if pool["running"] and slot.get("tasks"):
                        pool["queue"].append(slot["tasks"])
                        self._log(plat, "warn", f"客户端 {cid} 断开，任务已回队列等待替补")

    def _on_hosted_event(self, payload: dict[str, Any]) -> None:
        ev_type = str(payload.get("type") or "")
        cid = str(payload.get("client_id") or "")
        msg = payload.get("message") if isinstance(payload.get("message"), dict) else {}
        plat = _norm_platform(str(msg.get("platform") or ""))
        if not msg.get("platform"):
            for p_k, p_obj in self._pools.items():
                if cid in p_obj["in_flight"]:
                    plat = p_k
                    break

        if ev_type in ("hosted_task_status", "video_completed"):
            self._handle_task_status(plat, cid, msg)
        elif ev_type == "hosted_batch_finished":
            self._handle_batch_finished(plat, cid, msg)

    def _write_bm_profile_state(self, client_id: str, *, points: int | None = None, cooldown_plat: str = "", not_logged_in: bool = False) -> None:
        try:
            self.bm_model.load()
            for pr in getattr(self.bm_model, "profiles", None) or []:
                pid = str(pr.get("id") or "")
                iid = str(pr.get("instance_id") or "")
                if (pid and pid in client_id) or (iid and iid in client_id):
                    if points is not None:
                        pr["flow_points"] = int(points)
                    if cooldown_plat:
                        pr[f"{cooldown_plat}_cooldown_until"] = time.time() + 24 * 3600
                    if not_logged_in:
                        pr["logged_in"] = False
                    self.bm_model.save()
                    break
        except Exception:
            pass

    def _handle_task_status(self, plat: str, cid: str, msg: dict[str, Any]) -> None:
        status = str(msg.get("status") or "").strip().lower()
        task_id = str(msg.get("task_id") or msg.get("id") or "")
        err_txt = str(msg.get("error") or msg.get("message") or msg.get("reason") or "")
        video_url = str(msg.get("video_url") or msg.get("url") or "")
        meta = self._task_meta.get(task_id) or {}
        pdir_s = str(msg.get("project_dir") or meta.get("project_dir") or "")
        seg_name = str(msg.get("segment_name") or meta.get("segment_name") or "")
        target_p = str(msg.get("target_path") or meta.get("target_path") or "")

        if status in ("success", "done", "completed") or video_url:
            saved_ok = False
            if video_url and target_p:
                ok_dl, res_dl = svs.download_story_video(video_url, Path(target_p))
                saved_ok = ok_dl
                if not ok_dl:
                    self._log(plat, "warn", f"直链下载失败 ({seg_name}): {res_dl}，尝试浏览器下载目录回收")
            if not saved_ok and pdir_s and Path(pdir_s).is_dir():
                try:
                    adopt_dir = str(getattr(self.config_manager, "story_adopt_root_dir", "") or "")
                    res_ad = svs.adopt_downloaded_videos_for_project(Path(pdir_s), extra_dirs=[adopt_dir] if adopt_dir else None)
                    saved_ok = int((res_ad or {}).get("adopted_count") or 0) > 0
                except Exception:
                    pass
            if saved_ok and pdir_s and seg_name:
                try:
                    sen.mark_project_segment_reworked(pdir_s, seg_name)
                except Exception:
                    pass
                with self._lock:
                    self._pools[plat]["completed_count"] += 1
                self._log(plat, "info", f"✅ 已收片归位: {Path(pdir_s).name} / {seg_name}")
            return

        if status in ("failed", "error", "blocked"):
            if _looks_moderation_error(err_txt) and pdir_s and seg_name:
                record_platform_block(pdir_s, seg_name, err_txt)
                with self._lock:
                    self._pools[plat]["blocked_count"] += 1
                self._log(plat, "warn", f"🚫 [平台限制] {seg_name}: {err_txt}")
            else:
                with self._lock:
                    self._pools[plat]["failed_count"] += 1
                self._log(plat, "error", f"❌ 任务失败 {seg_name}: {err_txt}")
            if _looks_cooldown_error(err_txt):
                self._write_bm_profile_state(cid, cooldown_plat=plat)
            if _looks_login_error(err_txt):
                self._write_bm_profile_state(cid, not_logged_in=True)

    def _handle_batch_finished(self, plat: str, cid: str, msg: dict[str, Any]) -> None:
        raw_pts = msg.get("remaining_points") if msg.get("remaining_points") is not None else msg.get("credits")
        if raw_pts is not None:
            try:
                self._write_bm_profile_state(cid, points=int(raw_pts))
            except (TypeError, ValueError):
                pass
        with self._lock:
            pool = self._pools[plat]
            slot = pool["in_flight"].pop(cid, None)
            if cid in pool["active_clients"]:
                pool["active_clients"].remove(cid)
            if slot and pool["single_window"] and slot.get("profile_id"):
                pid = str(slot["profile_id"])
                close_profile_os_sync(pid)
                if not pool["queue"] and not pool["in_flight"]:
                    pool["running"] = False
        self._log(plat, "info", f"批次结束: {cid}")

    def start_rh_cruise(self) -> dict[str, Any]:
        if self._rh_cruise_thread and self._rh_cruise_thread.is_alive() and not self._rh_cruise_stop.is_set():
            return {"ok": True, "running": True}
        self._rh_cruise_stop.clear()

        def _loop() -> None:
            while not self._rh_cruise_stop.is_set():
                loop = getattr(self.gateway, "_loop", None)
                if loop and hasattr(self.gateway, "cruise_activate_client_async"):
                    seen_cids: set[str] = set()
                    for p_name in STORY_PLATFORMS:
                        clients = self.gateway.get_online_clients(platform=p_name)
                        for c in clients:
                            cid = str(c.get("client_id") or "")
                            if cid and cid not in seen_cids:
                                seen_cids.add(cid)
                                asyncio.run_coroutine_threadsafe(self.gateway.cruise_activate_client_async(cid), loop)
                self._rh_cruise_stop.wait(25.0)

        self._rh_cruise_thread = threading.Thread(target=_loop, daemon=True, name="RHCruise")
        self._rh_cruise_thread.start()
        self._log("runninghub", "info", "🛰️ 多引擎防休眠巡航已开启")
        return {"ok": True, "running": True}

    def stop_rh_cruise(self) -> dict[str, Any]:
        self._rh_cruise_stop.set()
        self._log("runninghub", "info", "RunningHub 防休眠巡航已停止")
        return {"ok": True, "running": False}

    def shutdown(self) -> None:
        self._rh_cruise_stop.set()
        for plat in STORY_PLATFORMS:
            with self._lock:
                self._pools[plat]["stop_flag"] = True
                self._pools[plat]["running"] = False
