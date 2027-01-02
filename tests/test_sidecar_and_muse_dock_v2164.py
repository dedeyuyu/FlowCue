# -*- coding: utf-8 -*-
"""
v2.1.64 Verification Tests:
  1. PluginSidecarEngine uses SelectorEventLoop on Windows, maintains loop heartbeat,
     handles live WS server_hello + ping/pong, detects stalled loop, and
     PluginServer._recover_unhealthy_sidecar() automatically recovers and accepts new WS clients.
  2. Muse strict serial cold-start rolling scheduler reserves ONLY 1 dock slot at a time
     (instead of greedily locking 4/4 slots on initial launch), and acquires the next slot
     only after the current Muse connects and becomes ready (page_ready=True).
  3. Automated wave_* schedulers reclaim unowned ("手动/未标记") dock slots instead of starving.
  4. Switching dock mode from full_8 down to right_4 prunes non-wave slots with idx >= 4,
     and describe_usage() only reports in-range slots.
  5. PluginServer.force_drop_client() purges unresponsive clients and emits client_disconnected_signal.
  6. muse-ui.js handles set_tab_zoom / setDockLayout + set_tab_zoom_response, and
     background.js tolerates Chromium minimum window width/height on narrow grid slots.
"""

import asyncio
import json
import os
import socket
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication

from models.browser_manager_model import BrowserManagerModel
from services.browser_dock_manager import (
    DOCK_MODE_FULL_8,
    DOCK_MODE_RIGHT_4,
    get_browser_dock_manager,
)
from services.browser_launcher import BrowserProfileLeaseManager, BrowserWaveScheduler
from services.plugin_server import PluginServer
from services.plugin_sidecar import PluginSidecarEngine

_APP_REF = None


def _app():
    global _APP_REF
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    _APP_REF = app
    return app


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _ws_probe(port: int, app) -> tuple[dict, dict]:
    import threading
    import websockets

    result: dict = {}

    def _worker():
        async def _run():
            async with asyncio.timeout(5):
                async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
                    hello = json.loads(await ws.recv())
                    await ws.send(json.dumps({"type": "ping"}))
                    pong = json.loads(await ws.recv())
                    return hello, pong

        try:
            result["value"] = asyncio.run(_run())
        except Exception as exc:
            result["error"] = exc

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    deadline = time.monotonic() + 6.0
    while t.is_alive() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    t.join(timeout=1.0)
    if "error" in result:
        raise result["error"]
    assert "value" in result, "WS probe timed out"
    return result["value"]


def test_1_sidecar_selector_loop_heartbeat_and_recovery():
    app = _app()
    port = _find_free_port()
    ps = PluginServer(port=port)
    ps.ports = [port]
    try:
        started = ps.start()
        assert started is True
        eng = ps._sidecar_engine
        assert eng is not None
        if sys.platform == "win32":
            assert isinstance(eng._loop, asyncio.SelectorEventLoop), f"Expected SelectorEventLoop, got {type(eng._loop)}"

        time.sleep(0.2)
        assert eng.is_loop_healthy(max_stale_sec=15.0) is True
        assert eng._last_loop_beat > 0.0

        hello, pong = _ws_probe(port, app)
        assert hello.get("type") == "server_hello" and hello.get("server") == "FlowCue"
        assert pong.get("type") == "pong" and pong.get("server") == "FlowCue"

        # Simulate stalled event loop heartbeat
        eng._last_loop_beat = time.monotonic() - 30.0
        assert eng.is_loop_healthy(max_stale_sec=15.0) is False

        recovered = ps._recover_unhealthy_sidecar()
        assert recovered is True
        assert ps._sidecar_engine is not None and ps._sidecar_engine is not eng
        assert ps._sidecar_engine.is_loop_healthy(max_stale_sec=15.0) is True

        hello2, pong2 = _ws_probe(port, app)
        assert hello2.get("type") == "server_hello" and hello2.get("server") == "FlowCue"
        assert pong2.get("type") == "pong"
        app.processEvents()
    finally:
        ps.stop()


def test_2_muse_serial_cold_start_reserves_one_slot_at_a_time():
    _app()
    os.environ["FLOWCUE_TEST_NO_WIN32_PRUNE"] = "1"
    dock = get_browser_dock_manager()
    dock.clear_all()
    dock.configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            bm = BrowserManagerModel(ws)
            profs = [
                bm.add_profile({
                    "browser_kind": "chrome",
                    "exe_path": r"C:\Fake\chrome.exe",
                    "user_data_dir": r"C:\Fake\MUSE_UD",
                    "profile_dir": f"Muse{i}",
                    "instance_id": f"FC-MS{i}",
                    "muse_url": "https://muse.ai/thread/new",
                })
                for i in range(1, 7)
            ]
            ps = MagicMock()
            online = []
            ps.get_online_clients = lambda platform=None: list(online)
            ps.get_all_clients = ps.get_online_clients
            ps.get_client = lambda cid: next((c for c in online if c.get("client_id") == cid), None)
            ps.close_client_browser = lambda cid: True
            ps.send_rpc_action = lambda *a, **kw: "req"
            ps.snap_and_zoom_client = lambda *a, **kw: {"docked": True}

            launched = []
            lm = BrowserProfileLeaseManager()
            sched = BrowserWaveScheduler(
                bm, ps, owner_label="故事视频(Muse)", lease_manager=lm, dock_manager=dock,
                launcher_fn=lambda p, url, **kw: (launched.append(p["id"]) or (True, "ok")),
                closer_fn=lambda p, _ps, cid: (True, "closed"),
            )
            try:
                ok = sched.start(
                    profs, wave_size=4, platform="muse", auto_close_wave=True,
                    stagger_sec=0.0, cooldown_sec=0.0, connect_timeout_sec=30.0, rolling_pool=True,
                )
                assert ok is True
                assert len(launched) == 1 and launched[0] == profs[0]["id"]
                snap1 = dock.snapshot()
                assert snap1["used_slots"] == 1 and snap1["free_slots"] == 3, (
                    f"Expected 1 reserved slot on Muse initial launch, got {snap1}"
                )

                # Connect #1 with page_ready=False -> still MUST NOT reserve slot #2
                online.append({
                    "client_id": "FC-MS1@muse",
                    "instance_id": "FC-MS1",
                    "launch_profile_id": profs[0]["id"],
                    "platform": "muse",
                    "page_ready": False,
                    "logged_in": True,
                })
                sched._poll_rolling_connections()
                assert len(launched) == 1
                assert dock.snapshot()["used_slots"] == 1

                # Now #1 becomes page_ready=True -> reserves slot #2 and launches #2
                online[0]["page_ready"] = True
                sched._poll_rolling_connections()
                assert len(launched) == 2 and launched[1] == profs[1]["id"]
                snap2 = dock.snapshot()
                assert snap2["used_slots"] == 2 and snap2["free_slots"] == 2, (
                    f"Expected 2 reserved slots after #1 ready, got {snap2}"
                )
            finally:
                sched.stop(silent=True)
    finally:
        dock.clear_all()
        os.environ.pop("FLOWCUE_TEST_NO_WIN32_PRUNE", None)


def test_3_unowned_slot_reclaim_and_shrink_mode_cleanup():
    _app()
    os.environ["FLOWCUE_TEST_NO_WIN32_PRUNE"] = "1"
    dock = get_browser_dock_manager()
    dock.clear_all()
    try:
        # Fill full_8 slots including slot 4 (gemini) then shrink to right_4
        dock.configure(enabled=True, mode=DOCK_MODE_FULL_8, zoom_pct=50)
        for i in range(4):
            dock.acquire_slot(f"unowned_{i}", owner_id="", platform="muse", client_id=f"u_{i}")
        dock.acquire_slot("unowned_gem", owner_id="", platform="gemini", client_id="u_gem")
        assert dock.get_slot_for_profile("unowned_gem") is not None

        dock.configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)
        assert dock.get_slot_for_profile("unowned_gem") is None
        assert dock.describe_usage() == "Muse×4"

        # Default available_slot_count is 0, but wave_* reclaimable count is 4
        assert dock.available_slot_count() == 0
        assert dock.available_slot_count(include_reclaimable_unowned=True) == 4

        # wave_* scheduler reclaims an unowned slot cleanly
        slot_idx, rect = dock.acquire_slot(
            "wave_prof_1", owner_id="wave_muse_1", owner_label="故事视频(Muse)", platform="muse"
        )
        assert slot_idx is not None and 0 <= slot_idx < 4 and rect is not None
        slot_info = dock.get_slot_for_profile("wave_prof_1")
        assert slot_info is not None and slot_info["owner_id"] == "wave_muse_1"

        # release_unowned_slots removes remaining 3 unowned slots and keeps wave_muse_1
        removed = dock.release_unowned_slots()
        assert removed == 3
        assert dock.snapshot()["used_slots"] == 1
        assert dock.get_slot_for_profile("wave_prof_1") is not None
    finally:
        dock.clear_all()
        dock.configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)
        os.environ.pop("FLOWCUE_TEST_NO_WIN32_PRUNE", None)


def test_4_force_drop_client_and_extension_zoom_handlers():
    _app()
    ps = PluginServer(port=0)
    disconnected = []
    ps.client_disconnected_signal.connect(lambda cid: disconnected.append(cid))

    fake_sock = MagicMock()
    ps.clients[fake_sock] = {
        "client_id": "FC-GHOST@muse",
        "instance_id": "FC-GHOST",
        "platform": "muse",
        "status": "idle",
    }
    assert ps.force_drop_client("FC-GHOST@muse") is True
    assert ps.get_client("FC-GHOST@muse") is None
    assert "FC-GHOST@muse" in disconnected
    assert fake_sock.close.called
    assert ps.force_drop_client("FC-MISSING@muse") is False

    from version import __version__ as APP_VERSION

    muse_js = (ROOT / "extension" / "injects" / "muse-ui.js").read_text(encoding="utf-8")
    assert 'sendToExtension("setDockLayout"' in muse_js
    assert 'action: "set_tab_zoom_response"' in muse_js
    assert f'const MUSE_SCRIPT_VERSION = "{APP_VERSION}";' in muse_js

    bg_js = (ROOT / "extension" / "background.js").read_text(encoding="utf-8")
    assert "widthOk" in bg_js and "heightOk" in bg_js
    assert f'const BG_SCRIPT_VERSION = "{APP_VERSION}";' in bg_js

    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == APP_VERSION


def test_5_story_video_min_valid_video_bytes_imported():
    import views.story_video_tab as svt
    assert isinstance(svt.MIN_VALID_VIDEO_BYTES, int) and svt.MIN_VALID_VIDEO_BYTES > 0
    # Verify _ensure_projects_indexed_for_scheduling handles a real-sized file without NameError
    with tempfile.TemporaryDirectory() as tmp:
        mp4 = Path(tmp) / "seg_01.mp4"
        mp4.write_bytes(b"\x00" * (svt.MIN_VALID_VIDEO_BYTES + 128))
        dummy = MagicMock()
        dummy.projects = [{
            "segments": [{"completed": False, "target_video_path": str(mp4)}],
            "completed_segments": 0,
            "pending_segments": 1,
        }]
        svt.StoryVideoTabWidget._ensure_projects_indexed_for_scheduling(dummy)
        assert dummy.projects[0]["segments"][0]["completed"] is True
        assert dummy.projects[0]["completed_segments"] == 1
        assert dummy.projects[0]["pending_segments"] == 0
