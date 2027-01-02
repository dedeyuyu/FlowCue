# -*- coding: utf-8 -*-
"""
Quick-Review helper widgets for StoryReviewWidget:
- _FlowLayout: responsive wrapping layout so top-level batch action & filter bars stay compact.
- _CardThumbRunnable: bounded QThreadPool thumbnail + (duration, width, height) extractor using OpenCV.
- _StoryReviewCard: single-segment portrait card modeled on VisualReviewTabWidget._ReviewMediaCard
  (idle static 1st frame, hover blank area = high-speed muted scrub, hover video = audio precision preview).
- _StoryClipPreviewDialog: lightweight modal player with seek bar & quick review buttons for double-click /精播.
"""

from __future__ import annotations

from pathlib import Path
import time
from typing import Any

from PyQt6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QRect,
    QRunnable,
    QSize,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QDesktopServices, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QMenu,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from models.story_edit_notes import SEGMENT_TAG_COLOR_MAP

try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PyQt6.QtMultimediaWidgets import QVideoWidget
    HAS_QTMULTIMEDIA = True
except Exception:
    HAS_QTMULTIMEDIA = False
    QAudioOutput = None
    QMediaPlayer = None
    QVideoWidget = None

try:
    from PyQt6.QtMultimedia import QVideoSink
except Exception:
    QVideoSink = None

try:
    import cv2
except Exception:
    cv2 = None


STORY_CARD_SIZE_PRESETS: dict[str, tuple[int, int]] = {
    "小图": (150, 266),
    "中图": (210, 372),
    "大图": (280, 496),
}

_PLATFORM_BADGE_MAP: dict[str, str] = {
    "muse": "🎨 Muse",
    "flow": "🌊 Flow",
    "pixverse": "🎞️ PixVerse",
    "dola": "🌱 Dola",
    "colab_h3": "☁️ Colab H3",
    "runninghub": "⚡ RH H3",
}


def format_story_clock(sec: float) -> str:
    s = max(0.0, float(sec))
    mins = int(s // 60)
    rem = s - mins * 60
    return f"{mins:02d}:{rem:04.1f}"


def format_story_size_mb(size_bytes: int | float) -> str:
    b = max(0.0, float(size_bytes or 0))
    if b <= 0:
        return ""
    if b < 1024 * 1024:
        return f"{b / 1024.0:.0f} KB"
    return f"{b / (1024.0 * 1024.0):.1f} MB"


def format_platform_label(seg: dict[str, Any]) -> str:
    plat = str((seg or {}).get("platform") or "").strip().lower()
    if plat in _PLATFORM_BADGE_MAP:
        return _PLATFORM_BADGE_MAP[plat]
    if plat.startswith("flow"):
        return "🌊 Flow"
    return plat or ""


class _FlowLayout(QLayout):
    """Standard PyQt6 responsive flow layout with tiny minimumSizeHint width."""

    def __init__(self, parent=None, margin: int = 0, h_spacing: int = 5, v_spacing: int = 4):
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h_space = int(h_spacing)
        self._v_space = int(v_spacing)
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item: QLayoutItem):
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, max(120, int(width)), 0), test_only=True)

    def setGeometry(self, rect: QRect):
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize(0, 0)
        for item in self._items:
            w = item.widget()
            if w is not None and w.isHidden():
                continue
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = eff.x()
        y = eff.y()
        line_h = 0
        for item in self._items:
            w = item.widget()
            if w is not None and w.isHidden():
                continue
            sz = item.sizeHint()
            next_x = x + sz.width() + self._h_space
            if next_x - self._h_space > eff.right() + 1 and line_h > 0:
                x = eff.x()
                y = y + line_h + self._v_space
                next_x = x + sz.width() + self._h_space
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), sz))
            x = next_x
            line_h = max(line_h, sz.height())
        return y + line_h - rect.y() + m.bottom()


class _StoryCircularSpinner(QWidget):
    """Lightweight QPainter rotating circular loading ring (matches VisualReviewTabWidget)."""

    def __init__(self, size: int = 44, parent=None):
        super().__init__(parent)
        self._angle = 0
        self.setFixedSize(size, size)
        self._timer = QTimer(self)
        self._timer.setInterval(28)
        self._timer.timeout.connect(self._step)

    def start(self):
        if not self._timer.isActive():
            self._timer.start()

    def stop(self):
        if self._timer.isActive():
            self._timer.stop()

    def _step(self):
        self._angle = (self._angle + 10) % 360
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        m = 5
        rect = self.rect().adjusted(m, m, -m, -m)
        p.setPen(QPen(QColor("#CBD5E1"), 4))
        p.drawEllipse(rect)
        arc_pen = QPen(QColor("#2563EB"), 4)
        arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(arc_pen)
        p.drawArc(rect, -self._angle * 16, 115 * 16)
        p.end()


class _StoryLoadingOverlay(QWidget):
    """Centered circular spinner + progress bar shown while lazily loading StoryReview cards."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        outer = QVBoxLayout(self)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        card = QFrame()
        card.setFixedWidth(360)
        card.setStyleSheet(
            "QFrame { background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 12px; }"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(24, 22, 24, 22)
        lay.setSpacing(10)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.spinner = _StoryCircularSpinner(46, card)
        lay.addWidget(self.spinner, 0, Qt.AlignmentFlag.AlignCenter)

        self.lbl_title = QLabel("正在载入审片素材...")
        self.lbl_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_title.setStyleSheet("font-size: 14px; font-weight: bold; color: #0F172A; border: none;")
        lay.addWidget(self.lbl_title)

        self.progress = QProgressBar()
        self.progress.setFixedHeight(8)
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 0)
        self.progress.setStyleSheet(
            "QProgressBar { background: #E2E8F0; border: none; border-radius: 4px; }"
            "QProgressBar::chunk { background: #2563EB; border-radius: 4px; }"
        )
        lay.addWidget(self.progress)

        self.lbl_detail = QLabel("请稍候，正在准备分镜卡片与首帧封面...")
        self.lbl_detail.setWordWrap(True)
        self.lbl_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_detail.setStyleSheet("font-size: 11px; color: #64748B; border: none;")
        lay.addWidget(self.lbl_detail)

        outer.addWidget(card, 0, Qt.AlignmentFlag.AlignCenter)

    def start_loading(self, title: str = "正在载入审片素材...", detail: str = "请稍候，正在准备分镜卡片与首帧封面..."):
        self.lbl_title.setText(title)
        self.lbl_detail.setText(detail)
        self.progress.setRange(0, 0)
        self.spinner.start()

    def set_progress(self, current: int, total: int, detail: str):
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(max(0, min(total, current)))
        else:
            self.progress.setRange(0, 0)
        self.lbl_detail.setText(detail)

    def stop_loading(self):
        self.spinner.stop()


class _StoryVideoSinkWidget(QWidget):
    """Pure non-native QWidget backed by QVideoSink (zero Win32 HWND creation or reparenting jitter)."""

    first_frame_ready = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setMouseTracking(True)
        self._frame_img: QImage | None = None
        self._token: int = 0
        self._emitted_token: int = -1
        self._last_frame_ts: float = 0.0
        self.sink = QVideoSink(self) if QVideoSink is not None else None
        if self.sink is not None:
            self.sink.videoFrameChanged.connect(self._on_video_frame)

    def begin_playback(self) -> int:
        self._token += 1
        self._frame_img = None
        self._last_frame_ts = 0.0
        if self.isVisible():
            self.update()
        return self._token

    def clear_frame(self):
        self._token += 1
        self._frame_img = None
        self._last_frame_ts = 0.0
        if self.isVisible():
            self.update()

    def _on_video_frame(self, frame):
        if frame is None or not frame.isValid():
            return
        need_first = (self._emitted_token != self._token)
        if not need_first:
            if not self.isVisible():
                return
            now = time.monotonic()
            if now - self._last_frame_ts < 0.030:
                return
        try:
            img = frame.toImage()
        except Exception:
            return
        if img is None or img.isNull():
            return
        dpr = float(self.devicePixelRatioF() or 1.0)
        target_w = max(64, int(self.width() * dpr))
        target_h = max(64, int(self.height() * dpr))
        if self.width() > 0 and self.height() > 0 and img.width() > target_w * 1.5:
            img = img.scaled(
                target_w,
                target_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation,
            )
        self._last_frame_ts = time.monotonic()
        self._frame_img = img
        if need_first:
            self._emitted_token = self._token
            self.first_frame_ready.emit(self._token)
        if self.isVisible():
            self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        rect = self.rect()
        p.fillRect(rect, QColor("#0F172A"))
        img = self._frame_img
        if img is not None and not img.isNull() and rect.width() > 0 and rect.height() > 0:
            scaled_sz = img.size().scaled(rect.size(), Qt.AspectRatioMode.KeepAspectRatio)
            x = rect.x() + (rect.width() - scaled_sz.width()) // 2
            y = rect.y() + (rect.height() - scaled_sz.height()) // 2
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            p.drawImage(QRect(x, y, scaled_sz.width(), scaled_sz.height()), img)
        p.end()


class _CardThumbSignals(QObject):
    ready = pyqtSignal(int, int, object, object, object)  # (gen, seg_idx, cache_key, qimg, meta_dict)


class _CardThumbRunnable(QRunnable):
    """Background first-frame + metadata extractor (disk cache -> OpenCV -> single-process FFmpeg)."""

    def __init__(self, gen: int, seg_idx: int, video_path: Path, signals: _CardThumbSignals):
        super().__init__()
        self._gen = int(gen)
        self._seg_idx = int(seg_idx)
        self._video_path = Path(video_path)
        self._signals = signals
        self.setAutoDelete(True)

    def run(self):
        meta: dict[str, Any] = {}
        key = None
        qimg = None
        try:
            from services.thumb_cache import extract_video_first_frame_and_meta, video_cover_cache_key

            key = video_cover_cache_key(self._video_path)
            if key is None:
                self._signals.ready.emit(self._gen, self._seg_idx, None, None, meta)
                return
            meta["size_bytes"] = int(key[2])
            qimg, extracted_meta = extract_video_first_frame_and_meta(
                self._video_path,
                max_edge=640,
                cache_key=key,
            )
            if isinstance(extracted_meta, dict):
                meta.update(extracted_meta)
        except Exception:
            pass
        try:
            self._signals.ready.emit(self._gen, self._seg_idx, key, qimg, meta)
        except RuntimeError:
            pass


class _RefImageThumbRunnable(QRunnable):
    """Background thumbnail loader for ungenerated segments' reference PNGs (never blocks GUI thread)."""

    def __init__(self, gen: int, seg_idx: int, image_paths: list[str], signals: _CardThumbSignals):
        super().__init__()
        self._gen = int(gen)
        self._seg_idx = int(seg_idx)
        self._image_paths = [str(p) for p in (image_paths or []) if p]
        self._signals = signals
        self.setAutoDelete(True)

    def run(self):
        qimg = None
        for raw in self._image_paths:
            try:
                ip = Path(raw)
                if not ip.is_file():
                    continue
                img = QImage(str(ip))
                if img.isNull():
                    continue
                if img.height() > 560:
                    img = img.scaledToHeight(560, Qt.TransformationMode.FastTransformation)
                qimg = img
                break
            except Exception:
                continue
        try:
            self._signals.ready.emit(self._gen, self._seg_idx, None, qimg, {"is_ref": True})
        except RuntimeError:
            pass


class _StoryReviewCard(QFrame):
    """Single-segment Quick-Review row card (portrait video left, spacious blank hover zone + controls right)."""

    clicked = pyqtSignal(int)
    double_clicked = pyqtSignal(int)
    video_clicked = pyqtSignal(int)
    pointer_activity = pyqtSignal(object)
    quick_approve = pyqtSignal(int)
    quick_edit = pyqtSignal(int)
    quick_rework = pyqtSignal(int)
    quick_insert = pyqtSignal(int, str)  # (seg_index, "before" | "after")
    quick_color_menu = pyqtSignal(int, object)
    open_external = pyqtSignal(int)

    def __init__(
        self,
        seg_index: int,
        seg: dict[str, Any],
        *,
        has_video: bool,
        video_size: tuple[int, int] = (210, 372),
        display_badge: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self.seg_index = int(seg_index)
        self.seg = seg
        self.has_video = bool(has_video)
        self._vid_w = max(120, int(video_size[0]))
        self._vid_h = max(210, int(video_size[1]))
        self._selected = False
        self._thumb_pix: QPixmap | None = None
        self._cover_scaled: QPixmap | None = None
        self._is_ref_fallback = False
        self._meta_info: dict[str, Any] = {}
        self._hover_zone = ""  # "" | "row_blank" | "video" | "locked"
        self._cached_state_sig: tuple | None = None
        self._cached_border_sig: tuple | None = None
        self._note_mode = "none"
        self._approved = False
        self._tag_color = ""
        self._size_bytes = 0

        vp = str(seg.get("video_path") or "")
        if self.has_video and vp:
            try:
                self._size_bytes = int(Path(vp).stat().st_size)
            except OSError:
                self._size_bytes = 0

        self.setObjectName("storyQuickCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self._vid_h + 14)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(
            lambda pos: self.quick_color_menu.emit(self.seg_index, self.mapToGlobal(pos))
        )

        root = QHBoxLayout(self)
        root.setContentsMargins(7, 7, 10, 7)
        root.setSpacing(12)

        # Left: Portrait video / cover preview box
        self.preview_stack = None
        self.lbl_cover = None
        self.video_host = None
        self.preview_stack = QStackedWidget()
        self.preview_stack.setFixedSize(self._vid_w, self._vid_h)
        self.preview_stack.setMouseTracking(True)

        self.lbl_cover = QLabel("🎬 加载首帧..." if self.has_video else "⏳ 未生成\n\n可先标色/写备注")
        self.lbl_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_cover.setWordWrap(True)
        self.lbl_cover.setMouseTracking(True)
        self.lbl_cover.setStyleSheet(
            "color: #94A3B8; font-size: 11px; background: #0F172A; border-radius: 6px; border: none;"
            if self.has_video
            else "color: #C2410C; font-size: 11px; font-weight: bold; background: #FFF7ED; border-radius: 6px; border: none;"
        )
        self.preview_stack.addWidget(self.lbl_cover)

        self.video_host = QWidget()
        self.video_host.setMouseTracking(True)
        self.video_host.setStyleSheet("background: #0F172A; border-radius: 6px; border: none;")
        self.video_host_layout = QVBoxLayout(self.video_host)
        self.video_host_layout.setContentsMargins(0, 0, 0, 0)
        self.video_host_layout.setSpacing(0)
        self.preview_stack.addWidget(self.video_host)
        self.preview_stack.installEventFilter(self)
        self.lbl_cover.installEventFilter(self)
        self.video_host.installEventFilter(self)
        root.addWidget(self.preview_stack, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        # Right: Info + generous blank hover zone + quick action row
        right = QVBoxLayout()
        right.setContentsMargins(0, 2, 0, 2)
        right.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(6)

        self._is_r_new = bool(seg.get("is_r_new") or str(seg.get("name") or "").startswith("R-新增"))
        badge_txt = str(display_badge or "").strip() or (f"#{self.seg_index + 1:02d}")
        self._display_badge = badge_txt
        self.lbl_idx = QLabel(badge_txt)
        self.lbl_idx.setStyleSheet(
            (
                "font-size: 11px; font-weight: bold; color: #FFFFFF; background: #7C3AED; "
                "border-radius: 5px; padding: 2px 7px; border: none;"
            )
            if self._is_r_new
            else (
                "font-size: 12px; font-weight: bold; color: #FFFFFF; background: #334155; "
                "border-radius: 5px; padding: 2px 7px; border: none;"
            )
        )
        hdr.addWidget(self.lbl_idx, 0)

        seg_name = str(seg.get("name") or f"segment_{self.seg_index + 1}")
        self.lbl_name = QLabel(seg_name)
        self.lbl_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_name.setMinimumWidth(60)
        self.lbl_name.setToolTip(f"#{self.seg_index + 1:02d} {seg_name}\n{vp}" if vp else seg_name)
        self.lbl_name.setStyleSheet(
            "font-size: 13px; font-weight: bold; color: #0F172A; border: none; background: transparent;"
        )
        hdr.addWidget(self.lbl_name, 1)

        self.lbl_badge = QLabel("")
        self.lbl_badge.setStyleSheet(
            "font-size: 11px; font-weight: bold; padding: 2px 8px; border-radius: 9px; border: none;"
        )
        hdr.addWidget(self.lbl_badge, 0)

        self.lbl_color_tag = QLabel("")
        self.lbl_color_tag.setVisible(False)
        hdr.addWidget(self.lbl_color_tag, 0)
        right.addLayout(hdr)

        # Live hover play indicator (fixed height prevents layout shift when switching states)
        self.lbl_play_state = QLabel("")
        self.lbl_play_state.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.lbl_play_state.setFixedHeight(22)
        self.lbl_play_state.setWordWrap(False)
        right.addWidget(self.lbl_play_state)

        # Meta strip (Ignored horizontal policy prevents width jitter when duration/resolution arrives)
        self.lbl_meta = QLabel("")
        self.lbl_meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.lbl_meta.setFixedHeight(18)
        self.lbl_meta.setStyleSheet("font-size: 11px; color: #64748B; border: none; background: transparent;")
        self._update_meta_label()
        right.addWidget(self.lbl_meta)

        # Existing note preview (edit = blue, rework = rose)
        self.lbl_note_preview = QLabel("")
        self.lbl_note_preview.setWordWrap(True)
        self.lbl_note_preview.setMaximumHeight(110)
        self.lbl_note_preview.setVisible(False)
        right.addWidget(self.lbl_note_preview)

        # Generous blank vertical hover sweep zone
        right.addStretch(1)

        # Bottom quick-action buttons (wrapping neatly when narrow)
        act_wrap = QWidget()
        act_wrap.setStyleSheet("background: transparent; border: none;")
        act_wrap.setMouseTracking(True)
        act_lay = _FlowLayout(act_wrap, margin=0, h_spacing=5, v_spacing=4)

        self.btn_pass = QPushButton("✅ 通过")
        self.btn_pass.setFixedHeight(27)
        self.btn_pass.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pass.setStyleSheet(
            "QPushButton { background: #10B981; color: white; font-size: 11px; font-weight: bold; padding: 0 9px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background: #059669; }"
        )
        self.btn_pass.clicked.connect(lambda: self.quick_approve.emit(self.seg_index))
        act_lay.addWidget(self.btn_pass)

        self.btn_edit = QPushButton("✂️ 备注")
        self.btn_edit.setFixedHeight(27)
        self.btn_edit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_edit.setToolTip("暂停播放并在右侧填写剪辑备注")
        self.btn_edit.setStyleSheet(
            "QPushButton { background: #E0F2FE; color: #0369A1; font-size: 11px; font-weight: bold; padding: 0 9px; border-radius: 5px; border: 1px solid #7DD3FC; }"
            "QPushButton:hover { background: #0284C7; color: white; }"
        )
        self.btn_edit.clicked.connect(lambda: self.quick_edit.emit(self.seg_index))
        act_lay.addWidget(self.btn_edit)

        self.btn_rework = QPushButton("🔁 返修")
        self.btn_rework.setFixedHeight(27)
        self.btn_rework.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_rework.setToolTip("暂停播放、标记返修并在右侧填写返修意见")
        self.btn_rework.setStyleSheet(
            "QPushButton { background: #FFE4E6; color: #BE123C; font-size: 11px; font-weight: bold; padding: 0 9px; border-radius: 5px; border: 1px solid #FDA4AF; }"
            "QPushButton:hover { background: #E11D48; color: white; }"
        )
        self.btn_rework.clicked.connect(lambda: self.quick_rework.emit(self.seg_index))
        act_lay.addWidget(self.btn_rework)

        self.btn_insert = QPushButton("➕ 插片段")
        self.btn_insert.setFixedHeight(27)
        self.btn_insert.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_insert.setToolTip("在此片段上方或下方插入新增片段（独立 R-新增 命名，不破坏原有片段编号与视频）")
        self.btn_insert.setStyleSheet(
            "QPushButton { background: #F3E8FF; color: #6D28D9; font-size: 11px; font-weight: bold; padding: 0 8px; border-radius: 5px; border: 1px solid #C4B5FD; }"
            "QPushButton:hover { background: #7C3AED; color: white; }"
        )
        self.btn_insert.clicked.connect(self._show_insert_menu)
        act_lay.addWidget(self.btn_insert)

        self.btn_color = QPushButton("🎨 标色")
        self.btn_color.setFixedHeight(27)
        self.btn_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_color.setToolTip("给此片段打上自定义颜色标记（右键卡片也可标色）")
        self.btn_color.setStyleSheet(
            "QPushButton { background: #F1F5F9; color: #334155; font-size: 11px; font-weight: bold; padding: 0 8px; border-radius: 5px; border: 1px solid #CBD5E1; }"
            "QPushButton:hover { background: #E2E8F0; }"
        )
        self.btn_color.clicked.connect(
            lambda: self.quick_color_menu.emit(
                self.seg_index, self.btn_color.mapToGlobal(QPoint(0, self.btn_color.height()))
            )
        )
        act_lay.addWidget(self.btn_color)

        self.btn_zoom = QPushButton("🔍 精播")
        self.btn_zoom.setFixedHeight(27)
        self.btn_zoom.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_zoom.setToolTip("打开带进度条的高清播放器逐帧复核（也可双击卡片）")
        self.btn_zoom.setVisible(self.has_video)
        self.btn_zoom.setStyleSheet(
            "QPushButton { background: #EDE9FE; color: #5B21B6; font-size: 11px; font-weight: bold; padding: 0 8px; border-radius: 5px; border: 1px solid #C4B5FD; }"
            "QPushButton:hover { background: #7C3AED; color: white; }"
        )
        self.btn_zoom.clicked.connect(lambda: self.double_clicked.emit(self.seg_index))
        act_lay.addWidget(self.btn_zoom)

        self.btn_ext = QPushButton("↗")
        self.btn_ext.setFixedSize(28, 27)
        self.btn_ext.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ext.setToolTip("使用系统默认播放器打开此视频")
        self.btn_ext.setVisible(self.has_video)
        self.btn_ext.setStyleSheet(
            "QPushButton { background: #F1F5F9; color: #475569; font-size: 11px; font-weight: bold; border-radius: 5px; border: 1px solid #CBD5E1; }"
            "QPushButton:hover { background: #CBD5E1; }"
        )
        self.btn_ext.clicked.connect(lambda: self.open_external.emit(self.seg_index))
        act_lay.addWidget(self.btn_ext)

        right.addWidget(act_wrap)
        root.addLayout(right, 1)

        self.set_hover_play_state("")
        self._apply_card_frame_style()

    def _show_insert_menu(self):
        menu = QMenu(self)
        act_before = menu.addAction("⬆️ 在此片段上方插入新增片段 (R-新增)")
        act_after = menu.addAction("⬇️ 在此片段下方插入新增片段 (R-新增)")
        chosen = menu.exec(self.btn_insert.mapToGlobal(QPoint(0, self.btn_insert.height())))
        if chosen == act_before:
            self.quick_insert.emit(self.seg_index, "before")
        elif chosen == act_after:
            self.quick_insert.emit(self.seg_index, "after")

    def _update_meta_label(self):
        parts: list[str] = []
        plat = format_platform_label(self.seg)
        if plat:
            parts.append(plat)
        dur = float((self._meta_info or {}).get("duration") or 0.0)
        if dur > 0.05:
            parts.append(f"⏱ {dur:.1f}s")
        elif self.seg.get("duration"):
            try:
                parts.append(f"目标 {int(self.seg['duration'])}s")
            except Exception:
                pass
        w = int((self._meta_info or {}).get("width") or 0)
        h = int((self._meta_info or {}).get("height") or 0)
        if w > 0 and h > 0:
            parts.append(f"{w}×{h}")
        sz_b = int((self._meta_info or {}).get("size_bytes") or self._size_bytes or 0)
        sz_s = format_story_size_mb(sz_b)
        if sz_s:
            parts.append(sz_s)
        if not self.has_video:
            parts.append("⏳ 尚未生成视频文件")
        self.lbl_meta.setText("  ·  ".join(parts))

    def set_video_size(self, vid_w: int, vid_h: int):
        self._vid_w = max(120, int(vid_w))
        self._vid_h = max(210, int(vid_h))
        self.setFixedHeight(self._vid_h + 14)
        self._resize_preview_box_for_aspect()
        if self._thumb_pix is not None and not self._thumb_pix.isNull():
            self._apply_cover_pixmap(self._thumb_pix)

    def _resize_preview_box_for_aspect(self):
        w = int((self._meta_info or {}).get("width") or 0)
        h = int((self._meta_info or {}).get("height") or 0)
        if w > 0 and h > 0 and w > int(h * 1.15):
            want_w = min(460, max(self._vid_w, int(round(self._vid_h * 0.72 * (w / max(1, h))))))
        else:
            want_w = self._vid_w
        if self.preview_stack.width() != want_w or self.preview_stack.height() != self._vid_h:
            self.preview_stack.setFixedSize(want_w, self._vid_h)

    def _apply_cover_pixmap(self, pix: QPixmap):
        target = self.preview_stack.contentsRect().size()
        if target.width() <= 0 or target.height() <= 0:
            target = self.preview_stack.size()
        self._cover_scaled = pix.scaled(
            target,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.lbl_cover.setPixmap(self._cover_scaled)

    def set_thumbnail(self, pix: QPixmap | None, meta: dict[str, Any] | None = None, *, is_ref: bool = False):
        if isinstance(meta, dict) and meta:
            self._meta_info.update(meta)
            self._resize_preview_box_for_aspect()
            self._update_meta_label()
        if pix is not None and not pix.isNull():
            self._thumb_pix = pix
            self._is_ref_fallback = bool(is_ref)
            self._apply_cover_pixmap(pix)
        elif not self.has_video:
            self._cover_scaled = None
            self.lbl_cover.clear()
            self.lbl_cover.setText("⏳ 未生成\n\n可先标色/写备注")
        elif self._thumb_pix is None:
            self.lbl_cover.setText("🎞️ 视频")

    def set_selected(self, selected: bool):
        want = bool(selected)
        if self._selected == want:
            return
        self._selected = want
        self._apply_card_frame_style()

    def refresh_note_state(self, st: dict[str, Any], *, has_video: bool | None = None):
        if has_video is not None and bool(has_video) != self.has_video:
            self.has_video = bool(has_video)
            self.btn_zoom.setVisible(self.has_video)
            self.btn_ext.setVisible(self.has_video)
            self._update_meta_label()
            self.set_hover_play_state(self._hover_zone if self.has_video else "")

        mode = str(st.get("note_mode") or "none")
        approved = bool(st.get("approved"))
        tag_color = str(st.get("tag_color") or "").strip().lower()
        note_txt = str(st.get("rework_note") if mode in ("rework", "reworked") else st.get("edit_note") or "").strip()

        sig = (mode, approved, tag_color, note_txt[:180], self.has_video)
        if sig == self._cached_state_sig:
            return
        self._cached_state_sig = sig
        self._note_mode = mode
        self._approved = approved
        self._tag_color = tag_color

        if mode == "rework":
            self.lbl_badge.setText("🔁 需返修")
            self.lbl_badge.setStyleSheet(
                "font-size: 11px; font-weight: bold; padding: 2px 8px; border-radius: 9px; "
                "background: #E11D48; color: white; border: none;"
            )
            self.lbl_idx.setStyleSheet(
                "font-size: 12px; font-weight: bold; color: white; background: #E11D48; "
                "border-radius: 5px; padding: 2px 7px; border: none;"
            )
        elif mode == "reworked":
            self.lbl_badge.setText("🔄 已返修")
            self.lbl_badge.setStyleSheet(
                "font-size: 11px; font-weight: bold; padding: 2px 8px; border-radius: 9px; "
                "background: #D97706; color: white; border: none;"
            )
            self.lbl_idx.setStyleSheet(
                "font-size: 12px; font-weight: bold; color: white; background: #D97706; "
                "border-radius: 5px; padding: 2px 7px; border: none;"
            )
        elif mode == "edit":
            self.lbl_badge.setText("✂️ 剪辑备注")
            self.lbl_badge.setStyleSheet(
                "font-size: 11px; font-weight: bold; padding: 2px 8px; border-radius: 9px; "
                "background: #0284C7; color: white; border: none;"
            )
            self.lbl_idx.setStyleSheet(
                "font-size: 12px; font-weight: bold; color: white; background: #0284C7; "
                "border-radius: 5px; padding: 2px 7px; border: none;"
            )
        elif approved:
            self.lbl_badge.setText("✅ 已通过")
            self.lbl_badge.setStyleSheet(
                "font-size: 11px; font-weight: bold; padding: 2px 8px; border-radius: 9px; "
                "background: #16A34A; color: white; border: none;"
            )
            self.lbl_idx.setStyleSheet(
                "font-size: 12px; font-weight: bold; color: white; background: #16A34A; "
                "border-radius: 5px; padding: 2px 7px; border: none;"
            )
        elif not self.has_video:
            self.lbl_badge.setText("⏳ 未生成")
            self.lbl_badge.setStyleSheet(
                "font-size: 11px; font-weight: bold; padding: 2px 8px; border-radius: 9px; "
                "background: #FFEDD5; color: #C2410C; border: 1px dashed #FB923C;"
            )
            self.lbl_idx.setStyleSheet(
                "font-size: 12px; font-weight: bold; color: #C2410C; background: #FFEDD5; "
                "border-radius: 5px; padding: 2px 7px; border: 1px dashed #FB923C;"
            )
        else:
            self.lbl_badge.setText("待审核")
            self.lbl_badge.setStyleSheet(
                "font-size: 11px; font-weight: bold; padding: 2px 8px; border-radius: 9px; "
                "background: #F1F5F9; color: #475569; border: 1px solid #CBD5E1;"
            )
            self.lbl_idx.setStyleSheet(
                "font-size: 12px; font-weight: bold; color: white; background: #7C3AED; "
                "border-radius: 5px; padding: 2px 7px; border: none;"
                if self._is_r_new
                else "font-size: 12px; font-weight: bold; color: white; background: #334155; "
                "border-radius: 5px; padding: 2px 7px; border: none;"
            )

        cinfo = SEGMENT_TAG_COLOR_MAP.get(tag_color)
        if cinfo:
            self.lbl_color_tag.setText(cinfo["label"])
            self.lbl_color_tag.setStyleSheet(
                f"font-size: 10px; font-weight: bold; padding: 2px 7px; border-radius: 9px; "
                f"background: {cinfo['bg']}; color: {cinfo['fg']}; border: 1px solid {cinfo['border']};"
            )
            self.lbl_color_tag.setVisible(True)
        else:
            self.lbl_color_tag.setVisible(False)

        if note_txt:
            prefix = "🔁 返修：" if mode == "rework" else ("🔄 原返修意见（已返修）：" if mode == "reworked" else "✂️ 剪辑：")
            shown = note_txt if len(note_txt) <= 180 else (note_txt[:177] + "...")
            self.lbl_note_preview.setText(prefix + shown)
            if mode == "rework":
                self.lbl_note_preview.setStyleSheet(
                    "font-size: 11px; color: #9F1239; background: #FFF1F2; "
                    "border: 1px solid #FDA4AF; border-radius: 6px; padding: 5px 8px;"
                )
            elif mode == "reworked":
                self.lbl_note_preview.setStyleSheet(
                    "font-size: 11px; color: #92400E; background: #FFFBEB; "
                    "border: 1px solid #FCD34D; border-radius: 6px; padding: 5px 8px;"
                )
            else:
                self.lbl_note_preview.setStyleSheet(
                    "font-size: 11px; color: #075985; background: #F0F9FF; "
                    "border: 1px solid #BAE6FD; border-radius: 6px; padding: 5px 8px;"
                )
            self.lbl_note_preview.setVisible(True)
        else:
            self.lbl_note_preview.setVisible(False)

        self.btn_pass.setText("↩ 取消通过" if (approved and mode == "none") else "✅ 通过")
        self._apply_card_frame_style()

    def _apply_card_frame_style(self):
        cinfo = SEGMENT_TAG_COLOR_MAP.get(self._tag_color)
        sig = (self._selected, self._note_mode, self._approved, self._tag_color, self.has_video)
        if sig == self._cached_border_sig:
            return
        self._cached_border_sig = sig
        bw = "2px"
        if self._selected:
            bg = "#EFF6FF"
            bd = "#2563EB"
            bs = "solid"
        elif cinfo:
            bg = "#FFFFFF"
            bd = cinfo["border"]
            bs = "dashed" if not self.has_video else "solid"
        elif self._note_mode == "rework":
            bg = "#FFF5F6"
            bd = "#FDA4AF"
            bs = "solid"
        elif self._note_mode == "reworked":
            bg = "#FFFBEB"
            bd = "#FCD34D"
            bs = "solid"
        elif self._note_mode == "edit":
            bg = "#F5FAFF"
            bd = "#7DD3FC"
            bs = "solid"
        elif self._approved:
            bg = "#F4FDF7"
            bd = "#86EFAC"
            bs = "solid"
        elif not self.has_video:
            bg = "#FFFDF9"
            bd = "#FDBA74"
            bs = "dashed"
        else:
            bg = "#FFFFFF"
            bd = "#E2E8F0"
            bs = "solid"
        self.setStyleSheet(
            f"QFrame#storyQuickCard {{ background: {bg}; border: {bw} {bs} {bd}; border-radius: 8px; }}"
        )

    def set_hover_play_state(self, zone: str, rate: float = 0.0, muted: bool = True):
        self._hover_zone = str(zone or "")
        rate_str = f"{float(rate):g}x" if rate and float(rate) > 0 else ""
        if not self.has_video:
            self.lbl_play_state.setText("⏳ 暂无视频 · 点选后在右侧备注")
            self.lbl_play_state.setStyleSheet(
                "font-size: 10px; color: #9A3412; background: #FFEDD5; "
                "border: 1px dashed #FDBA74; border-radius: 8px; padding: 1px 8px;"
            )
            self.preview_stack.setStyleSheet(
                "background: #FFF7ED; border-radius: 7px; border: 2px dashed #FB923C;"
            )
            return

        if self._hover_zone == "video":
            snd = "🔇 静音精听" if muted else "🔊 有声精听"
            self.lbl_play_state.setText(f"{snd} {rate_str}")
            self.lbl_play_state.setStyleSheet(
                "font-size: 10px; font-weight: bold; color: white; background: #10B981; "
                "border: 1px solid #059669; border-radius: 8px; padding: 1px 8px;"
            )
            self.preview_stack.setStyleSheet(
                "background: #0F172A; border-radius: 7px; border: 2px solid #10B981;"
            )
        elif self._hover_zone == "row_blank":
            self.lbl_play_state.setText(f"⚡ 静音高速 {rate_str}")
            self.lbl_play_state.setStyleSheet(
                "font-size: 10px; font-weight: bold; color: white; background: #F59E0B; "
                "border: 1px solid #D97706; border-radius: 8px; padding: 1px 8px;"
            )
            self.preview_stack.setStyleSheet(
                "background: #0F172A; border-radius: 7px; border: 2px solid #F59E0B;"
            )
        elif self._hover_zone == "locked":
            self.lbl_play_state.setText("⏸ 编辑中已暂停 · 点画面恢复")
            self.lbl_play_state.setStyleSheet(
                "font-size: 10px; font-weight: bold; color: #6D28D9; background: #EDE9FE; "
                "border: 1px solid #C4B5FD; border-radius: 8px; padding: 1px 8px;"
            )
            self.preview_stack.setStyleSheet(
                "background: #0F172A; border-radius: 7px; border: 2px solid #8B5CF6;"
            )
        else:
            self.lbl_play_state.setText("⏸ 首帧 · 空白速览 / 视频精听")
            self.lbl_play_state.setStyleSheet(
                "font-size: 10px; color: #64748B; background: #F1F5F9; "
                "border: 1px solid #E2E8F0; border-radius: 8px; padding: 1px 8px;"
            )
            self.preview_stack.setStyleSheet(
                "background: #0F172A; border-radius: 7px; border: 2px solid #1E293B;"
            )

    def eventFilter(self, obj, event):
        if event is not None and obj is not None and self.video_host is not None and obj in (self.preview_stack, self.lbl_cover, self.video_host):
            et = event.type()
            if et in (QEvent.Type.Enter, QEvent.Type.MouseMove, QEvent.Type.Leave):
                self.pointer_activity.emit(self)
            elif et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self.clicked.emit(self.seg_index)
                self.video_clicked.emit(self.seg_index)
                return False
            elif et == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton:
                self.double_clicked.emit(self.seg_index)
                return True
        return super().eventFilter(obj, event)

    def enterEvent(self, event):
        super().enterEvent(event)
        self.pointer_activity.emit(self)

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        self.pointer_activity.emit(self)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.pointer_activity.emit(self)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.seg_index)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.seg_index)
        super().mouseDoubleClickEvent(event)


class _StoryClipPreviewDialog(QDialog):
    """Modal HD single-clip player with seek slider for inspecting exact timestamps on double-click."""

    def __init__(self, title: str, video_path: str, parent=None):
        super().__init__(parent)
        self._video_path = str(video_path or "")
        self._duration_ms = 0
        self._dragging = False
        self._player = None
        self._audio = None
        self.chosen_action: str = ""  # "" | "approved" | "edit" | "rework"

        self.setWindowTitle(f"🔍 分镜精播 · {title}")
        self.resize(500, 740)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)

        hdr = QHBoxLayout()
        lbl = QLabel(title)
        lbl.setStyleSheet("font-size: 13px; font-weight: bold; color: #0F172A;")
        lbl.setWordWrap(True)
        hdr.addWidget(lbl, 1)
        btn_ext = QPushButton("↗ 系统播放")
        btn_ext.clicked.connect(self._open_ext)
        hdr.addWidget(btn_ext)
        lay.addLayout(hdr)

        frame = QFrame()
        frame.setStyleSheet("background: #0F172A; border-radius: 6px;")
        fl = QVBoxLayout(frame)
        fl.setContentsMargins(0, 0, 0, 0)
        if HAS_QTMULTIMEDIA and QVideoWidget is not None and QMediaPlayer is not None:
            vw = QVideoWidget(frame)
            fl.addWidget(vw)
            self._audio = QAudioOutput(self)
            self._audio.setVolume(0.9)
            self._player = QMediaPlayer(self)
            self._player.setAudioOutput(self._audio)
            self._player.setVideoOutput(vw)
            self._player.durationChanged.connect(self._on_dur)
            self._player.positionChanged.connect(self._on_pos)
            self._player.playbackStateChanged.connect(self._on_state)
        else:
            ph = QLabel("⚠️ 当前环境未启用 QtMultimedia，请点右上角「↗ 系统播放」。")
            ph.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ph.setStyleSheet("color: #CBD5E1; padding: 20px;")
            fl.addWidget(ph)
        lay.addWidget(frame, 1)

        srow = QHBoxLayout()
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.sliderPressed.connect(lambda: setattr(self, "_dragging", True))
        self.slider.sliderReleased.connect(self._on_seek_release)
        self.slider.sliderMoved.connect(self._on_seek_move)
        srow.addWidget(self.slider, 1)
        self.lbl_clock = QLabel("00:00.0 / 00:00.0")
        self.lbl_clock.setStyleSheet("font-family: Consolas, monospace; font-weight: bold;")
        srow.addWidget(self.lbl_clock)
        lay.addLayout(srow)

        crow = QHBoxLayout()
        self.btn_play = QPushButton("▶ 播放")
        self.btn_play.clicked.connect(self._toggle_play)
        crow.addWidget(self.btn_play)
        btn_rep = QPushButton("↺ 重播")
        btn_rep.clicked.connect(self._replay)
        crow.addWidget(btn_rep)
        crow.addWidget(QLabel("倍速"))
        self.cmb_rate = QComboBox()
        for r in (0.5, 0.75, 1.0, 1.25, 1.5, 2.0):
            self.cmb_rate.addItem(f"{r:g}x", r)
        self.cmb_rate.setCurrentIndex(2)
        self.cmb_rate.currentIndexChanged.connect(self._apply_rate)
        crow.addWidget(self.cmb_rate)
        crow.addStretch(1)

        for act, text, bg in (
            ("approved", "✅ 通过", "#16A34A"),
            ("edit", "✂️ 备注", "#0284C7"),
            ("rework", "🔁 返修", "#E11D48"),
        ):
            b = QPushButton(text)
            b.setStyleSheet(f"background: {bg}; color: white; font-weight: bold; padding: 4px 9px; border-radius: 4px;")
            b.clicked.connect(lambda _c=False, a=act: self._finish_with_action(a))
            crow.addWidget(b)
        lay.addLayout(crow)

        if self._player is not None and self._video_path and Path(self._video_path).is_file():
            self._player.setSource(QUrl.fromLocalFile(str(Path(self._video_path).resolve())))
            self._apply_rate()
            self._player.play()

    def _finish_with_action(self, action: str):
        self.chosen_action = action
        self._stop_release()
        self.accept()

    def _open_ext(self):
        if self._video_path and Path(self._video_path).is_file():
            self._stop_release()
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._video_path))

    def _toggle_play(self):
        if self._player is None or QMediaPlayer is None:
            return
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def _replay(self):
        if self._player is None:
            return
        self._player.setPosition(0)
        self._player.play()

    def _apply_rate(self):
        if self._player is None:
            return
        try:
            self._player.setPlaybackRate(float(self.cmb_rate.currentData() or 1.0))
        except Exception:
            pass

    def _on_dur(self, ms: int):
        self._duration_ms = max(0, int(ms))
        self.lbl_clock.setText(f"00:00.0 / {format_story_clock(self._duration_ms / 1000.0)}")

    def _on_pos(self, ms: int):
        if not self._dragging and self._duration_ms > 0:
            self.slider.setValue(max(0, min(1000, int(round((ms / self._duration_ms) * 1000)))))
        self.lbl_clock.setText(
            f"{format_story_clock(ms / 1000.0)} / {format_story_clock(self._duration_ms / 1000.0)}"
        )

    def _on_seek_move(self, val: int):
        if self._player is not None and self._duration_ms > 0:
            self._player.setPosition(int((val / 1000.0) * self._duration_ms))

    def _on_seek_release(self):
        self._dragging = False
        self._on_seek_move(self.slider.value())

    def _on_state(self, state):
        if QMediaPlayer is not None and state == QMediaPlayer.PlaybackState.PlayingState:
            self.btn_play.setText("⏸ 暂停")
        else:
            self.btn_play.setText("▶ 播放")

    def _stop_release(self):
        if self._player is not None:
            try:
                self._player.stop()
                self._player.setSource(QUrl())
            except Exception:
                pass

    def done(self, result: int):
        self._stop_release()
        super().done(result)

    def closeEvent(self, event):
        self._stop_release()
        super().closeEvent(event)
