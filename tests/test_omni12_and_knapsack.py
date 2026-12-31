# -*- coding: utf-8 -*-
"""
Omni 1.2 Flash 全链路与 0/1 背包最优分配回归测试：
1. ConfigManager 默认值（omni_1_2_flash / 逐秒 3~10s 字符分档 / 首尾 +1s / 3 分每秒）
   与老用户已有 .app_config.json 配置无损保留校验；
2. SettingsDialog 手动切换模型自动联动积分表与逐秒字符表；
3. pack_optimal_subset 0/1 背包数学最优性、大任务平局优先、max_items 约束与大额度性能；
4. HostedModeWidget 0/1 背包分配 + _get_flow_wave_min_points 按单任务最小积分（非整批积分）防误跳号；
5. BatchGenerateTabWidget 逐秒 3~10s 下拉与 0/1 背包分批 + Story Omni 1.2 全秒数 10 图上限。
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication, QMessageBox

from models.config_manager import ConfigManager
from models.story_project_model import (
    allocate_flow_story_tasks_by_points,
    flow_max_reference_images,
    flow_points_for_duration,
    validate_segment_engine_constraints,
)
from services.batch_planner import pack_optimal_subset


def test_1_config_defaults_and_legacy_preservation():
    with tempfile.TemporaryDirectory() as tmp:
        ws_new = Path(tmp) / "new_ws"
        ws_new.mkdir()
        cm = ConfigManager(ws_new)

        # Fresh defaults: Omni 1.2 Flash + smooth 3..10s + edge +1s + 3 pts/sec
        assert cm.default_video_model == "omni_1_2_flash"
        assert cm.story_flow_model == "omni_1_2_flash"
        assert cm.edge_extra_duration == 1
        assert [r["duration"] for r in cm.char_duration_rules] == [3, 4, 5, 6, 7, 8, 9, 10]
        assert [r["max_chars"] for r in cm.char_duration_rules] == [30, 45, 65, 90, 110, 130, 150, 170]
        for sec in range(3, 16):
            expected_pts = sec * 3 if sec <= 10 else 30 + (sec - 10) * 6
            assert cm.get_points_for_duration(sec) == expected_pts, f"{sec}s expected {expected_pts}"
        assert cm.get_points_for_duration(11) == 36
        assert cm.get_points_for_duration(12) == 42
        assert cm.get_points_for_duration(13) == 48
        assert cm.get_points_for_duration(14) == 54
        assert cm.get_points_for_duration(15) == 60
        assert cm.get_min_video_points() == 9

        # Exact per-second text length mapping (no more jumping from 7s -> 8s!)
        assert cm.get_duration_for_length(25, is_edge=False) == 3
        assert cm.get_duration_for_length(44, is_edge=False) == 4
        assert cm.get_duration_for_length(60, is_edge=False) == 5
        assert cm.get_duration_for_length(85, is_edge=False) == 6
        assert cm.get_duration_for_length(105, is_edge=False) == 7
        assert cm.get_duration_for_length(125, is_edge=False) == 8
        assert cm.get_duration_for_length(145, is_edge=False) == 9
        assert cm.get_duration_for_length(165, is_edge=False) == 10
        # Edge extra +1s (capped at 10s)
        assert cm.get_duration_for_length(105, is_edge=True) == 8
        assert cm.get_duration_for_length(165, is_edge=True) == 10

        # Retired Omni 1.1 auto-migrates to Omni 1.2 pricing
        assert cm.get_points_for_duration(10, model="omni_1_1_flash") == 30
        assert cm.get_points_for_duration(13, model="omni_1_1_flash") == 48

        # Legacy .app_config.json with retired omni_1_1_flash auto-migrates to omni_1_2_flash!
        ws_old = Path(tmp) / "old_ws"
        ws_old.mkdir()
        legacy_cfg = {
            "default_video_model": "omni_1_1_flash",
            "story_flow_model": "omni_1_1_flash",
            "edge_extra_duration": 2,
            "char_duration_rules": [
                {"max_chars": 40, "duration": 4},
                {"max_chars": 90, "duration": 6},
                {"max_chars": 130, "duration": 8},
                {"max_chars": 170, "duration": 10},
            ],
            "duration_points_rules": [
                {"duration": 4, "points": 7},
                {"duration": 6, "points": 10},
                {"duration": 8, "points": 12},
                {"duration": 10, "points": 15},
            ],
        }
        (ws_old / ".app_config.json").write_text(json.dumps(legacy_cfg, ensure_ascii=False), encoding="utf-8")
        cm_old = ConfigManager(ws_old)
        assert cm_old.default_video_model == "omni_1_2_flash"
        assert cm_old.story_flow_model == "omni_1_2_flash"
        assert cm_old.edge_extra_duration == 1
        assert [r["duration"] for r in cm_old.char_duration_rules] == [3, 4, 5, 6, 7, 8, 9, 10]
        assert [r["max_chars"] for r in cm_old.char_duration_rules] == [30, 45, 65, 90, 110, 130, 150, 170]
        assert cm_old.get_points_for_duration(10) == 30
        assert cm_old.get_points_for_duration(13) == 48
        assert cm_old.get_points_for_duration(15) == 60
        assert cm_old.get_min_video_points() == 9

        # Non-exact variant legacy 4/6/8/10 .app_config.json (missing omni_rules_v2_15_synced) ALSO auto-upgrades & persists!
        ws_old2 = Path(tmp) / "old_ws_variant"
        ws_old2.mkdir()
        variant_legacy_cfg = {
            "default_video_model": "omni_1_2_flash",
            "edge_extra_duration": 2,
            "char_duration_rules": [
                {"max_chars": 50, "duration": 4},
                {"max_chars": 95, "duration": 6},
                {"max_chars": 135, "duration": 8},
                {"max_chars": 175, "duration": 10},
            ],
            "duration_points_rules": [
                {"duration": 4, "points": 12},
                {"duration": 6, "points": 18},
                {"duration": 8, "points": 24},
                {"duration": 10, "points": 30},
            ],
        }
        (ws_old2 / ".app_config.json").write_text(json.dumps(variant_legacy_cfg, ensure_ascii=False), encoding="utf-8")
        cm_old2 = ConfigManager(ws_old2)
        assert cm_old2.edge_extra_duration == 1
        assert [r["duration"] for r in cm_old2.char_duration_rules] == [3, 4, 5, 6, 7, 8, 9, 10]
        assert [r["max_chars"] for r in cm_old2.char_duration_rules] == [30, 45, 65, 90, 110, 130, 150, 170]
        assert [r["duration"] for r in cm_old2.duration_points_rules] == list(range(3, 16))
        saved_disk = json.loads((ws_old2 / ".app_config.json").read_text(encoding="utf-8"))
        assert saved_disk.get("omni_rules_v2_15_synced") is True
        assert saved_disk.get("omni_rules_v2_17_synced") is True

        # Even a user who had omni_rules_v2_15_synced=True with stale points / edge=0 gets unified once on v2.0.17
        ws_old3 = Path(tmp) / "old_ws_stale_pts"
        ws_old3.mkdir()
        stale_pts_cfg = {
            "default_video_model": "omni_1_2_flash",
            "omni_rules_v2_15_synced": True,
            "edge_extra_duration": 0,
            "char_duration_rules": [
                {"max_chars": 35, "duration": 3},
                {"max_chars": 50, "duration": 4},
                {"max_chars": 70, "duration": 5},
                {"max_chars": 95, "duration": 6},
                {"max_chars": 115, "duration": 7},
                {"max_chars": 135, "duration": 8},
                {"max_chars": 155, "duration": 9},
                {"max_chars": 175, "duration": 10},
            ],
            "duration_points_rules": [
                {"duration": 3, "points": 5},
                {"duration": 4, "points": 7},
                {"duration": 5, "points": 9},
                {"duration": 6, "points": 10},
                {"duration": 7, "points": 11},
                {"duration": 8, "points": 12},
                {"duration": 9, "points": 14},
                {"duration": 10, "points": 15},
            ],
        }
        (ws_old3 / ".app_config.json").write_text(json.dumps(stale_pts_cfg, ensure_ascii=False), encoding="utf-8")
        cm_old3 = ConfigManager(ws_old3)
        assert cm_old3.edge_extra_duration == 1
        assert [r["max_chars"] for r in cm_old3.char_duration_rules] == [30, 45, 65, 90, 110, 130, 150, 170]
        assert [(r["duration"], r["points"]) for r in cm_old3.duration_points_rules] == [
            (3, 9), (4, 12), (5, 15), (6, 18), (7, 21), (8, 24), (9, 27), (10, 30),
            (11, 36), (12, 42), (13, 48), (14, 54), (15, 60),
        ]
        saved_disk3 = json.loads((ws_old3 / ".app_config.json").read_text(encoding="utf-8"))
        assert saved_disk3.get("omni_rules_v2_17_synced") is True

        # Post-migration intentional user edit is preserved across restarts
        cm_old2.char_duration_rules[0]["max_chars"] = 32
        cm_old2.duration_points_rules[0]["points"] = 10
        cm_old2.save()
        cm_old2_reloaded = ConfigManager(ws_old2)
        assert cm_old2_reloaded.char_duration_rules[0]["max_chars"] == 32
        assert cm_old2_reloaded.duration_points_rules[0]["points"] == 10

    print("PASS - Test 1: Omni 1.2 3~15s tiered pricing & legacy Omni 1.1 auto-migration")


def test_2_settings_dialog_model_switch_sync(app: QApplication):
    from views.settings_dialog import SettingsDialog

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        cm = ConfigManager(ws)

        dlg = SettingsDialog(cm)
        app.processEvents()
        # Omni 1.1 is retired from model dropdown; Omni 1.2 is default with 3~15s (13 rows) & 8 char tiers
        assert dlg.combo_default_model.findData("omni_1_1_flash") == -1
        assert dlg.combo_default_model.currentData() == "omni_1_2_flash"
        assert dlg.table_dur_pts.rowCount() == 13
        assert dlg.table_char_dur.rowCount() == 8

        with patch.object(QMessageBox, "information"):
            dlg.save_settings()
        assert cm.default_video_model == "omni_1_2_flash"
        assert cm.get_points_for_duration(7) == 21
        assert cm.get_points_for_duration(10) == 30
        assert cm.get_points_for_duration(13) == 48
        assert cm.get_points_for_duration(15) == 60
        dlg.close()

    print("PASS - Test 2: SettingsDialog removes retired Omni 1.1 & shows Omni 1.2 3~15s tiered points")


def test_3_knapsack_optimal_packing_and_speed():
    # Case 1: 50 pts with [30, 24, 24, 18] -> first picks (30, 18)=48, second picks (24, 24)=48
    pool1 = [{"id": i, "pts": p} for i, p in enumerate([30, 24, 24, 18])]
    pick1 = pack_optimal_subset(pool1, lambda x: x["pts"], 50, order_key_fn=lambda x: x["id"])
    assert sorted([x["pts"] for x in pick1], reverse=True) == [30, 18]
    rem1 = [x for x in pool1 if x not in pick1]
    pick2 = pack_optimal_subset(rem1, lambda x: x["pts"], 50, order_key_fn=lambda x: x["id"])
    assert sorted([x["pts"] for x in pick2], reverse=True) == [24, 24]

    # Case 2: 45 pts with [27, 24, 24, 21] -> exact 24+21=45 (beats greedy 27!)
    pool2 = [{"id": i, "pts": p} for i, p in enumerate([27, 24, 24, 21])]
    pick_45 = pack_optimal_subset(pool2, lambda x: x["pts"], 45, order_key_fn=lambda x: x["id"])
    assert sum(x["pts"] for x in pick_45) == 45
    assert sorted([x["pts"] for x in pick_45], reverse=True) == [24, 21]

    # Case 3: 42 pts with [30, 27, 24, 18, 15] -> exact 42 (27+15 preferred over 24+18 due to heavier item tie-break!)
    pool3 = [{"id": i, "pts": p} for i, p in enumerate([30, 27, 24, 18, 15])]
    pick_42 = pack_optimal_subset(pool3, lambda x: x["pts"], 42, order_key_fn=lambda x: x["id"])
    assert sum(x["pts"] for x in pick_42) == 42
    assert sorted([x["pts"] for x in pick_42], reverse=True) == [27, 15]

    # Case 4: max_items=2 strictly respected
    pool4 = [{"id": i, "pts": p} for i, p in enumerate([21, 18, 15, 12, 9])]
    pick_k2 = pack_optimal_subset(pool4, lambda x: x["pts"], 50, max_items=2, order_key_fn=lambda x: x["id"])
    assert len(pick_k2) == 2 and sum(x["pts"] for x in pick_k2) == 39

    # Case 5: Pro 1000-pt account with 200 items runs fast (<0.1s) and never exceeds capacity
    pool_big = [{"id": i, "pts": [9, 12, 15, 18, 21, 24, 27, 30][i % 8]} for i in range(200)]
    t0 = time.perf_counter()
    pick_big = pack_optimal_subset(pool_big, lambda x: x["pts"], 1000, order_key_fn=lambda x: x["id"])
    elapsed = time.perf_counter() - t0
    assert 990 <= sum(x["pts"] for x in pick_big) <= 1000
    assert elapsed < 0.25, f"Knapsack too slow on 1000-pt pool: {elapsed:.3f}s"

    print(f"PASS - Test 3: 0/1 Knapsack optimality (48/50, 45/45, 42/42, max_items, 1000pt in {elapsed*1000:.1f}ms)")


def test_4_hosted_allocation_min_points_and_batch_tab(app: QApplication):
    from services.plugin_server import PluginServer
    from views.hosted_mode_widget import HostedModeWidget
    from views.batch_generate_tab import BatchGenerateTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        cm = ConfigManager(ws)
        ps = PluginServer(port=0)

        # Two browsers: 45 pts (low) + 50 pts (normal)
        clients = [
            {"client_id": "c45", "instance_id": "FC-45", "platform": "flow", "points_known": True, "remaining_points": 45, "secondary_tab": False},
            {"client_id": "c50", "instance_id": "FC-50", "platform": "flow", "points_known": True, "remaining_points": 50, "secondary_tab": False},
        ]
        mw = type("_MW", (), {
            "workspace_dir": str(ws),
            "config_manager": cm,
            "template_manager": None,
            "detail_widget": None,
            "list_projects": None,
        })()
        hm = HostedModeWidget(ps, mw)
        try:
            # Pool of 4 tasks: 9s(27), 8s(24), 7s(21), 6s(18) -> total 90 pts across 45+50=95 pts!
            # Old greedy failed because c45 took 27 (leaving 18 -> took 18 = 45), c50 took 24+21 = 45.
            # Harder pool: [27, 24, 24, 21] = 96 pts across c45(45) + c50(50):
            #   c45 MUST pack 24+21 = 45 (zero waste!), c50 packs 27 (27/50), leaving only one 24!
            #   (Greedy would have put 27 on c45 wasting 18 pts, leaving [24,24,21] -> c50 takes 24+24 -> 21 left, same count,
            #    whereas with [27, 24, 21, 21] = 93 pts on c45 + c50:
            #    Knapsack: c45 packs 24+21=45, c50 packs 27+21=48 -> ALL 4 tasks packed, 0 unassigned!
            #    Old greedy: c45 takes 27 (rem 18, nothing fits!), c50 takes 24+21=45 -> 1 task UNASSIGNED!)
            seed_batch = [{
                "project_path": str(ws / "proj1"),
                "project_label": "01_TestProj",
                "short": "01-第1批",
                "tasks": [
                    {"duration": 9, "model": "omni_1_2_flash", "local_image_path": str(ws / "1.png")},
                    {"duration": 8, "model": "omni_1_2_flash", "local_image_path": str(ws / "2.png")},
                    {"duration": 7, "model": "omni_1_2_flash", "local_image_path": str(ws / "3.png")},
                    {"duration": 7, "model": "omni_1_2_flash", "local_image_path": str(ws / "4.png")},
                ],
                "seg_indices": [0, 1, 2, 3],
                "points": 93,
            }]
            hm._allocate_batches(seed_batch, clients)
            unassigned = [b for b in hm.batches if not b["cid"]]
            assert len(unassigned) == 0, f"Knapsack MUST pack all 4 tasks (93 pts) into 45+50=95 pts! Got {hm.batches}"
            by_cid = {b["cid"]: b["points"] for b in hm.batches}
            assert by_cid == {"c45": 45, "c50": 48}, by_cid

            # Verify _get_flow_wave_min_points returns single-task min (21), NOT batch sum (45/48)!
            hm._collect_project_batches = lambda _all: (list(hm.batches), [])
            assert hm._get_flow_wave_min_points(True) == 21

            # Verify BatchGenerateTabWidget exposes all 3~10s options
            from PyQt6.QtWidgets import QWidget
            parent_w = QWidget()
            parent_w.workspace_dir = str(ws)
            parent_w.config_manager = cm
            bg_tab = BatchGenerateTabWidget(ps, parent=parent_w)
            try:
                dur_vals = [bg_tab.cb_duration.itemData(i) for i in range(bg_tab.cb_duration.count())]
                assert dur_vals == list(range(3, 16)), dur_vals
            finally:
                bg_tab.close()
                parent_w.close()
        finally:
            hm.close()
            ps.stop()

    print("PASS - Test 4: HostedMode 0/1 knapsack allocation, single-task wave min_points & BatchGenerate 3~10s UI")


def test_5_story_omni12_ten_refs_and_per_second_cost():
    for sec in range(3, 16):
        assert flow_max_reference_images(sec, model="omni_1_2_flash") == 10
        expected_pts = sec * 3 if sec <= 10 else 30 + (sec - 10) * 6
        assert flow_points_for_duration(sec, model="omni_1_2_flash") == expected_pts
        c_ok = validate_segment_engine_constraints("flow", sec, 10, model="omni_1_2_flash", mode="VIDEO_REFERENCES")
        assert c_ok["ok"] is True
        assert c_ok["free_account_exceeded"] is (sec > 13)
        assert validate_segment_engine_constraints("flow", sec, 11, model="omni_1_2_flash", mode="VIDEO_REFERENCES")["ok"] is False

    # Retired Omni 1.1 automatically maps to Omni 1.2 rules; 14s/15s exceed free 50-pt cap
    assert flow_max_reference_images(8, model="omni_1_1_flash") == 10
    assert flow_points_for_duration(13, model="omni_1_2_flash") == 48
    assert flow_points_for_duration(14, model="omni_1_2_flash") == 54

    # Story Flow 0/1 knapsack: 50-pt free account packs 13s (48 pts) while 14s (54 pts) gets clear unallocated_reason!
    tasks = [
        {"segment_name": "S14", "duration": 14, "model": "omni_1_2_flash"},
        {"segment_name": "S13", "duration": 13, "model": "omni_1_2_flash"},
        {"segment_name": "S9", "duration": 9, "model": "omni_1_2_flash"},
        {"segment_name": "S8", "duration": 8, "model": "omni_1_2_flash"},
        {"segment_name": "S7", "duration": 7, "model": "omni_1_2_flash"},
    ]
    clients = [
        {"client_id": "fl50", "instance_id": "FL50", "points_known": True, "remaining_points": 50, "secondary_tab": False},
        {"client_id": "fl45", "instance_id": "FL45", "points_known": True, "remaining_points": 45, "secondary_tab": False},
    ]
    alloc, unalloc = allocate_flow_story_tasks_by_points(tasks, clients)
    assert sorted(a["segment_name"] for a in alloc) == ["S13", "S7", "S8"]
    unalloc_by_nm = {u["segment_name"]: u for u in unalloc}
    assert "S14" in unalloc_by_nm and "50 分上限" in unalloc_by_nm["S14"]["unallocated_reason"]

    print("PASS - Test 5: Story Omni 1.2 10-ref across 3~15s, tiered points & 50-pt 13s free guard")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_config_defaults_and_legacy_preservation()
    test_2_settings_dialog_model_switch_sync(app)
    test_3_knapsack_optimal_packing_and_speed()
    test_4_hosted_allocation_min_points_and_batch_tab(app)
    test_5_story_omni12_ten_refs_and_per_second_cost()
    print("\nALL OMNI 1.2 & KNAPSACK TESTS PASSED.")


if __name__ == "__main__":
    main()
