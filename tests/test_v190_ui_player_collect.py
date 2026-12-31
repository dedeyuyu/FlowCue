"""
FlowCue v1.9.0 Automated Tests:
1. Date-based finished video collection (move without copy, preserve project folder + 已完成_已归集移走.txt marker,
   re-scan status, Story & GPT list badges, filters, re-collect collision suffix `_2.mp4`).
2. In-app finished merged video playback in StoryReviewWidget (segments <-> merged view switch,
   playback resolution for both active merged/*.mp4 and moved collected_dest_path).
3. Global UI reorganization:
   - All 8 daily tabs preserved separately (项目管理, 批量生成, 浏览器管理, 全局托管, 故事视频, GPT 生图, 快速审核, 批量Reels)
   - Contextual workspace_action_bar visible ONLY on 项目管理 tab
   - Global AI queue bar (Row 2) always visible & reflects live queue updates
   - UnifiedSettingsDialog 5-tab load & save roundtrip (paths including story_export_root_dir, AI, GPT, Story, Appearance)
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from unittest.mock import patch
from PyQt6.QtWidgets import QApplication, QMessageBox

app = QApplication.instance() or QApplication(sys.argv)


def _make_story_project(root: Path, name: str, *, with_merged: bool = True, merged_filename: str | None = None) -> Path:
    pdir = root / name
    seg1 = pdir / "01_第一段"
    seg1.mkdir(parents=True, exist_ok=True)
    (seg1 / "01_第一段_15s.txt").write_text("测试分镜提示词 @image1", encoding="utf-8")
    (pdir / "videos").mkdir(parents=True, exist_ok=True)
    (pdir / "videos" / "01_第一段_15s.mp4").write_bytes(b"FAKE_SEG_MP4_DATA_1234567890" * 2048)
    if with_merged:
        mdir = pdir / "merged"
        mdir.mkdir(parents=True, exist_ok=True)
        fname = merged_filename or f"{name}_AI精剪成片.mp4"
        (mdir / fname).write_bytes(b"FAKE_MERGED_VIDEO_PAYLOAD_ABCDEFGH" * 4096)
    return pdir


def test_1_date_collection_and_badges():
    from models.config_manager import ConfigManager
    from models.story_project_model import (
        MERGED_COLLECTED_MARKER_NAME,
        collect_story_merged_videos_by_date,
        find_latest_merged_video,
        read_merged_collected_marker,
        scan_story_project,
    )
    from models.gpt_image_model import match_gpt_project_to_story
    from views.story_video_tab import StoryVideoTabWidget
    from views.gpt_image_tab import GptImageTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws = tmp_path / "ws"
        ws.mkdir()
        story_root = tmp_path / "stories"
        story_root.mkdir()
        gpt_root = tmp_path / "gpt_projects"
        gpt_root.mkdir()
        export_root = tmp_path / "upload_pool"

        p1 = _make_story_project(story_root, "T000101-依依ES-暖心故事-2026-12-07", with_merged=True)
        p2 = _make_story_project(story_root, "T000102-依依ES-反转故事-2026-12-07", with_merged=True)
        p3 = _make_story_project(story_root, "T000103-依依ES-未合成故事-2026-12-07", with_merged=False)

        # Create matching GPT project folders for badge sync check
        (gpt_root / p1.name / "绿幕图片").mkdir(parents=True, exist_ok=True)
        (gpt_root / p1.name / "故事关键帧").mkdir(parents=True, exist_ok=True)

        cm = ConfigManager(ws)
        cm.story_root_dir = str(story_root)
        cm.story_export_root_dir = str(export_root)
        cm.gpt_projects_root_dir = str(gpt_root)
        cm.save()

        # Verify ConfigManager persistence of story_export_root_dir
        cm2 = ConfigManager(ws)
        assert cm2.story_export_root_dir == str(export_root), f"export root not persisted: {cm2.story_export_root_dir}"

        # Test direct model collection on explicit date
        projs = [scan_story_project(p1), scan_story_project(p2), scan_story_project(p3)]
        assert projs[0]["merged_video_path"] and not projs[0]["merged_collected"]
        assert projs[0]["has_completed_merged"] is True
        assert projs[2]["has_completed_merged"] is False

        res = collect_story_merged_videos_by_date(projs, str(export_root), date_str="2026-12-07")
        assert len(res["moved"]) == 2, f"Expected 2 moved, got {res}"
        assert len(res["no_video"]) == 1
        assert len(res["errors"]) == 0

        date_dir = export_root / "2026-12-07"
        assert date_dir.is_dir()
        dest1 = date_dir / f"{p1.name}.mp4"
        dest2 = date_dir / f"{p2.name}.mp4"
        assert dest1.is_file() and dest2.is_file()

        # Zero double copy: source merged/*.mp4 must be removed, project dir + marker preserved
        assert p1.is_dir() and (p1 / "videos" / "01_第一段_15s.mp4").is_file()
        assert list((p1 / "merged").glob("*.mp4")) == [], "Source mp4 should have been moved, not copied!"
        marker1 = p1 / "merged" / MERGED_COLLECTED_MARKER_NAME
        assert marker1.is_file(), "Marker txt must be created in merged/"
        m_info = read_merged_collected_marker(p1)
        assert m_info["collected"] is True
        assert m_info["date"] == "2026-12-07"
        assert Path(m_info["dest_path"]).resolve() == dest1.resolve()

        # Re-scan reflects collected completed state
        s1 = scan_story_project(p1)
        assert s1["merged_video_path"] == ""
        assert s1["merged_collected"] is True
        assert s1["has_completed_merged"] is True
        assert s1["merged_collected_info"]["date"] == "2026-12-07"

        # GPT story match propagates merged_collected
        m_gpt = match_gpt_project_to_story(p1.name, [s1])
        assert m_gpt is not None and m_gpt["in_story"] is True
        assert m_gpt["merged_collected"] is True
        assert m_gpt["merged_collected_date"] == "2026-12-07"
        assert m_gpt["completed"] is True

        # Re-collecting skips already-collected cleanly
        res_again = collect_story_merged_videos_by_date([s1], str(export_root), date_str="2026-12-07")
        assert len(res_again["moved"]) == 0
        assert len(res_again["already_collected"]) == 1

        # Re-editing produces a fresh mp4 in merged/ -> overrides marker & collects with unique _2.mp4 suffix
        (p1 / "merged" / f"{p1.name}_v2.mp4").write_bytes(b"FRESH_V2_MERGED_VIDEO_DATA" * 4096)
        s1_v2 = scan_story_project(p1)
        assert s1_v2["merged_video_path"].endswith("_v2.mp4")
        assert s1_v2["merged_collected"] is False
        res_v2 = collect_story_merged_videos_by_date([s1_v2], str(export_root), date_str="2026-12-07")
        assert len(res_v2["moved"]) == 1
        assert (date_dir / f"{p1.name}_2.mp4").is_file(), "Second collect should preserve first via _2.mp4 suffix"
        assert dest1.is_file(), "Original dest1 must not be overwritten"

        # UI check: StoryVideoTabWidget badges, filters & GPT list badge
        story_tab = StoryVideoTabWidget(None, cm)
        story_tab.reload_story_projects()
        texts = [story_tab.list_projects.item(i).text() for i in range(story_tab.list_projects.count())]
        p1_txt = next(t for t in texts if p1.name in t)
        assert "📦已归位(12-07)" in p1_txt, f"Expected collected badge in Story list: {p1_txt}"

        # Filter: collected shows p1 & p2, hides p3
        idx_col = story_tab.combo_story_filter.findData("collected")
        assert idx_col >= 0
        story_tab.combo_story_filter.setCurrentIndex(idx_col)
        vis_names = [
            story_tab.list_projects.item(i).text()
            for i in range(story_tab.list_projects.count())
            if not story_tab.list_projects.item(i).isHidden()
        ]
        assert len(vis_names) == 2 and all(p3.name not in t for t in vis_names)

        # GPT tab reflects collected badge
        gpt_tab = GptImageTabWidget(None, cm)
        gpt_tab.model.set_projects_root_dir(str(gpt_root))
        gpt_tab.on_story_projects_updated(story_tab.projects)
        gpt_texts = [gpt_tab.list_projects.item(i).text() for i in range(gpt_tab.list_projects.count())]
        g1_txt = next(t for t in gpt_texts if p1.name in t)
        assert "📦已归位(12-07)" in g1_txt, f"Expected collected badge in GPT list: {g1_txt}"

        story_tab.cleanup()
        story_tab.close()
        gpt_tab.close()
        app.processEvents()
    print("PASS - Test 1: Date-folder collection (move, marker txt, collision _2.mp4, Story & GPT badges & filters)")


def test_2_in_app_merged_video_player():
    from models.config_manager import ConfigManager
    from models.story_project_model import collect_story_merged_videos_by_date, scan_story_project
    from views.story_video_tab import StoryVideoTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws = tmp_path / "ws"
        ws.mkdir()
        story_root = tmp_path / "stories"
        story_root.mkdir()
        export_root = tmp_path / "upload_pool"

        p1 = _make_story_project(story_root, "T000201-成品内播测试", with_merged=True)
        cm = ConfigManager(ws)
        cm.story_root_dir = str(story_root)
        cm.story_export_root_dir = str(export_root)
        cm.save()

        tab = StoryVideoTabWidget(None, cm)
        tab.reload_story_projects()
        assert tab.current_project is not None
        assert tab.btn_open_merged.isVisible() or not tab.btn_open_merged.isHidden()

        # Trigger in-app merged playback via Tab 1 shortcut
        tab.on_open_merged_video()
        rw = tab.review_widget
        assert tab.right_tabs.currentWidget() is rw, "Should switch to Tab 3 (🎬 审核与成片播放)"
        assert rw._view_mode == "merged", f"Expected merged view mode, got {rw._view_mode}"
        assert rw.left_stack.currentIndex() == 1, "Left stack should show Final Merged panel (page 1)"
        assert rw.btn_prev.isHidden() and rw.btn_next.isHidden() and rw.chk_auto_next.isHidden()
        resolved, from_col = rw._resolve_merged_playable_path()
        assert resolved and Path(resolved).is_file() and from_col is False
        assert "最终成片" in rw.lbl_player_title.text()

        # Switch back to segments mode
        rw.set_view_mode("segments")
        assert rw._view_mode == "segments"
        assert rw.left_stack.currentIndex() == 0
        assert not rw.btn_prev.isHidden() and not rw.chk_auto_next.isHidden()

        # Move finished video into date folder, reload, and verify in-app player still resolves collected_dest_path!
        rw.release_media()
        collect_story_merged_videos_by_date([scan_story_project(p1)], str(export_root), date_str="2026-12-07")
        tab.reload_story_projects()
        tab.on_play_final_merged_video()
        resolved_moved, from_col2 = rw._resolve_merged_playable_path()
        assert resolved_moved and Path(resolved_moved).is_file() and from_col2 is True
        assert "2026-12-07" in resolved_moved
        assert "已归位成片" in rw.lbl_player_title.text()

        rw.release_media()
        tab.cleanup()
        tab.close()
        app.processEvents()
    print("PASS - Test 2: In-app finished merged video playback (active merged/ & collected_dest_path)")


def test_3_global_ui_chrome_8_tabs_and_unified_settings():
    from models.config_manager import ConfigManager
    from views.main_window import MainWindow
    from views.unified_settings_dialog import UnifiedSettingsDialog

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        proj_base = Path(tmp) / "proj_base"
        proj_base.mkdir()
        export_dir = Path(tmp) / "daily_uploads"
        export_dir.mkdir()

        cm = ConfigManager(ws)
        cm.base_path = str(proj_base)
        cm.project_workspaces = [{"id": "ws_1", "name": "项目管理", "base_path": cm.base_path}]
        cm.active_workspace_id = "ws_1"
        cm.save()

        with patch.object(QMessageBox, "information"), patch.object(QMessageBox, "warning"):
            win = MainWindow(str(ws))
            try:
                # 1. All 8 main tabs preserved separately!
                tab_titles = [win.main_tab_widget.tabText(i) for i in range(win.main_tab_widget.count())]
                for required in ("项目管理", "批量生成", "浏览器管理", "全局托管", "故事视频", "GPT 生图", "快速审核", "批量Reels"):
                    assert any(required in t for t in tab_titles), f"Missing daily tab '{required}' in {tab_titles}"
                assert len(tab_titles) >= 8

                # 2. Contextual workspace_action_bar: visible ONLY on 项目管理, hidden on Story / GPT / Hosted
                assert not win.workspace_action_bar.isHidden(), "workspace_action_bar should be visible on 项目管理"
                assert not win.global_ai_queue_bar.isHidden(), "global_ai_queue_bar must be visible globally"

                idx_story = win.main_tab_widget.indexOf(win.story_video_tab)
                idx_gpt = win.main_tab_widget.indexOf(win.gpt_image_tab)
                idx_hosted = win.main_tab_widget.indexOf(win.hosted_mode)
                idx_ws = win.main_tab_widget.indexOf(win.workspace_pages[0])

                win.main_tab_widget.setCurrentIndex(idx_story)
                assert win.workspace_action_bar.isHidden(), "workspace_action_bar must hide on 故事视频"
                assert not win.global_ai_queue_bar.isHidden(), "global_ai_queue_bar must stay visible on 故事视频"

                win.main_tab_widget.setCurrentIndex(idx_gpt)
                assert win.workspace_action_bar.isHidden(), "workspace_action_bar must hide on GPT 生图"
                assert not win.global_ai_queue_bar.isHidden(), "global_ai_queue_bar must stay visible on GPT 生图"

                win.main_tab_widget.setCurrentIndex(idx_hosted)
                assert win.workspace_action_bar.isHidden(), "workspace_action_bar must hide on 全局托管"

                win.main_tab_widget.setCurrentIndex(idx_ws)
                assert not win.workspace_action_bar.isHidden(), "workspace_action_bar must reappear on 项目管理"

                # 3. Width guard still <= 1100px
                assert win.minimumSizeHint().width() <= 1100, f"MainWindow minWidth too wide: {win.minimumSizeHint().width()}"

                # 4. UnifiedSettingsDialog 5-tab load & save roundtrip
                dlg = UnifiedSettingsDialog(win, initial_tab=UnifiedSettingsDialog.TAB_PATHS)
                try:
                    assert dlg.tabs.count() == 5
                    dlg.edt_story_export_dir.setText(str(export_dir))
                    dlg.spn_concurrency.setValue(3)
                    dlg.spn_timeout.setValue(0)
                    dlg.spn_gpt_max_per_acc.setValue(4)
                    assert dlg.spn_gpt_upload_timeout.value() == 180
                    dlg.spn_gpt_upload_timeout.setValue(300)
                    assert dlg.spn_gpt_image_load_grace.value() == 45
                    dlg.spn_gpt_image_load_grace.setValue(90)
                    dlg.save_all_settings()

                    assert win.config_manager.story_export_root_dir == str(export_dir)
                    assert win.story_video_tab.get_story_export_root_dir() == str(export_dir)
                    assert win.agy_runner.get_config().get("max_concurrency") == 3
                    assert win.agy_runner.get_config().get("stage_timeout_sec") == 0
                    assert win.gpt_image_tab.model.settings.get("max_tasks_per_account") == 4
                    assert win.gpt_image_tab.model.settings.get("upload_timeout_sec") == 300
                    assert win.gpt_image_tab.model.settings.get("image_load_grace_sec") == 90
                    assert "最大并发 3 路" in win.lbl_global_ai_queue.text()
                finally:
                    dlg.close()
                    dlg.deleteLater()
            finally:
                win.close()
                win.deleteLater()
                app.processEvents()
    print("PASS - Test 3: 8 separate daily tabs, contextual workspace bar, global AI queue bar & UnifiedSettingsDialog")


if __name__ == "__main__":
    test_1_date_collection_and_badges()
    test_2_in_app_merged_video_player()
    test_3_global_ui_chrome_8_tabs_and_unified_settings()
    print("\nALL FLOWCUE v1.9.0 UI, PLAYER & COLLECTION TESTS PASSED.")
