# -*- coding: utf-8 -*-
"""
Regression & feature verification tests for:
1. Veo 3.1 - Lite (4s/6s/8s discrete durations, flat 5 points -> 10 tasks per 50-pt account)
   and Veo 3.1 - Lite [Lower Priority] (4s/6s/8s, 0 points Ultra free);
2. Per-model segmentation (TextProcessor + ConfigManager + SettingsDialog switching & 0-pt save);
3. Knapsack / Hosted Mode allocation packing 10 tasks onto one 50-pt account under Veo 3.1 Lite
   and cleanly batching 0-pt Ultra free tasks;
4. Per-project Google Flow Ingredients Voice selection + Custom Voice Library + JSON export
   (ProjectModel, ProjectDetailWidget, FlowVoiceManagerDialog, batch_planner, BatchGenerateTabWidget).
"""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication, QMessageBox

from models.config_manager import ConfigManager
from models.project_model import ProjectModel
from models.template_manager import TemplateManager
from services.batch_planner import compute_project_batches
from services.text_processor import TextProcessor


def test_1_veo_lite_config_segmentation_and_points():
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        cm = ConfigManager(ws)

        # Default is Omni 1.2 Flash
        assert cm.default_video_model == "omni_1_2_flash"
        # Non-Ultra Veo 3.1 - Lite: fixed 8s, 10 pts (5 tasks per 50-pt account)
        assert cm.get_points_for_duration(4, model="veo_3_1_lite") == 10
        assert cm.get_points_for_duration(6, model="veo_3_1_lite") == 10
        assert cm.get_points_for_duration(8, model="veo_3_1_lite") == 10
        assert cm.get_min_video_points(model="veo_3_1_lite") == 10
        assert cm.supported_durations_for_model("veo_3_1_lite") == [8]
        # Ultra Veo 3.1 - Lite: 4/6/8s, flat 5 pts (10 tasks per 50-pt account)
        assert cm.get_points_for_duration(4, model="veo_3_1_lite_ultra") == 5
        assert cm.get_points_for_duration(6, model="veo_3_1_lite_ultra") == 5
        assert cm.get_points_for_duration(8, model="veo_3_1_lite_ultra") == 5
        assert cm.get_min_video_points(model="veo_3_1_lite_ultra") == 5
        assert cm.supported_durations_for_model("veo_3_1_lite_ultra") == [4, 6, 8]
        # Ultra Free Veo 3.1 - Lite [Lower Priority]: 4/6/8s, 0 pts
        assert cm.get_points_for_duration(8, model="veo_3_1_lite_low_priority") == 0
        assert cm.get_min_video_points(model="veo_3_1_lite_low_priority") == 0
        assert cm.supported_durations_for_model("veo_3_1_lite_low_priority") == [4, 6, 8]

        # 1A: Switch active model to Non-Ultra Veo 3.1 - Lite (fixed 8s, 10 pts)
        cm.default_video_model = "veo_3_1_lite"
        cm.char_duration_rules = ConfigManager.default_char_rules_for_model("veo_3_1_lite")
        cm.duration_points_rules = ConfigManager.default_points_rules_for_model("veo_3_1_lite")
        cm.save()

        assert cm.get_max_chars() == 130
        assert cm.get_min_video_points() == 10
        for length in (20, 45, 46, 90, 91, 130, 160):
            assert cm.get_duration_for_length(length, is_edge=False) == 8
            assert cm.get_duration_for_length(length, is_edge=True) == 8
            assert cm.get_points_for_duration(8) == 10
        assert cm.get_duration_label(135, is_edge=False) == "超时 (>8s)"

        long_es = (
            "Hoy quiero compartir contigo una historia real que transformo por completo mi manera de ver la vida cada manana. "
            "Cuando las puertas parecen cerrarse y nadie responde a tus llamadas, recuerda que siempre existe una nueva oportunidad esperando. "
            "No te rindas jamas aunque el camino sea dificil y las dudas intenten detener tus pasos hacia tus suenos mas grandes. "
            "Respira profundo, confia en tu proceso y da hoy ese primer paso valiente que cambiara tu destino para siempre."
        )
        segs_fixed = TextProcessor.segment_spanish_text(long_es, cm)
        assert len(segs_fixed) >= 3
        for s in segs_fixed:
            assert s["duration"] == 8, f"Non-Ultra Veo Lite must always assign fixed 8s: {s}"
            assert s["length"] <= 130

        # Reloading saved Non-Ultra Veo 3.1 Lite config preserves fixed 8s & 10 pts
        cm_fixed_reload = ConfigManager(ws)
        assert cm_fixed_reload.default_video_model == "veo_3_1_lite"
        assert [r["duration"] for r in cm_fixed_reload.get_char_duration_rules()] == [8]
        assert cm_fixed_reload.get_points_for_duration(8) == 10

        # 1B: Switch active model to Ultra Veo 3.1 - Lite (4/6/8s, 5 pts)
        cm.default_video_model = "veo_3_1_lite_ultra"
        cm.char_duration_rules = ConfigManager.default_char_rules_for_model("veo_3_1_lite_ultra")
        cm.duration_points_rules = ConfigManager.default_points_rules_for_model("veo_3_1_lite_ultra")
        cm.save()

        assert cm.get_max_chars() == 130
        assert cm.get_min_video_points() == 5
        for length, expected in [(20, 4), (45, 4), (46, 6), (90, 6), (91, 8), (130, 8), (160, 8)]:
            got = cm.get_duration_for_length(length, is_edge=False)
            assert got == expected, f"len={length}: expected {expected}s, got {got}s"
            assert got in (4, 6, 8)
            assert cm.get_points_for_duration(got) == 5

        # Edge extra duration (+1s) must step cleanly between discrete 4 -> 6 -> 8 tiers
        cm.edge_extra_duration = 1
        assert cm.get_duration_for_length(30, is_edge=True) == 6
        assert cm.get_duration_for_length(70, is_edge=True) == 8
        assert cm.get_duration_for_length(120, is_edge=True) == 8

        segs = TextProcessor.segment_spanish_text(long_es, cm)
        assert len(segs) >= 3
        for s in segs:
            assert s["duration"] in (4, 6, 8), f"Invalid Ultra Veo Lite duration: {s}"
            assert s["length"] <= 130

        cm2 = ConfigManager(ws)
        assert cm2.default_video_model == "veo_3_1_lite_ultra"
        assert [r["duration"] for r in cm2.get_char_duration_rules()] == [4, 6, 8]
        assert cm2.get_points_for_duration(4) == 5
        assert cm2.get_points_for_duration(6) == 5
        assert cm2.get_points_for_duration(8) == 5

        # 1C: One-time v2.0.20 migration upgrades legacy saved veo_3_1_lite (5pts, 4/6/8s) to Non-Ultra (10pts, fixed 8s)
        ws_mig = Path(tmp) / "ws_mig"
        ws_mig.mkdir()
        (ws_mig / ".app_config.json").write_text(json.dumps({
            "default_video_model": "veo_3_1_lite",
            "omni_rules_v2_17_synced": True,
            "char_duration_rules": [{"max_chars": 45, "duration": 4}, {"max_chars": 90, "duration": 6}, {"max_chars": 130, "duration": 8}],
            "duration_points_rules": [{"duration": 4, "points": 5}, {"duration": 6, "points": 5}, {"duration": 8, "points": 5}],
            "model_duration_points_rules": {"veo_3_1_lite": [{"duration": 4, "points": 5}, {"duration": 6, "points": 5}, {"duration": 8, "points": 5}]},
        }), encoding="utf-8")
        cm_mig = ConfigManager(ws_mig)
        assert cm_mig.default_video_model == "veo_3_1_lite"
        assert cm_mig.get_points_for_duration(8) == 10
        assert cm_mig.get_min_video_points() == 10
        assert [r["duration"] for r in cm_mig.get_char_duration_rules()] == [8]

    print("PASS - Test 1: Non-Ultra (fixed 8s / 10pt) vs Ultra (4/6/8s / 5pt) Veo 3.1 Lite segmentation, pricing & migration")


def test_2_veo_lite_batch_packing_10_tasks_per_50pt_account():
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        cm = ConfigManager(ws)
        cm.max_batch_points = 50
        cm.max_subtasks_per_batch = 10

        tm = TemplateManager(ws)
        tpl_id = tm.templates[0]["id"] if tm.templates else ""
        if not tpl_id:
            tm.add_template("默认", "{spanish_text}")
            tpl_id = tm.templates[0]["id"]

        proj_dir = ws / "01_TestVeoLite"
        (proj_dir / "downloads" / "videos").mkdir(parents=True)
        (proj_dir / "downloads" / "FC0001.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 64)

        pm = ProjectModel(proj_dir)
        pm.selected_template_id = tpl_id
        sample_texts = [
            "Hola mundo corto",  # 4s on Ultra, 8s fixed on Non-Ultra
            "Esta frase mediana tiene alrededor de sesenta y cinco caracteres exactos",  # 6s on Ultra, 8s fixed on Non-Ultra
            "Esta oracion mas larga supera los cien caracteres para asegurar que se clasifique en la duracion maxima de ocho segundos",  # 8s
        ]
        pm.spanish_segments = [
            {"text": sample_texts[i % 3], "length": len(sample_texts[i % 3]), "image_name": "FC0001.jpg"}
            for i in range(12)
        ]
        pm.save()

        # 2A: Non-Ultra Veo 3.1 - Lite (10 pts, fixed 8s) -> 12 tasks pack as [5, 5, 2] per 50-pt account!
        cm.default_video_model = "veo_3_1_lite"
        cm.char_duration_rules = ConfigManager.default_char_rules_for_model("veo_3_1_lite")
        cm.duration_points_rules = ConfigManager.default_points_rules_for_model("veo_3_1_lite")
        cm.save()
        res_std = compute_project_batches(pm, proj_dir, tm, cm)
        assert not res_std["error"], res_std["error"]
        std_sizes = [len(b) for b in res_std["batches"]]
        assert std_sizes == [5, 5, 2], f"Expected [5, 5, 2] tasks per 50-pt batch for Non-Ultra 10pt Lite, got {std_sizes}"
        for b in res_std["batches"]:
            for t in b:
                assert t["model"] == "veo_3_1_lite"
                assert t["duration"] == 8
                assert cm.get_points_for_duration(t["duration"], model=t["model"]) == 10

        # 2B: Ultra Veo 3.1 - Lite (5 pts, 4/6/8s) -> 22 tasks pack as [10, 10, 2] per 50-pt account!
        pm.spanish_segments = [
            {"text": sample_texts[i % 3], "length": len(sample_texts[i % 3]), "image_name": "FC0001.jpg"}
            for i in range(22)
        ]
        pm.save()
        cm.default_video_model = "veo_3_1_lite_ultra"
        cm.char_duration_rules = ConfigManager.default_char_rules_for_model("veo_3_1_lite_ultra")
        cm.duration_points_rules = ConfigManager.default_points_rules_for_model("veo_3_1_lite_ultra")
        cm.save()
        res = compute_project_batches(pm, proj_dir, tm, cm)
        assert not res["error"], res["error"]
        sizes = [len(b) for b in res["batches"]]
        assert sizes == [10, 10, 2], f"Expected [10, 10, 2] tasks per 50-pt batch for Ultra 5pt Lite, got {sizes}"
        for b in res["batches"]:
            for t in b:
                assert t["model"] == "veo_3_1_lite_ultra"
                assert t["duration"] in (4, 6, 8)
                assert cm.get_points_for_duration(t["duration"], model=t["model"]) == 5

        # 2C: Ultra free Veo 3.1 Lite [Lower Priority] (0 points) -> chunks by max_subtasks_per_batch=10
        cm.default_video_model = "veo_3_1_lite_low_priority"
        cm.duration_points_rules = ConfigManager.default_points_rules_for_model("veo_3_1_lite_low_priority")
        cm.save()
        res_free = compute_project_batches(pm, proj_dir, tm, cm)
        assert not res_free["error"], res_free["error"]
        free_sizes = [len(b) for b in res_free["batches"]]
        assert free_sizes == [10, 10, 2], f"Expected [10, 10, 2] for 0-pt free model, got {free_sizes}"

    print("PASS - Test 2: Non-Ultra packs 5 tasks/50pt (10pt), Ultra packs 10 tasks/50pt (5pt) & Lower Priority chunks cleanly")


def test_3_settings_dialog_model_switching_and_zero_pts_save(app: QApplication):
    from views.settings_dialog import SettingsDialog

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        cm = ConfigManager(ws)

        dlg = SettingsDialog(cm)
        app.processEvents()
        assert dlg.combo_default_model.currentData() == "omni_1_2_flash"
        assert dlg.table_char_dur.rowCount() == 8
        assert dlg.table_dur_pts.rowCount() == 13

        # Switch to Non-Ultra Veo 3.1 - Lite -> 1 row (8s) & 10 pts
        idx_lite = dlg.combo_default_model.findData("veo_3_1_lite")
        assert idx_lite >= 0
        dlg.combo_default_model.setCurrentIndex(idx_lite)
        app.processEvents()
        assert dlg.table_char_dur.rowCount() == 1
        assert int(dlg.table_char_dur.item(0, 1).text()) == 8
        assert dlg.table_dur_pts.rowCount() == 1
        assert int(dlg.table_dur_pts.item(0, 1).text()) == 10

        # Switch to Ultra Veo 3.1 - Lite -> 3 rows (4/6/8s) & 5/5/5 pts
        idx_ultra = dlg.combo_default_model.findData("veo_3_1_lite_ultra")
        assert idx_ultra >= 0
        dlg.combo_default_model.setCurrentIndex(idx_ultra)
        app.processEvents()
        assert dlg.table_char_dur.rowCount() == 3
        assert [int(dlg.table_char_dur.item(r, 1).text()) for r in range(3)] == [4, 6, 8]
        assert dlg.table_dur_pts.rowCount() == 3
        assert [int(dlg.table_dur_pts.item(r, 1).text()) for r in range(3)] == [5, 5, 5]

        # Customize 8s char threshold to 135 under Ultra Lite, switch to Omni 1.2, then back to Ultra Lite
        dlg.table_char_dur.item(2, 0).setText("135")
        idx_omni = dlg.combo_default_model.findData("omni_1_2_flash")
        dlg.combo_default_model.setCurrentIndex(idx_omni)
        app.processEvents()
        assert dlg.table_char_dur.rowCount() == 8
        assert dlg.table_dur_pts.rowCount() == 13

        dlg.combo_default_model.setCurrentIndex(idx_ultra)
        app.processEvents()
        assert dlg.table_char_dur.rowCount() == 3
        assert dlg.table_char_dur.item(2, 0).text() == "135"

        # Switch to Ultra free model (0 pts) and verify save_settings succeeds (does NOT reject 0 pts!)
        idx_free = dlg.combo_default_model.findData("veo_3_1_lite_low_priority")
        assert idx_free >= 0
        dlg.combo_default_model.setCurrentIndex(idx_free)
        app.processEvents()
        assert [int(dlg.table_dur_pts.item(r, 1).text()) for r in range(3)] == [0, 0, 0]

        with patch.object(QMessageBox, "information"), patch.object(QMessageBox, "warning") as mock_warn:
            dlg.save_settings()
            assert mock_warn.call_count == 0, "Saving 0-pt Ultra free model must not trigger empty rules warning"
        assert cm.default_video_model == "veo_3_1_lite_low_priority"
        assert cm.get_min_video_points() == 0
        dlg.close()

    print("PASS - Test 3: SettingsDialog model switch syncs Omni / Non-Ultra Lite (8s·10pt) / Ultra Lite (4-6-8s·5pt) / Free (0pt)")


def test_4_hosted_allocation_10_tasks_and_free_model(app: QApplication):
    from views.hosted.allocation_mixin import AllocationMixin

    class FakeMW:
        def __init__(self, cm):
            self.config_manager = cm

    class DummyHosted(AllocationMixin):
        def __init__(self, cm):
            self.mw = FakeMW(cm)
            self.max_subtasks_per_batch = 10
            self.max_points_per_account = 50
            self.allow_pro_fallback = True
            self.batches = []
            self.plan = {}

        def _is_low(self, c):
            return False

        def _email(self, c):
            return c.get("email", "")

        def _iid(self, c):
            return c.get("client_id", "")

        def _who(self, c):
            return c.get("email", "")

        def _label(self, b):
            return b.get("email") or b.get("cid") or ""

        def _refresh_all(self):
            pass

        def _log(self, msg):
            pass

        def _schedule_refresh(self):
            pass

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        cm = ConfigManager(ws)

        # 4A: Non-Ultra Veo 3.1 - Lite (10 pts): 50-pt accounts get 5 tasks each; 8-pt account gets 0 (insufficient!)
        cm.default_video_model = "veo_3_1_lite"
        cm.duration_points_rules = ConfigManager.default_points_rules_for_model("veo_3_1_lite")
        cm.save()
        h_std = DummyHosted(cm)
        tasks_8_std = [
            {"segment_index": i + 1, "duration": 8, "model": "veo_3_1_lite", "local_image_path": f"/img/{i}.jpg"}
            for i in range(8)
        ]
        in_std = [{
            "project_path": str(ws / "01_Std"),
            "project_label": "01_Std",
            "short": "01_Std",
            "tasks": tasks_8_std,
            "seg_indices": list(range(8)),
            "images": [t["local_image_path"] for t in tasks_8_std],
            "points": 80,
        }]
        known_std = [
            {"client_id": "low8", "email": "low8@test.com", "remaining_points": 8},
            {"client_id": "c1", "email": "a1@test.com", "remaining_points": 50},
            {"client_id": "c2", "email": "a2@test.com", "remaining_points": 50},
        ]
        h_std._allocate_batches(in_std, known_std)
        assert sum(len(b["tasks"]) for b in h_std.batches if b["cid"] == "low8") == 0, "8-pt account must NOT receive 10-pt Non-Ultra task"
        assert sum(len(b["tasks"]) for b in h_std.batches if b["cid"] == "c1") == 5
        assert sum(b["points"] for b in h_std.batches if b["cid"] == "c1") == 50
        assert sum(len(b["tasks"]) for b in h_std.batches if b["cid"] == "c2") == 3
        assert sum(b["points"] for b in h_std.batches if b["cid"] == "c2") == 30

        # 4B: Ultra Veo 3.1 - Lite (5 pts): 50-pt account gets 10 tasks
        cm.default_video_model = "veo_3_1_lite_ultra"
        cm.duration_points_rules = ConfigManager.default_points_rules_for_model("veo_3_1_lite_ultra")
        cm.save()
        h = DummyHosted(cm)
        tasks_15 = [
            {"segment_index": i + 1, "duration": [4, 6, 8][i % 3], "model": "veo_3_1_lite_ultra", "local_image_path": f"/img/{i}.jpg"}
            for i in range(15)
        ]
        in_batches = [{
            "project_path": str(ws / "01_P"),
            "project_label": "01_P",
            "short": "01_P",
            "tasks": tasks_15,
            "seg_indices": list(range(15)),
            "images": [t["local_image_path"] for t in tasks_15],
            "points": 75,
        }]
        known = [
            {"client_id": "c1", "email": "a1@test.com", "remaining_points": 50},
            {"client_id": "c2", "email": "a2@test.com", "remaining_points": 50},
        ]
        h._allocate_batches(in_batches, known)
        assigned_c1 = [b for b in h.batches if b["cid"] == "c1"]
        assigned_c2 = [b for b in h.batches if b["cid"] == "c2"]
        assert sum(len(b["tasks"]) for b in assigned_c1) == 10, f"50-pt account c1 should receive 10 Ultra Lite tasks, got {assigned_c1}"
        assert sum(b["points"] for b in assigned_c1) == 50
        assert sum(len(b["tasks"]) for b in assigned_c2) == 5
        assert sum(b["points"] for b in assigned_c2) == 25

        # Free 0-pt Ultra model allocation on 0-pt accounts
        cm.default_video_model = "veo_3_1_lite_low_priority"
        cm.duration_points_rules = ConfigManager.default_points_rules_for_model("veo_3_1_lite_low_priority")
        h2 = DummyHosted(cm)
        free_tasks = [
            {"segment_index": i + 1, "duration": 6, "model": "veo_3_1_lite_low_priority", "local_image_path": f"/img/{i}.jpg"}
            for i in range(12)
        ]
        free_in = [{
            "project_path": str(ws / "02_Free"),
            "project_label": "02_Free",
            "short": "02_Free",
            "tasks": free_tasks,
            "seg_indices": list(range(12)),
            "images": [t["local_image_path"] for t in free_tasks],
            "points": 0,
        }]
        known_zero = [
            {"client_id": "u1", "email": "u1@test.com", "remaining_points": 0},
            {"client_id": "u2", "email": "u2@test.com", "remaining_points": 0},
        ]
        h2._allocate_batches(free_in, known_zero)
        assert sum(len(b["tasks"]) for b in h2.batches if b["cid"] == "u1") == 10
        assert sum(len(b["tasks"]) for b in h2.batches if b["cid"] == "u2") == 2

    print("PASS - Test 4: HostedMode AllocationMixin packs 10 tasks/50pt for Veo Lite & handles 0-pt Ultra free")


def test_5_per_project_voice_library_and_ui(app: QApplication):
    from views.flow_voice_manager_dialog import FlowVoiceManagerDialog
    from views.project_detail_widget import ProjectDetailWidget

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        cm = ConfigManager(ws)
        tm = TemplateManager(ws)
        if not tm.templates:
            tm.add_template("默认", "{spanish_text}")
        tpl_id = tm.templates[0]["id"]

        # Built-in Flow voices exist
        voices = cm.get_flow_voices()
        voice_names = [v["name"] for v in voices]
        assert "Achernar" in voice_names
        assert "Charon" in voice_names
        assert "Fenrir" in voice_names

        # Add custom voice via FlowVoiceManagerDialog
        dlg = FlowVoiceManagerDialog(cm)
        dlg.txt_voice_name.setText("NarradorES_Custom")
        dlg.txt_voice_style.setText("warm, steady documentary narration")
        dlg._on_add_and_use()
        assert dlg.selected_voice_name == "NarradorES_Custom"
        assert dlg.selected_voice_style == "warm, steady documentary narration"
        dlg.close()

        # Persisted in ConfigManager
        cm_reload = ConfigManager(ws)
        all_v = cm_reload.get_flow_voices()
        assert all_v[0]["name"] == "NarradorES_Custom"
        assert all_v[0]["custom"] is True

        # Per-project independent voice selection in ProjectDetailWidget & ProjectModel
        proj_a = ws / "01_SpeakerA"
        proj_b = ws / "02_SpeakerB"
        for pd in (proj_a, proj_b):
            (pd / "downloads" / "videos").mkdir(parents=True)
            (pd / "downloads" / "FC0001.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 64)
            m = ProjectModel(pd)
            m.selected_template_id = tpl_id
            m.spanish_segments = [{"text": "Hola mundo prueba de voz", "length": 24, "image_name": "FC0001.jpg"}]
            m.save()

        detail = ProjectDetailWidget()
        detail.set_config_manager(cm_reload)
        detail.set_template_manager(tm)
        detail.set_project(proj_a)
        app.processEvents()

        # Select custom voice for Project A
        idx_custom = detail.combo_voice.findData("NarradorES_Custom")
        assert idx_custom > 0
        detail.combo_voice.setCurrentIndex(idx_custom)
        app.processEvents()
        assert detail.project_model.selected_voice == "NarradorES_Custom"
        assert detail.project_model.selected_voice_style == "warm, steady documentary narration"

        # Project B selects a completely different built-in voice (Achernar)
        detail.set_project(proj_b)
        app.processEvents()
        assert detail.combo_voice.currentData() == ""
        idx_ach = detail.combo_voice.findData("Achernar")
        assert idx_ach > 0
        detail.combo_voice.setCurrentIndex(idx_ach)
        detail.txt_voice_style.setText("gentle whisper")
        detail.on_voice_style_changed()
        app.processEvents()

        # Verify each project independently exports its own voice_name + auto VIDEO_REFERENCES mode!
        res_a = compute_project_batches(ProjectModel(proj_a), proj_a, tm, cm_reload)
        res_b = compute_project_batches(ProjectModel(proj_b), proj_b, tm, cm_reload)
        task_a = res_a["batches"][0][0]
        task_b = res_b["batches"][0][0]
        assert task_a["voice_name"] == "NarradorES_Custom"
        assert task_a["voice_style"] == "warm, steady documentary narration"
        assert task_a["mode"] == "VIDEO_REFERENCES"
        assert task_b["voice_name"] == "Achernar"
        assert task_b["voice_style"] == "gentle whisper"
        assert task_b["mode"] == "VIDEO_REFERENCES"

        # Remove custom voice works
        assert cm_reload.remove_custom_flow_voice("NarradorES_Custom") is True
        assert all(v["name"] != "NarradorES_Custom" for v in cm_reload.get_flow_voices())
        detail.cleanup()
        detail.close()

    print("PASS - Test 5: Per-project independent Flow voice selector, custom voice library & VIDEO_REFERENCES export")


def test_6_batch_generate_veo_lite_durations_and_voice(app: QApplication):
    from PyQt6.QtWidgets import QWidget
    from views.batch_generate_tab import BatchGenerateTabWidget

    class FakeMain(QWidget):
        def __init__(self, ws_dir, cm, tm):
            super().__init__()
            self.workspace_dir = ws_dir
            self.config_manager = cm
            self.template_manager = tm
            self.storage_manager = None

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        cm = ConfigManager(ws)
        tm = TemplateManager(ws)
        mw = FakeMain(ws, cm, tm)

        tab = BatchGenerateTabWidget(None, parent=mw)
        img_file = ws / "sample.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
        tab.create_new_project("BatchVeoTest", [str(img_file)])
        app.processEvents()

        # Switch project model to Non-Ultra Veo 3.1 - Lite -> cb_duration shows fixed 8s!
        idx_lite = tab.cb_model.findData("veo_3_1_lite")
        assert idx_lite >= 0
        tab.cb_model.setCurrentIndex(idx_lite)
        app.processEvents()
        dur_vals_std = [tab.cb_duration.itemData(i) for i in range(tab.cb_duration.count())]
        assert dur_vals_std == [8], f"Expected fixed [8] duration for Non-Ultra Veo 3.1 Lite, got {dur_vals_std}"

        # Switch project model to Ultra Veo 3.1 - Lite -> cb_duration shows 4 / 6 / 8 seconds!
        idx_ultra = tab.cb_model.findData("veo_3_1_lite_ultra")
        assert idx_ultra >= 0
        tab.cb_model.setCurrentIndex(idx_ultra)
        app.processEvents()
        dur_vals = [tab.cb_duration.itemData(i) for i in range(tab.cb_duration.count())]
        assert dur_vals == [4, 6, 8], f"Expected [4, 6, 8] durations for Ultra Veo 3.1 Lite, got {dur_vals}"

        # Choose per-project voice for this batch project
        idx_v = tab.cb_voice.findData("Fenrir")
        assert idx_v > 0
        tab.cb_voice.setCurrentIndex(idx_v)
        app.processEvents()

        payload, proj_cnt, _ = tab.build_all_projects_export_payload(skip_completed=False)
        assert proj_cnt == 1 and len(payload) == 1
        assert payload[0]["model"] == "veo_3_1_lite_ultra"
        assert payload[0]["duration"] in (4, 6, 8)
        assert payload[0]["voice_name"] == "Fenrir"
        assert payload[0]["mode"] == "VIDEO_REFERENCES"
        tab.close()

    print("PASS - Test 6: BatchGenerateTabWidget syncs Veo Lite 4/6/8s dropdown & per-project voice export")


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_veo_lite_config_segmentation_and_points()
    test_2_veo_lite_batch_packing_10_tasks_per_50pt_account()
    test_3_settings_dialog_model_switching_and_zero_pts_save(app)
    test_4_hosted_allocation_10_tasks_and_free_model(app)
    test_5_per_project_voice_library_and_ui(app)
    test_6_batch_generate_veo_lite_durations_and_voice(app)
    print("\nALL 6 Veo 3.1 Lite & Flow Voice tests passed!")
