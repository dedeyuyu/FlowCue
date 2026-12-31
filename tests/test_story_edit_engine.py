# -*- coding: utf-8 -*-
"""
Unit & Integration Tests for FlowCue v1.7.0:
1. edit_plan parsing (trim / multi-trims / exclude_ranges / L-cut / mute / blur_boxes / color / BGM / ASS / watermark + videos/ write-protection)
2. Hardware H.264 encoder priority probing & fallback (nvenc -> qsv -> amf -> libx264) & auto_lufs gain computation
3. Global persistent edit rules (`story_global_edit_rules.json`) + GUI dialog roundtrip
4. MCP tools (`flowcue_get_edit_rules`, `flowcue_submit_story_edit_plan`, `flowcue_get_story_edit_job`, enhanced `flowcue_get_story_review_notes`) + real synthetic render with auto_lufs, blur_boxes, BGM sidechaincompress, ASS subtitles, transparent PNG watermark
5. GUI live render progress bar via MCPBridgeController + 「成品验收与复审」 status toggle & edit_notes.json persistence
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image
from PyQt6.QtWidgets import QApplication

from models.config_manager import ConfigManager
from models.story_edit_notes import (
    load_project_edit_notes,
    save_project_edit_notes,
    save_project_final_review,
    set_segment_note,
)
from models.story_edit_rules import (
    DEFAULT_GENERAL_INSTRUCTIONS_LIST,
    GLOBAL_EDIT_RULES_FILENAME,
    load_global_edit_rules,
    save_global_edit_rules,
)
from services.ffmpeg_helper import FFmpegHelper
from services.mcp_bridge_server import MCPBridgeController
from services.mcp_core import FlowCueMCPCore
from services.mcp_server import FlowCueMCPDispatcher
from services.story_edit_engine import (
    HW_ENCODER_PRIORITY,
    SW_FALLBACK_ENCODER,
    build_video_encoder_args,
    clear_encoder_cache,
    compute_auto_lufs_gains,
    detect_best_h264_encoder,
    normalize_blur_boxes,
    parse_edit_plan,
)
from views.story_edit_rules_dialog import StoryGlobalEditRulesDialog
from views.story_video_tab import StoryVideoTabWidget


def _make_test_clip(out_path: Path, *, duration: float = 2.0, color: str = "navy", freq: int = 440, volume: float = 0.5):
    ff = FFmpegHelper.get_ffmpeg_path()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ff, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s=540x960:d={duration:.2f}:r=24",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duration:.2f}:sample_rate=48000",
        "-af", f"volume={volume:.4f}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "128k",
        str(out_path),
    ]
    subprocess.run(cmd, check=True)


def _make_test_bgm(out_path: Path, *, duration: float = 3.0):
    ff = FFmpegHelper.get_ffmpeg_path()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ff, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"sine=frequency=220:duration={duration:.2f}:sample_rate=48000",
        "-c:a", "aac", "-b:a", "128k",
        str(out_path),
    ]
    subprocess.run(cmd, check=True)


def test_1_edit_plan_parsing_and_safety():
    with tempfile.TemporaryDirectory() as tmp:
        proj_dir = Path(tmp) / "01_测试故事"
        videos_dir = proj_dir / "videos"
        videos_dir.mkdir(parents=True)
        seg1_dir = proj_dir / "EP01_SEG01_10s"
        seg1_dir.mkdir()
        (seg1_dir / "prompt.txt").write_text("test prompt", encoding="utf-8")
        vid1 = videos_dir / "01_EP01_SEG01_10s.mp4"
        vid2 = videos_dir / "02_口播.mp4"
        vid1.write_bytes(b"\x00" * 20480)
        vid2.write_bytes(b"\x00" * 20480)

        wm_png = Path(tmp) / "watermark.png"
        Image.new("RGBA", (128, 128), (255, 255, 255, 160)).save(wm_png)
        bgm_mp3 = Path(tmp) / "bgm.m4a"
        bgm_mp3.write_bytes(b"\x00" * 4096)

        global_rules = {
            "watermark_enabled": True,
            "watermark_path": str(wm_png),
            "auto_lufs_enabled": True,
            "color_enhance_enabled": True,
            "color_saturation": 1.15,
            "color_contrast": 1.06,
            "hw_accel_enabled": True,
        }

        raw_plan = {
            "project_dir": str(proj_dir),
            "clips": [
                {
                    "id": "story_1",
                    "source": "01_EP01_SEG01_10s.mp4",
                    "source_duration": 10.0,
                    "trims": [[0.5, 4.0], [5.5, 9.5]],
                    "blur_boxes": [
                        [1.0, 3.0, 800, 100, 250, 90, 22],
                        [6.0, 8.0, 0.1, 0.2, 0.2, 0.1, 15],  # normalized coords
                    ],
                    "l_cut": {"audio_tail_out_s": 0.4},
                },
                {
                    "id": "oral_2",
                    "source": str(vid2),
                    "source_duration": 8.0,
                    "role": "oral",
                    "trim": [0.2, 7.5],
                    "mute": False,
                    "gain_db": 2.5,
                    "l_cut": {"audio_lead_in_s": 0.2},
                },
                {
                    "id": "silent_3",
                    "source": str(vid2),
                    "source_duration": 8.0,
                    "exclude_ranges": [[2.0, 4.0]],
                    "mute": True,
                },
            ],
            "bgm_tracks": [{"path": str(bgm_mp3), "start_s": 0.0, "volume": 0.12, "ducking": True}],
            "subtitles": {"ass_content": "[Script Info]\nScriptType: v4.00+\n"},
        }

        parsed = parse_edit_plan(raw_plan, global_rules=global_rules, probe_media=False)
        assert parsed["width"] == 1080 and parsed["height"] == 1920 and parsed["fps"] == 24
        assert Path(parsed["output_path"]).parent.name == "merged"
        assert Path(parsed["output_path"]).name == "01_测试故事_AI精剪成片.mp4"
        assert parsed["watermark"]["enabled"] is True
        assert parsed["color"]["saturation"] == 1.15 and parsed["color"]["contrast"] == 1.06
        assert parsed["subtitles"]["enabled"] is True
        assert len(parsed["bgm_tracks"]) == 1

        # story_1 splits into 2 clips, oral_2 = 1 clip, silent_3 splits into 2 clips => 5 clips
        assert len(parsed["clips"]) == 5
        c0, c1, c2, c3, c4 = parsed["clips"]
        assert c0["id"] == "story_1_p1" and c0["start_s"] == 0.5 and c0["end_s"] == 4.0
        assert len(c0["blur_boxes"]) == 1 and abs(c0["blur_boxes"][0]["t0"] - 0.5) < 0.01
        assert c1["id"] == "story_1_p2" and c1["l_cut"]["audio_tail_out_s"] == 0.4
        assert len(c1["blur_boxes"]) == 1 and c1["blur_boxes"][0]["x"] == 108  # 0.1 * 1080
        assert c2["id"] == "oral_2" and c2["role"] == "oral" and c2["gain_db"] == 2.5
        assert c2["l_cut"]["audio_lead_in_s"] == 0.2
        assert c3["mute"] is True and c3["auto_lufs"] is False and c3["end_s"] == 2.0
        assert c4["mute"] is True and c4["start_s"] == 4.0 and c4["end_s"] == 8.0

        # Box clamping safety
        clamped = normalize_blur_boxes([[0.0, 2.0, 1050, 1900, 400, 300, 999]], 1080, 1920)
        assert len(clamped) == 1
        b = clamped[0]
        assert b["x"] + b["w"] <= 1080 and b["y"] + b["h"] <= 1920 and b["sigma"] <= 60.0

        # Safety guard: NEVER allow writing into videos/
        try:
            parse_edit_plan(
                {"project_dir": str(proj_dir), "output_path": str(videos_dir / "overwrite.mp4"), "clips": [str(vid1)]},
                probe_media=False,
            )
            assert False, "Expected ValueError when output_path is inside videos/"
        except ValueError as exc:
            assert "videos/" in str(exc) or "安全拦截" in str(exc)

    print("PASS - Test 1: edit_plan parsing (trim/trims/exclude/L-cut/blur_boxes/color/wm/BGM) & videos/ safety guard")


def test_2_hw_encoder_probing_fallback_and_auto_lufs():
    clear_encoder_cache()

    # 1) NVENC wins first when available
    order_seen = []

    def probe_nvenc_ok(enc):
        order_seen.append(enc)
        return (enc == "h264_nvenc", "ok" if enc == "h264_nvenc" else "no")

    r1 = detect_best_h264_encoder(prefer_hw=True, probe_fn=probe_nvenc_ok)
    assert r1["encoder"] == "h264_nvenc" and r1["hw_accelerated"] is True
    assert order_seen == ["h264_nvenc"]

    # 2) NVENC fails -> falls through to QSV
    order_seen.clear()

    def probe_qsv_ok(enc):
        order_seen.append(enc)
        return (enc == "h264_qsv", "")

    r2 = detect_best_h264_encoder(prefer_hw=True, probe_fn=probe_qsv_ok)
    assert r2["encoder"] == "h264_qsv" and r2["hw_accelerated"] is True
    assert order_seen == ["h264_nvenc", "h264_qsv"]

    # 3) NVENC + QSV fail -> falls through to AMF
    order_seen.clear()

    def probe_amf_ok(enc):
        order_seen.append(enc)
        return (enc == "h264_amf", "")

    r3 = detect_best_h264_encoder(prefer_hw=True, probe_fn=probe_amf_ok)
    assert r3["encoder"] == "h264_amf" and r3["hw_accelerated"] is True
    assert order_seen == list(HW_ENCODER_PRIORITY)

    # 4) All HW fail -> falls back to libx264 -preset veryfast
    order_seen.clear()
    r4 = detect_best_h264_encoder(prefer_hw=True, probe_fn=lambda enc: (order_seen.append(enc) or False, "unavailable"))
    assert r4["encoder"] == SW_FALLBACK_ENCODER and r4["hw_accelerated"] is False
    assert order_seen == list(HW_ENCODER_PRIORITY)
    args_sw = build_video_encoder_args(r4["encoder"])
    assert "libx264" in args_sw and "veryfast" in args_sw

    # 5) prefer_hw=False skips HW completely
    r5 = detect_best_h264_encoder(prefer_hw=False, probe_fn=lambda enc: (True, ""))
    assert r5["encoder"] == "libx264" and r5["hw_accelerated"] is False

    # 6) auto_lufs gain calculation lifts quiet oral segment to story average
    clips = [
        {"index": 1, "role": "story", "mute": False, "has_audio": True, "auto_lufs": True},
        {"index": 2, "role": "story", "mute": False, "has_audio": True, "auto_lufs": True},
        {"index": 3, "role": "oral", "mute": False, "has_audio": True, "auto_lufs": True},
        {"index": 4, "role": "story", "mute": True, "has_audio": True, "auto_lufs": False},
    ]
    measured = {1: -15.8, 2: -16.2, 3: -26.0, 4: None}
    target, gains = compute_auto_lufs_gains(clips, measured, {"enabled": True, "max_gain_db": 18.0, "min_gain_db": -12.0})
    assert abs(target - (-16.0)) < 0.01
    assert gains[1] == 0.0 and gains[2] == 0.0  # within 0.25 dB deadband
    assert abs(gains[3] - 10.0) < 0.01  # oral lifted +10 dB
    assert gains[4] == 0.0  # muted untouched

    print("PASS - Test 2: Hardware H.264 encoder priority/fallback (nvenc->qsv->amf->libx264) & auto_lufs computation")


def test_3_global_rules_persistence_and_dialog(app):
    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "appdata_flowcue"
        wm_png = Path(tmp) / "logo_wm.png"
        Image.new("RGBA", (64, 64), (255, 0, 0, 128)).save(wm_png)

        # First load returns all 6 prefilled default instructions without file existing yet
        init_rules = load_global_edit_rules(data_dir, include_meta=True)
        assert init_rules["persisted"] is False
        assert init_rules["auto_lufs_enabled"] is True
        assert init_rules["color_enhance_enabled"] is True
        assert init_rules["color_saturation"] == 1.12
        assert init_rules["color_contrast"] == 1.04
        assert init_rules["hw_accel_enabled"] is True
        assert len(init_rules["rules_list"]) == len(DEFAULT_GENERAL_INSTRUCTIONS_LIST) == 6
        assert "videos/" in init_rules["general_instructions"]

        # Open dialog, modify fields, save, and verify JSON persistence
        dlg = StoryGlobalEditRulesDialog(data_dir=data_dir)
        try:
            dlg.chk_watermark.setChecked(True)
            dlg.txt_watermark_path.setText(str(wm_png))
            dlg.spin_saturation.setValue(1.18)
            dlg.spin_contrast.setValue(1.06)
            dlg.chk_hw_accel.setChecked(False)
            dlg.txt_general_instructions.setPlainText("自定义规则A\n自定义规则B")
            dlg._on_save()
            assert dlg.saved_rules is not None
        finally:
            dlg.close()
            dlg.deleteLater()
            app.processEvents()

        saved_file = data_dir / GLOBAL_EDIT_RULES_FILENAME
        assert saved_file.is_file()
        reloaded = load_global_edit_rules(data_dir, include_meta=True)
        assert reloaded["persisted"] is True
        assert reloaded["watermark_enabled"] is True
        assert reloaded["watermark_exists"] is True
        assert reloaded["color_saturation"] == 1.18
        assert reloaded["color_contrast"] == 1.06
        assert reloaded["hw_accel_enabled"] is False
        assert reloaded["rules_list"] == ["自定义规则A", "自定义规则B"]

    print("PASS - Test 3: Global edit rules persistence (story_global_edit_rules.json) & StoryGlobalEditRulesDialog")


def test_4_mcp_tools_and_synthetic_full_feature_render():
    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        story_root = Path(tmp) / "stories"
        proj_dir = story_root / "01_合成特技实测"
        videos_dir = proj_dir / "videos"
        seg1_dir = proj_dir / "EP01_SEG01_3s"
        seg2_dir = proj_dir / "EP01_SEG02_3s"
        seg1_dir.mkdir(parents=True)
        seg2_dir.mkdir(parents=True)
        (seg1_dir / "p1.txt").write_text("seg1", encoding="utf-8")
        (seg2_dir / "p2.txt").write_text("seg2", encoding="utf-8")

        v1 = videos_dir / "01_EP01_SEG01_3s.mp4"
        v2 = videos_dir / "02_EP01_SEG02_3s.mp4"
        _make_test_clip(v1, duration=2.0, color="navy", freq=440, volume=2.0)    # normal story clip (~ -16 LUFS)
        _make_test_clip(v2, duration=2.0, color="darkgreen", freq=520, volume=0.5)  # quiet oral clip (~ -28 LUFS, 12 dB quieter)

        bgm = Path(tmp) / "bgm.m4a"
        _make_test_bgm(bgm, duration=3.0)
        wm = Path(tmp) / "wm.png"
        Image.new("RGBA", (200, 200), (255, 255, 255, 100)).save(wm)

        cm = ConfigManager(data_dir)
        cm.story_root_dir = str(story_root)
        cm.save()
        save_global_edit_rules({
            "watermark_enabled": True,
            "watermark_path": str(wm),
            "auto_lufs_enabled": True,
            "color_enhance_enabled": True,
            "color_saturation": 1.12,
            "color_contrast": 1.04,
            "hw_accel_enabled": True,
            "general_instructions": "通用要求测试行1\n通用要求测试行2",
        }, data_dir)

        save_project_final_review(proj_dir, status="reedit", note="请把口播音量拉齐并叠加水印")

        core = FlowCueMCPCore(data_dir, notify_ui=False)
        disp = FlowCueMCPDispatcher(core)

        # 1) flowcue_get_edit_rules
        r_rules = disp.handle_message({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "flowcue_get_edit_rules", "arguments": {}},
        })
        assert r_rules["result"]["isError"] is False
        rules_body = json.loads(r_rules["result"]["content"][0]["text"])
        assert rules_body["ok"] is True
        assert rules_body["watermark_enabled"] is True
        assert "通用要求测试行1" in rules_body["general_instructions"]
        assert "detected_encoder" in rules_body

        # 2) enhanced flowcue_get_story_review_notes carries global_edit_rules + final_review
        r_rev = disp.handle_message({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "flowcue_get_story_review_notes", "arguments": {"project_name_or_dir": "01_合成特技实测"}},
        })
        assert r_rev["result"]["isError"] is False
        rev_body = json.loads(r_rev["result"]["content"][0]["text"])
        assert rev_body["global_edit_rules"]["watermark_enabled"] is True
        assert rev_body["final_review"]["status"] == "reedit"
        assert "口播音量拉齐" in rev_body["final_review"]["note"]
        assert "全局剪辑通用要求" in rev_body["ai_edit_brief"]
        assert "成品复审修改意见" in rev_body["ai_edit_brief"]

        # 3) flowcue_submit_story_edit_plan exercising blur_boxes + auto_lufs + BGM sidechain + ASS + watermark
        ass_text = (
            "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n\n"
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Default,Arial,60,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,3,1,2,40,40,160,1\n\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:00.20,0:00:02.50,Default,,0,0,0,,Prueba de subtítulos\n"
        )
        v1_stat_before = (v1.stat().st_size, v1.stat().st_mtime_ns)
        v2_stat_before = (v2.stat().st_size, v2.stat().st_mtime_ns)

        r_sub = disp.handle_message({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {
                "name": "flowcue_submit_story_edit_plan",
                "arguments": {
                    "project_name_or_dir": "01_合成特技实测",
                    "edit_plan": {
                        "clips": [
                            {
                                "id": "seg1",
                                "source": str(v1),
                                "role": "story",
                                "trim": [0.1, 1.8],
                                "blur_boxes": [[0.2, 1.2, 100, 150, 240, 120, 18]],
                            },
                            {
                                "id": "seg2_oral",
                                "source": str(v2),
                                "role": "oral",
                                "trim": [0.1, 1.8],
                            },
                        ],
                        "bgm_tracks": [{"path": str(bgm), "start_s": 0.0, "volume": 0.14, "ducking": True}],
                        "subtitles": {"ass_content": ass_text},
                    },
                },
            },
        })
        assert r_sub["result"]["isError"] is False, r_sub
        sub_body = json.loads(r_sub["result"]["content"][0]["text"])
        assert sub_body["ok"] is True
        job_id = sub_body["job_id"]

        # Wait & poll via flowcue_get_story_edit_job
        final_job = core._edit_mgr().wait_for_job(job_id, timeout=90.0)
        assert final_job is not None and final_job["status"] == "completed", final_job

        r_poll = disp.handle_message({
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "flowcue_get_story_edit_job", "arguments": {"job_id": job_id}},
        })
        assert r_poll["result"]["isError"] is False
        poll_body = json.loads(r_poll["result"]["content"][0]["text"])
        assert poll_body["status"] == "completed" and poll_body["progress"] == 100
        out_mp4 = Path(poll_body["output_path"])
        sum_json = Path(poll_body["summary_path"])
        assert out_mp4.is_file() and out_mp4.stat().st_size > 10000
        assert sum_json.is_file()

        # Verify output media specs: 1080x1920 @ 24fps + audio
        mi = FFmpegHelper.get_media_info(out_mp4)
        assert mi["width"] == 1080 and mi["height"] == 1920
        assert abs(mi["fps"] - 24.0) < 0.2
        assert mi["has_audio"] is True
        assert 3.0 <= mi["duration"] <= 4.0

        # Verify auto_lufs boosted quiet oral clip close to story clip
        lc = poll_body["loudness_comparison"]
        assert len(lc) == 2
        assert lc[1]["auto_gain_db"] >= 8.0, f"Expected quiet oral clip boosted >= 8dB, got {lc}"
        assert abs((lc[0]["after_lufs"] or 0.0) - (lc[1]["after_lufs"] or 0.0)) < 2.5, lc

        # Verify original videos/ files completely untouched
        assert (v1.stat().st_size, v1.stat().st_mtime_ns) == v1_stat_before
        assert (v2.stat().st_size, v2.stat().st_mtime_ns) == v2_stat_before

    print("PASS - Test 4: MCP tools & full-feature FFmpeg render (auto_lufs + blur_boxes + BGM ducking + ASS + watermark)")


def test_5_gui_live_progress_and_final_review_loop(app):
    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        story_root = Path(tmp) / "stories"
        proj_dir = story_root / "01_界面联动测试"
        videos_dir = proj_dir / "videos"
        seg1_dir = proj_dir / "EP01_SEG01_2s"
        seg1_dir.mkdir(parents=True)
        (seg1_dir / "p1.txt").write_text("seg1", encoding="utf-8")
        v1 = videos_dir / "01_EP01_SEG01_2s.mp4"
        _make_test_clip(v1, duration=1.5, color="purple", freq=440, volume=0.4)

        # Pre-write a segment note to verify final_review updates never clobber segment notes
        init_notes = load_project_edit_notes(proj_dir, proj_dir.name)
        set_segment_note(init_notes, "EP01_SEG01_2s", note_mode="edit", edit_note="保留原段备注")
        save_project_edit_notes(proj_dir, init_notes)

        cm = ConfigManager(data_dir)
        cm.story_root_dir = str(story_root)
        cm.save()

        bridge = MCPBridgeController(data_dir)
        assert bridge.start(preferred_port=0) is True
        tab = StoryVideoTabWidget(plugin_server=None, config_manager=cm)
        received_events = []

        def _on_ev(ev, payload):
            received_events.append((ev, payload))
            if ev == "story_edit_progress":
                tab.on_story_edit_progress(payload)

        bridge.event_received.connect(_on_ev)
        try:
            tab.reload_story_projects(from_watcher=False)
            app.processEvents()
            assert tab.current_project is not None
            assert tab.ai_edit_progress_frame.isVisible() is False
            assert tab.btn_final_play_merged.isEnabled() is False

            # Submit edit job via MCP Core (notify_ui=True) -> live progress hits GUI bridge!
            core = FlowCueMCPCore(data_dir, notify_ui=True)
            sub = core.submit_story_edit_plan(
                {"clips": [str(v1)]},
                project_name_or_dir="01_界面联动测试",
            )
            assert sub["gui_notified"] is True
            job_id = sub["job_id"]

            deadline = time.monotonic() + 60.0
            while time.monotonic() < deadline:
                app.processEvents()
                j = core.get_story_edit_job(job_id=job_id)
                if j["status"] in ("completed", "failed"):
                    break
                time.sleep(0.05)
            # Drain final Qt queued bridge signals
            for _ in range(10):
                app.processEvents()
                time.sleep(0.02)

            prog_events = [p for (e, p) in received_events if e == "story_edit_progress"]
            assert len(prog_events) >= 3, f"Expected live progress events, got {len(prog_events)}"
            assert any(p.get("status") == "completed" for p in prog_events)
            assert tab.btn_final_play_merged.isEnabled() is True
            assert "01_界面联动测试_AI精剪成片.mp4" in tab.lbl_final_merged_info.text()

            # Test GUI final review status & note persistence -> MCP readback
            tab.on_final_review_status_clicked("reedit")
            tab.txt_final_review_note.setPlainText("结尾切点提前 0.2s，整体色彩再通透一点")
            tab._flush_final_review_save()
            app.processEvents()

            rev = core.get_story_review_notes("01_界面联动测试")
            assert rev["final_review"]["status"] == "reedit"
            assert rev["final_review"]["note"] == "结尾切点提前 0.2s，整体色彩再通透一点"
            # Verify existing segment edit note was preserved!
            assert len(rev["edit_segments"]) == 1
            assert rev["edit_segments"][0]["edit_note"] == "保留原段备注"

            # Toggle to Approved
            tab.on_final_review_status_clicked("approved")
            rev2 = core.get_story_review_notes("01_界面联动测试")
            assert rev2["final_review"]["status"] == "approved"
        finally:
            tab.release_project_locks()
            tab.close()
            tab.deleteLater()
            bridge.stop()
            app.processEvents()

    print("PASS - Test 5: GUI live MCPBridge progress bar & Final Review status/note persistence roundtrip")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_edit_plan_parsing_and_safety()
    test_2_hw_encoder_probing_fallback_and_auto_lufs()
    test_3_global_rules_persistence_and_dialog(app)
    test_4_mcp_tools_and_synthetic_full_feature_render()
    test_5_gui_live_progress_and_final_review_loop(app)
    print("\nALL FLOWCUE v1.7.0 AI EDIT ENGINE & RULES TESTS PASSED.")


if __name__ == "__main__":
    main()
