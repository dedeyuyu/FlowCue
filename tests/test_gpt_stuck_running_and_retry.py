# -*- coding: utf-8 -*-
"""
回归测试：GPT 生图僵尸「生成中 (running)」任务回收、全部浏览器关闭看门狗超时、
迟到 gpt_task_status 拦截，以及「🔄 重试失败」重置全部未完成任务。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication, QMessageBox

from models.config_manager import ConfigManager
from models.gpt_image_model import GPT_STAGE_ASSETS, GptImageModel
from services.plugin_server import PluginServer
from views.gpt_image_tab import GptImageTabWidget


def _seed_tasks(model: GptImageModel, items: list[dict]) -> None:
    model.tasks = [model._normalize_task(dict(x)) for x in items]
    model.save()


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class _FakeSocket:
    def __init__(self):
        self.sent: list[str] = []

    def isValid(self) -> bool:
        return True

    def sendTextMessage(self, text: str) -> int:
        self.sent.append(text)
        return len(text)


class TestGptStuckRunningAndRetry(unittest.TestCase):
    def setUp(self):
        self.app = _ensure_app()
        self._orig_info = QMessageBox.information
        self._orig_warn = QMessageBox.warning
        self.popups: list[str] = []
        QMessageBox.information = staticmethod(lambda _p, t, m, *a, **k: self.popups.append(f"INFO:{t}:{m}"))
        QMessageBox.warning = staticmethod(lambda _p, t, m, *a, **k: self.popups.append(f"WARN:{t}:{m}"))

    def tearDown(self):
        QMessageBox.information = self._orig_info
        QMessageBox.warning = self._orig_warn

    def _make_tab(self, tmp: str):
        d = Path(tmp)
        cm = ConfigManager(d)
        ps = PluginServer(port=0)
        tab = GptImageTabWidget(ps, cm, main_window=None)
        _seed_tasks(tab.model, [
            {"id": "t_ok", "name": "B1_OK", "prompt": "A valid prompt for ok image", "stage": GPT_STAGE_ASSETS, "status": "success"},
            {"id": "t_fail", "name": "B1_FAIL", "prompt": "A valid prompt for failed image", "stage": GPT_STAGE_ASSETS, "status": "failed", "attempts": 3, "assigned_client": "FC-DEAD1@gpt"},
            {"id": "t_stuck", "name": "B1_C1_Carmen_1x4", "prompt": "A valid prompt for stuck image", "stage": GPT_STAGE_ASSETS, "status": "running", "assigned_client": "FC-5AC5H@gpt", "message": "检测到成图已生成，等待高清图片加载完成..."},
            {"id": "t_pend", "name": "B1_PEND", "prompt": "A valid prompt for pending image", "stage": GPT_STAGE_ASSETS, "status": "pending"},
        ])
        return tab, ps

    def test_retry_failed_resets_both_failed_and_stuck_running_when_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            tab, ps = self._make_tab(tmp)
            try:
                tab.on_retry_failed_clicked()
                self.assertEqual(tab.model.get_task("t_ok")["status"], "success")
                self.assertEqual(tab.model.get_task("t_fail")["status"], "pending")
                self.assertEqual(tab.model.get_task("t_fail")["attempts"], 0)
                self.assertEqual(tab.model.get_task("t_fail")["assigned_client"], "")
                self.assertEqual(tab.model.get_task("t_stuck")["status"], "pending")
                self.assertEqual(tab.model.get_task("t_stuck")["assigned_client"], "")
                self.assertEqual(tab.model.get_task("t_pend")["status"], "pending")
            finally:
                tab.cleanup()
                tab.close()
                ps.stop()

    def test_retry_failed_protects_live_online_task_while_resetting_offline_zombie(self):
        with tempfile.TemporaryDirectory() as tmp:
            tab, ps = self._make_tab(tmp)
            try:
                s_live = _FakeSocket()
                ps.clients[s_live] = {
                    "client_id": "FC-LIVE1@gpt",
                    "instance_id": "FC-LIVE1",
                    "platform": "chatgpt",
                    "status": "busy",
                    "logged_in": True,
                }
                tab.model.update_task("t_pend", status="running", assigned_client="FC-LIVE1@gpt", message="正在生图...")
                tab._is_running = True
                tab._active_batches = {
                    "b_live": {"client_id": "FC-LIVE1@gpt", "task_ids": ["t_pend"], "started_at": time.monotonic()},
                    "b_dead": {"client_id": "FC-5AC5H@gpt", "task_ids": ["t_stuck"], "started_at": time.monotonic()},
                }

                tab.on_retry_failed_clicked()
                # Live online batch stays protected
                self.assertEqual(tab.model.get_task("t_pend")["status"], "running")
                self.assertIn("b_live", tab._active_batches)
                # Offline batch pruned & its stuck task + failed task reset
                self.assertNotIn("b_dead", tab._active_batches)
                self.assertIn("b_dead", tab._closed_batch_ids)
                self.assertEqual(tab.model.get_task("t_stuck")["status"], "pending")
                self.assertEqual(tab.model.get_task("t_fail")["status"], "pending")
                self.assertEqual(tab.model.get_task("t_ok")["status"], "success")
            finally:
                tab.cleanup()
                tab.close()
                ps.stop()

    def test_late_gpt_task_status_cannot_resurrect_running_on_closed_or_idle_or_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            tab, ps = self._make_tab(tmp)
            try:
                tab.model.update_task("t_stuck", status="pending", assigned_client="")
                tab._is_running = False
                # 1) Idle tab ignores late running event
                tab._on_hosted_event({
                    "client_id": "FC-5AC5H@gpt",
                    "type": "gpt_task_status",
                    "message": {"batch_id": "b_old", "task_id": "t_stuck", "status": "running", "progress_text": "等待高清图片..."},
                })
                self.assertEqual(tab.model.get_task("t_stuck")["status"], "pending")

                # 2) Closed batch ignored even while another run is active
                tab._is_running = True
                tab._record_closed_batch_id("b_closed")
                tab._on_hosted_event({
                    "client_id": "FC-5AC5H@gpt",
                    "type": "gpt_task_status",
                    "message": {"batch_id": "b_closed", "task_id": "t_stuck", "status": "running", "progress_text": "迟到"},
                })
                self.assertEqual(tab.model.get_task("t_stuck")["status"], "pending")

                # 3) Active batch still cannot regress an already-success task back to running
                tab._active_batches["b_cur"] = {"client_id": "FC-5AC5H@gpt", "task_ids": ["t_ok"]}
                tab._on_hosted_event({
                    "client_id": "FC-5AC5H@gpt",
                    "type": "gpt_task_status",
                    "message": {"batch_id": "b_cur", "task_id": "t_ok", "status": "running", "progress_text": "迟到"},
                })
                self.assertEqual(tab.model.get_task("t_ok")["status"], "success")
            finally:
                tab.cleanup()
                tab.close()
                ps.stop()

    def test_finish_disconnect_watchdog_all_offline_and_start_auto_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            tab, ps = self._make_tab(tmp)
            try:
                # 1) _finish_gpt_run recovers orphaned running tasks and closes residual batches
                tab._is_running = True
                tab._active_batches["b_res"] = {"client_id": "FC-5AC5H@gpt", "task_ids": ["t_stuck"]}
                tab._finish_gpt_run(notify_wave=False)
                self.assertFalse(tab._is_running)
                self.assertEqual(tab._active_batches, {})
                self.assertIn("b_res", tab._closed_batch_ids)
                self.assertEqual(tab.model.get_task("t_stuck")["status"], "pending")

                # 2) _on_client_disconnected recovers orphaned running task even when idle
                tab.model.update_task("t_stuck", status="running", assigned_client="FC-5AC5H@gpt")
                tab._on_client_disconnected("FC-5AC5H@gpt")
                self.assertEqual(tab.model.get_task("t_stuck")["status"], "pending")
                self.assertEqual(tab.model.get_task("t_stuck")["assigned_client"], "")

                # 3) Watchdog detects offline client even when ALL browsers are closed (online_cids == set())
                tab.model.update_task("t_stuck", status="running", assigned_client="FC-5AC5H@gpt")
                tab._is_running = True
                tab._wave_active = True
                tab._active_batches["b_all_off"] = {
                    "client_id": "FC-5AC5H@gpt",
                    "task_ids": ["t_stuck"],
                    "started_at": time.monotonic() - 200.0,
                    "last_activity_at": time.monotonic() - 120.0,
                    "timeout_sec": 300.0,
                }
                tab._on_batch_watchdog_tick()
                self.assertNotIn("b_all_off", tab._active_batches)
                self.assertIn("b_all_off", tab._watchdog_expired_batch_ids)
                self.assertEqual(tab.model.get_task("t_stuck")["status"], "pending")
                tab._wave_active = False
                tab._is_running = False

                # 4) on_start_run automatically reclaims stuck running task when idle
                tab.model.update_task("t_pend", status="success")
                tab.model.update_task("t_stuck", status="running", assigned_client="FC-5AC5H@gpt")
                tab.on_start_run(silent=True)
                self.assertEqual(tab.model.get_task("t_stuck")["status"], "pending")

                # 5) on_stop_run sweeps orphaned running task even when already idle
                tab.model.update_task("t_stuck", status="running", assigned_client="FC-5AC5H@gpt")
                tab._is_running = False
                tab.on_stop_run()
                self.assertEqual(tab.model.get_task("t_stuck")["status"], "pending")
                self.assertEqual(tab.model.get_task("t_stuck")["assigned_client"], "")
            finally:
                tab.cleanup()
                tab.close()
                ps.stop()

    def test_retry_failed_unlocks_running_state_when_only_offline_batch_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            tab, ps = self._make_tab(tmp)
            try:
                tab._is_running = True
                tab._wave_active = False
                tab._active_batches = {
                    "b_dead_only": {"client_id": "FC-5AC5H@gpt", "task_ids": ["t_stuck"], "started_at": time.monotonic()},
                }
                tab.on_retry_failed_clicked()
                self.assertFalse(tab._is_running)
                self.assertEqual(tab._active_batches, {})
                self.assertIn("b_dead_only", tab._closed_batch_ids)
                self.assertEqual(tab.model.get_task("t_stuck")["status"], "pending")
                self.assertEqual(tab.model.get_task("t_fail")["status"], "pending")
            finally:
                tab.cleanup()
                tab.close()
                ps.stop()

    def test_batch_finished_resets_all_popped_batches_for_same_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            tab, ps = self._make_tab(tmp)
            try:
                tab.model.update_task("t_pend", status="running", assigned_client="FC-5AC5H@gpt", assigned_email="a@example.com")
                tab.model.update_task("t_stuck", status="running", assigned_client="FC-5AC5H@gpt", assigned_email="a@example.com")
                tab._is_running = True
                tab._active_batches = {
                    "b1": {"client_id": "FC-5AC5H@gpt", "task_ids": ["t_pend"]},
                    "b2": {"client_id": "FC-5AC5H@gpt", "task_ids": ["t_stuck"]},
                }
                tab._on_hosted_event({
                    "client_id": "FC-5AC5H@gpt",
                    "type": "gpt_batch_finished",
                    "message": {"batch_id": "", "done_count": 0, "fail_count": 0},
                })
                self.assertEqual(tab.model.get_task("t_pend")["status"], "pending")
                self.assertEqual(tab.model.get_task("t_stuck")["status"], "pending")
                self.assertEqual(tab.model.get_task("t_pend")["assigned_email"], "")
                self.assertEqual(tab.model.get_task("t_stuck")["assigned_email"], "")
            finally:
                tab.cleanup()
                tab.close()
                ps.stop()

    def test_model_load_clears_running_and_assigned_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            m = GptImageModel(tmp)
            _seed_tasks(m, [
                {"id": "t_r", "name": "R1", "prompt": "prompt text", "status": "running", "assigned_client": "FC-OLD@gpt", "assigned_email": "old@example.com"},
            ])
            m2 = GptImageModel(tmp)
            tr = m2.get_task("t_r")
            self.assertEqual(tr["status"], "pending")
            self.assertEqual(tr["assigned_client"], "")
            self.assertEqual(tr["assigned_email"], "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
