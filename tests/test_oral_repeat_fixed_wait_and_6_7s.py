# -*- coding: utf-8 -*-
"""
Unit tests for v2.1.52 oral video enhancements:
1. Per-segment & project-level repeat generation (`-a/-b/-c`), planner expansion & VideoChecker relocation.
2. Quick Review repeat variant detection & one-click Keep Variant (rename + recycle bin siblings).
3. Config persistence for `prefer_6_7s_segments`, `use_fixed_wait_interval`, `fixed_wait_interval`.
4. DP-based `prefer_6_7s_segments` text segmentation favoring 6~7s segments.
5. Compact Flow plugin CSS (`table-layout: fixed`, zero `min-width: 980px`) & Fixed Wait JS pipeline markers.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from models.config_manager import ConfigManager
from models.project_model import ProjectModel
from models.template_manager import TemplateManager
from services.batch_planner import compute_project_batches
from services import quick_review_store as qrs
from services.text_processor import TextProcessor
from services.video_checker import VideoChecker


class TestOralRepeatFixedWaitAnd67s(unittest.TestCase):
    def test_config_persistence_for_new_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            cm = ConfigManager(Path(tmp))
            self.assertFalse(cm.prefer_6_7s_segments)
            self.assertFalse(cm.use_fixed_wait_interval)
            self.assertEqual(cm.fixed_wait_interval, 20)

            cm.prefer_6_7s_segments = True
            cm.use_fixed_wait_interval = True
            cm.fixed_wait_interval = 35
            cm.save()

            cm2 = ConfigManager(Path(tmp))
            self.assertTrue(cm2.prefer_6_7s_segments)
            self.assertTrue(cm2.use_fixed_wait_interval)
            self.assertEqual(cm2.fixed_wait_interval, 35)

            # Out-of-range clamp
            raw = json.loads((Path(tmp) / ".app_config.json").read_text(encoding="utf-8"))
            raw["fixed_wait_interval"] = 0
            (Path(tmp) / ".app_config.json").write_text(json.dumps(raw), encoding="utf-8")
            cm3 = ConfigManager(Path(tmp))
            self.assertEqual(cm3.fixed_wait_interval, 1)

    def test_prefer_6_7s_segmentation_favors_6_to_7s_and_respects_forced_splits(self):
        sample_es = (
            "Hoy quiero compartir contigo un mensaje muy especial que transformara tu dia por completo. "
            "Muchas veces sentimos que las cargas de la vida son demasiado pesadas para caminar solos, "
            "pero recuerda que en cada silencio siempre hay una luz esperando para guiarte con calma. "
            "/// "
            "Cuando te sientas cansado, respira profundo, confia en tu proceso y da un paso pequeno con fe. "
            "Las cosas buenas llegan en el momento exacto, incluso cuando piensas que nadie esta escuchando tu oracion."
        )
        with tempfile.TemporaryDirectory() as tmp:
            cm_67 = ConfigManager(Path(tmp))
            cm_67.min_segment_chars = 40
            cm_67.edge_extra_duration = 0
            cm_67.prefer_6_7s_segments = True

            segs = TextProcessor.segment_spanish_text(sample_es, config_manager=cm_67)
            self.assertGreaterEqual(len(segs), 4)
            # Check majority of segments fall into 6~7s duration
            in_67 = [s for s in segs if s["duration"] in (6, 7)]
            self.assertGreaterEqual(
                len(in_67) / len(segs),
                0.65,
                f"Expected >=65% 6-7s segments, got: {[(s['length'], s['duration']) for s in segs]}",
            )
            # Min chars strictly respected
            for s in segs:
                self.assertGreaterEqual(s["length"], 40)

    def test_repeat_count_planner_and_video_checker(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            proj = ws / "01_demo-flow"
            dl_dir = proj / "downloads"
            vid_dir = dl_dir / "videos"
            flow_dir = ws / "Flow" / "01_demo-flow"
            vid_dir.mkdir(parents=True)
            flow_dir.mkdir(parents=True)
            (dl_dir / "FC0001.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 32)

            cm = ConfigManager(ws)
            cm.max_batch_points = 100
            cm.use_fixed_wait_interval = True
            cm.fixed_wait_interval = 22
            tm = TemplateManager(ws)
            tpl_id = tm.templates[0]["id"] if tm.templates else ""

            pm = ProjectModel(proj)
            pm.project_id = "01_demo-flow"
            pm.index = 1
            pm.col1_name = "demo"
            pm.selected_template_id = tpl_id
            pm.default_repeat_count = 3
            pm.spanish_segments = [
                {"segment_key": "01", "text": "Hola mundo prueba uno dos tres cuatro cinco seis", "image_name": "FC0001.jpg", "repeat_count": 3},
                {"segment_key": "02", "text": "Segundo segmento normal sin repetir nada especial", "image_name": "FC0001.jpg"},
                {"segment_key": "03", "text": "Tercer segmento ya finalizado con archivo final", "image_name": "FC0001.jpg", "repeat_count": 2},
            ]
            pm.save()

            # Pre-populate 01-a.mp4 (partial repeat done) and finalized 03.mp4 (fully done)
            (vid_dir / "01-a.mp4").write_bytes(b"a" * 100)
            (vid_dir / "03.mp4").write_bytes(b"f" * 100)

            res = compute_project_batches(pm, proj, tm, cm, global_tpl_id=tpl_id)
            self.assertEqual(res["error"], "")
            tasks = [t for b in res["batches"] for t in b]
            seg_nos = [t["segment_no"] for t in tasks]
            # 01-a already exists so only 01-b, 01-c, and plain 02 are exported; 03 is skipped!
            self.assertEqual(seg_nos, ["01-b", "01-c", "02"])
            # Fixed wait propagated
            for t in tasks:
                self.assertTrue(t["use_fixed_wait"])
                self.assertEqual(t["fixed_wait_interval"], 22)

            # Put 01-b.mp4 and 01-c.mp4 in Flow pre-relocate folder -> VideoChecker must detect & relocate ALL of them
            (flow_dir / "01-b.mp4").write_bytes(b"b" * 100)
            (flow_dir / "01-c.mp4").write_bytes(b"c" * 100)
            # Ensure 01-a.mp4 does NOT falsely match finalized "01"
            self.assertFalse(VideoChecker.is_matching_video_file("01-a.mp4", "01"))
            self.assertTrue(VideoChecker.is_matching_video_file("01-a.mp4", "01-a"))
            self.assertFalse(VideoChecker.is_matching_video_file("01-b.mp4", "01-a"))

            report = VideoChecker.check_project_videos(pm, proj, base_storage_path=ws)
            self.assertEqual(report["pending_count"], 2)
            rel = VideoChecker.relocate_found_videos(report)
            self.assertEqual(rel["moved_count"], 2)
            self.assertTrue((vid_dir / "01-b.mp4").is_file())
            self.assertTrue((vid_dir / "01-c.mp4").is_file())

    def test_quick_review_detect_and_keep_repeat_variant(self):
        with tempfile.TemporaryDirectory() as tmp:
            suite = Path(tmp) / "01_test-flow"
            vid_dir = suite / "downloads" / "videos"
            vid_dir.mkdir(parents=True)
            (vid_dir / "01-a.mp4").write_bytes(b"A" * 64)
            (vid_dir / "01-b.mp4").write_bytes(b"B" * 64)
            (vid_dir / "01-c.mp4").write_bytes(b"C" * 64)
            (vid_dir / "02-b.mp4").write_bytes(b"X" * 64)
            (vid_dir / "03.mp4").write_bytes(b"Z" * 64)

            items = qrs.collect_suite_review_items(suite)
            by_name = {it["file_name"]: it for it in items}
            self.assertEqual(by_name["01-a.mp4"]["repeat_base"], "01")
            self.assertEqual(by_name["01-a.mp4"]["repeat_tag"], "-a")
            self.assertEqual(by_name["01-a.mp4"]["repeat_group_size"], 3)
            self.assertEqual(len(by_name["01-a.mp4"]["repeat_siblings"]), 2)
            self.assertEqual(by_name["02-b.mp4"]["repeat_base"], "02")
            self.assertEqual(by_name["02-b.mp4"]["repeat_tag"], "-b")
            self.assertEqual(by_name["03.mp4"]["repeat_tag"], "")

            # Save a note on 01-b before keeping 01-a
            qrs.save_suite_review_updates(suite, [{"item_key": "downloads/videos/01-b.mp4", "status": "rework", "note": "手抖"}])

            trashed = []

            def _fake_trash(fp):
                p = Path(fp)
                trashed.append(p.name)
                if p.exists():
                    p.unlink()
                return True, ""

            with mock.patch.object(qrs, "move_file_to_recycle_bin", side_effect=_fake_trash):
                res = qrs.keep_repeat_variant_and_clean_siblings(suite, vid_dir / "01-a.mp4")

            self.assertTrue(res["ok"])
            self.assertEqual(res["kept_name"], "01.mp4")
            self.assertTrue((vid_dir / "01.mp4").is_file())
            self.assertEqual((vid_dir / "01.mp4").read_bytes(), b"A" * 64)
            self.assertEqual(sorted(trashed), ["01-b.mp4", "01-c.mp4"])

            # Verify flowcue_review.json updated cleanly
            review_map = qrs.load_suite_review_map(suite)
            self.assertEqual(review_map["downloads/videos/01.mp4"]["status"], qrs.STATUS_APPROVED)
            self.assertNotIn("downloads/videos/01-a.mp4", review_map)
            self.assertNotIn("downloads/videos/01-b.mp4", review_map)
            self.assertNotIn("downloads/videos/01-c.mp4", review_map)

            # Single remaining 02-b.mp4 -> strip suffix -> 02.mp4
            with mock.patch.object(qrs, "move_file_to_recycle_bin", side_effect=_fake_trash):
                res2 = qrs.keep_repeat_variant_and_clean_siblings(suite, vid_dir / "02-b.mp4")
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["kept_name"], "02.mp4")
            self.assertTrue((vid_dir / "02.mp4").is_file())

    def test_extension_compact_css_and_fixed_wait_markers(self):
        ui_css = (ROOT / "extension" / "injects" / "ui.css").read_text(encoding="utf-8")
        ui_js = (ROOT / "extension" / "injects" / "ui.js").read_text(encoding="utf-8")

        self.assertNotIn("min-width: 980px", ui_css)
        self.assertIn("table-layout: fixed", ui_css)
        self.assertIn("#flow-settings-drawer.collapsed", ui_css)

        for tok in (
            "useFixedWait",
            "fixedWaitInterval",
            "cfg-use-fixed-wait",
            "cfg-fixed-wait",
            "btn-toggle-drawer",
            "pollSingleInFlightEntry",
            "useFixedWaitMode",
        ):
            self.assertIn(tok, ui_js)


if __name__ == "__main__":
    unittest.main()
