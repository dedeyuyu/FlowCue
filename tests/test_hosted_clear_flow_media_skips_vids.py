# -*- coding: utf-8 -*-
"""
自动化测试：全局托管「清空所有浏览器 Flow 媒体」严禁清理 Google Vids 媒体。

覆盖：
1. 桌面端过滤逻辑（is_vids_client / is_flow_media_client / _flow_media_clients / _broadcast / on_clear_media_clicked）：
   - 排除 platform="vids"、mode="vids"、client_id 以 @vids / @vids#N 结尾、URL 为 docs.google.com/videos 的客户端；
   - 排除其他非 Flow 平台（PixVerse / ChatGPT / Dola / RunningHub / Gemini / Colab）；
   - 正常向真实 Flow 客户端（flow.google.com / labs.google / 无 URL 的旧版 Flow）发送 clear_media RPC；
   - 确认框、提示框、Tooltip 与日志均明确提示 Vids 媒体已跳过/受保护。
2. 当仅在线 Google Vids 客户端时，不发送任何 clear_media RPC，并弹出清晰提示且写入日志。
3. UploadMixin._on_rpc_response 正确处理带 skipped=True 的 clear_media_response 响应。
4. 单窗并发自动预清理逻辑（_enqueue_rolling_upload_for_cid / _pump_rolling_uploads）不为 Vids 客户端附加 clear_before_upload / _rolling_clear_before_run。
5. 浏览器插件端 extension/injects/ui.js：
   - clear_media RPC 处理与 clearFlowMedia() 均包含 isVidsPage() 优先跳过护栏且不触碰 DOM；
   - 通过 `node --check` 语法校验。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication, QMessageBox

from views.hosted.browser_ops_mixin import is_flow_media_client, is_vids_client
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
        self._req_seq = 0

    def is_running(self):
        return True

    def get_online_clients(self, platform=None):
        return list(self._clients)

    def send_rpc_action(self, client_id, action, params=None, request_id=None):
        self._req_seq += 1
        req_id = request_id or f"req_{self._req_seq}"
        self.rpc_calls.append((client_id, action, dict(params or {})))
        return req_id

    def cruise_activate_client(self, client_id):
        return True


class _FakeMainWindow:
    def __init__(self, ws_dir: str):
        self.workspace_dir = ws_dir
        self.browser_manager_model = None
        self.browser_manager_tab = None
        self.config_manager = None
        self.template_manager = None
        self.detail_widget = None
        self.list_projects = None

    def get_all_workspaces(self):
        return []


class TestHostedClearFlowMediaSkipsVids(unittest.TestCase):
    def setUp(self):
        self.app = _ensure_app()
        self._tmp = tempfile.TemporaryDirectory()
        self.ws_dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _make_widget(self, clients):
        srv = _FakePluginServer(clients)
        mw = _FakeMainWindow(self.ws_dir)
        hw = HostedModeWidget(srv, mw)
        logs: list[str] = []
        orig_log = hw._log

        def _capture_log(msg):
            logs.append(str(msg))
            orig_log(msg)

        hw._log = _capture_log
        return hw, srv, logs

    def test_predicates_identify_vids_and_flow_clients_accurately(self):
        vids_cases = [
            {"client_id": "FC-1@vids", "platform": "vids", "url": "https://docs.google.com/videos/d/abc/edit"},
            {"client_id": "FC-2@vids"},
            {"client_id": "FC-2@vids#2"},
            {"client_id": "FC-3", "platform": "vids"},
            {"client_id": "FC-4", "mode": "vids"},
            {"client_id": "FC-5", "platform": "flow", "url": "https://docs.google.com/videos/d/xyz/edit"},
            {"client_id": "FC-6", "platform": "flow", "current_url": "https://DOCS.GOOGLE.COM/VIDEOS/u/0/"},
        ]
        for c in vids_cases:
            with self.subTest(vids=c):
                self.assertTrue(is_vids_client(c))
                self.assertFalse(is_flow_media_client(c))

        other_non_flow = [
            {"client_id": "FC-PX@px", "platform": "pixverse", "url": "https://app.pixverse.ai/create"},
            {"client_id": "FC-GPT@gpt"},
            {"client_id": "FC-DOLA", "url": "https://www.dola.com/create"},
            {"client_id": "FC-RH", "platform": "runninghub"},
            {"client_id": "FC-GEM", "platform": "gemini"},
            {"client_id": ""},
            None,
        ]
        for c in other_non_flow:
            with self.subTest(other=c):
                self.assertFalse(is_vids_client(c))
                self.assertFalse(is_flow_media_client(c))

        flow_cases = [
            {"client_id": "FC-FLOW1", "platform": "flow", "url": "https://flow.google.com/project/p1"},
            {"client_id": "FC-FLOW2", "platform": "flow", "url": "https://labs.google/fx/tools/flow/project/p2"},
            {"client_id": "FC-FLOW1#2", "platform": "flow", "url": "https://labs.google/fx/tools/flow/project/p3"},
            {"client_id": "FC-LEGACY"},
            {"client_id": "alice@gmail.com (W#1024)", "url": "https://labs.google/fx/tools/flow/project/p4"},
        ]
        for c in flow_cases:
            with self.subTest(flow=c):
                self.assertFalse(is_vids_client(c))
                self.assertTrue(is_flow_media_client(c))

    def test_clear_media_filters_out_vids_and_targets_only_flow_clients(self):
        clients = [
            {"client_id": "FC-FLOW-1", "platform": "flow", "url": "https://flow.google.com/project/aaa"},
            {"client_id": "FC-FLOW-2", "platform": "flow", "url": "https://labs.google/fx/tools/flow/project/bbb"},
            {"client_id": "FC-VIDS-1@vids", "platform": "vids", "url": "https://docs.google.com/videos/d/v1/edit"},
            {"client_id": "FC-VIDS-2@vids#2"},
            {"client_id": "FC-VIDS-3", "platform": "vids"},
            {"client_id": "FC-VIDS-URL", "platform": "flow", "url": "https://docs.google.com/videos/d/v2/edit"},
            {"client_id": "FC-GPT-1@gpt", "platform": "chatgpt", "url": "https://chatgpt.com/"},
        ]
        hw, srv, logs = self._make_widget(clients)
        try:
            # 按钮和菜单提示文案应明确说明不含 Vids
            self.assertIn("Vids", hw.btn_clear_media.toolTip())
            menu = hw.btn_more_ops.menu()
            cm_actions = [a for a in menu.actions() if "Flow 媒体" in a.text()]
            self.assertEqual(len(cm_actions), 1)
            self.assertIn("Vids", cm_actions[0].text())
            self.assertIn("Vids", cm_actions[0].toolTip())

            warning_calls = []

            def _fake_warning(parent, title, text, *args, **kwargs):
                warning_calls.append((title, text))
                return QMessageBox.StandardButton.Yes

            with patch.object(QMessageBox, "warning", side_effect=_fake_warning), \
                 patch.object(QMessageBox, "information") as mock_info:
                hw.on_clear_media_clicked()
                mock_info.assert_not_called()

            self.assertEqual(len(warning_calls), 1)
            _, confirm_text = warning_calls[0]
            self.assertIn("2 个浏览器", confirm_text)
            self.assertIn("Vids", confirm_text)
            self.assertIn("4 个 Vids", confirm_text)

            clear_calls = [c for c in srv.rpc_calls if c[1] == "clear_media"]
            self.assertEqual([c[0] for c in clear_calls], ["FC-FLOW-1", "FC-FLOW-2"])
            self.assertTrue(any("已跳过 4 个 Google Vids" in line for line in logs), logs)

            # 直接调用 _broadcast("clear_media", ...)（即使未传 clients）也必须自动过滤 Vids
            srv.rpc_calls.clear()
            sent = hw._broadcast("clear_media", "清空 Flow 媒体")
            self.assertEqual(sent, 2)
            self.assertEqual([c[0] for c in srv.rpc_calls], ["FC-FLOW-1", "FC-FLOW-2"])

            # 取消确认框不应发送任何 clear_media RPC
            srv.rpc_calls.clear()
            with patch.object(QMessageBox, "warning", return_value=QMessageBox.StandardButton.No):
                hw.on_clear_media_clicked()
            self.assertEqual(srv.rpc_calls, [])
        finally:
            hw.cleanup()
            hw.close()

    def test_clear_media_when_only_vids_online_sends_nothing_and_shows_helpful_message(self):
        vids_only = [
            {"client_id": "FC-V1@vids", "platform": "vids", "url": "https://docs.google.com/videos/d/v1/edit"},
            {"client_id": "FC-V2", "platform": "flow", "url": "https://docs.google.com/videos/d/v2/edit"},
        ]
        hw, srv, logs = self._make_widget(vids_only)
        try:
            info_calls = []

            def _fake_info(parent, title, text, *args, **kwargs):
                info_calls.append((title, text))
                return QMessageBox.StandardButton.Ok

            with patch.object(QMessageBox, "information", side_effect=_fake_info), \
                 patch.object(QMessageBox, "warning") as mock_warn:
                hw.on_clear_media_clicked()
                mock_warn.assert_not_called()

            self.assertEqual(srv.rpc_calls, [])
            self.assertEqual(len(info_calls), 1)
            _, msg_text = info_calls[0]
            self.assertIn("Flow", msg_text)
            self.assertIn("2 个 Google Vids", msg_text)
            self.assertTrue(any("已跳过 2 个 Google Vids" in line for line in logs), logs)
        finally:
            hw.cleanup()
            hw.close()

    def test_upload_mixin_logs_skipped_clear_media_response_cleanly(self):
        clients = [
            {"client_id": "FC-V1@vids", "platform": "vids", "url": "https://docs.google.com/videos/d/v1/edit"},
            {"client_id": "FC-F1", "platform": "flow", "url": "https://flow.google.com/project/p1"},
        ]
        hw, _srv, logs = self._make_widget(clients)
        try:
            hw._on_rpc_response({
                "client_id": "FC-V1@vids",
                "message": {
                    "action": "clear_media_response",
                    "request_id": "req_skip_1",
                    "success": True,
                    "error": "",
                    "data": {
                        "success": True,
                        "skipped": True,
                        "platform": "vids",
                        "before": 0,
                        "after": 0,
                        "note": "Google Vids 页面，已跳过（不清理 Vids 媒体）",
                    },
                },
            })
            hw._on_rpc_response({
                "client_id": "FC-F1",
                "message": {
                    "action": "clear_media_response",
                    "request_id": "req_ok_1",
                    "success": True,
                    "error": "",
                    "data": {"success": True, "before": 6, "after": 0},
                },
            })
            self.assertTrue(any("🛡️ 已跳过清空:" in line and "Google Vids" in line for line in logs), logs)
            self.assertTrue(any("✅ 已清空 Flow 媒体:" in line and "6 → 0" in line for line in logs), logs)
        finally:
            hw.cleanup()
            hw.close()

    def test_rolling_auto_pre_clear_skips_vids_client(self):
        img = Path(self.ws_dir) / "frame.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
        vids_client = {
            "client_id": "FC-RV1@vids",
            "instance_id": "FC-RV1",
            "platform": "vids",
            "url": "https://docs.google.com/videos/d/rv1/edit",
        }
        hw, srv, _logs = self._make_widget([vids_client])
        try:
            hw.flow_wave_active = True
            hw._flow_rolling_mode = True
            hw._flow_wave_cfg = {"wave_size": 3}
            hw._clear_flow_rolling_state()
            batch = {
                "id": "P#B1",
                "short": "P-第1批",
                "tasks": [{"prompt": "p", "local_image_path": str(img)}],
                "images": [str(img)],
                "cid": "FC-RV1@vids",
                "upload_state": "未上传",
                "upload_failed": {},
                "run_state": "未开始",
            }
            hw.batches = [batch]
            hw.plan = {
                "FC-RV1@vids": {
                    "cid": "FC-RV1@vids",
                    "iid": "FC-RV1",
                    "email": "",
                    "batch_ids": ["P#B1"],
                    "platform": "vids",
                    "url": vids_client["url"],
                }
            }
            hw._enqueue_rolling_upload_for_cid("FC-RV1@vids", retry_only=False)
            up_calls = [c for c in srv.rpc_calls if c[1] == "upload_images"]
            self.assertEqual(len(up_calls), 1)
            self.assertNotIn("clear_before_upload", up_calls[0][2])
            self.assertFalse(hw.plan["FC-RV1@vids"].get("_rolling_clear_before_run"))
        finally:
            hw.cleanup()
            hw.close()

    def test_extension_ui_js_has_vids_guard_and_passes_node_check(self):
        ui_js = ROOT / "extension" / "injects" / "ui.js"
        self.assertTrue(ui_js.is_file(), f"Missing {ui_js}")

        # 1) Node 语法检查
        proc = subprocess.run(
            ["node", "--check", str(ui_js)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(proc.returncode, 0, f"node --check failed:\n{proc.stderr}\n{proc.stdout}")

        src = ui_js.read_text(encoding="utf-8")

        # 2) isVidsPage() 必须精确检测 docs.google.com + /videos
        m_vids = re.search(r"function\s+isVidsPage\s*\(\)\s*\{([^}]+)\}", src)
        self.assertIsNotNone(m_vids, "isVidsPage() not found in ui.js")
        self.assertIn("docs.google.com", m_vids.group(1))
        self.assertIn("/videos", m_vids.group(1))

        # 3) clear_media RPC handler 必须在调用 clearFlowMedia 前优先拦截 isVidsPage()
        cm_start = src.find('if (action === "clear_media")')
        self.assertGreater(cm_start, 0, 'clear_media handler not found in ui.js')
        cm_block = src[cm_start:cm_start + 1200]
        idx_guard = cm_block.find("if (isVidsPage())")
        idx_call = cm_block.find("await clearFlowMedia(")
        self.assertGreater(idx_guard, 0, "isVidsPage() guard missing in clear_media handler")
        self.assertGreater(idx_call, idx_guard, "isVidsPage() guard must precede clearFlowMedia() call")
        self.assertIn("skipped: true", cm_block[:idx_call])
        self.assertIn('platform: "vids"', cm_block[:idx_call])
        self.assertIn('action: "clear_media_response"', cm_block[:idx_call])

        # 4) clearFlowMedia() 自身入口也必须先拦截 isVidsPage()，防止任何其他调用方误清 Vids
        fn_start = src.find("async function clearFlowMedia(")
        self.assertGreater(fn_start, 0, "clearFlowMedia() not found in ui.js")
        fn_head = src[fn_start:fn_start + 800]
        self.assertIn("if (isVidsPage())", fn_head)
        self.assertIn("skipped: true", fn_head)
        self.assertNotIn("fireKey(", fn_head)


if __name__ == "__main__":
    unittest.main()
