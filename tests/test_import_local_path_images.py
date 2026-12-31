# -*- coding: utf-8 -*-
"""
Automated tests for dual Cloud Link + Local Folder/Image Path import in Project Management.
Verifies:
  1. parse_resource_entries & normalize_local_path (spaces, quotes, Chinese chars, file:// URI, mixed lines, UNC block).
  2. DownloadThread local folder copy (natural ordering, non-image filtering, nested folder fallback, single image, duplicate filename safety, source preserved, self-copy guard, UNC & non-Drive URL security blocks).
  3. ImportDialog HTML & TSV parsing (local folder, Google Drive link, mixed cell) and end-to-end confirm_import -> copy -> global sequential rename (FC0001..).
  4. MediaTabMixin UI controls & metadata persistence when editing local path.
"""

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

from PIL import Image
from PyQt6.QtWidgets import QApplication, QMessageBox

from models.config_manager import ConfigManager
from models.project_model import ProjectModel
from models.storage_manager import StorageManager
from services.downloader import (
    DownloadThread,
    is_unc_or_device_path,
    looks_like_local_resource,
    normalize_local_path,
    parse_resource_entries,
)
from views.import_dialog import ImportDialog
from views.project_detail_widget import ProjectDetailWidget


def _make_png(path: Path, color=(120, 80, 200)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), color).save(path)


def _run_download_sync(app: QApplication, source_text: str, out_dir: Path):
    done = []
    th = DownloadThread(source_text, out_dir)
    th.finished_signal.connect(lambda ok, msg: done.append((ok, msg)))
    th.start()
    for _ in range(100):
        app.processEvents()
        if done:
            break
        time.sleep(0.02)
    th.wait(3000)
    assert done, "DownloadThread did not emit finished_signal"
    return done[0]


def test_1_entry_parser_and_security():
    # Spaces, parentheses, commas, quotes in Windows local paths must NOT be split
    raw = (
        '"D:\\人物 素材\\01 玛丽亚 (精修), v2"\n'
        "https://drive.google.com/drive/folders/abc123 https://drive.google.com/file/d/def456/view\n"
        "C:/Users/Test/a.png; C:/Users/Test/b.jpg\n"
        "file:///D:/My%20Photos/%E4%BA%BA%E7%89%A9\n"
    )
    entries = parse_resource_entries(raw)
    assert entries[0] == r"D:\人物 素材\01 玛丽亚 (精修), v2", f"Unexpected entry[0]: {entries}"
    assert entries[1] == "https://drive.google.com/drive/folders/abc123"
    assert entries[2] == "https://drive.google.com/file/d/def456/view"
    assert entries[3] == "C:/Users/Test/a.png"
    assert entries[4] == "C:/Users/Test/b.jpg"
    assert entries[5] == "file:///D:/My%20Photos/%E4%BA%BA%E7%89%A9"

    uri_path = normalize_local_path(entries[5])
    assert uri_path is not None and str(uri_path).replace("\\", "/") == "D:/My Photos/人物"

    # UNC & device path detection
    assert is_unc_or_device_path(r"\\192.168.1.5\share\img.png") is True
    assert is_unc_or_device_path("//evil-host/share/img.png") is True
    assert is_unc_or_device_path("file://evil-host/share/img.png") is True
    assert normalize_local_path(r"\\192.168.1.5\share\img.png") is None
    assert looks_like_local_resource(r"\\192.168.1.5\share\img.png") is True
    assert looks_like_local_resource("https://drive.google.com/drive/folders/abc") is False
    print("PASS - Test 1: parse_resource_entries, file:// URI, quotes/spaces & UNC security detection")


def test_2_download_thread_local_copy_and_rename(app: QApplication):
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        # Folder with spaces, non-image junk, and natural-order filenames (1, 2, 10)
        src_folder_a = tp / "素材 文件夹 A"
        _make_png(src_folder_a / "10.webp", (10, 10, 10))
        _make_png(src_folder_a / "1.png", (100, 10, 10))
        _make_png(src_folder_a / "2.jpg", (10, 100, 10))
        (src_folder_a / "notes.txt").write_text("ignore me", encoding="utf-8")
        (src_folder_a / "Thumbs.db").write_bytes(b"junk")

        proj_dir = tp / "workspace" / "01_测试人物"
        dl_dir = proj_dir / "downloads"
        ok, msg = _run_download_sync(app, f'"{src_folder_a}"', dl_dir)
        assert ok is True, f"Local folder copy failed: {msg}"
        assert "3 张图片" in msg

        # Source files remain untouched (copy, not move)
        assert (src_folder_a / "1.png").is_file()
        assert (src_folder_a / "2.jpg").is_file()
        assert (src_folder_a / "10.webp").is_file()

        # Non-image files were NOT copied
        copied_names = sorted(p.name for p in dl_dir.iterdir())
        assert copied_names == ["1.png", "10.webp", "2.jpg"], f"Unexpected copied files: {copied_names}"

        # ProjectModel.rename_images preserves natural order (1 -> FC0001.png, 2 -> FC0002.jpg, 10 -> FC0003.webp)
        pm = ProjectModel(proj_dir)
        cnt = pm.rename_images()
        assert cnt == 3
        pm.update_media_files()
        renamed = sorted(p.name for p in dl_dir.iterdir())
        assert renamed == ["FC0001.png", "FC0002.jpg", "FC0003.webp"], f"Order/rename mismatch: {renamed}"

        # Duplicate filename collision across two local folders -> neither overwrites
        src_folder_b = tp / "素材B"
        _make_png(src_folder_b / "1.png", (200, 200, 200))
        proj2 = tp / "workspace" / "02_双目录"
        ok2, msg2 = _run_download_sync(app, f"{src_folder_a}\n{src_folder_b}", proj2 / "downloads")
        assert ok2 is True and "4 张图片" in msg2
        assert len(list((proj2 / "downloads").iterdir())) == 4

        # Nested folder fallback when top-level has no images
        nested_root = tp / "嵌套目录"
        _make_png(nested_root / "正面照" / "portrait.png", (50, 150, 250))
        proj3 = tp / "workspace" / "03_嵌套"
        ok3, msg3 = _run_download_sync(app, str(nested_root), proj3 / "downloads")
        assert ok3 is True and "1 张图片" in msg3
        assert (proj3 / "downloads" / "portrait.png").is_file()

        # Single local image file
        single_img = tp / "single_hero.jpg"
        _make_png(single_img, (255, 0, 0))
        proj4 = tp / "workspace" / "04_单图"
        ok4, msg4 = _run_download_sync(app, str(single_img), proj4 / "downloads")
        assert ok4 is True and "1 张图片" in msg4
        assert (proj4 / "downloads" / "single_hero.jpg").is_file()

        # Self-copy guard (source == downloads dir)
        ok_self, _ = _run_download_sync(app, str(proj4 / "downloads"), proj4 / "downloads")
        assert ok_self is True and len(list((proj4 / "downloads").iterdir())) == 1

        # Security blocks: UNC path & non-Google-Drive URL
        ok_unc, msg_unc = _run_download_sync(app, r"\\127.0.0.1\c$\secret.png", tp / "out_unc")
        assert ok_unc is False and "安全拦截" in msg_unc
        ok_evil, msg_evil = _run_download_sync(app, "https://evil.example.com/a.png", tp / "out_evil")
        assert ok_evil is False and "安全拦截" in msg_evil
        ok_miss, msg_miss = _run_download_sync(app, str(tp / "not_existing_folder"), tp / "out_miss")
        assert ok_miss is False and "不存在" in msg_miss

    print("PASS - Test 2: DownloadThread local folder/file copy, natural order, collision guard & security blocks")


def test_3_import_dialog_end_to_end(app: QApplication):
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        ws_root = tp / "projects_root"
        ws_root.mkdir()
        cfg_dir = tp / "cfg"
        cfg_dir.mkdir()
        cm = ConfigManager(cfg_dir)
        cm.import_columns = ["name", "chinese", "original", "link"]
        cm.save()
        sm = StorageManager(cfg_dir, initial_base_path=ws_root, persist_global=False)

        folder1 = tp / "本地角色 1号"
        folder2 = tp / "本地角色 2号"
        _make_png(folder1 / "a.png")
        _make_png(folder1 / "b.png")
        _make_png(folder2 / "c.jpg")

        # Parent mock mimicking MainWindow.start_background_download + on_background_download_finished
        dispatched = []

        class _MockParent(ProjectDetailWidget):
            def __init__(self):
                super().__init__()
                self.config_manager = cm

            def start_background_download(self, proj_id, url, proj_dir, workspace_page=None):
                dispatched.append((proj_id, url, Path(proj_dir)))
                ok, _ = _run_download_sync(app, url, Path(proj_dir) / "downloads")
                assert ok is True
                pm = ProjectModel(Path(proj_dir))
                pm.rename_images()
                pm.update_media_files()

        parent = _MockParent()
        dlg = ImportDialog(sm, parent=parent, config_manager=cm)

        # 1) HTML parsing with local folder, cloud link, and mixed cell
        html = f"""
        <table>
          <tr><td>角色一</td><td>中文1</td><td>Hola mundo uno.</td><td>"{folder1}"</td></tr>
          <tr><td>角色二</td><td>中文2</td><td>Hola mundo dos.</td><td>{folder2}</td></tr>
          <tr><td>角色三</td><td>中文3</td><td>Hola tres.</td><td><a href="https://drive.google.com/drive/folders/cloud123">云盘</a><br>{folder2}</td></tr>
        </table>
        """
        rows_html = dlg.parse_html_table(html)
        assert len(rows_html) == 3
        dlg.imported_rows = rows_html
        dlg.populate_table()
        assert dlg.table.item(0, 4).text() == f'"{folder1}"'
        assert dlg.table.item(1, 4).text() == str(folder2)
        mixed_cell = dlg.table.item(2, 4).text()
        assert "https://drive.google.com/drive/folders/cloud123" in mixed_cell and str(folder2) in mixed_cell

        # 2) TSV parsing + confirm_import on the two local-folder rows
        tsv = f'角色一\t中文1\tHola mundo uno.\t"{folder1}"\n角色二\t中文2\tHola mundo dos.\t{folder2}\n'
        rows_tsv = dlg.parse_tsv_text(tsv)
        assert len(rows_tsv) == 2
        dlg.imported_rows = rows_tsv
        dlg.populate_table()

        with patch.object(QMessageBox, "information", return_value=QMessageBox.StandardButton.Ok):
            dlg.confirm_import()

        assert len(dispatched) == 2
        p1_imgs = sorted(p.name for p in (dispatched[0][2] / "downloads").iterdir())
        p2_imgs = sorted(p.name for p in (dispatched[1][2] / "downloads").iterdir())
        assert p1_imgs == ["FC0001.png", "FC0002.png"], f"Project 1 renamed mismatch: {p1_imgs}"
        assert p2_imgs == ["FC0003.jpg"], f"Project 2 sequential global rename mismatch: {p2_imgs}"

        # 3) MediaTabMixin UI check & metadata persistence
        parent.set_project(dispatched[0][2])
        assert hasattr(parent, "btn_pick_local_media_dir")
        assert "本地文件夹" in parent.txt_gdrive_url.placeholderText()
        parent.txt_gdrive_url.setPlainText(str(folder2))
        parent.start_download()
        reloaded = ProjectModel(dispatched[0][2])
        assert reloaded.google_drive_url == str(folder2)
        parent.close()
        dlg.close()

    print("PASS - Test 3: ImportDialog HTML/TSV parsing, end-to-end local import, global rename & MediaTab UI")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_entry_parser_and_security()
    test_2_download_thread_local_copy_and_rename(app)
    test_3_import_dialog_end_to_end(app)
    print("\nALL LOCAL PATH + CLOUD LINK IMPORT TESTS PASSED.")


if __name__ == "__main__":
    main()
