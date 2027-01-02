# -*- coding: utf-8 -*-
"""Regression & performance tests for FlowCue v1.3.25 lag-elimination optimizations."""

import base64
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication


def _write_png(path: Path, color=(0, 128, 255, 255), size=(16, 16)):
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", size, color).save(path, format="PNG")


def test_1_browser_manager_delegate_and_300_profile_speed(app):
    from models.browser_manager_model import BrowserManagerModel
    from views.browser_manager_tab import BrowserManagerTabWidget
    from views.table_delegates import MemoryDotsDelegate, TableButtonDelegate, TagPillsDelegate

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir(parents=True)
        model = BrowserManagerModel(ws)
        model.profiles = [
            model._normalize_profile({
                "id": f"prof_{i}",
                "browser_kind": "brave",
                "profile_dir": f"Profile {i + 1}",
                "display_name": f"分身{i + 1}",
                "remark": f"号_{i + 1}",
                "email": f"user{i}@example.com",
                "instance_id": f"INST_{i}",
            })
            for i in range(300)
        ]
        model.save()

        tab = BrowserManagerTabWidget(model, plugin_server=None, main_window=None)
        try:
            assert isinstance(tab.tbl_profiles.itemDelegateForColumn(tab.COL_TAGS), TagPillsDelegate)
            assert isinstance(tab.tbl_profiles.itemDelegateForColumn(tab.COL_MEM_DOTS), MemoryDotsDelegate)
            assert isinstance(tab.tbl_profiles.itemDelegateForColumn(tab.COL_ACTIONS), TableButtonDelegate)
            assert tab.tbl_profiles.rowCount() == 300
            # Zero per-row QWidget cells created across delegate columns
            assert tab.tbl_profiles.cellWidget(0, tab.COL_TAGS) is None
            assert tab.tbl_profiles.cellWidget(0, tab.COL_MEM_DOTS) is None
            assert tab.tbl_profiles.cellWidget(0, tab.COL_ACTIONS) is None
            assert tab.tbl_profiles.cellWidget(299, tab.COL_ACTIONS) is None

            t0 = time.perf_counter()
            tab.refresh_table()
            elapsed = time.perf_counter() - t0
            assert elapsed < 1.0, f"300-row refresh_table took too long: {elapsed:.3f}s"

            # Hidden update sets _refresh_dirty instead of spinning QTimer rebuild
            assert tab.isVisible() is False
            tab.on_client_online_or_updated({"instance_id": "INST_5", "url": "https://flow.google.com/project/abc"})
            assert tab._refresh_dirty is True

            # Delegate click routes to _launch_single / _close_single
            calls = []
            tab._launch_single = lambda pid, plat: calls.append(("launch", pid, plat))
            tab._close_single = lambda pid: calls.append(("close", pid))
            pid0 = tab._visible_profile_ids[0]
            tab._on_action_btn_clicked(0, 0)
            tab._on_action_btn_clicked(0, 1)
            tab._on_action_btn_clicked(0, 2)
            tab._on_action_btn_clicked(0, 3)
            tab._on_action_btn_clicked(0, 4)
            tab._on_action_btn_clicked(0, 5)
            tab._on_action_btn_clicked(0, 6)
            tab._on_action_btn_clicked(0, 7)
            assert calls == [
                ("launch", pid0, "flow"),
                ("launch", pid0, "vids"),
                ("launch", pid0, "dola"),
                ("launch", pid0, "pixverse"),
                ("launch", pid0, "muse"),
                ("launch", pid0, "gemini"),
                ("launch", pid0, "chatgpt"),
                ("close", pid0),
            ]
        finally:
            tab.cleanup()
            tab.close()

    print("PASS - Test 1: BrowserManager 300-profile TableButtonDelegate (<1s), O(1) index & hidden gating")


def test_2_thumb_lru_cache_hit_and_invalidation(app):
    from services.thumb_cache import clear_thumb_cache, get_thumb_cache_stats, load_scaled_pixmap_cached

    clear_thumb_cache()
    with tempfile.TemporaryDirectory() as tmp:
        img_p = Path(tmp) / "sample.png"
        _write_png(img_p, color=(10, 20, 30, 255), size=(32, 32))

        pix1 = load_scaled_pixmap_cached(img_p, 114, 92)
        assert not pix1.isNull()
        st1 = get_thumb_cache_stats()
        assert st1["misses"] == 1 and st1["hits"] == 0

        pix2 = load_scaled_pixmap_cached(img_p, 114, 92)
        assert not pix2.isNull()
        st2 = get_thumb_cache_stats()
        assert st2["hits"] == 1

        # Modify file bytes/size -> mtime/size changes -> must invalidate & re-read
        time.sleep(0.02)
        _write_png(img_p, color=(200, 50, 10, 255), size=(48, 48))
        pix3 = load_scaled_pixmap_cached(img_p, 114, 92)
        assert not pix3.isNull()
        st3 = get_thumb_cache_stats()
        assert st3["misses"] == 2

    print("PASS - Test 2: Shared LRU QPixmap cache hits cleanly & invalidates on file change")


def test_3_story_watcher_ignores_notes_and_defers_hidden_refresh(app):
    from models.config_manager import ConfigManager
    from models.story_edit_notes import load_project_edit_notes
    from views.story_video_tab import StoryVideoTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        story_root = tmp_path / "story_root"
        p1 = story_root / "01_测试故事"
        s1 = p1 / "01_SEG01_10s_开场"
        _write_png(s1 / "@image1_bg.png")
        (s1 / "prompt.txt").write_text("参考 @image1。", encoding="utf-8")

        cfg_dir = tmp_path / "cfg"
        cfg_dir.mkdir(parents=True)
        cm = ConfigManager(cfg_dir)
        cm.story_root_dir = str(story_root)
        cm.save()

        tab = StoryVideoTabWidget(plugin_server=None, config_manager=cm, main_window=None)
        try:
            tab.reload_story_projects()
            sig_before = tab._compute_story_fs_signature(story_root)

            # Writing review remark updates Tab 1 in-place without changing structural FS signature
            tab.open_segment_in_review_tab(0)
            tab.review_widget.set_current_segment_remark("rework", "需要重新生图")
            app.processEvents()

            assert "🔁 返修" in tab.tbl_segments.item(0, 5).text()
            sig_after = tab._compute_story_fs_signature(story_root)
            assert sig_after == sig_before, "edit_notes.json write must NOT alter structural FS signature"
            assert load_project_edit_notes(p1)["segments"][s1.name]["note_mode"] == "rework"

            # Hidden RH refresh defers cleanly via _rh_refresh_dirty
            assert tab.isVisible() is False
            tab._rh_refresh_dirty = False
            tab._schedule_rh_refresh()
            assert tab._rh_refresh_dirty is True
        finally:
            tab.cleanup()
            tab.close()

    print("PASS - Test 3: Story FS signature ignores edit_notes.json, in-place badge update & hidden RH defer")


def test_4_mainwindow_no_blind_electron_prewarm(app):
    from models.config_manager import ConfigManager
    from views.main_window import MainWindow

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        data_ws = Path(tmp) / "data_ws"
        ws.mkdir(parents=True)
        data_ws.mkdir(parents=True)
        cm = ConfigManager(ws)
        cm.base_path = str(data_ws)
        cm.project_workspaces = [{"id": "ws_1", "name": "项目管理", "base_path": str(data_ws)}]
        cm.save()
        os.environ["FLOWCUE_DISABLE_MCP_BRIDGE"] = "1"
        win = MainWindow(ws)
        try:
            # Verify blind prewarm does NOT auto-spawn heavy Electron processes on startup
            assert win.visual_review_tab.electron_proc is None
            assert win.batch_reels_tab.electron_proc is None
            assert hasattr(win, "_plugin_status_timer")
            win._schedule_plugin_status_ui()
            assert win._plugin_status_timer.isActive() is True
        finally:
            try:
                if hasattr(win, "story_video_tab") and win.story_video_tab:
                    win.story_video_tab.cleanup()
                if hasattr(win, "browser_manager_tab") and win.browser_manager_tab:
                    win.browser_manager_tab.cleanup()
            finally:
                win.close()

    print("PASS - Test 4: MainWindow skips blind startup Electron prewarm & throttles plugin status UI")


def test_5_v168_rework_zero_rebuild_and_typing_smoothness(app):
    """v1.6.8 regression: zero gallery rebuilds on image/asset rework, zero keystroke save/repolish storms, and cached NTFS scans."""
    from models.browser_manager_model import BrowserManagerModel
    from models.config_manager import ConfigManager
    from models.gpt_image_model import GPT_STAGE_ASSETS, GptImageModel
    from services.thumb_cache import get_image_dims_cached
    from views.gpt_image_review_dialog import GptImageReviewDialog
    from views.story_asset_review_dialog import StoryAssetReviewDialog
    from views.story_video_tab import StoryVideoTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)

        # 1) GptImageModel directory cache + external file auto-invalidation + persist=False
        ws_gpt = tmp_path / "gpt_ws"
        root_gpt = tmp_path / "gpt_root"
        ws_gpt.mkdir(parents=True)
        root_gpt.mkdir(parents=True)
        gm = GptImageModel(ws_gpt)
        gm.set_projects_root_dir(str(root_gpt))
        gm.create_project("P01_Perf")
        stage_dir = gm.get_stage_dir("P01_Perf", GPT_STAGE_ASSETS)
        img_a = stage_dir / "hero_01.png"
        img_b = stage_dir / "hero_02.png"
        _write_png(img_a, color=(30, 120, 220, 255), size=(64, 48))
        _write_png(img_b, color=(220, 90, 40, 255), size=(64, 48))
        assert get_image_dims_cached(str(img_a)) == "64×48"

        added = gm.add_tasks([
            {"project_name": "P01_Perf", "stage": GPT_STAGE_ASSETS, "name": "hero_01", "prompt": "p1"},
            {"project_name": "P01_Perf", "stage": GPT_STAGE_ASSETS, "name": "hero_02", "prompt": "p2"},
        ])
        gm.sync_disk_slots()
        files1 = gm.scan_stage_disk_images("P01_Perf", GPT_STAGE_ASSETS)
        assert len(files1) == 2

        # External file drop must auto-invalidate dir cache via mtime_ns
        time.sleep(0.02)
        img_c = stage_dir / "hero_03.png"
        _write_png(img_c, color=(10, 200, 100, 255), size=(64, 48))
        files2 = gm.scan_stage_disk_images("P01_Perf", GPT_STAGE_ASSETS)
        assert len(files2) == 3

        # persist=False on running heartbeat must NOT rewrite gpt_image_tasks.json
        json_path = ws_gpt / gm.FILE_NAME
        mt_before = json_path.stat().st_mtime_ns
        time.sleep(0.02)
        gm.update_task(added[0]["id"], status="running", message="正在生成 50%", persist=False)
        assert json_path.stat().st_mtime_ns == mt_before
        assert gm.get_task(added[0]["id"])["message"] == "正在生成 50%"

        # 2) GptImageReviewDialog: clicking cards & saving notes MUST reuse _GptReviewCard instances (0 gallery rebuilds!)
        rev = GptImageReviewDialog(gm, initial_project="P01_Perf", initial_stage=GPT_STAGE_ASSETS)
        try:
            sync_calls = []
            orig_sync = gm.sync_disk_slots
            gm.sync_disk_slots = lambda *a, **kw: (sync_calls.append(1), orig_sync(*a, **kw))[1]

            assert len(rev._cards_by_key) == 3
            initial_card_ids = {k: id(w) for k, w in rev._cards_by_key.items()}
            keys = list(initial_card_ids.keys())

            # Click card 2, type note, save note, apply status -> zero widget destruction & zero sync_disk_slots!
            rev._on_card_clicked(keys[1])
            rev.txt_note.setPlainText("脸部光线改亮一点")
            rev.save_current_note()
            rev._apply_status("approved")
            rev._on_card_clicked(keys[2])
            app.processEvents()

            after_card_ids = {k: id(w) for k, w in rev._cards_by_key.items()}
            assert after_card_ids == initial_card_ids, "Card widgets were destroyed/recreated during review!"
            assert len(sync_calls) == 0, f"sync_disk_slots should NOT run on card click/save (got {len(sync_calls)})"
        finally:
            rev.close()

        # 3) StoryReviewWidget + StoryVideoTabWidget: typing does NOT storm disk saves or repolish other tiles
        story_root = tmp_path / "story_root"
        p1 = story_root / "01_SmoothStory"
        for idx in range(1, 7):
            sd = p1 / f"{idx:02d}_SEG{idx:02d}_10s_Scene{idx}"
            _write_png(sd / f"@image1_s{idx}.png", size=(32, 32))
            (sd / "prompt.txt").write_text(f"Prompt {idx} @image1", encoding="utf-8")

        cfg_dir = tmp_path / "cfg_story"
        cfg_dir.mkdir(parents=True)
        cm = ConfigManager(cfg_dir)
        cm.story_root_dir = str(story_root)
        cm.save()

        tab = StoryVideoTabWidget(plugin_server=None, config_manager=cm, main_window=None)
        try:
            tab.reload_story_projects()
            tab.open_segment_in_review_tab(0)
            rw = tab.review_widget
            rw._on_mode_button_clicked("rework")
            app.processEvents()

            # Spy on tile 2..5 setStyleSheet during typing in segment 0
            other_repolish = []
            for idx in range(1, len(rw._seg_tile_buttons)):
                btn = rw._seg_tile_buttons[idx]
                orig_ss = btn.setStyleSheet
                btn.setStyleSheet = lambda s, _o=orig_ss, _i=idx: (other_repolish.append(_i), _o(s))

            notes_file = p1 / "edit_notes.json"
            mt_notes_before = notes_file.stat().st_mtime_ns
            time.sleep(0.02)

            # Simulate typing 15 incremental edits in rework textbox
            for ch in "人物衣服颜色和前面不一致需要返修":
                rw.txt_seg_note.insertPlainText(ch)
            app.processEvents()

            assert len(other_repolish) == 0, f"Typing repolished unrelated segment tiles: {other_repolish}"
            assert rw._save_timer.isActive() and rw._save_timer.interval() >= 2000
            assert notes_file.stat().st_mtime_ns == mt_notes_before, "Typing must NOT write disk immediately!"

            # Switching segment flushes cleanly & suppresses FS watcher BEFORE write
            events_order = []
            rw.aboutToSaveNotes.connect(lambda: events_order.append(("about_to_save", tab._ignore_fs_until > time.monotonic())))
            rw.select_segment_index(1, autoplay=False)
            app.processEvents()
            assert any(ev[0] == "about_to_save" for ev in events_order)
            assert tab._ignore_fs_until > time.monotonic()

            # 4) StoryAssetReviewDialog: clicking & saving reuses _AssetCard widgets in-place
            adlg = StoryAssetReviewDialog(story_root, current_project_dir=str(p1))
            try:
                assert len(adlg._cards_by_key) >= 2
                asset_card_ids = {k: id(w) for k, w in adlg._cards_by_key.items()}
                akeys = list(asset_card_ids.keys())
                adlg.select_asset_by_key(akeys[1])
                adlg.save_current_asset_note(note_override="调暗背景阴影")
                adlg.select_asset_by_key(akeys[0])
                assert {k: id(w) for k, w in adlg._cards_by_key.items()} == asset_card_ids
            finally:
                adlg.close()
        finally:
            tab.cleanup()
            tab.close()

        # 5) BrowserManagerModel.record_rh_used_today skips redundant save() when already recorded
        bm_ws = tmp_path / "bm_ws"
        bm_ws.mkdir(parents=True)
        bm = BrowserManagerModel(bm_ws)
        bm.profiles = [
            bm._normalize_profile({
                "id": "p_rh",
                "browser_kind": "brave",
                "profile_dir": "Profile 1",
                "display_name": "分身1",
                "instance_id": "INST_RH_1",
            })
        ]
        bm.save()
        save_calls = []
        orig_bm_save = bm.save
        bm.save = lambda: (save_calls.append(1), orig_bm_save())[1]
        assert bm.record_rh_used_today("p_rh") is True
        assert len(save_calls) == 1
        assert bm.record_rh_used_today("p_rh") is True
        assert len(save_calls) == 1, "Second record_rh_used_today on same day must NOT rewrite disk!"

    print("PASS - Test 5: v1.6.8 rework zero-rebuild cards, smooth typing debounce, cached NTFS & idempotent RH save")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_browser_manager_delegate_and_300_profile_speed(app)
    test_2_thumb_lru_cache_hit_and_invalidation(app)
    test_3_story_watcher_ignores_notes_and_defers_hidden_refresh(app)
    test_4_mainwindow_no_blind_electron_prewarm(app)
    test_5_v168_rework_zero_rebuild_and_typing_smoothness(app)
    print("\nALL PERFORMANCE OPTIMIZATION TESTS PASSED.")


if __name__ == "__main__":
    main()
