# -*- coding: utf-8 -*-
"""End-to-end tests for FlowCue MCP Core, Live IPC Bridge, JSON-RPC stdio server, and MCPConfigDialog."""

import base64
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication
from models.config_manager import ConfigManager
from models.project_model import ProjectModel
from services.mcp_bridge_server import MCPBridgeController, notify_running_gui, probe_running_gui
from services.mcp_core import FlowCueMCPCore
from services.mcp_server import get_mcp_tools_schema
from views.mcp_config_dialog import MCPConfigDialog


def _write_dummy_png(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
    )


def test_1_mcp_core_presets_projects_images_and_story():
    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "data"
        ws1_base = Path(tmp) / "ws1_base"
        story_root = Path(tmp) / "story_root"
        ext_imgs = Path(tmp) / "ext_imgs"
        data_dir.mkdir(parents=True)
        ws1_base.mkdir(parents=True)
        story_root.mkdir(parents=True)

        img_a = ext_imgs / "scene_a.png"
        img_b = ext_imgs / "scene_b.png"
        img_c = ext_imgs / "angel_grid.png"
        _write_dummy_png(img_a)
        _write_dummy_png(img_b)
        _write_dummy_png(img_c)

        cm = ConfigManager(data_dir)
        cm.base_path = str(ws1_base)
        cm.project_workspaces = [{"id": "ws_1", "name": "项目管理", "base_path": str(ws1_base)}]
        cm.active_workspace_id = "ws_1"
        cm.story_root_dir = str(story_root)
        cm.save()

        core = FlowCueMCPCore(data_dir, notify_ui=False)
        status = core.get_status()
        assert status["safety_policy"]["credit_spending_execution_disabled"] is True
        assert Path(status["story_root_dir"]).resolve() == story_root.resolve()

        # Preset CRUD
        c_tpl = core.create_preset("template", "AI教堂风格", "教堂中人物说 {spanish_text} {camera_motion}", color="blue")
        tpl_id = c_tpl["preset"]["id"]
        c_mot = core.create_preset("motion", "AI缓缓推进", "缓慢向前推进镜", color="green")
        mot_id = c_mot["preset"]["id"]

        core.update_preset("template", tpl_id, name="AI教堂风格V2", color="purple")
        listed_p = core.list_presets(kind="template", keyword="教堂风格V2")
        assert len(listed_p["templates"]) == 1
        assert listed_p["templates"][0]["color"] == "purple"

        # Create/Import Flow oral project via MCP
        created_proj = core.create_project(
            col1_name="西语祈祷",
            spanish_text=(
                "En este momento especial levantamos nuestra voz con profunda fe y gratitud delante del altar sagrado de la iglesia española para pedir paz y fortaleza en cada hogar. "
                "Cuando la esperanza parece lejana y el camino se vuelve difícil, una oración sincera ilumina el corazón entero y nos recuerda que nunca caminamos solos bajo el cielo."
            ),
            chinese_text="第一句重要台词。第二句充满希望。",
            col7_notes="测试",
            image_paths=[str(img_a)],
        )
        proj_id = created_proj["project_id"]
        assert len(created_proj["segments"]) >= 2
        assert len(created_proj["available_images"]) == 1

        # Read image paths inside downloads/ and external folder
        imgs_info = core.list_project_images(proj_id, extra_dir=str(ext_imgs))
        assert imgs_info["images"][0]["name"] == "scene_a.png"
        assert Path(imgs_info["images"][0]["path"]).is_file()
        assert len(imgs_info["extra_images"]) == 3

        # Per-segment DIFFERENT preset + image path assignment (copying external img_b cleanly)
        upd = core.update_project_segments(
            project_id=proj_id,
            selected_template_id=tpl_id,
            segment_updates=[
                {"index": 0, "template_id": "tpl_stage", "motion_id": mot_id, "image_path": imgs_info["images"][0]["path"]},
                {"index": 1, "template_id": tpl_id, "motion_id": "motion_fixed", "image_path": str(img_b), "end_image_path": str(img_c)},
            ],
        )
        assert upd["segments"][0]["template_id"] == "tpl_stage"
        assert upd["segments"][0]["motion_id"] == mot_id
        assert upd["segments"][0]["image_name"] == "scene_a.png"
        assert upd["segments"][1]["template_id"] == tpl_id
        assert upd["segments"][1]["motion_id"] == "motion_fixed"
        assert upd["segments"][1]["image_name"] == "scene_b.png"
        assert upd["segments"][1]["end_image_name"] == "angel_grid.png"
        assert Path(upd["segments"][1]["image_path"]).is_file()

        # Verify persisted metadata.json
        pm_check = ProjectModel(Path(upd["path"]))
        assert pm_check.spanish_segments[0]["template_id"] == "tpl_stage"
        assert pm_check.spanish_segments[1]["image_name"] == "scene_b.png"

        # Delete custom preset
        del_res = core.delete_preset("template", tpl_id)
        assert del_res["deleted_id"] == tpl_id
        assert not any(t["id"] == tpl_id for t in core.list_presets(kind="template")["templates"])

        # Story Video directory discovery, set, prepare, and review notes read
        new_story_root = Path(tmp) / "story_root_v2"
        st_set = core.set_story_root(str(new_story_root))
        assert Path(st_set["story_root_dir"]).resolve() == new_story_root.resolve()

        prep = core.prepare_story_project(
            project_name="西班牙奇迹测试",
            outline="男孩进入教堂祈祷显化光影。",
            segments=[
                {
                    "name": "EP01_SC01_SEG01_0-12s",
                    "duration": 12,
                    "prompt": "在 @image1 场景中 @image2 祈祷。",
                    "image_paths": [str(img_a), str(img_c)],
                }
            ],
        )
        assert prep["total_segments"] == 1
        assert prep["segments"][0]["duration"] == 12
        assert prep["segments"][0]["missing_refs"] == []
        assert [im["name"] for im in prep["segments"][0]["images"]] == ["@image1_scene_a.png", "@image2_angel_grid.png"]

        notes_res = core.get_story_review_notes("01_西班牙奇迹测试")
        assert Path(notes_res["brief_md_path"]).is_file()
        assert notes_res["stage"] == "edit"
        assert notes_res["can_enter_editing"] is True
        assert "01_西班牙奇迹测试" in notes_res["ai_edit_brief"]
        assert isinstance(notes_res.get("global_edit_rules"), dict)
        assert notes_res["global_edit_rules"]["auto_lufs_enabled"] is True
        assert isinstance(notes_res.get("final_review"), dict)
        assert notes_res["final_review"]["status"] == "pending"

        # Test rework gate & asset notes through MCP
        from models.story_edit_notes import load_project_edit_notes, save_project_edit_notes, set_asset_note, set_segment_note
        sp_dir = Path(prep["dir"])
        seg_name = prep["segments"][0]["name"]
        sp_notes = load_project_edit_notes(sp_dir, "01_西班牙奇迹测试")
        set_segment_note(sp_notes, seg_name, note_mode="rework", rework_note="重画祈祷光线")
        set_asset_note(sp_notes, "scene_a.png", "把教堂窗户光束再增强一点", asset_meta={
            "name": "scene_a.png",
            "primary_path": prep["segments"][0]["images"][0]["path"],
            "paths": [prep["segments"][0]["images"][0]["path"]],
            "segments": [f"#01 {seg_name}"],
        })
        save_project_edit_notes(sp_dir, sp_notes)

        rework_res = core.get_story_review_notes("01_西班牙奇迹测试")
        assert rework_res["stage"] == "rework"
        assert rework_res["can_enter_editing"] is False
        assert len(rework_res["rework_segments"]) == 1
        assert "重画祈祷光线" in rework_res["ai_edit_brief"]
        assert "返修/" in rework_res["ai_edit_brief"]

        asset_batch = core.get_story_asset_notes()
        assert asset_batch["mode"] == "batch"
        assert asset_batch["total_projects_with_notes"] == 1
        assert asset_batch["total_remarked_assets"] == 1
        assert "把教堂窗户光束再增强一点" in asset_batch["ai_asset_brief"]
        assert Path(asset_batch["brief_md_path"]).is_file()

    print("PASS - Test 1: FlowCueMCPCore preset CRUD, project import, per-seg presets/images & story prep")


def test_2_bridge_and_dialog(app):
    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp)
        bridge = MCPBridgeController(data_dir)
        assert bridge.start(preferred_port=0) is True
        received = []
        bridge.event_received.connect(lambda ev, pl: received.append((ev, pl)))
        try:
            probe = probe_running_gui(data_dir)
            assert probe["online"] is True
            assert probe["port"] == bridge.port

            ok, detail = notify_running_gui(data_dir, "presets_changed", {"kind": "template"})
            assert ok is True, detail
            app.processEvents()
            assert len(received) == 1
            assert received[0][0] == "presets_changed"

            dlg = MCPConfigDialog(data_dir, mcp_bridge=bridge)
            try:
                assert "flowcue" in dlg.txt_json.toPlainText()
                assert "codex mcp add flowcue" in dlg.txt_codex.toPlainText()
            finally:
                dlg.close()
                dlg.deleteLater()
                app.processEvents()
        finally:
            bridge.stop()
            assert probe_running_gui(data_dir)["online"] is False

    print("PASS - Test 2: MCPBridgeController IPC signaling & MCPConfigDialog")


def test_3_real_stdio_mcp_subprocess():
    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "mcp_data"
        ws_base = Path(tmp) / "ws_base"
        data_dir.mkdir(parents=True)
        ws_base.mkdir(parents=True)
        cm = ConfigManager(data_dir)
        cm.base_path = str(ws_base)
        cm.project_workspaces = [{"id": "ws_1", "name": "项目管理", "base_path": str(ws_base)}]
        cm.save()

        requests_payload = "\n".join([
            json.dumps({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "pytest"}},
            }),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "flowcue_get_status", "arguments": {}}}),
            json.dumps({
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "flowcue_create_preset",
                    "arguments": {"kind": "template", "name": "StdioPreset", "content": "Say {spanish_text}"},
                },
            }),
        ]) + "\n"

        proc = subprocess.run(
            [sys.executable, str(ROOT / "main.py"), "--mcp", "--data-dir", str(data_dir)],
            input=requests_payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        assert proc.returncode == 0, f"stderr: {proc.stderr}"
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        assert len(lines) == 4, f"Expected 4 responses (no response for notification), got {len(lines)}: {lines}"

        r_init, r_list, r_status, r_create = [json.loads(ln) for ln in lines]
        assert r_init["id"] == 1 and r_init["result"]["serverInfo"]["name"] == "flowcue"
        tools = r_list["result"]["tools"]
        assert len(tools) == len(get_mcp_tools_schema())
        assert len(tools) == 60
        tool_names = [t["name"] for t in tools]
        assert "flowcue_list_duet_viral_videos" in tool_names
        assert "flowcue_get_duet_merge_workspace" in tool_names
        assert "flowcue_render_duet_card_png" in tool_names
        assert "flowcue_save_duet_merge_plan" in tool_names
        assert "flowcue_list_bgm_library" in tool_names
        assert "flowcue_list_bgm_tasks" in tool_names
        assert "flowcue_add_bgm_tasks" in tool_names
        assert "flowcue_set_project_bgm" in tool_names
        assert "flowcue_update_project_reels_cards" in tool_names
        assert "flowcue_list_batch_projects" in tool_names
        assert "flowcue_get_batch_project" in tool_names
        assert "flowcue_create_batch_project" in tool_names
        assert "flowcue_update_batch_project" in tool_names
        assert "flowcue_delete_batch_project" in tool_names
        assert "flowcue_set_batch_dir" in tool_names
        assert "flowcue_update_project_segments" in tool_names
        assert "flowcue_get_story_asset_notes" in tool_names
        assert "flowcue_set_story_segment_engines" in tool_names
        assert "flowcue_get_edit_rules" in tool_names
        assert "flowcue_submit_story_edit_plan" in tool_names
        assert "flowcue_get_story_edit_job" in tool_names
        assert "flowcue_add_gpt_image_tasks" in tool_names
        assert "flowcue_list_gpt_image_tasks" in tool_names
        assert "flowcue_set_gpt_image_settings" in tool_names
        assert "flowcue_get_gpt_image_review_notes" in tool_names
        assert "flowcue_rework_gpt_image_tasks" in tool_names
        assert "flowcue_get_project_intake" in tool_names
        assert "flowcue_rename_gpt_project" in tool_names
        assert "flowcue_download_ref_video" in tool_names
        assert "flowcue_list_atlas_index" in tool_names
        assert "flowcue_search_atlas_cards" in tool_names
        assert "flowcue_get_atlas_card" in tool_names
        assert "flowcue_save_atlas_card" in tool_names
        assert "flowcue_set_project_atlas_recipe" in tool_names
        assert r_status["result"]["isError"] is False
        assert r_create["result"]["isError"] is False
        created_data = json.loads(r_create["result"]["content"][0]["text"])
        assert created_data["preset"]["name"] == "StdioPreset"

    # GPT Image v1.5.0 Project-based + Two-stage + Rework MCP roundtrip via core & dispatcher
    with tempfile.TemporaryDirectory() as tmp2:
        from services.mcp_server import FlowCueMCPDispatcher

        core2 = FlowCueMCPCore(tmp2, notify_ui=False)
        disp = FlowCueMCPDispatcher(core2)
        projects_root = Path(tmp2) / "story_projects"
        res_set = core2.set_gpt_image_settings(projects_root_dir=str(projects_root), max_tasks_per_account=2, collage_over_3=True)
        assert Path(res_set["projects_root_dir"]).resolve() == projects_root.resolve()
        assert res_set["settings"]["max_tasks_per_account"] == 2

        res_add_a = core2.add_gpt_image_tasks(
            project_name="T000027-最后面包",
            stage="assets",
            tasks=[{"name": "A1_角色四视图", "prompt": "绿幕四视图", "size": "16:9"}],
        )
        res_add_k = core2.add_gpt_image_tasks(
            project_name="T000027-最后面包",
            stage="keyframes",
            tasks=[{"name": "K1_开场分镜", "prompt": "电影感面包店", "size": "9:16"}],
        )
        assert res_add_a["added"] == 1 and res_add_k["added"] == 1
        assert Path(res_add_a["tasks"][0]["resolved_output_dir"]).resolve() == (projects_root / "T000027-最后面包" / "02_资产库_Batch1").resolve()
        assert Path(res_add_k["tasks"][0]["resolved_output_dir"]).resolve() == (projects_root / "T000027-最后面包" / "03_剧情关键帧_Batch2").resolve()

        listed = core2.list_gpt_image_tasks(project_name="T000027-最后面包", stage="assets")
        assert listed["total"] == 2 and listed["filtered"] == 1
        assert len(listed["projects_summary"]) >= 1
        tid0 = listed["tasks"][0]["id"]

        # Simulate generated output image + manual rework note
        gm = core2._gim()
        gm.save_generated_images(tid0, ["data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="])
        core2.update_gpt_image_task(tid0, review_status="rework", review_note="右侧人物手指需修正，保留背景不变")

        rev_resp = disp.handle_message({
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "flowcue_get_gpt_image_review_notes", "arguments": {}},
        })
        rev_data = json.loads(rev_resp["result"]["content"][0]["text"])
        assert rev_data["total_rework"] == 1
        assert "右侧人物手指需修正" in rev_data["brief"]

        old_path = Path(rev_data["items"][0]["image_path"])
        assert old_path.is_file()

        rw_resp = disp.handle_message({
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {
                "name": "flowcue_rework_gpt_image_tasks",
                "arguments": {
                    "items": [{
                        "task_id": tid0,
                        "prompt": "绿幕四视图（修正版五指）",
                    }]
                },
            },
        })
        rw_data = json.loads(rw_resp["result"]["content"][0]["text"])
        assert rw_data["reworked_count"] == 1
        assert not old_path.exists()
        archived = list((old_path.parent / "返修").glob("A1_角色四视图*.png"))
        assert len(archived) == 1
        gm.load()
        assert gm.get_task(tid0)["status"] == "pending"
        assert gm.get_task(tid0)["prompt"] == "绿幕四视图（修正版五指）"
        del_kf = core2.delete_gpt_image_tasks(project_name="T000027-最后面包", stage="keyframes")
        assert del_kf["removed"] >= 1, del_kf
        assert core2.list_gpt_image_tasks(project_name="T000027-最后面包", stage="keyframes")["filtered"] == 0
        assert core2.list_gpt_image_tasks(project_name="T000027-最后面包", stage="assets")["filtered"] >= 1

        # Dual-engine Story MCP roundtrip: Flow defaults to VIDEO_FRAMES (single start-frame oral mode),
        # while optional VIDEO_REFERENCES still enforces Omni 1.2 (<=10 refs) & legacy Omni 1.1 (8s<=5 refs)
        story_root2 = Path(tmp2) / "story_root_dual"
        story_root2.mkdir(parents=True, exist_ok=True)
        core2.set_story_root(str(story_root2))
        ws_info = core2.get_story_workspace()
        assert "flow_defaults" in ws_info
        assert ws_info["flow_defaults"]["model"] == "omni_1_2_flash"
        assert ws_info["flow_defaults"]["mode"] == "VIDEO_FRAMES"
        assert ws_info["flow_defaults"]["single_start_frame"] is True
        assert ws_info["flow_defaults"]["prompt_requires_image_ref"] is False
        assert ws_info["flow_defaults"]["max_images_by_duration"] == {"3s-15s": 10}
        assert ws_info["flow_defaults"]["supported_durations"] == list(range(3, 16))
        assert ws_info["flow_defaults"]["free_account_max_duration"] == 13

        eleven_imgs = []
        src_img_dir = Path(tmp2) / "src_imgs"
        src_img_dir.mkdir(parents=True, exist_ok=True)
        b64_png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        import base64
        for idx in range(1, 12):
            ip = src_img_dir / f"ref_{idx}.png"
            ip.write_bytes(base64.b64decode(b64_png))
            eleven_imgs.append(str(ip))
        k1_oral_img = src_img_dir / "K1_oral_host.png"
        k1_oral_img.write_bytes(base64.b64decode(b64_png))
        six_imgs = eleven_imgs[:6]
        ten_imgs = eleven_imgs[:10]

        # Explicit VIDEO_REFERENCES: Omni 1.2 rejects 11 images on Flow
        try:
            core2.prepare_story_project(
                "BadFlow12Proj",
                story_root_dir=str(story_root2),
                default_platform="flow",
                segments=[{"name": "S1", "duration": 8, "mode": "VIDEO_REFERENCES", "prompt": "Test 8s 11 imgs", "image_paths": eleven_imgs}],
            )
            assert False, "Expected ValueError when Flow Omni 1.2 VIDEO_REFERENCES has 11 images"
        except ValueError as exc:
            assert "10 张" in str(exc)

        # Retired omni_1_1_flash input auto-migrates to omni_1_2_flash (allows 10 refs up to 15s)
        migrated_proj = core2.prepare_story_project(
            "MigratedFlow12Proj",
            story_root_dir=str(story_root2),
            default_platform="flow",
            segments=[{"name": "S1", "duration": 13, "mode": "VIDEO_REFERENCES", "model": "omni_1_1_flash", "prompt": "@image1..6 Test 1.2 migration", "image_paths": six_imgs}],
        )
        assert migrated_proj["segments"][0]["duration"] == 13
        assert migrated_proj["segments"][0]["engine_model"] == "omni_1_2_flash"
        assert migrated_proj["segments"][0]["points_cost"] == 48

        # Mixed story project: RH main story + Flow ending oral segment (default VIDEO_FRAMES, pure Chinese prompt, NO @image1!)
        oral_prompt = "镜头平视中景固定，人物面带微笑自然面向镜头用西班牙语亲切说道：如果你也被这个故事打动，记得点赞关注。"
        prep_ok = core2.prepare_story_project(
            "DualFlowProj",
            story_root_dir=str(story_root2),
            auto_number=False,
            default_platform="runninghub",
            segments=[
                {"name": "SEG01_MainH3", "duration": 15, "platform": "runninghub", "prompt": "@image1 与 @image2 主线冲突", "image_paths": six_imgs[:2]},
                {"name": "SEG02_FlowRefs", "duration": 7, "platform": "flow", "mode": "VIDEO_REFERENCES", "prompt": "@image1..10 素材参考", "image_paths": ten_imgs},
                {"name": "SEG03_OralEnding", "duration": 10, "platform": "flow", "prompt": oral_prompt, "image_paths": [str(k1_oral_img)]},
            ],
        )
        assert prep_ok["name"] == "DualFlowProj" and len(prep_ok["segments"]) == 3
        by_nm = {s["name"]: s for s in prep_ok["segments"]}
        oral_seg = by_nm["SEG03_OralEnding_10s"]
        assert oral_seg["platform"] == "flow"
        assert oral_seg["flow_mode"] == "VIDEO_FRAMES"
        assert oral_seg["missing_refs"] == [] and oral_seg["referenced_slots"] == []
        assert oral_seg["engine_blocked"] is False
        assert oral_seg["prompt"] == oral_prompt, "VIDEO_FRAMES prompt must stay verbatim without @image1"
        assert len(oral_seg["images"]) == 1 and oral_seg["images"][0]["name"] == "K1_oral_host.png"
        assert by_nm["SEG02_FlowRefs_7s"]["flow_mode"] == "VIDEO_REFERENCES"
        # Verify .story_meta.json persisted mode explicitly
        saved_meta = json.loads((Path(prep_ok["dir"]) / ".story_meta.json").read_text(encoding="utf-8"))
        assert saved_meta["segment_overrides"]["SEG03_OralEnding_10s"]["mode"] == "VIDEO_FRAMES"
        assert saved_meta["segment_overrides"]["SEG02_FlowRefs_7s"]["mode"] == "VIDEO_REFERENCES"

        # Switch SEG01 to Flow VIDEO_FRAMES & SEG02 to Flow VIDEO_FRAMES via MCP JSON-RPC tool
        eng_resp = disp.handle_message({
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {
                "name": "flowcue_set_story_segment_engines",
                "arguments": {
                    "project_name_or_dir": "DualFlowProj",
                    "story_root_dir": str(story_root2),
                    "segment_updates": [
                        {"segment_name": "SEG01_MainH3_15s", "platform": "flow", "mode": "VIDEO_FRAMES", "duration": 7},
                        {"segment_name": "SEG02_FlowRefs_7s", "platform": "flow", "mode": "VIDEO_FRAMES"},
                    ],
                },
            },
        })
        eng_data = json.loads(eng_resp["result"]["content"][0]["text"])
        assert eng_data["ok"] is True and set(eng_data["updated_segments"]) == {"SEG01_MainH3_15s", "SEG02_FlowRefs_7s"}
        listed_story = core2.list_story_projects(str(story_root2))
        proj_rec = next(p for p in listed_story["projects"] if p["name"] == "DualFlowProj")
        seg_info = {s["name"]: (s["platform"], s["flow_mode"], s["duration"]) for s in proj_rec["segments"]}
        assert seg_info["SEG01_MainH3_15s"] == ("flow", "VIDEO_FRAMES", 7)
        assert seg_info["SEG02_FlowRefs_7s"] == ("flow", "VIDEO_FRAMES", 7)
        assert seg_info["SEG03_OralEnding_10s"] == ("flow", "VIDEO_FRAMES", 10)

        all_rh = core2.set_story_segment_engines(
            "DualFlowProj",
            story_root_dir=str(story_root2),
            default_platform="runninghub",
            apply_all=True,
        )
        assert all_rh["default_platform"] == "runninghub"
        listed_story2 = core2.list_story_projects(str(story_root2))
        proj_rec2 = next(p for p in listed_story2["projects"] if p["name"] == "DualFlowProj")
        assert all(s["platform"] == "runninghub" for s in proj_rec2["segments"])

    print("PASS - Test 3: Real subprocess JSON-RPC 2.0 MCP stdio handshake & v1.6.0 GPT/Story dual-engine tools")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_mcp_core_presets_projects_images_and_story()
    test_2_bridge_and_dialog(app)
    test_3_real_stdio_mcp_subprocess()
    print("\nALL FLOWCUE MCP TESTS PASSED.")


if __name__ == "__main__":
    main()
