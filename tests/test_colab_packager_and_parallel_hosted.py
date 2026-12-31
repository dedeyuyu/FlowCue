# -*- coding: utf-8 -*-
"""
Tests for:
  1. Colab bridge_request browser User-Agent & deploy script fixes (Comfy-Org/ComfyUI.git, os.symlink, zero Drive mount).
  2. Unified Colab task packager (oral workspace + story video + portable JSON bundle + disk-skip).
  3. ColabH3Scheduler persistence (.colab_task_queue.json), pause/resume, disk-skip on start, strict capability matching, and auto-landing.
  4. Multi-workspace parallel global hosting container (HostedModeContainerWidget: independent channels, settings, batch_ids, browser isolation, event isolation, dynamic workspace sync).
"""

import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication

from models.colab_pool_model import ColabPoolModel
from models.config_manager import ConfigManager
from models.project_model import ProjectModel
from models.story_project_model import scan_story_root
from models.template_manager import TemplateManager
from services.colab_comfy_client import bridge_request
from services.colab_deploy_scripts import generate_colab_deploy_cell
from services.colab_h3_scheduler import ColabH3Scheduler
from services.colab_task_packager import (
    export_colab_bundle_json,
    import_colab_bundle_json,
    is_colab_task_completed_on_disk,
    pack_oral_projects_for_colab,
    pack_story_projects_for_colab,
)
from views.colab_compute_tab import ColabComputeTabWidget
from views.hosted_mode_container import HostedModeContainerWidget

_MINIMAL_MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + (b"\x00" * 16384)


class _MockPluginServer(QObject):
    client_connected_signal = pyqtSignal(object)
    client_updated_signal = pyqtSignal(object)
    client_disconnected_signal = pyqtSignal(str)
    rpc_response_signal = pyqtSignal(object)
    hosted_event_signal = pyqtSignal(object)

    def __init__(self, clients=None):
        super().__init__()
        self._clients = list(clients or [])

    def is_running(self):
        return True

    def get_online_clients(self, platform=None):
        if platform:
            return [c for c in self._clients if str(c.get("platform") or "flow").lower() == platform.lower()]
        return list(self._clients)

    get_clients_list = get_online_clients

    def get_client(self, cid):
        return next((c for c in self._clients if c.get("client_id") == cid), None)

    def send_rpc_action(self, cid, action, params=None, request_id=None):
        return request_id or f"req_{cid}_{action}"


def _make_mock_comfy_bridge(expected_token: str, *, pipeline: str = "fl2va_hq", has_r2v: bool = False, has_fl2va: bool = True):
    state = {
        "user_agents": [],
        "prompts": [],
        "uploads": [],
        "queue_calls": 0,
        "free_calls": 0,
        "stop_calls": 0,
    }
    diff_models = []
    if has_r2v:
        diff_models.append("minimax_h3_ref2va_pruned_bf16.safetensors")
    if has_fl2va:
        diff_models.append("minimax_h3_fl2va_pruned_bf16.safetensors")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _check_auth(self):
            state["user_agents"].append(self.headers.get("User-Agent") or "")
            if self.headers.get("X-Bridge-Token") != expected_token:
                self.send_response(403)
                self.end_headers()
                return False
            return True

        def do_GET(self):
            if not self._check_auth():
                return
            if self.path == "/system_stats":
                body = json.dumps({"devices": [{"name": "NVIDIA A100-SXM4-40GB", "vram_total": 40 * (1024**3)}]}).encode()
            elif self.path == "/__meta":
                body = json.dumps({
                    "pipeline": pipeline,
                    "gpu": "A100-40GB",
                    "models": {"diffusion_models": diff_models},
                }).encode()
            elif self.path == "/queue":
                state["queue_calls"] += 1
                body = json.dumps({"queue_running": [], "queue_pending": []}).encode()
            elif self.path.startswith("/object_info/"):
                node = self.path.split("/object_info/", 1)[1]
                present = (
                    (node == "MiniMaxH3ReferenceToVideo" and has_r2v)
                    or (node == "MiniMaxH3ImageToVideo" and has_fl2va)
                )
                body = json.dumps({node: {"input": {"required": {}}}} if present else {}).encode()
            elif self.path.startswith("/history/"):
                pid = self.path.split("/history/", 1)[1]
                body = json.dumps({
                    pid: {
                        "status": {"completed": True, "status_str": "success"},
                        "outputs": {"92": {"videos": [{"filename": f"{pid}.mp4", "subfolder": "", "type": "output"}]}},
                    }
                }).encode()
            elif self.path.startswith("/view?"):
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.end_headers()
                self.wfile.write(_MINIMAL_MP4)
                return
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if not self._check_auth():
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b""
            if self.path == "/__stop":
                state["stop_calls"] += 1
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"stopping": true}')
                return
            if self.path == "/free":
                state["free_calls"] += 1
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")
                return
            if self.path == "/upload/image":
                name = f"u_{len(state['uploads']) + 1}.png"
                state["uploads"].append(name)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"name": name}).encode())
                return
            if self.path == "/prompt":
                data = json.loads(raw.decode("utf-8"))
                state["prompts"].append(data.get("prompt") or {})
                pid = f"p_{len(state['prompts'])}"
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"prompt_id": pid}).encode())
                return
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, state


def test_1_client_ua_and_deploy_script_fixes():
    tok = "ua_test_token_123456"
    srv, state = _make_mock_comfy_bridge(tok)
    try:
        url = f"http://127.0.0.1:{srv.server_port}"
        status, _, _ = bridge_request(url, tok, "GET", "/system_stats", timeout=5.0, retries=1)
        assert status == 200
        assert state["user_agents"] and "Mozilla/5.0" in state["user_agents"][0]
        assert "Python-urllib" not in state["user_agents"][0]
    finally:
        srv.shutdown()
        srv.server_close()

    for prof in ("r2v_bf16", "r2v_hyperflow", "fl2va_hq", "all_in_one"):
        code, gen_tok = generate_colab_deploy_cell(prof)
        assert len(gen_tok) == 32
        assert "drive.mount" not in code
        assert "https://github.com/Comfy-Org/ComfyUI.git" in code
        assert "os.symlink(cached_file, dest)" in code
        assert "TE_SPEED_WARN" in code and "SAGE_ATTN_WARN" in code
        compile(code, f"<cell_{prof}>", "exec")

    with tempfile.TemporaryDirectory() as tmp:
        pool = ColabPoolModel(Path(tmp))
        s = pool.get_settings()
        assert s["enable_te_speed"] is False
        assert s["enable_sage_attention"] is False
        assert s["auto_shutdown_on_complete"] is False
        assert s["default_colab_mode"] == "AUTO"
    print("PASS - Test 1: Client browser UA, Comfy-Org symlink deploy script & safe defaults")


def test_2_packager_oral_story_bundle():
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        cfg_dir = tp / "cfg"
        cfg_dir.mkdir()
        cm = ConfigManager(cfg_dir)
        tm = TemplateManager(cfg_dir)
        tpl_id = "tpl_test_colab"
        tm.templates.append({"id": tpl_id, "name": "测试口播模板", "content": "Talk: {spanish_text} {camera_motion}"})
        tm.save_templates()

        # Oral project (simulating 小孩 workspace) with 3 segments, 1 already completed on disk
        oral_proj = tp / "kid_ws" / "01_小孩测试"
        (oral_proj / "downloads" / "videos").mkdir(parents=True)
        for i in range(1, 4):
            Image.new("RGB", (64, 64), (30 * i, 100, 180)).save(oral_proj / "downloads" / f"{i:02d}.png")
        (oral_proj / "downloads" / "videos" / "01.mp4").write_bytes(_MINIMAL_MP4)

        pm = ProjectModel(oral_proj)
        pm.selected_template_id = tpl_id
        pm.spanish_segments = [
            {"text": "Hola uno", "image_name": "01.png", "segment_key": "01"},
            {"text": "Hola dos", "image_name": "02.png", "segment_key": "02"},
            {"text": "Hola tres", "image_name": "03.png", "segment_key": "03"},
        ]
        pm.save()

        oral_tasks, oral_errs = pack_oral_projects_for_colab(
            [(str(oral_proj), "01_小孩测试")],
            tm,
            cm,
            workspace_id="ws_kid",
            workspace_name="小孩",
            colab_mode="AUTO",
            skip_completed=True,
        )
        assert not oral_errs, f"Unexpected oral pack errors: {oral_errs}"
        assert len(oral_tasks) == 2, f"Expected 2 unfinished oral tasks, got {len(oral_tasks)}"
        assert all(t["source_type"] == "oral" and t["workspace_name"] == "小孩" for t in oral_tasks)
        assert Path(oral_tasks[0]["target_video_path"]).name == "02.mp4"
        assert Path(oral_tasks[1]["target_video_path"]).name == "03.mp4"

        # Story project with 2 segments (not tagged colab_h3) -> pack_story_projects_for_colab(only_colab_tagged=False) grabs both
        story_root = tp / "stories"
        sp = story_root / "01_故事测试"
        for idx in (1, 2):
            sd = sp / f"EP01_SC01_SEG0{idx}_10s"
            sd.mkdir(parents=True)
            Image.new("RGB", (64, 64), (50 * idx, 80, 120)).save(sd / "@image1_hero.png")
            (sd / "prompt.txt").write_text(f"Scene {idx} @image1_hero", encoding="utf-8")
        scanned = scan_story_root(story_root)
        story_tasks, story_errs = pack_story_projects_for_colab(scanned, only_colab_tagged=False, skip_completed=True)
        assert not story_errs, f"Unexpected story pack errors: {story_errs}"
        assert len(story_tasks) == 2
        assert all(t["source_type"] == "story" for t in story_tasks)

        # Bundle export & import with disk-skip
        bundle_path = tp / "bundle.json"
        export_colab_bundle_json(oral_tasks + story_tasks, bundle_path, bundle_name="混合测试包")
        assert bundle_path.is_file()
        # Simulate 02.mp4 completed before re-import
        Path(oral_tasks[0]["target_video_path"]).write_bytes(_MINIMAL_MP4)
        reimported, skipped = import_colab_bundle_json(bundle_path, skip_completed=True)
        assert skipped == 1 and len(reimported) == 3
    print("PASS - Test 2: Unified Colab packager (oral + story + JSON bundle + disk-skip)")


def test_3_scheduler_persistence_strict_matching_pause_resume(app):
    import services.colab_comfy_client as ccc

    tok = "fl2va_secret_token_999"
    srv, state = _make_mock_comfy_bridge(tok, pipeline="fl2va_hq", has_r2v=False, has_fl2va=True)
    orig_probe = ccc.probe_mp4_streams
    ccc.probe_mp4_streams = lambda p: {
        "valid": Path(p).is_file() and Path(p).stat().st_size > 1000,
        "has_video": True,
        "has_audio": True,
        "duration_sec": 10.0,
        "bytes": Path(p).stat().st_size,
        "raw": "",
    }
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            pool = ColabPoolModel(tp)
            ref_img = tp / "kid.png"
            Image.new("RGB", (64, 64), (120, 140, 160)).save(ref_img)
            out_r2v_only = tp / "videos" / "r2v_only.mp4"
            out_auto = tp / "videos" / "auto_kid.mp4"
            out_existing = tp / "videos" / "already_done.mp4"

            sched1 = ColabH3Scheduler(pool, _MockPluginServer())
            added = sched1.enqueue_tasks(
                [
                    {
                        "task_id": "t_r2v",
                        "segment_name": "R2V_Strict",
                        "colab_mode": "R2VA_MULTI_REF",
                        "prompt": "test r2v",
                        "reference_images": [str(ref_img)],
                        "target_video_path": str(out_r2v_only),
                    },
                    {
                        "task_id": "t_auto",
                        "source_type": "oral",
                        "segment_name": "AUTO_Kid",
                        "colab_mode": "AUTO",
                        "prompt": "Hola nino",
                        "reference_images": [str(ref_img)],
                        "target_video_path": str(out_auto),
                    },
                    {
                        "task_id": "t_skip",
                        "segment_name": "SKIP_Disk",
                        "colab_mode": "AUTO",
                        "prompt": "Should skip",
                        "reference_images": [str(ref_img)],
                        "target_video_path": str(out_existing),
                    },
                ],
                auto_start=False,
            )
            assert added == 3
            assert (tp / ".colab_task_queue.json").is_file()
            sched1.cleanup()

            # Simulate already_done.mp4 appearing on disk before restart
            out_existing.parent.mkdir(parents=True, exist_ok=True)
            out_existing.write_bytes(_MINIMAL_MP4)

            # Fresh scheduler restores queue in paused state & skips already_done
            pool2 = ColabPoolModel(tp)
            node = pool2.upsert_node({
                "node_id": "n_fl",
                "name": "FL2VA-Node",
                "source_type": "manual_tunnel",
                "deploy_profile": "fl2va_hq",
            })
            sched2 = ColabH3Scheduler(pool2, _MockPluginServer())
            assert sched2.is_queue_paused() is True
            snap = sched2.get_queue_snapshot()
            assert len(snap["pending"]) == 2
            assert any(t["task_id"] == "t_skip" and t["status"] == "已完成(已存在)" for t in snap["completed"])

            # Connect FL2VA-only node -> queue is paused, nothing runs yet
            url = f"http://127.0.0.1:{srv.server_port}"
            sched2.connect_manual_node(node["node_id"], url, tok, sync=True)
            time.sleep(0.15)
            app.processEvents()
            assert len(state["prompts"]) == 0

            # Start queue -> MUST skip t_r2v (strict capability match!) and execute t_auto as FL2VA!
            res = sched2.start_queue()
            assert res["started"] == 2 and res["ready_nodes"] == 1
            for _ in range(100):
                app.processEvents()
                if out_auto.is_file() and not sched2.get_queue_snapshot()["active"]:
                    break
                time.sleep(0.05)

            assert out_auto.is_file() and is_colab_task_completed_on_disk({"target_video_path": str(out_auto)})
            assert not out_r2v_only.is_file(), "R2VA task MUST NOT be dispatched to an FL2VA-only node!"
            assert len(state["prompts"]) == 1
            assert state["prompts"][0]["104"]["class_type"] == "MiniMaxH3ImageToVideo"
            # Verify auto_shutdown default False kept node online
            assert pool2.get_node("n_fl")["state"] == "ready"
            # Pause queue works cleanly
            sched2.pause_queue()
            assert sched2.is_queue_paused() is True

            # Verify ColabComputeTabWidget constructs compactly with 6 columns & production toolbar
            tab = ColabComputeTabWidget(pool2, sched2)
            assert tab.tbl_tasks.columnCount() == 6
            assert tab.minimumSizeHint().width() <= 1050, f"Colab tab too wide: {tab.minimumSizeHint().width()}"
            tab.close()
            sched2.cleanup()
    finally:
        ccc.probe_mp4_streams = orig_probe
        srv.shutdown()
        srv.server_close()
    print("PASS - Test 3: Scheduler persistence, disk-skip, strict capability match, pause/resume & UI")


def _make_mock_ws(ws_id: str, ws_name: str, base_path: Path):
    base_path.mkdir(parents=True, exist_ok=True)
    sm = SimpleNamespace(get_base_path=lambda: str(base_path))
    return SimpleNamespace(
        workspace_id=ws_id,
        workspace_name=ws_name,
        storage_manager=sm,
        detail_widget=None,
        list_projects=None,
    )


def test_4_parallel_multi_workspace_hosted_container(app):
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        ws1 = _make_mock_ws("ws_1", "项目管理", tp / "ws1")
        ws2 = _make_mock_ws("ws_kid", "小孩", tp / "ws_kid")
        ws_list = [ws1, ws2]
        cm = ConfigManager(tp)
        ps = _MockPluginServer(clients=[
            {"client_id": "c_flow_1", "platform": "flow", "points_known": True, "remaining_points": 50},
            {"client_id": "c_flow_2", "platform": "flow", "points_known": True, "remaining_points": 50},
        ])
        mw = SimpleNamespace(
            workspace_dir=tp,
            config_manager=cm,
            template_manager=None,
            active_workspace=ws1,
            get_all_workspaces=lambda: list(ws_list),
            browser_manager_model=None,
            browser_manager_tab=None,
            update_plugin_status_ui=lambda: None,
        )

        container = HostedModeContainerWidget(ps, mw)
        assert container.channel_tabs.count() == 2
        ch1 = container.get_channel_for_workspace("ws_1")
        ch2 = container.get_channel_for_workspace("ws_kid")
        assert ch1 is not None and ch2 is not None and ch1 is not ch2

        # Distinct settings files & locked workspace binding
        assert ch1.settings_file.name == "hosted_mode.json"
        assert ch2.settings_file.name == "hosted_mode_ws_kid.json"
        assert ch1.combo_workspace.isEnabled() is False
        assert ch2.combo_workspace.isEnabled() is False
        assert ch1._target_workspace() is ws1
        assert ch2._target_workspace() is ws2

        # Distinct batch IDs & channel-isolated browser ownership
        bid1 = ch1._make_batch_id("p1#B1")
        bid2 = ch2._make_batch_id("p1#B1")
        assert bid1 != bid2 and bid1.startswith("ws_1::") and bid2.startswith("ws_kid::")

        ch1.batches = [{
            "id": bid1, "short": "P1-1", "project_path": str(tp / "ws1" / "p1"),
            "cid": "c_flow_1", "run_state": "生成中", "upload_state": "成功",
            "images": ["img_x.png"], "upload_failed": {},
            "ok": 0, "fail": 0, "done_paths": set(), "fail_msgs": {},
        }]
        ch1.plan = {"c_flow_1": {"cid": "c_flow_1", "batch_ids": [bid1], "email": "a@test.com", "iid": "ia", "who": "ia"}}
        ch1.running = True

        ch2.batches = [{
            "id": bid2, "short": "K1-1", "project_path": str(tp / "ws_kid" / "k1"),
            "cid": "c_flow_2", "run_state": "生成中", "upload_state": "成功",
            "images": ["img_y.png"], "upload_failed": {},
            "ok": 0, "fail": 0, "done_paths": set(), "fail_msgs": {},
        }]
        ch2.plan = {"c_flow_2": {"cid": "c_flow_2", "batch_ids": [bid2], "email": "b@test.com", "iid": "ib", "who": "ib"}}
        ch2.running = True

        assert "c_flow_1" in container.get_other_busy_cids(ch2)
        assert "c_flow_2" in container.get_other_busy_cids(ch1)

        # Event isolation: event for ch1's batch MUST NOT touch ch2
        ps.hosted_event_signal.emit({
            "type": "hosted_task_status",
            "client_id": "c_flow_1",
            "message": {
                "batch_id": bid1,
                "status": "success",
                "download_path": str(tp / "ws1" / "p1" / "01.mp4"),
            },
        })
        app.processEvents()
        assert len(ch1.batches[0]["done_paths"]) == 1
        assert len(ch2.batches[0]["done_paths"]) == 0

        # Late upload response isolation: ch2 must NOT absorb ch1's client upload response
        ch1.upload_group_active = True
        ch2.upload_group_active = True
        ps.rpc_response_signal.emit({
            "client_id": "c_flow_1",
            "message": {
                "action": "upload_images_response",
                "request_id": "late_req_unknown",
                "data": {"uploaded": [], "failed": ["img_x.png"], "errors": {"img_x.png": "boom"}},
            },
        })
        app.processEvents()
        assert ch2.batches[0].get("upload_state") == "成功"

        # Dynamic add/rename/remove workspace sync
        ws3 = _make_mock_ws("ws_new", "新项目", tp / "ws_new")
        ws_list.append(ws3)
        ws2.workspace_name = "小孩专组"
        container.refresh_workspace_combo()
        assert container.channel_tabs.count() == 3
        assert container.get_channel_for_workspace("ws_new") is not None
        assert "小孩专组" in container.channel_tabs.tabText(container.channel_tabs.indexOf(ch2))

        ws_list.remove(ws3)
        container.refresh_workspace_combo()
        assert container.channel_tabs.count() == 2
        assert container.get_channel_for_workspace("ws_new") is None

        # Compact minimum width check for 1K displays
        assert container.minimumSizeHint().width() <= 1050, f"Container too wide: {container.minimumSizeHint().width()}"

        # Clean up
        ch1.running = False
        ch2.running = False
        container.cleanup()
        container.close()
    print("PASS - Test 4: Multi-workspace parallel HostedModeContainerWidget isolation & dynamic sync")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_client_ua_and_deploy_script_fixes()
    test_2_packager_oral_story_bundle()
    test_3_scheduler_persistence_strict_matching_pause_resume(app)
    test_4_parallel_multi_workspace_hosted_container(app)
    print("ALL TESTS PASSED!")


if __name__ == "__main__":
    main()
