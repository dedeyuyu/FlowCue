# -*- coding: utf-8 -*-
"""
端到端回归测试：项目管理 → 视频对比与核对页的按钮精简 & 往前/往后补录子片段（11-前 / 11-后）全链路。

覆盖范围：
1. ProjectModel.insert_sub_segment：
   - 在 21 段工程的第 11 段前后插入 `11-前`、`11-后` 及二次补录 `11-后2`；
   - 验证原有 `01`..`21` 的 `segment_key` 与自动解析图片绑定冻结不漂移；
   - 验证子片段完全继承锚点片段的 `image_name`、`end_image_name`、`template_id`、`motion_id`、`mode`；
   - 验证子片段仅按新文本重新计算 `length` 与 `duration`，状态清零并落盘。
2. VideoChecker：
   - 严格验证 `is_matching_video_file` 双向零误判（`11-前.mp4`/`11-后.mp4`/`11-后2.mp4` 绝不误匹配 `11` 或 `2`，`11.mp4` 绝不误匹配 `11-后`）；
   - 验证 `check_project_videos`、`relocate_found_videos`、`delete_segment_video_files` 对 `11-前.mp4` / `11-后.mp4` 独立精确归位与删除（不影响 `11.mp4`/`12.mp4`）。
3. batch_planner.compute_project_batches：
   - 已有 `01.mp4`..`21.mp4` 在盘，仅缺 `11-前.mp4` / `11-后.mp4` 时，自动跳过 21 个已完成片段，仅导出 `11-前` / `11-后`，且 `download_path`、`segment_no`、图片、模板、运镜、重算时长完全准确。
4. VideoCompareWidget（离屏 PyQt6）：
   - 验证已移除「替换 / 重新核对本段」与「标记待删」；
   - 验证「🗑️ 直接删除」「✅ 标记无误」「↩ 取消核对」「⬅️ 往前加片段」「➡️ 往后加片段」按钮存在且文案精准；
   - 验证 `_build_splice_plan()` 严格按 `... → 10 → 11-前 → 11 → 11-后 → 12 → ...` 顺序及各自独立气口入/出点输出；
   - 若本机 FFmpeg 可用，真实生成微小测试 mp4 并执行 `VideoSpliceService.splice_project_videos`，验证成片与 SRT 字幕按 `10 → 11-前 → 11 → 11-后 → 12` 准确拼接。
"""
import os
import subprocess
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
from models.template_manager import TemplateManager
from services.batch_planner import compute_project_batches
from services.video_checker import VideoChecker


def _make_21_seg_project(base_dir: Path) -> tuple[Path, ProjectModel, ConfigManager, TemplateManager]:
    proj_dir = base_dir / "01_test_oral_project-flow"
    dl_dir = proj_dir / "downloads"
    vid_dir = dl_dir / "videos"
    vid_dir.mkdir(parents=True, exist_ok=True)

    # Create sample images (01.jpg .. 21.jpg)
    for i in range(1, 22):
        (dl_dir / f"{i:02d}.jpg").write_bytes(b"\xff\xd8\xff\xe0dummyjpg")

    cm = ConfigManager(base_dir / "config.json")
    cm.load()
    tm_dir = base_dir / "templates_store"
    tm_dir.mkdir(parents=True, exist_ok=True)
    tm = TemplateManager(tm_dir)
    tm.templates = [
        {"id": "tpl_global", "name": "全局口播", "content": "Speak: {spanish_text} {camera_motion}"},
        {"id": "tpl_seg11", "name": "11号专用模板", "content": "Special11: {spanish_text} {camera_motion}"},
    ]
    tm.motions = [
        {"id": "mot_global", "name": "默认静止", "content": "static shot"},
        {"id": "mot_seg11", "name": "11号推进", "content": "slow push in"},
    ]

    model = ProjectModel(proj_dir)
    model.project_id = proj_dir.name
    model.col1_name = "test_oral_project"
    model.selected_template_id = "tpl_global"
    model.selected_motion_id = "mot_global"
    model.spanish_segments = []
    for i in range(1, 22):
        seg = {
            "text": f"Segmento numero {i:02d} con texto normal para prueba de voz en espanol",
            "length": 62,
            "duration": 5,
            "image_name": "" if i != 11 else "11.jpg",
            "end_image_name": "11.jpg" if i == 11 else "",
            "template_id": "tpl_seg11" if i == 11 else "",
            "motion_id": "mot_seg11" if i == 11 else "",
            "mode": "VIDEO_REFERENCES" if i == 11 else "VIDEO_FRAMES",
            "copied": True,
            "completed": True,
            "checked": True,
            "cut_in": 0.25,
            "cut_out": 4.75,
            "video_duration": 5.0,
        }
        if i == 11:
            seg["mode_overridden"] = True
        model.spanish_segments.append(seg)
    model.save()

    # Create non-empty video files 01.mp4 .. 21.mp4
    for i in range(1, 22):
        (vid_dir / f"{i:02d}.mp4").write_bytes(b"FAKE_MP4_DATA_" + f"{i:02d}".encode("ascii") * 64)

    return proj_dir, model, cm, tm


class TestSubSegmentInsert(unittest.TestCase):
    def test_01_model_insert_before_after_and_inheritance(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir, model, cm, _tm = _make_21_seg_project(Path(tmp))

            # 1) Insert AFTER segment 11 (index 10)
            short_after_text = "Hola a todos!"  # cleaned -> "Hola a todos" (12 chars -> 3s)
            idx_after, seg_after = model.insert_sub_segment(
                anchor_index=10,
                direction="after",
                raw_text=short_after_text,
                config_manager=cm,
            )
            self.assertEqual(idx_after, 11)
            self.assertEqual(seg_after["segment_key"], "11-后")
            self.assertEqual(seg_after["text"], "Hola a todos")
            self.assertEqual(seg_after["length"], len("Hola a todos"))
            self.assertEqual(seg_after["duration"], cm.get_duration_for_length(len("Hola a todos"), is_edge=False))
            # Inherited from segment 11
            self.assertEqual(seg_after["image_name"], "11.jpg")
            self.assertEqual(seg_after["end_image_name"], "11.jpg")
            self.assertEqual(seg_after["template_id"], "tpl_seg11")
            self.assertEqual(seg_after["motion_id"], "mot_seg11")
            self.assertEqual(seg_after["mode"], "VIDEO_REFERENCES")
            self.assertTrue(seg_after.get("mode_overridden"))
            self.assertFalse(seg_after["copied"])
            self.assertFalse(seg_after["completed"])
            self.assertFalse(seg_after["checked"])

            # 2) Insert BEFORE segment 11 (still at index 10!)
            long_before_text = (
                "Esta es una frase complementaria un poco mas larga para verificar que la duracion se recalcula bien"
            )
            idx_before, seg_before = model.insert_sub_segment(
                anchor_index=10,
                direction="before",
                raw_text=long_before_text,
                config_manager=cm,
            )
            self.assertEqual(idx_before, 10)
            self.assertEqual(seg_before["segment_key"], "11-前")
            self.assertEqual(seg_before["image_name"], "11.jpg")
            self.assertEqual(seg_before["template_id"], "tpl_seg11")
            self.assertEqual(seg_before["motion_id"], "mot_seg11")
            self.assertEqual(
                seg_before["duration"],
                cm.get_duration_for_length(len(seg_before["text"]), is_edge=False),
            )
            self.assertGreater(seg_before["duration"], seg_after["duration"])

            # 3) Insert a second AFTER sub-segment relative to 11 (now at index 11) -> disambiguated to "11-后2"
            idx_after2, seg_after2 = model.insert_sub_segment(
                anchor_index=11,
                direction="after",
                raw_text="Segunda parte final",
                config_manager=cm,
            )
            self.assertEqual(seg_after2["segment_key"], "11-后2")
            self.assertEqual(idx_after2, 12)

            # Verify exact persisted order and that 12..21 NEVER shifted keys or images!
            reloaded = ProjectModel(proj_dir)
            keys = [ProjectModel.get_segment_key(s, i) for i, s in enumerate(reloaded.spanish_segments)]
            self.assertEqual(len(keys), 24)
            self.assertEqual(keys[9:15], ["10", "11-前", "11", "11-后2", "11-后", "12"])
            self.assertEqual(keys[-1], "21")
            # Segment 12 (at list index 14) still maps to 12.jpg and 12.mp4!
            self.assertEqual(reloaded.spanish_segments[14]["image_name"], "12.jpg")
            self.assertEqual(ProjectModel.get_segment_video_filename(reloaded.spanish_segments[14], 14), "12.mp4")

    def test_02_video_checker_strict_isolation_relocate_and_delete(self):
        # Unit checks on regex isolation
        self.assertTrue(VideoChecker.is_matching_video_file("11.mp4", 11))
        self.assertTrue(VideoChecker.is_matching_video_file("11.mp4", "11"))
        self.assertFalse(VideoChecker.is_matching_video_file("11-前.mp4", 11))
        self.assertFalse(VideoChecker.is_matching_video_file("11-后.mp4", 11))
        self.assertFalse(VideoChecker.is_matching_video_file("11-后2.mp4", 11))
        self.assertFalse(VideoChecker.is_matching_video_file("11-后2.mp4", 2))
        self.assertFalse(VideoChecker.is_matching_video_file("11.mp4", "11-后"))
        self.assertFalse(VideoChecker.is_matching_video_file("11-前.mp4", "11-后"))
        self.assertTrue(VideoChecker.is_matching_video_file("11-后.mp4", "11-后"))
        self.assertTrue(VideoChecker.is_matching_video_file("11-后 (1).mp4", "11-后"))
        self.assertFalse(VideoChecker.is_matching_video_file("11-后2.mp4", "11-后"))
        self.assertTrue(VideoChecker.is_matching_video_file("11-后2.mp4", "11-后2"))
        self.assertTrue(VideoChecker.is_matching_video_file("03-前.mp4", "03-前"))
        self.assertTrue(VideoChecker.is_matching_video_file("3-前.mp4", "03-前"))
        self.assertFalse(VideoChecker.is_matching_video_file("03-前.mp4", "03"))
        self.assertFalse(VideoChecker.is_matching_video_file("106.mp4", 6))

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proj_dir, model, cm, _tm = _make_21_seg_project(base)
            model.insert_sub_segment(10, "before", "Parte inicial faltante", cm)
            model.insert_sub_segment(11, "after", "Parte final faltante", cm)

            # Before generating 11-前 / 11-后: 21 already_in_target, 2 missing
            rep1 = VideoChecker.check_project_videos(model, proj_dir, base_storage_path=base)
            self.assertEqual(rep1["total_segments"], 23)
            self.assertEqual(rep1["already_count"], 21)
            self.assertEqual(rep1["missing_count"], 2)
            self.assertEqual(rep1["segments_detail"][10]["label"], "11-前")
            self.assertEqual(rep1["segments_detail"][10]["download_name"], "11-前.mp4")
            self.assertFalse(rep1["segments_detail"][10]["found"])
            self.assertEqual(rep1["segments_detail"][11]["label"], "11")
            self.assertTrue(rep1["segments_detail"][11]["found"])
            self.assertEqual(rep1["segments_detail"][12]["label"], "11-后")
            self.assertFalse(rep1["segments_detail"][12]["found"])

            # Simulate browser downloading 11-后.mp4 into Flow/<project_id>/
            pre_dir = base / "Flow" / model.project_id
            pre_dir.mkdir(parents=True, exist_ok=True)
            (pre_dir / "11-后.mp4").write_bytes(b"NEW_SUB_VIDEO_AFTER" * 100)

            rep2 = VideoChecker.check_project_videos(model, proj_dir, base_storage_path=base)
            self.assertEqual(rep2["pending_count"], 1)
            self.assertEqual(rep2["missing_count"], 1)
            self.assertFalse(rep2["segments_detail"][10]["found"])  # 11-前 still missing
            self.assertTrue(rep2["segments_detail"][12]["found"])
            self.assertFalse(rep2["segments_detail"][12]["already_in_target"])

            # Relocate 11-后.mp4 -> downloads/videos/11-后.mp4
            rel = VideoChecker.relocate_found_videos(rep2)
            self.assertEqual(rel["moved_count"], 1)
            self.assertTrue((proj_dir / "downloads" / "videos" / "11-后.mp4").is_file())
            self.assertTrue((proj_dir / "downloads" / "videos" / "11.mp4").is_file())

            # Deleting 11-后 MUST delete ONLY 11-后.mp4 and keep 11.mp4 & 12.mp4 untouched!
            del_res = VideoChecker.delete_segment_video_files(model, proj_dir, [12], base_storage_path=base)
            self.assertEqual(del_res["deleted_count"], 1)
            self.assertFalse((proj_dir / "downloads" / "videos" / "11-后.mp4").exists())
            self.assertTrue((proj_dir / "downloads" / "videos" / "11.mp4").exists())
            self.assertTrue((proj_dir / "downloads" / "videos" / "12.mp4").exists())

    def test_03_batch_planner_exports_only_missing_sub_segments(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proj_dir, model, cm, tm = _make_21_seg_project(base)
            model.insert_sub_segment(10, "before", "Hola inicio", cm)
            model.insert_sub_segment(11, "after", "Y eso es todo amigos", cm)

            res = compute_project_batches(model, proj_dir, tm, cm)
            self.assertFalse(res.get("error"))
            self.assertEqual(res["skipped"], 21)
            exported = [t for b in res["batches"] for t in b]
            self.assertEqual(len(exported), 2)

            by_no = {t["segment_no"]: t for t in exported}
            self.assertIn("11-前", by_no)
            self.assertIn("11-后", by_no)
            for key, task in by_no.items():
                self.assertTrue(task["download_path"].endswith(f"{key}.mp4"))
                self.assertEqual(task["image_name"], "11.jpg")
                self.assertIn("Special11:", task["prompt"])
                self.assertIn("slow push in", task["prompt"])
                self.assertEqual(task["mode"], "VIDEO_REFERENCES")
                self.assertEqual(task["duration"], cm.get_duration_for_length(task["_text_len"], is_edge=False))

    def test_04_video_compare_widget_buttons_and_splice_order(self):
        from PyQt6.QtWidgets import QApplication
        from views.video_compare_widget import VideoCompareWidget
        from services.ffmpeg_helper import FFmpegHelper
        from services.video_splice_service import VideoSpliceService

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proj_dir, model, cm, _tm = _make_21_seg_project(base)
            model.insert_sub_segment(10, "before", "Inicio de once", cm)
            model.insert_sub_segment(11, "after", "Final de once", cm)

            # Place video files for 11-前 and 11-后 with distinct cut points
            vid_dir = proj_dir / "downloads" / "videos"
            (vid_dir / "11-前.mp4").write_bytes(b"FAKE_BEFORE" * 64)
            (vid_dir / "11-后.mp4").write_bytes(b"FAKE_AFTER" * 64)
            model.spanish_segments[10]["cut_in"] = 0.10
            model.spanish_segments[10]["cut_out"] = 1.90
            model.spanish_segments[10]["video_duration"] = 2.0
            model.spanish_segments[12]["cut_in"] = 0.15
            model.spanish_segments[12]["cut_out"] = 1.85
            model.spanish_segments[12]["video_duration"] = 2.0
            model.save()

            w = VideoCompareWidget()
            w.config_manager = cm
            # Action-bar cleanup & new buttons check
            self.assertIsNone(w.btn_extract_single)
            self.assertIsNone(w.btn_mark_delete)
            self.assertEqual(w.btn_delete_single_now.text(), "🗑️ 直接删除")
            self.assertEqual(w.btn_mark_checked.text(), "✅ 标记无误")
            self.assertIsNotNone(w.btn_mark_unchecked)
            self.assertEqual(w.btn_add_seg_before.text(), "⬅️ 往前加片段")
            self.assertEqual(w.btn_add_seg_after.text(), "➡️ 往后加片段")

            w.set_project(model, proj_dir, config_manager=cm)
            app.processEvents()

            self.assertEqual(w.list_segments.count(), 23)
            self.assertTrue(w.list_segments.item(10).text().startswith("11-前 "))
            self.assertTrue(w.list_segments.item(11).text().startswith("11 "))
            self.assertTrue(w.list_segments.item(12).text().startswith("11-后 "))

            plan = w._build_splice_plan()
            self.assertEqual(len(plan), 23)
            self.assertEqual([p["seg_label"] for p in plan[9:14]], ["10", "11-前", "11", "11-后", "12"])
            self.assertEqual([Path(p["video_path"]).name for p in plan[9:14]], [
                "10.mp4", "11-前.mp4", "11.mp4", "11-后.mp4", "12.mp4",
            ])
            self.assertAlmostEqual(plan[10]["cut_in"], 0.10)
            self.assertAlmostEqual(plan[10]["cut_out"], 1.90)
            self.assertAlmostEqual(plan[12]["cut_in"], 0.15)
            self.assertAlmostEqual(plan[12]["cut_out"], 1.85)
            w.close()

            # Optional real FFmpeg splice verification (3-clip subset: 11-前 -> 11 -> 11-后)
            ffmpeg_exe = FFmpegHelper.get_ffmpeg_path()
            if ffmpeg_exe and Path(ffmpeg_exe).exists():
                real_dir = base / "real_splice"
                real_vids = real_dir / "downloads" / "videos"
                real_vids.mkdir(parents=True, exist_ok=True)
                clips = [("11-前", "Parte uno", 0.1, 0.8), ("11", "Parte dos", 0.1, 0.9), ("11-后", "Parte tres", 0.1, 0.7)]
                real_plan = []
                for idx_c, (lbl, txt, ci, co) in enumerate(clips):
                    mp4_p = real_vids / f"{lbl}.mp4"
                    cmd = [
                        str(ffmpeg_exe), "-y",
                        "-f", "lavfi", "-i", "color=c=black:s=160x284:d=1.2:r=25",
                        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=1.2",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                        str(mp4_p),
                    ]
                    cp = subprocess.run(cmd, capture_output=True, timeout=30)
                    self.assertEqual(cp.returncode, 0, msg=cp.stderr.decode("utf-8", errors="ignore"))
                    real_plan.append({
                        "segment_index": idx_c,
                        "seq_num": idx_c + 1,
                        "seg_label": lbl,
                        "video_path": str(mp4_p),
                        "text": txt,
                        "cut_in": ci,
                        "cut_out": co,
                        "video_duration": 1.2,
                        "words": [],
                    })
                out_mp4 = real_dir / "merged_output" / "test_成片.mp4"
                ok, info = VideoSpliceService.splice_single_project_plan(
                    segments_plan=real_plan,
                    output_video_path=out_mp4,
                    project_path=real_dir,
                )
                self.assertTrue(ok, msg=str(info))
                self.assertTrue(out_mp4.is_file() and out_mp4.stat().st_size > 1000)
                srt_path = Path(info["srt_path"])
                self.assertTrue(srt_path.is_file())
                srt_content = srt_path.read_text(encoding="utf-8")
                pos1 = srt_content.find("Parte uno")
                pos2 = srt_content.find("Parte dos")
                pos3 = srt_content.find("Parte tres")
                self.assertTrue(0 <= pos1 < pos2 < pos3, msg=f"SRT order mismatch:\n{srt_content}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
