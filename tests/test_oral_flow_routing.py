# -*- coding: utf-8 -*-
"""Unit tests for Option B oral-to-Flow routing across prompt builder and MCP guardrail."""
from __future__ import annotations

from pathlib import Path

from models.story_project_model import load_project_meta, save_project_meta
from services.agy_stage_prompts import _build_step6_strategy_prompt_block
from services.mcp_core import FlowCueMCPCore


def _make_dummy_png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Minimal valid 1x1 PNG bytes
    path.write_bytes(
        bytes.fromhex(
            "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
            "0000000c4944415408d763f8cfc000000301010018dd8db00000000049454e44ae426082"
        )
    )
    return path


def test_step6_prompt_muse_primary_enforces_option_b_adult_oral_to_flow():
    def_plat, block = _build_step6_strategy_prompt_block(
        {"mode": "muse_primary", "force_child_h3": True},
        {},
    )
    assert def_plat == "muse"
    assert "纯成人口播 100% 归 Flow" in block
    assert "严禁分配给 Muse" in block
    assert 'mode="VIDEO_FRAMES"' in block
    assert "唯一例外" in block
    assert "小孩" in block


def test_prepare_story_project_auto_routes_adult_oral_to_flow_under_muse_primary(tmp_path: Path):
    data_dir = tmp_path / "data"
    story_root = tmp_path / "stories"
    proj_dir = story_root / "T000901_Test"
    proj_dir.mkdir(parents=True, exist_ok=True)
    save_project_meta(proj_dir, {"video_strategy": {"mode": "muse_primary"}, "default_platform": "muse"})

    k1_img = _make_dummy_png(tmp_path / "03_剧情关键帧_Batch2" / "B2_K1_Mama_Ending.png")
    core = FlowCueMCPCore(data_dir=data_dir, notify_ui=False)

    res = core.prepare_story_project(
        project_name="T000901_Test",
        story_root_dir=str(story_root),
        default_platform="muse",
        auto_number=False,
        segments=[
            {
                "name": "SEG05_结尾口播",
                "platform": "muse",
                "model": "muse_10s",
                "duration": 10,
                "image_paths": [str(k1_img)],
                "prompt": "保持图片中的人物一致性，视频不要穿帮，让人物开口说话：\"Amén.\"",
            },
            {
                "name": "SEG06_Ending_NoPlat",
                "duration": 10,
                "image_paths": [str(k1_img)],
                "prompt": "保持图片中的人物一致性，视频不要穿帮，让人物开口说话：\"Dios te bendiga.\"",
            },
        ],
    )

    assert "SEG05_结尾口播_10s" in res.get("oral_auto_routed_to_flow", [])
    assert "SEG06_Ending_NoPlat_10s" in res.get("oral_auto_routed_to_flow", [])
    meta = load_project_meta(proj_dir)
    for seg_key in ("SEG05_结尾口播_10s", "SEG06_Ending_NoPlat_10s"):
        ov = meta["segment_overrides"][seg_key]
        assert ov["platform"] == "flow"
        assert ov["mode"] == "VIDEO_FRAMES"
        assert ov["input_source"] == "keyframes"
        assert ov["model"] != "muse_10s"
        # Single first-frame image kept without @image1_ prefix
        assert (proj_dir / seg_key / "B2_K1_Mama_Ending.png").is_file()


def test_prepare_story_project_keeps_child_oral_on_muse(tmp_path: Path):
    data_dir = tmp_path / "data"
    story_root = tmp_path / "stories"
    proj_dir = story_root / "T000902_ChildOral"
    proj_dir.mkdir(parents=True, exist_ok=True)
    save_project_meta(proj_dir, {"video_strategy": {"mode": "muse_primary"}, "default_platform": "muse"})

    child_img = _make_dummy_png(tmp_path / "03_剧情关键帧_Batch2" / "B2_K1_Child_Ending.png")
    core = FlowCueMCPCore(data_dir=data_dir, notify_ui=False)

    res = core.prepare_story_project(
        project_name="T000902_ChildOral",
        story_root_dir=str(story_root),
        default_platform="muse",
        auto_number=False,
        segments=[
            {
                "name": "SEG05_小孩口播",
                "platform": "muse",
                "duration": 10,
                "image_paths": [str(child_img)],
                "prompt": "保持图片中的人物一致性，视频不要穿帮，让人物开口说话：画面中可爱的小孩微笑祷告。",
            }
        ],
    )

    assert not res.get("oral_auto_routed_to_flow")
    meta = load_project_meta(proj_dir)
    assert meta["segment_overrides"]["SEG05_小孩口播_10s"]["platform"] == "muse"


def test_prepare_story_project_warns_instead_of_breaking_multi_img_or_asset_oral(tmp_path: Path):
    data_dir = tmp_path / "data"
    story_root = tmp_path / "stories"
    proj_dir = story_root / "T000903_Warn"
    proj_dir.mkdir(parents=True, exist_ok=True)
    save_project_meta(proj_dir, {"video_strategy": {"mode": "muse_primary"}, "default_platform": "muse"})

    img1 = _make_dummy_png(tmp_path / "03_剧情关键帧_Batch2" / "frame1.png")
    img2 = _make_dummy_png(tmp_path / "03_剧情关键帧_Batch2" / "frame2.png")
    asset_img = _make_dummy_png(tmp_path / "02_资产库_Batch1" / "B1_Mama_GreenScreen.png")
    core = FlowCueMCPCore(data_dir=data_dir, notify_ui=False)

    res = core.prepare_story_project(
        project_name="T000903_Warn",
        story_root_dir=str(story_root),
        default_platform="muse",
        auto_number=False,
        segments=[
            {
                "name": "SEG05_结尾口播_多图",
                "platform": "muse",
                "duration": 10,
                "image_paths": [str(img1), str(img2)],
                "prompt": "结尾纯成人口播说话。",
            },
            {
                "name": "SEG06_结尾口播_绿幕",
                "platform": "muse",
                "duration": 10,
                "image_paths": [str(asset_img)],
                "prompt": "结尾纯成人口播说话。",
            },
        ],
    )

    assert not res.get("oral_auto_routed_to_flow")
    warnings = res.get("warnings") or []
    assert any("SEG05_结尾口播_多图" in w for w in warnings)
    assert any("SEG06_结尾口播_绿幕" in w for w in warnings)
    meta = load_project_meta(proj_dir)
    assert meta["segment_overrides"]["SEG05_结尾口播_多图_10s"]["platform"] == "muse"
    assert meta["segment_overrides"]["SEG06_结尾口播_绿幕_10s"]["platform"] == "muse"


def test_prepare_story_project_keeps_adult_oral_on_muse_when_muse_only(tmp_path: Path):
    data_dir = tmp_path / "data"
    story_root = tmp_path / "stories"
    proj_dir = story_root / "T000904_MuseOnly"
    proj_dir.mkdir(parents=True, exist_ok=True)
    save_project_meta(proj_dir, {"video_strategy": {"mode": "muse_only"}, "default_platform": "muse"})

    k1_img = _make_dummy_png(tmp_path / "03_剧情关键帧_Batch2" / "B2_K1_Mama_Ending.png")
    core = FlowCueMCPCore(data_dir=data_dir, notify_ui=False)

    res = core.prepare_story_project(
        project_name="T000904_MuseOnly",
        story_root_dir=str(story_root),
        default_platform="muse",
        auto_number=False,
        segments=[
            {
                "name": "SEG05_结尾口播",
                "platform": "muse",
                "duration": 10,
                "image_paths": [str(k1_img)],
                "prompt": "保持图片中的人物一致性，视频不要穿帮，让人物开口说话：\"Amén.\"",
            }
        ],
    )

    assert not res.get("oral_auto_routed_to_flow")
    assert not res.get("warnings")
    meta = load_project_meta(proj_dir)
    assert meta["segment_overrides"]["SEG05_结尾口播_10s"]["platform"] == "muse"
