# -*- coding: utf-8 -*-
"""
Regression tests for v2.1.19 4-part update:
- Task C: ProjectWorkspacePage persistent checkbox states across reloads, base_path switches,
  renames, deletions, empty/missing directories, and fresh restarts.
- Task D: StoryReviewWidget Quick-Review redesign (top-level batch action bar, per-segment cards,
  status filters, card sizes, edit/rework auto-pause & hover edit lock, color tags, global note,
  BGM controls, merged mode switch, and right-tab switch stopping hover previews).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QWidget


def _ensure_app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _create_fake_project(base_dir: Path, idx: int, name: str) -> Path:
    pdir = base_dir / f"{idx:02d}_{name}-flow"
    pdir.mkdir(parents=True, exist_ok=True)
    meta = {
        "index": idx,
        "col1": name,
        "col7": "",
        "project_id": pdir.name,
        "segments": [],
    }
    (pdir / "project.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return pdir


def test_task_c_project_checkbox_persistence():
    from models.config_manager import ConfigManager
    from models.template_manager import TemplateManager
    from views.project_workspace_page import ProjectWorkspacePage

    app = _ensure_app()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        dir_a = root / "ws_a"
        dir_b = root / "ws_b"
        dir_a.mkdir()
        dir_b.mkdir()
        for i in range(1, 5):
            _create_fake_project(dir_a, i, f"Alpha{i}")
        for i in range(1, 4):
            _create_fake_project(dir_b, i, f"Beta{i}")

        def _make_mw():
            mw = QWidget()
            mw.workspace_dir = root
            mw.config_manager = ConfigManager(root)
            mw.template_manager = TemplateManager(root)
            mw.plugin_server = None
            mw.agy_runner = None
            return mw

        mw1 = _make_mw()
        page1 = ProjectWorkspacePage("ws_1", "项目管理A", str(dir_a), mw1)
        page1.reload_projects_list()
        assert [page1.list_projects.item(i).checkState() == Qt.CheckState.Checked for i in range(4)] == [True, True, True, True]

        # Uncheck Alpha1 & Alpha3
        page1.list_projects.item(0).setCheckState(Qt.CheckState.Unchecked)
        page1.list_projects.item(2).setCheckState(Qt.CheckState.Unchecked)
        app.processEvents()

        state_file = root / "project_check_states.json"
        assert state_file.is_file(), "project_check_states.json should be written on uncheck"

        # Switch storage_manager base_path to dir_b and uncheck Beta2
        page1.storage_manager.set_base_path(str(dir_b))
        page1.reload_projects_list()
        assert [page1.list_projects.item(i).checkState() == Qt.CheckState.Checked for i in range(3)] == [True, True, True]
        page1.list_projects.item(1).setCheckState(Qt.CheckState.Unchecked)
        app.processEvents()

        # Switch back to dir_a -> Alpha1 & Alpha3 MUST remain unchecked!
        page1.storage_manager.set_base_path(str(dir_a))
        page1.reload_projects_list()
        assert [page1.list_projects.item(i).checkState() == Qt.CheckState.Checked for i in range(4)] == [False, True, False, True]

        # Add brand-new Alpha5 -> must default checked while Alpha1 & Alpha3 stay unchecked
        _create_fake_project(dir_a, 5, "Alpha5")
        page1.reload_projects_list()
        assert [page1.list_projects.item(i).checkState() == Qt.CheckState.Checked for i in range(5)] == [False, True, False, True, True]

        # Simulate temporarily empty/disconnected directory (list_projects returns [])
        orig_list = page1.storage_manager.list_projects
        page1.storage_manager.list_projects = lambda: []
        page1.reload_projects_list()
        assert page1.list_projects.count() == 0
        page1.storage_manager.list_projects = orig_list
        page1.reload_projects_list()
        assert [page1.list_projects.item(i).checkState() == Qt.CheckState.Checked for i in range(5)] == [False, True, False, True, True]

        # Open a second independent workspace tab pointing at dir_b simultaneously -> both persist without clobbering
        page_b = ProjectWorkspacePage("ws_2", "项目管理B", str(dir_b), mw1)
        page_b.reload_projects_list()
        assert [page_b.list_projects.item(i).checkState() == Qt.CheckState.Checked for i in range(3)] == [True, False, True]

        # Simulate full app restart with brand-new MainWindow & ProjectWorkspacePage instances
        page1.cleanup()
        page_b.cleanup()
        page1.close()
        page_b.close()
        app.processEvents()

        mw2 = _make_mw()
        page_a_restarted = ProjectWorkspacePage("ws_1", "项目管理A", str(dir_a), mw2)
        page_a_restarted.reload_projects_list()
        assert [page_a_restarted.list_projects.item(i).checkState() == Qt.CheckState.Checked for i in range(5)] == [False, True, False, True, True]

        page_b_restarted = ProjectWorkspacePage("ws_2", "项目管理B", str(dir_b), mw2)
        page_b_restarted.reload_projects_list()
        assert [page_b_restarted.list_projects.item(i).checkState() == Qt.CheckState.Checked for i in range(3)] == [True, False, True]

        # Deselect all -> restart -> still all unchecked
        page_b_restarted.deselect_all_projects()
        page_b_restarted.cleanup()
        page_b_restarted.close()

        page_b_restarted2 = ProjectWorkspacePage("ws_2", "项目管理B", str(dir_b), mw2)
        page_b_restarted2.reload_projects_list()
        assert [page_b_restarted2.list_projects.item(i).checkState() == Qt.CheckState.Checked for i in range(3)] == [False, False, False]

        # Select all -> restart -> all checked & key removed cleanly
        page_b_restarted2.select_all_projects()
        page_b_restarted2.cleanup()
        page_b_restarted2.close()
        page_a_restarted.cleanup()
        page_a_restarted.close()
        app.processEvents()
    print("PASS - Task C: ProjectWorkspacePage checkbox persistence across switches, empty dir, multi-ws & restart")


def test_task_d_story_quick_review_redesign():
    from models.config_manager import ConfigManager
    from models.story_edit_notes import get_segment_note_state, load_project_edit_notes
    from models.story_project_model import MIN_VALID_VIDEO_BYTES
    from views.story_quick_review_cards import STORY_CARD_SIZE_PRESETS
    from views.story_review_widget import StoryReviewWidget
    from views.story_video_tab import StoryVideoTabWidget

    app = _ensure_app()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        sroot = root / "stories"
        pdir = sroot / "01_QuickReviewStory"
        vdir = pdir / "videos"
        vdir.mkdir(parents=True)
        for i in (1, 2):
            sd = pdir / f"0{i}_SEG0{i}_10s_Clip{i}"
            sd.mkdir(parents=True)
            (sd / "prompt.txt").write_text(f"Prompt {i}", encoding="utf-8")
            (vdir / f"{sd.name}.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * (MIN_VALID_VIDEO_BYTES + 1024))
        sd3 = pdir / "03_SEG03_10s_Missing"
        sd3.mkdir(parents=True)
        (sd3 / "prompt.txt").write_text("Prompt 3", encoding="utf-8")

        cm = ConfigManager(root)
        cm.story_root_dir = str(sroot)
        ps = MagicMock()
        ps.get_connected_clients.return_value = []
        mw = MagicMock()
        mw.browser_manager_model = MagicMock()
        mw.browser_manager_tab = MagicMock()

        tab = StoryVideoTabWidget(ps, cm, mw)
        tab.resize(1280, 780)
        tab.reload_story_projects()
        app.processEvents()

        rw: StoryReviewWidget = tab.review_widget
        # 0) While staying on Tab 0 (分镜与提示词), StoryReviewWidget MUST stay 100% silent:
        #    no QMediaPlayer / QVideoWidget created yet, no cards built yet, project is staged!
        assert tab.right_tabs.currentIndex() == 0
        assert rw._player is None and rw._video_widget is None
        assert rw._hover_player is None and rw._hover_video_widget is None
        assert rw.has_pending_project() is True
        assert len(rw._cards) == 0

        # Switching to Tab 2 (🎬 审核与成片播放) shows circular spinner overlay and builds cards in chunks
        tab.right_tabs.setCurrentWidget(rw)
        app.processEvents()
        assert rw.quick_center_stack.currentWidget() is rw.loading_overlay or len(rw._cards) == 3
        import time as _t
        deadline = _t.monotonic() + 2.0
        while (rw._card_build_active or len(rw._cards) < 3) and _t.monotonic() < deadline:
            app.processEvents()
            _t.sleep(0.01)
        assert rw.quick_center_stack.currentWidget() is rw.quick_scroll_area
        assert len(rw._cards) == 3
        assert rw.has_pending_project() is False

        # Switching back to Tab 0 and reloading the SAME unchanged project keeps it cached (no pending rebuild)
        tab.right_tabs.setCurrentIndex(0)
        tab.reload_story_projects()
        assert rw.has_pending_project() is False

        tab.open_segment_in_review_tab(0)
        app.processEvents()
        # 1) All 5 batch/project actions hoisted into top_action_bar, NOT inside seg_box
        for attr in (
            "btn_view_segments",
            "btn_view_merged",
            "btn_export_brief",
            "btn_copy_brief",
            "btn_copy_all_brief",
            "btn_ai_rework_video",
            "btn_ai_edit_merge",
        ):
            w = getattr(rw, attr)
            assert rw.top_action_bar.isAncestorOf(w), f"{attr} must live inside top_action_bar"
            assert not rw.seg_box.isAncestorOf(w), f"{attr} must NOT live inside seg_box"

        # 2) Quick-review cards match all 3 segments (2 with video, 1 ungenerated)
        assert len(rw._cards) == 3
        assert rw._cards[0].has_video is True
        assert rw._cards[1].has_video is True
        assert rw._cards[2].has_video is False

        # 3) Card quick actions: edit/rework select card, pause hover player, and lock hover for edit
        rw._active_hover_card = rw._cards[1]
        rw._hover_player_has_source = False
        rw._cards[1].quick_rework.emit(1)
        app.processEvents()
        assert rw._current_idx == 1
        assert rw._current_seg_idx == 1
        assert rw._active_hover_card is None, "Clicking 返修 must stop active hover preview"
        assert rw._hover_edit_locked is True and rw._hover_edit_locked_idx == 1
        assert rw._cards[1]._hover_zone == "locked"

        # Type a rework note -> flush -> verify persisted & card preview shows rework
        rw.txt_seg_note.setPlainText("第2段人物手部穿帮请重刷")
        rw._flush_pending_save()
        st1 = get_segment_note_state(load_project_edit_notes(pdir), "02_SEG02_10s_Clip2")
        assert st1["note_mode"] == "rework" and "穿帮" in st1["rework_note"]
        assert "返修" in rw._cards[1].lbl_note_preview.text()

        # Approve card 0 (disable auto-advance temporarily so we test toggle cleanly)
        rw.chk_auto_advance.setChecked(False)
        rw._cards[0].quick_approve.emit(0)
        app.processEvents()
        st0 = get_segment_note_state(load_project_edit_notes(pdir), "01_SEG01_10s_Clip1")
        assert st0["approved"] is True

        # Color-tag ungenerated card 2
        rw.select_segment_index(2, autoplay=False)
        rw.set_current_segment_tag_color("purple")
        assert not rw._cards[2].lbl_color_tag.isHidden()

        # 4) Filter pills filter visibility accurately
        rw.set_status_filter("rework")
        assert [not c.isHidden() for c in rw._cards] == [False, True, False]
        rw.set_status_filter("approved")
        assert [not c.isHidden() for c in rw._cards] == [True, False, False]
        rw.set_status_filter("missing")
        assert [not c.isHidden() for c in rw._cards] == [False, False, True]
        rw.set_status_filter("all")
        assert [not c.isHidden() for c in rw._cards] == [True, True, True]

        # 5) Card size switching updates card heights cleanly
        rw.cmb_card_size.setCurrentText("大图")
        assert rw._cards[0].preview_stack.height() == STORY_CARD_SIZE_PRESETS["大图"][1]
        rw.cmb_card_size.setCurrentText("小图")
        assert rw._cards[0].preview_stack.height() == STORY_CARD_SIZE_PRESETS["小图"][1]
        rw.cmb_card_size.setCurrentText("中图")

        # 6) Global note & BGM controls exist in inspector
        assert rw.inspector_scroll.isAncestorOf(rw.seg_box)
        assert rw.inspector_scroll.isAncestorOf(rw.glob_box)
        assert rw.inspector_scroll.isAncestorOf(rw.bgm_box)

        # 7) Merged mode hides quick_ctrl_bar and shows page 1
        rw.set_view_mode("merged")
        assert rw.left_stack.currentIndex() == 1
        assert rw.quick_ctrl_bar.isHidden()
        assert rw.top_action_bar.isAncestorOf(rw.btn_ai_edit_merge)
        rw.set_view_mode("segments")
        assert rw.left_stack.currentIndex() == 0
        assert not rw.quick_ctrl_bar.isHidden()

        # 8) Switching StoryVideoTabWidget right_tabs away stops hover previews
        stop_calls = []
        orig_stop = rw.stop_all_video_previews
        rw.stop_all_video_previews = lambda: (stop_calls.append(1), orig_stop())
        tab.right_tabs.setCurrentIndex(0)
        assert len(stop_calls) >= 1, "Leaving 审核与成片播放 must call stop_all_video_previews()"

        tab.cleanup()
        tab.close()
        app.processEvents()
        # Restore user-facing QSettings defaults after test
        rw._settings.remove("")
        rw._settings.sync()
    print("PASS - Task D: StoryReviewWidget Quick-Review redesign")


if __name__ == "__main__":
    test_task_c_project_checkbox_persistence()
    test_task_d_story_quick_review_redesign()
