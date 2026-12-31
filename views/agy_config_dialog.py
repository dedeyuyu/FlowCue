# -*- coding: utf-8 -*-
"""
Compact 2-tab dialog for Antigravity CLI (`agy`) configuration & live job monitor.
Tab 1: CLI path, health probe, FlowCue MCP one-click registration, single global model
       selector (live `agy models`), concurrency ceiling (1..5), timeout, cookies.txt.
Tab 2: Running/queued/finished Antigravity CLI jobs with live log stream, cancel & retry.
"""
from __future__ import annotations

import os
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from models.agy_config import (
    DEFAULT_LIGHT_MODEL,
    MAX_CONCURRENCY,
    MIN_CONCURRENCY,
    MODEL_TOKEN_LIGHT,
    MODEL_TOKEN_MAIN,
    STAGE_ORDER,
    STAGE_ROUTING_DEFAULTS,
    get_default_stage_efforts,
    get_default_stage_models,
    resolve_agy_binary,
)
from services.agy_stage_prompts import STAGE_META
from services.agy_runner import (
    AGY_INSTALL_PS_COMMAND,
    AgyRunnerManager,
    build_agy_assistant_setup_prompt,
    install_agy_cli_windows,
    launch_agy_login_terminal,
    list_agy_models,
    probe_agy_environment,
    register_flowcue_mcp_in_agy,
)


class _AgyInstallThread(QThread):
    progress_signal = pyqtSignal(str)
    done_signal = pyqtSignal(bool, str, str)

    def __init__(self, proxy: str = "", data_dir: str = "", parent=None):
        super().__init__(parent)
        self._proxy = str(proxy or "").strip()
        self._data_dir = str(data_dir or "").strip()

    def run(self):
        ok, agy_bin, msg = install_agy_cli_windows(
            proxy=self._proxy,
            progress_cb=lambda txt: self.progress_signal.emit(txt),
        )
        if ok and agy_bin and self._data_dir:
            self.progress_signal.emit("🔌 安装成功，正在自动接入 FlowCue MCP...")
            mcp_ok, mcp_msg = register_flowcue_mcp_in_agy(agy_bin, self._data_dir)
            if mcp_ok:
                msg = f"已自动安装 Antigravity CLI 并接入 FlowCue MCP ({agy_bin})"
            else:
                msg = f"已安装 Antigravity CLI ({agy_bin})，MCP 自动注册提示：{mcp_msg}"
        self.done_signal.emit(ok, agy_bin, msg)


class _AgyProbeThread(QThread):
    done_signal = pyqtSignal(dict)

    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self._cfg = dict(cfg)

    def run(self):
        res = probe_agy_environment(self._cfg)
        self.done_signal.emit(res)


class _AgyModelsThread(QThread):
    done_signal = pyqtSignal(bool, list, str)

    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self._cfg = dict(cfg)

    def run(self):
        ok, models, err = list_agy_models(self._cfg)
        self.done_signal.emit(ok, models, err)


class AgyConfigDialog(QDialog):
    """「🤖 Antigravity 引擎设置与任务监控」弹窗。"""

    def __init__(self, agy_runner: AgyRunnerManager, parent=None, *, initial_tab: int = 0):
        super().__init__(parent)
        self.agy_runner = agy_runner
        self._probe_thread: _AgyProbeThread | None = None
        self._models_thread: _AgyModelsThread | None = None
        self._install_thread: _AgyInstallThread | None = None
        self._selected_job_id: str = ""
        self._cached_models: list[dict] = []
        self._stage_model_combos: dict[str, QComboBox] = {}
        self._stage_effort_combos: dict[str, QComboBox] = {}

        self.setWindowTitle("🤖 Antigravity AI 引擎设置与任务监控")
        self.resize(900, 660)
        self._init_ui()
        self._load_config_into_ui()
        self._refresh_jobs_table()

        if initial_tab in (0, 1, 2, 3):
            self.tabs.setCurrentIndex(initial_tab)

        self.agy_runner.job_updated.connect(self._on_job_updated)
        self.agy_runner.job_log.connect(self._on_job_log)
        self.agy_runner.queue_changed.connect(self._on_queue_changed)

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # ── Tab 1: Engine Configuration
        tab_cfg = QWidget()
        cfg_layout = QVBoxLayout(tab_cfg)
        cfg_layout.setContentsMargins(10, 10, 10, 10)
        cfg_layout.setSpacing(10)

        grp_cli = QGroupBox("1. Antigravity CLI (agy) 连接与环境体检")
        cli_vbox = QVBoxLayout(grp_cli)
        cli_vbox.setSpacing(8)

        row_bin = QHBoxLayout()
        row_bin.addWidget(QLabel("agy 可执行路径:"))
        self.txt_agy_path = QLineEdit()
        self.txt_agy_path.setPlaceholderText("留空将自动探测 PATH 及 %LOCALAPPDATA%\\agy\\bin\\agy.exe")
        row_bin.addWidget(self.txt_agy_path, 1)
        self.btn_browse_agy = QPushButton("📁 浏览")
        self.btn_browse_agy.clicked.connect(self._browse_agy_bin)
        row_bin.addWidget(self.btn_browse_agy)
        self.btn_detect_agy = QPushButton("🔍 自动探测")
        self.btn_detect_agy.clicked.connect(self._auto_detect_agy)
        row_bin.addWidget(self.btn_detect_agy)
        cli_vbox.addLayout(row_bin)

        row_actions = QHBoxLayout()
        self.btn_probe = QPushButton("🩺 一键体检 (版本 / MCP / 模型)")
        self.btn_probe.clicked.connect(self._run_probe)
        row_actions.addWidget(self.btn_probe)

        self.btn_reg_mcp = QPushButton("🔌 一键接入 FlowCue MCP")
        self.btn_reg_mcp.clicked.connect(self._register_mcp)
        row_actions.addWidget(self.btn_reg_mcp)
        row_actions.addStretch(1)
        cli_vbox.addLayout(row_actions)

        row_easy = QHBoxLayout()
        self.btn_install_agy = QPushButton("⬇️ 一键自动安装并接入")
        self.btn_install_agy.setToolTip("零门槛自动在后台安装 Antigravity CLI (agy)，装完自动接入 FlowCue MCP 并体检（无需手动打开 PowerShell）")
        self.btn_install_agy.setStyleSheet(
            "background-color: #2563EB; color: white; font-weight: bold; padding: 5px 12px; border-radius: 5px;"
        )
        self.btn_install_agy.clicked.connect(self._install_agy_cli)
        row_easy.addWidget(self.btn_install_agy)

        self.btn_copy_ai_setup = QPushButton("🤖 复制发给 Antigravity 帮我装")
        self.btn_copy_ai_setup.setToolTip("复制包含本机真实路径的一键配置提示词，直接粘贴发送给 Antigravity 聊天窗口即可全自动装好配好")
        self.btn_copy_ai_setup.setStyleSheet(
            "background-color: #7C3AED; color: white; font-weight: bold; padding: 5px 12px; border-radius: 5px;"
        )
        self.btn_copy_ai_setup.clicked.connect(self._copy_ai_setup_prompt)
        row_easy.addWidget(self.btn_copy_ai_setup)

        self.btn_login_agy = QPushButton("🔑 一键登录授权")
        self.btn_login_agy.setToolTip("首次使用 agy 需完成 Google 账号登录授权；点此自动弹出登录引导窗口")
        self.btn_login_agy.setStyleSheet(
            "background-color: #D97706; color: white; font-weight: bold; padding: 5px 10px; border-radius: 5px;"
        )
        self.btn_login_agy.clicked.connect(self._launch_agy_login)
        row_easy.addWidget(self.btn_login_agy)

        self.btn_copy_install_cmd = QPushButton("📋 复制命令")
        self.btn_copy_install_cmd.setToolTip(f"复制官方 PowerShell 安装命令：{AGY_INSTALL_PS_COMMAND}")
        self.btn_copy_install_cmd.clicked.connect(self._copy_raw_install_cmd)
        row_easy.addWidget(self.btn_copy_install_cmd)
        row_easy.addStretch(1)
        cli_vbox.addLayout(row_easy)

        self.lbl_probe_status = QLabel(
            "新手推荐：未装 CLI 请点「⬇️ 一键自动安装并接入」或「🤖 复制发给 Antigravity 帮我装」；已装请点「🩺 一键体检」。"
        )
        self.lbl_probe_status.setWordWrap(True)
        self.lbl_probe_status.setStyleSheet(
            "padding: 6px 10px; border-radius: 6px; background: #F1F5F9; color: #334155; font-size: 12px;"
        )
        cli_vbox.addWidget(self.lbl_probe_status)
        cfg_layout.addWidget(grp_cli)

        grp_exec = QGroupBox("2. 模型、思考深度与并发调度策略（支持按环节自动省额路由）")
        form = QFormLayout(grp_exec)
        form.setSpacing(8)

        row_model = QHBoxLayout()
        self.cmb_model = QComboBox()
        self.cmb_model.setEditable(True)
        self.cmb_model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cmb_model.lineEdit().setPlaceholderText("留空 = 使用 agy 默认模型（可点击右侧刷新选择）")
        row_model.addWidget(self.cmb_model, 1)
        self.btn_refresh_models = QPushButton("🔄 刷新模型列表")
        self.btn_refresh_models.clicked.connect(self._refresh_models)
        row_model.addWidget(self.btn_refresh_models)
        form.addRow("主力重模型:", row_model)

        row_light = QHBoxLayout()
        self.cmb_light_model = QComboBox()
        self.cmb_light_model.setEditable(True)
        self.cmb_light_model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cmb_light_model.lineEdit().setPlaceholderText(f"推荐 {DEFAULT_LIGHT_MODEL}（选预设/卡片/合规改词等自动使用）")
        row_light.addWidget(self.cmb_light_model, 1)
        row_light.addWidget(QLabel("全局思考深度:"))
        self.cmb_global_effort = QComboBox()
        for lbl_e, val_e in (
            ("跟随默认", ""),
            ("极低 (none)", "none"),
            ("低 (low)", "low"),
            ("中 (medium)", "medium"),
            ("高 (high)", "high"),
            ("超高 (xhigh)", "xhigh"),
            ("极限 (max)", "max"),
        ):
            self.cmb_global_effort.addItem(lbl_e, val_e)
        row_light.addWidget(self.cmb_global_effort)
        form.addRow("轻量省额模型:", row_light)

        row_route = QHBoxLayout()
        self.chk_stage_routing = QCheckBox("启用分环节模型与思考深度路由（省额模式：重创作走主力，轻任务走轻量）")
        self.chk_stage_routing.setChecked(True)
        row_route.addWidget(self.chk_stage_routing, 1)
        self.btn_open_routing_tab = QPushButton("🎛️ 精细配置各环节...")
        self.btn_open_routing_tab.clicked.connect(lambda: self.tabs.setCurrentIndex(3))
        row_route.addWidget(self.btn_open_routing_tab)
        form.addRow("省额路由:", row_route)

        row_conc = QHBoxLayout()
        self.spn_concurrency = QSpinBox()
        self.spn_concurrency.setRange(MIN_CONCURRENCY, MAX_CONCURRENCY)
        self.spn_concurrency.setValue(1)
        self.spn_concurrency.setSuffix(" 路并行")
        row_conc.addWidget(self.spn_concurrency)
        lbl_conc_hint = QLabel("默认 1 最稳，日常推荐 2~3，上限 5（不同项目可并行，同项目自动互斥）")
        lbl_conc_hint.setStyleSheet("color: #64748B; font-size: 12px;")
        row_conc.addWidget(lbl_conc_hint, 1)
        form.addRow("最大并发数:", row_conc)

        row_timeout = QHBoxLayout()
        self.spn_timeout = QSpinBox()
        self.spn_timeout.setRange(0, 14400)
        self.spn_timeout.setSingleStep(300)
        self.spn_timeout.setValue(0)
        self.spn_timeout.setSuffix(" 秒")
        self.spn_timeout.setSpecialValueText("不限时 (0s)")
        self.spn_timeout.setToolTip("默认 0 秒（不限时），直到 Antigravity 完整跑完本阶段；如需强制超时上限可设为 3600~7200 秒（超时后亦支持自动断点续跑）")
        row_timeout.addWidget(self.spn_timeout)
        self.chk_auto_approve = QCheckBox("无头自动放行工具权限 (--dangerously-skip-permissions)")
        self.chk_auto_approve.setChecked(True)
        row_timeout.addWidget(self.chk_auto_approve, 1)
        form.addRow("单阶段超时:", row_timeout)
        cfg_layout.addWidget(grp_exec)

        grp_dl = QGroupBox("3. 参考视频预下载配置（Facebook / Instagram / TikTok / Google Drive）")
        form_dl = QFormLayout(grp_dl)
        form_dl.setSpacing(8)

        row_ck = QHBoxLayout()
        self.txt_cookies = QLineEdit()
        self.txt_cookies.setPlaceholderText("可选：仅当 FB / IG 链接要求登录时指定 Netscape 格式 cookies.txt")
        row_ck.addWidget(self.txt_cookies, 1)
        btn_ck = QPushButton("📁 选择")
        btn_ck.clicked.connect(self._browse_cookies)
        row_ck.addWidget(btn_ck)
        form_dl.addRow("Cookies 文件:", row_ck)

        self.txt_proxy = QLineEdit()
        self.txt_proxy.setPlaceholderText("可选：下载代理（例如 http://127.0.0.1:7890），留空跟随系统网络")
        form_dl.addRow("下载代理:", self.txt_proxy)
        cfg_layout.addWidget(grp_dl)

        cfg_layout.addStretch(1)

        row_save = QHBoxLayout()
        row_save.addStretch(1)
        self.btn_save = QPushButton("💾 保存设置")
        self.btn_save.setStyleSheet(
            "background-color: #2563EB; color: white; font-weight: bold; padding: 6px 18px; border-radius: 6px;"
        )
        self.btn_save.clicked.connect(self._save_settings)
        row_save.addWidget(self.btn_save)
        btn_close_1 = QPushButton("关闭")
        btn_close_1.clicked.connect(self.accept)
        row_save.addWidget(btn_close_1)
        cfg_layout.addLayout(row_save)

        self.tabs.addTab(tab_cfg, "⚙️ 引擎配置")

        # ── Tab 2: Live Queue & Logs
        tab_jobs = QWidget()
        jobs_layout = QVBoxLayout(tab_jobs)
        jobs_layout.setContentsMargins(10, 10, 10, 10)
        jobs_layout.setSpacing(8)

        bar = QHBoxLayout()
        self.lbl_queue_summary = QLabel("当前无活跃任务")
        self.lbl_queue_summary.setStyleSheet("font-weight: bold; color: #1E293B;")
        bar.addWidget(self.lbl_queue_summary, 1)
        self.btn_stop_sel = QPushButton("⏹ 停止选中")
        self.btn_stop_sel.clicked.connect(self._cancel_selected_job)
        bar.addWidget(self.btn_stop_sel)
        self.btn_retry_sel = QPushButton("🔁 重试选中")
        self.btn_retry_sel.clicked.connect(self._retry_selected_job)
        bar.addWidget(self.btn_retry_sel)
        self.btn_open_log = QPushButton("📂 打开日志")
        self.btn_open_log.clicked.connect(self._open_selected_log)
        bar.addWidget(self.btn_open_log)
        self.btn_clear_finished = QPushButton("🧹 清理已完/已停")
        self.btn_clear_finished.setToolTip("清理队列列表中已完成、已停止或失败的历史记录（不影响正在运行和排队中的任务），同时去除排队重复项")
        self.btn_clear_finished.clicked.connect(self._clear_finished_and_dedup)
        bar.addWidget(self.btn_clear_finished)
        self.btn_stop_all = QPushButton("🛑 全部停止")
        self.btn_stop_all.setStyleSheet("color: #DC2626;")
        self.btn_stop_all.clicked.connect(self._stop_all_jobs)
        bar.addWidget(self.btn_stop_all)
        jobs_layout.addLayout(bar)

        self.tbl_jobs = QTableWidget(0, 6)
        self.tbl_jobs.setHorizontalHeaderLabels(["状态", "步骤", "项目名称", "模型", "耗时", "最新进展"])
        self.tbl_jobs.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_jobs.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_jobs.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_jobs.verticalHeader().setVisible(False)
        hdr = self.tbl_jobs.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.tbl_jobs.setColumnWidth(2, 200)
        self.tbl_jobs.itemSelectionChanged.connect(self._on_job_row_selected)
        jobs_layout.addWidget(self.tbl_jobs, 2)

        jobs_layout.addWidget(QLabel("选中任务实时日志:"))
        self.txt_job_log = QPlainTextEdit()
        self.txt_job_log.setReadOnly(True)
        self.txt_job_log.setStyleSheet(
            "font-family: Consolas, 'Courier New', monospace; font-size: 12px; "
            "background: #0F172A; color: #E2E8F0; border-radius: 6px; padding: 6px;"
        )
        jobs_layout.addWidget(self.txt_job_log, 3)

        self.tabs.addTab(tab_jobs, "📋 运行队列与日志")

        # ── Tab 3 (index 2): Per-Stage Skills Selector
        from views.agy_skills_widget import AgySkillsConfigWidget
        tab_skills = QWidget()
        sk_layout = QVBoxLayout(tab_skills)
        sk_layout.setContentsMargins(6, 6, 6, 8)
        sk_layout.setSpacing(6)

        self.skills_widget = AgySkillsConfigWidget(tab_skills)
        self.skills_widget.config_modified.connect(self._on_skills_modified)
        sk_layout.addWidget(self.skills_widget, 1)

        row_sk_save = QHBoxLayout()
        row_sk_save.setContentsMargins(8, 0, 8, 0)
        self.lbl_skills_save_tip = QLabel("勾选或加载新技能后，点击右侧「💾 保存技能配置」即刻对后续 AI 任务生效。")
        self.lbl_skills_save_tip.setStyleSheet("font-size: 12px; color: #475569;")
        row_sk_save.addWidget(self.lbl_skills_save_tip, 1)

        self.btn_save_skills = QPushButton("💾 保存技能配置")
        self.btn_save_skills.setStyleSheet(
            "background-color: #2563EB; color: white; font-weight: bold; padding: 6px 18px; border-radius: 6px;"
        )
        self.btn_save_skills.clicked.connect(self._save_settings)
        row_sk_save.addWidget(self.btn_save_skills)

        btn_close_2 = QPushButton("关闭")
        btn_close_2.clicked.connect(self.accept)
        row_sk_save.addWidget(btn_close_2)
        sk_layout.addLayout(row_sk_save)

        self.tabs.addTab(tab_skills, "🧩 环节技能配置")

        # ── Tab 4 (index 3): Per-Stage Model & Reasoning Effort Routing
        tab_routing = QWidget()
        rt_layout = QVBoxLayout(tab_routing)
        rt_layout.setContentsMargins(10, 10, 10, 10)
        rt_layout.setSpacing(8)

        rt_bar = QHBoxLayout()
        lbl_rt_hint = QLabel("为 19 个环节单独指定模型与思考深度 (--effort)，从源头大幅降低主力模型额度消耗。")
        lbl_rt_hint.setStyleSheet("color: #475569; font-size: 12px;")
        rt_bar.addWidget(lbl_rt_hint, 1)

        self.btn_apply_recommended_routing = QPushButton("✨ 一键套用省额推荐")
        self.btn_apply_recommended_routing.clicked.connect(self._apply_recommended_routing)
        rt_bar.addWidget(self.btn_apply_recommended_routing)

        self.btn_all_follow_main = QPushButton("🔄 全部跟随主力模型")
        self.btn_all_follow_main.clicked.connect(self._apply_all_follow_main)
        rt_bar.addWidget(self.btn_all_follow_main)
        rt_layout.addLayout(rt_bar)

        self.tbl_stage_routing = QTableWidget(0, 4)
        self.tbl_stage_routing.setHorizontalHeaderLabels(["环节", "推荐档位", "指定模型", "思考深度 (--effort)"])
        self.tbl_stage_routing.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tbl_stage_routing.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_stage_routing.verticalHeader().setVisible(False)
        rt_hdr = self.tbl_stage_routing.horizontalHeader()
        rt_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        rt_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        rt_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        rt_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_stage_routing.setColumnWidth(2, 260)
        self._build_stage_routing_rows()
        rt_layout.addWidget(self.tbl_stage_routing, 1)

        row_rt_save = QHBoxLayout()
        self.lbl_routing_save_tip = QLabel("修改后点击右侧「💾 保存设置」即刻对后续 AI 任务生效。")
        self.lbl_routing_save_tip.setStyleSheet("font-size: 12px; color: #475569;")
        row_rt_save.addWidget(self.lbl_routing_save_tip, 1)
        self.btn_save_routing = QPushButton("💾 保存设置")
        self.btn_save_routing.setStyleSheet(
            "background-color: #2563EB; color: white; font-weight: bold; padding: 6px 18px; border-radius: 6px;"
        )
        self.btn_save_routing.clicked.connect(self._save_settings)
        row_rt_save.addWidget(self.btn_save_routing)
        btn_close_3 = QPushButton("关闭")
        btn_close_3.clicked.connect(self.accept)
        row_rt_save.addWidget(btn_close_3)
        rt_layout.addLayout(row_rt_save)

        self.tabs.addTab(tab_routing, "🎛️ 分环节模型与思考")

    def _build_stage_routing_rows(self):
        tier_labels = {
            "heavy": "🔥 重度创作",
            "balanced": "⚖️ 常规编排",
            "light": "🪶 轻量省额",
        }
        effort_items = (
            ("默认(跟随全局)", ""),
            ("极低 (none)", "none"),
            ("低 (low)", "low"),
            ("中 (medium)", "medium"),
            ("高 (high)", "high"),
            ("超高 (xhigh)", "xhigh"),
            ("极限 (max)", "max"),
        )
        self._stage_model_combos.clear()
        self._stage_effort_combos.clear()
        self.tbl_stage_routing.setRowCount(len(STAGE_ORDER))
        for row_idx, st_key in enumerate(STAGE_ORDER):
            meta = STAGE_META.get(st_key) or {}
            step_val = meta.get("step", "-")
            st_lbl = str(meta.get("label") or st_key)
            it_stage = QTableWidgetItem(f"步{step_val} · {st_lbl}")
            it_stage.setData(Qt.ItemDataRole.UserRole, st_key)
            self.tbl_stage_routing.setItem(row_idx, 0, it_stage)

            rdef = STAGE_ROUTING_DEFAULTS.get(st_key) or {}
            tier_txt = tier_labels.get(str(rdef.get("tier") or "balanced"), "⚖️ 常规编排")
            it_tier = QTableWidgetItem(tier_txt)
            it_tier.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tbl_stage_routing.setItem(row_idx, 1, it_tier)

            cmb_m = QComboBox()
            cmb_m.setEditable(True)
            cmb_m.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            self.tbl_stage_routing.setCellWidget(row_idx, 2, cmb_m)
            self._stage_model_combos[st_key] = cmb_m

            cmb_e = QComboBox()
            for lbl_e, val_e in effort_items:
                cmb_e.addItem(lbl_e, val_e)
            self.tbl_stage_routing.setCellWidget(row_idx, 3, cmb_e)
            self._stage_effort_combos[st_key] = cmb_e
            self.tbl_stage_routing.setRowHeight(row_idx, 30)

    def _populate_stage_model_combo(self, cmb: QComboBox, selected_val: str):
        sel = str(selected_val or MODEL_TOKEN_MAIN).strip() or MODEL_TOKEN_MAIN
        cmb.blockSignals(True)
        cmb.clear()
        cmb.addItem("📌 跟随主力模型", MODEL_TOKEN_MAIN)
        cmb.addItem("🪶 跟随轻量模型", MODEL_TOKEN_LIGHT)
        matched_idx = 0 if sel == MODEL_TOKEN_MAIN else (1 if sel == MODEL_TOKEN_LIGHT else -1)
        for m in self._cached_models:
            mid = str(m.get("id") or "").strip()
            lbl = str(m.get("label") or mid).strip()
            if not mid:
                continue
            disp = f"{lbl}  [{mid}]" if lbl != mid else mid
            cmb.addItem(disp, mid)
            if sel == mid:
                matched_idx = cmb.count() - 1
        if matched_idx < 0:
            cmb.addItem(sel, sel)
            matched_idx = cmb.count() - 1
        cmb.setCurrentIndex(matched_idx)
        cmb.blockSignals(False)

    def _read_model_combo_value(self, cmb: QComboBox, *, empty_token: str = "") -> str:
        idx = cmb.currentIndex()
        data_val = cmb.itemData(idx) if idx >= 0 else None
        raw_txt = cmb.currentText().strip()
        if not raw_txt or raw_txt.startswith("（跟随") or raw_txt.startswith("📌 跟随主力"):
            return empty_token if empty_token else ""
        if raw_txt.startswith("🪶 跟随轻量"):
            return MODEL_TOKEN_LIGHT
        if data_val is not None and raw_txt == cmb.itemText(idx):
            return str(data_val).strip()
        return raw_txt.split("(", 1)[0].strip() if " (" in raw_txt else raw_txt

    def _apply_routing_maps(self, stage_models: dict, stage_efforts: dict):
        for st_key in STAGE_ORDER:
            cmb_m = self._stage_model_combos.get(st_key)
            if cmb_m is not None:
                self._populate_stage_model_combo(cmb_m, stage_models.get(st_key, MODEL_TOKEN_MAIN))
            cmb_e = self._stage_effort_combos.get(st_key)
            if cmb_e is not None:
                ev = str(stage_efforts.get(st_key, "") or "").strip().lower()
                idx_e = cmb_e.findData(ev)
                cmb_e.setCurrentIndex(idx_e if idx_e >= 0 else 0)

    def _apply_recommended_routing(self):
        self._apply_routing_maps(get_default_stage_models(), get_default_stage_efforts())
        if hasattr(self, "chk_stage_routing"):
            self.chk_stage_routing.setChecked(True)
        if hasattr(self, "lbl_routing_save_tip"):
            self.lbl_routing_save_tip.setText("✨ 已套用省额推荐配置（尚未保存）— 点击「💾 保存设置」生效。")
            self.lbl_routing_save_tip.setStyleSheet("font-size: 12px; color: #B45309; font-weight: bold;")

    def _apply_all_follow_main(self):
        self._apply_routing_maps({k: MODEL_TOKEN_MAIN for k in STAGE_ORDER}, {k: "" for k in STAGE_ORDER})
        if hasattr(self, "lbl_routing_save_tip"):
            self.lbl_routing_save_tip.setText("🔄 已将全部环节设为跟随主力模型（尚未保存）— 点击「💾 保存设置」生效。")
            self.lbl_routing_save_tip.setStyleSheet("font-size: 12px; color: #B45309; font-weight: bold;")

    # ──────────────────────────────── Config helpers
    def _load_config_into_ui(self):
        cfg = self.agy_runner.get_config()
        resolved = resolve_agy_binary(cfg.get("agy_cli_path", ""))
        self.txt_agy_path.setText(cfg.get("agy_cli_path") or resolved)
        self.spn_concurrency.setValue(int(cfg.get("max_concurrency", 1)))
        self.spn_timeout.setValue(int(cfg.get("stage_timeout_sec", 0)))
        self.chk_auto_approve.setChecked(bool(cfg.get("auto_approve_permissions", True)))
        self.txt_cookies.setText(cfg.get("ref_download_cookies_file", ""))
        self.txt_proxy.setText(cfg.get("ref_download_proxy", ""))

        model_val = str(cfg.get("model") or "").strip()
        self.cmb_model.clear()
        self.cmb_model.addItem("（跟随 agy 默认模型）", "")
        if model_val:
            self.cmb_model.addItem(model_val, model_val)
            self.cmb_model.setCurrentIndex(1)
        else:
            self.cmb_model.setCurrentIndex(0)

        light_val = str(cfg.get("light_model") if cfg.get("light_model") is not None else DEFAULT_LIGHT_MODEL).strip()
        self.cmb_light_model.clear()
        self.cmb_light_model.addItem("（留空则跟随主力模型）", "")
        if light_val:
            self.cmb_light_model.addItem(light_val, light_val)
            self.cmb_light_model.setCurrentIndex(1)
        else:
            self.cmb_light_model.setCurrentIndex(0)

        eff_val = str(cfg.get("effort") or "").strip().lower()
        idx_ge = self.cmb_global_effort.findData(eff_val)
        self.cmb_global_effort.setCurrentIndex(idx_ge if idx_ge >= 0 else 0)
        self.chk_stage_routing.setChecked(bool(cfg.get("stage_routing_enabled", True)))
        self._apply_routing_maps(
            dict(cfg.get("stage_models") or get_default_stage_models()),
            dict(cfg.get("stage_efforts") or get_default_stage_efforts()),
        )

        if hasattr(self, "skills_widget") and self.skills_widget is not None:
            self.skills_widget.load_from_config(cfg)

    def _on_skills_modified(self):
        if hasattr(self, "lbl_skills_save_tip"):
            self.lbl_skills_save_tip.setText("⚠️ 技能绑定已修改（尚未保存）— 请点击右侧「💾 保存技能配置」生效。")
            self.lbl_skills_save_tip.setStyleSheet("font-size: 12px; color: #B45309; font-weight: bold;")

    def _collect_config_from_ui(self) -> dict:
        model_id = self._read_model_combo_value(self.cmb_model, empty_token="")
        light_model_id = self._read_model_combo_value(self.cmb_light_model, empty_token="")
        effort_val = str(self.cmb_global_effort.currentData() or "").strip().lower()
        stage_models: dict[str, str] = {}
        stage_efforts: dict[str, str] = {}
        for st_key in STAGE_ORDER:
            cmb_m = self._stage_model_combos.get(st_key)
            if cmb_m is not None:
                stage_models[st_key] = self._read_model_combo_value(cmb_m, empty_token=MODEL_TOKEN_MAIN) or MODEL_TOKEN_MAIN
            cmb_e = self._stage_effort_combos.get(st_key)
            if cmb_e is not None:
                stage_efforts[st_key] = str(cmb_e.currentData() or "").strip().lower()

        out = {
            "agy_cli_path": self.txt_agy_path.text().strip(),
            "model": model_id,
            "effort": effort_val,
            "light_model": light_model_id,
            "stage_routing_enabled": self.chk_stage_routing.isChecked(),
            "stage_models": stage_models,
            "stage_efforts": stage_efforts,
            "max_concurrency": self.spn_concurrency.value(),
            "stage_timeout_sec": self.spn_timeout.value(),
            "auto_approve_permissions": self.chk_auto_approve.isChecked(),
            "ref_download_cookies_file": self.txt_cookies.text().strip(),
            "ref_download_proxy": self.txt_proxy.text().strip(),
        }
        if hasattr(self, "skills_widget") and self.skills_widget is not None:
            out.update(self.skills_widget.collect_skills_config())
        return out

    def _browse_agy_bin(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Antigravity CLI (agy.exe)", "", "可执行文件 (*.exe *.cmd *);;所有文件 (*)"
        )
        if path:
            self.txt_agy_path.setText(path)

    def _auto_detect_agy(self):
        hit = resolve_agy_binary("")
        if hit:
            self.txt_agy_path.setText(hit)
            self.lbl_probe_status.setText(f"✅ 已探测到 agy: {hit}")
            self.lbl_probe_status.setStyleSheet(
                "padding: 6px 10px; border-radius: 6px; background: #DCFCE7; color: #166534; font-size: 12px;"
            )
        else:
            self.lbl_probe_status.setText(
                "ℹ️ 未检测到 agy：请点上方「⬇️ 一键自动安装并接入」；或点「🤖 复制发给 Antigravity 帮我装」粘贴给 Antigravity 自动配好。"
            )
            self.lbl_probe_status.setStyleSheet(
                "padding: 6px 10px; border-radius: 6px; background: #FEF3C7; color: #92400E; font-size: 12px;"
            )

    def _install_agy_cli(self):
        if self._install_thread and self._install_thread.isRunning():
            return
        self.btn_install_agy.setEnabled(False)
        self.btn_install_agy.setText("⏳ 正在安装...")
        self.btn_probe.setEnabled(False)
        self.lbl_probe_status.setText("⏳ 正在后台下载并安装 Antigravity CLI (agy)，请稍候（无需手动打开 PowerShell）...")
        self.lbl_probe_status.setStyleSheet(
            "padding: 6px 10px; border-radius: 6px; background: #FEF3C7; color: #92400E; font-size: 12px;"
        )
        proxy = self.txt_proxy.text().strip()
        data_dir = str(getattr(self.agy_runner, "data_dir", "") or "")
        self._install_thread = _AgyInstallThread(proxy=proxy, data_dir=data_dir, parent=self)
        self._install_thread.progress_signal.connect(self._on_install_progress)
        self._install_thread.done_signal.connect(self._on_install_done)
        self._install_thread.start()

    def _on_install_progress(self, line: str):
        if line:
            self.lbl_probe_status.setText(f"⏳ 安装进度：{line}")

    def _on_install_done(self, ok: bool, agy_bin: str, msg: str):
        self.btn_install_agy.setEnabled(True)
        self.btn_install_agy.setText("⬇️ 一键自动安装并接入")
        self.btn_probe.setEnabled(True)
        if ok and agy_bin:
            self.txt_agy_path.setText(agy_bin)
            try:
                self.agy_runner.update_config(self._collect_config_from_ui())
            except Exception:
                pass
            self.lbl_probe_status.setText(f"✅ {msg}，正在自动体检...")
            self.lbl_probe_status.setStyleSheet(
                "padding: 6px 10px; border-radius: 6px; background: #DCFCE7; color: #166534; font-size: 12px;"
            )
            self._run_probe()
        else:
            self.lbl_probe_status.setText(f"❌ {msg}")
            self.lbl_probe_status.setStyleSheet(
                "padding: 6px 10px; border-radius: 6px; background: #FEE2E2; color: #991B1B; font-size: 12px;"
            )

    def _copy_ai_setup_prompt(self):
        data_dir = str(getattr(self.agy_runner, "data_dir", "") or "")
        prompt_txt = build_agy_assistant_setup_prompt(data_dir)
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(prompt_txt)
        self.lbl_probe_status.setText(
            "✅ 已复制「让 Antigravity 帮我装」专属指令！请打开 Antigravity 聊天框按 Ctrl+V 发送，AI 配置完后回来点「🩺 一键体检」。"
        )
        self.lbl_probe_status.setStyleSheet(
            "padding: 6px 10px; border-radius: 6px; background: #EDE9FE; color: #5B21B6; font-size: 12px;"
        )
        QMessageBox.information(
            self,
            "已复制 AI 自动配置指令",
            "已将本机专属安装与接入指令复制到剪贴板！\n\n"
            "接下来只需 3 步：\n"
            "1. 打开 Antigravity 聊天窗口；\n"
            "2. 按 Ctrl+V 粘贴并发送给 Antigravity；\n"
            "3. 等 AI 提示配置完成后，回到 FlowCue 点击「🩺 一键体检」即可！",
        )

    def _launch_agy_login(self):
        ok, msg = launch_agy_login_terminal(self.txt_agy_path.text().strip())
        if ok:
            self.lbl_probe_status.setText(f"🔑 {msg}")
            self.lbl_probe_status.setStyleSheet(
                "padding: 6px 10px; border-radius: 6px; background: #FEF3C7; color: #92400E; font-size: 12px;"
            )
        else:
            QMessageBox.warning(self, "无法打开登录窗口", msg)

    def _copy_raw_install_cmd(self):
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(AGY_INSTALL_PS_COMMAND)
        self.lbl_probe_status.setText(f"📋 已复制安装命令：{AGY_INSTALL_PS_COMMAND}")
        self.lbl_probe_status.setStyleSheet(
            "padding: 6px 10px; border-radius: 6px; background: #DBEAFE; color: #1E40AF; font-size: 12px;"
        )

    def _browse_cookies(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Netscape 格式 cookies.txt", "", "文本文件 (*.txt);;所有文件 (*)"
        )
        if path:
            self.txt_cookies.setText(path)

    def _populate_models_combo(self, models: list[dict], preserve_model: str = ""):
        from models.agy_config import is_banned_low_tier_model
        self._cached_models = [
            m for m in list(models or [])
            if not is_banned_low_tier_model(str((m or {}).get("id") or ""))
        ]
        cur_cfg = self._collect_config_from_ui()
        cur_model = preserve_model or cur_cfg.get("model", "")
        cur_light = cur_cfg.get("light_model", DEFAULT_LIGHT_MODEL)
        cur_stage_models = dict(cur_cfg.get("stage_models") or {})

        def _fill_one(cmb: QComboBox, empty_label: str, selected_val: str):
            cmb.blockSignals(True)
            cmb.clear()
            cmb.addItem(empty_label, "")
            matched_idx = 0
            for m in self._cached_models:
                mid = str(m.get("id") or "").strip()
                lbl = str(m.get("label") or mid).strip()
                if not mid:
                    continue
                disp = f"{lbl}  [{mid}]" if lbl != mid else mid
                cmb.addItem(disp, mid)
                if selected_val and mid == selected_val:
                    matched_idx = cmb.count() - 1
            if selected_val and matched_idx == 0:
                cmb.addItem(selected_val, selected_val)
                matched_idx = cmb.count() - 1
            cmb.setCurrentIndex(matched_idx)
            cmb.blockSignals(False)

        _fill_one(self.cmb_model, "（跟随 agy 默认模型）", cur_model)
        _fill_one(self.cmb_light_model, "（留空则跟随主力模型）", cur_light)
        for st_key, cmb_m in self._stage_model_combos.items():
            self._populate_stage_model_combo(cmb_m, cur_stage_models.get(st_key, MODEL_TOKEN_MAIN))

    def _run_probe(self):
        if self._probe_thread and self._probe_thread.isRunning():
            return
        self.btn_probe.setEnabled(False)
        self.lbl_probe_status.setText("⏳ 正在体检 Antigravity CLI、MCP 注册与模型列表...")
        self.lbl_probe_status.setStyleSheet(
            "padding: 6px 10px; border-radius: 6px; background: #FEF3C7; color: #92400E; font-size: 12px;"
        )
        cfg = self._collect_config_from_ui()
        self._probe_thread = _AgyProbeThread(cfg, self)
        self._probe_thread.done_signal.connect(self._on_probe_done)
        self._probe_thread.start()

    def _on_probe_done(self, res: dict):
        self.btn_probe.setEnabled(True)
        if res.get("agy_bin"):
            self.txt_agy_path.setText(res["agy_bin"])
        models = res.get("models") or []
        if models:
            self._populate_models_combo(models)
        if res.get("ok"):
            mcp_txt = (
                "✅ FlowCue MCP 已注册并启用"
                if res.get("flowcue_mcp_enabled")
                else ("⚠️ FlowCue MCP 已注册但未启用" if res.get("flowcue_mcp_registered") else "⚠️ 尚未注册 FlowCue MCP（请点右侧按钮一键接入）")
            )
            self.lbl_probe_status.setText(
                f"✅ agy v{res.get('version')} 正常 ｜ {mcp_txt} ｜ 可用模型 {len(models)} 个"
            )
            self.lbl_probe_status.setStyleSheet(
                "padding: 6px 10px; border-radius: 6px; background: #DCFCE7; color: #166534; font-size: 12px;"
            )
        else:
            self.lbl_probe_status.setText(f"❌ 体检未通过：{res.get('error') or '未知错误'}")
            self.lbl_probe_status.setStyleSheet(
                "padding: 6px 10px; border-radius: 6px; background: #FEE2E2; color: #991B1B; font-size: 12px;"
            )

    def _refresh_models(self):
        if self._models_thread and self._models_thread.isRunning():
            return
        self.btn_refresh_models.setEnabled(False)
        self.btn_refresh_models.setText("⏳ 拉取中...")
        cfg = self._collect_config_from_ui()
        self._models_thread = _AgyModelsThread(cfg, self)
        self._models_thread.done_signal.connect(self._on_models_loaded)
        self._models_thread.start()

    def _on_models_loaded(self, ok: bool, models: list, err: str):
        self.btn_refresh_models.setEnabled(True)
        self.btn_refresh_models.setText("🔄 刷新模型列表")
        if ok and models:
            self._populate_models_combo(models)
            self.lbl_probe_status.setText(f"✅ 已刷新 {len(models)} 个可用 Antigravity 模型")
            self.lbl_probe_status.setStyleSheet(
                "padding: 6px 10px; border-radius: 6px; background: #DCFCE7; color: #166534; font-size: 12px;"
            )
        else:
            QMessageBox.warning(self, "刷新模型失败", err or "未能获取到模型列表")

    def _register_mcp(self):
        cfg = self._collect_config_from_ui()
        ok, msg = register_flowcue_mcp_in_agy(cfg.get("agy_cli_path", ""), self.agy_runner.data_dir)
        if ok:
            self.lbl_probe_status.setText(f"✅ {msg}")
            self.lbl_probe_status.setStyleSheet(
                "padding: 6px 10px; border-radius: 6px; background: #DCFCE7; color: #166534; font-size: 12px;"
            )
        else:
            QMessageBox.warning(self, "接入 FlowCue MCP 失败", msg)

    def _save_settings(self):
        cfg = self._collect_config_from_ui()
        saved = self.agy_runner.update_config(cfg)
        self.spn_concurrency.setValue(int(saved["max_concurrency"]))
        self.spn_timeout.setValue(int(saved.get("stage_timeout_sec", 0)))
        to_val = int(saved.get("stage_timeout_sec", 0))
        to_txt = "不限时 (0s)" if to_val <= 0 else f"{to_val} 秒"
        route_tag = f"省额路由(轻:{saved.get('light_model') or '随主力'})" if saved.get("stage_routing_enabled") else "全局统一"
        self.lbl_probe_status.setText(
            f"💾 已保存：主力={saved.get('model') or '默认'} ｜ {route_tag} ｜ 最大并发={saved['max_concurrency']} 路 ｜ 单阶段超时={to_txt}"
        )
        self.lbl_probe_status.setStyleSheet(
            "padding: 6px 10px; border-radius: 6px; background: #DBEAFE; color: #1E40AF; font-size: 12px;"
        )
        if hasattr(self, "lbl_routing_save_tip"):
            self.lbl_routing_save_tip.setText(f"✅ 已保存分环节路由配置（{route_tag}），下次 AI 执行立即生效！")
            self.lbl_routing_save_tip.setStyleSheet("font-size: 12px; color: #15803D; font-weight: bold;")
        if hasattr(self, "lbl_skills_save_tip"):
            total_bound = sum(len(v) for v in (saved.get("stage_skills") or {}).values())
            self.lbl_skills_save_tip.setText(f"✅ 已保存全部环节技能配置（共绑定 {total_bound} 项），下次 AI 执行立即生效！")
            self.lbl_skills_save_tip.setStyleSheet("font-size: 12px; color: #15803D; font-weight: bold;")

    # ──────────────────────────────── Job Monitor Tab
    def _status_badge(self, status: str) -> str:
        return {
            "queued": "⏳ 排队",
            "downloading": "📥 下载中",
            "running": "🤖 运行中",
            "done": "✅ 完成",
            "failed": "❌ 失败",
            "cancelled": "⏹ 已停",
        }.get(status, status)

    def _refresh_jobs_table(self):
        jobs = self.agy_runner.list_jobs()
        r_cnt, q_cnt = self.agy_runner.get_counts()
        self.lbl_queue_summary.setText(
            f"运行中: {r_cnt} ｜ 排队中: {q_cnt} ｜ 并发上限: {self.agy_runner.max_concurrency()} ｜ 历史任务: {len(jobs)}"
        )

        prev_sel = self._selected_job_id
        self.tbl_jobs.blockSignals(True)
        self.tbl_jobs.setRowCount(len(jobs))
        restore_row = -1
        for row_idx, j in enumerate(jobs):
            jid = j["job_id"]
            if jid == prev_sel:
                restore_row = row_idx
            it_st = QTableWidgetItem(self._status_badge(j["status"]))
            it_st.setData(Qt.ItemDataRole.UserRole, jid)
            it_step = QTableWidgetItem(f"步{j['step']}·{j['stage_short']}")
            it_proj = QTableWidgetItem(j["project_name"])
            jm = str(j.get("model") or "默认")
            je = str(j.get("effort") or "").strip()
            it_mod = QTableWidgetItem(f"{jm} ({je})" if je else jm)
            elapsed = j.get("elapsed_sec", 0.0)
            it_el = QTableWidgetItem(f"{elapsed:.1f}s" if elapsed > 0 else "-")
            it_msg = QTableWidgetItem(j.get("status_text") or "")
            for ci, item in enumerate((it_st, it_step, it_proj, it_mod, it_el, it_msg)):
                self.tbl_jobs.setItem(row_idx, ci, item)
        if restore_row >= 0:
            self.tbl_jobs.selectRow(restore_row)
        elif jobs and not prev_sel:
            self.tbl_jobs.selectRow(0)
            self._selected_job_id = jobs[0]["job_id"]
            self._load_selected_job_logs()
        self.tbl_jobs.blockSignals(False)

    def _on_job_updated(self, _snap: dict):
        self._refresh_jobs_table()
        if _snap.get("job_id") == self._selected_job_id:
            self._load_selected_job_logs()

    def _on_queue_changed(self, _r: int, _q: int):
        self._refresh_jobs_table()

    def _on_job_log(self, job_id: str, line: str):
        if job_id == self._selected_job_id:
            self.txt_job_log.appendPlainText(line)

    def _on_job_row_selected(self):
        rows = self.tbl_jobs.selectionModel().selectedRows()
        if not rows:
            return
        item = self.tbl_jobs.item(rows[0].row(), 0)
        if not item:
            return
        self._selected_job_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
        self._load_selected_job_logs()

    def _load_selected_job_logs(self):
        if not self._selected_job_id:
            self.txt_job_log.clear()
            return
        job = self.agy_runner.get_job(self._selected_job_id)
        if not job:
            return
        self.txt_job_log.setPlainText("\n".join(job.get("logs") or []))
        sb = self.txt_job_log.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _cancel_selected_job(self):
        if not self._selected_job_id:
            return
        self.agy_runner.cancel_job(self._selected_job_id)

    def _retry_selected_job(self):
        if not self._selected_job_id:
            return
        try:
            new_j = self.agy_runner.retry_job(self._selected_job_id)
            if new_j:
                self._selected_job_id = new_j["job_id"]
                self._refresh_jobs_table()
        except Exception as e:
            QMessageBox.warning(self, "重试失败", str(e))

    def _open_selected_log(self):
        if not self._selected_job_id:
            return
        job = self.agy_runner.get_job(self._selected_job_id)
        lf = (job or {}).get("log_file") or ""
        if lf and os.path.isfile(lf):
            try:
                os.startfile(lf)
            except Exception as e:
                QMessageBox.warning(self, "打开日志失败", str(e))
        else:
            QMessageBox.information(self, "提示", "该任务暂无可打开的日志文件。")

    def _clear_finished_and_dedup(self):
        deduped = self.agy_runner.deduplicate_queued_jobs()
        cleared = self.agy_runner.clear_finished_jobs()
        self._refresh_jobs_table()
        if deduped or cleared:
            self.lbl_queue_summary.setText(
                self.lbl_queue_summary.text() + f"   （🧹 已清理 {cleared} 条历史 / 去重 {deduped} 条排队）"
            )

    def _stop_all_jobs(self):
        self.agy_runner.stop_all()
        self._refresh_jobs_table()
