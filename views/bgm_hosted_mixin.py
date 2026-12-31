# -*- coding: utf-8 -*-
"""
🎵 Gemini 网页纯音乐 · 全局托管调度混入 (BgmHostedMixin)

全面对标 `views/hosted/*` (HostedModeWidget) 的交互与调度架构：
1. 双模式运行：
   - 手动打开浏览器后点击「⚡ 一键开始」直接向在线 Gemini 窗口派发任务；
   - 点击「🌐 单窗并发」调用 `BrowserWaveScheduler(rolling_pool=True, platform="gemini")`，
     自动错开其他模块占用锁、优先接管已在线窗口（绝不重复开双窗）、空窗/完单/异常立即自动关窗并秒补下一窗口。
2. 全链路防呆与状态可视化：
   - 在线 Gemini 浏览器表 + 纯音乐任务队列表 左右/上下双栏布局；
   - 双击浏览器行或任务行的「分配浏览器」列立即置顶激活对应浏览器窗口（并弹出红横幅）；
   - 一键识别开关、刷新探测、按分组开窗（严防同一分身重复打开）、一键分配/清空分配、
     一键关闭浏览器（`CloseConfirmDialog`）、防休眠循环巡航、可折叠实时日志抽屉；
   - 主动就绪探针 (`get_points` + `wake: True`) + 全链路卡死看门狗 (20s 唤醒 / 45s 无响应回收 / 120s 断心跳 / 380s 总超时)。
"""
from __future__ import annotations

import base64
import json
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QBrush, QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from models.browser_manager_model import DEFAULT_GEMINI_URL, attach_launch_profile_tag
from services.browser_launcher import (
    BrowserWaveScheduler,
    close_browser_profile,
    get_browser_lease_manager,
    is_profile_safe_to_close,
    launch_browser_profile,
)
from views.ui_widgets import CollapsibleLogDrawer, CompactPaneHeader

GREEN, RED, YELLOW, BLUE, GRAY = "#DCFCE7", "#FEE2E2", "#FEF9C3", "#DBEAFE", "#F3F4F6"

_BGM_STARTUP_RETRYABLE_RE = re.compile(
    r"未找到 Gemini 底部|输入框加载超时|页面尚未就绪|页面可能仍在加载|页面正在加载|"
    r"标签页已断开连接|ws_not_connected|ack_timeout|未出现.*菜单",
    re.IGNORECASE,
)
_BGM_ACCOUNT_QUOTA_OR_LOGIN_RE = re.compile(
    r"配额|已达到上限|rate\s*limit|quota|请先登录|未登录|sign\s*in|log\s*in",
    re.IGNORECASE,
)
_BGM_NO_MUSIC_FEATURE_RE = re.compile(r"未找到「制作音乐」|已开放 Gemini 音乐")


def _tab_mod():
    """Resolve `views.bgm_library_tab` so unit tests patching its symbols work seamlessly."""
    return sys.modules.get("views.bgm_library_tab")


def _call_launcher(profile: dict, target_url: str, *, attach_profile_tag: bool = False) -> tuple[bool, str]:
    mod = _tab_mod()
    fn = getattr(mod, "launch_browser_profile", launch_browser_profile) if mod is not None else launch_browser_profile
    try:
        return fn(profile, target_url, attach_profile_tag=attach_profile_tag, platform="gemini")
    except TypeError:
        return fn(profile, target_url, attach_profile_tag=attach_profile_tag)


def _msgbox():
    mod = _tab_mod()
    return getattr(mod, "QMessageBox", QMessageBox) if mod is not None else QMessageBox


class BgmHostedMixin:
    """Global-Hosted parity mixin for Gemini Web pure-music generation."""

    _BGM_OWNER_ID = "bgm_gemini_adopted"
    _BGM_OWNER_LABEL = "🎵 Gemini生乐"

    def _init_hosted_state(self) -> None:
        ws_dir = getattr(self.mw, "workspace_dir", None) if self.mw is not None else None
        self.aliases_file = (Path(ws_dir) / "account_aliases.json") if ws_dir else None
        self.aliases: dict[str, str] = {}
        self._load_aliases()

        self._running_batch_id: str | None = None
        self._rolling_mode: bool = False
        self._rolling_only_task_ids: set[str] | None = None
        self._rolling_auto_close: bool = True
        self._wave_scheduler: BrowserWaveScheduler | None = None
        self._adopted_rolling_cids: set[str] = set()
        self._adopted_leased_pids: list[str] = []
        self._rolling_probes: dict[str, dict[str, Any]] = {}
        self._task_watchdogs: dict[str, dict[str, Any]] = {}
        self._closing_cids: set[str] = set()

        self._active_client_tasks: dict[str, str] = {}
        self._task_assigned_cid: dict[str, str] = {}
        self._client_planned_tids: dict[str, list[str]] = {}
        self._client_done_counts: dict[str, int] = {}
        self._client_profile_map: dict[str, str] = {}
        self._profile_launch_ts: dict[str, float] = {}
        self._client_connected_ts: dict[str, float] = {}
        self._client_ready_at: dict[str, float] = {}
        self._pending_launch_profiles: list[dict[str, Any]] = []
        self._task_retry_counts: dict[str, int] = {}
        self._task_startup_requeues: dict[str, int] = {}
        self._task_retry_after: dict[str, float] = {}
        self._task_tried_clients: dict[str, set[str]] = {}
        self._client_consec_fails: dict[str, int] = {}
        self._excluded_clients: set[str] = set()
        self._excluded_profiles: set[str] = set()
        self._browser_row_cids: list[str] = []

        # 巡航状态
        self._cruise_active: bool = False
        self._cruise_loop_mode: bool = False
        self._cruise_round: int = 0
        self._cruise_queue: list[dict[str, Any]] = []
        self._cruise_total_in_round: int = 0
        self._cruise_current_idx: int = 0
        self._cruise_waiting_next_round: bool = False
        self._cruise_next_round_deadline: float = 0.0

        self._dispatch_timer = QTimer(self)
        self._dispatch_timer.setSingleShot(True)
        self._dispatch_timer.timeout.connect(self._dispatch_next_tasks)

        self._launch_timer = QTimer(self)
        self._launch_timer.setSingleShot(True)
        self._launch_timer.timeout.connect(self._launch_next_queued_profile)

        self._badge_timer = QTimer(self)
        self._badge_timer.setInterval(1000)
        self._badge_timer.timeout.connect(self._on_badge_tick)

        self._probe_timer = QTimer(self)
        self._probe_timer.setInterval(2500)
        self._probe_timer.timeout.connect(self._poll_rolling_probes)

        self._watchdog_timer = QTimer(self)
        self._watchdog_timer.setInterval(5000)
        self._watchdog_timer.timeout.connect(self._poll_watchdogs)

        self._cruise_step_timer = QTimer(self)
        self._cruise_step_timer.setSingleShot(True)
        self._cruise_step_timer.timeout.connect(self._cruise_step)

        self._cruise_wait_timer = QTimer(self)
        self._cruise_wait_timer.setInterval(1000)
        self._cruise_wait_timer.timeout.connect(self._cruise_wait_tick)

        self._layout_orientation = str(
            getattr(self.config_manager, "bgm_layout_orientation", "horizontal") or "horizontal"
        ).lower()
        if self._layout_orientation not in ("horizontal", "vertical"):
            self._layout_orientation = "horizontal"

    # ── Helpers: Aliases, Styling, Logging ────────────────────────────────────

    @staticmethod
    def _hbtn(text: str, color: str, hover: str, compact: bool = False) -> QPushButton:
        b = QPushButton(text)
        pad = "3px 7px" if compact else "5px 11px"
        fs = "11px" if compact else "12px"
        b.setStyleSheet(
            f"QPushButton {{ background-color: {color}; color: white; font-weight: bold; "
            f"padding: {pad}; font-size: {fs}; border-radius: 4px; border: none; }}"
            f"QPushButton:hover {{ background-color: {hover}; }} "
            f"QPushButton:disabled {{ background-color: #9CA3AF; color: #E5E7EB; }}"
        )
        return b

    @staticmethod
    def _put_cell(tbl: QTableWidget, row: int, col: int, text: str, bg: str | None = None, *, tip: str = "", center: bool = False) -> None:
        it = QTableWidgetItem(str(text or ""))
        if bg:
            it.setBackground(QBrush(QColor(bg)))
            it.setForeground(QBrush(QColor("#1E293B")))
        if tip:
            it.setToolTip(tip)
        if center:
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        tbl.setItem(row, col, it)

    def _log(self, msg: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        if hasattr(self, "log_drawer") and self.log_drawer is not None:
            self.log_drawer.append_log(line)

    def _load_aliases(self) -> None:
        if not self.aliases_file or not self.aliases_file.exists():
            self.aliases = {}
            return
        try:
            data = json.loads(self.aliases_file.read_text(encoding="utf-8"))
            self.aliases = data if isinstance(data, dict) else {}
        except Exception:
            self.aliases = {}

    def _save_aliases(self) -> None:
        if not self.aliases_file:
            return
        try:
            self.aliases_file.write_text(json.dumps(self.aliases, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    @staticmethod
    def _iid(c: dict | None) -> str:
        return str((c or {}).get("instance_id") or (c or {}).get("iid") or "").strip()

    @staticmethod
    def _email(c: dict | None) -> str:
        return str((c or {}).get("email") or "").strip()

    def _alias(self, c: dict | None) -> str:
        if not isinstance(c, dict):
            return ""
        iid = self._iid(c)
        if iid and self.aliases.get(iid):
            return str(self.aliases[iid])
        if c.get("instance_name"):
            return str(c["instance_name"])
        em = self._email(c)
        if em and self.aliases.get(em):
            return str(self.aliases[em])
        return ""

    def _label(self, c: dict | None) -> str:
        if not isinstance(c, dict):
            return ""
        iid = self._iid(c)
        alias = self._alias(c)
        em = self._email(c)
        prof = str(c.get("profile") or "").strip()
        head = iid or em or str(c.get("client_id") or "")
        if alias:
            head = f"{head}（{alias}）"
        parts = [head]
        if prof and prof not in ("未知端口",):
            parts.append(prof)
        if iid and em:
            parts.append(em)
        return " · ".join(parts)

    # ── Settings Dialog ───────────────────────────────────────────────────────

    def _init_bgm_settings_dialog(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("⚙️ Gemini 纯音乐托管参数设置")
        dlg.setMinimumWidth(520)
        outer = QVBoxLayout(dlg)
        outer.setContentsMargins(14, 14, 14, 14)
        outer.setSpacing(10)

        cm = self.config_manager
        init_conc = getattr(cm, "bgm_max_concurrency", 3) if cm else 3
        init_warm = getattr(cm, "bgm_launch_warmup_sec", 15) if cm else 15
        init_retries = getattr(cm, "bgm_max_retries", 2) if cm else 2
        init_max_tasks = getattr(cm, "bgm_max_tasks_per_browser", 0) if cm else 0
        init_auto_close = bool(getattr(cm, "bgm_auto_close_window", True)) if cm else True
        init_activate = bool(getattr(cm, "bgm_activate_on_dispatch", True)) if cm else True
        init_auto_cruise = bool(getattr(cm, "bgm_auto_cruise", True)) if cm else True
        init_dwell = float(getattr(cm, "bgm_cruise_dwell_sec", 1.5)) if cm else 1.5
        init_interval = float(getattr(cm, "bgm_cruise_interval_min", 2.0)) if cm else 2.0
        init_timeout = int(getattr(cm, "bgm_connect_timeout_sec", 60)) if cm else 60

        g1 = QGroupBox("① 并发、预热与重试策略")
        gl1 = QGridLayout(g1)
        gl1.setSpacing(8)

        gl1.addWidget(QLabel("最大并发窗口:"), 0, 0)
        self.spin_concurrency = QSpinBox()
        self.spin_concurrency.setRange(1, 12)
        self.spin_concurrency.setValue(max(1, min(12, 3 if init_conc is None else int(init_conc))))
        self.spin_concurrency.setSuffix(" 窗")
        self.spin_concurrency.setToolTip("同时运行的 Gemini 浏览器分身数量")
        self.spin_concurrency.valueChanged.connect(self._on_batch_settings_changed)
        gl1.addWidget(self.spin_concurrency, 0, 1)

        gl1.addWidget(QLabel("新窗启动预热:"), 0, 2)
        self.spin_warmup = QSpinBox()
        self.spin_warmup.setRange(0, 120)
        self.spin_warmup.setValue(max(0, min(120, 15 if init_warm is None else int(init_warm))))
        self.spin_warmup.setSuffix(" s")
        self.spin_warmup.setToolTip("新开 Gemini 浏览器后预留的页面渲染缓冲时间（建议 ≥15 秒）")
        self.spin_warmup.valueChanged.connect(self._on_batch_settings_changed)
        gl1.addWidget(self.spin_warmup, 0, 3)

        gl1.addWidget(QLabel("失败自动重试:"), 1, 0)
        self.spin_max_retries = QSpinBox()
        self.spin_max_retries.setRange(0, 5)
        self.spin_max_retries.setValue(max(0, min(5, 2 if init_retries is None else int(init_retries))))
        self.spin_max_retries.setSuffix(" 次")
        self.spin_max_retries.setToolTip("单条配乐任务失败或超时后的自动重试次数（优先换窗）")
        self.spin_max_retries.valueChanged.connect(self._on_batch_settings_changed)
        gl1.addWidget(self.spin_max_retries, 1, 1)

        gl1.addWidget(QLabel("单窗最多生成:"), 1, 2)
        self.spin_max_tasks_per_browser = QSpinBox()
        self.spin_max_tasks_per_browser.setRange(0, 50)
        self.spin_max_tasks_per_browser.setValue(max(0, min(50, int(init_max_tasks or 0))))
        self.spin_max_tasks_per_browser.setSpecialValueText("不限")
        self.spin_max_tasks_per_browser.setSuffix(" 首")
        self.spin_max_tasks_per_browser.setToolTip("单个浏览器窗口最多生成多少首后自动关闭换新窗（0=不限，直到队列空或额度耗尽）")
        self.spin_max_tasks_per_browser.valueChanged.connect(self._on_batch_settings_changed)
        gl1.addWidget(self.spin_max_tasks_per_browser, 1, 3)

        gl1.addWidget(QLabel("上线等待超时:"), 2, 0)
        self.spin_connect_timeout = QSpinBox()
        self.spin_connect_timeout.setRange(15, 300)
        self.spin_connect_timeout.setValue(max(15, min(300, int(init_timeout or 60))))
        self.spin_connect_timeout.setSuffix(" s")
        self.spin_connect_timeout.valueChanged.connect(self._on_batch_settings_changed)
        gl1.addWidget(self.spin_connect_timeout, 2, 1)
        outer.addWidget(g1)

        g2 = QGroupBox("② 自动化防呆与防休眠巡航")
        gl2 = QGridLayout(g2)
        gl2.setSpacing(8)
        self.chk_auto_close_window = QCheckBox("单窗任务完成、空窗或账号异常时自动关闭该浏览器窗口")
        self.chk_auto_close_window.setChecked(init_auto_close)
        self.chk_auto_close_window.stateChanged.connect(self._on_batch_settings_changed)
        gl2.addWidget(self.chk_auto_close_window, 0, 0, 1, 4)

        self.chk_activate_on_dispatch = QCheckBox("派发任务时静默唤醒并激活目标浏览器标签页（防止后台渲染停顿）")
        self.chk_activate_on_dispatch.setChecked(init_activate)
        self.chk_activate_on_dispatch.stateChanged.connect(self._on_batch_settings_changed)
        gl2.addWidget(self.chk_activate_on_dispatch, 1, 0, 1, 4)

        self.chk_auto_cruise = QCheckBox("批量生乐期间自动开启防休眠循环巡航（队列结束后自动停止）")
        self.chk_auto_cruise.setChecked(init_auto_cruise)
        self.chk_auto_cruise.stateChanged.connect(self._on_batch_settings_changed)
        gl2.addWidget(self.chk_auto_cruise, 2, 0, 1, 4)

        gl2.addWidget(QLabel("单窗停留:"), 3, 0)
        self.spin_cruise_dwell = QDoubleSpinBox()
        self.spin_cruise_dwell.setRange(0.5, 30.0)
        self.spin_cruise_dwell.setSingleStep(0.5)
        self.spin_cruise_dwell.setDecimals(1)
        self.spin_cruise_dwell.setValue(max(0.5, min(30.0, init_dwell)))
        self.spin_cruise_dwell.setSuffix(" s")
        self.spin_cruise_dwell.valueChanged.connect(self._on_batch_settings_changed)
        gl2.addWidget(self.spin_cruise_dwell, 3, 1)

        gl2.addWidget(QLabel("巡航间隔:"), 3, 2)
        self.spin_cruise_interval = QDoubleSpinBox()
        self.spin_cruise_interval.setRange(0.5, 60.0)
        self.spin_cruise_interval.setSingleStep(0.5)
        self.spin_cruise_interval.setDecimals(1)
        self.spin_cruise_interval.setValue(max(0.5, min(60.0, init_interval)))
        self.spin_cruise_interval.setSuffix(" 分钟")
        self.spin_cruise_interval.valueChanged.connect(self._on_batch_settings_changed)
        gl2.addWidget(self.spin_cruise_interval, 3, 3)
        outer.addWidget(g2)

        foot = QHBoxLayout()
        foot.addWidget(QLabel("💡 所有参数修改后立即自动保存"))
        foot.addStretch(1)
        btn_ok = self._hbtn("✅ 完成", "#16A34A", "#15803D")
        btn_ok.clicked.connect(dlg.accept)
        foot.addWidget(btn_ok)
        outer.addLayout(foot)
        self.bgm_settings_dialog = dlg

    def open_settings_dialog(self) -> None:
        if hasattr(self, "bgm_settings_dialog") and self.bgm_settings_dialog:
            self.bgm_settings_dialog.exec()
            self._on_batch_settings_changed()

    def _update_param_summary(self) -> None:
        if not hasattr(self, "lbl_param_summary"):
            return
        cap = int(self.spin_max_tasks_per_browser.value()) if hasattr(self, "spin_max_tasks_per_browser") else 0
        cap_s = f"{cap}首/窗" if cap > 0 else "不限首"
        ac_s = "完单关窗" if (hasattr(self, "chk_auto_close_window") and self.chk_auto_close_window.isChecked()) else "保留窗口"
        self.lbl_param_summary.setText(
            f"并发 {self._max_concurrency()} 窗 · 预热 {self._warmup_seconds()}s · 重试 {self._max_retries()} 次 · {cap_s} · {ac_s}"
        )

    def _on_batch_settings_changed(self) -> None:
        cm = self.config_manager
        if cm is not None:
            cm.bgm_max_concurrency = int(self.spin_concurrency.value())
            cm.bgm_launch_warmup_sec = int(self.spin_warmup.value())
            cm.bgm_max_retries = int(self.spin_max_retries.value())
            if hasattr(self, "spin_max_tasks_per_browser"):
                cm.bgm_max_tasks_per_browser = int(self.spin_max_tasks_per_browser.value())
            if hasattr(self, "chk_auto_close_window"):
                cm.bgm_auto_close_window = bool(self.chk_auto_close_window.isChecked())
            if hasattr(self, "chk_activate_on_dispatch"):
                cm.bgm_activate_on_dispatch = bool(self.chk_activate_on_dispatch.isChecked())
            if hasattr(self, "chk_auto_cruise"):
                cm.bgm_auto_cruise = bool(self.chk_auto_cruise.isChecked())
            if hasattr(self, "spin_cruise_dwell"):
                cm.bgm_cruise_dwell_sec = round(float(self.spin_cruise_dwell.value()), 1)
            if hasattr(self, "spin_cruise_interval"):
                cm.bgm_cruise_interval_min = round(float(self.spin_cruise_interval.value()), 1)
            if hasattr(self, "spin_connect_timeout"):
                cm.bgm_connect_timeout_sec = int(self.spin_connect_timeout.value())
            cm.bgm_layout_orientation = self._layout_orientation
            try:
                cm.save()
            except Exception:
                pass
        self._update_param_summary()
        if self._running_batch_id:
            self._schedule_dispatch(200)

    # ── Generate Sub-Tab UI (Full Global-Hosted Parity) ───────────────────────

    def _build_generate_subtab(self) -> QWidget:
        self._init_bgm_settings_dialog()
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(5)

        # Row 1: Compact toolbar matching HostedModeWidget
        bar = QHBoxLayout()
        bar.setSpacing(4)

        self.btn_recognize = self._hbtn("🔌 识别", "#0EA5E9", "#0284C7", compact=True)
        self.btn_recognize.setToolTip("开启/停止识别 Gemini 浏览器插件连接")
        self.btn_recognize.clicked.connect(self.on_toggle_recognition)
        bar.addWidget(self.btn_recognize)

        self.btn_refresh_browsers = self._hbtn("🔄 刷新探测", "#059669", "#047857", compact=True)
        self.btn_refresh_browsers.setToolTip("向所有在线 Gemini 浏览器发送就绪与登录状态探测")
        self.btn_refresh_browsers.clicked.connect(self.on_refresh_gemini_browsers)
        bar.addWidget(self.btn_refresh_browsers)

        bar.addWidget(QLabel("分组:"))
        self.cmb_group = QComboBox()
        self.cmb_group.setMinimumWidth(115)
        self.cmb_group.setMaximumWidth(160)
        self.cmb_group.currentIndexChanged.connect(self._on_group_changed)
        bar.addWidget(self.cmb_group)

        self.btn_open_gemini = self._hbtn("🌐 打开 Gemini", "#0284C7", "#0369A1", compact=True)
        self.btn_open_gemini.setToolTip("从当前分组拉起下一个未打开的 Gemini 分身（严防重复开双窗）")
        self.btn_open_gemini.clicked.connect(self._on_open_gemini_browser)
        bar.addWidget(self.btn_open_gemini)

        self.btn_allocate = self._hbtn("📌 分配任务", "#2563EB", "#1D4ED8", compact=True)
        self.btn_allocate.setToolTip("将待生成纯音乐任务均衡预分配给当前在线的 Gemini 主窗口")
        self.btn_allocate.clicked.connect(self.on_allocate_tasks)
        bar.addWidget(self.btn_allocate)

        self.btn_start_gen = self._hbtn("⚡ 一键开始", "#4F46E5", "#4338CA", compact=True)
        self.btn_start_gen.setToolTip("优先在已打开的在线 Gemini 窗口上直接开始生成（无在线窗口时可自动拉起）")
        self.btn_start_gen.clicked.connect(self._on_start_online_clicked)
        bar.addWidget(self.btn_start_gen)

        self.btn_gemini_wave = self._hbtn("🌐 单窗并发", "#0D9488", "#0F766E", compact=True)
        self.btn_gemini_wave.setToolTip("对标全局托管：按最大同时在线窗口数动态滚动调度，完单/空窗/异常立即关窗并补开下一个分身")
        self.btn_gemini_wave.clicked.connect(self.on_gemini_wave_start)
        bar.addWidget(self.btn_gemini_wave)

        self.btn_stop_gen = self._hbtn("⏹ 停止", "#DC2626", "#B91C1C", compact=True)
        self.btn_stop_gen.setEnabled(False)
        self.btn_stop_gen.clicked.connect(self.stop_batch_generation)
        bar.addWidget(self.btn_stop_gen)

        self.btn_cruise_loop = self._hbtn("🔁 巡航", "#7C3AED", "#6D28D9", compact=True)
        self.btn_cruise_loop.setToolTip("定时激活执行中的 Gemini 浏览器窗口，防止长时间后台休眠")
        self.btn_cruise_loop.clicked.connect(lambda: self.start_cruise(loop_mode=True))
        bar.addWidget(self.btn_cruise_loop)

        self.btn_cruise_stop = self._hbtn("⏹ 停巡", "#DC2626", "#B91C1C", compact=True)
        self.btn_cruise_stop.setEnabled(False)
        self.btn_cruise_stop.clicked.connect(lambda: self.stop_cruise(finished_naturally=False))
        bar.addWidget(self.btn_cruise_stop)

        self.btn_bgm_settings = self._hbtn("⚙️ 参数", "#475569", "#334155", compact=True)
        self.btn_bgm_settings.clicked.connect(self.open_settings_dialog)
        bar.addWidget(self.btn_bgm_settings)

        bar.addStretch(1)
        self.btn_toggle_layout = self._hbtn("⬓ 上下", "#334155", "#1E293B", compact=True)
        self.btn_toggle_layout.clicked.connect(self.toggle_split_orientation)
        bar.addWidget(self.btn_toggle_layout)
        root.addLayout(bar)

        # Row 2: Live status & summary line
        stat = QHBoxLayout()
        stat.setSpacing(10)
        self.lbl_online_gemini = QLabel("Gemini 在线: 0")
        self.lbl_online_gemini.setStyleSheet(
            "font-size: 11px; font-weight: bold; color: #475569; background: #E2E8F0; "
            "padding: 2px 8px; border-radius: 10px;"
        )
        stat.addWidget(self.lbl_online_gemini)

        self.lbl_task_summary = QLabel("队列：0 项")
        self.lbl_task_summary.setStyleSheet("font-size: 11px; font-weight: bold; color: #334155;")
        stat.addWidget(self.lbl_task_summary)

        self.lbl_param_summary = QLabel("")
        self.lbl_param_summary.setStyleSheet("font-size: 11px; color: #64748B;")
        self.lbl_param_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        stat.addWidget(self.lbl_param_summary, 1)

        self.lbl_wave_status = QLabel("")
        self.lbl_wave_status.setStyleSheet("font-size: 11px; font-weight: bold; color: #0D9488;")
        stat.addWidget(self.lbl_wave_status)

        self.lbl_cruise_status = QLabel("")
        self.lbl_cruise_status.setStyleSheet("font-size: 11px; font-weight: bold; color: #6D28D9;")
        stat.addWidget(self.lbl_cruise_status)
        root.addLayout(stat)
        self._update_param_summary()

        # Row 3: Dual-pane splitter (Online Browsers + Music Queue)
        self.gen_split = QSplitter(Qt.Orientation.Horizontal)

        bw = QWidget()
        bl = QVBoxLayout(bw)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(3)
        bhdr = CompactPaneHeader("🌐 在线 Gemini 浏览器")
        b_loc = self._hbtn("📍 定位", "#B45309", "#92400E", compact=True)
        b_loc.setToolTip("置顶激活选中的 Gemini 浏览器（也可直接双击表格行）")
        b_loc.clicked.connect(self.on_locate_selected_browser)
        bhdr.add_widget(b_loc)

        b_ren = self._hbtn("✏️ 备注", "#4B5563", "#374151", compact=True)
        b_ren.clicked.connect(self.on_rename_selected_browser)
        bhdr.add_widget(b_ren)

        b_cls = self._hbtn("🔴 一键关闭浏览器", "#DC2626", "#B91C1C", compact=True)
        b_cls.clicked.connect(self.on_close_browsers_dialog)
        bhdr.add_widget(b_cls)
        bl.addWidget(bhdr)

        self.tbl_browsers = QTableWidget(0, 7)
        self.tbl_browsers.setHorizontalHeaderLabels(["状态", "浏览器ID", "配置", "账号", "当前任务", "已分配", "进度"])
        self._setup_hosted_table(self.tbl_browsers, stretch_cols=(1, 4, 6))
        self.tbl_browsers.cellDoubleClicked.connect(self._on_browser_double_clicked)
        bl.addWidget(self.tbl_browsers)
        self.gen_split.addWidget(bw)

        tw = QWidget()
        tl = QVBoxLayout(tw)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(3)
        thdr = CompactPaneHeader("🎵 纯音乐生成队列")
        btn_new = self._hbtn("➕ 新建", "#0D9488", "#0F766E", compact=True)
        btn_new.clicked.connect(self._on_new_task)
        thdr.add_widget(btn_new)

        btn_retry = self._hbtn("🔁 重试失败", "#EA580C", "#C2410C", compact=True)
        btn_retry.clicked.connect(self._on_retry_failed_tasks)
        thdr.add_widget(btn_retry)

        btn_clr_plan = self._hbtn("🧹 清空分配", "#6B7280", "#4B5563", compact=True)
        btn_clr_plan.clicked.connect(self.on_clear_plan)
        thdr.add_widget(btn_clr_plan)

        btn_del = self._hbtn("🗑️ 删除", "#DC2626", "#B91C1C", compact=True)
        btn_del.clicked.connect(self._on_delete_selected_tasks)
        thdr.add_widget(btn_del)
        tl.addWidget(thdr)

        self.tbl_tasks = QTableWidget(0, 7)
        self.tbl_tasks.setHorizontalHeaderLabels(["状态", "曲名", "标签", "分配浏览器（双击激活）", "实时进度 / 错误", "关联项目", "产出入库"])
        self._setup_hosted_table(self.tbl_tasks, stretch_cols=(3, 4))
        self.tbl_tasks.cellDoubleClicked.connect(self._on_task_table_double_clicked)
        tl.addWidget(self.tbl_tasks)
        self.gen_split.addWidget(tw)

        self._apply_split_orientation(self._layout_orientation)
        root.addWidget(self.gen_split, stretch=1)

        # Row 4: Collapsible log drawer
        self.log_drawer = CollapsibleLogDrawer("Gemini 生乐实时日志", default_expanded=False, max_height=150, parent=page)
        root.addWidget(self.log_drawer)
        return page

    @staticmethod
    def _setup_hosted_table(tbl: QTableWidget, stretch_cols: tuple[int, ...]) -> None:
        hdr = tbl.horizontalHeader()
        for c in range(tbl.columnCount()):
            hdr.setSectionResizeMode(
                c,
                QHeaderView.ResizeMode.Stretch if c in stretch_cols else QHeaderView.ResizeMode.ResizeToContents,
            )
        tbl.verticalHeader().setVisible(False)
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        tbl.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        tbl.setStyleSheet(
            "QTableWidget { background-color: white; border: 1px solid #CBD5E1; border-radius: 4px; font-size: 12px; color: #1E293B; }"
            "QHeaderView::section { background-color: #E2E8F0; color: #1E293B; font-weight: bold; padding: 4px; border: none; }"
        )

    def _apply_split_orientation(self, orient: str) -> None:
        orient = "vertical" if str(orient).lower() == "vertical" else "horizontal"
        self._layout_orientation = orient
        is_v = (orient == "vertical")
        if hasattr(self, "gen_split"):
            self.gen_split.setOrientation(Qt.Orientation.Vertical if is_v else Qt.Orientation.Horizontal)
            self.gen_split.setSizes([210, 320] if is_v else [460, 620])
        if hasattr(self, "btn_toggle_layout"):
            self.btn_toggle_layout.setText("◫ 左右" if is_v else "⬓ 上下")

    def toggle_split_orientation(self) -> None:
        nxt = "vertical" if self._layout_orientation == "horizontal" else "horizontal"
        self._apply_split_orientation(nxt)
        self._on_batch_settings_changed()

    # ── Profile & Client Resolution (Strict Anti-Duplicate Matching) ──────────

    def _get_group_profiles(self, group_name: str | None = None) -> list[dict]:
        grp = str(group_name if group_name is not None else (self.cmb_group.currentData() or "Flow Pro分组")).strip()
        if not self.browser_model:
            return []
        if grp in ("__ALL__", "全部", ""):
            return [p for p in (getattr(self.browser_model, "profiles", None) or []) if p.get("enabled", True)]
        try:
            return self.browser_model.get_profiles_by_group(grp, only_enabled=True)
        except Exception:
            return [
                p for p in (getattr(self.browser_model, "profiles", None) or [])
                if p.get("enabled", True) and grp in (p.get("groups") or [p.get("group")])
            ]

    def _get_all_online_gemini_clients(self) -> list[dict]:
        if not self.plugin_server:
            return []
        try:
            return list(self.plugin_server.get_online_clients("gemini") or [])
        except Exception:
            return []

    def _get_online_gemini_clients(self, *, primary_only: bool = True) -> list[dict]:
        clients = self._get_all_online_gemini_clients()
        if primary_only:
            clients = [c for c in clients if not c.get("secondary_tab")]
        return clients

    def _match_profile_for_client(self, client: dict | None) -> dict | None:
        if not isinstance(client, dict):
            return None
        if self.browser_model and callable(getattr(self.browser_model, "match_client_to_profile", None)):
            try:
                mp = self.browser_model.match_client_to_profile(client)
                if mp:
                    return mp
            except Exception:
                pass
        pid = self._client_profile_id(client)
        iid = self._iid(client)
        for p in (getattr(self.browser_model, "profiles", None) or []):
            if pid and str(p.get("id") or "").strip() == pid:
                return p
            if iid and str(p.get("instance_id") or "").strip() == iid:
                return p
        return None

    @staticmethod
    def _client_profile_id(client: dict | None) -> str:
        return str((client or {}).get("launch_profile_id") or (client or {}).get("profile_id") or "").strip()

    def _resolved_profile_id(self, client: dict | None) -> str:
        if not isinstance(client, dict):
            return ""
        mp = self._match_profile_for_client(client)
        if mp and mp.get("id"):
            return str(mp["id"]).strip()
        cid = str(client.get("client_id") or "").strip()
        return self._client_profile_id(client) or self._client_profile_map.get(cid, "")

    @staticmethod
    def _is_gemini_client_ready(client: dict | None) -> bool:
        return str((client or {}).get("status") or "idle").lower() not in ("busy", "suspended", "reloading")

    def _warmup_seconds(self) -> int:
        return int(self.spin_warmup.value()) if hasattr(self, "spin_warmup") else 15

    def _max_concurrency(self) -> int:
        return int(self.spin_concurrency.value()) if hasattr(self, "spin_concurrency") else 3

    def _max_retries(self) -> int:
        return int(self.spin_max_retries.value()) if hasattr(self, "spin_max_retries") else 2

    def _max_tasks_per_browser(self) -> int:
        return int(self.spin_max_tasks_per_browser.value()) if hasattr(self, "spin_max_tasks_per_browser") else 0

    def _connect_timeout_sec(self) -> int:
        return int(self.spin_connect_timeout.value()) if hasattr(self, "spin_connect_timeout") else 60

    def _auto_close_enabled(self) -> bool:
        if hasattr(self, "chk_auto_close_window"):
            return bool(self.chk_auto_close_window.isChecked())
        return True

    def _activate_on_dispatch(self) -> bool:
        if hasattr(self, "chk_activate_on_dispatch"):
            return bool(self.chk_activate_on_dispatch.isChecked())
        return True

    def _auto_cruise_enabled(self) -> bool:
        if hasattr(self, "chk_auto_cruise"):
            return bool(self.chk_auto_cruise.isChecked())
        return False

    def _get_online_profile_ids(self, clients: list[dict] | None = None) -> tuple[set[str], set[str]]:
        pool = self._get_all_online_gemini_clients() if clients is None else list(clients)
        # 无论是否传筛选子集，始终把所有在线 Gemini 标签页（含 secondary_tab）都纳入防重集合
        all_tabs = self._get_all_online_gemini_clients()
        if all_tabs:
            seen_cids = {str(c.get("client_id") or "") for c in pool}
            for t in all_tabs:
                if str(t.get("client_id") or "") not in seen_cids:
                    pool.append(t)
        pids: set[str] = set()
        iids: set[str] = set()
        for c in pool:
            pid = self._resolved_profile_id(c)
            if pid:
                pids.add(pid)
            iid = self._iid(c)
            if iid:
                iids.add(iid)
        if self._wave_scheduler is not None and self._wave_scheduler.is_active():
            try:
                pids |= set(self._wave_scheduler._rolling_occupied_pids())
            except Exception:
                pass
        return pids, iids

    def _get_booting_profile_ids(self, clients: list[dict], now: float | None = None) -> set[str]:
        ts = time.time() if now is None else now
        boot_timeout = max(self._connect_timeout_sec() + 30, self._warmup_seconds() + 60, 90)
        online_pids, _ = self._get_online_profile_ids(clients)
        stale = [
            pid for pid, lts in self._profile_launch_ts.items()
            if (ts - lts) > boot_timeout and (pid not in online_pids or (ts - lts) > boot_timeout + 30)
        ]
        for pid in stale:
            self._profile_launch_ts.pop(pid, None)
        return {
            pid for pid, lts in self._profile_launch_ts.items()
            if pid not in online_pids and pid not in self._excluded_profiles and (ts - lts) <= boot_timeout
        }

    def _get_unused_group_profiles(
        self,
        clients: list[dict],
        now: float | None = None,
        *,
        extra_exclude_pids: set[str] | None = None,
        group_name: str | None = None,
    ) -> list[dict]:
        online_pids, online_iids = self._get_online_profile_ids(clients)
        booting_pids = self._get_booting_profile_ids(clients, now)
        queued_pids = {str(p.get("id") or "").strip() for p in self._pending_launch_profiles if p.get("id")}
        excl_pids = set(self._excluded_profiles) | online_pids | booting_pids | queued_pids
        if extra_exclude_pids:
            excl_pids |= set(extra_exclude_pids)
        out: list[dict] = []
        for p in self._get_group_profiles(group_name):
            pid = str(p.get("id") or "").strip()
            iid = str(p.get("instance_id") or "").strip()
            if pid and pid in excl_pids:
                continue
            if iid and iid in online_iids:
                continue
            out.append(p)
        return out

    # ── Recognition Toggle & Browser Ops ──────────────────────────────────────

    def _is_recognizing(self) -> bool:
        return bool(self.plugin_server and hasattr(self.plugin_server, "is_running") and self.plugin_server.is_running())

    def _update_recognize_btn(self) -> None:
        if not hasattr(self, "btn_recognize"):
            return
        on = self._is_recognizing()
        self.btn_recognize.setText("⏹ 停识别" if on else "🔌 识别")
        color, hover = ("#DC2626", "#B91C1C") if on else ("#0EA5E9", "#0284C7")
        self.btn_recognize.setStyleSheet(
            f"QPushButton {{ background-color: {color}; color: white; font-weight: bold; "
            f"padding: 3px 7px; font-size: 11px; border-radius: 4px; border: none; }}"
            f"QPushButton:hover {{ background-color: {hover}; }}"
        )

    def _ensure_plugin_server_started(self, *, show_warning: bool = True) -> bool:
        if not self.plugin_server:
            if show_warning:
                _msgbox().warning(self, "开启失败", "插件通信服务未初始化，请重启 FlowCue 后重试。")
            return False
        if hasattr(self.plugin_server, "is_running") and self.plugin_server.is_running():
            self._update_recognize_btn()
            return True
        try:
            started = bool(self.plugin_server.start())
        except Exception as exc:
            if show_warning:
                _msgbox().warning(self, "开启失败", f"无法开启浏览器识别：{exc}")
            return False
        if started:
            if self.mw and hasattr(self.mw, "update_plugin_status_ui"):
                try:
                    self.mw.update_plugin_status_ui()
                except Exception:
                    pass
            self._log("🔌 已开启识别：已打开 Gemini 的浏览器插件将在数秒内自动连线")
            self._update_recognize_btn()
            self._update_online_badge()
            return True
        if show_warning:
            _msgbox().warning(
                self,
                "开启失败",
                "无法开启浏览器识别：端口 18188 / 8000 / 8765 均被占用。\n请关闭占用端口的程序或重启 FlowCue 后重试。",
            )
        return False

    def on_toggle_recognition(self) -> None:
        if not self.plugin_server:
            return
        if self._is_recognizing():
            if self._running_batch_id:
                r = _msgbox().question(
                    self,
                    "确认停止识别",
                    "当前 Gemini 纯音乐任务正在运行，停止识别将断开所有浏览器连接。确定继续吗？",
                )
                if r != QMessageBox.StandardButton.Yes:
                    return
                self.stop_batch_generation()
            self.plugin_server.stop()
            self._log("⏹ 已停止浏览器识别")
        else:
            self._ensure_plugin_server_started()
        if self.mw and hasattr(self.mw, "update_plugin_status_ui"):
            try:
                self.mw.update_plugin_status_ui()
            except Exception:
                pass
        self._update_recognize_btn()
        self.refresh_browsers_table()
        self._update_online_badge()

    def on_refresh_gemini_browsers(self) -> None:
        if not self._ensure_plugin_server_started():
            return
        clients = self._get_online_gemini_clients(primary_only=True)
        if not clients:
            _msgbox().information(
                self,
                "提示",
                "当前没有在线的 Gemini 网页浏览器。\n请点击「🌐 打开 Gemini」或使用「🌐 单窗并发」。",
            )
            return
        sent = 0
        for c in clients:
            cid = str(c.get("client_id") or "").strip()
            if cid and self.plugin_server and hasattr(self.plugin_server, "send_rpc_action"):
                self.plugin_server.send_rpc_action(cid, "get_points", {"wake": True})
                sent += 1
        self._log(f"🔄 已向 {sent} 个在线 Gemini 浏览器发送状态与就绪探测")
        self.refresh_browsers_table()
        self._update_online_badge()

    def _locate_cid(self, cid: str) -> None:
        cid_s = str(cid or "").strip()
        if not cid_s:
            return
        c = next((x for x in self._get_all_online_gemini_clients() if str(x.get("client_id") or "") == cid_s), None)
        if not c:
            _msgbox().information(self, "提示", "该 Gemini 浏览器当前未连接或已关闭。")
            return
        ok, msg = self.plugin_server.locate_client(cid_s)
        self._log(f"📍 激活定位浏览器：{self._label(c)} — {msg}")
        if not ok:
            _msgbox().information(self, "提示", str(msg or "定位失败"))

    def _selected_browser_cid(self) -> str:
        row = self.tbl_browsers.currentRow() if hasattr(self, "tbl_browsers") else -1
        if 0 <= row < len(self._browser_row_cids):
            return str(self._browser_row_cids[row] or "")
        return ""

    def _on_browser_double_clicked(self, row: int, col: int) -> None:
        if not (0 <= row < len(self._browser_row_cids)):
            return
        cid = self._browser_row_cids[row]
        if col == 1:
            self._rename_browser_cid(cid)
        else:
            self._locate_cid(cid)

    def _on_task_table_double_clicked(self, row: int, col: int) -> None:
        if not (0 <= row < len(self._tasks)):
            return
        t = self._tasks[row]
        tid = str(t.get("task_id") or "")
        if col == 3:
            cid = self._task_assigned_cid.get(tid, "")
            if cid:
                self._locate_cid(cid)
                return
        if col == 6 and t.get("output_path") and Path(str(t["output_path"])).is_file():
            self.player_bar.play_file(str(t["output_path"]), str(t.get("title") or ""))
            return
        self._on_edit_task_row(row)

    def on_locate_selected_browser(self) -> None:
        cid = self._selected_browser_cid()
        if not cid:
            _msgbox().information(self, "提示", "请先在左侧「在线 Gemini 浏览器」表中选中一行（或直接双击）。")
            return
        self._locate_cid(cid)

    def on_rename_selected_browser(self) -> None:
        cid = self._selected_browser_cid()
        if not cid:
            _msgbox().information(self, "提示", "请先选中一个在线 Gemini 浏览器。")
            return
        self._rename_browser_cid(cid)

    def _rename_browser_cid(self, cid: str) -> None:
        c = next((x for x in self._get_all_online_gemini_clients() if str(x.get("client_id") or "") == cid), None)
        if not c:
            return
        iid = self._iid(c)
        key = iid or self._email(c) or cid
        name, ok = QInputDialog.getText(
            self,
            "设置浏览器备注",
            f"浏览器：{iid or cid}\n账号：{self._email(c) or '-'}\n\n备注名（同步显示在窗口标题上）：",
            text=self._alias(c),
        )
        if not ok:
            return
        name = name.strip()
        self._load_aliases()
        if name:
            self.aliases[key] = name
        else:
            self.aliases.pop(key, None)
        self._save_aliases()
        if iid and self.plugin_server and hasattr(self.plugin_server, "set_instance_name"):
            self.plugin_server.set_instance_name(cid, name)
        self._log(f"✏️ 已设置备注：{key} → {name or '(清空)'}")
        self.refresh_browsers_table()
        self.refresh_tasks_table()

    def on_close_browsers_dialog(self) -> None:
        clients = self._get_online_gemini_clients(primary_only=True)
        if not clients:
            _msgbox().information(self, "提示", "当前没有在线的 Gemini 浏览器。")
            return
        from views.close_confirm_dialog import CloseConfirmDialog

        items = []
        for c in clients:
            cid = str(c.get("client_id") or "")
            items.append({
                "client": c,
                "label": self._label(c),
                "points": 100,
                "points_known": False,
                "is_busy": cid in self._active_client_tasks,
            })
        dlg = CloseConfirmDialog(
            self,
            title="🔴 一键关闭 Gemini 浏览器",
            header_text=f"请选择要关闭的 Gemini 浏览器（共 {len(items)} 个）：",
            items=items,
            close_threshold=None,
            default_checked=True,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        selected = dlg.get_selected_clients()
        closed_cnt = 0
        for c in selected:
            cid = str(c.get("client_id") or "")
            if self._close_gemini_client(cid, reason="用户手动关闭", force=True):
                closed_cnt += 1
        self._log(f"🧹 已向 {closed_cnt}/{len(selected)} 个 Gemini 浏览器发送关闭指令")
        self.refresh_browsers_table()
        self._update_online_badge()

    def _close_gemini_client(self, cid: str, *, reason: str = "", force: bool = False) -> bool:
        cid_s = str(cid or "").strip()
        if not cid_s or cid_s in self._closing_cids:
            return False
        self._closing_cids.add(cid_s)
        c = next((x for x in self._get_all_online_gemini_clients() if str(x.get("client_id") or "") == cid_s), None)
        prof = self._match_profile_for_client(c) if c else None
        pid = str((prof or {}).get("id") or self._client_profile_map.get(cid_s, "") or "").strip()
        if not prof and pid and self.browser_model:
            prof = next((p for p in (getattr(self.browser_model, "profiles", None) or []) if str(p.get("id") or "") == pid), None)

        # 如果属于滚动调度器托管的窗口，交由调度器释放槽位并关窗
        if self._wave_scheduler is not None and self._wave_scheduler.is_active():
            if cid_s not in self._adopted_rolling_cids:
                try:
                    res = self._wave_scheduler.complete_single_client(
                        cid_s,
                        pid=pid,
                        reason=reason,
                        close_browser=True if force else self._rolling_auto_close,
                    )
                    if not res.get("already_closed"):
                        self._rolling_probes.pop(cid_s, None)
                        self._task_watchdogs.pop(cid_s, None)
                        return bool(res.get("closed"))
                except Exception:
                    pass

        # 手动/接管的窗口：关窗前做跨模块安全锁校验
        safe = True
        busy_reason = ""
        if prof is not None:
            safe, busy_reason = is_profile_safe_to_close(
                prof,
                owner_id=self._BGM_OWNER_ID,
                own_platform="gemini",
                plugin_server=self.plugin_server,
                model=self.browser_model,
            )
        if not safe and not force:
            self._log(f"🛡️ 保护分身 [{self._label(c) if c else cid_s}]：正被「{busy_reason}」使用，跳过关窗")
            self._closing_cids.discard(cid_s)
            return False

        closed_ok = False
        if prof is not None:
            ok, _msg = close_browser_profile(prof, self.plugin_server, cid_s)
            closed_ok = bool(ok)
        elif self.plugin_server and hasattr(self.plugin_server, "close_client_browser"):
            try:
                closed_ok = bool(self.plugin_server.close_client_browser(cid_s))
            except Exception:
                closed_ok = False

        if pid and pid in self._adopted_leased_pids:
            self._adopted_leased_pids = [x for x in self._adopted_leased_pids if x != pid]
            get_browser_lease_manager().release_profiles([pid], owner_id=self._BGM_OWNER_ID)
        self._adopted_rolling_cids.discard(cid_s)
        self._rolling_probes.pop(cid_s, None)
        self._task_watchdogs.pop(cid_s, None)
        if closed_ok:
            why = f"（{reason}）" if reason else ""
            self._log(f"🧹 已关闭浏览器 [{self._label(c) if c else cid_s}]{why}")
        return closed_ok

    # ── Allocation & Launch ───────────────────────────────────────────────────

    def on_allocate_tasks(self) -> int:
        clients = [
            c for c in self._get_online_gemini_clients(primary_only=True)
            if str(c.get("client_id") or "") not in self._excluded_clients
            and c.get("logged_in") is not False
        ]
        if not clients:
            _msgbox().information(self, "提示", "当前没有可用的在线 Gemini 浏览器，无法预分配。")
            return 0
        pending = [t for t in self.model.list_tasks(status="pending")]
        if not pending:
            _msgbox().information(self, "提示", "当前没有待生成的纯音乐任务。")
            return 0

        self._client_planned_tids.clear()
        self._task_assigned_cid.clear()
        for i, t in enumerate(pending):
            c = clients[i % len(clients)]
            cid = str(c.get("client_id") or "")
            tid = str(t.get("task_id") or "")
            self._task_assigned_cid[tid] = cid
            self._client_planned_tids.setdefault(cid, []).append(tid)
        self._log(f"📌 已将 {len(pending)} 首待生成配乐任务均衡分配给 {len(clients)} 个在线 Gemini 窗口")
        self.refresh_browsers_table()
        self.refresh_tasks_table()
        return len(pending)

    def on_clear_plan(self) -> None:
        self._task_assigned_cid.clear()
        self._client_planned_tids.clear()
        self._log("🧹 已清空预分配计划")
        self.refresh_browsers_table()
        self.refresh_tasks_table()

    def _launch_profile(self, prof: dict, *, show_warning: bool = False) -> tuple[bool, str]:
        pid = str(prof.get("id") or "").strip()
        # 严格防重：如果该分身已在线，绝对不重复拉起第二窗口！
        online_pids, online_iids = self._get_online_profile_ids()
        iid = str(prof.get("instance_id") or "").strip()
        if (pid and pid in online_pids) or (iid and iid in online_iids):
            msg = f"分身 [{prof.get('display_name') or pid}] 已在线，已拦截重复开窗"
            self._log(f"🛡️ {msg}")
            if show_warning:
                _msgbox().information(self, "已打开", msg)
            return False, msg

        target_url = attach_launch_profile_tag(
            str(prof.get("gemini_url") or DEFAULT_GEMINI_URL),
            pid,
        )
        ok, err = _call_launcher(prof, target_url, attach_profile_tag=False)
        if ok:
            if pid:
                self._profile_launch_ts[pid] = time.time()
            self._log(f"🌐 已拉起 Gemini 分身 [{prof.get('display_name') or prof.get('profile_dir') or pid}]")
            self._update_online_badge()
            return True, ""
        err_s = str(err or "未知错误")
        if show_warning:
            _msgbox().warning(self, "打开浏览器失败", err_s)
        return False, err_s

    def _on_open_gemini_browser(self) -> bool:
        if not self._ensure_plugin_server_started():
            return False
        profs = self._get_group_profiles()
        if not profs:
            _msgbox().information(
                self,
                "提示",
                f"当前分组「{self.cmb_group.currentText()}」暂无已启用的浏览器分身，请先到「🌐 浏览器管理」为 Pro 号打上该标签。",
            )
            return False
        unused = self._get_unused_group_profiles(self._get_all_online_gemini_clients())
        if not unused:
            _msgbox().information(
                self,
                "提示",
                f"分组「{self.cmb_group.currentText()}」的所有启用分身均已打开或正在启动中，为避免重复双窗已阻止再开。",
            )
            return False
        ok, _ = self._launch_profile(unused[0], show_warning=True)
        return ok

    # ── Batch Execution (Manual Online & Wave Rolling Pool) ───────────────────

    def _on_start_online_clicked(self) -> None:
        self.start_batch_generation(rolling=False)

    def _reset_run_tracking(self) -> None:
        self._dispatch_timer.stop()
        self._launch_timer.stop()
        self._probe_timer.stop()
        self._active_client_tasks.clear()
        self._rolling_probes.clear()
        self._task_watchdogs.clear()
        self._client_done_counts.clear()
        self._closing_cids.clear()
        self._task_retry_counts.clear()
        self._task_startup_requeues.clear()
        self._task_retry_after.clear()
        self._task_tried_clients.clear()
        self._client_consec_fails.clear()
        self._excluded_clients.clear()
        self._excluded_profiles.clear()
        self._pending_launch_profiles.clear()

    def start_batch_generation(self, *, rolling: bool = False) -> None:
        self.model.reset_failed_or_running_tasks(include_running=True)
        pending = self.model.list_tasks(status="pending")
        if not pending:
            _msgbox().information(self, "提示", "当前没有待生成的纯音乐任务，请先新建任务。")
            return

        if not self._ensure_plugin_server_started():
            self.refresh_tasks_table()
            return

        self._reset_run_tracking()
        self._rolling_mode = bool(rolling)
        self._rolling_only_task_ids = None
        self._rolling_auto_close = self._auto_close_enabled()
        self._running_batch_id = f"bgm_batch_{uuid.uuid4().hex[:8]}"
        self.btn_start_gen.setEnabled(False)
        if hasattr(self, "btn_gemini_wave"):
            self.btn_gemini_wave.setEnabled(False)
        self.btn_stop_gen.setEnabled(True)
        self._watchdog_timer.start()
        self.refresh_tasks_table()
        self.refresh_browsers_table()

        clients = self._get_online_gemini_clients(primary_only=True)
        if not clients:
            started = self._ensure_parallel_browsers(show_error_if_none=True)
            if started == 0 and not self._get_booting_profile_ids(clients):
                self.stop_batch_generation()
                return
            self._schedule_dispatch(1500)
        else:
            self._log(f"⚡ 已检测到 {len(clients)} 个在线 Gemini 窗口，直接开始派发纯音乐任务（不重复开新窗）")
            self._dispatch_next_tasks()

        if self._auto_cruise_enabled() and not self._cruise_active:
            self.start_cruise(loop_mode=True, silent_if_empty=True)

    def _ensure_wave_scheduler(self) -> BrowserWaveScheduler | None:
        if not self.browser_model:
            return None
        if self._wave_scheduler is None:
            sched = BrowserWaveScheduler(
                self.browser_model,
                self.plugin_server,
                launcher_fn=lambda prof, url: _call_launcher(prof, url, attach_profile_tag=False),
                closer_fn=close_browser_profile,
                owner_label=self._BGM_OWNER_LABEL,
                parent=self,
            )
            sched.log_signal.connect(self._log)
            sched.status_changed.connect(self._on_wave_status_changed)
            sched.client_ready.connect(self._on_rolling_client_ready)
            sched.slot_closed.connect(self._on_rolling_slot_closed)
            sched.all_finished.connect(self._on_wave_all_finished)
            self._wave_scheduler = sched
        return self._wave_scheduler

    def _on_wave_status_changed(self, text: str) -> None:
        if hasattr(self, "lbl_wave_status"):
            self.lbl_wave_status.setText(str(text or ""))

    def _count_unassigned_pending_tasks(self) -> int:
        only = self._rolling_only_task_ids
        busy_tids = set(self._active_client_tasks.values())
        return sum(
            1 for t in self.model.list_tasks(status="pending")
            if str(t.get("task_id") or "") not in busy_tids
            and (only is None or str(t.get("task_id") or "") in only)
        )

    def _wave_max_browsers_needed(self) -> int:
        unassigned = self._count_unassigned_pending_tasks()
        if unassigned <= 0:
            return 0
        # 减去已接管但尚未拿到任务的在线窗口数，避免多开空窗口
        unbusy_adopted = sum(
            1 for cid in self._adopted_rolling_cids
            if cid not in self._active_client_tasks and cid not in self._excluded_clients
        )
        return max(0, unassigned - unbusy_adopted)

    def on_gemini_wave_start(self) -> None:
        if self._wave_scheduler is not None and self._wave_scheduler.is_active():
            _msgbox().information(self, "提示", "Gemini 单窗并发正在运行中，点击「⏹ 停止」可立即中止。")
            return
        if self._running_batch_id:
            _msgbox().warning(self, "提示", "当前已有生乐批次运行中，请先停止或等待结束。")
            return

        pending_all = self.model.list_tasks(status="pending")
        selected_rows = sorted({idx.row() for idx in self.tbl_tasks.selectedIndexes()}) if hasattr(self, "tbl_tasks") else []
        selected_pending_ids = [
            str(self._tasks[r]["task_id"])
            for r in selected_rows
            if 0 <= r < len(self._tasks) and str(self._tasks[r].get("status") or "").lower() == "pending"
        ]

        from views.browser_manager_tab import WaveRunConfigDialog

        bm_model = self.browser_model
        groups = list(getattr(bm_model, "groups", None) or ["Flow Pro分组", "Flow Ultra分组", "Flow分组", "默认分组"])
        all_profs = [p for p in (getattr(bm_model, "profiles", None) or []) if p.get("enabled", True)]
        group_counts = {g: sum(1 for p in all_profs if g in (p.get("groups") or [p.get("group")])) for g in groups}
        checked_cnt = sum(1 for p in all_profs if p.get("checked"))
        cur_grp = str(self.cmb_group.currentData() or "Flow Pro分组").strip()
        if cur_grp not in groups:
            cur_grp = "__ALL__"

        scope_options = [
            (f"🎵 全部待生成纯音乐任务（共 {len(pending_all)} 首）", "all"),
        ]
        if selected_pending_ids:
            scope_options.append((f"☑️ 仅当前选中的待生成任务（{len(selected_pending_ids)} 首）", "selected"))

        dlg = WaveRunConfigDialog(
            groups=groups,
            checked_count=checked_cnt,
            total_count=len(all_profs),
            platform_label="Gemini 纯音乐托管",
            default_group=cur_grp,
            default_wave_size=self._max_concurrency(),
            default_timeout=self._connect_timeout_sec(),
            default_auto_close=self._auto_close_enabled(),
            scope_options=scope_options,
            default_scope="all",
            group_counts=group_counts,
            pending_tasks_count=len(pending_all),
            rolling_mode=True,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        cfg = dlg.values()

        # 同步参数到控件和配置
        self.spin_concurrency.blockSignals(True)
        self.spin_concurrency.setValue(max(1, min(12, int(cfg["wave_size"]))))
        self.spin_concurrency.blockSignals(False)
        self.spin_connect_timeout.blockSignals(True)
        self.spin_connect_timeout.setValue(max(15, min(300, int(cfg["connect_timeout_sec"]))))
        self.spin_connect_timeout.blockSignals(False)
        self.chk_auto_close_window.blockSignals(True)
        self.chk_auto_close_window.setChecked(bool(cfg["auto_close_wave"]))
        self.chk_auto_close_window.blockSignals(False)
        if cfg.get("group_name"):
            g_idx = self.cmb_group.findData(cfg["group_name"])
            if g_idx >= 0:
                self.cmb_group.blockSignals(True)
                self.cmb_group.setCurrentIndex(g_idx)
                self.cmb_group.blockSignals(False)
        self._on_batch_settings_changed()

        if cfg.get("save_only"):
            self._log(f"💾 已保存 Gemini 单窗并发参数（并发={cfg['wave_size']} 窗 · 超时={cfg['connect_timeout_sec']}s · 完单关窗={'是' if cfg['auto_close_wave'] else '否'}）")
            return

        only_ids = set(selected_pending_ids) if cfg.get("scope") == "selected" and selected_pending_ids else None
        if only_ids is None:
            self.model.reset_failed_or_running_tasks(include_running=True)
        target_pending = [
            t for t in self.model.list_tasks(status="pending")
            if only_ids is None or str(t.get("task_id") or "") in only_ids
        ]
        if not target_pending:
            _msgbox().information(self, "提示", "没有待生成的纯音乐任务。")
            return

        if not self._ensure_plugin_server_started():
            return

        # 选择分身池
        if cfg.get("only_checked"):
            pool_profiles = [p for p in all_profs if p.get("checked")]
        elif cfg.get("group_name") and cfg["group_name"] != "__ALL__":
            pool_profiles = self._get_group_profiles(cfg["group_name"])
        else:
            pool_profiles = list(all_profs)
        pool_id_set = {str(p.get("id") or "").strip() for p in pool_profiles if p.get("id")}

        # 关键防重：先接管当前已在线的 Gemini 主窗口，并将其从待启动池中移除，绝对不重复开双窗！
        self._reset_run_tracking()
        self._adopted_rolling_cids.clear()
        self._adopted_leased_pids.clear()
        online_primary = self._get_online_gemini_clients(primary_only=True)
        adopted_cids: list[str] = []
        adopted_pids: set[str] = set()
        for c in online_primary:
            cid = str(c.get("client_id") or "").strip()
            pid = self._resolved_profile_id(c)
            if not cid or cid in self._excluded_clients or c.get("logged_in") is False:
                continue
            if pool_id_set and pid and pid not in pool_id_set:
                continue
            adopted_cids.append(cid)
            if pid:
                adopted_pids.add(pid)

        launch_profiles = [p for p in pool_profiles if str(p.get("id") or "").strip() not in adopted_pids]
        if not adopted_cids and not launch_profiles:
            _msgbox().information(self, "提示", "所选分组暂无可用浏览器分身，且当前无在线 Gemini 浏览器。")
            return

        self._rolling_mode = True
        self._rolling_only_task_ids = only_ids
        self._rolling_auto_close = bool(cfg.get("auto_close_wave", True))
        self._running_batch_id = f"bgm_wave_{uuid.uuid4().hex[:8]}"
        self.btn_start_gen.setEnabled(False)
        if hasattr(self, "btn_gemini_wave"):
            self.btn_gemini_wave.setEnabled(False)
        self.btn_stop_gen.setEnabled(True)
        self._watchdog_timer.start()

        if adopted_pids:
            get_browser_lease_manager().acquire_profiles(
                adopted_pids,
                owner_id=self._BGM_OWNER_ID,
                owner_label=self._BGM_OWNER_LABEL,
                platform="gemini",
            )
            self._adopted_leased_pids = list(adopted_pids)
        self._adopted_rolling_cids = set(adopted_cids)

        if adopted_cids:
            self._log(f"🤝 已接管 {len(adopted_cids)} 个已在线 Gemini 窗口（不重复开双窗），并立即探测就绪状态")
            for cid in adopted_cids:
                self._start_rolling_client_probe(cid)

        sched = self._ensure_wave_scheduler()
        if sched and launch_profiles and len(adopted_cids) < int(cfg["wave_size"]):
            remaining_slots = max(1, int(cfg["wave_size"]) - len(adopted_cids)) if not adopted_cids else int(cfg["wave_size"])
            raw_stagger = getattr(bm_model, "defaults", {}).get("launch_stagger_sec", 1.8) if bm_model else 1.8
            sched.start(
                launch_profiles,
                wave_size=remaining_slots,
                platform="gemini",
                stagger_sec=float(1.8 if raw_stagger is None else raw_stagger),
                connect_timeout_sec=float(cfg["connect_timeout_sec"]),
                auto_close_wave=self._rolling_auto_close,
                max_browsers_fn=self._wave_max_browsers_needed,
                owner_label=self._BGM_OWNER_LABEL,
                rolling_pool=True,
            )
        elif not adopted_cids:
            self._log("⚠️ 没有可启动的备用分身")
            self.stop_batch_generation()
            return

        if self._auto_cruise_enabled() and not self._cruise_active:
            self.start_cruise(loop_mode=True, silent_if_empty=True)
        self.refresh_browsers_table()
        self.refresh_tasks_table()
        self._update_online_badge()

    def _on_rolling_client_ready(self, cid: str, prof: dict) -> None:
        if not self._running_batch_id:
            return
        cid_s = str(cid or "").strip()
        pid = str((prof or {}).get("id") or "").strip()
        if pid:
            self._client_profile_map[cid_s] = pid
        if self._count_unassigned_pending_tasks() <= 0:
            self._log(f"🧹 [{cid_s}] 上线时队列已无待生成任务，立即关闭空窗")
            self._close_gemini_client(cid_s, reason="队列已空，关闭空窗")
            return
        self._start_rolling_client_probe(cid_s)

    def _on_rolling_slot_closed(self, cid: str, pid: str, reason: str) -> None:
        cid_s = str(cid or "").strip()
        if cid_s:
            self._rolling_probes.pop(cid_s, None)
            self._task_watchdogs.pop(cid_s, None)
            self._closing_cids.discard(cid_s)
        self._update_online_badge()
        self.refresh_browsers_table()

    def _on_wave_all_finished(self, ok: bool, summary: str) -> None:
        self._log(summary)
        # 若所有已接管窗口也已空闲完成，则结束整批
        if self._running_batch_id and not self._active_client_tasks and not self._rolling_probes:
            if self._count_unassigned_pending_tasks() <= 0 or not self._adopted_rolling_cids:
                self.stop_batch_generation()
        self._update_online_badge()
        self.refresh_browsers_table()
        self.refresh_tasks_table()

    # ── Active Readiness Probe (Prevents First-Task Cold-Start Failures) ──────

    def _start_rolling_client_probe(self, cid: str) -> None:
        cid_s = str(cid or "").strip()
        if not cid_s or not self._running_batch_id:
            return
        now = time.time()
        self._rolling_probes[cid_s] = {
            "started_at": now,
            "last_probe_at": 0.0,
            "nudged": False,
        }
        self._probe_single_client(cid_s, wake=True)
        if not self._probe_timer.isActive():
            self._probe_timer.start()

    def _probe_single_client(self, cid: str, *, wake: bool = False) -> None:
        entry = self._rolling_probes.get(cid)
        if not entry:
            return
        entry["last_probe_at"] = time.time()
        if self.plugin_server and hasattr(self.plugin_server, "send_rpc_action"):
            self.plugin_server.send_rpc_action(cid, "get_points", {"wake": wake})

    def _poll_rolling_probes(self) -> None:
        if not self._running_batch_id or not self._rolling_probes:
            self._probe_timer.stop()
            return
        now = time.time()
        online_map = {str(c.get("client_id") or ""): c for c in self._get_all_online_gemini_clients()}
        timeout_sec = max(35, self._warmup_seconds() + 20)

        for cid in list(self._rolling_probes.keys()):
            st = self._rolling_probes.get(cid)
            if not st:
                continue
            c = online_map.get(cid)
            if not c:
                self._rolling_probes.pop(cid, None)
                continue
            if c.get("logged_in") is False:
                self._rolling_probes.pop(cid, None)
                self._excluded_clients.add(cid)
                pid = self._resolved_profile_id(c)
                if pid:
                    self._excluded_profiles.add(pid)
                self._log(f"🔒 [{self._label(c)}] 未登录 Google/Gemini，跳过并关闭")
                if self._rolling_mode:
                    self._close_gemini_client(cid, reason="未登录 Gemini")
                continue

            if c.get("page_ready") is True:
                self._rolling_probes.pop(cid, None)
                self._client_ready_at[cid] = now + 1.2
                self._log(f"✅ [{self._label(c)}] 页面与输入栏已就绪，准备派发配乐任务")
                self._schedule_dispatch(1300)
                continue

            elapsed = now - float(st["started_at"])
            if elapsed >= 12.0 and not st["nudged"] and self._activate_on_dispatch():
                st["nudged"] = True
                if self.plugin_server and hasattr(self.plugin_server, "cruise_activate_client"):
                    self.plugin_server.cruise_activate_client(cid)

            if elapsed >= timeout_sec:
                self._rolling_probes.pop(cid, None)
                self._log(f"⚠️ [{self._label(c)}] 就绪探测超时 ({int(timeout_sec)}s)，关闭并换窗")
                self._excluded_clients.add(cid)
                pid = self._resolved_profile_id(c)
                if pid:
                    self._excluded_profiles.add(pid)
                if self._rolling_mode:
                    self._close_gemini_client(cid, reason="页面就绪探测超时")
                continue

            if (now - float(st["last_probe_at"])) >= 2.5:
                self._probe_single_client(cid, wake=False)

        if not self._rolling_probes:
            self._probe_timer.stop()

    # ── Watchdog (No Hanging / Frozen Windows) ────────────────────────────────

    def _poll_watchdogs(self) -> None:
        if not self._running_batch_id:
            self._watchdog_timer.stop()
            return
        now = time.time()
        for cid, wd in list(self._task_watchdogs.items()):
            tid = str(wd.get("task_id") or "")
            if self._active_client_tasks.get(cid) != tid:
                self._task_watchdogs.pop(cid, None)
                continue
            dispatched_at = float(wd.get("dispatched_at") or now)
            last_status_at = float(wd.get("last_status_at") or 0.0)
            has_status = last_status_at > 0.0

            if not has_status and (now - dispatched_at) >= 20.0 and not wd.get("nudged"):
                wd["nudged"] = True
                self._log(f"⏰ [{cid}] 派发 20s 尚无响应，自动激活窗口唤醒渲染...")
                if self.plugin_server and hasattr(self.plugin_server, "cruise_activate_client"):
                    self.plugin_server.cruise_activate_client(cid)

            stale_reason = ""
            if not has_status and (now - dispatched_at) >= 45.0:
                stale_reason = "派发 45s 无任何响应（疑似页面卡死或未就绪）"
            elif has_status and (now - last_status_at) >= 120.0:
                stale_reason = "连续 120s 无进度心跳（疑似标签页卡顿或断流）"
            elif (now - dispatched_at) >= 380.0:
                stale_reason = "单首配乐生成超过 380s 总超时"

            if stale_reason:
                self._task_watchdogs.pop(cid, None)
                self._active_client_tasks.pop(cid, None)
                self._log(f"⏱️ [{cid}] {stale_reason}，强制中止并回收任务 {tid}")
                if self.plugin_server and hasattr(self.plugin_server, "send_rpc_action"):
                    self.plugin_server.send_rpc_action(cid, "stop_gemini_music", {"batch_id": self._running_batch_id})
                self._requeue_or_fail_task(tid, cid, stale_reason, is_disconnect=False)
                if self._rolling_mode:
                    self._close_gemini_client(cid, reason=stale_reason)
                self.refresh_tasks_table()
                self.refresh_browsers_table()
                self._schedule_dispatch(800)

    def stop_batch_generation(self) -> None:
        was_batch = self._running_batch_id
        self._running_batch_id = None
        self._rolling_mode = False
        self._rolling_only_task_ids = None
        active = list(self._active_client_tasks.items())
        self._active_client_tasks.clear()
        self._pending_launch_profiles.clear()
        self._rolling_probes.clear()
        self._task_watchdogs.clear()
        self._dispatch_timer.stop()
        self._launch_timer.stop()
        self._probe_timer.stop()
        self._watchdog_timer.stop()

        if was_batch and self.plugin_server and hasattr(self.plugin_server, "send_rpc_action"):
            for cid, _tid in active:
                try:
                    self.plugin_server.send_rpc_action(cid, "stop_gemini_music", {"batch_id": was_batch})
                except Exception:
                    pass

        if self._wave_scheduler is not None and self._wave_scheduler.is_active():
            self._wave_scheduler.stop(silent=True)

        if self._adopted_leased_pids:
            get_browser_lease_manager().release_profiles(self._adopted_leased_pids, owner_id=self._BGM_OWNER_ID)
            self._adopted_leased_pids.clear()
        self._adopted_rolling_cids.clear()

        if self._cruise_active:
            self.stop_cruise(finished_naturally=True)

        self.btn_start_gen.setEnabled(True)
        if hasattr(self, "btn_gemini_wave"):
            self.btn_gemini_wave.setEnabled(True)
        self.btn_stop_gen.setEnabled(False)
        if hasattr(self, "lbl_wave_status"):
            self.lbl_wave_status.setText("")
        self._update_online_badge()
        self.refresh_browsers_table()

    # ── Classic Parallel Launch Fallback (Preserves Legacy Batch UX & Tests) ──

    def _ensure_parallel_browsers(self, *, show_error_if_none: bool = False) -> int:
        if not self._running_batch_id or self._rolling_mode:
            return 0
        pending_cnt = len(self.model.list_tasks(status="pending"))
        need_total = min(self._max_concurrency(), pending_cnt + len(self._active_client_tasks))
        if need_total <= 0:
            return 0
        now = time.time()
        clients = self._get_online_gemini_clients(primary_only=True)
        eligible_online = [
            c for c in clients
            if str(c.get("client_id") or "").strip() not in self._excluded_clients
            and self._resolved_profile_id(c) not in self._excluded_profiles
        ]
        booting = self._get_booting_profile_ids(clients, now)
        queued_ids = {str(p.get("id") or "").strip() for p in self._pending_launch_profiles if p.get("id")}
        current_slots = len(eligible_online) + len(booting) + len(queued_ids)
        deficit = need_total - current_slots
        if deficit <= 0:
            return 0
        profs = self._get_group_profiles()
        if not profs:
            if show_error_if_none and current_slots == 0:
                _msgbox().information(
                    self,
                    "提示",
                    f"当前分组「{self.cmb_group.currentText()}」暂无已启用的浏览器分身，请先到「🌐 浏览器管理」为 Pro 号打上该标签。",
                )
            return 0
        unused = self._get_unused_group_profiles(clients, now)
        if not unused:
            return 0
        to_start = unused[:deficit]
        launched_ok = 0
        last_err = ""
        for prof in to_start:
            if launched_ok == 0:
                ok, err = self._launch_profile(prof, show_warning=False)
                if ok:
                    launched_ok += 1
                else:
                    last_err = err
            else:
                self._pending_launch_profiles.append(prof)
        if self._pending_launch_profiles and not self._launch_timer.isActive():
            self._launch_timer.start(1800)
        if launched_ok == 0 and current_slots == 0 and show_error_if_none:
            _msgbox().warning(self, "打开浏览器失败", last_err or "未能启动任何 Gemini 浏览器分身")
        self._update_online_badge()
        return launched_ok + len(self._pending_launch_profiles)

    def _launch_next_queued_profile(self) -> None:
        if not self._running_batch_id or self._rolling_mode or not self._pending_launch_profiles:
            return
        prof = self._pending_launch_profiles.pop(0)
        pid = str(prof.get("id") or "").strip()
        now = time.time()
        clients = self._get_online_gemini_clients(primary_only=True)
        online_pids, _ = self._get_online_profile_ids(clients)
        booting = self._get_booting_profile_ids(clients, now)
        eligible_online = [
            c for c in clients
            if str(c.get("client_id") or "").strip() not in self._excluded_clients
            and self._resolved_profile_id(c) not in self._excluded_profiles
        ]
        pending_cnt = len(self.model.list_tasks(status="pending"))
        need_total = min(self._max_concurrency(), pending_cnt + len(self._active_client_tasks))
        if (
            need_total > len(eligible_online) + len(booting)
            and (not pid or (pid not in online_pids and pid not in booting and pid not in self._excluded_profiles))
        ):
            self._launch_profile(prof, show_warning=False)
        if self._pending_launch_profiles:
            self._launch_timer.start(1800)
        else:
            self._update_online_badge()

    # ── Dispatching, Warmup, Retry & Auto-Close ───────────────────────────────

    def _schedule_dispatch(self, delay_ms: int = 300) -> None:
        if not self._running_batch_id:
            return
        delay = max(100, int(delay_ms))
        if not self._dispatch_timer.isActive() or delay < self._dispatch_timer.remainingTime():
            self._dispatch_timer.start(delay)

    def _ensure_badge_timer_state(self, *, has_warming: bool = False, has_booting: bool = False) -> None:
        should_run = bool(self._running_batch_id or has_warming or has_booting)
        if should_run:
            if not self._badge_timer.isActive():
                self._badge_timer.start()
        else:
            if self._badge_timer.isActive():
                self._badge_timer.stop()

    def _on_badge_tick(self) -> None:
        self._update_online_badge()
        if self._running_batch_id and not self._dispatch_timer.isActive():
            self._dispatch_next_tasks()

    def _register_client_seen(self, info: Any, *, is_new_connect: bool) -> None:
        if not isinstance(info, dict):
            return
        plat = str(info.get("platform") or "").strip().lower()
        if plat and plat not in ("gemini", "gemini_music"):
            return
        cid = str(info.get("client_id") or "").strip()
        if not cid:
            return
        now = time.time()
        pid = self._resolved_profile_id(info)
        if pid:
            self._client_profile_map[cid] = pid
        if is_new_connect or (plat in ("gemini", "gemini_music") and cid not in self._client_connected_ts):
            self._client_connected_ts[cid] = now
            if pid and pid in self._profile_launch_ts:
                self._client_ready_at[cid] = max(
                    self._client_ready_at.get(cid, 0.0),
                    self._profile_launch_ts[pid] + self._warmup_seconds(),
                    now + 2.0,
                )
            elif self._running_batch_id:
                self._client_ready_at[cid] = max(self._client_ready_at.get(cid, 0.0), now + 2.0)
        elif pid and pid in self._profile_launch_ts:
            self._client_ready_at[cid] = max(
                self._client_ready_at.get(cid, 0.0),
                self._profile_launch_ts[pid] + self._warmup_seconds(),
            )

    def _client_warmup_remaining(self, client: dict, now: float | None = None) -> float:
        ts = time.time() if now is None else now
        cid = str((client or {}).get("client_id") or "").strip()
        pid = self._resolved_profile_id(client)
        rem = max(0.0, self._client_ready_at.get(cid, 0.0) - ts)
        if pid and pid in self._profile_launch_ts:
            rem = max(rem, (self._profile_launch_ts[pid] + self._warmup_seconds()) - ts)
        return rem

    def _is_client_available_for_dispatch(self, client: dict, now: float | None = None) -> bool:
        cid = str((client or {}).get("client_id") or "").strip()
        pid = self._resolved_profile_id(client)
        return (
            bool(cid)
            and not client.get("secondary_tab")
            and client.get("logged_in") is not False
            and cid not in self._active_client_tasks
            and cid not in self._excluded_clients
            and cid not in self._rolling_probes
            and cid not in self._closing_cids
            and (not pid or pid not in self._excluded_profiles)
            and self._is_gemini_client_ready(client)
            and self._client_warmup_remaining(client, now) <= 0.0
        )

    def _dispatch_next_tasks(self) -> None:
        if not self._running_batch_id or not self.plugin_server:
            return
        if not self._rolling_mode:
            self._ensure_parallel_browsers(show_error_if_none=False)
        now = time.time()
        only = self._rolling_only_task_ids
        pending = [
            t for t in self.model.list_tasks(status="pending")
            if only is None or str(t.get("task_id") or "") in only
        ]
        if not pending and not self._active_client_tasks:
            # 队列已全部完成，自动收尾关窗
            if self._rolling_mode and self._auto_close_enabled():
                for cid in list(self._adopted_rolling_cids):
                    self._close_gemini_client(cid, reason="队列全部完成")
            self._log("🏁 Gemini 纯音乐生成队列已全部执行完成！")
            self.stop_batch_generation()
            self.refresh_tasks_table()
            self.refresh_browsers_table()
            return

        clients = self._get_online_gemini_clients(primary_only=True)
        ready_clients = [c for c in clients if self._is_client_available_for_dispatch(c, now)]
        max_conc = self._max_concurrency()
        max_per_win = self._max_tasks_per_browser()
        for c in ready_clients:
            if len(self._active_client_tasks) >= max_conc:
                break
            cid = str(c.get("client_id") or "").strip()
            if max_per_win > 0 and self._client_done_counts.get(cid, 0) >= max_per_win:
                if self._rolling_mode:
                    self._close_gemini_client(cid, reason=f"已达单窗上限 {max_per_win} 首")
                continue

            eligible_idx = [i for i, t in enumerate(pending) if self._task_retry_after.get(t["task_id"], 0.0) <= now]
            if not eligible_idx:
                break
            # 优先取预分配给该浏览器的任务，再避开该任务失败过的浏览器
            pick_i = next(
                (i for i in eligible_idx if self._task_assigned_cid.get(pending[i]["task_id"]) == cid),
                None,
            )
            if pick_i is None:
                pick_i = next(
                    (i for i in eligible_idx if cid not in self._task_tried_clients.get(pending[i]["task_id"], set())),
                    eligible_idx[0],
                )
            task = pending.pop(pick_i)
            tid = str(task["task_id"])
            used = self._task_retry_counts.get(tid, 0)
            prog = f"已派发 (重试 {used}/{self._max_retries()})..." if used > 0 else "已派发至 Gemini..."
            self.model.update_task(tid, status="running", progress_text=prog)
            ok = self.plugin_server.send_gemini_music_task_to_client(cid, self._running_batch_id, task)
            if ok:
                self._active_client_tasks[cid] = tid
                self._task_assigned_cid[tid] = cid
                self._task_watchdogs[cid] = {
                    "task_id": tid,
                    "dispatched_at": now,
                    "last_status_at": 0.0,
                    "nudged": False,
                }
                pid = self._resolved_profile_id(c)
                if pid:
                    self._client_profile_map[cid] = pid
                self._log(f"🎵 已派发《{task.get('title') or tid}》→ [{self._label(c)}]")
                if self._activate_on_dispatch() and hasattr(self.plugin_server, "cruise_activate_client"):
                    try:
                        self.plugin_server.cruise_activate_client(cid)
                    except Exception:
                        pass
            else:
                self.model.update_task(tid, status="pending", progress_text="")

        if pending:
            waits: list[float] = []
            for c in clients:
                cid = str(c.get("client_id") or "").strip()
                if cid in self._excluded_clients or self._resolved_profile_id(c) in self._excluded_profiles:
                    continue
                rem = self._client_warmup_remaining(c, now)
                if rem > 0:
                    waits.append(rem)
            for t in pending:
                rem = self._task_retry_after.get(t["task_id"], 0.0) - now
                if rem > 0:
                    waits.append(rem)
            booting = self._get_booting_profile_ids(clients, now)
            sched_active = bool(self._wave_scheduler is not None and self._wave_scheduler.is_active())
            has_live = (
                any(
                    str(c.get("client_id") or "").strip() not in self._excluded_clients
                    and self._resolved_profile_id(c) not in self._excluded_profiles
                    for c in clients
                )
                or bool(booting)
                or bool(self._pending_launch_profiles)
                or sched_active
            )
            if not has_live and not self._active_client_tasks:
                self.stop_batch_generation()
                self.refresh_tasks_table()
                self.refresh_browsers_table()
                return
            if waits or booting or self._pending_launch_profiles or self._rolling_probes:
                soonest_wait = min(waits) if waits else None
                delay_ms = 2500 if soonest_wait is None else int(min(max(soonest_wait * 1000 + 150, 350), 5000))
                self._schedule_dispatch(delay_ms)

        self._update_online_badge()
        self.refresh_tasks_table()
        self.refresh_browsers_table()

    def _requeue_or_fail_task(self, tid: str, cid: str, err_msg: str, *, is_disconnect: bool = False) -> None:
        if not tid:
            return
        cur = next((t for t in self.model.list_tasks() if t.get("task_id") == tid), None)
        if not cur or str(cur.get("status") or "").lower() == "done":
            return
        now = time.time()
        warmup = self._warmup_seconds()
        pid = self._client_profile_map.get(cid, "")
        in_warmup = (
            (cid in self._client_connected_ts and (now - self._client_connected_ts[cid]) <= warmup + 15)
            or (bool(pid) and pid in self._profile_launch_ts and (now - self._profile_launch_ts[pid]) <= warmup + 25)
        )
        if (
            self._running_batch_id
            and in_warmup
            and (is_disconnect or _BGM_STARTUP_RETRYABLE_RE.search(err_msg))
            and self._task_startup_requeues.get(tid, 0) < 2
        ):
            self._task_startup_requeues[tid] = self._task_startup_requeues.get(tid, 0) + 1
            self._task_retry_after[tid] = now + 3.0
            if cid and not is_disconnect:
                self._client_ready_at[cid] = max(self._client_ready_at.get(cid, 0.0), now + 6.0)
            self.model.update_task(tid, status="pending", progress_text="浏览器启动中，自动重试...", error="")
            return

        if cid:
            self._task_tried_clients.setdefault(tid, set()).add(cid)
            self._client_consec_fails[cid] = self._client_consec_fails.get(cid, 0) + 1
        is_account_fatal = bool(_BGM_ACCOUNT_QUOTA_OR_LOGIN_RE.search(err_msg)) or (
            bool(_BGM_NO_MUSIC_FEATURE_RE.search(err_msg)) and not in_warmup
        )
        if cid and (is_account_fatal or self._client_consec_fails.get(cid, 0) >= 3):
            self._excluded_clients.add(cid)
            if pid:
                self._excluded_profiles.add(pid)
            self._log(f"🚫 已隔离异常浏览器 [{cid}]：{err_msg[:90]}")
            if self._rolling_mode:
                self._close_gemini_client(cid, reason=err_msg[:60])

        clients = self._get_online_gemini_clients(primary_only=True)
        other_online = [
            c for c in clients
            if str(c.get("client_id") or "").strip() not in self._excluded_clients
            and (not is_disconnect or str(c.get("client_id") or "").strip() != cid)
            and self._resolved_profile_id(c) not in self._excluded_profiles
        ]
        booting = self._get_booting_profile_ids(clients, now)
        extra_excl = {pid} if (is_disconnect and pid) else None
        unused = self._get_unused_group_profiles(clients, now, extra_exclude_pids=extra_excl)
        sched_more = bool(self._wave_scheduler is not None and self._wave_scheduler.is_active())
        has_retry_capacity = bool(other_online or booting or self._pending_launch_profiles or unused or sched_more)

        max_r = self._max_retries()
        used = self._task_retry_counts.get(tid, 0)
        if self._running_batch_id and used < max_r and has_retry_capacity:
            self._task_retry_counts[tid] = used + 1
            self._task_retry_after[tid] = now + 4.0
            if cid and not is_disconnect:
                self._client_ready_at[cid] = max(self._client_ready_at.get(cid, 0.0), now + 4.5)
            self.model.update_task(tid, status="pending", progress_text=f"待重试 ({used + 1}/{max_r})", error=err_msg)
            return

        self.model.update_task(tid, status="failed", progress_text="", error=err_msg)

    # ── Plugin Events ─────────────────────────────────────────────────────────

    def _on_client_connected(self, info=None) -> None:
        self._register_client_seen(info, is_new_connect=True)
        self._update_online_badge()
        self.refresh_browsers_table()
        if self._running_batch_id:
            self._schedule_dispatch(300)

    def _on_clients_changed(self, info=None) -> None:
        self._register_client_seen(info, is_new_connect=False)
        self._update_online_badge()
        self.refresh_browsers_table()
        if self._running_batch_id:
            self._schedule_dispatch(300)

    def _on_client_disconnected(self, client_id: str) -> None:
        cid = str(client_id or "").strip()
        tid = self._active_client_tasks.pop(cid, None) if cid else None
        self._task_watchdogs.pop(cid, None)
        self._rolling_probes.pop(cid, None)
        self._adopted_rolling_cids.discard(cid)
        self._closing_cids.discard(cid)
        if tid:
            cur = next((t for t in self.model.list_tasks() if t.get("task_id") == tid), None)
            if cur and str(cur.get("status") or "").lower() == "running":
                self._requeue_or_fail_task(tid, cid, "Gemini 浏览器标签页已断开连接", is_disconnect=True)
            self.refresh_tasks_table()
        if cid:
            self._client_connected_ts.pop(cid, None)
            self._client_ready_at.pop(cid, None)
        self._update_online_badge()
        self.refresh_browsers_table()
        if self._running_batch_id and tid:
            self._schedule_dispatch(500)

    def _on_hosted_event(self, payload: dict) -> None:
        if not isinstance(payload, dict):
            return
        ev_type = str(payload.get("type") or "")
        if not ev_type.startswith("gemini_music_"):
            return
        cid = str(payload.get("client_id") or "")
        msg = payload.get("message") if isinstance(payload.get("message"), dict) else {}
        tid = str(msg.get("task_id") or self._active_client_tasks.get(cid) or "").strip()
        req_id = str(msg.get("request_id") or "").strip()

        if ev_type == "gemini_music_task_status":
            if cid in self._task_watchdogs:
                self._task_watchdogs[cid]["last_status_at"] = time.time()
            if tid:
                prog = str(msg.get("progress_text") or msg.get("status") or "生成中...")
                self.model.update_task(tid, status="running", progress_text=prog)
                self.refresh_tasks_table()
                self.refresh_browsers_table()
            return

        if ev_type == "gemini_music_task_result":
            self._active_client_tasks.pop(cid, None)
            self._task_watchdogs.pop(cid, None)
            ok = bool(msg.get("ok"))
            ack_payload = {"ok": False, "error": ""}
            if ok and msg.get("audio_base64"):
                try:
                    raw_b64 = str(msg["audio_base64"])
                    if "," in raw_b64 and raw_b64.startswith("data:"):
                        raw_b64 = raw_b64.split(",", 1)[1]
                    audio_bytes = base64.b64decode(raw_b64)
                    res = self.model.save_generated_audio(
                        tid,
                        audio_bytes,
                        ext=str(msg.get("ext") or ".mp3"),
                        original_filename=str(msg.get("filename") or ""),
                    )
                    saved_path = res["track"]["path"]
                    ack_payload = {"ok": True, "saved_path": saved_path}
                    self._log(f"✅ [{cid}] 配乐完成并入库：{Path(saved_path).name}")
                    if cid:
                        self._client_consec_fails.pop(cid, None)
                        self._client_done_counts[cid] = self._client_done_counts.get(cid, 0) + 1
                        self._client_ready_at[cid] = time.time() + 2.5
                    if tid:
                        self._task_retry_counts.pop(tid, None)
                        self._task_startup_requeues.pop(tid, None)
                        self._task_retry_after.pop(tid, None)
                        self._task_tried_clients.pop(tid, None)
                except Exception as exc:
                    if tid:
                        self._requeue_or_fail_task(tid, cid, str(exc), is_disconnect=False)
                    ack_payload = {"ok": False, "error": str(exc)}
                    self._log(f"❌ [{cid}] 保存音频失败：{exc}")
            else:
                err_msg = str(msg.get("error") or "Gemini 网页生成失败")
                self._log(f"❌ [{cid}] 配乐失败({tid})：{err_msg[:120]}")
                if tid:
                    self._requeue_or_fail_task(tid, cid, err_msg, is_disconnect=False)
                ack_payload = {"ok": False, "error": err_msg}

            if cid and req_id and self.plugin_server and hasattr(self.plugin_server, "send_rpc_action"):
                try:
                    self.plugin_server.send_rpc_action(cid, "gemini_music_task_result_ack", ack_payload, request_id=req_id)
                except Exception:
                    pass

            self.reload_all()
            self.bgm_library_changed.emit()

            if self._running_batch_id:
                rem_pending = self._count_unassigned_pending_tasks()
                max_per = self._max_tasks_per_browser()
                reached_cap = (max_per > 0 and self._client_done_counts.get(cid, 0) >= max_per)
                if self._rolling_mode and cid not in self._excluded_clients and (rem_pending == 0 or reached_cap):
                    why = "队列已完成" if rem_pending == 0 else f"已达单窗上限 {max_per} 首"
                    if self._rolling_auto_close:
                        QTimer.singleShot(800, lambda c=cid, r=why: self._close_gemini_client(c, reason=r))
                if rem_pending == 0 and not self._active_client_tasks:
                    self._log("🏁 Gemini 纯音乐队列全部执行完毕！")
                    self.stop_batch_generation()
                else:
                    self._schedule_dispatch(1500)
            return

        if ev_type == "gemini_music_batch_finished":
            self._active_client_tasks.pop(cid, None)
            self._task_watchdogs.pop(cid, None)
            if self._running_batch_id and self._count_unassigned_pending_tasks() == 0 and not self._active_client_tasks:
                self.stop_batch_generation()
            self.refresh_browsers_table()

    # ── Cruise Loop (Anti-Sleep) ──────────────────────────────────────────────

    def _update_cruise_buttons(self) -> None:
        if hasattr(self, "btn_cruise_loop"):
            self.btn_cruise_loop.setEnabled(not self._cruise_active)
            self.btn_cruise_loop.setText("🔁 巡航中..." if self._cruise_active else "🔁 巡航")
        if hasattr(self, "btn_cruise_stop"):
            self.btn_cruise_stop.setEnabled(self._cruise_active)

    def start_cruise(self, *, loop_mode: bool = True, silent_if_empty: bool = False) -> None:
        if self._cruise_active:
            self.stop_cruise(finished_naturally=False)
        if not self._ensure_plugin_server_started(show_warning=not silent_if_empty):
            return
        targets = [
            c for c in self._get_online_gemini_clients(primary_only=True)
            if (not loop_mode) or (str(c.get("client_id") or "") in self._active_client_tasks)
        ]
        if not targets:
            if silent_if_empty and self._running_batch_id:
                self._cruise_active = True
                self._cruise_loop_mode = True
                self._cruise_waiting_next_round = True
                self._cruise_next_round_deadline = time.time() + 10.0
                self._update_cruise_buttons()
                self._cruise_wait_timer.start()
                return
            if not silent_if_empty:
                _msgbox().information(self, "提示", "当前没有正在生成任务的 Gemini 浏览器可巡航。")
            return
        self._cruise_active = True
        self._cruise_loop_mode = loop_mode
        self._cruise_round = 1
        self._cruise_queue = list(targets)
        self._cruise_total_in_round = len(targets)
        self._cruise_current_idx = 0
        self._cruise_waiting_next_round = False
        self._update_cruise_buttons()
        self._cruise_step()

    def stop_cruise(self, *, finished_naturally: bool = False) -> None:
        self._cruise_active = False
        self._cruise_loop_mode = False
        self._cruise_queue = []
        self._cruise_waiting_next_round = False
        self._cruise_step_timer.stop()
        self._cruise_wait_timer.stop()
        self._update_cruise_buttons()
        if hasattr(self, "lbl_cruise_status"):
            self.lbl_cruise_status.setText("" if finished_naturally else "⏹ 已停巡")

    def _cruise_step(self) -> None:
        if not self._cruise_active:
            return
        online_map = {str(c.get("client_id") or ""): c for c in self._get_online_gemini_clients(primary_only=True)}
        picked = None
        while self._cruise_queue:
            cand = self._cruise_queue.pop(0)
            cid = str(cand.get("client_id") or "")
            live = online_map.get(cid)
            if not live:
                continue
            if self._cruise_loop_mode and cid not in self._active_client_tasks:
                continue
            picked = live
            break
        if picked is None:
            if not self._cruise_loop_mode:
                self.stop_cruise(finished_naturally=True)
                return
            interval_min = float(self.spin_cruise_interval.value()) if hasattr(self, "spin_cruise_interval") else 2.0
            self._cruise_waiting_next_round = True
            self._cruise_next_round_deadline = time.time() + max(10.0, interval_min * 60.0)
            self._cruise_wait_timer.start()
            return
        self._cruise_current_idx += 1
        cid = str(picked.get("client_id") or "")
        if self.plugin_server and hasattr(self.plugin_server, "cruise_activate_client"):
            self.plugin_server.cruise_activate_client(cid)
        dwell = float(self.spin_cruise_dwell.value()) if hasattr(self, "spin_cruise_dwell") else 1.5
        if hasattr(self, "lbl_cruise_status"):
            self.lbl_cruise_status.setText(f"🔁 巡航第{self._cruise_round}轮 [{self._cruise_current_idx}/{self._cruise_total_in_round}]")
        self._cruise_step_timer.start(max(300, int(round(dwell * 1000))))

    def _cruise_wait_tick(self) -> None:
        if not self._cruise_active or not self._cruise_waiting_next_round:
            self._cruise_wait_timer.stop()
            return
        rem = self._cruise_next_round_deadline - time.time()
        if rem > 0:
            if hasattr(self, "lbl_cruise_status"):
                self.lbl_cruise_status.setText(f"🔁 下轮巡航: {int(rem)}s")
            return
        self._cruise_wait_timer.stop()
        self._cruise_waiting_next_round = False
        targets = [
            c for c in self._get_online_gemini_clients(primary_only=True)
            if str(c.get("client_id") or "") in self._active_client_tasks
        ]
        if not targets:
            if self._running_batch_id:
                self._cruise_waiting_next_round = True
                self._cruise_next_round_deadline = time.time() + 10.0
                self._cruise_wait_timer.start()
            else:
                self.stop_cruise(finished_naturally=True)
            return
        self._cruise_round += 1
        self._cruise_queue = list(targets)
        self._cruise_total_in_round = len(targets)
        self._cruise_current_idx = 0
        self._cruise_step()

    # ── Table Refreshers & Online Badge ───────────────────────────────────────

    def _update_online_badge(self) -> None:
        self._update_recognize_btn()
        now = time.time()
        clients = self._get_online_gemini_clients(primary_only=True)
        booting = self._get_booting_profile_ids(clients, now)
        queued = len(self._pending_launch_profiles)
        boot_total = len(booting) + queued
        warming_rems = [self._client_warmup_remaining(c, now) for c in clients if self._client_warmup_remaining(c, now) > 0]
        idle_cnt = sum(
            1 for c in clients
            if self._is_gemini_client_ready(c)
            and str(c.get("client_id") or "").strip() not in self._active_client_tasks
            and str(c.get("client_id") or "").strip() not in self._excluded_clients
            and c.get("logged_in") is not False
            and self._client_warmup_remaining(c, now) <= 0
        )
        server_stopped = (
            not clients
            and boot_total == 0
            and self.plugin_server is not None
            and hasattr(self.plugin_server, "is_running")
            and not self.plugin_server.is_running()
        )
        if server_stopped:
            self.lbl_online_gemini.setText("Gemini 在线: 0（未开启识别）")
            self.lbl_online_gemini.setToolTip(
                "点击「识别」「打开 Gemini」「一键开始」或「单窗并发」会自动开启识别服务"
            )
        elif not clients and boot_total > 0:
            self.lbl_online_gemini.setText(f"Gemini 在线: 0（启动中 {boot_total}）")
            self.lbl_online_gemini.setToolTip("正在拉起 Gemini 浏览器分身并等待插件连线...")
        elif warming_rems or boot_total > 0:
            parts = [f"空闲 {idle_cnt}"]
            if warming_rems:
                min_s = max(1, int(round(min(warming_rems))))
                parts.append(f"预热 {len(warming_rems)}·{min_s}s")
            if boot_total > 0:
                parts.append(f"启动中 {boot_total}")
            self.lbl_online_gemini.setText(f"Gemini 在线: {len(clients)} ({' · '.join(parts)})")
            self.lbl_online_gemini.setToolTip("新开浏览器预留启动等待时间，完成后自动派发任务")
        else:
            self.lbl_online_gemini.setText(f"Gemini 在线: {len(clients)} (空闲 {idle_cnt})")
            self.lbl_online_gemini.setToolTip("")
        if clients:
            self.lbl_online_gemini.setStyleSheet(
                "font-size: 11px; font-weight: bold; color: #065F46; background: #D1FAE5; "
                "padding: 2px 8px; border-radius: 10px;"
            )
        else:
            self.lbl_online_gemini.setStyleSheet(
                "font-size: 11px; font-weight: bold; color: #475569; background: #E2E8F0; "
                "padding: 2px 8px; border-radius: 10px;"
            )
        self._ensure_badge_timer_state(has_warming=bool(warming_rems), has_booting=boot_total > 0)

    def refresh_browsers_table(self) -> None:
        if not hasattr(self, "tbl_browsers"):
            return
        from views.table_delegates import bulk_table_update

        clients = sorted(
            self._get_all_online_gemini_clients(),
            key=lambda c: (bool(c.get("secondary_tab")), (self._alias(c) or "").lower(), self._iid(c) or str(c.get("client_id") or "")),
        )
        task_map = {str(t.get("task_id") or ""): t for t in (self._tasks or [])}
        self._browser_row_cids = [str(c.get("client_id") or "") for c in clients]
        now = time.time()

        with bulk_table_update(self.tbl_browsers):
            self.tbl_browsers.setRowCount(len(clients))
            for r, c in enumerate(clients):
                cid = str(c.get("client_id") or "")
                active_tid = self._active_client_tasks.get(cid, "")
                active_t = task_map.get(active_tid) if active_tid else None
                warm_rem = self._client_warmup_remaining(c, now)

                if c.get("secondary_tab"):
                    st_lbl, bg = "🟡 副标签页", YELLOW
                elif cid in self._excluded_clients:
                    st_lbl, bg = "⛔ 已隔离/异常", RED
                elif c.get("logged_in") is False:
                    st_lbl, bg = "🔒 未登录", RED
                elif active_tid:
                    st_lbl, bg = "🎵 生成中", BLUE
                elif cid in self._rolling_probes:
                    st_lbl, bg = "⏳ 探测就绪中", YELLOW
                elif warm_rem > 0:
                    st_lbl, bg = f"⏳ 预热 {int(round(warm_rem))}s", YELLOW
                else:
                    st_lbl, bg = "🟢 空闲就绪", GREEN

                iid = self._iid(c)
                alias = self._alias(c)
                id_txt = (iid or cid) + (f"（{alias}）" if alias else "")
                prof_txt = str(c.get("profile") or "")
                if not prof_txt:
                    mp = self._match_profile_for_client(c)
                    prof_txt = str((mp or {}).get("profile_dir") or (mp or {}).get("display_name") or "-")
                email_txt = self._email(c) or "-"
                cur_task_txt = str((active_t or {}).get("title") or active_tid or "—")
                planned_cnt = len(self._client_planned_tids.get(cid, []))
                done_cnt = self._client_done_counts.get(cid, 0)
                prog_txt = str((active_t or {}).get("progress_text") or "") if active_t else (f"已完 {done_cnt} 首" if done_cnt else "待命")
                tip = f"client_id: {cid}\n双击可置顶激活该浏览器窗口（双击第2列可改备注）"

                self._put_cell(self.tbl_browsers, r, 0, st_lbl, bg, tip=tip)
                self._put_cell(self.tbl_browsers, r, 1, id_txt, bg, tip=tip)
                self._put_cell(self.tbl_browsers, r, 2, prof_txt, bg)
                self._put_cell(self.tbl_browsers, r, 3, email_txt, bg)
                self._put_cell(self.tbl_browsers, r, 4, cur_task_txt, bg)
                self._put_cell(self.tbl_browsers, r, 5, f"{planned_cnt} 首" if planned_cnt else f"完 {done_cnt}", bg, center=True)
                self._put_cell(self.tbl_browsers, r, 6, prog_txt, bg)

    def refresh_tasks_table(self) -> None:
        if not hasattr(self, "tbl_tasks"):
            return
        from views.table_delegates import bulk_table_update

        self._tasks = self.model.list_tasks()
        client_map = {str(c.get("client_id") or ""): c for c in self._get_all_online_gemini_clients()}
        cnt_p = cnt_r = cnt_d = cnt_f = 0

        with bulk_table_update(self.tbl_tasks):
            self.tbl_tasks.setRowCount(len(self._tasks))
            for r, t in enumerate(self._tasks):
                tid = str(t.get("task_id") or "")
                st = str(t.get("status") or "pending").lower()
                if st == "pending":
                    cnt_p += 1
                    st_lbl, bg = "⏳ 待生成", None
                elif st == "running":
                    cnt_r += 1
                    st_lbl, bg = "🎵 生成中", BLUE
                elif st == "done":
                    cnt_d += 1
                    st_lbl, bg = "✅ 已入库", GREEN
                else:
                    cnt_f += 1
                    st_lbl, bg = "❌ 失败", RED

                assigned_cid = self._task_assigned_cid.get(tid, "")
                if assigned_cid and assigned_cid in client_map:
                    browser_txt = self._label(client_map[assigned_cid])
                elif assigned_cid:
                    browser_txt = f"{assigned_cid} (离线)"
                else:
                    browser_txt = "—"

                prog_err = str(t.get("error") or t.get("progress_text") or "") if st != "done" else "已完成"
                out_p = str(t.get("output_path") or "")
                out_name = Path(out_p).name if out_p else "—"

                self._put_cell(self.tbl_tasks, r, 0, st_lbl, bg, tip=str(t.get("error") or ""))
                self._put_cell(self.tbl_tasks, r, 1, str(t.get("title") or ""), bg, tip=str(t.get("prompt") or ""))
                self._put_cell(self.tbl_tasks, r, 2, " · ".join(t.get("tags") or []), bg)
                self._put_cell(self.tbl_tasks, r, 3, browser_txt, bg, tip="双击激活对应 Gemini 浏览器" if assigned_cid else "")
                self._put_cell(self.tbl_tasks, r, 4, prog_err, bg, tip=prog_err)
                self._put_cell(self.tbl_tasks, r, 5, str(t.get("linked_project_name") or "通用入库"), bg)
                self._put_cell(self.tbl_tasks, r, 6, out_name, bg, tip=out_p or "")

        if hasattr(self, "lbl_task_summary"):
            self.lbl_task_summary.setText(
                f"共 {len(self._tasks)} 首 · 待生成 {cnt_p} · 运行中 {cnt_r} · 已入库 {cnt_d} · 失败 {cnt_f}"
            )
