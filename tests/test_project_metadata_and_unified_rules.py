# -*- coding: utf-8 -*-
"""
Tests for:
1. ProjectMetadataEditorDialog (clipboard HTML/TSV parsing, whole-column paste-replace,
   single-cell edit, undo, checked-only filter, disk persistence, title_spoken_text extraction,
   phone_card_path resolution, and live sync with open ProjectDetailWidget).
2. UnifiedSettingsDialog Tab 4 direct embedding of Speech/Points/API/Import-Columns rules
   (no secondary dialog button, unified validation + save, workspace/hosted refresh,
   theme preview rollback on reject, null-cm resilience).
3. MainWindow toolbar wiring (`任务信息` button) & minimumSizeHint width <= 1100.
"""
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QMimeData, Qt
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QApplication, QListWidget, QListWidgetItem, QMessageBox, QPushButton

app = QApplication.instance() or QApplication(sys.argv)


def _make_project(base_dir: Path, idx: int, name: str, **extra) -> Path:
    from models.project_model import ProjectModel

    pdir = base_dir / f"{idx:02d}_{name}-flow"
    pdir.mkdir(parents=True, exist_ok=True)
    pm = ProjectModel(pdir)
    pm.index = idx
    pm.col1_name = name
    pm.col7_notes = extra.get("notes", "")
    pm.chinese_text = extra.get("chinese_text", f"中文{idx}")
    pm.original_text = extra.get("original_text", f"Hola mundo {idx}.")
    pm.custom_srt_text = extra.get("custom_srt_text", f"SRT行{idx}")
    pm.title_brief = extra.get("title_brief", f"初始标题{idx}")
    pm.phone_card_name = extra.get("phone_card_name", "")
    pm.phone_card_path = extra.get("phone_card_path", "")
    pm.save()
    return pdir


def test_1_clipboard_parsing():
    from views.project_metadata_editor_dialog import (
        format_grid_to_tsv,
        parse_clipboard_column_values,
        parse_clipboard_grid,
    )

    # 1) HTML table with multi-line <br> and <div> cells (Excel / Google Sheets style)
    html = (
        "<table>"
        "<tr><td>Linea 1<br>Linea 2</td><td>模板A：\"Titulo Uno\"</td></tr>"
        "<tr><td><div>Linea 3</div><div>Linea 4</div></td><td>模板B：\"Titulo Dos\"</td></tr>"
        "</table>"
    )
    grid, from_table = parse_clipboard_grid(html_text=html, plain_text="")
    assert from_table is True
    assert len(grid) == 2
    assert grid[0][0] == "Linea 1\nLinea 2"
    assert grid[0][1] == '模板A："Titulo Uno"'
    assert grid[1][0] == "Linea 3\nLinea 4"

    # 2) Quoted TSV fallback preserving internal newlines
    tsv = '"Fila 1A\nFila 1B"\t"Card A"\n"Fila 2A"\t"Card B"'
    grid2, from_table2 = parse_clipboard_grid(html_text="", plain_text=tsv)
    assert from_table2 is True
    assert grid2 == [["Fila 1A\nFila 1B", "Card A"], ["Fila 2A", "Card B"]]

    # 3) Column values extraction preserves multi-line cells via HTML
    vals = parse_clipboard_column_values(html_text=html, plain_text="")
    assert vals == ["Linea 1\nLinea 2", "Linea 3\nLinea 4"]

    # 4) Roundtrip format_grid_to_tsv -> parse_clipboard_grid
    rt_tsv = format_grid_to_tsv([["第一行\n第二行", "卡片A"], ["单行", "卡片B"]])
    rt_grid, _ = parse_clipboard_grid(html_text="", plain_text=rt_tsv)
    assert rt_grid == [["第一行\n第二行", "卡片A"], ["单行", "卡片B"]]
    print("PASS - Test 1: Clipboard HTML/TSV multi-line parsing & roundtrip")


def test_2_project_metadata_editor_dialog():
    from models.config_manager import ConfigManager
    from models.project_model import ProjectModel
    from views.project_metadata_editor_dialog import (
        COL_CHINESE,
        COL_PHONE_CARD,
        COL_SRT_LINES,
        COL_TITLE_BRIEF,
        ProjectMetadataEditorDialog,
    )

    orig_info = QMessageBox.information
    orig_warn = QMessageBox.warning
    orig_quest = QMessageBox.question
    QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok)
    QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok)
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)

    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws_dir = root / "projects"
            ws_dir.mkdir()
            cards_dir = root / "phone_cards"
            cards_dir.mkdir()
            vip_card = cards_dir / "VIP_Phone.png"
            gold_card = cards_dir / "Gold_Card.png"
            vip_card.write_bytes(b"PNG_FAKE_VIP")
            gold_card.write_bytes(b"PNG_FAKE_GOLD")

            p1 = _make_project(ws_dir, 1, "Alpha", phone_card_name="OldCard", phone_card_path="C:/stale/old.png")
            p2 = _make_project(ws_dir, 2, "Beta")
            p3 = _make_project(ws_dir, 3, "Gamma", phone_card_name="LegacyCard", phone_card_path="C:/stale/legacy.png")

            cm = ConfigManager(root)
            cm.reels_phone_cards_dir = str(cards_dir)

            # Build lightweight workspace stub with real QListWidget + open detail_widget for p1
            lw = QListWidget()
            for idx, (pp, checked) in enumerate([(p1, True), (p2, False), (p3, True)]):
                it = QListWidgetItem(f"{idx+1:02d}  {pp.name}")
                it.setData(Qt.ItemDataRole.UserRole, str(pp))
                it.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                lw.addItem(it)
            lw.setCurrentRow(0)

            open_pm1 = ProjectModel(p1)
            detail_stub = SimpleNamespace(project_path=p1, project_model=open_pm1)
            ws_stub = SimpleNamespace(
                workspace_name="测试工作区",
                list_projects=lw,
                detail_widget=detail_stub,
                main_window=SimpleNamespace(config_manager=cm),
            )

            dlg = ProjectMetadataEditorDialog(ws_stub, config_manager=cm)
            # Smart default: 2 of 3 checked in sidebar -> opens focused on the 2 checked rows; unchecking shows all 3
            assert dlg.chk_only_checked.isChecked() is True
            assert dlg.table.rowCount() == 2
            dlg.chk_only_checked.setChecked(False)
            assert dlg.table.rowCount() == 3
            assert dlg.table.item(0, COL_CHINESE).text() == "中文1"
            assert dlg.table.item(0, COL_SRT_LINES).text() == "SRT行1"

            # Whole-column paste-replace for Title Brief via HTML clipboard
            cb = QGuiApplication.clipboard()
            mime_title = QMimeData()
            mime_title.setHtml(
                '<table>'
                '<tr><td>陈渺-男2号，标题："Dios te escucha hoy"<br>红字高亮：escucha</td></tr>'
                '<tr><td>安沐晟，标题："Tres señales claras"</td></tr>'
                '<tr><td>小溪，标题："Nunca pierdas la fe"</td></tr>'
                '</table>'
            )
            mime_title.setText("fallback")
            cb.setMimeData(mime_title)
            dlg.paste_replace_column(COL_TITLE_BRIEF, start_row=0)

            assert "Dios te escucha hoy" in dlg.table.item(0, COL_TITLE_BRIEF).text()
            assert "\n红字高亮：escucha" in dlg.table.item(0, COL_TITLE_BRIEF).text()
            assert "Tres señales claras" in dlg.table.item(1, COL_TITLE_BRIEF).text()

            # Whole-column paste-replace for Phone Card Name (p3 cleared to empty)
            mime_phone = QMimeData()
            mime_phone.setHtml(
                "<table><tr><td>VIP_Phone</td></tr><tr><td>Gold_Card</td></tr><tr><td></td></tr></table>"
            )
            mime_phone.setText("VIP_Phone\nGold_Card\n")
            cb.setMimeData(mime_phone)
            dlg.paste_replace_column(COL_PHONE_CARD, start_row=0)
            assert dlg.table.item(0, COL_PHONE_CARD).text() == "VIP_Phone"
            assert dlg.table.item(1, COL_PHONE_CARD).text() == "Gold_Card"
            assert dlg.table.item(2, COL_PHONE_CARD).text() == ""

            # Single-cell inline edit on row 1 SRT (auto-pushes undo!) + undo + re-edit
            dlg.table.item(1, COL_SRT_LINES).setText("Primera línea\nSegunda línea")
            assert dlg.table.item(1, COL_SRT_LINES).text() == "Primera línea\nSegunda línea"
            dlg.undo_last_action()
            assert dlg.table.item(1, COL_SRT_LINES).text() == "SRT行2"
            dlg.table.item(1, COL_SRT_LINES).setText("Primera línea\nSegunda línea")

            # Checked-only filter should show 2 rows (p1, p3) without losing p2's edit
            dlg.chk_only_checked.setChecked(True)
            assert dlg.table.rowCount() == 2
            dlg.chk_only_checked.setChecked(False)
            assert dlg.table.rowCount() == 3
            assert dlg.table.item(1, COL_SRT_LINES).text() == "Primera línea\nSegunda línea"

            # Save changes
            dlg.save_changes()
            assert dlg.saved_count == 3

            # Verify disk persistence & derived fields & live in-memory sync
            pm1_disk = ProjectModel(p1)
            assert pm1_disk.title_brief == '陈渺-男2号，标题："Dios te escucha hoy"\n红字高亮：escucha'
            assert pm1_disk.title_spoken_text == "Dios te escucha hoy"
            assert pm1_disk.phone_card_name == "VIP_Phone"
            assert Path(pm1_disk.phone_card_path).resolve() == vip_card.resolve()
            # Live in-memory model must also be updated!
            assert open_pm1.title_brief == pm1_disk.title_brief
            assert open_pm1.title_spoken_text == "Dios te escucha hoy"
            assert open_pm1.phone_card_name == "VIP_Phone"

            pm2_disk = ProjectModel(p2)
            assert pm2_disk.custom_srt_text == "Primera línea\nSegunda línea"
            assert pm2_disk.phone_card_name == "Gold_Card"
            assert Path(pm2_disk.phone_card_path).resolve() == gold_card.resolve()

            pm3_disk = ProjectModel(p3)
            assert pm3_disk.phone_card_name == ""
            assert pm3_disk.phone_card_path == ""
            dlg.close()
    finally:
        QMessageBox.information = orig_info
        QMessageBox.warning = orig_warn
        QMessageBox.question = orig_quest

    print("PASS - Test 2: ProjectMetadataEditorDialog whole-column/single-cell edit, undo, filter & save")


def test_3_unified_settings_embedded_rules():
    from models.config_manager import ConfigManager
    from services.theme_manager import ThemeManager
    from views.unified_settings_dialog import UnifiedSettingsDialog

    orig_info = QMessageBox.information
    orig_warn = QMessageBox.warning
    QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok)
    QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok)

    try:
        ThemeManager.apply_theme("light")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cm = ConfigManager(root)
            cm.save()

            sync_calls = {"detail_set_cm": 0, "detail_populate": 0, "hosted_sync": 0, "theme_applied": None}

            class _DetailStub:
                project_model = object()
                def set_config_manager(self, _cm):
                    sync_calls["detail_set_cm"] += 1
                def populate_segments_table(self):
                    sync_calls["detail_populate"] += 1

            class _HostedStub:
                def sync_from_config_manager(self):
                    sync_calls["hosted_sync"] += 1

            hosted_stub = _HostedStub()
            mw_stub = SimpleNamespace(
                config_manager=cm,
                agy_runner=None,
                gpt_image_tab=None,
                story_video_tab=None,
                active_workspace=None,
                workspace_pages=[SimpleNamespace(detail_widget=_DetailStub())],
                _get_loaded_tab=lambda key: hosted_stub if key == "hosted_mode" else None,
                apply_theme_mode=lambda mode, save_config=False: sync_calls.__setitem__("theme_applied", mode),
            )

            dlg = UnifiedSettingsDialog(mw_stub, initial_tab=UnifiedSettingsDialog.TAB_APPEARANCE)
            assert dlg.tabs.currentIndex() == UnifiedSettingsDialog.TAB_APPEARANCE
            assert dlg.rules_panel is not None
            assert not dlg.rules_panel.isWindow()
            assert not dlg.rules_panel.btn_save.isVisible()
            assert not dlg.rules_panel.btn_cancel.isVisible()

            # Verify NO legacy secondary button ("打开口播断句") exists anywhere inside UnifiedSettingsDialog
            all_btn_texts = [b.text() for b in dlg.findChildren(QPushButton)]
            assert not any("打开口播断句" in t for t in all_btn_texts), f"Unexpected secondary button found: {all_btn_texts}"
            assert any("提示词与运镜预设" in t for t in all_btn_texts)

            # Edit embedded speech rules directly inside Tab 4
            dlg.rules_panel.spin_max_points.setValue(75)
            dlg.rules_panel.spin_edge_extra_duration.setValue(2)
            dlg.rules_panel.txt_gladia_keys.setPlainText("gla_test_alpha\ngla_test_beta")
            dlg.rules_panel.table_char_dur.item(0, 0).setText("35")
            idx_125 = dlg.cmb_ui_scale.findData(1.25)
            assert idx_125 >= 0
            dlg.cmb_ui_scale.setCurrentIndex(idx_125)

            # Save through UnifiedSettingsDialog
            dlg.save_all_settings()
            assert dlg.result() == UnifiedSettingsDialog.DialogCode.Accepted
            assert dlg.ui_scale_changed is True
            assert sync_calls["detail_set_cm"] == 1
            assert sync_calls["detail_populate"] == 1
            assert sync_calls["hosted_sync"] == 1

            # Reload from disk and verify ALL embedded rule changes persisted
            cm2 = ConfigManager(root)
            assert cm2.max_batch_points == 75
            assert cm2.edge_extra_duration == 2
            assert cm2.gladia_api_keys == ["gla_test_alpha", "gla_test_beta"]
            assert cm2.char_duration_rules[0]["max_chars"] == 35
            assert abs(cm2.ui_scale - 1.25) < 0.01
            dlg.close()

            # Test validation rejection: remove required import column 'link' -> must abort save & jump to TAB_APPEARANCE
            dlg_val = UnifiedSettingsDialog(mw_stub, initial_tab=UnifiedSettingsDialog.TAB_PATHS)
            for cb in dlg_val.rules_panel.import_col_combos:
                if cb.currentData() == "link":
                    cb.setCurrentIndex(cb.findData("empty"))
            dlg_val.save_all_settings()
            assert dlg_val.result() != UnifiedSettingsDialog.DialogCode.Accepted
            assert dlg_val.tabs.currentIndex() == UnifiedSettingsDialog.TAB_APPEARANCE
            dlg_val.close()

            # Test reject() reverts live-previewed theme
            cm.theme_mode = "light"
            ThemeManager.apply_theme("light")
            dlg_rej = UnifiedSettingsDialog(mw_stub, initial_tab=UnifiedSettingsDialog.TAB_APPEARANCE)
            idx_dark = dlg_rej.cmb_theme_mode.findData("dark")
            assert idx_dark >= 0
            dlg_rej.cmb_theme_mode.setCurrentIndex(idx_dark)
            assert ThemeManager.get_mode() == "dark"
            dlg_rej.reject()
            assert ThemeManager.get_mode() == "light"

            # Test resilience when config_manager is None (minimal stub)
            stub_empty = SimpleNamespace(config_manager=None, agy_runner=None, gpt_image_tab=None, story_video_tab=None)
            dlg_null = UnifiedSettingsDialog(stub_empty)
            assert dlg_null.rules_panel is not None
            dlg_null.close()
    finally:
        QMessageBox.information = orig_info
        QMessageBox.warning = orig_warn
        ThemeManager.apply_theme("light")

    print("PASS - Test 3: UnifiedSettingsDialog Tab 4 embedded rules, validation, save sync & theme rollback")


def test_4_main_window_toolbar_and_visual_snapshots():
    from unittest.mock import patch
    from models.config_manager import ConfigManager
    from views.main_window import MainWindow
    from views.project_metadata_editor_dialog import ProjectMetadataEditorDialog
    from views.unified_settings_dialog import UnifiedSettingsDialog

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ws_dir = root / "ws"
        ws_dir.mkdir()
        _make_project(ws_dir, 1, "陈渺-男2号-示例", custom_srt_text="Primera línea\nSegunda línea", title_brief='陈渺-男2号，标题："Dios está contigo"', phone_card_name="男2号电话卡")
        _make_project(ws_dir, 2, "安沐晟-示例", custom_srt_text="Texto de prueba\nSegunda parte", title_brief='安沐晟，标题："Señales del cielo"', phone_card_name="女1号电话卡")

        cfg_init = ConfigManager(root)
        cfg_init.base_path = str(ws_dir)
        cfg_init.project_workspaces = [{"id": "ws_1", "name": "项目管理", "base_path": str(ws_dir)}]
        cfg_init.active_workspace_id = "ws_1"
        cfg_init.save()

        with patch.object(QMessageBox, "information"), patch.object(QMessageBox, "warning"), patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            win = MainWindow(str(root))
            try:
                assert hasattr(win, "btn_top_edit_project_meta")
                assert win.btn_top_edit_project_meta.text() == "任务信息"
                min_w = win.minimumSizeHint().width()
                assert min_w <= 1100, f"MainWindow minimumSizeHint width too wide: {min_w}"

                # Render offscreen screenshots for visual inspection if FLOWCUE_SNAPSHOT_DIR is set
                snap_dir = os.environ.get("FLOWCUE_SNAPSHOT_DIR", "").strip()
                if snap_dir:
                    out_dir = Path(snap_dir)
                    out_dir.mkdir(parents=True, exist_ok=True)

                    ws_page = win.active_workspace
                    dlg_meta = ProjectMetadataEditorDialog(ws_page, config_manager=win.config_manager)
                    dlg_meta.resize(1060, 560)
                    dlg_meta.show()
                    app.processEvents()
                    dlg_meta.grab().save(str(out_dir / "preview_project_metadata_editor.png"))
                    dlg_meta.close()

                    dlg_set = UnifiedSettingsDialog(win, initial_tab=UnifiedSettingsDialog.TAB_APPEARANCE)
                    dlg_set.resize(900, 680)
                    dlg_set.show()
                    app.processEvents()
                    dlg_set.grab().save(str(out_dir / "preview_unified_settings_tab4.png"))
                    dlg_set.close()
            finally:
                try:
                    if hasattr(win, "ws_server") and win.ws_server:
                        win.ws_server.stop()
                except Exception:
                    pass
                try:
                    if hasattr(win, "mcp_bridge") and win.mcp_bridge:
                        win.mcp_bridge.stop()
                except Exception:
                    pass
                win.close()

    print(f"PASS - Test 4: MainWindow toolbar button wired cleanly (minimumSizeHint width={min_w} <= 1100)")


if __name__ == "__main__":
    test_1_clipboard_parsing()
    test_2_project_metadata_editor_dialog()
    test_3_unified_settings_embedded_rules()
    test_4_main_window_toolbar_and_visual_snapshots()
    print("\nALL TESTS PASSED")
