# -*- coding: utf-8 -*-
"""
端到端回归测试：Antigravity CLI 分环节自定义技能选择、实时路径引用、外部关联与安全导入。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from models.agy_config import (
    DEFAULT_STAGE_SKILLS,
    STAGE_ORDER,
    canonicalize_external_skill_path,
    discover_available_skills,
    import_skill_into_skills_dir,
    load_agy_config,
    normalize_agy_config,
    resolve_stage_skill_entries,
    save_agy_config,
)
from services.agy_runner import AgyRunnerManager
from services.agy_stage_prompts import (
    STAGE_ANALYZE_AND_ASSETS,
    STAGE_DISTILL_ATLAS_CARD,
    STAGE_EDIT_AND_MERGE_VIDEO,
    STAGE_PLAN_STORY_VIDEOS,
    STAGE_REWORK_ASSETS,
    build_stage_prompt,
)


def _write_skill(folder: Path, name: str, desc: str, body: str = "# Skill Body\n") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    md = folder / "SKILL.md"
    md.write_text(
        f"---\nname: {name}\ndescription: {desc}\n---\n\n{body}",
        encoding="utf-8",
    )
    return md


class TestAgyStageSkills(unittest.TestCase):
    def test_01_config_migration_empty_list_and_partial_update_preservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "appdata"
            data_dir.mkdir()

            # Simulate legacy v2 config without skills keys
            legacy_cfg = {
                "version": 2,
                "agy_cli_path": "",
                "model": "gemini-pro",
                "max_concurrency": 2,
                "stage_timeout_sec": 0,
            }
            (data_dir / "agy_automation_config.json").write_text(
                json.dumps(legacy_cfg, ensure_ascii=False), encoding="utf-8"
            )
            loaded = load_agy_config(data_dir)
            self.assertEqual(loaded["stage_skills"][STAGE_ANALYZE_AND_ASSETS], DEFAULT_STAGE_SKILLS[STAGE_ANALYZE_AND_ASSETS])
            self.assertEqual(loaded["stage_skills"][STAGE_EDIT_AND_MERGE_VIDEO], DEFAULT_STAGE_SKILLS[STAGE_EDIT_AND_MERGE_VIDEO])
            self.assertEqual(loaded["stage_skills"]["plan_story_bgm"], DEFAULT_STAGE_SKILLS["plan_story_bgm"])
            self.assertEqual(loaded["stage_skills"][STAGE_DISTILL_ATLAS_CARD], ["创作图鉴提炼大师"])

            # v6 config with empty distill_atlas_card migrates to default skill on v7, while explicit [] on v7 stays []
            v6_cfg = {
                "version": 6,
                "stage_skills": {STAGE_DISTILL_ATLAS_CARD: []},
            }
            (data_dir / "v6_cfg.json").write_text(json.dumps(v6_cfg), encoding="utf-8")
            self.assertEqual(
                normalize_agy_config(v6_cfg)["stage_skills"][STAGE_DISTILL_ATLAS_CARD],
                ["创作图鉴提炼大师"],
            )
            self.assertEqual(
                normalize_agy_config({"version": 7, "stage_skills": {STAGE_DISTILL_ATLAS_CARD: []}})["stage_skills"][STAGE_DISTILL_ATLAS_CARD],
                [],
            )

            # Save custom skills_dir + explicit empty [] for rework_assets + custom binding for Step 8
            custom_skills_dir = str(Path(tmp) / "my_skills")
            loaded["skills_dir"] = custom_skills_dir
            loaded["stage_skills"][STAGE_REWORK_ASSETS] = []
            loaded["stage_skills"][STAGE_EDIT_AND_MERGE_VIDEO] = ["CustomEditSkill"]
            save_agy_config(data_dir, loaded)

            reloaded = load_agy_config(data_dir)
            self.assertEqual(reloaded["skills_dir"], custom_skills_dir)
            self.assertEqual(reloaded["stage_skills"][STAGE_REWORK_ASSETS], [])
            self.assertEqual(reloaded["stage_skills"][STAGE_EDIT_AND_MERGE_VIDEO], ["CustomEditSkill"])

            # Partial update via AgyRunnerManager MUST preserve skills settings
            from PyQt6.QtWidgets import QApplication
            _app = QApplication.instance() or QApplication([])
            runner = AgyRunnerManager(data_dir)
            runner.update_config({"max_concurrency": 4})
            after_partial = runner.get_config()
            self.assertEqual(after_partial["max_concurrency"], 4)
            self.assertEqual(after_partial["skills_dir"], custom_skills_dir)
            self.assertEqual(after_partial["stage_skills"][STAGE_REWORK_ASSETS], [])
            self.assertEqual(after_partial["stage_skills"][STAGE_EDIT_AND_MERGE_VIDEO], ["CustomEditSkill"])

    def test_02_discovery_live_updates_external_paths_and_safe_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            skills_root = base / "skills_lib"
            _write_skill(skills_root / "StoryFlow-全流程总控", "StoryFlow-全流程总控", "总控流程技能")
            _write_skill(skills_root / "StoryFlow-1-参考拆解与爆款剧本", "StoryFlow-1", "拆镜与爆款剧本")
            custom_md = _write_skill(skills_root / "MyCustomScriptV2", "自研爆款剧本V2", "初始描述")

            # External skill folder & single .md outside skills_root
            ext_folder = base / "outside" / "ExtDirectorSkill"
            _write_skill(ext_folder, "外部导演运镜技能", "自定义分镜与运镜")
            (ext_folder / "scripts").mkdir(parents=True, exist_ok=True)
            (ext_folder / "scripts" / "check.py").write_text("print('ok')\n", encoding="utf-8")

            ext_single_md = base / "outside" / "custom_edit_rules.md"
            ext_single_md.write_text("# 专属极速精剪规范\n请保留高潮前 0.2s 停顿。\n", encoding="utf-8")

            cfg = normalize_agy_config({
                "skills_dir": str(skills_root),
                "extra_skill_paths": [str(ext_folder), str(ext_single_md)],
            })
            found = discover_available_skills(cfg)
            ids = [f["id"] for f in found]
            # StoryFlow-* sorted first among skills_dir entries
            self.assertEqual(ids[0], "StoryFlow-全流程总控")
            self.assertEqual(ids[1], "StoryFlow-1-参考拆解与爆款剧本")
            self.assertIn("MyCustomScriptV2", ids)
            self.assertEqual(len(found), 5)

            # Live edit on disk reflects immediately on next scan without re-importing
            _write_skill(skills_root / "MyCustomScriptV2", "自研爆款剧本V2-已升级", "升级后的最新规则")
            found2 = discover_available_skills(cfg)
            hit = next(x for x in found2 if x["id"] == "MyCustomScriptV2")
            self.assertEqual(hit["name"], "自研爆款剧本V2-已升级")
            self.assertEqual(hit["description"], "升级后的最新规则")
            self.assertEqual(Path(hit["skill_md_path"]).resolve(), custom_md.resolve())

            # Safe import of external skill folder (preserves scripts/)
            ok, folder_id, msg = import_skill_into_skills_dir(ext_folder, cfg)
            self.assertTrue(ok, msg)
            self.assertEqual(folder_id, "ExtDirectorSkill")
            self.assertTrue((skills_root / "ExtDirectorSkill" / "SKILL.md").is_file())
            self.assertTrue((skills_root / "ExtDirectorSkill" / "scripts" / "check.py").is_file())

            # Safe import of single .md file -> wrapped as <stem>/SKILL.md
            ok2, folder_id2, msg2 = import_skill_into_skills_dir(ext_single_md, cfg)
            self.assertTrue(ok2, msg2)
            self.assertEqual(folder_id2, "custom_edit_rules")
            self.assertTrue((skills_root / "custom_edit_rules" / "SKILL.md").is_file())

            # Path traversal guard
            ok_bad, _fid, _msg = import_skill_into_skills_dir(ext_single_md, cfg, target_name="../../evil")
            self.assertTrue(ok_bad is False or (skills_root / folder_id2).exists())
            # Ensure nothing escaped skills_root
            self.assertFalse((base / "evil").exists())

    def test_03_build_stage_prompt_injects_dynamic_skills_for_all_stages(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            skills_root = base / "skills_lib"
            md_new_script = _write_skill(skills_root / "NewScriptPro", "新版剧本大师", "强化反转节奏")
            md_ext_video = _write_skill(base / "ext_vid_skill", "自定义视频编排", "多引擎定制")
            md_edit = base / "custom_edit.md"
            md_edit.write_text("# 自定义剪辑技能\n", encoding="utf-8")
            md_atlas = _write_skill(skills_root / "AtlasMaster", "图鉴提炼专家", "提炼高质感卡牌")

            cfg = normalize_agy_config({
                "skills_dir": str(skills_root),
                "extra_skill_paths": [str(base / "ext_vid_skill"), str(md_edit)],
                "stage_skills": {
                    STAGE_ANALYZE_AND_ASSETS: ["NewScriptPro"],
                    STAGE_REWORK_ASSETS: [],
                    STAGE_PLAN_STORY_VIDEOS: [canonicalize_external_skill_path(base / "ext_vid_skill")],
                    STAGE_EDIT_AND_MERGE_VIDEO: [str(md_edit.resolve())],
                    STAGE_DISTILL_ATLAS_CARD: ["AtlasMaster"],
                },
            })

            ctx = {"project_name": "T001-demo", "project_dir": str(base / "proj")}

            # Step 2: should contain NewScriptPro and NOT old StoryFlow-1
            p2 = build_stage_prompt(STAGE_ANALYZE_AND_ASSETS, ctx, agy_config=cfg)
            self.assertIn(str(md_new_script.resolve()), p2)
            self.assertIn("新版剧本大师", p2)
            self.assertNotIn("StoryFlow-1-参考拆解与爆款剧本", p2)

            # Step 3: explicitly empty [] -> no StoryFlow-2 path injected
            p3 = build_stage_prompt(STAGE_REWORK_ASSETS, ctx, agy_config=cfg)
            self.assertNotIn("StoryFlow-2-FlowCue资产与服色档案", p3)
            self.assertIn("未绑定额外外部技能", p3)

            # Step 6: external skill folder resolved to its SKILL.md
            p6 = build_stage_prompt(STAGE_PLAN_STORY_VIDEOS, ctx, agy_config=cfg)
            self.assertIn(str(md_ext_video.resolve()), p6)
            self.assertIn("自定义视频编排", p6)

            # Step 8: custom edit skill injected when bound, omitted when unbound
            p8 = build_stage_prompt(STAGE_EDIT_AND_MERGE_VIDEO, ctx, agy_config=cfg)
            self.assertIn(str(md_edit.resolve()), p8)
            self.assertNotIn("去读取无关技能文档", p8)

            cfg_no_edit = normalize_agy_config({
                "skills_dir": str(skills_root),
                "stage_skills": {STAGE_EDIT_AND_MERGE_VIDEO: []},
            })
            p8_plain = build_stage_prompt(STAGE_EDIT_AND_MERGE_VIDEO, ctx, agy_config=cfg_no_edit)
            self.assertIn("去读取无关技能文档", p8_plain)

            # Step 9: atlas distill custom skill injected
            p9 = build_stage_prompt(STAGE_DISTILL_ATLAS_CARD, ctx, agy_config=cfg)
            self.assertIn(str(md_atlas.resolve()), p9)
            self.assertIn("图鉴提炼专家", p9)

            # Verify resolve_stage_skill_entries order
            entries = resolve_stage_skill_entries(STAGE_PLAN_STORY_VIDEOS, cfg)
            self.assertEqual(len(entries), 1)
            self.assertTrue(entries[0]["exists"])
            self.assertEqual(Path(entries[0]["skill_dir"]).resolve(), (base / "ext_vid_skill").resolve())

    def test_04_ui_widget_and_agy_config_dialog_integration(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication
        from views.agy_config_dialog import AgyConfigDialog

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = base / "appdata"
            data_dir.mkdir()
            skills_root = base / "skills_lib"
            _write_skill(skills_root / "StoryFlow-全流程总控", "StoryFlow-全流程总控", "总控")
            _write_skill(skills_root / "StoryFlow-1-参考拆解与爆款剧本", "StoryFlow-1", "剧本")
            _write_skill(skills_root / "BrandNewSkill", "全新自研技能", "自定义创新逻辑")

            save_agy_config(data_dir, {
                "skills_dir": str(skills_root),
                "stage_skills": {
                    STAGE_ANALYZE_AND_ASSETS: ["StoryFlow-全流程总控", "StoryFlow-1-参考拆解与爆款剧本"],
                },
            })

            runner = AgyRunnerManager(data_dir)
            # initial_tab=1 MUST still open Queue tab for backwards compatibility
            dlg_q = AgyConfigDialog(runner, initial_tab=1)
            self.assertEqual(dlg_q.tabs.currentIndex(), 1)
            self.assertEqual(dlg_q.tabs.count(), 3)
            self.assertIn("技能", dlg_q.tabs.tabText(2))
            dlg_q.close()

            # Open directly on Tab 2 (Skills)
            dlg = AgyConfigDialog(runner, initial_tab=2)
            app.processEvents()
            sw = dlg.skills_widget
            self.assertEqual(sw.list_stages.count(), len(STAGE_ORDER))
            self.assertEqual(sw.list_skills.count(), 3)

            # Check the 3rd item (BrandNewSkill) to enable it for Step 2
            target_item = None
            for r in range(sw.list_skills.count()):
                it = sw.list_skills.item(r)
                ent = it.data(Qt.ItemDataRole.UserRole)
                if ent and ent.get("id") == "BrandNewSkill":
                    target_item = it
                    break
            self.assertIsNotNone(target_item)
            target_item.setCheckState(Qt.CheckState.Checked)
            app.processEvents()

            # Move BrandNewSkill up by 1 slot
            sw._move_selected_skill(-1)
            app.processEvents()

            # Save via dialog
            dlg._save_settings()
            app.processEvents()

            saved = load_agy_config(data_dir)
            self.assertEqual(
                saved["stage_skills"][STAGE_ANALYZE_AND_ASSETS],
                ["StoryFlow-全流程总控", "BrandNewSkill", "StoryFlow-1-参考拆解与爆款剧本"],
            )
            dlg.close()

    def test_5_analyze_and_keyframes_stage_auto_binding_prompt_and_ui_buttons(self):
        """Step 2B (analyze_and_keyframes) auto-migrates to StoryFlow-3D, builds direct-keyframe prompt, and shows dual buttons in Keyframes tab."""
        from models.agy_config import AGY_CONFIG_VERSION, normalize_agy_config
        from services.agy_stage_prompts import STAGE_ANALYZE_AND_KEYFRAMES, STAGE_META

        # 1) Default & v8 -> v9 migration auto-selects StoryFlow-3D-短片分析与直出关键帧 without touching other stages
        self.assertIn(STAGE_ANALYZE_AND_KEYFRAMES, STAGE_ORDER)
        self.assertIn(STAGE_ANALYZE_AND_KEYFRAMES, STAGE_META)
        self.assertEqual(
            DEFAULT_STAGE_SKILLS[STAGE_ANALYZE_AND_KEYFRAMES],
            ["StoryFlow-3D-短片分析与直出关键帧"],
        )
        old_v8 = {
            "version": 8,
            "stage_skills": {
                STAGE_ANALYZE_AND_ASSETS: ["CustomAssetSkill"],
            },
        }
        migrated = normalize_agy_config(old_v8)
        self.assertEqual(migrated["version"], AGY_CONFIG_VERSION)
        self.assertEqual(migrated["stage_skills"][STAGE_ANALYZE_AND_ASSETS], ["CustomAssetSkill"])
        self.assertEqual(
            migrated["stage_skills"][STAGE_ANALYZE_AND_KEYFRAMES],
            ["StoryFlow-3D-短片分析与直出关键帧"],
        )

        # 2) Prompt includes direct-keyframes instructions & bound skill
        with tempfile.TemporaryDirectory() as tmp:
            skills_root = Path(tmp) / "skills"
            _write_skill(
                skills_root / "StoryFlow-3D-短片分析与直出关键帧",
                "StoryFlow-3D-短片分析与直出关键帧",
                "跳过资产直出关键帧短片专精",
            )
            cfg = normalize_agy_config({"skills_dir": str(skills_root)})
            entries = resolve_stage_skill_entries(STAGE_ANALYZE_AND_KEYFRAMES, cfg)
            self.assertEqual(len(entries), 1)
            self.assertTrue(entries[0]["exists"])
            prompt = build_stage_prompt(
                STAGE_ANALYZE_AND_KEYFRAMES,
                {
                    "project_name": "T000999-测试-待分析-2026-12-27",
                    "project_dir": str(Path(tmp) / "proj"),
                    "projects_root_dir": tmp,
                    "intake": {"task_code": "T000999", "manager": "测试", "ref_url": "https://example.com/v.mp4"},
                },
                agy_config=cfg,
            )
            self.assertIn("StoryFlow-3D-短片分析与直出关键帧", prompt)
            self.assertIn("flowcue_rename_gpt_project", prompt)
            self.assertIn("direct_keyframes_mode", prompt)
            self.assertIn("--allow-direct-keyframes", prompt)
            self.assertIn('stage="keyframes"', prompt)

        # 3) UI: Keyframes tab shows BOTH ⚡ AI分析+写关键帧 and 🤖 AI写关键帧; Assets tab shows 🤖 AI分析+写资产
        import types
        from PyQt6.QtWidgets import QApplication
        from models.gpt_image_model import GPT_STAGE_ASSETS, GPT_STAGE_KEYFRAMES
        from views.gpt_image_tab import GptImageTabWidget

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            fake_cfg = types.SimpleNamespace(data_dir=Path(tmp))
            tab = GptImageTabWidget(
                plugin_server=None,
                config_manager=fake_cfg,
                main_window=None,
                parent=None,
            )
            try:
                tab.stage_tab_bar.setCurrentIndex(0)  # Assets
                app.processEvents()
                self.assertEqual(tab._current_stage, GPT_STAGE_ASSETS)
                self.assertFalse(tab.btn_ai_analyze_assets.isHidden())
                self.assertTrue(tab.btn_ai_analyze_keyframes.isHidden())
                self.assertTrue(tab.btn_ai_gen_keyframes.isHidden())

                tab.stage_tab_bar.setCurrentIndex(1)  # Keyframes
                app.processEvents()
                self.assertEqual(tab._current_stage, GPT_STAGE_KEYFRAMES)
                self.assertTrue(tab.btn_ai_analyze_assets.isHidden())
                self.assertFalse(tab.btn_ai_analyze_keyframes.isHidden())
                self.assertFalse(tab.btn_ai_gen_keyframes.isHidden())
            finally:
                if hasattr(tab, "cleanup"):
                    tab.cleanup()
                tab.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
