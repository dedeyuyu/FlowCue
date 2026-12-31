# -*- coding: utf-8 -*-
"""
端到端测试：GPT 生图默认 7 列导入（可自定义列数与顺序）+ 外语文案同步 FlowCue 口播分段 + 关键帧参考链接全链路。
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
from models.gpt_image_model import GptImageModel
from services.agy_stage_prompts import (
    STAGE_ANALYZE_AND_ASSETS,
    STAGE_GENERATE_KEYFRAMES,
    STAGE_PLAN_STORY_VIDEOS,
    STAGE_REWORK_KEYFRAMES,
    STAGE_REWORK_STORY_VIDEOS,
    build_stage_prompt,
)
from services.mcp_core import FlowCueMCPCore


class TestGptSevenColImport(unittest.TestCase):
    def test_01_screenshot_7col_html_and_blank_trailing_row(self):
        html = """
        <table>
          <tr>
            <th>编号</th><th></th><th>参考</th><th>中文文案</th><th>葡语文案</th><th>老板备注</th><th>关键帧链接</th>
          </tr>
          <tr>
            <td>1</td>
            <td>心志</td>
            <td><a href="https://www.facebook.com/reel/9876543210">https://www.facebook.c...</a></td>
            <td>如果上帝自你出生以来多次拯救了你，请花一分钟说感谢主。</td>
            <td>Se Deus já te salvou muitas vezes desde o dia em que nasceste, dedica um minuto agora para agradecer de coração aberto. Ele nunca te abandonou mesmo nos momentos mais difíceis da tua caminhada diária.</td>
            <td>从天使从窗户飞进来然后将床上的男子抱起来然后再落回地上，这一段一定要有。</td>
            <td><a href="https://drive.google.com/drive/folders/1xXrU31rFullFolderId">https://drive.goo<br>gle.com/drive/fo<br>lders/1xXrU31r</a></td>
          </tr>
          <tr>
            <td>5</td><td></td><td></td><td></td><td></td><td></td><td></td>
          </tr>
        </table>
        """
        rows = GptImageModel.parse_four_col_intake_html(html, column_mapping=ConfigManager.DEFAULT_GPT_IMPORT_COLUMNS)
        self.assertEqual(len(rows), 1)  # trailing empty row "5" skipped!
        r0 = rows[0]
        self.assertEqual(r0["task_code"], "1")
        self.assertEqual(r0["manager"], "心志")
        self.assertEqual(r0["ref_url"], "https://www.facebook.com/reel/9876543210")
        self.assertIn("感谢主", r0["chinese_script"])
        self.assertTrue(r0["foreign_script"].startswith("Se Deus já te salvou"))
        self.assertIn("天使从窗户飞进来", r0["boss_note"])
        self.assertEqual(r0["keyframe_ref_url"], "https://drive.google.com/drive/folders/1xXrU31rFullFolderId")

    def test_02_custom_column_order_persistence_and_parsing(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            cm = ConfigManager(ws)
            self.assertEqual(cm.gpt_import_columns, ConfigManager.DEFAULT_GPT_IMPORT_COLUMNS)

            custom_order = [
                "keyframe_ref_url",
                "empty",
                "task_code",
                "foreign_script",
                "boss_note",
                "ref_url",
                "manager",
            ]
            cm.gpt_import_columns = list(custom_order)
            cm.save()

            cm2 = ConfigManager(ws)
            self.assertEqual(cm2.gpt_import_columns, custom_order)

            tsv = (
                "https://drive.google.com/drive/folders/ABC\t忽略列内容\tT88\t"
                "Muitas pessoas vão passar este vídeo sem parar mas será que tu também vais ignorar\t"
                "不要十字路口\thttps://www.facebook.com/watch?v=123\t心志\n"
            )
            rows = GptImageModel.parse_four_col_intake_text(tsv, column_mapping=cm2.gpt_import_columns)
            self.assertEqual(len(rows), 1)
            r = rows[0]
            self.assertEqual(r["task_code"], "T88")
            self.assertEqual(r["manager"], "心志")
            self.assertEqual(r["ref_url"], "https://www.facebook.com/watch?v=123")
            self.assertEqual(r["chinese_script"], "")
            self.assertIn("Muitas pessoas", r["foreign_script"])
            self.assertEqual(r["boss_note"], "不要十字路口")
            self.assertEqual(r["keyframe_ref_url"], "https://drive.google.com/drive/folders/ABC")

    def test_03_oral_segmentation_sync_and_mcp_live_recalculation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = base / "appdata"
            root_dir = base / "gpt_root"
            data_dir.mkdir()
            root_dir.mkdir()

            cm = ConfigManager(data_dir)
            cm.save()

            gm = GptImageModel(data_dir)
            gm.set_projects_root_dir(root_dir)

            # ~230 chars Portuguese script -> splits into 2 balanced segments under default 170-char max
            pt_script = (
                "Se Deus já te salvou muitas vezes desde o dia em que nasceste, dedica um minuto agora para dizer obrigado Senhor. "
                "Muitas pessoas passam correndo sem perceber a graça que recebem todos os dias em silêncio e paz verdadeira."
            )
            created = gm.import_four_col_projects(
                [{
                    "task_code": "1",
                    "manager": "心志",
                    "ref_url": "https://www.facebook.com/reel/111",
                    "chinese_script": "如果上帝多次拯救了你",
                    "foreign_script": pt_script,
                    "boss_note": "所有人物换成莫桑比克人",
                    "keyframe_ref_url": "https://drive.google.com/drive/folders/KF001",
                }],
                import_date="2026-12-11",
                config_manager=cm,
            )
            self.assertEqual(len(created), 1)
            pname = created[0]["project_name"]
            self.assertEqual(pname, "1-心志-待分析-2026-12-11")
            intake = gm.load_project_intake(pname)
            self.assertEqual(intake["oral_segment_count"], 2)
            self.assertEqual(len(intake["oral_segments"]), 2)
            self.assertEqual(intake["keyframe_ref_url"], "https://drive.google.com/drive/folders/KF001")

            # Now tighten oral char_duration_rules (max 90 chars) and verify MCP live sync recalculates to 3 segments!
            cm.char_duration_rules = [
                {"max_chars": 30, "duration": 3},
                {"max_chars": 50, "duration": 4},
                {"max_chars": 70, "duration": 5},
                {"max_chars": 90, "duration": 6},
            ]
            cm.min_segment_chars = 40
            cm.save()

            mcp = FlowCueMCPCore(data_dir)
            res = mcp.get_project_intake(pname)
            self.assertTrue(res["ok"])
            self.assertEqual(res["foreign_script"], pt_script)
            self.assertEqual(res["keyframe_ref_url"], "https://drive.google.com/drive/folders/KF001")
            self.assertEqual(len(res["oral_segments"]), 3)
            self.assertEqual(res["intake"]["oral_segment_count"], 3)

            # Verify prompts across Stages 2, 4, 5, 6, 7
            ctx = {
                "project_name": pname,
                "project_dir": str(root_dir / pname),
                "intake": res["intake"],
                "oral_segments": res["oral_segments"],
                "oral_rules_summary": res["intake"]["oral_rules_summary"],
            }
            p2 = build_stage_prompt(STAGE_ANALYZE_AND_ASSETS, ctx)
            self.assertIn("必须一字不差替换", p2)
            self.assertIn("自动切分为 3 个口播片段", p2)
            self.assertIn("https://drive.google.com/drive/folders/KF001", p2)
            self.assertIn("中文文案（可忽略", p2)
            for s in res["oral_segments"]:
                self.assertIn(s["text"], p2)

            p4 = build_stage_prompt(STAGE_GENERATE_KEYFRAMES, ctx)
            self.assertIn("https://drive.google.com/drive/folders/KF001", p4)
            self.assertIn("共 3 段口播", p4)

            p5 = build_stage_prompt(STAGE_REWORK_KEYFRAMES, ctx)
            self.assertIn("https://drive.google.com/drive/folders/KF001", p5)

            p6 = build_stage_prompt(STAGE_PLAN_STORY_VIDEOS, ctx)
            self.assertIn("必须严格生成 **3 个对应片段**", p6)
            self.assertIn("https://drive.google.com/drive/folders/KF001", p6)
            for s in res["oral_segments"]:
                self.assertIn(s["text"], p6)

            p7 = build_stage_prompt(STAGE_REWORK_STORY_VIDEOS, ctx)
            self.assertIn("必须一字不差替换", p7)
            self.assertIn("https://drive.google.com/drive/folders/KF001", p7)

    def test_04_dialogs_ui_custom_columns_and_oral_preview(self):
        from PyQt6.QtWidgets import QApplication
        from views.gpt_four_col_import_dialog import (
            GptFourColImportDialog,
            GptImportColumnsConfigDialog,
            GptIntakeEditDialog,
        )

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            cm = ConfigManager(Path(tmp))
            cm.save()

            # 1) Custom column config dialog
            dlg_cols = GptImportColumnsConfigDialog(config_manager=cm)
            self.assertEqual(dlg_cols.spin_count.value(), 7)
            dlg_cols.spin_count.setValue(8)
            app.processEvents()
            self.assertEqual(len(dlg_cols._col_combos), 8)
            dlg_cols._reset_default()
            self.assertEqual(dlg_cols.spin_count.value(), 7)
            dlg_cols._on_save()
            self.assertEqual(cm.gpt_import_columns, ConfigManager.DEFAULT_GPT_IMPORT_COLUMNS)
            dlg_cols.close()

            # 2) Import dialog parses 7 columns and populates 8-col preview table
            dlg_imp = GptFourColImportDialog(import_date="2026-12-11", config_manager=cm)
            dlg_imp.txt_raw.setPlainText(
                "2\t心志\thttps://www.facebook.com/reel/222\t中文忽略\t"
                "Muitas pessoas vão passar este vídeo sem parar mas Deus está contigo sempre.\t"
                "不要十字路口\thttps://drive.google.com/drive/folders/KF222"
            )
            app.processEvents()
            rows = dlg_imp.collect_rows()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["task_code"], "2")
            self.assertEqual(rows[0]["foreign_script"], "Muitas pessoas vão passar este vídeo sem parar mas Deus está contigo sempre.")
            self.assertEqual(rows[0]["keyframe_ref_url"], "https://drive.google.com/drive/folders/KF222")
            self.assertEqual(dlg_imp.tbl.item(0, dlg_imp.COL_PREVIEW).text(), "2-心志-待分析-2026-12-11")
            self.assertIn("同步 FlowCue 口播规则", dlg_imp.tbl.item(0, dlg_imp.COL_FOREIGN).toolTip())
            dlg_imp.close()

            # 3) Intake editor dialog saves all fields + live oral_segments
            dlg_edit = GptIntakeEditDialog("2-心志-待分析-2026-12-11", rows[0], config_manager=cm)
            self.assertIn("口播片段", dlg_edit.lbl_oral_preview.text())
            dlg_edit.txt_keyframe_url.setText("https://drive.google.com/drive/folders/KF222_NEW")
            dlg_edit._on_save()
            self.assertEqual(dlg_edit.result_intake["keyframe_ref_url"], "https://drive.google.com/drive/folders/KF222_NEW")
            self.assertGreaterEqual(dlg_edit.result_intake["oral_segment_count"], 1)
            dlg_edit.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
