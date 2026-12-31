# -*- coding: utf-8 -*-
"""
Phase 3 Tests: Creative Atlas (📚 创作图鉴) Storage Path, Model, UI, Selective Recipe Injection & MCP Tools.
"""

import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from models.config_manager import ConfigManager
from models.creative_atlas_model import CreativeAtlasModel
from services.agy_stage_prompts import (
    STAGE_DISTILL_ATLAS_CARD,
    STAGE_PLAN_STORY_VIDEOS,
    build_stage_prompt,
)
from services.mcp_core import FlowCueMCPCore
from services.mcp_server import get_mcp_tools_schema
from services.theme_manager import ThemeManager
from views.atlas_picker_dialog import AtlasRecipePickerDialog, QuickSaveToAtlasDialog
from views.creative_atlas_tab import (
    AtlasCardEditorDialog,
    AtlasDistillDialog,
    AtlasMediaSlideshowDialog,
    CreativeAtlasTabWidget,
)
from views.unified_settings_dialog import UnifiedSettingsDialog


def test_1_unified_settings_and_atlas_gate(app):
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        cfg_dir = tp / "cfg"
        cfg_dir.mkdir()
        cm = ConfigManager(cfg_dir)
        assert cm.atlas_root_dir == ""

        # Gate page active when atlas_root_dir is empty
        mw = MagicMock()
        mw.config_manager = cm
        mw.active_workspace = None
        atlas_tab = CreativeAtlasTabWidget(cm, agy_runner=None, main_window=mw)
        assert atlas_tab.stacked.currentIndex() == 0, "Unconfigured atlas_root_dir must show onboarding gate page"

        # Configure via UnifiedSettingsDialog -> reloads CreativeAtlasTabWidget to workbench!
        mw.creative_atlas_tab = atlas_tab
        mw.agy_runner = None
        mw.gpt_image_tab = None
        mw.story_video_tab = None
        mw.apply_theme_mode = lambda *a, **k: None

        atlas_root = tp / "my_atlas"
        dlg = UnifiedSettingsDialog(mw, initial_tab=0, parent=atlas_tab)
        dlg.edt_atlas_root_dir.setText(str(atlas_root))
        dlg.save_all_settings()
        dlg.close()

        assert cm.atlas_root_dir == str(atlas_root)
        assert atlas_tab.stacked.currentIndex() == 1, "Workbench must unlock immediately after setting atlas_root_dir"
        assert (atlas_root / "atlas_manifest.json").is_file()
        atlas_tab.close()
    print("PASS - Test 1: Unified Settings atlas_root_dir & CreativeAtlasTabWidget onboarding gate")


def test_2_atlas_model_crud_thumbs_search_zip():
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        root = tp / "atlas_store"
        src_img = tp / "sample_ref.png"
        Image.new("RGB", (640, 960), (220, 140, 80)).save(src_img)

        m = CreativeAtlasModel(root)
        cats = m.list_categories()
        assert len(cats) == 12
        custom = m.add_category("奇观光效", icon="🌟")
        assert custom["id"] == "奇观光效" or any(c["name"] == "奇观光效" for c in m.list_categories())

        c1 = m.save_card(
            {
                "id": "card_cam_ots",
                "title": "越肩显屏反打三段切",
                "category": "camera_motion",
                "tags": ["看手机", "反转", "越肩"],
                "target_stages": ["keyframes", "video_prompt"],
                "summary": "背面越肩聚焦发光手机屏幕再切正面震惊特写",
                "core_principles": "保持180度轴线同侧不跳轴，手机屏文案清晰可读",
                "prompt_blueprint": "OTS rear close-up focusing on glowing phone screen, then ECU stunned eyes",
                "pitfalls": ["左右站位镜像翻转", "手机屏白板无内容"],
            },
            attach_media_paths=[src_img],
        )
        assert c1["cover_file"] == "cover.jpg"
        assert Path(c1["cover_abs_path"]).is_file()
        assert len(c1["media_abs_paths"]) == 1

        c2 = m.save_card({
            "id": "card_plot_hook",
            "title": "三秒声响破局悬疑开场",
            "category": "plot",
            "tags": ["悬疑", "黄金三秒"],
            "target_stages": ["script"],
            "summary": "第0.5秒用瓷器碎裂或门铃急促打破平静",
            "core_principles": "前3秒禁止旁白铺垫，直接给冲突动作与关键道具特写",
            "prompt_blueprint": "0-3s close-up shattering porcelain cup on marble floor",
        })

        idx = m.build_compact_index()
        assert len(idx) == 2
        found = m.list_cards(query="手机屏", stage="video_prompt")
        assert len(found) == 1 and found[0]["id"] == "card_cam_ots"

        # Export & import round-trip into a fresh directory
        zp = tp / "backup.zip"
        m.export_cards_zip(None, zp)
        m2 = CreativeAtlasModel(tp / "atlas_restored")
        imported = m2.import_cards_zip(zp)
        assert imported == 2
        assert m2.get_card("card_cam_ots")["title"] == "越肩显屏反打三段切"
        assert m2.delete_card("card_plot_hook") is True
        assert len(m2.build_compact_index()) == 1
    print("PASS - Test 2: CreativeAtlasModel CRUD, Pillow thumbnail, search, compact index & zip round-trip")


def test_3_picker_quick_save_and_selective_prompt_injection(app):
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        root = tp / "atlas_repo"
        m = CreativeAtlasModel(root)
        m.save_card({
            "id": "cam_sel",
            "title": "SELECTED_TRACKING_SHOT",
            "category": "camera_motion",
            "target_stages": ["video_prompt"],
            "summary": "Selected steady tracking",
            "core_principles": "Track smoothly behind shoulder",
            "prompt_blueprint": "Camera tracks smoothly from rear left",
        })
        m.save_card({
            "id": "cam_unsel",
            "title": "UNSELECTED_DIZZY_SPIN",
            "category": "camera_motion",
            "target_stages": ["video_prompt"],
            "summary": "Must never leak when unselected",
            "core_principles": "360 spin",
            "prompt_blueprint": "Dizzy 360 rotation",
        })
        m.save_card({
            "id": "plot_only",
            "title": "SELECTED_SCRIPT_ONLY",
            "category": "plot",
            "target_stages": ["script"],
            "summary": "Script stage card",
            "core_principles": "Start with conflict",
            "prompt_blueprint": "Conflict hook",
        })

        # Picker dialog selects ONLY cam_sel and plot_only
        dlg = AtlasRecipePickerDialog(m, {"card_ids": ["cam_sel"]})
        assert dlg.lbl_count.text().endswith("1 张")
        for i in range(dlg.list_cards.count()):
            it = dlg.list_cards.item(i)
            if it.data(Qt.ItemDataRole.UserRole) == "plot_only":
                it.setCheckState(Qt.CheckState.Checked)
        rec = dlg.recipe()
        assert set(rec["card_ids"]) == {"cam_sel", "plot_only"}
        dlg.close()

        # Selective Step 6 prompt injection: ONLY cam_sel injected (plot_only matches script, cam_unsel unselected!)
        prompt = build_stage_prompt(
            STAGE_PLAN_STORY_VIDEOS,
            {
                "project_name": "01_TestStory",
                "project_dir": str(tp / "proj"),
                "atlas_root_dir": str(root),
                "intake": {"atlas_recipe": rec, "video_strategy": {"mode": "flow_primary"}},
            },
        )
        assert "SELECTED_TRACKING_SHOT" in prompt
        assert "UNSELECTED_DIZZY_SPIN" not in prompt, "Unselected card leaked into Step 6 prompt!"
        assert "SELECTED_SCRIPT_ONLY" not in prompt, "Script-only card leaked into Step 6 video_prompt stage!"

        # QuickSaveToAtlasDialog
        ref_p = tp / "good.png"
        Image.new("RGB", (100, 100), (10, 200, 100)).save(ref_p)
        qs = QuickSaveToAtlasDialog(m, default_title="黄金暖逆光特写", default_category="image_look", default_prompt="warm backlight RAW DSLR", media_paths=[str(ref_p)])
        qs._on_save()
        assert qs.saved_card is not None and qs.saved_card["title"] == "黄金暖逆光特写"

        # STAGE_DISTILL_ATLAS_CARD prompt
        dp = build_stage_prompt(
            STAGE_DISTILL_ATLAS_CARD,
            {
                "project_name": "图鉴提炼",
                "atlas_root_dir": str(root),
                "distill_request": {"category": "video_fx", "title_hint": "天使圣光降临特效", "notes": "强丁达尔光束", "media_paths": [str(ref_p)]},
            },
        )
        assert "flowcue_save_atlas_card" in dp and "天使圣光降临特效" in dp
    print("PASS - Test 3: AtlasRecipePickerDialog, QuickSaveToAtlasDialog, selective injection & distill prompt")


def test_4_atlas_mcp_tools():
    tool_names = {t["name"] for t in get_mcp_tools_schema()}
    for req in ("flowcue_list_atlas_index", "flowcue_search_atlas_cards", "flowcue_get_atlas_card", "flowcue_save_atlas_card"):
        assert req in tool_names, f"Missing MCP tool schema: {req}"

    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        cfg_dir = tp / "cfg"
        cfg_dir.mkdir()
        cm = ConfigManager(cfg_dir)
        core = FlowCueMCPCore(cfg_dir, notify_ui=False)

        # Before path configured
        unconf = core.list_atlas_index()
        assert unconf["configured"] is False

        cm.atlas_root_dir = str(tp / "atlas")
        cm.save()

        img = tp / "angel.png"
        Image.new("RGB", (128, 128), (255, 230, 180)).save(img)
        saved = core.save_atlas_card(
            title="天使金光羽翼降临",
            category="character",
            summary="庄严写实大天使视觉质感与羽翼微细节",
            core_principles="RAW实拍皮肤质感+金色体积光逆光照射",
            prompt_blueprint="photorealistic archangel with textured white feathers, volumetric golden rim light",
            pitfalls=["塑料CG发光翅膀", "卡通磨皮"],
            target_stages=["assets", "keyframes"],
            tags=["天使", "奇观"],
            media_paths=[str(img)],
        )
        cid = saved["card"]["id"]
        idx = core.list_atlas_index(category="character")
        assert idx["configured"] is True and idx["count"] == 1
        srch = core.search_atlas_cards(query="天使")
        assert srch["count"] == 1
        full = core.get_atlas_card(cid)
        assert full["card"]["title"] == "天使金光羽翼降临" and len(full["card"]["media_abs_paths"]) == 1
    print("PASS - Test 4: 4 Creative Atlas MCP tools & schema registration")


def test_5_hero_stream_cli_alias_pinned_and_prompt_hints(app):
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        cfg_dir = tp / "cfg"
        cfg_dir.mkdir()
        cm = ConfigManager(cfg_dir)
        atlas_root = tp / "atlas"
        cm.atlas_root_dir = str(atlas_root)
        cm.save()

        img1 = tp / "cover1.png"
        img2 = tp / "cover2.png"
        Image.new("RGB", (640, 360), (40, 80, 180)).save(img1)
        Image.new("RGB", (640, 360), (190, 95, 50)).save(img2)

        m = CreativeAtlasModel(atlas_root)
        m.save_card(
            {
                "id": "cam_normal",
                "title": "常规跟拍视角",
                "category": "camera_motion",
                "target_stages": ["video_prompt"],
                "summary": "平稳跟拍背影",
                "core_principles": "稳定低抖动跟拍",
                "prompt_blueprint": "Steady tracking shot behind subject",
                "pinned": False,
                "cli_alias": "steady-track",
            },
            attach_media_paths=[img2],
        )
        m.save_card(
            {
                "id": "cam_pinned_hook",
                "title": "黄金三秒推进惊愕大特写",
                "category": "camera_motion",
                "tags": ["悬疑", "大特写"],
                "target_stages": ["video_prompt", "keyframes"],
                "summary": "第 1 秒急速推镜锁定震惊瞳孔与微颤睫毛",
                "core_principles": "前 2 秒必给冲突眼神特写，禁止远景空镜拖节奏",
                "prompt_blueprint": "Fast push-in to ECU stunned eyes, subtle flickering eyelashes",
                "pitfalls": ["忌推镜过猛穿模", "忌开场多余空镜"],
                "pinned": True,
                "cli_alias": "shock-ecu",
            },
            attach_media_paths=[img1],
        )

        # CLI alias resolution + MCP pinned filtering
        core = FlowCueMCPCore(cfg_dir, notify_ui=False)
        by_alias = core.get_atlas_card("#shock-ecu")
        assert by_alias["card"]["id"] == "cam_pinned_hook"
        idx_pinned = core.list_atlas_index(pinned_only=True)
        assert idx_pinned["count"] == 1 and idx_pinned["index"][0]["id"] == "cam_pinned_hook"

        # Autonomous prompt fallback surfaces ★ AI 首选 card hints when atlas_recipe is empty
        hint_prompt = build_stage_prompt(
            STAGE_PLAN_STORY_VIDEOS,
            {
                "project_name": "02_AutoHint",
                "project_dir": str(tp / "proj"),
                "atlas_root_dir": str(atlas_root),
                "intake": {"video_strategy": {"mode": "flow_primary"}},
            },
        )
        assert "AI 首选" in hint_prompt and "#shock-ecu" in hint_prompt and "黄金三秒推进惊愕大特写" in hint_prompt

        # Strict isolation still holds when explicit atlas_recipe is provided
        strict_prompt = build_stage_prompt(
            STAGE_PLAN_STORY_VIDEOS,
            {
                "project_name": "02_StrictRecipe",
                "project_dir": str(tp / "proj2"),
                "atlas_root_dir": str(atlas_root),
                "intake": {"atlas_recipe": {"card_ids": ["#steady-track"]}, "video_strategy": {"mode": "flow_primary"}},
            },
        )
        assert "常规跟拍视角" in strict_prompt and "黄金三秒推进惊愕大特写" not in strict_prompt

        # UI Option ② Hero + Virtualized Stream + CLI Recipe Dock (Dark & Light)
        mw = MagicMock()
        mw.config_manager = cm
        tab = CreativeAtlasTabWidget(cm, agy_runner=None, main_window=mw)
        try:
            tab.resize(1120, 740)
            tab.show()
            app.processEvents()
            assert tab.stacked.currentIndex() == 1
            assert tab.cards_model.rowCount() == 2
            # AI 首选 sorted first!
            assert tab.cards_model.card_at(0)["id"] == "cam_pinned_hook"
            assert tab.list_cards_view.indexWidget(tab.cards_model.index(0, 0)) is None

            # Toggle Hero recipe basket -> generates CLI command & JSON
            tab.hero_card.btn_hero_recipe.click()
            assert "cam_pinned_hook" in tab._recipe_ids
            cli_prompt = tab.build_cli_recipe_prompt()
            assert "#shock-ecu" in cli_prompt and "flowcue_get_atlas_card" in cli_prompt
            cli_json = tab.build_cli_recipe_json()
            assert cli_json["atlas_recipe"]["aliases"]["cam_pinned_hook"] == "#shock-ecu"

            # Poster mode switch + Dual-mode theme sync
            tab.set_stream_view_mode("poster")
            assert tab.btn_view_poster.isChecked() is True
            ThemeManager.apply_theme("dark", app)
            tab.refresh_theme()
            app.processEvents()
            ThemeManager.apply_theme("light", app)
            tab.refresh_theme()
            app.processEvents()

            # Modal Editor create round-trip
            ed = AtlasCardEditorDialog(m, default_category="plot", parent=tab)
            ed.edt_title.setText("圣光降临全知视角")
            ed.edt_cli_alias.setText("#holy-light")
            ed.chk_pinned.setChecked(True)
            assert ed.save_and_accept() is True
            assert ed.saved_card["cli_alias"] == "holy-light"
            assert m.resolve_card("#holy-light")["id"] == ed.saved_card["id"]
        finally:
            tab.close()
            tab.deleteLater()
            app.processEvents()

    print("PASS - Test 5: Option 2 Hero + Virtual Stream, #cli_alias, AI 首选 pinning & CLI Recipe Dock")


def test_6_source_url_slideshow_distill_dialog_and_legacy_sqlite(app):
    import sqlite3
    from services.local_index_db import LocalIndexDB

    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        cfg_dir = tp / "cfg"
        cfg_dir.mkdir()
        cm = ConfigManager(cfg_dir)
        atlas_root = tp / "atlas"
        cm.atlas_root_dir = str(atlas_root)
        cm.save()

        # Legacy SQLite DB missing source_url & source_project must migrate seamlessly
        legacy_db = atlas_root / ".atlas_index.sqlite3"
        legacy_db.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(legacy_db))
        con.execute(
            """
            CREATE TABLE atlas_cards (
                root_dir TEXT NOT NULL,
                card_id TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'plot',
                title TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                tags_json TEXT NOT NULL DEFAULT '[]',
                target_stages_json TEXT NOT NULL DEFAULT '[]',
                core_principles TEXT NOT NULL DEFAULT '',
                prompt_blueprint TEXT NOT NULL DEFAULT '',
                pitfalls_json TEXT NOT NULL DEFAULT '[]',
                cover_file TEXT NOT NULL DEFAULT '',
                media_files_json TEXT NOT NULL DEFAULT '[]',
                media_count INTEGER NOT NULL DEFAULT 0,
                rating INTEGER NOT NULL DEFAULT 5,
                use_count INTEGER NOT NULL DEFAULT 0,
                pinned INTEGER NOT NULL DEFAULT 0,
                cli_alias TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL DEFAULT 0,
                mtime_ns INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (root_dir, card_id)
            )
            """
        )
        con.commit()
        con.close()
        db = LocalIndexDB(legacy_db)
        with db._connect() as chk:
            cols = {r["name"] for r in chk.execute("PRAGMA table_info(atlas_cards)").fetchall()}
        assert "source_url" in cols and "source_project" in cols

        img1 = tp / "01_cover.jpg"
        img2 = tp / "02_slide.jpg"
        Image.new("RGB", (640, 360), (40, 120, 200)).save(img1)
        Image.new("RGB", (960, 480), (200, 100, 50)).save(img2)

        ref_link = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        core = FlowCueMCPCore(cfg_dir, notify_ui=False)
        saved = core.save_atlas_card(
            title="延迟反应跟拍·三层视差",
            category="camera_motion",
            summary="人物先动再追踪",
            core_principles="1. 延迟0.3s追踪",
            prompt_blueprint="[REACTIVE]",
            media_paths=[str(img1), str(img2)],
            source_url=ref_link,
            cli_alias="lazy-follow",
            pinned=True,
        )
        cid = saved["card"]["id"]
        fetched = core.get_atlas_card(cid)
        assert fetched["card"]["source_url"] == ref_link
        srch = core.search_atlas_cards(query="延迟反应")
        assert srch["cards"][0]["source_url"] == ref_link

        # Distill dialog supports URL-only + auto multi-category
        m = CreativeAtlasModel(atlas_root)
        dist = AtlasDistillDialog(m)
        assert dist.combo_cat.currentData() == "auto"
        dist.edt_ref_url.setText(ref_link)
        dist._on_ok()
        pl = dist.payload()
        assert pl["category"] == "auto" and pl["ref_url"] == ref_link
        dist.close()

        # Editor dialog persists source_url
        ed = AtlasCardEditorDialog(m, card_data=fetched["card"])
        assert ed.edt_source_url.text() == ref_link
        ed.edt_source_url.setText(ref_link + "&t=10")
        assert ed.save_and_accept() is True
        assert m.get_card(cid)["source_url"] == ref_link + "&t=10"
        ed.close()

        # Slideshow lightbox navigation
        slide_dlg = AtlasMediaSlideshowDialog(
            fetched["card"]["media_abs_paths"],
            start_index=0,
            card_title=fetched["card"]["title"],
            source_url=ref_link,
        )
        assert slide_dlg.lbl_counter.text() == "1 / 2"
        slide_dlg.next_slide()
        assert slide_dlg.lbl_counter.text() == "2 / 2"
        slide_dlg.prev_slide()
        assert slide_dlg.lbl_counter.text() == "1 / 2"
        slide_dlg.toggle_autoplay(True)
        assert slide_dlg._timer.isActive() is True
        slide_dlg.toggle_autoplay(False)
        assert slide_dlg._timer.isActive() is False
        slide_dlg.close()

        # Tab shows source bar and enables slideshow button
        mw = MagicMock()
        mw.config_manager = cm
        tab = CreativeAtlasTabWidget(cm, agy_runner=None, main_window=mw)
        try:
            assert tab.card_source_bar.isHidden() is False
            assert tab.btn_play_slideshow.isEnabled() is True
        finally:
            tab.close()
            tab.deleteLater()
            app.processEvents()

    print("PASS - Test 6: source_url, legacy SQLite migration, auto distill dialog & slideshow lightbox")


def test_7_atlas_video_distill_script():
    import json
    import subprocess
    import tempfile as _tf

    script = ROOT / "skills" / "创作图鉴提炼大师" / "scripts" / "atlas_video_distill.py"
    assert script.is_file(), f"Missing skill script: {script}"

    work_root = Path(_tf.gettempdir()) / "flowcue_atlas_work" / "pytest_distill_case"
    work_root.mkdir(parents=True, exist_ok=True)
    try:
        # Test image-slide mode (always works without FFmpeg dependency)
        img_a = work_root / "a.jpg"
        img_b = work_root / "b.jpg"
        Image.new("RGB", (360, 640), (30, 110, 210)).save(img_a)
        Image.new("RGB", (360, 640), (210, 120, 40)).save(img_b)
        res_slide = subprocess.run(
            [
                sys.executable, str(script),
                "--mode", "image-slide",
                "--images", f"{img_a},{img_b}",
                "--labels", "起始构图|高潮定格",
                "--card-title", "双图技法幻灯片测试",
                "--slug", "dual-slide-test",
                "--out-dir", str(work_root / "img_slide_out"),
            ],
            capture_output=True, text=True, encoding="utf-8",
        )
        assert res_slide.returncode == 0, res_slide.stderr
        data_slide = json.loads(res_slide.stdout)
        assert data_slide["ok"] is True
        assert Path(data_slide["storyboard_slide_path"]).is_file()
        assert len(data_slide["media_paths"]) == 3

        # Check FFmpeg availability & run full video inspect -> extract -> save_card -> cleanup
        import importlib.util
        spec = importlib.util.spec_from_file_location("atlas_video_distill", script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        ffmpeg_bin, _ = mod.find_ffmpeg_tools()
        if ffmpeg_bin:
            vid_path = work_root / "sample.mp4"
            mk_vid = subprocess.run(
                [
                    ffmpeg_bin, "-y",
                    "-f", "lavfi", "-i", "testsrc=duration=3.5:size=360x640:rate=15",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=3.5",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    str(vid_path),
                ],
                capture_output=True, text=True,
            )
            assert mk_vid.returncode == 0 and vid_path.is_file()

            r_insp = subprocess.run(
                [
                    sys.executable, str(script),
                    "--mode", "inspect",
                    "--video", str(vid_path),
                    "--out-dir", str(work_root / "inspect"),
                    "--max-frames", "8",
                ],
                capture_output=True, text=True, encoding="utf-8",
            )
            assert r_insp.returncode == 0, r_insp.stderr
            d_insp = json.loads(r_insp.stdout)
            assert d_insp["ok"] is True and len(d_insp["sheets"]) >= 1
            assert Path(d_insp["sheets"][0]).is_file()
            assert d_insp["meta"]["orientation"] == "portrait"

            r_ext = subprocess.run(
                [
                    sys.executable, str(script),
                    "--mode", "extract",
                    "--video", str(vid_path),
                    "--timestamps", "0.3,1.6,3.0",
                    "--labels", "广角建立空间|延迟0.3s反应|中景收束构图",
                    "--card-title", "固定起势·延迟反应追踪",
                    "--slug", "reactive-track-test",
                    "--out-dir", str(work_root / "extract_card"),
                ],
                capture_output=True, text=True, encoding="utf-8",
            )
            assert r_ext.returncode == 0, r_ext.stderr
            d_ext = json.loads(r_ext.stdout)
            assert d_ext["ok"] is True
            assert len(d_ext["media_paths"]) == 4  # 01_cover + 02_storyboard_slide + 2 frames
            for mp in d_ext["media_paths"]:
                assert Path(mp).is_file(), f"Missing extracted media: {mp}"

            with tempfile.TemporaryDirectory() as atlas_tmp:
                m = CreativeAtlasModel(Path(atlas_tmp) / "atlas")
                card = m.save_card(
                    {
                        "title": "固定起势·延迟反应追踪",
                        "category": "camera_motion",
                        "summary": "测试视频抽帧与幻灯片自包含入库",
                        "core_principles": "1. 人物先动后追踪",
                        "prompt_blueprint": "[REACTIVE]",
                        "source_url": "https://example.com/ref-video",
                    },
                    attach_media_paths=d_ext["media_paths"],
                )
                assert card["cover_file"] == "cover.jpg"
                assert Path(card["cover_abs_path"]).is_file()
                assert len(card["media_abs_paths"]) == 4
        else:
            print("WARN - FFmpeg binary not found in runtime/PATH; skipped synthetic MP4 inspect/extract check")

        # Cleanup mode safely removes work_root inside %TEMP%/flowcue_atlas_work
        r_clean = subprocess.run(
            [sys.executable, str(script), "--mode", "cleanup", "--work-dir", str(work_root)],
            capture_output=True, text=True, encoding="utf-8",
        )
        assert r_clean.returncode == 0, r_clean.stderr
        d_clean = json.loads(r_clean.stdout)
        assert d_clean["ok"] is True and d_clean["deleted"] is True and not work_root.exists()
    finally:
        if work_root.exists():
            import shutil
            shutil.rmtree(work_root, ignore_errors=True)

    print("PASS - Test 7: 创作图鉴提炼大师 atlas_video_distill.py (inspect / extract / image-slide / cleanup)")


def test_8_ai_auto_select_and_import_dialog_settings(app):
    from services.agy_stage_prompts import STAGE_ANALYZE_AND_ASSETS
    from views.atlas_picker_dialog import summarize_atlas_recipe
    from views.gpt_four_col_import_dialog import GptFourColImportDialog

    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        ws_dir = tp / "ws"
        ws_dir.mkdir(parents=True, exist_ok=True)
        cfg_dir = tp / "appdata"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        proj_root = tp / "gpt_projects"
        proj_root.mkdir(parents=True, exist_ok=True)
        atlas_root = tp / "atlas"

        cm = ConfigManager(str(cfg_dir))
        cm.atlas_root_dir = str(atlas_root)
        cm.gpt_projects_root_dir = str(proj_root)
        cm.gpt_import_auto_start_ai = False
        cm.gpt_import_atlas_mode = "ai_auto"
        cm.gpt_import_atlas_max_cards = 2
        assert cm.save()

        cm2 = ConfigManager(str(cfg_dir))
        assert cm2.gpt_import_auto_start_ai is False
        assert cm2.gpt_import_atlas_mode == "ai_auto"
        assert cm2.gpt_import_atlas_max_cards == 2

        am = CreativeAtlasModel(atlas_root)
        am.save_card({
            "id": "look_gritty",
            "cli_alias": "gritty-dslr",
            "title": "粗粝纪实真人质感",
            "category": "image_look",
            "summary": "适合苦情写实街头故事",
            "tags": ["纪实", "写实"],
            "target_stages": ["assets", "keyframes"],
            "core_principles": "SECRET_CORE_GRITTY_BODY_DO_NOT_LEAK",
            "prompt_blueprint": "SECRET_BLUEPRINT_GRITTY_BODY_DO_NOT_LEAK",
            "pitfalls": ["SECRET_PITFALL_GRITTY_DO_NOT_LEAK"],
            "pinned": True,
        })
        am.save_card({
            "id": "cam_rescue",
            "cli_alias": "rescue-pov",
            "title": "救援主观苏醒运镜",
            "category": "camera_motion",
            "summary": "适合突发危险与救援反转",
            "tags": ["救援", "反转"],
            "target_stages": ["video_prompt"],
            "core_principles": "SECRET_CORE_RESCUE_BODY_DO_NOT_LEAK",
            "prompt_blueprint": "SECRET_BLUEPRINT_RESCUE_BODY_DO_NOT_LEAK",
            "pitfalls": ["SECRET_PITFALL_RESCUE_DO_NOT_LEAK"],
        })
        am.save_card({
            "id": "plot_comedy",
            "cli_alias": "comedy-gag",
            "title": "轻松喜剧误会模板",
            "category": "plot",
            "summary": "适合轻松搞笑家庭日常",
            "tags": ["喜剧", "日常"],
            "target_stages": ["script"],
            "core_principles": "SECRET_CORE_COMEDY_BODY_DO_NOT_LEAK",
            "prompt_blueprint": "SECRET_BLUEPRINT_COMEDY_BODY_DO_NOT_LEAK",
        })

        # 1) mode == "none" -> zero atlas lookup/body tokens
        p_none = build_stage_prompt(
            STAGE_ANALYZE_AND_ASSETS,
            {
                "project_name": "01-DY-待分析-2026-12-19",
                "project_dir": str(proj_root / "01-DY-待分析-2026-12-19"),
                "atlas_root_dir": str(atlas_root),
                "intake": {"atlas_recipe": {"mode": "none", "card_ids": []}},
            },
        )
        assert "暂不使用图鉴配方" in p_none
        assert "SECRET_CORE_" not in p_none
        assert "flowcue_set_project_atlas_recipe" not in p_none

        # 2) mode == "ai_auto" with empty card_ids -> ONLY compact single-line index, ZERO full bodies!
        p_auto = build_stage_prompt(
            STAGE_ANALYZE_AND_ASSETS,
            {
                "project_name": "01-DY-待分析-2026-12-19",
                "project_dir": str(proj_root / "01-DY-待分析-2026-12-19"),
                "atlas_root_dir": str(atlas_root),
                "intake": {"atlas_recipe": {"mode": "ai_auto", "max_cards": 2, "card_ids": []}},
            },
        )
        assert "#gritty-dslr" in p_auto and "适合苦情写实街头故事" in p_auto
        assert "#rescue-pov" in p_auto and "适合突发危险与救援反转" in p_auto
        assert "flowcue_set_project_atlas_recipe" in p_auto
        assert "max_cards=2" in p_auto
        assert "SECRET_CORE_" not in p_auto
        assert "SECRET_BLUEPRINT_" not in p_auto
        assert "SECRET_PITFALL_" not in p_auto

        # 3) MCP set_project_atlas_recipe resolves aliases, caps to max_cards, persists selected_by="ai"
        core = FlowCueMCPCore(cfg_dir, notify_ui=False)
        res = core.set_project_atlas_recipe(
            project_name="01-DY-待分析-2026-12-19",
            card_ids=["#gritty-dslr", "#rescue-pov", "#comedy-gag", "nonexistent_card"],
            reason="苦情写实救援故事",
            max_cards=2,
        )
        assert res["ok"] is True
        assert res["truncated"] is True
        assert res["unknown_ids"] == ["nonexistent_card"]
        saved_rec = res["atlas_recipe"]
        assert saved_rec["card_ids"] == ["look_gritty", "cam_rescue"]
        assert saved_rec["selected_by"] == "ai"
        assert saved_rec["selection_reason"] == "苦情写实救援故事"

        # Subsequent Step 6 prompt reuses ONLY the AI-selected video_prompt card (no catalog rescan!)
        p_step6 = build_stage_prompt(
            STAGE_PLAN_STORY_VIDEOS,
            {
                "project_name": "01-DY-街头救援-2026-12-19",
                "project_dir": str(proj_root / "01-DY-街头救援-2026-12-19"),
                "atlas_root_dir": str(atlas_root),
                "intake": {"atlas_recipe": saved_rec, "video_strategy": {"mode": "flow_primary"}},
            },
        )
        assert "SECRET_BLUEPRINT_RESCUE_BODY_DO_NOT_LEAK" in p_step6
        assert "SECRET_BLUEPRINT_COMEDY_BODY_DO_NOT_LEAK" not in p_step6
        assert "flowcue_set_project_atlas_recipe" not in p_step6
        assert "AI 自动选中" in p_step6

        # If AI picks 0 cards, subsequent step skips rescanning too
        res_empty = core.set_project_atlas_recipe(
            project_name="01-DY-无图鉴-2026-12-19",
            card_ids=[],
            reason="纯原创无匹配技法",
            max_cards=2,
        )
        p_empty = build_stage_prompt(
            STAGE_PLAN_STORY_VIDEOS,
            {
                "project_name": "01-DY-无图鉴-2026-12-19",
                "project_dir": str(proj_root / "01-DY-无图鉴-2026-12-19"),
                "atlas_root_dir": str(atlas_root),
                "intake": {"atlas_recipe": res_empty["atlas_recipe"], "video_strategy": {"mode": "flow_primary"}},
            },
        )
        assert "无需额外挂载图鉴卡牌" in p_empty
        assert "SECRET_CORE_" not in p_empty

        # 4) Dialogs respect saved auto-start checkbox & mode UI
        dlg_imp = GptFourColImportDialog(import_date="2026-12-19", config_manager=cm2)
        assert dlg_imp.chk_auto_ai.isChecked() is False
        assert dlg_imp.combo_atlas_mode.currentData() == "ai_auto"
        assert dlg_imp.spin_atlas_max.value() == 2
        dlg_imp.close()

        picker = AtlasRecipePickerDialog(am, saved_rec)
        assert picker._current_mode() == "ai_auto"
        assert "AI 已为本片自动选中 2 张卡牌" in picker.lbl_ai_banner.text()
        assert picker.recipe()["card_ids"] == ["cam_rescue", "look_gritty"]
        assert "AI 已选" in summarize_atlas_recipe(am, saved_rec)
        picker.close()

    print("PASS - Test 8: AI 自动省 Token 选卡 + 表格导入防抢跑设置 + MCP 保存闭环")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_unified_settings_and_atlas_gate(app)
    test_2_atlas_model_crud_thumbs_search_zip()
    test_3_picker_quick_save_and_selective_prompt_injection(app)
    test_4_atlas_mcp_tools()
    test_5_hero_stream_cli_alias_pinned_and_prompt_hints(app)
    test_6_source_url_slideshow_distill_dialog_and_legacy_sqlite(app)
    test_7_atlas_video_distill_script()
    test_8_ai_auto_select_and_import_dialog_settings(app)
    print("\nALL CREATIVE ATLAS TESTS PASSED.")


if __name__ == "__main__":
    main()
