# -*- coding: utf-8 -*-
"""
Regression tests for non-shifting R-新增 story segment insertion & locked video_stem anti-shift protection.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from models.story_project_model import (
    STORY_PLATFORM_MUSE,
    build_clean_video_stem,
    format_r_new_short_badge,
    insert_story_segment,
    is_r_new_segment_name,
    next_r_new_segment_name,
    save_project_meta,
    scan_story_project,
)
from services.story_video_service import adopt_downloaded_videos_for_project


def _make_4seg_story_project(root: Path) -> Path:
    proj = root / "T999001-Test-防串位测试-2026-12-31"
    vdir = proj / "videos"
    vdir.mkdir(parents=True, exist_ok=True)
    save_project_meta(proj, {"default_platform": STORY_PLATFORM_MUSE})

    segs = [
        ("EP01_SC01_SEG01_0-10s_10s_开场", "01_开场.mp4"),
        ("EP01_SC01_SEG02_10-20s_10s_起誓", "02_起誓.mp4"),
        ("EP01_SC02_SEG03_20-30s_10s_炫富", "03_炫富.mp4"),
        ("EP01_SC03_SEG04_30-40s_10s_结尾", "04_结尾.mp4"),
    ]
    for sname, mp4 in segs:
        sdir = proj / sname
        sdir.mkdir()
        (sdir / f"{sname}.txt").write_text(f"Prompt for {sname}\n", encoding="utf-8")
        (vdir / mp4).write_bytes(b"FAKE_MP4_DATA_" * 1024)
    return proj


class TestStoryRNewInsert(unittest.TestCase):
    def test_01_helpers(self):
        self.assertTrue(is_r_new_segment_name("R-新增-1"))
        self.assertTrue(is_r_new_segment_name("R-新增-2_开场补拍"))
        self.assertTrue(is_r_new_segment_name("R-新增"))
        self.assertFalse(is_r_new_segment_name("EP01_SC01_SEG01_0-10s_10s_开场"))
        self.assertEqual(format_r_new_short_badge("R-新增-1_开场补拍"), "R1")
        self.assertEqual(format_r_new_short_badge("R-新增-12"), "R12")
        self.assertEqual(build_clean_video_stem("R-新增-1_开场补拍", 3), "R-新增-1_开场补拍")
        self.assertEqual(build_clean_video_stem("R-新增-2", 1), "R-新增-2")
        self.assertEqual(build_clean_video_stem("EP01_SC01_SEG01_0-10s_10s_开场", 1), "01_开场")

    def test_02_insert_top_and_middle_never_shifts_existing_videos(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = _make_4seg_story_project(root)
            ref_img = root / "sample.png"
            ref_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 128)

            # Initial scan: 4/4 complete
            p0 = scan_story_project(proj)
            self.assertEqual(p0["total_segments"], 4)
            self.assertEqual(p0["completed_segments"], 4)

            # 1) Insert BEFORE segment 1 (at very top!) with label, prompt, and ref image
            r1 = insert_story_segment(
                proj,
                anchor_seg_name="EP01_SC01_SEG01_0-10s_10s_开场",
                position="before",
                title="前置钩子",
                prompt="开场大雨特写镜头",
                duration=12,
                platform=STORY_PLATFORM_MUSE,
                input_source="assets",
                ref_images=[ref_img],
            )
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["seg_name"], "R-新增-1_前置钩子")
            self.assertEqual(r1["video_filename"], "R-新增-1_前置钩子.mp4")
            self.assertEqual(r1["insert_index"], 0)
            self.assertEqual(r1["frozen_count"], 4)
            self.assertEqual(r1["copied_images"], 1)

            p1 = scan_story_project(proj)
            self.assertEqual(p1["total_segments"], 5)
            # CRITICAL: All 4 existing videos MUST still be detected as completed!
            self.assertEqual(p1["completed_segments"], 4)
            self.assertEqual(p1["pending_segments"], 1)
            self.assertEqual([s["clean_stem"] for s in p1["segments"]], [
                "R-新增-1_前置钩子",
                "01_开场",
                "02_起誓",
                "03_炫富",
                "04_结尾",
            ])
            self.assertFalse(p1["segments"][0]["completed"])
            for i in range(1, 5):
                self.assertTrue(p1["segments"][i]["completed"], f"Existing seg {i} falsely went missing!")

            # 2) Insert BETWEEN segment 2 and segment 3 (empty title + empty prompt -> placeholder)
            r2 = insert_story_segment(
                proj,
                anchor_seg_name="EP01_SC01_SEG02_10-20s_10s_起誓",
                position="after",
                title="",
                prompt="",
                duration=10,
                platform=STORY_PLATFORM_MUSE,
            )
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["seg_name"], "R-新增-2")
            self.assertEqual(r2["insert_index"], 3)
            # Re-freezing must not overwrite already-frozen existing stems
            self.assertEqual(r2["frozen_count"], 0)

            p2 = scan_story_project(proj)
            self.assertEqual(p2["total_segments"], 6)
            self.assertEqual(p2["completed_segments"], 4)
            self.assertEqual([s["clean_stem"] for s in p2["segments"]], [
                "R-新增-1_前置钩子",
                "01_开场",
                "02_起誓",
                "R-新增-2",
                "03_炫富",
                "04_结尾",
            ])
            # Verify download adoption targets exact R-新增 filenames without touching 01..04
            dl_dir = root / "downloads" / proj.name
            dl_dir.mkdir(parents=True)
            (dl_dir / "R-新增-2.mp4").write_bytes(b"NEW_R2_MP4_" * 1024)
            moved, names = adopt_downloaded_videos_for_project(p2, [root / "downloads"], allow_flat_root=False)
            self.assertEqual(moved, 1)
            self.assertEqual(names, ["R-新增-2.mp4"])
            self.assertTrue((proj / "videos" / "R-新增-2.mp4").is_file())
            self.assertTrue((proj / "videos" / "03_炫富.mp4").is_file())

            p3 = scan_story_project(proj)
            self.assertEqual(p3["completed_segments"], 5)
            self.assertEqual(next_r_new_segment_name(proj), "R-新增-3")

    def test_03_review_widget_ui_tiles_cards_and_dialog(self):
        from PyQt6.QtWidgets import QApplication
        from views.story_review_widget import StoryReviewWidget, _InsertStorySegmentDialog

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            proj = _make_4seg_story_project(Path(tmp))
            insert_story_segment(
                proj,
                anchor_seg_name="EP01_SC01_SEG01_0-10s_10s_开场",
                position="before",
                title="补开场",
                prompt="test",
            )
            insert_story_segment(
                proj,
                anchor_seg_name="EP01_SC01_SEG02_10-20s_10s_起誓",
                position="after",
                title="",
                prompt="test2",
            )
            scanned = scan_story_project(proj)
            w = StoryReviewWidget()
            w.set_project(scanned, initial_seg_index=0)
            app.processEvents()

            # Verify buttons exist
            self.assertIn("R-新增", w.btn_insert_seg_before.text())
            self.assertIn("R-新增", w.btn_insert_seg_after.text())

            # Verify tile labels keep ordinary numbers intact: R1, 1, 2, R2, 3, 4
            tile_texts = [b.text() for b in w._seg_tile_buttons]
            self.assertEqual(tile_texts, ["R1", "1", "2", "R2", "3", "4"])

            # Verify card badges & insert button exist
            self.assertEqual(len(w._cards), 6)
            self.assertEqual(w._cards[0].btn_insert.text(), "➕ 插片段")
            self.assertEqual(w._cards[0].lbl_idx.text(), "R-新增-1_补开场")
            self.assertEqual(w._cards[1].lbl_idx.text(), "#01")
            self.assertEqual(w._cards[3].lbl_idx.text(), "R-新增-2")
            self.assertEqual(w._cards[4].lbl_idx.text(), "#03")

            # Verify dialog preview
            dlg = _InsertStorySegmentDialog(
                proj,
                anchor_seg_name="EP01_SC01_SEG02_10-20s_10s_起誓",
                position="after",
                default_platform=STORY_PLATFORM_MUSE,
            )
            dlg.edit_title.setText("过渡")
            app.processEvents()
            self.assertIn("R-新增-3_过渡", dlg.lbl_name_preview.text())
            dlg.close()
            w.cleanup()
            w.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
