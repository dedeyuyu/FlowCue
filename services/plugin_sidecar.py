# -*- coding: utf-8 -*-
"""
FlowCue PluginSidecarEngine:
- Independent asyncio WebSocket server (websockets 17.x) running on a daemon thread
  so JSON parsing, heartbeat pings, and large frames never stall the Qt GUI main thread.
- Authenticated loopback-only binary HTTP media server for zero-Base64 image reads
  and streaming MP4 video uploads (with atomic .part -> os.replace).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import hmac
import json
import logging
import os
import sys
import threading
import time
import urllib.parse
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MAX_VIDEO_BYTES = 250 * 1024 * 1024
MIN_DEFAULT_VIDEO_BYTES = 10 * 1024
MIN_MUSE_VIDEO_BYTES = 350 * 1024
STREAM_CHUNK_BYTES = 256 * 1024
MAX_HTTP_CHUNK_SESSIONS = 32
_ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def _is_valid_loopback_host(host_header: str) -> bool:
    raw = str(host_header or "").strip().lower()
    if not raw:
        return False
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            return False
        hostname = raw[: end + 1]
        rest = raw[end + 1 :]
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            return False
        return hostname in _ALLOWED_LOOPBACK_HOSTS
    if ":" in raw:
        hostname, port_part = raw.rsplit(":", 1)
        if not port_part.isdigit():
            return False
    else:
        hostname = raw
    return hostname in _ALLOWED_LOOPBACK_HOSTS


def _is_valid_video_head(head_bytes: bytes, platform: str = "") -> tuple[bool, str]:
    stripped = bytes(head_bytes or b"").lstrip()
    if not stripped:
        return False, "视频头部为空"
    if stripped.startswith((b"<", b"{")):
        return False, "抓取内容为网页或报错文本，非有效视频文件"
    plat = str(platform or "").strip().lower()
    if plat == "muse":
        is_mp4 = len(head_bytes) >= 8 and head_bytes[4:8] == b"ftyp"
        is_webm = len(head_bytes) >= 4 and head_bytes[:4] == b"\x1a\x45\xdf\xa3"
        if not (is_mp4 or is_webm):
            return False, "Muse 视频文件头校验失败（非标准 MP4 ftyp 或 WebM 容器）"
    return True, ""


def _min_video_bytes_for_platform(platform: str = "") -> int:
    return MIN_MUSE_VIDEO_BYTES if str(platform or "").strip().lower() == "muse" else MIN_DEFAULT_VIDEO_BYTES


def _extract_token_from_request(headers, query_params: dict[str, list[str]]) -> str:
    hdr_tok = str(headers.get("X-FlowCue-Token") or "").strip()
    if hdr_tok:
        return hdr_tok
    q_toks = query_params.get("token") or []
    if q_toks:
        return str(q_toks[0] or "").strip()
    return ""


class SidecarSocketProxy:
    """Thread-safe socket-compatible proxy exposed to PluginServer and UI code."""

    def __init__(self, engine: "PluginSidecarEngine", conn: Any, peer_port: int, local_port: int, origin: str):
        self._engine = engine
        self._conn = conn
        self._peer_port = int(peer_port or 0)
        self._local_port = int(local_port or 0)
        self._origin = str(origin or "")
        self._closed = False
        self._close_lock = threading.Lock()
        self._send_queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=256)

    def sendTextMessage(self, text: str) -> None:
        if self._closed:
            return
        self._engine.enqueue_send(self, str(text))

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        self._engine.request_close_proxy(self)

    def abort(self) -> None:
        self.close()

    def _mark_closed(self) -> None:
        with self._close_lock:
            self._closed = True

    def peerPort(self) -> int:
        return self._peer_port

    def localPort(self) -> int:
        return self._local_port

    def origin(self) -> str:
        return self._origin

    def isValid(self) -> bool:
        return not self._closed

    def state(self):
        from PyQt6.QtNetwork import QAbstractSocket
        return (
            QAbstractSocket.SocketState.UnconnectedState
            if self._closed
            else QAbstractSocket.SocketState.ConnectedState
        )


class _MediaHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, handler_cls, engine: "PluginSidecarEngine"):
        self.engine = engine
        super().__init__(server_address, handler_cls)


class _MediaRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # Silence per-request stdout noise in desktop builds
        return

    def _send_json(self, status_code: int, obj: dict[str, Any]) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(int(status_code))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def _authorize(self) -> tuple[bool, dict[str, list[str]]]:
        host_hdr = str(self.headers.get("Host") or "")
        if not _is_valid_loopback_host(host_hdr):
            self._send_json(403, {"success": False, "error": "安全拦截：禁止非本机回环 Host 访问"})
            return False, {}
        parsed = urllib.parse.urlparse(self.path)
        qp = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        expected = self.server.engine.plugin_server.get_media_token()
        provided = _extract_token_from_request(self.headers, qp)
        if not expected or not provided or not hmac.compare_digest(expected, provided):
            self._send_json(403, {"success": False, "error": "安全拦截：无效或缺失的媒体访问令牌"})
            return False, {}
        return True, qp

    def _cors_preflight_headers(self) -> None:
        origin = str(self.headers.get("Origin") or "").strip()
        if origin and self.server.engine.plugin_server._is_allowed_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "X-FlowCue-Token, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def do_OPTIONS(self) -> None:
        host_hdr = str(self.headers.get("Host") or "")
        if not _is_valid_loopback_host(host_hdr):
            self._send_json(403, {"success": False, "error": "Forbidden host"})
            return
        self.send_response(204)
        self._cors_preflight_headers()
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        ok, qp = self._authorize()
        if not ok:
            return
        if parsed.path == "/api/media/health":
            self._send_json(200, {"success": True, "server": "FlowCue"})
            return
        if parsed.path == "/api/media/local_image":
            raw_path = (qp.get("path") or [""])[0]
            ps = self.server.engine.plugin_server
            path_obj, mime, err_msg = ps.validate_local_image_read_target(raw_path)
            if not path_obj:
                status = 403 if "安全拦截" in err_msg else (404 if "不存在" in err_msg else 400)
                self._send_json(status, {"success": False, "error": err_msg})
                return
            try:
                fsize = path_obj.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(fsize))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                with open(path_obj, "rb") as fh:
                    while True:
                        buf = fh.read(STREAM_CHUNK_BYTES)
                        if not buf:
                            break
                        self.wfile.write(buf)
            except OSError as exc:
                try:
                    self._send_json(500, {"success": False, "error": str(exc)})
                except Exception:
                    pass
            return
        self._send_json(404, {"success": False, "error": "Not found"})

    def _read_request_body_chunks(self):
        cl_hdr = self.headers.get("Content-Length")
        if cl_hdr is None:
            return
        try:
            remaining = int(cl_hdr)
        except ValueError:
            raise ValueError("无效的 Content-Length")
        if remaining < 0 or remaining > MAX_VIDEO_BYTES:
            raise ValueError("视频体积超过 250MB 限制")
        while remaining > 0:
            chunk = self.rfile.read(min(STREAM_CHUNK_BYTES, remaining))
            if not chunk:
                raise IOError("请求体提前断开")
            remaining -= len(chunk)
            yield chunk

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        ok, qp = self._authorize()
        if not ok:
            return
        ps = self.server.engine.plugin_server
        if parsed.path == "/api/media/save_video":
            raw_target = (qp.get("target_path") or [""])[0]
            platform = (qp.get("platform") or [""])[0].strip().lower()
            target_path, path_err = ps._validate_desktop_mp4_target_for_server(raw_target)
            if not target_path:
                status = 403 if "安全拦截" in path_err else 400
                self._send_json(status, {"success": False, "error": path_err})
                return
            try:
                cl_val = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_json(400, {"success": False, "error": "无效的 Content-Length"})
                return
            if cl_val <= 0:
                self._send_json(400, {"success": False, "error": "视频内容为空"})
                return
            if cl_val > MAX_VIDEO_BYTES:
                self._send_json(413, {"success": False, "error": "视频体积超过 250MB 限制"})
                return

            tmp_part = None
            try:
                target_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_part = target_path.with_name(f".{target_path.stem}_{uuid.uuid4().hex[:8]}.mp4.part")
                written = 0
                head = bytearray()
                with open(tmp_part, "wb") as fh:
                    for chunk in self._read_request_body_chunks():
                        if len(head) < 64:
                            head.extend(chunk[: 64 - len(head)])
                        fh.write(chunk)
                        written += len(chunk)
                        if written > MAX_VIDEO_BYTES:
                            raise ValueError("视频体积超过 250MB 限制")
                min_bytes = _min_video_bytes_for_platform(platform)
                if written < min_bytes:
                    self._send_json(400, {"success": False, "error": f"视频文件过小 ({written} bytes < {min_bytes} bytes)"})
                    return
                head_ok, head_err = _is_valid_video_head(bytes(head), platform)
                if not head_ok:
                    self._send_json(400, {"success": False, "error": head_err})
                    return
                if target_path.is_symlink():
                    self._send_json(403, {"success": False, "error": "安全拦截：禁止覆盖符号链接目标"})
                    return
                os.replace(str(tmp_part), str(target_path))
                tmp_part = None
                self._send_json(200, {
                    "success": True,
                    "saved_path": str(target_path.resolve()),
                    "size": written,
                })
            except Exception as exc:
                self._send_json(400, {"success": False, "error": str(exc)})
            finally:
                if tmp_part is not None:
                    try:
                        if tmp_part.exists():
                            tmp_part.unlink()
                    except OSError:
                        pass
            return

        if parsed.path == "/api/media/video_chunk":
            phase = (qp.get("phase") or [""])[0].strip().lower()
            upload_id = (qp.get("upload_id") or [""])[0].strip()
            platform = (qp.get("platform") or [""])[0].strip().lower()
            raw_target = (qp.get("target_path") or [""])[0]
            engine = self.server.engine
            if phase == "start":
                target_path, path_err = ps._validate_desktop_mp4_target_for_server(raw_target)
                if not target_path:
                    status = 403 if "安全拦截" in path_err else 400
                    self._send_json(status, {"success": False, "error": path_err})
                    return
                uid, err = engine.start_http_chunk_session(upload_id, target_path, platform)
                if err:
                    self._send_json(400, {"success": False, "error": err})
                else:
                    self._send_json(200, {"success": True, "upload_id": uid})
                return
            if phase == "chunk":
                if not upload_id:
                    self._send_json(400, {"success": False, "error": "缺少 upload_id"})
                    return
                try:
                    received, err = engine.write_http_chunk(upload_id, self._read_request_body_chunks())
                except Exception as exc:
                    engine.abort_http_chunk(upload_id)
                    self._send_json(400, {"success": False, "error": str(exc)})
                    return
                if err:
                    self._send_json(400, {"success": False, "error": err})
                else:
                    self._send_json(200, {"success": True, "upload_id": upload_id, "received": received})
                return
            if phase == "finish":
                if not upload_id:
                    self._send_json(400, {"success": False, "error": "缺少 upload_id"})
                    return
                res = engine.finish_http_chunk(upload_id)
                self._send_json(200 if res.get("success") else 400, res)
                return
            if phase == "abort":
                if upload_id:
                    engine.abort_http_chunk(upload_id)
                self._send_json(200, {"success": True, "upload_id": upload_id})
                return
            self._send_json(400, {"success": False, "error": f"未知分片阶段: {phase}"})
            return

        self._send_json(404, {"success": False, "error": "Not found"})


class PluginSidecarEngine:
    """Owns the daemon asyncio WebSocket server + authenticated loopback HTTP media server."""

    def __init__(self, plugin_server: Any):
        self.plugin_server = plugin_server
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ws_servers: list[Any] = []
        self._proxies: set[SidecarSocketProxy] = set()
        self._proxies_lock = threading.Lock()
        self._ready_evt = threading.Event()
        self._started_any = False
        self._stopping = False
        self._executor: concurrent.futures.ThreadPoolExecutor | None = None
        self._http_server: _MediaHTTPServer | None = None
        self._http_thread: threading.Thread | None = None
        self._http_port = 0
        self._http_chunks_lock = threading.Lock()
        self._http_chunk_uploads: dict[str, dict[str, Any]] = {}
        self._last_loop_beat: float = 0.0
        self._loop_thread_id: int = 0
        self._heartbeat_task: asyncio.Task | None = None

    @property
    def is_running(self) -> bool:
        return bool(self._ws_servers) and self._loop is not None and not self._stopping

    def is_loop_healthy(self, max_stale_sec: float = 15.0) -> bool:
        if self._stopping or not self._ws_servers or self._loop is None or self._loop.is_closed():
            return False
        if self._thread is None or not self._thread.is_alive():
            return False
        if self._last_loop_beat > 0.0 and (time.monotonic() - self._last_loop_beat) > float(max_stale_sec):
            return False
        return True

    def force_close_sockets(self) -> None:
        for srv in list(self._ws_servers):
            try:
                srv.close()
            except Exception:
                pass
            for raw_sock in list(getattr(srv, "sockets", None) or []):
                try:
                    raw_sock.close()
                except Exception:
                    pass

    @property
    def media_http_url(self) -> str:
        if self._http_server is not None and self._http_port > 0:
            return f"http://127.0.0.1:{self._http_port}"
        return ""

    # --- HTTP chunk session management ---
    def start_http_chunk_session(self, upload_id: str, target_path: Path, platform: str) -> tuple[str, str]:
        with self._http_chunks_lock:
            if len(self._http_chunk_uploads) >= MAX_HTTP_CHUNK_SESSIONS:
                return "", "并发视频分片上传会话过多，请稍后重试"
            uid = upload_id or uuid.uuid4().hex[:12]
            if uid in self._http_chunk_uploads:
                return "", "分片上传会话 ID 已存在，已拒绝覆盖"
            try:
                target_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_part = target_path.with_name(f".{target_path.stem}_{uuid.uuid4().hex[:8]}.mp4.part")
                fh = open(tmp_part, "wb")
            except OSError as exc:
                return "", str(exc)
            self._http_chunk_uploads[uid] = {
                "target_path": target_path,
                "tmp_part": tmp_part,
                "fh": fh,
                "written": 0,
                "head": bytearray(),
                "platform": str(platform or "").strip().lower(),
                "lock": threading.Lock(),
            }
            return uid, ""

    def write_http_chunk(self, upload_id: str, chunks_iter) -> tuple[int, str]:
        with self._http_chunks_lock:
            rec = self._http_chunk_uploads.get(upload_id)
        if not rec:
            return 0, "分片上传会话不存在"
        with rec["lock"]:
            if rec.get("closed"):
                return 0, "分片上传会话已关闭"
            for raw_bytes in chunks_iter:
                if not raw_bytes:
                    continue
                if rec["written"] + len(raw_bytes) > MAX_VIDEO_BYTES:
                    raise ValueError("视频体积超过 250MB 限制")
                if len(rec["head"]) < 64:
                    rec["head"].extend(raw_bytes[: 64 - len(rec["head"])])
                rec["fh"].write(raw_bytes)
                rec["written"] += len(raw_bytes)
            return int(rec["written"]), ""

    def finish_http_chunk(self, upload_id: str) -> dict[str, Any]:
        with self._http_chunks_lock:
            rec = self._http_chunk_uploads.pop(upload_id, None)
        if not rec:
            return {"success": False, "upload_id": upload_id, "error": "分片上传会话不存在"}
        with rec["lock"]:
            rec["closed"] = True
            try:
                rec["fh"].close()
            except Exception:
                pass
            tmp_part: Path = rec["tmp_part"]
            target_path: Path = rec["target_path"]
            platform: str = rec["platform"]
            written: int = int(rec["written"])
            head = bytes(rec["head"])
        try:
            min_bytes = _min_video_bytes_for_platform(platform)
            if written < min_bytes:
                return {"success": False, "upload_id": upload_id, "error": f"视频文件过小 ({written} bytes < {min_bytes} bytes)"}
            head_ok, head_err = _is_valid_video_head(head, platform)
            if not head_ok:
                return {"success": False, "upload_id": upload_id, "error": head_err}
            if target_path.is_symlink():
                return {"success": False, "upload_id": upload_id, "error": "安全拦截：目标路径为符号链接，禁止覆盖"}
            os.replace(str(tmp_part), str(target_path))
            return {
                "success": True,
                "upload_id": upload_id,
                "saved_path": str(target_path.resolve()),
                "size": written,
            }
        except OSError as exc:
            return {"success": False, "upload_id": upload_id, "error": str(exc)}
        finally:
            try:
                if tmp_part.exists():
                    tmp_part.unlink()
            except OSError:
                pass

    def abort_http_chunk(self, upload_id: str) -> None:
        with self._http_chunks_lock:
            rec = self._http_chunk_uploads.pop(upload_id, None)
        if not rec:
            return
        with rec["lock"]:
            rec["closed"] = True
            try:
                rec["fh"].close()
            except Exception:
                pass
            try:
                tmp_part = rec.get("tmp_part")
                if tmp_part and os.path.exists(tmp_part):
                    os.remove(tmp_part)
            except OSError:
                pass

    def _cleanup_all_http_chunks(self) -> None:
        with self._http_chunks_lock:
            uids = list(self._http_chunk_uploads.keys())
        for uid in uids:
            self.abort_http_chunk(uid)

    # --- Lifecycle ---
    def start(self, ports: list[int]) -> bool:
        if self.is_running:
            return True
        self._stopping = False
        self._started_any = False
        self._ready_evt.clear()
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=6,
            thread_name_prefix="FlowCue-MediaIO",
        )
        # Start loopback binary HTTP media server first so server_hello has media_http_url immediately
        try:
            self._http_server = _MediaHTTPServer(("127.0.0.1", 0), _MediaRequestHandler, self)
            self._http_port = int(self._http_server.server_address[1])
            self._http_thread = threading.Thread(
                target=self._http_server.serve_forever,
                kwargs={"poll_interval": 0.25},
                daemon=True,
                name="FlowCue-MediaHTTP",
            )
            self._http_thread.start()
            logger.info(f"Binary media HTTP server listening on http://127.0.0.1:{self._http_port}")
        except Exception as exc:
            logger.warning(f"Failed to start loopback binary media HTTP server: {exc}")
            self._http_server = None
            self._http_port = 0

        self._thread = threading.Thread(
            target=self._run_loop,
            args=(list(ports),),
            daemon=True,
            name="FlowCue-PluginSidecar",
        )
        self._thread.start()
        self._ready_evt.wait(timeout=5.0)
        return self._started_any

    def stop(self) -> None:
        self._stopping = True
        self._cleanup_all_http_chunks()
        loop = self._loop
        if loop is not None and loop.is_running():
            fut = asyncio.run_coroutine_threadsafe(self._async_shutdown(), loop)
            try:
                fut.result(timeout=4.0)
            except Exception:
                try:
                    loop.call_soon_threadsafe(loop.stop)
                except Exception:
                    pass
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        self._loop = None
        self._ws_servers.clear()
        with self._proxies_lock:
            for p in list(self._proxies):
                p._mark_closed()
            self._proxies.clear()
        if self._http_server is not None:
            try:
                self._http_server.shutdown()
            except Exception:
                pass
            try:
                self._http_server.server_close()
            except Exception:
                pass
            self._http_server = None
            self._http_port = 0
        if self._http_thread is not None:
            self._http_thread.join(timeout=2.0)
            self._http_thread = None
        if self._executor is not None:
            try:
                self._executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            self._executor = None

    def enqueue_send(self, proxy: SidecarSocketProxy, text: str) -> None:
        loop = self._loop
        if loop is None or loop.is_closed() or proxy._closed:
            return

        def _put():
            if proxy._closed:
                return
            try:
                proxy._send_queue.put_nowait(text)
            except asyncio.QueueFull:
                logger.warning("Sidecar WS send queue full; dropping oldest control frame or closing slow socket")

        if threading.get_ident() == self._loop_thread_id:
            _put()
            return
        try:
            loop.call_soon_threadsafe(_put)
        except RuntimeError:
            pass

    def request_close_proxy(self, proxy: SidecarSocketProxy) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def _signal_close():
            try:
                proxy._send_queue.put_nowait(None)
            except asyncio.QueueFull:
                pass
            try:
                loop.create_task(proxy._conn.close())
            except Exception:
                pass

        try:
            loop.call_soon_threadsafe(_signal_close)
        except RuntimeError:
            pass

    # --- Asyncio core ---
    def _run_loop(self, ports: list[int]) -> None:
        if sys.platform == "win32":
            loop = asyncio.SelectorEventLoop()
        else:
            loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._loop_thread_id = threading.get_ident()
        self._last_loop_beat = time.monotonic()
        try:
            loop.run_until_complete(self._async_serve(ports))
        except Exception as exc:
            logger.error(f"PluginSidecarEngine loop error: {exc}")
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for t in pending:
                    t.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            try:
                loop.close()
            except Exception:
                pass
            self._ready_evt.set()

    async def _async_serve(self, ports: list[int]) -> None:
        import websockets.asyncio.server as ws_server

        bind_targets = [("127.0.0.1", "127.0.0.1"), ("::1", "[::1]")]
        for p in ports:
            for host, label in bind_targets:
                try:
                    srv = await ws_server.serve(
                        self._handle_ws_conn,
                        host,
                        p,
                        backlog=256,
                        max_size=128 * 1024 * 1024,
                        compression=None,
                        open_timeout=8,
                        close_timeout=5,
                        ping_interval=20,
                        ping_timeout=20,
                        process_request=self._process_request,
                    )
                    self._ws_servers.append(srv)
                    self._started_any = True
                    logger.info(f"Sidecar WebSocket server listening on ws://{label}:{p}")
                except Exception as exc:
                    logger.warning(f"Failed to start Sidecar WS server on {label}:{p}: {exc}")

        async def _hb():
            while not self._stopping:
                self._last_loop_beat = time.monotonic()
                await asyncio.sleep(1.5)

        self._heartbeat_task = asyncio.create_task(_hb())
        self._stop_event = asyncio.Event()
        self._ready_evt.set()
        await self._stop_event.wait()

        hb_task = self._heartbeat_task
        self._heartbeat_task = None
        if hb_task is not None and not hb_task.done():
            hb_task.cancel()
            try:
                await hb_task
            except (asyncio.CancelledError, Exception):
                pass

        for srv in list(self._ws_servers):
            try:
                srv.close()
            except Exception:
                pass
        for srv in list(self._ws_servers):
            try:
                await srv.wait_closed()
            except Exception:
                pass
        self._ws_servers.clear()

    async def _async_shutdown(self) -> None:
        with self._proxies_lock:
            proxies = list(self._proxies)
        for p in proxies:
            p._mark_closed()
            try:
                p._send_queue.put_nowait(None)
            except asyncio.QueueFull:
                pass
            try:
                await p._conn.close()
            except Exception:
                pass
        if hasattr(self, "_stop_event"):
            self._stop_event.set()

    async def _process_request(self, connection: Any, request: Any):
        try:
            origin = str(request.headers.get("Origin") or "")
        except Exception:
            origin = ""
        if not self.plugin_server._is_allowed_origin(origin):
            logger.warning(f"🚨 Blocked unauthorized WebSocket connection from untrusted origin: {origin}")
            return connection.respond(HTTPStatus.FORBIDDEN, "Forbidden origin")
        return None

    async def _ws_writer_loop(self, proxy: SidecarSocketProxy) -> None:
        try:
            while True:
                item = await proxy._send_queue.get()
                if item is None:
                    break
                await proxy._conn.send(item)
        except Exception:
            pass

    async def _handle_ws_conn(self, conn: Any) -> None:
        try:
            remote_addr = conn.remote_address
            peer_port = int(remote_addr[1]) if isinstance(remote_addr, tuple) and len(remote_addr) >= 2 else 0
        except Exception:
            peer_port = 0
        try:
            local_addr = conn.local_address
            local_port = int(local_addr[1]) if isinstance(local_addr, tuple) and len(local_addr) >= 2 else 0
        except Exception:
            local_port = 0
        try:
            origin = str(conn.request.headers.get("Origin") or "")
        except Exception:
            origin = ""

        proxy = SidecarSocketProxy(self, conn, peer_port, local_port, origin)
        with self._proxies_lock:
            self._proxies.add(proxy)

        writer_task = asyncio.create_task(self._ws_writer_loop(proxy))
        self.plugin_server._enqueue_sidecar_connected(proxy)

        loop = asyncio.get_running_loop()
        try:
            async for raw_msg in conn:
                if not isinstance(raw_msg, str):
                    continue
                try:
                    msg = json.loads(raw_msg)
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                msg_type = msg.get("type") or msg.get("event") or msg.get("action")
                if msg_type == "ping":
                    proxy.sendTextMessage(json.dumps({"type": "pong", "server": "FlowCue"}))
                    continue
                if msg_type in ("read_local_image", "flow_desktop_download", "flow_video_chunk"):
                    # Background fast-path: zero Qt main thread touch for heavy media IO
                    if self._executor is not None and not self._stopping:
                        loop.run_in_executor(self._executor, self._run_media_fast_path, proxy, msg_type, msg)
                    continue
                self.plugin_server._enqueue_inbound_message(proxy, msg)
        except Exception:
            pass
        finally:
            proxy._mark_closed()
            with self._proxies_lock:
                self._proxies.discard(proxy)
            try:
                proxy._send_queue.put_nowait(None)
            except asyncio.QueueFull:
                pass
            writer_task.cancel()
            try:
                await writer_task
            except Exception:
                pass
            self.plugin_server._enqueue_sidecar_disconnected(proxy)

    def _run_media_fast_path(self, proxy: SidecarSocketProxy, msg_type: str, msg: dict[str, Any]) -> None:
        try:
            ps = self.plugin_server
            if msg_type == "read_local_image":
                resp = ps.handle_read_local_image_dict(msg)
                proxy.sendTextMessage(json.dumps(resp, ensure_ascii=False))
            elif msg_type == "flow_desktop_download":
                resp = ps.handle_flow_desktop_download_sync(msg)
                proxy.sendTextMessage(json.dumps(resp, ensure_ascii=False))
            elif msg_type == "flow_video_chunk":
                resp = ps.handle_flow_video_chunk_dict(proxy, msg)
                proxy.sendTextMessage(json.dumps(resp, ensure_ascii=False))
        except Exception as exc:
            logger.warning(f"Sidecar media fast-path error ({msg_type}): {exc}")
