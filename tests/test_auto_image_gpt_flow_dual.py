# -*- coding: utf-8 -*-
"""
v2.1.47 全自动生图（GPT 反馈额度 + 24h 冷却 + Google Flow 图片模式 + 先 GPT 后 Flow 双引擎）端到端测试。
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image
from PyQt6.QtWidgets import QApplication

from models.browser_manager_model import BrowserManagerModel
from models.config_manager import ConfigManager
from models.gpt_image_model import (
    ACCOUNT_COOLDOWN_HOURS,
    GPT_STAGE_ASSETS,
    GptImageModel,
    QUOTA_DEFAULT_COOLDOWN_HOURS,
)
from services.plugin_server import PluginServer
from version import __version__ as APP_VERSION
from views.browser_manager_tab import BrowserManagerTabWidget
from views.gpt_image_tab import GptImageTabWidget, GptRunSettingsDialog
from views.table_delegates import QuotaPillsDelegate
from views.unified_settings_dialog import UnifiedSettingsDialog


def _make_png_data_url(rgb=(40, 120, 220), size=(32, 32)) -> str:
    buf = io.BytesIO()
    Image.new("RGB", size, rgb).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _pump(app: QApplication, steps: int = 8):
    for _ in range(steps):
        app.processEvents()
        time.sleep(0.01)


class _DummySock:
    def __init__(self):
        self.sent: list[dict] = []

    def sendTextMessage(self, text: str):
        self.sent.append(json.loads(text))

    def peerAddress(self):
        class _Addr:
            def toString(self):
                return "127.0.0.1"
        return _Addr()


def test_1_feedback_driven_gpt_quota_and_24h_fallback(app: QApplication):
    """默认按 ChatGPT 实时反馈检测额度：不死记 3 次上限；收到额度反馈时记录解锁时间，无时间则默认冷却 24 小时。"""
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "cfg")
        bm = BrowserManagerModel(cm.workspace_dir)
        p1 = bm.add_profile({
            "exe_path": r"C:\Fake\chrome.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Profile 1",
            "display_name": "GPT号1",
            "instance_id": "FC-FB01",
            "email": "fb1@test.com",
            "groups": ["GPT分组"],
        })
        p2 = bm.add_profile({
            "exe_path": r"C:\Fake\chrome.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Profile 2",
            "display_name": "GPT号2",
            "instance_id": "FC-FB02",
            "email": "fb2@test.com",
            "groups": ["GPT分组"],
        })
        ps = PluginServer(port=0)
        s1, s2 = _DummySock(), _DummySock()
        ps.clients = {
            s1: {"client_id": "FC-FB01@gpt", "instance_id": "FC-FB01", "email": "fb1@test.com", "platform": "chatgpt", "url": "https://chatgpt.com/", "status": "idle"},
            s2: {"client_id": "FC-FB02@gpt", "instance_id": "FC-FB02", "email": "fb2@test.com", "platform": "chatgpt", "url": "https://chatgpt.com/", "status": "idle"},
        }
        mw = type("_MW", (), {"workspace_dir": str(cm.workspace_dir), "browser_manager_model": bm})()
        bm_tab = BrowserManagerTabWidget(bm, ps, mw)
        tab = GptImageTabWidget(ps, cm, mw)
        mw.browser_manager_tab = bm_tab
        mw.gpt_image_tab = tab

        try:
            # 1) 默认处于 feedback 模式
            assert tab.model.settings["gpt_quota_mode"] == "feedback"
            assert tab._is_feedback_quota_mode() is True
            assert bm_tab._current_gpt_daily_limit() == 0

            # 2) 已刷 5 次（超过旧版 3 次上限）依然保持可用！
            today_s = bm.today_str()
            for _ in range(5):
                tab.model.record_account_success(["FC-FB01", "fb1@test.com", f"profile:{p1['id']}"], date_str=today_s)
            bm.record_gpt_used_today(p1, used_count=5, limit=3, date_str=today_s)

            assert tab._is_profile_eligible_today(p1, 3) == (True, "")
            ok_c, _an_c = tab._eligible_online_clients(platform="chatgpt")
            assert len(ok_c) == 2, f"Expected both accounts eligible in feedback mode, got {len(ok_c)}"
            assert tab._remaining_today_quota_for_client(ps.clients[s1], 3, platform="chatgpt") >= 3

            q_bm = bm.get_today_gpt_quota(p1, default_limit=0, date_str=today_s)
            assert q_bm["state"] == "available" and q_bm["used"] == 5 and q_bm["feedback_mode"] is True
            pills = QuotaPillsDelegate._build_pill_specs(bm.get_today_quota_summary(p1, gpt_limit=0, date_str=today_s))
            assert pills[2]["text"] == "G 已5", f"Expected feedback pill 'G 已5', got {pills[2]}"

            clean_p, sk_cd, sk_q, _pro, _norm = tab._collect_eligible_wave_profiles("GPT分组", False, max_per_acc=3, platform="chatgpt")
            assert len(clean_p) == 2 and sk_q == 0

            # 3) 收到 ChatGPT 额度不足反馈且无具体解锁时间 -> 自动按当前时间 + 24 小时冷却！
            now_before = time.time()
            tab._on_hosted_event({
                "client_id": "FC-FB01@gpt",
                "type": "gpt_account_anomaly",
                "message": {
                    "instance_id": "FC-FB01",
                    "email": "fb1@test.com",
                    "reason": "quota_exceeded",
                    "message": "当前账号额度不够用，请升级到 Plus",
                    "hard_stop": True,
                },
            })
            anom1 = tab.model.get_today_anomaly("FC-FB01")
            assert anom1 is not None
            assert anom1["cooldown_hours"] == QUOTA_DEFAULT_COOLDOWN_HOURS == 24.0
            assert "额度不够用" in anom1["reason"]
            q_cd1 = bm.get_today_gpt_quota(p1, default_limit=0)
            assert q_cd1["state"] == "cooldown"
            assert abs((q_cd1["cooldown_until"] - now_before) - 24 * 3600) < 30.0
            assert "额度不够用" in q_cd1["cooldown_reason"]
            assert tab._is_profile_eligible_today(p1, 3) == (False, "cooldown")

            # 4) 收到 ChatGPT 额度反馈带具体解锁时间 -> 按精确解锁时间冷却！
            exact_until = time.time() + 6.5 * 3600
            tab._on_hosted_event({
                "client_id": "FC-FB02@gpt",
                "type": "gpt_account_anomaly",
                "message": {
                    "instance_id": "FC-FB02",
                    "email": "fb2@test.com",
                    "reason": "quota_exceeded",
                    "message": "16:30 前还可生成 0 张图像",
                    "reset_time": "16:30",
                    "cooldown_until": exact_until,
                    "hard_stop": True,
                },
            })
            anom2 = tab.model.get_today_anomaly("FC-FB02")
            assert anom2 is not None and 6.3 <= anom2["cooldown_hours"] <= 6.7
            q_cd2 = bm.get_today_gpt_quota(p2, default_limit=0)
            assert q_cd2["state"] == "cooldown" and abs(q_cd2["cooldown_until"] - exact_until) < 120.0

            # 5) 非额度异常（如断线）仍沿用 18 小时通用冷却
            rec_disc = tab._mark_client_cooldown("FC-DISC@gpt", "disconnected", "断线", extra_iid="FC-DISC")
            assert rec_disc is not None and rec_disc["cooldown_hours"] == ACCOUNT_COOLDOWN_HOURS == 18.0
        finally:
            tab.cleanup()
            tab.close()
            bm_tab.cleanup()
            bm_tab.close()
            ps.stop()

    print("PASS - Test 1: Feedback-driven GPT quota (no fixed 3 cap) & 24h fallback / exact reset cooldown")


def test_2_rename_auto_image_ui_and_compact_width(app: QApplication):
    """验证更名为「全自动生图」、三引擎切换、Flow 分组联动，以及所有引擎模式下最小宽度 <= 1050px。"""
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "cfg")
        bm = BrowserManagerModel(cm.workspace_dir)
        bm.add_group("GPT分组")
        bm.add_group("Flow分组")
        ps = PluginServer(port=0)
        mw = type("_MW", (), {"workspace_dir": str(cm.workspace_dir), "browser_manager_model": bm})()
        bm_tab = BrowserManagerTabWidget(bm, ps, mw)
        tab = GptImageTabWidget(ps, cm, mw)
        mw.browser_manager_tab = bm_tab
        mw.gpt_image_tab = tab

        try:
            # 1) 验证源码导航与页签名称已统一更名为「全自动生图」
            mw_src = (ROOT / "views" / "main_window.py").read_text(encoding="utf-8")
            assert '("gpt_image", "🎨 全自动生图", _make_gpt_image)' in mw_src
            assert '"全自动生图", "image_spark", tab_key="gpt_image"' in mw_src

            # 2) 引擎选项与紧凑宽度校验（三种引擎下均必须 <= 1050px！）
            engine_vals = [tab.combo_image_engine.itemData(i) for i in range(tab.combo_image_engine.count())]
            assert engine_vals == ["gpt", "flow", "gpt_then_flow"], f"Unexpected engines: {engine_vals}"

            for eng in ("gpt", "flow", "gpt_then_flow"):
                idx = tab.combo_image_engine.findData(eng)
                tab.combo_image_engine.setCurrentIndex(idx)
                app.processEvents()
                assert tab.combo_flow_browser_group.isHidden() == (eng != "gpt_then_flow")
                min_w = tab.minimumSizeHint().width()
                assert min_w <= 1050, f"Engine={eng} exceeded 1050px compact width: {min_w}px"

            # 3) 独立设置弹窗与统一设置中心均包含「全自动生图」标题、反馈额度勾选框、Flow 图片模型设置
            sdlg = GptRunSettingsDialog(tab.model.settings, browser_groups=bm.groups)
            try:
                assert "全自动生图" in sdlg.windowTitle()
                assert sdlg.chk_feedback_quota.isChecked() is True
                assert sdlg.spin_max_per_acc.isEnabled() is False
                sdlg.combo_flow_img_model.setCurrentIndex(sdlg.combo_flow_img_model.findData("nano_banana_2_1"))
                sdlg.combo_flow_img_res.setCurrentText("1K")
                sdlg.combo_flow_img_thinking.setCurrentText("高")
                vals = sdlg.values()
                assert vals["gpt_quota_mode"] == "feedback"
                assert vals["flow_image_model"] == "nano_banana_2_1"
                assert vals["flow_image_resolution"] == "1K"
                assert vals["flow_image_thinking"] == "高"
            finally:
                sdlg.close()

            mw.config_manager = cm
            us_dlg = UnifiedSettingsDialog(mw, initial_tab=2)
            try:
                assert "全自动生图" in us_dlg.tabs.tabText(2)
                assert us_dlg.chk_gpt_feedback_quota.isChecked() is True
                assert us_dlg.cmb_flow_img_model.count() == 3
            finally:
                us_dlg.close()
        finally:
            tab.cleanup()
            tab.close()
            bm_tab.cleanup()
            bm_tab.close()
            ps.stop()

    print("PASS - Test 2: Rename to 全自动生图, 3 engine controls & compact <=1050px width")


def test_3_flow_image_engine_e2e_and_isolation(app: QApplication):
    """验证 Flow 图片模式：0 点数可用、与 GPT 冷却隔离、自动排除 Vids、派发 Flow 参数、成图落盘与 ACK 不计入 GPT 次数。"""
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "cfg")
        bm = BrowserManagerModel(cm.workspace_dir)
        p_shared = bm.add_profile({
            "exe_path": r"C:\Fake\chrome.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Profile Shared",
            "display_name": "共享分身1",
            "instance_id": "FC-FL01",
            "email": "fl1@test.com",
            "groups": ["GPT分组", "Flow分组"],
        })
        # 该账号 Flow 视频积分=0 且 GPT 已冷却，但 Flow 图片模式（0 点数）仍必须完全可用！
        bm.record_flow_points(p_shared, 0)
        bm.record_gpt_cooldown(p_shared, time.time() + 24 * 3600, reason="ChatGPT 今日额度已满")

        ps = PluginServer(port=0)
        s_flow = _DummySock()
        s_vids = _DummySock()
        ps.clients = {
            s_flow: {"client_id": "FC-FL01@flow", "instance_id": "FC-FL01", "email": "fl1@test.com", "platform": "flow", "url": "https://flow.google.com/project/p1", "status": "idle"},
            s_vids: {"client_id": "FC-VD01@vids", "instance_id": "FC-VD01", "email": "vd1@test.com", "platform": "vids", "url": "https://docs.google.com/videos/d/xyz/edit", "status": "idle"},
        }
        mw = type("_MW", (), {"workspace_dir": str(cm.workspace_dir), "browser_manager_model": bm})()
        bm_tab = BrowserManagerTabWidget(bm, ps, mw)
        tab = GptImageTabWidget(ps, cm, mw)
        mw.browser_manager_tab = bm_tab
        mw.gpt_image_tab = tab

        try:
            tab.model.set_output_dir(d / "auto_out")
            tab.model.mark_account_anomaly(["FC-FL01", f"profile:{p_shared['id']}"], "quota_exceeded", "GPT 冷却")

            # 1) GPT 冷却不影响 Flow 生图资格，且 Flow 在线客户端严格排除 Vids！
            assert tab._is_profile_eligible_today(p_shared, platform="chatgpt") == (False, "cooldown")
            assert tab._is_profile_eligible_today(p_shared, platform="flow") == (True, "")
            flow_clients = tab._online_clients_for_platform("flow")
            assert [c["client_id"] for c in flow_clients] == ["FC-FL01@flow"]

            # 2) 切换至 Flow 引擎并派发任务
            tab.model.update_settings(
                image_engine="flow",
                flow_browser_group="Flow分组",
                flow_image_model="nano_banana_3",
                flow_image_resolution="2K",
                flow_image_thinking="高",
                stagger_sec=0.0,
            )
            tab._load_settings_to_ui()
            tasks = tab.model.add_tasks([
                {"name": "Hero_01", "prompt": "cinematic sunlit courtyard", "size": "9:16"},
            ])
            tid = tasks[0]["id"]
            dispatched = tab.on_start_run(silent=True)
            assert dispatched == 1
            if tab._prep_worker:
                tab._prep_worker.wait(5000)
            _pump(app, 10)

            exec_msgs = [m for m in s_flow.sent if m.get("type") == "execute_gpt_tasks"]
            assert len(exec_msgs) == 1
            assert len([m for m in s_vids.sent if m.get("type") == "execute_gpt_tasks"]) == 0
            cfg_sent = exec_msgs[0]["settings"]
            assert cfg_sent["platform"] == "flow"
            assert cfg_sent["flow_image_model"] == "nano_banana_3"
            assert cfg_sent["flow_image_resolution"] == "2K"
            assert cfg_sent["flow_image_thinking"] == "高"
            bid = exec_msgs[0]["batch_id"]

            # 3) 回传 Flow 成图：正常落盘 + 返回 ACK + 不误增 ChatGPT 今日次数
            s_flow.sent.clear()
            tab._on_hosted_event({
                "client_id": "FC-FL01@flow",
                "type": "gpt_task_result",
                "message": {
                    "platform": "flow",
                    "request_id": "req_fl_1",
                    "batch_id": bid,
                    "task_id": tid,
                    "images": [{"data_url": _make_png_data_url((12, 180, 95)), "ext": "png"}],
                },
            })
            tab._on_hosted_event({
                "client_id": "FC-FL01@flow",
                "type": "gpt_batch_finished",
                "message": {"platform": "flow", "batch_id": bid, "done_count": 1, "fail_count": 0},
            })
            _pump(app, 6)

            t_done = tab.model.get_task(tid)
            assert t_done["status"] == "success" and len(t_done["saved_files"]) == 1
            assert Path(t_done["saved_files"][0]).is_file()
            assert tab.model.get_account_today_count("FC-FL01") == 0, "Flow image must not burn GPT usage count!"
            ack_msgs = [m for m in s_flow.sent if m.get("action") == "gpt_task_result_ack"]
            assert len(ack_msgs) == 1 and ack_msgs[0]["params"]["ok"] is True

            # 4) Flow 生图触发限额冷却只隔离 Flow 生图，不覆盖 GPT 冷却原因
            tab._mark_client_cooldown("FC-FL01@flow", "quota_exceeded", "Flow 生图频率限制", platform="flow")
            assert tab._is_profile_eligible_today(p_shared, platform="flow") == (False, "cooldown")
            assert "Flow" not in str(bm.get_today_gpt_quota(p_shared, default_limit=0).get("cooldown_reason") or "")
        finally:
            tab.cleanup()
            tab.close()
            bm_tab.cleanup()
            bm_tab.close()
            ps.stop()

    print("PASS - Test 3: Flow Image Engine E2E (0-credit, Vids filter, ACK save, cooldown isolation)")


def test_4_dual_engine_gpt_then_flow_transition_and_stop(app: QApplication):
    """验证双引擎「先 GPT 后 Flow」：GPT 耗尽后自动接力 Flow（手动模式 + 分批波次模式），且手动停止能取消接力。"""
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "cfg")
        bm = BrowserManagerModel(cm.workspace_dir)
        p_gpt = bm.add_profile({
            "exe_path": r"C:\Fake\chrome.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Profile GPT",
            "display_name": "GPT号",
            "instance_id": "FC-DG01",
            "email": "dg1@test.com",
            "groups": ["GPT分组"],
        })
        p_flow = bm.add_profile({
            "exe_path": r"C:\Fake\chrome.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Profile Flow",
            "display_name": "Flow号",
            "instance_id": "FC-DF01",
            "email": "df1@test.com",
            "groups": ["Flow分组"],
        })
        ps = PluginServer(port=0)
        s_gpt, s_flow = _DummySock(), _DummySock()
        ps.clients = {
            s_gpt: {"client_id": "FC-DG01@gpt", "instance_id": "FC-DG01", "email": "dg1@test.com", "platform": "chatgpt", "url": "https://chatgpt.com/", "status": "idle"},
            s_flow: {"client_id": "FC-DF01@flow", "instance_id": "FC-DF01", "email": "df1@test.com", "platform": "flow", "url": "https://flow.google.com/project/p2", "status": "idle"},
        }
        mw = type("_MW", (), {"workspace_dir": str(cm.workspace_dir), "browser_manager_model": bm})()
        bm_tab = BrowserManagerTabWidget(bm, ps, mw)
        tab = GptImageTabWidget(ps, cm, mw)
        mw.browser_manager_tab = bm_tab
        mw.gpt_image_tab = tab

        try:
            tab.model.set_output_dir(d / "dual_out")
            tab.model.update_settings(
                image_engine="gpt_then_flow",
                browser_group="GPT分组",
                flow_browser_group="Flow分组",
                stagger_sec=0.0,
            )
            tab._load_settings_to_ui()
            t_list = tab.model.add_tasks([
                {"name": "Dual_01", "prompt": "scene one", "size": "9:16"},
                {"name": "Dual_02", "prompt": "scene two", "size": "9:16"},
            ])
            t1, t2 = t_list[0]["id"], t_list[1]["id"]

            # Case A: 手动模式先跑 GPT，完成第 1 条后 GPT 触发额度冷却 -> 自动接力 Flow 完成第 2 条！
            assert tab.on_start_run(silent=True) == 1
            if tab._prep_worker:
                tab._prep_worker.wait(5000)
            _pump(app, 10)
            gpt_exec = [m for m in s_gpt.sent if m.get("type") == "execute_gpt_tasks"]
            assert len(gpt_exec) == 1
            bid_g = gpt_exec[0]["batch_id"]

            tab._on_hosted_event({
                "client_id": "FC-DG01@gpt",
                "type": "gpt_task_result",
                "message": {"batch_id": bid_g, "task_id": t1, "images": [{"data_url": _make_png_data_url((200, 50, 50))}]},
            })
            tab._on_hosted_event({
                "client_id": "FC-DG01@gpt",
                "type": "gpt_account_anomaly",
                "message": {"batch_id": bid_g, "instance_id": "FC-DG01", "reason": "quota_exceeded", "message": "额度不够用，请升级", "hard_stop": True},
            })
            tab._on_hosted_event({
                "client_id": "FC-DG01@gpt",
                "type": "gpt_batch_finished",
                "message": {"batch_id": bid_g, "done_count": 1, "fail_count": 0, "halted_by_anomaly": True},
            })

            # 等待 300ms QTimer 自动触发 Flow 接力！
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                app.processEvents()
                if any(m.get("type") == "execute_gpt_tasks" for m in s_flow.sent):
                    break
                if tab._prep_worker and tab._prep_worker.isRunning():
                    tab._prep_worker.wait(1000)
                time.sleep(0.02)

            flow_exec = [m for m in s_flow.sent if m.get("type") == "execute_gpt_tasks"]
            assert len(flow_exec) == 1, f"Expected automatic Flow handoff for t2, got {flow_exec}"
            assert flow_exec[0]["tasks"][0]["task_id"] == t2
            assert flow_exec[0]["settings"]["platform"] == "flow"

            bid_f = flow_exec[0]["batch_id"]
            tab._on_hosted_event({
                "client_id": "FC-DF01@flow",
                "type": "gpt_task_result",
                "message": {"platform": "flow", "batch_id": bid_f, "task_id": t2, "images": [{"data_url": _make_png_data_url((50, 50, 200))}]},
            })
            tab._on_hosted_event({
                "client_id": "FC-DF01@flow",
                "type": "gpt_batch_finished",
                "message": {"platform": "flow", "batch_id": bid_f, "done_count": 1, "fail_count": 0},
            })
            _pump(app, 6)
            assert tab.model.get_task(t1)["status"] == "success"
            assert tab.model.get_task(t2)["status"] == "success"

            # Case B: 分批波次模式 GPT 阶段结束后，若有剩余待生成任务，自动调起 Flow 波次！
            t3_list = tab.model.add_tasks([{"name": "Dual_03", "prompt": "scene three", "size": "16:9"}])
            wave_calls: list[tuple[list[dict], str]] = []
            orig_start_pass = tab._start_wave_pass

            def _fake_start_wave_pass(profs, *, pass_label="", platform=None):
                wave_calls.append((list(profs), str(platform or "")))
                return True

            tab._start_wave_pass = _fake_start_wave_pass
            tab._wave_active = True
            tab._wave_user_stopped = False
            tab._wave_cfg = {"group_name": "GPT分组", "only_checked": False, "wave_size": 2, "connect_timeout_sec": 60, "auto_close_wave": True}
            tab._wave_scope = "global_all"
            tab._wave_pending_followup_passes = 1  # GPT 阶段已无补跑
            tab._wave_retry_round = 0
            tab._wave_max_retry_rounds = 1
            tab._active_run_platform = "chatgpt"
            tab._dual_flow_started = False

            tab._on_wave_all_finished(True, "GPT wave done")
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not wave_calls:
                app.processEvents()
                time.sleep(0.02)
            assert len(wave_calls) == 1, f"Expected GPT->Flow wave handoff, got {wave_calls}"
            assert wave_calls[0][1] == "flow"
            assert [p["id"] for p in wave_calls[0][0]] == [p_flow["id"]]

            # Case C: stop_gpt_wave 必须阻断双引擎自动接力
            wave_calls.clear()
            tab._active_run_platform = "chatgpt"
            tab._dual_flow_started = False
            tab.stop_gpt_wave()
            tab._on_wave_all_finished(False, "user stopped")
            _pump(app, 15)
            assert len(wave_calls) == 0, "User stop must cancel GPT->Flow handoff!"
            tab._start_wave_pass = orig_start_pass
        finally:
            tab.cleanup()
            tab.close()
            bm_tab.cleanup()
            bm_tab.close()
            ps.stop()

    print("PASS - Test 4: Dual engine (先 GPT 后 Flow) manual & wave auto-handoff + stop cancellation")


def test_5_extension_contract_and_version():
    """验证扩展版本、background.js Flow 原图白名单、ui.js Flow 图片模式钩子。"""
    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == APP_VERSION, f"{manifest['version']} != {APP_VERSION}"

    bg_src = (ROOT / "extension" / "background.js").read_text(encoding="utf-8")
    assert 'h === "flow.google.com"' in bg_src
    assert 'h.endsWith(".googleusercontent.com")' in bg_src

    ui_src = (ROOT / "extension" / "injects" / "ui.js").read_text(encoding="utf-8")
    for token in (
        'action === "execute_gpt_tasks"',
        'action === "stop_gpt_tasks"',
        'action === "gpt_task_result_ack"',
        "async function runFlowImageBatch(",
        "async function _syncFlowImageSettings(",
        "async function _fetchFlowImageAsDataUrl(",
        "Nano Banana 3",
        "Nano Banana 2.1",
        "Nano Banana 2 Lite",
    ):
        assert token in ui_src, f"Missing expected Flow image token in ui.js: {token}"

    print("PASS - Test 5: Extension version & Flow Image JS contract")


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_feedback_driven_gpt_quota_and_24h_fallback(app)
    test_2_rename_auto_image_ui_and_compact_width(app)
    test_3_flow_image_engine_e2e_and_isolation(app)
    test_4_dual_engine_gpt_then_flow_transition_and_stop(app)
    test_5_extension_contract_and_version()
    print("\nALL 5 AUTO-IMAGE (GPT FEEDBACK + FLOW + DUAL ENGINE) TESTS PASSED!")
