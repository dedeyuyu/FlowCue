# -*- coding: utf-8 -*-
"""
📚 创作图鉴工作台 (CreativeAtlasTabWidget) — Reference Option ② (Hero + 虚拟化精选卡片流).

设计特性：
1. 首置路径门禁：若尚未配置 `atlas_root_dir`，呈现双模高级感引导卡片与一键配置跳转。
2. Option ② 视觉布局（对齐「Agra Explorer」宽屏构图）：
   - 左侧 58%：全出血圆角 Hero 主视觉卡（异步高清封面 + 多段暗角遮罩 + CLI ID/短别名胶囊 +
     底部悬浮毛玻璃操作条）+ 只读结构化知识卡片（AI 核心原则 / 提示词骨架一键复制 / 避坑禁忌 / 多图灯箱）。
   - 右侧 42%：虚拟化 60fps「精选图鉴」卡片流（支持 列表流 ↔ 海报墙 一键切换）+ 底部「CLI / AI 配方篮」。
3. CLI / AI 选卡最高优先级：
   - 支持「AI 首选 (`pinned`)」星标置顶、短别名 `#cli_alias`、一键复制 `flowcue_get_atlas_card(...)` /
     多卡 CLI 选卡指令与 JSON 配方。
4. 100% 保留原有 `stacked` / `model` / `btn_go_settings` / `edt_search` / `combo_stage_filter` /
   `reload_atlas` / 导入导出 / AI 投喂提炼 (`AtlasDistillDialog`) 等公共接口。
"""

from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import QModelIndex, QRectF, QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from models.creative_atlas_model import (
    ATLAS_STAGE_LABELS,
    ATLAS_TARGET_STAGES,
    CreativeAtlasModel,
    DUET_ATLAS_CATEGORY_IDS,
    IMAGE_EXTS,
    STORY_ATLAS_CATEGORY_IDS,
)
from services.agy_stage_prompts import STAGE_DISTILL_ATLAS_CARD
from services.perf_runtime import CoalescedInvoker
from services.svg_icons import strip_leading_emoji, svg_icon
from services.theme_manager import ThemeManager
from services.theme_tokens import RADII, TYPOGRAPHY, apply_widget_role, get_tokens
from services.thumb_cache import get_async_thumb_loader, load_scaled_pixmap_cached
from views.virtual_card_view import (
    CuratedCardDelegate,
    VirtualCardListModel,
    configure_virtual_card_list_view,
)

_RGBA_RE = re.compile(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([0-9.]+)\s*)?\)", re.I)


def _qcolor(val: str) -> QColor:
    s = str(val or "").strip()
    m = _RGBA_RE.match(s)
    if m:
        r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
        a_raw = m.group(4)
        a = int(round(float(a_raw) * 255)) if (a_raw is not None and float(a_raw) <= 1.0) else (int(float(a_raw)) if a_raw is not None else 255)
        return QColor(r, g, b, max(0, min(255, a)))
    return QColor(s)


def _copy_to_clipboard(text: str) -> None:
    cb = QGuiApplication.clipboard()
    if cb is not None:
        cb.setText(str(text or ""))


class AtlasDistillDialog(QDialog):
    """投喂参考图/视频/文本，交由 Antigravity AI 提炼并自动调用 MCP 存入创作图鉴。"""

    def __init__(self, atlas_model: CreativeAtlasModel, parent=None):
        super().__init__(parent)
        self.atlas_model = atlas_model
        self._attached_paths: list[str] = []
        self.setWindowTitle("AI 投喂参考 · 自动提炼入库 · 创作图鉴")
        self.setMinimumSize(560, 490)
        self._init_ui()

    def _init_ui(self):
        mode = ThemeManager.get_mode()
        t = get_tokens(mode)
        self.setStyleSheet(
            f"""
            /* FlowCue Tokenized */
            QDialog {{
                background-color: {t["bg_surface"]};
                color: {t["text_primary"]};
            }}
            QLabel {{ color: {t["text_primary"]}; }}
            QLabel#distill_tip {{
                background-color: {t["accent_ai_soft"]};
                color: {t["accent_ai_fg"]};
                border: 1px solid {t["border_ai"]};
                border-radius: {RADII["md"]}px;
                padding: 10px 12px;
                font-size: {TYPOGRAPHY["sm"]}px;
            }}
            """
        )

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(12)

        tip = QLabel(
            "放入爆款参考片段、图片、链接或导演分析笔记，AI 会提炼可复用核心原理、避坑清单与提示词骨架，"
            "并调用 MCP `flowcue_save_atlas_card` 自动建卡入库。"
        )
        tip.setObjectName("distill_tip")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        form = QFormLayout()
        form.setSpacing(10)
        self.combo_cat = QComboBox()
        self.combo_cat.addItem("自动识别并拆解全部适用板块（推荐）", "auto")
        for c in self.atlas_model.list_categories():
            self.combo_cat.addItem(strip_leading_emoji(c["name"]), c["id"])
        form.addRow("目标板块：", self.combo_cat)

        self.edt_ref_url = QLineEdit()
        self.edt_ref_url.setPlaceholderText("粘贴视频链接（抖音/TikTok/YouTube/IG/FB/Drive），可仅填链接一键下载抽帧建卡")
        form.addRow("参考视频链接：", self.edt_ref_url)

        self.edt_title_hint = QLineEdit()
        self.edt_title_hint.setPlaceholderText("可选：希望 AI 命名的主题，如「悬疑三秒强钩子开场」")
        form.addRow("主题提示：", self.edt_title_hint)

        self.txt_ref_notes = QPlainTextEdit()
        self.txt_ref_notes.setPlaceholderText("可选：粘贴导演分析笔记、运镜要点、色彩风格要求或额外补充说明...")
        self.txt_ref_notes.setMinimumHeight(130)
        form.addRow("参考素材/说明：", self.txt_ref_notes)

        attach_row = QHBoxLayout()
        btn_add_files = QPushButton("选择参考图片 / 视频...")
        btn_add_files.setIcon(svg_icon("plus", color=t["text_primary"], size=13, mode=mode))
        apply_widget_role(btn_add_files, variant="secondary", size="sm")
        btn_add_files.clicked.connect(self._pick_files)
        attach_row.addWidget(btn_add_files)
        self.lbl_files = QLabel("未附带本地图片/视频")
        apply_widget_role(self.lbl_files, role="muted")
        attach_row.addWidget(self.lbl_files, stretch=1)
        form.addRow("本地多媒体：", attach_row)
        lay.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = btns.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setText("提交 AI 提炼建卡")
        apply_widget_role(ok_btn, variant="ai")
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _pick_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "选择参考图片或视频",
            "",
            "Media (*.png *.jpg *.jpeg *.webp *.mp4 *.mov *.mkv)",
        )
        if files:
            self._attached_paths.extend(files)
            names = [Path(f).name for f in self._attached_paths]
            self.lbl_files.setText(f"已选 {len(names)} 个: " + ", ".join(names[:3]) + ("..." if len(names) > 3 else ""))

    def _on_ok(self):
        if (
            not self.edt_ref_url.text().strip()
            and not self.txt_ref_notes.toPlainText().strip()
            and not self._attached_paths
        ):
            QMessageBox.warning(self, "内容为空", "请至少填写参考视频链接、参考说明或选择一个本地图片/视频。")
            return
        self.accept()

    def payload(self) -> dict:
        return {
            "category": str(self.combo_cat.currentData() or "auto"),
            "ref_url": self.edt_ref_url.text().strip(),
            "title_hint": self.edt_title_hint.text().strip(),
            "notes": self.txt_ref_notes.toPlainText().strip(),
            "media_paths": list(self._attached_paths),
        }


class AtlasCardEditorDialog(QDialog):
    """按需打开的结构化方法论卡牌编辑器，保持主浏览画廊极致干净。"""

    def __init__(
        self,
        atlas_model: CreativeAtlasModel,
        *,
        card_data: Optional[dict[str, Any]] = None,
        default_category: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self.atlas_model = atlas_model
        self._card = dict(card_data or {})
        self._is_new = not bool(self._card.get("id"))
        self._card_id = str(self._card.get("id") or f"card_{uuid.uuid4().hex[:8]}")
        self._default_category = str(default_category or self._card.get("category") or "plot")
        self._media_paths: list[str] = list(self._card.get("media_abs_paths") or [])
        self.saved_card: Optional[dict[str, Any]] = None

        self.setWindowTitle("新建图鉴卡牌" if self._is_new else f"编辑图鉴 · {self._card.get('title') or ''}")
        self.setMinimumSize(680, 620)
        self._init_ui()
        self._load_initial()

    def _init_ui(self):
        mode = ThemeManager.get_mode()
        t = get_tokens(mode)
        self.setStyleSheet(
            f"""
            /* FlowCue Tokenized */
            QDialog {{
                background-color: {t["bg_surface"]};
                color: {t["text_primary"]};
            }}
            QLabel {{ color: {t["text_primary"]}; font-size: {TYPOGRAPHY["sm"]}px; }}
            """
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(9)

        self.edt_title = QLineEdit()
        self.edt_title.setPlaceholderText("例如：越肩显屏反打三段切 / 黄金三秒声响破局")
        form.addRow("卡牌标题：", self.edt_title)

        top_meta = QHBoxLayout()
        self.combo_cat = QComboBox()
        for c in self.atlas_model.list_categories():
            self.combo_cat.addItem(strip_leading_emoji(c["name"]), c["id"])
        top_meta.addWidget(self.combo_cat, 2)

        self.edt_cli_alias = QLineEdit()
        self.edt_cli_alias.setPlaceholderText("CLI 短别名（如 hook-3s，供 AI 直接调用）")
        top_meta.addWidget(self.edt_cli_alias, 2)

        self.chk_pinned = QCheckBox("设为 AI 首选置顶")
        top_meta.addWidget(self.chk_pinned)
        form.addRow("板块与 CLI：", top_meta)

        self.edt_tags = QLineEdit()
        self.edt_tags.setPlaceholderText("逗号分隔风格标签，如：悬疑, 越肩, RAW特写")
        form.addRow("风格标签：", self.edt_tags)

        self.edt_source_url = QLineEdit()
        self.edt_source_url.setPlaceholderText("可选：原始参考视频/网页链接（便于一键回看原片）")
        form.addRow("参考原片链接：", self.edt_source_url)

        st_row = QHBoxLayout()
        self._stage_chks: dict[str, QCheckBox] = {}
        for st in ATLAS_TARGET_STAGES:
            cb = QCheckBox(ATLAS_STAGE_LABELS.get(st, st))
            self._stage_chks[st] = cb
            st_row.addWidget(cb)
        st_row.addStretch(1)
        form.addRow("作用阶段：", st_row)

        self.edt_summary = QLineEdit()
        self.edt_summary.setPlaceholderText("一句话概括视觉效果或核心适用场景...")
        form.addRow("效果摘要：", self.edt_summary)

        self.txt_principles = QPlainTextEdit()
        self.txt_principles.setMaximumHeight(95)
        self.txt_principles.setPlaceholderText("提炼给 AI 的核心制作原则、机位/光线/节奏规律...")
        form.addRow("AI 核心原则：", self.txt_principles)

        self.txt_blueprint = QPlainTextEdit()
        self.txt_blueprint.setMaximumHeight(105)
        self.txt_blueprint.setPlaceholderText("可直接复制或注入到分镜/提示词中的英语或结构化骨架...")
        form.addRow("提示词骨架：", self.txt_blueprint)

        self.txt_pitfalls = QPlainTextEdit()
        self.txt_pitfalls.setMaximumHeight(70)
        self.txt_pitfalls.setPlaceholderText("每行一条避坑禁忌...")
        form.addRow("避坑禁忌：", self.txt_pitfalls)
        root.addLayout(form)

        m_hdr = QHBoxLayout()
        m_lbl = QLabel("参考图 / 视频素材（首张图自动作为封面）")
        apply_widget_role(m_lbl, role="title")
        m_hdr.addWidget(m_lbl)
        m_hdr.addStretch(1)
        self.btn_add_media = QPushButton("添加素材")
        self.btn_add_media.setIcon(svg_icon("plus", color=t["text_primary"], size=13, mode=mode))
        apply_widget_role(self.btn_add_media, variant="secondary", size="sm")
        self.btn_add_media.clicked.connect(self._pick_media)
        m_hdr.addWidget(self.btn_add_media)
        root.addLayout(m_hdr)

        self.list_media = QListWidget()
        self.list_media.setMaximumHeight(88)
        self.list_media.setViewMode(QListWidget.ViewMode.IconMode)
        self.list_media.setFlow(QListWidget.Flow.LeftToRight)
        self.list_media.setWrapping(False)
        self.list_media.setIconSize(QSize(56, 56))
        root.addWidget(self.list_media)

        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_cancel = QPushButton("取消")
        apply_widget_role(btn_cancel, variant="ghost")
        btn_cancel.clicked.connect(self.reject)
        foot.addWidget(btn_cancel)

        btn_save = QPushButton("保存卡牌")
        btn_save.setIcon(svg_icon("check_text", color=t["accent_primary_fg"], size=14, mode=mode))
        apply_widget_role(btn_save, variant="primary")
        btn_save.clicked.connect(self.save_and_accept)
        foot.addWidget(btn_save)
        root.addLayout(foot)

    def _load_initial(self):
        self.edt_title.setText(str(self._card.get("title") or ""))
        idx = self.combo_cat.findData(self._default_category)
        if idx >= 0:
            self.combo_cat.setCurrentIndex(idx)
        self.edt_cli_alias.setText(str(self._card.get("cli_alias") or ""))
        self.chk_pinned.setChecked(bool(self._card.get("pinned", False)))
        self.edt_tags.setText(", ".join(self._card.get("tags") or []))
        self.edt_source_url.setText(str(self._card.get("source_url") or ""))
        st_set = set(self._card.get("target_stages") or (["keyframes"] if self._is_new else []))
        for st, cb in self._stage_chks.items():
            cb.setChecked(st in st_set)
        self.edt_summary.setText(str(self._card.get("summary") or ""))
        self.txt_principles.setPlainText(str(self._card.get("core_principles") or ""))
        self.txt_blueprint.setPlainText(str(self._card.get("prompt_blueprint") or ""))
        self.txt_pitfalls.setPlainText("\n".join(self._card.get("pitfalls") or []))
        self._refresh_media_list()

    def _refresh_media_list(self):
        self.list_media.clear()
        for mp in self._media_paths:
            p = Path(mp)
            it = QListWidgetItem(p.name)
            it.setData(Qt.ItemDataRole.UserRole, mp)
            if p.suffix.lower() in IMAGE_EXTS and p.is_file():
                pix = load_scaled_pixmap_cached(p, 96, 96)
                if not pix.isNull():
                    it.setIcon(QIcon(pix))
            self.list_media.addItem(it)

    def _pick_media(self):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "添加参考图片或视频到图鉴卡牌",
            "",
            "Media (*.png *.jpg *.jpeg *.webp *.bmp *.mp4 *.mov *.mkv)",
        )
        if files:
            self._media_paths.extend(files)
            self._refresh_media_list()

    def save_and_accept(self) -> bool:
        title = self.edt_title.text().strip()
        if not title:
            QMessageBox.warning(self, "提示", "请先填写卡牌标题。")
            return False
        stages = [st for st, cb in self._stage_chks.items() if cb.isChecked()]
        tags = [t.strip() for t in self.edt_tags.text().replace("，", ",").split(",") if t.strip()]
        pitfalls = [line.strip() for line in self.txt_pitfalls.toPlainText().splitlines() if line.strip()]
        alias = self.edt_cli_alias.text().strip().lstrip("#")
        saved = self.atlas_model.save_card(
            {
                "id": self._card_id,
                "title": title,
                "category": str(self.combo_cat.currentData() or "plot"),
                "cli_alias": alias,
                "pinned": bool(self.chk_pinned.isChecked()),
                "tags": tags,
                "source_url": self.edt_source_url.text().strip(),
                "target_stages": stages,
                "summary": self.edt_summary.text().strip(),
                "core_principles": self.txt_principles.toPlainText().strip(),
                "prompt_blueprint": self.txt_blueprint.toPlainText().strip(),
                "pitfalls": pitfalls,
            },
            attach_media_paths=self._media_paths,
        )
        self.saved_card = saved
        self.accept()
        return True


class AtlasMediaSlideshowDialog(QDialog):
    """支持上一张/下一张、键盘左右切换、自动轮播与底部胶片条预览的图鉴素材幻灯片浏览器。"""

    def __init__(
        self,
        image_paths: list[str],
        *,
        start_index: int = 0,
        card_title: str = "",
        source_url: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self._paths: list[str] = [str(p) for p in (image_paths or []) if p and Path(p).is_file()]
        self._index: int = max(0, min(int(start_index or 0), max(0, len(self._paths) - 1)))
        self._card_title: str = str(card_title or "图鉴素材幻灯片").strip()
        self._source_url: str = str(source_url or "").strip()
        self._current_pix: Optional[QPixmap] = None
        self._timer = QTimer(self)
        self._timer.setInterval(2500)
        self._timer.timeout.connect(self.next_slide)

        self.setWindowTitle(f"素材幻灯片 · {self._card_title}")
        self.resize(960, 720)
        self.setMinimumSize(680, 520)
        self._init_ui()
        if self._paths:
            self._populate_filmstrip()
            self.show_index(self._index)

    def _init_ui(self) -> None:
        mode = ThemeManager.get_mode()
        t = get_tokens(mode)
        self.setStyleSheet(
            f"""
            /* FlowCue Tokenized */
            QDialog {{
                background-color: {t["bg_surface"]};
                color: {t["text_primary"]};
            }}
            QLabel#slideshow_stage {{
                background-color: #090D16;
                border: 1px solid {t["border_default"]};
                border-radius: {RADII["lg"]}px;
            }}
            QListWidget#slideshow_filmstrip {{
                background-color: {t["bg_card"]};
                border: 1px solid {t["border_subtle"]};
                border-radius: {RADII["md"]}px;
            }}
            """
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.lbl_title = QLabel(self._card_title)
        apply_widget_role(self.lbl_title, role="title")
        hdr.addWidget(self.lbl_title)

        self.lbl_counter = QLabel("0 / 0")
        apply_widget_role(self.lbl_counter, badge="ai")
        hdr.addWidget(self.lbl_counter)

        self.lbl_filename = QLabel("")
        apply_widget_role(self.lbl_filename, role="muted")
        hdr.addWidget(self.lbl_filename, stretch=1)

        self.btn_autoplay = QPushButton("自动轮播")
        self.btn_autoplay.setCheckable(True)
        self.btn_autoplay.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_widget_role(self.btn_autoplay, variant="secondary", size="sm")
        self.btn_autoplay.toggled.connect(self.toggle_autoplay)
        hdr.addWidget(self.btn_autoplay)

        if self._source_url:
            self.btn_open_url = QPushButton("打开原片链接")
            self.btn_open_url.setCursor(Qt.CursorShape.PointingHandCursor)
            apply_widget_role(self.btn_open_url, variant="mcp", size="sm")
            self.btn_open_url.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self._source_url)))
            hdr.addWidget(self.btn_open_url)
        root.addLayout(hdr)

        stage_row = QHBoxLayout()
        stage_row.setSpacing(8)
        self.btn_prev = QPushButton("◀")
        self.btn_prev.setFixedSize(40, 88)
        self.btn_prev.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_prev.setToolTip("上一张 (←)")
        apply_widget_role(self.btn_prev, variant="secondary", size="sm")
        self.btn_prev.clicked.connect(self.prev_slide)
        stage_row.addWidget(self.btn_prev)

        self.lbl_stage = QLabel("暂无可预览的图片素材")
        self.lbl_stage.setObjectName("slideshow_stage")
        self.lbl_stage.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_stage.setMinimumSize(520, 380)
        self.lbl_stage.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        stage_row.addWidget(self.lbl_stage, stretch=1)

        self.btn_next = QPushButton("▶")
        self.btn_next.setFixedSize(40, 88)
        self.btn_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_next.setToolTip("下一张 (→)")
        apply_widget_role(self.btn_next, variant="secondary", size="sm")
        self.btn_next.clicked.connect(self.next_slide)
        stage_row.addWidget(self.btn_next)
        root.addLayout(stage_row, stretch=1)

        self.list_filmstrip = QListWidget()
        self.list_filmstrip.setObjectName("slideshow_filmstrip")
        self.list_filmstrip.setFixedHeight(86)
        self.list_filmstrip.setViewMode(QListWidget.ViewMode.IconMode)
        self.list_filmstrip.setFlow(QListWidget.Flow.LeftToRight)
        self.list_filmstrip.setWrapping(False)
        self.list_filmstrip.setIconSize(QSize(64, 48))
        self.list_filmstrip.setSpacing(6)
        self.list_filmstrip.currentRowChanged.connect(self._on_filmstrip_row_changed)
        root.addWidget(self.list_filmstrip)

    def _populate_filmstrip(self) -> None:
        self.list_filmstrip.blockSignals(True)
        self.list_filmstrip.clear()
        for idx, mp in enumerate(self._paths):
            p = Path(mp)
            it = QListWidgetItem(f"{idx + 1}. {p.stem[:14]}")
            it.setData(Qt.ItemDataRole.UserRole, mp)
            pix = load_scaled_pixmap_cached(p, 128, 96)
            if not pix.isNull():
                it.setIcon(QIcon(pix))
            self.list_filmstrip.addItem(it)
        self.list_filmstrip.blockSignals(False)

    def _on_filmstrip_row_changed(self, row: int) -> None:
        if 0 <= row < len(self._paths) and row != self._index:
            self.show_index(row)

    def _render_stage_pixmap(self) -> None:
        if self._current_pix is None or self._current_pix.isNull():
            return
        avail = self.lbl_stage.size()
        tw = max(320, avail.width() - 16)
        th = max(240, avail.height() - 16)
        self.lbl_stage.setPixmap(
            self._current_pix.scaled(
                tw,
                th,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def show_index(self, idx: int) -> None:
        if not self._paths:
            self.lbl_counter.setText("0 / 0")
            self.btn_prev.setEnabled(False)
            self.btn_next.setEnabled(False)
            return
        n = len(self._paths)
        self._index = idx % n
        p = Path(self._paths[self._index])
        self._current_pix = QPixmap(str(p))
        self._render_stage_pixmap()
        self.lbl_counter.setText(f"{self._index + 1} / {n}")
        self.lbl_filename.setText(p.name)
        self.btn_prev.setEnabled(n > 1)
        self.btn_next.setEnabled(n > 1)
        self.list_filmstrip.blockSignals(True)
        self.list_filmstrip.setCurrentRow(self._index)
        self.list_filmstrip.blockSignals(False)

    def next_slide(self) -> None:
        if self._paths:
            self.show_index(self._index + 1)

    def prev_slide(self) -> None:
        if self._paths:
            self.show_index(self._index - 1)

    def toggle_autoplay(self, checked: bool) -> None:
        if checked and len(self._paths) > 1:
            self._timer.start()
            self.btn_autoplay.setText("暂停轮播")
        else:
            self._timer.stop()
            if self.btn_autoplay.isChecked():
                self.btn_autoplay.setChecked(False)
            self.btn_autoplay.setText("自动轮播")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._render_stage_pixmap()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key.Key_Left:
            self.prev_slide()
            return
        if key == Qt.Key.Key_Right:
            self.next_slide()
            return
        if key == Qt.Key.Key_Space:
            self.btn_autoplay.toggle()
            return
        if key == Qt.Key.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)


class AtlasHeroCardWidget(QFrame):
    """Reference Image 4 (`Agra Explorer`) Left Large Hero Showcase Card with QPainter Cover & Frosted Dock."""

    pin_toggled = pyqtSignal(bool)
    recipe_toggled = pyqtSignal(bool)
    copy_cli_requested = pyqtSignal()
    edit_requested = pyqtSignal()
    delete_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("atlas_hero_card")
        self.setMinimumHeight(244)
        self.setMaximumHeight(272)
        self._card: Optional[dict[str, Any]] = None
        self._cat_label: str = ""
        self._cover_pix: Optional[QPixmap] = None
        self._cover_gen = 0
        self._in_recipe = False

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(6)
        root.addStretch(1)

        # Bottom frosted glass action dock inside hero card (fixed 42px reserved so painted text never collides)
        self.hero_action_dock = QFrame()
        self.hero_action_dock.setObjectName("hero_action_dock")
        self.hero_action_dock.setFixedHeight(42)
        dock_l = QHBoxLayout(self.hero_action_dock)
        dock_l.setContentsMargins(8, 5, 8, 5)
        dock_l.setSpacing(6)

        self.btn_hero_pin = QPushButton("AI 首选")
        self.btn_hero_pin.setObjectName("btn_hero_pin")
        self.btn_hero_pin.setCheckable(True)
        self.btn_hero_pin.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hero_pin.clicked.connect(lambda checked: self.pin_toggled.emit(bool(checked)))
        dock_l.addWidget(self.btn_hero_pin)

        self.btn_hero_recipe = QPushButton("加入配方")
        self.btn_hero_recipe.setObjectName("btn_hero_recipe")
        self.btn_hero_recipe.setCheckable(True)
        self.btn_hero_recipe.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hero_recipe.clicked.connect(lambda checked: self.recipe_toggled.emit(bool(checked)))
        dock_l.addWidget(self.btn_hero_recipe)

        self.btn_hero_copy_cli = QPushButton("复制 CLI")
        self.btn_hero_copy_cli.setObjectName("btn_hero_copy_cli")
        self.btn_hero_copy_cli.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hero_copy_cli.clicked.connect(lambda: self.copy_cli_requested.emit())
        dock_l.addWidget(self.btn_hero_copy_cli)

        dock_l.addStretch(1)

        self.btn_hero_edit = QPushButton("编辑")
        self.btn_hero_edit.setObjectName("btn_hero_edit")
        self.btn_hero_edit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hero_edit.clicked.connect(lambda: self.edit_requested.emit())
        dock_l.addWidget(self.btn_hero_edit)

        self.btn_hero_delete = QPushButton("删除")
        self.btn_hero_delete.setObjectName("btn_hero_delete")
        self.btn_hero_delete.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hero_delete.clicked.connect(lambda: self.delete_requested.emit())
        dock_l.addWidget(self.btn_hero_delete)

        root.addWidget(self.hero_action_dock)
        self.refresh_theme()

    def refresh_theme(self) -> None:
        mode = ThemeManager.get_mode()
        t = get_tokens(mode)
        self.hero_action_dock.setStyleSheet(
            f"""
            /* FlowCue Tokenized */
            QFrame#hero_action_dock {{
                background-color: rgba(12, 16, 28, 0.78);
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: {RADII["lg"]}px;
            }}
            QFrame#hero_action_dock QPushButton {{
                background-color: rgba(255, 255, 255, 0.08);
                color: #F8FAFC;
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: {RADII["md"]}px;
                padding: 4px 10px;
                font-size: 11px;
                font-weight: 600;
            }}
            QFrame#hero_action_dock QPushButton:hover {{
                background-color: rgba(255, 255, 255, 0.16);
            }}
            QFrame#hero_action_dock QPushButton:checked {{
                background-color: {t["accent_ai"]};
                border: 1px solid #A5B4FC;
                color: #FFFFFF;
            }}
            QFrame#hero_action_dock QPushButton#btn_hero_recipe:checked {{
                background-color: {t["accent_primary"]};
                border: 1px solid #93C5FD;
                color: #FFFFFF;
            }}
            QFrame#hero_action_dock QPushButton#btn_hero_delete:hover {{
                background-color: rgba(239, 68, 68, 0.72);
                border: 1px solid #FCA5A5;
            }}
            """
        )
        self.btn_hero_pin.setIcon(svg_icon("star", color="#FDE047" if self.btn_hero_pin.isChecked() else "#E2E8F0", size=13, mode="dark"))
        self.btn_hero_recipe.setIcon(svg_icon("bookmark", color="#FFFFFF" if self.btn_hero_recipe.isChecked() else "#E2E8F0", size=13, mode="dark"))
        self.btn_hero_copy_cli.setIcon(svg_icon("terminal", color="#67E8F9", size=13, mode="dark"))
        self.btn_hero_edit.setIcon(svg_icon("edit_pencil", color="#F8FAFC", size=13, mode="dark"))
        self.btn_hero_delete.setIcon(svg_icon("trash", color="#FCA5A5", size=13, mode="dark"))
        self.update()

    def set_card(self, card: Optional[dict[str, Any]], *, cat_label: str = "", in_recipe: bool = False) -> None:
        self._card = dict(card) if isinstance(card, dict) else None
        self._cat_label = str(cat_label or "")
        self._in_recipe = bool(in_recipe)

        pinned = bool(self._card and self._card.get("pinned"))
        self.btn_hero_pin.blockSignals(True)
        self.btn_hero_pin.setChecked(pinned)
        self.btn_hero_pin.setText("已标 AI 首选" if pinned else "AI 首选")
        self.btn_hero_pin.blockSignals(False)

        self.btn_hero_recipe.blockSignals(True)
        self.btn_hero_recipe.setChecked(self._in_recipe)
        self.btn_hero_recipe.setText("已在配方篮" if self._in_recipe else "加入配方")
        self.btn_hero_recipe.blockSignals(False)

        cover_path = str((self._card or {}).get("cover_abs_path") or (self._card or {}).get("cover_abs") or "")
        loader = get_async_thumb_loader()
        self._cover_gen = loader.bump_generation("atlas_hero")
        self._cover_pix = None
        if cover_path:
            cid = str((self._card or {}).get("id") or "hero")
            hit = loader.request(
                cover_path,
                max_w=960,
                max_h=540,
                scope="atlas_hero",
                generation=self._cover_gen,
                key=cid,
                on_ready=self._on_cover_ready,
            )
            if hit is not None and not hit.isNull():
                self._cover_pix = hit

        self.refresh_theme()
        self.update()

    def _on_cover_ready(self, key: Any, pix: QPixmap) -> None:
        if self._card is None or str(self._card.get("id") or "") != str(key):
            return
        self._cover_pix = pix
        self.update()

    def set_recipe_active(self, active: bool) -> None:
        self._in_recipe = bool(active)
        self.btn_hero_recipe.blockSignals(True)
        self.btn_hero_recipe.setChecked(self._in_recipe)
        self.btn_hero_recipe.setText("已在配方篮" if self._in_recipe else "加入配方")
        self.btn_hero_recipe.blockSignals(False)
        self.refresh_theme()

    @staticmethod
    def _paint_pill(painter: QPainter, x: float, y: float, text: str, bg: QColor, fg: QColor, border: QColor, font_px: int = 10) -> float:
        f = QFont(painter.font())
        f.setPixelSize(font_px)
        f.setWeight(QFont.Weight.DemiBold)
        painter.setFont(f)
        tw = QFontMetrics(f).horizontalAdvance(text)
        pw = tw + 16
        ph = 22
        r = QRectF(x, y, pw, ph)
        painter.save()
        painter.setBrush(QBrush(bg))
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(r, 11, 11)
        painter.setPen(fg)
        painter.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()
        return pw + 6

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 16, 16)
        painter.save()
        painter.setClipPath(clip)

        if self._cover_pix is not None and not self._cover_pix.isNull():
            pw, ph = max(1, self._cover_pix.width()), max(1, self._cover_pix.height())
            rw, rh = max(1.0, rect.width()), max(1.0, rect.height())
            scale = max(rw / pw, rh / ph)
            dw, dh = pw * scale, ph * scale
            dx = rect.x() + (rw - dw) * 0.5
            dy = rect.y() + (rh - dh) * 0.5
            painter.drawPixmap(QRectF(dx, dy, dw, dh), self._cover_pix, QRectF(0, 0, pw, ph))
        else:
            grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
            grad.setColorAt(0.0, QColor("#171C2E"))
            grad.setColorAt(0.55, QColor("#1E1B4B"))
            grad.setColorAt(1.0, QColor("#0F172A"))
            painter.fillRect(rect, grad)

        # Multi-stop dark gradient scrim so white hero typography is legible over any photo
        scrim = QLinearGradient(rect.left(), rect.top(), rect.left(), rect.bottom())
        scrim.setColorAt(0.0, QColor(8, 10, 18, 115))
        scrim.setColorAt(0.35, QColor(8, 10, 18, 70))
        scrim.setColorAt(0.72, QColor(8, 10, 18, 195))
        scrim.setColorAt(1.0, QColor(8, 10, 18, 240))
        painter.fillRect(rect, scrim)

        if self._card is not None:
            pad_x = 18.0
            top_y = 14.0
            cx = pad_x

            if self._card.get("pinned"):
                cx += self._paint_pill(
                    painter, cx, top_y, "★ AI 首选",
                    QColor(99, 102, 241, 215), QColor("#FFFFFF"), QColor("#A5B4FC"),
                )
            if self._cat_label:
                cx += self._paint_pill(
                    painter, cx, top_y, self._cat_label,
                    QColor(15, 23, 42, 185), QColor("#F1F5F9"), QColor(255, 255, 255, 55),
                )
            for st in (self._card.get("target_stages") or [])[:2]:
                st_lbl = ATLAS_STAGE_LABELS.get(st, st)
                if cx + 110 < rect.right() - 180:
                    cx += self._paint_pill(
                        painter, cx, top_y, st_lbl,
                        QColor(15, 23, 42, 165), QColor("#CBD5E1"), QColor(255, 255, 255, 40),
                    )

            # Top-right CLI alias / card_id monospace badge
            alias = str(self._card.get("cli_alias") or "").strip()
            cid = str(self._card.get("id") or "").strip()
            cli_txt = f"CLI: #{alias}" if alias else f"ID: {cid}"
            f_cli = QFont(painter.font())
            f_cli.setPixelSize(10)
            f_cli.setWeight(QFont.Weight.DemiBold)
            painter.setFont(f_cli)
            cw = QFontMetrics(f_cli).horizontalAdvance(cli_txt) + 18
            use_cnt = int(self._card.get("use_count") or 0)
            use_txt = f"引用 {use_cnt}"
            uw = QFontMetrics(f_cli).horizontalAdvance(use_txt) + 16
            self._paint_pill(
                painter, rect.right() - pad_x - cw, top_y, cli_txt,
                QColor(6, 182, 212, 48), QColor("#67E8F9"), QColor(34, 211, 238, 120), font_px=10,
            )
            self._paint_pill(
                painter, rect.right() - pad_x - cw - uw - 6, top_y, use_txt,
                QColor(15, 23, 42, 175), QColor("#E2E8F0"), QColor(255, 255, 255, 45), font_px=10,
            )

            # Text region safely above bottom action dock (dock height 42 + bottom margin 12 + gap 12 = 66)
            text_bottom = rect.bottom() - 66.0
            text_w = max(120.0, rect.width() - pad_x * 2)

            # Tags line right above dock
            tags = [str(x).strip() for x in (self._card.get("tags") or []) if str(x).strip()][:5]
            tag_y = text_bottom - 22.0
            if tags:
                tx = pad_x
                for tg in tags:
                    lbl_t = f"#{tg}"
                    tw_est = QFontMetrics(f_cli).horizontalAdvance(lbl_t) + 18
                    if tx + tw_est > rect.right() - pad_x:
                        break
                    tx += self._paint_pill(
                        painter, tx, tag_y, lbl_t,
                        QColor(255, 255, 255, 26), QColor("#E2E8F0"), QColor(255, 255, 255, 45), font_px=10,
                    )
                summary_bottom = tag_y - 6.0
            else:
                summary_bottom = text_bottom - 4.0

            summary = str(self._card.get("summary") or "暂无一句话摘要 — 可点击编辑补充")
            f_sum = QFont(painter.font())
            f_sum.setPixelSize(12)
            f_sum.setWeight(QFont.Weight.Normal)
            painter.setFont(f_sum)
            painter.setPen(QColor(241, 245, 249, 230))
            elided_sum = QFontMetrics(f_sum).elidedText(summary, Qt.TextElideMode.ElideRight, int(text_w))
            sum_rect = QRectF(pad_x, summary_bottom - 20.0, text_w, 20.0)
            painter.drawText(sum_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_sum)

            title = str(self._card.get("title") or "未命名卡牌")
            f_title = QFont(painter.font())
            f_title.setPixelSize(20)
            f_title.setWeight(QFont.Weight.Bold)
            painter.setFont(f_title)
            painter.setPen(QColor("#FFFFFF"))
            elided_title = QFontMetrics(f_title).elidedText(title, Qt.TextElideMode.ElideRight, int(text_w))
            title_rect = QRectF(pad_x, sum_rect.top() - 30.0, text_w, 28.0)
            painter.drawText(title_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_title)

        painter.restore()

        t = get_tokens(ThemeManager.get_mode())
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(_qcolor(t["border_default"]), 1.0))
        painter.drawRoundedRect(rect, 16, 16)


class CreativeAtlasTabWidget(QWidget):
    """📚 创作图鉴工作台标签页（Option ② Hero 主图 + 虚拟化圆角精选卡片流 + CLI 配方篮）。"""

    def __init__(self, config_manager, agy_runner=None, main_window=None, parent=None):
        super().__init__(parent)
        self.cm = config_manager
        self.agy_runner = agy_runner
        self.main_window = main_window
        self.model = CreativeAtlasModel(getattr(config_manager, "atlas_root_dir", "") or "")
        self._current_card_id: str = ""
        self._current_card_data: Optional[dict[str, Any]] = None
        self._current_media_abs: list[str] = []
        self._active_category: str = ""
        self._active_domain: str = "all"  # "all" | "story" | "duet"
        self._view_mode: str = "row"  # "row" | "poster"
        self._recipe_ids: list[str] = []
        self._cat_buttons: list[QPushButton] = []
        self._backdrop_pix: Optional[QPixmap] = None
        self._backdrop_gen: int = 0
        self._search_coalescer = CoalescedInvoker(self._refresh_cards_list, delay_ms=80, parent=self)

        self._init_ui()
        self.refresh_theme()
        self.reload_atlas()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        self.stacked = QStackedWidget()
        root.addWidget(self.stacked, stretch=1)

        # ── Page 0: Unconfigured Onboarding Gate (Dual-Mode Glass Card) ──
        gate = QWidget()
        g_lay = QVBoxLayout(gate)
        g_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.gate_card = QFrame()
        self.gate_card.setObjectName("atlas_gate_card")
        self.gate_card.setMaximumWidth(580)
        apply_widget_role(self.gate_card, surface="card")
        cf_lay = QVBoxLayout(self.gate_card)
        cf_lay.setContentsMargins(28, 26, 28, 26)
        cf_lay.setSpacing(14)

        badge_row = QHBoxLayout()
        badge_row.setSpacing(8)
        self.lbl_gate_icon = QLabel()
        self.lbl_gate_icon.setFixedSize(28, 28)
        badge_row.addWidget(self.lbl_gate_icon)
        lbl_t = QLabel("使用「创作图鉴」前，请先配置存储路径")
        lbl_t.setObjectName("atlas_gate_title")
        badge_row.addWidget(lbl_t, 1)
        cf_lay.addLayout(badge_row)

        lbl_d = QLabel(
            "创作图鉴将剧情、人物、服装、场景道具、图片观感、运镜句式、视频特效与声音氛围分别沉淀为自包含的方法论卡牌。\n\n"
            "请先在「统一设置 -> 目录路径 -> 创作图鉴存储目录」指定一个持久化目录，即可启用 SQLite 全文秒搜与 CLI / AI 定向选卡。"
        )
        lbl_d.setObjectName("atlas_gate_desc")
        lbl_d.setWordWrap(True)
        cf_lay.addWidget(lbl_d)

        pill_row = QHBoxLayout()
        pill_row.setSpacing(8)
        for ptxt in ("8 大专业板块", "SQLite FTS5 秒搜", "CLI / MCP 直连选卡"):
            pl = QLabel(ptxt)
            apply_widget_role(pl, badge="ai")
            pill_row.addWidget(pl)
        pill_row.addStretch(1)
        cf_lay.addLayout(pill_row)

        self.btn_go_settings = QPushButton("前往统一设置配置图鉴路径")
        apply_widget_role(self.btn_go_settings, variant="primary")
        self.btn_go_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_go_settings.clicked.connect(self.on_open_atlas_path_settings)
        cf_lay.addWidget(self.btn_go_settings, alignment=Qt.AlignmentFlag.AlignLeft)

        g_lay.addWidget(self.gate_card)
        self.stacked.addWidget(gate)

        # ── Page 1: Configured Option ② Workbench ──
        self.wb_page = QWidget()
        self.wb_page.setObjectName("atlas_wb_page")
        wb_lay = QVBoxLayout(self.wb_page)
        wb_lay.setContentsMargins(0, 0, 0, 0)
        wb_lay.setSpacing(10)

        # Top Command Bar
        self.top_cmd_bar = QFrame()
        self.top_cmd_bar.setObjectName("atlas_top_cmd_bar")
        apply_widget_role(self.top_cmd_bar, surface="card")
        cmd_l = QHBoxLayout(self.top_cmd_bar)
        cmd_l.setContentsMargins(10, 8, 10, 8)
        cmd_l.setSpacing(8)

        self.edt_search = QLineEdit()
        self.edt_search.setObjectName("atlas_search_input")
        self.edt_search.setPlaceholderText("搜索图鉴关键词 / CLI 别名 #alias / 标签...")
        self.edt_search.setClearButtonEnabled(True)
        self.edt_search.setMinimumWidth(170)
        self.edt_search.textChanged.connect(lambda _: self._search_coalescer.schedule())
        cmd_l.addWidget(self.edt_search, stretch=2)

        self.combo_stage_filter = QComboBox()
        self.combo_stage_filter.setObjectName("atlas_stage_combo")
        self.combo_stage_filter.addItem("适用阶段：全部", "")
        for st in ATLAS_TARGET_STAGES:
            self.combo_stage_filter.addItem(ATLAS_STAGE_LABELS.get(st, st), st)
        self.combo_stage_filter.currentIndexChanged.connect(lambda _: self._refresh_cards_list())
        cmd_l.addWidget(self.combo_stage_filter)

        self.btn_filter_pinned = QPushButton("AI 首选")
        self.btn_filter_pinned.setObjectName("btn_filter_pinned")
        self.btn_filter_pinned.setCheckable(True)
        self.btn_filter_pinned.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_filter_pinned.setToolTip("仅筛选已标星「AI 首选」的核心图鉴卡牌")
        self.btn_filter_pinned.clicked.connect(lambda _: self._refresh_cards_list())
        apply_widget_role(self.btn_filter_pinned, variant="secondary", size="sm")
        cmd_l.addWidget(self.btn_filter_pinned)

        cmd_l.addStretch(1)

        self.btn_distill_ai = QPushButton("AI 投喂提炼")
        self.btn_distill_ai.setObjectName("btn_distill_ai")
        self.btn_distill_ai.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_distill_ai.clicked.connect(self.on_distill_via_ai)
        apply_widget_role(self.btn_distill_ai, variant="ai", size="sm")
        cmd_l.addWidget(self.btn_distill_ai)

        self.btn_new_card = QPushButton("新建卡牌")
        self.btn_new_card.setObjectName("btn_new_card")
        self.btn_new_card.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new_card.clicked.connect(self.on_new_card)
        apply_widget_role(self.btn_new_card, variant="primary", size="sm")
        cmd_l.addWidget(self.btn_new_card)

        self.btn_more_actions = QPushButton("更多")
        self.btn_more_actions.setObjectName("btn_more_actions")
        self.btn_more_actions.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_widget_role(self.btn_more_actions, variant="ghost", size="sm")
        self.btn_more_actions.clicked.connect(self._open_more_menu)
        cmd_l.addWidget(self.btn_more_actions)

        self.lbl_root_path = QLabel("")
        self.lbl_root_path.setObjectName("lbl_root_path")
        self.lbl_root_path.setVisible(False)
        cmd_l.addWidget(self.lbl_root_path)

        wb_lay.addWidget(self.top_cmd_bar)

        # Horizontal Domain Switch + Category Capsule Strip
        cat_bar_row = QHBoxLayout()
        cat_bar_row.setContentsMargins(0, 0, 0, 0)
        cat_bar_row.setSpacing(6)

        self.combo_domain_filter = QComboBox()
        self.combo_domain_filter.setFixedHeight(32)
        self.combo_domain_filter.setMinimumWidth(116)
        self.combo_domain_filter.setToolTip("按创作域筛选图鉴板块（全部 / 故事视频8大板块 / 合拍视频4大板块）")
        self.combo_domain_filter.addItem("全部领域", "all")
        self.combo_domain_filter.addItem("故事视频 (8)", "story")
        self.combo_domain_filter.addItem("合拍视频 (4)", "duet")
        self.combo_domain_filter.currentIndexChanged.connect(self._on_domain_filter_changed)
        cat_bar_row.addWidget(self.combo_domain_filter)

        self.cat_scroll = QScrollArea()
        self.cat_scroll.setObjectName("atlas_cat_scroll")
        self.cat_scroll.setWidgetResizable(True)
        self.cat_scroll.setFixedHeight(44)
        self.cat_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.cat_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.cat_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.cat_strip_host = QWidget()
        self.cat_strip_host.setObjectName("atlas_cat_strip_host")
        self.cat_strip_layout = QHBoxLayout(self.cat_strip_host)
        self.cat_strip_layout.setContentsMargins(0, 2, 0, 2)
        self.cat_strip_layout.setSpacing(6)
        self.cat_scroll.setWidget(self.cat_strip_host)
        cat_bar_row.addWidget(self.cat_scroll, 1)
        wb_lay.addLayout(cat_bar_row)

        # Main 2-Column Option ② Split: Left Hero Showcase (58%) | Right Virtual Stream (42%)
        self.main_split = QSplitter(Qt.Orientation.Horizontal)
        self.main_split.setChildrenCollapsible(False)

        # ── LEFT PANE: Hero Card + Structured Knowledge Cards ──
        left_pane = QWidget()
        left_pane.setObjectName("atlas_left_pane")
        left_v = QVBoxLayout(left_pane)
        left_v.setContentsMargins(0, 0, 6, 0)
        left_v.setSpacing(10)

        self.detail_stack = QStackedWidget()
        left_v.addWidget(self.detail_stack, stretch=1)

        # Empty-state page (index 0)
        empty_w = QFrame()
        empty_w.setObjectName("atlas_empty_detail")
        apply_widget_role(empty_w, surface="card")
        emp_l = QVBoxLayout(empty_w)
        emp_l.setAlignment(Qt.AlignmentFlag.AlignCenter)
        emp_l.setSpacing(10)
        lbl_emp_t = QLabel("当前筛选条件下暂无图鉴卡牌")
        apply_widget_role(lbl_emp_t, role="title")
        lbl_emp_s = QLabel("可以点击上方「AI 投喂提炼」让 AI 分析参考自动建卡，或点击「新建卡牌」手动录入。")
        apply_widget_role(lbl_emp_s, role="muted")
        lbl_emp_s.setWordWrap(True)
        lbl_emp_s.setAlignment(Qt.AlignmentFlag.AlignCenter)
        emp_l.addWidget(lbl_emp_t, alignment=Qt.AlignmentFlag.AlignCenter)
        emp_l.addWidget(lbl_emp_s)
        self.detail_stack.addWidget(empty_w)

        # Populated Hero + Knowledge page (index 1)
        detail_w = QWidget()
        det_v = QVBoxLayout(detail_w)
        det_v.setContentsMargins(0, 0, 0, 0)
        det_v.setSpacing(10)

        self.hero_card = AtlasHeroCardWidget(self)
        self.hero_card.pin_toggled.connect(self._on_hero_pin_toggled)
        self.hero_card.recipe_toggled.connect(self._on_hero_recipe_toggled)
        self.hero_card.copy_cli_requested.connect(self._on_copy_current_cli)
        self.hero_card.edit_requested.connect(self._on_edit_current_card)
        self.hero_card.delete_requested.connect(self.on_delete_card)
        det_v.addWidget(self.hero_card)

        self.knowledge_scroll = QScrollArea()
        self.knowledge_scroll.setObjectName("atlas_knowledge_scroll")
        self.knowledge_scroll.setWidgetResizable(True)
        self.knowledge_scroll.setFrameShape(QFrame.Shape.NoFrame)
        k_host = QWidget()
        k_host.setObjectName("atlas_knowledge_host")
        k_lay = QVBoxLayout(k_host)
        k_lay.setContentsMargins(0, 0, 4, 4)
        k_lay.setSpacing(10)

        # 1) AI Core Principles Card
        self.card_principles = QFrame()
        self.card_principles.setObjectName("atlas_card_principles")
        cp_l = QVBoxLayout(self.card_principles)
        cp_l.setContentsMargins(14, 12, 14, 12)
        cp_l.setSpacing(6)
        lbl_p_hdr = QLabel("AI 核心原则与方法论要点")
        apply_widget_role(lbl_p_hdr, role="title")
        cp_l.addWidget(lbl_p_hdr)
        self.lbl_principles_body = QLabel("—")
        self.lbl_principles_body.setObjectName("lbl_principles_body")
        self.lbl_principles_body.setWordWrap(True)
        self.lbl_principles_body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        cp_l.addWidget(self.lbl_principles_body)
        k_lay.addWidget(self.card_principles)

        # 2) Prompt Blueprint Card (with Copy button)
        self.card_blueprint = QFrame()
        self.card_blueprint.setObjectName("atlas_card_blueprint")
        cb_l = QVBoxLayout(self.card_blueprint)
        cb_l.setContentsMargins(14, 12, 14, 12)
        cb_l.setSpacing(6)
        bp_hdr = QHBoxLayout()
        lbl_b_hdr = QLabel("提示词骨架 / 运镜描述模板")
        apply_widget_role(lbl_b_hdr, role="title")
        bp_hdr.addWidget(lbl_b_hdr)
        bp_hdr.addStretch(1)
        self.btn_copy_blueprint = QPushButton("复制骨架")
        self.btn_copy_blueprint.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_widget_role(self.btn_copy_blueprint, variant="mcp", size="sm")
        self.btn_copy_blueprint.clicked.connect(self._on_copy_blueprint)
        bp_hdr.addWidget(self.btn_copy_blueprint)
        cb_l.addLayout(bp_hdr)
        self.lbl_blueprint_body = QLabel("—")
        self.lbl_blueprint_body.setObjectName("lbl_blueprint_body")
        self.lbl_blueprint_body.setWordWrap(True)
        self.lbl_blueprint_body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        cb_l.addWidget(self.lbl_blueprint_body)
        k_lay.addWidget(self.card_blueprint)

        # 3) Pitfalls Card (auto-hidden when empty)
        self.card_pitfalls = QFrame()
        self.card_pitfalls.setObjectName("atlas_card_pitfalls")
        cpf_l = QVBoxLayout(self.card_pitfalls)
        cpf_l.setContentsMargins(14, 10, 14, 10)
        cpf_l.setSpacing(6)
        lbl_pf_hdr = QLabel("避坑禁忌")
        lbl_pf_hdr.setObjectName("lbl_pitfalls_hdr")
        cpf_l.addWidget(lbl_pf_hdr)
        self.lbl_pitfalls_body = QLabel("")
        self.lbl_pitfalls_body.setObjectName("lbl_pitfalls_body")
        self.lbl_pitfalls_body.setWordWrap(True)
        self.lbl_pitfalls_body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        cpf_l.addWidget(self.lbl_pitfalls_body)
        k_lay.addWidget(self.card_pitfalls)

        # 3.5) Reference Source URL / Project Bar (auto-hidden when empty)
        self.card_source_bar = QFrame()
        self.card_source_bar.setObjectName("atlas_card_source_bar")
        src_l = QHBoxLayout(self.card_source_bar)
        src_l.setContentsMargins(14, 9, 14, 9)
        src_l.setSpacing(8)
        lbl_s_hdr = QLabel("参考来源：")
        apply_widget_role(lbl_s_hdr, role="title")
        src_l.addWidget(lbl_s_hdr)
        self.lbl_source_info = QLabel("")
        self.lbl_source_info.setObjectName("lbl_atlas_source_info")
        self.lbl_source_info.setWordWrap(True)
        self.lbl_source_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        src_l.addWidget(self.lbl_source_info, stretch=1)
        self.btn_open_source_url = QPushButton("打开原片链接")
        self.btn_open_source_url.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_widget_role(self.btn_open_source_url, variant="mcp", size="sm")
        self.btn_open_source_url.clicked.connect(self._on_open_source_url)
        src_l.addWidget(self.btn_open_source_url)
        self.btn_copy_source_url = QPushButton("复制链接")
        self.btn_copy_source_url.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_widget_role(self.btn_copy_source_url, variant="secondary", size="sm")
        self.btn_copy_source_url.clicked.connect(self._on_copy_source_url)
        src_l.addWidget(self.btn_copy_source_url)
        self.card_source_bar.setVisible(False)
        k_lay.addWidget(self.card_source_bar)

        # 4) Reference Media Lightbox Strip
        self.card_media = QFrame()
        self.card_media.setObjectName("atlas_card_media")
        cm_l = QVBoxLayout(self.card_media)
        cm_l.setContentsMargins(14, 12, 14, 12)
        cm_l.setSpacing(8)
        m_hdr = QHBoxLayout()
        lbl_m_hdr = QLabel("参考图 / 素材幻灯片灯箱（双击放大 / 翻页浏览）")
        apply_widget_role(lbl_m_hdr, role="title")
        m_hdr.addWidget(lbl_m_hdr)
        m_hdr.addStretch(1)
        self.btn_play_slideshow = QPushButton("幻灯片浏览")
        self.btn_play_slideshow.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_widget_role(self.btn_play_slideshow, variant="ai", size="sm")
        self.btn_play_slideshow.clicked.connect(self._on_open_slideshow)
        m_hdr.addWidget(self.btn_play_slideshow)
        self.btn_attach_media = QPushButton("添加参考素材")
        self.btn_attach_media.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_widget_role(self.btn_attach_media, variant="secondary", size="sm")
        self.btn_attach_media.clicked.connect(self.on_attach_media)
        m_hdr.addWidget(self.btn_attach_media)
        cm_l.addLayout(m_hdr)

        self.list_media = QListWidget()
        self.list_media.setObjectName("atlas_media_strip")
        self.list_media.setFixedHeight(92)
        self.list_media.setViewMode(QListWidget.ViewMode.IconMode)
        self.list_media.setFlow(QListWidget.Flow.LeftToRight)
        self.list_media.setWrapping(False)
        self.list_media.setIconSize(QSize(68, 68))
        self.list_media.setSpacing(6)
        self.list_media.itemDoubleClicked.connect(self._on_media_double_clicked)
        cm_l.addWidget(self.list_media)
        k_lay.addWidget(self.card_media)

        k_lay.addStretch(1)
        self.knowledge_scroll.setWidget(k_host)
        det_v.addWidget(self.knowledge_scroll, stretch=1)
        self.detail_stack.addWidget(detail_w)

        self.main_split.addWidget(left_pane)

        # ── RIGHT PANE: Virtualized Curated Card Stream + CLI Recipe Tray ──
        self.right_panel = QFrame()
        self.right_panel.setObjectName("atlas_right_panel")
        apply_widget_role(self.right_panel, surface="card")
        r_v = QVBoxLayout(self.right_panel)
        r_v.setContentsMargins(10, 10, 10, 10)
        r_v.setSpacing(8)

        stream_hdr = QHBoxLayout()
        stream_hdr.setSpacing(6)
        lbl_st_t = QLabel("精选图鉴")
        apply_widget_role(lbl_st_t, role="title")
        stream_hdr.addWidget(lbl_st_t)
        self.lbl_stream_count = QLabel("0 项")
        apply_widget_role(self.lbl_stream_count, role="muted")
        stream_hdr.addWidget(self.lbl_stream_count)
        stream_hdr.addStretch(1)

        self.btn_view_row = QPushButton("")
        self.btn_view_row.setObjectName("btn_view_row")
        self.btn_view_row.setFixedSize(28, 26)
        self.btn_view_row.setCheckable(True)
        self.btn_view_row.setChecked(True)
        self.btn_view_row.setToolTip("列表卡片流（高效浏览摘要与 CLI 别名）")
        self.btn_view_row.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_view_row.clicked.connect(lambda: self.set_stream_view_mode("row"))
        apply_widget_role(self.btn_view_row, variant="ghost", size="sm")
        stream_hdr.addWidget(self.btn_view_row)

        self.btn_view_poster = QPushButton("")
        self.btn_view_poster.setObjectName("btn_view_poster")
        self.btn_view_poster.setFixedSize(28, 26)
        self.btn_view_poster.setCheckable(True)
        self.btn_view_poster.setChecked(False)
        self.btn_view_poster.setToolTip("海报网格墙（视觉浏览封面大片）")
        self.btn_view_poster.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_view_poster.clicked.connect(lambda: self.set_stream_view_mode("poster"))
        apply_widget_role(self.btn_view_poster, variant="ghost", size="sm")
        stream_hdr.addWidget(self.btn_view_poster)
        r_v.addLayout(stream_hdr)

        self.list_cards_view = QListView()
        self.list_cards_view.setObjectName("atlas_virtual_list")
        self.list_cards_view.setFrameShape(QFrame.Shape.NoFrame)
        self.cards_model = VirtualCardListModel(self)
        self.card_delegate = CuratedCardDelegate(self.list_cards_view, variant="row", thumb_scope="atlas_stream", parent=self)
        configure_virtual_card_list_view(self.list_cards_view, variant="row")
        self.list_cards_view.setModel(self.cards_model)
        self.list_cards_view.setItemDelegate(self.card_delegate)
        self.list_cards_view.selectionModel().currentChanged.connect(self._on_stream_current_changed)
        self.list_cards_view.doubleClicked.connect(lambda _idx: self._on_edit_current_card())
        r_v.addWidget(self.list_cards_view, stretch=1)

        # CLI / AI Recipe Dock (Bottom of Right Stream)
        self.cli_recipe_dock = QFrame()
        self.cli_recipe_dock.setObjectName("cli_recipe_dock")
        dock_v = QVBoxLayout(self.cli_recipe_dock)
        dock_v.setContentsMargins(10, 8, 10, 8)
        dock_v.setSpacing(6)

        self.lbl_recipe_summary = QLabel("CLI 配方篮：未挑选（点左侧「加入配方」组装本片调用清单）")
        self.lbl_recipe_summary.setObjectName("lbl_recipe_summary")
        self.lbl_recipe_summary.setWordWrap(True)
        dock_v.addWidget(self.lbl_recipe_summary)

        dock_btns = QHBoxLayout()
        dock_btns.setSpacing(6)
        self.btn_copy_cli_prompt = QPushButton("复制 CLI 指令")
        self.btn_copy_cli_prompt.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_widget_role(self.btn_copy_cli_prompt, variant="mcp", size="sm")
        self.btn_copy_cli_prompt.clicked.connect(self._on_copy_cli_recipe_prompt)
        dock_btns.addWidget(self.btn_copy_cli_prompt)

        self.btn_copy_recipe_json = QPushButton("复制 JSON")
        self.btn_copy_recipe_json.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_widget_role(self.btn_copy_recipe_json, variant="secondary", size="sm")
        self.btn_copy_recipe_json.clicked.connect(self._on_copy_cli_recipe_json)
        dock_btns.addWidget(self.btn_copy_recipe_json)

        dock_btns.addStretch(1)

        self.btn_clear_recipe = QPushButton("清空")
        self.btn_clear_recipe.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_widget_role(self.btn_clear_recipe, variant="ghost", size="sm")
        self.btn_clear_recipe.clicked.connect(self._on_clear_recipe)
        dock_btns.addWidget(self.btn_clear_recipe)
        dock_v.addLayout(dock_btns)
        r_v.addWidget(self.cli_recipe_dock)

        self.main_split.addWidget(self.right_panel)
        self.main_split.setStretchFactor(0, 58)
        self.main_split.setStretchFactor(1, 42)
        wb_lay.addWidget(self.main_split, stretch=1)

        self.stacked.addWidget(self.wb_page)
        self._update_recipe_dock_ui()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.stacked.currentIndex() != 1 or self._backdrop_pix is None or self._backdrop_pix.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        r = self.rect()
        mode = ThemeManager.get_mode()
        painter.save()
        painter.setOpacity(0.18 if mode == "dark" else 0.12)
        pw, ph = max(1, self._backdrop_pix.width()), max(1, self._backdrop_pix.height())
        scale = max(r.width() / pw, r.height() / ph)
        dw, dh = pw * scale, ph * scale
        dx = (r.width() - dw) * 0.5
        dy = (r.height() - dh) * 0.5
        painter.drawPixmap(QRectF(dx, dy, dw, dh), self._backdrop_pix, QRectF(0, 0, pw, ph))
        painter.restore()

    def refresh_theme(self) -> None:
        mode = ThemeManager.get_mode()
        t = get_tokens(mode)
        is_dark = (mode == "dark")

        qss = f"""
            /* FlowCue Tokenized */
            QWidget#atlas_wb_page, QWidget#atlas_left_pane, QWidget#atlas_knowledge_host, QWidget#atlas_cat_strip_host {{
                background-color: transparent;
            }}
            QScrollArea#atlas_cat_scroll, QScrollArea#atlas_knowledge_scroll {{
                background-color: transparent;
                border: none;
            }}
            QScrollArea#atlas_cat_scroll QScrollBar:horizontal {{
                height: 4px;
                background: transparent;
            }}
            QScrollArea#atlas_cat_scroll QScrollBar::handle:horizontal {{
                background: {t["border_default"]};
                border-radius: 2px;
                min-width: 24px;
            }}
            QLabel#atlas_gate_title {{
                color: {t["text_primary"]};
                font-size: 18px;
                font-weight: 700;
            }}
            QLabel#atlas_gate_desc {{
                color: {t["text_secondary"]};
                font-size: {TYPOGRAPHY["sm"]}px;
                line-height: 1.5;
            }}
            QFrame#atlas_top_cmd_bar, QFrame#atlas_right_panel, QFrame#atlas_empty_detail, QFrame#atlas_gate_card {{
                background-color: {t["bg_card"]};
                border: 1px solid {t["border_default"]};
                border-radius: {RADII["lg"]}px;
            }}
            QFrame#atlas_card_principles {{
                background-color: {t["bg_card"]};
                border: 1px solid {t["border_default"]};
                border-left: 3px solid {t["accent_ai"]};
                border-radius: {RADII["lg"]}px;
            }}
            QFrame#atlas_card_blueprint {{
                background-color: {t["bg_terminal"] if is_dark else t["bg_surface"]};
                border: 1px solid {t["border_default"]};
                border-left: 3px solid {t["accent_mcp"]};
                border-radius: {RADII["lg"]}px;
            }}
            QFrame#atlas_card_pitfalls {{
                background-color: {t["status_warning_soft"]};
                border: 1px solid {t["status_warning"]};
                border-radius: {RADII["lg"]}px;
            }}
            QLabel#lbl_pitfalls_hdr, QLabel#lbl_pitfalls_body {{
                color: {t["status_warning_fg"]};
            }}
            QFrame#atlas_card_media, QFrame#atlas_card_source_bar {{
                background-color: {t["bg_card"]};
                border: 1px solid {t["border_default"]};
                border-radius: {RADII["lg"]}px;
            }}
            QLabel#lbl_atlas_source_info {{
                color: {t["accent_mcp_fg"]};
                font-size: {TYPOGRAPHY["sm"]}px;
            }}
            QLabel#lbl_principles_body {{
                color: {t["text_secondary"]};
                font-size: {TYPOGRAPHY["base"]}px;
            }}
            QLabel#lbl_blueprint_body {{
                color: {t["text_code"] if is_dark else t["text_primary"]};
                font-family: {TYPOGRAPHY["font_mono"]};
                font-size: {TYPOGRAPHY["sm"]}px;
            }}
            QListWidget#atlas_media_strip {{
                background-color: {t["bg_input"]};
                border: 1px solid {t["border_subtle"]};
                border-radius: {RADII["md"]}px;
            }}
            QListView#atlas_virtual_list {{
                background-color: transparent;
                border: none;
            }}
            QFrame#cli_recipe_dock {{
                background-color: {t["bg_card_elevated"] if is_dark else t["bg_surface"]};
                border: 1px solid {t["border_mcp"]};
                border-radius: {RADII["md"]}px;
            }}
            QLabel#lbl_recipe_summary {{
                color: {t["text_primary"]};
                font-size: {TYPOGRAPHY["xs"]}px;
                font-weight: 600;
            }}
            QPushButton[atlas_cat_pill="true"] {{
                background-color: {t["bg_card"]};
                color: {t["text_secondary"]};
                border: 1px solid {t["border_subtle"]};
                border-radius: 14px;
                padding: 4px 12px;
                font-size: 12px;
                font-weight: 500;
            }}
            QPushButton[atlas_cat_pill="true"]:hover {{
                background-color: {t["bg_hover"]};
                color: {t["text_primary"]};
            }}
            QPushButton[atlas_cat_pill="true"]:checked {{
                background-color: {t["nav_active_bg"]};
                color: {t["nav_active_fg"]};
                border: 1px solid {t["accent_primary"]};
                font-weight: 600;
            }}
            QPushButton#btn_filter_pinned:checked {{
                background-color: {t["accent_ai_soft"]};
                color: {t["accent_ai_fg"]};
                border: 1px solid {t["border_ai"]};
            }}
            QPushButton#btn_view_row:checked, QPushButton#btn_view_poster:checked {{
                background-color: {t["nav_active_bg"]};
                border: 1px solid {t["accent_primary"]};
            }}
        """
        self.setStyleSheet(qss)
        self.setProperty("_orig_light_qss", qss)
        self.setProperty("_last_applied_theme_qss", qss)

        if hasattr(self, "lbl_gate_icon"):
            self.lbl_gate_icon.setPixmap(svg_icon("book_open", color=t["accent_primary"], size=26, mode=mode).pixmap(26, 26))
        if hasattr(self, "btn_go_settings"):
            self.btn_go_settings.setIcon(svg_icon("settings", color=t["accent_primary_fg"], size=15, mode=mode))
        self.btn_filter_pinned.setIcon(svg_icon("star", color=t["accent_ai_fg"] if self.btn_filter_pinned.isChecked() else t["text_secondary"], size=13, mode=mode))
        self.btn_distill_ai.setIcon(svg_icon("sparkles", color=t["accent_ai_fg"], size=14, mode=mode))
        self.btn_new_card.setIcon(svg_icon("plus", color=t["accent_primary_fg"], size=14, mode=mode))
        self.btn_more_actions.setIcon(svg_icon("more_h", color=t["text_secondary"], size=14, mode=mode))
        self.btn_copy_blueprint.setIcon(svg_icon("copy", color=t["accent_mcp_fg"], size=13, mode=mode))
        self.btn_open_source_url.setIcon(svg_icon("globe", color=t["accent_mcp_fg"], size=13, mode=mode))
        self.btn_copy_source_url.setIcon(svg_icon("copy", color=t["text_primary"], size=13, mode=mode))
        self.btn_play_slideshow.setIcon(svg_icon("layers", color=t["accent_ai_fg"], size=13, mode=mode))
        self.btn_attach_media.setIcon(svg_icon("plus", color=t["text_primary"], size=13, mode=mode))
        self.btn_view_row.setIcon(svg_icon("list_rows", color=t["nav_active_fg"] if self.btn_view_row.isChecked() else t["text_secondary"], size=14, mode=mode))
        self.btn_view_poster.setIcon(svg_icon("layout_grid", color=t["nav_active_fg"] if self.btn_view_poster.isChecked() else t["text_secondary"], size=14, mode=mode))
        self.btn_copy_cli_prompt.setIcon(svg_icon("terminal", color=t["accent_mcp_fg"], size=13, mode=mode))
        self.btn_copy_recipe_json.setIcon(svg_icon("copy", color=t["text_primary"], size=13, mode=mode))

        if hasattr(self, "hero_card"):
            self.hero_card.refresh_theme()
        if hasattr(self, "list_cards_view"):
            self.list_cards_view.viewport().update()
        self.update()

    def set_stream_view_mode(self, mode_name: str) -> None:
        v = "poster" if mode_name == "poster" else "row"
        self._view_mode = v
        self.btn_view_row.setChecked(v == "row")
        self.btn_view_poster.setChecked(v == "poster")
        self.card_delegate = CuratedCardDelegate(self.list_cards_view, variant=v, thumb_scope="atlas_stream", parent=self)
        self.card_delegate.bump_thumb_generation()
        configure_virtual_card_list_view(self.list_cards_view, variant=v)
        self.list_cards_view.setItemDelegate(self.card_delegate)
        self.refresh_theme()
        self.list_cards_view.viewport().update()

    def _open_more_menu(self) -> None:
        menu = QMenu(self)
        act_cat = menu.addAction("新建板块分类...")
        act_refresh = menu.addAction("刷新图鉴")
        menu.addSeparator()
        act_exp = menu.addAction("导出图鉴 (.zip)")
        act_imp = menu.addAction("导入图鉴 (.zip)")
        act_dir = menu.addAction("打开图鉴存储目录")
        chosen = menu.exec(self.btn_more_actions.mapToGlobal(self.btn_more_actions.rect().bottomLeft()))
        if chosen == act_cat:
            self.on_add_category()
        elif chosen == act_refresh:
            self.reload_atlas()
        elif chosen == act_exp:
            self.on_export_zip()
        elif chosen == act_imp:
            self.on_import_zip()
        elif chosen == act_dir and self.model.is_configured():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.model.root_dir)))

    def on_open_atlas_path_settings(self):
        if self.main_window and hasattr(self.main_window, "open_settings_dialog"):
            self.main_window.open_settings_dialog(initial_tab=0)
        else:
            from views.unified_settings_dialog import UnifiedSettingsDialog
            dlg = UnifiedSettingsDialog(self.main_window or self, initial_tab=0, parent=self)
            dlg.exec()
        self.reload_atlas()

    def reload_atlas(self):
        root_str = str(getattr(self.cm, "atlas_root_dir", "") or "").strip()
        self.model.set_root_dir(root_str)
        if not self.model.is_configured():
            self.stacked.setCurrentIndex(0)
            self._backdrop_pix = None
            return
        self.model.ensure_initialized()
        self.stacked.setCurrentIndex(1)
        self.lbl_root_path.setText(root_str)
        self.btn_more_actions.setToolTip(f"更多操作 · 图鉴目录：{root_str}")
        self._refresh_categories()
        self._refresh_cards_list()

    def _on_domain_filter_changed(self) -> None:
        self._active_domain = str(self.combo_domain_filter.currentData() or "all")
        if self._active_domain == "duet" and self._active_category and self._active_category not in DUET_ATLAS_CATEGORY_IDS:
            self._active_category = ""
        elif self._active_domain == "story" and self._active_category in DUET_ATLAS_CATEGORY_IDS:
            self._active_category = ""
        self._refresh_categories()
        self._refresh_cards_list()

    def _category_matches_domain(self, cat_id: str, cat_obj: dict | None = None) -> bool:
        dom = self._active_domain
        if dom == "all":
            return True
        grp = str((cat_obj or {}).get("group") or "").strip().lower()
        is_duet = (cat_id in DUET_ATLAS_CATEGORY_IDS) or (grp == "duet")
        return is_duet if dom == "duet" else (not is_duet)

    def _refresh_categories(self):
        cats = self.model.list_categories()
        idx_items = self.model.build_compact_index()
        counts: dict[str, int] = {}
        for it in idx_items:
            counts[it["category"]] = counts.get(it["category"], 0) + 1

        visible_cats = [c for c in cats if self._category_matches_domain(c["id"], c)]
        visible_ids = {c["id"] for c in visible_cats}
        domain_total = sum(counts.get(cid, 0) for cid in visible_ids) if self._active_domain != "all" else len(idx_items)

        while self.cat_strip_layout.count():
            item = self.cat_strip_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._cat_buttons.clear()

        def _add_pill(cat_id: str, label: str, tip: str = ""):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(self._active_category == cat_id)
            btn.setProperty("atlas_cat_pill", True)
            btn.setProperty("atlas_cat_id", cat_id)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if tip:
                btn.setToolTip(tip)
            btn.clicked.connect(lambda _checked=False, cid=cat_id: self._on_category_pill_clicked(cid))
            self._cat_buttons.append(btn)
            self.cat_strip_layout.addWidget(btn)

        all_lbl = {"duet": "全部合拍", "story": "全部故事"}.get(self._active_domain, "全部")
        _add_pill("", f"{all_lbl} ({domain_total})", "显示当前领域下的全部分类图鉴")
        for c in visible_cats:
            cnt = counts.get(c["id"], 0)
            _add_pill(c["id"], f"{strip_leading_emoji(c['name'])} ({cnt})", c.get("description") or "")
        self.cat_strip_layout.addStretch(1)

    def _on_category_pill_clicked(self, cat_id: str) -> None:
        self._active_category = str(cat_id or "")
        for b in self._cat_buttons:
            b.blockSignals(True)
            b.setChecked(b.property("atlas_cat_id") == self._active_category)
            b.blockSignals(False)
        self._refresh_cards_list()

    def _refresh_cards_list(self):
        if not self.model.is_configured():
            return
        cat_f = self._active_category
        stg_f = str(self.combo_stage_filter.currentData() or "")
        q = self.edt_search.text().strip()
        pinned_only = bool(self.btn_filter_pinned.isChecked())
        self.btn_filter_pinned.setIcon(
            svg_icon(
                "star",
                color=get_tokens(ThemeManager.get_mode())["accent_ai_fg"] if pinned_only else get_tokens(ThemeManager.get_mode())["text_secondary"],
                size=13,
                mode=ThemeManager.get_mode(),
            )
        )

        cards = self.model.list_cards(
            category=cat_f,
            stage=stg_f,
            query=q,
            pinned_only=pinned_only,
            limit=500,
        )
        all_cats = self.model.list_categories()
        cat_obj_map = {c["id"]: c for c in all_cats}
        if not cat_f and self._active_domain != "all":
            cards = [
                c for c in cards
                if self._category_matches_domain(str(c.get("category") or ""), cat_obj_map.get(str(c.get("category") or "")))
            ]
        cat_map = {c["id"]: strip_leading_emoji(c["name"]) for c in all_cats}

        enriched: list[dict[str, Any]] = []
        for c in cards:
            item = dict(c)
            cl = cat_map.get(c.get("category") or "", str(c.get("category") or ""))
            item["cat_label"] = cl
            item["cat_short"] = cl[:2] if cl else "图鉴"
            item["cover_abs"] = str(c.get("cover_abs_path") or c.get("cover_abs") or "")
            enriched.append(item)

        self.card_delegate.bump_thumb_generation()
        self.cards_model.set_cards(enriched)
        self.lbl_stream_count.setText(f"{len(enriched)} 项")

        sel_row = self.cards_model.index_of_id(self._current_card_id) if self._current_card_id else -1
        sm = self.list_cards_view.selectionModel()
        if sel_row >= 0:
            idx = self.cards_model.index(sel_row, 0)
            sm.setCurrentIndex(idx, sm.SelectionFlag.ClearAndSelect)
            self._display_card(self._current_card_id)
        elif enriched:
            idx0 = self.cards_model.index(0, 0)
            sm.setCurrentIndex(idx0, sm.SelectionFlag.ClearAndSelect)
            self._display_card(enriched[0]["id"])
        else:
            self._clear_detail()

        # Keep recipe dock synced without re-scanning when no recipe cards are selected
        if self._recipe_ids:
            valid_ids = {it["id"] for it in self.model.build_compact_index(sync=False)}
            self._recipe_ids = [cid for cid in self._recipe_ids if cid in valid_ids]
        self._update_recipe_dock_ui()

    def _on_stream_current_changed(self, current: QModelIndex, _prev: QModelIndex) -> None:
        if not current.isValid():
            return
        card = self.cards_model.card_at(current.row())
        if card and card.get("id"):
            self._display_card(str(card["id"]))

    def _display_card(self, card_id: str) -> None:
        card = self.model.get_card(card_id)
        if not card:
            return
        self._current_card_id = card["id"]
        self._current_card_data = card
        self._current_media_abs = list(card.get("media_abs_paths") or [])

        cat_map = {c["id"]: strip_leading_emoji(c["name"]) for c in self.model.list_categories()}
        cat_label = cat_map.get(card.get("category") or "", str(card.get("category") or ""))
        self.detail_stack.setCurrentIndex(1)
        self.hero_card.set_card(card, cat_label=cat_label, in_recipe=(card["id"] in self._recipe_ids))

        self.lbl_principles_body.setText(str(card.get("core_principles") or "（暂无核心原则记录）"))
        self.lbl_blueprint_body.setText(str(card.get("prompt_blueprint") or "（暂无提示词骨架）"))

        pitfalls = [str(p).strip() for p in (card.get("pitfalls") or []) if str(p).strip()]
        if pitfalls:
            self.card_pitfalls.setVisible(True)
            self.lbl_pitfalls_body.setText("\n".join(f"• {p}" for p in pitfalls))
        else:
            self.card_pitfalls.setVisible(False)
            self.lbl_pitfalls_body.clear()

        src_url = str(card.get("source_url") or "").strip()
        src_proj = str(card.get("source_project") or "").strip()
        if src_url or src_proj:
            self.card_source_bar.setVisible(True)
            info_parts = [p for p in (src_url, f"来源备注：{src_proj}" if src_proj else "") if p]
            self.lbl_source_info.setText("  |  ".join(info_parts))
            has_http = src_url.lower().startswith(("http://", "https://"))
            self.btn_open_source_url.setVisible(bool(src_url))
            self.btn_open_source_url.setEnabled(has_http or Path(src_url).exists())
            self.btn_copy_source_url.setVisible(bool(src_url))
        else:
            self.card_source_bar.setVisible(False)
            self.lbl_source_info.clear()

        self._refresh_media_preview()
        self.btn_play_slideshow.setEnabled(bool(self._image_media_paths()))
        self._request_ambient_backdrop(str(card.get("cover_abs_path") or ""))

    def _request_ambient_backdrop(self, cover_path: str) -> None:
        loader = get_async_thumb_loader()
        self._backdrop_gen = loader.bump_generation("atlas_wb_backdrop")
        if not cover_path or not Path(cover_path).is_file():
            self._backdrop_pix = None
            self.update()
            return
        hit = loader.request_blurred_backdrop(
            cover_path,
            max_w=420,
            max_h=240,
            blur_radius=20,
            scope="atlas_wb_backdrop",
            generation=self._backdrop_gen,
            key=self._current_card_id,
            on_ready=self._on_backdrop_ready,
        )
        if hit is not None and not hit.isNull():
            self._backdrop_pix = hit
            self.update()

    def _on_backdrop_ready(self, key: Any, pix: QPixmap) -> None:
        if str(key) != str(self._current_card_id):
            return
        self._backdrop_pix = pix
        self.update()

    def _clear_detail(self) -> None:
        self._current_card_id = ""
        self._current_card_data = None
        self._current_media_abs = []
        self._backdrop_pix = None
        self.detail_stack.setCurrentIndex(0)
        self.list_media.clear()
        self.update()

    def _refresh_media_preview(self):
        self.list_media.clear()
        for mp in self._current_media_abs:
            p = Path(mp)
            it = QListWidgetItem(p.name)
            it.setData(Qt.ItemDataRole.UserRole, mp)
            if p.suffix.lower() in IMAGE_EXTS and p.is_file():
                pix = load_scaled_pixmap_cached(p, 128, 128)
                if not pix.isNull():
                    it.setIcon(QIcon(pix))
            self.list_media.addItem(it)

    def _image_media_paths(self) -> list[str]:
        return [
            mp for mp in self._current_media_abs
            if mp and Path(mp).is_file() and Path(mp).suffix.lower() in IMAGE_EXTS
        ]

    def _on_open_source_url(self) -> None:
        src_url = str((self._current_card_data or {}).get("source_url") or "").strip()
        if not src_url:
            return
        if src_url.lower().startswith(("http://", "https://")):
            QDesktopServices.openUrl(QUrl(src_url))
        elif Path(src_url).exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(src_url))

    def _on_copy_source_url(self) -> None:
        src_url = str((self._current_card_data or {}).get("source_url") or "").strip()
        if not src_url:
            return
        _copy_to_clipboard(src_url)
        QToolTip.showText(
            self.btn_copy_source_url.mapToGlobal(self.btn_copy_source_url.rect().topLeft()),
            "已复制原片参考链接",
            self,
        )

    def _on_open_slideshow(self, start_path: str = "") -> None:
        imgs = self._image_media_paths()
        if not imgs:
            return
        start_idx = 0
        if start_path:
            try:
                norm_target = os.path.normcase(str(Path(start_path).resolve()))
                for i, p in enumerate(imgs):
                    if os.path.normcase(str(Path(p).resolve())) == norm_target:
                        start_idx = i
                        break
            except Exception:
                pass
        dlg = AtlasMediaSlideshowDialog(
            imgs,
            start_index=start_idx,
            card_title=str((self._current_card_data or {}).get("title") or ""),
            source_url=str((self._current_card_data or {}).get("source_url") or ""),
            parent=self,
        )
        dlg.exec()

    def _on_media_double_clicked(self, item: QListWidgetItem):
        mp = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not mp or not Path(mp).is_file():
            return
        if Path(mp).suffix.lower() in IMAGE_EXTS:
            self._on_open_slideshow(start_path=mp)
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(mp))

    # ── Hero Actions & CLI / AI Selection Helpers ───────────────────────────
    def _on_hero_pin_toggled(self, pinned: bool) -> None:
        if not self._current_card_id or not self.model.is_configured():
            return
        updated = self.model.set_card_pinned(self._current_card_id, pinned)
        if updated:
            cat_map = {c["id"]: strip_leading_emoji(c["name"]) for c in self.model.list_categories()}
            cl = cat_map.get(updated.get("category") or "", str(updated.get("category") or ""))
            updated["cat_label"] = cl
            updated["cat_short"] = cl[:2] if cl else "图鉴"
            updated["cover_abs"] = str(updated.get("cover_abs_path") or "")
            self.cards_model.update_card_in_place(updated)
            self._display_card(updated["id"])

    def _on_hero_recipe_toggled(self, add: bool) -> None:
        if not self._current_card_id:
            return
        if add and self._current_card_id not in self._recipe_ids:
            self._recipe_ids.append(self._current_card_id)
        elif not add and self._current_card_id in self._recipe_ids:
            self._recipe_ids.remove(self._current_card_id)
        self.hero_card.set_recipe_active(self._current_card_id in self._recipe_ids)
        self._update_recipe_dock_ui()

    def _on_copy_current_cli(self) -> None:
        if not self._current_card_data:
            return
        alias = str(self._current_card_data.get("cli_alias") or "").strip()
        target = f"#{alias}" if alias else str(self._current_card_data.get("id") or "")
        snippet = f'flowcue_get_atlas_card(card_id="{target}")'
        _copy_to_clipboard(snippet)
        QToolTip.showText(
            self.hero_card.btn_hero_copy_cli.mapToGlobal(self.hero_card.btn_hero_copy_cli.rect().topLeft()),
            f"已复制 CLI 调用：{snippet}",
            self.hero_card,
        )

    def _on_copy_blueprint(self) -> None:
        if not self._current_card_data:
            return
        bp = str(self._current_card_data.get("prompt_blueprint") or "").strip()
        if not bp:
            return
        _copy_to_clipboard(bp)
        QToolTip.showText(
            self.btn_copy_blueprint.mapToGlobal(self.btn_copy_blueprint.rect().topLeft()),
            "已复制提示词骨架",
            self,
        )

    def _on_edit_current_card(self) -> None:
        if not self.model.is_configured() or not self._current_card_data:
            return
        dlg = AtlasCardEditorDialog(self.model, card_data=self._current_card_data, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.saved_card:
            self._current_card_id = dlg.saved_card["id"]
            self.reload_atlas()

    def build_cli_recipe_json(self) -> dict[str, Any]:
        """Build structured `atlas_recipe` payload for CLI/MCP story pipeline intake."""
        ids = list(self._recipe_ids)
        by_cat: dict[str, list[str]] = {}
        aliases: dict[str, str] = {}
        for cid in ids:
            c = self.model.get_card(cid)
            if not c:
                continue
            cat = str(c.get("category") or "other")
            by_cat.setdefault(cat, []).append(cid)
            if c.get("cli_alias"):
                aliases[cid] = f"#{c['cli_alias']}"
        return {
            "atlas_recipe": {
                "card_ids": ids,
                "by_category": by_cat,
                "aliases": aliases,
            }
        }

    def build_cli_recipe_prompt(self) -> str:
        """Build copy-ready CLI instruction instructing Antigravity / Codex to invoke selected cards."""
        if not self._recipe_ids:
            return "请在创作图鉴中勾选至少一张卡牌加入 CLI 配方篮，或直接调用 `flowcue_list_atlas_index()` 浏览。"
        lines = ["请调用 FlowCue MCP 读取以下指定创作图鉴卡牌，并严格按各自 `target_stages` 融入当前项目创作："]
        for cid in self._recipe_ids:
            c = self.model.get_card(cid)
            if not c:
                continue
            ref = f"#{c['cli_alias']}" if c.get("cli_alias") else cid
            st_lbls = "/".join(c.get("target_stages") or []) or "all"
            lines.append(f"- `{c['title']}` [{c.get('category')}, {st_lbls}] -> `flowcue_get_atlas_card(card_id=\"{ref}\")`")
        return "\n".join(lines)

    def _update_recipe_dock_ui(self) -> None:
        n = len(self._recipe_ids)
        has = n > 0
        self.btn_copy_cli_prompt.setEnabled(has)
        self.btn_copy_recipe_json.setEnabled(has)
        self.btn_clear_recipe.setEnabled(has)
        if not has:
            self.lbl_recipe_summary.setText("CLI 配方篮：未挑选（点左侧「加入配方」生成 CLI 调用清单）")
        else:
            titles = []
            for cid in self._recipe_ids[:2]:
                c = self.model.get_card(cid) if self.model.is_configured() else None
                titles.append(c["title"] if c else cid)
            tail = f" 等 {n} 张" if n > 2 else f"（{n} 张）"
            self.lbl_recipe_summary.setText("CLI 配方篮：" + "、".join(titles) + tail)

    def _on_copy_cli_recipe_prompt(self) -> None:
        txt = self.build_cli_recipe_prompt()
        _copy_to_clipboard(txt)
        QToolTip.showText(
            self.btn_copy_cli_prompt.mapToGlobal(self.btn_copy_cli_prompt.rect().topLeft()),
            f"已复制 {len(self._recipe_ids)} 张图鉴 CLI 指令",
            self,
        )

    def _on_copy_cli_recipe_json(self) -> None:
        raw = json.dumps(self.build_cli_recipe_json(), ensure_ascii=False, indent=2)
        _copy_to_clipboard(raw)
        QToolTip.showText(
            self.btn_copy_recipe_json.mapToGlobal(self.btn_copy_recipe_json.rect().topLeft()),
            "已复制 `atlas_recipe` JSON",
            self,
        )

    def _on_clear_recipe(self) -> None:
        self._recipe_ids.clear()
        if self._current_card_data:
            self.hero_card.set_recipe_active(False)
        self._update_recipe_dock_ui()

    # ── Existing CRUD & AI Distill Public Handlers (100% compatible) ────────
    def on_new_card(self):
        if not self.model.is_configured():
            return
        dlg = AtlasCardEditorDialog(
            self.model,
            card_data=None,
            default_category=self._active_category or "plot",
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.saved_card:
            self._current_card_id = dlg.saved_card["id"]
            self.reload_atlas()

    def on_attach_media(self):
        if not self.model.is_configured() or not self._current_card_data:
            return
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "添加参考图片或视频到当前图鉴卡牌",
            "",
            "Media (*.png *.jpg *.jpeg *.webp *.bmp *.mp4 *.mov *.mkv)",
        )
        if not files:
            return
        saved = self.model.save_card(self._current_card_data, attach_media_paths=files)
        self._current_card_id = saved["id"]
        self.reload_atlas()

    def on_delete_card(self):
        if not self._current_card_id or not self.model.is_configured():
            return
        title = str((self._current_card_data or {}).get("title") or self._current_card_id)
        if QMessageBox.question(self, "确认删除", f"确定要删除当前图鉴卡牌吗？\n({title})") != QMessageBox.StandardButton.Yes:
            return
        cid = self._current_card_id
        self.model.delete_card(cid)
        if cid in self._recipe_ids:
            self._recipe_ids.remove(cid)
        self._current_card_id = ""
        self.reload_atlas()

    def on_add_category(self):
        if not self.model.is_configured():
            return
        name, ok = QInputDialog.getText(self, "新建图鉴板块", "请输入新板块名称（如：分屏转场 / 宗教符号）：")
        if ok and name.strip():
            cat = self.model.add_category(name.strip())
            self._active_category = cat["id"]
            self.reload_atlas()

    def on_export_zip(self):
        if not self.model.is_configured():
            return
        zp, _ = QFileDialog.getSaveFileName(self, "导出创作图鉴备份", "FlowCue_CreativeAtlas.zip", "ZIP (*.zip)")
        if zp:
            self.model.export_cards_zip(None, zp)
            QMessageBox.information(self, "导出成功", f"已将全部图鉴卡牌打包导出至：\n{zp}")

    def on_import_zip(self):
        if not self.model.is_configured():
            return
        zp, _ = QFileDialog.getOpenFileName(self, "导入创作图鉴备份", "", "ZIP (*.zip)")
        if zp:
            cnt = self.model.import_cards_zip(zp)
            self.reload_atlas()
            QMessageBox.information(self, "导入完成", f"成功导入 {cnt} 张图鉴卡牌。")

    def on_distill_via_ai(self):
        if not self.model.is_configured():
            self.on_open_atlas_path_settings()
            return
        dlg = AtlasDistillDialog(self.model, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        if self.agy_runner is None:
            QMessageBox.warning(self, "AI 调度器不可用", "未连接 Antigravity Runner。")
            return
        payload = dlg.payload()
        title_label = payload.get("title_hint") or (
            "全板块图鉴提炼" if payload.get("category") == "auto" else f"图鉴提炼_{payload.get('category')}"
        )
        ctx = {
            "atlas_root_dir": str(self.model.root_dir),
            "distill_request": payload,
            "categories": self.model.list_categories(),
        }
        job = self.agy_runner.submit_stage(
            STAGE_DISTILL_ATLAS_CARD,
            title_label,
            project_dir=str(self.model.root_dir),
            context=ctx,
        )
        QMessageBox.information(
            self,
            "已加入 AI 提炼队列",
            f"任务「{job.get('stage_label') or title_label}」已提交后台分析。\n"
            "AI 总结完成后将自动调用 MCP `flowcue_save_atlas_card` 写入图鉴并刷新本界面！",
        )
