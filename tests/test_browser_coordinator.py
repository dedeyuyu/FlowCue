# -*- coding: utf-8 -*-
"""
Unit & headless UI tests for:
- ProfileInstanceGuard (strict single-identity single-window lifecycle)
- GlobalBrowserCoordinator (Plan A dynamic fair-share + elastic borrowing + manual quota)
- compute_dock_slot_rects_dip (DPI scaling partition exactness)
- PluginServer (rect_dip in set_tab_zoom, set_tab_zoom_response ack, self-heal tick, navigate_client_tab)
- browser_closer._get_process_cmdline (no synchronous powershell.exe fallback)
- DockDashboardDialog headless smoke test
"""
import json
import os
import subprocess
import time
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FLOWCUE_TEST_NO_WIN32_PRUNE", "1")

from PyQt6.QtWidgets import QApplication

from services import browser_closer
from services.browser_coordinator import (
    STATE_CLOSED,
    STATE_CLOSING,
    STATE_LAUNCHING,
    STATE_ONLINE,
    GlobalBrowserCoordinator,
    ProfileInstanceGuard,
    get_browser_coordinator,
    get_profile_instance_guard,
)
from services.browser_dock_manager import (
    DOCK_MODE_FULL_8,
    DOCK_MODE_RIGHT_4,
    compute_dock_slot_rects_dip,
    get_browser_dock_manager,
)
from services.plugin_server import PluginServer


_APP_REF: QApplication | None = None


def _app():
    global _APP_REF
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    _APP_REF = app
    return app


class _FakeSocket:
    def __init__(self):
        self.sent = []

    def sendTextMessage(self, text):
        self.sent.append(text)

    def peerPort(self):
        return 12345


class _FakePluginServer:
    def __init__(self, online_cids=None):
        self._online = set(online_cids or [])
        self.located = []
        self.snapped = []
        self.closed = []
        self.tiled = 0

    def get_client(self, cid):
        return {"client_id": cid} if cid in self._online else None

    def tile_all_online_clients(self, *, raise_no_activate=True):
        self.tiled += 1
        return (len(self._online), 0)

    def locate_client(self, cid):
        self.located.append(cid)
        return True, "ok"

    def snap_and_zoom_client(self, cid, **kwargs):
        self.snapped.append((cid, kwargs))
        return {"docked": True}

    def close_client_browser(self, cid, token=""):
        self.closed.append(cid)
        return True


def _reset_singletons():
    get_browser_dock_manager().clear_all()
    get_browser_dock_manager().configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)
    get_browser_coordinator().clear_all()
    get_profile_instance_guard().clear_all()


def test_profile_instance_guard_lifecycle():
    g = ProfileInstanceGuard()
    assert g.get_state("p5")["state"] == STATE_CLOSED
    assert g.is_busy_or_open("p5") is False

    ok, reason, existing = g.try_begin_launch("p5", owner_id="wave_flow", platform="flow")
    assert (ok, reason, existing) == (True, "ok", "")
    assert g.get_state("p5")["state"] == STATE_LAUNCHING
    assert g.active_launching_count() == 1

    # Duplicate launch blocked while launching
    ok2, reason2, _ = g.try_begin_launch("p5", owner_id="wave_flow", platform="flow")
    assert (ok2, reason2) == (False, "already_launching")

    # Mark online -> blocks new launch and returns existing client_id for tab reuse
    g.mark_online("p5", "cid-5", owner_id="wave_flow", platform="flow", window_id=77, hwnd=999)
    assert g.get_state("p5")["state"] == STATE_ONLINE
    assert g.active_launching_count() == 0
    ok3, reason3, existing3 = g.try_begin_launch("p5", plugin_server=_FakePluginServer({"cid-5"}))
    assert (ok3, reason3, existing3) == (False, "already_online", "cid-5")

    # If plugin_server confirms client is actually offline, stale ONLINE resets cleanly
    ok4, reason4, _ = g.try_begin_launch("p5", plugin_server=_FakePluginServer(set()))
    assert (ok4, reason4) == (True, "ok")

    # Closing blocks relaunch until closed
    g.mark_closing("p5", client_id="cid-5", timeout_sec=10.0)
    assert g.get_state("p5")["state"] == STATE_CLOSING
    ok5, reason5, _ = g.try_begin_launch("p5")
    assert (ok5, reason5) == (False, "closing_in_progress")

    assert g.mark_closed(client_id="cid-5") is True
    assert g.get_state("p5")["state"] == STATE_CLOSED
    assert g.is_busy_or_open("p5") is False


def test_profile_instance_guard_stale_expiry():
    g = ProfileInstanceGuard()
    ok, _, _ = g.try_begin_launch("p_stale", launch_timeout_sec=10.0)
    assert ok is True
    with g._lock:
        g._entries["p_stale"]["launch_deadline"] = time.monotonic() - 1.0
    assert g.get_state("p_stale")["state"] == STATE_CLOSED
    assert g.try_begin_launch("p_stale")[0] is True

    g.mark_closing("p_stale", timeout_sec=1.0)
    with g._lock:
        g._entries["p_stale"]["closing_deadline"] = time.monotonic() - 1.0
    assert g.get_state("p_stale")["state"] == STATE_CLOSED


def test_global_browser_coordinator_fair_share_and_borrowing():
    c = GlobalBrowserCoordinator()
    used = {"m1": 0, "m2": 0, "m3": 0}

    # 1 active module -> gets all 4 slots
    c.register_module("m1", owner_label="全自动生图", platform="chatgpt", desired_max=4, active_count_fn=lambda: used["m1"])
    assert c.compute_effective_quota("m1", cap=4)["effective_quota"] == 4

    # 2 active modules both want 4 -> 2 + 2
    c.register_module("m2", owner_label="全局托管", platform="flow", desired_max=4, active_count_fn=lambda: used["m2"])
    assert c.compute_effective_quota("m1", cap=4)["effective_quota"] == 2
    assert c.compute_effective_quota("m2", cap=4)["effective_quota"] == 2

    # Elastic idle borrowing: m1 only wants 1 -> m2 borrows unused slot (1 + 3)
    c.update_demand("m1", desired_max=1)
    assert c.compute_effective_quota("m1", cap=4)["effective_quota"] == 1
    assert c.compute_effective_quota("m2", cap=4)["effective_quota"] == 3

    # 3 active modules -> 2 + 1 + 1 (restore m1 desired_max=4)
    c.update_demand("m1", desired_max=4)
    c.register_module("m3", owner_label="故事视频", platform="flow", desired_max=3, active_count_fn=lambda: used["m3"])
    q1 = c.compute_effective_quota("m1", cap=4)
    q2 = c.compute_effective_quota("m2", cap=4)
    q3 = c.compute_effective_quota("m3", cap=4)
    assert (q1["effective_quota"], q2["effective_quota"], q3["effective_quota"]) == (2, 1, 1)

    # Yield check: m1 at 2 (meets floor), m2 at 0 (< floor 1) -> m1 yields
    used["m1"], used["m2"], used["m3"] = 2, 0, 1
    assert c.should_yield_to_starved_peer("m1", cap=4) is True
    assert c.should_yield_to_starved_peer("m2", cap=4) is False

    # Manual quota lock: lock m3 to 2 -> remaining 2 split between m1 and m2
    c.set_manual_quota("m3", 2)
    assert c.compute_effective_quota("m3", cap=4)["effective_quota"] == 2
    assert c.compute_effective_quota("m1", cap=4)["effective_quota"] == 1
    assert c.compute_effective_quota("m2", cap=4)["effective_quota"] == 1

    # Clearing manual quota restores auto fair-share
    c.set_manual_quota("m3", None)
    assert c.compute_effective_quota("m1", cap=4)["effective_quota"] == 2


def test_coordinator_cold_launch_permit():
    g = ProfileInstanceGuard()
    c = GlobalBrowserCoordinator()
    allowed1, wait1 = c.try_acquire_cold_launch_permit(max_concurrent_launching=2, min_gap_sec=2.0, guard=g)
    assert (allowed1, wait1) == (True, 0.0)
    # Immediately asking again hits min_gap_sec
    allowed2, wait2 = c.try_acquire_cold_launch_permit(max_concurrent_launching=2, min_gap_sec=2.0, guard=g)
    assert allowed2 is False and wait2 > 0.0
    # After simulating elapsed gap, hitting max_concurrent_launching blocks
    with c._lock:
        c._last_cold_launch_at = time.monotonic() - 5.0
    g.try_begin_launch("a")
    g.try_begin_launch("b")
    allowed3, wait3 = c.try_acquire_cold_launch_permit(max_concurrent_launching=2, min_gap_sec=2.0, guard=g)
    assert allowed3 is False and wait3 > 0.0


@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5, 1.75, 2.0])
def test_compute_dock_slot_rects_dip_non_overlapping(scale):
    wa = (0, 0, int(1920 * scale), int(1040 * scale))
    r4 = compute_dock_slot_rects_dip(DOCK_MODE_RIGHT_4, work_area=wa, dpi_scale=scale)
    f8 = compute_dock_slot_rects_dip(DOCK_MODE_FULL_8, work_area=wa, dpi_scale=scale)
    assert len(r4) == 4
    assert len(f8) == 8
    assert f8[:4] == r4

    def _overlaps(a, b):
        ax, ay, aw, ah = a
        bx, by, bw, bh = b
        return (ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by)

    for i in range(len(f8)):
        assert f8[i][2] > 0 and f8[i][3] > 0
        for j in range(i + 1, len(f8)):
            assert not _overlaps(f8[i], f8[j]), f"slots {i} and {j} overlap at scale={scale}: {f8[i]} vs {f8[j]}"

    # Total area of all 8 DIP slots must equal the full DIP work area
    dip_w = int(round(wa[2] / scale)) - int(round(wa[0] / scale))
    dip_h = int(round(wa[3] / scale)) - int(round(wa[1] / scale))
    assert sum(w * h for _, _, w, h in f8) == dip_w * dip_h


def test_plugin_server_dock_rect_dip_ack_self_heal_and_navigate():
    _app()
    _reset_singletons()
    try:
        ps = PluginServer()
        sock = _FakeSocket()
        cid = "FC-DOCK1"
        ps.clients[sock] = {
            "client_id": cid,
            "platform": "flow",
            "instance_id": "inst-1",
            "profile": "5号",
            "profile_id": "prof-5",
        }

        dock = get_browser_dock_manager()
        slot_idx, _rect = dock.acquire_slot("prof-5", owner_id="wave_flow", owner_label="全局托管", profile_label="5号", platform="flow", client_id=cid)
        assert slot_idx == 0

        with patch.object(ps, "_snap_client_hwnd_to_rect", return_value=True):
            res = ps.snap_and_zoom_client(cid, allow_assign=True, raise_no_activate=True, retries=False)
        assert res["docked"] is True
        assert len(sock.sent) == 1
        msg = json.loads(sock.sent[-1])
        assert msg["action"] == "set_tab_zoom"
        assert msg["params"]["slot_index"] == 0
        assert isinstance(msg["params"].get("rect_dip"), dict)
        assert set(msg["params"]["rect_dip"].keys()) == {"left", "top", "width", "height"}

        # Simulate stale unverified slot -> self-heal re-sends set_tab_zoom
        with dock._lock:
            dock._slots[0]["last_layout_sent_at"] = time.monotonic() - 10.0
        with patch.object(ps, "_snap_client_hwnd_to_rect", return_value=True):
            ps._on_dock_self_heal_tick()
        assert len(sock.sent) == 2
        assert json.loads(sock.sent[-1])["action"] == "set_tab_zoom"
        assert ps._dock_heal_attempts.get(cid) == 1

        # Simulate set_tab_zoom_response ACK -> layout_verified becomes True & heal attempts cleared
        ack = json.dumps({
            "type": "set_tab_zoom_response",
            "success": True,
            "actual_zoom": 0.5,
            "bounds_ok": True,
            "window_id": 42,
            "slot_index": 0,
        })
        ps.on_message_received(sock, ack)
        slot_after = dock.get_slot_for_client(cid)
        assert slot_after["actual_zoom"] == 0.5
        assert slot_after["window_id"] == 42
        assert slot_after["bounds_ok"] is True
        assert slot_after["layout_verified"] is True
        assert cid not in ps._dock_heal_attempts

        # navigate_client_tab sends navigate_tab RPC and returns truthy req_id
        assert ps.navigate_client_tab(cid, "https://labs.google/fx/tools/flow")
        nav_msg = json.loads(sock.sent[-1])
        assert nav_msg["action"] == "navigate_tab"
        assert nav_msg["params"]["url"] == "https://labs.google/fx/tools/flow"
    finally:
        _reset_singletons()


def test_browser_closer_cmdline_no_powershell_fallback():
    with (
        patch.object(browser_closer, "_get_process_cmdline_win32", return_value=None),
        patch.object(subprocess, "check_output", side_effect=AssertionError("Must NOT spawn powershell!")),
        patch.object(subprocess, "run", side_effect=AssertionError("Must NOT spawn subprocess!")),
    ):
        assert browser_closer._get_process_cmdline(999999) == ""


def test_dock_dashboard_dialog_headless_smoke():
    _app()
    _reset_singletons()
    try:
        from views.dock_dashboard_popup import DockDashboardDialog

        dock = get_browser_dock_manager()
        dock.acquire_slot(
            "prof-1",
            owner_id="wave_flow",
            owner_label="全局托管(Flow)",
            profile_label="5号账号",
            platform="flow",
            client_id="cid-1",
        )
        dock.update_slot_layout_ack("cid-1", profile_id="prof-1", slot_index=0, window_id=10, actual_zoom=0.5, bounds_ok=True)

        coord = get_browser_coordinator()
        coord.register_module("wave_flow", owner_label="全局托管(Flow)", platform="flow", desired_max=4, active_count_fn=lambda: 1)
        coord.register_module("wave_img", owner_label="全自动生图", platform="chatgpt", desired_max=4, active_count_fn=lambda: 0)

        class _FakeMW:
            def __init__(self):
                self.browser_dock_manager = dock
                self.plugin_server = _FakePluginServer({"cid-1"})
                self.config_manager = None

            def _switch_browser_dock_mode(self, mode, enabled=None):
                dock.configure(enabled=enabled, mode=mode)

        mw = _FakeMW()
        dlg = DockDashboardDialog(main_window=mw)
        dlg.show()
        assert dlg._refresh_timer.isActive()
        assert len(dlg._slot_widgets) == 4
        assert "50%" in dlg._slot_widgets[0]["badge"].text()
        assert "5号账号" in dlg._slot_widgets[0]["prof"].text()
        assert dlg._slot_widgets[1]["badge"].text() == "空闲"

        # Switch to full_8 -> rebuilds 8 slot cards
        dlg._on_switch_mode(DOCK_MODE_FULL_8)
        assert len(dlg._slot_widgets) == 8

        # Close stops refresh timer cleanly
        dlg.close()
        assert not dlg._refresh_timer.isActive()
    finally:
        _reset_singletons()


def test_wave_scheduler_call_launcher_real_signature():
    """Regression: BrowserWaveScheduler._call_launcher passes profile_label=... to real launch_browser_profile."""
    _app()
    _reset_singletons()
    try:
        from pathlib import Path
        from services.browser_launcher import BrowserWaveScheduler

        class _FakeModel:
            pass

        dock = get_browser_dock_manager()
        sched = BrowserWaveScheduler(
            _FakeModel(),
            plugin_server=None,
            dock_manager=dock,
            owner_label="全局托管(Flow)",
        )
        sched.platform = "flow"
        prof = {
            "id": "prof-real-1",
            "exe_path": r"C:\Fake\chrome.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Profile 5",
            "remark": "5号测试",
        }
        with (
            patch.object(Path, "is_file", return_value=True),
            patch("services.browser_launcher.subprocess.Popen") as mock_popen,
        ):
            ok, msg = sched._call_launcher(prof, "https://labs.google/fx/tools/flow")
        assert ok is True, msg
        assert mock_popen.called
        slot = dock.get_slot_for_profile("prof-real-1")
        assert slot is not None
        assert slot["profile_label"] == "5号测试"
        assert slot["owner_label"] == "全局托管(Flow)"
    finally:
        _reset_singletons()

