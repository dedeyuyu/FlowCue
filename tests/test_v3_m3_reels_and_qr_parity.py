# -*- coding: utf-8 -*-
"""
Milestone 3 Comprehensive Backend Parity Tests:
  - Zero PyQt6 across `backend.reels_engine` & `backend.server`
  - Real VideoKit preset reader + dual backup + 14-day snapshot pruning
  - Multi-workspace `scan_merged_projects` reading `处理片段清单.json` + `cards_info`
  - Inline `PUT /api/reels/card-meta` writeback & `POST /api/reels/export-titles-presets`
  - FFmpeg export subtitle burn + `limit_under_3min` speed-up math helpers
  - Quick Review multi-workspace `list_workspace_projects` & `quick_review_load_progress` event
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient

from backend.reels_engine import (
    backup_presets_with_snapshots,
    get_preset_paths,
    read_real_videokit_presets,
    scan_merged_projects,
)
from backend.routers.reels import _build_atempo_chain, _build_scaled_srt_text
from backend.server import create_app
from models.project_model import ProjectModel
from services.ffmpeg_helper import FFmpegHelper

_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _make_sample_mp4(dest: Path, dur: float = 0.8) -> None:
    ff = FFmpegHelper.get_ffmpeg_path()
    assert ff, "FFmpeg required"
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ff, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c=blue:s=160x288:d={dur}:r=15",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(dest),
    ]
    r = subprocess.run(cmd, capture_output=True, timeout=20, creationflags=_SUBPROCESS_FLAGS)
    assert r.returncode == 0 and dest.is_file()


def test_zero_pyqt_with_m3_reels_engine():
    r = subprocess.run(
        [sys.executable, "-c", "import os, sys; os.environ['FLOWCUE_HEADLESS']='1'; import backend.reels_engine, backend.server; assert 'PyQt6' not in sys.modules"],
        capture_output=True, text=True, timeout=20, creationflags=_SUBPROCESS_FLAGS,
    )
    assert r.returncode == 0, r.stderr + r.stdout


def test_real_videokit_preset_reader_and_14day_snapshots(tmp_path: Path):
    paths = get_preset_paths(tmp_path)
    p_file = Path(paths["primary_file"])
    p_file.parent.mkdir(parents=True, exist_ok=True)
    p_file.write_text(
        json.dumps({
            "values": {
                "reels_subtitle_presets": {
                    "default": "小溪-白字黑边",
                    "presets": {"小溪-白字黑边": {}, "暖金-祈祷": {}},
                },
                "reels_overlay_presets": {"顶部标题卡": {}},
            }
        }, ensure_ascii=False),
        encoding="utf-8",
    )

    info = read_real_videokit_presets(tmp_path)
    assert info["primary_exists"] is True
    assert "小溪-白字黑边" in info["subtitle_presets"]
    assert "暖金-祈祷" in info["subtitle_presets"]
    assert "顶部标题卡" in info["overlay_presets"]

    # Seed one expired snapshot (>14 days old)
    snap_dir = Path(paths["snapshots_dir"])
    snap_dir.mkdir(parents=True, exist_ok=True)
    old_date = (datetime.now() - timedelta(days=20)).strftime("%Y-%m-%d")
    old_snap = snap_dir / f"presets-{old_date}.json"
    old_snap.write_text("{}", encoding="utf-8")

    b_res = backup_presets_with_snapshots(retention_days=14, appdata_override=tmp_path)
    assert b_res["ok"] is True
    assert Path(paths["backup_file"]).is_file()
    assert not old_snap.exists()
    assert b_res["pruned_count"] == 1
    assert len(b_res["snapshots"]) >= 1


def test_multi_workspace_merged_scan_card_meta_and_export_titles(tmp_path: Path):
    app = create_app(data_dir=tmp_path, ws_ports=(), start_gateway=False)
    client = TestClient(app)
    ctx = app.state.ctx

    ws1 = tmp_path / "ws1"
    ws2 = tmp_path / "ws2"
    ws1.mkdir()
    ws2.mkdir()
    ctx.path_guard.register_root(ws1, persist=True, source="test")
    ctx.path_guard.register_root(ws2, persist=True, source="test")
    client.post("/api/projects/workspaces/add", json={"name": "工作区A", "base_path": str(ws1)})
    client.post("/api/projects/workspaces/add", json={"name": "工作区B", "base_path": str(ws2)})

    # Create project in ws1 with merged video + srt + manifest
    p1 = ws1 / "01_Alpha-flow"
    mdir = p1 / "merged_output"
    eng_dir = mdir / "_工程" / "处理片段"
    eng_dir.mkdir(parents=True)
    _make_sample_mp4(mdir / "01_Alpha_成片.mp4", 0.7)
    (mdir / "01_Alpha_成片.srt").write_text("1\n00:00:00,000 --> 00:00:00,700\nHola mundo\n", encoding="utf-8")
    (eng_dir / "处理片段清单.json").write_text(
        json.dumps({"total_duration": 0.7, "clips": [{"index": 0}], "merged_words": [{"word": "Hola", "start": 0.0, "end": 0.3}]}),
        encoding="utf-8",
    )
    pm1 = ProjectModel(p1)
    pm1.index = 1
    pm1.col1_name = "Alpha"
    pm1.save()

    # Create project in ws2 for multi-workspace Quick Review dropdown check
    p2 = ws2 / "02_Beta-flow"
    (p2 / "downloads" / "videos").mkdir(parents=True)
    pm2 = ProjectModel(p2)
    pm2.index = 2
    pm2.col1_name = "Beta"
    pm2.save()

    # Verify multi-workspace merged scan
    items = scan_merged_projects(ctx)
    assert len(items) == 1
    assert items[0]["duration"] == 0.7
    assert len(items[0]["words"]) == 1

    # Inline card-meta writeback
    r_cm = client.put("/api/reels/card-meta", json={"project_dir": str(p1), "title_brief": "“Hola Bendición” 备注", "phone_card_name": "Card1"})
    assert r_cm.status_code == 200
    assert "Hola Bendición" in r_cm.json()["title_spoken_text"]

    # Import into v3 Reels & export titles/presets TSV + CSV
    assert client.post("/api/reels/import", json={"from_workspace": True}).json()["added_count"] == 1
    r_et = client.post("/api/reels/export-titles-presets", json={"use_engine": False})
    assert r_et.status_code == 200
    assert "Hola Bendición" in r_et.json()["tsv"]
    assert "\ufeff" in r_et.json()["csv"]

    # Multi-workspace Quick Review dropdown
    qr_ws = client.get("/api/quick-review/workspace-projects").json()
    labels = [p["label"] for p in qr_ws["projects"]]
    assert "01_Alpha-flow" in labels and "02_Beta-flow" in labels
    groups = {p["group"] for p in qr_ws["projects"]}
    assert "工作区A" in groups and "工作区B" in groups

    # Speed-up & scaled SRT helpers
    scaled = _build_scaled_srt_text(
        [{"start": 0.0, "end": 2.0, "text": "Title"}, {"start": 4.0, "end": 6.0, "text": "Body"}],
        speed=2.0,
        trim_before_sec=2.0,
    )
    assert "Title" not in scaled
    assert "00:00:02,000 --> 00:00:03,000" in scaled
    assert _build_atempo_chain(2.5) == "atempo=2.0,atempo=1.2500"


def test_quick_review_load_progress_emitted(tmp_path: Path):
    app = create_app(data_dir=tmp_path, ws_ports=(), start_gateway=False)
    client = TestClient(app)
    ctx = app.state.ctx
    events: list[dict] = []
    orig_pub = ctx.event_bus.publish_threadsafe

    def _cap(ev_type: str, data: dict):
        if ev_type == "quick_review_load_progress":
            events.append(dict(data))
        return orig_pub(ev_type, data)

    ctx.event_bus.publish_threadsafe = _cap  # type: ignore[method-assign]

    root = tmp_path / "suites"
    vdir = root / "S1" / "downloads" / "videos"
    vdir.mkdir(parents=True)
    _make_sample_mp4(vdir / "01.mp4", 0.4)
    ctx.path_guard.register_root(root, persist=True, source="test")

    r = client.post("/api/quick-review/load-suites", json={"paths": [str(root)], "append": False})
    assert r.status_code == 200
    assert any(e.get("done") is False and e.get("total", 0) >= 1 for e in events)
    assert any(e.get("done") is True for e in events)
