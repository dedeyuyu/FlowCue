# -*- coding: utf-8 -*-
"""
End-to-end automated tests for Singing Story Mode (歌曲主唱资产 × 唱歌剧情闭环):
  1. GptImageModel.set_project_song_asset archives song into 02_资产库_Batch1/歌曲资产/, probes duration,
     persists in project_intake.json, and rename_project rebases song_asset.path seamlessly.
  2. StoryFlow-4 analyze_song_timeline.py analyzes real FFmpeg-generated audio + Spanish lyrics and outputs
     accurate 10~20s recommended Muse segments snapped to phrase boundaries.
  3. build_stage_prompt injects Singing Story Mode instructions in Step 6 & Step 8 when song_asset is present,
     and stays untouched for normal non-singing projects.
  4. FlowCueMCPCore.prepare_story_project auto-inherits song_asset from matching GPT project intake and locks
     edit_notes.json bgm_config.mode == "song_lead".
  5. story_edit_engine.render_story_edit_plan renders a real MP4 with a 3s lead song + 3s spoken outro,
     muting original audio during the singing window [0..3s] while preserving spoken outro [3..6s].
  6. StoryReviewWidget displays mode="song_lead" at 100% volume without clamping to 60%.
"""
import importlib.util
import json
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

from PyQt6.QtWidgets import QApplication

from models.gpt_image_model import GptImageModel, SONG_ASSET_SUBDIR
from models.story_edit_notes import load_project_edit_notes, normalize_bgm_config
from services.agy_stage_prompts import (
    STAGE_EDIT_AND_MERGE_VIDEO,
    STAGE_PLAN_STORY_VIDEOS,
    build_stage_prompt,
)
from services.ffmpeg_helper import FFmpegHelper
from services.mcp_core import FlowCueMCPCore
from services.story_edit_engine import parse_edit_plan, render_story_edit_plan


def _ensure_qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def _gen_wav_tone(path: Path, dur_s: float, freq: int = 440, amplitude: float = 4.0):
    ff = FFmpegHelper.get_ffmpeg_path()
    cmd = [
        ff, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={dur_s}",
        "-af", f"volume={amplitude}",
        "-ar", "48000", "-ac", "2",
        str(path),
    ]
    subprocess.run(cmd, check=True)


def _gen_video_clip(path: Path, dur_s: float, color: str, freq: int):
    ff = FFmpegHelper.get_ffmpeg_path()
    cmd = [
        ff, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s=360x640:r=24:d={dur_s}",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={dur_s}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-shortest",
        str(path),
    ]
    subprocess.run(cmd, check=True)


def _measure_segment_mean_db(media_path: Path, start_s: float, dur_s: float) -> float:
    import re
    ff = FFmpegHelper.get_ffmpeg_path()
    cmd = [
        ff, "-hide_banner", "-ss", f"{start_s:.2f}", "-t", f"{dur_s:.2f}",
        "-i", str(media_path), "-vn", "-af", "volumedetect", "-f", "null", "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"mean_volume:\s*(-?[0-9.]+)\s*dB", res.stderr or "")
    return float(m.group(1)) if m else -99.0


class TestSongAssetWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _ensure_qapp()

    def test_1_gpt_song_asset_archive_and_rename_rebase(self):
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            data_dir = tp / "data"
            gpt_root = tp / "gpt_root"
            data_dir.mkdir()
            gpt_root.mkdir()

            song_src = tp / "cumpleanos_mama.wav"
            _gen_wav_tone(song_src, 4.0, freq=520)

            gm = GptImageModel(data_dir)
            gm.set_projects_root_dir(str(gpt_root))
            proj_old = "T000201-陈新-待分析-2026-12-21"
            gm.ensure_project_structure(proj_old)

            sa = gm.set_project_song_asset(
                proj_old,
                str(song_src),
                title="天堂生日歌",
                lyrics="[Verse 1]\nMamá, yo solita calenté el arroz.",
                start_s=0.0,
                mute_original_audio=True,
                orig_ambient_volume=0.0,
            )
            self.assertTrue(sa["exists"])
            self.assertGreater(sa["duration_s"], 3.5)
            self.assertIn(SONG_ASSET_SUBDIR, sa["path"])
            self.assertTrue(Path(sa["path"]).is_file())

            # Rename project -> song_asset.path must rebase into new folder
            res = gm.rename_project(proj_old, short_title="小女孩唱生日歌", date_str="2026-12-21")
            new_name = res["new_project_name"]
            sa_after = gm.get_project_song_asset(new_name)
            self.assertTrue(sa_after["exists"])
            self.assertIn(new_name, sa_after["path"])
            self.assertTrue(Path(sa_after["path"]).is_file())

    def test_2_analyze_song_timeline_script(self):
        script_path = Path(
            r"C:\Users\DYcomputer\.gemini\config\skills\StoryFlow-4-双引擎视频编排\scripts\analyze_song_timeline.py"
        )
        self.assertTrue(script_path.is_file())
        spec = importlib.util.spec_from_file_location("analyze_song_timeline", script_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            # Create a 34-second test song: 2s silence + 14s tone + 2s silence + 16s tone
            ff = FFmpegHelper.get_ffmpeg_path()
            song_p = tp / "test_song_34s.wav"
            cmd = [
                ff, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=2",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=14",
                "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=2",
                "-f", "lavfi", "-i", "sine=frequency=587:duration=16",
                "-filter_complex", "[0:a][1:a][2:a][3:a]concat=n=4:v=0:a=1[a]",
                "-map", "[a]", str(song_p),
            ]
            subprocess.run(cmd, check=True)

            lyrics = (
                "主歌一（Verse 1）\n"
                "Mamá, yo solita calenté el arroz, 妈妈，我自己热好了米饭\n"
                "tu plato te lo dejé, mamá, con amor.\n"
                "副歌（Chorus）\n"
                "Hoy es tu día, tu cumpleaños, mamá.\n"
                "Daría todo por oír que me llamas.\n"
            )
            out = mod.analyze_song(song_p, lyrics_text=lyrics, start_offset=0.0)
            self.assertAlmostEqual(out["duration_s"], 34.0, delta=0.5)
            self.assertEqual(out["lyric_line_count"], 4)
            self.assertEqual(out["aligned_lyrics"][0]["text"], "Mamá, yo solita calenté el arroz")
            segs = out["recommended_muse_segments"]
            self.assertGreaterEqual(len(segs), 2)
            self.assertTrue(all(10 <= s["duration"] <= 20 for s in segs))
            self.assertEqual(sum(s["duration"] for s in segs), 34)

    def test_3_stage_prompts_and_mcp_auto_inherit_song_lead(self):
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            data_dir = tp / "data"
            gpt_root = tp / "gpt_root"
            story_root = tp / "story_root"
            for d in (data_dir, gpt_root, story_root):
                d.mkdir()

            song_src = tp / "lead_song.wav"
            _gen_wav_tone(song_src, 5.0, freq=440)

            core = FlowCueMCPCore(data_dir, notify_ui=False)
            cm = core._cm()
            cm.story_root_dir = str(story_root)
            cm.save()
            gm = core._gim()
            gm.set_projects_root_dir(str(gpt_root))

            pname = "T000202-陈新-小女孩唱歌-2026-12-21"
            gm.ensure_project_structure(pname)
            sa = gm.set_project_song_asset(pname, str(song_src), title="生日歌", lyrics="Hoy es tu día, mamá.")

            # Step 6 prompt with song_asset must include Singing Story Mode + analyze_song_timeline.py
            p6_song = build_stage_prompt(
                STAGE_PLAN_STORY_VIDEOS,
                {"project_name": pname, "project_dir": str(gm.get_project_dir(pname)), "intake": gm.load_project_intake(pname)},
            )
            self.assertIn("唱歌剧情模式", p6_song)
            self.assertIn("analyze_song_timeline.py", p6_song)
            self.assertIn("Hoy es tu día, mamá.", p6_song)

            # Normal project without song_asset must NOT inject Singing Story Mode
            p6_normal = build_stage_prompt(
                STAGE_PLAN_STORY_VIDEOS,
                {"project_name": "普通故事", "project_dir": str(tp), "intake": {}},
            )
            self.assertNotIn("analyze_song_timeline.py", p6_normal)

            # Step 8 prompt mentions song_lead priority
            p8 = build_stage_prompt(STAGE_EDIT_AND_MERGE_VIDEO, {"project_name": pname, "story_project_dir": str(story_root / pname), "song_asset": sa})
            self.assertIn('role="song_lead"', p8)

            # prepare_story_project without explicit song_asset auto-inherits from matching GPT project!
            res = core.prepare_story_project(
                project_name=pname,
                story_root_dir=str(story_root),
                auto_number=False,
                default_platform="muse",
                segments=[{"name": "EP01_SEG01_0-12s_12s_主歌", "platform": "muse", "duration": 12, "prompt": "test"}],
            )
            self.assertTrue(res.get("song_asset_bound"))
            notes = load_project_edit_notes(res["dir"], pname)
            bgm_cfg = normalize_bgm_config(notes.get("bgm_config"))
            self.assertEqual(bgm_cfg["mode"], "song_lead")
            self.assertEqual(bgm_cfg["volume"], 1.0)
            self.assertFalse(bgm_cfg["ducking"])
            self.assertTrue(bgm_cfg["song_mute_original"])
            self.assertEqual(Path(bgm_cfg["bgm_path"]).resolve(), Path(sa["path"]).resolve())

    def test_4_render_song_lead_mutes_singing_and_keeps_outro_speech(self):
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            proj_dir = tp / "demo_song_story"
            (proj_dir / "videos").mkdir(parents=True)
            (proj_dir / "merged").mkdir(parents=True)

            # Clip 1 (0..3s singing video with loud 300Hz original audio)
            # Clip 2 (3..6s spoken outro video with loud 880Hz original audio)
            c1 = proj_dir / "videos" / "01_唱歌段.mp4"
            c2 = proj_dir / "videos" / "02_结尾口播.mp4"
            lead_song = tp / "lead_3s.wav"
            _gen_video_clip(c1, 3.0, "navy", freq=300)
            _gen_video_clip(c2, 3.0, "darkgreen", freq=880)
            # Make lead song 3.0s at realistic loudness (~-12 dB), ending cleanly at 3.0s
            _gen_wav_tone(lead_song, 3.0, freq=660, amplitude=4.0)

            plan = {
                "project_dir": str(proj_dir),
                "hw_accel": False,
                "auto_lufs": {"enabled": False},
                "color": {"enabled": False},
                "watermark": {"enabled": False},
                "clips": [
                    {"source": str(c1), "role": "story"},
                    {"source": str(c2), "role": "oral"},
                ],
                "bgm_tracks": [
                    {
                        "path": str(lead_song),
                        "role": "song_lead",
                        "start_s": 0.0,
                        "volume": 1.0,
                        "ducking": False,
                        "loop": False,
                        "replace_original_audio": True,
                        "orig_audio_volume": 0.0,
                        "fade_in_s": 0.1,
                        "fade_out_s": 0.2,
                    }
                ],
            }
            norm = parse_edit_plan(plan)
            self.assertEqual(norm["bgm_tracks"][0]["role"], "song_lead")
            self.assertFalse(norm["bgm_tracks"][0]["loop"])
            self.assertFalse(norm["bgm_tracks"][0]["ducking"])
            self.assertTrue(norm["bgm_tracks"][0]["replace_original_audio"])

            summary = render_story_edit_plan(plan)
            out_mp4 = Path(summary["output_path"])
            self.assertTrue(out_mp4.is_file())
            info = FFmpegHelper.get_media_info(out_mp4)
            self.assertAlmostEqual(float(info["duration"]), 6.0, delta=0.4)

            # Both [0.5..2.5s] (lead song) AND [3.5..5.5s] (spoken outro) must be clearly audible (> -25 dB)
            db_song = _measure_segment_mean_db(out_mp4, 0.5, 2.0)
            db_outro = _measure_segment_mean_db(out_mp4, 3.5, 2.0)
            self.assertGreater(db_song, -25.0, f"Lead song window too quiet: {db_song} dB")
            self.assertGreater(db_outro, -25.0, f"Spoken outro window should retain original speech: {db_outro} dB")

            # Verify original audio was ACTUALLY muted inside [0..3s]: render same clips with a SILENT lead song
            silent_song = tp / "silent_3s.wav"
            _gen_wav_tone(silent_song, 3.0, freq=660, amplitude=0.0)
            plan2 = dict(plan)
            plan2["output_path"] = str(proj_dir / "merged" / "verify_mute_gate.mp4")
            plan2["bgm_tracks"] = [dict(plan["bgm_tracks"][0], path=str(silent_song))]
            summary2 = render_story_edit_plan(plan2)
            out_mp4_2 = Path(summary2["output_path"])
            db_muted_win = _measure_segment_mean_db(out_mp4_2, 0.5, 2.0)
            db_kept_outro = _measure_segment_mean_db(out_mp4_2, 3.5, 2.0)
            self.assertLess(db_muted_win, -65.0, f"Singing window original audio was NOT muted! Got {db_muted_win} dB")
            self.assertGreater(db_kept_outro, -25.0, f"Spoken outro after song ended was wrongly muted! Got {db_kept_outro} dB")

    def test_5_story_review_widget_song_lead_ui(self):
        from views.story_review_widget import StoryReviewWidget

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            song_p = tp / "my_song.mp3"
            song_p.write_bytes(b"ID3" + b"\x00" * 512)
            w = StoryReviewWidget()
            w._apply_bgm_config_to_ui({
                "mode": "song_lead",
                "bgm_path": str(song_p),
                "bgm_title": "生日歌",
                "volume": 1.0,
                "ducking": False,
                "song_duration_s": 96.0,
            })
            self.assertEqual(w.combo_bgm_mode.currentData(), "song_lead")
            self.assertEqual(w.spin_bgm_vol.value(), 100)
            self.assertFalse(w.chk_bgm_ducking.isChecked())
            self.assertIn("主唱歌曲", w.lbl_bgm_selected.text())
            self.assertIn("1:36", w.lbl_bgm_selected.text())
            w.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
