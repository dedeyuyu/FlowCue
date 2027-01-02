# -*- coding: utf-8 -*-
"""
🎬 Story Video Built-in Review Workbench (Tab 3: 视频审核与备注)

Features:
- Simple HD QMediaPlayer video preview with auto-play next clip (🔁 自动下一条).
- Clickable numbered segment grid (1, 2, 3...) color-coded by playing / edit-note / rework status.
- Two-mode segment remarks:
  1) ✂️ 备注（剪辑用）: clip is qualified; write text instructions for AI post-production editing.
  2) 🔁 返修（重做）: clip is unqualified; write rework requirements (regenerate images/prompts/camera),
     blocks project from entering editing until rework completes, and instructs AI to move old clip into `返修/`.
- One-click export & clipboard copy (`AI后期合成指令.md`) + live sync with MCP.
"""

from __future__ import annotations

from collections import OrderedDict
import os
from pathlib import Path

from PyQt6.QtCore import QEvent, QPoint, QSettings, QSize, Qt, QThread, QThreadPool, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QCursor, QDesktopServices, QGuiApplication, QImage, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from views.story_quick_review_cards import (
    STORY_CARD_SIZE_PRESETS,
    QVideoSink,
    _CardThumbRunnable,
    _CardThumbSignals,
    _FlowLayout,
    _RefImageThumbRunnable,
    _StoryClipPreviewDialog,
    _StoryLoadingOverlay,
    _StoryReviewCard,
    _StoryVideoSinkWidget,
)

from models.story_project_model import (
    DOLA_DEFAULT_DURATION,
    DOLA_MAX_DURATION,
    DOLA_MIN_DURATION,
    FLOW_OMNI_1_2_MAX_DURATION,
    MUSE_DEFAULT_DURATION,
    MUSE_MAX_DURATION,
    MUSE_MIN_DURATION,
    PIXVERSE_DEFAULT_DURATION,
    STORY_PLATFORM_COLAB_H3,
    STORY_PLATFORM_DOLA,
    STORY_PLATFORM_FLOW,
    STORY_PLATFORM_MUSE,
    STORY_PLATFORM_PIXVERSE,
    format_r_new_short_badge,
    insert_story_segment,
    is_r_new_segment_name,
    next_r_new_segment_name,
    normalize_story_platform,
    sanitize_filename_part,
)
from models.story_edit_notes import (
    SEGMENT_TAG_COLOR_MAP,
    SEGMENT_TAG_COLORS,
    default_bgm_config,
    export_ai_edit_brief,
    export_batch_ai_edit_brief,
    get_project_review_summary,
    get_segment_note_state,
    load_project_edit_notes,
    mark_segment_reworked,
    normalize_bgm_config,
    save_project_edit_notes,
    set_segment_approved,
    set_segment_note,
    set_segment_tag_color,
)

try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer
    from PyQt6.QtMultimediaWidgets import QVideoWidget
    HAS_QTMULTIMEDIA = True
except Exception:
    HAS_QTMULTIMEDIA = False
    QAudioOutput = None
    QMediaDevices = None
    QMediaPlayer = None
    QVideoWidget = None

try:
    import cv2
except Exception:
    cv2 = None


_FIRST_FRAME_CACHE: OrderedDict[tuple[str, int, int], QPixmap] = OrderedDict()
_FIRST_FRAME_CACHE_MAX = 120
_VIDEO_META_CACHE: OrderedDict[tuple[str, int, int], dict] = OrderedDict()


def _first_frame_cache_key(video_path: Path | None) -> tuple[str, int, int] | None:
    if video_path is None:
        return None
    try:
        from services.thumb_cache import video_cover_cache_key
        return video_cover_cache_key(video_path)
    except Exception:
        return None


def _get_cached_video_first_frame(video_path: Path | None) -> QPixmap | None:
    key = _first_frame_cache_key(video_path)
    if key is None:
        return None
    cached = _FIRST_FRAME_CACHE.get(key)
    if cached is not None and not cached.isNull():
        _FIRST_FRAME_CACHE.move_to_end(key)
        return cached
    return None


def _store_cached_video_first_frame(key: tuple[str, int, int] | None, pix: QPixmap | None) -> None:
    if key is None or pix is None or pix.isNull():
        return
    _FIRST_FRAME_CACHE[key] = pix
    _FIRST_FRAME_CACHE.move_to_end(key)
    while len(_FIRST_FRAME_CACHE) > _FIRST_FRAME_CACHE_MAX:
        _FIRST_FRAME_CACHE.popitem(last=False)


def _decode_video_first_qimage(video_path: Path | None) -> tuple[tuple[str, int, int] | None, QImage | None]:
    """线程安全：在工作线程或主线程中提取首个非纯黑帧（共享磁盘缓存 -> OpenCV -> 单进程 FFmpeg）。"""
    if video_path is None:
        return None, None
    key = _first_frame_cache_key(video_path)
    if key is None:
        return None, None
    try:
        from services.thumb_cache import extract_video_first_frame_and_meta
        qimg, meta = extract_video_first_frame_and_meta(video_path, max_edge=640, cache_key=key)
        if isinstance(meta, dict) and (meta.get("duration") or meta.get("width")):
            _VIDEO_META_CACHE[key] = dict(meta)
        if qimg is None or qimg.isNull():
            return key, None
        return key, qimg
    except Exception:
        return key, None


class _FirstFrameWorker(QThread):
    """后台线程解码视频首帧，避免切换高清视频分镜时阻塞主界面。"""

    frame_ready = pyqtSignal(int, object, object)

    def __init__(self, gen: int, video_path: Path, parent=None):
        super().__init__(parent)
        self._gen = int(gen)
        self._video_path = Path(video_path)

    def run(self):
        key, qimg = _decode_video_first_qimage(self._video_path)
        self.frame_ready.emit(self._gen, key, qimg)


def _extract_video_first_frame(video_path: Path | None) -> QPixmap | None:
    """提取视频首个非纯黑画面作为预览帧（含轻量 LRU 缓存，立即释放视频句柄防 Windows 占锁）。"""
    cached = _get_cached_video_first_frame(video_path)
    if cached is not None:
        return cached
    key, qimg = _decode_video_first_qimage(video_path)
    if qimg is None or qimg.isNull():
        return None
    pix = QPixmap.fromImage(qimg)
    if pix.isNull():
        return None
    _store_cached_video_first_frame(key, pix)
    return pix


def _fmt_clock(sec: float) -> str:
    s = max(0.0, float(sec))
    mins = int(s // 60)
    rem = s - mins * 60
    return f"{mins:02d}:{rem:04.1f}"


class _InsertStorySegmentDialog(QDialog):
    """在任意位置插入 R-新增 片段的轻量弹窗（自动冻结原有片段 video_stem，绝不串位）。"""

    def __init__(
        self,
        project_dir: Path,
        *,
        anchor_seg_name: str = "",
        position: str = "after",
        default_platform: str = STORY_PLATFORM_MUSE,
        parent=None,
    ):
        super().__init__(parent)
        self._project_dir = Path(project_dir)
        self._anchor_seg_name = str(anchor_seg_name or "").strip()
        self._position = "before" if position == "before" else "after"
        self._ref_images: list[str] = []

        pos_txt = "正上方" if self._position == "before" else "正下方"
        self.setWindowTitle(f"➕ 插入新增片段（R-新增 · 置于目标片段{pos_txt}）")
        self.resize(520, 480)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(9)

        if self._anchor_seg_name:
            tip_text = (
                f"📍 插入位置：<b>{self._anchor_seg_name}</b> 的 <b>{pos_txt}</b><br>"
                "🛡️ 防串位保护：插入前会自动冻结所有已有片段的视频文件名，<b>绝不改动任何旧片段命名与编号</b>。"
            )
        else:
            tip_text = (
                "📍 插入位置：<b>当前项目新片段</b><br>"
                "🛡️ 防串位保护：自动冻结已有片段命名，新片段使用 <b>R-新增</b> 独立命名。"
            )
        lbl_tip = QLabel(tip_text)
        lbl_tip.setWordWrap(True)
        lbl_tip.setStyleSheet(
            "font-size: 11px; color: #4C1D95; background: #F5F3FF; "
            "border: 1px solid #DDD6FE; border-radius: 6px; padding: 7px 9px;"
        )
        lay.addWidget(lbl_tip)

        # Short optional label + live naming preview
        row_name = QHBoxLayout()
        row_name.addWidget(QLabel("简述标签（选填）:"))
        self.edit_title = QLineEdit()
        self.edit_title.setPlaceholderText("例如：开场补拍、专柜豪购（留空直接命名为 R-新增-N）")
        self.edit_title.textChanged.connect(self._update_name_preview)
        row_name.addWidget(self.edit_title, 1)
        lay.addLayout(row_name)

        self.lbl_name_preview = QLabel("")
        self.lbl_name_preview.setStyleSheet(
            "font-size: 11px; font-weight: bold; color: #6D28D9; padding: 2px 4px;"
        )
        lay.addWidget(self.lbl_name_preview)

        # Engine, duration & input source row
        row_eng = QHBoxLayout()
        row_eng.setSpacing(8)
        row_eng.addWidget(QLabel("引擎:"))
        self.cmb_platform = QComboBox()
        for label, val in (
            ("🎨 Muse（默认主力）", STORY_PLATFORM_MUSE),
            ("🌊 Flow Omni 1.2", STORY_PLATFORM_FLOW),
            ("🌟 Dola Seedance 2.0", STORY_PLATFORM_DOLA),
            ("🎞️ PixVerse 4s", STORY_PLATFORM_PIXVERSE),
            ("☁️ Colab H3", STORY_PLATFORM_COLAB_H3),
        ):
            self.cmb_platform.addItem(label, val)
        def_plat = normalize_story_platform(default_platform, STORY_PLATFORM_MUSE)
        idx_p = self.cmb_platform.findData(def_plat)
        if idx_p >= 0:
            self.cmb_platform.setCurrentIndex(idx_p)
        self.cmb_platform.currentIndexChanged.connect(self._sync_platform_controls)
        row_eng.addWidget(self.cmb_platform, 1)

        row_eng.addWidget(QLabel("时长(秒):"))
        self.spin_duration = QSpinBox()
        self.spin_duration.setRange(3, 30)
        self.spin_duration.setValue(10)
        row_eng.addWidget(self.spin_duration)

        self.cmb_input_source = QComboBox()
        self.cmb_input_source.addItem("绿幕资产直出 (assets)", "assets")
        self.cmb_input_source.addItem("实景关键帧 (keyframes)", "keyframes")
        row_eng.addWidget(self.cmb_input_source)
        lay.addLayout(row_eng)

        # Optional reference images
        row_ref = QHBoxLayout()
        self.btn_pick_refs = QPushButton("🖼️ 添加参考图（选填）")
        self.btn_pick_refs.clicked.connect(self._pick_ref_images)
        row_ref.addWidget(self.btn_pick_refs)
        self.btn_clear_refs = QPushButton("清空")
        self.btn_clear_refs.clicked.connect(self._clear_ref_images)
        row_ref.addWidget(self.btn_clear_refs)
        self.lbl_refs = QLabel("未选择参考图（可插入后再拖入或补充）")
        self.lbl_refs.setStyleSheet("font-size: 11px; color: #64748B;")
        row_ref.addWidget(self.lbl_refs, 1)
        lay.addLayout(row_ref)

        # Optional prompt text
        lay.addWidget(QLabel("分镜提示词（选填，留空将写入待补充占位，可插入后再编辑）："))
        self.txt_prompt = QTextEdit()
        self.txt_prompt.setMinimumHeight(140)
        self.txt_prompt.setPlaceholderText("在此填写该新增片段的描述词/对白/运镜，也可留空先占位稍后补齐...")
        lay.addWidget(self.txt_prompt, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)
        btn_ok = QPushButton("✅ 确认插入（不破坏其他片段）")
        btn_ok.setStyleSheet(
            "padding: 6px 14px; background-color: #7C3AED; color: white; "
            "border-radius: 5px; font-weight: bold;"
        )
        btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)

        self._sync_platform_controls()
        self._update_name_preview()

    def _update_name_preview(self):
        raw = self.edit_title.text().strip()
        preview = next_r_new_segment_name(self._project_dir, title=raw)
        self.lbl_name_preview.setText(f"📁 新片段目录与视频文件名：{preview}  /  videos/{preview}.mp4")

    def _sync_platform_controls(self):
        plat = str(self.cmb_platform.currentData() or STORY_PLATFORM_MUSE)
        if plat == STORY_PLATFORM_PIXVERSE:
            self.spin_duration.setRange(PIXVERSE_DEFAULT_DURATION, PIXVERSE_DEFAULT_DURATION)
            self.spin_duration.setValue(PIXVERSE_DEFAULT_DURATION)
            self.cmb_input_source.setCurrentIndex(1)
            self.cmb_input_source.setEnabled(False)
        elif plat == STORY_PLATFORM_DOLA:
            self.spin_duration.setRange(DOLA_MIN_DURATION, DOLA_MAX_DURATION)
            self.spin_duration.setValue(max(DOLA_MIN_DURATION, min(DOLA_MAX_DURATION, DOLA_DEFAULT_DURATION)))
            self.cmb_input_source.setCurrentIndex(0)
            self.cmb_input_source.setEnabled(True)
        elif plat == STORY_PLATFORM_MUSE:
            self.spin_duration.setRange(MUSE_MIN_DURATION, MUSE_MAX_DURATION)
            cur = self.spin_duration.value()
            self.spin_duration.setValue(max(MUSE_MIN_DURATION, min(MUSE_MAX_DURATION, cur if cur >= 10 else MUSE_DEFAULT_DURATION)))
            self.cmb_input_source.setCurrentIndex(0)
            self.cmb_input_source.setEnabled(True)
        elif plat == STORY_PLATFORM_FLOW:
            self.spin_duration.setRange(3, FLOW_OMNI_1_2_MAX_DURATION)
            self.spin_duration.setValue(min(FLOW_OMNI_1_2_MAX_DURATION, max(3, self.spin_duration.value())))
            self.cmb_input_source.setCurrentIndex(1)
            self.cmb_input_source.setEnabled(False)
        else:
            self.spin_duration.setRange(4, 15)
            self.spin_duration.setValue(min(15, max(4, self.spin_duration.value())))
            self.cmb_input_source.setCurrentIndex(1)
            self.cmb_input_source.setEnabled(False)

    def _pick_ref_images(self):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "选择参考图片",
            str(self._project_dir),
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if files:
            self._ref_images = list(files)
            self.lbl_refs.setText(f"已选 {len(self._ref_images)} 张参考图")

    def _clear_ref_images(self):
        self._ref_images = []
        self.lbl_refs.setText("未选择参考图（可插入后再拖入或补充）")

    def get_values(self) -> dict:
        return {
            "title": sanitize_filename_part(self.edit_title.text().strip(), "") if self.edit_title.text().strip() else "",
            "platform": str(self.cmb_platform.currentData() or STORY_PLATFORM_MUSE),
            "duration": int(self.spin_duration.value()),
            "input_source": str(self.cmb_input_source.currentData() or "keyframes"),
            "prompt": self.txt_prompt.toPlainText().strip(),
            "ref_images": list(self._ref_images),
        }


class StoryReviewWidget(QWidget):
    """Tab 3 inside StoryVideoTabWidget: segment grid, edit/rework notes, and auto-next player."""

    aboutToSaveNotes = pyqtSignal()
    notesChanged = pyqtSignal()
    notes_changed = notesChanged
    aiActionRequested = pyqtSignal(str)
    collectMergedRequested = pyqtSignal()
    openBgmLibraryRequested = pyqtSignal()
    batchApplyBgmRequested = pyqtSignal(dict)
    segmentInserted = pyqtSignal(str, str)  # (project_dir, new_seg_name)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._proj: dict | None = None
        self._notes_data: dict = {}
        self._view_mode: str = "segments"  # "segments" | "merged"
        self._current_merged_playable: str = ""
        self._current_idx: int = -1
        self._duration_s: float = 0.0
        self._position_s: float = 0.0
        self._suppress_text_sync: bool = False
        self._note_dirty: bool = False
        self._bgm_dirty: bool = False
        self._seeking_slider: bool = False
        self._seg_tile_buttons: list[QPushButton] = []
        self._tile_has_vid_cache: list[bool] = []
        self._tile_cols: int = 7
        self._tile_w: int = 36
        self._tile_h: int = 32
        self._tile_gap: int = 3
        self._cur_first_frame_pixmap: QPixmap | None = None
        self._has_video_started: bool = False
        self._auto_pause_widgets: set[object] = set()
        self._applied_mode_btn_state: str | None = None
        self._applied_mode_hint_state: str | None = None
        self._applied_tag_color_state: str | None = None
        self._tag_color_buttons: dict[str, QPushButton] = {}
        self._last_rework_gate_sig: tuple | None = None
        self._last_clock_text: str = ""
        self._last_slider_val: int = -1
        self._frame_load_gen: int = 0
        self._frame_workers: list[_FirstFrameWorker] = []
        self._batch_projects_provider = None
        self._bgm_model_provider = None

        self._player = None
        self._audio = None
        self._video_widget = None

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._flush_pending_save)

        # Quick-Review state (shared single inline hover player + bounded thumbnail pool)
        self._settings = QSettings("FlowCue", "StoryQuickReview")
        self._status_filter: str = "all"
        self._filter_buttons: dict[str, QPushButton] = {}
        self._cards: list[_StoryReviewCard] = []
        self._thumb_gen: int = 0
        self._thumb_scheduled: set[int] = set()
        self._thumb_pool = QThreadPool(self)
        self._thumb_pool.setMaxThreadCount(3)
        self._thumb_signals = _CardThumbSignals(self)
        self._thumb_signals.ready.connect(self._on_card_thumb_ready)

        self._hover_player = None
        self._hover_audio = None
        self._hover_video_widget = None
        self._hover_play_token: int = 0
        self._hover_init_failed: bool = False
        self._main_player_init_failed: bool = False
        self._hover_player_has_source: bool = False
        self._media_devices = None
        self._audio_device_id: str = str(self._settings.value("audio_device_id", "") or "")
        if HAS_QTMULTIMEDIA and QMediaDevices is not None:
            try:
                self._media_devices = QMediaDevices(self)
                self._media_devices.audioOutputsChanged.connect(self._on_audio_outputs_changed)
            except Exception:
                self._media_devices = None
        self._hover_holder = QWidget(self)
        self._hover_holder.hide()
        self._hover_holder_layout = QVBoxLayout(self._hover_holder)
        self._hover_holder_layout.setContentsMargins(0, 0, 0, 0)
        self._active_hover_card: _StoryReviewCard | None = None
        self._active_hover_zone: str = ""  # "" | "row_blank" | "video"
        self._pending_hover_card: _StoryReviewCard | None = None
        self._pending_hover_zone: str = ""
        self._hover_edit_locked: bool = False
        self._hover_edit_locked_idx: int = -1
        self._hover_lock_cursor_pos: QPoint | None = None
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(55)
        self._hover_timer.timeout.connect(self._start_pending_hover_preview)
        self._hover_poll_timer = QTimer(self)
        self._hover_poll_timer.setInterval(55)
        self._hover_poll_timer.timeout.connect(self._evaluate_cursor_zone)
        from services.perf_runtime import CoalescedInvoker
        self._scroll_thumb_coalescer = CoalescedInvoker(self._flush_scroll_thumbnails, delay_ms=50, parent=self)

        # Deferred staging & chunked async card-build state (keeps hidden review tab 100% silent)
        self._staged_project: dict | None = None
        self._staged_seg_index: int = 0
        self._has_staged_project: bool = False
        self._loaded_project_sig: tuple | None = None
        self._cards_need_build: bool = False
        self._card_build_gen: int = 0
        self._card_build_active: bool = False
        self._card_build_segs: list[dict] = []
        self._card_build_cursor: int = 0
        self._card_build_initial_idx: int = 0
        self._player_frame_layout = None

        # NOTE: Do NOT instantiate QVideoWidget/QMediaPlayer here; on Windows Qt6 creating native
        # video surfaces inside a hidden tab causes visible window flicker when opening 故事视频.
        self._init_ui()

    @property
    def _current_seg_idx(self) -> int:
        return self._current_idx

    def _resolve_target_audio_device(self):
        if not HAS_QTMULTIMEDIA or QMediaDevices is None:
            return None
        try:
            outputs = list(QMediaDevices.audioOutputs() or [])
            wanted_id = str(getattr(self, "_audio_device_id", "") or "").strip()
            if wanted_id:
                for dev in outputs:
                    if bytes(dev.id()).decode("utf-8", errors="ignore") == wanted_id:
                        return dev
            def_dev = QMediaDevices.defaultAudioOutput()
            if def_dev is not None and not def_dev.isNull():
                return def_dev
            return outputs[0] if outputs else None
        except Exception:
            return None

    def _sync_audio_output_devices(self, *, force: bool = False):
        """Ensures both hover & main QAudioOutput follow the selected or current Windows default output device."""
        target = self._resolve_target_audio_device()
        if target is None:
            return
        try:
            target_id = bytes(target.id())
        except Exception:
            return
        for ao in (getattr(self, "_hover_audio", None), getattr(self, "_audio", None)):
            if ao is None:
                continue
            try:
                cur_id = bytes(ao.device().id()) if not ao.device().isNull() else b""
                if force or cur_id != target_id:
                    ao.setDevice(target)
            except Exception as e:
                print(f"[StoryReviewWidget] setDevice warning: {e}")

    def _refresh_audio_device_combo(self):
        cmb = getattr(self, "cmb_audio_device", None)
        if cmb is None:
            return
        saved_id = str(getattr(self, "_audio_device_id", "") or "").strip()
        cmb.blockSignals(True)
        cmb.clear()
        def_desc = ""
        outputs = []
        if HAS_QTMULTIMEDIA and QMediaDevices is not None:
            try:
                def_dev = QMediaDevices.defaultAudioOutput()
                def_desc = str(def_dev.description() or "") if (def_dev is not None and not def_dev.isNull()) else ""
                outputs = list(QMediaDevices.audioOutputs() or [])
            except Exception:
                outputs = []
        short_desc = def_desc
        if "(" in def_desc and ")" in def_desc:
            inner = def_desc.split("(", 1)[1].split(")", 1)[0].strip()
            if inner:
                short_desc = inner
        auto_label = f"默认({short_desc[:10]})" if short_desc else "跟随系统"
        cmb.addItem(auto_label, "")
        cmb.setItemData(0, f"自动跟随 Windows 默认音频输出设备\n当前默认：{def_desc or '未检测到'}", Qt.ItemDataRole.ToolTipRole)
        target_idx = 0
        for dev in outputs:
            try:
                did = bytes(dev.id()).decode("utf-8", errors="ignore")
                desc = str(dev.description() or did)
            except Exception:
                continue
            cmb.addItem(desc, did)
            idx = cmb.count() - 1
            cmb.setItemData(idx, f"固定输出至：{desc}", Qt.ItemDataRole.ToolTipRole)
            if saved_id and did == saved_id:
                target_idx = idx
        if saved_id and target_idx == 0:
            cmb.addItem("原设备(离线)", saved_id)
            idx = cmb.count() - 1
            cmb.setItemData(idx, "上次选择的设备当前未连接，将临时自动回退至系统默认输出设备。", Qt.ItemDataRole.ToolTipRole)
            target_idx = idx
        cmb.setCurrentIndex(target_idx)
        cmb.setToolTip(str(cmb.itemData(target_idx, Qt.ItemDataRole.ToolTipRole) or "选择审片音频输出设备"))
        cmb.blockSignals(False)

    def _on_audio_outputs_changed(self):
        self._refresh_audio_device_combo()
        self._sync_audio_output_devices()

    def _on_audio_device_changed(self, _idx: int):
        cmb = getattr(self, "cmb_audio_device", None)
        if cmb is None:
            return
        self._audio_device_id = str(cmb.currentData() or "").strip()
        self._settings.setValue("audio_device_id", self._audio_device_id)
        cmb.setToolTip(str(cmb.itemData(cmb.currentIndex(), Qt.ItemDataRole.ToolTipRole) or "选择审片音频输出设备"))
        self._sync_audio_output_devices(force=True)

    def _ensure_hover_player(self):
        if self._hover_player is not None or self._hover_init_failed:
            return
        if not HAS_QTMULTIMEDIA or QMediaPlayer is None or QAudioOutput is None:
            return
        try:
            use_sink = QVideoSink is not None
            if use_sink:
                self._hover_video_widget = _StoryVideoSinkWidget(self._hover_holder)
                self._hover_video_widget.first_frame_ready.connect(self._on_hover_first_frame_ready)
            elif QVideoWidget is not None:
                self._hover_video_widget = QVideoWidget(self._hover_holder)
                self._hover_video_widget.setStyleSheet("background: #0F172A;")
                self._hover_video_widget.setMouseTracking(True)
            else:
                return
            self._hover_video_widget.installEventFilter(self)
            self._hover_holder_layout.addWidget(self._hover_video_widget)
            self._hover_player = QMediaPlayer(self)
            target_dev = self._resolve_target_audio_device()
            self._hover_audio = QAudioOutput(target_dev, self) if target_dev is not None else QAudioOutput(self)
            vol = (self.slider_vol.value() / 100.0) if hasattr(self, "slider_vol") else 0.85
            self._hover_audio.setVolume(max(0.0, min(1.0, vol)))
            self._hover_audio.setMuted(False)
            self._hover_player.setAudioOutput(self._hover_audio)
            if use_sink and getattr(self._hover_video_widget, "sink", None) is not None:
                self._hover_player.setVideoSink(self._hover_video_widget.sink)
            else:
                self._hover_player.setVideoOutput(self._hover_video_widget)
            self._hover_player.setLoops(QMediaPlayer.Loops.Infinite)
            self._hover_player.mediaStatusChanged.connect(self._on_hover_media_status_changed)
            if hasattr(self._hover_player, "errorOccurred"):
                self._hover_player.errorOccurred.connect(
                    lambda err, msg: print(f"[StoryReviewWidget] hover player error ({err}): {msg}")
                )
        except Exception as e:
            print(f"[StoryReviewWidget] hover QMediaPlayer init warning: {e}")
            self._hover_player = None
            self._hover_init_failed = True

    def _ensure_main_player(self):
        if self._player is not None or self._main_player_init_failed:
            return
        if not HAS_QTMULTIMEDIA or QMediaPlayer is None or QAudioOutput is None:
            return
        try:
            use_sink = QVideoSink is not None
            if use_sink:
                self._video_widget = _StoryVideoSinkWidget(self.player_frame)
            elif QVideoWidget is not None:
                self._video_widget = QVideoWidget(self.player_frame)
            else:
                return
            self._video_widget.setMinimumHeight(240)
            self._video_widget.setVisible(False)
            if self._player_frame_layout is not None:
                self._player_frame_layout.insertWidget(0, self._video_widget)
            target_dev = self._resolve_target_audio_device()
            self._audio = QAudioOutput(target_dev, self) if target_dev is not None else QAudioOutput(self)
            vol = (self.slider_vol.value() / 100.0) if hasattr(self, "slider_vol") else 0.85
            self._audio.setVolume(max(0.0, min(1.0, vol)))
            self._player = QMediaPlayer(self)
            self._player.setAudioOutput(self._audio)
            if use_sink and getattr(self._video_widget, "sink", None) is not None:
                self._player.setVideoSink(self._video_widget.sink)
            else:
                self._player.setVideoOutput(self._video_widget)
            self._player.durationChanged.connect(self._on_duration_changed)
            self._player.positionChanged.connect(self._on_position_changed)
            self._player.playbackStateChanged.connect(self._on_playback_state_changed)
            self._player.mediaStatusChanged.connect(self._on_media_status_changed)
            if hasattr(self._player, "errorOccurred"):
                self._player.errorOccurred.connect(
                    lambda err, msg: print(f"[StoryReviewWidget] main player error ({err}): {msg}")
                )
        except Exception as e:
            print(f"[StoryReviewWidget] main QMediaPlayer init warning: {e}")
            self._player = None
            self._main_player_init_failed = True

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(5)

        # ═══════════════════════════════════════════════════
        # Top Bar: Mode Switch + Hoisted Project/Batch Actions + Quick-Review Controls
        # ═══════════════════════════════════════════════════
        self.top_action_bar = QFrame()
        self.top_action_bar.setObjectName("storyReviewTopBar")
        self.top_action_bar.setStyleSheet(
            "QFrame#storyReviewTopBar { background: #F8FAFC; border: 1px solid #CBD5E1; border-radius: 7px; }"
        )
        top_v = QVBoxLayout(self.top_action_bar)
        top_v.setContentsMargins(8, 5, 8, 5)
        top_v.setSpacing(4)

        # Row 1: Mode switcher + progress + hoisted batch-level actions (responsive flow layout)
        row1_wrap = QWidget()
        row1_wrap.setStyleSheet("background: transparent; border: none;")
        row1_lay = _FlowLayout(row1_wrap, margin=0, h_spacing=5, v_spacing=4)

        self.btn_view_segments = QPushButton("📹 分镜素材")
        self.btn_view_segments.setCheckable(True)
        self.btn_view_segments.setChecked(True)
        self.btn_view_segments.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_view_segments.clicked.connect(lambda: self.set_view_mode("segments", autoplay=False))
        row1_lay.addWidget(self.btn_view_segments)

        self.btn_view_merged = QPushButton("🏆 成品视频")
        self.btn_view_merged.setCheckable(True)
        self.btn_view_merged.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_view_merged.setToolTip("切换到成品视频预览模式：高清播放 merged/ 成片并进行过关/AI重剪/归位操作")
        self.btn_view_merged.clicked.connect(lambda: self.set_view_mode("merged", autoplay=False))
        row1_lay.addWidget(self.btn_view_merged)

        self.lbl_review_progress = QLabel("")
        self.lbl_review_progress.setStyleSheet(
            "font-size: 11px; font-weight: bold; color: #15803D; background: #DCFCE7; "
            "border: 1px solid #86EFAC; border-radius: 4px; padding: 3px 7px;"
        )
        self.lbl_review_progress.setVisible(False)
        row1_lay.addWidget(self.lbl_review_progress)

        lbl_sep1 = QLabel("|")
        lbl_sep1.setStyleSheet("color: #CBD5E1; font-weight: bold; padding: 0 2px;")
        row1_lay.addWidget(lbl_sep1)

        lbl_batch_tag = QLabel("大任务:")
        lbl_batch_tag.setStyleSheet("font-size: 11px; font-weight: bold; color: #475569; padding: 3px 2px;")
        row1_lay.addWidget(lbl_batch_tag)

        self.btn_export_brief = QPushButton("💾 导出")
        self.btn_export_brief.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_brief.setToolTip("生成并保存当前项目根目录下的 AI后期合成指令.md")
        self.btn_export_brief.setStyleSheet(
            "padding: 4px 9px; background-color: #2563EB; color: white; border-radius: 5px; font-weight: bold; font-size: 11px;"
        )
        self.btn_export_brief.clicked.connect(self.on_export_ai_brief)
        row1_lay.addWidget(self.btn_export_brief)

        self.btn_copy_brief = QPushButton("📋 复制剪辑指令")
        self.btn_copy_brief.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_brief.setToolTip(
            "保存并复制当前任务的完整 AI 指令到剪贴板（有返修时生成「返修指令」，无返修时生成「剪辑合成指令」）"
        )
        self.btn_copy_brief.clicked.connect(self.on_copy_ai_brief)
        row1_lay.addWidget(self.btn_copy_brief)

        self.btn_copy_all_brief = QPushButton("📦 批量复制勾选")
        self.btn_copy_all_brief.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_all_brief.setToolTip(
            "一键去重整合左侧所有勾选任务（未勾选时自动聚合全部含返修/备注任务）的返修与剪辑指令，一次发送给 AI"
        )
        self.btn_copy_all_brief.setStyleSheet(
            "padding: 4px 9px; background-color: #4F46E5; color: white; border-radius: 5px; font-weight: bold; font-size: 11px;"
        )
        self.btn_copy_all_brief.clicked.connect(self.on_copy_batch_ai_brief)
        row1_lay.addWidget(self.btn_copy_all_brief)

        self.btn_ai_rework_video = QPushButton("🤖 AI执行视频返修")
        self.btn_ai_rework_video.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ai_rework_video.setToolTip(
            "步骤 7：自动筛选所选项目——仅提交含红色「🔁 返修」片段的项目给 AI 返修，"
            "仅含剪辑备注或无返修片段的项目自动跳过，不浪费 AI 算力"
        )
        self.btn_ai_rework_video.setStyleSheet(
            "padding: 4px 9px; background-color: #EA580C; color: white; border-radius: 5px; font-weight: bold; font-size: 11px;"
        )
        self.btn_ai_rework_video.clicked.connect(self.on_trigger_ai_rework)
        row1_lay.addWidget(self.btn_ai_rework_video)

        self.btn_ai_edit_merge = QPushButton("🤖 AI极速精剪合拼")
        self.btn_ai_edit_merge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ai_edit_merge.setToolTip(
            "步骤 8：直接调用 Antigravity CLI 一次读齐「全局剪辑通用要求 + 单片备注 + 成品复审备注」，自动提交极速 GPU 合拼成片"
        )
        self.btn_ai_edit_merge.setStyleSheet(
            "padding: 4px 9px; background-color: #4F46E5; color: white; border-radius: 5px; font-weight: bold; font-size: 11px;"
        )
        self.btn_ai_edit_merge.clicked.connect(self.on_trigger_ai_edit_merge)
        row1_lay.addWidget(self.btn_ai_edit_merge)

        top_v.addWidget(row1_wrap)

        # Row 2: Quick-Review filter pills + dual-zone speed/size controls (visible in segments mode)
        self.quick_ctrl_bar = QWidget()
        self.quick_ctrl_bar.setStyleSheet("background: transparent; border: none;")
        row2_lay = _FlowLayout(self.quick_ctrl_bar, margin=0, h_spacing=5, v_spacing=4)

        self._filter_group = QButtonGroup(self)
        self._filter_group.setExclusive(True)
        for fk, label in (
            ("all", "全部"),
            ("unreviewed", "未审"),
            ("rework", "返修"),
            ("reworked", "已返修"),
            ("edit", "剪辑"),
            ("approved", "通过"),
            ("missing", "未生成"),
        ):
            fb = QPushButton(f"{label} (0)")
            fb.setCheckable(True)
            fb.setChecked(fk == "all")
            fb.setCursor(Qt.CursorShape.PointingHandCursor)
            fb.clicked.connect(lambda _c=False, k=fk: self.set_status_filter(k))
            self._filter_group.addButton(fb)
            self._filter_buttons[fk] = fb
            row2_lay.addWidget(fb)
        self._style_filter_buttons()

        lbl_sep2 = QLabel("|")
        lbl_sep2.setStyleSheet("color: #CBD5E1; font-weight: bold; padding: 0 2px;")
        row2_lay.addWidget(lbl_sep2)

        lbl_bg = QLabel("空白区:")
        lbl_bg.setStyleSheet("font-size: 11px; color: #334155; padding-top: 3px;")
        row2_lay.addWidget(lbl_bg)

        self.cmb_bg_speed = QComboBox()
        self.cmb_bg_speed.addItems(["停止", "3x", "4x", "5x", "6x"])
        saved_bg = str(self._settings.value("bg_speed", "4x") or "4x")
        self.cmb_bg_speed.setCurrentText(saved_bg if saved_bg in ("停止", "3x", "4x", "5x", "6x") else "4x")
        self.cmb_bg_speed.setFixedWidth(56)
        self.cmb_bg_speed.setToolTip("鼠标悬停在卡片右侧空白区时的静音高速播放倍速（默认 4x）")
        self.cmb_bg_speed.currentTextChanged.connect(self._on_bg_speed_changed)
        row2_lay.addWidget(self.cmb_bg_speed)

        lbl_hv = QLabel("视频区:")
        lbl_hv.setStyleSheet("font-size: 11px; color: #334155; padding-top: 3px;")
        row2_lay.addWidget(lbl_hv)

        self.cmb_hover_speed = QComboBox()
        self.cmb_hover_speed.addItems(["1x", "1.5x", "2x"])
        saved_hv = str(self._settings.value("hover_speed", "2x") or "2x")
        self.cmb_hover_speed.setCurrentText(saved_hv if saved_hv in ("1x", "1.5x", "2x") else "2x")
        self.cmb_hover_speed.setFixedWidth(56)
        self.cmb_hover_speed.setToolTip("鼠标悬停在左侧视频画面本身时的精听播放倍速（默认 2x）")
        self.cmb_hover_speed.currentTextChanged.connect(self._on_hover_speed_changed)
        row2_lay.addWidget(self.cmb_hover_speed)

        self.chk_hover_sound = QCheckBox("🔊出声")
        self.chk_hover_sound.setChecked(bool(self._settings.value("hover_sound", True, type=bool)))
        self.chk_hover_sound.setToolTip("悬停在视频画面上时是否开启声音（右侧空白区始终静音高速）")
        self.chk_hover_sound.setStyleSheet("font-size: 11px; color: #334155;")
        self.chk_hover_sound.toggled.connect(self._on_hover_sound_toggled)
        row2_lay.addWidget(self.chk_hover_sound)

        self.cmb_audio_device = QComboBox()
        self.cmb_audio_device.setFixedWidth(104)
        self.cmb_audio_device.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._refresh_audio_device_combo()
        self.cmb_audio_device.currentIndexChanged.connect(self._on_audio_device_changed)
        row2_lay.addWidget(self.cmb_audio_device)

        self.chk_auto_advance = QCheckBox("⤵ 跳下条")
        self.chk_auto_advance.setChecked(bool(self._settings.value("auto_advance_on_pass", True, type=bool)))
        self.chk_auto_advance.setToolTip("点击「✅ 通过」后自动滚动定位到下一条可见分镜")
        self.chk_auto_advance.setStyleSheet("font-size: 11px; color: #047857;")
        self.chk_auto_advance.toggled.connect(lambda v: self._settings.setValue("auto_advance_on_pass", bool(v)))
        row2_lay.addWidget(self.chk_auto_advance)

        self.cmb_card_size = QComboBox()
        self.cmb_card_size.addItems(list(STORY_CARD_SIZE_PRESETS.keys()))
        saved_sz = str(self._settings.value("row_video_size", "中图") or "中图")
        self.cmb_card_size.setCurrentText(saved_sz if saved_sz in STORY_CARD_SIZE_PRESETS else "中图")
        self.cmb_card_size.setFixedWidth(58)
        self.cmb_card_size.setToolTip("调整每条分镜卡片左侧视频画面的尺寸")
        self.cmb_card_size.currentTextChanged.connect(self._on_card_size_changed)
        row2_lay.addWidget(self.cmb_card_size)

        top_v.addWidget(self.quick_ctrl_bar)

        self.lbl_export_status = QLabel("")
        self.lbl_export_status.setWordWrap(True)
        self.lbl_export_status.setStyleSheet(
            "font-size: 11px; color: #065F46; font-weight: bold; background: #ECFDF5; "
            "border: 1px solid #A7F3D0; border-radius: 4px; padding: 3px 7px;"
        )
        self.lbl_export_status.setVisible(False)
        top_v.addWidget(self.lbl_export_status)
        root.addWidget(self.top_action_bar)

        # ═══════════════════════════════════════════════════
        # Main Stacked Pages: Page 0 = Quick-Review Segments | Page 1 = Finished Merged Video
        # (Attribute name `left_stack` kept for backward compatibility with existing callers/tests)
        # ═══════════════════════════════════════════════════
        self.left_stack = QStackedWidget()
        root.addWidget(self.left_stack, 1)

        # ── Page 0: Quick-Review Scrollable List (Left/Center) + Inspector (Right) ──
        seg_page = QWidget()
        seg_page_lay = QVBoxLayout(seg_page)
        seg_page_lay.setContentsMargins(0, 0, 0, 0)
        seg_page_lay.setSpacing(0)

        self.seg_splitter = QSplitter(Qt.Orientation.Horizontal)

        list_pane = QWidget()
        list_pane.setMinimumWidth(260)
        list_v = QVBoxLayout(list_pane)
        list_v.setContentsMargins(0, 0, 0, 0)
        list_v.setSpacing(4)

        self.lbl_rework_gate = QLabel("")
        self.lbl_rework_gate.setWordWrap(True)
        self.lbl_rework_gate.setStyleSheet(
            "background-color: #FFF1F2; color: #9F1239; border: 1px solid #FDA4AF; "
            "border-radius: 5px; padding: 5px 8px; font-size: 11px; font-weight: bold;"
        )
        self.lbl_rework_gate.setVisible(False)
        list_v.addWidget(self.lbl_rework_gate)

        self.lbl_quick_hint = QLabel(
            "💡 快速审核：直接向下滑动浏览分镜 · 悬停右侧空白区高倍静音速览 · 悬停左侧视频有声精听 · 点「备注/返修」自动暂停 · 双击打开精播"
        )
        self.lbl_quick_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.lbl_quick_hint.setStyleSheet("font-size: 10px; color: #64748B; padding: 1px 4px;")
        list_v.addWidget(self.lbl_quick_hint)

        self.quick_scroll_area = QScrollArea()
        self.quick_scroll_area.setObjectName("storyQuickScroll")
        self.quick_scroll_area.setWidgetResizable(True)
        self.quick_scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.quick_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.quick_scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.quick_scroll_area.setStyleSheet("QScrollArea#storyQuickScroll { background: transparent; }")
        self.quick_scroll_area.verticalScrollBar().setSingleStep(48)
        self.quick_scroll_area.verticalScrollBar().valueChanged.connect(self._on_quick_scroll_changed)

        self.quick_container = QWidget()
        self.quick_container.setStyleSheet("background: transparent;")
        self.quick_rows_layout = QVBoxLayout(self.quick_container)
        self.quick_rows_layout.setContentsMargins(2, 2, 6, 16)
        self.quick_rows_layout.setSpacing(8)

        self.lbl_quick_empty = QLabel("请选择左侧故事项目开始快速审核")
        self.lbl_quick_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_quick_empty.setStyleSheet("color: #64748B; font-size: 13px; padding: 48px 16px;")
        self.quick_rows_layout.addWidget(self.lbl_quick_empty)
        self.quick_rows_layout.addStretch(1)

        self.quick_scroll_area.setWidget(self.quick_container)

        self.quick_center_stack = QStackedWidget()
        self.quick_center_stack.setStyleSheet("background: transparent; border: none;")
        self.quick_center_stack.addWidget(self.quick_scroll_area)
        self.loading_overlay = _StoryLoadingOverlay(self.quick_center_stack)
        self.quick_center_stack.addWidget(self.loading_overlay)
        self.quick_center_stack.setCurrentWidget(self.quick_scroll_area)
        list_v.addWidget(self.quick_center_stack, 1)
        self.seg_splitter.addWidget(list_pane)

        # Right Inspector Pane (scrollable so nothing gets crushed on 1080p)
        self.inspector_scroll = QScrollArea()
        self.inspector_scroll.setWidgetResizable(True)
        self.inspector_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.inspector_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.inspector_scroll.setMinimumWidth(260)
        self.inspector_scroll.setMaximumWidth(420)

        ins_inner = QWidget()
        ll = QVBoxLayout(ins_inner)
        ll.setContentsMargins(4, 0, 2, 6)
        ll.setSpacing(6)

        # 1) Compact clickable segment jump tiles
        grid_box = QGroupBox("🎞️ 片段导航（左键定位 · 右键标色/通过）")
        grid_v = QVBoxLayout(grid_box)
        grid_v.setContentsMargins(5, 5, 5, 5)
        grid_v.setSpacing(3)

        legend_row = QHBoxLayout()
        legend_row.setSpacing(3)
        for bg, fg, bd, text, dashed in (
            ("#2563EB", "white", "#1D4ED8", "当前", False),
            ("#16A34A", "white", "#15803D", "通过", False),
            ("#0284C7", "white", "#0369A1", "剪辑", False),
            ("#E11D48", "white", "#BE123C", "返修", False),
            ("#D97706", "white", "#B45309", "已返修", False),
            ("#FFF7ED", "#C2410C", "#FB923C", "未生成", True),
        ):
            chip = QLabel(f" {text} ")
            bstyle = "dashed" if dashed else "solid"
            chip.setStyleSheet(
                f"background-color: {bg}; color: {fg}; border: 1px {bstyle} {bd}; "
                "border-radius: 3px; font-size: 9px; font-weight: bold; padding: 1px 2px;"
            )
            legend_row.addWidget(chip)
        legend_row.addStretch()
        grid_v.addLayout(legend_row)

        self.scroll_tiles = QScrollArea()
        self.scroll_tiles.setWidgetResizable(True)
        self.scroll_tiles.setMaximumHeight(86)
        self.scroll_tiles.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_tiles.setFrameShape(QFrame.Shape.NoFrame)
        self.tiles_container = QWidget()
        self.tiles_layout = QGridLayout(self.tiles_container)
        self.tiles_layout.setContentsMargins(2, 2, 2, 2)
        self.tiles_layout.setHorizontalSpacing(self._tile_gap)
        self.tiles_layout.setVerticalSpacing(self._tile_gap)
        self.tiles_layout.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.scroll_tiles.setWidget(self.tiles_container)
        grid_v.addWidget(self.scroll_tiles)
        ll.addWidget(grid_box)

        # 3) Two-Mode Segment Remark Editor
        self.seg_box = QGroupBox("📝 当前片段审核与修改备注")
        seg_box = self.seg_box
        seg_v = QVBoxLayout(seg_box)
        seg_v.setContentsMargins(8, 8, 8, 8)
        seg_v.setSpacing(6)

        self.lbl_cur_seg_title = QLabel("未选择分镜片段")
        self.lbl_cur_seg_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_cur_seg_title.setMinimumWidth(60)
        self.lbl_cur_seg_title.setWordWrap(True)
        self.lbl_cur_seg_title.setStyleSheet("font-weight: bold; font-size: 12px; color: #1E293B;")
        seg_v.addWidget(self.lbl_cur_seg_title)

        mode_row_wrap = QWidget()
        mode_row_wrap.setStyleSheet("background: transparent; border: none;")
        mode_row = _FlowLayout(mode_row_wrap, margin=0, h_spacing=4, v_spacing=4)
        self.btn_mode_approved = QPushButton("✅ 通过")
        self.btn_mode_approved.setCheckable(True)
        self.btn_mode_approved.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mode_approved.setToolTip("标记当前片段审核通过（导航格子变绿，便于区分已审与未审片段）")
        self.btn_mode_approved.clicked.connect(self._on_approved_button_clicked)
        mode_row.addWidget(self.btn_mode_approved)

        self.btn_mode_edit = QPushButton("✂️ 备注（剪辑）")
        self.btn_mode_edit.setCheckable(True)
        self.btn_mode_edit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mode_edit.setToolTip("片段已合格，仅记录后期剪辑时要修改的地方（支持直接文字描述，AI 自动分析定位）")
        self.btn_mode_edit.clicked.connect(lambda: self._on_mode_button_clicked("edit"))
        mode_row.addWidget(self.btn_mode_edit)

        self.btn_mode_rework = QPushButton("🔁 返修")
        self.btn_mode_rework.setCheckable(True)
        self.btn_mode_rework.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mode_rework.setToolTip(
            "片段不合格需重做：记录修改意见反馈 AI 重生图/改描述词/重设运镜；\n"
            "AI 会把旧视频移入「返修/」夹，本片在返修完成前不会进入剪辑环节。"
        )
        self.btn_mode_rework.clicked.connect(lambda: self._on_mode_button_clicked("rework"))
        mode_row.addWidget(self.btn_mode_rework)

        self.btn_clear_seg_note = QPushButton("🧹 清除")
        self.btn_clear_seg_note.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_seg_note.setToolTip("清除当前片段的通过/颜色/备注/返修状态，恢复待审核")
        self.btn_clear_seg_note.setStyleSheet(
            "padding: 4px 7px; background-color: #64748B; color: white; border-radius: 4px; font-weight: bold; font-size: 11px;"
        )
        self.btn_clear_seg_note.clicked.connect(self._on_clear_current_segment_note)
        mode_row.addWidget(self.btn_clear_seg_note)
        seg_v.addWidget(mode_row_wrap)

        # Non-shifting R-新增 segment insertion strip (works at top, middle, or end without renaming existing clips)
        ins_row = QHBoxLayout()
        ins_row.setSpacing(5)
        self.btn_insert_seg_before = QPushButton("⬆️ 上方加片段 (R-新增)")
        self.btn_insert_seg_before.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_insert_seg_before.setToolTip(
            "在当前片段正上方插入新增片段（若选第 1 段则插在最前）。\n"
            "使用独立的 R-新增 命名并冻结所有原有片段的视频文件名，绝不串位。"
        )
        self.btn_insert_seg_before.setStyleSheet(
            "QPushButton { padding: 3px 7px; font-size: 11px; font-weight: bold; color: #6D28D9; "
            "background: #F5F3FF; border: 1px solid #C4B5FD; border-radius: 4px; }"
            "QPushButton:hover { background: #7C3AED; color: white; }"
        )
        self.btn_insert_seg_before.clicked.connect(lambda: self._on_insert_segment_requested(self._current_idx, "before"))
        ins_row.addWidget(self.btn_insert_seg_before, 1)

        self.btn_insert_seg_after = QPushButton("⬇️ 下方加片段 (R-新增)")
        self.btn_insert_seg_after.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_insert_seg_after.setToolTip(
            "在当前片段正下方插入新增片段（两段之间或末尾）。\n"
            "使用独立的 R-新增 命名并冻结所有原有片段的视频文件名，绝不串位。"
        )
        self.btn_insert_seg_after.setStyleSheet(
            "QPushButton { padding: 3px 7px; font-size: 11px; font-weight: bold; color: #6D28D9; "
            "background: #F5F3FF; border: 1px solid #C4B5FD; border-radius: 4px; }"
            "QPushButton:hover { background: #7C3AED; color: white; }"
        )
        self.btn_insert_seg_after.clicked.connect(lambda: self._on_insert_segment_requested(self._current_idx, "after"))
        ins_row.addWidget(self.btn_insert_seg_after, 1)
        seg_v.addLayout(ins_row)

        # Custom tile color tag strip (works for both generated and ungenerated clips)
        color_row = QHBoxLayout()
        color_row.setSpacing(4)
        lbl_col = QLabel("🎨 标色:")
        lbl_col.setStyleSheet("font-size: 11px; font-weight: bold; color: #475569;")
        color_row.addWidget(lbl_col)
        for cinfo in SEGMENT_TAG_COLORS:
            ckey = cinfo["key"]
            cb = QPushButton("")
            cb.setCheckable(True)
            cb.setFixedSize(22, 20)
            cb.setCursor(Qt.CursorShape.PointingHandCursor)
            cb.setToolTip(f"给当前片段打上「{cinfo['label']}」标记（再点一次取消；已生成或未生成片段均可标记）")
            cb.clicked.connect(lambda _chk=False, k=ckey: self._on_tag_color_clicked(k))
            self._tag_color_buttons[ckey] = cb
            color_row.addWidget(cb)
        self.btn_clear_tag_color = QPushButton("无色")
        self.btn_clear_tag_color.setFixedHeight(20)
        self.btn_clear_tag_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_tag_color.setToolTip("清除当前片段的自定义颜色标记")
        self.btn_clear_tag_color.setStyleSheet(
            "padding: 0px 6px; font-size: 10px; color: #475569; background: #F1F5F9; "
            "border: 1px solid #CBD5E1; border-radius: 4px;"
        )
        self.btn_clear_tag_color.clicked.connect(lambda: self._on_tag_color_clicked(""))
        color_row.addWidget(self.btn_clear_tag_color)
        color_row.addStretch()
        seg_v.addLayout(color_row)

        self.lbl_mode_hint = QLabel("")
        self.lbl_mode_hint.setWordWrap(True)
        self.lbl_mode_hint.setStyleSheet("font-size: 11px; color: #475569; background: #F8FAFC; padding: 4px 6px; border-radius: 4px;")
        seg_v.addWidget(self.lbl_mode_hint)

        self.txt_seg_note = QTextEdit()
        self.txt_seg_note.setMinimumHeight(96)
        self.txt_seg_note.setPlaceholderText(
            "直接用自然语言描述这个片段要修改的内容：\n"
            "• 若选「✂️ 备注（剪辑用）」：如「后半段人物转身多余请剪掉」「开头太拖沓加快一点」\n"
            "• 若选「🔁 返修（重做）」：如「第2张参考图服装穿帮、镜头太远看不清表情，需重生图并改近景推镜」"
        )
        self.txt_seg_note.textChanged.connect(self._on_seg_note_text_changed)
        seg_v.addWidget(self.txt_seg_note, stretch=1)
        ll.addWidget(seg_box, stretch=1)

        # 4) Global note
        self.glob_box = QGroupBox("🌐 整片全局备注（选填）")
        glob_box = self.glob_box
        gv = QVBoxLayout(glob_box)
        gv.setContentsMargins(8, 6, 8, 6)
        self.txt_global_note = QTextEdit()
        self.txt_global_note.setMaximumHeight(54)
        self.txt_global_note.setPlaceholderText("例如：全片保持西班牙暖调、禁止 BGM/字幕，结尾留白 0.5 秒...")
        self.txt_global_note.textChanged.connect(self._on_global_note_text_changed)
        gv.addWidget(self.txt_global_note)
        ll.addWidget(glob_box)

        # 4b) Unified BGM selector for merging
        self.bgm_box = QGroupBox("🎵 合并配乐 / 主唱歌曲（支持分幕 BGM 与唱歌主轨）")
        bv = QVBoxLayout(self.bgm_box)
        bv.setContentsMargins(8, 6, 8, 6)
        bv.setSpacing(5)

        bgm_r1 = QHBoxLayout()
        bgm_r1.setSpacing(5)
        self.combo_bgm_mode = QComboBox()
        self.combo_bgm_mode.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_bgm_mode.setMinimumContentsLength(8)
        self.combo_bgm_mode.addItem("⚪ 无配乐", "none")
        self.combo_bgm_mode.addItem("🎤 歌曲主唱音轨", "song_lead")
        self.combo_bgm_mode.addItem("📚 选用本地音乐库", "library")
        self.combo_bgm_mode.addItem("🤖 AI从音乐库自动匹配", "ai_auto_library")
        self.combo_bgm_mode.addItem("✨ 新增Gemini生成配乐", "generate")
        self.combo_bgm_mode.currentIndexChanged.connect(self._on_bgm_controls_changed)
        bgm_r1.addWidget(self.combo_bgm_mode, stretch=1)

        self.spin_bgm_vol = QSpinBox()
        self.spin_bgm_vol.setRange(2, 120)
        self.spin_bgm_vol.setValue(16)
        self.spin_bgm_vol.setSuffix("%")
        self.spin_bgm_vol.setToolTip("配乐/主唱歌曲音量占比（普通 BGM 默认 16%；歌曲主唱模式默认 100%）")
        self.spin_bgm_vol.valueChanged.connect(self._on_bgm_controls_changed)
        bgm_r1.addWidget(self.spin_bgm_vol)

        self.chk_bgm_ducking = QCheckBox("人声闪避")
        self.chk_bgm_ducking.setChecked(True)
        self.chk_bgm_ducking.setToolTip("角色说话时自动压低背景音乐，停顿时柔和回升")
        self.chk_bgm_ducking.toggled.connect(self._on_bgm_controls_changed)
        bgm_r1.addWidget(self.chk_bgm_ducking)
        bv.addLayout(bgm_r1)

        self.lbl_bgm_selected = QLabel("未选择音乐")
        self.lbl_bgm_selected.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_bgm_selected.setMinimumWidth(60)
        self.lbl_bgm_selected.setStyleSheet("font-size: 11px; color: #475569;")
        bv.addWidget(self.lbl_bgm_selected)

        bgm_r2_wrap = QWidget()
        bgm_r2_wrap.setStyleSheet("background: transparent; border: none;")
        bgm_r2 = _FlowLayout(bgm_r2_wrap, margin=0, h_spacing=4, v_spacing=4)

        self.btn_pick_bgm = QPushButton("📚 选曲")
        self.btn_pick_bgm.setToolTip("从本地音乐库试听并选择一首统一背景音乐")
        self.btn_pick_bgm.clicked.connect(self._on_pick_bgm_clicked)
        bgm_r2.addWidget(self.btn_pick_bgm)

        self.btn_pick_song_lead = QPushButton("🎤 选主唱歌曲")
        self.btn_pick_song_lead.setStyleSheet("background: #2563EB; color: white; font-weight: bold; padding: 3px 7px; border-radius: 4px;")
        self.btn_pick_song_lead.setToolTip("唱歌剧情模式：直接选择本地整首歌曲作为主唱主音轨（合并时唱歌区间静音原视频防重唱，结尾口播自动保留原声）")
        self.btn_pick_song_lead.clicked.connect(self._on_pick_song_lead_clicked)
        bgm_r2.addWidget(self.btn_pick_song_lead)

        self.btn_ai_plan_bgm = QPushButton("🤖 AI写配乐词")
        self.btn_ai_plan_bgm.setStyleSheet("background: #0D9488; color: white; font-weight: bold; padding: 3px 7px; border-radius: 4px;")
        self.btn_ai_plan_bgm.setToolTip("根据当前项目剧本由 AI 生成无歌词纯音乐任务，推送至「🎵 音乐库与配乐」排队待生成")
        self.btn_ai_plan_bgm.clicked.connect(self._on_ai_plan_bgm_clicked)
        bgm_r2.addWidget(self.btn_ai_plan_bgm)

        self.btn_goto_bgm_tab = QPushButton("🎵 音乐库")
        self.btn_goto_bgm_tab.setToolTip("打开左侧「🎵 音乐库与配乐」页面管理音乐或启动 Gemini 生乐")
        self.btn_goto_bgm_tab.clicked.connect(lambda: self.openBgmLibraryRequested.emit())
        bgm_r2.addWidget(self.btn_goto_bgm_tab)

        self.btn_batch_apply_bgm = QPushButton("📋 应用到勾选")
        self.btn_batch_apply_bgm.setStyleSheet("background: #4F46E5; color: white; font-weight: bold; padding: 3px 7px; border-radius: 4px;")
        self.btn_batch_apply_bgm.setToolTip("将当前配乐模式（及已选本地曲目）一键批量应用到左侧已勾选的全部故事项目（自动保护唱歌主唱模式项目）")
        self.btn_batch_apply_bgm.clicked.connect(self._on_batch_apply_bgm_clicked)
        bgm_r2.addWidget(self.btn_batch_apply_bgm)
        bv.addWidget(bgm_r2_wrap)
        ll.addWidget(self.bgm_box)
        ll.addStretch(1)

        self.inspector_scroll.setWidget(ins_inner)
        self.seg_splitter.addWidget(self.inspector_scroll)
        self.seg_splitter.setStretchFactor(0, 3)
        self.seg_splitter.setStretchFactor(1, 1)
        self.seg_splitter.setSizes([620, 320])
        seg_page_lay.addWidget(self.seg_splitter)
        self.left_stack.addWidget(seg_page)

        # Page 1: Finished Merged Video Inspection & Acceptance Panel + Full HD Player
        merged_page = QWidget()
        merged_page_lay = QVBoxLayout(merged_page)
        merged_page_lay.setContentsMargins(0, 0, 0, 0)
        merged_page_lay.setSpacing(0)
        self.merged_splitter = QSplitter(Qt.Orientation.Horizontal)

        merged_left_w = QWidget()
        merged_left_w.setMinimumWidth(250)
        ml = QVBoxLayout(merged_left_w)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(8)

        self.final_review_box = QGroupBox("🏆 成品视频验收与复审（软件内直播）")
        fr_v = QVBoxLayout(self.final_review_box)
        fr_v.setContentsMargins(8, 8, 8, 8)
        fr_v.setSpacing(8)

        self.lbl_final_merged_info = QLabel("暂无 merged/ 成片（完成 AI 精剪合拼后即可直接在此播放与验收）")
        self.lbl_final_merged_info.setWordWrap(True)
        self.lbl_final_merged_info.setStyleSheet(
            "font-size: 12px; color: #475569; background: #F8FAFC; border: 1px solid #E2E8F0; "
            "border-radius: 5px; padding: 7px 8px;"
        )
        fr_v.addWidget(self.lbl_final_merged_info)

        fr_play_row = QHBoxLayout()
        fr_play_row.setSpacing(5)
        self.btn_final_play_merged = QPushButton("▶ 软件内播放成片")
        self.btn_final_play_merged.setStyleSheet(
            "padding: 6px 10px; background-color: #0284C7; color: white; border-radius: 5px; font-weight: bold;"
        )
        self.btn_final_play_merged.setEnabled(False)
        self.btn_final_play_merged.clicked.connect(lambda: self.show_merged_video(autoplay=True))
        fr_play_row.addWidget(self.btn_final_play_merged, 1)

        self.btn_final_open_external = QPushButton("↗ 系统播放")
        self.btn_final_open_external.setStyleSheet(
            "padding: 6px 8px; background-color: #475569; color: white; border-radius: 5px; font-weight: bold;"
        )
        self.btn_final_open_external.setEnabled(False)
        self.btn_final_open_external.setToolTip("使用系统默认播放器打开该成片")
        self.btn_final_open_external.clicked.connect(self.open_current_merged_external)
        fr_play_row.addWidget(self.btn_final_open_external)

        self.btn_final_open_merged_dir = QPushButton("📂 目录")
        self.btn_final_open_merged_dir.setStyleSheet(
            "padding: 6px 8px; background-color: #64748B; color: white; border-radius: 5px; font-weight: bold;"
        )
        self.btn_final_open_merged_dir.setEnabled(False)
        fr_play_row.addWidget(self.btn_final_open_merged_dir)
        fr_v.addLayout(fr_play_row)

        self.btn_final_collect_one = QPushButton("📦 移入今日上传夹（按日期归位 + 留已完成标记）")
        self.btn_final_collect_one.setStyleSheet(
            "padding: 7px 10px; background-color: #059669; color: white; border-radius: 5px; font-weight: bold;"
        )
        self.btn_final_collect_one.setToolTip("将本项目的成品视频直接移动到上传汇总目录的今日日期夹中（不占双倍空间），并在原目录留下「已完成_已归集移走.txt」")
        self.btn_final_collect_one.setEnabled(False)
        self.btn_final_collect_one.clicked.connect(self.collectMergedRequested.emit)
        fr_v.addWidget(self.btn_final_collect_one)

        fr_st_row = QHBoxLayout()
        fr_st_row.setSpacing(6)
        self.btn_final_approved = QPushButton("✅ 成品过关")
        self.btn_final_approved.setCheckable(True)
        self.btn_final_approved.setCursor(Qt.CursorShape.PointingHandCursor)
        fr_st_row.addWidget(self.btn_final_approved, 1)

        self.btn_final_reedit = QPushButton("🔁 需 AI 重剪")
        self.btn_final_reedit.setCheckable(True)
        self.btn_final_reedit.setCursor(Qt.CursorShape.PointingHandCursor)
        fr_st_row.addWidget(self.btn_final_reedit, 1)
        fr_v.addLayout(fr_st_row)

        fr_v.addWidget(QLabel("📝 成品复审备注（自动保存，AI 重剪时直接读取）："))
        self.txt_final_review_note = QTextEdit()
        self.txt_final_review_note.setMinimumHeight(110)
        self.txt_final_review_note.setPlaceholderText(
            "例如：第2段口播声音偏轻、00:18 右上角水印需遮挡、结尾多留 0.3 秒停顿...\n"
            "写完直接点击下方「🤖 立即 AI 重剪」，系统会自动触发 Antigravity 按意见重剪。"
        )
        fr_v.addWidget(self.txt_final_review_note, 1)

        fr_ai_row = QHBoxLayout()
        fr_ai_row.setSpacing(6)
        self.btn_final_ai_merge = QPushButton("🤖 AI精剪合拼")
        self.btn_final_ai_merge.setStyleSheet(
            "padding: 7px 10px; background-color: #4F46E5; color: white; border-radius: 5px; font-weight: bold;"
        )
        fr_ai_row.addWidget(self.btn_final_ai_merge, 1)

        self.btn_final_ai_reedit_go = QPushButton("🤖 立即 AI 重剪")
        self.btn_final_ai_reedit_go.setStyleSheet(
            "padding: 7px 10px; background-color: #7C3AED; color: white; border-radius: 5px; font-weight: bold;"
        )
        fr_ai_row.addWidget(self.btn_final_ai_reedit_go, 1)
        fr_v.addLayout(fr_ai_row)

        ml.addWidget(self.final_review_box, 1)
        self.merged_splitter.addWidget(merged_left_w)

        # ═══════════════════════════════════════════════════
        # Right Pane of Merged Page: Full HD Video Player (with seek slider)
        # ═══════════════════════════════════════════════════
        right_w = QWidget()
        right_w.setMinimumWidth(260)
        rl = QVBoxLayout(right_w)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(5)

        p_hdr = QHBoxLayout()
        p_hdr.setSpacing(6)
        self.lbl_player_title = QLabel("📹 请选择分镜或切换到「🏆 成品视频」")
        self.lbl_player_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_player_title.setStyleSheet("font-size: 12px; font-weight: bold; color: #1E293B;")
        p_hdr.addWidget(self.lbl_player_title, 1)

        self.btn_open_external_cur = QPushButton("↗ 系统播放")
        self.btn_open_external_cur.setToolTip("使用系统默认播放器打开当前正在预览的视频文件")
        self.btn_open_external_cur.setStyleSheet(
            "padding: 3px 8px; background-color: #64748B; color: white; border-radius: 4px; font-weight: bold; font-size: 11px;"
        )
        self.btn_open_external_cur.clicked.connect(self.open_current_video_external)
        p_hdr.addWidget(self.btn_open_external_cur)
        rl.addLayout(p_hdr)

        self.player_frame = QFrame()
        self.player_frame.setStyleSheet("background-color: #0F172A; border-radius: 6px;")
        self.player_frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        pf_lay = QVBoxLayout(self.player_frame)
        pf_lay.setContentsMargins(0, 0, 0, 0)

        self.lbl_player_placeholder = QLabel("请选择左侧带视频的分镜片段开始播放审核")
        self.lbl_player_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_player_placeholder.setStyleSheet("color: #CBD5E1; font-size: 13px; padding: 16px;")
        self.lbl_player_placeholder.setWordWrap(True)

        self.lbl_first_frame = QLabel()
        self.lbl_first_frame.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_first_frame.setMinimumHeight(240)
        self.lbl_first_frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.lbl_first_frame.setStyleSheet("background-color: #0F172A; border-radius: 6px;")
        self.lbl_first_frame.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lbl_first_frame.setToolTip("视频首帧预览（点击画面或下方「▶ 播放」开始播放）")
        self.lbl_first_frame.installEventFilter(self)
        self.lbl_first_frame.setVisible(False)

        self._player_frame_layout = pf_lay
        if not (HAS_QTMULTIMEDIA and QVideoWidget is not None and QMediaPlayer is not None):
            self.lbl_player_placeholder.setText("⚠️ 当前环境未启用 QtMultimedia，无法内嵌播放，仍可正常切换片段与打备注。")
        pf_lay.addWidget(self.lbl_first_frame)
        pf_lay.addWidget(self.lbl_player_placeholder)

        rl.addWidget(self.player_frame, stretch=1)

        # Simple seek bar + clock
        seek_row = QHBoxLayout()
        seek_row.setSpacing(8)
        self.slider_seek = QSlider(Qt.Orientation.Horizontal)
        self.slider_seek.setRange(0, 1000)
        self.slider_seek.setValue(0)
        self.slider_seek.sliderPressed.connect(self._on_seek_pressed)
        self.slider_seek.sliderReleased.connect(self._on_seek_released)
        self.slider_seek.sliderMoved.connect(self._on_seek_moved)
        seek_row.addWidget(self.slider_seek, stretch=1)

        self.lbl_clock = QLabel("00:00.0 / 00:00.0")
        self.lbl_clock.setStyleSheet("font-family: Consolas, monospace; font-weight: bold; color: #1E293B; font-size: 12px;")
        seek_row.addWidget(self.lbl_clock)
        rl.addLayout(seek_row)

        # Playback controls + Auto-next toggle
        ctrl = QHBoxLayout()
        ctrl.setSpacing(4)

        self.btn_prev = QPushButton("⏮ 上一条")
        self.btn_prev.setStyleSheet("padding: 5px 8px; background-color: #475569; color: white; border-radius: 4px; font-weight: bold;")
        self.btn_prev.clicked.connect(lambda: self.step_segment(-1))
        ctrl.addWidget(self.btn_prev)

        self.btn_play = QPushButton("▶ 播放")
        self.btn_play.setStyleSheet("padding: 5px 12px; background-color: #0284C7; color: white; border-radius: 4px; font-weight: bold;")
        self.btn_play.clicked.connect(self.toggle_play_pause)
        ctrl.addWidget(self.btn_play)

        self.btn_replay = QPushButton("↺ 重播")
        self.btn_replay.setToolTip("从头播放当前片段")
        self.btn_replay.setStyleSheet("padding: 5px 8px; background-color: #334155; color: white; border-radius: 4px; font-weight: bold;")
        self.btn_replay.clicked.connect(self.replay_current)
        ctrl.addWidget(self.btn_replay)

        self.btn_next = QPushButton("⏭ 下一条")
        self.btn_next.setStyleSheet("padding: 5px 8px; background-color: #475569; color: white; border-radius: 4px; font-weight: bold;")
        self.btn_next.clicked.connect(lambda: self.step_segment(1))
        ctrl.addWidget(self.btn_next)

        ctrl.addStretch()

        self.chk_auto_next = QCheckBox("🔁 自动下一条")
        self.chk_auto_next.setChecked(True)
        self.chk_auto_next.setToolTip("当前视频播完后，自动切换并播放下一个已生成的视频片段")
        self.chk_auto_next.setStyleSheet("font-weight: bold; color: #0F766E;")
        ctrl.addWidget(self.chk_auto_next)

        ctrl.addWidget(QLabel("倍速"))
        self.combo_rate = QComboBox()
        for rate in (0.5, 0.75, 1.0, 1.25, 1.5, 2.0):
            self.combo_rate.addItem(f"{rate:g}x", rate)
        self.combo_rate.setCurrentIndex(2)
        self.combo_rate.currentIndexChanged.connect(self._on_rate_changed)
        ctrl.addWidget(self.combo_rate)

        self.slider_vol = QSlider(Qt.Orientation.Horizontal)
        self.slider_vol.setRange(0, 100)
        self.slider_vol.setValue(85)
        self.slider_vol.setFixedWidth(60)
        self.slider_vol.setToolTip("音量")
        self.slider_vol.valueChanged.connect(self._on_volume_changed)
        ctrl.addWidget(self.slider_vol)

        rl.addLayout(ctrl)

        self.lbl_player_status = QLabel("")
        self.lbl_player_status.setStyleSheet("font-size: 11px; color: #475569;")
        self.lbl_player_status.setVisible(False)
        rl.addWidget(self.lbl_player_status)

        self.merged_splitter.addWidget(right_w)
        self.merged_splitter.setStretchFactor(0, 1)
        self.merged_splitter.setStretchFactor(1, 2)
        self.merged_splitter.setSizes([340, 560])
        merged_page_lay.addWidget(self.merged_splitter)
        self.left_stack.addWidget(merged_page)

        self._apply_mode_button_styles("none")
        self._update_mode_hint("none")
        self._apply_tag_color_styles("")
        self._apply_view_mode_styles()

        self._auto_pause_widgets = {
            self.seg_box,
            self.lbl_cur_seg_title,
            self.lbl_mode_hint,
            self.btn_mode_approved,
            self.btn_mode_edit,
            self.btn_mode_rework,
            self.btn_clear_seg_note,
            self.btn_clear_tag_color,
            self.txt_seg_note,
            self.txt_seg_note.viewport(),
            self.glob_box,
            self.txt_global_note,
            self.txt_global_note.viewport(),
            self.txt_final_review_note,
            self.txt_final_review_note.viewport(),
            *self._tag_color_buttons.values(),
        }
        for w in self._auto_pause_widgets:
            if w is not None:
                w.installEventFilter(self)

    def pause_if_playing(self, *, lock_hover_for_edit: bool = True) -> bool:
        """当正在播放视频时自动暂停（点击修改/备注/返修面板时触发），并锁定当前卡片悬停避免误恢复。"""
        paused = False
        if self._player is not None and QMediaPlayer is not None:
            try:
                if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                    self._player.pause()
                    paused = True
            except Exception:
                pass
        if self._active_hover_card is not None or self._hover_player_has_source:
            self.stop_all_video_previews()
            paused = True
        if lock_hover_for_edit and self._view_mode == "segments" and 0 <= self._current_idx < len(self._cards):
            self._hover_edit_locked = True
            self._hover_edit_locked_idx = self._current_idx
            self._hover_lock_cursor_pos = QCursor.pos()
            try:
                card = self._cards[self._current_idx]
                if card.has_video:
                    card.set_hover_play_state("locked")
            except RuntimeError:
                pass
        return paused

    def eventFilter(self, obj, event):
        if event is not None:
            etype = event.type()
            if obj in self._auto_pause_widgets and etype in (QEvent.Type.MouseButtonPress, QEvent.Type.FocusIn):
                self.pause_if_playing(lock_hover_for_edit=True)
            elif obj is self._hover_video_widget and self._hover_video_widget is not None:
                if etype in (QEvent.Type.Enter, QEvent.Type.MouseMove, QEvent.Type.Leave):
                    self._evaluate_cursor_zone()
                elif etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                    card = self._active_hover_card
                    if card is not None:
                        self.select_segment_index(card.seg_index, autoplay=False)
                        self._on_card_video_clicked(card.seg_index)
                elif etype == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton:
                    card = self._active_hover_card
                    if card is not None:
                        self._on_card_open_preview_dialog(card.seg_index)
                        return True
            elif obj is self.lbl_first_frame and etype == QEvent.Type.MouseButtonPress:
                self.toggle_play_pause()
                return True
        return super().eventFilter(obj, event)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._reflow_segment_tiles)

    def hideEvent(self, event):
        self.stop_all_video_previews()
        super().hideEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow_segment_tiles()
        if self._cur_first_frame_pixmap is not None and not self.lbl_first_frame.isHidden():
            self._update_first_frame_display()

    # ═══════════════════════════════════════════════════
    # Project & Segment Tile Grid Management
    # ═══════════════════════════════════════════════════
    @staticmethod
    def _project_review_signature(proj: dict | None) -> tuple | None:
        if not proj:
            return None
        pdir = str(proj.get("dir") or "").strip().lower()
        segs = proj.get("segments") or []
        seg_sig = tuple(
            (
                str(s.get("name") or ""),
                str(s.get("video_path") or ""),
                bool(s.get("completed")),
                len(s.get("images") or ()),
                str(s.get("platform") or ""),
                int(s.get("duration") or 0),
            )
            for s in segs
        )
        merged = str(proj.get("ai_merged_video_path") or proj.get("merged_video_path") or "")
        col = bool(proj.get("merged_collected"))
        return (pdir, seg_sig, merged, col)

    def has_pending_project(self) -> bool:
        return bool(self._has_staged_project)

    def _cancel_card_build(self):
        self._card_build_gen += 1
        self._card_build_active = False
        self._card_build_segs = []
        self._card_build_cursor = 0
        if hasattr(self, "quick_rows_layout"):
            self.quick_rows_layout.setEnabled(True)
        if hasattr(self, "loading_overlay"):
            self.loading_overlay.stop_loading()

    def suspend_loading_if_building(self):
        """When leaving 🎬 审核与成片播放 mid-load, stop spinner & re-stage so next visit finishes cleanly."""
        if self._card_build_active and self._proj is not None:
            proj = self._proj
            idx = self._card_build_initial_idx
            self._cancel_card_build()
            self._clear_quick_cards()
            self._staged_project = proj
            self._staged_seg_index = idx
            self._has_staged_project = True
            self._proj = None
            self._notes_data = {}
            self._loaded_project_sig = None
            if hasattr(self, "quick_center_stack"):
                self.quick_center_stack.setCurrentWidget(self.quick_scroll_area)

    def stage_project(self, proj: dict | None, initial_seg_index: int = 0) -> bool:
        """Silently records the active project without building cards, decoding thumbnails, or opening players.

        Called when the user is on 「分镜与提示词」 or 「多引擎托管」 so switching to 「故事视频」 or
        changing story projects is instantaneous with zero flicker.
        """
        new_sig = self._project_review_signature(proj)
        if not self._has_staged_project and not self._card_build_active:
            if proj is None and self._proj is None:
                return False
            if proj is not None and self._proj is not None and new_sig == self._loaded_project_sig:
                self._proj = proj
                return False
        self._flush_pending_save()
        self._cancel_card_build()
        self.release_media(wait_workers=False)
        self._staged_project = proj
        self._staged_seg_index = int(initial_seg_index or 0)
        self._has_staged_project = True
        self._proj = None
        self._notes_data = {}
        self._loaded_project_sig = None
        self._cards_need_build = False
        return True

    def commit_staged_project(self, *, async_ui: bool = True):
        """Materializes any staged project (showing a circular spinner & chunked card build when async_ui=True)."""
        if not self._has_staged_project:
            if self._cards_need_build and self._view_mode == "segments" and self._proj is not None:
                self._cards_need_build = False
                if async_ui:
                    self._start_async_card_build(self._current_idx if self._current_idx >= 0 else 0)
                else:
                    self._rebuild_quick_cards()
                    self.select_segment_index(self._current_idx if self._current_idx >= 0 else 0, autoplay=False)
            return
        proj = self._staged_project
        seg_idx = self._staged_seg_index
        self._staged_project = None
        self._staged_seg_index = 0
        self._has_staged_project = False
        if not async_ui or proj is None or self._view_mode == "merged":
            self.set_project(proj, initial_seg_index=seg_idx)
            return
        self._begin_async_project_load(proj, initial_seg_index=seg_idx)

    def _begin_async_project_load(self, proj: dict, *, initial_seg_index: int = 0):
        self._flush_pending_save()
        self._cancel_card_build()
        self.release_media(wait_workers=False)
        self._proj = proj
        self._loaded_project_sig = self._project_review_signature(proj)
        self._current_idx = -1
        self._duration_s = 0.0
        self._position_s = 0.0
        self._status_filter = "all"
        self._hover_edit_locked = False
        self._hover_edit_locked_idx = -1
        self._hover_lock_cursor_pos = None
        if "all" in self._filter_buttons:
            self._filter_buttons["all"].setChecked(True)
            self._style_filter_buttons()
        self.lbl_export_status.setVisible(False)
        self.lbl_player_status.setVisible(False)

        self._notes_data = load_project_edit_notes(proj.get("dir") or ".", proj.get("name") or "")
        self._note_dirty = False
        self._bgm_dirty = False
        self._suppress_text_sync = True
        self.txt_global_note.setPlainText(self._notes_data.get("global_note") or "")
        self._apply_bgm_config_to_ui(self._notes_data.get("bgm_config"))
        self._suppress_text_sync = False

        self.setUpdatesEnabled(False)
        try:
            self._rebuild_segment_tiles()
            self._refresh_filter_counts()
            self._refresh_merged_mode_badge()
            self._refresh_rework_gate_ui()

            segs = proj.get("segments") or []
            if not segs:
                self._clear_quick_cards()
                self._apply_card_filter()
                self.lbl_cur_seg_title.setText(f"项目 {proj.get('name', '')} 暂无分镜目录")
                self.quick_center_stack.setCurrentWidget(self.quick_scroll_area)
                return
            idx = initial_seg_index if 0 <= initial_seg_index < len(segs) else 0
            # Select target segment metadata/editor immediately so callers & the right inspector
            # can view/edit remarks without waiting for the async card-build chunks to finish.
            self._current_idx = idx
            seg0 = segs[idx]
            seg0_name = seg0.get("name") or f"segment_{idx + 1}"
            has_v0 = self._tile_has_vid_cache[idx] if idx < len(self._tile_has_vid_cache) else bool(seg0.get("video_path") and Path(str(seg0.get("video_path"))).is_file())
            st0_label = "✅ 已生成" if has_v0 else "⏳ 待生成"
            self.lbl_cur_seg_title.setText(f"片段 {idx + 1}/{len(segs)} · {seg0_name} · {st0_label}")
            if hasattr(self, "lbl_player_title") and self._view_mode == "segments":
                self.lbl_player_title.setText(f"📹 分镜 {idx + 1}/{len(segs)} · {seg0_name} ({st0_label})")
            self._load_current_segment_note_ui()
            self._refresh_segment_tiles_styles(only_indices=(idx,))
            self._start_async_card_build(idx)
        finally:
            self.setUpdatesEnabled(True)

    def set_project(self, proj: dict | None, initial_seg_index: int = 0):
        self._has_staged_project = False
        self._staged_project = None
        self._staged_seg_index = 0
        self._flush_pending_save()
        self._cancel_card_build()
        self.release_media()
        self._proj = proj
        self._loaded_project_sig = self._project_review_signature(proj)
        self._cards_need_build = False
        if hasattr(self, "quick_center_stack"):
            self.quick_center_stack.setCurrentWidget(self.quick_scroll_area)
        self._current_idx = -1
        self._duration_s = 0.0
        self._position_s = 0.0
        self._status_filter = "all"
        self._hover_edit_locked = False
        self._hover_edit_locked_idx = -1
        self._hover_lock_cursor_pos = None
        if "all" in self._filter_buttons:
            self._filter_buttons["all"].setChecked(True)
            self._style_filter_buttons()
        self.lbl_export_status.setVisible(False)
        self.lbl_player_status.setVisible(False)

        if not proj:
            self._notes_data = {}
            self._suppress_text_sync = True
            self.txt_global_note.clear()
            self.txt_seg_note.clear()
            self._apply_bgm_config_to_ui(default_bgm_config())
            self._suppress_text_sync = False
            self._rebuild_segment_tiles()
            self._rebuild_quick_cards()
            self._refresh_filter_counts()
            self.lbl_cur_seg_title.setText("未选择故事项目")
            self._refresh_rework_gate_ui()
            return

        self._notes_data = load_project_edit_notes(proj.get("dir") or ".", proj.get("name") or "")
        self._note_dirty = False
        self._bgm_dirty = False
        self._suppress_text_sync = True
        self.txt_global_note.setPlainText(self._notes_data.get("global_note") or "")
        self._apply_bgm_config_to_ui(self._notes_data.get("bgm_config"))
        self._suppress_text_sync = False

        self._rebuild_segment_tiles()
        if self._view_mode == "merged":
            self._clear_quick_cards()
            self._cards_need_build = bool(proj.get("segments"))
        else:
            self._rebuild_quick_cards()
        self._refresh_filter_counts()
        self._refresh_merged_mode_badge()

        segs = proj.get("segments") or []
        if self._view_mode == "merged":
            self._load_current_merged_into_player(autoplay=False)
            if segs:
                self._current_idx = initial_seg_index if 0 <= initial_seg_index < len(segs) else 0
                self._load_current_segment_note_ui()
        elif segs:
            idx = initial_seg_index if 0 <= initial_seg_index < len(segs) else 0
            self.select_segment_index(idx, autoplay=False)
        else:
            self.lbl_cur_seg_title.setText(f"项目 {proj.get('name', '')} 暂无分镜目录")
            self._refresh_rework_gate_ui()

    def _resolve_merged_playable_path(self) -> tuple[str, bool]:
        """Returns (video_path, is_from_collected_dest) for the active project's merged video."""
        if not self._proj:
            return "", False
        active_vp = str(self._proj.get("ai_merged_video_path") or self._proj.get("merged_video_path") or "").strip()
        if active_vp and Path(active_vp).is_file():
            return active_vp, False
        cinfo = self._proj.get("merged_collected_info") or {}
        dest_p = str(cinfo.get("dest_path") or "").strip()
        if dest_p and Path(dest_p).is_file():
            return dest_p, True
        return "", False

    def _refresh_merged_mode_badge(self):
        if not hasattr(self, "btn_view_merged"):
            return
        segs = (self._proj or {}).get("segments") or []
        self.btn_view_segments.setText(f"📹 分镜素材 ({len(segs)})")
        active_vp = str((self._proj or {}).get("ai_merged_video_path") or (self._proj or {}).get("merged_video_path") or "")
        has_active = bool(active_vp and Path(active_vp).is_file())
        is_col = bool((self._proj or {}).get("merged_collected"))
        if has_active:
            self.btn_view_merged.setText("🏆 成品视频 · 可播")
        elif is_col:
            cdate = str(((self._proj or {}).get("merged_collected_info") or {}).get("date") or "")
            short_d = cdate[5:] if len(cdate) == 10 else cdate
            self.btn_view_merged.setText(f"📦 成品(已归位 {short_d})" if short_d else "📦 成品(已归位)")
        else:
            self.btn_view_merged.setText("⏳ 成品视频(暂无)")
        self._apply_view_mode_styles()

    def _apply_view_mode_styles(self):
        is_merged = (self._view_mode == "merged")
        self.btn_view_segments.blockSignals(True)
        self.btn_view_merged.blockSignals(True)
        self.btn_view_segments.setChecked(not is_merged)
        self.btn_view_merged.setChecked(is_merged)
        self.btn_view_segments.blockSignals(False)
        self.btn_view_merged.blockSignals(False)
        if is_merged:
            self.btn_view_segments.setStyleSheet(
                "padding: 4px 10px; background: #F1F5F9; color: #475569; border: 1px solid #CBD5E1; border-radius: 5px; font-weight: bold; font-size: 11px;"
            )
            self.btn_view_merged.setStyleSheet(
                "padding: 4px 10px; background: #0F766E; color: white; border: 2px solid #115E59; border-radius: 5px; font-weight: bold; font-size: 11px;"
            )
        else:
            self.btn_view_segments.setStyleSheet(
                "padding: 4px 10px; background: #2563EB; color: white; border: 2px solid #1D4ED8; border-radius: 5px; font-weight: bold; font-size: 11px;"
            )
            self.btn_view_merged.setStyleSheet(
                "padding: 4px 10px; background: #ECFDF5; color: #065F46; border: 1px solid #6EE7B7; border-radius: 5px; font-weight: bold; font-size: 11px;"
            )
        if hasattr(self, "quick_ctrl_bar"):
            self.quick_ctrl_bar.setVisible(not is_merged)
        if hasattr(self, "left_stack"):
            self.left_stack.setCurrentIndex(1 if is_merged else 0)
        for w in (getattr(self, "btn_prev", None), getattr(self, "btn_next", None), getattr(self, "chk_auto_next", None)):
            if w is not None:
                w.setVisible(not is_merged)

    def _load_current_merged_into_player(self, *, autoplay: bool = False):
        vp_str, from_collected = self._resolve_merged_playable_path()
        self._current_merged_playable = vp_str
        if hasattr(self, "btn_final_open_external"):
            self.btn_final_open_external.setEnabled(bool(vp_str))
        if vp_str:
            vp = Path(vp_str)
            prefix = "📦 预览已归位成片" if from_collected else "🏆 正在预览最终成片"
            self.lbl_player_title.setText(f"{prefix} · {vp.name}")
            self._load_video_file(vp, autoplay=autoplay)
            if from_collected:
                cdate = str(((self._proj or {}).get("merged_collected_info") or {}).get("date") or "")
                self.lbl_player_status.setText(f"📦 本成片已于 {cdate} 归位至上传目录（当前从目标路径直播预览）")
                self.lbl_player_status.setVisible(True)
        else:
            self.lbl_player_title.setText("⏳ 当前项目暂无可播放的成品视频")
            self._load_video_file(None, autoplay=False)
            if (self._proj or {}).get("merged_collected"):
                dest_p = str(((self._proj or {}).get("merged_collected_info") or {}).get("dest_path") or "")
                self.lbl_player_placeholder.setText(f"📦 本项目成片已归位移动至上传目录：\n{dest_p or '(目标文件已移走)'}")
            else:
                self.lbl_player_placeholder.setText("⏳ 暂无 merged/ 成品视频（点击左侧「🤖 AI精剪合拼」生成成片后即可直接在此播放）")

    def set_view_mode(self, mode: str, *, autoplay: bool = False):
        target = "merged" if str(mode).lower() == "merged" else "segments"
        self.stop_all_video_previews()
        self._view_mode = target
        self._apply_view_mode_styles()
        if not self._proj:
            return
        if target == "merged":
            self._load_current_merged_into_player(autoplay=autoplay)
        else:
            if self._cards_need_build:
                self._cards_need_build = False
                self._rebuild_quick_cards()
            segs = self._proj.get("segments") or []
            if segs:
                idx = self._current_idx if 0 <= self._current_idx < len(segs) else 0
                self.select_segment_index(idx, autoplay=autoplay)
            else:
                self.lbl_player_title.setText("📹 当前项目暂无分镜视频")
                self._load_video_file(None, autoplay=False)

    def show_merged_video(self, *, autoplay: bool = True):
        """Public shortcut: switches to Finished Merged Video mode and plays immediately inside FlowCue."""
        self._refresh_merged_mode_badge()
        self.set_view_mode("merged", autoplay=autoplay)

    def open_current_merged_external(self):
        vp_str, _ = self._resolve_merged_playable_path()
        if vp_str and Path(vp_str).is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(vp_str))

    def open_current_video_external(self):
        if self._view_mode == "merged":
            self.open_current_merged_external()
            return
        seg = self._current_seg()
        vp = str((seg or {}).get("video_path") or "")
        if vp and Path(vp).is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(vp))

    def _clear_tiles_layout(self):
        while self.tiles_layout.count() > 0:
            item = self.tiles_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._seg_tile_buttons = []
        self._tile_has_vid_cache = []

    def _compute_tile_cols(self) -> int:
        avail_w = 0
        try:
            avail_w = self.scroll_tiles.viewport().width()
        except Exception:
            avail_w = 0
        if avail_w <= 60:
            return 7
        step = self._tile_w + self._tile_gap
        return max(5, min(14, (avail_w - 6) // step))

    def _reflow_segment_tiles(self):
        new_cols = self._compute_tile_cols()
        if new_cols == self._tile_cols and self._seg_tile_buttons:
            return
        self._tile_cols = new_cols
        for i, btn in enumerate(self._seg_tile_buttons):
            self.tiles_layout.addWidget(btn, i // new_cols, i % new_cols)

    def _compute_segment_display_badges(self, segs: list[dict]) -> tuple[list[str], list[str]]:
        """返回 (导航格子短标签, 卡片徽标)：R-新增 显示 R1/R2 且不挤占原有数字序号。"""
        tile_labels: list[str] = []
        card_badges: list[str] = []
        normal_seq = 0
        for seg in segs or []:
            sname = str(seg.get("name") or "")
            if bool(seg.get("is_r_new") or is_r_new_segment_name(sname)):
                short = format_r_new_short_badge(sname)
                tile_labels.append(short)
                card_badges.append(sname if len(sname) <= 12 else short)
            else:
                normal_seq += 1
                tile_labels.append(str(normal_seq))
                card_badges.append(f"#{normal_seq:02d}")
        return tile_labels, card_badges

    def _rebuild_segment_tiles(self):
        self._clear_tiles_layout()
        segs = (self._proj or {}).get("segments") or []
        tile_labels, _card_badges = self._compute_segment_display_badges(segs)
        cols = self._compute_tile_cols()
        self._tile_cols = cols
        self.tiles_container.setUpdatesEnabled(False)
        try:
            for i, seg in enumerate(segs):
                vp = str(seg.get("video_path") or "")
                has_vid = bool(vp and Path(vp).is_file())
                self._tile_has_vid_cache.append(has_vid)
                btn = QPushButton(tile_labels[i] if i < len(tile_labels) else str(i + 1))
                btn.setFixedSize(self._tile_w, self._tile_h)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                btn.clicked.connect(lambda _, idx=i: self.select_segment_index(idx, autoplay=False, scroll_to_card=True))
                btn.customContextMenuRequested.connect(
                    lambda pos, idx=i, b=btn: self._on_tile_context_menu(idx, b.mapToGlobal(pos))
                )
                self.tiles_layout.addWidget(btn, i // cols, i % cols)
                self._seg_tile_buttons.append(btn)
            self._refresh_segment_tiles_styles()
            self._refresh_review_progress_label()
        finally:
            self.tiles_container.setUpdatesEnabled(True)

    def _on_insert_segment_requested(self, anchor_idx: int, position: str = "after"):
        """弹出防串位新增弹窗并在指定位置插入 R-新增 片段。"""
        if not self._proj:
            QMessageBox.information(self, "提示", "请先选择一个故事项目再插入新增片段。")
            return
        proj_dir_str = str(self._proj.get("dir") or "").strip()
        if not proj_dir_str or not Path(proj_dir_str).is_dir():
            QMessageBox.warning(self, "提示", "项目目录不存在，无法插入片段。")
            return
        segs = self._proj.get("segments") or []
        anchor_name = ""
        if 0 <= anchor_idx < len(segs):
            anchor_name = str(segs[anchor_idx].get("name") or "")
        meta = self._proj.get("meta") if isinstance(self._proj.get("meta"), dict) else {}
        def_plat = str(meta.get("default_platform") or STORY_PLATFORM_MUSE)

        self.pause_if_playing(lock_hover_for_edit=False)
        dlg = _InsertStorySegmentDialog(
            Path(proj_dir_str),
            anchor_seg_name=anchor_name,
            position=position,
            default_platform=def_plat,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.get_values()
        self._flush_pending_save()
        self.aboutToSaveNotes.emit()
        res = insert_story_segment(
            proj_dir_str,
            anchor_seg_name=anchor_name,
            position=position,
            title=vals["title"],
            prompt=vals["prompt"],
            duration=vals["duration"],
            platform=vals["platform"],
            input_source=vals["input_source"],
            ref_images=vals["ref_images"],
        )
        if not res.get("ok"):
            QMessageBox.warning(self, "插入失败", str(res.get("error") or "未知错误"))
            return
        new_seg_name = str(res.get("seg_name") or "")
        self.lbl_export_status.setText(
            f"✅ 已插入 {new_seg_name}（videos/{res.get('video_filename')}），"
            f"已冻结原有 {int(res.get('frozen_count') or 0)} 个片段命名不串位"
        )
        self.lbl_export_status.setVisible(True)
        self.segmentInserted.emit(proj_dir_str, new_seg_name)

    def _on_tile_context_menu(self, index: int, global_pos):
        """右键任意导航格子直接标记通过 / 需返修 / 自定义颜色 / 清除 / 上下插入 R-新增 片段。"""
        if not self._proj:
            return
        segs = self._proj.get("segments") or []
        if not (0 <= index < len(segs)):
            return
        seg = segs[index]
        seg_name = seg.get("name") or f"segment_{index + 1}"
        st = get_segment_note_state(self._notes_data, seg_name)

        menu = QMenu(self)
        act_approve = menu.addAction("⬜ 取消已通过" if st.get("approved") else "✅ 标记为已通过")
        act_rework = menu.addAction("🔁 标记为需返修")
        menu.addSeparator()
        act_ins_before = menu.addAction("⬆️ 在此片段上方插入新增片段 (R-新增)")
        act_ins_after = menu.addAction("⬇️ 在此片段下方插入新增片段 (R-新增)")
        menu.addSeparator()
        color_actions = {}
        for cinfo in SEGMENT_TAG_COLORS:
            mark = " ✓" if st.get("tag_color") == cinfo["key"] else ""
            a = menu.addAction(f"{cinfo['label']}{mark}")
            color_actions[a] = cinfo["key"]
        act_clear_color = menu.addAction("⬜ 清除颜色标记")
        menu.addSeparator()
        act_clear_all = menu.addAction("🧹 清除本段全部标记与备注")

        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen == act_ins_before:
            self._on_insert_segment_requested(index, "before")
            return
        if chosen == act_ins_after:
            self._on_insert_segment_requested(index, "after")
            return
        if index == self._current_idx:
            self._flush_pending_save()

        if chosen == act_approve:
            set_segment_approved(self._notes_data, seg_name, not bool(st.get("approved")))
        elif chosen == act_rework:
            set_segment_note(self._notes_data, seg_name, note_mode="rework")
        elif chosen in color_actions:
            ckey = color_actions[chosen]
            next_c = "" if st.get("tag_color") == ckey else ckey
            set_segment_tag_color(self._notes_data, seg_name, next_c)
        elif chosen == act_clear_color:
            set_segment_tag_color(self._notes_data, seg_name, "")
        elif chosen == act_clear_all:
            set_segment_note(
                self._notes_data,
                seg_name,
                note_mode="none",
                edit_note="",
                rework_note="",
                review_status="待审核",
                tag_color="",
            )

        if index == self._current_idx:
            self._load_current_segment_note_ui()
        self._persist_notes(emit_signal=True)
        self._refresh_segment_tiles_styles(only_indices=(index,))
        self._refresh_quick_cards_state(only_indices=(index,))
        self._refresh_filter_counts()
        self._refresh_review_progress_label()
        self._refresh_rework_gate_ui()

    def _refresh_review_progress_label(self):
        if not hasattr(self, "lbl_review_progress"):
            return
        segs = (self._proj or {}).get("segments") or []
        if not segs:
            self.lbl_review_progress.setText("")
            self.lbl_review_progress.setVisible(False)
            return
        approved_cnt = 0
        reworked_cnt = 0
        missing_cnt = 0
        for i, seg in enumerate(segs):
            seg_name = seg.get("name") or f"segment_{i + 1}"
            st = get_segment_note_state(self._notes_data, seg_name)
            if st.get("approved"):
                approved_cnt += 1
            elif st.get("note_mode") == "reworked":
                reworked_cnt += 1
            has_vid = self._tile_has_vid_cache[i] if i < len(self._tile_has_vid_cache) else bool(seg.get("video_path"))
            if not has_vid:
                missing_cnt += 1
        parts = [f"过 {approved_cnt}/{len(segs)}"]
        if reworked_cnt:
            parts.append(f"已返 {reworked_cnt}")
        if missing_cnt:
            parts.append(f"缺 {missing_cnt}")
        self.lbl_review_progress.setText(" · ".join(parts))
        self.lbl_review_progress.setVisible(True)

    def _refresh_segment_tiles_styles(self, only_indices: tuple[int, ...] | list[int] | None = None, *, update_tooltip: bool = True):
        segs = (self._proj or {}).get("segments") or []
        tile_base = (
            f"padding: 0px; margin: 0px; "
            f"min-width: {self._tile_w}px; max-width: {self._tile_w}px; "
            f"min-height: {self._tile_h}px; max-height: {self._tile_h}px; "
            "text-align: center; border-radius: 5px;"
        )
        if only_indices is None:
            indices = range(len(self._seg_tile_buttons))
        else:
            seen: set[int] = set()
            indices = []
            for idx in only_indices:
                if 0 <= idx < len(self._seg_tile_buttons) and idx not in seen:
                    seen.add(idx)
                    indices.append(idx)

        for i in indices:
            if i >= len(segs):
                continue
            btn = self._seg_tile_buttons[i]
            seg = segs[i]
            seg_name = seg.get("name") or f"segment_{i + 1}"
            st = get_segment_note_state(self._notes_data, seg_name)
            mode = st["note_mode"]
            is_approved = bool(st.get("approved"))
            tag_color = str(st.get("tag_color") or "")
            if i < len(self._tile_has_vid_cache):
                has_vid = self._tile_has_vid_cache[i]
            else:
                has_vid = bool(seg.get("video_path") and Path(seg["video_path"]).is_file())
            is_cur = (i == self._current_idx)

            sig = (is_cur, mode, is_approved, tag_color, has_vid)
            if getattr(btn, "_cached_tile_sig", None) != sig:
                btn._cached_tile_sig = sig
                cinfo = SEGMENT_TAG_COLOR_MAP.get(tag_color)
                if is_cur:
                    if cinfo:
                        bd_col = cinfo["bg"]
                    elif mode == "rework":
                        bd_col = "#E11D48"
                    elif mode == "reworked":
                        bd_col = "#F59E0B"
                    elif mode == "edit":
                        bd_col = "#38BDF8"
                    elif is_approved:
                        bd_col = "#4ADE80"
                    elif not has_vid:
                        bd_col = "#FB923C"
                    else:
                        bd_col = "#1E40AF"
                    bd_style = "dashed" if (not has_vid and not cinfo and mode == "none") else "solid"
                    style = (
                        f"{tile_base} background-color: #2563EB; color: white; "
                        f"border: 2px {bd_style} {bd_col}; font-weight: bold; font-size: 12px;"
                    )
                elif cinfo:
                    bd_style = "dashed" if not has_vid else "solid"
                    bd_w = "2px" if not has_vid else "1px"
                    style = (
                        f"{tile_base} background-color: {cinfo['bg']}; color: {cinfo['fg']}; "
                        f"border: {bd_w} {bd_style} {cinfo['border']}; font-weight: bold; font-size: 12px;"
                    )
                elif mode == "rework":
                    style = (
                        f"{tile_base} background-color: #E11D48; color: white; "
                        "border: 1px solid #BE123C; font-weight: bold; font-size: 12px;"
                    )
                elif mode == "reworked":
                    style = (
                        f"{tile_base} background-color: #D97706; color: white; "
                        "border: 1px solid #B45309; font-weight: bold; font-size: 12px;"
                    )
                elif mode == "edit":
                    style = (
                        f"{tile_base} background-color: #0284C7; color: white; "
                        "border: 1px solid #0369A1; font-weight: bold; font-size: 12px;"
                    )
                elif is_approved:
                    style = (
                        f"{tile_base} background-color: #16A34A; color: white; "
                        "border: 1px solid #15803D; font-weight: bold; font-size: 12px;"
                    )
                elif has_vid:
                    style = (
                        f"{tile_base} background-color: #F1F5F9; color: #1E293B; "
                        "border: 1px solid #CBD5E1; font-weight: bold; font-size: 12px;"
                    )
                else:
                    style = (
                        f"{tile_base} background-color: #FFF7ED; color: #C2410C; "
                        "border: 1px dashed #FB923C; font-weight: bold; font-size: 12px;"
                    )
                btn.setStyleSheet(style)

            if update_tooltip:
                note_preview = (st["rework_note"] if mode in ("rework", "reworked") else st["edit_note"]).strip()
                if mode == "rework":
                    mode_zh = "🔁 需返修"
                elif mode == "reworked":
                    mode_zh = "🔄 已返修（待复核）"
                elif mode == "edit":
                    mode_zh = "✂️ 剪辑备注"
                elif is_approved:
                    mode_zh = "✅ 已通过"
                else:
                    mode_zh = "待审核"
                cinfo = SEGMENT_TAG_COLOR_MAP.get(tag_color)
                color_tail = f" | 标色：{cinfo['label']}" if cinfo else ""
                vid_zh = "已生成" if has_vid else "⏳ 未生成"
                tip = f"#{i + 1} {seg_name}\n视频：{vid_zh} | 状态：{mode_zh}{color_tail}"
                if note_preview:
                    tip += f"\n内容：{note_preview[:120]}"
                tip += "\n（右键此格子可快速标记通过/颜色）"
                if getattr(btn, "_cached_tile_tip", None) != tip:
                    btn._cached_tile_tip = tip
                    btn.setToolTip(tip)

    def _current_seg(self) -> dict | None:
        if not self._proj:
            return None
        segs = self._proj.get("segments") or []
        if 0 <= self._current_idx < len(segs):
            return segs[self._current_idx]
        return None

    def select_segment_index(self, index: int, *, autoplay: bool = False, scroll_to_card: bool = False):
        if not self._proj:
            return
        segs = self._proj.get("segments") or []
        if not (0 <= index < len(segs)):
            return

        prev_idx = self._current_idx
        if prev_idx >= 0 and prev_idx != index:
            self._flush_pending_save()

        self._current_idx = index
        seg = segs[index]
        seg_name = seg.get("name") or f"segment_{index + 1}"
        vp_str = str(seg.get("video_path") or "")
        vp = Path(vp_str) if vp_str else None
        has_vid = bool(vp and vp.is_file())
        if index < len(self._tile_has_vid_cache):
            self._tile_has_vid_cache[index] = has_vid

        st_label = "✅ 已生成" if has_vid else "⏳ 待生成"
        self.lbl_cur_seg_title.setText(f"片段 {index + 1}/{len(segs)} · {seg_name} · {st_label}")
        if hasattr(self, "lbl_player_title") and self._view_mode == "segments":
            self.lbl_player_title.setText(f"📹 分镜 {index + 1}/{len(segs)} · {seg_name} ({st_label})")

        self._load_current_segment_note_ui()
        if prev_idx >= 0:
            self._refresh_segment_tiles_styles(only_indices=(prev_idx, index))
        else:
            self._refresh_segment_tiles_styles(only_indices=(index,))

        if 0 <= prev_idx < len(self._cards):
            self._cards[prev_idx].set_selected(False)
        if 0 <= index < len(self._cards):
            card = self._cards[index]
            card.set_selected(True)
            if scroll_to_card and card.isVisible():
                try:
                    self.quick_scroll_area.ensureWidgetVisible(card, 0, 24)
                except RuntimeError:
                    pass

        self._refresh_rework_gate_ui()
        if self._view_mode == "segments":
            if autoplay:
                self._load_video_file(vp if has_vid else None, autoplay=True)
            else:
                cached_pix = _get_cached_video_first_frame(vp) if has_vid else None
                if cached_pix is not None and not self._has_video_started:
                    self._cur_first_frame_pixmap = cached_pix
                    self._update_first_frame_display()
                    self._show_player_surface("first_frame")

    def step_segment(self, delta: int, *, autoplay: bool = False):
        if not self._proj:
            return
        segs = self._proj.get("segments") or []
        if not segs:
            return
        nxt = max(0, min(len(segs) - 1, self._current_idx + delta))
        if nxt != self._current_idx:
            self.select_segment_index(nxt, autoplay=autoplay)

    def advance_to_next_playable(self, *, autoplay: bool = True) -> bool:
        """Advances to the next segment that has a valid video file."""
        if not self._proj:
            return False
        segs = self._proj.get("segments") or []
        for idx in range(self._current_idx + 1, len(segs)):
            vp_str = str(segs[idx].get("video_path") or "")
            if vp_str and Path(vp_str).is_file():
                self.select_segment_index(idx, autoplay=autoplay)
                return True
        self.lbl_player_status.setText("✅ 已播完本片所有已生成片段。")
        self.lbl_player_status.setVisible(True)
        return False

    def _auto_advance_next_clip(self):
        if not self.chk_auto_next.isChecked():
            return
        self.advance_to_next_playable(autoplay=True)

    # ═══════════════════════════════════════════════════
    # Edit vs Rework vs Approved Mode & Color Tagging
    # ═══════════════════════════════════════════════════
    def _apply_mode_button_styles(self, active_mode: str):
        want_approved = (active_mode == "approved")
        want_edit = (active_mode == "edit")
        want_rework = (active_mode == "rework")
        if self.btn_mode_approved.isChecked() != want_approved:
            self.btn_mode_approved.setChecked(want_approved)
        if self.btn_mode_edit.isChecked() != want_edit:
            self.btn_mode_edit.setChecked(want_edit)
        if self.btn_mode_rework.isChecked() != want_rework:
            self.btn_mode_rework.setChecked(want_rework)
        if self._applied_mode_btn_state == active_mode:
            return
        self._applied_mode_btn_state = active_mode

        if want_approved:
            self.btn_mode_approved.setStyleSheet(
                "padding: 4px 7px; font-size: 11px; background-color: #16A34A; color: white; "
                "border: 2px solid #15803D; border-radius: 5px; font-weight: bold;"
            )
        else:
            self.btn_mode_approved.setStyleSheet(
                "padding: 4px 7px; font-size: 11px; background-color: #F0FDF4; color: #166534; "
                "border: 1px solid #86EFAC; border-radius: 5px; font-weight: bold;"
            )

        if active_mode == "edit":
            self.btn_mode_edit.setStyleSheet(
                "padding: 4px 7px; font-size: 11px; background-color: #0284C7; color: white; "
                "border: 2px solid #0369A1; border-radius: 5px; font-weight: bold;"
            )
        else:
            self.btn_mode_edit.setStyleSheet(
                "padding: 4px 7px; font-size: 11px; background-color: #F0F9FF; color: #075985; "
                "border: 1px solid #BAE6FD; border-radius: 5px; font-weight: bold;"
            )

        if active_mode == "rework":
            self.btn_mode_rework.setStyleSheet(
                "padding: 4px 7px; font-size: 11px; background-color: #E11D48; color: white; "
                "border: 2px solid #9F1239; border-radius: 5px; font-weight: bold;"
            )
        elif active_mode == "reworked":
            self.btn_mode_rework.setStyleSheet(
                "padding: 4px 7px; font-size: 11px; background-color: #FEF3C7; color: #92400E; "
                "border: 2px solid #D97706; border-radius: 5px; font-weight: bold;"
            )
        else:
            self.btn_mode_rework.setStyleSheet(
                "padding: 4px 7px; font-size: 11px; background-color: #FFF1F2; color: #9F1239; "
                "border: 1px solid #FECDD3; border-radius: 5px; font-weight: bold;"
            )

    def _apply_tag_color_styles(self, active_color: str):
        norm = str(active_color or "").strip().lower()
        for ckey, btn in self._tag_color_buttons.items():
            want = (ckey == norm)
            if btn.isChecked() != want:
                btn.setChecked(want)
        if self._applied_tag_color_state == norm:
            return
        self._applied_tag_color_state = norm
        for cinfo in SEGMENT_TAG_COLORS:
            ckey = cinfo["key"]
            btn = self._tag_color_buttons.get(ckey)
            if btn is None:
                continue
            if ckey == norm:
                btn.setText("✓")
                btn.setStyleSheet(
                    f"background-color: {cinfo['bg']}; color: {cinfo['fg']}; "
                    "border: 2px solid #0F172A; border-radius: 4px; font-size: 11px; font-weight: bold; padding: 0px;"
                )
            else:
                btn.setText("")
                btn.setStyleSheet(
                    f"background-color: {cinfo['bg']}; color: {cinfo['fg']}; "
                    f"border: 1px solid {cinfo['border']}; border-radius: 4px; padding: 0px;"
                )

    def _update_mode_hint(self, active_mode: str):
        if self._applied_mode_hint_state == active_mode:
            return
        self._applied_mode_hint_state = active_mode
        if active_mode == "rework":
            self.lbl_mode_hint.setText(
                "🔁【返修模式】片段不合格：请说明问题及修改方向（重生图/改提示词/重设运镜），AI 会把旧视频移入「返修/」夹以便重生成；返修完成前禁止进入剪辑。"
            )
            self.lbl_mode_hint.setStyleSheet(
                "font-size: 11px; color: #9F1239; background: #FFF1F2; border: 1px solid #FECDD3; padding: 5px 7px; border-radius: 4px;"
            )
        elif active_mode == "reworked":
            self.lbl_mode_hint.setText(
                "🔄【已返修 · 待复核】返修视频已重新下载回本地！下方保留了原返修意见供对照；验收合格请点「✅ 通过」，仍需修改请点「🔁 返修」，如需后期微调请点「✂️ 备注」。"
            )
            self.lbl_mode_hint.setStyleSheet(
                "font-size: 11px; color: #92400E; background: #FFFBEB; border: 1px solid #FCD34D; padding: 5px 7px; border-radius: 4px;"
            )
        elif active_mode == "edit":
            self.lbl_mode_hint.setText(
                "✂️【剪辑备注模式】片段合格：直接用文字描述剪辑时需处理的位置与要求（如裁剪多余动作、调速、降噪等），AI 会自动分析执行。"
            )
            self.lbl_mode_hint.setStyleSheet(
                "font-size: 11px; color: #075985; background: #F0F9FF; border: 1px solid #BAE6FD; padding: 5px 7px; border-radius: 4px;"
            )
        elif active_mode == "approved":
            self.lbl_mode_hint.setText(
                "✅【已审核通过】该片段已通过验收，导航格子已标绿。如需改标自定义颜色，可点击上方「🎨 标色」色块。"
            )
            self.lbl_mode_hint.setStyleSheet(
                "font-size: 11px; color: #166534; background: #F0FDF4; border: 1px solid #86EFAC; padding: 5px 7px; border-radius: 4px;"
            )
        else:
            self.lbl_mode_hint.setText(
                "💡 点「✅ 通过」标绿已审片段，或选「✂️ 备注」/「🔁 返修」/「🎨 标色」（也支持直接右键上方小方格快速标色）。"
            )
            self.lbl_mode_hint.setStyleSheet(
                "font-size: 11px; color: #475569; background: #F8FAFC; border: 1px solid #E2E8F0; padding: 5px 7px; border-radius: 4px;"
            )

    def _load_current_segment_note_ui(self):
        seg = self._current_seg()
        self._suppress_text_sync = True
        if not seg:
            self._apply_mode_button_styles("none")
            self._update_mode_hint("none")
            self._apply_tag_color_styles("")
            self.txt_seg_note.clear()
            self._suppress_text_sync = False
            return

        st = get_segment_note_state(self._notes_data, seg["name"])
        mode = st["note_mode"]
        ui_mode = "approved" if (mode == "none" and st.get("approved")) else mode
        text = st["rework_note"] if mode in ("rework", "reworked") else st["edit_note"]
        self._apply_mode_button_styles(ui_mode)
        self._update_mode_hint(ui_mode)
        self._apply_tag_color_styles(st.get("tag_color") or "")
        self.txt_seg_note.setPlainText(text)
        self._suppress_text_sync = False

    def _on_approved_button_clicked(self):
        self.pause_if_playing(lock_hover_for_edit=False)
        seg = self._current_seg()
        if not seg:
            self._apply_mode_button_styles("none")
            return
        st = get_segment_note_state(self._notes_data, seg["name"])
        next_approved = not bool(st.get("approved"))
        self.set_current_segment_approved(next_approved)
        if next_approved and self._view_mode == "segments" and self.chk_auto_advance.isChecked():
            self._advance_to_next_visible_card()

    def set_current_segment_approved(self, approved: bool = True):
        """Programmatic / UI helper to mark or unmark current segment as '✅ 通过'."""
        seg = self._current_seg()
        if not seg:
            return
        set_segment_approved(self._notes_data, seg["name"], bool(approved))
        self._load_current_segment_note_ui()
        self._persist_notes(emit_signal=True)
        self._refresh_segment_tiles_styles(only_indices=(self._current_idx,))
        self._refresh_quick_cards_state(only_indices=(self._current_idx,))
        self._refresh_filter_counts()
        self._refresh_review_progress_label()
        self._refresh_rework_gate_ui()

    def _on_tag_color_clicked(self, color_key: str):
        seg = self._current_seg()
        if not seg:
            self._apply_tag_color_styles("")
            return
        st = get_segment_note_state(self._notes_data, seg["name"])
        target = str(color_key or "").strip().lower()
        next_color = "" if (not target or st.get("tag_color") == target) else target
        self.set_current_segment_tag_color(next_color)

    def set_current_segment_tag_color(self, color_key: str = ""):
        """Programmatic / UI helper to set or clear custom tile color on current segment."""
        seg = self._current_seg()
        if not seg:
            return
        set_segment_tag_color(self._notes_data, seg["name"], color_key)
        self._apply_tag_color_styles(color_key)
        self._persist_notes(emit_signal=True)
        self._refresh_segment_tiles_styles(only_indices=(self._current_idx,))
        self._refresh_quick_cards_state(only_indices=(self._current_idx,))
        self._refresh_review_progress_label()

    def _active_ui_mode(self) -> str:
        if self.btn_mode_rework.isChecked():
            return "rework"
        if self.btn_mode_edit.isChecked():
            return "edit"
        return "none"

    def _on_mode_button_clicked(self, target_mode: str):
        self.pause_if_playing()
        seg = self._current_seg()
        if not seg:
            self._apply_mode_button_styles("none")
            return

        # Save text from whichever mode was previously active before switching
        prev_st = get_segment_note_state(self._notes_data, seg["name"])
        cur_txt = self.txt_seg_note.toPlainText()
        if prev_st["note_mode"] in ("rework", "reworked"):
            set_segment_note(self._notes_data, seg["name"], rework_note=cur_txt)
        else:
            set_segment_note(self._notes_data, seg["name"], edit_note=cur_txt)

        if target_mode == "rework":
            set_segment_note(self._notes_data, seg["name"], note_mode="rework")
        else:
            # Switching to Edit mode clears active rework flag on this segment
            next_mode = "edit" if cur_txt.strip() or prev_st["edit_note"].strip() else "edit"
            set_segment_note(self._notes_data, seg["name"], note_mode=next_mode)

        self._load_current_segment_note_ui()
        # Keep Edit/Rework button visibly highlighted and focus remark editor so user can type right away
        if target_mode == "edit":
            self._apply_mode_button_styles("edit")
            self._update_mode_hint("edit")
            self.txt_seg_note.setFocus()
        elif target_mode == "rework":
            self.txt_seg_note.setFocus()

        self._persist_notes(emit_signal=True)
        self._refresh_segment_tiles_styles(only_indices=(self._current_idx,))
        self._refresh_quick_cards_state(only_indices=(self._current_idx,))
        self._refresh_filter_counts()
        self._refresh_review_progress_label()
        self._refresh_rework_gate_ui()

    def _on_clear_current_segment_note(self):
        self.pause_if_playing(lock_hover_for_edit=False)
        seg = self._current_seg()
        if not seg:
            return
        set_segment_note(
            self._notes_data,
            seg["name"],
            note_mode="none",
            edit_note="",
            rework_note="",
            review_status="待审核",
            tag_color="",
        )
        self._load_current_segment_note_ui()
        self._persist_notes(emit_signal=True)
        self._refresh_segment_tiles_styles(only_indices=(self._current_idx,))
        self._refresh_quick_cards_state(only_indices=(self._current_idx,))
        self._refresh_filter_counts()
        self._refresh_review_progress_label()
        self._refresh_rework_gate_ui()

    def set_current_segment_remark(self, mode: str, text: str):
        """Programmatic helper for UI actions/tests to set current segment mode & remark text."""
        seg = self._current_seg()
        if not seg:
            return
        mode_norm = str(mode or "none").strip().lower()
        if mode_norm == "rework":
            set_segment_note(self._notes_data, seg["name"], note_mode="rework", rework_note=text)
        elif mode_norm == "edit":
            set_segment_note(self._notes_data, seg["name"], note_mode="edit", edit_note=text)
        else:
            set_segment_note(self._notes_data, seg["name"], note_mode="none", edit_note="", rework_note="")
        self._load_current_segment_note_ui()
        self._persist_notes(emit_signal=True)
        self._refresh_segment_tiles_styles(only_indices=(self._current_idx,))
        self._refresh_quick_cards_state(only_indices=(self._current_idx,))
        self._refresh_filter_counts()
        self._refresh_rework_gate_ui()

    def _on_seg_note_text_changed(self):
        if self._suppress_text_sync or not self._proj:
            return
        seg = self._current_seg()
        if not seg:
            return
        txt = self.txt_seg_note.toPlainText()
        prev_mode = get_segment_note_state(self._notes_data, seg["name"])["note_mode"]
        mode = self._active_ui_mode()
        if mode == "rework":
            next_mode = "rework"
            set_segment_note(self._notes_data, seg["name"], note_mode="rework", rework_note=txt)
        elif prev_mode == "reworked" and not self.btn_mode_edit.isChecked():
            next_mode = "reworked"
            set_segment_note(self._notes_data, seg["name"], note_mode="reworked", rework_note=txt)
        else:
            # Typing directly in text box with no mode selected defaults to Edit Note
            next_mode = "edit" if txt.strip() else ("edit" if self.btn_mode_edit.isChecked() else "none")
            set_segment_note(self._notes_data, seg["name"], note_mode=next_mode, edit_note=txt)
            if txt.strip():
                self._apply_mode_button_styles("edit")
                self._update_mode_hint("edit")

        if next_mode != prev_mode:
            self._refresh_segment_tiles_styles(only_indices=(self._current_idx,), update_tooltip=False)
            self._refresh_quick_cards_state(only_indices=(self._current_idx,))
            self._refresh_filter_counts()
            self._refresh_rework_gate_ui()
        self._note_dirty = True
        self._save_timer.start(2500)

    def _on_global_note_text_changed(self):
        if self._suppress_text_sync or not self._proj:
            return
        self._notes_data["global_note"] = self.txt_global_note.toPlainText()
        self._note_dirty = True
        self._save_timer.start(2500)

    def set_bgm_model_provider(self, provider):
        self._bgm_model_provider = provider

    def _resolve_bgm_model(self):
        if callable(self._bgm_model_provider):
            try:
                return self._bgm_model_provider()
            except Exception:
                return None
        return None

    def _apply_bgm_config_to_ui(self, raw_cfg: dict | None):
        cfg = normalize_bgm_config(raw_cfg)
        idx = self.combo_bgm_mode.findData(cfg["mode"])
        if idx >= 0:
            self.combo_bgm_mode.setCurrentIndex(idx)
        self.spin_bgm_vol.setValue(max(2, min(120, int(round(cfg["volume"] * 100)))))
        self.chk_bgm_ducking.setChecked(bool(cfg["ducking"]))

        mode = cfg["mode"]
        tracks = list(cfg.get("bgm_tracks") or [])
        if mode == "song_lead":
            if cfg.get("bgm_path"):
                title = cfg.get("bgm_title") or Path(cfg["bgm_path"]).name
                exists_ok = Path(cfg["bgm_path"]).is_file()
                s_dur = float(cfg.get("song_duration_s") or 0.0)
                dur_str = f" · {int(s_dur // 60)}:{int(s_dur % 60):02d}" if s_dur > 0 else ""
                if exists_ok:
                    self.lbl_bgm_selected.setText(f"🎤 主唱歌曲：{title}{dur_str}（合并自动压轨）")
                    self.lbl_bgm_selected.setStyleSheet("font-size: 11px; color: #065F46; font-weight: bold;")
                else:
                    self.lbl_bgm_selected.setText(f"⚠️ 主唱歌曲缺失：{title}")
                    self.lbl_bgm_selected.setStyleSheet("font-size: 11px; color: #B91C1C;")
                self.lbl_bgm_selected.setToolTip(
                    f"主唱歌曲：{cfg['bgm_path']}\n起唱：{cfg.get('song_start_s', 0.0)}s ｜ "
                    f"唱歌区间静音原声：{'是' if cfg.get('song_mute_original', True) else '否'}"
                )
            else:
                self.lbl_bgm_selected.setText("🎤 歌曲主唱模式：请点下方「🎤 选主唱歌曲」绑定音频")
                self.lbl_bgm_selected.setStyleSheet("font-size: 11px; color: #1D4ED8; font-weight: bold;")
                self.lbl_bgm_selected.setToolTip("")
        elif len(tracks) >= 2 and mode in ("library", "generate"):
            ready_cnt = sum(1 for t in tracks if t.get("bgm_path") and Path(t["bgm_path"]).is_file())
            short_parts = [
                str(t.get("emotion") or t.get("bgm_title") or t.get("act") or f"曲{i + 1}")
                for i, t in enumerate(tracks)
            ]
            short_str = " / ".join(short_parts)
            tip_lines = []
            for i, t in enumerate(tracks, start=1):
                act = t.get("act") or f"第{i}幕"
                emo = f" ({t['emotion']})" if t.get("emotion") else ""
                rng = f" [{t['segment_range']}]" if t.get("segment_range") else ""
                bp = str(t.get("bgm_path") or "").strip()
                title = t.get("bgm_title") or (Path(bp).name if bp else "待生成")
                if bp and Path(bp).is_file():
                    st_str = f"✅ {title} -> {bp}"
                elif bp:
                    st_str = f"⚠️ 文件缺失: {bp}"
                else:
                    st_str = f"⏳ 待生成 ({t.get('bgm_task_id') or '未排单'}) - {title}"
                tip_lines.append(f"{i}. {act}{emo}{rng}: {st_str}")
            if ready_cnt == len(tracks):
                self.lbl_bgm_selected.setText(f"✅ 多段配乐 ({ready_cnt}/{len(tracks)} 已就绪)：{short_str}")
                self.lbl_bgm_selected.setStyleSheet("font-size: 11px; color: #065F46; font-weight: bold;")
            else:
                self.lbl_bgm_selected.setText(f"🎼 多段配乐 ({ready_cnt}/{len(tracks)} 已就绪)：{short_str}")
                self.lbl_bgm_selected.setStyleSheet("font-size: 11px; color: #0F766E; font-weight: bold;")
            self.lbl_bgm_selected.setToolTip("\n".join(tip_lines))
        elif mode == "library" and cfg.get("bgm_path"):
            title = cfg.get("bgm_title") or Path(cfg["bgm_path"]).name
            exists_ok = Path(cfg["bgm_path"]).is_file()
            if exists_ok:
                self.lbl_bgm_selected.setText(f"✅ {title}")
                self.lbl_bgm_selected.setStyleSheet("font-size: 11px; color: #065F46; font-weight: bold;")
            else:
                self.lbl_bgm_selected.setText(f"⚠️ 文件不存在: {title}")
                self.lbl_bgm_selected.setStyleSheet("font-size: 11px; color: #B91C1C;")
            self.lbl_bgm_selected.setToolTip(cfg["bgm_path"])
        elif mode == "ai_auto_library":
            self.lbl_bgm_selected.setText("🤖 合并时 AI 自动从音乐库挑曲")
            self.lbl_bgm_selected.setStyleSheet("font-size: 11px; color: #1D4ED8;")
            self.lbl_bgm_selected.setToolTip("")
        elif mode == "generate":
            tid = cfg.get("bgm_task_id") or ""
            self.lbl_bgm_selected.setText(f"✨ 待在音乐库生成 ({tid})" if tid else "✨ 可点「AI写配乐词」排入生成队列")
            self.lbl_bgm_selected.setStyleSheet("font-size: 11px; color: #0F766E;")
            self.lbl_bgm_selected.setToolTip("")
        else:
            self.lbl_bgm_selected.setText("当前不加背景音乐")
            self.lbl_bgm_selected.setStyleSheet("font-size: 11px; color: #64748B;")
            self.lbl_bgm_selected.setToolTip("")

    def refresh_bgm_ui_from_disk(self):
        if not self._proj:
            return
        try:
            disk_notes = load_project_edit_notes(self._proj.get("dir") or ".", self._proj.get("name") or "")
        except Exception:
            return
        disk_bgm = normalize_bgm_config(disk_notes.get("bgm_config"))
        self._notes_data["bgm_config"] = disk_bgm
        self._bgm_dirty = False
        self._suppress_text_sync = True
        self._apply_bgm_config_to_ui(disk_bgm)
        self._suppress_text_sync = False

    def _on_bgm_controls_changed(self, *_args):
        if self._suppress_text_sync or not self._proj:
            return
        cfg = normalize_bgm_config(self._notes_data.get("bgm_config"))
        prev_mode = cfg.get("mode", "none")
        new_mode = str(self.combo_bgm_mode.currentData() or "none")
        cfg["mode"] = new_mode
        if new_mode == "song_lead" and prev_mode != "song_lead":
            if self.spin_bgm_vol.value() <= 35:
                cfg["volume"] = 1.0
            else:
                cfg["volume"] = round(self.spin_bgm_vol.value() / 100.0, 3)
            cfg["ducking"] = False
            cfg["fade_in_s"] = 0.15
            cfg["fade_out_s"] = 0.8
        else:
            cfg["volume"] = round(self.spin_bgm_vol.value() / 100.0, 3)
            cfg["ducking"] = bool(self.chk_bgm_ducking.isChecked())
        self._notes_data["bgm_config"] = cfg
        self._bgm_dirty = True
        self._suppress_text_sync = True
        self._apply_bgm_config_to_ui(cfg)
        self._suppress_text_sync = False
        self._persist_notes(emit_signal=True)

    def _on_pick_bgm_clicked(self):
        if not self._proj:
            QMessageBox.information(self, "提示", "请先选择一个故事项目。")
            return
        bgm_model = self._resolve_bgm_model()
        if bgm_model is None:
            QMessageBox.information(self, "提示", "音乐库尚未初始化，请点击右侧「🎵 音乐库」查看。")
            return
        from views.bgm_library_tab import BgmPickerDialog
        cur_cfg = normalize_bgm_config(self._notes_data.get("bgm_config"))
        dlg = BgmPickerDialog(bgm_model, current_path=cur_cfg.get("bgm_path", ""), parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.selected_track:
            return
        tr = dlg.selected_track
        cur_cfg["mode"] = "library"
        cur_cfg["bgm_path"] = str(tr["path"]).replace("\\", "/")
        cur_cfg["bgm_title"] = str(tr["title"])
        cur_cfg["bgm_tracks"] = []
        self._notes_data["bgm_config"] = cur_cfg
        self._bgm_dirty = True
        self._suppress_text_sync = True
        self._apply_bgm_config_to_ui(cur_cfg)
        self._suppress_text_sync = False
        self._persist_notes(emit_signal=True)

    def _on_pick_song_lead_clicked(self):
        if not self._proj:
            QMessageBox.information(self, "提示", "请先选择一个故事项目。")
            return
        from PyQt6.QtWidgets import QFileDialog
        cur_cfg = normalize_bgm_config(self._notes_data.get("bgm_config"))
        cur_p = str(cur_cfg.get("bgm_path") or "").strip()
        start_dir = os.path.dirname(cur_p) if (cur_p and os.path.isdir(os.path.dirname(cur_p))) else ""
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "选择唱歌剧情主唱歌曲音频",
            start_dir,
            "音频文件 (*.mp3 *.wav *.m4a *.flac *.ogg *.aac);;所有文件 (*)",
        )
        if not chosen:
            return
        dur_s = 0.0
        try:
            from services.ffmpeg_helper import FFmpegHelper
            info = FFmpegHelper.get_media_info(chosen)
            dur_s = round(max(0.0, float((info or {}).get("duration") or 0.0)), 3)
        except Exception:
            dur_s = 0.0
        cur_cfg["mode"] = "song_lead"
        cur_cfg["bgm_path"] = str(Path(chosen).resolve()).replace("\\", "/")
        cur_cfg["bgm_title"] = Path(chosen).stem
        cur_cfg["bgm_tracks"] = []
        cur_cfg["volume"] = 1.0
        cur_cfg["ducking"] = False
        cur_cfg["fade_in_s"] = 0.15
        cur_cfg["fade_out_s"] = 0.8
        cur_cfg["song_duration_s"] = dur_s
        cur_cfg["song_mute_original"] = True
        self._notes_data["bgm_config"] = cur_cfg
        self._bgm_dirty = True
        self._suppress_text_sync = True
        self._apply_bgm_config_to_ui(cur_cfg)
        self._suppress_text_sync = False
        self._persist_notes(emit_signal=True)

    def _on_ai_plan_bgm_clicked(self):
        if not self._proj:
            QMessageBox.information(self, "提示", "请先选择一个故事项目。")
            return
        self._flush_pending_save()
        self.aiActionRequested.emit("plan_story_bgm")

    def _on_batch_apply_bgm_clicked(self):
        if not self._proj:
            QMessageBox.information(self, "提示", "请先选择一个故事项目。")
            return
        self._flush_pending_save()
        cfg = normalize_bgm_config(self._notes_data.get("bgm_config"))
        if cfg["mode"] == "song_lead":
            QMessageBox.information(
                self,
                "提示",
                "「🎤 歌曲主唱音轨」绑定的是单片专属主唱歌曲，不支持批量应用到其他项目。",
            )
            return
        if cfg["mode"] == "library" and not cfg.get("bgm_path"):
            QMessageBox.information(
                self,
                "提示",
                "当前为「选用本地音乐库」模式，请先点「📚 选曲」选择一首音乐，或切换为「🤖 AI从音乐库自动匹配」后再批量应用。",
            )
            return
        self.batchApplyBgmRequested.emit(cfg)

    def _flush_pending_save(self):
        was_active = self._save_timer.isActive()
        if was_active:
            self._save_timer.stop()
        if not self._proj:
            self._note_dirty = False
            return
        if not self._note_dirty and not was_active:
            return
        seg = self._current_seg()
        if seg and not self._suppress_text_sync:
            txt = self.txt_seg_note.toPlainText()
            mode = self._active_ui_mode()
            if mode == "rework":
                set_segment_note(self._notes_data, seg["name"], note_mode="rework", rework_note=txt)
            elif mode == "edit" or txt.strip():
                set_segment_note(
                    self._notes_data,
                    seg["name"],
                    note_mode="edit" if txt.strip() else "none",
                    edit_note=txt,
                )
        self._notes_data["global_note"] = self.txt_global_note.toPlainText()
        self._persist_notes(emit_signal=True)
        if self._current_idx >= 0:
            self._refresh_segment_tiles_styles(only_indices=(self._current_idx,), update_tooltip=True)
            self._refresh_quick_cards_state(only_indices=(self._current_idx,))

    def _persist_notes(self, *, emit_signal: bool = True):
        if not self._proj:
            return
        self.aboutToSaveNotes.emit()
        # Preserve latest final_review saved by the Final Review panel in Tab 1
        try:
            disk_notes = load_project_edit_notes(self._proj["dir"], self._proj.get("name") or "")
            disk_fr = disk_notes.get("final_review") if isinstance(disk_notes, dict) else None
            mem_fr = self._notes_data.get("final_review") if isinstance(self._notes_data, dict) else None
            if isinstance(disk_fr, dict):
                disk_ts = str(disk_fr.get("updated_at") or "")
                mem_ts = str(mem_fr.get("updated_at") or "") if isinstance(mem_fr, dict) else ""
                if disk_ts >= mem_ts:
                    self._notes_data["final_review"] = disk_fr
            if not self._bgm_dirty and isinstance(disk_notes, dict) and isinstance(disk_notes.get("bgm_config"), dict):
                self._notes_data["bgm_config"] = normalize_bgm_config(disk_notes["bgm_config"])
        except Exception:
            pass
        save_project_edit_notes(self._proj["dir"], self._notes_data)
        self._note_dirty = False
        self._bgm_dirty = False
        if emit_signal:
            self.notesChanged.emit()

    def notify_external_segment_reworked(self, proj_dir: str, seg_name: str, *, video_only: bool = False):
        """Synchronizes in-memory state and invalidates cached review signature after a segment video is downloaded."""
        pdir_norm = str(proj_dir or "").replace("\\", "/").rstrip("/").lower()
        if not pdir_norm or not self._proj:
            return
        cur_norm = str(self._proj.get("dir") or "").replace("\\", "/").rstrip("/").lower()
        if cur_norm != pdir_norm:
            return
        self._loaded_project_sig = None
        if video_only or not seg_name or not isinstance(self._notes_data, dict):
            return
        if not mark_segment_reworked(self._notes_data, seg_name):
            return
        segs = self._proj.get("segments") or []
        hit_idx = next((i for i, s in enumerate(segs) if str(s.get("name") or "") == seg_name), -1)
        if hit_idx >= 0:
            self._refresh_segment_tiles_styles(only_indices=(hit_idx,), update_tooltip=True)
            self._refresh_quick_cards_state(only_indices=(hit_idx,))
            if hit_idx == self._current_idx:
                self._load_current_segment_note_ui()
        self._refresh_filter_counts()
        self._refresh_review_progress_label()
        self._refresh_rework_gate_ui()

    def _refresh_rework_gate_ui(self):
        if not self._proj:
            sig = ("empty",)
            if self._last_rework_gate_sig == sig:
                return
            self._last_rework_gate_sig = sig
            self.lbl_rework_gate.setVisible(False)
            self.btn_copy_brief.setText("📋 复制指令")
            self.btn_copy_brief.setStyleSheet(
                "padding: 4px 9px; background-color: #0D9488; color: white; border-radius: 5px; font-weight: bold; font-size: 11px;"
            )
            return

        summary = get_project_review_summary(self._proj, self._notes_data)
        rw_indices = tuple(r["index"] for r in summary["rework_segments"])
        rw_done_indices = tuple(r["index"] for r in (summary.get("reworked_segments") or []))
        sig = (bool(summary["has_rework"]), rw_indices, rw_done_indices)
        if self._last_rework_gate_sig == sig:
            return
        self._last_rework_gate_sig = sig

        if summary["has_rework"]:
            rework_nums = ", ".join(f"#{i:02d}" for i in rw_indices)
            done_tail = f"（另有 {len(rw_done_indices)} 个已返修待复核）" if rw_done_indices else ""
            self.lbl_rework_gate.setStyleSheet(
                "background-color: #FFF1F2; color: #9F1239; border: 1px solid #FDA4AF; "
                "border-radius: 5px; padding: 5px 8px; font-size: 11px; font-weight: bold;"
            )
            self.lbl_rework_gate.setText(
                f"⛔ 当前有 {len(rw_indices)} 个片段待返修（{rework_nums}）{done_tail}，"
                "暂禁进入后期剪辑！导出/复制将生成「🔁 返修指令」，提示 AI 移入「返修/」夹并重制素材。"
            )
            self.lbl_rework_gate.setVisible(True)
            self.btn_copy_brief.setText("📋 复制返修指令")
            self.btn_copy_brief.setStyleSheet(
                "padding: 4px 9px; background-color: #E11D48; color: white; border-radius: 5px; font-weight: bold; font-size: 11px;"
            )
            if hasattr(self, "btn_ai_rework_video"):
                self.btn_ai_rework_video.setText(f"🤖 AI执行视频返修 ({len(rw_indices)}段)")
                self.btn_ai_rework_video.setStyleSheet(
                    "padding: 4px 9px; background-color: #DC2626; color: white; border-radius: 5px; font-weight: bold; font-size: 11px;"
                )
        else:
            if rw_done_indices:
                done_nums = ", ".join(f"#{i:02d}" for i in rw_done_indices)
                self.lbl_rework_gate.setStyleSheet(
                    "background-color: #FFFBEB; color: #92400E; border: 1px solid #FCD34D; "
                    "border-radius: 5px; padding: 5px 8px; font-size: 11px; font-weight: bold;"
                )
                self.lbl_rework_gate.setText(
                    f"🔄 已有 {len(rw_done_indices)} 个片段重新下载并标为「已返修」（{done_nums}），"
                    "可对照原返修意见复核后点「✅ 通过」；若无需再改，可直接进入后期剪辑。"
                )
                self.lbl_rework_gate.setVisible(True)
            else:
                self.lbl_rework_gate.setVisible(False)
            self.btn_copy_brief.setText("📋 复制剪辑指令")
            self.btn_copy_brief.setStyleSheet(
                "padding: 4px 9px; background-color: #0D9488; color: white; border-radius: 5px; font-weight: bold; font-size: 11px;"
            )
            if hasattr(self, "btn_ai_rework_video"):
                self.btn_ai_rework_video.setText("🤖 AI执行视频返修")
                self.btn_ai_rework_video.setStyleSheet(
                    "padding: 4px 9px; background-color: #EA580C; color: white; border-radius: 5px; font-weight: bold; font-size: 11px;"
                )

    def on_trigger_ai_rework(self):
        if not self._proj:
            QMessageBox.information(self, "提示", "请先选择一个故事项目。")
            return
        self._flush_pending_save()
        self.aiActionRequested.emit("rework_story_videos")

    def on_trigger_ai_edit_merge(self):
        if not self._proj:
            QMessageBox.information(self, "提示", "请先选择一个故事项目。")
            return
        self._flush_pending_save()
        summary = get_project_review_summary(self._proj, self._notes_data)
        if summary.get("has_rework"):
            ans = QMessageBox.question(
                self,
                "存在待返修片段",
                f"当前项目仍有 {len(summary['rework_segments'])} 个片段标记为「🔁 返修」。\n"
                "建议先点「🤖 AI执行视频返修」处理坏片；确定要直接进入 AI 极速精剪合拼吗？",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        self.aiActionRequested.emit("edit_and_merge_video")
        self.lbl_export_status.setText("🤖 已提交「步骤 8 · AI极速精剪合拼」至 Antigravity 队列")
        self.lbl_export_status.setVisible(True)

    def _generate_and_save_brief(self) -> tuple[Path, str] | tuple[None, None]:
        if not self._proj:
            QMessageBox.information(self, "提示", "请先选择一个故事项目。")
            return None, None
        self._flush_pending_save()
        global_rules = None
        try:
            from models.story_edit_rules import load_global_edit_rules
            parent_tab = self.parent()
            data_dir = None
            if parent_tab is not None and hasattr(parent_tab, "_rules_data_dir"):
                data_dir = parent_tab._rules_data_dir()
            global_rules = load_global_edit_rules(data_dir, include_meta=True)
        except Exception:
            global_rules = None
        out_path, md = export_ai_edit_brief(
            self._proj,
            self._proj["dir"],
            self._notes_data,
            global_edit_rules=global_rules,
        )
        return out_path, md

    def on_export_ai_brief(self) -> tuple[Path | None, str | None]:
        out_path, md = self._generate_and_save_brief()
        if out_path is None:
            return None, None
        self.lbl_export_status.setText(f"✅ 已导出：{out_path}")
        self.lbl_export_status.setVisible(True)
        return out_path, md

    def set_batch_projects_provider(self, provider):
        """Injects a callable returning (story_root_dir, projects_list, scope_label) for batch brief export."""
        self._batch_projects_provider = provider

    def on_copy_batch_ai_brief(self, _checked: bool = False, *, silent: bool = False) -> tuple[Path | None, str | None]:
        """一键去重整合并复制所有勾选故事任务（无勾选时自动汇总全部任务）的返修/剪辑指令。"""
        self._flush_pending_save()
        story_root = ""
        projects: list[dict] = []
        scope_label = ""
        if callable(self._batch_projects_provider):
            try:
                story_root, projects, scope_label = self._batch_projects_provider()
            except Exception:
                story_root, projects, scope_label = "", [], ""
        if not projects and self._proj:
            projects = [self._proj]
            story_root = str(Path(self._proj["dir"]).parent)
            scope_label = f"当前任务 ({self._proj.get('name', '')})"
        if not projects:
            if not silent:
                QMessageBox.information(self, "提示", "请先选择或勾选至少一个故事项目。")
            return None, None
        if not story_root:
            story_root = str(Path(projects[0]["dir"]).parent)

        cur_dir_key = ""
        if self._proj and self._proj.get("dir"):
            try:
                cur_dir_key = str(Path(self._proj["dir"]).resolve()).lower()
            except OSError:
                cur_dir_key = str(self._proj["dir"]).lower()

        pairs: list[tuple[dict, dict | None]] = []
        rw_proj_cnt = 0
        rw_seg_cnt = 0
        ed_proj_cnt = 0
        for p in projects:
            pdir = str(p.get("dir") or "")
            try:
                pkey = str(Path(pdir).resolve()).lower() if pdir else ""
            except OSError:
                pkey = pdir.lower()
            notes_obj = self._notes_data if (cur_dir_key and pkey == cur_dir_key) else load_project_edit_notes(pdir, p.get("name") or "")
            s = get_project_review_summary(p, notes_obj)
            if s["has_rework"]:
                rw_proj_cnt += 1
                rw_seg_cnt += len(s["rework_segments"])
            elif s["edit_segments"] or s["global_note"]:
                ed_proj_cnt += 1
            pairs.append((p, notes_obj))

        self.aboutToSaveNotes.emit()
        out_path, md = export_batch_ai_edit_brief(story_root, pairs, scope_label=scope_label)
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(md)
        summary_parts = []
        if rw_proj_cnt:
            summary_parts.append(f"{rw_proj_cnt} 任务共 {rw_seg_cnt} 段返修")
        if ed_proj_cnt:
            summary_parts.append(f"{ed_proj_cnt} 任务剪辑备注")
        detail = " · ".join(summary_parts) if summary_parts else "当前暂无返修/备注"
        self.lbl_export_status.setText(f"✅ 已去重整合复制（{scope_label}：{detail}）→ {out_path.name}")
        self.lbl_export_status.setVisible(True)
        return out_path, md

    def on_copy_ai_brief(self) -> tuple[Path | None, str | None]:
        out_path, md = self._generate_and_save_brief()
        if out_path is None:
            return None, None
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(md)
        summary = get_project_review_summary(self._proj, self._notes_data)
        kind_lbl = "🔁 返修指令（禁止剪辑）" if summary["has_rework"] else "✂️ 剪辑合成指令"
        self.lbl_export_status.setText(f"✅ 已写入并复制「{kind_lbl}」到剪贴板：{out_path.name}")
        self.lbl_export_status.setVisible(True)
        return out_path, md

    # ═══════════════════════════════════════════════════
    # QMediaPlayer Playback Controls & First-Frame Preview
    # ═══════════════════════════════════════════════════
    def _update_first_frame_display(self):
        pix = self._cur_first_frame_pixmap
        if pix is None or pix.isNull():
            self.lbl_first_frame.clear()
            return
        sz = self.player_frame.size()
        target_sz = sz if (sz.width() > 60 and sz.height() > 60) else QSize(480, 360)
        scaled = pix.scaled(target_sz, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self.lbl_first_frame.setPixmap(scaled)

    def _show_player_surface(self, mode: str):
        if self._video_widget is not None:
            self._video_widget.setVisible(mode == "video")
        self.lbl_first_frame.setVisible(mode == "first_frame")
        self.lbl_player_placeholder.setVisible(mode == "placeholder")

    def _fallback_ref_image_pixmap(self) -> QPixmap | None:
        seg = self._current_seg()
        if seg:
            for img in seg.get("images") or []:
                try:
                    ip = Path(str(img))
                    if ip.is_file():
                        p2 = QPixmap(str(ip))
                        if not p2.isNull():
                            return p2
                except Exception:
                    pass
        return None

    def _fallback_first_frame_pixmap(self, video_path: Path | None) -> QPixmap | None:
        pix = _extract_video_first_frame(video_path)
        if pix is not None and not pix.isNull():
            return pix
        return self._fallback_ref_image_pixmap()

    def _on_first_frame_worker_done(self, gen: int, key, qimg):
        pix = None
        if qimg is not None and not qimg.isNull():
            pix = QPixmap.fromImage(qimg)
            if not pix.isNull():
                _store_cached_video_first_frame(key, pix)
            else:
                pix = None
        if pix is not None and 0 <= self._current_idx < len(self._cards):
            try:
                cur_card = self._cards[self._current_idx]
                cur_vp = str((cur_card.seg or {}).get("video_path") or "")
                if key is not None and cur_vp and os.path.normcase(str(Path(cur_vp).resolve())) == os.path.normcase(str(key[0])):
                    cur_card.set_thumbnail(pix, _VIDEO_META_CACHE.get(key))
            except Exception:
                pass
        if gen != self._frame_load_gen or self._has_video_started:
            return
        if pix is None:
            pix = self._fallback_ref_image_pixmap()
        self._cur_first_frame_pixmap = pix
        self._update_first_frame_display()
        if pix is not None:
            self._show_player_surface("first_frame")
        elif self._player is None:
            self._show_player_surface("placeholder")
        else:
            self._show_player_surface("video")

    def _cleanup_finished_frame_workers(self):
        alive = []
        for w in self._frame_workers:
            if w.isRunning():
                alive.append(w)
            else:
                w.deleteLater()
        self._frame_workers = alive

    def _wait_frame_workers(self, timeout_ms: int = 800):
        for w in list(self._frame_workers):
            if w.isRunning():
                try:
                    w.wait(timeout_ms)
                except Exception:
                    pass
            try:
                w.deleteLater()
            except Exception:
                pass
        self._frame_workers = []

    def _load_video_file(self, video_path: Path | None, *, autoplay: bool = False):
        self._frame_load_gen += 1
        gen = self._frame_load_gen
        self._duration_s = 0.0
        self._position_s = 0.0
        self._has_video_started = False
        self._last_clock_text = "00:00.0 / 00:00.0"
        self._last_slider_val = 0
        self.slider_seek.setValue(0)
        self.lbl_clock.setText(self._last_clock_text)
        self.lbl_player_status.setVisible(False)

        if video_path is None or not video_path.is_file():
            self._cur_first_frame_pixmap = None
            self.lbl_first_frame.clear()
            if self._player is not None:
                self._player.stop()
                self._player.setSource(QUrl())
            if getattr(self, "_video_widget", None) is not None and hasattr(self._video_widget, "clear_frame"):
                self._video_widget.clear_frame()
            self.lbl_player_placeholder.setText("⏳ 当前分镜视频尚未生成（点击左下角可标记返修或等待生成）")
            self._show_player_surface("placeholder")
            self.btn_play.setText("▶ 播放")
            return

        # 优先零阻塞命中 LRU 首帧缓存；自动播放模式绝不阻塞解码首帧
        cached_pix = _get_cached_video_first_frame(video_path)
        self._cur_first_frame_pixmap = cached_pix
        if cached_pix is not None:
            self._update_first_frame_display()
        else:
            self.lbl_first_frame.clear()

        if self._player is None and (autoplay or self._view_mode == "merged"):
            self._ensure_main_player()

        if self._player is None:
            if cached_pix is not None:
                self._show_player_surface("first_frame")
            else:
                self._start_async_first_frame(gen, video_path)
            return

        # In Quick-Review segments mode while idle, avoid opening QMediaPlayer file handle (hover player owns playback)
        self._player.stop()
        if autoplay or self._view_mode == "merged":
            self._player.setSource(QUrl.fromLocalFile(str(video_path.resolve())))
            self._on_rate_changed()
        else:
            self._player.setSource(QUrl())
        if autoplay:
            self._has_video_started = True
            self._show_player_surface("video")
            self._player.play()
        elif cached_pix is not None:
            self._show_player_surface("first_frame")
        else:
            # 后台线程解码首帧（共享磁盘缓存 -> OpenCV -> FFmpeg），不卡顿切换动作
            self._show_player_surface("first_frame")
            self._start_async_first_frame(gen, video_path)

    def _start_async_first_frame(self, gen: int, video_path: Path):
        self._cleanup_finished_frame_workers()
        worker = _FirstFrameWorker(gen, video_path, parent=self)
        worker.frame_ready.connect(self._on_first_frame_worker_done)
        worker.finished.connect(self._cleanup_finished_frame_workers)
        self._frame_workers.append(worker)
        worker.start()

    def release_media(self, *, wait_workers: bool = True):
        """Stops and detaches both main & hover QMediaPlayers so Windows releases file locks cleanly."""
        self.stop_all_video_previews()
        self._hover_edit_locked = False
        self._hover_edit_locked_idx = -1
        self._thumb_gen += 1
        try:
            self._thumb_pool.clear()
            if wait_workers:
                self._thumb_pool.waitForDone(800)
        except Exception:
            pass
        self._frame_load_gen += 1
        if wait_workers:
            self._wait_frame_workers(timeout_ms=800)
        self._has_video_started = False
        self._cur_first_frame_pixmap = None
        self.lbl_first_frame.clear()
        if self._player is not None:
            try:
                self._player.stop()
                self._player.setSource(QUrl())
            except Exception:
                pass
        if getattr(self, "_video_widget", None) is not None and hasattr(self._video_widget, "clear_frame"):
            try:
                self._video_widget.clear_frame()
            except RuntimeError:
                pass
        self._show_player_surface("placeholder")
        self.btn_play.setText("▶ 播放")

    def cleanup(self):
        self._flush_pending_save()
        self._cancel_card_build()
        self.release_media()

    def toggle_play_pause(self):
        self._ensure_main_player()
        if self._player is None or QMediaPlayer is None:
            return
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            if self._player.source().isEmpty():
                if self._view_mode == "merged":
                    vp_str, _ = self._resolve_merged_playable_path()
                    if vp_str:
                        self._load_video_file(Path(vp_str), autoplay=True)
                        return
                else:
                    seg = self._current_seg()
                    if seg and seg.get("video_path"):
                        self._load_video_file(Path(seg["video_path"]), autoplay=True)
                        return
            self._has_video_started = True
            self._show_player_surface("video")
            self._player.play()

    def replay_current(self):
        self._ensure_main_player()
        if self._player is None:
            return
        self._has_video_started = True
        self._show_player_surface("video")
        self._player.setPosition(0)
        self._player.play()

    def _on_duration_changed(self, dur_ms: int):
        self._duration_s = max(0.0, dur_ms / 1000.0)
        clock_txt = f"{_fmt_clock(self._position_s)} / {_fmt_clock(self._duration_s)}"
        if clock_txt != self._last_clock_text:
            self._last_clock_text = clock_txt
            self.lbl_clock.setText(clock_txt)

    def _on_position_changed(self, pos_ms: int):
        self._position_s = max(0.0, pos_ms / 1000.0)
        clock_txt = f"{_fmt_clock(self._position_s)} / {_fmt_clock(self._duration_s)}"
        if clock_txt != self._last_clock_text:
            self._last_clock_text = clock_txt
            self.lbl_clock.setText(clock_txt)
        if not self._seeking_slider and self._duration_s > 0.01:
            val = max(0, min(1000, int(round((self._position_s / self._duration_s) * 1000.0))))
            if val != self._last_slider_val:
                self._last_slider_val = val
                self.slider_seek.blockSignals(True)
                self.slider_seek.setValue(val)
                self.slider_seek.blockSignals(False)

    def _on_playback_state_changed(self, state):
        if QMediaPlayer is not None and state == QMediaPlayer.PlaybackState.PlayingState:
            self._has_video_started = True
            self._show_player_surface("video")
            self.btn_play.setText("⏸ 暂停")
        else:
            if (
                QMediaPlayer is not None
                and state == QMediaPlayer.PlaybackState.StoppedState
                and self._cur_first_frame_pixmap is not None
            ):
                self._show_player_surface("first_frame")
            self.btn_play.setText("▶ 播放")

    def _on_media_status_changed(self, status):
        if QMediaPlayer is None:
            return
        if self._view_mode == "segments" and status == QMediaPlayer.MediaStatus.EndOfMedia and self.chk_auto_next.isChecked():
            QTimer.singleShot(150, self._auto_advance_next_clip)

    def _on_seek_pressed(self):
        self._seeking_slider = True

    def _on_seek_released(self):
        self._seeking_slider = False
        self._on_seek_moved(self.slider_seek.value())

    def _on_seek_moved(self, val: int):
        if self._player is not None and self._duration_s > 0.01:
            self._has_video_started = True
            self._show_player_surface("video")
            sec = (val / 1000.0) * self._duration_s
            self._player.setPosition(int(sec * 1000))

    def _on_rate_changed(self):
        if self._player is not None:
            rate = self.combo_rate.currentData() or 1.0
            self._player.setPlaybackRate(float(rate))

    def _on_volume_changed(self, val: int):
        if self._audio is not None:
            self._audio.setVolume(max(0.0, min(1.0, val / 100.0)))
        if self._hover_audio is not None:
            self._hover_audio.setVolume(max(0.0, min(1.0, val / 100.0)))

    # ═══════════════════════════════════════════════════
    # Quick-Review Cards, Filtering & Dual-Zone Hover Player
    # ═══════════════════════════════════════════════════
    def _current_card_video_size(self) -> tuple[int, int]:
        label = self.cmb_card_size.currentText() if hasattr(self, "cmb_card_size") else "中图"
        return STORY_CARD_SIZE_PRESETS.get(label, STORY_CARD_SIZE_PRESETS["中图"])

    def _clear_quick_cards(self):
        self.stop_all_video_previews()
        self._thumb_gen += 1
        self._thumb_scheduled.clear()
        try:
            self._thumb_pool.clear()
        except Exception:
            pass
        self.quick_rows_layout.setEnabled(False)
        try:
            for card in self._cards:
                try:
                    self.quick_rows_layout.removeWidget(card)
                    card.deleteLater()
                except RuntimeError:
                    pass
            self._cards = []
        finally:
            self.quick_rows_layout.setEnabled(True)

    def _load_seg_ref_pixmap(self, seg: dict) -> QPixmap | None:
        for img in (seg or {}).get("images") or []:
            try:
                ip = Path(str(img))
                if ip.is_file():
                    p = QPixmap(str(ip))
                    if not p.isNull():
                        return p
            except Exception:
                pass
        return None

    def _create_quick_card(self, i: int, seg: dict, vid_size: tuple[int, int]) -> _StoryReviewCard:
        vp_str = str(seg.get("video_path") or "")
        vp = Path(vp_str) if vp_str else None
        has_vid = self._tile_has_vid_cache[i] if i < len(self._tile_has_vid_cache) else bool(vp and vp.is_file())
        segs = (self._proj or {}).get("segments") or []
        _tile_labels, card_badges = self._compute_segment_display_badges(segs)
        badge = card_badges[i] if i < len(card_badges) else f"#{i + 1:02d}"
        card = _StoryReviewCard(i, seg, has_video=has_vid, video_size=vid_size, display_badge=badge, parent=self.quick_container)
        card.clicked.connect(lambda idx=i: self.select_segment_index(idx, autoplay=False))
        card.double_clicked.connect(self._on_card_open_preview_dialog)
        card.video_clicked.connect(self._on_card_video_clicked)
        card.pointer_activity.connect(self._on_card_pointer_activity)
        card.quick_approve.connect(self._on_card_quick_approve)
        card.quick_edit.connect(self._on_card_quick_edit)
        card.quick_rework.connect(self._on_card_quick_rework)
        card.quick_insert.connect(self._on_insert_segment_requested)
        card.quick_color_menu.connect(self._on_tile_context_menu)
        card.open_external.connect(self._on_card_open_external)

        seg_name = seg.get("name") or f"segment_{i + 1}"
        st = get_segment_note_state(self._notes_data, seg_name)
        card.refresh_note_state(st, has_video=has_vid)
        return card

    def _enqueue_card_thumbnails(self, cur_gen: int, priority_idx: int = 0, *, viewport_only: bool = False):
        segs = (self._proj or {}).get("segments") or []
        if not segs or not self._cards:
            return
        vp_widget = self.quick_scroll_area.viewport() if hasattr(self, "quick_scroll_area") else None
        vp_h = vp_widget.height() if vp_widget is not None and vp_widget.height() > 0 else 720
        sb = self.quick_scroll_area.verticalScrollBar() if hasattr(self, "quick_scroll_area") else None
        y_top = sb.value() if sb is not None else 0
        y_min = y_top - 450
        y_max = y_top + max(600, vp_h) + 1400

        order = list(range(min(len(segs), len(self._cards))))
        if 0 <= priority_idx < len(order):
            order.sort(key=lambda idx: abs(idx - priority_idx))

        scheduled = 0
        for rank, i in enumerate(order):
            if i in self._thumb_scheduled:
                continue
            card = self._cards[i]
            try:
                if card.isHidden():
                    continue
                g = card.geometry()
            except RuntimeError:
                continue
            if viewport_only:
                if g.height() > 0 and (g.bottom() < y_min or g.top() > y_max):
                    continue
            else:
                in_window = (g.height() == 0 and rank < 10) or (g.bottom() >= y_min and g.top() <= y_max) or (rank < 8)
                if not in_window:
                    continue

            seg = segs[i]
            vp_str = str(seg.get("video_path") or "")
            vp = Path(vp_str) if vp_str else None
            prio = 2 if rank < 4 else (1 if rank < 10 else 0)
            self._thumb_scheduled.add(i)
            if card.has_video and vp is not None:
                ckey = _first_frame_cache_key(vp)
                cached_pix = _FIRST_FRAME_CACHE.get(ckey) if ckey is not None else None
                if cached_pix is not None and not cached_pix.isNull():
                    _FIRST_FRAME_CACHE.move_to_end(ckey)
                    card.set_thumbnail(cached_pix, _VIDEO_META_CACHE.get(ckey))
                    if i == self._current_idx and self._cur_first_frame_pixmap is None and not self._has_video_started:
                        self._cur_first_frame_pixmap = cached_pix
                        self._update_first_frame_display()
                        self._show_player_surface("first_frame")
                else:
                    self._thumb_pool.start(_CardThumbRunnable(cur_gen, i, vp, self._thumb_signals), priority=prio)
                    scheduled += 1
            else:
                imgs = seg.get("images") or []
                if imgs:
                    self._thumb_pool.start(_RefImageThumbRunnable(cur_gen, i, imgs, self._thumb_signals), priority=prio)
                    scheduled += 1
            if viewport_only and scheduled >= 10:
                break

    def _rebuild_quick_cards(self):
        self._cancel_card_build()
        self._clear_quick_cards()
        segs = (self._proj or {}).get("segments") or []
        vid_size = self._current_card_video_size()
        self._thumb_gen += 1
        cur_gen = self._thumb_gen

        self.quick_container.setUpdatesEnabled(False)
        try:
            insert_pos = 1  # after lbl_quick_empty, before trailing stretch
            for i, seg in enumerate(segs):
                card = self._create_quick_card(i, seg, vid_size)
                self.quick_rows_layout.insertWidget(insert_pos, card)
                insert_pos += 1
                self._cards.append(card)
            self._apply_card_filter()
        finally:
            self.quick_container.setUpdatesEnabled(True)
        self._enqueue_card_thumbnails(cur_gen, priority_idx=max(0, self._current_idx))

    def _start_async_card_build(self, initial_idx: int = 0):
        self._cancel_card_build()
        self._clear_quick_cards()
        segs = list((self._proj or {}).get("segments") or [])
        self._card_build_gen += 1
        gen = self._card_build_gen
        self._card_build_active = True
        self._card_build_segs = segs
        self._card_build_cursor = 0
        self._card_build_initial_idx = max(0, min(len(segs) - 1, int(initial_idx or 0))) if segs else 0
        total = len(segs)
        self.loading_overlay.start_loading(
            f"正在载入审片素材 ({total} 段)...",
            "请稍候，正在准备分镜卡片与首帧封面...",
        )
        self.quick_rows_layout.setEnabled(False)
        self.quick_center_stack.setCurrentWidget(self.loading_overlay)
        QTimer.singleShot(20, lambda g=gen: self._process_card_build_chunk(g))

    def _process_card_build_chunk(self, gen: int):
        if gen != self._card_build_gen or not self._card_build_active:
            return
        segs = self._card_build_segs
        total = len(segs)
        vid_size = self._current_card_video_size()
        chunk_size = 6
        start = self._card_build_cursor
        end = min(total, start + chunk_size)

        for i in range(start, end):
            card = self._create_quick_card(i, segs[i], vid_size)
            self.quick_rows_layout.insertWidget(1 + len(self._cards), card)
            self._cards.append(card)

        self._card_build_cursor = end
        self.loading_overlay.set_progress(end, total, f"正在载入分镜卡片 ({end}/{total})...")
        if end < total:
            QTimer.singleShot(0, lambda g=gen: self._process_card_build_chunk(g))
            return

        # Done creating cards -> reveal list atomically in one frame and stream thumbnails in background
        self._card_build_active = False
        self._card_build_segs = []
        self.setUpdatesEnabled(False)
        try:
            self._apply_card_filter()
            self.quick_rows_layout.setEnabled(True)
            self.quick_rows_layout.activate()
            self.loading_overlay.stop_loading()
            self.quick_center_stack.setCurrentWidget(self.quick_scroll_area)
            if total > 0:
                target_idx = self._current_idx if 0 <= self._current_idx < total else self._card_build_initial_idx
                if target_idx != self._current_idx:
                    self.select_segment_index(target_idx, autoplay=False, scroll_to_card=True)
                elif 0 <= target_idx < len(self._cards):
                    card0 = self._cards[target_idx]
                    card0.set_selected(True)
                    if card0.isVisible():
                        try:
                            self.quick_scroll_area.ensureWidgetVisible(card0, 0, 24)
                        except RuntimeError:
                            pass
        finally:
            self.setUpdatesEnabled(True)
        if total > 0:
            self._thumb_gen += 1
            self._thumb_scheduled.clear()
            self._enqueue_card_thumbnails(self._thumb_gen, priority_idx=self._card_build_initial_idx)

    def _on_card_thumb_ready(self, gen: int, seg_idx: int, key, qimg, meta):
        is_ref = bool(isinstance(meta, dict) and meta.get("is_ref"))
        pix = None
        if not is_ref and key is not None and isinstance(meta, dict) and meta:
            _VIDEO_META_CACHE[key] = dict(meta)
            _VIDEO_META_CACHE.move_to_end(key)
            while len(_VIDEO_META_CACHE) > _FIRST_FRAME_CACHE_MAX:
                _VIDEO_META_CACHE.popitem(last=False)
        if qimg is not None and not qimg.isNull():
            pix = QPixmap.fromImage(qimg)
            if not pix.isNull():
                if not is_ref:
                    _store_cached_video_first_frame(key, pix)
            else:
                pix = None
        if gen != self._thumb_gen or not (0 <= seg_idx < len(self._cards)):
            return
        try:
            card = self._cards[seg_idx]
            card.set_thumbnail(pix, None if is_ref else (meta if isinstance(meta, dict) else None), is_ref=is_ref)
            if (not is_ref) and seg_idx == self._current_idx and pix is not None and self._cur_first_frame_pixmap is None and not self._has_video_started:
                self._cur_first_frame_pixmap = pix
                self._update_first_frame_display()
                self._show_player_surface("first_frame")
        except RuntimeError:
            pass

    def _refresh_quick_cards_state(self, only_indices: tuple[int, ...] | list[int] | None = None):
        segs = (self._proj or {}).get("segments") or []
        if only_indices is None:
            indices = range(min(len(self._cards), len(segs)))
        else:
            indices = [i for i in dict.fromkeys(only_indices) if 0 <= i < len(self._cards) and i < len(segs)]
        for i in indices:
            seg = segs[i]
            seg_name = seg.get("name") or f"segment_{i + 1}"
            st = get_segment_note_state(self._notes_data, seg_name)
            has_vid = self._tile_has_vid_cache[i] if i < len(self._tile_has_vid_cache) else bool(seg.get("video_path"))
            try:
                self._cards[i].refresh_note_state(st, has_video=has_vid)
            except RuntimeError:
                continue
        if self._status_filter != "all":
            self._apply_card_filter()

    def _segment_matches_filter(self, idx: int, flt: str) -> bool:
        if flt == "all":
            return True
        segs = (self._proj or {}).get("segments") or []
        if not (0 <= idx < len(segs)):
            return False
        seg = segs[idx]
        seg_name = seg.get("name") or f"segment_{idx + 1}"
        st = get_segment_note_state(self._notes_data, seg_name)
        mode = str(st.get("note_mode") or "none")
        approved = bool(st.get("approved"))
        has_vid = self._tile_has_vid_cache[idx] if idx < len(self._tile_has_vid_cache) else bool(seg.get("video_path"))
        if flt == "rework":
            return mode == "rework"
        if flt == "reworked":
            return mode == "reworked"
        if flt == "edit":
            return mode == "edit"
        if flt == "approved":
            return mode == "none" and approved
        if flt == "missing":
            return not has_vid
        if flt == "unreviewed":
            return has_vid and mode == "none" and not approved
        return True

    def _apply_card_filter(self):
        flt = self._status_filter
        shown = 0
        for i, card in enumerate(self._cards):
            vis = self._segment_matches_filter(i, flt)
            try:
                card.setVisible(vis)
            except RuntimeError:
                continue
            if vis:
                shown += 1
        if not self._proj:
            self.lbl_quick_empty.setText("请选择左侧故事项目开始快速审核")
            self.lbl_quick_empty.setVisible(True)
        elif not self._cards:
            self.lbl_quick_empty.setText(f"项目 {self._proj.get('name', '')} 暂无分镜目录")
            self.lbl_quick_empty.setVisible(True)
        elif shown == 0:
            self.lbl_quick_empty.setText("当前筛选条件下暂无匹配分镜（可点「全部」查看全部片段）")
            self.lbl_quick_empty.setVisible(True)
        else:
            self.lbl_quick_empty.setVisible(False)
        if self._active_hover_card is not None and not self._active_hover_card.isVisible():
            self.stop_all_video_previews()

    def _refresh_filter_counts(self):
        segs = (self._proj or {}).get("segments") or []
        counts = {"all": len(segs), "unreviewed": 0, "rework": 0, "reworked": 0, "edit": 0, "approved": 0, "missing": 0}
        for i, seg in enumerate(segs):
            seg_name = seg.get("name") or f"segment_{i + 1}"
            st = get_segment_note_state(self._notes_data, seg_name)
            mode = str(st.get("note_mode") or "none")
            approved = bool(st.get("approved"))
            has_vid = self._tile_has_vid_cache[i] if i < len(self._tile_has_vid_cache) else bool(seg.get("video_path"))
            if mode == "rework":
                counts["rework"] += 1
            elif mode == "reworked":
                counts["reworked"] += 1
            elif mode == "edit":
                counts["edit"] += 1
            elif approved:
                counts["approved"] += 1
            elif has_vid:
                counts["unreviewed"] += 1
            if not has_vid:
                counts["missing"] += 1
        labels = {"all": "全部", "unreviewed": "未审", "rework": "返修", "reworked": "已返修", "edit": "剪辑", "approved": "通过", "missing": "未生成"}
        for fk, btn in self._filter_buttons.items():
            btn.setText(f"{labels[fk]} ({counts[fk]})")

    def _style_filter_buttons(self):
        for fk, btn in self._filter_buttons.items():
            active = (fk == self._status_filter)
            if active:
                bg = {"rework": "#E11D48", "reworked": "#D97706", "edit": "#0284C7", "approved": "#16A34A", "missing": "#EA580C"}.get(fk, "#2563EB")
                btn.setStyleSheet(
                    f"padding: 2px 7px; font-size: 10px; font-weight: bold; color: white; "
                    f"background: {bg}; border: 1px solid {bg}; border-radius: 10px;"
                )
            else:
                btn.setStyleSheet(
                    "padding: 2px 7px; font-size: 10px; font-weight: bold; color: #475569; "
                    "background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 10px;"
                )

    def set_status_filter(self, filter_key: str):
        key = str(filter_key or "all")
        if key not in self._filter_buttons:
            key = "all"
        self._status_filter = key
        btn = self._filter_buttons.get(key)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        self._style_filter_buttons()
        self._apply_card_filter()
        if self._cards and not self._card_build_active:
            self._enqueue_card_thumbnails(self._thumb_gen, priority_idx=max(0, self._current_idx), viewport_only=True)

    def _advance_to_next_visible_card(self):
        for i in range(self._current_idx + 1, len(self._cards)):
            if self._cards[i].isVisible():
                self.select_segment_index(i, autoplay=False, scroll_to_card=True)
                return

    def _on_card_quick_approve(self, idx: int):
        self.select_segment_index(idx, autoplay=False)
        self._on_approved_button_clicked()

    def _on_card_quick_edit(self, idx: int):
        self.select_segment_index(idx, autoplay=False)
        self._on_mode_button_clicked("edit")

    def _on_card_quick_rework(self, idx: int):
        self.select_segment_index(idx, autoplay=False)
        self._on_mode_button_clicked("rework")

    def _on_card_open_external(self, idx: int):
        segs = (self._proj or {}).get("segments") or []
        if 0 <= idx < len(segs):
            vp = str(segs[idx].get("video_path") or "")
            if vp and Path(vp).is_file():
                self.stop_all_video_previews()
                QDesktopServices.openUrl(QUrl.fromLocalFile(vp))

    def _on_card_open_preview_dialog(self, idx: int):
        segs = (self._proj or {}).get("segments") or []
        if not (0 <= idx < len(segs)):
            return
        vp = str(segs[idx].get("video_path") or "")
        if not vp or not Path(vp).is_file():
            return
        self.select_segment_index(idx, autoplay=False)
        self.stop_all_video_previews()
        seg_name = segs[idx].get("name") or f"segment_{idx + 1}"
        dlg = _StoryClipPreviewDialog(f"#{idx + 1:02d} {seg_name}", vp, parent=self)
        dlg.exec()
        if dlg.chosen_action == "approved":
            self.set_current_segment_approved(True)
            if self.chk_auto_advance.isChecked():
                self._advance_to_next_visible_card()
        elif dlg.chosen_action == "edit":
            self._on_mode_button_clicked("edit")
        elif dlg.chosen_action == "rework":
            self._on_mode_button_clicked("rework")

    def _on_card_video_clicked(self, idx: int):
        if self._hover_edit_locked and self._hover_edit_locked_idx == idx:
            self._hover_edit_locked = False
            self._hover_edit_locked_idx = -1
            self._hover_lock_cursor_pos = None
            if 0 <= idx < len(self._cards):
                self._cards[idx].set_hover_play_state("")
            self._evaluate_cursor_zone()

    def _get_bg_speed_value(self) -> float:
        txt = self.cmb_bg_speed.currentText() if hasattr(self, "cmb_bg_speed") else "4x"
        if txt == "停止":
            return 0.0
        try:
            return max(0.0, float(txt.replace("x", "").strip()))
        except Exception:
            return 4.0

    def _get_hover_speed_value(self) -> float:
        txt = self.cmb_hover_speed.currentText() if hasattr(self, "cmb_hover_speed") else "2x"
        try:
            return max(0.25, float(txt.replace("x", "").strip()))
        except Exception:
            return 2.0

    def _zone_playback_params(self, zone: str) -> tuple[float, bool]:
        if zone == "video":
            muted = not (self.chk_hover_sound.isChecked() if hasattr(self, "chk_hover_sound") else True)
            return self._get_hover_speed_value(), muted
        return self._get_bg_speed_value(), True

    def _on_bg_speed_changed(self, txt: str):
        self._settings.setValue("bg_speed", str(txt or "4x"))
        if self._active_hover_card is not None and self._active_hover_zone == "row_blank":
            if self._get_bg_speed_value() <= 0.0:
                self.stop_all_video_previews()
            else:
                self._apply_live_rate_and_mute("row_blank")

    def _on_hover_speed_changed(self, txt: str):
        self._settings.setValue("hover_speed", str(txt or "2x"))
        if self._active_hover_card is not None and self._active_hover_zone == "video":
            self._apply_live_rate_and_mute("video")

    def _on_hover_sound_toggled(self, enabled: bool):
        self._settings.setValue("hover_sound", bool(enabled))
        if self._active_hover_card is not None and self._active_hover_zone == "video":
            self._apply_live_rate_and_mute("video")

    def _on_card_size_changed(self, txt: str):
        self._settings.setValue("row_video_size", str(txt or "中图"))
        vw, vh = self._current_card_video_size()
        self.stop_all_video_previews()
        for card in self._cards:
            try:
                card.set_video_size(vw, vh)
            except RuntimeError:
                pass

    def _apply_live_rate_and_mute(self, zone: str):
        if self._hover_player is None:
            return
        rate, muted = self._zone_playback_params(zone)
        if rate <= 0.0:
            self.stop_all_video_previews()
            return
        try:
            if not muted:
                self._sync_audio_output_devices()
            if self._hover_audio is not None:
                want_vol = max(0.0, min(1.0, (self.slider_vol.value() / 100.0) if hasattr(self, "slider_vol") else 0.85))
                if not muted and abs(float(self._hover_audio.volume()) - want_vol) > 1e-3:
                    self._hover_audio.setVolume(want_vol)
                if bool(self._hover_audio.isMuted()) != bool(muted):
                    self._hover_audio.setMuted(bool(muted))
            if abs(float(self._hover_player.playbackRate()) - float(rate)) > 1e-3:
                self._hover_player.setPlaybackRate(float(rate))
        except Exception:
            pass
        if self._active_hover_card is not None:
            try:
                self._active_hover_card.set_hover_play_state(zone, rate, muted)
            except RuntimeError:
                pass

    def _on_hover_media_status_changed(self, status):
        if self._active_hover_card is None or not self._active_hover_zone or QMediaPlayer is None:
            return
        if status in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
            QMediaPlayer.MediaStatus.BufferingMedia,
        ):
            self._apply_live_rate_and_mute(self._active_hover_zone)

    def _flush_scroll_thumbnails(self):
        if self._view_mode == "segments" and self.isVisible() and not self._card_build_active:
            self._enqueue_card_thumbnails(self._thumb_gen, priority_idx=max(0, self._current_idx), viewport_only=True)

    def _on_quick_scroll_changed(self, _val: int):
        if self._view_mode == "segments" and self.isVisible():
            if not self._card_build_active:
                coal = getattr(self, "_scroll_thumb_coalescer", None)
                if coal is not None:
                    coal.schedule()
                else:
                    self._flush_scroll_thumbnails()
            self._evaluate_cursor_zone()

    def _on_card_pointer_activity(self, _card: _StoryReviewCard):
        self._evaluate_cursor_zone()

    def _detect_cursor_row_and_zone(self) -> tuple[_StoryReviewCard | None, str]:
        if self._view_mode != "segments" or not self.isVisible() or not self._cards:
            return None, ""
        if QApplication.activeModalWidget() is not None:
            return None, ""
        vp = self.quick_scroll_area.viewport() if hasattr(self, "quick_scroll_area") else None
        if vp is None:
            return None, ""
        gpos = QCursor.pos()
        w_under = QApplication.widgetAt(gpos)
        if w_under is None or not (w_under is self or self.isAncestorOf(w_under)):
            return None, ""
        if not vp.rect().contains(vp.mapFromGlobal(gpos)):
            return None, ""
        # O(depth <= 5) ancestor walk instead of scanning every card
        w = w_under
        while w is not None and w is not self:
            if isinstance(w, _StoryReviewCard):
                try:
                    if not w.isVisible():
                        return None, ""
                    vid_local = w.preview_stack.mapFromGlobal(gpos)
                    in_vid = w.preview_stack.rect().contains(vid_local)
                    return w, ("video" if in_vid else "row_blank")
                except RuntimeError:
                    return None, ""
            w = w.parentWidget()
        return None, ""

    def _evaluate_cursor_zone(self):
        if not HAS_QTMULTIMEDIA or self._hover_init_failed or self._view_mode != "segments":
            return
        row, zone = self._detect_cursor_row_and_zone()
        if self._hover_edit_locked:
            if row is None:
                self.stop_all_video_previews()
                return
            if row.seg_index == self._hover_edit_locked_idx:
                self.stop_all_video_previews()
                if row.has_video:
                    row.set_hover_play_state("locked")
                return
            # Cursor moved intentionally to a different card -> unlock hover auto-play
            cur_pos = QCursor.pos()
            if self._hover_lock_cursor_pos is not None and (cur_pos - self._hover_lock_cursor_pos).manhattanLength() < 4:
                return
            prev_locked = self._hover_edit_locked_idx
            self._hover_edit_locked = False
            self._hover_edit_locked_idx = -1
            self._hover_lock_cursor_pos = None
            if 0 <= prev_locked < len(self._cards):
                try:
                    self._cards[prev_locked].set_hover_play_state("")
                except RuntimeError:
                    pass

        if row is None or not row.has_video:
            self.stop_all_video_previews()
            return
        if zone == "row_blank" and self._get_bg_speed_value() <= 0.0:
            self.stop_all_video_previews()
            return
        if row is self._active_hover_card:
            if not self._hover_poll_timer.isActive():
                self._hover_poll_timer.start()
            if zone != self._active_hover_zone:
                self._active_hover_zone = zone
                self._apply_live_rate_and_mute(zone)
            return
        if row is self._pending_hover_card:
            self._pending_hover_zone = zone
            if not self._hover_timer.isActive():
                self._hover_timer.start()
            return
        self._pending_hover_card = row
        self._pending_hover_zone = zone
        self._hover_timer.start()
        if not self._hover_poll_timer.isActive():
            self._hover_poll_timer.start()

    def _on_hover_first_frame_ready(self, token: int):
        if token != self._hover_play_token:
            return
        card = self._active_hover_card
        if card is None:
            return
        try:
            if card.preview_stack.currentWidget() is not card.video_host:
                card.preview_stack.setCurrentWidget(card.video_host)
        except RuntimeError:
            pass

    def _start_pending_hover_preview(self):
        if not HAS_QTMULTIMEDIA or self._view_mode != "segments":
            self.stop_all_video_previews()
            return
        self._ensure_hover_player()
        if self._hover_player is None or self._hover_video_widget is None:
            return
        live_row, live_zone = self._detect_cursor_row_and_zone()
        card = live_row if live_row is not None else self._pending_hover_card
        zone = live_zone if live_row is not None else self._pending_hover_zone
        self._pending_hover_card = None
        self._pending_hover_zone = ""

        if card is None or card not in self._cards or not card.has_video:
            self.stop_all_video_previews()
            return
        if self._hover_edit_locked and card.seg_index == self._hover_edit_locked_idx:
            self.stop_all_video_previews()
            return
        if zone == "row_blank" and self._get_bg_speed_value() <= 0.0:
            self.stop_all_video_previews()
            return
        vp = str((card.seg or {}).get("video_path") or "")
        if not vp or not Path(vp).is_file():
            self.stop_all_video_previews()
            return
        if card is self._active_hover_card:
            self._active_hover_zone = zone
            self._apply_live_rate_and_mute(zone)
            return
        try:
            # Detach previous card without double-reparenting through _hover_holder
            self.stop_all_video_previews(_park_widget=False)
            card.video_host_layout.addWidget(self._hover_video_widget)
            self._hover_video_widget.show()
            use_sink_wait = isinstance(self._hover_video_widget, _StoryVideoSinkWidget)
            if use_sink_wait:
                tok = self._hover_video_widget.begin_playback()
                self._hover_play_token = tok
                # Keep crisp first-frame cover visible until the first decoded video frame arrives
                QTimer.singleShot(280, lambda t=tok: self._on_hover_first_frame_ready(t))
            else:
                card.preview_stack.setCurrentWidget(card.video_host)
            self._active_hover_card = card
            self._active_hover_zone = zone
            rate, muted = self._zone_playback_params(zone)
            self._sync_audio_output_devices()
            if self._hover_audio is not None:
                want_vol = max(0.0, min(1.0, (self.slider_vol.value() / 100.0) if hasattr(self, "slider_vol") else 0.85))
                self._hover_audio.setVolume(want_vol)
                self._hover_audio.setMuted(bool(muted))
            self._hover_player.setSource(QUrl.fromLocalFile(str(Path(vp).resolve())))
            self._hover_player_has_source = True
            self._hover_player.setPlaybackRate(float(rate))
            self._hover_player.play()
            card.set_hover_play_state(zone, rate, muted)
            if not self._hover_poll_timer.isActive():
                self._hover_poll_timer.start()
        except Exception:
            self.stop_all_video_previews()

    def stop_all_video_previews(self, *, _park_widget: bool = True):
        """立即停止快速审核内联悬停播放并释放媒体句柄，卡片恢复静止首帧。"""
        if hasattr(self, "_hover_timer"):
            self._hover_timer.stop()
        if hasattr(self, "_hover_poll_timer"):
            self._hover_poll_timer.stop()
        self._pending_hover_card = None
        self._pending_hover_zone = ""
        self._hover_play_token += 1
        if getattr(self, "_hover_player", None) is not None and getattr(self, "_hover_player_has_source", False):
            self._hover_player_has_source = False
            try:
                self._hover_player.stop()
                self._hover_player.setSource(QUrl())
            except Exception:
                pass
        hv = getattr(self, "_hover_video_widget", None)
        if hv is not None and hasattr(hv, "clear_frame"):
            try:
                hv.clear_frame()
            except RuntimeError:
                pass
        if getattr(self, "_active_hover_card", None) is not None:
            card = self._active_hover_card
            self._active_hover_card = None
            try:
                is_locked = self._hover_edit_locked and card.seg_index == self._hover_edit_locked_idx and card.has_video
                card.set_hover_play_state("locked" if is_locked else "")
                card.preview_stack.setCurrentWidget(card.lbl_cover)
            except RuntimeError:
                pass
            if _park_widget and hv is not None:
                try:
                    self._hover_holder_layout.addWidget(hv)
                except RuntimeError:
                    pass
        self._active_hover_zone = ""
