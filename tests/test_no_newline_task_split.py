# -*- coding: utf-8 -*-
"""Verify multiline prompt presets / camera motions / user prompts NEVER split into multiple tasks."""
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
from models.template_manager import TemplateManager
from models.batch_model import BatchProjectModel
from services.batch_planner import compute_project_batches


class TestNoNewlineTaskSplit(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.ws_dir = self.tmp_dir / "ws"
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        self.cm = ConfigManager(self.ws_dir)
        self.tm = TemplateManager(self.ws_dir)

    def tearDown(self):
        self._tmp.cleanup()

    def test_project_batch_planner_keeps_multiline_preset_and_motion_as_single_task(self):
        pdir = self.tmp_dir / "01_MultilineProj"
        (pdir / "downloads").mkdir(parents=True, exist_ok=True)
        (pdir / "downloads" / "hero.png").write_bytes(b"\x89PNG\r\n\x1a\n")

        tpl = {"id": "tpl_ml", "name": "MultiLineTpl", "content": "第一行画面设定。\n第二行台词：{spanish_text}\n第三行运镜：{camera_motion}"}
        mot = {"id": "mot_ml", "name": "MultiLineMot", "content": "镜头缓慢推进\n最后定格特写"}
        self.tm.templates.append(tpl)
        self.tm.motions.append(mot)

        pm = ProjectModel(pdir)
        pm.project_id = "01_MultilineProj"
        pm.selected_template_id = tpl["id"]
        pm.selected_motion_id = mot["id"]
        pm.spanish_segments = [
            {"text": "Hola mundo", "length": 10, "duration": 4, "image_name": "hero.png"},
        ]
        pm.save()

        res = compute_project_batches(pm, pdir, self.tm, self.cm)
        self.assertFalse(res.get("error"))
        flat = [t for b in res["batches"] for t in b]
        self.assertEqual(len(flat), 1)
        self.assertTrue(flat[0].get("single_prompt"))
        self.assertIn("\n", flat[0]["prompt"])
        self.assertIn("最后定格特写", flat[0]["prompt"])

    def test_hosted_sync_sets_single_prompt_true(self):
        from views.hosted.run_mixin import RunMixin

        pdir = self.tmp_dir / "02_HostedMulti"
        (pdir / "downloads").mkdir(parents=True, exist_ok=True)
        tpl = {"id": "tpl_hosted_ml", "name": "HostedML", "content": "行1\n行2：{spanish_text}"}
        self.tm.templates.append(tpl)
        pm = ProjectModel(pdir)
        pm.project_id = "02_HostedMulti"
        pm.selected_template_id = tpl["id"]
        pm.spanish_segments = [{"text": "Buenos dias", "length": 11, "duration": 4}]
        pm.save()

        class DummyMW:
            def __init__(self, cm, tm):
                self.config_manager = cm
                self.template_manager = tm

        class DummyHosted(RunMixin):
            def __init__(self, cm, tm):
                self.mw = DummyMW(cm, tm)
            def _log(self, msg):
                pass
            def _points_of(self, t):
                return 12

        hosted = DummyHosted(self.cm, self.tm)
        batches = [{"project_path": str(pdir), "tasks": [{"segment_index": 1, "prompt": "", "duration": 4}], "images": []}]
        hosted._sync_latest_project_presets(batches)
        task = batches[0]["tasks"][0]
        self.assertTrue(task.get("single_prompt"))
        self.assertIn("\n", task["prompt"])

    def test_batch_generate_all_export_sets_single_prompt_true(self):
        from PyQt6.QtWidgets import QApplication, QWidget
        from views.batch_generate_tab import BatchGenerateTabWidget

        _app = QApplication.instance() or QApplication([])

        class DummyMW(QWidget):
            def __init__(self, ws, cm, tm):
                super().__init__()
                self.workspace_dir = ws
                self.config_manager = cm
                self.template_manager = tm

        mw = DummyMW(self.ws_dir, self.cm, self.tm)
        tab = BatchGenerateTabWidget(None, parent=mw)
        tab.model.create_project(
            name="MultiLineBatch",
            images=[
                {"path": str(self.tmp_dir / "img1.png"), "prompt": "第一段提示词\n第二段提示词\n第三段提示词"},
            ],
        )
        out, used, skipped = tab.build_all_projects_export_payload(skip_completed=False)
        self.assertEqual(used, 1)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].get("single_prompt"))
        self.assertEqual(out[0]["prompt"].count("\n"), 2)
        tab.close()
        mw.close()

    def test_vids_json_and_workspace_export_force_single_prompt(self):
        import json
        from PyQt6.QtGui import QGuiApplication
        from PyQt6.QtWidgets import QApplication, QPushButton
        from services.batch_planner import collect_workspace_all_tasks_json
        from views.project_detail.batch_export_dialog import BatchExportDialog

        _app = QApplication.instance() or QApplication([])
        pdir = self.tmp_dir / "03_VidsML"
        (pdir / "downloads").mkdir(parents=True, exist_ok=True)
        (pdir / "downloads" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        tpl = {"id": "tpl_v", "name": "VidsML", "content": "P1\nP2 {spanish_text}\n\nP3 {camera_motion}"}
        mot = {"id": "mot_v", "name": "VidsMot", "content": "Cam1\nCam2"}
        self.tm.templates.append(tpl)
        self.tm.motions.append(mot)
        pm = ProjectModel(pdir)
        pm.project_id = "03_VidsML"
        pm.selected_template_id = tpl["id"]
        pm.selected_motion_id = mot["id"]
        pm.spanish_segments = [{"text": "Hola\nMundo", "length": 10, "duration": 4, "image_name": "a.png"}]
        pm.save()

        ws_res = collect_workspace_all_tasks_json([(str(pdir), "03_VidsML")], self.tm, self.cm)
        self.assertEqual(len(ws_res["tasks"]), 1)
        self.assertTrue(ws_res["tasks"][0].get("single_prompt"))
        self.assertIn("\n", ws_res["tasks"][0]["prompt"])

        # Deliberately strip single_prompt on input batch to verify defense-in-depth
        raw_batch = [{k: v for k, v in ws_res["tasks"][0].items() if k != "single_prompt"}]
        dlg = BatchExportDialog(None, [raw_batch], self.cm)
        btn = QPushButton("test")
        dlg.copy_all_vids_json(btn)
        copied = json.loads(QGuiApplication.clipboard().text())
        self.assertEqual(len(copied), 1)
        self.assertTrue(copied[0].get("single_prompt"))
        self.assertIn("\n", copied[0]["prompt"])
        dlg.copy_batch(0, btn)
        copied_b = json.loads(QGuiApplication.clipboard().text())
        self.assertEqual(len(copied_b), 1)
        self.assertTrue(copied_b[0].get("single_prompt"))
        dlg.close()

    def test_extension_ui_js_never_splits_multiline_in_vids_or_flow(self):
        import shutil
        import subprocess
        if not shutil.which("node"):
            self.skipTest("node not installed")
        js_file = ROOT / "extension" / "injects" / "ui.js"
        src = js_file.read_text(encoding="utf-8")
        self.assertNotIn("for (let lIdx = state.currentLineIndex", src)
        self.assertIn("const lIdx = 0;", src)

        probe = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
function extractFn(name) {
  const start = src.indexOf(`function ${name}(`);
  if (start < 0) throw new Error('missing ' + name);
  let i = src.indexOf('{', start), d = 0;
  for (; i < src.length; i++) {
    if (src[i] === '{') d++;
    else if (src[i] === '}' && --d === 0) return src.slice(start, i + 1);
  }
  throw new Error('unbalanced ' + name);
}
const getTaskPromptEntries = new Function(extractFn('getTaskPromptEntries') + '; return getTaskPromptEntries;')();
const splitTextToLines = new Function(extractFn('splitTextToLines') + '; return splitTextToLines;')();
const parsePreset = new Function(extractFn('parsePreset') + '; return parsePreset;')();

const entries = getTaskPromptEntries({ text: 'Line1\nLine2\n\nLine3', single_prompt: false });
if (entries.length !== 1 || !entries[0].includes('Line3')) throw new Error('getTaskPromptEntries split: ' + JSON.stringify(entries));
const lines = splitTextToLines('Cam A\nCam B\nCam C');
if (lines.length !== 1) throw new Error('splitTextToLines split: ' + JSON.stringify(lines));
const pp = parsePreset('Header 1\nHeader 2\n\nFooter 1\nFooter 2');
const combined = `${pp.before}\n${entries[0]}\n${pp.after}`.trim();
if (!combined.includes('Header 1') || !combined.includes('Line2') || !combined.includes('Footer 2')) {
  throw new Error('parsePreset lost content: ' + combined);
}
console.log('OK');
"""
        proc = subprocess.run(["node", "-e", probe, str(js_file)], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
        self.assertIn("OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
