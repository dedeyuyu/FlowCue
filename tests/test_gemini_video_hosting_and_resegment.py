# -*- coding: utf-8 -*-
"""
Gemini 视频生成托管、浏览器分组冷却、自定义时长「重新分段」与 PluginServer 协议全链路测试。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication

from models.browser_manager_model import BrowserManagerModel, DEFAULT_GEMINI_URL
from models.config_manager import ConfigManager
from services.plugin_server import PluginServer
from services.text_processor import TextProcessor
from views.hosted_mode_widget import HostedModeWidget
from views.project_detail_widget import ProjectDetailWidget


_APP_REF: QApplication | None = None


def _ensure_app() -> QApplication:
    global _APP_REF
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    _APP_REF = app
    return app


class _FakeSocket:
    def __init__(self):
        self.sent: list[str] = []
        self._alive = True

    def isValid(self) -> bool:
        return self._alive

    def sendTextMessage(self, text: str) -> int:
        self.sent.append(text)
        return len(text)

    def close(self) -> None:
        self._alive = False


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
        if not platform:
            return list(self._clients)
        return [c for c in self._clients if str(c.get("platform") or "flow").lower() == str(platform).lower()]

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

    def find_workspace_for_project_path(self, _pp):
        return None

    def reload_projects_list(self):
        pass


class TestGeminiBrowserManagerAndConfig(unittest.TestCase):
    def test_gemini_group_cooldown_moderation_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            m = BrowserManagerModel(tmp)
            self.assertIn("Gemini分组", m.groups)
            self.assertEqual(m.get_group_color("Gemini分组"), "#0891B2")
            self.assertEqual(DEFAULT_GEMINI_URL, "https://gemini.google.com/app")

            p1 = m.add_profile({
                "id": "pg1",
                "display_name": "Gem1",
                "email": "gem1@example.com",
                "groups": ["Gemini分组"],
            })
            p2 = m.add_profile({
                "id": "pg2",
                "display_name": "Gem2",
                "email": "gem2@example.com",
                "groups": ["Gemini分组"],
            })
            self.assertTrue(m.is_gemini_available(p1))
            self.assertTrue(m.is_gemini_available(p2))

            # 审核拦截不冷却账号
            m.record_gemini_moderation_blocked(p1, reason="政策拦截")
            self.assertTrue(m.is_gemini_available(m.get_profile("pg1")))

            # 额度冷却
            m.mark_gemini_cooldown(p1, reason="达到今日视频上限")
            self.assertFalse(m.is_gemini_available(m.get_profile("pg1")))
            self.assertTrue(m.is_gemini_cooling(m.get_profile("pg1")))

            kept, skipped = m.filter_and_order_gemini_profiles_for_wave([m.get_profile("pg1"), m.get_profile("pg2")])
            self.assertEqual([p["id"] for p in kept], ["pg2"])
            self.assertEqual([p["id"] for p in skipped], ["pg1"])

            # 今日统计包含 gemini
            summary1 = m.get_today_quota_summary(p1)
            self.assertIn("gemini", summary1)
            self.assertEqual(summary1["gemini"]["state"], "cooldown")
            summary2 = m.get_today_quota_summary(p2)
            self.assertEqual(summary2["gemini"]["state"], "available")

            # 清除冷却
            m.clear_gemini_cooldown(p1)
            self.assertTrue(m.is_gemini_available(m.get_profile("pg1")))

            # 未登录标记与清理
            m.record_gemini_not_logged_in(p2, reason="需要登录")
            self.assertFalse(m.is_gemini_available(m.get_profile("pg2")))
            m.clear_today_daily_records(platform="gemini")
            self.assertTrue(m.is_gemini_available(m.get_profile("pg2")))

            # 删除内置分组后重加载不强制复活
            self.assertTrue(m.remove_group("Gemini分组"))
            m2 = BrowserManagerModel(tmp)
            self.assertNotIn("Gemini分组", m2.groups)

    def test_config_resegment_range_and_hosted_engine_gemini(self):
        with tempfile.TemporaryDirectory() as tmp:
            cm = ConfigManager(tmp)
            self.assertEqual(cm.resegment_min_sec, 8)
            self.assertEqual(cm.resegment_max_sec, 10)

            cm.resegment_min_sec = 4
            cm.resegment_max_sec = 7
            cm.hosted_engine = "gemini"
            cm.save()

            cm2 = ConfigManager(tmp)
            self.assertEqual(cm2.resegment_min_sec, 4)
            self.assertEqual(cm2.resegment_max_sec, 7)
            self.assertEqual(cm2.hosted_engine, "gemini")

            # 自动夹紧与交换顺序
            cfg_path = Path(tmp) / ConfigManager.CONFIG_FILE_NAME
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            raw["resegment_min_sec"] = 18
            raw["resegment_max_sec"] = 2
            cfg_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            cm3 = ConfigManager(tmp)
            self.assertEqual(cm3.resegment_min_sec, 3)
            self.assertEqual(cm3.resegment_max_sec, 15)


class TestCustomDurationResegment(unittest.TestCase):
    def test_resegment_8_10_custom_4_7_forced_slash_and_short_tail(self):
        # 构造一段西语文本 + /// 强制分段 + 末尾很短的尾巴
        block1 = (
            "Hoy queremos compartir contigo una palabra de esperanza y paz que fortalece el corazon. "
            "Cuando las pruebas parecen demasiado grandes, recuerda que nunca caminas solo en este camino. "
            "Cada nuevo amanecer trae una nueva oportunidad para levantarte con fe y con alegria renovada. "
            "Respira profundo y confia en que todo va a salir bien."
        )
        block2 = "Amen."
        text = f"{block1} /// {block2}"

        segs_8_10 = TextProcessor.segment_text_by_duration_range(text, 8, 10)
        self.assertGreaterEqual(len(segs_8_10), 2)
        self.assertEqual(segs_8_10[-1]["text"].strip(), "Amen")
        # 非末段不被末尾短句强行拉平缩水
        self.assertGreaterEqual(segs_8_10[0]["length"], 90)

        # 自定义 4-7 秒切得更细
        segs_4_7 = TextProcessor.segment_text_by_duration_range(block1, 4, 7)
        segs_8_10_b1 = TextProcessor.segment_text_by_duration_range(block1, 8, 10)
        self.assertGreater(len(segs_4_7), len(segs_8_10_b1))

        # 确认原智能切分函数未受破坏且仍可正常工作
        orig_segs = TextProcessor.segment_spanish_text(block1)
        self.assertTrue(len(orig_segs) >= 1)

    def test_project_detail_resegment_controls_persist(self):
        _ensure_app()
        with tempfile.TemporaryDirectory() as tmp:
            cm = ConfigManager(tmp)
            dw = ProjectDetailWidget()
            try:
                dw.set_config_manager(cm)
                self.assertEqual(dw.spin_reseg_min.value(), 8)
                self.assertEqual(dw.spin_reseg_max.value(), 10)
                self.assertIn("重新分段", dw.btn_resegment.text())
                dw.spin_reseg_min.setValue(4)
                dw.spin_reseg_max.setValue(7)
                self.assertEqual(cm.resegment_min_sec, 4)
                self.assertEqual(cm.resegment_max_sec, 7)
            finally:
                dw.deleteLater()


class TestHostedGeminiEngineAndPluginServer(unittest.TestCase):
    def setUp(self):
        self.app = _ensure_app()
        self._tmp = tempfile.TemporaryDirectory()
        self.ws_dir = self._tmp.name
        self.bm_model = BrowserManagerModel(self.ws_dir)
        self.p1 = self.bm_model.add_profile({
            "id": "pg_h1",
            "display_name": "GemH1",
            "email": "gemh1@example.com",
            "groups": ["Gemini分组"],
        })
        self.p2 = self.bm_model.add_profile({
            "id": "pg_h2",
            "display_name": "GemH2",
            "email": "gemh2@example.com",
            "groups": ["Gemini分组"],
        })
        self.gem_c1 = {
            "client_id": "FC-G1@gemini",
            "instance_id": "FC-G1",
            "profile_id": "pg_h1",
            "email": "gemh1@example.com",
            "platform": "gemini",
            "url": DEFAULT_GEMINI_URL,
            "logged_in": True,
            "music_busy": False,
            "video_busy": False,
            "gemini_cooldown": False,
        }
        self.gem_c2 = {
            "client_id": "FC-G2@gemini",
            "instance_id": "FC-G2",
            "profile_id": "pg_h2",
            "email": "gemh2@example.com",
            "platform": "gemini",
            "url": DEFAULT_GEMINI_URL,
            "logged_in": True,
            "music_busy": True,  # 配乐忙碌中 -> 视频不可分配
            "video_busy": False,
            "gemini_cooldown": False,
        }
        self.flow_c = {
            "client_id": "FC-F1",
            "instance_id": "FC-F1",
            "platform": "flow",
            "url": "https://flow.google.com/project/x",
        }
        self.ps = _FakePluginServer([self.flow_c, self.gem_c1, self.gem_c2])
        self.mw = _FakeMainWindow(self.ws_dir, self.bm_model)
        self.widget = HostedModeWidget(self.ps, self.mw)

    def tearDown(self):
        self.widget.deleteLater()
        self._tmp.cleanup()

    def test_gemini_client_isolation_availability_and_allocation(self):
        self.widget.combo_hosted_engine.setCurrentIndex(self.widget.combo_hosted_engine.findData("gemini"))
        self.assertEqual({c["client_id"] for c in self.widget._clients()}, {"FC-G1@gemini", "FC-G2@gemini"})

        ok1, _ = self.widget._is_gemini_client_available(self.gem_c1)
        ok2, reason2 = self.widget._is_gemini_client_available(self.gem_c2)
        self.assertTrue(ok1)
        self.assertFalse(ok2)
        self.assertIn("音乐", reason2)

        raw_batches = [{
            "project_path": self.ws_dir,
            "project_label": "测试项目",
            "short": "P1",
            "tasks": [{"task_id": "t0", "prompt": "hola", "download_path": str(Path(self.ws_dir) / "v0.mp4")}],
            "seg_indices": [0],
            "images": [],
            "points": 10,
        }]
        self.widget._allocate_gemini_batches(raw_batches, [self.gem_c1])
        self.assertEqual(len(self.widget.batches), 1)
        b = self.widget.batches[0]
        self.assertEqual(b["engine"], "gemini")
        self.assertEqual(b["upload_state"], "成功")
        self.assertEqual(b["points"], 0)

    def test_gemini_batch_finished_success_moderation_quota_and_not_logged_in(self):
        self.widget.combo_hosted_engine.setCurrentIndex(self.widget.combo_hosted_engine.findData("gemini"))
        self.gem_c2["music_busy"] = False
        dp = str(Path(self.ws_dir) / "v0.mp4")

        def make_batch(bid, cid):
            b = {
                "id": bid,
                "short": f"Gem-{bid}",
                "project_path": self.ws_dir,
                "project_label": "测试",
                "batch_no": 1,
                "tasks": [{"task_id": "t0", "prompt": "hi", "download_path": dp}],
                "seg_indices": [0],
                "images": [],
                "points": 0,
                "engine": "gemini",
                "cid": cid,
                "email": "gemh1@example.com",
                "iid": "FC-G1",
                "who": "GemH1",
                "upload_state": "成功",
                "upload_failed": {},
                "run_state": "已发送",
                "ok": 0,
                "fail": 0,
                "done_paths": set(),
                "fail_msgs": {},
            }
            self.widget.batches = [b]
            self.widget.plan = {
                cid: {"cid": cid, "email": "gemh1@example.com", "iid": "FC-G1", "who": "GemH1", "engine": "gemini", "batch_ids": [bid]}
            }
            return b

        # 1) 成功直存
        b_ok = make_batch("ok1", "FC-G1@gemini")
        self.widget._handle_gemini_hosted_batch_finished(b_ok, {
            "results": [{"status": "success", "direct_saved": True, "download_path": dp}]
        })
        self.assertEqual(b_ok["run_state"], "完成")
        self.assertEqual(b_ok["ok"], 1)

        # 2) 审核拦截 -> 不冷却账号
        b_mod = make_batch("mod1", "FC-G1@gemini")
        self.widget._handle_gemini_hosted_batch_finished(b_mod, {
            "results": [{"status": "failed", "error_code": "MODERATION_BLOCKED", "moderation_blocked": True, "message": "违反内容政策", "download_path": dp}]
        })
        self.assertEqual(b_mod["run_state"], "审核拦截")
        self.assertTrue(self.bm_model.is_gemini_available(self.bm_model.get_profile("pg_h1")))

        # 3) 额度耗尽 -> 标记冷却
        b_q = make_batch("q1", "FC-G1@gemini")
        self.widget._handle_gemini_hosted_batch_finished(b_q, {
            "quota_exhausted": True,
            "error_code": "QUOTA_EXHAUSTED",
            "message": "今日上限已满",
            "results": [{"status": "failed", "error_code": "QUOTA_EXHAUSTED", "quota_exhausted": True, "message": "今日上限已满", "download_path": dp}],
        })
        self.assertFalse(self.bm_model.is_gemini_available(self.bm_model.get_profile("pg_h1")))

        # 4) 未登录 -> 标记未登录
        b_nl = make_batch("nl1", "FC-G2@gemini")
        self.widget._handle_gemini_hosted_batch_finished(b_nl, {
            "error_code": "NOT_LOGGED_IN",
            "logged_in": False,
            "login_reason": "请先登录 Gemini",
            "results": [{"status": "failed", "error_code": "NOT_LOGGED_IN", "logged_in": False, "message": "请先登录 Gemini", "download_path": dp}],
        })
        self.assertEqual(b_nl["run_state"], "未登录跳过")

    def test_plugin_server_whitelist_and_gemini_state_sync(self):
        self.assertTrue(PluginServer._is_allowed_flow_video_url("https://gemini.google.com/media/1.mp4"))
        self.assertTrue(PluginServer._is_allowed_flow_video_url("https://lh3.googleusercontent.com/abc.mp4"))
        ps = PluginServer(port=0)
        sock = _FakeSocket()
        ps.clients[sock] = {"client_id": "tmp", "name": "tmp", "remaining_points": 0, "status": "idle"}
        ps.on_message_received(
            sock,
            json.dumps({
                "type": "online",
                "client_id": "gem_tab_1",
                "instance_id": "FC-GM9",
                "platform": "gemini",
                "url": DEFAULT_GEMINI_URL,
                "gemini_cooldown": True,
                "gemini_cooldown_until": 1999999999,
                "gemini_cooldown_reason": "限额",
                "music_busy": True,
                "video_busy": False,
            }),
        )
        info = ps.clients[sock]
        self.assertEqual(info["platform"], "gemini")
        self.assertEqual(info["client_id"], "FC-GM9@gemini")
        self.assertTrue(info["gemini_cooldown"])
        self.assertEqual(info["gemini_cooldown_reason"], "限额")
        self.assertTrue(info["music_busy"])
        self.assertFalse(info["video_busy"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
