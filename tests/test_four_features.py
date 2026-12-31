# -*- coding: utf-8 -*-
"""
Headless PyQt6 verification suite for the 4 FlowCue upgrades:
1. ProjectDetailWidget bottom button layout cleanup.
2. PresetGroupAndColorDialog 3-pane folder ("夹子") selection & drag reordering.
3. Multi-workspace ProjectWorkspacePage isolation (paths, numbering, image naming, VideoChecker, Hosted/Review, WS report isolation).
4. Copy all projects' tasks JSON in the active workspace (chronological order, completed skip, checkbox filter, BatchExportDialog button).
"""

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QApplication, QInputDialog, QMessageBox, QPushButton

from models.project_model import ProjectModel
from models.template_manager import TemplateManager
from services.batch_planner import compute_project_batches
from services.video_checker import VideoChecker
from views.main_window import MainWindow
from views.project_detail.batch_export_dialog import BatchExportDialog
from views.project_detail_widget import ProjectDetailWidget
from views.segment_multi_select_dialog import (
    PresetGroupAndColorDialog,
    _ReorderablePresetListWidget,
)


def _install_headless_stubs():
    """Prevent startup dialogs/extension writes or blocking QMessageBox popups during headless runs."""
    MainWindow._check_and_install_runtime_on_startup = lambda self: None
    MainWindow._auto_sync_local_extensions_on_startup = lambda self: None

    QMessageBox.information = staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Ok)
    QMessageBox.warning = staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Ok)
    QMessageBox.critical = staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Ok)
    QMessageBox.question = staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Yes)


def _pump(app, rounds=5):
    for _ in range(rounds):
        app.processEvents()


def test_1_detail_buttons(app):
    dw = ProjectDetailWidget()
    try:
        assert not hasattr(dw, "btn_bulk_edit"), "btn_bulk_edit should be removed from ProjectDetailWidget"
        assert not hasattr(dw, "btn_import_report"), "btn_import_report should be removed from ProjectDetailWidget"

        expected_btns = [
            "btn_add_segment",
            "btn_delete_segment",
            "btn_copy_table",
            "btn_paste_table_import",
            "btn_export_batch",
            "btn_copy_all_projects_json",
            "btn_save_project",
            "btn_header_multi_select",
        ]
        for attr in expected_btns:
            assert hasattr(dw, attr), f"Missing expected button: {attr}"

        btn_texts = [b.text() for b in dw.findChildren(QPushButton)]
        assert not any("导入报告并归位视频" in t for t in btn_texts), (
            f"Unexpected legacy report button found in texts: {btn_texts}"
        )
        print("PASS - Test 1: ProjectDetailWidget bottom buttons cleaned & new JSON button present")
    finally:
        dw.deleteLater()
        _pump(app)


def test_2_preset_group_folder_and_drag(app):
    with tempfile.TemporaryDirectory() as tmp_dir:
        tm = TemplateManager(Path(tmp_dir))
        assert len(tm.motions) >= 4
        assert len(tm.templates) >= 4

        orig_get_text = QInputDialog.getText
        names_iter = iter(["测试运镜夹", "测试模板夹"])
        QInputDialog.getText = staticmethod(lambda *args, **kwargs: (next(names_iter, "默认夹"), True))
        try:
            dlg = PresetGroupAndColorDialog(tm)
            for is_motion in (True, False):
                ui = dlg._group_ui[is_motion]
                list_avail = ui["list_available"]
                list_folder = ui["list_folder"]
                txt_search = ui["txt_search"]
                presets = tm.motions if is_motion else tm.templates
                expected_kind = "motion" if is_motion else "template"

                assert isinstance(list_folder, _ReorderablePresetListWidget)

                # Create new empty group folder
                dlg._create_group(is_motion)
                assert list_folder.count() == 0, f"New {expected_kind} group must start empty, got {list_folder.count()}"
                assert list_avail.count() == len(presets), (
                    f"Available {expected_kind} pool should list all presets initially"
                )

                # Test search filtering
                first_name = presets[0]["name"]
                txt_search.setText(first_name[:2])
                _pump(app, 2)
                filtered_count = list_avail.count()
                assert 1 <= filtered_count <= len(presets)
                txt_search.setText("")
                _pump(app, 2)
                assert list_avail.count() == len(presets)

                # Select first 3 presets and add into folder
                list_avail.clearSelection()
                chosen_ids = []
                for idx in range(3):
                    it = list_avail.item(idx)
                    it.setSelected(True)
                    chosen_ids.append(it.data(Qt.ItemDataRole.UserRole))
                dlg._add_selected_to_group(is_motion)

                assert list_folder.count() == 3, (
                    f"Folder should show ONLY 3 chosen {expected_kind} presets, got {list_folder.count()}"
                )
                folder_ids = [list_folder.item(i).data(Qt.ItemDataRole.UserRole) for i in range(3)]
                assert folder_ids == chosen_ids, f"Unexpected folder IDs: {folder_ids} != {chosen_ids}"

                # Every folder item MUST have ItemIsDragEnabled ON and ItemIsDropEnabled OFF
                for i in range(list_folder.count()):
                    fit = list_folder.item(i)
                    flags = fit.flags()
                    assert bool(flags & Qt.ItemFlag.ItemIsDragEnabled), "Folder item missing ItemIsDragEnabled"
                    assert not bool(flags & Qt.ItemFlag.ItemIsDropEnabled), (
                        "Folder item must NOT have ItemIsDropEnabled (causes Qt InternalMove overwrite bug)"
                    )

                # Simulate InternalMove drag of row 2 to row 0 + signal emission
                moved_item = list_folder.takeItem(2)
                list_folder.insertItem(0, moved_item)
                list_folder.setCurrentRow(0)
                list_folder.order_changed.emit()
                _pump(app, 2)
                reordered = [chosen_ids[2], chosen_ids[0], chosen_ids[1]]
                assert [list_folder.item(i).data(Qt.ItemDataRole.UserRole) for i in range(3)] == reordered

                # Move row 0 down by 1 step -> [chosen_ids[0], chosen_ids[2], chosen_ids[1]]
                list_folder.setCurrentRow(0)
                dlg._move_group_preset_item(list_folder, +1, is_motion)
                expected_after_btn = [chosen_ids[0], chosen_ids[2], chosen_ids[1]]
                assert [
                    list_folder.item(i).data(Qt.ItemDataRole.UserRole) for i in range(3)
                ] == expected_after_btn

                # Verify persistence in fresh TemplateManager from disk
                tm_disk = TemplateManager(Path(tmp_dir))
                saved_groups = tm_disk.motion_groups if is_motion else tm_disk.template_groups
                assert saved_groups[-1]["preset_ids"] == expected_after_btn

                # Remove middle item row 1 -> [chosen_ids[0], chosen_ids[1]]
                list_folder.clearSelection()
                list_folder.item(1).setSelected(True)
                dlg._remove_selected_from_group(is_motion)
                assert list_folder.count() == 2
                tm_disk2 = TemplateManager(Path(tmp_dir))
                saved_groups2 = tm_disk2.motion_groups if is_motion else tm_disk2.template_groups
                assert saved_groups2[-1]["preset_ids"] == [chosen_ids[0], chosen_ids[1]]

            dlg.close()
            dlg.deleteLater()
            _pump(app)
            print("PASS - Test 2: PresetGroupAndColorDialog folder isolation, flags, search, drag-order & persistence")
        finally:
            QInputDialog.getText = orig_get_text


def test_3_and_4_multi_workspace_and_copy_all_json(app):
    with tempfile.TemporaryDirectory() as tmp_root:
        root = Path(tmp_root)
        cfg_dir = root / "app_cfg"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        # Pre-seed a safe config file so MainWindow uses an isolated port and deterministic settings
        with open(cfg_dir / ".app_config.json", "w", encoding="utf-8") as f:
            json.dump({"plugin_server_port": 29877, "default_aspect_ratio": "9:16"}, f)

        ws_a_dir = root / "ws_a_storage"
        ws_b_dir = root / "ws_b_storage"
        ws_a_dir.mkdir()
        ws_b_dir.mkdir()

        win = MainWindow(cfg_dir)
        try:
            assert len(win.get_all_workspaces()) == 1
            ws1 = win.active_workspace
            ws1.storage_manager.set_base_path(str(ws_a_dir))
            win._persist_workspaces_to_config()

            ws2 = win.add_new_workspace_page(name="西语二号", base_path=str(ws_b_dir), prompt_if_none=False)
            assert ws2 is not None, "Adding second workspace failed"
            assert len(win.get_all_workspaces()) == 2

            # Duplicate base_path must be rejected
            ws_dup = win.add_new_workspace_page(name="冲突区", base_path=str(ws_a_dir), prompt_if_none=False)
            assert ws_dup is None, "Duplicate base_path should be rejected"
            assert len(win.get_all_workspaces()) == 2

            # Independent project numbering & image auto-naming (FC0001...) in ws1 vs ws2
            proj_a, _ = ws1.storage_manager.create_project_dir(1, "Alpha", "NoteA")
            proj_b, _ = ws2.storage_manager.create_project_dir(1, "Alpha", "NoteB")

            (proj_a / "downloads" / "raw_a1.jpg").write_bytes(b"img-a1")
            (proj_a / "downloads" / "raw_a2.jpg").write_bytes(b"img-a2")
            (proj_b / "downloads" / "raw_b1.jpg").write_bytes(b"img-b1")

            pm_a = ProjectModel(proj_a)
            pm_a.index = 1
            pm_a.col1_name = "Alpha"
            pm_a.col7_notes = "NoteA"
            pm_a.rename_images()
            assert (proj_a / "downloads" / "FC0001.jpg").is_file()
            assert (proj_a / "downloads" / "FC0002.jpg").is_file()

            pm_b = ProjectModel(proj_b)
            pm_b.index = 1
            pm_b.col1_name = "Alpha"
            pm_b.col7_notes = "NoteB"
            pm_b.rename_images()
            assert (proj_b / "downloads" / "FC0001.jpg").is_file(), (
                "Workspace 2 image numbering should start independently at FC0001.jpg"
            )

            tpl_id = win.template_manager.templates[0]["id"]
            mot_id = win.template_manager.motions[0]["id"]

            pm_a.selected_template_id = tpl_id
            pm_a.selected_motion_id = mot_id
            pm_a.spanish_segments = [
                {"text": "Hola uno.", "length": 9, "duration": 6, "image_name": "FC0001.jpg"},
                {"text": "Hola dos.", "length": 9, "duration": 6, "image_name": "FC0002.jpg"},
            ]
            pm_a.save()

            pm_b.selected_template_id = tpl_id
            pm_b.selected_motion_id = mot_id
            pm_b.spanish_segments = [
                {"text": "Beta uno.", "length": 9, "duration": 6, "image_name": "FC0001.jpg"},
            ]
            pm_b.save()

            # Second project in ws1 for Requirement 4 multi-project test
            proj_a2, _ = ws1.storage_manager.create_project_dir(2, "Gamma", "NoteG")
            (proj_a2 / "downloads" / "raw_g1.jpg").write_bytes(b"img-g1")
            (proj_a2 / "downloads" / "raw_g2.jpg").write_bytes(b"img-g2")
            pm_a2 = ProjectModel(proj_a2)
            pm_a2.index = 2
            pm_a2.col1_name = "Gamma"
            pm_a2.col7_notes = "NoteG"
            pm_a2.rename_images()
            # Ensure proj_a2 images continue ws_a's FC0003/FC0004 (or exist on disk)
            img_names_a2 = sorted(p.name for p in (proj_a2 / "downloads").iterdir() if p.is_file())
            assert img_names_a2 == ["FC0003.jpg", "FC0004.jpg"], f"Unexpected ws_a seq: {img_names_a2}"
            pm_a2.selected_template_id = tpl_id
            pm_a2.selected_motion_id = mot_id
            pm_a2.spanish_segments = [
                {"text": "Gamma tres.", "length": 11, "duration": 6, "image_name": "FC0003.jpg"},
                {"text": "Gamma cuatro.", "length": 13, "duration": 6, "image_name": "FC0004.jpg"},
            ]
            pm_a2.save()

            # Mark segment 0 of proj_a completed on disk
            (proj_a / "downloads" / "videos" / "01.mp4").parent.mkdir(parents=True, exist_ok=True)
            (proj_a / "downloads" / "videos" / "01.mp4").write_bytes(b"done-video-1")
        finally:
            win.close()
            win.deleteLater()
            _pump(app, 8)

        # Re-open fresh MainWindow and verify persistence + all cross-tab integrations
        win2 = MainWindow(cfg_dir)
        try:
            all_ws = win2.get_all_workspaces()
            assert len(all_ws) == 2, f"Expected 2 persisted workspaces, got {len(all_ws)}"
            ws1_r, ws2_r = all_ws[0], all_ws[1]
            assert ws2_r.workspace_name == "西语二号"
            assert Path(ws1_r.storage_manager.get_base_path()).resolve() == ws_a_dir.resolve()
            assert Path(ws2_r.storage_manager.get_base_path()).resolve() == ws_b_dir.resolve()

            ws1_r.reload_projects_list()
            ws2_r.reload_projects_list()
            _pump(app, 6)

            # Check batch path isolation
            batch_a = compute_project_batches(ProjectModel(proj_a), proj_a, win2.template_manager, win2.config_manager)
            batch_b = compute_project_batches(ProjectModel(proj_b), proj_b, win2.template_manager, win2.config_manager)
            assert not batch_a["error"] and batch_a["batches"]
            assert not batch_b["error"] and batch_b["batches"]
            task_a = batch_a["batches"][0][0]
            task_b = batch_b["batches"][0][0]
            assert Path(task_a["download_path"]).resolve().is_relative_to(ws_a_dir.resolve())
            assert Path(task_a["local_image_path"]).resolve().is_relative_to(ws_a_dir.resolve())
            assert Path(task_b["download_path"]).resolve().is_relative_to(ws_b_dir.resolve())
            assert Path(task_b["local_image_path"]).resolve().is_relative_to(ws_b_dir.resolve())

            # Check VideoChecker strict workspace & prefix isolation
            flow_a_proj = ws_a_dir / "Flow" / proj_a.name
            flow_a_proj.mkdir(parents=True, exist_ok=True)
            (flow_a_proj / "02.mp4").write_bytes(b"pre-reloc-a2")
            (ws_a_dir / "Flow" / "01_AlphaOther_NoteX-flow").mkdir(parents=True, exist_ok=True)

            matched_folders = VideoChecker.find_project_folders(ws_a_dir / "Flow", proj_a.name, 1, "Alpha")
            assert len(matched_folders) == 1 and matched_folders[0].name == proj_a.name, (
                f"VideoChecker matched wrong folders: {matched_folders}"
            )
            matched_strict = VideoChecker.find_project_folders(ws_a_dir / "Flow", "01_Test_X-flow", 1, "Test")
            assert not matched_strict, f"Unexpected prefix match: {matched_strict}"

            vc_a = VideoChecker.check_project_videos(ProjectModel(proj_a), proj_a, base_storage_path=ws_a_dir)
            vc_b = VideoChecker.check_project_videos(ProjectModel(proj_b), proj_b, base_storage_path=ws_b_dir)
            assert vc_a["already_count"] == 1 and vc_a["pending_count"] == 1 and vc_a["missing_count"] == 0, vc_a
            assert vc_b["found_count"] == 0 and vc_b["missing_count"] == 1, (
                f"ws_b VideoChecker leaked ws_a files: {vc_b}"
            )

            # Check HostedModeWidget & VisualReviewTabWidget multi-workspace wiring
            assert win2.hosted_mode.combo_workspace.count() == 2
            win2.visual_review_tab.refresh_flowcue_tasks()
            vr_labels = [e["label"] for e in win2.visual_review_tab._project_entries]
            assert len(vr_labels) >= 3
            assert any("[西语二号]" in lbl for lbl in vr_labels), f"Missing workspace tag in VisualReview: {vr_labels}"

            # Check on_plugin_report_received cross-workspace guard
            ws1_r.detail_widget.set_project(str(proj_a))
            _pump(app, 3)
            ws1_r.detail_widget.on_plugin_report_received({
                "data": [{
                    "index": 1,
                    "status": "success",
                    "download_path": str(proj_b / "downloads" / "videos" / "02.mp4"),
                }]
            })
            assert not ws1_r.detail_widget.project_model.spanish_segments[1].get("completed"), (
                "ws1 detail_widget should ignore plugin reports whose download_path belongs to ws2!"
            )

            # TEST 4: Copy all projects' tasks JSON in ws1
            res = ws1_r.copy_all_projects_tasks_json(silent_prompts=True)
            assert res and res["ready_projects"] == 2 and res["skipped_segments"] == 1
            clip_data = json.loads(QGuiApplication.clipboard().text())
            assert len(clip_data) == 3, f"Expected 3 pending tasks in ws1, got {len(clip_data)}: {clip_data}"
            expected_phrases = ["Hola dos", "Gamma tres", "Gamma cuatro"]
            assert all(phrase in t["prompt"] for phrase, t in zip(expected_phrases, clip_data)), (
                f"Unexpected task order/content: {[t['prompt'] for t in clip_data]}"
            )
            assert [(t["project_id"], t["segment_no"]) for t in clip_data] == [
                (proj_a.name, "02"),
                (proj_a2.name, "01"),
                (proj_a2.name, "02"),
            ]
            assert all(
                Path(t["download_path"]).resolve().is_relative_to(ws_a_dir.resolve())
                for t in clip_data
            ), "Copied workspace JSON leaked another workspace path!"

            # Uncheck proj_a (row 0), keep proj_a2 (row 1) checked, copy via detail_widget method
            ws1_r.list_projects.item(0).setCheckState(Qt.CheckState.Unchecked)
            ws1_r.detail_widget.copy_all_workspace_projects_json()
            clip_data_checked = json.loads(QGuiApplication.clipboard().text())
            assert len(clip_data_checked) == 2 and all(
                phrase in t["prompt"] for phrase, t in zip(["Gamma tres", "Gamma cuatro"], clip_data_checked)
            ), f"Checkbox filter failed: {[t['prompt'] for t in clip_data_checked]}"

            # Verify BatchExportDialog exposes btn_copy_ws_all
            exp_dlg = BatchExportDialog(
                ws1_r.detail_widget,
                batch_a["batches"],
                config_manager=win2.config_manager,
            )
            assert hasattr(exp_dlg, "btn_copy_ws_all"), "BatchExportDialog missing btn_copy_ws_all"
            exp_dlg.close()
            exp_dlg.deleteLater()

            print("PASS - Test 3 & Test 4: Multi-workspace isolation, VideoChecker, Hosted/Review & Copy-All-Projects JSON")
        finally:
            win2.close()
            win2.deleteLater()
            _pump(app, 8)


def main():
    _install_headless_stubs()
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_detail_buttons(app)
    test_2_preset_group_folder_and_drag(app)
    test_3_and_4_multi_workspace_and_copy_all_json(app)
    print("\nALL 4 FEATURE TEST GROUPS PASSED.")


if __name__ == "__main__":
    main()
