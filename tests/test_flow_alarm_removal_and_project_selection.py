# -*- coding: utf-8 -*-
"""
Verification tests for:
1. Complete removal of Flow extension 'unusual activity / security limit' alarm modal,
   audio beeper, body polling & auto-reload countdown (`extension/injects/ui.js`).
2. Project list ExtendedSelection (drag-box / Shift / Ctrl), batch checkbox sync,
   check_only_items, and persistent check state across reload/theme refresh/empty selection.
3. Strict checked-project filtering in Batch Splice, Batch Verify, Copy All JSON, and AI enqueue.
4. Single-queue batching for AI Select Presets & AI Title Cards (N checked projects -> 1 AI queue job),
   with batch prompt listing all N projects & smart batch-signature deduplication.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QAbstractItemView, QApplication, QMessageBox, QWidget

app = QApplication.instance() or QApplication(sys.argv)


def _create_project(base_dir: Path, idx: int, name: str, title_brief: str = "") -> Path:
    from models.project_model import ProjectModel

    pdir = base_dir / f"{idx:02d}_{name}-flow"
    pdir.mkdir(parents=True, exist_ok=True)
    pm = ProjectModel(pdir)
    pm.index = idx
    pm.col1_name = name
    pm.chinese_text = f"中文{idx}"
    pm.original_text = f"Dios siempre te bendice paso {idx}."
    pm.spanish_segments = [{"text": f"Dios siempre te bendice paso {idx}.", "length": 35, "duration": 4}]
    pm.title_brief = title_brief
    pm.save()
    return pdir


def test_1_flow_security_alarm_completely_removed():
    ui_js = ROOT / "extension" / "injects" / "ui.js"
    src = ui_js.read_text(encoding="utf-8")

    forbidden = [
        "checkForUnusualActivity",
        "handleUnusualActivityDetected",
        "startActivityCheck",
        "stopActivityCheck",
        "playAlarmSound",
        "pauseAlarmCountdown",
        "resumeFromAlarm",
        "alarmDialogEl",
        "检测到安全限制",
        "btn-alarm-manual",
        "btn-alarm-reload",
        "btn-alarm-resume",
    ]
    for token in forbidden:
        assert token not in src, f"Forbidden alarm logic still present in ui.js: {token}"

    # Verify syntax via node --check
    proc = subprocess.run(["node", "--check", str(ui_js)], capture_output=True, text=True)
    assert proc.returncode == 0, f"node --check failed: {proc.stderr}"
    print("PASS - Test 1: Flow security/unusual-activity alarm completely removed & ui.js syntax valid")


def test_2_project_list_multiselect_and_persistent_checks():
    from models.config_manager import ConfigManager
    from models.template_manager import TemplateManager
    from views.project_workspace_page import ProjectWorkspacePage

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ws_dir = root / "ws_projects"
        ws_dir.mkdir()
        for i in range(1, 6):
            _create_project(ws_dir, i, f"Task{i}")

        cm = ConfigManager(root)
        tm = TemplateManager(root)
        fake_mw = QWidget()
        fake_mw.workspace_dir = root
        fake_mw.config_manager = cm
        fake_mw.template_manager = tm
        fake_mw.plugin_server = None
        fake_mw.agy_runner = None

        page = ProjectWorkspacePage("ws_1", "项目管理", str(ws_dir), fake_mw)
        page.reload_projects_list()

        # 1) ExtendedSelection enabled for drag-box / Shift / Ctrl multi-select
        assert page.list_projects.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection
        assert page.list_projects.count() == 5
        assert len(page.get_checked_project_items()) == 5
        assert "(5/5)" in page.lbl_project_list_title.text()

        # 2) Uncheck 0, 2, 4 -> reload & theme refresh MUST preserve exact check states (only 1, 3 checked!)
        for idx in (0, 2, 4):
            page.list_projects.item(idx).setCheckState(Qt.CheckState.Unchecked)
        assert len(page.get_checked_project_items()) == 2
        assert "(2/5)" in page.lbl_project_list_title.text()

        page.reload_projects_list()
        states_after_reload = [
            page.list_projects.item(i).checkState() == Qt.CheckState.Checked
            for i in range(5)
        ]
        assert states_after_reload == [False, True, False, True, False], f"States reset on reload: {states_after_reload}"

        page.refresh_theme_colors()
        states_after_theme = [
            page.list_projects.item(i).checkState() == Qt.CheckState.Checked
            for i in range(5)
        ]
        assert states_after_theme == [False, True, False, True, False], f"States reset on theme refresh: {states_after_theme}"

        # 3) Clear ALL checks -> reload MUST stay 0/5 (NEVER jump back to 5/5!)
        page.deselect_all_projects()
        assert len(page.get_checked_project_items()) == 0
        page.reload_projects_list()
        assert len(page.get_checked_project_items()) == 0
        assert "(0/5)" in page.lbl_project_list_title.text()

        # 4) Multi-select items 0, 1, 2 and batch toggle checked
        items_012 = [page.list_projects.item(i) for i in (0, 1, 2)]
        page._apply_batch_check_toggle(items_012, True)
        assert [page.list_projects.item(i).checkState() == Qt.CheckState.Checked for i in range(5)] == [
            True, True, True, False, False
        ]

        # 5) check_only_items([item3, item4]) -> ONLY 3, 4 checked
        page.check_only_items([page.list_projects.item(3), page.list_projects.item(4)])
        assert [page.list_projects.item(i).checkState() == Qt.CheckState.Checked for i in range(5)] == [
            False, False, False, True, True
        ]

        # 6) Brand-new 6th project defaults checked while existing 0..4 keep exact prior check states!
        _create_project(ws_dir, 6, "Task6New")
        page.reload_projects_list()
        assert page.list_projects.count() == 6
        assert [page.list_projects.item(i).checkState() == Qt.CheckState.Checked for i in range(6)] == [
            False, False, False, True, True, True
        ]
        page.cleanup()

    print("PASS - Test 2: Project list ExtendedSelection, batch check sync & persistent check states")


def test_3_batch_operations_strictly_respect_checked_projects():
    from models.config_manager import ConfigManager
    from models.template_manager import TemplateManager
    from views.project_workspace_page import ProjectWorkspacePage
    from views.video_compare_widget import BatchAllTasksSpliceDialog, BatchAllTasksVerifyDialog

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ws_dir = root / "ws_projects"
        ws_dir.mkdir()
        for i in range(1, 5):
            _create_project(ws_dir, i, f"Proj{i}")

        cm = ConfigManager(root)
        tm = TemplateManager(root)
        fake_mw = QWidget()
        fake_mw.workspace_dir = root
        fake_mw.config_manager = cm
        fake_mw.template_manager = tm
        fake_mw.plugin_server = None
        fake_mw.agy_runner = None

        page = ProjectWorkspacePage("ws_1", "项目管理", str(ws_dir), fake_mw)
        page.reload_projects_list()

        # Check only Proj2 and Proj4
        page.check_only_items([page.list_projects.item(1), page.list_projects.item(3)])
        allowed = page.get_checked_project_paths()
        assert len(allowed) == 2

        dlg_splice = BatchAllTasksSpliceDialog(
            storage_manager=page.storage_manager,
            main_window=fake_mw,
            config_manager=cm,
            allowed_project_paths=allowed,
        )
        assert dlg_splice.table.rowCount() == 2
        splice_ids = [dlg_splice.table.item(r, 1).text() for r in range(2)]
        assert splice_ids == ["02_Proj2-flow", "04_Proj4-flow"]
        dlg_splice.close()

        dlg_verify = BatchAllTasksVerifyDialog(
            storage_manager=page.storage_manager,
            config_manager=cm,
            allowed_project_paths=allowed,
        )
        assert dlg_verify.table.rowCount() == 2
        verify_ids = [dlg_verify.table.item(r, 1).text() for r in range(2)]
        assert verify_ids == ["02_Proj2-flow", "04_Proj4-flow"]
        dlg_verify.close()

        # Uncheck everything -> copy_all_projects_tasks_json must NOT silently export all 4!
        assert "勾选" in page.btn_copy_all_ws_json.text()
        assert "全页" not in page.btn_copy_all_ws_json.text()
        assert "勾选" in page.detail_widget.btn_copy_all_projects_json.text()
        page.deselect_all_projects()
        assert page.get_checked_project_items() == []
        assert page.copy_all_projects_tasks_json(silent_prompts=True) is None
        page.cleanup()

    print("PASS - Test 3: Batch Splice, Batch Verify & Copy JSON strictly follow checked projects")


def test_4_single_queue_batch_ai_presets_and_title_cards():
    from models.config_manager import ConfigManager
    from models.template_manager import TemplateManager
    from services.agy_runner import AgyRunnerManager
    from services.agy_stage_prompts import (
        STAGE_PROJECT_SELECT_PRESETS,
        STAGE_REELS_DESIGN_TITLE_CARD,
        build_stage_prompt,
    )
    from views.project_workspace_page import ProjectWorkspacePage

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ws_dir = root / "ws_projects"
        ws_dir.mkdir()
        cards_dir = root / "title_cards"
        cards_dir.mkdir()

        _create_project(ws_dir, 1, "Alpha", title_brief='陈渺-男2号，标题："Dios te ama"')
        _create_project(ws_dir, 2, "Beta", title_brief='安沐晟，标题："Nunca te rindas"')
        _create_project(ws_dir, 3, "Gamma", title_brief="")  # No title brief -> should be skipped cleanly
        _create_project(ws_dir, 4, "Delta", title_brief='小溪，标题："Fe verdadera"')

        cm = ConfigManager(root)
        cm.reels_title_cards_dir = str(cards_dir)
        cm.save()
        tm = TemplateManager(root)

        # Keep jobs in queued/running state by using a runner with custom submit inspection
        captured_jobs = []
        import threading
        release_evt = threading.Event()

        def _hold_hook(job, _cfg, _log):
            captured_jobs.append(job)
            release_evt.wait(timeout=3.0)
            return True, "ok", ""

        runner = AgyRunnerManager(root, runner_hook=_hold_hook)
        page = None
        try:
            fake_mw = QWidget()
            fake_mw.workspace_dir = root
            fake_mw.config_manager = cm
            fake_mw.template_manager = tm
            fake_mw.plugin_server = None
            fake_mw.agy_runner = runner
            fake_mw._refresh_global_ai_queue_bar = lambda: None

            page = ProjectWorkspacePage("ws_1", "项目管理", str(ws_dir), fake_mw)
            page.reload_projects_list()

            # 1) All 4 checked -> AI Select Presets MUST submit ONLY 1 single batched job covering all 4!
            res_p1 = page.enqueue_ai_select_presets(silent_prompts=True)
            assert res_p1["queued"] == 1
            assert res_p1["project_count"] == 4
            job_p1 = res_p1["job"]
            assert job_p1 is not None
            assert len(job_p1["context"]["projects"]) == 4

            # Verify batch prompt contains ALL 4 project IDs
            prompt_p1 = build_stage_prompt(
                STAGE_PROJECT_SELECT_PRESETS,
                job_p1["context"],
                agy_config=runner.get_config(),
            )
            for pid in ("01_Alpha-flow", "02_Beta-flow", "03_Gamma-flow", "04_Delta-flow"):
                assert pid in prompt_p1, f"Missing {pid} in batched preset prompt!"
            assert "4 个" in prompt_p1

            # Re-submitting exact same 4 checked projects while queued/running -> deduped!
            res_p1_dup = page.enqueue_ai_select_presets(silent_prompts=True)
            assert res_p1_dup["queued"] == 0
            assert res_p1_dup["skipped_dup"] == 1

            # Checking a DIFFERENT subset (only 01 & 02) -> allowed to queue as a separate batch!
            page.check_only_items([page.list_projects.item(0), page.list_projects.item(1)])
            res_p2 = page.enqueue_ai_select_presets(silent_prompts=True)
            assert res_p2["queued"] == 1
            assert res_p2["project_count"] == 2

            # 2) Re-check all 4 -> AI Title Cards MUST pack the 3 non-empty title projects into 1 single job & skip 1 empty!
            page.select_all_projects()
            res_tc = page.enqueue_ai_design_title_cards(silent_prompts=True)
            assert res_tc["queued"] == 1
            assert res_tc["project_count"] == 3
            assert res_tc["skipped_empty"] == 1
            job_tc = res_tc["job"]
            assert len(job_tc["context"]["projects"]) == 3

            prompt_tc = build_stage_prompt(
                STAGE_REELS_DESIGN_TITLE_CARD,
                job_tc["context"],
                agy_config=runner.get_config(),
            )
            for expected in ("01_Alpha-flow", "02_Beta-flow", "04_Delta-flow", "Dios te ama", "Nunca te rindas", "Fe verdadera"):
                assert expected in prompt_tc, f"Missing '{expected}' in batched title card prompt!"
            assert "03_Gamma-flow" not in prompt_tc, "Empty-title project 03_Gamma should not be in title card prompt!"

            # 3) Uncheck all -> neither AI Presets nor AI Title Cards queues anything!
            page.deselect_all_projects()
            assert page.enqueue_ai_select_presets(silent_prompts=True)["queued"] == 0
            assert page.enqueue_ai_design_title_cards(silent_prompts=True)["queued"] == 0
        finally:
            release_evt.set()
            if page is not None:
                page.cleanup()

    print("PASS - Test 4: AI Select Presets & AI Title Cards pack N checked projects into 1 single AI queue job")


if __name__ == "__main__":
    test_1_flow_security_alarm_completely_removed()
    test_2_project_list_multiselect_and_persistent_checks()
    test_3_batch_operations_strictly_respect_checked_projects()
    test_4_single_queue_batch_ai_presets_and_title_cards()
    print("\nALL FLOW ALARM REMOVAL & PROJECT SELECTION TESTS PASSED!")
