# -*- coding: utf-8 -*-
"""
Verification tests for:
1. Per-stage Antigravity model & reasoning effort (--effort) routing (models/agy_config.py + AgyConfigDialog)
2. Multilingual Google Vids quota-exhausted detection (Python + actual JS regex in extension/injects/ui.js)
3. Desktop _handle_vids_hosted_batch_finished quota handling (mark exhausted, release uncompleted segments, swap browser)
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from models.agy_config import (
    AGY_CONFIG_VERSION,
    DEFAULT_LIGHT_MODEL,
    MODEL_TOKEN_LIGHT,
    MODEL_TOKEN_MAIN,
    STAGE_ORDER,
    get_default_stage_efforts,
    get_default_stage_models,
    load_agy_config,
    normalize_agy_config,
    reconcile_model_and_effort,
    resolve_stage_model_and_effort,
    save_agy_config,
)
from services.agy_stage_prompts import STAGE_META
from views.hosted_mode_widget import HostedModeWidget, is_vids_quota_exhausted_text

_APP_REF: QApplication | None = None


def _app() -> QApplication:
    global _APP_REF
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    _APP_REF = app
    return app


def test_agy_stage_order_covers_all_stage_meta():
    assert set(STAGE_ORDER) == set(STAGE_META.keys())
    assert len(STAGE_ORDER) == 19


def test_agy_config_v10_defaults_migration_and_resolution():
    # Old v9 config without routing fields migrates cleanly
    old_raw = {
        "version": 9,
        "model": "claude-opus-5-5-high",
        "max_concurrency": 2,
    }
    cfg = normalize_agy_config(old_raw)
    assert cfg["version"] == AGY_CONFIG_VERSION
    assert cfg["light_model"] == DEFAULT_LIGHT_MODEL
    assert cfg["stage_routing_enabled"] is True

    # Heavy stage -> main model + high
    assert resolve_stage_model_and_effort("analyze_and_assets", cfg) == ("claude-opus-5-5-high", "")
    assert resolve_stage_model_and_effort("plan_story_videos", cfg) == ("claude-opus-5-5-high", "")
    # Balanced stage -> main model suffix remapped to medium, zero redundant --effort flag
    assert resolve_stage_model_and_effort("rework_assets", cfg) == ("claude-opus-5-5-medium", "")
    assert resolve_stage_model_and_effort("edit_and_merge_video", cfg) == ("claude-opus-5-5-medium", "")
    # Light stage -> light model (floor: gemini-helium-medium) with empty --effort
    assert DEFAULT_LIGHT_MODEL == "gemini-helium-medium"
    assert resolve_stage_model_and_effort("project_select_presets", cfg) == ("gemini-helium-medium", "")
    assert resolve_stage_model_and_effort("reels_design_title_card", cfg) == ("gemini-helium-medium", "")
    assert resolve_stage_model_and_effort("muse_sheet_submit", cfg) == ("gemini-helium-medium", "")

    # Legacy v10 config using banned Hydrogen / Helium-Low auto-upgrades to gemini-helium-medium
    legacy_v10 = {
        "version": 10,
        "model": "gemini-helium-high",
        "light_model": "gemini-4-hydrogen-low",
        "stage_models": {
            "reels_design_title_card": "gemini-4-hydrogen-high",
            "project_select_presets": "gemini-helium-low",
        },
        "stage_efforts": {
            "reels_design_title_card": "low",
            "project_select_presets": "low",
        },
    }
    mig = normalize_agy_config(legacy_v10)
    assert mig["light_model"] == "gemini-helium-medium"
    assert resolve_stage_model_and_effort("reels_design_title_card", mig) == ("gemini-helium-medium", "")
    assert resolve_stage_model_and_effort("project_select_presets", mig) == ("gemini-helium-medium", "")

    # Explicit per-stage override (non-banned model) remaps suffix cleanly
    cfg["stage_models"]["project_select_presets"] = "gemini-helium-medium"
    cfg["stage_efforts"]["project_select_presets"] = "high"
    assert resolve_stage_model_and_effort("project_select_presets", cfg) == ("gemini-helium-high", "")

    # Empty light_model falls back to main model, remapped to stage effort
    cfg["light_model"] = ""
    assert resolve_stage_model_and_effort("reels_design_title_card", cfg) == ("claude-opus-5-5-medium", "")

    # Routing disabled -> always main model reconciled with global effort
    cfg["stage_routing_enabled"] = False
    cfg["effort"] = "medium"
    assert resolve_stage_model_and_effort("analyze_and_assets", cfg) == ("claude-opus-5-5-medium", "")
    assert resolve_stage_model_and_effort("reels_design_title_card", cfg) == ("claude-opus-5-5-medium", "")

    # Save & reload roundtrip
    with tempfile.TemporaryDirectory() as tmp:
        saved = save_agy_config(tmp, cfg)
        reloaded = load_agy_config(tmp)
        assert reloaded["stage_routing_enabled"] is False
        assert reloaded["stage_models"]["project_select_presets"] == "gemini-helium-medium"
        assert reloaded["stage_efforts"]["project_select_presets"] == "high"
        assert reloaded["light_model"] == ""
        assert reloaded["effort"] == "medium"
        assert saved["version"] == 11


def test_reconcile_model_and_effort_prevents_agy_cli_conflicts():
    # Step 13 quick_review_ai_audit exact bug case
    assert reconcile_model_and_effort("gemini-helium-high", "medium") == ("gemini-helium-medium", "")
    # Suffixed Claude/Carbon models remap & clamp xhigh/max -> high
    assert reconcile_model_and_effort("claude-opus-5-5-high", "medium") == ("claude-opus-5-5-medium", "")
    assert reconcile_model_and_effort("claude-opus-5-5-high", "xhigh") == ("claude-opus-5-5-high", "")
    assert reconcile_model_and_effort("claude-opus-5-5-high", "max") == ("claude-opus-5-5-high", "")
    assert reconcile_model_and_effort("gemini-4-carbon-medium", "xhigh") == ("gemini-4-carbon-high", "")
    # Neon/Helium support xhigh/max -> xhigh
    assert reconcile_model_and_effort("gemini-4-neon-high", "xhigh") == ("gemini-4-neon-xhigh", "")
    assert reconcile_model_and_effort("gemini-4-neon-high", "max") == ("gemini-4-neon-xhigh", "")
    # Orchestrator rejects --effort entirely
    assert reconcile_model_and_effort("gemini-pro-orchestrator-neon", "medium") == ("gemini-pro-orchestrator-neon", "")
    assert reconcile_model_and_effort("gemini-pro-orchestrator", "high") == ("gemini-pro-orchestrator", "")
    # Helium floor stays at medium even when effort is low/none
    assert reconcile_model_and_effort("gemini-helium-high", "low") == ("gemini-helium-medium", "")
    assert reconcile_model_and_effort("gemini-helium-high", "none") == ("gemini-helium-medium", "")
    # Base model without suffix keeps --effort (with Helium floor)
    assert reconcile_model_and_effort("gemini-helium", "medium") == ("gemini-helium", "medium")
    assert reconcile_model_and_effort("gemini-helium", "low") == ("gemini-helium", "medium")
    # Empty model passes effort through
    assert reconcile_model_and_effort("", "medium") == ("", "medium")
    # Disabled routing still reconciles main model + global effort
    cfg = normalize_agy_config({
        "model": "gemini-helium-high",
        "effort": "medium",
        "stage_routing_enabled": False,
    })
    assert resolve_stage_model_and_effort("quick_review_ai_audit", cfg) == ("gemini-helium-medium", "")


def test_agy_config_dialog_routing_tab_headless_smoke():
    _app()
    from views.agy_config_dialog import AgyConfigDialog

    class _FakeRunner:
        def __init__(self, cfg):
            self._cfg = dict(cfg)
            self.data_dir = ""
            self.job_updated = MagicMock()
            self.job_log = MagicMock()
            self.queue_changed = MagicMock()

        def get_config(self):
            return normalize_agy_config(self._cfg)

        def update_config(self, new_cfg):
            merged = normalize_agy_config(self._cfg)
            merged.update(new_cfg)
            self._cfg = normalize_agy_config(merged)
            return dict(self._cfg)

        def list_jobs(self):
            return []

        def get_counts(self):
            return (0, 0)

        def max_concurrency(self):
            return int(self._cfg.get("max_concurrency", 1))

    runner = _FakeRunner({"model": "claude-sonnet-5-5-high", "light_model": DEFAULT_LIGHT_MODEL})
    dlg = AgyConfigDialog(runner, initial_tab=3)
    try:
        assert dlg.tabs.count() == 4
        assert dlg.tabs.currentIndex() == 3
        assert dlg.tbl_stage_routing.rowCount() == 19

        # Populate live models: banned Hydrogen & Helium-Low must be filtered out
        dlg._populate_models_combo([
            {"id": "claude-sonnet-5-5-high", "label": "Claude Sonnet 5.5 (High)"},
            {"id": "gemini-4-hydrogen-low", "label": "Gemini Hydrogen (Low)"},
            {"id": "gemini-4-hydrogen-high", "label": "Gemini Hydrogen (High)"},
            {"id": "gemini-helium-low", "label": "Gemini Helium (Low)"},
            {"id": "gemini-helium-medium", "label": "Gemini Helium (Medium)"},
            {"id": "gemini-helium-high", "label": "Gemini Helium (High)"},
        ])
        cached_ids = [m["id"] for m in dlg._cached_models]
        assert "gemini-4-hydrogen-low" not in cached_ids
        assert "gemini-4-hydrogen-high" not in cached_ids
        assert "gemini-helium-low" not in cached_ids
        assert "gemini-helium-medium" in cached_ids
        assert dlg._collect_config_from_ui()["model"] == "claude-sonnet-5-5-high"
        assert dlg._collect_config_from_ui()["light_model"] == DEFAULT_LIGHT_MODEL

        # Switch all to follow main, save, verify
        dlg._apply_all_follow_main()
        c_main = dlg._collect_config_from_ui()
        assert all(v == MODEL_TOKEN_MAIN for v in c_main["stage_models"].values())
        assert all(v == "" for v in c_main["stage_efforts"].values())

        # Restore recommended preset & override one stage
        dlg._apply_recommended_routing()
        dlg._stage_model_combos["project_select_presets"].setCurrentText("gemini-helium-high")
        dlg._save_settings()
        saved = runner.get_config()
        assert saved["stage_routing_enabled"] is True
        assert saved["stage_models"]["project_select_presets"] == "gemini-helium-high"
        assert saved["stage_models"]["reels_design_title_card"] == MODEL_TOKEN_LIGHT
        assert saved["stage_efforts"]["analyze_and_assets"] == "high"
        assert saved["stage_efforts"]["reels_design_title_card"] == "medium"
        assert saved["stage_models"]["plan_story_videos"] == MODEL_TOKEN_MAIN
    finally:
        dlg.close()


_QUOTA_POSITIVES = [
    # 简体中文 (含用户截图精确文案)
    "您在 Vids 中生成视频的次数已达到限额。",
    "视频生成次数已达到上限",
    "当前账号生成视频额度已用完",
    # 繁體中文
    "您在 Vids 中產生影片的次數已達上限。",
    "您在 Vids 中生成影片的次數已達上限。",
    "影片生成次數已達限額",
    # English
    "You've reached your limit for generating videos in Vids.",
    "You reached the video generation limit.",
    "Quota exceeded for video generation.",
    "No more video generations remaining.",
    # 한국어 (Korean)
    "Vids에서 동영상 생성 한도에 도달했습니다.",
    "동영상 생성 횟수 한도에 도달했습니다.",
    "할당량을 초과했습니다.",
    # 日本語 / Español / Português
    "動画生成の上限に達しました。",
    "Has alcanzado el límite de generación.",
    "Você atingiu o limite de geração.",
]

_QUOTA_NEGATIVES = [
    "违反政策无法生成视频",
    "Something went wrong. Please try again.",
    "Failed to upload image preview.",
    "影片內容不符合安全政策，無法產生。",
    "동영상 정책 위반으로 생성할 수 없습니다.",
    "Google Vids 正在生成视频 (12s)...",
]


@pytest.mark.parametrize("text", _QUOTA_POSITIVES)
def test_vids_quota_python_positives(text):
    assert is_vids_quota_exhausted_text(text) is True, f"Expected quota match for: {text}"


@pytest.mark.parametrize("text", _QUOTA_NEGATIVES)
def test_vids_quota_python_negatives(text):
    assert is_vids_quota_exhausted_text(text) is False, f"Unexpected quota match for: {text}"


def test_vids_quota_js_extension_matches_all_languages():
    ui_js = Path("extension/injects/ui.js").read_text(encoding="utf-8")
    m = re.search(r"(const VIDS_QUOTA_EXHAUSTED_RE = new RegExp\([\s\S]*?function isVidsQuotaExhaustedMessage\(text\) \{[\s\S]*?\n  \})", ui_js)
    assert m is not None, "Could not locate VIDS_QUOTA_EXHAUSTED_RE in extension/injects/ui.js"
    js_snippet = m.group(1) + "\n" + f"""
const pos = {json.dumps(_QUOTA_POSITIVES, ensure_ascii=False)};
const neg = {json.dumps(_QUOTA_NEGATIVES, ensure_ascii=False)};
const badPos = pos.filter(s => !isVidsQuotaExhaustedMessage(s));
const badNeg = neg.filter(s => isVidsQuotaExhaustedMessage(s));
if (badPos.length || badNeg.length) {{
  console.error(JSON.stringify({{ badPos, badNeg }}));
  process.exit(1);
}}
console.log('JS_VIDS_QUOTA_OK');
"""
    res = subprocess.run(["node", "-e", js_snippet], capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, f"JS check failed: stdout={res.stdout} stderr={res.stderr}"
    assert "JS_VIDS_QUOTA_OK" in res.stdout


def test_hosted_vids_quota_marks_exhausted_releases_segments_and_swaps():
    # Lightweight fake host instance reusing the real _handle_vids_hosted_batch_finished method
    class _FakeBM:
        def __init__(self):
            self.marked = []

        def mark_vids_monthly_exhausted(self, rec, *, reason=""):
            self.marked.append((rec, reason))

    class _FakeBMTab:
        def __init__(self):
            self.refreshed = 0

        def schedule_refresh(self):
            self.refreshed += 1

    fake_bm = _FakeBM()
    fake_bm_tab = _FakeBMTab()

    from types import SimpleNamespace
    w = SimpleNamespace()
    w._norm_proj_key = lambda pp: HostedModeWidget._norm_proj_key(pp)
    w._match_dp_for_seg = lambda a, b: HostedModeWidget._match_dp_for_seg(w, a, b)
    w._invalidate_rolling_batches_cache = lambda: setattr(w, "_rolling_batches_cache", None)
    w._flow_rolling_mode = True
    w._flow_rolling_done_segs = set()
    w._flow_rolling_quarantined_segs = set()
    w._flow_rolling_seg_fails = {}
    w._flow_rolling_seg_fail_reasons = {}
    w._rolling_batches_cache = ("cached",)
    w._vids_dispatched_seg_keys = {
        (os.path.normcase(str(Path("projA").resolve())), 0),
        (os.path.normcase(str(Path("projA").resolve())), 1),
        (os.path.normcase(str(Path("projB").resolve())), 0),
    }
    w.logs = []
    w.retired = []
    w.rechecks = 0
    w._clear_rolling_run_watchdog = lambda cid: None
    w._get_bm_model = lambda: fake_bm
    w._get_bm_tab = lambda: fake_bm_tab
    w._build_vids_bm_record = lambda cid: {"client_id": cid, "profile_id": "p_vids_1", "email": "v1@gmail.com"}
    w._record_success = lambda b, dp: b["done_paths"].add(dp)
    w._log = lambda txt: w.logs.append(txt)
    w._schedule_refresh = lambda: None
    w._update_rolling_task_status_ui = lambda: None
    w._retire_flow_rolling_client = lambda cid, **kw: w.retired.append((cid, kw))
    w._recheck_rolling_slots_soon = lambda: setattr(w, "rechecks", w.rechecks + 1)

    b1 = {
        "id": "projA#VR1",
        "short": "Vids-A(2个)",
        "project_path": "projA",
        "cid": "FC-V1",
        "engine": "vids",
        "tasks": [
            {"download_path": "Flow/A/01.mp4", "_project_path": "projA", "_seg_idx": 0},
            {"download_path": "Flow/A/02.mp4", "_project_path": "projA", "_seg_idx": 1},
        ],
        "seg_indices": [0, 1],
        "done_paths": set(),
        "fail_msgs": {},
        "run_state": "生成中",
        "ok": 0,
        "fail": 0,
    }
    b2 = {
        "id": "projB#VR2",
        "short": "Vids-B(1个)",
        "project_path": "projB",
        "cid": "FC-V1",
        "engine": "vids",
        "tasks": [
            {"download_path": "Flow/B/01.mp4", "_project_path": "projB", "_seg_idx": 0},
        ],
        "seg_indices": [0],
        "done_paths": set(),
        "fail_msgs": {},
        "run_state": "未开始",
        "ok": 0,
        "fail": 0,
    }
    w.batches = [b1, b2]
    w.plan = {"FC-V1": {"cid": "FC-V1", "batch_ids": ["projA#VR1", "projB#VR2"]}}

    msg = {
        "batch_id": "projA#VR1",
        "client_id": "FC-V1",
        "platform": "vids",
        "quota_exhausted": True,
        "error_code": "VIDS_QUOTA_EXHAUSTED",
        "quota_reason": "您在 Vids 中生成视频的次数已达到限额。",
        "results": [
            {"download_path": "Flow/A/01.mp4", "status": "success"},
            {"download_path": "Flow/A/02.mp4", "status": "failed", "message": "[VIDS_QUOTA_EXHAUSTED] 您在 Vids 中生成视频的次数已达到限额。"},
        ],
    }

    HostedModeWidget._handle_vids_hosted_batch_finished(w, b1, msg)

    assert len(fake_bm.marked) == 1
    assert "您在 Vids 中生成视频的次数已达到限额" in fake_bm.marked[0][1]
    assert fake_bm_tab.refreshed == 1
    assert w.plan["FC-V1"]["_vids_marked_exhausted"] is True
    assert b1["run_state"] == "额度耗尽(已停发)"
    assert b2["run_state"] == "额度耗尽(待换号)"
    # Uncompleted segments A#1 and B#0 released back (NOT quarantined), while A#0 stays done
    norm_a = os.path.normcase(str(Path("projA").resolve()))
    norm_b = os.path.normcase(str(Path("projB").resolve()))
    assert (norm_a, 1) not in w._vids_dispatched_seg_keys
    assert (norm_b, 0) not in w._vids_dispatched_seg_keys
    assert (norm_a, 0) in w._vids_dispatched_seg_keys
    assert len(w._flow_rolling_quarantined_segs) == 0
    assert w._rolling_batches_cache is None
    assert len(w.retired) == 1 and w.retired[0][0] == "FC-V1" and w.retired[0][1]["close_browser"] is True
    assert w.rechecks == 1
