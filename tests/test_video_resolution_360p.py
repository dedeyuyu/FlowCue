# -*- coding: utf-8 -*-
"""End-to-end tests for per-segment / project / global 360p & 720p video resolution support."""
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

from models.config_manager import ConfigManager
from models.project_model import ProjectModel
from models.batch_model import BatchProjectModel
from models.template_manager import TemplateManager
from services.batch_planner import compute_project_batches
from services.mcp_core import FlowCueMCPCore
from services.mcp_server import FlowCueMCPDispatcher, get_mcp_tools_schema


class TestVideoResolutionCoreAndMcp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.ws_dir = self.tmp_dir / "workspace"
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        self.projects_root = self.tmp_dir / "projects"
        self.projects_root.mkdir(parents=True, exist_ok=True)
        self.cm = ConfigManager(self.ws_dir)
        self.cm.base_path = str(self.projects_root)
        self.cm.project_workspaces = [
            {"id": "ws_default", "name": "默认", "base_path": str(self.projects_root)}
        ]
        self.cm.active_workspace_id = "ws_default"
        self.cm.save()

    def tearDown(self):
        self._tmp.cleanup()

    def test_defaults_remain_720p_and_round_trip(self):
        cm_fresh = ConfigManager(self.ws_dir)
        self.assertEqual(cm_fresh.default_video_resolution, "720p")
        self.assertEqual(cm_fresh.default_head_720p_count, 3)
        self.assertEqual(ConfigManager.to_flow_resolution_code("720p"), "VIDEO_RESOLUTION_720P")
        self.assertEqual(ConfigManager.to_flow_resolution_code("360p"), "VIDEO_RESOLUTION_360P")

        cm_fresh.default_video_resolution = "head_720p"
        cm_fresh.default_head_720p_count = 4
        cm_fresh.save()

        cm_reloaded = ConfigManager(self.ws_dir)
        self.assertEqual(cm_reloaded.default_video_resolution, "head_720p")
        self.assertEqual(cm_reloaded.default_head_720p_count, 4)

        cm_reloaded.reset_to_defaults()
        self.assertEqual(cm_reloaded.default_video_resolution, "720p")
        self.assertEqual(cm_reloaded.default_head_720p_count, 3)

    def test_resolution_precedence_global_project_and_segment(self):
        pdir = self.projects_root / "01_TestRes"
        pdir.mkdir(parents=True, exist_ok=True)
        pm = ProjectModel(pdir)
        pm.spanish_segments = [{"text": f"Segment {i}", "length": 10, "duration": 4} for i in range(6)]
        pm.save()

        # 1) Default global = all 720p
        got = [ConfigManager.resolve_segment_resolution(s, i, pm, self.cm) for i, s in enumerate(pm.spanish_segments)]
        self.assertEqual(got, ["720p"] * 6)

        # 2) Global = head_720p (first 3 segments 720p, rest 360p)
        self.cm.default_video_resolution = "head_720p"
        self.cm.default_head_720p_count = 3
        got = [ConfigManager.resolve_segment_resolution(s, i, pm, self.cm) for i, s in enumerate(pm.spanish_segments)]
        self.assertEqual(got, ["720p", "720p", "720p", "360p", "360p", "360p"])

        # 3) Project override = all 360p (overrides global head_720p)
        pm.selected_resolution = "360p"
        got = [ConfigManager.resolve_segment_resolution(s, i, pm, self.cm) for i, s in enumerate(pm.spanish_segments)]
        self.assertEqual(got, ["360p"] * 6)

        # 4) Project override = head_720p (first 2 segments 720p, rest 360p) + per-segment explicit overrides
        pm.selected_resolution = "head_720p"
        pm.head_720p_count = 2
        pm.spanish_segments[0]["resolution"] = "360p"  # explicit downgrade
        pm.spanish_segments[4]["resolution"] = "720p"  # explicit upgrade
        pm.save()

        pm_reloaded = ProjectModel(pdir)
        self.assertEqual(pm_reloaded.selected_resolution, "head_720p")
        self.assertEqual(pm_reloaded.head_720p_count, 2)
        got = [ConfigManager.resolve_segment_resolution(s, i, pm_reloaded, self.cm) for i, s in enumerate(pm_reloaded.spanish_segments)]
        self.assertEqual(got, ["360p", "720p", "360p", "360p", "720p", "360p"])

    def test_batch_planner_emits_per_segment_flow_resolution_codes(self):
        pdir = self.projects_root / "02_MixedBatches"
        (pdir / "downloads").mkdir(parents=True, exist_ok=True)
        (pdir / "downloads" / "img1.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        pm = ProjectModel(pdir)
        pm.project_id = "02_MixedBatches"
        pm.selected_resolution = "head_720p"
        pm.head_720p_count = 3
        pm.spanish_segments = [
            {"text": f"Hola mundo numero {i}", "length": 20, "duration": 4, "image_name": "img1.png"}
            for i in range(5)
        ]
        pm.spanish_segments[4]["resolution"] = "720p"
        pm.save()

        tm = TemplateManager(self.ws_dir)
        if not tm.templates:
            tm.add_template("DefaultTpl", "Speak: {spanish_text} {camera_motion}")
        pm.selected_template_id = tm.templates[0]["id"]
        pm.save()
        res = compute_project_batches(pm, pdir, tm, self.cm)
        self.assertFalse(res.get("error"))
        flat = [t for b in res["batches"] for t in b]
        flat.sort(key=lambda t: t["_original_index"])
        self.assertEqual(
            [t["resolution"] for t in flat],
            [
                "VIDEO_RESOLUTION_720P",
                "VIDEO_RESOLUTION_720P",
                "VIDEO_RESOLUTION_720P",
                "VIDEO_RESOLUTION_360P",
                "VIDEO_RESOLUTION_720P",
            ],
        )
        self.assertEqual(
            ConfigManager.format_resolution_summary(flat),
            "混合（720p × 4 + 360p × 1）",
        )

    def test_mcp_project_and_batch_resolution_round_trip(self):
        core = FlowCueMCPCore(self.ws_dir)
        dispatcher = FlowCueMCPDispatcher(core)
        tools = {t["name"]: t for t in get_mcp_tools_schema()}
        self.assertIn("selected_resolution", tools["flowcue_update_project_segments"]["inputSchema"]["properties"])
        seg_props = tools["flowcue_update_project_segments"]["inputSchema"]["properties"]["segment_updates"]["items"]["properties"]
        self.assertIn("resolution", seg_props)
        self.assertIn("resolution", tools["flowcue_create_batch_project"]["inputSchema"]["properties"])

        def call(name, args):
            return dispatcher._tool_handlers[name](args)

        created = call("flowcue_create_project", {
            "col1_name": "AIResTest",
            "segments": [
                {"text": "Uno", "duration": 4},
                {"text": "Dos", "duration": 4},
                {"text": "Tres", "duration": 4},
                {"text": "Cuatro", "duration": 4},
            ],
            "selected_resolution": "head_720p",
            "head_720p_count": 2,
        })
        pid = created["project_id"]
        self.assertEqual(created["selected_resolution"], "head_720p")
        self.assertEqual(created["head_720p_count"], 2)
        self.assertEqual(
            [s["effective_resolution"] for s in created["segments"]],
            ["720p", "720p", "360p", "360p"],
        )

        updated = call("flowcue_update_project_segments", {
            "project_id": pid,
            "selected_resolution": "360p",
            "segment_updates": [
                {"index": 0, "resolution": "720p"},
                {"index": 3, "resolution": "720p"},
            ],
        })
        self.assertEqual(updated["selected_resolution"], "360p")
        self.assertEqual(
            [s["effective_resolution"] for s in updated["segments"]],
            ["720p", "360p", "360p", "720p"],
        )

        # Clear explicit override on index 0 via empty string
        cleared = call("flowcue_update_project_segments", {
            "project_id": pid,
            "segment_updates": [{"index": 0, "resolution": ""}],
        })
        self.assertEqual(cleared["segments"][0]["resolution"], "")
        self.assertEqual(cleared["segments"][0]["effective_resolution"], "360p")

        # Batch project MCP round-trip via dispatcher
        bp = call("flowcue_create_batch_project", {
            "name": "BatchResTest",
            "resolution": "head_720p",
            "head_720p_count": 1,
            "items": [
                {"image_path": "a.png", "prompt": "p1"},
                {"image_path": "b.png", "prompt": "p2"},
                {"image_path": "c.png", "prompt": "p3", "resolution": "720p"},
            ],
        })
        items = bp["project"]["items"]
        self.assertEqual([it["effective_resolution"] for it in items], ["720p", "360p", "720p"])

        bp2 = call("flowcue_update_batch_project", {
            "project_id_or_name": "BatchResTest",
            "resolution": "720p",
            "item_updates": [{"index": 1, "resolution": "360p"}],
        })
        self.assertEqual(
            [it["effective_resolution"] for it in bp2["project"]["items"]],
            ["720p", "360p", "720p"],
        )


class TestVideoResolutionGuiAndHosted(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.ws_dir = self.tmp_dir / "workspace"
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        self.projects_root = self.tmp_dir / "projects"
        self.projects_root.mkdir(parents=True, exist_ok=True)
        self.cm = ConfigManager(self.ws_dir)
        self.cm.base_path = str(self.projects_root)
        self.cm.save()
        self.tm = TemplateManager(self.ws_dir)

    def tearDown(self):
        self._tmp.cleanup()

    def test_settings_dialog_resolution_policy_ui(self):
        from views.settings_dialog import SettingsDialog
        dlg = SettingsDialog(self.cm, embedded=True)
        self.assertEqual(dlg.combo_default_resolution.currentData(), "720p")
        self.assertFalse(dlg.spin_default_head_720p.isVisibleTo(dlg))

        idx_head = dlg.combo_default_resolution.findData("head_720p")
        self.assertGreaterEqual(idx_head, 0)
        dlg.combo_default_resolution.setCurrentIndex(idx_head)
        dlg.spin_default_head_720p.setValue(3)
        self.assertTrue(dlg.spin_default_head_720p.isVisibleTo(dlg))

        ok = dlg.apply_to_config(save_disk=True, show_message=False)
        self.assertTrue(ok)
        self.assertEqual(self.cm.default_video_resolution, "head_720p")
        self.assertEqual(self.cm.default_head_720p_count, 3)
        dlg.close()

    def test_project_detail_and_hosted_sync(self):
        from views.project_detail_widget import ProjectDetailWidget
        from views.hosted.run_mixin import RunMixin

        pdir = self.projects_root / "03_GuiRes"
        (pdir / "downloads").mkdir(parents=True, exist_ok=True)
        pm = ProjectModel(pdir)
        pm.project_id = "03_GuiRes"
        pm.spanish_segments = [
            {"text": "First sentence here", "length": 19, "duration": 4},
            {"text": "Second sentence here", "length": 20, "duration": 4},
            {"text": "Third sentence here", "length": 19, "duration": 4},
            {"text": "Fourth sentence here", "length": 20, "duration": 4, "rework_constraints": "Keep mic steady."},
        ]
        pm.save()

        w = ProjectDetailWidget()
        w.set_config_manager(self.cm)
        w.set_template_manager(self.tm)
        w.set_project(pdir)

        # Switch project policy to head_720p with N=2
        idx_head = w.combo_project_resolution.findData("head_720p")
        w.combo_project_resolution.setCurrentIndex(idx_head)
        w.spin_project_head_720p.setValue(2)
        self.assertNotIn("360p", w.table_segments.item(0, 3).text())
        self.assertNotIn("360p", w.table_segments.item(1, 3).text())
        self.assertIn("360p", w.table_segments.item(2, 3).text())
        self.assertIn("360p", w.table_segments.item(3, 3).text())

        # Override row 3 individually to 720p via property panel
        w.table_segments.setCurrentCell(3, 0)
        w.on_table_selection_changed(w.table_segments.item(3, 0), None)
        idx_720 = w.combo_prop_resolution.findData("720p")
        w.combo_prop_resolution.setCurrentIndex(idx_720)
        self.assertEqual(w.project_model.spanish_segments[3]["resolution"], "720p")
        self.assertNotIn("360p", w.table_segments.item(3, 3).text())
        self.assertIn("⚙️", w.table_segments.item(3, 0).text())

        # Verify HostedRunMixin._sync_latest_project_presets syncs resolution & preserves rework_constraints
        class DummyMW:
            def __init__(self, cm, tm):
                self.config_manager = cm
                self.template_manager = tm

        class DummyHosted(RunMixin):
            def __init__(self, cm, tm):
                self.mw = DummyMW(cm, tm)
                self.logs = []

            def _log(self, msg):
                self.logs.append(msg)

            def _points_of(self, t):
                return self.mw.config_manager.get_points_for_duration(t.get("duration", 4), model=t.get("model"))

        hosted = DummyHosted(self.cm, self.tm)
        batches = [
            {
                "project_path": str(pdir),
                "tasks": [
                    {"segment_index": i + 1, "prompt": "", "duration": 4}
                    for i in range(4)
                ],
                "images": [],
            }
        ]
        hosted._sync_latest_project_presets(batches)
        tasks = batches[0]["tasks"]
        self.assertEqual(
            [t["resolution"] for t in tasks],
            [
                "VIDEO_RESOLUTION_720P",
                "VIDEO_RESOLUTION_720P",
                "VIDEO_RESOLUTION_360P",
                "VIDEO_RESOLUTION_720P",
            ],
        )
        self.assertIn("Keep mic steady.", tasks[3]["prompt"])
        w.close()


if __name__ == "__main__":
    unittest.main()
