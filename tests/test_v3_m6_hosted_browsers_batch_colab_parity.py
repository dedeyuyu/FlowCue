# -*- coding: utf-8 -*-
"""
FlowCue v3.0 Milestone 6 Parity Tests — Global Hosted, Browser Manager, Batch Generate, Colab & Coexistence.
Covers:
  - Classic 2.1.47 coexistence: port busy -> ephemeral fallback + `.mcp_bridge_v3.json` (Classic `.mcp_bridge.json` untouched)
  - Clean subprocess zero-PyQt6 check across M6 modules
  - BrowserProfileLeaseManager acquire/conflict/release/release_all
  - Browser Manager: installations/add, group rename/color/delete, vids-limits, custom-entries CRUD,
    batch-urls (?hl=zh-CN), profiles/clear-cooldown (gpt sync), quota_summary (7 platforms), launch-vids-batch
  - Hosted: /confirm-preview (16:9 warning), muse engine allocate, low_points_first, /cruise once/stop
  - Batch: /import-folder, /parse-table, /apply-presets (random_category), /plan-batches (knapsack + skip_completed), /relocate/scan
  - Colab: /deploy-script, /packs/analyze-json, /packs/save + DELETE, /queue/enqueue + /queue/cancel, /api/system/agy/install-info
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import sys

from fastapi.testclient import TestClient

from backend.browser_lease import BrowserProfileLeaseManager
from backend.mcp_bridge import BRIDGE_FILE_NAME, HeadlessMCPBridge, V3_COEXIST_BRIDGE_FILE_NAME
from backend.server import create_app


def _write_dummy_png(path: Path, payload: bytes = b"\x02") -> Path:
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + payload * 64)
    return path


def test_zero_pyqt6_in_m6_modules():
    code = (
        "import os, sys; "
        "os.environ['FLOWCUE_HEADLESS']='1'; "
        "import backend.browser_lease; "
        "import backend.colab_scheduler; "
        "import backend.hosted_orchestrator; "
        "import backend.routers.batch_ext; "
        "import backend.routers.colab_ext; "
        "import backend.routers.browsers; "
        "import backend.routers.hosted; "
        "import backend.server; "
        "assert 'PyQt6' not in sys.modules, f'PyQt6 leaked: {[k for k in sys.modules if k.startswith(\"PyQt6\")]}'; "
        "print('M6_ZERO_PYQT6_OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(Path(__file__).resolve().parent.parent),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "M6_ZERO_PYQT6_OK" in proc.stdout


def test_classic_coexistence_mcp_bridge(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    classic_file = data_dir / BRIDGE_FILE_NAME
    classic_payload = {"pid": 999999, "port": 18189, "token": "classic-keep", "version": "2.1.47"}
    classic_file.write_text(json.dumps(classic_payload), encoding="utf-8")

    # Occupy an ephemeral port to simulate Classic holding the preferred port
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    busy_port = blocker.getsockname()[1]

    class _DummyCtx:
        pass

    bridge = HeadlessMCPBridge(data_dir, _DummyCtx())
    try:
        ok = bridge.start(preferred_port=busy_port)
        assert ok is True
        st = bridge.get_status()
        assert st["online"] is True
        assert st["coexistence_mode"] is True
        assert st["port"] != busy_port and st["port"] > 0

        coexist_file = data_dir / V3_COEXIST_BRIDGE_FILE_NAME
        assert coexist_file.is_file()
        assert json.loads(classic_file.read_text(encoding="utf-8")) == classic_payload
    finally:
        bridge.stop()
        blocker.close()

    # Classic file must still be untouched after v3 bridge stops
    assert classic_file.is_file()
    assert json.loads(classic_file.read_text(encoding="utf-8")) == classic_payload


def test_browser_profile_lease_manager():
    mgr = BrowserProfileLeaseManager()
    assert mgr.acquire("p1", "hosted") is True
    assert mgr.is_leased("p1") is True
    assert mgr.get_owner("p1") == "hosted"
    # Re-entrant same owner ok
    assert mgr.acquire("p1", "hosted") is True
    # Different owner blocked
    assert mgr.acquire("p1", "story") is False
    # Release by wrong owner fails
    assert mgr.release("p1", "story") is False
    assert mgr.is_leased("p1") is True
    # Correct owner releases
    assert mgr.release("p1", "hosted") is True
    assert mgr.is_leased("p1") is False
    # release_all
    assert mgr.acquire("p2", "auto_image") is True
    assert mgr.acquire("p3", "auto_image") is True
    assert mgr.release_all("auto_image") == 2
    assert mgr.list_leases() == {}


def test_m6_browsers_hosted_batch_colab_end_to_end(tmp_path: Path):
    data_dir = tmp_path / "data"
    ws_dir = tmp_path / "workspace"
    batch_dir = tmp_path / "batch_out"
    img_dir = tmp_path / "batch_src"
    data_dir.mkdir(parents=True)
    ws_dir.mkdir(parents=True)
    batch_dir.mkdir(parents=True)
    img_dir.mkdir(parents=True)

    # Create dummy images for batch import
    _write_dummy_png(img_dir / "01.png", b"\x11")
    _write_dummy_png(img_dir / "02.png", b"\x22")
    _write_dummy_png(img_dir / "03.png", b"\x33")

    # Create a dummy workspace project for hosted confirm-preview (16:9 warning)
    proj_dir = ws_dir / "Demo_Hosted_Project"
    proj_dir.mkdir(parents=True)
    (proj_dir / "project.json").write_text(
        json.dumps(
            {
                "name": "Demo_Hosted_Project",
                "aspect_ratio": "16:9",
                "segments": [
                    {"text": "Hola mundo primero.", "duration": 8, "image_path": str(img_dir / "01.png")},
                    {"text": "Hola mundo segundo.", "duration": 8, "image_path": str(img_dir / "02.png")},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    os.environ["FLOWCUE_HEADLESS"] = "1"
    app = create_app(data_dir=data_dir)
    with TestClient(app) as client:
        # ── Browser Manager ───────────────────────────────────────────
        r_add = client.post(
            "/api/browsers/installations/add",
            json={
                "name": "TestChrome",
                "exe_path": "C:/Fake/chrome.exe",
                "user_data_dir": str(tmp_path / "ud"),
                "profile_dir": "Profile 1",
                "display_name": "测试一号",
                "group": "测试组",
            },
        )
        assert r_add.status_code == 200
        ov = r_add.json()["overview"]
        assert ov["total_profiles"] >= 1
        p1 = ov["profiles"][0]
        pid = p1["id"]

        # 7-platform quota_summary + leased_by
        qs = p1["quota_summary"]
        for key in ("flow", "rh", "pixverse", "dola", "muse", "vids", "gpt"):
            assert key in qs, f"missing platform {key} in quota_summary"
        assert "leased_by" in p1

        # Group color / rename / delete
        assert client.post("/api/browsers/groups/create", json={"name": "临时组"}).status_code == 200
        r_col = client.post("/api/browsers/groups/color", json={"name": "临时组", "color": "#059669"})
        assert r_col.status_code == 200
        r_ren = client.post("/api/browsers/groups/rename", json={"old_name": "临时组", "new_name": "临时组2"})
        assert r_ren.status_code == 200
        assert any(g["name"] == "临时组2" for g in r_ren.json()["overview"]["groups"])
        assert client.post("/api/browsers/groups/delete", json={"name": "临时组2"}).status_code == 200

        # Vids monthly limits
        r_lim = client.put("/api/browsers/vids-limits", json={"normal_limit": 30, "pro_limit": 180})
        assert r_lim.status_code == 200
        assert r_lim.json()["normal"] == 30 and r_lim.json()["pro"] == 180

        # Custom entries CRUD
        r_ce = client.post("/api/browsers/custom-entries", json={"name": "DemoSite", "url": "https://example.com"})
        assert r_ce.status_code == 200
        entry_id = r_ce.json()["entry"]["id"]
        r_ce_list = client.get("/api/browsers/custom-entries")
        assert r_ce_list.status_code == 200
        assert any(e["id"] == entry_id for e in r_ce_list.json()["entries"])
        r_ce_del = client.delete(f"/api/browsers/custom-entries/{entry_id}")
        assert r_ce_del.status_code == 200

        # Batch URLs auto-appends ?hl=zh-CN for Flow
        r_bu = client.post(
            "/api/browsers/batch-urls",
            json={"profile_ids": [pid], "urls": {"flow_url": "https://labs.google/fx/tools/flow/project/abc"}},
        )
        assert r_bu.status_code == 200
        p1_after = next(p for p in r_bu.json()["overview"]["profiles"] if p["id"] == pid)
        assert "hl=zh-CN" in (p1_after.get("flow_url") or "")

        # Clear cooldown (gpt sync)
        r_cd = client.post("/api/browsers/profiles/clear-cooldown", json={"profile_ids": [pid], "platform": "gpt"})
        assert r_cd.status_code == 200

        # Launch Vids batch (no fake exe launched in empty/non-matching group returns ok=False or launched=0)
        r_vb = client.post(
            "/api/browsers/launch-vids-batch",
            json={"group": "不存在的空组", "count": 2, "skip_exhausted": True},
        )
        assert r_vb.status_code == 200

        # ── Hosted Mode ───────────────────────────────────────────────
        app.state.ctx.config_manager.default_aspect_ratio = "16:9"
        r_cp = client.post(
            "/api/hosted/confirm-preview",
            json={
                "project_paths": [str(proj_dir)],
                "engine": "flow",
                "workspace_base_path": str(ws_dir),
            },
        )
        assert r_cp.status_code == 200
        cp_data = r_cp.json()
        assert cp_data["ok"] is True
        assert cp_data["is_landscape_16_9"] is True
        assert any("16:9" in w for w in cp_data.get("ratio_warnings", []))

        # Muse engine allocate
        r_alloc = client.post(
            "/api/hosted/allocate",
            json={
                "project_paths": [str(proj_dir)],
                "engine": "muse",
                "low_points_first": True,
                "workspace_base_path": str(ws_dir),
            },
        )
        assert r_alloc.status_code == 200

        # Cruise once / stop
        r_cr_start = client.post("/api/hosted/cruise", json={"mode": "once"})
        assert r_cr_start.status_code == 200
        r_cr_stop = client.post("/api/hosted/cruise", json={"mode": "stop"})
        assert r_cr_stop.status_code == 200

        # ── Batch Generate ────────────────────────────────────────────
        r_imp = client.post("/api/batch/import-folder", json={"folder_path": str(img_dir), "project_name": "测试批量项目"})
        assert r_imp.status_code == 200
        bp = r_imp.json()["project"]
        bpid = bp["id"]
        assert r_imp.json()["image_count"] == 3

        r_pt = client.post("/api/batch/parse-table", json={"text": "第一行提示词\t4\n第二行提示词\t8"})
        assert r_pt.status_code == 200
        assert r_pt.json()["count"] == 2

        r_ap = client.post("/api/batch/apply-presets", json={"project_id": bpid, "mode": "random_category", "category": ""})
        assert r_ap.status_code == 200

        r_pb = client.post(
            "/api/batch/plan-batches",
            json={"project_id": bpid, "max_batch_points": 50, "skip_completed": True, "push_to_online": False},
        )
        assert r_pb.status_code == 200
        assert r_pb.json()["total_tasks"] == 3
        assert r_pb.json()["batch_count"] >= 1

        r_rs = client.post("/api/batch/relocate/scan")
        assert r_rs.status_code == 200

        # ── Colab Compute ─────────────────────────────────────────────
        r_ds = client.post("/api/colab/deploy-script", json={"profile": "h3_pika_hybrid_int8"})
        assert r_ds.status_code == 200
        assert len(r_ds.json()["cell_code"]) > 100
        assert len(r_ds.json()["bridge_token"]) >= 16

        sample_wf = {
            "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "test prompt"}},
            "2": {"class_type": "LoadImage", "inputs": {"image": "input.png"}},
        }
        r_aj = client.post("/api/colab/packs/analyze-json", json={"workflow_json": sample_wf, "name": "DemoWF"})
        assert r_aj.status_code == 200
        assert r_aj.json()["ok"] is True

        r_sp = client.post(
            "/api/colab/packs/save",
            json={"pack": {"id": "demo_m6_pack", "name": "Demo M6 Pack", "workflow_json": sample_wf}},
        )
        assert r_sp.status_code == 200
        assert r_sp.json()["pack"]["id"] == "demo_m6_pack"

        r_dp = client.delete("/api/colab/packs/demo_m6_pack")
        assert r_dp.status_code == 200

        r_enq = client.post("/api/colab/queue/enqueue", json={"tasks": [{"prompt": "hello colab"}]})
        assert r_enq.status_code == 200
        r_can = client.post("/api/colab/queue/cancel")
        assert r_can.status_code == 200

        # ── AGY install info ──────────────────────────────────────────
        r_agy = client.get("/api/system/agy/install-info")
        assert r_agy.status_code == 200
        assert r_agy.json()["ok"] is True
        assert r_agy.json()["install_cmd"]
        assert r_agy.json()["login_cmd"]
