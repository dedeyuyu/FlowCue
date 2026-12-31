# -*- coding: utf-8 -*-
"""
Pure-asyncio Chrome Extension WebSocket Gateway (`127.0.0.1:18188`) for FlowCue v3.0.
ZERO PyQt6 dependency; 100% wire-compatible with FlowCue-Extension (v2.1.x+).
Gracefully detects if legacy PyQt6 FlowCue.exe is holding port 18188 without crashing.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from pathlib import Path
import time
import urllib.parse
import uuid
from typing import Any, Callable, Awaitable

import websockets
from websockets.asyncio.server import Server, ServerConnection

from backend.event_bus import UIEventBus
from backend.state_db import PathGuard

logger = logging.getLogger("flowcue.gateway")

_ALLOWED_HTTPS_HOSTS = {
    "labs.google",
    "flow.google.com",
    "docs.google.com",
    "www.runninghub.ai",
    "runninghub.ai",
    "app.pixverse.ai",
    "pixverse.ai",
    "www.dola.com",
    "dola.com",
    "muse.ai",
    "www.muse.ai",
    "chatgpt.com",
    "www.chatgpt.com",
    "colab.research.google.com",
    "gemini.google.com",
}

_ALLOWED_IMAGE_EXTS = {
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".png": "png",
    ".webp": "webp",
    ".bmp": "bmp",
}


def is_allowed_ws_origin(origin: str | None) -> bool:
    if not origin:
        return True
    try:
        if origin.startswith(("chrome-extension://", "edge-extension://", "moz-extension://", "extension://")):
            return True
        parsed = urllib.parse.urlparse(origin)
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower()
        if scheme.endswith("-extension"):
            return True
        if scheme != "https":
            return False
        if (
            host in _ALLOWED_HTTPS_HOSTS
            or host.endswith(".labs.google")
            or host.endswith(".flow.google.com")
            or host.endswith(".runninghub.ai")
            or host.endswith(".pixverse.ai")
            or host.endswith(".dola.com")
            or host.endswith(".muse.ai")
            or host.endswith(".chatgpt.com")
            or host.endswith(".gemini.google.com")
        ):
            return True
    except Exception:
        return False
    return False


def _platform_group(info_or_platform: dict | str) -> str:
    plat = (
        str(info_or_platform.get("platform") or "flow")
        if isinstance(info_or_platform, dict)
        else str(info_or_platform or "flow")
    ).strip().lower()
    if plat == "pixverse":
        return "pixverse"
    if plat in ("dola", "seedance"):
        return "dola"
    if plat == "muse":
        return "muse"
    if plat == "runninghub":
        return "runninghub"
    if plat in ("chatgpt", "gpt"):
        return "chatgpt"
    if plat in ("colab", "colab_h3"):
        return "colab"
    if plat in ("gemini", "gemini_music"):
        return "gemini"
    if plat == "vids":
        return "vids"
    return "flow"


def _group_base_client_id(iid: str, group: str) -> str:
    if not iid:
        return iid
    suffix = {
        "pixverse": "@px",
        "dola": "@dola",
        "muse": "@muse",
        "runninghub": "@rh",
        "chatgpt": "@gpt",
        "colab": "@colab",
        "gemini": "@gemini",
        "vids": "@vids",
    }.get(group, "")
    return f"{iid}{suffix}"


def _detect_platform(raw_platform: str, raw_url: str, fallback: str = "flow") -> str:
    rp = str(raw_platform or "").strip().lower()
    ru = str(raw_url or "").strip().lower()
    if rp == "pixverse" or "pixverse.ai" in ru:
        return "pixverse"
    if rp in ("dola", "seedance") or "dola.com" in ru:
        return "dola"
    if rp == "muse" or "muse.ai" in ru:
        return "muse"
    if rp == "runninghub" or "runninghub.ai" in ru:
        return "runninghub"
    if rp in ("chatgpt", "gpt") or "chatgpt.com" in ru:
        return "chatgpt"
    if rp in ("colab", "colab_h3") or "colab.research.google.com" in ru:
        return "colab"
    if rp in ("gemini", "gemini_music") or "gemini.google.com" in ru:
        return "gemini"
    if rp == "vids" or "docs.google.com/videos" in ru:
        return "vids"
    if rp == "flow" or "flow.google.com" in ru or "labs.google" in ru:
        return "flow"
    return fallback or "flow"


def _extract_launch_pid_and_url(raw_url: str, raw_lpid: str = "") -> tuple[str, str]:
    try:
        from models.browser_manager_model import extract_launch_profile_id
        url_lpid, clean_url = extract_launch_profile_id(raw_url) if raw_url else ("", "")
    except Exception:
        url_lpid, clean_url = "", raw_url
    return (raw_lpid or url_lpid), clean_url


def _public_client_snapshot(info: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in info.items() if k != "socket"}


class AsyncPluginGateway:
    """Async WebSocket server talking directly to FlowCue-Extension across all platforms."""

    def __init__(
        self,
        event_bus: UIEventBus,
        path_guard: PathGuard,
        *,
        ports: tuple[int, ...] = (18188,),
    ) -> None:
        self.event_bus = event_bus
        self.path_guard = path_guard
        self.ports = tuple(int(p) for p in ports if int(p) > 0)
        self._servers: list[Server] = []
        self._bound_ports: list[int] = []
        self._status: str = "stopped"
        self._last_error: str = ""
        self._clients: dict[ServerConnection, dict[str, Any]] = {}
        self._chunk_uploads: dict[str, dict[str, Any]] = {}
        self._counter: int = 1
        self._hosted_listeners: list[Callable[[dict[str, Any]], Awaitable[None] | None]] = []
        self._client_listeners: list[Callable[[str, dict[str, Any]], Awaitable[None] | None]] = []
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def status(self) -> str:
        return self._status

    @property
    def bound_ports(self) -> list[int]:
        return list(self._bound_ports)

    @property
    def last_error(self) -> str:
        return self._last_error

    def is_running(self) -> bool:
        return bool(self._servers)

    def add_hosted_listener(self, cb: Callable[[dict[str, Any]], Awaitable[None] | None]) -> None:
        self._hosted_listeners.append(cb)

    def add_client_listener(self, cb: Callable[[str, dict[str, Any]], Awaitable[None] | None]) -> None:
        self._client_listeners.append(cb)

    async def start(self) -> bool:
        self._loop = asyncio.get_running_loop()
        if self._servers:
            return True
        self._bound_ports = []
        self._last_error = ""
        for port in self.ports:
            try:
                srv = await websockets.serve(
                    self._handle_connection,
                    host="127.0.0.1",
                    port=port,
                    max_size=64 * 1024 * 1024,
                    ping_interval=30,
                    ping_timeout=20,
                )
                self._servers.append(srv)
                self._bound_ports.append(port)
                logger.info(f"FlowCue-Core Plugin Gateway listening on ws://127.0.0.1:{port}")
            except OSError as exc:
                self._last_error = f"端口 {port} 已被占用（可能旧版 FlowCue.exe 正在运行）: {exc}"
                logger.warning(self._last_error)
            except Exception as exc:
                self._last_error = f"启动插件网关端口 {port} 失败: {exc}"
                logger.warning(self._last_error)

        if self._servers:
            self._status = "listening"
            await self.event_bus.publish("gateway_status", self.get_status_dict())
            return True
        self._status = "port_in_use_by_legacy" if "占用" in self._last_error or "10048" in self._last_error else "error"
        await self.event_bus.publish("gateway_status", self.get_status_dict())
        return False

    async def stop(self) -> None:
        for ws in list(self._clients.keys()):
            try:
                await ws.close()
            except Exception:
                pass
        self._clients.clear()
        for srv in self._servers:
            srv.close()
            try:
                await srv.wait_closed()
            except Exception:
                pass
        self._servers.clear()
        self._bound_ports.clear()
        self._status = "stopped"

    def get_status_dict(self) -> dict[str, Any]:
        clients = self.get_online_clients()
        by_plat: dict[str, int] = {}
        for c in clients:
            g = _platform_group(c)
            by_plat[g] = by_plat.get(g, 0) + 1
        return {
            "status": self._status,
            "ports": list(self._bound_ports),
            "target_ports": list(self.ports),
            "last_error": self._last_error,
            "online_total": len(clients),
            "by_platform": by_plat,
        }

    async def _emit_hosted(self, payload: dict[str, Any]) -> None:
        for cb in list(self._hosted_listeners):
            try:
                res = cb(payload)
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:
                logger.warning(f"hosted listener error: {exc}")

    async def _emit_client(self, event: str, info: dict[str, Any]) -> None:
        snap = _public_client_snapshot(info)
        await self.event_bus.publish(f"client_{event}", {"client": snap, "gateway": self.get_status_dict()})
        for cb in list(self._client_listeners):
            try:
                res = cb(event, snap)
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:
                logger.warning(f"client listener error: {exc}")

    async def _send_json(self, ws: ServerConnection, payload: dict[str, Any]) -> bool:
        try:
            await ws.send(json.dumps(payload, ensure_ascii=False))
            return True
        except Exception:
            return False

    async def _handle_connection(self, ws: ServerConnection) -> None:
        origin = None
        try:
            if hasattr(ws, "request") and ws.request is not None:
                origin = ws.request.headers.get("Origin") or ws.request.headers.get("origin")
        except Exception:
            origin = None

        if not is_allowed_ws_origin(origin):
            logger.warning(f"Blocked unauthorized WS origin: {origin}")
            await ws.close(code=1008, reason="Origin not allowed")
            return

        temp_id = f"Worker_{self._counter}"
        self._counter += 1
        info: dict[str, Any] = {
            "client_id": temp_id,
            "email": "",
            "name": f"浏览器 ({temp_id})",
            "platform": "flow",
            "remaining_points": 0,
            "points_known": False,
            "points_updated_at": None,
            "status": "idle",
            "socket": ws,
            "current_batch": None,
            "profile": "",
            "connected_at": time.time(),
        }
        self._clients[ws] = info

        # Immediately send FlowCue server_hello with gpt_result_ack capability
        await self._send_json(ws, {
            "type": "server_hello",
            "server": "FlowCue",
            "client_id": temp_id,
            "caps": {"gpt_result_ack": True},
        })
        await self._emit_client("connected", info)

        try:
            async for raw_msg in ws:
                if isinstance(raw_msg, bytes):
                    raw_msg = raw_msg.decode("utf-8", errors="ignore")
                await self._on_message(ws, info, raw_msg)
        except websockets.ConnectionClosed:
            pass
        except Exception as exc:
            logger.debug(f"WS client loop ended for {info.get('client_id')}: {exc}")
        finally:
            popped = self._clients.pop(ws, None)
            # Clean up any unfinished chunk upload file handles owned by this socket
            for uid, rec in list(self._chunk_uploads.items()):
                if rec.get("ws") is ws:
                    self._chunk_uploads.pop(uid, None)
                    try:
                        rec["fh"].close()
                    except Exception:
                        pass
                    try:
                        rec["tmp"].unlink(missing_ok=True)
                    except Exception:
                        pass
            if popped:
                popped_cid = str(popped.get("client_id") or "")
                try:
                    from services.browser_dock_manager import get_browser_dock_manager

                    get_browser_dock_manager().mark_client_disconnected(popped_cid)
                except Exception:
                    pass
                # Promote secondary tab if primary disconnected
                iid = popped.get("instance_id")
                grp = _platform_group(popped)
                base_cid = _group_base_client_id(iid, grp) if iid else ""
                if iid and popped.get("client_id") == base_cid:
                    for other in self._clients.values():
                        if other.get("instance_id") == iid and _platform_group(other) == grp:
                            other["client_id"] = base_cid
                            other["secondary_tab"] = False
                            await self._emit_client("updated", other)
                            break
                await self._emit_client("disconnected", popped)

    async def _on_message(self, ws: ServerConnection, info: dict[str, Any], message_str: str) -> None:
        try:
            msg = json.loads(message_str)
        except Exception:
            return
        if not isinstance(msg, dict):
            return
        msg_type = str(msg.get("type") or msg.get("event") or msg.get("action") or "").strip()

        if msg_type == "ping":
            await self._send_json(ws, {"type": "pong", "server": "FlowCue"})
            return

        if msg_type == "pong":
            return

        if msg_type == "read_local_image":
            req_id = str(msg.get("request_id") or "")
            raw_path = str(msg.get("path") or (msg.get("params") or {}).get("path") or "").strip()
            resp: dict[str, Any] = {"action": "read_local_image_response", "request_id": req_id, "success": False}
            ok, resolved, err = self.path_guard.is_allowed_path(raw_path, require_media_ext=True)
            if not ok or resolved is None:
                resp["error"] = err
            elif resolved.suffix.lower() not in _ALLOWED_IMAGE_EXTS:
                resp["error"] = "仅支持读取本地图片文件 (.jpg/.jpeg/.png/.webp/.bmp)"
            elif not resolved.is_file():
                resp["error"] = f"本地图片文件不存在: {raw_path}"
            elif resolved.stat().st_size > 50 * 1024 * 1024:
                resp["error"] = "图片体积超过 50MB 限制"
            else:
                try:
                    ext_key = resolved.suffix.lower()
                    mime = f"image/{_ALLOWED_IMAGE_EXTS[ext_key]}"
                    data = await asyncio.to_thread(resolved.read_bytes)
                    resp["success"] = True
                    resp["name"] = resolved.name
                    resp["data_url"] = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
                except Exception as exc:
                    resp["error"] = str(exc)
            await self._send_json(ws, resp)
            return

        if msg_type in ("online", "client_connected", "get_points_response") or msg_type.startswith("get_points"):
            if msg_type == "online":
                await self._send_json(ws, {
                    "type": "server_hello",
                    "server": "FlowCue",
                    "client_id": info.get("client_id", ""),
                    "caps": {"gpt_result_ack": True},
                })
            data_obj = msg.get("data") if isinstance(msg.get("data"), dict) else {}
            raw_email = str(msg.get("email") or data_obj.get("email") or "").strip().lower()
            raw_name = str(msg.get("name") or data_obj.get("name") or "").strip()
            raw_url = str(msg.get("url") or data_obj.get("url") or "").strip()
            raw_lpid = str(msg.get("launch_profile_id") or data_obj.get("launch_profile_id") or "").strip()
            lpid, clean_url = _extract_launch_pid_and_url(raw_url, raw_lpid)
            if lpid:
                info["launch_profile_id"] = lpid
            if clean_url:
                info["url"] = clean_url

            raw_plat = str(msg.get("platform") or data_obj.get("platform") or data_obj.get("mode") or "").strip().lower()
            info["platform"] = _detect_platform(raw_plat, clean_url or info.get("url", ""), info.get("platform", "flow"))

            for fld in ("logged_in", "page_ready", "quota_verified", "dola_cooldown", "muse_cooldown"):
                if fld in msg or fld in data_obj:
                    val = msg.get(fld) if fld in msg else data_obj.get(fld)
                    info[fld] = None if val is None else bool(val)
            for fld in ("login_reason", "quota_text", "balance_text", "ext_version", "bg_version", "active_mode", "active_model"):
                if fld in msg or fld in data_obj:
                    val = msg.get(fld) if fld in msg else data_obj.get(fld)
                    if val is not None:
                        info[fld] = str(val)

            raw_page_cid = str(msg.get("client_id") or data_obj.get("client_id") or "").strip()
            if raw_page_cid and not raw_page_cid.startswith(("FC-", "Worker_")):
                info["page_client_id"] = raw_page_cid

            # Evict duplicate sockets from the exact same browser tab (reconnect race)
            grp = _platform_group(info)
            if info.get("page_client_id"):
                for other_ws, other_info in list(self._clients.items()):
                    if other_ws is not ws and other_info.get("page_client_id") == info["page_client_id"] and _platform_group(other_info) == grp:
                        self._clients.pop(other_ws, None)
                        try:
                            await other_ws.close()
                        except Exception:
                            pass

            iid = str(msg.get("instance_id") or data_obj.get("instance_id") or info.get("instance_id") or "").strip()
            if iid:
                info["instance_id"] = iid
                if "instance_name" in msg:
                    info["instance_name"] = str(msg.get("instance_name") or "").strip()
                base_cid = _group_base_client_id(iid, grp)
                same_others = [
                    oi for ows, oi in self._clients.items()
                    if ows is not ws and oi.get("instance_id") == iid and _platform_group(oi) == grp
                ]
                if same_others:
                    n = 2
                    used = {o.get("client_id") for o in same_others}
                    while f"{base_cid}#{n}" in used:
                        n += 1
                    info["client_id"] = f"{base_cid}#{n}"
                    info["secondary_tab"] = True
                else:
                    info["client_id"] = base_cid
                    info["secondary_tab"] = False
            elif lpid:
                base_cid = _group_base_client_id(f"PID-{lpid}", grp)
                info["client_id"] = base_cid
                info["secondary_tab"] = False
            elif raw_email and str(info.get("client_id", "")).startswith("Worker_"):
                info["client_id"] = f"{raw_email} (W#{abs(id(ws)) % 10000})"

            if raw_email:
                info["email"] = raw_email
            if raw_name:
                info["name"] = raw_name
            elif raw_email:
                info["name"] = raw_email

            credits = None
            for c in (msg.get("credits"), msg.get("remaining_points"), data_obj.get("remaining_points")):
                if c is not None:
                    credits = c
                    break
            if credits is not None:
                try:
                    c_int = int(credits)
                    info["remaining_points"] = c_int
                    info["points_known"] = True
                    info["points_updated_at"] = time.time()
                    if info.get("status") != "busy":
                        info["status"] = "idle" if c_int >= 7 else "low_points"
                except (TypeError, ValueError):
                    pass
            elif info.get("status") != "busy":
                info["status"] = "idle"

            await self._emit_client("updated", info)
            if msg_type == "online":
                try:
                    from services.browser_dock_manager import get_browser_dock_manager
                    from backend.headless_browser_ops import snap_client_window_sync

                    dock = get_browser_dock_manager()
                    if dock is not None and dock.enabled and info.get("client_id"):
                        cid_now = str(info["client_id"])
                        if info.get("secondary_tab"):
                            await self.send_rpc_action_async(
                                cid_now,
                                "set_tab_zoom",
                                {"zoom": dock.zoom_factor, "docked": True},
                            )
                        else:
                            slot_idx, rect = dock.bind_client(
                                cid_now,
                                profile_id=str(info.get("launch_profile_id") or ""),
                                instance_id=str(info.get("instance_id") or ""),
                                platform=str(info.get("platform") or ""),
                                allow_assign=True,
                            )
                            if slot_idx is not None and rect is not None:
                                info["dock_slot"] = slot_idx
                                await self.send_rpc_action_async(
                                    cid_now,
                                    "set_tab_zoom",
                                    {"zoom": dock.zoom_factor, "docked": True},
                                )
                                snap_info = dict(_public_client_snapshot(info))
                                asyncio.create_task(
                                    asyncio.to_thread(
                                        snap_client_window_sync,
                                        snap_info,
                                        rect,
                                        slot_index=slot_idx,
                                        raise_no_activate=True,
                                    )
                                )
                except Exception as _dock_err:
                    logger.debug(f"gateway online dock snap skipped: {_dock_err}")
            return

        if msg_type == "bg_status":
            info["bg_ok"] = bool(msg.get("ok")) and bool(msg.get("native_drag", True))
            info["bg_version"] = str(msg.get("version") or "")
            info["ext_version"] = str(msg.get("ext_version") or "")
            await self._emit_client("updated", info)
            return

        if msg_type == "url_updated":
            data_obj = msg.get("data") if isinstance(msg.get("data"), dict) else {}
            raw_url = str(msg.get("url") or data_obj.get("url") or "").strip()
            lpid, clean_url = _extract_launch_pid_and_url(raw_url, str(msg.get("launch_profile_id") or ""))
            if lpid:
                info["launch_profile_id"] = lpid
            if clean_url:
                info["url"] = clean_url
            raw_plat = str(msg.get("platform") or data_obj.get("platform") or "").strip().lower()
            info["platform"] = _detect_platform(raw_plat, clean_url or info.get("url", ""), info.get("platform", "flow"))
            if "logged_in" in msg or "logged_in" in data_obj:
                li = msg.get("logged_in") if "logged_in" in msg else data_obj.get("logged_in")
                info["logged_in"] = None if li is None else bool(li)
            await self._emit_client("updated", info)
            return

        if msg_type == "request_os_activate":
            handled_dock = False
            try:
                from services.browser_dock_manager import get_browser_dock_manager
                from backend.headless_browser_ops import snap_client_window_sync

                dock = get_browser_dock_manager()
                if dock is not None and dock.enabled and info.get("client_id"):
                    cid_now = str(info["client_id"])
                    slot_idx, rect = dock.bind_client(
                        cid_now,
                        profile_id=str(info.get("launch_profile_id") or ""),
                        instance_id=str(info.get("instance_id") or ""),
                        platform=str(info.get("platform") or ""),
                        allow_assign=True,
                    )
                    if slot_idx is not None and rect is not None:
                        handled_dock = True
                        snap_info = dict(_public_client_snapshot(info))
                        await asyncio.to_thread(
                            snap_client_window_sync,
                            snap_info,
                            rect,
                            slot_index=slot_idx,
                            raise_no_activate=True,
                        )
            except Exception:
                handled_dock = False
            if not handled_dock:
                await self._emit_hosted({
                    "client_id": info.get("client_id", ""),
                    "type": "request_os_activate",
                    "message": msg,
                })
            return

        if msg_type == "alarm_detected":
            alarm_payload = {
                "client_id": info.get("client_id", ""),
                "email": info.get("email", ""),
                "url": info.get("url", ""),
                "message": str(msg.get("message") or msg.get("reason") or "检测到 Google 账号异常活动风控警报"),
            }
            self.event_bus.publish_threadsafe("google_alarm", alarm_payload)
            await self._emit_hosted({"client_id": info["client_id"], "type": "alarm_detected", "message": msg})
            return

        if msg_type in (
            "hosted_task_status",
            "hosted_batch_finished",
            "manual_download_request",
            "execution_report",
            "video_completed",
            "gpt_task_status",
            "gpt_task_result",
            "gpt_account_anomaly",
            "gpt_batch_finished",
            "gemini_music_task_status",
            "gemini_music_task_result",
            "gemini_music_batch_finished",
        ):
            if msg_type in ("hosted_batch_finished", "gpt_batch_finished", "gemini_music_batch_finished", "gemini_music_task_result", "execution_report", "video_completed"):
                if msg.get("remaining_points") is not None or msg.get("credits") is not None:
                    raw_pts = msg.get("remaining_points") if msg.get("remaining_points") is not None else msg.get("credits")
                    try:
                        info["remaining_points"] = int(raw_pts)
                        info["points_known"] = True
                        info["points_updated_at"] = time.time()
                    except (TypeError, ValueError):
                        pass
                if msg_type != "video_completed":
                    info["status"] = "idle"
                    info["current_batch"] = None
                raw_em = str(msg.get("email") or "").strip().lower()
                if raw_em and not info.get("email"):
                    info["email"] = raw_em
                await self._emit_client("updated", info)
            await self._emit_hosted({
                "client_id": info["client_id"],
                "type": msg_type,
                "message": msg,
            })
            return

        if msg_type == "flow_video_chunk":
            await self._handle_flow_video_chunk(ws, msg)
            return

        if msg_type == "flow_desktop_download":
            await self._handle_flow_desktop_download(ws, msg)
            return

        if msg_type.endswith("_response") or "request_id" in msg:
            data_obj = msg.get("data") if isinstance(msg.get("data"), dict) else {}
            if data_obj.get("remaining_points") is not None:
                try:
                    info["remaining_points"] = int(data_obj["remaining_points"])
                    info["points_known"] = True
                    info["points_updated_at"] = time.time()
                    await self._emit_client("updated", info)
                except (TypeError, ValueError):
                    pass
            await self._emit_hosted({
                "client_id": info["client_id"],
                "type": msg_type or "rpc_response",
                "message": msg,
            })
            return

        if msg_type == "status_update":
            if msg.get("remaining_points") is not None:
                try:
                    info["remaining_points"] = int(msg["remaining_points"])
                    info["points_known"] = True
                    info["points_updated_at"] = time.time()
                except (TypeError, ValueError):
                    pass
            if "status" in msg:
                info["status"] = str(msg["status"])
            await self._emit_client("updated", info)
            return

    def _find_socket(self, client_id: str) -> tuple[ServerConnection | None, dict[str, Any] | None]:
        for ws, info in list(self._clients.items()):
            if info.get("client_id") == client_id:
                return ws, info
        return None, None

    def _grant_payload_paths(self, obj: Any) -> None:
        if isinstance(obj, list):
            for it in obj:
                if isinstance(it, (dict, list)):
                    self._grant_payload_paths(it)
            return
        if not isinstance(obj, dict):
            return
        for key in ("local_image_path", "end_local_image_path", "image_path", "path"):
            v = obj.get(key)
            if isinstance(v, str) and v.strip():
                self.path_guard.grant_file(v)
        for key in ("paths", "upload_files", "upload_paths", "files", "ref_images", "reference_image_paths", "reference_images", "images", "tasks"):
            vals = obj.get(key)
            if isinstance(vals, list):
                for item in vals:
                    if isinstance(item, str) and item.strip():
                        self.path_guard.grant_file(item)
                    elif isinstance(item, (dict, list)):
                        self._grant_payload_paths(item)

    async def send_rpc_action_async(
        self,
        client_id: str,
        action: str,
        params: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> str | bool:
        ws, _info = self._find_socket(client_id)
        if ws is None:
            return False
        req_id = request_id or f"req_{uuid.uuid4().hex[:8]}"
        if isinstance(params, dict):
            self._grant_payload_paths(params)
        ok = await self._send_json(ws, {
            "action": action,
            "request_id": req_id,
            "params": params or {},
        })
        return req_id if ok else False

    def send_rpc_action(
        self,
        client_id: str,
        action: str,
        params: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> str | bool:
        req_id = request_id or f"req_{uuid.uuid4().hex[:8]}"
        ws, _info = self._find_socket(client_id)
        if ws is None or self._loop is None:
            return False
        if isinstance(params, dict):
            self._grant_payload_paths(params)
        payload = {"action": action, "request_id": req_id, "params": params or {}}
        try:
            running_loop = asyncio.get_running_loop()
            if running_loop is self._loop:
                running_loop.create_task(self._send_json(ws, payload))
                return req_id
        except RuntimeError:
            pass
        asyncio.run_coroutine_threadsafe(self._send_json(ws, payload), self._loop)
        return req_id

    async def _handle_flow_desktop_download(self, ws: ServerConnection, msg: dict[str, Any]) -> None:
        """Streams a trusted Google Flow/Vids MP4 URL directly into project downloads/videos/."""
        req_id = str(msg.get("request_id") or "")
        raw_url = str(msg.get("url") or "").strip()
        raw_target = str(msg.get("target_path") or "").strip()
        ok_p, target_path, err_p = self.path_guard.is_allowed_path(raw_target, require_media_ext=True)
        if not ok_p or target_path is None or target_path.suffix.lower() != ".mp4":
            await self._send_json(ws, {
                "action": "flow_desktop_download_response",
                "request_id": req_id,
                "success": False,
                "need_browser_fetch": False,
                "error": err_p or "仅允许保存 .mp4 文件至授权项目目录",
            })
            return
        try:
            u = urllib.parse.urlparse(raw_url)
            host = (u.hostname or "").lower()
            allowed_host = u.scheme == "https" and (
                host in ("flow-content.google", "flow.google.com", "labs.google", "docs.google.com", "storage.googleapis.com")
                or host.endswith((".flow.google.com", ".labs.google", ".googlevideo.com", ".googleusercontent.com", ".usercontent.google.com"))
            )
            if not allowed_host:
                raise ValueError("下载链接不在受信任的 Google Flow/Vids 域名白名单内")

            def _dl():
                import requests
                target_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = target_path.with_name(f".{target_path.stem}_{uuid.uuid4().hex[:8]}.mp4.part")
                try:
                    with requests.get(raw_url, stream=True, timeout=(15, 75), headers={"Referer": "https://flow.google.com/"}) as r:
                        if r.status_code >= 400:
                            return False, f"HTTP {r.status_code}", True, 0
                        written = 0
                        with open(tmp, "wb") as fh:
                            for chunk in r.iter_content(chunk_size=128 * 1024):
                                if chunk:
                                    fh.write(chunk)
                                    written += len(chunk)
                        if written < 10 * 1024:
                            return False, f"视频过小 ({written}B)", True, written
                    os.replace(str(tmp), str(target_path))
                    return True, str(target_path.resolve()), False, written
                finally:
                    if tmp.exists():
                        try:
                            tmp.unlink()
                        except OSError:
                            pass

            ok, info_or_err, need_bf, size_b = await asyncio.to_thread(_dl)
            await self._send_json(ws, {
                "action": "flow_desktop_download_response",
                "request_id": req_id,
                "success": ok,
                "saved_path": info_or_err if ok else "",
                "size": size_b,
                "need_browser_fetch": need_bf if not ok else False,
                "error": "" if ok else info_or_err,
            })
        except Exception as exc:
            await self._send_json(ws, {
                "action": "flow_desktop_download_response",
                "request_id": req_id,
                "success": False,
                "need_browser_fetch": True,
                "error": str(exc),
            })

    async def _handle_flow_video_chunk(self, ws: ServerConnection, msg: dict[str, Any]) -> None:
        if not hasattr(self, "_chunk_uploads"):
            self._chunk_uploads: dict[str, dict[str, Any]] = {}
        req_id = str(msg.get("request_id") or "")
        phase = str(msg.get("phase") or "").strip().lower()
        upload_id = str(msg.get("upload_id") or "").strip() or uuid.uuid4().hex[:12]
        resp: dict[str, Any] = {"action": "flow_video_chunk_response", "request_id": req_id, "upload_id": upload_id, "success": False}
        try:
            if phase == "start":
                ok_p, target_path, err_p = self.path_guard.is_allowed_path(msg.get("target_path") or "", require_media_ext=True)
                if not ok_p or target_path is None or target_path.suffix.lower() != ".mp4":
                    resp["error"] = err_p or "目标路径不合法"
                else:
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = target_path.with_name(f".{target_path.stem}_{uuid.uuid4().hex[:8]}.mp4.part")
                    self._chunk_uploads[upload_id] = {
                        "ws": ws,
                        "target_path": target_path,
                        "tmp": tmp,
                        "fh": open(tmp, "wb"),
                        "written": 0,
                    }
                    resp["success"] = True
            elif phase == "chunk":
                rec = self._chunk_uploads.get(upload_id)
                if not rec or rec["ws"] is not ws:
                    resp["error"] = "分片会话不存在"
                else:
                    raw = base64.b64decode(str(msg.get("data") or ""))
                    rec["fh"].write(raw)
                    rec["written"] += len(raw)
                    resp["success"] = True
                    resp["received"] = rec["written"]
            elif phase == "finish":
                rec = self._chunk_uploads.pop(upload_id, None)
                if not rec or rec["ws"] is not ws:
                    resp["error"] = "分片会话不存在"
                else:
                    rec["fh"].close()
                    if rec["written"] < 10 * 1024:
                        rec["tmp"].unlink(missing_ok=True)
                        resp["error"] = "视频过小"
                    else:
                        os.replace(str(rec["tmp"]), str(rec["target_path"]))
                        resp["success"] = True
                        resp["saved_path"] = str(rec["target_path"].resolve())
                        resp["size"] = rec["written"]
            elif phase == "abort":
                rec = self._chunk_uploads.pop(upload_id, None)
                if rec:
                    try:
                        rec["fh"].close()
                    except Exception:
                        pass
                    rec["tmp"].unlink(missing_ok=True)
                resp["success"] = True
        except Exception as exc:
            resp["error"] = str(exc)
        await self._send_json(ws, resp)

    async def send_tasks_to_client_async(
        self,
        client_id: str,
        batch_id: str,
        tasks_data: list[dict[str, Any]],
    ) -> bool:
        """Sends Flow or Vids batch tasks (`execute_tasks`) with Base64 image data URLs."""
        ws, info = self._find_socket(client_id)
        if ws is None or info is None:
            return False

        def _encode_img(path_str: str) -> str:
            if not path_str:
                return ""
            p = Path(path_str)
            if p.is_file() and p.suffix.lower() in _ALLOWED_IMAGE_EXTS and p.stat().st_size <= 50 * 1024 * 1024:
                mime = f"image/{_ALLOWED_IMAGE_EXTS[p.suffix.lower()]}"
                return f"data:{mime};base64,{base64.b64encode(p.read_bytes()).decode('ascii')}"
            return ""

        self._grant_payload_paths(tasks_data)
        processed: list[dict[str, Any]] = []
        for task in tasks_data:
            tc = dict(task)
            if tc.get("local_image_path") and not tc.get("image_data_url"):
                b64 = await asyncio.to_thread(_encode_img, str(tc["local_image_path"]))
                if b64:
                    tc["image_data_url"] = b64
            if tc.get("end_local_image_path") and not tc.get("end_image_data_url"):
                b64e = await asyncio.to_thread(_encode_img, str(tc["end_local_image_path"]))
                if b64e:
                    tc["end_image_data_url"] = b64e
                    tc["endImageDataUrl"] = b64e
            if tc.get("end_local_image_path") or tc.get("end_image_name"):
                tc["mode"] = "VIDEO_FRAMES"
            processed.append(tc)

        ok = await self._send_json(ws, {
            "type": "execute_tasks",
            "batch_id": batch_id,
            "tasks": processed,
        })
        if ok:
            info["status"] = "busy"
            info["current_batch"] = batch_id
            await self._emit_client("updated", info)
        return ok

    async def send_run_tasks_to_client_async(
        self,
        client_id: str,
        batch_id: str,
        tasks_data: list[dict[str, Any]],
        *,
        clear_existing: bool = True,
        clear_before_run: bool = False,
        fail_fast_sec: float | None = None,
        max_wait_sec: float | None = None,
        page_ready_timeout_sec: float | None = None,
    ) -> bool:
        """Sends Flow/Vids tasks via `run_tasks` RPC (attaches hostedStatusHook & ACK in ui.js!)."""
        ws, info = self._find_socket(client_id)
        if ws is None or info is None:
            return False

        def _encode_img(path_str: str) -> str:
            if not path_str:
                return ""
            p = Path(path_str)
            if p.is_file() and p.suffix.lower() in _ALLOWED_IMAGE_EXTS and p.stat().st_size <= 50 * 1024 * 1024:
                mime = f"image/{_ALLOWED_IMAGE_EXTS[p.suffix.lower()]}"
                return f"data:{mime};base64,{base64.b64encode(p.read_bytes()).decode('ascii')}"
            return ""

        self._grant_payload_paths(tasks_data)
        processed: list[dict[str, Any]] = []
        for task in tasks_data:
            tc = dict(task)
            if tc.get("local_image_path") and not tc.get("image_data_url"):
                b64 = await asyncio.to_thread(_encode_img, str(tc["local_image_path"]))
                if b64:
                    tc["image_data_url"] = b64
            if tc.get("end_local_image_path") and not tc.get("end_image_data_url"):
                b64e = await asyncio.to_thread(_encode_img, str(tc["end_local_image_path"]))
                if b64e:
                    tc["end_image_data_url"] = b64e
                    tc["endImageDataUrl"] = b64e
            if tc.get("end_local_image_path") or tc.get("end_image_name"):
                tc["mode"] = "VIDEO_FRAMES"
            processed.append(tc)

        params: dict[str, Any] = {
            "batch_id": batch_id,
            "tasks": processed,
            "clear_existing": bool(clear_existing),
            "clear_before_run": bool(clear_before_run),
        }
        if fail_fast_sec is not None:
            params["fail_fast_sec"] = float(fail_fast_sec)
        if max_wait_sec is not None:
            params["max_wait_sec"] = float(max_wait_sec)
        if page_ready_timeout_sec is not None:
            params["page_ready_timeout_sec"] = float(page_ready_timeout_sec)

        res = await self.send_rpc_action_async(client_id, "run_tasks", params)
        ok = bool(res)
        if ok:
            info["status"] = "busy"
            info["current_batch"] = batch_id
            await self._emit_client("updated", info)
        return ok

    async def send_gemini_music_task_to_client_async(
        self,
        client_id: str,
        batch_id: str,
        task_dict: dict[str, Any],
    ) -> bool:
        """Sends top-level `execute_gemini_music_task` matching extension/injects/gemini-music-ui.js."""
        ws, info = self._find_socket(client_id)
        if ws is None or info is None:
            return False
        ok = await self._send_json(ws, {
            "type": "execute_gemini_music_task",
            "batch_id": str(batch_id or ""),
            "task": dict(task_dict or {}),
        })
        if ok:
            info["status"] = "busy"
            info["current_batch"] = str(batch_id or "")
            await self._emit_client("updated", info)
        return ok

    async def send_gemini_music_ack_async(
        self,
        client_id: str,
        request_id: str,
        ok: bool = True,
        data: dict[str, Any] | None = None,
    ) -> bool:
        ws, _info = self._find_socket(client_id)
        if ws is None:
            return False
        return await self._send_json(ws, {
            "type": "gemini_music_task_result_ack",
            "request_id": str(request_id or ""),
            "ok": bool(ok),
            "data": dict(data or {}),
        })

    async def query_all_clients_urls_async(self) -> int:
        sent = 0
        for c in self.get_online_clients():
            cid = str(c.get("client_id") or "")
            if cid and await self.send_rpc_action_async(cid, "get_url", {}):
                sent += 1
        return sent

    async def set_client_instance_name_async(self, client_id: str, name: str) -> bool:
        return bool(await self.send_rpc_action_async(client_id, "set_instance_name", {"instance_name": str(name or "")}))

    async def cruise_activate_client_async(self, client_id: str) -> bool:
        return bool(await self.send_rpc_action_async(client_id, "cruise_activate", {}))

    async def query_all_clients_points_async(self, platform: str | None = None, params: dict[str, Any] | None = None) -> int:
        clients = self.get_online_clients(platform=platform)
        sent = 0
        for c in clients:
            cid = str(c.get("client_id") or "")
            if cid:
                res = await self.send_rpc_action_async(cid, "get_points", params or {})
                if res:
                    sent += 1
        return sent

    async def send_gpt_tasks_to_client_async(
        self,
        client_id: str,
        batch_id: str,
        tasks_data: list[dict[str, Any]],
        settings: dict[str, Any] | None = None,
    ) -> bool:
        ws, info = self._find_socket(client_id)
        if ws is None or info is None:
            return False
        processed = [dict(t) for t in (tasks_data or [])]
        self._grant_payload_paths(processed)
        ok = await self._send_json(ws, {
            "type": "execute_gpt_tasks",
            "batch_id": batch_id,
            "tasks": processed,
            "settings": dict(settings or {}),
        })
        if ok:
            info["status"] = "busy"
            info["current_batch"] = batch_id
            await self._emit_client("updated", info)
        return ok

    async def send_run_tasks_to_client_async(
        self,
        client_id: str,
        batch_id: str,
        tasks_data: list[dict[str, Any]],
        *,
        clear_existing: bool = True,
        clear_before_run: bool = False,
        fail_fast_sec: float | None = None,
        max_wait_sec: float | None = None,
        page_ready_timeout_sec: float | None = None,
    ) -> bool:
        """Sends Flow/Vids tasks via `run_tasks` RPC (attaches hostedStatusHook & ACK in ui.js!)."""
        ws, info = self._find_socket(client_id)
        if ws is None or info is None:
            return False

        def _encode_img(path_str: str) -> str:
            if not path_str:
                return ""
            p = Path(path_str)
            if p.is_file() and p.suffix.lower() in _ALLOWED_IMAGE_EXTS and p.stat().st_size <= 50 * 1024 * 1024:
                mime = f"image/{_ALLOWED_IMAGE_EXTS[p.suffix.lower()]}"
                return f"data:{mime};base64,{base64.b64encode(p.read_bytes()).decode('ascii')}"
            return ""

        self._grant_payload_paths(tasks_data)
        processed: list[dict[str, Any]] = []
        for task in tasks_data:
            tc = dict(task)
            if tc.get("local_image_path") and not tc.get("image_data_url"):
                b64 = await asyncio.to_thread(_encode_img, str(tc["local_image_path"]))
                if b64:
                    tc["image_data_url"] = b64
            if tc.get("end_local_image_path") and not tc.get("end_image_data_url"):
                b64e = await asyncio.to_thread(_encode_img, str(tc["end_local_image_path"]))
                if b64e:
                    tc["end_image_data_url"] = b64e
                    tc["endImageDataUrl"] = b64e
            if tc.get("end_local_image_path") or tc.get("end_image_name"):
                tc["mode"] = "VIDEO_FRAMES"
            processed.append(tc)

        params: dict[str, Any] = {
            "batch_id": batch_id,
            "tasks": processed,
            "clear_existing": bool(clear_existing),
            "clear_before_run": bool(clear_before_run),
        }
        if fail_fast_sec is not None:
            params["fail_fast_sec"] = float(fail_fast_sec)
        if max_wait_sec is not None:
            params["max_wait_sec"] = float(max_wait_sec)
        if page_ready_timeout_sec is not None:
            params["page_ready_timeout_sec"] = float(page_ready_timeout_sec)

        res = await self.send_rpc_action_async(client_id, "run_tasks", params)
        ok = bool(res)
        if ok:
            info["status"] = "busy"
            info["current_batch"] = batch_id
            await self._emit_client("updated", info)
        return ok

    async def send_gemini_music_task_to_client_async(
        self,
        client_id: str,
        batch_id: str,
        task_dict: dict[str, Any],
    ) -> bool:
        """Sends top-level `execute_gemini_music_task` matching extension/injects/gemini-music-ui.js."""
        ws, info = self._find_socket(client_id)
        if ws is None or info is None:
            return False
        ok = await self._send_json(ws, {
            "type": "execute_gemini_music_task",
            "batch_id": str(batch_id or ""),
            "task": dict(task_dict or {}),
        })
        if ok:
            info["status"] = "busy"
            info["current_batch"] = str(batch_id or "")
            await self._emit_client("updated", info)
        return ok

    async def send_gemini_music_ack_async(
        self,
        client_id: str,
        request_id: str,
        ok: bool = True,
        data: dict[str, Any] | None = None,
    ) -> bool:
        ws, _info = self._find_socket(client_id)
        if ws is None:
            return False
        return await self._send_json(ws, {
            "type": "gemini_music_task_result_ack",
            "request_id": str(request_id or ""),
            "ok": bool(ok),
            "data": dict(data or {}),
        })

    async def query_all_clients_urls_async(self) -> int:
        sent = 0
        for c in self.get_online_clients():
            cid = str(c.get("client_id") or "")
            if cid and await self.send_rpc_action_async(cid, "get_url", {}):
                sent += 1
        return sent

    async def set_client_instance_name_async(self, client_id: str, name: str) -> bool:
        return bool(await self.send_rpc_action_async(client_id, "set_instance_name", {"instance_name": str(name or "")}))

    async def cruise_activate_client_async(self, client_id: str) -> bool:
        return bool(await self.send_rpc_action_async(client_id, "cruise_activate", {}))

    def get_online_clients(self, platform: str | None = None) -> list[dict[str, Any]]:
        all_clients = [_public_client_snapshot(info) for info in list(self._clients.values())]
        if not platform:
            return all_clients
        plat = str(platform).strip().lower()
        if plat in ("chatgpt", "gpt"):
            return [c for c in all_clients if _platform_group(c) == "chatgpt"]
        if plat in ("flow", "google"):
            return [c for c in all_clients if _platform_group(c) == "flow"]
        return [c for c in all_clients if _platform_group(c) == plat]

    def get_client(self, client_id: str) -> dict[str, Any] | None:
        _ws, info = self._find_socket(client_id)
        return _public_client_snapshot(info) if info else None
