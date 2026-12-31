# -*- coding: utf-8 -*-
"""
Local loopback IPC bridge between running FlowCue GUI and out-of-process MCP servers.
Allows AI clients (Antigravity / Codex / Muse) to trigger instant hot-refreshes in the
active FlowCue desktop window without restarting the application.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import sys
import requests
if os.environ.get("FLOWCUE_HEADLESS") == "1" and "PyQt6" not in sys.modules:
    class QObject:  # type: ignore[no-redef]
        def __init__(self, parent=None):
            pass
    def pyqtSignal(*_args, **_kwargs):  # type: ignore[no-redef]
        return None
else:
    from PyQt6.QtCore import QObject, pyqtSignal

from version import __version__

BRIDGE_FILE_NAME = ".mcp_bridge.json"
DEFAULT_BRIDGE_PORT = 18189


def get_bridge_file_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / BRIDGE_FILE_NAME


def read_bridge_info(data_dir: Path | str) -> dict | None:
    p = get_bridge_file_path(data_dir)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _loopback_session() -> requests.Session:
    """Returns a requests.Session that bypasses OS/env HTTP proxies for 127.0.0.1 loopback IPC."""
    sess = requests.Session()
    sess.trust_env = False
    return sess


def probe_running_gui(data_dir: Path | str, timeout: float = 1.2) -> dict:
    info = read_bridge_info(data_dir)
    if not info or not info.get("port"):
        return {"online": False, "port": None, "pid": None, "version": None}
    port = int(info["port"])
    sess = _loopback_session()
    try:
        resp = sess.get(f"http://127.0.0.1:{port}/health", timeout=timeout)
        if resp.status_code == 200:
            body = resp.json()
            if body.get("ok"):
                return {
                    "online": True,
                    "port": port,
                    "pid": body.get("pid"),
                    "version": body.get("version"),
                    "data_dir": body.get("data_dir"),
                }
    except Exception:
        pass
    finally:
        try:
            sess.close()
        except Exception:
            pass
    return {"online": False, "port": None, "pid": info.get("pid"), "version": info.get("version")}


def notify_running_gui(
    data_dir: Path | str,
    event: str,
    payload: dict | None = None,
    timeout: float = 1.5,
) -> tuple[bool, str]:
    info = read_bridge_info(data_dir)
    if not info or not info.get("port") or not info.get("token"):
        return False, "GUI bridge offline"
    port = int(info["port"])
    token = str(info["token"])
    sess = _loopback_session()
    try:
        resp = sess.post(
            f"http://127.0.0.1:{port}/notify",
            headers={
                "X-FlowCue-Bridge-Token": token,
                "Content-Type": "application/json",
            },
            json={"event": str(event or "refresh_all"), "payload": payload or {}},
            timeout=timeout,
        )
        if resp.status_code == 200:
            return True, "notified"
        return False, f"HTTP {resp.status_code}"
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            sess.close()
        except Exception:
            pass


class _BridgeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class MCPBridgeController(QObject):
    """Runs a localhost HTTP bridge inside MainWindow and emits Qt signals for live UI sync."""

    event_received = pyqtSignal(str, dict)

    def __init__(self, data_dir: Path | str, parent=None):
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        self.port: int = 0
        self._token: str = ""
        self._server: _BridgeHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._running = False

    def is_running(self) -> bool:
        return bool(self._running and self._server is not None)

    def start(self, preferred_port: int = DEFAULT_BRIDGE_PORT) -> bool:
        if self.is_running():
            return True
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._token = secrets.token_hex(24)
        controller = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A003
                return

            def _send_json(self, code: int, obj: dict):
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _is_valid_loopback_host(self) -> bool:
                raw_host = str(self.headers.get("Host") or "").strip().lower()
                if not raw_host:
                    return True
                if raw_host.startswith("[::1]"):
                    rest = raw_host[5:]
                    return rest == "" or (rest.startswith(":") and rest[1:].isdigit())
                host_only = raw_host.split(":", 1)[0]
                return host_only in ("127.0.0.1", "localhost")

            def do_GET(self):  # noqa: N802
                if not self._is_valid_loopback_host():
                    self._send_json(403, {"ok": False, "error": "Forbidden Host"})
                    return
                if self.path.split("?", 1)[0] == "/health":
                    self._send_json(200, {
                        "ok": True,
                        "pid": os.getpid(),
                        "port": controller.port,
                        "data_dir": str(controller.data_dir.resolve()),
                        "version": __version__,
                    })
                    return
                self._send_json(404, {"ok": False, "error": "Not found"})

            def do_POST(self):  # noqa: N802
                if not self._is_valid_loopback_host():
                    self._send_json(403, {"ok": False, "error": "Forbidden Host"})
                    return
                if self.path.split("?", 1)[0] != "/notify":
                    self._send_json(404, {"ok": False, "error": "Not found"})
                    return
                hdr_tok = self.headers.get("X-FlowCue-Bridge-Token", "")
                if not secrets.compare_digest(hdr_tok, controller._token):
                    self._send_json(403, {"ok": False, "error": "Invalid token"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0") or 0)
                except ValueError:
                    self._send_json(400, {"ok": False, "error": "Invalid Content-Length"})
                    return
                if length < 0:
                    self._send_json(400, {"ok": False, "error": "Invalid Content-Length"})
                    return
                if length > 1024 * 1024:
                    self._send_json(413, {"ok": False, "error": "Payload too large"})
                    return
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8"))
                except Exception:
                    self._send_json(400, {"ok": False, "error": "Invalid JSON"})
                    return
                event = str(data.get("event") or "refresh_all")
                payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
                controller.event_received.emit(event, payload)
                self._send_json(200, {"ok": True, "event": event})

        srv = None
        for p in (int(preferred_port), 0):
            try:
                srv = _BridgeHTTPServer(("127.0.0.1", p), Handler)
                break
            except OSError:
                srv = None
        if srv is None:
            return False

        self._server = srv
        self.port = int(srv.server_address[1])
        self._running = True

        bridge_info = {
            "pid": os.getpid(),
            "port": self.port,
            "token": self._token,
            "data_dir": str(self.data_dir.resolve()),
            "version": __version__,
            "started_at": int(time.time()),
        }
        try:
            get_bridge_file_path(self.data_dir).write_text(
                json.dumps(bridge_info, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

        self._thread = threading.Thread(target=srv.serve_forever, name="FlowCueMCPBridge", daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._running = False
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            try:
                self._thread.join(timeout=1.5)
            except Exception:
                pass
        self._thread = None

        bf = get_bridge_file_path(self.data_dir)
        try:
            if bf.is_file():
                data = json.loads(bf.read_text(encoding="utf-8"))
                if int(data.get("pid") or -1) == os.getpid():
                    bf.unlink()
        except Exception:
            pass
