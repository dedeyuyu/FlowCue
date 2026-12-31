# -*- coding: utf-8 -*-
"""
Unit & end-to-end verification tests for:
1. FFmpegHelper H.264 hardware encoder argument builders (NVENC / Intel QSV / AMD AMF / Windows MF / CPU libx264)
2. Live FFmpeg hardware encoder smoke-test detection on this machine
3. VideoSpliceService redundant scale/pad/fps bypass, NTFS hardlink staging & encoder-scoped cache signatures
4. Intra-project parallel clip trimming + chronological SRT/word timeline order + automatic CPU fallback
"""
import os
import sys
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.ffmpeg_helper import FFmpegHelper, _SUBPROCESS_FLAGS
from services.video_splice_service import VideoSpliceService


def test_1_encoder_args_and_filter_and_hardlink():
    enc, args = FFmpegHelper.build_h264_encode_args("h264_qsv")
    assert enc == "h264_qsv" and "-global_quality" in args and "nv12" in args

    enc, args = FFmpegHelper.build_h264_encode_args("h264_mf")
    assert enc == "h264_mf" and "-rate_control" in args and "nv12" in args

    enc, args = FFmpegHelper.build_h264_encode_args("h264_nvenc")
    assert enc == "h264_nvenc" and "-cq" in args

    enc, args = FFmpegHelper.build_h264_encode_args("libx264", threads=4)
    assert enc == "libx264" and "veryfast" in args and "-threads" in args and "4" in args

    # Same size & fps -> skip scale/pad/fps
    vf_same = VideoSpliceService._build_clip_vf_filter(720, 1280, 30, src_width=720, src_height=1280, src_fps=29.97)
    assert "scale=" not in vf_same and "pad=" not in vf_same and "fps=" not in vf_same, vf_same
    assert "setpts=PTS-STARTPTS" in vf_same and "setsar=1" in vf_same

    # Different resolution -> keep scale + pad + fps
    vf_diff = VideoSpliceService._build_clip_vf_filter(1080, 1920, 30, src_width=720, src_height=1280, src_fps=24.0)
    assert "scale=1080:1920" in vf_diff and "pad=1080:1920" in vf_diff and "fps=30" in vf_diff, vf_diff

    with tempfile.TemporaryDirectory() as tmp:
        p1 = Path(tmp) / "src.mp4"
        p2 = Path(tmp) / "dst.mp4"
        p1.write_bytes(b"0" * 1024)
        VideoSpliceService._link_or_copy_clip(p1, p2)
        assert p2.exists() and os.path.samefile(str(p1), str(p2)), "Expected zero-copy hardlink on same volume"

        sig_cpu = VideoSpliceService.compute_clip_cache_signature(p1, 0.1, 2.5, 720, 1280, 30.0, encoder="libx264")
        sig_qsv = VideoSpliceService.compute_clip_cache_signature(p1, 0.1, 2.5, 720, 1280, 30.0, encoder="h264_qsv")
        assert sig_cpu != sig_qsv, "Hardware & CPU cache signatures must not collide"

    print("PASS - Test 1: Encoder args, filter skip, hardlink & cache signature isolation")


def test_2_live_parallel_splice_and_hw_fallback():
    if not FFmpegHelper.is_available():
        print("SKIP - Test 2: FFmpeg not available on this host")
        return

    FFmpegHelper.clear_cache()
    t0 = time.monotonic()
    detected = FFmpegHelper.get_preferred_h264_encoder(force_refresh=True)
    probe_ms = int((time.monotonic() - t0) * 1000)
    print(f"INFO - Detected H.264 encoder: {detected} ({FFmpegHelper.describe_encoder(detected)}) in {probe_ms}ms")

    ffmpeg_bin = FFmpegHelper.get_ffmpeg_path()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        clips = []
        for idx in range(4):
            clip_p = tmp_dir / f"seg_{idx + 1:02d}.mp4"
            color = ["red", "green", "blue", "yellow"][idx]
            cmd = [
                ffmpeg_bin, "-y", "-v", "error",
                "-f", "lavfi", "-i", f"color=c={color}:s=360x640:r=30:d=1.2",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.2",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k",
                str(clip_p),
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_SUBPROCESS_FLAGS)
            assert res.returncode == 0 and clip_p.exists(), f"Failed to make synthetic clip {idx}: {res.stderr}"
            clips.append(clip_p)

        plan = [
            {
                "seq_num": i + 1,
                "seg_label": f"{i + 1:02d}",
                "video_path": str(clips[i]),
                "text": f"Segment number {i + 1}",
                "cut_in": 0.1,
                "cut_out": 1.0,
                "video_duration": 1.2,
                "words": [{"word": f"Word{i + 1}", "start": 0.2, "end": 0.8}],
            }
            for i in range(4)
        ]

        out_mp4 = tmp_dir / "out" / "parallel_merged.mp4"
        t_start = time.monotonic()
        ok, info = VideoSpliceService.splice_single_project_plan(
            segments_plan=plan,
            output_video_path=out_mp4,
            project_path=tmp_dir,
        )
        elapsed = time.monotonic() - t_start
        assert ok, f"Parallel splice failed: {info}"
        assert out_mp4.exists() and out_mp4.stat().st_size > 1024
        assert info["total_clips"] == 4
        assert info["encoder"] == detected
        assert info["clip_workers"] >= 2
        srt_text = out_mp4.with_suffix(".srt").read_text(encoding="utf-8")
        pos = [srt_text.find(f"Segment number {i + 1}") for i in range(4)]
        assert all(p >= 0 for p in pos) and pos == sorted(pos), f"SRT out of order: {srt_text}"
        print(f"PASS - Test 2A: Parallel splice of 4 clips succeeded with {detected} (workers={info['clip_workers']}, {elapsed:.2f}s)")

        # Verify automatic CPU fallback if a broken hardware encoder is requested
        out_fb = tmp_dir / "out_fb" / "fallback_merged.mp4"
        with patch.object(FFmpegHelper, "get_preferred_h264_encoder", return_value="h264_nvenc"):
            # Force h264_nvenc to fail on systems without NVENC (or mock build_h264_encode_args to invalid codec)
            orig_build = FFmpegHelper.build_h264_encode_args

            def fake_build(enc_name=None, **kw):
                if not kw.get("force_cpu") and enc_name == "h264_nvenc":
                    return "h264_nvenc", ["-c:v", "nonexistent_fake_hw_codec"]
                return orig_build(enc_name, **kw)

            with patch.object(FFmpegHelper, "build_h264_encode_args", side_effect=fake_build):
                ok_fb, info_fb = VideoSpliceService.splice_single_project_plan(
                    segments_plan=plan[:2],
                    output_video_path=out_fb,
                    project_path=tmp_dir,
                )
        assert ok_fb and out_fb.exists(), f"CPU fallback failed: {info_fb}"
        print("PASS - Test 2B: Automatic fallback to CPU libx264 veryfast verified")


def test_3_short_output_stem_and_long_folder_splice():
    """Verifies output stems stay <= 60 chars, '_工程' avoids duplicating long names, and legacy lookup works."""
    long_url_proj = (
        "14_依依-男青年-连续三个夜晚睡前这样-邓羽-2026-12-24[T009639]"
        "_httpswww.instagram.comreelDg2erIIAAZaknvt=MW83YTlr-flow"
    )
    stem = VideoSpliceService.make_safe_output_stem(long_url_proj, max_chars=60)
    assert stem.endswith("_成片"), f"Expected _成片 suffix, got {stem}"
    assert len(stem) <= 60, f"Stem too long ({len(stem)}): {stem}"
    assert "instagram" not in stem.lower() and "https" not in stem.lower(), f"URL tail not stripped: {stem}"
    assert stem.endswith("-flow_成片"), f"Expected preserved -flow tag: {stem}"

    # Pure over-long name without URL tail still truncates strictly <= 60 chars
    pure_long = "15_测试超长项目名称_" + ("非常长的主题标题内容" * 10)
    stem2 = VideoSpliceService.make_safe_output_stem(pure_long, max_chars=60)
    assert stem2.endswith("_成片") and len(stem2) <= 60, f"Overlong stem not capped: len={len(stem2)} {stem2}"

    # End-to-end splice inside a 110+ char folder simulating real IG URL project path
    with tempfile.TemporaryDirectory() as td:
        proj_dir = Path(td) / long_url_proj
        clip_dir = proj_dir / "downloads" / "videos"
        clip_dir.mkdir(parents=True, exist_ok=True)
        clip = clip_dir / "01.mp4"
        ffmpeg_bin = FFmpegHelper.get_ffmpeg_path()
        res = subprocess.run(
            [
                ffmpeg_bin, "-y", "-v", "error",
                "-f", "lavfi", "-i", "color=c=blue:s=360x640:r=30:d=1.2",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.2",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k",
                str(clip),
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_SUBPROCESS_FLAGS,
        )
        assert res.returncode == 0 and clip.exists(), f"Failed to make clip: {res.stderr}"
        out_mp4 = proj_dir / "merged_output" / f"{stem}.mp4"
        ok, info = VideoSpliceService.splice_single_project_plan(
            segments_plan=[{
                "segment_index": 0,
                "seq_num": 1,
                "seg_label": "01",
                "video_path": str(clip),
                "text": "Prueba corta",
                "cut_in": 0.1,
                "cut_out": 1.0,
                "video_duration": 1.2,
                "words": [{"word": "Prueba", "start": 0.2, "end": 0.5}],
            }],
            output_video_path=out_mp4,
            project_path=proj_dir,
        )
        assert ok and out_mp4.is_file(), f"Long-folder splice failed: {info}"
        assert Path(info["engineering_dir"]).name == "_工程", f"Expected short _工程 dir: {info['engineering_dir']}"
        resolved = VideoSpliceService.resolve_manifest_path(out_mp4.parent, output_video_path=out_mp4, proj_name=long_url_proj)
        assert resolved is not None and resolved.is_file(), "resolve_manifest_path failed for _工程"
        print(f"PASS - Test 3: Short stem ({len(stem)} chars) & long-folder splice OK -> {stem}.mp4")


if __name__ == "__main__":
    test_1_encoder_args_and_filter_and_hardlink()
    test_2_live_parallel_splice_and_hw_fallback()
    test_3_short_output_stem_and_long_folder_splice()
    print("\nALL SPLICE HW ACCEL TESTS PASSED.")
