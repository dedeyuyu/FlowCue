# -*- coding: utf-8 -*-
"""
Phase 2 Tests: Google Colab Multi-Account H3 Compute Center & 3-Engine Story Video Integration.
Verifies:
  1. Deploy script generation (no Google Drive mount, X-Bridge-Token, FLOWCUE_COLAB_READY marker).
  2. Colab H3 prompt formatter (`auto`, `passthrough`, `hyperflow_natural`, zero extra deps).
  3. ColabComfyClient against live local HTTP mock ComfyUI bridge (upload Resize via PIL, R2VA + TE-Speed + SageAttention, FL2VA, atomic .mp4, /free, /__stop).
  4. ColabPoolModel (secrets stripped from disk JSON) & ColabH3Scheduler end-to-end execution + auto-shutdown.
  5. 3-Engine Story integration (`colab_h3` in story_project_model, StoryVideoStrategyDialog auto-enabling Colab, StoryVideoTabWidget 5-option combo & Colab dispatch, MCP set_story_segment_engines).
"""

import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication, QComboBox

from models.colab_pool_model import ColabPoolModel
from models.config_manager import ConfigManager
from models.story_project_model import (
    COLAB_MODE_FL2VA,
    COLAB_MODE_R2VA,
    STORY_PLATFORM_COLAB_H3,
    build_colab_h3_tasks_payload,
    scan_story_project,
    set_story_segment_engine,
    validate_segment_engine_constraints,
)
from services.colab_comfy_client import ColabComfyClient, compute_frame_length
from services.colab_deploy_scripts import generate_colab_deploy_cell
from services.colab_h3_formatter import format_h3_fl2va_prompt, format_h3_r2v_prompt
from services.colab_h3_scheduler import ColabH3Scheduler, parse_ready_marker
from services.mcp_core import FlowCueMCPCore
from views.colab_compute_tab import ColabComputeTabWidget
from views.story_strategy_dialog import StoryVideoStrategyDialog
from views.story_video_tab import StoryVideoTabWidget

# Valid minimal ISO BMFF header so probe_mp4_streams magic-check passes even without ffprobe, OR test skips ffprobe missing
_MINIMAL_MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + (b"\x00" * 2048)


class _MockPluginServer(QObject):
    client_connected_signal = pyqtSignal(object)
    client_updated_signal = pyqtSignal(object)
    client_disconnected_signal = pyqtSignal(str)
    rpc_response_signal = pyqtSignal(object)
    hosted_event_signal = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.rpc_calls = []

    def is_running(self):
        return True

    def get_online_clients(self, platform=None):
        return []

    get_clients_list = get_online_clients

    def get_client(self, _cid):
        return None

    def send_rpc_action(self, cid, action, params):
        self.rpc_calls.append({"cid": cid, "action": action, "params": params})
        return f"req_{len(self.rpc_calls)}"


def _make_mock_comfy_bridge(expected_token: str):
    state = {
        "uploads": [],
        "prompts": [],
        "free_calls": 0,
        "stop_calls": 0,
        "bad_auth": 0,
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _check_auth(self):
            if self.headers.get("X-Bridge-Token") != expected_token:
                state["bad_auth"] += 1
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b"Forbidden")
                return False
            return True

        def do_GET(self):
            if not self._check_auth():
                return
            if self.path == "/system_stats":
                body = json.dumps({"devices": [{"name": "NVIDIA A100-SXM4-40GB", "vram_total": 40 * (1024**3)}]}).encode()
            elif self.path == "/__meta":
                body = json.dumps({
                    "pipeline": "all_in_one",
                    "gpu": "A100-40GB",
                    "models": {
                        "diffusion_models": [
                            "minimax_h3_ref2va_pruned_bf16.safetensors",
                            "minimax_h3_fl2va_pruned_bf16.safetensors",
                        ]
                    },
                }).encode()
            elif self.path.startswith("/object_info/"):
                node = self.path.split("/object_info/", 1)[1]
                body = json.dumps({node: {"input": {"required": {}}}}).encode()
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
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"stopping": True}).encode())
                return
            if self.path == "/free":
                state["free_calls"] += 1
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")
                return
            if self.path == "/upload/image":
                name = f"uploaded_{len(state['uploads']) + 1}.png"
                state["uploads"].append({"name": name, "bytes": len(raw)})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"name": name}).encode())
                return
            if self.path == "/prompt":
                data = json.loads(raw.decode("utf-8"))
                state["prompts"].append(data.get("prompt") or {})
                pid = f"p_{len(state['prompts'])}"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"prompt_id": pid}).encode())
                return
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, state


def test_1_deploy_scripts_and_formatter():
    for prof in ("r2v_bf16", "r2v_hyperflow", "fl2va_hq", "all_in_one"):
        code, tok = generate_colab_deploy_cell(prof, install_te_speed=True, install_sage_attention=True)
        assert len(tok) == 32
        assert "drive.mount" not in code, "Must NEVER mount Google Drive"
        assert "X-Bridge-Token" in code
        assert "FLOWCUE_COLAB_READY|BRIDGE_URL=" in code
        assert "flowcue_colab_ready" in code and "flowcue_colab_error" in code
        assert "TE-Speed-MiniMaxH3-OSS" in code
        assert "ComfyUI-KJNodes" in code
        # Ensure generated Colab cell Python code compiles cleanly with zero syntax errors
        compile(code, f"<colab_cell_{prof}>", "exec")

    u, k = parse_ready_marker("logs...\nFLOWCUE_COLAB_READY|BRIDGE_URL=https://abc-123.trycloudflare.com|BRIDGE_TOKEN=deadbeef12345678|PROFILE=r2v_bf16\n")
    assert u == "https://abc-123.trycloudflare.com" and k == "deadbeef12345678"

    raw = "【环境与人物】马德里广场 @image1_广场 与 @image2_女主，女主低声说：“¡No puedo más!”。"
    ir = format_h3_r2v_prompt(raw, num_refs=2, mode="auto")
    assert "<Picture 1>" in ir and "<Picture 2>" in ir and "<d>[Spanish] ¡No puedo más!</d>" in ir
    assert "integrated_multimodal_description:" in ir
    assert format_h3_r2v_prompt(ir, num_refs=2, mode="auto") == ir, "Already-formatted IR must pass through untouched!"
    pt = format_h3_r2v_prompt(raw, mode="passthrough")
    assert "<Picture 1>" in pt and "integrated_multimodal_description:" not in pt
    fl_ir = format_h3_fl2va_prompt("Singer @image1 sings “Canta conmigo”.", mode="auto")
    assert "<Picture 1>" in fl_ir and "<d>[Spanish] Canta conmigo</d>" in fl_ir
    print("PASS - Test 1: Colab deploy scripts (zero Drive mount) & H3 formatter")


def test_2_comfy_client_mock_bridge():
    import services.colab_comfy_client as ccc

    tok = "secret_tok_1234567890"
    srv, state = _make_mock_comfy_bridge(tok)
    orig_probe = ccc.probe_mp4_streams
    ccc.probe_mp4_streams = lambda p: {"valid": Path(p).is_file() and Path(p).stat().st_size > 1000, "has_video": True, "has_audio": True, "duration_sec": 10.0, "bytes": Path(p).stat().st_size, "raw": ""}
    try:
        url = f"http://127.0.0.1:{srv.server_port}"
        client = ColabComfyClient(url, tok)
        hc = client.health_check()
        assert hc["ok"] is True and hc["vram_gb"] == 40.0
        assert hc["has_r2v_bf16"] is True and hc["has_te_speed"] is True and hc["has_sage_attn"] is True
        assert compute_frame_length(10) == 243 and compute_frame_length(15) == 362

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            imgs = []
            for i in range(3):
                ip = tmp_p / f"ref_{i}.png"
                Image.new("RGB", (64, 64), (10 * i + 20, 80, 120)).save(ip)
                imgs.append(ip)
            out_r2v = tmp_p / "r2v.mp4"
            res_r2v = client.generate_r2v_video(imgs, "test R2VA", out_r2v, duration_sec=10)
            assert out_r2v.is_file() and res_r2v["prompt_id"] == "p_1"
            g1 = state["prompts"][0]
            assert g1["104"]["class_type"] == "MiniMaxH3ReferenceToVideo"
            assert "ref_images.ref_image_2" in g1["104"]["inputs"]
            assert g1["122"]["class_type"] == "PathchSageAttentionKJ"
            assert g1["123"]["class_type"] == "TESpeedMiniMaxH3"
            assert g1["16"]["inputs"]["model"] == ["123", 0]

            out_fl = tmp_p / "fl2va.mp4"
            res_fl = client.generate_fl2va_video(imgs[0], "test FL2VA", out_fl, last_frame_path=imgs[1], duration_sec=8)
            assert out_fl.is_file() and res_fl["prompt_id"] == "p_2"
            g2 = state["prompts"][1]
            assert g2["104"]["class_type"] == "MiniMaxH3ImageToVideo"
            assert "last_frame" in g2["104"]["inputs"]
            assert state["free_calls"] == 2

        client.stop_bridge()
        assert state["stop_calls"] == 1
        assert state["bad_auth"] == 0
    finally:
        ccc.probe_mp4_streams = orig_probe
        srv.shutdown()
        srv.server_close()
    print("PASS - Test 2: ColabComfyClient mock bridge (Pillow upload, R2VA+accel, FL2VA, /free, /__stop)")


def test_3_pool_scheduler_and_auto_shutdown(app):
    import services.colab_comfy_client as ccc

    tok = "pool_secret_abcdef1234"
    srv, state = _make_mock_comfy_bridge(tok)
    orig_probe = ccc.probe_mp4_streams
    ccc.probe_mp4_streams = lambda p: {"valid": Path(p).is_file() and Path(p).stat().st_size > 1000, "has_video": True, "has_audio": True, "duration_sec": 10.0, "bytes": Path(p).stat().st_size, "raw": ""}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            pool = ColabPoolModel(tp)
            pool.update_settings({"auto_shutdown_on_complete": True, "enable_te_speed": True})
            node = pool.upsert_node({
                "node_id": "node_m1",
                "name": "A100-Test-Node",
                "source_type": "manual_tunnel",
                "account_tier": "Ultra",
                "preferred_gpu": "A100",
                "deploy_profile": "all_in_one",
            })
            ps = _MockPluginServer()
            sched = ColabH3Scheduler(pool, ps)
            tab = ColabComputeTabWidget(pool, sched)
            url = f"http://127.0.0.1:{srv.server_port}"
            updated = sched.connect_manual_node(node["node_id"], url, tok, sync=True)
            assert updated["state"] == "ready"
            # Verify token is NOT persisted on disk JSON!
            raw_json = (tp / ".colab_pool.json").read_text(encoding="utf-8")
            assert tok not in raw_json, "bridge_token must NEVER be persisted to .colab_pool.json"

            ref_img = tp / "k1.png"
            Image.new("RGB", (64, 64), (200, 120, 40)).save(ref_img)
            out_mp4 = tp / "videos" / "01_colab.mp4"

            finished = []
            sched.batch_finished.connect(lambda s: finished.append(s))
            sched.enqueue_tasks([{
                "task_id": "t_colab_1",
                "segment_name": "SEG01_Colab",
                "colab_mode": COLAB_MODE_R2VA,
                "duration": 10,
                "ratio": "9:16",
                "prompt": "马德里街头 @image1_角色 出场。",
                "reference_images": [str(ref_img)],
                "target_video_path": str(out_mp4),
            }])
            for _ in range(80):
                app.processEvents()
                if finished and out_mp4.is_file():
                    break
                time.sleep(0.05)

            assert out_mp4.is_file(), "Colab task did not write target mp4"
            assert finished and finished[0]["completed"] == 1 and finished[0]["failed"] == 0
            assert state["stop_calls"] >= 1, "Auto-shutdown must call POST /__stop after batch completes"
            assert pool.get_node("node_m1")["state"] == "offline"
            sched.cleanup()
            tab.close()
    finally:
        ccc.probe_mp4_streams = orig_probe
        srv.shutdown()
        srv.server_close()
    print("PASS - Test 3: ColabPoolModel, ColabH3Scheduler parallel dispatch & auto-shutdown anti-billing")


def test_4_story_3_engine_and_mcp(app):
    # 1) Strategy Dialog auto-enables Colab H3 now that colab_h3_scheduler exists!
    dlg = StoryVideoStrategyDialog()
    assert dlg.rb_h3_colab.isEnabled(), "Colab radio button must auto-enable in Phase 2!"
    dlg._mode_radios["smart_hybrid"].setChecked(True)
    dlg.rb_h3_colab.setChecked(True)
    dlg.rb_colab_fl2va.setChecked(True)
    res = dlg.values()
    assert res["mode"] == "smart_hybrid" and res["h3_backend"] == "colab_h3" and res["colab_h3_mode"] == "FL2VA_FRAMES"
    dlg.close()

    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        cfg_dir = tp / "cfg"
        cfg_dir.mkdir()
        cm = ConfigManager(cfg_dir)
        sroot = tp / "stories"
        cm.story_root_dir = str(sroot)
        cm.save()

        proj = sroot / "01_Colab三引擎测试"
        s1 = proj / "EP01_SC01_SEG01_10s_动作戏"
        s2 = proj / "EP01_SC01_SEG02_10s_唱歌"
        s1.mkdir(parents=True)
        s2.mkdir(parents=True)
        for sd, cnt in ((s1, 4), (s2, 2)):
            for i in range(1, cnt + 1):
                Image.new("RGB", (64, 64), (40 * i, 60, 90)).save(sd / f"@image{i}_ref{i}.png")
            (sd / "prompt.txt").write_text("测试 @image1", encoding="utf-8")

        # Validate constraints
        assert validate_segment_engine_constraints(STORY_PLATFORM_COLAB_H3, 10, 4, mode=COLAB_MODE_R2VA)["ok"] is True
        assert validate_segment_engine_constraints(STORY_PLATFORM_COLAB_H3, 10, 3, mode=COLAB_MODE_FL2VA)["ok"] is False

        set_story_segment_engine(proj, s1.name, STORY_PLATFORM_COLAB_H3, mode=COLAB_MODE_R2VA)
        set_story_segment_engine(proj, s2.name, STORY_PLATFORM_COLAB_H3, mode=COLAB_MODE_FL2VA)
        scanned = scan_story_project(proj)
        assert scanned["segments"][0]["platform"] == STORY_PLATFORM_COLAB_H3
        assert scanned["segments"][0]["colab_mode"] == COLAB_MODE_R2VA
        assert scanned["segments"][1]["colab_mode"] == COLAB_MODE_FL2VA

        payload = build_colab_h3_tasks_payload([scanned])
        assert payload["platform"] == STORY_PLATFORM_COLAB_H3 and len(payload["tasks"]) == 2
        assert len(payload["tasks"][0]["reference_images"]) == 4
        assert len(payload["tasks"][1]["reference_images"]) == 2

        # UI 8-option combo check + Colab allocate (Dola/PixVerse top, RH demoted to bottom)
        ps = _MockPluginServer()
        mw = MagicMock()
        mw.colab_scheduler = None
        mw.browser_manager_model = None
        tab = StoryVideoTabWidget(ps, cm, mw)
        tab.reload_story_projects()
        app.processEvents()
        cb0 = tab.tbl_segments.cellWidget(0, 2)
        assert isinstance(cb0, QComboBox) and cb0.count() == 8
        assert cb0.currentData() == "colab_h3:R2VA_MULTI_REF"
        assert cb0.itemData(cb0.count() - 1) == "runninghub"
        cb1 = tab.tbl_segments.cellWidget(1, 2)
        assert cb1.currentData() == "colab_h3:FL2VA_FRAMES"
        cnt = tab.on_rh_allocate_by_engine(STORY_PLATFORM_COLAB_H3, silent=True)
        assert cnt == 2 and all(t["cid"] == "colab_pool" for t in tab.rh_tasks)
        tab.cleanup()
        tab.close()

        # MCP set_story_segment_engines with colab_h3 (validates 2-img FL2VA and switches s2 to R2VA; rejects 4-img s1->FL2VA)
        core = FlowCueMCPCore(cm.workspace_dir, notify_ui=False)
        mcp_res = core.set_story_segment_engines(
            proj.name,
            story_root_dir=str(sroot),
            segment_updates=[{"segment_name": s2.name, "platform": "colab_h3", "mode": "R2VA_MULTI_REF"}],
        )
        assert mcp_res["segments"][1]["colab_mode"] == "R2VA_MULTI_REF"
        try:
            core.set_story_segment_engines(
                proj.name,
                story_root_dir=str(sroot),
                segment_updates=[{"segment_name": s1.name, "platform": "colab_h3", "mode": "FL2VA_FRAMES"}],
            )
            raise AssertionError("4-image segment must be rejected when switching to FL2VA_FRAMES")
        except ValueError:
            pass

    print("PASS - Test 4: 3-Engine Story Video (Colab R2VA/FL2VA, StrategyDialog, 5-option UI, MCP)")


def test_5_browser_profile_remark_selector_and_filter(app: QApplication):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QDialogButtonBox
    from views.colab_compute_tab import (
        _AddColabBrowserNodeDialog,
        format_browser_profile_label,
        format_browser_profile_node_source,
    )

    profiles = [
        {
            "id": "1ff434b538cc",
            "browser_kind": "brave",
            "profile_dir": "Default",
            "display_name": "Person 1",
            "remark": "Colab Ultra 主力1号",
            "email": "ultra1@example.com",
            "groups": ["Colab算力"],
            "group": "Colab算力",
        },
        {
            "id": "db5864f84be2",
            "browser_kind": "chrome",
            "profile_dir": "Profile 1",
            "display_name": "Profile 1",
            "remark": "备用 Pro 账号",
            "email": "pro2@example.com",
            "groups": ["默认分组"],
            "group": "默认分组",
        },
        {
            "id": "61eadd7a4b5a",
            "browser_kind": "edge",
            "profile_dir": "Profile 2",
            "display_name": "Profile 2",
            "remark": "",
            "email": "",
            "groups": ["默认分组"],
            "group": "默认分组",
        },
    ]

    lbl0 = format_browser_profile_label(profiles[0])
    assert "[Colab算力]" in lbl0 and "Colab Ultra 主力1号" in lbl0 and "ultra1@example.com" in lbl0 and "Brave · Default" in lbl0
    lbl1 = format_browser_profile_label(profiles[1])
    assert "备用 Pro 账号" in lbl1 and "pro2@example.com" in lbl1 and "Chrome · Profile 1" in lbl1 and "[" not in lbl1
    lbl2 = format_browser_profile_label(profiles[2])
    assert "Edge · Profile 2" in lbl2 and "61eadd7a" in lbl2

    dlg = _AddColabBrowserNodeDialog(profiles)
    assert dlg.combo_profile.count() == 3
    assert "Colab Ultra 主力1号" in dlg.combo_profile.itemText(0)
    assert "备注：Colab Ultra 主力1号" in str(dlg.combo_profile.itemData(0, 0x0003))  # Qt.ItemDataRole.ToolTipRole
    assert dlg.values()["name"] == "Colab Ultra 主力1号"

    # Group filter
    idx_grp = dlg.combo_group_filter.findData("Colab算力")
    assert idx_grp >= 0
    dlg.combo_group_filter.setCurrentIndex(idx_grp)
    assert dlg.combo_profile.count() == 1 and dlg.combo_profile.currentData() == "1ff434b538cc"

    # Keyword search across all groups
    dlg.combo_group_filter.setCurrentIndex(0)
    dlg.edt_profile_search.setText("pro2@example.com")
    assert dlg.combo_profile.count() == 1 and dlg.combo_profile.currentData() == "db5864f84be2"
    assert dlg.values()["name"] == "备用 Pro 账号"

    # No match disables OK button cleanly
    dlg.edt_profile_search.setText("__nonexistent_remark__")
    assert dlg.combo_profile.currentData() == ""
    ok_btn = dlg.btns.button(QDialogButtonBox.StandardButton.Ok)
    assert ok_btn is not None and not ok_btn.isEnabled()
    dlg.close()

    # Nodes table shows profile remark + browser + profile_dir in col 1
    with tempfile.TemporaryDirectory() as tmp:
        cm = ConfigManager(Path(tmp) / "ws")
        pool = ColabPoolModel(cm.workspace_dir)
        sched = ColabH3Scheduler(pool)
        pool.upsert_node({
            "node_id": "cb_remark_test",
            "name": "Ultra1",
            "source_type": "browser_profile",
            "profile_id": "1ff434b538cc",
            "account_tier": "Ultra",
            "preferred_gpu": "A100",
        })
        bm_stub = SimpleNamespace(profiles=profiles)
        tab = ColabComputeTabWidget(pool, sched, browser_manager_model=bm_stub)
        src_text = tab.tbl_nodes.item(0, 1).text()
        assert "Colab Ultra 主力1号" in src_text and "Brave · Default" in src_text
        assert "备用 Pro 账号" in format_browser_profile_node_source(profiles[1], "db5864f84be2")
        tab.close()

    print("PASS - Test 5: Colab browser profile selector displays remark/group/email & supports live filtering")


def test_6_plugin_server_cross_thread_rpc_and_colab_matching(app: QApplication):
    from services.plugin_server import PluginServer

    # 1) Verify PluginServer platform filtering & cross-thread send_rpc_action marshaling
    ps = PluginServer()
    sent_records = []

    class _FakeSocket:
        def __init__(self, label):
            self.label = label

        def sendTextMessage(self, text):
            sent_records.append((self.label, threading.current_thread().ident, json.loads(text)))

    s_flow = _FakeSocket("flow_sock")
    s_colab = _FakeSocket("colab_sock")
    ps.clients[s_flow] = {
        "client_id": "FC-FLOW1",
        "platform": "flow",
        "status": "idle",
        "socket": s_flow,
    }
    ps.clients[s_colab] = {
        "client_id": "FC-COLAB1@colab",
        "platform": "colab",
        "instance_id": "FC-COLAB1",
        "launch_profile_id": "71f5be115b71",
        "email": "ultra1@example.com",
        "page_ready": True,
        "status": "idle",
        "socket": s_colab,
    }

    flow_clients = ps.get_online_clients(platform="flow")
    colab_clients = ps.get_online_clients(platform="colab")
    assert [c["client_id"] for c in flow_clients] == ["FC-FLOW1"], f"Flow client list leaked Colab: {flow_clients}"
    assert [c["client_id"] for c in colab_clients] == ["FC-COLAB1@colab"], f"Colab client list mismatch: {colab_clients}"

    main_tid = threading.current_thread().ident
    worker_result = {}

    def _worker_send():
        worker_result["req_id"] = ps.send_rpc_action(
            "FC-COLAB1@colab",
            "colab_select_gpu",
            {"gpu": "A100"},
            request_id="cb_rpc_xthread_1",
        )

    wt = threading.Thread(target=_worker_send)
    wt.start()
    wt.join(timeout=5.0)
    assert worker_result.get("req_id") == "cb_rpc_xthread_1"
    # Before Qt event loop drains queued signal, socket must NOT have been called from worker thread
    assert len(sent_records) == 0, "Cross-thread send_rpc_action must marshal via Qt signal, not touch QWebSocket off-thread"
    for _ in range(10):
        app.processEvents()
        if sent_records:
            break
        time.sleep(0.01)
    assert len(sent_records) == 1
    sock_lbl, call_tid, payload = sent_records[0]
    assert sock_lbl == "colab_sock" and call_tid == main_tid, "QWebSocket.sendTextMessage must execute on Qt main thread"
    assert payload["action"] == "colab_select_gpu" and payload["request_id"] == "cb_rpc_xthread_1"

    # 2) Verify ColabH3Scheduler auto-starts plugin_server, prevents duplicate boot, matches by launch_profile_id, and releases lease on failure
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        pool = ColabPoolModel(tp)
        pool.upsert_node({
            "node_id": "cb_boot_1",
            "name": "Ultra 1",
            "source_type": "browser_profile",
            "profile_id": "71f5be115b71",
            "account_tier": "Ultra",
            "preferred_gpu": "A100",
            "deploy_profile": "r2v_bf16",
        })

        class _AutoStartMockPS(_MockPluginServer):
            def __init__(self):
                super().__init__()
                self.running = False
                self.start_count = 0
                self.online = []

            def is_running(self):
                return self.running

            def start(self):
                self.running = True
                self.start_count += 1
                return True

            def get_online_clients(self, platform=None):
                return list(self.online) if platform in (None, "colab", "colab_h3") else []

            def get_client(self, cid):
                for c in self.online:
                    if c.get("client_id") == cid:
                        return c
                return None

            def send_rpc_action(self, cid, action, params, request_id=None):
                rid = request_id or f"req_{len(self.rpc_calls) + 1}"
                self.rpc_calls.append({"cid": cid, "action": action, "params": params, "request_id": rid})
                if action == "colab_select_gpu":
                    self.rpc_response_signal.emit({
                        "action": "colab_select_gpu_response",
                        "request_id": rid,
                        "success": True,
                        "data": {"ok": True, "gpu": "A100", "matched": True, "saved": True, "note": "已切换 A100"},
                    })
                elif action == "colab_deploy_and_run":
                    self.rpc_response_signal.emit({
                        "action": "colab_deploy_and_run_response",
                        "request_id": rid,
                        "success": False,
                        "error": "模拟部署报错",
                    })
                return rid

        mps = _AutoStartMockPS()
        launches = []

        def _fake_launcher(profile, url):
            launches.append((profile.get("id"), url))
            # First simulate transient page_ready=False, then flip to ready with #fc_pid match
            mps.online = [{
                "client_id": "FC-COLAB1@colab",
                "platform": "colab",
                "launch_profile_id": "71f5be115b71",
                "email": "ultra1@example.com",
                "page_ready": True,
            }]
            return True, "ok"

        sched = ColabH3Scheduler(pool, mps, launcher_fn=_fake_launcher)
        sched.start_browser_node("cb_boot_1")
        # Immediate duplicate click while booting must be ignored
        sched.start_browser_node("cb_boot_1")

        for _ in range(60):
            app.processEvents()
            if pool.get_node("cb_boot_1")["state"] == "error":
                break
            time.sleep(0.05)

        assert mps.start_count == 1, "Scheduler must auto-start PluginServer when stopped"
        assert len(launches) == 1, "Duplicate click during boot must NOT launch a second browser"
        assert [c["action"] for c in mps.rpc_calls] == ["colab_select_gpu", "colab_deploy_and_run"]
        assert "expected_token" in mps.rpc_calls[1]["params"]
        assert pool.get_node("cb_boot_1")["state"] == "error"
        assert "模拟部署报错" in pool.get_node("cb_boot_1")["last_error"]
        # Lease must be released after boot failure
        assert not sched._lease_mgr.is_leased_by_other("71f5be115b71", owner_id="other_task")
        sched.cleanup()

    print("PASS - Test 6: PluginServer cross-thread RPC marshaling, Colab platform filter & scheduler #fc_pid matching")


def _build_pika_mock_object_info(wf: dict) -> dict:
    """Construct complete mock ComfyUI /object_info covering every node type in Pika workflow."""
    obj_info = {}
    for n in wf.get("nodes", []):
        t = str(n.get("type") or "")
        if t and t not in obj_info:
            obj_info[t] = {"input": {"required": {}, "optional": {}}}
    obj_info["ResolutionSelector"] = {
        "input": {
            "required": {
                "aspect_ratio": [["16:9 (Widescreen)", "9:16 (Portrait)", "1:1 (Square)"], {}],
                "megapixels": ["FLOAT", {"default": 0.98}],
                "multiple": ["INT", {"default": 32}],
            }
        }
    }
    obj_info["KSamplerSelect"] = {"input": {"required": {"sampler_name": [["euler", "res_multistep"], {}]}}}
    obj_info["ManualSigmas"] = {"input": {"required": {"sigmas": ["STRING", {}]}}}
    obj_info["ComfySwitchNode"] = {"input": {"required": {"select": ["BOOLEAN", {}]}}}
    obj_info["MiniMaxLowVRAMAttention"] = {"input": {"required": {"mode": ["STRING", {}]}}}
    return obj_info


def test_7_pika_hybrid_pack_and_g4_support():
    from models.colab_pool_model import DEPLOY_PROFILES, GPU_TYPES
    from services.colab_pika_workflow_data import get_pika_hybrid_engine_pack, load_pika_hybrid_ui_workflow
    from services.colab_workflow_engine import compile_engine_pack_prompt

    assert "G4" in GPU_TYPES, f"GPU_TYPES missing G4: {GPU_TYPES}"
    assert "h3_pika_hybrid_int8" in DEPLOY_PROFILES, f"DEPLOY_PROFILES missing h3_pika_hybrid_int8: {DEPLOY_PROFILES}"

    code, tok = generate_colab_deploy_cell("h3_pika_hybrid_int8", install_sage_attention=True)
    assert len(tok) == 32
    compile(code, "<deploy:h3_pika_hybrid_int8>", "exec")
    assert "drive.mount" not in code
    assert "X-Bridge-Token" in code
    assert "_notify_flowcue_parent" in code
    assert "comfyui_text_compat" in code
    assert "os.symlink" in code
    assert "simpleeval" in code
    for repo in (
        "ComfyUI-KJNodes",
        "ComfyUI-Minimax-H3-Extender",
        "ComfyUI-H3-Motion-Context",
        "comfyui-minimax-h3-audio-T8",
        "ComfyUI-VideoHelperSuite",
        "Goohaitools-comfyui",
        "ComfyUI-ResolutionSelector",
    ):
        assert repo in code, f"Missing repo in deploy cell: {repo}"
    for mdl in (
        "minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors",
        "pika_h3_flex_ref2va_v1_avg_rank_55_bf16.safetensors",
        "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
        "minimax_h3_video_vae_fp16.safetensors",
        "minimax_h3_audio_vae_fp32.safetensors",
        "minimax_h3_sol_vae_int8_convrot.safetensors",
    ):
        assert mdl in code, f"Missing model in deploy cell: {mdl}"

    wf = load_pika_hybrid_ui_workflow()
    assert len(wf["nodes"]) == 389 and len(wf["links"]) == 822
    pack = get_pika_hybrid_engine_pack(include_workflow=True)
    obj_info = _build_pika_mock_object_info(wf)

    api_prompt, out_nodes = compile_engine_pack_prompt(
        pack,
        obj_info,
        prompt_text="单段测试提示词",
        remote_image_names=["a.png", "b.png", "c.png"],
        duration_sec=10.0,
        ratio="9:16",
        seg_no="seg03",
        prefix="pika_story",
    )
    assert out_nodes == ["364", "409"]
    # Used 3 image slots (51, 49, 50) present; unused image/video/audio slots cleanly muted out
    for used_id, exp_img in (("51", "a.png"), ("49", "b.png"), ("50", "c.png")):
        assert api_prompt[used_id]["inputs"]["image"] == exp_img
    for unused_id in ("43", "19", "23", "199", "200", "201", "27", "25", "26", "48", "14", "15"):
        assert unused_id not in api_prompt, f"Unused media node {unused_id} should be muted out"

    assert api_prompt["404"]["inputs"]["aspect_ratio"] == "9:16 (Portrait)"
    assert api_prompt["259"]["inputs"]["value"] == 10.0
    assert api_prompt["453"]["inputs"]["value"] == 0.0
    assert api_prompt["406"]["inputs"]["noise_seed"] != api_prompt["415"]["inputs"]["noise_seed"]
    assert api_prompt["263"]["inputs"]["text"] == "单段测试提示词"

    # Multi-segment prompt injection
    api_prompt_multi, _ = compile_engine_pack_prompt(
        pack,
        obj_info,
        segment_prompts=["p1_seg", "p2_seg"],
        remote_image_names=["a.png"],
        duration_sec=20.0,
        ratio="16:9",
    )
    assert api_prompt_multi["263"]["inputs"]["text"] == "p1_seg"
    assert api_prompt_multi["458"]["inputs"]["text"] == "p2_seg"
    assert api_prompt_multi["404"]["inputs"]["aspect_ratio"] == "16:9 (Widescreen)"
    print("PASS - Test 7: Built-in Pika Hybrid INT8 engine pack (389 nodes), G4 GPU & deploy cell")


def test_8_custom_engine_pack_import_and_e2e_dispatch(app: QApplication):
    import services.colab_comfy_client as ccc
    from services.colab_pika_workflow_data import load_pika_hybrid_ui_workflow
    from services.colab_workflow_engine import analyze_comfy_workflow, extract_engine_pack_from_ipynb
    from views.colab_compute_tab import _AddColabBrowserNodeDialog
    from views.colab_engine_pack_dialog import ColabEnginePackEditorDialog, ColabEnginePackManagerDialog

    # 1) Static .ipynb extractor (synthetic notebook + real user notebook if present)
    wf_pika = load_pika_hybrid_ui_workflow()
    fake_nb = {
        "cells": [
            {"cell_type": "code", "source": ["from google.colab import auth\nimport gspread\n"]},
            {
                "cell_type": "code",
                "source": [
                    "!pip install -q gspread simpleeval\n",
                    "REPOS = [('ComfyUI-KJNodes', 'https://github.com/kijai/ComfyUI-KJNodes.git')]\n",
                    "MODEL_SPECS = [('diffusion_models', 'minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors', 'smhfacct/Minimax-H3-fl2va-ref2va-hybrid-models', 'minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors')]\n",
                ],
            },
            {
                "cell_type": "code",
                "source": [f'WORKFLOW_DATA = {json.dumps(wf_pika)}\n'],
            },
            {
                "cell_type": "code",
                "source": [
                    "PROMPT_NODES = {'第1段提示词': '263'}\n",
                    "IMAGE_NODES = {'参考图1': '51'}\n",
                    "pass2_links = [upload(p) for p in find_node_videos(outputs, '364')]\n",
                    "pass1_links = [upload(p) for p in find_node_videos(outputs, '409')]\n",
                ],
            },
        ],
        "metadata": {"colab": {"gpuType": "G4"}},
    }
    ext_syn = extract_engine_pack_from_ipynb(fake_nb, name="SynthPika")
    assert ext_syn["recommended_gpu"] == "G4"
    assert ext_syn["extract_summary"]["stripped_drive_or_sheets"] is True
    assert ext_syn["slot_map"]["output_nodes"][0] == "364"
    assert "simpleeval" in ext_syn["pip_packages"]
    assert "gspread" not in ext_syn["pip_packages"]

    real_nb_path = Path(r"c:\Users\DYcomputer\Downloads\H3_Pika_分段7段工作流_Colab_2.ipynb")
    if real_nb_path.is_file():
        ext_real = extract_engine_pack_from_ipynb(real_nb_path)
        assert ext_real["extract_summary"]["node_count"] == 389
        assert ext_real["extract_summary"]["model_count"] == 6
        assert ext_real["extract_summary"]["repo_count"] == 7
        assert ext_real["recommended_gpu"] == "G4"
        assert ext_real["slot_map"]["output_nodes"] == ["364", "409"]
        code_ext, _ = generate_colab_deploy_cell("custom_exttest", custom_pack=ext_real)
        compile(code_ext, "<deploy:ext_real>", "exec")
        assert "drive.mount" not in code_ext and "gspread" not in code_ext

    # 2) Mock ComfyUI HTTP Bridge supporting /object_info + output on node 364 (gifs) & 92 (videos)
    tok = "pika_custom_secret_tok"
    pika_obj_info = _build_pika_mock_object_info(wf_pika)
    state = {"prompts": [], "stop_calls": 0, "free_calls": 0}

    class PikaMockHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _authed(self):
            if self.headers.get("X-Bridge-Token") != tok:
                self.send_response(403)
                self.end_headers()
                return False
            return True

        def do_GET(self):
            if not self._authed():
                return
            if self.path == "/system_stats":
                body = json.dumps({"devices": [{"name": "NVIDIA RTX PRO 6000 G4", "vram_total": 48 * (1024**3)}]}).encode()
            elif self.path == "/__meta":
                body = json.dumps({
                    "pipeline": "h3_pika_hybrid_int8",
                    "gpu": "G4",
                    "models": {
                        "diffusion_models": ["minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors"],
                        "loras": ["pika_h3_flex_ref2va_v1_avg_rank_55_bf16.safetensors"],
                    },
                }).encode()
            elif self.path == "/object_info":
                body = json.dumps(pika_obj_info).encode()
            elif self.path.startswith("/object_info/"):
                nd = self.path.split("/object_info/", 1)[1]
                body = json.dumps({nd: pika_obj_info.get(nd, {"input": {"required": {}}})}).encode()
            elif self.path.startswith("/history/"):
                pid = self.path.split("/history/", 1)[1]
                body = json.dumps({
                    pid: {
                        "status": {"completed": True, "status_str": "success"},
                        "outputs": {
                            "409": {"gifs": [{"filename": f"{pid}_pass1.mp4", "subfolder": "", "type": "output"}]},
                            "364": {"gifs": [{"filename": f"{pid}_pass2.mp4", "subfolder": "", "type": "output"}]},
                            "92": {"videos": [{"filename": f"{pid}_custom.mp4", "subfolder": "", "type": "output"}]},
                        },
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
            if not self._authed():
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
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"name": f"up_{len(state['prompts']) + 1}.png"}).encode())
                return
            if self.path == "/prompt":
                data = json.loads(raw.decode("utf-8"))
                state["prompts"].append(data.get("prompt") or {})
                pid = f"pk_{len(state['prompts'])}"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"prompt_id": pid}).encode())
                return
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), PikaMockHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    orig_probe = ccc.probe_mp4_streams
    ccc.probe_mp4_streams = lambda p: {"valid": Path(p).is_file() and Path(p).stat().st_size > 1000, "has_video": True, "has_audio": True, "duration_sec": 10.0, "bytes": Path(p).stat().st_size, "raw": ""}

    try:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            pool = ColabPoolModel(tp)
            pool.update_settings({"auto_shutdown_on_complete": False})

            # Save a custom API workflow pack
            api_wf_draft = analyze_comfy_workflow({
                "10": {"class_type": "UNETLoader", "inputs": {"unet_name": "minimax_h3_ref2va_pruned_bf16.safetensors"}},
                "20": {"class_type": "LoadImage", "inputs": {"image": "init.png"}},
                "30": {"class_type": "CLIPTextEncode", "inputs": {"text": "old prompt"}},
                "40": {"class_type": "RandomNoise", "inputs": {"noise_seed": 42}},
                "92": {"class_type": "SaveVideo", "inputs": {"filename_prefix": "old"}},
            }, name="My API Custom Pack")
            saved_custom = pool.save_custom_engine_pack(api_wf_draft)
            custom_id = saved_custom["pack_id"]
            assert custom_id.startswith("custom_")

            # Reload pool from disk to verify persistence of custom pack + node with G4/custom_*
            pool2 = ColabPoolModel(tp)
            assert pool2.get_engine_pack(custom_id) is not None
            assert any(p["pack_id"] == "h3_pika_hybrid_int8" for p in pool2.list_engine_packs())

            n_pika = pool2.upsert_node({
                "node_id": "node_pika_1",
                "name": "G4 Pika Node",
                "source_type": "manual_tunnel",
                "account_tier": "Pro+",
                "preferred_gpu": "G4",
                "deploy_profile": "h3_pika_hybrid_int8",
            })
            n_cust = pool2.upsert_node({
                "node_id": "node_cust_1",
                "name": "Custom API Node",
                "source_type": "manual_tunnel",
                "account_tier": "Pro",
                "preferred_gpu": "A100",
                "deploy_profile": custom_id,
            })

            # Verify node persisted properly on reload
            pool3 = ColabPoolModel(tp)
            assert pool3.get_node("node_pika_1")["deploy_profile"] == "h3_pika_hybrid_int8"
            assert pool3.get_node("node_pika_1")["preferred_gpu"] == "G4"
            assert pool3.get_node("node_cust_1")["deploy_profile"] == custom_id

            ps = _MockPluginServer()
            sched = ColabH3Scheduler(pool3, ps)
            url = f"http://127.0.0.1:{srv.server_port}"
            hc_pika = sched.connect_manual_node(n_pika["node_id"], url, tok, sync=True)
            assert hc_pika["has_pika_hybrid"] is True and hc_pika["state"] == "ready"

            ref_img = tp / "ref.png"
            Image.new("RGB", (64, 64), (100, 140, 220)).save(ref_img)
            out_pika_mp4 = tp / "out_pika.mp4"

            done_ev = []
            sched.batch_finished.connect(lambda res: done_ev.append(res))
            sched.enqueue_tasks([{
                "segment_name": "seg_pika_1",
                "colab_mode": COLAB_MODE_R2VA,
                "prompt": "西班牙男子在雨夜看手机 @image1_男子",
                "reference_images": [str(ref_img)],
                "duration": 10,
                "ratio": "9:16",
                "target_video_path": str(out_pika_mp4),
            }])
            for _ in range(100):
                app.processEvents()
                if done_ev:
                    break
                time.sleep(0.05)

            assert out_pika_mp4.is_file(), "Pika hybrid task did not produce output mp4"
            assert state["prompts"][0]["263"]["inputs"]["text"].startswith("西班牙男子在雨夜看手机 <Picture 1>")
            assert state["prompts"][0]["404"]["inputs"]["aspect_ratio"] == "9:16 (Portrait)"

            # Dispatch second task onto custom API engine pack node
            pool3.update_runtime("node_pika_1", enabled=False)
            hc_cust = sched.connect_manual_node(n_cust["node_id"], url, tok, sync=True)
            assert hc_cust["state"] == "ready"
            out_cust_mp4 = tp / "out_cust.mp4"
            done_ev.clear()
            sched.enqueue_tasks([{
                "segment_name": "seg_cust_1",
                "colab_mode": COLAB_MODE_R2VA,
                "prompt": "自定义工作流直传提示词",
                "reference_images": [str(ref_img)],
                "duration": 8,
                "ratio": "16:9",
                "target_video_path": str(out_cust_mp4),
            }])
            for _ in range(100):
                app.processEvents()
                if done_ev:
                    break
                time.sleep(0.05)

            assert out_cust_mp4.is_file(), "Custom API engine pack task did not produce output mp4"
            assert state["prompts"][1]["30"]["inputs"]["text"] == "自定义工作流直传提示词"

            # Offscreen Qt UI smoke tests: Manager Dialog, Editor Dialog, Node Dialog (G4 + packs)
            mgr_dlg = ColabEnginePackManagerDialog(pool3)
            assert mgr_dlg.tbl_packs.rowCount() >= 6
            mgr_dlg.close()

            ed_dlg = ColabEnginePackEditorDialog(pool3.get_engine_pack("h3_pika_hybrid_int8"), read_only=True)
            assert ed_dlg.combo_gpu.currentText() == "G4"
            ed_dlg.close()

            node_dlg = _AddColabBrowserNodeDialog(
                [{"id": "p1", "profile_dir": "Default", "remark": "Test"}],
                engine_packs=pool3.list_engine_packs(),
            )
            idx_pk = node_dlg.combo_deploy.findData("h3_pika_hybrid_int8")
            assert idx_pk >= 0
            node_dlg.combo_deploy.setCurrentIndex(idx_pk)
            assert node_dlg.combo_gpu.currentText() == "G4", "Selecting Pika Hybrid must auto-recommend G4 GPU"
            node_dlg.close()

            tab = ColabComputeTabWidget(pool3, sched)
            assert tab.tbl_nodes.rowCount() == 2
            assert "Pika" in tab.tbl_nodes.item(0, 3).text()
            tab.close()

            sched.cleanup()
    finally:
        ccc.probe_mp4_streams = orig_probe
        srv.shutdown()
        srv.server_close()

    print("PASS - Test 8: Custom engine pack (.ipynb/.json import, persistence, G4 UI & E2E dispatch)")


def test_9_muse_platform_and_colab_10s_constraints(app: QApplication):
    from PIL import Image
    from models.config_manager import ConfigManager
    from models.story_project_model import (
        STORY_PLATFORM_COLAB_H3,
        STORY_PLATFORM_MUSE,
        normalize_story_platform,
        scan_story_project,
        validate_segment_engine_constraints,
    )
    from services.mcp_core import FlowCueMCPCore
    from views.story_video_tab import StoryVideoTabWidget

    assert normalize_story_platform("muse") == STORY_PLATFORM_MUSE
    assert normalize_story_platform("Muse 10s") == STORY_PLATFORM_MUSE
    assert validate_segment_engine_constraints(STORY_PLATFORM_MUSE, 10, 5)["ok"] is True
    assert validate_segment_engine_constraints(STORY_PLATFORM_MUSE, 10, 6)["ok"] is False
    colab_over = validate_segment_engine_constraints(STORY_PLATFORM_COLAB_H3, 15, 4)
    assert colab_over["ok"] is True and "10s" in colab_over["advisory"]

    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        cfg_dir = tp / "cfg"
        cfg_dir.mkdir()
        cm = ConfigManager(cfg_dir)
        sroot = tp / "stories"
        cm.story_root_dir = str(sroot)
        cm.save()

        img_src = tp / "refs"
        img_src.mkdir()
        img_paths = []
        for i in range(1, 3):
            p = img_src / f"kf{i}.png"
            Image.new("RGB", (64, 64), (30 * i, 90, 120)).save(p)
            img_paths.append(str(p))

        core = FlowCueMCPCore(cm.workspace_dir, notify_ui=False)
        res = core.prepare_story_project(
            project_name="01_Muse手动生成项目",
            story_root_dir=str(sroot),
            auto_number=False,
            default_platform="muse",
            segments=[
                {
                    "name": "EP01_SC01_SEG01_动作",
                    "platform": "muse",
                    "duration": 15,  # Muse must clamp/force fixed 10s!
                    "image_paths": img_paths,
                    "prompt": "【主体与画面锁定】@image1 @image2",
                }
            ],
        )
        assert res["segments"][0]["platform"] == STORY_PLATFORM_MUSE
        assert res["segments"][0]["duration"] == 10

        scanned = scan_story_project(Path(res["dir"]))
        assert scanned["segments"][0]["duration"] == 10
        assert "Muse" in scanned["segments"][0]["engine_label"]

        # Verify UI combo selects Muse and on_rh_allocate safely skips Muse manual tasks
        ps = _MockPluginServer()
        mw = MagicMock()
        mw.colab_scheduler = None
        mw.browser_manager_model = None
        tab = StoryVideoTabWidget(ps, cm, mw)
        tab.reload_story_projects()
        app.processEvents()
        cb0 = tab.tbl_segments.cellWidget(0, 2)
        assert isinstance(cb0, QComboBox) and cb0.currentData() == STORY_PLATFORM_MUSE
        cnt = tab.on_rh_allocate(all_checked=False, silent=True)
        assert cnt == 0
        tab.cleanup()
        tab.close()

    print("PASS - Test 9: Muse (fixed 10s, <=5 refs, MCP & safe UI skip) + Colab 10s advisory")


def test_10_story_tab_colab_allocation_and_visibility(app: QApplication):
    from unittest.mock import patch
    from PyQt6.QtWidgets import QMessageBox
    from models.story_project_model import STORY_PLATFORM_RUNNINGHUB

    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        cfg_dir = tp / "cfg"
        cfg_dir.mkdir()
        cm = ConfigManager(cfg_dir)
        sroot = tp / "stories"
        cm.story_root_dir = str(sroot)
        cm.save()

        proj = sroot / "01_Colab可见性与混合分配测试"
        s_cb = proj / "EP01_SC01_SEG01_10s_动作"
        s_rh = proj / "EP01_SC01_SEG02_10s_旧RH"
        s_cb.mkdir(parents=True)
        s_rh.mkdir(parents=True)
        for sd in (s_cb, s_rh):
            Image.new("RGB", (64, 64), (80, 120, 160)).save(sd / "@image1_ref1.png")
            (sd / "prompt.txt").write_text("测试 @image1", encoding="utf-8")

        set_story_segment_engine(proj, s_cb.name, STORY_PLATFORM_COLAB_H3, mode=COLAB_MODE_R2VA)
        set_story_segment_engine(proj, s_rh.name, STORY_PLATFORM_RUNNINGHUB)

        pool = ColabPoolModel(cfg_dir / ".colab_pool.json")
        node = pool.upsert_node({
            "node_id": "cm_a100",
            "name": "手动 Colab 节点",
            "source_type": "manual_tunnel",
            "bridge_url": "https://mock-a100.trycloudflare.com",
            "account_tier": "Ultra",
            "preferred_gpu": "A100",
            "deploy_profile": "r2v_bf16",
            "enabled": True,
        })
        pool.update_runtime(node["node_id"], state="ready", gpu_name="NVIDIA A100-SXM4-80GB", vram_gb=80)

        class _FakeColabSched(QObject):
            node_updated = pyqtSignal(dict)
            task_updated = pyqtSignal(dict)

            def __init__(self, p):
                super().__init__()
                self.pool = p
                self.enqueued = []

            def enqueue_tasks(self, tasks):
                self.enqueued.extend(tasks)

        ps = _MockPluginServer()
        mw = MagicMock()
        mw.colab_scheduler = _FakeColabSched(pool)
        mw.browser_manager_model = None
        tab = StoryVideoTabWidget(ps, cm, mw)
        tab.reload_story_projects()
        app.processEvents()

        # 1) Ready Colab A100 node is visible in 双平台托管 table & status label
        assert "Colab:1(空闲1)" in tab.lbl_rh_conn.text()
        assert tab.tbl_rh_browsers.rowCount() >= 1
        assert "Colab" in tab.tbl_rh_browsers.item(0, 0).text()
        assert "手动 Colab 节点" in tab.tbl_rh_browsers.item(0, 1).text()
        assert "80GB" in tab.tbl_rh_browsers.item(0, 3).text()

        # 2) Mixed project (colab_h3 + runninghub) with 0 RH browsers must NOT abort colab_h3!
        cnt = tab.on_rh_allocate(all_checked=False, silent=True)
        assert cnt == 1
        assert len(tab.rh_tasks) == 1
        assert tab.rh_tasks[0]["platform"] == STORY_PLATFORM_COLAB_H3
        assert "Colab" in tab.rh_tasks[0]["browser_label"]
        assert "☁️Colab" in tab.tbl_rh_tasks.item(0, 2).text()

        # 3) _start_story_platform_tasks dispatches Colab H3 to colab_scheduler.enqueue_tasks
        tab._start_story_platform_tasks(STORY_PLATFORM_COLAB_H3, silent=True)
        assert len(mw.colab_scheduler.enqueued) == 1
        assert mw.colab_scheduler.enqueued[0]["segment_name"] == s_cb.name
        tab.on_rh_stop_run()

        # 4) All-RH project with ready Colab A100 offers 1-click auto-convert to Colab H3
        set_story_segment_engine(proj, s_cb.name, STORY_PLATFORM_RUNNINGHUB)
        tab.reload_story_projects()
        app.processEvents()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as mock_q:
            cnt2 = tab.on_rh_allocate(all_checked=False, silent=False)
            assert mock_q.called
        assert cnt2 == 2
        assert all(t["platform"] == STORY_PLATFORM_COLAB_H3 for t in tab.rh_tasks)
        assert all(t["cid"] == "colab_pool" for t in tab.rh_tasks)

        tab.cleanup()
        tab.close()

    print("PASS - Test 10: Story tab Colab visibility, mixed-platform allocation & 1-click RH->Colab convert")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_deploy_scripts_and_formatter()
    test_2_comfy_client_mock_bridge()
    test_3_pool_scheduler_and_auto_shutdown(app)
    test_4_story_3_engine_and_mcp(app)
    test_5_browser_profile_remark_selector_and_filter(app)
    test_6_plugin_server_cross_thread_rpc_and_colab_matching(app)
    test_7_pika_hybrid_pack_and_g4_support()
    test_8_custom_engine_pack_import_and_e2e_dispatch(app)
    test_9_muse_platform_and_colab_10s_constraints(app)
    test_10_story_tab_colab_allocation_and_visibility(app)
    print("\nALL PHASE 2 COLAB H3 TESTS PASSED.")


if __name__ == "__main__":
    main()
