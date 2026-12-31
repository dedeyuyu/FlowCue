# -*- coding: utf-8 -*-
"""
FlowCue v3.0 Milestone 4 Parity Tests — Story Video 100% Parity.
Tests zero-PyQt6 purity, platform block/clear + rework auto-upgrade,
ref-image CRUD, quick-10s/delete-rerun/copy-json, 5-mode BGM & song_lead,
final-review & rework gate, assets/notes/briefs, collect-by-date,
archive-completed, outlines TSV import, Muse combined submission batch & 5 templates.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient

from backend.server import create_app
from backend.story_hosted_orchestrator import clear_platform_block, record_platform_block
from models import story_edit_notes as sen


def _make_sample_story_project(root: Path, name: str = "01_测试故事") -> tuple[Path, Path]:
    pdir = root / name
    seg_dir = pdir / "01_开场"
    seg_dir.mkdir(parents=True, exist_ok=True)
    (pdir / "大纲.txt").write_text("这是一个反转爽感故事大纲", encoding="utf-8")
    (seg_dir / "01_开场.txt").write_text("A cinematic scene with @image1 in warm light", encoding="utf-8")
    (seg_dir / "01_开场_1.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    (seg_dir / "01_开场_2.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x11" * 64)
    return pdir, seg_dir


def test_zero_pyqt6_in_m4_story_modules():
    code = (
        "import os, sys; "
        "os.environ['FLOWCUE_HEADLESS']='1'; "
        "import services.story_video_service; "
        "import backend.story_hosted_orchestrator; "
        "import backend.routers.story_ext; "
        "import backend.server; "
        "assert 'PyQt6' not in sys.modules, f'PyQt6 leaked: {[k for k in sys.modules if k.startswith(\"PyQt6\")]}'; "
        "print('M4_ZERO_PYQT6_OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(Path(__file__).resolve().parent.parent),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "M4_ZERO_PYQT6_OK" in proc.stdout


def test_platform_block_clear_and_rework_auto_upgrade(tmp_path: Path):
    pdir, seg_dir = _make_sample_story_project(tmp_path)
    seg_name = seg_dir.name

    assert record_platform_block(pdir, seg_name, "content-violation: policy")
    notes = sen.load_project_edit_notes(pdir)
    entry = sen.ensure_segment_entry(notes, seg_name)
    assert entry["platform_block_count"] == 1
    assert "[平台限制]" in str(entry.get("rework_note") or "")

    assert record_platform_block(pdir, seg_name, "blocked again")
    notes2 = sen.load_project_edit_notes(pdir)
    assert sen.ensure_segment_entry(notes2, seg_name)["platform_block_count"] == 2

    # Rework auto-upgrade when new clip arrives
    assert sen.mark_project_segment_reworked(pdir, seg_name, project_name=pdir.name)
    notes3 = sen.load_project_edit_notes(pdir)
    st3 = sen.get_segment_note_state(notes3, seg_name)
    assert st3["note_mode"] == "reworked" or st3["reworked"] is True

    assert clear_platform_block(pdir, seg_name)
    notes4 = sen.load_project_edit_notes(pdir)
    assert int(sen.ensure_segment_entry(notes4, seg_name).get("platform_block_count") or 0) == 0


def test_m4_story_ext_endpoints_end_to_end(tmp_path: Path):
    story_root = tmp_path / "stories"
    story_root.mkdir()
    export_root = tmp_path / "exports"
    export_root.mkdir()
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    pdir, seg_dir = _make_sample_story_project(story_root, "01_反差善人")
    extra_img = tmp_path / "new_ref.png"
    extra_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x22" * 64)
    replace_img = tmp_path / "replace_ref.png"
    replace_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x33" * 64)

    # Create a fake video in the segment so delete-rerun can archive it to 返修/
    vid_file = seg_dir / "01_开场.mp4"
    vid_file.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1024)

    # Create a fake merged video for collect-by-date
    merged_file = pdir / "01_反差善人_成片.mp4"
    merged_file.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)

    os.environ["FLOWCUE_HEADLESS"] = "1"
    app = create_app(data_dir=data_dir)
    with TestClient(app) as client:
        r_root = client.post("/api/story/root", json={"story_root_dir": str(story_root)})
        assert r_root.status_code == 200, r_root.text

        # Overview + Detail
        ov = client.get("/api/story/overview").json()
        assert len(ov["projects"]) == 1
        assert "final_review_status" in ov["projects"][0]
        assert "is_all_done" in ov["projects"][0]

        det = client.get("/api/story/detail", params={"path": str(pdir)}).json()
        assert det["name"] == "01_反差善人"
        assert "project_meta" in det and "review_summary" in det and "collected_info" in det

        # Strategy save & get
        r_strat = client.put(
            "/api/story/strategy",
            json={
                "project_dir": str(pdir),
                "video_strategy": {"mode": "muse_primary", "force_child_h3": True},
                "atlas_recipe": ["card_a"],
                "song_mode_enabled": False,
            },
        )
        assert r_strat.status_code == 200
        g_strat = client.get("/api/story/strategy", params={"path": str(pdir)}).json()
        assert g_strat["video_strategy"]["mode"] == "muse_primary"
        assert g_strat["atlas_recipe"] == ["card_a"]

        # 5-mode BGM config
        r_bgm = client.put(
            "/api/story/bgm-config",
            json={
                "project_dir": str(pdir),
                "bgm_config": {
                    "mode": "library",
                    "volume": 0.2,
                    "ducking": True,
                    "bgm_tracks": [{"act": "幕1", "segment_range": "1-1", "volume": 0.18}],
                },
            },
        )
        assert r_bgm.status_code == 200
        assert r_bgm.json()["bgm_config"]["mode"] == "library"
        assert len(r_bgm.json()["bgm_config"]["bgm_tracks"]) == 1

        # Ref-image CRUD: add -> move -> replace (backup to 返修/) -> remove
        r_add = client.post(
            "/api/story/segment/ref-images/add",
            json={"segment_dir": str(seg_dir), "source_paths": [str(extra_img)]},
        )
        assert r_add.status_code == 200, r_add.text
        imgs = r_add.json()["images"]
        assert len(imgs) >= 3

        third_path = str(imgs[2]["path"] if isinstance(imgs[2], dict) else imgs[2])
        r_mv = client.post(
            "/api/story/segment/ref-images/move",
            json={"segment_dir": str(seg_dir), "image_path": third_path, "delta": -1},
        )
        assert r_mv.status_code == 200, r_mv.text
        moved_imgs = r_mv.json()["images"]
        moved_target = str(moved_imgs[1]["path"] if isinstance(moved_imgs[1], dict) else moved_imgs[1])

        r_rep = client.post(
            "/api/story/segment/ref-images/replace",
            json={"segment_dir": str(seg_dir), "old_image_path": moved_target, "new_source_path": str(replace_img)},
        )
        assert r_rep.status_code == 200, r_rep.text
        new_p = r_rep.json()["new_path"]
        assert Path(new_p).is_file()

        r_rm = client.post(
            "/api/story/segment/ref-images/remove",
            json={"segment_dir": str(seg_dir), "image_path": new_p},
        )
        assert r_rm.status_code == 200, r_rm.text

        # Quick 10s & copy-json
        r_10s = client.post(
            "/api/story/segment/quick-10s",
            json={"project_dir": str(pdir), "segment_name": seg_dir.name, "duration": 10},
        )
        assert r_10s.status_code == 200
        assert r_10s.json()["updated"] == 1

        r_json = client.post(
            "/api/story/segment/copy-json",
            json={"project_dir": str(pdir), "segment_name": seg_dir.name, "platform": "flow"},
        )
        assert r_json.status_code == 200
        assert isinstance(r_json.json()["payload"], dict)

        # Delete & rerun archives video to 返修/
        r_del = client.post(
            "/api/story/segment/delete-rerun",
            json={"project_dir": str(pdir), "segment_name": seg_dir.name, "video_path": str(vid_file)},
        )
        assert r_del.status_code == 200
        assert not vid_file.exists()
        assert r_del.json()["archived_path"]

        # Assets review & notes & export briefs
        r_assets = client.get("/api/story/assets", params={"path": str(pdir)})
        assert r_assets.status_code == 200
        assets = r_assets.json()["assets"]
        assert len(assets) >= 1
        akey = assets[0]["asset_key"]
        assert client.put(
            "/api/story/assets/note",
            json={"project_dir": str(pdir), "asset_key": akey, "note": "把背景改亮一点"},
        ).status_code == 200

        r_ab = client.post("/api/story/assets/export-brief", json={"project_dirs": [str(pdir)]})
        assert r_ab.status_code == 200
        assert "把背景改亮一点" in r_ab.json()["markdown"]

        r_eb = client.post("/api/story/export-brief", json={"project_dirs": [str(pdir)]})
        assert r_eb.status_code == 200
        assert Path(r_eb.json()["path"]).is_file()

        # Rework gate blocks AI edit when a segment is marked rework
        record_platform_block(pdir, seg_dir.name, "需返修拦截测试")
        r_gate = client.post(
            "/api/story/ai-stage",
            json={"stage": "edit_and_merge_video", "project_dirs": [str(pdir)], "force": False},
        )
        assert r_gate.status_code == 200
        assert r_gate.json().get("rework_blocked") is True

        # Clear block & final review
        assert client.post(
            "/api/story/segment/clear-blocked",
            json={"project_dir": str(pdir), "segment_name": seg_dir.name},
        ).status_code == 200

        r_fr = client.post(
            "/api/story/final-review",
            json={"project_dir": str(pdir), "status": "approved", "note": "画面和节奏非常棒"},
        )
        assert r_fr.status_code == 200
        assert r_fr.json()["final_review"]["status"] == "approved"

        # Muse 5 templates & combined submission batch
        r_prompts = client.get("/api/story/muse/prompts", params={"path": str(pdir)})
        assert r_prompts.status_code == 200
        assert len(r_prompts.json()["templates"]) == 5

        r_muse = client.post(
            "/api/story/muse/submit",
            json={
                "project_dirs": [str(pdir)],
                "sheet_url": "https://docs.google.com/spreadsheets/d/1ABC123DEF456/edit",
                "mode": "force_all",
                "submit_to_ai": False,
            },
        )
        assert r_muse.status_code == 200, r_muse.text
        assert r_muse.json()["ok"] is True

        # Outlines TSV import + edit
        r_imp = client.post(
            "/api/story/outlines/import",
            json={"root_dir": str(story_root), "raw_text": "02_新导入故事\t大纲内容测试"},
        )
        assert r_imp.status_code == 200, r_imp.text
        assert r_imp.json()["created_count"] == 1

        # Collect by date (zero double copy)
        r_col1 = client.post(
            "/api/story/collect-by-date",
            json={"project_dirs": [str(pdir)], "export_root_dir": str(export_root), "date_str": "2026-12-25"},
        )
        assert r_col1.status_code == 200, r_col1.text
        r_col2 = client.post(
            "/api/story/collect-by-date",
            json={"project_dirs": [str(pdir)], "export_root_dir": str(export_root), "date_str": "2026-12-25"},
        )
        assert r_col2.status_code == 200

        # Archive completed moves project into 已完成/
        p2 = story_root / "02_新导入故事"
        if p2.is_dir():
            r_arch = client.post("/api/story/archive-completed", json={"project_dirs": [str(p2)]})
            assert r_arch.status_code == 200
            assert r_arch.json()["moved_count"] == 1
            assert (story_root / "已完成" / "02_新导入故事").is_dir()
