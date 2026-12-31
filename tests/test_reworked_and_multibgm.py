# -*- coding: utf-8 -*-
"""Regression tests for:
1. Reworked segment status ('🔄 已返修') after re-downloading / adopting a reworked video
   (preserving rework_note, ignoring skipped downloads, unblocking rework gate, UI widgets).
2. Multi-track BGM config (2~4 acts), MCP set_project_bgm, BgmLibraryModel slot-safe
   auto-linking (out-of-order completion without clobbering siblings), and edit brief/UI.
"""

from __future__ import annotations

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

from models.agy_config import normalize_agy_config  # noqa: E402
from models.bgm_library_model import BgmLibraryModel  # noqa: E402
from models.story_edit_notes import (  # noqa: E402
    EDIT_NOTES_FILENAME,
    build_ai_edit_brief_markdown,
    get_project_review_summary,
    get_segment_note_state,
    load_project_edit_notes,
    mark_project_segment_reworked,
    mark_segment_reworked,
    normalize_bgm_config,
    save_project_edit_notes,
    set_segment_approved,
    set_segment_note,
)
from services.agy_stage_prompts import STAGE_PLAN_STORY_BGM, build_stage_prompt  # noqa: E402
from services.mcp_core import FlowCueMCPCore  # noqa: E402
from services.mcp_server import FlowCueMCPDispatcher  # noqa: E402
from services.muse_sheet_service import (  # noqa: E402
    compute_project_muse_status,
    download_muse_segment_video,
    save_download_tracker,
)
from services.story_video_service import MIN_VALID_VIDEO_BYTES, adopt_downloaded_videos_for_project  # noqa: E402


class TestReworkedAndMultiBgm(unittest.TestCase):
    def test_01_reworked_state_transitions_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "P01_test"
            pdir.mkdir()
            # Untouched project without edit_notes.json must not get a file created
            self.assertFalse(mark_project_segment_reworked(pdir, "SEG01"))
            self.assertFalse((pdir / EDIT_NOTES_FILENAME).exists())

            notes = load_project_edit_notes(pdir, "P01_test")
            set_segment_note(notes, "SEG01", note_mode="rework", rework_note="人物左手穿模，需重生成")
            set_segment_note(notes, "SEG02", note_mode="edit", edit_note="结尾裁掉0.5秒")
            set_segment_approved(notes, "SEG03", True)
            save_project_edit_notes(pdir, notes)

            # Non-rework segments must not change
            self.assertFalse(mark_project_segment_reworked(pdir, "SEG02"))
            self.assertFalse(mark_project_segment_reworked(pdir, "SEG03"))
            self.assertFalse(mark_project_segment_reworked(pdir, "SEG99"))

            # Rework segment transitions once
            self.assertTrue(mark_project_segment_reworked(pdir, "SEG01", reworked_at="2026-12-18 01:00:00"))
            self.assertFalse(mark_project_segment_reworked(pdir, "SEG01"))

            reloaded = load_project_edit_notes(pdir, "P01_test")
            st1 = get_segment_note_state(reloaded, "SEG01")
            self.assertEqual(st1["note_mode"], "reworked")
            self.assertEqual(st1["review_status"], "🔄 已返修")
            self.assertTrue(st1["reworked"])
            self.assertFalse(st1["approved"])
            self.assertEqual(st1["rework_note"], "人物左手穿模，需重生成")
            self.assertEqual(st1["reworked_at"], "2026-12-18 01:00:00")

            # Summary unblocks editing gate and reports reworked_segments
            proj = {
                "dir": str(pdir),
                "name": "P01_test",
                "segments": [
                    {"index": 1, "name": "SEG01", "completed": True, "video_path": str(pdir / "videos" / "01.mp4")},
                    {"index": 2, "name": "SEG02", "completed": True, "video_path": str(pdir / "videos" / "02.mp4")},
                    {"index": 3, "name": "SEG03", "completed": True, "video_path": str(pdir / "videos" / "03.mp4")},
                ],
            }
            summary = get_project_review_summary(proj, reloaded)
            self.assertFalse(summary["has_rework"])
            self.assertTrue(summary["can_enter_editing"])
            self.assertEqual(summary["rework_segments"], [])
            self.assertEqual(summary["reworked_count"], 1)
            self.assertEqual(summary["reworked_segments"][0]["name"], "SEG01")
            self.assertEqual(summary["reworked_segments"][0]["rework_note"], "人物左手穿模，需重生成")

            brief = build_ai_edit_brief_markdown(proj, reloaded)
            self.assertIn("剪辑合成 (EDIT)", brief)
            self.assertIn("🔄 已返修", brief)

            # Re-marking rework clears reworked_at
            set_segment_note(reloaded, "SEG01", note_mode="rework")
            self.assertEqual(get_segment_note_state(reloaded, "SEG01")["reworked_at"], "")

            # Re-transition then approve
            self.assertTrue(mark_segment_reworked(reloaded, "SEG01"))
            set_segment_approved(reloaded, "SEG01", True)
            st1_ok = get_segment_note_state(reloaded, "SEG01")
            self.assertEqual(st1_ok["note_mode"], "none")
            self.assertTrue(st1_ok["approved"])
            self.assertEqual(st1_ok["rework_note"], "人物左手穿模，需重生成")

    def test_02_muse_download_skipped_vs_real_and_adopt(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "P02_muse"
            vdir = pdir / "videos"
            vdir.mkdir(parents=True)
            seg_mp4 = vdir / "EP01_SEG01.mp4"
            seg_mp4.write_bytes(b"0" * (max(MIN_VALID_VIDEO_BYTES, 131072) + 2048))

            notes = load_project_edit_notes(pdir, "P02_muse")
            set_segment_note(notes, "EP01_SEG01", note_mode="rework", rework_note="嘴型不对")
            set_segment_note(notes, "EP01_SEG02", note_mode="rework", rework_note="画面太暗")
            save_project_edit_notes(pdir, notes)

            seg1 = {
                "index": 1,
                "name": "EP01_SEG01",
                "clean_stem": "EP01_SEG01",
                "completed": True,
                "video_path": str(seg_mp4),
            }
            url_old = "https://example.com/v_old.mp4"
            save_download_tracker(
                pdir,
                {
                    "EP01_SEG01": {
                        "seg_name": "EP01_SEG01",
                        "video_url": url_old,
                        "file_id": "",
                        "known_urls": [url_old],
                        "known_file_ids": [],
                        "video_path": str(seg_mp4),
                    }
                },
            )

            # 1) Skipped download must NOT mark reworked
            res_skip = download_muse_segment_video(pdir, seg1, url_old, skip_if_same=True)
            self.assertTrue(res_skip["ok"], res_skip)
            self.assertTrue(res_skip.get("skipped"))
            self.assertEqual(get_segment_note_state(load_project_edit_notes(pdir), "EP01_SEG01")["note_mode"], "rework")

            # 2) Real new download MUST mark reworked & preserve rework_note
            url_new = "https://example.com/v_new.mp4"

            def _fake_downloader(_url, tmp_dir):
                out = Path(tmp_dir) / "raw.mp4"
                out.write_bytes(b"1" * (max(MIN_VALID_VIDEO_BYTES, 131072) + 4096))
                return out, ""

            res_ok = download_muse_segment_video(
                pdir,
                seg1,
                url_new,
                round_no=2,
                skip_if_same=True,
                downloader_fn=_fake_downloader,
                probe_fn=lambda _p: {"valid": True, "duration": 10.0, "width": 720, "height": 1280},
            )
            self.assertTrue(res_ok["ok"], res_ok)
            self.assertFalse(res_ok.get("skipped"))
            self.assertTrue(res_ok.get("marked_reworked"))
            st1 = get_segment_note_state(load_project_edit_notes(pdir), "EP01_SEG01")
            self.assertEqual(st1["note_mode"], "reworked")
            self.assertEqual(st1["rework_note"], "嘴型不对")

            # compute_project_muse_status should NOT flag reworked segment as untracked_rework
            status_map = compute_project_muse_status(
                {"dir": str(pdir), "name": "P02_muse", "segments": [seg1]},
                [
                    {
                        "project_name": "P02_muse",
                        "segment_name": "EP01_SEG01",
                        "task_id": "T1",
                        "round": 2,
                        "status": "done",
                        "status_raw": "已完成",
                        "video_url": url_new,
                        "rework_video_url": url_new,
                        "video_file_id": "",
                    }
                ],
            )
            self.assertEqual(status_map["EP01_SEG01"]["ui_state"], "downloaded")

            # 3) adopt_downloaded_videos_for_project also transitions rework -> reworked
            dl_dir = Path(tmp) / "browser_downloads"
            dl_dir.mkdir()
            (dl_dir / "EP01_SEG02.mp4").write_bytes(b"2" * (MIN_VALID_VIDEO_BYTES + 1024))
            moved, names = adopt_downloaded_videos_for_project(
                {
                    "dir": str(pdir),
                    "name": "P02_muse",
                    "segments": [
                        {"index": 2, "name": "EP01_SEG02", "clean_stem": "EP01_SEG02", "completed": False, "dir": ""},
                    ],
                },
                [dl_dir],
            )
            self.assertEqual(moved, 1)
            self.assertEqual(names, ["EP01_SEG02.mp4"])
            st2 = get_segment_note_state(load_project_edit_notes(pdir), "EP01_SEG02")
            self.assertEqual(st2["note_mode"], "reworked")
            self.assertEqual(st2["rework_note"], "画面太暗")

    def test_03_multitrack_bgm_mcp_and_slot_safe_autolink(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = base / "appdata"
            lib_dir = base / "bgm_lib"
            stories_root = base / "stories"
            proj_dir = stories_root / "S01_三幕反转"
            proj_dir.mkdir(parents=True)

            core = FlowCueMCPCore(data_dir)
            core._cm().bgm_library_dir = str(lib_dir)
            core._cm().save()
            disp = FlowCueMCPDispatcher(core)

            model = BgmLibraryModel(data_dir, str(lib_dir))
            created = model.add_tasks(
                [
                    {"title": "寒夜泣血大提琴", "tags": ["悲伤", "压抑"], "prompt": "tragic cello, instrumental only", "linked_project_name": proj_dir.name, "linked_project_dir": str(proj_dir)},
                    {"title": "热饭暖心弦乐", "tags": ["温情", "感人"], "prompt": "heartwarming strings, instrumental only", "linked_project_name": proj_dir.name, "linked_project_dir": str(proj_dir)},
                    {"title": "华丽登场铜管", "tags": ["燃向", "反转"], "prompt": "triumphant brass, instrumental only", "linked_project_name": proj_dir.name, "linked_project_dir": str(proj_dir)},
                ]
            )
            t1, t2, t3 = [c["task_id"] for c in created]

            # Register via MCP dispatcher with bgm_tracks
            resp = disp.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "flowcue_set_project_bgm",
                        "arguments": {
                            "project_name_or_dir": str(proj_dir),
                            "mode": "generate",
                            "bgm_tracks": [
                                {"act": "第1幕", "emotion": "凄惨低谷", "segment_range": "SEG01-SEG04", "bgm_task_id": t1, "bgm_title": "寒夜泣血大提琴"},
                                {"act": "第2幕", "emotion": "温馨转暖", "segment_range": "SEG05-SEG08", "bgm_task_id": t2, "bgm_title": "热饭暖心弦乐"},
                                {"act": "第3幕", "emotion": "激昂反转", "segment_range": "SEG09-SEG12", "bgm_task_id": t3, "bgm_title": "华丽登场铜管"},
                            ],
                        },
                    },
                }
            )
            self.assertNotIn("error", resp, resp)
            cfg0 = load_project_edit_notes(proj_dir)["bgm_config"]
            self.assertEqual(cfg0["mode"], "generate")
            self.assertEqual(len(cfg0["bgm_tracks"]), 3)
            self.assertEqual(cfg0["bgm_task_id"], t1)

            # Complete out of order: t2 -> t1 -> t3; verify no clobbering and mode stays generate until all 3 done
            with mock.patch("models.bgm_library_model._probe_audio_duration", return_value=32.0):
                r2 = model.save_generated_audio(t2, b"ID3_T2" + b"\x00" * 8192, ext=".mp3")
                c_after_2 = load_project_edit_notes(proj_dir)["bgm_config"]
                self.assertEqual(c_after_2["mode"], "generate")
                self.assertEqual(c_after_2["bgm_tracks"][0]["bgm_path"], "")
                self.assertEqual(Path(c_after_2["bgm_tracks"][1]["bgm_path"]).resolve(), Path(r2["track"]["path"]).resolve())
                self.assertEqual(c_after_2["bgm_tracks"][2]["bgm_path"], "")

                r1 = model.save_generated_audio(t1, b"ID3_T1" + b"\x00" * 8192, ext=".mp3")
                c_after_1 = load_project_edit_notes(proj_dir)["bgm_config"]
                self.assertEqual(c_after_1["mode"], "generate")
                self.assertEqual(Path(c_after_1["bgm_tracks"][0]["bgm_path"]).resolve(), Path(r1["track"]["path"]).resolve())
                self.assertEqual(Path(c_after_1["bgm_tracks"][1]["bgm_path"]).resolve(), Path(r2["track"]["path"]).resolve())

                r3 = model.save_generated_audio(t3, b"ID3_T3" + b"\x00" * 8192, ext=".mp3")
                c_after_3 = load_project_edit_notes(proj_dir)["bgm_config"]
                self.assertEqual(c_after_3["mode"], "library")
                self.assertEqual(Path(c_after_3["bgm_tracks"][2]["bgm_path"]).resolve(), Path(r3["track"]["path"]).resolve())
                self.assertEqual(Path(c_after_3["bgm_path"]).resolve(), Path(r1["track"]["path"]).resolve())

            brief = build_ai_edit_brief_markdown({"dir": str(proj_dir), "name": proj_dir.name, "segments": []})
            self.assertIn("## 🎵 本片统一配乐配置", brief)
            self.assertIn("多幕分轨情绪配乐", brief)
            self.assertIn("凄惨低谷", brief)
            self.assertIn("温馨转暖", brief)
            self.assertIn("激昂反转", brief)

            # Normalization keeps backward-compat with empty/single configs
            self.assertEqual(normalize_bgm_config(None)["bgm_tracks"], [])

            # Stage prompt mentions multi-track 2~3 (max 4), 8->10, and bgm_tracks
            prompt = build_stage_prompt(
                STAGE_PLAN_STORY_BGM,
                {"project_name": proj_dir.name, "project_dir": str(proj_dir)},
                agy_config=normalize_agy_config({}),
            )
            self.assertIn("2~3", prompt)
            self.assertIn("8 分拉满到 10 分", prompt)
            self.assertIn("bgm_tracks", prompt)

    def test_04_story_review_widget_reworked_and_multibgm_ui(self):
        from PyQt6.QtWidgets import QApplication
        from views.story_review_widget import StoryReviewWidget

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "P04_ui"
            vdir = pdir / "videos"
            vdir.mkdir(parents=True)
            v1 = vdir / "01.mp4"
            v2 = vdir / "02.mp4"
            v1.write_bytes(b"0" * (MIN_VALID_VIDEO_BYTES + 1024))
            v2.write_bytes(b"0" * (MIN_VALID_VIDEO_BYTES + 1024))

            bgm1 = Path(tmp) / "m1.mp3"
            bgm2 = Path(tmp) / "m2.mp3"
            bgm1.write_bytes(b"ID3_1")

            notes = load_project_edit_notes(pdir, "P04_ui")
            set_segment_note(notes, "SEG01", note_mode="rework", rework_note="眼神不对")
            mark_segment_reworked(notes, "SEG01")
            set_segment_note(notes, "SEG02", note_mode="rework", rework_note="背景闪烁")
            notes["bgm_config"] = {
                "mode": "generate",
                "bgm_tracks": [
                    {"act": "第1幕", "emotion": "凄惨", "bgm_path": str(bgm1), "bgm_title": "曲1"},
                    {"act": "第2幕", "emotion": "激昂", "bgm_task_id": "tid2", "bgm_title": "曲2"},
                ],
            }
            save_project_edit_notes(pdir, notes)

            proj = {
                "dir": str(pdir),
                "name": "P04_ui",
                "segments": [
                    {"index": 1, "name": "SEG01", "completed": True, "video_path": str(v1), "duration": 10},
                    {"index": 2, "name": "SEG02", "completed": True, "video_path": str(v2), "duration": 10},
                ],
            }
            w = StoryReviewWidget()
            try:
                w.set_project(proj, initial_seg_index=0)
                app.processEvents()

                # Filter pills & counts
                self.assertIn("reworked", w._filter_buttons)
                self.assertEqual(w._filter_buttons["reworked"].text(), "已返修 (1)")
                self.assertEqual(w._filter_buttons["rework"].text(), "返修 (1)")
                self.assertTrue(w._segment_matches_filter(0, "reworked"))
                self.assertFalse(w._segment_matches_filter(1, "reworked"))

                # Card badge & preserved rework note
                c0 = w._cards[0]
                self.assertEqual(c0.lbl_badge.text(), "🔄 已返修")
                self.assertIn("眼神不对", c0.lbl_note_preview.text())

                # Inspector displays rework_note & reworked hint
                self.assertIn("已返修", w.lbl_mode_hint.text())
                self.assertEqual(w.txt_seg_note.toPlainText(), "眼神不对")

                # Switching to Edit mode must NOT dump rework_note into edit_note
                w._on_mode_button_clicked("edit")
                st0_after_edit = get_segment_note_state(w._notes_data, "SEG01")
                self.assertEqual(st0_after_edit["edit_note"], "")
                self.assertEqual(st0_after_edit["rework_note"], "眼神不对")

                # Multi-BGM label reflects 1/2 ready, then 2/2 ready once bgm2 exists
                self.assertIn("多段配乐 (1/2 已就绪)", w.lbl_bgm_selected.text())
                self.assertIn("凄惨 / 激昂", w.lbl_bgm_selected.text())

                # Changing volume must preserve bgm_tracks
                w.spin_bgm_vol.setValue(22)
                self.assertEqual(len(w._notes_data["bgm_config"]["bgm_tracks"]), 2)

                bgm2.write_bytes(b"ID3_2")
                cfg_ready = dict(w._notes_data["bgm_config"])
                cfg_ready["mode"] = "library"
                cfg_ready["bgm_tracks"][1]["bgm_path"] = str(bgm2)
                w._apply_bgm_config_to_ui(cfg_ready)
                self.assertIn("多段配乐 (2/2 已就绪)", w.lbl_bgm_selected.text())

                # notify_external_segment_reworked transitions SEG02 in memory & clears loaded sig
                self.assertIsNotNone(w._loaded_project_sig)
                w.notify_external_segment_reworked(str(pdir), "SEG02")
                self.assertIsNone(w._loaded_project_sig)
                self.assertEqual(get_segment_note_state(w._notes_data, "SEG02")["note_mode"], "reworked")
                self.assertEqual(w._filter_buttons["rework"].text(), "返修 (0)")
                self.assertIn("已返修", w.lbl_rework_gate.text())

                # Select SEG02 (reworked), typing directly updates rework_note without polluting edit_note or locking rework
                w.select_segment_index(1)
                w.txt_seg_note.setPlainText("背景闪烁（已重下待复核）")
                st2_typed = get_segment_note_state(w._notes_data, "SEG02")
                self.assertEqual(st2_typed["note_mode"], "reworked")
                self.assertEqual(st2_typed["edit_note"], "")
                self.assertEqual(st2_typed["rework_note"], "背景闪烁（已重下待复核）")

                # Approve SEG02 from reworked -> approved
                w.set_current_segment_approved(True)
                self.assertTrue(get_segment_note_state(w._notes_data, "SEG02")["approved"])
                self.assertEqual(w._filter_buttons["approved"].text(), "通过 (1)")
            finally:
                w.release_media()
                w.deleteLater()
                app.processEvents()

    def test_05_rework_only_submit_and_block_old_download(self):
        from models.story_project_model import STORY_PLATFORM_MUSE
        from services.muse_sheet_service import (
            MUSE_SHEET_TEMPLATE_ID,
            build_submission_manifest,
            summarize_muse_projects,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            valid_mp4 = b"\x00\x00\x00\x18ftypmp42" + b"X" * max(MIN_VALID_VIDEO_BYTES, 131072)

            def _mk_proj(name: str, seg_specs: list[tuple[str, bool]]):
                pdir = root / name
                vdir = pdir / "videos"
                vdir.mkdir(parents=True)
                segs = []
                for idx, (sn, done) in enumerate(seg_specs, 1):
                    vp = vdir / f"{sn}.mp4"
                    if done:
                        vp.write_bytes(valid_mp4)
                    segs.append({
                        "index": idx,
                        "name": sn,
                        "clean_stem": sn,
                        "platform": STORY_PLATFORM_MUSE,
                        "duration": 10,
                        "completed": done,
                        "video_path": str(vp) if done else "",
                        "target_video_path": str(vp),
                        "images": [],
                        "prompt": f"提示词 {sn}",
                    })
                return {"name": name, "dir": str(pdir), "meta": {"task_id": name}, "segments": segs}

            # Project A: 3/3 all completed, no rework (like T000088/92/93/96/97)
            p_done = _mk_proj("T88", [("S01", True), ("S02", True), ("S03", True)])
            # Project B: brand-new 0/2, no rework (must NOT be submitted by rework_only!)
            p_new = _mk_proj("T99", [("S01", False), ("S02", False)])
            # Project C: like T000095 — 2 done healthy, 1 split-added missing (S02_new),
            #   1 rework with old R1 moved to 返修/ (S03_rw_moved),
            #   1 rework with old R1 still in videos/ (S04_rw_unmoved),
            #   1 rework whose R2 is already pending on sheet (S05_rw_pending)
            p_rw = _mk_proj("T95", [
                ("S01_ok", True),
                ("S02_new", False),
                ("S03_rw_moved", False),
                ("S04_rw_unmoved", True),
                ("S05_rw_pending", False),
            ])
            notes_rw = load_project_edit_notes(p_rw["dir"], "T95")
            set_segment_note(notes_rw, "S03_rw_moved", note_mode="rework", rework_note="换动作")
            set_segment_note(notes_rw, "S04_rw_unmoved", note_mode="rework", rework_note="微调眼神")
            set_segment_note(notes_rw, "S05_rw_pending", note_mode="rework", rework_note="已重提R2")
            save_project_edit_notes(p_rw["dir"], notes_rw)

            # Tracker records old R1 links for T95 S01/S03/S04/S05
            save_download_tracker(p_rw["dir"], {
                "S01_ok": {"video_url": "https://drive.google.com/file/d/1OLD_S01_AAA/view", "file_id": "1OLD_S01_AAA", "task_id": "T95::S01_ok::R1"},
                "S03_rw_moved": {"video_url": "https://drive.google.com/file/d/1OLD_S03_AAA/view", "file_id": "1OLD_S03_AAA", "task_id": "T95::S03_rw_moved::R1"},
                "S04_rw_unmoved": {"video_url": "https://drive.google.com/file/d/1OLD_S04_AAA/view", "file_id": "1OLD_S04_AAA", "task_id": "T95::S04_rw_unmoved::R1"},
                "S05_rw_pending": {"video_url": "https://drive.google.com/file/d/1OLD_S05_AAA/view", "file_id": "1OLD_S05_AAA", "task_id": "T95::S05_rw_pending::R1"},
            })

            def _srow(tid, proj, seg, st, url="", rnd=1, rn=2):
                from services.ref_video_downloader import extract_gdrive_file_id
                return {
                    "row_number": rn, "task_id": tid, "project_name": proj, "segment_name": seg,
                    "round": rnd, "status": st, "status_raw": "已完成" if st == "done" else "待领取",
                    "orig_video_url": url, "rework_video_url": "", "video_url": url,
                    "video_file_id": extract_gdrive_file_id(url) if url else "",
                    "assignee": "", "updated_at": "", "qc_status": "", "fail_note": "", "edit_memo": "",
                }

            sheet_rows = [
                _srow("T88::S01::R1", "T88", "S01", "done", "https://drive.google.com/file/d/1T88_01/view", 1, 2),
                _srow("T88::S02::R1", "T88", "S02", "done", "https://drive.google.com/file/d/1T88_02/view", 1, 3),
                _srow("T88::S03::R1", "T88", "S03", "done", "https://drive.google.com/file/d/1T88_03/view", 1, 4),
                _srow("T95::S01_ok::R1", "T95", "S01_ok", "done", "https://drive.google.com/file/d/1OLD_S01_AAA/view", 1, 5),
                _srow("T95::S03_rw_moved::R1", "T95", "S03_rw_moved", "done", "https://drive.google.com/file/d/1OLD_S03_AAA/view", 1, 6),
                _srow("T95::S04_rw_unmoved::R1", "T95", "S04_rw_unmoved", "done", "https://drive.google.com/file/d/1OLD_S04_AAA/view", 1, 7),
                _srow("T95::S05_rw_pending::R1", "T95", "S05_rw_pending", "void", "https://drive.google.com/file/d/1OLD_S05_AAA/view", 1, 8),
                _srow("T95::S05_rw_pending::R2", "T95", "S05_rw_pending", "pending", "", 2, 9),
            ]

            # 1) Old R1 videos for reworked segments MUST be 'local_rework', NOT 'ready_to_download' (even when moved away!)
            smap = compute_project_muse_status(p_rw, sheet_rows)
            self.assertEqual(smap["S01_ok"]["ui_state"], "downloaded")
            self.assertEqual(smap["S02_new"]["ui_state"], "not_submitted")
            self.assertEqual(smap["S03_rw_moved"]["ui_state"], "local_rework")
            self.assertEqual(smap["S04_rw_unmoved"]["ui_state"], "local_rework")
            self.assertEqual(smap["S05_rw_pending"]["ui_state"], "pending")
            counts = summarize_muse_projects([p_done, p_new, p_rw], sheet_rows)
            self.assertEqual(counts["ready_to_download"], 0)
            self.assertEqual(counts["local_rework"], 2)

            # 2) Defense-in-depth: download_muse_segment_video refuses to re-download old R1 even when local mp4 is missing
            called = []
            res_blk = download_muse_segment_video(
                p_rw["dir"], p_rw["segments"][2],
                "https://drive.google.com/file/d/1OLD_S03_AAA/view",
                task_id="T95::S03_rw_moved::R1", skip_if_same=True,
                downloader_fn=lambda u, d: (called.append(u), (None, "should not run"))[1],
            )
            self.assertTrue(res_blk["ok"] and res_blk.get("skipped"))
            self.assertEqual(res_blk.get("skip_reason"), "rework_old_link")
            self.assertEqual(called, [])
            self.assertEqual(get_segment_note_state(load_project_edit_notes(p_rw["dir"]), "S03_rw_moved")["note_mode"], "rework")

            # 3) rework_only=True submits ONLY S02_new, S03_rw_moved, S04_rw_unmoved (NOT T88, NOT T99, NOT S01_ok, NOT S05_rw_pending!)
            m_done_rw = build_submission_manifest(p_done, sheet_rows, sheet_id=MUSE_SHEET_TEMPLATE_ID, rework_only=True, write_file=False)
            self.assertEqual(m_done_rw["items"], [])
            self.assertEqual(len(m_done_rw["skipped_completed"]), 3)

            m_new_rw = build_submission_manifest(p_new, sheet_rows, sheet_id=MUSE_SHEET_TEMPLATE_ID, rework_only=True, write_file=False)
            self.assertEqual(m_new_rw["items"], [])
            self.assertEqual(m_new_rw["skipped_not_rework"], ["S01", "S02"])

            m_rw_only = build_submission_manifest(p_rw, sheet_rows, sheet_id=MUSE_SHEET_TEMPLATE_ID, rework_only=True, write_file=False)
            names_rw = [it["segment_name"] for it in m_rw_only["items"]]
            self.assertEqual(names_rw, ["S02_new", "S03_rw_moved", "S04_rw_unmoved"])
            by_name = {it["segment_name"]: it for it in m_rw_only["items"]}
            self.assertEqual(by_name["S02_new"]["submit_reason"], "rework_new")
            self.assertEqual(by_name["S02_new"]["round"], 1)
            self.assertEqual(by_name["S03_rw_moved"]["submit_reason"], "rework")
            self.assertEqual(by_name["S03_rw_moved"]["round"], 2)
            self.assertEqual(by_name["S03_rw_moved"]["supersede_task_id"], "T95::S03_rw_moved::R1")
            self.assertFalse(by_name["S03_rw_moved"]["old_video_still_local"])
            self.assertTrue(by_name["S04_rw_unmoved"]["old_video_still_local"])
            self.assertIn("S05_rw_pending", m_rw_only["skipped_active"])

            # 4) Normal submit (rework_only=False) includes S02_new + S03_rw_moved (moved!), skips S04_rw_unmoved into skipped_rework_unmoved
            m_norm = build_submission_manifest(p_rw, sheet_rows, sheet_id=MUSE_SHEET_TEMPLATE_ID, rework_only=False, write_file=False)
            self.assertEqual([it["segment_name"] for it in m_norm["items"]], ["S02_new", "S03_rw_moved"])
            self.assertEqual(m_norm["skipped_rework_unmoved"], ["S04_rw_unmoved"])

            # 5) Once Muse finishes R2 with a brand-new URL -> S03_rw_moved flips to ready_to_download (rework_updated)
            sheet_r2 = list(sheet_rows) + [_srow("T95::S03_rw_moved::R2", "T95", "S03_rw_moved", "done", "https://drive.google.com/file/d/1NEW_S03_BBB/view", 2, 10)]
            smap_r2 = compute_project_muse_status(p_rw, sheet_r2)
            self.assertEqual(smap_r2["S03_rw_moved"]["ui_state"], "ready_to_download")
            self.assertEqual(smap_r2["S03_rw_moved"]["download_reason"], "rework_updated")
            # And rework_only=True now skips S03_rw_moved because the new reworked video is already ready to download!
            m_rw_after = build_submission_manifest(p_rw, sheet_r2, sheet_id=MUSE_SHEET_TEMPLATE_ID, rework_only=True, write_file=False)
            self.assertNotIn("S03_rw_moved", [it["segment_name"] for it in m_rw_after["items"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
