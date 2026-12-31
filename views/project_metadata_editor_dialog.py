# -*- coding: utf-8 -*-
"""
项目管理 — 批量/单独查看与编辑任务导入信息弹窗（ProjectMetadataEditorDialog）

支持查看并修改当前「项目管理」工作区中所有已导入大任务的扩展信息：
  - ✂️ 段落/断行文案 (SRT) (`custom_srt_text`)
  - 🎨 标题与备注 (`title_brief` -> 自动同步提取 `title_spoken_text`)
  - 📞 电话卡片名称 (`phone_card_name` -> 自动按目录重新匹配 `phone_card_path`)
  - 🇨🇳 中文文案 (`chinese_text`)

交互特性：
  - 完整保留 Excel / Google Sheets 单元格内多行换行（HTML <table> 优先 + TSV csv.reader 兜底）
  - 支持顶部一键「整列粘贴替换」、列头右键整列替换、整列复制、Ctrl+V 智能粘贴（单格/多行/多列）
  - 支持双击单元格内多行编辑 + 「📝 放大编辑当前格」弹窗 + 「↩️ 撤销」防误操作
  - 保存时仅落盘发生改动的项目，并自动同步刷新当前右侧打开的 ProjectDetailWidget 内存模型
"""
from __future__ import annotations

import csv
import io
import os
from pathlib import Path

from bs4 import BeautifulSoup
from PyQt6.QtCore import QEvent, QModelIndex, Qt
from PyQt6.QtGui import QBrush, QColor, QGuiApplication, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from models.project_model import ProjectModel
from services.reels_card_helper import extract_title_spoken_text, resolve_phone_card_file


COL_PROJECT = 0
COL_SRT_LINES = 1
COL_TITLE_BRIEF = 2
COL_PHONE_CARD = 3
COL_CHINESE = 4

EDITABLE_COLUMNS: list[tuple[int, str, str, bool]] = [
    (COL_SRT_LINES, "custom_srt_text", "✂️ 段落/断行文案 (SRT)", True),
    (COL_TITLE_BRIEF, "title_brief", "🎨 标题与备注", True),
    (COL_PHONE_CARD, "phone_card_name", "📞 电话卡片名称", False),
    (COL_CHINESE, "chinese_text", "🇨🇳 中文文案", True),
]
COL_META_BY_IDX = {col: (field, label, multiline) for col, field, label, multiline in EDITABLE_COLUMNS}


def _extract_html_cell_text(td) -> str:
    """Extracts text from a single HTML <td>/<th> while faithfully preserving in-cell line breaks."""
    # Clone via string re-parse or iterate safely without mutating caller soup if needed
    parts: list[str] = []
    block_tags = {"p", "div", "li"}

    def _walk(node):
        name = getattr(node, "name", None)
        if name is None:
            parts.append(str(node))
            return
        low = name.lower()
        if low == "br":
            parts.append("\n")
            return
        if low in ("style", "script"):
            return
        need_leading_nl = low in block_tags and parts and not parts[-1].endswith("\n")
        if need_leading_nl:
            parts.append("\n")
        for child in node.children:
            _walk(child)
        if low in block_tags and parts and not parts[-1].endswith("\n"):
            parts.append("\n")

    _walk(td)
    raw = "".join(parts).replace("\r\n", "\n").replace("\r", "\n")
    # Collapse excess trailing/leading whitespace on the outer cell boundary while keeping internal newlines
    return raw.strip()


def parse_clipboard_grid(html_text: str = "", plain_text: str = "") -> tuple[list[list[str]], bool]:
    """
    Parses clipboard content into a 2D grid of cell strings + `from_table` flag.
    - Prefer HTML `<table><tr><td>` (Excel / Google Sheets / WPS preserve multi-line cells inside `<td>`).
    - Fallback to TSV (`csv.reader(..., delimiter='\\t')`) which respects quoted multi-line cells.
    - Returns `(grid, from_table)` where `from_table=True` means structured spreadsheet rows were parsed.
    """
    if html_text and "<tr" in html_text.lower():
        try:
            soup = BeautifulSoup(html_text, "html.parser")
            rows: list[list[str]] = []
            for tr in soup.find_all("tr"):
                cells = tr.find_all(["td", "th"], recursive=False)
                if not cells:
                    cells = tr.find_all(["td", "th"])
                if not cells:
                    continue
                rows.append([_extract_html_cell_text(c) for c in cells])
            # Keep intentional empty trailing <tr> cells (e.g. clearing the last project's card);
            # only reject if the entire HTML selection has zero cells.
            if rows:
                return rows, True
        except Exception:
            pass

    if plain_text:
        normalized = plain_text.replace("\r\n", "\n").replace("\r", "\n")
        # Strip a single trailing newline Excel/Sheets appends to copied selections
        if normalized.endswith("\n"):
            normalized = normalized[:-1]
        if not normalized:
            return [], False

        has_tab = "\t" in normalized
        has_quoted_nl = '"' in normalized
        if has_tab or has_quoted_nl:
            try:
                rows = [
                    [cell.strip() for cell in row]
                    for row in csv.reader(io.StringIO(normalized), delimiter="\t")
                ]
                if rows:
                    return rows, (has_tab or len(rows) > 1)
            except Exception:
                pass

        # Plain text without tabs/quotes: return line list with from_table=False so callers can decide
        # (whole-column paste splits by lines; single-cell Ctrl+V keeps the whole multi-line text intact)
        return [[normalized.strip()]], False

    return [], False


def parse_clipboard_column_values(html_text: str = "", plain_text: str = "") -> list[str]:
    """
    Extracts a 1D list of values for whole-column paste replacement.
    - Preserves in-cell newlines for Excel / Google Sheets HTML tables and quoted TSV.
    - For plain unquoted text (e.g., copied from Notepad), splits by lines cleanly.
    """
    grid, from_table = parse_clipboard_grid(html_text=html_text, plain_text=plain_text)
    if not grid:
        return []
    if from_table:
        return [row[0] if row else "" for row in grid]

    # Unstructured plain text: split line-by-line (strip only the single trailing newline)
    raw = (plain_text or "").replace("\r\n", "\n").replace("\r", "\n")
    if raw.endswith("\n"):
        raw = raw[:-1]
    return [ln.strip() for ln in raw.split("\n")]


def format_grid_to_tsv(grid: list[list[str]]) -> str:
    """Formats a 2D cell grid as standard TSV (quoting cells with newlines/tabs for Excel/Sheets roundtrip)."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter="\t", lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    for row in grid:
        writer.writerow([str(c or "") for c in row])
    return buf.getvalue().rstrip("\n")


class _MultiLineCellDelegate(QStyledItemDelegate):
    """Provides in-cell QPlainTextEdit for multi-line columns (Ctrl+Enter commits, Enter inserts newline)."""

    def createEditor(self, parent, option, index: QModelIndex):
        col = index.column()
        meta = COL_META_BY_IDX.get(col)
        if meta and meta[2]:
            editor = QPlainTextEdit(parent)
            editor.setTabChangesFocus(True)
            editor.setPlaceholderText("输入内容（Enter 换行，Ctrl+Enter 或点外部确认）...")
            editor.installEventFilter(self)
            return editor
        return super().createEditor(parent, option, index)

    def setEditorData(self, editor, index: QModelIndex):
        if isinstance(editor, QPlainTextEdit):
            editor.setPlainText(str(index.data(Qt.ItemDataRole.EditRole) or ""))
            return
        super().setEditorData(editor, index)

    def setModelData(self, editor, model, index: QModelIndex):
        if isinstance(editor, QPlainTextEdit):
            model.setData(index, editor.toPlainText().strip(), Qt.ItemDataRole.EditRole)
            return
        super().setModelData(editor, model, index)

    def updateEditorGeometry(self, editor, option, index: QModelIndex):
        if isinstance(editor, QPlainTextEdit):
            rect = option.rect
            min_h = max(rect.height(), 92)
            editor.setGeometry(rect.x(), rect.y(), max(rect.width(), 220), min_h)
            return
        super().updateEditorGeometry(editor, option, index)

    def eventFilter(self, editor, event):
        if isinstance(editor, QPlainTextEdit) and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            mods = event.modifiers()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (mods & Qt.KeyboardModifier.ControlModifier):
                self.commitData.emit(editor)
                self.closeEditor.emit(editor)
                return True
            if key == Qt.Key.Key_Escape:
                self.closeEditor.emit(editor)
                return True
        return super().eventFilter(editor, event)


class _ZoomCellEditDialog(QDialog):
    """Roomy multi-line editor modal for editing a single project's field comfortably."""

    def __init__(self, project_label: str, field_label: str, initial_text: str, multiline: bool = True, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"📝 编辑「{field_label}」 — {project_label}")
        self.resize(620, 400 if multiline else 190)
        self._multiline = multiline

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        lbl = QLabel(f"<b>任务</b>：{project_label}　｜　<b>字段</b>：{field_label}")
        lbl.setWordWrap(True)
        lay.addWidget(lbl)

        if multiline:
            self.editor = QPlainTextEdit()
            self.editor.setPlainText(initial_text or "")
            self.editor.setPlaceholderText("在此输入或粘贴完整多行文本...")
            lay.addWidget(self.editor, 1)
        else:
            self.editor = QLineEdit()
            self.editor.setText(initial_text or "")
            self.editor.setPlaceholderText("输入电话卡片预设名称（如 Carmenlina / 电话卡A）...")
            lay.addWidget(self.editor)

        btn_row = QHBoxLayout()
        btn_paste = QPushButton("📋 从剪贴板替换内容")
        btn_paste.clicked.connect(self._paste_replace)
        btn_row.addWidget(btn_paste)

        btn_clear = QPushButton("🧹 清空")
        btn_clear.clicked.connect(self._clear_text)
        btn_row.addWidget(btn_clear)

        btn_row.addStretch(1)

        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)

        btn_ok = QPushButton("✅ 确定应用")
        btn_ok.setStyleSheet("background-color: #10B981; color: white; font-weight: bold; padding: 6px 14px; border-radius: 4px; border: none;")
        btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)

    def _paste_replace(self):
        cb = QGuiApplication.clipboard()
        txt = (cb.text() if cb else "").strip()
        if self._multiline:
            self.editor.setPlainText(txt)
        else:
            self.editor.setText(txt.splitlines()[0].strip() if txt else "")

    def _clear_text(self):
        if self._multiline:
            self.editor.clear()
        else:
            self.editor.clear()

    def get_text(self) -> str:
        if self._multiline:
            return self.editor.toPlainText().strip()
        return self.editor.text().strip()


class ProjectMetadataEditorDialog(QDialog):
    """
    批量查看与编辑当前「项目管理」工作区所有任务扩展导入信息的弹窗：
      - 段落/断行文案 (SRT)
      - 标题与备注 (Reels 标题卡)
      - 电话卡片预设名称 (Reels 电话卡)
      - 中文文案
    支持单格双击/放大修改，也支持从 Excel / Google Sheets 整列复制粘贴替换。
    """

    def __init__(self, workspace_page, config_manager=None, parent=None):
        dlg_parent = parent if isinstance(parent, QWidget) else (workspace_page if isinstance(workspace_page, QWidget) else None)
        super().__init__(dlg_parent)
        self.workspace_page = workspace_page
        self.cm = config_manager or getattr(getattr(workspace_page, "main_window", None), "config_manager", None)
        self._all_entries: list[dict] = []      # All workspace projects loaded from disk
        self._visible_entries: list[dict] = []  # Currently displayed subset (all or checked-only)
        self._undo_stack: list[list[dict[str, str]]] = []
        self._suppress_item_changed = False
        self.saved_count: int = 0

        ws_name = getattr(workspace_page, "workspace_name", "项目管理") or "项目管理"
        self.setWindowTitle(f"📋 任务扩展信息管理（段落文案 / 标题与备注 / 电话卡片）— 【{ws_name}】")
        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else None
        init_w = min(1160, int(avail.width() * 0.90)) if avail else 1080
        init_h = min(720, int(avail.height() * 0.86)) if avail else 680
        self.resize(init_w, init_h)
        self.setMinimumSize(760, 480)

        self._load_projects()
        self._init_ui()
        self._populate_table()

    def _load_projects(self):
        """Loads metadata for every project in the workspace in exact sidebar order."""
        self._all_entries = []
        ws = self.workspace_page
        if not ws:
            return

        # Collect checked state & current selection from sidebar list
        checked_paths: set[str] = set()
        current_path = ""
        list_w = getattr(ws, "list_projects", None)
        if list_w is not None:
            cur_item = list_w.currentItem()
            if cur_item:
                current_path = os.path.normcase(str(cur_item.data(Qt.ItemDataRole.UserRole) or ""))
            for i in range(list_w.count()):
                it = list_w.item(i)
                if it is None:
                    continue
                p_str = str(it.data(Qt.ItemDataRole.UserRole) or "")
                if not p_str:
                    continue
                if it.checkState() == Qt.CheckState.Checked:
                    checked_paths.add(os.path.normcase(p_str))

        raw_projects = []
        if list_w is not None and list_w.count() > 0:
            for i in range(list_w.count()):
                it = list_w.item(i)
                if it is None:
                    continue
                p_str = str(it.data(Qt.ItemDataRole.UserRole) or "")
                meta = it.data(Qt.ItemDataRole.UserRole + 1) or {}
                if p_str:
                    lbl = it.text().replace("●", "").strip()
                    raw_projects.append((p_str, lbl, meta))
        elif getattr(ws, "storage_manager", None):
            for p in ws.storage_manager.list_projects():
                lbl = f"{p['index_str']}  {p['col1']}" + (f" - {p['col7']}" if p.get("col7") else "")
                raw_projects.append((str(p["path"]), lbl, p))

        # Reuse in-memory open detail model if it matches, to avoid losing unsaved edits
        open_detail = getattr(ws, "detail_widget", None)
        open_path_norm = (
            os.path.normcase(str(open_detail.project_path))
            if (open_detail and getattr(open_detail, "project_path", None) and getattr(open_detail, "project_model", None))
            else ""
        )

        for p_str, lbl, _meta in raw_projects:
            p_norm = os.path.normcase(p_str)
            try:
                if open_path_norm and p_norm == open_path_norm:
                    pm = open_detail.project_model
                else:
                    pm = ProjectModel(Path(p_str))
            except Exception:
                continue

            orig_vals = {
                "custom_srt_text": str(getattr(pm, "custom_srt_text", "") or "").strip(),
                "title_brief": str(getattr(pm, "title_brief", "") or "").strip(),
                "phone_card_name": str(getattr(pm, "phone_card_name", "") or "").strip(),
                "chinese_text": str(getattr(pm, "chinese_text", "") or "").strip(),
            }
            has_sidebar_list = bool(list_w is not None and list_w.count() > 0)
            self._all_entries.append({
                "path": p_str,
                "path_norm": p_norm,
                "label": lbl,
                "checked": (p_norm in checked_paths) if has_sidebar_list else True,
                "is_current": (p_norm == current_path),
                "orig": dict(orig_vals),
                "curr": dict(orig_vals),
                "title_card_path": str(getattr(pm, "title_card_path", "") or "").strip(),
                "phone_card_path": str(getattr(pm, "phone_card_path", "") or "").strip(),
            })

    def _is_dark_theme(self) -> bool:
        try:
            from services.theme_manager import ThemeManager
            return ThemeManager.get_mode() == "dark"
        except Exception:
            return False

    @staticmethod
    def _mk_btn(text: str, bg: str = "#475569", hover: str = "#334155") -> QPushButton:
        b = QPushButton(text)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setStyleSheet(
            f"QPushButton {{ background-color: {bg}; color: white; font-weight: bold; "
            f"padding: 5px 10px; border-radius: 5px; font-size: 12px; border: none; }}"
            f"QPushButton:hover {{ background-color: {hover}; }}"
            f"QPushButton:disabled {{ background-color: #9CA3AF; }}"
        )
        return b

    def _init_ui(self):
        dark = self._is_dark_theme()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        # Info banner
        hint = QLabel(
            "💡 <b>使用说明</b>：支持查看并修改每个大任务导入的「段落/断行文案」「标题与备注」「电话卡片名称」「中文文案」。\n"
            "• <b>整列替换</b>：在 Excel / Google Sheets 复制整列后，点下方对应「整列粘贴替换」按钮（或右键列头）即可按行一键替换；保留单元格内多行换行不串行。\n"
            "• <b>单独修改</b>：双击任意单元格直接编辑（多行按 Ctrl+Enter 确认），或选中单元格点「📝 放大编辑」/ 直接按 Ctrl+V 替换单格。"
        )
        hint.setWordWrap(True)
        if dark:
            hint.setStyleSheet(
                "background: #1E293B; color: #E2E8F0; border: 1px solid #334155; "
                "border-radius: 6px; padding: 8px 10px; font-size: 12px;"
            )
        else:
            hint.setStyleSheet(
                "background: #EFF6FF; color: #1E3A8A; border: 1px solid #BFDBFE; "
                "border-radius: 6px; padding: 8px 10px; font-size: 12px;"
            )
        lay.addWidget(hint)

        # Row 1: Whole-column paste-replace toolbar
        col_bar = QHBoxLayout()
        col_bar.setSpacing(6)

        lbl_paste = QLabel("<b>📋 整列粘贴替换：</b>")
        lbl_paste.setStyleSheet("font-size: 12px;")
        col_bar.addWidget(lbl_paste)

        self.btn_paste_col_srt = self._mk_btn("✂️ 段落/断行文案", "#0284C7", "#0369A1")
        self.btn_paste_col_srt.setToolTip("读取剪贴板整列内容，从第 1 行起按行替换所有任务的「段落/断行文案 (SRT)」")
        self.btn_paste_col_srt.clicked.connect(lambda: self.paste_replace_column(COL_SRT_LINES))
        col_bar.addWidget(self.btn_paste_col_srt)

        self.btn_paste_col_title = self._mk_btn("🎨 标题与备注", "#D97706", "#B45309")
        self.btn_paste_col_title.setToolTip("读取剪贴板整列内容，从第 1 行起按行替换所有任务的「标题与备注」")
        self.btn_paste_col_title.clicked.connect(lambda: self.paste_replace_column(COL_TITLE_BRIEF))
        col_bar.addWidget(self.btn_paste_col_title)

        self.btn_paste_col_phone = self._mk_btn("📞 电话卡片名称", "#7C3AED", "#6D28D9")
        self.btn_paste_col_phone.setToolTip("读取剪贴板整列内容，从第 1 行起按行替换所有任务的「电话卡片名称」")
        self.btn_paste_col_phone.clicked.connect(lambda: self.paste_replace_column(COL_PHONE_CARD))
        col_bar.addWidget(self.btn_paste_col_phone)

        self.btn_paste_col_zh = self._mk_btn("🇨🇳 中文文案", "#0F766E", "#115E59")
        self.btn_paste_col_zh.setToolTip("读取剪贴板整列内容，从第 1 行起按行替换所有任务的「中文文案」")
        self.btn_paste_col_zh.clicked.connect(lambda: self.paste_replace_column(COL_CHINESE))
        col_bar.addWidget(self.btn_paste_col_zh)

        col_bar.addStretch(1)

        self.chk_only_checked = QCheckBox("仅显示左侧已勾选任务")
        # 若左侧勾选了部分任务（非全选且非空选），默认先聚焦展示已勾选任务，仍可随时取消勾选查看全部
        checked_cnt = sum(1 for e in self._all_entries if e.get("checked"))
        default_only_checked = 0 < checked_cnt < len(self._all_entries)
        self.chk_only_checked.setChecked(default_only_checked)
        self.chk_only_checked.toggled.connect(self._on_filter_toggled)
        col_bar.addWidget(self.chk_only_checked)
        lay.addLayout(col_bar)

        # Row 2: Cell/column utility actions
        util_bar = QHBoxLayout()
        util_bar.setSpacing(6)

        self.btn_zoom_cell = self._mk_btn("📝 放大编辑当前格", "#2563EB", "#1D4ED8")
        self.btn_zoom_cell.setToolTip("在更大的多行编辑窗中查看并修改当前选中的单元格内容")
        self.btn_zoom_cell.clicked.connect(self.open_zoom_editor_for_current_cell)
        util_bar.addWidget(self.btn_zoom_cell)

        self.btn_copy_col = self._mk_btn("📤 复制当前列", "#475569", "#334155")
        self.btn_copy_col.setToolTip("将当前光标所在整列以表格格式复制到剪贴板，可直接粘贴回 Excel / Google Sheets")
        self.btn_copy_col.clicked.connect(self.copy_current_column)
        util_bar.addWidget(self.btn_copy_col)

        self.btn_clear_selected = self._mk_btn("🧹 清空选中格", "#64748B", "#475569")
        self.btn_clear_selected.setToolTip("清空表格中当前选中的所有可编辑单元格")
        self.btn_clear_selected.clicked.connect(self.clear_selected_cells)
        util_bar.addWidget(self.btn_clear_selected)

        self.btn_undo = self._mk_btn("↩️ 撤销", "#B45309", "#92400E")
        self.btn_undo.setEnabled(False)
        self.btn_undo.setToolTip("撤销上一次整列粘贴替换或批量清空操作")
        self.btn_undo.clicked.connect(self.undo_last_action)
        util_bar.addWidget(self.btn_undo)

        util_bar.addStretch(1)

        self.lbl_action_feedback = QLabel("")
        self.lbl_action_feedback.setStyleSheet("font-size: 12px; color: #059669; font-weight: bold;")
        util_bar.addWidget(self.lbl_action_feedback)
        lay.addLayout(util_bar)

        # Main table
        self.table = QTableWidget()
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels([
            "任务名称",
            "✂️ 段落/断行文案 (SRT)",
            "🎨 标题与备注",
            "📞 电话卡片名称",
            "🇨🇳 中文文案",
        ])
        self.table.setItemDelegate(_MultiLineCellDelegate(self.table))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.table.setWordWrap(True)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(60)
        self.table.verticalHeader().setMinimumSectionSize(38)

        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(COL_SRT_LINES, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(COL_TITLE_BRIEF, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(COL_CHINESE, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(COL_PROJECT, 210)
        self.table.setColumnWidth(COL_PHONE_CARD, 145)
        hh.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        hh.customContextMenuRequested.connect(self._show_header_context_menu)

        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_cell_context_menu)
        self.table.itemChanged.connect(self._on_item_changed)

        # Shortcuts on table: Ctrl+V smart paste, Ctrl+C copy, Delete clear
        self._sc_paste = QShortcut(QKeySequence.StandardKey.Paste, self.table)
        self._sc_paste.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._sc_paste.activated.connect(self.smart_paste_at_selection)

        self._sc_copy = QShortcut(QKeySequence.StandardKey.Copy, self.table)
        self._sc_copy.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._sc_copy.activated.connect(self.copy_selected_cells)

        lay.addWidget(self.table, 1)

        # Bottom footer
        foot = QHBoxLayout()
        self.lbl_summary = QLabel("")
        self.lbl_summary.setStyleSheet("font-size: 12px;")
        foot.addWidget(self.lbl_summary, 1)

        btn_cancel = self._mk_btn("取消", "#64748B", "#475569")
        btn_cancel.clicked.connect(self.reject)
        foot.addWidget(btn_cancel)

        self.btn_save = self._mk_btn("💾 保存全部修改", "#10B981", "#059669")
        self.btn_save.clicked.connect(self.save_changes)
        foot.addWidget(self.btn_save)
        lay.addLayout(foot)

    def _sync_visible_entries(self):
        if self.chk_only_checked.isChecked():
            self._visible_entries = [e for e in self._all_entries if e.get("checked")]
        else:
            self._visible_entries = list(self._all_entries)

    def _on_filter_toggled(self, _checked: bool):
        self._populate_table()

    def _modified_cell_brush(self) -> QBrush:
        if self._is_dark_theme():
            return QBrush(QColor("#1E3A5F"))
        return QBrush(QColor("#FEF3C7"))

    def _build_cell_tooltip(self, entry: dict, col: int, val: str) -> str:
        if col == COL_TITLE_BRIEF:
            spoken = extract_title_spoken_text(val) if val else ""
            card_p = entry.get("title_card_path") or ""
            lines = [val] if val else ["（空）"]
            if spoken:
                lines.append(f"\n🎯 自动识别标题正文：{spoken}")
            if card_p:
                lines.append(f"🖼️ 已关联标题卡：{Path(card_p).name}")
            return "\n".join(lines)
        if col == COL_PHONE_CARD:
            card_p = entry.get("phone_card_path") or ""
            if val and card_p:
                return f"{val}\n📞 当前匹配文件：{Path(card_p).name}"
            return val or "（空，双击输入或整列粘贴电话卡片预设名称）"
        return val or "（空，双击直接编辑）"

    def _populate_table(self):
        self._sync_visible_entries()
        self._suppress_item_changed = True
        try:
            self.table.setRowCount(len(self._visible_entries))
            cur_select_row = -1
            for r, entry in enumerate(self._visible_entries):
                # Col 0: Read-only project label
                proj_item = QTableWidgetItem(entry["label"])
                proj_item.setFlags(proj_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                proj_item.setToolTip(f"{entry['label']}\n路径：{entry['path']}")
                self.table.setItem(r, COL_PROJECT, proj_item)
                if entry.get("is_current"):
                    cur_select_row = r

                for col, field, _lbl, _ml in EDITABLE_COLUMNS:
                    val = entry["curr"].get(field, "")
                    it = QTableWidgetItem(val)
                    it.setToolTip(self._build_cell_tooltip(entry, col, val))
                    if val != entry["orig"].get(field, ""):
                        it.setBackground(self._modified_cell_brush())
                    self.table.setItem(r, col, it)

            if cur_select_row >= 0 and self.table.rowCount() > cur_select_row:
                self.table.setCurrentCell(cur_select_row, COL_TITLE_BRIEF)
            elif self.table.rowCount() > 0:
                self.table.setCurrentCell(0, COL_TITLE_BRIEF)
        finally:
            self._suppress_item_changed = False
        self._update_summary()

    def _push_undo_snapshot(self):
        snap = [dict(e["curr"]) for e in self._all_entries]
        self._undo_stack.append(snap)
        if len(self._undo_stack) > 25:
            self._undo_stack.pop(0)
        self.btn_undo.setEnabled(True)

    def undo_last_action(self):
        if not self._undo_stack:
            return
        snap = self._undo_stack.pop()
        if len(snap) == len(self._all_entries):
            for entry, vals in zip(self._all_entries, snap):
                entry["curr"] = dict(vals)
        self.btn_undo.setEnabled(bool(self._undo_stack))
        self._populate_table()
        self.lbl_action_feedback.setText("↩️ 已撤销上一步修改")

    def _on_item_changed(self, item: QTableWidgetItem):
        if self._suppress_item_changed or item is None:
            return
        row = item.row()
        col = item.column()
        meta = COL_META_BY_IDX.get(col)
        if not meta or not (0 <= row < len(self._visible_entries)):
            return
        field = meta[0]
        entry = self._visible_entries[row]
        new_val = item.text().strip()
        if entry["curr"].get(field, "") != new_val:
            self._push_undo_snapshot()
            entry["curr"][field] = new_val
        self._suppress_item_changed = True
        try:
            item.setToolTip(self._build_cell_tooltip(entry, col, new_val))
            if new_val != entry["orig"].get(field, ""):
                item.setBackground(self._modified_cell_brush())
            else:
                item.setData(Qt.ItemDataRole.BackgroundRole, None)
        finally:
            self._suppress_item_changed = False
        self._update_summary()

    def _count_modified_projects(self) -> tuple[int, int]:
        proj_cnt = 0
        cell_cnt = 0
        for e in self._all_entries:
            changed_fields = sum(
                1 for _, f, _, _ in EDITABLE_COLUMNS if e["curr"].get(f, "") != e["orig"].get(f, "")
            )
            if changed_fields > 0:
                proj_cnt += 1
                cell_cnt += changed_fields
        return proj_cnt, cell_cnt

    def _update_summary(self):
        total = len(self._all_entries)
        shown = len(self._visible_entries)
        mod_projs, mod_cells = self._count_modified_projects()
        scope = f"显示 {shown}/{total} 个任务" if shown != total else f"共 {total} 个任务"
        if mod_projs > 0:
            self.lbl_summary.setText(f"📊 {scope} ｜ 已修改 <b>{mod_projs}</b> 个任务（共 {mod_cells} 处，黄色高亮；点击「💾 保存全部修改」生效）")
        else:
            self.lbl_summary.setText(f"📊 {scope} ｜ 暂无未保存修改")

    def _read_clipboard_raw(self) -> tuple[str, str]:
        cb = QGuiApplication.clipboard()
        if cb is None:
            return "", ""
        mime = cb.mimeData()
        html = mime.html() if (mime and mime.hasHtml()) else ""
        text = mime.text() if (mime and mime.hasText()) else (cb.text() or "")
        return html, text

    def _apply_cell_value(self, row: int, col: int, value: str):
        if not (0 <= row < len(self._visible_entries)):
            return
        meta = COL_META_BY_IDX.get(col)
        if not meta:
            return
        field = meta[0]
        entry = self._visible_entries[row]
        clean_val = str(value or "").strip()
        entry["curr"][field] = clean_val
        it = self.table.item(row, col)
        if it is None:
            it = QTableWidgetItem(clean_val)
            self.table.setItem(row, col, it)
        else:
            it.setText(clean_val)
        it.setToolTip(self._build_cell_tooltip(entry, col, clean_val))
        if clean_val != entry["orig"].get(field, ""):
            it.setBackground(self._modified_cell_brush())
        else:
            it.setData(Qt.ItemDataRole.BackgroundRole, None)

    def paste_replace_column(self, col: int, start_row: int = 0):
        """Replaces an entire column (from `start_row`, default row 0) using clipboard column values."""
        meta = COL_META_BY_IDX.get(col)
        if not meta:
            return
        _field, col_label, _ml = meta
        row_count = len(self._visible_entries)
        if row_count == 0:
            QMessageBox.information(self, "提示", "当前列表没有可编辑的任务。")
            return

        html, text = self._read_clipboard_raw()
        values = parse_clipboard_column_values(html_text=html, plain_text=text)
        if not values:
            QMessageBox.warning(self, "剪贴板为空", f"未从剪贴板读取到可替换的内容，请先在表格中复制「{col_label}」整列后再试。")
            return

        self._push_undo_snapshot()
        applied = 0
        self._suppress_item_changed = True
        try:
            for offset, val in enumerate(values):
                r = start_row + offset
                if r >= row_count:
                    break
                self._apply_cell_value(r, col, val)
                applied += 1
        finally:
            self._suppress_item_changed = False

        self._update_summary()
        extra = ""
        if len(values) > applied:
            extra = f"（剪贴板共 {len(values)} 行，已截断适配当前 {row_count} 个任务）"
        elif len(values) < (row_count - start_row):
            extra = f"（剪贴板共 {len(values)} 行，其余行保持原样）"
        self.lbl_action_feedback.setText(f"✅ 已替换「{col_label}」共 {applied} 行{extra}")

    def smart_paste_at_selection(self):
        """
        Smart Ctrl+V inside the table:
        - If clipboard has a structured spreadsheet grid (>1 row or >1 col): pastes starting from top-left selected cell.
        - If multiple cells in one column are selected & clipboard has plain lines: replaces selected rows cleanly.
        - If a single cell is selected & clipboard is 1 cell (including multi-line paragraphs): replaces that single cell!
        """
        if not self._visible_entries:
            return
        # If an in-cell editor widget currently has focus, let the editor handle standard Ctrl+V natively!
        fw = QGuiApplication.focusWidget()
        if isinstance(fw, (QPlainTextEdit, QLineEdit)) and fw is not self.table:
            fw.paste()
            return

        cur_row = self.table.currentRow()
        cur_col = self.table.currentColumn()
        if cur_row < 0:
            cur_row = 0
        if cur_col not in COL_META_BY_IDX:
            QMessageBox.information(self, "提示", "请先点击选中右侧可编辑列（段落文案 / 标题与备注 / 电话卡片 / 中文文案）中的单元格，或直接点击上方「整列粘贴替换」按钮。")
            return

        html, text = self._read_clipboard_raw()
        grid, from_table = parse_clipboard_grid(html_text=html, plain_text=text)
        if not grid:
            return

        selected_indexes = [idx for idx in self.table.selectedIndexes() if idx.column() in COL_META_BY_IDX]
        selected_rows_in_col = sorted({idx.row() for idx in selected_indexes if idx.column() == cur_col})

        self._push_undo_snapshot()
        self._suppress_item_changed = True
        applied = 0
        try:
            # Case 1: Structured spreadsheet multi-row or multi-col paste
            if from_table and (len(grid) > 1 or (grid and len(grid[0]) > 1)):
                start_r = min(idx.row() for idx in selected_indexes) if selected_indexes else cur_row
                start_c = min(idx.column() for idx in selected_indexes) if selected_indexes else cur_col
                for r_off, row_vals in enumerate(grid):
                    r = start_r + r_off
                    if r >= len(self._visible_entries):
                        break
                    for c_off, val in enumerate(row_vals):
                        c = start_c + c_off
                        if c in COL_META_BY_IDX:
                            self._apply_cell_value(r, c, val)
                            applied += 1
            # Case 2: Multiple rows explicitly selected in one column with plain-text lines
            elif not from_table and len(selected_rows_in_col) > 1:
                vals = parse_clipboard_column_values(html_text=html, plain_text=text)
                if len(vals) == 1:
                    # Fill all selected cells with that single copied value
                    for r in selected_rows_in_col:
                        self._apply_cell_value(r, cur_col, vals[0])
                        applied += 1
                else:
                    for r, v in zip(selected_rows_in_col, vals):
                        self._apply_cell_value(r, cur_col, v)
                        applied += 1
            # Case 3: Single cell value (preserves all internal newlines for paragraphs/title remarks!)
            else:
                single_val = grid[0][0] if (grid and grid[0]) else text.strip()
                targets = selected_indexes if selected_indexes else [self.table.model().index(cur_row, cur_col)]
                for idx in targets:
                    if idx.column() in COL_META_BY_IDX:
                        self._apply_cell_value(idx.row(), idx.column(), single_val)
                        applied += 1
        finally:
            self._suppress_item_changed = False

        self._update_summary()
        self.lbl_action_feedback.setText(f"✅ 已粘贴更新 {applied} 个单元格")

    def copy_selected_cells(self):
        """Copies the selected table range as standard TSV (preserving multi-line cell quoting)."""
        fw = QGuiApplication.focusWidget()
        if isinstance(fw, (QPlainTextEdit, QLineEdit)) and fw is not self.table:
            fw.copy()
            return
        indexes = self.table.selectedIndexes()
        if not indexes:
            return
        rows = sorted({idx.row() for idx in indexes})
        cols = sorted({idx.column() for idx in indexes})
        grid = []
        for r in rows:
            row_vals = []
            for c in cols:
                it = self.table.item(r, c)
                row_vals.append(it.text() if it else "")
            grid.append(row_vals)
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(format_grid_to_tsv(grid))
        self.lbl_action_feedback.setText(f"📤 已复制 {len(rows)} 行 × {len(cols)} 列到剪贴板")

    def copy_current_column(self, col: int | None = None):
        """Copies an entire column as TSV ready to paste back into Excel / Google Sheets."""
        target_col = self.table.currentColumn() if col is None else col
        if target_col < 0:
            target_col = COL_TITLE_BRIEF
        if not self._visible_entries:
            return
        grid = []
        for r in range(self.table.rowCount()):
            it = self.table.item(r, target_col)
            grid.append([it.text() if it else ""])
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(format_grid_to_tsv(grid))
        hdr = self.table.horizontalHeaderItem(target_col)
        col_name = hdr.text() if hdr else f"第 {target_col + 1} 列"
        self.lbl_action_feedback.setText(f"📤 已整列复制「{col_name}」（共 {len(grid)} 行）")

    def clear_selected_cells(self):
        indexes = [idx for idx in self.table.selectedIndexes() if idx.column() in COL_META_BY_IDX]
        if not indexes:
            QMessageBox.information(self, "提示", "请先选中要清空的可编辑单元格。")
            return
        self._push_undo_snapshot()
        self._suppress_item_changed = True
        try:
            for idx in indexes:
                self._apply_cell_value(idx.row(), idx.column(), "")
        finally:
            self._suppress_item_changed = False
        self._update_summary()
        self.lbl_action_feedback.setText(f"🧹 已清空 {len(indexes)} 个单元格")

    def open_zoom_editor_for_current_cell(self):
        row = self.table.currentRow()
        col = self.table.currentColumn()
        if not (0 <= row < len(self._visible_entries)) or col not in COL_META_BY_IDX:
            QMessageBox.information(self, "提示", "请先点击选中任意一个可编辑单元格（段落文案 / 标题与备注 / 电话卡片 / 中文文案）。")
            return
        entry = self._visible_entries[row]
        field, label, multiline = COL_META_BY_IDX[col]
        dlg = _ZoomCellEditDialog(
            entry["label"],
            label,
            entry["curr"].get(field, ""),
            multiline=multiline,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            new_val = dlg.get_text()
            if new_val != entry["curr"].get(field, ""):
                self._push_undo_snapshot()
                self._suppress_item_changed = True
                try:
                    self._apply_cell_value(row, col, new_val)
                finally:
                    self._suppress_item_changed = False
                self._update_summary()
                self.lbl_action_feedback.setText(f"✅ 已更新「{entry['label']}」的 {label}")

    def _show_header_context_menu(self, pos):
        col = self.table.horizontalHeader().logicalIndexAt(pos)
        if col not in COL_META_BY_IDX:
            return
        _field, label, _ml = COL_META_BY_IDX[col]
        menu = QMenu(self)
        act_paste_all = menu.addAction(f"📋 从剪贴板整列替换「{label}」")
        act_copy_all = menu.addAction(f"📤 整列复制「{label}」")
        menu.addSeparator()
        act_clear_col = menu.addAction(f"🧹 清空整列「{label}」")
        chosen = menu.exec(self.table.horizontalHeader().mapToGlobal(pos))
        if chosen == act_paste_all:
            self.paste_replace_column(col, start_row=0)
        elif chosen == act_copy_all:
            self.copy_current_column(col)
        elif chosen == act_clear_col:
            self._push_undo_snapshot()
            self._suppress_item_changed = True
            try:
                for r in range(len(self._visible_entries)):
                    self._apply_cell_value(r, col, "")
            finally:
                self._suppress_item_changed = False
            self._update_summary()
            self.lbl_action_feedback.setText(f"🧹 已清空整列「{label}」")

    def _show_cell_context_menu(self, pos):
        idx = self.table.indexAt(pos)
        if not idx.isValid():
            return
        row, col = idx.row(), idx.column()
        if col not in COL_META_BY_IDX:
            return
        self.table.setCurrentCell(row, col)
        _field, label, _ml = COL_META_BY_IDX[col]
        menu = QMenu(self)
        act_zoom = menu.addAction(f"📝 放大编辑此格（{label}）")
        act_paste_cell = menu.addAction("📋 粘贴替换选中格 (Ctrl+V)")
        act_paste_down = menu.addAction(f"⬇️ 从本行起向下粘贴替换「{label}」")
        act_paste_whole = menu.addAction(f"📑 整列从第 1 行替换「{label}」")
        menu.addSeparator()
        act_copy_sel = menu.addAction("📤 复制选中格 (Ctrl+C)")
        act_copy_col = menu.addAction(f"📤 复制整列「{label}」")
        menu.addSeparator()
        act_clear = menu.addAction("🧹 清空选中格")
        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen == act_zoom:
            self.open_zoom_editor_for_current_cell()
        elif chosen == act_paste_cell:
            self.smart_paste_at_selection()
        elif chosen == act_paste_down:
            self.paste_replace_column(col, start_row=row)
        elif chosen == act_paste_whole:
            self.paste_replace_column(col, start_row=0)
        elif chosen == act_copy_sel:
            self.copy_selected_cells()
        elif chosen == act_copy_col:
            self.copy_current_column(col)
        elif chosen == act_clear:
            self.clear_selected_cells()

    def save_changes(self):
        """Persists only modified project entries to disk and syncs any open ProjectDetailWidget."""
        # Flush any active inline cell editor before reading changes
        self.table.clearFocus()
        self.setFocus()

        mod_projs, _mod_cells = self._count_modified_projects()
        if mod_projs == 0:
            self.saved_count = 0
            self.accept()
            return

        phone_cards_dir = str(getattr(self.cm, "reels_phone_cards_dir", "") or "").strip() if self.cm else ""
        ws = self.workspace_page
        open_detail = getattr(ws, "detail_widget", None) if ws else None
        open_path_norm = (
            os.path.normcase(str(open_detail.project_path))
            if (open_detail and getattr(open_detail, "project_path", None) and getattr(open_detail, "project_model", None))
            else ""
        )

        saved = 0
        failed: list[str] = []
        for entry in self._all_entries:
            changed = {
                f for _, f, _, _ in EDITABLE_COLUMNS if entry["curr"].get(f, "") != entry["orig"].get(f, "")
            }
            if not changed:
                continue
            try:
                is_open = bool(open_path_norm and entry["path_norm"] == open_path_norm)
                pm = open_detail.project_model if is_open else ProjectModel(Path(entry["path"]))

                if "custom_srt_text" in changed:
                    pm.custom_srt_text = entry["curr"]["custom_srt_text"]
                if "chinese_text" in changed:
                    pm.chinese_text = entry["curr"]["chinese_text"]
                if "title_brief" in changed:
                    new_tb = entry["curr"]["title_brief"]
                    pm.title_brief = new_tb
                    pm.title_spoken_text = extract_title_spoken_text(new_tb) if new_tb else ""
                if "phone_card_name" in changed:
                    new_pn = entry["curr"]["phone_card_name"]
                    pm.phone_card_name = new_pn
                    if not new_pn:
                        pm.phone_card_path = ""
                    elif phone_cards_dir:
                        resolved = resolve_phone_card_file(new_pn, phone_cards_dir)
                        pm.phone_card_path = str(resolved) if resolved else ""
                    else:
                        pm.phone_card_path = ""

                if pm.save():
                    saved += 1
                    entry["orig"] = dict(entry["curr"])
                else:
                    failed.append(entry["label"])
            except Exception as exc:
                failed.append(f"{entry['label']} ({exc})")

        self.saved_count = saved
        if failed:
            QMessageBox.warning(
                self,
                "部分保存失败",
                f"已成功保存 {saved} 个任务，以下 {len(failed)} 个任务保存失败：\n" + "\n".join(failed[:8]),
            )
        else:
            QMessageBox.information(
                self,
                "保存成功",
                f"已成功保存 {saved} 个任务的扩展信息（段落文案 / 标题与备注 / 电话卡片 / 中文文案）！",
            )
        self.accept()
