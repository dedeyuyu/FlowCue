# -*- coding: utf-8 -*-
"""
views/duet_video_tab.py — FlowCue「🎬 制作合成（合拍）」一体化工作台。

三大环节清晰分区：
  1. 📚 原视频库（爆帖素材）：文件夹增量扫描 / 本地导入防重 / 云端链接三级防重（先截 1s 帧 ≥95% 跳过下载）/ 前 20 秒语音识别与标题提取；
  2. 🧑 人物反应生成（按天）：按日独立夹子 / 一键引入历史日期 / 云盘第一层抓图 & 拖拽选图 / 单条与统一设置模型(Omni 1.2 / Veo 3.1 / Ultra 0分)与 720p / 反应预设与 AI 写词 / 手动浏览器与 Flow 分组全局托管生成（直落 `合拍/YYYY-MM-DD/`）；
  3. 🧩 合拍编排与导出：表格粘贴「标题 + 电话」清单 / AI 智能配对+图鉴设计卡片 / 本地一键均衡分配 / 48 套合拍模板（支持新建自定义模板）/ 实时分屏+卡片预览与微调 / 多路并发 GPU 硬件加速批量导出。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QSize, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QDragEnterEvent, QDropEvent, QGuiApplication, QIcon, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from models.config_manager import ConfigManager
from models.duet_merge_model import DuetMergeProjectModel, parse_pasted_title_phone_rows
from models.duet_person_model import (
    DUET_SUPPORTED_FLOW_MODELS,
    DuetPersonModel,
    clamp_duration_for_model,
    today_date_str,
)
from models.duet_viral_library import DuetViralLibraryModel
from services.agy_stage_prompts import STAGE_DUET_PERSON_PROMPTS, STAGE_DUET_PLAN_AND_CARDS
from services.duet_card_renderer import list_card_preset_names
from services.duet_engine import (
    ASPECT_RESOLUTIONS,
    ENCODERS,
    LOOP_MODES,
    SHORT_PHONE_RULES,
    find_template_by_name,
    load_all_templates,
    make_cell,
    make_diag_cells,
    make_row_grid_cells,
    save_user_template,
    template_from_cells,
    template_person_slot_count,
)
from services.duet_merge_service import (
    export_merge_project_batch,
    render_merge_task_preview_qimage,
)
from services.duet_person_service import (
    build_flow_payload_tasks,
    collect_local_images_from_paths,
    import_person_images_from_cloud_urls,
    split_flow_tasks_into_batches,
)
from services.duet_qpainter_render import template_icon
from services.duet_viral_service import (
    import_local_videos_to_library,
    ingest_cloud_urls_to_library,
    transcribe_viral_opening_batch,
)
from services.theme_tokens import apply_widget_role


# ── 通用后台 Worker 线程 ───────────────────────────────────────────────────────

class _DuetBgWorker(QThread):
    progress = pyqtSignal(int, int, str)
    finished_ok = pyqtSignal(object)
    finished_err = pyqtSignal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def is_cancelled(self) -> bool:
        return self._cancelled

    def run(self):
        try:
            res = self._fn(
                lambda cur, tot, msg: self.progress.emit(int(cur), int(tot), str(msg)),
                self.is_cancelled,
            )
            self.finished_ok.emit(res)
        except Exception as exc:
            self.finished_err.emit(str(exc))


# ── 支持拖拽图片/文件夹的表格 ──────────────────────────────────────────────────

class _DropImageTableWidget(QTableWidget):
    paths_dropped = pyqtSignal(list)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent):
        if event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if paths:
                self.paths_dropped.emit(paths)
                event.acceptProposedAction()
                return
        super().dropEvent(event)


# ── 辅助弹窗：反应词预设管理 / 历史日期引入 / 新建合拍模板 / 批量粘贴 ──────────────

class _ReactionPresetManagerDialog(QDialog):
    def __init__(self, person_model: DuetPersonModel, parent=None):
        super().__init__(parent)
        self.model = person_model
        self.setWindowTitle("⚙️ 人物反应提示词预设管理")
        self.resize(740, 500)
        self._init_ui()
        self._reload()

    def _init_ui(self):
        root = QHBoxLayout(self)
        left = QVBoxLayout()
        self.lst = QListWidget()
        self.lst.currentRowChanged.connect(self._on_selected)
        left.addWidget(self.lst, 1)
        row_btn = QHBoxLayout()
        b_new = QPushButton("➕ 新增预设")
        b_new.clicked.connect(self._on_new)
        b_del = QPushButton("🗑️ 删除")
        b_del.clicked.connect(self._on_delete)
        row_btn.addWidget(b_new)
        row_btn.addWidget(b_del)
        left.addLayout(row_btn)
        root.addLayout(left, 2)

        right = QVBoxLayout()
        form = QFormLayout()
        self.edt_name = QLineEdit()
        self.edt_cat = QLineEdit()
        self.edt_desc = QLineEdit()
        self.txt_prompt = QPlainTextEdit()
        self.txt_prompt.setPlaceholderText("填写人物反应描述词（建议明确静默观看、不开口说话、保持五官服饰与环境一致）...")
        form.addRow("预设名称：", self.edt_name)
        form.addRow("情绪分类：", self.edt_cat)
        form.addRow("适用说明：", self.edt_desc)
        form.addRow("提示词内容：", self.txt_prompt)
        right.addLayout(form, 1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        b_save = QPushButton("💾 保存当前预设")
        b_save.clicked.connect(self._on_save)
        b_close = QPushButton("关闭")
        b_close.clicked.connect(self.accept)
        foot.addWidget(b_save)
        foot.addWidget(b_close)
        right.addLayout(foot)
        root.addLayout(right, 3)

    def _reload(self):
        self._presets = self.model.list_presets()
        self.lst.clear()
        for p in self._presets:
            self.lst.addItem(f"[{p.get('category', '反应')}] {p.get('name', '')}")
        if self._presets:
            self.lst.setCurrentRow(0)

    def _on_selected(self, row: int):
        if 0 <= row < len(self._presets):
            p = self._presets[row]
            self._cur_id = p.get("id", "")
            self.edt_name.setText(str(p.get("name") or ""))
            self.edt_cat.setText(str(p.get("category") or ""))
            self.edt_desc.setText(str(p.get("description") or ""))
            self.txt_prompt.setPlainText(str(p.get("prompt") or ""))

    def _on_new(self):
        self._cur_id = ""
        self.edt_name.clear()
        self.edt_cat.setText("自定义反应")
        self.edt_desc.clear()
        self.txt_prompt.clear()
        self.edt_name.setFocus()

    def _on_save(self):
        nm = self.edt_name.text().strip()
        pr = self.txt_prompt.toPlainText().strip()
        if not nm or not pr:
            QMessageBox.warning(self, "提示", "预设名称与提示词内容均不能为空。")
            return
        self.model.save_preset(
            preset_id=getattr(self, "_cur_id", ""),
            name=nm,
            category=self.edt_cat.text().strip() or "自定义反应",
            description=self.edt_desc.text().strip(),
            prompt=pr,
        )
        self._reload()

    def _on_delete(self):
        row = self.lst.currentRow()
        if 0 <= row < len(self._presets):
            pid = self._presets[row].get("id", "")
            self.model.delete_preset(pid)
            self._reload()


class _CreateCustomTemplateDialog(QDialog):
    """快速新建自定义合拍分屏模板并保存到用户模板库。"""

    def __init__(self, user_templates_path: Path, parent=None):
        super().__init__(parent)
        self.user_templates_path = user_templates_path
        self.created_name = ""
        self.setWindowTitle("🧩 新建自定义合拍模板")
        self.resize(460, 320)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.edt_name = QLineEdit()
        self.edt_name.setPlaceholderText("例如：我的常用·上主下双人")
        self.cmb_kind = QComboBox()
        self.cmb_kind.addItem("上下分屏（主上人下，可调比例）", "v_split")
        self.cmb_kind.addItem("上下分屏（人上主下，可调比例）", "v_split_inv")
        self.cmb_kind.addItem("斜线分屏（主上人下）", "diag")
        self.cmb_kind.addItem("网格多人物（如 上1主 / 下2人 或 上1主 / 下3人）", "grid")
        self.cmb_kind.addItem("全屏原视频 + 底部画中画人物小窗", "pip")
        self.spn_ratio = QDoubleSpinBox()
        self.spn_ratio.setRange(0.20, 0.80)
        self.spn_ratio.setSingleStep(0.05)
        self.spn_ratio.setValue(0.50)
        self.spn_persons = QSpinBox()
        self.spn_persons.setRange(1, 6)
        self.spn_persons.setValue(2)
        self.spn_div_w = QSpinBox()
        self.spn_div_w.setRange(0, 20)
        self.spn_div_w.setValue(6)
        self.edt_div_col = QLineEdit("#000000")

        form.addRow("模板名称：", self.edt_name)
        form.addRow("版式类型：", self.cmb_kind)
        form.addRow("主视频高度占比：", self.spn_ratio)
        form.addRow("人物槽位数（网格/画中画）：", self.spn_persons)
        form.addRow("分隔线宽度(px)：", self.spn_div_w)
        form.addRow("分隔线颜色：", self.edt_div_col)
        lay.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _on_ok(self):
        nm = self.edt_name.text().strip()
        if not nm:
            QMessageBox.warning(self, "提示", "请输入模板名称。")
            return
        kind = self.cmb_kind.currentData()
        r = float(self.spn_ratio.value())
        n_p = int(self.spn_persons.value())
        if kind == "v_split":
            cells = [make_cell("viral", 0, 0, 1, r), make_cell("person", 0, r, 1, 1 - r)]
        elif kind == "v_split_inv":
            cells = [make_cell("person", 0, 0, 1 - r, 1 - r), make_cell("viral", 0, 1 - r, 1, r)]
            cells[0]["w"] = 1.0
        elif kind == "diag":
            cells = make_diag_cells("viral", "person", min(0.85, r + 0.22), max(0.15, r - 0.22))
        elif kind == "grid":
            cells = make_row_grid_cells([1, n_p], [r, 1 - r], viral_index=0)
        else:
            pw = min(0.32, 0.90 / max(1, n_p))
            gap = (1.0 - n_p * pw) / (n_p + 1)
            cells = [make_cell("viral", 0, 0, 1, 1)]
            for i in range(n_p):
                src = "person" if i == 0 else f"person{i + 1}"
                cells.append(make_cell(src, gap + i * (pw + gap), 0.62, pw, pw, pip=True, border=6))

        tpl = template_from_cells(nm, cells)
        tpl["divider"] = {"width": int(self.spn_div_w.value()), "color": self.edt_div_col.text().strip() or "#000000"}
        save_user_template(tpl, self.user_templates_path)
        self.created_name = nm
        self.accept()


# ── 主工作台：🎬 制作合成（合拍） ──────────────────────────────────────────────

class DuetVideoTabWidget(QWidget):
    """FlowCue「🎬 制作合成（合拍）」独立工作台页面。"""

    def __init__(self, config_manager, agy_runner=None, main_window=None, parent=None):
        super().__init__(parent)
        self.cm = config_manager
        self.agy_runner = agy_runner
        self.mw = main_window
        self._bg_worker: _DuetBgWorker | None = None
        self._loading_person_table = False
        self._loading_merge_table = False
        self._preview_card_mode = "title"
        self._tpl_icon_cache: dict[tuple[str, int], QIcon] = {}

        self._init_models()
        self._init_ui()
        self.reload_all()

    # ── 模型初始化与路径解析 ───────────────────────────────────────────────────

    def _resolve_viral_dir(self) -> Path:
        raw = str(getattr(self.cm, "duet_viral_library_dir", "") or "").strip() if self.cm else ""
        if raw:
            return Path(raw)
        ws = getattr(self.mw, "workspace_dir", Path("."))
        return Path(ws) / "Output" / "合拍_原视频库"

    def _resolve_duet_workspace_dir(self) -> Path:
        raw = str(getattr(self.cm, "duet_workspace_dir", "") or "").strip() if self.cm else ""
        if raw:
            return Path(raw)
        ws = getattr(self.mw, "workspace_dir", Path("."))
        return Path(ws) / "Output" / "合拍_工作台"

    def _init_models(self):
        vdir = self._resolve_viral_dir()
        wdir = self._resolve_duet_workspace_dir()
        vdir.mkdir(parents=True, exist_ok=True)
        wdir.mkdir(parents=True, exist_ok=True)
        self.viral_lib = DuetViralLibraryModel(vdir)
        self.person_model = DuetPersonModel(wdir, config_manager=self.cm)
        self.merge_model = DuetMergeProjectModel(wdir, config_manager=self.cm)

    def reload_from_config(self):
        self._init_models()
        self.reload_all()

    def reload_all(self):
        self._refresh_header_paths()
        self._refresh_viral_table()
        self._refresh_person_dates_and_presets()
        self._refresh_person_table()
        self.refresh_flow_browser_groups()
        self._refresh_merge_dates_and_combos()
        self._refresh_merge_table()

    # ── UI 构建 ────────────────────────────────────────────────────────────────

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(8)

        # 顶部路径与状态概览条
        hdr = QFrame()
        apply_widget_role(hdr, surface="card")
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(10, 6, 10, 6)
        hl.setSpacing(8)
        self.lbl_paths_summary = QLabel("合拍工作台就绪")
        self.lbl_paths_summary.setWordWrap(False)
        hl.addWidget(self.lbl_paths_summary, 1)

        btn_cfg = QPushButton("⚙️ 配置合拍路径")
        btn_cfg.clicked.connect(self._open_settings_paths)
        apply_widget_role(btn_cfg, variant="secondary", size="sm")
        hl.addWidget(btn_cfg)

        btn_reload = QPushButton("🔄 全部刷新")
        btn_reload.clicked.connect(self.reload_all)
        apply_widget_role(btn_reload, variant="ghost", size="sm")
        hl.addWidget(btn_reload)
        root.addWidget(hdr)

        # 进度条（后台扫描 / 防重下载 / ASR / 批量导出共用）
        prog_row = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedHeight(16)
        self.progress_bar.setVisible(False)
        self.lbl_progress = QLabel("")
        self.lbl_progress.setVisible(False)
        self.btn_cancel_bg = QPushButton("⛔ 取消")
        self.btn_cancel_bg.setVisible(False)
        self.btn_cancel_bg.clicked.connect(self._cancel_bg_task)
        prog_row.addWidget(self.progress_bar, 2)
        prog_row.addWidget(self.lbl_progress, 3)
        prog_row.addWidget(self.btn_cancel_bg)
        root.addLayout(prog_row)

        # 三环节子标签页
        self.sub_tabs = QTabWidget()
        self.sub_tabs.addTab(self._build_viral_tab(), "📚 1. 原视频库（爆帖素材）")
        self.sub_tabs.addTab(self._build_person_tab(), "🧑 2. 人物反应生成（按天）")
        self.sub_tabs.addTab(self._build_merge_tab(), "🧩 3. 合拍编排与导出")
        self.sub_tabs.currentChanged.connect(self._on_subtab_changed)
        root.addWidget(self.sub_tabs, 1)

    def _refresh_header_paths(self):
        vdir = self._resolve_viral_dir()
        wdir = self._resolve_duet_workspace_dir()
        today_dl = self.person_model.day_videos_dir(today_date_str())
        self.lbl_paths_summary.setText(
            f"🎞️ 原视频库: {vdir}   |   🧑 今日人物下载: {today_dl}   |   🎭 合拍工作区: {wdir}"
        )

    def _open_settings_paths(self):
        if self.mw and hasattr(self.mw, "open_settings_dialog"):
            self.mw.open_settings_dialog(initial_tab=0)

    def _on_subtab_changed(self, idx: int):
        if idx == 0:
            self._refresh_viral_table()
        elif idx == 1:
            self._refresh_person_table()
        elif idx == 2:
            self._refresh_merge_dates_and_combos()
            self._refresh_merge_table()

    # ── 后台任务统一执行器 ──────────────────────────────────────────────────────

    def _run_bg(self, fn, on_ok, label: str = "处理中..."):
        if self._bg_worker is not None and self._bg_worker.isRunning():
            QMessageBox.information(self, "提示", "当前已有后台任务在运行，请等待完成或先点击取消。")
            return
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(True)
        self.lbl_progress.setText(label)
        self.lbl_progress.setVisible(True)
        self.btn_cancel_bg.setVisible(True)

        w = _DuetBgWorker(fn, self)
        self._bg_worker = w

        def _on_prog(cur: int, tot: int, msg: str):
            if tot > 0:
                self.progress_bar.setRange(0, tot)
                self.progress_bar.setValue(cur)
            else:
                self.progress_bar.setRange(0, 0)
            self.lbl_progress.setText(msg)

        def _cleanup():
            self.progress_bar.setVisible(False)
            self.lbl_progress.setVisible(False)
            self.btn_cancel_bg.setVisible(False)
            self._bg_worker = None

        def _ok(res):
            _cleanup()
            on_ok(res)

        def _err(msg: str):
            _cleanup()
            QMessageBox.warning(self, "执行失败", msg)

        w.progress.connect(_on_prog)
        w.finished_ok.connect(_ok)
        w.finished_err.connect(_err)
        w.start()

    def _cancel_bg_task(self):
        if self._bg_worker is not None and self._bg_worker.isRunning():
            self._bg_worker.cancel()
            self.lbl_progress.setText("正在取消...")

    # ═══════════════════════════════════════════════════════════════════════════
    #  子页 1：📚 原视频库（爆帖素材）
    # ═══════════════════════════════════════════════════════════════════════════

    def _build_viral_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        b_scan = QPushButton("🔄 扫描原视频夹")
        b_scan.clicked.connect(self._on_viral_scan)
        b_local = QPushButton("📂 本地导入视频")
        b_local.clicked.connect(self._on_viral_import_local)
        self.chk_viral_move = QCheckBox("移动入库")
        self.chk_viral_move.setToolTip("默认复制保留原文件；勾选后将本地选中视频移动到原视频库目录")
        b_cloud = QPushButton("☁️ 云端链接防重入库 (≥95%跳过)")
        b_cloud.clicked.connect(self._on_viral_import_cloud)
        apply_widget_role(b_cloud, variant="primary", size="sm")
        b_asr = QPushButton("🎙️ 识别前20秒文案")
        b_asr.clicked.connect(self._on_viral_batch_asr)
        apply_widget_role(b_asr, variant="ai", size="sm")
        b_open = QPushButton("📁 打开目录")
        b_open.clicked.connect(lambda: self._open_local_path(self._resolve_viral_dir()))

        self.edt_viral_search = QLineEdit()
        self.edt_viral_search.setPlaceholderText("搜索原视频文件名 / 开头标题文案...")
        from services.perf_runtime import CoalescedInvoker
        self._viral_search_coalescer = CoalescedInvoker(self._refresh_viral_table, delay_ms=100, parent=self)
        self.edt_viral_search.textChanged.connect(lambda _t: self._viral_search_coalescer.schedule())

        for ctrl in (b_scan, b_local, self.chk_viral_move, b_cloud, b_asr, b_open):
            bar.addWidget(ctrl)
        bar.addWidget(self.edt_viral_search, 1)
        lay.addLayout(bar)

        self.lbl_viral_stats = QLabel("原视频库：0 条")
        lay.addWidget(self.lbl_viral_stats)

        self.tbl_viral = QTableWidget(0, 7)
        self.tbl_viral.setHorizontalHeaderLabels([
            "首帧(1s)", "视频文件名", "时长 / 分辨率", "识别状态",
            "前15秒标题摘要（双击可改）", "前20秒完整转写", "已用",
        ])
        self.tbl_viral.verticalHeader().setDefaultSectionSize(74)
        self.tbl_viral.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_viral.setIconSize(QSize(56, 68))
        vhdr = self.tbl_viral.horizontalHeader()
        vhdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.tbl_viral.setColumnWidth(0, 72)
        vhdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        vhdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        vhdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        vhdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        vhdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        vhdr.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_viral.itemChanged.connect(self._on_viral_item_changed)
        self.tbl_viral.cellDoubleClicked.connect(self._on_viral_double_clicked)
        lay.addWidget(self.tbl_viral, 1)

        foot = QHBoxLayout()
        b_play = QPushButton("▶ 播放选中视频")
        b_play.clicked.connect(self._on_viral_play_selected)
        b_reasr = QPushButton("🔁 重识选中前20秒")
        b_reasr.clicked.connect(self._on_viral_reasr_selected)
        b_rm = QPushButton("🗑️ 移出索引")
        b_rm.clicked.connect(self._on_viral_remove_selected)
        foot.addWidget(b_play)
        foot.addWidget(b_reasr)
        foot.addWidget(b_rm)
        foot.addStretch(1)
        lay.addLayout(foot)
        return w

    def _refresh_viral_table(self):
        from services.thumb_cache import load_scaled_pixmap_cached
        from views.table_delegates import bulk_table_update
        self._viral_rows = self.viral_lib.list_videos(query=self.edt_viral_search.text().strip())
        done_asr = sum(1 for v in self._viral_rows if v.get("asr_status") == "done")
        self.lbl_viral_stats.setText(f"原视频库：共 {len(self._viral_rows)} 条（已识别前20秒文案 {done_asr} 条）")

        with bulk_table_update(self.tbl_viral):
            self.tbl_viral.setRowCount(len(self._viral_rows))
            for r, v in enumerate(self._viral_rows):
                it_thumb = QTableWidgetItem()
                it_thumb.setFlags(it_thumb.flags() & ~Qt.ItemFlag.ItemIsEditable)
                fp = str(v.get("frame_abs_path") or "")
                if fp and os.path.isfile(fp):
                    pm = load_scaled_pixmap_cached(fp, max_w=54, max_h=68)
                    if not pm.isNull():
                        it_thumb.setIcon(QIcon(pm))
                it_thumb.setData(Qt.ItemDataRole.UserRole, v["video_id"])
                self.tbl_viral.setItem(r, 0, it_thumb)

                it_name = QTableWidgetItem(v.get("filename", ""))
                it_name.setFlags(it_name.flags() & ~Qt.ItemFlag.ItemIsEditable)
                it_name.setToolTip(v.get("abs_path", ""))
                self.tbl_viral.setItem(r, 1, it_name)

                dur_s = f"{float(v.get('duration') or 0.0):.1f}s"
                res_s = f"{v.get('width', 0)}×{v.get('height', 0)}"
                audio_tag = "🔊" if v.get("has_audio") else "🔇"
                it_meta = QTableWidgetItem(f"{dur_s} · {res_s} {audio_tag}")
                it_meta.setFlags(it_meta.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.tbl_viral.setItem(r, 2, it_meta)

                st_map = {"done": "✅ 已识别", "pending": "⏳ 待识别", "no_audio": "🔇 无声", "error": "❌ 失败"}
                st_txt = st_map.get(str(v.get("asr_status") or "pending"), "⏳ 待识别")
                it_st = QTableWidgetItem(st_txt)
                it_st.setFlags(it_st.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if v.get("asr_error"):
                    it_st.setToolTip(str(v["asr_error"]))
                self.tbl_viral.setItem(r, 3, it_st)

                it_title = QTableWidgetItem(str(v.get("title_summary") or ""))
                self.tbl_viral.setItem(r, 4, it_title)

                it_tr = QTableWidgetItem(str(v.get("opening_transcript") or ""))
                it_tr.setFlags(it_tr.flags() & ~Qt.ItemFlag.ItemIsEditable)
                it_tr.setToolTip(str(v.get("opening_transcript") or ""))
                self.tbl_viral.setItem(r, 5, it_tr)

                it_use = QTableWidgetItem(str(int(v.get("use_count") or 0)))
                it_use.setFlags(it_use.flags() & ~Qt.ItemFlag.ItemIsEditable)
                it_use.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.tbl_viral.setItem(r, 6, it_use)

    def _on_viral_item_changed(self, item: QTableWidgetItem):
        if item.column() != 4:
            return
        row = item.row()
        if 0 <= row < len(self._viral_rows):
            vid = self._viral_rows[row]["video_id"]
            self.viral_lib.update_title_summary(vid, item.text().strip())

    def _on_viral_double_clicked(self, row: int, col: int):
        if col in (0, 1) and 0 <= row < len(self._viral_rows):
            self._open_local_path(self._viral_rows[row]["abs_path"])

    def _on_viral_scan(self):
        self._run_bg(
            lambda prog, _cancel: self.viral_lib.scan_folder(progress_cb=prog),
            lambda res: (
                self._refresh_viral_table(),
                QMessageBox.information(
                    self, "扫描完成",
                    f"原视频库扫描完成：共 {res['total']} 条，新增 {res['added']} 条，清理失效 {res['pruned']} 条。",
                ),
            ),
            "正在扫描原视频库并抽取第 1 秒首帧...",
        )

    def _on_viral_import_local(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择要入库的本地原视频", "", "视频文件 (*.mp4 *.mov *.mkv *.webm *.avi *.m4v)"
        )
        if not files:
            return
        do_move = self.chk_viral_move.isChecked()
        self._run_bg(
            lambda prog, _cancel: import_local_videos_to_library(
                self.viral_lib, files, move_files=do_move, dedup_threshold=0.95, progress_cb=prog
            ),
            lambda res: (
                self._refresh_viral_table(),
                QMessageBox.information(
                    self, "本地入库完成",
                    f"成功入库 {res['imported_count']} 条，首帧相似度 ≥95% 跳过重复 {res['skipped_count']} 条"
                    + (f"\n错误：{len(res['errors'])} 条" if res["errors"] else ""),
                ),
            ),
            "正在校验首帧相似度并导入原视频...",
        )

    def _on_viral_import_cloud(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("☁️ 云端链接批量查重入库（先截第1秒画面 ≥95% 自动跳过）")
        dlg.resize(620, 360)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("每行粘贴一个云端视频链接（支持 Google Drive 文件/文件夹、TikTok、YouTube、IG、FB、视频直链）："))
        txt = QPlainTextEdit()
        txt.setPlaceholderText("https://drive.google.com/file/d/...\nhttps://www.tiktok.com/@.../video/...")
        lay.addWidget(txt, 1)
        opt_row = QHBoxLayout()
        opt_row.addWidget(QLabel("视觉查重阈值(%)："))
        spn_th = QSpinBox()
        spn_th.setRange(80, 99)
        spn_th.setValue(95)
        opt_row.addWidget(spn_th)
        opt_row.addStretch(1)
        lay.addLayout(opt_row)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        raw_urls = txt.toPlainText().strip()
        if not raw_urls:
            return
        th = float(spn_th.value()) / 100.0
        agy_cfg = self.agy_runner.get_config() if self.agy_runner else {}
        cookies_f = str(agy_cfg.get("ref_download_cookies_file") or "")
        proxy_s = str(agy_cfg.get("ref_download_proxy") or "")

        self._run_bg(
            lambda prog, cancel: ingest_cloud_urls_to_library(
                self.viral_lib, raw_urls, dedup_threshold=th,
                cookies_file=cookies_f, proxy=proxy_s,
                progress_cb=prog, cancel_check=cancel,
            ),
            lambda res: (
                self._refresh_viral_table(),
                QMessageBox.information(
                    self, "云端查重入库完成",
                    f"共检测 {res['total_urls']} 条链接：\n"
                    f"✅ 新入库：{res['imported_count']} 条\n"
                    f"🛡️ 重复跳过（未重复下载）：{res['skipped_count']} 条\n"
                    f"❌ 失败：{len(res['errors'])} 条"
                    + ("\n\n失败明细：\n" + "\n".join(res["errors"][:5]) if res["errors"] else ""),
                ),
            ),
            "正在远程截取第 1 秒画面查重并下载不重复视频...",
        )

    def _on_viral_batch_asr(self):
        self._run_bg(
            lambda prog, cancel: transcribe_viral_opening_batch(
                self.viral_lib, self.cm, only_pending=True, max_workers=4,
                progress_cb=prog, cancel_check=cancel,
            ),
            lambda res: (
                self._refresh_viral_table(),
                QMessageBox.information(
                    self, "前20秒语音识别完成",
                    f"共处理 {res['total']} 条：成功 {res['done']} 条，失败 {res['failed']} 条。"
                    + ("\n\n" + "\n".join(res["errors"][:5]) if res["errors"] else ""),
                ),
            ),
            "正在高速识别原视频前 20 秒文案与逐词时间戳...",
        )

    def _on_viral_reasr_selected(self):
        rows = sorted({idx.row() for idx in self.tbl_viral.selectedIndexes()})
        vids = [self._viral_rows[r]["video_id"] for r in rows if 0 <= r < len(self._viral_rows)]
        if not vids:
            QMessageBox.information(self, "提示", "请先选中至少一条原视频。")
            return
        self._run_bg(
            lambda prog, cancel: transcribe_viral_opening_batch(
                self.viral_lib, self.cm, video_ids=vids, only_pending=False, max_workers=4,
                progress_cb=prog, cancel_check=cancel,
            ),
            lambda res: (
                self._refresh_viral_table(),
                QMessageBox.information(self, "识别完成", f"重识完成：成功 {res['done']} / {res['total']} 条。"),
            ),
            "正在重新识别选中原视频前 20 秒文案...",
        )

    def _on_viral_play_selected(self):
        row = self.tbl_viral.currentRow()
        if 0 <= row < len(self._viral_rows):
            self._open_local_path(self._viral_rows[row]["abs_path"])

    def _on_viral_remove_selected(self):
        rows = sorted({idx.row() for idx in self.tbl_viral.selectedIndexes()}, reverse=True)
        if not rows:
            return
        for r in rows:
            if 0 <= r < len(self._viral_rows):
                self.viral_lib.remove_video(self._viral_rows[r]["video_id"], delete_file=False)
        self._refresh_viral_table()

    # ═══════════════════════════════════════════════════════════════════════════
    #  子页 2：🧑 人物反应生成（按天隔离）
    # ═══════════════════════════════════════════════════════════════════════════

    def _build_person_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        # Row 1: 按天切换 + 历史日期引入 + 导入图片
        r1 = QHBoxLayout()
        r1.setSpacing(6)
        r1.addWidget(QLabel("📅 人物日期夹:"))
        self.cmb_person_date = QComboBox()
        self.cmb_person_date.setMinimumWidth(124)
        self.cmb_person_date.currentIndexChanged.connect(lambda: self._refresh_person_table())
        r1.addWidget(self.cmb_person_date)

        b_copy_hist = QPushButton("📥 引入历史日期人物")
        b_copy_hist.setToolTip("把昨天或更早日期的人物任务及已生成视频一键复制到今日日期夹")
        b_copy_hist.clicked.connect(self._on_copy_history_persons)
        r1.addWidget(b_copy_hist)

        b_cloud_img = QPushButton("☁️ 云端抓图(仅第一层)")
        b_cloud_img.clicked.connect(self._on_person_import_cloud)
        b_local_dir = QPushButton("📁 导入文件夹")
        b_local_dir.clicked.connect(self._on_person_import_folder)
        b_local_img = QPushButton("🖼️ 导入图片")
        b_local_img.clicked.connect(self._on_person_import_files)
        b_open_pdl = QPushButton("📂 打开今日视频夹")
        b_open_pdl.clicked.connect(lambda: self._open_local_path(self.person_model.day_videos_dir(self._cur_person_date())))
        b_ref_p = QPushButton("🔄 扫描成片")
        b_ref_p.clicked.connect(self._refresh_person_table)

        for ctrl in (b_cloud_img, b_local_dir, b_local_img, b_open_pdl, b_ref_p):
            r1.addWidget(ctrl)
        r1.addStretch(1)
        lay.addLayout(r1)

        # Row 2: 统一模型/分辨率/时长/闭环/预设 + AI 写反应词
        r2 = QHBoxLayout()
        r2.setSpacing(6)
        r2.addWidget(QLabel("统一模型:"))
        self.cmb_p_model = QComboBox()
        for code, lbl in DUET_SUPPORTED_FLOW_MODELS:
            self.cmb_p_model.addItem(lbl, code)
        self.cmb_p_model.setMinimumWidth(190)
        r2.addWidget(self.cmb_p_model)

        r2.addWidget(QLabel("分辨率:"))
        self.cmb_p_res = QComboBox()
        self.cmb_p_res.addItem("720p (默认)", "720p")
        self.cmb_p_res.addItem("360p (省分)", "360p")
        r2.addWidget(self.cmb_p_res)

        r2.addWidget(QLabel("时长:"))
        self.spn_p_dur = QSpinBox()
        self.spn_p_dur.setRange(3, 15)
        self.spn_p_dur.setValue(8)
        self.spn_p_dur.setSuffix("s")
        r2.addWidget(self.spn_p_dur)

        self.cmb_p_aspect = QComboBox()
        self.cmb_p_aspect.addItem("9:16 竖屏", "9:16")
        self.cmb_p_aspect.addItem("16:9 横屏", "16:9")
        r2.addWidget(self.cmb_p_aspect)

        self.chk_p_loop = QCheckBox("首尾同图闭环")
        self.chk_p_loop.setToolTip("以同一张人物图同时作为首帧与尾帧，Flow 直接生成天然零跳帧循环视频")
        r2.addWidget(self.chk_p_loop)

        self.cmb_p_preset = QComboBox()
        self.cmb_p_preset.setMinimumWidth(160)
        r2.addWidget(self.cmb_p_preset)

        b_apply_all = QPushButton("✅ 统一应用全部")
        b_apply_all.clicked.connect(self._on_person_apply_uniform)
        r2.addWidget(b_apply_all)

        b_mgr_pre = QPushButton("⚙️ 管理预设")
        b_mgr_pre.clicked.connect(self._on_open_reaction_preset_mgr)
        r2.addWidget(b_mgr_pre)
        r2.addStretch(1)
        lay.addLayout(r2)

        # Row 3: AI 写反应词 + Flow 生成（全局托管分组 / 手动复制 JSON）
        r3 = QHBoxLayout()
        r3.setSpacing(6)
        b_ai_rx = QPushButton("🤖 AI 选预设/写反应词 (AGY CLI)")
        b_ai_rx.clicked.connect(self._on_trigger_ai_person_prompts)
        apply_widget_role(b_ai_rx, variant="ai", size="sm")
        r3.addWidget(b_ai_rx)

        r3.addWidget(QLabel("Flow 分组:"))
        self.cmb_flow_group = QComboBox()
        self.cmb_flow_group.setMinimumWidth(130)
        r3.addWidget(self.cmb_flow_group)

        b_hosted = QPushButton("🚀 分批全局托管生成")
        b_hosted.setToolTip("按所选 Flow 分组直接载入「全局托管」自动分批上传并生成，成片直落 合拍/YYYY-MM-DD/")
        b_hosted.clicked.connect(self._on_person_dispatch_hosted)
        apply_widget_role(b_hosted, variant="primary", size="sm")
        r3.addWidget(b_hosted)

        b_copy_json = QPushButton("📋 复制任务JSON(手动)")
        b_copy_json.setToolTip("复制待生成人物任务的 Flow JSON 到剪贴板，用户可自行打开浏览器用插件闪电生成")
        b_copy_json.clicked.connect(self._on_person_copy_manual_json)
        r3.addWidget(b_copy_json)

        b_open_flow = QPushButton("🌐 打开 Flow")
        b_open_flow.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://labs.google/fx/tools/flow")))
        r3.addWidget(b_open_flow)

        b_del_p = QPushButton("🗑️ 删除选中")
        b_del_p.clicked.connect(self._on_person_delete_selected)
        r3.addWidget(b_del_p)

        self.lbl_person_stats = QLabel("")
        r3.addWidget(self.lbl_person_stats, 1)
        lay.addLayout(r3)

        # 人物任务表格（支持直接拖拽本地图片/文件夹）
        self.tbl_person = _DropImageTableWidget(0, 10)
        self.tbl_person.setHorizontalHeaderLabels([
            "#", "人物图", "命名(可改)", "模型", "分辨率", "时长", "反应预设", "描述词(可编辑)", "生成状态", "质检",
        ])
        self.tbl_person.verticalHeader().setDefaultSectionSize(74)
        self.tbl_person.setIconSize(QSize(56, 68))
        self.tbl_person.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_person.paths_dropped.connect(self._on_person_paths_dropped)
        phdr = self.tbl_person.horizontalHeader()
        phdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        phdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.tbl_person.setColumnWidth(1, 70)
        phdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        phdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.tbl_person.setColumnWidth(3, 145)
        phdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.tbl_person.setColumnWidth(4, 72)
        phdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.tbl_person.setColumnWidth(5, 58)
        phdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        self.tbl_person.setColumnWidth(6, 165)
        phdr.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        phdr.setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)
        phdr.setSectionResizeMode(9, QHeaderView.ResizeMode.Fixed)
        self.tbl_person.setColumnWidth(9, 108)
        self.tbl_person.itemChanged.connect(self._on_person_table_item_changed)
        self.tbl_person.cellDoubleClicked.connect(self._on_person_double_clicked)
        lay.addWidget(self.tbl_person, 1)

        tip = QLabel("💡 提示：支持直接拖拽图片或文件夹到上方表格。成片直落「浏览器默认下载路径/合拍/YYYY-MM-DD/<命名>.mp4」，点击状态列或双击行可播放预览。")
        apply_widget_role(tip, role="muted")
        lay.addWidget(tip)
        return w

    def _cur_person_date(self) -> str:
        return str(self.cmb_person_date.currentData() or today_date_str())

    def _refresh_person_dates_and_presets(self):
        cur_d = self.cmb_person_date.currentData() or today_date_str()
        self.cmb_person_date.blockSignals(True)
        self.cmb_person_date.clear()
        today = today_date_str()
        for ds in self.person_model.list_available_dates():
            lbl = f"{ds} (今天)" if ds == today else ds
            self.cmb_person_date.addItem(lbl, ds)
        idx = self.cmb_person_date.findData(cur_d)
        self.cmb_person_date.setCurrentIndex(max(0, idx))
        self.cmb_person_date.blockSignals(False)

        self._rx_presets = self.person_model.list_presets()
        self.cmb_p_preset.blockSignals(True)
        self.cmb_p_preset.clear()
        self.cmb_p_preset.addItem("（不套预设 / 保留自定义词）", "")
        for p in self._rx_presets:
            self.cmb_p_preset.addItem(f"[{p.get('category', '反应')}] {p.get('name', '')}", p["id"])
        self.cmb_p_preset.blockSignals(False)

    def refresh_flow_browser_groups(self):
        cur = self.cmb_flow_group.currentData() or getattr(self.cm, "duet_flow_browser_group", "__ALL__")
        self.cmb_flow_group.blockSignals(True)
        self.cmb_flow_group.clear()
        self.cmb_flow_group.addItem("全部分组", "__ALL__")
        try:
            bm = self.mw._get_loaded_tab("browser_manager") if self.mw and hasattr(self.mw, "_get_loaded_tab") else None
            if bm is None and self.mw and hasattr(self.mw, "workspace_dir"):
                from models.browser_manager_model import BrowserManagerModel
                bmodel = BrowserManagerModel(self.mw.workspace_dir)
                groups = bmodel.get_groups() if hasattr(bmodel, "get_groups") else []
            else:
                groups = bm.model.get_groups() if (bm and getattr(bm, "model", None) and hasattr(bm.model, "get_groups")) else []
            for g in groups:
                gname = g.get("name") if isinstance(g, dict) else str(g)
                if gname:
                    self.cmb_flow_group.addItem(gname, gname)
        except Exception:
            pass
        idx = self.cmb_flow_group.findData(cur)
        self.cmb_flow_group.setCurrentIndex(max(0, idx))
        self.cmb_flow_group.blockSignals(False)

    def _refresh_person_table(self):
        ds = self._cur_person_date()
        self._person_day_data = self.person_model.load_day_data(ds)
        tasks = self._person_day_data["tasks"]
        done_cnt = sum(1 for t in tasks if t.get("gen_status") == "done")
        ready_pool = self.person_model.list_ready_person_videos(ds)
        self.lbl_person_stats.setText(f"当日任务 {len(tasks)} 条 · 已生成 {done_cnt} 条 · 可用视频池 {len(ready_pool)} 条")

        self._loading_person_table = True
        self.tbl_person.blockSignals(True)
        self.tbl_person.setRowCount(len(tasks))

        short_models = [
            ("omni_1_2_flash", "Omni 1.2"),
            ("veo_3_1_lite_low_priority", "Ultra 0积分"),
            ("veo_3_1_lite", "Veo 3.1 普通"),
            ("veo_3_1_lite_ultra", "Veo 3.1 Ultra"),
        ]

        for r, t in enumerate(tasks):
            tid = t["task_id"]
            it_no = QTableWidgetItem(str(r + 1))
            it_no.setFlags(it_no.flags() & ~Qt.ItemFlag.ItemIsEditable)
            it_no.setData(Qt.ItemDataRole.UserRole, tid)
            self.tbl_person.setItem(r, 0, it_no)

            it_img = QTableWidgetItem()
            it_img.setFlags(it_img.flags() & ~Qt.ItemFlag.ItemIsEditable)
            ip = str(t.get("image_path") or "")
            if ip and os.path.isfile(ip):
                from services.thumb_cache import load_scaled_pixmap_cached
                pm = load_scaled_pixmap_cached(ip, max_w=54, max_h=68)
                if not pm.isNull():
                    it_img.setIcon(QIcon(pm))
            it_img.setToolTip(ip)
            self.tbl_person.setItem(r, 1, it_img)

            self.tbl_person.setItem(r, 2, QTableWidgetItem(str(t.get("name") or f"{r + 1:02d}")))

            cb_m = QComboBox()
            for mc, ml in short_models:
                cb_m.addItem(ml, mc)
            mi = cb_m.findData(t.get("model") or "omni_1_2_flash")
            cb_m.setCurrentIndex(max(0, mi))
            cb_m.currentIndexChanged.connect(lambda _i, _tid=tid, _cb=cb_m: self._on_row_person_field(_tid, model=_cb.currentData()))
            self.tbl_person.setCellWidget(r, 3, cb_m)

            cb_r = QComboBox()
            cb_r.addItem("720p", "720p")
            cb_r.addItem("360p", "360p")
            cb_r.setCurrentIndex(0 if t.get("resolution", "720p") == "720p" else 1)
            cb_r.currentIndexChanged.connect(lambda _i, _tid=tid, _cb=cb_r: self._on_row_person_field(_tid, resolution=_cb.currentData()))
            self.tbl_person.setCellWidget(r, 4, cb_r)

            sp_d = QSpinBox()
            sp_d.setRange(3, 15)
            sp_d.setValue(int(t.get("duration") or 8))
            sp_d.valueChanged.connect(lambda val, _tid=tid: self._on_row_person_field(_tid, duration=val))
            self.tbl_person.setCellWidget(r, 5, sp_d)

            cb_pre = QComboBox()
            cb_pre.addItem("自定义/无预设", "")
            for p in self._rx_presets:
                cb_pre.addItem(p["name"], p["id"])
            pi = cb_pre.findData(t.get("preset_id") or "")
            cb_pre.setCurrentIndex(max(0, pi))
            cb_pre.currentIndexChanged.connect(lambda _i, _tid=tid, _cb=cb_pre: self._on_row_person_preset(_tid, _cb.currentData()))
            self.tbl_person.setCellWidget(r, 6, cb_pre)

            it_pr = QTableWidgetItem(str(t.get("prompt") or ""))
            it_pr.setToolTip(str(t.get("prompt") or ""))
            self.tbl_person.setItem(r, 7, it_pr)

            st_lbl = f"✅ 已落盘 ({t.get('video_duration', 0):.1f}s)" if t.get("gen_status") == "done" else "⏳ 待生成"
            it_st = QTableWidgetItem(st_lbl)
            it_st.setFlags(it_st.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if t.get("video_path"):
                it_st.setToolTip(t["video_path"])
            self.tbl_person.setItem(r, 8, it_st)

            cb_rev = QComboBox()
            cb_rev.addItem("待检(可用)", "")
            cb_rev.addItem("✅ 合格", "approved")
            cb_rev.addItem("🔄 重做", "rework")
            ri = cb_rev.findData(t.get("review_state") or "")
            cb_rev.setCurrentIndex(max(0, ri))
            cb_rev.currentIndexChanged.connect(lambda _i, _tid=tid, _cb=cb_rev: self._on_row_person_field(_tid, review_state=_cb.currentData()))
            self.tbl_person.setCellWidget(r, 9, cb_rev)

        self.tbl_person.blockSignals(False)
        self._loading_person_table = False

    def _on_row_person_field(self, task_id: str, **kwargs):
        if self._loading_person_table:
            return
        self.person_model.update_tasks_bulk([{"task_id": task_id, **kwargs}], date_str=self._cur_person_date())
        if "model" in kwargs:
            self._refresh_person_table()

    def _on_row_person_preset(self, task_id: str, preset_id: str):
        if self._loading_person_table:
            return
        self.person_model.update_tasks_bulk([{"task_id": task_id, "preset_id": preset_id}], date_str=self._cur_person_date())
        self._refresh_person_table()

    def _on_person_table_item_changed(self, item: QTableWidgetItem):
        if self._loading_person_table:
            return
        row = item.row()
        no_item = self.tbl_person.item(row, 0)
        if not no_item:
            return
        tid = no_item.data(Qt.ItemDataRole.UserRole)
        if item.column() == 2:
            self.person_model.update_tasks_bulk([{"task_id": tid, "new_name": item.text().strip()}], date_str=self._cur_person_date())
            self._refresh_person_table()
        elif item.column() == 7:
            self.person_model.update_tasks_bulk([{"task_id": tid, "prompt": item.text().strip()}], date_str=self._cur_person_date())

    def _on_person_double_clicked(self, row: int, col: int):
        tasks = getattr(self, "_person_day_data", {}).get("tasks") or []
        if 0 <= row < len(tasks):
            t = tasks[row]
            if col == 8 and t.get("video_path") and os.path.isfile(t["video_path"]):
                self._open_local_path(t["video_path"])
            elif col == 1 and t.get("image_path") and os.path.isfile(t["image_path"]):
                self._open_local_path(t["image_path"])

    def _on_person_paths_dropped(self, paths: list[str]):
        imgs = collect_local_images_from_paths(paths, first_level_only=True)
        if not imgs:
            QMessageBox.information(self, "提示", "拖入的内容中未找到支持的图片文件（png/jpg/webp/bmp/gif）。")
            return
        added = self.person_model.add_image_tasks(imgs, date_str=self._cur_person_date())
        self._refresh_person_table()
        QMessageBox.information(self, "导入完成", f"已为 {self._cur_person_date()} 新增 {len(added)} 条人物反应任务。")

    def _on_person_import_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择包含人物图片的文件夹（仅读取第一层图片）")
        if folder:
            self._on_person_paths_dropped([folder])

    def _on_person_import_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择人物图片", "", "图片 (*.png *.jpg *.jpeg *.webp *.bmp *.gif)")
        if files:
            self._on_person_paths_dropped(files)

    def _on_person_import_cloud(self):
        url_text, ok = QInputDialog.getMultiLineText(
            self,
            "☁️ 云端链接抓图（严格仅读取第一层图片，忽略子文件夹）",
            "请输入 Google Drive 文件夹链接、单图链接或图片直链（每行一个）：",
        )
        if not ok or not url_text.strip():
            return
        ds = self._cur_person_date()
        self._run_bg(
            lambda prog, cancel: import_person_images_from_cloud_urls(
                self.person_model, url_text, date_str=ds, progress_cb=prog, cancel_check=cancel
            ),
            lambda res: (
                self._refresh_person_table(),
                QMessageBox.information(
                    self, "云端抓图完成",
                    f"共下载第一层图片 {res['downloaded_count']} 张，新建人物任务 {res['added_tasks_count']} 条。"
                    + ("\n\n提示：\n" + "\n".join(res["errors"][:5]) if res["errors"] else ""),
                ),
            ),
            "正在读取云端第一层图片并下载...",
        )

    def _on_copy_history_persons(self):
        dates = [d for d in self.person_model.list_available_dates() if d != self._cur_person_date()]
        if not dates:
            QMessageBox.information(self, "提示", "暂无其他历史日期的人物文件夹可供引入。")
            return
        src_date, ok = QInputDialog.getItem(self, "📥 引入历史日期人物到当前日期", "选择来源日期：", dates, 0, False)
        if not ok or not src_date:
            return
        res = self.person_model.copy_tasks_from_date(src_date, target_date=self._cur_person_date())
        self._refresh_person_table()
        QMessageBox.information(self, "引入成功", f"已从 {src_date} 复制 {res['copied']} 条人物任务（含图片与已生成视频）到 {self._cur_person_date()}。")

    def _on_person_apply_uniform(self):
        cnt = self.person_model.apply_uniform_settings(
            date_str=self._cur_person_date(),
            model=self.cmb_p_model.currentData(),
            resolution=self.cmb_p_res.currentData(),
            duration=self.spn_p_dur.value(),
            aspect_ratio=self.cmb_p_aspect.currentData(),
            preset_id=self.cmb_p_preset.currentData() or None,
            seamless_loop_end_frame=self.chk_p_loop.isChecked(),
        )
        self._refresh_person_table()
        QMessageBox.information(self, "已统一应用", f"已更新当日全部 {cnt} 条人物任务的模型/分辨率/时长配置。")

    def _on_open_reaction_preset_mgr(self):
        dlg = _ReactionPresetManagerDialog(self.person_model, self)
        dlg.exec()
        self._refresh_person_dates_and_presets()
        self._refresh_person_table()

    def _on_person_delete_selected(self):
        rows = sorted({idx.row() for idx in self.tbl_person.selectedIndexes()})
        tids = []
        for r in rows:
            it = self.tbl_person.item(r, 0)
            if it:
                tids.append(it.data(Qt.ItemDataRole.UserRole))
        if not tids:
            return
        self.person_model.delete_tasks(tids, date_str=self._cur_person_date())
        self._refresh_person_table()

    def _on_person_copy_manual_json(self):
        ds = self._cur_person_date()
        flow_tasks = build_flow_payload_tasks(self.person_model, date_str=ds, only_pending=True, config_manager=self.cm)
        if not flow_tasks:
            QMessageBox.information(self, "提示", "当日所有人物任务均已生成（或暂无图片任务）。")
            return
        text = json.dumps(flow_tasks, ensure_ascii=False, indent=2)
        QGuiApplication.clipboard().setText(text)
        QMessageBox.information(
            self, "已复制 Flow 任务 JSON",
            f"已复制 {len(flow_tasks)} 条待生成人物任务到剪贴板！\n"
            f"打开 Google Flow 插件点击「导入/闪电生成」即可自动生成，视频将直接保存到：\n"
            f"浏览器默认下载路径/合拍/{ds}/",
        )

    def _on_person_dispatch_hosted(self):
        ds = self._cur_person_date()
        flow_tasks = build_flow_payload_tasks(self.person_model, date_str=ds, only_pending=True, config_manager=self.cm)
        if not flow_tasks:
            QMessageBox.information(self, "提示", "当日没有待生成的人物任务。")
            return
        grp = str(self.cmb_flow_group.currentData() or "__ALL__")
        if self.cm:
            self.cm.duet_flow_browser_group = grp
            self.cm.save()
        max_pts = int(getattr(self.cm, "max_batch_points", 50) or 50) if self.cm else 50
        batches = split_flow_tasks_into_batches(flow_tasks, max_points_per_batch=max_pts)
        if not self.mw or not hasattr(self.mw, "hosted_mode"):
            QMessageBox.warning(self, "提示", "未检测到全局托管模块，请先复制任务 JSON 手动生成。")
            return
        hm = self.mw.hosted_mode
        ok = hm.load_external_batches(batches, browser_group_name=grp, source_label=f"合拍人物_{ds}")
        if ok and hasattr(self.mw, "main_tab_widget"):
            idx = self.mw.main_tab_widget.indexOf(hm)
            if idx >= 0:
                self.mw.main_tab_widget.setCurrentIndex(idx)

    def _on_trigger_ai_person_prompts(self):
        if not self.agy_runner:
            QMessageBox.warning(self, "提示", "Antigravity CLI 运行器未初始化。")
            return
        ds = self._cur_person_date()
        day_data = self.person_model.load_day_data(ds)
        if not day_data["tasks"]:
            QMessageBox.information(self, "提示", "当日还没有人物图片任务，请先导入图片。")
            return
        from services.agy_stage_prompts import build_stage_prompt
        prompt = build_stage_prompt(
            STAGE_DUET_PERSON_PROMPTS,
            {
                "date": ds,
                "duet_workspace_dir": str(self._resolve_duet_workspace_dir()),
                "task_count": len(day_data["tasks"]),
            },
        )
        self.agy_runner.enqueue_job(
            stage=STAGE_DUET_PERSON_PROMPTS,
            project_name=f"合拍人物_{ds}",
            prompt=prompt,
        )
        QMessageBox.information(self, "已加入 AI 队列", f"已向顶部全局 AI 队列派发「合拍·人物反应词规划」（{ds}，共 {len(day_data['tasks'])} 条），AI 将查图鉴自动选/建预设并回写界面！")

    # ═══════════════════════════════════════════════════════════════════════════
    #  子页 3：🧩 合拍编排与导出
    # ═══════════════════════════════════════════════════════════════════════════

    def _build_merge_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        # Row 1: 编排工具栏
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(QLabel("📅 编排日期:"))
        self.cmb_merge_date = QComboBox()
        self.cmb_merge_date.setMinimumWidth(118)
        self.cmb_merge_date.currentIndexChanged.connect(lambda: self._refresh_merge_table())
        top.addWidget(self.cmb_merge_date)

        top.addWidget(QLabel("🧑 人物池日期:"))
        self.cmb_merge_pdate = QComboBox()
        self.cmb_merge_pdate.setMinimumWidth(118)
        self.cmb_merge_pdate.currentIndexChanged.connect(self._on_merge_person_date_changed)
        top.addWidget(self.cmb_merge_pdate)

        b_paste = QPushButton("📋 粘贴标题与电话清单")
        b_paste.clicked.connect(self._on_merge_paste_list)
        apply_widget_role(b_paste, variant="primary", size="sm")
        b_add = QPushButton("➕ 新增一行")
        b_add.clicked.connect(self._on_merge_add_row)
        b_del = QPushButton("🗑️ 删除行")
        b_del.clicked.connect(self._on_merge_delete_rows)
        b_local_plan = QPushButton("⚡ 本地一键智能配对")
        b_local_plan.clicked.connect(self._on_merge_local_auto_plan)
        b_ai_plan = QPushButton("🤖 AI 智能配对 + 图鉴设计卡片 (AGY CLI)")
        b_ai_plan.clicked.connect(self._on_trigger_ai_merge_plan)
        apply_widget_role(b_ai_plan, variant="ai", size="sm")
        b_new_tpl = QPushButton("🧩 新建模板")
        b_new_tpl.clicked.connect(self._on_create_custom_template)

        for ctrl in (b_paste, b_add, b_del, b_local_plan, b_ai_plan, b_new_tpl):
            top.addWidget(ctrl)
        top.addStretch(1)
        lay.addLayout(top)

        # 中间主分栏：左任务表 + 导出设置，右实时合成预览 + 单条微调
        split = QSplitter(Qt.Orientation.Horizontal)
        lay.addWidget(split, 1)

        # Left Pane
        left_w = QWidget()
        lv = QVBoxLayout(left_w)
        lv.setContentsMargins(0, 0, 4, 0)
        lv.setSpacing(6)

        self.tbl_merge = QTableWidget(0, 9)
        self.tbl_merge.setHorizontalHeaderLabels([
            "#", "标题文案", "电话号码", "匹配原视频", "合拍模板", "分配人物", "标题结束(s)", "电话起始(s)", "状态",
        ])
        self.tbl_merge.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_merge.verticalHeader().setDefaultSectionSize(34)
        mhdr = self.tbl_merge.horizontalHeader()
        mhdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        mhdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        mhdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        mhdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        mhdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        mhdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        mhdr.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        mhdr.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        mhdr.setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_merge.itemSelectionChanged.connect(self._on_merge_selection_changed)
        self.tbl_merge.itemChanged.connect(self._on_merge_item_changed)
        lv.addWidget(self.tbl_merge, 1)

        # Export Config Bar
        exp_box = QFrame()
        apply_widget_role(exp_box, surface="card")
        el = QHBoxLayout(exp_box)
        el.setContentsMargins(8, 6, 8, 6)
        el.setSpacing(6)

        el.addWidget(QLabel("循环:"))
        self.cmb_loop_mode = QComboBox()
        for lc, ll in LOOP_MODES:
            self.cmb_loop_mode.addItem(ll, lc)
        el.addWidget(self.cmb_loop_mode)

        el.addWidget(QLabel("短片电话:"))
        self.cmb_short_phone = QComboBox()
        for sc, sl in SHORT_PHONE_RULES:
            self.cmb_short_phone.addItem(sl, sc)
        el.addWidget(self.cmb_short_phone)

        el.addWidget(QLabel("编码:"))
        self.cmb_encoder = QComboBox()
        for ek in ("auto", "nvenc", "cpu", "amf", "qsv"):
            self.cmb_encoder.addItem(ek.upper() if ek != "auto" else "自动加速", ek)
        el.addWidget(self.cmb_encoder)

        el.addWidget(QLabel("并发:"))
        self.spn_conc = QSpinBox()
        self.spn_conc.setRange(1, 4)
        self.spn_conc.setValue(2)
        el.addWidget(self.spn_conc)

        b_open_out = QPushButton("📂 打开导出夹")
        b_open_out.clicked.connect(self._on_open_merge_output_dir)
        el.addWidget(b_open_out)

        b_export = QPushButton("🚀 批量合成导出")
        b_export.clicked.connect(self._on_merge_export_all)
        apply_widget_role(b_export, variant="primary", size="sm")
        el.addWidget(b_export)
        lv.addWidget(exp_box)
        split.addWidget(left_w)

        # Right Pane: Live Preview + Inspector
        right_w = QFrame()
        apply_widget_role(right_w, surface="card")
        rv = QVBoxLayout(right_w)
        rv.setContentsMargins(8, 8, 8, 8)
        rv.setSpacing(6)

        p_mode_row = QHBoxLayout()
        p_mode_row.addWidget(QLabel("👁️ 合成预览:"))
        self.cmb_preview_overlay = QComboBox()
        self.cmb_preview_overlay.addItem("标题卡预览", "title")
        self.cmb_preview_overlay.addItem("电话卡预览", "phone")
        self.cmb_preview_overlay.addItem("双卡同时预览", "both")
        self.cmb_preview_overlay.addItem("纯分屏预览", "none")
        self.cmb_preview_overlay.currentIndexChanged.connect(self._refresh_selected_preview)
        p_mode_row.addWidget(self.cmb_preview_overlay, 1)
        b_ref_pv = QPushButton("🔄 刷新")
        b_ref_pv.clicked.connect(self._refresh_selected_preview)
        p_mode_row.addWidget(b_ref_pv)
        rv.addLayout(p_mode_row)

        self.lbl_preview_canvas = QLabel("选中左侧任意一条合拍任务查看实时分屏与卡片效果")
        self.lbl_preview_canvas.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview_canvas.setMinimumSize(250, 380)
        self.lbl_preview_canvas.setStyleSheet("background:#111827; color:#9CA3AF; border-radius:6px;")
        rv.addWidget(self.lbl_preview_canvas, 1)

        # Quick Inspector Form
        insp = QFormLayout()
        insp.setSpacing(5)
        self.cmb_insp_tpl = QComboBox()
        self.cmb_insp_tpl.currentIndexChanged.connect(self._on_inspector_changed)
        self.cmb_insp_viral = QComboBox()
        self.cmb_insp_viral.currentIndexChanged.connect(self._on_inspector_changed)
        self.cmb_insp_title_pre = QComboBox()
        self.cmb_insp_title_pre.currentIndexChanged.connect(self._on_inspector_changed)
        self.cmb_insp_phone_pre = QComboBox()
        self.cmb_insp_phone_pre.currentIndexChanged.connect(self._on_inspector_changed)
        self.spn_insp_title_end = QDoubleSpinBox()
        self.spn_insp_title_end.setRange(0.5, 180.0)
        self.spn_insp_title_end.setDecimals(2)
        self.spn_insp_title_end.setSuffix(" s")
        self.spn_insp_title_end.valueChanged.connect(self._on_inspector_changed)
        self.spn_insp_phone_start = QDoubleSpinBox()
        self.spn_insp_phone_start.setRange(0.0, 600.0)
        self.spn_insp_phone_start.setDecimals(1)
        self.spn_insp_phone_start.setSuffix(" s")
        self.spn_insp_phone_start.valueChanged.connect(self._on_inspector_changed)

        insp.addRow("合拍模板：", self.cmb_insp_tpl)
        insp.addRow("匹配原视频：", self.cmb_insp_viral)
        insp.addRow("标题卡预设：", self.cmb_insp_title_pre)
        insp.addRow("标题结束秒：", self.spn_insp_title_end)
        insp.addRow("电话卡预设：", self.cmb_insp_phone_pre)
        insp.addRow("电话起始秒：", self.spn_insp_phone_start)
        rv.addLayout(insp)

        b_export_one = QPushButton("🎬 仅导出当前选中条")
        b_export_one.clicked.connect(self._on_merge_export_selected)
        rv.addWidget(b_export_one)

        split.addWidget(right_w)
        split.setSizes([740, 380])
        return w

    def _cur_merge_date(self) -> str:
        return str(self.cmb_merge_date.currentData() or today_date_str())

    def _refresh_merge_dates_and_combos(self):
        today = today_date_str()
        cur_md = self.cmb_merge_date.currentData() or today
        self.cmb_merge_date.blockSignals(True)
        self.cmb_merge_date.clear()
        for ds in self.merge_model.list_project_dates():
            self.cmb_merge_date.addItem(f"{ds} (今天)" if ds == today else ds, ds)
        self.cmb_merge_date.setCurrentIndex(max(0, self.cmb_merge_date.findData(cur_md)))
        self.cmb_merge_date.blockSignals(False)

        cur_pd = self.cmb_merge_pdate.currentData() or today
        self.cmb_merge_pdate.blockSignals(True)
        self.cmb_merge_pdate.clear()
        for ds in self.person_model.list_available_dates():
            self.cmb_merge_pdate.addItem(f"{ds} (今天)" if ds == today else ds, ds)
        self.cmb_merge_pdate.setCurrentIndex(max(0, self.cmb_merge_pdate.findData(cur_pd)))
        self.cmb_merge_pdate.blockSignals(False)

        # Templates combo with icons (cached by template name + user_templates mtime)
        utp = self.merge_model.user_templates_path
        try:
            ut_mt = int(getattr(utp.stat(), "st_mtime_ns", 0)) if utp and Path(utp).is_file() else 0
        except OSError:
            ut_mt = 0
        self._all_templates = load_all_templates(utp)
        icon_cache = getattr(self, "_tpl_icon_cache", None)
        if not isinstance(icon_cache, dict):
            icon_cache = {}
            self._tpl_icon_cache = icon_cache
        self.cmb_insp_tpl.blockSignals(True)
        self.cmb_insp_tpl.clear()
        for tpl in self._all_templates:
            ck = (str(tpl.get("name") or ""), ut_mt)
            ico = icon_cache.get(ck)
            if ico is None:
                try:
                    ico = template_icon(tpl, 22, 38)
                except Exception:
                    ico = QIcon()
                icon_cache[ck] = ico
            self.cmb_insp_tpl.addItem(ico, tpl["name"], tpl["name"])
        self.cmb_insp_tpl.blockSignals(False)

        # Virals combo
        self.cmb_insp_viral.blockSignals(True)
        self.cmb_insp_viral.clear()
        self.cmb_insp_viral.addItem("（未指定原视频）", "")
        for v in self.viral_lib.list_videos():
            self.cmb_insp_viral.addItem(f"{v['filename']} ({v['duration']:.1f}s)", v["video_id"])
        self.cmb_insp_viral.blockSignals(False)

        # Card presets combos
        self.cmb_insp_title_pre.blockSignals(True)
        self.cmb_insp_title_pre.clear()
        for nm in list_card_preset_names("title", self.merge_model.user_card_presets_path):
            self.cmb_insp_title_pre.addItem(nm, nm)
        self.cmb_insp_title_pre.blockSignals(False)

        self.cmb_insp_phone_pre.blockSignals(True)
        self.cmb_insp_phone_pre.clear()
        for nm in list_card_preset_names("phone", self.merge_model.user_card_presets_path):
            self.cmb_insp_phone_pre.addItem(nm, nm)
        self.cmb_insp_phone_pre.blockSignals(False)

    def _refresh_merge_table(self):
        ds = self._cur_merge_date()
        self._merge_proj = self.merge_model.load_project(ds)
        # Sync project export settings widgets
        self.cmb_loop_mode.setCurrentIndex(max(0, self.cmb_loop_mode.findData(self._merge_proj.get("loop_mode", "pingpong"))))
        self.cmb_short_phone.setCurrentIndex(max(0, self.cmb_short_phone.findData(self._merge_proj.get("short_phone_rule", "adaptive_55"))))
        self.cmb_encoder.setCurrentIndex(max(0, self.cmb_encoder.findData(self._merge_proj.get("encoder", "auto"))))
        self.spn_conc.setValue(int(self._merge_proj.get("concurrency", 2) or 2))

        tasks = self._merge_proj.get("tasks") or []
        self._loading_merge_table = True
        self.tbl_merge.blockSignals(True)
        self.tbl_merge.setRowCount(len(tasks))
        for r, t in enumerate(tasks):
            it_no = QTableWidgetItem(str(r + 1))
            it_no.setFlags(it_no.flags() & ~Qt.ItemFlag.ItemIsEditable)
            it_no.setData(Qt.ItemDataRole.UserRole, t["task_id"])
            self.tbl_merge.setItem(r, 0, it_no)
            self.tbl_merge.setItem(r, 1, QTableWidgetItem(str(t.get("title_text") or "")))
            self.tbl_merge.setItem(r, 2, QTableWidgetItem(str(t.get("phone_number") or "")))

            it_v = QTableWidgetItem(str(t.get("viral_filename") or "⚠️ 未匹配"))
            it_v.setFlags(it_v.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.tbl_merge.setItem(r, 3, it_v)

            it_tpl = QTableWidgetItem(str(t.get("template_name") or ""))
            it_tpl.setFlags(it_tpl.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.tbl_merge.setItem(r, 4, it_tpl)

            p_names = ", ".join(str(p.get("name") or "") for p in (t.get("person_videos") or []))
            it_p = QTableWidgetItem(p_names or "⚠️ 未分配")
            it_p.setFlags(it_p.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.tbl_merge.setItem(r, 5, it_p)

            te = t.get("title_end_sec")
            it_te = QTableWidgetItem(f"{float(te):.2f}s" if te is not None else "自动")
            it_te.setFlags(it_te.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.tbl_merge.setItem(r, 6, it_te)

            ps = t.get("phone_start_sec")
            it_ps = QTableWidgetItem(f"{float(ps):.1f}s" if ps is not None else "隐藏")
            it_ps.setFlags(it_ps.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.tbl_merge.setItem(r, 7, it_ps)

            st_map = {"draft": "草稿", "planned": "✅ 已配对", "ready": "就绪", "done": "🎬 已导出", "error": "❌ 失败"}
            it_st = QTableWidgetItem(st_map.get(str(t.get("status") or "draft"), str(t.get("status") or "")))
            it_st.setFlags(it_st.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if t.get("error"):
                it_st.setToolTip(str(t["error"]))
            elif t.get("match_reason"):
                it_st.setToolTip(str(t["match_reason"]))
            self.tbl_merge.setItem(r, 8, it_st)

        self.tbl_merge.blockSignals(False)
        self._loading_merge_table = False

    def _on_merge_person_date_changed(self):
        if hasattr(self, "_merge_proj"):
            self._merge_proj["person_date"] = str(self.cmb_merge_pdate.currentData() or today_date_str())
            self.merge_model.save_project(self._merge_proj, self._cur_merge_date())

    def _on_merge_item_changed(self, item: QTableWidgetItem):
        if self._loading_merge_table:
            return
        row = item.row()
        tasks = self._merge_proj.get("tasks") or []
        if 0 <= row < len(tasks):
            if item.column() == 1:
                tasks[row]["title_text"] = item.text().strip()
                tasks[row]["title_card_png"] = ""
            elif item.column() == 2:
                tasks[row]["phone_number"] = item.text().strip()
                tasks[row]["phone_card_mode"] = "qpainter" if tasks[row]["phone_number"] else "none"
                tasks[row]["phone_card_png"] = ""
            self.merge_model.save_project(self._merge_proj, self._cur_merge_date())

    def _selected_merge_task(self) -> dict[str, Any] | None:
        row = self.tbl_merge.currentRow()
        tasks = getattr(self, "_merge_proj", {}).get("tasks") or []
        if 0 <= row < len(tasks):
            return tasks[row]
        return None

    def _on_merge_selection_changed(self):
        t = self._selected_merge_task()
        if not t:
            return
        for cb in (self.cmb_insp_tpl, self.cmb_insp_viral, self.cmb_insp_title_pre, self.cmb_insp_phone_pre,
                   self.spn_insp_title_end, self.spn_insp_phone_start):
            cb.blockSignals(True)
        self.cmb_insp_tpl.setCurrentIndex(max(0, self.cmb_insp_tpl.findData(t.get("template_name") or "")))
        self.cmb_insp_viral.setCurrentIndex(max(0, self.cmb_insp_viral.findData(t.get("viral_video_id") or "")))
        self.cmb_insp_title_pre.setCurrentIndex(max(0, self.cmb_insp_title_pre.findData(t.get("title_card_preset") or "")))
        self.cmb_insp_phone_pre.setCurrentIndex(max(0, self.cmb_insp_phone_pre.findData(t.get("phone_card_preset") or "")))
        self.spn_insp_title_end.setValue(float(t.get("title_end_sec") or 6.0))
        self.spn_insp_phone_start.setValue(float(t.get("phone_start_sec") if t.get("phone_start_sec") is not None else 30.0))
        for cb in (self.cmb_insp_tpl, self.cmb_insp_viral, self.cmb_insp_title_pre, self.cmb_insp_phone_pre,
                   self.spn_insp_title_end, self.spn_insp_phone_start):
            cb.blockSignals(False)
        self._refresh_selected_preview()

    def _on_inspector_changed(self):
        t = self._selected_merge_task()
        if not t:
            return
        t["template_name"] = str(self.cmb_insp_tpl.currentData() or t.get("template_name") or "")
        vid = str(self.cmb_insp_viral.currentData() or "")
        if vid and vid != t.get("viral_video_id"):
            v = self.viral_lib.get_video(vid)
            if v:
                t["viral_video_id"] = v["video_id"]
                t["viral_video_path"] = v["abs_path"]
                t["viral_filename"] = v["filename"]
                t["viral_duration"] = float(v.get("duration") or 0.0)
        t["title_card_preset"] = str(self.cmb_insp_title_pre.currentData() or "")
        if t.get("title_card_mode") == "qpainter":
            t["title_card_png"] = ""
        t["phone_card_preset"] = str(self.cmb_insp_phone_pre.currentData() or "")
        if t.get("phone_card_mode") == "qpainter":
            t["phone_card_png"] = ""
        t["title_end_sec"] = round(float(self.spn_insp_title_end.value()), 2)
        t["phone_start_sec"] = round(float(self.spn_insp_phone_start.value()), 1)
        self.merge_model.save_project(self._merge_proj, self._cur_merge_date())
        self._refresh_merge_table()
        self._refresh_selected_preview()

    def _refresh_selected_preview(self):
        t = self._selected_merge_task()
        if not t:
            return
        mode = str(self.cmb_preview_overlay.currentData() or "title")
        try:
            qimg = render_merge_task_preview_qimage(t, self.merge_model, show_card=mode, scale=0.38)
            pm = QPixmap.fromImage(qimg).scaled(
                self.lbl_preview_canvas.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.lbl_preview_canvas.setPixmap(pm)
        except Exception as exc:
            self.lbl_preview_canvas.setText(f"预览渲染失败：{exc}")

    def _on_merge_paste_list(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("📋 批量粘贴「标题文案 + 电话号码」清单")
        dlg.resize(640, 380)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("可直接从 Excel / Google 表格复制两列或三列粘贴（标题 [Tab或|] 电话号码 [可选备注]）："))
        txt = QPlainTextEdit()
        txt.setPlaceholderText("ORACIÓN MILAGROSA DE HOY\t+1 (555) 234-5678\nUN MILAGRO PARA TU FAMILIA\t+1 (555) 234-5678")
        lay.addWidget(txt, 1)
        chk_rep = QCheckBox("清空当前日期已有任务后覆盖导入（默认追加）")
        lay.addWidget(chk_rep)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        rows = parse_pasted_title_phone_rows(txt.toPlainText())
        if not rows:
            QMessageBox.information(self, "提示", "未解析到有效的标题行。")
            return
        self.merge_model.add_tasks_from_rows(rows, date_str=self._cur_merge_date(), replace=chk_rep.isChecked())
        self._refresh_merge_table()
        QMessageBox.information(self, "导入成功", f"已导入 {len(rows)} 条合拍输出任务（对应将输出 {len(rows)} 条合拍视频）。")

    def _on_merge_add_row(self):
        self.merge_model.add_tasks_from_rows([{"title_text": "请输入标题文案", "phone_number": ""}], date_str=self._cur_merge_date())
        self._refresh_merge_table()

    def _on_merge_delete_rows(self):
        rows = sorted({idx.row() for idx in self.tbl_merge.selectedIndexes()}, reverse=True)
        if not rows:
            return
        tasks = self._merge_proj.get("tasks") or []
        for r in rows:
            if 0 <= r < len(tasks):
                tasks.pop(r)
        self.merge_model.save_project(self._merge_proj, self._cur_merge_date())
        self._refresh_merge_table()

    def _on_create_custom_template(self):
        dlg = _CreateCustomTemplateDialog(self.merge_model.user_templates_path, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._refresh_merge_dates_and_combos()
            QMessageBox.information(self, "模板已保存", f"自定义合拍模板「{dlg.created_name}」已保存并加入模板库！")

    def _on_merge_local_auto_plan(self):
        pdate = str(self.cmb_merge_pdate.currentData() or today_date_str())
        ready_p = self.person_model.list_ready_person_videos(pdate)
        res = self.merge_model.auto_plan_tasks_local(self.viral_lib, ready_p, date_str=self._cur_merge_date())
        self._refresh_merge_table()
        if not res.get("ok"):
            QMessageBox.information(self, "提示", res.get("message", ""))
            return
        dist = ", ".join(f"{k}:{v}次" for k, v in (res.get("person_distribution") or {}).items())
        warn_s = ("\n\n⚠️ 注意：\n" + "\n".join(res["warnings"][:6])) if res.get("warnings") else ""
        QMessageBox.information(
            self, "本地一键智能配对完成",
            f"已为 {res['planned']} 条合拍任务自动配对原视频、均衡分配当日人物、匹配模板与卡片预设。\n"
            f"人物分配统计：{dist or '无'}{warn_s}",
        )

    def _on_trigger_ai_merge_plan(self):
        if not self.agy_runner:
            QMessageBox.warning(self, "提示", "Antigravity CLI 运行器未初始化。")
            return
        ds = self._cur_merge_date()
        pdate = str(self.cmb_merge_pdate.currentData() or ds)
        proj = self.merge_model.load_project(ds)
        if not proj.get("tasks"):
            QMessageBox.information(self, "提示", "请先粘贴或新增标题与电话任务清单。")
            return
        from services.agy_stage_prompts import build_stage_prompt
        prompt = build_stage_prompt(
            STAGE_DUET_PLAN_AND_CARDS,
            {
                "date": ds,
                "person_date": pdate,
                "task_count": len(proj["tasks"]),
            },
        )
        self.agy_runner.enqueue_job(
            stage=STAGE_DUET_PLAN_AND_CARDS,
            project_name=f"合拍编排_{ds}",
            prompt=prompt,
        )
        QMessageBox.information(
            self, "已加入 AI 队列",
            f"已向顶部全局 AI 队列派发「合拍智能配对 + 图鉴设计卡片」（共 {len(proj['tasks'])} 条），"
            f"AI 完成后将自动刷新预览列表供你确认导出！",
        )

    def _sync_merge_export_opts(self):
        self._merge_proj["loop_mode"] = str(self.cmb_loop_mode.currentData() or "pingpong")
        self._merge_proj["short_phone_rule"] = str(self.cmb_short_phone.currentData() or "adaptive_55")
        self._merge_proj["encoder"] = str(self.cmb_encoder.currentData() or "auto")
        self._merge_proj["concurrency"] = int(self.spn_conc.value())
        self.merge_model.save_project(self._merge_proj, self._cur_merge_date())

    def _on_merge_export_all(self):
        self._sync_merge_export_opts()
        ds = self._cur_merge_date()
        self._run_bg(
            lambda prog, cancel: export_merge_project_batch(
                self.merge_model, self.viral_lib, date_str=ds,
                concurrency=self.spn_conc.value(),
                progress_cb=prog, cancel_check=cancel,
            ),
            lambda res: (
                self._refresh_merge_table(),
                self._refresh_viral_table(),
                QMessageBox.information(
                    self, "合拍批量导出完成",
                    f"共导出 {res['done']} / {res['total']} 条，失败 {res['failed']} 条。\n输出目录：{res.get('output_dir', '')}"
                    + ("\n\n失败明细：\n" + "\n".join(res["errors"][:5]) if res["errors"] else ""),
                ),
            ),
            "正在并发渲染合拍成片...",
        )

    def _on_merge_export_selected(self):
        t = self._selected_merge_task()
        if not t:
            QMessageBox.information(self, "提示", "请先选中一条合拍任务。")
            return
        self._sync_merge_export_opts()
        ds = self._cur_merge_date()
        self._run_bg(
            lambda prog, cancel: export_merge_project_batch(
                self.merge_model, self.viral_lib, date_str=ds,
                task_ids=[t["task_id"]], concurrency=1,
                progress_cb=prog, cancel_check=cancel,
            ),
            lambda res: (
                self._refresh_merge_table(),
                QMessageBox.information(
                    self, "导出结果",
                    f"完成 {res['done']} / 1 条。" + (f"\n文件：{res['outputs'][0]}" if res["outputs"] else f"\n错误：{res['errors']}"),
                ),
            ),
            f"正在导出 {t.get('output_name')}...",
        )

    def _on_open_merge_output_dir(self):
        out_d = Path(str(getattr(self, "_merge_proj", {}).get("output_dir") or self.merge_model.default_output_dir(self._cur_merge_date())))
        out_d.mkdir(parents=True, exist_ok=True)
        self._open_local_path(out_d)

    @staticmethod
    def _open_local_path(path: str | Path):
        p = Path(str(path))
        if p.is_dir() or p.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p.resolve())))
        else:
            p.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p.resolve())))
