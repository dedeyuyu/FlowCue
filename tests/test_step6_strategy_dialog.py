# -*- coding: utf-8 -*-
"""Regression tests for Step 6 Video Engine Strategy Dialog & dynamic prompt generation."""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication

from services.agy_stage_prompts import STAGE_PLAN_STORY_VIDEOS, build_stage_prompt
from views.story_strategy_dialog import (
    PRIMARY_STRATEGY_KEYS,
    STRATEGY_MODES,
    StoryVideoStrategyDialog,
    format_strategy_summary,
    normalize_strategy_dict,
    strategy_needs_h3,
)


def test_1_conditional_h3_backend_and_modes(app: QApplication):
    # Default dialog: 3 primary modes on top, legacy 9 modes collapsed by default
    assert PRIMARY_STRATEGY_KEYS == ("muse_only", "muse_primary", "flow_muse_primary")
    assert [m[0] for m in STRATEGY_MODES[:3]] == list(PRIMARY_STRATEGY_KEYS)
    assert len(STRATEGY_MODES) == 12

    dlg_def = StoryVideoStrategyDialog(project_names=["00_默认剧本"], colab_enabled=True)
    app.processEvents()
    assert dlg_def.values()["mode"] == "muse_primary"
    assert dlg_def.frame_legacy_modes.isHidden() is True
    assert dlg_def.btn_toggle_legacy.isChecked() is False
    assert dlg_def.grp_h3_backend.isHidden() is True
    assert "Muse" in dlg_def.chk_force_child_h3.text()
    assert dlg_def.chk_free_50pt.isHidden() is False
    # Expand legacy section manually
    dlg_def.btn_toggle_legacy.setChecked(True)
    app.processEvents()
    assert dlg_def.frame_legacy_modes.isHidden() is False
    dlg_def.close()

    # Initialized with a legacy mode -> legacy section auto-expands
    dlg = StoryVideoStrategyDialog(
        project_names=["01_测试剧本"],
        initial_strategy={"mode": "flow_only", "force_child_h3": True, "free_account_50pt_guard": True},
        colab_enabled=True,
    )
    app.processEvents()
    assert dlg.frame_legacy_modes.isHidden() is False
    assert dlg.btn_toggle_legacy.isChecked() is True
    # flow_only WITH force_child_h3=True STILL needs H3 fallback backend
    assert dlg.grp_h3_backend.isHidden() is False
    assert strategy_needs_h3(dlg.values()) is True

    # Uncheck force_child_h3 under flow_only -> hides H3 backend completely!
    dlg.chk_force_child_h3.setChecked(False)
    app.processEvents()
    assert dlg.grp_h3_backend.isHidden() is True
    assert strategy_needs_h3(dlg.values()) is False

    # Switch to smart_hybrid -> forces H3 backend visible; pick Colab H3 -> sub-mode visible!
    dlg._mode_radios["smart_hybrid"].setChecked(True)
    dlg.rb_h3_colab.setChecked(True)
    dlg.rb_colab_fl2va.setChecked(True)
    app.processEvents()
    assert dlg.grp_h3_backend.isHidden() is False
    assert dlg.frame_colab_sub.isHidden() is False
    vals = dlg.values()
    assert vals["mode"] == "smart_hybrid"
    assert vals["h3_backend"] == "colab_h3"
    assert vals["colab_h3_mode"] == "FL2VA_FRAMES"
    assert vals["colab_max_duration"] == 10
    assert "Colab H3" in format_strategy_summary(vals)
    assert "≤10s" in format_strategy_summary(vals)

    # Colab max duration override (12s / 15s)
    dlg.rb_colab_dur_12.setChecked(True)
    app.processEvents()
    assert dlg.values()["colab_max_duration"] == 12
    assert "≤12s" in format_strategy_summary(dlg.values())

    # Switch to muse_only -> hides H3 backend AND 50pt guard, routes child/sensitive to Muse
    dlg._mode_radios["muse_only"].setChecked(True)
    app.processEvents()
    assert dlg.grp_h3_backend.isHidden() is True
    assert dlg.chk_free_50pt.isHidden() is True
    assert strategy_needs_h3(dlg.values()) is False
    assert "Muse" in dlg.chk_force_child_h3.text()

    # Switch to muse_primary (pure Muse + Flow, NO H3!) -> H3 backend stays hidden
    dlg._mode_radios["muse_primary"].setChecked(True)
    dlg.chk_force_child_h3.setChecked(True)
    app.processEvents()
    assert dlg.grp_h3_backend.isHidden() is True
    assert dlg.chk_free_50pt.isHidden() is False
    assert strategy_needs_h3(dlg.values()) is False
    assert "Muse" in dlg.chk_force_child_h3.text()

    # Switch to flow_muse_primary (pure Flow + Muse, NO H3!) -> H3 backend stays hidden
    dlg._mode_radios["flow_muse_primary"].setChecked(True)
    app.processEvents()
    assert dlg.grp_h3_backend.isHidden() is True
    assert dlg.chk_free_50pt.isHidden() is False
    assert strategy_needs_h3(dlg.values()) is False
    assert "Muse" in dlg.chk_force_child_h3.text()
    dlg.close()

    norm = normalize_strategy_dict({"mode": "invalid", "h3_backend": "bad"})
    assert norm["mode"] == "muse_primary" and norm["h3_backend"] == "colab_h3" and norm["colab_max_duration"] == 10
    print("PASS - Test 1: StoryVideoStrategyDialog 3-primary-mode collapse, H3 visibility & 12-mode state")


def test_2_step6_prompt_injection():
    with tempfile.TemporaryDirectory() as tmp:
        ctx_smart = {
            "project_name": "01_街头善举",
            "project_dir": tmp,
            "story_root_dir": tmp,
            "video_strategy": {
                "mode": "smart_hybrid",
                "h3_backend": "colab_h3",
                "colab_h3_mode": "R2VA_MULTI_REF",
                "force_child_h3": True,
                "free_account_50pt_guard": True,
            },
        }
        prompt = build_stage_prompt(STAGE_PLAN_STORY_VIDEOS, ctx_smart)
        assert "omni_1_1_flash" not in prompt
        assert "omni_1_2_flash" in prompt
        assert "智能混合分流" in prompt
        assert "情感宣泄" in prompt and "冲击力" in prompt
        assert "colab_h3" in prompt and "R2VA_MULTI_REF" in prompt
        assert "6~10s" in prompt and "--mode h3_10s" in prompt
        assert "13 秒" in prompt and "48 分" in prompt

        # Paid mode (free_account_50pt_guard=False) unlocks up to 15s
        ctx_paid = {
            "project_name": "02_付费长镜",
            "project_dir": tmp,
            "story_root_dir": tmp,
            "video_strategy": {
                "mode": "flow_only",
                "h3_backend": "runninghub",
                "force_child_h3": False,
                "free_account_50pt_guard": False,
            },
        }
        prompt_paid = build_stage_prompt(STAGE_PLAN_STORY_VIDEOS, ctx_paid)
        assert "omni_1_1_flash" not in prompt_paid
        assert "14~15s 需付费高积分号" in prompt_paid or "3~15s" in prompt_paid
        assert "flow_only" in prompt_paid or "全片仅用 Flow Omni 1.2" in prompt_paid

        # Muse only mode
        ctx_muse = {
            "project_name": "03_Muse手动测试",
            "project_dir": tmp,
            "story_root_dir": tmp,
            "video_strategy": {
                "mode": "muse_only",
            },
        }
        prompt_muse = build_stage_prompt(STAGE_PLAN_STORY_VIDEOS, ctx_muse)
        assert 'default_platform="muse"' in prompt_muse
        assert "--mode muse_10s" in prompt_muse
        assert "1~5" in prompt_muse and "无背景音乐" in prompt_muse and "快慢有序" in prompt_muse and "微表情沉淀" in prompt_muse
        assert "colab_h3" not in prompt_muse

        # Muse primary mode (pure Muse + Flow, NO colab_h3, child/blood -> Muse)
        ctx_muse_prim = {
            "project_name": "04_Muse主_Flow辅",
            "project_dir": tmp,
            "story_root_dir": tmp,
            "video_strategy": {
                "mode": "muse_primary",
                "force_child_h3": True,
                "free_account_50pt_guard": True,
            },
        }
        prompt_mp = build_stage_prompt(STAGE_PLAN_STORY_VIDEOS, ctx_muse_prim)
        assert 'default_platform="muse"' in prompt_mp
        assert "colab_h3" not in prompt_mp
        assert "1~5" in prompt_mp and "Muse" in prompt_mp and "小孩" in prompt_mp and "血腥" in prompt_mp

        # Flow primary + Muse auxiliary mode (pure Flow + Muse, NO colab_h3)
        ctx_flow_muse = {
            "project_name": "05_Flow主_Muse辅",
            "project_dir": tmp,
            "story_root_dir": tmp,
            "video_strategy": {
                "mode": "flow_muse_primary",
                "force_child_h3": True,
                "free_account_50pt_guard": True,
            },
        }
        prompt_fm = build_stage_prompt(STAGE_PLAN_STORY_VIDEOS, ctx_flow_muse)
        assert 'default_platform="flow"' in prompt_fm
        assert "colab_h3" not in prompt_fm
        assert "1~5" in prompt_fm and "Muse" in prompt_fm and "血腥" in prompt_fm
    print("PASS - Test 2: Step 6 prompt generation honors 3 Muse/Flow primary modes, legacy modes & 50-pt guard")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_conditional_h3_backend_and_modes(app)
    test_2_step6_prompt_injection()
    print("\nALL STEP 6 STRATEGY DIALOG TESTS PASSED.")


if __name__ == "__main__":
    main()
