# -*- coding: utf-8 -*-
"""
Zero-PyQt6 Headless Colab H3 Scheduler for FlowCue v3.0 (Milestone 6).
Supports:
  - Manual Bridge URL + Token connection & live GPU/VRAM health probe
  - Deploy cell script generation (built-in & custom engine packs)
  - Browser-bound auto deploy (via `launch_profile_sync` or online Colab tab RPC)
  - Anti-billing node / all-node GPU shutdown (`POST /shutdown` + optional close browser & release lease)
  - Background task queue worker executing ComfyUI workflows via `ColabComfyClient`
"""
from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime
from pathlib import Path
import threading
import time
import uuid
from typing import Any

import requests

from backend.async_plugin_gateway import AsyncPluginGateway
from backend.browser_lease import BrowserProfileLeaseManager
from backend.event_bus import UIEventBus
from backend.headless_browser_ops import close_profile_os_sync, launch_profile_sync
from models.browser_manager_model import BrowserManagerModel
from models.colab_pool_model import ColabPoolModel
from services.colab_comfy_client import ColabComfyClient
from services.colab_deploy_scripts import generate_colab_deploy_cell
from services.colab_workflow_engine import compile_engine_pack_prompt


class HeadlessColabH3Scheduler:
    """Zero-PyQt6 Colab H3 Compute Pool Scheduler."""

    LEASE_OWNER = "colab_scheduler"

    def __init__(
        self,
        data_dir: Path,
        colab_model: ColabPoolModel,
        bm_model: BrowserManagerModel,
        gateway: AsyncPluginGateway,
        event_bus: UIEventBus,
        browser_leases: BrowserProfileLeaseManager | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.colab_model = colab_model
        self.bm_model = bm_model
        self.gateway = gateway
        self.event_bus = event_bus
        self.browser_leases = browser_leases

        self._lock = threading.RLock()
        self._tasks: list[dict[str, Any]] = []
        self._logs: deque[dict[str, str]] = deque(maxlen=200)
        self._running = False
        self._stop_event = threading.Event()
        self._worker_thread: threading.Thread | None = None

    def _log(self, text: str, level: str = "info") -> None:
        entry = {
            "ts": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "text": str(text),
        }
        with self._lock:
            self._logs.append(entry)
        self.event_bus.publish_threadsafe("colab_log", {"entry": entry})

    def _publish_state(self) -> None:
        self.event_bus.publish_threadsafe("colab_state", self.get_queue_snapshot())

    def get_queue_snapshot(self) -> dict[str, Any]:
        with self._lock:
            queued = sum(1 for t in self._tasks if t.get("status") == "queued")
            running = sum(1 for t in self._tasks if t.get("status") == "running")
            done = sum(1 for t in self._tasks if t.get("status") == "done")
            failed = sum(1 for t in self._tasks if t.get("status") == "failed")
            return {
                "running": self._running,
                "queued_count": queued,
                "running_count": running,
                "done_count": done,
                "failed_count": failed,
                "tasks": list(self._tasks)[-100:],
                "logs": list(self._logs)[-80:],
            }

    def build_deploy_script(
        self,
        profile_id_or_name: str,
        *,
        bridge_token: str = "",
        hf_token: str = "",
    ) -> tuple[str, str]:
        prof = str(profile_id_or_name or "h3_pika_hybrid_int8").strip()
        custom_pack = None
        if prof not in ("r2v_bf16", "r2v_fp8", "i2v_bf16", "i2v_fp8", "h3_pika_hybrid_int8"):
            custom_pack = self.colab_model.get_engine_pack(prof, include_workflow=True)
        eff_hf = hf_token or str((self.colab_model.get_settings() or {}).get("hf_token") or "")
        return generate_colab_deploy_cell(
            prof,
            bridge_token=bridge_token or None,
            hf_token=eff_hf,
            custom_pack=custom_pack,
        )

    def _make_client(self, url: str, token: str) -> ColabComfyClient:
        clean_url = str(url or "").strip().rstrip("/")
        if "bridge_token" in ColabComfyClient.__init__.__code__.co_varnames:
            return ColabComfyClient(clean_url, bridge_token=token)
        return ColabComfyClient(clean_url, token)

    def connect_manual_node(self, node_id: str, bridge_url: str, bridge_token: str = "") -> dict[str, Any]:
        node = self.colab_model.get_node(node_id)
        if not node:
            return {"ok": False, "error": f"未找到 Colab 节点: {node_id}"}
        url = str(bridge_url or "").strip().rstrip("/")
        tok = str(bridge_token or node.get("bridge_token") or "").strip()
        if not url:
            return {"ok": False, "error": "bridge_url 不能为空"}
        node_upd = dict(node)
        node_upd["bridge_url"] = url
        node_upd["bridge_token"] = tok
        self.colab_model.upsert_node(node_upd)

        try:
            client = self._make_client(url, tok)
            hc = client.health_check() if hasattr(client, "health_check") else {}
            ok = bool(hc.get("ok") or hc.get("online") or hc.get("status") == "ok") if isinstance(hc, dict) else bool(hc)
        except Exception as exc:
            ok = False
            hc = {"error": str(exc)}

        rt: dict[str, Any] = {
            "state": "ready" if ok else "offline",
            "last_error": "" if ok else str((hc or {}).get("error") or "健康检查失败"),
        }
        if ok and isinstance(hc, dict):
            for k in ("gpu_name", "vram_gb", "detected_pipeline"):
                if hc.get(k):
                    rt[k] = hc[k]
        self.colab_model.update_runtime(node_id, **rt)
        self._log(f"{'✅ 手动连接成功' if ok else '⚠️ 手动连接失败'} [{node.get('name') or node_id}]: {rt.get('gpu_name') or rt.get('last_error') or url}")
        self._publish_state()
        return {"ok": ok, "online": ok, "info": hc if isinstance(hc, dict) else {"message": str(hc)}}

    async def deploy_browser_node(self, node_id: str) -> dict[str, Any]:
        node = self.colab_model.get_node(node_id)
        if not node:
            return {"ok": False, "error": "未找到 Colab 节点"}
        prof_name = str(node.get("deploy_profile") or "h3_pika_hybrid_int8")
        cell_code, token = await asyncio.to_thread(
            self.build_deploy_script,
            prof_name,
            bridge_token=str(node.get("bridge_token") or ""),
        )
        node_upd = dict(node)
        node_upd["bridge_token"] = token
        self.colab_model.upsert_node(node_upd)
        self.colab_model.update_runtime(node_id, state="booting", last_error="")

        # Try sending deploy RPC to an online Colab tab first
        colab_clients = self.gateway.get_online_clients(platform="colab")
        rpc_sent = False
        if colab_clients:
            cid = str(colab_clients[0]["client_id"])
            rpc_sent = await self.gateway.send_rpc_action_async(
                cid,
                "colab_deploy",
                {"node_id": node_id, "cell_code": cell_code, "bridge_token": token},
            )

        # Otherwise launch bound browser profile if configured & unleased
        browser_launched = False
        bound_pid = str(node.get("profile_id") or "").strip()
        if not rpc_sent and bound_pid:
            prof_obj = next((p for p in (self.bm_model.profiles or []) if str(p.get("id") or "") == bound_pid), None)
            if prof_obj:
                if self.browser_leases and not self.browser_leases.acquire(bound_pid, self.LEASE_OWNER):
                    self._log(f"⚠️ 绑定分身 {bound_pid} 正被其他模块占用，已仅生成部署脚本", level="warn")
                else:
                    nb_url = str(node.get("colab_notebook_url") or "https://colab.research.google.com/#create=true")
                    browser_launched = await asyncio.to_thread(launch_profile_sync, prof_obj, nb_url)
                    if not browser_launched and self.browser_leases:
                        self.browser_leases.release(bound_pid, self.LEASE_OWNER)

        self._log(f"🚀 已发起自动部署 [{node.get('name') or node_id}] (rpc={rpc_sent}, browser={browser_launched})")
        self._publish_state()
        return {
            "ok": True,
            "node_id": node_id,
            "rpc_sent": rpc_sent,
            "browser_launched": browser_launched,
            "cell_code": cell_code,
            "bridge_token": token,
        }

    def _post_remote_shutdown(self, node: dict[str, Any]) -> bool:
        url = str(node.get("bridge_url") or "").strip().rstrip("/")
        tok = str(node.get("bridge_token") or "").strip()
        if not url:
            return False
        headers = {"X-Bridge-Token": tok} if tok else {}
        try:
            r = requests.post(f"{url}/shutdown", headers=headers, timeout=8)
            return r.status_code < 400
        except Exception:
            return False

    def shutdown_node(self, node_id: str, *, close_browser: bool = True) -> dict[str, Any]:
        node = self.colab_model.get_node(node_id)
        if not node:
            return {"ok": False, "error": "未找到 Colab 节点"}
        remote_ok = self._post_remote_shutdown(node)
        bound_pid = str(node.get("profile_id") or "").strip()
        closed_browser = False
        if close_browser and bound_pid:
            prof_obj = next((p for p in (self.bm_model.profiles or []) if str(p.get("id") or "") == bound_pid), None)
            if prof_obj:
                try:
                    closed_browser, _ = close_profile_os_sync(prof_obj)
                except Exception:
                    pass
            if self.browser_leases:
                self.browser_leases.release(bound_pid, self.LEASE_OWNER)
        self.colab_model.update_runtime(node_id, state="offline", last_error="")
        self._log(f"🛑 已停机防扣费 [{node.get('name') or node_id}] (remote={remote_ok}, browser_closed={closed_browser})")
        self._publish_state()
        return {"ok": True, "node_id": node_id, "remote_shutdown": remote_ok, "closed_browser": closed_browser}

    def shutdown_all_nodes(self, *, close_browser: bool = True) -> dict[str, Any]:
        results = []
        for n in self.colab_model.list_nodes():
            nid = str(n.get("node_id") or "")
            if nid:
                results.append(self.shutdown_node(nid, close_browser=close_browser))
        if self.browser_leases:
            self.browser_leases.release_all(self.LEASE_OWNER)
        return {"ok": True, "count": len(results), "results": results}

    def enqueue_tasks(self, tasks: list[dict[str, Any]]) -> dict[str, Any]:
        added = 0
        with self._lock:
            for raw in tasks or []:
                tid = str(raw.get("task_id") or f"colab_{uuid.uuid4().hex[:8]}")
                item = dict(raw)
                item["task_id"] = tid
                item["status"] = "queued"
                item["error"] = ""
                item["output_path"] = ""
                item["created_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                self._tasks.append(item)
                added += 1
            if added > 0 and not self._running:
                self._running = True
                self._stop_event.clear()
                self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True, name="ColabH3Worker")
                self._worker_thread.start()
        self._log(f"📥 已入队 {added} 个 Colab 渲染任务")
        self._publish_state()
        return {"ok": True, "added": added, "snapshot": self.get_queue_snapshot()}

    def cancel_all_tasks(self) -> dict[str, Any]:
        self._stop_event.set()
        cancelled = 0
        with self._lock:
            for t in self._tasks:
                if t.get("status") in ("queued", "running"):
                    t["status"] = "cancelled"
                    cancelled += 1
            self._running = False
        self._log(f"⏹ 已取消 {cancelled} 个 Colab 队列任务")
        self._publish_state()
        return {"ok": True, "cancelled": cancelled}

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            next_task = None
            with self._lock:
                for t in self._tasks:
                    if t.get("status") == "queued":
                        next_task = t
                        t["status"] = "running"
                        break
            if next_task is None:
                with self._lock:
                    self._running = False
                self._publish_state()
                break

            ready_nodes = [n for n in self.colab_model.list_nodes() if n.get("enabled", True) and str(n.get("state") or "") == "ready" and str(n.get("bridge_url") or "").strip()]
            if not ready_nodes:
                next_task["status"] = "failed"
                next_task["error"] = "当前没有在线就绪 (ready) 的 Colab 节点"
                self._log(f"⚠️ 任务 {next_task.get('task_id')} 失败：无可用 ready 节点", level="warn")
                self._publish_state()
                continue

            node = ready_nodes[0]
            nid = str(node["node_id"])
            try:
                client = self._make_client(str(node["bridge_url"]), str(node.get("bridge_token") or ""))
                pack = self.colab_model.get_engine_pack(str(next_task.get("engine_pack") or node.get("deploy_profile") or ""), include_workflow=True)
                wf_prompt = compile_engine_pack_prompt(pack, next_task) if (pack and isinstance(next_task.get("prompt"), str)) else next_task.get("workflow_prompt")
                if wf_prompt and hasattr(client, "queue_prompt"):
                    res = client.queue_prompt(wf_prompt)
                    next_task["output_path"] = str((res or {}).get("output_path") or "") if isinstance(res, dict) else ""
                next_task["status"] = "done"
                self.colab_model.update_runtime(nid, tasks_completed=int(node.get("tasks_completed") or 0) + 1)
                self._log(f"✅ 任务 {next_task.get('task_id')} 完成（节点 {node.get('name') or nid}）")
            except Exception as exc:
                next_task["status"] = "failed"
                next_task["error"] = str(exc)[:260]
                self._log(f"❌ 任务 {next_task.get('task_id')} 失败: {exc}", level="error")
            self._publish_state()

    def shutdown(self) -> None:
        self._stop_event.set()
        with self._lock:
            self._running = False
        if self.browser_leases:
            self.browser_leases.release_all(self.LEASE_OWNER)
