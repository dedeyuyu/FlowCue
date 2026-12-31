# -*- coding: utf-8 -*-
"""
Unit tests for global fixed-slot browser dock (right_4 / full_8) + per-tab 50% zoom + strict non-topmost placement.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QObject, QTimer
from PyQt6.QtWidgets import QApplication

from models.browser_manager_model import BrowserManagerModel
from models.config_manager import ConfigManager
from services import browser_closer as bc
from services.browser_dock_manager import (
    BrowserDockSlotManager,
    DOCK_MODE_FULL_8,
    DOCK_MODE_RIGHT_4,
    compute_dock_slot_rects,
    get_browser_dock_manager,
)
from services.browser_launcher import (
    BrowserProfileLeaseManager,
    BrowserWaveScheduler,
    build_launch_command,
)
from services.plugin_server import PluginServer


_APP_REF: QApplication | None = None


def _get_app() -> QApplication:
    global _APP_REF
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    _APP_REF = app
    return app


def _pump(app: QApplication, ms: int = 80) -> None:
    done = []
    t = QTimer()
    t.setSingleShot(True)
    t.timeout.connect(lambda: done.append(True))
    t.start(max(10, int(ms)))
    while not done:
        app.processEvents()


def _rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return not (ax + aw <= bx or bx + bw <= ax or ay + ah <= by or by + bh <= ay)


class _MockPluginServer(QObject):
    def __init__(self):
        super().__init__()
        self.clients = []

    def get_online_clients(self, platform=None):
        return list(self.clients)

    get_all_clients = get_online_clients

    def get_client(self, cid):
        return next((c for c in self.clients if c.get("client_id") == cid), None)


class _FakeSock:
    def __init__(self):
        self.sent = []

    def sendTextMessage(self, txt):
        self.sent.append(txt)

    def close(self):
        pass


class TestBrowserDockSlots(unittest.TestCase):
    def setUp(self):
        _get_app()
        os.environ["FLOWCUE_TEST_NO_WIN32_PRUNE"] = "1"
        dock = get_browser_dock_manager()
        dock.clear_all()
        dock.configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)

    def tearDown(self):
        dock = get_browser_dock_manager()
        dock.clear_all()
        dock.configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)
        os.environ.pop("FLOWCUE_TEST_NO_WIN32_PRUNE", None)

    def test_rect_math_right_4_and_full_8(self):
        wa = (0, 0, 3440, 1290)
        r4 = compute_dock_slot_rects(DOCK_MODE_RIGHT_4, wa)
        self.assertEqual(len(r4), 4)
        for rect in r4:
            self.assertEqual(rect[2], 860)
            self.assertEqual(rect[3], 645)
            self.assertGreaterEqual(rect[0], 1720, "Left half must stay 100% untouched in right_4")
        for i in range(4):
            for j in range(i + 1, 4):
                self.assertFalse(_rects_overlap(r4[i], r4[j]))

        r8 = compute_dock_slot_rects(DOCK_MODE_FULL_8, wa)
        self.assertEqual(len(r8), 8)
        self.assertEqual(r8[:4], r4, "Slots 0-3 must not jump when switching right_4 <-> full_8")
        for i in range(8):
            for j in range(i + 1, 8):
                self.assertFalse(_rects_overlap(r8[i], r8[j]))
        total_area = sum(w * h for _x, _y, w, h in r8)
        self.assertEqual(total_area, 3440 * 1290)

        # Odd resolution partition check
        wa_odd = (0, 0, 1366, 728)
        ro8 = compute_dock_slot_rects(DOCK_MODE_FULL_8, wa_odd)
        self.assertEqual(len(ro8), 8)
        for i in range(8):
            for j in range(i + 1, 8):
                self.assertFalse(_rects_overlap(ro8[i], ro8[j]))
        self.assertEqual(sum(w * h for _x, _y, w, h in ro8), 1366 * 728)

    def test_build_launch_command_window_rect(self):
        prof = {
            "exe_path": r"C:\Fake\chrome.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Profile 1",
        }
        cmd = build_launch_command(prof, "https://muse.ai/thread/new", window_rect=(1720, 0, 860, 645))
        self.assertIn("--window-position=1720,0", cmd)
        self.assertIn("--window-size=860,645", cmd)

    def test_cross_module_global_4_and_8_slot_queue_and_live_expand(self):
        app = _get_app()
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir(parents=True)
            model = BrowserManagerModel(ws)
            muse_profs = [
                model.add_profile({
                    "browser_kind": "chrome",
                    "exe_path": r"C:\Fake\chrome.exe",
                    "user_data_dir": r"C:\Fake\UD",
                    "profile_dir": f"Muse {i}",
                    "email": f"muse{i}@example.com",
                    "muse_url": "https://muse.ai/thread/new",
                })
                for i in range(1, 4)
            ]
            gemini_profs = [
                model.add_profile({
                    "browser_kind": "chrome",
                    "exe_path": r"C:\Fake\chrome.exe",
                    "user_data_dir": r"C:\Fake\UD",
                    "profile_dir": f"Gem {i}",
                    "email": f"gem{i}@example.com",
                    "gemini_url": "https://gemini.google.com/app",
                })
                for i in range(1, 4)
            ]

            srv = _MockPluginServer()
            lm = BrowserProfileLeaseManager()
            dock = BrowserDockSlotManager()
            dock.configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)

            def make_launcher(plat):
                def _launch(p, _url):
                    srv.clients.append({
                        "client_id": f"{plat}_{p['id']}",
                        "email": p["email"],
                        "platform": plat,
                        "secondary_tab": False,
                    })
                    return True, "ok"
                return _launch

            def fake_close(p, _srv, cid):
                srv.clients = [c for c in srv.clients if c["client_id"] != cid]
                return True, "closed"

            sched_muse = BrowserWaveScheduler(
                model, srv, launcher_fn=make_launcher("muse"), closer_fn=fake_close,
                lease_manager=lm, dock_manager=dock, owner_label="Muse",
            )
            sched_gem = BrowserWaveScheduler(
                model, srv, launcher_fn=make_launcher("gemini"), closer_fn=fake_close,
                lease_manager=lm, dock_manager=dock, owner_label="Gemini",
            )

            try:
                self.assertTrue(sched_muse.start(
                    muse_profs, wave_size=4, platform="muse", stagger_sec=0.0,
                    connect_timeout_sec=2.0, rolling_pool=True,
                ))
                _pump(app, 60)
                self.assertEqual(dock.snapshot()["used_slots"], 3)

                # Gemini wants 3, but only 1 slot left globally in right_4!
                self.assertTrue(sched_gem.start(
                    gemini_profs, wave_size=3, platform="gemini", stagger_sec=0.0,
                    connect_timeout_sec=2.0, rolling_pool=True,
                ))
                _pump(app, 80)
                self.assertEqual(dock.snapshot()["used_slots"], 4)
                self.assertEqual(sched_gem.rolling_active_count(), 1)
                self.assertEqual(sched_muse.rolling_active_count(), 3)

                # Muse finishes 1 window -> frees exact slot 0 -> Gemini auto-wakes and takes slot 0!
                first_muse_cid = f"muse_{muse_profs[0]['id']}"
                first_slot_before = dock.get_slot_for_profile(muse_profs[0]["id"])["slot_index"]
                self.assertEqual(first_slot_before, 0)
                sched_muse.complete_single_client(first_muse_cid, reason="done", close_browser=True)
                _pump(app, 140)
                self.assertEqual(dock.snapshot()["used_slots"], 4)
                self.assertEqual(sched_gem.rolling_active_count(), 2)
                self.assertEqual(dock.get_slot_for_profile(gemini_profs[1]["id"])["slot_index"], 0)

                # Switching live right_4 -> full_8 wakes Gemini immediately to launch the 3rd queued browser!
                dock.configure(mode=DOCK_MODE_FULL_8)
                _pump(app, 140)
                self.assertEqual(sched_gem.rolling_active_count(), 3)
                self.assertEqual(dock.snapshot()["used_slots"], 5)
            finally:
                sched_muse.stop(silent=True)
                sched_gem.stop(silent=True)
                self.assertEqual(dock.snapshot()["used_slots"], 0)

    def test_reopen_preserves_exact_slot_and_abort_releases(self):
        app = _get_app()
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir(parents=True)
            model = BrowserManagerModel(ws)
            p1 = model.add_profile({
                "browser_kind": "chrome",
                "exe_path": r"C:\Fake\chrome.exe",
                "user_data_dir": r"C:\Fake\UD",
                "profile_dir": "Muse 1",
                "email": "m1@example.com",
            })
            p2 = model.add_profile({
                "browser_kind": "chrome",
                "exe_path": r"C:\Fake\chrome.exe",
                "user_data_dir": r"C:\Fake\UD",
                "profile_dir": "Muse 2",
                "email": "m2@example.com",
            })
            srv = _MockPluginServer()
            dock = BrowserDockSlotManager()
            dock.configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)

            def fake_launch(p, _url):
                srv.clients.append({"client_id": f"c_{p['id']}", "email": p["email"], "platform": "muse"})
                return True, "ok"

            def fake_close(p, _srv, cid):
                srv.clients = [c for c in srv.clients if c["client_id"] != cid]
                return True, "closed"

            sched = BrowserWaveScheduler(
                model, srv, launcher_fn=fake_launch, closer_fn=fake_close,
                lease_manager=BrowserProfileLeaseManager(), dock_manager=dock,
            )
            try:
                sched.start([p1, p2], wave_size=2, platform="muse", stagger_sec=0.0, rolling_pool=True)
                _pump(app, 60)
                idx1 = dock.get_slot_for_profile(p1["id"])["slot_index"]
                # Mark reopen & close -> must KEEP slot idx1
                sched.close_client_for_reopen(f"c_{p1['id']}", reason="retry")
                self.assertEqual(dock.get_slot_for_profile(p1["id"])["slot_index"], idx1)
                self.assertTrue(dock.is_reopening(p1["id"]))
                # Rebind -> clears reopening, same slot idx1
                sched.bind_reopened_client(p1["id"], p1, f"c_{p1['id']}_new")
                idx_after, _ = dock.bind_client(f"c_{p1['id']}_new", profile_id=p1["id"])
                self.assertEqual(idx_after, idx1)
                self.assertFalse(dock.is_reopening(p1["id"]))
                # Abort -> frees slot immediately
                sched.abort_reopen_slot(p1["id"], p1, cid=f"c_{p1['id']}_new", close_browser=True, reason="abort")
                self.assertIsNone(dock.get_slot_for_profile(p1["id"]))
            finally:
                sched.stop(silent=True)

    def test_snap_window_to_rect_never_uses_topmost_and_strips_it(self):
        swp_calls = []
        show_calls = []

        class _FakeUser32:
            def IsWindow(self, _h): return True
            def IsIconic(self, _h): return False
            def IsZoomed(self, _h): return True
            def ShowWindow(self, h, cmd):
                show_calls.append((h, cmd))
                return True
            def GetWindowLongW(self, _h, _idx):
                return 0x00000008  # WS_EX_TOPMOST set -> must be stripped!
            def GetWindowRect(self, _h, ptr):
                rect = ptr._obj
                rect.left, rect.top, rect.right, rect.bottom = 100, 100, 900, 700
                return True
            def SetWindowPos(self, hwnd, after, x, y, w, h, flags):
                import ctypes
                raw_val = int(after.value or 0) if hasattr(after, "value") else int(after or 0)
                after_val = ctypes.c_int64(raw_val).value
                swp_calls.append((hwnd, after_val, x, y, w, h, flags))
                return True

        class _FakeDwmapi:
            def DwmGetWindowAttribute(self, _h, _attr, ptr, _sz):
                rect = ptr._obj
                # Simulate 7px invisible left/right/bottom DWM shadow border
                rect.left, rect.top, rect.right, rect.bottom = 107, 100, 893, 693
                return 0

        with mock.patch.object(bc, "user32", _FakeUser32()), mock.patch.object(bc, "_dwmapi", _FakeDwmapi()):
            ok = bc.snap_window_to_rect(12345, 1720, 0, 860, 645, raise_no_activate=True)
            self.assertTrue(ok)

        self.assertTrue(show_calls, "Maximized window must be restored")
        self.assertTrue(swp_calls, "SetWindowPos must be called")
        for _h, after_val, _x, _y, _w, _hgt, flags in swp_calls:
            self.assertNotEqual(after_val, -1, "HWND_TOPMOST (-1) MUST NEVER BE USED!")
            self.assertTrue(flags & 0x0010, "SWP_NOACTIVATE must always be set!")
        # First call strips WS_EX_TOPMOST with HWND_NOTOPMOST (-2)
        self.assertEqual(swp_calls[0][1], -2)
        # Placement call compensates 7px invisible DWM shadow border on left, right, bottom
        place_call = swp_calls[-1]
        self.assertEqual(place_call[2], 1720 - 7)
        self.assertEqual(place_call[3], 0)
        self.assertEqual(place_call[4], 860 + 14)
        self.assertEqual(place_call[5], 645 + 7)

    def test_plugin_server_auto_zoom_and_non_topmost_cruise(self):
        ps = PluginServer()
        sock = _FakeSock()
        ps.clients[sock] = {
            "client_id": "FC-MUSE1@muse",
            "instance_id": "FC-MUSE1",
            "platform": "muse",
            "email": "m@example.com",
            "socket": sock,
            "status": "idle",
        }
        with mock.patch.object(ps, "_snap_client_hwnd_to_rect", return_value=True) as mock_snap, \
             mock.patch.object(ps, "_focus_client_os_window") as mock_focus:
            res = ps.snap_and_zoom_client("FC-MUSE1@muse", retries=False)
            self.assertTrue(res["docked"])
            self.assertEqual(res["zoom"], 0.5)
            mock_snap.assert_called_once()
            mock_focus.assert_not_called()

            # Check set_tab_zoom RPC payload sent
            zoom_msgs = [json.loads(m) for m in sock.sent if '"set_tab_zoom"' in m]
            self.assertEqual(len(zoom_msgs), 1)
            self.assertEqual(zoom_msgs[0]["params"]["zoom"], 0.5)

            # request_os_activate uses non-topmost snap, NOT _focus_client_os_window
            mock_snap.reset_mock()
            ps.on_message_received(sock, json.dumps({"type": "request_os_activate", "force": True}))
            mock_snap.assert_called_once()
            mock_focus.assert_not_called()

            # cruise_activate_client also uses non-topmost snap, NOT _focus_client_os_window
            mock_snap.reset_mock()
            ok, msg = ps.cruise_activate_client("FC-MUSE1@muse")
            self.assertTrue(ok)
            self.assertIn("不置顶", msg)
            mock_snap.assert_called_once()
            mock_focus.assert_not_called()

    def test_config_manager_dock_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            cm = ConfigManager(Path(tmp))
            self.assertTrue(cm.browser_dock_enabled)
            self.assertEqual(cm.browser_dock_mode, "right_4")
            self.assertEqual(cm.browser_dock_zoom_pct, 50)

            cm.browser_dock_enabled = False
            cm.browser_dock_mode = "full_8"
            cm.browser_dock_zoom_pct = 65
            cm.save()

            cm2 = ConfigManager(Path(tmp))
            self.assertFalse(cm2.browser_dock_enabled)
            self.assertEqual(cm2.browser_dock_mode, "full_8")
            self.assertEqual(cm2.browser_dock_zoom_pct, 65)

            # Out-of-range zoom clamped to 30..100
            raw = json.loads((Path(tmp) / ".app_config.json").read_text(encoding="utf-8"))
            raw["browser_dock_zoom_pct"] = 10
            (Path(tmp) / ".app_config.json").write_text(json.dumps(raw), encoding="utf-8")
            cm3 = ConfigManager(Path(tmp))
            self.assertEqual(cm3.browser_dock_zoom_pct, 30)

    def test_duplicate_slot_dedup_and_unbound_wave_guard(self):
        """Regression: unresolved early online event must NEVER steal a 2nd dock slot, and bind_client merges orphans."""
        dock = get_browser_dock_manager()
        dock.clear_all()
        dock.configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)

        # Wave reserves slot 0 for prof_gpt_1 (no instance_id yet)
        s0, _ = dock.acquire_slot("prof_gpt_1", owner_id="wave_abc", platform="chatgpt")
        self.assertEqual(s0, 0)
        self.assertTrue(dock.has_unbound_wave_slot("chatgpt"))

        # Early online event arrives via PluginServer with unresolved profile_id="" -> must NOT create a 2nd slot!
        ps = PluginServer()
        sock = _FakeSock()
        ps.clients[sock] = {
            "client_id": "FC-NEW1@chatgpt",
            "instance_id": "FC-NEW1",
            "platform": "chatgpt",
            "email": "",
            "socket": sock,
            "status": "idle",
        }
        with mock.patch.object(ps, "_snap_client_hwnd_to_rect", return_value=True):
            res = ps.snap_and_zoom_client("FC-NEW1@chatgpt", allow_assign=True, retries=False)
            self.assertFalse(res["docked"], "Unresolved early online must wait for wave match instead of eating 2nd slot")
            self.assertEqual(dock.snapshot()["used_slots"], 1)

        # Even if an orphan slot was created before wave bound it, bind_client(cid, profile_id=pid) must collapse it!
        s_orphan, _ = dock.acquire_slot("FC-NEW1@chatgpt", client_id="FC-NEW1@chatgpt", instance_id="FC-NEW1", platform="chatgpt")
        self.assertEqual(s_orphan, 1)
        self.assertEqual(dock.snapshot()["used_slots"], 2)

        merged_idx, _ = dock.bind_client("FC-NEW1@chatgpt", profile_id="prof_gpt_1", instance_id="FC-NEW1", platform="chatgpt", allow_assign=False)
        self.assertEqual(merged_idx, 0)
        self.assertEqual(dock.snapshot()["used_slots"], 1, "Orphan slot must be merged & freed immediately!")
        self.assertEqual(dock.get_slot_for_profile("prof_gpt_1")["client_id"], "FC-NEW1@chatgpt")

    def test_wave_dialog_inline_dock_switch_and_clamp_log(self):
        """Regression: 3 Flow slots + GPT wanting 5 in right_4 logs clamp warning & WaveRunConfigDialog switches live to full_8."""
        app = _get_app()
        from views.browser_manager_tab import WaveRunConfigDialog

        dock = get_browser_dock_manager()
        dock.clear_all()
        dock.configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)
        for i in range(3):
            dock.acquire_slot(f"flow_p{i}", owner_id="wave_flow", platform="flow")
        self.assertEqual(dock.snapshot()["free_slots"], 1)
        self.assertIn("Flow×3", dock.describe_usage())

        dlg = WaveRunConfigDialog(
            groups=["GPT组"],
            checked_count=0,
            total_count=10,
            platform_label="全自动生图 (GPT)",
            default_wave_size=5,
            pending_tasks_count=20,
            rolling_mode=True,
        )
        try:
            self.assertIsNotNone(dlg.combo_dock_mode)
            self.assertIn("仅剩 1/4", dlg.lbl_wave_preview.text())
            # Switch inline to full_8
            idx8 = dlg.combo_dock_mode.findData("full_8")
            self.assertGreaterEqual(idx8, 0)
            dlg.combo_dock_mode.setCurrentIndex(idx8)
            _pump(app, 30)
            self.assertEqual(dock.mode, DOCK_MODE_FULL_8)
            self.assertEqual(dock.snapshot()["free_slots"], 5)
            self.assertNotIn("⚠️", dlg.lbl_wave_preview.text())
        finally:
            dlg.close()

    def test_gpt_rolling_fair_share_prevents_first_browser_starving_siblings(self):
        """Regression: 4 pending GPT tasks + wave_size=4 must run across all 4 browsers, NOT be swallowed by Browser #1."""
        app = _get_app()
        from models.gpt_image_model import GPT_STAGE_ASSETS
        from views.gpt_image_tab import GptImageTabWidget

        dock = get_browser_dock_manager()
        dock.clear_all()
        dock.configure(enabled=True, mode=DOCK_MODE_FULL_8, zoom_pct=50)

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir(parents=True)
            bm = BrowserManagerModel(ws)
            profiles = [
                bm.add_profile({
                    "browser_kind": "chrome",
                    "exe_path": r"C:\Fake\chrome.exe",
                    "user_data_dir": r"C:\Fake\UD",
                    "profile_dir": f"GPT {i}",
                    "email": f"gpt{i}@example.com",
                    "instance_id": f"FC-GF{i:02d}",
                })
                for i in range(1, 5)
            ]

            class _FakeBMTab:
                def __init__(self, m):
                    self.model = m
                def get_profiles_for_wave(self, group_name="__ALL__", only_checked=False):
                    return list(self.model.profiles)
                def schedule_refresh(self):
                    pass

            class _FakePS(QObject):
                def __init__(self):
                    super().__init__()
                    self.clients = {}
                    self.dispatched = []
                def is_running(self):
                    return True
                def start(self):
                    return True
                def get_online_clients(self, platform=None):
                    return list(self.clients.values())
                def get_client(self, cid):
                    return self.clients.get(cid)
                def send_gpt_tasks_to_client(self, cid, bid, tasks, settings=None):
                    self.dispatched.append((cid, bid, list(tasks)))
                    return True
                def send_rpc_action(self, *args, **kwargs):
                    return True

            class _FakeMW:
                def __init__(self, m):
                    self.browser_manager_model = m
                    self.browser_manager_tab = _FakeBMTab(m)

            ps = _FakePS()
            bm.defaults["launch_stagger_sec"] = 0.0
            cm = ConfigManager(ws)
            mw = _FakeMW(bm)
            tab = GptImageTabWidget(ps, config_manager=cm, main_window=mw)
            tab.model.update_settings(gpt_quota_mode="feedback", stagger_sec=0.0, wave_size=4)
            tab._load_settings_to_ui()

            lm = BrowserProfileLeaseManager()
            launched = []
            closed = []

            def fake_launch(p, _url):
                launched.append(p["id"])
                return True, "ok"

            def fake_close(p, _srv, cid):
                closed.append(p["id"])
                ps.clients.pop(cid, None)
                return True, "closed"

            sched = BrowserWaveScheduler(
                bm, ps, launcher_fn=fake_launch, closer_fn=fake_close,
                lease_manager=lm, dock_manager=dock, owner_label="GPT",
            )
            sched.client_ready.connect(tab._on_rolling_client_ready)
            tab._wave_scheduler = sched

            try:
                # Exactly 4 pending tasks & 4 browsers!
                tab.model.add_tasks([
                    {
                        "project_name": "P_FAIR",
                        "stage": GPT_STAGE_ASSETS,
                        "name": f"t_{i}",
                        "prompt": f"prompt {i}",
                        "size": "16:9",
                    }
                    for i in range(1, 5)
                ])
                tab._wave_cfg = {"wave_size": 4, "connect_timeout_sec": 60, "auto_close_wave": True}
                tab._wave_scope = "global_all"
                tab._wave_user_stopped = False

                self.assertTrue(tab._start_wave_pass(profiles, pass_label="fair test", platform="chatgpt"))
                _pump(app, 60)
                self.assertEqual(len(launched), 4)

                # Browser #1 connects FIRST while #2/#3/#4 are still connecting
                cid1 = "FC-GF01@chatgpt"
                ps.clients[cid1] = {
                    "client_id": cid1, "instance_id": "FC-GF01", "email": "gpt1@example.com",
                    "platform": "chatgpt", "logged_in": True, "page_ready": True, "secondary_tab": False,
                }
                sched._poll_rolling_connections()
                for _ in range(30):
                    _pump(app, 30)
                    if not tab._prep_in_flight and ps.dispatched:
                        break
                self.assertEqual(len(ps.dispatched), 1)
                self.assertEqual(
                    len(ps.dispatched[0][2]), 1,
                    "Browser #1 must only take fair share (1/4) instead of swallowing 3-4 tasks and starving siblings!",
                )

                # Now #2, #3, #4 connect -> ALL 4 MUST receive 1 task each and run in parallel (ZERO closed!)
                for idx in (2, 3, 4):
                    c = f"FC-GF{idx:02d}@chatgpt"
                    ps.clients[c] = {
                        "client_id": c, "instance_id": f"FC-GF{idx:02d}", "email": f"gpt{idx}@example.com",
                        "platform": "chatgpt", "logged_in": True, "page_ready": True, "secondary_tab": False,
                    }
                sched._poll_rolling_connections()
                for _ in range(40):
                    _pump(app, 30)
                    if not tab._prep_in_flight and len(tab._active_batches) == 4:
                        break
                self.assertEqual(len(closed), 0, f"No sibling browser should be starved/closed, closed={closed}")
                self.assertEqual(len(tab._active_batches), 4, f"All 4 browsers must run in parallel, got {len(tab._active_batches)}")
            finally:
                tab.on_stop_run()
                tab.cleanup()
                tab.close()

    def test_three_modules_simultaneous_in_full_8_disjoint_slots(self):
        """全局托管(3格) + 故事视频多引擎(3格:Flow+Muse) + 全自动生图(2格) 在全8格同时运行，绝不抢格/抢窗，且自动清理死非波次槽。"""
        app = _get_app()
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir(parents=True)
            model = BrowserManagerModel(ws)
            hosted_flow_profs = [
                model.add_profile({
                    "browser_kind": "chrome",
                    "exe_path": r"C:\Fake\chrome.exe",
                    "user_data_dir": r"C:\Fake\UD",
                    "profile_dir": f"HF {i}",
                    "email": f"hf{i}@example.com",
                })
                for i in range(1, 5)
            ]
            story_flow_profs = [
                model.add_profile({
                    "browser_kind": "chrome",
                    "exe_path": r"C:\Fake\chrome.exe",
                    "user_data_dir": r"C:\Fake\UD",
                    "profile_dir": f"SF {i}",
                    "email": f"sf{i}@example.com",
                })
                for i in range(1, 4)
            ]
            story_muse_profs = [
                model.add_profile({
                    "browser_kind": "chrome",
                    "exe_path": r"C:\Fake\chrome.exe",
                    "user_data_dir": r"C:\Fake\UD",
                    "profile_dir": f"SM {i}",
                    "email": f"sm{i}@example.com",
                })
                for i in range(1, 3)
            ]
            gpt_profs = [
                model.add_profile({
                    "browser_kind": "chrome",
                    "exe_path": r"C:\Fake\chrome.exe",
                    "user_data_dir": r"C:\Fake\UD",
                    "profile_dir": f"GPT {i}",
                    "email": f"gpt{i}@example.com",
                })
                for i in range(1, 5)
            ]

            srv = _MockPluginServer()
            lm = BrowserProfileLeaseManager()
            dock = BrowserDockSlotManager()
            dock.configure(enabled=True, mode=DOCK_MODE_FULL_8, zoom_pct=50)

            # Seed a dead stale non-wave slot (e.g. closed manual browser) -> must be pruned automatically!
            stale_idx, _ = dock.acquire_slot("dead_manual_cid", client_id="dead_manual_cid", platform="flow")
            self.assertEqual(stale_idx, 0)
            dock._slots[0]["acquired_at"] = 1.0  # older than 3s grace

            def make_launcher(plat, *, unresolved_first=False):
                cnt = {"n": 0}
                def _launch(p, _url):
                    cnt["n"] += 1
                    c_dict = {
                        "client_id": f"{plat}_{p['id']}",
                        "platform": plat,
                        "secondary_tab": False,
                    }
                    # Simulate unresolved email/profile on 1st Flow launch to test Pass 2 isolation
                    if not (unresolved_first and cnt["n"] == 1):
                        c_dict["email"] = p["email"]
                    srv.clients.append(c_dict)
                    return True, "ok"
                return _launch

            def fake_close(p, _srv, cid):
                srv.clients = [c for c in srv.clients if c["client_id"] != cid]
                return True, "closed"

            sched_hosted = BrowserWaveScheduler(
                model, srv, launcher_fn=make_launcher("flow", unresolved_first=True), closer_fn=fake_close,
                lease_manager=lm, dock_manager=dock, owner_label="🤖 全局托管(Flow)",
            )
            sched_story_flow = BrowserWaveScheduler(
                model, srv, launcher_fn=make_launcher("flow"), closer_fn=fake_close,
                lease_manager=lm, dock_manager=dock, owner_label="🎬 故事视频(Flow)",
            )
            sched_story_muse = BrowserWaveScheduler(
                model, srv, launcher_fn=make_launcher("muse"), closer_fn=fake_close,
                lease_manager=lm, dock_manager=dock, owner_label="🎬 故事视频(Muse)",
            )
            sched_gpt = BrowserWaveScheduler(
                model, srv, launcher_fn=make_launcher("chatgpt"), closer_fn=fake_close,
                lease_manager=lm, dock_manager=dock, owner_label="🎨 全自动生图(GPT)",
            )

            try:
                # 1) 全局托管 takes 3 slots (stale slot 0 pruned -> gets slots {0, 1, 2})
                self.assertTrue(sched_hosted.start(
                    hosted_flow_profs, wave_size=3, platform="flow", stagger_sec=0.0,
                    connect_timeout_sec=2.0, rolling_pool=True,
                ))
                _pump(app, 60)
                hosted_slots = {
                    dock.get_slot_for_profile(pid)["slot_index"]
                    for pid in sched_hosted._rolling_active.keys()
                }
                self.assertEqual(hosted_slots, {0, 1, 2})

                # 2) 故事视频多引擎 starts while 全局托管 is running -> Flow(2) + Muse(1) get {3, 4, 5}, ZERO stealing!
                self.assertTrue(sched_story_flow.start(
                    story_flow_profs, wave_size=2, platform="flow", stagger_sec=0.0,
                    connect_timeout_sec=2.0, rolling_pool=True,
                ))
                self.assertTrue(sched_story_muse.start(
                    story_muse_profs, wave_size=1, platform="muse", stagger_sec=0.0,
                    connect_timeout_sec=2.0, rolling_pool=True,
                ))
                _pump(app, 60)
                story_slots = {
                    dock.get_slot_for_profile(pid)["slot_index"]
                    for pid in (list(sched_story_flow._rolling_active.keys()) + list(sched_story_muse._rolling_active.keys()))
                }
                self.assertEqual(len(story_slots), 3)
                self.assertTrue(hosted_slots.isdisjoint(story_slots), f"Story collided with hosted: {hosted_slots} vs {story_slots}")

                # Verify zero client-ID overlap between concurrent Flow schedulers
                hosted_cids = set(sched_hosted._rolling_cid_to_pid.keys())
                story_flow_cids = set(sched_story_flow._rolling_cid_to_pid.keys())
                self.assertEqual(len(hosted_cids), 3)
                self.assertEqual(len(story_flow_cids), 2)
                self.assertTrue(hosted_cids.isdisjoint(story_flow_cids), "Concurrent Flow schedulers must NEVER steal clients!")

                # 3) 全自动生图 starts while BOTH are running -> grabs remaining 2 slots {6, 7} immediately!
                self.assertTrue(sched_gpt.start(
                    gpt_profs, wave_size=4, platform="chatgpt", stagger_sec=0.0,
                    connect_timeout_sec=2.0, rolling_pool=True,
                ))
                _pump(app, 60)
                gpt_slots = {
                    dock.get_slot_for_profile(pid)["slot_index"]
                    for pid in sched_gpt._rolling_active.keys()
                }
                self.assertEqual(len(gpt_slots), 2)
                self.assertEqual(hosted_slots | story_slots | gpt_slots, set(range(8)))
                self.assertTrue(gpt_slots.isdisjoint(hosted_slots | story_slots))
                self.assertEqual(dock.snapshot()["used_slots"], 8)
                self.assertEqual(dock.snapshot()["free_slots"], 0)
            finally:
                sched_hosted.stop(silent=True)
                sched_story_flow.stop(silent=True)
                sched_story_muse.stop(silent=True)
                sched_gpt.stop(silent=True)
                self.assertEqual(dock.snapshot()["used_slots"], 0)

    def test_fair_slot_handoff_prevents_self_regrab_starvation(self):
        """Regression: when 全局托管 holds 4/4 slots and 故事视频 is waiting, completing 1 全局托管 window hands off the slot to 故事视频 instead of 0ms self-regrab!"""
        app = _get_app()
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir(parents=True)
            model = BrowserManagerModel(ws)
            hosted_profs = [
                model.add_profile({
                    "browser_kind": "chrome",
                    "exe_path": r"C:\Fake\chrome.exe",
                    "user_data_dir": r"C:\Fake\UD",
                    "profile_dir": f"H {i}",
                    "email": f"h{i}@example.com",
                })
                for i in range(1, 7)
            ]
            story_profs = [
                model.add_profile({
                    "browser_kind": "chrome",
                    "exe_path": r"C:\Fake\chrome.exe",
                    "user_data_dir": r"C:\Fake\UD",
                    "profile_dir": f"S {i}",
                    "email": f"s{i}@example.com",
                })
                for i in range(1, 4)
            ]
            srv = _MockPluginServer()
            lm = BrowserProfileLeaseManager()
            dock = BrowserDockSlotManager()
            dock.configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)

            def make_launcher(plat):
                def _launch(p, _url):
                    srv.clients.append({"client_id": f"{plat}_{p['id']}", "email": p["email"], "platform": plat})
                    return True, "ok"
                return _launch

            def fake_close(p, _srv, cid):
                srv.clients = [c for c in srv.clients if c["client_id"] != cid]
                return True, "closed"

            sched_hosted = BrowserWaveScheduler(
                model, srv, launcher_fn=make_launcher("flow"), closer_fn=fake_close,
                lease_manager=lm, dock_manager=dock, owner_label="🤖 全局托管(Flow)",
            )
            sched_story = BrowserWaveScheduler(
                model, srv, launcher_fn=make_launcher("muse"), closer_fn=fake_close,
                lease_manager=lm, dock_manager=dock, owner_label="🎬 故事视频(Muse)",
            )

            try:
                # Hosted fills all 4 slots with 2 extra profiles still in its pool
                self.assertTrue(sched_hosted.start(
                    hosted_profs, wave_size=4, platform="flow", stagger_sec=0.0,
                    connect_timeout_sec=2.0, rolling_pool=True,
                ))
                _pump(app, 60)
                self.assertEqual(sched_hosted.rolling_active_count(), 4)

                # Story starts while 4/4 full -> enters waiting queue
                self.assertTrue(sched_story.start(
                    story_profs, wave_size=2, platform="muse", stagger_sec=0.0,
                    connect_timeout_sec=2.0, rolling_pool=True,
                ))
                _pump(app, 60)
                self.assertEqual(sched_story.rolling_active_count(), 0)
                self.assertTrue(dock.has_other_waiters(sched_hosted._owner_id))

                # Hosted finishes 1 browser -> MUST yield to waiting Story instead of 0ms self-regrab!
                first_cid = f"flow_{hosted_profs[0]['id']}"
                sched_hosted.complete_single_client(first_cid, reason="done", close_browser=True)
                _pump(app, 180)
                self.assertEqual(
                    sched_story.rolling_active_count(), 1,
                    "Waiting Story scheduler MUST claim the freed slot instead of being starved by Hosted!",
                )
                self.assertEqual(sched_hosted.rolling_active_count(), 3)
                self.assertEqual(dock.get_slot_for_profile(story_profs[0]["id"])["slot_index"], 0)
            finally:
                sched_hosted.stop(silent=True)
                sched_story.stop(silent=True)

    def test_hosted_disconnect_ignores_other_modules_and_story_dialog_dock_switch(self):
        """Regression: HostedModeWidget ignores disconnects from other modules, and StoryDualWaveConfigDialog shows live slots + inline switcher."""
        app = _get_app()
        from views.hosted_mode_widget import HostedModeWidget
        from views.story_video_tab import StoryDualWaveConfigDialog

        # 1) HostedModeWidget disconnect isolation
        from types import SimpleNamespace
        retired_calls = []
        err_set = set()
        dummy = SimpleNamespace(
            _flow_rolling_retired_cids=set(),
            _flow_rolling_client_had_error=err_set,
            _flow_wave_ready_cids={"hosted_cid_1"},
            _flow_rolling_cid_to_pid={"hosted_cid_1": "p_h1"},
            _flow_rolling_probes={},
            _flow_rolling_post_points={},
            _flow_wave_scheduler=None,
            plan={"hosted_cid_1": {"cid": "hosted_cid_1"}},
            batches=[],
            _retire_flow_rolling_client=lambda cid, **kw: retired_calls.append(cid),
            _mark_rolling_client_error=lambda cid: err_set.add(cid),
            _is_muse_in_nav_grace=lambda cid: False,
            _clear_rolling_run_watchdog=lambda cid: None,
            _pump_rolling_uploads=lambda: None,
        )

        HostedModeWidget._on_flow_rolling_client_disconnected(dummy, "story_muse_cid_99")
        self.assertEqual(retired_calls, [], "HostedModeWidget must ignore disconnect of Story/GPT browsers!")
        self.assertEqual(dummy._flow_rolling_client_had_error, set())

        # 2) StoryDualWaveConfigDialog live dock banner & inline 4<->8 switcher
        dock = get_browser_dock_manager()
        dock.clear_all()
        dock.configure(enabled=True, mode=DOCK_MODE_FULL_8, zoom_pct=50)
        for i in range(3):
            dock.acquire_slot(f"hosted_p{i}", owner_id="wave_hosted", platform="flow")

        dlg = StoryDualWaveConfigDialog(
            groups=["Muse分组"],
            checked_count=0,
            total_count=10,
            pending_muse=5,
            flow_pending_count=3,
        )
        try:
            self.assertIsNotNone(dlg.combo_dock_mode)
            self.assertIn("已用 3/8", dlg._dock_lbl.text())
            self.assertIn("剩余 5 空位", dlg._dock_lbl.text())
            idx4 = dlg.combo_dock_mode.findData("right_4")
            dlg.combo_dock_mode.setCurrentIndex(idx4)
            _pump(app, 30)
            self.assertEqual(dock.mode, DOCK_MODE_RIGHT_4)
            self.assertIn("已用 3/4", dlg._dock_lbl.text())
            self.assertIn("剩余 1 空位", dlg._dock_lbl.text())
        finally:
            dlg.close()


if __name__ == "__main__":
    unittest.main()
