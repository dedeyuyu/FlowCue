# -*- coding: utf-8 -*-
"""
端到端测试：浏览器管理自定义网站预设入口（网页设置管理）+ 底部「🌐 开自定义」弹窗批量打开。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from models.browser_manager_model import BrowserManagerModel, normalize_custom_web_url
from services.browser_launcher import build_launch_command


class TestBrowserCustomEntries(unittest.TestCase):
    def test_01_url_normalization_and_security_validation(self):
        self.assertEqual(normalize_custom_web_url("https://studio.youtube.com/"), "https://studio.youtube.com/")
        self.assertEqual(normalize_custom_web_url("http://localhost:8080/test"), "http://localhost:8080/test")
        self.assertEqual(normalize_custom_web_url("drive.google.com/drive/my-drive"), "https://drive.google.com/drive/my-drive")
        # Chromium 系浏览器内置设置/扩展页面（如 Brave 狮子头 / Chrome / Edge）应放行并规范化协议大小写
        self.assertEqual(normalize_custom_web_url("brave://settings/downloads"), "brave://settings/downloads")
        self.assertEqual(normalize_custom_web_url("BRAVE://extensions"), "brave://extensions")
        self.assertEqual(normalize_custom_web_url("chrome://settings/downloads"), "chrome://settings/downloads")
        self.assertEqual(normalize_custom_web_url("edge://settings/downloads"), "edge://settings/downloads")

        for bad in (
            "",
            "   ",
            "javascript:alert(1)",
            "file:///C:/Windows/win.ini",
            "data:text/html,<h1>x</h1>",
            "ftp://example.com/a",
            "brave://",
            "brave://-invalid",
            "chrome:settings",
            "https://a.com\nfoo",
        ):
            with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                normalize_custom_web_url(bad)

    def test_02_model_crud_persistence_and_clean_launch_cmd(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            m = BrowserManagerModel(ws)
            self.assertEqual(m.get_custom_entries(), [])

            e1 = m.add_custom_entry("YouTube Studio", "studio.youtube.com")
            self.assertEqual(e1["name"], "YouTube Studio")
            self.assertEqual(e1["url"], "https://studio.youtube.com")

            e2 = m.add_custom_entry("", "https://drive.google.com/")
            self.assertEqual(e2["name"], "drive.google.com")

            updated = m.update_custom_entry(e2["id"], "Google 云盘", "https://drive.google.com/drive/my-drive")
            self.assertIsNotNone(updated)
            self.assertEqual(updated["name"], "Google 云盘")
            self.assertEqual(updated["url"], "https://drive.google.com/drive/my-drive")

            m.set_last_custom_url("https://colab.research.google.com/#create=true")

            # Reload from disk
            m2 = BrowserManagerModel(ws)
            entries = m2.get_custom_entries()
            self.assertEqual(len(entries), 2)
            self.assertEqual(entries[0]["name"], "YouTube Studio")
            self.assertEqual(entries[1]["name"], "Google 云盘")
            self.assertEqual(m2.defaults["last_custom_url"], "https://colab.research.google.com/#create=true")

            # Remove
            self.assertTrue(m2.remove_custom_entry(e1["id"]))
            self.assertEqual(len(BrowserManagerModel(ws).get_custom_entries()), 1)

            # Custom launch command MUST NOT append #fc_pid when attach_profile_tag=False
            prof = {"id": "p_test1", "exe_path": "C:\\chrome.exe", "user_data_dir": "C:\\ud", "profile_dir": "Profile 1"}
            cmd_custom = build_launch_command(prof, "https://example.com/#/dashboard", attach_profile_tag=False)
            self.assertEqual(cmd_custom[-1], "https://example.com/#/dashboard")
            self.assertNotIn("fc_pid", cmd_custom[-1])

            # Browser internal URL (brave://settings/downloads) launches cleanly and NEVER gets #fc_pid appended
            cmd_brave = build_launch_command(prof, "brave://settings/downloads", attach_profile_tag=False)
            self.assertEqual(cmd_brave[-1], "brave://settings/downloads")
            cmd_brave_tagged = build_launch_command(prof, "brave://settings/downloads", attach_profile_tag=True)
            self.assertEqual(cmd_brave_tagged[-1], "brave://settings/downloads")
            with self.assertRaises(ValueError):
                build_launch_command(prof, "file:///C:/Windows/win.ini", attach_profile_tag=False)

            # Default auto-generated preset name for internal browser URL keeps full protocol + path
            e_brave = m.add_custom_entry("", "brave://settings/downloads")
            self.assertEqual(e_brave["name"], "brave://settings/downloads")
            self.assertEqual(e_brave["url"], "brave://settings/downloads")

            cmd_tagged = build_launch_command(prof, "https://labs.google/fx/zh/tools/flow", attach_profile_tag=True)
            self.assertIn("fc_pid=p_test1", cmd_tagged[-1])

    def test_03_dialogs_and_browser_manager_tab_ui(self):
        from PyQt6.QtWidgets import QApplication
        from views.browser_manager_tab import (
            BrowserManagerTabWidget,
            BrowserPageSettingsDialog,
            CustomUrlBatchLaunchDialog,
        )

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            m = BrowserManagerModel(ws)

            # 1) Page Settings Dialog: add, select, update, delete presets
            dlg_set = BrowserPageSettingsDialog(m)
            dlg_set.edt_custom_name.setText("Gmail 邮箱")
            dlg_set.edt_custom_url.setText("mail.google.com")
            dlg_set._on_add_custom_entry()
            self.assertEqual(dlg_set.list_custom_entries.count(), 1)
            self.assertEqual(m.get_custom_entries()[0]["url"], "https://mail.google.com")

            dlg_set.list_custom_entries.setCurrentRow(0)
            app.processEvents()
            self.assertTrue(dlg_set.btn_update_custom.isEnabled())
            dlg_set.edt_custom_name.setText("Gmail 主页")
            dlg_set._on_update_custom_entry()
            self.assertEqual(m.get_custom_entries()[0]["name"], "Gmail 主页")

            # Add second preset via pending input on Save & Close
            dlg_set.list_custom_entries.clearSelection()
            dlg_set._on_custom_entry_selected(-1)
            dlg_set.edt_custom_name.setText("YouTube")
            dlg_set.edt_custom_url.setText("https://www.youtube.com/")
            dlg_set._on_save_and_close()
            self.assertEqual(len(m.get_custom_entries()), 2)

            # 2) CustomUrlBatchLaunchDialog: select preset & save new direct URL
            dlg_open = CustomUrlBatchLaunchDialog(m, target_count=5)
            self.assertEqual(dlg_open.list_presets.count(), 2)
            # Single-click fills URL
            dlg_open._on_preset_clicked(dlg_open.list_presets.item(1))
            self.assertEqual(dlg_open.edt_url.text(), "https://www.youtube.com/")

            # Enter brand-new link + check save as preset
            dlg_open.edt_url.setText("https://news.ycombinator.com/")
            dlg_open.chk_save_preset.setChecked(True)
            dlg_open.edt_preset_name.setText("HN 科技")
            dlg_open._on_confirm_launch()
            self.assertEqual(dlg_open.selected_url, "https://news.ycombinator.com/")
            self.assertEqual(len(m.get_custom_entries()), 3)
            self.assertEqual(m.get_custom_entries()[-1]["name"], "HN 科技")

            # 3) BrowserManagerTabWidget: verify bottom bar has 开Flow / 开RH / 开GPT / 🌐 开自定义 (no extra buttons!)
            tab = BrowserManagerTabWidget(m, plugin_server=None)
            app.processEvents()
            self.assertEqual(tab.btn_batch_open_flow.text(), "🚀 开Flow")
            self.assertEqual(tab.btn_batch_open_rh.text(), "🎬 开RH")
            self.assertEqual(tab.btn_batch_open_gpt.text(), "🤖 开GPT")
            self.assertEqual(tab.btn_batch_open_custom.text(), "🌐 开自定义")
            self.assertLessEqual(tab.minimumSizeHint().width(), 1100)
            tab.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
