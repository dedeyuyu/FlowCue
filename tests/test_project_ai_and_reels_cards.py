# -*- coding: utf-8 -*-
"""
End-to-end tests for:
  1. Project Management Antigravity CLI AI stages (Select Presets, Fix Segment Text, Canva Title Card) & Skills UI.
  2. MCP `flowcue_update_project_segments` (auto length/duration recalc, prompt sync, custom_srt_text sync) & `flowcue_update_project_reels_cards`.
  3. Reels Card Helper: quoted/unquoted title extraction, Gladia word-level & SRT timeline alignment (6.5s / 7.0s / 3.0s), local phone card matching (30s -> end), short-video guard.
  4. ConfigManager Reels card dirs + ImportDialog 9-column import (`title_brief`, `phone_card`).
  5. Offscreen GUI integration: ProjectWorkspacePage batch AI enqueue, ProjectDetailWidget / VideoCompareWidget manual AI text fix, BatchReelsTabWidget native card drawer + slim mode + payload card enrichment.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image
from PyQt6.QtWidgets import QApplication, QMessageBox

from models.agy_config import DEFAULT_STAGE_SKILLS, STAGE_ORDER, normalize_agy_config
from models.config_manager import ConfigManager
from models.project_model import ProjectModel
from models.storage_manager import StorageManager
from models.template_manager import TemplateManager
from services.agy_runner import AgyRunnerManager
from services.agy_stage_prompts import (
    STAGE_META,
    STAGE_PROJECT_FIX_SEGMENT_TEXT,
    STAGE_PROJECT_SELECT_PRESETS,
    STAGE_REELS_DESIGN_TITLE_CARD,
    build_stage_prompt,
)
from services.mcp_core import FlowCueMCPCore
from services.reels_card_helper import (
    build_reels_card_overlays,
    compute_title_card_end_sec,
    extract_canva_template_name,
    extract_title_spoken_text,
    get_daily_title_cards_dir,
    resolve_phone_card_file,
    resolve_title_card_file,
    suggest_title_card_output_path,
)
from views.agy_skills_widget import AgySkillsConfigWidget
from views.batch_reels_tab import BatchReelsTabWidget
from views.import_dialog import ImportDialog
from views.project_workspace_page import ProjectWorkspacePage


def _make_rgba_png(path: Path, color=(255, 215, 0, 220)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (64, 64), color).save(path)


class TestProjectAiAndReelsCards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_01_stages_prompts_and_skills_widget(self):
        for st in (
            STAGE_PROJECT_SELECT_PRESETS,
            STAGE_PROJECT_FIX_SEGMENT_TEXT,
            STAGE_REELS_DESIGN_TITLE_CARD,
        ):
            self.assertIn(st, STAGE_ORDER)
            self.assertIn(st, DEFAULT_STAGE_SKILLS)
            self.assertIn(st, STAGE_META)

        with tempfile.TemporaryDirectory() as tmp:
            skills_root = Path(tmp) / "skills"
            for name in ("OralPresetSkill", "OralFixTextSkill", "CanvaTitleCardSkill"):
                d = skills_root / name
                d.mkdir(parents=True)
                (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: test\n---\n# {name}\n", encoding="utf-8")

            cfg = normalize_agy_config({
                "skills_dir": str(skills_root),
                "stage_skills": {
                    STAGE_PROJECT_SELECT_PRESETS: ["OralPresetSkill"],
                    STAGE_PROJECT_FIX_SEGMENT_TEXT: ["OralFixTextSkill"],
                    STAGE_REELS_DESIGN_TITLE_CARD: ["CanvaTitleCardSkill"],
                },
            })

            p1 = build_stage_prompt(
                STAGE_PROJECT_SELECT_PRESETS,
                {"project_name": "01_Maria", "project_id": "01_Maria", "workspace_id": "ws_1", "agy_config": cfg},
            )
            self.assertIn("OralPresetSkill", p1)
            self.assertIn("flowcue_list_presets", p1)
            self.assertIn("flowcue_update_project_segments", p1)

            p2 = build_stage_prompt(
                STAGE_PROJECT_FIX_SEGMENT_TEXT,
                {
                    "project_name": "01_Maria",
                    "project_id": "01_Maria",
                    "workspace_id": "ws_1",
                    "target_segments": [{"index": 2, "label": "03", "text": "frase sensible", "duration": 6}],
                    "user_note": "Flow 一直提示违规",
                    "agy_config": cfg,
                },
            )
            self.assertIn("OralFixTextSkill", p2)
            self.assertIn("custom_srt_text", p2)
            self.assertIn("frase sensible", p2)
            self.assertIn("Flow 一直提示违规", p2)

            p3 = build_stage_prompt(
                STAGE_REELS_DESIGN_TITLE_CARD,
                {
                    "project_name": "01_Maria",
                    "project_id": "01_Maria",
                    "workspace_id": "ws_1",
                    "title_brief": "“Dios siempre te cuida” 金白粗体",
                    "title_spoken_text": "Dios siempre te cuida",
                    "title_cards_dir": str(Path(tmp) / "cards"),
                    "suggested_title_card_path": str(Path(tmp) / "cards" / "01_Maria_title_card.png"),
                    "agy_config": cfg,
                },
            )
            self.assertIn("CanvaTitleCardSkill", p3)
            self.assertIn("Canva MCP", p3)
            self.assertIn("flowcue_update_project_reels_cards", p3)

            w = AgySkillsConfigWidget()
            w.load_from_config(cfg)
            self.assertEqual(w.list_stages.count(), len(STAGE_ORDER))
            w.close()

    def test_02_mcp_update_segments_syncs_duration_prompt_srt_and_reels_cards(self):
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            ws_dir = tp / "ws_cfg"
            ws_dir.mkdir()
            proj_root = tp / "projects"
            proj_root.mkdir()

            cm = ConfigManager(ws_dir)
            cm.project_workspaces = [{"id": "ws_1", "name": "默认口播", "base_path": str(proj_root)}]
            cm.active_workspace_id = "ws_1"
            cm.reels_title_cards_dir = str(tp / "title_cards")
            cm.reels_phone_cards_dir = str(tp / "phone_cards")
            cm.save()

            tm = TemplateManager(ws_dir)
            tm.templates = [{"id": "tpl_1", "name": "标准口播", "content": "人物说话：{spanish_text} {camera_motion}"}]
            tm.motions = [{"id": "mot_1", "name": "缓慢推进", "content": "slow push in"}]
            tm.save_templates()
            tm.save_motions()

            core = FlowCueMCPCore(ws_dir, notify_ui=False)
            created = core.create_project(
                col1_name="测试口播",
                spanish_text="Primera frase normal. Segunda frase muy prohibida que falla siempre.",
                custom_srt_text="Primera frase normal\nSegunda frase muy prohibida\nque falla siempre",
                segments=[
                    {"text": "Primera frase normal", "duration": 4},
                    {"text": "Segunda frase muy prohibida que falla siempre", "duration": 6, "custom_prompt": "旧词 Segunda frase muy prohibida que falla siempre"},
                ],
                selected_template_id="tpl_1",
                selected_motion_id="mot_1",
                workspace_id="ws_1",
            )
            pid = created["project_id"]

            # AI rewrites segment #1 with a much longer safe text + updates custom_srt_text
            longer_safe = (
                "Segunda oracion completamente segura y amable para compartir un mensaje de paz esperanza y calma con toda tu familia hoy"
            )
            updated = core.update_project_segments(
                project_id=pid,
                workspace_id="ws_1",
                segment_updates=[{
                    "index": 1,
                    "text": longer_safe + "!",
                    "auto_recalc_duration": True,
                    "clear_custom_prompt": True,
                }],
                custom_srt_text="Primera frase normal\nSegunda oracion completamente segura\ny amable para compartir hoy",
                sync_spanish_text=True,
            )
            seg1 = updated["segments"][1]
            self.assertEqual(seg1["text"], longer_safe)
            self.assertEqual(seg1["length"], len(longer_safe))
            expected_dur = cm.get_duration_for_length(len(longer_safe), is_edge=True)
            self.assertEqual(seg1["duration"], expected_dur)
            self.assertEqual(seg1["custom_prompt"], "")
            self.assertIn("Segunda oracion completamente segura", updated["custom_srt_text"])
            self.assertIn(longer_safe, updated["spanish_text"])

            # Reels card回写 + UNC 安全拦截
            card_png = tp / "title_cards" / f"{pid}_title_card.png"
            _make_rgba_png(card_png)
            card_res = core.update_project_reels_cards(
                project_id=pid,
                workspace_id="ws_1",
                title_brief="“Primera frase normal” 金色大字",
                title_spoken_text="Primera frase normal",
                title_card_path=str(card_png),
                phone_card_name="墨西哥热线",
                phone_card_start_sec=30.0,
            )
            self.assertEqual(card_res["title_card_path"], str(card_png.resolve()))
            self.assertEqual(card_res["phone_card_name"], "墨西哥热线")
            self.assertEqual(card_res["phone_card_start_sec"], 30.0)

            with self.assertRaises(ValueError):
                core.update_project_reels_cards(
                    project_id=pid,
                    workspace_id="ws_1",
                    title_card_path=r"\\192.168.1.9\share\evil.png",
                )

    def test_03_reels_card_helper_extraction_alignment_and_phone_match(self):
        # 1) Quoted title mixed with remarks vs pure unquoted title
        self.assertEqual(
            extract_title_spoken_text("“Se Deus já te salvou muitas vezes” 顶部居中金白色粗体描边"),
            "Se Deus já te salvou muitas vezes",
        )
        self.assertEqual(
            extract_title_spoken_text('"Dios siempre está contigo"\n备注：加轻微阴影'),
            "Dios siempre está contigo",
        )
        self.assertEqual(
            extract_title_spoken_text("「No ignores este mensaje」 样式：红色高亮"),
            "No ignores este mensaje",
        )
        self.assertEqual(
            extract_title_spoken_text("标题：Si escuchas esto hoy\n备注：透明底白字"),
            "Si escuchas esto hoy",
        )
        self.assertEqual(
            extract_title_spoken_text("Solo texto puro sin comillas"),
            "Solo texto puro sin comillas",
        )

        # 2) Gladia word-level alignment for 6.5s / 3.0s / 7.0s
        words_65 = [
            {"word": "Se", "start": 0.1, "end": 0.4},
            {"word": "Deus", "start": 0.4, "end": 1.1},
            {"word": "ja", "start": 1.1, "end": 1.5},
            {"word": "te", "start": 1.5, "end": 1.8},
            {"word": "salvou", "start": 1.8, "end": 3.0},
            {"word": "muitas", "start": 3.0, "end": 4.8},
            {"word": "vezes,", "start": 4.8, "end": 6.5},
            {"word": "ouca", "start": 6.6, "end": 7.4},
            {"word": "isso", "start": 7.4, "end": 8.2},
        ]
        end_65, src_65 = compute_title_card_end_sec("Se Deus já te salvou muitas vezes", merged_words=words_65, video_duration=65.0)
        self.assertEqual(src_65, "merged_words")
        self.assertAlmostEqual(end_65, 6.5, places=2)

        end_30, src_30 = compute_title_card_end_sec("Se Deus ja te salvou", merged_words=words_65, video_duration=65.0)
        self.assertEqual(src_30, "merged_words")
        self.assertAlmostEqual(end_30, 3.0, places=2)

        # 3) SRT fallback alignment & phone card matching & 30s -> end overlay builder
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            srt = tp / "demo.srt"
            srt.write_text(
                "1\n00:00:00,000 --> 00:00:07,000\nSi Dios esta contigo hoy\n\n"
                "2\n00:00:07,100 --> 00:00:12,000\nTodo va a mejorar\n",
                encoding="utf-8",
            )
            end_70, src_70 = compute_title_card_end_sec("Si Dios está contigo hoy", srt_path=srt, video_duration=58.0)
            self.assertEqual(src_70, "srt_cue")
            self.assertAlmostEqual(end_70, 7.0, places=2)

            t_dir = tp / "title_cards"
            p_dir = tp / "phone_cards"
            _make_rgba_png(t_dir / "01_Demo_title_card.png")
            _make_rgba_png(p_dir / "墨西哥_热线卡01.png")

            matched_phone = resolve_phone_card_file("墨西哥热线卡01", p_dir)
            self.assertTrue(matched_phone.endswith("墨西哥_热线卡01.png"))

            p_proj = tp / "01_Demo"
            p_proj.mkdir()
            pm = ProjectModel(p_proj)
            pm.title_brief = "“Si Dios está contigo hoy” 粗体白字"
            pm.phone_card_name = "墨西哥热线卡01"
            pm.save()

            built = build_reels_card_overlays(
                pm,
                title_cards_dir=t_dir,
                phone_cards_dir=p_dir,
                srt_path=srt,
                video_duration=62.3,
            )
            self.assertEqual(len(built["overlays"]), 2)
            ov_title, ov_phone = built["overlays"]
            self.assertEqual(ov_title["_flowcueCardKind"], "title_card")
            self.assertEqual(ov_title["startTime"], 0.0)
            self.assertAlmostEqual(ov_title["endTime"], 7.0, places=2)
            self.assertEqual(ov_phone["_flowcueCardKind"], "phone_card")
            self.assertAlmostEqual(ov_phone["startTime"], 30.0, places=2)
            self.assertAlmostEqual(ov_phone["endTime"], 62.3, places=2)

            # Short video <= 30s skips phone card cleanly
            short_built = build_reels_card_overlays(
                pm,
                title_cards_dir=t_dir,
                phone_cards_dir=p_dir,
                srt_path=srt,
                video_duration=24.0,
            )
            self.assertEqual(len(short_built["overlays"]), 1)
            self.assertTrue(short_built["phone_card_skipped_short"])

    def test_04_import_dialog_title_brief_and_phone_card_and_gui_ai_wiring(self):
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            cfg_dir = tp / "cfg"
            cfg_dir.mkdir()
            ws_root = tp / "projects"
            ws_root.mkdir()
            t_dir = tp / "title_cards"
            p_dir = tp / "phone_cards"
            t_dir.mkdir()
            p_dir.mkdir()
            _make_rgba_png(p_dir / "VIP电话卡.png")

            cm = ConfigManager(cfg_dir)
            cm.import_columns = ["name", "chinese", "original", "link", "srt_lines", "title_brief", "phone_card"]
            cm.reels_title_cards_dir = str(t_dir)
            cm.reels_phone_cards_dir = str(p_dir)
            cm.save()
            cm_reloaded = ConfigManager(cfg_dir)
            self.assertEqual(cm_reloaded.reels_title_cards_dir, str(t_dir))
            self.assertEqual(cm_reloaded.reels_phone_cards_dir, str(p_dir))
            self.assertEqual(cm_reloaded.import_columns, cm.import_columns)

            sm = StorageManager(cfg_dir, initial_base_path=ws_root, persist_global=False)
            dlg = ImportDialog(sm, config_manager=cm)
            tsv = (
                "玛丽亚\t中文测试\tDios siempre te bendice hoy y siempre.\t\tDios siempre te bendice\t“Dios siempre te bendice” 金色粗体\tVIP电话卡\n"
                "若瑟\t中文测试2\tLa esperanza nunca muere.\t\tLa esperanza nunca muere\t\t\n"
            )
            dlg.imported_rows = dlg.parse_tsv_text(tsv)
            dlg.populate_table()
            with patch.object(QMessageBox, "information", return_value=QMessageBox.StandardButton.Ok):
                dlg.confirm_import()
            dlg.close()

            projs = sm.list_projects()
            self.assertEqual(len(projs), 2)
            p1_path = Path(projs[0]["path"])
            pm1 = ProjectModel(p1_path)
            self.assertEqual(pm1.title_brief, "“Dios siempre te bendice” 金色粗体")
            self.assertEqual(pm1.title_spoken_text, "Dios siempre te bendice")
            self.assertEqual(pm1.phone_card_name, "VIP电话卡")

            # Fake MainWindow with live AgyRunnerManager hook (captures queued jobs without spawning agy.exe)
            submitted_jobs = []
            runner = AgyRunnerManager(
                cfg_dir,
                runner_hook=lambda job, _c, _l: (submitted_jobs.append(job) or True, "ok", ""),
            )

            from PyQt6.QtWidgets import QWidget
            tm = TemplateManager(cfg_dir)
            fake_mw = QWidget()
            fake_mw.workspace_dir = cfg_dir
            fake_mw.config_manager = cm
            fake_mw.template_manager = tm
            fake_mw.plugin_server = None
            fake_mw.agy_runner = runner
            fake_mw._refresh_global_ai_queue_bar = lambda: None

            ws_page = ProjectWorkspacePage("ws_1", "口播主区", str(ws_root), fake_mw)
            ws_page.reload_projects_list()

            # Batch AI select presets (2 checked projects -> packed into 1 single AI queue job!)
            r_pre = ws_page.enqueue_ai_select_presets(silent_prompts=True)
            self.assertEqual(r_pre["queued"], 1)
            self.assertEqual(r_pre["project_count"], 2)

            # Batch AI design title cards (only p1 has title_brief, p2 skipped -> 1 job with 1 card)
            r_tc = ws_page.enqueue_ai_design_title_cards(silent_prompts=True)
            self.assertEqual(r_tc["queued"], 1)
            self.assertEqual(r_tc["project_count"], 1)
            self.assertEqual(r_tc["skipped_empty"], 1)

            # Manual AI fix segment text on p1 segment 0
            ws_page.detail_widget.set_project(p1_path)
            snap_fix = ws_page.detail_widget.open_ai_fix_segment_text_dialog(
                [0], user_note="测试违规词改写", silent_prompts=True
            )
            self.assertIsNotNone(snap_fix)
            self.assertEqual(snap_fix["stage"], STAGE_PROJECT_FIX_SEGMENT_TEXT)

            # Simulate merged output for p1 + test BatchReelsTabWidget native card drawer & enrichment
            merged_dir = p1_path / "merged_output"
            merged_dir.mkdir(parents=True)
            (merged_dir / f"{pm1.project_id}_成片.mp4").write_bytes(b"mp4")
            (merged_dir / f"{pm1.project_id}_成片.srt").write_text(
                "1\n00:00:00,000 --> 00:00:06,500\nDios siempre te bendice\n",
                encoding="utf-8",
            )
            man_dir = merged_dir / f"{pm1.project_id}_成片-工程" / "处理片段"
            man_dir.mkdir(parents=True)
            (man_dir / "处理片段清单.json").write_text(
                json.dumps({
                    "total_duration": 55.0,
                    "clips": [],
                    "merged_words": [
                        {"word": "Dios", "start": 0.1, "end": 1.2},
                        {"word": "siempre", "start": 1.2, "end": 2.8},
                        {"word": "te", "start": 2.8, "end": 3.5},
                        {"word": "bendice", "start": 3.5, "end": 6.5},
                    ],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            _make_rgba_png(t_dir / f"{pm1.project_id}_title_card.png")

            br_tab = BatchReelsTabWidget(storage_manager=sm, config_manager=cm)
            self.assertTrue(br_tab.chk_slim_mode.isChecked())
            self.assertEqual(br_tab.tbl_reels_cards.rowCount(), 1)
            self.assertIn("0.0~6.5s", br_tab.tbl_reels_cards.item(0, 2).text())
            self.assertIn("30s→55.0s", br_tab.tbl_reels_cards.item(0, 4).text())

            # Enrich payload from Video Compare also attaches both overlays
            enriched = br_tab._enrich_payload_with_cards({
                "project_name": pm1.project_id,
                "video_path": str(merged_dir / f"{pm1.project_id}_成片.mp4"),
                "srt_path": str(merged_dir / f"{pm1.project_id}_成片.srt"),
                "output_dir": str(merged_dir),
                "duration": 55.0,
                "words": [
                    {"word": "Dios", "start": 0.1, "end": 1.2},
                    {"word": "siempre", "start": 1.2, "end": 2.8},
                    {"word": "te", "start": 2.8, "end": 3.5},
                    {"word": "bendice", "start": 3.5, "end": 6.5},
                ],
            })
            self.assertEqual(len(enriched["reels_card_overlays"]), 2)
            self.assertEqual(enriched["reels_card_overlays"][0]["endTime"], 6.5)
            self.assertEqual(enriched["reels_card_overlays"][1]["startTime"], 30.0)
            self.assertEqual(enriched["reels_card_overlays"][1]["endTime"], 55.0)

            # Real button .click() emits Qt clicked(bool=False); verify AI改词 / AI选预设 / AI标题卡 never crash with "'bool' object is not iterable"!
            from PyQt6.QtWidgets import QDialog as _QDialog
            ws_page.detail_widget.set_project(p1_path)
            ws_page.detail_widget.table_segments.selectRow(0)
            with patch.object(_QDialog, "exec", return_value=_QDialog.DialogCode.Accepted), \
                 patch.object(QMessageBox, "information", return_value=QMessageBox.StandardButton.Ok), \
                 patch.object(runner, "submit_stage", wraps=runner.submit_stage) as spy_submit:
                ws_page.detail_widget.btn_ai_fix_segment_text.click()
                self.assertEqual(spy_submit.call_count, 1)
                self.assertEqual(spy_submit.call_args[0][0], STAGE_PROJECT_FIX_SEGMENT_TEXT)
                self.assertEqual(spy_submit.call_args[1]["context"]["target_segments"][0]["index"], 0)
                # Direct call with bool (legacy signal connection) also handled safely
                ws_page.detail_widget.open_ai_fix_segment_text_dialog(False, user_note="ok", silent_prompts=True)
                self.assertEqual(spy_submit.call_count, 2)
                # Workspace AI buttons .click() also safe
                ws_page.btn_ai_select_presets.click()
                ws_page.btn_ai_design_title_cards.click()
                self.assertGreaterEqual(spy_submit.call_count, 4)

            br_tab.shutdown()
            br_tab.close()
            ws_page.cleanup()
            ws_page.close()
            runner.stop_all()

    def test_05_batch_reels_gladia_key_sync_and_bootstrap_route(self):
        """Verify FlowCue syncs cfg.gladia_api_keys (not legacy gladia_keys) to VideoKit's real transcription API."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "cfg"
            cfg_dir.mkdir()
            cm = ConfigManager(cfg_dir)
            cm.gladia_api_keys = ["test-gladia-key-alpha", "  test-gladia-key-beta  ", "test-gladia-key-alpha"]
            cm.save()

            br_tab = BatchReelsTabWidget(storage_manager=None, config_manager=cm)
            sent_cmds = []
            br_tab._send_ctrl_command = lambda action, method, endpoint, payload=None: sent_cmds.append(
                (action, method, endpoint, payload)
            )
            br_tab._sync_flowcue_api_keys()

            self.assertEqual(len(sent_cmds), 1)
            action, method, endpoint, payload = sent_cmds[0]
            self.assertEqual((action, method, endpoint), ("sync_keys", "POST", "/sync-keys"))
            self.assertEqual(payload, {"gladia_keys": ["test-gladia-key-alpha", "test-gladia-key-beta"]})

            # Verify bootstrap script uses VideoKit's real transcription settings API, NOT non-existent settings/save
            boot_src = (ROOT / "services" / "reels_electron_bootstrap.js").read_text(encoding="utf-8")
            self.assertNotIn("apiCall('settings/save'", boot_src)
            self.assertIn("saveTranscriptionProviders", boot_src)
            self.assertIn("settings/transcription-providers", boot_src)
            self.assertIn("Array.isArray(body?.tasks)", boot_src)

            br_tab.shutdown()
            br_tab.close()

    def test_06_daily_date_folder_and_canva_template_extraction(self):
        """Verify YYYY-MM-DD daily subfolder output/lookup and automatic Canva template name extraction (某某-某某)."""
        from datetime import datetime

        today = datetime.now().strftime("%Y-%m-%d")

        # 1) Canva template extraction from project/task name prefix `某某-某某`
        self.assertEqual(
            extract_canva_template_name("01_小溪-黑框男-圣经关于主来的预言_-flow", col1_name="小溪-黑框男-圣经关于主来的预言"),
            "小溪-黑框男",
        )
        self.assertEqual(
            extract_canva_template_name("01_小溪-黑框男_圣经关于主来的预言-flow", col1_name="小溪-黑框男"),
            "小溪-黑框男",
        )
        self.assertEqual(
            extract_canva_template_name("02_苏兰-神父-02020_-flow", col1_name="苏兰-神父-02020"),
            "苏兰-神父",
        )
        self.assertEqual(
            extract_canva_template_name("03_小溪-光头男-埃及_-flow", col1_name="小溪-光头男-埃及"),
            "小溪-光头男",
        )
        self.assertEqual(
            extract_canva_template_name("04_安沐晟- Dayane_主题-flow", col1_name="安沐晟- Dayane"),
            "安沐晟-Dayane",
        )
        self.assertEqual(
            extract_canva_template_name("05_陈渺-男2号-上帝的恩典-flow", col1_name="陈渺-男2号-上帝的恩典"),
            "陈渺-男2号",
        )
        self.assertEqual(
            extract_canva_template_name("06_苏兰-神父 02020_-flow", col1_name="苏兰-神父 02020"),
            "苏兰-神父",
        )
        self.assertEqual(
            extract_canva_template_name("T000054-安沐晟-Carmenlina-2026-12-05"),
            "安沐晟-Carmenlina",
        )
        self.assertEqual(
            extract_canva_template_name("07_小溪_黑框男-圣经-flow", col1_name="小溪", col7_notes="黑框男-圣经"),
            "小溪-黑框男",
        )
        self.assertEqual(
            extract_canva_template_name("02_安琪_标题：为什么上帝-flow", col1_name="安琪", col7_notes="标题：为什么上帝"),
            "安琪",
        )
        # Explicit legacy override in title_brief still honored
        self.assertEqual(
            extract_canva_template_name(
                "01_小溪-黑框男-圣经-flow",
                col1_name="小溪-黑框男-圣经",
                title_brief="陈渺-男2号,文案内容修改为：Dios te ama",
            ),
            "陈渺-男2号",
        )

        # 2) Daily YYYY-MM-DD output path (and no double nesting) + resolution across dates & legacy root
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "title_cards"
            root.mkdir()

            daily = get_daily_title_cards_dir(root)
            self.assertEqual(daily, root / today)
            # Already ending in YYYY-MM-DD does not double nest
            self.assertEqual(get_daily_title_cards_dir(root / "2026-12-14"), root / "2026-12-14")

            out_path = suggest_title_card_output_path("01_小溪-黑框男-圣经-flow", title_cards_dir=root)
            self.assertEqual(out_path, root / today / "01_小溪-黑框男-圣经-flow_title_card.png")

            # Resolve prefers newest dated subfolder over older & root legacy file
            legacy_png = root / "01_小溪-黑框男-圣经-flow_title_card.png"
            old_png = root / "2026-12-01" / "01_小溪-黑框男-圣经-flow_title_card.png"
            today_png = root / today / "01_小溪-黑框男-圣经-flow_title_card.png"
            _make_rgba_png(legacy_png)
            self.assertEqual(
                resolve_title_card_file("01_小溪-黑框男-圣经-flow", title_cards_dir=root),
                str(legacy_png.resolve()),
            )
            _make_rgba_png(old_png)
            self.assertEqual(
                resolve_title_card_file("01_小溪-黑框男-圣经-flow", title_cards_dir=root),
                str(old_png.resolve()),
            )
            _make_rgba_png(today_png)
            self.assertEqual(
                resolve_title_card_file("01_小溪-黑框男-圣经-flow", title_cards_dir=root),
                str(today_png.resolve()),
            )

            # 3) Prompt includes auto-extracted Canva template name & daily YYYY-MM-DD path
            prompt_single = build_stage_prompt(
                STAGE_REELS_DESIGN_TITLE_CARD,
                {
                    "project_name": "01_小溪-黑框男-圣经关于主来的预言-flow",
                    "project_id": "01_小溪-黑框男-圣经关于主来的预言-flow",
                    "col1_name": "小溪-黑框男-圣经关于主来的预言",
                    "workspace_id": "ws_1",
                    "title_brief": "¿Por qué Dios no responde tu oración?",
                    "title_spoken_text": "¿Por qué Dios no responde tu oración?",
                    "title_cards_dir": str(root / today),
                    "suggested_title_card_path": str(out_path),
                },
            )
            self.assertIn("小溪-黑框男", prompt_single)
            self.assertIn(today, prompt_single)
            self.assertIn("某某-某某", prompt_single)

            prompt_batch = build_stage_prompt(
                STAGE_REELS_DESIGN_TITLE_CARD,
                {
                    "project_name": "批量标题卡(2张)",
                    "project_id": "01_小溪-黑框男-圣经-flow",
                    "workspace_id": "ws_1",
                    "title_cards_dir": str(root / today),
                    "projects": [
                        {
                            "project_id": "01_小溪-黑框男-圣经-flow",
                            "col1_name": "小溪-黑框男-圣经",
                            "title_brief": "Título uno",
                            "title_spoken_text": "Título uno",
                            "suggested_title_card_path": str(root / today / "01_小溪-黑框男-圣经-flow_title_card.png"),
                        },
                        {
                            "project_id": "02_苏兰-神父-02020-flow",
                            "col1_name": "苏兰-神父-02020",
                            "title_brief": "Título dos",
                            "title_spoken_text": "Título dos",
                            "suggested_title_card_path": str(root / today / "02_苏兰-神父-02020-flow_title_card.png"),
                        },
                    ],
                },
            )
            self.assertIn("小溪-黑框男", prompt_batch)
            self.assertIn("苏兰-神父", prompt_batch)
            self.assertIn(today, prompt_batch)


if __name__ == "__main__":
    unittest.main(verbosity=2)
