# -*- coding: utf-8 -*-
"""
Unit & headless PyQt6 verification suite for RunningHub Story Video Production:
1. Reference folder scanning (D:/Antigravity/FlowCue/RunningHub 故事视频参考)
2. 2-level story root scanning, completion detection, delete-to-rerun & incomplete JSON export
3. TSV table outline skeleton importer
4. StoryVideoTabWidget headless UI + strict platform isolation from Flow HostedModeWidget + multi-browser dispatch
5. FFmpeg story clip merging (uses synthetic MP4 clips if ffmpeg is available)
"""

import json
import os
import shutil
import subprocess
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
from PyQt6.QtWidgets import QApplication

from models.config_manager import ConfigManager
from models.story_project_model import (
    DEFAULT_RH_MODE,
    DEFAULT_RH_MODEL,
    DEFAULT_RH_RATIO,
    DEFAULT_RH_RESOLUTION,
    RUNNINGHUB_MODELS,
    build_runninghub_tasks_payload,
    build_single_segment_runninghub_payload,
    import_story_outlines_from_tsv,
    scan_story_root,
)
from services.ffmpeg_helper import FFmpegHelper, _SUBPROCESS_FLAGS
from services.plugin_server import PluginServer
from services.story_video_service import merge_story_videos
from views.hosted_mode_widget import HostedModeWidget
from views.story_video_tab import StoryVideoTabWidget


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
        self.cruised_cids = []
        self.located_cids = []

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
        if platform == "runninghub":
            return [c for c in self._clients if c.get("platform") == "runninghub"]
        return [c for c in self._clients if c.get("platform", "flow") != "runninghub"]

    def get_client(self, cid):
        return next((c for c in self._clients if c.get("client_id") == cid), None)

    def send_rpc_action(self, client_id, action, params=None):
        self._seq += 1
        req_id = f"req_{self._seq}"
        self.rpc_calls.append((client_id, action, dict(params or {}), req_id))
        return req_id

    def query_all_clients_points(self, platform=None):
        return len(self.get_online_clients(platform=platform))

    def locate_client(self, client_id, seconds=10):
        self.located_cids.append(client_id)
        return True, "ok"

    def cruise_activate_client(self, client_id):
        self.cruised_cids.append(client_id)
        return True, "ok"

    def set_instance_name(self, client_id, name):
        return f"rename_{client_id}"


class _FakeMainWindow:
    def __init__(self, workspace_dir: Path):
        self.workspace_dir = str(workspace_dir)
        self.config_manager = ConfigManager(workspace_dir)
        self.template_manager = None
        self.detail_widget = None

    def get_all_workspaces(self):
        return []

    def update_plugin_status_ui(self):
        pass


def _make_dummy_img(path: Path, color=(20, 180, 40)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), color).save(path)


def _make_dummy_mp4(path: Path, bytes_len=24 * 1024):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * (bytes_len - 12))


def _pump(app, ms=80):
    deadline = time.time() + ms / 1000.0
    while time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


def test_1_scan_reference_directory():
    ref_dir = Path(r"D:\Antigravity\FlowCue\RunningHub 故事视频参考")
    if not ref_dir.is_dir():
        print("SKIP - Test 1: reference directory missing on disk")
        return

    projects = scan_story_root(ref_dir)
    assert len(projects) == 1
    proj = projects[0]
    segs = proj["segments"]
    assert len(segs) == 8, f"Expected 8 segments, got {len(segs)}"

    expected_durs = [12, 10, 14, 12, 12, 11, 11, 10]
    actual_durs = [s["duration"] for s in segs]
    assert actual_durs == expected_durs, f"Duration mismatch: {actual_durs}"

    for s in segs:
        assert s["prompt"], f"Empty prompt for {s['name']}"
        assert not s["missing_refs"], f"Unexpected missing refs for {s['name']}: {s['missing_refs']}"
        slots = [im["slot"] for im in s["images"]]
        assert slots == list(range(1, len(s["images"]) + 1))
        for im in s["images"]:
            assert f"@image{im['slot']}".lower() in im["name"].lower()

    payload = build_runninghub_tasks_payload(projects, only_incomplete=True)
    assert payload["platform"] == "runninghub"
    assert len(payload["tasks"]) == 8
    t0 = payload["tasks"][0]
    assert t0["model"] == DEFAULT_RH_MODEL
    assert t0["mode"] == DEFAULT_RH_MODE
    assert t0["aspect_ratio"] == DEFAULT_RH_RATIO
    assert t0["resolution"] == DEFAULT_RH_RESOLUTION
    assert len(t0["images"]) == 6
    print("PASS - Test 1: scanned real reference directory (8 segs, exact durations & ordered @image1..N)")


def test_2_two_level_completion_delete_rerun_and_tsv():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "stories"
        created = import_story_outlines_from_tsv(
            root,
            "序号\t任务文件夹名称\t故事大纲\t语言\n"
            "01\t井中求雨\t夫妻祈祷大雨降临。\t葡语\n"
            "02\t生日蛋糕\t女主用心制作惊喜蛋糕。\t葡语\n",
        )
        assert len(created) == 2
        p1 = Path(created[0]["dir"])
        p2 = Path(created[1]["dir"])
        assert (p1 / "story_outline.txt").read_text(encoding="utf-8") == "夫妻祈祷大雨降临。"
        assert p1.name == "01_井中求雨"
        assert p2.name == "02_生日蛋糕"

        # Add 2 segment folders under 01_井中求雨
        s1 = p1 / "01_SEG01_12s_开场"
        s2 = p1 / "02_SEG02_14s_高潮"
        _make_dummy_img(s1 / "@image2_人物A.png")
        _make_dummy_img(s1 / "@image1_场景S1.png")
        (s1 / "prompt.txt").write_text("场景 @image1 中的角色 @image2 本段12秒。", encoding="utf-8")

        _make_dummy_img(s2 / "@image1_场景S2.png")
        (s2 / "prompt.txt").write_text("参考 @image1 结尾。本段14秒。", encoding="utf-8")

        # Mark SEG01 done, leave SEG02 pending
        vid1 = p1 / "videos" / f"{s1.name}.mp4"
        _make_dummy_mp4(vid1)

        projs = scan_story_root(root)
        assert len(projs) == 2
        proj1 = next(p for p in projs if p["name"] == "01_井中求雨")
        assert proj1["completed_segments"] == 1
        assert proj1["total_segments"] == 2
        assert proj1["segments"][0]["images"][0]["slot"] == 1
        assert "@image1" in proj1["segments"][0]["images"][0]["name"]

        # Only incomplete JSON contains SEG02
        payload1 = build_runninghub_tasks_payload([proj1], only_incomplete=True)
        assert [t["segment_name"] for t in payload1["tasks"]] == [s2.name]

        # Delete SEG01 video -> reverts immediately to pending and enters incomplete payload
        vid1.unlink()
        projs2 = scan_story_root(root)
        proj1b = next(p for p in projs2 if p["name"] == "01_井中求雨")
        assert proj1b["completed_segments"] == 0
        payload2 = build_runninghub_tasks_payload([proj1b], only_incomplete=True)
        assert [t["segment_name"] for t in payload2["tasks"]] == [s1.name, s2.name]
        print("PASS - Test 2: TSV skeleton import, completion scan, delete-to-rerun & incomplete JSON filtering")


def test_3_ui_platform_isolation_and_hosted_dispatch(app):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        story_root = tmp_path / "story_root"
        p1 = story_root / "01_蛋糕短剧"
        for n, dur in ((1, 10), (2, 12), (3, 15)):
            sd = p1 / f"SEG0{n}_{dur}s_片段{n}"
            _make_dummy_img(sd / "@image1_bg.png")
            _make_dummy_img(sd / "@image2_role.png")
            (sd / "prompt.txt").write_text(f"在 @image1 中 @image2 动作 {n}。", encoding="utf-8")

        cm = ConfigManager(tmp_path)
        cm.story_root_dir = str(story_root)
        cm.save()

        mixed_clients = [
            {"client_id": "FC-FLOW1", "instance_id": "FC-FLOW1", "email": "flow@example.com", "platform": "flow", "points_known": True, "remaining_points": 50},
            {"client_id": "FC-RH1", "instance_id": "FC-RH1", "email": "rh1@example.com", "platform": "runninghub", "free_quota_available": True, "quota_text": "🎁 今日免费可用 (1次)"},
            {"client_id": "FC-RH2", "instance_id": "FC-RH2", "email": "rh2@example.com", "platform": "runninghub", "free_quota_available": True, "quota_text": "🎁 今日免费可用 (1次)"},
            {"client_id": "FC-RH-USED", "instance_id": "FC-RH-USED", "email": "used@example.com", "platform": "runninghub", "free_quota_available": False, "quota_text": "⛔ 今日已用完"},
        ]
        srv = _FakePluginServer(mixed_clients)
        mw = _FakeMainWindow(tmp_path)
        hosted_flow = HostedModeWidget(srv, mw)
        story_tab = StoryVideoTabWidget(srv, cm, mw)
        try:
            assert DEFAULT_RH_MODEL == "Minimax H3-RH Enhanced"
            assert DEFAULT_RH_RESOLUTION == "1080p"
            assert RUNNINGHUB_MODELS == ["Minimax H3-RH Enhanced"]
            assert story_tab.combo_rh_model.currentText() == DEFAULT_RH_MODEL
            assert story_tab.combo_rh_mode.currentText() == DEFAULT_RH_MODE
            assert story_tab.combo_rh_ratio.currentText() == DEFAULT_RH_RATIO
            assert story_tab.combo_rh_res.currentText() == "1080p"
            assert story_tab.spin_rh_per_browser.value() == 1

            # Verify one-time legacy 768p -> 1080p ConfigManager migration (while respecting later explicit changes)
            mig_dir = tmp_path / "mig_cfg"
            mig_dir.mkdir(parents=True, exist_ok=True)
            (mig_dir / ".app_config.json").write_text(json.dumps({"rh_resolution": "768p", "rh_model": "Seedance 2.5"}), encoding="utf-8")
            cm_mig = ConfigManager(mig_dir)
            assert cm_mig.rh_resolution == "1080p", f"Expected legacy 768p migration to 1080p, got {cm_mig.rh_resolution}"
            assert cm_mig.rh_model == "Minimax H3-RH Enhanced"
            cm_mig.rh_resolution = "768p"
            cm_mig.save()
            cm_mig2 = ConfigManager(mig_dir)
            assert cm_mig2.rh_resolution == "768p", "Explicit post-migration user choice must persist"

            # Strict client isolation between Flow & RunningHub
            assert [c["client_id"] for c in hosted_flow._clients()] == ["FC-FLOW1"]
            assert [c["client_id"] for c in story_tab._rh_clients()] == ["FC-RH1", "FC-RH2", "FC-RH-USED"]

            story_tab.reload_story_projects()
            assert len(story_tab.projects) == 1
            assert len(story_tab.projects[0]["segments"]) == 3

            # Single-segment JSON builder + copy button produces strictly 1 task at 1080p
            single_p = build_single_segment_runninghub_payload(story_tab.projects[0], story_tab.projects[0]["segments"][0], defaults=story_tab._current_rh_defaults())
            assert len(single_p["tasks"]) == 1
            assert single_p["tasks"][0]["resolution"] == "1080p"
            copied_p = story_tab.on_copy_single_segment_json(story_tab.projects[0]["segments"][0], 0)
            assert copied_p and len(copied_p["tasks"]) == 1
            assert not story_tab.lbl_copy_banner.isHidden()

            # Real PluginServer origin allowlist & isolation checks
            ps = PluginServer()
            assert ps._is_allowed_origin("https://www.runninghub.ai") is True
            assert ps._is_allowed_origin("https://runninghub.cn") is False

            # Default 1 task per browser: 3 incomplete segments + 2 eligible browsers (skipping FC-RH-USED) -> strictly 2 tasks (1 each)
            story_tab.on_rh_allocate(all_checked=False)
            assert [t["cid"] for t in story_tab.rh_tasks] == ["FC-RH1", "FC-RH2"]

            # Increasing spin_rh_per_browser to 2 allows 3rd segment across eligible browsers (still skipping FC-RH-USED)
            story_tab.spin_rh_per_browser.setValue(2)
            story_tab.on_rh_allocate(all_checked=False)
            assert [t["cid"] for t in story_tab.rh_tasks] == ["FC-RH1", "FC-RH2", "FC-RH1"]
            story_tab.spin_rh_per_browser.setValue(1)
            story_tab.on_rh_allocate(all_checked=False)

            story_tab.on_rh_start_run()
            assert story_tab.rh_running is True
            # Strict 1-by-1 sequential submission: ONLY FC-RH1 receives run_tasks initially!
            assert [c[0] for c in srv.rpc_calls] == ["FC-RH1"]
            rh1_task = next(t for t in story_tab.rh_tasks if t["cid"] == "FC-RH1")
            rh2_task = next(t for t in story_tab.rh_tasks if t["cid"] == "FC-RH2")
            assert story_tab._rh_submitting_batch_id == rh1_task["batch_id"]
            assert rh1_task["status"] == "已发送"
            assert rh2_task["status"] == "待发送"

            # Worker accepts FC-RH1 -> status enters '上传提交中', lock still held (FC-RH2 still waiting!)
            srv.rpc_response_signal.emit({
                "client_id": "FC-RH1",
                "message": {"action": "run_tasks_response", "success": True, "data": {"batch_id": rh1_task["batch_id"]}},
            })
            _pump(app, 50)
            assert rh1_task["status"] == "上传提交中"
            assert [c[0] for c in srv.rpc_calls] == ["FC-RH1"]

            # Worker sends prompt & images ('submitted') BEFORE cloud MP4 completes -> releases lock & dispatches FC-RH2!
            srv.hosted_event_signal.emit({
                "client_id": "FC-RH1",
                "type": "hosted_task_status",
                "message": {"platform": "runninghub", "batch_id": rh1_task["batch_id"], "status": "submitted", "message": "已发送成功"},
            })
            _pump(app, 950)
            assert rh1_task["status"] == "生成中", "FC-RH1 stays rendering in cloud after submit"
            assert [c[0] for c in srv.rpc_calls] == ["FC-RH1", "FC-RH2"], "FC-RH2 must be dispatched as soon as FC-RH1 is submitted"
            assert story_tab._rh_submitting_batch_id == rh2_task["batch_id"]

            # FC-RH2 submits, then completes & downloads MP4 (while FC-RH1 can still be generating or finish)
            srv.hosted_event_signal.emit({
                "client_id": "FC-RH2",
                "type": "hosted_task_status",
                "message": {"platform": "runninghub", "batch_id": rh2_task["batch_id"], "status": "submitted", "message": "已发送成功"},
            })
            _pump(app, 50)
            assert story_tab._rh_submitting_batch_id is None

            with patch("services.story_video_service.download_story_video", side_effect=lambda url, target: (_make_dummy_mp4(target), (True, str(target)))[1]):
                srv.hosted_event_signal.emit({
                    "client_id": "FC-RH2",
                    "type": "hosted_batch_finished",
                    "message": {
                        "platform": "runninghub",
                        "batch_id": rh2_task["batch_id"],
                        "results": [{"status": "success", "video_url": "https://rh-hk-images.xiaoyaoyou.com/out/seg2.mp4"}],
                    },
                })
                _pump(app, 250)

            assert Path(rh2_task["target_video_path"]).is_file()
            assert rh2_task["status"] == "完成"
            assert "FC-RH2" in story_tab._rh_used_cids, "Completed 1-shot browser must be marked used for today"

            # Disconnect advance test: stop current queue, mark rh1 failed/re-run, simulate FC-RH1 disconnect while submitting
            story_tab.on_rh_stop_run()
            assert story_tab.rh_running is False
            story_tab._rh_used_cids.discard("FC-RH2")
            srv.rpc_calls.clear()
            story_tab.on_rh_allocate(all_checked=False)
            story_tab.on_rh_start_run()
            assert len(srv.rpc_calls) == 1
            first_cid = srv.rpc_calls[0][0]
            srv.client_disconnected_signal.emit(first_cid)
            _pump(app, 650)
            assert len(srv.rpc_calls) == 2 and srv.rpc_calls[1][0] != first_cid, "Disconnect during submit must release lock and advance to next task"
            story_tab.on_rh_stop_run()
            print("PASS - Test 3: StoryVideoTabWidget 1080p defaults, sequential 1-by-1 submission advance & isolation")
        finally:
            story_tab.cleanup()
            story_tab.deleteLater()
            hosted_flow.deleteLater()
            _pump(app, 30)


def test_4_ffmpeg_story_merge():
    ffmpeg = FFmpegHelper.get_ffmpeg_path()
    if not ffmpeg:
        print("SKIP - Test 4: FFmpeg binary not present in test environment")
        return

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        c1 = tmp_path / "clip1.mp4"
        c2 = tmp_path / "clip2.mp4"
        out = tmp_path / "merged.mp4"
        for src_expr, dest in (("testsrc2=s=160x284:d=1.5:r=24", c1), ("mandelbrot=s=160x284:r=24", c2)):
            r = subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", src_expr, "-t", "1.5",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(dest),
                ],
                capture_output=True,
                creationflags=_SUBPROCESS_FLAGS,
            )
            assert r.returncode == 0, f"failed to generate synthetic clip: {r.stderr}"
            assert dest.stat().st_size > 10 * 1024, f"synthetic clip unexpectedly small: {dest.stat().st_size}"

        ok, msg = merge_story_videos([c1, c2], out)
        assert ok, f"merge failed: {msg}"
        assert out.is_file() and out.stat().st_size > 10 * 1024
        print("PASS - Test 4: FFmpeg story video concat merge succeeded")


def test_5_plugin_server_cross_platform_and_reset_id():
    class _SignalSlot:
        def disconnect(self):
            pass

    class _FakeSocket:
        def __init__(self):
            self.sent = []
            self.disconnected = _SignalSlot()

        def sendTextMessage(self, text):
            self.sent.append(json.loads(text))

    srv = PluginServer()

    def _register(sock, payload):
        srv.clients[sock] = {
            "client_id": f"Worker_{len(srv.clients) + 1}",
            "email": "",
            "name": "浏览器",
            "remaining_points": 0,
            "points_known": False,
            "points_updated_at": None,
            "status": "low_points",
            "socket": sock,
            "current_batch": None,
            "profile": "",
        }
        srv.on_message_received(sock, json.dumps(payload))
        return srv.clients[sock]

    # 1) Same browser (FC-SAME1, SESS1): Flow connects first, then RunningHub connects
    sock_flow = _FakeSocket()
    info_flow = _register(sock_flow, {
        "type": "online", "platform": "flow", "instance_id": "FC-SAME1",
        "browser_session": "SESS1", "email": "a@flow.test", "credits": 40,
    })
    sock_rh1 = _FakeSocket()
    info_rh1 = _register(sock_rh1, {
        "type": "online", "platform": "runninghub", "instance_id": "FC-SAME1",
        "browser_session": "SESS1", "email": "a@rh.test", "free_quota_available": True,
    })
    assert info_flow["client_id"] == "FC-SAME1"
    assert info_flow["secondary_tab"] is False
    assert info_rh1["client_id"] == "FC-SAME1@rh"
    assert info_rh1["secondary_tab"] is False, "RunningHub tab in same browser must NOT be marked secondary_tab behind Flow"

    assert [c["client_id"] for c in srv.get_online_clients(platform="flow")] == ["FC-SAME1"]
    assert [c["client_id"] for c in srv.get_online_clients(platform="runninghub")] == ["FC-SAME1@rh"]

    # 2) Same browser opens a 2nd RunningHub tab -> marked secondary_tab, then promoted when primary disconnects
    sock_rh2 = _FakeSocket()
    info_rh2 = _register(sock_rh2, {
        "type": "online", "platform": "runninghub", "instance_id": "FC-SAME1",
        "browser_session": "SESS1", "email": "a@rh.test", "free_quota_available": True,
    })
    assert info_rh2["client_id"] == "FC-SAME1@rh#2"
    assert info_rh2["secondary_tab"] is True

    srv.on_client_disconnected(sock_rh1)
    assert info_rh2["client_id"] == "FC-SAME1@rh"
    assert info_rh2["secondary_tab"] is False
    assert info_flow["client_id"] == "FC-SAME1"

    # 3) Cloned browser profile (same FC-SAME1, DIFFERENT session SESS2) -> receives reset_instance_id
    sock_clone = _FakeSocket()
    info_clone = _register(sock_clone, {
        "type": "online", "platform": "runninghub", "instance_id": "FC-SAME1",
        "browser_session": "SESS2", "email": "clone@rh.test",
    })
    assert any(m.get("action") == "reset_instance_id" for m in sock_clone.sent)
    assert "instance_id" not in info_clone
    # Clone reconnects after regenerating FC-NEW02
    srv.on_client_disconnected(sock_clone)
    sock_clone2 = _FakeSocket()
    info_clone2 = _register(sock_clone2, {
        "type": "online", "platform": "runninghub", "instance_id": "FC-NEW02",
        "browser_session": "SESS2", "email": "clone@rh.test", "free_quota_available": True,
    })
    assert info_clone2["client_id"] == "FC-NEW02@rh"
    assert info_clone2["secondary_tab"] is False

    # 4) Reverse order: RunningHub connects FIRST, Flow connects SECOND in same browser FC-REV1
    sock_rev_rh = _FakeSocket()
    info_rev_rh = _register(sock_rev_rh, {
        "type": "online", "platform": "runninghub", "instance_id": "FC-REV1",
        "browser_session": "SESS3",
    })
    sock_rev_flow = _FakeSocket()
    info_rev_flow = _register(sock_rev_flow, {
        "type": "online", "platform": "flow", "instance_id": "FC-REV1",
        "browser_session": "SESS3",
    })
    assert info_rev_rh["client_id"] == "FC-REV1@rh" and info_rev_rh["secondary_tab"] is False
    assert info_rev_flow["client_id"] == "FC-REV1" and info_rev_flow["secondary_tab"] is False
    print("PASS - Test 5: PluginServer isolates Flow vs RunningHub primary tabs and resets cloned profiles")


def test_6_rh_auto_cruise_and_review_edit_notes(app):
    from PyQt6.QtGui import QGuiApplication
    from models.story_edit_notes import (
        build_ai_edit_brief_markdown,
        build_batch_asset_brief_markdown,
        get_project_review_summary,
        load_project_edit_notes,
        save_project_edit_notes,
        set_asset_note,
        set_segment_note,
    )
    from models.story_project_model import scan_project_assets, scan_story_project
    from views.story_asset_review_dialog import StoryAssetReviewDialog

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        story_root = tmp_path / "story_root"
        p1 = story_root / "01_教堂神迹"
        s1 = p1 / "01_SEG01_10s_开场"
        s2 = p1 / "02_SEG02_12s_讲道"
        for sd in (s1, s2):
            _make_dummy_img(sd / "@image1_bg.png")
            (sd / "prompt.txt").write_text("参考 @image1 画面。", encoding="utf-8")
        _make_dummy_img(p1 / "bg.png")
        _make_dummy_img(s2 / "@image2_robe.png")

        # Put a clip into 返修/ and verify scan_story_project ignores 返修/ as a segment folder
        rework_dir = p1 / "返修"
        _make_dummy_mp4(rework_dir / "00_old_clip.mp4")

        vid1 = p1 / "videos" / "01_开场.mp4"
        vid2 = p1 / "videos" / "02_讲道.mp4"
        _make_dummy_mp4(vid1)
        _make_dummy_mp4(vid2)

        scanned_p1 = scan_story_project(p1)
        assert scanned_p1["total_segments"] == 2, f"返修/ folder must be excluded from segments, got {scanned_p1['total_segments']}"

        # Verify project asset scanner deduplicates identical bg.png copies while preserving distinct @image2_robe.png
        assets_p1 = scan_project_assets(p1, segments=scanned_p1["segments"])
        asset_keys = [a["key"] for a in assets_p1]
        assert "bg.png" in asset_keys and "robe.png" in asset_keys
        bg_asset = next(a for a in assets_p1 if a["key"] == "bg.png")
        assert len(bg_asset["paths"]) == 3, f"Expected root + s1 + s2 paths for bg.png, got {bg_asset['paths']}"

        # Also create second story project for multi-task batch asset brief test
        p2 = story_root / "02_海上风暴"
        p2_s1 = p2 / "01_SEG01_10s_起航"
        _make_dummy_img(p2_s1 / "@image1_boat.png")
        (p2_s1 / "prompt.txt").write_text("参考 @image1 帆船。", encoding="utf-8")

        # 1) Pure model CRUD: Edit Note vs Rework Mode & Rework Gate
        notes = load_project_edit_notes(p1, "01_教堂神迹")
        set_segment_note(notes, s1.name, note_mode="edit", edit_note="前1秒略微加速，末尾保留人物点头动作")
        set_segment_note(notes, s2.name, note_mode="rework", rework_note="第2张参考图神父长袍穿帮，需重生图并改近景缓慢推镜")
        notes["global_note"] = "西班牙教堂暖色调统一，禁止 BGM 与字幕"
        save_project_edit_notes(p1, notes)

        summary_rework = get_project_review_summary(scanned_p1, load_project_edit_notes(p1))
        assert summary_rework["stage"] == "rework"
        assert summary_rework["can_enter_editing"] is False
        assert len(summary_rework["rework_segments"]) == 1
        assert summary_rework["rework_segments"][0]["rework_target_path"].endswith("/返修/02_讲道.mp4")

        md_rework = build_ai_edit_brief_markdown(scanned_p1, notes)
        assert "暂禁进入剪辑" in md_rework
        assert "返修/" in md_rework and "02_讲道.mp4" in md_rework
        assert "神父长袍穿帮" in md_rework

        # 2) ConfigManager cruise defaults & persistence + UI Cruise + Redesigned Review Workbench
        cfg_dir = tmp_path / "cfg"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        cm = ConfigManager(cfg_dir)
        assert cm.rh_cruise_dwell == 1.5
        assert cm.rh_cruise_interval == 5.0
        assert cm.rh_auto_cruise is True
        cm.story_root_dir = str(story_root)
        cm.rh_cruise_dwell = 2.0
        cm.rh_cruise_interval = 8.0
        cm.rh_auto_cruise = False
        cm.save()
        cm2 = ConfigManager(cfg_dir)
        assert cm2.rh_cruise_dwell == 2.0
        assert cm2.rh_cruise_interval == 8.0
        assert cm2.rh_auto_cruise is False

        srv = _FakePluginServer([
            {"client_id": "FC-RH1", "instance_id": "FC-RH1", "platform": "runninghub", "secondary_tab": False, "free_quota_available": True},
            {"client_id": "FC-RH2", "instance_id": "FC-RH2", "platform": "runninghub", "secondary_tab": False, "free_quota_available": True},
        ])
        mw = _FakeMainWindow(tmp_path / "ws")
        mw.config_manager = cm2
        story_tab = StoryVideoTabWidget(srv, cm2, main_window=mw)
        try:
            assert story_tab.right_tabs.count() == 3
            assert story_tab.spin_rh_cruise_dwell.value() == 2.0
            assert story_tab.spin_rh_cruise_interval.value() == 8.0
            assert story_tab.spin_rh_cruise_interval_inline.value() == 8.0
            assert story_tab.chk_rh_auto_cruise.isChecked() is False

            # Inline interval spinbox syncs bidirectionally up to 180.0 min and persists
            story_tab.spin_rh_cruise_interval_inline.setValue(90.0)
            assert story_tab.spin_rh_cruise_interval.value() == 90.0
            cm3 = ConfigManager(cfg_dir)
            assert cm3.rh_cruise_interval == 90.0
            story_tab.spin_rh_cruise_interval.setValue(8.0)
            assert story_tab.spin_rh_cruise_interval_inline.value() == 8.0

            # Cruise defers while _rh_submitting_batch_id is active, then prioritizes '生成中' clients
            story_tab.rh_running = True
            story_tab.rh_tasks = [
                {"task_id": "t1", "cid": "FC-RH1", "iid": "FC-RH1", "status": "生成中", "project_name": "P", "segment_name": "S1", "duration": 10, "images": []},
                {"task_id": "t2", "cid": "FC-RH2", "iid": "FC-RH2", "status": "待发送", "project_name": "P", "segment_name": "S2", "duration": 10, "images": []},
            ]
            story_tab._refresh_rh_clients()

            # Double-clicking a row in tbl_rh_browsers or tbl_rh_tasks jumps/locates that browser (like Flow Hosted)
            story_tab._on_rh_browser_double_clicked(0, 1)
            story_tab._on_rh_task_double_clicked(1, 4)
            assert srv.located_cids == ["FC-RH1", "FC-RH2"], f"Double-click jump mismatch: {srv.located_cids}"

            story_tab._rh_submitting_batch_id = "rh_busy_1"
            story_tab.start_rh_cruise(loop=True, wait_first=False)
            assert srv.cruised_cids == [], "cruise MUST defer while sequential submission lock is held"
            assert "避让" in story_tab.lbl_rh_cruise_status.text()

            story_tab._rh_submitting_batch_id = None
            story_tab._rh_cruise_step()
            assert srv.cruised_cids == ["FC-RH1"], f"loop cruise must prioritize active generating client, got {srv.cruised_cids}"

            # Multi-round continuous loop: queue finishes Round 1 -> enters wait -> deadline triggers Round 2
            story_tab._rh_cruise_step()
            assert story_tab._rh_cruise_wait_timer.isActive() is True
            assert story_tab._rh_cruise_round_num == 1
            story_tab._rh_cruise_next_deadline = time.time() - 1.0
            story_tab._rh_cruise_wait_tick()
            assert story_tab._rh_cruise_round_num == 2
            assert len(srv.cruised_cids) == 2

            # WebSocket disconnect during '生成中' MUST NOT mark task failed/disconnected or stop loop cruise
            story_tab._on_rh_client_disconnected("FC-RH1")
            assert story_tab.rh_tasks[0]["status"] == "生成中"
            assert story_tab._rh_cruise_active is True
            story_tab._refresh_rh_clients()
            assert story_tab.rh_tasks[0].get("_reconnecting") is not True

            # Auto-stop non-manual cruise once all tasks complete
            for t in story_tab.rh_tasks:
                t["status"] = "完成"
            story_tab._check_rh_all_done()
            assert story_tab._rh_cruise_active is False
            assert story_tab.btn_rh_cruise_stop.isEnabled() is False

            # Manual continuous loop cruise keeps running across rounds even when all tasks are done until stopped
            srv.cruised_cids.clear()
            story_tab.start_rh_cruise(loop=True, wait_first=False, manual=True)
            assert story_tab._rh_cruise_active is True and story_tab._rh_cruise_round_num == 1
            story_tab._rh_cruise_step()
            story_tab._rh_cruise_step()
            assert story_tab._rh_cruise_wait_timer.isActive() is True
            story_tab._rh_cruise_next_deadline = time.time() - 1.0
            story_tab._rh_cruise_wait_tick()
            assert story_tab._rh_cruise_round_num == 2
            story_tab.stop_rh_cruise("⏹ 测试结束")
            assert story_tab._rh_cruise_active is False

            # Reload story projects -> open Seg 1 in redesigned Review Tab (Tab 3)
            story_tab.reload_story_projects()
            story_tab.open_segment_in_review_tab(0)
            assert story_tab.right_tabs.currentWidget() is story_tab.review_widget

            rw = story_tab.review_widget
            # Timeline controls removed completely
            assert not hasattr(rw, "timeline_bar")
            assert not hasattr(rw, "tbl_markers")
            # Numbered segment grid tiles exist
            assert len(rw._seg_tile_buttons) == 2
            assert rw.chk_auto_next.isChecked() is True
            # Tab 1 badges reflect rework & edit notes (col 5 = 视频状态)
            assert "✂️ 已备注" in story_tab.tbl_segments.item(0, 5).text()
            assert "🔁 返修" in story_tab.tbl_segments.item(1, 5).text()
            assert not rw.lbl_rework_gate.isHidden()
            assert "返修" in rw.btn_copy_brief.text()

            # Auto-next playable clip advances cleanly from seg 0 to seg 1
            assert rw.advance_to_next_playable(autoplay=False) is True
            assert rw._current_idx == 1

            # Copy rework brief -> verify Rework Gate content + clipboard
            out_md_path, md_text = rw.on_copy_ai_brief()
            assert out_md_path and out_md_path.is_file()
            assert "暂禁进入剪辑" in md_text
            assert "神父长袍穿帮" in md_text
            cb = QGuiApplication.clipboard()
            if cb:
                assert "暂禁进入剪辑" in cb.text()

            # Clear rework on seg 2 -> gate lifts & brief switches to Edit stage
            rw.set_current_segment_remark("edit", "衔接自然淡入即可")
            _pump(app, 50)
            assert rw.lbl_rework_gate.isHidden()
            assert "剪辑" in rw.btn_copy_brief.text()
            _, edit_md = rw.on_copy_ai_brief()
            assert "可直接进入后期剪辑" in edit_md
            assert "前1秒略微加速" in edit_md
            assert "衔接自然淡入即可" in edit_md
            assert "merged/01_教堂神迹_AI精剪成片.mp4" in edit_md

            # Multi-project All-Assets Review Popup & Batch Copy Brief
            dlg = StoryAssetReviewDialog(story_root, current_project_dir=str(p1), parent=story_tab)
            try:
                assert dlg.select_project_by_dir(p1) is True
                dlg.select_asset_by_key("bg.png")
                dlg.save_current_asset_note(note_override="把教堂石柱光影调暖一些")

                assert dlg.select_project_by_dir(p2) is True
                dlg.select_asset_by_key("boat.png")
                dlg.save_current_asset_note(note_override="帆船风帆颜色改为深棕色")

                batch_md_path, batch_md = dlg.on_copy_all_projects_brief()
                assert batch_md_path and batch_md_path.is_file()
                assert "共 2 个任务 · 2 张待改资产" in batch_md
                assert "把教堂石柱光影调暖一些" in batch_md
                assert "帆船风帆颜色改为深棕色" in batch_md
                if cb:
                    assert "共 2 个任务 · 2 张待改资产" in cb.text()
            finally:
                dlg.close()
                dlg.deleteLater()

            # Deleting video releases player handles safely without Windows PermissionError
            rw.release_media()
            vid1.unlink()
            assert not vid1.exists()
        finally:
            story_tab.cleanup()
            story_tab.close()
    print("PASS - Test 6: RunningHub auto-cruise, redesigned review workbench & multi-task asset review dialog")


def test_7_clean_numbered_names_and_range_resume():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import re
    import threading
    from models.story_project_model import build_clean_video_stem, scan_story_project
    from services.story_video_service import adopt_downloaded_videos_for_project, download_story_video

    # 1) Clean numbered stems
    assert build_clean_video_stem("EP01_SC01_SEG01_0-12s_12s_男孩入教堂被驱赶神父安抚", 1) == "01_男孩入教堂被驱赶神父安抚"
    assert build_clean_video_stem("EP01_SC01_SEG02_12-23s_11s_神父讲道显化小天使", 2) == "02_神父讲道显化小天使"
    assert build_clean_video_stem("03_直接片尾口播", 3) == "03_直接片尾口播"
    assert build_clean_video_stem("EP01_SC01_SEG04_36-49s_13s", 4) == "04_EP01_SC01_SEG04_36-49s_13s"

    # 2) Scan + legacy compat + adopt into clean numbered target
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        proj_dir = root / "01_教堂祈祷"
        seg1 = proj_dir / "EP01_SC01_SEG01_0-12s_12s_男孩入教堂"
        seg2 = proj_dir / "EP01_SC01_SEG02_12-23s_11s_圣坛祈祷"
        seg1.mkdir(parents=True)
        seg2.mkdir(parents=True)
        (seg1 / "p.txt").write_text("seg1", encoding="utf-8")
        (seg2 / "p.txt").write_text("seg2", encoding="utf-8")

        # Legacy filename already in videos/ counts as completed
        legacy_mp4 = proj_dir / "videos" / "EP01_SC01_SEG01_0-12s_12s_男孩入教堂.mp4"
        _make_dummy_mp4(legacy_mp4)

        scanned = scan_story_project(proj_dir)
        assert scanned["segments"][0]["completed"] is True
        assert scanned["segments"][0]["clean_stem"] == "01_男孩入教堂"
        assert scanned["segments"][1]["clean_stem"] == "02_圣坛祈祷"
        assert scanned["segments"][1]["video_filename"] == "02_圣坛祈祷.mp4"
        assert Path(scanned["segments"][1]["target_video_path"]).name == "02_圣坛祈祷.mp4"

        dl_dir = root / "Downloads"
        (dl_dir / "FlowCue_Story" / "01_教堂祈祷").mkdir(parents=True)
        _make_dummy_mp4(dl_dir / "FlowCue_Story" / "01_教堂祈祷" / "02_圣坛祈祷.mp4")
        moved, names = adopt_downloaded_videos_for_project(scanned, [dl_dir])
        assert moved == 1 and names == ["02_圣坛祈祷.mp4"]
        assert (proj_dir / "videos" / "02_圣坛祈祷.mp4").is_file()

        # 3) HTTP 206 Range resume + partial retry test
        payload = (b"\x00\x00\x00\x18ftypmp42" + (b"R" * 65536))
        split_at = 32768
        seen_ranges = []

        class _RangeHandler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_GET(self):
                rng = self.headers.get("Range")
                seen_ranges.append(rng)
                if not rng:
                    # 1st attempt: advertise total Content-Length and intentionally cut stream early
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload[:split_at])
                    self.wfile.flush()
                    return
                m = re.match(r"bytes=(\d+)-", rng)
                start = int(m.group(1)) if m else 0
                rest = payload[start:]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
                self.send_header("Content-Length", str(len(rest)))
                self.end_headers()
                self.wfile.write(rest)
                self.wfile.flush()

        srv = HTTPServer(("127.0.0.1", 0), _RangeHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            out_file = tmp_path_out = root / "resumed.mp4"
            ok, msg = download_story_video(f"http://127.0.0.1:{srv.server_port}/clip.mp4", out_file, timeout=10, max_retries=3, allow_loopback=True)
            assert ok, f"Range resume download failed: {msg}"
            assert tmp_path_out.read_bytes() == payload
            assert any(r and r.startswith(f"bytes={split_at}-") for r in seen_ranges), f"Expected Range resume header, got {seen_ranges}"
        finally:
            srv.shutdown()
            srv.server_close()

    print("PASS - Test 7: Clean numbered filenames, legacy compat & HTTP 206 Range resume download")


def test_8_manual_download_request_rpc_and_ack(app):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading
    from views.story_video_tab import StoryVideoTabWidget

    payload = b"\x00\x00\x00\x18ftypmp42" + (b"M" * 40960)

    class _SimpleMp4Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            self.wfile.flush()

    http_srv = HTTPServer(("127.0.0.1", 0), _SimpleMp4Handler)
    th_http = threading.Thread(target=http_srv.serve_forever, daemon=True)
    th_http.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            story_root = tmp_path / "story_root"
            proj_dir = story_root / "01_测试手动直下"
            seg_dir = proj_dir / "EP01_SC01_SEG01_0-12s_12s_手点下载测试"
            _make_dummy_img(seg_dir / "@image1_bg.png")
            (seg_dir / "prompt.txt").write_text("画面中 @image1 测试。", encoding="utf-8")

            cm = ConfigManager(tmp_path)
            cm.story_root_dir = str(story_root)
            cm.save()

            srv = _FakePluginServer([
                {"client_id": "FC-RH-MAN", "instance_id": "FC-RH-MAN", "platform": "runninghub", "secondary_tab": False},
            ])
            mw = _FakeMainWindow(tmp_path)
            from unittest.mock import patch as _patch
            import services.story_video_service as _svs
            _orig_dl = _svs.download_story_video
            story_tab = StoryVideoTabWidget(srv, cm, main_window=mw)
            try:
                assert story_tab.rh_tasks == []
                target_out = proj_dir / "videos" / "01_手点下载测试.mp4"
                with _patch.object(
                    _svs,
                    "download_story_video",
                    side_effect=lambda *a, **kw: _orig_dl(*a, allow_loopback=True, **kw),
                ):
                    srv.hosted_event_signal.emit({
                        "client_id": "FC-RH-MAN",
                        "type": "manual_download_request",
                        "message": {
                            "platform": "runninghub",
                            "request_id": "rh_dl_test1",
                            "task_id": "01_测试手动直下::01_手点下载测试",
                            "project_name": "01_测试手动直下",
                            "video_filename": "01_手点下载测试.mp4",
                            "target_video_path": str(target_out),
                            "video_url": f"http://127.0.0.1:{http_srv.server_port}/01.mp4",
                        },
                    })
                    deadline = time.time() + 10.0
                    while time.time() < deadline and not target_out.is_file():
                        _pump(app, 60)
                    _pump(app, 120)

                assert target_out.is_file() and target_out.read_bytes() == payload
                ack_calls = [c for c in srv.rpc_calls if c[1] == "manual_download_ack"]
                mark_calls = [c for c in srv.rpc_calls if c[1] == "mark_task_downloaded"]
                assert len(ack_calls) == 1 and ack_calls[0][2].get("accepted") is True
                assert len(mark_calls) == 1 and mark_calls[0][2].get("task_id") == "01_测试手动直下::01_手点下载测试"
            finally:
                story_tab.cleanup()
                story_tab.deleteLater()
                _pump(app, 30)
    finally:
        http_srv.shutdown()
        http_srv.server_close()
    print("PASS - Test 8: RunningHub manual_download_request RPC direct desktop download & ack")


def test_9_review_workbench_compact_tiles_first_frame_and_autopause(app: QApplication):
    import cv2
    import numpy as np
    from PyQt6.QtCore import QEvent, QPointF, Qt
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtMultimedia import QMediaPlayer
    from views.story_review_widget import StoryReviewWidget

    with tempfile.TemporaryDirectory() as tmp:
        proj_dir = Path(tmp) / "01_紧凑格子与首帧测试"
        vid_dir = proj_dir / "videos"
        vid_dir.mkdir(parents=True)

        # Create a real non-black MP4 video for segment 01
        mp4_1 = vid_dir / "01_seg01.mp4"
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(str(mp4_1), fourcc, 10.0, (160, 120))
        assert writer.isOpened(), "Failed to create synthetic test MP4"
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        frame[:, :] = (40, 140, 230)  # bright orange/blue BGR frame (non-black)
        for _ in range(5):
            writer.write(frame)
        writer.release()
        assert mp4_1.is_file() and mp4_1.stat().st_size > 1024

        segs = []
        for i in range(1, 18):
            segs.append({
                "name": f"EP01_SC01_SEG{i:02d}",
                "video_path": str(mp4_1) if i == 1 else "",
            })
        proj = {"name": proj_dir.name, "dir": str(proj_dir), "segments": segs}

        rw = StoryReviewWidget()
        rw.resize(920, 620)
        try:
            rw.set_project(proj, initial_seg_index=0)
            _pump(app, 60)

            # 1) 17 uniform 36x32 compact tiles with tight <=3px seams & unclipped digits 1..17
            assert len(rw._seg_tile_buttons) == 17
            assert rw.tiles_layout.horizontalSpacing() <= 3
            assert rw.tiles_layout.verticalSpacing() <= 3
            for idx_num in (1, 5, 11, 12, 13, 17):
                btn = rw._seg_tile_buttons[idx_num - 1]
                assert btn.text() == str(idx_num), btn.text()
                assert "padding: 0px;" in btn.styleSheet()
                assert "min-width: 36px;" in btn.styleSheet()
                assert "min-height: 32px;" in btn.styleSheet()
                assert btn.width() >= 34 and btn.height() >= 30, (idx_num, btn.size())

            # 2) First-frame preview is displayed immediately instead of black video surface
            assert not rw.lbl_first_frame.isHidden(), "lbl_first_frame should be visible when video is loaded idle"
            pix = rw.lbl_first_frame.pixmap()
            assert pix is not None and not pix.isNull(), "First frame pixmap should not be null"
            if rw._video_widget is not None:
                assert rw._video_widget.isHidden(), "_video_widget must stay hidden until play starts"

            # 3) Auto-pause when clicking into edit/remark panel or global note
            pause_calls = []

            class _FakePlayingPlayer:
                def playbackState(self):
                    return QMediaPlayer.PlaybackState.PlayingState

                def pause(self):
                    pause_calls.append("paused")

                def stop(self):
                    pass

                def setSource(self, _u):
                    pass

            real_player = rw._player
            rw._player = _FakePlayingPlayer()
            try:
                ev_seg = QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    QPointF(10, 10),
                    QPointF(10, 10),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
                QApplication.sendEvent(rw.txt_seg_note.viewport(), ev_seg)
                assert len(pause_calls) == 1

                ev_glob = QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    QPointF(10, 10),
                    QPointF(10, 10),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
                QApplication.sendEvent(rw.txt_global_note.viewport(), ev_glob)
                assert len(pause_calls) == 2

                rw._on_mode_button_clicked("edit")
                assert len(pause_calls) == 3
            finally:
                rw._player = real_player

            # 4) Release media & ensure MP4 is NOT locked on Windows
            rw.release_media()
            assert rw.lbl_first_frame.isHidden()
            mp4_1.unlink()
            assert not mp4_1.exists()
        finally:
            rw.cleanup()
            rw.deleteLater()
            _pump(app, 30)

    print("PASS - Test 9: Compact unclipped segment tiles, first-frame preview & edit-panel auto-pause")


def test_10_rh_not_logged_in_skip_and_browser_manager_tagging(app):
    """故事视频托管：RunningHub 未登录浏览器在分配/派发/RPC报错各环节均直接跳过，并在浏览器管理持久标注「未登录」。"""
    from models.browser_manager_model import BrowserManagerModel
    from services.plugin_server import PluginServer

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        story_root = tmp_path / "story_root"
        proj = story_root / "01_TestStory"
        seg1 = proj / "EP01_SC01_SEG01_10s"
        seg2 = proj / "EP01_SC01_SEG02_10s"
        for sd in (seg1, seg2):
            sd.mkdir(parents=True)
            (sd / "提示词.txt").write_text("Test cinematic shot", encoding="utf-8")
            (sd / "01_frame.png").write_bytes(b"\x89PNG\r\n\x1a\n")

        cm = ConfigManager(tmp_path / "cfg")
        cm.story_root_dir = str(story_root)
        bm = BrowserManagerModel(tmp_path / "bm")
        p_ok = bm.add_profile({"display_name": "Logged-In", "profile_dir": "Profile 1", "instance_id": "FC-OK1"})
        p_nl = bm.add_profile({"display_name": "Logged-Out", "profile_dir": "Profile 2", "instance_id": "FC-NL1"})
        p_late = bm.add_profile({"display_name": "Late-Out", "profile_dir": "Profile 3", "instance_id": "FC-LATE"})

        # 1) Verify PluginServer parses logged_in=False from online & run_tasks_response
        ps_real = PluginServer(port=0)
        try:
            class _FakeSock:
                def __init__(self): self.sent = []
                def sendTextMessage(self, m): self.sent.append(m)
            s_nl = _FakeSock()
            ps_real.clients[s_nl] = {"client_id": "tmp_nl", "name": "", "remaining_points": 0, "platform": "runninghub"}
            ps_real.on_message_received(s_nl, json.dumps({
                "type": "online",
                "platform": "runninghub",
                "instance_id": "FC-NL1",
                "browser_session": "S_NL",
                "logged_in": False,
                "login_reason": "页面提示「登录后显示价格」",
                "credits": 0,
                "quota_text": "🔒 未登录 RunningHub",
            }))
            c_nl_info = ps_real.clients[s_nl]
            assert c_nl_info["logged_in"] is False
            assert c_nl_info["free_quota_available"] is None
            assert "登录后显示价格" in c_nl_info["login_reason"]
        finally:
            ps_real.stop()

        # 2) StoryVideoTabWidget.on_rh_allocate skips logged_in=False client & marks BrowserManager
        srv = _FakePluginServer([
            {"client_id": "FC-NL1@rh", "instance_id": "FC-NL1", "platform": "runninghub", "secondary_tab": False, "logged_in": False, "login_reason": "登录后显示价格"},
            {"client_id": "FC-OK1@rh", "instance_id": "FC-OK1", "platform": "runninghub", "secondary_tab": False, "logged_in": True, "free_quota_available": True},
        ])
        mw = _FakeMainWindow(tmp_path / "ws")
        mw.config_manager = cm
        mw.browser_manager_model = bm
        story_tab = StoryVideoTabWidget(srv, cm, main_window=mw)
        try:
            story_tab.reload_story_projects()
            cnt = story_tab.on_rh_allocate(all_checked=False, silent=True, platform_filter="runninghub")
            assert cnt == 1, f"Only 1 logged-in RH browser should be allocated 1 task, got {cnt}"
            assert story_tab.rh_tasks[0]["cid"] == "FC-OK1@rh"
            assert bm.is_rh_not_logged_in(p_nl["id"]) is True, "BrowserManager must be tagged not_logged_in"
            assert bm.is_rh_used_today(p_nl["id"]) is False, "Not-logged-in browser must NOT be marked used"

            # Verify RH browser table clearly shows 🔒未登录 for FC-NL1
            row_nl = story_tab._rh_row_cids.index("FC-NL1@rh")
            assert "未登录" in story_tab.tbl_rh_browsers.item(row_nl, 0).text()

            # 3) Late detection during run_tasks_response (NOT_LOGGED_IN) skips task cleanly & tags BrowserManager
            srv._clients.append({
                "client_id": "FC-LATE@rh", "instance_id": "FC-LATE", "platform": "runninghub",
                "secondary_tab": False, "logged_in": None, "free_quota_available": None,
            })
            story_tab.rh_running = True
            story_tab.rh_tasks = [{
                "task_id": "t_late", "batch_id": "rh_t_late", "cid": "FC-LATE@rh", "iid": "FC-LATE",
                "browser_label": "FC-LATE", "platform": "runninghub", "project_name": "01_TestStory",
                "segment_name": "EP01_SC01_SEG02_10s", "duration": 10, "images": [], "status": "已发送", "result_msg": "",
            }]
            story_tab.rh_plan = {"FC-LATE@rh": {"cid": "FC-LATE@rh", "iid": "FC-LATE", "platform": "runninghub"}}
            story_tab._rh_submitting_batch_id = "rh_t_late"

            story_tab._on_rh_rpc_response({
                "client_id": "FC-LATE@rh",
                "message": {
                    "action": "run_tasks_response",
                    "success": False,
                    "error_code": "NOT_LOGGED_IN",
                    "logged_in": False,
                    "login_reason": "侧边栏显示「登录 Runow」",
                    "error": "RunningHub 页面未登录，已跳过生成",
                    "data": {"batch_id": "rh_t_late", "error_code": "NOT_LOGGED_IN", "logged_in": False},
                },
            })
            assert story_tab.rh_tasks[0]["status"] == "跳过(未登录)"
            assert story_tab._rh_submitting_batch_id is None
            assert story_tab.rh_running is False, "Queue must finish cleanly without hanging"
            assert bm.is_rh_not_logged_in(p_late["id"]) is True
            assert bm.is_rh_used_today(p_late["id"]) is False
        finally:
            story_tab.cleanup()
            story_tab.close()

    print("PASS - Test 10: RunningHub not-logged-in auto-skip across allocate/RPC & BrowserManager tagging")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_scan_reference_directory()
    test_2_two_level_completion_delete_rerun_and_tsv()
    test_3_ui_platform_isolation_and_hosted_dispatch(app)
    test_4_ffmpeg_story_merge()
    test_5_plugin_server_cross_platform_and_reset_id()
    test_6_rh_auto_cruise_and_review_edit_notes(app)
    test_7_clean_numbered_names_and_range_resume()
    test_8_manual_download_request_rpc_and_ack(app)
    test_9_review_workbench_compact_tiles_first_frame_and_autopause(app)
    test_10_rh_not_logged_in_skip_and_browser_manager_tagging(app)
    print("\nALL RUNNINGHUB STORY VIDEO TESTS PASSED.")


if __name__ == "__main__":
    main()
