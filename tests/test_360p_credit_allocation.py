# -*- coding: utf-8 -*-
"""Comprehensive tests for 360P credit pricing table, persistence, UI editing, and allocation/packing."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication, QMessageBox, QWidget

from models.config_manager import ConfigManager
from models.project_model import ProjectModel
from models.story_project_model import allocate_flow_story_tasks_by_points, flow_points_for_duration
from models.template_manager import TemplateManager
from services.batch_planner import compute_project_batches

EXPECTED_360P_MAP = {
    3: 3,
    4: 4,
    5: 5,
    6: 6,
    7: 7,
    8: 8,
    9: 9,
    10: 10,
    11: 12,
    12: 14,
    13: 16,
    14: 18,
    15: 20,
}

EXPECTED_720P_MAP = {
    3: 9,
    4: 12,
    5: 15,
    6: 18,
    7: 21,
    8: 24,
    9: 27,
    10: 30,
    11: 36,
    12: 42,
    13: 48,
    14: 54,
    15: 60,
}


class Test360pCreditConfigAndLookup(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.ws_dir = self.tmp_dir / "ws"
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        self.cm = ConfigManager(self.ws_dir)

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_default_360p_table_exact_13_entries(self):
        rules = self.cm.get_duration_points_rules_360p()
        self.assertEqual(len(rules), 13)
        self.assertEqual(
            {r["duration"]: r["points"] for r in rules},
            EXPECTED_360P_MAP,
        )
        self.assertEqual(
            [(r["duration"], r["points"]) for r in ConfigManager.DEFAULT_DURATION_POINTS_RULES_360P],
            list(EXPECTED_360P_MAP.items()),
        )

    def test_b_config_save_load_and_legacy_upgrade_preserves_720p(self):
        # 1) Save & reload custom 360p edits
        custom_360p = [dict(r) for r in ConfigManager.DEFAULT_DURATION_POINTS_RULES_360P]
        custom_360p[2]["points"] = 6  # 5s -> 6 pts
        custom_360p[-1]["points"] = 25  # 15s -> 25 pts
        self.cm.duration_points_rules_360p = custom_360p
        self.cm.save()

        reloaded = ConfigManager(self.ws_dir)
        self.assertEqual(reloaded.get_points_for_duration(5, resolution="360p"), 6)
        self.assertEqual(reloaded.get_points_for_duration(15, resolution="360p"), 25)
        self.assertEqual(reloaded.get_points_for_duration(5, resolution="720p"), 15)

        # Reset restores exact 360p defaults
        reloaded.reset_to_defaults()
        self.assertEqual(
            {r["duration"]: r["points"] for r in reloaded.get_duration_points_rules_360p()},
            EXPECTED_360P_MAP,
        )

        # 2) Legacy config missing duration_points_rules_360p auto-fills 360p defaults
        #    WITHOUT overwriting user's customized 720p points or char-duration rules!
        ws_legacy = self.tmp_dir / "ws_legacy"
        ws_legacy.mkdir(parents=True, exist_ok=True)
        custom_720p = [dict(r) for r in ConfigManager.OMNI_1_2_DURATION_POINTS_RULES]
        custom_720p[0]["points"] = 11  # user customized 3s@720p = 11
        custom_720p[2]["points"] = 17  # user customized 5s@720p = 17
        custom_char = [dict(r) for r in ConfigManager.OMNI_1_2_CHAR_DURATION_RULES]
        custom_char[0]["max_chars"] = 33
        legacy_data = {
            "default_video_model": "omni_1_2_flash",
            "omni_rules_v2_15_synced": True,
            "omni_rules_v2_17_synced": True,
            "veo_lite_tier_v2_20_synced": True,
            "char_duration_rules": custom_char,
            "duration_points_rules": custom_720p,
            "model_duration_points_rules": {"omni_1_2_flash": custom_720p},
        }
        (ws_legacy / ".app_config.json").write_text(
            json.dumps(legacy_data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        cm_legacy = ConfigManager(ws_legacy)
        # 360p defaults auto-filled
        self.assertEqual(
            {r["duration"]: r["points"] for r in cm_legacy.get_duration_points_rules_360p()},
            EXPECTED_360P_MAP,
        )
        # User's custom 720p rules & char rules completely preserved
        self.assertEqual(cm_legacy.get_points_for_duration(3, resolution="720p"), 11)
        self.assertEqual(cm_legacy.get_points_for_duration(5, resolution="720p"), 17)
        self.assertEqual(cm_legacy.char_duration_rules[0]["max_chars"], 33)
        # 360p lookup uses 360p defaults
        self.assertEqual(cm_legacy.get_points_for_duration(3, resolution="360p"), 3)
        self.assertEqual(cm_legacy.get_points_for_duration(5, resolution="360p"), 5)

    def test_c_cost_lookup_360p_vs_720p_clamping_rounding_and_models(self):
        # Exact 3..15s lookup for both 720p and 360p (canonical & Flow codes & uppercase)
        for sec in range(3, 16):
            self.assertEqual(self.cm.get_points_for_duration(sec), EXPECTED_720P_MAP[sec])
            self.assertEqual(self.cm.get_points_for_duration(sec, resolution="720p"), EXPECTED_720P_MAP[sec])
            self.assertEqual(self.cm.get_points_for_duration(sec, resolution="VIDEO_RESOLUTION_720P"), EXPECTED_720P_MAP[sec])
            self.assertEqual(self.cm.get_points_for_duration(sec, resolution="360p"), EXPECTED_360P_MAP[sec])
            self.assertEqual(self.cm.get_points_for_duration(sec, resolution="360P"), EXPECTED_360P_MAP[sec])
            self.assertEqual(self.cm.get_points_for_duration(sec, resolution="VIDEO_RESOLUTION_360P"), EXPECTED_360P_MAP[sec])
            self.assertEqual(ConfigManager.omni_1_2_points_for_duration(sec, resolution="360p"), EXPECTED_360P_MAP[sec])
            self.assertEqual(ConfigManager.omni_1_2_points_for_duration(sec, resolution="720p"), EXPECTED_720P_MAP[sec])

        # Clamping below 3s and above 15s
        self.assertEqual(self.cm.get_points_for_duration(1, resolution="360p"), 3)
        self.assertEqual(self.cm.get_points_for_duration(2, resolution="360p"), 3)
        self.assertEqual(self.cm.get_points_for_duration(16, resolution="360p"), 20)
        self.assertEqual(self.cm.get_points_for_duration(30, resolution="360p"), 20)
        self.assertEqual(self.cm.get_points_for_duration(1, resolution="720p"), 9)
        self.assertEqual(self.cm.get_points_for_duration(20, resolution="720p"), 60)

        # Float rounding & string duration handling
        self.assertEqual(self.cm.get_points_for_duration(5.4, resolution="360p"), 5)
        self.assertEqual(self.cm.get_points_for_duration(5.6, resolution="360p"), 6)
        self.assertEqual(self.cm.get_points_for_duration(10.6, resolution="360p"), 12)
        self.assertEqual(self.cm.get_points_for_duration("13s", resolution="360p"), 16)
        self.assertEqual(self.cm.get_points_for_duration("13s", resolution="720p"), 48)

        # Veo 3.1 Lite fixed-price models are NOT altered by 360p
        self.assertEqual(self.cm.get_points_for_duration(8, model="veo_3_1_lite", resolution="360p"), 10)
        self.assertEqual(self.cm.get_points_for_duration(6, model="veo_3_1_lite_ultra", resolution="360p"), 5)
        self.assertEqual(self.cm.get_points_for_duration(8, model="veo_3_1_lite_low_priority", resolution="360p"), 0)

        # get_min_video_points respects resolution / global default policy
        self.assertEqual(self.cm.get_min_video_points(), 9)
        self.assertEqual(self.cm.get_min_video_points(resolution="360p"), 3)
        self.assertEqual(self.cm.get_min_video_points(resolution="head_720p"), 3)
        self.cm.default_video_resolution = "360p"
        self.assertEqual(self.cm.get_min_video_points(), 3)
        self.assertEqual(self.cm.get_min_video_points(resolution="720p"), 9)
        self.cm.default_video_resolution = "head_720p"
        self.assertEqual(self.cm.get_min_video_points(), 3)


class Test360pAllocationAndBatchPacking(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.ws_dir = self.tmp_dir / "ws"
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        self.projects_root = self.tmp_dir / "projects"
        self.projects_root.mkdir(parents=True, exist_ok=True)
        self.cm = ConfigManager(self.ws_dir)
        self.cm.edge_extra_duration = 0  # deterministic exact per-segment duration
        self.cm.save()
        self.tm = TemplateManager(self.ws_dir)
        if not self.tm.templates:
            self.tm.add_template("DefaultTpl", "Speak: {spanish_text}")

    def tearDown(self):
        self._tmp.cleanup()

    def _make_project(self, name: str, seg_texts: list[str], *, selected_resolution="", head_720p_count=3):
        pdir = self.projects_root / name
        (pdir / "downloads").mkdir(parents=True, exist_ok=True)
        (pdir / "downloads" / "01.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        pm = ProjectModel(pdir)
        pm.project_id = name
        pm.selected_template_id = self.tm.templates[0]["id"]
        pm.selected_resolution = selected_resolution
        pm.head_720p_count = head_720p_count
        pm.spanish_segments = [
            {"text": t, "length": len(t), "duration": self.cm.get_duration_for_length(len(t)), "image_name": "01.png"}
            for t in seg_texts
        ]
        pm.save()
        return pdir, pm

    def test_d1_compute_project_batches_360p_packs_10x5s_in_one_50pt_batch(self):
        # 55 chars -> 5s (<= 65 chars).
        # At 720p: 5s = 15 pts -> 10 segments = 150 pts -> needs 4 batches (3+3+3+1).
        # At 360p: 5s = 5 pts  -> 10 segments = 50 pts  -> fits in 1 single 50-pt batch!
        text_5s = "a" * 55
        pdir_720, pm_720 = self._make_project("01_All720", [text_5s] * 10, selected_resolution="720p")
        res_720 = compute_project_batches(pm_720, pdir_720, self.tm, self.cm)
        self.assertFalse(res_720["error"])
        self.assertEqual(len(res_720["batches"]), 4)

        pdir_360, pm_360 = self._make_project("02_All360", [text_5s] * 10, selected_resolution="360p")
        res_360 = compute_project_batches(pm_360, pdir_360, self.tm, self.cm)
        self.assertFalse(res_360["error"])
        self.assertEqual(len(res_360["batches"]), 1)
        self.assertEqual(len(res_360["batches"][0]), 10)
        batch_pts = sum(self.cm.get_task_points(t) for t in res_360["batches"][0])
        self.assertEqual(batch_pts, 50)

        # BatchExportDialog.get_batch_points reports exact 50 pts for 360p batch
        from views.project_detail.batch_export_dialog import BatchExportDialog
        dlg = BatchExportDialog(None, res_360["batches"], self.cm, skipped_count=0)
        try:
            self.assertEqual(dlg.get_batch_points(res_360["batches"][0]), 50)
        finally:
            dlg.close()

    def test_d2_mixed_head_720p_plus_360p_exact_sum_and_hosted_allocation(self):
        # 8 segments of 5s (55 chars), rule = head_720p with N=3:
        #   - first 3 segments: 720p -> 3 * 15 = 45 pts
        #   - remaining 5 segments: 360p -> 5 * 5 = 25 pts
        #   - total = 70 pts! Fits into 2 accounts (50 + 50 = 100 pts) with 0 unassigned!
        #   (With the old bug, all 8 were charged 15 pts = 120 pts -> couldn't fit in 2x50-pt accounts!)
        text_5s = "b" * 55
        pdir, pm = self._make_project("03_MixedHead3", [text_5s] * 8, selected_resolution="head_720p", head_720p_count=3)
        res = compute_project_batches(pm, pdir, self.tm, self.cm)
        self.assertFalse(res["error"])
        flat = [t for b in res["batches"] for t in b]
        self.assertEqual(sum(self.cm.get_task_points(t) for t in flat), 70)
        self.assertEqual(len(res["batches"]), 2)

        # Hosted AllocationMixin packs all 8 segments (70 pts) into TWO 50-pt accounts!
        from views.hosted.allocation_mixin import AllocationMixin

        class DummyHosted(AllocationMixin):
            def __init__(self, cm):
                self.mw = type("_MW", (), {"config_manager": cm})()
                self.max_subtasks_per_batch = 10
                self.max_points_per_account = 50
                self.allow_pro_fallback = True
                self.batches = []
                self.plan = {}
                self.logs = []

            def _is_low(self, c):
                return False

            def _email(self, c):
                return c.get("email", "")

            def _iid(self, c):
                return c.get("client_id", "")

            def _who(self, c):
                return c.get("client_id", "")

            def _label(self, b):
                return b.get("cid", "")

            def _log(self, msg):
                self.logs.append(msg)

            def _schedule_refresh(self):
                pass

        hosted = DummyHosted(self.cm)
        hosted_seed, errs = hosted._results_to_batches([(str(pdir), "03_MixedHead3", res)])
        self.assertEqual(errs, [])
        self.assertEqual(sum(b["points"] for b in hosted_seed), 70)

        clients_2 = [
            {"client_id": "c1", "email": "a@test.com", "remaining_points": 50, "points_known": True},
            {"client_id": "c2", "email": "b@test.com", "remaining_points": 50, "points_known": True},
        ]
        hosted._allocate_batches(hosted_seed, clients_2)
        unassigned = [b for b in hosted.batches if not b["cid"]]
        self.assertEqual(len(unassigned), 0, f"All 70 pts must fit into two 50-pt accounts, got {hosted.batches}")
        self.assertEqual(sum(b["points"] for b in hosted.batches), 70)
        self.assertTrue(all(b["points"] <= 50 for b in hosted.batches))

        # Also test 10x 5s@360p fitting into ONE single 50-pt account in Hosted AllocationMixin!
        pdir_10, pm_10 = self._make_project("04_Ten360", [text_5s] * 10, selected_resolution="360p")
        res_10 = compute_project_batches(pm_10, pdir_10, self.tm, self.cm)
        seed_10, _ = hosted._results_to_batches([(str(pdir_10), "04_Ten360", res_10)])
        hosted._allocate_batches(
            seed_10,
            [{"client_id": "single50", "email": "s@test.com", "remaining_points": 50, "points_known": True}],
        )
        self.assertEqual(len(hosted.batches), 1)
        self.assertEqual(hosted.batches[0]["cid"], "single50")
        self.assertEqual(hosted.batches[0]["points"], 50)
        self.assertEqual(len(hosted.batches[0]["tasks"]), 10)

    def test_d3_dispatch_mixin_and_story_flow_360p_allocation(self):
        # ProjectDetailWidget.pack_batch_for_capacity & _get_project_min_video_points
        from views.project_detail_widget import ProjectDetailWidget

        text_5s = "c" * 55
        pdir, pm = self._make_project("05_Dispatch360", [text_5s] * 10, selected_resolution="360p")
        w = ProjectDetailWidget()
        try:
            w.set_config_manager(self.cm)
            w.set_template_manager(self.tm)
            w.set_project(pdir)

            # Min points for this 360p project is 5 (not 9!)
            self.assertEqual(w._get_project_min_video_points(), 5)
            # A 5-pt worker can take 1 segment of 5s@360p!
            b_small = w.pack_batch_for_capacity(5)
            self.assertEqual(len(b_small), 1)
            self.assertEqual(b_small[0]["resolution"], "VIDEO_RESOLUTION_360P")
            # A 50-pt worker takes all 10 segments of 5s@360p!
            b_full = w.pack_batch_for_capacity(50)
            self.assertEqual(len(b_full), 10)
        finally:
            w.close()

        # Story Flow allocate_flow_story_tasks_by_points respects 360p tasks
        self.assertEqual(flow_points_for_duration(10, self.cm, resolution="360p"), 10)
        self.assertEqual(flow_points_for_duration(15, self.cm, resolution="VIDEO_RESOLUTION_360P"), 20)
        story_tasks = [
            {"segment_name": f"S{i}", "duration": 10, "model": "omni_1_2_flash", "resolution": "VIDEO_RESOLUTION_360P"}
            for i in range(5)
        ]
        story_clients = [
            {"client_id": "sf50", "instance_id": "SF50", "points_known": True, "remaining_points": 50, "secondary_tab": False}
        ]
        alloc, unalloc = allocate_flow_story_tasks_by_points(story_tasks, story_clients, config_manager=self.cm)
        self.assertEqual(len(alloc), 5)
        self.assertEqual(len(unalloc), 0)
        self.assertEqual(sum(a["points_cost"] for a in alloc), 50)


class Test360pSettingsAndLiveUiRefresh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.ws_dir = self.tmp_dir / "ws"
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        self.projects_root = self.tmp_dir / "projects"
        self.projects_root.mkdir(parents=True, exist_ok=True)
        self.cm = ConfigManager(self.ws_dir)
        self.cm.edge_extra_duration = 0
        self.cm.save()
        self.tm = TemplateManager(self.ws_dir)
        if not self.tm.templates:
            self.tm.add_template("DefaultTpl", "Speak: {spanish_text}")

    def tearDown(self):
        self._tmp.cleanup()

    def test_e_settings_dialog_loads_edits_resets_and_saves_360p_table(self):
        from views.settings_dialog import SettingsDialog

        dlg = SettingsDialog(self.cm, embedded=True)
        try:
            self._app.processEvents()
            # Loaded all 13 rows matching exact defaults
            self.assertEqual(dlg.table_dur_pts_360p.rowCount(), 13)
            loaded_map = {
                int(dlg.table_dur_pts_360p.item(r, 0).text()): int(dlg.table_dur_pts_360p.item(r, 1).text())
                for r in range(dlg.table_dur_pts_360p.rowCount())
            }
            self.assertEqual(loaded_map, EXPECTED_360P_MAP)

            # Edit 5s@360p (row 2) from 5 -> 7 and 15s@360p (row 12) from 20 -> 24, then save
            dlg.table_dur_pts_360p.item(2, 1).setText("7")
            dlg.table_dur_pts_360p.item(12, 1).setText("24")
            ok = dlg.apply_to_config(save_disk=True, show_message=False)
            self.assertTrue(ok)

            # Verify persisted on disk and reloaded cleanly
            cm_reloaded = ConfigManager(self.ws_dir)
            self.assertEqual(cm_reloaded.get_points_for_duration(5, resolution="360p"), 7)
            self.assertEqual(cm_reloaded.get_points_for_duration(15, resolution="360p"), 24)
            # 720p table untouched
            self.assertEqual(cm_reloaded.get_points_for_duration(5, resolution="720p"), 15)
            self.assertEqual(cm_reloaded.get_points_for_duration(15, resolution="720p"), 60)

            # Test reset_pts_360p_defaults button handler restores defaults in UI & saves
            dlg.reset_pts_360p_defaults()
            self.assertEqual(int(dlg.table_dur_pts_360p.item(2, 1).text()), 5)
            self.assertEqual(int(dlg.table_dur_pts_360p.item(12, 1).text()), 20)
            self.assertTrue(dlg.apply_to_config(save_disk=True, show_message=False))
            self.assertEqual(self.cm.get_points_for_duration(5, resolution="360p"), 5)
            self.assertEqual(self.cm.get_points_for_duration(15, resolution="360p"), 20)

            # Embedded full reset_defaults also restores 360p table
            dlg.table_dur_pts_360p.item(0, 1).setText("99")
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                dlg.reset_defaults()
            self.assertEqual(int(dlg.table_dur_pts_360p.item(0, 1).text()), 3)
        finally:
            dlg.close()

    def test_f_project_detail_ui_immediately_refreshes_credits_on_resolution_change(self):
        from views.project_detail_widget import ProjectDetailWidget

        pdir = self.projects_root / "06_LiveUiRes"
        (pdir / "downloads").mkdir(parents=True, exist_ok=True)
        from PIL import Image
        Image.new("RGB", (8, 8), (120, 180, 220)).save(pdir / "downloads" / "01.png")
        pm = ProjectModel(pdir)
        pm.project_id = "06_LiveUiRes"
        # 5 segments of 5s (55 chars): 720p=15 pts each (total 75), 360p=5 pts each (total 25)
        pm.spanish_segments = [
            {"text": "x" * 55, "length": 55, "duration": 5, "image_name": "01.png"}
            for _ in range(5)
        ]
        pm.save()

        w = ProjectDetailWidget()
        try:
            w.set_config_manager(self.cm)
            w.set_template_manager(self.tm)
            w.set_project(pdir)

            # Initially all 720p -> 5 * 15 = 75 pts
            self.assertIn("15分", w.table_segments.item(0, 3).text())
            self.assertIn("75 积分", w.lbl_project_points_summary.text())

            # Switch project policy to head_720p (first 2 @ 720p = 30, rest 3 @ 360p = 15 -> total 45)
            idx_head = w.combo_project_resolution.findData("head_720p")
            w.combo_project_resolution.setCurrentIndex(idx_head)
            w.spin_project_head_720p.setValue(2)
            self.assertIn("15分", w.table_segments.item(1, 3).text())
            self.assertIn("360p", w.table_segments.item(2, 3).text())
            self.assertIn("5分", w.table_segments.item(2, 3).text())
            self.assertIn("45 积分", w.lbl_project_points_summary.text())

            # Change single segment row 0 from 720p -> 360p via property panel (45 - 10 = 35 pts)
            w.table_segments.setCurrentCell(0, 0)
            w.on_table_selection_changed(w.table_segments.item(0, 0), None)
            w.combo_prop_resolution.setCurrentIndex(w.combo_prop_resolution.findData("360p"))
            self.assertIn("5分", w.table_segments.item(0, 3).text())
            self.assertIn("35 积分", w.lbl_project_points_summary.text())

            # Switch project policy to all 360p (row 0 already 360p, rows 1..4 become 360p -> total 25 pts)
            w.combo_project_resolution.setCurrentIndex(w.combo_project_resolution.findData("360p"))
            self.assertIn("25 积分", w.lbl_project_points_summary.text())

            # Batch-applying 720p via SegmentVisualBatchManagerDialog immediately updates credits & total!
            from views.segment_multi_select_dialog import SegmentVisualBatchManagerDialog
            mgr = SegmentVisualBatchManagerDialog(w)
            try:
                # Select rows 0, 1, 2 and apply 720p -> 3*15 + 2*5 = 55 pts
                mgr._ensure_has_selection = lambda: [0, 1, 2]
                idx_720 = mgr.combo_batch_res.findData("720p")
                self.assertGreater(idx_720, 0)
                mgr.combo_batch_res.setCurrentIndex(idx_720)
                mgr._on_apply_batch_res(idx_720)
                self.assertIn("15分", w.table_segments.item(0, 3).text())
                self.assertIn("15分", w.table_segments.item(2, 3).text())
                self.assertIn("5分", w.table_segments.item(3, 3).text())
                self.assertIn("55 积分", w.lbl_project_points_summary.text())
                # Card display info reflects exact credit cost too
                _, _, _, card_dur_0 = mgr.get_segment_display_badges(0, w.project_model.spanish_segments[0])
                _, _, _, card_dur_3 = mgr.get_segment_display_badges(3, w.project_model.spanish_segments[3])
                self.assertIn("15分", card_dur_0)
                self.assertIn("360p", card_dur_3)
                self.assertIn("5分", card_dur_3)
            finally:
                mgr.close()
        finally:
            w.close()

    def test_g_batch_generate_tab_360p_summary_and_packing(self):
        from services.plugin_server import PluginServer
        from views.batch_generate_tab import BatchGenerateTabWidget
        from views.project_detail.batch_export_dialog import BatchExportDialog

        ps = PluginServer(port=0)
        parent_w = QWidget()
        parent_w.workspace_dir = str(self.ws_dir)
        parent_w.config_manager = self.cm
        tab = BatchGenerateTabWidget(ps, parent=parent_w)
        try:
            imgs = [
                {"path": str(self.ws_dir / f"img_{i}.png"), "prompt": f"p{i}", "duration": 5}
                for i in range(10)
            ]
            proj = tab.model.create_project(
                "Batch360CostTest",
                imgs,
                model="omni_1_2_flash",
                duration=5,
                points_cost=50,
                resolution="360p",
            )
            tab.current_project = proj
            tab.refresh_resolution_control()
            tab.sb_points.setValue(50)
            idx_dur = tab.cb_duration.findData(5)
            if idx_dur >= 0:
                tab.cb_duration.setCurrentIndex(idx_dur)
            tab.render_table()
            self.assertIn("5分", tab.table.item(0, 3).text())
            self.assertIn("360p", tab.table.item(0, 3).text())
            self.assertIn("50 积分", tab.lbl_batch_points_summary.text())

            # export_batch_json packs all 10x 5s@360p into ONE single 50-pt batch!
            captured = {}

            def _fake_exec(dlg_self):
                captured["batches"] = dlg_self.batches
                captured["points"] = [dlg_self.get_batch_points(b) for b in dlg_self.batches]
                return 0

            with patch.object(BatchExportDialog, "exec", _fake_exec):
                tab.export_batch_json()

            self.assertEqual(len(captured["batches"]), 1)
            self.assertEqual(len(captured["batches"][0]), 10)
            self.assertEqual(captured["points"], [50])

            # Switch to 720p -> immediately refreshes to 150 积分
            proj["resolution"] = "720p"
            tab.render_table()
            self.assertIn("15分", tab.table.item(0, 3).text())
            self.assertIn("150 积分", tab.lbl_batch_points_summary.text())
        finally:
            tab.close()
            parent_w.close()
            ps.stop()


if __name__ == "__main__":
    unittest.main()
