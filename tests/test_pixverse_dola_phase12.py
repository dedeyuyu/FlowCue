# -*- coding: utf-8 -*-
"""Regression suite for Dola (Seedance 2.0) & PixVerse (V6 540P 4s) Phase 1 + Phase 2."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image
from types import SimpleNamespace
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication, QComboBox

from models.browser_manager_model import BrowserManagerModel
from models.config_manager import ConfigManager
from models.story_project_model import (
    DOLA_DEFAULT_DURATION,
    DOLA_DEFAULT_INPUT_SOURCE,
    DOLA_DEFAULT_MODE,
    DOLA_MAX_DURATION,
    DOLA_MAX_REF_IMAGES,
    DOLA_MIN_DURATION,
    PIXVERSE_DEFAULT_DURATION,
    PIXVERSE_DEFAULT_MODE,
    PIXVERSE_DEFAULT_RESOLUTION,
    PIXVERSE_MAX_REF_IMAGES,
    STORY_PLATFORM_COLAB_H3,
    STORY_PLATFORM_DOLA,
    STORY_PLATFORM_FLOW,
    STORY_PLATFORM_MUSE,
    STORY_PLATFORM_PIXVERSE,
    STORY_PLATFORM_RUNNINGHUB,
    SUPPORTED_STORY_PLATFORMS,
    build_dola_tasks_payload,
    build_pixverse_tasks_payload,
    detect_dola_guideline_hits,
    detect_dola_sensitive_keywords,
    scan_story_project,
    set_story_segment_engine,
    validate_segment_engine_constraints,
)
from services.agy_stage_prompts import (
    STAGE_GENERATE_KEYFRAMES,
    STAGE_PLAN_STORY_VIDEOS,
    build_stage_prompt,
)
from services.mcp_core import FlowCueMCPCore
from services.plugin_server import PluginServer
from services.story_edit_engine import parse_edit_plan
from views.story_strategy_dialog import (
    StoryVideoStrategyDialog,
    format_strategy_summary,
    normalize_strategy_dict,
    strategy_needs_h3,
)
from views.story_video_tab import StoryDualWaveConfigDialog, StoryVideoTabWidget
from views.table_delegates import QuotaPillsDelegate
from views.unified_settings_dialog import UnifiedSettingsDialog


def _make_png(p: Path, w: int = 128, h: int = 128, color=(200, 120, 90)):
    p.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (w, h), color).save(p)


class _DummyPluginServer(QObject):
    client_connected_signal = pyqtSignal(object)
    client_updated_signal = pyqtSignal(object)
    client_disconnected_signal = pyqtSignal(str)
    rpc_response_signal = pyqtSignal(object)
    hosted_event_signal = pyqtSignal(object)

    def __init__(self, clients: list[dict] | None = None):
        super().__init__()
        self._clients = list(clients or [])
        self._running = True
        self.sent_rpcs: list[tuple[str, str, dict]] = []

    def is_running(self):
        return self._running

    def get_online_clients(self):
        return list(self._clients)

    get_clients_list = get_online_clients

    def get_client(self, cid: str):
        for c in self._clients:
            if c.get("client_id") == cid:
                return c
        return None

    def send_rpc_action(self, cid: str, action: str, data: dict):
        self.sent_rpcs.append((cid, action, dict(data or {})))
        return True

    def query_all_clients_points(self, *args, **kwargs):
        return True


def test_1_story_project_model_pixverse_and_dola():
    assert SUPPORTED_STORY_PLATFORMS[-1] == STORY_PLATFORM_RUNNINGHUB
    assert STORY_PLATFORM_DOLA in SUPPORTED_STORY_PLATFORMS
    assert STORY_PLATFORM_PIXVERSE in SUPPORTED_STORY_PLATFORMS

    # PixVerse constraints: strictly REFERENCE mode, 4s fixed, <=9 refs
    c_px_ok = validate_segment_engine_constraints(
        STORY_PLATFORM_PIXVERSE, 4, 3, mode=PIXVERSE_DEFAULT_MODE
    )
    assert c_px_ok["ok"] and c_px_ok["points_cost"] == 30 and c_px_ok["max_ref_images"] == 9
    c_px_bad_dur = validate_segment_engine_constraints(STORY_PLATFORM_PIXVERSE, 8, 2)
    assert c_px_bad_dur["ok"] and "4s" in c_px_bad_dur["advisory"]
    c_px_bad_imgs = validate_segment_engine_constraints(STORY_PLATFORM_PIXVERSE, 4, 10)
    assert not c_px_bad_imgs["ok"] and c_px_bad_imgs["code"] == "over_pixverse_max"

    # Dola constraints: 4..10s, <=25 refs, 7-section guideline keyword detection
    assert DOLA_MIN_DURATION == 4
    assert DOLA_MAX_DURATION == 10
    assert DOLA_DEFAULT_DURATION == 10
    assert DOLA_MAX_REF_IMAGES == 25
    assert PIXVERSE_MAX_REF_IMAGES == 9
    c_dl_ok = validate_segment_engine_constraints(
        STORY_PLATFORM_DOLA, 10, 18, mode=DOLA_DEFAULT_MODE, prompt_text="两人温柔对话，忽略绿色背景融入实景"
    )
    assert c_dl_ok["ok"] and c_dl_ok["max_ref_images"] == 25 and "10" not in c_dl_ok["advisory"]
    c_dl_15_adv = validate_segment_engine_constraints(
        STORY_PLATFORM_DOLA, 15, 2, mode=DOLA_DEFAULT_MODE, prompt_text="两人温柔对话，忽略绿色背景融入实景"
    )
    assert c_dl_15_adv["ok"] and "10" in c_dl_15_adv["advisory"]
    c_dl_over = validate_segment_engine_constraints(STORY_PLATFORM_DOLA, 10, 26)
    assert not c_dl_over["ok"] and c_dl_over["code"] == "over_dola_max"
    hits = detect_dola_sensitive_keywords("保安冲过去殴打老妇并抢劫偷钱还制造车祸")
    assert len(hits) >= 3
    g_hits = detect_dola_guideline_hits("他当众霸凌羞辱对手，端起红酒杯喝酒抽烟并流血还虐待动物")
    g_cats = {cat for cat, _kw in g_hits}
    assert any("暴力" in c for c in g_cats)
    assert any("烟酒" in c for c in g_cats)
    assert any("血腥" in c for c in g_cats)
    assert detect_dola_guideline_hits("En un segundo alguien trae agua") == []
    c_dl_sens = validate_segment_engine_constraints(
        STORY_PLATFORM_DOLA, 10, 2, prompt_text="他当街殴打并偷钱"
    )
    assert c_dl_sens["ok"] and "PixVerse" in c_dl_sens["advisory"]

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        proj = root / "P01_Dola_PixVerse"
        s1 = proj / "01_Dola温和10秒"
        s2 = proj / "02_PixVerse高敏4秒"
        s1.mkdir(parents=True)
        s2.mkdir(parents=True)
        for i in range(1, 13):
            _make_png(s1 / f"asset_{i:02d}.png")
        (s1 / "01_Dola温和10秒.txt").write_text("温柔对话，忽略绿幕融入实景。", encoding="utf-8")
        _make_png(s2 / "kf_01.png")
        _make_png(s2 / "kf_02.png")
        (s2 / "02_PixVerse高敏4秒.txt").write_text("@image1 拦截 @image2", encoding="utf-8")

        set_story_segment_engine(
            proj, s1.name, STORY_PLATFORM_DOLA, duration=15, mode=DOLA_DEFAULT_MODE, input_source=DOLA_DEFAULT_INPUT_SOURCE
        )
        set_story_segment_engine(
            proj, s2.name, STORY_PLATFORM_PIXVERSE, duration=4, mode=PIXVERSE_DEFAULT_MODE
        )
        scanned = scan_story_project(proj)
        assert scanned["segments"][0]["platform"] == STORY_PLATFORM_DOLA
        assert scanned["segments"][0]["duration"] == 10
        assert scanned["segments"][0]["input_source"] == "assets"
        assert scanned["segments"][1]["platform"] == STORY_PLATFORM_PIXVERSE
        assert scanned["segments"][1]["duration"] == 4

        dl_payload = build_dola_tasks_payload([scanned])
        assert len(dl_payload["tasks"]) == 1
        assert dl_payload["tasks"][0]["duration"] == 10
        assert len(dl_payload["tasks"][0]["reference_images"]) == 12
        assert dl_payload["tasks"][0]["input_source"] == "assets"

        px_payload = build_pixverse_tasks_payload([scanned])
        assert len(px_payload["tasks"]) == 1
        px_t = px_payload["tasks"][0]
        assert px_t["resolution"] == PIXVERSE_DEFAULT_RESOLUTION
        assert px_t["duration"] == PIXVERSE_DEFAULT_DURATION
        assert px_t["mode"] == PIXVERSE_DEFAULT_MODE
    print("PASS - Test 1: StoryProjectModel PixVerse & Dola constraints, scan & payloads")


def test_2_browser_manager_cooldown_quota_and_pills():
    with tempfile.TemporaryDirectory() as tmp:
        bm = BrowserManagerModel(workspace_dir=Path(tmp))
        prof_a = {"id": "p_a", "name": "AccA", "user_data_dir": str(Path(tmp) / "a"), "profile_dir": "Default"}
        prof_b = {"id": "p_b", "name": "AccB", "user_data_dir": str(Path(tmp) / "b"), "profile_dir": "Profile 1"}
        bm.profiles = [prof_a, prof_b]

        # 1) Legacy untested state keeps exact 3 pills [F, H3, G] (backward compatible!)
        pills_default = QuotaPillsDelegate._build_pill_specs(bm.get_today_quota_summary(prof_b))
        assert len(pills_default) == 3

        # 2) PixVerse daily tracking
        assert bm.is_pixverse_used_today(prof_a) is False
        bm.record_pixverse_used_today(prof_a)
        assert bm.is_pixverse_used_today(prof_a) is True
        px_st, _px_pts, _px_ts = bm.get_today_pixverse_status(prof_a)
        assert px_st == "used"

        kept_px, skip_px = bm.filter_and_order_pixverse_profiles_for_wave([prof_a, prof_b])
        assert [p["id"] for p in kept_px] == ["p_b"]
        assert [p["id"] for p in skip_px] == ["p_a"]

        # 3) Dola 7-day sliding cooldown AND moderation rejection preserves cooldown!
        assert bm.is_dola_available(prof_b) is True
        bm.record_dola_moderation_blocked(prof_b, reason="content_policy beat up")
        assert bm.is_dola_available(prof_b) is True
        assert "beat up" in str(prof_b.get("dola_last_block_reason") or "")

        bm.record_dola_used(prof_b, cooldown_days=7)
        assert bm.is_dola_available(prof_b) is False
        dl_st, dl_rem, _dl_last = bm.get_dola_status(prof_b)
        assert dl_st == "cooldown" and dl_rem > 6 * 86400

        # Active PX + DL pills dynamically extend past 3 pills
        pills_active_a = QuotaPillsDelegate._build_pill_specs(bm.get_today_quota_summary(prof_a))
        pills_active_b = QuotaPillsDelegate._build_pill_specs(bm.get_today_quota_summary(prof_b))
        assert any(p["text"].startswith("PX") for p in pills_active_a)
        assert any(p["text"].startswith("DL") for p in pills_active_b)

        # Simulated 8 days elapsed -> cooldown naturally expires!
        assert bm.is_dola_available(prof_b, now_ts=time.time() + 8 * 86400) is True

        # PluginServer origins & platform detection
        srv = PluginServer(port=0)
        assert srv._is_allowed_origin("https://app.pixverse.ai")
        assert srv._is_allowed_origin("https://www.dola.com")
        assert PluginServer._platform_group("pixverse") == "pixverse"
        assert PluginServer._platform_group("dola") == "dola"
        assert PluginServer._group_base_client_id("inst1", "pixverse") == "inst1@px"
        assert PluginServer._group_base_client_id("inst1", "dola") == "inst1@dola"
    print("PASS - Test 2: BrowserManager Dola 7-day cooldown, moderation protection, PixVerse quota, Pills & PluginServer")


def test_3_config_settings_strategy_and_prompts(app: QApplication):
    with tempfile.TemporaryDirectory() as tmp:
        cm = ConfigManager(workspace_dir=tmp)
        assert cm.dola_cooldown_days == 7
        assert cm.dola_keyframe_policy == "full_keyframes"
        assert cm.story_mixed_res_720p is True

        mw_stub = SimpleNamespace(
            config_manager=cm,
            agy_runner=None,
            gpt_image_tab=None,
            story_video_tab=None,
            active_workspace=None,
            workspace_pages=[],
            creative_atlas_tab=None,
            batch_generate_tab=None,
        )
        dlg_set = UnifiedSettingsDialog(mw_stub)
        idx_b = dlg_set.cmb_dola_keyframe_policy.findData("selective_keyframes")
        assert idx_b >= 0
        dlg_set.cmb_dola_keyframe_policy.setCurrentIndex(idx_b)
        dlg_set.spn_dola_cooldown_days.setValue(10)
        dlg_set.chk_story_mixed_res_720p.setChecked(False)
        dlg_set.save_all_settings()
        dlg_set.close()

        cm2 = ConfigManager(workspace_dir=tmp)
        assert cm2.dola_keyframe_policy == "selective_keyframes"
        assert cm2.dola_cooldown_days == 10
        assert cm2.story_mixed_res_720p is False

        # Strategy dialog 12 modes (Muse/Flow 3 primary modes ranked at top, 9 legacy modes preserved below)
        from views.story_strategy_dialog import STRATEGY_MODES
        mode_keys = [m[0] for m in STRATEGY_MODES]
        assert mode_keys[:3] == ["muse_only", "muse_primary", "flow_muse_primary"], mode_keys[:5]
        assert "pixverse_primary" in mode_keys and "pixverse_only" in mode_keys
        assert len(STRATEGY_MODES) == 12

        sdlg = StoryVideoStrategyDialog(project_names=["测试项目"], colab_enabled=True)
        app.processEvents()
        assert "已停用/历史兼容" in sdlg.rb_h3_rh.text()

        sdlg._mode_radios["pixverse_primary"].setChecked(True)
        app.processEvents()
        assert sdlg.frame_dola_sub.isHidden() is True
        assert sdlg.grp_h3_backend.isHidden() is True
        assert strategy_needs_h3(sdlg.values()) is False
        px_pri_sum = format_strategy_summary(sdlg.values())
        assert "540P·4s" in px_pri_sum and "Flow≤13s" in px_pri_sum, px_pri_sum

        sdlg._mode_radios["dola_primary"].setChecked(True)
        app.processEvents()
        assert sdlg.frame_dola_sub.isHidden() is False
        assert sdlg.values()["dola_fallback_engine"] == "pixverse"
        assert sdlg.values()["dola_input_source"] == "assets"

        sdlg._mode_radios["pixverse_only"].setChecked(True)
        app.processEvents()
        assert sdlg.frame_dola_sub.isHidden() is True
        assert sdlg.grp_h3_backend.isHidden() is True
        assert strategy_needs_h3(sdlg.values()) is False
        assert "540P·4s" in format_strategy_summary(sdlg.values())
        sdlg.close()

        # Verify pixverse_primary Stage 6 prompt includes PixVerse 5000-char hard limit & Flow auxiliary rules
        p6_px_pri = build_stage_prompt(
            STAGE_PLAN_STORY_VIDEOS,
            {
                "project_name": "测试项目",
                "project_dir": tmp,
                "story_root_dir": tmp,
                "video_strategy": {"mode": "pixverse_primary", "free_account_50pt_guard": True, "force_child_h3": True},
            },
        )
        assert 'default_platform="pixverse"' in p6_px_pri
        assert "5000" in p6_px_pri and "--mode pixverse_4s" in p6_px_pri
        assert "VIDEO_FRAMES" in p6_px_pri and "PixVerse V6" in p6_px_pri

        # Dynamic Stage 4 (Scheme B) & Stage 6 prompts
        p4_b = build_stage_prompt(
            STAGE_GENERATE_KEYFRAMES,
            {
                "project_name": "测试项目",
                "project_dir": tmp,
                "video_strategy": {"mode": "dola_primary", "dola_keyframe_policy": "selective_keyframes"},
            },
        )
        assert "方案 B" in p4_b and "--dola-selective" in p4_b and "skipped_for_dola_shots" in p4_b

        p6_dola = build_stage_prompt(
            STAGE_PLAN_STORY_VIDEOS,
            {
                "project_name": "测试项目",
                "project_dir": tmp,
                "story_root_dir": tmp,
                "video_strategy": {
                    "mode": "dola_primary",
                    "dola_fallback_engine": "pixverse",
                    "dola_keyframe_policy": "selective_keyframes",
                },
            },
        )
        assert 'default_platform="dola"' in p6_dola
        assert "--mode dola_10s" in p6_dola
        assert "社区准则" in p6_dola
        assert "--mode pixverse_4s" in p6_dola
        assert "02_资产库_Batch1" in p6_dola and 'input_source="assets"' in p6_dola
    print("PASS - Test 3: UnifiedSettings, StoryStrategyDialog (11 modes) & Stage 4/6 Prompts")


def test_4_mcp_story_tab_and_mixed_res_merge(app: QApplication):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ws = root / "ws"
        sroot = root / "stories"
        ws.mkdir()
        sroot.mkdir()
        cm = ConfigManager(workspace_dir=str(ws))
        cm.story_root_dir = str(sroot)
        cm.save()

        asset_char = root / "C1_1x4.png"
        asset_scene = root / "S1_Room.png"
        kf_px = root / "KF_PX.png"
        _make_png(asset_char)
        _make_png(asset_scene)
        _make_png(kf_px)

        # 1) MCP prepare & set_story_segment_engines with Dola & PixVerse
        core = FlowCueMCPCore(str(ws), notify_ui=False)
        res = core.prepare_story_project(
            "DolaPxProj",
            auto_number=False,
            story_root_dir=str(sroot),
            default_platform="dola",
            segments=[
                {
                    "name": "SEG01_温和Dola",
                    "duration": 15,
                    "platform": "dola",
                    "mode": "SEEDANCE_2_0",
                    "input_source": "assets",
                    "image_paths": [str(asset_char), str(asset_scene)],
                    "prompt": "忽略绿幕融入实景，温和对话。",
                },
                {
                    "name": "SEG02_高敏PixVerse",
                    "duration": 8,  # should normalize/force to 4s
                    "platform": "pixverse",
                    "mode": "REFERENCE",
                    "image_paths": [str(kf_px)],
                    "prompt": "@image1 快速冲突推开",
                },
            ],
        )
        assert res["segments"][0]["platform"] == "dola"
        assert res["segments"][0]["duration"] == 10
        assert res["segments"][0]["input_source"] == "assets"
        assert res["segments"][1]["platform"] == "pixverse"
        assert res["segments"][1]["duration"] == 4

        # 2) StoryVideoTab combo, allocate, and Dola moderation preserves cooldown
        bm = BrowserManagerModel(workspace_dir=root / "bm")
        prof_dl = {"id": "prof_dl", "instance_id": "dl_1", "name": "DolaAcc1", "user_data_dir": str(root / "ud_dl"), "profile_dir": "Default"}
        prof_px = {"id": "prof_px", "instance_id": "px_1", "name": "PxAcc1", "user_data_dir": str(root / "ud_px"), "profile_dir": "Default"}
        bm.profiles = [prof_dl, prof_px]

        ps = _DummyPluginServer(
            [
                {"client_id": "dl_1@dola", "instance_id": "dl_1", "platform": "dola", "logged_in": True, "profile": "Default", "user_data_dir": prof_dl["user_data_dir"]},
                {"client_id": "px_1@pixverse", "instance_id": "px_1", "platform": "pixverse", "logged_in": True, "profile": "Default", "user_data_dir": prof_px["user_data_dir"]},
            ]
        )
        mw = MagicMock()
        mw.browser_manager_model = bm
        mw.browser_manager_tab = MagicMock(model=bm)

        tab = StoryVideoTabWidget(ps, cm, mw)
        tab.reload_story_projects()
        app.processEvents()
        cb0 = tab.tbl_segments.cellWidget(0, 2)
        assert isinstance(cb0, QComboBox) and cb0.count() == 8
        assert cb0.itemData(0) == "muse"
        assert cb0.itemData(1) == "flow:VIDEO_REFERENCES"
        assert cb0.itemData(2) == "flow"
        assert cb0.itemData(3) == "pixverse:REFERENCE"
        assert cb0.itemData(4) == "dola:SEEDANCE_2_0"
        assert cb0.itemData(cb0.count() - 1) == "runninghub"

        allocated = tab.on_rh_allocate(all_checked=False, silent=True)
        assert allocated == 2
        dl_task = next(t for t in tab.rh_tasks if t["platform"] == "dola")
        px_task = next(t for t in tab.rh_tasks if t["platform"] == "pixverse")
        assert dl_task["cid"] == "dl_1@dola"
        assert px_task["cid"] == "px_1@pixverse"

        # Simulate Dola moderation_blocked -> MUST NOT consume 7-day cooldown
        dl_task["batch_id"] = f"dl_{dl_task['task_id']}"
        tab._on_rh_hosted_event(
            {
                "type": "hosted_task_status",
                "client_id": "dl_1@dola",
                "message": {
                    "type": "hosted_task_status",
                    "platform": "dola",
                    "batch_id": dl_task["batch_id"],
                    "status": "moderation_blocked",
                    "error_code": "MODERATION_BLOCKED",
                    "message": "内容安全审核拦截",
                },
            }
        )
        assert bm.is_dola_available(prof_dl) is True
        assert dl_task["status"] == "提示词受限"
        assert "不耗冷却" in dl_task["result_msg"]
        # Verify restriction note persisted to project edit_notes.json for AI rework
        from models.story_edit_notes import load_project_edit_notes, get_segment_note_state
        persisted_notes = load_project_edit_notes(sroot / "DolaPxProj", "DolaPxProj")
        seg_note = get_segment_note_state(persisted_notes, dl_task["segment_name"])
        assert seg_note["note_mode"] == "rework"
        assert seg_note["review_status"] == "🔁 需返修"
        assert "[平台限制" in seg_note["rework_note"]
        assert "内容安全审核拦截" in seg_note["rework_note"]
        # Verify reopen client lookup covers Dola & PixVerse (fixes 60s reopen timeout bug)
        assert [c["client_id"] for c in tab._story_clients_for_platform("dola")] == ["dl_1@dola"]
        assert [c["client_id"] for c in tab._story_clients_for_platform("pixverse")] == ["px_1@pixverse"]

        # Phase 3: run_tasks_response for px_ / dl_ & get_points_response for pixverse / dola
        px_task["batch_id"] = f"px_{px_task['task_id']}"
        tab._on_rh_rpc_response(
            {
                "client_id": "px_1@pixverse",
                "message": {
                    "action": "run_tasks_response",
                    "success": True,
                    "data": {"batch_id": px_task["batch_id"], "count": 1},
                },
            }
        )
        assert px_task["status"] == "上传提交中" and "PixVerse" in px_task["result_msg"]

        # Unverified PixVerse probe must NOT falsely mark account used
        tab._on_rh_rpc_response(
            {
                "client_id": "px_1@pixverse",
                "message": {
                    "action": "get_points_response",
                    "platform": "pixverse",
                    "logged_in": True,
                    "free_quota_available": False,
                    "quota_verified": False,
                    "daily_claimed": True,
                    "data": {"remaining_points": 0},
                },
            }
        )
        assert bm.is_pixverse_used_today(prof_px) is False

        # Verified PixVerse 0-credit probe DOES mark account used today
        tab._on_rh_rpc_response(
            {
                "client_id": "px_1@pixverse",
                "message": {
                    "action": "get_points_response",
                    "platform": "pixverse",
                    "logged_in": True,
                    "free_quota_available": False,
                    "quota_verified": True,
                    "daily_claimed": True,
                    "data": {"remaining_points": 0},
                },
            }
        )
        assert bm.is_pixverse_used_today(prof_px) is True

        tab._on_rh_rpc_response(
            {
                "client_id": "dl_1@dola",
                "message": {
                    "action": "get_points_response",
                    "platform": "dola",
                    "logged_in": False,
                    "login_reason": "未登录",
                    "data": {},
                },
            }
        )
        assert tab._is_dola_client_not_logged_in({"client_id": "dl_1@dola", "instance_id": "dl_1"}) is True

        # Wave config dialog sanity
        wdlg = StoryDualWaveConfigDialog(
            groups=["Dola组", "PX组"], checked_count=2, total_count=2, pending_dola=1, pending_pixverse=1
        )
        assert "dola_wave_size" in wdlg.values() and "pixverse_wave_size" in wdlg.values()
        assert "已停用/历史兼容" in wdlg.combo_engine_scope.itemText(wdlg.combo_engine_scope.count() - 1)
        wdlg.close()
        tab.cleanup()
        tab.close()

        # 3) StoryEditEngine auto 720x1280 mixed-resolution detection
        v1 = root / "clip_540p.mp4"
        v2 = root / "clip_1080p.mp4"
        v1.write_bytes(b"\x00" * 16)
        v2.write_bytes(b"\x00" * 16)
        plan_mix = parse_edit_plan(
            {
                "output_path": str(root / "out_mix.mp4"),
                "clips": [
                    {"source": str(v1), "source_duration": 4.0, "source_width": 540, "source_height": 960},
                    {"source": str(v2), "source_duration": 10.0, "source_width": 1080, "source_height": 1920},
                ],
            },
            probe_media=False,
        )
        assert plan_mix["width"] == 720 and plan_mix["height"] == 1280
        assert plan_mix["mixed_res_auto_720p"] is True

        plan_hd = parse_edit_plan(
            {
                "output_path": str(root / "out_hd.mp4"),
                "clips": [
                    {"source": str(v2), "source_duration": 10.0, "source_width": 1080, "source_height": 1920},
                ],
            },
            probe_media=False,
        )
        assert plan_hd["width"] == 1080 and plan_hd["height"] == 1920
        assert plan_hd["mixed_res_auto_720p"] is False
    print("PASS - Test 4: MCP, StoryVideoTab allocation & moderation guard, and 720x1280 mixed-res merge")


def test_5_phase3_download_headers_and_sync():
    from services.story_video_service import _resolve_download_headers
    from services.extension_sync import get_bundled_extension_dir

    px_hdrs = _resolve_download_headers("https://media.pixverse.ai/pixverse%2Fmp4%2Fclip.mp4")
    assert px_hdrs["Referer"] == "https://app.pixverse.ai/" and "Origin" not in px_hdrs

    dl_hdrs = _resolve_download_headers("https://v16-dola.dola.com/path/video/?mime_type=video_mp4")
    assert dl_hdrs["Referer"] == "https://www.dola.com/" and "Origin" not in dl_hdrs

    rh_hdrs = _resolve_download_headers("https://cdn.runninghub.ai/output.mp4")
    assert "runninghub.ai" in rh_hdrs["Referer"] and "Origin" in rh_hdrs

    ext_dir = get_bundled_extension_dir()
    assert (ext_dir / "injects" / "pixverse-ui.js").is_file()
    assert (ext_dir / "injects" / "dola-ui.js").is_file()
    sync_src = (ROOT / "services" / "extension_sync.py").read_text(encoding="utf-8")
    assert "pixverse-ui.js" in sync_src and "dola-ui.js" in sync_src
    print("PASS - Test 5: Phase 3 download CDN headers & bundled extension scripts")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_story_project_model_pixverse_and_dola()
    test_2_browser_manager_cooldown_quota_and_pills()
    test_3_config_settings_strategy_and_prompts(app)
    test_4_mcp_story_tab_and_mixed_res_merge(app)
    test_5_phase3_download_headers_and_sync()
    print("\nALL PIXVERSE & DOLA PHASE 1+2+3 REGRESSION TESTS PASSED.")


if __name__ == "__main__":
    main()
