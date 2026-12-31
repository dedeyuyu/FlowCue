# -*- coding: utf-8 -*-
"""
Headless PyQt6 verification suite for:
1. Global Hosted Mode one-click flip failed images (multi-workspace UnboundLocalError fix + path-dedup no double flip).
2. Global Hosted Mode 「一键关闭浏览器」 + 「关闭阈值」 + 「全选低于阈值的浏览器」 + top bar 「新增项目管理」 removed while right-click add preserved.
3. Global Hosted Mode 「⚡ 一键上传并开始」 (defaults: retries=1, mode=direct reupload; supports retries=0, flip_reupload, auto Step 3, stop cancellation).
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from PIL import Image
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

from views.close_confirm_dialog import CloseConfirmDialog
from views.hosted_mode_widget import HostedModeWidget


class _FakePluginServer(QObject):
    client_connected_signal = pyqtSignal(dict)
    client_updated_signal = pyqtSignal(dict)
    client_disconnected_signal = pyqtSignal(str)
    rpc_response_signal = pyqtSignal(dict)
    hosted_event_signal = pyqtSignal(dict)

    def __init__(self, clients):
        super().__init__()
        self._clients = list(clients)
        self._running = True
        self._seq = 0
        self.rpc_calls = []
        self.cruise_calls = []

    def is_running(self):
        return self._running

    def start(self):
        self._running = True
        return True

    def stop(self):
        self._running = False

    def get_online_clients(self):
        return list(self._clients)

    def get_client(self, cid):
        return next((c for c in self._clients if c.get("client_id") == cid), None)

    def send_rpc_action(self, client_id, action, params=None):
        self._seq += 1
        req_id = f"req_{self._seq}"
        self.rpc_calls.append((client_id, action, dict(params or {}), req_id))
        return req_id

    def cruise_activate_client(self, client_id):
        self.cruise_calls.append(client_id)
        return True, "ok"

    def set_instance_name(self, client_id, name):
        return f"rename_{client_id}"


class _FakePreviewLabel:
    def __init__(self):
        self.cleared = 0

    def clear(self):
        self.cleared += 1


class _FakeListWidget:
    def currentItem(self):
        return None


class _FakeDetailWidget:
    def __init__(self, project_path):
        self.project_path = project_path
        self.lbl_preview = _FakePreviewLabel()
        self.list_media = _FakeListWidget()
        self.refreshed = 0
        self.selection_refreshed = 0

    def refresh_media_list(self):
        self.refreshed += 1

    def on_media_selection_changed(self, cur, prev):
        self.selection_refreshed += 1


class _FakeWorkspace:
    def __init__(self, wid, name, project_path):
        self.workspace_id = wid
        self.workspace_name = name
        self.storage_manager = None
        self.detail_widget = _FakeDetailWidget(project_path)


class _FakeMainWindow:
    def __init__(self, workspace_dir: Path, workspaces=None):
        self.workspace_dir = str(workspace_dir)
        self.config_manager = None
        self.template_manager = None
        self.detail_widget = None
        self._workspaces = list(workspaces or [])

    def get_all_workspaces(self):
        return list(self._workspaces)

    def update_plugin_status_ui(self):
        pass


def _make_asymmetric_png(path: Path):
    """Left half red (255, 0, 0), right half blue (0, 0, 255)."""
    img = Image.new("RGB", (20, 10), (255, 0, 0))
    for x in range(10, 20):
        for y in range(10):
            img.putpixel((x, y), (0, 0, 255))
    img.save(path, format="PNG")


def _left_pixel(path: Path):
    with Image.open(path) as im:
        return im.convert("RGB").getpixel((2, 5))


def _make_client(cid, points=100, points_known=True, secondary=False):
    return {
        "client_id": cid,
        "instance_id": cid,
        "email": f"{cid.lower()}@example.com",
        "profile": "Profile 1",
        "points_known": points_known,
        "remaining_points": points,
        "secondary_tab": secondary,
        "bg_ok": True,
    }


def _make_batch(bid, cid, img_path, *, upload_state="未上传", upload_failed=None, run_state="未开始"):
    return {
        "id": bid,
        "project_label": "Proj-01",
        "project_path": "",
        "batch_no": 1,
        "short": f"Batch-{bid}",
        "seg_indices": [0],
        "points": 10,
        "tasks": [{"prompt": "hello", "local_image_path": str(img_path)}],
        "images": [str(img_path)],
        "cid": cid,
        "email": f"{cid.lower()}@example.com",
        "iid": cid,
        "upload_state": upload_state,
        "upload_failed": dict(upload_failed or {}),
        "run_state": run_state,
        "done_paths": set(),
        "ok": 0,
        "fail": 0,
        "fail_msgs": {},
    }


def _pump(app, ms=100):
    deadline = time.time() + ms / 1000.0
    while time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


def test_1_flip_failed_images_multi_workspace(app):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        img1 = tmp_path / "FC0001.png"
        _make_asymmetric_png(img1)
        assert _left_pixel(img1) == (255, 0, 0)

        ws1 = _FakeWorkspace("ws1", "项目管理1", tmp_path)
        ws2 = _FakeWorkspace("ws2", "项目管理2", tmp_path)
        mw = _FakeMainWindow(tmp_path, workspaces=[ws1, ws2])
        srv = _FakePluginServer([_make_client("FC-1"), _make_client("FC-2")])
        w = HostedModeWidget(srv, mw)
        try:
            slash_variant = str(img1).replace("\\", "/")
            w.batches = [
                _make_batch("b1", "FC-1", str(img1), upload_state="失败", upload_failed={str(img1): "超时"}),
                _make_batch("b2", "FC-2", slash_variant, upload_state="失败", upload_failed={slash_variant: "超时"}),
            ]
            w.plan = {
                "FC-1": {"cid": "FC-1", "iid": "FC-1", "email": "a@x", "points": 100, "batch_ids": ["b1"]},
                "FC-2": {"cid": "FC-2", "iid": "FC-2", "email": "b@x", "points": 100, "batch_ids": ["b2"]},
            }

            prompts = []
            with patch.object(QMessageBox, "question", side_effect=lambda *a, **kw: (prompts.append(a[1]), QMessageBox.StandardButton.No)[1]):
                w.flip_failed_upload_images()

            assert prompts == ["翻转完成"], f"Expected completion dialog, got {prompts}"
            # Image must be flipped EXACTLY ONCE (red -> blue), NOT double-flipped back to red!
            assert _left_pixel(img1) == (0, 0, 255), f"Expected flipped blue pixel, got {_left_pixel(img1)}"
            assert w.batches[0]["upload_failed"][str(img1)] == "已左右翻转（待重新上传）"
            assert w.batches[1]["upload_failed"][slash_variant] == "已左右翻转（待重新上传）"
            assert w.batches[0]["tasks"][0].get("image_data_url", "").startswith("data:image/png;base64,")
            assert w.batches[1]["tasks"][0].get("image_data_url", "").startswith("data:image/png;base64,")
            assert ws1.detail_widget.lbl_preview.cleared == 1
            assert ws2.detail_widget.lbl_preview.cleared == 1
            assert ws1.detail_widget.refreshed == 1
            assert ws2.detail_widget.refreshed == 1
            print("PASS - Test 1: hosted one-click flip works across multiple workspaces without double-flip")
        finally:
            w.deleteLater()
            _pump(app, 30)


def test_2_close_browsers_and_threshold_and_remove_add_btn(app):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        clients = [
            _make_client("FC-1", points=5, points_known=True),
            _make_client("FC-2", points=25, points_known=True),
            _make_client("FC-3", points=60, points_known=True),
            _make_client("FC-4", points=0, points_known=False),
        ]
        srv = _FakePluginServer(clients)
        mw = _FakeMainWindow(tmp_path)
        w = HostedModeWidget(srv, mw)
        try:
            assert w.btn_close_marked.text() == "🔴 一键关闭浏览器"
            assert hasattr(w, "spin_close_threshold")
            assert not hasattr(w, "spin_small")

            # 设置关闭阈值为 30 并持久化
            w.spin_close_threshold.setValue(30)
            w._flush_pending_settings()
            saved = json.loads((tmp_path / "hosted_mode.json").read_text(encoding="utf-8"))
            assert saved["close_threshold"] == 30

            # 批次积分列不再带 "(小)"
            dummy = tmp_path / "x.png"
            _make_asymmetric_png(dummy)
            w.batches = [_make_batch("b1", "FC-1", dummy)]
            w.plan = {"FC-1": {"cid": "FC-1", "iid": "FC-1", "email": "fc-1@example.com", "points": 5, "batch_ids": ["b1"]}}
            w.refresh_all()
            assert w.tbl_batches.item(0, 3).text() == "10"

            # 测试 CloseConfirmDialog 的「全选低于阈值的浏览器」与「排除已分配任务」
            captured = {}

            def _fake_exec(self_dlg):
                captured["title"] = self_dlg.windowTitle()
                captured["total_items"] = len(self_dlg.items_data)
                captured["initial_selected"] = [c["client_id"] for c in self_dlg.get_selected_clients()]
                assert hasattr(self_dlg, "btn_select_below_threshold")
                assert self_dlg.btn_select_below_threshold.text() == "全选低于阈值的浏览器"

                self_dlg.btn_select_below_threshold.click()
                captured["below_selected"] = [c["client_id"] for c in self_dlg.get_selected_clients()]

                # 排除已分配任务应仅取消勾选 FC-1，保留 FC-2，不应误勾 FC-3/FC-4
                self_dlg.btn_exclude_busy.click()
                captured["after_exclude_busy"] = [c["client_id"] for c in self_dlg.get_selected_clients()]

                self_dlg.btn_all.click()
                captured["all_selected"] = len(self_dlg.get_selected_clients())
                self_dlg.btn_none.click()
                captured["none_selected"] = len(self_dlg.get_selected_clients())
                return QDialog.DialogCode.Rejected

            with patch.object(CloseConfirmDialog, "exec", _fake_exec):
                w.on_close_marked()

            assert captured["title"] == "一键关闭浏览器"
            assert captured["total_items"] == 4
            assert captured["initial_selected"] == []
            assert captured["below_selected"] == ["FC-1", "FC-2"]
            assert captured["after_exclude_busy"] == ["FC-2"]
            assert captured["all_selected"] == 4
            assert captured["none_selected"] == 0

            # 验证顶栏已移除「新增项目管理」按钮，但右键新增方法仍保留
            from views.main_window import MainWindow
            mw_src = (ROOT_DIR / "views" / "main_window.py").read_text(encoding="utf-8")
            assert "self.btn_add_workspace" not in mw_src
            assert "➕ 新增项目管理页面" in mw_src
            assert hasattr(MainWindow, "add_new_workspace_page")
            assert hasattr(MainWindow, "_show_tab_context_menu")

            print("PASS - Test 2: 一键关闭浏览器 + 关闭阈值 + 全选低于阈值的浏览器 + 顶栏移除新增项目管理按钮")
        finally:
            w.deleteLater()
            _pump(app, 30)


def test_3_upload_and_run_pipeline(app):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        img1 = tmp_path / "A.png"
        img2 = tmp_path / "B.png"
        _make_asymmetric_png(img1)
        _make_asymmetric_png(img2)

        clients = [_make_client("FC-1"), _make_client("FC-2")]
        srv = _FakePluginServer(clients)
        mw = _FakeMainWindow(tmp_path)
        w = HostedModeWidget(srv, mw)
        try:
            # 检查默认值：重试次数=1，方式=直接重新上传（不翻转）
            assert w.spin_auto_retry.value() == 1
            assert w.spin_auto_retry.minimum() == 0
            assert w.combo_auto_retry_mode.currentData() == "reupload"
            assert w.combo_auto_retry_mode.itemData(1) == "flip_reupload"
            assert w.btn_upload_and_run.text() == "⚡ 一键上传并开始"

            # —— 子测试 3a：默认（重试 1 次 + 直接重传不翻转）——
            w.spin_group.setValue(2)
            w.batches = [_make_batch("b1", "FC-1", img1), _make_batch("b2", "FC-2", img2)]
            w.plan = {
                "FC-1": {"cid": "FC-1", "iid": "FC-1", "email": "a@x", "points": 100, "batch_ids": ["b1"]},
                "FC-2": {"cid": "FC-2", "iid": "FC-2", "email": "b@x", "points": 100, "batch_ids": ["b2"]},
            }
            with patch.object(w, "_confirm_step3_dialog", return_value=True):
                w.start_upload_and_run()

            up_reqs = [c for c in srv.rpc_calls if c[1] == "upload_images"]
            assert len(up_reqs) == 2
            req_b1 = next(c[3] for c in up_reqs if c[0] == "FC-1")
            req_b2 = next(c[3] for c in up_reqs if c[0] == "FC-2")

            # 第 1 轮：FC-1 成功，FC-2 失败
            srv.rpc_response_signal.emit({
                "client_id": "FC-1",
                "message": {"action": "upload_images_response", "request_id": req_b1, "data": {"uploaded": [str(img1)], "skipped": [], "failed": []}},
            })
            srv.rpc_response_signal.emit({
                "client_id": "FC-2",
                "message": {"action": "upload_images_response", "request_id": req_b2, "data": {"uploaded": [], "skipped": [], "failed": [str(img2)], "errors": {str(img2): "超时"}}},
            })
            w._upload_tick()
            _pump(app, 550)

            # 自动触发第 1/1 次重传（仅 FC-2），且图片未被翻转
            up_reqs2 = [c for c in srv.rpc_calls if c[1] == "upload_images"]
            assert len(up_reqs2) == 3, f"Expected 1 automatic retry upload, got {up_reqs2}"
            assert up_reqs2[2][0] == "FC-2"
            assert _left_pixel(img2) == (255, 0, 0), "Direct reupload mode must NOT flip image"

            # 第 1 次重试成功 -> 自动进入步骤 3 发送任务
            req_b2_retry = up_reqs2[2][3]
            srv.rpc_response_signal.emit({
                "client_id": "FC-2",
                "message": {"action": "upload_images_response", "request_id": req_b2_retry, "data": {"uploaded": [str(img2)], "skipped": [], "failed": []}},
            })
            w._upload_tick()
            _pump(app, 450)

            run_reqs = [c for c in srv.rpc_calls if c[1] == "run_tasks"]
            assert {c[0] for c in run_reqs} == {"FC-1", "FC-2"}, f"Expected auto Step 3 for both browsers, got {run_reqs}"
            assert w.running is True
            assert w.auto_pipeline_active is False
            w.stop_run()

            # —— 子测试 3b：翻转失败图片再上传（retries=1, mode="flip_reupload"）——
            srv.rpc_calls.clear()
            w.spin_auto_retry.setValue(1)
            w.combo_auto_retry_mode.setCurrentIndex(1)
            assert w.combo_auto_retry_mode.currentData() == "flip_reupload"
            w.batches = [_make_batch("b2", "FC-2", img2)]
            w.plan = {"FC-2": {"cid": "FC-2", "iid": "FC-2", "email": "b@x", "points": 100, "batch_ids": ["b2"]}}
            with patch.object(w, "_confirm_step3_dialog", return_value=True):
                w.start_upload_and_run()

            req_f1 = [c for c in srv.rpc_calls if c[1] == "upload_images"][0][3]
            srv.rpc_response_signal.emit({
                "client_id": "FC-2",
                "message": {"action": "upload_images_response", "request_id": req_f1, "data": {"uploaded": [], "skipped": [], "failed": [str(img2)], "errors": {str(img2): "审核拒绝"}}},
            })
            w._upload_tick()
            _pump(app, 550)

            assert _left_pixel(img2) == (0, 0, 255), "flip_reupload mode must flip failed image before retrying!"
            up_reqs_flip = [c for c in srv.rpc_calls if c[1] == "upload_images"]
            assert len(up_reqs_flip) == 2
            srv.rpc_response_signal.emit({
                "client_id": "FC-2",
                "message": {"action": "upload_images_response", "request_id": up_reqs_flip[1][3], "data": {"uploaded": [str(img2)], "skipped": [], "failed": []}},
            })
            w._upload_tick()
            _pump(app, 450)
            assert [c[0] for c in srv.rpc_calls if c[1] == "run_tasks"] == ["FC-2"]
            w.stop_run()

            # —— 子测试 3c：retries=0 不重试，直接开始已成功的批次 ——
            srv.rpc_calls.clear()
            w.spin_auto_retry.setValue(0)
            w.combo_auto_retry_mode.setCurrentIndex(0)
            w.batches = [_make_batch("b1", "FC-1", img1), _make_batch("b2", "FC-2", img2)]
            w.plan = {
                "FC-1": {"cid": "FC-1", "iid": "FC-1", "email": "a@x", "points": 100, "batch_ids": ["b1"]},
                "FC-2": {"cid": "FC-2", "iid": "FC-2", "email": "b@x", "points": 100, "batch_ids": ["b2"]},
            }
            with patch.object(w, "_confirm_step3_dialog", return_value=True):
                w.start_upload_and_run()

            up_reqs_0 = [c for c in srv.rpc_calls if c[1] == "upload_images"]
            r1 = next(c[3] for c in up_reqs_0 if c[0] == "FC-1")
            r2 = next(c[3] for c in up_reqs_0 if c[0] == "FC-2")
            srv.rpc_response_signal.emit({
                "client_id": "FC-1",
                "message": {"action": "upload_images_response", "request_id": r1, "data": {"uploaded": [str(img1)], "skipped": [], "failed": []}},
            })
            srv.rpc_response_signal.emit({
                "client_id": "FC-2",
                "message": {"action": "upload_images_response", "request_id": r2, "data": {"uploaded": [], "skipped": [], "failed": [str(img2)], "errors": {str(img2): "失败"}}},
            })
            w._upload_tick()
            _pump(app, 450)

            assert len([c for c in srv.rpc_calls if c[1] == "upload_images"]) == 2, "retries=0 must NOT retry"
            assert [c[0] for c in srv.rpc_calls if c[1] == "run_tasks"] == ["FC-1"], "Only succeeded batch should auto-run"
            w.stop_run()

            # —— 子测试 3d：中途停止取消后续自动重试与发送 ——
            srv.rpc_calls.clear()
            w.spin_auto_retry.setValue(1)
            w.batches = [_make_batch("b1", "FC-1", img1)]
            w.plan = {"FC-1": {"cid": "FC-1", "iid": "FC-1", "email": "a@x", "points": 100, "batch_ids": ["b1"]}}
            with patch.object(w, "_confirm_step3_dialog", return_value=True):
                w.start_upload_and_run()
            w.stop_run()
            _pump(app, 550)
            assert w.auto_pipeline_active is False
            assert [c for c in srv.rpc_calls if c[1] == "run_tasks"] == []

            print("PASS - Test 3: 一键上传并开始 (direct reupload / flip_reupload / retries=0 / stop cancel)")
        finally:
            w.deleteLater()
            _pump(app, 30)


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_flip_failed_images_multi_workspace(app)
    test_2_close_browsers_and_threshold_and_remove_add_btn(app)
    test_3_upload_and_run_pipeline(app)
    print("\nALL 3 HOSTED FLIP / CLOSE / AUTO-RUN TESTS PASSED.")


if __name__ == "__main__":
    main()
