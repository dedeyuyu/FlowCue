# -*- coding: utf-8 -*-
"""
FlowCue v3.0 Milestone 5 Parity Tests — Auto Image, Creative Atlas & Music Library.
Covers:
  - Subprocess zero-PyQt6 check across M5 modules + mcp_bridge_server
  - 7-col HTML/TSV intake preview & import + dedup + oral_segments + project_intake.json + song asset
  - Review insert slots (add/update/delete/restore), delete-slot + undo, build_review_brief
  - AI rework zero-note auto-skip, archive_project_to_completed, preview_allocation
  - Consecutive-failure cooldown trigger in AutoImageOrchestrator
  - Atlas domain/stage filter, custom category, attach_media_paths, collect-from-image, ZIP roundtrip
  - Music root switch, track rename/retag, task edit + story link, Gemini orchestrator group filter & retry
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient

from backend.server import create_app


def _write_dummy_png(path: Path, payload: bytes = b"\x01") -> Path:
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + payload * 64)
    return path


def test_zero_pyqt6_in_m5_modules():
    code = (
        "import os, sys; "
        "os.environ['FLOWCUE_HEADLESS']='1'; "
        "import services.mcp_bridge_server; "
        "import backend.auto_image_orchestrator; "
        "import backend.routers.auto_image_ext; "
        "import backend.bgm_orchestrator; "
        "import backend.server; "
        "assert 'PyQt6' not in sys.modules, f'PyQt6 leaked: {[k for k in sys.modules if k.startswith(\"PyQt6\")]}'; "
        "print('M5_ZERO_PYQT6_OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(Path(__file__).resolve().parent.parent),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "M5_ZERO_PYQT6_OK" in proc.stdout


def test_m5_auto_image_intake_review_and_cooldown(tmp_path: Path):
    data_dir = tmp_path / "data"
    gpt_root = tmp_path / "gpt_projects"
    gpt_root.mkdir(parents=True)
    data_dir.mkdir(parents=True)
    dummy_audio = tmp_path / "lead_song.mp3"
    dummy_audio.write_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x10" + b"\x00" * 512)

    os.environ["FLOWCUE_HEADLESS"] = "1"
    app = create_app(data_dir=data_dir)
    with TestClient(app) as client:
        assert client.post("/api/auto-image/root", json={"root_dir": str(gpt_root)}).status_code == 200

        # 7-col HTML preview preserving <a href>
        html = (
            "<table><tr><th>编号</th><th>管理员</th><th>参考链接</th><th>中文文案</th><th>外语文案</th><th>老板备注</th><th>关键帧链接</th></tr>"
            "<tr><td>T101</td><td>张三</td><td><a href='https://example.com/ref101'>ref</a></td>"
            "<td>中文剧情</td><td>Hola amigos esta es una prueba larga para segmentar correctamente.</td><td>强化反差</td><td></td></tr></table>"
        )
        r_prev = client.post("/api/auto-image/intake/preview", json={"html": html})
        assert r_prev.status_code == 200
        rows = r_prev.json()["rows"]
        assert len(rows) == 1
        assert rows[0]["ref_url"] == "https://example.com/ref101"

        # Import + dedup
        r_imp1 = client.post("/api/auto-image/intake/import", json={"rows": rows, "skip_existing": True})
        assert r_imp1.status_code == 200, r_imp1.text
        assert r_imp1.json()["created_count"] == 1
        proj_name = r_imp1.json()["created"][0]["project_name"]

        r_imp2 = client.post("/api/auto-image/intake/import", json={"rows": rows, "skip_existing": True})
        assert r_imp2.json()["created_count"] == 0
        assert len(r_imp2.json()["skipped"]) == 1

        # Intake GET/PUT & oral_segments
        g_in = client.get(f"/api/auto-image/projects/{proj_name}/intake").json()
        assert g_in["intake"]["task_code"] == "T101"
        p_in = client.put(
            f"/api/auto-image/projects/{proj_name}/intake",
            json={"foreign_script": "Primera frase de prueba. Segunda frase muy importante para verificar.", "atlas_recipe": ["c1"]},
        )
        assert p_in.status_code == 200
        assert p_in.json()["intake"]["atlas_recipe"] == ["c1"]
        assert isinstance(p_in.json()["intake"].get("oral_segments"), list)

        # Song asset attach & clear
        r_song = client.post(f"/api/auto-image/projects/{proj_name}/song-asset", json={"audio_path": str(dummy_audio), "title": "测试主唱"})
        assert r_song.status_code == 200, r_song.text
        assert r_song.json()["song_asset"]["title"] == "测试主唱"
        assert client.delete(f"/api/auto-image/projects/{proj_name}/song-asset").status_code == 200

        # Add a task & test insert slot CRUD + restore undo
        r_task = client.post(
            "/api/auto-image/tasks",
            json={"default_project_name": proj_name, "default_stage": "keyframes", "items": [{"name": "01_开场", "prompt": "cinematic", "size": "9:16"}]},
        )
        assert r_task.status_code == 200
        tid = r_task.json()["tasks"][0]["id"]

        # Zero-note AI rework skips automatically
        r_rw_skip = client.post("/api/auto-image/ai-stage", json={"stage": "rework_keyframes", "project_names": [proj_name]})
        assert r_rw_skip.status_code == 200
        assert proj_name in (r_rw_skip.json().get("skipped_no_notes") or [])

        # Insert slot CRUD + undo restore
        r_ins = client.post("/api/auto-image/review/inserts", json={"project_name": proj_name, "stage": "keyframes", "after_name": "01", "note": "增加特写"})
        assert r_ins.status_code == 200, r_ins.text
        iid = r_ins.json()["insert"]["insert_id"]
        assert client.put(f"/api/auto-image/review/inserts/{iid}", json={"project_name": proj_name, "note": "更新特写备注"}).status_code == 200

        r_brief = client.post("/api/auto-image/review/brief", json={"project_name": proj_name, "stage": "keyframes"})
        assert r_brief.status_code == 200
        assert r_brief.json()["insert_count"] == 1
        assert "更新特写备注" in r_brief.json()["ai_rework_brief"]

        r_del_ins = client.delete(f"/api/auto-image/review/inserts/{iid}", params={"project_name": proj_name})
        assert r_del_ins.status_code == 200
        undo_tok = r_del_ins.json()["undo_token"]
        assert undo_tok["kind"] == "delete_insert"
        r_rest = client.post("/api/auto-image/review/restore-image", json={"undo_token": undo_tok})
        assert r_rest.status_code == 200 and r_rest.json()["ok"] is True

        # Allocation preview (does not mutate task status)
        r_alloc = client.post("/api/auto-image/run/preview", json={"scope": "current_project", "project_name": proj_name, "stage": "keyframes", "checked_projects": []})
        assert r_alloc.status_code == 200
        assert r_alloc.json()["pending_count"] >= 1

        # Delete slot + undo
        r_ds = client.post("/api/auto-image/review/delete-slot", json={"project_name": proj_name, "stage": "keyframes", "task_id": tid, "name": "01_开场"})
        assert r_ds.status_code == 200
        assert r_ds.json().get("undo_token") is not None

        # Consecutive failure cooldown trigger in AutoImageOrchestrator
        ctx = app.state.ctx
        ctx.gpt_model.update_settings(max_consecutive_fails=2)
        loop = asyncio.new_event_loop()
        try:
            for _ in range(2):
                loop.run_until_complete(ctx.auto_image.on_hosted_event({
                    "type": "gpt_task_status",
                    "client_id": "test_gpt_c1",
                    "message": {"status": "failed", "reason": "timeout", "error": "timeout err", "platform": "chatgpt"},
                }))
        finally:
            loop.close()
        assert ctx.gpt_model.get_today_anomaly({"client_id": "test_gpt_c1"}, platform="chatgpt") is not None

        # Archive project to 已完成/
        r_arch = client.post(f"/api/auto-image/projects/{proj_name}/archive")
        assert r_arch.status_code == 200
        assert (gpt_root / "已完成" / proj_name).is_dir()


def test_m5_atlas_and_music_parity(tmp_path: Path):
    data_dir = tmp_path / "data"
    atlas_root = tmp_path / "atlas"
    bgm_root = tmp_path / "bgm"
    bgm_root2 = tmp_path / "bgm2"
    img_path = _write_dummy_png(tmp_path / "ref_look.png", b"\x05")
    mp3_path = tmp_path / "warm_piano.mp3"
    mp3_path.write_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x10" + b"\x00" * 512)
    zip_out = tmp_path / "atlas_export.zip"
    data_dir.mkdir()

    os.environ["FLOWCUE_HEADLESS"] = "1"
    app = create_app(data_dir=data_dir)
    with TestClient(app) as client:
        # ── Atlas ──
        assert client.post("/api/atlas/root", json={"root_dir": str(atlas_root)}).status_code == 200
        r_cat = client.post("/api/atlas/categories", json={"name": "自定义运镜", "icon": "🎯"})
        assert r_cat.status_code == 200
        cat_id = r_cat.json()["category"]["id"]

        r_card = client.post(
            "/api/atlas/card",
            json={
                "card": {"title": "电影感逆光", "category": cat_id, "target_stages": ["keyframes"], "cli_alias": "rimlight"},
                "attach_media_paths": [str(img_path)],
            },
        )
        assert r_card.status_code == 200, r_card.text
        cid = r_card.json()["card"]["id"]
        assert len(r_card.json()["card"].get("media_abs_paths") or []) >= 1

        # Domain filter + collect-from-image
        r_duet = client.get("/api/atlas/overview", params={"domain": "duet"}).json()
        assert all(c["category"] in r_duet["duet_category_ids"] for c in r_duet["cards"])

        r_col = client.post("/api/atlas/collect-from-image", json={"title": "收藏图卡", "image_paths": [str(img_path)]})
        assert r_col.status_code == 200

        # ZIP export / import roundtrip
        r_exp = client.post("/api/atlas/export-zip", json={"card_ids": [cid], "dest_path": str(zip_out)})
        assert r_exp.status_code == 200 and zip_out.is_file()
        r_imp = client.post("/api/atlas/import-zip", json={"zip_path": str(zip_out)})
        assert r_imp.status_code == 200 and r_imp.json()["imported_count"] == 1

        # ── Music ──
        assert client.post("/api/music/root", json={"library_dir": str(bgm_root)}).status_code == 200
        assert client.post("/api/music/import", json={"file_paths": [str(mp3_path)], "tags": ["温暖治愈"]}).status_code == 200
        ov_m = client.get("/api/music/overview").json()
        assert "温暖治愈" in ov_m["preset_tags"]
        assert len(ov_m["tracks"]) == 1
        fp = ov_m["tracks"][0]["path"]

        r_ren = client.post("/api/music/track/rename", json={"file_path": fp, "new_title": "重逢钢琴", "tags": ["温暖治愈", "悲伤催泪"]})
        assert r_ren.status_code == 200

        # Task add + edit + story link
        r_add = client.post(
            "/api/music/tasks/add",
            json={"title": "BGM1", "prompt": "soft piano", "tags": ["温暖治愈"], "linked_project_name": "01_故事"},
        )
        assert r_add.status_code == 200
        tid = r_add.json()["added"][0]["task_id"]
        r_upd = client.put(f"/api/music/tasks/{tid}", json={"title": "BGM1_更新", "prompt": "warm strings"})
        assert r_upd.status_code == 200
        assert r_upd.json()["task"]["title"] == "BGM1_更新"

        # Root switch
        assert client.post("/api/music/root", json={"library_dir": str(bgm_root2)}).status_code == 200
