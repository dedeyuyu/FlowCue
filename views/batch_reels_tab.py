# -*- coding: utf-8 -*-
import os
import sys
import json
import secrets
import socket
import ctypes
from ctypes import wintypes
import subprocess
from pathlib import Path
import requests
from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QMessageBox, QFrame, QStackedWidget, QCheckBox, QDialog,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView
)
from PyQt6.QtCore import Qt, QTimer, QThread, pyqtSignal, QObject, QEvent, QSocketNotifier, QUrl
from PyQt6.QtGui import QWindow, QDesktopServices, QColor


def _pick_free_port(preferred: int = 0) -> int:
    if preferred > 0:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", preferred))
                return preferred
        except OSError:
            pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _ReelsControlWorker(QThread):
    """后台发送 HTTP 控制指令给 reels_electron_bootstrap.js，避免阻塞 PyQt 主线程"""
    finished_signal = pyqtSignal(str, bool, dict, str)

    def __init__(self, ctrl_port: int, action: str, method: str = "POST", endpoint: str = "/status", payload: dict = None, parent=None, ctrl_token: str = "", timeout_s: float | None = None):
        super().__init__(parent)
        self.ctrl_port = ctrl_port
        self.action = action
        self.method = method.upper()
        self.endpoint = endpoint
        self.payload = payload or {}
        self.ctrl_token = str(ctrl_token or "")
        self.timeout_s = float(timeout_s) if timeout_s is not None else (3.0 if self.method == "GET" else 30.0)

    def run(self):
        url = f"http://127.0.0.1:{self.ctrl_port}{self.endpoint}"
        headers = {"X-FlowCue-Ctrl-Token": self.ctrl_token} if self.ctrl_token else {}
        try:
            if self.method == "GET":
                resp = requests.get(url, headers=headers, timeout=self.timeout_s)
            else:
                resp = requests.post(url, json=self.payload, headers=headers, timeout=self.timeout_s)
            data = resp.json() if resp.content else {}
            ok = resp.status_code == 200 and data.get("ok", False)
            self.finished_signal.emit(self.action, ok, data, "" if ok else data.get("error", f"HTTP {resp.status_code}"))
        except Exception as e:
            self.finished_signal.emit(self.action, False, {}, str(e))


class BatchReelsTabWidget(QWidget):
    """
    🎬 批量Reels 完整工作台（零删减集成 VideoKit 批量Reels 全部功能，并与 FlowCue 深度联动）：
    - 80+ 字幕样式参数、18+ 逐字/逐词动画预设、字体管理与 Google Fonts
    - 6 类媒体卡片/覆层（文字卡片 textcard、纯色蒙版 solid_mask、贴纸图片 image、画中画视频 video、自由文本 text、滚动字幕 scroll）
    - B-Roll 插入素材轨 (insertClips)、可视化多轨时间线编辑器、预设/模板管理、多模板矩阵导出、WYSIWYG/硬件加速导出
    - 支持单条或批量从 FlowCue「🎬 视频与文案比对」导入已合并拼接的成片 + SRT + 逐词精确时间轴
    """

    VIDEOKIT_ROOT = ""

    def __init__(self, storage_manager=None, config_manager=None, parent=None):
        super().__init__(parent)
        self.storage_manager = storage_manager
        self.config_manager = config_manager
        self.electron_proc = None
        self.vite_port = 0
        self.ctrl_port = 0
        self.ctrl_token = ""
        self.focus_udp_port = 0
        self._focus_udp_sock = None
        self._focus_notifier = None
        self.embedded_hwnd = 0
        self._ready_hwnd = 0
        self._poll_in_flight = False
        self.embedded_qwindow = None
        self.embedded_container = None
        self.is_docked = True
        self._engine_ready = False
        self._pending_tasks = []
        self._pending_batch_tasks = []
        self._active_workers = []
        self._saved_win_style = None
        self._attached_tid = 0
        self._found_found_items = []
        self._last_auto_configure_plan = None
        self._auto_configure_silent = False

        self._setup_focus_udp_listener()
        self._init_ui()

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(350)
        self._poll_timer.timeout.connect(self._poll_engine_status)

        app = QApplication.instance()
        if app:
            app.installEventFilter(self)

    def _setup_focus_udp_listener(self):
        """建立毫秒级本地 UDP 通道，当用户在嵌入的 Electron 内点击输入框时，立即切换 Win32 键盘焦点到 Chromium"""
        try:
            self._focus_udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._focus_udp_sock.bind(("127.0.0.1", 0))
            self._focus_udp_sock.setblocking(False)
            self.focus_udp_port = int(self._focus_udp_sock.getsockname()[1])
            self._focus_notifier = QSocketNotifier(
                self._focus_udp_sock.fileno(),
                QSocketNotifier.Type.Read,
                self
            )
            self._focus_notifier.activated.connect(self._on_focus_udp_packet)
        except Exception as e:
            print(f"[BatchReelsTab] UDP focus listener warning: {e}")

    def _on_focus_udp_packet(self):
        if not self._focus_udp_sock:
            return
        try:
            while True:
                data, _ = self._focus_udp_sock.recvfrom(64)
                if not data:
                    break
        except BlockingIOError:
            pass
        except Exception:
            pass
        self.focus_embedded_electron_hwnd()

    def _find_chromium_render_hwnd(self, parent_hwnd: int) -> int:
        """枚举 Electron BrowserWindow 下的子窗口，定位真正接收键盘输入的 Chrome_RenderWidgetHostHWND"""
        if not parent_hwnd or sys.platform != "win32":
            return parent_hwnd
        user32 = ctypes.windll.user32
        found = [0]
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _enum_cb(hwnd, _lparam):
            buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, buf, 128)
            cls_name = buf.value or ""
            if "Chrome_RenderWidgetHostHWND" in cls_name:
                found[0] = int(hwnd)
                return False
            if found[0] == 0 and "Intermediate D3D Window" not in cls_name:
                found[0] = int(hwnd)
            return True

        try:
            user32.EnumChildWindows(wintypes.HWND(parent_hwnd), WNDENUMPROC(_enum_cb), 0)
        except Exception:
            pass
        return found[0] if found[0] else parent_hwnd

    def focus_embedded_electron_hwnd(self):
        """将 Win32 键盘焦点赋予嵌入式的 Electron Chromium 渲染窗口（解决有竖杠但无法打字/Ctrl+V的问题）"""
        if sys.platform != "win32" or not self.embedded_hwnd or not self.is_docked:
            return
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            qt_tid = kernel32.GetCurrentThreadId()
            elec_tid = user32.GetWindowThreadProcessId(wintypes.HWND(self.embedded_hwnd), None)
            if elec_tid and elec_tid != qt_tid:
                user32.AttachThreadInput(elec_tid, qt_tid, True)
                user32.AttachThreadInput(qt_tid, elec_tid, True)
                self._attached_tid = elec_tid

            target_hwnd = self._find_chromium_render_hwnd(self.embedded_hwnd)
            if target_hwnd and elec_tid and elec_tid != qt_tid:
                child_tid = user32.GetWindowThreadProcessId(wintypes.HWND(target_hwnd), None)
                if child_tid and child_tid != qt_tid:
                    user32.AttachThreadInput(child_tid, qt_tid, True)
                    user32.AttachThreadInput(qt_tid, child_tid, True)

            user32.SetFocus(wintypes.HWND(target_hwnd or self.embedded_hwnd))
        except Exception as e:
            print(f"[BatchReelsTab] focus_embedded_electron_hwnd warning: {e}")

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        """当用户点击 FlowCue 自身界面（非嵌入的 Electron 容器）时，将 Win32 键盘焦点归还给 PyQt 主窗口"""
        if not self.embedded_hwnd or not self.is_docked or not self.isVisible():
            return False
        if event.type() == QEvent.Type.MouseButtonPress and sys.platform == "win32":
            if isinstance(obj, QWidget):
                if self.embedded_container is not None:
                    if obj is self.embedded_container or self.embedded_container.isAncestorOf(obj):
                        QTimer.singleShot(10, self.focus_embedded_electron_hwnd)
                        return super().eventFilter(obj, event)
                try:
                    top_win = self.window()
                    if top_win and top_win.isAncestorOf(obj):
                        user32 = ctypes.windll.user32
                        user32.SetFocus(wintypes.HWND(int(top_win.winId())))
                except Exception:
                    pass
        return super().eventFilter(obj, event)

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        # 顶部 FlowCue <-> 批量Reels 联动工具栏（双精简行，兼容 1K 窄屏）
        top_bar = QFrame()
        top_bar.setStyleSheet(
            "QFrame { background-color: #FFFDF9; border: 1px solid #E6CCB2; border-radius: 8px; }"
        )
        top_vbox = QVBoxLayout(top_bar)
        top_vbox.setContentsMargins(8, 4, 8, 4)
        top_vbox.setSpacing(4)

        row1 = QHBoxLayout()
        row1.setSpacing(5)
        self.status_badge = QLabel("⚪ 引擎待命")
        self.status_badge.setToolTip("批量Reels 引擎待命（切换到此标签页自动启动）")
        self.status_badge.setMaximumWidth(180)
        self.status_badge.setStyleSheet(
            "font-size: 12px; font-weight: bold; color: #7F4F24; padding: 3px 8px; "
            "background: #EDE0D4; border-radius: 4px; border: none;"
        )
        row1.addWidget(self.status_badge)

        lbl_import = QLabel("成片:")
        lbl_import.setStyleSheet("font-size: 12px; font-weight: bold; color: #5C3D2E; border: none;")
        row1.addWidget(lbl_import)

        self.merged_project_combo = QComboBox()
        self.merged_project_combo.setMinimumWidth(140)
        self.merged_project_combo.setMaximumWidth(260)
        self.merged_project_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.merged_project_combo.setMinimumContentsLength(10)
        self.merged_project_combo.setStyleSheet(
            "QComboBox { padding: 4px 8px; border: 1px solid #D4A373; border-radius: 4px; background: #FFFFFF; font-size: 12px; color: #5D4037; }"
        )
        row1.addWidget(self.merged_project_combo)

        btn_refresh_projects = QPushButton("🔄")
        btn_refresh_projects.setToolTip("刷新 FlowCue 中已生成合并成片的项目列表")
        btn_refresh_projects.setFixedWidth(28)
        btn_refresh_projects.setStyleSheet(
            "QPushButton { background: #EDE0D4; color: #5C3D2E; border: 1px solid #D4A373; border-radius: 4px; padding: 4px; font-weight: bold; }"
            "QPushButton:hover { background: #E6CCB2; }"
        )
        btn_refresh_projects.clicked.connect(self.refresh_merged_projects_list)
        row1.addWidget(btn_refresh_projects)

        self.btn_import_merged = QPushButton("📥 导入选中")
        self.btn_import_merged.setToolTip("将下拉框选中的 FlowCue 成片 (.mp4) + 字幕 (.srt) + 逐词时间轴加入批量Reels")
        self.btn_import_merged.setStyleSheet(
            "QPushButton { background-color: #6C5CE7; color: white; font-weight: bold; font-size: 12px; padding: 4px 9px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background-color: #5A4AD1; }"
        )
        self.btn_import_merged.clicked.connect(self._on_import_selected_merged_project)
        row1.addWidget(self.btn_import_merged)

        self.btn_import_all_merged = QPushButton("📚 导入全部")
        self.btn_import_all_merged.setToolTip("将下拉列表中所有已合成的成片一键全部送入批量Reels")
        self.btn_import_all_merged.setStyleSheet(
            "QPushButton { background-color: #0984E3; color: white; font-weight: bold; font-size: 12px; padding: 4px 9px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background-color: #0770C2; }"
        )
        self.btn_import_all_merged.clicked.connect(self._on_import_all_merged_projects)
        row1.addWidget(self.btn_import_all_merged)

        self.btn_clear_all_tasks = QPushButton("🗑️ 清空")
        self.btn_clear_all_tasks.setToolTip("一键清空当前批量Reels中的所有任务（不会删除本地成片文件；重新执行批量拼接或点击导入可随时再次载入）")
        self.btn_clear_all_tasks.setStyleSheet(
            "QPushButton { background-color: #EF4444; color: white; font-weight: bold; font-size: 12px; padding: 4px 9px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background-color: #DC2626; }"
        )
        self.btn_clear_all_tasks.clicked.connect(self._on_clear_all_reels_tasks)
        row1.addWidget(self.btn_clear_all_tasks)

        row1.addStretch()

        self.btn_dock_toggle = QPushButton("🗖 弹出窗口")
        self.btn_dock_toggle.setToolTip("将批量Reels弹出为独立大窗口（适合双屏精调字幕与时间线），或重新嵌回此标签页")
        self.btn_dock_toggle.setStyleSheet(
            "QPushButton { background: #2A9D8F; color: white; font-size: 12px; font-weight: bold; padding: 4px 9px; border-radius: 4px; border: none; }"
            "QPushButton:hover { background: #21867A; }"
        )
        self.btn_dock_toggle.clicked.connect(self._toggle_dock_mode)
        row1.addWidget(self.btn_dock_toggle)

        self.btn_restart = QPushButton("🔄 重启")
        self.btn_restart.setToolTip("重新启动批量Reels渲染引擎")
        self.btn_restart.setStyleSheet(
            "QPushButton { background: #E76F51; color: white; font-size: 12px; font-weight: bold; padding: 4px 9px; border-radius: 4px; border: none; }"
            "QPushButton:hover { background: #D65A3F; }"
        )
        self.btn_restart.clicked.connect(self.restart_engine)
        row1.addWidget(self.btn_restart)
        top_vbox.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(5)

        # 导出自动调速开关（不超过3分钟 / ≤2分58秒，SRT同步）
        self.chk_limit_3min = QCheckBox("⏱️ 自动调速 ≤2分58秒 (SRT同步)")
        self.chk_limit_3min.setChecked(True)
        self.chk_limit_3min.setToolTip(
            "勾选后：\n"
            "• 若成片时长 ≤ 2分58秒 (178秒)：保持 1.0x 原速导出；\n"
            "• 若成片时长 > 2分58秒：导出前自动计算倍速将视频压缩至 ≤2分58秒（如 2分57.5秒），\n"
            "  且所有核对好的 SRT 字幕与逐词卡拉OK时间轴也会按完全相同的倍率同步加速，绝不串行！"
        )
        self.chk_limit_3min.setStyleSheet(
            "QCheckBox { font-size: 12px; font-weight: bold; color: #047857; background: #ECFDF5; "
            "border: 1px solid #10B981; border-radius: 5px; padding: 3px 8px; }"
            "QCheckBox:hover { background: #D1FAE5; }"
        )
        self.chk_limit_3min.toggled.connect(self._on_toggle_limit_3min)
        row2.addWidget(self.chk_limit_3min)

        self.chk_slim_mode = QCheckBox("✨ 精简模式")
        self.chk_slim_mode.setChecked(True)
        self.chk_slim_mode.setToolTip(
            "开启 FlowCue 精简纯净模式：\n"
            "• 隐藏未使用的模块：大量制作、文案拼接、模板库、加载自动剪辑批量工程\n"
            "• 隐藏批量表格无用列与批量参数：前置Hook、背景片段池/剪辑、全部内容视频列与设置\n"
            "• 100% 完整保留：人声-断行文案、人声-SRT字幕、一键对齐/并发对齐字幕、背景时长/音量/缩放、字幕预设、覆层预设与导出"
        )
        self.chk_slim_mode.setStyleSheet(
            "QCheckBox { font-size: 12px; font-weight: bold; color: #1D4ED8; background: #EFF6FF; "
            "border: 1px solid #60A5FA; border-radius: 5px; padding: 3px 8px; }"
            "QCheckBox:hover { background: #DBEAFE; }"
        )
        self.chk_slim_mode.toggled.connect(self._on_toggle_slim_mode)
        row2.addWidget(self.chk_slim_mode)

        self.btn_toggle_cards_drawer = QPushButton("🎴 卡片台")
        self.btn_toggle_cards_drawer.setCheckable(True)
        self.btn_toggle_cards_drawer.setChecked(False)
        self.btn_toggle_cards_drawer.setToolTip(
            "展开/收起 FlowCue 原生「标题卡片(Canva AI) & 电话卡片(本地匹配)」管理台：\n"
            "• 直接查看/编辑每个任务的标题与备注、电话卡片名称\n"
            "• 一键将任务送入全局 AI 队列设计透明 PNG 标题卡\n"
            "• 自动按标题文案计算开头时长 (0~Xs) 与电话卡时长 (30s~片尾)"
        )
        self.btn_toggle_cards_drawer.setStyleSheet(
            "QPushButton { background: #D97706; color: white; font-size: 12px; font-weight: bold; padding: 4px 9px; border-radius: 4px; border: none; }"
            "QPushButton:hover { background: #B45309; }"
            "QPushButton:checked { background: #92400E; }"
        )
        self.btn_toggle_cards_drawer.toggled.connect(self._on_toggle_cards_drawer)
        row2.addWidget(self.btn_toggle_cards_drawer)

        self.btn_auto_configure = QPushButton("⚡ 一键自动配装")
        self.btn_auto_configure.setToolTip(
            "纯软件本地一键自动配装当前队列全部任务（0 Token · 秒级完成）：\n"
            "1. 按任务前缀「某某-某某」自动匹配并应用字幕预设；\n"
            "2. 从「标题卡片目录\\今天日期」导入透明 PNG 标题卡（同名按顺序选 名 / 名 2 / 名 3），自动对齐 0s→标题说完秒数；\n"
            "3. 自动隐藏/删掉开头 0s~标题结束秒 的字幕，避免与标题卡重叠（不破坏磁盘原 SRT，可随时一键恢复）；\n"
            "4. 从「电话卡片目录」（无日期夹）按任务名匹配电话卡（同人物直接复用），固定 30s→片尾。"
        )
        self.btn_auto_configure.setStyleSheet(
            "QPushButton { background: #059669; color: white; font-size: 12px; font-weight: bold; padding: 4px 10px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background: #047857; }"
            "QPushButton:disabled { background: #9CA3AF; }"
        )
        self.btn_auto_configure.clicked.connect(self.run_one_click_auto_configure)
        row2.addWidget(self.btn_auto_configure)

        self.btn_random_subtitle = QPushButton("🎲 随机字幕")
        self.btn_random_subtitle.setToolTip(
            "创建/管理字幕样式组合（可选 7/8/9/10+ 个常用样式），一键平均随机分配到当前已勾选的任务上（不勾选不分配，仅修改字幕样式）"
        )
        self.btn_random_subtitle.setStyleSheet(
            "QPushButton { background: #7C3AED; color: white; font-size: 12px; font-weight: bold; padding: 4px 10px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background: #6D28D9; }"
        )
        self.btn_random_subtitle.clicked.connect(self.open_random_subtitle_assign_modal)
        row2.addWidget(self.btn_random_subtitle)

        self.btn_restore_subtitles = QPushButton("↩️ 恢复开头字幕")
        self.btn_restore_subtitles.setToolTip("一键还原「⚡ 一键自动配装」隐藏/删掉的开头 0s~标题结束秒 字幕")
        self.btn_restore_subtitles.setStyleSheet(
            "QPushButton { background: #FEF3C7; color: #92400E; font-size: 11px; font-weight: bold; padding: 4px 8px; border-radius: 4px; border: 1px solid #F59E0B; }"
            "QPushButton:hover { background: #FDE68A; }"
        )
        self.btn_restore_subtitles.clicked.connect(self.restore_trimmed_opening_subtitles)
        row2.addWidget(self.btn_restore_subtitles)

        row2.addStretch()

        self.btn_export_titles_presets = QPushButton("📤 导出标题/预设")
        self.btn_export_titles_presets.setToolTip(
            "批量导出各任务的【标题（导出命名/覆层标题）】与【覆层预设名称】\n"
            "• 支持一键复制为两列 TSV 直接粘贴到 Excel / 飞书表格\n"
            "• 支持单独复制标题整列、单独复制覆层预设整列，或保存为 .tsv/.txt/.csv 文件"
        )
        self.btn_export_titles_presets.setStyleSheet(
            "QPushButton { background: #4F46E5; color: white; font-size: 12px; font-weight: bold; padding: 4px 9px; border-radius: 4px; border: none; }"
            "QPushButton:hover { background: #4338CA; }"
        )
        self.btn_export_titles_presets.clicked.connect(
            lambda: self._send_ctrl_command("open_export_titles_presets", "POST", "/open-export-titles-presets")
        )
        row2.addWidget(self.btn_export_titles_presets)

        self.btn_preset_dir = QPushButton("📂 预设目录")
        self.btn_preset_dir.setToolTip(
            "查看字幕预设与覆层预设的永久存放目录（自动双备份，软件更新绝不丢失）：\n"
            "• 主目录: %APPDATA%\\videokit\\videokit-presets\\local-storage-presets.json\n"
            "• 自动备份: %APPDATA%\\FlowCue\\reels-presets-backup\\local-storage-presets.json"
        )
        self.btn_preset_dir.setStyleSheet(
            "QPushButton { background: #EDE0D4; color: #5C3D2E; font-size: 12px; font-weight: bold; padding: 4px 9px; border-radius: 4px; border: 1px solid #D4A373; }"
            "QPushButton:hover { background: #E6CCB2; }"
        )
        self.btn_preset_dir.clicked.connect(self._open_presets_directory)
        row2.addWidget(self.btn_preset_dir)

        self.btn_fit_canvas = QPushButton("📐 适应画布")
        self.btn_fit_canvas.setToolTip("让 9:16 预览画布自动居中适应当前窗口大小")
        self.btn_fit_canvas.setStyleSheet(
            "QPushButton { background: #EDE0D4; color: #5C3D2E; font-size: 12px; font-weight: bold; padding: 4px 9px; border-radius: 4px; border: 1px solid #D4A373; }"
            "QPushButton:hover { background: #E6CCB2; }"
        )
        self.btn_fit_canvas.clicked.connect(lambda: self._send_ctrl_command("fit", "POST", "/fit-preview"))
        row2.addWidget(self.btn_fit_canvas)

        self.btn_toggle_nav = QPushButton("🧭 导航栏")
        self.btn_toggle_nav.setToolTip("切换纯净「批量Reels」模式与完整 VideoKit 顶部标签栏（含设置、TTS、SRT工具等）")
        self.btn_toggle_nav.setStyleSheet(
            "QPushButton { background: #EDE0D4; color: #5C3D2E; font-size: 12px; font-weight: bold; padding: 4px 9px; border-radius: 4px; border: 1px solid #D4A373; }"
            "QPushButton:hover { background: #E6CCB2; }"
        )
        self.btn_toggle_nav.clicked.connect(lambda: self._send_ctrl_command("toggle_header", "POST", "/toggle-header"))
        row2.addWidget(self.btn_toggle_nav)
        top_vbox.addLayout(row2)

        layout.addWidget(top_bar)

        # FlowCue 原生卡片与 AI 标题管理抽屉（可折叠，零卡顿管理 Canva 标题卡与本地电话卡）
        self.cards_drawer_frame = QFrame()
        self.cards_drawer_frame.setStyleSheet(
            "QFrame { background-color: #FFFDF9; border: 1px solid #F59E0B; border-radius: 8px; }"
        )
        cards_lay = QVBoxLayout(self.cards_drawer_frame)
        cards_lay.setContentsMargins(8, 6, 8, 6)
        cards_lay.setSpacing(6)

        cards_bar = QHBoxLayout()
        cards_bar.setSpacing(6)
        lbl_cards_hdr = QLabel("🎴 原生卡片台（透明 PNG 标题卡 0→标题结束秒 | 本地电话卡 30s→片尾）")
        lbl_cards_hdr.setStyleSheet("font-size: 12px; font-weight: bold; color: #92400E; border: none;")
        cards_bar.addWidget(lbl_cards_hdr)
        cards_bar.addStretch()

        self.btn_ai_design_cards = QPushButton("🎨 AI设计选中标题卡")
        self.btn_ai_design_cards.setStyleSheet(
            "QPushButton { background: #D97706; color: white; font-size: 12px; font-weight: bold; padding: 4px 10px; border-radius: 4px; border: none; }"
            "QPushButton:hover { background: #B45309; }"
        )
        self.btn_ai_design_cards.setToolTip("将下方勾选且填写了标题与备注的任务送入全局 AI 队列，按 Canva 技能设计透明 PNG 标题卡片")
        self.btn_ai_design_cards.clicked.connect(self.enqueue_ai_design_title_cards_for_checked)
        cards_bar.addWidget(self.btn_ai_design_cards)

        self.btn_push_cards_live = QPushButton("✨ 推送卡片到当前队列")
        self.btn_push_cards_live.setStyleSheet(
            "QPushButton { background: #0D9488; color: white; font-size: 12px; font-weight: bold; padding: 4px 10px; border-radius: 4px; border: none; }"
            "QPushButton:hover { background: #0F766E; }"
        )
        self.btn_push_cards_live.setToolTip("将就绪的标题卡片与电话卡片直接注入到批量Reels当前已载入的对应任务时间轴中")
        self.btn_push_cards_live.clicked.connect(self.push_ready_cards_to_running_reels)
        cards_bar.addWidget(self.btn_push_cards_live)

        btn_refresh_cards = QPushButton("🔄 刷新匹配")
        btn_refresh_cards.setStyleSheet(
            "QPushButton { background: #EDE0D4; color: #5C3D2E; font-size: 12px; font-weight: bold; padding: 4px 8px; border-radius: 4px; border: 1px solid #D4A373; }"
        )
        btn_refresh_cards.clicked.connect(self.refresh_merged_projects_list)
        cards_bar.addWidget(btn_refresh_cards)

        btn_card_paths = QPushButton("⚙️ 卡片目录")
        btn_card_paths.setStyleSheet(
            "QPushButton { background: #475569; color: white; font-size: 12px; font-weight: bold; padding: 4px 8px; border-radius: 4px; border: none; }"
        )
        btn_card_paths.setToolTip("打开「统一设置 -> 目录路径」配置标题卡片目录与电话卡片目录")
        btn_card_paths.clicked.connect(self._open_card_paths_settings)
        cards_bar.addWidget(btn_card_paths)
        cards_lay.addLayout(cards_bar)

        self._suppress_cards_table_edit = False
        self.tbl_reels_cards = QTableWidget(0, 5)
        self.tbl_reels_cards.setHorizontalHeaderLabels([
            "项目 / 时长", "🏷️ 标题与备注 (双击可改)", "🖼️ 标题卡片 (自动时长)", "📞 电话卡片名 (双击可改)", "📞 电话卡状态 (30s→片尾)"
        ])
        self.tbl_reels_cards.setMaximumHeight(185)
        self.tbl_reels_cards.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_reels_cards.verticalHeader().setVisible(False)
        hdr = self.tbl_reels_cards.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tbl_reels_cards.setColumnWidth(0, 185)
        self.tbl_reels_cards.setColumnWidth(2, 175)
        self.tbl_reels_cards.setColumnWidth(3, 145)
        self.tbl_reels_cards.setColumnWidth(4, 155)
        self.tbl_reels_cards.itemChanged.connect(self._on_reels_card_cell_edited)
        cards_lay.addWidget(self.tbl_reels_cards)

        self.cards_drawer_frame.setVisible(False)
        layout.addWidget(self.cards_drawer_frame)

        # 主工作区 Stack（加载中提示页 vs 嵌入式原生窗口容器）
        self.stack = QStackedWidget()
        self.placeholder_page = QWidget()
        ph_layout = QVBoxLayout(self.placeholder_page)
        ph_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.placeholder_label = QLabel(
            "🎬 正在启动「批量Reels」全功能渲染引擎...\n\n"
            "包含：80+ 动态字幕样式与预设 · 18+ 逐词/逐字动画 · 6大类媒体卡片与覆层 · B-Roll 插入素材轨 · 多轨时间线精修 · 硬件加速/WYSIWYG导出"
        )
        self.placeholder_label.setWordWrap(True)
        self.placeholder_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.placeholder_label.setStyleSheet(
            "font-size: 14px; font-weight: bold; color: #7F4F24; background: #FFF8F0; "
            "border: 2px dashed #D4A373; border-radius: 12px; padding: 40px;"
        )
        ph_layout.addWidget(self.placeholder_label)

        self.btn_install_runtime = QPushButton("⬇️ 一键自动配置运行环境")
        self.btn_install_runtime.setToolTip("一键自动下载并配置运行环境（仅首次使用需安装一次）")
        self.btn_install_runtime.setStyleSheet(
            "QPushButton { background-color: #10B981; color: white; font-size: 14px; font-weight: bold; "
            "padding: 10px 24px; border-radius: 8px; border: none; margin-top: 12px; }"
            "QPushButton:hover { background-color: #059669; }"
        )
        self.btn_install_runtime.clicked.connect(self._on_install_runtime_clicked)
        self.btn_install_runtime.hide()
        ph_layout.addWidget(self.btn_install_runtime, alignment=Qt.AlignmentFlag.AlignCenter)

        self.host_page = QWidget()
        self.host_layout = QVBoxLayout(self.host_page)
        self.host_layout.setContentsMargins(0, 0, 0, 0)
        self.host_layout.setSpacing(0)

        self.stack.addWidget(self.placeholder_page)
        self.stack.addWidget(self.host_page)
        layout.addWidget(self.stack, 1)

        self.refresh_merged_projects_list()

    def _open_presets_directory(self):
        appdata = os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming")
        primary_dir = Path(appdata) / "videokit" / "videokit-presets"
        backup_dir = Path(appdata) / "FlowCue" / "reels-presets-backup"
        templates_dir = Path(appdata) / "videokit" / "videokit-templates"
        primary_dir.mkdir(parents=True, exist_ok=True)
        backup_dir.mkdir(parents=True, exist_ok=True)

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(primary_dir)))
        QMessageBox.information(
            self,
            "📂 字幕与覆层预设永久保存位置",
            f"您的【字幕预设】与【覆层预设】保存在系统 AppData 独立目录中（与软件安装目录完全分离，更新或重装软件绝不会丢失）：\n\n"
            f"1️⃣ 主预设目录（已为您打开）：\n{primary_dir}\\local-storage-presets.json\n\n"
            f"2️⃣ FlowCue 自动双保险备份目录：\n{backup_dir}\\local-storage-presets.json\n\n"
            f"3️⃣ 项目模板目录：\n{templates_dir}\n\n"
            f"💡 每次启动和保存预设时，系统都会自动将字幕预设与覆层预设同步备份到上述两个目录！"
        )

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_merged_projects_list()
        if not self._is_process_alive():
            self.ensure_engine_started()
        elif self._engine_ready:
            self._sync_flowcue_api_keys()
            self._sync_archived_projects_to_reels(refresh=False)
            if self.is_docked and self._ready_hwnd and self._ready_hwnd != self.embedded_hwnd:
                self._embed_hwnd(self._ready_hwnd)
            else:
                QTimer.singleShot(120, lambda: self._send_ctrl_command("fit", "POST", "/fit-preview"))
                QTimer.singleShot(160, self.focus_embedded_electron_hwnd)

    def _is_process_alive(self) -> bool:
        return self.electron_proc is not None and self.electron_proc.poll() is None

    def _get_videokit_root(self) -> str:
        from services.runtime_installer import get_videokit_root
        root = get_videokit_root()
        self.VIDEOKIT_ROOT = root
        return root

    def _get_electron_exe(self) -> str:
        vk_root = self._get_videokit_root()
        candidates = [
            os.path.join(vk_root, "node_modules", "electron", "dist", "electron.exe"),
        ]
        for c in candidates:
            try:
                if os.path.isfile(c):
                    return c
            except Exception:
                pass
        return ""

    def _on_install_runtime_clicked(self):
        from services.runtime_installer import get_missing_runtime_components, RuntimeInstallDialog
        missing = get_missing_runtime_components()
        if not missing:
            missing = ["videokit"]
        dlg = RuntimeInstallDialog(missing, parent=self, auto_start=True)
        if dlg.exec() == RuntimeInstallDialog.DialogCode.Accepted or dlg.install_succeeded:
            self.ensure_engine_started()

    def _get_bootstrap_script(self) -> str:
        candidates = []
        if getattr(sys, "frozen", False):
            if hasattr(sys, "_MEIPASS"):
                candidates.append(os.path.join(sys._MEIPASS, "services", "reels_electron_bootstrap.js"))
            exe_dir = os.path.dirname(os.path.abspath(sys.executable))
            candidates.append(os.path.join(exe_dir, "_internal", "services", "reels_electron_bootstrap.js"))
            candidates.append(os.path.join(exe_dir, "services", "reels_electron_bootstrap.js"))
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        candidates.append(os.path.join(base_dir, "services", "reels_electron_bootstrap.js"))
        for c in candidates:
            try:
                if os.path.isfile(c):
                    return c
            except Exception:
                pass
        return candidates[0] if candidates else ""

    def ensure_engine_started(self):
        if self._is_process_alive():
            return

        electron_exe = self._get_electron_exe()
        bootstrap_js = self._get_bootstrap_script()

        if not electron_exe or not os.path.isfile(electron_exe):
            self.status_badge.setText("📦 首次使用需自动配置运行环境")
            self.placeholder_label.setText(
                "📦 检测到当前电脑尚未安装「批量Reels」渲染运行环境\n\n"
                "请点击下方绿色按钮一键自动下载并配置（仅首次使用需安装一次，后续软件升级自动复用，无需重新下载）"
            )
            self.btn_install_runtime.show()
            return

        self.btn_install_runtime.hide()
        self.placeholder_label.setText(
            "🎬 正在启动「批量Reels」全功能渲染引擎...\n\n"
            "包含：80+ 动态字幕样式与预设 · 18+ 逐词/逐字动画 · 6大类媒体卡片与覆层 · B-Roll 插入素材轨 · 多轨时间线精修 · 硬件加速/WYSIWYG导出"
        )

        if not os.path.isfile(bootstrap_js):
            self.status_badge.setText("❌ 未找到 reels_electron_bootstrap.js")
            return

        # 优先使用固定端口 5179，确保 localStorage 的 Origin (http://localhost:5179) 永久固定
        self.vite_port = _pick_free_port(preferred=5179)
        self.ctrl_port = _pick_free_port(preferred=5180)
        self.ctrl_token = secrets.token_hex(24)
        self._engine_ready = False
        self.embedded_hwnd = 0
        self._ready_hwnd = 0
        self._poll_in_flight = False

        env = os.environ.copy()
        env["VIDEOKIT_ROOT"] = self.VIDEOKIT_ROOT
        env["VITE_PORT"] = str(self.vite_port)
        env["FLOWCUE_CTRL_PORT"] = str(self.ctrl_port)
        env["FLOWCUE_CTRL_TOKEN"] = self.ctrl_token
        env["FLOWCUE_FOCUS_UDP_PORT"] = str(self.focus_udp_port)
        env["FLOWCUE_HIDE_UNTIL_EMBED"] = "1"
        try:
            from services.ffmpeg_helper import FFmpegHelper
            ffmpeg_p = FFmpegHelper.get_ffmpeg_path()
            ffprobe_p = FFmpegHelper.get_ffprobe_path()
            if os.path.isfile(ffmpeg_p):
                env["FFMPEG_PATH"] = ffmpeg_p
            if os.path.isfile(ffprobe_p):
                env["FFPROBE_PATH"] = ffprobe_p
        except Exception:
            pass
        env.pop("ELECTRON_RUN_AS_NODE", None)

        self.status_badge.setText("⏳ 正在启动 批量Reels 渲染引擎...")
        self.status_badge.setStyleSheet(
            "font-size: 12px; font-weight: bold; color: #B45309; padding: 3px 8px; "
            "background: #FEF3C7; border-radius: 4px; border: none;"
        )
        self.stack.setCurrentWidget(self.placeholder_page)

        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            self.electron_proc = subprocess.Popen(
                [electron_exe, bootstrap_js],
                cwd=self.VIDEOKIT_ROOT,
                env=env,
                creationflags=creationflags,
            )
            self._poll_timer.start()
        except Exception as e:
            self.status_badge.setText(f"❌ 启动失败: {e}")

    def _poll_engine_status(self):
        if not self._is_process_alive():
            self._poll_timer.stop()
            self._poll_in_flight = False
            self.status_badge.setText("🔴 批量Reels 引擎已停止")
            return
        if self._poll_in_flight:
            return
        self._poll_in_flight = True

        worker = _ReelsControlWorker(self.ctrl_port, "poll_status", "GET", "/status", parent=self, ctrl_token=self.ctrl_token)
        worker.finished_signal.connect(self._on_ctrl_finished)
        self._active_workers.append(worker)
        worker.finished.connect(lambda: self._cleanup_worker(worker))
        worker.start()

    def _cleanup_worker(self, w):
        if getattr(w, "action", "") == "poll_status":
            self._poll_in_flight = False
        if w in self._active_workers:
            self._active_workers.remove(w)
        try:
            w.deleteLater()
        except Exception:
            pass

    def _compute_ctrl_timeout(self, action: str, method: str, payload: dict | None) -> float:
        if action in ("load_tasks_batch", "sync_archived_tasks"):
            items = (payload or {}).get("tasks") or (payload or {}).get("items") or []
            n_items = len(items) if isinstance(items, (list, tuple)) else 0
            return min(300.0, max(90.0, 20.0 + n_items * 3.0))
        if action == "load_task":
            return 60.0
        return 3.0 if str(method or "").upper() == "GET" else 30.0

    def _send_ctrl_command(self, action: str, method: str, endpoint: str, payload: dict = None, timeout_s: float | None = None):
        if not self._is_process_alive() or not self.ctrl_port:
            return
        eff_timeout = float(timeout_s) if timeout_s is not None else self._compute_ctrl_timeout(action, method, payload)
        worker = _ReelsControlWorker(
            self.ctrl_port,
            action,
            method,
            endpoint,
            payload,
            parent=self,
            ctrl_token=self.ctrl_token,
            timeout_s=eff_timeout,
        )
        worker.finished_signal.connect(self._on_ctrl_finished)
        self._active_workers.append(worker)
        worker.finished.connect(lambda: self._cleanup_worker(worker))
        worker.start()

    def _on_toggle_limit_3min(self, checked: bool):
        self._send_ctrl_command("set_limit_3min", "POST", "/set-limit-under-3min", {"checked": bool(checked)})

    def _on_toggle_slim_mode(self, checked: bool):
        self._send_ctrl_command("set_slim_mode", "POST", "/set-slim-mode", {"enabled": bool(checked)})

    def _on_toggle_cards_drawer(self, checked: bool):
        self.cards_drawer_frame.setVisible(bool(checked))
        if checked:
            self.refresh_merged_projects_list()

    def _open_card_paths_settings(self):
        mw = self.window()
        if mw and hasattr(mw, "open_settings_dialog"):
            mw.open_settings_dialog(initial_tab=0)
            self.refresh_merged_projects_list()

    def _on_ctrl_finished(self, action: str, ok: bool, data: dict, err: str):
        if action == "poll_status":
            self._poll_in_flight = False
            if ok and data.get("ready") and data.get("hwnd"):
                self._poll_timer.stop()
                self._engine_ready = True
                hwnd = int(data["hwnd"])
                self._ready_hwnd = hwnd
                if self.is_docked and self.isVisible() and hwnd != self.embedded_hwnd:
                    self._embed_hwnd(hwnd)
                if "limitUnder3Min" in data:
                    self.chk_limit_3min.blockSignals(True)
                    self.chk_limit_3min.setChecked(bool(data["limitUnder3Min"]))
                    self.chk_limit_3min.blockSignals(False)
                self._on_toggle_limit_3min(self.chk_limit_3min.isChecked())
                self._on_toggle_slim_mode(self.chk_slim_mode.isChecked())
                self.status_badge.setText("🟢 引擎已就绪")
                self.status_badge.setToolTip("批量Reels 引擎已就绪 (100% 原生画布 + FFmpeg/GPU 管线)")
                self.status_badge.setStyleSheet(
                    "font-size: 12px; font-weight: bold; color: #065F46; padding: 3px 8px; "
                    "background: #D1FAE5; border-radius: 4px; border: none;"
                )
                self._sync_flowcue_api_keys()
                self._sync_archived_projects_to_reels()
                self._flush_pending_tasks()
        elif action == "load_task":
            if ok:
                file_name = data.get("fileName") or "成片"
                seg_count = data.get("segmentCount", 0)
                self.status_badge.setText(f"🟢 已载入任务: {file_name} ({seg_count} 句字幕)")
            else:
                QMessageBox.warning(self, "导入提示", f"导入任务到批量Reels时发生错误:\n{err}")
        elif action == "load_tasks_batch":
            if ok:
                cnt = data.get("count", 0)
                if data.get("queued"):
                    self.status_badge.setText(f"⏳ 引擎页面初始化中，已排队导入 {cnt} 个任务...")
                else:
                    total = data.get("totalTasks", cnt)
                    self.status_badge.setText(f"🟢 已批量载入 {cnt} 个成片任务 (当前队列共 {total} 个任务)")
            else:
                QMessageBox.warning(self, "批量导入提示", f"批量导入任务到批量Reels时发生错误:\n{err}")
        elif action == "sync_archived_tasks":
            if ok:
                total = data.get("totalTasks", 0)
                added = data.get("added", 0)
                pruned = data.get("pruned", 0)
                if added > 0 or pruned > 0:
                    self.status_badge.setText(f"🟢 批量Reels 已同步本地成片任务 (当前共 {total} 个任务)")
        elif action == "clear_all_tasks":
            if ok:
                cleared = data.get("cleared", 0)
                self.status_badge.setText(f"🗑️ 已清空批量Reels中的所有任务 (共清除 {cleared} 个任务)")
            else:
                QMessageBox.warning(self, "清空任务提示", f"清空批量Reels任务时发生错误:\n{err}")
        elif action == "inject_task_cards":
            if ok:
                upd = data.get("updatedTasks", 0)
                cnt = data.get("totalCards", 0)
                self.status_badge.setText(f"🎴 已更新 {upd} 个任务的卡片覆层（共挂载 {cnt} 张透明 PNG 卡片）")
            else:
                QMessageBox.warning(self, "卡片推送提示", f"推送卡片到批量Reels时发生错误:\n{err}")
        elif action == "auto_configure_fetch":
            self._handle_auto_configure_context(ok, data, err)
        elif action == "auto_configure_apply":
            self._handle_auto_configure_applied(ok, data, err)
        elif action == "restore_trimmed_subtitles":
            if ok:
                cnt = int(data.get("restoredTasks") or 0)
                if cnt > 0:
                    self.status_badge.setText(f"↩️ 已恢复 {cnt} 个任务的原始开头字幕")
                else:
                    if not self._auto_configure_silent:
                        QMessageBox.information(self, "提示", "当前队列中没有需要恢复的已清理开头字幕。")
            else:
                QMessageBox.warning(self, "恢复开头字幕提示", f"恢复开头字幕失败:\n{err}")

    def _embed_hwnd(self, hwnd: int):
        if not hwnd:
            return
        try:
            if sys.platform == "win32":
                user32 = ctypes.windll.user32
                GWL_STYLE = -16
                WS_CAPTION = 0x00C00000
                WS_THICKFRAME = 0x00040000
                WS_MINIMIZEBOX = 0x00020000
                WS_MAXIMIZEBOX = 0x00010000
                WS_SYSMENU = 0x00080000
                cur_style = user32.GetWindowLongW(hwnd, GWL_STYLE)
                if self._saved_win_style is None:
                    self._saved_win_style = cur_style
                new_style = cur_style & ~(WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU)
                user32.SetWindowLongW(hwnd, GWL_STYLE, new_style)

            if self.embedded_container is not None:
                self.host_layout.removeWidget(self.embedded_container)
                self.embedded_container.deleteLater()
                self.embedded_container = None

            self.embedded_hwnd = hwnd
            self.embedded_qwindow = QWindow.fromWinId(hwnd)
            self.embedded_container = QWidget.createWindowContainer(
                self.embedded_qwindow,
                self.host_page,
                Qt.WindowType.Widget
            )
            self.embedded_container.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.host_layout.addWidget(self.embedded_container)
            self.stack.setCurrentWidget(self.host_page)
            self.is_docked = True
            self.btn_dock_toggle.setText("🗖 弹出窗口")
            QTimer.singleShot(200, self.focus_embedded_electron_hwnd)
            QTimer.singleShot(250, lambda: self._send_ctrl_command("fit", "POST", "/fit-preview"))
        except Exception as e:
            print(f"[BatchReelsTab] embed_hwnd error: {e}")

    def _toggle_dock_mode(self):
        if not self._engine_ready or not self.embedded_hwnd:
            return
        if self.is_docked:
            try:
                if self.embedded_container is not None:
                    self.host_layout.removeWidget(self.embedded_container)
                    self.embedded_container.setParent(None)
                    self.embedded_container.deleteLater()
                    self.embedded_container = None
                self.embedded_qwindow = None

                if sys.platform == "win32":
                    user32 = ctypes.windll.user32
                    GWL_STYLE = -16
                    WS_OVERLAPPEDWINDOW = 0x00CF0000
                    WS_VISIBLE = 0x10000000
                    user32.SetParent(self.embedded_hwnd, 0)
                    restore_style = (self._saved_win_style or WS_OVERLAPPEDWINDOW) | WS_OVERLAPPEDWINDOW | WS_VISIBLE
                    user32.SetWindowLongW(self.embedded_hwnd, GWL_STYLE, restore_style)
                    user32.ShowWindow(self.embedded_hwnd, 3)  # SW_MAXIMIZE
                    user32.SetForegroundWindow(self.embedded_hwnd)

                self.is_docked = False
                self.btn_dock_toggle.setText("📥 嵌回标签")
                self.placeholder_label.setText(
                    "🗖 「批量Reels」当前已弹出为独立最大化窗口。\n\n"
                    "点击右上方「📥 重新嵌回标签页」可随时将其重新嵌入此标签页内。"
                )
                self.stack.setCurrentWidget(self.placeholder_page)
                QTimer.singleShot(250, lambda: self._send_ctrl_command("fit", "POST", "/fit-preview"))
            except Exception as e:
                print(f"[BatchReelsTab] undock error: {e}")
        else:
            hwnd = self.embedded_hwnd
            self.embedded_hwnd = 0
            self._embed_hwnd(hwnd)

    def _sync_flowcue_api_keys(self):
        try:
            cfg = self.config_manager
            if not cfg:
                main_win = self.window()
                cfg = getattr(main_win, "config_manager", None)
            if not cfg:
                return
            try:
                if hasattr(cfg, "load"):
                    cfg.load()
            except Exception:
                pass
            raw_keys = getattr(cfg, "gladia_api_keys", None)
            if not raw_keys:
                raw_keys = getattr(cfg, "gladia_keys", None)
            keys = []
            seen = set()
            for k in (raw_keys or []):
                clean = str(k or "").strip()
                if clean and clean not in seen:
                    seen.add(clean)
                    keys.append(clean)
            if keys:
                self._send_ctrl_command("sync_keys", "POST", "/sync-keys", {"gladia_keys": keys})
        except Exception:
            pass

    def refresh_merged_projects_list(self):
        """扫描所有已生成合并成片 (<project>_成片.mp4) 的 FlowCue 项目"""
        self.merged_project_combo.clear()
        found_items = []

        if not self.storage_manager:
            main_win = self.window()
            self.storage_manager = getattr(main_win, "storage_manager", None)

        def _get_card_dirs() -> tuple[str, str]:
            cfg = self.config_manager
            if not cfg:
                mw = self.window()
                cfg = getattr(mw, "config_manager", None)
            if cfg:
                try:
                    cfg.load()
                except Exception:
                    pass
                return (
                    str(getattr(cfg, "reels_title_cards_dir", "") or "").strip(),
                    str(getattr(cfg, "reels_phone_cards_dir", "") or "").strip(),
                )
            return "", ""

        title_cards_dir, phone_cards_dir = _get_card_dirs()
        card_dir_cache: dict = {}

        def _check_folder(title: str, folder: str, tag: str, ws_id: str = ""):
            if not folder or not os.path.isdir(folder):
                return
            merged_dir = os.path.join(folder, "merged_output")
            if not os.path.isdir(merged_dir):
                return
            from models.project_model import ProjectModel
            from services.reels_card_helper import build_reels_card_overlays

            pm_obj = None
            try:
                pm_obj = ProjectModel(Path(folder))
            except Exception:
                pm_obj = None

            for fname in sorted(os.listdir(merged_dir)):
                if fname.lower().endswith("_成片.mp4") or fname.lower().endswith(".mp4"):
                    v_path = os.path.join(merged_dir, fname)
                    base_stem = os.path.splitext(fname)[0]
                    srt_path = os.path.join(merged_dir, f"{base_stem}.srt")
                    if not os.path.isfile(srt_path):
                        continue
                    proj_name = base_stem.replace("_成片", "")
                    # 优先新短工程目录 _工程，并兼容旧 <base_stem>-工程 / <proj_name>-工程 目录命名
                    cand_manifests = [
                        os.path.join(merged_dir, "_工程", "处理片段", "处理片段清单.json"),
                        os.path.join(merged_dir, f"{base_stem}-工程", "处理片段", "处理片段清单.json"),
                        os.path.join(merged_dir, f"{proj_name}-工程", "处理片段", "处理片段清单.json"),
                    ]
                    manifest_path = ""
                    for cm in cand_manifests:
                        if os.path.isfile(cm):
                            manifest_path = cm
                            break

                    segments = []
                    merged_words = []
                    duration = 0.0
                    if manifest_path:
                        try:
                            with open(manifest_path, "r", encoding="utf-8") as f:
                                m_data = json.load(f)
                            duration = float(m_data.get("total_duration") or m_data.get("output_duration") or 0.0)
                            segments = m_data.get("clips", [])
                            merged_words = m_data.get("merged_words", [])
                        except Exception:
                            pass

                    cards_info = {}
                    card_overlays = []
                    if pm_obj is not None:
                        try:
                            cards_info = build_reels_card_overlays(
                                pm_obj,
                                title_cards_dir=title_cards_dir,
                                phone_cards_dir=phone_cards_dir,
                                merged_words=merged_words,
                                srt_path=srt_path,
                                video_duration=duration,
                                dir_cache=card_dir_cache,
                            )
                            card_overlays = list(cards_info.get("overlays") or [])
                        except Exception:
                            cards_info = {}
                            card_overlays = []

                    found_items.append({
                        "label": f"[{tag}] {title} ({fname})",
                        "project_name": proj_name,
                        "project_dir": folder,
                        "workspace_id": ws_id,
                        "video_path": v_path,
                        "srt_path": srt_path,
                        "manifest_path": manifest_path,
                        "output_dir": merged_dir,
                        "duration": duration,
                        "segments": segments,
                        "words": merged_words,
                        "cards_info": cards_info,
                        "reels_card_overlays": card_overlays,
                    })

        try:
            main_win = self.window()
            if main_win is not None and hasattr(main_win, "get_all_workspaces"):
                workspaces = list(main_win.get_all_workspaces() or [])
                active_ws = getattr(main_win, "active_workspace", None)
                if active_ws in workspaces:
                    workspaces = [active_ws] + [w for w in workspaces if w is not active_ws]
                multi_ws = len(workspaces) > 1
                seen_paths = set()
                for ws in workspaces:
                    sm = getattr(ws, "storage_manager", None)
                    if not sm:
                        continue
                    ws_name = getattr(ws, "workspace_name", "") or "项目"
                    ws_id = str(getattr(ws, "workspace_id", "") or "")
                    tag = ws_name if multi_ws else "项目"
                    for p in sm.list_projects():
                        p_path = p.get("path", "") if isinstance(p, dict) else str(p)
                        if not p_path:
                            continue
                        norm_p = os.path.normcase(os.path.abspath(p_path))
                        if norm_p in seen_paths:
                            continue
                        seen_paths.add(norm_p)
                        p_id = p.get("id", os.path.basename(p_path)) if isinstance(p, dict) else os.path.basename(p_path)
                        _check_folder(p_id, p_path, tag, ws_id=ws_id)
            elif self.storage_manager:
                for p in self.storage_manager.list_projects():
                    p_path = p.get("path", "") if isinstance(p, dict) else str(p)
                    p_id = p.get("id", os.path.basename(p_path)) if isinstance(p, dict) else os.path.basename(p_path)
                    _check_folder(p_id, p_path, "项目", ws_id="")
        except Exception:
            pass

        self._found_found_items = found_items
        if not found_items:
            self.merged_project_combo.addItem("（暂无已合并成片 — 请先在「视频与文案比对」中点击合并拼接）", None)
            self.btn_import_merged.setEnabled(False)
            self.btn_import_all_merged.setEnabled(False)
        else:
            for item in found_items:
                self.merged_project_combo.addItem(item["label"], item)
            self.btn_import_merged.setEnabled(True)
            self.btn_import_all_merged.setEnabled(True)

        self._populate_reels_cards_table()

    def _populate_reels_cards_table(self):
        if not hasattr(self, "tbl_reels_cards"):
            return
        from views.table_delegates import bulk_table_update
        items = list(self._found_found_items or [])
        self._suppress_cards_table_edit = True
        try:
            with bulk_table_update(self.tbl_reels_cards):
                self.tbl_reels_cards.setRowCount(len(items))
                ready_cards_projects = 0
                for r, it in enumerate(items):
                    ci = it.get("cards_info") or {}
                    dur = float(it.get("duration") or 0.0)
                    dur_str = f"{dur:.1f}s" if dur > 0 else "—"
                    c0 = QTableWidgetItem(f"{it.get('project_name', '')} ({dur_str})")
                    c0.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
                    c0.setCheckState(Qt.CheckState.Checked)
                    c0.setData(Qt.ItemDataRole.UserRole, it)
                    self.tbl_reels_cards.setItem(r, 0, c0)

                    c1 = QTableWidgetItem(str(ci.get("title_brief") or ""))
                    c1.setToolTip(f"提取的标题正文：{ci.get('title_spoken_text') or '（空）'}\n双击可直接修改标题与设计备注")
                    self.tbl_reels_cards.setItem(r, 1, c1)

                    t_png = str(ci.get("title_card_path") or "")
                    t_end = float(ci.get("title_card_end_sec") or 0.0)
                    t_src = str(ci.get("title_card_align_source") or "")
                    src_tag = {"merged_words": "逐词", "srt_cue": "SRT", "manual": "手动", "fallback": "默认"}.get(t_src, "")
                    if t_png:
                        t_label = f"✅ 0.0~{t_end:.1f}s ({src_tag})"
                        ready_cards_projects += 1
                    elif ci.get("title_brief"):
                        t_label = f"⏳ 待AI设计 (预计0~{t_end:.1f}s)"
                    else:
                        t_label = "— 无标题"
                    c2 = QTableWidgetItem(t_label)
                    c2.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                    c2.setToolTip(t_png or "尚未生成标题卡片 PNG；可点击「🎨 AI设计选中标题卡」自动生成")
                    self.tbl_reels_cards.setItem(r, 2, c2)

                    c3 = QTableWidgetItem(str(ci.get("phone_card_name") or ""))
                    c3.setToolTip("双击输入本地电话卡片名称（将自动在「电话卡片目录」中匹配对应 PNG）")
                    self.tbl_reels_cards.setItem(r, 3, c3)

                    p_png = str(ci.get("phone_card_path") or "")
                    p_start = float(ci.get("phone_card_start_sec") or 30.0)
                    if ci.get("phone_card_skipped_short"):
                        p_label = f"⏭️ 视频≤{p_start:.0f}s跳过"
                    elif p_png:
                        p_label = f"✅ {p_start:.0f}s→{dur_str}"
                    elif ci.get("phone_card_name"):
                        p_label = "⚠️ 未匹配到本地PNG"
                    else:
                        p_label = "— 无电话卡"
                    c4 = QTableWidgetItem(p_label)
                    c4.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                    c4.setToolTip(p_png or "请在统一设置中配置「电话卡片目录」并确认卡片名称一致")
                    self.tbl_reels_cards.setItem(r, 4, c4)

            if hasattr(self, "btn_toggle_cards_drawer"):
                self.btn_toggle_cards_drawer.setText(f"🎴 卡片台 ({ready_cards_projects}/{len(items)})")
        finally:
            self._suppress_cards_table_edit = False

    def _on_reels_card_cell_edited(self, item: QTableWidgetItem):
        if self._suppress_cards_table_edit or item is None:
            return
        col = item.column()
        if col not in (1, 3):
            return
        row = item.row()
        c0 = self.tbl_reels_cards.item(row, 0)
        data = c0.data(Qt.ItemDataRole.UserRole) if c0 else None
        if not isinstance(data, dict) or not data.get("project_dir"):
            return
        try:
            from models.project_model import ProjectModel
            from services.reels_card_helper import extract_title_spoken_text
            pm = ProjectModel(Path(data["project_dir"]))
            if col == 1:
                new_tb = item.text().strip()
                pm.title_brief = new_tb
                pm.title_spoken_text = extract_title_spoken_text(new_tb)
            elif col == 3:
                pm.phone_card_name = item.text().strip()
                pm.phone_card_path = ""
            pm.save()
            QTimer.singleShot(0, self.refresh_merged_projects_list)
        except Exception as e:
            print(f"[BatchReelsTab] Save card field error: {e}")

    def enqueue_ai_design_title_cards_for_checked(self, *, silent_prompts: bool = False) -> dict:
        """将卡片台中勾选且含标题备注的项目送入全局 Antigravity AI 队列，调用 Canva 技能生成透明 PNG 标题卡。"""
        from models.project_model import ProjectModel
        from services.agy_stage_prompts import STAGE_REELS_DESIGN_TITLE_CARD
        from services.reels_card_helper import (
            extract_canva_template_name,
            extract_title_spoken_text,
            get_daily_title_cards_dir,
            suggest_title_card_output_path,
        )

        mw = self.window()
        runner = getattr(mw, "agy_runner", None)
        if runner is None:
            if not silent_prompts:
                QMessageBox.warning(self, "未就绪", "全局 Antigravity AI 调度器尚未初始化，请先在顶部「🤖 AI配置」检查设置。")
            return {"queued": 0, "skipped_empty": 0, "skipped_dup": 0, "errors": ["agy_runner unavailable"]}

        cfg = self.config_manager or getattr(mw, "config_manager", None)
        if cfg:
            try:
                cfg.load()
            except Exception:
                pass
        title_cards_dir = str(getattr(cfg, "reels_title_cards_dir", "") or "").strip() if cfg else ""
        daily_title_cards_dir = get_daily_title_cards_dir(title_cards_dir)
        if daily_title_cards_dir is not None:
            try:
                daily_title_cards_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
        daily_dir_str = str(daily_title_cards_dir) if daily_title_cards_dir is not None else ""

        checked_data = []
        for r in range(self.tbl_reels_cards.rowCount()):
            c0 = self.tbl_reels_cards.item(r, 0)
            if c0 and c0.checkState() == Qt.CheckState.Checked:
                d = c0.data(Qt.ItemDataRole.UserRole)
                if isinstance(d, dict) and d.get("project_dir"):
                    checked_data.append(d)

        if not checked_data:
            if not silent_prompts:
                QMessageBox.information(self, "提示", "请先在卡片台列表中勾选至少一个项目。")
            return {"queued": 0, "skipped_empty": 0, "skipped_dup": 0, "errors": []}

        import hashlib as _hashlib

        valid_cards = []
        skipped_empty = 0
        errors = []
        for d in checked_data:
            pdir = Path(d["project_dir"])
            pid = pdir.name
            try:
                pm = ProjectModel(pdir)
                tb = str(getattr(pm, "title_brief", "") or "").strip()
                if not tb:
                    skipped_empty += 1
                    continue
                spoken = str(getattr(pm, "title_spoken_text", "") or "").strip() or extract_title_spoken_text(tb)
                suggested_png = suggest_title_card_output_path(pid, title_cards_dir=title_cards_dir, project_dir=pdir)
                canva_tpl = extract_canva_template_name(
                    pid,
                    col1_name=str(getattr(pm, "col1_name", "") or ""),
                    col7_notes=str(getattr(pm, "col7_notes", "") or ""),
                    title_brief=tb,
                )
                opening_text = " ".join(
                    str(s.get("text") or "").strip()
                    for s in (pm.spanish_segments or [])[:3]
                    if isinstance(s, dict) and s.get("text")
                )
                valid_cards.append({
                    "workspace_id": str(d.get("workspace_id") or ""),
                    "project_id": pid,
                    "project_dir": str(pdir.resolve()),
                    "col1_name": str(getattr(pm, "col1_name", "") or ""),
                    "col7_notes": str(getattr(pm, "col7_notes", "") or ""),
                    "canva_template_name": canva_tpl,
                    "title_brief": tb,
                    "title_spoken_text": spoken,
                    "title_cards_dir": daily_dir_str or str(suggested_png.parent),
                    "suggested_title_card_path": str(suggested_png),
                    "opening_text": opening_text,
                })
            except Exception as exc:
                errors.append(f"{pid}: {exc}")

        queued = 0
        skipped_dup = 0
        snap = None
        if valid_cards:
            if len(valid_cards) == 1:
                c0 = valid_cards[0]
                job_name = c0["project_id"]
                job_dir = c0["project_dir"]
                ctx = dict(c0)
                ctx["projects"] = valid_cards
            else:
                sig = "|".join(sorted(c["project_id"] for c in valid_cards))
                dedup_hash = _hashlib.sha1(f"reels:titlecards:{sig}".encode("utf-8")).hexdigest()[:12]
                job_name = f"批量标题卡({len(valid_cards)}张): {valid_cards[0]['project_id']} 等"
                job_dir = str(Path(valid_cards[0]["project_dir"]).parent)
                ctx = {
                    "workspace_id": valid_cards[0]["workspace_id"],
                    "project_id": valid_cards[0]["project_id"],
                    "project_dir": job_dir,
                    "title_cards_dir": daily_dir_str or valid_cards[0]["title_cards_dir"],
                    "projects": valid_cards,
                    "batch_dedup_key": f"reels_titlecards_{dedup_hash}",
                }
            try:
                snap = runner.submit_stage(
                    STAGE_REELS_DESIGN_TITLE_CARD,
                    job_name,
                    project_dir=job_dir,
                    context=ctx,
                )
                if snap.get("already_queued"):
                    skipped_dup = 1
                else:
                    queued = 1
            except Exception as exc:
                errors.append(str(exc))

        if mw and hasattr(mw, "_refresh_global_ai_queue_bar"):
            try:
                mw._refresh_global_ai_queue_bar()
            except Exception:
                pass

        if not silent_prompts:
            if not valid_cards and not errors:
                QMessageBox.information(self, "提示", "勾选的项目均未填写「🏷️ 标题与备注」，请先双击填入标题与设计备注。")
            elif errors and queued == 0:
                QMessageBox.warning(self, "入队失败", "\n".join(errors[:6]))
            elif skipped_dup and queued == 0:
                QMessageBox.information(self, "已在队列中", f"所选的 {len(valid_cards)} 张标题卡批量任务已在 AI 队列中等待或运行，无需重复提交。")
            else:
                msg = f"✅ 已将 {len(valid_cards)} 张标题卡打包为【1 个全局 AI 队列任务】一次批量设计！"
                if skipped_empty:
                    msg += f"\n• 跳过无标题备注：{skipped_empty} 个"
                QMessageBox.information(self, "AI 批量标题卡片设计已入队", msg)
        return {
            "queued": queued,
            "project_count": len(valid_cards),
            "skipped_empty": skipped_empty,
            "skipped_dup": skipped_dup,
            "errors": errors,
            "job": snap,
        }

    def push_ready_cards_to_running_reels(self):
        """将已就绪的标题卡/电话卡实时推送到批量Reels当前队列中的对应任务。"""
        self.refresh_merged_projects_list()
        if not self._is_process_alive() or not self._engine_ready:
            QMessageBox.information(self, "提示", "批量Reels 引擎尚未就绪，待就绪后导入任务时会自动挂载全部卡片。")
            return
        items_to_push = []
        for it in (self._found_found_items or []):
            if not isinstance(it, dict) or not it.get("video_path") or not it.get("reels_card_overlays"):
                continue
            ci = it.get("cards_info") or {}
            cutoff = float(ci.get("title_card_end_sec") or 0.0) if ci.get("title_card_path") else 0.0
            items_to_push.append({
                "video_path": it.get("video_path", ""),
                "reels_card_overlays": it.get("reels_card_overlays", []),
                "trim_subtitle_before_sec": cutoff,
            })
        if not items_to_push:
            QMessageBox.information(self, "提示", "当前暂无已就绪的透明 PNG 标题卡片或电话卡片可推送。")
            return
        self._send_ctrl_command("inject_task_cards", "POST", "/inject-task-cards", {"items": items_to_push})

    def _get_configured_card_dirs(self) -> tuple[str, str]:
        cfg = self.config_manager
        if not cfg:
            mw = self.window()
            cfg = getattr(mw, "config_manager", None)
        if cfg:
            try:
                cfg.load()
            except Exception:
                pass
            return (
                str(getattr(cfg, "reels_title_cards_dir", "") or "").strip(),
                str(getattr(cfg, "reels_phone_cards_dir", "") or "").strip(),
            )
        return "", ""

    def _build_project_lookup_by_video(self) -> dict:
        """Builds a normalized `{video_path: project_meta}` lookup table from all FlowCue workspaces."""
        from models.project_model import ProjectModel

        self.refresh_merged_projects_list()
        lookup = {}
        for it in (self._found_found_items or []):
            if not isinstance(it, dict):
                continue
            vp = str(it.get("video_path") or "").strip()
            pdir = str(it.get("project_dir") or "").strip()
            if not vp:
                continue
            meta = {
                "project_id": str(it.get("project_name") or (os.path.basename(pdir) if pdir else "")),
                "project_dir": pdir,
                "srt_path": str(it.get("srt_path") or ""),
                "words": list(it.get("words") or []),
                "duration": float(it.get("duration") or 0.0),
                "col1_name": "",
                "col7_notes": "",
                "title_brief": "",
                "title_spoken_text": "",
                "title_card_path": "",
                "title_card_end_sec": None,
                "phone_card_name": "",
                "phone_card_path": "",
            }
            if pdir and os.path.isdir(pdir):
                try:
                    pm = ProjectModel(Path(pdir))
                    meta["project_id"] = str(getattr(pm, "project_id", "") or meta["project_id"])
                    meta["col1_name"] = str(getattr(pm, "col1_name", "") or "")
                    meta["col7_notes"] = str(getattr(pm, "col7_notes", "") or "")
                    meta["title_brief"] = str(getattr(pm, "title_brief", "") or "")
                    meta["title_spoken_text"] = str(getattr(pm, "title_spoken_text", "") or "")
                    meta["title_card_path"] = str(getattr(pm, "title_card_path", "") or "")
                    meta["title_card_end_sec"] = getattr(pm, "title_card_end_sec", None)
                    meta["phone_card_name"] = str(getattr(pm, "phone_card_name", "") or "")
                    meta["phone_card_path"] = str(getattr(pm, "phone_card_path", "") or "")
                except Exception:
                    pass
            lookup[vp.replace("\\", "/").strip().lower()] = meta
        return lookup

    def open_random_subtitle_assign_modal(self):
        """打开批量Reels内「字幕样式组合 · 平均随机分配」弹窗。"""
        if not self._is_process_alive() or not self._engine_ready:
            QMessageBox.information(self, "提示", "批量Reels 渲染引擎尚未就绪，请等待引擎启动完成并载入任务后再试。")
            return
        self._send_ctrl_command("open_random_subtitle_assign", "POST", "/open-random-subtitle-assign")

    def run_one_click_auto_configure(self, *, silent: bool = False):
        """纯软件一键自动配装：拉取批量Reels当前队列与字幕预设，本地计算并原子应用。"""
        self._auto_configure_silent = bool(silent)
        if not self._is_process_alive() or not self._engine_ready:
            if not silent:
                QMessageBox.information(self, "提示", "批量Reels 渲染引擎尚未就绪，请等待引擎启动完成并载入任务后再试。")
            return
        if hasattr(self, "btn_auto_configure"):
            self.btn_auto_configure.setEnabled(False)
            self.btn_auto_configure.setText("⏳ 正在自动配装...")
        self._send_ctrl_command("auto_configure_fetch", "GET", "/get-auto-configure-context")

    def restore_trimmed_opening_subtitles(self, *, silent: bool = False):
        """一键还原「一键自动配装」清理掉的开头 0s~标题结束秒 字幕。"""
        self._auto_configure_silent = bool(silent)
        if not self._is_process_alive() or not self._engine_ready:
            if not silent:
                QMessageBox.information(self, "提示", "批量Reels 渲染引擎尚未就绪。")
            return
        self._send_ctrl_command("restore_trimmed_subtitles", "POST", "/restore-trimmed-subtitles", {})

    def _reset_auto_configure_button(self):
        if hasattr(self, "btn_auto_configure"):
            self.btn_auto_configure.setEnabled(True)
            self.btn_auto_configure.setText("⚡ 一键自动配装")

    def _handle_auto_configure_context(self, ok: bool, data: dict, err: str):
        if not ok or not isinstance(data, dict):
            self._reset_auto_configure_button()
            if not self._auto_configure_silent:
                QMessageBox.warning(self, "一键自动配装失败", f"读取批量Reels当前任务列表失败：\n{err or data.get('error', '未知错误')}")
            return

        live_tasks = list(data.get("tasks") or [])
        subtitle_presets = list(data.get("subtitlePresets") or [])
        if not live_tasks:
            self._reset_auto_configure_button()
            if not self._auto_configure_silent:
                QMessageBox.information(self, "提示", "当前批量Reels队列为空，请先导入 FlowCue 成片或拖入视频后再点击「⚡ 一键自动配装」。")
            return

        from services.reels_card_helper import plan_batch_reels_auto_configure

        title_cards_dir, phone_cards_dir = self._get_configured_card_dirs()
        project_lookup = self._build_project_lookup_by_video()
        plan_bundle = plan_batch_reels_auto_configure(
            live_tasks,
            available_subtitle_presets=subtitle_presets,
            project_lookup_by_video=project_lookup,
            title_cards_dir=title_cards_dir,
            phone_cards_dir=phone_cards_dir,
            apply_subtitle_preset=True,
            apply_title_card=True,
            trim_leading_subtitles=True,
            apply_phone_card=True,
            phone_card_start_sec=30.0,
        )
        self._last_auto_configure_plan = plan_bundle
        self._send_ctrl_command("auto_configure_apply", "POST", "/apply-auto-configure", {"plans": plan_bundle["plans"]})

    def _handle_auto_configure_applied(self, ok: bool, data: dict, err: str):
        self._reset_auto_configure_button()
        if not ok or not isinstance(data, dict):
            if not self._auto_configure_silent:
                QMessageBox.warning(self, "应用配装失败", f"应用一键自动配装时发生错误：\n{err or data.get('error', '未知错误')}")
            return

        plan_bundle = self._last_auto_configure_plan or {"plans": [], "stats": {}}
        upd = int(data.get("updatedTasks") or 0)
        sub_cnt = int(data.get("subtitlePresetsApplied") or 0)
        cards_cnt = int(data.get("totalCardsInjected") or 0)
        sub_rm = int(data.get("totalSubtitlesRemoved") or 0) + int(data.get("totalSubtitlesTrimmed") or 0)
        self.status_badge.setText(f"⚡ 已配装 {upd} 任务 | 字幕预设 {sub_cnt} · 卡片 {cards_cnt} · 清开头字幕 {sub_rm}")

        if not self._auto_configure_silent:
            self._show_auto_configure_report_dialog(plan_bundle, data)

    def _show_auto_configure_report_dialog(self, plan_bundle: dict, apply_res: dict):
        plans = list(plan_bundle.get("plans") or [])
        stats = dict(plan_bundle.get("stats") or {})
        details_by_idx = {
            int(d.get("taskIndex", -1)): d
            for d in (apply_res.get("details") or [])
            if isinstance(d, dict)
        }

        dlg = QDialog(self)
        dlg.setWindowTitle("⚡ 批量Reels 一键自动配装报告")
        dlg.resize(940, 480)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        summary_lbl = QLabel(
            f"共处理 <b>{stats.get('total_tasks', len(plans))}</b> 个任务  ｜  "
            f"🎨 字幕预设命中：<b>{apply_res.get('subtitlePresetsApplied', 0)}</b>  ｜  "
            f"🖼️ 标题卡片命中：<b>{stats.get('title_card_matched', 0)}</b>  ｜  "
            f"✂️ 开头字幕清理：<b>{int(apply_res.get('totalSubtitlesRemoved', 0)) + int(apply_res.get('totalSubtitlesTrimmed', 0))}</b> 处  ｜  "
            f"📞 电话卡片命中：<b>{stats.get('phone_card_matched', 0)}</b>"
            + (f"  ｜  ⚠️ 需留意：<b>{stats.get('warnings_count', 0)}</b> 项" if stats.get("warnings_count", 0) else "")
        )
        summary_lbl.setWordWrap(True)
        summary_lbl.setStyleSheet(
            "font-size: 13px; color: #1E293B; background: #ECFDF5; border: 1px solid #10B981; "
            "border-radius: 6px; padding: 8px 10px;"
        )
        lay.addWidget(summary_lbl)

        dir_hint = QLabel(
            f"📂 标题卡目录：{plan_bundle.get('title_cards_dir') or '（未设置）'}    "
            f"📞 电话卡目录：{plan_bundle.get('phone_cards_dir') or '（未设置）'}"
        )
        dir_hint.setStyleSheet("font-size: 11px; color: #64748B;")
        dir_hint.setWordWrap(True)
        lay.addWidget(dir_hint)

        tbl = QTableWidget(len(plans), 6)
        tbl.setHorizontalHeaderLabels([
            "任务名称 (基准名)", "🎨 字幕预设", "🖼️ 标题卡片 & 时间线", "✂️ 开头字幕清理", "📞 电话卡片 (30s→片尾)", "⚠️ 提示"
        ])
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        tbl.verticalHeader().setVisible(False)
        hdr = tbl.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        tbl.setColumnWidth(1, 130)
        tbl.setColumnWidth(2, 185)
        tbl.setColumnWidth(3, 120)
        tbl.setColumnWidth(4, 165)

        src_map = {"merged_words": "逐词", "segments_words": "逐词", "srt_cue": "SRT", "manual": "手动", "fallback": "默认"}
        for r, p in enumerate(plans):
            det = details_by_idx.get(int(p.get("taskIndex", r)), {})
            tname = str(p.get("taskName") or "")
            tpl = str(p.get("templateName") or "")
            c0 = QTableWidgetItem(f"{tname}\n[{tpl}]" if tpl and tpl != tname else tname)
            c0.setToolTip(str(p.get("videoPath") or ""))
            tbl.setItem(r, 0, c0)

            sub_p = str(p.get("subtitlePreset") or "")
            c1 = QTableWidgetItem(f"✅ {sub_p}" if sub_p else "— 未命中")
            if not sub_p:
                c1.setForeground(QColor("#B45309"))
            tbl.setItem(r, 1, c1)

            tf = str(p.get("titleCardFileName") or "")
            tend = float(p.get("titleCardEndSec") or 0.0)
            tsrc = src_map.get(str(p.get("titleCardAlignSource") or ""), "")
            occ = int(p.get("titleCardOccurrence") or 0)
            occ_tag = f" #{occ}" if occ >= 2 else ""
            if tf:
                c2 = QTableWidgetItem(f"✅ {tf}{occ_tag}\n0.0s → {tend:.2f}s ({tsrc})")
                c2.setToolTip(str(p.get("titleCardPath") or ""))
            else:
                c2 = QTableWidgetItem("— 未命中")
                c2.setForeground(QColor("#B45309"))
            tbl.setItem(r, 2, c2)

            rm_n = int(det.get("subtitlesRemoved") or 0)
            tr_n = int(det.get("subtitlesTrimmed") or 0)
            cut_s = float(det.get("trimCutoffSec") or p.get("trimSubtitleBeforeSec") or 0.0)
            if rm_n > 0 or tr_n > 0:
                parts = []
                if rm_n > 0:
                    parts.append(f"删 {rm_n} 句")
                if tr_n > 0:
                    parts.append(f"截 {tr_n} 句")
                c3 = QTableWidgetItem(f"✂️ {' / '.join(parts)}\n(0~{cut_s:.2f}s)")
            elif cut_s > 0:
                c3 = QTableWidgetItem(f"✓ 0~{cut_s:.2f}s 无重叠")
            else:
                c3 = QTableWidgetItem("—")
            tbl.setItem(r, 3, c3)

            pf = str(p.get("phoneCardFileName") or "")
            p_start = float(p.get("phoneCardStartSec") or 30.0)
            if p.get("phoneCardSkippedShort"):
                c4 = QTableWidgetItem(f"⏭️ 视频≤{p_start:.0f}s跳过")
            elif pf:
                c4 = QTableWidgetItem(f"✅ {pf}\n{p_start:.0f}s → 片尾")
                c4.setToolTip(str(p.get("phoneCardPath") or ""))
            else:
                c4 = QTableWidgetItem("— 未命中")
                c4.setForeground(QColor("#B45309"))
            tbl.setItem(r, 4, c4)

            warns = list(p.get("warnings") or [])
            c5 = QTableWidgetItem("；".join(warns) if warns else "✅ 全部就绪")
            if warns:
                c5.setForeground(QColor("#B91C1C"))
            else:
                c5.setForeground(QColor("#047857"))
            tbl.setItem(r, 5, c5)
            tbl.setRowHeight(r, 42)

        lay.addWidget(tbl, 1)

        btn_row = QHBoxLayout()
        btn_dirs = QPushButton("⚙️ 设置卡片目录")
        btn_dirs.clicked.connect(lambda: (dlg.accept(), self._open_card_paths_settings()))
        btn_row.addWidget(btn_dirs)

        btn_undo = QPushButton("↩️ 还原本次开头字幕")
        btn_undo.clicked.connect(lambda: (self.restore_trimmed_opening_subtitles(), dlg.accept()))
        btn_row.addWidget(btn_undo)

        btn_row.addStretch()
        btn_ok = QPushButton("✅ 完成")
        btn_ok.setStyleSheet(
            "QPushButton { background: #059669; color: white; font-weight: bold; padding: 6px 18px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background: #047857; }"
        )
        btn_ok.clicked.connect(dlg.accept)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)
        dlg.exec()

    def _enrich_payload_with_cards(self, payload: dict) -> dict:
        """Ensures single/batch payloads pushed from Video Compare also attach ready title/phone PNG card overlays."""
        if not isinstance(payload, dict):
            return payload
        if payload.get("reels_card_overlays"):
            return payload
        out = dict(payload)
        pdir = str(out.get("project_dir") or "").strip()
        if not pdir:
            out_dir = str(out.get("output_dir") or "").strip()
            if out_dir and os.path.basename(os.path.normpath(out_dir)).lower() == "merged_output":
                pdir = os.path.dirname(os.path.normpath(out_dir))
            elif out.get("video_path"):
                vp_parent = os.path.dirname(os.path.normpath(str(out["video_path"])))
                if os.path.basename(vp_parent).lower() == "merged_output":
                    pdir = os.path.dirname(vp_parent)
        if pdir and os.path.isdir(pdir):
            try:
                from models.project_model import ProjectModel
                from services.reels_card_helper import build_reels_card_overlays
                cfg = self.config_manager or getattr(self.window(), "config_manager", None)
                t_dir = str(getattr(cfg, "reels_title_cards_dir", "") or "").strip() if cfg else ""
                p_dir = str(getattr(cfg, "reels_phone_cards_dir", "") or "").strip() if cfg else ""
                pm = ProjectModel(Path(pdir))
                ci = build_reels_card_overlays(
                    pm,
                    title_cards_dir=t_dir,
                    phone_cards_dir=p_dir,
                    merged_words=out.get("words") or [],
                    srt_path=out.get("srt_path") or "",
                    video_duration=float(out.get("duration") or 0.0),
                )
                out["project_dir"] = pdir
                out["cards_info"] = ci
                out["reels_card_overlays"] = list(ci.get("overlays") or [])
            except Exception:
                pass
        return out

    def _on_import_selected_merged_project(self):
        payload = self.merged_project_combo.currentData()
        if not payload or not isinstance(payload, dict):
            QMessageBox.information(self, "提示", "请先在「🎬 视频与文案比对」中点击「🎬 一键合并拼接成片 (+SRT)」生成成片。")
            return
        self.load_flowcue_merged_task(payload)

    def _on_import_all_merged_projects(self):
        if not self._found_found_items:
            QMessageBox.information(self, "提示", "暂无已合成的成片项目。")
            return
        self.load_flowcue_merged_tasks_batch(self._found_found_items)

    def _on_clear_all_reels_tasks(self):
        if not self._is_process_alive() or not self._engine_ready:
            QMessageBox.information(self, "提示", "批量Reels 引擎尚未就绪。")
            return
        reply = QMessageBox.question(
            self,
            "🗑️ 确认清空所有任务",
            "确定要清空当前「批量Reels」中的所有任务吗？\n\n"
            "• 仅清空批量Reels当前工作队列，不会删除您电脑上的成片视频与SRT文件；\n"
            "• 清空后重启软件不会再自动恢复这批旧任务，直到您再次点击「批量拼接」或「导入全部已合成片」。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.refresh_merged_projects_list()
        archive_paths = [
            item.get("video_path", "")
            for item in (self._found_found_items or [])
            if isinstance(item, dict) and item.get("video_path")
        ]
        self._send_ctrl_command("clear_all_tasks", "POST", "/clear-all-tasks", {"archive_paths": archive_paths})

    def _sync_archived_projects_to_reels(self, *, refresh: bool = True):
        """将当前存储路径下存在的项目成片存档与批量Reels队列同步（自动保留/恢复未删除存档，清理已删项目的残留任务）。"""
        if not self._is_process_alive() or not self._engine_ready:
            return
        if refresh:
            self.refresh_merged_projects_list()
        tasks_list = list(self._found_found_items or [])
        self._send_ctrl_command(
            "sync_archived_tasks",
            "POST",
            "/sync-archived-tasks",
            {"items": tasks_list, "tasks": tasks_list},
        )

    def load_flowcue_merged_task(self, payload: dict):
        """确保引擎启动并将单条成片 + SRT + 逐词时间轴 + 标题/电话卡片覆层直接推入批量Reels。"""
        if not payload:
            return
        enriched = self._enrich_payload_with_cards(payload)
        self.refresh_merged_projects_list()
        if not self._is_process_alive():
            self._pending_tasks.append(enriched)
            self.ensure_engine_started()
            return
        if not self._engine_ready:
            self._pending_tasks.append(enriched)
            return
        self._send_ctrl_command("load_task", "POST", "/load-task", enriched)

    def load_flowcue_merged_tasks_batch(self, payloads: list):
        """确保引擎启动并将多条成片 + SRT + 逐词时间轴 + 标题/电话卡片覆层一次性批量推入批量Reels。"""
        valid = [self._enrich_payload_with_cards(p) for p in (payloads or []) if isinstance(p, dict) and p.get("video_path")]
        if not valid:
            return
        self.refresh_merged_projects_list()
        if not self._is_process_alive():
            self._pending_batch_tasks.extend(valid)
            self.ensure_engine_started()
            return
        if not self._engine_ready:
            self._pending_batch_tasks.extend(valid)
            return
        if hasattr(self, "status_badge"):
            self.status_badge.setText(f"⏳ 正在批量导入 {len(valid)} 个成片到批量Reels...")
        self._send_ctrl_command("load_tasks_batch", "POST", "/load-tasks-batch", {"tasks": valid})

    def _flush_pending_tasks(self):
        if self._pending_batch_tasks:
            batch_items = list(self._pending_batch_tasks)
            self._pending_batch_tasks.clear()
            self._send_ctrl_command("load_tasks_batch", "POST", "/load-tasks-batch", {"tasks": batch_items})
        while self._pending_tasks:
            task_payload = self._pending_tasks.pop(0)
            self._send_ctrl_command("load_task", "POST", "/load-task", task_payload)

    def restart_engine(self):
        self.shutdown()
        QTimer.singleShot(300, self.ensure_engine_started)

    def shutdown(self):
        """在 FlowCue 关闭或重启引擎时安全清理 Electron 子进程"""
        self._poll_timer.stop()
        if self.embedded_container is not None:
            try:
                self.host_layout.removeWidget(self.embedded_container)
                self.embedded_container.setParent(None)
                self.embedded_container.deleteLater()
            except Exception:
                pass
            self.embedded_container = None
        self.embedded_qwindow = None
        self.embedded_hwnd = 0
        self._engine_ready = False

        if self.electron_proc is not None:
            try:
                if self.electron_proc.poll() is None:
                    if sys.platform == "win32":
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(self.electron_proc.pid)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW,
                        )
                    else:
                        self.electron_proc.terminate()
            except Exception:
                pass
            self.electron_proc = None
