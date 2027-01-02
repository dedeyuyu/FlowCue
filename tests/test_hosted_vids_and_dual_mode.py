# -*- coding: utf-8 -*-
"""
自动化测试：全局托管新增 Google Vids 月度额度模式与 Flow+Vids 双引擎模式。
"""

from __future__ import annotations

import calendar
import datetime as dt
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication, QMessageBox

from models.browser_manager_model import BrowserManagerModel
from services.browser_launcher import _norm_platform_name
from views.browser_manager_tab import BrowserManagerTabWidget, BrowserPageSettingsDialog
from views.hosted_mode_widget import HostedModeWidget


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class _FakePluginServer(QObject):
    client_connected_signal = pyqtSignal(dict)
    client_disconnected_signal = pyqtSignal(str)
    client_updated_signal = pyqtSignal(dict)
    rpc_response_signal = pyqtSignal(dict)
    hosted_event_signal = pyqtSignal(dict)

    def __init__(self, clients=None):
        super().__init__()
        self._clients = list(clients or [])
        self.rpc_calls: list[tuple[str, str, dict]] = []
        self.activated_cids: list[str] = []
        self._req_seq = 0

    def is_running(self):
        return True

    def get_online_clients(self, platform=None):
        if platform == "flow":
            return [c for c in self._clients if str(c.get("platform") or "flow").lower() == "flow"]
        if platform == "vids":
            return [
                c for c in self._clients
                if str(c.get("platform") or "").lower() == "vids"
                or "docs.google.com/videos" in str(c.get("url") or "").lower()
            ]
        if platform == "muse":
            return [c for c in self._clients if str(c.get("platform") or "").lower() == "muse"]
        return list(self._clients)

    def get_client(self, cid: str):
        for c in self._clients:
            if str(c.get("client_id") or "") == str(cid or ""):
                return c
        return None

    def send_rpc_action(self, client_id, action, params=None, request_id=None):
        self._req_seq += 1
        req_id = request_id or f"req_{self._req_seq}"
        self.rpc_calls.append((client_id, action, dict(params or {})))
        return req_id

    def cruise_activate_client(self, client_id):
        self.activated_cids.append(client_id)
        return True

    def set_instance_name(self, client_id, name):
        return True


class _FakeMainWindow:
    def __init__(self, ws_dir: str, bm_model: BrowserManagerModel | None = None):
        self.workspace_dir = ws_dir
        self.browser_manager_model = bm_model
        self.browser_manager_tab = None
        self.config_manager = None
        self.template_manager = None
        self.detail_widget = None
        self.list_projects = None

    def get_all_workspaces(self):
        return []


class TestVidsMonthlyQuotaModel(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.model = BrowserManagerModel(self._tmp.name)
        self.model.profiles = [
            {
                "id": "p_norm",
                "name": "NormalVids",
                "email": "norm@example.com",
                "groups": ["Vids分组"],
                "enabled": True,
                "vids_tier": "normal",
            },
            {
                "id": "p_pro_tier",
                "name": "ProTierVids",
                "email": "pro1@example.com",
                "groups": ["Vids分组"],
                "enabled": True,
                "vids_tier": "pro",
            },
            {
                "id": "p_pro_grp",
                "name": "ProGrpVids",
                "email": "pro2@example.com",
                "groups": ["Vids Pro分组"],
                "enabled": True,
                "vids_tier": "",
            },
        ]

    def tearDown(self):
        self._tmp.cleanup()

    def test_limits_and_pro_detection(self):
        self.assertEqual(self.model.get_vids_monthly_limits(), (25, 150))
        self.assertEqual(self.model.get_vids_monthly_limit(self.model.profiles[0]), 25)
        self.assertEqual(self.model.get_vids_monthly_limit(self.model.profiles[1]), 150)
        self.assertEqual(self.model.get_vids_monthly_limit(self.model.profiles[2]), 150)
        self.assertFalse(self.model.is_vids_pro(self.model.profiles[0]))
        self.assertTrue(self.model.is_vids_pro(self.model.profiles[1]))
        self.assertTrue(self.model.is_vids_pro(self.model.profiles[2]))

        self.model.set_vids_monthly_limits(30, 180)
        self.assertEqual(self.model.get_vids_monthly_limits(), (30, 180))
        self.assertEqual(self.model.get_vids_monthly_limit(self.model.profiles[0]), 30)
        self.assertEqual(self.model.get_vids_monthly_limit(self.model.profiles[1]), 180)

    def test_exhausted_until_end_of_month_and_clear(self):
        now = dt.datetime.now()
        last_day = calendar.monthrange(now.year, now.month)[1]
        expected_eom = dt.datetime(now.year, now.month, last_day, 23, 59, 59).timestamp()

        p_norm = self.model.profiles[0]
        self.assertTrue(self.model.is_vids_available(p_norm))

        self.model.mark_vids_monthly_exhausted(p_norm, reason="unit_test")
        st, rem, _at, lim = self.model.get_vids_status(p_norm)
        self.assertEqual(st, "exhausted")
        self.assertEqual(lim, 25)
        self.assertGreater(rem, 0)
        self.assertFalse(self.model.is_vids_available(p_norm))
        self.assertAlmostEqual(float(p_norm["vids_exhausted_until"]), expected_eom, delta=5.0)

        summary = self.model.get_today_quota_summary(p_norm)
        self.assertIn("vids", summary)
        self.assertEqual(summary["vids"]["state"], "exhausted")
        self.assertEqual(summary["vids"]["limit"], 25)
        self.assertFalse(summary["vids"]["is_pro"])

        kept, skipped = self.model.filter_and_order_vids_profiles_for_wave(self.model.profiles)
        self.assertEqual([p["id"] for p in skipped], ["p_norm"])
        self.assertEqual({p["id"] for p in kept}, {"p_pro_tier", "p_pro_grp"})

        # 跨月自动解锁
        with patch.object(self.model, "_current_month_str", return_value="2099-01"):
            self.assertTrue(self.model.is_vids_available(p_norm))
            self.assertEqual(self.model.get_vids_status(p_norm)[0], "available")

        # 手动清除本月已满标记
        self.model.clear_today_daily_records([p_norm["id"]], platform="vids")
        self.assertTrue(self.model.is_vids_available(p_norm))
        self.assertEqual(self.model.get_vids_status(p_norm)[0], "available")

        # 再次标记并用 clear_vids_monthly_exhausted 解锁
        self.model.mark_vids_monthly_exhausted(p_norm, reason="again")
        self.assertFalse(self.model.is_vids_available(p_norm))
        self.model.clear_vids_monthly_exhausted(p_norm)
        self.assertTrue(self.model.is_vids_available(p_norm))


class TestHostedVidsAndDualMode(unittest.TestCase):
    def setUp(self):
        self.app = _ensure_app()
        self._tmp = tempfile.TemporaryDirectory()
        self.ws_dir = self._tmp.name
        self.bm_model = BrowserManagerModel(self.ws_dir)
        self.bm_model.profiles = [
            {
                "id": "p_vids_1",
                "name": "Vids1",
                "email": "vids1@example.com",
                "groups": ["Vids分组"],
                "enabled": True,
                "vids_tier": "normal",
            },
            {
                "id": "p_vids_pro",
                "name": "VidsPro",
                "email": "vidspro@example.com",
                "groups": ["Vids分组"],
                "enabled": True,
                "vids_tier": "pro",
            },
        ]
        self.flow_c = {
            "client_id": "FC-FLOW1",
            "instance_id": "FC-FLOW1",
            "email": "flow1@example.com",
            "platform": "flow",
            "url": "https://flow.google.com/project/abc",
            "points_known": True,
            "remaining_points": 50,
            "secondary_tab": False,
        }
        self.vids_c1 = {
            "client_id": "FC-V1@vids",
            "instance_id": "FC-V1",
            "profile_id": "p_vids_1",
            "email": "vids1@example.com",
            "platform": "vids",
            "url": "https://docs.google.com/videos/d/123/edit",
            "secondary_tab": False,
        }
        self.vids_c2 = {
            "client_id": "FC-VP@vids",
            "instance_id": "FC-VP",
            "profile_id": "p_vids_pro",
            "email": "vidspro@example.com",
            "platform": "vids",
            "url": "https://docs.google.com/videos/d/456/edit",
            "secondary_tab": False,
        }
        self.ps = _FakePluginServer([self.flow_c, self.vids_c1, self.vids_c2])
        self.mw = _FakeMainWindow(self.ws_dir, self.bm_model)
        self.widget = HostedModeWidget(self.ps, self.mw)

    def tearDown(self):
        self.widget.deleteLater()
        self._tmp.cleanup()

    def test_platform_norm_and_combo_and_width(self):
        self.assertEqual(_norm_platform_name("vids"), "vids")
        self.assertEqual(_norm_platform_name("VIDS"), "vids")
        vals = [self.widget.combo_hosted_engine.itemData(i) for i in range(self.widget.combo_hosted_engine.count())]
        self.assertEqual(vals, ["flow", "vids", "flow_then_vids", "muse", "gemini"])

        for eng in ("flow", "vids", "gemini", "flow_then_vids"):
            idx = self.widget.combo_hosted_engine.findData(eng)
            self.widget.combo_hosted_engine.setCurrentIndex(idx)
            self.app.processEvents()
            w = self.widget.minimumSizeHint().width()
            self.assertLessEqual(w, 1050, f"Engine {eng} min width too wide: {w}")

        # 双引擎显示第二组 Vids 分组下拉，单引擎隐藏
        self.assertTrue(self.widget.combo_vids_browser_group.isVisibleTo(self.widget))
        self.widget.combo_hosted_engine.setCurrentIndex(self.widget.combo_hosted_engine.findData("vids"))
        self.assertFalse(self.widget.combo_vids_browser_group.isVisibleTo(self.widget))

    def test_client_isolation_and_cruise_candidates(self):
        self.widget.combo_hosted_engine.setCurrentIndex(self.widget.combo_hosted_engine.findData("flow"))
        self.assertEqual([c["client_id"] for c in self.widget._clients()], ["FC-FLOW1"])

        self.widget.combo_hosted_engine.setCurrentIndex(self.widget.combo_hosted_engine.findData("vids"))
        self.assertEqual({c["client_id"] for c in self.widget._clients()}, {"FC-V1@vids", "FC-VP@vids"})

        self.widget.combo_hosted_engine.setCurrentIndex(self.widget.combo_hosted_engine.findData("flow_then_vids"))
        self.widget._dual_phase = "flow"
        self.assertEqual([c["client_id"] for c in self.widget._clients()], ["FC-FLOW1"])
        # 巡航候选包含 Flow 与 Vids
        cruise_ids = {c["client_id"] for c in self.widget._get_all_cruise_candidates()}
        self.assertEqual(cruise_ids, {"FC-FLOW1", "FC-V1@vids", "FC-VP@vids"})

        self.widget._dual_phase = "vids"
        self.assertEqual({c["client_id"] for c in self.widget._clients()}, {"FC-V1@vids", "FC-VP@vids"})

    def test_allocate_vids_batches_ignores_duration_and_points(self):
        self.widget.combo_hosted_engine.setCurrentIndex(self.widget.combo_hosted_engine.findData("vids"))
        tasks = [
            {
                "task_id": f"t_{i}",
                "duration": 15 if i % 2 == 0 else 3,
                "prompt": f"p{i}",
                "download_path": str(Path(self.ws_dir) / f"v_{i}.mp4"),
            }
            for i in range(40)
        ]
        raw_batches = [
            {
                "project_path": self.ws_dir,
                "project_label": "测试项目",
                "short": "P1",
                "tasks": tasks,
                "seg_indices": list(range(40)),
                "images": [],
                "points": 999,
            }
        ]
        self.widget._allocate_vids_batches(raw_batches, [self.vids_c1, self.vids_c2])
        # 第一个普通号最多拿 25 个，第二个 Pro 号拿剩余 15 个（上限 150）
        self.assertEqual(len(self.widget.batches), 2)
        b0, b1 = self.widget.batches[0], self.widget.batches[1]
        self.assertEqual(b0["engine"], "vids")
        self.assertEqual(b0["upload_state"], "成功")
        self.assertEqual(b0["points"], 0)
        self.assertEqual(len(b0["tasks"]), 25)
        self.assertEqual(len(b1["tasks"]), 15)

    def test_dispatch_activates_and_immediately_marks_monthly_exhausted(self):
        self.widget.combo_hosted_engine.setCurrentIndex(self.widget.combo_hosted_engine.findData("vids"))
        dp = str(Path(self.ws_dir) / "v_0.mp4")
        b = {
            "id": "proj#V1",
            "short": "Vids-测试(1个)",
            "project_path": self.ws_dir,
            "project_label": "测试",
            "batch_no": 1,
            "tasks": [{"task_id": "t0", "prompt": "hi", "download_path": dp}],
            "seg_indices": [0],
            "images": [],
            "points": 0,
            "engine": "vids",
            "cid": "FC-V1@vids",
            "email": "vids1@example.com",
            "iid": "FC-V1",
            "who": "Vids1",
            "upload_state": "成功",
            "upload_failed": {},
            "run_state": "未开始",
            "ok": 0,
            "fail": 0,
            "done_paths": set(),
            "fail_msgs": {},
        }
        entry = {
            "cid": "FC-V1@vids",
            "email": "vids1@example.com",
            "iid": "FC-V1",
            "who": "Vids1",
            "points": 0,
            "low": False,
            "engine": "vids",
            "batch_ids": [b["id"]],
        }
        self.widget.batches = [b]
        self.widget.plan = {"FC-V1@vids": entry}
        self.widget.running = True
        self.widget.run_released_cids = {"FC-V1@vids"}

        self.assertTrue(self.bm_model.is_vids_available(self.bm_model.profiles[0]))
        self.widget._dispatch_next(entry)
        # 派发前已激活窗口；仅 1/25（未满额）绝不标记本月已满！
        self.assertIn("FC-V1@vids", self.ps.activated_cids)
        self.assertTrue(any(act == "run_tasks" and cid == "FC-V1@vids" for cid, act, _p in self.ps.rpc_calls))
        self.assertTrue(self.bm_model.is_vids_available(self.bm_model.profiles[0]))

        # 若分配满 25/25 个任务，开始执行即立即标记本月已满
        entry_full = {
            "cid": "FC-V1@vids",
            "email": "vids1@example.com",
            "iid": "FC-V1",
            "who": "Vids1",
            "points": 0,
            "vids_limit": 25,
            "low": False,
            "engine": "vids",
            "batch_ids": ["proj#VF"],
        }
        b_full = dict(b, id="proj#VF", run_state="未开始", tasks=[{"task_id": f"tf_{i}", "prompt": "hi", "download_path": str(Path(self.ws_dir) / f"f_{i}.mp4")} for i in range(25)], seg_indices=list(range(25)))
        self.widget.batches = [b, b_full]
        self.widget.plan = {"FC-V1@vids": entry_full}
        self.widget._dispatch_next(entry_full)
        self.assertFalse(self.bm_model.is_vids_available(self.bm_model.profiles[0]))
        self.widget.batches = [b]
        self.widget.plan = {"FC-V1@vids": entry}

        # uploading 事件再次激活窗口
        self.ps.activated_cids.clear()
        self.widget._vids_last_activate_ts.clear()
        self.widget._on_hosted_event({
            "type": "hosted_task_status",
            "message": {
                "batch_id": b["id"],
                "client_id": "FC-V1@vids",
                "status": "uploading",
                "platform": "vids",
                "message": "正在上传图片",
            },
        })
        self.assertIn("FC-V1@vids", self.ps.activated_cids)

        # 结单时不调用 get_points，且正确记录成功
        self.ps.rpc_calls.clear()
        self.widget.flow_wave_active = True
        self.widget._flow_rolling_mode = True
        self.widget._flow_rolling_engine = "vids"
        with patch.object(self.widget, "_retire_flow_rolling_client") as mock_retire:
            self.widget._on_hosted_event({
                "type": "hosted_batch_finished",
                "message": {
                    "batch_id": b["id"],
                    "client_id": "FC-V1@vids",
                    "platform": "vids",
                    "results": [{"status": "success", "download_path": dp}],
                },
            })
            mock_retire.assert_called_once()
            _, kw = mock_retire.call_args
            self.assertTrue(kw.get("close_browser"))
            self.assertFalse(kw.get("allow_requeue"))
        self.assertEqual(b["ok"], 1)
        self.assertEqual(b["run_state"], "完成")
        self.assertFalse(any(act == "get_points" for _c, act, _p in self.ps.rpc_calls))

    def test_upload_mixin_skips_preupload_for_vids(self):
        self.widget.combo_hosted_engine.setCurrentIndex(self.widget.combo_hosted_engine.findData("vids"))
        with patch.object(QMessageBox, "information") as mock_info:
            self.assertFalse(self.widget.start_upload(retry_only=False))
            mock_info.assert_called_once()
        with patch.object(self.widget, "start_run") as mock_run:
            self.widget.start_upload_and_run()
            mock_run.assert_called_once()

    def test_dual_mode_rolling_transition_and_stop_cancel(self):
        self.widget.combo_hosted_engine.setCurrentIndex(self.widget.combo_hosted_engine.findData("flow_then_vids"))
        self.widget.flow_wave_active = True
        self.widget._flow_rolling_mode = True
        self.widget._flow_rolling_engine = "flow"
        self.widget._dual_phase = "flow"
        self.widget._dual_stop_requested = False
        self.widget._dual_pending_vids_cfg = {
            "wave_size": 2,
            "connect_timeout_sec": 30,
            "auto_close_wave": True,
            "all_projects": True,
            "vids_wave_group": "Vids分组",
        }
        self.widget._flow_rolling_target_segs = {(self.ws_dir, 0): {"project_path": self.ws_dir, "seg": 0, "pts": 10}}

        with patch.object(self.widget, "_start_vids_rolling_phase", return_value=True) as mock_vids:
            self.widget._on_flow_wave_all_finished(True, "done")
            mock_vids.assert_called_once()

        # 用户主动停止时不得切入 Phase 2
        self.widget.flow_wave_active = True
        self.widget._flow_rolling_mode = True
        self.widget._flow_rolling_engine = "flow"
        self.widget._dual_pending_vids_cfg = {"wave_size": 2, "all_projects": True}
        self.widget.stop_flow_wave()
        self.assertTrue(self.widget._dual_stop_requested)
        self.assertIsNone(self.widget._dual_pending_vids_cfg)
        self.assertEqual(self.widget._dual_phase, "flow")

        # Vids 阶段完成后自动复位 _dual_phase = "flow"
        self.widget.flow_wave_active = True
        self.widget._flow_rolling_mode = True
        self.widget._flow_rolling_engine = "vids"
        self.widget._dual_phase = "vids"
        self.widget._on_flow_wave_all_finished(True, "vids_done")
        self.assertEqual(self.widget._dual_phase, "flow")

    def test_browser_manager_vids_filter_and_settings_dialog(self):
        dlg = BrowserPageSettingsDialog(self.bm_model)
        self.assertEqual(dlg.spin_vids_normal_limit.value(), 25)
        self.assertEqual(dlg.spin_vids_pro_limit.value(), 150)
        dlg.spin_vids_normal_limit.setValue(40)
        dlg.spin_vids_pro_limit.setValue(200)
        dlg._on_save_and_close()
        self.assertEqual(self.bm_model.get_vids_monthly_limits(), (40, 200))
        dlg.deleteLater()

        self.bm_model.mark_vids_monthly_exhausted(self.bm_model.profiles[0], reason="test")
        tab = BrowserManagerTabWidget(self.bm_model, self.ps)
        opts = [tab.combo_quota_filter.itemData(i) for i in range(tab.combo_quota_filter.count())]
        self.assertIn("vids_available", opts)
        self.assertIn("vids_exhausted", opts)

        tab.combo_quota_filter.setCurrentIndex(tab.combo_quota_filter.findData("vids_exhausted"))
        tab.refresh_table()
        self.assertEqual(tab.tbl_profiles.rowCount(), 1)

        tab.combo_quota_filter.setCurrentIndex(tab.combo_quota_filter.findData("vids_available"))
        tab.refresh_table()
        self.assertEqual(tab.tbl_profiles.rowCount(), 1)
        tab.deleteLater()

    def test_vids_per_project_split_no_duplicates_and_browser_count(self):
        """验证：
        1. 40 个任务（即使跨 3 个项目且有重复输入）严格按单项目独立拆批、零混批、零重复；
        2. 40 个任务只需 ceil(40/25)=2 个浏览器，200 个任务需 8 个；
        3. 第 1 个账号认领 25 个后即使失败断线，也不得重复派发给第 2 个账号；
        4. 不同项目同名 01.mp4 互不串台标记；
        5. 同一浏览器包含多个单项目批次时，前一批完成后在同窗继续派发下一批，全部完结才关窗。
        """
        import math
        from models.project_model import ProjectModel
        self.widget.combo_hosted_engine.setCurrentIndex(self.widget.combo_hosted_engine.findData("vids"))
        self.widget.flow_wave_active = True
        self.widget._flow_rolling_mode = True
        self.widget._flow_rolling_engine = "vids"
        self.widget._clear_flow_rolling_state()
        self.widget.flow_wave_active = True
        self.widget._flow_rolling_mode = True
        self.widget._flow_rolling_engine = "vids"

        # 创建 3 个真实临时项目（含不同图片与文案）
        projs = []
        raw_tasks_all = []
        for idx_p, (pname, cnt) in enumerate([("P_A", 10), ("P_B", 15), ("P_C", 15)]):
            pdir = Path(self.ws_dir) / pname
            (pdir / "downloads").mkdir(parents=True, exist_ok=True)
            img_name = f"face_{pname}.png"
            (pdir / "downloads" / img_name).write_bytes(b"\x89PNG\r\n\x1a\n" + pname.encode())
            pm = ProjectModel(pdir)
            pm.spanish_segments = [
                {"text": f"Hola from {pname} seg {s}", "image_name": img_name, "duration": 5}
                for s in range(cnt)
            ]
            pm.save()
            projs.append((str(pdir), pname, cnt, img_name))
            for s in range(cnt):
                raw_tasks_all.append({
                    "project_path": str(pdir),
                    "project_label": pname,
                    "short": pname,
                    "task": {
                        "task_id": f"{pname}_{s}",
                        "segment_index": s + 1,
                        "prompt": f"old_{pname}_{s}",
                        "image_name": img_name,
                        "local_image_path": str(pdir / "downloads" / img_name),
                        "download_path": str(pdir / "downloads" / f"{s + 1:02d}.mp4"),
                    },
                    "seg": s,
                    "pts": 10,
                    "fail_cnt": 0,
                    "last_pid": "",
                })

        # 1) 验证浏览器数量估算：40 -> 2；200 -> 8
        with patch.object(self.widget, "_collect_unclaimed_rolling_segments", return_value=raw_tasks_all):
            self.assertEqual(self.widget._count_unassigned_vids_browsers_for_rolling(True), 2)
        with patch.object(self.widget, "_collect_unclaimed_rolling_segments", return_value=raw_tasks_all * 5):
            self.assertEqual(self.widget._count_unassigned_vids_browsers_for_rolling(True), math.ceil(200 / 25))

        # 2) 第 1 个普通号认领 25 个任务（跨 P_A 10 + P_B 15 -> 2 个严格单项目批次！）
        with patch.object(self.widget, "_collect_unclaimed_rolling_segments", return_value=raw_tasks_all):
            b_list_1, _ = self.widget._allocate_vids_rolling_batches_for_client(self.vids_c1, profile_id="p_vids_1")
        self.assertEqual(len(b_list_1), 2)
        self.assertEqual(sum(len(b["tasks"]) for b in b_list_1), 25)
        for b in b_list_1:
            self.assertEqual(len({t["_project_path"] for t in b["tasks"]}), 1)
            for t in b["tasks"]:
                self.assertEqual(t["_project_path"], b["project_path"])

        # 3) _sync_latest_project_presets 不得跨项目串图/串文案/串路径！
        self.widget._sync_latest_project_presets(b_list_1)
        for b in b_list_1:
            expected_img = f"face_{b['project_label']}.png"
            for t in b["tasks"]:
                self.assertEqual(t["image_name"], expected_img)
                self.assertIn(f"Hola from {b['project_label'].replace('_', ' ')}", t["prompt"])
                self.assertIn(b["project_label"], t["download_path"])

        # 4) 验证 P_A/01.mp4 完成绝不会把 P_B/01.mp4 误标完成！
        dp_a0 = str(Path(projs[0][0]) / "downloads" / "01.mp4")
        dp_b0 = str(Path(projs[1][0]) / "downloads" / "01.mp4")
        self.assertFalse(self.widget._match_dp_for_seg(dp_b0, dp_a0))
        self.widget._mark_rolling_segment_done_for_path(b_list_1[0], dp_a0)
        self.assertIn((self.widget._norm_proj_key(projs[0][0]), 0), self.widget._flow_rolling_done_segs)
        self.assertNotIn((self.widget._norm_proj_key(projs[1][0]), 0), self.widget._flow_rolling_done_segs)

        # 5) 即使第 1 个账号的批次失败或断线，_claimed_rolling_segment_keys 仍锁住这 25 个分镜，绝不重复分给第 2 个账号！
        b_list_1[0]["run_state"] = "连接断开"
        b_list_1[1]["run_state"] = "连接断开"
        claimed = self.widget._claimed_rolling_segment_keys()
        self.assertEqual(len(claimed), 25)
        with patch.object(self.widget, "_collect_unclaimed_rolling_segments", return_value=raw_tasks_all):
            b_list_2, _ = self.widget._allocate_vids_rolling_batches_for_client(self.vids_c2, profile_id="p_vids_pro")
        self.assertEqual(sum(len(b["tasks"]) for b in b_list_2), 15)
        keys_1 = {(self.widget._norm_proj_key(t["_project_path"]), t["_seg_idx"]) for b in b_list_1 for t in b["tasks"]}
        keys_2 = {(self.widget._norm_proj_key(t["_project_path"]), t["_seg_idx"]) for b in b_list_2 for t in b["tasks"]}
        self.assertTrue(keys_1.isdisjoint(keys_2))
        self.assertEqual(len(keys_1) + len(keys_2), 40)

        # 6) 同一浏览器有 2 个单项目批次时，前一批结束不提前关窗，全部结束才关窗
        b_list_1[0]["run_state"] = "已发送"
        b_list_1[1]["run_state"] = "未开始"
        with patch.object(self.widget, "_retire_flow_rolling_client") as mock_retire:
            self.widget._handle_vids_hosted_batch_finished(b_list_1[0], {
                "batch_id": b_list_1[0]["id"],
                "client_id": "FC-V1@vids",
                "results": [{"status": "success", "download_path": dp_a0}],
            })
            mock_retire.assert_not_called()
            b_list_1[1]["run_state"] = "已发送"
            self.widget._handle_vids_hosted_batch_finished(b_list_1[1], {
                "batch_id": b_list_1[1]["id"],
                "client_id": "FC-V1@vids",
                "results": [{"status": "success", "download_path": dp_b0}],
            })
            mock_retire.assert_called_once()

    def test_extension_ui_js_vids_uploading_hook(self):
        ui_js = (ROOT / "extension" / "injects" / "ui.js").read_text(encoding="utf-8")
        self.assertIn('status: "uploading", platform: "vids"', ui_js)
        self.assertIn('platform: isVidsPage() ? "vids" : "flow"', ui_js)
        res = subprocess.run(["node", "--check", str(ROOT / "extension" / "injects" / "ui.js")], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
