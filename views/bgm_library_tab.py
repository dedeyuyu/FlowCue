# -*- coding: utf-8 -*-
"""
🎵 音乐库与 Gemini 网页纯音乐生成工作台 (BGM Library & Gemini Music Tab)

功能：
1. 本地统一配乐库管理：自选本地音乐库目录、按标签筛选与搜索、内置 PyQt6 音频播放器试听、
   改标签与重命名（直接按 `[标签1_标签2]_曲名.mp3` 同步重命名磁盘文件）、导入外部音频、安全移入回收站；
2. Gemini 网页纯音乐任务队列：支持新建/编辑纯音乐生成任务（绑定 `Flow Pro分组` / `Flow Ultra分组`），
   每次生成自动打开全新 `https://gemini.google.com/app` 页面、选纯音乐、下载 MP3 自动存入本地音乐库，
   并在关联了故事项目时自动绑定为该片的合并背景音乐。
3. 提供可复用的 `BgmPickerDialog` 供「🎬 故事视频」合并区快速选曲试听。
"""
from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from models.bgm_library_model import (
    AUDIO_EXTENSIONS,
    BgmLibraryModel,
    PRESET_BGM_TAGS,
    normalize_tags,
)
from models.browser_manager_model import DEFAULT_GEMINI_URL, attach_launch_profile_tag
from services.browser_launcher import launch_browser_profile

try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer

    _HAS_QT_MULTIMEDIA = True
except Exception:
    QAudioOutput = None
    QMediaPlayer = None
    _HAS_QT_MULTIMEDIA = False


def _fmt_duration(sec: float | int | None) -> str:
    if sec is None:
        return "--:--"
    try:
        total = max(0, int(round(float(sec))))
        m, s = divmod(total, 60)
        return f"{m:02d}:{s:02d}"
    except Exception:
        return "--:--"


def _fmt_ms(ms: int) -> str:
    total = max(0, int(ms // 1000))
    m, s = divmod(total, 60)
    return f"{m:02d}:{s:02d}"


class _PreviewPlayerBar(QFrame):
    """Reusable built-in audio preview bar that cleanly releases file locks on stop/clear."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet(
            "_PreviewPlayerBar { background: #F8FAFC; border: 1px solid #CBD5E1; border-radius: 6px; }"
        )
        self._current_path: str = ""
        self._seeking: bool = False
        self._player = None
        self._audio_out = None

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 5, 8, 5)
        lay.setSpacing(6)

        self.btn_play = QPushButton("▶")
        self.btn_play.setFixedWidth(34)
        self.btn_play.setEnabled(False)
        self.btn_play.clicked.connect(self.toggle_play)
        lay.addWidget(self.btn_play)

        self.btn_stop = QPushButton("⏹")
        self.btn_stop.setFixedWidth(34)
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_and_release)
        lay.addWidget(self.btn_stop)

        self.lbl_track = QLabel("未选择试听曲目")
        self.lbl_track.setMinimumWidth(140)
        self.lbl_track.setMaximumWidth(260)
        self.lbl_track.setStyleSheet("font-size: 12px; font-weight: bold; color: #0F172A;")
        lay.addWidget(self.lbl_track)

        self.slider_pos = QSlider(Qt.Orientation.Horizontal)
        self.slider_pos.setRange(0, 0)
        self.slider_pos.setEnabled(False)
        self.slider_pos.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.slider_pos.sliderReleased.connect(self._on_seek_released)
        lay.addWidget(self.slider_pos, stretch=1)

        self.lbl_time = QLabel("00:00 / 00:00")
        self.lbl_time.setStyleSheet("font-size: 11px; color: #475569;")
        lay.addWidget(self.lbl_time)

        lay.addWidget(QLabel("🔊"))
        self.slider_vol = QSlider(Qt.Orientation.Horizontal)
        self.slider_vol.setRange(0, 100)
        self.slider_vol.setValue(75)
        self.slider_vol.setFixedWidth(72)
        self.slider_vol.valueChanged.connect(self._on_volume_changed)
        lay.addWidget(self.slider_vol)

        if _HAS_QT_MULTIMEDIA:
            try:
                self._audio_out = QAudioOutput(self)
                self._audio_out.setVolume(0.75)
                self._player = QMediaPlayer(self)
                self._player.setAudioOutput(self._audio_out)
                self._player.positionChanged.connect(self._on_pos_changed)
                self._player.durationChanged.connect(self._on_dur_changed)
                self._player.playbackStateChanged.connect(self._on_state_changed)
            except Exception:
                self._player = None
                self._audio_out = None
        if self._player is None:
            self.lbl_track.setText("音频预览不可用（系统无音频设备）")

    def current_path(self) -> str:
        return self._current_path

    def play_file(self, path: str, title: str = "") -> None:
        if not path or not Path(path).is_file():
            return
        if self._player is None:
            try:
                os.startfile(str(path))
            except Exception:
                pass
            return
        self.stop_and_release()
        self._current_path = str(Path(path).resolve())
        self.lbl_track.setText(title or Path(path).name)
        self.lbl_track.setToolTip(self._current_path)
        self._player.setSource(QUrl.fromLocalFile(self._current_path))
        self.btn_play.setEnabled(True)
        self.btn_stop.setEnabled(True)
        self.slider_pos.setEnabled(True)
        self._player.play()

    def toggle_play(self) -> None:
        if self._player is None:
            return
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def stop_and_release(self) -> None:
        """Stop playback and clear source so Windows file locks are immediately released."""
        self._current_path = ""
        if self._player is not None:
            try:
                self._player.stop()
                self._player.setSource(QUrl())
            except Exception:
                pass
        self.btn_play.setText("▶")
        self.btn_play.setEnabled(False)
        self.btn_stop.setEnabled(False)
        self.slider_pos.setRange(0, 0)
        self.slider_pos.setValue(0)
        self.slider_pos.setEnabled(False)
        self.lbl_time.setText("00:00 / 00:00")
        self.lbl_track.setText("未选择试听曲目")

    def _on_volume_changed(self, val: int) -> None:
        if self._audio_out is not None:
            try:
                self._audio_out.setVolume(max(0.0, min(1.0, val / 100.0)))
            except Exception:
                pass

    def _on_pos_changed(self, pos: int) -> None:
        if not self._seeking:
            self.slider_pos.setValue(pos)
        dur = self.slider_pos.maximum()
        self.lbl_time.setText(f"{_fmt_ms(pos)} / {_fmt_ms(dur)}")

    def _on_dur_changed(self, dur: int) -> None:
        self.slider_pos.setRange(0, max(0, dur))
        pos = self._player.position() if self._player else 0
        self.lbl_time.setText(f"{_fmt_ms(pos)} / {_fmt_ms(dur)}")

    def _on_seek_released(self) -> None:
        self._seeking = False
        if self._player is not None:
            self._player.setPosition(self.slider_pos.value())

    def _on_state_changed(self, state) -> None:
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.btn_play.setText("⏸")
        else:
            self.btn_play.setText("▶")


class _TagSelectorWidget(QWidget):
    """Preset tag checkboxes + custom comma-separated tag input."""

    def __init__(self, initial_tags: list[str] | None = None, parent=None):
        super().__init__(parent)
        init_list = normalize_tags(initial_tags)
        init_set = {t.lower() for t in init_list}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self._checks: dict[str, QCheckBox] = {}
        for idx, tg in enumerate(PRESET_BGM_TAGS):
            cb = QCheckBox(tg)
            cb.setChecked(tg.lower() in init_set)
            self._checks[tg] = cb
            (row1 if idx < 4 else row2).addWidget(cb)
        row1.addStretch(1)
        row2.addStretch(1)
        lay.addLayout(row1)
        lay.addLayout(row2)

        preset_low = {p.lower() for p in PRESET_BGM_TAGS}
        custom_tags = [t for t in init_list if t.lower() not in preset_low]
        self.edt_custom = QLineEdit(", ".join(custom_tags))
        self.edt_custom.setPlaceholderText("自定义标签（多个用逗号分隔，例如：西班牙吉他, 结尾口播）")
        lay.addWidget(self.edt_custom)

    def get_tags(self) -> list[str]:
        picked = [tg for tg, cb in self._checks.items() if cb.isChecked()]
        custom = normalize_tags(self.edt_custom.text())
        return normalize_tags(picked + custom)


class BgmTagTitleDialog(QDialog):
    """Dialog for renaming a track and updating its tags on disk."""

    def __init__(self, title: str, tags: list[str] | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("🏷️ 重命名与修改音乐标签")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.edt_title = QLineEdit(title)
        self.edt_title.setPlaceholderText("输入清晰好记的曲名（例如：暖心重逢钢琴弦乐）")
        form.addRow("曲名:", self.edt_title)
        self.tag_sel = _TagSelectorWidget(tags, self)
        form.addRow("分类标签:", self.tag_sel)
        lay.addLayout(form)

        hint = QLabel("提示：保存后会直接把磁盘文件名同步改名为 `[标签1_标签2]_曲名.扩展名`，方便随时跨电脑携带识别。")
        hint.setWordWrap(True)
        hint.setStyleSheet("font-size: 11px; color: #64748B;")
        lay.addWidget(hint)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def result_values(self) -> tuple[str, list[str]]:
        return self.edt_title.text().strip(), self.tag_sel.get_tags()


class BgmTaskEditorDialog(QDialog):
    """Create or edit a Gemini Web pure-music generation task."""

    def __init__(
        self,
        *,
        task: dict | None = None,
        story_projects: list[dict] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle("✨ 编辑 Gemini 纯音乐任务" if task else "✨ 新建 Gemini 纯音乐生成任务")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(8)

        self.edt_title = QLineEdit(str((task or {}).get("title") or ""))
        self.edt_title.setPlaceholderText("例如：街头逆袭暖心钢琴弦乐（生成后直接用此名入库）")
        form.addRow("曲名:", self.edt_title)

        self.tag_sel = _TagSelectorWidget((task or {}).get("tags") or [], self)
        form.addRow("情绪标签:", self.tag_sel)

        self.cmb_project = QComboBox()
        self.cmb_project.addItem("（通用配乐 · 不绑定特定项目）", ("", ""))
        cur_pdir = str((task or {}).get("linked_project_dir") or "").strip()
        cur_pname = str((task or {}).get("linked_project_name") or "").strip()
        sel_idx = 0
        for p in (story_projects or []):
            pname = str(p.get("name") or "").strip()
            pdir = str(p.get("dir") or "").strip()
            if not pname:
                continue
            self.cmb_project.addItem(pname, (pname, pdir))
            if (cur_pdir and pdir and Path(cur_pdir) == Path(pdir)) or (cur_pname and pname == cur_pname):
                sel_idx = self.cmb_project.count() - 1
        self.cmb_project.setCurrentIndex(sel_idx)
        form.addRow("关联故事项目:", self.cmb_project)

        self.txt_prompt = QTextEdit()
        self.txt_prompt.setMinimumHeight(110)
        self.txt_prompt.setPlaceholderText(
            "建议用英文描述曲风、乐器、情绪与节奏（插件会自动选中“纯音乐”模式），例如：\n"
            "Warm emotional cinematic piano and soft cello underscore, gentle nylon-string acoustic guitar, "
            "starting tender and melancholic, building subtly to hopeful uplifting resolution, clean midrange for dialogue, "
            "instrumental only, no vocals, no lyrics, 82 BPM."
        )
        self.txt_prompt.setPlainText(str((task or {}).get("prompt") or ""))
        form.addRow("纯音乐描述词:", self.txt_prompt)
        lay.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _on_accept(self) -> None:
        if not self.txt_prompt.toPlainText().strip():
            QMessageBox.warning(self, "提示", "请填写纯音乐描述词。")
            return
        self.accept()

    def result_data(self) -> dict[str, Any]:
        pname, pdir = self.cmb_project.currentData() or ("", "")
        return {
            "title": self.edt_title.text().strip() or "AI纯音乐配乐",
            "tags": self.tag_sel.get_tags(),
            "prompt": self.txt_prompt.toPlainText().strip(),
            "linked_project_name": pname,
            "linked_project_dir": pdir,
        }


class BgmPickerDialog(QDialog):
    """Reusable dialog for picking and previewing a track from the local BGM library."""

    def __init__(self, bgm_model: BgmLibraryModel, current_path: str = "", parent=None):
        super().__init__(parent)
        self.bgm_model = bgm_model
        self.selected_track: dict[str, Any] | None = None
        self._tracks: list[dict[str, Any]] = []
        self._current_tag: str = "__ALL__"

        self.setWindowTitle("📚 从本地音乐库选择统一配乐")
        self.resize(780, 520)
        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        top = QHBoxLayout()
        self.cmb_tag = QComboBox()
        self.cmb_tag.addItem("全部标签", "__ALL__")
        for tg in self.bgm_model.list_all_tags():
            self.cmb_tag.addItem(tg, tg)
        self.cmb_tag.addItem("未分类", "未分类")
        self.cmb_tag.currentIndexChanged.connect(self._reload_list)
        top.addWidget(QLabel("标签:"))
        top.addWidget(self.cmb_tag)

        self.edt_search = QLineEdit()
        self.edt_search.setPlaceholderText("搜索曲名 / 标签 / 关联项目...")
        self.edt_search.textChanged.connect(self._reload_list)
        top.addWidget(self.edt_search, stretch=1)
        lay.addLayout(top)

        self.tbl = QTableWidget(0, 4)
        self.tbl.setHorizontalHeaderLabels(["曲名", "标签", "时长", "来源 / 关联项目"])
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.cellDoubleClicked.connect(lambda r, _c: self._preview_row(r))
        lay.addWidget(self.tbl, stretch=1)

        self.player_bar = _PreviewPlayerBar(self)
        lay.addWidget(self.player_bar)

        bot = QHBoxLayout()
        btn_prev = QPushButton("▶ 试听选中")
        btn_prev.clicked.connect(lambda: self._preview_row(self.tbl.currentRow()))
        bot.addWidget(btn_prev)
        bot.addStretch(1)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        bot.addWidget(btns)
        lay.addLayout(bot)

        self._reload_list(select_path=current_path)

    def _reload_list(self, _idx=None, *, select_path: str = "") -> None:
        tag = self.cmb_tag.currentData() or "__ALL__"
        q = self.edt_search.text().strip()
        self._tracks = self.bgm_model.scan_tracks(tag_filter=tag, search_text=q)
        self.tbl.setRowCount(len(self._tracks))
        target_row = 0 if self._tracks else -1
        for r, tr in enumerate(self._tracks):
            star = "⭐ " if tr.get("favorite") else ""
            it0 = QTableWidgetItem(f"{star}{tr['title']}")
            it0.setToolTip(tr["path"])
            self.tbl.setItem(r, 0, it0)
            self.tbl.setItem(r, 1, QTableWidgetItem(" · ".join(tr["display_tags"])))
            self.tbl.setItem(r, 2, QTableWidgetItem(_fmt_duration(tr.get("duration_sec"))))
            src_txt = tr.get("linked_project") or ("Gemini 生成" if tr.get("source") == "gemini_web" else "本地文件")
            self.tbl.setItem(r, 3, QTableWidgetItem(src_txt))
            if select_path and os.path.normcase(tr["path"]) == os.path.normcase(select_path):
                target_row = r
        if target_row >= 0:
            self.tbl.selectRow(target_row)

    def _preview_row(self, row: int) -> None:
        if 0 <= row < len(self._tracks):
            tr = self._tracks[row]
            self.player_bar.play_file(tr["path"], tr["title"])

    def _on_ok(self) -> None:
        row = self.tbl.currentRow()
        if row < 0 or row >= len(self._tracks):
            QMessageBox.information(self, "提示", "请先选中一首背景音乐。")
            return
        self.selected_track = self._tracks[row]
        self.player_bar.stop_and_release()
        self.accept()

    def closeEvent(self, event) -> None:
        self.player_bar.stop_and_release()
        super().closeEvent(event)

    def reject(self) -> None:
        self.player_bar.stop_and_release()
        super().reject()


from views.bgm_hosted_mixin import BgmHostedMixin


class BgmLibraryTabWidget(BgmHostedMixin, QWidget):
    """Dedicated sidebar workspace with separate sub-tabs:「📚 配乐库」and「🎵 生成音乐」(Global-Hosted parity)."""

    bgm_library_changed = pyqtSignal()

    def __init__(
        self,
        bgm_model: BgmLibraryModel,
        browser_model,
        plugin_server,
        main_window=None,
        parent=None,
    ):
        super().__init__(parent)
        self.model = bgm_model
        self.browser_model = browser_model
        self.plugin_server = plugin_server
        self.mw = main_window
        self.config_manager = getattr(main_window, "config_manager", None)

        self._tracks: list[dict[str, Any]] = []
        self._tasks: list[dict[str, Any]] = []
        self._active_tag_filter: str = "__ALL__"
        self._tag_buttons: dict[str, QPushButton] = {}

        self._init_hosted_state()
        self._build_ui()
        self._wire_plugin_signals()
        self.refresh_browser_group_combo()
        self.reload_all()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        self.sub_tabs = QTabWidget(self)
        self.sub_tabs.setDocumentMode(True)

        # Sub-tab 0: 📚 配乐库（独立全高本地音乐库）
        lib_page = QWidget()
        lib_root = QVBoxLayout(lib_page)
        lib_root.setContentsMargins(6, 6, 6, 6)
        lib_root.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(6)

        self.lbl_lib_dir = QLabel(str(self.model.library_dir))
        self.lbl_lib_dir.setMaximumWidth(380)
        self.lbl_lib_dir.setToolTip(str(self.model.library_dir))
        self.lbl_lib_dir.setStyleSheet(
            "font-size: 12px; color: #334155; background: #F1F5F9; padding: 4px 8px; border-radius: 5px;"
        )
        top.addWidget(QLabel("📁 音乐库:"))
        top.addWidget(self.lbl_lib_dir)

        btn_pick_dir = QPushButton("选择目录")
        btn_pick_dir.clicked.connect(self._on_pick_library_dir)
        top.addWidget(btn_pick_dir)

        btn_open_dir = QPushButton("📂 打开")
        btn_open_dir.clicked.connect(self._on_open_library_dir)
        top.addWidget(btn_open_dir)

        btn_import = QPushButton("📥 导入音频")
        btn_import.clicked.connect(self._on_import_audio)
        top.addWidget(btn_import)

        btn_refresh = QPushButton("🔄 刷新")
        btn_refresh.clicked.connect(self.reload_all)
        top.addWidget(btn_refresh)
        top.addStretch(1)

        btn_go_gen = QPushButton("🎵 去生成音乐 →")
        btn_go_gen.setStyleSheet(
            "padding: 4px 10px; background: #0D9488; color: white; font-weight: bold; border-radius: 5px;"
        )
        btn_go_gen.clicked.connect(self.switch_to_generate_tab)
        top.addWidget(btn_go_gen)
        lib_root.addLayout(top)

        filter_row = QHBoxLayout()
        self._tag_chips_layout = QHBoxLayout()
        self._tag_chips_layout.setSpacing(5)
        filter_row.addLayout(self._tag_chips_layout, stretch=1)

        self.edt_search = QLineEdit()
        self.edt_search.setMaximumWidth(250)
        self.edt_search.setPlaceholderText("🔍 搜索曲名 / 标签 / 项目...")
        from services.perf_runtime import CoalescedInvoker
        self._search_coalescer = CoalescedInvoker(self.refresh_library_table, delay_ms=100, parent=self)
        self.edt_search.textChanged.connect(lambda _t: self._search_coalescer.schedule())
        filter_row.addWidget(self.edt_search)
        lib_root.addLayout(filter_row)

        self.tbl_tracks = QTableWidget(0, 5)
        self.tbl_tracks.setHorizontalHeaderLabels(["曲名", "标签", "时长", "来源 / 关联项目", "快捷操作"])
        self.tbl_tracks.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_tracks.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_tracks.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_tracks.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_tracks.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_tracks.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_tracks.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_tracks.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.tbl_tracks.setColumnWidth(4, 210)
        self.tbl_tracks.cellDoubleClicked.connect(lambda r, _c: self._play_track_row(r))
        self.tbl_tracks.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tbl_tracks.customContextMenuRequested.connect(self._on_library_context_menu)
        lib_root.addWidget(self.tbl_tracks, stretch=1)

        self.player_bar = _PreviewPlayerBar(self)
        lib_root.addWidget(self.player_bar)

        self.sub_tabs.addTab(lib_page, "📚 配乐库")

        # Sub-tab 1: 🎵 生成音乐（全面对标全局托管）
        gen_page = self._build_generate_subtab()
        self.sub_tabs.addTab(gen_page, "🎵 生成音乐")

        root.addWidget(self.sub_tabs, stretch=1)

    def switch_to_library_tab(self) -> None:
        if hasattr(self, "sub_tabs"):
            self.sub_tabs.setCurrentIndex(0)

    def switch_to_generate_tab(self) -> None:
        if hasattr(self, "sub_tabs"):
            self.sub_tabs.setCurrentIndex(1)

    def _wire_plugin_signals(self) -> None:
        if not self.plugin_server:
            return
        try:
            self.plugin_server.client_connected_signal.connect(self._on_client_connected)
            self.plugin_server.client_updated_signal.connect(self._on_clients_changed)
            self.plugin_server.client_disconnected_signal.connect(self._on_client_disconnected)
            self.plugin_server.hosted_event_signal.connect(self._on_hosted_event)
        except Exception:
            pass

    def refresh_browser_group_combo(self) -> None:
        cur = self.cmb_group.currentData() if self.cmb_group.count() else (
            getattr(self.config_manager, "bgm_browser_group", "Flow Pro分组") if self.config_manager else "Flow Pro分组"
        )
        self.cmb_group.blockSignals(True)
        self.cmb_group.clear()
        groups = list(getattr(self.browser_model, "groups", None) or ["Flow Pro分组", "Flow Ultra分组", "Flow分组", "默认分组"])
        for g in groups:
            self.cmb_group.addItem(g, g)
        idx = self.cmb_group.findData(cur)
        if idx < 0:
            idx = self.cmb_group.findData("Flow Pro分组")
        if idx >= 0:
            self.cmb_group.setCurrentIndex(idx)
        self.cmb_group.blockSignals(False)

    def _on_group_changed(self) -> None:
        grp = str(self.cmb_group.currentData() or "").strip()
        if grp and self.config_manager is not None:
            self.config_manager.bgm_browser_group = grp
            try:
                self.config_manager.save()
            except Exception:
                pass

    def reload_all(self) -> None:
        self.lbl_lib_dir.setText(str(self.model.library_dir))
        self.lbl_lib_dir.setToolTip(str(self.model.library_dir))
        all_tracks = self.model.scan_tracks(force_rescan=True)
        self._rebuild_tag_chips(tracks=all_tracks)
        self.refresh_library_table()
        self.refresh_browsers_table()
        self.refresh_tasks_table()
        self._update_online_badge()

    def _rebuild_tag_chips(self, *, tracks: list[dict] | None = None) -> None:
        while self._tag_chips_layout.count():
            it = self._tag_chips_layout.takeAt(0)
            if it and it.widget():
                it.widget().deleteLater()
        self._tag_buttons.clear()

        tags = ["__ALL__"] + self.model.list_all_tags(tracks=tracks) + ["未分类"]
        for tg in tags:
            label = "全部" if tg == "__ALL__" else tg
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(tg == self._active_tag_filter)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            active = tg == self._active_tag_filter
            btn.setStyleSheet(
                "QPushButton { background: #2563EB; color: white; font-weight: bold; font-size: 11px; padding: 3px 9px; border-radius: 10px; border: none; }"
                if active
                else "QPushButton { background: #E2E8F0; color: #334155; font-size: 11px; padding: 3px 9px; border-radius: 10px; border: none; }"
            )
            btn.clicked.connect(lambda _c=False, t=tg: self._select_tag_filter(t))
            self._tag_chips_layout.addWidget(btn)
            self._tag_buttons[tg] = btn
        self._tag_chips_layout.addStretch(1)

    def _select_tag_filter(self, tag: str) -> None:
        self._active_tag_filter = tag
        if self._tag_buttons:
            active_qss = "QPushButton { background: #2563EB; color: white; font-weight: bold; font-size: 11px; padding: 3px 9px; border-radius: 10px; border: none; }"
            idle_qss = "QPushButton { background: #E2E8F0; color: #334155; font-size: 11px; padding: 3px 9px; border-radius: 10px; border: none; }"
            for tg, btn in self._tag_buttons.items():
                is_active = (tg == self._active_tag_filter)
                btn.blockSignals(True)
                btn.setChecked(is_active)
                btn.blockSignals(False)
                btn.setStyleSheet(active_qss if is_active else idle_qss)
        else:
            self._rebuild_tag_chips()
        self.refresh_library_table()

    def refresh_library_table(self) -> None:
        from views.table_delegates import bulk_table_update
        q = self.edt_search.text().strip() if hasattr(self, "edt_search") else ""
        self._tracks = self.model.scan_tracks(tag_filter=self._active_tag_filter, search_text=q)
        with bulk_table_update(self.tbl_tracks):
            self.tbl_tracks.setRowCount(len(self._tracks))
            for r, tr in enumerate(self._tracks):
                star = "⭐ " if tr.get("favorite") else ""
                it0 = QTableWidgetItem(f"{star}{tr['title']}")
                it0.setToolTip(f"{tr['filename']}\n{tr['path']}")
                self.tbl_tracks.setItem(r, 0, it0)
                self.tbl_tracks.setItem(r, 1, QTableWidgetItem(" · ".join(tr["display_tags"])))
                self.tbl_tracks.setItem(r, 2, QTableWidgetItem(_fmt_duration(tr.get("duration_sec"))))
                src_txt = tr.get("linked_project") or ("Gemini 生成" if tr.get("source") == "gemini_web" else "本地音乐")
                it3 = QTableWidgetItem(src_txt)
                if tr.get("prompt"):
                    it3.setToolTip(tr["prompt"])
                self.tbl_tracks.setItem(r, 3, it3)

                ops = QWidget()
                hl = QHBoxLayout(ops)
                hl.setContentsMargins(4, 2, 4, 2)
                hl.setSpacing(4)
                b_play = QPushButton("▶ 试听")
                b_play.clicked.connect(lambda _c=False, p=tr["path"], t=tr["title"]: self.player_bar.play_file(p, t))
                b_tag = QPushButton("🏷️ 改标签")
                b_tag.clicked.connect(lambda _c=False, track=tr: self._on_retag_track(track))
                b_del = QPushButton("🗑️")
                b_del.setToolTip("移入回收站")
                b_del.clicked.connect(lambda _c=False, track=tr: self._on_delete_track(track))
                hl.addWidget(b_play)
                hl.addWidget(b_tag)
                hl.addWidget(b_del)
                self.tbl_tracks.setCellWidget(r, 4, ops)

    # ── Library Actions ───────────────────────────────────────────────────────

    def _play_track_row(self, row: int) -> None:
        if 0 <= row < len(self._tracks):
            tr = self._tracks[row]
            self.player_bar.play_file(tr["path"], tr["title"])

    def _on_pick_library_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择本地音乐库文件夹", str(self.model.library_dir))
        if not chosen:
            return
        self.player_bar.stop_and_release()
        self.model.set_library_dir(chosen)
        if self.config_manager is not None:
            self.config_manager.bgm_library_dir = str(self.model.library_dir)
            try:
                self.config_manager.save()
            except Exception:
                pass
        self.reload_all()
        self.bgm_library_changed.emit()

    def _on_open_library_dir(self) -> None:
        d = self.model.library_dir
        d.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(d))
        else:
            subprocess.Popen(["xdg-open", str(d)])

    def _on_import_audio(self) -> None:
        exts = " ".join(f"*{e}" for e in sorted(AUDIO_EXTENSIONS))
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "导入外部音频到本地音乐库",
            str(Path.home()),
            f"音频文件 ({exts})",
        )
        if not files:
            return
        for f in files:
            try:
                self.model.import_audio_file(f)
            except Exception as exc:
                QMessageBox.warning(self, "导入失败", f"{Path(f).name}: {exc}")
        self.reload_all()
        self.bgm_library_changed.emit()

    def _on_retag_track(self, track: dict[str, Any]) -> None:
        dlg = BgmTagTitleDialog(track["title"], track.get("tags") or [], self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new_title, new_tags = dlg.result_values()
        if not new_title:
            return
        if self.player_bar.current_path() and os.path.normcase(self.player_bar.current_path()) == os.path.normcase(track["path"]):
            self.player_bar.stop_and_release()
        try:
            self.model.rename_and_retag_track(track["path"], new_title, new_tags)
        except Exception as exc:
            QMessageBox.warning(self, "重命名失败", str(exc))
            return
        self.reload_all()
        self.bgm_library_changed.emit()

    def _on_delete_track(self, track: dict[str, Any]) -> None:
        ok = QMessageBox.question(
            self,
            "确认移入回收站",
            f"确定将「{track['title']}」移入音乐库回收站目录吗？",
        )
        if ok != QMessageBox.StandardButton.Yes:
            return
        if self.player_bar.current_path() and os.path.normcase(self.player_bar.current_path()) == os.path.normcase(track["path"]):
            self.player_bar.stop_and_release()
        try:
            self.model.delete_track(track["path"])
        except Exception as exc:
            QMessageBox.warning(self, "删除失败", str(exc))
            return
        self.reload_all()
        self.bgm_library_changed.emit()

    def _on_library_context_menu(self, pos) -> None:
        row = self.tbl_tracks.rowAt(pos.y())
        if row < 0 or row >= len(self._tracks):
            return
        tr = self._tracks[row]
        menu = QMenu(self)
        act_play = menu.addAction("▶ 试听")
        act_star = menu.addAction("取消收藏" if tr.get("favorite") else "⭐ 收藏置顶")
        act_tag = menu.addAction("🏷️ 重命名 / 改标签")
        act_open = menu.addAction("📂 定位本地文件")
        act_del = menu.addAction("🗑️ 移入回收站")
        act = menu.exec(self.tbl_tracks.viewport().mapToGlobal(pos))
        if act == act_play:
            self.player_bar.play_file(tr["path"], tr["title"])
        elif act == act_star:
            self.model.toggle_favorite(tr["path"])
            self.refresh_library_table()
        elif act == act_tag:
            self._on_retag_track(tr)
        elif act == act_open and sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", str(Path(tr["path"]).resolve())])
        elif act == act_del:
            self._on_delete_track(tr)

    # ── Task Queue Actions ────────────────────────────────────────────────────

    def _list_story_projects_for_picker(self) -> list[dict]:
        if self.mw is not None:
            sv = self.mw._get_loaded_tab("story_video") if hasattr(self.mw, "_get_loaded_tab") else None
            if sv is not None and getattr(sv, "story_projects", None):
                return list(sv.story_projects)
        root_dir = str(getattr(self.config_manager, "story_root_dir", "") or "").strip() if self.config_manager else ""
        if root_dir and Path(root_dir).is_dir():
            try:
                from models.story_project_model import scan_story_root
                return scan_story_root(Path(root_dir))
            except Exception:
                pass
        return []

    def _on_new_task(self) -> None:
        dlg = BgmTaskEditorDialog(story_projects=self._list_story_projects_for_picker(), parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.model.add_tasks([dlg.result_data()])
        self.refresh_tasks_table()

    def _on_edit_task_row(self, row: int) -> None:
        if row < 0 or row >= len(self._tasks):
            return
        t = self._tasks[row]
        dlg = BgmTaskEditorDialog(task=t, story_projects=self._list_story_projects_for_picker(), parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        d = dlg.result_data()
        self.model.update_task(
            t["task_id"],
            title=d["title"],
            tags=d["tags"],
            prompt=d["prompt"],
            linked_project_name=d["linked_project_name"],
            linked_project_dir=d["linked_project_dir"],
        )
        self.refresh_tasks_table()

    def _on_retry_failed_tasks(self) -> None:
        failed_ids = [
            str(t.get("task_id") or "")
            for t in self.model.list_tasks(status="failed")
            if t.get("task_id")
        ]
        n = self.model.reset_failed_or_running_tasks(include_running=False)
        if n > 0:
            for tid in failed_ids:
                self._task_retry_counts.pop(tid, None)
                self._task_startup_requeues.pop(tid, None)
                self._task_retry_after.pop(tid, None)
                self._task_tried_clients.pop(tid, None)
            self.refresh_tasks_table()
            if self._running_batch_id:
                self._schedule_dispatch(200)

    def _on_delete_selected_tasks(self) -> None:
        rows = sorted({idx.row() for idx in self.tbl_tasks.selectedIndexes()})
        ids = [self._tasks[r]["task_id"] for r in rows if 0 <= r < len(self._tasks)]
        if not ids:
            return
        self.model.delete_tasks(ids)
        for tid in ids:
            self._task_assigned_cid.pop(tid, None)
        self.refresh_tasks_table()
        self.refresh_browsers_table()
