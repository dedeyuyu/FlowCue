# -*- coding: utf-8 -*-
"""
🖼️ GPT 生图可视化「按占位看图检查 · 多图对比/轮播 · 备注 · 返修归档 · 复制指令」弹窗 (v1.6.16)

核心特性：
1. 严格「1 任务 = 1 占位格」：剧情关键帧按 `01`、`02`、`03`…（含补插 `04-加`）严格顺序排布，永不乱序；
2. 缺图一目了然：尚未生成或删除图片后，该占位保留为醒目空占位格（`05 · 空缺/缺图`），方便一键重生成或识别串图；
3. 同占位多图对比：
   - 2 张图（如 `05.png` + `05-2.png`）：同格内**左右并排对比**，每张带独立选中与 `✕` 删图按钮；
   - 3 张及以上图：同格内切换为**轮播/滑动预览**（`‹ / ›` + 滚轮切图 + `✕` 删当前 + `⭐` 只留当前图）；
4. 清晰区分「删图留空占位 (Delete)」与「删整个占位/移除任务」，全部安全移入同级 `已删除/` 且支持一键撤销；
5. 点卡间 `＋` 插入新占位自动命名为 `04-加`（不改动其他序号），完整导出至返修指令与 MCP。
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QEvent, QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QDesktopServices, QGuiApplication, QIcon, QKeyEvent, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from models.gpt_image_model import (
    DEFAULT_PROJECT_NAME,
    GPT_STAGE_ASSETS,
    GPT_STAGE_KEYFRAMES,
    GPT_STAGE_LABELS,
    GptImageModel,
    extract_slot_base_stem,
    keyframe_slot_sort_key,
    next_insert_slot_label,
    normalize_gpt_stage,
    variant_file_sort_key,
)
from services.thumb_cache import load_scaled_pixmap_cached


_ZOOM_CACHE_BUCKETS = (160, 240, 340, 480)


def _zoom_bucket_dim(dim: int) -> int:
    d = max(1, int(dim or 160))
    for b in _ZOOM_CACHE_BUCKETS:
        if d <= b:
            return b
    return _ZOOM_CACHE_BUCKETS[-1]


def _load_thumb(path_str: str, max_w: int = 160, max_h: int = 115) -> QPixmap:
    if not path_str or not Path(path_str).is_file():
        return QPixmap()
    bw = _zoom_bucket_dim(max_w)
    bh = _zoom_bucket_dim(max_h)
    pm = load_scaled_pixmap_cached(path_str, max_w=bw, max_h=bh)
    if not pm.isNull() and (pm.width() > max_w or pm.height() > max_h):
        pm = pm.scaled(
            max(1, int(max_w)),
            max(1, int(max_h)),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    return pm


def _review_badge_style(
    review_status: str,
    has_note: bool,
    is_reworked_new: bool = False,
    *,
    is_empty: bool = False,
) -> tuple[str, str, str, str]:
    st = str(review_status or "pending")
    if st == "rework" or (has_note and st != "approved"):
        return "🔧 需返修", "#D97706", "2px solid #D97706", "#FFFBEB"
    if is_empty:
        return "⬜ 缺图", "#DC2626", "2px dashed #F59E0B", "#FFF7ED"
    if st == "approved":
        return "✅ 已通过", "#059669", "2px solid #10B981", "#ECFDF5"
    if is_reworked_new:
        return "✨ 返修新图", "#7C3AED", "2px solid #7C3AED", "#F5F3FF"
    return "⬜ 待审", "#64748B", "1px solid #CBD5E1", "#FFFFFF"


class _ImageLightboxDialog(QDialog):
    """高清大图查看、缩放、←/→ 切换、同屏备注、一键移入返修与安全删图（保留占位）灯箱。"""

    changed = pyqtSignal()

    def __init__(self, entries: list[dict], start_index: int, model: GptImageModel, parent=None):
        super().__init__(parent)
        self.entries = list(entries or [])
        self.idx = max(0, min(len(self.entries) - 1, int(start_index or 0))) if self.entries else 0
        self.model = model
        self._zoom: float = 0.0
        self._suppress_note = False
        self._dirty = False
        self._any_changed = False
        self._archived_any = False
        self._deleted_any = False
        self._deleted_undos: list[dict] = []
        self._cached_pix_path = ""
        self._cached_pix = QPixmap()

        self.setWindowTitle("🔍 GPT 生图高清看图检查与返修")
        self.resize(1160, 760)
        self.setMinimumSize(820, 540)

        self._init_ui()
        self._load_entry(self.idx)

    def _init_ui(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        left = QVBoxLayout()
        left.setSpacing(6)

        nav = QHBoxLayout()
        self.btn_prev = QPushButton("⬅️ 上一张")
        self.btn_prev.clicked.connect(lambda: self._step(-1))
        self.btn_next = QPushButton("下一张 ➡️")
        self.btn_next.clicked.connect(lambda: self._step(1))
        self.lbl_pos = QLabel("0 / 0")
        self.lbl_pos.setStyleSheet("font-weight:bold;color:#1E293B;")
        b_zoom_out = QPushButton("➖ 缩小")
        b_zoom_out.clicked.connect(lambda: self._adjust_zoom(0.8))
        b_zoom_fit = QPushButton("⊡ 适应窗口")
        b_zoom_fit.clicked.connect(self._reset_zoom_fit)
        b_zoom_in = QPushButton("➕ 放大")
        b_zoom_in.clicked.connect(lambda: self._adjust_zoom(1.25))
        b_100 = QPushButton("1:1 原图")
        b_100.clicked.connect(self._set_zoom_actual)

        for w in (self.btn_prev, self.lbl_pos, self.btn_next, b_zoom_out, b_zoom_fit, b_zoom_in, b_100):
            nav.addWidget(w)
        nav.addStretch(1)
        left.addLayout(nav)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("background-color:#0F172A; border:1px solid #334155; border-radius:6px;")
        self.lbl_img = QLabel("暂无图片")
        self.lbl_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_img.setStyleSheet("color:#CBD5E1; font-size:14px;")
        self.scroll.setWidget(self.lbl_img)
        self.scroll.viewport().installEventFilter(self)
        left.addWidget(self.scroll, 1)

        root.addLayout(left, 3)

        right = QVBoxLayout()
        right.setSpacing(6)

        self.lbl_title = QLabel("")
        self.lbl_title.setWordWrap(True)
        self.lbl_title.setStyleSheet("font-size:14px;font-weight:bold;color:#0F766E;")
        right.addWidget(self.lbl_title)

        self.lbl_meta = QLabel("")
        self.lbl_meta.setWordWrap(True)
        self.lbl_meta.setStyleSheet("font-size:11px;color:#475569;background:#F8FAFC;padding:6px;border-radius:4px;border:1px solid #E2E8F0;")
        right.addWidget(self.lbl_meta)

        right.addWidget(QLabel("参考图预览："))
        self.ref_scroll = QScrollArea()
        self.ref_scroll.setFixedHeight(86)
        self.ref_scroll.setWidgetResizable(True)
        self.ref_wrap = QWidget()
        self.ref_row = QHBoxLayout(self.ref_wrap)
        self.ref_row.setContentsMargins(4, 4, 4, 4)
        self.ref_row.setSpacing(6)
        self.ref_scroll.setWidget(self.ref_wrap)
        right.addWidget(self.ref_scroll)

        right.addWidget(QLabel("当前描述词 / 提示词："))
        self.txt_prompt = QTextEdit()
        self.txt_prompt.setReadOnly(True)
        self.txt_prompt.setMaximumHeight(120)
        right.addWidget(self.txt_prompt)

        st_row = QHBoxLayout()
        self.btn_approve = QPushButton("✅ 标记通过")
        self.btn_approve.setStyleSheet("background:#059669;color:#fff;font-weight:bold;padding:6px 10px;border-radius:4px;border:none;")
        self.btn_approve.clicked.connect(lambda: self._set_review_status("approved"))
        self.btn_rework_flag = QPushButton("🔧 标记需返修")
        self.btn_rework_flag.setStyleSheet("background:#D97706;color:#fff;font-weight:bold;padding:6px 10px;border-radius:4px;border:none;")
        self.btn_rework_flag.clicked.connect(lambda: self._set_review_status("rework"))
        self.btn_pending_flag = QPushButton("⬜ 待审")
        self.btn_pending_flag.clicked.connect(lambda: self._set_review_status("pending"))
        st_row.addWidget(self.btn_approve)
        st_row.addWidget(self.btn_rework_flag)
        st_row.addWidget(self.btn_pending_flag)
        right.addLayout(st_row)

        right.addWidget(QLabel("✏️ 修改意见 / 返修备注："))
        self.txt_note = QTextEdit()
        self.txt_note.setMinimumHeight(90)
        self.txt_note.setPlaceholderText("填写画面问题，例如：面部偏老、桌上面包多画了两块要只留一块、衣服色调改深蓝...")
        self.txt_note.textChanged.connect(self._on_note_changed)
        right.addWidget(self.txt_note, 1)

        act_row = QHBoxLayout()
        b_save = QPushButton("💾 保存备注")
        b_save.setStyleSheet("background:#2563EB;color:#fff;font-weight:bold;padding:6px 10px;border-radius:4px;border:none;")
        b_save.clicked.connect(self._save_note)
        b_move = QPushButton("🔄 移入返修并重置")
        b_move.setToolTip("把当前旧图安全移入同级「返修/」目录腾空占位，等待重生成")
        b_move.setStyleSheet("background:#DC2626;color:#fff;font-weight:bold;padding:6px 10px;border-radius:4px;border:none;")
        b_move.clicked.connect(self._archive_rework)
        b_del = QPushButton("🗑️ 删此图·留占位 (Del)")
        b_del.setToolTip("安全移入同级「已删除/」目录（可撤销）；若为该占位最后一张图，占位将保留为空缺待重生成")
        b_del.setStyleSheet("background:#64748B;color:#fff;font-weight:bold;padding:6px 10px;border-radius:4px;border:none;")
        b_del.clicked.connect(self._delete_current_image)
        b_open_dir = QPushButton("📂 文件夹")
        b_open_dir.clicked.connect(self._open_dir)
        act_row.addWidget(b_save)
        act_row.addWidget(b_move)
        act_row.addWidget(b_del)
        act_row.addWidget(b_open_dir)
        right.addLayout(act_row)

        root.addLayout(right, 2)

    def keyPressEvent(self, event: QKeyEvent):
        fw = QApplication.focusWidget()
        in_text_edit = isinstance(fw, (QTextEdit, QLineEdit, QPlainTextEdit)) and not fw.isReadOnly()
        if not in_text_edit:
            if event.key() == Qt.Key.Key_Left:
                self._step(-1)
                return
            if event.key() == Qt.Key.Key_Right:
                self._step(1)
                return
            if event.key() == Qt.Key.Key_Delete:
                self._delete_current_image()
                event.accept()
                return
        super().keyPressEvent(event)

    def _step(self, delta: int):
        if not self.entries:
            return
        self._flush_note()
        nxt = (self.idx + delta) % len(self.entries)
        self._load_entry(nxt)

    def _adjust_zoom(self, factor: float):
        if self._zoom <= 0:
            self._zoom = 1.0
        self._zoom = max(0.15, min(4.0, self._zoom * factor))
        self._render_pixmap()

    def _reset_zoom_fit(self):
        self._zoom = 0.0
        self._render_pixmap()

    def _set_zoom_actual(self):
        self._zoom = 1.0
        self._render_pixmap()

    def _render_pixmap(self):
        if not self.entries:
            self.lbl_img.setText("暂无图片")
            return
        e = self.entries[self.idx]
        img_path = str(e.get("image_path") or "")
        if not img_path or not Path(img_path).is_file():
            self._cached_pix_path = ""
            self._cached_pix = QPixmap()
            self.lbl_img.setPixmap(QPixmap())
            self.lbl_img.setText("⬜ 当前占位空缺（尚未生成或已删图待重生成）")
            return
        if self._cached_pix_path != img_path or self._cached_pix.isNull():
            self._cached_pix = QPixmap(img_path)
            self._cached_pix_path = img_path
        pix = self._cached_pix
        if pix.isNull():
            self.lbl_img.setPixmap(QPixmap())
            self.lbl_img.setText("无法解码图片")
            return
        if self._zoom <= 0:
            vp = self.scroll.viewport().size()
            scaled = pix.scaled(
                max(300, vp.width() - 16),
                max(300, vp.height() - 16),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.lbl_img.setPixmap(scaled)
        else:
            w = max(40, int(pix.width() * self._zoom))
            h = max(40, int(pix.height() * self._zoom))
            scaled = pix.scaled(
                w, h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.lbl_img.setPixmap(scaled)

    def eventFilter(self, obj, event):
        if obj is getattr(self.scroll, "viewport", lambda: None)() and event.type() == QEvent.Type.Wheel:
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                delta = event.angleDelta().y()
                if delta != 0:
                    self._adjust_zoom(1.15 if delta > 0 else (1.0 / 1.15))
                event.accept()
                return True
        return super().eventFilter(obj, event)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta != 0:
                self._adjust_zoom(1.15 if delta > 0 else (1.0 / 1.15))
            event.accept()
            return
        super().wheelEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._zoom <= 0:
            self._render_pixmap()

    def _on_note_changed(self):
        if not self._suppress_note:
            self._dirty = True

    def _flush_note(self):
        if self._dirty:
            self._save_note()

    def _load_entry(self, idx: int):
        self.idx = idx
        self._zoom = 0.0
        self._dirty = False
        if not self.entries:
            return
        e = self.entries[idx]
        self.lbl_pos.setText(f"{idx + 1} / {len(self.entries)}")
        self.btn_prev.setEnabled(len(self.entries) > 1)
        self.btn_next.setEnabled(len(self.entries) > 1)
        self._refresh_header_only(e)
        self.txt_prompt.setPlainText(str(e.get("prompt") or "（磁盘无记录提示词）"))

        while self.ref_row.count():
            it = self.ref_row.takeAt(0)
            if it and it.widget():
                it.widget().deleteLater()
        refs = e.get("ref_images") or []
        if not refs:
            self.ref_row.addWidget(QLabel("无参考图"))
        else:
            for rp in refs[:12]:
                lbl = QLabel()
                lbl.setFixedSize(64, 64)
                lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                lbl.setStyleSheet("border:1px solid #CBD5E1;border-radius:4px;background:#F8FAFC;")
                px = _load_thumb(str(rp), 60, 60)
                if not px.isNull():
                    lbl.setPixmap(px)
                else:
                    lbl.setText(Path(str(rp)).name[:8])
                lbl.setToolTip(str(rp))
                self.ref_row.addWidget(lbl)
        self.ref_row.addStretch(1)

        self._suppress_note = True
        self.txt_note.setPlainText(str(e.get("review_note") or ""))
        self._suppress_note = False
        self._render_pixmap()

    def _refresh_header_only(self, e: dict):
        is_rw_new = bool(e.get("is_reworked_new"))
        is_empty = not bool(str(e.get("image_path") or "").strip())
        st_label, _, _, _ = _review_badge_style(
            e.get("review_status") or "pending",
            bool(e.get("review_note")),
            is_reworked_new=is_rw_new,
            is_empty=is_empty,
        )
        v_tot = int(e.get("variant_total") or 1)
        v_idx = int(e.get("variant_idx") or 0)
        var_tail = f" · 候选 {v_idx + 1}/{v_tot}" if v_tot > 1 else ""
        slot_lbl = str(e.get("slot_label") or e.get("name") or "未命名")
        self.lbl_title.setText(f"占位 {slot_lbl}{var_tail}  [{st_label}]")
        rw_extra = ""
        if is_rw_new:
            arch_cnt = int(e.get("rework_archive_count") or 0)
            last_rw = str(e.get("last_rework_note") or "").strip()
            rw_extra = f"\n✨ 返修后重新生成（同目录 返修/ 已归档旧图 {max(1, arch_cnt)} 张，点击「✅ 标记通过」后消除提醒）"
            if last_rw:
                rw_extra += f"\n📌 上次返修意见: {last_rw}"
        raw_nm = str(e.get("raw_name") or "").strip()
        raw_line = f" | 原备注名: {raw_nm}" if raw_nm and raw_nm != slot_lbl else ""
        self.lbl_meta.setText(
            f"大任务: {e.get('project_name') or DEFAULT_PROJECT_NAME} | "
            f"阶段: {GPT_STAGE_LABELS.get(e.get('stage') or '', e.get('stage') or '')}{raw_line} | "
            f"尺寸: {e.get('size') or '默认'}\n"
            f"文件: {e.get('image_path') or '（空占位待生成）'}{rw_extra}"
        )

    def _save_note(self):
        if not self.entries:
            return
        e = self.entries[self.idx]
        note = self.txt_note.toPlainText().strip()
        if e.get("task_id"):
            upd = self.model.set_task_review(e["task_id"], review_note=note)
            if upd:
                e["review_status"] = upd["review_status"]
                e["review_note"] = upd["review_note"]
        elif e.get("image_path"):
            upd = self.model.set_disk_image_review(
                e["project_name"], e["stage"], e["image_path"], review_note=note
            )
            e["review_status"] = upd["review_status"]
            e["review_note"] = upd["review_note"]
        self._dirty = False
        self._any_changed = True
        self._refresh_header_only(e)
        self.changed.emit()

    def _set_review_status(self, new_st: str):
        if not self.entries:
            return
        e = self.entries[self.idx]
        note = self.txt_note.toPlainText().strip()
        if e.get("task_id"):
            upd = self.model.set_task_review(e["task_id"], review_status=new_st, review_note=note)
            if upd:
                e["review_status"] = upd["review_status"]
                e["review_note"] = upd["review_note"]
        elif e.get("image_path"):
            upd = self.model.set_disk_image_review(
                e["project_name"], e["stage"], e["image_path"], review_status=new_st, review_note=note
            )
            e["review_status"] = upd["review_status"]
            e["review_note"] = upd["review_note"]
        if new_st == "approved":
            e["is_reworked_new"] = False
        self._dirty = False
        self._any_changed = True
        self._refresh_header_only(e)
        self.changed.emit()

    def _archive_rework(self):
        if not self.entries:
            return
        e = self.entries[self.idx]
        self._flush_note()
        if e.get("task_id"):
            res = self.model.rework_task(e["task_id"], clear_review_note=False)
            moved = res.get("archived_files") or []
            e["image_path"] = ""
            e["review_status"] = "pending"
        elif e.get("image_path"):
            res = self.model.rework_disk_image(e["project_name"], e["stage"], e["image_path"], clear_review_note=False)
            moved = [res["archived_file"]] if res.get("archived_file") else []
            e["image_path"] = ""
        else:
            moved = []
        self._any_changed = True
        self._archived_any = True
        self._cached_pix_path = ""
        self._cached_pix = QPixmap()
        self._load_entry(self.idx)
        self.changed.emit()
        QMessageBox.information(
            self,
            "已移入返修目录",
            f"已将 {len(moved)} 个旧图安全归档至同级 `返修/` 目录，原占位已留空待重生成。",
        )

    def _delete_current_image(self):
        if not self.entries:
            return
        e = self.entries[self.idx]
        img_p = str(e.get("image_path") or "").strip()
        if not img_p:
            return
        self._dirty = False
        res = self.model.delete_review_image(
            e.get("project_name") or DEFAULT_PROJECT_NAME,
            e.get("stage") or GPT_STAGE_ASSETS,
            img_p,
            task_id=e.get("task_id") or "",
            name=e.get("slot_label") or e.get("name") or "",
            remove_empty_task=False,
        )
        if res.get("undo_token"):
            self._deleted_undos.append(res["undo_token"])
        self._any_changed = True
        self._deleted_any = True
        self.entries.pop(self.idx)
        self._cached_pix_path = ""
        self._cached_pix = QPixmap()
        self.changed.emit()
        if not self.entries:
            self.accept()
            return
        self.idx = min(self.idx, len(self.entries) - 1)
        self._load_entry(self.idx)

    def _open_dir(self):
        if not self.entries:
            return
        e = self.entries[self.idx]
        p = Path(str(e.get("image_path") or e.get("target_dir") or ""))
        d = p.parent if p.suffix else p
        if d.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def closeEvent(self, event):
        self._flush_note()
        super().closeEvent(event)


class _VariantThumbTile(QFrame):
    """双图模式中左右并排的单个候选子图块（点击选中、双击高清、右上角独立 ✕ 删图）。"""

    clicked = pyqtSignal(int)
    double_clicked = pyqtSignal(int)
    delete_clicked = pyqtSignal(int)

    def __init__(self, idx: int, img_path: str, is_active: bool, tile_w: int, tile_h: int, parent=None):
        super().__init__(parent)
        self.variant_idx = idx
        self.img_path = img_path
        self.setFixedSize(tile_w, tile_h)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)

        img_h = max(48, tile_h - 24)
        self.lbl_img = QLabel()
        self.lbl_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_img.setFixedSize(max(40, tile_w - 6), img_h)
        self.lbl_img.setStyleSheet("background:#F8FAFC;border:none;border-radius:3px;")
        pix = _load_thumb(img_path, max(40, tile_w - 8), max(40, img_h - 4))
        if not pix.isNull():
            self.lbl_img.setPixmap(pix)
        else:
            self.lbl_img.setText("🖼️")
        lay.addWidget(self.lbl_img, alignment=Qt.AlignmentFlag.AlignCenter)

        bar = QHBoxLayout()
        bar.setContentsMargins(2, 0, 2, 0)
        bar.setSpacing(2)
        stem = Path(img_path).stem if img_path else f"#{idx + 1}"
        lbl_tag = QLabel(stem[-8:] if len(stem) > 8 else stem)
        lbl_tag.setStyleSheet("font-size:9px;font-weight:bold;color:#334155;border:none;")
        bar.addWidget(lbl_tag, 1)

        btn_x = QPushButton("✕")
        btn_x.setFixedSize(16, 16)
        btn_x.setToolTip(f"删除这张图 ({Path(img_path).name})，保留另一张")
        btn_x.setStyleSheet(
            "QPushButton { background:#FEE2E2; color:#B91C1C; border:none; border-radius:8px; font-size:9px; font-weight:bold; padding:0; }"
            "QPushButton:hover { background:#DC2626; color:#FFFFFF; }"
        )
        btn_x.clicked.connect(lambda: self.delete_clicked.emit(self.variant_idx))
        bar.addWidget(btn_x)
        lay.addLayout(bar)

        self.set_active(is_active)

    def set_active(self, active: bool):
        border = "2px solid #2563EB" if active else "1px solid #CBD5E1"
        bg = "#EFF6FF" if active else "#FFFFFF"
        self.setStyleSheet(f"_VariantThumbTile {{ background:{bg}; border:{border}; border-radius:4px; }}")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.variant_idx)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.variant_idx)
        super().mouseDoubleClickEvent(event)


class _GptReviewCard(QFrame):
    """
    画廊视图中的单个「任务占位格」卡片：
    - 0 张图：醒目空占位格（标出缺图序号，便于重刷）
    - 1 张图：单图完整预览 + 独立删图按钮
    - 2 张图：同格内左右并排双图对比（各自独立选中/双击放大/✕ 删图）
    - 3+ 张图：同格内轮播/滚轮滑动对比（‹/› 翻页 + ✕ 删当前 + ⭐ 只留当前）
    - 右上角提供独立「🗑 删占位」按钮直接移除该任务占位
    """

    clicked = pyqtSignal(str)
    double_clicked = pyqtSignal(str, int)
    context_menu_requested = pyqtSignal(str, object)
    variant_selected = pyqtSignal(str, int)
    delete_image_requested = pyqtSignal(str, int)
    keep_only_requested = pyqtSignal(str, int)
    delete_slot_requested = pyqtSignal(str)

    def __init__(self, entry: dict, is_selected: bool, card_width: int = 200, parent=None):
        super().__init__(parent)
        self.entry_key = str(entry.get("entry_key") or "")
        self._entry = entry
        self._is_selected = bool(is_selected)
        self._card_width = max(130, min(520, int(card_width or 200)))
        self._last_style_sig: tuple | None = None
        self._image_paths: list[str] = list(entry.get("image_paths") or [])
        self._active_idx: int = self._clamp_idx(int(entry.get("active_image_idx") or 0))
        self._rendered_preview_sig: tuple | None = None
        self._pair_tiles: list[_VariantThumbTile] = []

        img_w, img_h = self._preview_dims(self._card_width)
        self.setFixedSize(self._card_width, img_h + 78)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 5, 6, 5)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(3)
        st = entry.get("stage") or GPT_STAGE_ASSETS
        slot_lbl = str(entry.get("slot_label") or entry.get("name") or "")
        is_orphan = bool(entry.get("is_orphan"))
        slot_no = int(entry.get("slot_no") or 0)
        if is_orphan:
            pill_txt = "❓清单外"
            pill_bg = "#C2410C"
        elif st == GPT_STAGE_KEYFRAMES:
            pill_txt = slot_lbl
            pill_bg = "#2563EB"
        else:
            pill_txt = f"#{slot_no:02d} 资产" if slot_no > 0 else "资产"
            pill_bg = "#0F766E"
        self._st_pill = QLabel(pill_txt)
        self._st_pill.setStyleSheet(
            f"background:{pill_bg};"
            "color:#fff;font-size:10px;font-weight:bold;border-radius:3px;padding:1px 5px;border:none;"
        )
        top.addWidget(self._st_pill)

        self._multi_pill = QLabel("")
        self._multi_pill.setStyleSheet(
            "background:#EA580C;color:#fff;font-size:10px;font-weight:bold;border-radius:3px;padding:1px 4px;border:none;"
        )
        self._multi_pill.setVisible(False)
        top.addWidget(self._multi_pill)
        top.addStretch()

        self._rev_lbl = QLabel("")
        top.addWidget(self._rev_lbl)

        self.btn_del_slot = QPushButton("✕")
        self.btn_del_slot.setFixedSize(18, 18)
        self.btn_del_slot.setToolTip("删除整个占位（移除此任务，旧图移至「已删除/」，可撤销）")
        self.btn_del_slot.setStyleSheet(
            "QPushButton { background:#F1F5F9; color:#64748B; border:none; border-radius:9px; font-weight:bold; font-size:10px; padding:0; }"
            "QPushButton:hover { background:#DC2626; color:#FFFFFF; }"
        )
        self.btn_del_slot.clicked.connect(lambda: self.delete_slot_requested.emit(self.entry_key))
        top.addWidget(self.btn_del_slot)
        lay.addLayout(top)

        self._preview_host = QFrame()
        self._preview_host.setFixedSize(img_w, img_h)
        self._preview_host.setStyleSheet("QFrame { background:#F8FAFC; border:1px solid #E2E8F0; border-radius:4px; }")
        self._preview_lay = QVBoxLayout(self._preview_host)
        self._preview_lay.setContentsMargins(2, 2, 2, 2)
        self._preview_lay.setSpacing(2)
        lay.addWidget(self._preview_host, alignment=Qt.AlignmentFlag.AlignCenter)

        self._name_lbl = QLabel(slot_lbl)
        self._name_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._name_lbl.setStyleSheet("font-size:11px;font-weight:bold;color:#0F172A;border:none;")
        lay.addWidget(self._name_lbl)

        self._sub_lbl = QLabel("")
        self._sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._sub_lbl)

        self._rebuild_preview()
        self.update_state(entry, is_selected=is_selected)

    @staticmethod
    def _preview_dims(card_width: int) -> tuple[int, int]:
        img_w = max(116, card_width - 14)
        img_h = max(96, int(round(img_w * 0.78)))
        return img_w, img_h

    def _clamp_idx(self, idx: int) -> int:
        if not self._image_paths:
            return 0
        return max(0, min(len(self._image_paths) - 1, int(idx or 0)))

    def _clear_preview_layout(self):
        self._pair_tiles.clear()
        while self._preview_lay.count():
            it = self._preview_lay.takeAt(0)
            if it is None:
                continue
            w = it.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
            elif it.layout() is not None:
                sub = it.layout()
                while sub.count():
                    sit = sub.takeAt(0)
                    sw = sit.widget() if sit else None
                    if sw is not None:
                        sw.setParent(None)
                        sw.deleteLater()

    def _rebuild_preview(self):
        img_w, img_h = self._preview_dims(self._card_width)
        self._active_idx = self._clamp_idx(self._active_idx)
        sig = (tuple(self._image_paths), self._active_idx, img_w, img_h, str(self._entry.get("slot_label") or ""))
        if sig == self._rendered_preview_sig:
            return
        self._rendered_preview_sig = sig
        self._preview_host.setFixedSize(img_w, img_h)
        self._clear_preview_layout()

        n = len(self._image_paths)
        slot_lbl = str(self._entry.get("slot_label") or self._entry.get("name") or "")

        if n == 0:
            self._preview_host.setStyleSheet(
                "QFrame { background:#FFF7ED; border:1px dashed #F59E0B; border-radius:4px; }"
            )
            box = QLabel(f"{slot_lbl}\n\n⬜ 空占位 / 缺图\n（待生成或重刷）")
            box.setAlignment(Qt.AlignmentFlag.AlignCenter)
            box.setWordWrap(True)
            box.setStyleSheet("color:#B45309;font-size:11px;font-weight:bold;border:none;background:transparent;")
            self._preview_lay.addWidget(box, 1)
            return

        self._preview_host.setStyleSheet(
            "QFrame { background:#F8FAFC; border:1px solid #E2E8F0; border-radius:4px; }"
        )

        if n == 1:
            fp = self._image_paths[0]
            lbl = QLabel()
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet("border:none;background:transparent;")
            pix = _load_thumb(fp, max(64, img_w - 8), max(64, img_h - 8))
            if not pix.isNull():
                lbl.setPixmap(pix)
            else:
                lbl.setText("无法预览")
            self._preview_lay.addWidget(lbl, 1)
            return

        if n == 2:
            # 双图：同一占位格内左右并排展示
            row_w = QWidget(self._preview_host)
            row = QHBoxLayout(row_w)
            row.setContentsMargins(1, 1, 1, 1)
            row.setSpacing(3)
            half_w = max(52, (img_w - 10) // 2)
            half_h = max(78, img_h - 6)
            for idx, fp in enumerate(self._image_paths):
                tile = _VariantThumbTile(
                    idx,
                    fp,
                    is_active=(idx == self._active_idx),
                    tile_w=half_w,
                    tile_h=half_h,
                    parent=row_w,
                )
                tile.clicked.connect(self._on_pair_tile_clicked)
                tile.double_clicked.connect(self._on_pair_tile_double_clicked)
                tile.delete_clicked.connect(self._on_variant_delete_clicked)
                self._pair_tiles.append(tile)
                row.addWidget(tile)
            self._preview_lay.addWidget(row_w, 1)
            return

        # 3 张及以上：轮播图 / 滑动切换
        fp = self._image_paths[self._active_idx]
        lbl = QLabel()
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet("border:none;background:transparent;")
        main_h = max(56, img_h - 28)
        pix = _load_thumb(fp, max(64, img_w - 8), max(48, main_h - 4))
        if not pix.isNull():
            lbl.setPixmap(pix)
        else:
            lbl.setText("无法预览")
        self._preview_lay.addWidget(lbl, 1)

        ctrl = QWidget(self._preview_host)
        ctrl.setFixedHeight(22)
        c_lay = QHBoxLayout(ctrl)
        c_lay.setContentsMargins(2, 0, 2, 0)
        c_lay.setSpacing(2)

        btn_prev = QPushButton("‹")
        btn_prev.setFixedSize(18, 18)
        btn_prev.setToolTip("查看上一张候选图")
        btn_prev.setStyleSheet(
            "QPushButton { background:#E2E8F0; color:#0F172A; border:none; border-radius:4px; font-weight:bold; padding:0; }"
            "QPushButton:hover { background:#2563EB; color:#FFFFFF; }"
        )
        btn_prev.clicked.connect(lambda: self._cycle_variant(-1))
        c_lay.addWidget(btn_prev)

        lbl_idx = QLabel(f"{self._active_idx + 1}/{n}")
        lbl_idx.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_idx.setStyleSheet("font-size:10px;font-weight:bold;color:#1E40AF;border:none;")
        c_lay.addWidget(lbl_idx, 1)

        btn_next = QPushButton("›")
        btn_next.setFixedSize(18, 18)
        btn_next.setToolTip("查看下一张候选图")
        btn_next.setStyleSheet(
            "QPushButton { background:#E2E8F0; color:#0F172A; border:none; border-radius:4px; font-weight:bold; padding:0; }"
            "QPushButton:hover { background:#2563EB; color:#FFFFFF; }"
        )
        btn_next.clicked.connect(lambda: self._cycle_variant(1))
        c_lay.addWidget(btn_next)

        btn_keep = QPushButton("⭐")
        btn_keep.setFixedSize(18, 18)
        btn_keep.setToolTip(f"只保留当前第 {self._active_idx + 1} 张图，删除同占位其余 {n - 1} 张")
        btn_keep.setStyleSheet(
            "QPushButton { background:#FEF3C7; color:#B45309; border:none; border-radius:4px; font-size:10px; padding:0; }"
            "QPushButton:hover { background:#F59E0B; color:#FFFFFF; }"
        )
        btn_keep.clicked.connect(lambda: self.keep_only_requested.emit(self.entry_key, self._active_idx))
        c_lay.addWidget(btn_keep)

        btn_del_cur = QPushButton("✕")
        btn_del_cur.setFixedSize(18, 18)
        btn_del_cur.setToolTip(f"删除当前第 {self._active_idx + 1} 张图 ({Path(fp).name})")
        btn_del_cur.setStyleSheet(
            "QPushButton { background:#FEE2E2; color:#B91C1C; border:none; border-radius:4px; font-size:9px; font-weight:bold; padding:0; }"
            "QPushButton:hover { background:#DC2626; color:#FFFFFF; }"
        )
        btn_del_cur.clicked.connect(lambda: self.delete_image_requested.emit(self.entry_key, self._active_idx))
        c_lay.addWidget(btn_del_cur)

        self._preview_lay.addWidget(ctrl)

    def _on_pair_tile_clicked(self, idx: int):
        self._active_idx = self._clamp_idx(idx)
        for t in self._pair_tiles:
            t.set_active(t.variant_idx == self._active_idx)
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.variant_selected.emit(self.entry_key, self._active_idx)
        self.clicked.emit(self.entry_key)

    def _on_pair_tile_double_clicked(self, idx: int):
        self._active_idx = self._clamp_idx(idx)
        self.variant_selected.emit(self.entry_key, self._active_idx)
        self.double_clicked.emit(self.entry_key, self._active_idx)

    def _on_variant_delete_clicked(self, idx: int):
        self.delete_image_requested.emit(self.entry_key, self._clamp_idx(idx))

    def _cycle_variant(self, delta: int):
        n = len(self._image_paths)
        if n <= 1:
            return
        self._active_idx = (self._active_idx + delta) % n
        self._rebuild_preview()
        self.variant_selected.emit(self.entry_key, self._active_idx)
        self.clicked.emit(self.entry_key)

    def wheelEvent(self, event):
        # 3+ 张轮播模式下，不按 Ctrl 滚动滚轮可直接在占位格内左右滑动切图
        if len(self._image_paths) >= 3 and not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            dy = event.angleDelta().y()
            dx = event.angleDelta().x()
            delta = dx if dx != 0 else dy
            if delta != 0:
                self._cycle_variant(-1 if delta > 0 else 1)
                event.accept()
                return
        super().wheelEvent(event)

    def resize_card(self, card_width: int):
        new_w = max(130, min(520, int(card_width or 200)))
        if new_w == self._card_width:
            return
        self._card_width = new_w
        img_w, img_h = self._preview_dims(new_w)
        self.setFixedSize(new_w, img_h + 78)
        self._rebuild_preview()

    def update_state(self, entry: dict | None = None, *, is_selected: bool | None = None):
        if entry is not None:
            self._entry = entry
            new_paths = list(entry.get("image_paths") or [])
            new_idx = int(entry.get("active_image_idx") or 0)
            if new_paths != self._image_paths or new_idx != self._active_idx:
                self._image_paths = new_paths
                self._active_idx = self._clamp_idx(new_idx)
                self._rebuild_preview()
        if is_selected is not None:
            self._is_selected = bool(is_selected)

        e = self._entry
        n_imgs = len(self._image_paths)
        note = str(e.get("review_note") or "").strip()
        is_rw_new = bool(e.get("is_reworked_new"))
        rw_arch_cnt = int(e.get("rework_archive_count") or 0)
        last_rw_note = str(e.get("last_rework_note") or "").strip()
        st_raw = e.get("review_status") or "pending"
        is_orphan = bool(e.get("is_orphan"))
        slot_no = int(e.get("slot_no") or 0)
        slot_lbl = str(e.get("slot_label") or e.get("name") or "")
        badge_txt, badge_bg, border_def, bg_def = _review_badge_style(
            st_raw,
            bool(note),
            is_reworked_new=is_rw_new,
            is_empty=(n_imgs == 0),
        )
        if is_orphan and not note and st_raw == "pending":
            border_def = "2px dashed #EA580C"
            bg_def = "#FFF7ED"
        border = "2px solid #2563EB" if self._is_selected else border_def
        bg = "#EFF6FF" if (self._is_selected and bg_def == "#FFFFFF") else bg_def

        if note:
            sub_txt = note[:24]
            sub_color = "#B45309"
        elif is_orphan:
            sub_txt = "⚠️ 额外多余图 · 不在固定清单内"
            sub_color = "#C2410C"
        elif n_imgs == 0:
            sub_txt = "⬜ 缺图空占位 · 待重生成"
            sub_color = "#DC2626"
        elif n_imgs == 2:
            sub_txt = "⚠️ 重复双图 · 点✕删多余"
            sub_color = "#B45309"
        elif n_imgs >= 3:
            sub_txt = f"⚠️ 重复{n_imgs}图 · 第 {self._active_idx + 1} 张"
            sub_color = "#B45309"
        elif is_rw_new:
            sub_txt = f"上次改: {last_rw_note[:16]}" if last_rw_note else f"返修新图 · 旧版{max(1, rw_arch_cnt)}张"
            sub_color = "#6D28D9"
        else:
            sub_txt = e.get("size") or "1 张成品"
            sub_color = "#64748B"

        st = e.get("stage") or GPT_STAGE_ASSETS
        if is_orphan:
            pill_txt, pill_bg = "❓清单外", "#C2410C"
        elif st == GPT_STAGE_KEYFRAMES:
            pill_txt, pill_bg = slot_lbl, "#2563EB"
        else:
            pill_txt, pill_bg = (f"#{slot_no:02d} 资产" if slot_no > 0 else "资产"), "#0F766E"

        sig = (bg, border, badge_txt, badge_bg, sub_txt, sub_color, note, is_rw_new, rw_arch_cnt, n_imgs, self._active_idx, slot_lbl, pill_txt, pill_bg, is_orphan)
        if sig == self._last_style_sig:
            return
        self._last_style_sig = sig

        self.setStyleSheet(f"_GptReviewCard {{ background:{bg}; border:{border}; border-radius:6px; }}")
        self._st_pill.setText(pill_txt)
        self._st_pill.setStyleSheet(
            f"background:{pill_bg};color:#fff;font-size:10px;font-weight:bold;border-radius:3px;padding:1px 5px;border:none;"
        )
        self._name_lbl.setText(slot_lbl)
        self._multi_pill.setVisible(n_imgs >= 2)
        if n_imgs >= 2:
            self._multi_pill.setText(f"⚠️ 重复 {n_imgs}张")
        self._rev_lbl.setText(badge_txt)
        self._rev_lbl.setStyleSheet(
            f"background:{badge_bg};color:#fff;font-size:10px;font-weight:bold;border-radius:3px;padding:1px 5px;border:none;"
        )
        self._sub_lbl.setText(sub_txt)
        self._sub_lbl.setStyleSheet(f"font-size:10px;color:{sub_color};border:none;")

        raw_nm = str(e.get("raw_name") or "").strip()
        tips = [f"占位编号：{f'#{slot_no:02d} ' if (slot_no > 0 and st == GPT_STAGE_ASSETS) else ''}{slot_lbl}"]
        if is_orphan:
            tips.append("⚠️ 额外多余图：此文件存在于磁盘目录，但不在当前阶段的固定占位清单内")
        if raw_nm and raw_nm != slot_lbl:
            tips.append(f"原任务名：{raw_nm}")
        tips.append(f"阶段：{GPT_STAGE_LABELS.get(st, st)}")
        if n_imgs == 0:
            tips.append("状态：空占位（缺图待生成）")
        elif n_imgs == 1:
            tips.append(f"文件：{self._image_paths[0]}")
        else:
            tips.append(f"⚠️ 重复完成 ({n_imgs} 张候选图，建议只留 1 张主图)：")
            for idx_p, fp in enumerate(self._image_paths, start=1):
                mark = "👉 " if (idx_p - 1) == self._active_idx else "   "
                tips.append(f"{mark}{idx_p}. {Path(fp).name}")
        if is_rw_new:
            tips.append(f"✨ 返修后重新生成待验收（旧版归档 {max(1, rw_arch_cnt)} 张）")
        if last_rw_note:
            tips.append(f"上次返修意见：{last_rw_note}")
        if note:
            tips.append(f"修改备注：{note}")
        self.setToolTip("\n".join(tips))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.clicked.emit(self.entry_key)
        elif event.button() == Qt.MouseButton.RightButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.clicked.emit(self.entry_key)
            self.context_menu_requested.emit(self.entry_key, event.globalPosition().toPoint())
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.entry_key, self._active_idx)
        super().mouseDoubleClickEvent(event)


class _GptInsertCard(QFrame):
    """画廊中点击两图之间「＋」插入的命名补插占位卡片（如 `04-加`）。"""

    clicked = pyqtSignal(str)
    delete_requested = pyqtSignal(str)
    context_menu_requested = pyqtSignal(str, object)

    def __init__(self, entry: dict, is_selected: bool, card_width: int = 200, parent=None):
        super().__init__(parent)
        self.entry_key = str(entry.get("entry_key") or "")
        self._entry = entry
        self._is_selected = bool(is_selected)
        self._card_width = max(130, min(520, int(card_width or 200)))
        self._last_style_sig: tuple | None = None

        img_w, img_h = _GptReviewCard._preview_dims(self._card_width)
        self.setFixedSize(self._card_width, img_h + 78)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 5, 6, 5)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        slot_lbl = str(entry.get("slot_label") or entry.get("name") or "补插")
        self._st_pill = QLabel(f"➕ {slot_lbl}")
        self._st_pill.setStyleSheet(
            "background:#7C3AED;color:#fff;font-size:10px;font-weight:bold;border-radius:3px;padding:1px 5px;border:none;"
        )
        top.addWidget(self._st_pill)
        top.addStretch()
        btn_del = QPushButton("✕")
        btn_del.setFixedSize(18, 18)
        btn_del.setToolTip("删除此补插占位 (Del)")
        btn_del.setStyleSheet(
            "QPushButton { background:#EDE9FE; color:#6D28D9; border:none; border-radius:9px; font-weight:bold; font-size:10px; }"
            "QPushButton:hover { background:#DC2626; color:#FFFFFF; }"
        )
        btn_del.clicked.connect(lambda: self.delete_requested.emit(self.entry_key))
        top.addWidget(btn_del)
        lay.addLayout(top)

        self._body_lbl = QLabel()
        self._body_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._body_lbl.setWordWrap(True)
        self._body_lbl.setFixedSize(img_w, img_h)
        self._body_lbl.setStyleSheet(
            "background:#F5F3FF;border:1px dashed #A78BFA;border-radius:4px;color:#5B21B6;font-size:11px;padding:6px;"
        )
        lay.addWidget(self._body_lbl, alignment=Qt.AlignmentFlag.AlignCenter)

        self._name_lbl = QLabel(f"{slot_lbl} · 补插占位")
        self._name_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._name_lbl.setStyleSheet("font-size:11px;font-weight:bold;color:#5B21B6;border:none;")
        lay.addWidget(self._name_lbl)

        self._sub_lbl = QLabel("")
        self._sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._sub_lbl)

        self.update_state(entry, is_selected=is_selected)

    def resize_card(self, card_width: int):
        new_w = max(130, min(520, int(card_width or 200)))
        if new_w == self._card_width:
            return
        self._card_width = new_w
        img_w, img_h = _GptReviewCard._preview_dims(new_w)
        self.setFixedSize(new_w, img_h + 78)
        self._body_lbl.setFixedSize(img_w, img_h)

    @staticmethod
    def _pos_summary(e: dict) -> str:
        a = str(e.get("after_name") or "").strip()
        b = str(e.get("before_name") or "").strip()
        if a and b:
            return f"插在「{a[:14]}」与「{b[:14]}」之间"
        if a:
            return f"插在「{a[:16]}」之后"
        if b:
            return f"插在「{b[:16]}」之前"
        return "新增补插镜头占位"

    def update_state(self, entry: dict | None = None, *, is_selected: bool | None = None):
        if entry is not None:
            self._entry = entry
        if is_selected is not None:
            self._is_selected = bool(is_selected)
        e = self._entry
        slot_lbl = str(e.get("slot_label") or e.get("name") or "补插")
        note = str(e.get("review_note") or "").strip()
        pos_txt = self._pos_summary(e)
        body_txt = f"➕ {slot_lbl}\n{pos_txt}"
        if note:
            body_txt += f"\n\n📝 {note[:36]}"
        else:
            body_txt += "\n\n（点击下方填写补充画面要求）"
        sub_txt = f"备注：{note[:20]}" if note else f"目标文件: {slot_lbl}.png"
        border = "2px solid #2563EB" if self._is_selected else "2px dashed #7C3AED"
        bg = "#EDE9FE" if self._is_selected else "#F5F3FF"
        sig = (bg, border, body_txt, sub_txt, slot_lbl)
        if sig == self._last_style_sig:
            return
        self._last_style_sig = sig
        self.setStyleSheet(f"_GptInsertCard {{ background:{bg}; border:{border}; border-radius:6px; }}")
        self._st_pill.setText(f"➕ {slot_lbl}")
        self._name_lbl.setText(f"{slot_lbl} · 补插占位")
        self._body_lbl.setText(body_txt)
        self._sub_lbl.setText(sub_txt)
        self._sub_lbl.setStyleSheet(
            f"font-size:10px;color:{'#5B21B6' if note else '#7C3AED'};border:none;font-weight:{'bold' if note else 'normal'};"
        )
        self.setToolTip(
            f"➕ 补插占位：{slot_lbl}（目标文件 {slot_lbl}.png）\n位置：{pos_txt}\n"
            f"备注：{note or '（尚未填写）'}\n提示：选中后按 Delete 或点右上角 ✕ 可移除"
        )

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.clicked.emit(self.entry_key)
        elif event.button() == Qt.MouseButton.RightButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.clicked.emit(self.entry_key)
            self.context_menu_requested.emit(self.entry_key, event.globalPosition().toPoint())
        super().mousePressEvent(event)


class _GptGallerySlot(QWidget):
    """包裹单个占位卡片及其右侧紧邻的「＋ 插入新占位」竖条按钮，实现卡间无缝插入与零抖动列重排。"""

    INSERT_BTN_W = 24

    def __init__(self, card: QFrame, entry_key: str, insert_tip: str, on_insert_after, parent=None):
        super().__init__(parent)
        self.card = card
        self.entry_key = entry_key
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addWidget(card)

        self.btn_insert_after = QPushButton("＋")
        self.btn_insert_after.setFixedSize(self.INSERT_BTN_W, 64)
        self.btn_insert_after.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_insert_after.setToolTip(insert_tip)
        self.btn_insert_after.setStyleSheet(
            "QPushButton { background:#F5F3FF; color:#7C3AED; border:1px dashed #C4B5FD; "
            "border-radius:6px; font-size:15px; font-weight:bold; padding:0; }"
            "QPushButton:hover { background:#7C3AED; color:#FFFFFF; border:1px solid #6D28D9; }"
            "QPushButton:pressed { background:#5B21B6; color:#FFFFFF; }"
        )
        self.btn_insert_after.clicked.connect(lambda: on_insert_after(self.entry_key))
        lay.addWidget(self.btn_insert_after, alignment=Qt.AlignmentFlag.AlignVCenter)
        self._sync_fixed_size()

    def _sync_fixed_size(self):
        cw = max(130, int(self.card.minimumWidth() or self.card.width() or 200))
        ch = max(120, int(self.card.minimumHeight() or self.card.height() or 220))
        self.card.resize(cw, ch)
        self.setFixedSize(cw + self.INSERT_BTN_W + 4, ch)

    def resize_slot(self, card_width: int):
        self.card.resize_card(card_width)
        self._sync_fixed_size()


class GptImageReviewDialog(QDialog):
    """「🖼️ 看图检查与返修」独立总控弹窗（按任务占位格检查 · 双图左右/多图轮播 · 04-加 补插）。"""

    review_changed = pyqtSignal()

    def __init__(self, model: GptImageModel, initial_project: str = "", initial_stage: str = GPT_STAGE_ASSETS, parent=None, *, agy_runner=None):
        super().__init__(parent)
        self.model = model
        self.agy_runner = agy_runner
        self._cur_project = str(initial_project or "")
        self._cur_stage = str(initial_stage or "")
        self._entries_by_proj: dict[str, list[dict]] = {}
        self._proj_states: dict[str, str] = {}
        self._proj_notes: dict[str, str] = {}
        self._cur_entries: list[dict] = []
        self._cards_by_key: dict[str, QFrame] = {}
        self._slots_by_key: dict[str, _GptGallerySlot] = {}
        self._active_variant_by_key: dict[str, int] = {}
        self._undo_stack: list[dict] = []
        self._selected_key: str = ""
        self._suppress_note = False
        self._dirty = False
        self._suppress_project_note = False
        self._project_note_dirty = False
        self._card_width: int = max(130, min(520, int((model.settings or {}).get("review_card_width", 200) or 200)))
        self._last_cols: int = 0
        self._scroll_restore_gen: int = 0

        from services.perf_runtime import CoalescedInvoker
        self._zoom_coalescer = CoalescedInvoker(delay_ms=45, parent=self)
        self._zoom_save_timer = QTimer(self)
        self._zoom_save_timer.setSingleShot(True)
        self._zoom_save_timer.setInterval(350)
        self._zoom_save_timer.timeout.connect(self._persist_card_width)

        self._reflow_timer = QTimer(self)
        self._reflow_timer.setSingleShot(True)
        self._reflow_timer.setInterval(80)
        self._reflow_timer.timeout.connect(self._reflow_gallery_if_needed)

        self.setWindowTitle("🖼️ GPT 生图按占位看图检查 · 多图对比 · 一键返修")
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
        )
        self.resize(1140, 750)
        self.setMinimumSize(800, 520)

        self._init_ui()
        self.reload_all(preferred_project=self._cur_project)

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        hdr = QHBoxLayout()
        self.lbl_summary = QLabel("正在扫描大任务与占位成品...")
        self.lbl_summary.setStyleSheet("font-size:13px;font-weight:bold;color:#0F172A;")
        hdr.addWidget(self.lbl_summary, 1)

        hdr.addWidget(QLabel("板块:"))
        self.combo_stage = QComboBox()
        self.combo_stage.addItem("🟢 第一步：绿幕/资产库", GPT_STAGE_ASSETS)
        self.combo_stage.addItem("🎬 第二步：剧情关键帧", GPT_STAGE_KEYFRAMES)
        self.combo_stage.addItem("📂 全部两阶段", "")
        st_idx = self.combo_stage.findData(self._cur_stage)
        if st_idx >= 0:
            self.combo_stage.setCurrentIndex(st_idx)
        self.combo_stage.currentIndexChanged.connect(lambda _i: self._on_stage_filter_changed())
        hdr.addWidget(self.combo_stage)

        self.chk_only_rework_proj = QCheckBox("仅看有返修大任务")
        self.chk_only_rework_proj.toggled.connect(lambda _: self._populate_projects_list())
        hdr.addWidget(self.chk_only_rework_proj)

        self.chk_only_rework_imgs = QCheckBox("仅看需返修/有备注")
        self.chk_only_rework_imgs.toggled.connect(lambda _: self._rebuild_gallery())
        hdr.addWidget(self.chk_only_rework_imgs)

        self.chk_only_missing_or_multi = QCheckBox("⬜ 仅看缺图/重复/多余")
        self.chk_only_missing_or_multi.setStyleSheet("color:#B45309;font-weight:bold;")
        self.chk_only_missing_or_multi.setToolTip("仅显示空占位（缺图）、重复多图（2张+）或清单外多余散图")
        self.chk_only_missing_or_multi.toggled.connect(lambda _: self._rebuild_gallery())
        hdr.addWidget(self.chk_only_missing_or_multi)

        self.chk_only_rework_new = QCheckBox("✨ 仅看返修新图")
        self.chk_only_rework_new.setStyleSheet("color:#6D28D9;font-weight:bold;")
        self.chk_only_rework_new.setToolTip("仅显示存在「返修后重新生成、待验收新图」的大任务与卡片")
        self.chk_only_rework_new.toggled.connect(lambda _: self._populate_projects_list())
        hdr.addWidget(self.chk_only_rework_new)

        b_ref = QPushButton("🔄 刷新扫描")
        b_ref.setStyleSheet("background:#059669;color:#fff;font-weight:bold;padding:5px 10px;border-radius:4px;border:none;")
        b_ref.clicked.connect(lambda: self.reload_all(preserve_scroll=True))
        hdr.addWidget(b_ref)
        root.addLayout(hdr)

        hsplit = QSplitter(Qt.Orientation.Horizontal)

        left_w = QWidget()
        left_w.setMinimumWidth(240)
        ll = QVBoxLayout(left_w)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(4)

        self.left_split = QSplitter(Qt.Orientation.Vertical)

        proj_list_w = QWidget()
        pll = QVBoxLayout(proj_list_w)
        pll.setContentsMargins(0, 0, 0, 0)
        pll.setSpacing(4)
        pll.addWidget(QLabel("📁 大任务列表（点击切换）："))
        self.list_projects = QListWidget()
        self.list_projects.setIconSize(QSize(16, 16))
        self.list_projects.currentRowChanged.connect(self._on_project_row_changed)
        pll.addWidget(self.list_projects, 1)
        self.left_split.addWidget(proj_list_w)

        self.proj_note_box = QGroupBox("🌐 本大任务总备注（整体剧情/全局修改）")
        pnl = QVBoxLayout(self.proj_note_box)
        pnl.setContentsMargins(7, 8, 7, 7)
        pnl.setSpacing(5)
        lbl_pnote_hint = QLabel("针对整个大任务的整体剧情或跨多帧统一修改要求，复制指令时将置顶呈现：")
        lbl_pnote_hint.setWordWrap(True)
        lbl_pnote_hint.setStyleSheet("font-size:11px;color:#64748B;")
        pnl.addWidget(lbl_pnote_hint)

        self.txt_project_note = QTextEdit()
        self.txt_project_note.setMinimumHeight(88)
        self.txt_project_note.setPlaceholderText(
            "填写本大任务的整体修改意见（如：整体剧情节奏调整、主角年龄/服装统一修改、后半段反转重编等）..."
        )
        self.txt_project_note.textChanged.connect(self._on_project_note_changed)
        pnl.addWidget(self.txt_project_note, 1)

        pnote_btn_row = QHBoxLayout()
        pnote_btn_row.setContentsMargins(0, 0, 0, 0)
        pnote_btn_row.setSpacing(5)
        self.btn_save_project_note = QPushButton("💾 保存总备注")
        self.btn_save_project_note.setToolTip("将本大任务总备注保存至 gpt_review_notes.json（切换项目、复制指令或关闭弹窗时也会自动保存）")
        self.btn_save_project_note.setStyleSheet(
            "QPushButton { background:#D97706; color:#FFFFFF; font-weight:bold; font-size:11px; padding:4px 9px; border-radius:4px; border:none; }"
            "QPushButton:hover { background:#B45309; }"
            "QPushButton:disabled { background:#CBD5E1; color:#64748B; }"
        )
        self.btn_save_project_note.clicked.connect(lambda: self.save_current_project_note(refresh_list=True))
        pnote_btn_row.addWidget(self.btn_save_project_note, 1)

        self.btn_clear_project_note = QPushButton("清空")
        self.btn_clear_project_note.setToolTip("清空当前大任务总备注")
        self.btn_clear_project_note.setStyleSheet(
            "QPushButton { background:#F1F5F9; color:#475569; font-weight:bold; font-size:11px; padding:4px 8px; border-radius:4px; border:1px solid #CBD5E1; }"
            "QPushButton:hover { background:#E2E8F0; }"
            "QPushButton:disabled { color:#94A3B8; background:#F8FAFC; border:1px solid #E2E8F0; }"
        )
        self.btn_clear_project_note.clicked.connect(self.clear_current_project_note)
        pnote_btn_row.addWidget(self.btn_clear_project_note)
        pnl.addLayout(pnote_btn_row)

        self.lbl_proj_note_tip = QLabel("")
        self.lbl_proj_note_tip.setWordWrap(True)
        self.lbl_proj_note_tip.setStyleSheet("color:#047857;font-weight:bold;font-size:11px;")
        pnl.addWidget(self.lbl_proj_note_tip)

        self.left_split.addWidget(self.proj_note_box)
        self.left_split.setSizes([380, 240])
        ll.addWidget(self.left_split, 1)
        hsplit.addWidget(left_w)

        vsplit = QSplitter(Qt.Orientation.Vertical)

        gal_w = QWidget()
        gl = QVBoxLayout(gal_w)
        gl.setContentsMargins(0, 0, 0, 0)
        gl.setSpacing(4)
        gal_hdr_row = QHBoxLayout()
        gal_hdr_row.setContentsMargins(0, 0, 0, 0)
        gal_hdr_row.setSpacing(6)
        self.lbl_gallery_hdr = QLabel("🖼️ 按占位画廊（1 任务=1 占位 · Delete 删图留占位 · 点卡间「＋」插 04-加）：")
        self.lbl_gallery_hdr.setStyleSheet("font-weight:bold;color:#334155;")
        gal_hdr_row.addWidget(self.lbl_gallery_hdr, 1)

        self.btn_insert_slot = QPushButton("➕ 插入新占位")
        self.btn_insert_slot.setToolTip("在当前选中占位之后插入新占位（自动命名为 如 04-加，不改动其他序号）")
        self.btn_insert_slot.setStyleSheet(
            "QPushButton { background:#7C3AED; color:#FFFFFF; font-weight:bold; font-size:11px; padding:3px 8px; border-radius:4px; border:none; }"
            "QPushButton:hover { background:#6D28D9; }"
            "QPushButton:disabled { background:#CBD5E1; color:#64748B; }"
        )
        self.btn_insert_slot.clicked.connect(self._on_toolbar_insert_slot)
        gal_hdr_row.addWidget(self.btn_insert_slot)

        self.btn_undo_delete = QPushButton("↩️ 撤销删除")
        self.btn_undo_delete.setToolTip("恢复刚删除的图片、多图择一被移除的图，或刚移除的占位任务/补插位")
        self.btn_undo_delete.setStyleSheet(
            "QPushButton { background:#F1F5F9; color:#334155; font-weight:bold; font-size:11px; padding:3px 8px; border-radius:4px; border:1px solid #CBD5E1; }"
            "QPushButton:hover { background:#E2E8F0; }"
            "QPushButton:disabled { color:#94A3B8; background:#F8FAFC; border:1px solid #E2E8F0; }"
        )
        self.btn_undo_delete.setEnabled(False)
        self.btn_undo_delete.clicked.connect(self.undo_last_delete)
        gal_hdr_row.addWidget(self.btn_undo_delete)

        lbl_z = QLabel("🔍 缩放:")
        lbl_z.setStyleSheet("font-size:11px;font-weight:bold;color:#1E40AF;")
        gal_hdr_row.addWidget(lbl_z)

        self.slider_zoom = QSlider(Qt.Orientation.Horizontal)
        self.slider_zoom.setRange(130, 520)
        self.slider_zoom.setValue(self._card_width)
        self.slider_zoom.setFixedWidth(110)
        self.slider_zoom.setToolTip("拖动或按住 Ctrl + 鼠标滚轮整体放大/缩小占位卡片")
        self.slider_zoom.valueChanged.connect(self._on_zoom_slider_changed)
        gal_hdr_row.addWidget(self.slider_zoom)

        pct0 = int(round(self._card_width / 200.0 * 100))
        self.lbl_zoom_val = QLabel(f"{pct0}%")
        self.lbl_zoom_val.setFixedWidth(40)
        self.lbl_zoom_val.setStyleSheet("font-size:11px;font-weight:bold;color:#1E40AF;")
        gal_hdr_row.addWidget(self.lbl_zoom_val)

        self.btn_zoom_reset = QPushButton("重置100%")
        self.btn_zoom_reset.setStyleSheet("font-size:11px;padding:2px 7px;border-radius:4px;")
        self.btn_zoom_reset.clicked.connect(lambda: self.set_card_width(200, save_setting=True))
        gal_hdr_row.addWidget(self.btn_zoom_reset)
        gl.addLayout(gal_hdr_row)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.gal_container = QWidget()
        self.gal_grid = QGridLayout(self.gal_container)
        self.gal_grid.setContentsMargins(6, 6, 6, 6)
        self.gal_grid.setSpacing(8)
        self.scroll.setWidget(self.gal_container)
        self.scroll.viewport().installEventFilter(self)
        self.gal_container.installEventFilter(self)
        for _sb in self._scroll_bars_for_preserve():
            _sb.actionTriggered.connect(self._cancel_pending_scroll_restore)
        gl.addWidget(self.scroll, 1)
        vsplit.addWidget(gal_w)

        editor = QGroupBox("✏️ 选中占位检查、多图筛选与修改备注")
        el = QVBoxLayout(editor)
        el.setContentsMargins(8, 8, 8, 8)
        el.setSpacing(6)

        info_row = QHBoxLayout()
        self.lbl_item_info = QLabel("请点击上方任意占位格以检查图片、删多余图或填写返修意见")
        self.lbl_item_info.setWordWrap(True)
        self.lbl_item_info.setStyleSheet("font-weight:bold;color:#1E293B;font-size:12px;")
        info_row.addWidget(self.lbl_item_info, 1)

        self.btn_lightbox = QPushButton("🔍 高清大图")
        self.btn_lightbox.setStyleSheet("background:#0284C7;color:#fff;font-weight:bold;padding:4px 9px;border-radius:4px;border:none;")
        self.btn_lightbox.clicked.connect(self._open_lightbox_for_selected)
        info_row.addWidget(self.btn_lightbox)

        self.btn_open_dir = QPushButton("📂 文件夹")
        self.btn_open_dir.setStyleSheet("background:#475569;color:#fff;font-weight:bold;padding:4px 9px;border-radius:4px;border:none;")
        self.btn_open_dir.clicked.connect(self._open_selected_dir)
        info_row.addWidget(self.btn_open_dir)
        el.addLayout(info_row)

        self.txt_prompt_prev = QTextEdit()
        self.txt_prompt_prev.setReadOnly(True)
        self.txt_prompt_prev.setMaximumHeight(54)
        self.txt_prompt_prev.setPlaceholderText("此处显示当前占位对应的描述词...")
        el.addWidget(self.txt_prompt_prev)

        self.txt_note = QTextEdit()
        self.txt_note.setMinimumHeight(68)
        self.txt_note.setPlaceholderText("填写修改意见/备注（如：面部偏老不够柔和、串图了请重生成、此处补插回头近景）...")
        self.txt_note.textChanged.connect(self._on_note_text_changed)
        el.addWidget(self.txt_note, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(5)
        self.btn_approve = QPushButton("✅ 通过")
        self.btn_approve.setStyleSheet("background:#059669;color:#fff;font-weight:bold;padding:5px 9px;border-radius:4px;border:none;")
        self.btn_approve.clicked.connect(lambda: self._apply_status("approved"))
        self.btn_rework = QPushButton("🔧 需返修")
        self.btn_rework.setStyleSheet("background:#D97706;color:#fff;font-weight:bold;padding:5px 9px;border-radius:4px;border:none;")
        self.btn_rework.clicked.connect(lambda: self._apply_status("rework"))
        self.btn_pending = QPushButton("⬜ 待审")
        self.btn_pending.clicked.connect(lambda: self._apply_status("pending"))
        self.btn_save_note = QPushButton("💾 保存备注")
        self.btn_save_note.setStyleSheet("background:#2563EB;color:#fff;font-weight:bold;padding:5px 9px;border-radius:4px;border:none;")
        self.btn_save_note.clicked.connect(self.save_current_note)
        self.btn_move_rework = QPushButton("🔄 移入返修")
        self.btn_move_rework.setToolTip("将当前占位旧图移入 返修/ 文件夹并重置为空占位待重生成")
        self.btn_move_rework.setStyleSheet("background:#EA580C;color:#fff;font-weight:bold;padding:5px 9px;border-radius:4px;border:none;")
        self.btn_move_rework.clicked.connect(self.rework_current_entry)

        self.btn_keep_only = QPushButton("⭐ 只留此图")
        self.btn_keep_only.setToolTip("同占位有多张候选图时，一键仅保留当前选中的这张图，其余移入「已删除/」（可撤销）")
        self.btn_keep_only.setStyleSheet("background:#7C3AED;color:#fff;font-weight:bold;padding:5px 9px;border-radius:4px;border:none;")
        self.btn_keep_only.clicked.connect(self.keep_only_selected_variant)

        self.btn_delete_entry = QPushButton("🗑️ 删图·留占位 (Del)")
        self.btn_delete_entry.setToolTip("删除当前选中的这张图（移入 已删除/ 可撤销）；若只剩 1 张图，删后保留空占位方便重生成")
        self.btn_delete_entry.setStyleSheet("background:#64748B;color:#fff;font-weight:bold;padding:5px 9px;border-radius:4px;border:none;")
        self.btn_delete_entry.clicked.connect(self.delete_selected_entry)

        self.btn_delete_slot = QPushButton("❌ 删除占位")
        self.btn_delete_slot.setToolTip("直接删除此占位及对应任务（觉得该画面多余不需要时使用；若内有图片会安全移入 已删除/，可撤销）")
        self.btn_delete_slot.setStyleSheet("background:#DC2626;color:#fff;font-weight:bold;padding:5px 9px;border-radius:4px;border:none;")
        self.btn_delete_slot.clicked.connect(self.delete_selected_slot)

        self.lbl_save_tip = QLabel("")
        self.lbl_save_tip.setStyleSheet("color:#047857;font-weight:bold;font-size:11px;")

        for w in (
            self.btn_approve,
            self.btn_rework,
            self.btn_pending,
            self.btn_save_note,
            self.btn_move_rework,
            self.btn_keep_only,
            self.btn_delete_entry,
            self.btn_delete_slot,
        ):
            btn_row.addWidget(w)
        btn_row.addWidget(self.lbl_save_tip, 1)
        el.addLayout(btn_row)

        self.hsplit = hsplit
        vsplit.addWidget(editor)
        vsplit.setSizes([430, 210])
        hsplit.addWidget(vsplit)
        hsplit.setSizes([275, 865])
        hsplit.splitterMoved.connect(lambda _p, _i: self._reflow_timer.start())
        root.addWidget(hsplit, 1)

        bot = QHBoxLayout()
        bot.setSpacing(8)
        self.btn_ai_rework = QPushButton("🤖 提交 AI 自动返修")
        self.btn_ai_rework.setToolTip("直接调用 Antigravity CLI 读取当前大任务审图备注并自动归档旧图、改词重置待生图")
        self.btn_ai_rework.setStyleSheet("background:#7C3AED;color:#fff;font-weight:bold;padding:7px 14px;border-radius:5px;border:none;")
        self.btn_ai_rework.clicked.connect(self.on_submit_ai_rework)
        self.btn_ai_rework.setVisible(self.agy_runner is not None)
        bot.addWidget(self.btn_ai_rework)

        self.btn_copy_current = QPushButton("📋 复制当前大任务返修指令")
        self.btn_copy_current.setStyleSheet("background:#2563EB;color:#fff;font-weight:bold;padding:7px 14px;border-radius:5px;border:none;")
        self.btn_copy_current.clicked.connect(self.on_copy_current_brief)
        bot.addWidget(self.btn_copy_current)

        self.btn_copy_all = QPushButton("📋 一键聚合复制全部大任务返修指令")
        self.btn_copy_all.setStyleSheet("background:#0F766E;color:#fff;font-weight:bold;padding:7px 16px;border-radius:5px;border:none;")
        self.btn_copy_all.clicked.connect(self.on_copy_all_brief)
        bot.addWidget(self.btn_copy_all, 1)

        b_close = QPushButton("关闭")
        b_close.setStyleSheet("padding:7px 16px;border-radius:5px;")
        b_close.clicked.connect(self.accept)
        bot.addWidget(b_close)
        root.addLayout(bot)

    def _build_project_entries(self, project_name: str, *, proj_tasks: list[dict] | None = None) -> list[dict]:
        """
        严格按「1 任务/编号 = 1 占位格」聚合队列任务、磁盘多图与补插占位（如 `04-加`）：
        - 同一占位生成的 2+ 张图（如 `05.png` + `05-2.png`）全部收拢在同一条目的 `image_paths` 中；
        - 剧情关键帧严格按 `keyframe_slot_sort_key` 排序（`01`, `02`, ..., `04`, `04-加`, `05`...）。
        """
        asset_entries: list[dict] = []
        kf_entries: list[dict] = []
        seen_paths: set[str] = set()
        occupied_slot_keys: set[tuple[str, str]] = set()
        if proj_tasks is None:
            proj_tasks = [t for t in self.model.tasks if (t.get("project_name") or DEFAULT_PROJECT_NAME) == project_name]

        review_doc = {"items": {}, "inserts": []}
        if project_name != DEFAULT_PROJECT_NAME:
            review_doc = self.model.load_project_review_notes(project_name)
        inserts = [dict(x) for x in (review_doc.get("inserts") or []) if isinstance(x, dict)]
        active_ins_by_id: dict[str, dict] = {}
        active_ins_by_slot: dict[tuple[str, str], dict] = {}
        for ins in inserts:
            iid_map = str(ins.get("insert_id") or "").strip()
            ist_map = normalize_gpt_stage(ins.get("stage") or GPT_STAGE_KEYFRAMES)
            sn_map = str(ins.get("slot_name") or ins.get("output_filename") or "").strip().lower()
            if iid_map:
                active_ins_by_id[iid_map] = ins
            if sn_map:
                active_ins_by_slot.setdefault((ist_map, sn_map), ins)
        task_id_by_iid: dict[str, str] = {}
        slot_order_by_iid: dict[str, int] = {}

        for t in proj_tasks:
            st = normalize_gpt_stage(t.get("stage") or GPT_STAGE_ASSETS)
            existing = list(self.model.find_task_existing_files(t))
            for fp in existing:
                try:
                    seen_paths.add(str(Path(fp).resolve()).lower())
                except OSError:
                    seen_paths.add(str(fp).lower())
            slot_lbl = self.model.get_task_slot_label(t) or str(t.get("name") or t["id"])
            if bool(t.get("is_insert_slot")) and self.model.is_empty_prompt_slot(t) and not existing:
                t_iid = str(t.get("insert_id") or "").strip()
                matched_ins = (
                    active_ins_by_id.get(t_iid)
                    if t_iid and t_iid in active_ins_by_id
                    else active_ins_by_slot.get((st, slot_lbl.lower()))
                )
                if matched_ins is not None:
                    miid = str(matched_ins.get("insert_id") or "").strip()
                    if miid:
                        task_id_by_iid[miid] = t["id"]
                        slot_order_by_iid[miid] = int(t.get("slot_order") or 0)
                    continue
            raw_nm = str(t.get("name") or slot_lbl)
            target_dir = str(self.model.resolve_task_output_dir(t))
            is_rw_new, rw_arch_cnt = self.model.is_task_rework_regenerated(t, existing)
            last_rw_note = str(t.get("last_rework_note") or "").strip()
            rw_cnt = int(t.get("rework_count") or 0)
            ek = f"task::{t['id']}"
            act_idx = self._active_variant_by_key.get(ek, 0)
            if existing:
                act_idx = max(0, min(len(existing) - 1, act_idx))
            else:
                act_idx = 0
            occupied_slot_keys.add((st, slot_lbl.lower()))
            entry = {
                "entry_key": ek,
                "kind": "task",
                "task_id": t["id"],
                "project_name": project_name,
                "stage": st,
                "slot_order": int(t.get("slot_order") or 0),
                "slot_no": 0,
                "is_orphan": False,
                "created_at": str(t.get("created_at") or ""),
                "slot_label": slot_lbl,
                "raw_name": raw_nm,
                "name": slot_lbl if st == GPT_STAGE_KEYFRAMES else raw_nm,
                "size": t.get("size") or "",
                "prompt": t.get("prompt") or "",
                "ref_images": list(t.get("images") or []),
                "image_paths": existing,
                "active_image_idx": act_idx,
                "image_path": existing[act_idx] if existing else "",
                "target_dir": target_dir,
                "review_status": t.get("review_status") or "pending",
                "review_note": t.get("review_note") or "",
                "is_reworked_new": is_rw_new,
                "rework_count": rw_cnt,
                "rework_archive_count": rw_arch_cnt,
                "last_rework_note": last_rw_note,
            }
            if st == GPT_STAGE_KEYFRAMES:
                kf_entries.append(entry)
            else:
                asset_entries.append(entry)

        # 资产固定占位严格按 slot_order 排序并赋予稳定序号 #01..#N，与主表完全一致
        asset_entries.sort(
            key=lambda e: (int(e.get("slot_order") or 999999), str(e.get("created_at") or ""), str(e.get("task_id") or ""))
        )
        for idx_a, ae in enumerate(asset_entries, start=1):
            ae["slot_no"] = idx_a
        has_asset_tasks = bool(asset_entries)
        has_kf_tasks = bool(kf_entries)

        # 补充仅存在于磁盘阶段目录的图片（按 base stem 自动合并 `05.png` + `05-2.png` 至同一占位格）
        if project_name != DEFAULT_PROJECT_NAME:
            notes_data = review_doc.get("items") or {}
            for st in (GPT_STAGE_ASSETS, GPT_STAGE_KEYFRAMES):
                grouped_disk: dict[str, list[str]] = {}
                grouped_label: dict[str, str] = {}
                for fp in self.model.scan_stage_disk_images(project_name, st):
                    try:
                        low = str(Path(fp).resolve()).lower()
                    except OSError:
                        low = str(fp).lower()
                    if low in seen_paths:
                        continue
                    seen_paths.add(low)
                    p_obj = Path(fp)
                    base_lbl = extract_slot_base_stem(p_obj.stem) or p_obj.stem
                    b_key = base_lbl.lower()
                    grouped_disk.setdefault(b_key, []).append(fp)
                    grouped_label.setdefault(b_key, base_lbl)

                for b_key, fps in grouped_disk.items():
                    fps.sort(key=variant_file_sort_key)
                    base_lbl = grouped_label[b_key]
                    occupied_slot_keys.add((st, b_key))
                    ek = f"disk::{st}::{base_lbl}"
                    act_idx = max(0, min(len(fps) - 1, self._active_variant_by_key.get(ek, 0)))
                    cur_fp = fps[act_idx]
                    # 匹配组内任意磁盘图的备注记录
                    rec: dict = {}
                    for cand_fp in [cur_fp, *fps]:
                        r = notes_data.get(f"disk::{st}::{Path(cand_fp).name}")
                        if isinstance(r, dict) and r:
                            rec = r
                            break
                    is_rw_new = False
                    rw_arch_cnt = 0
                    for cand_fp in fps:
                        rw_flag, rw_cnt_one = self.model.is_disk_image_rework_regenerated(
                            project_name, st, cand_fp, notes_items=notes_data
                        )
                        if rw_flag:
                            is_rw_new = True
                        rw_arch_cnt = max(rw_arch_cnt, rw_cnt_one)
                    is_orphan_disk = bool(has_kf_tasks if st == GPT_STAGE_KEYFRAMES else has_asset_tasks)
                    entry = {
                        "entry_key": ek,
                        "kind": "disk",
                        "task_id": "",
                        "project_name": project_name,
                        "stage": st,
                        "slot_order": 0,
                        "slot_no": 0,
                        "is_orphan": is_orphan_disk,
                        "slot_label": base_lbl,
                        "raw_name": base_lbl,
                        "name": base_lbl,
                        "size": "",
                        "prompt": "",
                        "ref_images": [],
                        "image_paths": fps,
                        "active_image_idx": act_idx,
                        "image_path": cur_fp,
                        "target_dir": str(Path(cur_fp).parent),
                        "review_status": rec.get("review_status") or "pending",
                        "review_note": rec.get("review_note") or "",
                        "is_reworked_new": is_rw_new,
                        "rework_count": rw_arch_cnt,
                        "rework_archive_count": rw_arch_cnt,
                        "last_rework_note": "",
                    }
                    if st == GPT_STAGE_KEYFRAMES:
                        kf_entries.append(entry)
                    else:
                        asset_entries.append(entry)

        # 合并通过「＋」插入的补插占位（如 `04-加`）；若同名真实任务/磁盘图已存在则自动去重
        pending_asset_inserts: list[dict] = []
        pending_kf_inserts: list[dict] = []
        for ins in inserts:
            iid = str(ins.get("insert_id") or "").strip()
            if not iid:
                continue
            ist = normalize_gpt_stage(ins.get("stage") or GPT_STAGE_KEYFRAMES)
            sn = str(ins.get("slot_name") or ins.get("output_filename") or "").strip()
            if not sn:
                sn = next_insert_slot_label(str(ins.get("after_name") or ""), [], stage=ist)
            if (ist, sn.lower()) in occupied_slot_keys:
                continue
            occupied_slot_keys.add((ist, sn.lower()))
            ins_entry = {
                "entry_key": f"insert::{iid}",
                "kind": "insert",
                "insert_id": iid,
                "task_id": task_id_by_iid.get(iid) or str(ins.get("task_id") or ""),
                "slot_order": int(slot_order_by_iid.get(iid) or 0),
                "project_name": project_name,
                "stage": ist,
                "slot_label": sn,
                "raw_name": sn,
                "name": sn,
                "after_key": str(ins.get("after_key") or ""),
                "after_name": str(ins.get("after_name") or ""),
                "after_image_path": str(ins.get("after_image_path") or ""),
                "before_key": str(ins.get("before_key") or ""),
                "before_name": str(ins.get("before_name") or ""),
                "before_image_path": str(ins.get("before_image_path") or ""),
                "size": "",
                "prompt": "",
                "ref_images": [],
                "image_paths": [],
                "active_image_idx": 0,
                "image_path": "",
                "target_dir": str(self.model.get_stage_dir(project_name, ist)),
                "review_status": "insert",
                "review_note": str(ins.get("note") or ""),
                "is_reworked_new": False,
                "rework_count": 0,
                "rework_archive_count": 0,
                "last_rework_note": "",
            }
            if ist == GPT_STAGE_KEYFRAMES:
                pending_kf_inserts.append(ins_entry)
            else:
                pending_asset_inserts.append(ins_entry)

        # 关键帧严格按 01 < 02 < ... < 04 < 04-加 < 04-加2 < 05 排序！
        kf_entries.extend(pending_kf_inserts)
        kf_entries.sort(key=lambda e: keyframe_slot_sort_key(e.get("slot_label") or e.get("name") or ""))

        if pending_asset_inserts and all(int(ins_e.get("slot_order") or 0) > 0 for ins_e in pending_asset_inserts):
            asset_entries.extend(pending_asset_inserts)
            asset_entries.sort(
                key=lambda e: (int(e.get("slot_order") or 999999), str(e.get("created_at") or ""), str(e.get("entry_key") or ""))
            )
        else:
            for ins_e in pending_asset_inserts:
                pos = self._find_insert_position(asset_entries, ins_e)
                asset_entries.insert(pos, ins_e)
        for idx_a, ae in enumerate(asset_entries, start=1):
            ae["slot_no"] = idx_a

        return asset_entries + kf_entries

    @staticmethod
    def _find_insert_position(entries: list[dict], ins_entry: dict) -> int:
        ist = ins_entry.get("stage") or GPT_STAGE_KEYFRAMES
        ak = str(ins_entry.get("after_key") or "").strip()
        an = str(ins_entry.get("after_name") or "").strip()
        bk = str(ins_entry.get("before_key") or "").strip()
        bn = str(ins_entry.get("before_name") or "").strip()

        if ak:
            anchor_idx = next((i for i, x in enumerate(entries) if x.get("entry_key") == ak), -1)
            if anchor_idx >= 0:
                pos = anchor_idx + 1
                while pos < len(entries) and entries[pos].get("kind") == "insert" and entries[pos].get("after_key") == ak:
                    pos += 1
                return pos
        if an:
            anchor_idx = next(
                (
                    i for i, x in enumerate(entries)
                    if x.get("stage") == ist and x.get("kind") != "insert"
                    and (x.get("slot_label") == an or x.get("name") == an or x.get("raw_name") == an)
                ),
                -1,
            )
            if anchor_idx >= 0:
                pos = anchor_idx + 1
                while pos < len(entries) and entries[pos].get("kind") == "insert" and entries[pos].get("after_name") == an:
                    pos += 1
                return pos
        if bk:
            b_idx = next((i for i, x in enumerate(entries) if x.get("entry_key") == bk), -1)
            if b_idx >= 0:
                return b_idx
        if bn:
            b_idx = next(
                (
                    i for i, x in enumerate(entries)
                    if x.get("stage") == ist and x.get("kind") != "insert"
                    and (x.get("slot_label") == bn or x.get("name") == bn or x.get("raw_name") == bn)
                ),
                -1,
            )
            if b_idx >= 0:
                return b_idx
        stage_indices = [i for i, x in enumerate(entries) if x.get("stage") == ist]
        if stage_indices:
            return stage_indices[-1] + 1
        return len(entries)

    @staticmethod
    def _status_dot_icon(state: str) -> QIcon:
        palette = {
            "completed": ("#22C55E", "#15803D"),
            "partial": ("#FACC15", "#CA8A04"),
            "empty": ("#FFFFFF", "#64748B"),
        }
        fill_hex, border_hex = palette.get(state, palette["empty"])
        pm = QPixmap(16, 16)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(border_hex), 1.8))
        painter.setBrush(QBrush(QColor(fill_hex)))
        painter.drawEllipse(2, 2, 12, 12)
        painter.end()
        return QIcon(pm)

    def _compute_gallery_columns(self) -> int:
        vp_w = 0
        try:
            vp_w = int(self.scroll.viewport().width())
        except Exception:
            vp_w = 0
        if vp_w <= 60:
            vp_w = max(480, int(self.width()) - 290)
        avail_w = max(180, vp_w - 16)
        slot_w = self._card_width + _GptGallerySlot.INSERT_BTN_W + 4
        return max(1, (avail_w + 8) // (slot_w + 8))

    def _on_zoom_slider_changed(self, value: int):
        clamped = max(130, min(520, int(value or 200)))
        if hasattr(self, "lbl_zoom_val"):
            pct = int(round(clamped / 200.0 * 100))
            self.lbl_zoom_val.setText(f"{pct}%")
        if getattr(self, "_zoom_coalescer", None) is not None:
            self._zoom_coalescer.schedule(self.set_card_width, clamped, save_setting=True)
        else:
            self.set_card_width(clamped, save_setting=True)

    def set_card_width(self, width: int, *, save_setting: bool = True):
        clamped = max(130, min(520, int(width or 200)))
        if hasattr(self, "slider_zoom"):
            self.slider_zoom.blockSignals(True)
            self.slider_zoom.setValue(clamped)
            self.slider_zoom.blockSignals(False)
        if hasattr(self, "lbl_zoom_val"):
            pct = int(round(clamped / 200.0 * 100))
            self.lbl_zoom_val.setText(f"{pct}%")
        if clamped == self._card_width:
            return
        self._card_width = clamped
        if self._slots_by_key:
            self.gal_container.setUpdatesEnabled(False)
            try:
                for slot in self._slots_by_key.values():
                    slot.resize_slot(clamped)
                new_cols = self._compute_gallery_columns()
                if new_cols != self._last_cols:
                    self._reflow_existing_cards(new_cols)
            finally:
                self.gal_container.setUpdatesEnabled(True)
        else:
            self._rebuild_gallery()
        if save_setting:
            self._zoom_save_timer.start()

    def _persist_card_width(self):
        try:
            self.model.update_settings(review_card_width=self._card_width)
        except Exception:
            pass

    def _reflow_existing_cards(self, cols: int):
        cols = max(1, int(cols or 1))
        self._last_cols = cols
        for rr in range(self.gal_grid.rowCount()):
            self.gal_grid.setRowStretch(rr, 0)
        for cc in range(self.gal_grid.columnCount()):
            self.gal_grid.setColumnStretch(cc, 0)
        ordered = [self._slots_by_key[e["entry_key"]] for e in self._cur_entries if e["entry_key"] in self._slots_by_key]
        for idx, slot in enumerate(ordered):
            self.gal_grid.addWidget(slot, idx // cols, idx % cols)
        if ordered:
            self.gal_grid.setRowStretch((len(ordered) + cols - 1) // cols, 1)
            self.gal_grid.setColumnStretch(cols, 1)

    def _reflow_gallery_if_needed(self):
        new_cols = self._compute_gallery_columns()
        if new_cols != self._last_cols:
            if self._slots_by_key:
                self._reflow_existing_cards(new_cols)
            else:
                self._rebuild_gallery()

    def _is_editing_text_focus(self) -> bool:
        fw = QApplication.focusWidget()
        return isinstance(fw, (QTextEdit, QLineEdit, QPlainTextEdit)) and not fw.isReadOnly()

    def _step_gallery_selection(self, delta: int):
        if not self._cur_entries:
            return
        cur_i = next((i for i, e in enumerate(self._cur_entries) if e["entry_key"] == self._selected_key), 0)
        nxt_i = max(0, min(len(self._cur_entries) - 1, cur_i + delta))
        if nxt_i != cur_i or not self._selected_key:
            self._on_card_clicked(self._cur_entries[nxt_i]["entry_key"])
            slot = self._slots_by_key.get(self._cur_entries[nxt_i]["entry_key"])
            if slot is not None:
                self.scroll.ensureWidgetVisible(slot)

    def keyPressEvent(self, event: QKeyEvent):
        if not self._is_editing_text_focus():
            if event.key() == Qt.Key.Key_Delete:
                self.delete_selected_entry()
                event.accept()
                return
            if event.key() == Qt.Key.Key_Left:
                self._step_gallery_selection(-1)
                event.accept()
                return
            if event.key() == Qt.Key.Key_Right:
                self._step_gallery_selection(1)
                event.accept()
                return
        super().keyPressEvent(event)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel and (
            obj is getattr(self.scroll, "viewport", lambda: None)() or obj is getattr(self, "gal_container", None)
        ):
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                delta = event.angleDelta().y()
                if delta != 0:
                    step = 24 if delta > 0 else -24
                    self.set_card_width(self._card_width + step, save_setting=True)
                event.accept()
                return True
        return super().eventFilter(obj, event)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta != 0:
                step = 24 if delta > 0 else -24
                self.set_card_width(self._card_width + step, save_setting=True)
            event.accept()
            return
        super().wheelEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_reflow_timer"):
            self._reflow_timer.start()

    def reload_all(self, preferred_project: str = "", *, preserve_scroll: bool = False, saved_scroll: dict | None = None):
        scroll_state = (
            dict(saved_scroll)
            if saved_scroll is not None
            else (self._capture_view_scroll() if preserve_scroll else None)
        )
        self._flush_dirty_note(refresh_list=False)
        target_proj = preferred_project or self._cur_project
        with self.model.batch_dir_cache():
            self.model.sync_disk_slots()
            names = self.model.discover_project_names()
            tasks_by_proj: dict[str, list[dict]] = {}
            for t in self.model.tasks:
                tpn = t.get("project_name") or DEFAULT_PROJECT_NAME
                tasks_by_proj.setdefault(tpn, []).append(t)
            self._entries_by_proj = {
                pn: self._build_project_entries(pn, proj_tasks=tasks_by_proj.get(pn) or [])
                for pn in names
            }
            summaries = self.model.list_projects_summary()
        self._proj_states = {
            s["project_name"]: str(s.get("completion_state") or "empty")
            for s in summaries
        }
        self._proj_notes = {
            s["project_name"]: str(s.get("project_note") or "").strip()
            for s in summaries
        }
        story_projects: list[dict] = []
        par = self.parent()
        if par is not None and hasattr(par, "_get_story_projects_snapshot"):
            try:
                story_projects = par._get_story_projects_snapshot(force_refresh=False)
            except Exception:
                story_projects = []
        self._proj_story_info = {
            s["project_name"]: self.model.resolve_project_story_status(
                s["project_name"],
                story_projects,
                gpt_project_dir=s.get("project_dir") or "",
            )
            for s in summaries
        }
        self._populate_projects_list(
            preferred_project=target_proj,
            preserve_scroll=bool(scroll_state),
            saved_scroll=scroll_state,
        )

    def _populate_projects_list(
        self,
        preferred_project: str = "",
        *,
        preserve_scroll: bool = False,
        saved_scroll: dict | None = None,
    ):
        prev_project = self._cur_project
        scroll_state = (
            dict(saved_scroll)
            if saved_scroll is not None
            else (self._capture_view_scroll() if preserve_scroll else None)
        )
        target = preferred_project or self._cur_project
        only_rework = self.chk_only_rework_proj.isChecked()
        only_rework_new = self.chk_only_rework_new.isChecked()

        all_projs = list(self._entries_by_proj.keys())
        filtered: list[str] = []
        for pn in all_projs:
            ents = self._entries_by_proj.get(pn) or []
            rework_cnt = sum(
                1 for e in ents
                if e.get("kind") != "insert" and (e.get("review_status") == "rework" or bool(str(e.get("review_note") or "").strip()))
            )
            insert_cnt = sum(1 for e in ents if e.get("kind") == "insert")
            rw_new_cnt = sum(1 for e in ents if e.get("is_reworked_new"))
            has_proj_note = bool(str(self._proj_notes.get(pn) or "").strip())
            if only_rework and (rework_cnt + insert_cnt) == 0 and not has_proj_note:
                continue
            if only_rework_new and rw_new_cnt == 0:
                continue
            filtered.append(pn)

        self.list_projects.blockSignals(True)
        self.list_projects.clear()
        sel_row = 0 if filtered else -1
        story_info_map = getattr(self, "_proj_story_info", None) or {}
        for i, pn in enumerate(filtered):
            ents = self._entries_by_proj.get(pn) or []
            rework_cnt = sum(
                1 for e in ents
                if e.get("kind") != "insert" and (e.get("review_status") == "rework" or bool(str(e.get("review_note") or "").strip()))
            )
            insert_cnt = sum(1 for e in ents if e.get("kind") == "insert")
            rw_new_cnt = sum(1 for e in ents if e.get("is_reworked_new"))
            empty_cnt = sum(1 for e in ents if e.get("kind") != "insert" and not e.get("is_orphan") and not (e.get("image_paths") or []))
            dup_cnt = sum(1 for e in ents if e.get("kind") != "insert" and len(e.get("image_paths") or []) >= 2)
            orphan_cnt = sum(1 for e in ents if e.get("is_orphan"))
            slot_cnt = sum(1 for e in ents if not e.get("is_orphan"))
            proj_note = str(self._proj_notes.get(pn) or "").strip()
            has_proj_note = bool(proj_note)
            comp_state = self._proj_states.get(pn, "empty")
            st_info = story_info_map.get(pn) or {"in_story": False}
            in_story = bool(st_info.get("in_story"))
            st_done = int(st_info.get("done") or 0)
            st_tot = int(st_info.get("total") or 0)
            st_completed = bool(st_info.get("completed"))

            badge_parts = []
            if has_proj_note:
                badge_parts.append("🌐总备注")
            if empty_cnt > 0:
                badge_parts.append(f"⬜缺{empty_cnt}")
            if dup_cnt > 0:
                badge_parts.append(f"⚠️重{dup_cnt}")
            if orphan_cnt > 0:
                badge_parts.append(f"❓散{orphan_cnt}")
            if rework_cnt > 0:
                badge_parts.append(f"🔧{rework_cnt}")
            if insert_cnt > 0:
                badge_parts.append(f"➕{insert_cnt}")
            if rw_new_cnt > 0:
                badge_parts.append(f"✨{rw_new_cnt}返修新图")
            if in_story:
                if st_tot > 0 and st_completed:
                    badge_parts.append(f"🎬视频完({st_done}/{st_tot})")
                elif st_tot > 0 and st_done > 0:
                    badge_parts.append(f"🎬做视频({st_done}/{st_tot})")
                else:
                    badge_parts.append("🎬已进视频")
            badge = f" · {' · '.join(badge_parts)}" if badge_parts else ""
            title = f"🎬 {pn}" if in_story else pn
            it = QListWidgetItem(f"{title} ({slot_cnt}占位{badge})")
            it.setIcon(self._status_dot_icon(comp_state))
            it.setData(Qt.ItemDataRole.UserRole, pn)
            it.setData(Qt.ItemDataRole.UserRole + 1, comp_state)
            it.setData(Qt.ItemDataRole.UserRole + 2, rw_new_cnt)
            it.setData(Qt.ItemDataRole.UserRole + 3, st_info)
            if has_proj_note:
                preview = proj_note[:160] + ("..." if len(proj_note) > 160 else "")
                it.setToolTip(f"{pn}\n🌐 大任务总备注：\n{preview}")
            if rework_cnt > 0 or insert_cnt > 0 or has_proj_note:
                it.setBackground(QColor("#FFFBEB"))
                it.setForeground(QColor("#B45309"))
            elif rw_new_cnt > 0:
                it.setBackground(QColor("#F5F3FF"))
                it.setForeground(QColor("#6D28D9"))
            elif in_story:
                if st_completed:
                    it.setBackground(QColor("#ECFDF5"))
                    it.setForeground(QColor("#047857"))
                else:
                    it.setBackground(QColor("#EFF6FF"))
                    it.setForeground(QColor("#1D4ED8"))
            self.list_projects.addItem(it)
            if target and pn == target:
                sel_row = i
        self.list_projects.blockSignals(False)

        self._refresh_global_summary()
        if sel_row >= 0:
            self.list_projects.blockSignals(True)
            self.list_projects.setCurrentRow(sel_row)
            self.list_projects.blockSignals(False)
            self._cur_project = filtered[sel_row]
        else:
            self._cur_project = ""
        self._load_current_project_note_ui()
        self._rebuild_gallery(preserve_scroll=False)
        if scroll_state:
            to_restore = dict(scroll_state)
            if prev_project and self._cur_project != prev_project:
                to_restore.pop("gallery", None)
            if to_restore:
                self._restore_view_scroll(to_restore)

    def _refresh_global_summary(self):
        all_ents = [e for ents in self._entries_by_proj.values() for e in ents]
        slot_ents = [e for e in all_ents if e.get("kind") != "insert"]
        rework_imgs = sum(
            1 for e in slot_ents
            if e.get("review_status") == "rework" or bool(str(e.get("review_note") or "").strip())
        )
        insert_cnt = sum(1 for e in all_ents if e.get("kind") == "insert")
        proj_note_cnt = sum(1 for pn in self._entries_by_proj if bool(str(self._proj_notes.get(pn) or "").strip()))
        empty_cnt = sum(1 for e in slot_ents if not e.get("is_orphan") and not (e.get("image_paths") or []))
        multi_cnt = sum(1 for e in slot_ents if len(e.get("image_paths") or []) >= 2)
        orphan_cnt = sum(1 for e in slot_ents if e.get("is_orphan"))
        fixed_total = sum(1 for e in all_ents if not e.get("is_orphan"))
        action_projs = sum(
            1 for pn, ents in self._entries_by_proj.items()
            if bool(str(self._proj_notes.get(pn) or "").strip())
            or any(
                e.get("kind") == "insert"
                or e.get("review_status") == "rework"
                or bool(str(e.get("review_note") or "").strip())
                for e in ents
            )
        )
        rw_new_projs = sum(1 for ents in self._entries_by_proj.values() if any(e.get("is_reworked_new") for e in ents))
        rw_new_imgs = sum(1 for e in slot_ents if e.get("is_reworked_new"))
        pnote_tail = f" · 🌐总备注 {proj_note_cnt}" if proj_note_cnt > 0 else ""
        empty_tail = f" · ⬜缺图 {empty_cnt}" if empty_cnt > 0 else ""
        multi_tail = f" · ⚠️重复多图 {multi_cnt}" if multi_cnt > 0 else ""
        orphan_tail = f" · ❓清单外 {orphan_cnt}" if orphan_cnt > 0 else ""
        ins_tail = f" · ➕ {insert_cnt} 补插" if insert_cnt > 0 else ""
        rw_new_tail = f" · ✨ {rw_new_projs}项目/{rw_new_imgs}返修新图" if rw_new_imgs > 0 else ""
        self.lbl_summary.setText(
            f"📁 {len(self._entries_by_proj)} 大任务 · 固定占位 {fixed_total}{empty_tail}{multi_tail}{orphan_tail}{pnote_tail} · 🔧待返修 {rework_imgs}{ins_tail}{rw_new_tail}"
        )
        copy_parts = [f"{action_projs}大任务"]
        if proj_note_cnt > 0:
            copy_parts.append(f"{proj_note_cnt}总备注")
        copy_parts.append(f"{rework_imgs}图")
        if insert_cnt > 0:
            copy_parts.append(f"{insert_cnt}补插")
        self.btn_copy_all.setText(f"📋 一键聚合复制全部大任务返修指令 ({' · '.join(copy_parts)})")
        if hasattr(self, "btn_undo_delete"):
            self.btn_undo_delete.setEnabled(bool(self._undo_stack))
            self.btn_undo_delete.setText(f"↩️ 撤销删除 ({len(self._undo_stack)})" if self._undo_stack else "↩️ 撤销删除")
        if hasattr(self, "btn_insert_slot"):
            self.btn_insert_slot.setEnabled(bool(self._cur_project and self._cur_project != DEFAULT_PROJECT_NAME))

    def _update_gallery_header_stats(self, stage_entries: list[dict]):
        fixed_entries = [e for e in stage_entries if e.get("kind") != "insert" and not e.get("is_orphan")]
        orphan_entries = [e for e in stage_entries if e.get("is_orphan")]
        ins_cnt = sum(1 for e in stage_entries if e.get("kind") == "insert")
        missing_labels = [
            str(e.get("slot_label") or e.get("name") or "")
            for e in fixed_entries
            if not (e.get("image_paths") or [])
        ]
        single_cnt = sum(1 for e in fixed_entries if len(e.get("image_paths") or []) == 1)
        dup_cnt = sum(1 for e in fixed_entries if len(e.get("image_paths") or []) >= 2)
        parts = [f"固定占位 {len(fixed_entries)}", f"✅单图 {single_cnt}"]
        if dup_cnt:
            parts.append(f"⚠️重复多图 {dup_cnt}")
        if missing_labels:
            preview_m = ",".join(missing_labels[:6]) + ("..." if len(missing_labels) > 6 else "")
            parts.append(f"⬜缺图 {len(missing_labels)} ({preview_m})")
        if orphan_entries:
            parts.append(f"❓清单外散图 {len(orphan_entries)}")
        if ins_cnt:
            parts.append(f"➕补插 {ins_cnt}")
        self.lbl_gallery_hdr.setText(f"🖼️ 占位体检：{' · '.join(parts)}")
        tip_lines = []
        if missing_labels:
            tip_lines.append(f"当前缺图占位：{', '.join(missing_labels)}")
        if dup_cnt:
            dup_labels = [str(e.get("slot_label") or e.get("name") or "") for e in fixed_entries if len(e.get("image_paths") or []) >= 2]
            tip_lines.append(f"重复多图占位：{', '.join(dup_labels)}")
        if orphan_entries:
            orph_labels = [str(e.get("slot_label") or e.get("name") or "") for e in orphan_entries]
            tip_lines.append(f"清单外散图：{', '.join(orph_labels)}")
        if tip_lines:
            self.lbl_gallery_hdr.setToolTip("\n".join(tip_lines))
        else:
            self.lbl_gallery_hdr.setToolTip("1 任务 = 1 固定占位；双图左右对比、三图+轮播；Delete 删图保留空占位")

    def _on_stage_filter_changed(self):
        self._cancel_pending_scroll_restore()
        self._flush_dirty_note()
        self._cur_stage = str(self.combo_stage.currentData() or "")
        self._rebuild_gallery(preserve_scroll=False)

    def _on_project_row_changed(self, row: int):
        self._cancel_pending_scroll_restore()
        it = self.list_projects.item(row) if row >= 0 else None
        next_pn = str(it.data(Qt.ItemDataRole.UserRole) or "") if it else ""
        prev_pn = self._cur_project
        self._flush_dirty_note(refresh_list=False)
        if prev_pn and prev_pn != next_pn:
            self._update_project_list_item_inplace(prev_pn)
            self._refresh_global_summary()
        self._cur_project = next_pn
        self._selected_key = ""
        self._load_current_project_note_ui()
        self._rebuild_gallery(preserve_scroll=False)

    # ── 删图/撤销后保持滚动条位置（不跳到底部/顶部）──────────────────
    def _cancel_pending_scroll_restore(self, *_args) -> None:
        self._scroll_restore_gen = int(getattr(self, "_scroll_restore_gen", 0)) + 1

    def _scroll_bars_for_preserve(self) -> list:
        bars = []
        for area in (getattr(self, "scroll", None), getattr(self, "list_projects", None)):
            if area is None:
                continue
            try:
                bars.append(area.verticalScrollBar())
                bars.append(area.horizontalScrollBar())
            except Exception:
                pass
        return bars

    def _capture_view_scroll(self) -> dict:
        """记录看图台画廊（占位卡片区）与左侧大任务列表的横/竖滚动条位置。"""
        state: dict = {}
        for key, area in (("gallery", getattr(self, "scroll", None)), ("projects", getattr(self, "list_projects", None))):
            if area is None:
                continue
            try:
                state[key] = (int(area.verticalScrollBar().value()), int(area.horizontalScrollBar().value()))
            except Exception:
                pass
        return state

    def _apply_view_scroll(self, state: dict, gen: int | None = None) -> None:
        if gen is not None and gen != getattr(self, "_scroll_restore_gen", 0):
            return  # 已有更新的一次删除/撤销或用户手动滚动接管了滚动恢复
        try:
            if hasattr(self, "gal_container") and self.gal_container is not None:
                lay = self.gal_container.layout()
                if lay is not None:
                    lay.activate()
                self.gal_container.updateGeometry()
                QApplication.sendPostedEvents(self.gal_container, QEvent.Type.LayoutRequest)
            if hasattr(self, "scroll") and self.scroll is not None:
                QApplication.sendPostedEvents(self.scroll, QEvent.Type.LayoutRequest)
        except RuntimeError:
            return
        except Exception:
            pass
        for key, area in (("gallery", getattr(self, "scroll", None)), ("projects", getattr(self, "list_projects", None))):
            if area is None or key not in state:
                continue
            v_val, h_val = state[key]
            try:
                for sb, val in ((area.verticalScrollBar(), v_val), (area.horizontalScrollBar(), h_val)):
                    target = max(sb.minimum(), min(sb.maximum(), int(val)))
                    if sb.value() != target:
                        sb.setValue(target)
            except RuntimeError:
                return
            except Exception:
                pass

    def _restore_view_scroll(self, state: dict) -> None:
        """立即恢复一次，并在布局稳定后（0ms / 60ms / 180ms）再恢复，超出新范围时夹紧到新最大值。"""
        if not state:
            return
        self._scroll_restore_gen = int(getattr(self, "_scroll_restore_gen", 0)) + 1
        gen = self._scroll_restore_gen
        self._apply_view_scroll(state)
        for delay in (0, 60, 180):
            QTimer.singleShot(delay, lambda s=dict(state), g=gen: self._apply_view_scroll(s, g))

    def _rebuild_gallery(self, *, preserve_scroll: bool = False, saved_scroll: dict | None = None):
        scroll_state = (
            dict(saved_scroll)
            if saved_scroll is not None
            else (self._capture_view_scroll() if preserve_scroll else None)
        )
        # 关键防跳底：移除卡片前若焦点落在卡片或子按钮（如 ✕ 删图按钮）上，必须先清除焦点，
        # 否则 Qt 在逐个 setParent(None) 时会沿焦点链跳到最后一张卡片并把 QScrollArea 滚到底部！
        fw = QApplication.focusWidget()
        if fw is not None and hasattr(self, "gal_container") and (fw is self.gal_container or self.gal_container.isAncestorOf(fw)):
            fw.clearFocus()
        self._cards_by_key.clear()
        self._slots_by_key.clear()
        self.gal_container.setUpdatesEnabled(False)
        try:
            while self.gal_grid.count():
                it = self.gal_grid.takeAt(0)
                w = it.widget() if it else None
                if w is not None:
                    w.setParent(None)
                    w.deleteLater()

            stage_filter = str(self.combo_stage.currentData() or "")
            only_rework = self.chk_only_rework_imgs.isChecked()
            only_rework_new = self.chk_only_rework_new.isChecked()
            only_missing_multi = self.chk_only_missing_or_multi.isChecked()
            raw_entries = self._entries_by_proj.get(self._cur_project) or []
            stage_entries = [e for e in raw_entries if not stage_filter or e.get("stage") == stage_filter]
            self._update_gallery_header_stats(stage_entries)

            filtered = []
            for e in stage_entries:
                is_ins = e.get("kind") == "insert"
                is_rw = is_ins or e.get("review_status") == "rework" or bool(str(e.get("review_note") or "").strip())
                n_imgs = len(e.get("image_paths") or [])
                if only_rework and not is_rw:
                    continue
                if only_rework_new and not e.get("is_reworked_new"):
                    continue
                if only_missing_multi and not (is_ins or n_imgs == 0 or n_imgs >= 2 or bool(e.get("is_orphan"))):
                    continue
                filtered.append(e)

            self._cur_entries = filtered
            if hasattr(self, "btn_insert_slot"):
                self.btn_insert_slot.setEnabled(bool(self._cur_project and self._cur_project != DEFAULT_PROJECT_NAME))
            if not filtered:
                self._selected_key = ""
                empty_lbl = QLabel("当前筛选条件下暂无占位或图片（可点上方「➕ 插入新占位」添加）")
                empty_lbl.setStyleSheet("color:#64748B;padding:24px;")
                self.gal_grid.addWidget(empty_lbl, 0, 0)
                self._update_selected_editor()
                return

            if not any(e["entry_key"] == self._selected_key for e in filtered):
                self._selected_key = filtered[0]["entry_key"]

            for rr in range(self.gal_grid.rowCount()):
                self.gal_grid.setRowStretch(rr, 0)
            for cc in range(self.gal_grid.columnCount()):
                self.gal_grid.setColumnStretch(cc, 0)

            cols = self._compute_gallery_columns()
            self._last_cols = cols
            can_insert = bool(self._cur_project and self._cur_project != DEFAULT_PROJECT_NAME)
            for idx, e in enumerate(filtered):
                is_sel = (e["entry_key"] == self._selected_key)
                if e.get("kind") == "insert":
                    card = _GptInsertCard(
                        e,
                        is_selected=is_sel,
                        card_width=self._card_width,
                        parent=self.gal_container,
                    )
                    card.clicked.connect(self._on_card_clicked)
                    card.delete_requested.connect(self._delete_slot_by_key)
                    card.context_menu_requested.connect(self._on_card_context_menu)
                else:
                    card = _GptReviewCard(
                        e,
                        is_selected=is_sel,
                        card_width=self._card_width,
                        parent=self.gal_container,
                    )
                    card.clicked.connect(self._on_card_clicked)
                    card.double_clicked.connect(self._on_card_double_clicked)
                    card.context_menu_requested.connect(self._on_card_context_menu)
                    card.variant_selected.connect(self._on_variant_selected)
                    card.delete_image_requested.connect(self._on_variant_delete_requested)
                    card.keep_only_requested.connect(self._on_variant_keep_only_requested)
                    card.delete_slot_requested.connect(self._delete_slot_by_key)

                nxt_e = filtered[idx + 1] if idx + 1 < len(filtered) else None
                cur_nm = str(e.get("slot_label") or e.get("name") or "")
                nxt_nm = str(nxt_e.get("slot_label") or nxt_e.get("name") or "") if nxt_e else ""
                if nxt_nm:
                    tip = f"点击在「{cur_nm}」与「{nxt_nm}」之间插入新占位（命名如 {cur_nm}-加）"
                else:
                    tip = f"点击在「{cur_nm}」之后追加新占位（命名如 {cur_nm}-加）"
                slot = _GptGallerySlot(
                    card,
                    e["entry_key"],
                    tip,
                    self.insert_slot_after_entry,
                    parent=self.gal_container,
                )
                slot.btn_insert_after.setEnabled(can_insert)
                self._cards_by_key[e["entry_key"]] = card
                self._slots_by_key[e["entry_key"]] = slot
                self.gal_grid.addWidget(slot, idx // cols, idx % cols)
            self.gal_grid.setRowStretch((len(filtered) + cols - 1) // cols, 1)
            self.gal_grid.setColumnStretch(cols, 1)
            self._update_selected_editor()
        finally:
            self.gal_container.setUpdatesEnabled(True)
        if scroll_state:
            self._restore_view_scroll(scroll_state)

    def _selected_entry(self) -> dict | None:
        return next((e for e in self._cur_entries if e["entry_key"] == self._selected_key), None)

    def _update_current_project_list_item_inplace(self) -> bool:
        return self._update_project_list_item_inplace(self._cur_project)

    def _update_project_list_item_inplace(self, pn: str) -> bool:
        if not pn:
            return True
        ents = self._entries_by_proj.get(pn) or []
        rework_cnt = sum(
            1 for e in ents
            if e.get("kind") != "insert" and (e.get("review_status") == "rework" or bool(str(e.get("review_note") or "").strip()))
        )
        insert_cnt = sum(1 for e in ents if e.get("kind") == "insert")
        rw_new_cnt = sum(1 for e in ents if e.get("is_reworked_new"))
        empty_cnt = sum(1 for e in ents if e.get("kind") != "insert" and not (e.get("image_paths") or []))
        slot_cnt = len(ents)
        proj_note = str(self._proj_notes.get(pn) or "").strip()
        has_proj_note = bool(proj_note)
        if self.chk_only_rework_proj.isChecked() and (rework_cnt + insert_cnt) == 0 and not has_proj_note:
            return False
        if self.chk_only_rework_new.isChecked() and rw_new_cnt == 0:
            return False

        st_info = (getattr(self, "_proj_story_info", None) or {}).get(pn) or {"in_story": False}
        in_story = bool(st_info.get("in_story"))
        st_done = int(st_info.get("done") or 0)
        st_tot = int(st_info.get("total") or 0)
        st_completed = bool(st_info.get("completed"))

        badge_parts = []
        if has_proj_note:
            badge_parts.append("🌐总备注")
        if empty_cnt > 0:
            badge_parts.append(f"⬜缺{empty_cnt}")
        if rework_cnt > 0:
            badge_parts.append(f"🔧{rework_cnt}")
        if insert_cnt > 0:
            badge_parts.append(f"➕{insert_cnt}")
        if rw_new_cnt > 0:
            badge_parts.append(f"✨{rw_new_cnt}返修新图")
        if in_story:
            if st_tot > 0 and st_completed:
                badge_parts.append(f"🎬视频完({st_done}/{st_tot})")
            elif st_tot > 0 and st_done > 0:
                badge_parts.append(f"🎬做视频({st_done}/{st_tot})")
            else:
                badge_parts.append("🎬已进视频")
        badge = f" · {' · '.join(badge_parts)}" if badge_parts else ""
        title = f"🎬 {pn}" if in_story else pn

        for i in range(self.list_projects.count()):
            it = self.list_projects.item(i)
            if it and it.data(Qt.ItemDataRole.UserRole) == pn:
                it.setText(f"{title} ({slot_cnt}占位{badge})")
                it.setData(Qt.ItemDataRole.UserRole + 2, rw_new_cnt)
                if has_proj_note:
                    preview = proj_note[:160] + ("..." if len(proj_note) > 160 else "")
                    it.setToolTip(f"{pn}\n🌐 大任务总备注：\n{preview}")
                else:
                    it.setToolTip("")
                if rework_cnt > 0 or insert_cnt > 0 or has_proj_note:
                    it.setBackground(QColor("#FFFBEB"))
                    it.setForeground(QColor("#B45309"))
                elif rw_new_cnt > 0:
                    it.setBackground(QColor("#F5F3FF"))
                    it.setForeground(QColor("#6D28D9"))
                elif in_story:
                    if st_completed:
                        it.setBackground(QColor("#ECFDF5"))
                        it.setForeground(QColor("#047857"))
                    else:
                        it.setBackground(QColor("#EFF6FF"))
                        it.setForeground(QColor("#1D4ED8"))
                else:
                    it.setBackground(QColor(0, 0, 0, 0))
                    it.setForeground(QColor("#0F172A"))
                return True
        return False

    def _sync_after_entry_mutation(self, e: dict, *, refresh_editor: bool = True):
        scroll_state = self._capture_view_scroll()
        is_ins = e.get("kind") == "insert"
        is_rw = is_ins or e.get("review_status") == "rework" or bool(str(e.get("review_note") or "").strip())
        hidden_by_img_flt = (
            (self.chk_only_rework_imgs.isChecked() and not is_rw)
            or (self.chk_only_rework_new.isChecked() and not e.get("is_reworked_new"))
        )
        proj_kept = self._update_current_project_list_item_inplace()
        if not proj_kept:
            self._populate_projects_list(preferred_project=self._cur_project, preserve_scroll=True, saved_scroll=scroll_state)
            return
        self._refresh_global_summary()
        if hidden_by_img_flt:
            self._rebuild_gallery(preserve_scroll=True, saved_scroll=scroll_state)
            return
        card = self._cards_by_key.get(e["entry_key"])
        if card is not None:
            card.update_state(e, is_selected=(e["entry_key"] == self._selected_key))
        if refresh_editor and e["entry_key"] == self._selected_key:
            self._update_selected_editor()

    def _on_variant_selected(self, key: str, variant_idx: int):
        e = next((x for x in self._cur_entries if x["entry_key"] == key), None)
        if not e:
            return
        fps = e.get("image_paths") or []
        if not fps:
            return
        clamped = max(0, min(len(fps) - 1, int(variant_idx or 0)))
        self._active_variant_by_key[key] = clamped
        e["active_image_idx"] = clamped
        e["image_path"] = fps[clamped]
        card = self._cards_by_key.get(key)
        if card is not None:
            card.update_state(e, is_selected=(key == self._selected_key))
        if key == self._selected_key:
            self._update_selected_editor()

    def _on_card_clicked(self, key: str):
        if key == self._selected_key:
            self._update_selected_editor()
            return
        self._flush_dirty_note()
        prev_key = self._selected_key
        self._selected_key = key
        if prev_key and prev_key in self._cards_by_key:
            self._cards_by_key[prev_key].update_state(is_selected=False)
        if key in self._cards_by_key:
            self._cards_by_key[key].update_state(is_selected=True)
            self._update_selected_editor()
        else:
            self._rebuild_gallery(preserve_scroll=True)

    def _on_card_double_clicked(self, key: str, variant_idx: int = 0):
        self._flush_dirty_note()
        if key != self._selected_key:
            prev_key = self._selected_key
            self._selected_key = key
            if prev_key and prev_key in self._cards_by_key:
                self._cards_by_key[prev_key].update_state(is_selected=False)
            if key in self._cards_by_key:
                self._cards_by_key[key].update_state(is_selected=True)
        self._on_variant_selected(key, variant_idx)
        self._open_lightbox_for_selected(preferred_variant_idx=variant_idx)

    def _open_lightbox_for_selected(self, preferred_variant_idx: int | None = None):
        flat_entries: list[dict] = []
        start_idx = 0
        for e in self._cur_entries:
            if e.get("kind") == "insert":
                continue
            fps = list(e.get("image_paths") or [])
            if not fps:
                if e["entry_key"] == self._selected_key:
                    start_idx = len(flat_entries)
                flat_entries.append({**e, "image_path": "", "variant_idx": 0, "variant_total": 0})
            else:
                sel_v = (
                    preferred_variant_idx
                    if (preferred_variant_idx is not None and e["entry_key"] == self._selected_key)
                    else int(e.get("active_image_idx") or 0)
                )
                sel_v = max(0, min(len(fps) - 1, sel_v))
                for vi, fp in enumerate(fps):
                    if e["entry_key"] == self._selected_key and vi == sel_v:
                        start_idx = len(flat_entries)
                    flat_entries.append({
                        **e,
                        "image_path": fp,
                        "variant_idx": vi,
                        "variant_total": len(fps),
                    })
        if not flat_entries:
            return
        scroll_state = self._capture_view_scroll()
        dlg = _ImageLightboxDialog(flat_entries, start_idx, self.model, parent=self)
        dlg.changed.connect(self._on_child_changed)
        dlg.exec()
        if dlg._deleted_undos:
            self._undo_stack.extend(dlg._deleted_undos)
        if dlg._archived_any or dlg._deleted_any:
            self._refresh_current_project_fast(preserve_scroll=True, saved_scroll=scroll_state)
        elif dlg._any_changed:
            self._refresh_current_project_fast(
                preferred_selected_key=self._selected_key,
                preserve_scroll=True,
                saved_scroll=scroll_state,
            )

    def _on_child_changed(self):
        self.review_changed.emit()

    def _refresh_current_project_fast(
        self,
        *,
        preferred_selected_key: str = "",
        preserve_scroll: bool = True,
        saved_scroll: dict | None = None,
    ):
        scroll_state = (
            dict(saved_scroll)
            if saved_scroll is not None
            else (self._capture_view_scroll() if preserve_scroll else None)
        )
        if not scroll_state:
            self._cancel_pending_scroll_restore()
        pn = self._cur_project
        if not pn:
            self._rebuild_gallery(preserve_scroll=False)
            self._refresh_global_summary()
            if scroll_state:
                self._restore_view_scroll(scroll_state)
            return
        self._entries_by_proj[pn] = self._build_project_entries(pn)
        if preferred_selected_key:
            self._selected_key = preferred_selected_key
        if not self._update_current_project_list_item_inplace():
            self._populate_projects_list(
                preferred_project=pn,
                preserve_scroll=bool(scroll_state),
                saved_scroll=scroll_state,
            )
            return
        self._refresh_global_summary()
        self._rebuild_gallery(preserve_scroll=False)
        if scroll_state:
            self._restore_view_scroll(scroll_state)

    def _nearest_real_neighbors(self, idx: int, direction: str = "after") -> tuple[dict | None, dict | None]:
        ents = self._cur_entries
        if not ents or not (0 <= idx < len(ents)):
            return None, None
        if direction == "before":
            left = next((ents[j] for j in range(idx - 1, -1, -1) if ents[j].get("kind") != "insert"), None)
            right = next((ents[j] for j in range(idx, len(ents)) if ents[j].get("kind") != "insert"), None)
            return left, right
        left = next((ents[j] for j in range(idx, -1, -1) if ents[j].get("kind") != "insert"), None)
        right = next((ents[j] for j in range(idx + 1, len(ents)) if ents[j].get("kind") != "insert"), None)
        return left, right

    def _on_toolbar_insert_slot(self):
        if self._selected_key and any(e["entry_key"] == self._selected_key for e in self._cur_entries):
            self.insert_slot_after_entry(self._selected_key)
        elif self._cur_entries:
            self.insert_slot_after_entry(self._cur_entries[-1]["entry_key"])
        else:
            self.insert_slot_after_entry("")

    def insert_slot_after_entry(self, entry_key: str, *, before: bool = False) -> dict | None:
        """在指定占位之后（或之前）插入新占位（自动命名为 `04-加` 等，不改变其余序号），并聚焦备注框。"""
        self._flush_dirty_note()
        pn = self._cur_project
        if not pn or pn == DEFAULT_PROJECT_NAME:
            QMessageBox.information(self, "提示", "请先选中一个具体大任务后再插入新占位。")
            return None

        idx = next((i for i, e in enumerate(self._cur_entries) if e["entry_key"] == entry_key), -1)
        if idx >= 0:
            left_e, right_e = self._nearest_real_neighbors(idx, direction="before" if before else "after")
            stage = str(self._cur_entries[idx].get("stage") or self._cur_stage or GPT_STAGE_KEYFRAMES)
        else:
            left_e, right_e = None, None
            stage = str(self._cur_stage or GPT_STAGE_KEYFRAMES)

        left_lbl = str(left_e.get("slot_label") or left_e.get("name") or "") if left_e else ""
        right_lbl = str(right_e.get("slot_label") or right_e.get("name") or "") if right_e else ""

        slot = self.model.add_review_insert_slot(
            pn,
            stage,
            after_key=str(left_e.get("entry_key") or "") if left_e else "",
            after_name=left_lbl,
            after_image_path=str(left_e.get("image_path") or "") if left_e else "",
            before_key=str(right_e.get("entry_key") or "") if right_e else "",
            before_name=right_lbl,
            before_image_path=str(right_e.get("image_path") or "") if right_e else "",
            note="",
        )
        new_key = f"insert::{slot['insert_id']}"
        self._refresh_current_project_fast(preferred_selected_key=new_key, preserve_scroll=False)
        slot_w = self._slots_by_key.get(new_key)
        if slot_w is not None:
            self.scroll.ensureWidgetVisible(slot_w)
        self.txt_note.setFocus(Qt.FocusReason.OtherFocusReason)
        sn = slot.get("slot_name") or "新占位"
        self.lbl_save_tip.setText(f"➕ 已插入新占位「{sn}」（目标 {sn}.png），请在上方填写补充画面要求")
        self.review_changed.emit()
        return slot

    def _on_variant_delete_requested(self, key: str, variant_idx: int):
        scroll_state = self._capture_view_scroll()
        if key and key != self._selected_key:
            self._flush_dirty_note()
            self._selected_key = key
        self._on_variant_selected(key, variant_idx)
        self.delete_selected_entry(variant_idx=variant_idx, saved_scroll=scroll_state)

    def _on_variant_keep_only_requested(self, key: str, variant_idx: int):
        scroll_state = self._capture_view_scroll()
        if key and key != self._selected_key:
            self._flush_dirty_note()
            self._selected_key = key
        self._on_variant_selected(key, variant_idx)
        self.keep_only_selected_variant(variant_idx=variant_idx, saved_scroll=scroll_state)

    def _delete_slot_by_key(self, key: str):
        scroll_state = self._capture_view_scroll()
        if key and key != self._selected_key:
            self._flush_dirty_note()
            self._selected_key = key
        self.delete_selected_slot(saved_scroll=scroll_state)

    def keep_only_selected_variant(self, variant_idx: int | None = None, *, saved_scroll: dict | None = None) -> bool:
        """同占位有多张图时，仅保留选中的这一张，删除同占位其余候选图（单步可撤销）。"""
        scroll_state = dict(saved_scroll) if saved_scroll is not None else self._capture_view_scroll()
        e = self._selected_entry()
        if not e or e.get("kind") == "insert":
            return False
        fps = list(e.get("image_paths") or [])
        if len(fps) < 2:
            return False
        v_idx = int(e.get("active_image_idx") or 0) if variant_idx is None else int(variant_idx)
        v_idx = max(0, min(len(fps) - 1, v_idx))
        keep_path = fps[v_idx]
        res = self.model.keep_only_review_image(
            e.get("project_name") or DEFAULT_PROJECT_NAME,
            e.get("stage") or GPT_STAGE_ASSETS,
            keep_path,
            all_paths=fps,
            task_id=e.get("task_id") or "",
            name=e.get("slot_label") or e.get("name") or "",
        )
        if not res.get("ok"):
            return False
        if res.get("undo_token"):
            self._undo_stack.append(res["undo_token"])
        self._active_variant_by_key[e["entry_key"]] = 0
        self._refresh_current_project_fast(preferred_selected_key=e["entry_key"], preserve_scroll=False)
        if self._selected_key and self._selected_key in self._cards_by_key:
            self._cards_by_key[self._selected_key].setFocus(Qt.FocusReason.OtherFocusReason)
        self._restore_view_scroll(scroll_state)
        self.lbl_save_tip.setText(
            f"⭐ 占位「{e.get('slot_label')}」已保留 {Path(keep_path).name}，移除其余 {res.get('removed_count', 0)} 张（可撤销）"
        )
        self.review_changed.emit()
        return True

    def delete_selected_entry(self, *, variant_idx: int | None = None, saved_scroll: dict | None = None) -> bool:
        """
        安全删除当前选中的图片（移入 `已删除/` 可一键撤销）：
        - 若为补插占位：直接移除补插占位；
        - 若当前占位有 2+ 张图：仅删除选中的那 1 张图，占位保留其余好图；
        - 若当前占位只有 1 张图：删除该图并**保留该空占位（置为 pending 缺图状态，方便重生成）**；
        - 若当前占位本已空缺：提示可点「❌ 删除占位」直接移除任务。
        """
        scroll_state = dict(saved_scroll) if saved_scroll is not None else self._capture_view_scroll()
        e = self._selected_entry()
        if not e:
            return False
        if e.get("kind") == "insert":
            return self.delete_selected_slot(saved_scroll=scroll_state)

        fps = list(e.get("image_paths") or [])
        if not fps:
            self.lbl_save_tip.setText("⬜ 当前已是空占位（如需直接移除此任务占位，请点「❌ 删除占位」或右上角 ✕）")
            return False

        self._dirty = False
        v_idx = int(e.get("active_image_idx") or 0) if variant_idx is None else int(variant_idx)
        v_idx = max(0, min(len(fps) - 1, v_idx))
        target_fp = fps[v_idx]

        res = self.model.delete_review_image(
            e.get("project_name") or DEFAULT_PROJECT_NAME,
            e.get("stage") or GPT_STAGE_ASSETS,
            target_fp,
            task_id=e.get("task_id") or "",
            name=e.get("slot_label") or e.get("name") or "",
            remove_empty_task=False,
        )
        if res.get("undo_token"):
            self._undo_stack.append(res["undo_token"])

        rem = res.get("remaining_files") or []
        if rem:
            self._active_variant_by_key[e["entry_key"]] = min(v_idx, len(rem) - 1)
            keep_key = e["entry_key"]
        elif e.get("task_id"):
            # 任务占位保留为空占位，焦点留在同一占位方便直接看到空占位
            self._active_variant_by_key[e["entry_key"]] = 0
            keep_key = e["entry_key"]
        else:
            cur_idx = next((i for i, x in enumerate(self._cur_entries) if x["entry_key"] == e["entry_key"]), 0)
            if cur_idx + 1 < len(self._cur_entries):
                keep_key = self._cur_entries[cur_idx + 1]["entry_key"]
            elif cur_idx - 1 >= 0:
                keep_key = self._cur_entries[cur_idx - 1]["entry_key"]
            else:
                keep_key = ""

        self._refresh_current_project_fast(preferred_selected_key=keep_key, preserve_scroll=False)
        if self._selected_key and self._selected_key in self._cards_by_key:
            self._cards_by_key[self._selected_key].setFocus(Qt.FocusReason.OtherFocusReason)
        self._restore_view_scroll(scroll_state)
        slot_lbl = e.get("slot_label") or e.get("name") or ""
        if rem:
            self.lbl_save_tip.setText(f"🗑️ 已删「{Path(target_fp).name}」，占位「{slot_lbl}」保留剩余 {len(rem)} 张图（可撤销）")
        elif res.get("slot_kept_empty"):
            self.lbl_save_tip.setText(f"🗑️ 已删图并保留空占位「{slot_lbl}」（待重生成；若不再需要可点「❌ 删除占位」）")
        else:
            self.lbl_save_tip.setText(f"🗑️ 已将「{Path(target_fp).name}」安全移至 已删除/（可撤销）")
        self.review_changed.emit()
        return True

    def delete_selected_slot(self, *, saved_scroll: dict | None = None) -> bool:
        """直接删除整个占位（移除该图片任务或补插槽位；内含图片全部安全移入 `已删除/` 且支持一键撤销）。"""
        scroll_state = dict(saved_scroll) if saved_scroll is not None else self._capture_view_scroll()
        e = self._selected_entry()
        if not e:
            return False
        self._dirty = False
        cur_idx = next((i for i, x in enumerate(self._cur_entries) if x["entry_key"] == e["entry_key"]), 0)
        next_key = ""
        if cur_idx + 1 < len(self._cur_entries):
            next_key = self._cur_entries[cur_idx + 1]["entry_key"]
        elif cur_idx - 1 >= 0:
            next_key = self._cur_entries[cur_idx - 1]["entry_key"]

        res = self.model.delete_review_slot(
            e.get("project_name") or DEFAULT_PROJECT_NAME,
            e.get("stage") or GPT_STAGE_ASSETS,
            task_id=e.get("task_id") or "",
            image_paths=list(e.get("image_paths") or []),
            name=e.get("slot_label") or e.get("name") or "",
            insert_id=e.get("insert_id") or "",
        )
        if res.get("undo_token"):
            self._undo_stack.append(res["undo_token"])
        self._active_variant_by_key.pop(e["entry_key"], None)
        self._refresh_current_project_fast(preferred_selected_key=next_key, preserve_scroll=False)
        if self._selected_key and self._selected_key in self._cards_by_key:
            self._cards_by_key[self._selected_key].setFocus(Qt.FocusReason.OtherFocusReason)
        self._restore_view_scroll(scroll_state)
        slot_lbl = e.get("slot_label") or e.get("name") or ""
        if e.get("kind") == "insert":
            self.lbl_save_tip.setText(f"❌ 已删除补插占位「{slot_lbl}」（可点「↩️ 撤销删除」恢复）")
        else:
            moved_n = len(res.get("moved_files") or [])
            tail = f"，{moved_n} 张旧图已移入 已删除/" if moved_n else ""
            self.lbl_save_tip.setText(f"❌ 已删除占位任务「{slot_lbl}」{tail}（可点「↩️ 撤销删除」恢复）")
        self.review_changed.emit()
        return True

    def undo_last_delete(self) -> bool:
        """无损恢复最近一次删图、多图择一、删占位或删补插位操作。"""
        if not self._undo_stack:
            return False
        scroll_state = self._capture_view_scroll()
        self._flush_dirty_note()
        tok = self._undo_stack.pop()
        if tok.get("kind") == "delete_insert":
            slot = tok.get("slot") or {}
            pn = tok.get("project_name") or self._cur_project
            self.model.restore_review_insert_slot(
                pn,
                slot,
                index=tok.get("index"),
                task_snapshot=tok.get("task_snapshot"),
                task_index=tok.get("task_index"),
            )
            restored_key = f"insert::{slot.get('insert_id')}" if slot.get("insert_id") else ""
            if pn == self._cur_project:
                self._refresh_current_project_fast(
                    preferred_selected_key=restored_key,
                    preserve_scroll=True,
                    saved_scroll=scroll_state,
                )
            else:
                self.reload_all(preferred_project=self._cur_project, preserve_scroll=True, saved_scroll=scroll_state)
            self.lbl_save_tip.setText(f"↩️ 已恢复补插占位「{slot.get('slot_name') or '补插位'}」")
            self.review_changed.emit()
            return True

        res = self.model.restore_deleted_review_image(tok)
        pn = res.get("project_name") or self._cur_project
        tid = str(tok.get("task_id") or "").strip()
        pref_key = f"task::{tid}" if tid else ""
        if pn == self._cur_project:
            self._refresh_current_project_fast(
                preferred_selected_key=pref_key,
                preserve_scroll=True,
                saved_scroll=scroll_state,
            )
        else:
            self.reload_all(preferred_project=self._cur_project, preserve_scroll=True, saved_scroll=scroll_state)
        self.lbl_save_tip.setText(f"↩️ 已无损恢复「{tok.get('name') or '占位/图片'}」")
        self.review_changed.emit()
        return True

    def _on_card_context_menu(self, key: str, global_pos):
        e = next((x for x in self._cur_entries if x["entry_key"] == key), None)
        if not e:
            return
        can_insert = bool(self._cur_project and self._cur_project != DEFAULT_PROJECT_NAME)
        n_imgs = len(e.get("image_paths") or [])
        menu = QMenu(self)
        act_lightbox = None
        if e.get("kind") != "insert" and n_imgs > 0:
            act_lightbox = menu.addAction("🔍 查看高清大图")
        act_ins_before = menu.addAction("➕ 在此占位之前插入新占位")
        act_ins_after = menu.addAction("➕ 在此占位之后插入新占位")
        act_ins_before.setEnabled(can_insert)
        act_ins_after.setEnabled(can_insert)
        menu.addSeparator()
        act_keep_only = None
        act_del_img = None
        if e.get("kind") != "insert" and n_imgs >= 2:
            act_keep_only = menu.addAction(f"⭐ 仅保留当前图（删同占位其余 {n_imgs - 1} 张）")
        if e.get("kind") != "insert" and n_imgs >= 1:
            act_del_img = menu.addAction("🗑️ 删除当前图（保留空占位待重生成） (Del)")
        act_del_slot = menu.addAction("❌ 删除整个占位（移除此任务）" if e.get("kind") != "insert" else "❌ 删除此补插占位 (Del)")
        chosen = menu.exec(global_pos)
        if not chosen:
            return
        if act_lightbox is not None and chosen == act_lightbox:
            self._open_lightbox_for_selected()
        elif chosen == act_ins_before:
            self.insert_slot_after_entry(key, before=True)
        elif chosen == act_ins_after:
            self.insert_slot_after_entry(key, before=False)
        elif act_keep_only is not None and chosen == act_keep_only:
            self.keep_only_selected_variant()
        elif act_del_img is not None and chosen == act_del_img:
            self.delete_selected_entry()
        elif chosen == act_del_slot:
            self._delete_slot_by_key(key)

    def _open_selected_dir(self):
        e = self._selected_entry()
        if not e:
            return
        p = Path(str(e.get("image_path") or e.get("target_dir") or ""))
        d = p.parent if p.suffix else p
        if d.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def _update_selected_editor(self):
        e = self._selected_entry()
        if not e:
            self.lbl_item_info.setText("请点击上方任意占位格以检查、删图或填写备注")
            self.txt_prompt_prev.setPlainText("")
            self._suppress_note = True
            self.txt_note.setPlainText("")
            self._suppress_note = False
            self._dirty = False
            for b in (
                self.btn_lightbox,
                self.btn_approve,
                self.btn_rework,
                self.btn_pending,
                self.btn_save_note,
                self.btn_move_rework,
                self.btn_keep_only,
                self.btn_delete_entry,
                self.btn_delete_slot,
            ):
                b.setEnabled(False)
            return

        is_insert = (e.get("kind") == "insert")
        fps = list(e.get("image_paths") or [])
        n_imgs = len(fps)
        self.btn_delete_slot.setEnabled(True)
        self.btn_save_note.setEnabled(True)
        self.btn_lightbox.setEnabled(not is_insert and n_imgs > 0)
        self.btn_approve.setEnabled(not is_insert)
        self.btn_rework.setEnabled(not is_insert)
        self.btn_pending.setEnabled(not is_insert)
        self.btn_move_rework.setEnabled(not is_insert and n_imgs > 0)
        self.btn_keep_only.setEnabled(not is_insert and n_imgs >= 2)
        self.btn_keep_only.setVisible(not is_insert and n_imgs >= 2)
        self.btn_delete_entry.setEnabled(is_insert or n_imgs > 0)
        self.btn_delete_entry.setText("🗑️ 移除此插帧 (Del)" if is_insert else "🗑️ 删图·留占位 (Del)")
        self.btn_delete_slot.setText("❌ 移除补插占位" if is_insert else "❌ 删除占位")

        if is_insert:
            slot_lbl = str(e.get("slot_label") or e.get("name") or "补插")
            a_nm = str(e.get("after_name") or "").strip()
            b_nm = str(e.get("before_name") or "").strip()
            if a_nm and b_nm:
                pos_desc = f"插在「{a_nm}」与「{b_nm}」之间"
            elif a_nm:
                pos_desc = f"插在「{a_nm}」之后"
            elif b_nm:
                pos_desc = f"插在「{b_nm}」之前"
            else:
                pos_desc = "新增补插占位"
            self.lbl_item_info.setText(
                f"[➕ 补插占位 {slot_lbl}] {pos_desc} | 目标文件：{slot_lbl}.png | {GPT_STAGE_LABELS.get(e.get('stage') or '', '')}"
            )
            ctx_lines = []
            if e.get("after_image_path"):
                ctx_lines.append(f"前一帧 ({a_nm})：{e['after_image_path']}")
            if e.get("before_image_path"):
                ctx_lines.append(f"后一帧 ({b_nm})：{e['before_image_path']}")
            self.txt_prompt_prev.setPlainText("\n".join(ctx_lines) if ctx_lines else "（补插新占位参考前后相邻帧上下文）")
            self.txt_note.setPlaceholderText("填写希望在这里补插的新画面要求（如：增加一个过渡近景，角色停步回头看地上碎蛋）...")
            self._suppress_note = True
            self.txt_note.setPlainText(str(e.get("review_note") or ""))
            self._suppress_note = False
            self._dirty = False
            return

        is_rw_new = bool(e.get("is_reworked_new"))
        slot_lbl = str(e.get("slot_label") or e.get("name") or "")
        st_txt, _, _, _ = _review_badge_style(
            e.get("review_status") or "pending",
            bool(e.get("review_note")),
            is_reworked_new=is_rw_new,
            is_empty=(n_imgs == 0),
        )
        rw_new_tail = ""
        if is_rw_new:
            arch_cnt = int(e.get("rework_archive_count") or 0)
            last_rw = str(e.get("last_rework_note") or "").strip()
            rw_new_tail = f" | ✨ 返修新图(旧版{max(1, arch_cnt)}张)"
            if last_rw:
                rw_new_tail += f" · 上次改:{last_rw[:36]}"
        act_idx = max(0, min(max(0, n_imgs - 1), int(e.get("active_image_idx") or 0)))
        multi_tail = f" | 候选 {act_idx + 1}/{n_imgs}" if n_imgs >= 2 else ""
        raw_nm = str(e.get("raw_name") or "").strip()
        raw_tail = f" ({raw_nm})" if raw_nm and raw_nm != slot_lbl else ""
        self.lbl_item_info.setText(
            f"[{st_txt}] 占位 {slot_lbl}{raw_tail}{multi_tail} | {GPT_STAGE_LABELS.get(e.get('stage') or '', '')}{rw_new_tail} | "
            f"{e.get('image_path') or '（空占位待重生成）'}"
        )
        self.txt_prompt_prev.setPlainText(str(e.get("prompt") or ""))
        self.txt_note.setPlaceholderText("填写修改意见/备注（如：面部偏老不够柔和、盔甲雕花不够精致、桌上面包只留最后一块）...")
        self._suppress_note = True
        self.txt_note.setPlainText(str(e.get("review_note") or ""))
        self._suppress_note = False
        self._dirty = False

    def _style_project_note_box(self, has_note: bool):
        if not hasattr(self, "proj_note_box"):
            return
        if has_note:
            self.proj_note_box.setStyleSheet(
                "QGroupBox { border: 1.5px solid #F59E0B; border-radius: 6px; margin-top: 8px; "
                "background: #FFFBEB; font-weight: bold; color: #92400E; }"
                "QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 4px; }"
            )
        else:
            self.proj_note_box.setStyleSheet(
                "QGroupBox { border: 1px solid #CBD5E1; border-radius: 6px; margin-top: 8px; "
                "background: #F8FAFC; font-weight: bold; color: #334155; }"
                "QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 4px; }"
            )

    def _load_current_project_note_ui(self):
        if not hasattr(self, "txt_project_note"):
            return
        pn = self._cur_project
        can_edit = bool(pn and pn != DEFAULT_PROJECT_NAME)
        note = str(self._proj_notes.get(pn) or "").strip() if can_edit else ""
        self._suppress_project_note = True
        self.txt_project_note.setPlainText(note)
        self._suppress_project_note = False
        self._project_note_dirty = False
        self.txt_project_note.setEnabled(can_edit)
        self.btn_save_project_note.setEnabled(can_edit)
        self.btn_clear_project_note.setEnabled(can_edit and bool(note))
        if can_edit:
            short_pn = pn if len(pn) <= 18 else (pn[:16] + "…")
            self.proj_note_box.setTitle(f"🌐 总备注 · {short_pn}")
        else:
            self.proj_note_box.setTitle("🌐 本大任务总备注（请先选具体大任务）")
        self._style_project_note_box(bool(note))
        self.lbl_proj_note_tip.setText("")

    def _on_project_note_changed(self):
        if not self._suppress_project_note:
            self._project_note_dirty = True
            self.lbl_proj_note_tip.setText("")
            can_edit = bool(self._cur_project and self._cur_project != DEFAULT_PROJECT_NAME)
            has_txt = bool(self.txt_project_note.toPlainText().strip())
            self.btn_clear_project_note.setEnabled(can_edit and has_txt)

    def save_current_project_note(self, *, refresh_list: bool = True) -> bool:
        pn = self._cur_project
        if not pn or pn == DEFAULT_PROJECT_NAME:
            self._project_note_dirty = False
            return False
        note = self.txt_project_note.toPlainText().strip()
        self.model.set_project_review_note(pn, note)
        self._proj_notes[pn] = note
        self._project_note_dirty = False
        self._style_project_note_box(bool(note))
        self.btn_clear_project_note.setEnabled(bool(note))
        self.lbl_proj_note_tip.setText(
            "💾 总备注已保存至 gpt_review_notes.json" if note else "🧹 已清空本大任务总备注"
        )
        if refresh_list:
            scroll_state = self._capture_view_scroll()
            kept = self._update_current_project_list_item_inplace()
            if not kept:
                self._populate_projects_list(preferred_project=pn, preserve_scroll=True, saved_scroll=scroll_state)
            else:
                self._refresh_global_summary()
        self.review_changed.emit()
        return True

    def clear_current_project_note(self):
        if not self._cur_project or self._cur_project == DEFAULT_PROJECT_NAME:
            return
        self._suppress_project_note = True
        self.txt_project_note.setPlainText("")
        self._suppress_project_note = False
        self.save_current_project_note(refresh_list=True)

    def _on_note_text_changed(self):
        if not self._suppress_note:
            self._dirty = True
            self.lbl_save_tip.setText("")

    def _flush_dirty_note(self, *, refresh_list: bool = True):
        if self._dirty:
            self.save_current_note(refresh_list=refresh_list)
        if self._project_note_dirty:
            self.save_current_project_note(refresh_list=refresh_list)

    def save_current_note(self, _checked: bool = False, *, refresh_list: bool = True):
        e = self._selected_entry()
        if not e:
            self._dirty = False
            return
        note = self.txt_note.toPlainText().strip()
        if e.get("kind") == "insert":
            upd = self.model.update_review_insert_slot(e["project_name"], e["insert_id"], note=note)
            if upd:
                e["review_note"] = upd["note"]
            self._dirty = False
            self.lbl_save_tip.setText("💾 补插占位备注已保存至 gpt_review_notes.json")
            if refresh_list:
                self._sync_after_entry_mutation(e, refresh_editor=False)
            self.review_changed.emit()
            return
        if e.get("task_id"):
            upd = self.model.set_task_review(e["task_id"], review_note=note)
            if upd:
                e["review_status"] = upd["review_status"]
                e["review_note"] = upd["review_note"]
        elif e.get("image_path"):
            upd = self.model.set_disk_image_review(e["project_name"], e["stage"], e["image_path"], review_note=note)
            e["review_status"] = upd["review_status"]
            e["review_note"] = upd["review_note"]
        self._dirty = False
        self.lbl_save_tip.setText("💾 已保存至 gpt_review_notes.json")
        if refresh_list:
            self._sync_after_entry_mutation(e, refresh_editor=False)
        self.review_changed.emit()

    def _apply_status(self, new_st: str):
        e = self._selected_entry()
        if not e or e.get("kind") == "insert":
            return
        note = self.txt_note.toPlainText().strip()
        if e.get("task_id"):
            upd = self.model.set_task_review(e["task_id"], review_status=new_st, review_note=note)
            if upd:
                e["review_status"] = upd["review_status"]
                e["review_note"] = upd["review_note"]
        elif e.get("image_path"):
            upd = self.model.set_disk_image_review(
                e["project_name"], e["stage"], e["image_path"], review_status=new_st, review_note=note
            )
            e["review_status"] = upd["review_status"]
            e["review_note"] = upd["review_note"]
        if new_st == "approved":
            e["is_reworked_new"] = False
        self._dirty = False
        self._sync_after_entry_mutation(e, refresh_editor=True)
        self.review_changed.emit()

    def rework_current_entry(self):
        e = self._selected_entry()
        if not e or e.get("kind") == "insert":
            return
        scroll_state = self._capture_view_scroll()
        self._flush_dirty_note()
        if e.get("task_id"):
            res = self.model.rework_task(e["task_id"], clear_review_note=False)
            cnt = len(res.get("archived_files") or [])
        elif e.get("image_path"):
            res = self.model.rework_disk_image(e["project_name"], e["stage"], e["image_path"], clear_review_note=False)
            cnt = 1 if res.get("archived_file") else 0
        else:
            cnt = 0
        self.review_changed.emit()
        self.reload_all(preferred_project=self._cur_project, preserve_scroll=True, saved_scroll=scroll_state)
        QMessageBox.information(
            self,
            "已移入返修目录",
            f"已将 {cnt} 张旧图移入同目录 `返修/` 文件夹，原占位已空出待重生成。",
        )

    def on_submit_ai_rework(self):
        self._flush_dirty_note()
        if self.agy_runner is None:
            QMessageBox.information(self, "提示", "Antigravity AI 引擎未就绪。")
            return
        if not self._cur_project:
            QMessageBox.information(self, "提示", "请先选中一个大任务。")
            return
        from services.agy_stage_prompts import STAGE_REWORK_ASSETS, STAGE_REWORK_KEYFRAMES

        stage_filter = self._cur_stage or GPT_STAGE_ASSETS
        stage_cn = "关键帧" if stage_filter == GPT_STAGE_KEYFRAMES else "资产库"
        brief = self.model.build_review_brief(project_name=self._cur_project, stage=stage_filter)
        if int(brief.get("count") or 0) <= 0:
            QMessageBox.information(
                self,
                "无需 AI 返修",
                f"当前大任务「{self._cur_project}」在「{stage_cn}」阶段未填写用户返修备注（单图备注 / 需返修标记 / 补插占位 / 大任务总备注），"
                "无需提交 AI 队列，已自动跳过。",
            )
            return

        ai_stage = STAGE_REWORK_KEYFRAMES if stage_filter == GPT_STAGE_KEYFRAMES else STAGE_REWORK_ASSETS
        proj_dir = str(self.model.get_project_dir(self._cur_project))
        try:
            job = self.agy_runner.submit_stage(
                ai_stage,
                self._cur_project,
                project_dir=proj_dir,
                context={
                    "project_name": self._cur_project,
                    "project_dir": proj_dir,
                    "projects_root_dir": str(self.model.projects_root_dir or ""),
                    "intake": self.model.load_project_intake(self._cur_project),
                },
            )
            self.lbl_save_tip.setText(f"🤖 已提交 AI 自动返修 ({job['stage_short']})，可在顶部「🤖 AI引擎」查看实时进度")
            QMessageBox.information(
                self,
                "已提交 AI 自动返修",
                f"已将大任务「{self._cur_project}」加入 Antigravity 后台队列（{job['stage_label']}）。\n"
                "返修完成后桌面列表将自动热刷新。",
            )
        except Exception as e:
            QMessageBox.warning(self, "提交 AI 返修失败", str(e))

    def on_copy_current_brief(self):
        self._flush_dirty_note()
        if not self._cur_project:
            QMessageBox.information(self, "提示", "请先选中一个大任务。")
            return
        brief = self.model.build_review_brief(project_name=self._cur_project, stage=self._cur_stage)
        cb = QGuiApplication.clipboard()
        if cb:
            cb.setText(brief["ai_rework_brief"])
        if brief["count"] == 0:
            QMessageBox.information(self, "提示", f"大任务「{self._cur_project}」在当前筛选下没有总备注、待返修图或补插占位。")
        else:
            parts = []
            if brief.get("project_note_count"):
                parts.append("大任务总备注")
            if brief.get("rework_count"):
                parts.append(f"返修 {brief['rework_count']} 项")
            if brief.get("insert_count"):
                parts.append(f"补插新占位 {brief['insert_count']} 处")
            QMessageBox.information(
                self,
                "已复制返修指令",
                f"已复制「{self._cur_project}」{' + '.join(parts)} 的 AI 返修指令到剪贴板！",
            )

    def on_copy_all_brief(self):
        self._flush_dirty_note()
        brief = self.model.build_review_brief(project_name="", stage=self._cur_stage)
        cb = QGuiApplication.clipboard()
        if cb:
            cb.setText(brief["ai_rework_brief"])
        if brief["count"] == 0:
            QMessageBox.information(self, "提示", "所有大任务当前均没有大任务总备注、标记「需返修」/填写修改备注或「＋ 补插新占位」的条目。")
        else:
            parts = []
            if brief.get("project_note_count"):
                parts.append(f"总备注 {brief['project_note_count']} 个")
            if brief.get("rework_count"):
                parts.append(f"返修 {brief['rework_count']} 张")
            if brief.get("insert_count"):
                parts.append(f"补插新占位 {brief['insert_count']} 处")
            QMessageBox.information(
                self,
                "已聚合复制全部返修指令",
                f"已聚合 {brief['projects_count']} 个大任务（{' + '.join(parts)}）的 AI 指令至剪贴板！",
            )

    def done(self, r: int):
        self._flush_dirty_note(refresh_list=False)
        super().done(r)

    def closeEvent(self, event):
        self._flush_dirty_note(refresh_list=False)
        super().closeEvent(event)
