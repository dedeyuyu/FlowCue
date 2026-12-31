# -*- coding: utf-8 -*-
"""
Zero-PyQt6 Local Loopback MCP Bridge for FlowCue-Core v3.0.
Protocol-compatible with Classic `services/mcp_bridge_server.py`:
  - Writes `.mcp_bridge.json` in `data_dir` with `{pid, port, token, data_dir, version, started_at}`
  - Listens on `127.0.0.1:18189` (fallback to ephemeral port 0 if busy)
  - `GET /health` & `POST /notify` (validates `X-FlowCue-Bridge-Token` and loopback `Host`)
  - Reloads affected in-memory CoreContext models and publishes `mcp_event` to `/ws/ui`
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import secrets
import threading
import time
from typing import Any

from backend import __version__ as CORE_VERSION
from version import __version__ as LEGACY_VERSION

logger = logging.getLogger(__name__)

BRIDGE_FILE_NAME = ".mcp_bridge.json"
V3_COEXIST_BRIDGE_FILE_NAME = ".mcp_bridge_v3.json"
DEFAULT_BRIDGE_PORT = 18189


def get_bridge_file_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / BRIDGE_FILE_NAME


class _BridgeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class HeadlessMCPBridge:
    """Thread-safe loopback HTTP bridge between FlowCue-MCP and FlowCue-Core v3.0."""

    def __init__(self, data_dir: Path | str, ctx: Any) -> None:
        self.data_dir = Path(data_dir)
        self.ctx = ctx
        self.port: int = 0
        self._token: str = ""
        self._server: _BridgeHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._bridge_filename: str = BRIDGE_FILE_NAME
        self._coexistence_mode: bool = False

    def is_running(self) -> bool:
        return bool(self._running and self._server is not None)

    def _active_bridge_path(self) -> Path:
        return self.data_dir / self._bridge_filename

    def get_status(self) -> dict[str, Any]:
        return {
            "online": self.is_running(),
            "port": self.port if self.is_running() else 0,
            "pid": os.getpid(),
            "data_dir": str(self.data_dir.resolve()),
            "bridge_file": str(self._active_bridge_path().resolve()),
            "coexistence_mode": self._coexistence_mode,
            "version": LEGACY_VERSION,
            "core_version": CORE_VERSION,
        }

    def start(self, preferred_port: int = DEFAULT_BRIDGE_PORT) -> bool:
        if self.is_running():
            return True
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._token = secrets.token_hex(24)
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A003
                return

            def _send_json(self, code: int, obj: dict[str, Any]) -> None:
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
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

            def do_GET(self) -> None:  # noqa: N802
                if not self._is_valid_loopback_host():
                    self._send_json(403, {"ok": False, "error": "Forbidden Host"})
                    return
                if self.path.split("?", 1)[0] == "/health":
                    self._send_json(200, {
                        "ok": True,
                        "pid": os.getpid(),
                        "port": bridge.port,
                        "data_dir": str(bridge.data_dir.resolve()),
                        "version": LEGACY_VERSION,
                        "core_version": CORE_VERSION,
                    })
                    return
                self._send_json(404, {"ok": False, "error": "Not found"})

            def do_POST(self) -> None:  # noqa: N802
                if not self._is_valid_loopback_host():
                    self._send_json(403, {"ok": False, "error": "Forbidden Host"})
                    return
                if self.path.split("?", 1)[0] != "/notify":
                    self._send_json(404, {"ok": False, "error": "Not found"})
                    return
                hdr_tok = self.headers.get("X-FlowCue-Bridge-Token", "")
                try:
                    length = int(self.headers.get("Content-Length", "0") or 0)
                except ValueError:
                    self._send_json(400, {"ok": False, "error": "Invalid Content-Length"})
                    return
                if length < 0 or length > 1024 * 1024:
                    self._send_json(413 if length > 0 else 400, {"ok": False, "error": "Invalid Content-Length"})
                    return
                raw = self.rfile.read(length) if length > 0 else b"{}"
                if not secrets.compare_digest(hdr_tok, bridge._token):
                    self._send_json(403, {"ok": False, "error": "Invalid token"})
                    return
                try:
                    data = json.loads(raw.decode("utf-8"))
                except Exception:
                    self._send_json(400, {"ok": False, "error": "Invalid JSON"})
                    return
                event = str(data.get("event") or "refresh_all")
                payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
                bridge._handle_event(event, payload)
                self._send_json(200, {"ok": True, "event": event})

        srv = None
        self._coexistence_mode = False
        self._bridge_filename = BRIDGE_FILE_NAME
        try:
            srv = _BridgeHTTPServer(("127.0.0.1", int(preferred_port)), Handler)
        except OSError:
            # Port 18189 is occupied (likely Classic 2.1.47 running): enter coexistence mode
            # and write .mcp_bridge_v3.json so Classic's .mcp_bridge.json is NEVER overwritten!
            self._coexistence_mode = True
            self._bridge_filename = V3_COEXIST_BRIDGE_FILE_NAME
            try:
                srv = _BridgeHTTPServer(("127.0.0.1", 0), Handler)
            except OSError:
                srv = None
        if srv is None:
            logger.warning("Failed to bind MCP loopback bridge on port %s", preferred_port)
            return False

        self._server = srv
        self.port = int(srv.server_address[1])
        self._running = True

        bridge_info = {
            "pid": os.getpid(),
            "port": self.port,
            "token": self._token,
            "data_dir": str(self.data_dir.resolve()),
            "coexistence_mode": self._coexistence_mode,
            "version": LEGACY_VERSION,
            "core_version": CORE_VERSION,
            "started_at": int(time.time()),
        }
        try:
            self._active_bridge_path().write_text(
                json.dumps(bridge_info, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("Failed writing %s: %s", self._bridge_filename, exc)

        self._thread = threading.Thread(target=srv.serve_forever, name="FlowCueV3MCPBridge", daemon=True)
        self._thread.start()
        if self._coexistence_mode:
            logger.info(
                "MCP loopback bridge in COEXISTENCE mode on http://127.0.0.1:%d (%s)",
                self.port,
                self._bridge_filename,
            )
        else:
            logger.info("MCP loopback bridge listening on http://127.0.0.1:%d", self.port)
        return True

    def _handle_event(self, event: str, payload: dict[str, Any]) -> None:
        """Reloads affected models in memory and broadcasts `mcp_event` over /ws/ui."""
        def _sync_and_emit() -> None:
            ctx = self.ctx
            ev = str(event or "refresh_all").strip().lower()
            try:
                if ev in ("refresh_all", "presets_changed"):
                    ctx.template_manager.load_all()
                if ev in ("refresh_all", "quick_review_changed"):
                    ctx.reload_quick_review_from_disk()
                    ctx.event_bus.publish_threadsafe("quick_review_suites_changed", {"source": "mcp", "payload": payload})
                if ev in ("refresh_all", "gpt_image_changed", "auto_image_changed"):
                    ctx.gpt_model.load()
                if ev in ("refresh_all", "bgm_changed", "music_changed"):
                    ctx.bgm_model.scan_tracks()
                if ev in ("refresh_all", "batch_changed"):
                    ctx.batch_model.load_all()
                if ev in ("refresh_all", "projects_changed", "story_changed", "atlas_changed"):
                    ctx.config_manager.load()
                    ctx.sync_authorized_roots()
            except Exception as exc:
                logger.warning("MCP bridge reload error for %s: %s", ev, exc)
            ctx.event_bus.publish_threadsafe("mcp_event", {"event": event, "payload": payload, "ts": time.time()})

        threading.Thread(target=_sync_and_emit, daemon=True, name="MCPBridgeSync").start()

    def stop(self) -> None:
        self._running = False
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        bp = self._active_bridge_path()
        try:
            if bp.is_file():
                data = json.loads(bp.read_text(encoding="utf-8"))
                if int(data.get("pid") or 0) == os.getpid():
                    bp.unlink(missing_ok=True)
        except Exception:
            pass
