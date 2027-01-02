# -*- coding: utf-8 -*-
"""
FlowCue v1.9.0 统一设置中心（UnifiedSettingsDialog）

将原本散落在顶栏、GPT 生图、故事视频与双平台托管中的全部设置与目录路径收拢为一个清晰的 5 标签弹窗：
  Tab 0: 📁 目录路径总控（口播工作区 / GPT 总根目录 / 故事视频目录 / 成品归位上传目录 / 下载回收目录）
  Tab 1: 🤖 AI 引擎与 MCP（Antigravity CLI 路径、体检、模型、并发、超时、Cookies/代理、MCP 配置）
  Tab 2: 🎨 GPT 生图参数（普通/Pro 配额、连败冷却、失败重试、并发与生图辅助选项）
  Tab 3: 🎬 故事视频与剪辑（RH/Flow 默认模型与分辨率、巡航间隔、剪辑通用要求与水印）
  Tab 4: 🎨 外观与口播规则（亮暗主题、界面缩放、完整口播断句/积分规则与运镜预设入口）
"""
from __future__ import annotations

import os
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QGuiApplication
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from models.agy_config import MAX_CONCURRENCY, MIN_CONCURRENCY, resolve_agy_binary
from models.config_manager import ConfigManager
from models.story_edit_rules import load_global_edit_rules
from models.story_project_model import (
    DEFAULT_FLOW_STORY_MODEL,
    DEFAULT_FLOW_STORY_RATIO,
    DEFAULT_FLOW_STORY_RESOLUTION,
    DEFAULT_RH_MODE,
    DEFAULT_RH_MODEL,
    DEFAULT_RH_RATIO,
    DEFAULT_RH_RESOLUTION,
    FLOW_STORY_MODELS,
    FLOW_STORY_RATIOS,
    FLOW_STORY_RESOLUTIONS,
    RUNNINGHUB_MODES,
    RUNNINGHUB_MODELS,
    RUNNINGHUB_RATIOS,
    RUNNINGHUB_RESOLUTIONS,
)
from services.agy_runner import (
    AGY_INSTALL_PS_COMMAND,
    build_agy_assistant_setup_prompt,
    launch_agy_login_terminal,
    register_flowcue_mcp_in_agy,
)
from views.agy_config_dialog import _AgyInstallThread, _AgyModelsThread, _AgyProbeThread


class UnifiedSettingsDialog(QDialog):
    """FlowCue 全局「⚙️ 统一设置中心」。"""

    TAB_PATHS = 0
    TAB_AI = 1
    TAB_GPT = 2
    TAB_STORY = 3
    TAB_APPEARANCE = 4
    TAB_SKILLS = 5

    def __init__(self, main_window, *, initial_tab: int = 0, parent=None):
        dlg_parent = parent if isinstance(parent, QWidget) else (main_window if isinstance(main_window, QWidget) else None)
        super().__init__(dlg_parent)
        self.mw = main_window
        self.cm: ConfigManager | None = getattr(main_window, "config_manager", None)
        self.agy_runner = getattr(main_window, "agy_runner", None)
        self.gpt_tab = getattr(main_window, "gpt_image_tab", None)
        self.story_tab = getattr(main_window, "story_video_tab", None)

        self._probe_thread: _AgyProbeThread | None = None
        self._models_thread: _AgyModelsThread | None = None
        self._install_thread: _AgyInstallThread | None = None
        self._cached_models: list[dict] = []
        self._pro_group_checks: dict[str, QCheckBox] = {}
        self.ui_scale_changed: bool = False
        self._orig_ui_scale: float = float(getattr(self.cm, "ui_scale", 1.0) or 1.0) if self.cm else 1.0
        self._orig_theme_mode: str = str(getattr(self.cm, "theme_mode", "light") or "light") if self.cm else "light"
        self.rules_panel = None

        self.setWindowTitle("⚙️ FlowCue 统一设置中心")
        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else None
        init_w = min(900, int(avail.width() * 0.90)) if avail else 880
        init_h = min(680, int(avail.height() * 0.88)) if avail else 660
        self.resize(init_w, init_h)
        self.setMinimumSize(660, 500)
        self._init_ui()
        self._load_all_into_ui()

        if 0 <= int(initial_tab) < self.tabs.count():
            self.tabs.setCurrentIndex(int(initial_tab))

    @staticmethod
    def _mk_btn(text: str, bg: str = "#475569", hover: str = "#334155") -> QPushButton:
        b = QPushButton(text)
        b.setStyleSheet(
            f"QPushButton {{ background-color: {bg}; color: white; font-weight: bold; "
            f"padding: 5px 11px; border-radius: 5px; font-size: 12px; border: none; }}"
            f"QPushButton:hover {{ background-color: {hover}; }}"
            f"QPushButton:disabled {{ background-color: #9CA3AF; }}"
        )
        return b

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_paths_tab(), "📁 目录与工位")
        self.tabs.addTab(self._build_ai_tab(), "🤖 AI 引擎与 MCP")
        self.tabs.addTab(self._build_gpt_tab(), "🎨 全自动生图参数")
        self.tabs.addTab(self._build_story_tab(), "🎬 故事视频与剪辑")
        self.tabs.addTab(self._build_appearance_tab(), "🎨 外观与口播规则")
        self.tabs.addTab(self._build_skills_tab(), "🧩 AI 技能")
        root.addWidget(self.tabs, 1)

        foot = QHBoxLayout()
        self.lbl_save_status = QLabel("修改任意标签页后点击右侧「💾 保存全部设置」立即生效。")
        self.lbl_save_status.setStyleSheet("font-size: 12px; color: #475569;")
        foot.addWidget(self.lbl_save_status, 1)

        btn_cancel = self._mk_btn("关闭", "#64748B", "#475569")
        btn_cancel.clicked.connect(self.reject)
        foot.addWidget(btn_cancel)

        self.btn_save_all = self._mk_btn("💾 保存全部设置", "#2563EB", "#1D4ED8")
        self.btn_save_all.clicked.connect(self.save_all_settings)
        foot.addWidget(self.btn_save_all)
        root.addLayout(foot)

    # ── Tab 0: 目录路径总控 ────────────────────────────────
    def _build_paths_tab(self) -> QWidget:
        outer = QWidget()
        outer_lay = QVBoxLayout(outer)
        outer_lay.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        outer_lay.addWidget(scroll)

        w = QWidget()
        scroll.setWidget(w)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)

        hint = QLabel(
            "全软件所有核心工作目录与输出目录统一在此配置（平时只需设置一次，页面顶部不再常驻冗长路径框）。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(
            "background: #EFF6FF; color: #1E3A8A; border: 1px solid #BFDBFE; "
            "border-radius: 6px; padding: 8px 10px; font-size: 12px;"
        )
        lay.addWidget(hint)

        dock_box = QGroupBox("🪟 浏览器固定工位与网页缩放（全局生效 · 绝不置顶）")
        dock_grid = QGridLayout(dock_box)
        dock_grid.setSpacing(8)

        self.chk_browser_dock_enabled = QCheckBox(
            "启用全局固定工位（故事视频 Muse/Flow/Dola/PixVerse、Gemini配乐、全局托管、全自动生图、Colab 统一生效）"
        )
        self.chk_browser_dock_enabled.setChecked(True)
        dock_grid.addWidget(self.chk_browser_dock_enabled, 0, 0, 1, 4)

        dock_grid.addWidget(QLabel("工位布局模式:"), 1, 0)
        self.cmb_browser_dock_mode = QComboBox()
        from services.browser_dock_manager import list_dock_modes
        for _spec in list_dock_modes():
            _tag = "（默认）" if _spec["key"] == "right_4" else ""
            self.cmb_browser_dock_mode.addItem(
                f"{_spec['label']}{_tag} · {_spec['desc']}，全局上限 {_spec['max_slots']} 个",
                _spec["key"],
            )
        dock_grid.addWidget(self.cmb_browser_dock_mode, 1, 1, 1, 3)

        dock_grid.addWidget(QLabel("网页独立缩放:"), 2, 0)
        self.spn_browser_dock_zoom = QSpinBox()
        self.spn_browser_dock_zoom.setRange(30, 100)
        self.spn_browser_dock_zoom.setSingleStep(5)
        self.spn_browser_dock_zoom.setSuffix("%")
        self.spn_browser_dock_zoom.setValue(50)
        self.spn_browser_dock_zoom.setToolTip("仅对自动化标签页独立缩放（per-tab scope），不影响日常手动浏览；默认 50%")
        dock_grid.addWidget(self.spn_browser_dock_zoom, 2, 1)

        self.btn_tile_online_now = self._mk_btn("📐 立即整理当前在线浏览器", "#0284C7", "#0369A1")
        self.btn_tile_online_now.clicked.connect(self._tile_online_browsers_now)
        dock_grid.addWidget(self.btn_tile_online_now, 2, 2)

        self.lbl_dock_live_status = QLabel("")
        self.lbl_dock_live_status.setStyleSheet("font-size: 11px; color: #475569;")
        dock_grid.addWidget(self.lbl_dock_live_status, 2, 3)

        dock_note = QLabel(
            "💡 所有固定工位窗口严格不置顶（非 TOPMOST），绝不会压住你左半屏的工作窗口；"
            "任意工位完成关闭后，排队中的下一个浏览器会自动顶入该空位。"
        )
        dock_note.setWordWrap(True)
        dock_note.setStyleSheet(
            "font-size: 11px; color: #0F766E; background: #F0FDFA; "
            "border: 1px solid #99F6E4; border-radius: 5px; padding: 6px 8px;"
        )
        dock_grid.addWidget(dock_note, 3, 0, 1, 4)
        lay.addWidget(dock_box)

        box = QGroupBox("核心目录路径配置")
        grid = QGridLayout(box)
        grid.setSpacing(10)

        def _add_path_row(row_idx: int, label_txt: str, placeholder: str, tooltip: str) -> QLineEdit:
            lbl = QLabel(label_txt)
            lbl.setToolTip(tooltip)
            grid.addWidget(lbl, row_idx, 0)
            edt = QLineEdit()
            edt.setPlaceholderText(placeholder)
            edt.setToolTip(tooltip)
            grid.addWidget(edt, row_idx, 1)
            b_pick = self._mk_btn("📂 选择", "#2563EB", "#1D4ED8")
            b_pick.clicked.connect(lambda _c=False, e=edt, title=label_txt: self._pick_dir(e, title))
            grid.addWidget(b_pick, row_idx, 2)
            b_open = self._mk_btn("📁 打开", "#64748B", "#475569")
            b_open.clicked.connect(lambda _c=False, e=edt: self._open_dir(e))
            grid.addWidget(b_open, row_idx, 3)
            return edt

        self.edt_ws_base_path = _add_path_row(
            0,
            "📋 口播项目目录:",
            "「项目管理」当前激活工作区的存储总目录...",
            "用于「📋 项目管理 / 🤖 全局托管 / 👁️ 快速审核 / 🎞️ 批量Reels」",
        )
        self.edt_batch_dir = _add_path_row(
            1,
            "🚀 批量生成目录:",
            "「批量生成」独立视频输出/归位目标目录（可与口播项目目录相同或不同；留空则跟随口播项目目录）...",
            "用于「🚀 批量生成」的视频下载归位目标目录（每个任务归位到 <此目录>/<任务名称>/）",
        )
        self.edt_batch_browser_dl_dir = _add_path_row(
            2,
            "📥 批量浏览器下载目录:",
            "浏览器下载 Flow 视频的根目录（批量生成归位时自动扫描 <此目录>/Flow/<任务名>/；留空默认系统 Downloads）...",
            "点击批量生成「🔍 归位」时，在此目录下的 Flow 文件夹中按任务名称查找视频，并自动归位到「🚀 批量生成目录」下对应任务文件夹",
        )
        self.edt_gpt_root_dir = _add_path_row(
            3,
            "🎨 全自动生图根目录:",
            "选择一次全自动生图总项目根目录，自动按大任务与阶段落盘...",
            "用于「🎨 全自动生图」所有大任务资产与关键帧存放目录",
        )
        self.edt_story_root_dir = _add_path_row(
            4,
            "🎬 故事视频根目录:",
            "含各故事项目文件夹的总根目录...",
            "用于「🎬 故事视频」扫描分镜、下载视频与 AI 精剪",
        )
        self.edt_story_export_dir = _add_path_row(
            5,
            "📦 成片归位上传目录:",
            "成品汇总上传根目录（归位时自动按 YYYY-MM-DD 建日期子夹）...",
            "点击故事视频「📦 成片归位」时，将各项目已完成成片移动至 <此目录>/<今天日期>/ 并自动打开该日期文件夹",
        )
        self.edt_story_adopt_dir = _add_path_row(
            6,
            "📥 故事浏览器下载回收目录:",
            "可选：浏览器下载故事分镜视频的固定回收目录...",
            "当浏览器把故事分镜视频下载到统一文件夹时，可通过「回收下载视频」一键归位到对应项目 videos/",
        )
        self.edt_atlas_root_dir = _add_path_row(
            7,
            "📚 创作图鉴存储目录:",
            "必填（使用创作图鉴前必须配置）：存放模块化创意卡牌与参考素材的总根目录...",
            "存放「📚 创作图鉴」的 8 大创意板块卡牌（card.json + 封面与参考素材），支持随时跨盘迁移",
        )
        self.edt_reels_title_cards_dir = _add_path_row(
            8,
            "🏷️ 标题卡片目录:",
            "存放 AI 通过 Canva 设计并下载的 1080×1920 透明背景 PNG 标题卡片（留空默认存入项目 merged_output/cards/）...",
            "用于批量 Reels 合成时自动匹配并叠加片头透明 PNG 标题卡片（时长自动按标题文案对齐）",
        )
        self.edt_reels_phone_cards_dir = _add_path_row(
            9,
            "📞 电话卡片目录:",
            "存放本地准备好的 1080×1920 透明背景 PNG 电话卡片库（按导入的卡片名称自动匹配）...",
            "用于批量 Reels 合成时按电话卡片名称自动匹配对应 PNG，从第 30 秒叠加至视频结束",
        )
        self.edt_duet_viral_dir = _add_path_row(
            10,
            "🎞️ 合拍原视频库目录:",
            "存放合拍爆帖原视频与首帧指纹/前20秒语音索引的总目录...",
            "用于「🎬 制作合成（合拍）→ 原视频库」扫描本地视频、云端查重入库与标题语义匹配",
        )
        self.edt_duet_workspace_dir = _add_path_row(
            11,
            "🎭 合拍工作与导出目录:",
            "存放合拍每日人物任务、卡片缓存、自定义模板与最终合拍成片（按 YYYY-MM-DD 归档）...",
            "用于「🎬 制作合成（合拍）」全流程数据持久化与批量导出；人物生成视频默认落盘在浏览器默认下载路径/合拍/YYYY-MM-DD/",
        )

        lay.addWidget(box)
        lay.addStretch(1)
        return outer

    def _pick_dir(self, target_edit: QLineEdit, title: str):
        cur = target_edit.text().strip()
        start = cur if cur and os.path.isdir(cur) else ""
        chosen = QFileDialog.getExistingDirectory(self, f"选择 {title.rstrip(':')}", start)
        if chosen:
            target_edit.setText(chosen)

    def _tile_online_browsers_now(self):
        from services.browser_dock_manager import get_browser_dock_manager

        dock = get_browser_dock_manager()
        dock.configure(
            enabled=self.chk_browser_dock_enabled.isChecked(),
            mode=str(self.cmb_browser_dock_mode.currentData() or "right_4"),
            zoom_pct=self.spn_browser_dock_zoom.value(),
        )
        ps = getattr(self.mw, "plugin_server", None)
        if ps is None or not dock.enabled:
            self.lbl_dock_live_status.setText("工位已关闭或插件服务未启动")
            return
        tiled, overflow = ps.tile_all_online_clients(raise_no_activate=True)
        if tiled == 0 and overflow == 0:
            self.lbl_dock_live_status.setText("当前无在线浏览器")
        elif overflow > 0:
            self.lbl_dock_live_status.setText(f"已归位 {tiled} 个（超出上限 {overflow} 个未动）")
        else:
            self.lbl_dock_live_status.setText(f"已归位 {tiled} 个并同步 {dock.zoom_pct}%")
        if hasattr(self.mw, "_refresh_dock_header_pill"):
            self.mw._refresh_dock_header_pill()

    def _open_dir(self, target_edit: QLineEdit):
        p = target_edit.text().strip()
        if not p:
            QMessageBox.information(self, "提示", "请先选择目录。")
            return
        if not os.path.isdir(p):
            try:
                Path(p).mkdir(parents=True, exist_ok=True)
            except Exception as e:
                QMessageBox.warning(self, "打开失败", f"目录不存在且无法创建：\n{e}")
                return
        QDesktopServices.openUrl(QUrl.fromLocalFile(p))

    # ── Tab 1: AI 引擎与 MCP ──────────────────────────────
    def _build_ai_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)

        grp_cli = QGroupBox("1. Antigravity CLI (agy) 连接与 FlowCue MCP")
        cli_v = QVBoxLayout(grp_cli)
        cli_v.setSpacing(8)

        row_bin = QHBoxLayout()
        row_bin.addWidget(QLabel("agy 可执行路径:"))
        self.txt_agy_path = QLineEdit()
        self.txt_agy_path.setPlaceholderText("留空将自动探测 PATH 及 %LOCALAPPDATA%\\agy\\bin\\agy.exe")
        row_bin.addWidget(self.txt_agy_path, 1)
        b_br = self._mk_btn("📁 浏览", "#64748B", "#475569")
        b_br.clicked.connect(self._browse_agy_bin)
        row_bin.addWidget(b_br)
        b_det = self._mk_btn("🔍 探测", "#0284C7", "#0369A1")
        b_det.clicked.connect(self._auto_detect_agy)
        row_bin.addWidget(b_det)
        cli_v.addLayout(row_bin)

        row_act = QHBoxLayout()
        self.btn_probe = self._mk_btn("🩺 一键体检 (版本 / MCP / 模型)", "#059669", "#047857")
        self.btn_probe.clicked.connect(self._run_probe)
        row_act.addWidget(self.btn_probe)

        self.btn_reg_mcp = self._mk_btn("🔌 一键接入 FlowCue MCP", "#0D9488", "#0F766E")
        self.btn_reg_mcp.clicked.connect(self._register_mcp)
        row_act.addWidget(self.btn_reg_mcp)

        b_mcp_cfg = self._mk_btn("📋 查看 MCP 接入详情", "#475569", "#334155")
        b_mcp_cfg.clicked.connect(lambda: self.mw.open_mcp_config_dialog() if hasattr(self.mw, "open_mcp_config_dialog") else None)
        row_act.addWidget(b_mcp_cfg)
        row_act.addStretch(1)
        cli_v.addLayout(row_act)

        row_easy = QHBoxLayout()
        self.btn_install_agy = self._mk_btn("⬇️ 一键自动安装并接入", "#2563EB", "#1D4ED8")
        self.btn_install_agy.setToolTip("零门槛后台安装 Antigravity CLI (agy)，装完自动接入 FlowCue MCP 并体检（无需手动打开 PowerShell）")
        self.btn_install_agy.clicked.connect(self._install_agy_cli)
        row_easy.addWidget(self.btn_install_agy)

        self.btn_copy_ai_setup = self._mk_btn("🤖 复制发给 Antigravity 帮我装", "#7C3AED", "#6D28D9")
        self.btn_copy_ai_setup.setToolTip("复制包含本机真实路径的一键配置提示词，直接粘贴发给 Antigravity 聊天框即可全自动装好配好")
        self.btn_copy_ai_setup.clicked.connect(self._copy_ai_setup_prompt)
        row_easy.addWidget(self.btn_copy_ai_setup)

        self.btn_login_agy = self._mk_btn("🔑 一键登录授权", "#D97706", "#B45309")
        self.btn_login_agy.setToolTip("首次使用 agy 需完成 Google 账号登录授权；点此自动弹出登录窗口")
        self.btn_login_agy.clicked.connect(self._launch_agy_login)
        row_easy.addWidget(self.btn_login_agy)

        self.btn_copy_install_cmd = self._mk_btn("📋 复制命令", "#64748B", "#475569")
        self.btn_copy_install_cmd.setToolTip(f"复制官方 PowerShell 安装命令：{AGY_INSTALL_PS_COMMAND}")
        self.btn_copy_install_cmd.clicked.connect(self._copy_raw_install_cmd)
        row_easy.addWidget(self.btn_copy_install_cmd)
        row_easy.addStretch(1)
        cli_v.addLayout(row_easy)

        self.lbl_probe_status = QLabel(
            "新手推荐：未装 CLI 请点「⬇️ 一键自动安装并接入」或「🤖 复制发给 Antigravity 帮我装」；已装请点「🩺 一键体检」。"
        )
        self.lbl_probe_status.setWordWrap(True)
        self.lbl_probe_status.setStyleSheet(
            "padding: 6px 10px; border-radius: 6px; background: #F1F5F9; color: #334155; font-size: 12px;"
        )
        cli_v.addWidget(self.lbl_probe_status)
        lay.addWidget(grp_cli)

        grp_exec = QGroupBox("2. 模型、并发与超时策略（全流程 8 步统一生效）")
        form = QFormLayout(grp_exec)
        form.setSpacing(8)

        row_mod = QHBoxLayout()
        self.cmb_model = QComboBox()
        self.cmb_model.setEditable(True)
        self.cmb_model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cmb_model.lineEdit().setPlaceholderText("留空 = 使用 agy 默认模型")
        row_mod.addWidget(self.cmb_model, 1)
        self.btn_refresh_models = self._mk_btn("🔄 刷新模型", "#4F46E5", "#4338CA")
        self.btn_refresh_models.clicked.connect(self._refresh_models)
        row_mod.addWidget(self.btn_refresh_models)
        form.addRow("统一使用模型:", row_mod)

        row_conc = QHBoxLayout()
        self.spn_concurrency = QSpinBox()
        self.spn_concurrency.setRange(MIN_CONCURRENCY, MAX_CONCURRENCY)
        self.spn_concurrency.setSuffix(" 路并行")
        row_conc.addWidget(self.spn_concurrency)
        lbl_ch = QLabel("默认 1 最稳，日常推荐 2~3，上限 5（不同项目并行，同项目互斥）")
        lbl_ch.setStyleSheet("color: #64748B; font-size: 11px;")
        row_conc.addWidget(lbl_ch, 1)
        form.addRow("最大并发数:", row_conc)

        row_to = QHBoxLayout()
        self.spn_timeout = QSpinBox()
        self.spn_timeout.setRange(0, 14400)
        self.spn_timeout.setSingleStep(300)
        self.spn_timeout.setSuffix(" 秒")
        self.spn_timeout.setSpecialValueText("不限时 (0s)")
        self.spn_timeout.setToolTip("默认 0 秒（不限时），支持超时后自动 --resume 断点续跑")
        row_to.addWidget(self.spn_timeout)
        self.chk_auto_approve = QCheckBox("无头自动放行工具权限 (--dangerously-skip-permissions)")
        self.chk_auto_approve.setChecked(True)
        row_to.addWidget(self.chk_auto_approve, 1)
        form.addRow("单阶段超时:", row_to)
        lay.addWidget(grp_exec)

        grp_dl = QGroupBox("3. 云盘与参考视频下载配置（Google Drive / Facebook / Instagram / TikTok）")
        form_dl = QFormLayout(grp_dl)
        form_dl.setSpacing(8)
        row_gd_ck = QHBoxLayout()
        self.txt_gdrive_cookies = QLineEdit()
        self.txt_gdrive_cookies.setPlaceholderText("可选：当 Google Drive 文件夹/图片需要团队账号登录（报 401）时指定 Netscape 格式 cookies.txt")
        row_gd_ck.addWidget(self.txt_gdrive_cookies, 1)
        b_gd_ck = self._mk_btn("📁 选择", "#2563EB", "#1D4ED8")
        b_gd_ck.clicked.connect(self._browse_gdrive_cookies)
        row_gd_ck.addWidget(b_gd_ck)
        b_gd_clr = self._mk_btn("🗑️ 清除", "#64748B", "#475569")
        b_gd_clr.clicked.connect(lambda: self.txt_gdrive_cookies.setText(""))
        row_gd_clr_tip = "清除已配置的 Google Drive 网盘 Cookie 路径"
        b_gd_clr.setToolTip(row_gd_clr_tip)
        row_gd_ck.addWidget(b_gd_clr)
        form_dl.addRow("Google Drive 网盘 Cookies:", row_gd_ck)

        row_ck = QHBoxLayout()
        self.txt_cookies = QLineEdit()
        self.txt_cookies.setPlaceholderText("可选：仅当 FB / IG 链接要求登录时指定 Netscape 格式 cookies.txt")
        row_ck.addWidget(self.txt_cookies, 1)
        b_ck = self._mk_btn("📁 选择", "#64748B", "#475569")
        b_ck.clicked.connect(self._browse_cookies)
        row_ck.addWidget(b_ck)
        form_dl.addRow("社媒参考视频 Cookies:", row_ck)
        self.txt_proxy = QLineEdit()
        self.txt_proxy.setPlaceholderText("可选：下载代理（例如 http://127.0.0.1:7890），留空跟随系统网络")
        form_dl.addRow("下载代理:", self.txt_proxy)
        lay.addWidget(grp_dl)

        lay.addStretch(1)
        return w

    # ── Tab 2: GPT 生图参数 ───────────────────────────────
    def _build_gpt_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(scroll.Shape.NoFrame)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)

        grp_acc = QGroupBox("1. ChatGPT 配额检测与并发策略")
        g1 = QGridLayout(grp_acc)
        g1.setSpacing(8)

        self.chk_gpt_feedback_quota = QCheckBox(
            "按 ChatGPT 实时反馈检测额度（推荐，默认开启；不死记次数，触达上限后按页面提示解锁时间或默认 24 小时冷却）"
        )
        self.chk_gpt_feedback_quota.setChecked(True)
        g1.addWidget(self.chk_gpt_feedback_quota, 0, 0, 1, 4)

        g1.addWidget(QLabel("固定每日上限(关闭反馈模式时):"), 1, 0)
        self.spn_gpt_max_per_acc = QSpinBox()
        self.spn_gpt_max_per_acc.setRange(1, 20)
        self.spn_gpt_max_per_acc.setSuffix(" 次/天")
        self.chk_gpt_feedback_quota.toggled.connect(lambda checked: self.spn_gpt_max_per_acc.setEnabled(not checked))
        g1.addWidget(self.spn_gpt_max_per_acc, 1, 1)

        g1.addWidget(QLabel("手动全局并发:"), 1, 2)
        self.spn_gpt_batch_conc = QSpinBox()
        self.spn_gpt_batch_conc.setRange(1, 20)
        self.spn_gpt_batch_conc.setSuffix(" 浏览器")
        g1.addWidget(self.spn_gpt_batch_conc, 1, 3)

        g1.addWidget(QLabel("普通号连败冷却:"), 2, 0)
        self.spn_gpt_consec_fails = QSpinBox()
        self.spn_gpt_consec_fails.setRange(1, 20)
        self.spn_gpt_consec_fails.setSuffix(" 次")
        g1.addWidget(self.spn_gpt_consec_fails, 2, 1)

        g1.addWidget(QLabel("单任务出图超时:"), 2, 2)
        self.spn_gpt_timeout = QSpinBox()
        self.spn_gpt_timeout.setRange(60, 1800)
        self.spn_gpt_timeout.setSingleStep(30)
        self.spn_gpt_timeout.setSuffix(" 秒")
        g1.addWidget(self.spn_gpt_timeout, 2, 3)

        g1.addWidget(QLabel("参考图上传等待上限:"), 3, 0)
        self.spn_gpt_upload_timeout = QSpinBox()
        self.spn_gpt_upload_timeout.setRange(30, 900)
        self.spn_gpt_upload_timeout.setSingleStep(30)
        self.spn_gpt_upload_timeout.setSuffix(" 秒")
        self.spn_gpt_upload_timeout.setToolTip(
            "上传参考图阶段最长等待图片传完的时间（默认 180 秒 / 3 分钟）；网络较慢时可调大至 300~900 秒。\n"
            "注意：这是上限时间，只要图片全部传完会立刻继续填词发送，不会傻等满时间。"
        )
        g1.addWidget(self.spn_gpt_upload_timeout, 3, 1)

        g1.addWidget(QLabel("成图加载等待(防误补发):"), 3, 2)
        self.spn_gpt_image_load_grace = QSpinBox()
        self.spn_gpt_image_load_grace.setRange(10, 300)
        self.spn_gpt_image_load_grace.setSingleStep(10)
        self.spn_gpt_image_load_grace.setSuffix(" 秒")
        self.spn_gpt_image_load_grace.setToolTip(
            "ChatGPT 回复文字/操作栏后，判定「仅回复文字并补发」前等待成品大图加载的缓冲时间（默认 45 秒；慢网可调大至 60~180 秒）。\n"
            "注：若页面已出现「图片生成成功」或图片卡片，会自动加倍等待（≥90 秒），且图片加载好后会立刻收图，不会空等。"
        )
        g1.addWidget(self.spn_gpt_image_load_grace, 3, 3)

        lbl_up_hint = QLabel("提示：以上均为上限/缓冲时间；上传或成图加载完成会立即进入下一步，慢网建议适当调大")
        lbl_up_hint.setStyleSheet("color: #64748B; font-size: 11px;")
        g1.addWidget(lbl_up_hint, 4, 0, 1, 4)
        lay.addWidget(grp_acc)

        grp_pro = QGroupBox("2. 付费 ChatGPT Pro 分组（无每日上限）与自动重试")
        pro_v = QVBoxLayout(grp_pro)
        pro_v.setSpacing(8)
        self.pro_groups_host = QWidget()
        self.pro_groups_grid = QGridLayout(self.pro_groups_host)
        self.pro_groups_grid.setContentsMargins(0, 0, 0, 0)
        self.pro_groups_grid.setSpacing(6)
        pro_v.addWidget(self.pro_groups_host)

        g2 = QGridLayout()
        g2.setSpacing(8)
        g2.addWidget(QLabel("Pro 账号连败冷却:"), 0, 0)
        self.spn_gpt_pro_fails = QSpinBox()
        self.spn_gpt_pro_fails.setRange(1, 30)
        self.spn_gpt_pro_fails.setSuffix(" 次")
        g2.addWidget(self.spn_gpt_pro_fails, 0, 1)

        g2.addWidget(QLabel("全流程后失败重试:"), 0, 2)
        self.spn_gpt_retry_rounds = QSpinBox()
        self.spn_gpt_retry_rounds.setRange(0, 5)
        self.spn_gpt_retry_rounds.setSuffix(" 遍")
        self.spn_gpt_retry_rounds.setSpecialValueText("0 遍（不重试）")
        g2.addWidget(self.spn_gpt_retry_rounds, 0, 3)
        pro_v.addLayout(g2)
        lay.addWidget(grp_pro)

        grp_opt = QGroupBox("3. 生图辅助选项")
        opt_v = QVBoxLayout(grp_opt)
        opt_v.setSpacing(6)
        self.chk_gpt_collage = QCheckBox("参考图超过 3 张时自动拼接合并（避免超 ChatGPT 附件上限）")
        self.chk_gpt_nudge = QCheckBox("ChatGPT 仅回复文字不出图时自动补发一次生成指令")
        self.chk_gpt_web_search = QCheckBox("启用网页搜索（一般生图建议关闭）")
        opt_v.addWidget(self.chk_gpt_collage)
        opt_v.addWidget(self.chk_gpt_nudge)
        opt_v.addWidget(self.chk_gpt_web_search)
        lay.addWidget(grp_opt)

        grp_cols = QGroupBox("4. 表格导入列顺序（默认 7 列，可自定义）")
        cols_v = QVBoxLayout(grp_cols)
        cols_v.setSpacing(6)
        row_c = QHBoxLayout()
        self.lbl_gpt_import_cols = QLabel("")
        self.lbl_gpt_import_cols.setWordWrap(True)
        self.lbl_gpt_import_cols.setStyleSheet("font-size: 11px; color: #334155;")
        row_c.addWidget(self.lbl_gpt_import_cols, 1)
        b_gpt_cols = self._mk_btn("⚙️ 自定义导入列顺序", "#0D9488", "#0F766E")
        b_gpt_cols.clicked.connect(self._open_gpt_import_cols_dialog)
        row_c.addWidget(b_gpt_cols)
        cols_v.addLayout(row_c)
        lay.addWidget(grp_cols)

        grp_flow_img = QGroupBox("5. Google Flow 生图参数（图片模式 · 0 点数生图）")
        g_fi = QGridLayout(grp_flow_img)
        g_fi.setSpacing(8)
        g_fi.addWidget(QLabel("Flow 生图模型:"), 0, 0)
        self.cmb_flow_img_model = QComboBox()
        self.cmb_flow_img_model.addItem("🍌 Nano Banana 3", "nano_banana_3")
        self.cmb_flow_img_model.addItem("🍌 Nano Banana 2.1", "nano_banana_2_1")
        self.cmb_flow_img_model.addItem("🍌 Nano Banana 2 Lite", "nano_banana_2_lite")
        g_fi.addWidget(self.cmb_flow_img_model, 0, 1)

        g_fi.addWidget(QLabel("图片分辨率:"), 0, 2)
        self.cmb_flow_img_res = QComboBox()
        self.cmb_flow_img_res.addItems(["2K", "1K"])
        g_fi.addWidget(self.cmb_flow_img_res, 0, 3)

        g_fi.addWidget(QLabel("思考等级:"), 1, 0)
        self.cmb_flow_img_thinking = QComboBox()
        self.cmb_flow_img_thinking.addItems(["中", "低", "高"])
        g_fi.addWidget(self.cmb_flow_img_thinking, 1, 1)

        lbl_fi_tip = QLabel("提示：Flow 图片模式各模型均消耗 0 点数，且每任务固定 x1 输出、自动按任务尺寸切换比例并拉取高清原图。")
        lbl_fi_tip.setWordWrap(True)
        lbl_fi_tip.setStyleSheet("color: #0369A1; font-size: 11px;")
        g_fi.addWidget(lbl_fi_tip, 2, 0, 1, 4)
        lay.addWidget(grp_flow_img)

        lay.addStretch(1)
        scroll.setWidget(inner)
        return scroll

    # ── Tab 3: 故事视频与剪辑 ─────────────────────────────
    def _build_story_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(scroll.Shape.NoFrame)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)

        grp_rh = QGroupBox("1. RunningHub 国际站 (runow) 正片默认参数")
        g_rh = QGridLayout(grp_rh)
        g_rh.setSpacing(8)
        g_rh.addWidget(QLabel("默认模型:"), 0, 0)
        self.cmb_rh_model = QComboBox()
        self.cmb_rh_model.addItems(RUNNINGHUB_MODELS)
        g_rh.addWidget(self.cmb_rh_model, 0, 1)
        g_rh.addWidget(QLabel("参考模式:"), 0, 2)
        self.cmb_rh_mode = QComboBox()
        self.cmb_rh_mode.addItems(RUNNINGHUB_MODES)
        g_rh.addWidget(self.cmb_rh_mode, 0, 3)

        g_rh.addWidget(QLabel("画面比例:"), 1, 0)
        self.cmb_rh_ratio = QComboBox()
        self.cmb_rh_ratio.addItems(RUNNINGHUB_RATIOS)
        g_rh.addWidget(self.cmb_rh_ratio, 1, 1)
        g_rh.addWidget(QLabel("导出分辨率:"), 1, 2)
        self.cmb_rh_res = QComboBox()
        self.cmb_rh_res.addItems(RUNNINGHUB_RESOLUTIONS)
        g_rh.addWidget(self.cmb_rh_res, 1, 3)

        g_rh.addWidget(QLabel("H3 每浏览器上限:"), 2, 0)
        self.spn_rh_per_browser = QSpinBox()
        self.spn_rh_per_browser.setRange(1, 20)
        self.spn_rh_per_browser.setSuffix(" 个")
        g_rh.addWidget(self.spn_rh_per_browser, 2, 1)
        lay.addWidget(grp_rh)

        grp_fl = QGroupBox("2. Google Flow 默认参数（Omni 1.2 · 3~15s / ≤10图 / 免费号50分上限13s）")
        g_fl = QGridLayout(grp_fl)
        g_fl.setSpacing(8)
        g_fl.addWidget(QLabel("Flow 模型:"), 0, 0)
        self.cmb_flow_model = QComboBox()
        self.cmb_flow_model.addItems(FLOW_STORY_MODELS)
        g_fl.addWidget(self.cmb_flow_model, 0, 1)
        g_fl.addWidget(QLabel("画面比例:"), 0, 2)
        self.cmb_flow_ratio = QComboBox()
        self.cmb_flow_ratio.addItems(FLOW_STORY_RATIOS)
        g_fl.addWidget(self.cmb_flow_ratio, 0, 3)

        g_fl.addWidget(QLabel("导出分辨率:"), 1, 0)
        self.cmb_flow_res = QComboBox()
        self.cmb_flow_res.addItems(FLOW_STORY_RESOLUTIONS)
        g_fl.addWidget(self.cmb_flow_res, 1, 1)
        g_fl.addWidget(QLabel("单号最大积分:"), 1, 2)
        self.spn_flow_max_pts = QSpinBox()
        self.spn_flow_max_pts.setRange(0, 10000)
        self.spn_flow_max_pts.setSingleStep(15)
        self.spn_flow_max_pts.setSpecialValueText("不限制")
        self.spn_flow_max_pts.setSuffix(" 分/号")
        g_fl.addWidget(self.spn_flow_max_pts, 1, 3)
        lay.addWidget(grp_fl)

        grp_muse = QGroupBox("2.2 🎨 Muse 表格协同设置（Google 表格派单 + 云端参考图目录）")
        g_ms = QGridLayout(grp_muse)
        g_ms.setSpacing(8)
        g_ms.addWidget(QLabel("Google 表格链接:"), 0, 0)
        self.edt_muse_sheet_url = QLineEdit()
        self.edt_muse_sheet_url.setPlaceholderText("粘贴你自己的 Google 表格链接或 Spreadsheet ID（需设为「知道链接的人可查看」）")
        g_ms.addWidget(self.edt_muse_sheet_url, 0, 1, 1, 3)

        g_ms.addWidget(QLabel("工作表（分页）名:"), 1, 0)
        self.edt_muse_sheet_tab = QLineEdit()
        self.edt_muse_sheet_tab.setPlaceholderText("默认：故事视频")
        g_ms.addWidget(self.edt_muse_sheet_tab, 1, 1)

        g_ms.addWidget(QLabel("默认指定模型 (G列):"), 1, 2)
        self.edt_muse_default_model = QLineEdit()
        self.edt_muse_default_model.setPlaceholderText("可选，如：Muse 最新模型（防组员选错旧模型）")
        g_ms.addWidget(self.edt_muse_default_model, 1, 3)

        g_ms.addWidget(QLabel("云端图上传根目录:"), 2, 0)
        self.edt_muse_drive_root_url = QLineEdit()
        self.edt_muse_drive_root_url.setPlaceholderText("粘贴 Google Drive 文件夹链接或 Folder ID（AI 提交时自动按 项目/01_参考图/分镜 建夹）")
        g_ms.addWidget(self.edt_muse_drive_root_url, 2, 1, 1, 3)

        self.chk_muse_auto_poll = QCheckBox("开启定时自动刷新 Muse 表格进度（0 AI 额度直读 CSV）")
        g_ms.addWidget(self.chk_muse_auto_poll, 3, 0, 1, 2)

        poll_row = QHBoxLayout()
        poll_row.setSpacing(6)
        poll_row.addWidget(QLabel("刷新间隔:"))
        self.spn_muse_poll_min = QSpinBox()
        self.spn_muse_poll_min.setRange(1, 120)
        self.spn_muse_poll_min.setValue(5)
        self.spn_muse_poll_min.setSuffix(" 分钟")
        poll_row.addWidget(self.spn_muse_poll_min)
        btn_open_muse_tpl = QPushButton("🌐 打开模板表格")
        btn_open_muse_tpl.setToolTip("打开标准模板表格（可「文件 -> 创建副本」或复制「故事视频」分页到你自己的表格）")
        btn_copy_muse_tpl = QPushButton("📋 复制模板链接")
        btn_copy_muse_tpl.setToolTip("复制标准模板表格链接")

        def _open_muse_template():
            from PyQt6.QtCore import QUrl as _QUrl
            from PyQt6.QtGui import QDesktopServices as _QDS
            from services.muse_sheet_service import MUSE_SHEET_TEMPLATE_URL
            _QDS.openUrl(_QUrl(MUSE_SHEET_TEMPLATE_URL))

        def _copy_muse_template():
            from PyQt6.QtWidgets import QApplication as _QApp
            from services.muse_sheet_service import MUSE_SHEET_TEMPLATE_URL
            cb = _QApp.clipboard()
            if cb is not None:
                cb.setText(MUSE_SHEET_TEMPLATE_URL)
            QMessageBox.information(self, "已复制模板链接", f"已复制模板表格链接，请打开后创建你自己的副本并设为「知道链接的人可查看」：\n\n{MUSE_SHEET_TEMPLATE_URL}")

        btn_open_muse_tpl.clicked.connect(_open_muse_template)
        btn_copy_muse_tpl.clicked.connect(_copy_muse_template)
        btn_muse_prompts = QPushButton("📋 一键指令库")
        btn_muse_prompts.setToolTip("打开内置的新员工入职培训 / 日常领单 / 反馈板 / 组长巡检一键指令库（自动代入当前表格链接）")
        def _open_muse_prompts():
            from types import SimpleNamespace
            from views.muse_prompts_dialog import MusePromptsDialog
            draft_cm = SimpleNamespace(
                muse_sheet_url=self.edt_muse_sheet_url.text().strip(),
                muse_sheet_tab=self.edt_muse_sheet_tab.text().strip() or "故事视频",
                muse_drive_root_url=self.edt_muse_drive_root_url.text().strip(),
            )
            MusePromptsDialog(draft_cm, initial_key="onboarding", parent=self).exec()
        btn_muse_prompts.clicked.connect(_open_muse_prompts)
        poll_row.addWidget(btn_open_muse_tpl)
        poll_row.addWidget(btn_copy_muse_tpl)
        poll_row.addWidget(btn_muse_prompts)
        poll_row.addStretch(1)
        g_ms.addLayout(poll_row, 3, 2, 1, 2)

        # --- Mode B2：极速快派（二选一云端交片：Cloudflare R2 推荐默认 vs Google Drive） ---
        g_ms.addWidget(QLabel("极速快派分页名:"), 4, 0)
        self.edt_muse_fast_sheet_tab = QLineEdit()
        self.edt_muse_fast_sheet_tab.setPlaceholderText("默认：Muse快派（极简 10 列，首次派单自动创建）")
        g_ms.addWidget(self.edt_muse_fast_sheet_tab, 4, 1)

        obs_row = QHBoxLayout()
        obs_row.setSpacing(6)
        obs_row.addWidget(QLabel("发后观察:"))
        self.spn_muse_fast_observe_sec = QSpinBox()
        self.spn_muse_fast_observe_sec.setRange(5, 60)
        self.spn_muse_fast_observe_sec.setValue(20)
        self.spn_muse_fast_observe_sec.setSuffix(" 秒")
        obs_row.addWidget(self.spn_muse_fast_observe_sec)
        obs_row.addWidget(QLabel("超时预警:"))
        self.spn_muse_fast_timeout_min = QSpinBox()
        self.spn_muse_fast_timeout_min.setRange(10, 180)
        self.spn_muse_fast_timeout_min.setValue(30)
        self.spn_muse_fast_timeout_min.setSuffix(" 分钟")
        obs_row.addWidget(self.spn_muse_fast_timeout_min)
        obs_row.addStretch(1)
        g_ms.addLayout(obs_row, 4, 2, 1, 2)

        from PyQt6.QtWidgets import QButtonGroup as _QBG, QRadioButton as _QRB
        cloud_row = QHBoxLayout()
        cloud_row.setSpacing(12)
        cloud_row.addWidget(QLabel("云端交片通道 (二选一):"))
        self.rad_muse_cloud_r2 = _QRB("☁️ Cloudflare R2 独立中转桶（推荐 · 12h 签名 · 24h 自动清空）")
        self.rad_muse_cloud_drive = _QRB("📁 Google Drive 成品目录（需各 Muse 授权 Drive）")
        self._muse_cloud_grp = _QBG(self)
        self._muse_cloud_grp.addButton(self.rad_muse_cloud_r2)
        self._muse_cloud_grp.addButton(self.rad_muse_cloud_drive)
        cloud_row.addWidget(self.rad_muse_cloud_r2)
        cloud_row.addWidget(self.rad_muse_cloud_drive)
        cloud_row.addStretch(1)
        g_ms.addLayout(cloud_row, 5, 0, 1, 4)

        g_ms.addWidget(QLabel("R2 Worker 地址:"), 6, 0)
        self.edt_muse_r2_worker_url = QLineEdit()
        self.edt_muse_r2_worker_url.setPlaceholderText("https://flowcue-muse-relay.dedeyu.workers.dev")
        g_ms.addWidget(self.edt_muse_r2_worker_url, 6, 1, 1, 2)
        self.btn_test_muse_r2 = QPushButton("🧪 测试 R2 连通性")
        self.btn_test_muse_r2.clicked.connect(self._on_test_muse_r2_clicked)
        g_ms.addWidget(self.btn_test_muse_r2, 6, 3)

        g_ms.addWidget(QLabel("R2 签名密钥:"), 7, 0)
        key_row = QHBoxLayout()
        key_row.setSpacing(4)
        self.edt_muse_r2_signing_key = QLineEdit()
        self.edt_muse_r2_signing_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.edt_muse_r2_signing_key.setPlaceholderText("留空自动读取本地 .env 中的 FLOWCUE_MUSE_R2_SIGNING_KEY")
        key_row.addWidget(self.edt_muse_r2_signing_key, 1)
        self.btn_toggle_r2_key = QPushButton("👁")
        self.btn_toggle_r2_key.setFixedWidth(30)
        self.btn_toggle_r2_key.setCheckable(True)
        self.btn_toggle_r2_key.toggled.connect(
            lambda ch: self.edt_muse_r2_signing_key.setEchoMode(
                QLineEdit.EchoMode.Normal if ch else QLineEdit.EchoMode.Password
            )
        )
        key_row.addWidget(self.btn_toggle_r2_key)
        g_ms.addLayout(key_row, 7, 1, 1, 2)
        self.lbl_r2_key_hint = QLabel("")
        self.lbl_r2_key_hint.setStyleSheet("font-size: 11px; color: #0F766E;")
        g_ms.addWidget(self.lbl_r2_key_hint, 7, 3)

        g_ms.addWidget(QLabel("Drive 成品上传目录:"), 8, 0)
        self.edt_muse_drive_output_url = QLineEdit()
        self.edt_muse_drive_output_url.setPlaceholderText("仅选择 Google Drive 通道时必填（Muse 生成后上传此目录）")
        g_ms.addWidget(self.edt_muse_drive_output_url, 8, 1, 1, 3)

        self.chk_muse_fast_send_nudge = QCheckBox("观察窗结束后自动补发一句防偷懒催促:")
        g_ms.addWidget(self.chk_muse_fast_send_nudge, 9, 0, 1, 2)
        self.edt_muse_fast_nudge_text = QLineEdit()
        self.edt_muse_fast_nudge_text.setPlaceholderText("关闭窗口前补发给 Muse 的催促指令...")
        g_ms.addWidget(self.edt_muse_fast_nudge_text, 9, 2, 1, 2)

        self.rad_muse_cloud_r2.toggled.connect(self._sync_muse_cloud_provider_enabled)
        self.rad_muse_cloud_drive.toggled.connect(self._sync_muse_cloud_provider_enabled)
        self._r2_test_thread = None
        lay.addWidget(grp_muse)

        grp_dp = QGroupBox("2.5 Dola / PixVerse 与混剪分辨率策略")
        g_dp = QGridLayout(grp_dp)
        g_dp.setSpacing(8)
        g_dp.addWidget(QLabel("Dola 关键帧策略:"), 0, 0)
        self.cmb_dola_keyframe_policy = QComboBox()
        self.cmb_dola_keyframe_policy.addItem(
            "方案 A（账号充足 · 推荐）：全量生成 Batch 2 关键帧，Dola 仍直吃 Batch 1 资产，关键帧作兜底",
            "full_keyframes",
        )
        self.cmb_dola_keyframe_policy.addItem(
            "方案 B（账号紧张）：温和 Dola 段跳过 Batch 2 关键帧，仅高敏冲突段与结尾口播生成关键帧",
            "selective_keyframes",
        )
        g_dp.addWidget(self.cmb_dola_keyframe_policy, 0, 1, 1, 3)

        g_dp.addWidget(QLabel("Dola 冷却天数:"), 1, 0)
        self.spn_dola_cooldown_days = QSpinBox()
        self.spn_dola_cooldown_days.setRange(1, 30)
        self.spn_dola_cooldown_days.setValue(7)
        self.spn_dola_cooldown_days.setSuffix(" 天")
        g_dp.addWidget(self.spn_dola_cooldown_days, 1, 1)

        self.chk_story_mixed_res_720p = QCheckBox(
            "540P (PixVerse) 与 720P/1080P 混剪时，后期合并自动对齐 720×1280 并微锐化"
        )
        self.chk_story_mixed_res_720p.setChecked(True)
        g_dp.addWidget(self.chk_story_mixed_res_720p, 1, 2, 1, 2)
        lay.addWidget(grp_dp)

        grp_cr = QGroupBox("3. 防休眠自动巡航设置")
        g_cr = QGridLayout(grp_cr)
        g_cr.setSpacing(8)
        g_cr.addWidget(QLabel("前台停留:"), 0, 0)
        self.spn_rh_dwell = QDoubleSpinBox()
        self.spn_rh_dwell.setRange(0.5, 30.0)
        self.spn_rh_dwell.setSingleStep(0.5)
        self.spn_rh_dwell.setDecimals(1)
        self.spn_rh_dwell.setSuffix(" 秒")
        g_cr.addWidget(self.spn_rh_dwell, 0, 1)
        g_cr.addWidget(QLabel("循环间隔:"), 0, 2)
        self.spn_rh_interval = QDoubleSpinBox()
        self.spn_rh_interval.setRange(0.5, 180.0)
        self.spn_rh_interval.setSingleStep(0.5)
        self.spn_rh_interval.setDecimals(1)
        self.spn_rh_interval.setSuffix(" 分钟")
        g_cr.addWidget(self.spn_rh_interval, 0, 3)
        self.chk_rh_auto_cruise = QCheckBox("点击「🚀 开始」后自动启动定时巡航（全部分镜完成后自动停止）")
        g_cr.addWidget(self.chk_rh_auto_cruise, 1, 0, 1, 4)
        lay.addWidget(grp_cr)

        grp_ed = QGroupBox("4. AI 极速剪辑通用要求（透明水印 / 自动响度 / 色彩增强 / GPU 加速）")
        ed_h = QHBoxLayout(grp_ed)
        ed_h.setSpacing(8)
        self.lbl_edit_rules_summary = QLabel("加载中...")
        self.lbl_edit_rules_summary.setWordWrap(True)
        self.lbl_edit_rules_summary.setStyleSheet("font-size: 12px; color: #334155;")
        ed_h.addWidget(self.lbl_edit_rules_summary, 1)
        b_rules = self._mk_btn("📋 编辑剪辑通用要求...", "#0F766E", "#115E59")
        b_rules.clicked.connect(self._open_story_edit_rules)
        ed_h.addWidget(b_rules)
        lay.addWidget(grp_ed)

        lay.addStretch(1)
        scroll.setWidget(inner)
        return scroll

    # ── Tab 4: 外观与口播规则（直接内嵌完整口播规则，无需二次弹窗） ──
    def _build_appearance_tab(self) -> QWidget:
        from views.settings_dialog import SettingsDialog

        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 4)
        lay.setSpacing(6)

        top_bar = QHBoxLayout()
        top_bar.setContentsMargins(4, 2, 4, 2)
        top_bar.setSpacing(8)
        lbl_f = QLabel(
            "外观缩放、口播断句/积分表、Gladia/ElevenLabs API Key、默认模型与导入列规则已全部整合于下方，可直接修改并统一保存。"
        )
        lbl_f.setWordWrap(True)
        lbl_f.setStyleSheet(
            "background: #EFF6FF; color: #1E3A8A; border: 1px solid #BFDBFE; "
            "border-radius: 6px; padding: 6px 10px; font-size: 12px;"
        )
        top_bar.addWidget(lbl_f, 1)

        self.btn_open_tpl_presets = self._mk_btn("🎨 提示词与运镜预设...", "#7C3AED", "#6D28D9")
        self.btn_open_tpl_presets.clicked.connect(
            lambda: self.mw.open_template_config_dialog() if hasattr(self.mw, "open_template_config_dialog") else None
        )
        top_bar.addWidget(self.btn_open_tpl_presets)
        lay.addLayout(top_bar)

        self.rules_panel = SettingsDialog(self.cm, parent=w, embedded=True)
        self.cmb_theme_mode = self.rules_panel.combo_theme_mode
        self.cmb_ui_scale = self.rules_panel.combo_ui_scale
        lay.addWidget(self.rules_panel, 1)
        return w

    # ── Tab 5: AI 技能配置 ────────────────────────────────
    def _build_skills_tab(self) -> QWidget:
        from views.agy_skills_widget import AgySkillsConfigWidget
        self.skills_widget = AgySkillsConfigWidget(self)
        return self.skills_widget

    # ── Load & Populate ───────────────────────────────────
    def _refresh_edit_rules_summary(self):
        try:
            d = getattr(self.cm, "workspace_dir", None) or getattr(self.mw, "workspace_dir", None)
            rules = load_global_edit_rules(d)
            wm = "水印开" if (rules.get("watermark_enabled") and rules.get("watermark_path")) else "无水印"
            lufs = f"响度均衡 {rules.get('target_lufs', -14)} LUFS" if rules.get("auto_lufs_enabled") else "响度关"
            hw = "GPU加速开" if rules.get("prefer_nvenc", True) else "CPU编码"
            note_len = len(str(rules.get("custom_rules_text") or "").strip())
            self.lbl_edit_rules_summary.setText(
                f"当前配置：{wm} ｜ {lufs} ｜ {hw} ｜ 通用文字要求 {note_len} 字"
            )
        except Exception:
            self.lbl_edit_rules_summary.setText("点击右侧按钮配置全局 AI 剪辑通用要求与水印。")

    def _load_all_into_ui(self):
        # Tab 0: Paths
        ws = getattr(self.mw, "active_workspace", None)
        if ws and getattr(ws, "storage_manager", None):
            bp = ws.storage_manager.get_base_path()
            self.edt_ws_base_path.setText(str(bp) if bp else "")
        if self.gpt_tab and getattr(self.gpt_tab, "model", None):
            self.edt_gpt_root_dir.setText(str(self.gpt_tab.model.projects_root_dir or ""))
        if self.cm:
            self.edt_batch_dir.setText(str(getattr(self.cm, "batch_generate_dir", "") or ""))
            self.edt_batch_browser_dl_dir.setText(str(getattr(self.cm, "batch_browser_download_dir", "") or ""))
            self.edt_story_root_dir.setText(str(getattr(self.cm, "story_root_dir", "") or ""))
            self.edt_story_export_dir.setText(str(getattr(self.cm, "story_export_root_dir", "") or ""))
            self.edt_story_adopt_dir.setText(str(getattr(self.cm, "story_adopt_root_dir", "") or ""))
            self.edt_atlas_root_dir.setText(str(getattr(self.cm, "atlas_root_dir", "") or ""))
            self.edt_reels_title_cards_dir.setText(str(getattr(self.cm, "reels_title_cards_dir", "") or ""))
            self.edt_reels_phone_cards_dir.setText(str(getattr(self.cm, "reels_phone_cards_dir", "") or ""))
            self.edt_duet_viral_dir.setText(str(getattr(self.cm, "duet_viral_library_dir", "") or ""))
            self.edt_duet_workspace_dir.setText(str(getattr(self.cm, "duet_workspace_dir", "") or ""))
            self.txt_gdrive_cookies.setText(str(getattr(self.cm, "gdrive_cookies_file", "") or ""))
            self.chk_browser_dock_enabled.setChecked(bool(getattr(self.cm, "browser_dock_enabled", True)))
            from services.browser_dock_manager import BrowserDockSlotManager
            dm_val = BrowserDockSlotManager.normalize_mode(getattr(self.cm, "browser_dock_mode", "right_4"))
            dm_idx = self.cmb_browser_dock_mode.findData(dm_val)
            self.cmb_browser_dock_mode.setCurrentIndex(dm_idx if dm_idx >= 0 else 0)
            self.spn_browser_dock_zoom.setValue(
                max(30, min(100, int(getattr(self.cm, "browser_dock_zoom_pct", 50) or 50)))
            )

        # Tab 1: AI Engine
        if self.agy_runner:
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
            if hasattr(self, "skills_widget") and self.skills_widget is not None:
                self.skills_widget.load_from_config(cfg)

        # Tab 2: 全自动生图参数 (GPT + Flow)
        self._refresh_gpt_import_cols_label()
        if self.gpt_tab and getattr(self.gpt_tab, "model", None):
            s = dict(self.gpt_tab.model.settings or {})
            is_fb_mode = str(s.get("gpt_quota_mode") or "feedback").strip().lower() != "fixed"
            self.chk_gpt_feedback_quota.setChecked(is_fb_mode)
            self.spn_gpt_max_per_acc.setEnabled(not is_fb_mode)
            self.spn_gpt_max_per_acc.setValue(max(1, min(20, int(s.get("max_tasks_per_account", 3) or 3))))
            self.spn_gpt_batch_conc.setValue(max(1, min(20, int(s.get("batch_concurrency", 3) or 3))))
            self.spn_gpt_consec_fails.setValue(max(1, min(20, int(s.get("max_consecutive_fails", 3) or 3))))
            self.spn_gpt_pro_fails.setValue(max(1, min(30, int(s.get("pro_max_consecutive_fails", 5) or 5))))
            self.spn_gpt_retry_rounds.setValue(max(0, min(5, int(s.get("auto_retry_rounds", 1) if s.get("auto_retry_rounds") is not None else 1))))
            self.spn_gpt_timeout.setValue(max(60, min(1800, int(s.get("task_timeout_sec", 300) or 300))))
            self.spn_gpt_upload_timeout.setValue(max(30, min(900, int(s.get("upload_timeout_sec", 180) or 180))))
            self.spn_gpt_image_load_grace.setValue(max(10, min(300, int(s.get("image_load_grace_sec", 45) or 45))))
            self.chk_gpt_collage.setChecked(bool(s.get("auto_collage_over_3", True)))
            self.chk_gpt_nudge.setChecked(bool(s.get("auto_nudge", True)))
            self.chk_gpt_web_search.setChecked(bool(s.get("web_search", False)))
            fi_idx = self.cmb_flow_img_model.findData(str(s.get("flow_image_model") or "nano_banana_3"))
            self.cmb_flow_img_model.setCurrentIndex(fi_idx if fi_idx >= 0 else 0)
            self._set_combo_text(self.cmb_flow_img_res, str(s.get("flow_image_resolution") or "2K"))
            self._set_combo_text(self.cmb_flow_img_thinking, str(s.get("flow_image_thinking") or "中"))

            paid_set = {str(g).strip() for g in (s.get("paid_gpt_groups") or []) if str(g).strip()}
            groups, counts, _chk, _tot = self.gpt_tab._gpt_browser_group_stats()
            while self.pro_groups_grid.count():
                it = self.pro_groups_grid.takeAt(0)
                if it.widget():
                    it.widget().deleteLater()
            self._pro_group_checks.clear()
            if groups:
                for idx, g in enumerate(groups):
                    cb = QCheckBox(f"📁 {g} ({counts.get(g, 0)} 个)")
                    cb.setChecked(g in paid_set)
                    self._pro_group_checks[g] = cb
                    self.pro_groups_grid.addWidget(cb, idx // 3, idx % 3)
            else:
                lbl_no = QLabel("（浏览器管理中暂未创建分组，创建分组后可在此勾选付费 Pro 无限分组）")
                lbl_no.setStyleSheet("color: #64748B; font-size: 11px;")
                self.pro_groups_grid.addWidget(lbl_no, 0, 0)

        # Tab 3: Story settings
        if self.cm:
            self._set_combo_text(self.cmb_rh_model, getattr(self.cm, "rh_model", DEFAULT_RH_MODEL))
            self._set_combo_text(self.cmb_rh_mode, getattr(self.cm, "rh_mode", DEFAULT_RH_MODE))
            self._set_combo_text(self.cmb_rh_ratio, getattr(self.cm, "rh_aspect_ratio", DEFAULT_RH_RATIO))
            self._set_combo_text(self.cmb_rh_res, getattr(self.cm, "rh_resolution", DEFAULT_RH_RESOLUTION))
            self._set_combo_text(self.cmb_flow_model, getattr(self.cm, "story_flow_model", DEFAULT_FLOW_STORY_MODEL))
            self._set_combo_text(self.cmb_flow_ratio, getattr(self.cm, "story_flow_aspect_ratio", DEFAULT_FLOW_STORY_RATIO))
            self._set_combo_text(self.cmb_flow_res, getattr(self.cm, "story_flow_resolution", DEFAULT_FLOW_STORY_RESOLUTION))
            self.spn_flow_max_pts.setValue(max(0, min(10000, int(getattr(self.cm, "story_flow_max_points", 0) or 0))))
            self.spn_rh_dwell.setValue(float(getattr(self.cm, "rh_cruise_dwell", 1.5) or 1.5))
            self.spn_rh_interval.setValue(float(getattr(self.cm, "rh_cruise_interval", 5.0) or 5.0))
            self.chk_rh_auto_cruise.setChecked(bool(getattr(self.cm, "rh_auto_cruise", True)))
            dola_policy = str(getattr(self.cm, "dola_keyframe_policy", "full_keyframes") or "full_keyframes")
            idx_pol = self.cmb_dola_keyframe_policy.findData(dola_policy)
            self.cmb_dola_keyframe_policy.setCurrentIndex(idx_pol if idx_pol >= 0 else 0)
            self.spn_dola_cooldown_days.setValue(
                max(1, min(30, int(getattr(self.cm, "dola_cooldown_days", 7) or 7)))
            )
            self.chk_story_mixed_res_720p.setChecked(bool(getattr(self.cm, "story_mixed_res_720p", True)))
            self.edt_muse_sheet_url.setText(str(getattr(self.cm, "muse_sheet_url", "") or ""))
            self.edt_muse_sheet_tab.setText(str(getattr(self.cm, "muse_sheet_tab", "故事视频") or "故事视频"))
            self.edt_muse_drive_root_url.setText(str(getattr(self.cm, "muse_drive_root_url", "") or ""))
            self.edt_muse_default_model.setText(str(getattr(self.cm, "muse_default_model", "") or ""))
            self.chk_muse_auto_poll.setChecked(bool(getattr(self.cm, "muse_sheet_auto_poll", False)))
            self.spn_muse_poll_min.setValue(max(1, min(120, int(getattr(self.cm, "muse_sheet_poll_minutes", 5) or 5))))
            self.edt_muse_fast_sheet_tab.setText(str(getattr(self.cm, "muse_fast_sheet_tab", "Muse快派") or "Muse快派"))
            cloud_p = str(getattr(self.cm, "muse_cloud_provider", "cloudflare_r2") or "cloudflare_r2").strip().lower()
            if cloud_p == "google_drive":
                self.rad_muse_cloud_drive.setChecked(True)
            else:
                self.rad_muse_cloud_r2.setChecked(True)
            self.edt_muse_r2_worker_url.setText(
                str(getattr(self.cm, "muse_r2_worker_url", "https://flowcue-muse-relay.dedeyu.workers.dev") or "")
            )
            self.edt_muse_r2_signing_key.setText(str(getattr(self.cm, "muse_r2_signing_key", "") or ""))
            self.edt_muse_drive_output_url.setText(str(getattr(self.cm, "muse_drive_output_url", "") or ""))
            self.spn_muse_fast_observe_sec.setValue(max(5, min(60, int(getattr(self.cm, "muse_fast_observe_sec", 20) or 20))))
            self.spn_muse_fast_timeout_min.setValue(max(10, min(180, int(getattr(self.cm, "muse_fast_timeout_min", 30) or 30))))
            self.chk_muse_fast_send_nudge.setChecked(bool(getattr(self.cm, "muse_fast_send_nudge", True)))
            self.edt_muse_fast_nudge_text.setText(str(getattr(self.cm, "muse_fast_nudge_text", "") or ""))
            self._sync_muse_cloud_provider_enabled()
            self._refresh_r2_key_hint()
        if self.story_tab and hasattr(self.story_tab, "spin_rh_per_browser"):
            self.spn_rh_per_browser.setValue(int(self.story_tab.spin_rh_per_browser.value() or 1))
        self._refresh_edit_rules_summary()

        # Tab 4: Appearance & Embedded Speech Rules
        if self.cm:
            self._orig_theme_mode = str(getattr(self.cm, "theme_mode", "light") or "light")
            self._orig_ui_scale = round(float(getattr(self.cm, "ui_scale", 1.0) or 1.0), 2)
            if self.rules_panel is not None:
                self.rules_panel.load_data()

    def _sync_muse_cloud_provider_enabled(self):
        is_r2 = bool(self.rad_muse_cloud_r2.isChecked())
        self.edt_muse_r2_worker_url.setEnabled(is_r2)
        self.edt_muse_r2_signing_key.setEnabled(is_r2)
        self.btn_toggle_r2_key.setEnabled(is_r2)
        self.btn_test_muse_r2.setEnabled(is_r2)
        self.edt_muse_drive_output_url.setEnabled(not is_r2)

    def _refresh_r2_key_hint(self):
        typed = self.edt_muse_r2_signing_key.text().strip()
        if typed:
            self.lbl_r2_key_hint.setText("✅ 已填写密钥")
            self.lbl_r2_key_hint.setStyleSheet("font-size: 11px; color: #0F766E;")
            return
        eff = ""
        if self.cm and hasattr(self.cm, "get_effective_muse_r2_signing_key"):
            eff = self.cm.get_effective_muse_r2_signing_key()
        if eff:
            self.lbl_r2_key_hint.setText("🔐 已从 .env 读取")
            self.lbl_r2_key_hint.setStyleSheet("font-size: 11px; color: #059669;")
        else:
            self.lbl_r2_key_hint.setText("⚠️ 未配置密钥")
            self.lbl_r2_key_hint.setStyleSheet("font-size: 11px; color: #B45309;")

    def _on_test_muse_r2_clicked(self):
        if self._r2_test_thread is not None and self._r2_test_thread.isRunning():
            return
        worker_url = self.edt_muse_r2_worker_url.text().strip()
        key = self.edt_muse_r2_signing_key.text().strip()
        if not key and self.cm and hasattr(self.cm, "get_effective_muse_r2_signing_key"):
            key = self.cm.get_effective_muse_r2_signing_key()
        proxy = str(getattr(self.cm, "proxy_url", "") or "").strip() if self.cm else ""
        self.btn_test_muse_r2.setEnabled(False)
        self.btn_test_muse_r2.setText("⏳ 检测中...")
        from views.muse_sheet_workers import MuseR2TestThread
        th = MuseR2TestThread(worker_url, key, proxy=proxy, parent=self)
        th.finished_signal.connect(self._on_test_muse_r2_done)
        self._r2_test_thread = th
        th.start()

    def _on_test_muse_r2_done(self, res: dict):
        self._r2_test_thread = None
        self.btn_test_muse_r2.setEnabled(self.rad_muse_cloud_r2.isChecked())
        self.btn_test_muse_r2.setText("🧪 测试 R2 连通性")
        if res.get("ok"):
            QMessageBox.information(self, "R2 连通性测试成功", str(res.get("detail") or "Cloudflare R2 中转 Worker 连接正常且签名有效！"))
        else:
            QMessageBox.warning(self, "R2 连通性测试未通过", str(res.get("error") or "未知错误"))

    @staticmethod
    def _set_combo_text(combo: QComboBox, val: str):
        s = str(val or "").strip()
        if not s:
            return
        idx = combo.findText(s)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    # ── AI Tab Actions ────────────────────────────────────
    def _collect_agy_cfg(self) -> dict:
        idx = self.cmb_model.currentIndex()
        data_val = self.cmb_model.itemData(idx) if idx >= 0 else None
        raw_txt = self.cmb_model.currentText().strip()
        if raw_txt.startswith("（跟随") or raw_txt == "":
            model_id = ""
        elif data_val and raw_txt == self.cmb_model.itemText(idx):
            model_id = str(data_val).strip()
        else:
            model_id = raw_txt.split("(", 1)[0].strip() if " (" in raw_txt else raw_txt
        out = {
            "agy_cli_path": self.txt_agy_path.text().strip(),
            "model": model_id,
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
        p, _ = QFileDialog.getOpenFileName(self, "选择 Antigravity CLI (agy.exe)", "", "可执行文件 (*.exe *.cmd *);;所有文件 (*)")
        if p:
            self.txt_agy_path.setText(p)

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
            if self.agy_runner:
                try:
                    self.agy_runner.update_config(self._collect_agy_cfg())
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
        p, _ = QFileDialog.getOpenFileName(self, "选择 Netscape 格式 cookies.txt", "", "文本文件 (*.txt);;所有文件 (*)")
        if p:
            self.txt_cookies.setText(p)

    def _browse_gdrive_cookies(self):
        cur = self.txt_gdrive_cookies.text().strip()
        start = os.path.dirname(cur) if (cur and os.path.isdir(os.path.dirname(cur))) else ""
        p, _ = QFileDialog.getOpenFileName(
            self,
            "选择 Google Drive Netscape 格式 cookies.txt",
            start,
            "Cookies 文本文件 (*.txt);;所有文件 (*)",
        )
        if p:
            self.txt_gdrive_cookies.setText(os.path.normpath(p))

    def _populate_models_combo(self, models: list[dict]):
        from models.agy_config import is_banned_low_tier_model
        self._cached_models = [
            m for m in list(models or [])
            if not is_banned_low_tier_model(str((m or {}).get("id") or ""))
        ]
        cur_m = self._collect_agy_cfg().get("model", "")
        self.cmb_model.blockSignals(True)
        self.cmb_model.clear()
        self.cmb_model.addItem("（跟随 agy 默认模型）", "")
        matched = 0
        for m in self._cached_models:
            mid = str(m.get("id") or "").strip()
            lbl = str(m.get("label") or mid).strip()
            if not mid:
                continue
            self.cmb_model.addItem(f"{lbl}  [{mid}]" if lbl != mid else mid, mid)
            if cur_m and mid == cur_m:
                matched = self.cmb_model.count() - 1
        if cur_m and matched == 0:
            self.cmb_model.addItem(cur_m, cur_m)
            matched = self.cmb_model.count() - 1
        self.cmb_model.setCurrentIndex(matched)
        self.cmb_model.blockSignals(False)

    def _run_probe(self):
        if self._probe_thread and self._probe_thread.isRunning():
            return
        self.btn_probe.setEnabled(False)
        self.lbl_probe_status.setText("⏳ 正在体检 Antigravity CLI、MCP 与模型列表...")
        self._probe_thread = _AgyProbeThread(self._collect_agy_cfg(), self)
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
            mcp_txt = "✅ MCP已启用" if res.get("flowcue_mcp_enabled") else "⚠️ MCP未启用（请点一键接入）"
            self.lbl_probe_status.setText(f"✅ agy v{res.get('version')} 正常 ｜ {mcp_txt} ｜ 可用模型 {len(models)} 个")
        else:
            self.lbl_probe_status.setText(f"❌ 体检未通过：{res.get('error') or '未知错误'}")

    def _refresh_models(self):
        if self._models_thread and self._models_thread.isRunning():
            return
        self.btn_refresh_models.setEnabled(False)
        self._models_thread = _AgyModelsThread(self._collect_agy_cfg(), self)
        self._models_thread.done_signal.connect(self._on_models_loaded)
        self._models_thread.start()

    def _on_models_loaded(self, ok: bool, models: list, err: str):
        self.btn_refresh_models.setEnabled(True)
        if ok and models:
            self._populate_models_combo(models)
            self.lbl_probe_status.setText(f"✅ 已刷新 {len(models)} 个可用 Antigravity 模型")
        else:
            QMessageBox.warning(self, "刷新模型失败", err or "未能获取模型列表")

    def _register_mcp(self):
        if not self.agy_runner:
            return
        ok, msg = register_flowcue_mcp_in_agy(self.txt_agy_path.text().strip(), self.agy_runner.data_dir)
        if ok:
            self.lbl_probe_status.setText(f"✅ {msg}")
        else:
            QMessageBox.warning(self, "接入 FlowCue MCP 失败", msg)

    def _open_story_edit_rules(self):
        if self.story_tab and hasattr(self.story_tab, "open_edit_rules_dialog"):
            self.story_tab.open_edit_rules_dialog()
            self._refresh_edit_rules_summary()

    def reject(self):
        try:
            from services.theme_manager import ThemeManager
            orig_mode = getattr(self, "_orig_theme_mode", "light") or "light"
            if ThemeManager.get_mode() != orig_mode:
                ThemeManager.apply_theme(orig_mode)
        except Exception:
            pass
        super().reject()

    def _refresh_gpt_import_cols_label(self):
        if not hasattr(self, "lbl_gpt_import_cols"):
            return
        from views.gpt_four_col_import_dialog import format_gpt_import_columns_summary
        cols = getattr(self.cm, "gpt_import_columns", None) if self.cm else None
        self.lbl_gpt_import_cols.setText(f"当前规则（共 {len(cols or ConfigManager.DEFAULT_GPT_IMPORT_COLUMNS)} 列）：{format_gpt_import_columns_summary(cols)}")

    def _open_gpt_import_cols_dialog(self):
        from views.gpt_four_col_import_dialog import GptImportColumnsConfigDialog
        dlg = GptImportColumnsConfigDialog(config_manager=self.cm, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._refresh_gpt_import_cols_label()

    # ── Save All ──────────────────────────────────────────
    def save_all_settings(self):
        # 0) Validate & apply embedded Speech/Points/API/Import-Columns rules first so invalid rules abort cleanly
        if self.cm and self.rules_panel is not None:
            if not self.rules_panel.apply_to_config(save_disk=False, show_message=False):
                self.tabs.setCurrentIndex(self.TAB_APPEARANCE)
                return

        # 1) Save Paths
        ws = getattr(self.mw, "active_workspace", None)
        new_ws_bp = self.edt_ws_base_path.text().strip()
        if ws and new_ws_bp and os.path.isdir(new_ws_bp):
            old_bp = str(ws.storage_manager.get_base_path() or "")
            if os.path.normcase(os.path.abspath(new_ws_bp)) != os.path.normcase(os.path.abspath(old_bp)) if old_bp else True:
                conflict_ws = (
                    self.mw._is_path_used_by_other_workspace(new_ws_bp, exclude_ws=ws)
                    if hasattr(self.mw, "_is_path_used_by_other_workspace")
                    else None
                )
                if conflict_ws is not None:
                    self.tabs.setCurrentIndex(self.TAB_PATHS)
                    QMessageBox.warning(
                        self,
                        "路径冲突提醒",
                        f"路径：{new_ws_bp}\n已被工作区【{conflict_ws.workspace_name}】占用！\n\n"
                        "为确保不同「项目管理」页面的任务序号、下载与视频归位互不重复干扰，请为每个工作区选择不同的独立文件夹。",
                    )
                    return
                ws.storage_manager.set_base_path(new_ws_bp)
                if old_bp and hasattr(ws, "detail_widget") and hasattr(ws.detail_widget, "reset_to_no_selection"):
                    ws.detail_widget.reset_to_no_selection()
                if hasattr(self.mw, "_persist_workspaces_to_config"):
                    self.mw._persist_workspaces_to_config()
                if hasattr(self.mw, "_sync_top_bar_workspace_ui"):
                    self.mw._sync_top_bar_workspace_ui()
                ws.reload_projects_list()

        new_gpt_root = self.edt_gpt_root_dir.text().strip()
        if self.gpt_tab and getattr(self.gpt_tab, "model", None) and new_gpt_root:
            old_gpt_root = str(self.gpt_tab.model.projects_root_dir or "").strip()
            if os.path.normcase(new_gpt_root) != os.path.normcase(old_gpt_root):
                try:
                    self.gpt_tab.model.set_projects_root_dir(new_gpt_root)
                    self.gpt_tab._current_project_name = ""
                    self.gpt_tab._checked_projects.clear()
                    self.gpt_tab.model.sync_disk_slots()
                except Exception:
                    pass

        story_root_changed = False
        atlas_root_changed = False
        batch_dir_changed = False
        if self.cm:
            new_batch_dir = self.edt_batch_dir.text().strip()
            old_batch_dir = str(getattr(self.cm, "batch_generate_dir", "") or "").strip()
            if new_batch_dir != old_batch_dir:
                self.cm.batch_generate_dir = new_batch_dir
                batch_dir_changed = True
            new_batch_dl_dir = self.edt_batch_browser_dl_dir.text().strip()
            old_batch_dl_dir = str(getattr(self.cm, "batch_browser_download_dir", "") or "").strip()
            if new_batch_dl_dir != old_batch_dl_dir:
                self.cm.batch_browser_download_dir = new_batch_dl_dir
                batch_dir_changed = True
            new_story_root = self.edt_story_root_dir.text().strip()
            old_story_root = str(getattr(self.cm, "story_root_dir", "") or "").strip()
            if new_story_root != old_story_root:
                self.cm.story_root_dir = new_story_root
                story_root_changed = True
            self.cm.story_export_root_dir = self.edt_story_export_dir.text().strip()
            self.cm.story_adopt_root_dir = self.edt_story_adopt_dir.text().strip()
            new_atlas_root = self.edt_atlas_root_dir.text().strip()
            old_atlas_root = str(getattr(self.cm, "atlas_root_dir", "") or "").strip()
            if new_atlas_root != old_atlas_root:
                self.cm.atlas_root_dir = new_atlas_root
                atlas_root_changed = True
            self.cm.reels_title_cards_dir = self.edt_reels_title_cards_dir.text().strip()
            self.cm.reels_phone_cards_dir = self.edt_reels_phone_cards_dir.text().strip()
            new_duet_viral = self.edt_duet_viral_dir.text().strip()
            new_duet_ws = self.edt_duet_workspace_dir.text().strip()
            duet_dir_changed = (
                new_duet_viral != str(getattr(self.cm, "duet_viral_library_dir", "") or "").strip()
                or new_duet_ws != str(getattr(self.cm, "duet_workspace_dir", "") or "").strip()
            )
            self.cm.duet_viral_library_dir = new_duet_viral
            self.cm.duet_workspace_dir = new_duet_ws
            self.cm.gdrive_cookies_file = self.txt_gdrive_cookies.text().strip()
            old_dock_sig = (
                bool(getattr(self.cm, "browser_dock_enabled", True)),
                str(getattr(self.cm, "browser_dock_mode", "right_4") or "right_4"),
                int(getattr(self.cm, "browser_dock_zoom_pct", 50) or 50),
            )
            new_dock_enabled = bool(self.chk_browser_dock_enabled.isChecked())
            new_dock_mode = str(self.cmb_browser_dock_mode.currentData() or "right_4")
            new_dock_zoom = max(30, min(100, int(self.spn_browser_dock_zoom.value() or 50)))
            self.cm.browser_dock_enabled = new_dock_enabled
            self.cm.browser_dock_mode = new_dock_mode
            self.cm.browser_dock_zoom_pct = new_dock_zoom
            dock_settings_changed = (new_dock_enabled, new_dock_mode, new_dock_zoom) != old_dock_sig

        # 2) Save AI Engine Config
        if self.agy_runner:
            self.agy_runner.update_config(self._collect_agy_cfg())
            if hasattr(self.mw, "_refresh_global_ai_queue_bar"):
                self.mw._refresh_global_ai_queue_bar()

        # 3) Save 全自动生图 Settings (GPT + Flow)
        if self.gpt_tab and getattr(self.gpt_tab, "model", None):
            paid_grps = [g for g, cb in self._pro_group_checks.items() if cb.isChecked()]
            self.gpt_tab.model.update_settings(
                gpt_quota_mode="feedback" if self.chk_gpt_feedback_quota.isChecked() else "fixed",
                max_tasks_per_account=self.spn_gpt_max_per_acc.value(),
                batch_concurrency=self.spn_gpt_batch_conc.value(),
                max_consecutive_fails=self.spn_gpt_consec_fails.value(),
                pro_max_consecutive_fails=self.spn_gpt_pro_fails.value(),
                auto_retry_rounds=self.spn_gpt_retry_rounds.value(),
                task_timeout_sec=self.spn_gpt_timeout.value(),
                upload_timeout_sec=self.spn_gpt_upload_timeout.value(),
                image_load_grace_sec=self.spn_gpt_image_load_grace.value(),
                auto_collage_over_3=self.chk_gpt_collage.isChecked(),
                auto_nudge=self.chk_gpt_nudge.isChecked(),
                web_search=self.chk_gpt_web_search.isChecked(),
                paid_gpt_groups=paid_grps,
                flow_image_model=str(self.cmb_flow_img_model.currentData() or "nano_banana_3"),
                flow_image_resolution=self.cmb_flow_img_res.currentText() or "2K",
                flow_image_thinking=self.cmb_flow_img_thinking.currentText() or "中",
            )
            self.gpt_tab._load_settings_to_ui()
            self.gpt_tab.refresh_all()
            self.gpt_tab._refresh_online_badge()

        # 4) Save Story Settings
        if self.cm:
            self.cm.rh_model = self.cmb_rh_model.currentText()
            self.cm.rh_mode = self.cmb_rh_mode.currentText()
            self.cm.rh_aspect_ratio = self.cmb_rh_ratio.currentText()
            self.cm.rh_resolution = self.cmb_rh_res.currentText()
            self.cm.story_flow_model = self.cmb_flow_model.currentText()
            self.cm.story_flow_aspect_ratio = self.cmb_flow_ratio.currentText()
            self.cm.story_flow_resolution = self.cmb_flow_res.currentText()
            self.cm.story_flow_max_points = self.spn_flow_max_pts.value()
            self.cm.rh_cruise_dwell = float(self.spn_rh_dwell.value())
            self.cm.rh_cruise_interval = float(self.spn_rh_interval.value())
            self.cm.rh_auto_cruise = bool(self.chk_rh_auto_cruise.isChecked())
            self.cm.dola_keyframe_policy = str(
                self.cmb_dola_keyframe_policy.currentData() or "full_keyframes"
            )
            self.cm.dola_cooldown_days = int(self.spn_dola_cooldown_days.value())
            self.cm.story_mixed_res_720p = bool(self.chk_story_mixed_res_720p.isChecked())
            self.cm.muse_sheet_url = self.edt_muse_sheet_url.text().strip()
            self.cm.muse_sheet_tab = self.edt_muse_sheet_tab.text().strip() or "故事视频"
            self.cm.muse_drive_root_url = self.edt_muse_drive_root_url.text().strip()
            self.cm.muse_default_model = self.edt_muse_default_model.text().strip()
            self.cm.muse_sheet_auto_poll = bool(self.chk_muse_auto_poll.isChecked())
            self.cm.muse_sheet_poll_minutes = int(self.spn_muse_poll_min.value())
            self.cm.muse_fast_sheet_tab = self.edt_muse_fast_sheet_tab.text().strip() or "Muse快派"
            self.cm.muse_cloud_provider = "google_drive" if self.rad_muse_cloud_drive.isChecked() else "cloudflare_r2"
            self.cm.muse_r2_worker_url = self.edt_muse_r2_worker_url.text().strip() or "https://flowcue-muse-relay.dedeyu.workers.dev"
            self.cm.muse_r2_signing_key = self.edt_muse_r2_signing_key.text().strip()
            self.cm.muse_drive_output_url = self.edt_muse_drive_output_url.text().strip()
            self.cm.muse_fast_observe_sec = int(self.spn_muse_fast_observe_sec.value())
            self.cm.muse_fast_timeout_min = int(self.spn_muse_fast_timeout_min.value())
            self.cm.muse_fast_send_nudge = bool(self.chk_muse_fast_send_nudge.isChecked())
            if self.edt_muse_fast_nudge_text.text().strip():
                self.cm.muse_fast_nudge_text = self.edt_muse_fast_nudge_text.text().strip()

            # 5) Appearance, scale & embedded speech rules persistence
            new_theme = str(self.cmb_theme_mode.currentData() or "light")
            self.cm.theme_mode = new_theme
            new_scale = round(float(self.cmb_ui_scale.currentData() or 1.0), 2)
            self.ui_scale_changed = abs(new_scale - self._orig_ui_scale) >= 0.01
            self.cm.ui_scale = new_scale
            self.cm.save()

            from services.browser_dock_manager import get_browser_dock_manager

            dock_mgr = get_browser_dock_manager()
            dock_mgr.sync_from_config(self.cm)
            if hasattr(self.mw, "_refresh_dock_header_pill"):
                self.mw._refresh_dock_header_pill()
            if dock_settings_changed and dock_mgr.enabled:
                ps = getattr(self.mw, "plugin_server", None)
                if ps is not None:
                    try:
                        ps.tile_all_online_clients(raise_no_activate=True)
                    except Exception:
                        pass

            if hasattr(self.mw, "apply_theme_mode"):
                self.mw.apply_theme_mode(new_theme, save_config=False)

            # Sync updated speech/points/API rules immediately into all Project Workspaces & Hosted Mode
            for ws_page in (getattr(self.mw, "workspace_pages", None) or []):
                dw = getattr(ws_page, "detail_widget", None)
                if dw is not None:
                    try:
                        dw.set_config_manager(self.cm)
                        if getattr(dw, "project_model", None):
                            dw.populate_segments_table()
                    except Exception:
                        pass
            if hasattr(self.mw, "_get_loaded_tab"):
                try:
                    hm_tab = self.mw._get_loaded_tab("hosted_mode")
                    if hm_tab is not None and hasattr(hm_tab, "sync_from_config_manager"):
                        hm_tab.sync_from_config_manager()
                except Exception:
                    pass

        if self.story_tab:
            if hasattr(self.story_tab, "spin_rh_per_browser"):
                self.story_tab.spin_rh_per_browser.setValue(self.spn_rh_per_browser.value())
            if hasattr(self.story_tab, "_load_config_into_ui"):
                self.story_tab._load_config_into_ui()
            if hasattr(self.story_tab, "_sync_muse_sheet_poll_timer"):
                self.story_tab._sync_muse_sheet_poll_timer()
            if hasattr(self.story_tab, "_apply_muse_exec_mode_ui"):
                self.story_tab._apply_muse_exec_mode_ui()
            if story_root_changed and self.story_tab.get_story_root_dir():
                self.story_tab.reload_story_projects()

        atlas_tab = getattr(self.mw, "creative_atlas_tab", None)
        if atlas_tab is not None and (atlas_root_changed or hasattr(atlas_tab, "reload_atlas")):
            try:
                atlas_tab.reload_atlas()
            except Exception:
                pass

        batch_tab = getattr(self.mw, "batch_generate_tab", None)
        if batch_tab is not None:
            try:
                if hasattr(batch_tab, "refresh_resolution_control"):
                    batch_tab.refresh_resolution_control()
                if (batch_dir_changed or getattr(batch_tab, "current_project", None)) and hasattr(batch_tab, "render_table"):
                    batch_tab.render_table()
            except Exception:
                pass

        if hasattr(self.mw, "_get_loaded_tab"):
            duet_tab = self.mw._get_loaded_tab("duet_video")
            if duet_tab is not None and hasattr(duet_tab, "reload_from_config"):
                try:
                    duet_tab.reload_from_config()
                except Exception:
                    pass

        self.accept()
