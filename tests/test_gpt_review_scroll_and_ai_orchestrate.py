# -*- coding: utf-8 -*-
"""Regression tests for:
Task A: GptImageReviewDialog scroll bar preservation across single delete, Delete key,
        multi-image keep-only delete, slot delete, undo restore, horizontal scroll,
        bottom clamping, and user-scroll override.
Task B: GptImageTabWidget AI video orchestration button accessible in BOTH stages
        (1.绿幕/资产库 -> orchestrate_source="assets", 2.剧情关键帧 -> orchestrate_source="keyframes"),
        folder validation under projects_root_dir, AI queue job labels, minimumSizeHint width,
        and build_stage_prompt(STAGE_PLAN_STORY_VIDEOS) prompt variants + backward compatibility.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QEventLoop, Qt, QTimer
from PyQt6.QtGui import QColor, QImage, QKeyEvent
from PyQt6.QtWidgets import QAbstractSlider, QApplication, QMessageBox, QPushButton

from models.gpt_image_model import GPT_STAGE_ASSETS, GPT_STAGE_KEYFRAMES, GptImageModel
from services.agy_runner import AgyRunnerManager
from services.agy_stage_prompts import STAGE_PLAN_STORY_VIDEOS, build_stage_prompt
from views.gpt_image_review_dialog import GptImageReviewDialog
from views.gpt_image_tab import GptImageTabWidget
from views.story_strategy_dialog import StoryVideoStrategyDialog


def _wait_ms(app: QApplication, ms: int = 240) -> None:
    app.processEvents()
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    app.processEvents()


def _save_dummy_png(path: Path, color: str = "#3B82F6") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QImage(96, 96, QImage.Format.Format_RGB32)
    img.fill(QColor(color))
    assert img.save(str(path)), f"Failed to save dummy image: {path}"


def test_1_review_dialog_scroll_preserved_across_all_delete_and_undo_flows(app: QApplication):
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        root = Path(tmp) / "projects"
        ws.mkdir()
        root.mkdir()

        model = GptImageModel(ws)
        model.set_projects_root_dir(str(root))
        # Create several projects so list_projects is also populated
        for p_idx in range(1, 15):
            model.create_project(f"P{p_idx:02d}_ScrollTest")
        proj = "P07_ScrollTest"
        sdir = model.get_stage_dir(proj, GPT_STAGE_KEYFRAMES)

        items = []
        for i in range(1, 31):
            lbl = f"{i:02d}"
            items.append({
                "name": lbl,
                "prompt": f"keyframe shot {lbl}",
                "project_name": proj,
                "stage": GPT_STAGE_KEYFRAMES,
            })
            _save_dummy_png(sdir / f"{lbl}.png", "#2563EB")
            if i == 15:
                _save_dummy_png(sdir / f"{lbl}-2.png", "#10B981")
            if i == 16:
                _save_dummy_png(sdir / f"{lbl}-2.png", "#F59E0B")
                _save_dummy_png(sdir / f"{lbl}-3.png", "#EF4444")
        model.add_tasks(items)

        dlg = GptImageReviewDialog(model, initial_project=proj, initial_stage=GPT_STAGE_KEYFRAMES)
        dlg.resize(900, 620)
        dlg.show()
        _wait_ms(app, 60)

        sb = dlg.scroll.verticalScrollBar()
        assert sb.maximum() > 800, f"Expected tall scrollable gallery, got max={sb.maximum()}"

        # Scroll gallery to middle (far from both top=0 and bottom=max)
        target_v = sb.maximum() // 2
        sb.setValue(target_v)
        _wait_ms(app, 40)
        assert sb.value() == target_v

        # 1a) Click X button on 2-image card #15 with focus on the QPushButton (exact focus-cascade repro!)
        ek15 = next(e["entry_key"] for e in dlg._cur_entries if e["slot_label"] == "15")
        card15 = dlg._cards_by_key[ek15]
        del_btns = card15._pair_tiles[1].findChildren(QPushButton)
        assert del_btns, "Expected X delete button on _VariantThumbTile"
        del_btns[0].setFocus()
        app.processEvents()
        del_btns[0].click()
        assert sb.value() == target_v, f"[1a sync] Scroll jumped to {sb.value()} (expected {target_v})"
        _wait_ms(app, 250)
        assert sb.value() == target_v, f"[1a settled] Scroll jumped to {sb.value()} (expected {target_v})"

        # 1b) Delete single-image slot #14 via Delete key (leaves empty placeholder slot)
        ek14 = next(e["entry_key"] for e in dlg._cur_entries if e["slot_label"] == "14")
        dlg._on_card_clicked(ek14)
        dlg._cards_by_key[ek14].setFocus()
        app.processEvents()
        key_ev = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
        dlg.keyPressEvent(key_ev)
        assert sb.value() == target_v, f"[1b sync] Scroll jumped to {sb.value()} (expected {target_v})"
        _wait_ms(app, 250)
        assert sb.value() == target_v, f"[1b settled] Scroll jumped to {sb.value()} (expected {target_v})"

        # 1c) Multi-image delete (keep_only_selected_variant) on 3-image card #16
        ek16 = next(e["entry_key"] for e in dlg._cur_entries if e["slot_label"] == "16")
        dlg._on_card_clicked(ek16)
        assert dlg.keep_only_selected_variant(variant_idx=0) is True
        assert sb.value() == target_v, f"[1c sync] Scroll jumped to {sb.value()} (expected {target_v})"
        _wait_ms(app, 250)
        assert sb.value() == target_v, f"[1c settled] Scroll jumped to {sb.value()} (expected {target_v})"

        # 1d) Delete entire slot #17 via delete_selected_slot
        ek17 = next(e["entry_key"] for e in dlg._cur_entries if e["slot_label"] == "17")
        dlg._on_card_clicked(ek17)
        assert dlg.delete_selected_slot() is True
        expected_after_slot_del = min(target_v, sb.maximum())
        assert sb.value() == expected_after_slot_del, f"[1d sync] Expected {expected_after_slot_del}, got {sb.value()}"
        _wait_ms(app, 250)
        assert sb.value() == expected_after_slot_del, f"[1d settled] Expected {expected_after_slot_del}, got {sb.value()}"

        # 1e) Undo delete restores slot #17 while keeping scroll position
        assert dlg.undo_last_delete() is True
        assert sb.value() == expected_after_slot_del, f"[1e sync] Expected {expected_after_slot_del}, got {sb.value()}"
        _wait_ms(app, 250)
        assert sb.value() == expected_after_slot_del, f"[1e settled] Expected {expected_after_slot_del}, got {sb.value()}"

        # 1f) Bottom clamping: scroll to bottom, delete last several slots -> clamps to new maximum (not 0!)
        old_max = sb.maximum()
        sb.setValue(old_max)
        _wait_ms(app, 40)
        for lbl_rm in ("30", "29", "28", "27"):
            ek_rm = next(e["entry_key"] for e in dlg._cur_entries if e["slot_label"] == lbl_rm)
            dlg._on_card_clicked(ek_rm)
            assert dlg.delete_selected_slot() is True
        _wait_ms(app, 250)
        new_max = sb.maximum()
        assert new_max < old_max, f"Expected max to shrink after deleting bottom row ({old_max} -> {new_max})"
        assert sb.value() == new_max and sb.value() > 0, (
            f"[1f clamp] Expected clamped bottom {new_max}, got {sb.value()}"
        )

        # 1g) User manual scroll cancels delayed restore timers (never fights the user!)
        mid_v = sb.maximum() // 2
        sb.setValue(mid_v)
        _wait_ms(app, 40)
        ek13 = next(e["entry_key"] for e in dlg._cur_entries if e["slot_label"] == "13")
        dlg._on_card_clicked(ek13)
        assert dlg.delete_selected_entry() is True
        # Immediately simulate user scrolling to a new position before 60ms/180ms timers fire
        user_target = 120
        sb.triggerAction(QAbstractSlider.SliderAction.SliderPageStepSub)
        sb.setValue(user_target)
        _wait_ms(app, 250)
        assert sb.value() == user_target, f"[1g user scroll] Delayed timer overrode user scroll: {sb.value()} != {user_target}"

        # 1h) Horizontal scroll preservation when cards exceed viewport width
        dlg.set_card_width(500, save_setting=False)
        dlg.resize(620, 560)
        _wait_ms(app, 140)
        hsb = dlg.scroll.horizontalScrollBar()
        if hsb.maximum() > 10:
            h_target = hsb.maximum() // 2
            v_target2 = min(sb.maximum(), 600)
            sb.setValue(v_target2)
            hsb.setValue(h_target)
            _wait_ms(app, 40)
            ek12 = next(e["entry_key"] for e in dlg._cur_entries if e["slot_label"] == "12")
            dlg._on_card_clicked(ek12)
            assert dlg.delete_selected_entry() is True
            _wait_ms(app, 250)
            assert sb.value() == min(v_target2, sb.maximum()), f"[1h v] Got {sb.value()}"
            assert hsb.value() == min(h_target, hsb.maximum()), f"[1h h] Expected {h_target}, got {hsb.value()}"

        dlg.close()
    print("PASS - Test 1: GptImageReviewDialog scroll preserved across single/key/multi/slot delete, undo, clamp & h-scroll")


def test_2_gpt_tab_ai_orchestrate_button_both_stages_and_validation(app: QApplication):
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        root = Path(tmp) / "projects"
        ws.mkdir()
        root.mkdir()

        class _DummyCM:
            workspace_dir = ws
            data_dir = ws
            story_root_dir = str(Path(tmp) / "stories")
            atlas_root_dir = ""
            story_step6_strategy = None

            def load(self):
                pass

            def save(self):
                pass

        recorded_jobs: list[dict] = []

        def _fake_hook(job_dict, is_cancelled_cb, log_cb):
            recorded_jobs.append(dict(job_dict))
            return True, "ok", ""

        runner = AgyRunnerManager(ws, runner_hook=_fake_hook)
        cm = _DummyCM()
        tab = GptImageTabWidget(None, cm, None, agy_runner=runner)
        tab.model.set_projects_root_dir(str(root))
        tab.model.create_project("P_Alpha")
        tab.model.create_project("P_Beta")
        tab.refresh_all()
        tab.show()
        app.processEvents()

        try:
            # Stage 1: 1.绿幕/资产库 (GPT_STAGE_ASSETS)
            tab.stage_tab_bar.setCurrentIndex(0)
            app.processEvents()
            assert tab._current_stage == GPT_STAGE_ASSETS
            assert tab.btn_ai_plan_videos.isVisible() is True, "AI orchestrate button must be visible in assets stage"
            assert "资产" in tab.btn_ai_plan_videos.text()
            assert "绿幕" in tab.btn_ai_plan_videos.toolTip()
            assert tab.minimumSizeHint().width() <= 1050, (
                f"Assets stage min width too wide: {tab.minimumSizeHint().width()}"
            )

            # Click in assets stage for current selected project P_Alpha
            tab._current_project_name = "P_Alpha"
            tab._checked_projects.clear()
            with patch.object(tab, "_prompt_step6_video_strategy", return_value={"mode": "muse_primary"}) as mock_strat:
                tab.btn_ai_plan_videos.click()
                _wait_ms(app, 120)
                mock_strat.assert_called_once()
                _, kwargs = mock_strat.call_args
                assert kwargs.get("orchestrate_source") == "assets"

            jobs_assets = [j for j in runner.list_jobs() if j["project_name"] == "P_Alpha"]
            assert len(jobs_assets) == 1
            ja = jobs_assets[0]
            assert ja["stage"] == STAGE_PLAN_STORY_VIDEOS
            assert ja["context"].get("orchestrate_source") == "assets"
            assert "绿幕资产" in ja["stage_label"], f"Unexpected assets stage_label: {ja['stage_label']}"
            assert "绿幕资产" in ja["stage_short"], f"Unexpected assets stage_short: {ja['stage_short']}"

            # Stage 2: 2.剧情关键帧 (GPT_STAGE_KEYFRAMES)
            tab.stage_tab_bar.setCurrentIndex(1)
            app.processEvents()
            assert tab._current_stage == GPT_STAGE_KEYFRAMES
            assert tab.btn_ai_plan_videos.isVisible() is True, "AI orchestrate button must be visible in keyframes stage"
            assert "关键帧" in tab.btn_ai_plan_videos.text()
            assert "关键帧" in tab.btn_ai_plan_videos.toolTip()
            assert tab.minimumSizeHint().width() <= 1050, (
                f"Keyframes stage min width too wide: {tab.minimumSizeHint().width()}"
            )

            # Checked multi-project batch in keyframes stage
            tab._checked_projects = {"P_Alpha", "P_Beta"}
            with patch.object(tab, "_prompt_step6_video_strategy", return_value={"mode": "muse_only"}) as mock_strat2:
                tab.btn_ai_plan_videos.click()
                _wait_ms(app, 150)
                mock_strat2.assert_called_once()
                _, kwargs2 = mock_strat2.call_args
                assert kwargs2.get("orchestrate_source") == "keyframes"

            all_jobs = runner.list_jobs()
            kf_jobs = [j for j in all_jobs if j["context"].get("orchestrate_source") == "keyframes"]
            assert {j["project_name"] for j in kf_jobs} == {"P_Alpha", "P_Beta"}
            for jk in kf_jobs:
                assert jk["stage"] == STAGE_PLAN_STORY_VIDEOS
                assert "关键帧" in jk["stage_label"], f"Unexpected keyframes stage_label: {jk['stage_label']}"
                assert "关键帧" in jk["stage_short"], f"Unexpected keyframes stage_short: {jk['stage_short']}"

            # Validation: missing project directory under projects_root_dir MUST be rejected cleanly
            before_cnt = len(runner.list_jobs())
            with patch.object(QMessageBox, "warning") as mock_warn, patch.object(
                tab, "_prompt_step6_video_strategy", return_value={"mode": "muse_only"}
            ) as mock_strat3:
                tab._submit_ai_stage(STAGE_PLAN_STORY_VIDEOS, explicit_projects=["P_Ghost_NotOnDisk"])
                mock_warn.assert_called_once()
                mock_strat3.assert_not_called()
            assert len(runner.list_jobs()) == before_cnt, "Missing project folder must not enqueue a job"

            # Strategy dialog banner reflects orchestrate_source cleanly
            sd_a = StoryVideoStrategyDialog(project_names=["P_Alpha"], orchestrate_source="assets")
            assert "绿幕/资产图直排" in sd_a.windowTitle()
            sd_a.close()
            sd_k = StoryVideoStrategyDialog(project_names=["P_Alpha"], orchestrate_source="keyframes")
            assert "剧情关键帧编排" in sd_k.windowTitle()
            sd_k.close()
        finally:
            runner.stop_all()
            tab.close()
    print("PASS - Test 2: GptImageTabWidget AI orchestrate button in both stages, context, queue labels, validation & width")


def test_3_stage_plan_story_videos_prompt_variants():
    with tempfile.TemporaryDirectory() as tmp:
        base_ctx = {
            "project_name": "T000100-奇迹测试-2026-12-20",
            "project_dir": tmp,
            "story_root_dir": tmp,
            "video_strategy": {"mode": "muse_primary"},
        }

        # 1) orchestrate_source == "assets"
        p_assets = build_stage_prompt(
            STAGE_PLAN_STORY_VIDEOS,
            {**base_ctx, "orchestrate_source": "assets"},
        )
        assert 'orchestrate_source="assets"' in p_assets
        assert "绿幕/资产图直排" in p_assets
        assert "02_资产库_Batch1" in p_assets
        assert "严禁要求、等待" in p_assets
        assert "严禁把纯绿幕图传给" not in p_assets
        assert "flowcue_prepare_story_project" in p_assets

        # 2) orchestrate_source == "keyframes"
        p_kf = build_stage_prompt(
            STAGE_PLAN_STORY_VIDEOS,
            {**base_ctx, "orchestrate_source": "keyframes"},
        )
        assert 'orchestrate_source="keyframes"' in p_kf
        assert "剧情关键帧编排" in p_kf
        assert "03_剧情关键帧_Batch2" in p_kf
        assert "02_资产库_Batch1" in p_kf
        assert "严禁要求、等待" not in p_kf
        assert "flowcue_prepare_story_project" in p_kf

        # 3) orchestrate_source omitted -> 100% backward-compatible default behavior
        p_default = build_stage_prompt(STAGE_PLAN_STORY_VIDEOS, dict(base_ctx))
        assert "基于已过审关键帧" in p_default
        assert '除 `platform="dola"` 允许直吃' in p_default
        assert "orchestrate_source=" not in p_default
        assert "flowcue_prepare_story_project" in p_default

    print("PASS - Test 3: build_stage_prompt(STAGE_PLAN_STORY_VIDEOS) assets vs keyframes vs backward-compatible default")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_review_dialog_scroll_preserved_across_all_delete_and_undo_flows(app)
    test_2_gpt_tab_ai_orchestrate_button_both_stages_and_validation(app)
    test_3_stage_plan_story_videos_prompt_variants()
    print("\nALL GPT REVIEW SCROLL & AI ORCHESTRATE TESTS PASSED.")


if __name__ == "__main__":
    main()
