# -*- coding: utf-8 -*-
"""Tests for v2.1.62 Muse graceful drain stop & manual download/auto-file fallback."""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication

import version
from models.browser_manager_model import BrowserManagerModel
from models.config_manager import ConfigManager
from models.story_project_model import STORY_PLATFORM_FLOW, STORY_PLATFORM_MUSE
from services.browser_launcher import BrowserWaveScheduler
from services.plugin_server import PluginServer
from views.story_video_tab import StoryVideoTabWidget

_APP_REF = QApplication.instance() or QApplication(sys.argv)


def _make_ps(clients=None):
    ps = PluginServer(port=0)
    rpcs = []
    client_list = list(clients or [])
    ps.get_online_clients = lambda platform=None: list(client_list)
    ps.get_client = lambda cid: next((c for c in client_list if c.get("client_id") == cid), None)

    def _rec(cid, action, params=None):
        rpcs.append((cid, action, dict(params or {})))
        return True

    ps.send_rpc_action = _rec
    return ps, rpcs


def _make_tab(ws: Path, ps=None):
    cm = ConfigManager(ws)
    bm = BrowserManagerModel(ws)

    class _MW:
        def __init__(self):
            self.workspace_dir = str(ws)
            self.config_manager = cm
            self.browser_manager_model = bm
            self.browser_manager_tab = None
            self.active_workspace = None
            self.template_manager = None
            self.detail_widget = None

        def get_all_workspaces(self):
            return []

        def update_plugin_status_ui(self):
            pass

    if ps is None:
        ps, _ = _make_ps()
    tab = StoryVideoTabWidget(ps, cm, _MW())
    return tab, bm


def test_version_and_extension_static_contracts():
    ver = version.__version__
    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == ver

    bg = (ROOT / "extension" / "background.js").read_text(encoding="utf-8")
    assert f'BG_SCRIPT_VERSION = "{ver}"' in bg
    assert "isMuseHost" in bg
    assert "isManual" in bg and 'task?.platform === "muse"' in bg
    assert "metaaivm.com" in bg and "fbcdn.net" in bg

    muse = (ROOT / "extension" / "injects" / "muse-ui.js").read_text(encoding="utf-8")
    for token in (
        f'MUSE_SCRIPT_VERSION = "{ver}"',
        'LAST_TASK_KEY = "flowcue_muse_last_task_v1"',
        "let isDrainStopRequested = false;",
        "function requestMuseStop(",
        "async function manualDownloadAndFileLatestVideo(",
        'id="fc-muse-manual-dl-btn"',
        "⬇️ 手动下载并归位",
        "⏳ 收尾中(强停)",
        "#D97706",
        "allowDuringStop = false",
        "manual_fallback: true",
        "FlowCue_Muse/",
        "manualDownloadAndFileLatestVideo,",
        "requestMuseStop,",
        "drain_stopped: drainStoppedFlag",
        "sessionStorage.setItem(LAST_TASK_KEY",
        "localStorage.setItem(LAST_TASK_KEY",
    ):
        assert token in muse, f"missing token in muse-ui.js: {token}"


def test_graceful_drain_stop_and_auto_finish():
    ps, rpcs = _make_ps(
        clients=[
            {"client_id": "ms_inflight", "platform": "muse", "status": "busy"},
            {"client_id": "ms_idle", "platform": "muse", "status": "idle"},
            {"client_id": "fl_other", "platform": "flow", "status": "busy"},
        ]
    )
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        tab, _ = _make_tab(ws, ps)
        try:
            tab.rh_running = True
            tab.rh_wave_active = False

            muse_sched = MagicMock()
            muse_sched.has_pending_replacements.return_value = False
            other_sched = MagicMock()
            other_sched.has_pending_replacements.return_value = False
            tab._muse_wave_scheduler = muse_sched
            tab._dola_wave_scheduler = other_sched
            tab._pixverse_wave_scheduler = None
            tab._rh_wave_scheduler = None
            tab._flow_wave_scheduler = None

            t_muse_gen = {
                "task_id": "m1",
                "batch_id": "ms_b1",
                "cid": "ms_inflight",
                "platform": STORY_PLATFORM_MUSE,
                "segment_name": "SEG_01",
                "status": "生成中",
            }
            t_muse_wait = {
                "task_id": "m2",
                "batch_id": "ms_b2",
                "cid": "ms_idle",
                "platform": STORY_PLATFORM_MUSE,
                "segment_name": "SEG_02",
                "status": "待发送",
            }
            t_flow_gen = {
                "task_id": "f1",
                "batch_id": "fl_b1",
                "cid": "fl_other",
                "platform": STORY_PLATFORM_FLOW,
                "segment_name": "SEG_03",
                "status": "生成中",
            }
            tab.rh_tasks = [t_muse_gen, t_muse_wait, t_flow_gen]

            # 1st click -> graceful drain stop
            tab.on_rh_stop_run()
            assert tab._rh_draining_stop is True
            assert tab.rh_running is True
            assert t_muse_gen["status"] == "生成中"
            assert t_muse_wait["status"] == "失败"
            assert t_muse_wait["result_msg"] == "已停止(未进入生成)"
            assert t_flow_gen["status"] == "失败"
            assert t_flow_gen["result_msg"] == "已手动停止"
            assert muse_sched.stop_new_launches_only.called
            assert not muse_sched.stop.called
            assert other_sched.stop.called

            assert ("ms_inflight", "stop_tasks", {"graceful": True}) in rpcs
            assert ("ms_idle", "stop_tasks", {"force": True}) in rpcs
            assert ("fl_other", "stop_tasks", {"force": True}) in rpcs

            assert tab.btn_rh_stop.text() == "⏳ 收尾中(强停)"
            assert "#D97706" in tab.btn_rh_stop.styleSheet()

            # No new dispatches / continues / unassigned pulls while draining
            assert tab._try_continue_muse_rolling_client("ms_inflight") is False
            assert tab._pop_next_unallocated_pending_tasks(STORY_PLATFORM_MUSE, 1) == []
            assert tab._count_unassigned_pending_segments_for_platform(STORY_PLATFORM_MUSE) == 0

            # When in-flight task finishes with error while draining -> no retry/reopen, stop completes automatically
            handled = tab._handle_story_task_failure_in_wave([t_muse_gen], "ms_inflight", reason="network", check_done=True)
            assert handled is True
            assert t_muse_gen["status"] == "失败"
            assert "收尾中止" in t_muse_gen["result_msg"]
            assert tab._rh_draining_stop is False
            assert tab.rh_running is False
            assert tab.btn_rh_stop.text() == "✓ 已停止"
        finally:
            tab._muse_wave_scheduler = None
            tab._dola_wave_scheduler = None
            tab.cleanup()


def test_second_click_forces_immediate_stop():
    ps, rpcs = _make_ps(
        clients=[{"client_id": "ms_inflight", "platform": "muse", "status": "busy"}]
    )
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        tab, _ = _make_tab(ws, ps)
        try:
            tab.rh_running = True
            t_muse_gen = {
                "task_id": "m1",
                "batch_id": "ms_b1",
                "cid": "ms_inflight",
                "platform": STORY_PLATFORM_MUSE,
                "segment_name": "SEG_01",
                "status": "生成中",
            }
            tab.rh_tasks = [t_muse_gen]

            tab.on_rh_stop_run()
            assert tab._rh_draining_stop is True
            rpcs.clear()

            # 2nd click while draining -> force stop immediately
            tab.on_rh_stop_run()
            assert tab._rh_draining_stop is False
            assert tab.rh_running is False
            assert t_muse_gen["status"] == "失败"
            assert t_muse_gen["result_msg"] == "已手动停止"
            assert ("ms_inflight", "stop_tasks", {"force": True}) in rpcs
            assert tab.btn_rh_stop.text() == "✓ 已停止"
        finally:
            tab.cleanup()


def test_scheduler_stop_new_launches_only_keeps_active_windows():
    ps, _ = _make_ps()
    with tempfile.TemporaryDirectory() as tmp:
        bm = BrowserManagerModel(Path(tmp))
        sched = BrowserWaveScheduler(bm, ps, owner_label="test_drain_muse")
        try:
            sched.state = sched.RUNNING_WAVE
            sched._rolling_pool = True
            sched._rolling_active = {"p1": {"cid": "ms_1"}}
            sched._rolling_cid_to_pid = {"ms_1": "p1"}
            sched._rolling_launch_queue = [{"id": "p2"}]
            sched._rolling_reserve_profiles = [{"id": "p3"}]
            sched._remaining_profiles = [{"id": "p4"}]
            sched._launch_queue = [{"id": "p5"}]
            sched._replacement_launch_queue = [{"id": "p6"}]
            sched._pending_replacements = [{"tag": "r1"}]
            sched._rolling_launch_timer.start(5000)
            sched._launch_timer.start(5000)

            sched.stop_new_launches_only()

            assert not sched._rolling_launch_timer.isActive()
            assert not sched._launch_timer.isActive()
            assert sched._rolling_launch_queue == []
            assert sched._rolling_reserve_profiles == []
            assert sched._remaining_profiles == []
            assert sched._launch_queue == []
            assert sched._replacement_launch_queue == []
            assert sched._pending_replacements == []
            # Active in-flight window preserved!
            assert sched._rolling_active == {"p1": {"cid": "ms_1"}}
            assert sched._rolling_cid_to_pid == {"ms_1": "p1"}
            assert sched.state == sched.RUNNING_WAVE
        finally:
            sched.stop(silent=True)


def test_manual_fallback_completion_after_restart():
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td) / "ws"
        ws.mkdir()
        pdir = Path(td) / "T100-Demo"
        vdir = pdir / "videos"
        vdir.mkdir(parents=True)
        mp4 = vdir / "SEG_05.mp4"
        mp4.write_bytes(b"\x00" * 20480)

        tab, _ = _make_tab(ws)
        try:
            tab.rh_tasks = []  # Simulates desktop restart with empty in-memory queue
            tab.rh_running = False
            tab.projects = [
                {
                    "name": "T100-Demo",
                    "dir": str(pdir),
                    "segments": [{"name": "SEG_05", "completed": False, "video_path": ""}],
                    "completed_segments": 0,
                    "pending_segments": 1,
                }
            ]
            tab.reload_story_projects = MagicMock()

            tab._on_rh_hosted_event(
                {
                    "type": "hosted_task_status",
                    "client_id": "ms_new",
                    "message": {
                        "platform": "muse",
                        "manual_fallback": True,
                        "status": "success",
                        "batch_id": "",
                        "task_id": "old_task_5",
                        "project_name": "T100-Demo",
                        "project_dir": str(pdir),
                        "segment_name": "SEG_05",
                        "video_filename": "SEG_05.mp4",
                        "saved_path": str(mp4),
                        "target_video_path": str(mp4),
                    },
                }
            )
            assert tab.reload_story_projects.called
        finally:
            tab.cleanup()
