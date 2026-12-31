# -*- coding: utf-8 -*-
"""
Headless PyQt6 verification suite for:
1. Upload states split into 「等待上传」 vs 「上传中」 + auto browser activation on upload start + stop_run reset.
2. Single cruise (🧭 单次巡航) visits ALL connected browsers.
3. Loop cruise (🔁 开启循环巡航) visits ONLY browsers currently executing tasks (上传中 / 已发送 / 生成中).
"""

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtWidgets import QApplication, QMessageBox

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
        self.locate_calls = []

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
        return True, "已展开并置顶"

    def locate_client(self, client_id, seconds=10):
        self.locate_calls.append((client_id, seconds))
        return True, "ok"

    def set_instance_name(self, client_id, name):
        return f"rename_{client_id}"


class _FakeMainWindow:
    def __init__(self, workspace_dir: Path):
        self.workspace_dir = str(workspace_dir)
        self.config_manager = None
        self.template_manager = None
        self.detail_widget = None

    def get_all_workspaces(self):
        return []

    def update_plugin_status_ui(self):
        pass


def _make_client(cid, email="", points=100, secondary=False):
    return {
        "client_id": cid,
        "instance_id": cid,
        "email": email or f"{cid.lower()}@example.com",
        "profile": "Profile 1",
        "points_known": True,
        "remaining_points": points,
        "secondary_tab": secondary,
        "bg_ok": True,
    }


def _make_batch(bid, cid, img_path, *, upload_state="未上传", run_state="未开始", short=None):
    return {
        "id": bid,
        "project_label": "Proj-01",
        "project_path": "D:\\dummy\\Proj-01",
        "batch_no": 1,
        "short": short or f"Batch-{bid}",
        "seg_indices": [0],
        "points": 10,
        "tasks": [{"prompt": "hello", "local_image_path": str(img_path)}],
        "images": [str(img_path)],
        "cid": cid,
        "email": f"{cid.lower()}@example.com",
        "iid": cid,
        "upload_state": upload_state,
        "upload_failed": {},
        "run_state": run_state,
        "done_paths": set(),
        "ok": 0,
        "fail": 0,
        "fail_msgs": {},
    }


def _pump(app, ms=50):
    deadline = time.time() + ms / 1000.0
    while time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


def test_1_upload_states_and_auto_activate(app):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        imgs = []
        for i in range(1, 4):
            p = tmp_path / f"FC000{i}.jpg"
            p.write_bytes(b"\xff\xd8\xff\xd9")
            imgs.append(p)

        clients = [_make_client(f"FC-000{i}") for i in range(1, 4)]
        srv = _FakePluginServer(clients)
        mw = _FakeMainWindow(tmp_path)
        w = HostedModeWidget(srv, mw)
        try:
            w.show()
            w.spin_group.setValue(1)
            w.batches = [
                _make_batch(f"b{i}", f"FC-000{i}", imgs[i - 1]) for i in range(1, 4)
            ]
            w.plan = {
                f"FC-000{i}": {
                    "cid": f"FC-000{i}",
                    "iid": f"FC-000{i}",
                    "email": f"fc-000{i}@example.com",
                    "points": 100,
                    "batch_ids": [f"b{i}"],
                }
                for i in range(1, 4)
            }
            w.refresh_all()

            w.start_upload(retry_only=False)
            w.refresh_all()

            # 仅第 1 组处于「上传中」，其余处于「等待上传」
            assert w.batches[0]["upload_state"] == "上传中"
            assert w.batches[1]["upload_state"] == "等待上传"
            assert w.batches[2]["upload_state"] == "等待上传"
            assert srv.cruise_calls == ["FC-0001"], f"Expected auto activation of FC-0001, got {srv.cruise_calls}"
            assert w.tbl_browsers.currentRow() == 0

            # 检查表格展示文案严格区分「上传中」与「等待上传」
            assert "上传中" in w.tbl_batches.item(0, 5).text()
            assert "等待上传" in w.tbl_batches.item(1, 5).text()
            assert "等待上传" in w.tbl_batches.item(2, 5).text()
            assert "上传中" in w.tbl_browsers.item(0, 7).text()
            assert "等待上传" in w.tbl_browsers.item(1, 7).text()
            assert "等待上传" in w.tbl_browsers.item(2, 7).text()

            # 模拟 FC-0001 上传成功返回 -> 自动切换到 FC-0002 并激活其窗口
            req1 = srv.rpc_calls[-1][3]
            srv.rpc_response_signal.emit({
                "client_id": "FC-0001",
                "message": {
                    "action": "upload_images_response",
                    "request_id": req1,
                    "data": {"uploaded": [str(imgs[0])], "skipped": [], "failed": [], "verify": {str(imgs[0]): "name"}},
                },
            })
            w._upload_tick()
            w.refresh_all()

            assert w.batches[0]["upload_state"] == "成功"
            assert w.batches[1]["upload_state"] == "上传中"
            assert w.batches[2]["upload_state"] == "等待上传"
            assert srv.cruise_calls == ["FC-0001", "FC-0002"]
            assert w.tbl_browsers.currentRow() == 1

            # 手动停止后，剩余「等待上传」恢复为「未上传」
            w.stop_run()
            assert w.batches[1]["upload_state"] == "失败"
            assert w.batches[2]["upload_state"] == "未上传"
            assert all("upload_pending_count" not in b for b in w.batches)

            # 同组 2 个浏览器交错自动激活窗口测试
            srv2 = _FakePluginServer(clients[:2])
            w2 = HostedModeWidget(srv2, mw)
            w2.spin_group.setValue(2)
            w2.batches = [
                _make_batch("m1", "FC-0001", imgs[0]),
                _make_batch("m2", "FC-0002", imgs[1]),
            ]
            w2.plan = {
                "FC-0001": {"cid": "FC-0001", "iid": "FC-0001", "email": "a@x", "points": 100, "batch_ids": ["m1"]},
                "FC-0002": {"cid": "FC-0002", "iid": "FC-0002", "email": "b@x", "points": 100, "batch_ids": ["m2"]},
            }
            w2.refresh_all()
            w2.start_upload(retry_only=False)
            assert srv2.cruise_calls == ["FC-0001"]
            _pump(app, 850)
            assert srv2.cruise_calls == ["FC-0001", "FC-0002"], f"Expected staggered 2nd browser activation, got {srv2.cruise_calls}"
            w2.stop_run()
            w2.deleteLater()

            print("PASS - Test 1: upload_state 等待上传 vs 上传中, auto browser activation, and stop_run reset")
        finally:
            w.deleteLater()
            _pump(app, 40)


def test_2_single_cruise_all_connected(app):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        dummy_img = tmp_path / "a.jpg"
        dummy_img.write_bytes(b"\xff\xd8\xff\xd9")

        clients = [
            _make_client("FC-A"),  # 未分配
            _make_client("FC-B"),  # 已分配未开始
            _make_client("FC-C"),  # 执行中
            _make_client("FC-D"),  # 已完成
            _make_client("FC-D_tab2", secondary=True),  # 同浏览器第2标签页应去重跳过
        ]
        clients[-1]["instance_id"] = "FC-D"
        srv = _FakePluginServer(clients)
        w = HostedModeWidget(srv, _FakeMainWindow(tmp_path))
        try:
            w.spin_cruise_dwell.setValue(0.1)
            w.batches = [
                _make_batch("bB", "FC-B", dummy_img, upload_state="未上传", run_state="未开始"),
                _make_batch("bC", "FC-C", dummy_img, upload_state="成功", run_state="生成中"),
                _make_batch("bD", "FC-D", dummy_img, upload_state="成功", run_state="完成"),
            ]
            w.plan = {
                "FC-B": {"cid": "FC-B", "iid": "FC-B", "email": "b", "points": 100, "batch_ids": ["bB"]},
                "FC-C": {"cid": "FC-C", "iid": "FC-C", "email": "c", "points": 100, "batch_ids": ["bC"]},
                "FC-D": {"cid": "FC-D", "iid": "FC-D", "email": "d", "points": 100, "batch_ids": ["bD"]},
            }
            w.refresh_all()

            w.start_cruise(loop_mode=False)
            assert w.cruise_active
            deadline = time.time() + 3.0
            while w.cruise_active and time.time() < deadline:
                _pump(app, 40)

            assert not w.cruise_active, "Single cruise should finish naturally"
            assert srv.cruise_calls == ["FC-A", "FC-B", "FC-C", "FC-D"], (
                f"Single cruise must visit ALL connected primary browsers regardless of task status, got {srv.cruise_calls}"
            )
            print("PASS - Test 2: Single cruise (单次巡航) activates ALL connected browsers")
        finally:
            w.deleteLater()
            _pump(app, 40)


def test_3_loop_cruise_only_executing(app):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        dummy_img = tmp_path / "a.jpg"
        dummy_img.write_bytes(b"\xff\xd8\xff\xd9")

        clients = [_make_client(f"FC-{i}") for i in range(1, 7)]
        srv = _FakePluginServer(clients)
        w = HostedModeWidget(srv, _FakeMainWindow(tmp_path))
        try:
            w.spin_cruise_dwell.setValue(0.1)
            # 1: 未分配, 2: 未上传/未开始, 3: 等待上传, 4: 上传中(执行中), 5: 生成中(执行中), 6: 完成
            b3 = _make_batch("b3", "FC-3", dummy_img, upload_state="等待上传", run_state="未开始")
            b4 = _make_batch("b4", "FC-4", dummy_img, upload_state="上传中", run_state="未开始")
            b5 = _make_batch("b5", "FC-5", dummy_img, upload_state="成功", run_state="生成中")
            b6 = _make_batch("b6", "FC-6", dummy_img, upload_state="成功", run_state="完成")
            b2 = _make_batch("b2", "FC-2", dummy_img, upload_state="未上传", run_state="未开始")
            w.batches = [b2, b3, b4, b5, b6]
            w.plan = {
                b["cid"]: {"cid": b["cid"], "iid": b["cid"], "email": b["email"], "points": 100, "batch_ids": [b["id"]]}
                for b in w.batches
            }
            w.refresh_all()

            w.start_cruise(loop_mode=True)
            assert w.cruise_active and w.cruise_loop_mode
            assert srv.cruise_calls == ["FC-4"], f"Expected FC-4 activated first, got {srv.cruise_calls}"
            assert [c["client_id"] for c in w.cruise_queue] == ["FC-5"]

            # 模拟等待切换期间 FC-5 已经完成，下一步应跳过 FC-5 并进入轮次等待
            b5["run_state"] = "完成"
            w.cruise_step_timer.stop()
            w._cruise_step()

            assert srv.cruise_calls == ["FC-4"], f"Completed FC-5 and idle FC-1/2/3/6 must NOT be cruised, got {srv.cruise_calls}"
            assert w.cruise_waiting_next_round is True
            w.stop_cruise(finished_naturally=False)

            # 全部空闲且无执行中浏览器时开启循环巡航 -> 弹窗提示且不启动
            info_msgs = []
            orig_info = QMessageBox.information
            QMessageBox.information = staticmethod(lambda parent, title, text, *a, **kw: info_msgs.append(text) or QMessageBox.StandardButton.Ok)
            try:
                b4["upload_state"] = "成功"
                w.running = False
                w.upload_group_active = False
                w.start_cruise(loop_mode=True)
                assert not w.cruise_active
                assert len(info_msgs) == 1 and "单次巡航" in info_msgs[0]

                # 若 running=True 但暂在批次间隔等待中 -> 进入等待探测而非报错阻止
                w.running = True
                w.start_cruise(loop_mode=True)
                assert w.cruise_active and w.cruise_waiting_next_round
                w.stop_cruise(finished_naturally=True)
            finally:
                QMessageBox.information = orig_info

            print("PASS - Test 3: Loop cruise (开启循环巡航) strictly cruises ONLY executing browsers")
        finally:
            w.deleteLater()
            _pump(app, 40)


def main():
    QMessageBox.information = staticmethod(lambda *a, **kw: QMessageBox.StandardButton.Ok)
    QMessageBox.warning = staticmethod(lambda *a, **kw: QMessageBox.StandardButton.Ok)
    QMessageBox.question = staticmethod(lambda *a, **kw: QMessageBox.StandardButton.Yes)

    app = QApplication.instance() or QApplication(sys.argv)
    test_1_upload_states_and_auto_activate(app)
    test_2_single_cruise_all_connected(app)
    test_3_loop_cruise_only_executing(app)
    print("\nALL 3 HOSTED CRUISE & UPLOAD TESTS PASSED SUCCESSFULLY.")


if __name__ == "__main__":
    main()
