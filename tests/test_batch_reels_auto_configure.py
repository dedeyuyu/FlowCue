# -*- coding: utf-8 -*-
"""
Regression tests for Pure-Software Batch Reels One-Click Auto-Configure:
  1. Subtitle preset matching (`某某-某某`, whitespace normalization, longest-prefix match).
  2. Title Card matching in `<title_cards_dir>/YYYY-MM-DD/` with duplicate sequence numbering
     (`名.png`, `名 2.png`/`名-2.png`, `名 3.png`/`名-3.png`), preserving `男2号`, never mis-reusing #1.
  3. Title Card timeline alignment (`0s -> spoken title end`) + opening subtitle trim cutoff.
  4. Phone Card matching in flat `<phone_cards_dir>` (no date subfolder, shared across duplicates, `30s -> end`, skip short videos).
  5. BatchReelsTabWidget UI buttons (`⚡ 一键自动配装`, `↩️ 恢复开头字幕`) and live context -> plan -> apply wiring.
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

from models.config_manager import ConfigManager
from models.project_model import ProjectModel
from services.reels_card_helper import (
    match_subtitle_preset_for_task,
    parse_numbered_card_stem,
    plan_batch_reels_auto_configure,
    resolve_phone_card_for_task,
    resolve_title_cards_batch,
)


class TestBatchReelsAutoConfigure(unittest.TestCase):
    def test_01_parse_numbered_card_stem_and_subtitle_preset_matching(self):
        # Numbered card stem parsing
        self.assertEqual(parse_numbered_card_stem("小溪-黑框男"), ("小溪-黑框男", 1))
        self.assertEqual(parse_numbered_card_stem("小溪-黑框男 2"), ("小溪-黑框男", 2))
        self.assertEqual(parse_numbered_card_stem("小溪-黑框男-2"), ("小溪-黑框男", 2))
        self.assertEqual(parse_numbered_card_stem("小溪-黑框男_3"), ("小溪-黑框男", 3))
        self.assertEqual(parse_numbered_card_stem("小溪-黑框男(2)"), ("小溪-黑框男", 2))
        self.assertEqual(parse_numbered_card_stem("小溪-黑框男（3）"), ("小溪-黑框男", 3))
        self.assertEqual(parse_numbered_card_stem("陈渺-男2号"), ("陈渺-男2号", 1))
        self.assertEqual(parse_numbered_card_stem("陈渺-男2号 2"), ("陈渺-男2号", 2))
        self.assertEqual(parse_numbered_card_stem("陈渺-男2号-2"), ("陈渺-男2号", 2))
        self.assertEqual(parse_numbered_card_stem("苏兰-神父-2026-12-14"), ("苏兰-神父-2026-12-14", 1))
        self.assertEqual(parse_numbered_card_stem("小溪-2"), ("小溪-2", 1))
        self.assertEqual(parse_numbered_card_stem("小溪-2", unnumbered_norm_bases={"小溪"}), ("小溪", 2))

        # Subtitle preset matching
        presets = ["小溪", "小溪-黑框男", "小溪-光头男", "安沐晟-Dayane", "苏兰-神父-黄字"]
        self.assertEqual(
            match_subtitle_preset_for_task("01_小溪-黑框男_圣经关于主来的预言-flow", presets),
            "小溪-黑框男",
        )
        self.assertEqual(
            match_subtitle_preset_for_task("02 安沐晟- Dayane_家庭见证_成片.mp4", presets),
            "安沐晟-Dayane",
        )
        self.assertEqual(
            match_subtitle_preset_for_task("03_小溪-光头男埃及预言_成片.mp4", presets),
            "小溪-光头男",
        )
        self.assertEqual(
            match_subtitle_preset_for_task("苏兰-神父-02020.mp4", presets),
            "苏兰-神父-黄字",
        )
        self.assertEqual(
            match_subtitle_preset_for_task("完全未知人物-测试.mp4", presets),
            "",
        )

        # Real-world VideoKit「T 字幕 → 全样式预设」names (including digit-order variants & spaces)
        real_presets = [
            "百合-神父",
            "舒冉-020神父",
            "郑叶-836作家",
            "郑叶-0034神父",
            "安沐晟-Kelly",
            "安沐晟-Dayane",
            "安沐晟-Carmenlina",
            "小溪-光头男IG",
        ]
        self.assertEqual(match_subtitle_preset_for_task("01_百合-神父-躺着祷告是错吗_flow_成片.mp4", real_presets), "百合-神父")
        self.assertEqual(match_subtitle_preset_for_task("03_舒冉-神父-020-标题基督徒吃猪_flow_成片.mp4", real_presets), "舒冉-020神父")
        self.assertEqual(match_subtitle_preset_for_task("04_郑叶-836作家-耶稣从未要求_flow_成片.mp4", real_presets), "郑叶-836作家")
        self.assertEqual(match_subtitle_preset_for_task("06_郑叶-0034神父-标题这个圣诞_flow_成片.mp4", real_presets), "郑叶-0034神父")
        self.assertEqual(match_subtitle_preset_for_task("07_安沐晟-kelly-家庭聚会_flow_成片.mp4", real_presets), "安沐晟-Kelly")
        self.assertEqual(match_subtitle_preset_for_task("10_安沐晟- dayane-罗得的妻子_flow_成片.mp4", real_presets), "安沐晟-Dayane")
        self.assertEqual(match_subtitle_preset_for_task("12_安沐晟-carmenlina-标题主再_flow_成片.mp4", real_presets), "安沐晟-Carmenlina")

    def test_02_dated_title_cards_duplicate_sequence_and_shared_phone_cards(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            title_root = base / "title_cards"
            today_dir = title_root / "2026-12-14"
            old_dir = title_root / "2026-12-13"
            phone_root = base / "phone_cards"
            today_dir.mkdir(parents=True)
            old_dir.mkdir(parents=True)
            phone_root.mkdir(parents=True)

            # Old day cards (should be shadowed by today's folder!)
            (old_dir / "小溪-黑框男.png").write_bytes(b"\x89PNG\r\nOLD")
            # Today's dated cards with 3 duplicate variants + 男2号
            (today_dir / "小溪-黑框男.png").write_bytes(b"\x89PNG\r\nT1")
            (today_dir / "小溪-黑框男 2.png").write_bytes(b"\x89PNG\r\nT2")
            (today_dir / "小溪-黑框男-3.png").write_bytes(b"\x89PNG\r\nT3")
            (today_dir / "陈渺-男2号.png").write_bytes(b"\x89PNG\r\nM1")
            (today_dir / "陈渺-男2号 2.png").write_bytes(b"\x89PNG\r\nM2")
            (today_dir / "小溪-光头男.png").write_bytes(b"\x89PNG\r\nG1")

            # Flat phone cards (no date subfolder, reused across duplicates)
            (phone_root / "小溪-黑框男.png").write_bytes(b"\x89PNG\r\nP_XX")
            (phone_root / "陈渺-男2号.png").write_bytes(b"\x89PNG\r\nP_CM")
            (phone_root / "小溪-光头男.png").write_bytes(b"\x89PNG\r\nP_GT")

            descs = [
                {"task_name": "01_小溪-黑框男_主题A-flow"},
                {"task_name": "02_陈渺-男2号_主题X-flow"},
                {"task_name": "03_小溪-黑框男_主题B-flow"},
                {"task_name": "04_小溪-黑框男_主题C-flow"},
                {"task_name": "05_小溪-黑框男_主题D-flow"},  # 4th duplicate -> missing #4, must NOT reuse #1!
                {"task_name": "06_陈渺-男2号_主题Y-flow"},
                {"task_name": "07_小溪-光头男埃及_成片.mp4"},
            ]
            res = resolve_title_cards_batch(descs, title_cards_dir=title_root, date_str="2026-12-14")
            self.assertEqual(Path(res[0]["path"]).name, "小溪-黑框男.png")
            self.assertEqual(Path(res[0]["path"]).parent.name, "2026-12-14")
            self.assertEqual(res[0]["occurrence"], 1)

            self.assertEqual(Path(res[1]["path"]).name, "陈渺-男2号.png")
            self.assertEqual(Path(res[2]["path"]).name, "小溪-黑框男 2.png")
            self.assertEqual(res[2]["occurrence"], 2)
            self.assertEqual(Path(res[3]["path"]).name, "小溪-黑框男-3.png")
            self.assertEqual(res[3]["occurrence"], 3)

            # 4th duplicate missing -> empty path + explicit warning (no wrong reuse)
            self.assertEqual(res[4]["path"], "")
            self.assertEqual(res[4]["match_mode"], "missing_seq")
            self.assertIn("4", res[4]["warning"])

            # 2nd 陈渺-男2号 -> 陈渺-男2号 2.png
            self.assertEqual(Path(res[5]["path"]).name, "陈渺-男2号 2.png")
            # Prefix match 小溪-光头男埃及 -> 小溪-光头男.png
            self.assertEqual(Path(res[6]["path"]).name, "小溪-光头男.png")

            # Shared phone cards: all 4 小溪-黑框男 tasks reuse the exact same phone card PNG
            p1 = resolve_phone_card_for_task("01_小溪-黑框男_主题A-flow", phone_cards_dir=phone_root)
            p2 = resolve_phone_card_for_task("04_小溪-黑框男_主题C-flow", phone_cards_dir=phone_root)
            p_gt = resolve_phone_card_for_task("07_小溪-光头男埃及_成片.mp4", phone_cards_dir=phone_root)
            self.assertEqual(Path(p1).name, "小溪-黑框男.png")
            self.assertEqual(p1, p2)
            self.assertEqual(Path(p_gt).name, "小溪-光头男.png")

    def test_03_full_auto_configure_planner_and_gui_wiring(self):
        from PyQt6.QtWidgets import QApplication
        from views.batch_reels_tab import BatchReelsTabWidget

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            title_root = base / "titles"
            today_dir = title_root / "2026-12-14"
            phone_root = base / "phones"
            today_dir.mkdir(parents=True)
            phone_root.mkdir(parents=True)

            (today_dir / "小溪-黑框男.png").write_bytes(b"\x89PNG\r\nT1")
            (today_dir / "小溪-黑框男 2.png").write_bytes(b"\x89PNG\r\nT2")
            (phone_root / "小溪-黑框男.png").write_bytes(b"\x89PNG\r\nP1")

            v1 = str(base / "01_小溪-黑框男_主题A_成片.mp4")
            v2 = str(base / "02_小溪-黑框男_主题B_成片.mp4")

            live_tasks = [
                {
                    "index": 0,
                    "id": "task_0",
                    "fileName": "01_小溪-黑框男_主题A_成片.mp4",
                    "baseName": "01_小溪-黑框男_主题A",
                    "videoPath": v1,
                    "duration": 92.0,
                    "segments": [
                        {
                            "start": 0.0,
                            "end": 3.1,
                            "text": "Dios nunca te",
                            "words": [
                                {"word": "Dios", "start": 0.1, "end": 0.9},
                                {"word": "nunca", "start": 1.0, "end": 2.0},
                                {"word": "te", "start": 2.1, "end": 3.0},
                            ],
                        },
                        {
                            "start": 3.1,
                            "end": 6.2,
                            "text": "abandona hoy",
                            "words": [
                                {"word": "abandona", "start": 3.2, "end": 5.0},
                                {"word": "hoy", "start": 5.1, "end": 6.15},
                            ],
                        },
                        {
                            "start": 6.3,
                            "end": 10.0,
                            "text": "Escucha este mensaje",
                            "words": [
                                {"word": "Escucha", "start": 6.3, "end": 7.5},
                                {"word": "este", "start": 7.6, "end": 8.5},
                                {"word": "mensaje", "start": 8.6, "end": 9.9},
                            ],
                        },
                    ],
                },
                {
                    "index": 1,
                    "id": "task_1",
                    "fileName": "02_小溪-黑框男_主题B_成片.mp4",
                    "baseName": "02_小溪-黑框男_主题B",
                    "videoPath": v2,
                    "duration": 24.0,  # short video <= 30s -> skip phone card
                    "segments": [
                        {"start": 0.0, "end": 4.5, "text": "Tres cosas importantes", "words": []},
                        {"start": 4.6, "end": 9.0, "text": "Primero escucha bien", "words": []},
                    ],
                },
            ]

            lookup = {
                v1.replace("\\", "/").lower(): {
                    "project_id": "01_小溪-黑框男_主题A-flow",
                    "title_brief": '“Dios nunca te abandona hoy”\n备注：红底白字',
                    "title_spoken_text": "Dios nunca te abandona hoy",
                    "phone_card_name": "",
                },
                v2.replace("\\", "/").lower(): {
                    "project_id": "02_小溪-黑框男_主题B-flow",
                    "title_brief": "Tres cosas importantes",
                    "title_spoken_text": "Tres cosas importantes",
                    "phone_card_name": "",
                },
            }

            bundle = plan_batch_reels_auto_configure(
                live_tasks,
                available_subtitle_presets=["小溪-黑框男", "苏兰-神父"],
                project_lookup_by_video=lookup,
                title_cards_dir=title_root,
                phone_cards_dir=phone_root,
                date_str="2026-12-14",
            )
            plans = bundle["plans"]
            self.assertEqual(len(plans), 2)

            # Task 0: preset + title card #1 (0->6.2s, snapped cleanly to cue end) + trim cutoff 6.2s + phone card (30->92s)
            p0 = plans[0]
            self.assertEqual(p0["subtitlePreset"], "小溪-黑框男")
            self.assertEqual(p0["titleCardFileName"], "小溪-黑框男.png")
            self.assertAlmostEqual(p0["titleCardEndSec"], 6.2, places=2)
            self.assertAlmostEqual(p0["trimSubtitleBeforeSec"], 6.2, places=2)
            self.assertEqual(p0["phoneCardFileName"], "小溪-黑框男.png")
            self.assertEqual(len(p0["overlays"]), 2)
            self.assertEqual(p0["overlays"][0]["startTime"], 0.0)
            self.assertAlmostEqual(p0["overlays"][0]["endTime"], 6.2, places=2)
            self.assertEqual(p0["overlays"][1]["startTime"], 30.0)
            self.assertAlmostEqual(p0["overlays"][1]["endTime"], 92.0, places=2)

            # Task 1: preset + title card #2 (0->4.5s) + trim cutoff 4.5s + short video skips phone card
            p1 = plans[1]
            self.assertEqual(p1["subtitlePreset"], "小溪-黑框男")
            self.assertEqual(p1["titleCardFileName"], "小溪-黑框男 2.png")
            self.assertAlmostEqual(p1["titleCardEndSec"], 4.5, places=2)
            self.assertAlmostEqual(p1["trimSubtitleBeforeSec"], 4.5, places=2)
            self.assertTrue(p1["phoneCardSkippedShort"])
            self.assertEqual(len(p1["overlays"]), 1)

            # Verify GUI buttons and live context -> apply dispatch wiring
            ws = base / "cfg_ws"
            ws.mkdir()
            cm = ConfigManager(ws)
            cm.reels_title_cards_dir = str(title_root)
            cm.reels_phone_cards_dir = str(phone_root)
            cm.save()

            tab = BatchReelsTabWidget(config_manager=cm)
            try:
                self.assertTrue(hasattr(tab, "btn_auto_configure"))
                self.assertTrue(hasattr(tab, "btn_restore_subtitles"))
                sent_calls = []
                tab._send_ctrl_command = lambda action, method, endpoint, payload=None: sent_calls.append(
                    (action, method, endpoint, payload)
                )
                tab._auto_configure_silent = True
                tab._handle_auto_configure_context(
                    True,
                    {"ok": True, "subtitlePresets": ["小溪-黑框男"], "tasks": live_tasks},
                    "",
                )
                self.assertEqual(len(sent_calls), 1)
                self.assertEqual(sent_calls[0][0], "auto_configure_apply")
                self.assertEqual(sent_calls[0][2], "/apply-auto-configure")
                dispatched_plans = sent_calls[0][3]["plans"]
                self.assertEqual(len(dispatched_plans), 2)
                self.assertEqual(dispatched_plans[0]["subtitlePreset"], "小溪-黑框男")
                self.assertEqual(dispatched_plans[1]["titleCardFileName"], "小溪-黑框男 2.png")
            finally:
                tab.shutdown()
                tab.close()
                app.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)
