# -*- coding: utf-8 -*-
"""
v2.1.61 Verification Tests:
  1. All 9 fixed browser dock modes (right_4, left_4, right_6, left_6, right_8, left_8, full_8, full_12, full_16):
     exact slot counts, zero overlap, exact half/full work-area coverage, non-jumping shared right-half slots,
     ConfigManager persistence round-trip, and DockDashboardDialog mode switching to left_6 / full_16.
  2. Muse 7-day usage limit detection & guaranteed close + dock/rolling slot release + immediate next-account launch
     (even when client_id drifted or auto_close_wave=False).
  3. Muse strict serial cold-start loop: launches #1, waits until #1 connects + docks + becomes ready (page_ready=True),
     ONLY THEN launches #2.
  4. Story Video btn_rh_stop visual color/text feedback: idle muted gray -> active #DC2626 -> just stopped #475569 / "✓ 已停止".
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication

from models.browser_manager_model import BrowserManagerModel
from models.config_manager import ConfigManager
from services.browser_dock_manager import (
    DOCK_MODE_FULL_12,
    DOCK_MODE_FULL_16,
    DOCK_MODE_FULL_8,
    DOCK_MODE_LEFT_4,
    DOCK_MODE_LEFT_6,
    DOCK_MODE_LEFT_8,
    DOCK_MODE_RIGHT_4,
    DOCK_MODE_RIGHT_6,
    DOCK_MODE_RIGHT_8,
    compute_dock_slot_rects,
    get_browser_dock_manager,
    list_dock_modes,
)
from services.browser_launcher import BrowserProfileLeaseManager, BrowserWaveScheduler
from services.plugin_server import PluginServer


_APP_REF = None


def _app():
    global _APP_REF
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    _APP_REF = app
    return app


def _rects_overlap(a, b) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return not (ax + aw <= bx or bx + bw <= ax or ay + ah <= by or by + bh <= ay)


def test_1_nine_dock_modes_geometry_persistence_and_dashboard():
    app = _app()
    os.environ["FLOWCUE_TEST_NO_WIN32_PRUNE"] = "1"
    dock = get_browser_dock_manager()
    try:
        modes = list_dock_modes()
        assert len(modes) == 9, f"Expected 9 dock modes, got {len(modes)}"
        expected_caps = {
            DOCK_MODE_RIGHT_4: 4,
            DOCK_MODE_LEFT_4: 4,
            DOCK_MODE_RIGHT_6: 6,
            DOCK_MODE_LEFT_6: 6,
            DOCK_MODE_RIGHT_8: 8,
            DOCK_MODE_LEFT_8: 8,
            DOCK_MODE_FULL_8: 8,
            DOCK_MODE_FULL_12: 12,
            DOCK_MODE_FULL_16: 16,
        }
        wa = (0, 0, 2560, 1400)
        mid_x = 1280
        full_area = 2560 * 1400
        half_area = 1280 * 1400

        by_mode = {}
        for mode_key, want_cap in expected_caps.items():
            rects = compute_dock_slot_rects(mode_key, wa)
            by_mode[mode_key] = rects
            assert len(rects) == want_cap, f"{mode_key}: expected {want_cap} rects, got {len(rects)}"
            for i in range(len(rects)):
                assert rects[i][2] > 0 and rects[i][3] > 0
                if mode_key.startswith("right_"):
                    assert rects[i][0] >= mid_x, f"{mode_key} slot {i} crossed into left half"
                elif mode_key.startswith("left_"):
                    assert rects[i][0] + rects[i][2] <= mid_x, f"{mode_key} slot {i} crossed into right half"
                for j in range(i + 1, len(rects)):
                    assert not _rects_overlap(rects[i], rects[j]), f"{mode_key} overlap between {i} and {j}"
            tot = sum(w * h for _x, _y, w, h in rects)
            want_area = full_area if mode_key.startswith("full_") else half_area
            assert tot == want_area, f"{mode_key}: expected area {want_area}, got {tot}"

        # Switching right_N <-> full_2N preserves right-half slots identically
        assert by_mode[DOCK_MODE_FULL_8][:4] == by_mode[DOCK_MODE_RIGHT_4]
        assert by_mode[DOCK_MODE_FULL_12][:6] == by_mode[DOCK_MODE_RIGHT_6]
        assert by_mode[DOCK_MODE_FULL_16][:8] == by_mode[DOCK_MODE_RIGHT_8]

        # ConfigManager persistence round-trip for all 9 modes
        with tempfile.TemporaryDirectory() as tmp:
            for mode_key in expected_caps:
                cm = ConfigManager(Path(tmp))
                cm.browser_dock_mode = mode_key
                cm.save()
                cm2 = ConfigManager(Path(tmp))
                assert cm2.browser_dock_mode == mode_key, f"Round-trip failed for {mode_key}: got {cm2.browser_dock_mode}"

        # DockDashboardDialog switching to left_6 & full_16
        from views.dock_dashboard_popup import DockDashboardDialog

        class _MW:
            def __init__(self):
                self.browser_dock_manager = dock
                self.plugin_server = None
                self.config_manager = None

            def _switch_browser_dock_mode(self, mode, enabled=None):
                dock.configure(enabled=True if enabled is None else enabled, mode=mode)

        dock.clear_all()
        dock.configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)
        dlg = DockDashboardDialog(main_window=_MW())
        try:
            assert dlg.cmb_mode.count() == 9
            dlg._on_switch_mode(DOCK_MODE_LEFT_6)
            assert dock.mode == DOCK_MODE_LEFT_6 and dock.max_slots == 6
            assert dlg._last_grid_cap == 6 and len(dlg._slot_widgets) == 6

            dlg._on_switch_mode(DOCK_MODE_FULL_16)
            assert dock.mode == DOCK_MODE_FULL_16 and dock.max_slots == 16
            assert dlg._last_grid_cap == 16 and len(dlg._slot_widgets) == 16
            app.processEvents()
        finally:
            dlg.close()
    finally:
        dock.clear_all()
        dock.configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)
        os.environ.pop("FLOWCUE_TEST_NO_WIN32_PRUNE", None)


def test_2_muse_7day_limit_detection_and_forced_close_releases_slot():
    _app()
    muse_js = (ROOT / "extension" / "injects" / "muse-ui.js").read_text(encoding="utf-8")
    assert "MUSE_QUOTA_TEXT_RE" in muse_js
    assert "detectMusePageQuotaExhausted" in muse_js
    assert "7 * 24 * 3600 * 1000" in muse_js
    assert "MUSE_WEEKLY_HINT_RE" in muse_js
    assert "wake_hydrate" in muse_js

    # Test forced close & dock release even when cid drifted and auto_close_wave=False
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
                    "instance_id": f"FC-M7{i}",
                    "muse_url": "https://muse.ai/thread/new",
                })
                for i in range(1, 5)
            ]
            ps = MagicMock()
            online = []
            closed_rpc = []
            closed_profs = []
            launched_profs = []
            ps.get_online_clients = lambda platform=None: list(online)
            ps.get_all_clients = ps.get_online_clients
            ps.get_client = lambda cid: next((c for c in online if c.get("client_id") == cid), None)
            ps.close_client_browser = lambda cid: closed_rpc.append(cid)
            ps.send_rpc_action = lambda *a, **kw: "req_1"
            ps.snap_and_zoom_client = lambda *a, **kw: {"docked": True}

            def _fake_launch(p, url, **kw):
                launched_profs.append(p["id"])
                return True, "ok"

            def _fake_close(p, _ps, cid):
                closed_profs.append((p["id"], cid))
                return True, "closed"

            lm = BrowserProfileLeaseManager()
            sched = BrowserWaveScheduler(
                bm, ps, owner_label="MuseTest", lease_manager=lm, dock_manager=dock,
                launcher_fn=_fake_launch, closer_fn=_fake_close,
            )
            try:
                ok = sched.start(
                    profs, wave_size=3, platform="muse", auto_close_wave=False,
                    stagger_sec=0.0, cooldown_sec=0.0, connect_timeout_sec=30.0, rolling_pool=True,
                )
                assert ok is True
                # Only #1 launched initially (strict serial!)
                assert launched_profs == [profs[0]["id"]]
                online.append({
                    "client_id": "FC-M71@muse", "instance_id": "FC-M71", "launch_profile_id": profs[0]["id"],
                    "platform": "muse", "page_ready": True, "logged_in": True,
                })
                sched._poll_rolling_connections()
                assert launched_profs == [profs[0]["id"], profs[1]["id"]]

                # Simulate drifted cid hitting 7-day limit with explicit close_browser=True
                res = sched.complete_single_client(
                    "FC-M71-DRIFTED@muse", reason="7天上限已达到", close_browser=True
                )
                assert res["closed"] is False or res["already_closed"] is True
                assert "FC-M71-DRIFTED@muse" in closed_rpc
                assert dock.get_slot_for_client("FC-M71@muse") is not None  # real profile still active in mock
                # Now close real profile cid with explicit close_browser=True (overrides auto_close_wave=False!)
                res2 = sched.complete_single_client(
                    "FC-M71@muse", reason="7天上限已达到", close_browser=True
                )
                assert res2["closed"] is True
                assert (profs[0]["id"], "FC-M71@muse") in closed_profs
                assert dock.get_slot_for_profile(profs[0]["id"]) is None, "Dock slot must be released on 7-day limit!"
            finally:
                sched.stop(silent=True)
    finally:
        dock.clear_all()
        os.environ.pop("FLOWCUE_TEST_NO_WIN32_PRUNE", None)


def test_3_muse_strict_serial_cold_start_waits_for_page_ready():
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
                    "profile_dir": f"SM{i}",
                    "instance_id": f"FC-SM{i}",
                    "muse_url": "https://muse.ai/thread/new",
                })
                for i in range(1, 4)
            ]
            ps = MagicMock()
            online = []
            rpc_actions = []
            launched = []
            ps.get_online_clients = lambda platform=None: list(online)
            ps.get_all_clients = ps.get_online_clients
            ps.get_client = lambda cid: next((c for c in online if c.get("client_id") == cid), None)
            ps.send_rpc_action = lambda cid, act, params=None: rpc_actions.append((cid, act, params))
            ps.snap_and_zoom_client = lambda *a, **kw: {"docked": True}

            lm = BrowserProfileLeaseManager()
            sched = BrowserWaveScheduler(
                bm, ps, owner_label="MuseSerial", lease_manager=lm, dock_manager=dock,
                launcher_fn=lambda p, u, **kw: (launched.append(p["id"]) or True, "ok"),
                closer_fn=lambda *a, **kw: (True, "ok"),
            )
            try:
                sched.start(
                    profs, wave_size=3, platform="muse", auto_close_wave=True,
                    stagger_sec=0.0, cooldown_sec=0.0, connect_timeout_sec=30.0, rolling_pool=True,
                )
                # Step A: ONLY #1 launched
                assert launched == [profs[0]["id"]]
                sched._launch_next_rolling()
                assert launched == [profs[0]["id"]], "Must NOT launch #2 while #1 is connecting!"

                # Step B: #1 connected WS but page_ready=False (still spinning) -> MUST NOT launch #2 yet!
                c1 = {
                    "client_id": "FC-SM1@muse", "instance_id": "FC-SM1", "launch_profile_id": profs[0]["id"],
                    "platform": "muse", "page_ready": False, "logged_in": True,
                }
                online.append(c1)
                sched._poll_rolling_connections()
                assert launched == [profs[0]["id"]], "Must wait for page_ready=True before launching #2!"
                assert any(a[0] == "FC-SM1@muse" and a[1] == "locate_browser" and a[2].get("wake_hydrate") for a in rpc_actions)

                # Step C: #1 finishes hydrating (page_ready=True) -> NOW #2 launches!
                c1["page_ready"] = True
                sched._poll_rolling_connections()
                assert launched == [profs[0]["id"], profs[1]["id"]], f"Expected #2 to launch after #1 ready, got {launched}"
                assert len(sched._rolling_connecting) == 1 and sched._rolling_connecting[0]["pid"] == profs[1]["id"]
            finally:
                sched.stop(silent=True)
    finally:
        dock.clear_all()
        os.environ.pop("FLOWCUE_TEST_NO_WIN32_PRUNE", None)


def test_4_story_stop_button_visual_feedback():
    app = _app()
    from views.story_video_tab import StoryVideoTabWidget

    ps = PluginServer(port=0)
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        cm = ConfigManager(ws)
        bm = BrowserManagerModel(ws)

        class _MW:
            def __init__(self):
                self.workspace_dir = str(ws)
                self.config_manager = cm
                self.browser_manager_model = bm
                self.browser_manager_tab = None
                self.active_workspace = None
                self.template_manager = None
                self.detail_widget = None
            def get_all_workspaces(self): return []
            def update_plugin_status_ui(self): pass

        tab = StoryVideoTabWidget(ps, cm, _MW())
        try:
            # Idle state: muted gray
            tab._sync_rh_run_stop_buttons()
            assert "#94A3B8" in tab.btn_rh_stop.styleSheet()
            assert tab.btn_rh_stop.text() == "⏹ 停止"

            # Running state: vivid crimson red
            tab.rh_running = True
            tab._sync_rh_run_stop_buttons()
            assert "#DC2626" in tab.btn_rh_stop.styleSheet()
            assert tab.btn_rh_stop.text() == "⏹ 停止"

            # Stop clicked: immediate slate confirmation "✓ 已停止"
            tab.on_rh_stop_run()
            assert tab.btn_rh_stop.text() == "✓ 已停止"
            assert "#475569" in tab.btn_rh_stop.styleSheet()
            app.processEvents()
        finally:
            tab.cleanup()
            tab.close()
