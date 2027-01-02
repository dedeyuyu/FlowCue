# -*- coding: utf-8 -*-
"""Regression tests for FlowCue security audit fixes."""
from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import MagicMock, patch
import zipfile

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from backend.async_plugin_gateway import AsyncPluginGateway, _is_allowed_flow_download_url
from backend.event_bus import UIEventBus
from backend.headless_browser_ops import build_headless_launch_cmd, validate_browser_exe_path
from backend.server import _is_valid_loopback_host, create_app, is_allowed_ui_ws_origin
from backend.state_db import PathGuard, StateDB
from models.agy_config import resolve_agy_binary
from models.creative_atlas_model import CreativeAtlasModel
from services.colab_comfy_client import _SafeBridgeRedirectHandler, normalize_comfy_url
from services.colab_deploy_scripts import generate_colab_deploy_cell


def test_host_and_origin_guards():
    assert _is_valid_loopback_host("127.0.0.1:18190")
    assert _is_valid_loopback_host("localhost:5173")
    assert _is_valid_loopback_host("[::1]:18190")
    assert not _is_valid_loopback_host("evil.com")
    assert not _is_valid_loopback_host("evil.com@127.0.0.1:18190")
    assert not _is_valid_loopback_host("testserver", client_host="127.0.0.1")
    assert _is_valid_loopback_host("testserver", client_host="testclient")

    assert is_allowed_ui_ws_origin("")
    assert is_allowed_ui_ws_origin("http://127.0.0.1:18190")
    assert is_allowed_ui_ws_origin("http://localhost:5173")
    assert not is_allowed_ui_ws_origin("null")
    assert not is_allowed_ui_ws_origin("file://")
    assert not is_allowed_ui_ws_origin("https://evil.example.com")


def test_core_token_cors_and_ws_auth(tmp_path: Path):
    token = "test-secret-token-123456"
    app = create_app(data_dir=tmp_path, ws_ports=(), start_gateway=False, api_token=token)
    with TestClient(app) as client:
        # DNS rebinding Host rejected
        r_bad_host = client.get("/api/health", headers={"Host": "evil.attacker.com"})
        assert r_bad_host.status_code == 403
        assert r_bad_host.headers.get("x-content-type-options") == "nosniff"
        assert r_bad_host.headers.get("x-frame-options") == "DENY"

        # Unauthenticated /api/health is minimized
        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        hdata = r_health.json()
        assert hdata["ok"] is True
        assert "data_dir" not in hdata
        assert "pid" not in hdata
        assert "gateway" not in hdata

        # Authenticated /api/health includes details
        r_health_auth = client.get("/api/health", headers={"X-FlowCue-Core-Token": token})
        assert r_health_auth.status_code == 200
        assert "data_dir" in r_health_auth.json()

        # Protected API rejects missing or wrong token
        assert client.get("/api/system/status").status_code == 403
        assert client.get("/api/system/status", headers={"X-FlowCue-Core-Token": "wrong"}).status_code == 403
        r_ok = client.get("/api/system/status", headers={"X-FlowCue-Core-Token": token})
        assert r_ok.status_code == 200
        assert r_ok.headers.get("referrer-policy") == "no-referrer"

        # CORS must not allow null origin or credentials=true
        r_cors_null = client.options(
            "/api/system/status",
            headers={
                "Origin": "null",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert r_cors_null.headers.get("access-control-allow-origin") != "null"
        assert r_cors_null.headers.get("access-control-allow-credentials") != "true"

        # job_id traversal blocked at router
        r_trav = client.get("/api/ai-queue/..%2Fsecret/log", headers={"X-FlowCue-Core-Token": token})
        assert r_trav.status_code in (400, 404)
        r_bad_jid = client.get("/api/ai-queue/bad.id!/log", headers={"X-FlowCue-Core-Token": token})
        assert r_bad_jid.status_code == 400

        # HeadlessAgyRunner.get_job_log blocks traversal directly
        secret_file = tmp_path / "secret.log"
        secret_file.write_text("TOP_SECRET", encoding="utf-8")
        assert app.state.ctx.agy_runner.get_job_log("../secret") == ""

        # WebSocket rejects disallowed origin
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(f"/ws/ui?token={token}", headers={"origin": "https://evil.example.com"}):
                pass

        # WebSocket rejects missing token
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/ui"):
                pass

        # WebSocket accepts valid token + loopback origin
        with client.websocket_connect(f"/ws/ui?token={token}", headers={"origin": "http://127.0.0.1:18190"}) as ws:
            hello = ws.receive_json()
            assert hello["type"] == "hello"


def test_executable_path_validation(tmp_path: Path):
    fake_cmd = tmp_path / "cmd.exe"
    fake_cmd.write_bytes(b"MZ")
    fake_ps = tmp_path / "powershell.exe"
    fake_ps.write_bytes(b"MZ")
    fake_sh = tmp_path / "browser.bat"
    fake_sh.write_text("echo hi", encoding="utf-8")

    # resolve_agy_binary must ignore cmd.exe
    assert resolve_agy_binary(str(fake_cmd)) != str(fake_cmd)

    # validate_browser_exe_path blocks LOLBins, UNC, non-exe
    with pytest.raises(ValueError):
        validate_browser_exe_path(str(fake_cmd))
    with pytest.raises(ValueError):
        validate_browser_exe_path(str(fake_ps))
    with pytest.raises(ValueError):
        validate_browser_exe_path(r"\\evil-server\share\chrome.exe")
    if sys.platform == "win32":
        with pytest.raises(ValueError):
            validate_browser_exe_path(str(fake_sh))
    with pytest.raises(ValueError):
        build_headless_launch_cmd({"exe_path": str(fake_cmd)}, "https://labs.google")


def test_path_guard_blocks_sensitive_and_system_roots(tmp_path: Path):
    db = StateDB(tmp_path / "state.db")
    try:
        guard = PathGuard(db, tmp_path / "data")
        if os.name == "nt":
            guard.register_root("C:\\", persist=False)
            guard.register_root("C:\\Windows", persist=False)
            guard.register_root("C:\\Program Files", persist=False)
            assert not guard.is_allowed_path("C:\\Windows\\System32\\drivers\\etc\\hosts")[0]
        guard.register_root(Path.home(), persist=False)
        guard.register_root(Path.home() / ".ssh", persist=False)
        assert not guard.is_allowed_path(Path.home() / ".ssh" / "id_rsa")[0]

        ok_dir = tmp_path / "project_ok"
        ok_dir.mkdir()
        guard.register_root(ok_dir, persist=False)
        assert guard.is_allowed_path(ok_dir / "video.mp4", require_media_ext=True)[0]
    finally:
        db.close()


def test_atlas_import_zip_rejects_symlinks_and_traversal(tmp_path: Path):
    atlas_root = tmp_path / "atlas"
    model = CreativeAtlasModel(atlas_root)
    model.ensure_initialized()

    zip_path = tmp_path / "evil.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        # Symlink entry
        sym = zipfile.ZipInfo("cards/c1/card.json")
        sym.external_attr = (0o120777 << 16)
        zf.writestr(sym, "/etc/passwd")
        # Traversal entry
        zf.writestr("cards/c1/../../escaped.txt", "boom")
        # Absolute path entry
        zf.writestr("C:/evil.txt", "boom")

    count = model.import_cards_zip(zip_path)
    assert count == 0
    assert not (tmp_path / "escaped.txt").exists()
    assert not (atlas_root / "cards" / "c1" / "card.json").exists()


def test_colab_ssrf_and_deploy_hmac():
    assert normalize_comfy_url("https://abc-123.trycloudflare.com") == "https://abc-123.trycloudflare.com"
    assert normalize_comfy_url("http://127.0.0.1:8188") == "http://127.0.0.1:8188"
    for bad in (
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/",
        "https://metadata.goog/",
        "http://0.0.0.0:8188",
        "http://example.com",
        "https://user:pass@abc.trycloudflare.com",
        "file:///etc/passwd",
    ):
        with pytest.raises(ValueError):
            normalize_comfy_url(bad)

    # Redirect handler strips X-Bridge-Token across origins
    import urllib.request
    handler = _SafeBridgeRedirectHandler()
    orig_req = urllib.request.Request(
        "https://node-a.trycloudflare.com/prompt",
        headers={"X-Bridge-Token": "tok-abc"},
    )
    new_req = handler.redirect_request(
        orig_req, None, 302, "Found", {}, "https://node-b.trycloudflare.com/prompt"
    )
    assert new_req is not None
    all_hdrs = {k.lower() for k in list(new_req.headers.keys()) + list(new_req.unredirected_hdrs.keys())}
    assert "x-bridge-token" not in all_hdrs

    # Generated cf_bridge.py uses hmac.compare_digest
    cell_code, _tok = generate_colab_deploy_cell("h3_pika_hybrid_int8")
    assert "hmac.compare_digest" in cell_code


def test_gateway_download_rejects_untrusted_redirect(tmp_path: Path):
    assert _is_allowed_flow_download_url("https://flow.google.com/media/a.mp4")
    assert not _is_allowed_flow_download_url("http://flow.google.com/media/a.mp4")
    assert not _is_allowed_flow_download_url("https://evil.example.com/a.mp4")

    db = StateDB(tmp_path / "gw.db")
    try:
        guard = PathGuard(db, tmp_path)
        gw = AsyncPluginGateway(UIEventBus(), guard, ports=())
        sent: list[dict] = []

        async def fake_send(_ws, payload):
            sent.append(payload)

        gw._send_json = fake_send  # type: ignore[method-assign]
        target = tmp_path / "out.mp4"

        mock_resp = MagicMock()
        mock_resp.status_code = 302
        mock_resp.headers = {"Location": "https://evil.example.com/steal.mp4"}

        with patch("requests.get", return_value=mock_resp) as m_get:
            asyncio.run(gw._handle_flow_desktop_download(
                MagicMock(),
                {
                    "request_id": "r1",
                    "url": "https://flow.google.com/video/1",
                    "target_path": str(target),
                },
            ))
        assert m_get.call_count == 1
        assert m_get.call_args.kwargs.get("allow_redirects") is False
        assert sent and sent[0]["success"] is False
        assert not target.exists()
    finally:
        db.close()
