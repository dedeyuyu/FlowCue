# -*- coding: utf-8 -*-
"""
Milestone 1 Parity & P0 Bug-Fix Regression Tests for FlowCue v3.0.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from backend.server import create_app
from backend.mcp_bridge import HeadlessMCPBridge
from models import story_edit_notes as sen
from models.project_model import ProjectModel
from services.agy_stage_prompts import STAGE_PROJECT_FIX_SEGMENT_TEXT, STAGE_PROJECT_SELECT_PRESETS, build_stage_prompt


def _make_client(tmp_path: Path) -> TestClient:
    app = create_app(data_dir=tmp_path, ws_ports=(), start_gateway=False)
    return TestClient(app)


def test_core_context_reads_project_workspaces_and_batch_generate_dir(tmp_path: Path):
    ws_dir = tmp_path / "ws_alpha"
    bg_dir = tmp_path / "batch_gen"
    ws_dir.mkdir()
    bg_dir.mkdir()
    app = create_app(data_dir=tmp_path, ws_ports=(), start_gateway=False)
    ctx = app.state.ctx
    ctx.config_manager.project_workspaces = [{"id": "w1", "name": "Alpha", "base_path": str(ws_dir)}]
    ctx.config_manager.batch_generate_dir = str(bg_dir)
    ctx.config_manager.save()
    ctx.sync_authorized_roots()
    ok1, _, _ = ctx.path_guard.is_allowed_path(str(ws_dir))
    ok2, _, _ = ctx.path_guard.is_allowed_path(str(bg_dir))
    assert ok1 and ok2
    assert ctx.resolve_active_workspace_base_path() == str(ws_dir)


def test_headless_agy_build_prompt_and_queue_ops(tmp_path: Path):
    client = _make_client(tmp_path)
    ctx = client.app.state.ctx
    # Verify build_stage_prompt signature works cleanly with dict context + agy_config
    prompt = build_stage_prompt(
        STAGE_PROJECT_SELECT_PRESETS,
        {"workspace_id": "ws1", "project_id": "p1", "projects": [{"project_id": "p1", "project_dir": str(tmp_path)}]},
        agy_config=ctx.agy_runner.get_config(),
    )
    assert "p1" in prompt

    # Verify queue retry / clear-finished / log endpoints
    with patch.object(ctx.agy_runner, "_pump_queue"):
        snap = ctx.agy_runner.submit_stage(STAGE_PROJECT_FIX_SEGMENT_TEXT, "TestProj", project_dir=str(tmp_path))
        jid = snap["job_id"]
        ctx.agy_runner._finish_job(jid, "failed", error="boom")

    r_log = client.get(f"/api/ai-queue/{jid}/log")
    assert r_log.status_code == 200
    assert r_log.json()["ok"] is True

    with patch.object(ctx.agy_runner, "_pump_queue"):
        r_retry = client.post(f"/api/ai-queue/{jid}/retry")
        assert r_retry.status_code == 200
        assert r_retry.json()["job"]["job_id"] != jid

    r_clear = client.post("/api/ai-queue/clear-finished")
    assert r_clear.status_code == 200
    assert r_clear.json()["removed"] >= 1


def test_projects_ai_stage_contexts_match_agy_stage_prompts(tmp_path: Path):
    client = _make_client(tmp_path)
    ctx = client.app.state.ctx
    ws = tmp_path / "ws"
    p1 = ws / "01_小溪-神父-测试"
    p2 = ws / "02_苏兰-修女-测试"
    p1.mkdir(parents=True)
    p2.mkdir(parents=True)
    ctx.path_guard.register_root(ws, persist=True, source="test")
    ctx.config_manager.reels_title_cards_dir = str(tmp_path / "cards")
    ctx.config_manager.save()

    pm1 = ProjectModel(p1)
    pm1.project_id = p1.name
    pm1.col1_name = "小溪-神父"
    pm1.title_brief = "标题一"
    pm1.spanish_segments = [{"text": "Hola mundo", "duration": 6}]
    pm1.save()

    pm2 = ProjectModel(p2)
    pm2.project_id = p2.name
    pm2.col1_name = "苏兰-修女"
    pm2.title_brief = "标题二"
    pm2.spanish_segments = [{"text": "Dios te bendiga", "duration": 6}]
    pm2.save()

    captured = []
    with patch.object(ctx.agy_runner, "submit_stage", side_effect=lambda st, name, project_dir="", context=None: (captured.append((st, context)), {"job_id": "j1"})[1]):
        r1 = client.post("/api/projects/ai-select-presets", json={"project_paths": [str(p1), str(p2)]})
        assert r1.status_code == 200
        r2 = client.post("/api/projects/ai-title-cards", json={"project_paths": [str(p1), str(p2)]})
        assert r2.status_code == 200
        r3 = client.post("/api/projects/ai-fix-segment", json={"project_path": str(p1), "segment_indices": [0], "user_note": "敏感词"})
        assert r3.status_code == 200

    assert len(captured[0][1]["projects"]) == 2
    assert captured[1][1]["title_cards_dir"]
    assert len(captured[1][1]["projects"]) == 2
    assert captured[1][1]["projects"][0]["canva_template_name"]
    assert captured[2][1]["target_segments"][0]["index"] == 0
    assert captured[2][1]["user_note"] == "敏感词"


def test_story_review_persists_through_normalize_edit_notes(tmp_path: Path):
    client = _make_client(tmp_path)
    ctx = client.app.state.ctx
    sroot = tmp_path / "story_root"
    pdir = sroot / "01_TestStory"
    seg_dir = pdir / "01_SEG01"
    seg_dir.mkdir(parents=True)
    (seg_dir / "01_SEG01.txt").write_text("prompt", encoding="utf-8")
    ctx.path_guard.register_root(sroot, persist=True, source="test")

    r_rev = client.post("/api/story/review", json={
        "project_dir": str(pdir),
        "segment_name": "01_SEG01",
        "status": "rework",
        "note": "手部多指",
        "tag_color": "#EF4444",
    })
    assert r_rev.status_code == 200

    notes = sen.load_project_edit_notes(pdir)
    st = sen.get_segment_note_state(notes, "01_SEG01")
    assert st["note_mode"] == "rework"
    assert st["rework_note"] == "手部多指"
    det = client.get("/api/story/detail", params={"path": str(pdir)}).json()
    assert det["segments"][0]["review_status"] == "rework"
    assert det["segments"][0]["rework_note"] == "手部多指"

    r_app = client.post("/api/story/review", json={
        "project_dir": str(pdir),
        "segment_name": "01_SEG01",
        "status": "approved",
        "note": "",
    })
    assert r_app.status_code == 200
    det2 = client.get("/api/story/detail", params={"path": str(pdir)}).json()
    assert det2["segments"][0]["review_status"] == "approved"


def test_auto_image_settings_aliases_and_review_key_consistency(tmp_path: Path):
    client = _make_client(tmp_path)
    ctx = client.app.state.ctx
    r_set = client.put("/api/auto-image/settings", json={
        "gpt_quota_mode": "fixed_cap",
        "max_per_account": 5,
        "collage_over_3": False,
    })
    assert r_set.status_code == 200
    st = r_set.json()["settings"]
    assert st["gpt_quota_mode"] == "fixed"
    assert st["max_tasks_per_account"] == 5
    assert st["auto_collage_over_3"] is False

    # Task review must persist on task object (not shadowed by disk key)
    added = ctx.gpt_model.add_tasks(
        [{"name": "Hero", "prompt": "test", "size": "9:16", "images": []}],
        default_project_name="TestProj",
    )
    tid = added[0]["id"]
    pname = added[0]["project_name"] or "TestProj"
    r_rev = client.post("/api/auto-image/review/item", json={
        "project_name": pname,
        "stage": "assets",
        "task_id": tid,
        "image_path": str(tmp_path / "dummy.png"),
        "review_status": "rework",
        "review_note": "重画背景",
    })
    assert r_rev.status_code == 200
    from urllib.parse import quote
    r_items = client.get(f"/api/auto-image/projects/{quote(pname, safe='')}/review-items?stage=assets")
    assert r_items.status_code == 200
    row = next(x for x in r_items.json()["items"] if x["task_id"] == tid)
    assert row["review_status"] == "rework"
    assert row["review_note"] == "重画背景"


def test_atlas_distill_request_and_music_tags_preserved(tmp_path: Path):
    client = _make_client(tmp_path)
    ctx = client.app.state.ctx
    captured = {}
    with patch.object(ctx.agy_runner, "submit_stage", side_effect=lambda st, name, project_dir="", context=None: (captured.update(context or {}), {"job_id": "j2"})[1]):
        r = client.post("/api/atlas/ai-distill", json={
            "category": "auto",
            "title_hint": "逆转反差",
            "ref_url": "https://example.com/reel/1",
            "notes": "前3秒强钩子",
        })
        assert r.status_code == 200
    assert captured["distill_request"]["ref_url"] == "https://example.com/reel/1"
    assert captured["distill_request"]["notes"] == "前3秒强钩子"

    # Music import with empty tags must pass tags=None so filename tags are preserved
    audio = tmp_path / "[温暖_感人]_TestTrack.mp3"
    audio.write_bytes(b"ID3" + b"\x00" * 128)
    with patch.object(ctx.bgm_model, "import_audio_file", return_value={}) as mock_imp:
        r_m = client.post("/api/music/import", json={"file_paths": [str(audio)], "tags": []})
        assert r_m.status_code == 200
        mock_imp.assert_called_once_with(str(audio), tags=None)


def test_hosted_uses_clear_media_and_already_count(tmp_path: Path):
    client = _make_client(tmp_path)
    ctx = client.app.state.ctx
    with patch.object(ctx.gateway, "get_online_clients", return_value=[{"client_id": "FC-1", "platform": "flow"}]), \
         patch.object(ctx.gateway, "send_rpc_action_async", new_callable=AsyncMock, return_value="req1") as mock_rpc:
        r = client.post("/api/hosted/clear-flow-media")
        assert r.status_code == 200
        mock_rpc.assert_called_once_with("FC-1", "clear_media", {})

    # Completion summary must read already_count / pending_count
    ws = tmp_path / "ws"
    pdir = ws / "01_Demo-flow"
    pdir.mkdir(parents=True)
    pm = ProjectModel(pdir)
    pm.index = 1
    pm.col1_name = "Demo"
    pm.project_id = "01_Demo-flow"
    pm.spanish_segments = [{"text": "Hola", "duration": 6}] * 3
    pm.save()
    ctx.config_manager.base_path = str(ws)
    from models.storage_manager import StorageManager
    StorageManager(tmp_path, persist_global=True).set_base_path(str(ws))
    with patch("backend.routers.hosted.VideoChecker.check_project_videos", return_value={"total_segments": 3, "already_count": 2, "pending_count": 1, "missing_count": 0}):
        r_sum = client.get("/api/hosted/completion-summary")
        assert r_sum.status_code == 200
        row = r_sum.json()["rows"][0]
        assert row["relocated"] == 2
        assert row["waiting_relocate"] == 1
        assert row["missing"] == 0


def test_settings_presets_voices_mcp_endpoints(tmp_path: Path):
    client = _make_client(tmp_path)

    assert client.get("/api/system/settings").status_code == 200
    assert client.put("/api/system/settings", json={"theme_mode": "dark", "ui_scale": 1.1}).status_code == 200
    assert client.get("/api/system/settings").json()["theme_mode"] == "dark"

    r_all = client.get("/api/presets/all")
    assert r_all.status_code == 200
    r_save = client.post("/api/presets/save", json={"kind": "template", "name": "T1", "content": "{spanish_text}"})
    assert r_save.status_code == 200
    assert any(t["name"] == "T1" for t in r_save.json()["templates"])

    r_v = client.post("/api/system/voices", json={"name": "TestVoice", "style": "energetic"})
    assert r_v.status_code == 200
    assert any(v["name"] == "TestVoice" for v in r_v.json()["voices"])
    r_vd = client.delete("/api/system/voices/TestVoice")
    assert r_vd.status_code == 200

    assert client.get("/api/system/mcp/info").status_code == 200
    assert client.get("/api/system/runtime/status").status_code == 200
    assert client.get("/api/system/agy/skills").status_code == 200


def test_mcp_bridge_auth_and_notify(tmp_path: Path):
    import requests
    ev_log = []
    fake_ctx = SimpleNamespace(
        event_bus=SimpleNamespace(publish_threadsafe=lambda t, p: ev_log.append((t, p))),
        template_manager=MagicMock(),
        reload_quick_review_from_disk=MagicMock(),
        gpt_model=MagicMock(),
        bgm_model=MagicMock(),
        batch_model=MagicMock(),
        config_manager=MagicMock(),
        sync_authorized_roots=MagicMock(),
    )
    bridge = HeadlessMCPBridge(tmp_path, fake_ctx)
    assert bridge.start(preferred_port=0)
    try:
        r_h = requests.get(f"http://127.0.0.1:{bridge.port}/health", timeout=3)
        assert r_h.status_code == 200
        assert r_h.json()["ok"] is True

        # Unauthorized notify rejected
        r_bad = requests.post(f"http://127.0.0.1:{bridge.port}/notify", json={"event": "presets_changed"}, timeout=3)
        assert r_bad.status_code == 403

        # Authorized notify accepted
        info = json.loads((tmp_path / ".mcp_bridge.json").read_text(encoding="utf-8"))
        r_ok = requests.post(
            f"http://127.0.0.1:{bridge.port}/notify",
            headers={"X-FlowCue-Bridge-Token": info["token"]},
            json={"event": "presets_changed", "payload": {"k": 1}},
            timeout=3,
        )
        assert r_ok.status_code == 200
    finally:
        bridge.stop()


def test_gemini_music_top_level_envelope_and_ack(tmp_path: Path):
    client = _make_client(tmp_path)
    ctx = client.app.state.ctx
    ws_mock = AsyncMock()
    ctx.gateway._clients[ws_mock] = {
        "client_id": "FC-G1@gemini",
        "platform": "gemini",
        "status": "idle",
        "url": "https://gemini.google.com/",
    }
    sent = []

    async def _cap(_ws, obj):
        sent.append(obj)
        return True

    with patch.object(ctx.gateway, "_send_json", side_effect=_cap):
        ok = asyncio.run(ctx.gateway.send_gemini_music_task_to_client_async("FC-G1@gemini", "batch_1", {"task_id": "t1"}))
        assert ok is True
    assert sent[0]["type"] == "execute_gemini_music_task"
    assert sent[0]["batch_id"] == "batch_1"
    assert sent[0]["task"]["task_id"] == "t1"
