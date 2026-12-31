# -*- coding: utf-8 -*-
"""
Headless (Zero-PyQt6) Full-Auto Image Orchestrator for FlowCue v3.0 (Milestone 5).
Wraps `models/gpt_image_model.py`, `models/browser_manager_model.py`, `services/gpt_image_collage.py`,
and `backend/async_plugin_gateway.py` with full Classic parity:
  - 3 engines: `gpt`, `flow`, `gpt_then_flow`
  - Feedback-driven GPT quota (+24h fallback when reset time omitted)
  - Flow 0-credit Nano Banana image generation & isolated Flow cooldown
  - Batch auto-launch / Single-Window Dynamic Rolling Pool with `pro_browser_group` priority
  - Watchdog & late-arrival disk rescue
  - Consecutive-failure cooldown trigger
  - Allocation preview without mutating queue state
  - SHA-256 cross-task anti-collision + `gpt_task_result_ack`
  - Reference image collage preparation off the event loop (`asyncio.to_thread`)
  - Live incremental log & task updates over `UIEventBus` (/ws/ui)
"""
from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime
from pathlib import Path
import time
import uuid
from typing import Any

from backend.async_plugin_gateway import AsyncPluginGateway
from backend.event_bus import UIEventBus
from backend.headless_browser_ops import close_profile_os_sync, launch_profile_sync
from models.browser_manager_model import BrowserManagerModel
from models.gpt_image_model import (
    CrossTaskImageCollisionError,
    DEFAULT_PROJECT_NAME,
    GPT_STAGE_ASSETS,
    GPT_STAGE_KEYFRAMES,
    GptImageModel,
    QUOTA_DEFAULT_COOLDOWN_HOURS,
    normalize_gpt_stage,
)
from services.gpt_image_collage import build_gpt_final_prompt, prepare_gpt_upload_files

_HARD_ACCOUNT_STOP_REASONS = {
    "rate_limit",
    "quota_exceeded",
    "no_quota",
    "upload_limit",
    "captcha",
    "login_required",
    "not_logged_in",
    "account_banned",
    "flow_quota_exceeded",
}

_SKIP_ONLY_REASONS = {
    "content_policy",
    "safety_guardrail",
    "prompt_too_long",
    "skip_only",
}

_DEFAULT_GPT_URL = "https://chatgpt.com/"
_DEFAULT_FLOW_URL = "https://labs.google/fx/zh/tools/flow"


class AutoImageOrchestrator:
    """Async headless runner for Full-Auto Image Generation (GPT / Flow / Dual)."""

    def __init__(
        self,
        data_dir: Path,
        gpt_model: GptImageModel,
        bm_model: BrowserManagerModel,
        gateway: AsyncPluginGateway,
        event_bus: UIEventBus,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.model = gpt_model
        self.bm_model = bm_model
        self.gateway = gateway
        self.event_bus = event_bus
        self._prep_dir = self.data_dir / "_gpt_upload_prep"
        self._prep_dir.mkdir(parents=True, exist_ok=True)

        self._is_running: bool = False
        self._stop_requested: bool = False
        self._run_scope: str = "global_all"
        self._current_project: str = ""
        self._current_stage: str = GPT_STAGE_ASSETS
        self._checked_projects: set[str] = set()
        self._only_task_ids: set[str] | None = None
        self._active_platform: str = "chatgpt"
        self._dual_phase: str = "gpt"
        self._dual_flow_started: bool = False

        self._batch_idx: int = 0
        self._done_count: int = 0
        self._fail_count: int = 0
        self._active_batches: dict[str, dict[str, Any]] = {}
        self._closed_batch_ids: deque[str] = deque(maxlen=200)
        self._saved_batch_task_keys: dict[tuple[str, str], list[str]] = {}
        self._consec_fails: dict[str, int] = {}
        self._launched_profile_ids: set[str] = set()
        self._launching_profiles: set[str] = set()
        self._failed_profile_ids: set[str] = set()
        self._watchdog_task: asyncio.Task[None] | None = None
        self._logs: deque[dict[str, Any]] = deque(maxlen=300)

        self.gateway.add_hosted_listener(self.on_hosted_event)

    def shutdown(self) -> None:
        self._stop_requested = True
        self._is_running = False
        if self._watchdog_task and not self._watchdog_task.done():
            self._watchdog_task.cancel()
        self._watchdog_task = None

    def _log(self, text: str, level: str = "info") -> None:
        entry = {
            "ts": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "text": str(text),
        }
        self._logs.append(entry)
        self.event_bus.publish_threadsafe("auto_image_log", {"entry": entry})

    def get_run_state(self) -> dict[str, Any]:
        return {
            "is_running": self._is_running,
            "active_platform": self._active_platform,
            "dual_phase": self._dual_phase,
            "batch_idx": self._batch_idx,
            "done_count": self._done_count,
            "fail_count": self._fail_count,
            "active_batch_count": len(self._active_batches),
            "in_flight_tasks": sum(len(b.get("task_ids") or []) for b in self._active_batches.values()),
            "launched_count": len(self._launched_profile_ids),
            "logs": list(self._logs)[-80:],
        }

    def _publish_state(self, *, refresh_slots: bool = False, project_name: str = "") -> None:
        self.event_bus.publish_threadsafe(
            "auto_image_state",
            {
                "run_state": self.get_run_state(),
                "refresh_slots": refresh_slots,
                "project_name": project_name,
            },
        )

    def _is_feedback_quota_mode(self) -> bool:
        mode = str(self.model.settings.get("gpt_quota_mode") or "feedback").strip().lower()
        return mode not in ("fixed", "fixed_cap")

    def _auto_launch_enabled(self) -> bool:
        s = self.model.settings
        return bool(s.get("auto_launch_browsers", False) or s.get("single_window_mode", False))

    def _filter_tasks_for_scope(
        self,
        *,
        scope: str,
        project_name: str = "",
        stage: str = GPT_STAGE_ASSETS,
        checked_projects: set[str] | None = None,
        only_task_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        pending = [
            t for t in self.model.tasks
            if t.get("status") == "pending" and not self.model.is_empty_prompt_slot(t)
        ]
        if only_task_ids:
            return [t for t in pending if str(t.get("id") or "") in only_task_ids]
        if scope == "global_assets":
            return [t for t in pending if normalize_gpt_stage(t.get("stage")) == GPT_STAGE_ASSETS]
        if scope == "global_keyframes":
            return [t for t in pending if normalize_gpt_stage(t.get("stage")) == GPT_STAGE_KEYFRAMES]
        if scope == "current_stage" and project_name:
            return [
                t for t in pending
                if (t.get("project_name") or DEFAULT_PROJECT_NAME) == project_name
                and normalize_gpt_stage(t.get("stage")) == normalize_gpt_stage(stage)
            ]
        if scope == "current_project" and project_name:
            return [t for t in pending if (t.get("project_name") or DEFAULT_PROJECT_NAME) == project_name]
        if scope == "checked_projects" and checked_projects:
            return [t for t in pending if (t.get("project_name") or DEFAULT_PROJECT_NAME) in checked_projects]
        return pending

    def _eligible_online_clients(self, platform: str = "chatgpt") -> tuple[list[dict[str, Any]], dict[str, int]]:
        plat = "flow" if str(platform).strip().lower() == "flow" else "chatgpt"
        raw_clients = self.gateway.get_online_clients(platform=plat)
        settings = self.model.settings
        group_filter = str(
            settings.get("flow_browser_group") if plat == "flow" else settings.get("browser_group")
            or ""
        ).strip()
        pro_group = str(settings.get("pro_browser_group") or "").strip()
        max_per_acc = max(1, int(settings.get("max_tasks_per_account") or settings.get("max_per_account") or 3))
        feedback_mode = self._is_feedback_quota_mode()

        stats = {"total": len(raw_clients), "eligible": 0, "cooldown": 0, "quota_done": 0, "not_logged_in": 0, "group_excluded": 0}
        pro_list: list[dict[str, Any]] = []
        reg_list: list[dict[str, Any]] = []
        busy_cids = {str(b.get("client_id") or "") for b in self._active_batches.values()}

        for c in raw_clients:
            cid = str(c.get("client_id") or "")
            if not cid or cid in busy_cids:
                continue
            if c.get("logged_in") is False:
                stats["not_logged_in"] += 1
                continue
            prof = self.bm_model.match_client_to_profile(c)
            pgroups = list((prof or {}).get("groups") or [])
            if group_filter and group_filter not in ("全部", "__ALL__", "__CHECKED__"):
                if group_filter not in pgroups and (not pro_group or pro_group not in pgroups):
                    stats["group_excluded"] += 1
                    continue
            anom = self.model.get_today_anomaly(c, platform=plat)
            if anom is not None:
                stats["cooldown"] += 1
                continue
            if plat == "chatgpt" and not feedback_mode:
                used = self.model.get_account_today_count(c)
                if used >= max_per_acc:
                    stats["quota_done"] += 1
                    continue
            if pro_group and pro_group in pgroups:
                pro_list.append(c)
            else:
                reg_list.append(c)

        eligible = pro_list + reg_list
        stats["eligible"] = len(eligible)
        return eligible, stats

    def _candidate_profiles_to_launch(self, platform: str = "chatgpt") -> list[dict[str, Any]]:
        """Returns offline BrowserManager profiles matching current group/quota rules (Pro group first)."""
        plat = "flow" if str(platform).strip().lower() == "flow" else "chatgpt"
        settings = self.model.settings
        group_filter = str(
            settings.get("flow_browser_group") if plat == "flow" else settings.get("browser_group")
            or ""
        ).strip()
        pro_group = str(settings.get("pro_browser_group") or "").strip()
        max_per_acc = max(1, int(settings.get("max_tasks_per_account") or settings.get("max_per_account") or 3))
        feedback_mode = self._is_feedback_quota_mode()

        online_clients = self.gateway.get_online_clients(platform=plat)
        online_pids: set[str] = set()
        for c in online_clients:
            prof = self.bm_model.match_client_to_profile(c)
            if prof and prof.get("id"):
                online_pids.add(str(prof["id"]))

        pro_cands: list[dict[str, Any]] = []
        reg_cands: list[dict[str, Any]] = []
        for prof in (getattr(self.bm_model, "profiles", None) or []):
            pid = str(prof.get("id") or "")
            if not pid or pid in online_pids or pid in self._launched_profile_ids or pid in self._launching_profiles or pid in self._failed_profile_ids:
                continue
            pgroups = list(prof.get("groups") or [])
            if group_filter and group_filter not in ("全部", "__ALL__", "__CHECKED__"):
                if group_filter not in pgroups and (not pro_group or pro_group not in pgroups):
                    continue
            pseudo_client = {
                "client_id": pid,
                "email": str(prof.get("email") or ""),
                "instance_id": str(prof.get("instance_id") or ""),
            }
            if self.model.get_today_anomaly(pseudo_client, platform=plat) is not None:
                continue
            if plat == "chatgpt" and not feedback_mode and self.model.get_account_today_count(pseudo_client) >= max_per_acc:
                continue
            if pro_group and pro_group in pgroups:
                pro_cands.append(prof)
            else:
                reg_cands.append(prof)
        return pro_cands + reg_cands

    def _find_profile_by_id(self, profile_id: str) -> dict[str, Any] | None:
        if not profile_id:
            return None
        for prof in (getattr(self.bm_model, "profiles", None) or []):
            if str(prof.get("id") or "") == profile_id:
                return prof
        return None

    async def _maybe_launch_candidates(self, platform: str, needed: int) -> int:
        if needed <= 0 or not self._auto_launch_enabled():
            return 0
        plat = "flow" if str(platform).strip().lower() == "flow" else "chatgpt"
        cands = self._candidate_profiles_to_launch(plat)[:needed]
        if not cands:
            return 0

        launched_any = 0
        for prof in cands:
            pid = str(prof.get("id") or "")
            url = str(
                (prof.get("flow_url") or _DEFAULT_FLOW_URL)
                if plat == "flow"
                else (prof.get("gpt_url") or _DEFAULT_GPT_URL)
            ).strip()
            self._launching_profiles.add(pid)
            try:
                ok = await asyncio.to_thread(launch_profile_sync, prof, url)
                if ok:
                    self._launched_profile_ids.add(pid)
                    launched_any += 1
                    self._log(f"🚀 自动拉起浏览器分身 [{prof.get('display_name') or pid}] ({plat})")
                else:
                    self._failed_profile_ids.add(pid)
                    self._log(f"⚠️ 拉起浏览器失败 [{prof.get('display_name') or pid}]", level="warn")
            except Exception as exc:
                self._failed_profile_ids.add(pid)
                self._log(f"⚠️ 拉起浏览器异常 [{prof.get('display_name') or pid}]: {exc}", level="warn")
            finally:
                self._launching_profiles.discard(pid)

        if launched_any > 0:
            wait_sec = max(10, min(120, int(self.model.settings.get("page_load_timeout_sec", 45) or 45)))
            deadline = time.monotonic() + wait_sec
            while self._is_running and not self._stop_requested and time.monotonic() < deadline:
                eligible, _ = self._eligible_online_clients(plat)
                if len(eligible) >= launched_any:
                    break
                await asyncio.sleep(1.5)
        return launched_any

    async def _close_launched_profile(self, profile_id: str) -> None:
        if not profile_id or profile_id not in self._launched_profile_ids:
            return
        prof = self._find_profile_by_id(profile_id)
        self._launched_profile_ids.discard(profile_id)
        if not prof:
            return
        try:
            await asyncio.to_thread(close_profile_os_sync, prof)
            self._log(f"🧹 已回收关闭单窗分身 [{prof.get('display_name') or profile_id}]")
        except Exception:
            pass

    def preview_allocation(
        self,
        *,
        scope: str = "global_all",
        project_name: str = "",
        stage: str = GPT_STAGE_ASSETS,
        checked_projects: list[str] | None = None,
        only_task_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Dry-run browser allocation preview without mutating queue state."""
        pending = self._filter_tasks_for_scope(
            scope=scope or "global_all",
            project_name=project_name or "",
            stage=normalize_gpt_stage(stage),
            checked_projects=set(checked_projects or []),
            only_task_ids=set(only_task_ids) if only_task_ids else None,
        )
        engine = str(self.model.settings.get("image_engine") or "gpt").strip().lower()
        plat = "flow" if engine == "flow" else "chatgpt"
        online_c, stats = self._eligible_online_clients(plat)
        cands = self._candidate_profiles_to_launch(plat)
        concurrency = max(1, int(self.model.settings.get("batch_concurrency", 3) or 3))
        return {
            "engine": engine,
            "platform": plat,
            "pending_count": len(pending),
            "batch_concurrency": concurrency,
            "auto_launch": bool(self.model.settings.get("auto_launch_browsers", False)),
            "single_window": bool(self.model.settings.get("single_window_mode", False)),
            "eligible_online": [
                {"client_id": c.get("client_id"), "email": c.get("email") or "", "platform": c.get("platform") or plat}
                for c in online_c
            ],
            "candidate_profiles": [
                {
                    "id": p.get("id"),
                    "display_name": p.get("display_name") or p.get("id"),
                    "email": p.get("email") or "",
                    "groups": list(p.get("groups") or []),
                }
                for p in cands[:40]
            ],
            "cooldown_count": stats["cooldown"],
            "quota_done_count": stats["quota_done"],
            "not_logged_in_count": stats["not_logged_in"],
            "sample_tasks": [
                {
                    "id": t.get("id"),
                    "name": t.get("name"),
                    "project_name": t.get("project_name"),
                    "stage": t.get("stage"),
                    "slot_label": self.model.get_task_slot_label(t),
                }
                for t in pending[:15]
            ],
        }

    def _ensure_watchdog(self) -> None:
        if self._watchdog_task and not self._watchdog_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
            self._watchdog_task = loop.create_task(self._watchdog_loop())
        except RuntimeError:
            pass

    async def _watchdog_loop(self) -> None:
        """Monitors active batches for timeouts and rescues late-arriving files already on disk."""
        while self._is_running and not self._stop_requested:
            try:
                await asyncio.sleep(15.0)
                if not self._is_running or self._stop_requested:
                    break
                timeout_sec = max(60, int(self.model.settings.get("task_timeout_sec", 300) or 300)) + 60
                now_m = time.monotonic()
                expired: list[tuple[str, dict[str, Any]]] = []
                for bid, binfo in list(self._active_batches.items()):
                    if now_m - float(binfo.get("started_at") or now_m) > timeout_sec:
                        expired.append((bid, binfo))
                if not expired:
                    continue
                for bid, binfo in expired:
                    self._active_batches.pop(bid, None)
                    self._closed_batch_ids.append(bid)
                    cid = str(binfo.get("client_id") or "")
                    rescued = 0
                    reverted = 0
                    for tid in binfo.get("task_ids") or []:
                        t = self.model.get_task_by_id(tid)
                        if not t or t.get("status") != "running":
                            continue
                        existing = self.model.find_task_existing_files(t)
                        if existing:
                            self.model.update_task(tid, status="success", message="看门狗迟到抢救：检测到成图已落盘")
                            self._done_count += 1
                            rescued += 1
                        else:
                            self.model.update_task(tid, status="pending", assigned_client="", message="批次超时未落盘，看门狗回收改派")
                            reverted += 1
                    self._log(f"🐶 看门狗回收超时批次 {bid} ({cid})：抢救 {rescued} · 退回 {reverted}", level="warn")
                    if cid:
                        await self.gateway.send_rpc_action_async(cid, "stop_gpt_tasks", {"batch_id": bid})
                    if binfo.get("profile_id") and bool(self.model.settings.get("single_window_mode", False)):
                        await self._close_launched_profile(str(binfo["profile_id"]))
                await self._dispatch_next_batch()
                if not self._active_batches and not self._filter_tasks_for_scope(
                    scope=self._run_scope,
                    project_name=self._current_project,
                    stage=self._current_stage,
                    checked_projects=self._checked_projects,
                    only_task_ids=self._only_task_ids,
                ):
                    self._is_running = False
                    self._log(f"🏁 本轮全自动生图结束：成功 {self._done_count} · 失败 {self._fail_count}")
                self._publish_state(refresh_slots=True)
            except asyncio.CancelledError:
                break
            except Exception:
                pass

    async def start_run(
        self,
        *,
        scope: str = "global_all",
        project_name: str = "",
        stage: str = GPT_STAGE_ASSETS,
        checked_projects: list[str] | None = None,
        only_task_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        if self._is_running:
            return {"ok": False, "error": "全自动生图任务正在执行中，请先等待完成或点击停止"}

        rec = self.model.reset_unfinished_tasks_to_pending(
            include_failed=False,
            include_running=True,
            message="检测到残留「生成中」状态，已自动恢复为待生成",
        )
        if rec.get("total"):
            self._log(f"♻️ 自动恢复 {rec['total']} 条残留「生成中」任务为待生成")

        self._run_scope = scope or "global_all"
        self._current_project = project_name or ""
        self._current_stage = normalize_gpt_stage(stage)
        self._checked_projects = set(checked_projects or [])
        self._only_task_ids = set(str(x) for x in only_task_ids if x) if only_task_ids else None

        pending = self._filter_tasks_for_scope(
            scope=self._run_scope,
            project_name=self._current_project,
            stage=self._current_stage,
            checked_projects=self._checked_projects,
            only_task_ids=self._only_task_ids,
        )
        if not pending:
            return {"ok": False, "error": "所选范围内没有「待生成」状态的任务"}

        engine = str(self.model.settings.get("image_engine") or "gpt").strip().lower()
        run_plat = "flow" if engine == "flow" else "chatgpt"
        self._dual_phase = "flow" if run_plat == "flow" else "gpt"
        self._dual_flow_started = (run_plat == "flow")

        self._active_platform = run_plat
        self._is_running = True
        self._stop_requested = False
        self._batch_idx = 0
        self._done_count = 0
        self._fail_count = 0
        self._consec_fails.clear()
        self._failed_profile_ids.clear()
        self._active_batches.clear()

        clients, stats = self._eligible_online_clients(platform=run_plat)
        if not clients and self._auto_launch_enabled():
            concurrency = max(1, int(self.model.settings.get("batch_concurrency", 3) or 3))
            needed = min(concurrency, len(pending))
            await self._maybe_launch_candidates(run_plat, needed)
            clients, stats = self._eligible_online_clients(platform=run_plat)

        if not clients and engine == "gpt_then_flow" and run_plat == "chatgpt":
            flow_clients, flow_stats = self._eligible_online_clients(platform="flow")
            if flow_clients:
                run_plat = "flow"
                self._active_platform = "flow"
                self._dual_phase = "flow"
                self._dual_flow_started = True
                clients, stats = flow_clients, flow_stats
                self._log("ℹ️ 当前无可用在线 ChatGPT 浏览器，双引擎「先 GPT 后 Flow」自动直接切换至 Flow 生图！")

        if not clients:
            self._is_running = False
            plat_label = "Google Flow (flow.google.com)" if run_plat == "flow" else "ChatGPT (chatgpt.com)"
            return {
                "ok": False,
                "error": f"当前没有可用的在线 {plat_label} 浏览器（在线 {stats['total']} · 冷却 {stats['cooldown']} · 达上限 {stats['quota_done']} · 未登录 {stats['not_logged_in']}）",
                "stats": stats,
            }

        dispatched = await self._dispatch_next_batch()
        if dispatched <= 0:
            self._is_running = False
            self._publish_state()
            return {"ok": False, "error": "未能派发任何生图任务"}

        self._ensure_watchdog()
        self._publish_state(refresh_slots=True)
        return {"ok": True, "dispatched": dispatched, "platform": self._active_platform}

    async def stop_run(self) -> dict[str, Any]:
        self._stop_requested = True
        if self._watchdog_task and not self._watchdog_task.done():
            self._watchdog_task.cancel()
        self._watchdog_task = None

        reverted = 0
        stopped = 0
        close_pids = list(self._launched_profile_ids)
        for bid, binfo in list(self._active_batches.items()):
            self._active_batches.pop(bid, None)
            self._closed_batch_ids.append(bid)
            cid = str(binfo.get("client_id") or "")
            if cid:
                await self.gateway.send_rpc_action_async(cid, "stop_gpt_tasks", {"batch_id": bid})
                stopped += 1
            for tid in binfo.get("task_ids") or []:
                t = self.model.get_task_by_id(tid)
                if t and t.get("status") == "running":
                    self.model.update_task(tid, status="pending", assigned_client="", message="已手动停止，退回待生成")
                    reverted += 1

        for pid in close_pids:
            await self._close_launched_profile(pid)

        rec = self.model.reset_unfinished_tasks_to_pending(
            include_failed=False,
            include_running=True,
            message="已手动停止，退回待生成",
        )
        reverted += int(rec.get("total") or 0)
        self._is_running = False
        self._log(f"⏹ 已停止全自动生图（通知 {stopped} 个浏览器，{reverted} 条进行中任务退回待生成）")
        self._publish_state(refresh_slots=True)
        return {"ok": True, "stopped_browsers": stopped, "reverted_tasks": reverted}

    async def _dispatch_next_batch(self) -> int:
        if not self._is_running or self._stop_requested:
            return 0
        pending = self._filter_tasks_for_scope(
            scope=self._run_scope,
            project_name=self._current_project,
            stage=self._current_stage,
            checked_projects=self._checked_projects,
            only_task_ids=self._only_task_ids,
        )
        if not pending:
            return 0

        plat = self._active_platform
        concurrency = max(1, int(self.model.settings.get("batch_concurrency", 3) or 3))
        avail_slots = max(0, concurrency - len(self._active_batches))
        if avail_slots <= 0:
            return 0

        clients, _stats = self._eligible_online_clients(platform=plat)
        if len(clients) < min(avail_slots, len(pending)) and self._auto_launch_enabled():
            need_launch = min(avail_slots, len(pending)) - len(clients)
            await self._maybe_launch_candidates(plat, need_launch)
            clients, _stats = self._eligible_online_clients(platform=plat)

        if not clients:
            engine = str(self.model.settings.get("image_engine") or "gpt").strip().lower()
            if engine == "gpt_then_flow" and plat == "chatgpt" and not self._dual_flow_started:
                flow_clients, _ = self._eligible_online_clients(platform="flow")
                if not flow_clients and self._auto_launch_enabled():
                    await self._maybe_launch_candidates("flow", min(avail_slots, len(pending)))
                    flow_clients, _ = self._eligible_online_clients(platform="flow")
                if flow_clients:
                    self._active_platform = "flow"
                    self._dual_phase = "flow"
                    self._dual_flow_started = True
                    plat = "flow"
                    clients = flow_clients
                    self._log("🔄 GPT 浏览器已全部用完或冷却，自动无缝切换至 🌊 Flow 生图引擎接力！")
            if not clients:
                return 0

        batch_size = min(avail_slots, len(clients), len(pending))
        if batch_size <= 0:
            return 0

        picked_clients = clients[:batch_size]
        picked_tasks = pending[:batch_size]
        self._batch_idx += 1
        collage_over_3 = bool(self.model.settings.get("auto_collage_over_3", self.model.settings.get("collage_over_3", True)))
        timeout_sec = max(60, int(self.model.settings.get("task_timeout_sec", 300) or 300))
        upload_timeout_sec = max(30, min(900, int(self.model.settings.get("upload_timeout_sec", 180) or 180)))
        image_load_grace_sec = max(10, min(300, int(self.model.settings.get("image_load_grace_sec", 45) or 45)))
        max_consec = max(1, min(20, int(self.model.settings.get("max_consecutive_fails", 3) or 3)))

        batch_settings = {
            "platform": plat,
            "create_image": True,
            "web_search": bool(self.model.settings.get("web_search", False)),
            "auto_nudge": bool(self.model.settings.get("auto_nudge", True)),
            "timeout_ms": timeout_sec * 1000,
            "upload_timeout_ms": upload_timeout_sec * 1000,
            "image_load_grace_ms": image_load_grace_sec * 1000,
            "max_consecutive_fails": max_consec,
            "flow_image_model": str(self.model.settings.get("flow_image_model") or "nano_banana_3"),
            "flow_image_resolution": str(self.model.settings.get("flow_image_resolution") or "2K"),
            "flow_image_thinking": str(self.model.settings.get("flow_image_thinking") or "中"),
        }

        dispatched = 0
        for c, t in zip(picked_clients, picked_tasks):
            cid = str(c["client_id"])
            prof = self.bm_model.match_client_to_profile(c)
            pid = str((prof or {}).get("id") or "")
            self.model.update_task(t["id"], status="running", assigned_client=cid, message=f"第 {self._batch_idx} 批准备参考图中...")
            raw_imgs = list(t.get("images") or t.get("image_paths") or [])
            used_collage = False
            ref_legend = []
            try:
                upload_paths, used_collage, ref_legend = await asyncio.to_thread(
                    prepare_gpt_upload_files,
                    raw_imgs,
                    self._prep_dir,
                    str(t["id"]),
                    auto_collage_over_3=collage_over_3,
                )
                upload_files = [str(p) for p in upload_paths]
            except Exception as exc:
                self._log(f"⚠️ [{cid}] 参考图拼图预处理异常({t.get('name')}): {exc}，回退原图", level="warn")
                upload_files = [p for p in raw_imgs if Path(p).is_file()]

            final_prompt = build_gpt_final_prompt(
                str(t.get("prompt") or ""),
                str(t.get("size") or ""),
                ref_legend=ref_legend,
                used_collage=used_collage,
            )
            bid = f"{'flowimg' if plat == 'flow' else 'gptbatch'}_{uuid.uuid4().hex[:8]}"
            payload_task = {
                "task_id": t["id"],
                "name": t.get("name") or t["id"],
                "project_name": t.get("project_name") or DEFAULT_PROJECT_NAME,
                "stage": normalize_gpt_stage(t.get("stage")),
                "slot_label": self.model.get_task_slot_label(t),
                "prompt": final_prompt,
                "size": str(t.get("size") or ""),
                "upload_paths": upload_files,
                "output_dir": str(self.model.resolve_task_output_dir(t)),
            }
            ok = await self.gateway.send_gpt_tasks_to_client_async(cid, bid, [payload_task], settings=batch_settings)
            if ok:
                self._active_batches[bid] = {
                    "client_id": cid,
                    "profile_id": pid,
                    "platform": plat,
                    "email": str(c.get("email") or ""),
                    "instance_id": str(c.get("instance_id") or ""),
                    "task_ids": [t["id"]],
                    "started_at": time.monotonic(),
                }
                dispatched += 1
            else:
                self.model.update_task(t["id"], status="pending", assigned_client="", message="浏览器连接中断，退回待生成")

        if dispatched > 0:
            plat_tag = "🌊 Flow" if plat == "flow" else "🎨 GPT"
            self._log(f"📦 [{plat_tag}] 已派发第 {self._batch_idx} 批：共 {dispatched} 个浏览器并行出图")
        return dispatched

    async def _send_ack(
        self,
        cid: str,
        req_id: str,
        *,
        ok: bool,
        saved_paths: list[str] | None = None,
        error: str = "",
        reason: str = "",
        retryable: bool = False,
    ) -> None:
        if not (cid and req_id):
            return
        names = [Path(p).name for p in (saved_paths or []) if p]
        await self.gateway.send_rpc_action_async(
            cid,
            "gpt_task_result_ack",
            {
                "ok": bool(ok),
                "saved_count": len(names),
                "saved_names": names,
                "error": str(error or ""),
                "reason": str(reason or ""),
                "retryable": bool(retryable),
            },
            request_id=req_id,
        )

    async def on_hosted_event(self, payload: dict[str, Any]) -> None:
        ev_type = str(payload.get("type") or "")
        if not ev_type.startswith("gpt_"):
            return
        cid = str(payload.get("client_id") or "")
        msg = payload.get("message") if isinstance(payload.get("message"), dict) else {}
        bid = str(msg.get("batch_id") or "")
        tid = str(msg.get("task_id") or "")

        if ev_type == "gpt_task_result":
            req_id = str(msg.get("request_id") or "").strip()
            bt_key = (bid, tid)
            if bid and tid and bt_key in self._saved_batch_task_keys:
                await self._send_ack(cid, req_id, ok=True, saved_paths=self._saved_batch_task_keys[bt_key])
                return
            if bid and bid in self._closed_batch_ids:
                await self._send_ack(cid, req_id, ok=False, reason="closed_batch", error="批次已中止")
                return

            imgs = msg.get("images") or []
            raw_b64 = [(im.get("data_url") if isinstance(im, dict) else str(im or "")) for im in imgs]
            try:
                saved = await asyncio.to_thread(
                    self.model.save_generated_images,
                    tid,
                    raw_b64,
                    chat_url=str(msg.get("chat_url") or ""),
                    client_id=cid,
                    expected_project_name=str(msg.get("project_name") or ""),
                    expected_stage=str(msg.get("stage") or ""),
                    expected_slot_label=str(msg.get("slot_label") or ""),
                )
                if bid and tid:
                    self._saved_batch_task_keys[bt_key] = list(saved)
                self._done_count += 1
                self._consec_fails.pop(cid, None)
                cinfo = self.gateway.get_client(cid) or {"client_id": cid}
                binfo = self._active_batches.get(bid, {})
                if (binfo.get("platform") or self._active_platform) == "chatgpt":
                    self.model.record_account_success(cinfo)
                await self._send_ack(cid, req_id, ok=True, saved_paths=saved)
                self._log(f"✅ [{cid}] 成图已落盘：{', '.join(Path(p).name for p in saved)}")
                self._publish_state(refresh_slots=True, project_name=str(msg.get("project_name") or ""))
            except CrossTaskImageCollisionError as ce:
                await self._send_ack(cid, req_id, ok=False, reason="cross_task_collision", error=str(ce))
                self._log(f"🛡️ [{cid}] 防串图拦截：{ce}", level="warn")
            except Exception as exc:
                await self._send_ack(cid, req_id, ok=False, reason="save_failed", error=str(exc), retryable=True)
                self._log(f"❌ [{cid}] 保存图片失败 ({tid}): {exc}", level="error")
            return

        if ev_type == "gpt_account_anomaly":
            binfo = self._active_batches.get(bid, {})
            plat = str(msg.get("platform") or binfo.get("platform") or self._active_platform or "chatgpt").strip().lower()
            reason = str(msg.get("reason") or "quota_exceeded").strip()
            detail = str(msg.get("message") or msg.get("detail") or reason).strip()
            cd_hours = float(msg.get("cooldown_hours") or QUOTA_DEFAULT_COOLDOWN_HOURS)
            cinfo = self.gateway.get_client(cid) or {"client_id": cid, "email": binfo.get("email", ""), "instance_id": binfo.get("instance_id", "")}
            self.model.mark_account_anomaly(
                cinfo,
                reason,
                detail,
                email=str(cinfo.get("email") or ""),
                client_id=cid,
                instance_id=str(cinfo.get("instance_id") or ""),
                platform=plat,
                cooldown_hours=cd_hours,
            )
            self._log(f"🧊 [{cid}] 检测到账号配额/异常({plat}/{reason})：{detail}（冷却 {cd_hours:.1f}h）", level="warn")
            pid = str(binfo.get("profile_id") or "")
            if pid and self._auto_launch_enabled():
                await self._close_launched_profile(pid)
            self._publish_state(refresh_slots=False)
            return

        if ev_type == "gpt_task_status":
            if bid and bid in self._closed_batch_ids:
                return
            raw_st = str(msg.get("status") or "running").strip().lower()
            err_or_prog = str(msg.get("error") or msg.get("progress_text") or "")
            if raw_st == "failed":
                reason = str(msg.get("reason") or "task_failed").strip().lower()
                binfo = self._active_batches.get(bid, {})
                plat = str(msg.get("platform") or binfo.get("platform") or self._active_platform or "chatgpt").strip().lower()
                max_consec = max(1, min(20, int(self.model.settings.get("max_consecutive_fails", 3) or 3)))
                if reason in _HARD_ACCOUNT_STOP_REASONS or bool(msg.get("hard_stop")):
                    cd_h = float(msg.get("cooldown_hours") or QUOTA_DEFAULT_COOLDOWN_HOURS)
                    cinfo = self.gateway.get_client(cid) or {"client_id": cid}
                    self.model.mark_account_anomaly(cinfo, reason, err_or_prog, client_id=cid, platform=plat, cooldown_hours=cd_h)
                    if tid:
                        self.model.update_task(tid, status="pending", assigned_client="", message=f"账号冷却({reason})，自动改派其他浏览器")
                    self._log(f"🧊 [{cid}] 账号硬停({reason})：{err_or_prog}，任务已退回改派", level="warn")
                elif reason in _SKIP_ONLY_REASONS or bool(msg.get("skip_only")):
                    self._fail_count += 1
                    if tid:
                        self.model.update_task(tid, status="failed", message=f"已跳过(内容防护): {err_or_prog}")
                    self._log(f"⏭️ [{cid}] 内容防护跳过 ({tid})：{err_or_prog}", level="warn")
                else:
                    self._fail_count += 1
                    consec = self._consec_fails.get(cid, 0) + 1
                    self._consec_fails[cid] = consec
                    if tid:
                        self.model.update_task(tid, status="failed", message=err_or_prog or "执行失败")
                    self._log(f"⚠️ [{cid}] 任务失败({reason})：{err_or_prog} (连败 {consec}/{max_consec})", level="warn")
                    if consec >= max_consec:
                        cinfo = self.gateway.get_client(cid) or {"client_id": cid}
                        cd_h = float(self.model.settings.get("cooldown_hours") or QUOTA_DEFAULT_COOLDOWN_HOURS)
                        self.model.mark_account_anomaly(
                            cinfo,
                            "consecutive_fails",
                            f"连续失败 {consec} 次自动冷却",
                            client_id=cid,
                            platform=plat,
                            cooldown_hours=cd_h,
                        )
                        self._log(f"🧊 [{cid}] 触发连败冷却（{consec} 次），已标记冷却 {cd_h:.1f}h", level="warn")
                        self._consec_fails.pop(cid, None)
                self._publish_state(refresh_slots=True)
            else:
                if tid:
                    cur = self.model.get_task_by_id(tid)
                    if cur and cur.get("status") != "success":
                        self.model.update_task(tid, status="running", assigned_client=cid, message=err_or_prog, persist=False)
                self._publish_state(refresh_slots=False)
            return

        if ev_type == "gpt_batch_finished":
            binfo = self._active_batches.pop(bid, None)
            if binfo:
                for btid in binfo.get("task_ids") or []:
                    t = self.model.get_task_by_id(btid)
                    if t and t.get("status") == "running":
                        self.model.update_task(btid, status="pending", assigned_client="", message="批次结束未落盘，自动退回待生成")
                pid = str(binfo.get("profile_id") or "")
                if pid and bool(self.model.settings.get("single_window_mode", False)):
                    await self._close_launched_profile(pid)
            if self._is_running and not self._stop_requested:
                dispatched = await self._dispatch_next_batch()
                if dispatched == 0 and not self._active_batches:
                    self._is_running = False
                    self._log(f"🏁 本轮全自动生图结束：成功 {self._done_count} · 失败 {self._fail_count}")
            self._publish_state(refresh_slots=True)
