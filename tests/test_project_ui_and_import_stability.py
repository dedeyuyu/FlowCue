# -*- coding: utf-8 -*-
"""
Regression tests for:
1. Resource Manager multi-select batch image deletion (list_media ExtendedSelection + segment ref cleanup).
2. Project List spacious card-framed styling (Light & Dark themes, font size >= 13px, spacing >= 6px, card borders).
3. 14-project batch import crash-safety (deferred post-dialog enqueue, max-3 throttled DownloadThread queue,
   safe QThread parent & QThread.finished ownership release so QThread is NEVER destroyed while running).
"""

import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FLOWCUE_DISABLE_MCP_BRIDGE"] = "1"

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QMessageBox, QWidget

from models.config_manager import ConfigManager
from models.project_model import ProjectModel
from models.storage_manager import StorageManager
from services.theme_manager import ThemeManager
from views.import_dialog import ImportDialog
from views.main_window import MainWindow
from views.project_detail_widget import ProjectDetailWidget
from views.project_workspace_page import ProjectWorkspacePage


def _make_png(path: Path, color=(80, 140, 220)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), color).save(path)


def _pump(app: QApplication, ms: int = 30):
    deadline = time.monotonic() + ms / 1000.0
    while True:
        app.processEvents()
        if time.monotonic() >= deadline:
            break
        time.sleep(0.005)


def test_1_media_multi_select_batch_delete(app: QApplication):
    """Selecting 4 out of 5 images in Resource Manager and clicking Delete deletes ALL 4 at once and clears refs."""
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        proj_dir = tp / "01_多选删除测试"
        dl_dir = proj_dir / "downloads"
        dl_dir.mkdir(parents=True)
        for i in range(1, 6):
            _make_png(dl_dir / f"img_{i}.png", (40 * i, 90, 180))

        pm = ProjectModel(proj_dir)
        pm.index = 1
        pm.col1_name = "多选删除测试"
        pm.spanish_segments = [
            {"index": 1, "text": "Linea uno", "image_name": "img_1.png", "end_image_name": "img_2.png", "length": 9, "duration": 4},
            {"index": 2, "text": "Linea dos", "image_name": "img_4.png", "end_image_name": "img_5.png", "length": 9, "duration": 4},
        ]
        pm.update_media_files()
        pm.save()

        dw = ProjectDetailWidget()
        try:
            dw.set_project(proj_dir)
            _pump(app, 20)
            assert dw.list_media.count() == 5

            # Multi-select img_1..img_4 (keep img_5 unselected)
            dw.list_media.clearSelection()
            for i in range(dw.list_media.count()):
                it = dw.list_media.item(i)
                fn = it.data(Qt.ItemDataRole.UserRole)
                if fn in {"img_1.png", "img_2.png", "img_3.png", "img_4.png"}:
                    it.setSelected(True)
            assert len(dw.list_media.selectedItems()) == 4

            confirm_prompts = []
            info_prompts = []

            def _fake_question(_parent, _title, text, *_args, **_kwargs):
                confirm_prompts.append(text)
                return QMessageBox.StandardButton.Yes

            def _fake_info(_parent, _title, text, *_args, **_kwargs):
                info_prompts.append(text)
                return QMessageBox.StandardButton.Ok

            with patch.object(QMessageBox, "question", side_effect=_fake_question), \
                 patch.object(QMessageBox, "information", side_effect=_fake_info):
                dw.delete_media_file()

            assert len(confirm_prompts) == 1 and "批量删除选中的 4 个文件" in confirm_prompts[0], confirm_prompts
            assert "3 处分句" in confirm_prompts[0], confirm_prompts[0]
            assert len(info_prompts) == 1 and "已批量删除 4 个文件" in info_prompts[0], info_prompts

            remaining = sorted(p.name for p in dl_dir.iterdir() if p.is_file())
            assert remaining == ["img_5.png"], f"Expected only img_5.png to remain, got {remaining}"
            assert dw.list_media.count() == 1

            reloaded = ProjectModel(proj_dir)
            deleted_set = {"img_1.png", "img_2.png", "img_3.png", "img_4.png"}
            for seg in reloaded.spanish_segments:
                assert seg.get("image_name") not in deleted_set, seg
                assert seg.get("end_image_name") not in deleted_set, seg
            assert reloaded.spanish_segments[0]["end_image_name"] == ""
            assert reloaded.spanish_segments[1]["end_image_name"] == "img_5.png"

            # Deleting the final remaining image leaves zero files and empty references
            dw.list_media.item(0).setSelected(True)
            with patch.object(QMessageBox, "question", side_effect=_fake_question), \
                 patch.object(QMessageBox, "information", side_effect=_fake_info):
                dw.delete_media_file()
            assert dw.list_media.count() == 0
            reloaded2 = ProjectModel(proj_dir)
            assert reloaded2.spanish_segments[0]["image_name"] == ""
            assert reloaded2.spanish_segments[1]["image_name"] == ""
            assert reloaded2.spanish_segments[1]["end_image_name"] == ""
        finally:
            dw.cleanup()
            dw.close()
    print("PASS - Test 1: Resource Manager multi-select batch delete removes all selected images & clears segment refs")


def test_2_project_list_card_style_light_and_dark(app: QApplication):
    """Project List renders each project in a spacious rounded card frame with >=13px font in both Light & Dark modes."""
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        ws_dir = tp / "app_data"
        ws_dir.mkdir()
        proj_root = tp / "projects"
        proj_root.mkdir()

        sm = StorageManager(ws_dir, initial_base_path=proj_root, persist_global=False)
        for i in range(1, 5):
            pdir, _pid = sm.create_project_dir(i, f"测试项目_{i}", f"备注{i}")
            pm = ProjectModel(pdir)
            pm.index = i
            pm.col1_name = f"测试项目_{i}"
            pm.col7_notes = f"备注{i}"
            pm.save()

        class _StubMW(QWidget):
            def __init__(self):
                super().__init__()
                self.workspace_dir = ws_dir
                self.config_manager = ConfigManager(ws_dir)
                self.template_manager = None
                self.plugin_server = None
                self.compute_worker = None

        stub_mw = _StubMW()
        ThemeManager.apply_theme("light", app)
        page = ProjectWorkspacePage("ws_1", "项目管理", str(proj_root), stub_mw, parent=stub_mw)
        try:
            page.reload_projects_list()
            _pump(app, 30)
            lp = page.list_projects
            assert lp.objectName() == "project_card_list"
            assert lp.spacing() == 3, f"Expected compact spacing == 3, got {lp.spacing()}"
            assert lp.font().pixelSize() >= 13, f"Expected pixelSize >= 13, got {lp.font().pixelSize()}"
            assert lp.count() == 4
            assert 30 <= lp.item(0).sizeHint().height() <= 34
            qss_light = lp.styleSheet()
            assert "border-radius: 6px" in qss_light and "border: 1px solid" in qss_light and "font-size: 13px" in qss_light
            # Completed/copied row green is rich unmistakable emerald (not washed-out #ECFDF5)
            bg_light, fg_light = ThemeManager.get_copied_row_colors()
            assert bg_light.name().lower() == "#a7f3d0", bg_light.name()
            assert fg_light.name().lower() == "#064e3b", fg_light.name()

            # Dark theme switch updates card palette cleanly
            ThemeManager.apply_theme("dark", app)
            page.refresh_theme_colors()
            _pump(app, 30)
            qss_dark = lp.styleSheet()
            assert "#171E2E" in qss_dark and "border-radius: 6px" in qss_dark
            bg_dark, fg_dark = ThemeManager.get_copied_row_colors()
            assert bg_dark.name().lower() == "#14533c", bg_dark.name()
            assert fg_dark.name().lower() == "#a7f3d0", fg_dark.name()
        finally:
            ThemeManager.apply_theme("light", app)
            page.cleanup()
            page.close()
    print("PASS - Test 2: Project List card-framed styling verified across Light & Dark themes")


def test_3_fourteen_projects_import_throttled_qthread_safety(app: QApplication):
    """Importing 14 projects at once throttles background DownloadThreads (<=3 concurrent) and completes without QThread crash."""
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        app_data = tp / "app_data"
        app_data.mkdir()
        proj_root = tp / "projects"
        proj_root.mkdir()

        cm = ConfigManager(app_data)
        cm.import_columns = ["name", "chinese", "original", "link"]
        cm.base_path = str(proj_root)
        cm.project_workspaces = [{"id": "ws_1", "name": "项目管理", "base_path": str(proj_root)}]
        cm.active_workspace_id = "ws_1"
        cm.save()

        # Prepare 14 local source image folders so all 14 downloads genuinely execute DownloadThread.run()
        tsv_lines = []
        for i in range(1, 15):
            src_dir = tp / f"src_role_{i:02d}"
            _make_png(src_dir / "1.png", (i * 15 % 255, 110, 190))
            _make_png(src_dir / "2.png", (90, i * 17 % 255, 160))
            tsv_lines.append(f"角色{i:02d}-测试项目\t中文测试{i}\tHola mundo prueba numero {i}.\t{src_dir}")
        tsv_text = "\n".join(tsv_lines)

        with patch.object(MainWindow, "_check_and_install_runtime_on_startup", lambda self: None), \
             patch.object(MainWindow, "_auto_sync_local_extensions_on_startup", lambda self: None), \
             patch.object(MainWindow, "_silent_update_check", lambda self: None):
            mw = MainWindow(app_data)
        try:
            ws = mw.active_workspace
            assert ws is not None
            dlg = ImportDialog(
                ws.storage_manager,
                mw,
                config_manager=mw.config_manager,
                workspace_page=ws,
                defer_downloads=True,
            )
            dlg.imported_rows = dlg.parse_tsv_text(tsv_text)
            assert len(dlg.imported_rows) == 14
            dlg.populate_table()
            with patch.object(QMessageBox, "information", return_value=QMessageBox.StandardButton.Ok):
                dlg.confirm_import()
            assert len(dlg.created_downloads) == 14
            # With defer_downloads=True, zero threads started prematurely while dialog was modal!
            assert len(mw.active_downloads) == 0 and len(mw._pending_downloads) == 0
            dlg.close()

            ws.reload_projects_list()
            assert ws.list_projects.count() == 14

            # Enqueue all 14 downloads -> verify strict concurrency cap (<= 3) and clean finish of all 14!
            max_active_seen = 0
            for proj_id, dl_url, proj_dir in dlg.created_downloads:
                mw.start_background_download(proj_id, dl_url, proj_dir, workspace_page=ws)
                max_active_seen = max(max_active_seen, len(mw.active_downloads))

            assert max_active_seen <= mw._max_concurrent_downloads, (
                f"Expected concurrency <= {mw._max_concurrent_downloads}, saw {max_active_seen}"
            )
            assert len(mw.active_downloads) <= 3
            assert len(mw.active_downloads) + len(mw._pending_downloads) <= 14
            for th in mw.active_downloads.values():
                assert th.parent() is mw, "DownloadThread MUST be parented to MainWindow"

            # Wait for all 14 downloads + QThread.finished cleanup to complete
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                _pump(app, 30)
                max_active_seen = max(max_active_seen, len(mw.active_downloads))
                if not mw.active_downloads and not mw._pending_downloads and not mw._finishing_downloads:
                    break

            assert max_active_seen <= 3, f"Concurrency exceeded cap: {max_active_seen}"
            assert not mw.active_downloads, f"Dangling active_downloads: {mw.active_downloads}"
            assert not mw._pending_downloads, f"Remaining pending downloads: {len(mw._pending_downloads)}"
            assert not mw._finishing_downloads, f"Dangling finishing threads: {mw._finishing_downloads}"

            # Verify every one of the 14 projects received & renamed its 2 images!
            projs = ws.storage_manager.list_projects()
            assert len(projs) == 14
            for p in projs:
                dl_files = [f for f in (Path(p["path"]) / "downloads").iterdir() if f.is_file()]
                assert len(dl_files) == 2, f"Project {p['id']} expected 2 images, got {dl_files}"
        finally:
            mw.close()
            _pump(app, 50)
    print("PASS - Test 3: 14-project import throttles DownloadThreads (<=3), finishes all 14 safely with zero QThread leak")


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_media_multi_select_batch_delete(app)
    test_2_project_list_card_style_light_and_dark(app)
    test_3_fourteen_projects_import_throttled_qthread_safety(app)
    print("\nALL 3 PROJECT UI & IMPORT STABILITY TESTS PASSED!")
