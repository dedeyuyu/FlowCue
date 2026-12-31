# -*- coding: utf-8 -*-
"""
Unit & Offscreen Qt Integration Tests for FlowCue v1.6.0 Dual-Engine Story Video:
  - Per-segment & project-wide engine switching (RunningHub H3 <-> Google Flow Omni 1.1 Flash)
  - Flow Ingredients image-count constraints (8s <= 5 images / 12 pts; 10s <= 7 images / 15 pts)
  - One-click 10s upgrade for Flow 6-7 image segments & Option-A dispatch blocking
  - Flow story point maximization allocator (50 pts -> 3x10s; 16 pts -> 1x10s)
  - Dual-platform hosted execution (upload_images -> run_tasks -> FlowCue_Story adoption)
  - Two-phase dual-platform wave scheduler (RH phase -> Flow phase with live points polling)
"""

import os
import sys
import json
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication, QComboBox
from PyQt6.QtCore import Qt, QObject, pyqtSignal

from models.config_manager import ConfigManager
from models.story_project_model import (
    STORY_PLATFORM_RUNNINGHUB,
    STORY_PLATFORM_FLOW,
    DEFAULT_FLOW_STORY_MODEL,
    DEFAULT_FLOW_STORY_MODE,
    validate_segment_engine_constraints,
    set_story_segment_engine,
    allocate_flow_story_tasks_by_points,
    build_single_segment_story_payload,
    build_runninghub_tasks_payload,
    scan_story_project,
)
from views.story_video_tab import StoryVideoTabWidget, StoryDualWaveConfigDialog


class FakePluginServer(QObject):
    client_connected_signal = pyqtSignal(object)
    client_updated_signal = pyqtSignal(object)
    client_disconnected_signal = pyqtSignal(str)
    rpc_response_signal = pyqtSignal(object)
    hosted_event_signal = pyqtSignal(object)

    def __init__(self, clients=None):
        super().__init__()
        self.clients = list(clients or [])
        self.rpc_calls = []
        self.queried_platforms = []

    def is_running(self):
        return True

    def get_online_clients(self, platform=None):
        if platform is None:
            return [dict(c) for c in self.clients]
        want = str(platform).strip().lower()
        return [dict(c) for c in self.clients if str(c.get("platform") or "flow").strip().lower() == want]

    get_clients_list = get_online_clients

    def get_client(self, cid):
        for c in self.clients:
            if c.get("client_id") == cid:
                return c
        return None

    def send_rpc_action(self, cid, action, params):
        self.rpc_calls.append({"cid": cid, "action": action, "params": params})
        return f"req_{len(self.rpc_calls)}"

    def query_all_clients_points(self, platform=None):
        self.queried_platforms.append(platform)
        return 1

    def locate_client(self, cid):
        return True, f"located {cid}"


class FakeBrowserManagerModel:
    def __init__(self):
        self.groups = ["RH组", "Flow组"]
        self.profiles = [
            {"id": "p_rh1", "name": "RH-01", "enabled": True, "groups": ["RH组"]},
            {"id": "p_fl1", "name": "FL-01", "enabled": True, "groups": ["Flow组"]},
        ]
        self.defaults = {"launch_stagger_sec": 0.1}

    def get_profile_groups(self, prof):
        return list(prof.get("groups") or ["默认分组"])


class FakeBrowserManagerTab:
    def __init__(self, model):
        self.model = model
        self._checked_ids = set()

    def get_profiles_for_wave(self, group_name="__ALL__", only_checked=False):
        if group_name in ("", "__ALL__", None):
            return list(self.model.profiles)
        return [p for p in self.model.profiles if group_name in (p.get("groups") or [])]


class FakeWaveScheduler:
    def __init__(self):
        self.started_calls = []
        self.notified_done = []
        self.stopped = False
        self._active = False

    def is_active(self):
        return self._active

    def start(self, profiles, **kwargs):
        self._active = True
        self.started_calls.append({"profiles": profiles, **kwargs})

    def notify_wave_tasks_done(self, stop_after_close=False):
        self.notified_done.append(bool(stop_after_close))

    def stop(self):
        self._active = False
        self.stopped = True


def _pump(app, ms=25):
    from PyQt6.QtTest import QTest
    QTest.qWait(ms)
    app.processEvents()


def _create_dummy_images(folder: Path, count: int):
    import base64
    png_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
    )
    for i in range(1, count + 1):
        (folder / f"@image{i}_asset{i}.png").write_bytes(png_bytes)


def test_1_constraints_and_points_allocator():
    # RH permits up to 9 images
    assert validate_segment_engine_constraints("runninghub", 15, 9)["ok"] is True
    assert validate_segment_engine_constraints("runninghub", 15, 10)["ok"] is False

    # Flow Omni 1.2 (default): ALL durations (3..15s) support up to 10 reference images!
    assert validate_segment_engine_constraints("flow", 3, 10)["ok"] is True
    assert validate_segment_engine_constraints("flow", 8, 10)["ok"] is True
    assert validate_segment_engine_constraints("flow", 13, 10)["free_account_exceeded"] is False
    c14 = validate_segment_engine_constraints("flow", 14, 10)
    assert c14["ok"] is True and c14["free_account_exceeded"] is True and c14["points_cost"] == 54
    c11_12 = validate_segment_engine_constraints("flow", 10, 11, mode="VIDEO_REFERENCES")
    assert c11_12["ok"] is False and c11_12["code"] == "over_flow_max" and c11_12["can_upgrade_10s"] is False

    # Retired Omni 1.1 auto-migrates to Omni 1.2 (10 refs)
    assert validate_segment_engine_constraints("flow", 8, 10, model="omni_1_1_flash", mode="VIDEO_REFERENCES")["ok"] is True

    # Omni 1.2 points maximization (0/1 knapsack):
    # [6s(18), 8s(24), 10s(30), 8s(24)] across two 50-pt accounts -> (30+18=48) & (24+24=48) -> ALL 4 assigned!
    tasks12 = [
        {"segment_name": "S_6s", "duration": 6, "model": "omni_1_2_flash"},
        {"segment_name": "S_8a", "duration": 8, "model": "omni_1_2_flash"},
        {"segment_name": "S_10", "duration": 10, "model": "omni_1_2_flash"},
        {"segment_name": "S_8b", "duration": 8, "model": "omni_1_2_flash"},
    ]
    clients12 = [
        {"client_id": "fl_a", "instance_id": "FLA", "points_known": True, "remaining_points": 50, "secondary_tab": False},
        {"client_id": "fl_b", "instance_id": "FLB", "points_known": True, "remaining_points": 50, "secondary_tab": False},
        {"client_id": "fl_sec", "instance_id": "FLSEC", "points_known": True, "remaining_points": 99, "secondary_tab": True},
        {"client_id": "fl_unk", "instance_id": "FLUNK", "points_known": False, "remaining_points": 0, "secondary_tab": False},
    ]
    assigned12, unalloc12 = allocate_flow_story_tasks_by_points(tasks12, clients12)
    assert len(assigned12) == 4 and len(unalloc12) == 0, f"Expected all 4 packed optimally, got {len(assigned12)} / {len(unalloc12)}"
    pts_by_cid = {}
    for a in assigned12:
        pts_by_cid[a["cid"]] = pts_by_cid.get(a["cid"], 0) + a["points_cost"]
    assert pts_by_cid == {"fl_a": 48, "fl_b": 48}, pts_by_cid

    # 14s (54 pts) is too large for 50-pt free account, whereas 13s (48 pts) fits!
    tasks_free = [
        {"segment_name": "S13", "duration": 13, "model": "omni_1_2_flash"},
        {"segment_name": "S14", "duration": 14, "model": "omni_1_2_flash"},
    ]
    assigned_f, unalloc_f = allocate_flow_story_tasks_by_points(tasks_free, [clients12[0]])
    assert [a["segment_name"] for a in assigned_f] == ["S13"]
    assert [u["segment_name"] for u in unalloc_f] == ["S14"]

    print("PASS - Test 1: Omni 1.2 constraints (3~15s, <=10 refs, 50pt 13s free cap) & 0/1 knapsack Flow allocator")


def test_2_meta_persistence_and_payloads():
    with tempfile.TemporaryDirectory() as tmp:
        proj_dir = Path(tmp) / "01_双引擎短剧"
        s1 = proj_dir / "EP01_SC01_SEG01_8s_开场"
        s2 = proj_dir / "EP01_SC02_SEG02_10s_重逢"
        s3 = proj_dir / "EP01_SC03_SEG03_10s_口播结尾"
        for d in (s1, s2, s3):
            d.mkdir(parents=True)
        _create_dummy_images(s1, 6)
        _create_dummy_images(s2, 4)
        # Single start-frame K1 image with NO @image1 prefix and pure Chinese oral prompt (NO @image1!)
        import base64
        (s3 / "K1_oral.png").write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        ))
        (s1 / "seg1_8s.txt").write_text("第一行画面\n第二行动作", encoding="utf-8")
        (s2 / "seg2_10s.txt").write_text("RunningHub 分镜描述 @image1 @image2", encoding="utf-8")
        oral_txt = "人物面向镜头微笑，用自然舒缓的口吻说出结尾感悟，画面稳定柔和。"
        (s3 / "seg3_10s.txt").write_text(oral_txt, encoding="utf-8")

        # 1) Default Flow mode is VIDEO_FRAMES (首尾帧 · 仅传首帧):
        #    NO @image1 required, 0 missing_refs, single K1 start frame, empty end frame & reference_images!
        set_story_segment_engine(proj_dir, s3.name, "flow")
        proj_def = scan_story_project(proj_dir)
        seg3 = {s["name"]: s for s in proj_def["segments"]}[s3.name]
        assert seg3["platform"] == STORY_PLATFORM_FLOW
        assert seg3["flow_mode"] == "VIDEO_FRAMES" == DEFAULT_FLOW_STORY_MODE
        assert "首尾帧" in seg3["engine_label"]
        assert seg3["missing_refs"] == [] and seg3["referenced_slots"] == []
        assert seg3["engine_blocked"] is False

        oral_payload = build_single_segment_story_payload(proj_def, seg3)
        assert isinstance(oral_payload, list) and len(oral_payload) == 1
        ot = oral_payload[0]
        assert ot["platform"] == STORY_PLATFORM_FLOW
        assert ot["mode"] == "VIDEO_FRAMES"
        assert ot["model"] == DEFAULT_FLOW_STORY_MODEL
        assert ot["image_name"] == "K1_oral.png"
        assert ot["local_image_path"].endswith("K1_oral.png")
        assert ot["end_image_name"] == "" and ot["end_local_image_path"] == ""
        assert ot["reference_images"] == []
        assert ot["prompt"] == oral_txt and "@image1" not in ot["prompt"]

        # 2) Explicit VIDEO_REFERENCES mode: Omni 1.2 allows 6..10 imgs across 3..15s (14s flags free_account_exceeded)
        set_story_segment_engine(proj_dir, s1.name, "flow", mode="VIDEO_REFERENCES")
        proj12 = scan_story_project(proj_dir)
        segs12 = {s["name"]: s for s in proj12["segments"]}
        assert segs12[s1.name]["platform"] == STORY_PLATFORM_FLOW
        assert segs12[s1.name]["flow_mode"] == "VIDEO_REFERENCES"
        assert segs12[s1.name]["engine_blocked"] is False
        assert segs12[s1.name]["max_ref_images"] == 10
        assert segs12[s2.name]["platform"] == STORY_PLATFORM_RUNNINGHUB
        assert segs12[s2.name]["engine_blocked"] is False

        # Upgrade s1 to 10s & check 14s advisory
        set_story_segment_engine(proj_dir, s1.name, "flow", duration=10, mode="VIDEO_REFERENCES")
        proj2 = scan_story_project(proj_dir)
        segs2 = {s["name"]: s for s in proj2["segments"]}
        assert segs2[s1.name]["duration"] == 10
        assert segs2[s1.name]["engine_blocked"] is False

        # Single segment payload formats: Flow VIDEO_REFERENCES preserves 6 reference_images
        flow_payload = build_single_segment_story_payload(proj2, segs2[s1.name])
        assert isinstance(flow_payload, list) and len(flow_payload) == 1
        ft = flow_payload[0]
        assert ft["platform"] == STORY_PLATFORM_FLOW
        assert ft["model"] == DEFAULT_FLOW_STORY_MODEL
        assert ft["mode"] == "VIDEO_REFERENCES"
        assert ft["single_prompt"] is True
        assert len(ft["reference_images"]) == 6
        assert ft["points_cost"] == 30
        assert ft["download_path"].startswith("Flow/")

        rh_payload = build_single_segment_story_payload(proj2, segs2[s2.name])
        assert isinstance(rh_payload, dict) and rh_payload["platform"] == STORY_PLATFORM_RUNNINGHUB

        # Filtered payload builder
        only_flow = build_runninghub_tasks_payload([proj2], only_incomplete=True, platform_filter="flow")
        only_rh = build_runninghub_tasks_payload([proj2], only_incomplete=True, platform_filter="runninghub")
        assert {t["segment_name"] for t in only_flow["tasks"]} == {s1.name, s3.name}
        assert [t["segment_name"] for t in only_rh["tasks"]] == [s2.name]

    print("PASS - Test 2: .story_meta.json persistence, VIDEO_FRAMES single-start-frame default, VIDEO_REFERENCES fallback & payloads")


def test_3_ui_hosting_flow_upload_and_wave(app):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        cm = ConfigManager(tmp_path)
        cm.story_root_dir = str(tmp_path / "stories")
        proj_dir = Path(cm.story_root_dir) / "01_双引擎测试项目"
        s1 = proj_dir / "EP01_SC01_SEG01_8s_第一镜"
        s2 = proj_dir / "EP01_SC02_SEG02_10s_第二镜"
        s1.mkdir(parents=True)
        s2.mkdir(parents=True)
        _create_dummy_images(s1, 6)
        _create_dummy_images(s2, 2)
        (s1 / "s1_8s.txt").write_text("Flow 多图提示词", encoding="utf-8")
        (s2 / "s2_10s.txt").write_text("RH 普通提示词", encoding="utf-8")

        rh_client = {
            "client_id": "cid_rh1",
            "instance_id": "FC-RH1",
            "platform": "runninghub",
            "secondary_tab": False,
            "free_quota_available": True,
            "quota_text": "免费可用",
        }
        flow_client = {
            "client_id": "cid_fl1",
            "instance_id": "FC-FL1",
            "platform": "flow",
            "secondary_tab": False,
            "points_known": True,
            "remaining_points": 50,
        }
        srv = FakePluginServer([rh_client, flow_client])

        mw = MagicMock()
        bm_model = FakeBrowserManagerModel()
        mw.browser_manager_model = bm_model
        mw.browser_manager_tab = FakeBrowserManagerTab(bm_model)

        tab = StoryVideoTabWidget(srv, cm, mw)
        tab.resize(1200, 800)
        tab.show()
        tab.reload_story_projects()
        _pump(app)

        # 7-col table + per-row 5-option platform/mode selector (RH / Flow 首尾帧 / Flow 素材 / Colab R2VA / Colab FL2VA)
        assert tab.tbl_segments.columnCount() == 7
        row0_combo = tab.tbl_segments.cellWidget(0, 2)
        assert isinstance(row0_combo, QComboBox)
        assert row0_combo.count() == 5

        # Set project all Flow (default VIDEO_FRAMES -> single start frame, not blocked!)
        tab.on_set_project_all_platform(STORY_PLATFORM_FLOW)
        _pump(app)
        assert tab.current_project["segments"][0]["platform"] == STORY_PLATFORM_FLOW
        assert tab.current_project["segments"][0]["flow_mode"] == "VIDEO_FRAMES"
        assert tab.current_project["segments"][0]["engine_blocked"] is False
        assert "首帧" in tab.tbl_segments.item(0, 4).text()

        # Explicit VIDEO_REFERENCES mode: Omni 1.2 allows 6 refs across 3..15s (Omni 1.1 retired from combo)
        tab.on_set_project_all_platform(STORY_PLATFORM_FLOW, flow_mode="VIDEO_REFERENCES")
        _pump(app)
        assert tab.current_project["segments"][0]["flow_mode"] == "VIDEO_REFERENCES"
        assert tab.current_project["segments"][0]["engine_blocked"] is False
        assert tab.current_project["segments"][0]["max_ref_images"] == 10
        assert tab.combo_flow_model.findText("omni_1_1_flash") == -1

        tab.tbl_segments.selectRow(0)
        tab._on_segment_selected(0, 0, -1, -1)
        assert tab.spin_seg_duration.maximum() == 15
        tab.spin_seg_duration.setValue(14)
        tab.on_save_current_segment(silent=True)
        _pump(app)
        assert tab.current_project["segments"][0]["duration"] == 14
        assert tab.current_project["segments"][0]["free_account_exceeded"] is True

        # Switch Flow segs back to VIDEO_FRAMES (single start frame!) & 10s
        tab.spin_seg_duration.setValue(10)
        tab.on_save_current_segment(silent=True)
        tab.on_batch_set_flow_segments_mode("VIDEO_FRAMES")
        _pump(app)
        assert tab.current_project["segments"][0]["flow_mode"] == "VIDEO_FRAMES"

        # Set row 1 back to RunningHub via table combo
        row1_combo = tab.tbl_segments.cellWidget(1, 2)
        fl_rh_idx = row1_combo.findData(STORY_PLATFORM_RUNNINGHUB)
        row1_combo.setCurrentIndex(fl_rh_idx)
        _pump(app)
        assert tab.current_project["segments"][1]["platform"] == STORY_PLATFORM_RUNNINGHUB

        # Verify engine-separated quick allocate buttons (仅正片 H3 vs 仅口播 Flow)
        cnt_h3_only = tab.on_rh_allocate_by_engine(STORY_PLATFORM_RUNNINGHUB, silent=True)
        assert cnt_h3_only == 1 and tab.rh_tasks[0]["segment_name"] == s2.name
        cnt_fl_only = tab.on_rh_allocate_by_engine(STORY_PLATFORM_FLOW, silent=True)
        assert cnt_fl_only == 1 and tab.rh_tasks[0]["segment_name"] == s1.name
        assert tab.rh_tasks[0]["mode"] == "VIDEO_FRAMES"

        # Allocate mixed tasks (1 Flow VIDEO_FRAMES 10s -> cid_fl1; 1 RH 10s -> cid_rh1)
        cnt = tab.on_rh_allocate(all_checked=False, silent=True)
        assert cnt == 2, f"Expected 2 tasks allocated, got {cnt}"
        by_seg = {t["segment_name"]: t for t in tab.rh_tasks}
        assert by_seg[s1.name]["cid"] == "cid_fl1"
        assert by_seg[s2.name]["cid"] == "cid_rh1"

        # Test Flow VIDEO_FRAMES run: uploads STRICTLY 1 start-frame image (even though folder has 6!), no endImage!
        tab.rh_tasks = [dict(by_seg[s1.name])]
        tab.on_rh_start_run(silent=True)
        _pump(app)
        assert tab.rh_running is True, "rh_running must remain True during Flow upload_images!"
        assert tab.rh_tasks[0]["status"] == "上传参考图中"
        up_call = next(c for c in srv.rpc_calls if c["action"] == "upload_images")
        up_id = up_call["params"]["upload_id"]
        assert len(up_call["params"]["paths"]) == 1, f"VIDEO_FRAMES must upload ONLY 1 start frame, got {len(up_call['params']['paths'])}"

        # Simulate upload_images_response -> run_tasks dispatched with VIDEO_FRAMES & empty end_image_name
        tab._on_rh_rpc_response({
            "client_id": "cid_fl1",
            "message": {"action": "upload_images_response", "success": True, "data": {"upload_id": up_id}},
        })
        _pump(app)
        run_call = next(c for c in srv.rpc_calls if c["action"] == "run_tasks" and c["params"].get("platform") == "flow")
        sent_task = run_call["params"]["tasks"][0]
        assert sent_task["mode"] == "VIDEO_FRAMES"
        assert sent_task["image_name"] and sent_task["local_image_path"]
        assert sent_task["end_image_name"] == "" and sent_task["end_local_image_path"] == ""
        assert sent_task["reference_images"] == []
        assert "endImage" not in sent_task
        batch_id = run_call["params"]["batch_id"]
        tab._on_rh_rpc_response({
            "client_id": "cid_fl1",
            "message": {"action": "run_tasks_response", "success": True, "data": {"batch_id": batch_id}},
        })
        assert tab.rh_tasks[0]["status"] == "生成中"

        # Place completed MP4 in Flow/<proj>/<video_filename> & emit hosted_task_status(success)
        fake_dl = tmp_path / "downloads"
        flow_dl_file = fake_dl / "Flow" / tab.current_project["name"] / tab.rh_tasks[0]["video_filename"]
        flow_dl_file.parent.mkdir(parents=True, exist_ok=True)
        flow_dl_file.write_bytes(b"\x00" * 20480)
        tab._last_adopt_dir = str(fake_dl)
        target_mp4 = Path(tab.rh_tasks[0]["target_video_path"])
        tab._on_rh_hosted_event({
            "type": "hosted_task_status",
            "client_id": "cid_fl1",
            "message": {
                "batch_id": batch_id,
                "task_id": tab.rh_tasks[0]["task_id"],
                "status": "success",
                "message": "done",
            },
        })
        _pump(app)
        assert target_mp4.is_file() and target_mp4.stat().st_size == 20480
        assert tab.rh_tasks[0]["status"] == "完成"
        assert tab.rh_running is False

        # Two-phase wave dialog & Flow points readiness polling
        dlg = StoryDualWaveConfigDialog(
            groups=["RH组", "Flow组"],
            checked_count=0,
            total_count=2,
            rh_pending_count=1,
            flow_pending_count=1,
            parent=tab,
        )
        vals = dlg.values()
        assert vals["rh_group_name"] == "__ALL__"
        dlg.close()

        fake_sched = FakeWaveScheduler()
        tab._rh_wave_scheduler = fake_sched
        flow_client["points_known"] = False
        flow_client["remaining_points"] = 0
        srv.clients = [flow_client]
        tab._rh_wave_cfg = {"all_projects": False, "wave_size": 5, "connect_timeout_sec": 30, "auto_close_wave": True}
        tab._story_wave_phases = [{"platform": STORY_PLATFORM_FLOW, "profiles": bm_model.profiles[1:]}]
        tab._story_wave_total_phases = 1
        tab.rh_wave_active = True
        tab._start_next_story_wave_phase()
        assert fake_sched.started_calls[-1]["platform"] == "flow"

        # Wave ready queries Flow points -> once points_known becomes True, _poll_flow_wave_points_ready completes
        tab._rh_wave_on_ready(1, 1, ["cid_fl1"], [])
        assert "flow" in srv.queried_platforms
        assert tab._story_flow_points_wait_timer.isActive()
        flow_client["points_known"] = True
        flow_client["remaining_points"] = 35
        srv.clients = [flow_client]
        tab._poll_flow_wave_points_ready()
        assert not tab._story_flow_points_wait_timer.isActive()

        tab.cleanup()
        tab.close()

    print("PASS - Test 3: 7-col UI switching, Flow upload->run->complete, and two-phase dual wave")


def test_4_v169_review_tags_split_waves_flow_cap_and_fixed_adopt(app):
    from unittest.mock import patch
    from PyQt6.QtWidgets import QFileDialog
    from models.story_edit_notes import (
        get_project_review_summary,
        get_segment_note_state,
        load_project_edit_notes,
    )

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)

        # 1) Flow max points cap prevents Pro 1000-pt account from absorbing all tasks
        tasks10 = [{"segment_name": f"SEG{i:02d}", "duration": 10} for i in range(1, 11)]
        tasks10_v11 = [{"segment_name": f"SEG{i:02d}", "duration": 10, "model": "omni_1_1_flash"} for i in range(1, 11)]
        clients = [
            {"client_id": "fl_pro", "instance_id": "PRO1", "points_known": True, "remaining_points": 1000, "secondary_tab": False},
            {"client_id": "fl_50", "instance_id": "STD1", "points_known": True, "remaining_points": 50, "secondary_tab": False},
        ]
        # Default Omni 1.2 (10s=30pts): Cap = 60 -> fl_pro gets 2x30=60, fl_50 gets 1x30=30 (3 assigned, 7 left)
        assigned_cap12, unalloc_cap12 = allocate_flow_story_tasks_by_points(
            tasks10, clients, max_points_per_account=60
        )
        assert len(assigned_cap12) == 3 and len(unalloc_cap12) == 7
        cnt12 = {}
        for a in assigned_cap12:
            cnt12[a["cid"]] = cnt12.get(a["cid"], 0) + 1
        assert cnt12 == {"fl_pro": 2, "fl_50": 1}, cnt12

        # Retired Omni 1.1 input automatically resolves under Omni 1.2 (10s=30pts):
        assigned_cap, unalloc_cap = allocate_flow_story_tasks_by_points(
            tasks10_v11, clients, max_points_per_account=60
        )
        assert len(assigned_cap) == 3 and len(unalloc_cap) == 7
        cnt_by_cid = {}
        for a in assigned_cap:
            cnt_by_cid[a["cid"]] = cnt_by_cid.get(a["cid"], 0) + 1
        assert cnt_by_cid == {"fl_pro": 2, "fl_50": 1}, cnt_by_cid

        # ConfigManager persistence for all 4 v1.6.9 settings + allocator reading config_manager.story_flow_max_points
        cfg_dir = tmp_path / "cfg"
        cfg_dir.mkdir(parents=True)
        cm = ConfigManager(cfg_dir)
        cm.story_root_dir = str(tmp_path / "stories")
        cm.story_wave_size = 12
        cm.story_flow_wave_size = 2
        cm.story_flow_max_points = 45
        fixed_dl = tmp_path / "fixed_downloads"
        fixed_dl.mkdir(parents=True)
        cm.story_adopt_root_dir = str(fixed_dl)
        cm.save()

        cm2 = ConfigManager(cfg_dir)
        assert cm2.story_wave_size == 12
        assert cm2.story_flow_wave_size == 2
        assert cm2.story_flow_max_points == 45
        assert cm2.story_adopt_root_dir == str(fixed_dl)

        # Omni 1.2 (10s=30pts): Cap=45 -> both fl_pro and fl_50 get 1 each = 2 assigned, 8 left
        assigned_cm12, unalloc_cm12 = allocate_flow_story_tasks_by_points(tasks10, clients, config_manager=cm2)
        assert len(assigned_cm12) == 2 and len(unalloc_cm12) == 8
        # Retired Omni 1.1 model string also maps to Omni 1.2 (10s=30pts)
        assigned_cm, unalloc_cm = allocate_flow_story_tasks_by_points(tasks10_v11, clients, config_manager=cm2)
        assert len(assigned_cm) == 2 and len(unalloc_cm) == 8

        # 2) Build 2 story projects under story_root to test review approval/color tags, split wave sizes & fixed-path batch adopt
        p1 = Path(cm2.story_root_dir) / "任务一_开场"
        p2 = Path(cm2.story_root_dir) / "任务二_反转"
        s1a = p1 / "EP01_SC01_SEG01_10s_开场"
        s1b = p1 / "EP01_SC01_SEG02_10s_缺片"
        s2a = p2 / "EP01_SC01_SEG01_10s_反转"
        for sd in (s1a, s1b, s2a):
            sd.mkdir(parents=True)
            _create_dummy_images(sd, 2)
            (sd / "prompt.txt").write_text("测试提示词 @image1", encoding="utf-8")

        # Give s1a a valid video so s1a=generated, s1b=ungenerated, s2a=ungenerated
        (p1 / "videos").mkdir(parents=True, exist_ok=True)
        (p1 / "videos" / "01_开场.mp4").write_bytes(b"\x00" * 20480)

        srv = FakePluginServer([])
        mw = MagicMock()
        bm_model = FakeBrowserManagerModel()
        mw.browser_manager_model = bm_model
        mw.browser_manager_tab = FakeBrowserManagerTab(bm_model)

        tab = StoryVideoTabWidget(srv, cm2, mw)
        try:
            tab.reload_story_projects()
            _pump(app)
            assert len(tab.projects) == 2

            # 2a) StoryReviewWidget: approve generated segment 0 + color-tag ungenerated segment 1
            tab.open_segment_in_review_tab(0)
            rw = tab.review_widget
            rw.set_current_segment_approved(True)
            _pump(app)
            st0 = get_segment_note_state(load_project_edit_notes(p1), s1a.name)
            assert st0["approved"] is True and st0["review_status"] == "✅ 通过"
            assert "✅ 通过" in tab.tbl_segments.item(0, 5).text()
            summary1 = get_project_review_summary(tab.current_project, rw._notes_data)
            assert summary1["approved_count"] == 1 and summary1["can_enter_editing"] is True

            # Select ungenerated seg 1 -> tile 0 should now show green #16A34A; mark seg 1 orange
            rw.select_segment_index(1, autoplay=False)
            assert "#16A34A" in rw._seg_tile_buttons[0].styleSheet()
            rw.set_current_segment_tag_color("orange")
            _pump(app)
            st1 = get_segment_note_state(load_project_edit_notes(p1), s1b.name)
            assert st1["tag_color"] == "orange"
            assert "🟠橙标" in tab.tbl_segments.item(1, 5).text()

            # Switch back to seg 0 -> tile 1 (ungenerated + orange) displays orange dashed border!
            rw.select_segment_index(0, autoplay=False)
            t1_ss = rw._seg_tile_buttons[1].styleSheet()
            assert "#F97316" in t1_ss and "dashed" in t1_ss

            # 2b) StoryDualWaveConfigDialog separate H3 vs Flow wave sizes & phase dispatch
            dlg = StoryDualWaveConfigDialog(
                groups=["RH组", "Flow组"],
                checked_count=0,
                total_count=2,
                rh_pending_count=2,
                flow_pending_count=2,
                default_wave_size=12,
                default_flow_wave_size=2,
                default_flow_max_points=90,
                parent=tab,
            )
            vals = dlg.values()
            assert vals["rh_wave_size"] == 12 and vals["wave_size"] == 12
            assert vals["flow_wave_size"] == 2
            assert vals["flow_max_points"] == 90
            dlg.close()

            fake_sched = FakeWaveScheduler()
            tab._rh_wave_scheduler = fake_sched
            tab._rh_wave_cfg = {
                "all_projects": True,
                "rh_wave_size": 12,
                "flow_wave_size": 2,
                "wave_size": 12,
                "flow_max_points": 90,
                "connect_timeout_sec": 30,
                "auto_close_wave": True,
            }
            tab._story_wave_phases = [
                {"platform": STORY_PLATFORM_RUNNINGHUB, "profiles": bm_model.profiles[:1]},
                {"platform": STORY_PLATFORM_FLOW, "profiles": bm_model.profiles[1:]},
            ]
            tab._story_wave_total_phases = 2
            tab.rh_wave_active = True
            tab._start_next_story_wave_phase()
            assert fake_sched.started_calls[-1]["platform"] == "runninghub"
            assert fake_sched.started_calls[-1]["wave_size"] == 12
            tab._start_next_story_wave_phase()
            assert fake_sched.started_calls[-1]["platform"] == "flow"
            assert fake_sched.started_calls[-1]["wave_size"] == 2
            tab.stop_rh_wave()

            # 2c) Fixed saved adopt directory: one-click batch relocate across BOTH tasks without popping QFileDialog!
            # Place 任务一's missing seg 02 directly under fixed_dl/任务一_开场/
            f1 = fixed_dl / "任务一_开场" / "02_缺片.mp4"
            f1.parent.mkdir(parents=True, exist_ok=True)
            f1.write_bytes(b"\x11" * 20480)
            # Place 任务二's missing seg 01 under fixed_dl/FlowCue_Story/任务二_反转/
            f2 = fixed_dl / "FlowCue_Story" / "任务二_反转" / "01_反转.mp4"
            f2.parent.mkdir(parents=True, exist_ok=True)
            f2.write_bytes(b"\x22" * 20480)

            def _must_not_prompt(*_a, **_kw):
                raise AssertionError("Fixed adopt path is saved; QFileDialog must NOT pop up!")

            with patch.object(QFileDialog, "getExistingDirectory", side_effect=_must_not_prompt):
                res = tab.on_adopt_videos(silent=True)

            assert res["total_moved"] == 2, res
            assert len(res["projects_touched"]) == 2
            assert (p1 / "videos" / "02_缺片.mp4").is_file()
            assert (p2 / "videos" / "01_反转.mp4").is_file()
            assert not f1.exists() and not f2.exists()
        finally:
            tab.cleanup()
            tab.close()

    print("PASS - Test 4: v1.6.9 segment approval/color tags, split H3/Flow wave sizes, Flow max points cap & fixed-path multi-task adopt")


def test_5_v1610_batch_dedup_rework_brief(app):
    """v1.6.10: One-click deduplicated batch copy of checked story projects' rework/edit briefs."""
    from PyQt6.QtGui import QGuiApplication
    from models.story_edit_notes import (
        AI_BATCH_BRIEF_FILENAME,
        load_project_edit_notes,
        save_project_edit_notes,
        set_segment_note,
    )

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        cfg_dir = tmp_path / "cfg"
        cfg_dir.mkdir(parents=True)
        cm = ConfigManager(cfg_dir)
        story_root = tmp_path / "stories"
        cm.story_root_dir = str(story_root)
        cm.save()

        # Create 4 projects:
        # P1 (checked): rework on seg 01
        # P2 (checked): rework on seg 01
        # P3 (checked): edit note on seg 01 (no rework)
        # P4 (UNCHECKED): rework on seg 01 (must be excluded when P1..P3 are checked!)
        projs = {}
        for pname, sname in (
            ("01_返修任务A", "EP01_SC01_SEG01_10s_镜头A"),
            ("02_返修任务B", "EP01_SC01_SEG01_10s_镜头B"),
            ("03_剪辑任务C", "EP01_SC01_SEG01_10s_镜头C"),
            ("04_未勾选任务D", "EP01_SC01_SEG01_10s_镜头D"),
        ):
            pd = story_root / pname
            sd = pd / sname
            sd.mkdir(parents=True)
            _create_dummy_images(sd, 2)
            (sd / "prompt.txt").write_text("测试 @image1", encoding="utf-8")
            (pd / "videos").mkdir(parents=True, exist_ok=True)
            (pd / "videos" / "01.mp4").write_bytes(b"\x00" * 20480)
            projs[pname] = (pd, sname)

        n1 = load_project_edit_notes(projs["01_返修任务A"][0], "01_返修任务A")
        set_segment_note(n1, projs["01_返修任务A"][1], note_mode="rework", rework_note="人物服装颜色穿帮，请改深蓝")
        save_project_edit_notes(projs["01_返修任务A"][0], n1)

        n2 = load_project_edit_notes(projs["02_返修任务B"][0], "02_返修任务B")
        set_segment_note(n2, projs["02_返修任务B"][1], note_mode="rework", rework_note="景别太远，请改近景特写")
        save_project_edit_notes(projs["02_返修任务B"][0], n2)

        n3 = load_project_edit_notes(projs["03_剪辑任务C"][0], "03_剪辑任务C")
        set_segment_note(n3, projs["03_剪辑任务C"][1], note_mode="edit", edit_note="结尾多出 0.8 秒空白请裁掉")
        save_project_edit_notes(projs["03_剪辑任务C"][0], n3)

        n4 = load_project_edit_notes(projs["04_未勾选任务D"][0], "04_未勾选任务D")
        set_segment_note(n4, projs["04_未勾选任务D"][1], note_mode="rework", rework_note="未勾选不应出现在勾选导出中")
        save_project_edit_notes(projs["04_未勾选任务D"][0], n4)

        srv = FakePluginServer([])
        mw = MagicMock()
        bm_model = FakeBrowserManagerModel()
        mw.browser_manager_model = bm_model
        mw.browser_manager_tab = FakeBrowserManagerTab(bm_model)

        tab = StoryVideoTabWidget(srv, cm, mw)
        tab._reopen_cooldown_sec = 0.03
        try:
            tab.reload_story_projects()
            _pump(app)
            assert tab.list_projects.count() == 4

            # Check ONLY P1, P2, P3 (leave P4 unchecked)
            for i in range(3):
                tab.list_projects.item(i).setCheckState(Qt.CheckState.Checked)
            tab.list_projects.item(3).setCheckState(Qt.CheckState.Unchecked)

            out_path, md = tab.on_copy_batch_review_brief(silent=True)
            assert out_path is not None and out_path.name == AI_BATCH_BRIEF_FILENAME and out_path.is_file()
            assert md.count("## ⚠️ 统一返修执行规则") == 1, "Rework rules boilerplate must appear ONCE (deduplicated)!"
            assert md.count("## ✂️ 统一剪辑合成规则") == 1, "Edit rules boilerplate must appear ONCE!"
            assert "01_返修任务A" in md and "人物服装颜色穿帮，请改深蓝" in md
            assert "02_返修任务B" in md and "景别太远，请改近景特写" in md
            assert "03_剪辑任务C" in md and "结尾多出 0.8 秒空白请裁掉" in md
            assert "04_未勾选任务D" not in md, "Unchecked project must NOT be included when checked tasks exist!"
            cb = QGuiApplication.clipboard()
            if cb is not None:
                assert cb.text() == md

            # Uncheck all -> fallback automatically aggregates all 4 projects including P4
            for i in range(4):
                tab.list_projects.item(i).setCheckState(Qt.CheckState.Unchecked)
            _out2, md2 = tab.on_copy_batch_review_brief(silent=True)
            assert "04_未勾选任务D" in md2 and md2.count("## ⚠️ 统一返修执行规则") == 1
        finally:
            tab.cleanup()
            tab.close()

    print("PASS - Test 5: v1.6.10 deduplicated batch copy of checked story rework & edit briefs")


def test_6_immediate_failover_3_strike_quarantine_and_pool_exhaustion(app):
    """Task-centric mid-wave immediate close & hot-swap replacement, not-logged-in free chaining, 3-strike quarantine, pool exhaustion & Flow sibling protection."""
    from models.browser_manager_model import BrowserManagerModel
    from services.browser_launcher import BrowserProfileLeaseManager, BrowserWaveScheduler

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws_dir = tmp_path / "ws"
        ws_dir.mkdir(parents=True)
        cm = ConfigManager(ws_dir)
        story_root = tmp_path / "stories"
        cm.story_root_dir = str(story_root)
        cm.save()

        # Build 4 RH segments in one story project
        proj_dir = story_root / "01_热补位熔断测试"
        seg_names = [
            "EP01_SC01_SEG01_10s_一号镜头",
            "EP01_SC01_SEG02_10s_二号镜头",
            "EP01_SC01_SEG03_10s_三号镜头",
            "EP01_SC01_SEG04_10s_四号镜头",
        ]
        for sn in seg_names:
            sd = proj_dir / sn
            sd.mkdir(parents=True)
            _create_dummy_images(sd, 2)
            (sd / "prompt.txt").write_text(f"测试提示词 {sn} @image1", encoding="utf-8")

        bm = BrowserManagerModel(ws_dir)
        bm.defaults["launch_stagger_sec"] = 0.01
        rh_profs = []
        for i in range(1, 9):
            rh_profs.append(bm.add_profile({
                "browser_kind": "brave",
                "exe_path": r"C:\Fake\brave.exe",
                "user_data_dir": r"C:\Fake\RH_UD",
                "profile_dir": f"RH_{i}",
                "instance_id": f"FC-RH{i}",
                "group": "RH组",
            }))

        srv = FakePluginServer([])
        closed_log = []
        launched_log = []
        not_logged_profiles = {"RH_4"}  # Replacement RH_4 is not logged in -> must NOT increment task fail count and must chain to RH_5!

        def fake_launch(p, _url):
            pdir = p["profile_dir"]
            launched_log.append(pdir)
            is_nl = pdir in not_logged_profiles
            srv.clients.append({
                "client_id": f"cid_{pdir}",
                "instance_id": p["instance_id"],
                "instance_name": pdir,
                "platform": "runninghub",
                "secondary_tab": False,
                "logged_in": False if is_nl else True,
                "free_quota_available": None if is_nl else True,
                "login_reason": "侧边栏显示「登录 Runow」" if is_nl else "",
            })
            return True, "ok"

        def fake_close(p, _srv, cid):
            closed_log.append((p["profile_dir"], cid))
            srv.clients = [c for c in srv.clients if c["client_id"] != cid and c.get("instance_id") != p["instance_id"]]
            return True, "closed"

        mw = MagicMock()
        mw.browser_manager_model = bm
        mw.browser_manager_tab = FakeBrowserManagerTab(bm)

        tab = StoryVideoTabWidget(srv, cm, mw)
        tab._reopen_cooldown_sec = 0.03
        try:
            tab.reload_story_projects()
            _pump(app)

            leases = BrowserProfileLeaseManager()
            sched = BrowserWaveScheduler(
                bm, srv, launcher_fn=fake_launch, closer_fn=fake_close, lease_manager=leases, owner_label="🎬 故事视频(RH)"
            )
            sched.wave_ready.connect(tab._rh_wave_on_ready)
            sched.all_finished.connect(tab._on_rh_wave_all_finished)
            tab._rh_wave_scheduler = sched
            tab._bind_rh_wave_replacement_signals(sched)

            # Start Wave 1 with wave_size=3 (RH_1, RH_2, RH_3 launch; RH_4..RH_8 remain in pool)
            tab._reset_story_task_fail_tracking()
            tab._rh_wave_cfg = {"all_projects": False, "rh_wave_size": 3, "connect_timeout_sec": 5, "auto_close_wave": True}
            tab._story_wave_phases = [{"platform": STORY_PLATFORM_RUNNINGHUB, "profiles": list(rh_profs)}]
            tab._story_wave_total_phases = 1
            tab.rh_wave_active = True
            tab._start_next_story_wave_phase()

            # Wait for Wave 1 browsers to connect and allocate (fast-forward the 2.5s quota delay directly)
            for _ in range(40):
                if len(tab._rh_wave_ready_cids) == 3:
                    break
                _pump(app, 25)
            assert tab._rh_wave_ready_cids == {"cid_RH_1", "cid_RH_2", "cid_RH_3"}
            tab._rh_wave_allocate_and_run(1, 1)
            _pump(app)

            assert tab.rh_running is True
            assert len(tab.rh_tasks) == 3
            by_seg = {t["segment_name"]: t for t in tab.rh_tasks}

            # Helper to advance serial RH submission so all 3 tasks enter "生成中"
            def _submit_all_waiting():
                for _ in range(15):
                    tab._dispatch_next_rh_task()
                    submitted_now = [t for t in tab.rh_tasks if t.get("status") == "已发送" and t.get("batch_id")]
                    if not submitted_now:
                        break
                    for t in submitted_now:
                        tab._on_rh_hosted_event({
                            "type": "hosted_task_status",
                            "client_id": t["cid"],
                            "message": {"batch_id": t["batch_id"], "status": "submitted", "message": "云端生成中"},
                        })
                    _pump(app, 20)

            _submit_all_waiting()
            assert all(by_seg[s]["status"] == "生成中" for s in seg_names[:3])

            # ── Scenario 1: SEG03 fails on RH_3 WHILE SEG01 & SEG02 are STILL "生成中"!
            # New rule: ONLY RH_3 closes and REOPENS ITSELF for 1 retry (siblings RH_1/RH_2 remain untouched)!
            t3 = by_seg[seg_names[2]]
            t3_cid_orig = t3["cid"]
            tab._on_rh_hosted_event({
                "type": "hosted_task_status",
                "client_id": t3_cid_orig,
                "message": {"batch_id": t3["batch_id"], "status": "failed", "message": "云端算力波动失败"},
            })
            for _ in range(60):
                _pump(app, 25)
                if launched_log.count("RH_3") >= 2 and t3.get("status") in ("待发送", "已发送"):
                    break

            assert (t3_cid_orig.replace("cid_", ""), t3_cid_orig) in closed_log, "Failed RH_3 must be closed immediately!"
            assert launched_log.count("RH_3") == 2, f"RH_3 must reopen itself once, got {launched_log}"
            assert tab._story_task_fail_counts.get(t3["task_id"]) == 1
            assert t3["cid"] == "cid_RH_3" and t3["status"] in ("待发送", "已发送"), f"Expected SEG03 reopened on RH_3, got {t3['cid']} / {t3['status']}"
            # Siblings SEG01 and SEG02 must STILL be untouched "生成中"!
            assert by_seg[seg_names[0]]["status"] == "生成中"
            assert by_seg[seg_names[1]]["status"] == "生成中"

            # Complete SEG03 on reopened RH_3 while SEG01 & SEG02 are STILL running!
            _submit_all_waiting()
            Path(t3["target_video_path"]).parent.mkdir(parents=True, exist_ok=True)
            Path(t3["target_video_path"]).write_bytes(b"\x00" * 20480)
            tab._on_rh_hosted_event({
                "type": "hosted_task_status",
                "client_id": "cid_RH_3",
                "message": {"batch_id": t3["batch_id"], "status": "success", "message": "done"},
            })
            _pump(app)
            assert t3["status"] == "完成"
            assert t3["task_id"] not in tab._story_task_fail_counts, "Fail streak must reset on completion!"
            assert tab.rh_running is True

            # ── Scenario 2: SEG02 fails 1st time -> closes & reopens RH_2 -> fails 2nd time -> SKIPPED & slot pulls SEG04 (auto-chaining past not-logged-in RH_4 -> RH_5)!
            t2 = by_seg[seg_names[1]]
            # Fail #1 on RH_2 -> closes & reopens RH_2
            tab._on_rh_hosted_event({
                "type": "hosted_task_status",
                "client_id": t2["cid"],
                "message": {"batch_id": t2["batch_id"], "status": "failed", "message": "提示词触发审核1"},
            })
            for _ in range(60):
                _pump(app, 25)
                if launched_log.count("RH_2") >= 2 and t2.get("status") in ("待发送", "已发送"):
                    break
            assert t2["cid"] == "cid_RH_2" and tab._story_task_fail_counts[t2["task_id"]] == 1
            _submit_all_waiting()

            # Fail #2 on reopened RH_2 -> SKIPPED (已跳过(重试失败))! Slot pulls pending SEG04, skipping not-logged-in RH_4 -> RH_5!
            tab._on_rh_hosted_event({
                "type": "hosted_task_status",
                "client_id": "cid_RH_2",
                "message": {"batch_id": t2["batch_id"], "status": "failed", "message": "提示词触发审核2"},
            })
            for _ in range(80):
                _pump(app, 25)
                if any(x.get("segment_name") == seg_names[3] and x.get("cid") == "cid_RH_5" for x in tab.rh_tasks):
                    break

            assert t2["status"] == "已跳过(重试失败)", t2["status"]
            assert t2["task_id"] in tab._story_quarantined_task_ids
            assert any(p == "RH_4" for p, _ in closed_log), "Not-logged-in replacement RH_4 must be closed immediately!"
            assert bm.is_rh_not_logged_in(rh_profs[3]["id"]) is True, "RH_4 must be tagged H3 未登录 in BrowserManager!"
            t4 = next((x for x in tab.rh_tasks if x.get("segment_name") == seg_names[3]), None)
            assert t4 is not None and t4["cid"] == "cid_RH_5", "Freed slot after 2nd-fail skip must pull pending SEG04 onto RH_5!"

            # Complete SEG01 (RH_1) and SEG04 (RH_5) -> skipped SEG02 must be excluded from pending count so wave stops cleanly!
            _submit_all_waiting()
            for tx in (by_seg[seg_names[0]], t4):
                Path(tx["target_video_path"]).parent.mkdir(parents=True, exist_ok=True)
                Path(tx["target_video_path"]).write_bytes(b"\x00" * 20480)
                tab._on_rh_hosted_event({
                    "type": "hosted_task_status",
                    "client_id": tx["cid"],
                    "message": {"batch_id": tx["batch_id"], "status": "success", "message": "done"},
                })
            _pump(app, 40)
            assert tab._count_pending_segments_for_platform(STORY_PLATFORM_RUNNINGHUB) == 0, "Skipped SEG02 must NOT count as pending!"
            assert tab.rh_running is False

            # ── Scenario 3: Pool Exhaustion on NOT_LOGGED_IN stops cleanly without hanging
            sched.stop(silent=True)
            tab.stop_rh_wave()
            srv.clients.clear()
            closed_log.clear()
            proj_ex = story_root / "02_号池耗尽测试"
            for sn in ("EP01_SC01_SEG01_10s_甲", "EP01_SC01_SEG02_10s_乙"):
                sd = proj_ex / sn
                sd.mkdir(parents=True)
                _create_dummy_images(sd, 2)
                (sd / "prompt.txt").write_text("耗尽测试 @image1", encoding="utf-8")
            tab.reload_story_projects()
            tab.list_projects.setCurrentRow(1)
            tab._on_project_selected(1)
            _pump(app)

            ex_profs = [
                bm.add_profile({
                    "browser_kind": "brave", "exe_path": r"C:\Fake\brave.exe",
                    "user_data_dir": r"C:\Fake\EX_UD", "profile_dir": f"EX_{i}", "instance_id": f"FC-EX{i}",
                })
                for i in (1, 2)
            ]
            tab._reset_story_task_fail_tracking()
            tab._rh_wave_cfg = {"all_projects": False, "rh_wave_size": 2, "connect_timeout_sec": 5, "auto_close_wave": True}
            tab._story_wave_phases = [{"platform": STORY_PLATFORM_RUNNINGHUB, "profiles": list(ex_profs)}]
            tab._story_wave_total_phases = 1
            tab.rh_wave_active = True
            tab._start_next_story_wave_phase()
            for _ in range(40):
                if len(tab._rh_wave_ready_cids) == 2:
                    break
                _pump(app, 25)
            tab._rh_wave_allocate_and_run(1, 1)
            _submit_all_waiting()
            assert len(tab.rh_tasks) == 2
            ta, tb = tab.rh_tasks[0], tab.rh_tasks[1]
            # Unlogged account when NO spare profiles remain -> immediately marked failed with pool-exhausted reason!
            tab._on_rh_hosted_event({
                "type": "hosted_task_status",
                "client_id": ta["cid"],
                "message": {"batch_id": ta["batch_id"], "status": "failed", "error_code": "NOT_LOGGED_IN", "logged_in": False, "message": "未登录"},
            })
            _pump(app, 30)
            assert ta["status"] == "失败" and "无法继续补位" in ta["result_msg"]
            assert tab.rh_running is True, "Must wait for healthy sibling tb to finish!"
            Path(tb["target_video_path"]).parent.mkdir(parents=True, exist_ok=True)
            Path(tb["target_video_path"]).write_bytes(b"\x00" * 20480)
            tab._on_rh_hosted_event({
                "type": "hosted_task_status",
                "client_id": tb["cid"],
                "message": {"batch_id": tb["batch_id"], "status": "success", "message": "done"},
            })
            _pump(app, 30)
            assert tb["status"] == "完成" and tab.rh_running is False

            # ── Scenario 4: Flow Multi-Task Sibling Protection + Deferred Same-Browser Close & Reopen!
            sched.stop(silent=True)
            tab.stop_rh_wave()
            srv.clients.clear()
            closed_log.clear()
            proj_fl = story_root / "03_Flow同窗双任务保护测试"
            fl_segs = ["EP01_SC01_SEG01_6s_口播A", "EP01_SC01_SEG02_6s_口播B"]
            for sn in fl_segs:
                sd = proj_fl / sn
                sd.mkdir(parents=True)
                _create_dummy_images(sd, 1)
                (sd / "prompt.txt").write_text("Flow 口播测试文本", encoding="utf-8")
                set_story_segment_engine(proj_fl, sn, "flow", duration=6, mode="VIDEO_FRAMES")
            tab.reload_story_projects()
            tab.list_projects.setCurrentRow(2)
            tab._on_project_selected(2)
            _pump(app)

            fl_profs = [
                bm.add_profile({
                    "browser_kind": "brave", "exe_path": r"C:\Fake\brave.exe",
                    "user_data_dir": r"C:\Fake\FL_UD", "profile_dir": f"FL_{i}", "instance_id": f"FC-FLS{i}",
                })
                for i in (1, 2)
            ]
            fl_launched = []

            def fake_launch_flow(p, _url):
                pdir = p["profile_dir"]
                fl_launched.append(pdir)
                srv.clients.append({
                    "client_id": f"cid_{pdir}",
                    "instance_id": p["instance_id"],
                    "instance_name": pdir,
                    "platform": "flow",
                    "secondary_tab": False,
                    "points_known": True,
                    "remaining_points": 50,  # 50 pts fits BOTH 6s tasks (18+18=36pts) on FL_1!
                })
                return True, "ok"

            sched_fl = BrowserWaveScheduler(
                bm, srv, launcher_fn=fake_launch_flow, closer_fn=fake_close, lease_manager=leases, owner_label="🎬 故事视频(Flow)"
            )
            sched_fl.wave_ready.connect(tab._rh_wave_on_ready)
            sched_fl.all_finished.connect(tab._on_rh_wave_all_finished)
            tab._rh_wave_scheduler = sched_fl
            tab._bind_rh_wave_replacement_signals(sched_fl)
            tab._reset_story_task_fail_tracking()
            tab._rh_wave_cfg = {"all_projects": False, "flow_wave_size": 1, "connect_timeout_sec": 5, "auto_close_wave": True}
            tab._story_wave_phases = [{"platform": STORY_PLATFORM_FLOW, "profiles": list(fl_profs)}]
            tab._story_wave_total_phases = 1
            tab.rh_wave_active = True
            tab._start_next_story_wave_phase()

            for _ in range(40):
                if tab.rh_running and len(tab.rh_tasks) == 2:
                    break
                _pump(app, 25)
            assert len(tab.rh_tasks) == 2
            assert tab.rh_tasks[0]["cid"] == "cid_FL_1" and tab.rh_tasks[1]["cid"] == "cid_FL_1"

            # Complete upload -> run_tasks for FL_1 so both tasks enter "生成中"
            up_call = [c for c in srv.rpc_calls if c["action"] == "upload_images" and c["cid"] == "cid_FL_1"][-1]
            tab._on_rh_rpc_response({
                "client_id": "cid_FL_1",
                "message": {"action": "upload_images_response", "success": True, "data": {"upload_id": up_call["params"]["upload_id"]}},
            })
            _pump(app)
            fl_batch = tab.rh_tasks[0]["batch_id"]
            tab._on_rh_rpc_response({
                "client_id": "cid_FL_1",
                "message": {"action": "run_tasks_response", "success": True, "data": {"batch_id": fl_batch}},
            })
            assert tab.rh_tasks[0]["status"] == "生成中" and tab.rh_tasks[1]["status"] == "生成中"

            # Fail ONLY task 0 on FL_1 while sibling task 1 is STILL "生成中" on FL_1!
            tab._on_rh_hosted_event({
                "type": "hosted_task_status",
                "client_id": "cid_FL_1",
                "message": {"batch_id": fl_batch, "task_id": tab.rh_tasks[0]["task_id"], "status": "failed", "message": "Flow 生成失败"},
            })
            _pump(app, 60)

            assert not any(p == "FL_1" for p, _ in closed_log), "FL_1 MUST stay open because sibling task 1 is still generating on it!"
            assert tab.rh_tasks[0]["status"] == "等待关窗重开..."
            assert tab.rh_tasks[1]["cid"] == "cid_FL_1" and tab.rh_tasks[1]["status"] == "生成中"

            # Once sibling task 1 finishes -> FL_1 closes & REOPENS ITSELF to retry task 0!
            Path(tab.rh_tasks[1]["target_video_path"]).parent.mkdir(parents=True, exist_ok=True)
            Path(tab.rh_tasks[1]["target_video_path"]).write_bytes(b"\x00" * 20480)
            tab._on_rh_hosted_event({
                "type": "hosted_task_status",
                "client_id": "cid_FL_1",
                "message": {"batch_id": fl_batch, "task_id": tab.rh_tasks[1]["task_id"], "status": "success"},
            })
            for _ in range(60):
                _pump(app, 25)
                if fl_launched.count("FL_1") >= 2 and tab.rh_tasks[0].get("status") in ("上传参考图中", "待发送", "已发送"):
                    break
            assert any(p == "FL_1" for p, _ in closed_log), "FL_1 must close once sibling finishes!"
            assert fl_launched.count("FL_1") == 2, f"FL_1 must reopen itself to retry task 0: {fl_launched}"
            assert tab.rh_tasks[0]["cid"] == "cid_FL_1"

            sched_fl.stop(silent=True)
        finally:
            tab.cleanup()
            tab.close()

    print("PASS - Test 6: same-browser close-reopen 1x retry, 2nd-fail skip + slot advance, not-logged-in free chaining & Flow sibling guard")


def test_7_concurrent_h3_and_flow_waves_parallel_execution(app):
    """RunningHub H3 (正片) and Google Flow (口播) launch and execute waves CONCURRENTLY without waiting for each other."""
    from models.browser_manager_model import BrowserManagerModel
    from services.browser_launcher import BrowserProfileLeaseManager, BrowserWaveScheduler

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws_dir = tmp_path / "ws"
        ws_dir.mkdir(parents=True)
        cm = ConfigManager(ws_dir)
        story_root = tmp_path / "stories"
        cm.story_root_dir = str(story_root)
        cm.save()

        proj_dir = story_root / "01_双平台并发测试"
        rh_segs = ["EP01_SC01_SEG01_10s_正片一", "EP01_SC01_SEG02_10s_正片二"]
        fl_segs = ["EP01_SC02_SEG03_6s_口播一", "EP01_SC02_SEG04_6s_口播二"]
        for sn in rh_segs:
            sd = proj_dir / sn
            sd.mkdir(parents=True)
            _create_dummy_images(sd, 2)
            (sd / "prompt.txt").write_text(f"H3 正片 {sn} @image1", encoding="utf-8")
        for sn in fl_segs:
            sd = proj_dir / sn
            sd.mkdir(parents=True)
            _create_dummy_images(sd, 1)
            (sd / "prompt.txt").write_text(f"Flow 口播 {sn}", encoding="utf-8")
            set_story_segment_engine(proj_dir, sn, "flow", duration=6, mode="VIDEO_FRAMES")

        bm = BrowserManagerModel(ws_dir)
        bm.defaults["launch_stagger_sec"] = 0.01
        rh_profs = [
            bm.add_profile({
                "browser_kind": "brave", "exe_path": r"C:\Fake\brave.exe",
                "user_data_dir": r"C:\Fake\PAR_RH", "profile_dir": f"PAR_RH_{i}", "instance_id": f"FC-PRH{i}", "group": "RH组",
            })
            for i in (1, 2, 3)
        ]
        fl_profs = [
            bm.add_profile({
                "browser_kind": "brave", "exe_path": r"C:\Fake\brave.exe",
                "user_data_dir": r"C:\Fake\PAR_FL", "profile_dir": f"PAR_FL_{i}", "instance_id": f"FC-PFL{i}", "group": "Flow组",
            })
            for i in (1, 2)
        ]

        srv = FakePluginServer([])
        closed_log = []

        rh_launched = []

        def fake_launch_rh(p, _url):
            rh_launched.append(p["profile_dir"])
            srv.clients.append({
                "client_id": f"cid_{p['profile_dir']}",
                "instance_id": p["instance_id"],
                "instance_name": p["profile_dir"],
                "platform": "runninghub",
                "secondary_tab": False,
                "logged_in": True,
                "free_quota_available": True,
            })
            return True, "ok"

        def fake_launch_fl(p, _url):
            srv.clients.append({
                "client_id": f"cid_{p['profile_dir']}",
                "instance_id": p["instance_id"],
                "instance_name": p["profile_dir"],
                "platform": "flow",
                "secondary_tab": False,
                "points_known": True,
                "remaining_points": 50,
            })
            return True, "ok"

        def fake_close(p, _srv, cid):
            closed_log.append((p["profile_dir"], cid))
            srv.clients = [c for c in srv.clients if c["client_id"] != cid and c.get("instance_id") != p["instance_id"]]
            return True, "closed"

        mw = MagicMock()
        mw.browser_manager_model = bm
        mw.browser_manager_tab = FakeBrowserManagerTab(bm)

        tab = StoryVideoTabWidget(srv, cm, mw)
        tab._reopen_cooldown_sec = 0.03
        try:
            tab.reload_story_projects()
            _pump(app)

            leases = BrowserProfileLeaseManager()
            sched_rh = BrowserWaveScheduler(
                bm, srv, launcher_fn=fake_launch_rh, closer_fn=fake_close, lease_manager=leases, owner_label="🎬 故事视频(RH)"
            )
            sched_fl = BrowserWaveScheduler(
                bm, srv, launcher_fn=fake_launch_fl, closer_fn=fake_close, lease_manager=leases, owner_label="🎬 故事视频(Flow)"
            )
            sched_rh.status_changed.connect(lambda txt: tab._update_dual_wave_status(STORY_PLATFORM_RUNNINGHUB, txt))
            sched_rh.wave_ready.connect(lambda wi, tw, cids, wps: tab._on_platform_wave_ready(STORY_PLATFORM_RUNNINGHUB, wi, tw, cids, wps))
            sched_rh.all_finished.connect(lambda ok, s: tab._on_platform_wave_all_finished(STORY_PLATFORM_RUNNINGHUB, ok, s))
            sched_fl.status_changed.connect(lambda txt: tab._update_dual_wave_status(STORY_PLATFORM_FLOW, txt))
            sched_fl.wave_ready.connect(lambda wi, tw, cids, wps: tab._on_platform_wave_ready(STORY_PLATFORM_FLOW, wi, tw, cids, wps))
            sched_fl.all_finished.connect(lambda ok, s: tab._on_platform_wave_all_finished(STORY_PLATFORM_FLOW, ok, s))
            tab._rh_wave_scheduler = sched_rh
            tab._flow_wave_scheduler = sched_fl
            tab._bind_rh_wave_replacement_signals(sched_rh)
            tab._bind_rh_wave_replacement_signals(sched_fl)

            # Launch BOTH H3 and Flow concurrently!
            tab._reset_story_task_fail_tracking()
            tab._rh_wave_cfg = {
                "all_projects": False,
                "rh_wave_size": 2,
                "flow_wave_size": 1,
                "connect_timeout_sec": 5,
                "auto_close_wave": True,
            }
            tab.rh_wave_active = True
            tab._start_parallel_story_wave_phases([
                {"platform": STORY_PLATFORM_RUNNINGHUB, "profiles": list(rh_profs)},
                {"platform": STORY_PLATFORM_FLOW, "profiles": list(fl_profs)},
            ])

            # 1) Verify BOTH schedulers are active simultaneously!
            assert sched_rh.is_active() and sched_fl.is_active(), "H3 and Flow schedulers MUST run simultaneously!"
            assert tab._story_wave_active_platforms == {STORY_PLATFORM_RUNNINGHUB, STORY_PLATFORM_FLOW}

            # Wait for Flow points ready (immediate) & RH wave connect -> allocate RH immediately without waiting 2.5s
            for _ in range(50):
                if len(tab._rh_wave_ready_cids) == 2 and any(t.get("platform") == STORY_PLATFORM_FLOW for t in tab.rh_tasks):
                    break
                _pump(app, 25)
            assert any(t.get("platform") == STORY_PLATFORM_FLOW for t in tab.rh_tasks), "Flow must allocate & start immediately while H3 is connecting!"
            tab._rh_wave_allocate_and_run(1, 1, platform=STORY_PLATFORM_RUNNINGHUB)
            _pump(app)

            # 2) Verify BOTH H3 (2 tasks) and Flow (2 tasks) coexist in tab.rh_tasks simultaneously (ZERO clobbering!)
            rh_tasks = [t for t in tab.rh_tasks if t.get("platform") == STORY_PLATFORM_RUNNINGHUB]
            fl_tasks = [t for t in tab.rh_tasks if t.get("platform") == STORY_PLATFORM_FLOW]
            assert len(rh_tasks) == 2 and len(fl_tasks) == 2, f"Expected 2 RH + 2 Flow concurrently, got {len(rh_tasks)} + {len(fl_tasks)}"

            # Advance H3 tasks to "生成中"
            for _ in range(10):
                tab._dispatch_next_rh_task()
                sent_rh = [t for t in rh_tasks if t.get("status") == "已发送" and t.get("batch_id")]
                if not sent_rh:
                    break
                for t in sent_rh:
                    tab._on_rh_hosted_event({
                        "type": "hosted_task_status",
                        "client_id": t["cid"],
                        "message": {"batch_id": t["batch_id"], "status": "submitted", "message": "云端生成中"},
                    })
                _pump(app, 20)
            assert all(t["status"] == "生成中" for t in rh_tasks)

            # 3) Complete Flow tasks FIRST while H3 tasks are STILL "生成中"!
            up_call = [c for c in srv.rpc_calls if c["action"] == "upload_images" and c["cid"] == "cid_PAR_FL_1"][-1]
            tab._on_rh_rpc_response({
                "client_id": "cid_PAR_FL_1",
                "message": {"action": "upload_images_response", "success": True, "data": {"upload_id": up_call["params"]["upload_id"]}},
            })
            _pump(app)
            fl_batch = fl_tasks[0]["batch_id"]
            tab._on_rh_rpc_response({
                "client_id": "cid_PAR_FL_1",
                "message": {"action": "run_tasks_response", "success": True, "data": {"batch_id": fl_batch}},
            })
            for ft in fl_tasks:
                tp = Path(ft["target_video_path"])
                tp.parent.mkdir(parents=True, exist_ok=True)
                tp.write_bytes(b"\x00" * 20480)
                tab._on_rh_hosted_event({
                    "type": "hosted_task_status",
                    "client_id": "cid_PAR_FL_1",
                    "message": {"batch_id": fl_batch, "task_id": ft["task_id"], "status": "success", "message": "done"},
                })
            _pump(app, 40)
            assert all(t["status"] == "完成" for t in fl_tasks)
            # Trigger Flow close right away (instead of waiting 1.5s timer) -> Flow closes & finishes WHILE H3 stays running!
            tab._refresh_story_flow_wave_points_then_close(stop_after_close=True)
            # Mark Flow client points updated so post-wave refresh finishes immediately
            fl_c = srv.get_client("cid_PAR_FL_1")
            if fl_c:
                fl_c["points_updated_at"] = 9999999999.0
            tab._poll_story_post_wave_points_refresh()
            if sched_fl.state == sched_fl.CLOSING_WAVE:
                sched_fl._cooldown_timer.stop()
                sched_fl._after_wave_cooldown()
            for _ in range(40):
                if STORY_PLATFORM_FLOW not in tab._story_wave_active_platforms:
                    break
                _pump(app, 25)

            assert any(p == "PAR_FL_1" for p, _ in closed_log), "Flow Wave must close its browser immediately upon finishing!"
            assert STORY_PLATFORM_FLOW not in tab._story_wave_active_platforms
            assert STORY_PLATFORM_RUNNINGHUB in tab._story_wave_active_platforms
            assert tab.rh_wave_active is True and tab.rh_running is True, "H3 must keep running after Flow finishes!"
            assert all(t["status"] == "生成中" for t in rh_tasks), "H3 tasks must remain untouched while Flow finishes!"

            # 4) Even AFTER Flow finishes, an H3 failure still closes & reopens PAR_RH_2 cleanly!
            t_rh2 = rh_tasks[1]
            orig_rh2_dir = t_rh2["cid"].replace("cid_", "")
            tab._on_rh_hosted_event({
                "type": "hosted_task_status",
                "client_id": t_rh2["cid"],
                "message": {"batch_id": t_rh2["batch_id"], "status": "failed", "message": "算力波动"},
            })
            for _ in range(60):
                _pump(app, 25)
                if rh_launched.count(orig_rh2_dir) >= 2 and t_rh2.get("status") in ("待发送", "已发送"):
                    break
            assert any(p == orig_rh2_dir for p, _ in closed_log), f"{orig_rh2_dir} must close on fail!"
            assert rh_launched.count(orig_rh2_dir) == 2, f"{orig_rh2_dir} must reopen itself: {rh_launched}"
            assert t_rh2["cid"] == f"cid_{orig_rh2_dir}"

            # Complete both H3 tasks -> entire dual-platform run finishes cleanly!
            tab._dispatch_next_rh_task()
            for rt in rh_tasks:
                tp = Path(rt["target_video_path"])
                tp.parent.mkdir(parents=True, exist_ok=True)
                tp.write_bytes(b"\x00" * 20480)
                tab._on_rh_hosted_event({
                    "type": "hosted_task_status",
                    "client_id": rt["cid"],
                    "message": {"batch_id": rt["batch_id"], "status": "success", "message": "done"},
                })
            _pump(app, 40)
            assert tab.rh_running is False
            sched_rh.notify_wave_tasks_done(stop_after_close=True)
            if sched_rh.state == sched_rh.CLOSING_WAVE:
                sched_rh._cooldown_timer.stop()
                sched_rh._after_wave_cooldown()
            for _ in range(40):
                if not tab.rh_wave_active:
                    break
                _pump(app, 25)
            assert tab.rh_wave_active is False
        finally:
            tab.cleanup()
            tab.close()

    print("PASS - Test 7: Concurrent RunningHub H3 + Google Flow parallel waves (no waiting, independent close, zero clobbering)")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_constraints_and_points_allocator()
    test_2_meta_persistence_and_payloads()
    test_3_ui_hosting_flow_upload_and_wave(app)
    test_4_v169_review_tags_split_waves_flow_cap_and_fixed_adopt(app)
    test_5_v1610_batch_dedup_rework_brief(app)
    test_6_immediate_failover_3_strike_quarantine_and_pool_exhaustion(app)
    test_7_concurrent_h3_and_flow_waves_parallel_execution(app)
    print("\nALL DUAL-ENGINE STORY VIDEO TESTS PASSED.")


if __name__ == "__main__":
    main()
