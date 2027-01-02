# -*- coding: utf-8 -*-
"""
自动化测试：
1. 浏览器管理内置分组补全（Vids分组 / Dola分组 / PixVerse分组）与旧配置无损一次性迁移；
2. Google Vids 默认首页 https://docs.google.com/videos/、专属文档记忆页、#fc_pid + #scene 锚点共存与剥离；
3. 同浏览器同时打开 Flow + Vids 标签页时的 PluginServer 平台分组隔离（互不降级为 secondary_tab）；
4. BrowserManagerTabWidget、BrowserPageSettingsDialog、RememberOnlinePagesDialog 无头 PyQt6 全链路验证。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication

from models.browser_manager_model import (
    BrowserManagerModel,
    DEFAULT_FLOW_URL,
    DEFAULT_MUSE_URL,
    DEFAULT_VIDS_URL,
    attach_launch_profile_tag,
    extract_launch_profile_id,
    is_default_vids_url,
)
from services.plugin_server import PluginServer
from views.browser_manager_tab import (
    BrowserManagerTabWidget,
    BrowserPageSettingsDialog,
    RememberOnlinePagesDialog,
)
from views.table_delegates import MemoryDotsDelegate


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class _FakeSocket:
    def __init__(self):
        self.sent: list[str] = []
        self._alive = True

    def isValid(self) -> bool:
        return self._alive

    def sendTextMessage(self, text: str) -> int:
        self.sent.append(text)
        return len(text)

    def close(self) -> None:
        self._alive = False


class _FakePluginServer:
    def __init__(self, clients: list[dict]):
        self._clients = list(clients)
        self.queried_urls = 0

    def is_running(self) -> bool:
        return True

    def start(self) -> bool:
        return True

    def get_online_clients(self, platform=None):
        if not platform:
            return list(self._clients)
        return [c for c in self._clients if c.get("platform") == platform]

    get_all_clients = get_online_clients

    def query_all_clients_urls(self, platform=None):
        self.queried_urls += 1
        return len(self._clients)

    def query_all_clients_points(self, platform=None, params=None):
        return len(self._clients)


class TestBrowserManagerVidsAndGroups(unittest.TestCase):
    def test_fresh_model_has_vids_dola_pixverse_groups_and_default_vids_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            m = BrowserManagerModel(tmp)
            self.assertEqual(DEFAULT_VIDS_URL, "https://docs.google.com/videos/")
            self.assertEqual(DEFAULT_MUSE_URL, "https://muse.ai/thread/new")
            self.assertEqual(m.defaults.get("vids_url"), "https://docs.google.com/videos/")
            self.assertEqual(m.defaults.get("muse_url"), "https://muse.ai/thread/new")
            for grp in ("Vids分组", "Dola分组", "PixVerse分组", "Muse分组"):
                self.assertIn(grp, m.groups)
            self.assertEqual(m.get_group_color("Vids分组"), "#EA580C")
            self.assertEqual(m.get_group_color("Dola分组"), "#0EA5E9")
            self.assertEqual(m.get_group_color("PixVerse分组"), "#EC4899")
            self.assertEqual(m.get_group_color("Muse分组"), "#4F46E5")

            prof = m.add_profile({
                "browser_kind": "brave",
                "exe_path": r"C:\Brave\brave.exe",
                "user_data_dir": r"C:\Brave\UD",
                "profile_dir": "Profile 1",
                "display_name": "用户1",
            })
            self.assertEqual(prof["vids_url"], "https://docs.google.com/videos/")
            self.assertEqual(m.get_effective_url(prof, "vids"), "https://docs.google.com/videos/")
            self.assertEqual(m.get_effective_url(prof, "muse"), "https://muse.ai/thread/new")

    def test_legacy_config_lossless_migration_and_respects_future_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / BrowserManagerModel.FILE_NAME
            legacy = {
                "version": 2,
                "installations": [],
                "groups": [
                    "默认分组",
                    "Flow分组",
                    "Flow Pro分组",
                    "Flow Ultra分组",
                    "RunningHub分组",
                    "GPT",
                    "GPT Pro",
                ],
                "group_colors": {
                    "GPT": "#10A37F",
                    "GPT Pro": "#0D9488",
                },
                "profiles": [
                    {
                        "id": "p_legacy_1",
                        "browser_kind": "brave",
                        "exe_path": r"C:\Brave\brave.exe",
                        "user_data_dir": r"C:\Brave\UD",
                        "profile_dir": "Profile 1",
                        "display_name": "用户1",
                        "email": "user1@example.com",
                        "group": "GPT",
                        "groups": ["GPT", "Flow分组"],
                        "flow_url": "https://flow.google.com/project/abc-123?hl=zh-CN",
                    }
                ],
                "defaults": {
                    "flow_url": DEFAULT_FLOW_URL,
                },
            }
            cfg_path.write_text(json.dumps(legacy, ensure_ascii=False, indent=2), encoding="utf-8")

            m = BrowserManagerModel(tmp)
            # 1) 新增内置分组插入在 Flow Ultra分组 之后，保留用户自定义分组 GPT / GPT Pro
            self.assertEqual(
                m.groups,
                [
                    "默认分组",
                    "Flow分组",
                    "Flow Pro分组",
                    "Flow Ultra分组",
                    "Vids分组",
                    "Dola分组",
                    "PixVerse分组",
                    "Muse分组",
                    "Gemini分组",
                    "RunningHub分组",
                    "GPT",
                    "GPT Pro",
                ],
            )
            # 2) 既有分身标签与 Flow 记忆页零改写，且自动补全 vids_url 默认入口
            p = m.get_profile("p_legacy_1")
            self.assertIsNotNone(p)
            self.assertEqual(p["groups"], ["GPT", "Flow分组"])
            self.assertEqual(p["flow_url"], "https://flow.google.com/project/abc-123?hl=zh-CN")
            self.assertEqual(p["vids_url"], "https://docs.google.com/videos/")

            # 3) 用户主动删除某个分组后，再次加载不会强制复活
            self.assertTrue(m.remove_group("Dola分组"))
            self.assertTrue(m.remove_group("Muse分组"))
            m2 = BrowserManagerModel(tmp)
            self.assertNotIn("Dola分组", m2.groups)
            self.assertNotIn("Muse分组", m2.groups)
            self.assertIn("Vids分组", m2.groups)
            self.assertIn("PixVerse分组", m2.groups)

    def test_v217_to_v218_migration_adds_muse_group_even_when_vids_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / BrowserManagerModel.FILE_NAME
            v217_cfg = {
                "version": 2,
                "groups": [
                    "默认分组",
                    "Flow分组",
                    "Flow Pro分组",
                    "Flow Ultra分组",
                    "Vids分组",
                    "Dola分组",
                    "PixVerse分组",
                    "RunningHub分组",
                ],
                "profiles": [],
                "defaults": {
                    "builtin_groups_vids_dola_px_migrated": True,
                },
            }
            cfg_path.write_text(json.dumps(v217_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            m = BrowserManagerModel(tmp)
            self.assertIn("Muse分组", m.groups)
            self.assertEqual(m.groups.index("Muse分组"), m.groups.index("PixVerse分组") + 1)
            self.assertEqual(m.defaults.get("muse_url"), "https://muse.ai/thread/new")

    def test_vids_url_helpers_and_remember_online_page(self):
        self.assertTrue(is_default_vids_url(""))
        self.assertTrue(is_default_vids_url("https://docs.google.com/videos/"))
        self.assertTrue(is_default_vids_url("https://docs.google.com/videos"))
        self.assertTrue(is_default_vids_url("https://docs.google.com/videos/u/0/"))
        self.assertTrue(is_default_vids_url("https://docs.google.com/videos/#fc_pid=abc123"))

        vids_doc = "https://docs.google.com/videos/d/13BWH18xXPXMPY0aSviWwmy5FJ/edit?scene=id.p#scene=id.p"
        self.assertFalse(is_default_vids_url(vids_doc))

        tagged = attach_launch_profile_tag(vids_doc, "prof_v1")
        self.assertIn("#scene=id.p&fc_pid=prof_v1", tagged)
        pid_out, clean_out = extract_launch_profile_id(tagged)
        self.assertEqual(pid_out, "prof_v1")
        self.assertEqual(clean_out, vids_doc)

        with tempfile.TemporaryDirectory() as tmp:
            m = BrowserManagerModel(tmp)
            prof = m.add_profile({
                "id": "prof_v1",
                "browser_kind": "brave",
                "exe_path": r"C:\Brave\brave.exe",
                "user_data_dir": r"C:\Brave\UD",
                "profile_dir": "Profile 1",
                "flow_url": "https://flow.google.com/project/flow-keep?hl=zh-CN",
            })

            # 自动归档：保存 Vids 文档页时不影响已有 flow_url，且剥离 #fc_pid 保留 #scene=id.p
            updated_prof, field = m.remember_url_for_profile(
                "prof_v1",
                tagged,
                target_mode="auto",
                instance_id="FC-VIDS1",
                email="vids1@example.com",
            )
            self.assertEqual(field, "vids_url")
            self.assertEqual(updated_prof["vids_url"], vids_doc)
            self.assertEqual(updated_prof["flow_url"], "https://flow.google.com/project/flow-keep?hl=zh-CN")
            self.assertEqual(m.get_effective_url(updated_prof, "vids"), vids_doc)

            # remember_client_url 不允许首页覆写已有 /d/ 具体文档页
            _, changed_home = m.remember_client_url(
                {
                    "instance_id": "FC-VIDS1",
                    "platform": "vids",
                    "url": "https://docs.google.com/videos/u/0/",
                },
                force=True,
            )
            self.assertFalse(changed_home)
            self.assertEqual(m.get_profile("prof_v1")["vids_url"], vids_doc)

            # 重置记忆页同时恢复 Vids 首页
            cnt = m.reset_profile_urls(["prof_v1"])
            self.assertEqual(cnt, 1)
            self.assertEqual(m.get_profile("prof_v1")["vids_url"], DEFAULT_VIDS_URL)

    def test_plugin_server_separates_flow_and_vids_tabs_in_same_browser(self):
        _ensure_app()
        ps = PluginServer(port=0)
        s_flow = _FakeSocket()
        s_vids = _FakeSocket()
        ps.clients[s_flow] = {"client_id": "tmp_f", "name": "tmp_f", "remaining_points": 0, "status": "idle"}
        ps.clients[s_vids] = {"client_id": "tmp_v", "name": "tmp_v", "remaining_points": 0, "status": "idle"}

        ps.on_message_received(
            s_flow,
            json.dumps({
                "type": "online",
                "client_id": "flow_ext_1",
                "instance_id": "FC-DUAL1",
                "browser_session": "SESS_1",
                "email": "dual@example.com",
                "url": "https://flow.google.com/project/p-dual-1",
                "platform": "flow",
            }),
        )
        ps.on_message_received(
            s_vids,
            json.dumps({
                "type": "online",
                "client_id": "flow_ext_2",
                "instance_id": "FC-DUAL1",
                "browser_session": "SESS_1",
                "email": "dual@example.com",
                "url": "https://docs.google.com/videos/d/v-dual-1/edit?scene=id.p#scene=id.p",
                "platform": "vids",
            }),
        )

        info_f = ps.clients[s_flow]
        info_v = ps.clients[s_vids]
        self.assertEqual(info_f["platform"], "flow")
        self.assertEqual(info_f["client_id"], "FC-DUAL1")
        self.assertFalse(info_f.get("secondary_tab"))

        self.assertEqual(info_v["platform"], "vids")
        self.assertEqual(info_v["client_id"], "FC-DUAL1@vids")
        self.assertFalse(info_v.get("secondary_tab"))

        self.assertEqual([c["client_id"] for c in ps.get_online_clients("vids")], ["FC-DUAL1@vids"])
        self.assertEqual({c["client_id"] for c in ps.get_online_clients("flow")}, {"FC-DUAL1", "FC-DUAL1@vids"})

    def test_ui_groups_open_vids_4dots_settings_and_remember_dialog(self):
        app = _ensure_app()
        with tempfile.TemporaryDirectory() as tmp:
            m = BrowserManagerModel(tmp)
            p1 = m.add_profile({
                "id": "p_ui_1",
                "browser_kind": "brave",
                "exe_path": r"C:\Brave\brave.exe",
                "user_data_dir": r"C:\Brave\UD",
                "profile_dir": "Profile 1",
                "display_name": "用户1",
                "email": "ui1@example.com",
                "instance_id": "FC-UI1",
            })

            fake_ps = _FakePluginServer([
                {
                    "client_id": "FC-UI1",
                    "instance_id": "FC-UI1",
                    "email": "ui1@example.com",
                    "platform": "flow",
                    "url": "https://flow.google.com/project/flow-ui-1",
                },
                {
                    "client_id": "FC-UI1@vids",
                    "instance_id": "FC-UI1",
                    "email": "ui1@example.com",
                    "platform": "vids",
                    "url": "https://docs.google.com/videos/d/vids-ui-1/edit?scene=id.p#scene=id.p",
                },
            ])

            tab = BrowserManagerTabWidget(m, plugin_server=fake_ps)
            try:
                app.processEvents()
                # 1) 快捷标签栏包含 Vids分组 / Dola分组 / PixVerse分组 / Muse分组
                for g in ("Vids分组", "Dola分组", "PixVerse分组", "Muse分组"):
                    self.assertIn(g, tab._quick_tag_buttons)

                # 2) 底部栏包含 🎥 开Vids 与 ✨ 开Muse 且最小宽度不超标
                self.assertEqual(tab.btn_batch_open_vids.text(), "🎥 开Vids")
                self.assertEqual(tab.btn_batch_open_muse.text(), "✨ 开Muse")
                self.assertLessEqual(tab.minimumSizeHint().width(), 1050)

                # 3) 单行快捷按钮包含 Vids / Muse / Gem 且全部 8 按钮分发正确
                self.assertEqual(tab._action_delegate.labels, ["Flow", "Vids", "Dola", "PX", "Muse", "Gem", "GPT", "关"])
                calls = []
                tab._launch_single = lambda pid, plat: calls.append(("launch", pid, plat))
                tab._close_single = lambda pid: calls.append(("close", pid))
                for idx in range(8):
                    tab._on_action_btn_clicked(0, idx)
                self.assertEqual(
                    calls,
                    [
                        ("launch", p1["id"], "flow"),
                        ("launch", p1["id"], "vids"),
                        ("launch", p1["id"], "dola"),
                        ("launch", p1["id"], "pixverse"),
                        ("launch", p1["id"], "muse"),
                        ("launch", p1["id"], "gemini"),
                        ("launch", p1["id"], "chatgpt"),
                        ("close", p1["id"]),
                    ],
                )

                # 4) 在线状态同时展示 Flow+Vids，4 色记忆页圆球初始均为未记忆
                self.assertEqual(len(MemoryDotsDelegate._SPECS), 4)
                status_txt = tab.tbl_profiles.item(0, tab.COL_STATUS).text()
                self.assertIn("Flow+Vids", status_txt)
                dots0 = tab.tbl_profiles.item(0, tab.COL_MEM_DOTS).data(0x0100)
                self.assertFalse(dots0["vids_mem"])
                self.assertEqual(dots0["vids_url"], DEFAULT_VIDS_URL)

                # 5) 「📌 记在线页」同时列出 Flow 与 Vids 标签并自动分别归档到 flow_url 与 vids_url
                dlg = RememberOnlinePagesDialog(m, fake_ps, parent=tab)
                try:
                    self.assertEqual(dlg.tbl_online.rowCount(), 2)
                    self.assertGreaterEqual(dlg.combo_target_mode.findData("vids"), 0)
                    saved, summary = dlg.save_selected()
                    self.assertEqual(saved, 2)
                    self.assertIn("Vids页", summary)
                    self.assertIn("Flow页", summary)
                finally:
                    dlg.close()

                tab.refresh_table()
                dots1 = tab.tbl_profiles.item(0, tab.COL_MEM_DOTS).data(0x0100)
                self.assertTrue(dots1["flow_mem"])
                self.assertTrue(dots1["vids_mem"])
                self.assertEqual(
                    dots1["vids_url"],
                    "https://docs.google.com/videos/d/vids-ui-1/edit?scene=id.p#scene=id.p",
                )
                self.assertIn("V:1", tab.lbl_stats.text())

                # 6) 网页设置弹窗支持批量修改 Vids 记忆页与默认 Vids 入口
                sdlg = BrowserPageSettingsDialog(m, selected_ids=[p1["id"]], filtered_ids=[p1["id"]], parent=tab)
                try:
                    sdlg.chk_apply_vids.setChecked(True)
                    sdlg.edt_vids_url.setText("https://docs.google.com/videos/d/batch-set-99/edit")
                    sdlg._on_apply_batch_urls()
                    self.assertEqual(
                        m.get_profile(p1["id"])["vids_url"],
                        "https://docs.google.com/videos/d/batch-set-99/edit",
                    )
                    sdlg.edt_def_vids.setText("https://docs.google.com/videos/u/0/")
                    sdlg.edt_def_muse.setText("https://muse.ai/videos")
                    sdlg._on_save_and_close()
                    self.assertEqual(m.defaults["vids_url"], "https://docs.google.com/videos/u/0/")
                    self.assertEqual(m.defaults["muse_url"], "https://muse.ai/videos")
                finally:
                    sdlg.close()
            finally:
                tab.cleanup()
                tab.close()

    def test_quick_tag_delete_and_protection(self):
        from unittest.mock import patch
        from PyQt6.QtWidgets import QMessageBox

        app = _ensure_app()
        with tempfile.TemporaryDirectory() as tmp:
            m = BrowserManagerModel(tmp)
            m.add_group("未成年")
            p1 = m.add_profile({
                "id": "p_del_1",
                "browser_kind": "chrome",
                "exe_path": r"C:\Chrome\chrome.exe",
                "user_data_dir": str(Path(tmp) / "ud_a"),
                "profile_dir": "Default",
                "display_name": "账号A",
                "groups": ["未成年"],
            })
            tab = BrowserManagerTabWidget(m, plugin_server=_FakePluginServer([]))
            emitted = []
            tab.groups_changed.connect(lambda: emitted.append(True))
            try:
                app.processEvents()
                # 非默认标签有内联 × 删除按钮，默认分组无删除按钮
                self.assertIn("未成年", tab._quick_tag_buttons)
                self.assertIn("未成年", tab._quick_tag_delete_buttons)
                self.assertIn("默认分组", tab._quick_tag_buttons)
                self.assertNotIn("默认分组", tab._quick_tag_delete_buttons)

                # 默认分组禁止删除
                self.assertFalse(tab._on_delete_group_requested("默认分组"))
                self.assertIn("默认分组", m.groups)

                # 将筛选框切换到待删标签
                idx = tab.combo_group_filter.findData("未成年")
                self.assertGreater(idx, 0)
                tab.combo_group_filter.setCurrentIndex(idx)

                # 取消确认时保留标签（模拟直接点击胶囊上的 × 按钮）
                with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
                    tab._quick_tag_delete_buttons["未成年"].click()
                self.assertIn("未成年", m.groups)
                self.assertIn("未成年", tab._quick_tag_buttons)

                # 确认删除后清理标签、回退默认分组、筛选器回退全部分组并发出信号
                with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                    tab._quick_tag_delete_buttons["未成年"].click()
                self.assertNotIn("未成年", m.groups)
                self.assertNotIn("未成年", tab._quick_tag_buttons)
                self.assertNotIn("未成年", tab._quick_tag_delete_buttons)
                self.assertEqual(m.get_profile_groups(m.get_profile(p1["id"])), ["默认分组"])
                self.assertEqual(tab.combo_group_filter.currentData(), "__ALL__")
                self.assertEqual(tab.lbl_tag_hint.text(), "已删除标签「未成年」")
                self.assertEqual(len(emitted), 1)
                self.assertLessEqual(tab.minimumSizeHint().width(), 1050)
            finally:
                tab.cleanup()
                tab.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
