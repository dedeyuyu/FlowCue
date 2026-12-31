# -*- coding: utf-8 -*-
"""
Verification tests for Story Dual-Platform Hosted RunningHub quota detection & Refresh Quota button:
1. Visible '🔄 刷新额度' button exists on Story Dual-Platform Hosted main toolbar (not hidden in legacy holder);
2. Clicking '🔄 刷新额度' dispatches `get_points` with `model=Minimax H3-RH Enhanced` & `auto_prepare=True` to RH clients;
3. `_rh_is_client_used` never misclassifies pending (`free_quota_available=None`) as exhausted and clears stale used flag on live `free_quota_available=True`;
4. Rolling / replacement probes wait for verified `free_quota_available` (do NOT finish early on `logged_in=True` from Agent page).
"""
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication

from models.config_manager import ConfigManager
from models.story_project_model import STORY_PLATFORM_RUNNINGHUB
from views.story_video_tab import StoryVideoTabWidget


class FakePluginServer(QObject):
    client_connected_signal = pyqtSignal(dict)
    client_disconnected_signal = pyqtSignal(str)
    client_updated_signal = pyqtSignal(dict)
    rpc_response_signal = pyqtSignal(dict)
    report_received_signal = pyqtSignal(dict)
    hosted_event_signal = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        self._running = True
        self._clients = []
        self.sent_rpcs = []

    def is_running(self):
        return self._running

    def start(self):
        self._running = True
        return True

    def stop(self):
        self._running = False

    def get_online_clients(self, platform=None):
        if not platform:
            return list(self._clients)
        plat = str(platform).lower()
        return [c for c in self._clients if str(c.get("platform") or "flow").lower() == plat]

    def get_all_clients(self, platform=None):
        return self.get_online_clients(platform=platform)

    def get_client(self, cid):
        for c in self._clients:
            if c.get("client_id") == cid:
                return c
        return None

    def send_rpc_action(self, client_id, action, params=None):
        self.sent_rpcs.append((client_id, action, dict(params or {})))
        return True

    def query_all_clients_points(self, platform=None, params=None):
        cnt = 0
        for c in self.get_online_clients(platform=platform):
            self.send_rpc_action(c["client_id"], "get_points", params or {})
            cnt += 1
        return cnt


class FakeMainWin:
    def __init__(self, cm):
        self.config_manager = cm
        self.browser_manager_model = None
        self.browser_manager_tab = None


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        cm = ConfigManager(ws)
        srv = FakePluginServer()
        srv._clients = [
            {
                "client_id": "rh_1",
                "instance_id": "FC-RH001",
                "platform": "runninghub",
                "email": "u1@test.com",
                "logged_in": True,
                "free_quota_available": None,
                "quota_text": "⏳ 待检测额度 (当前:Agent页)",
            },
            {
                "client_id": "fl_1",
                "instance_id": "FC-FL001",
                "platform": "flow",
                "email": "f1@test.com",
                "points_known": True,
                "remaining_points": 50,
            },
        ]

        tab = StoryVideoTabWidget(srv, cm, FakeMainWin(cm))
        try:
            # 1) Button must exist, be labeled '🔄 刷新额度', and NOT be parented under hidden _rh_legacy_holder
            assert hasattr(tab, "btn_rh_refresh")
            assert "刷新额度" in tab.btn_rh_refresh.text()
            assert tab.btn_rh_refresh.parent() is not tab._rh_legacy_holder, "btn_rh_refresh must be visible on main toolbar!"

            # 2) Clicking Refresh Quota sends model + auto_prepare=True to RH, {} to Flow
            srv.sent_rpcs.clear()
            tab.on_rh_refresh_clients()
            rh_calls = [x for x in srv.sent_rpcs if x[0] == "rh_1" and x[1] == "get_points"]
            fl_calls = [x for x in srv.sent_rpcs if x[0] == "fl_1" and x[1] == "get_points"]
            assert len(rh_calls) == 1, f"Expected 1 RH get_points call, got {rh_calls}"
            assert rh_calls[0][2].get("auto_prepare") is True
            assert rh_calls[0][2].get("model") == "Minimax H3-RH Enhanced"
            assert len(fl_calls) == 1

            # 3) _rh_is_client_used never flags None as exhausted, and live get_points_response(free=True) clears stale used flag
            c_rh = srv._clients[0]
            assert tab._rh_is_client_used(c_rh) is False
            tab._rh_used_cids.add("rh_1")
            c_rh["free_quota_available"] = True
            srv.rpc_response_signal.emit({
                "client_id": "rh_1",
                "message": {"action": "get_points_response", "platform": "runninghub", "free_quota_available": True},
            })
            assert tab._rh_is_client_used(c_rh) is False, "Live get_points_response(free=True) must clear stale used state"
            assert "rh_1" not in tab._rh_used_cids
            c_rh["free_quota_available"] = False
            assert tab._rh_is_client_used(c_rh) is True

            # 4) Rolling probe waits for free_quota_available (must NOT finalize early on logged_in=True + None!)
            c_rh["free_quota_available"] = None
            c_rh["logged_in"] = True
            tab.rh_wave_active = True
            tab._story_rolling_mode[STORY_PLATFORM_RUNNINGHUB] = True
            finalized = []
            tab._finalize_story_rolling_client = lambda cid, prof, plat: finalized.append((cid, plat))
            now_m = time.monotonic()
            tab._story_rolling_probes["rh_1"] = {
                "cid": "rh_1",
                "profile": {},
                "platform": STORY_PLATFORM_RUNNINGHUB,
                "started_at": now_m,
                "deadline": now_m + 12.0,
                "last_retry_at": now_m,
            }
            tab._poll_story_rolling_probes()
            assert finalized == [], f"Must NOT finalize RH probe while free_quota_available is still None (Agent page), got {finalized}"

            # Once RunningHub switches to 视频 + Minimax H3 and returns free_quota_available=True -> finalizes immediately!
            c_rh["free_quota_available"] = True
            tab._poll_story_rolling_probes()
            assert finalized == [("rh_1", STORY_PLATFORM_RUNNINGHUB)]

            # 5) Real PluginServer message flow: online (Agent page) -> get_points_response (视频 + Minimax H3)
            import json as _json
            from services.plugin_server import PluginServer

            class _FakeSocket:
                def __init__(self):
                    self.sent = []
                def sendTextMessage(self, s):
                    self.sent.append(s)

            real_srv = PluginServer()
            sock = _FakeSocket()
            real_srv.clients[sock] = {
                "client_id": "pending_1",
                "name": "pending",
                "email": "",
                "remaining_points": 0,
                "points_known": False,
                "status": "idle",
            }
            rpc_events = []
            real_srv.rpc_response_signal.connect(lambda p: rpc_events.append(p))

            # Passive online on Agent/Seedance page
            real_srv.on_message_received(sock, _json.dumps({
                "type": "online",
                "platform": "runninghub",
                "instance_id": "FC-REAL1",
                "email": "zhou92426@gmail.com",
                "url": "https://www.runninghub.ai/runow/home?mode=video&model=grp_b3e059c89771",
                "logged_in": True,
                "free_quota_available": None,
                "quota_verified": False,
                "active_mode": "video",
                "active_model": "Seedance 2.5",
                "quota_text": "⏳ 待检测额度 (当前:Seedance 2.5)",
            }))
            info = real_srv.clients[sock]
            assert info["client_id"] == "FC-REAL1@rh", f"Expected FC-REAL1@rh, got {info['client_id']}"
            assert info["free_quota_available"] is None
            assert info["quota_verified"] is False
            assert info["active_model"] == "Seedance 2.5"

            # Live get_points_response (intentionally omitting instance_id to verify client_id isn't clobbered!)
            real_srv.on_message_received(sock, _json.dumps({
                "action": "get_points_response",
                "request_id": "req_1",
                "platform": "runninghub",
                "email": "zhou92426@gmail.com",
                "logged_in": True,
                "free_quota_available": True,
                "quota_verified": True,
                "active_mode": "video",
                "active_model": "Minimax H3-RH Enhanced",
                "quota_text": "🎁 免费可用 (1次)",
                "data": {"remaining_points": 999, "platform": "runninghub"},
            }))
            assert info["client_id"] == "FC-REAL1@rh", f"client_id must NOT be overwritten on get_points_response! got {info['client_id']}"
            assert info["free_quota_available"] is True
            assert info["quota_verified"] is True
            assert info["active_model"] == "Minimax H3-RH Enhanced"
            assert len(rpc_events) == 1 and rpc_events[0]["client_id"] == "FC-REAL1@rh"

            print("PASS - All Story Dual-Platform RH Refresh Quota & Probe tests passed!")
        finally:
            tab.cleanup()
            tab.close()
            tab.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    main()
