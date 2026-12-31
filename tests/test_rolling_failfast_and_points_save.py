# -*- coding: utf-8 -*-
"""
Verification tests for:
1. Single-window rolling mode passes `fail_fast_sec: 30` in `run_tasks`.
2. PluginServer handles `remaining_points` on `hosted_batch_finished`, `status_update`,
   and safely ignores `remaining_points: None` on `get_points_response`.
3. `_record_wave_flow_points_now` maps `cid -> profile_id` via `_flow_rolling_cid_to_pid`,
   persists post-run points (50 -> 20 on partial fail, 50 -> 0 on full run) to `BrowserManagerModel`
   disk storage, and refreshes BrowserManagerTab UI.
4. `_refresh_single_rolling_flow_points_then_retire` sends forced `get_points` (`force=True`,
   `expect_change_from=pre_pts`) BEFORE retiring/closing browser, including on watchdog timeout.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication, QWidget

app = QApplication.instance() or QApplication(sys.argv)


class _DummySignal:
    def __init__(self):
        self.events = []
        self._slots = []

    def connect(self, fn):
        self._slots.append(fn)

    def emit(self, *args):
        self.events.append(args)
        for fn in list(self._slots):
            fn(*args)


def test_1_plugin_server_points_and_null_guard():
    from services.plugin_server import PluginServer

    ps = PluginServer()
    hosted_events = []
    ps.hosted_event_signal.connect(lambda p: hosted_events.append(p))

    fake_ws = object()
    info = {
        "client_id": "FC-TEST1",
        "instance_id": "FC-TEST1",
        "name": "TestBrowser",
        "platform": "flow",
        "remaining_points": 50,
        "points_known": True,
        "points_updated_at": 100.0,
        "status": "busy",
        "current_batch": "b1",
        "email": "",
    }
    ps.clients[fake_ws] = info

    # 1) hosted_batch_finished carrying refreshed remaining_points=20 (e.g., 1 ok + 1 fail)
    ps.on_message_received(fake_ws, json.dumps({
        "type": "hosted_batch_finished",
        "batch_id": "b1",
        "client_id": "FC-TEST1",
        "email": "tester@gmail.com",
        "remaining_points": 20,
        "results": [
            {"status": "success", "download_path": "a.mp4"},
            {"status": "failed", "download_path": "b.mp4", "message": "Flow 提示失败"},
        ],
    }))
    assert info["remaining_points"] == 20
    assert info["points_known"] is True
    assert info["points_updated_at"] > 100.0
    assert info["email"] == "tester@gmail.com"
    assert info["status"] == "idle"
    assert len(hosted_events) == 1

    # 2) get_points_response with remaining_points=None MUST NOT crash int(None)
    prev_pts = info["remaining_points"]
    ps.on_message_received(fake_ws, json.dumps({
        "action": "get_points_response",
        "request_id": "req_1",
        "success": False,
        "client_id": "FC-TEST1",
        "data": {"remaining_points": None},
    }))
    assert info["remaining_points"] == prev_pts

    # 3) get_points_response with remaining_points=0 updates cleanly
    ps.on_message_received(fake_ws, json.dumps({
        "action": "get_points_response",
        "request_id": "req_2",
        "success": True,
        "client_id": "FC-TEST1",
        "data": {"remaining_points": 0},
    }))
    assert info["remaining_points"] == 0
    print("PASS - Test 1: PluginServer updates points on hosted_batch_finished & guards null points")


def test_2_rolling_failfast_and_browser_manager_points_persistence():
    from models.browser_manager_model import BrowserManagerModel
    from models.config_manager import ConfigManager
    from models.template_manager import TemplateManager
    from views.hosted_mode_widget import HostedModeWidget

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cm = ConfigManager(root)
        tm = TemplateManager(root)
        bm = BrowserManagerModel(root)
        prof = bm.add_profile({
            "name": "账号A",
            "exe_path": "C:/Brave/brave.exe",
            "user_data_dir": str(root / "ud1"),
            "profile_dir": "Default",
        })
        pid = prof["id"]
        # Initially opened at 50 points
        bm.record_flow_points(prof, 50, force_save=True)
        assert bm.get_today_flow_points(prof)[0] == 50

        rpc_calls = []
        refresh_table_calls = [0]
        retired_calls = []

        live_client = {
            "client_id": "FC-UBQG2",
            "platform": "flow",
            "email": "jgfuyk6r7u@gmail.com",
            "remaining_points": 50,
            "points_known": True,
            "points_updated_at": 1000.0,
            "status": "idle",
        }

        class _FakePluginServer:
            def __init__(self):
                self.client_updated_signal = _DummySignal()
                self.client_connected_signal = _DummySignal()
                self.client_disconnected_signal = _DummySignal()
                self.rpc_response_signal = _DummySignal()
                self.hosted_event_signal = _DummySignal()
                self.log_signal = _DummySignal()

            def is_running(self):
                return True

            def get_online_clients(self, platform=None):
                return [live_client]

            def get_client(self, cid):
                return live_client if cid == "FC-UBQG2" else None

            def send_rpc_action(self, cid, action, params=None):
                rpc_calls.append((cid, action, dict(params or {})))
                return f"req_{len(rpc_calls)}"

            def cruise_activate_client(self, cid):
                return True

        class _FakeSched:
            def is_active(self):
                return True

            def complete_single_client(self, cid, **kwargs):
                retired_calls.append((cid, kwargs))

            def rolling_status_snapshot(self):
                return {"total_slots": 1, "max_online": 3, "remaining_pool": 2, "reserve_pool": 0}

            def recheck_rolling_slots(self):
                pass

        fake_bm_tab = SimpleNamespace(
            model=bm,
            refresh_table=lambda: refresh_table_calls.__setitem__(0, refresh_table_calls[0] + 1),
        )
        fake_mw = QWidget()
        fake_mw.workspace_dir = root
        fake_mw.config_manager = cm
        fake_mw.template_manager = tm
        fake_mw.browser_manager_model = bm
        fake_mw.browser_manager_tab = fake_bm_tab
        fake_mw._get_loaded_tab = lambda k: fake_bm_tab if k == "browser_manager" else None
        fake_mw.detail_widget = SimpleNamespace(project_path=None)
        fake_mw.reload_projects_list = lambda: None

        ps = _FakePluginServer()
        hm = HostedModeWidget(ps, fake_mw)
        hm.flow_wave_active = True
        hm._flow_rolling_mode = True
        hm._flow_wave_scheduler = _FakeSched()
        hm._flow_rolling_cid_to_pid["FC-UBQG2"] = pid
        hm.running = True

        # 0) Verify aligned 4-stage single-window concurrency timeout constants (30s / 60s / 5s / 90s)
        assert hm.DEFAULT_FLOW_WAVE_TIMEOUT == 30
        assert hm.ROLLING_PAGE_READY_TIMEOUT_SEC == 30.0
        assert hm.ROLLING_CLEAR_MEDIA_TIMEOUT_SEC == 30
        assert hm.ROLLING_DISPATCH_ACK_TIMEOUT_SEC == 30.0
        assert hm.ROLLING_UPLOAD_TIMEOUT_SEC == 60
        assert hm.ROLLING_FAIL_FAST_SEC == 5
        assert hm.ROLLING_GEN_MAX_WAIT_SEC == 90
        assert hm.ROLLING_GEN_STALL_TIMEOUT_SEC == 135.0

        # 0b) Verify upload stage passes timeout_seconds=60 + page_ready_timeout_sec=30 and does NOT re-retry after 60s timeout
        dummy_img = root / "test_img.png"
        dummy_img.write_bytes(b"\x89PNG\r\n\x1a\n")
        hm.plan["FC-UBQG2"] = {
            "cid": "FC-UBQG2", "email": "jgfuyk6r7u@gmail.com", "iid": "FC-UBQG2", "who": "账号A", "points": 50,
            "batch_ids": ["up_b1"],
        }
        up_batch = {
            "id": "up_b1", "short": "P1#up", "project_path": str(root / "p1"),
            "tasks": [{"prompt": "p1", "download_path": str(root / "u1.mp4"), "local_image_path": str(dummy_img)}],
            "seg_indices": [0], "images": [str(dummy_img)], "points": 18, "cid": "FC-UBQG2",
            "upload_state": "等待上传", "upload_failed": {}, "run_state": "未开始",
            "ok": 0, "fail": 0, "done_paths": set(), "fail_msgs": {},
        }
        hm.batches = [up_batch]
        hm._rolling_upload_wait_queue = [{
            "cid": "FC-UBQG2", "entry": hm.plan["FC-UBQG2"], "paths": [str(dummy_img)],
            "batch_ids": {"up_b1"}, "clear_before_upload": True,
        }]
        hm._pump_rolling_uploads()
        up_calls = [x for x in rpc_calls if x[1] == "upload_images"]
        assert len(up_calls) == 1
        assert up_calls[0][2].get("timeout_seconds") == 60
        assert up_calls[0][2].get("page_ready_timeout_sec") == 30
        assert up_calls[0][2].get("clear_before_upload") is True
        # Simulate 60s plugin-side upload timeout -> MUST NOT schedule same-window retry!
        req_id = next(iter(hm._rolling_upload_pending.keys()))
        job = hm._rolling_upload_pending.pop(req_id)
        hm._start_rolling_run_for_cid = lambda _c: None
        hm._on_rolling_upload_response_for_job(
            job, [], [str(dummy_img)], {str(dummy_img): "Flow 页面中没有出现这张图片（上传超时）"}, {"timed_out": True}
        )
        assert hm._rolling_upload_retries.get("FC-UBQG2", 0) == 0, "60s upload timeout must NOT trigger a 2nd 60s same-window retry!"
        rpc_calls.clear()
        hm._flow_rolling_client_had_error.clear()

        # 1) _dispatch_next MUST pass fail_fast_sec=5 and max_wait_sec=90 in single-window rolling mode!
        batch = {
            "id": "batch_1",
            "short": "P1#1-2",
            "project_path": str(root / "p1"),
            "tasks": [
                {"prompt": "p1", "download_path": str(root / "v1.mp4"), "duration": 10},
                {"prompt": "p2", "download_path": str(root / "v2.mp4"), "duration": 6},
            ],
            "seg_indices": [0, 1],
            "images": [],
            "points": 48,
            "cid": "FC-UBQG2",
            "upload_state": "成功",
            "run_state": "未开始",
            "ok": 0,
            "fail": 0,
            "done_paths": set(),
            "fail_msgs": {},
        }
        hm.batches = [batch]
        hm.plan = {
            "FC-UBQG2": {
                "cid": "FC-UBQG2",
                "email": "jgfuyk6r7u@gmail.com",
                "iid": "FC-UBQG2",
                "who": "账号A",
                "points": 50,
                "batch_ids": ["batch_1"],
            }
        }
        hm._sync_latest_project_presets = lambda _b: None
        hm._dispatch_next(hm.plan["FC-UBQG2"])

        run_calls = [x for x in rpc_calls if x[1] == "run_tasks"]
        assert len(run_calls) == 1
        assert run_calls[0][2].get("fail_fast_sec") == 5, f"Expected fail_fast_sec=5, got {run_calls[0][2]}"
        assert run_calls[0][2].get("max_wait_sec") == 90, f"Expected max_wait_sec=90, got {run_calls[0][2]}"

        # 2) Simulate partial success (v1 ok spent 30 pts) + partial failure (v2 failed after 30s)
        #    with hosted_batch_finished carrying refreshed remaining_points=20!
        live_client["remaining_points"] = 20
        live_client["points_updated_at"] = 1050.0
        hm._on_hosted_event({
            "client_id": "FC-UBQG2",
            "type": "hosted_batch_finished",
            "message": {
                "batch_id": "batch_1",
                "client_id": "FC-UBQG2",
                "remaining_points": 20,
                "results": [
                    {"status": "success", "download_path": str(root / "v1.mp4")},
                    {"status": "failed", "download_path": str(root / "v2.mp4"), "message": "Flow 提示失败（异常活动），已等待 30s 自动跳过"},
                ],
            },
        })

        # Verify BrowserManagerModel persisted 20 pts to disk & refreshed table immediately!
        assert "FC-UBQG2" in hm._flow_rolling_client_had_error, "Risk-control failure (异常活动) must mark Browser A errored so it closes & hands off to Browser B!"
        bm_reloaded = BrowserManagerModel(root)
        p_reloaded = bm_reloaded.get_profile(pid)
        assert p_reloaded is not None
        assert p_reloaded.get("flow_points_last") == 20, f"Expected saved flow_points_last=20, got {p_reloaded.get('flow_points_last')}"
        assert refresh_table_calls[0] >= 1

        # 3) Before closing browser, _maybe_complete_rolling_flow_client sends forced get_points(force=True, expect_change_from=50)
        rpc_calls.clear()
        hm._maybe_complete_rolling_flow_client("FC-UBQG2", reason="单窗任务完成")
        gp_calls = [x for x in rpc_calls if x[1] == "get_points"]
        assert len(gp_calls) == 1
        assert gp_calls[0][2].get("force") is True
        assert gp_calls[0][2].get("expect_change_from") == 50
        assert len(retired_calls) == 0, "Must NOT close browser before post-run points refresh finishes!"

        # Simulate Flow returning final settled points (e.g. 20 -> 20 or 14) -> saves to disk & closes browser!
        live_client["remaining_points"] = 14
        live_client["points_updated_at"] = 1099.0
        hm._poll_flow_rolling_post_points()
        assert len(retired_calls) == 1
        bm_reloaded2 = BrowserManagerModel(root)
        assert bm_reloaded2.get_profile(pid).get("flow_points_last") == 14

        hm.close()

    print("PASS - Test 2: Rolling 30s/60s/5s/90s timeouts, no double-timeout retry, partial-fail points refresh & BrowserManager disk persistence")


def test_3_watchdog_timeout_refreshes_points_before_close():
    from models.browser_manager_model import BrowserManagerModel
    from models.config_manager import ConfigManager
    from models.template_manager import TemplateManager
    from views.hosted_mode_widget import HostedModeWidget

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cm = ConfigManager(root)
        tm = TemplateManager(root)
        bm = BrowserManagerModel(root)
        prof = bm.add_profile({
            "name": "账号W",
            "exe_path": "C:/Brave/brave.exe",
            "user_data_dir": str(root / "udw"),
            "profile_dir": "Default",
        })
        pid = prof["id"]
        bm.record_flow_points(prof, 50, force_save=True)

        rpc_calls = []
        retired_calls = []
        live_client = {
            "client_id": "FC-WD1",
            "platform": "flow",
            "remaining_points": 50,
            "points_known": True,
            "points_updated_at": 100.0,
            "status": "busy",
        }

        class _FakePS:
            client_updated_signal = _DummySignal()
            client_connected_signal = _DummySignal()
            client_disconnected_signal = _DummySignal()
            rpc_response_signal = _DummySignal()
            hosted_event_signal = _DummySignal()
            log_signal = _DummySignal()

            def is_running(self):
                return True

            def get_online_clients(self, platform=None):
                return [live_client]

            def get_client(self, cid):
                return live_client if cid == "FC-WD1" else None

            def send_rpc_action(self, cid, action, params=None):
                rpc_calls.append((cid, action, dict(params or {})))
                return "req_wd"

        class _FakeSched:
            def is_active(self):
                return True

            def complete_single_client(self, cid, **kwargs):
                retired_calls.append((cid, kwargs))

            def rolling_status_snapshot(self):
                return {"total_slots": 1, "max_online": 3, "remaining_pool": 1, "reserve_pool": 0}

            def recheck_rolling_slots(self):
                pass

        fake_bm_tab = SimpleNamespace(model=bm, refresh_table=lambda: None)
        fake_mw = QWidget()
        fake_mw.workspace_dir = root
        fake_mw.config_manager = cm
        fake_mw.template_manager = tm
        fake_mw.browser_manager_model = bm
        fake_mw.browser_manager_tab = fake_bm_tab
        fake_mw._get_loaded_tab = lambda k: fake_bm_tab if k == "browser_manager" else None
        fake_mw.detail_widget = SimpleNamespace(project_path=None)
        fake_mw.reload_projects_list = lambda: None

        hm = HostedModeWidget(_FakePS(), fake_mw)
        hm.flow_wave_active = True
        hm._flow_rolling_mode = True
        hm._flow_wave_scheduler = _FakeSched()
        hm._flow_rolling_cid_to_pid["FC-WD1"] = pid
        hm.running = True
        hm.plan = {
            "FC-WD1": {"cid": "FC-WD1", "who": "账号W", "points": 50, "batch_ids": ["b_wd"]},
        }
        hm.batches = [{
            "id": "b_wd",
            "short": "P#1-2",
            "project_path": str(root / "p1"),
            "tasks": [{"prompt": "a", "download_path": str(root / "a.mp4")}],
            "seg_indices": [0],
            "cid": "FC-WD1",
            "upload_state": "成功",
            "run_state": "运行中",
            "ok": 0,
            "fail": 0,
            "done_paths": set(),
            "fail_msgs": {},
        }]
        # Expired watchdog
        hm._arm_rolling_run_watchdog("FC-WD1", "b_wd", 1, phase="generating")
        hm._flow_rolling_run_watchdogs["FC-WD1"]["hard_deadline"] = time.monotonic() - 1.0
        hm._poll_flow_rolling_watchdogs()

        gp_calls = [x for x in rpc_calls if x[1] == "get_points"]
        assert len(gp_calls) == 1 and gp_calls[0][2].get("force") is True
        assert len(retired_calls) == 0, "Watchdog must refresh points before closing browser"

        live_client["remaining_points"] = 23
        live_client["points_updated_at"] = 200.0
        hm._poll_flow_rolling_post_points()
        assert len(retired_calls) == 1
        assert BrowserManagerModel(root).get_profile(pid).get("flow_points_last") == 23
        hm.close()

    print("PASS - Test 3: Watchdog timeout refreshes & persists points before closing browser")


def test_4_plugin_server_same_tab_dedup_and_dead_socket_pruning():
    from services.plugin_server import PluginServer

    ps = PluginServer()

    class _MockSock:
        def __init__(self, valid=True):
            self.valid = valid
            self.closed = False
            self.sent = []

        def isValid(self):
            return self.valid and not self.closed

        def sendTextMessage(self, s):
            self.sent.append(s)

        def close(self):
            self.closed = True

    def _register(sock, cid):
        ps.clients[sock] = {
            "client_id": cid,
            "email": "",
            "name": cid,
            "remaining_points": 0,
            "points_known": False,
            "points_updated_at": None,
            "status": "low_points",
            "socket": sock,
            "current_batch": None,
            "profile": "User Data/Profile 1",
        }

    # 1) Simulate old v2.0.18 extension race: SAME single tab opens ws1 and ws2 with identical page_client_id
    ws1 = _MockSock()
    _register(ws1, "Worker_1")
    ps.on_message_received(ws1, json.dumps({
        "type": "online",
        "client_id": "flow_ext_abc1234",
        "instance_id": "FC-3U323",
        "browser_session": "sess_1",
        "email": "juezhanbg102@gmail.com",
        "url": "https://flow.google.com/project/p1?hl=zh-CN#fc_pid=5fd996043612",
    }))
    assert ps.clients[ws1]["client_id"] == "FC-3U323"
    assert ps.clients[ws1]["secondary_tab"] is False

    ws2 = _MockSock()
    _register(ws2, "Worker_2")
    ps.on_message_received(ws2, json.dumps({
        "type": "online",
        "client_id": "flow_ext_abc1234",  # SAME tab!
        "instance_id": "FC-3U323",
        "browser_session": "sess_1",
        "url": "https://flow.google.com/project/p1?hl=zh-CN",
    }))
    assert ws1 not in ps.clients and ws1.closed is True, "Zombie ws1 from same tab must be evicted and closed!"
    assert ws2 in ps.clients
    assert ps.clients[ws2]["client_id"] == "FC-3U323"
    assert ps.clients[ws2]["secondary_tab"] is False, "Active ws2 from same tab must NOT be falsely marked secondary_tab!"
    assert ps.clients[ws2].get("launch_profile_id") == "5fd996043612", "Must inherit launch_profile_id from evicted ws1!"
    assert ps.clients[ws2].get("email") == "juezhanbg102@gmail.com", "Must inherit email from evicted ws1!"

    # 2) Genuine 2nd tab in same browser (DIFFERENT page_client_id) MUST still be marked secondary_tab=True
    ws_tab2 = _MockSock()
    _register(ws_tab2, "Worker_3")
    ps.on_message_received(ws_tab2, json.dumps({
        "type": "online",
        "client_id": "flow_ext_other99",  # DIFFERENT tab!
        "instance_id": "FC-3U323",
        "browser_session": "sess_1",
        "url": "https://flow.google.com/project/p2?hl=zh-CN",
    }))
    assert ps.clients[ws_tab2]["client_id"] == "FC-3U323#2"
    assert ps.clients[ws_tab2]["secondary_tab"] is True

    # 3) If ws2 becomes invalid/dead without disconnect callback, pruning promotes ws_tab2 cleanly!
    ws2.valid = False
    online_now = ps.get_online_clients(platform="flow")
    assert len(online_now) == 1
    assert online_now[0]["client_id"] == "FC-3U323"
    assert online_now[0]["secondary_tab"] is False

    print("PASS - Test 4: PluginServer evicts same-tab duplicate WS, preserves real 2nd tab, and prunes dead sockets")


if __name__ == "__main__":
    test_1_plugin_server_points_and_null_guard()
    test_2_rolling_failfast_and_browser_manager_points_persistence()
    test_3_watchdog_timeout_refreshes_points_before_close()
    test_4_plugin_server_same_tab_dedup_and_dead_socket_pruning()
    print("\nALL ROLLING FAIL-FAST & POINTS PERSISTENCE TESTS PASSED!")
