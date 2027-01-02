# -*- coding: utf-8 -*-
import json
import logging
import secrets
from collections import OrderedDict, deque
from PyQt6.QtCore import QObject, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtNetwork import QAbstractSocket

logger = logging.getLogger(__name__)

import threading as _threading
_PROFILE_SEM = _threading.Semaphore(4)  # 同时最多 4 个进程信息查询（netstat / PowerShell）

from urllib.parse import urlparse as _urlparse

_TASK_GEN_EXACT_HOSTS = {
    "flow.google.com",
    "labs.google",
    "runninghub.ai",
    "www.runninghub.ai",
    "chatgpt.com",
    "gemini.google.com",
    "colab.research.google.com",
    "app.pixverse.ai",
    "pixverse.ai",
    "www.dola.com",
    "dola.com",
    "muse.ai",
}
_TASK_GEN_SUFFIX_HOSTS = (
    ".flow.google.com",
    ".labs.google",
    ".runninghub.ai",
    ".chatgpt.com",
    ".gemini.google.com",
    ".colab.research.google.com",
    ".pixverse.ai",
    ".dola.com",
    ".muse.ai",
)


def is_task_generation_url(raw_url: str) -> bool:
    """判定 URL 是否明确停留在受支持的生成任务页面（严格排除 Google Sheets / Docs / Slides 等办公网页）。"""
    s = str(raw_url or "").strip()
    if not s:
        return False
    try:
        u = _urlparse(s)
    except Exception:
        return False
    if u.scheme.lower() not in ("http", "https"):
        return False
    host = (u.hostname or "").strip().lower()
    path = (u.path or "").strip().lower()
    if not host:
        return False
    if host == "docs.google.com":
        return path.startswith("/videos")
    if host in _TASK_GEN_EXACT_HOSTS:
        return True
    return any(host.endswith(suf) for suf in _TASK_GEN_SUFFIX_HOSTS)


class PluginServer(QObject):
    """
    WebSocket server for managing multi-browser extension connections and real-time task dispatching.
    Backed by PluginSidecarEngine (daemon asyncio WS + loopback binary HTTP media server).
    """
    # Signals
    client_connected_signal = pyqtSignal(dict)       # Emitted when worker sends 'online' or connects
    client_disconnected_signal = pyqtSignal(str)     # Emitted when worker disconnects (client_id)
    client_updated_signal = pyqtSignal(dict)          # Emitted when worker status or points update
    report_received_signal = pyqtSignal(dict)         # Emitted when worker completes batch and sends report
    rpc_response_signal = pyqtSignal(dict)            # Emitted when worker responds to JSON-RPC action
    alarm_detected_signal = pyqtSignal(dict)          # Emitted when worker encounters Google security/risk limits
    hosted_event_signal = pyqtSignal(dict)            # 全局托管模式：插件推送的任务状态/批次完成事件
    _ws_send_reply_signal = pyqtSignal(object, str)   # 内部信号：后台下载线程安全回到主线程发送 WS 回复
    _profile_fetched_signal = pyqtSignal(str)         # 内部信号：后台线程获取到 browser_pid 后回主线程归位工位
    _inbound_ready_signal = pyqtSignal()              # 内部信号：Sidecar 线程合批投递控制消息到 Qt 主线程

    def __init__(self, port=18188, parent=None):
        super().__init__(parent)
        self.port = port
        self.ports = [port, 8000, 8765] if port not in (8000, 8765) else [8000, 8765, 18188]
        self.servers = []
        self._sidecar_engine = None
        self.clients = {}  # socket -> dict info: {client_id, name, remaining_points, status, socket}
        self.client_id_counter = 1
        self._chunks_lock = _threading.RLock()
        self._flow_chunk_uploads = {}  # upload_id -> {socket, target_path, tmp_part, fh, written, head, platform}
        self._paths_lock = _threading.RLock()
        self._allowed_roots_provider = None
        self._cached_allowed_roots = (False, [], [])
        self._media_token = secrets.token_urlsafe(32)
        self._browser_model = None
        self._granted_read_paths = set()
        self._granted_write_paths = set()
        self._inbound_lock = _threading.Lock()
        self._inbound_queue = deque()
        self._inbound_drain_scheduled = False
        self._last_prune_ts = 0.0
        self._last_os_activate_ts = 0.0
        self._last_os_activate_cid = ""
        self._dock_heal_attempts: dict[str, int] = {}
        self._img_b64_cache = OrderedDict()  # (norm_path, mtime_ns, size) -> data_url (max 32, <=10MB each)
        self._ws_send_reply_signal.connect(self._on_ws_send_reply, Qt.ConnectionType.QueuedConnection)
        self._profile_fetched_signal.connect(self._on_client_profile_fetched, Qt.ConnectionType.QueuedConnection)
        self._inbound_ready_signal.connect(self._drain_inbound_queue, Qt.ConnectionType.QueuedConnection)
        # 轻量级 6 秒工位分格/缩放自愈巡检（纯内存对比 + 非阻塞 RPC，零 Win32 主线程阻塞）
        self._dock_self_heal_timer = QTimer(self)
        self._dock_self_heal_timer.setInterval(6000)
        self._dock_self_heal_timer.timeout.connect(self._on_dock_self_heal_tick)
        self._dock_self_heal_timer.start()

    def get_media_token(self) -> str:
        return self._media_token

    def get_media_http_url(self) -> str:
        eng = self._sidecar_engine
        return eng.media_http_url if eng is not None else ""

    def _build_server_hello(self, client_id: str) -> dict:
        media_url = self.get_media_http_url()
        payload = {
            "type": "server_hello",
            "server": "FlowCue",
            "client_id": client_id,
            "caps": {
                "gpt_result_ack": True,
                "binary_media_http": bool(media_url),
            },
        }
        if media_url:
            payload["media_http_url"] = media_url
            payload["media_token"] = self._media_token
        return payload

    def set_browser_model(self, model):
        """注册 BrowserManagerModel，用于将在线插件客户端准确映射回 profile_id 并绑定固定工位。"""
        self._browser_model = model

    def _refresh_allowed_roots_cache(self) -> tuple[bool, list, list]:
        """仅在 Qt 主线程刷新目录白名单缓存，避免 Sidecar/HTTP 工作线程直接回调 Qt 模型。"""
        provider = self._allowed_roots_provider
        if not callable(provider):
            res_tuple = (False, [], [])
        else:
            try:
                res = provider()
                if isinstance(res, dict):
                    res_tuple = (True, list(res.get("read_roots") or []), list(res.get("write_roots") or []))
                else:
                    roots = list(res or [])
                    res_tuple = (True, roots, roots)
            except Exception as exc:
                logger.warning(f"获取允许访问的目录白名单失败: {exc}")
                res_tuple = (True, [], [])
        with self._paths_lock:
            self._cached_allowed_roots = res_tuple
        return res_tuple

    def set_allowed_roots_provider(self, provider_fn):
        """注册允许本地读图与桌面直存视频的目录白名单提供函数（返回 dict{read_roots, write_roots} 或根目录列表）。"""
        self._allowed_roots_provider = provider_fn if callable(provider_fn) else None
        if QThread.currentThread() == self.thread():
            self._refresh_allowed_roots_cache()

    @staticmethod
    def _norm_resolved_path(raw_path, *, is_write_target: bool = False) -> str:
        import os
        from pathlib import Path
        s = str(raw_path or "").strip()
        if not s:
            return ""
        try:
            p = Path(s)
            if is_write_target:
                # 新视频目标文件可能尚未存在：解析父目录真实路径防中间符号链接逃逸，再拼文件名
                resolved = p.parent.resolve() / p.name
            else:
                resolved = p.resolve()
            return os.path.normcase(str(resolved))
        except Exception:
            return os.path.normcase(s)

    @classmethod
    def _is_path_under_roots(cls, target_path, roots, *, is_write_target: bool = False) -> bool:
        import os
        from pathlib import Path
        target_norm = cls._norm_resolved_path(target_path, is_write_target=is_write_target)
        if not target_norm:
            return False
        for r in (roots or []):
            rs = str(r or "").strip()
            if not rs:
                continue
            try:
                root_norm = os.path.normcase(str(Path(rs).resolve()))
            except Exception:
                continue
            if not root_norm:
                continue
            try:
                if os.path.commonpath([target_norm, root_norm]) == root_norm:
                    return True
            except ValueError:
                # Windows 不同盘符（例如 C:\ 与 D:\）commonpath 会抛 ValueError，属于不匹配
                continue
        return False

    def _query_allowed_roots(self) -> tuple[bool, list, list]:
        """返回 (enforced, read_roots, write_roots)。后台线程严格读取主线程缓存，绝不跨线程访问 Qt 对象。"""
        if QThread.currentThread() == self.thread() and callable(self._allowed_roots_provider):
            return self._refresh_allowed_roots_cache()
        with self._paths_lock:
            enforced, r_roots, w_roots = self._cached_allowed_roots
            return bool(enforced), list(r_roots), list(w_roots)

    def _grant_read_path(self, raw_path: str):
        norm = self._norm_resolved_path(raw_path, is_write_target=False)
        if norm:
            with self._paths_lock:
                if len(self._granted_read_paths) > 4096:
                    self._granted_read_paths.clear()
                self._granted_read_paths.add(norm)

    def _grant_write_path(self, raw_path: str):
        norm = self._norm_resolved_path(raw_path, is_write_target=True)
        if norm:
            with self._paths_lock:
                if len(self._granted_write_paths) > 2048:
                    self._granted_write_paths.clear()
                self._granted_write_paths.add(norm)

    def _grant_paths_from_payload(self, obj):
        """将 FlowCue 桌面端主动下发给插件的本地素材图与目标视频路径记入会话精确授权表。"""
        if not obj:
            return
        if isinstance(obj, list):
            for item in obj:
                if isinstance(item, (dict, list)):
                    self._grant_paths_from_payload(item)
            return
        if not isinstance(obj, dict):
            return
        for key in ("local_image_path", "end_local_image_path", "image_path", "path"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                self._grant_read_path(val)
        for key in ("paths", "upload_files", "files", "ref_images", "reference_image_paths", "reference_images", "images"):
            vals = obj.get(key)
            if isinstance(vals, list):
                for item in vals:
                    if isinstance(item, str) and item.strip():
                        self._grant_read_path(item)
                    elif isinstance(item, (dict, list)):
                        self._grant_paths_from_payload(item)
        for key in ("tasks",):
            vals = obj.get(key)
            if isinstance(vals, list):
                self._grant_paths_from_payload(vals)
        for key in ("target_video_path", "target_path", "download_path"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                if key == "download_path" and not val.strip().lower().endswith(".mp4"):
                    continue
                self._grant_write_path(val)

    def _is_allowed_local_read(self, target_path) -> bool:
        enforced, read_roots, _ = self._query_allowed_roots()
        if not enforced:
            return True
        norm = self._norm_resolved_path(target_path, is_write_target=False)
        if norm:
            with self._paths_lock:
                if norm in self._granted_read_paths:
                    return True
        return self._is_path_under_roots(target_path, read_roots, is_write_target=False)

    def _is_allowed_local_write(self, target_path) -> bool:
        enforced, _, write_roots = self._query_allowed_roots()
        if not enforced:
            return True
        norm = self._norm_resolved_path(target_path, is_write_target=True)
        if norm:
            with self._paths_lock:
                if norm in self._granted_write_paths:
                    return True
        return self._is_path_under_roots(target_path, write_roots, is_write_target=True)

    def validate_local_image_read_target(self, raw_path: str):
        """线程安全校验本地图片读取目标；返回 (Path|None, mime_str, error_str)。"""
        from pathlib import Path
        s = str(raw_path or "").strip()
        allowed_exts = {".jpg": "jpeg", ".jpeg": "jpeg", ".png": "png", ".webp": "webp", ".bmp": "bmp"}
        if not s or self._is_unc_or_device_path(s):
            return None, "", "安全拦截：禁止读取网络共享 (UNC) 或非法设备路径"
        p = Path(s)
        ext_key = p.suffix.lower()
        if not p.is_absolute() or ".." in p.parts:
            return None, "", "本地图片路径必须是无目录穿越的绝对路径"
        if ext_key not in allowed_exts:
            return None, "", "仅支持读取本地图片文件 (.jpg/.jpeg/.png/.webp/.bmp)"
        try:
            if p.is_symlink():
                return None, "", "安全拦截：禁止读取符号链接文件"
        except OSError as exc:
            return None, "", str(exc)
        if not self._is_allowed_local_read(p):
            return None, "", "安全拦截：目标图片不在 FlowCue 已授权的工作区或项目目录内"
        if not p.is_file():
            return None, "", f"本地图片文件不存在: {s}"
        try:
            if p.stat().st_size > 50 * 1024 * 1024:
                return None, "", "图片体积超过 50MB 限制"
        except OSError as exc:
            return None, "", str(exc)
        return p, f"image/{allowed_exts[ext_key]}", ""

    def handle_read_local_image_dict(self, msg: dict) -> dict:
        """线程安全执行 read_local_image 并返回响应 dict（供 Sidecar 快速通道与单元测试共用）。"""
        import base64
        req_id = str(msg.get("request_id") or "")
        raw_path = str(msg.get("path") or (msg.get("params") or {}).get("path") or "").strip()
        resp_payload = {"action": "read_local_image_response", "request_id": req_id, "success": False}
        try:
            p, mime, err_msg = self.validate_local_image_read_target(raw_path)
            if not p:
                resp_payload["error"] = err_msg
                return resp_payload
            with open(p, "rb") as f:
                b64_str = base64.b64encode(f.read()).decode("utf-8")
            resp_payload["success"] = True
            resp_payload["name"] = p.name
            resp_payload["data_url"] = f"data:{mime};base64,{b64_str}"
        except Exception as img_err:
            resp_payload["error"] = str(img_err)
        return resp_payload

    def handle_flow_desktop_download_sync(self, msg: dict) -> dict:
        """线程安全执行 flow_desktop_download 并返回响应 dict。"""
        req_id = str(msg.get("request_id") or "")
        raw_url = str(msg.get("url") or "").strip()
        raw_target = str(msg.get("target_path") or "").strip()
        if not self._is_allowed_flow_video_url(raw_url):
            return {
                "action": "flow_desktop_download_response",
                "request_id": req_id,
                "success": False,
                "need_browser_fetch": False,
                "error": "下载链接不在受信任的 Google Flow/Vids 域名白名单内",
            }
        target_path, path_err = self._validate_desktop_mp4_target_for_server(raw_target)
        if not target_path:
            return {
                "action": "flow_desktop_download_response",
                "request_id": req_id,
                "success": False,
                "need_browser_fetch": False,
                "error": path_err,
            }
        ok, info_or_err, need_bf, size_b = self._download_flow_url_to_path(raw_url, target_path)
        return {
            "action": "flow_desktop_download_response",
            "request_id": req_id,
            "success": bool(ok),
            "saved_path": info_or_err if ok else "",
            "size": size_b,
            "need_browser_fetch": bool(need_bf) if not ok else False,
            "error": "" if ok else info_or_err,
        }

    def handle_flow_video_chunk_dict(self, socket, msg: dict) -> dict:
        """线程安全执行 WS flow_video_chunk 分片上传并返回响应 dict。"""
        import base64
        import os
        import uuid
        req_id = str(msg.get("request_id") or "")
        phase = str(msg.get("phase") or "").strip().lower()
        upload_id = str(msg.get("upload_id") or "").strip()
        platform = str(msg.get("platform") or "").strip().lower()
        resp = {"action": "flow_video_chunk_response", "request_id": req_id, "upload_id": upload_id, "success": False}
        try:
            if phase == "start":
                with self._chunks_lock:
                    if len(self._flow_chunk_uploads) >= 32:
                        resp["error"] = "并发视频分片上传会话过多，请稍后重试"
                    elif sum(1 for r in self._flow_chunk_uploads.values() if r.get("socket") is socket) >= 8:
                        resp["error"] = "当前连接分片上传会话已达上限"
                    else:
                        if not upload_id:
                            upload_id = uuid.uuid4().hex[:12]
                            resp["upload_id"] = upload_id
                        if upload_id in self._flow_chunk_uploads:
                            resp["error"] = "分片上传会话 ID 已存在，已拒绝覆盖"
                        else:
                            target_path, path_err = self._validate_desktop_mp4_target_for_server(msg.get("target_path") or "")
                            if not target_path:
                                resp["error"] = path_err
                            else:
                                target_path.parent.mkdir(parents=True, exist_ok=True)
                                tmp_part = target_path.with_name(f".{target_path.stem}_{uuid.uuid4().hex[:8]}.mp4.part")
                                fh = open(tmp_part, "wb")
                                self._flow_chunk_uploads[upload_id] = {
                                    "socket": socket,
                                    "target_path": target_path,
                                    "tmp_part": tmp_part,
                                    "fh": fh,
                                    "written": 0,
                                    "head": bytearray(),
                                    "platform": platform,
                                }
                                resp["success"] = True
            elif phase == "chunk":
                with self._chunks_lock:
                    rec = self._flow_chunk_uploads.get(upload_id)
                if not rec or rec.get("socket") is not socket:
                    resp["error"] = "分片上传会话不存在"
                else:
                    b64_data = str(msg.get("data") or "")
                    raw_bytes = base64.b64decode(b64_data) if b64_data else b""
                    with self._chunks_lock:
                        if rec["written"] + len(raw_bytes) > 250 * 1024 * 1024:
                            raise ValueError("视频体积超过 250MB 限制")
                        if len(rec["head"]) < 64 and raw_bytes:
                            rec["head"].extend(raw_bytes[: 64 - len(rec["head"])])
                        rec["fh"].write(raw_bytes)
                        rec["written"] += len(raw_bytes)
                        resp["received"] = rec["written"]
                    resp["success"] = True
            elif phase == "finish":
                with self._chunks_lock:
                    rec = self._flow_chunk_uploads.get(upload_id)
                    if not rec or rec.get("socket") is not socket:
                        resp["error"] = "分片上传会话不存在"
                        return resp
                    self._flow_chunk_uploads.pop(upload_id, None)
                try:
                    rec["fh"].close()
                except Exception:
                    pass
                stripped_head = bytes(rec["head"]).lstrip()
                rec_plat = rec.get("platform")
                min_bytes = (
                    350 * 1024 if rec_plat == "muse"
                    else (100 * 1024 if rec_plat == "gemini" else 10 * 1024)
                )
                if rec["written"] < min_bytes:
                    try:
                        os.remove(rec["tmp_part"])
                    except OSError:
                        pass
                    resp["error"] = f"视频文件过小 ({rec['written']} bytes)"
                elif stripped_head.startswith((b"<", b"{")):
                    try:
                        os.remove(rec["tmp_part"])
                    except OSError:
                        pass
                    resp["error"] = "抓取内容为网页或报错文本，非有效 MP4 视频"
                elif rec["target_path"].is_symlink():
                    try:
                        os.remove(rec["tmp_part"])
                    except OSError:
                        pass
                    resp["error"] = "安全拦截：目标路径为符号链接，禁止覆盖"
                else:
                    os.replace(str(rec["tmp_part"]), str(rec["target_path"]))
                    resp["success"] = True
                    resp["saved_path"] = str(rec["target_path"].resolve())
                    resp["size"] = rec["written"]
            elif phase == "abort":
                with self._chunks_lock:
                    existing = self._flow_chunk_uploads.get(upload_id)
                    if existing and existing.get("socket") is not socket:
                        resp["error"] = "无权中止其他连接的分片上传会话"
                        return resp
                    rec = self._flow_chunk_uploads.pop(upload_id, None)
                if rec:
                    try:
                        rec["fh"].close()
                    except Exception:
                        pass
                    try:
                        if os.path.exists(rec["tmp_part"]):
                            os.remove(rec["tmp_part"])
                    except OSError:
                        pass
                resp["success"] = True
            else:
                resp["error"] = f"未知分片阶段: {phase}"
        except Exception as chunk_err:
            resp["error"] = str(chunk_err)
            with self._chunks_lock:
                rec = self._flow_chunk_uploads.pop(upload_id, None)
            if rec:
                try:
                    rec["fh"].close()
                except Exception:
                    pass
                try:
                    if os.path.exists(rec["tmp_part"]):
                        os.remove(rec["tmp_part"])
                except OSError:
                    pass
        return resp

    def _enqueue_sidecar_connected(self, proxy):
        with self._inbound_lock:
            self._inbound_queue.append(("connected", proxy, None))
            need_emit = not self._inbound_drain_scheduled
            if need_emit:
                self._inbound_drain_scheduled = True
        if need_emit:
            self._inbound_ready_signal.emit()

    def _enqueue_sidecar_disconnected(self, proxy):
        with self._inbound_lock:
            self._inbound_queue.append(("disconnected", proxy, None))
            need_emit = not self._inbound_drain_scheduled
            if need_emit:
                self._inbound_drain_scheduled = True
        if need_emit:
            self._inbound_ready_signal.emit()

    def _enqueue_inbound_message(self, proxy, msg_dict: dict):
        with self._inbound_lock:
            self._inbound_queue.append(("message", proxy, msg_dict))
            need_emit = not self._inbound_drain_scheduled
            if need_emit:
                self._inbound_drain_scheduled = True
        if need_emit:
            self._inbound_ready_signal.emit()

    def _drain_inbound_queue(self):
        # Single-pass coalesced drain on Qt main thread (cap 64 msgs per tick to keep GUI responsive)
        batch = []
        with self._inbound_lock:
            while self._inbound_queue and len(batch) < 64:
                batch.append(self._inbound_queue.popleft())
            if self._inbound_queue:
                self._inbound_drain_scheduled = True
                QTimer.singleShot(0, self._drain_inbound_queue)
            else:
                self._inbound_drain_scheduled = False
        for kind, sock, payload in batch:
            try:
                if kind == "connected":
                    self._register_connected_socket(sock)
                elif kind == "disconnected":
                    self.on_client_disconnected(sock)
                elif kind == "message":
                    self._handle_parsed_message(sock, payload)
            except Exception as exc:
                logger.warning(f"Inbound queue dispatch error ({kind}): {exc}")

    def _validate_desktop_mp4_target_for_server(self, raw_path: str):
        p, err = self._validate_desktop_mp4_target(raw_path)
        if not p:
            return None, err
        if not self._is_allowed_local_write(p):
            return None, "安全拦截：目标保存路径不在 FlowCue 已授权的工作区或项目目录内"
        return p, ""

    def _on_ws_send_reply(self, socket, payload_str: str):
        try:
            if socket is not None:
                socket.sendTextMessage(payload_str)
        except Exception:
            pass

    def _cleanup_flow_chunk_uploads(self, socket=None):
        import os
        with self._chunks_lock:
            targets = [
                (uid, self._flow_chunk_uploads.pop(uid, None))
                for uid, rec in list(self._flow_chunk_uploads.items())
                if socket is None or rec.get("socket") is socket
            ]
        for _uid, rec in targets:
            if not rec:
                continue
            try:
                fh = rec.get("fh")
                if fh:
                    fh.close()
            except Exception:
                pass
            try:
                tmp_p = rec.get("tmp_part")
                if tmp_p and os.path.exists(tmp_p):
                    os.remove(tmp_p)
            except Exception:
                pass

    @staticmethod
    def _is_allowed_flow_video_url(raw_url: str) -> bool:
        import urllib.parse
        try:
            u = urllib.parse.urlparse(str(raw_url or "").strip())
            if u.scheme.lower() != "https":
                return False
            host = (u.hostname or "").lower()
            return bool(
                host in ("flow-content.google", "flow.google.com", "labs.google", "docs.google.com", "storage.googleapis.com", "gemini.google.com")
                or host.endswith(".flow.google.com")
                or host.endswith(".labs.google")
                or host.endswith(".gemini.google.com")
                or host.endswith(".googlevideo.com")
                or host.endswith(".googleusercontent.com")
                or host.endswith(".usercontent.google.com")
            )
        except Exception:
            return False

    @staticmethod
    def _is_unc_or_device_path(raw_path: str) -> bool:
        s = str(raw_path or "").strip()
        if not s or "\x00" in s or "\r" in s or "\n" in s:
            return True
        if s.startswith(("\\\\", "//")):
            return True
        return False

    @staticmethod
    def _validate_desktop_mp4_target(raw_path: str):
        from pathlib import Path
        s = str(raw_path or "").strip()
        if not s:
            return None, "目标保存路径为空"
        if PluginServer._is_unc_or_device_path(s):
            return None, "安全拦截：禁止写入网络共享 (UNC) 或设备路径"
        p = Path(s)
        if not p.is_absolute():
            return None, f"目标保存路径必须是绝对路径: {s}"
        if ".." in p.parts:
            return None, "目标保存路径包含非法目录穿越 (..)"
        if p.suffix.lower() != ".mp4":
            return None, "仅允许保存 .mp4 视频文件"
        try:
            if p.is_symlink():
                return None, "安全拦截：禁止覆盖符号链接目标"
        except OSError:
            pass
        return p, ""

    @staticmethod
    def _download_flow_url_to_path(raw_url: str, target_path) -> tuple[bool, str, bool, int]:
        """Streams a Flow/Vids video URL directly to target_path.
        Returns (ok, saved_path_or_err, need_browser_fetch, bytes_written).
        """
        import os
        import uuid
        import urllib.parse
        import requests
        from pathlib import Path

        target_path = Path(target_path)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_part = target_path.with_name(f".{target_path.stem}_{uuid.uuid4().hex[:8]}.mp4.part")
        headers = {
            "Referer": "https://flow.google.com/",
            "Origin": "https://flow.google.com",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
        }
        try:
            with requests.Session() as sess:
                current_url = raw_url
                resp = None
                for _ in range(6):
                    if not PluginServer._is_allowed_flow_video_url(current_url):
                        return False, f"下载重定向到了非受信任域名: {current_url[:80]}", False, 0
                    r_hop = sess.get(
                        current_url,
                        stream=True,
                        timeout=(15, 75),
                        headers=headers,
                        allow_redirects=False,
                    )
                    if r_hop.status_code in (301, 302, 303, 307, 308):
                        loc = (r_hop.headers.get("Location") or "").strip()
                        r_hop.close()
                        if not loc:
                            return False, "下载重定向缺少 Location 响应头", True, 0
                        current_url = urllib.parse.urljoin(current_url, loc)
                        continue
                    resp = r_hop
                    break
                if resp is None:
                    return False, "下载重定向次数过多", True, 0
                with resp:
                    if resp.status_code >= 400:
                        return False, f"HTTP {resp.status_code}", True, 0
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if any(ctype.startswith(p) for p in ("text/", "application/xml", "application/json", "application/xhtml")):
                        return False, f"非视频响应类型 ({ctype})", True, 0
                    written = 0
                    head = bytearray()
                    with open(tmp_part, "wb") as fh:
                        for chunk in resp.iter_content(chunk_size=128 * 1024):
                            if not chunk:
                                continue
                            if len(head) < 64:
                                head.extend(chunk[: 64 - len(head)])
                                stripped = bytes(head).lstrip()
                                if stripped.startswith((b"<", b"{")):
                                    return False, "响应内容为网页或接口报错，需走浏览器登录态抓取", True, 0
                            fh.write(chunk)
                            written += len(chunk)
                            if written > 250 * 1024 * 1024:
                                return False, "视频体积超过 250MB 限制", False, written
            if written < 10 * 1024:
                return False, f"下载文件过小 ({written} bytes)", True, written
            os.replace(str(tmp_part), str(target_path))
            return True, str(target_path.resolve()), False, written
        except Exception as exc:
            return False, str(exc), True, 0
        finally:
            try:
                if tmp_part.exists():
                    tmp_part.unlink()
            except OSError:
                pass

    def start(self):
        """Starts the daemon asyncio WebSocket server + authenticated loopback binary HTTP media server."""
        if self._sidecar_engine is not None and self._sidecar_engine.is_running:
            return True
        self._refresh_allowed_roots_cache()
        from services.plugin_sidecar import PluginSidecarEngine
        self._sidecar_engine = PluginSidecarEngine(self)
        started_any = self._sidecar_engine.start(self.ports)
        if started_any:
            self.servers = [self._sidecar_engine]
        else:
            try:
                self._sidecar_engine.stop()
            except Exception:
                pass
            self._sidecar_engine = None
            self.servers.clear()
        return started_any

    def is_running(self):
        """True when the WebSocket servers are listening (i.e. 「开始识别」 is on)."""
        return bool(self._sidecar_engine is not None and self._sidecar_engine.is_running) or bool(self.servers)

    def stop(self):
        """Stops all WebSocket servers and the loopback binary HTTP media server."""
        self._cleanup_flow_chunk_uploads(None)
        with self._inbound_lock:
            self._inbound_queue.clear()
            self._inbound_drain_scheduled = False
        for socket in list(self.clients.keys()):
            try:
                if hasattr(socket, "disconnected"):
                    socket.disconnected.disconnect()
            except Exception:
                pass
            try:
                socket.close()
            except Exception:
                pass
        dropped = [info.get("client_id", "") for info in self.clients.values()]
        self.clients.clear()
        for cid in dropped:
            try:
                self.client_disconnected_signal.emit(cid)
            except Exception:
                pass

        eng = self._sidecar_engine
        self._sidecar_engine = None
        if eng is not None:
            try:
                eng.stop()
            except Exception:
                pass
        for s in self.servers:
            if s is eng:
                continue
            try:
                s.close()
            except Exception:
                pass
        self.servers.clear()
        logger.info("All WebSocket servers and media sidecar stopped.")

    def _is_allowed_origin(self, origin):
        """Verifies if the incoming WebSocket connection Origin is authorized to prevent CSWSH."""
        if not origin:
            return True  # Native desktop / Service Worker / test clients may omit Origin
        import urllib.parse
        try:
            parsed = urllib.parse.urlparse(origin)
            scheme = (parsed.scheme or "").lower()
            host = (parsed.hostname or "").lower()
            if (
                origin.startswith(("chrome-extension://", "edge-extension://", "moz-extension://", "extension://"))
                or scheme.endswith("-extension")
            ):
                return True
            if scheme != "https":
                return False
            allowed_https_hosts = {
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
            if (
                host in allowed_https_hosts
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
        except Exception as e:
            logger.warning(f"Error parsing origin {origin}: {e}")
        return False

    def _register_connected_socket(self, socket):
        """Registers a newly connected SidecarSocketProxy or QWebSocket on the Qt main thread."""
        origin = ""
        try:
            origin = socket.origin()
        except Exception:
            origin = ""
        if not self._is_allowed_origin(origin):
            logger.warning(f"🚨 Blocked unauthorized WebSocket connection from untrusted origin: {origin}")
            try:
                socket.abort()
            except Exception:
                pass
            return

        try:
            logger.info(f"🔌 收到插件连接: origin={origin or '(无)'}, peerPort={socket.peerPort()}, 本地端口={socket.localPort()}")
        except Exception:
            pass

        temp_id = f"Worker_{self.client_id_counter}"
        self.client_id_counter += 1

        client_info = {
            "client_id": temp_id,
            "email": "",
            "name": f"浏览器 ({temp_id})",
            "remaining_points": 0,
            "points_known": False,
            "points_updated_at": None,
            "status": "low_points",
            "socket": socket,
            "current_batch": None,
            "profile": ""  # will be filled later
        }

        self.clients[socket] = client_info

        # Read peerPort on main thread before spawning worker thread
        try:
            peer_port = socket.peerPort()
        except Exception:
            peer_port = 0

        import threading
        def fetch_profile(port_val=peer_port):
            try:
                if not port_val:
                    return
                from services.browser_closer import get_browser_info_by_port
                with _PROFILE_SEM:
                    binfo = get_browser_info_by_port(port_val)
                client_info["profile"] = binfo.get("profile", "")
                client_info["profile_dir"] = binfo.get("profile_dir", "")
                client_info["browser_pid"] = binfo.get("main_pid")
                client_info["browser_exe"] = binfo.get("exe", "")
                client_info["user_data_dir"] = binfo.get("user_data_dir", "")
                if socket in self.clients:
                    self.client_updated_signal.emit(client_info)
                    cid_now = str(client_info.get("client_id") or "")
                    if cid_now:
                        self._profile_fetched_signal.emit(cid_now)
            except Exception as e:
                logger.error(f"Failed to fetch profile: {e}")
        threading.Thread(target=fetch_profile, daemon=True).start()

        # Immediately send server_hello so extension can verify it reached FlowCue and learn media_http_url + token
        try:
            socket.sendTextMessage(json.dumps(self._build_server_hello(temp_id)))
        except Exception:
            pass

        self.client_connected_signal.emit(client_info)

    def on_new_connection_from_server(self, server):
        """Legacy QWebSocketServer entry point retained for compatibility."""
        if not server:
            return
        socket = server.nextPendingConnection()
        if not socket:
            return
        socket.textMessageReceived.connect(lambda msg, s=socket: self.on_message_received(s, msg))
        socket.disconnected.connect(lambda s=socket: self.on_client_disconnected(s))
        self._register_connected_socket(socket)

    @staticmethod
    def _platform_group(info_or_platform) -> str:
        """Maps client info or platform string to 'pixverse', 'dola', 'runninghub', 'chatgpt', 'colab', 'gemini', or 'flow'."""
        if isinstance(info_or_platform, dict):
            plat = str(info_or_platform.get("platform") or "flow").strip().lower()
        else:
            plat = str(info_or_platform or "flow").strip().lower()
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

    @classmethod
    def _group_base_client_id(cls, iid: str, group: str) -> str:
        if not iid:
            return iid
        if group == "pixverse":
            return f"{iid}@px"
        if group == "dola":
            return f"{iid}@dola"
        if group == "muse":
            return f"{iid}@muse"
        if group == "runninghub":
            return f"{iid}@rh"
        if group == "chatgpt":
            return f"{iid}@gpt"
        if group == "colab":
            return f"{iid}@colab"
        if group == "gemini":
            return f"{iid}@gemini"
        if group == "vids":
            return f"{iid}@vids"
        return iid

    @staticmethod
    def _apply_url_and_launch_pid(info: dict, msg: dict, data_obj: dict) -> tuple[str, bool]:
        """提取并剥离 URL 中的 `#fc_pid=...` 确定性启动标识，同时保持存储的 URL 干净。"""
        from models.browser_manager_model import extract_launch_profile_id

        updated = False
        raw_url = str(msg.get("url") or data_obj.get("url") or "").strip()
        raw_lpid = str(msg.get("launch_profile_id") or data_obj.get("launch_profile_id") or "").strip()
        url_lpid, clean_url = extract_launch_profile_id(raw_url) if raw_url else ("", "")
        lpid = raw_lpid or url_lpid
        if lpid and info.get("launch_profile_id") != lpid:
            info["launch_profile_id"] = lpid
            updated = True
        if clean_url and info.get("url") != clean_url:
            info["url"] = clean_url
            updated = True
        return clean_url, updated

    @staticmethod
    def _is_socket_alive(sock) -> bool:
        """检查 Qt WebSocket 连接是否仍处于已连接状态（兼容单元测试 mock socket）。"""
        if sock is None:
            return False
        try:
            if hasattr(sock, "isValid") and callable(sock.isValid):
                if not sock.isValid():
                    return False
            if hasattr(sock, "state") and callable(sock.state):
                st = sock.state()
                if st != QAbstractSocket.SocketState.ConnectedState:
                    return False
        except Exception:
            return False
        return True

    def _prune_dead_sockets(self) -> int:
        """清理已失效/半关闭的僵尸 WebSocket，避免它们长期占用主浏览器 ID 导致新连接被误判为「第 2 个标签页」。"""
        dead = [s for s in list(self.clients.keys()) if not self._is_socket_alive(s)]
        for s in dead:
            old_info = self.clients.pop(s, None)
            if not old_info:
                continue
            self._cleanup_flow_chunk_uploads(s)
            old_cid = old_info.get("client_id", "")
            logger.info(f"🧹 清理已失效僵尸连接: {old_cid}")
            if old_cid:
                try:
                    from services.browser_dock_manager import get_browser_dock_manager

                    get_browser_dock_manager().mark_client_disconnected(old_cid, grace_sec=0.0)
                except Exception:
                    pass
                try:
                    from services.browser_coordinator import get_profile_instance_guard

                    get_profile_instance_guard().mark_closed(client_id=old_cid)
                except Exception:
                    pass
            try:
                self.client_disconnected_signal.emit(old_cid)
            except Exception:
                pass
            iid = old_info.get("instance_id")
            cur_group = self._platform_group(old_info)
            base_cid = self._group_base_client_id(iid, cur_group) if iid else iid
            if iid and old_cid == base_cid:
                for other in self.clients.values():
                    if other.get("instance_id") == iid and self._platform_group(other) == cur_group:
                        other["client_id"] = base_cid
                        other["secondary_tab"] = False
                        self.client_updated_signal.emit(other)
                        break
        return len(dead)

    def _evict_same_tab_duplicates(self, socket, info: dict, cur_group: str) -> bool:
        """同一标签页若因获焦/重连竞态建立两条 WebSocket（共享同一 page_client_id），立即顶替并关闭旧连接，绝不误判为第 2 个标签页！"""
        page_cid = str(info.get("page_client_id") or "").strip()
        if not page_cid:
            return False
        dups = [
            (s, oi) for s, oi in list(self.clients.items())
            if s is not socket
            and str(oi.get("page_client_id") or "").strip() == page_cid
            and self._platform_group(oi) == cur_group
        ]
        if not dups:
            return False
        inherit_keys = (
            "launch_profile_id", "profile", "profile_dir", "browser_pid",
            "browser_exe", "user_data_dir", "email", "instance_id",
            "instance_name", "browser_session", "bg_ok", "bg_version", "ext_version",
        )
        for old_sock, old_info in dups:
            self.clients.pop(old_sock, None)
            self._cleanup_flow_chunk_uploads(old_sock)
            for k in inherit_keys:
                if not info.get(k) and old_info.get(k):
                    info[k] = old_info[k]
            if not info.get("points_known") and old_info.get("points_known"):
                info["remaining_points"] = old_info.get("remaining_points", 0)
                info["points_known"] = True
                info["points_updated_at"] = old_info.get("points_updated_at")
            logger.info(
                f"🧹 检测到同一标签页重复 WebSocket（旧={old_info.get('client_id')}，page_client_id={page_cid}），"
                "已自动清理旧连接并保留当前活跃主连接"
            )
            old_dup_cid = str(old_info.get("client_id") or "").strip()
            if old_dup_cid and old_dup_cid != str(info.get("client_id") or "").strip():
                try:
                    from services.browser_dock_manager import get_browser_dock_manager

                    get_browser_dock_manager().mark_client_disconnected(old_dup_cid, grace_sec=0.0)
                except Exception:
                    pass
            try:
                if hasattr(old_sock, "close") and callable(old_sock.close):
                    old_sock.close()
            except Exception:
                pass
        return True

    def on_client_disconnected(self, socket):
        """Handles WebSocket client disconnection."""
        try:
            self._cleanup_flow_chunk_uploads(socket)
            if socket in self.clients:
                info = self.clients.pop(socket)
                client_id = info["client_id"]
                logger.info(f"Client disconnected: {client_id}")
                try:
                    from services.browser_dock_manager import get_browser_dock_manager
                    from services.browser_coordinator import get_profile_instance_guard

                    get_browser_dock_manager().mark_client_disconnected(client_id)
                    get_profile_instance_guard().mark_closed(client_id=client_id)
                except Exception:
                    pass
                self._dock_heal_attempts.pop(client_id, None)
                try:
                    self.client_disconnected_signal.emit(client_id)
                except Exception:
                    pass
                # 同一浏览器同一平台分组下的另一个标签页接替主 ID
                iid = info.get("instance_id")
                cur_group = self._platform_group(info)
                base_cid = self._group_base_client_id(iid, cur_group) if iid else iid
                if iid and client_id == base_cid:
                    for other in self.clients.values():
                        if other.get("instance_id") == iid and self._platform_group(other) == cur_group:
                            other["client_id"] = base_cid
                            other["secondary_tab"] = False
                            logger.info(f"浏览器 {iid} ({cur_group}) 的另一个标签页已接替主连接")
                            self.client_updated_signal.emit(other)
                            break
        except Exception:
            pass

    def on_message_received(self, socket, message_str):
        """Parses incoming JSON message from client (kept intact for unit tests and legacy QWebSocket)."""
        if socket not in self.clients:
            return
        info = self.clients[socket]
        try:
            msg = json.loads(message_str)
        except Exception as e:
            logger.warning(f"Invalid JSON received from {info.get('client_id')}: {e}")
            return
        if not isinstance(msg, dict):
            return
        self._handle_parsed_message(socket, msg)

    def _handle_parsed_message(self, socket, msg: dict):
        """Handles an already-parsed JSON dict on the Qt main thread."""
        if socket not in self.clients:
            return

        info = self.clients[socket]
        msg_type = msg.get("type") or msg.get("event") or msg.get("action")

        # 0. 心跳包 (Ping/Pong)
        if msg_type == "ping":
            try:
                socket.sendTextMessage(json.dumps({"type": "pong", "server": "FlowCue"}))
            except Exception:
                pass
            return

        # 0.5 浏览器备用图片读取请求
        if msg_type == "read_local_image":
            resp_payload = self.handle_read_local_image_dict(msg)
            try:
                socket.sendTextMessage(json.dumps(resp_payload, ensure_ascii=False))
            except Exception:
                pass
            return

        # 0.6 Flow/Vids 桌面端直存通道
        if msg_type == "flow_desktop_download":
            raw_url = str(msg.get("url") or "").strip()
            raw_target = str(msg.get("target_path") or "").strip()
            if not self._is_allowed_flow_video_url(raw_url):
                self._on_ws_send_reply(socket, json.dumps({
                    "action": "flow_desktop_download_response",
                    "request_id": str(msg.get("request_id") or ""),
                    "success": False,
                    "need_browser_fetch": False,
                    "error": "下载链接不在受信任的 Google Flow/Vids 域名白名单内",
                }, ensure_ascii=False))
                return
            target_path, path_err = self._validate_desktop_mp4_target_for_server(raw_target)
            if not target_path:
                self._on_ws_send_reply(socket, json.dumps({
                    "action": "flow_desktop_download_response",
                    "request_id": str(msg.get("request_id") or ""),
                    "success": False,
                    "need_browser_fetch": False,
                    "error": path_err,
                }, ensure_ascii=False))
                return

            def _dl_worker(sock=socket, m=dict(msg)):
                payload = self.handle_flow_desktop_download_sync(m)
                self._ws_send_reply_signal.emit(sock, json.dumps(payload, ensure_ascii=False))

            _threading.Thread(target=_dl_worker, daemon=True, name="FlowDesktopDownload").start()
            return

        # 0.7 Flow/Vids/Muse 浏览器登录态分片直传通道
        if msg_type == "flow_video_chunk":
            resp = self.handle_flow_video_chunk_dict(socket, msg)
            self._on_ws_send_reply(socket, json.dumps(resp, ensure_ascii=False))
            return

        # 1. 客户端首次上线/注册 / 欢迎握手注册 / 点数响应 (以真实 Google 邮箱或唯一 client_id 更新)
        if msg_type in ("online", "client_connected", "get_points_response") or str(msg_type).startswith("get_points"):
            if msg_type == "online":
                try:
                    socket.sendTextMessage(json.dumps(self._build_server_hello(info.get("client_id", ""))))
                except Exception:
                    pass
            data_obj = msg.get("data") if isinstance(msg.get("data"), dict) else {}
            
            raw_email = (msg.get("email") or data_obj.get("email") or "").strip().lower()
            raw_name = msg.get("name") or data_obj.get("name") or ""
            raw_client_id = str(msg.get("client_id") or data_obj.get("client_id") or "").strip()
            if raw_client_id and not raw_client_id.startswith("FC-") and not raw_client_id.startswith("Worker_"):
                info["page_client_id"] = raw_client_id
            raw_url, _ = self._apply_url_and_launch_pid(info, msg, data_obj)
            raw_platform = str(msg.get("platform") or data_obj.get("platform") or data_obj.get("mode") or "").strip().lower()
            if raw_platform == "pixverse" or "pixverse.ai" in raw_url.lower():
                info["platform"] = "pixverse"
            elif raw_platform in ("dola", "seedance") or "dola.com" in raw_url.lower():
                info["platform"] = "dola"
            elif raw_platform == "muse" or "muse.ai" in raw_url.lower():
                info["platform"] = "muse"
            elif raw_platform == "runninghub" or "runninghub.ai" in raw_url.lower():
                info["platform"] = "runninghub"
            elif raw_platform in ("chatgpt", "gpt") or "chatgpt.com" in raw_url.lower():
                info["platform"] = "chatgpt"
            elif raw_platform in ("colab", "colab_h3") or "colab.research.google.com" in raw_url.lower():
                info["platform"] = "colab"
            elif raw_platform in ("gemini", "gemini_music") or "gemini.google.com" in raw_url.lower():
                info["platform"] = "gemini"
            elif raw_platform == "vids" or "docs.google.com" in raw_url.lower():
                info["platform"] = "vids"
            elif raw_platform == "flow" or ("url" not in info and "platform" not in info):
                info["platform"] = "flow"
            elif "platform" not in info:
                info["platform"] = "flow"
            self._prune_dead_sockets()
            same_tab_evicted = self._evict_same_tab_duplicates(socket, info, self._platform_group(info))
            if "balance_text" in msg or "balance_text" in data_obj:
                info["balance_text"] = str(msg.get("balance_text") if "balance_text" in msg else data_obj.get("balance_text") or "")
            if "logged_in" in msg or "logged_in" in data_obj:
                li = msg.get("logged_in") if "logged_in" in msg else data_obj.get("logged_in")
                info["logged_in"] = None if li is None else bool(li)
            if "login_reason" in msg or "login_reason" in data_obj:
                lr = msg.get("login_reason") if "login_reason" in msg else data_obj.get("login_reason")
                info["login_reason"] = str(lr or "")
            if "free_quota_available" in msg or "free_quota_available" in data_obj:
                fq = msg.get("free_quota_available") if "free_quota_available" in msg else data_obj.get("free_quota_available")
                info["free_quota_available"] = None if fq is None else bool(fq)
            if "dola_cooldown" in msg or "dola_cooldown" in data_obj:
                dc = msg.get("dola_cooldown") if "dola_cooldown" in msg else data_obj.get("dola_cooldown")
                info["dola_cooldown"] = bool(dc)
            if "muse_cooldown" in msg or "muse_cooldown" in data_obj:
                mc = msg.get("muse_cooldown") if "muse_cooldown" in msg else data_obj.get("muse_cooldown")
                info["muse_cooldown"] = bool(mc)
            if "muse_cooldown_until" in msg or "muse_cooldown_until" in data_obj:
                mcu = msg.get("muse_cooldown_until") if "muse_cooldown_until" in msg else data_obj.get("muse_cooldown_until")
                try:
                    info["muse_cooldown_until"] = float(mcu or 0.0)
                except (TypeError, ValueError):
                    info["muse_cooldown_until"] = 0.0
            if "muse_cooldown_reason" in msg or "muse_cooldown_reason" in data_obj:
                mcr = msg.get("muse_cooldown_reason") if "muse_cooldown_reason" in msg else data_obj.get("muse_cooldown_reason")
                info["muse_cooldown_reason"] = str(mcr or "")
            if "gemini_cooldown" in msg or "gemini_cooldown" in data_obj:
                gc = msg.get("gemini_cooldown") if "gemini_cooldown" in msg else data_obj.get("gemini_cooldown")
                info["gemini_cooldown"] = bool(gc)
            if "gemini_cooldown_until" in msg or "gemini_cooldown_until" in data_obj:
                gcu = msg.get("gemini_cooldown_until") if "gemini_cooldown_until" in msg else data_obj.get("gemini_cooldown_until")
                try:
                    info["gemini_cooldown_until"] = float(gcu or 0.0)
                except (TypeError, ValueError):
                    info["gemini_cooldown_until"] = 0.0
            if "gemini_cooldown_reason" in msg or "gemini_cooldown_reason" in data_obj:
                gcr = msg.get("gemini_cooldown_reason") if "gemini_cooldown_reason" in msg else data_obj.get("gemini_cooldown_reason")
                info["gemini_cooldown_reason"] = str(gcr or "")
            if "music_busy" in msg or "music_busy" in data_obj:
                mb = msg.get("music_busy") if "music_busy" in msg else data_obj.get("music_busy")
                info["music_busy"] = bool(mb)
            if "video_busy" in msg or "video_busy" in data_obj:
                vb = msg.get("video_busy") if "video_busy" in msg else data_obj.get("video_busy")
                info["video_busy"] = bool(vb)
            if "quota_verified" in msg or "quota_verified" in data_obj:
                qv = msg.get("quota_verified") if "quota_verified" in msg else data_obj.get("quota_verified")
                info["quota_verified"] = bool(qv)
            if "active_mode" in msg or "active_mode" in data_obj:
                am = msg.get("active_mode") if "active_mode" in msg else data_obj.get("active_mode")
                info["active_mode"] = str(am or "")
            if "active_model" in msg or "active_model" in data_obj:
                amod = msg.get("active_model") if "active_model" in msg else data_obj.get("active_model")
                info["active_model"] = str(amod or "")
            if "quota_text" in msg or "quota_text" in data_obj:
                qt = msg.get("quota_text") if "quota_text" in msg else data_obj.get("quota_text")
                info["quota_text"] = str(qt or "")
            if info.get("platform") in ("runninghub", "pixverse", "dola", "muse", "gemini") and info.get("logged_in") is False:
                info["free_quota_available"] = None
                if not info.get("quota_text"):
                    lbl_map = {"runninghub": "RunningHub", "pixverse": "PixVerse", "dola": "Dola", "muse": "Muse", "gemini": "Gemini"}
                    info["quota_text"] = f"🔒 未登录 {lbl_map.get(info.get('platform'), '')}".strip()
            if "page_ready" in msg or "page_ready" in data_obj:
                pr = msg.get("page_ready") if "page_ready" in msg else data_obj.get("page_ready")
                info["page_ready"] = bool(pr)
            if "composer_ready" in msg or "composer_ready" in data_obj:
                cr = msg.get("composer_ready") if "composer_ready" in msg else data_obj.get("composer_ready")
                info["composer_ready"] = bool(cr)
            raw_ext_ver = str(msg.get("ext_version") or data_obj.get("ext_version") or "").strip()
            if raw_ext_ver:
                info["ext_version"] = raw_ext_ver
            raw_bg_ver = str(msg.get("bg_version") or data_obj.get("bg_version") or "").strip()
            if raw_bg_ver:
                info["bg_version"] = raw_bg_ver

            # —— 浏览器唯一 ID（插件生成并永久保存，优先使用；回退沿用已绑定的 info['instance_id']，防止 get_points_response 缺字段误改 client_id）——
            iid = (msg.get("instance_id") or data_obj.get("instance_id") or info.get("instance_id") or "").strip()
            if iid:
                if "instance_name" in msg:
                    info["instance_name"] = (msg.get("instance_name") or "").strip()
                cur_group = self._platform_group(info)
                base_cid = self._group_base_client_id(iid, cur_group)
                cur_cid = str(info.get("client_id") or "")
                same_group_assigned = (
                    info.get("instance_id") == iid
                    and (cur_cid == base_cid or cur_cid.startswith(f"{base_cid}#"))
                    and not (same_tab_evicted and info.get("secondary_tab"))
                )
                if not same_group_assigned:
                    sess = (msg.get("browser_session") or "").strip()
                    all_others = [i for s, i in self.clients.items() if s is not socket and i.get("instance_id") == iid]
                    if all_others and sess and all(o.get("browser_session") and o.get("browser_session") != sess for o in all_others):
                        # 同一个 ID 出现在另一个正在运行的浏览器里 → 浏览器配置是复制出来的，让新连接的这个重新生成 ID
                        logger.warning(f"⚠️ 浏览器 ID 重复 {iid}（配置被复制），要求新连接重新生成 ID")
                        try:
                            socket.sendTextMessage(json.dumps({"action": "reset_instance_id", "request_id": "", "params": {}}))
                        except Exception:
                            pass
                        return
                    info["instance_id"] = iid
                    info["browser_session"] = sess
                    same_plat_others = [o for o in all_others if self._platform_group(o) == cur_group]
                    if same_plat_others:
                        n = 2
                        used = {o.get("client_id") for o in same_plat_others}
                        while f"{base_cid}#{n}" in used:
                            n += 1
                        info["client_id"] = f"{base_cid}#{n}"
                        info["secondary_tab"] = True
                    else:
                        info["client_id"] = base_cid
                        info["secondary_tab"] = False
                if raw_email:
                    info["email"] = raw_email
            else:
                # 若暂未获取到扩展 FC- instance_id，但携带了桌面下发的 launch_profile_id（#fc_pid=），
                # 使用稳定分组 ID（PID-xxx@platform），避免页面跳转 /thread/new 后因 socket 端口变化导致 client_id 飘移！
                lpid = str(info.get("launch_profile_id") or "").strip()
                if lpid:
                    cur_group = self._platform_group(info)
                    base_cid = self._group_base_client_id(f"PID-{lpid}", cur_group)
                    same_lpid_others = [
                        i for s, i in self.clients.items()
                        if s is not socket
                        and str(i.get("launch_profile_id") or "").strip() == lpid
                        and self._platform_group(i) == cur_group
                    ]
                    if same_lpid_others:
                        n = 2
                        used = {o.get("client_id") for o in same_lpid_others}
                        while f"{base_cid}#{n}" in used:
                            n += 1
                        info["client_id"] = f"{base_cid}#{n}"
                        info["secondary_tab"] = True
                    else:
                        info["client_id"] = base_cid
                        info["secondary_tab"] = False
                    if raw_email:
                        info["email"] = raw_email
                else:
                    # 旧版插件（没有唯一 ID 且无 launch_profile_id）：沿用邮箱 / 随机 ID 识别
                    socket_suffix = abs(id(socket)) % 10000
                    if raw_email:
                        info["email"] = raw_email
                        info["client_id"] = f"{raw_email} (W#{socket_suffix})"
                    elif raw_client_id:
                        info["client_id"] = f"{raw_client_id}_{socket_suffix}" if not raw_client_id.endswith(str(socket_suffix)) else raw_client_id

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
                    credits = int(credits)
                    info["remaining_points"] = credits
                    info["points_known"] = True
                    import time as _t
                    info["points_updated_at"] = _t.time()
                    if info.get("platform") == "gemini":
                        if "busy" in msg or "busy" in data_obj:
                            is_b = bool(msg.get("busy") if "busy" in msg else data_obj.get("busy"))
                            info["status"] = "busy" if is_b else "idle"
                        elif str(info.get("status") or "").lower() != "busy":
                            info["status"] = "idle"
                    else:
                        info["status"] = "idle" if credits >= 7 else "low_points"
                except (TypeError, ValueError):
                    pass
            elif info.get("platform") == "gemini" and str(info.get("status") or "").lower() in ("", "low_points"):
                info["status"] = "idle"

            logger.info(f"✅ Client identified: {info['client_id']} ({info['name']}), Points: {info['remaining_points']}")
            try:
                from services.browser_coordinator import get_profile_instance_guard

                pid_now = self._resolve_profile_id_for_client(info)
                if pid_now:
                    get_profile_instance_guard().mark_online(
                        pid_now,
                        info["client_id"],
                        platform=str(info.get("platform") or ""),
                    )
            except Exception:
                pass
            self.client_updated_signal.emit(info)
            if msg_type == "online":
                try:
                    # 严格防误伤：仅自动贴合已经由任务调度器显式分配/绑定工位的受管浏览器；
                    # 普通手动打开或未停留在生成任务页的浏览器，绝不强行抢占工位或缩小窗口！
                    self.snap_and_zoom_client(
                        info["client_id"],
                        allow_assign=False,
                        raise_no_activate=True,
                        retries=True,
                    )
                except Exception as _dock_err:
                    logger.debug(f"online snap_and_zoom skipped: {_dock_err}")
            if msg_type == "get_points_response" or str(msg_type).startswith("get_points"):
                self.rpc_response_signal.emit({
                    "client_id": info["client_id"],
                    "message": msg,
                })
            return

        # 1.4 插件后台版本检测
        if msg_type == "bg_status":
            info["bg_ok"] = bool(msg.get("ok")) and bool(msg.get("native_drag", True))
            info["bg_version"] = msg.get("version", "")
            info["ext_version"] = msg.get("ext_version", "")
            info["bg_error"] = msg.get("error", "") or ("" if msg.get("native_drag", True) else "浏览器不支持 debugger 接口")
            self.client_updated_signal.emit(info)
            return

        # 1.5 全局托管模式、ChatGPT 生图 & Gemini 网页生乐事件
        if msg_type in (
            "hosted_task_status",
            "hosted_batch_finished",
            "manual_download_request",
            "gpt_task_status",
            "gpt_task_result",
            "gpt_account_anomaly",
            "gpt_batch_finished",
            "gemini_music_task_status",
            "gemini_music_task_result",
            "gemini_music_batch_finished",
        ):
            not_logged_ev = (
                msg.get("logged_in") is False
                or str(msg.get("error_code") or "").strip().upper() == "NOT_LOGGED_IN"
                or str(msg.get("reason") or "").strip().lower() in ("logged_out", "not_logged_in")
            )
            if not_logged_ev:
                plat_now = str(msg.get("platform") or info.get("platform") or "").strip().lower()
                is_gpt_ev = plat_now in ("chatgpt", "gpt")
                lbl_map = {"runninghub": "RunningHub", "pixverse": "PixVerse", "dola": "Dola", "muse": "Muse", "chatgpt": "ChatGPT", "gpt": "ChatGPT", "gemini": "Gemini", "gemini_music": "Gemini"}
                plat_lbl = lbl_map.get(plat_now, "平台")
                info["logged_in"] = False
                info["login_reason"] = str(
                    msg.get("login_reason")
                    or msg.get("message")
                    or msg.get("error")
                    or f"{plat_lbl} 页面未登录"
                )
                if not is_gpt_ev:
                    info["free_quota_available"] = None
                    info["quota_text"] = f"🔒 未登录 {plat_lbl}"
            if msg_type in ("hosted_batch_finished", "gpt_batch_finished", "gemini_music_batch_finished", "gemini_music_task_result"):
                if msg.get("remaining_points") is not None:
                    try:
                        info["remaining_points"] = int(msg["remaining_points"])
                        info["points_known"] = True
                        import time as _t
                        info["points_updated_at"] = _t.time()
                    except (TypeError, ValueError):
                        pass
                raw_em = str(msg.get("email") or "").strip().lower()
                if raw_em and not info.get("email"):
                    info["email"] = raw_em
                info["status"] = "idle"
                info["current_batch"] = None
                self.client_updated_signal.emit(info)
            elif not_logged_ev:
                self.client_updated_signal.emit(info)
            self.hosted_event_signal.emit({"client_id": info["client_id"], "type": msg_type, "message": msg})
            return

        # 2. 状态/点数实时更新
        if msg_type == "status_update":
            if msg.get("remaining_points") is not None:
                try:
                    info["remaining_points"] = int(msg.get("remaining_points"))
                    info["points_known"] = True
                    import time as _t
                    info["points_updated_at"] = _t.time()
                except (TypeError, ValueError):
                    pass
            if "status" in msg:
                info["status"] = msg.get("status")
            self.client_updated_signal.emit(info)

        # 3. 任务执行完成报告 / 单条视频完成
        elif msg_type in ("execution_report", "video_completed"):
            if "remaining_points" in msg or "credits" in msg:
                credits = msg.get("credits") if msg.get("credits") is not None else (msg.get("remaining_points") if msg.get("remaining_points") is not None else info.get("remaining_points", 0))
                info["remaining_points"] = int(credits)
                info["points_known"] = True
                import time as _t
                info["points_updated_at"] = _t.time()

            info["status"] = "idle" if info.get("remaining_points", 0) >= 7 else "low_points"
            info["current_batch"] = None

            if msg_type == "video_completed":
                s_idx = msg.get("segment_index")
                if s_idx is None:
                    s_idx = msg.get("s_idx")
                
                data_list = [{
                    "index": s_idx,
                    "prompt": msg.get("prompt", ""),
                    "download_url": msg.get("url") or msg.get("download_url") or msg.get("rawUrl"),
                    "download_path": msg.get("download_path"),
                    "base64Data": msg.get("base64Data") or msg.get("base64_data"),
                    "status": "success",
                    "message": "video_completed"
                }]
            else:
                data_list = msg.get("data", [])

            report_data = {
                "client_id": info["client_id"],
                "batch_id": msg.get("batch_id"),
                "remaining_points": info.get("remaining_points", 0),
                "data": data_list,
                "raw_message": msg
            }

            logger.info(f"Execution/video_completed report received from {info['client_id']} ({len(data_list)} items)")
            self.report_received_signal.emit(report_data)
            self.client_updated_signal.emit(info)

        # 4. JSON-RPC 开放接口响应 (如 get_points_response, get_current_url_response, upload_image_response, generate_video_response)
        elif str(msg_type).endswith("_response") or "request_id" in msg:
            if msg_type == "set_tab_zoom_response":
                try:
                    from services.browser_dock_manager import get_browser_dock_manager

                    actual_z = msg.get("actual_zoom")
                    if actual_z is None and msg.get("zoom") is not None:
                        actual_z = msg.get("zoom")
                    bounds_ok = msg.get("bounds_ok")
                    win_id = int(msg.get("window_id") or 0)
                    slot_i = msg.get("slot_index")
                    if actual_z is not None:
                        info["actual_zoom"] = float(actual_z)
                    if win_id:
                        info["window_id"] = win_id
                    if bounds_ok is not None:
                        info["bounds_ok"] = bool(bounds_ok)
                    info["layout_verified"] = bool(msg.get("success"))
                    dock = get_browser_dock_manager()
                    if dock is not None:
                        dock.update_slot_layout_ack(
                            str(info.get("client_id") or ""),
                            profile_id=self._resolve_profile_id_for_client(info),
                            slot_index=(int(slot_i) if slot_i is not None else info.get("dock_slot")),
                            window_id=win_id,
                            actual_zoom=(float(actual_z) if actual_z is not None else None),
                            bounds_ok=(bool(bounds_ok) if bounds_ok is not None else None),
                        )
                    if msg.get("success"):
                        self._dock_heal_attempts.pop(str(info.get("client_id") or ""), None)
                except Exception as _ack_err:
                    logger.debug(f"set_tab_zoom_response handling error: {_ack_err}")
                return
            if msg_type == "navigate_tab_response":
                self.rpc_response_signal.emit({
                    "client_id": info["client_id"],
                    "message": msg,
                })
                return
            data_obj = msg.get("data") if isinstance(msg.get("data"), dict) else {}
            pts_upd = False
            if data_obj.get("remaining_points") is not None:
                try:
                    info["remaining_points"] = int(data_obj["remaining_points"])
                    info["points_known"] = True
                    import time as _t
                    info["points_updated_at"] = _t.time()
                    pts_upd = True
                except (TypeError, ValueError):
                    pass
            raw_url, url_upd = self._apply_url_and_launch_pid(info, msg, data_obj)
            raw_email = str(msg.get("email") or data_obj.get("email") or "").strip().lower()
            raw_plat = str(msg.get("platform") or data_obj.get("platform") or data_obj.get("mode") or "").strip().lower()
            updated = pts_upd or url_upd
            if raw_email and not info.get("email"):
                info["email"] = raw_email
                updated = True
            if raw_plat == "runninghub" or "runninghub.ai" in raw_url.lower():
                info["platform"] = "runninghub"
            elif raw_plat == "muse" or "muse.ai" in raw_url.lower():
                info["platform"] = "muse"
            elif raw_plat in ("chatgpt", "gpt") or "chatgpt.com" in raw_url.lower():
                info["platform"] = "chatgpt"
            elif raw_plat in ("colab", "colab_h3") or "colab.research.google.com" in raw_url.lower():
                info["platform"] = "colab"
            elif raw_plat in ("gemini", "gemini_music") or "gemini.google.com" in raw_url.lower():
                info["platform"] = "gemini"
            elif raw_plat == "vids" or "docs.google.com" in raw_url.lower():
                info["platform"] = "vids"
            if "page_ready" in msg or "page_ready" in data_obj:
                pr = msg.get("page_ready") if "page_ready" in msg else data_obj.get("page_ready")
                info["page_ready"] = bool(pr)
                updated = True
            if "composer_ready" in msg or "composer_ready" in data_obj:
                cr = msg.get("composer_ready") if "composer_ready" in msg else data_obj.get("composer_ready")
                info["composer_ready"] = bool(cr)
                updated = True
            if (
                msg.get("logged_in") is False
                or data_obj.get("logged_in") is False
                or str(msg.get("error_code") or data_obj.get("error_code") or "").strip().upper() == "NOT_LOGGED_IN"
            ):
                plat_now = str(raw_plat or info.get("platform") or "").strip().lower()
                is_gpt_ev = plat_now in ("chatgpt", "gpt")
                lbl_map = {"runninghub": "RunningHub", "pixverse": "PixVerse", "dola": "Dola", "muse": "Muse", "chatgpt": "ChatGPT", "gpt": "ChatGPT", "gemini": "Gemini", "gemini_music": "Gemini"}
                plat_lbl = lbl_map.get(plat_now, "RunningHub")
                info["logged_in"] = False
                info["login_reason"] = str(
                    msg.get("login_reason")
                    or data_obj.get("login_reason")
                    or msg.get("error")
                    or f"{plat_lbl} 页面未登录"
                )
                if not is_gpt_ev:
                    info["free_quota_available"] = None
                    info["quota_text"] = f"🔒 未登录 {plat_lbl}"
                updated = True
            elif msg.get("logged_in") is True or data_obj.get("logged_in") is True:
                if info.get("logged_in") is not True:
                    info["logged_in"] = True
                    info["login_reason"] = ""
                    updated = True
            if updated:
                self.client_updated_signal.emit(info)

            logger.info(f"RPC Response received [{msg_type}] from {info['client_id']}")
            self.rpc_response_signal.emit({
                "client_id": info["client_id"],
                "message": msg
            })

        elif msg_type == "url_updated":
            data_obj = msg.get("data") if isinstance(msg.get("data"), dict) else {}
            raw_url, _ = self._apply_url_and_launch_pid(info, msg, data_obj)
            raw_email = str(msg.get("email") or data_obj.get("email") or "").strip().lower()
            raw_plat = str(msg.get("platform") or data_obj.get("platform") or data_obj.get("mode") or "").strip().lower()
            if "page_ready" in msg or "page_ready" in data_obj:
                pr = msg.get("page_ready") if "page_ready" in msg else data_obj.get("page_ready")
                info["page_ready"] = bool(pr)
            if "composer_ready" in msg or "composer_ready" in data_obj:
                cr = msg.get("composer_ready") if "composer_ready" in msg else data_obj.get("composer_ready")
                info["composer_ready"] = bool(cr)
            raw_ext_ver = str(msg.get("ext_version") or data_obj.get("ext_version") or "").strip()
            if raw_ext_ver:
                info["ext_version"] = raw_ext_ver
            raw_bg_ver = str(msg.get("bg_version") or data_obj.get("bg_version") or "").strip()
            if raw_bg_ver:
                info["bg_version"] = raw_bg_ver
            if "logged_in" in msg or "logged_in" in data_obj:
                li = msg.get("logged_in") if "logged_in" in msg else data_obj.get("logged_in")
                info["logged_in"] = None if li is None else bool(li)
            if "login_reason" in msg or "login_reason" in data_obj:
                lr = msg.get("login_reason") if "login_reason" in msg else data_obj.get("login_reason")
                info["login_reason"] = str(lr or "")
            if raw_email and not info.get("email"):
                info["email"] = raw_email
            if raw_plat == "runninghub" or "runninghub.ai" in raw_url.lower():
                info["platform"] = "runninghub"
            elif raw_plat == "muse" or "muse.ai" in raw_url.lower():
                info["platform"] = "muse"
            elif raw_plat in ("chatgpt", "gpt") or "chatgpt.com" in raw_url.lower():
                info["platform"] = "chatgpt"
            elif raw_plat in ("colab", "colab_h3") or "colab.research.google.com" in raw_url.lower():
                info["platform"] = "colab"
            elif raw_plat in ("gemini", "gemini_music") or "gemini.google.com" in raw_url.lower():
                info["platform"] = "gemini"
            elif raw_plat == "vids" or "docs.google.com" in raw_url.lower():
                info["platform"] = "vids"
            if info.get("platform") in ("runninghub", "pixverse", "dola", "muse", "gemini") and info.get("logged_in") is False:
                info["free_quota_available"] = None
                if not info.get("quota_text"):
                    lbl_map = {"runninghub": "RunningHub", "pixverse": "PixVerse", "dola": "Dola", "muse": "Muse", "gemini": "Gemini"}
                    info["quota_text"] = f"🔒 未登录 {lbl_map.get(info.get('platform'), '')}".strip()
            self.client_updated_signal.emit(info)

        # 5. 安全限制风控报警推送
        elif msg_type == "alarm_detected":
            logger.warning(f"🚨 Google Security Alarm received from {info['client_id']}: {msg.get('message')}")
            info["status"] = "suspended"
            self.alarm_detected_signal.emit({
                "client_id": info["client_id"],
                "message": msg.get("message", "检测到 Google 安全限制（异常活动）")
            })
            self.client_updated_signal.emit(info)

        elif msg_type == "request_os_activate":
            import time as _time
            cid_req = str(info.get("client_id") or "")
            plat_req = self._platform_group(info)
            force_req = bool(msg.get("force"))
            silent_req = bool(msg.get("silent"))
            now_m = _time.monotonic()
            elapsed = now_m - float(getattr(self, "_last_os_activate_ts", 0.0) or 0.0)
            same_cid = bool(cid_req and cid_req == getattr(self, "_last_os_activate_cid", ""))
            should_skip = False
            if same_cid and elapsed < 0.8:
                should_skip = True
            elif not same_cid and ((not force_req and elapsed < 2.5) or (force_req and elapsed < 0.9)):
                should_skip = True
            if not should_skip:
                self._last_os_activate_ts = now_m
                self._last_os_activate_cid = cid_req
                handled_dock = False
                try:
                    from services.browser_dock_manager import get_browser_dock_manager

                    dock = get_browser_dock_manager()
                    if dock is not None and dock.enabled:
                        res = self.snap_and_zoom_client(
                            cid_req,
                            allow_assign=False,
                            raise_no_activate=True,
                            retries=False,
                        )
                        if res.get("docked") or plat_req == "muse":
                            handled_dock = True
                except Exception:
                    handled_dock = False
                if not handled_dock and not silent_req:
                    is_managed_dock = False
                    try:
                        from services.browser_dock_manager import get_browser_dock_manager

                        _dk = get_browser_dock_manager()
                        if _dk is not None:
                            _sl = _dk.get_slot_for_client(cid_req)
                            is_managed_dock = bool(_sl and str(_sl.get("owner_id") or "").strip())
                    except Exception:
                        is_managed_dock = False
                    if is_managed_dock:
                        self._focus_client_os_window(info, flash=False)

        elif msg_type == "pong":
            pass

    def send_rpc_action(self, client_id, action, params=None, request_id=None):
        """
        Sends an atomic JSON-RPC request to a specific client.
        """
        target_socket = None
        for socket, info in self.clients.items():
            if info["client_id"] == client_id:
                target_socket = socket
                break

        if not target_socket:
            logger.warning(f"Cannot send RPC action: Client {client_id} not found.")
            return False

        import uuid
        req_id = request_id or f"req_{uuid.uuid4().hex[:8]}"
        if QThread.currentThread() == self.thread() and callable(self._allowed_roots_provider):
            self._refresh_allowed_roots_cache()
        if isinstance(params, dict):
            self._grant_paths_from_payload(params)
        payload = {
            "action": action,
            "request_id": req_id,
            "params": params or {}
        }

        try:
            payload_str = json.dumps(payload, ensure_ascii=False)
            if QThread.currentThread() != self.thread():
                self._ws_send_reply_signal.emit(target_socket, payload_str)
            else:
                target_socket.sendTextMessage(payload_str)
            logger.info(f"Sent RPC Action '{action}' (ID={req_id}) to {client_id}")
            return req_id
        except Exception as e:
            logger.error(f"Error sending RPC action to {client_id}: {e}")
            return False

    def send_tasks_to_client(self, client_id, batch_id, tasks_data):
        """
        Sends a batch of tasks to a specific connected client socket by client_id.
        Automatically converts local_image_path to Base64 image_data_url for seamless browser upload.
        """
        target_socket = None
        target_info = None

        for socket, info in self.clients.items():
            if info["client_id"] == client_id:
                target_socket = socket
                target_info = info
                break

        if not target_socket or not target_info:
            logger.warning(f"Cannot send tasks: Client {client_id} not found.")
            return False

        # Process tasks to add base64 image data URLs
        import base64
        from pathlib import Path

        def _encode_img_data_url(path_str: str) -> str:
            if not path_str:
                return ""
            import os as _os
            try:
                p = Path(path_str)
                if p.is_file() and p.suffix.lower() in [".jpg", ".jpeg", ".png", ".webp", ".gif"]:
                    st = p.stat()
                    if st.st_size <= 50 * 1024 * 1024:
                        cache_key = (_os.path.normcase(str(p.resolve())), int(st.st_mtime_ns), int(st.st_size))
                        if st.st_size <= 10 * 1024 * 1024 and cache_key in self._img_b64_cache:
                            self._img_b64_cache.move_to_end(cache_key)
                            return self._img_b64_cache[cache_key]
                        ext = p.suffix.lower().replace(".", "")
                        if ext == "jpg":
                            ext = "jpeg"
                        mime = f"image/{ext}"
                        with open(p, "rb") as f:
                            b64_str = base64.b64encode(f.read()).decode("utf-8")
                        data_url = f"data:{mime};base64,{b64_str}"
                        if st.st_size <= 10 * 1024 * 1024:
                            self._img_b64_cache[cache_key] = data_url
                            self._img_b64_cache.move_to_end(cache_key)
                            while len(self._img_b64_cache) > 32:
                                self._img_b64_cache.popitem(last=False)
                        return data_url
                    else:
                        logger.warning(f"Image {path_str} exceeds 50MB limit, skipping base64 encoding")
            except Exception as err:
                logger.warning(f"Failed to read image {path_str} for base64 encoding: {err}")
            return ""

        import os as _os
        from PyQt6.QtCore import QCoreApplication

        if QThread.currentThread() == self.thread() and callable(self._allowed_roots_provider):
            self._refresh_allowed_roots_cache()
        self._grant_paths_from_payload(tasks_data)

        # Muse / Gemini 视频走 CDP nativeFileInputUpload / 二进制 HTTP 直读，彻底跳过 Base64 预编码
        client_plat = self._platform_group(target_info)
        all_zero_b64 = client_plat in ("muse", "gemini") or (
            bool(tasks_data)
            and all(str((t or {}).get("platform") or "").strip().lower() in ("muse", "gemini") for t in tasks_data)
        )
        if all_zero_b64:
            processed_tasks = [dict(t) for t in (tasks_data or [])]
            payload = {
                "type": "execute_tasks",
                "batch_id": batch_id,
                "tasks": processed_tasks,
            }
            try:
                target_info["status"] = "busy"
                target_info["current_batch"] = batch_id
                target_socket.sendTextMessage(json.dumps(payload, ensure_ascii=False))
                self.client_updated_signal.emit(target_info)
                logger.info(f"Sent {client_plat or 'video'} Batch {batch_id} ({len(processed_tasks)} tasks, zero-base64) to {client_id}")
                return True
            except Exception as e:
                logger.error(f"Error sending {client_plat or 'video'} tasks to {client_id}: {e}")
                target_info["status"] = "idle"
                return False

        has_uncached_local = False
        if QCoreApplication.instance() is not None and _os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            for t in (tasks_data or []):
                for k in ("local_image_path", "end_local_image_path"):
                    ip = str((t or {}).get(k) or "").strip()
                    if ip and not (t or {}).get("image_data_url" if k == "local_image_path" else "end_image_data_url"):
                        has_uncached_local = True
                        break
                if has_uncached_local:
                    break

        if has_uncached_local:
            raw_tasks_copy = [dict(t) for t in (tasks_data or [])]
            target_info["status"] = "busy"
            target_info["current_batch"] = batch_id
            self.client_updated_signal.emit(target_info)

            def _encode_and_send_worker(sock=target_socket, bid=batch_id, cid=client_id, t_list=raw_tasks_copy):
                try:
                    built = []
                    for task in t_list:
                        task_copy = dict(task)
                        img_path = task_copy.get("local_image_path")
                        if img_path and not task_copy.get("image_data_url"):
                            b64_url = _encode_img_data_url(img_path)
                            if b64_url:
                                task_copy["image_data_url"] = b64_url
                        end_img_path = task_copy.get("end_local_image_path")
                        if end_img_path and not task_copy.get("end_image_data_url"):
                            end_b64_url = _encode_img_data_url(end_img_path)
                            if end_b64_url:
                                task_copy["end_image_data_url"] = end_b64_url
                                task_copy["endImageDataUrl"] = end_b64_url
                        if end_img_path or task_copy.get("end_image_name"):
                            task_copy["mode"] = "VIDEO_FRAMES"
                        built.append(task_copy)
                    payload_str = json.dumps({"type": "execute_tasks", "batch_id": bid, "tasks": built}, ensure_ascii=False)
                    self._ws_send_reply_signal.emit(sock, payload_str)
                    logger.info(f"Sent Batch {bid} ({len(built)} tasks, async-encoded) to {cid}")
                except Exception as e:
                    logger.error(f"Async encode tasks failed for {cid}: {e}")

            _threading.Thread(target=_encode_and_send_worker, daemon=True, name="FlowCue-PayloadEncoder").start()
            return True

        processed_tasks = []
        for task in tasks_data:
            task_copy = dict(task)
            img_path = task_copy.get("local_image_path")
            if img_path and not task_copy.get("image_data_url"):
                b64_url = _encode_img_data_url(img_path)
                if b64_url:
                    task_copy["image_data_url"] = b64_url

            end_img_path = task_copy.get("end_local_image_path")
            if end_img_path and not task_copy.get("end_image_data_url"):
                end_b64_url = _encode_img_data_url(end_img_path)
                if end_b64_url:
                    task_copy["end_image_data_url"] = end_b64_url
                    task_copy["endImageDataUrl"] = end_b64_url

            if end_img_path or task_copy.get("end_image_name"):
                task_copy["mode"] = "VIDEO_FRAMES"

            processed_tasks.append(task_copy)

        payload = {
            "type": "execute_tasks",
            "batch_id": batch_id,
            "tasks": processed_tasks
        }

        try:
            target_info["status"] = "busy"
            target_info["current_batch"] = batch_id
            target_socket.sendTextMessage(json.dumps(payload, ensure_ascii=False))
            self.client_updated_signal.emit(target_info)
            logger.info(f"Sent Batch {batch_id} ({len(processed_tasks)} tasks) to {client_id}")
            return True
        except Exception as e:
            logger.error(f"Error sending tasks to {client_id}: {e}")
            target_info["status"] = "idle"
            return False

    def send_gpt_tasks_to_client(self, client_id: str, batch_id: str, tasks_data: list[dict], settings: dict | None = None) -> bool:
        """发送 ChatGPT 生图批次任务到已连接的 chatgpt.com 浏览器标签页。"""
        target_socket = None
        target_info = None
        for socket, info in self.clients.items():
            if info.get("client_id") == client_id:
                target_socket = socket
                target_info = info
                break
        if not target_socket or not target_info:
            logger.warning(f"Cannot send GPT tasks: Client {client_id} not found.")
            return False

        if QThread.currentThread() == self.thread() and callable(self._allowed_roots_provider):
            self._refresh_allowed_roots_cache()
        processed_tasks = [dict(t) for t in (tasks_data or [])]
        self._grant_paths_from_payload(processed_tasks)
        payload = {
            "type": "execute_gpt_tasks",
            "batch_id": batch_id,
            "tasks": processed_tasks,
            "settings": dict(settings or {}),
        }
        try:
            target_info["status"] = "busy"
            target_info["current_batch"] = batch_id
            target_socket.sendTextMessage(json.dumps(payload, ensure_ascii=False))
            self.client_updated_signal.emit(target_info)
            logger.info(f"Sent GPT Batch {batch_id} ({len(processed_tasks)} tasks) to {client_id}")
            return True
        except Exception as e:
            logger.error(f"Error sending GPT tasks to {client_id}: {e}")
            target_info["status"] = "idle"
            return False

    def send_gemini_music_task_to_client(self, client_id: str, batch_id: str, task_data: dict) -> bool:
        """发送 Gemini 网页纯音乐生成任务到已连接的 gemini.google.com 浏览器标签页。"""
        target_socket = None
        target_info = None
        for socket, info in self.clients.items():
            if info.get("client_id") == client_id:
                target_socket = socket
                target_info = info
                break
        if not target_socket or not target_info:
            logger.warning(f"Cannot send Gemini music task: Client {client_id} not found.")
            return False

        payload = {
            "type": "execute_gemini_music_task",
            "batch_id": batch_id,
            "task": dict(task_data or {}),
        }
        try:
            target_info["status"] = "busy"
            target_info["current_batch"] = batch_id
            target_socket.sendTextMessage(json.dumps(payload, ensure_ascii=False))
            self.client_updated_signal.emit(target_info)
            logger.info(f"Sent Gemini music task {task_data.get('task_id')} to {client_id}")
            return True
        except Exception as e:
            logger.error(f"Error sending Gemini music task to {client_id}: {e}")
            target_info["status"] = "idle"
            return False

    def get_online_clients(self, platform=None):
        """Returns list of client info dictionaries, optionally filtered by platform ('flow', 'runninghub', 'chatgpt', 'colab', or 'gemini')."""
        import time as _time
        now_m = _time.monotonic()
        if now_m - getattr(self, "_last_prune_ts", 0.0) >= 1.0:
            self._last_prune_ts = now_m
            self._prune_dead_sockets()
        all_clients = list(self.clients.values())
        if not platform:
            return all_clients
        plat = str(platform).strip().lower()
        if plat == "runninghub":
            return [c for c in all_clients if c.get("platform") == "runninghub"]
        if plat in ("chatgpt", "gpt"):
            return [c for c in all_clients if c.get("platform") in ("chatgpt", "gpt")]
        if plat in ("gemini", "gemini_music"):
            return [c for c in all_clients if c.get("platform") in ("gemini", "gemini_music")]
        if plat == "vids":
            return [c for c in all_clients if c.get("platform") == "vids"]
        if plat in ("flow", "google"):
            return [
                c for c in all_clients
                if c.get("platform", "flow") not in (
                    "runninghub", "pixverse", "dola", "seedance", "muse",
                    "chatgpt", "gpt", "colab", "colab_h3", "gemini", "gemini_music",
                )
            ]
        if plat in ("colab", "colab_h3"):
            return [c for c in all_clients if c.get("platform") in ("colab", "colab_h3")]
        return [c for c in all_clients if c.get("platform") == plat]

    def get_all_clients(self, platform=None):
        """Alias for get_online_clients (backward/forward compatibility across callers)."""
        return self.get_online_clients(platform=platform)

    def query_all_clients_points(self, platform=None, params=None):
        """Broadcasts get_points RPC request to all currently connected browser clients."""
        online_clients = self.get_online_clients(platform=platform)
        rpc_params = dict(params) if isinstance(params, dict) else {}
        sent_count = 0
        for client in online_clients:
            client_id = client.get("client_id")
            if client_id:
                self.send_rpc_action(client_id, "get_points", rpc_params)
                sent_count += 1
        logger.info(f"Broadcasted get_points request to {sent_count} online clients.")
        return sent_count

    def query_all_clients_urls(self, platform=None):
        """Broadcasts get_current_url RPC request to fetch live SPA URLs from connected browser tabs."""
        online_clients = self.get_online_clients(platform=platform)
        sent_count = 0
        for client in online_clients:
            client_id = client.get("client_id")
            if client_id:
                self.send_rpc_action(client_id, "get_current_url", {})
                sent_count += 1
        return sent_count

    def close_client_browser(self, client_id, token=""):
        """Asks the plugin background worker to close this window directly (bypassing frozen page JS)."""
        return self.send_rpc_action(client_id, "close_browser", {"token": token})

    def navigate_client_tab(self, client_id, url: str):
        """Reuses an already-open browser window by navigating its tab to `url` (no duplicate --new-window)."""
        clean_url = str(url or "").strip()
        if not clean_url:
            return False
        return self.send_rpc_action(client_id, "navigate_tab", {"url": clean_url})

    def get_client_port(self, client_id):
        """Returns the local TCP port of the connected client, if found."""
        for socket, info in self.clients.items():
            if info["client_id"] == client_id:
                try:
                    return socket.peerPort()
                except Exception:
                    pass
        return None

    def get_client(self, client_id):
        for info in self.clients.values():
            if info.get("client_id") == client_id:
                return info
        return None

    def _resolve_profile_id_for_client(self, info: dict) -> str:
        lpid = str((info or {}).get("launch_profile_id") or "").strip()
        if lpid:
            return lpid
        bm = getattr(self, "_browser_model", None)
        if bm is not None and callable(getattr(bm, "match_client_to_profile", None)):
            try:
                mp = bm.match_client_to_profile(info)
                if isinstance(mp, dict) and mp.get("id"):
                    return str(mp["id"]).strip()
            except Exception:
                pass
        return ""

    def _find_client_os_hwnd(self, info: dict, *, strict_tagged_only: bool = False):
        """
        定位在线浏览器客户端对应的 OS 窗口句柄（HWND）。
        - strict_tagged_only=True（工位自动贴合/缩放强制使用）：
          仅允许匹配窗口标题中明确携带插件唯一实例徽标 `[{instance_id}` 的窗口，
          证明该窗口确实安装了 FlowCue 插件且当前激活标签页停留在生成任务页；
          严禁回退按 profile_dir / pid / email 盲猜，彻底杜绝误抓看表格/看文档/未装插件的普通浏览器！
        """
        try:
            from services import browser_closer as bc
            pid = info.get("browser_pid")
            iid = str(info.get("instance_id") or "").strip()
            iname = str(info.get("instance_name") or "").strip()
            profile_dir = str(info.get("profile_dir") or "").strip()
            user_data_dir = str(info.get("user_data_dir") or "").strip()
            if iid:
                tagged = bc.find_windows_by_title_token(f"[{iid}")
                if tagged:
                    return tagged[0]
            if strict_tagged_only:
                return None
            if iname:
                named = bc.find_windows_by_title_token(f" {iname}]")
                if len(named) == 1:
                    return named[0]
            if profile_dir:
                pwins = bc.find_windows_by_profile_dir(profile_dir, user_data_dir)
                if len(pwins) == 1:
                    return pwins[0]
            if pid:
                wins = bc.find_windows_by_pid(pid)
                if len(wins) == 1:
                    return wins[0]
            if info.get("email"):
                hwnds, _, _ = bc.find_windows_for_email(info.get("email"))
                if hwnds:
                    return hwnds[0]
        except Exception as e:
            logger.warning(f"查找浏览器窗口句柄失败: {e}")
        return None

    def force_drop_client(self, client_id: str) -> bool:
        """强制踢掉已无响应/僵尸的在线客户端记录并释放关联工位与实例守卫。"""
        cid = str(client_id or "").strip()
        if not cid:
            return False
        target_sock = None
        target_info = None
        for sock, info in list(self.clients.items()):
            if str(info.get("client_id") or "").strip() == cid:
                target_sock = sock
                target_info = info
                break
        if target_sock is None or target_info is None:
            return False
        self.clients.pop(target_sock, None)
        self._cleanup_flow_chunk_uploads(target_sock)
        try:
            if hasattr(target_sock, "close") and callable(target_sock.close):
                target_sock.close()
        except Exception:
            pass
        try:
            from services.browser_dock_manager import get_browser_dock_manager
            from services.browser_coordinator import get_profile_instance_guard

            get_browser_dock_manager().mark_client_disconnected(cid, grace_sec=0.0)
            get_profile_instance_guard().mark_closed(client_id=cid)
        except Exception:
            pass
        self._dock_heal_attempts.pop(cid, None)
        try:
            self.client_disconnected_signal.emit(cid)
        except Exception:
            pass
        iid = target_info.get("instance_id")
        cur_group = self._platform_group(target_info)
        base_cid = self._group_base_client_id(iid, cur_group) if iid else iid
        if iid and cid == base_cid:
            for other in self.clients.values():
                if other.get("instance_id") == iid and self._platform_group(other) == cur_group:
                    other["client_id"] = base_cid
                    other["secondary_tab"] = False
                    self.client_updated_signal.emit(other)
                    break
        logger.info(f"🧹 已强制清理无响应客户端: {cid}")
        return True

    def _recover_unhealthy_sidecar(self) -> bool:
        """检测并自动重启停摆的 Sidecar 事件循环，彻底释放僵尸连接与阻塞端口。"""
        eng = self._sidecar_engine
        if eng is None:
            return False
        healthy = True
        try:
            if hasattr(eng, "is_loop_healthy"):
                healthy = bool(eng.is_loop_healthy(max_stale_sec=15.0))
        except Exception:
            healthy = False
        if healthy:
            return False
        logger.warning("⚠️ 检测到插件 Sidecar 事件循环停摆，正在自动重启桥接服务并清理僵尸连接...")
        self._cleanup_flow_chunk_uploads(None)
        stale_cids = []
        for sock, info in list(self.clients.items()):
            cid = str(info.get("client_id") or "").strip()
            if cid:
                stale_cids.append(cid)
            try:
                if hasattr(sock, "close") and callable(sock.close):
                    sock.close()
            except Exception:
                pass
        self.clients.clear()
        self._dock_heal_attempts.clear()
        for cid in stale_cids:
            try:
                from services.browser_coordinator import get_profile_instance_guard
                get_profile_instance_guard().mark_closed(client_id=cid)
            except Exception:
                pass
            try:
                self.client_disconnected_signal.emit(cid)
            except Exception:
                pass
        try:
            from services.browser_dock_manager import get_browser_dock_manager
            get_browser_dock_manager().prune_stale_non_wave_slots(set())
        except Exception:
            pass
        try:
            eng.stop()
        except Exception:
            pass
        try:
            if hasattr(eng, "force_close_sockets"):
                eng.force_close_sockets()
        except Exception:
            pass
        self._sidecar_engine = None
        self.servers.clear()
        try:
            self.start()
        except Exception as exc:
            logger.error(f"Sidecar 自动重启失败: {exc}")
        return True

    def _on_dock_self_heal_tick(self):
        """每 6 秒轻量自愈巡检：检测 Sidecar 事件循环健康度、兜底清空积压队列，并对未校验工位补发校准。"""
        if self._sidecar_engine is not None:
            if self._recover_unhealthy_sidecar():
                return
        with self._inbound_lock:
            has_pending = bool(self._inbound_queue) and not self._inbound_drain_scheduled
        if has_pending:
            self._drain_inbound_queue()
        if not self.clients:
            return
        try:
            from services.browser_dock_manager import get_browser_dock_manager

            dock = get_browser_dock_manager()
            if dock is None or not dock.enabled:
                return
            unverified = dock.get_unverified_slots(stale_after_sec=4.5)
            for entry in unverified:
                cid = str(entry.get("client_id") or "").strip()
                if not cid or self.get_client(cid) is None:
                    continue
                cnt = int(self._dock_heal_attempts.get(cid, 0) or 0)
                if cnt >= 5:
                    continue
                self._dock_heal_attempts[cid] = cnt + 1
                self.snap_and_zoom_client(cid, allow_assign=False, raise_no_activate=True, retries=False)
        except Exception:
            pass

    def _snap_client_hwnd_to_rect(self, info: dict, rect, *, slot_idx: int | None = None, raise_no_activate: bool = True) -> bool:
        """将浏览器窗口无置顶贴合到固定工位矩形 (x, y, w, h)；真实 GUI 下放到后台 Win32 线程，绝不卡死主线程。"""
        if not info or not rect or len(rect) != 4:
            return False
        import os as _os
        from PyQt6.QtCore import QCoreApplication

        def _do_snap():
            try:
                from services import browser_closer as bc
                from services.browser_dock_manager import get_browser_dock_manager

                hwnd = self._find_client_os_hwnd(info, strict_tagged_only=True)
                if hwnd is None:
                    return False
                if slot_idx is not None:
                    try:
                        get_browser_dock_manager().update_hwnd(slot_idx, int(hwnd))
                    except Exception:
                        pass
                return bool(
                    bc.snap_window_to_rect(
                        hwnd,
                        int(rect[0]),
                        int(rect[1]),
                        int(rect[2]),
                        int(rect[3]),
                        raise_no_activate=raise_no_activate,
                    )
                )
            except Exception as e:
                logger.warning(f"工位窗口贴合失败: {e}")
                return False

        if QCoreApplication.instance() is not None and _os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            try:
                from services import browser_closer as bc

                return bc.submit_win32_window_job(_do_snap)
            except Exception:
                pass
        return _do_snap()

    def _on_client_profile_fetched(self, client_id: str):
        cid = str(client_id or "").strip()
        if not cid:
            return
        try:
            from services.browser_dock_manager import get_browser_dock_manager

            dock = get_browser_dock_manager()
            if dock is not None and dock.enabled and self.get_client(cid) is not None:
                self.snap_and_zoom_client(cid, allow_assign=False, raise_no_activate=True, retries=False)
        except Exception:
            pass

    def snap_and_zoom_client(
        self,
        client_id: str,
        *,
        allow_assign: bool = True,
        raise_no_activate: bool = True,
        retries: bool = True,
    ) -> dict:
        """
        将已安装并激活插件、停留在生成任务页（或已由任务调度器分配工位）的浏览器贴合至固定工位并缩放。
        硬性保护：绝不碰未安装插件、未激活插件、或停留在表格/文档等非生成页面的普通浏览器！
        """
        info = self.get_client(client_id)
        if not info:
            return {"docked": False, "zoomed": False, "slot_index": None, "rect": None, "zoom": None}
        from services.browser_dock_manager import get_browser_dock_manager

        dock = get_browser_dock_manager()
        if dock is None or not dock.enabled:
            return {"docked": False, "zoomed": False, "slot_index": None, "rect": None, "zoom": None}

        pid = self._resolve_profile_id_for_client(info)
        iid = str(info.get("instance_id") or "").strip()
        plat = str(info.get("platform") or "").strip().lower()
        cur_url = str(info.get("url") or "").strip()

        existing_slot = None
        if hasattr(dock, "get_slot_for_client"):
            existing_slot = dock.get_slot_for_client(client_id)
        if existing_slot is None and pid and hasattr(dock, "get_slot_for_profile"):
            existing_slot = dock.get_slot_for_profile(pid)
        has_managed_slot = bool(existing_slot and str(existing_slot.get("owner_id") or "").strip())

        if not iid and not has_managed_slot:
            return {"docked": False, "zoomed": False, "slot_index": None, "rect": None, "zoom": None, "reason": "no_plugin_instance"}
        if cur_url and not is_task_generation_url(cur_url) and not has_managed_slot:
            return {"docked": False, "zoomed": False, "slot_index": None, "rect": None, "zoom": None, "reason": "not_task_page"}

        zoom_factor = dock.zoom_factor
        if info.get("secondary_tab"):
            if has_managed_slot or (cur_url and is_task_generation_url(cur_url)):
                self.send_rpc_action(client_id, "set_tab_zoom", {"zoom": zoom_factor, "docked": True})
                return {"docked": False, "zoomed": True, "slot_index": None, "rect": None, "zoom": zoom_factor}
            return {"docked": False, "zoomed": False, "slot_index": None, "rect": None, "zoom": None, "reason": "secondary_unmanaged"}

        eff_allow_assign = bool(allow_assign)
        if eff_allow_assign and not pid and hasattr(dock, "has_unbound_wave_slot") and dock.has_unbound_wave_slot(plat):
            # 若存在尚未绑定的同平台波次预留槽，暂不给未解析出 profile_id 的早期 online 事件另开孤儿槽，
            # 避免 1 个浏览器重复占 2 个工位；调度器 ≤1s 内匹配到 (pid, cid) 后会立即合并并归位贴合。
            eff_allow_assign = False
        slot_idx, rect = dock.bind_client(
            client_id,
            profile_id=pid,
            instance_id=iid,
            platform=plat,
            allow_assign=eff_allow_assign,
        )
        if slot_idx is None or rect is None:
            return {"docked": False, "zoomed": False, "slot_index": None, "rect": None, "zoom": zoom_factor}

        info["dock_slot"] = slot_idx
        rect_dip = None
        if hasattr(dock, "get_slot_rect_dip"):
            try:
                dx, dy, dw, dh = dock.get_slot_rect_dip(slot_idx)
                rect_dip = {"left": int(dx), "top": int(dy), "width": int(dw), "height": int(dh)}
            except Exception:
                rect_dip = None
        rpc_params = {"zoom": zoom_factor, "docked": True, "slot_index": int(slot_idx)}
        if rect_dip is not None:
            rpc_params["rect_dip"] = rect_dip
        if hasattr(dock, "mark_layout_sent"):
            dock.mark_layout_sent(slot_idx)
        self.send_rpc_action(client_id, "set_tab_zoom", rpc_params)
        snapped = self._snap_client_hwnd_to_rect(info, rect, slot_idx=slot_idx, raise_no_activate=raise_no_activate)
        if retries:
            QTimer.singleShot(
                350,
                lambda cid=client_id, r=rect, si=slot_idx: (
                    self._snap_client_hwnd_to_rect(self.get_client(cid), r, slot_idx=si, raise_no_activate=raise_no_activate)
                    if self.get_client(cid) else None
                ),
            )
            QTimer.singleShot(
                1200,
                lambda cid=client_id, r=rect, si=slot_idx: (
                    self._snap_client_hwnd_to_rect(self.get_client(cid), r, slot_idx=si, raise_no_activate=raise_no_activate)
                    if self.get_client(cid) else None
                ),
            )
        return {"docked": True, "zoomed": True, "snapped": snapped, "slot_index": slot_idx, "rect": rect, "zoom": zoom_factor}

    def tile_all_online_clients(self, *, raise_no_activate: bool = True) -> tuple[int, int]:
        """
        一键整理并校准当前**已绑定受管工位**的在线生成浏览器（allow_assign=False）：
        严格跳过未安装插件、未激活插件、非受管手动浏览、以及停留在表格/文档等非生成页面的窗口！
        返回 (成功归位数, 跳过或超出上限数)。
        """
        online = list(self.get_online_clients() or [])
        try:
            from services.browser_dock_manager import get_browser_dock_manager

            dock = get_browser_dock_manager()
            if dock is not None and hasattr(dock, "prune_stale_non_wave_slots"):
                dock.prune_stale_non_wave_slots(
                    {str(c.get("client_id") or "").strip() for c in online if c.get("client_id")}
                )
        except Exception:
            pass
        tiled = 0
        overflow = 0
        for info in online:
            cid = str(info.get("client_id") or "").strip()
            if not cid:
                continue
            res = self.snap_and_zoom_client(cid, allow_assign=False, raise_no_activate=raise_no_activate, retries=False)
            if info.get("secondary_tab"):
                continue
            if res.get("docked"):
                tiled += 1
            else:
                overflow += 1
        return tiled, overflow

    def _focus_client_os_window(self, info, flash=True):
        """Finds the OS window for a connected browser client and brings it to front off the GUI thread."""
        import os as _os
        from PyQt6.QtCore import QCoreApplication

        def _do_focus():
            try:
                from services import browser_closer as bc
                target = self._find_client_os_hwnd(info)
                if target is not None:
                    bc.bring_window_to_front(target, flash=flash, allow_attach_input=False)
                    return True
            except Exception as e:
                logger.warning(f"定位浏览器窗口失败: {e}")
            return False

        if QCoreApplication.instance() is not None and _os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            try:
                from services import browser_closer as bc
                return bc.submit_win32_window_job(_do_focus)
            except Exception:
                pass
        return _do_focus()

    def locate_client(self, client_id, seconds=10):
        """
        定位浏览器：
        1) 插件端：激活该标签页、窗口切到前台、页面显示红色横幅、标题闪烁 📍
        2) 系统端：立即 + 150ms + 550ms 按浏览器主进程 PID/标题徽标找到窗口并强制置顶
        返回 (ok, message)
        """
        info = self.get_client(client_id)
        if not info:
            return False, "浏览器未连接"
        self.send_rpc_action(client_id, "locate_browser", {"seconds": seconds})
        self._focus_client_os_window(info, flash=True)

        from PyQt6.QtCore import QTimer
        QTimer.singleShot(150, lambda: self._focus_client_os_window(info, flash=True))
        QTimer.singleShot(550, lambda: self._focus_client_os_window(info, flash=True))
        prof = info.get("profile") or ""
        return True, f"已发送定位指令{('（' + prof + '）') if prof else ''}，该浏览器窗口会切到最前并显示红色横幅"

    def cruise_activate_client(self, client_id):
        """
        全局巡航/上传唤醒单个浏览器：
        - Muse 或启用了全局固定工位时：绝不置顶、不抢占 OS 焦点，仅发送静默 locate_browser；
          仅在尚未通过 layout_verified 校验时执行单次无焦点工位归位（移除重试风暴与 OS 置顶回退）。
        - 未启用固定工位且非 Muse 时：沿用展开前置唤醒逻辑（后台 Win32 线程，零 AttachThreadInput）。
        返回 (ok, message)
        """
        info = self.get_client(client_id)
        if not info:
            return False, "浏览器未连接"
        is_muse = self._platform_group(info) == "muse"
        dock_enabled = False
        dock = None
        try:
            from services.browser_dock_manager import get_browser_dock_manager
            dock = get_browser_dock_manager()
            dock_enabled = bool(dock is not None and dock.enabled)
        except Exception:
            dock_enabled = False

        if is_muse or dock_enabled:
            self.send_rpc_action(client_id, "locate_browser", {"seconds": 2, "silent": True, "no_window_focus": True})
            if dock_enabled and not info.get("layout_verified"):
                res = self.snap_and_zoom_client(
                    client_id,
                    allow_assign=False,
                    raise_no_activate=True,
                    retries=False,
                )
                slot_idx = res.get("slot_index")
                if res.get("docked") and slot_idx is not None:
                    return True, f"已归位工位 #{slot_idx + 1} 并静默唤醒（不置顶）"
            return True, "已静默唤醒标签页（不抢占焦点）"

        self.send_rpc_action(client_id, "locate_browser", {"seconds": 2, "silent": True})
        self._focus_client_os_window(info, flash=False)
        return True, "已展开并置顶"

    def set_instance_name(self, client_id, name):
        info = self.get_client(client_id)
        if info is not None:
            info["instance_name"] = (name or "").strip()
            self.client_updated_signal.emit(info)
        return self.send_rpc_action(client_id, "set_instance_name", {"name": name or ""})
