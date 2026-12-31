# -*- coding: utf-8 -*-
"""Tests for:
1. Multi-reference images (VIDEO_REFERENCES / 素材模式) across ProjectModel, batch_planner,
   ProjectDetailWidget UI, BatchExportDialog, and Hosted mode mixins.
2. BatchOpenVidsDialog & entry points (BrowserManagerTabWidget, BatchExportDialog, HostedModeWidget).
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget

from models.browser_manager_model import BrowserManagerModel, DEFAULT_VIDS_URL
from models.config_manager import ConfigManager
from models.project_model import ProjectModel
from models.template_manager import TemplateManager
from services.batch_planner import compute_project_batches
from views.browser_manager_tab import BatchOpenVidsDialog, BrowserManagerTabWidget
from views.hosted.allocation_mixin import _collect_task_image_paths
from views.hosted.run_mixin import RunMixin
from views.project_detail.batch_export_dialog import BatchExportDialog
from views.project_detail_widget import ProjectDetailWidget


class TestProjectMultiRefAndBatchVids(unittest.TestCase):
    def setUp(self):
        self._app = QApplication.instance() or QApplication([])
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.ws_dir = self.tmp_dir / "ws"
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        self.cm = ConfigManager(self.ws_dir)
        self.tm = TemplateManager(self.ws_dir)
        self.tm.templates.append({"id": "t1", "name": "T1", "content": "{spanish_text}"})

        self.proj_dir = self.tmp_dir / "01_MultiRefProj"
        dl = self.proj_dir / "downloads"
        dl.mkdir(parents=True, exist_ok=True)
        png_1x1 = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
            b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        for fn in ("hero_a.png", "prop_b.png", "scene_c.png", "end_d.png"):
            (dl / fn).write_bytes(png_1x1)

    def tearDown(self):
        self._tmp.cleanup()

    def test_project_model_reference_images_persistence_inherit_and_rename(self):
        pm = ProjectModel(self.proj_dir)
        pm.project_id = "01_MultiRefProj"
        pm.selected_template_id = "t1"
        pm.spanish_segments = [
            {
                "text": "Hola amigo",
                "length": 10,
                "duration": 4,
                "image_name": "hero_a.png",
                "mode": "VIDEO_REFERENCES",
                "mode_overridden": True,
                "reference_images": ["hero_a.png", "prop_b.png", "HERO_A.PNG", "scene_c.png"],
            }
        ]
        pm.save()

        pm2 = ProjectModel(self.proj_dir)
        refs = ProjectModel.get_segment_reference_images(pm2.spanish_segments[0])
        self.assertEqual(refs, ["hero_a.png", "prop_b.png", "scene_c.png"])

        idx_ins, sub = pm2.insert_sub_segment(0, "after", "Segunda frase", self.cm)
        self.assertEqual(idx_ins, 1)
        self.assertEqual(sub["reference_images"], ["hero_a.png", "prop_b.png", "scene_c.png"])

        changed = pm2._apply_image_name_mapping({"hero_a.png": "FC0001.png", "prop_b.png": "FC0002.png"})
        self.assertGreaterEqual(changed, 2)
        self.assertEqual(pm2.spanish_segments[0]["image_name"], "FC0001.png")
        self.assertEqual(pm2.spanish_segments[0]["reference_images"][:2], ["FC0001.png", "FC0002.png"])

    def test_batch_planner_emits_multi_refs_and_respects_frame_override(self):
        pm = ProjectModel(self.proj_dir)
        pm.project_id = "01_MultiRefProj"
        pm.selected_template_id = "t1"
        pm.spanish_segments = [
            {
                "text": "Primera frase",
                "length": 13,
                "duration": 4,
                "image_name": "",
                "mode": "VIDEO_REFERENCES",
                "mode_overridden": True,
                "reference_images": ["hero_a.png", "prop_b.png", "scene_c.png"],
            },
            {
                "text": "Segunda frase",
                "length": 13,
                "duration": 4,
                "image_name": "hero_a.png",
                "end_image_name": "end_d.png",
                "mode": "VIDEO_REFERENCES",
                "mode_overridden": True,
                "reference_images": ["hero_a.png", "prop_b.png"],
            },
            {
                "text": "Tercera frase",
                "length": 13,
                "duration": 4,
                "image_name": "scene_c.png",
                "mode": "VIDEO_REFERENCES",
                "mode_overridden": True,
            },
        ]
        pm.save()

        res = compute_project_batches(pm, self.proj_dir, self.tm, self.cm, enable_end_frame=True)
        self.assertFalse(res.get("error"))
        flat = sorted([t for b in res["batches"] for t in b], key=lambda x: x["_original_index"])
        self.assertEqual(len(flat), 3)

        # Row 0: explicit 3 reference images -> VIDEO_REFERENCES + full list
        t0 = flat[0]
        self.assertEqual(t0["mode"], "VIDEO_REFERENCES")
        self.assertEqual([r["name"] for r in t0["reference_images"]], ["hero_a.png", "prop_b.png", "scene_c.png"])
        self.assertEqual(t0["image_name"], "hero_a.png")

        # Row 1: end_image_name + enable_end_frame -> forced VIDEO_FRAMES, no reference_images
        t1 = flat[1]
        self.assertEqual(t1["mode"], "VIDEO_FRAMES")
        self.assertNotIn("reference_images", t1)

        # Row 2: VIDEO_REFERENCES with empty reference_images -> fallback to [image_name]
        t2 = flat[2]
        self.assertEqual(t2["mode"], "VIDEO_REFERENCES")
        self.assertEqual([r["name"] for r in t2["reference_images"]], ["scene_c.png"])

        # BatchExportDialog.copy_image_paths includes ALL multi-ref images
        dlg = BatchExportDialog(None, [flat], self.cm)
        btn = QPushButton("copy")
        dlg.copy_image_paths(0, btn)
        copied = QGuiApplication.clipboard().text()
        for fn in ("hero_a.png", "prop_b.png", "scene_c.png", "end_d.png"):
            self.assertIn(f'"{fn}"', copied)
        dlg.close()

    def test_project_detail_ui_multi_ref_panel_and_hosted_sync(self):
        pm = ProjectModel(self.proj_dir)
        pm.project_id = "01_MultiRefProj"
        pm.selected_template_id = "t1"
        pm.spanish_segments = [
            {"text": "Uno", "length": 3, "duration": 4, "image_name": "hero_a.png"},
            {"text": "Dos", "length": 3, "duration": 4, "image_name": "prop_b.png"},
        ]
        pm.save()

        w = ProjectDetailWidget()
        w.set_template_manager(self.tm)
        w.set_config_manager(self.cm)
        w.set_project(self.proj_dir)
        w.table_segments.selectRow(0)
        w.on_table_selection_changed(w.table_segments.item(0, 0), None)

        # Default frame mode hides multi-ref panel
        self.assertFalse(w.container_ref_images.isVisibleTo(w))

        # Switching to VIDEO_REFERENCES reveals it immediately
        idx_ref = w.combo_prop_mode.findData("VIDEO_REFERENCES")
        w.combo_prop_mode.setCurrentIndex(idx_ref)
        self.assertTrue(w.container_ref_images.isVisibleTo(w))

        # Save 3 reference images, reorder, remove, and batch-apply to both rows
        w._save_ref_images_for_row(0, ["hero_a.png", "prop_b.png", "scene_c.png"])
        self.assertEqual(w.list_prop_ref_images.count(), 3)
        self.assertIn("🧩3", w.table_segments.item(0, 0).text())

        w.list_prop_ref_images.setCurrentRow(2)
        w._move_selected_ref_image(-1)
        self.assertEqual(
            w.project_model.spanish_segments[0]["reference_images"],
            ["hero_a.png", "scene_c.png", "prop_b.png"],
        )

        # Select both rows and apply (patch modal QMessageBox so offscreen test never blocks)
        from unittest.mock import patch as _patch
        w.table_segments.selectAll()
        with _patch("PyQt6.QtWidgets.QMessageBox.information"):
            w.on_apply_refs_to_selected_rows()
        self.assertEqual(
            w.project_model.spanish_segments[1]["reference_images"],
            ["hero_a.png", "scene_c.png", "prop_b.png"],
        )
        self.assertEqual(w.project_model.spanish_segments[1]["mode"], "VIDEO_REFERENCES")

        # Verify pack_batch_for_capacity attaches full reference_images
        packed = w.pack_batch_for_capacity(100)
        self.assertEqual(len(packed), 2)
        self.assertEqual(
            [r["name"] for r in packed[0]["reference_images"]],
            ["hero_a.png", "scene_c.png", "prop_b.png"],
        )
        self.assertEqual(len(_collect_task_image_paths(packed[0])), 3)

        # Hosted RunMixin sync keeps reference_images and populates batch["images"] with all 3
        class DummyMW:
            def __init__(self, cm, tm):
                self.config_manager = cm
                self.template_manager = tm

        class DummyHosted(RunMixin):
            def __init__(self, cm, tm):
                self.mw = DummyMW(cm, tm)
            def _log(self, msg):
                pass
            def _points_of(self, t):
                return 12

        hosted = DummyHosted(self.cm, self.tm)
        batches = [{"project_path": str(self.proj_dir), "tasks": [{"segment_index": 1, "prompt": "", "duration": 4}], "images": []}]
        hosted._sync_latest_project_presets(batches)
        self.assertEqual(batches[0]["tasks"][0]["mode"], "VIDEO_REFERENCES")
        self.assertEqual(len(batches[0]["tasks"][0]["reference_images"]), 3)
        self.assertEqual(len(batches[0]["images"]), 3)
        w.close()

    def test_batch_open_vids_dialog_modes_and_browser_manager_width(self):
        bm = BrowserManagerModel(self.ws_dir)
        p1 = bm.add_profile({
            "browser_kind": "brave",
            "exe_path": r"C:\Brave\brave.exe",
            "user_data_dir": r"C:\Brave\UD",
            "profile_dir": "Profile 1",
            "display_name": "V1",
            "groups": ["Vids分组"],
            "vids_url": "https://docs.google.com/videos/d/doc_aaa/edit",
        })
        p2 = bm.add_profile({
            "browser_kind": "brave",
            "exe_path": r"C:\Brave\brave.exe",
            "user_data_dir": r"C:\Brave\UD",
            "profile_dir": "Profile 2",
            "display_name": "V2",
            "groups": ["Vids分组"],
            "vids_url": DEFAULT_VIDS_URL,
        })

        dlg = BatchOpenVidsDialog(bm, online_profile_ids={p1["id"]})
        self.assertEqual(dlg.combo_group.currentData(), "Vids分组")
        self.assertEqual(dlg.list_profiles.count(), 2)

        # Remembered URL mode
        dlg._select_all_visible()
        dlg._on_accept()
        self.assertEqual(dlg.launch_plan, [
            (p1["id"], "https://docs.google.com/videos/d/doc_aaa/edit"),
            (p2["id"], DEFAULT_VIDS_URL),
        ])

        # Multi-URL 1-to-1 mode
        dlg2 = BatchOpenVidsDialog(bm, online_profile_ids=set())
        dlg2._select_all_visible()
        dlg2.rad_mode_multi.setChecked(True)
        dlg2.txt_multi_urls.setPlainText(
            "https://docs.google.com/videos/d/u1/edit\nhttps://docs.google.com/videos/d/u2/edit\n"
        )
        dlg2._on_accept()
        self.assertEqual(dlg2.launch_plan, [
            (p1["id"], "https://docs.google.com/videos/d/u1/edit"),
            (p2["id"], "https://docs.google.com/videos/d/u2/edit"),
        ])

        # BrowserManagerTabWidget width check and fallback
        tab = BrowserManagerTabWidget(bm, plugin_server=None)
        self.assertLessEqual(tab.minimumSizeHint().width(), 1050)
        tab.close()
        dlg.close()
        dlg2.close()


if __name__ == "__main__":
    unittest.main()
