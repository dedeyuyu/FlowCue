# -*- coding: utf-8 -*-
"""
🖼️ Story All-Assets Review & Multi-Task Modification Remarks Dialog

- Lists all story projects in `story_root_dir` on the left (highlighting tasks that have remarked assets).
- Displays all deduplicated image assets across each selected project in a visual thumbnail grid.
- Lets users click any asset card to inspect its referenced segments and add a modification remark.
- One-click export & copy of either the current project's asset fix brief OR a consolidated
  multi-task brief covering ALL projects with asset remarks (`AI批量资产修改指令.md`).
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QGuiApplication, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from models.story_edit_notes import (
    export_batch_asset_brief,
    export_project_asset_brief,
    get_asset_note,
    load_project_edit_notes,
    save_project_edit_notes,
    set_asset_note,
)
from models.story_project_model import scan_project_assets, scan_story_root


def _load_thumb(path_str: str, max_w: int = 132, max_h: int = 92) -> QPixmap:
    from services.thumb_cache import load_scaled_pixmap_cached

    return load_scaled_pixmap_cached(path_str, max_w=max_w, max_h=max_h)


class _AssetCard(QFrame):
    """Clickable thumbnail card representing one logical image asset in a story project."""

    clicked = pyqtSignal(str)
    double_clicked = pyqtSignal(str)

    def __init__(self, asset: dict, note_text: str, is_selected: bool, parent=None):
        super().__init__(parent)
        self._asset = asset
        self.asset_key = str(asset.get("key") or "")
        self.primary_path = str(asset.get("primary_path") or "")
        self._last_style_sig: tuple | None = None
        self._last_tip: str = ""
        self.setFixedSize(158, 178)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        self._kind_lbl = QLabel()
        top_row.addWidget(self._kind_lbl)
        top_row.addStretch()
        copies = len(asset.get("paths") or [])
        if copies > 1:
            cnt_lbl = QLabel(f"×{copies}")
            cnt_lbl.setStyleSheet("color: #475569; font-size: 10px; font-weight: bold; border: none;")
            cnt_lbl.setToolTip(f"此图片共在 {copies} 个路径存在副本，修改后会一并列出更新")
            top_row.addWidget(cnt_lbl)
        lay.addLayout(top_row)

        img_lbl = QLabel()
        img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        img_lbl.setFixedSize(142, 92)
        img_lbl.setStyleSheet("background-color: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 4px;")
        pix = _load_thumb(self.primary_path, 136, 88)
        if not pix.isNull():
            img_lbl.setPixmap(pix)
        else:
            img_lbl.setText("无法预览")
        lay.addWidget(img_lbl, alignment=Qt.AlignmentFlag.AlignCenter)

        name_txt = str(asset.get("display_name") or asset.get("name") or self.asset_key)
        name_lbl = QLabel(name_txt)
        name_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name_lbl.setWordWrap(False)
        name_lbl.setStyleSheet("font-size: 11px; font-weight: bold; color: #1E293B; border: none;")
        lay.addWidget(name_lbl)

        seg_idxs = asset.get("segment_indices") or []
        seg_summary = "分镜: " + ",".join(f"#{i:02d}" for i in seg_idxs[:5])
        if len(seg_idxs) > 5:
            seg_summary += f"+{len(seg_idxs) - 5}"
        elif not seg_idxs:
            seg_summary = "项目根级资产"
        seg_lbl = QLabel(seg_summary)
        seg_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        seg_lbl.setStyleSheet("font-size: 10px; color: #64748B; border: none;")
        lay.addWidget(seg_lbl)

        self.update_state(note_text, is_selected)

    def update_state(self, note_text: str, is_selected: bool):
        """原地刷新选中态与备注标签，避免点击或保存时重建缩略图卡片。"""
        note_str = str(note_text or "").strip()
        has_note = bool(note_str)
        sig = (bool(is_selected), has_note)
        if self._last_style_sig != sig:
            self._last_style_sig = sig
            if is_selected and has_note:
                border = "2px solid #2563EB"
                bg = "#FFFBEB"
            elif is_selected:
                border = "2px solid #2563EB"
                bg = "#EFF6FF"
            elif has_note:
                border = "2px solid #D97706"
                bg = "#FFFBEB"
            else:
                border = "1px solid #CBD5E1"
                bg = "#FFFFFF"

            self.setStyleSheet(
                f"_AssetCard {{ background-color: {bg}; border: {border}; border-radius: 6px; }}"
            )
            self._kind_lbl.setText("📝 待改" if has_note else self._asset.get("source_kind", "资产"))
            self._kind_lbl.setStyleSheet(
                f"background-color: {'#D97706' if has_note else '#64748B'}; "
                "color: white; font-size: 10px; font-weight: bold; border-radius: 3px; padding: 1px 5px; border: none;"
            )

        name_txt = str(self._asset.get("display_name") or self._asset.get("name") or self.asset_key)
        tip_lines = [name_txt, f"主路径: {self.primary_path}"]
        if self._asset.get("segments"):
            tip_lines.append("引用分镜: " + ", ".join(self._asset["segments"]))
        if has_note:
            tip_lines.append(f"修改备注: {note_str}")
        tip = "\n".join(tip_lines)
        if self._last_tip != tip:
            self._last_tip = tip
            self.setToolTip(tip)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.asset_key)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.primary_path:
            self.double_clicked.emit(self.primary_path)
        super().mouseDoubleClickEvent(event)


class StoryAssetReviewDialog(QDialog):
    """Dedicated popup window for reviewing all story image assets and batch-exporting remarks."""

    about_to_save_asset_notes = pyqtSignal()
    asset_notes_changed = pyqtSignal()

    def __init__(
        self,
        story_root_dir: str | Path,
        current_project_dir: str = "",
        parent=None,
        *,
        initial_projects: list[dict] | None = None,
    ):
        super().__init__(parent)
        self.story_root_dir = Path(story_root_dir)
        self._preferred_proj_dir = str(Path(current_project_dir).resolve()) if current_project_dir else ""
        self._initial_projects: list[dict] | None = list(initial_projects) if initial_projects is not None else None

        self._records: list[dict] = []  # [{"proj": dict, "assets": list[dict] | None, "notes": dict}]
        self._filtered_records: list[dict] = []
        self._current_rec: dict | None = None
        self._current_asset_key: str = ""
        self._dirty_note: bool = False
        self._suppress_note_signal: bool = False
        self._cards_by_key: dict[str, _AssetCard] = {}

        self.setWindowTitle("🖼️ 故事全部资产查看与批量修改备注")
        self.resize(1060, 700)
        self.setMinimumSize(740, 480)

        self._init_ui()
        self.reload_all(preferred_dir=self._preferred_proj_dir)

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # Top header bar
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.lbl_summary = QLabel("正在扫描故事资产...")
        self.lbl_summary.setStyleSheet("font-size: 13px; font-weight: bold; color: #1E293B;")
        hdr.addWidget(self.lbl_summary, stretch=1)

        self.chk_only_remarked_projects = QCheckBox("仅看有备注任务")
        self.chk_only_remarked_projects.toggled.connect(self._apply_filters_and_populate_projects)
        hdr.addWidget(self.chk_only_remarked_projects)

        self.chk_only_remarked_assets = QCheckBox("仅看有备注图片")
        self.chk_only_remarked_assets.toggled.connect(lambda _: self._rebuild_assets_grid())
        hdr.addWidget(self.chk_only_remarked_assets)

        self.btn_refresh = QPushButton("🔄 刷新扫描")
        self.btn_refresh.setStyleSheet(
            "padding: 5px 10px; background-color: #059669; color: white; border-radius: 4px; font-weight: bold;"
        )
        self.btn_refresh.clicked.connect(lambda: self.reload_all())
        hdr.addWidget(self.btn_refresh)
        root.addLayout(hdr)

        # Main horizontal splitter
        hsplit = QSplitter(Qt.Orientation.Horizontal)

        # Left pane: Story projects list
        left_w = QWidget()
        left_w.setMinimumWidth(220)
        ll = QVBoxLayout(left_w)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(4)
        ll.addWidget(QLabel("📁 故事任务列表（点击切换）："))
        self.list_projects = QListWidget()
        self.list_projects.currentRowChanged.connect(self._on_project_row_changed)
        ll.addWidget(self.list_projects, stretch=1)
        hsplit.addWidget(left_w)

        # Right pane: vertical splitter (Asset gallery grid + Remark editor)
        vsplit = QSplitter(Qt.Orientation.Vertical)

        grid_w = QWidget()
        gl = QVBoxLayout(grid_w)
        gl.setContentsMargins(0, 0, 0, 0)
        gl.setSpacing(4)
        self.lbl_proj_assets_hdr = QLabel("🖼️ 当前任务全部图片资产（单击选中打备注 · 双击看大图）：")
        self.lbl_proj_assets_hdr.setStyleSheet("font-weight: bold; color: #334155;")
        gl.addWidget(self.lbl_proj_assets_hdr)

        self.scroll_assets = QScrollArea()
        self.scroll_assets.setWidgetResizable(True)
        self.assets_container = QWidget()
        self.assets_grid = QGridLayout(self.assets_container)
        self.assets_grid.setContentsMargins(6, 6, 6, 6)
        self.assets_grid.setSpacing(8)
        self.scroll_assets.setWidget(self.assets_container)
        gl.addWidget(self.scroll_assets, stretch=1)
        vsplit.addWidget(grid_w)

        editor_box = QGroupBox("✏️ 选中图片资产修改备注")
        el = QVBoxLayout(editor_box)
        el.setContentsMargins(8, 8, 8, 8)
        el.setSpacing(6)

        info_row = QHBoxLayout()
        self.lbl_asset_info = QLabel("请点击上方任意一张图片资产以添加或修改备注")
        self.lbl_asset_info.setWordWrap(True)
        self.lbl_asset_info.setStyleSheet("font-weight: bold; color: #1E293B; font-size: 12px;")
        info_row.addWidget(self.lbl_asset_info, stretch=1)

        self.btn_open_img = QPushButton("🔍 看大图")
        self.btn_open_img.setStyleSheet("padding: 4px 8px; background-color: #0284C7; color: white; border-radius: 4px; font-weight: bold;")
        self.btn_open_img.clicked.connect(self._on_open_current_asset_image)
        info_row.addWidget(self.btn_open_img)

        self.btn_open_dir = QPushButton("📂 所在文件夹")
        self.btn_open_dir.setStyleSheet("padding: 4px 8px; background-color: #475569; color: white; border-radius: 4px; font-weight: bold;")
        self.btn_open_dir.clicked.connect(self._on_open_current_asset_dir)
        info_row.addWidget(self.btn_open_dir)
        el.addLayout(info_row)

        self.txt_asset_note = QTextEdit()
        self.txt_asset_note.setMinimumHeight(76)
        self.txt_asset_note.setPlaceholderText(
            "在这里写明这张图片需要 AI 修改的具体问题，例如：\n"
            "「主角衣服颜色和第2段不一致，请改成深蓝色西班牙衬衫，保留人物正脸和光影，并替换所有引用该图的分镜副本。」"
        )
        self.txt_asset_note.textChanged.connect(self._on_note_text_changed)
        el.addWidget(self.txt_asset_note, stretch=1)

        note_btn_row = QHBoxLayout()
        note_btn_row.setSpacing(6)
        self.btn_save_note = QPushButton("💾 保存本图备注")
        self.btn_save_note.setStyleSheet(
            "padding: 5px 12px; background-color: #D97706; color: white; border-radius: 4px; font-weight: bold;"
        )
        self.btn_save_note.clicked.connect(self.save_current_asset_note)
        note_btn_row.addWidget(self.btn_save_note)

        self.btn_clear_note = QPushButton("🧹 清除本图备注")
        self.btn_clear_note.setStyleSheet(
            "padding: 5px 10px; background-color: #64748B; color: white; border-radius: 4px; font-weight: bold;"
        )
        self.btn_clear_note.clicked.connect(self.clear_current_asset_note)
        note_btn_row.addWidget(self.btn_clear_note)

        note_btn_row.addStretch()
        self.lbl_save_status = QLabel("")
        self.lbl_save_status.setStyleSheet("color: #065F46; font-weight: bold; font-size: 11px;")
        note_btn_row.addWidget(self.lbl_save_status)
        el.addLayout(note_btn_row)

        vsplit.addWidget(editor_box)
        vsplit.setSizes([380, 190])
        hsplit.addWidget(vsplit)
        hsplit.setSizes([250, 790])
        root.addWidget(hsplit, stretch=1)

        # Bottom copy / export bar
        bot = QHBoxLayout()
        bot.setSpacing(8)
        self.btn_copy_current = QPushButton("📋 复制当前任务资产指令")
        self.btn_copy_current.setStyleSheet(
            "padding: 7px 12px; background-color: #2563EB; color: white; border-radius: 5px; font-weight: bold;"
        )
        self.btn_copy_current.clicked.connect(self.on_copy_current_project_brief)
        bot.addWidget(self.btn_copy_current)

        self.btn_copy_all = QPushButton("📋 一键复制全部任务资产修改指令")
        self.btn_copy_all.setStyleSheet(
            "padding: 7px 14px; background-color: #059669; color: white; border-radius: 5px; font-weight: bold;"
        )
        self.btn_copy_all.clicked.connect(self.on_copy_all_projects_brief)
        bot.addWidget(self.btn_copy_all, stretch=1)

        btn_close = QPushButton("关闭")
        btn_close.setStyleSheet("padding: 7px 16px; border-radius: 5px;")
        btn_close.clicked.connect(self.accept)
        bot.addWidget(btn_close)
        root.addLayout(bot)

    # ═══════════════════════════════════════════════════
    # Data Reload & Project Selection
    # ═══════════════════════════════════════════════════
    def _ensure_record_assets(self, rec: dict | None) -> list[dict]:
        if rec is None:
            return []
        if rec.get("assets") is None:
            proj = rec["proj"]
            rec["assets"] = scan_project_assets(proj["dir"], segments=proj.get("segments"))
        return rec["assets"]

    def reload_all(self, preferred_dir: str = ""):
        self._flush_dirty_note()
        cur_dir = preferred_dir or (self._current_rec["proj"]["dir"] if self._current_rec else "")

        if self._initial_projects is not None:
            projects = list(self._initial_projects)
            self._initial_projects = None
        else:
            projects = scan_story_root(self.story_root_dir) if self.story_root_dir.is_dir() else []
        eager_assets = len(projects) <= 3
        self._records = []
        for proj in projects:
            assets = scan_project_assets(proj["dir"], segments=proj.get("segments")) if eager_assets else None
            notes = load_project_edit_notes(proj["dir"], proj.get("name") or "")
            self._records.append({
                "proj": proj,
                "assets": assets,
                "notes": notes,
            })

        self._apply_filters_and_populate_projects(preferred_dir=cur_dir)

    def _apply_filters_and_populate_projects(self, *_args, preferred_dir: str = ""):
        cur_dir = preferred_dir or (self._current_rec["proj"]["dir"] if self._current_rec else "")
        only_remarked = self.chk_only_remarked_projects.isChecked()

        self._filtered_records = [
            rec for rec in self._records
            if (not only_remarked) or len(rec["notes"].get("asset_notes") or {}) > 0
        ]

        self.list_projects.blockSignals(True)
        self.list_projects.clear()
        target_row = 0 if self._filtered_records else -1
        for i, rec in enumerate(self._filtered_records):
            proj = rec["proj"]
            note_cnt = len(rec["notes"].get("asset_notes") or {})
            prefix = "📝" if note_cnt > 0 else "📁"
            badge = f" · {note_cnt}待改" if note_cnt > 0 else ""
            if rec["assets"] is not None:
                cnt_label = f"{len(rec['assets'])}图"
            else:
                cnt_label = f"{proj.get('total_segments', 0)}段"
            item = QListWidgetItem(f"{prefix} {proj['name']}  ({cnt_label}{badge})")
            item.setData(Qt.ItemDataRole.UserRole, proj["dir"])
            if note_cnt > 0:
                item.setBackground(QColor("#FFFBEB"))
                item.setForeground(QColor("#B45309"))
            self.list_projects.addItem(item)
            if cur_dir:
                try:
                    if Path(proj["dir"]).resolve() == Path(cur_dir).resolve():
                        target_row = i
                except OSError:
                    if proj["dir"] == cur_dir:
                        target_row = i
        self.list_projects.blockSignals(False)

        self._refresh_global_summary_labels()
        if target_row >= 0:
            self.list_projects.setCurrentRow(target_row)
            self._select_record(self._filtered_records[target_row])
        else:
            self._select_record(None)

    def _refresh_global_summary_labels(self):
        total_proj = len(self._records)
        remarked_proj = sum(1 for r in self._records if len(r["notes"].get("asset_notes") or {}) > 0)
        remarked_assets = sum(len(r["notes"].get("asset_notes") or {}) for r in self._records)
        self.lbl_summary.setText(
            f"📂 共 {total_proj} 个故事任务 · 已标注 {remarked_proj} 个任务 / 共 {remarked_assets} 张待改资产"
        )
        self.btn_copy_all.setText(
            f"📋 一键复制全部任务资产修改指令 ({remarked_proj}任务 · {remarked_assets}图)"
        )

    def _on_project_row_changed(self, row: int):
        self._flush_dirty_note()
        if 0 <= row < len(self._filtered_records):
            self._select_record(self._filtered_records[row])
        else:
            self._select_record(None)

    def select_project_by_dir(self, proj_dir: str | Path) -> bool:
        target = str(Path(proj_dir).resolve())
        for i, rec in enumerate(self._filtered_records):
            try:
                if str(Path(rec["proj"]["dir"]).resolve()) == target:
                    self.list_projects.setCurrentRow(i)
                    return True
            except OSError:
                pass
        return False

    def _select_record(self, rec: dict | None):
        self._current_rec = rec
        self._current_asset_key = ""
        self._dirty_note = False
        if not rec:
            self.lbl_proj_assets_hdr.setText("当前无可显示的任务")
            self._clear_assets_grid()
            self._load_selected_asset_editor(None)
            return

        proj = rec["proj"]
        assets = self._ensure_record_assets(rec)
        self._update_current_project_list_item()
        self.lbl_proj_assets_hdr.setText(
            f"🖼️ {proj['name']} — 共扫描到 {len(assets)} 张独立资产（单击选中编辑备注 · 双击打开原图）"
        )
        if assets:
            self._current_asset_key = assets[0]["key"]
        self._rebuild_assets_grid()
        self._load_selected_asset_editor(self._find_current_asset())

    def _find_current_asset(self) -> dict | None:
        if not self._current_rec or not self._current_asset_key:
            return None
        for a in self._ensure_record_assets(self._current_rec):
            if a["key"] == self._current_asset_key:
                return a
        return None

    def _clear_assets_grid(self):
        self._cards_by_key.clear()
        while self.assets_grid.count() > 0:
            it = self.assets_grid.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

    def _rebuild_assets_grid(self):
        self.assets_container.setUpdatesEnabled(False)
        try:
            self._clear_assets_grid()
            if not self._current_rec:
                return
            assets = self._current_rec["assets"]
            notes = self._current_rec["notes"]
            only_remarked = self.chk_only_remarked_assets.isChecked()

            visible_assets = [
                a for a in assets
                if (not only_remarked) or bool(get_asset_note(notes, a["key"]).strip())
            ]
            if not visible_assets:
                msg = "该项目下没有带备注的资产图片" if only_remarked else "该故事任务目录下未扫描到任何图片资产"
                lbl = QLabel(msg)
                lbl.setStyleSheet("color: #64748B; padding: 18px;")
                self.assets_grid.addWidget(lbl, 0, 0)
                return

            cols = 4
            for idx, asset in enumerate(visible_assets):
                note_txt = get_asset_note(notes, asset["key"])
                card = _AssetCard(asset, note_txt, asset["key"] == self._current_asset_key)
                card.clicked.connect(self.select_asset_by_key)
                card.double_clicked.connect(lambda p: QDesktopServices.openUrl(QUrl.fromLocalFile(p)))
                self.assets_grid.addWidget(card, idx // cols, idx % cols)
                self._cards_by_key[asset["key"]] = card
        finally:
            self.assets_container.setUpdatesEnabled(True)

    def select_asset_by_key(self, asset_key: str):
        new_key = str(asset_key or "")
        if new_key == self._current_asset_key:
            return
        prev_key = self._current_asset_key
        self._flush_dirty_note()
        self._current_asset_key = new_key
        notes = self._current_rec["notes"] if self._current_rec else {}
        prev_card = self._cards_by_key.get(prev_key)
        if prev_card is not None:
            prev_card.update_state(get_asset_note(notes, prev_key), False)
        new_card = self._cards_by_key.get(new_key)
        if new_card is not None:
            new_card.update_state(get_asset_note(notes, new_key), True)
        self._load_selected_asset_editor(self._find_current_asset())

    def _load_selected_asset_editor(self, asset: dict | None):
        self._suppress_note_signal = True
        self.lbl_save_status.clear()
        if not asset or not self._current_rec:
            self.lbl_asset_info.setText("未选中图片资产")
            self.txt_asset_note.clear()
            self.txt_asset_note.setEnabled(False)
            self.btn_save_note.setEnabled(False)
            self.btn_clear_note.setEnabled(False)
            self.btn_open_img.setEnabled(False)
            self.btn_open_dir.setEnabled(False)
            self._suppress_note_signal = False
            return

        self.txt_asset_note.setEnabled(True)
        self.btn_save_note.setEnabled(True)
        self.btn_clear_note.setEnabled(True)
        self.btn_open_img.setEnabled(True)
        self.btn_open_dir.setEnabled(True)

        segs = asset.get("segments") or []
        seg_txt = "、".join(segs) if segs else "项目根目录资产"
        paths_cnt = len(asset.get("paths") or [])
        self.lbl_asset_info.setText(
            f"📌 {asset.get('display_name')}   |   引用：{seg_txt}   |   磁盘同步副本：{paths_cnt} 个"
        )
        self.txt_asset_note.setPlainText(get_asset_note(self._current_rec["notes"], asset["key"]))
        self._dirty_note = False
        self._suppress_note_signal = False

    def _on_note_text_changed(self):
        if not self._suppress_note_signal:
            self._dirty_note = True

    def _flush_dirty_note(self):
        if self._dirty_note and self._current_rec and self._current_asset_key:
            self.save_current_asset_note(refresh_list=False)

    def save_current_asset_note(self, *, note_override: str | None = None, refresh_list: bool = True):
        asset = self._find_current_asset()
        if not asset or not self._current_rec:
            return
        text = self.txt_asset_note.toPlainText() if note_override is None else str(note_override)
        if note_override is not None:
            self._suppress_note_signal = True
            self.txt_asset_note.setPlainText(text)
            self._suppress_note_signal = False

        notes = self._current_rec["notes"]
        set_asset_note(notes, asset["key"], text, asset_meta=asset)
        self.about_to_save_asset_notes.emit()
        save_project_edit_notes(self._current_rec["proj"]["dir"], notes)
        self._dirty_note = False

        self.lbl_save_status.setText("✅ 已保存" if text.strip() else "✅ 已清除")
        self._refresh_global_summary_labels()
        card = self._cards_by_key.get(asset["key"])
        if self.chk_only_remarked_assets.isChecked() and (not text.strip() or card is None):
            self._rebuild_assets_grid()
        elif card is not None:
            card.update_state(text, asset["key"] == self._current_asset_key)
        else:
            self._rebuild_assets_grid()
        if refresh_list:
            self._update_current_project_list_item()
        self.asset_notes_changed.emit()

    def clear_current_asset_note(self):
        self.save_current_asset_note(note_override="", refresh_list=True)

    def _update_current_project_list_item(self):
        if not self._current_rec:
            return
        cur_dir = self._current_rec["proj"]["dir"]
        assets = self._current_rec["assets"]
        cnt_label = f"{len(assets)}图" if assets is not None else f"{self._current_rec['proj'].get('total_segments', 0)}段"
        note_cnt = len(self._current_rec["notes"].get("asset_notes") or {})
        prefix = "📝" if note_cnt > 0 else "📁"
        badge = f" · {note_cnt}待改" if note_cnt > 0 else ""
        for i in range(self.list_projects.count()):
            it = self.list_projects.item(i)
            if it and it.data(Qt.ItemDataRole.UserRole) == cur_dir:
                it.setText(f"{prefix} {self._current_rec['proj']['name']}  ({cnt_label}{badge})")
                if note_cnt > 0:
                    it.setBackground(QColor("#FFFBEB"))
                    it.setForeground(QColor("#B45309"))
                else:
                    it.setBackground(QColor(0, 0, 0, 0))
                break

    def _on_open_current_asset_image(self):
        asset = self._find_current_asset()
        if asset and asset.get("primary_path"):
            QDesktopServices.openUrl(QUrl.fromLocalFile(asset["primary_path"]))

    def _on_open_current_asset_dir(self):
        asset = self._find_current_asset()
        if asset and asset.get("primary_path"):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(asset["primary_path"]).parent)))

    # ═══════════════════════════════════════════════════
    # Copy & Export Briefs (Single Task & All Tasks)
    # ═══════════════════════════════════════════════════
    def on_copy_current_project_brief(self) -> tuple[Path | None, str | None]:
        self._flush_dirty_note()
        if not self._current_rec:
            QMessageBox.information(self, "提示", "请先选择一个故事任务。")
            return None, None
        proj = self._current_rec["proj"]
        notes = self._current_rec["notes"]
        out_path, md = export_project_asset_brief(proj, proj["dir"], notes)
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(md)
        cnt = len(notes.get("asset_notes") or {})
        self.lbl_save_status.setText(f"✅ 已复制当前任务 {cnt} 张资产修改指令 ({out_path.name})")
        return out_path, md

    def on_copy_all_projects_brief(self) -> tuple[Path | None, str | None]:
        self._flush_dirty_note()
        pairs = [(rec["proj"], rec["notes"]) for rec in self._records]
        out_path, md = export_batch_asset_brief(self.story_root_dir, pairs)
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(md)
        remarked_proj = sum(1 for r in self._records if len(r["notes"].get("asset_notes") or {}) > 0)
        remarked_assets = sum(len(r["notes"].get("asset_notes") or {}) for r in self._records)
        if remarked_assets == 0:
            self.lbl_save_status.setText("ℹ️ 当前尚无任何资产修改备注，已生成空模板。")
        else:
            self.lbl_save_status.setText(
                f"✅ 已一键复制全部 {remarked_proj} 个任务共 {remarked_assets} 张资产修改指令！"
            )
        return out_path, md

    def closeEvent(self, event):
        self._flush_dirty_note()
        super().closeEvent(event)
