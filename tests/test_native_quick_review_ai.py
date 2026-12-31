# -*- coding: utf-8 -*-
"""
End-to-end automated tests for Native PyQt6 Quick Review (👁️ 快速审核) + AI Video Review (Antigravity CLI + MCP):
  1. Multi-suite discovery (FlowCue workspace root, single project excluding downloads/, external folder with subfolders).
  2. Atomic `flowcue_review.json` persistence, legacy `review.json` fallback import, status alias normalization.
  3. Antigravity stage `quick_review_ai_audit` in STAGE_ORDER, Skills UI, prompt builder, and MCP tools
     (`flowcue_get_quick_review_items` & `flowcue_save_quick_review_results` + UNC guard).
  4. Offscreen PyQt6 VisualReviewTabWidget: external folder append, AI toggle switch, AI queue enqueue,
     live MCP disk reload, cross-suite "🔧 汇总全部待返修" filter, search by rework note, and inspector edit.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication

from models.agy_config import DEFAULT_STAGE_SKILLS, STAGE_ORDER, normalize_agy_config
from services.agy_runner import AgyRunnerManager
from services.agy_stage_prompts import (
    STAGE_META,
    STAGE_QUICK_REVIEW_AI_AUDIT,
    build_stage_prompt,
)
from services.mcp_core import FlowCueMCPCore
from services.mcp_server import FlowCueMCPDispatcher, get_mcp_tools_schema
from services.quick_review_store import (
    STATUS_APPROVED,
    STATUS_DEFERRED,
    STATUS_REWORK,
    STATUS_UNREVIEWED,
    collect_suite_reference_images,
    collect_suite_review_items,
    discover_suites_from_folder,
    filter_review_items,
    flip_video_horizontal,
    move_file_to_defer_folder,
    normalize_review_status,
    save_suite_review_updates,
)
from views.agy_skills_widget import AgySkillsConfigWidget
from views.visual_review_tab import VisualReviewTabWidget


def _touch_mp4(path: Path, size: int = 2048):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * max(0, size - 12))


class TestNativeQuickReviewAI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_01_store_discovery_legacy_compat_and_filtering(self):
        self.assertEqual(normalize_review_status("通过"), STATUS_APPROVED)
        self.assertEqual(normalize_review_status("待返修"), STATUS_REWORK)
        self.assertEqual(normalize_review_status("passed"), STATUS_APPROVED)
        self.assertEqual(normalize_review_status("maybe"), STATUS_DEFERRED)

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            ws_root = tp / "projects"
            p1 = ws_root / "01_小溪-黑框男-预言-flow"
            p2 = ws_root / "02_苏兰-神父-02020-flow"
            # Standard FlowCue oral project layout: downloads/videos/*.mp4 + downloads/*.png ref images
            _touch_mp4(p1 / "downloads" / "videos" / "01.mp4")
            _touch_mp4(p1 / "downloads" / "videos" / "02.mp4")
            # Deferred clips & flip backups inside downloads/videos/ MUST be excluded
            _touch_mp4(p1 / "downloads" / "videos" / "暂缓" / "03.mp4")
            _touch_mp4(p1 / "downloads" / "videos" / "_flip_backup" / "01.mp4")
            # downloads/ top-level images & merged_output/ must NOT be scanned as review clips
            (p1 / "downloads" / "avatar_ref.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
            _touch_mp4(p1 / "downloads" / "avatar.mp4")
            _touch_mp4(p1 / "merged_output" / "final.mp4")
            _touch_mp4(p2 / "videos" / "01.mp4")

            # Legacy VideoKit review.json import
            (p1 / "review.json").write_text(
                json.dumps({"items": {"01.mp4": {"status": "passed"}}}, ensure_ascii=False),
                encoding="utf-8",
            )

            suites = discover_suites_from_folder(ws_root)
            self.assertEqual(len(suites), 2)
            self.assertTrue(all(s["is_flowcue_project"] for s in suites))

            p1_items = collect_suite_review_items(p1)
            self.assertEqual([it["file_name"] for it in p1_items], ["01.mp4", "02.mp4"])
            self.assertEqual(p1_items[0]["item_key"], "downloads/videos/01.mp4")
            self.assertEqual(p1_items[0]["status"], STATUS_APPROVED)
            self.assertEqual(p1_items[1]["status"], STATUS_UNREVIEWED)

            # Reference images collected from downloads/ (non-recursive)
            refs = collect_suite_reference_images(p1)
            self.assertEqual(len(refs), 1)
            self.assertTrue(refs[0].endswith("avatar_ref.png"))

            # Defer move to sibling 暂缓/ folder works cleanly and excludes it from subsequent scans
            ok_def, def_dest, err_def = move_file_to_defer_folder(p2 / "videos" / "01.mp4")
            self.assertTrue(ok_def, err_def)
            self.assertTrue(Path(def_dest).is_file())
            self.assertEqual(Path(def_dest).parent.name, "暂缓")
            self.assertEqual(collect_suite_review_items(p2), [])
            # Restore p2 clip for rest of test
            Path(def_dest).rename(p2 / "videos" / "01.mp4")

            save_suite_review_updates(
                p1,
                [{"item_key": "02.mp4", "status": "待返修", "note": "第 2.5s 左手多指穿帮", "source": "ai"}],
                default_source="ai",
            )
            p1_items_after = collect_suite_review_items(p1)
            self.assertEqual(p1_items_after[1]["status"], STATUS_REWORK)
            self.assertEqual(p1_items_after[1]["note"], "第 2.5s 左手多指穿帮")
            self.assertEqual(p1_items_after[1]["source"], "ai")

            rework_only = filter_review_items(p1_items_after, status_filter=STATUS_REWORK, query="多指")
            self.assertEqual(len(rework_only), 1)
            self.assertEqual(rework_only[0]["file_name"], "02.mp4")

            # External folder with direct video + child subfolder
            ext_root = tp / "external_clips"
            _touch_mp4(ext_root / "clip_a.mp4")
            _touch_mp4(ext_root / "sub_batch" / "clip_b.mp4")
            ext_suites = discover_suites_from_folder(ext_root)
            self.assertEqual(len(ext_suites), 2)

    def test_02_stage_prompt_skills_and_mcp_tools(self):
        self.assertIn(STAGE_QUICK_REVIEW_AI_AUDIT, STAGE_ORDER)
        self.assertIn(STAGE_QUICK_REVIEW_AI_AUDIT, DEFAULT_STAGE_SKILLS)
        self.assertIn(STAGE_QUICK_REVIEW_AI_AUDIT, STAGE_META)

        tool_names = {t["name"] for t in get_mcp_tools_schema()}
        self.assertIn("flowcue_get_quick_review_items", tool_names)
        self.assertIn("flowcue_save_quick_review_results", tool_names)

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            skills_dir = tp / "skills"
            sdir = skills_dir / "VideoAuditSkill"
            sdir.mkdir(parents=True)
            (sdir / "SKILL.md").write_text("---\nname: VideoAuditSkill\ndescription: audit\n---\n# Audit\n", encoding="utf-8")

            cfg = normalize_agy_config({
                "skills_dir": str(skills_dir),
                "stage_skills": {STAGE_QUICK_REVIEW_AI_AUDIT: ["VideoAuditSkill"]},
            })
            suite_a = tp / "01_Alpha-flow"
            _touch_mp4(suite_a / "videos" / "01.mp4")
            _touch_mp4(suite_a / "videos" / "02.mp4")

            prompt = build_stage_prompt(
                STAGE_QUICK_REVIEW_AI_AUDIT,
                {"project_name": "AI审核", "suite_dirs": [str(suite_a)], "only_unreviewed": True, "agy_config": cfg},
            )
            self.assertIn("VideoAuditSkill", prompt)
            self.assertIn("flowcue_get_quick_review_items", prompt)
            self.assertIn("flowcue_save_quick_review_results", prompt)
            self.assertIn("quick_review", prompt)

            w = AgySkillsConfigWidget()
            w.load_from_config(cfg)
            self.assertEqual(w.list_stages.count(), len(STAGE_ORDER))
            w.close()

            # Test MCP dispatcher round-trip
            ws_cfg = tp / "ws_cfg"
            ws_cfg.mkdir()
            core = FlowCueMCPCore(ws_cfg, notify_ui=False)
            disp = FlowCueMCPDispatcher(core)

            res_get = disp.handle_message({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "flowcue_get_quick_review_items",
                    "arguments": {"suite_dirs": [str(suite_a)], "only_unreviewed": True},
                },
            })
            payload_get = json.loads(res_get["result"]["content"][0]["text"])
            self.assertTrue(payload_get["ok"])
            self.assertEqual(payload_get["summary"]["total"], 2)
            self.assertEqual(payload_get["suites"][0]["returned_count"], 2)

            res_save = disp.handle_message({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "flowcue_save_quick_review_results",
                    "arguments": {
                        "results": [
                            {"suite_dir": str(suite_a), "item_key": "videos/01.mp4", "status": "approved", "note": ""},
                            {"suite_dir": str(suite_a), "item_key": "videos/02.mp4", "status": "rework", "note": "第 3s 嘴型卡顿"},
                        ]
                    },
                },
            })
            payload_save = json.loads(res_save["result"]["content"][0]["text"])
            self.assertTrue(payload_save["ok"])
            self.assertEqual(payload_save["total_saved"], 2)

            # Verify only_unreviewed now returns 0 items
            res_get2 = disp.handle_message({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "flowcue_get_quick_review_items",
                    "arguments": {"suite_dirs": [str(suite_a)], "only_unreviewed": True},
                },
            })
            payload_get2 = json.loads(res_get2["result"]["content"][0]["text"])
            self.assertEqual(payload_get2["suites"][0]["returned_count"], 0)
            self.assertEqual(payload_get2["summary"][STATUS_APPROVED], 1)
            self.assertEqual(payload_get2["summary"][STATUS_REWORK], 1)

            # UNC path must be rejected
            with self.assertRaises(ValueError):
                core.save_quick_review_results([{"suite_dir": r"\\192.168.1.2\share", "item_key": "a.mp4", "status": "rework"}])

    def test_03_native_gui_external_import_ai_enqueue_and_cross_suite_rework_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            ws_cfg = tp / "ws_cfg"
            ws_cfg.mkdir()
            ws_root = tp / "workspace"
            p1 = ws_root / "01_TaskA-flow"
            p2 = ws_root / "02_TaskB-flow"
            ext_dir = tp / "ExternalFolder"
            _touch_mp4(p1 / "videos" / "01.mp4")
            _touch_mp4(p1 / "videos" / "02.mp4")
            _touch_mp4(p2 / "videos" / "01.mp4")
            _touch_mp4(ext_dir / "ext_01.mp4")

            runner = AgyRunnerManager(ws_cfg)
            runner._dispatch_pending = lambda: None  # Prevent spawning real agy CLI during test

            tab = VisualReviewTabWidget()
            tab.window = lambda: SimpleNamespace(
                agy_runner=runner,
                _refresh_global_ai_queue_bar=lambda: None,
            )

            # Load FlowCue workspace root + append external folder
            tab.load_folder_in_visual_review(str(ws_root), append=False)
            tab.load_folder_in_visual_review(str(ext_dir), append=True)
            self.assertEqual(len(tab._suites), 3)
            # Sidebar has pinned "🌐 全部已载入汇总" + 3 suites = 4 rows
            self.assertEqual(tab.list_suites.count(), 4)

            # AI switch controls visibility
            tab.chk_ai_review_enabled.setChecked(False)
            self.assertFalse(tab.ai_controls_wrap.isVisible())
            tab.chk_ai_review_enabled.setChecked(True)
            self.assertFalse(tab.ai_controls_wrap.isHidden())

            # Enqueue AI audit across all 3 loaded suites -> MUST split into 3 independent queued AI jobs (1 per suite)!
            enq = tab.enqueue_ai_video_audit(all_suites=True, silent_prompts=True)
            self.assertEqual(enq["queued"], 3)
            self.assertEqual(enq["suite_count"], 3)
            self.assertEqual(enq["clip_count"], 4)
            self.assertEqual(len(enq["jobs"]), 3)
            # Re-submitting the same 3 suites deduplicates cleanly
            enq_dup = tab.enqueue_ai_video_audit(all_suites=True, silent_prompts=True)
            self.assertEqual(enq_dup["queued"], 0)
            self.assertTrue(enq_dup["already_queued"])
            self.assertEqual(enq_dup["already_queued_count"], 3)

            # Cached suite page switching MUST reuse exact page object (zero rebuild lag!)
            tab.list_suites.setCurrentRow(1)  # TaskA
            page_a1 = tab._active_page
            self.assertIsNotNone(page_a1)
            tab.list_suites.setCurrentRow(2)  # TaskB
            page_b1 = tab._active_page
            self.assertIsNot(page_b1, page_a1)
            tab.list_suites.setCurrentRow(1)  # Switch back to TaskA -> instant cache hit!
            self.assertIs(tab._active_page, page_a1)

            # Simulate AI writing review results via MCP across different suites (including external folder)
            core = FlowCueMCPCore(ws_cfg, notify_ui=False)
            core.save_quick_review_results([
                {"suite_dir": str(p1), "item_key": "videos/01.mp4", "status": "approved", "note": ""},
                {"suite_dir": str(p1), "item_key": "videos/02.mp4", "status": "rework", "note": "手部畸变穿帮"},
                {"suite_dir": str(p2), "item_key": "videos/01.mp4", "status": "approved", "note": ""},
                {"suite_dir": str(ext_dir), "item_key": "ext_01.mp4", "status": "rework", "note": "结尾口型未闭合"},
            ])

            # Live disk reload (triggered by MCP quick_review_changed event)
            tab.reload_review_states_from_disk()
            self.assertIn("(2)", tab.btn_jump_all_rework.text())

            # 1-click cross-suite rework filter shows ONLY the 2 rework clips from TaskA & ExternalFolder
            tab.show_all_rework_across_suites()
            self.assertTrue(tab._cross_suite_filter)
            self.assertEqual(tab._status_filter, STATUS_REWORK)
            self.assertEqual(len(tab._visible_items), 2)
            vis_names = {it["file_name"] for it in tab._visible_items}
            self.assertEqual(vis_names, {"02.mp4", "ext_01.mp4"})

            # Search filter narrows by rework reason text
            tab.txt_search.setText("口型")
            if hasattr(tab, "_search_coalescer"):
                tab._search_coalescer.flush()
            self.assertEqual(len(tab._visible_items), 1)
            self.assertEqual(tab._visible_items[0]["file_name"], "ext_01.mp4")

            # Manual inspector update persists & emits signal
            emitted = []
            tab.project_review_updated.connect(emitted.append)
            tab._on_card_clicked(tab._visible_items[0])
            tab.txt_ins_note.setPlainText("已人工复核确认，重做尾帧")
            tab._apply_status_to_selected(STATUS_APPROVED)
            self.assertTrue(len(emitted) >= 1)
            reloaded_ext = collect_suite_review_items(ext_dir)
            self.assertEqual(reloaded_ext[0]["status"], STATUS_APPROVED)
            self.assertEqual(reloaded_ext[0]["note"], "已人工复核确认，重做尾帧")

            tab.cleanup()
            tab.close()
            runner.stop_all()

    def test_04_classic_manual_controls_0_video_guard_flip_and_bundled_skill(self):
        import subprocess
        from PIL import Image
        from models.agy_config import discover_available_skills, resolve_stage_skill_entries
        from services.ffmpeg_helper import FFmpegHelper

        # 1. Built-in bundled skill `口播视频视觉质检` is bound by default & resolvable
        self.assertIn("口播视频视觉质检", DEFAULT_STAGE_SKILLS[STAGE_QUICK_REVIEW_AI_AUDIT])
        entries = resolve_stage_skill_entries(STAGE_QUICK_REVIEW_AI_AUDIT, normalize_agy_config({}))
        self.assertTrue(any(e["id"] == "口播视频视觉质检" and e["exists"] for e in entries))
        disc = discover_available_skills(normalize_agy_config({}))
        self.assertTrue(any(d["id"] == "口播视频视觉质检" and d["exists"] for d in disc))

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            ws_cfg = tp / "ws_cfg"
            ws_cfg.mkdir()
            empty_proj = tp / "00_EmptyProject-flow"
            empty_proj.mkdir(parents=True)

            runner = AgyRunnerManager(ws_cfg)
            runner._dispatch_pending = lambda: None

            tab = VisualReviewTabWidget()
            tab.window = lambda: SimpleNamespace(
                agy_runner=runner,
                _refresh_global_ai_queue_bar=lambda: None,
            )

            # 2. Classic 1-clip-per-row vertical layout & dual-zone hover playback params
            from PyQt6.QtWidgets import QVBoxLayout
            self.assertIsInstance(tab.grid_layout, QVBoxLayout)
            bg_opts = [tab.cmb_bg_speed.itemText(i) for i in range(tab.cmb_bg_speed.count())]
            self.assertIn("4x", bg_opts)
            self.assertIn("5x", bg_opts)
            self.assertIn("6x", bg_opts)
            self.assertIn("停止", bg_opts)
            self.assertIn("flip", tab._filter_buttons)

            # Row blank zone = 4x/5x/6x muted; video zone = 2x with sound ON; idle = stopped on 1st frame
            tab.cmb_bg_speed.setCurrentText("4x")
            tab.cmb_hover_speed.setCurrentText("2x")
            tab.chk_hover_sound.setChecked(True)
            self.assertEqual(tab._zone_playback_params("row_blank"), (4.0, True))
            self.assertEqual(tab._zone_playback_params("video"), (2.0, False))
            tab.cmb_bg_speed.setCurrentText("5x")
            self.assertEqual(tab._zone_playback_params("row_blank"), (5.0, True))
            tab.cmb_bg_speed.setCurrentText("6x")
            self.assertEqual(tab._zone_playback_params("row_blank"), (6.0, True))
            tab.cmb_bg_speed.setCurrentText("4x")
            self.assertIsNone(tab._active_hover_card)
            self.assertFalse(tab._hover_poll_timer.isActive())

            # Default row video preview size is 2x larger portrait (~290x516)
            tab.cmb_card_size.setCurrentText("中图")
            vw, vh = tab._current_row_video_size()
            self.assertGreaterEqual(vw, 280)
            self.assertGreaterEqual(vh, 500)

            # 3. 0-video folder MUST return empty_videos=True instead of falsely claiming already reviewed
            tab.load_folder_in_visual_review(str(empty_proj), append=False)
            enq_empty = tab.enqueue_ai_video_audit(all_suites=False, silent_prompts=True)
            self.assertEqual(enq_empty["queued"], 0)
            self.assertTrue(enq_empty.get("empty_videos"))
            self.assertNotIn("skipped_already_reviewed", enq_empty)

            # 4. Real FFmpeg horizontal flip + make_audit_sheet.py test on synthetic asymmetric video
            ffmpeg = FFmpegHelper.get_ffmpeg_path()
            if ffmpeg:
                proj_real = tp / "01_RealFlip-flow"
                vdir = proj_real / "downloads" / "videos"
                vdir.mkdir(parents=True)
                # Create asymmetric reference PNG (red left, blue right)
                ref_png = proj_real / "downloads" / "char_ref.png"
                im_ref = Image.new("RGB", (128, 128), (220, 20, 20))
                for x in range(64, 128):
                    for y in range(128):
                        im_ref.putpixel((x, y), (20, 40, 220))
                im_ref.save(ref_png)

                # Encode 1-second synthetic video from the asymmetric PNG
                vid_path = vdir / "01.mp4"
                cflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                subprocess.run(
                    [
                        ffmpeg, "-y", "-v", "error",
                        "-loop", "1", "-i", str(ref_png),
                        "-t", "1.0", "-r", "12",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        str(vid_path),
                    ],
                    check=True,
                    creationflags=cflags,
                )

                # Verify MCP get_quick_review_items returns downloads/videos/01.mp4 + reference_images
                core = FlowCueMCPCore(ws_cfg, notify_ui=False)
                g_res = core.get_quick_review_items(suite_dirs=[str(proj_real)])
                self.assertEqual(g_res["summary"]["total"], 1)
                self.assertEqual(len(g_res["suites"][0]["reference_images"]), 1)

                # Verify flip_suggested flag round-trip via MCP + filter "flip"
                core.save_quick_review_results([{
                    "suite_dir": str(proj_real),
                    "item_key": "downloads/videos/01.mp4",
                    "status": "rework",
                    "flip_suggested": True,
                    "note": "左右镜像相反（领口麦克风在右侧），建议左右翻转修复",
                }])
                items_before = collect_suite_review_items(proj_real)
                self.assertTrue(items_before[0]["flip_suggested"])
                self.assertEqual(len(filter_review_items(items_before, status_filter="flip")), 1)

                # Execute real horizontal flip -> left pixel must turn BLUE, right pixel must turn RED, backup preserved!
                ok_f, err_f = flip_video_horizontal(vid_path, backup=True)
                self.assertTrue(ok_f, err_f)
                self.assertTrue((vdir / "_flip_backup" / "01.mp4").is_file())

                out_frame = tp / "flipped_frame.png"
                subprocess.run(
                    [ffmpeg, "-y", "-v", "error", "-i", str(vid_path), "-frames:v", "1", str(out_frame)],
                    check=True,
                    creationflags=cflags,
                )
                im_after = Image.open(out_frame).convert("RGB")
                left_px = im_after.getpixel((16, 64))
                right_px = im_after.getpixel((112, 64))
                self.assertGreater(left_px[2], left_px[0])   # Now BLUE on left
                self.assertGreater(right_px[0], right_px[2])  # Now RED on right

                # Verify make_audit_sheet.py runs cleanly and builds ref_strip + sheet_001.jpg
                sheet_script = ROOT / "skills" / "口播视频视觉质检" / "scripts" / "make_audit_sheet.py"
                sheet_out_dir = tp / "sheets_out"
                pr = subprocess.run(
                    [sys.executable, str(sheet_script), "--suite-dir", str(proj_real), "--out-dir", str(sheet_out_dir)],
                    capture_output=True, text=True, encoding="utf-8", check=True, creationflags=cflags,
                )
                sheet_json = json.loads(pr.stdout)
                self.assertTrue(sheet_json["ok"])
                self.assertEqual(sheet_json["video_count"], 1)
                self.assertTrue(Path(sheet_json["ref_strip"]).is_file())
                self.assertEqual(len(sheet_json["sheets"]), 1)
                self.assertTrue(Path(sheet_json["sheets"][0]).is_file())

            # 5. Verify async loader shows circular spinner overlay and populates suites cleanly off UI thread
            async_root = tp / "async_ws"
            _touch_mp4(async_root / "01_AsyncA-flow" / "downloads" / "videos" / "01.mp4")
            _touch_mp4(async_root / "02_AsyncB-flow" / "downloads" / "videos" / "01.mp4")
            tab.load_folder_async(str(async_root), append=False)
            self.assertIs(tab.center_stack.currentWidget(), tab._loading_overlay)
            import time as _time
            deadline = _time.monotonic() + 8.0
            while tab._is_loading and _time.monotonic() < deadline:
                QApplication.processEvents()
                _time.sleep(0.02)
            self.assertFalse(tab._is_loading)
            self.assertIs(tab.center_stack.currentWidget(), tab.pages_stack)
            self.assertEqual(len(tab._suites), 2)

            tab.cleanup()
            tab.close()
            runner.stop_all()

    def test_05_in_place_delete_anchor_and_ai_rework_loop(self):
        from unittest import mock
        from models.agy_config import discover_available_skills, resolve_stage_skill_entries
        from services.agy_stage_prompts import STAGE_QUICK_REVIEW_AI_REWORK
        from services.batch_planner import compute_project_batches

        # 1. Built-in rework skill, stage & MCP tool registration
        self.assertIn(STAGE_QUICK_REVIEW_AI_REWORK, STAGE_ORDER)
        self.assertIn(STAGE_QUICK_REVIEW_AI_REWORK, DEFAULT_STAGE_SKILLS)
        self.assertIn("口播视频返修改词", DEFAULT_STAGE_SKILLS[STAGE_QUICK_REVIEW_AI_REWORK])
        self.assertIn(STAGE_QUICK_REVIEW_AI_REWORK, STAGE_META)
        tool_names = {t["name"] for t in get_mcp_tools_schema()}
        self.assertIn("flowcue_archive_rework_videos", tool_names)

        entries = resolve_stage_skill_entries(STAGE_QUICK_REVIEW_AI_REWORK, normalize_agy_config({}))
        self.assertTrue(any(e["id"] == "口播视频返修改词" and e["exists"] for e in entries))
        disc = discover_available_skills(normalize_agy_config({}))
        self.assertTrue(any(d["id"] == "口播视频返修改词" and d["exists"] for d in disc))

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            ws_cfg = tp / "ws_cfg"
            ws_cfg.mkdir()

            # ── Part A: In-place Delete/Defer of clip #16 out of 20 stays on clip #15 (ZERO page rebuild!) ──
            suite20 = tp / "01_TwentyClips-flow"
            for i in range(1, 21):
                _touch_mp4(suite20 / "downloads" / "videos" / f"{i:02d}.mp4")

            runner = AgyRunnerManager(ws_cfg)
            runner._dispatch_pending = lambda: None
            tab = VisualReviewTabWidget()
            try:
                tab.window = lambda: SimpleNamespace(
                    agy_runner=runner,
                    _refresh_global_ai_queue_bar=lambda: None,
                )
                tab.load_folder_in_visual_review(str(suite20), append=False)
                page0 = tab._active_page
                self.assertIsNotNone(page0)
                # Materialize all 20 rows (as if user scrolled down to clip #16)
                tab._materialize_rows_on_page(page0, 20)
                self.assertEqual(len(page0.cards), 20)

                # Select clip #16 (index 15) and defer it -> MUST stay on same page object and land on clip #15!
                item16 = page0.cards[15].item
                tab._on_card_clicked(item16)
                self.assertEqual(Path(tab._selected_item_path).name, "16.mp4")
                ok_def = tab._defer_item_safe(item16)
                self.assertTrue(ok_def)
                self.assertIs(tab._active_page, page0)
                self.assertEqual(len(page0.cards), 19)
                self.assertEqual(Path(tab._selected_item_path).name, "15.mp4")

                # Delete clip #15 (mock Recycle Bin to unlink inside tmp) -> MUST stay on same page & land on clip #14!
                def _fake_recycle(fp):
                    Path(fp).unlink()
                    return True, ""

                with mock.patch("views.visual_review_tab.move_file_to_recycle_bin", side_effect=_fake_recycle):
                    item15 = page0.cards[14].item
                    ok_del15 = tab._delete_item_safe(item15, confirm=False)
                    self.assertTrue(ok_del15)
                    self.assertIs(tab._active_page, page0)
                    self.assertEqual(len(page0.cards), 18)
                    self.assertEqual(Path(tab._selected_item_path).name, "14.mp4")

                    # Deleting clip #1 MUST land cleanly on new #1 (02.mp4) without page rebuild
                    item01 = page0.cards[0].item
                    ok_del01 = tab._delete_item_safe(item01, confirm=False)
                    self.assertTrue(ok_del01)
                    self.assertIs(tab._active_page, page0)
                    self.assertEqual(len(page0.cards), 17)
                    self.assertEqual(Path(tab._selected_item_path).name, "02.mp4")

                # Pass with chk_auto_advance ON steps smoothly to 03.mp4; ↑ steps back to 02.mp4
                tab.chk_auto_advance.setChecked(True)
                tab._on_card_status_action(page0.cards[0].item, STATUS_APPROVED)
                self.assertEqual(Path(tab._selected_item_path).name, "03.mp4")
                tab._step_selected_row(-1)
                self.assertEqual(Path(tab._selected_item_path).name, "02.mp4")

                # ── Part B: Full AI Visual Rework Loop (Smart Filter + Safe Archive + Constraints Plumbing) ──
                from models.config_manager import ConfigManager
                from models.project_model import ProjectModel
                from models.template_manager import TemplateManager

                ws_root = tp / "oral_ws"
                p1 = ws_root / "01_神父-测试-flow"
                p2 = ws_root / "02_无返修-flow"
                _touch_mp4(p1 / "downloads" / "videos" / "1.mp4")
                _touch_mp4(p1 / "downloads" / "videos" / "2.mp4")
                _touch_mp4(p1 / "downloads" / "videos" / "3.mp4")
                _touch_mp4(p2 / "downloads" / "videos" / "1.mp4")
                (p1 / "downloads" / "char_01.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)

                # Configure workspace + presets + project metadata via real FlowCue managers
                cm = ConfigManager(ws_cfg)
                cm.project_workspaces = [{"id": "ws_oral", "name": "口播", "base_path": str(ws_root)}]
                cm.base_path = str(ws_root)
                cm.save()

                tm = TemplateManager(ws_cfg)
                tm.templates = [{
                    "id": "tpl_priest",
                    "name": "红袍神父讲台",
                    "content": "Realistic 4K vertical sermon at wooden pulpit. {camera_motion} Speaking: {spanish_text}",
                }]
                tm.motions = [{
                    "id": "mot_slow",
                    "name": "微推镜头",
                    "content": "Slow steady push-in camera.",
                }]
                tm.save_templates()
                tm.save_motions()

                (p1 / "metadata.json").write_text(
                    json.dumps({
                        "project_id": "01_神父-测试-flow",
                        "col1_name": "神父-测试",
                        "selected_template_id": "tpl_priest",
                        "selected_motion_id": "mot_slow",
                        "spanish_segments": [
                            {"segment_key": "1", "text": "Hermanos hoy hablamos de fe", "duration": 6, "template_id": "tpl_priest", "motion_id": "mot_slow"},
                            {"segment_key": "2", "text": "Dios nunca te abandona en la tormenta", "duration": 6, "template_id": "tpl_priest", "motion_id": "mot_slow"},
                            {"segment_key": "3", "text": "Comparte este mensaje con tu familia", "duration": 6, "template_id": "tpl_priest", "motion_id": "mot_slow"},
                        ],
                    }, ensure_ascii=False),
                    encoding="utf-8",
                )

                # AI initial audit labels: 1 approved, 2 true defect rework, 3 flip-only rework; p2/1 approved
                save_suite_review_updates(p1, [
                    {"item_key": "downloads/videos/1.mp4", "status": "approved", "note": ""},
                    {"item_key": "downloads/videos/2.mp4", "status": "rework", "note": "第 2.5s 左手多指畸变且话筒轻微穿模"},
                    {"item_key": "downloads/videos/3.mp4", "status": "rework", "flip_suggested": True, "note": "左右镜像相反，建议翻转"},
                ], default_source="ai")
                save_suite_review_updates(p2, [
                    {"item_key": "downloads/videos/1.mp4", "status": "approved", "note": ""},
                ], default_source="ai")

                tab.load_folder_in_visual_review(str(ws_root), append=False)
                self.assertIn("1套·1条", tab.btn_ai_rework_all.text())

                # Enqueue AI Rework across all suites -> MUST skip 0-rework p2 AND exclude flip-only 3.mp4!
                enq_rw = tab.enqueue_ai_video_rework(all_suites=True, silent_prompts=True)
                self.assertEqual(enq_rw["queued"], 1)
                self.assertEqual(enq_rw["suite_count"], 1)
                self.assertEqual(enq_rw["clip_count"], 1)
                self.assertEqual(enq_rw["skipped_flip_only"], 1)
                self.assertEqual(enq_rw["skipped_zero_suites"], 1)

                # Prompt builder for STAGE_QUICK_REVIEW_AI_REWORK mentions archive tool & rework_constraints
                rw_prompt = build_stage_prompt(
                    STAGE_QUICK_REVIEW_AI_REWORK,
                    {"suite_dir": str(p1), "item_keys": ["downloads/videos/2.mp4"], "agy_config": normalize_agy_config({})},
                )
                self.assertIn("flowcue_archive_rework_videos", rw_prompt)
                self.assertIn("rework_constraints", rw_prompt)
                self.assertIn("口播视频返修改词", rw_prompt)

                # MCP flowcue_archive_rework_videos moves ONLY 2.mp4 -> <p1>/返修/2.mp4 & preserves 1/3 audits!
                core = FlowCueMCPCore(ws_cfg, notify_ui=False)
                disp = FlowCueMCPDispatcher(core)
                res_arch = disp.handle_message({
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {
                        "name": "flowcue_archive_rework_videos",
                        "arguments": {"suite_dir": str(p1), "skip_flip_only": True},
                    },
                })
                self.assertFalse(res_arch["result"].get("isError"), res_arch["result"])
                arch = json.loads(res_arch["result"]["content"][0]["text"])
                self.assertTrue(arch["ok"])
                self.assertEqual(arch["archived_count"], 1)
                self.assertEqual(arch["skipped_flip_only_count"], 1)
                self.assertEqual(arch["workspace_id"], "ws_oral")
                self.assertEqual(arch["project_id"], "01_神父-测试-flow")
                self.assertFalse((p1 / "downloads" / "videos" / "2.mp4").exists())
                self.assertTrue((p1 / "返修" / "2.mp4").is_file())
                self.assertTrue((p1 / "downloads" / "videos" / "1.mp4").is_file())
                self.assertTrue((p1 / "downloads" / "videos" / "3.mp4").is_file())

                # Matched segment mapping is accurate
                self.assertEqual(len(arch["matched_segments"]), 1)
                mseg = arch["matched_segments"][0]
                self.assertEqual(mseg["index"], 1)
                self.assertIn("Dios nunca te abandona", mseg["text"])
                self.assertIn("Realistic 4K vertical sermon", mseg["effective_prompt"])

                # Existing audit records for 1 (approved) & 3 (rework+flip) are 100% preserved!
                after_items = {it["file_name"]: it for it in collect_suite_review_items(p1)}
                self.assertEqual(after_items["1.mp4"]["status"], STATUS_APPROVED)
                self.assertEqual(after_items["3.mp4"]["status"], STATUS_REWORK)
                self.assertTrue(after_items["3.mp4"]["flip_suggested"])

                # Collision versioning test: regenerate 2.mp4, mark rework, archive again -> creates 返修/2_r1.mp4!
                _touch_mp4(p1 / "downloads" / "videos" / "2.mp4")
                save_suite_review_updates(p1, [{"item_key": "downloads/videos/2.mp4", "status": "rework", "note": "第二次依然穿模"}])
                arch2 = core.archive_rework_videos(str(p1))
                self.assertEqual(arch2["archived_count"], 1)
                self.assertTrue((p1 / "返修" / "2.mp4").is_file())
                self.assertTrue((p1 / "返修" / "2_r1.mp4").is_file())

                # MCP flowcue_update_project_segments writes ONLY rework_constraints without changing template/motion/text
                constraint_txt = "Keep both hands anatomically natural with five distinct fingers; hold microphone handle solidly in right hand."
                upd = core.update_project_segments(
                    project_id="01_神父-测试-flow",
                    workspace_id="ws_oral",
                    segment_updates=[{"index": 1, "rework_constraints": constraint_txt}],
                )
                self.assertIn(1, upd["updated_indices"])

                # Verify batch_planner renders final_prompt with original template + motion + Spanish text + constraints!
                pm_reloaded = ProjectModel(p1)
                seg1 = pm_reloaded.spanish_segments[1]
                self.assertEqual(seg1["template_id"], "tpl_priest")
                self.assertEqual(seg1["motion_id"], "mot_slow")
                self.assertEqual(seg1["text"], "Dios nunca te abandona en la tormenta")
                self.assertEqual(seg1["rework_constraints"], constraint_txt)

                batch_res = compute_project_batches(pm_reloaded, p1, tm, cm)
                self.assertFalse(batch_res.get("error"), batch_res)
                all_tasks = [t for b in (batch_res.get("batches") or []) for t in b]
                # Only segment 2 (index 1) has missing video because 1.mp4 & 3.mp4 are still present!
                self.assertEqual(len(all_tasks), 1)
                self.assertEqual(str(all_tasks[0].get("segment_no") or ""), "2")
                fp_rendered = all_tasks[0]["prompt"]
                self.assertIn("Realistic 4K vertical sermon", fp_rendered)
                self.assertIn("Slow steady push-in camera", fp_rendered)
                self.assertIn("Dios nunca te abandona en la tormenta", fp_rendered)
                self.assertIn(constraint_txt, fp_rendered)
            finally:
                tab.cleanup()
                tab.close()
                runner.stop_all()


if __name__ == "__main__":
    unittest.main(verbosity=2)
