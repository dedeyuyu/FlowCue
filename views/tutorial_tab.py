# -*- coding: utf-8 -*-
"""
views/tutorial_tab.py — FlowCue「📖 使用教程」单页滚动录屏教程中心（Classic PyQt6 + 内置播放器）。

按三大板块自上而下排列（无拆分小标签页，支持上下滑动 + 快速筛选芯片 + 搜索）：
  1. 🔥 基础必看
  2. 🎙️ 制作口播视频（内分 ★ 主要 / ◇ 次要）
  3. 🎬 制作故事视频（内分 ★ 主要 / ◇ 次要）

视频托管于私有 Cloudflare R2，经 Worker 验证教程密码后返回 2 小时有效的签名流地址，
直接通过内置 QMediaPlayer 播放（支持进度拖动、倍速、音量与链接过期一键续签）。
"""
from __future__ import annotations

from typing import Any

from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtMultimediaWidgets import QVideoWidget
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from models.tutorial_catalog_model import TutorialCatalogModel


def _is_dark() -> bool:
    try:
        from services.theme_manager import ThemeManager
        return bool(ThemeManager.is_dark())
    except Exception:
        return False


def _palette() -> dict[str, str]:
    if _is_dark():
        return {
            "bg": "#0F172A",
            "surface": "#1E293B",
            "surface_alt": "#162033",
            "border": "#334155",
            "border_hover": "#475569",
            "text": "#F1F5F9",
            "text_sec": "#94A3B8",
            "text_muted": "#64748B",
            "accent": "#3B82F6",
            "accent_hover": "#2563EB",
            "chip_bg": "#1E293B",
            "chip_active_bg": "#2563EB",
            "chip_active_fg": "#FFFFFF",
            "new_bg": "#7C2D12",
            "new_fg": "#FDBA74",
            "new_bd": "#EA580C",
            "req_bg": "#7F1D1D",
            "req_fg": "#FCA5A5",
            "th_p_bg": "#1E3A8A",
            "th_p_fg": "#93C5FD",
            "th_s_bg": "#1E293B",
            "th_s_fg": "#94A3B8",
            "st_p_bg": "#4C1D95",
            "st_p_fg": "#C4B5FD",
            "st_s_bg": "#1E293B",
            "st_s_fg": "#94A3B8",
            "cust_bg": "#064E3B",
            "cust_fg": "#6EE7B7",
            "pending_bg": "#334155",
            "pending_fg": "#94A3B8",
            "play_bg": "#2563EB",
            "play_fg": "#FFFFFF",
        }
    return {
        "bg": "#F8FAFC",
        "surface": "#FFFFFF",
        "surface_alt": "#F1F5F9",
        "border": "#E2E8F0",
        "border_hover": "#CBD5E1",
        "text": "#0F172A",
        "text_sec": "#475569",
        "text_muted": "#94A3B8",
        "accent": "#2563EB",
        "accent_hover": "#1D4ED8",
        "chip_bg": "#FFFFFF",
        "chip_active_bg": "#0F172A",
        "chip_active_fg": "#FFFFFF",
        "new_bg": "#FFF7ED",
        "new_fg": "#C2410C",
        "new_bd": "#FDBA74",
        "req_bg": "#FEF2F2",
        "req_fg": "#B91C1C",
        "th_p_bg": "#EFF6FF",
        "th_p_fg": "#1D4ED8",
        "th_s_bg": "#F1F5F9",
        "th_s_fg": "#475569",
        "st_p_bg": "#F5F3FF",
        "st_p_fg": "#6D28D9",
        "st_s_bg": "#F1F5F9",
        "st_s_fg": "#475569",
        "cust_bg": "#ECFDF5",
        "cust_fg": "#047857",
        "pending_bg": "#F1F5F9",
        "pending_fg": "#64748B",
        "play_bg": "#2563EB",
        "play_fg": "#FFFFFF",
    }


def _tag_colors(kind: str, pal: dict[str, str]) -> tuple[str, str, str]:
    if kind == "new":
        return pal["new_bg"], pal["new_fg"], pal["new_bd"]
    if kind == "required":
        return pal["req_bg"], pal["req_fg"], pal["req_bg"]
    if kind == "th_primary":
        return pal["th_p_bg"], pal["th_p_fg"], pal["th_p_bg"]
    if kind == "th_secondary":
        return pal["th_s_bg"], pal["th_s_fg"], pal["border"]
    if kind == "st_primary":
        return pal["st_p_bg"], pal["st_p_fg"], pal["st_p_bg"]
    if kind == "st_secondary":
        return pal["st_s_bg"], pal["st_s_fg"], pal["border"]
    return pal["cust_bg"], pal["cust_fg"], pal["cust_bg"]


def _fmt_ms(ms: int) -> str:
    sec = max(0, int(ms // 1000))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


class _TutorialWorkerThread(QThread):
    finished_ok = pyqtSignal(bool, str)

    def __init__(self, fn, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            ok, msg = self._fn()
            self.finished_ok.emit(bool(ok), str(msg or ""))
        except Exception as exc:
            self.finished_ok.emit(False, str(exc))


class TutorialPlayerDialog(QDialog):
    """FlowCue 内置教程视频播放器（基于 PyQt6 QMediaPlayer，直接播放签名流地址）。"""

    def __init__(
        self,
        item: dict[str, Any],
        model: TutorialCatalogModel,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.item = dict(item)
        self.model = model
        self._seeking = False
        self._resume_pos_ms = 0
        self._auto_refreshed_once = False
        self._refresh_worker: _TutorialWorkerThread | None = None

        self.setWindowTitle(f"▶ {self.item.get('title') or '教程播放'} — FlowCue 内置播放器")
        self.resize(1040, 660)
        self.setMinimumSize(720, 460)
        self.setStyleSheet(
            "QDialog { background: #0B1120; color: #E2E8F0; }"
            "QLabel { color: #CBD5E1; }"
            "QPushButton { background: #1E293B; color: #F1F5F9; border: 1px solid #334155; border-radius: 6px; padding: 5px 12px; font-size: 12px; }"
            "QPushButton:hover { background: #334155; }"
            "QComboBox { background: #1E293B; color: #F1F5F9; border: 1px solid #334155; border-radius: 6px; padding: 4px 8px; font-size: 12px; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # 标题与状态栏
        hdr = QHBoxLayout()
        lbl_title = QLabel(str(self.item.get("title") or ""))
        lbl_title.setStyleSheet("font-size: 14px; font-weight: 700; color: #FFFFFF;")
        hdr.addWidget(lbl_title, 1)
        self.lbl_status = QLabel("正在缓冲视频…")
        self.lbl_status.setStyleSheet("font-size: 12px; color: #94A3B8;")
        hdr.addWidget(self.lbl_status)
        root.addLayout(hdr)

        # 视频画布
        self.video_widget = QVideoWidget()
        self.video_widget.setStyleSheet("background: #000000; border-radius: 6px;")
        root.addWidget(self.video_widget, 1)

        # 进度条
        seek_row = QHBoxLayout()
        self.lbl_cur = QLabel("00:00")
        self.lbl_cur.setFixedWidth(56)
        self.lbl_cur.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.slider_seek = QSlider(Qt.Orientation.Horizontal)
        self.slider_seek.setRange(0, 0)
        self.slider_seek.sliderPressed.connect(self._on_seek_start)
        self.slider_seek.sliderReleased.connect(self._on_seek_end)
        self.slider_seek.sliderMoved.connect(self._on_seek_moved)
        self.lbl_dur = QLabel(str(self.item.get("duration") or "00:00"))
        self.lbl_dur.setFixedWidth(56)
        seek_row.addWidget(self.lbl_cur)
        seek_row.addWidget(self.slider_seek, 1)
        seek_row.addWidget(self.lbl_dur)
        root.addLayout(seek_row)

        # 控制栏
        ctrl = QHBoxLayout()
        ctrl.setSpacing(8)
        self.btn_play = QPushButton("⏸ 暂停")
        self.btn_play.setStyleSheet("QPushButton { background: #2563EB; color: #FFFFFF; border: none; border-radius: 6px; padding: 6px 16px; font-weight: 600; } QPushButton:hover { background: #1D4ED8; }")
        self.btn_play.clicked.connect(self._toggle_play)
        ctrl.addWidget(self.btn_play)

        self.btn_back10 = QPushButton("⏪ 10s")
        self.btn_back10.clicked.connect(lambda: self._jump_ms(-10000))
        self.btn_fwd10 = QPushButton("10s ⏩")
        self.btn_fwd10.clicked.connect(lambda: self._jump_ms(10000))
        ctrl.addWidget(self.btn_back10)
        ctrl.addWidget(self.btn_fwd10)

        ctrl.addWidget(QLabel("倍速:"))
        self.cmb_speed = QComboBox()
        for sp in ("0.75x", "1.0x", "1.25x", "1.5x", "2.0x"):
            self.cmb_speed.addItem(sp, float(sp[:-1]))
        self.cmb_speed.setCurrentIndex(1)
        self.cmb_speed.currentIndexChanged.connect(self._on_speed_changed)
        ctrl.addWidget(self.cmb_speed)

        self.btn_mute = QPushButton("🔊")
        self.btn_mute.setFixedWidth(40)
        self.btn_mute.clicked.connect(self._toggle_mute)
        ctrl.addWidget(self.btn_mute)

        self.slider_vol = QSlider(Qt.Orientation.Horizontal)
        self.slider_vol.setRange(0, 100)
        self.slider_vol.setValue(90)
        self.slider_vol.setFixedWidth(96)
        self.slider_vol.valueChanged.connect(self._on_volume_changed)
        ctrl.addWidget(self.slider_vol)

        ctrl.addStretch(1)

        self.btn_renew = QPushButton("🔄 续签链接")
        self.btn_renew.setToolTip("签名链接有效期 2 小时；若播放中断或过期，点击此处无缝续签并从当前位置继续播放")
        self.btn_renew.clicked.connect(self._renew_and_reload)
        ctrl.addWidget(self.btn_renew)

        self.btn_close = QPushButton("关闭")
        self.btn_close.clicked.connect(self.close)
        ctrl.addWidget(self.btn_close)
        root.addLayout(ctrl)

        # 播放器实例
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.9)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video_widget)

        self.player.positionChanged.connect(self._on_position_changed)
        self.player.durationChanged.connect(self._on_duration_changed)
        self.player.playbackStateChanged.connect(self._on_state_changed)
        self.player.mediaStatusChanged.connect(self._on_media_status_changed)
        self.player.errorOccurred.connect(self._on_error)

        url = str(self.item.get("stream_url") or "").strip()
        if url:
            self._load_url(url, autoplay=True)
        else:
            self.lbl_status.setText("缺少可用视频流地址")

    def _load_url(self, url: str, *, autoplay: bool = True, resume_ms: int = 0) -> None:
        self._resume_pos_ms = max(0, int(resume_ms))
        self.lbl_status.setText("正在加载视频流…")
        self.player.setSource(QUrl(url))
        if autoplay:
            self.player.play()

    def _toggle_play(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _jump_ms(self, delta_ms: int) -> None:
        dur = int(self.player.duration() or 0)
        target = max(0, int(self.player.position() or 0) + delta_ms)
        if dur > 0:
            target = min(dur, target)
        self.player.setPosition(target)

    def _on_seek_start(self) -> None:
        self._seeking = True

    def _on_seek_moved(self, pos: int) -> None:
        self.lbl_cur.setText(_fmt_ms(pos))

    def _on_seek_end(self) -> None:
        self._seeking = False
        self.player.setPosition(self.slider_seek.value())

    def _on_speed_changed(self) -> None:
        rate = float(self.cmb_speed.currentData() or 1.0)
        self.player.setPlaybackRate(rate)

    def _toggle_mute(self) -> None:
        muted = not self.audio.isMuted()
        self.audio.setMuted(muted)
        self.btn_mute.setText("🔇" if muted else "🔊")

    def _on_volume_changed(self, value: int) -> None:
        self.audio.setVolume(max(0.0, min(1.0, value / 100.0)))
        if value > 0 and self.audio.isMuted():
            self.audio.setMuted(False)
            self.btn_mute.setText("🔊")

    def _on_position_changed(self, pos: int) -> None:
        if not self._seeking:
            self.slider_seek.setValue(pos)
            self.lbl_cur.setText(_fmt_ms(pos))

    def _on_duration_changed(self, dur: int) -> None:
        self.slider_seek.setRange(0, max(0, dur))
        self.lbl_dur.setText(_fmt_ms(dur))

    def _on_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.btn_play.setText("⏸ 暂停")
            self.lbl_status.setText("播放中（2 小时内有效 · 支持拖动进度）")
        elif state == QMediaPlayer.PlaybackState.PausedState:
            self.btn_play.setText("▶ 播放")
            self.lbl_status.setText("已暂停")
        else:
            self.btn_play.setText("▶ 播放")

    def _on_media_status_changed(self, status: QMediaPlayer.MediaStatus) -> None:
        if status == QMediaPlayer.MediaStatus.BufferingMedia or status == QMediaPlayer.MediaStatus.LoadingMedia:
            self.lbl_status.setText("正在缓冲…")
        elif status == QMediaPlayer.MediaStatus.BufferedMedia:
            if self._resume_pos_ms > 0:
                pos = self._resume_pos_ms
                self._resume_pos_ms = 0
                self.player.setPosition(pos)
            self.lbl_status.setText("播放中（2 小时内有效 · 支持拖动进度）")
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.lbl_status.setText("已播放完毕")

    def _on_error(self, _err, err_str: str) -> None:
        self.lbl_status.setText(f"播放出错：{err_str or '连接中断或链接已过期'}")
        if not self._auto_refreshed_once:
            self._auto_refreshed_once = True
            self._renew_and_reload()

    def _renew_and_reload(self) -> None:
        if self._refresh_worker is not None and self._refresh_worker.isRunning():
            return
        cur_pos = int(self.player.position() or 0)
        self.btn_renew.setEnabled(False)
        self.lbl_status.setText("正在续签视频链接…")

        def _do():
            ok = self.model.refresh_catalog()
            return ok, self.model.last_error

        worker = _TutorialWorkerThread(_do, self)

        def _done(ok: bool, msg: str) -> None:
            self.btn_renew.setEnabled(True)
            if not ok:
                self.lbl_status.setText(f"续签失败：{msg or '请重新输入密码解锁'}")
                return
            tid = str(self.item.get("id") or "")
            fresh = next((x for x in self.model.list_tutorials() if x["id"] == tid), None)
            if fresh and fresh.get("stream_url"):
                self.item = fresh
                self._load_url(fresh["stream_url"], autoplay=True, resume_ms=cur_pos)
            else:
                self.lbl_status.setText("未找到更新后的视频地址")

        worker.finished_ok.connect(_done)
        self._refresh_worker = worker
        worker.start()

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            self.player.stop()
            self.player.setSource(QUrl())
        except Exception:
            pass
        super().closeEvent(event)


class TutorialTabWidget(QWidget):
    """「📖 使用教程」主视图：单页垂直滚动 + 板块分区 + 主次分层 + 7天自动过期「新」标。"""

    _FILTER_DEFS: list[tuple[str, str]] = [
        ("all", "全部"),
        ("new", "🆕 最新"),
        ("must_watch", "🔥 必看"),
        ("th_primary", "🎙️ 口播 · 主要"),
        ("th_secondary", "🎙️ 口播 · 次要"),
        ("st_primary", "🎬 故事 · 主要"),
        ("st_secondary", "🎬 故事 · 次要"),
    ]

    def __init__(
        self,
        workspace_dir: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.model = TutorialCatalogModel(workspace_dir=workspace_dir or None)
        self._active_filter = "all"
        self._filter_buttons: dict[str, QPushButton] = {}
        self._worker: _TutorialWorkerThread | None = None
        self._build_ui()
        self.reload()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)

        # 顶部标题与操作栏
        top_bar = QHBoxLayout()
        top_bar.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.lbl_heading = QLabel("📖 使用教程 · 录屏导航")
        self.lbl_heading.setStyleSheet("font-size: 16px; font-weight: 700;")
        self.lbl_summary = QLabel("正在载入教程目录…")
        self.lbl_summary.setStyleSheet("font-size: 12px; color: #64748B;")
        title_col.addWidget(self.lbl_heading)
        title_col.addWidget(self.lbl_summary)
        top_bar.addLayout(title_col, 1)

        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("🔍 搜索教程标题、功能或标签…")
        self.ed_search.setClearButtonEnabled(True)
        self.ed_search.setFixedWidth(250)
        self.ed_search.textChanged.connect(self._render_sections)
        top_bar.addWidget(self.ed_search)

        self.btn_refresh = QPushButton("🔄 刷新目录")
        self.btn_refresh.setToolTip("重新加载教程目录（已解锁时会同步续签 2 小时播放链接）")
        self.btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh.clicked.connect(self._on_refresh_clicked)
        top_bar.addWidget(self.btn_refresh)

        root.addLayout(top_bar)

        # 密码解锁栏（视频私有托管于 Cloudflare R2，验证通过后内置播放器直接观看）
        self.lock_box = QFrame()
        self.lock_box.setObjectName("tutorialLockBox")
        lock_row = QHBoxLayout(self.lock_box)
        lock_row.setContentsMargins(12, 8, 12, 8)
        lock_row.setSpacing(8)
        self.lbl_lock = QLabel("🔒 录屏已受密码保护，请输入教程密码后在软件内观看")
        lock_row.addWidget(self.lbl_lock)
        self.ed_password = QLineEdit()
        self.ed_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_password.setPlaceholderText("输入教程密码")
        self.ed_password.setFixedWidth(220)
        self.ed_password.returnPressed.connect(self._on_unlock_clicked)
        lock_row.addWidget(self.ed_password)
        self.btn_unlock = QPushButton("🔓 解锁")
        self.btn_unlock.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_unlock.clicked.connect(self._on_unlock_clicked)
        lock_row.addWidget(self.btn_unlock)
        self.lbl_hint = QLabel(f"💡 密码提示：{self.model.password_hint}")
        lock_row.addWidget(self.lbl_hint)
        lock_row.addStretch(1)
        self.btn_relock = QPushButton("🔒 重新锁定")
        self.btn_relock.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_relock.clicked.connect(self._on_relock_clicked)
        lock_row.addWidget(self.btn_relock)
        root.addWidget(self.lock_box)

        # 筛选芯片栏
        chip_bar = QHBoxLayout()
        chip_bar.setSpacing(6)
        for key, label in self._FILTER_DEFS:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setProperty("tutorial_filter_key", key)
            btn.clicked.connect(lambda _checked=False, k=key: self.set_filter(k))
            self._filter_buttons[key] = btn
            chip_bar.addWidget(btn)
        chip_bar.addStretch(1)

        lbl_tip = QLabel("💡 上下滑动浏览全部板块；解锁后点击播放按钮即可使用软件内置播放器观看")
        lbl_tip.setStyleSheet("font-size: 11px; color: #94A3B8;")
        chip_bar.addWidget(lbl_tip)
        root.addLayout(chip_bar)

        # 单页上下滚动主区域
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_body = QWidget()
        self.sections_layout = QVBoxLayout(self.scroll_body)
        self.sections_layout.setContentsMargins(0, 4, 8, 24)
        self.sections_layout.setSpacing(18)
        self.scroll.setWidget(self.scroll_body)
        root.addWidget(self.scroll, 1)

    def _current_filter_kwargs(self) -> dict[str, Any]:
        key = self._active_filter
        if key == "new":
            return {"only_new": True}
        if key == "must_watch":
            return {"section": "must_watch"}
        if key == "th_primary":
            return {"section": "talking_head", "priority": "primary"}
        if key == "th_secondary":
            return {"section": "talking_head", "priority": "secondary"}
        if key == "st_primary":
            return {"section": "story_video", "priority": "primary"}
        if key == "st_secondary":
            return {"section": "story_video", "priority": "secondary"}
        return {}

    def set_filter(self, key: str) -> None:
        self._active_filter = key if key in self._filter_buttons else "all"
        self._render_sections()

    def reload(self) -> None:
        self._render_sections()

    def _style_chrome(self, pal: dict[str, str], new_count: int) -> None:
        self.lbl_heading.setStyleSheet(f"font-size: 16px; font-weight: 700; color: {pal['text']};")
        self.lbl_summary.setStyleSheet(f"font-size: 12px; color: {pal['text_sec']};")
        self.btn_refresh.setStyleSheet(
            f"QPushButton {{ background: {pal['surface']}; color: {pal['text']}; "
            f"border: 1px solid {pal['border']}; border-radius: 6px; padding: 6px 12px; font-size: 12px; }}"
            f"QPushButton:hover {{ border-color: {pal['border_hover']}; }}"
        )
        self.btn_unlock.setStyleSheet(
            f"QPushButton {{ background: {pal['accent']}; color: #FFFFFF; border: none; "
            f"border-radius: 6px; padding: 5px 12px; font-size: 12px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {pal['accent_hover']}; }}"
        )
        for key, btn in self._filter_buttons.items():
            base_label = dict(self._FILTER_DEFS)[key]
            btn.setText(f"{base_label} ({new_count})" if key == "new" else base_label)
            active = (key == self._active_filter)
            btn.setChecked(active)
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background: {pal['chip_active_bg']}; color: {pal['chip_active_fg']}; "
                    f"border: 1px solid {pal['chip_active_bg']}; border-radius: 13px; "
                    f"padding: 4px 12px; font-size: 12px; font-weight: 600; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background: {pal['chip_bg']}; color: {pal['text_sec']}; "
                    f"border: 1px solid {pal['border']}; border-radius: 13px; "
                    f"padding: 4px 12px; font-size: 12px; }}"
                    f"QPushButton:hover {{ border-color: {pal['border_hover']}; color: {pal['text']}; }}"
                )

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
            elif item.layout() is not None:
                sub = item.layout()
                self._clear_layout(sub)
                sub.setParent(None)

    def _make_card(self, item: dict[str, Any], pal: dict[str, str]) -> QFrame:
        card = QFrame()
        card.setObjectName("tutorialCard")
        card.setProperty("tutorial_id", item["id"])
        card.setStyleSheet(
            f"QFrame#tutorialCard {{ background: {pal['surface']}; "
            f"border: 1px solid {pal['border']}; border-radius: 10px; }}"
            f"QFrame#tutorialCard:hover {{ border-color: {pal['border_hover']}; }}"
        )
        row = QHBoxLayout(card)
        row.setContentsMargins(14, 12, 14, 12)
        row.setSpacing(12)

        badge = QLabel("▶" if item["has_video"] else "🎞")
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setFixedSize(40, 40)
        if item["has_video"]:
            badge.setStyleSheet(
                f"background: {pal['th_p_bg']}; color: {pal['th_p_fg']}; "
                f"border-radius: 8px; font-size: 16px; font-weight: 700;"
            )
        else:
            badge.setStyleSheet(
                f"background: {pal['pending_bg']}; color: {pal['pending_fg']}; "
                f"border-radius: 8px; font-size: 16px;"
            )
        row.addWidget(badge)

        mid = QVBoxLayout()
        mid.setSpacing(4)

        title_row = QHBoxLayout()
        title_row.setSpacing(6)
        lbl_title = QLabel(item["title"])
        lbl_title.setStyleSheet(f"font-size: 14px; font-weight: 600; color: {pal['text']}; border: none; background: transparent;")
        lbl_title.setWordWrap(True)
        title_row.addWidget(lbl_title)

        for tg in (item.get("display_tags") or []):
            bg, fg, bd = _tag_colors(tg["kind"], pal)
            chip = QLabel(tg["label"])
            chip.setToolTip(tg.get("title") or tg["label"])
            chip.setStyleSheet(
                f"background: {bg}; color: {fg}; border: 1px solid {bd}; "
                f"border-radius: 9px; padding: 1px 7px; font-size: 11px; font-weight: 600;"
            )
            title_row.addWidget(chip)

        if item.get("duration"):
            dur_lbl = QLabel(f"⏱ {item['duration']}")
            dur_lbl.setStyleSheet(f"font-size: 11px; color: {pal['text_muted']}; border: none; background: transparent;")
            title_row.addWidget(dur_lbl)

        title_row.addStretch(1)
        mid.addLayout(title_row)

        lbl_desc = QLabel(item.get("description") or "暂无简介说明")
        lbl_desc.setWordWrap(True)
        lbl_desc.setStyleSheet(f"font-size: 12px; color: {pal['text_sec']}; border: none; background: transparent;")
        mid.addWidget(lbl_desc)

        if item.get("published_at"):
            meta_bits = [f"更新日期：{item['published_at']}"]
            if item.get("is_new"):
                meta_bits.append(f"剩余 {item['new_remaining_days']} 天后自动取消「新」标")
            lbl_meta = QLabel(" · ".join(meta_bits))
            lbl_meta.setStyleSheet(f"font-size: 11px; color: {pal['text_muted']}; border: none; background: transparent;")
            mid.addWidget(lbl_meta)

        row.addLayout(mid, 1)

        act = QHBoxLayout()
        act.setSpacing(6)
        if item["has_video"] and not item.get("locked") and item.get("stream_url"):
            btn_play = QPushButton("▶ 播放教程")
            btn_play.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_play.setStyleSheet(
                f"QPushButton {{ background: {pal['play_bg']}; color: {pal['play_fg']}; "
                f"border: none; border-radius: 6px; padding: 6px 14px; font-size: 12px; font-weight: 600; }}"
                f"QPushButton:hover {{ background: {pal['accent_hover']}; }}"
            )
            btn_play.clicked.connect(lambda _c=False, it=dict(item): self._open_player(it))
            act.addWidget(btn_play)
        elif item["has_video"]:
            btn_locked = QPushButton("🔒 输入密码后观看")
            btn_locked.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_locked.setStyleSheet(
                f"QPushButton {{ background: {pal['surface_alt']}; color: {pal['text_sec']}; "
                f"border: 1px solid {pal['border']}; border-radius: 6px; padding: 6px 10px; font-size: 12px; }}"
            )
            btn_locked.clicked.connect(lambda _c=False: self.ed_password.setFocus())
            act.addWidget(btn_locked)
        else:
            btn_wait = QPushButton("⏳ 待上传录屏")
            btn_wait.setEnabled(False)
            btn_wait.setStyleSheet(
                f"QPushButton {{ background: {pal['pending_bg']}; color: {pal['pending_fg']}; "
                f"border: 1px solid {pal['border']}; border-radius: 6px; padding: 6px 10px; font-size: 12px; }}"
            )
            act.addWidget(btn_wait)

        row.addLayout(act)
        return card

    def _render_sections(self) -> None:
        pal = _palette()
        summary = self.model.get_summary()
        self.lbl_summary.setText(
            f"共 {summary['total']} 个教程位 · 已上线 {summary['ready_count']} 个录屏 · 🆕 最新 {summary['new_count']} 个"
        )
        self._style_chrome(pal, summary["new_count"])
        self._sync_lock_state(pal)

        self._clear_layout(self.sections_layout)
        groups = self.model.grouped_sections(
            query=self.ed_search.text().strip(),
            **self._current_filter_kwargs(),
        )
        if not groups:
            empty = QLabel("没有匹配的教程条目，试试清空搜索词或切换筛选标签。")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet(f"color: {pal['text_muted']}; padding: 48px 0; font-size: 13px;")
            self.sections_layout.addWidget(empty)
            self.sections_layout.addStretch(1)
            return

        for grp in groups:
            sec_wrap = QVBoxLayout()
            sec_wrap.setSpacing(8)

            hdr = QHBoxLayout()
            lbl_sec = QLabel(f"{grp['emoji']} {grp['title']}")
            lbl_sec.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {pal['text']};")
            lbl_cnt = QLabel(f"{grp['total_count']} 条")
            lbl_cnt.setStyleSheet(
                f"font-size: 11px; color: {pal['text_sec']}; background: {pal['surface_alt']}; "
                f"border: 1px solid {pal['border']}; border-radius: 8px; padding: 1px 7px;"
            )
            lbl_sub = QLabel(grp["subtitle"])
            lbl_sub.setStyleSheet(f"font-size: 12px; color: {pal['text_muted']};")
            hdr.addWidget(lbl_sec)
            hdr.addWidget(lbl_cnt)
            hdr.addWidget(lbl_sub, 1)
            sec_wrap.addLayout(hdr)

            if grp["has_priority_groups"]:
                if grp["primary_items"]:
                    sub_p = QLabel("★ 主要")
                    sub_p.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {pal['accent']}; margin-top: 2px;")
                    sec_wrap.addWidget(sub_p)
                    for it in grp["primary_items"]:
                        sec_wrap.addWidget(self._make_card(it, pal))
                if grp["secondary_items"]:
                    sub_s = QLabel("◇ 次要")
                    sub_s.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {pal['text_sec']}; margin-top: 6px;")
                    sec_wrap.addWidget(sub_s)
                    for it in grp["secondary_items"]:
                        sec_wrap.addWidget(self._make_card(it, pal))
            else:
                for it in grp["items"]:
                    sec_wrap.addWidget(self._make_card(it, pal))

            self.sections_layout.addLayout(sec_wrap)

        self.sections_layout.addStretch(1)

    def _open_player(self, item: dict[str, Any]) -> None:
        dlg = TutorialPlayerDialog(item, self.model, parent=self)
        dlg.exec()
        dlg.deleteLater()

    def _sync_lock_state(self, pal: dict[str, str]) -> None:
        unlocked = self.model.is_unlocked
        self.ed_password.setVisible(not unlocked)
        self.btn_unlock.setVisible(not unlocked)
        self.lbl_hint.setVisible(not unlocked)
        self.btn_relock.setVisible(unlocked)
        self.lbl_lock.setText(
            "🔓 已解锁（云端验证通过 · 播放链接 2 小时内有效 · 关闭软件后需重新输入密码）"
            if unlocked
            else "🔒 录屏已受密码保护，请输入教程密码后在软件内观看"
        )
        self.lock_box.setStyleSheet(
            f"QFrame#tutorialLockBox {{ background: {pal['surface']}; border: 1px solid {pal['border']}; border-radius: 8px; }}"
            f"QLabel {{ color: {pal['text_sec']}; font-size: 12px; border: none; background: transparent; }}"
        )

    def _on_unlock_clicked(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        pwd = self.ed_password.text()
        self.ed_password.clear()
        if not pwd:
            return
        self.btn_unlock.setEnabled(False)
        self.btn_unlock.setText("验证中…")

        def _do():
            ok = self.model.unlock(pwd)
            return ok, self.model.last_error

        worker = _TutorialWorkerThread(_do, self)

        def _done(ok: bool, msg: str) -> None:
            self.btn_unlock.setEnabled(True)
            self.btn_unlock.setText("🔓 解锁")
            if not ok:
                err_txt = msg or "教程密码不正确"
                QMessageBox.warning(self, "无法解锁", f"{err_txt}\n密码提示：{self.model.password_hint}")
                return
            self.reload()

        worker.finished_ok.connect(_done)
        self._worker = worker
        worker.start()

    def _on_refresh_clicked(self) -> None:
        if not self.model.is_unlocked:
            self.reload()
            return
        if self._worker is not None and self._worker.isRunning():
            return
        self.btn_refresh.setEnabled(False)
        self.btn_refresh.setText("刷新中…")

        def _do():
            ok = self.model.refresh_catalog()
            return ok, self.model.last_error

        worker = _TutorialWorkerThread(_do, self)

        def _done(ok: bool, msg: str) -> None:
            self.btn_refresh.setEnabled(True)
            self.btn_refresh.setText("🔄 刷新目录")
            if not ok and msg:
                QMessageBox.warning(self, "刷新失败", msg)
            self.reload()

        worker.finished_ok.connect(_done)
        self._worker = worker
        worker.start()

    def _on_relock_clicked(self) -> None:
        self.model.lock()
        self.reload()
