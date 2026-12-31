# -*- coding: utf-8 -*-
"""UI Redesign v1.3.17, Popup Parameters, Split View, Collapsible Logs & Global Scaling Tests."""

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QMessageBox


def test_1_config_scale_and_main_reader():
    import main as app_main
    from models.config_manager import ConfigManager

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        assert app_main._read_saved_ui_scale(str(d)) == 1.0

        cm = ConfigManager(d)
        assert cm.ui_scale == 1.0
        assert cm.rh_hosted_orientation == "horizontal"

        cm.ui_scale = 0.75
        cm.rh_hosted_orientation = "vertical"
        cm.save()
        assert app_main._read_saved_ui_scale(str(d)) == 0.75

        cm2 = ConfigManager(d)
        assert cm2.ui_scale == 0.75
        assert cm2.rh_hosted_orientation == "vertical"

        # reset_to_defaults must NOT blow away user's display ui_scale
        cm2.reset_to_defaults()
        cm3 = ConfigManager(d)
        assert cm3.ui_scale == 0.75

        # Clamping bounds check
        (d / ".app_config.json").write_text(json.dumps({"ui_scale": 3.5}), encoding="utf-8")
        cm4 = ConfigManager(d)
        assert cm4.ui_scale == 1.75
        (d / ".app_config.json").write_text(json.dumps({"ui_scale": 0.2}), encoding="utf-8")
        cm5 = ConfigManager(d)
        assert cm5.ui_scale == 0.65
    print("PASS - Test 1: ConfigManager ui_scale clamping, persistence & main._read_saved_ui_scale")


def test_2_settings_dialog_and_log_drawer(app):
    from models.config_manager import ConfigManager
    from views.settings_dialog import SettingsDialog
    from views.ui_widgets import CollapsibleLogDrawer

    # CollapsibleLogDrawer test
    drawer = CollapsibleLogDrawer("运行日志", default_expanded=False)
    assert drawer.is_expanded() is False
    assert drawer.text_edit.isHidden() is True
    drawer.append_log("[22:50:00] 测试最新 1 行进度提示")
    assert "测试最新 1 行进度提示" in drawer.lbl_latest.text()
    drawer.toggle()
    assert drawer.is_expanded() is True
    assert drawer.text_edit.isHidden() is False
    drawer.close()
    drawer.deleteLater()

    # SettingsDialog scale combo test
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d)
        cm.ui_scale = 0.75
        cm.save()

        with patch.object(QMessageBox, "information"):
            dlg = SettingsDialog(cm)
            try:
                assert dlg.combo_ui_scale.currentData() == 0.75
                assert dlg.ui_scale_changed is False

                idx_125 = dlg.combo_ui_scale.findData(1.25)
                assert idx_125 >= 0
                dlg.combo_ui_scale.setCurrentIndex(idx_125)
                dlg.save_settings()
                assert dlg.ui_scale_changed is True
                assert cm.ui_scale == 1.25
            finally:
                dlg.close()
                dlg.deleteLater()
                app.processEvents()

        cm_reloaded = ConfigManager(d)
        assert cm_reloaded.ui_scale == 1.25
    print("PASS - Test 2: CollapsibleLogDrawer & SettingsDialog UI scale selector")


def test_3_hosted_story_and_mainwindow_declutter(app):
    from models.config_manager import ConfigManager
    from views.hosted_mode_widget import HostedModeWidget
    from views.main_window import MainWindow
    from views.story_video_tab import StoryVideoTabWidget

    class _FakePS:
        def __init__(self):
            self.client_connected_signal = _Sig()
            self.client_disconnected_signal = _Sig()
            self.client_updated_signal = _Sig()
            self.alarm_detected_signal = _Sig()
            self.rpc_response_signal = _Sig()
            self.hosted_event_signal = _Sig()
            self.report_received_signal = _Sig()

        def is_running(self):
            return False

        def get_online_clients(self, platform=None):
            return []

        def start(self):
            return True

        def stop(self):
            pass

    class _Sig:
        def connect(self, _fn):
            pass

    class _FakeMW:
        def __init__(self, ws_dir: Path):
            self.workspace_dir = str(ws_dir)
            self.config_manager = ConfigManager(ws_dir)
            self.template_manager = None

        def get_all_workspaces(self):
            return []

        def update_plugin_status_ui(self):
            pass

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        srv = _FakePS()
        mw_fake = _FakeMW(ws)

        # Flow Hosted
        hosted = HostedModeWidget(srv, mw_fake)
        try:
            assert hosted.main_split.orientation() == Qt.Orientation.Horizontal
            assert hosted.log_drawer.is_expanded() is False
            assert hosted.settings_dialog is not None
            assert hosted.spin_group.parent() is not None
            hosted._log("一条托管测试日志")
            assert "一条托管测试日志" in hosted.log_drawer.lbl_latest.text()
            hosted.toggle_split_orientation()
            assert hosted.main_split.orientation() == Qt.Orientation.Vertical
            saved = json.loads((ws / "hosted_mode.json").read_text(encoding="utf-8"))
            assert saved["layout_orientation"] == "vertical"
        finally:
            hosted.close()
            hosted.deleteLater()
            app.processEvents()

        # Story Video Hosted
        story = StoryVideoTabWidget(srv, mw_fake.config_manager, mw_fake)
        try:
            assert story.rh_split.orientation() == Qt.Orientation.Horizontal
            assert story.rh_log_drawer.is_expanded() is False
            assert story.rh_gen_params_dialog is not None
            assert story.rh_hosted_settings_dialog is not None
            story._log_rh("一条 RunningHub 测试日志")
            assert "一条 RunningHub 测试日志" in story.rh_log_drawer.lbl_latest.text()
            story.toggle_rh_split_orientation()
            assert story.rh_split.orientation() == Qt.Orientation.Vertical
            assert mw_fake.config_manager.rh_hosted_orientation == "vertical"
        finally:
            story.cleanup()
            story.close()
            story.deleteLater()
            app.processEvents()

        # Full MainWindow 1K minimum sizing & toggles
        ws_mw = Path(tmp) / "mw_ws"
        ws_mw.mkdir(parents=True, exist_ok=True)
        (ws_mw / "proj_base").mkdir(parents=True, exist_ok=True)
        cm_mw = ConfigManager(ws_mw)
        cm_mw.base_path = str(ws_mw / "proj_base")
        cm_mw.project_workspaces = [{"id": "ws_1", "name": "项目管理", "base_path": cm_mw.base_path}]
        cm_mw.active_workspace_id = "ws_1"
        cm_mw.save()

        with patch.object(QMessageBox, "information"), patch.object(QMessageBox, "warning"):
            win = MainWindow(str(ws_mw))
            try:
                assert win.minimumWidth() <= 800
                assert win.minimumHeight() <= 540
                for idx in range(win.main_tab_widget.count()):
                    tab_w = win.main_tab_widget.widget(idx)
                    tab_title = win.main_tab_widget.tabText(idx)
                    t_min_w = tab_w.minimumSizeHint().width()
                    assert t_min_w <= 1100, f"Tab [{idx}] '{tab_title}' minimumSizeHint().width() too wide: {t_min_w}"
                min_w = win.minimumSizeHint().width()
                assert min_w <= 1100, f"MainWindow minimumSizeHint().width() too wide for 1K: {min_w}"

                for attr in (
                    "btn_import", "btn_template_config", "btn_rules_config",
                    "btn_batch_verify_all", "btn_batch_splice_all", "btn_top_quick_review",
                    "btn_batch_check_video", "btn_top_multi_select", "btn_top_table_import",
                    "btn_top_open_folder", "btn_check_update", "btn_theme_toggle",
                ):
                    assert hasattr(win, attr)
                assert callable(getattr(win, "restart_application", None))

                dw = win.active_workspace.detail_widget
                dw.toggle_raw_text_pane()
                assert dw.text_main_splitter.sizes()[0] > 0
                dw.toggle_raw_text_pane()
                assert dw.text_main_splitter.sizes()[0] == 0

                was_hidden = dw.property_scroll.isHidden()
                dw.toggle_property_panel()
                assert dw.property_scroll.isHidden() != was_hidden
            finally:
                win.close()
                win.deleteLater()
                app.processEvents()

    print("PASS - Test 3: Flow/RH Hosted popups + horizontal split + collapsed logs + MainWindow <=1100px fit")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_config_scale_and_main_reader()
    test_2_settings_dialog_and_log_drawer(app)
    test_3_hosted_story_and_mainwindow_declutter(app)
    print("\nALL UI REDESIGN & SCALING TESTS PASSED.")


if __name__ == "__main__":
    main()
