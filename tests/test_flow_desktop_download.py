# -*- coding: utf-8 -*-
"""
Regression tests for zero-daemon, zero-overhead Flow video relocation (`v1.3.34`):
1. VideoChecker finds videos in system `Downloads/Flow/{project_id}/` when workspace `Flow/` does not have them,
   relocates them into `{project_path}/downloads/videos/`, and cleans up the empty temporary folder.
2. Priority check: `{workspace}/Flow/{project_id}/` takes precedence over `Downloads/Flow/{project_id}/`,
   while segments only in `Downloads/Flow/{project_id}/` are still discovered in the same report.
3. Strict cross-project isolation + `delete_segment_video_files()` deletes matching segment files from both roots
   without ever deleting loose unrelated files in `Downloads/Flow/`.
4. `VideoChecker.check_all_projects()` + `VideoChecker.relocate_batch_videos()` relocates across multiple projects
   mixing `{workspace}/Flow` and `Downloads/Flow`.
5. Experimental `services/flow_video_saver.py` and `MainWindow.flow_video_http_server` are cleanly removed.
"""

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication, QMessageBox

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from models.project_model import ProjectModel  # noqa: E402
from services.video_checker import VideoChecker  # noqa: E402


class _DummyProj:
    def __init__(self, project_id: str, index: int, col1_name: str, segments: list[dict]):
        self.project_id = project_id
        self.index = index
        self.col1_name = col1_name
        self.spanish_segments = segments

    def save(self):
        pass


def _write_project_meta(proj_dir: Path, *, project_id: str, index: int, col1_name: str, seg_count: int) -> None:
    proj_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "project_id": project_id,
        "index": index,
        "col1_name": col1_name,
        "spanish_segments": [{"text": f"Segment {i + 1}", "length": 10, "duration": 4} for i in range(seg_count)],
    }
    (proj_dir / ProjectModel.METADATA_FILE_NAME).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def test_1_system_downloads_detection_and_relocation():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws = tmp_path / "StoryWorkspace"
        ws.mkdir(parents=True)
        sys_dl = tmp_path / "SystemDownloads"
        sys_dl.mkdir(parents=True)

        pid = "01_百合-神父-flow"
        proj_dir = ws / pid
        proj_dir.mkdir()

        dl_proj_dir = sys_dl / "Flow" / pid
        dl_proj_dir.mkdir(parents=True)
        src_mp4 = dl_proj_dir / "01.mp4"
        payload = b"\x00\x00\x00\x18ftypmp42" + (b"\xAA" * 2048)
        src_mp4.write_bytes(payload)

        old_env = os.environ.get("FLOWCUE_SYSTEM_DOWNLOADS_DIR")
        os.environ["FLOWCUE_SYSTEM_DOWNLOADS_DIR"] = str(sys_dl)
        try:
            proj = _DummyProj(pid, 1, "百合-神父", [{"text": "Hola", "length": 4, "duration": 4}])
            report = VideoChecker.check_project_videos(proj, proj_dir, base_storage_path=ws)
            assert report["pending_count"] == 1 and report["missing_count"] == 0, report
            assert Path(report["segments_detail"][0]["source_path"]).resolve() == src_mp4.resolve()

            rel_res = VideoChecker.relocate_found_videos(report)
            assert rel_res["moved_count"] == 1 and not rel_res["errors"], rel_res

            dst_mp4 = (proj_dir / "downloads" / "videos" / "01.mp4").resolve()
            assert dst_mp4.is_file() and dst_mp4.read_bytes() == payload
            assert not src_mp4.exists()
            assert not dl_proj_dir.exists()  # Empty subfolder cleaned up safely
        finally:
            if old_env is None:
                os.environ.pop("FLOWCUE_SYSTEM_DOWNLOADS_DIR", None)
            else:
                os.environ["FLOWCUE_SYSTEM_DOWNLOADS_DIR"] = old_env

    print("PASS - Test 1: VideoChecker detects, relocates & cleans empty Downloads/Flow subfolder")


def test_2_workspace_flow_priority_over_system_downloads():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws = tmp_path / "Workspace"
        ws.mkdir(parents=True)
        sys_dl = tmp_path / "SystemDownloads"
        sys_dl.mkdir(parents=True)

        pid = "02_教堂清晨-flow"
        proj_dir = ws / pid
        proj_dir.mkdir()

        ws_flow_proj = ws / "Flow" / pid
        ws_flow_proj.mkdir(parents=True)
        ws_seg1 = ws_flow_proj / "01.mp4"
        ws_seg1.write_bytes(b"WORKSPACE_SEG1" + b"\x00" * 1024)

        dl_flow_proj = sys_dl / "Flow" / pid
        dl_flow_proj.mkdir(parents=True)
        dl_seg1 = dl_flow_proj / "01.mp4"
        dl_seg1.write_bytes(b"DOWNLOADS_SEG1" + b"\x00" * 1024)
        dl_seg2 = dl_flow_proj / "02.mp4"
        dl_seg2.write_bytes(b"DOWNLOADS_SEG2" + b"\x00" * 1024)

        old_env = os.environ.get("FLOWCUE_SYSTEM_DOWNLOADS_DIR")
        os.environ["FLOWCUE_SYSTEM_DOWNLOADS_DIR"] = str(sys_dl)
        try:
            proj = _DummyProj(
                pid,
                2,
                "教堂清晨",
                [{"text": "Seg1", "duration": 4}, {"text": "Seg2", "duration": 4}],
            )
            report = VideoChecker.check_project_videos(proj, proj_dir, base_storage_path=ws)
            assert report["pending_count"] == 2 and report["missing_count"] == 0, report
            assert Path(report["segments_detail"][0]["source_path"]).resolve() == ws_seg1.resolve()
            assert Path(report["segments_detail"][1]["source_path"]).resolve() == dl_seg2.resolve()

            VideoChecker.relocate_found_videos(report)
            assert (proj_dir / "downloads" / "videos" / "01.mp4").read_bytes().startswith(b"WORKSPACE_SEG1")
            assert (proj_dir / "downloads" / "videos" / "02.mp4").read_bytes().startswith(b"DOWNLOADS_SEG2")
            assert dl_seg1.is_file()  # Duplicate in Downloads untouched when workspace copy won
        finally:
            if old_env is None:
                os.environ.pop("FLOWCUE_SYSTEM_DOWNLOADS_DIR", None)
            else:
                os.environ["FLOWCUE_SYSTEM_DOWNLOADS_DIR"] = old_env

    print("PASS - Test 2: Workspace/Flow priority preserved while picking missing segments from Downloads/Flow")


def test_3_isolation_and_safe_delete_in_downloads_flow():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws = tmp_path / "Workspace"
        ws.mkdir(parents=True)
        sys_dl = tmp_path / "SystemDownloads"
        dl_flow = sys_dl / "Flow"
        dl_flow.mkdir(parents=True)

        pid = "03_面包房-flow"
        other_pid = "04_咖啡店-flow"
        proj_dir = ws / pid
        proj_dir.mkdir()

        # Target project file inside Downloads/Flow/03_面包房-flow/01.mp4
        target_dl_dir = dl_flow / pid
        target_dl_dir.mkdir()
        target_dl_mp4 = target_dl_dir / "01.mp4"
        target_dl_mp4.write_bytes(b"DEL_ME" + b"\x00" * 1024)

        # Unrelated sibling project & loose file in Downloads/Flow MUST remain untouched
        other_dl_dir = dl_flow / other_pid
        other_dl_dir.mkdir()
        other_mp4 = other_dl_dir / "01.mp4"
        other_mp4.write_bytes(b"KEEP_OTHER" + b"\x00" * 1024)
        loose_mp4 = dl_flow / "01.mp4"
        loose_mp4.write_bytes(b"KEEP_LOOSE" + b"\x00" * 1024)

        old_env = os.environ.get("FLOWCUE_SYSTEM_DOWNLOADS_DIR")
        os.environ["FLOWCUE_SYSTEM_DOWNLOADS_DIR"] = str(sys_dl)
        try:
            proj = _DummyProj(pid, 3, "面包房", [{"text": "Uno", "duration": 4}])
            res = VideoChecker.delete_segment_video_files(proj, proj_dir, [0], base_storage_path=ws)
            assert res["deleted_count"] == 1 and not res["errors"], res
            assert not target_dl_mp4.exists()
            assert other_mp4.is_file()
            assert loose_mp4.is_file()
        finally:
            if old_env is None:
                os.environ.pop("FLOWCUE_SYSTEM_DOWNLOADS_DIR", None)
            else:
                os.environ["FLOWCUE_SYSTEM_DOWNLOADS_DIR"] = old_env

    print("PASS - Test 3: Cross-project isolation & safe delete across Downloads/Flow")


def test_4_batch_check_and_relocate_mixed_roots():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws = tmp_path / "Workspace"
        ws.mkdir(parents=True)
        sys_dl = tmp_path / "SystemDownloads"
        sys_dl.mkdir(parents=True)

        p1_id = "01_项目甲-flow"
        p2_id = "02_项目乙-flow"
        p1_dir = ws / p1_id
        p2_dir = ws / p2_id
        _write_project_meta(p1_dir, project_id=p1_id, index=1, col1_name="项目甲", seg_count=1)
        _write_project_meta(p2_dir, project_id=p2_id, index=2, col1_name="项目乙", seg_count=1)

        (ws / "Flow" / p1_id).mkdir(parents=True)
        (ws / "Flow" / p1_id / "01.mp4").write_bytes(b"P1_WS" + b"\x00" * 1024)

        (sys_dl / "Flow" / p2_id).mkdir(parents=True)
        (sys_dl / "Flow" / p2_id / "01.mp4").write_bytes(b"P2_DL" + b"\x00" * 1024)

        old_env = os.environ.get("FLOWCUE_SYSTEM_DOWNLOADS_DIR")
        os.environ["FLOWCUE_SYSTEM_DOWNLOADS_DIR"] = str(sys_dl)
        try:
            batch = VideoChecker.check_all_projects(
                [{"path": str(p1_dir)}, {"path": str(p2_dir)}],
                base_storage_path=ws,
            )
            assert batch["pending_count_total"] == 2 and batch["missing_count_total"] == 0, batch
            rel = VideoChecker.relocate_batch_videos(batch)
            assert rel["moved_count"] == 2 and not rel["errors"], rel
            assert batch["pending_count_total"] == 0 and batch["fully_complete_count"] == 2
            assert (p1_dir / "downloads" / "videos" / "01.mp4").is_file()
            assert (p2_dir / "downloads" / "videos" / "01.mp4").is_file()
        finally:
            if old_env is None:
                os.environ.pop("FLOWCUE_SYSTEM_DOWNLOADS_DIR", None)
            else:
                os.environ["FLOWCUE_SYSTEM_DOWNLOADS_DIR"] = old_env

    print("PASS - Test 4: Batch check & relocate handles mixed Workspace/Flow and Downloads/Flow projects")


def test_5_clean_architecture_no_http_daemon(app: QApplication):
    assert not (ROOT / "services" / "flow_video_saver.py").exists(), "flow_video_saver.py should be removed"
    old_mcp = os.environ.get("FLOWCUE_DISABLE_MCP_BRIDGE")
    os.environ["FLOWCUE_DISABLE_MCP_BRIDGE"] = "1"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            from models.config_manager import ConfigManager  # noqa: E402
            from views.main_window import MainWindow  # noqa: E402

            ws_mw = Path(tmp) / "mw_ws"
            ws_mw.mkdir(parents=True, exist_ok=True)
            (ws_mw / "proj_base").mkdir(parents=True, exist_ok=True)
            cm_mw = ConfigManager(ws_mw)
            cm_mw.base_path = str(ws_mw / "proj_base")
            cm_mw.project_workspaces = [{"id": "ws_1", "name": "项目管理", "base_path": cm_mw.base_path}]
            cm_mw.active_workspace_id = "ws_1"
            cm_mw.save()

            with patch.object(QMessageBox, "information"), patch.object(QMessageBox, "warning"):
                mw = MainWindow(str(ws_mw))
                try:
                    assert not hasattr(mw, "flow_video_http_server"), "MainWindow should not run FlowLocalVideoHttpServer"
                finally:
                    mw.close()
                    mw.deleteLater()
                    app.processEvents()
    finally:
        if old_mcp is None:
            os.environ.pop("FLOWCUE_DISABLE_MCP_BRIDGE", None)
        else:
            os.environ["FLOWCUE_DISABLE_MCP_BRIDGE"] = old_mcp

    print("PASS - Test 5: Experimental flow_video_saver module & HTTP daemon cleanly removed")


def test_6_v165_ws_desktop_direct_download_chunk_relay_and_wave_points_retry(app: QApplication):
    import base64
    import time
    from PyQt6.QtCore import QObject, pyqtSignal
    from services.plugin_server import PluginServer
    from services.story_video_service import adopt_downloaded_videos_for_project
    from views.hosted_mode_widget import HostedModeWidget

    class _FakeSock:
        def __init__(self):
            self.sent = []

        def sendTextMessage(self, s):
            self.sent.append(json.loads(s))

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        ps = PluginServer(port=0)
        sock = _FakeSock()
        ps.clients[sock] = {"client_id": "FC-FL1", "platform": "flow", "socket": sock}

        # 1) flow_desktop_download: rejects non-whitelist host & traversal; streams direct MP4 via worker thread
        bad_target = d / "out" / "01.mp4"
        ps.on_message_received(sock, json.dumps({
            "type": "flow_desktop_download",
            "request_id": "r_bad_host",
            "url": "https://evil.example.com/video.mp4",
            "target_path": str(bad_target),
        }))
        assert sock.sent[-1]["request_id"] == "r_bad_host" and sock.sent[-1]["success"] is False

        ps.on_message_received(sock, json.dumps({
            "type": "flow_desktop_download",
            "request_id": "r_bad_path",
            "url": "https://flow-content.google/video/abc?Expires=9999999999&Signature=abcdefgh",
            "target_path": str(d / ".." / "escape.mp4"),
        }))
        assert sock.sent[-1]["request_id"] == "r_bad_path" and sock.sent[-1]["success"] is False

        direct_target = d / "proj" / "videos" / "01_direct.mp4"
        mp4_payload = b"\x00\x00\x00\x18ftypmp42" + (b"\x55" * 16384)

        def _fake_direct(url, tp):
            Path(tp).parent.mkdir(parents=True, exist_ok=True)
            Path(tp).write_bytes(mp4_payload)
            return True, str(Path(tp).resolve()), False, len(mp4_payload)

        with patch.object(PluginServer, "_download_flow_url_to_path", staticmethod(_fake_direct)):
            ps.on_message_received(sock, json.dumps({
                "type": "flow_desktop_download",
                "request_id": "r_ok",
                "url": "https://flow-content.google/video/abc?Expires=9999999999&Signature=abcdefgh",
                "target_path": str(direct_target),
            }))
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not any(m.get("request_id") == "r_ok" for m in sock.sent):
                app.processEvents()
                time.sleep(0.01)
        ok_reply = next(m for m in sock.sent if m.get("request_id") == "r_ok")
        assert ok_reply["success"] is True and direct_target.is_file() and direct_target.read_bytes() == mp4_payload

        # 2) flow_video_chunk: 2-chunk relay saves valid MP4 atomically; HTML payload rejected; disconnect cleans .part
        chunk_target = d / "proj" / "videos" / "02_chunk.mp4"
        ps.on_message_received(sock, json.dumps({
            "type": "flow_video_chunk", "request_id": "c0", "phase": "start",
            "upload_id": "up1", "target_path": str(chunk_target),
        }))
        assert sock.sent[-1]["success"] is True
        half = len(mp4_payload) // 2
        for idx, part in enumerate((mp4_payload[:half], mp4_payload[half:]), start=1):
            ps.on_message_received(sock, json.dumps({
                "type": "flow_video_chunk", "request_id": f"c{idx}", "phase": "chunk",
                "upload_id": "up1", "data": base64.b64encode(part).decode("ascii"),
            }))
            assert sock.sent[-1]["success"] is True
        ps.on_message_received(sock, json.dumps({
            "type": "flow_video_chunk", "request_id": "c_fin", "phase": "finish", "upload_id": "up1",
        }))
        assert sock.sent[-1]["success"] is True
        assert chunk_target.is_file() and chunk_target.read_bytes() == mp4_payload

        # Reject HTML error page relayed via chunks
        html_target = d / "proj" / "videos" / "03_bad.mp4"
        ps.on_message_received(sock, json.dumps({
            "type": "flow_video_chunk", "request_id": "h0", "phase": "start",
            "upload_id": "up_html", "target_path": str(html_target),
        }))
        ps.on_message_received(sock, json.dumps({
            "type": "flow_video_chunk", "request_id": "h1", "phase": "chunk",
            "upload_id": "up_html", "data": base64.b64encode(b"<html>403 Forbidden</html>" * 800).decode("ascii"),
        }))
        ps.on_message_received(sock, json.dumps({
            "type": "flow_video_chunk", "request_id": "h2", "phase": "finish", "upload_id": "up_html",
        }))
        assert sock.sent[-1]["success"] is False and not html_target.exists()

        # Orphan .part cleaned on socket disconnect
        orphan_target = d / "proj" / "videos" / "04_orphan.mp4"
        ps.on_message_received(sock, json.dumps({
            "type": "flow_video_chunk", "request_id": "o0", "phase": "start",
            "upload_id": "up_orphan", "target_path": str(orphan_target),
        }))
        orphan_part = ps._flow_chunk_uploads["up_orphan"]["tmp_part"]
        assert Path(orphan_part).is_file()
        ps.on_client_disconnected(sock)
        assert not Path(orphan_part).exists() and "up_orphan" not in ps._flow_chunk_uploads

        # 3) adopt_downloaded_videos_for_project supports RunningHub-MiniMax-H3/<safe_proj>/ fallback folder
        story_proj_dir = d / "StoryProj_A"
        story_proj_dir.mkdir(parents=True)
        dl_root = d / "UserBrowserDownloads"
        rh_sub = dl_root / "RunningHub-MiniMax-H3" / "StoryProj_A"
        rh_sub.mkdir(parents=True)
        (rh_sub / "01_seg01.mp4").write_bytes(mp4_payload)
        moved_cnt, moved_names = adopt_downloaded_videos_for_project(
            {
                "name": "StoryProj_A",
                "dir": str(story_proj_dir),
                "segments": [{"name": "01_seg01", "index": 1, "clean_stem": "01_seg01", "completed": False, "dir": ""}],
            },
            [dl_root],
        )
        assert moved_cnt == 1 and moved_names == ["01_seg01.mp4"]
        assert (story_proj_dir / "videos" / "01_seg01.mp4").read_bytes() == mp4_payload

        # 4) HostedModeWidget slow-loading Flow wave points polling selectively retries unknown browsers
        class _MockFlowPs(QObject):
            client_connected_signal = pyqtSignal(dict)
            client_updated_signal = pyqtSignal(dict)
            client_disconnected_signal = pyqtSignal(str)
            rpc_response_signal = pyqtSignal(dict)
            hosted_event_signal = pyqtSignal(dict)

            def __init__(self):
                super().__init__()
                self.clients = [
                    {"client_id": "FC-FAST", "platform": "flow", "points_known": True, "remaining_points": 60, "secondary_tab": False},
                    {"client_id": "FC-SLOW", "platform": "flow", "points_known": False, "remaining_points": 0, "secondary_tab": False},
                ]
                self.rpc_calls = []
                self.queried = 0

            def is_running(self): return True
            def get_online_clients(self, platform=None): return [dict(c) for c in self.clients]
            def get_client(self, cid): return next((c for c in self.clients if c["client_id"] == cid), None)
            def query_all_clients_points(self, platform=None): self.queried += 1
            def send_rpc_action(self, cid, action, params): self.rpc_calls.append((cid, action, params)); return True
            def set_instance_name(self, *a, **k): pass

        ws_dir = d / "hosted_ws"
        ws_dir.mkdir()
        mps = _MockFlowPs()
        mw = type("_MW", (), {"workspace_dir": str(ws_dir)})()
        hw = HostedModeWidget(mps, mw)
        try:
            allocated_waves = []
            hw._flow_wave_allocate_and_run = lambda w, t: allocated_waves.append((w, t))
            hw.flow_wave_active = True
            hw._on_flow_wave_ready(1, 2, ["FC-FAST", "FC-SLOW"], [])
            assert hw._flow_wave_points_wait_timer.isActive()
            assert allocated_waves == [], "Must NOT allocate before slow browser refreshes points"

            # Simulate 4.5s elapsed -> retries get_points ONLY to FC-SLOW
            hw._flow_wave_points_wait_state["last_retry_at"] -= 4.5
            hw._poll_flow_wave_points_ready()
            assert ("FC-SLOW", "get_points", {}) in mps.rpc_calls
            assert not any(c[0] == "FC-FAST" for c in mps.rpc_calls)
            assert allocated_waves == []

            # Once slow browser loads and reports points_known=True, proceeds immediately!
            mps.clients[1]["points_known"] = True
            mps.clients[1]["remaining_points"] = 45
            hw._poll_flow_wave_points_ready()
            assert not hw._flow_wave_points_wait_timer.isActive()
            assert allocated_waves == [(1, 2)]
        finally:
            hw.cleanup()
            hw.close()

    print("PASS - Test 6: v1.6.5 WS desktop direct download, chunk relay, RunningHub-MiniMax-H3 adopt & slow Flow points retry")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_system_downloads_detection_and_relocation()
    test_2_workspace_flow_priority_over_system_downloads()
    test_3_isolation_and_safe_delete_in_downloads_flow()
    test_4_batch_check_and_relocate_mixed_roots()
    test_5_clean_architecture_no_http_daemon(app)
    test_6_v165_ws_desktop_direct_download_chunk_relay_and_wave_points_retry(app)
    print("\nALL FLOW DESKTOP DOWNLOAD TESTS PASSED.")


if __name__ == "__main__":
    main()
