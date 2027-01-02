# -*- coding: utf-8 -*-
"""
Regression tests ensuring FlowCue's browser dock / auto-tile NEVER touches:
1. Browsers without FlowCue extension installed (even if sharing Google email / PID / profile_dir).
2. Browsers on non-generation pages (Google Sheets, Google Docs, Google Slides, arbitrary websites).
3. Manually opened browsers that were NOT assigned/owned by a FlowCue task scheduler.
4. Background tabs when the user switched to another tab in the same window.
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication

from services import browser_closer as bc
from services.browser_dock_manager import DOCK_MODE_RIGHT_4, get_browser_dock_manager
from services.plugin_server import PluginServer, is_task_generation_url


class _FakeSock:
    def __init__(self):
        self.sent = []

    def sendTextMessage(self, txt):
        self.sent.append(txt)

    def close(self):
        pass


class TestDockStrictEligibility(unittest.TestCase):
    def setUp(self):
        QApplication.instance() or QApplication([])
        os.environ["FLOWCUE_TEST_NO_WIN32_PRUNE"] = "1"
        dock = get_browser_dock_manager()
        dock.clear_all()
        dock.configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)

    def tearDown(self):
        dock = get_browser_dock_manager()
        dock.clear_all()
        dock.configure(enabled=True, mode=DOCK_MODE_RIGHT_4, zoom_pct=50)
        os.environ.pop("FLOWCUE_TEST_NO_WIN32_PRUNE", None)

    def test_is_task_generation_url(self):
        # Allowed task generation pages
        self.assertTrue(is_task_generation_url("https://muse.ai/thread/new"))
        self.assertTrue(is_task_generation_url("https://flow.google.com/project/abc"))
        self.assertTrue(is_task_generation_url("https://labs.google/fx/tools/flow"))
        self.assertTrue(is_task_generation_url("https://docs.google.com/videos/d/123/edit"))
        self.assertTrue(is_task_generation_url("https://chatgpt.com/"))
        self.assertTrue(is_task_generation_url("https://gemini.google.com/app"))
        self.assertTrue(is_task_generation_url("https://www.runninghub.ai/runow/"))
        self.assertTrue(is_task_generation_url("https://app.pixverse.ai/"))
        self.assertTrue(is_task_generation_url("https://www.dola.com/chat/"))
        self.assertTrue(is_task_generation_url("https://colab.research.google.com/drive/123"))

        # MUST reject Sheets, Docs, Slides, Drive, and ordinary sites
        self.assertFalse(is_task_generation_url("https://docs.google.com/spreadsheets/d/123/edit"))
        self.assertFalse(is_task_generation_url("https://docs.google.com/document/d/123/edit"))
        self.assertFalse(is_task_generation_url("https://docs.google.com/presentation/d/123/edit"))
        self.assertFalse(is_task_generation_url("https://drive.google.com/drive/folders/123"))
        self.assertFalse(is_task_generation_url("https://www.youtube.com/watch?v=123"))
        self.assertFalse(is_task_generation_url(""))

    def test_strict_hwnd_lookup_never_falls_back_to_email_pid_or_profile(self):
        ps = PluginServer()
        info = {
            "client_id": "FC-OK1@flow",
            "instance_id": "FC-OK1",
            "instance_name": "Flow1",
            "profile_dir": "Profile 1",
            "user_data_dir": r"C:\Fake\UD",
            "browser_pid": 9999,
            "email": "user@gmail.com",
        }
        with mock.patch.object(bc, "find_windows_by_title_token", return_value=[]) as m_tok, \
             mock.patch.object(bc, "find_windows_by_profile_dir", return_value=[111]) as m_prof, \
             mock.patch.object(bc, "find_windows_by_pid", return_value=[222]) as m_pid, \
             mock.patch.object(bc, "find_windows_for_email", return_value=([333], "Profile 1", "user@gmail.com")) as m_mail:
            # Strict dock lookup MUST return None and NEVER touch profile/pid/email fallbacks!
            self.assertIsNone(ps._find_client_os_hwnd(info, strict_tagged_only=True))
            m_tok.assert_called_once_with("[FC-OK1")
            m_prof.assert_not_called()
            m_pid.assert_not_called()
            m_mail.assert_not_called()

            # When window title DOES contain the plugin tag [FC-OK1, it matches accurately!
            m_tok.return_value = [777]
            self.assertEqual(ps._find_client_os_hwnd(info, strict_tagged_only=True), 777)

    def test_no_plugin_and_non_task_page_rejected_even_when_allow_assign_true(self):
        ps = PluginServer()
        dock = get_browser_dock_manager()

        s_no_ext = _FakeSock()
        ps.clients[s_no_ext] = {
            "client_id": "manual_no_ext@gmail.com",
            "instance_id": "",
            "platform": "flow",
            "email": "manual@gmail.com",
            "url": "https://flow.google.com/",
            "socket": s_no_ext,
            "status": "idle",
        }
        res_no_ext = ps.snap_and_zoom_client("manual_no_ext@gmail.com", allow_assign=True, retries=False)
        self.assertFalse(res_no_ext["docked"])
        self.assertEqual(res_no_ext.get("reason"), "no_plugin_instance")
        self.assertEqual(dock.snapshot()["used_slots"], 0)
        self.assertEqual(s_no_ext.sent, [])

        s_sheets = _FakeSock()
        ps.clients[s_sheets] = {
            "client_id": "FC-SH1@flow",
            "instance_id": "FC-SH1",
            "platform": "flow",
            "email": "manual@gmail.com",
            "url": "https://docs.google.com/spreadsheets/d/abc/edit",
            "socket": s_sheets,
            "status": "idle",
        }
        res_sheets = ps.snap_and_zoom_client("FC-SH1@flow", allow_assign=True, retries=False)
        self.assertFalse(res_sheets["docked"])
        self.assertEqual(res_sheets.get("reason"), "not_task_page")
        self.assertEqual(dock.snapshot()["used_slots"], 0)
        self.assertEqual(s_sheets.sent, [])

    def test_online_and_tile_all_skip_unmanaged_browsers_but_dock_active_wave_browsers(self):
        ps = PluginServer()
        dock = get_browser_dock_manager()

        # 1) Manual browser with extension installed on ChatGPT sends `online` -> MUST NOT auto-dock or zoom!
        s_manual = _FakeSock()
        ps.clients[s_manual] = {
            "client_id": "FC-MAN@chatgpt",
            "instance_id": "FC-MAN",
            "name": "ManualGPT",
            "remaining_points": 0,
            "platform": "chatgpt",
            "email": "work@gmail.com",
            "url": "https://chatgpt.com/",
            "socket": s_manual,
            "status": "idle",
        }
        with mock.patch.object(ps, "_snap_client_hwnd_to_rect", return_value=True) as m_snap:
            ps.on_message_received(s_manual, json.dumps({
                "type": "online",
                "client_id": "FC-MAN@chatgpt",
                "instance_id": "FC-MAN",
                "platform": "chatgpt",
                "url": "https://chatgpt.com/",
                "email": "work@gmail.com",
            }))
            self.assertEqual(dock.snapshot()["used_slots"], 0, "Manual browser MUST NOT grab a dock slot on online!")
            m_snap.assert_not_called()
            self.assertFalse(any("set_tab_zoom" in x for x in s_manual.sent))

            # request_os_activate from unmanaged browser must NOT snap or focus either!
            with mock.patch.object(ps, "_focus_client_os_window") as m_focus:
                ps.on_message_received(s_manual, json.dumps({"type": "request_os_activate", "force": True}))
                m_snap.assert_not_called()
                m_focus.assert_not_called()
                self.assertEqual(dock.snapshot()["used_slots"], 0)

        # 2) Wave-managed browser (explicitly assigned slot with owner_id) MUST dock & zoom normally!
        s_wave = _FakeSock()
        ps.clients[s_wave] = {
            "client_id": "FC-WAVE1@muse",
            "instance_id": "FC-WAVE1",
            "platform": "muse",
            "email": "task1@gmail.com",
            "url": "https://muse.ai/thread/new",
            "socket": s_wave,
            "status": "idle",
        }
        slot_idx, _rect = dock.acquire_slot(
            "prof_wave_1",
            owner_id="wave_story_muse",
            owner_label="🎬 故事视频(Muse)",
            platform="muse",
            client_id="FC-WAVE1@muse",
            instance_id="FC-WAVE1",
        )
        self.assertEqual(slot_idx, 0)

        with mock.patch.object(ps, "_snap_client_hwnd_to_rect", return_value=True) as m_snap:
            tiled, skipped = ps.tile_all_online_clients(raise_no_activate=True)
            self.assertEqual(tiled, 1, "Only managed task browser should be tiled")
            self.assertEqual(skipped, 1, "Unmanaged manual browser must be skipped")
            m_snap.assert_called_once()
            self.assertFalse(any("set_tab_zoom" in x for x in s_manual.sent))
            self.assertTrue(any("set_tab_zoom" in x for x in s_wave.sent))

    def test_snap_client_hwnd_passes_strict_tagged_only(self):
        ps = PluginServer()
        info = {"client_id": "FC-T1@muse", "instance_id": "FC-T1", "email": "same@gmail.com"}
        with mock.patch.object(ps, "_find_client_os_hwnd", return_value=None) as m_find, \
             mock.patch.object(bc, "snap_window_to_rect") as m_rect:
            ok = ps._snap_client_hwnd_to_rect(info, (1720, 0, 860, 645), slot_idx=0)
            self.assertFalse(ok)
            m_find.assert_called_once_with(info, strict_tagged_only=True)
            m_rect.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
