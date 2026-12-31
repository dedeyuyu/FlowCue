# -*- coding: utf-8 -*-
"""
Google Colab 多节点算力调度器 (ColabH3Scheduler)。

核心职责：
1. 协调 ColabPoolModel + PluginServer (WebSocket / RPC) + BrowserProfileLeaseManager + ColabComfyClient。
2. 支持「手动隧道即连」与「浏览器分身一键拉起 -> 自动选 GPU -> 注入部署脚本 -> 捕获 trycloudflare 凭据」。
3. 多节点并行派单：自动分发 R2VA_MULTI_REF (1~9参考图) 与 FL2VA_FRAMES (1~2帧) 任务，带掉线重试与保活心跳。
4. 防扣费自动停机护栏：全部任务完成或空闲超阈值后，自动 POST /__stop + RPC `colab_disconnect_runtime` + 释放分身租约并关窗。
"""

from __future__ import annotations

import copy
import re
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from models.colab_pool_model import ColabPoolModel, redact_bridge_token
from services.browser_launcher import (
    close_browser_profile,
    get_browser_lease_manager,
    launch_browser_profile,
)
from services.colab_comfy_client import ColabComfyClient
from services.colab_deploy_scripts import generate_colab_deploy_cell
from services.colab_h3_formatter import format_h3_fl2va_prompt, format_h3_r2v_prompt
from services.colab_task_packager import is_colab_task_completed_on_disk, normalize_colab_task

COLAB_NEW_NOTEBOOK_URL = "https://colab.research.google.com/#create=true"
_READY_MARKER_RE = re.compile(
    r"FLOWCUE_COLAB_READY\|BRIDGE_URL=(https?://[^|\s]+)\|BRIDGE_TOKEN=([^|\s]+)",
    re.IGNORECASE,
)


def parse_ready_marker(output_text: str) -> tuple[str, str]:
    txt = str(output_text or "")
    m = _READY_MARKER_RE.search(txt)
    if m:
        return m.group(1).strip().rstrip("/"), m.group(2).strip()
    m_url = re.search(r"BRIDGE_URL\s*=\s*(https?://[^\s]+)", txt)
    m_tok = re.search(r"BRIDGE_TOKEN\s*=\s*([A-Za-z0-9_-]{8,})", txt)
    return (
        m_url.group(1).strip().rstrip("/") if m_url else "",
        m_tok.group(1).strip() if m_tok else "",
    )


class ColabH3Scheduler(QObject):
    node_updated = pyqtSignal(dict)
    task_updated = pyqtSignal(dict)
    log_signal = pyqtSignal(str)
    batch_finished = pyqtSignal(dict)

    def __init__(
        self,
        pool_model: ColabPoolModel,
        plugin_server=None,
        browser_manager_model=None,
        *,
        client_factory: Optional[Callable[[str, str], ColabComfyClient]] = None,
        launcher_fn: Optional[Callable[[dict, str], tuple[bool, str]]] = None,
        closer_fn: Optional[Callable[[dict, Any, str], tuple[bool, str]]] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.pool = pool_model
        self.plugin_server = plugin_server
        self.browser_manager_model = browser_manager_model
        self._client_factory = client_factory or (lambda url, tok: ColabComfyClient(url, tok))
        self._launcher_fn = launcher_fn or launch_browser_profile
        self._closer_fn = closer_fn or close_browser_profile
        self._lease_mgr = get_browser_lease_manager()

        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(max_workers=6, thread_name_prefix="ColabH3")
        self._pending_tasks: list[dict[str, Any]] = []
        self._active_tasks: dict[str, dict[str, Any]] = {}
        self._completed_tasks: list[dict[str, Any]] = []
        self._failed_tasks: list[dict[str, Any]] = []
        self._task_futures: dict[str, Future] = {}
        self._node_last_busy_at: dict[str, float] = {}
        self._pending_rpcs: dict[str, dict[str, Any]] = {}
        self._rpc_events: dict[str, threading.Event] = {}
        self._cancel_requested = False
        self._queue_paused = False
        self._last_mismatch_log_key: str = ""
        self._stopping = False

        self._restore_persisted_queue()

        if self.plugin_server is not None and hasattr(self.plugin_server, "rpc_response_signal"):
            try:
                self.plugin_server.rpc_response_signal.connect(self._on_rpc_response)
            except Exception:
                pass

        # Idle anti-billing watchdog + keepalive ticker
        self._watchdog_timer = QTimer(self)
        self._watchdog_timer.setInterval(30_000)
        self._watchdog_timer.timeout.connect(self._on_watchdog_tick)
        self._watchdog_timer.start()

    def _log(self, msg: str) -> None:
        try:
            self.log_signal.emit(str(msg))
        except Exception:
            pass

    def _emit_node(self, node_id: str) -> None:
        node = self.pool.get_node(node_id)
        if node:
            self.node_updated.emit(node)

    # ── 手动隧道瞬连 ──────────────────────────────────────────────────────
    def connect_manual_node(
        self,
        node_id: str,
        bridge_url: str,
        bridge_token: str,
        *,
        sync: bool = False,
    ) -> Optional[dict[str, Any]]:
        url_clean = str(bridge_url or "").strip().rstrip("/")
        tok_clean = str(bridge_token or "").strip()
        self.pool.upsert_node({"node_id": node_id, "bridge_url": url_clean, "bridge_token": tok_clean})
        self.pool.update_runtime(node_id, state="booting", bridge_url=url_clean, bridge_token=tok_clean, last_error="")
        self._emit_node(node_id)

        def _probe():
            try:
                client = self._client_factory(url_clean, tok_clean)
                hc = client.health_check(timeout=18.0)
                if not hc.get("ok"):
                    raise RuntimeError(hc.get("error") or "health_check 失败")
                self.pool.update_runtime(
                    node_id,
                    state="ready",
                    gpu_name=hc.get("gpu") or "",
                    vram_gb=float(hc.get("vram_gb") or 0.0),
                    has_r2v_bf16=bool(hc.get("has_r2v_bf16")),
                    has_hyperflow=bool(hc.get("has_hyperflow")),
                    has_fl2va=bool(hc.get("has_fl2va")),
                    has_pika_hybrid=bool(hc.get("has_pika_hybrid")),
                    detected_pipeline=str(hc.get("pipeline") or ""),
                    last_heartbeat=time.time(),
                    last_error="",
                )
                self._node_last_busy_at[node_id] = time.time()
                self._emit_node(node_id)
                self._log(
                    f"✅ Colab 节点「{node_id}」隧道已连通 | GPU={hc.get('gpu') or '?'} | Token={redact_bridge_token(tok_clean)}"
                )
                self._try_dispatch_locked()
                return self.pool.get_node(node_id)
            except Exception as exc:
                self.pool.update_runtime(node_id, state="error", last_error=str(exc))
                self._emit_node(node_id)
                self._log(f"❌ Colab 节点「{node_id}」探测失败: {exc}")
                return self.pool.get_node(node_id)

        if sync:
            return _probe()
        self._executor.submit(_probe)
        return None

    def probe_node_health(self, node_id: str, *, sync: bool = False) -> Optional[dict[str, Any]]:
        """对已有节点重新执行健康体检，刷新 GPU/显存/模型能力标记并在就绪时尝试派单。"""
        node = self.pool.get_node(node_id)
        if not node:
            return None
        url_clean = str(node.get("bridge_url") or "").strip().rstrip("/")
        tok_clean = str(node.get("bridge_token") or "").strip()
        if not url_clean:
            self.pool.update_runtime(node_id, state="error", last_error="缺少 Bridge URL，请先启动部署或手动连接")
            self._emit_node(node_id)
            return self.pool.get_node(node_id)

        def _do_probe():
            try:
                client = self._client_factory(url_clean, tok_clean)
                hc = client.health_check(timeout=18.0)
                if not hc.get("ok"):
                    raise RuntimeError(hc.get("error") or "health_check 失败")
                cur = self.pool.get_node(node_id)
                next_state = "busy" if (cur and cur.get("state") == "busy") else "ready"
                self.pool.update_runtime(
                    node_id,
                    state=next_state,
                    gpu_name=hc.get("gpu") or "",
                    vram_gb=float(hc.get("vram_gb") or 0.0),
                    has_r2v_bf16=bool(hc.get("has_r2v_bf16")),
                    has_hyperflow=bool(hc.get("has_hyperflow")),
                    has_fl2va=bool(hc.get("has_fl2va")),
                    has_pika_hybrid=bool(hc.get("has_pika_hybrid")),
                    detected_pipeline=str(hc.get("pipeline") or ""),
                    last_heartbeat=time.time(),
                    last_error="",
                )
                self._node_last_busy_at[node_id] = time.time()
                self._emit_node(node_id)
                self._log(
                    f"🩺 体检通过「{node.get('name', node_id)}」| GPU={hc.get('gpu') or '?'} | "
                    f"VRAM={hc.get('vram_gb') or '?'}GB | pipeline={hc.get('pipeline') or '-'} | "
                    f"R2V={bool(hc.get('has_r2v_bf16') or hc.get('has_hyperflow'))} FL2VA={bool(hc.get('has_fl2va'))}"
                )
                self._try_dispatch_locked()
                return self.pool.get_node(node_id)
            except Exception as exc:
                self.pool.update_runtime(node_id, state="error", last_error=str(exc))
                self._emit_node(node_id)
                self._log(f"❌ 节点体检失败「{node.get('name', node_id)}」: {exc}")
                return self.pool.get_node(node_id)

        if sync:
            return _do_probe()
        self._executor.submit(_do_probe)
        return None

    # ── 浏览器自动化起机与部署 ────────────────────────────────────────────
    def _send_rpc_wait(self, client_id: str, action: str, params: dict, timeout_sec: float = 60.0) -> dict[str, Any]:
        if self.plugin_server is None or not client_id:
            raise RuntimeError("PluginServer 或 client_id 不可用")
        ev = threading.Event()
        pre_req_id = f"cb_rpc_{uuid.uuid4().hex[:10]}"
        with self._lock:
            self._rpc_events[pre_req_id] = ev
            self._pending_rpcs[pre_req_id] = {"action": action, "client_id": client_id}
        try:
            try:
                sent_req_id = self.plugin_server.send_rpc_action(client_id, action, params, request_id=pre_req_id)
            except TypeError:
                sent_req_id = self.plugin_server.send_rpc_action(client_id, action, params)
        except Exception:
            with self._lock:
                self._rpc_events.pop(pre_req_id, None)
                self._pending_rpcs.pop(pre_req_id, None)
            raise
        if not sent_req_id:
            with self._lock:
                self._rpc_events.pop(pre_req_id, None)
                self._pending_rpcs.pop(pre_req_id, None)
            raise RuntimeError(f"无法向 Colab 浏览器 {client_id} 发送 RPC ({action})：连接可能已断开")
        req_id = str(sent_req_id)
        if req_id != pre_req_id:
            with self._lock:
                self._rpc_events.pop(pre_req_id, None)
                self._pending_rpcs.pop(pre_req_id, None)
                self._rpc_events[req_id] = ev
                self._pending_rpcs[req_id] = {"action": action, "client_id": client_id}
        if not ev.wait(timeout=timeout_sec):
            with self._lock:
                self._rpc_events.pop(req_id, None)
                self._pending_rpcs.pop(req_id, None)
            raise TimeoutError(f"Colab 浏览器 RPC 超时: {action}")
        with self._lock:
            self._rpc_events.pop(req_id, None)
            result = self._pending_rpcs.pop(req_id, {})
        return result

    def _on_rpc_response(self, payload: dict) -> None:
        if not isinstance(payload, dict):
            return
        msg = payload.get("message") if isinstance(payload.get("message"), dict) else payload
        req_id = str(msg.get("request_id") or payload.get("request_id") or "").strip()
        if not req_id:
            return
        with self._lock:
            if req_id in self._rpc_events:
                self._pending_rpcs[req_id] = msg
                self._rpc_events[req_id].set()

    def start_browser_node(self, node_id: str) -> None:
        node = self.pool.get_node(node_id)
        if not node or node.get("source_type") != "browser_profile":
            return
        if node.get("state") in ("booting", "deploying"):
            self._log(f"ℹ️ Colab 节点「{node.get('name', node_id)}」正在启动部署中，请勿重复点击（如需重来请先点「⏹️ 停机」）")
            return
        pid = str(node.get("profile_id") or "").strip()
        if not pid:
            self.pool.update_runtime(node_id, state="error", last_error="未绑定浏览器分身")
            self._emit_node(node_id)
            return

        if self._lease_mgr.is_leased_by_other(pid, owner_id=f"colab_node:{node_id}"):
            self.pool.update_runtime(node_id, state="error", last_error=f"分身 {pid} 已被其他任务占用")
            self._emit_node(node_id)
            return

        # 自动拉起 PluginServer，防止用户直接进入「Colab 算力」未点「识别」导致插件连不上桌面端
        if self.plugin_server is not None and callable(getattr(self.plugin_server, "is_running", None)):
            try:
                if not self.plugin_server.is_running() and callable(getattr(self.plugin_server, "start", None)):
                    if self.plugin_server.start():
                        self._log("🔌 已自动启动插件桥接服务，等待 Colab 浏览器插件连接...")
            except Exception as exc:
                self._log(f"⚠️ 自动启动插件桥接服务提示: {exc}")

        self._lease_mgr.acquire_profiles([pid], owner_id=f"colab_node:{node_id}", owner_label=f"☁️ Colab({node.get('name')})", platform="colab")
        self.pool.update_runtime(node_id, state="booting", last_error="")
        self._emit_node(node_id)
        self._executor.submit(self._boot_and_deploy_browser_node, node_id)

    def _find_profile_dict(self, profile_id: str) -> Optional[dict]:
        if self.browser_manager_model is None:
            return None
        for p in (getattr(self.browser_manager_model, "profiles", None) or []):
            if str(p.get("id") or "") == profile_id or str(p.get("profile_dir") or "") == profile_id:
                return dict(p)
        return None

    def _wait_colab_client_online(
        self,
        profile: dict,
        timeout_sec: float = 90.0,
        *,
        pre_existing_cids: set[str] | None = None,
    ) -> Optional[dict]:
        t0 = time.time()
        pid = str(profile.get("id") or "").strip()
        iid = str(profile.get("instance_id") or "").strip()
        pdir = str(profile.get("profile_dir") or "").strip()
        email = str(profile.get("email") or "").strip().lower()
        name_aliases = {
            x for x in (
                pdir,
                str(profile.get("remark") or "").strip(),
                str(profile.get("display_name") or "").strip(),
                str(profile.get("name") or "").strip(),
            ) if x
        }
        pre_cids = set(pre_existing_cids or set())
        claimed_cids = {
            str(n.get("client_id") or "")
            for n in self.pool.list_nodes()
            if n.get("client_id") and n.get("state") in ("booting", "deploying", "ready", "busy")
        }

        while (time.time() - t0) < timeout_sec and not self._stopping:
            if self.plugin_server is not None:
                clients = self.plugin_server.get_online_clients(platform="colab") or []
                # 1) 确定性优先匹配：#fc_pid 启动标记 > instance_id > 邮箱 > 名称别名
                for c in clients:
                    if not c.get("page_ready", True):
                        continue
                    c_lpid = str(c.get("launch_profile_id") or "").strip()
                    c_iid = str(c.get("instance_id") or "").strip()
                    c_email = str(c.get("email") or "").strip().lower()
                    c_iname = str(c.get("instance_name") or "").strip()
                    if (
                        (pid and c_lpid and c_lpid == pid)
                        or (iid and c_iid and c_iid == iid)
                        or (email and c_email and c_email == email)
                        or (c_iname and c_iname in name_aliases)
                    ):
                        return dict(c)
                # 2) 首次未绑定分身兜底：若启动后新上线了唯一的未认领 Colab 客户端，直接认领
                fresh_unclaimed = [
                    c for c in clients
                    if c.get("page_ready", True)
                    and str(c.get("client_id") or "") not in pre_cids
                    and str(c.get("client_id") or "") not in claimed_cids
                ]
                if len(fresh_unclaimed) == 1:
                    return dict(fresh_unclaimed[0])
            time.sleep(1.0)
        return None

    def _boot_and_deploy_browser_node(self, node_id: str) -> None:
        node = self.pool.get_node(node_id)
        if not node:
            return
        pid = node["profile_id"]
        profile = self._find_profile_dict(pid) or {"id": pid, "profile_dir": pid, "name": node.get("name", pid)}
        nb_url = str(node.get("colab_notebook_url") or COLAB_NEW_NOTEBOOK_URL).strip() or COLAB_NEW_NOTEBOOK_URL

        try:
            pre_cids: set[str] = set()
            if self.plugin_server is not None:
                try:
                    pre_cids = {
                        str(c.get("client_id") or "")
                        for c in (self.plugin_server.get_online_clients(platform="colab") or [])
                        if c.get("client_id")
                    }
                except Exception:
                    pass
            ok, msg = self._launcher_fn(profile, nb_url)
            if not ok:
                raise RuntimeError(f"拉起浏览器分身失败: {msg}")
            self._log(f"🚀 Colab 节点「{node['name']}」浏览器已启动，等待插件上线...")
            client = self._wait_colab_client_online(profile, timeout_sec=90.0, pre_existing_cids=pre_cids)
            if not client:
                raise RuntimeError("等待 Colab 插件上线超时（请确认分身已打开 Colab 并安装了最新版扩展）")

            cid = str(client["client_id"])
            self._log(f"🔗 Colab 节点「{node['name']}」插件已连线 ({cid} · {client.get('email') or '未读到邮箱'})")
            self.pool.update_runtime(node_id, state="deploying", client_id=cid, last_heartbeat=time.time())
            self._emit_node(node_id)

            # 1) Select GPU
            gpu = node.get("preferred_gpu", "A100")
            try:
                gpu_resp = self._send_rpc_wait(cid, "colab_select_gpu", {"gpu": gpu}, timeout_sec=45.0)
                g_data = gpu_resp.get("data") if isinstance(gpu_resp.get("data"), dict) else {}
                if g_data.get("warning"):
                    self._log(f"⚠️ 自动切换 GPU ({gpu}) 提示: {g_data['warning']}")
                elif g_data.get("note"):
                    self._log(f"🎛️ GPU 检测结果: {g_data['note']}")
                elif not gpu_resp.get("success", True):
                    self._log(f"⚠️ 自动切换 GPU ({gpu}) 跳过: {gpu_resp.get('error') or '未返回详情'}")
            except Exception as gpu_err:
                self._log(f"⚠️ 自动切换 GPU ({gpu}) 跳过/警告: {gpu_err}")

            # 若切 GPU 期间 Colab 发生了重载/重连，自动重新解析当前存活的 Colab client_id
            if self.plugin_server is not None and not self.plugin_server.get_client(cid):
                re_client = self._wait_colab_client_online(profile, timeout_sec=30.0)
                if re_client and re_client.get("client_id"):
                    cid = str(re_client["client_id"])
                    self.pool.update_runtime(node_id, client_id=cid, last_heartbeat=time.time())

            # 2) Deploy ComfyUI + Bridge + Cloudflared
            settings = self.pool.get_settings()
            pack_id = str(node.get("deploy_profile") or "r2v_bf16").strip()
            custom_pack = (
                self.pool.get_engine_pack(pack_id, include_workflow=False)
                if (pack_id == "h3_pika_hybrid_int8" or pack_id.startswith("custom_"))
                else None
            )
            cell_code, token = generate_colab_deploy_cell(
                profile=pack_id,
                install_te_speed=bool(settings.get("enable_te_speed", False)),
                install_sage_attention=bool(settings.get("enable_sage_attention", False)),
                hf_token=str(settings.get("hf_token") or ""),
                custom_pack=custom_pack,
            )
            self._log(f"📦 向「{node['name']}」注入部署脚本 ({self.pool.get_profile_label(pack_id)}) 并执行，等待隧道就绪...")
            deploy_resp = self._send_rpc_wait(
                cid,
                "colab_deploy_and_run",
                {"code": cell_code, "timeout_sec": 1200, "expected_token": token},
                timeout_sec=1260.0,
            )
            data = deploy_resp.get("data") if isinstance(deploy_resp.get("data"), dict) else deploy_resp
            if not deploy_resp.get("success", True) and not data.get("bridge_url"):
                raise RuntimeError(deploy_resp.get("error") or data.get("error") or "Colab 部署执行失败")

            b_url = str(data.get("bridge_url") or "").strip().rstrip("/")
            b_tok = str(data.get("bridge_token") or token).strip()
            if not b_url:
                b_url, parsed_tok = parse_ready_marker(str(data.get("output_text") or ""))
                if parsed_tok:
                    b_tok = parsed_tok
            if not b_url:
                raise RuntimeError("未从 Colab 单元输出中捕获到 trycloudflare 隧道地址")

            self.connect_manual_node(node_id, b_url, b_tok, sync=True)
        except Exception as exc:
            try:
                self._lease_mgr.release_profiles([pid], owner_id=f"colab_node:{node_id}")
            except Exception:
                pass
            self.pool.update_runtime(node_id, state="error", last_error=str(exc))
            self._emit_node(node_id)
            self._log(f"❌ Colab 节点「{node.get('name', node_id)}」启动失败: {exc}")

    # ── 防扣费安全停机与运行时销毁 ────────────────────────────────────────
    def shutdown_node(self, node_id: str, *, close_browser: bool = True, wait: bool = False) -> None:
        def _do_stop():
            node = self.pool.get_node(node_id)
            if not node:
                return
            b_url = str(node.get("bridge_url") or "").strip()
            b_tok = str(node.get("bridge_token") or "").strip()
            if b_url:
                try:
                    self._client_factory(b_url, b_tok).stop_bridge()
                    self._log(f"⏹️ 已通知 Colab 节点「{node['name']}」停止远程 Bridge")
                except Exception:
                    pass

            cid = str(node.get("client_id") or "").strip()
            if cid and self.plugin_server is not None:
                try:
                    self._send_rpc_wait(cid, "colab_disconnect_runtime", {}, timeout_sec=20.0)
                    self._log(f"🔌 已发送「断开并删除运行时」指令给 {node['name']}（防止继续扣除算力单元）")
                except Exception as exc:
                    self._log(f"⚠️ 远程断开运行时指令反馈异常（请人工二次确认 Colab 标签页）: {exc}")

            pid = str(node.get("profile_id") or "").strip()
            if close_browser and pid and node.get("source_type") == "browser_profile":
                try:
                    profile = self._find_profile_dict(pid) or {"id": pid, "profile_dir": pid}
                    self._closer_fn(profile, self.plugin_server, cid)
                except Exception:
                    pass
            if pid:
                try:
                    self._lease_mgr.release_profiles([pid], owner_id=f"colab_node:{node_id}")
                except Exception:
                    pass

            self.pool.update_runtime(node_id, state="offline", client_id="", bridge_token="", last_error="")
            self._emit_node(node_id)

        if wait:
            _do_stop()
        else:
            self._executor.submit(_do_stop)

    def shutdown_all_nodes(self, *, wait: bool = False) -> None:
        for n in self.pool.list_nodes():
            if n.get("state") != "offline" or n.get("client_id"):
                self.shutdown_node(n["node_id"], close_browser=True, wait=wait)

    # ── 持久化任务队列与断点续跑 ──────────────────────────────────────────
    def _restore_persisted_queue(self) -> None:
        loader = getattr(self.pool, "load_task_queue", None)
        if not callable(loader):
            return
        try:
            saved = loader() or []
        except Exception:
            return
        if not saved:
            return
        restored_pending = 0
        with self._lock:
            for raw in saved:
                if not isinstance(raw, dict):
                    continue
                t = normalize_colab_task(raw)
                st = str(t.get("status") or "待执行").strip()
                if st in ("完成", "已完成(已存在)"):
                    self._completed_tasks.append(t)
                elif st == "失败":
                    self._failed_tasks.append(t)
                elif st == "已取消":
                    continue
                else:
                    if is_colab_task_completed_on_disk(t):
                        t["status"] = "已完成(已存在)"
                        t["progress_msg"] = "磁盘已存在有效视频，自动跳过"
                        self._completed_tasks.append(t)
                    else:
                        t["status"] = "待执行"
                        t["progress_msg"] = "已从上次队列恢复，点击「开始挂机执行」续跑"
                        self._pending_tasks.append(t)
                        restored_pending += 1
            if restored_pending > 0:
                self._queue_paused = True
        if restored_pending > 0:
            self._log(f"♻️ 已恢复上次未完成的 Colab 任务 {restored_pending} 条（已暂停，等待节点就绪后点击「开始挂机执行」断点续跑）")

    def _persist_queue_locked(self) -> None:
        saver = getattr(self.pool, "save_task_queue", None)
        if not callable(saver):
            return
        try:
            all_items = (
                list(self._active_tasks.values())
                + list(self._pending_tasks)
                + list(self._completed_tasks[-200:])
                + list(self._failed_tasks[-200:])
            )
            saver(all_items)
        except Exception:
            pass

    @staticmethod
    def _norm_target_key(task: dict[str, Any]) -> str:
        raw = str(task.get("target_video_path") or task.get("download_path") or "").strip()
        return raw.replace("\\", "/").lower()

    def is_queue_paused(self) -> bool:
        with self._lock:
            return bool(self._queue_paused)

    def is_queue_running(self) -> bool:
        with self._lock:
            return bool(not self._queue_paused and not self._cancel_requested and (self._active_tasks or self._pending_tasks))

    # ── 任务队列与并行调度 ────────────────────────────────────────────────
    def get_queue_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "pending": [copy.deepcopy(t) for t in self._pending_tasks],
                "active": [copy.deepcopy(t) for t in self._active_tasks.values()],
                "completed": [copy.deepcopy(t) for t in self._completed_tasks],
                "failed": [copy.deepcopy(t) for t in self._failed_tasks],
                "paused": bool(self._queue_paused),
                "running": bool(not self._queue_paused and not self._cancel_requested and (self._active_tasks or self._pending_tasks)),
            }

    def enqueue_tasks(self, tasks: list[dict[str, Any]], *, auto_start: bool = True) -> int:
        if not tasks:
            return 0
        added = 0
        dup_skipped = 0
        with self._lock:
            if auto_start:
                self._cancel_requested = False
                self._queue_paused = False
            existing_targets = {
                self._norm_target_key(t)
                for t in (list(self._pending_tasks) + list(self._active_tasks.values()))
                if self._norm_target_key(t)
            }
            for raw in tasks:
                t = copy.deepcopy(raw)
                t.setdefault("task_id", f"colab_t_{uuid.uuid4().hex[:8]}")
                t.setdefault("colab_mode", "AUTO")
                t.setdefault("duration", 10)
                t.setdefault("ratio", "9:16")
                t.setdefault("attempts", 0)
                t_key = self._norm_target_key(t)
                if t_key and t_key in existing_targets:
                    dup_skipped += 1
                    continue
                if t_key:
                    existing_targets.add(t_key)
                t["status"] = "排队中" if auto_start else "待执行"
                t.setdefault("progress_msg", "" if auto_start else "已打包入队，等待开始")
                self._pending_tasks.append(t)
                added += 1
                self.task_updated.emit(copy.deepcopy(t))
            self._last_mismatch_log_key = ""
            self._persist_queue_locked()
            if auto_start:
                self._try_dispatch_locked()
        if dup_skipped > 0:
            self._log(f"ℹ️ 入队去重：已跳过 {dup_skipped} 条已在队列中的重复分镜")
        return added

    def start_queue(self) -> dict[str, int]:
        skipped_existing = 0
        with self._lock:
            self._cancel_requested = False
            self._queue_paused = False
            self._last_mismatch_log_key = ""
            kept: list[dict[str, Any]] = []
            for t in self._pending_tasks:
                if is_colab_task_completed_on_disk(t):
                    t["status"] = "已完成(已存在)"
                    t["progress_msg"] = "磁盘已存在有效视频，自动跳过"
                    self._completed_tasks.append(copy.deepcopy(t))
                    self.task_updated.emit(copy.deepcopy(t))
                    skipped_existing += 1
                    continue
                t["status"] = "排队中"
                if "暂停" in str(t.get("progress_msg") or "") or "恢复" in str(t.get("progress_msg") or "") or "等待开始" in str(t.get("progress_msg") or ""):
                    t["progress_msg"] = "等待可用 Colab 节点..."
                self.task_updated.emit(copy.deepcopy(t))
                kept.append(t)
            self._pending_tasks = kept
            started_cnt = len(self._pending_tasks) + len(self._active_tasks)
            self._persist_queue_locked()
            ready_nodes = sum(1 for n in self.pool.list_nodes() if n.get("enabled") and n.get("state") == "ready" and n.get("bridge_url"))
            self._try_dispatch_locked()
        if skipped_existing > 0:
            self._log(f"⏭️ 启动前自动校验：跳过 {skipped_existing} 条磁盘已完成的分镜视频")
        if ready_nodes == 0 and started_cnt > 0:
            self._log("⏳ 队列已就绪（当前无在线 Colab 节点），一旦连接算力节点将自动开始挂机执行！")
        return {"started": started_cnt, "skipped_existing": skipped_existing, "ready_nodes": ready_nodes}

    def pause_queue(self) -> None:
        with self._lock:
            self._queue_paused = True
            for t in self._pending_tasks:
                if t.get("status") == "排队中":
                    t["status"] = "已暂停"
                    self.task_updated.emit(copy.deepcopy(t))
            self._persist_queue_locked()
        self._log("⏸️ 已暂停派发新任务（当前正在推理的任务会继续完成并归位）")

    def retry_failed_tasks(self, task_ids: Optional[list[str]] = None, *, auto_start: bool = False) -> int:
        id_set = set(task_ids) if task_ids else None
        retried = 0
        with self._lock:
            remain_failed: list[dict[str, Any]] = []
            for t in self._failed_tasks:
                if id_set is None or t.get("task_id") in id_set:
                    t["attempts"] = 0
                    t["last_error"] = ""
                    t["progress_msg"] = "等待重试..." if auto_start else "已放回队列，等待开始"
                    t["status"] = "排队中" if auto_start else "待执行"
                    self._pending_tasks.append(t)
                    self.task_updated.emit(copy.deepcopy(t))
                    retried += 1
                else:
                    remain_failed.append(t)
            self._failed_tasks = remain_failed
            self._last_mismatch_log_key = ""
            if auto_start:
                self._cancel_requested = False
                self._queue_paused = False
            self._persist_queue_locked()
            if retried > 0 and not self._queue_paused and not self._cancel_requested:
                self._try_dispatch_locked()
        if retried > 0:
            self._log(f"🔁 已将 {retried} 条失败任务重新加入队列")
        return retried

    def remove_tasks(self, task_ids: list[str]) -> int:
        id_set = {str(x) for x in (task_ids or []) if x}
        if not id_set:
            return 0
        removed = 0
        with self._lock:
            for attr in ("_pending_tasks", "_completed_tasks", "_failed_tasks"):
                lst = getattr(self, attr)
                new_lst = [t for t in lst if str(t.get("task_id")) not in id_set]
                removed += len(lst) - len(new_lst)
                setattr(self, attr, new_lst)
            self._persist_queue_locked()
        return removed

    def clear_finished_tasks(self) -> int:
        with self._lock:
            cnt = len(self._completed_tasks) + len(self._failed_tasks)
            self._completed_tasks.clear()
            self._failed_tasks.clear()
            self._persist_queue_locked()
        return cnt

    def clear_all_tasks(self) -> int:
        with self._lock:
            cnt = len(self._pending_tasks) + len(self._completed_tasks) + len(self._failed_tasks)
            self._cancel_requested = True
            self._queue_paused = True
            self._pending_tasks.clear()
            self._completed_tasks.clear()
            self._failed_tasks.clear()
            self._last_mismatch_log_key = ""
            self._persist_queue_locked()
        return cnt

    def cancel_all_tasks(self) -> None:
        with self._lock:
            self._cancel_requested = True
            self._queue_paused = True
            for t in self._pending_tasks:
                t["status"] = "已取消"
                self.task_updated.emit(copy.deepcopy(t))
            self._pending_tasks.clear()
            self._persist_queue_locked()

    def _node_capabilities(self, node: dict[str, Any]) -> dict[str, Any]:
        dp = str(node.get("deploy_profile") or "").strip()
        det = str(node.get("detected_pipeline") or "").strip()
        has_r2v_flag = bool(node.get("has_r2v_bf16"))
        has_hf_flag = bool(node.get("has_hyperflow"))
        has_fl_flag = bool(node.get("has_fl2va"))
        has_pika_flag = bool(node.get("has_pika_hybrid")) or dp == "h3_pika_hybrid_int8" or det == "h3_pika_hybrid_int8"

        supports_pack = False
        pack_modes: set[str] = set()
        if has_pika_flag:
            supports_pack = True
            pack_modes.update(("R2VA_MULTI_REF", "FL2VA_FRAMES"))
        elif dp.startswith("custom_"):
            supports_pack = True
            pack = self.pool.get_engine_pack(dp, include_workflow=False)
            pack_modes.update(str(m).upper() for m in ((pack or {}).get("supported_modes") or ["R2VA_MULTI_REF", "FL2VA_FRAMES"]))

        supports_r2v = bool(
            has_r2v_flag
            or has_hf_flag
            or ("R2VA_MULTI_REF" in pack_modes)
            or (
                not (has_r2v_flag or has_hf_flag or has_fl_flag or supports_pack)
                and dp in ("r2v_bf16", "r2v_hyperflow", "all_in_one")
            )
            or (dp == "all_in_one")
        )
        supports_fl2va = bool(
            has_fl_flag
            or ("FL2VA_FRAMES" in pack_modes)
            or (
                not (has_r2v_flag or has_hf_flag or has_fl_flag or supports_pack)
                and dp in ("fl2va_hq", "all_in_one")
            )
            or (dp == "all_in_one")
        )
        use_hyperflow = (dp == "r2v_hyperflow") or (has_hf_flag and not has_r2v_flag)
        return {
            "deploy_profile": dp,
            "detected_pipeline": det,
            "supports_pack": supports_pack,
            "pack_modes": pack_modes,
            "supports_r2v": supports_r2v,
            "supports_fl2va": supports_fl2va,
            "use_hyperflow": use_hyperflow,
        }

    def _node_supports_task(self, node: dict[str, Any], task: dict[str, Any]) -> tuple[bool, str]:
        caps = self._node_capabilities(node)
        pref_pack = str(task.get("preferred_pack_id") or "").strip()
        if pref_pack:
            if caps["deploy_profile"] != pref_pack and caps["detected_pipeline"] != pref_pack:
                return False, f"需要引擎包 {pref_pack}，当前节点为 {caps['deploy_profile'] or caps['detected_pipeline'] or 'unknown'}"

        want_mode = str(task.get("colab_mode") or "AUTO").strip().upper()
        if want_mode == "AUTO":
            if caps["supports_pack"] or caps["supports_r2v"] or caps["supports_fl2va"]:
                return True, ""
            return False, "节点未探测到任何可用的 H3 模型"
        if want_mode == "FL2VA_FRAMES":
            if caps["supports_fl2va"]:
                return True, ""
            return False, f"任务要求 FL2VA_FRAMES，但节点「{node.get('name', node.get('node_id'))}」未部署 FL2VA/Hybrid 模型"
        # R2VA_MULTI_REF
        if caps["supports_r2v"]:
            return True, ""
        return False, f"任务要求 R2VA_MULTI_REF，但节点「{node.get('name', node.get('node_id'))}」未部署 R2VA/HyperFlow/Hybrid 模型"

    def _pick_node_for_mode(self, nodes: list[dict[str, Any]], colab_mode: str, *, task: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
        """严格按节点真实模型能力匹配（禁止把 R2VA 强行派给 FL2VA-only 节点或反之）。"""
        if not nodes:
            return None
        probe_task = dict(task or {})
        probe_task.setdefault("colab_mode", colab_mode)
        for n in nodes:
            ok, _reason = self._node_supports_task(n, probe_task)
            if ok:
                return n
        return None

    def _try_dispatch_locked(self) -> None:
        if self._cancel_requested or self._stopping or self._queue_paused:
            return
        with self._lock:
            max_conc = max(1, int(self.pool.get_settings().get("max_concurrent_nodes") or 2))
            if len(self._active_tasks) >= max_conc:
                return
            ready_nodes = [n for n in self.pool.list_nodes() if n.get("enabled") and n.get("state") == "ready" and n.get("bridge_url")]
            if not ready_nodes or not self._pending_tasks:
                return

            while self._pending_tasks and ready_nodes and len(self._active_tasks) < max_conc:
                # 1. Skip any tasks that already landed on disk
                skipped_any = False
                while self._pending_tasks and is_colab_task_completed_on_disk(self._pending_tasks[0]):
                    done_t = self._pending_tasks.pop(0)
                    done_t["status"] = "已完成(已存在)"
                    done_t["progress_msg"] = "磁盘已存在有效视频，自动跳过"
                    self._completed_tasks.append(copy.deepcopy(done_t))
                    self.task_updated.emit(copy.deepcopy(done_t))
                    self._log(f"⏭️ 跳过已落盘分镜「{done_t.get('segment_name') or done_t.get('task_id')}」")
                    skipped_any = True
                if skipped_any:
                    self._persist_queue_locked()
                if not self._pending_tasks:
                    break

                # 2. Find first pending task that strictly matches an available ready node
                chosen_idx = -1
                chosen_node = None
                first_reason = ""
                for idx, task in enumerate(self._pending_tasks):
                    if is_colab_task_completed_on_disk(task):
                        done_t = self._pending_tasks.pop(idx)
                        done_t["status"] = "已完成(已存在)"
                        done_t["progress_msg"] = "磁盘已存在有效视频，自动跳过"
                        self._completed_tasks.append(copy.deepcopy(done_t))
                        self.task_updated.emit(copy.deepcopy(done_t))
                        self._persist_queue_locked()
                        self._log(f"⏭️ 跳过已落盘分镜「{done_t.get('segment_name') or done_t.get('task_id')}」")
                        chosen_idx = -2
                        break
                    for n in ready_nodes:
                        ok, reason = self._node_supports_task(n, task)
                        if ok:
                            chosen_idx = idx
                            chosen_node = n
                            break
                        if not first_reason:
                            first_reason = reason
                    if chosen_node is not None:
                        break

                if chosen_idx == -2:
                    continue
                if chosen_node is None or chosen_idx < 0:
                    mk = f"{len(self._pending_tasks)}|{','.join(n['node_id'] for n in ready_nodes)}|{first_reason}"
                    if mk != self._last_mismatch_log_key:
                        self._last_mismatch_log_key = mk
                        self._log(f"⚠️ 暂未派发：当前在线 Colab 节点模型与队列任务不匹配（{first_reason}）")
                    break

                self._last_mismatch_log_key = ""
                task = self._pending_tasks.pop(chosen_idx)
                ready_nodes = [n for n in ready_nodes if n["node_id"] != chosen_node["node_id"]]
                nid = chosen_node["node_id"]
                self.pool.update_runtime(nid, state="busy", last_heartbeat=time.time())
                self._node_last_busy_at[nid] = time.time()
                self._emit_node(nid)

                task["status"] = "生成中"
                task["assigned_node_id"] = nid
                task["assigned_node_name"] = chosen_node.get("name", nid)
                self._active_tasks[task["task_id"]] = task
                self._persist_queue_locked()
                self.task_updated.emit(copy.deepcopy(task))
                fut = self._executor.submit(self._run_task_worker, nid, task)
                self._task_futures[task["task_id"]] = fut

    def _run_task_worker(self, node_id: str, task: dict[str, Any]) -> None:
        tid = task["task_id"]
        seg_name = str(task.get("segment_name") or tid)
        try:
            node = self.pool.get_node(node_id)
            if not node:
                raise RuntimeError(f"节点不存在: {node_id}")
            settings = self.pool.get_settings()
            client = self._client_factory(node["bridge_url"], node.get("bridge_token", ""))

            caps = self._node_capabilities(node)
            raw_mode = str(task.get("colab_mode") or "AUTO").upper()
            fmt_mode = str(settings.get("prompt_format_mode") or "auto")
            pack_id = caps["deploy_profile"] or "r2v_bf16"
            detected_pipeline = caps["detected_pipeline"]
            use_hyperflow = caps["use_hyperflow"]
            if use_hyperflow and fmt_mode == "auto":
                fmt_mode = "hyperflow_natural"

            raw_prompt = str(task.get("prompt") or "").strip()
            refs = [str(p) for p in (task.get("reference_images") or task.get("image_paths") or []) if p and Path(p).is_file()]
            if not refs and task.get("local_image_path") and Path(str(task["local_image_path"])).is_file():
                refs = [str(task["local_image_path"])]

            target_mp4 = str(task.get("target_video_path") or "")
            if not target_mp4:
                raise ValueError(f"任务 {seg_name} 缺少 target_video_path")

            # Resolve effective execution mode for AUTO
            if raw_mode == "AUTO":
                has_end = bool(str(task.get("end_local_image_path") or "").strip())
                if caps["supports_pack"]:
                    colab_mode = "FL2VA_FRAMES" if (len(refs) <= 2 and (has_end or str(task.get("source_type") or "") == "oral")) else "R2VA_MULTI_REF"
                elif caps["supports_fl2va"] and (not caps["supports_r2v"] or has_end or len(refs) == 1):
                    colab_mode = "FL2VA_FRAMES"
                elif caps["supports_r2v"]:
                    colab_mode = "R2VA_MULTI_REF"
                else:
                    colab_mode = "FL2VA_FRAMES"
            else:
                colab_mode = raw_mode

            def _prog(msg: str, pct: float):
                task["progress_msg"] = msg
                task["progress_pct"] = pct
                self._node_last_busy_at[node_id] = time.time()
                self.task_updated.emit(copy.deepcopy(task))

            use_engine_pack = (
                pack_id == "h3_pika_hybrid_int8"
                or pack_id.startswith("custom_")
                or (detected_pipeline == "h3_pika_hybrid_int8" and pack_id not in ("r2v_bf16", "r2v_hyperflow", "fl2va_hq"))
            )
            if use_engine_pack:
                target_pack_id = pack_id if (pack_id == "h3_pika_hybrid_int8" or pack_id.startswith("custom_")) else "h3_pika_hybrid_int8"
                engine_pack = self.pool.get_engine_pack(target_pack_id, include_workflow=True)
                if not engine_pack:
                    raise RuntimeError(f"未找到引擎包配置: {target_pack_id}")

                if colab_mode == "FL2VA_FRAMES":
                    end_img = str(task.get("end_local_image_path") or "").strip()
                    if end_img and Path(end_img).is_file() and end_img not in refs:
                        refs.append(end_img)

                pack_pmode = str(engine_pack.get("prompt_mode") or "passthrough").strip().lower()

                def _fmt_pack_prompt(txt: str) -> str:
                    t = str(txt or "").strip()
                    if not t:
                        return ""
                    if pack_pmode == "raw":
                        return t
                    if pack_pmode == "auto":
                        return (
                            format_h3_fl2va_prompt(t, mode=fmt_mode)
                            if colab_mode == "FL2VA_FRAMES"
                            else format_h3_r2v_prompt(t, num_refs=max(1, len(refs)), mode=fmt_mode)
                        )
                    return format_h3_r2v_prompt(t, num_refs=max(1, len(refs)), mode="passthrough")

                formatted_prompt = _fmt_pack_prompt(raw_prompt) if raw_prompt else ""
                raw_segs = task.get("segment_prompts") or []
                fmt_segs = [_fmt_pack_prompt(s) for s in raw_segs if str(s or "").strip()] or None
                dl = client.generate_engine_pack_video(
                    engine_pack,
                    refs,
                    formatted_prompt,
                    target_mp4,
                    segment_prompts=fmt_segs,
                    local_video_paths=list(task.get("reference_videos") or []),
                    local_audio_paths=list(task.get("reference_audios") or []),
                    duration_sec=float(task.get("duration") or 10),
                    seg_duration_sec=float(task.get("seg_duration") or 0.0),
                    ratio=str(task.get("ratio") or "9:16"),
                    seg_no=seg_name,
                    seed=task.get("seed"),
                    on_progress=_prog,
                    cancel_check=lambda: self._cancel_requested or self._stopping,
                )
            elif colab_mode == "FL2VA_FRAMES":
                if not refs:
                    raise ValueError(f"分镜 {seg_name} 缺少首帧图片")
                first_img = refs[0]
                last_img = refs[1] if len(refs) >= 2 else (str(task.get("end_local_image_path") or "").strip() or None)
                formatted_prompt = format_h3_fl2va_prompt(raw_prompt, mode=fmt_mode)
                dl = client.generate_fl2va_video(
                    first_img,
                    formatted_prompt,
                    target_mp4,
                    last_frame_path=last_img,
                    duration_sec=float(task.get("duration") or 10),
                    ratio=str(task.get("ratio") or "9:16"),
                    seg_no=seg_name,
                    use_sage_attention=bool(settings.get("enable_sage_attention", True)),
                    use_te_speed=bool(settings.get("enable_te_speed", True)),
                    te_speed_threshold=float(settings.get("te_speed_thresh", 0.15)),
                    on_progress=_prog,
                    cancel_check=lambda: self._cancel_requested or self._stopping,
                )
            else:
                if not refs:
                    raise ValueError(f"分镜 {seg_name} 缺少 R2VA 参考图片")
                refs = refs[:9]
                formatted_prompt = format_h3_r2v_prompt(raw_prompt, num_refs=len(refs), mode=fmt_mode)
                dl = client.generate_r2v_video(
                    refs,
                    formatted_prompt,
                    target_mp4,
                    duration_sec=float(task.get("duration") or 10),
                    ratio=str(task.get("ratio") or "9:16"),
                    seg_no=seg_name,
                    use_hyperflow=use_hyperflow,
                    use_sage_attention=bool(settings.get("enable_sage_attention", True)),
                    use_te_speed=bool(settings.get("enable_te_speed", True)),
                    te_speed_threshold=float(settings.get("te_speed_thresh", 0.15)),
                    on_progress=_prog,
                    cancel_check=lambda: self._cancel_requested or self._stopping,
                )

            with self._lock:
                self._active_tasks.pop(tid, None)
                task["status"] = "完成"
                task["output_info"] = dl
                self._completed_tasks.append(copy.deepcopy(task))
                n_cur = self.pool.get_node(node_id)
                comp = int((n_cur or {}).get("tasks_completed") or 0) + 1
                self.pool.update_runtime(node_id, state="ready", tasks_completed=comp, last_heartbeat=time.time())
                self._node_last_busy_at[node_id] = time.time()
                self._persist_queue_locked()
            self._emit_node(node_id)
            self.task_updated.emit(copy.deepcopy(task))
            self._log(f"🎬 Colab H3 完成分镜「{seg_name}」-> {target_mp4}")

        except Exception as exc:
            err_msg = str(exc)
            with self._lock:
                self._active_tasks.pop(tid, None)
                attempts = int(task.get("attempts") or 0) + 1
                task["attempts"] = attempts
                task["last_error"] = err_msg
                # Transient retry up to 1 extra attempt if not cancelled or paused
                if attempts < 2 and not self._cancel_requested and "取消" not in err_msg:
                    task["status"] = f"等待重试({attempts})"
                    self._pending_tasks.insert(0, task)
                    self.pool.update_runtime(node_id, state="ready", last_error=err_msg)
                else:
                    task["status"] = "失败"
                    self._failed_tasks.append(copy.deepcopy(task))
                    self.pool.update_runtime(node_id, state="ready", last_error=err_msg)
                self._persist_queue_locked()
            self._emit_node(node_id)
            self.task_updated.emit(copy.deepcopy(task))
            self._log(f"❌ Colab H3 分镜「{seg_name}」失败: {err_msg}")

        finally:
            self._check_batch_or_dispatch()

    def _check_batch_or_dispatch(self) -> None:
        should_finish = False
        summary: dict[str, Any] = {}
        with self._lock:
            self._try_dispatch_locked()
            if not self._queue_paused and not self._pending_tasks and not self._active_tasks and (self._completed_tasks or self._failed_tasks):
                should_finish = True
                summary = {
                    "completed": len(self._completed_tasks),
                    "failed": len(self._failed_tasks),
                }
        if should_finish:
            if self.pool.get_settings().get("auto_shutdown_on_complete", False):
                self._log("🛑 所有 Colab H3 任务已结束，自动断开并销毁运行时防扣费...")
                self.shutdown_all_nodes(wait=True)
            self.batch_finished.emit(summary)

    def _on_watchdog_tick(self) -> None:
        now = time.time()
        settings = self.pool.get_settings()
        idle_min = int(settings.get("idle_shutdown_minutes") or 0)
        auto_sd = bool(settings.get("auto_shutdown_on_complete", False))
        idle_limit = idle_min * 60
        for n in self.pool.list_nodes():
            nid = n["node_id"]
            if n["state"] == "busy":
                cid = str(n.get("client_id") or "").strip()
                if cid and self.plugin_server is not None:
                    try:
                        self.plugin_server.send_rpc_action(cid, "colab_keepalive_ping", {})
                    except Exception:
                        pass
            elif n["state"] == "ready" and auto_sd and idle_limit > 0:
                last_b = self._node_last_busy_at.get(nid, n.get("last_heartbeat") or now)
                if not self._pending_tasks and not self._active_tasks and (now - last_b) > idle_limit:
                    self._log(f"⏰ Colab 节点「{n['name']}」空闲超 {idle_min} 分钟，自动停机防扣费")
                    self.shutdown_node(nid, close_browser=True)

    def cleanup(self) -> None:
        self._stopping = True
        try:
            self._watchdog_timer.stop()
        except Exception:
            pass
        self.shutdown_all_nodes(wait=False)
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
