# -*- coding: utf-8 -*-
"""End-to-end tests for Batch Generate MCP tools, 3 active Google Flow models
(omni_1_2_flash, veo_3_1_lite, veo_3_1_lite_low_priority [Ultra free]),
export-all-projects JSON, Batch browser download dir + video relocation (归位),
Unified Settings paths, and compact Project Manager top bar."""

import base64
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FLOWCUE_DISABLE_MCP_BRIDGE"] = "1"

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication
from models.batch_model import BatchProjectModel
from models.config_manager import ConfigManager
from services.mcp_core import FlowCueMCPCore
from services.mcp_server import FlowCueMCPDispatcher, get_mcp_tools_schema
from views.batch_generate_tab import BatchRelocateDialog
from views.main_window import MainWindow
from views.unified_settings_dialog import UnifiedSettingsDialog


def _write_dummy_png(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
    )


def _write_dummy_mp4(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1024)


def test_1_config_3_models_and_batch_dirs():
    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "data"
        batch_dir = Path(tmp) / "batch_out"
        browser_dl = Path(tmp) / "chrome_downloads"
        for d in (data_dir, batch_dir, browser_dl):
            d.mkdir(parents=True)

        cm = ConfigManager(data_dir)
        model_ids = [m[0] for m in ConfigManager.SUPPORTED_VIDEO_MODELS]
        assert model_ids == ["omni_1_2_flash", "veo_3_1_lite", "veo_3_1_lite_low_priority"]

        # Alias normalization & 0-point free model pricing
        assert ConfigManager.normalize_video_model("veo_3_1_lite_low_priority") == "veo_3_1_lite_low_priority"
        assert ConfigManager.normalize_video_model("Veo 3.1 - Lite [Lower Priority]") == "veo_3_1_lite_low_priority"
        assert ConfigManager.normalize_video_model("veo-3.1-lite-no-watermark-public") == "veo_3_1_lite_low_priority"
        assert ConfigManager.normalize_video_model("wheel-3.1-lite-no-watermark-public") == "veo_3_1_lite_low_priority"
        assert ConfigManager.normalize_video_model("Veo 3.1 - Lite") == "veo_3_1_lite"
        assert ConfigManager.normalize_video_model("Omni 1.2 Flash") == "omni_1_2_flash"
        assert ConfigManager.is_free_video_model("veo_3_1_lite_low_priority") is True
        assert ConfigManager.is_free_video_model("veo-3.1-lite-no-watermark-public") is True
        assert ConfigManager.is_free_video_model("veo_3_1_lite") is False
        assert ConfigManager.is_free_video_model("omni_1_2_flash") is False
        assert cm.get_points_for_duration(8, model="veo_3_1_lite_low_priority") == 0
        assert cm.get_min_video_points(model="veo_3_1_lite_low_priority") == 0
        assert cm.get_points_for_duration(8, model="omni_1_2_flash") == 24

        # Independent batch_generate_dir & batch_browser_download_dir persistence
        cm.batch_generate_dir = str(batch_dir)
        cm.batch_browser_download_dir = str(browser_dl)
        assert cm.save() is True

        cm2 = ConfigManager(data_dir)
        assert Path(cm2.batch_generate_dir).resolve() == batch_dir.resolve()
        assert Path(cm2.batch_browser_download_dir).resolve() == browser_dl.resolve()
    print("PASS - Test 1: ConfigManager 3 live Flow models & independent batch output/browser download dirs")


def test_2_mcp_batch_crud_and_dirs():
    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "data"
        ws_base = Path(tmp) / "oral_projects"
        batch_out = Path(tmp) / "batch_outputs"
        browser_dl = Path(tmp) / "browser_dl"
        custom_dl_dir = Path(tmp) / "custom_dl"
        img1 = Path(tmp) / "imgs" / "shot_01.png"
        img2 = Path(tmp) / "imgs" / "shot_02.png"
        img3 = Path(tmp) / "imgs" / "shot_03.png"
        for p in (data_dir, ws_base, batch_out, browser_dl, custom_dl_dir):
            p.mkdir(parents=True, exist_ok=True)
        for im in (img1, img2, img3):
            _write_dummy_png(im)

        cm = ConfigManager(data_dir)
        cm.base_path = str(ws_base)
        cm.project_workspaces = [{"id": "ws_1", "name": "项目管理", "base_path": str(ws_base)}]
        cm.save()

        tools = {t["name"]: t for t in get_mcp_tools_schema()}
        for expected in (
            "flowcue_list_batch_projects",
            "flowcue_get_batch_project",
            "flowcue_create_batch_project",
            "flowcue_update_batch_project",
            "flowcue_delete_batch_project",
            "flowcue_set_batch_dir",
        ):
            assert expected in tools, f"Missing MCP tool: {expected}"
        assert "batch" in tools["flowcue_refresh_ui"]["inputSchema"]["properties"]["scope"]["enum"]

        core = FlowCueMCPCore(data_dir, notify_ui=False)
        dispatcher = FlowCueMCPDispatcher(core)

        r_dir = core.set_batch_dir(batch_generate_dir=str(batch_out), batch_browser_download_dir=str(browser_dl))
        assert r_dir["ok"] is True
        assert Path(r_dir["batch_generate_dir"]).resolve() == batch_out.resolve()
        assert Path(r_dir["batch_browser_download_dir"]).resolve() == browser_dl.resolve()

        st = core.get_status()
        assert Path(st["batch_generate_dir"]).resolve() == batch_out.resolve()
        assert Path(st["batch_browser_download_dir"]).resolve() == browser_dl.resolve()
        assert any(m["id"] == "veo_3_1_lite_low_priority" and m["is_free"] for m in st["supported_video_models"])

        custom_mp4 = custom_dl_dir / "hero_final.mp4"
        created = core.create_batch_project(
            name="AI批量测试任务",
            model="omni_1_2_flash",
            duration=6,
            aspect_ratio="9:16",
            items=[
                {
                    "image_path": str(img1),
                    "prompt": "Slow dolly push-in on golden sunset cliff.",
                    "duration": 5,
                    "download_path": str(custom_mp4),
                },
                {
                    "image_path": str(img2),
                    "prompt": "Wind sweeping across meadow at dawn.",
                    "duration": 8,
                    "model": "veo-3.1-lite-no-watermark-public",
                },
            ],
        )
        proj = created["project"]
        pid = proj["id"]
        assert proj["items"][0]["effective_model"] == "omni_1_2_flash"
        assert Path(proj["items"][0]["effective_download_path"]).resolve() == custom_mp4.resolve()
        assert proj["items"][1]["effective_model"] == "veo_3_1_lite_low_priority"
        assert Path(proj["items"][1]["effective_download_path"]).resolve() == (batch_out / "AI批量测试任务" / "shot_02.mp4").resolve()

        updated = core.update_batch_project(
            project_id_or_name=pid,
            model="veo_3_1_lite_low_priority",
            append_items=[{"image_path": str(img3), "prompt": "Appended shot 3", "duration": 10}],
            item_updates=[{"index": 0, "prompt": "Patched prompt 1", "duration": 9, "model": "veo_3_1_lite"}],
        )
        uproj = updated["project"]
        assert uproj["model"] == "veo_3_1_lite_low_priority"
        assert uproj["items"][0]["effective_model"] == "veo_3_1_lite"
        assert uproj["items"][2]["effective_model"] == "veo_3_1_lite_low_priority"

        rpc_list = dispatcher.handle_message({
            "jsonrpc": "2.0", "id": 10, "method": "tools/call",
            "params": {"name": "flowcue_list_batch_projects", "arguments": {}},
        })
        list_body = json.loads(rpc_list["result"]["content"][0]["text"])
        assert list_body["count"] == 1
        assert Path(list_body["batch_browser_download_dir"]).resolve() == browser_dl.resolve()

        assert core.delete_batch_project(pid)["ok"] is True
        assert core.list_batch_projects()["count"] == 0
    print("PASS - Test 2: FlowCue MCP Batch Generate CRUD, browser download dir & JSON-RPC dispatch")


def test_3_ui_export_all_projects_relocate_and_compact_topbar(app):
    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "data"
        ws_dir = Path(tmp) / "oral_dir"
        batch_dir = Path(tmp) / "batch_dir"
        browser_dl = Path(tmp) / "browser_downloads"
        img_dir = Path(tmp) / "imgs"
        for d in (data_dir, ws_dir, batch_dir, browser_dl, img_dir):
            d.mkdir(parents=True, exist_ok=True)
        img1 = img_dir / "a.png"
        img2 = img_dir / "b.png"
        img3 = img_dir / "c.png"
        for im in (img1, img2, img3):
            _write_dummy_png(im)

        cm = ConfigManager(data_dir)
        cm.base_path = str(ws_dir)
        cm.project_workspaces = [{"id": "ws_1", "name": "项目管理", "base_path": str(ws_dir)}]
        cm.active_workspace_id = "ws_1"
        cm.save()

        mw = MainWindow(data_dir)
        try:
            # 1) Compact Project Manager top bar
            assert mw.txt_base_path.isHidden()
            assert mw.workspace_action_bar.layout().count() == 1
            row2_layout = mw.workspace_action_bar.layout().itemAt(0).layout()
            row2_widgets = [row2_layout.itemAt(i).widget() for i in range(row2_layout.count()) if row2_layout.itemAt(i).widget()]
            for btn in (mw.btn_select_path, mw.btn_import, mw.btn_top_open_folder, mw.btn_batch_check_video):
                assert btn in row2_widgets

            # 2) Unified Settings has both 「🚀 批量生成目录」 and 「📥 批量浏览器下载目录」
            dlg = UnifiedSettingsDialog(mw, initial_tab=0, parent=mw)
            try:
                assert hasattr(dlg, "edt_batch_dir")
                assert hasattr(dlg, "edt_batch_browser_dl_dir")
                dlg.edt_batch_dir.setText(str(batch_dir))
                dlg.edt_batch_browser_dl_dir.setText(str(browser_dl))
                dlg.save_all_settings()
            finally:
                dlg.close()
                dlg.deleteLater()
                app.processEvents()

            assert Path(mw.config_manager.batch_generate_dir).resolve() == batch_dir.resolve()
            assert Path(mw.config_manager.batch_browser_download_dir).resolve() == browser_dl.resolve()
            allowed = mw._get_plugin_allowed_file_roots()
            assert any(Path(r).resolve() == batch_dir.resolve() for r in allowed["write_roots"])
            assert any(Path(r).resolve() == browser_dl.resolve() for r in allowed["read_roots"])

            # 3) Create TWO batch projects with different models & verify 「导出全部JSON」 exports ALL projects!
            core = FlowCueMCPCore(data_dir, notify_ui=False)
            p1 = core.create_batch_project(
                name="任务甲",
                model="veo_3_1_lite_low_priority",
                duration=8,
                items=[
                    {"image_path": str(img1), "prompt": "Prompt A", "duration": 7},
                    {"image_path": str(img2), "prompt": "Prompt B", "duration": 8},
                ],
            )["project"]
            p2 = core.create_batch_project(
                name="任务乙",
                model="veo_3_1_lite",
                duration=6,
                items=[
                    {"image_path": str(img3), "prompt": "Prompt C", "duration": 6},
                ],
            )["project"]

            mw._on_mcp_bridge_event("batch_projects_changed", {"project_id": p1["id"]})
            app.processEvents()

            bt = mw.batch_generate_tab
            assert bt.current_project["id"] == p1["id"]
            assert bt.cb_model.currentData() == "veo_3_1_lite_low_priority"

            # Export ALL projects JSON (must contain items from BOTH 任务甲 and 任务乙!)
            all_tasks, proj_used, skipped = bt.build_all_projects_export_payload(skip_completed=True)
            assert proj_used == 2, f"Expected 2 projects exported, got {proj_used}"
            assert skipped == 0
            assert len(all_tasks) == 3
            assert [t["project_name"] for t in all_tasks] == ["任务甲", "任务甲", "任务乙"]
            assert [t["model"] for t in all_tasks] == [
                "veo_3_1_lite_low_priority",
                "veo_3_1_lite_low_priority",
                "veo_3_1_lite",
            ]

            # 4) Batch Generate 归位: Browser downloads into <browser_dl>/flow/<任务名称>/ (case-insensitive flow!)
            flow_a = browser_dl / "flow" / "任务甲" / "a.mp4"
            flow_c = browser_dl / "flow" / "任务乙" / "c.mp4"
            flow_extra = browser_dl / "flow" / "任务乙" / "bonus_clip.mp4"
            _write_dummy_mp4(flow_a)
            _write_dummy_mp4(flow_c)
            _write_dummy_mp4(flow_extra)

            scan = bt.model.scan_relocate_status(
                browser_download_dir=str(browser_dl),
                batch_generate_dir=str(batch_dir),
                fallback_base_path=str(ws_dir),
            )
            assert scan["flow_root_exists"] is True
            assert scan["pending_count"] == 3, f"Expected 3 pending videos (a.mp4, c.mp4, bonus_clip.mp4), got {scan['pending_count']}"
            assert scan["missing_count"] == 1  # b.mp4 not generated yet

            # Relocate via BatchRelocateDialog (verify dialog populates & executes cleanly)
            rdlg = BatchRelocateDialog(bt, parent=bt)
            try:
                assert rdlg.report["pending_count"] == 3
                reloc_res = bt.model.relocate_videos(rdlg.report)
                assert reloc_res["moved_count"] == 3
                assert reloc_res["errors"] == []
            finally:
                rdlg.close()
                rdlg.deleteLater()
                app.processEvents()

            # Verify files moved cleanly to <batch_dir>/<任务名称>/
            assert not flow_a.exists()
            assert not flow_c.exists()
            assert (batch_dir / "任务甲" / "a.mp4").is_file()
            assert (batch_dir / "任务乙" / "c.mp4").is_file()
            assert (batch_dir / "任务乙" / "bonus_clip.mp4").is_file()

            # After relocation, export_all_json skips archived a.mp4 and c.mp4, exporting ONLY missing b.mp4!
            all_tasks2, proj_used2, skipped2 = bt.build_all_projects_export_payload(skip_completed=True)
            assert proj_used2 == 1
            assert skipped2 == 2
            assert len(all_tasks2) == 1
            assert all_tasks2[0]["image_name"] == "b.png"
        finally:
            mw.close()
            mw.deleteLater()
            app.processEvents()
    print("PASS - Test 3: Export-all-projects JSON, BrowserDownload/Flow 归位 & Unified Settings verified")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_config_3_models_and_batch_dirs()
    test_2_mcp_batch_crud_and_dirs()
    test_3_ui_export_all_projects_relocate_and_compact_topbar(app)
    print("\nALL 3 BATCH EXPORT-ALL + RELOCATE + 3-MODEL FLOW TESTS PASSED.")


if __name__ == "__main__":
    main()
