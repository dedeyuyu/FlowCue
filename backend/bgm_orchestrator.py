# -*- coding: utf-8 -*-
"""
Zero-PyQt6 Headless Gemini Web BGM Orchestrator for FlowCue v3.0.
Upgraded with:
  - Fixed `save_generated_audio(tid, audio_bytes, ext=..., original_filename=...)` call
  - Anti-duplicate launch matching via `bm_model.match_client_to_profile(c)` (skips secondary tabs)
  - Auto-closing auto-launched browsers when queue completes, empty, or isolated on fatal error
  - Browser management helpers: `open_single_gemini_browser`, `locate_gemini_browser`, `close_gemini_browsers`
  - Live `gemini_clients` snapshot exposed in `get_run_state()`
  - Top-level `{type: "execute_gemini_music_task", batch_id, task}` envelope + ACK
  - Auto-binding generated BGM into linked Story project `story_edit_notes.json`
"""
from __future__ import annotations

import asyncio
import base64
from collections import deque
from datetime import datetime
import os
from pathlib import Path
import threading
import time
import uuid
from typing import Any

from backend.async_plugin_gateway import AsyncPluginGateway
from backend.event_bus import UIEventBus
from backend.headless_browser_ops import close_profile_os_sync, launch_profile_sync
from models.bgm_library_model import BgmLibraryModel
from models.browser_manager_model import BrowserManagerModel, attach_launch_profile_tag
from models import story_edit_notes as sen

_DEFAULT_GEMINI_URL = "https://gemini.google.com/app"


class HeadlessBgmOrchestrator:
    def __init__(
        self,
        data_dir: Path,
        bgm_model: BgmLibraryModel,
        bm_model: BrowserManagerModel,
        gateway: AsyncPluginGateway,
        event_bus: UIEventBus,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.bgm_model = bgm_model
        self.bm_model = bm_model
        self.gateway = gateway
        self.event_bus = event_bus

        self._lock = threading.RLock()
        self._is_running = False
        self._stop_requested = False
        self._browser_group = ""
        self._auto_launch = False
        self._max_parallel = 2
        self._warmup_sec = 0
        self._only_task_ids: set[str] | None = None

        self._active_by_client: dict[str, dict[str, Any]] = {}
        self._isolated_clients: set[str] = set()
        self._task_retries: dict[str, int] = {}
        self._launched_profile_ids: set[str] = set()

        self._done_count = 0
        self._fail_count = 0
        self._logs: deque[dict[str, str]] = deque(maxlen=150)

        self.gateway.add_hosted_listener(self._on_gateway_event)

    def _log(self, text: str, level: str = "info") -> None:
        self._logs.append({
            "ts": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "text": str(text),
        })

    def get_gemini_clients_snapshot(self) -> list[dict[str, Any]]:
        clients = self.gateway.get_online_clients(platform="gemini")
        tasks_by_id = {
            str(t.get("task_id") or t.get("id") or ""): t
            for t in (self.bgm_model.list_tasks() or [])
        }
        with self._lock:
            active_copy = dict(self._active_by_client)
            isolated_copy = set(self._isolated_clients)
        out: list[dict[str, Any]] = []
        for c in clients:
            cid = str(c.get("client_id") or "")
            act = active_copy.get(cid) or {}
            tid = str(act.get("task_id") or "")
            t_obj = tasks_by_id.get(tid) if tid else None
            prof = self.bm_model.match_client_to_profile(c)
            out.append({
                "client_id": cid,
                "instance_id": str(c.get("instance_id") or ""),
                "name": str(c.get("instance_name") or c.get("name") or (prof or {}).get("display_name") or cid),
                "email": str(c.get("email") or ""),
                "profile": str(c.get("profile") or (prof or {}).get("profile_dir") or (prof or {}).get("display_name") or ""),
                "profile_id": str((prof or {}).get("id") or c.get("launch_profile_id") or ""),
                "status": "isolated" if cid in isolated_copy else str(c.get("status") or "idle"),
                "logged_in": c.get("logged_in"),
                "page_ready": c.get("page_ready"),
                "secondary_tab": bool(c.get("secondary_tab")),
                "active_task_id": tid,
                "active_task_title": str((t_obj or {}).get("title") or tid),
                "progress_text": str((t_obj or {}).get("progress_text") or ""),
            })
        return out

    def get_run_state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "is_running": self._is_running,
                "active_clients": len(self._active_by_client),
                "done_count": self._done_count,
                "fail_count": self._fail_count,
                "isolated_clients": len(self._isolated_clients),
                "browser_group": self._browser_group,
                "auto_launch": self._auto_launch,
                "max_parallel": self._max_parallel,
                "warmup_sec": self._warmup_sec,
                "active_task_ids": [v.get("task_id") for v in self._active_by_client.values()],
                "gemini_clients": self.get_gemini_clients_snapshot(),
                "logs": list(self._logs)[-60:],
            }

    def _publish_state(self, *, refresh_library: bool = False) -> None:
        self.event_bus.publish_threadsafe(
            "bgm_state",
            {
                "run_state": self.get_run_state(),
                "refresh_library": refresh_library,
            },
        )

    def _online_profile_ids(self) -> set[str]:
        pids: set[str] = set()
        for c in self.gateway.get_online_clients(platform="gemini"):
            lpid = str(c.get("launch_profile_id") or "").strip()
            if lpid:
                pids.add(lpid)
            prof = self.bm_model.match_client_to_profile(c)
            if prof and prof.get("id"):
                pids.add(str(prof["id"]))
        return pids

    def _eligible_clients(self) -> list[dict[str, Any]]:
        clients = self.gateway.get_online_clients(platform="gemini")
        out: list[dict[str, Any]] = []
        for c in clients:
            if c.get("secondary_tab"):
                continue
            if c.get("logged_in") is False:
                continue
            cid = str(c.get("client_id") or "")
            if not cid or cid in self._isolated_clients:
                continue
            if self._browser_group and self._browser_group not in ("全部", "__ALL__"):
                prof = self.bm_model.match_client_to_profile(c)
                pgroups = list((prof or {}).get("groups") or [])
                if self._browser_group not in pgroups:
                    continue
            out.append(c)
        return out

    async def _close_client_and_profile(self, cid: str, *, profile_id: str = "", reason: str = "") -> bool:
        closed = False
        if cid:
            try:
                await self.gateway.send_rpc_action_async(cid, "close_browser", {})
                closed = True
            except Exception:
                pass
        pid = profile_id
        if not pid and cid:
            c = next((x for x in self.gateway.get_online_clients(platform="gemini") if str(x.get("client_id") or "") == cid), None)
            if c:
                prof = self.bm_model.match_client_to_profile(c)
                pid = str((prof or {}).get("id") or "")
        if pid:
            prof = next((p for p in (getattr(self.bm_model, "profiles", None) or []) if str(p.get("id") or "") == pid), None)
            if prof:
                try:
                    await asyncio.to_thread(close_profile_os_sync, prof)
                    closed = True
                except Exception:
                    pass
            with self._lock:
                self._launched_profile_ids.discard(pid)
        if closed and reason:
            self._log(f"🧹 已关闭 Gemini 窗口 [{cid or pid}]（{reason}）")
        return closed

    async def open_single_gemini_browser(self, browser_group: str = "") -> dict[str, Any]:
        online_pids = self._online_profile_ids()
        grp = str(browser_group or "").strip()
        candidates: list[dict[str, Any]] = []
        for prof in (getattr(self.bm_model, "profiles", None) or []):
            if not prof.get("enabled", True):
                continue
            pid = str(prof.get("id") or "")
            if not pid or pid in online_pids:
                continue
            if grp and grp not in ("全部", "__ALL__"):
                if grp not in list(prof.get("groups") or []):
                    continue
            candidates.append(prof)
        if not candidates:
            return {"ok": False, "error": "该分组没有未打开的 Gemini 可用分身（已防重拦截重复开窗）"}
        prof = candidates[0]
        pid = str(prof.get("id") or "")
        url = attach_launch_profile_tag(str(prof.get("gemini_url") or _DEFAULT_GEMINI_URL).strip(), pid)
        ok = await asyncio.to_thread(launch_profile_sync, prof, url)
        if ok:
            with self._lock:
                self._launched_profile_ids.add(pid)
            self._log(f"🌐 已打开 Gemini 窗口 [{prof.get('display_name') or pid}]")
            self._publish_state()
            return {"ok": True, "profile_id": pid, "name": str(prof.get("display_name") or pid)}
        return {"ok": False, "error": f"启动浏览器失败：{prof.get('display_name') or pid}"}

    async def locate_gemini_browser(self, client_id: str) -> dict[str, Any]:
        cid = str(client_id or "").strip()
        if not cid:
            return {"ok": False, "error": "client_id 不能为空"}
        ok = await self.gateway.send_rpc_action_async(cid, "locate_browser", {"seconds": 6, "silent": False})
        if ok:
            self._log(f"📍 已发送置顶定位指令 → [{cid}]")
        return {"ok": bool(ok)}

    async def close_gemini_browsers(self, client_ids: list[str]) -> dict[str, Any]:
        closed = 0
        for cid in client_ids or []:
            if await self._close_client_and_profile(str(cid), reason="用户手动关闭"):
                closed += 1
        self._publish_state()
        return {"ok": True, "closed": closed}

    async def _maybe_launch_gemini_windows(self, needed: int) -> int:
        if needed <= 0 or not self._auto_launch:
            return 0
        online_pids = self._online_profile_ids()
        candidates: list[dict[str, Any]] = []
        for prof in (getattr(self.bm_model, "profiles", None) or []):
            if not prof.get("enabled", True):
                continue
            pid = str(prof.get("id") or "")
            if not pid or pid in online_pids or pid in self._launched_profile_ids:
                continue
            if self._browser_group and self._browser_group not in ("全部", "__ALL__"):
                if self._browser_group not in list(prof.get("groups") or []):
                    continue
            candidates.append(prof)

        launched = 0
        for prof in candidates[:needed]:
            pid = str(prof.get("id") or "")
            url = attach_launch_profile_tag(str(prof.get("gemini_url") or _DEFAULT_GEMINI_URL).strip(), pid)
            try:
                ok = await asyncio.to_thread(launch_profile_sync, prof, url)
                if ok:
                    with self._lock:
                        self._launched_profile_ids.add(pid)
                    launched += 1
                    self._log(f"🚀 自动开启 Gemini 窗口 [{prof.get('display_name') or pid}]")
            except Exception as exc:
                self._log(f"⚠️ 开启 Gemini 窗口失败 [{prof.get('display_name') or pid}]: {exc}", level="warn")

        if launched > 0:
            wait_s = max(10, int(self._warmup_sec or 0) or 25)
            deadline = time.monotonic() + wait_s
            while self._is_running and not self._stop_requested and time.monotonic() < deadline:
                if len(self._eligible_clients()) >= launched:
                    break
                await asyncio.sleep(1.5)
        return launched

    async def _close_all_auto_launched(self, reason: str) -> None:
        with self._lock:
            to_close = list(self._launched_profile_ids)
            self._launched_profile_ids.clear()
        for pid in to_close:
            await self._close_client_and_profile("", profile_id=pid, reason=reason)

    async def start_run(
        self,
        task_ids: list[str] | None = None,
        *,
        browser_group: str = "",
        auto_launch: bool = False,
        max_parallel: int = 2,
        warmup_sec: int = 0,
    ) -> dict[str, Any]:
        with self._lock:
            self._browser_group = str(browser_group or "").strip()
            self._auto_launch = bool(auto_launch)
            self._max_parallel = max(1, min(12, int(max_parallel or 2)))
            self._warmup_sec = max(0, min(180, int(warmup_sec or 0)))
            self._only_task_ids = set(task_ids) if task_ids else None
            self._isolated_clients.clear()
            self._task_retries.clear()
            self._is_running = True
            self._stop_requested = False

        clients = self._eligible_clients()
        if not clients and self._auto_launch:
            await self._maybe_launch_gemini_windows(self._max_parallel)
            clients = self._eligible_clients()

        if not clients:
            with self._lock:
                self._is_running = False
            self._publish_state()
            return {"ok": False, "error": "当前没有在线的 Gemini 网页端 (gemini.google.com) 浏览器连接"}

        dispatched = await self._dispatch_available()
        if dispatched == 0 and not self._active_by_client:
            with self._lock:
                self._is_running = False
            if self._auto_launch:
                await self._close_all_auto_launched("队列已无待生成任务")
            self._publish_state()
            return {"ok": True, "dispatched": 0, "message": "暂无待生成的音乐任务或在线窗口均忙碌"}
        self._publish_state()
        return {"ok": True, "dispatched": dispatched}

    async def stop_run(self) -> dict[str, Any]:
        with self._lock:
            self._stop_requested = True
            self._is_running = False
            active = list(self._active_by_client.items())
            self._active_by_client.clear()

        reverted = 0
        for cid, info in active:
            tid = str(info.get("task_id") or "")
            if tid:
                self.bgm_model.update_task(tid, status="pending", progress_text="已手动停止，退回待生成")
                reverted += 1
            await self.gateway.send_rpc_action_async(cid, "stop_gemini_music", {"batch_id": info.get("batch_id")})

        await self._close_all_auto_launched("已手动停止生乐队列")
        self._log(f"⏹ 已停止 Gemini 配乐队列（回收 {reverted} 首进行中任务）")
        self._publish_state()
        return {"ok": True, "reverted": reverted}

    def retry_failed(self) -> dict[str, Any]:
        if hasattr(self.bgm_model, "reset_failed_or_running_tasks"):
            res = self.bgm_model.reset_failed_or_running_tasks(include_running=True)
            cnt = int(res.get("reset_count") or res.get("count") or 0) if isinstance(res, dict) else int(res or 0)
        else:
            cnt = 0
            for t in self.bgm_model.list_tasks():
                if str(t.get("status") or "") in ("failed", "running"):
                    tid = str(t.get("task_id") or t.get("id") or "")
                    if tid:
                        self.bgm_model.update_task(tid, status="pending", error="", progress_text="")
                        cnt += 1
        with self._lock:
            self._isolated_clients.clear()
        self._log(f"🔁 已将 {cnt} 首失败/卡住任务重置为待生成")
        self._publish_state()
        return {"ok": True, "reset_count": cnt}

    async def _dispatch_available(self) -> int:
        with self._lock:
            busy_cids = set(self._active_by_client.keys())
            busy_tids = {str(v.get("task_id") or "") for v in self._active_by_client.values()}
            only_ids = self._only_task_ids
            max_par = self._max_parallel

        avail_slots = max(0, max_par - len(busy_cids))
        if avail_slots <= 0:
            return 0

        pending = [
            t for t in self.bgm_model.list_tasks()
            if str(t.get("status") or "") == "pending"
            and str(t.get("task_id") or t.get("id") or "") not in busy_tids
            and (only_ids is None or str(t.get("task_id") or t.get("id") or "") in only_ids)
        ]
        if not pending:
            return 0

        idle_clients = [c for c in self._eligible_clients() if str(c.get("client_id") or "") not in busy_cids]
        if len(idle_clients) < min(avail_slots, len(pending)) and self._auto_launch:
            await self._maybe_launch_gemini_windows(min(avail_slots, len(pending)) - len(idle_clients))
            idle_clients = [c for c in self._eligible_clients() if str(c.get("client_id") or "") not in busy_cids]
        if not idle_clients:
            return 0

        dispatched = 0
        for c, task in zip(idle_clients[:avail_slots], pending[:avail_slots]):
            cid = str(c["client_id"])
            tid = str(task.get("task_id") or task.get("id") or "")
            bid = f"gemmusic_{uuid.uuid4().hex[:8]}"
            prof = self.bm_model.match_client_to_profile(c)
            payload_task = dict(task)
            payload_task["task_id"] = tid
            ok = await self.gateway.send_gemini_music_task_to_client_async(cid, bid, payload_task)
            if ok:
                with self._lock:
                    self._active_by_client[cid] = {
                        "batch_id": bid,
                        "task_id": tid,
                        "profile_id": str((prof or {}).get("id") or ""),
                        "started_at": time.time(),
                    }
                self.bgm_model.update_task(tid, status="running", progress_text="已派发至 Gemini 网页端生成中...", error="")
                self._log(f"🎵 已派发《{task.get('title') or tid}》→ [{cid}]")
                dispatched += 1
        return dispatched

    async def _on_gateway_event(self, payload: dict[str, Any]) -> None:
        ev_type = str(payload.get("type") or "")
        if not ev_type.startswith("gemini_music_"):
            return
        cid = str(payload.get("client_id") or "")
        msg = payload.get("message") if isinstance(payload.get("message"), dict) else {}
        tid = str(msg.get("task_id") or "")
        req_id = str(msg.get("request_id") or "")

        if ev_type == "gemini_music_task_status":
            prog = str(msg.get("message") or msg.get("progress_text") or msg.get("status") or "")
            if tid:
                self.bgm_model.update_task(tid, progress_text=prog[:200])
            self._publish_state()
            return

        if ev_type == "gemini_music_task_result":
            ok = bool(msg.get("ok"))
            saved_path = ""
            err_msg = str(msg.get("error") or "")

            if ok:
                try:
                    raw_b64 = str(msg.get("audio_base64") or msg.get("data_url") or "")
                    if "," in raw_b64 and raw_b64.startswith("data:"):
                        raw_b64 = raw_b64.split(",", 1)[1]
                    audio_bytes = base64.b64decode(raw_b64)
                    ext = str(msg.get("ext") or ".mp3")
                    saved_res = await asyncio.to_thread(
                        self.bgm_model.save_generated_audio,
                        tid,
                        audio_bytes,
                        ext=ext,
                        original_filename=str(msg.get("filename") or ""),
                    )
                    if isinstance(saved_res, dict):
                        track_obj = saved_res.get("track") if isinstance(saved_res.get("track"), dict) else {}
                        saved_path = str(track_obj.get("path") or saved_res.get("path") or saved_res.get("file_path") or "")
                    elif isinstance(saved_res, (str, Path)):
                        saved_path = str(saved_res)
                except Exception as exc:
                    ok = False
                    err_msg = f"保存生成音频失败: {exc}"

            if ok:
                self.bgm_model.update_task(
                    tid,
                    status="done",
                    output_path=saved_path,
                    progress_text="✅ 已保存并入库",
                    error="",
                )
                with self._lock:
                    self._done_count += 1
                    self._task_retries.pop(tid, None)
                self._log(f"✅ [{cid}] 配乐完成并入库: {Path(saved_path).name if saved_path else tid}")
                try:
                    t_meta = next((t for t in self.bgm_model.list_tasks() if str(t.get("task_id") or t.get("id") or "") == tid), None)
                    pdir = str((t_meta or {}).get("linked_project_dir") or "").strip()
                    if pdir and os.path.isdir(pdir) and saved_path:
                        notes = sen.load_project_edit_notes(pdir)
                        bc = sen.normalize_bgm_config(notes.get("bgm_config"))
                        bc["bgm_path"] = saved_path
                        if bc.get("mode") in ("none", ""):
                            bc["mode"] = "library"
                        notes["bgm_config"] = bc
                        sen.save_project_edit_notes(pdir, notes)
                except Exception:
                    pass
            else:
                with self._lock:
                    retries = self._task_retries.get(tid, 0)
                    can_retry = tid and retries < 1 and len(self._eligible_clients()) > 1
                    if can_retry:
                        self._task_retries[tid] = retries + 1
                        self._isolated_clients.add(cid)
                if can_retry:
                    self.bgm_model.update_task(
                        tid,
                        status="pending",
                        progress_text="⏳ 窗口异常已隔离，自动换窗重试 (1/1)",
                        error=err_msg[:200],
                    )
                    self._log(f"🔄 [{cid}] 异常已隔离，任务 {tid} 自动换窗重试", level="warn")
                    if self._auto_launch:
                        await self._close_client_and_profile(cid, reason="窗口异常自动换窗")
                else:
                    self.bgm_model.update_task(
                        tid,
                        status="failed",
                        progress_text="❌ 生成失败",
                        error=err_msg[:260],
                    )
                    with self._lock:
                        self._fail_count += 1
                    self._log(f"❌ [{cid}] 配乐失败({tid}): {err_msg[:120]}", level="error")

            if req_id:
                await self.gateway.send_gemini_music_ack_async(
                    cid, req_id, ok=ok, data={"task_id": tid, "saved_path": saved_path, "error": err_msg}
                )
            with self._lock:
                self._active_by_client.pop(cid, None)

            if self._is_running and not self._stop_requested:
                more = await self._dispatch_available()
                if more == 0 and not self._active_by_client:
                    with self._lock:
                        self._is_running = False
                    if self._auto_launch:
                        await self._close_all_auto_launched("队列全部完成")
                    self._log("🏁 Gemini 配乐队列全部执行完毕！")
            self._publish_state(refresh_library=ok)
            return

        if ev_type == "gemini_music_batch_finished":
            with self._lock:
                self._active_by_client.pop(cid, None)
            if self._is_running and not self._stop_requested:
                more = await self._dispatch_available()
                if more == 0 and not self._active_by_client:
                    with self._lock:
                        self._is_running = False
                    if self._auto_launch:
                        await self._close_all_auto_launched("队列全部完成")
            self._publish_state()
