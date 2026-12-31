# -*- coding: utf-8 -*-
"""Comprehensive end-to-end verification tests for FlowCue's Duet (制作合成/合拍) module."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from models.config_manager import ConfigManager
from models.creative_atlas_model import (
    ATLAS_TARGET_STAGES,
    DEFAULT_ATLAS_CATEGORIES,
    CreativeAtlasModel,
)
from models.duet_merge_model import DuetMergeProjectModel, parse_pasted_title_phone_rows
from models.duet_person_model import DuetPersonModel, clamp_duration_for_model
from models.duet_viral_library import DuetViralLibraryModel
from services.agy_stage_prompts import (
    STAGE_DUET_PERSON_PROMPTS,
    STAGE_DUET_PLAN_AND_CARDS,
    build_stage_prompt,
)
from services.duet_card_renderer import (
    load_all_card_presets,
    render_html_card_to_png,
    render_qpainter_card_to_png,
)
from services.duet_engine import (
    get_ffmpeg,
    load_all_templates,
    probe_info,
    resolve_phone_start_sec,
)
from services.duet_merge_service import export_merge_project_batch
from services.duet_person_service import (
    build_flow_payload_tasks,
    split_flow_tasks_into_batches,
)
from services.duet_viral_service import import_local_videos_to_library
from services.mcp_core import FlowCueMCPCore
from services.mcp_server import FlowCueMCPDispatcher


class TestDuetModuleEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="flowcue_duet_ut_"))
        self.ws_dir = self.tmp / "app_data"
        self.viral_dir = self.tmp / "viral_lib"
        self.duet_ws = self.tmp / "duet_ws"
        self.atlas_dir = self.tmp / "atlas"
        self.dl_dir = self.tmp / "browser_downloads"
        for d in (self.ws_dir, self.viral_dir, self.duet_ws, self.atlas_dir, self.dl_dir):
            d.mkdir(parents=True, exist_ok=True)

        self.cm = ConfigManager(self.ws_dir)
        self.cm.duet_viral_library_dir = str(self.viral_dir)
        self.cm.duet_workspace_dir = str(self.duet_ws)
        self.cm.atlas_root_dir = str(self.atlas_dir)
        self.cm.batch_browser_download_dir = str(self.dl_dir)
        self.cm.save()

    def test_01_config_and_atlas_categories(self):
        cm2 = ConfigManager(self.ws_dir)
        self.assertEqual(cm2.duet_viral_library_dir, str(self.viral_dir))
        self.assertEqual(cm2.duet_workspace_dir, str(self.duet_ws))
        self.assertEqual(cm2.duet_person_default_model, "omni_1_2_flash")
        self.assertEqual(cm2.duet_person_default_resolution, "720p")

        cat_ids = {c["id"] for c in DEFAULT_ATLAS_CATEGORIES}
        for cid in ("duet_reaction", "duet_layout", "duet_title_card", "duet_phone_card"):
            self.assertIn(cid, cat_ids)
        for st in ("duet_reaction", "duet_layout", "duet_cards"):
            self.assertIn(st, ATLAS_TARGET_STAGES)

        atlas = CreativeAtlasModel(self.atlas_dir)
        card = atlas.save_card({
            "title": "合拍·红金强对比片头标题卡",
            "category": "duet_title_card",
            "summary": "用于祈祷祝福爆帖合拍，通过深红底框与明黄关键词高亮锚定分割线。",
            "core_principles": "1. 字号 74px Oswald 粗体\n2. 落点分割线 y=840px",
            "prompt_blueprint": "[DUET_TITLE_CARD]",
            "pinned": True,
        })
        self.assertEqual(card["category"], "duet_title_card")
        self.assertEqual(card["target_stages"], ["duet_cards"])

    def test_02_templates_presets_and_dual_card_render(self):
        tpls = load_all_templates()
        self.assertGreaterEqual(len(tpls), 48)
        presets = load_all_card_presets()
        self.assertGreaterEqual(len(presets), 150)

        self.assertEqual(resolve_phone_start_sec(50.0, 30.0, "adaptive_55"), 30.0)
        self.assertEqual(resolve_phone_start_sec(20.0, 30.0, "hide"), None)
        self.assertAlmostEqual(resolve_phone_start_sec(20.0, 30.0, "adaptive_55"), 11.0)

        r_qp = render_qpainter_card_to_png(
            {"pos_y": 960, "snap_split": True},
            "ORACIÓN PODEROSA",
            self.tmp / "t_qp.png",
            preset_name="黄金强光贴纸 (El Resplandor Dorado)",
        )
        self.assertTrue(r_qp["ok"] and r_qp["transparent_corners"] and r_qp["has_content"])

        r_html = render_html_card_to_png(
            '<div style="position:absolute;top:1380px;left:90px;right:90px;text-align:center;">'
            '<div style="display:inline-block;background:#128C7E;color:#fff;padding:18px 36px;'
            'border-radius:999px;font-family:Montserrat,sans-serif;font-weight:900;font-size:52px;">'
            'WhatsApp +1 (555) 234-5678</div></div>',
            self.tmp / "p_html.png",
            font_families=["Montserrat"],
        )
        self.assertTrue(r_html["ok"] and r_html["transparent_corners"] and r_html["has_content"])

    def test_03_full_pipeline_viral_person_merge_mcp(self):
        ff = get_ffmpeg()
        src_dir = self.tmp / "src_media"
        src_dir.mkdir()

        # Generate synthetic viral videos (v1, reencoded v1 duplicate, distinct v2)
        v1 = src_dir / "blessing_01.mp4"
        v1_dup = src_dir / "blessing_01_reenc.mp4"
        v2 = src_dir / "miracle_02.mp4"
        subprocess.run([ff, "-y", "-f", "lavfi", "-i", "testsrc=size=540x960:rate=25:duration=5",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(v1)], check=True, capture_output=True)
        subprocess.run([ff, "-y", "-i", str(v1), "-vf", "scale=360:640", "-c:v", "libx264", "-crf", "27",
                        "-c:a", "aac", str(v1_dup)], check=True, capture_output=True)
        subprocess.run([ff, "-y", "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=25:duration=5",
                        "-f", "lavfi", "-i", "sine=frequency=520:duration=5",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(v2)], check=True, capture_output=True)

        vlib = DuetViralLibraryModel(self.viral_dir)
        imp = import_local_videos_to_library(vlib, [v1, v1_dup, v2], dedup_threshold=0.95)
        self.assertEqual(imp["imported_count"], 2)
        self.assertEqual(imp["skipped_count"], 1)

        # Save opening ASR with word timestamps for title-end alignment
        v_list = vlib.list_videos()
        v_first = next(x for x in v_list if "blessing" in x["filename"])
        vlib.save_opening_asr(
            v_first["video_id"],
            transcript="Oración milagrosa para tu familia hoy escucha con fe",
            words=[
                {"word": "Oración", "start": 0.2, "end": 0.8},
                {"word": "milagrosa", "start": 0.85, "end": 1.5},
                {"word": "para", "start": 1.55, "end": 1.8},
                {"word": "tu", "start": 1.85, "end": 2.05},
                {"word": "familia", "start": 2.1, "end": 2.75},
                {"word": "hoy", "start": 2.8, "end": 3.2},
            ],
            language="es",
        )

        # Person tasks (daily folder isolation + Flow payload routing to 合拍/YYYY-MM-DD/)
        from PIL import Image
        img1 = src_dir / "p_alice.png"
        img2 = src_dir / "p_bob.png"
        Image.new("RGB", (320, 480), (200, 120, 90)).save(img1)
        Image.new("RGB", (320, 480), (80, 140, 210)).save(img2)

        pmodel = DuetPersonModel(self.duet_ws, config_manager=self.cm)
        added = pmodel.add_image_tasks([img1, img2], date_str="2026-12-20")
        self.assertEqual([t["name"] for t in added], ["01", "02"])
        self.assertEqual(clamp_duration_for_model("veo_3_1_lite", 10), 8)
        self.assertEqual(clamp_duration_for_model("veo_3_1_lite_low_priority", 5), 4)

        pmodel.update_tasks_bulk([{"task_id": added[0]["task_id"], "new_name": "拉美阿姨"}], date_str="2026-12-20")
        ftasks = build_flow_payload_tasks(pmodel, date_str="2026-12-20", config_manager=self.cm)
        self.assertEqual(ftasks[0]["download_path"], "合拍/2026-12-20/拉美阿姨.mp4")
        self.assertEqual(ftasks[1]["download_path"], "合拍/2026-12-20/02.mp4")
        batches = split_flow_tasks_into_batches(ftasks, max_points_per_batch=50)
        self.assertEqual(len(batches), 1)

        # Simulate generated person videos landing in browser_downloads/合拍/2026-12-20/
        dl_day = pmodel.day_videos_dir("2026-12-20")
        dl_day.mkdir(parents=True, exist_ok=True)
        for nm in ("拉美阿姨.mp4", "02.mp4"):
            subprocess.run([ff, "-y", "-f", "lavfi", "-i", "smptebars=size=540x960:rate=25:duration=2",
                            "-f", "lavfi", "-i", "sine=frequency=880:duration=2",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(dl_day / nm)],
                           check=True, capture_output=True)
        ready_p = pmodel.list_ready_person_videos("2026-12-20")
        self.assertEqual(len(ready_p), 2)

        # History copy test to next day
        copy_res = pmodel.copy_tasks_from_date("2026-12-20", target_date="2026-12-21")
        self.assertEqual(copy_res["copied"], 2)
        self.assertEqual(len(pmodel.list_ready_person_videos("2026-12-21")), 2)

        # Merge tasks + MCP tool calls end-to-end
        rows = parse_pasted_title_phone_rows("Oración milagrosa para tu familia hoy\t+1 555-1234\nUn milagro hoy\t+1 555-1234")
        self.assertEqual(len(rows), 2)
        mmodel = DuetMergeProjectModel(self.duet_ws, config_manager=self.cm)
        mmodel.add_tasks_from_rows(rows, date_str="2026-12-20")

        core = FlowCueMCPCore(self.ws_dir, notify_ui=False)
        disp = FlowCueMCPDispatcher(core)
        tools_resp = disp.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
        for expected in (
            "flowcue_list_duet_viral_videos",
            "flowcue_get_duet_viral_detail",
            "flowcue_list_duet_person_tasks",
            "flowcue_update_duet_person_tasks",
            "flowcue_list_duet_reaction_presets",
            "flowcue_save_duet_reaction_preset",
            "flowcue_get_duet_merge_workspace",
            "flowcue_render_duet_card_png",
            "flowcue_save_duet_merge_plan",
        ):
            self.assertIn(expected, tool_names)

        ws_data = core.get_duet_merge_workspace(date_str="2026-12-20")
        self.assertEqual(ws_data["task_count"], 2)
        self.assertEqual(len(ws_data["ready_person_videos"]), 2)
        self.assertEqual(len(ws_data["viral_videos"]), 2)

        # AI renders card & saves merge plan via MCP
        card_r = core.render_duet_card_png(
            engine="html",
            out_filename="ut_title_01.png",
            html_content='<div style="position:absolute;top:820px;left:60px;right:60px;text-align:center;"><span style="font-family:Oswald,sans-serif;font-size:66px;font-weight:900;color:#fff;background:#b91c1c;padding:12px 24px;border-radius:16px;">ORACIÓN MILAGROSA</span></div>',
            font_families=["Oswald"],
        )
        self.assertTrue(card_r["ok"])
        t0 = ws_data["project"]["tasks"][0]
        save_r = core.save_duet_merge_plan(
            date_str="2026-12-20",
            task_plans=[{
                "task_id": t0["task_id"],
                "viral_video_id": v_first["video_id"],
                "template_name": "平行分屏·上1 / 下2",
                "person_names": ["拉美阿姨", "02"],
                "title_card_mode": "image",
                "title_card_png": card_r["path"],
            }],
        )
        self.assertEqual(save_r["updated_count"], 1)
        # Verify title_end_sec was auto-aligned from opening_words -> 3.2s!
        proj_after = mmodel.load_project("2026-12-20")
        self.assertAlmostEqual(proj_after["tasks"][0]["title_end_sec"], 3.2, delta=0.25)

        # Render final duet video
        proj_after["out_w"], proj_after["out_h"] = 540, 960
        mmodel.save_project(proj_after, "2026-12-20")
        exp = export_merge_project_batch(mmodel, vlib, date_str="2026-12-20", task_ids=[t0["task_id"]])
        self.assertEqual(exp["done"], 1)
        out_info = probe_info(exp["outputs"][0])
        self.assertAlmostEqual(out_info["duration"], 5.0, delta=0.35)
        self.assertTrue(out_info["has_audio"])

    def test_04_agy_stage_prompts_and_offscreen_gui(self):
        p1 = build_stage_prompt(STAGE_DUET_PERSON_PROMPTS, {"date": "2026-12-20"})
        p2 = build_stage_prompt(STAGE_DUET_PLAN_AND_CARDS, {"date": "2026-12-20", "person_date": "2026-12-20"})
        self.assertIn("flowcue_list_duet_person_tasks", p1)
        self.assertIn("flowcue_get_duet_merge_workspace", p2)

        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PyQt6.QtWidgets import QApplication
        from views.duet_video_tab import DuetVideoTabWidget

        app = QApplication.instance() or QApplication([])
        tab = DuetVideoTabWidget(self.cm)
        self.assertEqual(tab.sub_tabs.count(), 3)
        tab.close()


if __name__ == "__main__":
    unittest.main()
