# -*- coding: utf-8 -*-
"""
Unit & headless PyQt6 tests for:
1. is_oral_story_segment
2. recommend_bgm_track_budget (short / medium / long, excluding oral segments)
3. batch_set_projects_bgm_mode (checked-only, song_lead protection, library/generate/none)
4. build_ai_edit_brief_markdown & mcp_core.get_story_review_notes dynamic budget
5. services/agy_stage_prompts.py duration-aware climax-only rules
6. Headless PyQt6 StoryVideoTabWidget batch BGM UI + StoryReviewWidget.btn_batch_apply_bgm
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from models.config_manager import ConfigManager
from models.story_edit_notes import (
    batch_set_projects_bgm_mode,
    build_ai_edit_brief_markdown,
    is_oral_story_segment,
    load_project_edit_notes,
    normalize_bgm_config,
    recommend_bgm_track_budget,
    save_project_edit_notes,
)
from services.agy_stage_prompts import (
    STAGE_EDIT_AND_MERGE_VIDEO,
    STAGE_PLAN_STORY_BGM,
    build_stage_prompt,
)
from services.mcp_core import FlowCueMCPCore


def _make_story_project(root: Path, name: str, seg_names: list[str]) -> Path:
    proj_dir = root / name
    (proj_dir / "videos").mkdir(parents=True, exist_ok=True)
    for idx, sn in enumerate(seg_names, start=1):
        sd = proj_dir / sn
        sd.mkdir(parents=True, exist_ok=True)
        (sd / "prompt.txt").write_text(f"Prompt {idx}", encoding="utf-8")
    return proj_dir


def test_is_oral_story_segment():
    assert is_oral_story_segment({"name": "SEG05_结尾口播"}) is True
    assert is_oral_story_segment({"name": "SEG04_对镜口播呼吁"}) is True
    assert is_oral_story_segment({"name": "06_oral_cta"}) is True
    assert is_oral_story_segment({"clean_stem": "EP01_SEG08_outro"}) is True
    assert is_oral_story_segment({"video_filename": "seg09_ending_oral.mp4"}) is True
    assert is_oral_story_segment({"name": "SEG02_scene", "role": "oral"}) is True
    # Must NOT false-positive on words containing "oral"
    assert is_oral_story_segment({"name": "SEG01_floral_garden"}) is False
    assert is_oral_story_segment({"name": "SEG02_moral_lesson"}) is False
    assert is_oral_story_segment({"name": "SEG03_choral_hall"}) is False
    assert is_oral_story_segment({"name": "SEG04_story_scene"}) is False


def test_recommend_bgm_track_budget_tiers():
    # Short: 3 story clips (30s) + 1 oral clip (15s)
    short3 = [
        {"name": "SEG01_rain", "duration": 10},
        {"name": "SEG02_cry", "duration": 10},
        {"name": "SEG03_hug", "duration": 10},
        {"name": "SEG04_结尾口播", "duration": 15},
    ]
    b3 = recommend_bgm_track_budget(short3)
    assert b3["tier"] == "short"
    assert b3["oral_segments"] == 1
    assert b3["non_oral_segments"] == 3
    assert b3["non_oral_duration_s"] == 30.0
    assert b3["recommended_min"] == 1
    assert b3["recommended_max"] == 1
    assert b3["hard_max"] == 2
    assert "1 首" in b3["guidance"]
    assert "口播段严格零配乐" in b3["guidance"]
    assert "0.08~0.11" in b3["guidance"]

    # Short 5 clips: 5 story clips (50s) + 1 oral clip (15s)
    short5 = [{"name": f"SEG0{i}_s", "duration": 10} for i in range(1, 6)] + [
        {"name": "SEG06_oral", "duration": 15}
    ]
    b5 = recommend_bgm_track_budget(short5)
    assert b5["tier"] == "short"
    assert b5["recommended_max"] == 2
    assert b5["hard_max"] == 2

    # Short-count 4 Muse clips (4x20s = 80s) + 1 oral clip -> still short!
    muse4 = [{"name": f"SEG0{i}_m", "duration": 20} for i in range(1, 5)] + [
        {"name": "SEG05_结尾口播", "duration": 15}
    ]
    bm = recommend_bgm_track_budget(muse4)
    assert bm["tier"] == "short"
    assert bm["non_oral_segments"] == 4
    assert bm["non_oral_duration_s"] == 80.0
    assert bm["hard_max"] == 2

    # Medium: 8 story clips (80s) + 1 oral clip
    med8 = [{"name": f"SEG0{i}_s", "duration": 10} for i in range(1, 9)] + [
        {"name": "SEG09_outro", "duration": 15}
    ]
    bmed = recommend_bgm_track_budget(med8)
    assert bmed["tier"] == "medium"
    assert bmed["recommended_min"] == 1
    assert bmed["recommended_max"] == 2
    assert bmed["hard_max"] == 3

    # Long: 14 story clips (150s) + 2 oral clips
    long14 = [{"name": f"SEG{i:02d}_s", "duration": 150.0 / 14.0} for i in range(1, 15)] + [
        {"name": "SEG15_口播", "duration": 15},
        {"name": "SEG16_oral_end", "duration": 10},
    ]
    blong = recommend_bgm_track_budget(long14)
    assert blong["tier"] == "long"
    assert blong["oral_segments"] == 2
    assert blong["non_oral_segments"] == 14
    assert blong["recommended_min"] == 2
    assert blong["recommended_max"] == 3
    assert blong["hard_max"] == 4

    # Empty segments -> auto fallback
    bauto = recommend_bgm_track_budget([])
    assert bauto["tier"] == "auto"
    assert bauto["hard_max"] == 4


def test_batch_set_projects_bgm_mode_and_song_lead_protection(tmp_path: Path):
    p1 = _make_story_project(tmp_path, "T01_NormalA", ["SEG01_a", "SEG02_口播"])
    p2 = _make_story_project(tmp_path, "T02_SongLead", ["SEG01_sing", "SEG02_口播"])
    p3 = _make_story_project(tmp_path, "T03_Unchecked", ["SEG01_c"])

    # Seed p1 with stale library track
    n1 = load_project_edit_notes(p1, p1.name)
    n1["bgm_config"] = normalize_bgm_config(
        {
            "mode": "library",
            "bgm_path": str(tmp_path / "old.mp3"),
            "bgm_title": "旧曲",
            "bgm_tracks": [{"act": "旧幕", "bgm_path": str(tmp_path / "old.mp3")}],
            "volume": 0.12,
        }
    )
    save_project_edit_notes(p1, n1)

    # Seed p2 with song_lead
    n2 = load_project_edit_notes(p2, p2.name)
    n2["bgm_config"] = normalize_bgm_config(
        {
            "mode": "song_lead",
            "bgm_path": str(tmp_path / "lead_song.mp3"),
            "bgm_title": "主唱歌曲",
            "volume": 1.0,
            "ducking": False,
        }
    )
    save_project_edit_notes(p2, n2)

    res = batch_set_projects_bgm_mode([p1, p2], "ai_auto_library", skip_song_lead=True)
    assert res["ok"] is True
    assert res["updated_count"] == 1
    assert res["skipped_song_lead"] == ["T02_SongLead"]

    # p1 updated and stale tracks cleared
    c1 = load_project_edit_notes(p1, p1.name)["bgm_config"]
    assert c1["mode"] == "ai_auto_library"
    assert c1["bgm_path"] == ""
    assert c1["bgm_tracks"] == []

    # p2 protected
    c2 = load_project_edit_notes(p2, p2.name)["bgm_config"]
    assert c2["mode"] == "song_lead"
    assert c2["bgm_title"] == "主唱歌曲"
    assert c2["volume"] == 1.0

    # p3 untouched
    c3 = load_project_edit_notes(p3, p3.name)["bgm_config"]
    assert c3["mode"] == "none"

    # Batch library mode
    lib_mp3 = str((tmp_path / "unified.mp3").resolve()).replace("\\", "/")
    res_lib = batch_set_projects_bgm_mode([p1, p3], "library", bgm_path=lib_mp3, bgm_title="统一暖曲")
    assert res_lib["updated_count"] == 2
    assert load_project_edit_notes(p1, p1.name)["bgm_config"]["bgm_title"] == "统一暖曲"
    assert load_project_edit_notes(p3, p3.name)["bgm_config"]["bgm_path"] == lib_mp3

    # Batch generate and none
    assert batch_set_projects_bgm_mode([p3], "generate")["updated_count"] == 1
    assert load_project_edit_notes(p3, p3.name)["bgm_config"]["mode"] == "generate"
    assert batch_set_projects_bgm_mode([p3], "none")["updated_count"] == 1
    assert load_project_edit_notes(p3, p3.name)["bgm_config"]["mode"] == "none"

    with pytest.raises(ValueError):
        batch_set_projects_bgm_mode([p1], "invalid_mode")


def test_brief_markdown_and_mcp_review_notes_use_short_budget(tmp_path: Path):
    proj_dir = _make_story_project(
        tmp_path,
        "T10_ShortStory",
        ["SEG01_intro", "SEG02_sad", "SEG03_turn", "SEG04_warm", "SEG05_结尾口播"],
    )
    notes = load_project_edit_notes(proj_dir, proj_dir.name)
    notes["bgm_config"] = normalize_bgm_config({"mode": "ai_auto_library"})
    save_project_edit_notes(proj_dir, notes)

    proj = {
        "name": proj_dir.name,
        "dir": str(proj_dir),
        "segments": [
            {"index": 1, "name": "SEG01_intro", "duration": 10, "completed": True},
            {"index": 2, "name": "SEG02_sad", "duration": 10, "completed": True},
            {"index": 3, "name": "SEG03_turn", "duration": 10, "completed": True},
            {"index": 4, "name": "SEG04_warm", "duration": 10, "completed": True},
            {"index": 5, "name": "SEG05_结尾口播", "duration": 12, "completed": True},
        ],
    }
    md = build_ai_edit_brief_markdown(proj, notes_data=notes)
    assert "短故事片" in md
    assert "挑出 2~3 首、最多 4 首" not in md
    assert "严禁超过 2 首" in md
    assert "口播段严格零配乐" in md

    # MCP get_story_review_notes includes bgm_track_budget
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    core = FlowCueMCPCore(data_dir=data_dir, notify_ui=False)
    info = core.get_story_review_notes(str(proj_dir), story_root_dir=str(tmp_path))
    assert "bgm_track_budget" in info
    assert info["bgm_track_budget"]["tier"] == "short"
    assert info["bgm_track_budget"]["oral_segments"] == 1
    assert info["bgm_track_budget"]["non_oral_segments"] == 4
    assert "挑出 2~3 首、最多 4 首" not in info["ai_edit_brief"]


def test_agy_stage_prompts_duration_aware_bgm():
    p_plan = build_stage_prompt(
        STAGE_PLAN_STORY_BGM,
        context={
            "project_name": "T10_ShortStory",
            "project_dir": "D:/tmp/T10_ShortStory",
            "story_project_dir": "D:/tmp/T10_ShortStory",
        },
    )
    assert "短故事片" in p_plan
    assert "1~2" in p_plan
    assert "口播段严格零配乐" in p_plan
    assert "0.08~0.11" in p_plan
    assert "严禁硬凑 3~4 首" in p_plan

    p_merge = build_stage_prompt(
        STAGE_EDIT_AND_MERGE_VIDEO,
        context={
            "project_name": "T10_ShortStory",
            "project_dir": "D:/tmp/T10_ShortStory",
            "story_project_dir": "D:/tmp/T10_ShortStory",
        },
    )
    assert "bgm_track_budget" in p_merge
    assert "严禁短片强塞多首" in p_merge
    assert "绝对零背景音乐" in p_merge
    assert "0.08~0.11" in p_merge
    assert "挑选 **2~3 首（最多 4 首）**" not in p_merge


def test_headless_story_video_tab_batch_bgm_ui(tmp_path: Path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication
    from views.story_video_tab import StoryVideoTabWidget

    app = QApplication.instance() or QApplication([])
    p_a = _make_story_project(tmp_path, "01_StoryA", ["SEG01_a", "SEG02_口播"])
    p_b = _make_story_project(tmp_path, "02_StorySong", ["SEG01_sing", "SEG02_口播"])
    p_c = _make_story_project(tmp_path, "03_StoryC", ["SEG01_c"])

    # Seed p_b as song_lead
    nb = load_project_edit_notes(p_b, p_b.name)
    nb["bgm_config"] = normalize_bgm_config(
        {
            "mode": "song_lead",
            "bgm_path": str(tmp_path / "lead.mp3"),
            "bgm_title": "主唱",
            "volume": 1.0,
            "ducking": False,
        }
    )
    save_project_edit_notes(p_b, nb)

    ws_dir = tmp_path / "ws"
    ws_dir.mkdir(parents=True, exist_ok=True)
    cm = ConfigManager(str(ws_dir))
    cm.story_root_dir = str(tmp_path)
    cm.save()

    tab = StoryVideoTabWidget(plugin_server=None, config_manager=cm)
    try:
        tab.reload_story_projects(from_watcher=False)
        assert tab.list_projects.count() == 3

        # Select 01_StoryA as current project
        for i in range(tab.list_projects.count()):
            it = tab.list_projects.item(i)
            d = str(it.data(Qt.ItemDataRole.UserRole) or "")
            if Path(d).name == "01_StoryA":
                tab.list_projects.setCurrentRow(i)
                it.setCheckState(Qt.CheckState.Checked)
            elif Path(d).name == "02_StorySong":
                it.setCheckState(Qt.CheckState.Checked)
            else:
                it.setCheckState(Qt.CheckState.Unchecked)

        app.processEvents()

        # Run batch auto-BGM on checked items
        res = tab.on_batch_set_story_bgm("ai_auto_library", silent=True)
        app.processEvents()

        assert res["updated_count"] == 1
        assert res["skipped_song_lead"] == ["02_StorySong"]
        assert load_project_edit_notes(p_a, p_a.name)["bgm_config"]["mode"] == "ai_auto_library"
        assert load_project_edit_notes(p_b, p_b.name)["bgm_config"]["mode"] == "song_lead"
        assert load_project_edit_notes(p_c, p_c.name)["bgm_config"]["mode"] == "none"

        # Switch to review_widget tab so staged project commits and verify synced immediately
        tab.right_tabs.setCurrentWidget(tab.review_widget)
        app.processEvents()
        assert tab.review_widget.combo_bgm_mode.currentData() == "ai_auto_library"

        # Running batch update while review_widget is active refreshes live immediately
        res2 = tab.on_batch_set_story_bgm("none", silent=True)
        app.processEvents()
        assert res2["updated_count"] == 1
        assert tab.review_widget.combo_bgm_mode.currentData() == "none"

        # Re-apply ai_auto_library to check list badges & signal
        tab.on_batch_set_story_bgm("ai_auto_library", silent=True)
        app.processEvents()
        assert tab.review_widget.combo_bgm_mode.currentData() == "ai_auto_library"

        # List badges updated immediately
        badge_map = {}
        for i in range(tab.list_projects.count()):
            it = tab.list_projects.item(i)
            nm = Path(str(it.data(Qt.ItemDataRole.UserRole))).name
            badge_map[nm] = it.text()
        assert "🤖自动配乐" in badge_map["01_StoryA"]
        assert "🎤主唱" in badge_map["02_StorySong"]
        assert "🤖自动配乐" not in badge_map["03_StoryC"]

        # Test StoryReviewWidget.btn_batch_apply_bgm signal emission (suppress modal QMessageBox)
        from PyQt6.QtWidgets import QMessageBox
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: None)
        emitted: list[dict] = []
        tab.review_widget.batchApplyBgmRequested.connect(lambda c: emitted.append(dict(c)))
        tab.review_widget.combo_bgm_mode.setCurrentIndex(
            tab.review_widget.combo_bgm_mode.findData("generate")
        )
        tab.review_widget.btn_batch_apply_bgm.click()
        app.processEvents()
        assert len(emitted) == 1
        assert emitted[0]["mode"] == "generate"
    finally:
        tab.cleanup()
        tab.deleteLater()
        app.processEvents()
