# -*- coding: utf-8 -*-
"""
Unit & headless GUI integration tests for:
1. BrowserManagerModel Flow Pro / Flow Ultra groups migration & gemini_url persistence
2. BgmLibraryModel local music library management, tag-in-filename rename, trash delete & Gemini task queue
3. FlowCueMCPCore BGM tools & story_edit_notes brief generation
4. agy_config v5 -> v6 migration & STAGE_PLAN_STORY_BGM prompt
5. PluginServer gemini platform routing & headless BgmLibraryTabWidget / StoryReviewWidget
"""
from __future__ import annotations

import base64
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

from models.agy_config import (  # noqa: E402
    AGY_CONFIG_VERSION,
    DEFAULT_STAGE_SKILLS,
    normalize_agy_config,
)
from models.bgm_library_model import (  # noqa: E402
    TRASH_DIR_NAME,
    BgmLibraryModel,
    build_tagged_filename,
    normalize_tags,
    parse_tags_and_title,
)
from models.browser_manager_model import (  # noqa: E402
    DEFAULT_GEMINI_URL,
    BrowserManagerModel,
)
from models.story_edit_notes import (  # noqa: E402
    build_ai_edit_brief_markdown,
    load_project_edit_notes,
    save_project_edit_notes,
)
from services.agy_stage_prompts import (  # noqa: E402
    STAGE_EDIT_AND_MERGE_VIDEO,
    STAGE_PLAN_STORY_BGM,
    build_stage_prompt,
)
from services.mcp_core import FlowCueMCPCore  # noqa: E402
from services.plugin_server import PluginServer  # noqa: E402


class TestBgmLibraryAndGroups(unittest.TestCase):
    def test_01_browser_manager_migration_pro_ultra_and_gemini_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "appdata"
            data_dir.mkdir(parents=True, exist_ok=True)
            cfg_path = data_dir / ".browser_manager.json"
            legacy_payload = {
                "groups": ["默认分组", "Flow分组", "RunningHub分组"],
                "group_colors": {
                    "默认分组": "#64748B",
                    "Flow分组": "#2563EB",
                    "RunningHub分组": "#059669",
                },
                "profiles": [
                    {
                        "id": "p_legacy_1",
                        "name": "账号1",
                        "group": "Flow分组",
                        "groups": ["Flow分组"],
                        "user_data_dir": str(Path(tmp) / "ud1"),
                        "exe_path": "chrome.exe",
                        "enabled": True,
                    }
                ],
            }
            cfg_path.write_text(json.dumps(legacy_payload, ensure_ascii=False), encoding="utf-8")

            bm = BrowserManagerModel(data_dir)
            self.assertIn("Flow Pro分组", bm.groups)
            self.assertIn("Flow Ultra分组", bm.groups)
            self.assertEqual(bm.group_colors.get("Flow Pro分组"), "#0284C7")
            self.assertEqual(bm.group_colors.get("Flow Ultra分组"), "#9333EA")
            self.assertEqual(len(bm.profiles), 1)

            prof = bm.profiles[0]
            self.assertEqual(prof["id"], "p_legacy_1")
            self.assertEqual(prof["gemini_url"], DEFAULT_GEMINI_URL)
            self.assertEqual(bm.get_effective_url(prof, platform="gemini"), DEFAULT_GEMINI_URL)

            custom_gem_url = "https://gemini.google.com/app/custom_music_room"
            bm.remember_url_for_profile("p_legacy_1", custom_gem_url, target_mode="gemini")
            bm2 = BrowserManagerModel(data_dir)
            reloaded_prof = bm2.get_profile("p_legacy_1")
            self.assertIsNotNone(reloaded_prof)
            self.assertEqual(bm2.get_effective_url(reloaded_prof, platform="gemini"), custom_gem_url)

    def test_02_bgm_library_tags_scan_retag_delete_and_tasks(self):
        self.assertEqual(normalize_tags("温暖治愈, 亲情，温暖治愈"), ["温暖治愈", "亲情"])
        self.assertEqual(build_tagged_filename("雨夜告白", ["温暖治愈", "反转高燃"], "mp3"), "[温暖治愈_反转高燃]_雨夜告白.mp3")
        self.assertEqual(parse_tags_and_title("[紧张悬疑_反转]_黑夜迫近"), (["紧张悬疑", "反转"], "黑夜迫近"))

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = base / "appdata"
            lib_dir = base / "bgm_lib"
            ext_src = base / "raw_bgm.mp3"
            ext_src.write_bytes(b"ID3" + b"\x00" * 6000)

            model = BgmLibraryModel(data_dir, lib_dir)
            imp = model.import_audio_file(ext_src, title="街头微光", tags=["温暖治愈"])
            self.assertTrue(Path(imp["path"]).is_file())
            self.assertEqual(imp["filename"], "[温暖治愈]_街头微光.mp3")

            tracks_all = model.scan_tracks()
            self.assertEqual(len(tracks_all), 1)
            self.assertEqual(model.scan_tracks(tag_filter="温暖治愈")[0]["title"], "街头微光")
            self.assertEqual(model.scan_tracks(search_text="街头")[0]["filename"], "[温暖治愈]_街头微光.mp3")
            self.assertEqual(model.scan_tracks(tag_filter="紧张悬疑"), [])

            # Rename & retag on disk
            old_p = Path(imp["path"])
            renamed = model.rename_and_retag_track(old_p, "破晓反转", ["紧张悬疑", "反转高燃"])
            new_p = Path(renamed["path"])
            self.assertFalse(old_p.exists())
            self.assertTrue(new_p.is_file())
            self.assertEqual(new_p.name, "[紧张悬疑_反转高燃]_破晓反转.mp3")

            # Favorite toggle
            self.assertTrue(model.toggle_favorite(new_p))
            self.assertTrue(model.scan_tracks()[0]["favorite"])

            # Delete safely moves into 回收站/
            trashed = model.delete_track(new_p)
            self.assertFalse(new_p.exists())
            self.assertTrue(trashed.is_file())
            self.assertEqual(trashed.parent.name, TRASH_DIR_NAME)

            # Task queue CRUD (canonical & alias keys)
            proj_dir = base / "stories" / "01_街头善意反转"
            proj_dir.mkdir(parents=True, exist_ok=True)
            created = model.add_tasks(
                [
                    {
                        "title": "反转暖钢琴",
                        "tags": ["温暖治愈", "反转高燃"],
                        "prompt": "Warm felt piano, instrumental only, no vocals, no lyrics",
                        "project_name": proj_dir.name,
                        "project_dir": str(proj_dir),
                    },
                    {
                        "task_id": "bgm_temp_del",
                        "title": "临时删除项",
                        "prompt": "Soft ambient pad, instrumental only, no vocals",
                        "linked_project_name": "",
                        "linked_project_dir": "",
                    },
                ]
            )
            self.assertEqual(len(created), 2)
            t_main = created[0]
            self.assertEqual(t_main["linked_project_name"], proj_dir.name)
            self.assertEqual(t_main["linked_project_dir"], str(proj_dir))

            model.update_task(t_main["task_id"], status="failed", error="网络超时")
            self.assertEqual(len(model.list_tasks(status="failed")), 1)
            self.assertEqual(model.reset_failed_or_running_tasks(include_running=False), 1)
            self.assertEqual(len(model.list_tasks(status="pending")), 2)

            self.assertEqual(model.delete_tasks(["bgm_temp_del"]), 1)
            self.assertEqual(len(model.list_tasks()), 1)

            # save_generated_audio saves MP3, marks task done, and auto-binds project edit_notes.json
            fake_mp3 = b"ID3" + b"\x11\x22" * 3000
            saved = model.save_generated_audio(t_main["task_id"], fake_mp3, ext=".mp3", original_filename="gen.mp3")
            self.assertTrue(saved["linked_updated"])
            self.assertTrue(Path(saved["track"]["path"]).is_file())
            self.assertEqual(saved["task"]["status"], "done")

            notes = load_project_edit_notes(proj_dir, proj_dir.name)
            self.assertEqual(notes["bgm_config"]["mode"], "library")
            self.assertEqual(Path(notes["bgm_config"]["bgm_path"]).resolve(), Path(saved["track"]["path"]).resolve())

    def test_03_mcp_core_bgm_tools_and_edit_brief(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = base / "appdata"
            story_root = base / "stories"
            proj_dir = story_root / "02_雨夜救猫"
            proj_dir.mkdir(parents=True, exist_ok=True)

            core = FlowCueMCPCore(data_dir, notify_ui=False)
            lib_dir = base / "custom_bgm"
            lib_dir.mkdir(parents=True, exist_ok=True)
            cm = core._cm()
            cm.bgm_library_dir = str(lib_dir)
            cm.story_root_dir = str(story_root)
            cm.save()

            sample_mp3 = lib_dir / "[温暖治愈]_雨停微光.mp3"
            sample_mp3.write_bytes(b"ID3" + b"\x00" * 5000)

            lib_res = core.list_bgm_library()
            self.assertEqual(lib_res["count"], 1)
            self.assertEqual(lib_res["tracks"][0]["title"], "雨停微光")

            add_res = core.add_bgm_tasks(
                [
                    {
                        "title": "救猫暖流",
                        "tags": ["温暖治愈"],
                        "prompt": "Gentle acoustic guitar and piano, instrumental only, no vocals, no lyrics",
                        "linked_project_name": proj_dir.name,
                        "linked_project_dir": str(proj_dir),
                    }
                ]
            )
            self.assertTrue(add_res["ok"])
            self.assertEqual(add_res["added_count"], 1)
            tid = add_res["tasks"][0]["task_id"]

            list_t = core.list_bgm_tasks(project_name="雨夜救猫")
            self.assertEqual(list_t["count"], 1)

            set_res = core.set_project_bgm(
                str(proj_dir),
                mode="library",
                bgm_path=str(sample_mp3),
                bgm_title="雨停微光",
                bgm_task_id=tid,
                volume=0.18,
                ducking=True,
            )
            self.assertTrue(set_res["ok"])
            self.assertEqual(set_res["bgm_config"]["mode"], "library")

            brief = build_ai_edit_brief_markdown({"dir": str(proj_dir), "name": proj_dir.name, "segments": []})
            self.assertIn("## 🎵 本片统一配乐配置", brief)
            self.assertIn("雨停微光", brief)

            ref_res = core.refresh_ui(scope="bgm")
            self.assertTrue(ref_res["ok"])
            self.assertEqual(ref_res["event"], "bgm_changed")

    def test_04_agy_config_v6_migration_and_bgm_prompt(self):
        v5_cfg = {
            "version": 5,
            "stage_skills": {
                STAGE_EDIT_AND_MERGE_VIDEO: [],
            },
        }
        migrated = normalize_agy_config(v5_cfg)
        self.assertEqual(AGY_CONFIG_VERSION, 6)
        self.assertEqual(migrated["stage_skills"][STAGE_EDIT_AND_MERGE_VIDEO], DEFAULT_STAGE_SKILLS[STAGE_EDIT_AND_MERGE_VIDEO])
        self.assertEqual(migrated["stage_skills"][STAGE_PLAN_STORY_BGM], DEFAULT_STAGE_SKILLS[STAGE_PLAN_STORY_BGM])

        v6_explicit_empty = {
            "version": 6,
            "stage_skills": {
                STAGE_EDIT_AND_MERGE_VIDEO: [],
                STAGE_PLAN_STORY_BGM: [],
            },
        }
        preserved = normalize_agy_config(v6_explicit_empty)
        self.assertEqual(preserved["stage_skills"][STAGE_EDIT_AND_MERGE_VIDEO], [])
        self.assertEqual(preserved["stage_skills"][STAGE_PLAN_STORY_BGM], [])

        prompt = build_stage_prompt(
            STAGE_PLAN_STORY_BGM,
            {"project_name": "01_测试剧", "project_dir": r"D:\stories\01_测试剧"},
            agy_config=migrated,
        )
        self.assertIn("flowcue_add_bgm_tasks", prompt)

    def test_05_headless_plugin_server_bgm_tab_and_review_widget(self):
        from PyQt6.QtWidgets import QApplication
        from views.bgm_library_tab import BgmLibraryTabWidget
        from views.story_review_widget import StoryReviewWidget

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = base / "appdata"
            lib_dir = base / "bgm_lib"
            proj_dir = base / "stories" / "03_豪门反转"
            proj_dir.mkdir(parents=True, exist_ok=True)

            bm = BrowserManagerModel(data_dir)
            bgm_model = BgmLibraryModel(data_dir, lib_dir)
            class _FakeSocket:
                def __init__(self):
                    self.sent_messages = []

                def sendTextMessage(self, text: str):
                    self.sent_messages.append(text)

            sock_flow = _FakeSocket()
            sock_gem = _FakeSocket()
            ps = PluginServer()
            ps.clients = {
                sock_flow: {"client_id": "flow_1", "platform": "flow", "status": "idle"},
                sock_gem: {"client_id": "gem_1", "platform": "gemini", "status": "idle"},
            }
            self.assertEqual([c["client_id"] for c in ps.get_online_clients("gemini")], ["gem_1"])
            self.assertEqual([c["client_id"] for c in ps.get_online_clients("flow")], ["flow_1"])

            tab = BgmLibraryTabWidget(bgm_model, bm, ps)
            emitted_changes = []
            tab.bgm_library_changed.connect(lambda: emitted_changes.append(True))

            group_items = [tab.cmb_group.itemText(i) for i in range(tab.cmb_group.count())]
            self.assertIn("Flow Pro分组", group_items)
            self.assertIn("Flow Ultra分组", group_items)

            # Add two tasks
            added = bgm_model.add_tasks(
                [
                    {
                        "task_id": "bgm_ok_1",
                        "title": "冷冽弦乐",
                        "tags": ["紧张悬疑"],
                        "prompt": "Tense strings underscore, instrumental only, no vocals",
                        "linked_project_name": proj_dir.name,
                        "linked_project_dir": str(proj_dir),
                    },
                    {
                        "task_id": "bgm_dc_2",
                        "title": "断线测试",
                        "tags": ["反转高燃"],
                        "prompt": "Dramatic cinematic pulse, instrumental only, no vocals",
                    },
                ]
            )
            self.assertEqual(len(added), 2)

            tab._running_batch_id = "batch_test"
            tab._active_client_tasks["gem_1"] = "bgm_ok_1"
            tab._on_hosted_event(
                {
                    "client_id": "gem_1",
                    "type": "gemini_music_task_status",
                    "message": {"task_id": "bgm_ok_1", "status": "running", "progress_text": "正在等待纯音乐..."},
                }
            )
            t1 = next(t for t in bgm_model.list_tasks() if t["task_id"] == "bgm_ok_1")
            self.assertEqual(t1["status"], "running")

            fake_b64 = base64.b64encode(b"ID3" + b"\x22" * 5000).decode("ascii")
            tab._on_hosted_event(
                {
                    "client_id": "gem_1",
                    "type": "gemini_music_task_result",
                    "message": {
                        "task_id": "bgm_ok_1",
                        "request_id": "req_g1",
                        "ok": True,
                        "audio_base64": fake_b64,
                        "ext": ".mp3",
                        "filename": "cold_strings.mp3",
                    },
                }
            )
            app.processEvents()
            self.assertTrue(emitted_changes)
            self.assertTrue(
                any(
                    '"action": "gemini_music_task_result_ack"' in m and '"request_id": "req_g1"' in m
                    for m in sock_gem.sent_messages
                )
            )
            t1_done = next(t for t in bgm_model.list_tasks() if t["task_id"] == "bgm_ok_1")
            self.assertEqual(t1_done["status"], "done")
            self.assertTrue(Path(t1_done["output_path"]).is_file())

            # Simulate client disconnect while second task running
            bgm_model.update_task("bgm_dc_2", status="running", progress_text="生成中...")
            tab._running_batch_id = "batch_test_2"
            tab._active_client_tasks["gem_1"] = "bgm_dc_2"
            tab._on_client_disconnected("gem_1")
            app.processEvents()
            self.assertNotIn("gem_1", tab._active_client_tasks)
            t2_failed = next(t for t in bgm_model.list_tasks() if t["task_id"] == "bgm_dc_2")
            self.assertEqual(t2_failed["status"], "failed")
            self.assertIn("断开", t2_failed["error"])

            # Verify StoryReviewWidget._persist_notes preserves external bgm_config when _bgm_dirty is False
            rw = StoryReviewWidget()
            rw.set_bgm_model_provider(lambda: bgm_model)
            rw.set_project({"name": proj_dir.name, "dir": str(proj_dir), "segments": []})
            # Simulate external update on disk (like save_generated_audio / MCP set_project_bgm)
            disk_notes = load_project_edit_notes(proj_dir, proj_dir.name)
            ext_bgm_path = str((lib_dir / "ext_bgm.mp3").resolve())
            disk_notes["bgm_config"] = {
                "mode": "library",
                "bgm_path": ext_bgm_path,
                "bgm_title": "外部同步配乐",
                "bgm_task_id": "bgm_ext",
                "volume": 0.2,
                "ducking": True,
                "fade_in_s": 0.6,
                "fade_out_s": 1.5,
            }
            save_project_edit_notes(proj_dir, disk_notes)
            # Trigger note persist without changing BGM UI -> must NOT clobber disk bgm_config
            rw._notes_data["global_note"] = "保留外部BGM测试"
            rw._persist_notes(emit_signal=False)
            after_notes = load_project_edit_notes(proj_dir, proj_dir.name)
            self.assertEqual(after_notes["global_note"], "保留外部BGM测试")
            self.assertEqual(after_notes["bgm_config"]["bgm_title"], "外部同步配乐")

            rw.release_media()
            rw.deleteLater()
            tab.player_bar.stop_and_release()
            tab.deleteLater()
            app.processEvents()

    def test_06_gemini_online_status_and_dispatch_regression(self):
        from PyQt6.QtWidgets import QApplication
        from views.bgm_library_tab import BgmLibraryTabWidget

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = base / "appdata"
            lib_dir = base / "bgm_lib"
            bm = BrowserManagerModel(data_dir)
            prof_pro = bm.add_profile({
                "id": "p_gem_pro_1",
                "display_name": "Pro号1",
                "groups": ["Flow Pro分组"],
                "enabled": True,
                "user_data_dir": str(base / "ud_pro1"),
                "exe_path": "chrome.exe",
            })

            class _FakeSocket:
                def __init__(self):
                    self.sent_messages = []

                def sendTextMessage(self, text: str):
                    self.sent_messages.append(text)

            sock = _FakeSocket()
            ps = PluginServer()
            # Initial socket state before online handshake starts as 'low_points'
            ps.clients[sock] = {
                "client_id": "temp_1",
                "email": "",
                "name": "浏览器",
                "remaining_points": 0,
                "points_known": False,
                "status": "low_points",
                "socket": sock,
                "current_batch": None,
                "profile": "",
            }
            ps.on_message_received(
                sock,
                json.dumps({
                    "type": "online",
                    "client_id": "gemini_cli_1",
                    "platform": "gemini",
                    "url": "https://gemini.google.com/app",
                    "instance_id": "FC-TEST1",
                    "launch_profile_id": prof_pro["id"],
                    "ext_version": "2.1.1",
                }),
            )
            gem_clients = ps.get_online_clients("gemini")
            self.assertEqual(len(gem_clients), 1)
            info = gem_clients[0]
            self.assertEqual(info["client_id"], "FC-TEST1@gemini")
            self.assertEqual(info["status"], "idle")
            self.assertEqual(info["launch_profile_id"], prof_pro["id"])

            # Verify BgmLibraryTabWidget still treats a gemini client with legacy 'low_points' as ready
            bgm_model = BgmLibraryModel(data_dir, lib_dir)
            created = bgm_model.add_tasks([{
                "task_id": "bgm_disp_1",
                "title": "测试直派音乐",
                "tags": ["神圣庄重"],
                "prompt": "Sacred piano, instrumental only, no vocals",
            }])
            self.assertEqual(len(created), 1)

            tab = BgmLibraryTabWidget(bgm_model, bm, ps)
            info["status"] = "low_points"
            sock.sent_messages.clear()
            tab._update_online_badge()
            self.assertIn("空闲 1", tab.lbl_online_gemini.text())

            tab._running_batch_id = "batch_disp_reg"
            tab._dispatch_next_tasks()
            app.processEvents()
            self.assertEqual(tab._active_client_tasks.get("FC-TEST1@gemini"), "bgm_disp_1")
            self.assertTrue(
                any('"type": "execute_gemini_music_task"' in m and '"task_id": "bgm_disp_1"' in m for m in sock.sent_messages)
            )
            tab.player_bar.stop_and_release()
            tab.deleteLater()
            app.processEvents()

    def test_07_bgm_tab_auto_starts_plugin_server_and_handles_open_failure(self):
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication
        from views.bgm_library_tab import BgmLibraryTabWidget

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = base / "appdata"
            lib_dir = base / "bgm_lib"
            bm = BrowserManagerModel(data_dir)
            prof_pro = bm.add_profile({
                "id": "p_gem_auto_1",
                "display_name": "Pro配乐测试号",
                "groups": ["Flow Pro分组"],
                "enabled": True,
                "user_data_dir": str(base / "ud_auto1"),
                "exe_path": "chrome.exe",
            })
            bgm_model = BgmLibraryModel(data_dir, lib_dir)
            bgm_model.add_tasks([{
                "task_id": "bgm_auto_1",
                "title": "自动启动识别测试",
                "tags": ["神圣庄重"],
                "prompt": "Warm cinematic strings, instrumental only, no vocals",
            }])

            class _FakeSocket:
                def __init__(self):
                    self.sent_messages = []

                def sendTextMessage(self, text: str):
                    self.sent_messages.append(text)

            class _DummyMainWindow:
                def __init__(self):
                    self.status_updates = 0

                def update_plugin_status_ui(self):
                    self.status_updates += 1

            ps = PluginServer()
            mw = _DummyMainWindow()
            running_state = {"on": False, "start_calls": 0, "start_ok": False}

            def _fake_is_running():
                return running_state["on"]

            def _fake_start():
                running_state["start_calls"] += 1
                if running_state["start_ok"]:
                    running_state["on"] = True
                return running_state["start_ok"]

            with (
                patch.object(ps, "is_running", side_effect=_fake_is_running),
                patch.object(ps, "start", side_effect=_fake_start),
                patch("views.bgm_library_tab.QMessageBox.warning") as mock_warn,
                patch("views.bgm_library_tab.QMessageBox.information") as mock_info,
                patch("views.bgm_library_tab.launch_browser_profile") as mock_launch,
            ):
                tab = BgmLibraryTabWidget(bgm_model, bm, ps, main_window=mw)

                # 1) Server stopped & no clients -> badge explicitly says 未开启识别
                self.assertIn("未开启识别", tab.lbl_online_gemini.text())

                # 2) start() fails -> warning shown, btn_start_gen stays enabled, batch stays None
                tab.start_batch_generation()
                self.assertEqual(running_state["start_calls"], 1)
                self.assertEqual(mw.status_updates, 0)
                self.assertTrue(tab.btn_start_gen.isEnabled())
                self.assertIsNone(tab._running_batch_id)
                self.assertTrue(mock_warn.called)
                mock_warn.reset_mock()

                # 3) start() succeeds, no online client, launch fails -> stop_batch_generation restores UI
                running_state["start_ok"] = True
                mock_launch.return_value = (False, "模拟启动失败")
                tab.start_batch_generation()
                self.assertEqual(running_state["start_calls"], 2)
                self.assertEqual(mw.status_updates, 1)
                self.assertTrue(tab.btn_start_gen.isEnabled())
                self.assertIsNone(tab._running_batch_id)
                self.assertTrue(mock_warn.called)
                mock_warn.reset_mock()

                # 4) Calling _on_open_gemini_browser when stopped triggers start() and returns True on launch ok
                running_state["on"] = False
                mock_launch.return_value = (True, "")
                opened = tab._on_open_gemini_browser()
                self.assertTrue(opened)
                self.assertEqual(running_state["start_calls"], 3)
                self.assertEqual(mw.status_updates, 2)
                self.assertFalse(mock_info.called)

                # 5) Newly launched Gemini client online -> holds during 15s warmup, then dispatches once ready
                sock = _FakeSocket()
                ps.clients = {
                    sock: {
                        "client_id": "FC-AUTO1@gemini",
                        "platform": "gemini",
                        "status": "idle",
                        "launch_profile_id": prof_pro["id"],
                    }
                }
                tab.start_batch_generation()
                self.assertFalse(tab.btn_start_gen.isEnabled())
                self.assertEqual(tab._active_client_tasks, {})
                self.assertIn("预热", tab.lbl_online_gemini.text())

                tab._profile_launch_ts[prof_pro["id"]] -= 30
                tab._dispatch_next_tasks()
                self.assertEqual(tab._active_client_tasks.get("FC-AUTO1@gemini"), "bgm_auto_1")
                self.assertTrue(any('"execute_gemini_music_task"' in m for m in sock.sent_messages))

                tab.stop_batch_generation()
                tab.player_bar.stop_and_release()
                tab.deleteLater()
                app.processEvents()

    def test_08_bgm_parallel_concurrency_warmup_and_auto_retry(self):
        import time
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication
        from models.config_manager import ConfigManager
        from views.bgm_library_tab import BgmLibraryTabWidget

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws_dir = base / "ws"
            ws_dir.mkdir(parents=True, exist_ok=True)
            data_dir = base / "appdata"
            lib_dir = base / "bgm_lib"

            # 1) ConfigManager persists concurrency, warmup, and 0-valued retries/warmup without fallback clobber
            cfg = ConfigManager(str(ws_dir))
            self.assertEqual(cfg.bgm_max_concurrency, 3)
            self.assertEqual(cfg.bgm_launch_warmup_sec, 15)
            self.assertEqual(cfg.bgm_max_retries, 2)
            cfg.bgm_max_concurrency = 4
            cfg.bgm_launch_warmup_sec = 0
            cfg.bgm_max_retries = 0
            self.assertTrue(cfg.save())

            cfg2 = ConfigManager(str(ws_dir))
            self.assertEqual(cfg2.bgm_max_concurrency, 4)
            self.assertEqual(cfg2.bgm_launch_warmup_sec, 0)
            self.assertEqual(cfg2.bgm_max_retries, 0)

            # Restore usable defaults for widget test
            cfg2.bgm_max_concurrency = 3
            cfg2.bgm_launch_warmup_sec = 15
            cfg2.bgm_max_retries = 2

            bm = BrowserManagerModel(data_dir)
            profs = []
            for idx in range(1, 5):
                profs.append(
                    bm.add_profile({
                        "id": f"p_par_{idx}",
                        "display_name": f"并行号{idx}",
                        "groups": ["Flow Pro分组"],
                        "enabled": True,
                        "user_data_dir": str(base / f"ud_{idx}"),
                        "exe_path": "chrome.exe",
                    })
                )

            bgm_model = BgmLibraryModel(data_dir, lib_dir)
            bgm_model.add_tasks([
                {
                    "task_id": f"bgm_p_{idx}",
                    "title": f"并行曲目{idx}",
                    "tags": ["神圣庄重"],
                    "prompt": f"Cinematic score {idx}, instrumental only, no vocals",
                }
                for idx in range(1, 5)
            ])

            class _FakeSocket:
                def __init__(self):
                    self.sent_messages = []

                def sendTextMessage(self, text: str):
                    self.sent_messages.append(text)

            class _DummyMainWindow:
                def __init__(self, config_manager):
                    self.config_manager = config_manager

                def update_plugin_status_ui(self):
                    pass

            ps = PluginServer()
            mw = _DummyMainWindow(cfg2)
            launched_ids = []

            def _fake_launch(prof, _url, attach_profile_tag=False):
                launched_ids.append(prof["id"])
                return True, ""

            with (
                patch.object(ps, "is_running", return_value=True),
                patch.object(ps, "start", return_value=True),
                patch("views.bgm_library_tab.QMessageBox.warning"),
                patch("views.bgm_library_tab.QMessageBox.information"),
                patch("views.bgm_library_tab.launch_browser_profile", side_effect=_fake_launch),
            ):
                tab = BgmLibraryTabWidget(bgm_model, bm, ps, main_window=mw)

                # 2) 4 profiles & 4 tasks with spin_concurrency=3 -> launches 1 immediately + queues 2 (never 4)
                tab.start_batch_generation()
                self.assertEqual(launched_ids, ["p_par_1"])
                self.assertEqual([p["id"] for p in tab._pending_launch_profiles], ["p_par_2", "p_par_3"])
                tab._launch_next_queued_profile()
                tab._launch_next_queued_profile()
                self.assertEqual(launched_ids, ["p_par_1", "p_par_2", "p_par_3"])
                self.assertEqual(tab._pending_launch_profiles, [])

                # 3) Concurrency cap: 3 online ready clients with spin_concurrency=2 -> strictly 2 dispatched
                s1, s2, s3 = _FakeSocket(), _FakeSocket(), _FakeSocket()
                ps.clients = {
                    s1: {"client_id": "gem_1", "platform": "gemini", "status": "idle", "launch_profile_id": "p_par_1"},
                    s2: {"client_id": "gem_2", "platform": "gemini", "status": "idle", "launch_profile_id": "p_par_2"},
                    s3: {"client_id": "gem_3", "platform": "gemini", "status": "idle", "launch_profile_id": "p_par_3"},
                }
                for p in profs:
                    tab._profile_launch_ts[p["id"]] = time.time() - 60
                tab._client_profile_map = {"gem_1": "p_par_1", "gem_2": "p_par_2", "gem_3": "p_par_3"}
                tab.spin_concurrency.setValue(2)
                tab._dispatch_next_tasks()
                self.assertEqual(len(tab._active_client_tasks), 2)
                self.assertEqual(set(tab._active_client_tasks.keys()), {"gem_1", "gem_2"})

                # 4) Startup-warmup transient error requeues WITHOUT consuming _task_retry_counts
                t_first = tab._active_client_tasks["gem_1"]
                tab._client_connected_ts["gem_1"] = time.time()
                tab._on_hosted_event({
                    "client_id": "gem_1",
                    "type": "gemini_music_task_result",
                    "message": {
                        "task_id": t_first,
                        "ok": False,
                        "error": "未找到 Gemini 底部 '+' 上传与工具按钮（页面可能仍在加载）",
                    },
                })
                t_state = next(t for t in bgm_model.list_tasks() if t["task_id"] == t_first)
                self.assertEqual(t_state["status"], "pending")
                self.assertIn("浏览器启动中", t_state["progress_text"])
                self.assertEqual(tab._task_retry_counts.get(t_first, 0), 0)
                self.assertEqual(tab._task_startup_requeues.get(t_first, 0), 1)

                # 5) Normal failure retries up to spin_max_retries=2 and prefers rotating to a DIFFERENT idle client
                tab._client_connected_ts["gem_1"] = time.time() - 120
                tab._profile_launch_ts["p_par_1"] = time.time() - 120
                tab._client_ready_at.pop("gem_1", None)
                tab._task_retry_after.pop(t_first, None)
                tab._active_client_tasks["gem_1"] = t_first
                bgm_model.update_task(t_first, status="running", progress_text="生成中...")
                tab._on_hosted_event({
                    "client_id": "gem_1",
                    "type": "gemini_music_task_result",
                    "message": {
                        "task_id": t_first,
                        "ok": False,
                        "error": "未能捕获 Gemini MP3 下载地址",
                    },
                })
                t_retry1 = next(t for t in bgm_model.list_tasks() if t["task_id"] == t_first)
                self.assertEqual(t_retry1["status"], "pending")
                self.assertEqual(t_retry1["progress_text"], "待重试 (1/2)")
                self.assertEqual(tab._task_retry_counts.get(t_first), 1)

                # Clear retry_after and let gem_1 & gem_3 compete -> gem_3 MUST be picked over gem_1
                tab._task_retry_after.pop(t_first, None)
                tab._client_ready_at.pop("gem_1", None)
                tab._active_client_tasks.clear()
                tab.spin_concurrency.setValue(3)
                # Put all other tasks done so only t_first is pending
                for t in bgm_model.list_tasks():
                    if t["task_id"] != t_first:
                        bgm_model.update_task(t["task_id"], status="done")
                tab._dispatch_next_tasks()
                assigned_clients = [c for c, tid in tab._active_client_tasks.items() if tid == t_first]
                self.assertEqual(len(assigned_clients), 1)
                self.assertNotEqual(assigned_clients[0], "gem_1", "Retry should prefer another idle browser over gem_1")

                # Exhaust second retry -> next failure marks failed
                c_rot = assigned_clients[0]
                tab._client_connected_ts[c_rot] = time.time() - 120
                tab._profile_launch_ts[tab._client_profile_map[c_rot]] = time.time() - 120
                tab._on_hosted_event({
                    "client_id": c_rot,
                    "type": "gemini_music_task_result",
                    "message": {"task_id": t_first, "ok": False, "error": "未能捕获 Gemini MP3 下载地址"},
                })
                self.assertEqual(tab._task_retry_counts.get(t_first), 2)
                tab._active_client_tasks[c_rot] = t_first
                bgm_model.update_task(t_first, status="running", progress_text="生成中...")
                tab._on_hosted_event({
                    "client_id": c_rot,
                    "type": "gemini_music_task_result",
                    "message": {"task_id": t_first, "ok": False, "error": "未能捕获 Gemini MP3 下载地址"},
                })
                t_final = next(t for t in bgm_model.list_tasks() if t["task_id"] == t_first)
                self.assertEqual(t_final["status"], "failed")

                # 6) Account-level quota failure excludes client/profile and requeues task for another browser
                tab._running_batch_id = "batch_quota_test"
                bgm_model.update_task("bgm_p_4", status="running", progress_text="生成中...")
                tab._task_retry_counts.pop("bgm_p_4", None)
                tab._active_client_tasks["gem_2"] = "bgm_p_4"
                tab._on_hosted_event({
                    "client_id": "gem_2",
                    "type": "gemini_music_task_result",
                    "message": {"task_id": "bgm_p_4", "ok": False, "error": "Gemini 返回提示: 已达到上限"},
                })
                self.assertIn("gem_2", tab._excluded_clients)
                self.assertIn("p_par_2", tab._excluded_profiles)
                t4 = next(t for t in bgm_model.list_tasks() if t["task_id"] == "bgm_p_4")
                self.assertEqual(t4["status"], "pending")
                self.assertEqual(t4["progress_text"], "待重试 (1/2)")

                tab.stop_batch_generation()
                tab.player_bar.stop_and_release()
                tab.deleteLater()
                app.processEvents()

    def test_09_split_tabs_idle_reset_dedup_locate_and_autoclose(self):
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication
        from views.bgm_library_tab import BgmLibraryTabWidget

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = base / "appdata"
            lib_dir = base / "bgm_lib"
            bm = BrowserManagerModel(data_dir)
            prof = bm.add_profile({
                "id": "p_dedup_1",
                "display_name": "LD号",
                "groups": ["Flow Pro分组"],
                "enabled": True,
                "user_data_dir": str(base / "ud_ld"),
                "profile_dir": "Default",
                "instance_id": "FC-DEDUP1",
                "exe_path": "chrome.exe",
            })

            class _FakeSocket:
                def __init__(self):
                    self.sent_messages = []

                def sendTextMessage(self, text: str):
                    self.sent_messages.append(text)

            sock = _FakeSocket()
            ps = PluginServer()
            ps.clients = {
                sock: {
                    "client_id": "FC-DEDUP1@gemini",
                    "instance_id": "FC-DEDUP1",
                    "platform": "gemini",
                    "status": "busy",
                    "current_batch": "b1",
                    # Intentionally omit launch_profile_id to verify match_client_to_profile dedup!
                    "user_data_dir": str(base / "ud_ld"),
                    "profile_dir": "Default",
                }
            }

            # 1) Origin whitelist accepts gemini.google.com
            self.assertTrue(ps._is_allowed_origin("https://gemini.google.com"))
            self.assertTrue(ps._is_allowed_origin("https://sub.gemini.google.com"))

            # 2) gemini_music_task_result MUST reset client status from busy -> idle
            ps.on_message_received(
                sock,
                json.dumps({
                    "type": "gemini_music_task_result",
                    "platform": "gemini",
                    "task_id": "t_reset",
                    "request_id": "req_r1",
                    "ok": False,
                    "error": "test err",
                }),
            )
            self.assertEqual(ps.clients[sock]["status"], "idle")
            self.assertIsNone(ps.clients[sock]["current_batch"])

            bgm_model = BgmLibraryModel(data_dir, lib_dir)
            bgm_model.add_tasks([{
                "task_id": "bgm_loc_1",
                "title": "定位测试曲",
                "tags": ["神圣庄重"],
                "prompt": "Warm piano underscore, instrumental only",
            }])

            with (
                patch.object(ps, "is_running", return_value=True),
                patch.object(ps, "start", return_value=True),
                patch.object(ps, "locate_client", return_value=(True, "ok")) as mock_locate,
                patch("views.bgm_library_tab.QMessageBox.information"),
                patch("views.bgm_library_tab.QMessageBox.warning"),
                patch("views.bgm_library_tab.launch_browser_profile") as mock_launch,
            ):
                tab = BgmLibraryTabWidget(bgm_model, bm, ps)
                try:
                    # 3) Separate sub-tabs: 📚 配乐库 & 🎵 生成音乐
                    self.assertEqual(tab.sub_tabs.count(), 2)
                    self.assertIn("配乐库", tab.sub_tabs.tabText(0))
                    self.assertIn("生成音乐", tab.sub_tabs.tabText(1))

                    # 4) Anti-duplicate: _on_open_gemini_browser MUST NOT re-launch already-online LD profile
                    opened = tab._on_open_gemini_browser()
                    self.assertFalse(opened)
                    mock_launch.assert_not_called()

                    # 5) Manual allocate & double-click activate/locate on BOTH tables
                    cnt = tab.on_allocate_tasks()
                    self.assertEqual(cnt, 1)
                    tab._on_browser_double_clicked(0, 0)
                    mock_locate.assert_called_with("FC-DEDUP1@gemini")
                    mock_locate.reset_mock()
                    tab._on_task_table_double_clicked(0, 3)
                    mock_locate.assert_called_with("FC-DEDUP1@gemini")

                    # 6) Empty-window / completion auto-close triggers close_browser RPC
                    tab._running_batch_id = "bgm_wave_close"
                    tab._rolling_mode = True
                    tab._rolling_auto_close = True
                    tab._adopted_rolling_cids.add("FC-DEDUP1@gemini")
                    with patch("views.bgm_hosted_mixin.close_browser_profile", return_value=(True, "closed")) as mock_close:
                        tab._close_gemini_client("FC-DEDUP1@gemini", reason="队列已完成")
                        self.assertTrue(mock_close.called)
                finally:
                    tab.stop_batch_generation()
                    tab.player_bar.stop_and_release()
                    tab.deleteLater()
                    app.processEvents()

    def test_10_v3_bgm_orchestrator_save_bytes_and_origin(self):
        import asyncio
        from backend.async_plugin_gateway import is_allowed_ws_origin
        from backend.bgm_orchestrator import HeadlessBgmOrchestrator
        from backend.event_bus import UIEventBus

        self.assertTrue(is_allowed_ws_origin("https://gemini.google.com"))
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = base / "appdata"
            lib_dir = base / "bgm_lib"
            bgm_model = BgmLibraryModel(data_dir, lib_dir)
            bgm_model.add_tasks([{
                "task_id": "bgm_v3_1",
                "title": "V3测试纯音乐",
                "tags": ["温暖治愈"],
                "prompt": "Warm piano, instrumental only",
            }])
            bm = BrowserManagerModel(data_dir)
            bus = UIEventBus()

            class _FakeGw:
                def __init__(self):
                    self.listeners = []
                    self.acks = []
                    self.clients = [{
                        "client_id": "FC-V3@gemini",
                        "platform": "gemini",
                        "status": "idle",
                    }]

                def add_hosted_listener(self, cb):
                    self.listeners.append(cb)

                def get_online_clients(self, platform=None):
                    return list(self.clients)

                async def send_gemini_music_ack_async(self, cid, req_id, ok=True, data=None):
                    self.acks.append((cid, req_id, ok, data))

                async def send_rpc_action_async(self, *_a, **_kw):
                    return True

            gw = _FakeGw()
            orch = HeadlessBgmOrchestrator(data_dir, bgm_model, bm, gw, bus)
            fake_b64 = base64.b64encode(b"ID3" + b"\x11" * 5000).decode("ascii")
            asyncio.run(orch._on_gateway_event({
                "client_id": "FC-V3@gemini",
                "type": "gemini_music_task_result",
                "message": {
                    "task_id": "bgm_v3_1",
                    "request_id": "req_v3_1",
                    "ok": True,
                    "audio_base64": fake_b64,
                    "ext": ".mp3",
                    "filename": "v3_track.mp3",
                },
            }))
            t_done = next(t for t in bgm_model.list_tasks() if t["task_id"] == "bgm_v3_1")
            self.assertEqual(t_done["status"], "done")
            self.assertTrue(Path(t_done["output_path"]).is_file())
            self.assertEqual(len(gw.acks), 1)
            self.assertTrue(gw.acks[0][2])

    def test_11_gemini_extension_js_contract(self):
        root = Path(__file__).resolve().parent.parent
        js_txt = (root / "extension" / "injects" / "gemini-music-ui.js").read_text(encoding="utf-8")
        bg_txt = (root / "extension" / "background.js").read_text(encoding="utf-8")
        import version as _ver
        self.assertIn(f'EXT_VERSION = "{_ver.__version__}"', js_txt)
        for tok in (
            "__flowSetKeepAwake",
            "__flowDelay",
            "locate_browser",
            "close_browser",
            "get_points",
            "get_current_url",
            "set_instance_name",
            "reset_instance_id",
            "stop_gemini_music",
            "gemini_music_batch_finished",
            "probeGeminiPageState",
            "applyTitleBadge",
            "nativeClick",
        ):
            self.assertIn(tok, js_txt, f"Missing token in gemini-music-ui.js: {tok}")
        self.assertIn("AbortController", bg_txt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
