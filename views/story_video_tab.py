# -*- coding: utf-8 -*-
"""
🎬 故事视频 (RunningHub) 模块

支持：
1. 指定故事任务根目录，自动扫描导入 `01_xxx / 02_xxx` 故事项目及分镜子文件夹（同时兼容直接选单项目参考目录）。
2. 预留表格复制导入（导入「任务文件夹名 + 故事大纲」自动在根目录建壳生成 story_outline.txt）。
3. 可视化查看每个分镜的多图素材（严格按 @图片1..@图片9 顺序渲染缩略图）及完整提示词，支持编辑保存提示词与时长。
4. 实时检测分镜 MP4 视频是否已完成；删除不满意视频后刷新（或自动）立即回退为「待生成」并仅导出/重跑未完成片段。
5. 一键 FFmpeg 合并已完成分段视频为完整故事视频。
6. 独立 RunningHub（仅国际站 www.runninghub.ai/runow/）全局托管面板：支持单浏览器顺序队列与多开浏览器均衡分配、实时状态回传、自动下载归位，与 Google Flow 浏览器彻底隔离。
"""

import json
import logging
import os
import time
from pathlib import Path

from PyQt6.QtCore import QFileSystemWatcher, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QDesktopServices, QGuiApplication, QImage, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from models.story_project_model import (
    COMPLETED_ARCHIVE_DIRNAME,
    DEFAULT_FLOW_STORY_MODE,
    DEFAULT_FLOW_STORY_MODEL,
    DEFAULT_FLOW_STORY_RATIO,
    DEFAULT_FLOW_STORY_RESOLUTION,
    DEFAULT_RH_MODE,
    DEFAULT_RH_MODEL,
    DEFAULT_RH_RATIO,
    DEFAULT_RH_RESOLUTION,
    FLOW_STORY_MODES,
    FLOW_STORY_MODELS,
    MIN_VALID_VIDEO_BYTES,
    FLOW_STORY_RATIOS,
    FLOW_STORY_RESOLUTIONS,
    HELPER_DIR_NAMES,
    RUNNINGHUB_INTL_ORIGIN,
    RUNNINGHUB_MODES,
    RUNNINGHUB_MODELS,
    RUNNINGHUB_RATIOS,
    RUNNINGHUB_RESOLUTIONS,
    RUNNINGHUB_RUNOW_URL,
    MUSE_DEFAULT_DURATION,
    MUSE_MAX_DURATION,
    MUSE_MAX_REF_IMAGES,
    MUSE_MIN_DURATION,
    DOLA_DEFAULT_DURATION,
    DOLA_DEFAULT_MODE,
    DOLA_MAX_DURATION,
    DOLA_MAX_REF_IMAGES,
    DOLA_MIN_DURATION,
    DOLA_URL,
    PIXVERSE_DEFAULT_DURATION,
    PIXVERSE_DEFAULT_MODE,
    PIXVERSE_MAX_REF_IMAGES,
    PIXVERSE_URL,
    STORY_PLATFORM_COLAB_H3,
    STORY_PLATFORM_DOLA,
    STORY_PLATFORM_FLOW,
    STORY_PLATFORM_MUSE,
    STORY_PLATFORM_PIXVERSE,
    STORY_PLATFORM_RUNNINGHUB,
    COLAB_MODE_FL2VA,
    COLAB_MODE_R2VA,
    DEFAULT_COLAB_H3_MODE,
    allocate_flow_story_tasks_by_points,
    add_segment_ref_images,
    build_dola_tasks_payload,
    build_muse_tasks_payload,
    build_pixverse_tasks_payload,
    build_runninghub_tasks_payload,
    build_single_segment_runninghub_payload,
    build_single_segment_story_payload,
    clamp_duration,
    colab_mode_short_label,
    collect_story_merged_videos_by_date,
    detect_muse_safety_hits,
    find_latest_merged_video,
    flow_mode_short_label,
    flow_model_short_label,
    flow_points_for_duration,
    format_muse_safety_warning,
    import_story_outlines_from_tsv,
    is_flow_omni_1_2,
    load_project_meta,
    move_segment_ref_image,
    normalize_colab_h3_mode,
    normalize_flow_story_mode,
    normalize_story_platform,
    remove_segment_ref_image,
    replace_segment_ref_image,
    sanitize_filename_part,
    save_project_meta,
    save_segment_prompt,
    save_story_outline,
    scan_story_project,
    scan_story_root,
    set_story_segment_engine,
    strip_ref_prefix,
)
from models.story_edit_notes import (
    SEGMENT_TAG_COLOR_MAP,
    batch_set_projects_bgm_mode,
    get_asset_note,
    get_final_review_state,
    get_project_review_summary,
    get_segment_note_state,
    load_project_edit_notes,
    mark_project_segment_reworked,
    normalize_bgm_config,
    save_project_edit_notes,
    save_project_final_review,
    set_segment_note,
)
from services.archive_helper import move_folder_to_completed, release_watcher_paths_under
from services.story_video_service import (
    StoryVideoDownloadThread,
    StoryVideoMergeThread,
    adopt_downloaded_videos_for_project,
    adopt_downloaded_videos_for_projects,
)
from services.theme_manager import ThemeManager
from views.story_asset_review_dialog import StoryAssetReviewDialog
from views.story_edit_rules_dialog import StoryGlobalEditRulesDialog
from views.story_review_widget import StoryReviewWidget
from views.table_delegates import bulk_table_update
from views.ui_widgets import CollapsibleLogDrawer, CompactPaneHeader

logger = logging.getLogger(__name__)

GREEN, RED, YELLOW, BLUE, GRAY = "#DCFCE7", "#FEE2E2", "#FEF9C3", "#DBEAFE", "#F3F4F6"
STORY_TASK_MAX_REOPEN_RETRIES = 1
STORY_TASK_MAX_CONSECUTIVE_FAILS = STORY_TASK_MAX_REOPEN_RETRIES + 1
STORY_SKIPPED_STATUSES = ("已跳过(重试失败)", "已跳过(重开超时)", "熔断(连败3次)", "提示词受限")


def _load_pixmap_scaled(img_path: str, max_w: int = 112, max_h: int = 112) -> QPixmap:
    """Loads scaled image through shared LRU thumbnail cache."""
    from services.thumb_cache import load_scaled_pixmap_cached

    return load_scaled_pixmap_cached(img_path, max_w=max_w, max_h=max_h)


class StoryOutlineImportDialog(QDialog):
    """表格复制导入大纲建壳弹窗：在故事根目录下批量创建 `01_任务名/` + `story_outline.txt`."""

    def __init__(self, root_dir: Path, parent=None):
        super().__init__(parent)
        self.root_dir = Path(root_dir)
        self.created_items = []
        self.setWindowTitle("📋 表格复制导入故事大纲（预留 AI 任务建壳）")
        self.resize(740, 520)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        hint = QLabel(
            f"目标根目录：<b>{self.root_dir}</b><br>"
            "请从 Excel / Google 表格直接复制多行粘贴到下方（制表符分隔）：<br>"
            "• 推荐列格式：<code>序号 | 任务文件夹名称 | 故事大纲 | 语言(可选) | 默认配置备注(可选)</code><br>"
            "• 简版列格式：<code>任务文件夹名称 | 故事大纲</code>（自动按 01、02… 顺延编号）<br>"
            "导入后会自动创建对应文件夹与 <code>story_outline.txt</code>，后续 AI 或您放入分镜子文件夹即可识别。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("background-color: #EFF6FF; border: 1px solid #BFDBFE; border-radius: 6px; padding: 10px; color: #1E3A8A;")
        lay.addWidget(hint)

        self.txt_tsv = QTextEdit()
        self.txt_tsv.setPlaceholderText(
            "示例（可直接整行粘贴，含表头也会自动跳过）：\n"
            "序号\t任务文件夹名称\t故事大纲\t语言\n"
            "01\t井中求雨奇迹\t农庄干旱久旱不雨，夫妻虔诚祈祷，反派投火把入枯井打赌，深夜雷雨奇观满井。\t葡语\n"
            "02\t烘焙工坊的生日蛋糕\t女孩凌晨准备惊喜蛋糕，意外打翻原料后重整旗鼓做出完美蛋糕。\t葡语"
        )
        lay.addWidget(self.txt_tsv, stretch=1)

        btn_row = QHBoxLayout()
        btn_paste = QPushButton("📋 从剪贴板粘贴")
        btn_paste.clicked.connect(self._paste_clipboard)
        btn_row.addWidget(btn_paste)
        btn_row.addStretch()
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)
        btn_ok = QPushButton("✅ 导入并创建故事文件夹")
        btn_ok.setStyleSheet("background-color: #2563EB; color: white; font-weight: bold; padding: 7px 16px; border-radius: 4px;")
        btn_ok.clicked.connect(self._do_import)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)

    def _paste_clipboard(self):
        cb = QGuiApplication.clipboard()
        if cb:
            self.txt_tsv.setPlainText(cb.text() or "")

    def _do_import(self):
        raw = self.txt_tsv.toPlainText().strip()
        if not raw:
            QMessageBox.warning(self, "提示", "请先粘贴表格内容。")
            return
        self.created_items = import_story_outlines_from_tsv(self.root_dir, raw)
        if not self.created_items:
            QMessageBox.warning(self, "提示", "未解析到有效的任务行。")
            return
        self.accept()


class StoryOutlineEditDialog(QDialog):
    """查看或编辑故事大纲 (story_outline.txt)。"""

    def __init__(self, project_name: str, outline_text: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"📝 故事大纲 — {project_name}")
        self.resize(620, 420)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"项目：{project_name}（保存为 story_outline.txt）"))
        self.txt_outline = QTextEdit()
        self.txt_outline.setPlainText(outline_text or "")
        lay.addWidget(self.txt_outline, stretch=1)
        row = QHBoxLayout()
        row.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        b_save = QPushButton("💾 保存大纲")
        b_save.setStyleSheet("background-color: #16A34A; color: white; font-weight: bold; padding: 6px 14px; border-radius: 4px;")
        b_save.clicked.connect(self.accept)
        row.addWidget(b_cancel)
        row.addWidget(b_save)
        lay.addLayout(row)


class StoryDualWaveConfigDialog(QDialog):
    """故事视频双引擎「🌐 单窗并发」配置弹窗（支持分别指定 H3/Flow 分组、最大同时在线浏览器数及 Flow 单号最大分配积分）。"""

    def __init__(
        self,
        groups: list[str],
        checked_count: int,
        total_count: int,
        *,
        rh_pending_count: int = 0,
        flow_pending_count: int = 0,
        colab_pending_count: int = 0,
        pending_dola: int = 0,
        pending_pixverse: int = 0,
        pending_muse: int = 0,
        default_rh_group: str = "__ALL__",
        default_rh_only_checked: bool = False,
        default_flow_group: str = "__ALL__",
        default_flow_only_checked: bool = False,
        default_dola_group: str = "__ALL__",
        default_dola_only_checked: bool = False,
        default_pixverse_group: str = "__ALL__",
        default_pixverse_only_checked: bool = False,
        default_muse_group: str = "Muse分组",
        default_muse_only_checked: bool = False,
        default_muse_exec_mode: str = "direct",
        default_wave_size: int = 10,
        default_flow_wave_size: int = 3,
        default_dola_wave_size: int = 4,
        default_pixverse_wave_size: int = 6,
        default_muse_wave_size: int = 3,
        default_flow_max_points: int = 50,
        default_flow_allow_pro_fallback: bool = True,
        default_timeout: int = 60,
        default_auto_close: bool = True,
        default_all_projects: bool = True,
        group_counts: dict[str, int] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._total_count = int(total_count or 0)
        self._checked_count = int(checked_count or 0)
        self._group_counts = dict(group_counts or {})
        self.save_only = False
        self.setWindowTitle("🌐 故事视频多引擎 · 单窗动态并发调度")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        colab_tail = f" · ☁️ Colab H3 {colab_pending_count} 段" if colab_pending_count > 0 else ""
        rh_tail = f" · ⚡ RH(兼容) {rh_pending_count} 段" if rh_pending_count > 0 else ""
        tip = QLabel(
            f"当前待生成：🎨 Muse {pending_muse} 段 · 🌊 Flow {flow_pending_count} 段 · "
            f"🌱 Dola {pending_dola} 段 · 🎞️ PixVerse {pending_pixverse} 段{colab_tail}{rh_tail}\n"
            "单窗动态并发模式：下方数字为「最大同时在线浏览器数」（非整组绑定）。Muse 单号将连续逐条直存目标路径直到耗尽额度，随后自动冷却并换下个 Muse 账号顶上；"
            "任意引擎单窗完成、未登录、冷却或积分不足时立即单独关闭并补开下一个，各引擎通道并发互不干扰。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet(
            "font-size: 12px; color: #3E2723; background: #FFF8EB; padding: 8px; border-radius: 6px; border: 1px solid #E6CCB2;"
        )
        lay.addWidget(tip)

        self._dock_lbl = None
        self.combo_dock_mode = None
        try:
            from services.browser_dock_manager import get_browser_dock_manager

            _dock = get_browser_dock_manager()
            if _dock is not None:
                dock_row = QHBoxLayout()
                dock_row.setSpacing(6)
                self._dock_lbl = QLabel("")
                self._dock_lbl.setWordWrap(True)
                self._dock_lbl.setStyleSheet(
                    "font-size: 11px; color: #0F766E; background: #F0FDFA; padding: 6px 8px; "
                    "border-radius: 5px; border: 1px solid #99F6E4;"
                )
                dock_row.addWidget(self._dock_lbl, stretch=1)

                self.combo_dock_mode = QComboBox()
                self.combo_dock_mode.setToolTip(
                    "实时切换全软件共享浏览器固定工位上限（支持与全局托管 / 全自动生图同时运行，各自占独立空位互不抢格）"
                )
                from services.browser_dock_manager import list_dock_modes
                for _spec in list_dock_modes():
                    self.combo_dock_mode.addItem(f"{_spec['label']} (上限{_spec['max_slots']})", _spec["key"])
                self.combo_dock_mode.addItem("暂停固定工位 (不限并发)", "disabled")
                init_dm = "disabled" if not _dock.enabled else str(_dock.mode or "right_4")
                dm_idx = self.combo_dock_mode.findData(init_dm)
                if dm_idx >= 0:
                    self.combo_dock_mode.setCurrentIndex(dm_idx)
                self.combo_dock_mode.currentIndexChanged.connect(self._on_dock_mode_changed)
                dock_row.addWidget(self.combo_dock_mode, stretch=0)
                lay.addLayout(dock_row)
                self._refresh_dock_banner()
        except Exception:
            pass

        form = QGridLayout()
        form.setSpacing(8)

        form.addWidget(QLabel("任务范围："), 0, 0)
        self.combo_scope = QComboBox()
        self.combo_scope.addItem("📚 所有勾选的故事项目", True)
        self.combo_scope.addItem("📌 仅当前选中的单个项目", False)
        self.combo_scope.setCurrentIndex(0 if default_all_projects else 1)
        form.addWidget(self.combo_scope, 0, 1)

        form.addWidget(QLabel("执行引擎范围："), 1, 0)
        self.combo_engine_scope = QComboBox()
        self.combo_engine_scope.addItem("🚀 全引擎并发（Muse + Flow + Dola + PixVerse [+RH]）", "all")
        self.combo_engine_scope.addItem("🎨 仅生成 Muse (10~30s · 连续刷到耗尽自动换号)", STORY_PLATFORM_MUSE)
        self.combo_engine_scope.addItem("🌊 仅生成口播/剧情 (Google Flow · 首尾帧/素材)", STORY_PLATFORM_FLOW)
        self.combo_engine_scope.addItem("🌱 仅生成 Dola (Seedance 2.0 · 7天1次)", STORY_PLATFORM_DOLA)
        self.combo_engine_scope.addItem("🎞️ 仅生成 PixVerse (V6 参考模式 · 4s/30分)", STORY_PLATFORM_PIXVERSE)
        self.combo_engine_scope.addItem("⚡ 仅 RunningHub H3（已停用/历史兼容）", STORY_PLATFORM_RUNNINGHUB)
        form.addWidget(self.combo_engine_scope, 1, 1)

        def _make_pool_combo(def_group: str, def_checked: bool) -> QComboBox:
            cb = QComboBox()
            cb.addItem(f"全部启用分身（共 {self._total_count} 个）", "__ALL__")
            if self._checked_count > 0:
                cb.addItem(f"☑️ 仅浏览器管理中已勾选的分身（{self._checked_count} 个）", "__CHECKED__")
            for g in groups or []:
                cnt = self._group_counts.get(g)
                lbl = f"📁 分组：{g}（{cnt} 个）" if cnt is not None else f"📁 分组：{g}"
                cb.addItem(lbl, f"GRP::{g}")
            if def_checked and self._checked_count > 0:
                idx = cb.findData("__CHECKED__")
            elif def_group and def_group != "__ALL__":
                idx = cb.findData(f"GRP::{def_group}")
            else:
                idx = 0
            if idx >= 0:
                cb.setCurrentIndex(idx)
            return cb

        form.addWidget(QLabel("🎨 Muse 执行分组："), 2, 0)
        self.combo_muse_pool = _make_pool_combo(default_muse_group, default_muse_only_checked)
        form.addWidget(self.combo_muse_pool, 2, 1)

        form.addWidget(QLabel("🌊 Flow 执行分组："), 3, 0)
        self.combo_flow_pool = _make_pool_combo(default_flow_group, default_flow_only_checked)
        form.addWidget(self.combo_flow_pool, 3, 1)

        form.addWidget(QLabel("🌱 Dola 执行分组："), 4, 0)
        self.combo_dola_pool = _make_pool_combo(default_dola_group, default_dola_only_checked)
        form.addWidget(self.combo_dola_pool, 4, 1)

        form.addWidget(QLabel("🎞️ PixVerse 执行分组："), 5, 0)
        self.combo_pixverse_pool = _make_pool_combo(default_pixverse_group, default_pixverse_only_checked)
        form.addWidget(self.combo_pixverse_pool, 5, 1)

        form.addWidget(QLabel("⚡ RH 执行分组(兼容)："), 6, 0)
        self.combo_rh_pool = _make_pool_combo(default_rh_group, default_rh_only_checked)
        form.addWidget(self.combo_rh_pool, 6, 1)

        form.addWidget(QLabel("🎨 Muse 最大同时在线："), 7, 0)
        self.spin_muse_wave_size = QSpinBox()
        self.spin_muse_wave_size.setRange(1, 20)
        self.spin_muse_wave_size.setValue(max(1, min(20, int(default_muse_wave_size or 3))))
        self.spin_muse_wave_size.setSuffix(" 个浏览器")
        self.spin_muse_wave_size.setToolTip("Muse 智能体单窗动态并发上限；每号串行连续跑完一条接下一条直到耗尽额度，自动冷却 24h 并换下个账号")
        form.addWidget(self.spin_muse_wave_size, 7, 1)

        form.addWidget(QLabel("🌊 Flow 最大同时在线："), 8, 0)
        self.spin_flow_wave_size = QSpinBox()
        self.spin_flow_wave_size.setRange(1, 20)
        self.spin_flow_wave_size.setValue(max(1, min(20, int(default_flow_wave_size or 3))))
        self.spin_flow_wave_size.setSuffix(" 个浏览器")
        self.spin_flow_wave_size.setToolTip(
            "Google Flow 最大同时在线浏览器数（非整组绑定）：每个浏览器独立完成即关即补；同时上传吃内存与网络，建议设 2~4 个"
        )
        form.addWidget(self.spin_flow_wave_size, 8, 1)

        form.addWidget(QLabel("🌱 Dola 最大同时在线："), 9, 0)
        self.spin_dola_wave_size = QSpinBox()
        self.spin_dola_wave_size.setRange(1, 20)
        self.spin_dola_wave_size.setValue(max(1, min(20, int(default_dola_wave_size or 4))))
        self.spin_dola_wave_size.setSuffix(" 个浏览器")
        self.spin_dola_wave_size.setToolTip("Dola Seedance 2.0 单窗动态并发上限；每号仅 1 次/7天，审片拦截不消耗冷却")
        form.addWidget(self.spin_dola_wave_size, 9, 1)

        form.addWidget(QLabel("🎞️ PixVerse 最大同时在线："), 10, 0)
        self.spin_pixverse_wave_size = QSpinBox()
        self.spin_pixverse_wave_size.setRange(1, 30)
        self.spin_pixverse_wave_size.setValue(max(1, min(30, int(default_pixverse_wave_size or 6))))
        self.spin_pixverse_wave_size.setSuffix(" 个浏览器")
        self.spin_pixverse_wave_size.setToolTip("PixVerse V6 参考模式单窗动态并发上限；每天签到领 30 分生成 1 条 540P·4s")
        form.addWidget(self.spin_pixverse_wave_size, 10, 1)

        form.addWidget(QLabel("⚡ RH(兼容) 最大同时在线："), 11, 0)
        self.spin_rh_wave_size = QSpinBox()
        self.spin_rh_wave_size.setRange(1, 50)
        self.spin_rh_wave_size.setValue(max(1, min(50, int(default_wave_size or 10))))
        self.spin_rh_wave_size.setSuffix(" 个浏览器")
        self.spin_rh_wave_size.setToolTip(
            "RunningHub H3（历史兼容）最大同时在线浏览器数"
        )
        self.spin_wave_size = self.spin_rh_wave_size  # 兼容旧属性名
        form.addWidget(self.spin_rh_wave_size, 11, 1)

        form.addWidget(QLabel("🌊 Flow 单号每轮上限："), 12, 0)
        self.spin_flow_max_points = QSpinBox()
        self.spin_flow_max_points.setRange(0, 10000)
        self.spin_flow_max_points.setSingleStep(10)
        self.spin_flow_max_points.setSpecialValueText("不限制（按号全部剩余积分）")
        self.spin_flow_max_points.setSuffix(" 分/号")
        self.spin_flow_max_points.setValue(
            max(0, min(10000, int(default_flow_max_points if default_flow_max_points is not None else 50)))
        )
        self.spin_flow_max_points.setToolTip(
            "限制单个 Flow 账号每轮最多分配消耗的积分（默认 50 分）：优先用完普通免费号每日 50 积分，避免把 Pro 高积分号一次榨干；0=不限"
        )
        form.addWidget(self.spin_flow_max_points, 12, 1)

        self.chk_flow_pro_fallback = QCheckBox(
            "普通号首轮用尽后，任务仍不够时允许高积分号(Pro)按每轮上限继续补刀"
        )
        self.chk_flow_pro_fallback.setChecked(bool(default_flow_allow_pro_fallback))
        self.chk_flow_pro_fallback.setToolTip(
            "勾选：所有普通免费号用完首轮后若仍有剩余口播任务，再从兜底池按单轮上限轮流调用高积分(Pro)号；取消则每个号最多只跑 1 轮。"
        )
        form.addWidget(self.chk_flow_pro_fallback, 13, 0, 1, 2)

        form.addWidget(QLabel("等待上线超时："), 14, 0)
        self.spin_timeout = QSpinBox()
        self.spin_timeout.setRange(10, 300)
        self.spin_timeout.setValue(max(10, min(300, int(default_timeout or 60))))
        self.spin_timeout.setSuffix(" 秒")
        form.addWidget(self.spin_timeout, 14, 1)

        self.chk_auto_close = QCheckBox("单个浏览器完成或异常后立即关闭该窗口（并自动开启下一个分身补位）")
        self.chk_auto_close.setChecked(bool(default_auto_close))
        form.addWidget(self.chk_auto_close, 15, 0, 1, 2)

        form.addWidget(QLabel("🎨 Muse 执行模式："), 16, 0)
        self.combo_muse_exec_mode = QComboBox()
        self.combo_muse_exec_mode.addItem("⚡ 直连等待下载（原模式）", "direct")
        self.combo_muse_exec_mode.addItem("🚀 极速快派·云端交片（单号单发 + 极简表）", "fast_async")
        init_m_mode = "fast_async" if str(default_muse_exec_mode or "").strip().lower() == "fast_async" else "direct"
        m_idx = self.combo_muse_exec_mode.findData(init_m_mode)
        if m_idx >= 0:
            self.combo_muse_exec_mode.setCurrentIndex(m_idx)
        form.addWidget(self.combo_muse_exec_mode, 16, 1)
        lay.addLayout(form)

        row = QHBoxLayout()
        row.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        b_save = QPushButton("💾 仅保存参数")
        b_save.setToolTip("立即保存当前修改的多引擎单窗并发参数，暂不启动浏览器")
        b_save.setStyleSheet("background: #475569; color: white; font-weight: bold; padding: 6px 12px; border-radius: 5px; border: none;")
        b_save.clicked.connect(self._on_save_only)
        b_go = QPushButton("🚀 启动多引擎单窗并发")
        b_go.setStyleSheet("background: #0D9488; color: white; font-weight: bold; padding: 6px 16px; border-radius: 5px; border: none;")
        b_go.clicked.connect(self._on_start_run)
        row.addWidget(b_cancel)
        row.addWidget(b_save)
        row.addWidget(b_go)
        lay.addLayout(row)

    def _resolve_main_window(self):
        p = self.parent()
        while p is not None:
            if hasattr(p, "_switch_browser_dock_mode") or hasattr(p, "config_manager"):
                return p
            p = p.parent() if callable(getattr(p, "parent", None)) else None
        return None

    def _on_dock_mode_changed(self):
        if self.combo_dock_mode is None:
            return
        choice = str(self.combo_dock_mode.currentData() or "right_4")
        try:
            from services.browser_dock_manager import get_browser_dock_manager

            dock = get_browser_dock_manager()
            mw = self._resolve_main_window()
            if mw is not None and callable(getattr(mw, "_switch_browser_dock_mode", None)):
                if choice == "disabled":
                    mw._switch_browser_dock_mode(dock.mode if dock else "right_4", enabled=False)
                else:
                    mw._switch_browser_dock_mode(choice, enabled=True)
            elif dock is not None:
                if choice == "disabled":
                    dock.configure(enabled=False)
                else:
                    dock.configure(enabled=True, mode=choice)
        except Exception:
            pass
        self._refresh_dock_banner()

    def _refresh_dock_banner(self):
        if self._dock_lbl is None:
            return
        try:
            from services.browser_dock_manager import get_browser_dock_manager

            dock = get_browser_dock_manager()
            if dock is None:
                return
            snap = dock.snapshot()
            if not snap.get("enabled"):
                self._dock_lbl.setText("🪟 全局固定工位已暂停 · 不限制全软件同时打开浏览器总数")
                self._dock_lbl.setStyleSheet(
                    "font-size: 11px; color: #475569; background: #F1F5F9; padding: 6px 8px; "
                    "border-radius: 5px; border: 1px solid #CBD5E1;"
                )
                return
            from services.browser_dock_manager import get_dock_mode_spec
            _mspec = get_dock_mode_spec(snap.get("mode"))
            dm_name = f"{_mspec['label']}（{_mspec['desc']}）"
            used = int(snap.get("used_slots") or 0)
            cap = int(snap.get("max_slots") or 4)
            free = int(snap.get("free_slots") or 0)
            zoom = int(snap.get("zoom_pct") or 50)
            usage = dock.describe_usage() if hasattr(dock, "describe_usage") else ""
            usage_part = f" [{usage}]" if used > 0 and usage and usage != "空闲" else ""
            tail = " · 启动后自动占剩余空位，不抢其他模块格子" if used > 0 and free > 0 else (
                " · 当前已满，启动后自动排队等任一窗口释放即补位" if free <= 0 else ""
            )
            self._dock_lbl.setText(
                f"🪟 {dm_name} · 已用 {used}/{cap}{usage_part} · 剩余 {free} 空位 · 缩放 {zoom}%{tail}"
            )
            if free <= 0:
                self._dock_lbl.setStyleSheet(
                    "font-size: 11px; color: #9A3412; background: #FFF7ED; padding: 6px 8px; "
                    "border-radius: 5px; border: 1px solid #FDBA74;"
                )
            else:
                self._dock_lbl.setStyleSheet(
                    "font-size: 11px; color: #0F766E; background: #F0FDFA; padding: 6px 8px; "
                    "border-radius: 5px; border: 1px solid #99F6E4;"
                )
        except Exception:
            pass

    def _on_save_only(self):
        self.save_only = True
        self.accept()

    def _on_start_run(self):
        self.save_only = False
        self.accept()

    @staticmethod
    def _decode_pool_token(token) -> tuple[str, bool]:
        s = str(token or "__ALL__")
        if s == "__CHECKED__":
            return "__ALL__", True
        if s.startswith("GRP::"):
            return s[5:], False
        return "__ALL__", False

    def values(self) -> dict:
        self.spin_rh_wave_size.interpretText()
        self.spin_flow_wave_size.interpretText()
        self.spin_dola_wave_size.interpretText()
        self.spin_pixverse_wave_size.interpretText()
        self.spin_muse_wave_size.interpretText()
        self.spin_flow_max_points.interpretText()
        self.spin_timeout.interpretText()
        rh_g, rh_chk = self._decode_pool_token(self.combo_rh_pool.currentData())
        fl_g, fl_chk = self._decode_pool_token(self.combo_flow_pool.currentData())
        dl_g, dl_chk = self._decode_pool_token(self.combo_dola_pool.currentData())
        px_g, px_chk = self._decode_pool_token(self.combo_pixverse_pool.currentData())
        ms_g, ms_chk = self._decode_pool_token(self.combo_muse_pool.currentData())
        rh_ws = int(self.spin_rh_wave_size.value())
        fl_ws = int(self.spin_flow_wave_size.value())
        dl_ws = int(self.spin_dola_wave_size.value())
        px_ws = int(self.spin_pixverse_wave_size.value())
        ms_ws = int(self.spin_muse_wave_size.value())
        return {
            "all_projects": bool(self.combo_scope.currentData()),
            "engine_scope": str(self.combo_engine_scope.currentData() or "all"),
            "rh_group_name": str(rh_g),
            "rh_only_checked": bool(rh_chk),
            "flow_group_name": str(fl_g),
            "flow_only_checked": bool(fl_chk),
            "dola_group_name": str(dl_g),
            "dola_only_checked": bool(dl_chk),
            "pixverse_group_name": str(px_g),
            "pixverse_only_checked": bool(px_chk),
            "muse_group_name": str(ms_g),
            "muse_only_checked": bool(ms_chk),
            "wave_size": rh_ws,
            "rh_wave_size": rh_ws,
            "flow_wave_size": fl_ws,
            "dola_wave_size": dl_ws,
            "pixverse_wave_size": px_ws,
            "muse_wave_size": ms_ws,
            "muse_exec_mode": str(self.combo_muse_exec_mode.currentData() or "direct"),
            "flow_max_points": int(self.spin_flow_max_points.value()),
            "flow_allow_pro_fallback": bool(self.chk_flow_pro_fallback.isChecked()),
            "connect_timeout_sec": int(self.spin_timeout.value()),
            "auto_close_wave": bool(self.chk_auto_close.isChecked()),
            "save_only": bool(self.save_only),
        }


class StoryVideoTabWidget(QWidget):
    """RunningHub (www.runninghub.ai/runow/) Story Short-Video Manager & Hosted Runner."""

    story_projects_reloaded = pyqtSignal(list)

    def __init__(self, plugin_server, config_manager, main_window=None, parent=None, *, agy_runner=None):
        super().__init__(parent)
        self.plugin_server = plugin_server
        self.cm = config_manager
        self.config_manager = config_manager
        self.mw = main_window
        self.agy_runner = agy_runner or getattr(main_window, "agy_runner", None)

        self.projects = []
        self.current_project = None
        self.current_segment_index = -1

        # RunningHub / Dola / PixVerse 托管调度状态（按平台独立提交锁，防止 Dola 上传阻塞 PixVerse 派单）
        self.rh_tasks = []            # list[dict] 任务队列
        self.rh_plan = {}             # cid -> {"cid", "iid", "email", "who", "task_ids": []}
        self.rh_running = False
        self._story_submitting_batches: dict[str, str] = {}
        self._story_submit_deadlines: dict[str, float] = {}
        self._rh_submit_watchdog = QTimer(self)
        self._rh_submit_watchdog.setSingleShot(True)
        self._rh_submit_watchdog.timeout.connect(self._on_rh_submit_watchdog_timeout)
        self.rh_active_threads = []   # active StoryVideoDownloadThread refs
        self._rh_manual_dl_meta: dict[str, dict] = {}
        self.rh_merge_thread = None
        self._rh_refresh_pending = False
        self._copied_seg_names = set()
        self._rh_used_cids = set()
        self._rh_not_logged_in_cids = set()
        self._rh_pending_closes = {}
        import uuid as _uuid_init
        self._manual_lease_owner_id = f"story_manual_{_uuid_init.uuid4().hex[:8]}"
        self._rh_close_timer = QTimer(self)
        self._rh_close_timer.setInterval(400)
        self._rh_close_timer.timeout.connect(self._poll_rh_closes)
        self._rh_cruise_timer = QTimer(self)
        self._rh_cruise_timer.setSingleShot(True)
        self._rh_cruise_timer.timeout.connect(self._rh_cruise_step)
        self._rh_cruise_wait_timer = QTimer(self)
        self._rh_cruise_wait_timer.setInterval(1000)
        self._rh_cruise_wait_timer.timeout.connect(self._rh_cruise_wait_tick)
        self._rh_cruise_active = False
        self._rh_cruise_loop = False
        self._rh_cruise_manual = False
        self._rh_cruise_queue = []
        self._rh_cruise_total_in_round = 0
        self._rh_cruise_round_num = 0
        self._rh_cruise_wait_remaining = 0
        self._rh_cruise_next_deadline = 0.0
        self._rh_cruise_round_finished_at = 0.0

        # 多平台分批启停浏览器波次调度状态（支持 Muse / Dola / PixVerse / Flow / RH 多调度器并发同时运行）
        self.rh_wave_active = False
        self.rh_wave_group = "__ALL__"
        self.flow_wave_group = "__ALL__"
        self.dola_wave_group = "__ALL__"
        self.pixverse_wave_group = "__ALL__"
        self.muse_wave_group = "Muse分组"
        self._rh_wave_scheduler = None
        self._flow_wave_scheduler = None
        self._dola_wave_scheduler = None
        self._pixverse_wave_scheduler = None
        self._muse_wave_scheduler = None
        self._rh_wave_cfg = {}
        self._rh_wave_ready_cids = set()
        self._flow_wave_ready_cids = set()
        self._dola_wave_ready_cids = set()
        self._pixverse_wave_ready_cids = set()
        self._muse_wave_ready_cids = set()
        self._pixverse_used_cids = set()
        self._pixverse_not_logged_in_cids = set()
        self._dola_cooling_cids = set()
        self._dola_not_logged_in_cids = set()
        self._muse_cooling_cids = set()
        self._muse_not_logged_in_cids = set()
        self._muse_focus_baton_cid: str = ""
        self._muse_focus_baton_until: float = 0.0
        self._muse_probe_last_activate_at: dict[str, float] = {}
        self._story_wave_phases = []
        self._story_wave_current_phase = ""
        self._story_wave_total_phases = 0
        self._story_wave_active_platforms: set[str] = set()
        self._story_wave_running_plat_tasks: dict[str, bool] = {
            STORY_PLATFORM_MUSE: False,
            STORY_PLATFORM_DOLA: False,
            STORY_PLATFORM_PIXVERSE: False,
            STORY_PLATFORM_RUNNINGHUB: False,
            STORY_PLATFORM_FLOW: False,
        }
        self._story_wave_status_by_plat: dict[str, str] = {}
        self._story_flow_upload_queue = []
        self._story_flow_active_upload_cid = ""
        self._story_flow_pending_uploads = {}
        self._story_flow_points_wait_timer = QTimer(self)
        self._story_flow_points_wait_timer.setInterval(400)
        self._story_flow_points_wait_timer.timeout.connect(self._poll_flow_wave_points_ready)
        self._story_flow_points_wait_deadline = 0.0
        self._story_flow_points_last_retry_at = 0.0
        self._story_flow_points_last_log_at = 0.0
        self._story_flow_points_wave_ctx = None
        self._story_rh_wave_wait_timer = QTimer(self)
        self._story_rh_wave_wait_timer.setSingleShot(True)
        self._story_rh_wave_wait_timer.timeout.connect(self._on_rh_wave_wait_timeout)
        self._story_rh_wave_wait_ctx = None
        self._story_post_wave_points_timer = QTimer(self)
        self._story_post_wave_points_timer.setInterval(400)
        self._story_post_wave_points_timer.timeout.connect(self._poll_story_post_wave_points_refresh)
        self._story_post_wave_points_state = None

        # 任务级失败关窗重开重试（关闭原失败浏览器 → 重开同一浏览器 → 重试 1 次；仍失败则跳过）及波次补位状态
        self._story_task_fail_counts: dict[str, int] = {}
        self._story_quarantined_task_ids: set[str] = set()
        self._story_replacement_queues: dict[str, list[dict]] = {}
        self._story_replacement_platforms: dict[str, str] = {}
        self._story_replacement_probes: dict[str, dict] = {}
        self._story_retired_cids: set[str] = set()
        self._story_replacement_probe_timer = QTimer(self)
        self._story_replacement_probe_timer.setInterval(400)
        self._story_replacement_probe_timer.timeout.connect(self._poll_story_replacement_probes)
        self._story_reopen_retries: dict[str, dict] = {}
        self._story_reopen_closing_cids: set[str] = set()
        self._story_force_clean_cids: set[str] = set()
        self._story_reopen_timer = QTimer(self)
        self._story_reopen_timer.setInterval(250)
        self._story_reopen_timer.timeout.connect(self._poll_story_reopen_retries)
        self._reopen_cooldown_sec: float = 2.5
        self._reopen_close_wait_max_sec: float = 8.0
        self._last_reopen_launch_at: float = 0.0
        self._story_reopen_launch_fn = None
        self._story_reopen_close_fn = None

        # 单窗动态并发滚动池状态（以单个浏览器为独立单位，完单/异常即关即补，互不拖累）
        self._story_rolling_mode: dict[str, bool] = {
            STORY_PLATFORM_MUSE: False,
            STORY_PLATFORM_DOLA: False,
            STORY_PLATFORM_PIXVERSE: False,
            STORY_PLATFORM_RUNNINGHUB: False,
            STORY_PLATFORM_FLOW: False,
        }
        self._story_rolling_probes: dict[str, dict] = {}
        self._story_rolling_probe_timer = QTimer(self)
        self._story_rolling_probe_timer.setInterval(400)
        self._story_rolling_probe_timer.timeout.connect(self._poll_story_rolling_probes)
        self._story_rolling_retry_tasks: dict[str, list[dict]] = {
            STORY_PLATFORM_MUSE: [],
            STORY_PLATFORM_DOLA: [],
            STORY_PLATFORM_PIXVERSE: [],
            STORY_PLATFORM_RUNNINGHUB: [],
            STORY_PLATFORM_FLOW: [],
        }
        self._story_rolling_post_points: dict[str, dict] = {}
        self._story_rolling_post_points_timer = QTimer(self)
        self._story_rolling_post_points_timer.setInterval(400)
        self._story_rolling_post_points_timer.timeout.connect(self._poll_story_rolling_post_points)
        self._story_rolling_closing_cids: set[str] = set()
        self._story_rolling_cleaned_cids: set[str] = set()

        self._reloading_fs = False
        self._ignore_fs_until: float = 0.0
        self._last_story_scan_at: float = 0.0
        self._rh_refresh_dirty: bool = False
        self._fs_reload_dirty: bool = False
        self._seg_review_badge_cache: dict[int, tuple] = {}
        self._muse_sheet_rows: list[dict] = []
        self._muse_sheet_fetched_at: str = ""
        self._muse_sheet_fetch_thread = None
        self._muse_sheet_dl_thread = None
        self._muse_fast_sheet_rows: list[dict] = []
        self._muse_fast_fetched_at: str = ""
        self._muse_fast_reconcile: dict = {}
        self._muse_fast_fetch_thread = None
        self._muse_fast_skeleton_thread = None
        self._muse_fast_dl_thread = None
        self._pending_muse_fast_launch: dict | None = None
        self._muse_fast_dispatch_active: bool = False
        self._fast_dispatch_queue_by_pid: dict[str, dict] = {}
        self._muse_sheet_poll_timer = QTimer(self)
        self._muse_sheet_poll_timer.timeout.connect(self._on_muse_poll_timer_tick)
        self._last_fs_signature: tuple | None = None
        self._fs_watcher = QFileSystemWatcher(self)
        self._fs_debounce_timer = QTimer(self)
        self._fs_debounce_timer.setSingleShot(True)
        self._fs_debounce_timer.setInterval(600)
        self._fs_debounce_timer.timeout.connect(self._on_fs_reload_timeout)
        self._fs_watcher.directoryChanged.connect(self._schedule_fs_reload)
        self._fs_watcher.fileChanged.connect(self._schedule_fs_reload)

        # AI 极速剪辑实时进度 + 成品验收复审状态 + 左侧列表筛选与实时标识
        self._ai_edit_jobs_by_dir: dict[str, dict] = {}
        self._local_merging_dir: str = ""
        self._story_filter_mode: str = "all"
        from services.perf_runtime import CoalescedInvoker
        self._rh_tasks_table_coalescer = CoalescedInvoker(self._refresh_rh_tasks_table, delay_ms=150, parent=self)
        self._story_badge_timer = QTimer(self)
        self._story_badge_timer.setSingleShot(True)
        self._story_badge_timer.setInterval(150)
        self._story_badge_timer.timeout.connect(self._refresh_story_project_badges)
        self._merged_dur_cache: dict[tuple[str, int], float] = {}
        self._suppress_final_review_sync: bool = False
        self._final_review_dirty: bool = False
        self._final_review_status: str = "pending"
        self._final_review_save_timer = QTimer(self)
        self._final_review_save_timer.setSingleShot(True)
        self._final_review_save_timer.setInterval(600)
        self._final_review_save_timer.timeout.connect(self._flush_final_review_save)

        self._init_ui()
        self._load_config_into_ui()
        self._connect_agy_signals()

        if self.plugin_server:
            self.plugin_server.client_connected_signal.connect(self._schedule_rh_refresh)
            self.plugin_server.client_updated_signal.connect(self._schedule_rh_refresh)
            self.plugin_server.client_disconnected_signal.connect(self._on_rh_client_disconnected)
            self.plugin_server.rpc_response_signal.connect(self._on_rh_rpc_response)
            self.plugin_server.hosted_event_signal.connect(self._on_rh_hosted_event)

        colab_sched = self._get_colab_scheduler()
        if colab_sched is not None and hasattr(colab_sched, "node_updated"):
            try:
                colab_sched.node_updated.connect(self._schedule_rh_refresh)
            except Exception:
                pass

        if self.get_story_root_dir():
            QTimer.singleShot(300, self.reload_story_projects)
        self._refresh_rh_clients()

    def _get_colab_scheduler(self):
        mw_ref = getattr(self, "mw", None) or getattr(self, "main_window", None)
        sched = getattr(mw_ref, "colab_scheduler", None) if mw_ref is not None else None
        if sched is None:
            return None
        pool = getattr(sched, "pool", None)
        if pool is None or not callable(getattr(pool, "list_nodes", None)) or not callable(getattr(pool, "summary", None)):
            return None
        return sched

    def _open_colab_compute_tab(self) -> bool:
        mw_ref = getattr(self, "mw", None) or getattr(self, "main_window", None)
        if mw_ref is None:
            return False
        get_slot = getattr(mw_ref, "_get_tab_slot_widget", None)
        tab_w = getattr(mw_ref, "main_tab_widget", None)
        if callable(get_slot) and tab_w is not None:
            slot = get_slot("colab_compute")
            if slot is not None:
                tab_w.setCurrentWidget(slot)
                return True
        return False

    # ──────────────────────────────────────────────
    # UI 搭建
    # ──────────────────────────────────────────────
    @staticmethod
    def _btn(text: str, color: str = "#E0A96D", hover: str = "#D2904C", compact: bool = False) -> QPushButton:
        b = QPushButton(text)
        pad = "3px 8px" if compact else "5px 10px"
        fs = "11px" if compact else "12px"
        b.setStyleSheet(
            f"QPushButton {{ background-color: {color}; color: white; font-weight: bold; padding: {pad}; font-size: {fs}; border-radius: 4px; border: none; }}"
            f"QPushButton:hover {{ background-color: {hover}; }}"
            f"QPushButton:disabled {{ background-color: #9CA3AF; color: #E5E7EB; }}"
        )
        return b

    def _init_rh_gen_params_dialog(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("⚙️ 故事视频默认生成参数（RunningHub & Google Flow）")
        dlg.resize(520, 400)
        dlg.setMinimumSize(380, 320)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(14, 14, 14, 14)
        v.setSpacing(10)

        box = QGroupBox("RunningHub 默认模型与画面设置（国际站 runow）")
        grid = QGridLayout(box)
        grid.setSpacing(8)

        grid.addWidget(QLabel("默认模型："), 0, 0)
        self.combo_rh_model = QComboBox()
        self.combo_rh_model.addItems(RUNNINGHUB_MODELS)
        self.combo_rh_model.setToolTip("仅 Minimax H3-RH Enhanced 拥有每日免费 1 次额度（非积分制）")
        self.combo_rh_model.currentTextChanged.connect(lambda _: self._save_rh_defaults())
        grid.addWidget(self.combo_rh_model, 0, 1)

        grid.addWidget(QLabel("参考模式："), 1, 0)
        self.combo_rh_mode = QComboBox()
        self.combo_rh_mode.addItems(RUNNINGHUB_MODES)
        self.combo_rh_mode.currentTextChanged.connect(lambda _: self._save_rh_defaults())
        grid.addWidget(self.combo_rh_mode, 1, 1)

        grid.addWidget(QLabel("画面比例："), 2, 0)
        self.combo_rh_ratio = QComboBox()
        self.combo_rh_ratio.addItems(RUNNINGHUB_RATIOS)
        self.combo_rh_ratio.currentTextChanged.connect(lambda _: self._save_rh_defaults())
        grid.addWidget(self.combo_rh_ratio, 2, 1)

        grid.addWidget(QLabel("导出分辨率："), 3, 0)
        self.combo_rh_res = QComboBox()
        self.combo_rh_res.addItems(RUNNINGHUB_RESOLUTIONS)
        self.combo_rh_res.currentTextChanged.connect(lambda _: self._save_rh_defaults())
        grid.addWidget(self.combo_rh_res, 3, 1)
        v.addWidget(box)

        box_flow = QGroupBox("Google Flow 默认参数（结尾口播默认首尾帧·仅首帧，按账号积分最优凑单）")
        gflow = QGridLayout(box_flow)
        gflow.setSpacing(8)

        gflow.addWidget(QLabel("Flow 模型："), 0, 0)
        self.combo_flow_model = QComboBox()
        self.combo_flow_model.addItems(FLOW_STORY_MODELS)
        self.combo_flow_model.setToolTip(
            "Omni 1.2 Flash：全秒数(3~15s)支持 ≤10 图素材参考；\n"
            "计费：3~10s 按 3 分/秒(9~30分)，11s=36分，12s=42分，13s=48分，14s=54分，15s=60分\n"
            "（免费号 50 积分最高仅能生成 13 秒；结尾纯成人口播默认首尾帧单首帧 VIDEO_FRAMES）"
        )
        self.combo_flow_model.currentTextChanged.connect(lambda _: self._on_flow_model_changed())
        gflow.addWidget(self.combo_flow_model, 0, 1)

        gflow.addWidget(QLabel("画面比例："), 1, 0)
        self.combo_flow_ratio = QComboBox()
        self.combo_flow_ratio.addItems(FLOW_STORY_RATIOS)
        self.combo_flow_ratio.currentTextChanged.connect(lambda _: self._save_rh_defaults())
        gflow.addWidget(self.combo_flow_ratio, 1, 1)

        gflow.addWidget(QLabel("导出分辨率："), 2, 0)
        self.combo_flow_res = QComboBox()
        self.combo_flow_res.addItems(FLOW_STORY_RESOLUTIONS)
        self.combo_flow_res.currentTextChanged.connect(lambda _: self._save_rh_defaults())
        gflow.addWidget(self.combo_flow_res, 2, 1)

        self.lbl_flow_rule = QLabel("📐 3~15s | 素材模式 ≤10 图 | 免费号50分上限13s(48分) | 口播默认首尾帧单首帧")
        self.lbl_flow_rule.setStyleSheet("font-size: 11px; color: #0F766E;")
        gflow.addWidget(self.lbl_flow_rule, 3, 0, 1, 2)
        v.addWidget(box_flow)

        foot = QHBoxLayout()
        foot.addWidget(QLabel("🎁 RH 每日免费 1 次 | 🌊 Flow 按号积分最优凑单"))
        foot.addStretch(1)
        btn_ok = self._btn("✅ 完成", "#16A34A", "#15803D")
        btn_ok.clicked.connect(dlg.accept)
        foot.addWidget(btn_ok)
        v.addLayout(foot)
        self.rh_gen_params_dialog = dlg

    def _active_flow_model(self) -> str:
        if hasattr(self, "combo_flow_model") and self.combo_flow_model is not None:
            txt = str(self.combo_flow_model.currentText() or "").strip()
            if txt:
                return txt
        if self.cm is not None:
            m = str(getattr(self.cm, "story_flow_model", "") or "").strip()
            if m:
                return m
        return DEFAULT_FLOW_STORY_MODEL

    def _active_rh_model(self) -> str:
        if hasattr(self, "combo_rh_model") and self.combo_rh_model is not None:
            txt = str(self.combo_rh_model.currentText() or "").strip()
            if txt:
                return txt
        if self.cm is not None:
            m = str(getattr(self.cm, "rh_model", "") or "").strip()
            if m:
                return m
        return DEFAULT_RH_MODEL

    @staticmethod
    def _parse_platform_mode_choice(choice_data) -> tuple[str, str]:
        raw = str(choice_data or "").strip()
        if raw.startswith(f"{STORY_PLATFORM_FLOW}:"):
            mode_part = raw.split(":", 1)[1].strip()
            return STORY_PLATFORM_FLOW, normalize_flow_story_mode(mode_part, DEFAULT_FLOW_STORY_MODE)
        if raw.startswith(f"{STORY_PLATFORM_COLAB_H3}:"):
            mode_part = raw.split(":", 1)[1].strip()
            return STORY_PLATFORM_COLAB_H3, normalize_colab_h3_mode(mode_part, DEFAULT_COLAB_H3_MODE)
        if raw.startswith(f"{STORY_PLATFORM_PIXVERSE}:"):
            return STORY_PLATFORM_PIXVERSE, PIXVERSE_DEFAULT_MODE
        if raw.startswith(f"{STORY_PLATFORM_DOLA}:"):
            return STORY_PLATFORM_DOLA, DOLA_DEFAULT_MODE
        plat = normalize_story_platform(raw)
        if plat == STORY_PLATFORM_DOLA:
            return STORY_PLATFORM_DOLA, DOLA_DEFAULT_MODE
        if plat == STORY_PLATFORM_PIXVERSE:
            return STORY_PLATFORM_PIXVERSE, PIXVERSE_DEFAULT_MODE
        if plat == STORY_PLATFORM_MUSE:
            return STORY_PLATFORM_MUSE, ""
        if plat == STORY_PLATFORM_FLOW:
            return STORY_PLATFORM_FLOW, DEFAULT_FLOW_STORY_MODE
        if plat == STORY_PLATFORM_COLAB_H3:
            return STORY_PLATFORM_COLAB_H3, DEFAULT_COLAB_H3_MODE
        return STORY_PLATFORM_RUNNINGHUB, ""

    @staticmethod
    def _populate_platform_mode_combo(combo: QComboBox, flow_lbl: str):
        combo.addItem("🎨 Muse（10~30s · 插件托管）", STORY_PLATFORM_MUSE)
        combo.addItem(f"🌊 Flow · 素材模式 · {flow_lbl}", f"{STORY_PLATFORM_FLOW}:VIDEO_REFERENCES")
        combo.addItem(f"🌊 Flow · 首尾帧(仅首帧) · {flow_lbl}", STORY_PLATFORM_FLOW)
        combo.addItem("🎞️ PixVerse · V6 参考模式 (540P·4s)", f"{STORY_PLATFORM_PIXVERSE}:{PIXVERSE_DEFAULT_MODE}")
        combo.addItem("🌱 Dola · Seedance 2.0 (资产图直出·10s)", f"{STORY_PLATFORM_DOLA}:{DOLA_DEFAULT_MODE}")
        combo.addItem("☁️ Colab · H3 多参考 (R2VA)", f"{STORY_PLATFORM_COLAB_H3}:{COLAB_MODE_R2VA}")
        combo.addItem("☁️ Colab · H3 首尾帧 (FL2VA)", f"{STORY_PLATFORM_COLAB_H3}:{COLAB_MODE_FL2VA}")
        combo.addItem("⚡ RH · H3（已停用/历史兼容）", STORY_PLATFORM_RUNNINGHUB)

    @staticmethod
    def _select_platform_mode_combo(combo: QComboBox, plat: str, flow_mode: str = "", colab_mode: str = ""):
        norm = normalize_story_platform(plat)
        if norm == STORY_PLATFORM_DOLA:
            target = f"{STORY_PLATFORM_DOLA}:{DOLA_DEFAULT_MODE}"
        elif norm == STORY_PLATFORM_PIXVERSE:
            target = f"{STORY_PLATFORM_PIXVERSE}:{PIXVERSE_DEFAULT_MODE}"
        elif norm == STORY_PLATFORM_COLAB_H3:
            target = f"{STORY_PLATFORM_COLAB_H3}:{COLAB_MODE_FL2VA if colab_mode == COLAB_MODE_FL2VA else COLAB_MODE_R2VA}"
        elif norm == STORY_PLATFORM_FLOW:
            target = f"{STORY_PLATFORM_FLOW}:VIDEO_REFERENCES" if flow_mode == "VIDEO_REFERENCES" else STORY_PLATFORM_FLOW
        elif norm == STORY_PLATFORM_MUSE:
            target = STORY_PLATFORM_MUSE
        else:
            target = STORY_PLATFORM_RUNNINGHUB
        idx = combo.findData(target)
        if idx < 0:
            idx = combo.findData(norm)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _refresh_flow_model_labels(self):
        fmodel = self._active_flow_model()
        short_lbl = flow_model_short_label(fmodel)
        if hasattr(self, "lbl_flow_rule") and self.lbl_flow_rule is not None:
            self.lbl_flow_rule.setText("📐 3~15s | 素材模式 ≤10 图 | 免费号50分上限13s(48分) | 口播默认首尾帧单首帧")
        if hasattr(self, "btn_set_all_flow") and self.btn_set_all_flow is not None:
            self.btn_set_all_flow.setToolTip(f"一键将当前故事项目全部分镜切换为 Google Flow ({short_lbl} 首尾帧·仅首帧)")
        if hasattr(self, "combo_seg_platform") and self.combo_seg_platform is not None:
            idx_f = self.combo_seg_platform.findData(STORY_PLATFORM_FLOW)
            if idx_f >= 0:
                self.combo_seg_platform.setItemText(idx_f, f"🌊 Flow · 首尾帧(仅首帧) · {short_lbl}")
            idx_r = self.combo_seg_platform.findData(f"{STORY_PLATFORM_FLOW}:VIDEO_REFERENCES")
            if idx_r >= 0:
                self.combo_seg_platform.setItemText(idx_r, f"🌊 Flow · 素材模式 · {short_lbl}")

    def _on_flow_model_changed(self):
        self._refresh_flow_model_labels()
        self._save_rh_defaults()
        if not getattr(self, "_loading_rh_defaults", False) and self.get_story_root_dir():
            self.reload_story_projects(from_watcher=False)

    def open_rh_gen_params_dialog(self):
        if hasattr(self, "rh_gen_params_dialog") and self.rh_gen_params_dialog:
            self._refresh_flow_model_labels()
            self.rh_gen_params_dialog.exec()
            self._save_rh_defaults()

    def _update_rh_gen_params_btn(self):
        if not hasattr(self, "btn_rh_gen_params") or not hasattr(self, "combo_rh_model"):
            return
        m = self.combo_rh_model.currentText() or DEFAULT_RH_MODEL
        mode = self.combo_rh_mode.currentText() if hasattr(self, "combo_rh_mode") else ""
        ratio = (self.combo_rh_ratio.currentText() or DEFAULT_RH_RATIO).split(" ", 1)[0]
        res = self.combo_rh_res.currentText() or DEFAULT_RH_RESOLUTION
        fmodel = self._active_flow_model()
        fshort = flow_model_short_label(fmodel)
        fratio = self.combo_flow_ratio.currentText() if hasattr(self, "combo_flow_ratio") else DEFAULT_FLOW_STORY_RATIO
        fres = self.combo_flow_res.currentText() if hasattr(self, "combo_flow_res") else DEFAULT_FLOW_STORY_RESOLUTION
        self.btn_rh_gen_params.setText(f"⚙️ RH:{ratio} · Flow:{fshort} {fratio}")
        self.btn_rh_gen_params.setToolTip(
            f"RH 正片：{m} ({mode} | {ratio} | {res})\nFlow 口播：{fshort} 默认首尾帧(仅首帧) ({fratio} | {fres})\n点击弹窗修改双平台默认参数"
        )
        self._refresh_flow_model_labels()

    def _open_unified_story_settings(self):
        if self.mw and hasattr(self.mw, "open_settings_dialog"):
            self.mw.open_settings_dialog(initial_tab=3)
        else:
            self.open_rh_gen_params_dialog()

    def _init_ui(self):
        self._init_rh_gen_params_dialog()

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(5)

        # 隐藏向后兼容控件（目录路径、双平台参数与剪辑通用要求已统一收进「⚙️ 统一设置中心」）
        self._top_legacy_holder = QWidget(self)
        self._top_legacy_holder.hide()
        self.txt_root_dir = QLineEdit(self._top_legacy_holder)
        self.txt_root_dir.setReadOnly(True)
        self.btn_pick_root = self._btn("📂 选择", "#2563EB", "#1D4ED8")
        self.btn_pick_root.setParent(self._top_legacy_holder)
        self.btn_pick_root.clicked.connect(self.on_select_story_root)
        self.btn_refresh_scan = self._btn("🔄 刷新", "#059669", "#047857")
        self.btn_refresh_scan.setParent(self._top_legacy_holder)
        self.btn_refresh_scan.clicked.connect(self.reload_story_projects)
        self.btn_open_root = self._btn("📁 打开", "#64748B", "#475569")
        self.btn_open_root.setParent(self._top_legacy_holder)
        self.btn_open_root.clicked.connect(self.on_open_current_or_root)
        self.btn_import_outline = self._btn("📋 导入大纲", "#7C3AED", "#6D28D9")
        self.btn_import_outline.setParent(self._top_legacy_holder)
        self.btn_import_outline.clicked.connect(self.on_import_outline_dialog)
        self.btn_rh_gen_params = self._btn("⚙️ 参数设置", "#0284C7", "#0369A1")
        self.btn_rh_gen_params.setParent(self._top_legacy_holder)
        self.btn_rh_gen_params.clicked.connect(self.open_rh_gen_params_dialog)
        self._update_rh_gen_params_btn()
        self.btn_edit_rules = self._btn("📋 剪辑通用要求", "#0F766E", "#115E59", compact=True)
        self.btn_edit_rules.setParent(self._top_legacy_holder)
        self.btn_edit_rules.clicked.connect(self.open_edit_rules_dialog)
        self.lbl_intl_badge = QLabel("🎁 国际站", self._top_legacy_holder)
        self.btn_archive_story_completed = self._btn("📦 已完成", "#059669", "#047857", compact=True)
        self.btn_archive_story_completed.setParent(self._top_legacy_holder)
        self.btn_archive_story_completed.clicked.connect(self.on_archive_completed_story_projects)
        self.txt_outline_preview = QTextEdit(self._top_legacy_holder)
        self.txt_outline_preview.setReadOnly(True)
        self.btn_edit_outline = self._btn("📝 编辑大纲", "#0D9488", "#0F766E", compact=True)
        self.btn_edit_outline.setParent(self._top_legacy_holder)
        self.btn_edit_outline.clicked.connect(self.on_edit_current_outline)

        # ── 主分割区：左侧故事项目列表 + 右侧分镜/托管/审核与成片播放 ──
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # 左侧：故事任务列表
        left_w = QWidget()
        left_w.setMinimumWidth(185)
        left_lay = QVBoxLayout(left_w)
        left_lay.setContentsMargins(0, 0, 4, 0)
        left_lay.setSpacing(4)

        lh = QHBoxLayout()
        lh.setSpacing(3)
        lh.addWidget(QLabel("📚 故事项目"))
        lh.addStretch()
        self.btn_sel_all = self._btn("全选", "#64748B", "#475569", compact=True)
        self.btn_sel_all.clicked.connect(lambda: self._set_all_checked(True))
        lh.addWidget(self.btn_sel_all)
        self.btn_sel_none = self._btn("全不选", "#64748B", "#475569", compact=True)
        self.btn_sel_none.clicked.connect(lambda: self._set_all_checked(False))
        lh.addWidget(self.btn_sel_none)
        self.btn_collect_merged_by_date = self._btn("📦 成片归位", "#059669", "#047857", compact=True)
        self.btn_collect_merged_by_date.setToolTip(
            "一键将已完成成片按当天日期（YYYY-MM-DD）移动到上传汇总文件夹（零双倍占用），"
            "原文件夹保留并写「已完成_已归集移走.txt」，移动完自动打开当天日期文件夹"
        )
        self.btn_collect_merged_by_date.clicked.connect(lambda: self.on_collect_merged_videos_by_date())
        lh.addWidget(self.btn_collect_merged_by_date)
        left_lay.addLayout(lh)

        flt_row = QHBoxLayout()
        flt_row.setSpacing(4)
        self.combo_story_filter = QComboBox()
        self.combo_story_filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_story_filter.setMinimumContentsLength(4)
        self.combo_story_filter.setMinimumWidth(88)
        self.combo_story_filter.view().setMinimumWidth(168)
        self.combo_story_filter.view().setTextElideMode(Qt.TextElideMode.ElideNone)
        for flt_lbl, flt_val in (
            ("全部故事", "all"),
            ("🏆 待归位成片", "has_merged"),
            ("📦 已归位上传", "collected"),
            ("✅ 已有成片(含归位)", "any_merged"),
            ("⏳ 未出成片", "no_merged"),
            ("📹 已有视频", "has_video"),
            ("⚪ 暂无视频", "no_video"),
            ("🤖 AI/合并中", "ai_busy"),
        ):
            self.combo_story_filter.addItem(flt_lbl, flt_val)
        self.combo_story_filter.currentIndexChanged.connect(self._on_story_filter_changed)
        flt_row.addWidget(self.combo_story_filter, 1)

        btn_left_refresh = self._btn("🔄", "#059669", "#047857", compact=True)
        btn_left_refresh.setToolTip("重新扫描故事根目录")
        btn_left_refresh.clicked.connect(self.reload_story_projects)
        flt_row.addWidget(btn_left_refresh)

        btn_left_settings = self._btn("⚙️", "#475569", "#334155", compact=True)
        btn_left_settings.setToolTip("打开「统一设置中心 → 故事视频与剪辑」（也可设置故事目录与成片上传目录）")
        btn_left_settings.clicked.connect(self._open_unified_story_settings)
        flt_row.addWidget(btn_left_settings)
        left_lay.addLayout(flt_row)

        lbl_story_legend = QLabel("🏆待归位 📦已归位 ✅全视频 🟡部分 ⚪无 · 🤖AI中")
        lbl_story_legend.setStyleSheet("font-size:10px;color:#475569;padding:0 2px;")
        lbl_story_legend.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        left_lay.addWidget(lbl_story_legend)

        self.list_projects = QListWidget()
        self.list_projects.setMinimumWidth(160)
        self.list_projects.setStyleSheet(
            "QListWidget::item { padding:5px 6px; border-bottom:1px solid #E2E8F0; }"
            "QListWidget::item:selected { background:#ECFEFF; color:#0F172A; font-weight:bold; }"
        )
        self.list_projects.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_projects.customContextMenuRequested.connect(self._show_project_context_menu)
        self.list_projects.currentRowChanged.connect(self._on_project_selected)
        left_lay.addWidget(self.list_projects, stretch=1)

        left_bgm_row = QHBoxLayout()
        left_bgm_row.setSpacing(4)
        self.btn_left_batch_auto_bgm = self._btn("🎵 勾选自动配乐", "#0D9488", "#0F766E", compact=True)
        self.btn_left_batch_auto_bgm.setToolTip(
            "一键将左侧已勾选的全部故事项目设为「🤖 AI从音乐库自动匹配」\n"
            "（自动跳过唱歌主唱模式项目；短片自动选 1~2 首高潮点缀，口播零配乐）"
        )
        self.btn_left_batch_auto_bgm.clicked.connect(lambda: self.on_batch_set_story_bgm("ai_auto_library"))
        left_bgm_row.addWidget(self.btn_left_batch_auto_bgm, 3)

        self.btn_left_batch_bgm_more = self._btn("配乐▾", "#475569", "#334155", compact=True)
        self.btn_left_batch_bgm_more.setToolTip("将左侧已勾选的全部故事项目统一设置为指定配乐模式")
        self.menu_left_batch_bgm = QMenu(self)
        self.menu_left_batch_bgm.addAction("🤖 统一设为：AI 从本地音乐库自动匹配").triggered.connect(
            lambda: self.on_batch_set_story_bgm("ai_auto_library")
        )
        self.menu_left_batch_bgm.addAction("📚 统一指定同一首本地音乐...").triggered.connect(
            lambda: self.on_batch_pick_library_bgm_for_checked()
        )
        self.menu_left_batch_bgm.addAction("✨ 统一设为：新增 Gemini 生成配乐").triggered.connect(
            lambda: self.on_batch_set_story_bgm("generate")
        )
        self.menu_left_batch_bgm.addAction("⚪ 统一设为：无配乐").triggered.connect(
            lambda: self.on_batch_set_story_bgm("none")
        )
        self.btn_left_batch_bgm_more.setMenu(self.menu_left_batch_bgm)
        left_bgm_row.addWidget(self.btn_left_batch_bgm_more, 1)
        left_lay.addLayout(left_bgm_row)

        left_ai_row = QHBoxLayout()
        left_ai_row.setSpacing(4)
        self.btn_left_ai_rework = self._btn("🤖 AI返修", "#EA580C", "#C2410C", compact=True)
        self.btn_left_ai_rework.setToolTip(
            "将左侧勾选的故事项目（未勾选则为当前选中项）自动筛选后加入 AI 视频返修队列：\n"
            "仅提交含红色「🔁 返修」片段的项目，仅含剪辑备注或无返修项将自动跳过，不浪费 AI 算力"
        )
        self.btn_left_ai_rework.clicked.connect(lambda: self.on_trigger_story_ai_stage("rework_story_videos"))
        left_ai_row.addWidget(self.btn_left_ai_rework, 1)

        self.btn_left_ai_merge = self._btn("🤖 AI合并", "#4F46E5", "#4338CA", compact=True)
        self.btn_left_ai_merge.setToolTip("将左侧勾选的多个故事项目（未勾选则为当前选中项）批量加入 AI 极速精剪合拼队列（按并发上限并行，其余排队）")
        self.btn_left_ai_merge.clicked.connect(lambda: self.on_trigger_story_ai_stage("edit_and_merge_video"))
        left_ai_row.addWidget(self.btn_left_ai_merge, 1)
        left_lay.addLayout(left_ai_row)

        splitter.addWidget(left_w)

        # 右侧：分镜与提示词 + 双平台托管 + 审核与成片播放（内置播放器）
        self.right_tabs = QTabWidget()
        self.review_widget = StoryReviewWidget(parent=self)
        self.review_widget.set_batch_projects_provider(self._get_batch_review_projects)
        self.review_widget.set_bgm_model_provider(self._get_bgm_library_model)
        self.review_widget.aboutToSaveNotes.connect(self._suppress_fs_watcher_for_self_write)
        self.review_widget.notesChanged.connect(self._on_review_notes_changed)
        self.review_widget.aiActionRequested.connect(self.on_trigger_story_ai_stage)
        self.review_widget.collectMergedRequested.connect(self.on_collect_current_merged_video)
        self.review_widget.openBgmLibraryRequested.connect(self._open_bgm_library_tab)
        self.review_widget.batchApplyBgmRequested.connect(self.on_batch_apply_bgm_config_to_checked)
        self.review_widget.segmentInserted.connect(self._on_review_segment_inserted)

        # 将「成品验收与复审」控件直接挂载在 review_widget 成品模式页并双向兼容绑定
        self.final_review_box = self.review_widget.final_review_box
        self.lbl_final_merged_info = self.review_widget.lbl_final_merged_info
        self.btn_final_ai_merge = self.review_widget.btn_final_ai_merge
        self.btn_final_play_merged = self.review_widget.btn_final_play_merged
        self.btn_final_open_merged_dir = self.review_widget.btn_final_open_merged_dir
        self.btn_final_approved = self.review_widget.btn_final_approved
        self.btn_final_reedit = self.review_widget.btn_final_reedit
        self.txt_final_review_note = self.review_widget.txt_final_review_note
        self.btn_final_ai_reedit_go = self.review_widget.btn_final_ai_reedit_go
        self.btn_final_collect_one = self.review_widget.btn_final_collect_one

        self.btn_final_ai_merge.clicked.connect(lambda: self.on_trigger_story_ai_stage("edit_and_merge_video"))
        self.btn_final_open_merged_dir.clicked.connect(self.on_open_final_merged_dir)
        self.btn_final_approved.clicked.connect(lambda: self.on_final_review_status_clicked("approved"))
        self.btn_final_reedit.clicked.connect(lambda: self.on_final_review_status_clicked("reedit"))
        self.txt_final_review_note.textChanged.connect(self._on_final_review_note_changed)
        self.btn_final_ai_reedit_go.clicked.connect(self.on_trigger_final_reedit_now)
        self._apply_final_review_status_styles("pending")

        self._init_segments_subtab()
        self._init_hosted_subtab()
        self.right_tabs.addTab(self.review_widget, "🎬 审核与成片播放")
        self.right_tabs.currentChanged.connect(self._on_story_right_tab_changed)
        splitter.addWidget(self.right_tabs)
        splitter.setSizes([240, 960])
        root.addWidget(splitter, stretch=1)

    def _sync_review_widget_for_project(self, proj: dict | None, seg_idx: int = 0, *, force_immediate: bool = False):
        """Syncs project to StoryReviewWidget silently (zero card/player work) unless the review tab is active."""
        rw = getattr(self, "review_widget", None)
        if rw is None:
            return
        if force_immediate:
            rw.set_project(proj, initial_seg_index=seg_idx)
            return
        if self.right_tabs.currentWidget() is rw:
            if proj is None:
                rw.set_project(None)
            else:
                changed = rw.stage_project(proj, initial_seg_index=seg_idx)
                if changed:
                    rw.commit_staged_project(async_ui=True)
        else:
            rw.stage_project(proj, initial_seg_index=seg_idx)

    def _on_story_right_tab_changed(self, _index: int):
        """Lazily commit staged review project with spinner on enter; stop hover preview & loading on leave."""
        rw = getattr(self, "review_widget", None)
        if rw is None:
            return
        if self.right_tabs.currentWidget() is rw:
            commit_fn = getattr(rw, "commit_staged_project", None)
            if callable(commit_fn):
                commit_fn(async_ui=True)
        else:
            stop_fn = getattr(rw, "stop_all_video_previews", None)
            if callable(stop_fn):
                stop_fn()
            susp_fn = getattr(rw, "suspend_loading_if_building", None)
            if callable(susp_fn):
                susp_fn()

    def reset_review_tab_to_segments(self) -> bool:
        """Stops review previews/loading and resets 「审核与成片播放」 back to 「分镜与提示词」 (Tab 0)."""
        rw = getattr(self, "review_widget", None)
        if rw is not None:
            stop_fn = getattr(rw, "stop_all_video_previews", None)
            if callable(stop_fn):
                stop_fn()
            susp_fn = getattr(rw, "suspend_loading_if_building", None)
            if callable(susp_fn):
                susp_fn()
            player = getattr(rw, "_player", None)
            if player is not None:
                try:
                    player.pause()
                except Exception:
                    pass
        rt = getattr(self, "right_tabs", None)
        if rt is not None and rw is not None and rt.currentWidget() is rw:
            rt.blockSignals(True)
            try:
                rt.setCurrentIndex(0)
            finally:
                rt.blockSignals(False)
            return True
        return False

    def _init_segments_subtab(self):
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(5)

        # 精简 4 按钮顶栏（低频操作全部收进「🧰 更多 ▾」）
        bar = QHBoxLayout()
        bar.setSpacing(5)
        self.lbl_proj_header = QLabel("请选择故事项目")
        self.lbl_proj_header.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_proj_header.setMinimumWidth(80)
        self.lbl_proj_header.setStyleSheet("font-size: 13px; font-weight: bold; color: #5D4037;")
        bar.addWidget(self.lbl_proj_header, stretch=1)

        self.btn_open_merged = self._btn("▶ 看成片", "#0F766E", "#115E59", compact=True)
        self.btn_open_merged.setToolTip("在软件内置高清播放器中直接播放本项目的最终成片并验收")
        self.btn_open_merged.clicked.connect(self.on_open_merged_video)
        self.btn_open_merged.setVisible(False)
        bar.addWidget(self.btn_open_merged)

        self.btn_send_incomplete = self._btn("🚀 去生成", "#4F46E5", "#4338CA", compact=True)
        self.btn_send_incomplete.setToolTip("切换到多引擎托管面板，将未完成分镜自动分配给在线浏览器生成")
        self.btn_send_incomplete.clicked.connect(self.on_send_incomplete_to_hosted)
        bar.addWidget(self.btn_send_incomplete)

        self.btn_seg_refresh = self._btn("🔄 刷新", "#059669", "#047857", compact=True)
        self.btn_seg_refresh.setToolTip("重新扫描当前故事目录中的新增图片、分镜与视频")
        self.btn_seg_refresh.clicked.connect(self.on_manual_refresh_story)
        bar.addWidget(self.btn_seg_refresh)

        # 低频按钮保留于隐藏兼容容器，通过「🧰 更多 ▾」统一访问
        self._seg_legacy_holder = QWidget(tab)
        self._seg_legacy_holder.setVisible(False)

        self.btn_set_all_rh = self._btn("⚡ 全设RH", "#0EA5E9", "#0284C7", compact=True)
        self.btn_set_all_rh.setParent(self._seg_legacy_holder)
        self.btn_set_all_rh.clicked.connect(lambda: self.on_set_project_all_platform(STORY_PLATFORM_RUNNINGHUB))

        self.btn_set_all_flow = self._btn("🌊 全设Flow", "#0D9488", "#0F766E", compact=True)
        self.btn_set_all_flow.setParent(self._seg_legacy_holder)
        self.btn_set_all_flow.clicked.connect(lambda: self.on_set_project_all_platform(STORY_PLATFORM_FLOW, flow_mode="VIDEO_FRAMES"))

        self.btn_copy_single_json = self._btn("📋 复制当前", "#7C3AED", "#6D28D9", compact=True)
        self.btn_copy_single_json.setParent(self._seg_legacy_holder)
        self.btn_copy_single_json.clicked.connect(self.on_copy_current_segment_json)

        self.btn_copy_next_json = self._btn("⏭️ 下一条", "#6366F1", "#4F46E5", compact=True)
        self.btn_copy_next_json.setParent(self._seg_legacy_holder)
        self.btn_copy_next_json.clicked.connect(self.on_copy_next_incomplete_json)

        self.btn_copy_incomplete_json = self._btn("📦 复制全部未完成", "#64748B", "#475569")
        self.btn_copy_incomplete_json.setParent(self._seg_legacy_holder)
        self.btn_copy_incomplete_json.clicked.connect(lambda: self.on_copy_json(all_checked=False))

        self.btn_adopt_videos = self._btn("📥 回收下载", "#0891B2", "#0E7490", compact=True)
        self.btn_adopt_videos.setParent(self._seg_legacy_holder)
        self.btn_adopt_videos.clicked.connect(self.on_adopt_videos)

        self.btn_set_adopt_dir = self._btn("📂", "#475569", "#334155", compact=True)
        self.btn_set_adopt_dir.setParent(self._seg_legacy_holder)
        self.btn_set_adopt_dir.clicked.connect(self.on_set_adopt_root_dir)

        self.btn_merge_video = self._btn("🎬 本地简单拼接", "#16A34A", "#15803D", compact=True)
        self.btn_merge_video.setParent(self._seg_legacy_holder)
        self.btn_merge_video.clicked.connect(self.on_merge_current_project)

        self.story_ai_bar_frame = QFrame(self._seg_legacy_holder)
        self.lbl_story_ai_status = QLabel("", self.story_ai_bar_frame)
        self.btn_story_ai_stop = self._btn("⏹ 停AI", "#DC2626", "#B91C1C", compact=True)
        self.btn_story_ai_stop.setParent(self.story_ai_bar_frame)
        self.btn_story_ai_stop.clicked.connect(self._on_stop_story_ai)
        self.btn_story_ai_queue = self._btn("📋 AI队列", "#4F46E5", "#4338CA", compact=True)
        self.btn_story_ai_queue.setParent(self.story_ai_bar_frame)
        self.btn_story_ai_queue.clicked.connect(self._on_open_story_ai_queue)

        btn_seg_more = self._btn("🧰 更多 ▾", "#64748B", "#475569", compact=True)
        seg_menu = QMenu(btn_seg_more)
        seg_menu.addAction("📦 归位当前成片到今日上传夹").triggered.connect(self.on_collect_current_merged_video)
        seg_menu.addAction("📂 打开当前项目 / 故事根目录").triggered.connect(self.on_open_current_or_root)
        seg_menu.addAction("📝 查看 / 编辑故事大纲").triggered.connect(self.on_edit_current_outline)
        seg_menu.addAction("📋 表格导入故事大纲建壳").triggered.connect(self.on_import_outline_dialog)
        seg_menu.addAction(f"📦 归档勾选项目至「{COMPLETED_ARCHIVE_DIRNAME}」").triggered.connect(self.on_archive_completed_story_projects)
        seg_menu.addSeparator()
        seg_menu.addAction("🎨 全项目切换为 Muse（10~30s · 插件托管）").triggered.connect(lambda: self.on_set_project_all_platform(STORY_PLATFORM_MUSE))
        seg_menu.addAction("🌊 全项目切换为 Flow Omni 1.2 素材模式（正片 ≤10图）").triggered.connect(lambda: self.on_set_project_all_platform(STORY_PLATFORM_FLOW, flow_mode="VIDEO_REFERENCES"))
        seg_menu.addAction("🌊 全项目切换为 Flow 首尾帧(仅首帧)").triggered.connect(lambda: self.on_set_project_all_platform(STORY_PLATFORM_FLOW, flow_mode="VIDEO_FRAMES"))
        seg_menu.addAction("🌊 全部 Flow 分镜切为首尾帧(仅首帧)").triggered.connect(lambda: self.on_batch_set_flow_segments_mode("VIDEO_FRAMES"))
        seg_menu.addSeparator()
        seg_menu.addAction("🎞️ 全项目切换为 PixVerse · V6 参考模式（540P·4s · 历史）").triggered.connect(lambda: self.on_set_project_all_platform(STORY_PLATFORM_PIXVERSE, flow_mode=PIXVERSE_DEFAULT_MODE))
        seg_menu.addAction("🌱 全项目切换为 Dola · Seedance 2.0（资产图直出·10s · 历史）").triggered.connect(lambda: self.on_set_project_all_platform(STORY_PLATFORM_DOLA, flow_mode=DOLA_DEFAULT_MODE))
        seg_menu.addAction("☁️ 全项目切换为 Colab H3 多参考 (R2VA · 历史)").triggered.connect(lambda: self.on_set_project_all_platform(STORY_PLATFORM_COLAB_H3, flow_mode=COLAB_MODE_R2VA))
        seg_menu.addAction("⚡ 全项目切换为 RH · H3（已停用/历史兼容）").triggered.connect(lambda: self.on_set_project_all_platform(STORY_PLATFORM_RUNNINGHUB))
        seg_menu.addSeparator()
        seg_menu.addAction("📥 从浏览器下载目录回收分镜视频").triggered.connect(self.on_adopt_videos)
        seg_menu.addAction("🎬 本地 FFmpeg 简单直接拼接").triggered.connect(self.on_merge_current_project)
        seg_menu.addAction("🖼️ 打开全部资产审核与批量备注窗口").triggered.connect(self.on_open_asset_review_dialog)
        seg_menu.addSeparator()
        seg_menu.addAction("📋 复制当前单条分镜 JSON").triggered.connect(self.on_copy_current_segment_json)
        seg_menu.addAction("⏭️ 复制下一条未完成分镜 JSON").triggered.connect(self.on_copy_next_incomplete_json)
        seg_menu.addAction("📦 复制全部未完成分镜 JSON").triggered.connect(self.btn_copy_incomplete_json.click)
        seg_menu.addAction("🔁 复制全部勾选任务的返修/剪辑指令").triggered.connect(self.on_copy_batch_review_brief)
        seg_menu.addSeparator()
        seg_menu.addAction("⚙️ 故事视频与剪辑规则设置...").triggered.connect(self._open_unified_story_settings)
        btn_seg_more.setMenu(seg_menu)
        bar.addWidget(btn_seg_more)
        lay.addLayout(bar)

        # 🎨 Muse 三模式切换条（A: 直连等待下载 / B2: 极速快派·云端交片 / B1: 表格领单·组长副组长巡航）
        self.frame_muse_mode_bar = QFrame()
        self.frame_muse_mode_bar.setObjectName("museModeBar")
        self.frame_muse_mode_bar.setStyleSheet(
            "QFrame#museModeBar { background: rgba(79, 70, 229, 0.06); border: 1px solid rgba(79, 70, 229, 0.25); border-radius: 6px; }"
        )
        muse_mode_lay = QHBoxLayout(self.frame_muse_mode_bar)
        muse_mode_lay.setContentsMargins(8, 3, 8, 3)
        muse_mode_lay.setSpacing(6)
        lbl_mm = QLabel("🎨 Muse 生成模式:")
        lbl_mm.setStyleSheet("font-size: 11px; font-weight: bold; color: #3730A3;")
        muse_mode_lay.addWidget(lbl_mm)
        self.combo_muse_exec_mode = QComboBox()
        self.combo_muse_exec_mode.addItem("⚡ 直连等待下载（原模式）", "direct")
        self.combo_muse_exec_mode.addItem("🚀 极速快派·云端交片（单号单发 + 极简表）", "fast_async")
        self.combo_muse_exec_mode.addItem("📋 表格领单·组长副组长巡航（旧模式）", "sheet_patrol")
        self.combo_muse_exec_mode.currentIndexChanged.connect(self._on_muse_exec_mode_combo_changed)
        muse_mode_lay.addWidget(self.combo_muse_exec_mode)
        self.btn_muse_bind_identity = self._btn("🪪 记Muse身份", "#4F46E5", "#4338CA", compact=True)
        self.btn_muse_bind_identity.setToolTip("打开浏览器管理的「记Muse身份」弹窗，为在线 Muse 浏览器绑定全局唯一名称")
        self.btn_muse_bind_identity.clicked.connect(self._open_remember_muse_identity_dialog)
        muse_mode_lay.addWidget(self.btn_muse_bind_identity)
        self.lbl_muse_mode_hint = QLabel("")
        self.lbl_muse_mode_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_muse_mode_hint.setStyleSheet("font-size: 11px; color: #475569;")
        muse_mode_lay.addWidget(self.lbl_muse_mode_hint, stretch=1)
        lay.addWidget(self.frame_muse_mode_bar)

        # 🚀 Muse 极速快派（Mode B2）工具条
        self.frame_muse_fast_bar = QFrame()
        self.frame_muse_fast_bar.setObjectName("museFastBar")
        self.frame_muse_fast_bar.setStyleSheet(
            "QFrame#museFastBar { background: rgba(79, 70, 229, 0.08); border: 1px solid rgba(79, 70, 229, 0.30); border-radius: 6px; }"
        )
        fast_bar = QHBoxLayout(self.frame_muse_fast_bar)
        fast_bar.setContentsMargins(8, 4, 8, 4)
        fast_bar.setSpacing(6)
        lbl_mf = QLabel("🚀 极速快派:")
        lbl_mf.setStyleSheet("font-size: 11px; font-weight: bold; color: #4338CA;")
        fast_bar.addWidget(lbl_mf)
        self.btn_muse_fast_dispatch = self._btn("🚀 一键快派 ▾", "#4F46E5", "#4338CA", compact=True)
        self.btn_muse_fast_dispatch.setToolTip("先预写极简 10 列骨架表（0 传图），再按「单号单发」将任务分给空闲 Muse 账号，观察 20s + 催促后释放窗口")
        self.btn_muse_fast_dispatch.setMenu(self._build_muse_fast_dispatch_menu(self.btn_muse_fast_dispatch))
        fast_bar.addWidget(self.btn_muse_fast_dispatch)
        self.btn_muse_fast_refresh = self._btn("🔄 刷新回执表", "#0D9488", "#0F766E", compact=True)
        self.btn_muse_fast_refresh.setToolTip("0 AI 额度直连读取极简回执表，同步已完成链接、超时单与账号冷却状态")
        self.btn_muse_fast_refresh.clicked.connect(lambda: self.on_muse_fast_refresh(silent=False))
        fast_bar.addWidget(self.btn_muse_fast_refresh)
        self.btn_muse_fast_download = self._btn("⬇️ 一键下载已出片", "#2563EB", "#1D4ED8", compact=True)
        self.btn_muse_fast_download.setToolTip("批量拉取回执表中已完成的 R2 / Google Drive 视频至对应 videos/ 目录")
        self.btn_muse_fast_download.clicked.connect(lambda: self.on_muse_fast_download_ready())
        fast_bar.addWidget(self.btn_muse_fast_download)
        self.btn_muse_fast_open_sheet = self._btn("📊 打开表格", "#475569", "#334155", compact=True)
        self.btn_muse_fast_open_sheet.clicked.connect(self.on_muse_open_sheet)
        fast_bar.addWidget(self.btn_muse_fast_open_sheet)
        self.lbl_muse_fast_status = QLabel("未刷新（请先配置表格与云端交片通道）")
        self.lbl_muse_fast_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_muse_fast_status.setStyleSheet("font-size: 11px; color: #312E81;")
        fast_bar.addWidget(self.lbl_muse_fast_status, stretch=1)
        self.frame_muse_fast_bar.setVisible(False)
        lay.addWidget(self.frame_muse_fast_bar)

        # 🎨 Muse Google 表格协同工具条（Mode B1：原封保留，切换到「表格领单」模式时显示）
        self.frame_muse_sheet_bar = QFrame()
        self.frame_muse_sheet_bar.setObjectName("museSheetBar")
        self.frame_muse_sheet_bar.setStyleSheet(
            "QFrame#museSheetBar { background: rgba(13, 148, 136, 0.08); border: 1px solid rgba(13, 148, 136, 0.30); border-radius: 6px; }"
        )
        muse_bar = QHBoxLayout(self.frame_muse_sheet_bar)
        muse_bar.setContentsMargins(8, 4, 8, 4)
        muse_bar.setSpacing(6)

        lbl_ms_title = QLabel("🎨 Muse 表格派单:")
        lbl_ms_title.setStyleSheet("font-size: 11px; font-weight: bold; color: #0F766E;")
        muse_bar.addWidget(lbl_ms_title)

        self.btn_muse_submit = self._btn("📤 提交 Muse ▾", "#7C3AED", "#6D28D9", compact=True)
        self.btn_muse_submit.setToolTip("通过 Antigravity CLI 批量上传参考图到 Google Drive，写入 Muse 表格并自动派人 + 发重要通知 + 提醒副组长")
        self.btn_muse_submit.setMenu(self._build_muse_submit_menu(self.btn_muse_submit))
        muse_bar.addWidget(self.btn_muse_submit)

        self.btn_muse_refresh = self._btn("🔄 刷新表格", "#0D9488", "#0F766E", compact=True)
        self.btn_muse_refresh.setToolTip("直连读取 Google 表格最新状态与成品链接（0 AI 额度，需表格设为「知道链接的人可查看」）")
        self.btn_muse_refresh.clicked.connect(lambda: self.on_muse_sheet_refresh(silent=False))
        muse_bar.addWidget(self.btn_muse_refresh)

        self.btn_muse_download = self._btn("⬇️ 一键下载已出片", "#2563EB", "#1D4ED8", compact=True)
        self.btn_muse_download.setToolTip("批量下载表格中已填成品链接且尚未落盘（或新返修轮次）的 Muse 视频到对应 videos/ 目录（旧片自动备份至 videos/返修/）")
        self.btn_muse_download.clicked.connect(lambda: self.on_muse_download_ready())
        muse_bar.addWidget(self.btn_muse_download)

        self.btn_muse_open_sheet = self._btn("📊 打开表格", "#475569", "#334155", compact=True)
        self.btn_muse_open_sheet.setToolTip("在浏览器中打开配置的 Muse 任务 Google 表格")
        self.btn_muse_open_sheet.clicked.connect(self.on_muse_open_sheet)
        muse_bar.addWidget(self.btn_muse_open_sheet)

        self.btn_muse_prompts = self._btn("📋 一键指令", "#0F766E", "#115E59", compact=True)
        self.btn_muse_prompts.setToolTip("打开内置 Muse 协同指令库（新员工入职培训 / 日常领单执行 / 副组长巡逻 / 反馈板留言 / 组长巡检），自动代入你的表格链接并一键复制")
        self.btn_muse_prompts.clicked.connect(lambda: self.on_muse_open_prompts("onboarding"))
        muse_bar.addWidget(self.btn_muse_prompts)

        self.lbl_muse_sheet_status = QLabel("未刷新（请先在统一设置填入表格与云端根目录）")
        self.lbl_muse_sheet_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_muse_sheet_status.setStyleSheet("font-size: 11px; color: #475569;")
        muse_bar.addWidget(self.lbl_muse_sheet_status, stretch=1)
        # 初始按配置的 Muse 执行模式显示对应工具条（direct / fast_async / sheet_patrol）
        self.frame_muse_sheet_bar.setVisible(False)
        lay.addWidget(self.frame_muse_sheet_bar)
        self._apply_muse_exec_mode_ui()

        self.lbl_copy_banner = QLabel("")
        self.lbl_copy_banner.setStyleSheet(
            "background-color: #ECFDF5; color: #065F46; border: 1px solid #A7F3D0; border-radius: 4px; padding: 4px 8px; font-weight: bold;"
        )
        self.lbl_copy_banner.setVisible(False)
        lay.addWidget(self.lbl_copy_banner)

        # 轻量 AI 极速剪辑实时进度条（仅在渲染或刚结束/报错时显示，零人工剪辑控件）
        self.ai_edit_progress_frame = QFrame()
        self.ai_edit_progress_frame.setStyleSheet(
            "QFrame { background-color: #EFF6FF; border: 1px solid #93C5FD; border-radius: 5px; }"
        )
        ep_v = QVBoxLayout(self.ai_edit_progress_frame)
        ep_v.setContentsMargins(8, 5, 8, 5)
        ep_v.setSpacing(4)
        ep_top = QHBoxLayout()
        ep_top.setSpacing(6)
        self.lbl_ai_edit_status = QLabel("⚡ AI 极速剪辑准备中...")
        self.lbl_ai_edit_status.setStyleSheet("font-size: 11px; font-weight: bold; color: #1E40AF; border: none;")
        self.lbl_ai_edit_status.setWordWrap(True)
        ep_top.addWidget(self.lbl_ai_edit_status, stretch=1)
        self.btn_ai_edit_dismiss = QPushButton("✕")
        self.btn_ai_edit_dismiss.setFixedSize(20, 18)
        self.btn_ai_edit_dismiss.setToolTip("关闭进度提示")
        self.btn_ai_edit_dismiss.setStyleSheet(
            "QPushButton { background: transparent; color: #64748B; font-weight: bold; border: none; padding: 0; }"
            "QPushButton:hover { color: #0F172A; }"
        )
        self.btn_ai_edit_dismiss.clicked.connect(lambda: self.ai_edit_progress_frame.setVisible(False))
        self.btn_ai_edit_dismiss.setVisible(False)
        ep_top.addWidget(self.btn_ai_edit_dismiss)
        ep_v.addLayout(ep_top)

        self.pbar_ai_edit = QProgressBar()
        self.pbar_ai_edit.setRange(0, 100)
        self.pbar_ai_edit.setValue(0)
        self.pbar_ai_edit.setTextVisible(False)
        self.pbar_ai_edit.setFixedHeight(8)
        self.pbar_ai_edit.setStyleSheet(
            "QProgressBar { background-color: #DBEAFE; border: none; border-radius: 4px; }"
            "QProgressBar::chunk { background-color: #2563EB; border-radius: 4px; }"
        )
        ep_v.addWidget(self.pbar_ai_edit)
        self.ai_edit_progress_frame.setVisible(False)
        lay.addWidget(self.ai_edit_progress_frame)

        vsplit = QSplitter(Qt.Orientation.Vertical)

        # 上半部分：分镜任务表格（7 列：含每段模型/平台选择列）
        self.tbl_segments = QTableWidget(0, 7)
        self.tbl_segments.setHorizontalHeaderLabels(["序号", "分镜名称", "模型 / 平台", "时长", "参考图 (@图片1..9)", "视频状态", "操作"])
        hdr = self.tbl_segments.horizontalHeader()
        for col in range(7):
            mode = QHeaderView.ResizeMode.Stretch if col in (1, 4, 5) else QHeaderView.ResizeMode.ResizeToContents
            hdr.setSectionResizeMode(col, mode)
        self.tbl_segments.verticalHeader().setVisible(False)
        self.tbl_segments.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_segments.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_segments.currentCellChanged.connect(self._on_segment_selected)
        self.tbl_segments.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tbl_segments.customContextMenuRequested.connect(self._on_segment_context_menu)
        vsplit.addWidget(self.tbl_segments)

        # 下半部分：多图素材画廊 + 提示词查看/编辑
        detail_w = QWidget()
        dl = QVBoxLayout(detail_w)
        dl.setContentsMargins(0, 3, 0, 0)
        dl.setSpacing(4)

        self.lbl_ref_warning = QLabel("")
        self.lbl_ref_warning.setStyleSheet(
            "background-color: #FEF2F2; color: #DC2626; border: 1px solid #FCA5A5; border-radius: 4px; padding: 4px 8px; font-weight: bold;"
        )
        self.lbl_ref_warning.setVisible(False)
        dl.addWidget(self.lbl_ref_warning)

        gallery_hdr = QHBoxLayout()
        gallery_hdr.setSpacing(6)
        gallery_hdr.addWidget(QLabel("🖼️ 参考图顺序 (@图片1..N，点击看大图，支持替换/移出/排序)："))
        gallery_hdr.addStretch()
        self.btn_add_seg_img = self._btn("➕ 添加参考图", "#2563EB", "#1D4ED8", compact=True)
        self.btn_add_seg_img.setToolTip("向当前分镜追加 1~N 张参考图（自动按 @imageN 顺排）")
        self.btn_add_seg_img.clicked.connect(self.on_add_current_segment_images)
        gallery_hdr.addWidget(self.btn_add_seg_img)
        self.btn_open_seg_dir = self._btn("📂 分镜目录", "#475569", "#334155", compact=True)
        self.btn_open_seg_dir.setToolTip("在资源管理器中打开当前分镜目录")
        self.btn_open_seg_dir.clicked.connect(self.on_open_current_segment_dir)
        gallery_hdr.addWidget(self.btn_open_seg_dir)
        self.btn_muse_compliance_rework = self._btn("🛡️ AI合规改词", "#E11D48", "#BE123C", compact=True)
        self.btn_muse_compliance_rework.setToolTip(
            "调用「🧩 AI 技能 -> 步7.2 · 故事 · AI 合规改词 (平台受限返修)」所选技能，\n"
            "按《Meta AI 服务条款》1.B 与 Muse 安全规范对本段（或本片全部受限段）深度重构事件语义与西语对白"
        )
        self.btn_muse_compliance_rework.clicked.connect(self.on_ai_compliance_rework_current_or_restricted)
        gallery_hdr.addWidget(self.btn_muse_compliance_rework)
        self.btn_asset_review = self._btn("🖼️ 全部资产备注", "#D97706", "#B45309", compact=True)
        self.btn_asset_review.setToolTip(
            "打开多任务全资产审核弹窗：浏览整个故事的所有图片资产、逐张写修改备注，并支持一键复制全部任务的资产修改指令给 AI"
        )
        self.btn_asset_review.clicked.connect(self.on_open_asset_review_dialog)
        gallery_hdr.addWidget(self.btn_asset_review)
        dl.addLayout(gallery_hdr)

        self.scroll_gallery = QScrollArea()
        self.scroll_gallery.setWidgetResizable(True)
        self.scroll_gallery.setFixedHeight(192)
        self.scroll_gallery.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll_gallery.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.gallery_container = QWidget()
        self.gallery_layout = QHBoxLayout(self.gallery_container)
        self.gallery_layout.setContentsMargins(4, 4, 4, 4)
        self.gallery_layout.setSpacing(8)
        self.gallery_layout.addStretch()
        self.scroll_gallery.setWidget(self.gallery_container)
        dl.addWidget(self.scroll_gallery)

        prompt_bar = QHBoxLayout()
        self.lbl_seg_prompt_hdr = QLabel("📝 分镜提示词 (@imageN → @图片N)：")
        self.lbl_seg_prompt_hdr.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_seg_prompt_hdr.setMinimumWidth(80)
        prompt_bar.addWidget(self.lbl_seg_prompt_hdr, stretch=1)
        prompt_bar.addWidget(QLabel("平台："))
        self.combo_seg_platform = QComboBox()
        self.combo_seg_platform.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_seg_platform.setMinimumContentsLength(10)
        self.combo_seg_platform.setMaximumWidth(210)
        self.combo_seg_platform.view().setMinimumWidth(230)
        fshort_init = flow_model_short_label(self._active_flow_model())
        self._populate_platform_mode_combo(self.combo_seg_platform, fshort_init)
        self.combo_seg_platform.setToolTip("切换当前分镜的生成模型/模式（RH H3 / Flow / Colab H3 / Muse），即时保存")
        self.combo_seg_platform.currentIndexChanged.connect(self._on_detail_platform_changed)
        prompt_bar.addWidget(self.combo_seg_platform)
        prompt_bar.addWidget(QLabel("时长："))
        self.spin_seg_duration = QSpinBox()
        self.spin_seg_duration.setRange(3, 30)
        self.spin_seg_duration.setValue(10)
        self.spin_seg_duration.setSuffix(" 秒")
        prompt_bar.addWidget(self.spin_seg_duration)
        self.btn_upgrade_10s = self._btn("⚡ 改10s(支持7图)", "#D97706", "#B45309", compact=True)
        self.btn_upgrade_10s.setToolTip("当前分镜选用了 Flow 且参考图超过 5 张，点击一键将时长设为 10 秒以支持最多 7 张参考图")
        self.btn_upgrade_10s.setVisible(False)
        self.btn_upgrade_10s.clicked.connect(self.on_upgrade_current_segment_to_10s)
        prompt_bar.addWidget(self.btn_upgrade_10s)
        self.btn_save_and_clear_restrict = self._btn("✅ 保存并解除受限", "#16A34A", "#15803D", compact=True)
        self.btn_save_and_clear_restrict.setToolTip(
            "保存修改后的提示词，并清除本段的「平台限制·需返修」拦截标记，使其立即恢复可重跑状态"
        )
        self.btn_save_and_clear_restrict.setVisible(False)
        self.btn_save_and_clear_restrict.clicked.connect(self.on_save_and_clear_segment_restriction)
        prompt_bar.addWidget(self.btn_save_and_clear_restrict)
        self.btn_save_seg = self._btn("💾 保存提示词", "#0D9488", "#0F766E")
        self.btn_save_seg.clicked.connect(self.on_save_current_segment)
        prompt_bar.addWidget(self.btn_save_seg)
        dl.addLayout(prompt_bar)

        self.txt_seg_prompt = QTextEdit()
        self.txt_seg_prompt.setPlaceholderText("选择一个分镜即可查看或修改本段视频生成提示词...")
        dl.addWidget(self.txt_seg_prompt, stretch=1)

        vsplit.addWidget(detail_w)
        vsplit.setSizes([280, 340])
        lay.addWidget(vsplit, stretch=1)

        self.right_tabs.addTab(tab, "🎞️ 分镜与提示词")

    def _init_rh_hosted_settings_dialog(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("⚙️ 双平台托管、积分上限与固定归位路径设置")
        dlg.resize(540, 360)
        dlg.setMinimumSize(400, 300)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(14, 14, 14, 14)
        v.setSpacing(10)

        box1 = QGroupBox("任务配额与串行调度")
        g1 = QGridLayout(box1)
        g1.setSpacing(8)
        g1.addWidget(QLabel("⚡ H3 每浏览器任务上限："), 0, 0)
        self.spin_rh_per_browser = QSpinBox()
        self.spin_rh_per_browser.setRange(1, 20)
        self.spin_rh_per_browser.setValue(1)
        self.spin_rh_per_browser.setSuffix(" 个")
        self.spin_rh_per_browser.setToolTip("Minimax H3 每天每个账号免费生成 1 次，建议保持 1 个/浏览器")
        self.spin_rh_per_browser.valueChanged.connect(lambda _: self._update_rh_hosted_param_summary())
        g1.addWidget(self.spin_rh_per_browser, 0, 1)

        g1.addWidget(QLabel("🌊 Flow 单号每轮最大积分："), 1, 0)
        self.spin_story_flow_max_points = QSpinBox()
        self.spin_story_flow_max_points.setRange(0, 10000)
        self.spin_story_flow_max_points.setSingleStep(10)
        self.spin_story_flow_max_points.setSpecialValueText("不限制（按号全部剩余积分）")
        self.spin_story_flow_max_points.setSuffix(" 分/号")
        self.spin_story_flow_max_points.setValue(50)
        self.spin_story_flow_max_points.setToolTip(
            "限制单个 Flow 账号每轮最多分配消耗多少积分（默认 50 分：先耗尽免费号 50 积分，避免 Pro 高积分号被一次性榨干；0=不限）"
        )
        self.spin_story_flow_max_points.valueChanged.connect(lambda _: self._save_rh_defaults())
        g1.addWidget(self.spin_story_flow_max_points, 1, 1)

        self.chk_story_flow_pro_fallback = QCheckBox(
            "普通号首轮用尽后，如仍有任务允许高积分号(Pro)按单轮上限继续补刀"
        )
        self.chk_story_flow_pro_fallback.setChecked(True)
        self.chk_story_flow_pro_fallback.stateChanged.connect(lambda _: self._save_rh_defaults())
        g1.addWidget(self.chk_story_flow_pro_fallback, 2, 0, 1, 2)
        v.addWidget(box1)

        box2 = QGroupBox("防休眠定期巡航（避免后台长期无聚焦停滞）")
        g2 = QGridLayout(box2)
        g2.setSpacing(8)
        g2.addWidget(QLabel("单浏览器前台停留："), 0, 0)
        self.spin_rh_cruise_dwell = QDoubleSpinBox()
        self.spin_rh_cruise_dwell.setRange(0.5, 30.0)
        self.spin_rh_cruise_dwell.setSingleStep(0.5)
        self.spin_rh_cruise_dwell.setDecimals(1)
        self.spin_rh_cruise_dwell.setValue(1.5)
        self.spin_rh_cruise_dwell.setSuffix(" 秒")
        self.spin_rh_cruise_dwell.setToolTip("巡航时每个 RunningHub 浏览器窗口置于前台激活停留的秒数")
        self.spin_rh_cruise_dwell.valueChanged.connect(lambda _: self._save_rh_defaults())
        g2.addWidget(self.spin_rh_cruise_dwell, 0, 1)

        g2.addWidget(QLabel("自动循环间隔："), 0, 2)
        self.spin_rh_cruise_interval = QDoubleSpinBox()
        self.spin_rh_cruise_interval.setRange(0.2, 180.0)
        self.spin_rh_cruise_interval.setSingleStep(0.5)
        self.spin_rh_cruise_interval.setDecimals(1)
        self.spin_rh_cruise_interval.setValue(5.0)
        self.spin_rh_cruise_interval.setSuffix(" 分钟")
        self.spin_rh_cruise_interval.setToolTip("支持 0.2~180 分钟：每隔设定的间隔时间自动唤醒生成中浏览器窗口一次并触发下载检测（有 Muse 任务时自动加速至 ≤30s 一轮）")
        self.spin_rh_cruise_interval.valueChanged.connect(lambda v: self._on_rh_cruise_interval_changed(v, from_inline=False))
        g2.addWidget(self.spin_rh_cruise_interval, 0, 3)

        self.chk_rh_auto_cruise = QCheckBox("点击「🚀 开始」或「🌐 单窗并发」后自动启动循环巡航（全部分镜完成后自动停止）")
        self.chk_rh_auto_cruise.setChecked(True)
        self.chk_rh_auto_cruise.stateChanged.connect(lambda _: self._save_rh_defaults())
        g2.addWidget(self.chk_rh_auto_cruise, 1, 0, 1, 4)
        v.addWidget(box2)

        box3 = QGroupBox("📥 固定视频归位根目录（目录下按各任务名称分文件夹存放视频）")
        g3 = QHBoxLayout(box3)
        g3.setSpacing(6)
        self.txt_story_adopt_dir = QLineEdit()
        self.txt_story_adopt_dir.setReadOnly(True)
        self.txt_story_adopt_dir.setPlaceholderText("未设置固定路径（首次点「归位」会自动弹窗选择并保存）")
        g3.addWidget(self.txt_story_adopt_dir, stretch=1)
        b_pick_adopt = self._btn("📂 选择", "#0891B2", "#0E7490", compact=True)
        b_pick_adopt.clicked.connect(self.on_set_adopt_root_dir)
        g3.addWidget(b_pick_adopt)
        b_clr_adopt = self._btn("🧹 清空", "#64748B", "#475569", compact=True)
        b_clr_adopt.clicked.connect(self._clear_story_adopt_root_dir)
        g3.addWidget(b_clr_adopt)
        v.addWidget(box3)

        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_ok = self._btn("✅ 完成", "#16A34A", "#15803D")
        btn_ok.clicked.connect(dlg.accept)
        foot.addWidget(btn_ok)
        v.addLayout(foot)
        self.rh_hosted_settings_dialog = dlg

    def open_rh_hosted_settings_dialog(self):
        if hasattr(self, "rh_hosted_settings_dialog") and self.rh_hosted_settings_dialog:
            self.rh_hosted_settings_dialog.exec()
            self._save_rh_defaults()

    def _current_flow_max_points(self) -> int:
        if hasattr(self, "spin_story_flow_max_points"):
            try:
                return max(0, int(self.spin_story_flow_max_points.value()))
            except Exception:
                pass
        if self.cm:
            try:
                raw_v = getattr(self.cm, "story_flow_max_points", 50)
                return max(0, int(50 if raw_v is None else raw_v))
            except Exception:
                pass
        return 50

    def _current_flow_allow_pro_fallback(self) -> bool:
        if hasattr(self, "chk_story_flow_pro_fallback"):
            try:
                return bool(self.chk_story_flow_pro_fallback.isChecked())
            except Exception:
                pass
        if self.cm:
            return bool(getattr(self.cm, "story_flow_allow_pro_fallback", True))
        return True

    def _update_rh_hosted_param_summary(self):
        if not hasattr(self, "lbl_rh_param_summary"):
            return
        cap = int(self.spin_rh_per_browser.value()) if hasattr(self, "spin_rh_per_browser") else 1
        fl_cap = self._current_flow_max_points()
        fb_tag = "Pro兜底" if self._current_flow_allow_pro_fallback() else "严封顶"
        fl_tag = f"Flow≤{fl_cap}分({fb_tag})" if fl_cap > 0 else "Flow不限分"
        dwell = float(self.spin_rh_cruise_dwell.value()) if hasattr(self, "spin_rh_cruise_dwell") else 1.5
        interval = float(self.spin_rh_cruise_interval.value()) if hasattr(self, "spin_rh_cruise_interval") else 5.0
        auto_tag = "自动巡航" if (hasattr(self, "chk_rh_auto_cruise") and self.chk_rh_auto_cruise.isChecked()) else "手动巡航"
        self.lbl_rh_param_summary.setText(f"H3:{cap}/号 · {fl_tag} · {auto_tag}({interval:.1f}m/{dwell:.1f}s)")

    def _apply_rh_split_orientation(self, orient: str):
        orient = "vertical" if str(orient).lower() == "vertical" else "horizontal"
        self._rh_layout_orientation = orient
        is_v = (orient == "vertical")
        self.rh_split.setOrientation(Qt.Orientation.Vertical if is_v else Qt.Orientation.Horizontal)
        self.rh_split.setSizes([180, 260] if is_v else [490, 490])
        if hasattr(self, "btn_rh_toggle_layout"):
            self.btn_rh_toggle_layout.setText("◫ 左右" if is_v else "⬓ 上下")
            self.btn_rh_toggle_layout.setToolTip("当前上下堆叠，点击切换左右并排" if is_v else "当前左右并排，点击切换上下堆叠")

    def toggle_rh_split_orientation(self):
        cur = getattr(self, "_rh_layout_orientation", "horizontal")
        nxt = "vertical" if cur == "horizontal" else "horizontal"
        self._apply_rh_split_orientation(nxt)
        if self.cm:
            self.cm.rh_hosted_orientation = nxt
            self.cm.save()

    def _init_hosted_subtab(self):
        self._init_rh_hosted_settings_dialog()

        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(5)

        # Row 1: 精简主操作条（4 个分配按钮合为「📌 分配 ▾」，巡航/布局/设置收进「🧰 更多 ▾」）
        bar = QHBoxLayout()
        bar.setSpacing(5)
        self.btn_rh_recognize = self._btn("🔌 识别", "#0EA5E9", "#0284C7", compact=True)
        self.btn_rh_recognize.setToolTip("开启或关闭 Dola / PixVerse / Flow / RunningHub 浏览器连接识别服务（仅识别在线浏览器，不会误读 Agent 页面额度）")
        self.btn_rh_recognize.clicked.connect(self.on_toggle_recognition)
        bar.addWidget(self.btn_rh_recognize)

        self.btn_rh_refresh = self._btn("🔄 刷新额度", "#059669", "#047857", compact=True)
        self.btn_rh_refresh.setToolTip(
            "检测 / 刷新所有在线浏览器额度、积分与冷却状态：\n"
            "• Dola (Seedance 2.0)：检测登录状态与 7 天冷却剩余\n"
            "• PixVerse (V6 · 4s)：检测今日 30 积分（含自动领取每日签到积分）\n"
            "• Google Flow (Omni 1.2)：刷新各账号最新剩余积分\n"
            "• RunningHub H3：历史兼容检测"
        )
        self.btn_rh_refresh.clicked.connect(self.on_rh_refresh_clients)
        bar.addWidget(self.btn_rh_refresh)

        btn_alloc_menu = self._btn("📌 分配 ▾", "#2563EB", "#1D4ED8", compact=True)
        alloc_menu = QMenu(btn_alloc_menu)
        alloc_menu.addAction("📌 分配当前项目未完成分镜").triggered.connect(lambda: self.on_rh_allocate(all_checked=False))
        alloc_menu.addAction("📚 分配所有勾选项目未完成分镜").triggered.connect(lambda: self.on_rh_allocate(all_checked=True))
        alloc_menu.addSeparator()
        alloc_menu.addAction("🎨 仅分配 Muse (10~30s · 插件托管)").triggered.connect(lambda: self.on_rh_allocate_by_engine(STORY_PLATFORM_MUSE))
        alloc_menu.addAction("🌱 仅分配 Dola (Seedance 2.0)").triggered.connect(lambda: self.on_rh_allocate_by_engine(STORY_PLATFORM_DOLA))
        alloc_menu.addAction("🎞️ 仅分配 PixVerse (V6 · 4s)").triggered.connect(lambda: self.on_rh_allocate_by_engine(STORY_PLATFORM_PIXVERSE))
        alloc_menu.addAction("☁️ 仅分配 Colab H3").triggered.connect(lambda: self.on_rh_allocate_by_engine(STORY_PLATFORM_COLAB_H3))
        alloc_menu.addAction("🌊 仅分配口播 (Google Flow)").triggered.connect(lambda: self.on_rh_allocate_by_engine(STORY_PLATFORM_FLOW))
        alloc_menu.addAction("⚡ 仅分配 RH H3（已停用/历史兼容）").triggered.connect(lambda: self.on_rh_allocate_by_engine(STORY_PLATFORM_RUNNINGHUB))
        btn_alloc_menu.setMenu(alloc_menu)
        bar.addWidget(btn_alloc_menu)

        self.btn_rh_start = self._btn("🚀 开始", "#16A34A", "#15803D", compact=True)
        self.btn_rh_start.setToolTip("按分配计划逐个串行上传并启动生成")
        self.btn_rh_start.clicked.connect(self.on_rh_start_run)
        bar.addWidget(self.btn_rh_start)

        self.btn_rh_wave = self._btn("🌐 单窗并发", "#0D9488", "#0F766E", compact=True)
        self.btn_rh_wave.setToolTip(
            "按最大同时在线浏览器数单窗动态调度：每个浏览器独立运行，完成或异常立即单独关闭并补开下一个分身，互不拖累"
        )
        self.btn_rh_wave.clicked.connect(self.on_rh_wave_start)
        bar.addWidget(self.btn_rh_wave)

        self.btn_rh_stop = self._btn("⏹ 停止", "#94A3B8", "#64748B", compact=True)
        self.btn_rh_stop.clicked.connect(self.on_rh_stop_run)
        bar.addWidget(self.btn_rh_stop)
        self._rh_stop_confirm_seq = 0
        self._rh_draining_stop = False
        self._sync_rh_run_stop_buttons()

        self.btn_rh_cruise_loop = self._btn("🔁 巡航", "#0EA5E9", "#0284C7", compact=True)
        self.btn_rh_cruise_loop.setToolTip("按设定的循环间隔持续循环唤醒浏览器窗口并检测下载")
        self.btn_rh_cruise_loop.clicked.connect(lambda: self.start_rh_cruise(loop=True, wait_first=False, manual=True))
        bar.addWidget(self.btn_rh_cruise_loop)

        self.btn_rh_cruise_stop = self._btn("⏹ 停巡", "#DC2626", "#B91C1C", compact=True)
        self.btn_rh_cruise_stop.setEnabled(False)
        self.btn_rh_cruise_stop.clicked.connect(lambda: self.stop_rh_cruise("⏹ 已手动停止巡航"))
        bar.addWidget(self.btn_rh_cruise_stop)

        bar.addStretch(1)

        # 低频按钮保留于隐藏兼容容器并通过「🧰 更多 ▾」访问
        self._rh_legacy_holder = QWidget(tab)
        self._rh_legacy_holder.setVisible(False)
        self.btn_rh_alloc_cur = self._btn("📌 分当前", "#2563EB", "#1D4ED8", compact=True)
        self.btn_rh_alloc_cur.setParent(self._rh_legacy_holder)
        self.btn_rh_alloc_cur.clicked.connect(lambda: self.on_rh_allocate(all_checked=False))
        self.btn_rh_alloc_all = self._btn("📚 分勾选", "#7C3AED", "#6D28D9", compact=True)
        self.btn_rh_alloc_all.setParent(self._rh_legacy_holder)
        self.btn_rh_alloc_all.clicked.connect(lambda: self.on_rh_allocate(all_checked=True))
        self.btn_rh_alloc_only_h3 = self._btn("⚡ 仅正片(H3)", "#0284C7", "#0369A1", compact=True)
        self.btn_rh_alloc_only_h3.setParent(self._rh_legacy_holder)
        self.btn_rh_alloc_only_h3.clicked.connect(lambda: self.on_rh_allocate_by_engine(STORY_PLATFORM_RUNNINGHUB))
        self.btn_rh_alloc_only_flow = self._btn("🌊 仅口播(Flow)", "#0D9488", "#0F766E", compact=True)
        self.btn_rh_alloc_only_flow.setParent(self._rh_legacy_holder)
        self.btn_rh_alloc_only_flow.clicked.connect(lambda: self.on_rh_allocate_by_engine(STORY_PLATFORM_FLOW))
        self.btn_rh_adopt_videos = self._btn("📥 回收下载", "#0891B2", "#0E7490", compact=True)
        self.btn_rh_adopt_videos.setParent(self._rh_legacy_holder)
        self.btn_rh_adopt_videos.clicked.connect(self.on_adopt_videos)
        self.btn_rh_hosted_settings = self._btn("⚙️ 参数", "#475569", "#334155", compact=True)
        self.btn_rh_hosted_settings.setParent(self._rh_legacy_holder)
        self.btn_rh_hosted_settings.clicked.connect(self.open_rh_hosted_settings_dialog)
        self.btn_rh_cruise_once = self._btn("🧭 单次巡航", "#0284C7", "#0369A1")
        self.btn_rh_cruise_once.clicked.connect(self.on_rh_single_cruise)
        self.btn_rh_cruise = self.btn_rh_cruise_once
        self.btn_rh_cruise_once.setParent(self._rh_legacy_holder)
        self.btn_rh_open_site = self._btn("🌐 打开 Runow", "#475569", "#334155")
        self.btn_rh_open_site.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(RUNNINGHUB_RUNOW_URL)))
        self.btn_rh_open_site.setParent(self._rh_legacy_holder)
        self.lbl_rh_param_summary = QLabel("", self._rh_legacy_holder)
        self.btn_rh_toggle_layout = self._btn("⬓ 上下", "#334155", "#1E293B", compact=True)
        self.btn_rh_toggle_layout.setParent(self._rh_legacy_holder)
        self.btn_rh_toggle_layout.clicked.connect(self.toggle_rh_split_orientation)
        self.spin_rh_cruise_interval_inline = QDoubleSpinBox(self._rh_legacy_holder)
        self.spin_rh_cruise_interval_inline.setRange(0.2, 180.0)
        self.spin_rh_cruise_interval_inline.setSingleStep(0.5)
        self.spin_rh_cruise_interval_inline.setDecimals(1)
        self.spin_rh_cruise_interval_inline.setValue(5.0)
        self.spin_rh_cruise_interval_inline.valueChanged.connect(lambda v: self._on_rh_cruise_interval_changed(v, from_inline=True))

        self.btn_rh_more_ops = self._btn("🧰 更多 ▾", "#64748B", "#475569", compact=True)
        rh_more_menu = QMenu(self.btn_rh_more_ops)
        rh_more_menu.addAction("🔄 刷新在线浏览器额度 / 积分").triggered.connect(self.on_rh_refresh_clients)
        act_rh_c1 = rh_more_menu.addAction("🧭 单次巡航全部 RunningHub 浏览器")
        act_rh_c1.triggered.connect(self.btn_rh_cruise_once.click)
        rh_more_menu.addAction("📥 从浏览器下载目录回收分镜视频").triggered.connect(self.on_adopt_videos)
        rh_more_menu.addAction("⬓ 切换双表左右/上下布局").triggered.connect(self.toggle_rh_split_orientation)
        rh_more_menu.addSeparator()
        rh_more_menu.addAction("⚙️ 托管/巡航/积分上限参数设置...").triggered.connect(self._open_unified_story_settings)
        rh_more_menu.addAction("🌱 在浏览器打开 Dola (dola.com)").triggered.connect(lambda: QDesktopServices.openUrl(QUrl(DOLA_URL)))
        rh_more_menu.addAction("🎞️ 在浏览器打开 PixVerse (app.pixverse.ai)").triggered.connect(lambda: QDesktopServices.openUrl(QUrl(PIXVERSE_URL)))
        rh_more_menu.addAction("🌐 在浏览器打开 Runow (runninghub.ai)").triggered.connect(self.btn_rh_open_site.click)
        rh_more_menu.aboutToShow.connect(lambda: act_rh_c1.setEnabled(self.btn_rh_cruise_once.isEnabled()))
        self.btn_rh_more_ops.setMenu(rh_more_menu)
        bar.addWidget(self.btn_rh_more_ops)
        lay.addLayout(bar)

        # Row 2: 紧凑状态与多引擎分批分组选择（Dola / PixVerse / Flow / RH）
        stat_row = QHBoxLayout()
        stat_row.setSpacing(6)
        self.lbl_rh_conn = QLabel("⚪ 未开启识别")
        self.lbl_rh_conn.setStyleSheet("font-size: 11px; font-weight: bold;")
        stat_row.addWidget(self.lbl_rh_conn)

        self.lbl_rh_summary = QLabel("共 0 个托管分镜")
        self.lbl_rh_summary.setStyleSheet("font-size: 11px; color: #5D4037;")
        stat_row.addWidget(self.lbl_rh_summary)

        lbl_dwg = QLabel("🌱Dola:")
        lbl_dwg.setStyleSheet("font-size: 11px; font-weight: bold; color: #0284C7;")
        stat_row.addWidget(lbl_dwg)
        self.combo_dola_browser_group = QComboBox()
        self.combo_dola_browser_group.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_dola_browser_group.setMinimumWidth(78)
        self.combo_dola_browser_group.setMaximumWidth(118)
        self.combo_dola_browser_group.setStyleSheet("font-size: 11px;")
        self.combo_dola_browser_group.currentIndexChanged.connect(self._on_dola_browser_group_changed)
        stat_row.addWidget(self.combo_dola_browser_group)

        lbl_pxwg = QLabel("🎞️PX:")
        lbl_pxwg.setStyleSheet("font-size: 11px; font-weight: bold; color: #BE185D;")
        stat_row.addWidget(lbl_pxwg)
        self.combo_pixverse_browser_group = QComboBox()
        self.combo_pixverse_browser_group.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_pixverse_browser_group.setMinimumWidth(78)
        self.combo_pixverse_browser_group.setMaximumWidth(118)
        self.combo_pixverse_browser_group.setStyleSheet("font-size: 11px;")
        self.combo_pixverse_browser_group.currentIndexChanged.connect(self._on_pixverse_browser_group_changed)
        stat_row.addWidget(self.combo_pixverse_browser_group)

        lbl_fwg = QLabel("🌊Flow:")
        lbl_fwg.setStyleSheet("font-size: 11px; font-weight: bold; color: #0F766E;")
        stat_row.addWidget(lbl_fwg)
        self.combo_flow_browser_group = QComboBox()
        self.combo_flow_browser_group.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_flow_browser_group.setMinimumWidth(78)
        self.combo_flow_browser_group.setMaximumWidth(118)
        self.combo_flow_browser_group.setStyleSheet("font-size: 11px;")
        self.combo_flow_browser_group.currentIndexChanged.connect(self._on_flow_browser_group_changed)
        stat_row.addWidget(self.combo_flow_browser_group)

        lbl_rwg = QLabel("⚡RH:")
        lbl_rwg.setStyleSheet("font-size: 11px; font-weight: bold; color: #64748B;")
        stat_row.addWidget(lbl_rwg)
        self.combo_rh_browser_group = QComboBox()
        self.combo_rh_browser_group.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_rh_browser_group.setMinimumWidth(78)
        self.combo_rh_browser_group.setMaximumWidth(118)
        self.combo_rh_browser_group.setStyleSheet("font-size: 11px;")
        self.combo_rh_browser_group.currentIndexChanged.connect(self._on_rh_browser_group_changed)
        stat_row.addWidget(self.combo_rh_browser_group)

        self.lbl_rh_cruise_status = QLabel("巡航待机")
        self.lbl_rh_cruise_status.setStyleSheet("color: #475569; font-weight: bold; font-size: 11px;")
        stat_row.addWidget(self.lbl_rh_cruise_status)

        self.lbl_rh_wave_status = QLabel("")
        self.lbl_rh_wave_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_rh_wave_status.setStyleSheet("color: #0D9488; font-weight: bold; font-size: 11px;")
        stat_row.addWidget(self.lbl_rh_wave_status, stretch=1)
        self._update_rh_hosted_param_summary()
        lay.addLayout(stat_row)

        # 双表工作区（默认左右并排，可一键切上下）
        self.rh_split = QSplitter(Qt.Orientation.Horizontal)

        bw = QWidget()
        bl = QVBoxLayout(bw)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(3)
        bhdr = CompactPaneHeader("🌐 在线浏览器 (Dola · PixVerse · Flow · Colab · RH)")
        self.btn_rh_locate = self._btn("📍 定位", "#B45309", "#92400E", compact=True)
        self.btn_rh_locate.clicked.connect(self.on_rh_locate_selected)
        bhdr.add_widget(self.btn_rh_locate)
        self.btn_rh_close_used = self._btn("🗑️ 关已用完", "#E11D48", "#BE123C", compact=True)
        self.btn_rh_close_used.setToolTip("一键关闭今日免费额度已用完的 RunningHub 浏览器窗口")
        self.btn_rh_close_used.clicked.connect(self.on_rh_close_used_browsers)
        bhdr.add_widget(self.btn_rh_close_used)
        bl.addWidget(bhdr)

        self.tbl_rh_browsers = QTableWidget(0, 7)
        self.tbl_rh_browsers.setHorizontalHeaderLabels(["状态 / 平台", "浏览器ID（双击跳转）", "配置", "账号", "免费额度 / 积分", "分配", "进度"])
        bh = self.tbl_rh_browsers.horizontalHeader()
        for col in range(7):
            bh.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch if col in (1, 3, 6) else QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_rh_browsers.verticalHeader().setVisible(False)
        self.tbl_rh_browsers.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_rh_browsers.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_rh_browsers.cellDoubleClicked.connect(self._on_rh_browser_double_clicked)
        bl.addWidget(self.tbl_rh_browsers)
        self.rh_split.addWidget(bw)

        tw = QWidget()
        tl = QVBoxLayout(tw)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(3)
        thdr = CompactPaneHeader("📦 托管分镜队列")
        self.btn_rh_clear = self._btn("🧹 清空分配", "#6B7280", "#4B5563", compact=True)
        self.btn_rh_clear.clicked.connect(self.on_rh_clear_plan)
        thdr.add_widget(self.btn_rh_clear)
        tl.addWidget(thdr)

        self.tbl_rh_tasks = QTableWidget(0, 7)
        self.tbl_rh_tasks.setHorizontalHeaderLabels(["项目", "分镜", "时长", "图", "分配浏览器（双击跳转）", "状态", "结果 / 路径"])
        th = self.tbl_rh_tasks.horizontalHeader()
        for col in range(7):
            th.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch if col in (0, 1, 4, 6) else QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_rh_tasks.verticalHeader().setVisible(False)
        self.tbl_rh_tasks.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_rh_tasks.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_rh_tasks.cellDoubleClicked.connect(self._on_rh_task_double_clicked)
        tl.addWidget(self.tbl_rh_tasks)
        self.rh_split.addWidget(tw)

        init_orient = getattr(self.cm, "rh_hosted_orientation", "horizontal") if self.cm else "horizontal"
        self._apply_rh_split_orientation(init_orient)
        lay.addWidget(self.rh_split, stretch=1)

        # 默认折叠的底部日志抽屉（顶部实时展示最新 1 条日志）
        self.rh_log_drawer = CollapsibleLogDrawer("多引擎托管日志", default_expanded=False, max_height=130, parent=self)
        self.txt_rh_log = self.rh_log_drawer.text_edit
        lay.addWidget(self.rh_log_drawer)

        self.right_tabs.addTab(tab, "🤖 多引擎托管")

    # ──────────────────────────────────────────────
    # 配置持久化
    # ──────────────────────────────────────────────
    def get_story_root_dir(self) -> str:
        if self.cm:
            return str(getattr(self.cm, "story_root_dir", "") or "").strip()
        return self.txt_root_dir.text().strip()

    def _current_rh_defaults(self) -> dict:
        return {
            "model": self.combo_rh_model.currentText() or DEFAULT_RH_MODEL,
            "mode": self.combo_rh_mode.currentText() or DEFAULT_RH_MODE,
            "aspect_ratio": self.combo_rh_ratio.currentText() or DEFAULT_RH_RATIO,
            "resolution": self.combo_rh_res.currentText() or DEFAULT_RH_RESOLUTION,
            "flow_model": (self.combo_flow_model.currentText() if hasattr(self, "combo_flow_model") else "") or DEFAULT_FLOW_STORY_MODEL,
            "flow_mode": DEFAULT_FLOW_STORY_MODE,
            "flow_aspect_ratio": (self.combo_flow_ratio.currentText() if hasattr(self, "combo_flow_ratio") else "") or DEFAULT_FLOW_STORY_RATIO,
            "flow_resolution": (self.combo_flow_res.currentText() if hasattr(self, "combo_flow_res") else "") or DEFAULT_FLOW_STORY_RESOLUTION,
            "config_manager": self.cm,
        }

    def get_story_adopt_root_dir(self) -> str:
        if self.cm:
            saved = str(getattr(self.cm, "story_adopt_root_dir", "") or "").strip()
            if saved:
                return saved
        return str(getattr(self, "_last_adopt_dir", "") or "").strip()

    def set_story_adopt_root_dir(self, path_str: str):
        cleaned = str(path_str or "").strip()
        self._last_adopt_dir = cleaned
        if self.cm:
            self.cm.story_adopt_root_dir = cleaned
            self.cm.save()
        self._update_adopt_dir_ui()

    def _clear_story_adopt_root_dir(self):
        self.set_story_adopt_root_dir("")
        self._log_rh("🧹 已清空固定视频归位根目录，下次点「归位」时会重新询问路径")

    def _update_adopt_dir_ui(self):
        saved = self.get_story_adopt_root_dir()
        if hasattr(self, "txt_story_adopt_dir"):
            self.txt_story_adopt_dir.setText(saved)
        if saved:
            tip = (
                f"一键将所有任务的视频从固定归位目录自动归位到各自 videos/ 文件夹（不弹窗）\n"
                f"当前固定路径：{saved}\n"
                "目录结构：<固定路径>/<任务名称>/*.mp4"
            )
            cfg_tip = f"更改固定视频归位目录\n当前：{saved}"
        else:
            tip = "一键归位视频：尚未设置固定路径，首次点击会弹窗选择并永久记住该路径"
            cfg_tip = "设置固定视频归位根目录（目录下按各任务名称分文件夹存放视频）"
        for btn_name in ("btn_adopt_videos", "btn_rh_adopt_videos"):
            b = getattr(self, btn_name, None)
            if b is not None:
                b.setToolTip(tip)
        if hasattr(self, "btn_set_adopt_dir"):
            self.btn_set_adopt_dir.setToolTip(cfg_tip)

    def _load_config_into_ui(self):
        if not self.cm:
            return
        self.txt_root_dir.setText(str(getattr(self.cm, "story_root_dir", "") or ""))
        if hasattr(self, "_apply_muse_exec_mode_ui"):
            self._apply_muse_exec_mode_ui()
        if hasattr(self, "_sync_muse_sheet_poll_timer"):
            self._sync_muse_sheet_poll_timer()
        for combo, attr, default in (
            (self.combo_rh_model, "rh_model", DEFAULT_RH_MODEL),
            (self.combo_rh_mode, "rh_mode", DEFAULT_RH_MODE),
            (self.combo_rh_ratio, "rh_aspect_ratio", DEFAULT_RH_RATIO),
            (self.combo_rh_res, "rh_resolution", DEFAULT_RH_RESOLUTION),
            (getattr(self, "combo_flow_model", None), "story_flow_model", DEFAULT_FLOW_STORY_MODEL),
            (getattr(self, "combo_flow_ratio", None), "story_flow_aspect_ratio", DEFAULT_FLOW_STORY_RATIO),
            (getattr(self, "combo_flow_res", None), "story_flow_resolution", DEFAULT_FLOW_STORY_RESOLUTION),
        ):
            if combo is None:
                continue
            combo.blockSignals(True)
            val = str(getattr(self.cm, attr, default) or default)
            idx = combo.findText(val)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            combo.blockSignals(False)
        self.rh_wave_group = str(getattr(self.cm, "story_rh_browser_group", "__ALL__") or "__ALL__")
        self.flow_wave_group = str(getattr(self.cm, "story_flow_browser_group", "__ALL__") or "__ALL__")
        self.dola_wave_group = str(getattr(self.cm, "story_dola_browser_group", "__ALL__") or "__ALL__")
        self.pixverse_wave_group = str(getattr(self.cm, "story_pixverse_browser_group", "__ALL__") or "__ALL__")
        self.muse_wave_group = str(getattr(self.cm, "story_muse_browser_group", "Muse分组") or "Muse分组")
        if hasattr(self, "spin_story_flow_max_points"):
            self.spin_story_flow_max_points.blockSignals(True)
            raw_fmp = getattr(self.cm, "story_flow_max_points", 50)
            self.spin_story_flow_max_points.setValue(max(0, min(10000, int(50 if raw_fmp is None else raw_fmp))))
            self.spin_story_flow_max_points.blockSignals(False)
        if hasattr(self, "chk_story_flow_pro_fallback"):
            self.chk_story_flow_pro_fallback.blockSignals(True)
            self.chk_story_flow_pro_fallback.setChecked(bool(getattr(self.cm, "story_flow_allow_pro_fallback", True)))
            self.chk_story_flow_pro_fallback.blockSignals(False)
        saved_adopt = str(getattr(self.cm, "story_adopt_root_dir", "") or "").strip()
        if saved_adopt:
            self._last_adopt_dir = saved_adopt
        if hasattr(self, "spin_rh_cruise_dwell"):
            self.spin_rh_cruise_dwell.blockSignals(True)
            self.spin_rh_cruise_dwell.setValue(float(getattr(self.cm, "rh_cruise_dwell", 1.5) or 1.5))
            self.spin_rh_cruise_dwell.blockSignals(False)
        interval_val = float(getattr(self.cm, "rh_cruise_interval", 5.0) or 5.0)
        if hasattr(self, "spin_rh_cruise_interval"):
            self.spin_rh_cruise_interval.blockSignals(True)
            self.spin_rh_cruise_interval.setValue(interval_val)
            self.spin_rh_cruise_interval.blockSignals(False)
        if hasattr(self, "spin_rh_cruise_interval_inline"):
            self.spin_rh_cruise_interval_inline.blockSignals(True)
            self.spin_rh_cruise_interval_inline.setValue(interval_val)
            self.spin_rh_cruise_interval_inline.blockSignals(False)
        if hasattr(self, "chk_rh_auto_cruise"):
            self.chk_rh_auto_cruise.blockSignals(True)
            self.chk_rh_auto_cruise.setChecked(bool(getattr(self.cm, "rh_auto_cruise", True)))
            self.chk_rh_auto_cruise.blockSignals(False)
        self._update_rh_gen_params_btn()
        self._update_rh_hosted_param_summary()
        self._update_adopt_dir_ui()

    def _on_rh_cruise_interval_changed(self, value: float, *, from_inline: bool = False):
        val = float(value or 5.0)
        if from_inline and hasattr(self, "spin_rh_cruise_interval"):
            self.spin_rh_cruise_interval.blockSignals(True)
            self.spin_rh_cruise_interval.setValue(val)
            self.spin_rh_cruise_interval.blockSignals(False)
        elif (not from_inline) and hasattr(self, "spin_rh_cruise_interval_inline"):
            self.spin_rh_cruise_interval_inline.blockSignals(True)
            self.spin_rh_cruise_interval_inline.setValue(val)
            self.spin_rh_cruise_interval_inline.blockSignals(False)
        self._save_rh_defaults()
        if self._rh_cruise_active and self._rh_cruise_loop and self._rh_cruise_wait_timer.isActive():
            wait_sec = max(5.0, val * 60.0)
            base_t = self._rh_cruise_round_finished_at or time.time()
            self._rh_cruise_next_deadline = base_t + wait_sec
            self._rh_cruise_wait_tick()

    def _save_rh_defaults(self):
        self._update_rh_gen_params_btn()
        self._update_rh_hosted_param_summary()
        if not self.cm:
            return
        self.cm.rh_model = self.combo_rh_model.currentText() or DEFAULT_RH_MODEL
        self.cm.rh_mode = self.combo_rh_mode.currentText() or DEFAULT_RH_MODE
        self.cm.rh_aspect_ratio = self.combo_rh_ratio.currentText() or DEFAULT_RH_RATIO
        self.cm.rh_resolution = self.combo_rh_res.currentText() or DEFAULT_RH_RESOLUTION
        if hasattr(self, "combo_flow_model"):
            self.cm.story_flow_model = self.combo_flow_model.currentText() or DEFAULT_FLOW_STORY_MODEL
        if hasattr(self, "combo_flow_ratio"):
            self.cm.story_flow_aspect_ratio = self.combo_flow_ratio.currentText() or DEFAULT_FLOW_STORY_RATIO
        if hasattr(self, "combo_flow_res"):
            self.cm.story_flow_resolution = self.combo_flow_res.currentText() or DEFAULT_FLOW_STORY_RESOLUTION
        if hasattr(self, "spin_story_flow_max_points"):
            self.cm.story_flow_max_points = max(0, min(10000, int(self.spin_story_flow_max_points.value())))
        if hasattr(self, "chk_story_flow_pro_fallback"):
            self.cm.story_flow_allow_pro_fallback = bool(self.chk_story_flow_pro_fallback.isChecked())
        if hasattr(self, "spin_rh_cruise_dwell"):
            self.cm.rh_cruise_dwell = float(self.spin_rh_cruise_dwell.value())
        if hasattr(self, "spin_rh_cruise_interval"):
            self.cm.rh_cruise_interval = float(self.spin_rh_cruise_interval.value())
        if hasattr(self, "chk_rh_auto_cruise"):
            self.cm.rh_auto_cruise = bool(self.chk_rh_auto_cruise.isChecked())
        self.cm.save()

    # ──────────────────────────────────────────────
    # 项目扫描与展示
    # ──────────────────────────────────────────────
    def on_select_story_root(self):
        cur = self.get_story_root_dir()
        picked = QFileDialog.getExistingDirectory(self, "选择 RunningHub 故事任务根目录", cur or "")
        if not picked:
            return
        self.txt_root_dir.setText(picked)
        if self.cm:
            self.cm.story_root_dir = picked
            self.cm.save()
        self.reload_story_projects()

    @staticmethod
    def _compute_story_fs_signature(root_dir: Path) -> tuple:
        """Cheaply fingerprints story folder structure/media, ignoring edit_notes.json & AI*.md."""
        if not root_dir.is_dir():
            return ()
        sig = []
        try:
            proj_dirs = sorted(
                [d for d in root_dir.iterdir() if d.is_dir() and not d.name.startswith(".") and d.name.lower() not in HELPER_DIR_NAMES],
                key=lambda d: d.name.lower(),
            )
        except OSError:
            return ()
        for pd in proj_dirs:
            p_entries = []
            v_entries = []
            outline_mtime = 0
            outline_f = pd / "story_outline.txt"
            if outline_f.is_file():
                try:
                    outline_mtime = int(outline_f.stat().st_mtime_ns)
                except OSError:
                    pass
            vdir = pd / "videos"
            if vdir.is_dir():
                try:
                    for vf in sorted(vdir.iterdir(), key=lambda p: p.name.lower()):
                        if vf.is_file() and vf.suffix.lower() == ".mp4":
                            st = vf.stat()
                            v_entries.append((vf.name, int(st.st_size), int(st.st_mtime_ns)))
                except OSError:
                    pass
            try:
                for sd in sorted(pd.iterdir(), key=lambda d: d.name.lower()):
                    if not sd.is_dir() or sd.name.startswith(".") or sd.name.lower() in HELPER_DIR_NAMES:
                        continue
                    files_cnt = 0
                    max_mt = 0
                    for sf in sd.iterdir():
                        if sf.is_file() and not sf.name.startswith("."):
                            files_cnt += 1
                            try:
                                mt = int(sf.stat().st_mtime_ns)
                                if mt > max_mt:
                                    max_mt = mt
                            except OSError:
                                pass
                    p_entries.append((sd.name, files_cnt, max_mt))
            except OSError:
                pass
            sig.append((pd.name, outline_mtime, tuple(v_entries), tuple(p_entries)))
        return tuple(sig)

    def _schedule_fs_reload(self, *_args):
        if getattr(self, "_reloading_fs", False):
            return
        if time.monotonic() < getattr(self, "_ignore_fs_until", 0.0):
            return
        if not self.get_story_root_dir():
            return
        if hasattr(self, "_fs_debounce_timer") and self._fs_debounce_timer is not None:
            self._fs_debounce_timer.start(600)

    def _suppress_fs_watcher_for_self_write(self):
        """写入本地备注文件前提前屏蔽 QFileSystemWatcher，避免自写自扫引发卡顿。"""
        self._ignore_fs_until = time.monotonic() + 3.0

    def _on_fs_reload_timeout(self):
        if getattr(self, "_reloading_fs", False):
            return
        if time.monotonic() < getattr(self, "_ignore_fs_until", 0.0):
            return
        if not self.isVisible():
            self._fs_reload_dirty = True
            return
        root_str = self.get_story_root_dir()
        if not root_str:
            return
        new_sig = self._compute_story_fs_signature(Path(root_str))
        if self._last_fs_signature is not None and new_sig == self._last_fs_signature:
            return
        self.reload_story_projects(from_watcher=True)

    def _update_fs_watcher(self):
        watcher = getattr(self, "_fs_watcher", None)
        if watcher is None:
            return
        desired_dirs = []
        seen_d = set()

        def _add_dir(p_str: str):
            if not p_str:
                return
            p = Path(p_str)
            if p.is_dir():
                rp = str(p.resolve())
                if rp not in seen_d:
                    seen_d.add(rp)
                    desired_dirs.append(rp)

        desired_files = []
        seen_f = set()

        def _add_file(p_str: str):
            if not p_str:
                return
            p = Path(p_str)
            if p.is_file():
                rp = str(p.resolve())
                if rp not in seen_f:
                    seen_f.add(rp)
                    desired_files.append(rp)

        root_str = self.get_story_root_dir()
        _add_dir(root_str)
        # 仅监控根目录 + 当前选中的 1 个活动故事项目，避免同时持有所有项目的 Windows 目录句柄导致外部无法移动文件夹
        active_proj = self.current_project or (self.projects[0] if self.projects else None)
        if active_proj:
            pdir = active_proj.get("dir") or ""
            _add_dir(pdir)
            if pdir:
                _add_dir(str(Path(pdir) / "videos"))
                _add_dir(str(Path(pdir) / "merged"))
                _add_file(str(Path(pdir) / "story_outline.txt"))
            for seg in (active_proj.get("segments") or []):
                _add_dir(seg.get("dir") or "")
                _add_file(seg.get("prompt_file") or "")

        desired_dirs = desired_dirs[:300]
        desired_files = desired_files[:150]

        try:
            cur_dirs = set(watcher.directories())
            want_dirs = set(desired_dirs)
            rem_dirs = list(cur_dirs - want_dirs)
            add_dirs = list(want_dirs - cur_dirs)
            if rem_dirs:
                watcher.removePaths(rem_dirs)
            if add_dirs:
                watcher.addPaths(add_dirs)

            cur_files = set(watcher.files())
            want_files = set(desired_files)
            rem_files = list(cur_files - want_files)
            add_files = list(want_files - cur_files)
            if rem_files:
                watcher.removePaths(rem_files)
            if add_files:
                watcher.addPaths(add_files)
        except Exception:
            pass

    def release_project_locks(self, target_dirs: list[Path] | None = None) -> None:
        """
        在移动/归档项目目录前主动释放本软件持有的全部 Windows 目录与媒体文件句柄：
        - 停止防抖定时器并屏蔽监控重扫；
        - 卸载 QMediaPlayer 视频源并等待首帧解码线程退出；
        - 从 QFileSystemWatcher 移除相关（含根目录及目标子目录）监控句柄。
        """
        self._ignore_fs_until = time.monotonic() + 5.0
        self._flush_final_review_save()
        if hasattr(self, "_fs_debounce_timer") and self._fs_debounce_timer is not None:
            try:
                self._fs_debounce_timer.stop()
            except Exception:
                pass
        if hasattr(self, "review_widget") and self.review_widget is not None:
            try:
                self.review_widget.release_media()
            except Exception:
                pass

        # 释放目标路径及根目录上的监控句柄，避免父/子目录 ReadDirectoryChangesW 阻塞重命名移动
        watcher = getattr(self, "_fs_watcher", None)
        if watcher is not None:
            if target_dirs is None:
                release_watcher_paths_under(watcher, None)
            else:
                release_watcher_paths_under(watcher, target_dirs)
                root_str = self.get_story_root_dir()
                if root_str:
                    release_watcher_paths_under(watcher, [Path(root_str)])

        if self.current_project and target_dirs is not None:
            cur_d = str(self.current_project.get("dir") or "").strip()
            if cur_d:
                try:
                    cur_p = Path(cur_d).resolve()
                    if any(cur_p == Path(t).resolve() or cur_p.is_relative_to(Path(t).resolve()) for t in target_dirs):
                        if hasattr(self, "review_widget") and self.review_widget is not None:
                            self.review_widget.set_project(None)
                        self.current_project = None
                except OSError:
                    pass

    def on_manual_refresh_story(self):
        self.reload_story_projects(from_watcher=False)
        proj_cnt = len(self.projects or [])
        seg_cnt = len((self.current_project or {}).get("segments") or [])
        msg = f"🔄 已重新扫描目录：共 {proj_cnt} 个故事项目"
        if self.current_project:
            msg += f"，当前项目 {seg_cnt} 个分镜"
        if hasattr(self, "lbl_copy_banner"):
            self.lbl_copy_banner.setText(msg)
            self.lbl_copy_banner.setVisible(True)
        self._log_rh(msg)

    def reload_story_projects(self, from_watcher: bool = False):
        if getattr(self, "_reloading_fs", False):
            return
        if from_watcher and hasattr(self, "txt_seg_prompt") and self.txt_seg_prompt.hasFocus():
            if hasattr(self, "_fs_debounce_timer") and self._fs_debounce_timer is not None:
                self._fs_debounce_timer.start(1500)
            return

        self._reloading_fs = True
        try:
            root_str = self.get_story_root_dir()
            prev_dir = self.current_project.get("dir") if self.current_project else ""
            prev_seg_idx = self.current_segment_index
            prev_media_key = [
                (s.get("name"), s.get("video_path"))
                for s in ((self.current_project or {}).get("segments") or [])
            ]

            checked_dirs = set()
            for i in range(self.list_projects.count()):
                it = self.list_projects.item(i)
                if it and it.checkState() == Qt.CheckState.Checked:
                    checked_dirs.add(it.data(Qt.ItemDataRole.UserRole))

            root_path = Path(root_str) if root_str else None
            self.projects = scan_story_root(root_path, default_flow_model=self._active_flow_model()) if root_path else []
            self._last_story_scan_at = time.monotonic()
            self._last_fs_signature = self._compute_story_fs_signature(root_path) if root_path else ()
            chosen_proj = self._rebuild_story_project_list(preserve_checked=checked_dirs, preferred_dir=prev_dir)
            if chosen_proj is not None:
                keep_review_playback = False
                if (
                    from_watcher
                    and prev_dir
                    and chosen_proj.get("dir") == prev_dir
                    and hasattr(self, "review_widget")
                    and self.right_tabs.currentWidget() is self.review_widget
                ):
                    new_media_key = [
                        (s.get("name"), s.get("video_path"))
                        for s in (chosen_proj.get("segments") or [])
                    ]
                    keep_review_playback = (new_media_key == prev_media_key)
                self._display_project(chosen_proj, keep_seg_idx=prev_seg_idx, sync_review=not keep_review_playback)
            else:
                self._display_project(None)
            self._update_fs_watcher()
        finally:
            self._reloading_fs = False
        try:
            self.story_projects_reloaded.emit(list(self.projects))
        except Exception:
            pass

    def select_project_by_dir(self, target_dir: str) -> bool:
        """按目录路径选中左侧故事视频项目（供 GPT 生图页右键跳转使用）。"""
        raw = str(target_dir or "").strip()
        if not raw:
            return False
        if not self.projects and self.get_story_root_dir():
            self.reload_story_projects(from_watcher=False)
        try:
            target_key = str(Path(raw).resolve()).lower()
        except OSError:
            target_key = raw.lower()
        for i in range(self.list_projects.count()):
            it = self.list_projects.item(i)
            if not it:
                continue
            item_dir = str(it.data(Qt.ItemDataRole.UserRole) or "").strip()
            if not item_dir:
                continue
            try:
                cur_key = str(Path(item_dir).resolve()).lower()
            except OSError:
                cur_key = item_dir.lower()
            if cur_key == target_key:
                self.list_projects.setCurrentRow(i)
                self.list_projects.scrollToItem(it)
                return True
        return False

    def _set_all_checked(self, checked: bool):
        st = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.list_projects.count()):
            it = self.list_projects.item(i)
            if it:
                it.setCheckState(st)

    def _checked_projects(self) -> list[dict]:
        by_dir = {p["dir"]: p for p in self.projects}
        out = []
        for i in range(self.list_projects.count()):
            it = self.list_projects.item(i)
            if it and it.checkState() == Qt.CheckState.Checked:
                p = by_dir.get(it.data(Qt.ItemDataRole.UserRole))
                if p:
                    out.append(p)
        return out

    def _read_project_final_review_status(self, proj_dir: str) -> str:
        try:
            notes_file = Path(proj_dir) / "edit_notes.json"
            if not notes_file.is_file():
                return "pending"
            data = json.loads(notes_file.read_text(encoding="utf-8"))
            fr = (data.get("final_review") or {}) if isinstance(data, dict) else {}
            st = str(fr.get("status") or "pending").strip().lower()
            return st if st in ("approved", "reedit", "pending") else "pending"
        except Exception:
            return "pending"

    def _is_story_project_ai_or_merging(self, proj: dict) -> bool:
        pdir = str(proj.get("dir") or "")
        pdir_key = self._norm_dir_key(pdir)
        if self._local_merging_dir and self._norm_dir_key(self._local_merging_dir) == pdir_key:
            return True
        ej = self._ai_edit_jobs_by_dir.get(pdir_key)
        if isinstance(ej, dict) and str(ej.get("status") or "").lower() in ("queued", "running"):
            return True
        if self.agy_runner is not None:
            if self.agy_runner.get_project_queue_state(proj.get("name") or "", pdir) is not None:
                return True
        return False

    def _matches_story_filter(self, proj: dict) -> bool:
        flt = getattr(self, "_story_filter_mode", "all") or "all"
        if flt == "all":
            return True
        has_merged = bool(proj.get("ai_merged_video_path") or proj.get("merged_video_path"))
        is_collected = bool(proj.get("merged_collected"))
        has_any_merged = has_merged or is_collected
        done = int(proj.get("completed_segments") or 0)
        if flt == "has_merged":
            return has_merged
        if flt == "collected":
            return is_collected
        if flt == "any_merged":
            return has_any_merged
        if flt == "no_merged":
            return not has_any_merged
        if flt == "has_video":
            return done > 0 or has_any_merged
        if flt == "no_video":
            return done == 0 and not has_any_merged
        if flt == "ai_busy":
            return self._is_story_project_ai_or_merging(proj)
        return True

    def _apply_story_project_item_visuals(self, item: QListWidgetItem, proj: dict):
        """Renders unified, high-clarity 2-line badges for final merged video, date-collected marker, segment videos, local merge, and AI queue."""
        pname = str(proj.get("name") or "")
        pdir = str(proj.get("dir") or "")
        pdir_key = self._norm_dir_key(pdir)
        total = int(proj.get("total_segments") or 0)
        done = int(proj.get("completed_segments") or 0)
        merged_path = str(proj.get("ai_merged_video_path") or proj.get("merged_video_path") or "").strip()
        has_merged = bool(merged_path and Path(merged_path).is_file())
        is_collected = bool((not has_merged) and proj.get("merged_collected"))
        collected_info = proj.get("merged_collected_info") or {}
        collected_date = str(collected_info.get("date") or "")
        notes_meta = None
        if pdir:
            try:
                notes_meta = load_project_edit_notes(pdir, pname)
            except Exception:
                notes_meta = None
        fr_status = self._read_project_final_review_status(pdir) if (has_merged or is_collected) else "pending"
        bgm_cfg = normalize_bgm_config((notes_meta or {}).get("bgm_config") if isinstance(notes_meta, dict) else None)
        bgm_mode = bgm_cfg.get("mode", "none")
        bgm_badge_map = {
            "ai_auto_library": " · 🤖自动配乐",
            "library": " · 📚已选曲",
            "generate": " · ✨生乐",
            "song_lead": " · 🎤主唱",
        }
        bgm_tag = bgm_badge_map.get(bgm_mode, "")
        bgm_tip_map = {
            "ai_auto_library": "🤖 AI 从本地音乐库自动匹配",
            "library": f"📚 指定本地音乐：{bgm_cfg.get('bgm_title') or Path(bgm_cfg['bgm_path']).name if bgm_cfg.get('bgm_path') else '未选曲'}",
            "generate": f"✨ Gemini 生成配乐（{bgm_cfg.get('bgm_task_id') or '待排单'}）",
            "song_lead": f"🎤 歌曲主唱音轨：{bgm_cfg.get('bgm_title') or '未选曲'}",
            "none": "⚪ 无配乐",
        }
        bgm_tip = bgm_tip_map.get(bgm_mode, "⚪ 无配乐")

        # 1. Video availability tag
        if total == 0:
            vid_tag = "📁空/仅大纲"
        elif done >= total:
            vid_tag = f"✅全视频({done}/{total})"
        elif done > 0:
            vid_tag = f"🟡有视频({done}/{total})"
        else:
            vid_tag = f"⚪无视频(0/{total})"

        # 2. Final merged / collected tag
        merged_tag = ""
        if has_merged:
            if fr_status == "approved":
                merged_tag = " · ✅成品过关"
            elif fr_status == "reedit":
                merged_tag = " · 🔁需AI重剪"
            else:
                merged_tag = " · 🏆已出成片"
        elif is_collected:
            short_d = collected_date[5:] if len(collected_date) == 10 else collected_date
            merged_tag = f" · 📦已归位({short_d})" if short_d else " · 📦已归位"

        # 3. Live local merge / AI edit render / Antigravity queue tag
        ej = self._ai_edit_jobs_by_dir.get(pdir_key)
        ej_active = isinstance(ej, dict) and str(ej.get("status") or "").lower() in ("queued", "running")
        local_merging = bool(self._local_merging_dir and self._norm_dir_key(self._local_merging_dir) == pdir_key)
        active_ai = (
            self.agy_runner.get_project_queue_state(pname, pdir)
            if self.agy_runner is not None
            else None
        )
        ai_st = str((active_ai or {}).get("status") or "")
        ai_stage = str((active_ai or {}).get("stage") or "")

        ai_tag = ""
        prefix = (
            "📁" if total == 0
            else ("🏆" if has_merged else ("📦" if is_collected else ("✅" if done >= total else ("🟡" if done > 0 else "⚪"))))
        )
        bg_hex = ""
        fg_hex = ""

        if ej_active:
            pct = int(ej.get("progress") or 0)
            prefix = "🎬"
            ai_tag = f" · 🎬合并中 {pct}%"
            bg_hex, fg_hex = "#DBEAFE", "#1E40AF"
        elif local_merging:
            prefix = "🎬"
            ai_tag = " · 🎬本地合并中"
            bg_hex, fg_hex = "#DBEAFE", "#1E40AF"
        elif active_ai:
            is_merge_stage = (ai_stage == "edit_and_merge_video")
            is_rework_stage = (ai_stage in ("rework_story_videos", "muse_compliance_rework"))
            if ai_st in ("downloading", "running"):
                prefix = "🤖"
                if is_merge_stage:
                    ai_tag = " · 🤖AI合并中"
                elif is_rework_stage:
                    ai_tag = " · 🤖AI返修中"
                else:
                    ai_tag = f" · 🤖AI执行({active_ai.get('stage_short') or ''})"
                bg_hex, fg_hex = "#E0E7FF", "#3730A3"
            elif ai_st == "queued":
                qpos = int(active_ai.get("queue_position") or 0)
                qtag = f"#{qpos}" if qpos > 0 else ""
                prefix = "⏳"
                if is_merge_stage:
                    ai_tag = f" · ⏳排队AI合并{qtag}"
                elif is_rework_stage:
                    ai_tag = f" · ⏳排队AI返修{qtag}"
                else:
                    ai_tag = f" · ⏳AI排队{qtag}"
                bg_hex, fg_hex = "#FEF3C7", "#92400E"
        elif has_merged:
            if fr_status == "reedit":
                bg_hex, fg_hex = "#FEF3C7", "#92400E"
            else:
                bg_hex, fg_hex = "#D1FAE5", "#065F46"
        elif is_collected:
            bg_hex, fg_hex = "#CCFBF1", "#115E59"
        elif total == 0:
            bg_hex, fg_hex = "#F1F5F9", "#64748B"
        elif done >= total:
            bg_hex, fg_hex = "#ECFDF5", "#047857"
        elif done > 0:
            bg_hex, fg_hex = "#FFFBEB", "#B45309"

        item.setText(f"{prefix} {pname}\n   {vid_tag}{merged_tag}{bgm_tag}{ai_tag}")
        if bg_hex and fg_hex:
            bg, fg = ThemeManager.adapt_item_bg_fg(QColor(bg_hex))
            item.setBackground(bg)
            item.setForeground(QColor(fg_hex) if bg_hex in ("#DBEAFE", "#E0E7FF", "#FEF3C7", "#D1FAE5", "#CCFBF1") else fg)
        else:
            item.setBackground(QBrush())
            item.setForeground(QBrush())

        if has_merged:
            merged_tip = f"🏆 已生成 → {Path(merged_path).name}"
        elif is_collected:
            merged_tip = f"📦 已完成并归位 ({collected_date}) → {collected_info.get('dest_path') or '上传目录'}"
        else:
            merged_tip = "⚪ 尚未生成最终成片"
        tip_lines = [
            f"项目: {pname}",
            f"目录: {pdir}",
            f"分镜视频: {done}/{total}（{'全齐' if total > 0 and done >= total else ('部分已生成' if done > 0 else '暂无分镜视频')}）",
            f"最终成片: {merged_tip}",
            f"合并配乐: {bgm_tip}",
        ]
        if ej_active:
            tip_lines.append(f"合并引擎: 🎬 正在渲染 {int(ej.get('progress') or 0)}% ({ej.get('encoder') or ''})")
        elif local_merging:
            tip_lines.append("合并引擎: 🎬 本地快速合并中...")
        if active_ai:
            tip_lines.append(f"AI 队列: {active_ai.get('stage_label')} · {active_ai.get('status_text')}")
        item.setToolTip("\n".join(tip_lines))

    def _rebuild_story_project_list(
        self,
        *,
        preserve_checked: set[str] | None = None,
        preferred_dir: str = "",
    ) -> dict | None:
        if preserve_checked is None:
            preserve_checked = set()
            for i in range(self.list_projects.count()):
                it = self.list_projects.item(i)
                if it and it.checkState() == Qt.CheckState.Checked:
                    preserve_checked.add(it.data(Qt.ItemDataRole.UserRole))
        if not preferred_dir and self.current_project:
            preferred_dir = str(self.current_project.get("dir") or "")

        visible = [p for p in self.projects if self._matches_story_filter(p)]
        self.list_projects.blockSignals(True)
        self.list_projects.clear()
        target_row = 0 if visible else -1
        for i, proj in enumerate(visible):
            item = QListWidgetItem()
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if proj["dir"] in preserve_checked else Qt.CheckState.Unchecked
            )
            item.setData(Qt.ItemDataRole.UserRole, proj["dir"])
            self._apply_story_project_item_visuals(item, proj)
            self.list_projects.addItem(item)
            if preferred_dir and proj["dir"] == preferred_dir:
                target_row = i
        self.list_projects.blockSignals(False)
        if target_row >= 0:
            self.list_projects.setCurrentRow(target_row)
            return visible[target_row]
        return None

    def _on_story_filter_changed(self, _idx: int):
        self._story_filter_mode = str(self.combo_story_filter.currentData() or "all")
        chosen = self._rebuild_story_project_list()
        if chosen is not None:
            self._display_project(chosen)
        else:
            self._display_project(None)

    def _schedule_story_badge_refresh(self):
        if hasattr(self, "_story_badge_timer"):
            self._story_badge_timer.start()

    def _refresh_story_project_badges(self):
        if not hasattr(self, "list_projects"):
            return
        if getattr(self, "_story_filter_mode", "all") == "ai_busy":
            self._rebuild_story_project_list()
            return
        by_dir = {self._norm_dir_key(p.get("dir")): p for p in self.projects}
        for i in range(self.list_projects.count()):
            it = self.list_projects.item(i)
            if not it:
                continue
            p = by_dir.get(self._norm_dir_key(it.data(Qt.ItemDataRole.UserRole)))
            if p:
                self._apply_story_project_item_visuals(it, p)

    def _on_project_selected(self, row: int):
        it = self.list_projects.item(row) if row >= 0 else None
        if it is None:
            self._display_project(None)
            self._update_fs_watcher()
            return
        proj_dir_str = str(it.data(Qt.ItemDataRole.UserRole) or "")
        proj_idx = next((idx for idx, p in enumerate(self.projects) if p.get("dir") == proj_dir_str), -1)
        if proj_idx >= 0:
            if proj_dir_str and Path(proj_dir_str).is_dir():
                fresh = scan_story_project(Path(proj_dir_str), default_flow_model=self._active_flow_model())
                self.projects[proj_idx] = fresh
                self._apply_story_project_item_visuals(it, fresh)
            self._display_project(self.projects[proj_idx])
            self._update_fs_watcher()
        else:
            self._display_project(None)
            self._update_fs_watcher()

    @staticmethod
    def _compose_segment_status_cell(
        seg: dict,
        st_info: dict,
        ms_info: dict | None,
        *,
        plat: str,
        cached_mb: float | None = None,
    ) -> tuple[str, str | None, str]:
        """统一生成分镜表「视频状态」单元格文本、颜色与提示（保留 Muse 表格协同角标，避免审核刷新覆盖）。"""
        note_mode = st_info["note_mode"]
        is_approved = bool(st_info.get("approved"))
        tag_info = SEGMENT_TAG_COLOR_MAP.get(str(st_info.get("tag_color") or ""))
        tag_prefix = f" {tag_info['emoji']}" if tag_info else ""
        rework_txt = str(st_info.get("rework_note") or "").strip()
        is_plat_restricted = (note_mode == "rework" and "[平台限制" in rework_txt)
        if is_plat_restricted:
            rev_badge = f" · 🚫 平台限制·需返修{tag_prefix}"
        elif note_mode == "rework":
            rev_badge = f" · 🔁 返修{tag_prefix}"
        elif note_mode == "reworked":
            rev_badge = f" · 🔄 已返修{tag_prefix}"
        elif note_mode == "edit" and st_info["edit_note"].strip():
            rev_badge = f" · ✂️ 已备注{tag_prefix}"
        elif is_approved:
            rev_badge = f" · ✅ 通过{tag_prefix}"
        elif tag_info:
            rev_badge = f" · {tag_info['emoji']}{tag_info['short']}"
        else:
            rev_badge = ""

        muse_badge = ""
        muse_tip = ""
        muse_state_override = ""
        if normalize_story_platform(plat) == STORY_PLATFORM_MUSE and ms_info:
            ms_st = ms_info.get("ui_state", "not_submitted")
            if "assigned_muse" in ms_info:
                # Mode B2: 极速快派极简回执表角标
                who_b2 = f"[{ms_info['assigned_muse']}]" if ms_info.get("assigned_muse") else ""
                if ms_st == "dispatched":
                    muse_badge = f" · 🚀已快派{who_b2}"
                elif ms_st == "timed_out":
                    muse_badge = f" · ⏰超时未回执{who_b2}"
                    muse_state_override = "failed"
                elif ms_st == "ready_to_download":
                    muse_badge = f" · ⬇️快派待下载{who_b2}"
                    muse_state_override = "ready"
                elif ms_st == "downloaded":
                    muse_badge = f" · 📦已拉取{who_b2}"
                elif ms_st == "done_no_link":
                    muse_badge = f" · ⚠️完成缺链接{who_b2}"
                elif ms_st == "failed_restricted":
                    muse_badge = f" · ⛔受限(需改词){who_b2}"
                    muse_state_override = "failed"
                elif ms_st == "failed_busy":
                    muse_badge = f" · 🔄繁忙(可重派){who_b2}"
                    muse_state_override = "failed"
                elif ms_st == "failed_quota":
                    muse_badge = f" · ❄️无额度(可重派){who_b2}"
                    muse_state_override = "failed"
                elif ms_st == "failed_other":
                    muse_badge = f" · ❌快派失败{who_b2}"
                    muse_state_override = "failed"
                if ms_info.get("task_id"):
                    muse_tip = (
                        f"\n[Muse 极速快派] ID={ms_info['task_id']} | 状态={ms_st}"
                        + (f" | 指派Muse={ms_info['assigned_muse']}" if ms_info.get("assigned_muse") else "")
                        + (f" | 行号={ms_info['row_number']}" if ms_info.get("row_number") else "")
                        + (f" | 派发={ms_info['dispatched_at']}" if ms_info.get("dispatched_at") else "")
                        + (f" | 原因={ms_info['reason']}" if ms_info.get("reason") else "")
                        + (f" | 恢复时间={ms_info['reset_at']}" if ms_info.get("reset_at") else "")
                    )
            else:
                ms_who = f"({ms_info['assignee']})" if ms_info.get("assignee") else ""
                ms_r = f"R{ms_info['round']}" if ms_info.get("round") else ""
                if ms_st == "pending":
                    muse_badge = f" · 📤表待领{ms_r}"
                elif ms_st == "running":
                    muse_badge = f" · ⏳表进行中{ms_who}"
                elif ms_st == "rework":
                    muse_badge = f" · 🔁表待修改{ms_who}"
                elif ms_st == "local_rework":
                    muse_badge = f" · 🔁表为旧片{ms_r}(待重提)"
                    muse_state_override = "local_rework"
                elif ms_st == "ready_to_download":
                    muse_badge = f" · ⬇️表已出片待下载{ms_r}"
                    muse_state_override = "ready"
                elif ms_st == "done_no_link":
                    muse_badge = f" · ⚠️表标完成缺链接"
                elif ms_st == "failed":
                    muse_badge = f" · ❌表失败"
                    muse_state_override = "failed"
                elif ms_st == "downloaded":
                    muse_badge = f" · 📦表已拉取{ms_r}"
                if ms_info.get("task_id"):
                    muse_tip = (
                        f"\n[Muse 表格] ID={ms_info['task_id']} | 状态={ms_st}"
                        + (f" | 领取人={ms_info['assignee']}" if ms_info.get("assignee") else "")
                        + (f" | 更新={ms_info['updated_at']}" if ms_info.get("updated_at") else "")
                        + (f" | 备注={ms_info['fail_note']}" if ms_info.get("fail_note") else "")
                    )

        if seg["completed"]:
            mb = cached_mb
            if mb is None:
                vp = Path(seg["video_path"])
                try:
                    mb = vp.stat().st_size / (1024 * 1024)
                except OSError:
                    mb = -1.0
                seg["_cached_vid_mb"] = mb
            st_txt = f"✅ 已完成 ({mb:.2f} MB){rev_badge}{muse_badge}" if mb >= 0 else f"✅ 已完成{rev_badge}{muse_badge}"
            st_color = (
                RED
                if (note_mode == "rework" or muse_state_override == "failed")
                else (YELLOW if muse_state_override == "ready" else ("#FEF3C7" if note_mode == "reworked" else GREEN))
            )
            if is_plat_restricted:
                st_tip = f"{rework_txt}\n{seg.get('video_path') or ''}".strip() + muse_tip
            elif note_mode == "reworked" and rework_txt:
                st_tip = f"🔄 已返修待复核（原意见：{rework_txt}）\n{seg.get('video_path') or ''}".strip() + muse_tip
            else:
                st_tip = str(seg.get("video_path") or "") + muse_tip
        else:
            if muse_state_override == "ready":
                st_txt = f"⬇️ 表已出片·待下载{rev_badge}"
                st_color = "#0284C7"
            elif muse_state_override == "local_rework":
                st_txt = f"⏳ 待重提返修{rev_badge}{muse_badge}"
                st_color = RED
            elif muse_state_override == "failed":
                st_txt = f"❌ 表内失败{rev_badge}"
                st_color = RED
            else:
                st_txt = f"⏳ 待生成{rev_badge}{muse_badge}"
                st_color = RED if note_mode == "rework" else ("#FEF3C7" if note_mode == "reworked" else YELLOW)
            st_tip = (
                (f"{rework_txt}\n{seg.get('target_video_path') or ''}".strip() if is_plat_restricted else str(seg.get("target_video_path") or ""))
                + muse_tip
            )
        return st_txt, st_color, st_tip

    def _refresh_current_project_review_badges(self, edit_notes: dict | None = None):
        """Lightweight in-place update of Tab 1 review badges without rebuilding rows or image gallery."""
        proj = self.current_project
        if not proj:
            return
        if edit_notes is None:
            edit_notes = load_project_edit_notes(proj["dir"], proj.get("name") or "")
        review_summary = get_project_review_summary(proj, edit_notes)
        if hasattr(self, "btn_asset_review"):
            a_cnt = review_summary["asset_notes_count"]
            want_txt = f"🖼️ 全部资产备注 ({a_cnt})" if a_cnt > 0 else "🖼️ 全部资产备注"
            if self.btn_asset_review.text() != want_txt:
                self.btn_asset_review.setText(want_txt)

        segs = proj.get("segments") or []
        if self.tbl_segments.rowCount() != len(segs):
            self._display_project(proj, keep_seg_idx=self.current_segment_index, sync_review=False)
            return

        muse_status_map = self._get_active_muse_status_map(proj)
        for r, seg in enumerate(segs):
            st_info = get_segment_note_state(edit_notes, seg["name"])
            note_mode = st_info["note_mode"]
            is_approved = bool(st_info.get("approved"))
            tag_info = SEGMENT_TAG_COLOR_MAP.get(str(st_info.get("tag_color") or ""))
            rework_txt = str(st_info.get("rework_note") or "").strip()
            is_plat_restricted = (note_mode == "rework" and "[平台限制" in rework_txt)
            plat = seg.get("platform") or STORY_PLATFORM_RUNNINGHUB
            ms_info = muse_status_map.get(seg["name"]) if muse_status_map else None
            st_txt, st_color, st_tip = self._compose_segment_status_cell(
                seg,
                st_info,
                ms_info,
                plat=plat,
                cached_mb=seg.get("_cached_vid_mb"),
            )

            if is_plat_restricted:
                rev_btn_txt, rev_bg = "🚫 提示词受限", "#EA580C"
            elif note_mode == "rework":
                rev_btn_txt, rev_bg = "🔁 返修中", "#E11D48"
            elif note_mode == "reworked":
                rev_btn_txt, rev_bg = "🔄 已返修", "#D97706"
            elif note_mode == "edit" and st_info["edit_note"].strip():
                rev_btn_txt, rev_bg = "✂️ 已备注", "#0284C7"
            elif is_approved:
                rev_btn_txt, rev_bg = "✅ 已通过", "#16A34A"
            elif tag_info:
                rev_btn_txt, rev_bg = f"{tag_info['emoji']} {tag_info['short']}", tag_info["bg"]
            else:
                rev_btn_txt, rev_bg = "🎬 审核", "#0D9488"

            row_sig = (st_txt, str(st_color), rev_btn_txt, rev_bg)
            if self._seg_review_badge_cache.get(r) == row_sig:
                continue
            self._seg_review_badge_cache[r] = row_sig

            self._put_cell(self.tbl_segments, r, 5, st_txt, color=st_color, tip=st_tip)
            op_w = self.tbl_segments.cellWidget(r, 6)
            if op_w is not None:
                rev_btn = op_w.findChild(QPushButton, "btn_seg_review")
                if rev_btn is not None:
                    rev_btn.setText(rev_btn_txt)
                    rev_btn.setStyleSheet(
                        f"padding: 2px 8px; font-size: 11px; background-color: {rev_bg}; color: white; border-radius: 3px;"
                    )

    def _on_review_segment_inserted(self, project_dir: str, new_seg_name: str):
        """审核页插入 R-新增 片段后立即重扫项目并定位到新片段（不破坏原有片段视频绑定）。"""
        self._ignore_fs_until = time.monotonic() + 3.0
        self.reload_story_projects(from_watcher=False)
        target_dir_norm = str(project_dir or "").replace("\\", "/").rstrip("/").lower()
        target_proj = None
        if self.current_project and str(self.current_project.get("dir") or "").replace("\\", "/").rstrip("/").lower() == target_dir_norm:
            target_proj = self.current_project
        else:
            for p in self.projects or []:
                if str(p.get("dir") or "").replace("\\", "/").rstrip("/").lower() == target_dir_norm:
                    target_proj = p
                    break
        if target_proj is None:
            return
        segs = target_proj.get("segments") or []
        new_idx = next((i for i, s in enumerate(segs) if str(s.get("name") or "") == new_seg_name), -1)
        if new_idx >= 0 and hasattr(self, "review_widget") and self.review_widget is not None:
            self.review_widget.set_project(target_proj, initial_seg_index=new_idx)
            if self.right_tabs.currentWidget() is self.review_widget:
                self.review_widget.select_segment_index(new_idx, autoplay=False, scroll_to_card=True)
            if hasattr(self, "tbl_segments") and new_idx < self.tbl_segments.rowCount():
                self.tbl_segments.selectRow(new_idx)
        self._log_rh(f"➕ 已插入防串位新增片段：{new_seg_name}（原有片段命名与视频绑定保持不变）")

    def _on_review_notes_changed(self):
        self._ignore_fs_until = time.monotonic() + 3.0
        if self.current_project:
            notes_in_mem = getattr(self.review_widget, "_notes_data", None) if hasattr(self, "review_widget") else None
            self._refresh_current_project_review_badges(edit_notes=notes_in_mem if isinstance(notes_in_mem, dict) else None)
            if self._muse_sheet_fetched_at and hasattr(self, "_update_muse_sheet_status_label"):
                self._update_muse_sheet_status_label()

    def _get_batch_review_projects(self) -> tuple[str, list[dict], str]:
        root_str = self.get_story_root_dir()
        checked = self._checked_projects()
        if checked:
            return root_str, checked, f"已勾选 {len(checked)} 个任务"
        all_projs = list(self.projects or [])
        if all_projs:
            return root_str, all_projs, f"全部 {len(all_projs)} 个任务（未勾选时自动汇总全部）"
        if self.current_project:
            return root_str, [self.current_project], f"当前任务 ({self.current_project.get('name', '')})"
        return root_str, [], ""

    def on_copy_batch_review_brief(self, _checked: bool = False, *, silent: bool = False):
        if hasattr(self, "review_widget") and self.review_widget:
            out_path, md = self.review_widget.on_copy_batch_ai_brief(silent=silent)
            if out_path is not None and not silent:
                if hasattr(self, "lbl_copy_banner"):
                    self.lbl_copy_banner.setText(self.review_widget.lbl_export_status.text())
                    self.lbl_copy_banner.setVisible(True)
            return out_path, md
        return None, None

    def open_segment_in_review_tab(self, seg_idx: int):
        if not self.current_project:
            return
        rw = getattr(self, "review_widget", None)
        if rw is None:
            return
        same_loaded = (
            not rw.has_pending_project()
            and not getattr(rw, "_card_build_active", False)
            and getattr(rw, "_proj", None) is not None
            and getattr(rw, "_loaded_project_sig", None) == rw._project_review_signature(self.current_project)
        )
        if same_loaded:
            if self.right_tabs.currentWidget() is not rw:
                self.right_tabs.setCurrentWidget(rw)
            rw.select_segment_index(seg_idx, autoplay=False, scroll_to_card=True)
        else:
            rw.stage_project(self.current_project, initial_seg_index=seg_idx)
            if self.right_tabs.currentWidget() is rw:
                rw.commit_staged_project(async_ui=True)
            else:
                self.right_tabs.setCurrentWidget(rw)

    def on_open_asset_review_dialog(self):
        root_str = self.get_story_root_dir()
        if not root_str or not Path(root_str).is_dir():
            QMessageBox.information(self, "提示", "请先选择有效的故事任务根目录，再查看全部资产与打备注。")
            return
        cur_dir = (self.current_project or {}).get("dir") or ""
        dlg = StoryAssetReviewDialog(
            root_str,
            current_project_dir=cur_dir,
            parent=self,
            initial_projects=list(self.projects or []),
        )
        has_changes = [False]

        def _on_asset_changed():
            self._ignore_fs_until = time.monotonic() + 3.0
            has_changes[0] = True

        dlg.about_to_save_asset_notes.connect(self._suppress_fs_watcher_for_self_write)
        dlg.asset_notes_changed.connect(_on_asset_changed)
        dlg.exec()
        self._ignore_fs_until = time.monotonic() + 3.0
        if has_changes[0] and self.current_project:
            self._refresh_current_project_review_badges()

    def _display_project(self, proj: dict | None, keep_seg_idx: int = 0, sync_review: bool = True):
        self._flush_final_review_save()
        self.current_project = proj
        self.current_segment_index = -1
        self._seg_review_badge_cache.clear()
        if not proj:
            self.lbl_proj_header.setText("请先选择或扫描一个故事项目")
            self.txt_outline_preview.clear()
            self.btn_open_merged.setVisible(False)
            if hasattr(self, "btn_asset_review"):
                self.btn_asset_review.setText("🖼️ 全部资产备注")
            self.tbl_segments.setRowCount(0)
            self._clear_segment_detail()
            self._refresh_final_review_ui(None)
            self._refresh_ai_edit_progress_ui(None)
            if sync_review and hasattr(self, "review_widget") and self.review_widget:
                self._sync_review_widget_for_project(None)
            return

        done = proj["completed_segments"]
        total = proj["total_segments"]
        self.lbl_proj_header.setText(f"📂 {proj['name']}   （完成进度：{done}/{total} 段）")
        self.txt_outline_preview.setPlainText(proj.get("outline") or "")
        self.btn_open_merged.setVisible(bool(proj.get("merged_video_path")))

        edit_notes = load_project_edit_notes(proj["dir"], proj.get("name") or "")
        self._refresh_final_review_ui(proj, edit_notes=edit_notes)
        self._refresh_ai_edit_progress_ui(proj)
        review_summary = get_project_review_summary(proj, edit_notes)
        if hasattr(self, "btn_asset_review"):
            a_cnt = review_summary["asset_notes_count"]
            self.btn_asset_review.setText(f"🖼️ 全部资产备注 ({a_cnt})" if a_cnt > 0 else "🖼️ 全部资产备注")

        segs = proj.get("segments") or []
        muse_status_map = self._get_active_muse_status_map(proj)
        self.tbl_segments.blockSignals(True)
        with bulk_table_update(self.tbl_segments):
            self.tbl_segments.setRowCount(len(segs))
            for r, seg in enumerate(segs):
                self._put_cell(self.tbl_segments, r, 0, f"{seg['index']:02d}", center=True)
                self._put_cell(self.tbl_segments, r, 1, seg["name"], tip=seg["dir"])

                plat = seg.get("platform") or STORY_PLATFORM_RUNNINGHUB
                seg_flow_mode = normalize_flow_story_mode(seg.get("flow_mode") or seg.get("mode"), DEFAULT_FLOW_STORY_MODE) if plat == STORY_PLATFORM_FLOW else ""
                seg_colab_mode = normalize_colab_h3_mode(seg.get("colab_mode") or seg.get("mode"), DEFAULT_COLAB_H3_MODE) if plat == STORY_PLATFORM_COLAB_H3 else ""
                flow_lbl = flow_model_short_label(seg.get("engine_model") if plat == STORY_PLATFORM_FLOW else self._active_flow_model())
                cb_plat = QComboBox()
                self._populate_platform_mode_combo(cb_plat, flow_lbl)
                self._select_platform_mode_combo(cb_plat, plat, seg_flow_mode, seg_colab_mode)
                if plat == STORY_PLATFORM_FLOW:
                    mode_tip = f"\n模式：{flow_mode_short_label(seg_flow_mode)} ({seg_flow_mode})"
                elif plat == STORY_PLATFORM_COLAB_H3:
                    mode_tip = f"\n模式：{colab_mode_short_label(seg_colab_mode)} ({seg_colab_mode})"
                elif plat == STORY_PLATFORM_DOLA:
                    mode_tip = f"\n模式：Dola Seedance 2.0 (4~10s · 输入={seg.get('input_source', 'assets')} · 7天冷却)"
                elif plat == STORY_PLATFORM_PIXVERSE:
                    mode_tip = "\n模式：PixVerse V6 参考模式 (REFERENCE · 540P · 4s · 30积分/天)"
                elif plat == STORY_PLATFORM_MUSE:
                    mode_tip = "\n模式：Muse 10s · Google 表格派单池（已预留时长字段）"
                else:
                    mode_tip = "\n模式：RunningHub H3（历史兼容）"
                if plat == STORY_PLATFORM_FLOW and seg_flow_mode == "VIDEO_FRAMES":
                    limit_tip = "单首帧(取第1张，不传尾帧)"
                elif plat == STORY_PLATFORM_DOLA:
                    limit_tip = f"直吃 Batch 1 资产图（≤{DOLA_MAX_REF_IMAGES} 张）"
                elif plat == STORY_PLATFORM_PIXVERSE:
                    limit_tip = f"参考模式 @image1..N（≤{PIXVERSE_MAX_REF_IMAGES} 张 · 4s/540P）"
                elif plat == STORY_PLATFORM_MUSE:
                    limit_tip = "不限参考图数量（按情节需要上传绿幕资产与少数关键说明帧；时长 10~30s，主力推荐 ≤20s）"
                else:
                    limit_tip = f"{seg.get('max_ref_images', 9)} 张参考图"
                cb_plat.setToolTip(
                    f"模型：{seg.get('engine_model', '')}{mode_tip}\n"
                    f"传图：{limit_tip}"
                    + (f"\n⚠️ {seg['engine_warning']}" if seg.get("engine_warning") else "")
                )
                cb_plat.currentIndexChanged.connect(
                    lambda _idx, s=seg, combo=cb_plat: self._on_row_platform_changed(s, combo.currentData())
                )
                self.tbl_segments.setCellWidget(r, 2, cb_plat)

                dur_col = RED if seg.get("engine_can_upgrade_10s") else (YELLOW if (seg.get("free_account_exceeded") or (plat == STORY_PLATFORM_COLAB_H3 and int(seg.get("duration") or 10) > 10) or (plat == STORY_PLATFORM_MUSE and (int(seg.get("duration") or 10) > 20 or bool(seg.get("muse_safety_hits")))) or bool(seg.get("dola_sensitive_hits"))) else None)
                if plat == STORY_PLATFORM_MUSE:
                    if seg.get("muse_safety_hits"):
                        dur_txt = f"{seg['duration']}s (Muse·风险)"
                    elif int(seg.get("duration") or 10) > 20:
                        dur_txt = f"{seg['duration']}s (Muse·偏长)"
                    else:
                        dur_txt = f"{seg['duration']}s (Muse)"
                elif plat == STORY_PLATFORM_PIXVERSE:
                    dur_txt = "4s (540P·30分)"
                elif plat == STORY_PLATFORM_DOLA:
                    sens = seg.get("dola_sensitive_hits") or []
                    dur_txt = f"{seg['duration']}s (Dola·高敏)" if sens else f"{seg['duration']}s (Dola)"
                elif seg.get("free_account_exceeded"):
                    dur_txt = f"{seg['duration']}s (需付费号)"
                else:
                    dur_txt = f"{seg['duration']}s"
                dur_tip = seg.get("engine_warning") or seg.get("engine_advisory") or ""
                self._put_cell(self.tbl_segments, r, 3, dur_txt, color=dur_col, center=True, tip=dur_tip)

                imgs = seg.get("images") or []
                if plat == STORY_PLATFORM_FLOW and seg_flow_mode == "VIDEO_FRAMES":
                    img_names = imgs[0]["name"] if imgs else "无首帧图"
                    img_txt = f"🎬 首帧(仅1图)：{imgs[0]['name']}" if imgs else "0 张  ⚠️缺首帧"
                    img_col = YELLOW if not imgs else None
                    self._put_cell(
                        self.tbl_segments,
                        r,
                        4,
                        img_txt,
                        color=img_col,
                        tip=f"Flow 首尾帧模式（仅传首帧，不传尾帧，无需 @image1）\n首帧：{img_names}",
                    )
                else:
                    img_names = "、".join(f"{im['ref_tag']}({im['name']})" for im in imgs)
                    if plat == STORY_PLATFORM_MUSE:
                        inp_tag = "资产" if seg.get("input_source") == "assets" else ""
                        img_txt = f"{inp_tag}{len(imgs)} 张 (Muse)" if imgs else "0 张"
                        img_col = RED if (seg.get("missing_refs") or seg.get("engine_blocked")) else None
                    elif plat == STORY_PLATFORM_DOLA:
                        img_txt = f"资产 {len(imgs)} 张 (Dola≤{DOLA_MAX_REF_IMAGES})" if imgs else "0 张"
                        img_col = RED if (seg.get("missing_refs") or seg.get("engine_blocked")) else (YELLOW if seg.get("dola_sensitive_hits") else None)
                    elif plat == STORY_PLATFORM_PIXVERSE:
                        img_txt = f"{len(imgs)} 张 (参考≤{PIXVERSE_MAX_REF_IMAGES})" if imgs else "0 张"
                        img_col = RED if (seg.get("missing_refs") or seg.get("engine_blocked")) else None
                    else:
                        img_txt = f"{len(imgs)} 张（@图片1~{len(imgs)}）" if imgs else "0 张"
                        img_col = RED if (seg.get("missing_refs") or seg.get("engine_blocked")) else None
                    if seg.get("missing_refs"):
                        img_txt += f"  ⚠️缺@{seg['missing_refs']}"
                    if seg.get("engine_blocked"):
                        img_txt += f"  ⚠️超{seg.get('max_ref_images', 5)}图"
                    self._put_cell(self.tbl_segments, r, 4, img_txt, color=img_col, tip=(seg.get("engine_warning") or seg.get("engine_advisory") or img_names or "无图片"))

                st_info = get_segment_note_state(edit_notes, seg["name"])
                note_mode = st_info["note_mode"]
                is_approved = bool(st_info.get("approved"))
                tag_info = SEGMENT_TAG_COLOR_MAP.get(str(st_info.get("tag_color") or ""))
                rework_txt = str(st_info.get("rework_note") or "").strip()
                is_plat_restricted = (note_mode == "rework" and "[平台限制" in rework_txt)
                ms_info = muse_status_map.get(seg["name"]) if muse_status_map else None
                st_txt, st_color, st_tip = self._compose_segment_status_cell(
                    seg,
                    st_info,
                    ms_info,
                    plat=plat,
                    cached_mb=None,
                )
                self._put_cell(self.tbl_segments, r, 5, st_txt, color=st_color, tip=st_tip)

                # 操作按钮
                op_w = QWidget()
                op_l = QHBoxLayout(op_w)
                op_l.setContentsMargins(2, 2, 2, 2)
                op_l.setSpacing(4)

                btn_copy = QPushButton("📋 复制JSON")
                btn_copy.setToolTip("按本分镜选定平台复制单条任务 JSON")
                btn_copy.setStyleSheet("padding: 2px 8px; font-size: 11px; background-color: #7C3AED; color: white; border-radius: 3px;")
                btn_copy.clicked.connect(lambda _, s=seg, row_idx=r: self.on_copy_single_segment_json(s, row_idx))
                op_l.addWidget(btn_copy)

                btn_play = QPushButton("▶ 视频")
                btn_play.setEnabled(bool(seg["completed"]))
                btn_play.setStyleSheet("padding: 2px 8px; font-size: 11px; background-color: #0284C7; color: white; border-radius: 3px;")
                btn_play.clicked.connect(lambda _, s=seg: self._open_segment_video(s))
                op_l.addWidget(btn_play)

                if note_mode == "rework":
                    rev_btn_txt, rev_bg = "🔁 返修中", "#E11D48"
                elif note_mode == "reworked":
                    rev_btn_txt, rev_bg = "🔄 已返修", "#D97706"
                elif note_mode == "edit" and st_info["edit_note"].strip():
                    rev_btn_txt, rev_bg = "✂️ 已备注", "#0284C7"
                elif is_approved:
                    rev_btn_txt, rev_bg = "✅ 已通过", "#16A34A"
                elif tag_info:
                    rev_btn_txt, rev_bg = f"{tag_info['emoji']} {tag_info['short']}", tag_info["bg"]
                else:
                    rev_btn_txt, rev_bg = "🎬 审核", "#0D9488"
                btn_review = QPushButton(rev_btn_txt)
                btn_review.setObjectName("btn_seg_review")
                btn_review.setToolTip("打开内置视频播放器（支持播完自动下一条、剪辑备注与返修标记）")
                btn_review.setStyleSheet(f"padding: 2px 8px; font-size: 11px; background-color: {rev_bg}; color: white; border-radius: 3px;")
                btn_review.clicked.connect(lambda _, row_idx=r: self.open_segment_in_review_tab(row_idx))
                op_l.addWidget(btn_review)
                self._seg_review_badge_cache[r] = (st_txt, str(st_color), rev_btn_txt, rev_bg)

                btn_del = QPushButton("🗑️ 删重跑")
                btn_del.setEnabled(bool(seg["completed"]))
                btn_del.setToolTip("删除此分镜已生成的视频，恢复为「待生成」以便重新生成")
                btn_del.setStyleSheet("padding: 2px 8px; font-size: 11px; background-color: #DC2626; color: white; border-radius: 3px;")
                btn_del.clicked.connect(lambda _, s=seg: self._delete_segment_video_for_rerun(s))
                op_l.addWidget(btn_del)
                self.tbl_segments.setCellWidget(r, 6, op_w)
        self.tbl_segments.blockSignals(False)

        row_to_sel = keep_seg_idx if (segs and 0 <= keep_seg_idx < len(segs)) else 0
        if segs:
            self.tbl_segments.selectRow(row_to_sel)
            self._display_segment_detail(row_to_sel)
        else:
            self._clear_segment_detail()
        if sync_review and hasattr(self, "review_widget") and self.review_widget:
            self._sync_review_widget_for_project(proj, seg_idx=row_to_sel)
        if hasattr(self, "_update_muse_sheet_status_label"):
            self._update_muse_sheet_status_label()

    def _on_segment_context_menu(self, pos):
        it = self.tbl_segments.itemAt(pos)
        row = it.row() if it else self.tbl_segments.currentRow()
        segs = (self.current_project or {}).get("segments") or []
        if not (0 <= row < len(segs)):
            return
        seg = segs[row]
        menu = QMenu(self)
        plat = normalize_story_platform(seg.get("platform"))
        act_muse_dl = None
        act_muse_resubmit = None
        act_muse_open_browser = None
        act_muse_fast_dl = None
        act_muse_fast_retry = None
        act_switch_muse = None
        muse_mode = self._current_muse_exec_mode()
        if plat == STORY_PLATFORM_MUSE:
            fast_info = self._get_muse_fast_status_map(self.current_project).get(seg["name"]) or {}
            ms_info = self._get_muse_sheet_status_map(self.current_project).get(seg["name"]) or {}
            target_muse_name = str(
                (fast_info.get("assigned_muse") if muse_mode == "fast_async" else "")
                or ms_info.get("assignee")
                or fast_info.get("assigned_muse")
                or ""
            ).strip()
            target_thread_url = str(fast_info.get("thread_url") or "").strip()
            if target_muse_name:
                act_muse_open_browser = menu.addAction(f"🌐 打开执行此镜的 Muse 浏览器（{target_muse_name}）")
            if muse_mode == "fast_async":
                act_muse_fast_dl = menu.addAction("⬇️ 从快派表下载此镜成品")
                act_muse_fast_dl.setEnabled(bool(fast_info.get("video_url")))
                act_muse_fast_retry = menu.addAction("🔁 极速快派重派此镜")
            else:
                act_muse_dl = menu.addAction("⬇️ 从 Muse 表格下载此镜成品")
                act_muse_dl.setEnabled(bool(ms_info.get("video_url")))
                if not ms_info.get("video_url"):
                    act_muse_dl.setToolTip("请先点击「🔄 刷新表格」确认该镜已有成品链接")
                act_muse_resubmit = menu.addAction("🔁 提交 / 返修重提此镜到 Muse 表格")
            menu.addSeparator()
        else:
            act_switch_muse = menu.addAction("🎨 将此镜改派为 Muse（10s · 表格派单）")
            menu.addSeparator()
        act_save_atlas = menu.addAction("⭐ 收藏该分镜/视频到 📚 创作图鉴...")
        chosen = menu.exec(self.tbl_segments.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if act_muse_open_browser is not None and chosen == act_muse_open_browser:
            self._open_muse_browser_by_name(target_muse_name, thread_url=target_thread_url)
            return
        if act_muse_fast_dl is not None and chosen == act_muse_fast_dl:
            self.on_muse_fast_download_ready(only_project=self.current_project, only_segment_name=seg["name"])
            return
        if act_muse_fast_retry is not None and chosen == act_muse_fast_retry:
            self.on_muse_fast_dispatch_start(
                retry_only=False,
                all_projects=False,
                only_project=self.current_project,
                only_segment_names=[seg["name"]],
            )
            return
        if act_muse_dl is not None and chosen == act_muse_dl:
            self.on_muse_download_ready(only_project=self.current_project, only_segment_name=seg["name"])
            return
        if act_muse_resubmit is not None and chosen == act_muse_resubmit:
            self.on_muse_submit_to_sheet(include_rework=True, only_project=self.current_project, only_segment_names=[seg["name"]])
            return
        if act_switch_muse is not None and chosen == act_switch_muse:
            self._on_row_platform_changed(seg, STORY_PLATFORM_MUSE)
            return
        if chosen != act_save_atlas:
            return
        atlas_dir = str(getattr(self.cm, "atlas_root_dir", "") or "").strip() if self.cm else ""
        if not atlas_dir:
            QMessageBox.information(self, "尚未配置创作图鉴路径", "请先在「⚙️ 统一设置 -> 📁 目录路径」配置「📚 创作图鉴存储目录」。")
            return
        from models.creative_atlas_model import CreativeAtlasModel
        from views.atlas_picker_dialog import QuickSaveToAtlasDialog
        media = []
        if seg.get("video_path") and Path(str(seg["video_path"])).is_file():
            media.append(str(seg["video_path"]))
        for im in (seg.get("images") or []):
            if im.get("path") and Path(str(im["path"])).is_file():
                media.append(str(im["path"]))
        dlg = QuickSaveToAtlasDialog(
            CreativeAtlasModel(atlas_dir),
            default_title=f"{(self.current_project or {}).get('name', '')} · {seg.get('name', '')}",
            default_category="camera_motion",
            default_prompt=str(seg.get("prompt") or ""),
            media_paths=media,
            source_project=str((self.current_project or {}).get("name") or ""),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            mw = self.main_window
            atlas_tab = (mw._get_loaded_tab("creative_atlas") if hasattr(mw, "_get_loaded_tab") else getattr(mw, "creative_atlas_tab", None)) if mw else None
            if atlas_tab and hasattr(atlas_tab, "reload_atlas"):
                atlas_tab.reload_atlas()

    def _on_segment_selected(self, row, col, prev_row, prev_col):
        if row >= 0:
            self._display_segment_detail(row)

    def _clear_segment_detail(self):
        self.lbl_ref_warning.setVisible(False)
        self.txt_seg_prompt.clear()
        self.spin_seg_duration.setValue(10)
        if hasattr(self, "combo_seg_platform"):
            self.combo_seg_platform.blockSignals(True)
            self.combo_seg_platform.setCurrentIndex(0)
            self.combo_seg_platform.blockSignals(False)
        if hasattr(self, "btn_upgrade_10s"):
            self.btn_upgrade_10s.setVisible(False)
        if hasattr(self, "btn_save_and_clear_restrict"):
            self.btn_save_and_clear_restrict.setVisible(False)
        self._clear_gallery_cards()

    def _clear_gallery_cards(self):
        while self.gallery_layout.count() > 0:
            item = self.gallery_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _display_segment_detail(self, row: int):
        if not self.current_project:
            self._clear_segment_detail()
            return
        segs = self.current_project.get("segments") or []
        if not (0 <= row < len(segs)):
            self._clear_segment_detail()
            return

        self.current_segment_index = row
        seg = segs[row]
        plat = seg.get("platform") or STORY_PLATFORM_RUNNINGHUB
        seg_flow_mode = normalize_flow_story_mode(seg.get("flow_mode") or seg.get("mode"), DEFAULT_FLOW_STORY_MODE) if plat == STORY_PLATFORM_FLOW else ""
        seg_colab_mode = normalize_colab_h3_mode(seg.get("colab_mode") or seg.get("mode"), DEFAULT_COLAB_H3_MODE) if plat == STORY_PLATFORM_COLAB_H3 else ""
        if hasattr(self, "combo_seg_platform"):
            self.combo_seg_platform.blockSignals(True)
            self._select_platform_mode_combo(self.combo_seg_platform, plat, seg_flow_mode, seg_colab_mode)
            self.combo_seg_platform.blockSignals(False)
        if hasattr(self, "lbl_seg_prompt_hdr"):
            if plat == STORY_PLATFORM_FLOW and seg_flow_mode == "VIDEO_FRAMES":
                self.lbl_seg_prompt_hdr.setText("📝 口播提示词（Flow 首尾帧·仅首帧，纯中文原样发送，无需 @image1）：")
            elif plat == STORY_PLATFORM_DOLA:
                self.lbl_seg_prompt_hdr.setText("📝 Dola Seedance 2.0 提示词（直吃 02_资产库_Batch1 ≤25张 · 4~10s · 须遵守Dola社区准则）：")
            elif plat == STORY_PLATFORM_PIXVERSE:
                self.lbl_seg_prompt_hdr.setText("📝 PixVerse V6 提示词（参考模式 REFERENCE · @image1..N · 540P 4s 30积分/天）：")
            elif plat == STORY_PLATFORM_MUSE:
                self.lbl_seg_prompt_hdr.setText("📝 Muse 分镜提示词（10~30s 推荐≤20s · 不限图数 · 支持改词改图合规返修）：")
            else:
                self.lbl_seg_prompt_hdr.setText("📝 分镜提示词 (@imageN → @图片N)：")
        if plat == STORY_PLATFORM_MUSE:
            self.spin_seg_duration.setRange(MUSE_MIN_DURATION, MUSE_MAX_DURATION)
            self.spin_seg_duration.setValue(clamp_duration(seg.get("duration", MUSE_DEFAULT_DURATION), lo=MUSE_MIN_DURATION, hi=MUSE_MAX_DURATION, default=MUSE_DEFAULT_DURATION))
        elif plat == STORY_PLATFORM_PIXVERSE:
            self.spin_seg_duration.setRange(PIXVERSE_DEFAULT_DURATION, PIXVERSE_DEFAULT_DURATION)
            self.spin_seg_duration.setValue(PIXVERSE_DEFAULT_DURATION)
        elif plat == STORY_PLATFORM_DOLA:
            self.spin_seg_duration.setRange(DOLA_MIN_DURATION, DOLA_MAX_DURATION)
            self.spin_seg_duration.setValue(
                clamp_duration(
                    seg.get("duration", DOLA_DEFAULT_DURATION),
                    lo=DOLA_MIN_DURATION,
                    hi=DOLA_MAX_DURATION,
                    default=DOLA_DEFAULT_DURATION,
                )
            )
        else:
            dur_lo = 3 if plat == STORY_PLATFORM_FLOW else 4
            dur_hi = 15
            self.spin_seg_duration.setRange(dur_lo, dur_hi)
            self.spin_seg_duration.setValue(clamp_duration(seg.get("duration", 10), lo=dur_lo, hi=dur_hi))
        if hasattr(self, "btn_upgrade_10s"):
            self.btn_upgrade_10s.setVisible(bool(seg.get("engine_can_upgrade_10s")))
        self.txt_seg_prompt.setPlainText(seg.get("prompt") or "")

        edit_notes = load_project_edit_notes(self.current_project["dir"], self.current_project.get("name") or "")
        st_note = get_segment_note_state(edit_notes, seg["name"])
        seg_note_mode = str(st_note.get("note_mode") or "").strip().lower()
        seg_rework_note = str(st_note.get("rework_note") or "").strip()
        is_seg_restricted = (seg_note_mode == "rework" and "[平台限制" in seg_rework_note)
        if hasattr(self, "btn_save_and_clear_restrict"):
            self.btn_save_and_clear_restrict.setVisible(seg_note_mode == "rework")
        if hasattr(self, "btn_muse_compliance_rework"):
            restricted_cnt = sum(
                1 for s in segs
                if get_segment_note_state(edit_notes, s["name"]).get("note_mode") == "rework"
                and "[平台限制" in str(get_segment_note_state(edit_notes, s["name"]).get("rework_note") or "")
            )
            if restricted_cnt > 0:
                self.btn_muse_compliance_rework.setText(f"🛡️ AI合规改词 ({restricted_cnt}段受限)")
            else:
                self.btn_muse_compliance_rework.setText("🛡️ AI合规改词(本段)")

        warns = []
        if is_seg_restricted:
            warns.append(f"🚫 {seg_rework_note}")
        elif seg_note_mode == "rework" and seg_rework_note:
            warns.append(f"🔁 返修备注：{seg_rework_note}")
        missing = seg.get("missing_refs") or []
        if missing:
            warns.append(
                f"⚠️ 描述词中引用了 @image{' / @image'.join(str(x) for x in missing)}，"
                f"但当前目录仅有 {len(seg.get('images') or [])} 张参考图，请补全图片后再生成。"
            )
        if seg.get("engine_warning"):
            warns.append(f"⚠️ {seg['engine_warning']}")
        if seg.get("engine_advisory"):
            warns.append(f"🛡️ {seg['engine_advisory']}" if seg.get("muse_safety_hits") else f"💰 {seg['engine_advisory']}")
        if warns:
            self.lbl_ref_warning.setText("\n".join(warns))
            self.lbl_ref_warning.setVisible(True)
        else:
            self.lbl_ref_warning.setVisible(False)

        self._clear_gallery_cards()
        imgs = seg.get("images") or []
        if not imgs:
            empty_lbl = QLabel("本分镜目录中未检测到图片（可点击右上角「➕ 添加参考图」导入 .png/.jpg/.webp）")
            empty_lbl.setStyleSheet("color: #6B7280; font-size: 12px;")
            self.gallery_layout.addWidget(empty_lbl)
        else:
            total_imgs = len(imgs)
            for idx_im, im in enumerate(imgs):
                logical_key = strip_ref_prefix(im["name"])
                asset_note = get_asset_note(edit_notes, logical_key) or get_asset_note(edit_notes, im["name"])
                has_asset_note = bool(asset_note.strip())

                card = QFrame()
                card.setFixedWidth(142)
                if has_asset_note:
                    card.setStyleSheet(
                        "QFrame { background-color: #FFFBEB; border: 2px solid #D97706; border-radius: 6px; padding: 4px; }"
                    )
                else:
                    card.setStyleSheet(
                        "QFrame { background-color: white; border: 1px solid #D7CCC8; border-radius: 6px; padding: 4px; }"
                    )
                cl = QVBoxLayout(card)
                cl.setContentsMargins(4, 4, 4, 4)
                cl.setSpacing(3)

                badge_txt = f"{im['ref_tag']} · 📝待改" if has_asset_note else f"{im['ref_tag']}  ·  #{im['slot']}"
                badge = QLabel(badge_txt)
                badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
                badge_bg = "#D97706" if has_asset_note else "#4F46E5"
                badge.setStyleSheet(
                    f"background-color: {badge_bg}; color: white; font-size: 11px; font-weight: bold; border-radius: 3px; padding: 1px 4px; border: none;"
                )
                cl.addWidget(badge)

                thumb_btn = QPushButton()
                thumb_btn.setFlat(True)
                thumb_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                thumb_btn.setFixedSize(124, 92)
                pix = _load_pixmap_scaled(im["path"], 120, 88)
                if not pix.isNull():
                    from PyQt6.QtGui import QIcon

                    thumb_btn.setIcon(QIcon(pix))
                    thumb_btn.setIconSize(pix.size())
                else:
                    thumb_btn.setText("无法预览")
                tip = f"{im['name']}\n点击使用系统看图打开"
                if has_asset_note:
                    tip += f"\n📝 资产修改备注: {asset_note}"
                thumb_btn.setToolTip(tip)
                thumb_btn.clicked.connect(lambda _, p=im["path"]: QDesktopServices.openUrl(QUrl.fromLocalFile(p)))
                cl.addWidget(thumb_btn, alignment=Qt.AlignmentFlag.AlignCenter)

                short_fn = im["name"] if len(im["name"]) <= 18 else (im["name"][:15] + "...")
                fn_lbl = QLabel(short_fn)
                fn_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                fn_lbl.setToolTip(tip)
                fn_lbl.setStyleSheet("font-size: 10px; color: #374151; border: none;")
                cl.addWidget(fn_lbl)

                act_row = QHBoxLayout()
                act_row.setContentsMargins(0, 1, 0, 0)
                act_row.setSpacing(2)
                mini_ss = (
                    "QPushButton { background-color: #F1F5F9; color: #334155; border: 1px solid #CBD5E1; "
                    "border-radius: 3px; padding: 1px 4px; font-size: 10px; }"
                    "QPushButton:hover { background-color: #E2E8F0; }"
                    "QPushButton:disabled { color: #94A3B8; background-color: #F8FAFC; }"
                )
                btn_left = QPushButton("◀")
                btn_left.setFixedHeight(20)
                btn_left.setEnabled(idx_im > 0)
                btn_left.setToolTip("左移参考图顺序")
                btn_left.setStyleSheet(mini_ss)
                btn_left.clicked.connect(lambda _, sd=seg["dir"], p=im["path"]: self._on_move_segment_image(sd, p, -1))
                act_row.addWidget(btn_left)

                btn_rep = QPushButton("🔄替换")
                btn_rep.setFixedHeight(20)
                btn_rep.setToolTip(f"替换 {im['ref_tag']}（原图自动备份至 返修/ 文件夹，序号保持不变）")
                btn_rep.setStyleSheet(
                    "QPushButton { background-color: #EFF6FF; color: #1D4ED8; border: 1px solid #BFDBFE; "
                    "border-radius: 3px; padding: 1px 4px; font-size: 10px; font-weight: bold; }"
                    "QPushButton:hover { background-color: #DBEAFE; }"
                )
                btn_rep.clicked.connect(lambda _, sd=seg["dir"], im_obj=im: self._on_replace_segment_image(sd, im_obj))
                act_row.addWidget(btn_rep, 1)

                btn_rm = QPushButton("🗑️")
                btn_rm.setFixedHeight(20)
                btn_rm.setToolTip(f"将 {im['ref_tag']} 移出本分镜（无损移入 返修/ 备份并自动重排其余序号）")
                btn_rm.setStyleSheet(
                    "QPushButton { background-color: #FEF2F2; color: #DC2626; border: 1px solid #FECACA; "
                    "border-radius: 3px; padding: 1px 4px; font-size: 10px; }"
                    "QPushButton:hover { background-color: #FEE2E2; }"
                )
                btn_rm.clicked.connect(lambda _, sd=seg["dir"], im_obj=im: self._on_remove_segment_image(sd, im_obj))
                act_row.addWidget(btn_rm)

                btn_right = QPushButton("▶")
                btn_right.setFixedHeight(20)
                btn_right.setEnabled(idx_im < total_imgs - 1)
                btn_right.setToolTip("右移参考图顺序")
                btn_right.setStyleSheet(mini_ss)
                btn_right.clicked.connect(lambda _, sd=seg["dir"], p=im["path"]: self._on_move_segment_image(sd, p, 1))
                act_row.addWidget(btn_right)

                cl.addLayout(act_row)
                self.gallery_layout.addWidget(card)
        self.gallery_layout.addStretch()

    # ──────────────────────────────────────────────
    # 项目与分镜操作
    # ──────────────────────────────────────────────
    def _show_project_context_menu(self, pos):
        it = self.list_projects.itemAt(pos)
        if not it:
            return
        proj_dir = it.data(Qt.ItemDataRole.UserRole)
        proj_obj = next((p for p in self.projects if p.get("dir") == proj_dir), None)
        root_str = self.get_story_root_dir()
        menu = QMenu(self)
        has_any_merged = bool(proj_obj and (proj_obj.get("ai_merged_video_path") or proj_obj.get("merged_video_path") or proj_obj.get("merged_collected")))
        act_play_merged = menu.addAction("▶ 在软件内播放成品视频") if has_any_merged else None
        act_collect_merged = menu.addAction("📦 归位成片到今日上传夹 (YYYY-MM-DD)") if (proj_obj and (proj_obj.get("ai_merged_video_path") or proj_obj.get("merged_video_path"))) else None
        if act_play_merged or act_collect_merged:
            menu.addSeparator()
        act_open = menu.addAction("📂 打开项目文件夹")
        act_outline = menu.addAction("📝 查看 / 编辑故事大纲")
        act_dola = menu.addAction("🌱 在浏览器打开 Dola (dola.com)")
        act_pixverse = menu.addAction("🎞️ 在浏览器打开 PixVerse (app.pixverse.ai)")
        act_runow = menu.addAction("🌐 在浏览器打开 RunningHub (Runow)")
        menu.addSeparator()
        checked_now = self._checked_projects()
        use_checked = bool(proj_obj and len(checked_now) > 1 and any(p.get("dir") == proj_dir for p in checked_now))
        ai_targets = checked_now if use_checked else ([proj_obj] if proj_obj else [])
        ai_scope_s = f"（已勾选 {len(ai_targets)} 项）" if len(ai_targets) > 1 else ""
        act_ai_rework = menu.addAction(f"🤖 加入AI队列：执行视频返修{ai_scope_s}") if ai_targets else None
        act_ai_merge = menu.addAction(f"🤖 加入AI队列：极速精剪合拼{ai_scope_s}") if ai_targets else None
        bgm_targets = checked_now if checked_now else ([proj_obj] if proj_obj else [])
        act_bgm_auto = None
        act_bgm_lib = None
        act_bgm_gen = None
        act_bgm_none = None
        if bgm_targets:
            bgm_scope_s = f"（已勾选 {len(bgm_targets)} 项）" if len(bgm_targets) > 1 or checked_now else ""
            bgm_sub = menu.addMenu(f"🎵 批量设置配乐{bgm_scope_s}")
            act_bgm_auto = bgm_sub.addAction("🤖 统一设为：AI 从本地音乐库自动匹配")
            act_bgm_lib = bgm_sub.addAction("📚 统一指定同一首本地音乐...")
            act_bgm_gen = bgm_sub.addAction("✨ 统一设为：新增 Gemini 生成配乐")
            act_bgm_none = bgm_sub.addAction("⚪ 统一设为：无配乐")
        menu.addSeparator()
        act_archive = menu.addAction(f"📦 归入「{COMPLETED_ARCHIVE_DIRNAME}」文件夹（保留文件）") if proj_obj else None
        act_open_done = menu.addAction(f"📂 打开「{COMPLETED_ARCHIVE_DIRNAME}」归档目录") if root_str else None
        chosen = menu.exec(self.list_projects.viewport().mapToGlobal(pos))
        if act_play_merged is not None and chosen == act_play_merged and proj_obj:
            self._display_project(proj_obj)
            self.on_play_final_merged_video()
        elif act_collect_merged is not None and chosen == act_collect_merged and proj_obj:
            self.on_collect_merged_videos_by_date(explicit_projects=[proj_obj])
        elif chosen == act_open and proj_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(proj_dir))
        elif chosen == act_outline:
            self.on_edit_current_outline()
        elif chosen == act_dola:
            QDesktopServices.openUrl(QUrl(DOLA_URL))
        elif chosen == act_pixverse:
            QDesktopServices.openUrl(QUrl(PIXVERSE_URL))
        elif chosen == act_runow:
            QDesktopServices.openUrl(QUrl(RUNNINGHUB_RUNOW_URL))
        elif act_ai_rework is not None and chosen == act_ai_rework:
            self.on_trigger_story_ai_stage("rework_story_videos", explicit_projects=ai_targets)
        elif act_ai_merge is not None and chosen == act_ai_merge:
            self.on_trigger_story_ai_stage("edit_and_merge_video", explicit_projects=ai_targets)
        elif act_bgm_auto is not None and chosen == act_bgm_auto:
            self.on_batch_set_story_bgm("ai_auto_library", explicit_projects=bgm_targets)
        elif act_bgm_lib is not None and chosen == act_bgm_lib:
            self.on_batch_pick_library_bgm_for_checked(explicit_projects=bgm_targets)
        elif act_bgm_gen is not None and chosen == act_bgm_gen:
            self.on_batch_set_story_bgm("generate", explicit_projects=bgm_targets)
        elif act_bgm_none is not None and chosen == act_bgm_none:
            self.on_batch_set_story_bgm("none", explicit_projects=bgm_targets)
        elif act_archive is not None and chosen == act_archive and proj_obj:
            self.on_archive_completed_story_projects(explicit_projects=[proj_obj])
        elif act_open_done is not None and chosen == act_open_done and root_str:
            done_dir = Path(root_str) / COMPLETED_ARCHIVE_DIRNAME
            done_dir.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(done_dir)))

    def get_story_export_root_dir(self) -> str:
        if self.cm:
            return str(getattr(self.cm, "story_export_root_dir", "") or "").strip()
        return str(getattr(self, "_last_export_dir", "") or "").strip()

    def set_story_export_root_dir(self, path_str: str):
        clean = str(path_str or "").strip()
        self._last_export_dir = clean
        if self.cm:
            self.cm.story_export_root_dir = clean
            self.cm.save()

    def on_collect_current_merged_video(self):
        if not self.current_project:
            QMessageBox.information(self, "提示", "请先选择一个故事项目。")
            return
        self.on_collect_merged_videos_by_date(explicit_projects=[self.current_project])

    def on_collect_merged_videos_by_date(
        self,
        *,
        explicit_projects: list[dict] | None = None,
        date_str: str = "",
        silent: bool = False,
        open_folder: bool = True,
    ) -> dict:
        """
        将已完成成片按当天日期（YYYY-MM-DD）直接移动到汇总上传文件夹（零双倍空间），
        保留原故事项目文件夹并在 merged/ 下写「已完成_已归集移走.txt」，完成后自动打开当天日期文件夹。
        """
        from datetime import datetime as _dt

        exp_root = self.get_story_export_root_dir()
        if not exp_root:
            if silent:
                return {"ok": False, "moved": [], "errors": ["未设置成品归位上传目录"]}
            chosen = QFileDialog.getExistingDirectory(
                self,
                "选择「成品归位上传总目录」（系统将在此目录下自动按 YYYY-MM-DD 建日期子夹）",
                self.get_story_root_dir() or "",
            )
            if not chosen:
                return {"ok": False, "moved": [], "errors": ["已取消"]}
            self.set_story_export_root_dir(chosen)
            exp_root = chosen

        if explicit_projects is not None:
            pool = list(explicit_projects)
        else:
            checked = self._checked_projects()
            pool = checked if checked else list(self.projects or [])

        d_str = str(date_str or "").strip() or _dt.now().strftime("%Y-%m-%d")
        dest_date_dir = Path(exp_root) / d_str

        # 先筛选真正存在待移走成片的项目
        ready_projs = []
        already_col_cnt = 0
        for p in pool:
            pdir = Path(p["dir"])
            mi = find_latest_merged_video(pdir, p.get("name") or "")
            legacy_mp4 = pdir / "videos" / f"{pdir.name}_完整合并.mp4"
            has_vid = bool(mi.get("exists") or (legacy_mp4.is_file() and legacy_mp4.stat().st_size > 1024))
            if has_vid:
                ready_projs.append(p)
            elif mi.get("collected"):
                already_col_cnt += 1

        if not ready_projs:
            if not silent:
                extra = f"（另有 {already_col_cnt} 个项目此前已完成归位）" if already_col_cnt else ""
                if dest_date_dir.is_dir():
                    ans = QMessageBox.question(
                        self,
                        "暂无待归位的新成片",
                        f"当前范围内没有待移动的新成片{extra}。\n\n是否直接打开今日上传文件夹：\n{dest_date_dir}？",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.Yes,
                    )
                    if ans == QMessageBox.StandardButton.Yes and open_folder:
                        QDesktopServices.openUrl(QUrl.fromLocalFile(str(dest_date_dir)))
                else:
                    QMessageBox.information(self, "暂无待归位成片", f"当前范围内尚未检测到可移动的新成片{extra}。")
            return {"ok": True, "dest_dir": str(dest_date_dir), "date_str": d_str, "moved": [], "already_collected": [], "no_video": [], "errors": []}

        if not silent:
            names_preview = "\n".join(f"• {p.get('name', '')}" for p in ready_projs[:12])
            if len(ready_projs) > 12:
                names_preview += f"\n... 等共 {len(ready_projs)} 个成品视频"
            ans = QMessageBox.question(
                self,
                "确认按日期归位成片",
                f"即将把以下 {len(ready_projs)} 个成品视频直接【移动】到今日上传夹：\n"
                f"📂 {dest_date_dir}\n\n"
                f"{names_preview}\n\n"
                "说明：\n"
                "• 直接移动（不复制，不额外占用双倍硬盘空间）；\n"
                "• 原故事项目文件夹完整保留，并在 merged/ 下自动留下「已完成_已归集移走.txt」；\n"
                "• 软件列表将持续标记为「📦 已归位」，移动完自动打开当天日期文件夹方便上传。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return {"ok": False, "dest_dir": str(dest_date_dir), "date_str": d_str, "moved": [], "errors": ["已取消"]}

        # 释放媒体播放器和文件监控占用，防止 Windows 移动 MP4 报错
        self.release_project_locks([Path(p["dir"]).resolve() for p in ready_projs if p.get("dir")])
        res = collect_story_merged_videos_by_date(ready_projs, exp_root, date_str=d_str)

        self.reload_story_projects(from_watcher=False)
        mw = getattr(self, "mw", None)
        gpt_tab = (mw._get_loaded_tab("gpt_image") if hasattr(mw, "_get_loaded_tab") else getattr(mw, "gpt_image_tab", None)) if mw is not None else None
        if gpt_tab is not None and hasattr(gpt_tab, "refresh_projects_list"):
            try:
                gpt_tab.refresh_projects_list(force_story_refresh=True)
            except Exception:
                pass

        moved_cnt = len(res.get("moved") or [])
        if moved_cnt > 0:
            self._log_rh(f"📦 已按日期归位 {moved_cnt} 个成品视频至 {res['dest_dir']}")
            if hasattr(self, "lbl_copy_banner"):
                self.lbl_copy_banner.setText(f"📦 已将 {moved_cnt} 个成片按日期归位至 {res['dest_dir']}（已留已完成标记）")
                self.lbl_copy_banner.setVisible(True)
            if open_folder and Path(res["dest_dir"]).is_dir():
                QDesktopServices.openUrl(QUrl.fromLocalFile(res["dest_dir"]))
        if res.get("errors") and not silent:
            QMessageBox.warning(self, "部分成片归位失败", "\n".join(res["errors"]))
        return res

    def archive_projects_to_completed(self, projects: list[dict], *, silent: bool = False) -> dict:
        """
        将指定的故事项目完整移入 `<story_root>/已完成/` 目录：
        - 移动前先释放本软件持有的 QFileSystemWatcher 与 QMediaPlayer 句柄，根治 Windows 文件占用问题；
        - 移动后自动刷新列表（`已完成` 目录不会被扫描读取）。
        """
        root_str = self.get_story_root_dir()
        if not root_str or not Path(root_str).is_dir():
            return {"ok": False, "moved": [], "errors": ["请先选择有效的故事任务根目录"]}
        root_p = Path(root_str).resolve()

        valid_projs: list[dict] = []
        seen_dirs: set[str] = set()
        for p in (projects or []):
            if not isinstance(p, dict):
                continue
            d_str = str(p.get("dir") or "").strip()
            if not d_str or d_str.lower() in seen_dirs:
                continue
            dp = Path(d_str).resolve()
            if dp == root_p:
                continue
            seen_dirs.add(d_str.lower())
            valid_projs.append(p)

        if not valid_projs:
            msg = "当前为单项目直开模式或未选择有效子项目，无法移入「已完成」"
            if not silent:
                QMessageBox.information(self, "提示", msg)
            return {"ok": False, "moved": [], "errors": [msg]}

        # 拦截正在执行生成/下载中的项目
        busy_dirs: set[str] = set()
        for td in (getattr(self, "rh_tasks", None) or []):
            if isinstance(td, dict) and str(td.get("status") or "") in ("running", "submitted", "downloading"):
                pd = str(td.get("project_dir") or "").strip()
                if pd:
                    busy_dirs.add(pd.lower())
        busy_names = [p.get("name", "") for p in valid_projs if str(p.get("dir") or "").strip().lower() in busy_dirs]
        if busy_names:
            msg = f"以下故事项目正在生成或下载视频，请先停止后再归档：{', '.join(busy_names)}"
            if not silent:
                QMessageBox.warning(self, "任务运行中", msg)
            return {"ok": False, "moved": [], "errors": [msg]}

        moved_list: list[dict] = []
        errors: list[str] = []
        target_paths = [Path(p["dir"]).resolve() for p in valid_projs if p.get("dir")]
        self.release_project_locks(target_paths)

        for p in valid_projs:
            pname = str(p.get("name") or Path(p["dir"]).name)
            try:
                dest = move_folder_to_completed(
                    Path(p["dir"]),
                    root_p,
                    archive_dirname=COMPLETED_ARCHIVE_DIRNAME,
                    pre_release_cb=self.release_project_locks,
                )
                moved_list.append({"name": pname, "dest_dir": str(dest)})
            except Exception as exc:
                errors.append(f"{pname}: {exc}")

        self.reload_story_projects(from_watcher=False)
        if moved_list:
            names_txt = ", ".join(m["name"] for m in moved_list)
            self._log_rh(f"📦 已将 {len(moved_list)} 个故事项目归档至「{COMPLETED_ARCHIVE_DIRNAME}」：{names_txt}")
            if hasattr(self, "lbl_copy_banner"):
                self.lbl_copy_banner.setText(f"📦 已归档 {len(moved_list)} 个故事项目至「{COMPLETED_ARCHIVE_DIRNAME}」")
                self.lbl_copy_banner.setVisible(True)
            # 若 GPT 生图页签已开启，刷新其故事进度角标
            mw = getattr(self, "mw", None)
            gpt_tab = (mw._get_loaded_tab("gpt_image") if hasattr(mw, "_get_loaded_tab") else getattr(mw, "gpt_image_tab", None)) if mw is not None else None
            if gpt_tab is not None and hasattr(gpt_tab, "refresh_all"):
                try:
                    gpt_tab.refresh_all(force_story_refresh=True)
                except Exception:
                    pass

        if errors and not silent:
            QMessageBox.warning(
                self,
                "部分归档失败",
                "以下故事项目未能移动到「已完成」文件夹：\n\n" + "\n".join(errors),
            )
        elif moved_list and not silent:
            QMessageBox.information(
                self,
                "归档完成",
                f"已将 {len(moved_list)} 个故事项目移入「{COMPLETED_ARCHIVE_DIRNAME}」文件夹！\n"
                f"（所有文件均完整保留，不会删除，日后可随时去「{COMPLETED_ARCHIVE_DIRNAME}」目录查看或清理）",
            )
        return {"ok": not errors, "moved": moved_list, "errors": errors}

    def on_archive_completed_story_projects(self, _checked: bool = False, *, explicit_projects: list[dict] | None = None):
        if explicit_projects is not None:
            targets = list(explicit_projects)
        else:
            targets = self._checked_projects()
            if not targets and self.current_project:
                targets = [self.current_project]
        if not targets:
            QMessageBox.information(self, "提示", "请先勾选或选中至少一个故事项目，再点击「📦 已完成」进行归档。")
            return
        preview = "\n".join(f"• {p.get('name', '')}" for p in targets[:10])
        if len(targets) > 10:
            preview += f"\n... 共 {len(targets)} 个故事项目"
        ans = QMessageBox.question(
            self,
            "确认归入「已完成」",
            f"确定将以下 {len(targets)} 个故事项目完整移动到根目录下的「{COMPLETED_ARCHIVE_DIRNAME}」文件夹吗？\n\n"
            f"{preview}\n\n"
            f"说明：软件会自动释放文件占用后再移动，不会删除任何文件；移入后软件不再扫描「{COMPLETED_ARCHIVE_DIRNAME}」目录。",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.archive_projects_to_completed(targets, silent=False)

    def on_open_current_or_root(self):
        target = (self.current_project or {}).get("dir") or self.get_story_root_dir()
        if target and Path(target).exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(target).resolve())))
        else:
            QMessageBox.information(self, "提示", "请先选择故事根目录。")

    def on_import_outline_dialog(self):
        root_str = self.get_story_root_dir()
        if not root_str:
            self.on_select_story_root()
            root_str = self.get_story_root_dir()
        if not root_str:
            return
        dlg = StoryOutlineImportDialog(Path(root_str), self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.reload_story_projects()
            QMessageBox.information(
                self, "导入完成",
                f"已成功创建/更新 {len(dlg.created_items)} 个故事项目文件夹及 story_outline.txt！\n"
                "放入分镜子文件夹后点击「🔄 刷新扫描」即可加载。",
            )

    def on_edit_current_outline(self):
        if not self.current_project:
            QMessageBox.information(self, "提示", "请先在左侧选中一个故事项目。")
            return
        dlg = StoryOutlineEditDialog(self.current_project["name"], self.current_project.get("outline", ""), self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            new_outline = dlg.txt_outline.toPlainText().strip()
            save_story_outline(Path(self.current_project["dir"]), new_outline)
            self.reload_story_projects()

    def on_set_project_all_platform(self, platform: str, *, flow_mode: str = ""):
        if not self.current_project:
            QMessageBox.information(self, "提示", "请先在左侧选中一个故事项目。")
            return
        norm_plat = normalize_story_platform(platform)
        if norm_plat == STORY_PLATFORM_FLOW:
            norm_mode = normalize_flow_story_mode(flow_mode, DEFAULT_FLOW_STORY_MODE)
        elif norm_plat == STORY_PLATFORM_COLAB_H3:
            norm_mode = normalize_colab_h3_mode(flow_mode, DEFAULT_COLAB_H3_MODE)
        elif norm_plat == STORY_PLATFORM_PIXVERSE:
            norm_mode = PIXVERSE_DEFAULT_MODE
        elif norm_plat == STORY_PLATFORM_DOLA:
            norm_mode = DOLA_DEFAULT_MODE
        else:
            norm_mode = ""
        proj_dir = Path(self.current_project["dir"])
        set_story_segment_engine(proj_dir, None, norm_plat, mode=norm_mode, apply_all=True)
        self.reload_story_projects()
        fshort = flow_model_short_label(self._active_flow_model())
        if norm_plat == STORY_PLATFORM_FLOW:
            label = f"🌊 Google Flow ({fshort} · {flow_mode_short_label(norm_mode)})"
        elif norm_plat == STORY_PLATFORM_COLAB_H3:
            label = f"☁️ Colab H3 ({colab_mode_short_label(norm_mode)})"
        elif norm_plat == STORY_PLATFORM_DOLA:
            label = "🌱 Dola · Seedance 2.0（资产图直出·10s）"
        elif norm_plat == STORY_PLATFORM_PIXVERSE:
            label = "🎞️ PixVerse · V6 参考模式（540P·4s）"
        elif norm_plat == STORY_PLATFORM_MUSE:
            label = "🎨 Muse（10s · 表格派单）"
        else:
            label = "⚡ RunningHub (Minimax H3 · 历史兼容)"
        msg = f"✅ 已将项目「{self.current_project['name']}」全部 {self.current_project.get('total_segments', 0)} 个分镜切换为 {label}"
        if hasattr(self, "lbl_copy_banner"):
            self.lbl_copy_banner.setText(msg)
            self.lbl_copy_banner.setVisible(True)
        self._log_rh(msg)

    def on_batch_set_flow_segments_mode(self, flow_mode: str = "VIDEO_FRAMES"):
        if not self.current_project:
            QMessageBox.information(self, "提示", "请先在左侧选中一个故事项目。")
            return
        norm_mode = normalize_flow_story_mode(flow_mode, DEFAULT_FLOW_STORY_MODE)
        proj_dir = Path(self.current_project["dir"])
        flow_segs = [
            s for s in (self.current_project.get("segments") or [])
            if normalize_story_platform(s.get("platform")) == STORY_PLATFORM_FLOW
        ]
        if not flow_segs:
            QMessageBox.information(self, "提示", "当前项目暂无 Google Flow 分镜。")
            return
        for s in flow_segs:
            set_story_segment_engine(proj_dir, s["name"], STORY_PLATFORM_FLOW, mode=norm_mode)
        self.reload_story_projects()
        msg = f"✅ 已将项目「{self.current_project['name']}」全部 {len(flow_segs)} 个 Flow 分镜切换为 {flow_mode_short_label(norm_mode)} ({norm_mode})"
        if hasattr(self, "lbl_copy_banner"):
            self.lbl_copy_banner.setText(msg)
            self.lbl_copy_banner.setVisible(True)
        self._log_rh(msg)

    def _on_row_platform_changed(self, seg: dict, new_platform: str):
        if not self.current_project or not seg:
            return
        norm_plat, norm_mode = self._parse_platform_mode_choice(new_platform)
        proj_dir = Path(self.current_project["dir"])
        set_story_segment_engine(proj_dir, seg["name"], norm_plat, mode=norm_mode)
        row_keep = next(
            (i for i, s in enumerate(self.current_project.get("segments") or []) if s.get("name") == seg.get("name")),
            self.current_segment_index,
        )
        self.current_segment_index = row_keep
        self.reload_story_projects()

    def _on_detail_platform_changed(self, _idx: int):
        if not self.current_project or self.current_segment_index < 0:
            return
        segs = self.current_project.get("segments") or []
        if not (0 <= self.current_segment_index < len(segs)):
            return
        seg = segs[self.current_segment_index]
        new_plat, new_mode = self._parse_platform_mode_choice(self.combo_seg_platform.currentData())
        proj_dir = Path(self.current_project["dir"])
        set_story_segment_engine(proj_dir, seg["name"], new_plat, mode=new_mode)
        self.reload_story_projects()

    def on_upgrade_current_segment_to_10s(self):
        if not self.current_project or self.current_segment_index < 0:
            return
        segs = self.current_project.get("segments") or []
        if not (0 <= self.current_segment_index < len(segs)):
            return
        seg = segs[self.current_segment_index]
        proj_dir = Path(self.current_project["dir"])
        cur_mode = seg.get("flow_mode") or seg.get("mode") or ""
        set_story_segment_engine(proj_dir, seg["name"], STORY_PLATFORM_FLOW, duration=10, mode=cur_mode)
        self.reload_story_projects()
        self._log_rh(f"⚡ 已将分镜「{seg['name']}」时长一键调整为 10 秒（Flow 素材模式支持最多 7 张参考图）")

    def on_save_current_segment(self, _checked=False, *, silent: bool = False):
        if not self.current_project or self.current_segment_index < 0:
            return
        segs = self.current_project.get("segments") or []
        if not (0 <= self.current_segment_index < len(segs)):
            return
        seg = segs[self.current_segment_index]
        new_prompt = self.txt_seg_prompt.toPlainText().strip()
        if hasattr(self, "combo_seg_platform"):
            plat, seg_mode = self._parse_platform_mode_choice(self.combo_seg_platform.currentData())
        else:
            plat = normalize_story_platform(seg.get("platform"))
            seg_mode = seg.get("flow_mode") or ""
        if plat == STORY_PLATFORM_MUSE:
            new_dur = clamp_duration(
                int(self.spin_seg_duration.value()),
                lo=MUSE_MIN_DURATION,
                hi=MUSE_MAX_DURATION,
                default=MUSE_DEFAULT_DURATION,
            )
        elif plat == STORY_PLATFORM_PIXVERSE:
            new_dur = PIXVERSE_DEFAULT_DURATION
        elif plat == STORY_PLATFORM_DOLA:
            new_dur = clamp_duration(
                int(self.spin_seg_duration.value()),
                lo=DOLA_MIN_DURATION,
                hi=DOLA_MAX_DURATION,
                default=DOLA_DEFAULT_DURATION,
            )
        else:
            dur_lo = 3 if plat == STORY_PLATFORM_FLOW else 4
            dur_hi = 15
            new_dur = clamp_duration(int(self.spin_seg_duration.value()), lo=dur_lo, hi=dur_hi, default=10)

        save_segment_prompt(Path(seg["dir"]), new_prompt, seg.get("prompt_file", ""))
        proj_dir = Path(self.current_project["dir"])
        set_story_segment_engine(proj_dir, seg["name"], plat, duration=new_dur, mode=seg_mode)
        # 提示词修改保存后，将其移出本轮受限隔离集合，方便直接重跑
        pname = str(self.current_project.get("name") or proj_dir.name)
        for q_key in (f"{pname}::{seg['name']}", f"{pname}::{seg.get('clean_stem') or ''}", seg["name"]):
            self._story_quarantined_task_ids.discard(q_key)

        keep_row = self.current_segment_index
        self.reload_story_projects()
        if keep_row >= 0 and self.tbl_segments.rowCount() > keep_row:
            self.tbl_segments.setCurrentCell(keep_row, 1)
        mode_s = f" · {flow_mode_short_label(seg_mode)}" if plat == STORY_PLATFORM_FLOW else ""
        muse_hits = detect_muse_safety_hits(new_prompt) if plat == STORY_PLATFORM_MUSE else []
        if not silent:
            extra_warn = f"\n\n⚠️ {format_muse_safety_warning(muse_hits)}" if muse_hits else ""
            QMessageBox.information(
                self,
                "已保存",
                f"分镜 {seg['name']} 的提示词、平台（{plat}{mode_s}）与时长（{new_dur}s）已保存到磁盘。{extra_warn}",
            )

    def _default_ref_image_picker_dir(self, seg_dir: str) -> str:
        """优先定位当前故事对应的 02_资产库_Batch1 或 03_剧情关键帧_Batch2，方便替换/添加参考图。"""
        if self.current_project:
            pname = str(self.current_project.get("name") or "")
            gpt_dir, _ = self._resolve_matching_gpt_dir(pname)
            if gpt_dir:
                for sub in ("02_资产库_Batch1", "03_剧情关键帧_Batch2"):
                    cand = Path(gpt_dir) / sub
                    if cand.is_dir():
                        return str(cand)
                if Path(gpt_dir).is_dir():
                    return str(gpt_dir)
        return str(seg_dir or "")

    def _reload_keeping_current_segment(self):
        keep_row = self.current_segment_index
        self._ignore_fs_until = time.monotonic() + 3.0
        self.reload_story_projects()
        if keep_row >= 0 and self.tbl_segments.rowCount() > keep_row:
            self.tbl_segments.setCurrentCell(keep_row, 1)

    def on_open_current_segment_dir(self):
        if not self.current_project or self.current_segment_index < 0:
            return
        segs = self.current_project.get("segments") or []
        if not (0 <= self.current_segment_index < len(segs)):
            return
        sd = segs[self.current_segment_index].get("dir") or ""
        if sd and Path(sd).is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(sd))

    def on_add_current_segment_images(self):
        if not self.current_project or self.current_segment_index < 0:
            QMessageBox.information(self, "提示", "请先选中一个分镜，再添加参考图。")
            return
        segs = self.current_project.get("segments") or []
        if not (0 <= self.current_segment_index < len(segs)):
            return
        seg = segs[self.current_segment_index]
        start_dir = self._default_ref_image_picker_dir(seg["dir"])
        files, _ = QFileDialog.getOpenFileNames(
            self,
            f"为分镜「{seg['name']}」添加参考图（支持多选）",
            start_dir,
            "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp);;所有文件 (*.*)",
        )
        if not files:
            return
        try:
            updated = add_segment_ref_images(Path(seg["dir"]), [Path(f) for f in files])
            self._log_rh(f"🖼️ 已为分镜「{seg['name']}」追加 {len(files)} 张参考图（当前共 {len(updated)} 张）")
            self._reload_keeping_current_segment()
        except Exception as e:
            QMessageBox.warning(self, "添加参考图失败", str(e))

    def _on_replace_segment_image(self, seg_dir: str, im_obj: dict):
        start_dir = self._default_ref_image_picker_dir(seg_dir)
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            f"选择新图片替换 {im_obj.get('ref_tag', '')} ({im_obj.get('name', '')})",
            start_dir,
            "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp);;所有文件 (*.*)",
        )
        if not file_path:
            return
        try:
            new_p = replace_segment_ref_image(Path(seg_dir), Path(im_obj["path"]), Path(file_path))
            self._log_rh(f"🔄 已替换参考图 {im_obj.get('ref_tag', '')} → {new_p.name}（原图已备份至 返修/）")
            self._reload_keeping_current_segment()
        except Exception as e:
            QMessageBox.warning(self, "替换参考图失败", str(e))

    def _on_remove_segment_image(self, seg_dir: str, im_obj: dict):
        reply = QMessageBox.question(
            self,
            "移出参考图",
            f"确定将参考图 {im_obj.get('ref_tag', '')}（{im_obj.get('name', '')}）移出本分镜吗？\n\n"
            "原图会无损备份到本分镜的「返修/」子文件夹（不会永久删除），其余图片会自动重新编号为 @image1..N。\n"
            "（如果提示词里引用了该编号，请顺手核对并保存提示词。）",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            rem = remove_segment_ref_image(Path(seg_dir), Path(im_obj["path"]))
            self._log_rh(f"🗑️ 已移出参考图 {im_obj.get('name', '')} 至 返修/（剩余 {len(rem)} 张已重排）")
            self._reload_keeping_current_segment()
        except Exception as e:
            QMessageBox.warning(self, "移出参考图失败", str(e))

    def _on_move_segment_image(self, seg_dir: str, img_path: str, delta: int):
        try:
            move_segment_ref_image(Path(seg_dir), Path(img_path), delta)
            self._reload_keeping_current_segment()
        except Exception as e:
            QMessageBox.warning(self, "调整顺序失败", str(e))

    def on_save_and_clear_segment_restriction(self):
        """保存修改后的提示词，并清除该分镜的「平台限制·需返修」拦截状态，使其可立即重新生成。"""
        if not self.current_project or self.current_segment_index < 0:
            return
        segs = self.current_project.get("segments") or []
        if not (0 <= self.current_segment_index < len(segs)):
            return
        seg = segs[self.current_segment_index]
        self.on_save_current_segment(silent=True)
        try:
            proj_dir = Path(self.current_project["dir"])
            pname = str(self.current_project.get("name") or proj_dir.name)
            notes = load_project_edit_notes(proj_dir, pname)
            set_segment_note(
                notes,
                seg["name"],
                note_mode="none",
                rework_note="",
                review_status="待审核",
                tag_color="",
            )
            self._ignore_fs_until = time.monotonic() + 3.5
            save_project_edit_notes(proj_dir, notes)
            for q_key in (f"{pname}::{seg['name']}", f"{pname}::{seg.get('clean_stem') or ''}", seg["name"]):
                self._story_quarantined_task_ids.discard(q_key)
            self._log_rh(f"✅ 已保存分镜「{seg['name']}」的修改并解除受限标记，现在可直接点击「去生成」重跑")
            self._reload_keeping_current_segment()
            new_prompt = self.txt_seg_prompt.toPlainText().strip()
            plat = normalize_story_platform(seg.get("platform"))
            muse_hits = detect_muse_safety_hits(new_prompt) if plat == STORY_PLATFORM_MUSE else []
            extra = f"\n\n⚠️ {format_muse_safety_warning(muse_hits)}" if muse_hits else ""
            QMessageBox.information(
                self,
                "已解除受限",
                f"分镜「{seg['name']}」的提示词已保存，受限/返修标记已解除，可直接点击「🚀 去生成」重新提交！{extra}",
            )
        except Exception as e:
            QMessageBox.warning(self, "解除受限失败", str(e))

    def on_ai_compliance_rework_current_or_restricted(self):
        """按 Muse Video 2 官方安全政策，一键发起 AI 对受限段（或当前段）的提示词 + 参考图双重合规返修。"""
        if not self.current_project:
            QMessageBox.information(self, "提示", "请先选中一个故事项目。")
            return
        proj_dir = Path(self.current_project["dir"])
        pname = str(self.current_project.get("name") or proj_dir.name)
        segs = self.current_project.get("segments") or []
        notes = load_project_edit_notes(proj_dir, pname)
        has_any_rework = any(
            get_segment_note_state(notes, s["name"]).get("note_mode") == "rework"
            for s in segs
        )
        # 若本项目还没有任何红色返修段，自动为当前选中分镜写入 Muse 合规返修意见
        if not has_any_rework:
            if not (0 <= self.current_segment_index < len(segs)):
                QMessageBox.information(self, "提示", "请先选中需要合规改词改图的分镜。")
                return
            seg = segs[self.current_segment_index]
            hits = detect_muse_safety_hits(seg.get("prompt") or "")
            hit_desc = format_muse_safety_warning(hits) if hits else "用户手动发起 Muse 合规改词返修"
            note_txt = (
                f"[平台限制 · Muse 智能体] {hit_desc}。"
                "请严格对照《Meta AI 服务条款》1.B 与 08_Muse_官方安全合规与参考图风控规范 v3.0（保剧情优先 · 三级阶梯改词法）："
                "若本项目为 Batch 1 绿幕资产直出且同项目其他段已用相同资产出片，请勿改动共享资产图；"
                "默认执行 L1 客观物理动作白描（严禁改歪原剧情或洗白恶人！去掉定性标签词改为客观动作表述，西语对白等价口语保留张力，清除无水印与防审套话）；"
                "第 2 次拦截执行 L2 电影借位与反应镜头（起势挥动+惊恐格挡/后退，不拍直接击打/伤害）；"
                "第 3 次及以上拦截或硬红线兜底才执行 L3 最小幅度合规弱化保因果！"
            )
            set_segment_note(
                notes,
                seg["name"],
                note_mode="rework",
                rework_note=note_txt,
                review_status="🔁 需返修",
                tag_color="orange",
            )
            self._ignore_fs_until = time.monotonic() + 3.5
            save_project_edit_notes(proj_dir, notes)
            self._refresh_current_project_review_badges(edit_notes=notes)
        self.on_trigger_story_ai_stage(
            "muse_compliance_rework",
            explicit_projects=[self.current_project],
            allow_checked_batch=False,
        )

    def _open_segment_video(self, seg: dict):
        vp = seg.get("video_path")
        if vp and Path(vp).is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(vp))

    def _delete_segment_video_for_rerun(self, seg: dict):
        vp = seg.get("video_path")
        if not vp or not Path(vp).is_file():
            return
        reply = QMessageBox.question(
            self, "确认删除视频并重跑",
            f"确定要删除分镜「{seg['name']}」的现有视频文件吗？\n{vp}\n\n"
            "删除后该分镜会立即变为「⏳ 待生成」，并包含在未完成 JSON 与托管任务中。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            if hasattr(self, "review_widget") and self.review_widget:
                self.review_widget.release_media()
            Path(vp).unlink()
            self._log_rh(f"🗑️ 已删除视频以便重新生成：{seg['name']}")
            self.reload_story_projects()
        except Exception as e:
            QMessageBox.warning(self, "删除失败", f"无法删除视频文件：{e}")

    def on_copy_single_segment_json(self, seg: dict, row: int | None = None):
        if not self.current_project or not seg:
            return None
        payload = build_single_segment_story_payload(
            self.current_project, seg, defaults=self._current_rh_defaults()
        )
        cb = QGuiApplication.clipboard()
        if cb:
            cb.setText(json.dumps(payload, ensure_ascii=False, indent=2))
        self._copied_seg_names.add(seg.get("name") or "")
        if row is not None and 0 <= row < self.tbl_segments.rowCount():
            self.tbl_segments.selectRow(row)
        t0 = payload[0] if isinstance(payload, list) else payload["tasks"][0]
        if t0.get("platform") == STORY_PLATFORM_FLOW:
            plat_tag = f"Flow · {flow_mode_short_label(t0.get('mode'))}"
        else:
            plat_tag = "RunningHub H3"
        msg = (
            f"✅ 已复制单分镜「{seg.get('name')}」JSON [{plat_tag}]"
            f"（{t0['model']} · {t0['resolution']} · {t0['duration']}s），"
            "切换到对应浏览器点击 ⚡ 闪电一键即可自动运行！"
        )
        self.lbl_copy_banner.setText(msg)
        self.lbl_copy_banner.setVisible(True)
        self._log_rh(msg)
        return payload

    def on_copy_current_segment_json(self):
        if not self.current_project:
            QMessageBox.information(self, "提示", "请先选中一个故事项目。")
            return None
        segs = self.current_project.get("segments") or []
        if not segs:
            QMessageBox.information(self, "提示", "当前项目没有分镜任务。")
            return None
        row = self.tbl_segments.currentRow()
        if not (0 <= row < len(segs)):
            row = self.current_segment_index if 0 <= self.current_segment_index < len(segs) else 0
        return self.on_copy_single_segment_json(segs[row], row)

    def on_copy_next_incomplete_json(self):
        if not self.current_project:
            QMessageBox.information(self, "提示", "请先选中一个故事项目。")
            return None
        segs = self.current_project.get("segments") or []
        incomplete = [(idx, s) for idx, s in enumerate(segs) if not s.get("completed")]
        if not incomplete:
            QMessageBox.information(self, "提示", "当前项目分镜已全部完成！（如需重跑，请先点击对应行的「🗑️ 删重跑」）")
            return None
        chosen = next(((idx, s) for idx, s in incomplete if s.get("name") not in self._copied_seg_names), None)
        if chosen is None:
            for _, s in incomplete:
                self._copied_seg_names.discard(s.get("name") or "")
            chosen = incomplete[0]
        idx, seg = chosen
        return self.on_copy_single_segment_json(seg, idx)

    def on_copy_json(self, all_checked: bool):
        targets = self._checked_projects() if all_checked else ([self.current_project] if self.current_project else [])
        if not targets:
            QMessageBox.information(self, "提示", "请先勾选（或选中）至少一个故事项目。")
            return
        payload = build_runninghub_tasks_payload(targets, only_incomplete=True, defaults=self._current_rh_defaults())
        if not payload["tasks"]:
            QMessageBox.information(self, "提示", "所选项目中的分镜视频已全部生成完成（若需重跑，请先删除对应不满意的视频）。")
            return
        cb = QGuiApplication.clipboard()
        if cb:
            cb.setText(json.dumps(payload, ensure_ascii=False, indent=2))
        self.lbl_copy_banner.setText(
            f"📦 已批量复制 {len(payload['tasks'])} 个未完成分镜 JSON（单浏览器建议改用单分镜复制）"
        )
        self.lbl_copy_banner.setVisible(True)
        QMessageBox.information(
            self, "已复制批量 JSON",
            f"已将 {len(payload['tasks'])} 个未完成 RunningHub 分镜任务复制到剪贴板！\n"
            f"（模型：{payload['tasks'][0]['model']} | 分辨率：{payload['tasks'][0]['resolution']}）\n"
            "提示：由于单浏览器每天仅免费 1 次，单个浏览器运行时推荐直接用「📋 复制JSON / 复制当前分镜 JSON」。",
        )

    def on_send_incomplete_to_hosted(self):
        if not self.current_project:
            QMessageBox.information(self, "提示", "请先选中一个故事项目。")
            return
        self.right_tabs.setCurrentIndex(1)
        self.on_rh_allocate(all_checked=False)
        if self.rh_tasks and not self.rh_running:
            r = QMessageBox.question(
                self, "准备就绪",
                f"已为当前项目分配 {len(self.rh_tasks)} 个未完成分镜任务。\n是否立即开始发送给对应平台（RunningHub / Flow）插件生成？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if r == QMessageBox.StandardButton.Yes:
                self.on_rh_start_run()

    def on_set_adopt_root_dir(self):
        cur = self.get_story_adopt_root_dir() or self.get_story_root_dir() or (
            self.current_project["dir"] if self.current_project else ""
        )
        picked = QFileDialog.getExistingDirectory(
            self,
            "设置固定视频归位根目录（目录下按各任务名称分文件夹存放视频）",
            cur,
        )
        if not picked:
            return
        self.set_story_adopt_root_dir(str(picked))
        self._log_rh(f"📂 已保存固定视频归位根目录：{picked}（以后点击「归位」将直接按任务名子文件夹一键归位，不再弹窗）")

    def on_adopt_videos(self, _checked: bool = False, *, force_pick: bool = False, silent: bool = False):
        if self.get_story_root_dir() and not self.projects:
            self.reload_story_projects(from_watcher=False)
        targets = list(self.projects or [])
        if not targets and self.current_project:
            targets = [self.current_project]
        if not targets:
            if not silent:
                QMessageBox.information(self, "提示", "请先选择包含故事项目的故事目录。")
            return {"total_moved": 0, "projects_touched": [], "all_names": []}

        saved_dir = self.get_story_adopt_root_dir()
        if force_pick or not saved_dir or not Path(saved_dir).is_dir():
            start_dir = saved_dir or self.get_story_root_dir() or (
                self.current_project["dir"] if self.current_project else ""
            )
            picked = QFileDialog.getExistingDirectory(
                self,
                "首次选择并固定浏览器下载根目录（目录下为各任务名称子文件夹，设置后以后直接一键归位）",
                start_dir,
            )
            if not picked:
                return {"total_moved": 0, "projects_touched": [], "all_names": []}
            self.set_story_adopt_root_dir(str(picked))
            saved_dir = str(picked)

        res = adopt_downloaded_videos_for_projects(
            targets,
            [Path(saved_dir)],
            allow_flat_root=(len(targets) == 1),
        )
        total_moved = int(res.get("total_moved") or 0)
        touched = res.get("projects_touched") or []
        self.reload_story_projects(from_watcher=False)

        if total_moved > 0:
            detail_lines = [
                f"• {item['project_name']}：{item['moved']} 个（{'、'.join(item['names'][:6])}{'…' if len(item['names']) > 6 else ''}）"
                for item in touched[:12]
            ]
            if len(touched) > 12:
                detail_lines.append(f"… 共涉及 {len(touched)} 个任务")
            summary_txt = f"📥 已从固定归位目录自动归位 {total_moved} 个视频（涉及 {len(touched)} 个任务）"
            self._log_rh(f"{summary_txt} | 源目录：{saved_dir}")
            if hasattr(self, "lbl_copy_banner"):
                self.lbl_copy_banner.setText(summary_txt)
                self.lbl_copy_banner.setVisible(True)
            if not silent:
                QMessageBox.information(
                    self,
                    "归位成功",
                    f"已从固定目录自动归位 {total_moved} 个分镜视频（涉及 {len(touched)} 个任务）：\n"
                    f"固定目录：{saved_dir}\n\n" + "\n".join(detail_lines),
                )
        else:
            self._log_rh(f"ℹ️ 一键归位检查完毕：固定目录 {saved_dir} 下未发现新的未归位分镜视频")
            if not silent:
                QMessageBox.information(
                    self,
                    "未发现新视频",
                    f"固定归位目录下未发现与当前未完成分镜匹配的新 MP4 文件。\n"
                    f"当前固定目录：{saved_dir}\n"
                    f"（如需更换目录，请点击旁边「📂」按钮或「⚙️ 参数」中修改）",
                )
        return res

    def on_merge_current_project(self):
        if not self.current_project:
            QMessageBox.information(self, "提示", "请先选中一个故事项目。")
            return
        segs = self.current_project.get("segments") or []
        if not segs:
            QMessageBox.information(self, "提示", "当前项目没有分镜任务。")
            return
        missing = [s["name"] for s in segs if not s.get("completed")]
        ready_videos = [Path(s["video_path"]) for s in segs if s.get("completed") and s.get("video_path")]
        if not ready_videos:
            QMessageBox.warning(self, "提示", "当前项目尚无已完成的视频片段。")
            return
        if missing:
            r = QMessageBox.question(
                self, "存在未完成分镜",
                f"还有 {len(missing)} 个分镜未完成（{', '.join(missing[:4])}…）。\n是否仅合并当前已完成的 {len(ready_videos)} 个片段？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if r != QMessageBox.StandardButton.Yes:
                return

        out_path = Path(self.current_project["videos_dir"]) / f"{self.current_project['name']}_完整合并.mp4"
        self._local_merging_dir = str(self.current_project.get("dir") or "")
        self._refresh_story_project_badges()
        self.btn_merge_video.setEnabled(False)
        self.btn_merge_video.setText("⏳ 合并中...")
        self.rh_merge_thread = StoryVideoMergeThread(ready_videos, out_path, self)
        self.rh_merge_thread.progress_signal.connect(lambda m: self._log_rh(f"🎬 {m}"))
        self.rh_merge_thread.finished_signal.connect(self._on_merge_finished)
        self.rh_merge_thread.finished.connect(self.rh_merge_thread.deleteLater)
        self.rh_merge_thread.start()

    def _on_merge_finished(self, ok: bool, msg: str):
        self._local_merging_dir = ""
        self.btn_merge_video.setEnabled(True)
        self.btn_merge_video.setText("🎬 一键合并成片")
        self.rh_merge_thread = None
        if ok:
            self._log_rh(f"✅ 完整故事视频合并完成：{msg}")
            self.reload_story_projects()
            QMessageBox.information(self, "合并完成", f"已合成为完整故事视频：\n{msg}")
        else:
            self._refresh_story_project_badges()
            self._log_rh(f"❌ 视频合并失败：{msg}")
            QMessageBox.critical(self, "合并失败", msg)

    def on_open_merged_video(self):
        """在软件内置高清播放器中直接播放当前项目的成品视频。"""
        if not self.current_project:
            return
        self.on_play_final_merged_video()

    # ──────────────────────────────────────────────
    # 全局剪辑通用要求 + AI 极速剪辑实时进度 + 成品验收复审
    # ──────────────────────────────────────────────
    def _rules_data_dir(self) -> Path | None:
        if self.cm is not None and getattr(self.cm, "workspace_dir", None):
            return Path(self.cm.workspace_dir)
        if self.mw is not None and getattr(self.mw, "workspace_dir", None):
            return Path(self.mw.workspace_dir)
        return None

    def open_edit_rules_dialog(self):
        dlg = StoryGlobalEditRulesDialog(data_dir=self._rules_data_dir(), parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.saved_rules is not None:
            wm_tag = "水印开" if (dlg.saved_rules.get("watermark_enabled") and dlg.saved_rules.get("watermark_path")) else "无水印"
            lufs_tag = "响度均衡开" if dlg.saved_rules.get("auto_lufs_enabled") else "响度均衡关"
            color_tag = (
                f"色彩增强({dlg.saved_rules.get('color_saturation', 1.12):.2f}/{dlg.saved_rules.get('color_contrast', 1.04):.2f})"
                if dlg.saved_rules.get("color_enhance_enabled")
                else "色彩增强关"
            )
            msg = f"✅ 已保存全局剪辑通用要求：{wm_tag} · {lufs_tag} · {color_tag}"
            if hasattr(self, "lbl_copy_banner"):
                self.lbl_copy_banner.setText(msg)
                self.lbl_copy_banner.setVisible(True)
            self._log_rh(msg)

    @staticmethod
    def _norm_dir_key(path_str: str | Path | None) -> str:
        raw = str(path_str or "").strip()
        if not raw:
            return ""
        try:
            return str(Path(raw).resolve()).lower()
        except OSError:
            return raw.replace("\\", "/").lower()

    @staticmethod
    def _fmt_dur_clock(sec: float) -> str:
        s = max(0.0, float(sec or 0.0))
        if s <= 0.0:
            return "--:--"
        mins = int(s // 60)
        rem = s - mins * 60
        return f"{mins:02d}:{rem:04.1f}"

    def _apply_final_review_status_styles(self, status: str):
        st = str(status or "pending").strip().lower()
        self._final_review_status = st
        want_ok = (st == "approved")
        want_re = (st == "reedit")
        if hasattr(self, "btn_final_approved"):
            self.btn_final_approved.blockSignals(True)
            self.btn_final_approved.setChecked(want_ok)
            self.btn_final_approved.blockSignals(False)
            if want_ok:
                self.btn_final_approved.setStyleSheet(
                    "padding: 5px 10px; background-color: #16A34A; color: white; "
                    "border: 2px solid #15803D; border-radius: 4px; font-weight: bold; font-size: 11px;"
                )
            else:
                self.btn_final_approved.setStyleSheet(
                    "padding: 5px 10px; background-color: #F0FDF4; color: #166534; "
                    "border: 1px solid #86EFAC; border-radius: 4px; font-weight: bold; font-size: 11px;"
                )
        if hasattr(self, "btn_final_reedit"):
            self.btn_final_reedit.blockSignals(True)
            self.btn_final_reedit.setChecked(want_re)
            self.btn_final_reedit.blockSignals(False)
            if want_re:
                self.btn_final_reedit.setStyleSheet(
                    "padding: 5px 10px; background-color: #E11D48; color: white; "
                    "border: 2px solid #9F1239; border-radius: 4px; font-weight: bold; font-size: 11px;"
                )
            else:
                self.btn_final_reedit.setStyleSheet(
                    "padding: 5px 10px; background-color: #FFF1F2; color: #9F1239; "
                    "border: 1px solid #FECDD3; border-radius: 4px; font-weight: bold; font-size: 11px;"
                )

    def _refresh_final_review_ui(self, proj: dict | None, *, edit_notes: dict | None = None):
        self._refresh_story_ai_bar()
        if not hasattr(self, "final_review_box"):
            return
        if not proj:
            self.lbl_final_merged_info.setText("请选择故事项目以查看 merged/ 最新成片与复审状态")
            self.lbl_final_merged_info.setToolTip("")
            self.btn_final_play_merged.setEnabled(False)
            self.btn_final_open_merged_dir.setEnabled(False)
            if hasattr(self, "btn_final_collect_one"):
                self.btn_final_collect_one.setEnabled(False)
            self.btn_final_approved.setEnabled(False)
            self.btn_final_reedit.setEnabled(False)
            self.txt_final_review_note.setEnabled(False)
            self._suppress_final_review_sync = True
            self.txt_final_review_note.clear()
            self._suppress_final_review_sync = False
            self._apply_final_review_status_styles("pending")
            if hasattr(self, "review_widget") and self.review_widget is not None:
                self.review_widget._refresh_merged_mode_badge()
            return

        self.btn_final_approved.setEnabled(True)
        self.btn_final_reedit.setEnabled(True)
        self.txt_final_review_note.setEnabled(True)
        self.btn_final_open_merged_dir.setEnabled(True)

        proj_dir = Path(proj["dir"])
        merged_info = find_latest_merged_video(proj_dir, proj.get("name") or "")
        proj["ai_merged_info"] = merged_info
        proj["ai_merged_video_path"] = merged_info["path"] if merged_info.get("exists") else ""
        proj["merged_collected"] = bool((not merged_info.get("exists")) and merged_info.get("collected"))
        proj["merged_collected_info"] = merged_info.get("collected_info") or {}
        if merged_info.get("exists"):
            proj["merged_video_path"] = merged_info["path"]
            self.btn_open_merged.setVisible(True)
            self.btn_open_merged.setText("▶ 看成片")
            dur_s = float(merged_info.get("duration_sec") or 0.0)
            if dur_s <= 0.0:
                cache_key = (merged_info["path"], int(merged_info.get("mtime") or 0))
                if cache_key in self._merged_dur_cache:
                    dur_s = self._merged_dur_cache[cache_key]
                else:
                    try:
                        from services.ffmpeg_helper import FFmpegHelper
                        dur_s = float(FFmpegHelper.get_media_duration(merged_info["path"]) or 0.0)
                    except Exception:
                        dur_s = 0.0
                    self._merged_dur_cache[cache_key] = dur_s
            dur_txt = self._fmt_dur_clock(dur_s)
            mb_txt = f"{merged_info.get('size_mb', 0.0):.2f} MB"
            upd_txt = merged_info.get("updated_at") or ""
            enc_part = f" · {merged_info['encoder']}" if merged_info.get("encoder") else ""
            self.lbl_final_merged_info.setText(
                f"🎬 {merged_info['filename']}\n⏱ {dur_txt}  |  💾 {mb_txt}{enc_part}  |  🕒 {upd_txt}"
            )
            self.lbl_final_merged_info.setToolTip(f"最新成片路径：{merged_info['path']}")
            self.lbl_final_merged_info.setStyleSheet(
                "font-size: 12px; font-weight: bold; color: #0F766E; background: #ECFDF5; "
                "border: 1px solid #6EE7B7; border-radius: 5px; padding: 7px 8px;"
            )
            self.btn_final_play_merged.setEnabled(True)
            if hasattr(self, "btn_final_collect_one"):
                self.btn_final_collect_one.setEnabled(True)
        elif proj["merged_collected"]:
            cinfo = proj["merged_collected_info"]
            cdate = str(cinfo.get("date") or "")
            cdest = str(cinfo.get("dest_path") or "")
            can_play_dest = bool(cdest and Path(cdest).is_file())
            self.btn_open_merged.setVisible(can_play_dest)
            self.btn_open_merged.setText("📦 看已归位成片")
            self.lbl_final_merged_info.setText(
                f"📦 已完成并归位移动（{cdate}）\n目标路径：{cdest or '上传汇总目录'}"
            )
            self.lbl_final_merged_info.setToolTip(f"已完成凭证：{cinfo.get('marker_path') or ''}")
            self.lbl_final_merged_info.setStyleSheet(
                "font-size: 12px; font-weight: bold; color: #115E59; background: #F0FDFA; "
                "border: 1px solid #5EEAD4; border-radius: 5px; padding: 7px 8px;"
            )
            self.btn_final_play_merged.setEnabled(can_play_dest)
            if hasattr(self, "btn_final_collect_one"):
                self.btn_final_collect_one.setEnabled(False)
        else:
            self.btn_open_merged.setVisible(False)
            self.lbl_final_merged_info.setText("暂无 merged/ 成片（AI 提交极速剪辑后将自动输出并显示于此）")
            self.lbl_final_merged_info.setToolTip(f"成片目录：{merged_info['merged_dir']}")
            self.lbl_final_merged_info.setStyleSheet(
                "font-size: 12px; color: #64748B; background: #F8FAFC; "
                "border: 1px solid #E2E8F0; border-radius: 5px; padding: 7px 8px;"
            )
            self.btn_final_play_merged.setEnabled(False)
            if hasattr(self, "btn_final_collect_one"):
                self.btn_final_collect_one.setEnabled(False)

        if hasattr(self, "review_widget") and self.review_widget is not None:
            self.review_widget._refresh_merged_mode_badge()

        notes = edit_notes if isinstance(edit_notes, dict) else load_project_edit_notes(proj_dir, proj.get("name") or "")
        fr = get_final_review_state(notes)
        self._apply_final_review_status_styles(fr["status"])
        self._suppress_final_review_sync = True
        self.txt_final_review_note.setPlainText(fr["note"])
        self._suppress_final_review_sync = False
        self._final_review_dirty = False

    def _on_final_review_note_changed(self):
        if self._suppress_final_review_sync or not self.current_project:
            return
        self._final_review_dirty = True
        note_txt = self.txt_final_review_note.toPlainText().strip()
        # Typing a note while still pending naturally flags "需 AI 重剪"
        if note_txt and self._final_review_status == "pending":
            self._apply_final_review_status_styles("reedit")
        self._final_review_save_timer.start()

    def _flush_final_review_save(self):
        if hasattr(self, "_final_review_save_timer") and self._final_review_save_timer.isActive():
            self._final_review_save_timer.stop()
        if not self._final_review_dirty or not self.current_project:
            self._final_review_dirty = False
            return
        self._persist_final_review(status=self._final_review_status, note=self.txt_final_review_note.toPlainText())

    def _persist_final_review(self, *, status: str, note: str):
        if not self.current_project:
            return
        proj_dir = self.current_project.get("dir") or ""
        if not proj_dir:
            return
        self._suppress_fs_watcher_for_self_write()
        merged_path = str(self.current_project.get("ai_merged_video_path") or self.current_project.get("merged_video_path") or "")
        _out, fr_state = save_project_final_review(
            proj_dir,
            project_name=self.current_project.get("name") or "",
            status=status,
            note=note,
            merged_video_path=merged_path,
        )
        self._final_review_dirty = False
        if hasattr(self, "review_widget") and self.review_widget is not None:
            rw_proj = getattr(self.review_widget, "_proj", None)
            if rw_proj and self._norm_dir_key(rw_proj.get("dir")) == self._norm_dir_key(proj_dir):
                if isinstance(getattr(self.review_widget, "_notes_data", None), dict):
                    self.review_widget._notes_data["final_review"] = {
                        "status": fr_state["status"],
                        "note": fr_state["note"],
                        "updated_at": fr_state["updated_at"],
                        "merged_video_path": fr_state["merged_video_path"],
                    }

    def on_final_review_status_clicked(self, target_status: str):
        if not self.current_project:
            return
        next_st = "pending" if self._final_review_status == target_status else target_status
        self._apply_final_review_status_styles(next_st)
        self._persist_final_review(status=next_st, note=self.txt_final_review_note.toPlainText())
        if hasattr(self, "lbl_copy_banner"):
            if next_st == "approved":
                self.lbl_copy_banner.setText("✅ 已标记成品过关（已写入 edit_notes.json）")
                self.lbl_copy_banner.setVisible(True)
            elif next_st == "reedit":
                self.lbl_copy_banner.setText("🔁 已标记需 AI 重剪（AI 通过 MCP 读取复审备注后可直接重剪）")
                self.lbl_copy_banner.setVisible(True)
        self._refresh_story_project_badges()

    def on_play_final_merged_video(self):
        """在软件内「🎬 审核与成片播放」内置高清播放器中直接播放当前项目的最终成片。"""
        if not self.current_project:
            return
        if hasattr(self, "review_widget") and self.review_widget is not None:
            if self.review_widget.has_pending_project() or getattr(self.review_widget, "_proj", None) is not self.current_project:
                self.review_widget.set_project(self.current_project)
            idx = self.right_tabs.indexOf(self.review_widget)
            if idx >= 0:
                self.right_tabs.setCurrentIndex(idx)
            self.review_widget.show_merged_video(autoplay=True)
            return
        vp = str(self.current_project.get("ai_merged_video_path") or self.current_project.get("merged_video_path") or "")
        if vp and Path(vp).is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(vp))

    def on_open_final_merged_dir(self):
        if not self.current_project:
            return
        if self.current_project.get("merged_collected"):
            dest_p = str((self.current_project.get("merged_collected_info") or {}).get("dest_path") or "")
            if dest_p and Path(dest_p).parent.is_dir():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(dest_p).parent)))
                return
        mdir = Path(self.current_project.get("merged_dir") or (Path(self.current_project["dir"]) / "merged"))
        mdir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(mdir)))

    # ── Antigravity CLI 自动化闭环（步骤 7 视频返修 & 步骤 8 精剪合拼/重剪）──
    def _connect_agy_signals(self):
        if self.agy_runner is None:
            return
        for sig, slot in (
            (self.agy_runner.job_updated, self._on_story_agy_updated),
            (self.agy_runner.job_finished, self._on_story_agy_finished),
            (self.agy_runner.queue_changed, self._on_story_agy_queue_changed),
        ):
            try:
                sig.disconnect(slot)
            except Exception:
                pass
            sig.connect(slot)

    def _resolve_matching_gpt_dir(self, story_proj_name: str) -> tuple[str, str]:
        """Finds matching GPT project folder & root if present, so Step 7 can sync Batch 2 keyframes cleanly."""
        mw = getattr(self, "mw", None)
        gpt_tab = (mw._get_loaded_tab("gpt_image") if hasattr(mw, "_get_loaded_tab") else getattr(mw, "gpt_image_tab", None)) if mw is not None else None
        root_str = ""
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        if gpt_tab is not None and hasattr(gpt_tab, "model"):
            root_str = str(gpt_tab.model.projects_root_dir or "").strip()
        elif cm is not None:
            root_str = str(getattr(cm, "gpt_projects_root_dir", "") or "").strip()
        if root_str:
            cand = Path(root_str) / story_proj_name
            if cand.is_dir():
                return str(cand), root_str
        return "", root_str

    def on_trigger_final_reedit_now(self):
        """保存成品复审备注（如已填备注自动标为 reedit）后一键触发当前项目步骤 8 重剪。"""
        if not self.current_project:
            QMessageBox.information(self, "提示", "请先选择一个故事项目。")
            return
        note_txt = self.txt_final_review_note.toPlainText().strip()
        if note_txt and self._final_review_status != "reedit":
            self._apply_final_review_status_styles("reedit")
            self._persist_final_review(status="reedit", note=note_txt)
        else:
            self._flush_final_review_save()
        self.on_trigger_story_ai_stage("edit_and_merge_video", explicit_projects=[self.current_project], allow_checked_batch=False)

    def _project_rework_check(self, proj: dict) -> tuple[bool, int, bool]:
        """检查故事项目是否真的包含标红「🔁 返修」片段。
        返回: (has_rework, rework_count, has_edit_or_global_only)
        """
        sdir = str((proj or {}).get("dir") or "").strip()
        pname = str((proj or {}).get("name") or "").strip()
        if not sdir:
            return False, 0, False
        notes_data = load_project_edit_notes(sdir, pname)
        eval_proj = proj
        if not (proj or {}).get("segments") and Path(sdir).is_dir():
            try:
                eval_proj = scan_story_project(Path(sdir))
            except Exception:
                eval_proj = proj
        summary = get_project_review_summary(eval_proj, notes_data)
        rw_cnt = len(summary.get("rework_segments") or [])
        if rw_cnt == 0 and not (eval_proj or {}).get("segments"):
            # 兜底：当项目目录尚未扫描到 segments 列表时，直接检查 edit_notes.json 中是否存在 mode=='rework'
            rw_cnt = sum(
                1
                for seg_k in (notes_data.get("segments") or {}).keys()
                if get_segment_note_state(notes_data, seg_k).get("note_mode") == "rework"
            )
        has_rework = rw_cnt > 0
        has_edit_only = (not has_rework) and bool(summary.get("edit_segments") or summary.get("global_note"))
        return has_rework, rw_cnt, has_edit_only

    def on_trigger_story_ai_stage(
        self,
        stage: str,
        *,
        explicit_projects: list[dict] | None = None,
        allow_checked_batch: bool = True,
    ):
        if self.agy_runner is None:
            QMessageBox.warning(self, "AI 引擎未就绪", "当前未初始化 Antigravity 调度器。")
            return

        # Flush any unsaved notes from both Tab 1 (final review) & Tab 3 (segment review)
        self._flush_final_review_save()
        if hasattr(self, "review_widget") and self.review_widget is not None:
            try:
                self.review_widget._flush_pending_save()
            except Exception:
                pass

        targets: list[dict] = []
        if explicit_projects:
            targets = [p for p in explicit_projects if isinstance(p, dict) and p.get("dir")]
        elif allow_checked_batch:
            checked = self._checked_projects()
            if checked:
                targets = checked
            elif self.current_project:
                targets = [self.current_project]
        elif self.current_project:
            targets = [self.current_project]

        if not targets:
            QMessageBox.information(self, "提示", "请先选中（或在左侧勾选多个）故事项目。")
            return

        submitted: list[dict] = []
        skipped_dup: list[str] = []
        skipped_no_rework: list[tuple[str, str]] = []
        errors: list[str] = []
        story_root = self.get_story_root_dir()
        is_video_rework = (stage in ("rework_story_videos", "muse_compliance_rework"))
        for proj in targets:
            pname = str(proj.get("name") or "").strip()
            sdir = str(proj.get("dir") or "").strip()
            if not pname or not sdir:
                continue
            if is_video_rework:
                has_rw, rw_cnt, has_edit_only = self._project_rework_check(proj)
                if not has_rw:
                    why = "仅含剪辑备注（无红色返修片段）" if has_edit_only else "未标记红色返修片段"
                    skipped_no_rework.append((pname, why))
                    self._log_rh(f"⏭️ 故事项目「{pname}」{why}，已自动跳过，不提交 AI 视频返修队列")
                    continue
            gpt_dir, gpt_root = self._resolve_matching_gpt_dir(pname)
            story_intake: dict = {}
            story_oral_segs: list = []
            story_oral_rules = ""
            if gpt_dir:
                try:
                    intake_p = Path(gpt_dir) / "project_intake.json"
                    if intake_p.is_file():
                        story_intake = json.loads(intake_p.read_text(encoding="utf-8"))
                        if not isinstance(story_intake, dict):
                            story_intake = {}
                except Exception:
                    story_intake = {}
            cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
            if story_intake.get("foreign_script") and cm is not None:
                try:
                    cm.load()
                    story_oral_segs = cm.segment_foreign_oral_script(story_intake["foreign_script"])
                    story_oral_rules = cm.get_oral_segmentation_summary()
                except Exception:
                    pass
            ctx = {
                "project_name": pname,
                "project_dir": gpt_dir or sdir,
                "projects_root_dir": gpt_root,
                "story_project_dir": sdir,
                "story_root_dir": story_root,
                "intake": story_intake,
                "oral_segments": story_oral_segs,
                "oral_rules_summary": story_oral_rules,
            }
            try:
                job = self.agy_runner.submit_stage(stage, pname, project_dir=sdir, context=ctx)
                if job.get("already_queued"):
                    skipped_dup.append(pname)
                    self._log_rh(f"ℹ️ 故事项目「{pname}」已在 AI 队列执行/等待同一阶段，已去重跳过")
                else:
                    submitted.append(job)
                    self._log_rh(f"🤖 已加入 AI 队列 [{job['stage_label']}] -> {pname} (job={job['job_id']})")
            except Exception as e:
                errors.append(f"{pname}: {e}")

        self._refresh_story_ai_bar()
        self._refresh_story_project_badges()
        skip_rw_txt = f"（已自动跳过 {len(skipped_no_rework)} 个无红色返修片段项）" if skipped_no_rework else ""
        if submitted and hasattr(self, "lbl_copy_banner"):
            if len(submitted) == 1:
                j0 = submitted[0]
                self.lbl_copy_banner.setText(f"🤖 已加入 AI 队列：{j0['stage_label']}（{j0['project_name']}）{skip_rw_txt}")
            else:
                self.lbl_copy_banner.setText(
                    f"🚀 已批量加入 {len(submitted)} 个故事项目到 AI 队列{skip_rw_txt}（并发上限 {self.agy_runner.max_concurrency()} 路，其余自动排队）"
                )
            self.lbl_copy_banner.setVisible(True)
        if is_video_rework and hasattr(self, "review_widget") and self.review_widget is not None and hasattr(self.review_widget, "lbl_export_status"):
            if submitted:
                self.review_widget.lbl_export_status.setText(
                    f"🤖 已筛选提交 {len(submitted)} 个待返修项目至 Antigravity 队列{skip_rw_txt}"
                )
                self.review_widget.lbl_export_status.setVisible(True)
            elif skipped_no_rework:
                self.review_widget.lbl_export_status.setText(
                    f"⏭️ 所选 {len(skipped_no_rework)} 个项目均无红色「🔁 返修」片段，未提交 AI 队列"
                )
                self.review_widget.lbl_export_status.setVisible(True)
        if errors:
            QMessageBox.warning(self, "部分任务提交失败", "\n".join(errors))
        elif not submitted and skipped_no_rework:
            extra_dup = f"；另有 {len(skipped_dup)} 个已在队列中" if skipped_dup else ""
            QMessageBox.information(
                self,
                "无需 AI 视频返修",
                f"所选项目中 {len(skipped_no_rework)} 个均未标记红色「🔁 返修」片段"
                f"（仅含剪辑备注或无返修项无需视频返修{extra_dup}），已全部自动跳过，未消耗 AI 算力。",
            )
        elif not submitted and skipped_dup:
            QMessageBox.information(self, "已在 AI 队列中", f"所选故事项目已在执行或排队中（{len(skipped_dup)} 个），无需重复加入。")

    def _refresh_story_ai_bar(self):
        if not hasattr(self, "story_ai_bar_frame") or self.agy_runner is None:
            return
        cur_name = str((self.current_project or {}).get("name") or "")
        cur_dir = str((self.current_project or {}).get("dir") or "")
        active = self.agy_runner.get_project_queue_state(cur_name, cur_dir) if cur_name else None
        if isinstance(active, dict) and "stage_short" in active and "status_text" in active:
            self.lbl_story_ai_status.setText(f"🤖 [{active['stage_short']}] {active['status_text']}")
            self.btn_story_ai_stop.setVisible(True)
            self.story_ai_bar_frame.setVisible(True)
        else:
            try:
                counts = self.agy_runner.get_counts()
                r_cnt, q_cnt = counts
                r_cnt, q_cnt = int(r_cnt), int(q_cnt)
            except (TypeError, ValueError):
                r_cnt, q_cnt = 0, 0
            if r_cnt > 0 or q_cnt > 0:
                self.lbl_story_ai_status.setText(f"🤖 后台并行 Antigravity 运行中 {r_cnt} · 排队 {q_cnt}")
                self.btn_story_ai_stop.setVisible(False)
                self.story_ai_bar_frame.setVisible(True)
            else:
                self.story_ai_bar_frame.setVisible(False)

    def _get_bgm_library_model(self):
        mw = getattr(self, "main_window", None) or getattr(self, "mw", None) or self.window()
        return getattr(mw, "bgm_library_model", None) if mw is not None else None

    def _open_bgm_library_tab(self):
        mw = getattr(self, "main_window", None) or getattr(self, "mw", None) or self.window()
        if mw is not None and hasattr(mw, "main_tab_widget") and hasattr(mw, "_get_tab_slot_widget"):
            mw.main_tab_widget.setCurrentWidget(mw._get_tab_slot_widget("bgm_library"))

    def refresh_bgm_selector(self):
        if hasattr(self, "review_widget") and self.review_widget is not None:
            self.review_widget.refresh_bgm_ui_from_disk()
        self._refresh_story_project_badges()

    def on_batch_pick_library_bgm_for_checked(
        self,
        *,
        explicit_projects: list[dict] | None = None,
    ) -> dict | None:
        targets = explicit_projects if explicit_projects is not None else self._checked_projects()
        if not targets:
            QMessageBox.information(
                self,
                "提示",
                "请先在左侧「故事项目」列表勾选要统一设置配乐的任务（可点左上角「全选」）。",
            )
            return None
        bgm_model = self._get_bgm_library_model()
        if bgm_model is None:
            QMessageBox.information(self, "提示", "音乐库尚未初始化，请先打开左侧「🎵 音乐库与配乐」查看。")
            return None
        from views.bgm_library_tab import BgmPickerDialog

        dlg = BgmPickerDialog(bgm_model, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.selected_track:
            return None
        tr = dlg.selected_track
        return self.on_batch_set_story_bgm(
            "library",
            bgm_path=str(tr.get("path") or "").replace("\\", "/"),
            bgm_title=str(tr.get("title") or ""),
            explicit_projects=targets,
        )

    def on_batch_apply_bgm_config_to_checked(self, cfg: dict) -> dict:
        norm = normalize_bgm_config(cfg)
        return self.on_batch_set_story_bgm(
            norm["mode"],
            bgm_path=norm.get("bgm_path", ""),
            bgm_title=norm.get("bgm_title", ""),
            volume=norm.get("volume"),
            ducking=norm.get("ducking"),
        )

    def on_batch_set_story_bgm(
        self,
        mode: str,
        *,
        bgm_path: str = "",
        bgm_title: str = "",
        volume: float | None = None,
        ducking: bool | None = None,
        explicit_projects: list[dict] | None = None,
        silent: bool = False,
    ) -> dict:
        targets = explicit_projects if explicit_projects is not None else self._checked_projects()
        if not targets:
            if not silent:
                QMessageBox.information(
                    self,
                    "提示",
                    "请先在左侧「故事项目」列表勾选要统一设置配乐的任务（可点左上角「全选」）。",
                )
            return {"ok": False, "mode": mode, "updated_dirs": [], "updated_count": 0, "skipped_song_lead": [], "errors": []}

        if hasattr(self, "review_widget") and self.review_widget is not None:
            try:
                self.review_widget._flush_pending_save()
            except Exception:
                pass
        self._suppress_fs_watcher_for_self_write()

        res = batch_set_projects_bgm_mode(
            [p["dir"] for p in targets if isinstance(p, dict) and p.get("dir")],
            mode,
            bgm_path=bgm_path,
            bgm_title=bgm_title,
            volume=volume,
            ducking=ducking,
            skip_song_lead=True,
        )
        if self.current_project and hasattr(self, "review_widget") and self.review_widget is not None:
            self.review_widget.refresh_bgm_ui_from_disk()

        updated_keys = {self._norm_dir_key(d) for d in res.get("updated_dirs") or []}
        by_dir_key = {self._norm_dir_key(p.get("dir") or ""): p for p in self.projects if p.get("dir")}
        for i in range(self.list_projects.count()):
            it = self.list_projects.item(i)
            if not it:
                continue
            item_key = self._norm_dir_key(str(it.data(Qt.ItemDataRole.UserRole) or ""))
            if item_key in updated_keys:
                p_obj = by_dir_key.get(item_key)
                if p_obj:
                    self._apply_story_project_item_visuals(it, p_obj)

        mode_labels = {
            "ai_auto_library": "🤖 AI 从本地音乐库自动匹配",
            "library": f"📚 本地音乐库（{bgm_title or (Path(bgm_path).name if bgm_path else '未选曲')}）",
            "generate": "✨ 新增 Gemini 生成配乐",
            "none": "⚪ 无配乐",
            "song_lead": "🎤 歌曲主唱音轨",
        }
        mode_label = mode_labels.get(res.get("mode", mode), mode)
        msg_parts = [f"已将 {res.get('updated_count', 0)} 个勾选项目设为：{mode_label}"]
        skipped = res.get("skipped_song_lead") or []
        if skipped:
            msg_parts.append(f"已自动跳过并保护 {len(skipped)} 个「🎤 主唱歌曲模式」项目：{'、'.join(skipped[:5])}{' 等' if len(skipped) > 5 else ''}")
        errs = res.get("errors") or []
        if errs:
            msg_parts.append(f"失败 {len(errs)} 项：{'；'.join(errs[:3])}")
        summary_msg = "🎵 " + "\n".join(msg_parts)
        self._log_rh(summary_msg.replace("\n", " ｜ "))
        if not silent:
            QMessageBox.information(self, "批量设置配乐完成", summary_msg)
        return res

    def _on_stop_story_ai(self):
        if self.agy_runner is None or not self.current_project:
            return
        active = self.agy_runner.get_active_job_for_project(
            str(self.current_project.get("name") or ""),
            str(self.current_project.get("dir") or ""),
        )
        if active:
            self.agy_runner.cancel_job(active["job_id"])
            self._log_rh(f"⏹ 已停止故事项目「{self.current_project.get('name')}」的 Antigravity 任务")
            self._refresh_story_ai_bar()
            self._refresh_story_project_badges()

    def _on_open_story_ai_queue(self):
        if self.mw is not None and hasattr(self.mw, "open_agy_config_dialog"):
            self.mw.open_agy_config_dialog(initial_tab=1)

    def _on_story_agy_updated(self, snap: dict):
        if snap.get("scope") == "story":
            self._refresh_story_ai_bar()
            self._schedule_story_badge_refresh()

    def _on_story_agy_queue_changed(self, _r: int, _q: int):
        self._refresh_story_ai_bar()
        self._schedule_story_badge_refresh()

    def _on_story_agy_finished(self, snap: dict):
        if snap.get("scope") == "story":
            self._refresh_story_ai_bar()
            self._schedule_story_badge_refresh()
            st = snap.get("status")
            pname = snap.get("project_name")
            if st == "done":
                self._log_rh(f"✅ Antigravity 完成 [{snap.get('stage_label')}]：{pname} ({snap.get('elapsed_sec', 0):.1f}s)")
                if snap.get("stage") == "muse_sheet_submit":
                    QTimer.singleShot(1200, lambda: self.on_muse_sheet_refresh(silent=True))
                elif snap.get("stage") == "muse_fast_skeleton":
                    self._on_muse_fast_skeleton_agy_done(snap)
                elif self.get_story_root_dir():
                    self.reload_story_projects(from_watcher=False)
            elif st == "failed":
                self._log_rh(f"❌ Antigravity 失败 [{snap.get('stage_label')}]：{pname} -> {snap.get('error')}")
                if snap.get("stage") == "muse_fast_skeleton":
                    self._pending_muse_fast_launch = None

    def on_story_edit_progress(self, payload: dict):
        """Receives live AI fast-edit render progress events from MCP Bridge or local engine."""
        if not isinstance(payload, dict):
            return
        pdir_key = self._norm_dir_key(payload.get("project_dir"))
        if pdir_key:
            self._ai_edit_jobs_by_dir[pdir_key] = dict(payload)
            self._update_project_item_render_badge(pdir_key, payload)

        cur_key = self._norm_dir_key((self.current_project or {}).get("dir"))
        if not pdir_key or (cur_key and cur_key == pdir_key):
            self._refresh_ai_edit_progress_ui(self.current_project, explicit_job=payload)

        status = str(payload.get("status") or "").lower()
        if status == "completed":
            if cur_key and cur_key == pdir_key and self.current_project:
                self._refresh_final_review_ui(self.current_project)
            self._log_rh(f"🎬 {payload.get('message') or 'AI 极速剪辑成片完成'}")
        elif status == "failed":
            self._log_rh(f"❌ AI 极速剪辑失败：{payload.get('error') or payload.get('message')}")

    def _update_project_item_render_badge(self, pdir_key: str, job: dict):
        if not hasattr(self, "list_projects"):
            return
        proj = next((p for p in self.projects if self._norm_dir_key(p.get("dir")) == pdir_key), None)
        if not proj:
            return
        # Refresh merged status from disk when render completes so 🏆已出成片 badge appears immediately
        if str(job.get("status") or "").lower() == "completed" and proj.get("dir") and Path(proj["dir"]).is_dir():
            fresh = scan_story_project(Path(proj["dir"]), default_flow_model=self._active_flow_model())
            for idx, p in enumerate(self.projects):
                if self._norm_dir_key(p.get("dir")) == pdir_key:
                    self.projects[idx] = fresh
                    proj = fresh
                    break
        for i in range(self.list_projects.count()):
            it = self.list_projects.item(i)
            if not it:
                continue
            item_dir = str(it.data(Qt.ItemDataRole.UserRole) or "")
            if self._norm_dir_key(item_dir) != pdir_key:
                continue
            self._apply_story_project_item_visuals(it, proj)
            break

    def _refresh_ai_edit_progress_ui(self, proj: dict | None, *, explicit_job: dict | None = None):
        if not hasattr(self, "ai_edit_progress_frame"):
            return
        job = explicit_job
        if job is None and proj:
            job = self._ai_edit_jobs_by_dir.get(self._norm_dir_key(proj.get("dir")))
        if not isinstance(job, dict):
            self.ai_edit_progress_frame.setVisible(False)
            return

        status = str(job.get("status") or "").lower()
        pct = max(0, min(100, int(job.get("progress") or 0)))
        enc = str(job.get("encoder") or "")
        stage = str(job.get("stage") or "")
        eta = job.get("eta_sec")
        msg = str(job.get("message") or "")

        if status in ("queued", "running"):
            stage_zh = {
                "queued": "排队中",
                "probe_encoder": "探测编码器",
                "analyze_loudness": "响度分析",
                "render_clips": "并行渲染片段",
                "verify_loudness": "响度校验",
                "concat_master": "拼接封装",
            }.get(stage, stage or "渲染中")
            eta_txt = f" · 预计剩余 {float(eta):.0f}s" if (eta is not None and float(eta) > 0.4) else ""
            enc_txt = f" · 编码器: {enc}" if enc else ""
            done_c = int(job.get("completed_clips") or 0)
            tot_c = int(job.get("total_clips") or 0)
            clip_txt = f" · 片段 {done_c}/{tot_c}" if tot_c > 0 else ""
            self.lbl_ai_edit_status.setText(f"⚡ AI 极速剪辑 {pct}% · {stage_zh}{clip_txt}{enc_txt}{eta_txt}")
            self.lbl_ai_edit_status.setStyleSheet("font-size: 11px; font-weight: bold; color: #1E40AF; border: none;")
            self.ai_edit_progress_frame.setStyleSheet(
                "QFrame { background-color: #EFF6FF; border: 1px solid #93C5FD; border-radius: 5px; }"
            )
            self.pbar_ai_edit.setStyleSheet(
                "QProgressBar { background-color: #DBEAFE; border: none; border-radius: 4px; }"
                "QProgressBar::chunk { background-color: #2563EB; border-radius: 4px; }"
            )
            self.pbar_ai_edit.setValue(pct)
            self.pbar_ai_edit.setVisible(True)
            self.btn_ai_edit_dismiss.setVisible(False)
            self.ai_edit_progress_frame.setVisible(True)
        elif status == "completed":
            self.lbl_ai_edit_status.setText(msg or f"✅ AI 精剪完成（{enc}）")
            self.lbl_ai_edit_status.setStyleSheet("font-size: 11px; font-weight: bold; color: #065F46; border: none;")
            self.ai_edit_progress_frame.setStyleSheet(
                "QFrame { background-color: #ECFDF5; border: 1px solid #6EE7B7; border-radius: 5px; }"
            )
            self.pbar_ai_edit.setValue(100)
            self.pbar_ai_edit.setVisible(False)
            self.btn_ai_edit_dismiss.setVisible(True)
            self.ai_edit_progress_frame.setVisible(True)
        elif status == "failed":
            err_txt = str(job.get("error") or msg or "渲染失败")
            self.lbl_ai_edit_status.setText(f"❌ AI 极速剪辑失败：{err_txt}")
            self.lbl_ai_edit_status.setStyleSheet("font-size: 11px; font-weight: bold; color: #9F1239; border: none;")
            self.ai_edit_progress_frame.setStyleSheet(
                "QFrame { background-color: #FFF1F2; border: 1px solid #FDA4AF; border-radius: 5px; }"
            )
            self.pbar_ai_edit.setVisible(False)
            self.btn_ai_edit_dismiss.setVisible(True)
            self.ai_edit_progress_frame.setVisible(True)
        else:
            self.ai_edit_progress_frame.setVisible(False)

    # ──────────────────────────────────────────────
    # 多平台全局托管（支持 Dola + PixVerse + Google Flow + RunningHub，严格隔离 chatgpt/vids）
    # ──────────────────────────────────────────────
    def _rh_clients(self) -> list[dict]:
        try:
            all_c = self.plugin_server.get_online_clients() if self.plugin_server else []
            return [c for c in all_c if str(c.get("platform") or "").lower() == "runninghub"]
        except Exception:
            return []

    def _pixverse_clients(self) -> list[dict]:
        try:
            all_c = self.plugin_server.get_online_clients() if self.plugin_server else []
            return [c for c in all_c if str(c.get("platform") or "").lower() == "pixverse"]
        except Exception:
            return []

    def _dola_clients(self) -> list[dict]:
        try:
            all_c = self.plugin_server.get_online_clients() if self.plugin_server else []
            return [c for c in all_c if str(c.get("platform") or "").lower() == "dola"]
        except Exception:
            return []

    def _muse_clients(self) -> list[dict]:
        try:
            all_c = self.plugin_server.get_online_clients() if self.plugin_server else []
            return [c for c in all_c if str(c.get("platform") or "").lower() == "muse"]
        except Exception:
            return []

    def _flow_clients(self) -> list[dict]:
        try:
            all_c = self.plugin_server.get_online_clients() if self.plugin_server else []
            return [
                c for c in all_c
                if str(c.get("platform") or "flow").lower() not in ("runninghub", "pixverse", "dola", "muse", "chatgpt", "gpt", "vids")
            ]
        except Exception:
            return []

    def _story_all_clients(self) -> list[dict]:
        return self._muse_clients() + self._dola_clients() + self._pixverse_clients() + self._flow_clients() + self._rh_clients()

    @staticmethod
    def _client_story_platform(c: dict) -> str:
        plat = str((c or {}).get("platform") or "flow").lower()
        if plat == "runninghub":
            return STORY_PLATFORM_RUNNINGHUB
        if plat == "pixverse":
            return STORY_PLATFORM_PIXVERSE
        if plat == "dola":
            return STORY_PLATFORM_DOLA
        if plat == "muse":
            return STORY_PLATFORM_MUSE
        return STORY_PLATFORM_FLOW

    def _is_recognizing(self) -> bool:
        return bool(self.plugin_server and self.plugin_server.is_running())

    def _log_rh(self, text: str):
        line = f"[{time.strftime('%H:%M:%S')}] {text}"
        if hasattr(self, "rh_log_drawer") and self.rh_log_drawer is not None:
            self.rh_log_drawer.append_log(line)
        else:
            self.txt_rh_log.append(line)
        logger.info(f"[RunningHub] {text}")

    def showEvent(self, event):
        super().showEvent(event)
        if self._rh_refresh_dirty:
            self._rh_refresh_dirty = False
            self._refresh_rh_clients()
        if self._fs_reload_dirty:
            self._fs_reload_dirty = False
            QTimer.singleShot(100, self._on_fs_reload_timeout)

    def _schedule_rh_refresh(self, *args):
        if not self.isVisible():
            self._rh_refresh_dirty = True
            return
        if self._rh_refresh_pending:
            return
        self._rh_refresh_pending = True
        QTimer.singleShot(250, self._refresh_rh_clients)

    def on_toggle_recognition(self):
        if not self.plugin_server:
            return
        if self.plugin_server.is_running():
            if self.rh_running:
                if QMessageBox.question(self, "确认停止", "RunningHub 托管任务正在运行，确定要断开识别吗？") != QMessageBox.StandardButton.Yes:
                    return
                self.on_rh_stop_run()
            self.plugin_server.stop()
            self._log_rh("⏹ 已停止识别浏览器")
        else:
            if self.plugin_server.start():
                self._log_rh("🔌 已开启识别：请在 Chrome 打开 RunningHub (runninghub.ai/runow/) 或 Google Flow (flow.google.com) 页面")
            else:
                QMessageBox.warning(self, "启动失败", "端口 18188 / 8000 / 8765 被占用。")
        self._refresh_rh_clients()
        if self.mw and hasattr(self.mw, "update_plugin_status_ui"):
            try:
                self.mw.update_plugin_status_ui()
            except Exception:
                pass

    def on_rh_refresh_clients(self):
        if self.get_story_root_dir():
            self.reload_story_projects(from_watcher=True)
        if self.plugin_server and not self.plugin_server.is_running():
            self.plugin_server.start()
        rh_c = self._rh_clients()
        px_c = self._pixverse_clients()
        dl_c = self._dola_clients()
        ms_c = self._muse_clients()
        flow_c = self._flow_clients()
        rh_model = self._active_rh_model()
        rh_params = {"model": rh_model, "auto_prepare": True}
        if self.plugin_server and (rh_c or px_c or dl_c or ms_c or flow_c):
            try:
                n_rh = self.plugin_server.query_all_clients_points(platform="runninghub", params=rh_params)
            except TypeError:
                n_rh = len(rh_c)
                for c in rh_c:
                    self.plugin_server.send_rpc_action(c["client_id"], "get_points", rh_params)
            n_px = len(px_c)
            for c in px_c:
                self.plugin_server.send_rpc_action(c["client_id"], "get_points", {"auto_claim": True})
            n_dl = len(dl_c)
            for c in dl_c:
                self.plugin_server.send_rpc_action(c["client_id"], "get_points", {})
            n_ms = len(ms_c)
            for c in ms_c:
                self.plugin_server.send_rpc_action(c["client_id"], "get_points", {})
            try:
                n_fl = self.plugin_server.query_all_clients_points(platform="flow")
            except TypeError:
                n_fl = len(flow_c)
                for c in flow_c:
                    self.plugin_server.send_rpc_action(c["client_id"], "get_points", {})
            self._log_rh(
                f"🔄 已请求检测额度：{n_ms} 个 Muse、{n_fl} 个 Flow、{n_dl} 个 Dola、{n_px} 个 PixVerse（含自动领每日30分）、{n_rh} 个 RH"
            )
        elif self.plugin_server:
            self._log_rh("ℹ️ 当前暂无已连接的 Muse / Flow / Dola / PixVerse / RH 浏览器，请先开启识别并打开浏览器")
        self._refresh_rh_clients()

    def _get_bm_model(self):
        mw = getattr(self, "mw", None)
        if not mw:
            return None
        bm_model = getattr(mw, "browser_manager_model", None)
        if bm_model is not None:
            return bm_model
        bm_tab = mw._get_loaded_tab("browser_manager") if hasattr(mw, "_get_loaded_tab") else getattr(mw, "browser_manager_tab", None)
        return getattr(bm_tab, "model", None) if bm_tab else None

    def _get_flow_clients_from_server(self) -> list[dict]:
        ps = getattr(self, "plugin_server", None)
        if not ps:
            return []
        getter = getattr(ps, "get_online_clients", None) or getattr(ps, "get_all_clients", None)
        if not callable(getter):
            return []
        try:
            raw = getter(platform="flow")
        except TypeError:
            raw = getter()
        except Exception:
            return []
        return [
            c for c in (raw or [])
            if isinstance(c, dict) and not c.get("secondary_tab") and str(c.get("platform") or "").lower() == "flow"
        ]

    def _get_story_flow_wave_min_points(self, scope_tasks=None) -> int:
        try:
            pts_list = []
            for t in (scope_tasks or []):
                if not isinstance(t, dict):
                    continue
                if normalize_story_platform(t.get("platform")) != STORY_PLATFORM_FLOW:
                    continue
                dur = t.get("duration", 10)
                pts = int(t.get("points_cost") or flow_points_for_duration(dur, getattr(self, "cm", None), model=t.get("model") or self._active_flow_model(), resolution=t.get("resolution")) or 0)
                if pts > 0:
                    pts_list.append(pts)
            if pts_list:
                return min(pts_list)
        except Exception:
            pass
        return flow_points_for_duration(3, getattr(self, "cm", None), model=self._active_flow_model())

    def _record_story_wave_flow_points_now(self, cids=None):
        bm_model = self._get_bm_model()
        if not bm_model or not callable(getattr(bm_model, "record_flow_points", None)) or not self.plugin_server:
            return
        cid_set = set(str(x) for x in cids) if cids else None
        updated = []
        for c in self._get_flow_clients_from_server():
            cid = str(c.get("client_id") or "")
            if cid_set is not None and cid not in cid_set:
                continue
            if c.get("points_known") and c.get("remaining_points") is not None:
                try:
                    pts = int(c.get("remaining_points"))
                    bm_model.record_flow_points(c, pts, force_save=False)
                    lbl = c.get("account_alias") or c.get("email") or c.get("profile_name") or cid
                    updated.append(f"{lbl}={pts}分")
                except Exception:
                    pass
        if updated:
            try:
                if callable(getattr(bm_model, "save", None)):
                    bm_model.save()
                bm_tab = (self.mw._get_loaded_tab("browser_manager") if hasattr(self.mw, "_get_loaded_tab") else getattr(self.mw, "browser_manager_tab", None)) if getattr(self, "mw", None) else None
                if bm_tab and callable(getattr(bm_tab, "refresh_table", None)):
                    bm_tab.refresh_table()
            except Exception:
                pass
            self._log_rh(f"💳 已记录本批故事 Flow 最新剩余积分: {', '.join(updated)}")

    def _refresh_story_flow_wave_points_then_close(self, stop_after_close: bool = False):
        import time
        sched = self._get_wave_scheduler_for_platform(STORY_PLATFORM_FLOW)
        if not self.rh_wave_active or not sched or not sched.is_active():
            return
        if self._story_post_wave_points_state is not None:
            if stop_after_close:
                self._story_post_wave_points_state["stop_after_close"] = True
            return
        target_cids = set(str(x) for x in self._get_wave_ready_cids_for_platform(STORY_PLATFORM_FLOW) if x)
        baseline = {}
        if self.plugin_server:
            all_flow = self._get_flow_clients_from_server()
            if not target_cids:
                target_cids = {str(c.get("client_id") or "") for c in all_flow if c.get("client_id")}
            for c in all_flow:
                cid = str(c.get("client_id") or "")
                if cid and cid in target_cids:
                    baseline[cid] = float(c.get("points_updated_at") or 0.0)
                    if callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            self.plugin_server.send_rpc_action(cid, "get_points", {})
                        except Exception:
                            pass
        if not baseline:
            self._record_story_wave_flow_points_now(target_cids or None)
            sched.notify_wave_tasks_done(stop_after_close=stop_after_close)
            return
        self._log_rh(f"🔄 故事视频 Flow 本批完成，关闭浏览器前正在刷新 {len(baseline)} 个账号最新积分...")
        self._story_post_wave_points_state = {
            "baseline": baseline,
            "stop_after_close": bool(stop_after_close),
            "deadline": time.time() + 10.0,
        }
        self._story_post_wave_points_timer.start()

    def _poll_story_post_wave_points_refresh(self):
        import time
        st = self._story_post_wave_points_state
        if not st or not self.rh_wave_active:
            self._story_post_wave_points_timer.stop()
            self._story_post_wave_points_state = None
            return
        baseline = st.get("baseline") or {}
        pending = 0
        if self.plugin_server:
            by_cid = None
            has_get_client = callable(getattr(self.plugin_server, "get_client", None))
            for cid, old_ts in baseline.items():
                if has_get_client:
                    c = self.plugin_server.get_client(cid)
                else:
                    if by_cid is None:
                        by_cid = {str(x.get("client_id") or ""): x for x in self._get_flow_clients_from_server()}
                    c = by_cid.get(cid)
                if not c:
                    continue
                if float(c.get("points_updated_at") or 0.0) <= old_ts:
                    pending += 1
        if pending > 0 and time.time() < float(st.get("deadline") or 0.0):
            return
        self._story_post_wave_points_timer.stop()
        self._story_post_wave_points_state = None
        if pending > 0:
            self._log_rh(f"⚠️ 故事 Flow 收尾刷新积分等待超时（仍有 {pending} 个未回传），先保存已获取积分后关闭本批浏览器")
        self._record_story_wave_flow_points_now(list(baseline.keys()))
        sched = self._get_wave_scheduler_for_platform(STORY_PLATFORM_FLOW)
        if sched and sched.is_active():
            sched.notify_wave_tasks_done(stop_after_close=bool(st.get("stop_after_close")))

    def _rh_client_key(self, c: dict) -> str:
        return str((c or {}).get("instance_id") or (c or {}).get("client_id") or "")

    def _rh_is_client_not_logged_in(self, c: dict) -> bool:
        if not c:
            return False
        cid = str(c.get("client_id") or "")
        iid = str(c.get("instance_id") or "")
        if c.get("logged_in") is True:
            if cid:
                self._rh_not_logged_in_cids.discard(cid)
            if iid:
                self._rh_not_logged_in_cids.discard(iid)
            return False
        if c.get("logged_in") is False:
            return True
        if (cid and cid in self._rh_not_logged_in_cids) or (iid and iid in self._rh_not_logged_in_cids):
            return True
        bm_model = self._get_bm_model()
        if bm_model and callable(getattr(bm_model, "is_rh_not_logged_in", None)):
            try:
                if bm_model.is_rh_not_logged_in(c):
                    return True
            except Exception:
                pass
        return False

    def _resolve_client_story_platform(self, cid: str, info: dict | None = None, plan_entry: dict | None = None) -> str:
        if isinstance(info, dict) and info.get("platform"):
            return self._client_story_platform(info)
        if isinstance(plan_entry, dict) and plan_entry.get("platform"):
            return normalize_story_platform(plan_entry.get("platform"))
        for t in reversed(self.rh_tasks or []):
            if t.get("cid") == cid and t.get("platform"):
                return normalize_story_platform(t.get("platform"))
        return STORY_PLATFORM_RUNNINGHUB

    def _is_pixverse_client_not_logged_in(self, c: dict) -> bool:
        if not c:
            return False
        cid = str(c.get("client_id") or "")
        iid = str(c.get("instance_id") or "")
        if c.get("logged_in") is True:
            self._pixverse_not_logged_in_cids.discard(cid)
            if iid:
                self._pixverse_not_logged_in_cids.discard(iid)
            return False
        if c.get("logged_in") is False:
            return True
        if (cid and cid in self._pixverse_not_logged_in_cids) or (iid and iid in self._pixverse_not_logged_in_cids):
            return True
        bm_model = self._get_bm_model()
        if bm_model and callable(getattr(bm_model, "is_pixverse_not_logged_in", None)):
            try:
                if bm_model.is_pixverse_not_logged_in(c):
                    return True
            except Exception:
                pass
        return False

    def _is_pixverse_client_used(self, c: dict) -> bool:
        if not c:
            return False
        if c.get("free_quota_available") is False:
            return True
        if c.get("points_known") and int(c.get("remaining_points") or 0) < 30 and c.get("claimable_today") is not True:
            return True
        cid = str(c.get("client_id") or "")
        iid = str(c.get("instance_id") or "")
        if (cid and cid in self._pixverse_used_cids) or (iid and iid in self._pixverse_used_cids):
            return True
        bm_model = self._get_bm_model()
        if bm_model and callable(getattr(bm_model, "is_pixverse_used_today", None)):
            try:
                if bm_model.is_pixverse_used_today(c):
                    return True
            except Exception:
                pass
        return False

    def _is_dola_client_not_logged_in(self, c: dict) -> bool:
        if not c:
            return False
        cid = str(c.get("client_id") or "")
        iid = str(c.get("instance_id") or "")
        if c.get("logged_in") is True:
            self._dola_not_logged_in_cids.discard(cid)
            if iid:
                self._dola_not_logged_in_cids.discard(iid)
            return False
        if c.get("logged_in") is False:
            return True
        if (cid and cid in self._dola_not_logged_in_cids) or (iid and iid in self._dola_not_logged_in_cids):
            return True
        bm_model = self._get_bm_model()
        if bm_model and callable(getattr(bm_model, "get_dola_status", None)):
            try:
                if bm_model.get_dola_status(c)[0] == "not_logged_in":
                    return True
            except Exception:
                pass
        return False

    def _is_dola_client_cooling(self, c: dict) -> bool:
        if not c:
            return False
        if c.get("dola_cooldown") is True or c.get("free_quota_available") is False:
            return True
        cid = str(c.get("client_id") or "")
        iid = str(c.get("instance_id") or "")
        if (cid and cid in self._dola_cooling_cids) or (iid and iid in self._dola_cooling_cids):
            return True
        bm_model = self._get_bm_model()
        if bm_model and callable(getattr(bm_model, "is_dola_available", None)):
            try:
                if not bm_model.is_dola_available(c):
                    return True
            except Exception:
                pass
        return False

    def _is_muse_client_not_logged_in(self, c: dict) -> bool:
        if not c:
            return False
        cid = str(c.get("client_id") or "")
        iid = str(c.get("instance_id") or "")
        if c.get("logged_in") is True:
            self._muse_not_logged_in_cids.discard(cid)
            if iid:
                self._muse_not_logged_in_cids.discard(iid)
            return False
        if c.get("logged_in") is False:
            return True
        if (cid and cid in self._muse_not_logged_in_cids) or (iid and iid in self._muse_not_logged_in_cids):
            return True
        bm_model = self._get_bm_model()
        if bm_model and callable(getattr(bm_model, "get_muse_status", None)):
            try:
                if bm_model.get_muse_status(c)[0] == "not_logged_in":
                    return True
            except Exception:
                pass
        return False

    def _is_muse_client_cooling(self, c: dict) -> bool:
        if not c:
            return False
        if c.get("muse_cooldown") is True or c.get("free_quota_available") is False:
            return True
        cid = str(c.get("client_id") or "")
        iid = str(c.get("instance_id") or "")
        if (cid and cid in self._muse_cooling_cids) or (iid and iid in self._muse_cooling_cids):
            return True
        bm_model = self._get_bm_model()
        if bm_model and callable(getattr(bm_model, "is_muse_available", None)):
            try:
                if not bm_model.is_muse_available(c):
                    return True
            except Exception:
                pass
        return False

    def _mark_client_not_logged_in(self, cid: str, reason: str = ""):
        if not cid:
            return
        info = None
        if self.plugin_server and callable(getattr(self.plugin_server, "get_client", None)):
            info = self.plugin_server.get_client(cid)
        plan_entry = self.rh_plan.get(cid)
        c_plat = self._resolve_client_story_platform(cid, info, plan_entry)
        if c_plat == STORY_PLATFORM_FLOW:
            return
        bm_model = self._get_bm_model()
        target_obj = info or ({"client_id": cid, "instance_id": plan_entry.get("iid")} if plan_entry else cid)

        if c_plat == STORY_PLATFORM_PIXVERSE:
            reason_txt = str(reason or (info.get("login_reason") if isinstance(info, dict) else "") or "PixVerse 页面未登录").strip()
            self._pixverse_not_logged_in_cids.add(cid)
            if isinstance(info, dict):
                if info.get("instance_id"):
                    self._pixverse_not_logged_in_cids.add(str(info["instance_id"]))
                info["logged_in"] = False
                info["login_reason"] = reason_txt
                info["quota_text"] = "🔒 未登录 PixVerse"
            if plan_entry and plan_entry.get("iid"):
                self._pixverse_not_logged_in_cids.add(str(plan_entry["iid"]))
            if bm_model and callable(getattr(bm_model, "record_pixverse_not_logged_in", None)):
                try:
                    bm_model.record_pixverse_not_logged_in(target_obj, reason=reason_txt)
                    bm_tab = (self.mw._get_loaded_tab("browser_manager") if hasattr(self.mw, "_get_loaded_tab") else getattr(self.mw, "browser_manager_tab", None)) if self.mw else None
                    if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                        bm_tab.schedule_refresh()
                except Exception:
                    pass
            return

        if c_plat == STORY_PLATFORM_DOLA:
            reason_txt = str(reason or (info.get("login_reason") if isinstance(info, dict) else "") or "Dola 页面未登录").strip()
            self._dola_not_logged_in_cids.add(cid)
            if isinstance(info, dict):
                if info.get("instance_id"):
                    self._dola_not_logged_in_cids.add(str(info["instance_id"]))
                info["logged_in"] = False
                info["login_reason"] = reason_txt
                info["quota_text"] = "🔒 未登录 Dola"
            if plan_entry and plan_entry.get("iid"):
                self._dola_not_logged_in_cids.add(str(plan_entry["iid"]))
            if bm_model and callable(getattr(bm_model, "record_dola_not_logged_in", None)):
                try:
                    bm_model.record_dola_not_logged_in(target_obj, reason=reason_txt)
                    bm_tab = (self.mw._get_loaded_tab("browser_manager") if hasattr(self.mw, "_get_loaded_tab") else getattr(self.mw, "browser_manager_tab", None)) if self.mw else None
                    if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                        bm_tab.schedule_refresh()
                except Exception:
                    pass
            return

        if c_plat == STORY_PLATFORM_MUSE:
            reason_txt = str(reason or (info.get("login_reason") if isinstance(info, dict) else "") or "Muse 页面未登录").strip()
            self._muse_not_logged_in_cids.add(cid)
            if isinstance(info, dict):
                if info.get("instance_id"):
                    self._muse_not_logged_in_cids.add(str(info["instance_id"]))
                info["logged_in"] = False
                info["login_reason"] = reason_txt
                info["quota_text"] = "🔒 未登录 Muse"
            if plan_entry and plan_entry.get("iid"):
                self._muse_not_logged_in_cids.add(str(plan_entry["iid"]))
            if bm_model and callable(getattr(bm_model, "record_muse_not_logged_in", None)):
                try:
                    bm_model.record_muse_not_logged_in(target_obj, reason=reason_txt)
                    bm_tab = (self.mw._get_loaded_tab("browser_manager") if hasattr(self.mw, "_get_loaded_tab") else getattr(self.mw, "browser_manager_tab", None)) if self.mw else None
                    if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                        bm_tab.schedule_refresh()
                except Exception:
                    pass
            return

        reason_txt = str(reason or (info.get("login_reason") if isinstance(info, dict) else "") or "RunningHub 页面未登录").strip()
        self._rh_not_logged_in_cids.add(cid)
        if isinstance(info, dict):
            if info.get("instance_id"):
                self._rh_not_logged_in_cids.add(str(info["instance_id"]))
            info["logged_in"] = False
            info["free_quota_available"] = None
            info["login_reason"] = reason_txt
            info["quota_text"] = "🔒 未登录 RunningHub"
        if plan_entry and plan_entry.get("iid"):
            self._rh_not_logged_in_cids.add(str(plan_entry["iid"]))
        if bm_model and callable(getattr(bm_model, "record_rh_not_logged_in", None)):
            try:
                bm_model.record_rh_not_logged_in(target_obj, reason=reason_txt)
                bm_tab = (self.mw._get_loaded_tab("browser_manager") if hasattr(self.mw, "_get_loaded_tab") else getattr(self.mw, "browser_manager_tab", None)) if self.mw else None
                if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                    bm_tab.schedule_refresh()
            except Exception:
                pass

    def _rh_is_client_used(self, c: dict) -> bool:
        if not c:
            return False
        if c.get("free_quota_available") is False:
            return True
        cid = str(c.get("client_id") or "")
        iid = str(c.get("instance_id") or "")
        if (cid and cid in self._rh_used_cids) or (iid and iid in self._rh_used_cids):
            return True
        bm_model = self._get_bm_model()
        if bm_model and callable(getattr(bm_model, "is_rh_used_today", None)):
            try:
                if bm_model.is_rh_used_today(c):
                    return True
            except Exception:
                pass
        return False

    def _persist_rh_used_today(self, cid: str):
        if not cid:
            return
        try:
            if hasattr(self, "spin_rh_per_browser") and int(self.spin_rh_per_browser.value()) != 1:
                return
        except Exception:
            pass
        info = None
        if self.plugin_server and callable(getattr(self.plugin_server, "get_client", None)):
            info = self.plugin_server.get_client(cid)
        plan_entry = self.rh_plan.get(cid)
        if info and str(info.get("platform") or "").lower() == "flow":
            return
        if plan_entry and str(plan_entry.get("platform") or "").lower() == "flow":
            return
        bm_model = self._get_bm_model()
        if bm_model and callable(getattr(bm_model, "record_rh_used_today", None)):
            try:
                target_obj = info or ({"client_id": cid, "instance_id": plan_entry.get("iid")} if plan_entry else cid)
                bm_model.record_rh_used_today(target_obj)
                bm_tab = (self.mw._get_loaded_tab("browser_manager") if hasattr(self.mw, "_get_loaded_tab") else getattr(self.mw, "browser_manager_tab", None)) if self.mw else None
                if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                    bm_tab.schedule_refresh()
            except Exception:
                pass

    def _mark_client_quota_used(
        self,
        cid: str,
        *,
        project_name: str = "",
        segment_name: str = "",
        force: bool = False,
        until_ts: float = 0.0,
        reason: str = "",
    ):
        if not cid:
            return
        info = None
        if self.plugin_server and callable(getattr(self.plugin_server, "get_client", None)):
            info = self.plugin_server.get_client(cid)
        plan_entry = self.rh_plan.get(cid)
        c_plat = self._resolve_client_story_platform(cid, info, plan_entry)
        if c_plat == STORY_PLATFORM_FLOW:
            return

        bm_model = self._get_bm_model()
        target_obj = info or ({"client_id": cid, "instance_id": plan_entry.get("iid")} if plan_entry else cid)

        if c_plat == STORY_PLATFORM_PIXVERSE:
            self._pixverse_used_cids.add(cid)
            if info and info.get("instance_id"):
                self._pixverse_used_cids.add(str(info["instance_id"]))
            if plan_entry and plan_entry.get("iid"):
                self._pixverse_used_cids.add(str(plan_entry["iid"]))
            if bm_model and callable(getattr(bm_model, "record_pixverse_used_today", None)):
                try:
                    bm_model.record_pixverse_used_today(target_obj)
                    bm_tab = (self.mw._get_loaded_tab("browser_manager") if hasattr(self.mw, "_get_loaded_tab") else getattr(self.mw, "browser_manager_tab", None)) if self.mw else None
                    if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                        bm_tab.schedule_refresh()
                except Exception:
                    pass
            return

        if c_plat == STORY_PLATFORM_DOLA:
            self._dola_cooling_cids.add(cid)
            if info and info.get("instance_id"):
                self._dola_cooling_cids.add(str(info["instance_id"]))
            if plan_entry and plan_entry.get("iid"):
                self._dola_cooling_cids.add(str(plan_entry["iid"]))
            if bm_model and callable(getattr(bm_model, "record_dola_used", None)):
                try:
                    cd_days = max(1, int(getattr(self.cm, "dola_cooldown_days", 7) or 7)) if self.cm else 7
                    bm_model.record_dola_used(target_obj, cooldown_days=cd_days)
                    bm_tab = (self.mw._get_loaded_tab("browser_manager") if hasattr(self.mw, "_get_loaded_tab") else getattr(self.mw, "browser_manager_tab", None)) if self.mw else None
                    if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                        bm_tab.schedule_refresh()
                except Exception:
                    pass
            return

        if c_plat == STORY_PLATFORM_MUSE:
            self._muse_cooling_cids.add(cid)
            if isinstance(info, dict):
                if info.get("instance_id"):
                    self._muse_cooling_cids.add(str(info["instance_id"]))
                info["muse_cooldown"] = True
                info["free_quota_available"] = False
            if plan_entry and plan_entry.get("iid"):
                self._muse_cooling_cids.add(str(plan_entry["iid"]))
            if bm_model and callable(getattr(bm_model, "mark_muse_cooldown", None)):
                try:
                    cd_hrs = (
                        bm_model.get_default_muse_cooldown_hours()
                        if callable(getattr(bm_model, "get_default_muse_cooldown_hours", None))
                        else (max(1, int(getattr(self.cm, "muse_cooldown_hours", 24) or 24)) if self.cm else 24)
                    )
                    bm_model.mark_muse_cooldown(
                        target_obj,
                        until_ts=float(until_ts or 0.0),
                        hours=cd_hrs,
                        reason=str(reason or "Muse 视频额度已用完"),
                    )
                    bm_tab = (self.mw._get_loaded_tab("browser_manager") if hasattr(self.mw, "_get_loaded_tab") else getattr(self.mw, "browser_manager_tab", None)) if self.mw else None
                    if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                        bm_tab.schedule_refresh()
                except Exception:
                    pass
            return

        if not force:
            try:
                if hasattr(self, "spin_rh_per_browser") and int(self.spin_rh_per_browser.value()) != 1:
                    return
            except Exception:
                pass
        self._rh_used_cids.add(cid)
        if info and info.get("instance_id"):
            self._rh_used_cids.add(str(info["instance_id"]))
        if plan_entry and plan_entry.get("iid"):
            self._rh_used_cids.add(str(plan_entry["iid"]))
        self._persist_rh_used_today(cid)

    def _reconcile_reconnected_rh_clients(self):
        """Re-binds any active/queued task to a reconnected RH or Flow client with the same instance_id & platform."""
        if not self.rh_tasks:
            return
        clients = self._story_all_clients()
        if not clients:
            return
        live_cids = {c.get("client_id") for c in clients if c.get("client_id")}
        by_key = {}
        for c in clients:
            iid = str(c.get("instance_id") or "").strip()
            plat = self._client_story_platform(c)
            if iid and ((plat, iid) not in by_key or not c.get("secondary_tab")):
                by_key[(plat, iid)] = c
        for t in self.rh_tasks:
            if t.get("_reopen_retry_pending"):
                continue
            cur_cid = t.get("cid") or ""
            iid = str(t.get("iid") or "").strip()
            t_plat = normalize_story_platform(t.get("platform"), STORY_PLATFORM_RUNNINGHUB)
            if cur_cid in live_cids:
                if t.pop("_reconnecting", False) and t.get("status") == "生成中":
                    t["result_msg"] = "已重连，云端生成中..."
                continue
            cand = by_key.get((t_plat, iid)) if iid else None
            if cand and cand.get("client_id"):
                old_cid = cur_cid
                new_cid = cand["client_id"]
                t["cid"] = new_cid
                if old_cid in self.rh_plan and new_cid not in self.rh_plan:
                    self.rh_plan[new_cid] = self.rh_plan.pop(old_cid)
                    self.rh_plan[new_cid]["cid"] = new_cid
                if t.pop("_reconnecting", False) or t.get("status") == "生成中":
                    t["result_msg"] = "已重连，云端生成中..."

    def _refresh_rh_clients(self):
        self._rh_refresh_pending = False
        self._rh_refresh_dirty = False
        self._reconcile_reconnected_rh_clients()
        self._sync_rh_run_stop_buttons()
        on = self._is_recognizing()
        self.btn_rh_recognize.setText("⏹ 停止识别" if on else "🔌 识别")
        rh_all = self._rh_clients()
        px_all = self._pixverse_clients()
        dola_all = self._dola_clients()
        muse_all = self._muse_clients()
        flow_all = self._flow_clients()
        clients = muse_all + dola_all + px_all + flow_all + rh_all
        rh_primary = [c for c in rh_all if not c.get("secondary_tab")]
        rh_avail = sum(1 for c in rh_primary if not self._rh_is_client_used(c) and not self._rh_is_client_not_logged_in(c))
        px_primary = [c for c in px_all if not c.get("secondary_tab")]
        px_avail = sum(1 for c in px_primary if not self._is_pixverse_client_used(c) and not self._is_pixverse_client_not_logged_in(c))
        dola_primary = [c for c in dola_all if not c.get("secondary_tab")]
        dola_avail = sum(1 for c in dola_primary if not self._is_dola_client_cooling(c) and not self._is_dola_client_not_logged_in(c))
        muse_primary = [c for c in muse_all if not c.get("secondary_tab")]
        muse_avail = sum(1 for c in muse_primary if not self._is_muse_client_cooling(c) and not self._is_muse_client_not_logged_in(c))
        flow_primary = [c for c in flow_all if not c.get("secondary_tab")]
        flow_pts_sum = sum(int(c.get("remaining_points") or 0) for c in flow_primary if c.get("points_known"))

        colab_sched = self._get_colab_scheduler()
        colab_pool = getattr(colab_sched, "pool", None) if colab_sched is not None else None
        colab_nodes_raw = colab_pool.list_nodes() if colab_pool is not None else []
        colab_nodes = colab_nodes_raw if isinstance(colab_nodes_raw, list) else []
        colab_summary_raw = colab_pool.summary() if colab_pool is not None else {}
        colab_summary = colab_summary_raw if isinstance(colab_summary_raw, dict) else {}
        colab_online = int(colab_summary.get("online", 0) or 0)
        colab_ready = int(colab_summary.get("ready", 0) or 0)
        colab_booting = int(colab_summary.get("booting", 0) or 0)
        visible_colab_nodes = [
            n for n in colab_nodes
            if isinstance(n, dict) and (
                str(n.get("state") or "") in ("ready", "busy", "booting", "deploying")
                or (
                    bool(n.get("enabled", True))
                    and (bool(str(n.get("bridge_url") or "").strip()) or str(n.get("source_type") or "") == "browser_profile")
                )
            )
        ]

        if not on:
            if colab_online > 0 or colab_booting > 0:
                self.lbl_rh_conn.setText(f"🟢 Colab算力:{colab_online}(空闲{colab_ready}) · 浏览器未识别")
            else:
                self.lbl_rh_conn.setText("⚪ 未开启识别")
        else:
            status_parts = []
            if muse_primary:
                status_parts.append(f"Muse:{len(muse_primary)}(可用{muse_avail})")
            if colab_online > 0 or colab_booting > 0 or visible_colab_nodes:
                status_parts.append(f"Colab:{colab_online}(空闲{colab_ready})")
            if dola_primary:
                status_parts.append(f"Dola:{len(dola_primary)}(可用{dola_avail})")
            if px_primary:
                status_parts.append(f"PX:{len(px_primary)}(可用{px_avail})")
            status_parts.append(f"Flow:{len(flow_primary)}(共{flow_pts_sum}分)")
            if rh_primary:
                status_parts.append(f"RH:{len(rh_primary)}(可用{rh_avail})")
            self.lbl_rh_conn.setText("🟢 识别中 | " + " · ".join(status_parts))

        plat_order = {
            STORY_PLATFORM_MUSE: 0,
            STORY_PLATFORM_DOLA: 1,
            STORY_PLATFORM_PIXVERSE: 2,
            STORY_PLATFORM_FLOW: 3,
            STORY_PLATFORM_RUNNINGHUB: 4,
        }
        rows = sorted(
            clients,
            key=lambda c: (
                plat_order.get(self._client_story_platform(c), 9),
                bool(c.get("secondary_tab")),
                (self._is_muse_client_cooling(c) or self._is_muse_client_not_logged_in(c)) if self._client_story_platform(c) == STORY_PLATFORM_MUSE else (
                    (self._rh_is_client_used(c) or self._rh_is_client_not_logged_in(c)) if self._client_story_platform(c) == STORY_PLATFORM_RUNNINGHUB else (
                        (self._is_pixverse_client_used(c) or self._is_pixverse_client_not_logged_in(c)) if self._client_story_platform(c) == STORY_PLATFORM_PIXVERSE else (
                            (self._is_dola_client_cooling(c) or self._is_dola_client_not_logged_in(c)) if self._client_story_platform(c) == STORY_PLATFORM_DOLA else -(int(c.get("remaining_points") or -1) if c.get("points_known") else -2)
                        )
                    )
                ),
                (c.get("instance_name") or "").lower(),
                c.get("instance_id") or c.get("client_id", ""),
            ),
        )
        colab_row_cids = [f"colab_node::{n.get('node_id', '')}" for n in visible_colab_nodes]
        self._rh_row_cids = colab_row_cids + [c.get("client_id") for c in rows]
        bm_model_tbl = self._get_bm_model()
        colab_all_tasks = [
            t for t in self.rh_tasks
            if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_COLAB_H3
        ]
        with bulk_table_update(self.tbl_rh_browsers):
            self.tbl_rh_browsers.setRowCount(len(visible_colab_nodes) + len(rows))
            for r_cb, n in enumerate(visible_colab_nodes):
                nid = str(n.get("node_id") or "")
                nname = str(n.get("name") or nid)
                st_raw = str(n.get("state") or "offline").lower()
                if st_raw == "ready":
                    mark, col = ("☁️[Colab] 🟢空闲", GREEN)
                    bal, bal_col = ("☁️ GPU 就绪", GREEN)
                elif st_raw == "busy":
                    mark, col = ("☁️[Colab] 🔵推理中", BLUE)
                    bal, bal_col = ("⚡ 正在推理", BLUE)
                elif st_raw in ("booting", "deploying"):
                    mark, col = ("☁️[Colab] ⏳部署中", YELLOW)
                    bal, bal_col = ("⏳ 启动部署中", YELLOW)
                else:
                    mark, col = ("☁️[Colab] ⚪离线", None)
                    bal, bal_col = ("⚪ 未连接", None)

                src_lbl = "手动隧道" if str(n.get("source_type") or "") == "manual_tunnel" else "浏览器分身"
                gpu_lbl = str(n.get("gpu_name") or n.get("preferred_gpu") or "GPU")
                vram = n.get("vram_gb")
                acct_lbl = f"{n.get('account_tier', 'Pro')} · {gpu_lbl}" + (f" ({vram}GB)" if vram else "")

                node_assigned = [
                    t for t in colab_all_tasks
                    if t.get("assigned_node_id") == nid or t.get("cid") == f"colab:{nname}"
                ]
                if node_assigned:
                    cb_done = sum(1 for t in node_assigned if t.get("status") == "完成")
                    cb_fail = sum(1 for t in node_assigned if t.get("status") in ("失败",) + STORY_SKIPPED_STATUSES)
                    cb_cnt_txt = str(len(node_assigned))
                    cb_prog = f"✅{cb_done} ❌{cb_fail} / {len(node_assigned)}"
                elif st_raw in ("ready", "busy") and colab_all_tasks:
                    cb_done = sum(1 for t in colab_all_tasks if t.get("status") == "完成")
                    cb_fail = sum(1 for t in colab_all_tasks if t.get("status") in ("失败",) + STORY_SKIPPED_STATUSES)
                    cb_cnt_txt = f"池:{len(colab_all_tasks)}"
                    cb_prog = f"✅{cb_done} ❌{cb_fail} / {len(colab_all_tasks)}"
                else:
                    cb_cnt_txt = "0"
                    cb_prog = "-"

                self._put_cell(self.tbl_rh_browsers, r_cb, 0, mark, color=col)
                self._put_cell(self.tbl_rh_browsers, r_cb, 1, nname)
                self._put_cell(self.tbl_rh_browsers, r_cb, 2, src_lbl)
                self._put_cell(self.tbl_rh_browsers, r_cb, 3, acct_lbl)
                self._put_cell(self.tbl_rh_browsers, r_cb, 4, bal, color=bal_col, center=True)
                self._put_cell(self.tbl_rh_browsers, r_cb, 5, cb_cnt_txt, center=True)
                self._put_cell(self.tbl_rh_browsers, r_cb, 6, cb_prog, center=True)

            row_offset = len(visible_colab_nodes)
            for idx_c, c in enumerate(rows):
                r = row_offset + idx_c
                cid = c.get("client_id", "")
                sec = bool(c.get("secondary_tab"))
                c_plat = self._client_story_platform(c)
                if c_plat == STORY_PLATFORM_MUSE:
                    not_logged = self._is_muse_client_not_logged_in(c)
                    cooling = self._is_muse_client_cooling(c)
                    if sec:
                        mark, col = ("🎨[Muse] 🟡副页", YELLOW)
                    elif not_logged:
                        mark, col = ("🎨[Muse] 🔒未登录", RED)
                    elif cooling:
                        mark, col = ("🎨[Muse] ❄️冷却中", RED)
                    else:
                        mark, col = ("🎨[Muse] 🟢可用", GREEN)
                    if not_logged:
                        bal, bal_col = ("🔒 未登录 Muse", RED)
                    elif cooling:
                        m_label = ""
                        if bm_model_tbl and callable(getattr(bm_model_tbl, "get_muse_status", None)):
                            _m_st, _m_rem, _ = bm_model_tbl.get_muse_status(c)
                            if _m_st == "cooldown" and _m_rem > 0:
                                m_label = f"❄️ {bm_model_tbl.format_muse_cooldown_short(_m_rem)}"
                        bal = m_label or c.get("quota_text") or "❄️ 冷却中"
                        bal_col = RED
                    else:
                        bal = c.get("quota_text") or "🎨 Muse 可用 (连续直存)"
                        bal_col = GREEN
                elif c_plat == STORY_PLATFORM_DOLA:
                    not_logged = self._is_dola_client_not_logged_in(c)
                    cooling = self._is_dola_client_cooling(c)
                    if sec:
                        mark, col = ("🌱[Dola] 🟡副页", YELLOW)
                    elif not_logged:
                        mark, col = ("🌱[Dola] 🔒未登录", RED)
                    elif cooling:
                        mark, col = ("🌱[Dola] ❄️冷却中", RED)
                    else:
                        mark, col = ("🌱[Dola] 🟢可用", GREEN)
                    if not_logged:
                        bal, bal_col = ("🔒 未登录 Dola", RED)
                    elif cooling:
                        d_label = ""
                        if bm_model_tbl and callable(getattr(bm_model_tbl, "get_dola_status", None)):
                            _d_st, _d_rem, _ = bm_model_tbl.get_dola_status(c)
                            if _d_st == "cooldown" and _d_rem > 0:
                                d_label = f"❄️ {bm_model_tbl.format_dola_cooldown_short(_d_rem)}"
                        bal = d_label or c.get("quota_text") or "❄️ 7天冷却中"
                        bal_col = RED
                    else:
                        bal = c.get("quota_text") or "🌱 Seedance 2.0 可用 (4~10s)"
                        bal_col = GREEN
                elif c_plat == STORY_PLATFORM_PIXVERSE:
                    not_logged = self._is_pixverse_client_not_logged_in(c)
                    used = self._is_pixverse_client_used(c)
                    if sec:
                        mark, col = ("🎞️[PX] 🟡副页", YELLOW)
                    elif not_logged:
                        mark, col = ("🎞️[PX] 🔒未登录", RED)
                    elif used:
                        mark, col = ("🎞️[PX] ⛔今日已用", RED)
                    else:
                        mark, col = ("🎞️[PX] 🟢可用", GREEN)
                    if not_logged:
                        bal, bal_col = ("🔒 未登录 PixVerse", RED)
                    elif used:
                        bal, bal_col = (c.get("quota_text") or "⛔ 今日已用(30分)", RED)
                    elif c.get("claimable_today"):
                        bal, bal_col = ("🎁 可签到领30分(4s)", GREEN)
                    else:
                        bal = c.get("quota_text") or "🎞️ 30积分可用 (540P·4s)"
                        bal_col = GREEN
                elif c_plat == STORY_PLATFORM_FLOW:
                    known = bool(c.get("points_known"))
                    pts = int(c.get("remaining_points") or 0)
                    if sec:
                        mark, col = ("🌊[Flow] 🟡副页", YELLOW)
                    elif not known:
                        mark, col = ("🌊[Flow] ⏳待刷积分", None)
                    elif pts >= 15:
                        mark, col = ("🌊[Flow] 🟢可分配", GREEN)
                    elif pts >= 7:
                        mark, col = ("🌊[Flow] 🟡低积分", YELLOW)
                    else:
                        mark, col = ("🌊[Flow] ⛔积分不足", RED)
                    if not known:
                        bal, bal_col = ("⏳ 待刷新积分", None)
                    else:
                        bal = f"⚡ {pts} 积分"
                        bal_col = GREEN if pts >= 15 else (YELLOW if pts >= 7 else RED)
                else:
                    not_logged = self._rh_is_client_not_logged_in(c)
                    used = self._rh_is_client_used(c)
                    if sec:
                        mark, col = ("⚡[RH] 🟡副标签页", YELLOW)
                    elif not_logged:
                        mark, col = ("⚡[RH] 🔒未登录", RED)
                    elif used:
                        mark, col = ("⚡[RH] ⛔已用完", RED)
                    else:
                        mark, col = ("⚡[RH] 🟢在线", GREEN)
                    if not_logged:
                        bal = "🔒 未登录(已跳过)"
                        bal_col = RED
                    elif used:
                        bal = c.get("quota_text") if c.get("free_quota_available") is False else "⛔ 今日已用完"
                        bal_col = RED
                    elif c.get("free_quota_available") is True:
                        bal = c.get("quota_text") or "🎁 免费可用 (1次)"
                        bal_col = GREEN
                    else:
                        bal = c.get("quota_text") or c.get("balance_text") or "⏳ 待检测"
                        bal_col = None

                iid = c.get("instance_id") or cid
                alias = c.get("instance_name") or ""
                id_txt = f"{iid}（{alias}）" if alias else iid
                prof = c.get("profile") or "-"
                email = c.get("email") or "-"

                assigned = [t for t in self.rh_tasks if t.get("cid") == cid]
                done = sum(1 for t in assigned if t.get("status") == "完成")
                fail = sum(1 for t in assigned if t.get("status") in ("失败",) + STORY_SKIPPED_STATUSES)
                prog = f"✅{done} ❌{fail} / {len(assigned)}" if assigned else "-"

                self._put_cell(self.tbl_rh_browsers, r, 0, mark, color=col)
                self._put_cell(self.tbl_rh_browsers, r, 1, id_txt)
                self._put_cell(self.tbl_rh_browsers, r, 2, prof)
                self._put_cell(self.tbl_rh_browsers, r, 3, email)
                self._put_cell(self.tbl_rh_browsers, r, 4, bal, color=bal_col, center=True)
                self._put_cell(self.tbl_rh_browsers, r, 5, str(len(assigned)), center=True)
                self._put_cell(self.tbl_rh_browsers, r, 6, prog, center=True)

        self._refresh_rh_tasks_table()

    def _refresh_rh_tasks_table(self):
        colab_cnt = sum(1 for t in self.rh_tasks if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_COLAB_H3)
        muse_cnt = sum(1 for t in self.rh_tasks if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_MUSE)
        dola_cnt = sum(1 for t in self.rh_tasks if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_DOLA)
        px_cnt = sum(1 for t in self.rh_tasks if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_PIXVERSE)
        rh_cnt = sum(1 for t in self.rh_tasks if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_RUNNINGHUB)
        fl_cnt = sum(1 for t in self.rh_tasks if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_FLOW)
        q_cnt = sum(1 for t in self.rh_tasks if t.get("status") in STORY_SKIPPED_STATUSES)
        reopen_cnt = sum(1 for t in self.rh_tasks if t.get("status") in ("关窗重开重试...", "等待关窗重开..."))
        rep_cnt = sum(1 for t in self.rh_tasks if t.get("status") == "换号重试...")
        plat_parts = []
        if muse_cnt:
            plat_parts.append(f"🎨Muse {muse_cnt}")
        if colab_cnt:
            plat_parts.append(f"☁️Colab {colab_cnt}")
        if dola_cnt:
            plat_parts.append(f"🌱Dola {dola_cnt}")
        if px_cnt:
            plat_parts.append(f"🎞️PX {px_cnt}")
        if rh_cnt or not plat_parts:
            plat_parts.append(f"⚡RH {rh_cnt}")
        plat_parts.append(f"🌊Flow {fl_cnt}")
        extra_parts = []
        if reopen_cnt > 0:
            extra_parts.append(f"🔄重开重试 {reopen_cnt}")
        if rep_cnt > 0:
            extra_parts.append(f"🔄补位 {rep_cnt}")
        if q_cnt > 0:
            extra_parts.append(f"⏭️已跳过 {q_cnt}")
        extra_str = (" · " + " · ".join(extra_parts)) if extra_parts else ""
        self.lbl_rh_summary.setText(f"共 {len(self.rh_tasks)} 个托管分镜（{' · '.join(plat_parts)}{extra_str}）")
        with bulk_table_update(self.tbl_rh_tasks):
            self.tbl_rh_tasks.setRowCount(len(self.rh_tasks))
            for r, t in enumerate(self.rh_tasks):
                st = t.get("status", "待发送")
                col = {
                    "完成": GREEN,
                    "上传提交中": YELLOW,
                    "上传参考图中": YELLOW,
                    "跳过(未登录)": YELLOW,
                    "换号重试...": YELLOW,
                    "关窗重开重试...": YELLOW,
                    "等待关窗重开...": YELLOW,
                    "生成中": BLUE,
                    "已发送": BLUE,
                    "下载中": BLUE,
                    "失败": RED,
                    "连接断开": RED,
                    "已跳过(重试失败)": RED,
                    "已跳过(重开超时)": RED,
                    "熔断(连败3次)": RED,
                    "提示词受限": RED,
                }.get(st)
                t_plat = normalize_story_platform(t.get("platform"))
                dur_v = t.get("duration", 10)
                if t_plat == STORY_PLATFORM_FLOW:
                    f_mode_tag = "首尾帧" if normalize_flow_story_mode(t.get("mode"), DEFAULT_FLOW_STORY_MODE) == "VIDEO_FRAMES" else "素材"
                    pts_v = t.get("points_cost", flow_points_for_duration(dur_v, self.cm, model=t.get("model") or self._active_flow_model(), resolution=t.get("resolution")))
                    dur_txt = f"{dur_v}s · 🌊Flow{f_mode_tag}({pts_v}分)"
                elif t_plat == STORY_PLATFORM_COLAB_H3:
                    dur_txt = f"{dur_v}s · ☁️Colab({colab_mode_short_label(t.get('colab_mode') or t.get('mode'))})"
                elif t_plat == STORY_PLATFORM_MUSE:
                    dur_txt = f"{dur_v}s · 🎨Muse"
                elif t_plat == STORY_PLATFORM_DOLA:
                    dur_txt = f"{dur_v}s · 🌱Dola"
                elif t_plat == STORY_PLATFORM_PIXVERSE:
                    dur_txt = f"{dur_v}s · 🎞️PX"
                else:
                    dur_txt = f"{dur_v}s · ⚡RH正片"
                self._put_cell(self.tbl_rh_tasks, r, 0, t.get("project_name", ""))
                self._put_cell(
                    self.tbl_rh_tasks,
                    r,
                    1,
                    t.get("video_filename") or t.get("clean_stem") or t.get("segment_name", ""),
                    tip=t.get("segment_name", ""),
                )
                self._put_cell(self.tbl_rh_tasks, r, 2, dur_txt, center=True)
                self._put_cell(self.tbl_rh_tasks, r, 3, f"{len(t.get('images') or [])} 张", center=True)
                self._put_cell(self.tbl_rh_tasks, r, 4, t.get("browser_label") or t.get("cid") or "未分配")
                self._put_cell(self.tbl_rh_tasks, r, 5, st, color=col, center=True)
                self._put_cell(self.tbl_rh_tasks, r, 6, t.get("result_msg") or t.get("target_video_path") or "")

    def _resolve_rh_client_cid(self, cid: str, iid: str = "") -> str:
        clients = self._story_all_clients()
        if cid:
            for c in clients:
                if c.get("client_id") == cid:
                    return cid
        if iid:
            cands = [c for c in clients if c.get("instance_id") == iid]
            if cands:
                cands.sort(key=lambda c: bool(c.get("secondary_tab")))
                return str(cands[0].get("client_id") or "")
        return ""

    def _locate_rh_client(self, cid: str, iid: str = "", *, silent_missing: bool = False) -> bool:
        if not self.plugin_server:
            return False
        live_cid = self._resolve_rh_client_cid(cid, iid) or (cid if self.plugin_server.get_client(cid) else "")
        if not live_cid:
            if not silent_missing:
                QMessageBox.information(self, "提示", "该浏览器当前未连接（可能已关闭或已离开 RunningHub 页面）。")
            return False
        ok, msg = self.plugin_server.locate_client(live_cid)
        self._log_rh(f"📍 跳转定位浏览器：{msg}")
        return bool(ok)

    def _on_rh_browser_double_clicked(self, row: int, _col: int):
        cids = getattr(self, "_rh_row_cids", [])
        if not (0 <= row < len(cids)):
            return
        cid = str(cids[row] or "")
        if cid == "colab_pool" or cid.startswith("colab_node::") or cid.startswith("colab:"):
            self._open_colab_compute_tab()
            return
        info = self.plugin_server.get_client(cid) if self.plugin_server else None
        iid = (info or {}).get("instance_id") or ""
        self._locate_rh_client(cid, iid)

    def _on_rh_task_double_clicked(self, row: int, _col: int):
        if not (0 <= row < len(self.rh_tasks)):
            return
        t = self.rh_tasks[row]
        cid = str(t.get("cid") or "")
        if cid == "colab_pool" or cid.startswith("colab:") or normalize_story_platform(t.get("platform")) == STORY_PLATFORM_COLAB_H3:
            self._open_colab_compute_tab()
            return
        iid = t.get("iid") or (self.rh_plan.get(cid) or {}).get("iid", "")
        if not cid and not iid:
            return
        self._locate_rh_client(cid, iid)

    def on_rh_locate_selected(self):
        row = self.tbl_rh_browsers.currentRow()
        cids = getattr(self, "_rh_row_cids", [])
        if not (0 <= row < len(cids)):
            QMessageBox.information(self, "提示", "请先在上方 RunningHub 浏览器列表选中一行（或直接双击列表/任务行）。")
            return
        cid = str(cids[row] or "")
        if cid == "colab_pool" or cid.startswith("colab_node::") or cid.startswith("colab:"):
            self._open_colab_compute_tab()
            return
        info = self.plugin_server.get_client(cid) if self.plugin_server else None
        self._locate_rh_client(cid, (info or {}).get("instance_id") or "")

    def on_rh_single_cruise(self):
        self.start_rh_cruise(loop=False, wait_first=False, manual=True)

    def _has_active_muse_workload(self) -> bool:
        if STORY_PLATFORM_MUSE in (getattr(self, "_story_wave_active_platforms", None) or set()):
            return True
        if self._is_story_rolling_platform(STORY_PLATFORM_MUSE):
            return True
        if any((v or {}).get("platform") == STORY_PLATFORM_MUSE for v in (getattr(self, "_story_rolling_probes", None) or {}).values()):
            return True
        if getattr(self, "_muse_pending_continue", None):
            return True
        active_sts = ("待发送", "已发送", "上传提交中", "上传参考图中", "生成中", "下载中")
        return any(
            normalize_story_platform(t.get("platform")) == STORY_PLATFORM_MUSE
            and t.get("status") in active_sts
            for t in (self.rh_tasks or [])
        )

    def _effective_rh_cruise_wait_sec(self, *, first_round: bool = False) -> float:
        interval_min = float(self.spin_rh_cruise_interval.value()) if hasattr(self, "spin_rh_cruise_interval") else 5.0
        base = max(5.0, interval_min * 60.0)
        if self._has_active_muse_workload():
            return min(base, 20.0 if first_round else 30.0)
        return base

    def _should_cruise_defer_for_submit(self) -> bool:
        if self._story_flow_active_upload_cid:
            return True
        muse_prefix = f"{STORY_PLATFORM_MUSE}:"
        if any(bool(bid) and not str(k).startswith(muse_prefix) for k, bid in (self._story_submitting_batches or {}).items()):
            return True
        baton_cid = str(getattr(self, "_muse_focus_baton_cid", "") or "")
        if baton_cid:
            now_m = time.monotonic()
            if now_m < float(getattr(self, "_muse_focus_baton_until", 0.0) or 0.0):
                for t in (self.rh_tasks or []):
                    if (
                        t.get("cid") == baton_cid
                        and normalize_story_platform(t.get("platform")) == STORY_PLATFORM_MUSE
                        and t.get("status") in ("已发送", "上传提交中")
                        and (now_m - float(t.get("_muse_last_progress_at") or now_m)) <= 15.0
                    ):
                        return True
        return False

    def _release_muse_focus_baton(self, cid: str = "", *, trigger_next: bool = False):
        cur = str(getattr(self, "_muse_focus_baton_cid", "") or "")
        if not cur:
            return
        if not cid or cur == str(cid):
            self._muse_focus_baton_cid = ""
            self._muse_focus_baton_until = 0.0
            if trigger_next and self.rh_running and any(
                normalize_story_platform(t.get("platform")) == STORY_PLATFORM_MUSE and t.get("status") == "待发送"
                for t in (self.rh_tasks or [])
            ):
                QTimer.singleShot(300, self._dispatch_next_rh_task)

    def _get_rh_cruise_targets(self, prioritize_generating: bool = False, allow_fallback_all: bool = False) -> list[str]:
        primary = [c for c in self._story_all_clients() if not c.get("secondary_tab")]
        if not primary:
            return []
        online_cids = {c["client_id"] for c in primary}
        if prioritize_generating and (self.rh_tasks or self._has_active_muse_workload()):
            gen_cids = []
            seen = set()
            for t in (self.rh_tasks or []):
                cid = self._resolve_rh_client_cid(t.get("cid") or "", t.get("iid") or "")
                if (
                    cid
                    and cid in online_cids
                    and cid not in seen
                    and t.get("status") in ("生成中", "已发送", "上传提交中", "上传参考图中", "下载中")
                ):
                    seen.add(cid)
                    gen_cids.append(cid)
            # 追加处于探测阶段或等待派发/切新旁聊中的在线 Muse 窗口，确保后台未激活页能被及时唤醒
            for p_cid, p_ctx in list((getattr(self, "_story_rolling_probes", None) or {}).items()):
                if (p_ctx or {}).get("platform") == STORY_PLATFORM_MUSE and p_cid in online_cids and p_cid not in seen:
                    seen.add(p_cid)
                    gen_cids.append(p_cid)
            for t in (self.rh_tasks or []):
                if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_MUSE and t.get("status") == "待发送":
                    cid = self._resolve_rh_client_cid(t.get("cid") or "", t.get("iid") or "")
                    if cid and cid in online_cids and cid not in seen:
                        seen.add(cid)
                        gen_cids.append(cid)
            if gen_cids:
                return gen_cids
            pending_cids = []
            for t in (self.rh_tasks or []):
                cid = self._resolve_rh_client_cid(t.get("cid") or "", t.get("iid") or "")
                if cid and cid in online_cids and cid not in seen and t.get("status") == "待发送":
                    seen.add(cid)
                    pending_cids.append(cid)
            if pending_cids:
                return pending_cids
            if self._has_active_muse_workload():
                muse_online = [
                    c["client_id"] for c in primary
                    if str(c.get("platform") or "").lower() == "muse" and c.get("client_id") in online_cids
                ]
                if muse_online:
                    return muse_online
            if not allow_fallback_all:
                return []
        return [c["client_id"] for c in primary]

    def _update_rh_cruise_buttons(self):
        active = bool(self._rh_cruise_active)
        if hasattr(self, "btn_rh_cruise_once"):
            self.btn_rh_cruise_once.setEnabled(not active)
        if hasattr(self, "btn_rh_cruise_loop"):
            self.btn_rh_cruise_loop.setEnabled(not active)
            self.btn_rh_cruise_loop.setText("🔁 巡航中..." if (active and self._rh_cruise_loop) else "🔁 巡航")
        if hasattr(self, "btn_rh_cruise_stop"):
            self.btn_rh_cruise_stop.setEnabled(active)

    def start_rh_cruise(self, loop: bool = False, wait_first: bool = False, *, manual: bool = False):
        if not self.plugin_server:
            return
        self._rh_cruise_timer.stop()
        self._rh_cruise_wait_timer.stop()
        allow_fallback = bool(manual)
        targets = self._get_rh_cruise_targets(
            prioritize_generating=bool(loop and self.rh_running),
            allow_fallback_all=allow_fallback,
        )
        if not targets and not wait_first:
            if not self.rh_running and not manual:
                QMessageBox.information(self, "提示", "当前没有已连接的 RunningHub / Flow 浏览器。")
                self._log_rh("ℹ️ 当前暂无可巡航的 RunningHub / Flow 浏览器")
                return
            if manual and not [c for c in self._story_all_clients() if not c.get("secondary_tab")]:
                QMessageBox.information(self, "提示", "当前没有已连接的 RunningHub / Flow 浏览器，请先开启识别并打开对应平台页面。")
                self._log_rh("ℹ️ 当前暂无可巡航的 RunningHub / Flow 浏览器")
                return

        self._rh_cruise_active = True
        self._rh_cruise_loop = bool(loop)
        self._rh_cruise_manual = bool(manual)
        self._rh_cruise_round_num = 0
        self._update_rh_cruise_buttons()

        if wait_first:
            wait_sec = self._effective_rh_cruise_wait_sec(first_round=True)
            self._rh_cruise_round_finished_at = time.time()
            self._rh_cruise_next_deadline = self._rh_cruise_round_finished_at + wait_sec
            self._rh_cruise_wait_remaining = max(1, int(round(wait_sec)))
            mm, ss = divmod(self._rh_cruise_wait_remaining, 60)
            self.lbl_rh_cruise_status.setText(f"⏳ 自动巡航已开启（{mm:02d}:{ss:02d} 后第1轮）")
            self._rh_cruise_wait_timer.start()
            mode_note = "（Muse 自适应加速）" if self._has_active_muse_workload() else ""
            self._log_rh(f"🔁 已开启托管持续循环巡航{mode_note}：每隔 {wait_sec:.0f}s 轮流唤醒生成中页面（单窗停留 {self.spin_rh_cruise_dwell.value():.1f}s）")
            return

        self._begin_rh_cruise_round()

    def _begin_rh_cruise_round(self):
        if not self._rh_cruise_active:
            return
        prioritize = bool(self._rh_cruise_loop and (self.rh_running or self._has_active_story_rolling_platforms()))
        targets = self._get_rh_cruise_targets(
            prioritize_generating=prioritize,
            allow_fallback_all=bool(self._rh_cruise_manual),
        )
        if not targets:
            if self._rh_cruise_loop and not self._rh_cruise_manual and (self.rh_running or self.rh_wave_active):
                if (
                    not any(self._is_task_still_in_flight(t) for t in self.rh_tasks)
                    and not self._has_active_story_reopen_retries()
                    and not self._has_active_story_rolling_platforms()
                    and not self._has_active_wave_replacements()
                ):
                    self.stop_rh_cruise("🏁 所有托管分镜已结束，自动巡航停止")
                    return
            if self._rh_cruise_loop:
                self._enter_rh_cruise_wait("⏳ 本轮暂无可激活窗口")
            else:
                self.stop_rh_cruise("✅ RunningHub 单次巡航结束")
            return

        self._rh_cruise_round_num += 1
        self._rh_cruise_queue = list(targets)
        self._rh_cruise_total_in_round = len(targets)
        mode_tag = "持续循环巡航" if self._rh_cruise_loop else "单次巡航"
        self._log_rh(f"🧭 RunningHub {mode_tag} 第 {self._rh_cruise_round_num} 轮：共 {len(targets)} 个窗口")
        self._rh_cruise_step()

    def _enter_rh_cruise_wait(self, prefix: str = "⏳ 等待下轮巡航"):
        self._rh_cruise_timer.stop()
        wait_sec = self._effective_rh_cruise_wait_sec(first_round=False)
        self._rh_cruise_round_finished_at = time.time()
        self._rh_cruise_next_deadline = self._rh_cruise_round_finished_at + wait_sec
        self._rh_cruise_wait_remaining = max(1, int(round(wait_sec)))
        mm, ss = divmod(self._rh_cruise_wait_remaining, 60)
        self.lbl_rh_cruise_status.setText(f"{prefix}（{mm:02d}:{ss:02d} 后第 {self._rh_cruise_round_num + 1} 轮）")
        if not self._rh_cruise_wait_timer.isActive():
            self._rh_cruise_wait_timer.start()

    def _rh_cruise_wait_tick(self):
        if not self._rh_cruise_active or not self._rh_cruise_loop:
            self._rh_cruise_wait_timer.stop()
            return
        if (
            not self._rh_cruise_manual
            and (self.rh_running or self.rh_wave_active)
            and not any(self._is_task_still_in_flight(t) for t in self.rh_tasks)
            and not self._has_active_story_reopen_retries()
            and not self._has_active_story_rolling_platforms()
            and not self._has_active_wave_replacements()
        ):
            self.stop_rh_cruise("🏁 所有托管分镜已结束，自动巡航停止")
            return
        if self._rh_cruise_next_deadline <= 0:
            wait_sec = self._effective_rh_cruise_wait_sec(first_round=False)
            self._rh_cruise_next_deadline = time.time() + wait_sec
        rem = max(0, int(round(self._rh_cruise_next_deadline - time.time())))
        self._rh_cruise_wait_remaining = rem
        mm, ss = divmod(rem, 60)
        self.lbl_rh_cruise_status.setText(f"🔁 等待第 {self._rh_cruise_round_num + 1} 轮巡航（{mm:02d}:{ss:02d}）")
        if rem <= 0:
            self._rh_cruise_wait_timer.stop()
            self._begin_rh_cruise_round()

    def stop_rh_cruise(self, log_reason: str = ""):
        was_active = self._rh_cruise_active
        self._rh_cruise_timer.stop()
        self._rh_cruise_wait_timer.stop()
        self._rh_cruise_active = False
        self._rh_cruise_loop = False
        self._rh_cruise_manual = False
        self._rh_cruise_queue = []
        self._rh_cruise_next_deadline = 0.0
        self._rh_cruise_round_finished_at = 0.0
        self._update_rh_cruise_buttons()
        if hasattr(self, "lbl_rh_cruise_status"):
            self.lbl_rh_cruise_status.setText("巡航待机")
        if log_reason and was_active:
            self._log_rh(log_reason)

    def _rh_cruise_step(self):
        if not self._rh_cruise_active or not self.plugin_server:
            return
        # 严格避让正在执行“参考图上传 + 发送激活”的串行提交窗口（Muse 仅在活跃聚焦棒有效期内短暂避让，绝不死锁）
        if self._should_cruise_defer_for_submit():
            self.lbl_rh_cruise_status.setText("⏸ 检测到正在串行上传发送，巡航避让 3 秒...")
            self._rh_cruise_timer.start(3000)
            return
        if not self._rh_cruise_queue:
            if self._rh_cruise_loop:
                self._enter_rh_cruise_wait(f"✅ 第 {self._rh_cruise_round_num} 轮完成")
            else:
                self.stop_rh_cruise("✅ RunningHub 单次巡航结束")
            return
        cid = self._rh_cruise_queue.pop(0)
        total = max(1, int(self._rh_cruise_total_in_round or (len(self._rh_cruise_queue) + 1)))
        done = total - len(self._rh_cruise_queue)
        cids = getattr(self, "_rh_row_cids", [])
        if cid in cids:
            self.tbl_rh_browsers.selectRow(cids.index(cid))
        self.lbl_rh_cruise_status.setText(f"🔁 第 {self._rh_cruise_round_num} 轮巡航激活：{done}/{total}")
        self.plugin_server.cruise_activate_client(cid)
        dwell_sec = float(self.spin_rh_cruise_dwell.value()) if hasattr(self, "spin_rh_cruise_dwell") else 1.5
        c_info = self.plugin_server.get_client(cid) if hasattr(self.plugin_server, "get_client") else None
        if isinstance(c_info, dict) and str(c_info.get("platform") or "").lower() == "muse":
            dwell_sec = max(dwell_sec, 2.5)
        dwell_ms = max(500, int(round(dwell_sec * 1000)))
        self._rh_cruise_timer.start(dwell_ms)

    def on_rh_close_used_browsers(self):
        if not self.plugin_server:
            return
        used = [c for c in self._rh_clients() if not c.get("secondary_tab") and self._rh_is_client_used(c)]
        if not used:
            QMessageBox.information(self, "提示", "当前没有标记为「⛔ 今日已用完」的 RunningHub 浏览器。")
            return
        names = [f"• {c.get('instance_id') or c.get('client_id')}  {c.get('email') or c.get('profile') or ''}" for c in used[:10]]
        extra = f"\n…等共 {len(used)} 个浏览器" if len(used) > 10 else ""
        reply = QMessageBox.question(
            self, "一键关闭已用完浏览器",
            f"确定要关闭以下 {len(used)} 个今日免费额度已用完的 RunningHub 浏览器吗？\n\n" + "\n".join(names) + extra,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        import uuid
        from services.browser_launcher import is_profile_safe_to_close
        bm_model = self._get_bm_model()
        sent_cnt = 0
        protected_cnt = 0
        for c in used:
            cid = c.get("client_id")
            prof = bm_model.match_client_to_profile(c) if bm_model else {"email": c.get("email") or "", "instance_id": c.get("instance_id") or ""}
            safe, busy_reason = is_profile_safe_to_close(
                prof,
                owner_id=self._manual_lease_owner_id,
                own_platform="runninghub",
                plugin_server=self.plugin_server,
                model=bm_model,
            )
            if not safe:
                protected_cnt += 1
                self._log_rh(f"🛡️ 保护浏览器 [{c.get('instance_id') or cid}]：正被「{busy_reason}」使用，已跳过关窗")
                continue
            token = "FLOWCLOSE-" + uuid.uuid4().hex[:10]
            self.plugin_server.close_client_browser(cid, token)
            sent_cnt += 1
            self._rh_pending_closes[token] = {
                "client_id": cid,
                "email": (c.get("email") or "").strip().lower(),
                "label": c.get("instance_id") or cid,
                "start": time.time(),
                "hwnds": None,
                "closed_at": None,
            }
        if sent_cnt > 0 and not self._rh_close_timer.isActive():
            self._rh_close_timer.start()
        prot_tail = f"（已保护跳过 {protected_cnt} 个正被其他任务占用的分身）" if protected_cnt > 0 else ""
        self._log_rh(f"🗑️ 已发送关闭指令给 {sent_cnt}/{len(used)} 个已用完 RunningHub 浏览器{prot_tail}")

    def _poll_rh_closes(self):
        from services import browser_closer as bc
        now = time.time()
        online_ids = {c.get("client_id") for c in self._rh_clients()}
        for token, p in list(self._rh_pending_closes.items()):
            try:
                if p["client_id"] not in online_ids:
                    self._log_rh(f"✅ RunningHub 浏览器已关闭：{p['label']}")
                    del self._rh_pending_closes[token]
                    continue
                if p["hwnds"] is None:
                    hwnds = []
                    if p["email"]:
                        hwnds, _, _ = bc.find_windows_for_email(p["email"])
                    if not hwnds:
                        hwnds = bc.find_windows_by_title_token(token)
                    if hwnds:
                        for h in hwnds:
                            bc.close_window(h)
                        p["hwnds"] = hwnds
                        p["closed_at"] = now
                    elif now - p["start"] > 6:
                        del self._rh_pending_closes[token]
                elif now - (p["closed_at"] or now) > 6:
                    del self._rh_pending_closes[token]
            except Exception:
                self._rh_pending_closes.pop(token, None)
        if not self._rh_pending_closes:
            self._rh_close_timer.stop()

    def on_rh_allocate_by_engine(self, platform: str, *, silent: bool = False) -> int:
        """快捷分离分配：仅分配正片 (RunningHub H3) 或仅分配结尾口播 (Google Flow · 首尾帧)。"""
        norm_plat = normalize_story_platform(platform)
        has_checked = bool(self._checked_projects())
        return self.on_rh_allocate(
            all_checked=has_checked,
            silent=silent,
            platform_filter=norm_plat,
        )

    def on_rh_allocate(
        self,
        all_checked: bool,
        *,
        silent: bool = False,
        restrict_cids: set | None = None,
        platform_filter: str = "",
        merge_platform: bool = False,
    ) -> int:
        if self.rh_running and not merge_platform:
            if not silent:
                QMessageBox.warning(self, "提示", "任务正在执行中，请先停止再重新分配。")
            return 0
        if self.get_story_root_dir():
            self.reload_story_projects(from_watcher=False)
        targets = self._checked_projects() if all_checked else ([self.current_project] if self.current_project else [])
        if not targets:
            if not silent:
                QMessageBox.information(self, "提示", "请先选择或勾选至少一个故事项目。")
            return 0

        if not self.rh_wave_active:
            self._reset_story_task_fail_tracking()

        payload = build_runninghub_tasks_payload(
            targets,
            only_incomplete=True,
            defaults=self._current_rh_defaults(),
            platform_filter=platform_filter,
        )
        raw_tasks = payload.get("tasks") or []
        if self.rh_wave_active and self._story_quarantined_task_ids:
            raw_tasks = [
                t for t in raw_tasks
                if self._story_task_key(t) not in self._story_quarantined_task_ids
            ]
        if merge_platform and self.rh_tasks:
            in_flight_ids = {
                self._story_task_key(t) for t in self.rh_tasks
                if self._is_task_still_in_flight(t)
            }
            if in_flight_ids:
                raw_tasks = [t for t in raw_tasks if self._story_task_key(t) not in in_flight_ids]
        if not raw_tasks:
            if not silent:
                QMessageBox.information(self, "提示", "所选项目没有未完成的分镜任务。")
            return 0

        # 选项 A：拦截图片数量超出所选平台/时长限制的分镜（例如 Flow 8s > 5 图，或 > 7 图）
        blocked = [t for t in raw_tasks if t.get("engine_blocked")]
        valid_tasks = [t for t in raw_tasks if not t.get("engine_blocked")]
        if blocked:
            lines = [f"• {b.get('segment_name')}: {b.get('engine_warning')}" for b in blocked[:6]]
            self._log_rh("⚠️ 以下分镜参考图超限已拦截：\n" + "\n".join(lines))
            if not valid_tasks:
                if not silent:
                    QMessageBox.warning(
                        self, "参考图超出限制",
                        "以下分镜参考图数量超出当前引擎/时长限制，已拦截派发：\n\n" + "\n".join(lines)
                        + "\n\n请在分镜详情点击「⚡ 改10s(支持7图)」或调整后重试。",
                    )
                return 0
            if not silent:
                QMessageBox.warning(
                    self, "部分分镜已拦截",
                    "以下分镜参考图数量超限，将跳过并仅分配合规分镜：\n\n" + "\n".join(lines),
                )

        rh_want = [t for t in valid_tasks if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_RUNNINGHUB]
        dola_want = [t for t in valid_tasks if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_DOLA]
        pixverse_want = [t for t in valid_tasks if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_PIXVERSE]
        colab_want = [t for t in valid_tasks if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_COLAB_H3]
        flow_want = [t for t in valid_tasks if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_FLOW]
        muse_want = [t for t in valid_tasks if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_MUSE]

        new_plan = {}
        new_tasks = []

        if muse_want:
            muse_primary = [c for c in self._muse_clients() if not c.get("secondary_tab")]
            if restrict_cids:
                muse_primary = [c for c in muse_primary if c.get("client_id") in restrict_cids]
            muse_not_logged = [c for c in muse_primary if self._is_muse_client_not_logged_in(c)]
            if muse_not_logged:
                for uc in muse_not_logged:
                    self._mark_client_not_logged_in(
                        uc.get("client_id") or "",
                        reason=str(uc.get("login_reason") or "Muse 页面未登录"),
                    )
                self._log_rh(f"⏭️ Muse 自动跳过 {len(muse_not_logged)} 个未登录浏览器")
            muse_eligible = [
                c for c in muse_primary
                if not self._is_muse_client_not_logged_in(c) and not self._is_muse_client_cooling(c)
            ]
            if muse_eligible:
                bm_model = self._get_bm_model()
                muse_tasks_src = build_muse_tasks_payload(
                    targets, only_incomplete=True, defaults=self._current_rh_defaults()
                ).get("tasks") or []
                muse_want_map = {self._story_task_key(t): t for t in muse_want}
                filtered_muse = [
                    muse_want_map[self._story_task_key(t)]
                    for t in muse_tasks_src
                    if not t.get("engine_blocked") and self._story_task_key(t) in muse_want_map
                ] or muse_want
                # 单号连续跑完一条接下一条（不限制 1 条），多号时按轮询均匀分摊，每号严格串行 1 条并发
                for m_idx, t in enumerate(filtered_muse):
                    chosen_c = muse_eligible[m_idx % len(muse_eligible)]
                    cid = chosen_c["client_id"]
                    alias = chosen_c.get("instance_name") or ""
                    label = f"{chosen_c.get('instance_id') or cid}" + (f"（{alias}）" if alias else "")
                    if cid not in new_plan:
                        mp_ms = bm_model.match_client_to_profile(chosen_c) if (bm_model and callable(getattr(bm_model, "match_client_to_profile", None))) else None
                        new_plan[cid] = {
                            "cid": cid,
                            "iid": chosen_c.get("instance_id") or cid,
                            "email": chosen_c.get("email") or "",
                            "label": label,
                            "platform": STORY_PLATFORM_MUSE,
                            "profile": dict(mp_ms) if isinstance(mp_ms, dict) else None,
                            "client_info": dict(chosen_c),
                            "url": str(chosen_c.get("url") or ""),
                        }
                    t_item = dict(t)
                    t_item["cid"] = cid
                    t_item["iid"] = chosen_c.get("instance_id") or ""
                    t_item["browser_label"] = label
                    t_item["status"] = "待发送"
                    t_item["result_msg"] = f"🎨 Muse 插件托管（{len(t_item.get('images') or [])}图 · {t_item.get('duration', 10)}s · 直存目标路径）"
                    new_tasks.append(t_item)
                self._log_rh(
                    f"🎨 Muse 已分配 {len(filtered_muse)} 条分镜至 {len(muse_eligible)} 个在线 Muse 浏览器（每号单线程连续生成、直存落盘直到耗尽）"
                )
            elif not rh_want and not dola_want and not pixverse_want and not colab_want and not flow_want:
                if not silent:
                    msg = (
                        "当前没有已连接的 Muse 浏览器，请先点击「🌐 单窗并发」自动拉起 Muse分组，或在浏览器打开 https://muse.ai/thread/new。"
                        if not muse_primary
                        else "当前在线的 Muse 浏览器均未登录或处于额度冷却中！"
                    )
                    QMessageBox.information(self, "Muse 暂不可分配", msg)
                return 0
            else:
                self._log_rh("⚠️ Muse 任务跳过分配：暂无已登录且未冷却的 Muse 在线浏览器")

        if dola_want:
            dola_primary = [c for c in self._dola_clients() if not c.get("secondary_tab")]
            if restrict_cids:
                dola_primary = [c for c in dola_primary if c.get("client_id") in restrict_cids]
            dola_not_logged = [c for c in dola_primary if self._is_dola_client_not_logged_in(c)]
            if dola_not_logged:
                for uc in dola_not_logged:
                    self._mark_client_not_logged_in(
                        uc.get("client_id") or "",
                        reason=str(uc.get("login_reason") or "Dola 页面未登录"),
                    )
                self._log_rh(f"⏭️ Dola 自动跳过 {len(dola_not_logged)} 个未登录浏览器")
            dola_eligible = [
                c for c in dola_primary
                if not self._is_dola_client_not_logged_in(c) and not self._is_dola_client_cooling(c)
            ]
            if dola_eligible:
                bm_model = self._get_bm_model()
                dola_tasks_src = build_dola_tasks_payload(
                    targets, only_incomplete=True, defaults=self._current_rh_defaults()
                ).get("tasks") or []
                dola_want_map = {self._story_task_key(t): t for t in dola_want}
                filtered_dola = [
                    dola_want_map[self._story_task_key(t)]
                    for t in dola_tasks_src
                    if not t.get("engine_blocked") and self._story_task_key(t) in dola_want_map
                ] or dola_want
                allocated_dola = filtered_dola[: len(dola_eligible)]
                for chosen_c, t in zip(dola_eligible, allocated_dola):
                    cid = chosen_c["client_id"]
                    alias = chosen_c.get("instance_name") or ""
                    label = f"{chosen_c.get('instance_id') or cid}" + (f"（{alias}）" if alias else "")
                    mp_dl = bm_model.match_client_to_profile(chosen_c) if (bm_model and callable(getattr(bm_model, "match_client_to_profile", None))) else None
                    new_plan[cid] = {
                        "cid": cid,
                        "iid": chosen_c.get("instance_id") or cid,
                        "email": chosen_c.get("email") or "",
                        "label": label,
                        "platform": STORY_PLATFORM_DOLA,
                        "profile": dict(mp_dl) if isinstance(mp_dl, dict) else None,
                        "client_info": dict(chosen_c),
                        "url": str(chosen_c.get("url") or ""),
                    }
                    t_item = dict(t)
                    t_item["cid"] = cid
                    t_item["iid"] = chosen_c.get("instance_id") or ""
                    t_item["browser_label"] = label
                    t_item["status"] = "待发送"
                    t_item["result_msg"] = f"🌱 Dola Seedance 2.0（{len(t_item.get('images') or [])}张资产图 · 7天1次）"
                    new_tasks.append(t_item)
                dola_skipped = len(filtered_dola) - len(allocated_dola)
                if dola_skipped > 0:
                    self._log_rh(f"ℹ️ Dola 待下批分镜：另有 {dola_skipped} 个 Dola 分镜等待下一个未冷却账号")
            elif not rh_want and not colab_want and not flow_want and not pixverse_want:
                if not silent:
                    msg = (
                        "当前没有已连接的 Dola 浏览器，请先在浏览器打开 https://www.dola.com/chat/。"
                        if not dola_primary
                        else "当前在线的 Dola 浏览器均未登录或处于 7 天冷却中！"
                    )
                    QMessageBox.information(self, "Dola 暂不可分配", msg)
                return 0
            else:
                self._log_rh("⚠️ Dola 任务跳过分配：暂无已登录且未冷却的 Dola 在线浏览器")

        if pixverse_want:
            px_primary = [c for c in self._pixverse_clients() if not c.get("secondary_tab")]
            if restrict_cids:
                px_primary = [c for c in px_primary if c.get("client_id") in restrict_cids]
            px_not_logged = [c for c in px_primary if self._is_pixverse_client_not_logged_in(c)]
            if px_not_logged:
                for uc in px_not_logged:
                    self._mark_client_not_logged_in(
                        uc.get("client_id") or "",
                        reason=str(uc.get("login_reason") or "PixVerse 页面未登录"),
                    )
                self._log_rh(f"⏭️ PixVerse 自动跳过 {len(px_not_logged)} 个未登录浏览器")
            px_eligible = [
                c for c in px_primary
                if not self._is_pixverse_client_not_logged_in(c) and not self._is_pixverse_client_used(c)
            ]
            if px_eligible:
                bm_model = self._get_bm_model()
                px_tasks_src = build_pixverse_tasks_payload(
                    targets, only_incomplete=True, defaults=self._current_rh_defaults()
                ).get("tasks") or []
                px_want_map = {self._story_task_key(t): t for t in pixverse_want}
                filtered_px = [
                    px_want_map[self._story_task_key(t)]
                    for t in px_tasks_src
                    if not t.get("engine_blocked") and self._story_task_key(t) in px_want_map
                ] or pixverse_want
                allocated_px = filtered_px[: len(px_eligible)]
                for chosen_c, t in zip(px_eligible, allocated_px):
                    cid = chosen_c["client_id"]
                    alias = chosen_c.get("instance_name") or ""
                    label = f"{chosen_c.get('instance_id') or cid}" + (f"（{alias}）" if alias else "")
                    mp_px = bm_model.match_client_to_profile(chosen_c) if (bm_model and callable(getattr(bm_model, "match_client_to_profile", None))) else None
                    new_plan[cid] = {
                        "cid": cid,
                        "iid": chosen_c.get("instance_id") or cid,
                        "email": chosen_c.get("email") or "",
                        "label": label,
                        "platform": STORY_PLATFORM_PIXVERSE,
                        "profile": dict(mp_px) if isinstance(mp_px, dict) else None,
                        "client_info": dict(chosen_c),
                        "url": str(chosen_c.get("url") or ""),
                    }
                    t_item = dict(t)
                    t_item["cid"] = cid
                    t_item["iid"] = chosen_c.get("instance_id") or ""
                    t_item["browser_label"] = label
                    t_item["status"] = "待发送"
                    t_item["result_msg"] = "🎞️ PixVerse V6 参考模式（540P · 4s · 30积分/天）"
                    new_tasks.append(t_item)
                px_skipped = len(filtered_px) - len(allocated_px)
                if px_skipped > 0:
                    self._log_rh(f"ℹ️ PixVerse 待下批分镜：另有 {px_skipped} 个 4s 分镜等待下一批账号")
            elif not rh_want and not colab_want and not flow_want and not new_tasks:
                if not silent:
                    msg = (
                        "当前没有已连接的 PixVerse 浏览器，请先在浏览器打开 https://app.pixverse.ai/。"
                        if not px_primary
                        else "当前在线的 PixVerse 浏览器均未登录或今日 30 积分已用完！"
                    )
                    QMessageBox.information(self, "PixVerse 暂不可分配", msg)
                return 0
            else:
                self._log_rh("⚠️ PixVerse 任务跳过分配：暂无已登录且今日可用的 PixVerse 在线浏览器")

        colab_sched = self._get_colab_scheduler()
        colab_pool = getattr(colab_sched, "pool", None) if colab_sched is not None else None
        colab_summary_raw = colab_pool.summary() if colab_pool is not None else {}
        colab_summary = colab_summary_raw if isinstance(colab_summary_raw, dict) else {}
        cb_online = int(colab_summary.get("online", 0) or 0)
        cb_ready = int(colab_summary.get("ready", 0) or 0)
        cb_booting = int(colab_summary.get("booting", 0) or 0)
        if cb_online > 0:
            colab_label = f"☁️ Colab 算力池 ({cb_online}在线/空闲{cb_ready})"
        elif cb_booting > 0:
            colab_label = f"☁️ Colab 算力池 ({cb_booting}部署中)"
        else:
            colab_label = "☁️ Colab GPU 算力池"

        if colab_want:
            new_plan["colab_pool"] = {
                "cid": "colab_pool",
                "iid": "colab_pool",
                "email": "",
                "label": colab_label,
                "platform": STORY_PLATFORM_COLAB_H3,
                "points": 0,
            }
            for t_item in colab_want:
                t_item["cid"] = "colab_pool"
                t_item["browser_label"] = colab_label
                t_item["status"] = "待发送"
                t_item["result_msg"] = f"将由 Colab 算力池 ({t_item.get('colab_mode', 'R2VA_MULTI_REF')}) 调度"
                new_tasks.append(t_item)
            self._log_rh(f"☁️ Colab H3 分配：共 {len(colab_want)} 条分镜加入算力队列（{colab_label}）")

        # 1) 分配 RunningHub H3 任务（按每号上限；自动跳过未登录与今日已用完浏览器）
        if rh_want:
            rh_primary = [c for c in self._rh_clients() if not c.get("secondary_tab")]
            if restrict_cids:
                rh_primary = [c for c in rh_primary if c.get("client_id") in restrict_cids]
            rh_not_logged = [c for c in rh_primary if self._rh_is_client_not_logged_in(c)]
            if rh_not_logged:
                for uc in rh_not_logged:
                    self._mark_client_not_logged_in(
                        uc.get("client_id") or "",
                        reason=str(uc.get("login_reason") or "RunningHub 页面未登录"),
                    )
                self._log_rh(
                    f"⏭️ RunningHub 自动跳过 {len(rh_not_logged)} 个未登录浏览器（已在「🌐 浏览器管理」标注「H3 未登录」）"
                )
            rh_eligible = [
                c for c in rh_primary
                if not self._rh_is_client_not_logged_in(c) and not self._rh_is_client_used(c)
            ]
            if rh_eligible:
                bm_model = self._get_bm_model()
                cap = max(1, int(self.spin_rh_per_browser.value())) if hasattr(self, "spin_rh_per_browser") else 1
                max_total = len(rh_eligible) * cap
                allocated_rh = rh_want[:max_total]
                for c in rh_eligible:
                    cid = c["client_id"]
                    alias = c.get("instance_name") or ""
                    label = f"{c.get('instance_id') or cid}" + (f"（{alias}）" if alias else "")
                    mp_rh = bm_model.match_client_to_profile(c) if (bm_model and callable(getattr(bm_model, "match_client_to_profile", None))) else None
                    new_plan[cid] = {
                        "cid": cid,
                        "iid": c.get("instance_id") or cid,
                        "email": c.get("email") or "",
                        "label": label,
                        "platform": STORY_PLATFORM_RUNNINGHUB,
                        "profile": dict(mp_rh) if isinstance(mp_rh, dict) else None,
                        "client_info": dict(c),
                        "url": str(c.get("url") or ""),
                    }
                for idx, t in enumerate(allocated_rh):
                    chosen_c = rh_eligible[idx % len(rh_eligible)]
                    cid = chosen_c["client_id"]
                    t_item = dict(t)
                    t_item["cid"] = cid
                    t_item["iid"] = chosen_c.get("instance_id") or ""
                    t_item["browser_label"] = new_plan[cid]["label"]
                    t_item["status"] = "待发送"
                    t_item["result_msg"] = ""
                    new_tasks.append(t_item)
                rh_skipped = len(rh_want) - len(allocated_rh)
                if rh_skipped > 0:
                    self._log_rh(f"ℹ️ RunningHub 待下批分镜：另有 {rh_skipped} 个 H3 分镜等待下一批可用浏览器")
            else:
                converted_to_colab = False
                if (
                    not rh_primary
                    and platform_filter != STORY_PLATFORM_RUNNINGHUB
                    and (cb_online > 0 or cb_ready > 0)
                    and not new_tasks
                    and not flow_want
                    and not silent
                ):
                    ans = QMessageBox.question(
                        self,
                        "检测到 Colab GPU 已连接",
                        f"所选项目中有 {len(rh_want)} 条分镜仍设置为 RunningHub (RH)，但当前未连接 RunningHub 浏览器。\n\n"
                        f"检测到「{colab_label}」已在线就绪！是否立即将这些分镜切换为 ☁️ Colab H3 并直接加入算力队列？",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.Yes,
                    )
                    if ans == QMessageBox.StandardButton.Yes:
                        new_plan.setdefault(
                            "colab_pool",
                            {
                                "cid": "colab_pool",
                                "iid": "colab_pool",
                                "email": "",
                                "label": colab_label,
                                "platform": STORY_PLATFORM_COLAB_H3,
                                "points": 0,
                            },
                        )
                        reloaded_dirs: set[str] = set()
                        for t in rh_want:
                            pdir_str = str(t.get("project_dir") or "").strip()
                            seg_nm = str(t.get("segment_name") or "").strip()
                            if pdir_str and seg_nm:
                                pdir = Path(pdir_str)
                                if pdir.is_dir():
                                    set_story_segment_engine(
                                        pdir,
                                        seg_nm,
                                        STORY_PLATFORM_COLAB_H3,
                                        mode=DEFAULT_COLAB_H3_MODE,
                                    )
                                    reloaded_dirs.add(pdir_str)
                            imgs_list = list(t.get("images") or [])
                            ref_imgs = [im.get("path") for im in imgs_list if im.get("path")][:9]
                            first_p = ref_imgs[0] if ref_imgs else ""
                            t_item = dict(t)
                            t_item["platform"] = STORY_PLATFORM_COLAB_H3
                            t_item["colab_mode"] = DEFAULT_COLAB_H3_MODE
                            t_item["mode"] = DEFAULT_COLAB_H3_MODE
                            t_item["model"] = "minimax_h3_colab"
                            t_item["resolution"] = "720p"
                            t_item["ratio"] = str(t_item.get("aspect_ratio") or "9:16").split("(")[0].strip() or "9:16"
                            t_item["reference_images"] = ref_imgs
                            t_item["local_image_path"] = first_p
                            t_item["cid"] = "colab_pool"
                            t_item["browser_label"] = colab_label
                            t_item["status"] = "待发送"
                            t_item["result_msg"] = f"已自动切换为 Colab H3 ({DEFAULT_COLAB_H3_MODE})"
                            new_tasks.append(t_item)
                        if reloaded_dirs and self.get_story_root_dir():
                            self.reload_story_projects(from_watcher=False)
                        self._log_rh(f"☁️ 已将 {len(rh_want)} 条分镜自动切换为 Colab H3 并加入算力队列（{colab_label}）")
                        converted_to_colab = True

                if not converted_to_colab:
                    if not flow_want and not new_tasks:
                        if not silent:
                            if not rh_primary:
                                msg = "当前没有已连接的 RunningHub 浏览器，请先在浏览器打开 https://www.runninghub.ai/runow/。"
                                if cb_online > 0 or cb_ready > 0:
                                    msg += "\n\n💡 提示：检测到你已连接 Colab GPU！若要改用 Colab 生成，请在「分镜与提示词 → 🧰 更多 ▾」点击「☁️ 全项目切换为 Colab H3 多参考 (R2VA)」。"
                            elif len(rh_not_logged) == len(rh_primary):
                                msg = f"当前在线的 {len(rh_not_logged)} 个 RunningHub 浏览器均未登录账号，已跳过生成并在「🌐 浏览器管理」标注为「H3 未登录」。"
                            elif rh_not_logged:
                                msg = f"当前在线 RunningHub 浏览器均不可用（其中 {len(rh_not_logged)} 个未登录，其余今日免费额度已用完）。"
                            else:
                                msg = "当前在线的 RunningHub 浏览器今日免费额度已全部用完！"
                            QMessageBox.information(self, "RunningHub 暂不可分配", msg)
                        return 0
                    self._log_rh("⚠️ RunningHub 任务跳过分配：暂无已登录且有可用免费额度的 RunningHub 在线浏览器")

        # 2) 分配 Google Flow 素材模式任务（严格按每个浏览器剩余积分最大化装入）
        if flow_want:
            flow_primary = [c for c in self._flow_clients() if not c.get("secondary_tab")]
            if restrict_cids:
                flow_primary = [c for c in flow_primary if c.get("client_id") in restrict_cids]
            flow_known = [c for c in flow_primary if c.get("points_known")]
            if not flow_primary:
                if not new_tasks:
                    if not silent:
                        QMessageBox.information(
                            self, "提示",
                            "当前没有已连接的 Google Flow 浏览器。\n请在 Chrome 打开具体 Flow 项目页 (flow.google.com/...) 并点「🔄 刷新」。",
                        )
                    return 0
                self._log_rh("⚠️ Flow 任务跳过分配：当前没有在线的 Google Flow 浏览器")
            elif not flow_known:
                if not new_tasks:
                    if not silent:
                        QMessageBox.information(
                            self, "请先刷新 Flow 积分",
                            "检测到在线 Flow 浏览器尚未读取剩余积分。\n请先点击「🔄 刷新」读取每个浏览器的实时积分后再分配！",
                        )
                    return 0
                self._log_rh("⚠️ Flow 任务暂未分配：请先点击「🔄 刷新」读取 Flow 浏览器积分")
            else:
                flow_cap_pts = self._current_flow_max_points()
                flow_assigned, flow_unalloc = allocate_flow_story_tasks_by_points(
                    flow_want,
                    flow_known,
                    self.cm,
                    max_points_per_account=flow_cap_pts,
                    allow_pro_fallback=self._current_flow_allow_pro_fallback(),
                )
                bm_model_fl = self._get_bm_model()
                for c in flow_known:
                    cid = c["client_id"]
                    alias = c.get("instance_name") or ""
                    label = f"{c.get('instance_id') or cid}" + (f"（{alias}）" if alias else "")
                    mp_fl = bm_model_fl.match_client_to_profile(c) if (bm_model_fl and callable(getattr(bm_model_fl, "match_client_to_profile", None))) else None
                    new_plan.setdefault(
                        cid,
                        {
                            "cid": cid,
                            "iid": c.get("instance_id") or cid,
                            "email": c.get("email") or "",
                            "label": label,
                            "platform": STORY_PLATFORM_FLOW,
                            "points": int(c.get("remaining_points") or 0),
                            "profile": dict(mp_fl) if isinstance(mp_fl, dict) else None,
                            "client_info": dict(c),
                            "url": str(c.get("url") or ""),
                        },
                    )
                for t_item in flow_assigned:
                    t_item["status"] = "待发送"
                    t_item["result_msg"] = f"预计消耗 {t_item.get('points_cost', flow_points_for_duration(t_item.get('duration', 10), self.cm, model=t_item.get('model') or self._active_flow_model(), resolution=t_item.get('resolution')))} 积分"
                    new_tasks.append(t_item)
                cap_tail = f"（单号封顶 {flow_cap_pts} 分）" if flow_cap_pts > 0 else ""
                if flow_unalloc:
                    reasons = [u.get("unallocated_reason") for u in flow_unalloc if u.get("unallocated_reason")]
                    reason_tail = f"（例：{reasons[0]}）" if reasons else ""
                    self._log_rh(
                        f"ℹ️ Flow 积分已装满{cap_tail}：已按剩余积分分配 {len(flow_assigned)} 条 Flow 任务，"
                        f"另有 {len(flow_unalloc)} 条未分配{reason_tail}"
                    )
                elif flow_assigned:
                    tot_pts = sum(int(x.get("points_cost") or 0) for x in flow_assigned)
                    used_cids = {x["cid"] for x in flow_assigned}
                    self._log_rh(f"🌊 Flow 按积分分配{cap_tail}：已将 {len(flow_assigned)} 条任务（共 {tot_pts} 分）分配给 {len(used_cids)} 个 Flow 浏览器")
                if not flow_assigned and not new_tasks and not silent:
                    first_reason = next((u.get("unallocated_reason") for u in (flow_unalloc or []) if u.get("unallocated_reason")), "")
                    detail_msg = f"\n\n原因：{first_reason}" if first_reason else ""
                    QMessageBox.information(
                        self, "Flow 积分不足",
                        "当前在线 Flow 浏览器剩余积分均不足以生成下一条分镜任务，请更换高积分账号！" + detail_msg,
                    )

        if not new_tasks:
            self._refresh_rh_clients()
            return 0

        if merge_platform and platform_filter:
            norm_pf = normalize_story_platform(platform_filter)
            kept_tasks = [
                t for t in self.rh_tasks
                if self._is_task_still_in_flight(t)
                or (
                    normalize_story_platform(t.get("platform")) != norm_pf
                    and normalize_story_platform(t.get("platform")) in self._story_wave_active_platforms
                )
            ]
            kept_plan = {
                k: v for k, v in (self.rh_plan or {}).items()
                if normalize_story_platform((v or {}).get("platform")) != norm_pf
                and normalize_story_platform((v or {}).get("platform")) in self._story_wave_active_platforms
            }
            kept_plan.update(new_plan)
            self.rh_plan = kept_plan
            self.rh_tasks = kept_tasks + new_tasks
            self._refresh_rh_clients()
            return len(new_tasks)

        self.rh_plan = new_plan
        self.rh_tasks = new_tasks
        self._refresh_rh_clients()
        return len(self.rh_tasks)

    def _start_story_platform_tasks(self, platform: str, *, silent: bool = True):
        """并发波次专用：仅启动指定平台（Dola / PixVerse / RH / Flow）的新增待发送任务，绝不干扰另一平台正在执行的队列与上传通道。"""
        norm_plat = normalize_story_platform(platform)
        pending = [
            t for t in self.rh_tasks
            if normalize_story_platform(t.get("platform")) == norm_plat
            and t.get("status") == "待发送"
        ]
        if not pending:
            return
        self.rh_running = True
        if self.rh_wave_active:
            self._story_wave_running_plat_tasks[norm_plat] = True

        if norm_plat == STORY_PLATFORM_COLAB_H3:
            colab_sched = self._get_colab_scheduler()
            if colab_sched is None:
                for t in pending:
                    t["status"] = "失败"
                    t["result_msg"] = "未初始化 Colab 算力调度器"
                self._log_rh("⚠️ Colab 算力调度器不可用，无法执行 Colab H3 任务")
            else:
                if not getattr(self, "_colab_signal_bound", False):
                    colab_sched.task_updated.connect(self._on_colab_task_updated)
                    self._colab_signal_bound = True
                self._log_rh(f"☁️ 开始派发 Colab H3：共 {len(pending)} 个分镜进入 GPU 算力池")
                colab_sched.enqueue_tasks(pending)
        elif norm_plat in (STORY_PLATFORM_RUNNINGHUB, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_DOLA, STORY_PLATFORM_MUSE):
            tag_map = {
                STORY_PLATFORM_MUSE: "🎨 Muse 智能体",
                STORY_PLATFORM_DOLA: "🌱 Dola Seedance 2.0",
                STORY_PLATFORM_PIXVERSE: "🎞️ PixVerse 4s",
                STORY_PLATFORM_RUNNINGHUB: "⚡ H3 正片",
            }
            self._log_rh(f"🚀 [{tag_map.get(norm_plat, norm_plat)}] 开始串行托管提交：共 {len(pending)} 个分镜任务")
            self._dispatch_next_rh_task()
        else:
            flow_cids = list(dict.fromkeys(t.get("cid") for t in pending if t.get("cid")))
            has_frames = any(normalize_flow_story_mode(t.get("mode"), DEFAULT_FLOW_STORY_MODE) == "VIDEO_FRAMES" for t in pending)
            has_refs = any(normalize_flow_story_mode(t.get("mode"), DEFAULT_FLOW_STORY_MODE) == "VIDEO_REFERENCES" for t in pending)
            mode_desc = "首尾帧(仅首帧)" if (has_frames and not has_refs) else ("素材模式" if (has_refs and not has_frames) else "首尾帧/素材混合")
            self._log_rh(f"🌊 [🌊 Flow 口播] 开始 {mode_desc}上传与并发派发：共 {len(pending)} 个任务，涉及 {len(flow_cids)} 个 Flow 浏览器")
            for fcid in flow_cids:
                if fcid not in self._story_flow_upload_queue:
                    self._story_flow_upload_queue.append(fcid)
            self._pump_next_story_flow_upload()

        if hasattr(self, "chk_rh_auto_cruise") and self.chk_rh_auto_cruise.isChecked() and not self._rh_cruise_active:
            self.start_rh_cruise(loop=True, wait_first=True)
        self._refresh_rh_tasks_table()

    def on_rh_clear_plan(self):
        if self.rh_running:
            QMessageBox.warning(self, "提示", "请先停止当前运行。")
            return
        self.rh_tasks = []
        self.rh_plan = {}
        self._refresh_rh_clients()

    def on_rh_start_run(self, *, silent: bool = False):
        if self.rh_running:
            return
        if not self.rh_tasks:
            if not silent:
                QMessageBox.information(self, "提示", "请先点击「📌 分当前」或「📚 分勾选」生成托管队列。")
            return
        pending = [
            t for t in self.rh_tasks
            if t.get("status") in ("待发送", "失败", "连接断开") + STORY_SKIPPED_STATUSES
        ]
        if not pending:
            if not silent:
                QMessageBox.information(self, "提示", "没有待执行的分镜任务。")
            return
        self._clear_all_submitting_batches()
        self._story_flow_upload_queue = []
        self._story_flow_active_upload_cid = ""
        self._story_flow_pending_uploads.clear()
        self._clear_story_reopen_retries()
        self._rh_draining_stop = False

        for t in pending:
            self._clear_task_failure_streak(t)
            t["status"] = "待发送"
            t["result_msg"] = ""
        self.rh_running = True
        if not self.rh_wave_active:
            try:
                from services.browser_launcher import get_browser_lease_manager
                bm_model = self._get_bm_model()
                if bm_model and self.plugin_server:
                    pids = []
                    for cid_p in dict.fromkeys(t.get("cid") for t in pending if t.get("cid")):
                        cinfo = self.plugin_server.get_client(cid_p) if hasattr(self.plugin_server, "get_client") else None
                        mp = bm_model.match_client_to_profile(cinfo) if isinstance(cinfo, dict) else None
                        if mp and mp.get("id"):
                            pids.append(mp["id"])
                    if pids:
                        get_browser_lease_manager().acquire_profiles(
                            pids,
                            owner_id=self._manual_lease_owner_id,
                            owner_label="🎬 故事视频(手动)",
                            platform="flow" if any(normalize_story_platform(t.get("platform")) == STORY_PLATFORM_FLOW for t in pending) else "runninghub",
                        )
            except Exception:
                pass

        rh_pending = [
            t for t in pending
            if normalize_story_platform(t.get("platform")) in (
                STORY_PLATFORM_RUNNINGHUB, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_DOLA, STORY_PLATFORM_MUSE
            )
        ]
        colab_pending = [t for t in pending if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_COLAB_H3]
        flow_pending = [t for t in pending if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_FLOW]

        if colab_pending:
            _mw_ref = getattr(self, "mw", None) or getattr(self, "main_window", None)
            colab_sched = getattr(_mw_ref, "colab_scheduler", None) if _mw_ref else None
            if colab_sched is None:
                for t in colab_pending:
                    t["status"] = "失败"
                    t["result_msg"] = "未初始化 Colab 算力调度器"
                self._log_rh("⚠️ Colab 算力调度器不可用，无法执行 Colab H3 任务")
            else:
                if not getattr(self, "_colab_signal_bound", False):
                    colab_sched.task_updated.connect(self._on_colab_task_updated)
                    self._colab_signal_bound = True
                self._log_rh(f"☁️ 开始派发 Colab H3：共 {len(colab_pending)} 个分镜进入 GPU 算力池")
                colab_sched.enqueue_tasks(colab_pending)

        if rh_pending:
            if self.rh_wave_active:
                for rp in {normalize_story_platform(t.get("platform")) for t in rh_pending}:
                    self._story_wave_running_plat_tasks[rp] = True
            self._log_rh(f"🚀 开始串行托管提交（Dola / PixVerse / RH）：共 {len(rh_pending)} 个分镜任务")
            self._dispatch_next_rh_task()

        if flow_pending:
            if self.rh_wave_active:
                self._story_wave_running_plat_tasks[STORY_PLATFORM_FLOW] = True
            flow_cids = list(dict.fromkeys(t.get("cid") for t in flow_pending if t.get("cid")))
            has_frames = any(normalize_flow_story_mode(t.get("mode"), DEFAULT_FLOW_STORY_MODE) == "VIDEO_FRAMES" for t in flow_pending)
            has_refs = any(normalize_flow_story_mode(t.get("mode"), DEFAULT_FLOW_STORY_MODE) == "VIDEO_REFERENCES" for t in flow_pending)
            mode_desc = "首尾帧(仅首帧)" if (has_frames and not has_refs) else ("素材模式" if (has_refs and not has_frames) else "首尾帧/素材混合")
            self._log_rh(f"🌊 开始 Flow {mode_desc}上传与并发派发：共 {len(flow_pending)} 个任务，涉及 {len(flow_cids)} 个 Flow 浏览器")
            self._story_flow_upload_queue = flow_cids
            self._pump_next_story_flow_upload()

        if hasattr(self, "chk_rh_auto_cruise") and self.chk_rh_auto_cruise.isChecked():
            self.start_rh_cruise(loop=True, wait_first=True)
        self._refresh_rh_tasks_table()

    def _pump_next_story_flow_upload(self):
        if not self.rh_running or not self.plugin_server:
            return
        if self._story_flow_active_upload_cid:
            return
        while self._story_flow_upload_queue:
            cid = self._story_flow_upload_queue.pop(0)
            cid_tasks = [
                t for t in self.rh_tasks
                if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_FLOW
                and t.get("cid") == cid
                and t.get("status") == "待发送"
            ]
            if not cid_tasks:
                continue
            c = self.plugin_server.get_client(cid)
            if not c:
                if self._handle_story_task_failure_in_wave(
                    cid_tasks, cid, reason="Flow 浏览器未连接", is_browser_issue=True, check_done=False
                ):
                    continue
                for t in cid_tasks:
                    t["status"] = "连接断开"
                    t["result_msg"] = "Flow 浏览器未连接"
                self._log_rh(f"⚠️ Flow 浏览器 {cid} 未连接，跳过其 {len(cid_tasks)} 条分镜")
                continue

            unique_paths = []
            seen_p = set()
            for t in cid_tasks:
                t_mode = normalize_flow_story_mode(t.get("mode"), DEFAULT_FLOW_STORY_MODE)
                if t_mode == "VIDEO_FRAMES":
                    # 首尾帧模式（仅传首帧）：只上传单张首帧 K1 图片，绝不上传多余图片或尾帧
                    p = str(t.get("local_image_path") or "").strip()
                    if not p:
                        imgs_list = t.get("images") or []
                        if imgs_list and isinstance(imgs_list[0], dict):
                            p = str(imgs_list[0].get("local_image_path") or imgs_list[0].get("path") or "").strip()
                    if p and p.lower() not in seen_p and Path(p).is_file():
                        seen_p.add(p.lower())
                        unique_paths.append(p)
                else:
                    for rf in (t.get("reference_images") or t.get("images") or []):
                        p = str(rf.get("local_image_path") or rf.get("path") or "").strip()
                        if p and p.lower() not in seen_p and Path(p).is_file():
                            seen_p.add(p.lower())
                            unique_paths.append(p)

            is_flow_rolling = self._is_story_rolling_platform(STORY_PLATFORM_FLOW)
            need_clean = (is_flow_rolling and (cid not in self._story_rolling_cleaned_cids)) or (cid in self._story_force_clean_cids)
            if not unique_paths:
                if need_clean:
                    self._story_rolling_cleaned_cids.add(cid)
                    self._story_force_clean_cids.discard(cid)
                self._dispatch_flow_tasks_for_cid(cid, cid_tasks, clear_before_run=need_clean)
                continue

            import uuid as _uuid
            up_id = f"story_fl_up_{_uuid.uuid4().hex[:8]}"
            self._story_flow_active_upload_cid = cid
            self._story_flow_pending_uploads[up_id] = {
                "cid": cid,
                "tasks": cid_tasks,
                "clear_before_upload": need_clean,
            }
            all_frames = all(normalize_flow_story_mode(t.get("mode"), DEFAULT_FLOW_STORY_MODE) == "VIDEO_FRAMES" for t in cid_tasks)
            img_kind = "首帧图" if all_frames else "参考图"
            for t in cid_tasks:
                t["status"] = "上传参考图中"
                t["result_msg"] = (
                    f"先关闭智能体并清空原有媒体，再上传 {len(unique_paths)} 张{img_kind}..."
                    if need_clean
                    else f"正在向 Flow 上传 {len(unique_paths)} 张{img_kind}..."
                )
            upload_params = {
                "upload_id": up_id,
                "paths": unique_paths,
                "timeout_seconds": max(90, len(unique_paths) * 18),
            }
            if need_clean:
                upload_params["clear_before_upload"] = True
                upload_params["wait_for_render_ms"] = 1800
            req = self.plugin_server.send_rpc_action(
                cid,
                "upload_images",
                upload_params,
            )
            if not req:
                self._story_flow_pending_uploads.pop(up_id, None)
                self._story_flow_active_upload_cid = ""
                if self._handle_story_task_failure_in_wave(
                    cid_tasks, cid, reason="发送 Flow 上传指令失败", is_browser_issue=False, check_done=False
                ):
                    continue
                for t in cid_tasks:
                    t["status"] = "失败"
                    t["result_msg"] = "发送 Flow 上传指令失败"
                continue
            if need_clean:
                self._log_rh(
                    f"📤 [{cid_tasks[0].get('browser_label') or cid}] 单窗并发预处理：先关闭智能体并清空原有媒体，再上传 {len(unique_paths)} 张 Flow {img_kind}..."
                )
            else:
                self._log_rh(f"📤 [{cid_tasks[0].get('browser_label') or cid}] 正在上传 {len(unique_paths)} 张 Flow {img_kind}...")
            break
        self._refresh_rh_clients()
        self._check_rh_all_done()

    def _dispatch_flow_tasks_for_cid(self, cid: str, cid_tasks: list[dict], *, clear_before_run: bool = False):
        if not self.rh_running or not self.plugin_server or not cid_tasks:
            return
        import uuid as _uuid
        batch_id = f"story_flow_{_uuid.uuid4().hex[:8]}"
        payload_tasks = []
        skip_keys = {
            "cid", "browser_label", "status", "result_msg", "batch_id",
            "engine_blocked", "engine_can_upgrade_10s", "engine_warning",
            "engine_advisory", "free_account_exceeded", "points_cost", "unallocated_reason",
        }
        from models.config_manager import ConfigManager
        from services.extension_sync import _ver_tuple as _vt
        c_info = self._get_client_info(cid) if hasattr(self, "_get_client_info") else None
        if not c_info:
            for c_item in self._get_flow_clients_from_server():
                if str(c_item.get("client_id") or "") == str(cid or ""):
                    c_info = c_item
                    break
        ext_ver = str((c_info or {}).get("ext_version") or "").strip()
        warned_cids = getattr(self, "_warned_old_flow_ext_cids", None)
        if warned_cids is None:
            warned_cids = set()
            self._warned_old_flow_ext_cids = warned_cids
        label = cid_tasks[0].get("browser_label") or cid
        if ext_ver and cid and cid not in warned_cids:
            try:
                if _vt(ext_ver) < (2, 0, 0):
                    warned_cids.add(cid)
                    self._log_rh(
                        f"⚠️ [{label}] 浏览器插件版本过旧 (v{ext_ver} < v2.0.1)，无法调整 Omni 1.2 时长滑块，会导致默认按 10 秒(30积分)生成或误报积分不足！请先在浏览器扩展页刷新/更新 FlowCue 插件。"
                    )
            except Exception:
                pass
        for t in cid_tasks:
            t["batch_id"] = batch_id
            t["status"] = "已发送"
            t_mode = normalize_flow_story_mode(t.get("mode"), DEFAULT_FLOW_STORY_MODE)
            t["result_msg"] = "首帧已就绪，等待 Flow 首尾帧模式启动..." if t_mode == "VIDEO_FRAMES" else "参考图已就绪，等待 Flow 插件启动生成..."
            pt = {k: v for k, v in t.items() if k not in skip_keys and not str(k).startswith("_")}
            pt["mode"] = t_mode
            if ConfigManager.is_omni_1_1_model(pt.get("model")):
                pt["model"] = "omni_1_2_flash"
            if t_mode == "VIDEO_FRAMES":
                pt["end_image_name"] = ""
                pt["end_local_image_path"] = ""
                pt.pop("endImage", None)
                pt["reference_images"] = []
            # 故事视频由桌面端统一执行「关闭原浏览器→重开同一浏览器→重试1次」，禁用页内低成功率原窗重发
            pt["max_submit_attempts"] = 1
            payload_tasks.append(pt)

        run_params = {"platform": "flow", "batch_id": batch_id, "tasks": payload_tasks, "clear_existing": True}
        if clear_before_run:
            run_params["clear_before_run"] = True
            run_params["wait_for_render_ms"] = 1800
        req = self.plugin_server.send_rpc_action(
            cid,
            "run_tasks",
            run_params,
        )
        if not req:
            self._log_rh(f"❌ Flow 浏览器 {cid} 发送 run_tasks 失败")
            if self._handle_story_task_failure_in_wave(
                cid_tasks, cid, reason="发送 Flow 生成指令失败", is_browser_issue=False, check_done=True
            ):
                return
            for t in cid_tasks:
                t["status"] = "失败"
                t["result_msg"] = "发送 Flow 生成指令失败"
        else:
            label = cid_tasks[0].get("browser_label") or cid
            all_frames = all(p.get("mode") == "VIDEO_FRAMES" for p in payload_tasks)
            mode_lbl = "首尾帧(仅首帧)" if all_frames else "素材模式"
            self._log_rh(f"🌊 已向 Flow 浏览器 [{label}] 派发 {len(cid_tasks)} 条 {mode_lbl} 任务 (batch={batch_id})")
        self._refresh_rh_clients()
        self._check_rh_all_done()

    def _adopt_single_story_flow_task(self, t: dict, *, retry_left: int = 4):
        if not t or t.get("status") == "完成":
            return
        proj_dir = t.get("project_dir") or ""
        adopted_path = ""
        search_dirs = [Path.home() / "Downloads"]
        saved_adopt = self.get_story_adopt_root_dir()
        if saved_adopt:
            search_dirs.insert(0, Path(saved_adopt))
        last_dir = getattr(self, "_last_adopt_dir", "")
        if last_dir and last_dir != saved_adopt:
            search_dirs.insert(0, Path(last_dir))
        tp = Path(t.get("target_video_path") or "") if t.get("target_video_path") else None
        if tp and tp.is_file() and tp.stat().st_size >= 10240:
            adopted_path = str(tp)
        elif proj_dir and Path(proj_dir).is_dir():
            try:
                proj = scan_story_project(Path(proj_dir))
                adopt_downloaded_videos_for_project(proj, search_dirs)
                if tp and tp.is_file():
                    adopted_path = str(tp)
            except Exception:
                pass
        elif tp and tp.is_file():
            adopted_path = str(tp)

        if not adopted_path and retry_left > 0:
            t["status"] = "下载中"
            t["result_msg"] = "Flow 视频已下载，正在归位到项目 videos/..."
            self._refresh_rh_tasks_table()
            QTimer.singleShot(1200, lambda task_ref=t, rem=retry_left - 1: self._adopt_single_story_flow_task(task_ref, retry_left=rem))
            return

        t["status"] = "完成"
        self._clear_task_failure_streak(t)
        if adopted_path:
            t["result_msg"] = adopted_path
            self._log_rh(f"✅ [🌊 Flow] [{t.get('video_filename') or t['segment_name']}] 已归位：{adopted_path}")
        else:
            t["result_msg"] = "Flow 生成并下载完成（可点「🔍 归位」手动检查下载目录）"
            self._log_rh(f"✅ [🌊 Flow] [{t.get('video_filename') or t['segment_name']}] 完成")
        self.reload_story_projects()
        self._refresh_rh_clients()
        self._check_rh_all_done()

    @property
    def _rh_submitting_batch_id(self) -> str | None:
        val = self._story_submitting_batches.get(STORY_PLATFORM_RUNNINGHUB)
        if val:
            return val
        for bid in self._story_submitting_batches.values():
            if bid:
                return bid
        return None

    @_rh_submitting_batch_id.setter
    def _rh_submitting_batch_id(self, value: str | None):
        if value:
            bid_s = str(value)
            plat = (
                STORY_PLATFORM_PIXVERSE if bid_s.startswith("px_")
                else (STORY_PLATFORM_DOLA if bid_s.startswith("dl_")
                      else (STORY_PLATFORM_MUSE if bid_s.startswith("ms_") else STORY_PLATFORM_RUNNINGHUB))
            )
            self._story_submitting_batches[plat] = bid_s
            self._story_submit_deadlines[plat] = time.monotonic() + 240.0
        else:
            self._story_submitting_batches.pop(STORY_PLATFORM_RUNNINGHUB, None)
            self._story_submit_deadlines.pop(STORY_PLATFORM_RUNNINGHUB, None)

    def _has_any_submitting_batch(self) -> bool:
        return any(bool(v) for v in self._story_submitting_batches.values())

    def _clear_all_submitting_batches(self):
        self._story_submitting_batches.clear()
        self._story_submit_deadlines.clear()
        self._rh_submit_watchdog.stop()

    def _clear_submitting_batch_by_id(self, batch_id: str) -> bool:
        if not batch_id:
            return False
        removed = False
        for plat, bid in list(self._story_submitting_batches.items()):
            if bid == batch_id:
                self._story_submitting_batches.pop(plat, None)
                self._story_submit_deadlines.pop(plat, None)
                removed = True
        if removed:
            self._reschedule_submit_watchdog()
        return removed

    def _reschedule_submit_watchdog(self):
        if not self._story_submitting_batches:
            self._rh_submit_watchdog.stop()
            return
        now_m = time.monotonic()
        rem_secs = [
            max(0.5, float(self._story_submit_deadlines.get(p, now_m + 240.0)) - now_m)
            for p in self._story_submitting_batches
        ]
        next_ms = max(500, int(round(min(rem_secs) * 1000)))
        self._rh_submit_watchdog.start(next_ms)

    def _story_submit_lock_key(self, plat: str, cid: str = "") -> str:
        norm = normalize_story_platform(plat)
        cid_s = str(cid or "").strip()
        # Muse 各浏览器纯页内 DataTransfer 上传互不抢焦点，按浏览器 cid 隔离提交看门狗，绝不互相堵车！
        if norm == STORY_PLATFORM_MUSE and cid_s:
            return f"{STORY_PLATFORM_MUSE}:{cid_s}"
        return norm

    def _dispatch_next_for_client(self, cid: str):
        self._dispatch_next_rh_task()

    def _dispatch_next_rh_task(self):
        if not self.rh_running or not self.plugin_server or getattr(self, "_rh_draining_stop", False):
            return
        # 按平台（Muse 按单浏览器 cid）各自维护提交看门狗，互不阻塞！
        for plat, bid in list(self._story_submitting_batches.items()):
            cur = next((x for x in self.rh_tasks if x.get("batch_id") == bid), None)
            if not (cur and cur.get("status") in ("已发送", "上传提交中")):
                self._story_submitting_batches.pop(plat, None)
                self._story_submit_deadlines.pop(plat, None)

        total = len(self.rh_tasks)
        dispatched_any = False
        for idx, nxt in enumerate(list(self.rh_tasks)):
            if nxt.get("status") != "待发送":
                continue
            nxt_plat = normalize_story_platform(nxt.get("platform"))
            if nxt_plat not in (STORY_PLATFORM_RUNNINGHUB, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_DOLA, STORY_PLATFORM_MUSE):
                continue
            cid = nxt.get("cid")
            lock_key = self._story_submit_lock_key(nxt_plat, cid)
            # 非 Muse 平台同平台仅允许 1 个任务处于上传提交窗口；Muse 不同浏览器并发立即派发！
            if self._story_submitting_batches.get(lock_key):
                continue
            if any(x.get("cid") == cid and x.get("status") in ("已发送", "上传提交中", "生成中", "下载中") for x in self.rh_tasks):
                continue
            if nxt_plat == STORY_PLATFORM_MUSE and self._is_muse_profile_busy(cid, exclude_task=nxt):
                continue
            c = self.plugin_server.get_client(cid) if cid else None
            if not c and nxt_plat == STORY_PLATFORM_MUSE:
                rebound_cid, rebound_c = self._resolve_live_muse_client_for_task(nxt)
                if rebound_c is not None and rebound_cid:
                    cid = rebound_cid
                    c = rebound_c
                    if self._is_muse_profile_busy(cid, exclude_task=nxt):
                        continue
            if not c:
                # Muse 在两条视频之间会自动跳回空白 /thread/new，给 18 秒短暂重连窗口，绝不误判为断线！
                if nxt_plat == STORY_PLATFORM_MUSE and float(nxt.get("_muse_nav_wait_until") or 0.0) > time.monotonic():
                    QTimer.singleShot(1500, self._dispatch_next_rh_task)
                    continue
                if self._handle_story_task_failure_in_wave(
                    [nxt], cid or "", reason=f"{nxt_plat} 浏览器未连接", is_browser_issue=True, check_done=False
                ):
                    continue
                nxt["status"] = "连接断开"
                nxt["result_msg"] = "浏览器未连接"
                self._log_rh(f"⚠️ [{nxt.get('segment_name') or nxt.get('task_id')}] 目标浏览器未连接，跳过该任务")
                continue
            if nxt_plat == STORY_PLATFORM_MUSE and self._is_muse_client_cooling(c):
                self._log_rh(f"❄️ [{nxt.get('segment_name') or nxt.get('task_id')}] 目标 Muse 浏览器 {nxt.get('browser_label') or cid} 处于冷却中，跳过")
                if self._handle_story_task_failure_in_wave(
                    [nxt], cid or "", reason="Muse 账号冷却中", is_browser_issue=True, is_quota_exhausted=True, check_done=False
                ):
                    continue
                nxt["status"] = "失败"
                nxt["result_msg"] = "Muse 账号处于额度冷却中"
                continue
            is_not_logged = (
                self._is_muse_client_not_logged_in(c) if nxt_plat == STORY_PLATFORM_MUSE else (
                    self._is_pixverse_client_not_logged_in(c) if nxt_plat == STORY_PLATFORM_PIXVERSE else (
                        self._is_dola_client_not_logged_in(c) if nxt_plat == STORY_PLATFORM_DOLA else self._rh_is_client_not_logged_in(c)
                    )
                )
            )
            if is_not_logged:
                reason = str(c.get("login_reason") or f"{nxt_plat} 页面未登录")
                self._mark_client_not_logged_in(cid, reason=reason)
                self._log_rh(
                    f"🔒 [{nxt.get('segment_name') or nxt.get('task_id')}] 目标浏览器 {nxt.get('browser_label') or cid} 未登录 {nxt_plat}，直接跳过"
                )
                if self._handle_story_task_failure_in_wave(
                    [nxt], cid or "", reason=f"{nxt_plat} 未登录（{reason}）", is_browser_issue=True, check_done=False
                ):
                    continue
                nxt["status"] = "跳过(未登录)"
                nxt["result_msg"] = f"{nxt_plat} 未登录（{reason}），已跳过该浏览器并在浏览器管理标注未登录"
                continue

            if nxt_plat == STORY_PLATFORM_MUSE:
                if c.get("page_ready") is False and float(nxt.get("_muse_nav_wait_until") or 0.0) > time.monotonic():
                    baton_now = str(getattr(self, "_muse_focus_baton_cid", "") or "")
                    if (not baton_now or baton_now == cid or time.monotonic() >= float(getattr(self, "_muse_focus_baton_until", 0.0) or 0.0)):
                        last_act = float(self._muse_probe_last_activate_at.get(cid, 0.0) or 0.0)
                        if time.monotonic() - last_act >= 6.0 and hasattr(self.plugin_server, "cruise_activate_client"):
                            self._muse_probe_last_activate_at[cid] = time.monotonic()
                            try:
                                self.plugin_server.cruise_activate_client(cid)
                            except Exception:
                                pass
                    QTimer.singleShot(1500, self._dispatch_next_rh_task)
                    continue
                baton_cid = str(getattr(self, "_muse_focus_baton_cid", "") or "")
                if (
                    baton_cid
                    and baton_cid != cid
                    and time.monotonic() < float(getattr(self, "_muse_focus_baton_until", 0.0) or 0.0)
                    and any(
                        x.get("cid") == baton_cid
                        and normalize_story_platform(x.get("platform")) == STORY_PLATFORM_MUSE
                        and x.get("status") in ("已发送", "上传提交中")
                        for x in self.rh_tasks
                    )
                ):
                    QTimer.singleShot(1500, self._dispatch_next_rh_task)
                    continue

            nxt["status"] = "已发送"
            nxt["result_msg"] = "已派发，等待插件启动..."
            if nxt_plat == STORY_PLATFORM_MUSE:
                now_m = time.monotonic()
                self._muse_focus_baton_cid = cid
                self._muse_focus_baton_until = now_m + 5.0
                nxt["_muse_last_progress_at"] = now_m
                if hasattr(self.plugin_server, "cruise_activate_client"):
                    try:
                        self.plugin_server.cruise_activate_client(cid)
                    except Exception:
                        pass
            dispatch_seq = int(nxt.get("_dispatch_seq") or 0) + 1
            nxt["_dispatch_seq"] = dispatch_seq
            prefix = (
                "ms" if nxt_plat == STORY_PLATFORM_MUSE
                else ("px" if nxt_plat == STORY_PLATFORM_PIXVERSE
                      else ("dl" if nxt_plat == STORY_PLATFORM_DOLA else "rh"))
            )
            batch_id = f"{prefix}_{nxt['task_id']}" if dispatch_seq == 1 else f"{prefix}_{nxt['task_id']}__r{dispatch_seq}"
            nxt["batch_id"] = batch_id
            task_payload = {
                k: v for k, v in nxt.items()
                if k not in ("cid", "browser_label", "status", "result_msg", "batch_id") and not str(k).startswith("_")
            }
            # 故事视频由桌面端统一执行「关闭原浏览器→重开同一浏览器→重试1次」，禁用页内低成功率原窗重发
            task_payload["max_attempts"] = 1
            lock_key = self._story_submit_lock_key(nxt_plat, cid)
            self._story_submitting_batches[lock_key] = batch_id
            # Muse 弱网多图上传+发送确认+自动重试需要更宽裕的初始提交看门狗窗口（同时上传心跳会实时续期）
            self._story_submit_deadlines[lock_key] = time.monotonic() + (360.0 if nxt_plat == STORY_PLATFORM_MUSE else 240.0)
            req = self.plugin_server.send_rpc_action(
                cid,
                "run_tasks",
                {"platform": nxt_plat, "batch_id": batch_id, "tasks": [task_payload], "clear_existing": True},
            )
            if not req:
                self._story_submitting_batches.pop(lock_key, None)
                self._story_submit_deadlines.pop(lock_key, None)
                if self._handle_story_task_failure_in_wave(
                    [nxt], cid or "", reason="发送 RPC 指令失败", is_browser_issue=False, check_done=False
                ):
                    continue
                nxt["status"] = "失败"
                nxt["result_msg"] = "发送 RPC 指令失败"
                continue

            dispatched_any = True
            self._log_rh(
                f"📨 [串行派发 {idx + 1}/{total}] [{nxt['segment_name']}]"
                f"（{nxt['duration']}s / {len(nxt.get('images') or [])}图）→ {nxt['browser_label']}（发送成功后自动派发下一个）"
            )

        if dispatched_any or self._story_submitting_batches:
            self._reschedule_submit_watchdog()
        else:
            self._rh_submit_watchdog.stop()
        self._refresh_rh_clients()
        self._check_rh_all_done()

    def _release_submit_lock_and_advance(self, batch_id: str, delay_ms: int = 800):
        t_ref = next((x for x in self.rh_tasks if x.get("batch_id") == batch_id), None)
        if t_ref and normalize_story_platform(t_ref.get("platform")) == STORY_PLATFORM_MUSE:
            self._release_muse_focus_baton(str(t_ref.get("cid") or ""), trigger_next=False)
        self._clear_submitting_batch_by_id(batch_id)
        if self.rh_running:
            QTimer.singleShot(delay_ms, self._dispatch_next_rh_task)

    def _on_rh_submit_watchdog_timeout(self):
        if not self._story_submitting_batches:
            return
        now_m = time.monotonic()
        expired = [
            (plat, bid) for plat, bid in list(self._story_submitting_batches.items())
            if float(self._story_submit_deadlines.get(plat, 0.0)) <= now_m + 0.5
        ]
        # 兼容直接调用看门狗回调的单测场景：若尚无到期项，则取最早的一个提交批次超时放行
        if not expired:
            earliest_plat = min(
                self._story_submitting_batches.keys(),
                key=lambda p: float(self._story_submit_deadlines.get(p, 0.0)),
            )
            expired = [(earliest_plat, self._story_submitting_batches[earliest_plat])]

        for plat, bid in expired:
            self._story_submitting_batches.pop(plat, None)
            self._story_submit_deadlines.pop(plat, None)
            t = next((x for x in self.rh_tasks if x.get("batch_id") == bid), None)
            seg = (t or {}).get("segment_name") or bid
            if t and t.get("status") in ("已发送", "上传提交中"):
                t_cid = str(t.get("cid") or "")
                self._log_rh(f"⏱️ [{seg}] 提交阶段超时未返回发送确认，触发关窗重开重试并放行下一个任务")
                if not self._handle_story_task_failure_in_wave(
                    [t], t_cid, reason="提交阶段超时未返回发送确认", is_browser_issue=False, check_done=True
                ):
                    t["status"] = "失败"
                    t["result_msg"] = "提交阶段超时未返回发送确认"
                    self._check_rh_all_done()
            else:
                self._log_rh(f"⏱️ [{seg}] 提交阶段超时未返回发送确认，自动放行下一个任务（当前任务仍在后台等待结果）")
        self._reschedule_submit_watchdog()
        if self.rh_running:
            self._dispatch_next_rh_task()

    def _on_rh_rpc_response(self, payload: dict):
        msg = payload.get("message") or {}
        action = msg.get("action")
        data = msg.get("data") or {}

        if action == "get_points_response":
            plat = str(msg.get("platform") or data.get("platform") or "").strip().lower()
            if plat == "runninghub":
                cid_r = str(payload.get("client_id") or msg.get("client_id") or data.get("client_id") or "")
                fq = msg.get("free_quota_available") if "free_quota_available" in msg else data.get("free_quota_available")
                info_r = self.plugin_server.get_client(cid_r) if (self.plugin_server and cid_r) else None
                iid_r = str((info_r or {}).get("instance_id") or msg.get("instance_id") or "")
                if fq is True:
                    if cid_r:
                        self._rh_used_cids.discard(cid_r)
                        self._rh_not_logged_in_cids.discard(cid_r)
                    if iid_r:
                        self._rh_used_cids.discard(iid_r)
                        self._rh_not_logged_in_cids.discard(iid_r)
                    bm_model = self._get_bm_model()
                    if bm_model and callable(getattr(bm_model, "record_rh_status_today", None)):
                        try:
                            target_ref = info_r or {"client_id": cid_r, "instance_id": iid_r}
                            bm_model.record_rh_status_today(target_ref, "available", force=True)
                        except Exception:
                            pass
                self._schedule_rh_refresh()
            elif plat == "pixverse":
                cid_r = str(payload.get("client_id") or msg.get("client_id") or data.get("client_id") or "")
                info_r = self.plugin_server.get_client(cid_r) if (self.plugin_server and cid_r) else None
                iid_r = str((info_r or {}).get("instance_id") or msg.get("instance_id") or data.get("instance_id") or "")
                logged_val = msg.get("logged_in") if "logged_in" in msg else data.get("logged_in")
                fq = msg.get("free_quota_available") if "free_quota_available" in msg else data.get("free_quota_available")
                rem_raw = data.get("remaining_points") if "remaining_points" in data else msg.get("remaining_points")
                rem_pts = int(rem_raw) if isinstance(rem_raw, (int, float)) else None
                target_ref = info_r or {"client_id": cid_r, "instance_id": iid_r}
                bm_model = self._get_bm_model()
                if logged_val is False:
                    reason = str(msg.get("login_reason") or data.get("login_reason") or "PixVerse 页面未登录")
                    self._mark_client_not_logged_in(cid_r, reason=reason)
                else:
                    if cid_r:
                        self._pixverse_not_logged_in_cids.discard(cid_r)
                    if iid_r:
                        self._pixverse_not_logged_in_cids.discard(iid_r)
                    if bm_model and callable(getattr(bm_model, "clear_pixverse_not_logged_in", None)):
                        try:
                            bm_model.clear_pixverse_not_logged_in(target_ref)
                        except Exception:
                            pass
                    qv_r = msg.get("quota_verified") if "quota_verified" in msg else data.get("quota_verified")
                    pts_low_verified = (
                        qv_r is True
                        and rem_pts is not None
                        and rem_pts < 30
                        and not (msg.get("daily_claimed") is False)
                    )
                    if (fq is False and qv_r is True) or pts_low_verified:
                        self._mark_client_quota_used(cid_r, force=True)
                    elif fq is True or (rem_pts is not None and rem_pts >= 30 and qv_r is True) or (
                        qv_r is not True
                        and not ({cid_r, iid_r} & set(getattr(self, "_pixverse_submitted_ids", set()) or set()))
                    ):
                        if cid_r:
                            self._pixverse_used_cids.discard(cid_r)
                        if iid_r:
                            self._pixverse_used_cids.discard(iid_r)
                        if bm_model and callable(getattr(bm_model, "record_pixverse_status_today", None)):
                            try:
                                bm_model.record_pixverse_status_today(target_ref, "available", points=rem_pts, force=True)
                            except Exception:
                                pass
                self._schedule_rh_refresh()
            elif plat == "dola":
                cid_r = str(payload.get("client_id") or msg.get("client_id") or data.get("client_id") or "")
                info_r = self.plugin_server.get_client(cid_r) if (self.plugin_server and cid_r) else None
                iid_r = str((info_r or {}).get("instance_id") or msg.get("instance_id") or data.get("instance_id") or "")
                logged_val = msg.get("logged_in") if "logged_in" in msg else data.get("logged_in")
                dola_cd = msg.get("dola_cooldown") if "dola_cooldown" in msg else data.get("dola_cooldown")
                target_ref = info_r or {"client_id": cid_r, "instance_id": iid_r}
                bm_model = self._get_bm_model()
                if logged_val is False:
                    reason = str(msg.get("login_reason") or data.get("login_reason") or "Dola 页面未登录")
                    self._mark_client_not_logged_in(cid_r, reason=reason)
                else:
                    if cid_r:
                        self._dola_not_logged_in_cids.discard(cid_r)
                    if iid_r:
                        self._dola_not_logged_in_cids.discard(iid_r)
                    if bm_model and callable(getattr(bm_model, "clear_dola_not_logged_in", None)):
                        try:
                            bm_model.clear_dola_not_logged_in(target_ref)
                        except Exception:
                            pass
                    if dola_cd is True:
                        self._mark_client_quota_used(cid_r, force=True)
                self._schedule_rh_refresh()
            elif plat == "muse":
                cid_r = str(payload.get("client_id") or msg.get("client_id") or data.get("client_id") or "")
                info_r = self.plugin_server.get_client(cid_r) if (self.plugin_server and cid_r) else None
                iid_r = str((info_r or {}).get("instance_id") or msg.get("instance_id") or data.get("instance_id") or "")
                logged_val = msg.get("logged_in") if "logged_in" in msg else data.get("logged_in")
                muse_cd = msg.get("muse_cooldown") if "muse_cooldown" in msg else data.get("muse_cooldown")
                muse_cd_until = msg.get("muse_cooldown_until") if "muse_cooldown_until" in msg else data.get("muse_cooldown_until")
                muse_cd_reason = msg.get("muse_cooldown_reason") if "muse_cooldown_reason" in msg else data.get("muse_cooldown_reason")
                target_ref = info_r or {"client_id": cid_r, "instance_id": iid_r}
                bm_model = self._get_bm_model()
                if logged_val is False:
                    reason = str(msg.get("login_reason") or data.get("login_reason") or "Muse 页面未登录")
                    self._mark_client_not_logged_in(cid_r, reason=reason)
                    if (
                        self.rh_running
                        and self._is_story_rolling_platform(STORY_PLATFORM_MUSE)
                        and cid_r
                        and cid_r not in self._story_retired_cids
                        and cid_r not in self._story_rolling_closing_cids
                    ):
                        has_gen = any(
                            x.get("cid") == cid_r
                            and normalize_story_platform(x.get("platform")) == STORY_PLATFORM_MUSE
                            and x.get("status") in ("上传提交中", "上传参考图中", "生成中", "下载中")
                            for x in self.rh_tasks
                        )
                        if not has_gen:
                            rq_m = self._story_rolling_retry_tasks.setdefault(STORY_PLATFORM_MUSE, [])
                            rq_keys = {self._story_task_key(x) for x in rq_m if self._story_task_key(x)}
                            for x in self.rh_tasks:
                                if (
                                    x.get("cid") == cid_r
                                    and normalize_story_platform(x.get("platform")) == STORY_PLATFORM_MUSE
                                    and x.get("status") in ("待发送", "已发送")
                                ):
                                    tid_x = self._story_task_key(x)
                                    x["_rolling_retry_waiting"] = True
                                    x["status"] = "换号重试..."
                                    x["cid"] = ""
                                    x["iid"] = ""
                                    x["batch_id"] = ""
                                    x["browser_label"] = "🔄 等待新浏览器..."
                                    x["result_msg"] = f"Muse 未登录（{reason}），已自动关闭并切换下一可用账号"
                                    if not tid_x or tid_x not in rq_keys:
                                        rq_m.append(x)
                                        if tid_x:
                                            rq_keys.add(tid_x)
                            self._retire_story_rolling_client(
                                STORY_PLATFORM_MUSE,
                                cid_r,
                                reason=f"Muse 未登录（{reason}）",
                                close_browser=True,
                            )
                else:
                    if cid_r:
                        self._muse_not_logged_in_cids.discard(cid_r)
                    if iid_r:
                        self._muse_not_logged_in_cids.discard(iid_r)
                    if bm_model and callable(getattr(bm_model, "clear_muse_not_logged_in", None)):
                        try:
                            bm_model.clear_muse_not_logged_in(target_ref)
                        except Exception:
                            pass
                    if muse_cd is True:
                        self._mark_client_quota_used(
                            cid_r,
                            until_ts=float(muse_cd_until or 0.0),
                            reason=str(muse_cd_reason or "Muse 视频额度已用完"),
                            force=True,
                        )
                        if (
                            self.rh_running
                            and self._is_story_rolling_platform(STORY_PLATFORM_MUSE)
                            and cid_r
                            and cid_r not in self._story_retired_cids
                            and cid_r not in self._story_rolling_closing_cids
                        ):
                            has_gen = any(
                                x.get("cid") == cid_r
                                and normalize_story_platform(x.get("platform")) == STORY_PLATFORM_MUSE
                                and x.get("status") in ("上传提交中", "上传参考图中", "生成中", "下载中")
                                for x in self.rh_tasks
                            )
                            if not has_gen:
                                rq_m = self._story_rolling_retry_tasks.setdefault(STORY_PLATFORM_MUSE, [])
                                rq_keys = {self._story_task_key(x) for x in rq_m if self._story_task_key(x)}
                                for x in self.rh_tasks:
                                    if (
                                        x.get("cid") == cid_r
                                        and normalize_story_platform(x.get("platform")) == STORY_PLATFORM_MUSE
                                        and x.get("status") in ("待发送", "已发送")
                                    ):
                                        tid_x = self._story_task_key(x)
                                        x["_rolling_retry_waiting"] = True
                                        x["status"] = "换号重试..."
                                        x["cid"] = ""
                                        x["iid"] = ""
                                        x["batch_id"] = ""
                                        x["browser_label"] = "🔄 等待新浏览器..."
                                        x["result_msg"] = f"Muse 账号已达上限冷却，已自动关闭并切换下一可用账号"
                                        if not tid_x or tid_x not in rq_keys:
                                            rq_m.append(x)
                                            if tid_x:
                                                rq_keys.add(tid_x)
                                self._retire_story_rolling_client(
                                    STORY_PLATFORM_MUSE,
                                    cid_r,
                                    reason=str(muse_cd_reason or "Muse 7天/视频额度已用完"),
                                    close_browser=True,
                                )
                self._schedule_rh_refresh()
            return

        if action == "upload_images_response":
            up_id = str(data.get("upload_id") or "")
            up_info = self._story_flow_pending_uploads.pop(up_id, None)
            if not up_info:
                return
            cid = up_info["cid"]
            cid_tasks = up_info["tasks"]
            if up_info.get("clear_before_upload"):
                self._story_rolling_cleaned_cids.add(cid)
                self._story_force_clean_cids.discard(cid)
            if self._story_flow_active_upload_cid == cid:
                self._story_flow_active_upload_cid = ""
            lbl = (cid_tasks[0].get("browser_label") if cid_tasks else "") or cid
            agent_info = data.get("agent_info") or {}
            clear_info = data.get("clear_info") or {}
            if agent_info.get("wasOn") or clear_info.get("agentWasOn"):
                if agent_info.get("closed") or clear_info.get("agentClosed"):
                    self._log_rh(f"🤖 [{lbl}] 检测到「Flow 智能体」已开启，已自动关闭恢复常规模式")
                else:
                    self._log_rh(f"⚠️ [{lbl}] 检测到「Flow 智能体」已开启但未能自动关闭")
            if clear_info:
                c_before = clear_info.get("before", 0)
                c_after = clear_info.get("after", 0)
                try:
                    c_before_i = int(c_before or 0)
                except Exception:
                    c_before_i = 0
                if c_before_i > 0:
                    if clear_info.get("success"):
                        self._log_rh(f"🧹 [{lbl}] 上传前已清空页面原有媒体（{c_before} → {c_after}）")
                    else:
                        self._log_rh(f"⚠️ [{lbl}] 上传前清空页面媒体未生效（{c_before} → {c_after}）")
            if msg.get("success"):
                self._log_rh(f"✅ Flow 参考图上传成功，正在派发 {len(cid_tasks)} 条生成任务")
                self._dispatch_flow_tasks_for_cid(cid, cid_tasks)
            else:
                err_txt = msg.get("error") or str((data.get("errors") or {})) or "上传参考图失败"
                self._log_rh(f"❌ Flow 浏览器 {cid} 上传参考图失败：{err_txt}")
                if not self._handle_story_task_failure_in_wave(
                    cid_tasks, cid, reason=err_txt, is_browser_issue=False, check_done=True
                ):
                    for t in cid_tasks:
                        t["status"] = "失败"
                        t["result_msg"] = err_txt
                    self._refresh_rh_clients()
                    self._check_rh_all_done()
            if self.rh_running:
                QTimer.singleShot(250, self._pump_next_story_flow_upload)
            return

        if action != "run_tasks_response":
            return
        batch_id = str(data.get("batch_id") or "")
        if batch_id.startswith("story_flow_"):
            matched = [x for x in self.rh_tasks if x.get("batch_id") == batch_id]
            if not matched:
                return
            if msg.get("success"):
                for t in matched:
                    if t.get("status") in ("待发送", "已发送"):
                        t["status"] = "生成中"
                        m_lbl = flow_mode_short_label(t.get("mode"))
                        t["result_msg"] = f"Flow {m_lbl}生成中..."
                self._log_rh(f"🌊 [{matched[0].get('browser_label') or ''}] Flow 插件已开始顺序执行 {len(matched)} 条分镜")
            else:
                err_txt = msg.get("error") or "启动失败"
                matched_cid = str(payload.get("client_id") or matched[0].get("cid") or "")
                self._log_rh(f"❌ Flow 批次 {batch_id} 启动失败：{err_txt}")
                if self._handle_story_task_failure_in_wave(
                    matched, matched_cid, reason=err_txt, is_browser_issue=False, check_done=True
                ):
                    return
                for t in matched:
                    t["status"] = "失败"
                    t["result_msg"] = err_txt
            self._refresh_rh_clients()
            self._check_rh_all_done()
            return

        if not batch_id.startswith(("rh_", "px_", "dl_", "ms_")):
            return
        t = next((x for x in self.rh_tasks if x.get("batch_id") == batch_id), None)
        if not t:
            return
        t_plat = normalize_story_platform(
            t.get("platform")
            or ("muse" if batch_id.startswith("ms_") else ("pixverse" if batch_id.startswith("px_") else ("dola" if batch_id.startswith("dl_") else "runninghub")))
        )
        plat_lbl = {
            STORY_PLATFORM_MUSE: "Muse",
            STORY_PLATFORM_PIXVERSE: "PixVerse",
            STORY_PLATFORM_DOLA: "Dola",
        }.get(t_plat, "RunningHub")
        if msg.get("success"):
            t["status"] = "上传提交中"
            t["result_msg"] = f"{plat_lbl} 插件已启动，正在选模型并上传图片..."
            self._log_rh(f"📤 {t['browser_label']} 开始在 {plat_lbl} 上传与提交 [{t['segment_name']}]")
        else:
            err_code_r = str(msg.get("error_code") or data.get("error_code") or "").strip().upper()
            is_not_logged = (
                msg.get("logged_in") is False
                or data.get("logged_in") is False
                or err_code_r == "NOT_LOGGED_IN"
            )
            t_cid = str(t.get("cid") or payload.get("client_id") or "")
            if is_not_logged:
                reason = str(msg.get("login_reason") or data.get("login_reason") or msg.get("error") or f"{plat_lbl} 页面未登录")
                self._mark_client_not_logged_in(t_cid, reason=reason)
                self._log_rh(f"🔒 [{t['segment_name']}] {t['browser_label']} 未登录 {plat_lbl}，已直接跳过并在浏览器管理标注未登录")
                self._release_submit_lock_and_advance(batch_id, delay_ms=300)
                if t_plat == STORY_PLATFORM_MUSE and not self.rh_wave_active:
                    self._failover_manual_muse_tasks(t_cid, current_task=t, reason=reason, is_not_logged_in=True)
                    self._refresh_rh_clients()
                    self._check_rh_all_done()
                    return
                if not self._handle_story_task_failure_in_wave(
                    [t], t_cid, reason=f"{plat_lbl} 未登录（{reason}）", is_browser_issue=True, check_done=True
                ):
                    t["status"] = "跳过(未登录)"
                    t["result_msg"] = msg.get("error") or f"{plat_lbl} 未登录（{reason}），已跳过该浏览器"
                    self._check_rh_all_done()
            elif err_code_r == "QUOTA_EXHAUSTED":
                err_txt = msg.get("error") or f"{plat_lbl} 额度不足或冷却中"
                self._mark_client_quota_used(t_cid, force=True)
                self._log_rh(f"⛔ [{t['segment_name']}] {t['browser_label']} {plat_lbl} 额度不足，已标记耗尽并切换账号：{err_txt}")
                self._release_submit_lock_and_advance(batch_id, delay_ms=400)
                if not self._handle_story_task_failure_in_wave(
                    [t], t_cid, reason=err_txt, is_browser_issue=True, is_quota_exhausted=True, check_done=True
                ):
                    t["status"] = "失败"
                    t["result_msg"] = err_txt
                    self._check_rh_all_done()
            else:
                err_txt = msg.get("error") or "启动失败"
                if t_plat == STORY_PLATFORM_MUSE and "正在执行上一条任务" in err_txt:
                    self._release_submit_lock_and_advance(batch_id, delay_ms=2500)
                    if self._is_story_rolling_platform(STORY_PLATFORM_MUSE) and self._is_muse_profile_busy(t_cid, exclude_task=t):
                        # 该浏览器已有另一条视频正在生成：绝不关闭该浏览器，把本条多余任务退回待派池交由其他账号接手！
                        t.pop("_failover_pending", None)
                        t.pop("_reopen_retry_pending", None)
                        t.pop("_profile_id", None)
                        t["_rolling_retry_waiting"] = True
                        t["status"] = "换号重试..."
                        t["cid"] = ""
                        t["iid"] = ""
                        t["batch_id"] = ""
                        t["browser_label"] = "🔄 等待空闲 Muse 浏览器..."
                        t["result_msg"] = "原 Muse 浏览器正忙于生成另一条视频，已退回队列由其他空闲账号执行（绝不中断原任务）"
                        retry_q = self._story_rolling_retry_tasks.setdefault(STORY_PLATFORM_MUSE, [])
                        if not any(x is t for x in retry_q):
                            retry_q.append(t)
                        self._log_rh(f"🛡️ [{t['segment_name']}] {t['browser_label']} 原浏览器正忙，已退回任务池保护在跑视频不被关闭")
                    else:
                        t["status"] = "待发送"
                        t["batch_id"] = ""
                        t["result_msg"] = "Muse 浏览器正在收尾上一条任务，3 秒后自动重派..."
                        self._log_rh(f"⏳ [{t['segment_name']}] Muse 浏览器正忙，3 秒后自动重试派发（不关窗）")
                        QTimer.singleShot(3000, self._dispatch_next_rh_task)
                    self._refresh_rh_clients()
                    return
                self._log_rh(f"❌ [{t['segment_name']}] {plat_lbl} 启动失败：{err_txt}")
                self._release_submit_lock_and_advance(batch_id, delay_ms=500)
                if not self._handle_story_task_failure_in_wave(
                    [t], t_cid, reason=err_txt, is_browser_issue=False, check_done=True
                ):
                    t["status"] = "失败"
                    t["result_msg"] = err_txt
                    self._check_rh_all_done()
        self._refresh_rh_clients()

    def _on_rh_hosted_event(self, payload: dict):
        msg = payload.get("message") or {}
        ev_type = payload.get("type")
        cid = str(payload.get("client_id") or "")
        batch_id = str(msg.get("batch_id") or "")

        if ev_type == "manual_download_request":
            req_id = str(msg.get("request_id") or "")
            vurl = str(msg.get("video_url") or msg.get("url") or "").strip()
            task_id = str(msg.get("task_id") or "").strip()
            target_video_path = str(msg.get("target_video_path") or "").strip()
            project_name = str(msg.get("project_name") or "").strip()
            video_filename = str(msg.get("video_filename") or "").strip()
            download_path = str(msg.get("download_path") or "").strip()

            t = next(
                (
                    x for x in self.rh_tasks
                    if (batch_id and x.get("batch_id") == batch_id)
                    or (task_id and x.get("task_id") == task_id)
                ),
                None,
            )

            target_path = None
            if t and t.get("target_video_path"):
                target_path = Path(t["target_video_path"])
            elif target_video_path and target_video_path.lower().endswith(".mp4"):
                target_path = Path(target_video_path)
            elif project_name:
                safe_proj_req = sanitize_filename_part(project_name)
                matched_proj = next(
                    (
                        p for p in (self.projects or [])
                        if p.get("name") == project_name or sanitize_filename_part(p.get("name") or "") == safe_proj_req
                    ),
                    None,
                )
                if matched_proj and matched_proj.get("dir"):
                    fname = sanitize_filename_part(video_filename or (Path(download_path).name if download_path else "video.mp4"))
                    if not fname.lower().endswith(".mp4"):
                        fname = f"{fname}.mp4"
                    target_path = Path(matched_proj["dir"]) / "videos" / fname

            can_accept = bool(
                vurl.startswith(("http://", "https://"))
                and target_path is not None
                and str(target_path).strip().lower().endswith(".mp4")
            )
            if self.plugin_server and cid and self.plugin_server.get_client(cid):
                self.plugin_server.send_rpc_action(
                    cid,
                    "manual_download_ack",
                    {
                        "request_id": req_id,
                        "accepted": can_accept,
                        "target_path": str(target_path) if can_accept else "",
                    },
                )
            if not can_accept:
                self._log_rh(f"⚠️ 收到插件手动下载请求，但缺少直链或本地项目目标路径：{video_filename or task_id}")
                return

            if t is not None:
                t["_browser_dl_fallback"] = False
                if t.get("status") != "下载中":
                    t["status"] = "待下载"
                self._handle_rh_task_success(t, vurl, "手动触发桌面端下载")
            else:
                import uuid as _uuid
                dl_key = task_id or f"rh_man_{req_id or _uuid.uuid4().hex[:8]}"
                resolved_fname = video_filename or target_path.name
                self._rh_manual_dl_meta[dl_key] = {
                    "cid": cid,
                    "task_id": task_id or dl_key,
                    "video_url": vurl,
                    "download_path": download_path,
                    "video_filename": resolved_fname,
                    "target_path": str(target_path),
                }
                self._log_rh(f"⬇️ [{resolved_fname}] 收到插件手动触发，正在桌面端分段下载到 {target_path.name}...")
                th = StoryVideoDownloadThread(dl_key, vurl, target_path, self)
                self.rh_active_threads.append(th)
                th.progress_signal.connect(self._on_story_download_progress)
                th.finished_signal.connect(self._on_story_download_finished)
                th.finished.connect(lambda thread_ref=th: self._cleanup_dl_thread(thread_ref))
                th.start()
            self._refresh_rh_clients()
            return

        if batch_id.startswith("story_flow_"):
            batch_tasks = [x for x in self.rh_tasks if x.get("batch_id") == batch_id]
            if not batch_tasks:
                return
            if ev_type == "hosted_task_status":
                tid = str(msg.get("task_id") or "").strip()
                row_idx = msg.get("row")
                t = next((x for x in batch_tasks if tid and x.get("task_id") == tid), None)
                if t is None and isinstance(row_idx, int) and 0 <= row_idx < len(batch_tasks):
                    t = batch_tasks[row_idx]
                if t is None:
                    return
                st = msg.get("status")
                if st == "success":
                    self._adopt_single_story_flow_task(t, retry_left=4)
                elif st == "failed":
                    err_msg = msg.get("message") or "Flow 生成或下载失败"
                    t_cid = str(t.get("cid") or cid or "")
                    self._log_rh(f"❌ [🌊 Flow] [{t['segment_name']}] {err_msg}")
                    if not self._handle_story_task_failure_in_wave(
                        [t], t_cid, reason=err_msg, is_browser_issue=False, check_done=True
                    ):
                        t["status"] = "失败"
                        t["result_msg"] = err_msg
                        self._refresh_rh_clients()
                        self._check_rh_all_done()
                return

            # hosted_batch_finished for story_flow_
            results = msg.get("results") or []
            batch_failed = []
            batch_reasons = []
            terminal_flow_sts = (
                "完成", "下载中", "失败", "换号重试...", "关窗重开重试...", "等待关窗重开...",
            ) + STORY_SKIPPED_STATUSES
            for i, r0 in enumerate(results):
                tid = str(r0.get("task_id") or "").strip()
                t = next((x for x in batch_tasks if tid and x.get("task_id") == tid), None)
                if t is None and i < len(batch_tasks):
                    t = batch_tasks[i]
                if t is None:
                    continue
                if r0.get("status") == "success":
                    if t.get("status") not in ("完成", "下载中"):
                        self._adopt_single_story_flow_task(t, retry_left=4)
                elif t.get("status") not in terminal_flow_sts and not t.get("_failover_pending") and not t.get("_reopen_retry_pending"):
                    r_msg = r0.get("message") or "Flow 生成未完成"
                    t["result_msg"] = r_msg
                    batch_failed.append(t)
                    batch_reasons.append(r_msg)
            for t in batch_tasks:
                if (
                    t.get("status") not in terminal_flow_sts
                    and not t.get("_failover_pending")
                    and not t.get("_reopen_retry_pending")
                    and t not in batch_failed
                ):
                    t["result_msg"] = "Flow 批次结束时未返回成功"
                    batch_failed.append(t)
                    batch_reasons.append(t["result_msg"])
            if batch_failed:
                fail_cid = str(cid or batch_failed[0].get("cid") or "")
                fail_why = batch_reasons[0] if batch_reasons else "Flow 批次未返回成功"
                if not self._handle_story_task_failure_in_wave(
                    batch_failed, fail_cid, reason=fail_why, is_browser_issue=False, check_done=True
                ):
                    for t in batch_failed:
                        t["status"] = "失败"
                    self._refresh_rh_clients()
                    self._check_rh_all_done()
                return
            self._refresh_rh_clients()
            self._check_rh_all_done()
            return

        if not batch_id.startswith(("rh_", "px_", "dl_", "ms_")) and str(msg.get("platform") or "").lower() not in ("runninghub", "pixverse", "dola", "muse"):
            return
        t = next((x for x in self.rh_tasks if x.get("batch_id") == batch_id), None)
        if not t and msg.get("task_id"):
            t = next((x for x in self.rh_tasks if x.get("task_id") == msg.get("task_id")), None)
        if not t:
            if (
                ev_type == "hosted_task_status"
                and msg.get("manual_fallback") is True
                and msg.get("status") == "success"
                and str(msg.get("platform") or "").lower() == "muse"
            ):
                saved_p = str(msg.get("saved_path") or msg.get("target_video_path") or msg.get("download_path") or "").strip()
                pdir_m = str(msg.get("project_dir") or "").strip()
                if not pdir_m and saved_p:
                    sp = Path(saved_p)
                    if sp.parent.name.lower() == "videos":
                        pdir_m = str(sp.parent.parent)
                seg_m = str(msg.get("segment_name") or "").strip()
                pname_m = str(msg.get("project_name") or "").strip()
                fname_m = str(msg.get("video_filename") or (Path(saved_p).name if saved_p else seg_m) or "muse_video.mp4")
                synth = {
                    "task_id": str(msg.get("task_id") or ""),
                    "project_dir": pdir_m,
                    "project_name": pname_m,
                    "segment_name": seg_m,
                    "video_filename": fname_m,
                    "target_video_path": saved_p,
                }
                if pdir_m and seg_m:
                    try:
                        mark_project_segment_reworked(pdir_m, seg_m, pname_m)
                    except Exception:
                        pass
                    if hasattr(self, "review_widget") and self.review_widget is not None:
                        try:
                            self.review_widget.notify_external_segment_reworked(pdir_m, seg_m)
                        except Exception:
                            pass
                self._mark_story_task_completed_lightweight(synth, saved_p)
                if self.get_story_root_dir():
                    self.reload_story_projects(from_watcher=True)
                self._log_rh(f"✅ [🎨 Muse · 手动归位] [{fname_m}] 软件重启后已同步标记完成：{saved_p}")
            return
        t_plat = normalize_story_platform(t.get("platform") or msg.get("platform") or (
            STORY_PLATFORM_MUSE if batch_id.startswith("ms_")
            else (STORY_PLATFORM_PIXVERSE if batch_id.startswith("px_")
                  else (STORY_PLATFORM_DOLA if batch_id.startswith("dl_") else STORY_PLATFORM_RUNNINGHUB))
        ))

        if ev_type == "hosted_task_status":
            st = msg.get("status")
            vurl = str(msg.get("video_url") or msg.get("url") or "").strip()
            if st == "running" and t_plat == STORY_PLATFORM_MUSE:
                phase = str(msg.get("phase") or "").strip().lower()
                t_cid_m = str(t.get("cid") or cid or "")
                t["_muse_last_progress_at"] = time.monotonic()
                lock_key = self._story_submit_lock_key(STORY_PLATFORM_MUSE, t_cid_m)
                if phase in ("accepted", "uploading", "sending", "retrying"):
                    t["status"] = "上传提交中"
                    # 弱网活跃上传/等待发送确认/重试期间持续给本浏览器独立提交看门狗续期，绝不误杀正常慢上传！
                    for k_cand in (lock_key, STORY_PLATFORM_MUSE):
                        if self._story_submitting_batches.get(k_cand) == batch_id:
                            new_dl = time.monotonic() + 240.0
                            if new_dl > float(self._story_submit_deadlines.get(k_cand, 0.0)):
                                self._story_submit_deadlines[k_cand] = new_dl
                                self._reschedule_submit_watchdog()
                elif phase == "reloading":
                    # 插件自动刷新 /thread/new 自救期间保持软重连态，避免被误判为断线关窗
                    t["status"] = "生成中"
                    t["_muse_nav_wait_until"] = time.monotonic() + 45.0
                    self._release_muse_focus_baton(t_cid_m, trigger_next=True)
                elif phase in ("observing", "nudging"):
                    t["status"] = "观察催促中" if phase == "observing" else "补发催促中"
                    if msg.get("thread_url"):
                        t["thread_url"] = str(msg.get("thread_url"))
                    for k_cand in (lock_key, STORY_PLATFORM_MUSE):
                        if self._story_submitting_batches.get(k_cand) == batch_id:
                            new_dl = time.monotonic() + 180.0
                            if new_dl > float(self._story_submit_deadlines.get(k_cand, 0.0)):
                                self._story_submit_deadlines[k_cand] = new_dl
                                self._reschedule_submit_watchdog()
                elif phase == "downloading":
                    t["status"] = "下载中"
                    self._release_muse_focus_baton(t_cid_m, trigger_next=False)
                else:
                    if t.get("status") in ("待发送", "已发送", "上传提交中"):
                        # Muse 已确认发送生效并进入云端生成，释放提交看门狗与聚焦棒并推进下一任务
                        self._release_muse_focus_baton(t_cid_m, trigger_next=True)
                        self._release_submit_lock_and_advance(batch_id, delay_ms=800)
                    t["status"] = "生成中"
                if msg.get("message"):
                    t["result_msg"] = str(msg.get("message"))
                self._refresh_rh_tasks_table()
                return
            if st == "dispatched" and t_plat == STORY_PLATFORM_MUSE:
                self._handle_muse_fast_dispatched(t, msg, batch_id, cid)
                return
            if st == "submitted":
                t["status"] = "生成中"
                t["result_msg"] = msg.get("message") or "已发送成功，云端生成中..."
                self._log_rh(f"✅ [{t['segment_name']}] 已在 {t['browser_label']} 发送成功！正在云端生成，自动推进下一个任务...")
                if t_plat == STORY_PLATFORM_RUNNINGHUB:
                    self._persist_rh_used_today(t.get("cid") or "")
                elif t_plat == STORY_PLATFORM_PIXVERSE:
                    sub_ids = getattr(self, "_pixverse_submitted_ids", None)
                    if sub_ids is None:
                        sub_ids = set()
                        self._pixverse_submitted_ids = sub_ids
                    t_cid_sub = str(t.get("cid") or "")
                    if t_cid_sub:
                        sub_ids.add(t_cid_sub)
                    t_iid_sub = str(t.get("iid") or "")
                    if t_iid_sub:
                        sub_ids.add(t_iid_sub)
                    self._mark_client_quota_used(t.get("cid") or "", force=True)
                self._refresh_rh_clients()
                self._release_submit_lock_and_advance(batch_id, delay_ms=800)
                return
            if st == "generating":
                if t.get("status") in ("已发送", "上传提交中"):
                    t["status"] = "上传提交中"
                t["result_msg"] = msg.get("message") or t.get("result_msg") or ""
            elif st == "success":
                if t_plat == STORY_PLATFORM_MUSE:
                    self._handle_muse_task_success(t, msg, batch_id)
                else:
                    self._handle_rh_task_success(t, vurl, msg.get("message") or "")
                    self._release_submit_lock_and_advance(batch_id, delay_ms=800)
            elif st == "browser_downloaded":
                self._handle_rh_browser_downloaded(t, msg.get("message") or "")
                self._release_submit_lock_and_advance(batch_id, delay_ms=800)
            elif st == "browser_download_failed":
                if t.get("status") != "完成":
                    err_msg = msg.get("message") or "浏览器兜底下载失败，请在插件面板点「⬇️ 手动下载并命名」"
                    t_cid = str(t.get("cid") or cid or "")
                    self._log_rh(f"❌ [{t.get('video_filename') or t['segment_name']}] {err_msg}")
                    if not self._handle_story_task_failure_in_wave(
                        [t], t_cid, reason=err_msg, is_browser_issue=False, check_done=True
                    ):
                        t["status"] = "失败"
                        t["result_msg"] = err_msg
                        self._check_rh_all_done()
            elif st in ("failed", "moderation_blocked"):
                err_code = str(msg.get("error_code") or "").strip().upper()
                err_msg = str(msg.get("message") or ("审核拦截" if st == "moderation_blocked" else "生成失败"))
                is_not_logged = (
                    msg.get("logged_in") is False
                    or err_code == "NOT_LOGGED_IN"
                )
                is_plat_mod = self._is_platform_moderation_error(t_plat, st, err_code, err_msg)
                t_cid = str(t.get("cid") or cid or "")
                if is_not_logged:
                    reason = str(msg.get("login_reason") or msg.get("message") or f"{t_plat} 页面未登录")
                    self._mark_client_not_logged_in(t_cid, reason=reason)
                    self._log_rh(f"🔒 [{t['segment_name']}] {t['browser_label']} 未登录 {t_plat}，已跳过并在浏览器管理标注未登录")
                    self._release_submit_lock_and_advance(batch_id, delay_ms=300)
                    if t_plat == STORY_PLATFORM_MUSE and not self.rh_wave_active:
                        self._failover_manual_muse_tasks(t_cid, current_task=t, reason=reason, is_not_logged_in=True)
                        self._refresh_rh_clients()
                        self._check_rh_all_done()
                        return
                    if not self._handle_story_task_failure_in_wave(
                        [t], t_cid, reason=f"{t_plat} 未登录（{reason}）", is_browser_issue=True, check_done=True
                    ):
                        t["status"] = "跳过(未登录)"
                        t["result_msg"] = msg.get("message") or f"{t_plat} 未登录（{reason}），已跳过该浏览器"
                        self._check_rh_all_done()
                elif err_code == "QUOTA_EXHAUSTED" or msg.get("dola_cooldown") is True or msg.get("quota_exhausted") is True:
                    reset_ts_val = float(msg.get("reset_at_ts") or 0.0)
                    self._mark_client_quota_used(
                        t_cid,
                        project_name=str(t.get("project_name") or ""),
                        segment_name=str(t.get("segment_name") or ""),
                        until_ts=reset_ts_val,
                        reason=err_msg,
                        force=True,
                    )
                    self._log_rh(f"⛔ [{t['segment_name']}] {t['browser_label']} 账号额度已用尽/进入冷却，尝试切换下一账号：{err_msg}")
                    self._release_submit_lock_and_advance(batch_id, delay_ms=400)
                    if t_plat == STORY_PLATFORM_MUSE and not self.rh_wave_active:
                        self._failover_manual_muse_tasks(t_cid, current_task=t, reason=err_msg)
                        self._refresh_rh_clients()
                        self._check_rh_all_done()
                        return
                    if not self._handle_story_task_failure_in_wave(
                        [t], t_cid, reason=err_msg, is_browser_issue=True, is_quota_exhausted=True, check_done=True
                    ):
                        t["status"] = "失败"
                        t["result_msg"] = err_msg
                        self._check_rh_all_done()
                elif is_plat_mod:
                    self._handle_platform_moderation_blocked(t, t_plat, t_cid, batch_id, err_msg)
                    return
                else:
                    self._log_rh(f"❌ [{t['segment_name']}] 提交或生成失败：{err_msg}")
                    self._release_submit_lock_and_advance(batch_id, delay_ms=800)
                    if not self._handle_story_task_failure_in_wave(
                        [t], t_cid, reason=err_msg, is_browser_issue=False, check_done=True
                    ):
                        t["status"] = "失败"
                        t["result_msg"] = err_msg
                        self._check_rh_all_done()
            self._refresh_rh_clients()
            return

        # hosted_batch_finished
        results = msg.get("results") or []
        r0 = results[0] if results else None
        batch_not_logged = (
            msg.get("logged_in") is False
            or str(msg.get("error_code") or "").strip().upper() == "NOT_LOGGED_IN"
            or (isinstance(r0, dict) and (r0.get("logged_in") is False or str(r0.get("error_code") or "").strip().upper() == "NOT_LOGGED_IN"))
        )
        t_cid = str(t.get("cid") or cid or "")
        terminal_rh_sts = (
            "完成", "已快派", "下载中", "跳过(未登录)", "失败", "换号重试...", "关窗重开重试...", "等待关窗重开...",
        ) + STORY_SKIPPED_STATUSES
        if r0 and r0.get("status") == "dispatched" and t_plat == STORY_PLATFORM_MUSE:
            self._handle_muse_fast_dispatched(t, r0, batch_id, cid)
            return
        if r0 and r0.get("status") == "success":
            if t_plat == STORY_PLATFORM_MUSE:
                self._handle_muse_task_success(t, r0, batch_id)
            else:
                self._handle_rh_task_success(t, str(r0.get("video_url") or r0.get("url") or "").strip(), r0.get("message") or "")
        elif (
            t_plat == STORY_PLATFORM_MUSE
            and (msg.get("quota_exhausted") is True or str(msg.get("error_code") or "").upper() == "QUOTA_EXHAUSTED" or (isinstance(r0, dict) and (r0.get("quota_exhausted") is True or str(r0.get("error_code") or "").upper() == "QUOTA_EXHAUSTED")))
            and t.get("status") not in terminal_rh_sts
            and not t.get("_failover_pending")
            and not t.get("_reopen_retry_pending")
        ):
            q_msg = str((r0.get("message") if isinstance(r0, dict) else "") or msg.get("message") or "Muse 视频额度已用完")
            q_reset = float((r0.get("reset_at_ts") if isinstance(r0, dict) else 0) or msg.get("reset_at_ts") or 0.0)
            self._mark_client_quota_used(t_cid, until_ts=q_reset, reason=q_msg, force=True)
            self._release_submit_lock_and_advance(batch_id, delay_ms=400)
            if not self.rh_wave_active:
                self._failover_manual_muse_tasks(t_cid, current_task=t, reason=q_msg)
                self._refresh_rh_clients()
                self._check_rh_all_done()
                return
            if not self._handle_story_task_failure_in_wave(
                [t], t_cid, reason=q_msg, is_browser_issue=True, is_quota_exhausted=True, check_done=True
            ):
                t["status"] = "失败"
                t["result_msg"] = q_msg
                self._refresh_rh_clients()
                self._check_rh_all_done()
            return
        elif batch_not_logged and t.get("status") not in terminal_rh_sts and not t.get("_failover_pending") and not t.get("_reopen_retry_pending"):
            plat_lbl_b = {
                STORY_PLATFORM_MUSE: "Muse",
                STORY_PLATFORM_PIXVERSE: "PixVerse",
                STORY_PLATFORM_DOLA: "Dola",
            }.get(t_plat, "RunningHub")
            reason = str(
                msg.get("login_reason")
                or (r0.get("login_reason") if isinstance(r0, dict) else "")
                or (r0.get("message") if isinstance(r0, dict) else "")
                or f"{plat_lbl_b} 页面未登录"
            )
            self._mark_client_not_logged_in(t_cid, reason=reason)
            self._release_submit_lock_and_advance(batch_id, delay_ms=300)
            if t_plat == STORY_PLATFORM_MUSE and not self.rh_wave_active:
                self._failover_manual_muse_tasks(t_cid, current_task=t, reason=reason, is_not_logged_in=True)
                self._refresh_rh_clients()
                self._check_rh_all_done()
                return
            if not self._handle_story_task_failure_in_wave(
                [t], t_cid, reason=f"{plat_lbl_b} 未登录（{reason}）", is_browser_issue=True, check_done=True
            ):
                t["status"] = "跳过(未登录)"
                t["result_msg"] = (r0.get("message") if isinstance(r0, dict) else "") or f"{plat_lbl_b} 未登录（{reason}），已跳过该浏览器"
                self._refresh_rh_clients()
                self._check_rh_all_done()
            return
        elif (
            t.get("status") not in terminal_rh_sts
            and not t.get("_failover_pending")
            and not t.get("_reopen_retry_pending")
            and isinstance(r0, dict)
            and self._is_platform_moderation_error(
                t_plat,
                str(r0.get("status") or ""),
                str(r0.get("error_code") or msg.get("error_code") or ""),
                str(r0.get("message") or ""),
            )
        ):
            self._handle_platform_moderation_blocked(
                t, t_plat, t_cid, batch_id, str(r0.get("message") or "触发平台内容限制")
            )
            return
        elif t.get("status") not in terminal_rh_sts and not t.get("_failover_pending") and not t.get("_reopen_retry_pending"):
            err_msg = (r0.get("message") if isinstance(r0, dict) else "") or "生成未完成"
            self._release_submit_lock_and_advance(batch_id, delay_ms=800)
            if not self._handle_story_task_failure_in_wave(
                [t], t_cid, reason=err_msg, is_browser_issue=False, check_done=True
            ):
                t["status"] = "失败"
                t["result_msg"] = err_msg
                self._refresh_rh_clients()
                self._check_rh_all_done()
            return

        self._refresh_rh_clients()
        self._release_submit_lock_and_advance(batch_id, delay_ms=300 if batch_not_logged else 800)
        self._check_rh_all_done()

    @staticmethod
    def _is_platform_moderation_error(platform: str, status: str, error_code: str, message: str) -> bool:
        norm = normalize_story_platform(platform)
        if norm not in (STORY_PLATFORM_DOLA, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_MUSE):
            return False
        st_l = str(status or "").strip().lower()
        code_u = str(error_code or "").strip().upper()
        if st_l == "moderation_blocked" or code_u == "MODERATION_BLOCKED":
            return True
        low = f"{st_l} {code_u} {message or ''}".lower()
        return any(
            kw in low
            for kw in (
                "moderation_blocked",
                "content_policy",
                "community guidelines",
                "暂时无法生成",
                "无法生成你要求的内容",
                "请尝试输入其他要求",
                "无法满足",
                "无法为你生成",
                "暂不支持该内容",
                "暂不支持生成",
                "审核拦截",
                "审核未通过",
                "内容安全",
                "平台限制",
                "提示词受限",
                "违规",
                "风控",
                "violat",
                "sensitive",
                "cannot fulfill",
                "unable to generate",
                "cannot generate",
            )
        )

    def _resolve_project_dir_for_task(self, task: dict) -> Path | None:
        if not isinstance(task, dict):
            return None
        pdir = str(task.get("project_dir") or "").strip()
        if pdir and Path(pdir).is_dir():
            return Path(pdir)
        pname = str(task.get("project_name") or "").strip()
        if pname:
            for p in (self.projects or []):
                if str(p.get("name") or "").strip() == pname and p.get("dir") and Path(p["dir"]).is_dir():
                    return Path(p["dir"])
        tvp = str(task.get("target_video_path") or "").strip()
        if tvp:
            cand = Path(tvp).parent.parent
            if cand.is_dir():
                return cand
        return None

    def _record_segment_platform_restriction(self, task: dict, platform: str, raw_reason: str) -> bool:
        """将平台内容限制（提示词受限）持久化回写至故事分镜 edit_notes.json，供审核视图与 AI 返修直接读取。"""
        proj_dir = self._resolve_project_dir_for_task(task)
        seg_name = str(task.get("segment_name") or "").strip()
        if not proj_dir or not seg_name:
            return False
        norm_p = normalize_story_platform(platform)
        plat_cn = {
            STORY_PLATFORM_MUSE: "Muse 智能体",
            STORY_PLATFORM_DOLA: "Dola Seedance 2.0",
            STORY_PLATFORM_PIXVERSE: "PixVerse V6",
        }.get(norm_p, norm_p)
        clean_reason = " ".join(str(raw_reason or "触发平台内容安全限制").split())[:220]
        header = f"[平台限制 · {plat_cn}]"
        entry_text = (
            f"{header} 触发平台内容限制（提示词/参考图/画面未通过安全检查，未消耗账号额度；平台回复：{clean_reason}）。"
            "建议：点击「🛡️ AI合规改词改图」自动温和改写提示词并检查替换高风险参考图，或手动编辑提示词与下方参考图后点击「✅ 保存并解除受限」重跑。"
        )
        try:
            self._ignore_fs_until = time.monotonic() + 3.5
            pname = str(task.get("project_name") or proj_dir.name)
            notes = load_project_edit_notes(proj_dir, pname)
            existing = get_segment_note_state(notes, seg_name)
            seg_rec_raw = (notes.get("segments") or {}).get(seg_name) or {}
            prev_block_cnt = int(seg_rec_raw.get("platform_block_count") or 0)
            block_cnt = prev_block_cnt + 1
            if block_cnt >= 3:
                esc_prefix = (
                    f"【第 {block_cnt} 次拦截 · 启动 L3 最小幅度合规弱化兜底！保住前后分镜因果，剥离硬红线高危交互确保稳态过审】"
                )
            elif block_cnt == 2:
                esc_prefix = (
                    "【第 2 次拦截 · 启动 L2 电影借位与反应镜头重写！仍保持原剧情与立场，改为起势挥动+惊恐格挡/后退借位，不拍直接击打/伤害画面】"
                )
            else:
                esc_prefix = ""
            entry_text = (
                f"{header} {esc_prefix}触发平台内容限制（提示词/参考图/画面未通过安全检查，未消耗账号额度；平台回复：{clean_reason}）。"
                "建议：点击「🛡️ AI合规改词」按保剧情优先三级阶梯改词法处理（默认 L1 客观物理动作白描不改原剧情；共享绿幕资产在其他段已出片时勿动资产图），"
                "或手动编辑提示词后点击「✅ 保存并解除受限」重跑。"
            )
            prev_rw = str(existing.get("rework_note") or "").strip()
            if header in prev_rw and clean_reason in prev_rw and block_cnt < 2:
                merged_rw = prev_rw
            elif prev_rw and block_cnt < 2:
                merged_rw = f"{entry_text}\n{prev_rw}"
            else:
                merged_rw = entry_text
            set_segment_note(
                notes,
                seg_name,
                note_mode="rework",
                rework_note=merged_rw,
                review_status="🔁 需返修",
                tag_color="orange",
            )
            if isinstance(notes.get("segments"), dict) and isinstance(notes["segments"].get(seg_name), dict):
                notes["segments"][seg_name]["platform_block_count"] = block_cnt
            save_project_edit_notes(proj_dir, notes)
            cur = self.current_project
            if cur and Path(str(cur.get("dir") or "")).resolve() == proj_dir.resolve():
                self._refresh_current_project_review_badges(edit_notes=notes)
                if hasattr(self, "review_widget") and self.review_widget is not None:
                    try:
                        cur_idx = getattr(self.review_widget, "_current_seg_idx", 0)
                        self._sync_review_widget_for_project(cur, seg_idx=cur_idx)
                    except Exception:
                        pass
            return True
        except Exception as e:
            logger.warning("回写平台限制备注失败 (%s / %s): %s", proj_dir, seg_name, e)
            return False

    def _handle_platform_moderation_blocked(
        self,
        t: dict,
        t_plat: str,
        t_cid: str,
        batch_id: str,
        err_msg: str,
    ):
        """
        处理 Dola / PixVerse 平台内容限制（提示词/素材触发风控）：
        1) 绝不消耗该账号冷却/免费额度；
        2) 在托管队列标注「提示词受限」并持久化回写至分镜「需返修」备注（供后续 AI 返修改词或改派平台）；
        3) 保持当前健康浏览器在线，若有同平台待办分镜则立即复用该健康账号接续执行下一条！
        """
        if t.get("status") == "提示词受限":
            self._refresh_rh_clients()
            return
        norm_p = normalize_story_platform(t_plat)
        plat_cn = "Muse" if norm_p == STORY_PLATFORM_MUSE else ("Dola" if norm_p == STORY_PLATFORM_DOLA else ("PixVerse" if norm_p == STORY_PLATFORM_PIXVERSE else norm_p))
        if norm_p == STORY_PLATFORM_DOLA:
            bm_model = self._get_bm_model()
            if bm_model and callable(getattr(bm_model, "record_dola_moderation_blocked", None)):
                info = self.plugin_server.get_client(t_cid) if (self.plugin_server and callable(getattr(self.plugin_server, "get_client", None))) else None
                plan_entry = self.rh_plan.get(t_cid)
                target_obj = info or ({"client_id": t_cid, "instance_id": plan_entry.get("iid")} if plan_entry else t_cid)
                bm_model.record_dola_moderation_blocked(target_obj, reason=err_msg)
        elif norm_p == STORY_PLATFORM_MUSE:
            bm_model = self._get_bm_model()
            if bm_model and callable(getattr(bm_model, "record_muse_moderation_blocked", None)):
                info = self.plugin_server.get_client(t_cid) if (self.plugin_server and callable(getattr(self.plugin_server, "get_client", None))) else None
                plan_entry = self.rh_plan.get(t_cid)
                target_obj = info or ({"client_id": t_cid, "instance_id": plan_entry.get("iid")} if plan_entry else t_cid)
                bm_model.record_muse_moderation_blocked(target_obj, reason=err_msg)

        tid = self._story_task_key(t)
        if tid:
            self._story_quarantined_task_ids.add(tid)
        t["status"] = "提示词受限"
        t["result_msg"] = f"🚫 {plat_cn} 触发平台限制（提示词/素材受限，不耗冷却/未消耗账号额度，已自动标注需返修，可 AI 返修改词或改派引擎）：{err_msg}"
        saved_note = self._record_segment_platform_restriction(t, norm_p, err_msg)
        note_tag = "；已回写至分镜「需返修」备注" if saved_note else ""
        self._log_rh(
            f"🚫 [{t.get('segment_name') or tid}] 触发 {plat_cn} 平台限制（提示词/素材受限，不消耗账号额度{note_tag}）：{err_msg}"
        )
        self._release_submit_lock_and_advance(batch_id, delay_ms=400)

        # 若该浏览器依然在线健康且无其他在跑任务，立即用它接续下一条同平台待生成分镜（避免关窗浪费未使用额度！）
        reused = False
        if (
            self.rh_running
            and t_cid
            and self.plugin_server
            and t_cid not in self._story_retired_cids
            and t_cid not in self._story_rolling_closing_cids
            and t_cid not in self._story_reopen_closing_cids
        ):
            c_live = self.plugin_server.get_client(t_cid)
            other_busy = any(
                x is not t and x.get("cid") == t_cid and self._is_task_still_in_flight(x)
                for x in self.rh_tasks
            )
            if isinstance(c_live, dict) and not other_busy:
                next_picked: list[dict] = []
                if self._is_story_rolling_platform(norm_p):
                    next_picked = self._pop_story_rolling_tasks(norm_p, limit=1)
                elif self.rh_wave_active:
                    next_picked = self._pop_next_unallocated_pending_tasks(norm_p, limit=1)
                if next_picked:
                    nt = next_picked[0]
                    plan_info = self.rh_plan.get(t_cid) or {}
                    iid = str(plan_info.get("iid") or c_live.get("instance_id") or t.get("iid") or t_cid)
                    label = str(plan_info.get("label") or t.get("browser_label") or iid)
                    if t_cid not in self.rh_plan:
                        self.rh_plan[t_cid] = {
                            "cid": t_cid,
                            "iid": iid,
                            "email": c_live.get("email") or "",
                            "label": label,
                            "platform": norm_p,
                            "profile": plan_info.get("profile"),
                            "client_info": dict(c_live),
                            "url": str(c_live.get("url") or ""),
                        }
                    nt.pop("_failover_pending", None)
                    nt.pop("_rolling_retry_waiting", None)
                    nt.pop("_reopen_retry_pending", None)
                    nt.pop("_reconnecting", None)
                    nt["cid"] = t_cid
                    nt["iid"] = iid
                    nt["browser_label"] = label
                    nt["batch_id"] = ""
                    nt["status"] = "待发送"
                    if norm_p == STORY_PLATFORM_MUSE:
                        nt["_muse_nav_wait_until"] = time.monotonic() + 45.0
                    nt["result_msg"] = f"🔄 上条触发 {plat_cn} 平台限制(未耗额度)，复用本健康账号接续生成..."
                    if not any(x is nt for x in self.rh_tasks):
                        self.rh_tasks.append(nt)
                    self._story_wave_running_plat_tasks[norm_p] = True
                    reused = True
                    self._log_rh(
                        f"🔄 [复用健康账号 · {plat_cn}] [{label}] 上条触发平台限制未消耗额度，保持浏览器在线并立即接续执行 [{nt.get('segment_name') or nt.get('task_id')}]！"
                    )
                    QTimer.singleShot(2500 if norm_p == STORY_PLATFORM_MUSE else 500, self._dispatch_next_rh_task)

        self._refresh_rh_clients()
        if not reused:
            self._check_rh_all_done()

    def _ensure_projects_indexed_for_scheduling(self):
        """调度热路径专用零重建索引校验：若已有内存项目树，仅对未完成分镜做 O(1) 目标 MP4 stat 检查，绝不调用 reload_story_projects()。"""
        if not self.projects:
            if self.get_story_root_dir():
                self.reload_story_projects(from_watcher=False)
            return
        for proj in self.projects:
            segs = proj.get("segments") or []
            changed = False
            for seg in segs:
                if seg.get("completed"):
                    continue
                tp = str(seg.get("target_video_path") or "").strip()
                if not tp:
                    continue
                try:
                    if os.path.isfile(tp) and os.path.getsize(tp) >= MIN_VALID_VIDEO_BYTES:
                        seg["completed"] = True
                        seg["video_path"] = tp
                        changed = True
                except OSError:
                    pass
            if changed:
                done_cnt = sum(1 for s in segs if s.get("completed"))
                proj["completed_segments"] = done_cnt
                proj["pending_segments"] = len(segs) - done_cnt

    def _mark_story_task_completed_lightweight(self, task_dict: dict, saved_path: str = ""):
        """托管运行中增量更新单个完成分镜的内存状态、单个项目角标与当前表格单行，绝不整表重建。"""
        if not (self.rh_running or self.rh_wave_active):
            self.reload_story_projects()
            return
        self._ignore_fs_until = max(float(getattr(self, "_ignore_fs_until", 0.0) or 0.0), time.monotonic() + 2.5)
        pdir = str((task_dict or {}).get("project_dir") or "").strip()
        pname = str((task_dict or {}).get("project_name") or "").strip()
        seg_name = str((task_dict or {}).get("segment_name") or "").strip()
        norm_pdir = os.path.normcase(os.path.abspath(pdir)) if pdir else ""
        matched_proj = None
        for proj in (self.projects or []):
            pd = str(proj.get("dir") or "")
            if (norm_pdir and os.path.normcase(os.path.abspath(pd)) == norm_pdir) or (pname and proj.get("name") == pname):
                matched_proj = proj
                break
        if matched_proj is None:
            return
        segs = matched_proj.get("segments") or []
        matched_row = -1
        for r, seg in enumerate(segs):
            if seg_name and str(seg.get("name") or "") == seg_name:
                seg["completed"] = True
                if saved_path:
                    seg["video_path"] = str(saved_path)
                matched_row = r
                break
        done_cnt = sum(1 for s in segs if s.get("completed"))
        matched_proj["completed_segments"] = done_cnt
        matched_proj["pending_segments"] = len(segs) - done_cnt
        if hasattr(self, "list_projects"):
            target_dir = matched_proj.get("dir")
            for i in range(self.list_projects.count()):
                it = self.list_projects.item(i)
                if it and it.data(Qt.ItemDataRole.UserRole) == target_dir:
                    self._apply_story_project_item_visuals(it, matched_proj)
                    break
        if (
            matched_row >= 0
            and self.current_project is not None
            and self.current_project.get("dir") == matched_proj.get("dir")
            and hasattr(self, "tbl_segments")
            and matched_row < self.tbl_segments.rowCount()
        ):
            seg = segs[matched_row]
            vp = str(seg.get("video_path") or saved_path or "")
            st_txt = f"✅ 已完成 ({Path(vp).name})" if vp else "✅ 已完成"
            self._put_cell(self.tbl_segments, matched_row, 5, st_txt, color="#dcfce7", tip=vp)

    def _handle_muse_task_success(self, t: dict, msg: dict, batch_id: str = ""):
        """Muse 单条视频直存目标路径完成后的统一回调：绝不冷却账号，立即无缝接续下一条！"""
        if t.get("status") == "完成":
            return
        saved_p_str = str(msg.get("saved_path") or msg.get("target_video_path") or t.get("target_video_path") or "").strip()
        target_p = Path(saved_p_str) if saved_p_str else None
        t["status"] = "完成"
        self._clear_task_failure_streak(t)
        label_name = t.get("video_filename") or t.get("segment_name") or t.get("task_id") or ""
        if target_p and target_p.is_file() and target_p.stat().st_size >= 10240:
            mb = target_p.stat().st_size / (1024 * 1024)
            t["result_msg"] = str(target_p)
            self._log_rh(f"✅ [🎨 Muse] [{label_name}] 已直存目标路径 ({mb:.2f} MB)：{target_p}")
            _dl_seg = str(t.get("segment_name") or "").strip()
            _dl_pdir = str(t.get("project_dir") or "").strip()
            if not _dl_pdir:
                if target_p.parent.name.lower() == "videos":
                    _dl_pdir = str(target_p.parent.parent)
            if _dl_pdir and _dl_seg:
                if mark_project_segment_reworked(_dl_pdir, _dl_seg, str(t.get("project_name") or "")):
                    self._log_rh(f"🔄 [{label_name}] Muse 返修视频已落盘，状态自动更新为「已返修」")
                try:
                    _ok_notes = load_project_edit_notes(_dl_pdir, str(t.get("project_name") or ""))
                    _seg_m = (_ok_notes.get("segments") or {}).get(_dl_seg)
                    if isinstance(_seg_m, dict) and int(_seg_m.get("platform_block_count") or 0) > 0:
                        _seg_m["platform_block_count"] = 0
                        save_project_edit_notes(_dl_pdir, _ok_notes)
                except Exception:
                    pass
                if hasattr(self, "review_widget") and self.review_widget is not None:
                    self.review_widget.notify_external_segment_reworked(_dl_pdir, _dl_seg)
            elif _dl_pdir and hasattr(self, "review_widget") and self.review_widget is not None:
                self.review_widget.notify_external_segment_reworked(_dl_pdir, _dl_seg, video_only=True)
        else:
            t["result_msg"] = str(msg.get("message") or "Muse 视频已保存")
            self._log_rh(f"✅ [🎨 Muse] [{label_name}] {t['result_msg']}")

        self._mark_story_task_completed_lightweight(t, str(t.get("result_msg") or ""))
        self._clear_submitting_batch_by_id(batch_id)

        t_cid = str(t.get("cid") or "").strip()
        continued = False
        if self.rh_running and t_cid and t_cid not in self._story_retired_cids:
            if self._is_story_rolling_platform(STORY_PLATFORM_MUSE):
                continued = self._try_continue_muse_rolling_client(t_cid, prev_task=t)
            else:
                # 手动模式：为该浏览器排队的下一条 Muse 任务设置短暂 /thread/new 导航等待窗
                for nxt_m in self.rh_tasks:
                    if (
                        nxt_m is not t
                        and nxt_m.get("cid") == t_cid
                        and normalize_story_platform(nxt_m.get("platform")) == STORY_PLATFORM_MUSE
                        and nxt_m.get("status") == "待发送"
                    ):
                        nxt_m["_muse_nav_wait_until"] = time.monotonic() + 45.0
                        continued = True
                        break
                if continued:
                    QTimer.singleShot(2500, self._dispatch_next_rh_task)

        self._refresh_rh_clients()
        if not continued:
            self._check_rh_all_done()

    def _muse_identity_tokens(self, cid: str, *, pid: str = "", iid: str = "", task: dict | None = None) -> tuple[str, str, str]:
        """提取某 Muse 浏览器对应的 (profile_id, canonical_fc_iid, cid) 用于严格按单账号去重锁。"""
        cid_s = str(cid or (task or {}).get("cid") or "").strip()
        pinfo = (self.rh_plan or {}).get(cid_s) or {}
        c_live = self.plugin_server.get_client(cid_s) if (self.plugin_server and cid_s) else None
        pid_s = str(pid or "").strip()
        if not pid_s:
            prof_p = pinfo.get("profile") if isinstance(pinfo.get("profile"), dict) else None
            pid_s = str(
                (prof_p or {}).get("id")
                or (c_live or {}).get("launch_profile_id")
                or (c_live or {}).get("profile_id")
                or (task or {}).get("_profile_id")
                or ""
            ).strip()
        if not pid_s and cid_s:
            sched_m = self._get_wave_scheduler_for_platform(STORY_PLATFORM_MUSE)
            if sched_m is not None:
                c2p = getattr(sched_m, "_rolling_cid_to_pid", None) or getattr(sched_m, "_client_to_profile", None) or {}
                pid_s = str(c2p.get(cid_s) or "").strip()
        if not pid_s and isinstance(c_live, dict):
            bm_m = self._get_bm_model()
            if bm_m and callable(getattr(bm_m, "match_client_to_profile", None)):
                mp = bm_m.match_client_to_profile(c_live)
                if isinstance(mp, dict) and mp.get("id"):
                    pid_s = str(mp["id"]).strip()

        raw_iid = str(
            iid
            or (c_live or {}).get("instance_id")
            or pinfo.get("iid")
            or (task or {}).get("iid")
            or ""
        ).strip()
        # 仅保留真实 FC- 浏览器实例 ID，避免把随机 ms_ / (W#xxxx) 当作跨窗共享标识
        fc_iid = raw_iid if raw_iid.upper().startswith("FC-") else ""
        return pid_s, fc_iid, cid_s

    def _is_muse_profile_busy(self, cid: str, *, pid: str = "", iid: str = "", exclude_task: dict | None = None) -> bool:
        """硬护栏：确保同一个 Muse 账号/分身任何时刻最多只有 1 条在跑任务，绝不允许同号多窗并行！"""
        pid_s, fc_iid, cid_s = self._muse_identity_tokens(cid, pid=pid, iid=iid, task=exclude_task)
        if not (pid_s or fc_iid or cid_s):
            return False

        # 1. 检查所有在途 Muse 任务
        for x in (self.rh_tasks or []):
            if x is exclude_task:
                continue
            if normalize_story_platform(x.get("platform")) != STORY_PLATFORM_MUSE:
                continue
            if not self._is_task_still_in_flight(x) or x.get("_rolling_retry_waiting"):
                continue
            x_cid = str(x.get("cid") or "").strip()
            if cid_s and x_cid and x_cid == cid_s:
                return True
            x_pid, x_iid, _ = self._muse_identity_tokens(x_cid, task=x)
            if pid_s and x_pid and x_pid == pid_s:
                return True
            if fc_iid and x_iid and x_iid == fc_iid:
                return True

        # 2. 检查是否正在对同一分身执行关窗重开重试
        for e in (self._story_reopen_retries or {}).values():
            if not isinstance(e, dict) or e.get("platform") != STORY_PLATFORM_MUSE:
                continue
            if exclude_task is not None and any(et is exclude_task for et in (e.get("tasks") or [])):
                continue
            e_pid = str(e.get("pid") or "").strip()
            e_old = str(e.get("old_cid") or "").strip()
            e_new = str(e.get("new_cid") or "").strip()
            if pid_s and e_pid and e_pid == pid_s:
                return True
            if cid_s and cid_s in (e_old, e_new):
                return True
        return False

    def _resolve_live_muse_client_for_task(self, t: dict) -> tuple[str, dict | None]:
        """当 Muse 切往 /thread/new 导致 socket 短瞬重连或 client_id 更新时，按 profile_id / instance_id 精准找回同一活跃窗口。"""
        if not self.plugin_server or not isinstance(t, dict):
            return "", None
        old_cid = str(t.get("cid") or "").strip()
        if old_cid:
            direct = self.plugin_server.get_client(old_cid)
            if isinstance(direct, dict):
                return old_cid, direct

        pid_s, fc_iid, _ = self._muse_identity_tokens(old_cid, task=t)
        if not (pid_s or fc_iid):
            return "", None

        bm_m = self._get_bm_model()
        candidates = [c for c in self._muse_clients() if isinstance(c, dict) and not c.get("secondary_tab")]
        matched = None
        for c in candidates:
            c_lpid = str(c.get("launch_profile_id") or c.get("profile_id") or "").strip()
            c_iid = str(c.get("instance_id") or "").strip()
            if pid_s and c_lpid and c_lpid == pid_s:
                matched = c
                break
            if fc_iid and c_iid and c_iid == fc_iid:
                matched = c
                break
            if pid_s and bm_m and callable(getattr(bm_m, "match_client_to_profile", None)):
                mp = bm_m.match_client_to_profile(c)
                if isinstance(mp, dict) and str(mp.get("id") or "").strip() == pid_s:
                    matched = c
                    break
        if not isinstance(matched, dict):
            return "", None

        new_cid = str(matched.get("client_id") or "").strip()
        if not new_cid:
            return "", None
        if old_cid and new_cid != old_cid:
            old_plan = self.rh_plan.pop(old_cid, None) if old_cid in self.rh_plan else None
            self._story_retired_cids.add(old_cid)
            self._story_retired_cids.discard(new_cid)
            new_iid = str(matched.get("instance_id") or (old_plan or {}).get("iid") or new_cid)
            alias = str(matched.get("instance_name") or ((old_plan or {}).get("profile") or {}).get("remark") or "")
            new_lbl = f"{new_iid}（{alias}）" if alias else (str((old_plan or {}).get("label") or new_iid))
            plan_obj = dict(old_plan or {})
            plan_obj.update({
                "cid": new_cid,
                "iid": new_iid,
                "label": new_lbl,
                "platform": STORY_PLATFORM_MUSE,
                "client_info": dict(matched),
            })
            self.rh_plan[new_cid] = plan_obj
            sched_m = self._get_wave_scheduler_for_platform(STORY_PLATFORM_MUSE)
            if sched_m is not None and pid_s and callable(getattr(sched_m, "bind_reopened_client", None)):
                try:
                    sched_m.bind_reopened_client(pid_s, plan_obj.get("profile") or {"id": pid_s}, new_cid)
                except Exception:
                    pass
            t["cid"] = new_cid
            t["iid"] = new_iid
            t["browser_label"] = new_lbl
            if pid_s:
                t["_profile_id"] = pid_s
            self._log_rh(f"🔗 [Muse 无缝重连] [{new_lbl}] 切新旁聊后已自动对齐新连接 ({new_cid})，继续串行生成")
        return new_cid, matched

    def _schedule_muse_pending_continue(self, cid: str, *, pid: str = "", iid: str = "", label: str = ""):
        """Muse 跑完一条视频正跳往 /thread/new 期间暂不给离线 cid 派单，等待重连后在同一个窗口续派下一条！"""
        pending_map = getattr(self, "_muse_pending_continue", None)
        if pending_map is None:
            pending_map = {}
            self._muse_pending_continue = pending_map
        key = pid or iid or cid
        if not key:
            return
        now_m = time.monotonic()
        if key not in pending_map:
            pending_map[key] = {
                "cid": cid,
                "pid": pid,
                "iid": iid,
                "label": label or cid,
                "started_at": now_m,
                "last_wake_at": 0.0,
                "deadline": now_m + 45.0,
            }
        QTimer.singleShot(1800, lambda k=key: self._poll_muse_pending_continue(k))

    def _poll_muse_pending_continue(self, key: str):
        pending_map = getattr(self, "_muse_pending_continue", None)
        if not isinstance(pending_map, dict) or key not in pending_map:
            return
        ctx = pending_map[key]
        if not self.rh_running or not self._is_story_rolling_platform(STORY_PLATFORM_MUSE):
            pending_map.pop(key, None)
            return
        cid_s = str(ctx.get("cid") or "")
        pid_s = str(ctx.get("pid") or "")
        iid_s = str(ctx.get("iid") or "")
        if self._is_muse_profile_busy(cid_s, pid=pid_s, iid=iid_s):
            pending_map.pop(key, None)
            return
        probe_task = {"cid": cid_s, "iid": iid_s, "_profile_id": pid_s}
        live_cid, live_c = self._resolve_live_muse_client_for_task(probe_task)
        if isinstance(live_c, dict) and live_cid:
            pending_map.pop(key, None)
            if not self._try_continue_muse_rolling_client(live_cid):
                self._retire_story_rolling_client(STORY_PLATFORM_MUSE, live_cid, reason="Muse 任务已完成或账号冷却", close_browser=None)
            return
        now_m = time.monotonic()
        if now_m < float(ctx.get("deadline") or 0.0):
            # 若切往 /thread/new 超过 6 秒仍未重连，尝试 OS 级置顶唤醒窗口避免后台导航被浏览器限流冻结
            started_at = float(ctx.get("started_at") or now_m)
            last_wake = float(ctx.get("last_wake_at") or 0.0)
            if now_m - started_at >= 6.0 and now_m - last_wake >= 8.0:
                ctx["last_wake_at"] = now_m
                try:
                    from services import browser_closer as bc
                    hits = []
                    if iid_s:
                        hits = bc.find_windows_by_title_token(f"[{iid_s}")
                    if not hits and ctx.get("label"):
                        lbl_tok = str(ctx.get("label") or "").split("（")[-1].rstrip("）").strip()
                        if lbl_tok and lbl_tok != cid_s:
                            named = bc.find_windows_by_title_token(lbl_tok)
                            if len(named) == 1:
                                hits = named
                    if hits:
                        bc.bring_window_to_front(hits[0], flash=False)
                except Exception:
                    pass
            QTimer.singleShot(1500, lambda k=key: self._poll_muse_pending_continue(k))
            return
        pending_map.pop(key, None)
        self._log_rh(f"⚠️ [Muse 连续出片] [{ctx.get('label') or cid_s}] 切新旁聊等待 45s 未重连，回收该槽位并补开下一个 Muse 账号")
        self._retire_story_rolling_client(STORY_PLATFORM_MUSE, cid_s, reason="Muse 切新旁聊重连超时", close_browser=True)

    def _try_continue_muse_rolling_client(self, cid: str, *, prev_task: dict | None = None) -> bool:
        """单窗滚动模式下：同一 Muse 浏览器完成一条视频后，继续认领下一条未分配分镜，直到额度真正耗尽或全部做完！"""
        if getattr(self, "_muse_fast_dispatch_active", False):
            return False
        if isinstance(prev_task, dict) and str(prev_task.get("dispatch_mode") or "").lower() == "fast_async":
            return False
        if not self.rh_running or getattr(self, "_rh_draining_stop", False) or not self._is_story_rolling_platform(STORY_PLATFORM_MUSE):
            return False
        if not cid or cid in self._story_retired_cids or cid in self._story_rolling_closing_cids:
            return False
        if cid in self._muse_cooling_cids or cid in self._muse_not_logged_in_cids:
            return False
        pid_s, fc_iid, cid_s = self._muse_identity_tokens(cid, task=prev_task)
        # 严格单账号串行硬锁：同一个 Muse 分身已有任何在跑任务或重开任务时，绝不额外再派发！
        if self._is_muse_profile_busy(cid_s, pid=pid_s, iid=fc_iid, exclude_task=prev_task):
            return False
        c_live = self.plugin_server.get_client(cid_s) if self.plugin_server else None
        if not isinstance(c_live, dict):
            rebound_cid, rebound_c = self._resolve_live_muse_client_for_task({"cid": cid_s, "iid": fc_iid, "_profile_id": pid_s})
            if isinstance(rebound_c, dict) and rebound_cid:
                cid_s = rebound_cid
                c_live = rebound_c
            elif prev_task is not None:
                # 刚跑完一条正在自动跳转 /thread/new，绝不把新任务分给离线旧 cid，先排队等它重连后再续派！
                plan_info_p = self.rh_plan.get(cid_s) or {}
                lbl_p = str(plan_info_p.get("label") or prev_task.get("browser_label") or cid_s)
                self._schedule_muse_pending_continue(cid_s, pid=pid_s, iid=fc_iid, label=lbl_p)
                return True
            else:
                return False
        if self._is_muse_client_cooling(c_live) or self._is_muse_client_not_logged_in(c_live):
            return False
        if self._is_muse_profile_busy(cid_s, pid=pid_s, iid=fc_iid, exclude_task=prev_task):
            return False
        picked = self._pop_story_rolling_tasks(STORY_PLATFORM_MUSE, limit=1)
        if not picked:
            return False
        nt = picked[0]
        plan_info = self.rh_plan.get(cid_s) or {}
        iid = str(c_live.get("instance_id") or plan_info.get("iid") or (prev_task or {}).get("iid") or cid_s)
        label = str(plan_info.get("label") or (prev_task or {}).get("browser_label") or iid)
        nt.pop("_failover_pending", None)
        nt.pop("_rolling_retry_waiting", None)
        nt.pop("_reopen_retry_pending", None)
        nt.pop("_reconnecting", None)
        nt["cid"] = cid_s
        nt["iid"] = iid
        nt["browser_label"] = label
        if pid_s:
            nt["_profile_id"] = pid_s
        nt["batch_id"] = ""
        nt["status"] = "待发送"
        nt["_muse_nav_wait_until"] = time.monotonic() + 45.0
        nt["result_msg"] = f"🎨 账号仍有额度，自动切新旁聊接续下一条 [{label}]..."
        if not any(x is nt for x in self.rh_tasks):
            self.rh_tasks.append(nt)
        self._story_wave_running_plat_tasks[STORY_PLATFORM_MUSE] = True
        self._log_rh(f"🔁 [Muse 连续出片] [{label}] 自动切往新旁聊并接续下一条：[{nt.get('segment_name') or nt.get('task_id')}]")
        QTimer.singleShot(2500, self._dispatch_next_rh_task)
        return True

    def _failover_manual_muse_tasks(self, exhausted_cid: str, *, current_task: dict | None = None, reason: str = "", is_not_logged_in: bool = False):
        """手动模式下某 Muse 浏览器额度耗尽或未登录（含解除关联/需提交工单）时，将其未完成分镜转移至其他健康在线 Muse 浏览器。"""
        other_healthy = [
            c for c in self._muse_clients()
            if not c.get("secondary_tab")
            and c.get("client_id") != exhausted_cid
            and not self._is_muse_client_cooling(c)
            and not self._is_muse_client_not_logged_in(c)
        ]
        affected = [
            x for x in self.rh_tasks
            if x.get("cid") == exhausted_cid
            and normalize_story_platform(x.get("platform")) == STORY_PLATFORM_MUSE
            and (x is current_task or x.get("status") == "待发送")
            and x.get("status") != "完成"
        ]
        tag_short = "未登录" if is_not_logged_in else "额度已耗尽"
        fail_prefix = "🔒 Muse 未登录" if is_not_logged_in else "❄️ Muse 额度已耗尽"
        if not other_healthy:
            for x in affected:
                x["status"] = "跳过(未登录)" if is_not_logged_in else "失败"
                x["result_msg"] = f"{fail_prefix}且无其他可用在线账号（{reason or tag_short}）"
        else:
            for idx, x in enumerate(affected):
                nc = other_healthy[idx % len(other_healthy)]
                ncid = nc["client_id"]
                niid = nc.get("instance_id") or ncid
                alias = nc.get("instance_name") or ""
                nlabel = f"{niid}（{alias}）" if alias else niid
                if ncid not in self.rh_plan:
                    self.rh_plan[ncid] = {
                        "cid": ncid, "iid": niid, "email": nc.get("email") or "",
                        "label": nlabel, "platform": STORY_PLATFORM_MUSE, "client_info": dict(nc),
                    }
                x["cid"] = ncid
                x["iid"] = niid
                x["browser_label"] = nlabel
                x["batch_id"] = ""
                x["status"] = "待发送"
                x["result_msg"] = f"🔁 原 Muse 账号{tag_short}，已自动改派至 [{nlabel}]"
            self._log_rh(f"🔁 [手动换号] 原 Muse 账号{tag_short}，已将 {len(affected)} 条剩余分镜无缝改派至其他 {len(other_healthy)} 个健康 Muse 浏览器！")
            QTimer.singleShot(600, self._dispatch_next_rh_task)
        # 手动模式下也立即关闭已耗尽的 Muse 浏览器并释放工位，避免占着格子
        if exhausted_cid:
            try:
                if self.plugin_server and hasattr(self.plugin_server, "close_client_browser"):
                    self.plugin_server.close_client_browser(exhausted_cid)
            except Exception:
                pass
            try:
                from services.browser_dock_manager import get_browser_dock_manager
                get_browser_dock_manager().release_slot_by_client(exhausted_cid, force=True)
            except Exception:
                pass

    def _handle_rh_task_success(self, t: dict, video_url: str, note: str):
        if t.get("status") in ("完成", "下载中"):
            return
        if video_url:
            t["video_url"] = video_url
        target_path = Path(t["target_video_path"]) if t.get("target_video_path") else None
        if video_url and target_path:
            t["status"] = "下载中"
            t["result_msg"] = "正在分段下载保存到项目 videos/..."
            self._log_rh(f"⬇️ [{t.get('video_filename') or t['segment_name']}] 生成完成，正在下载到 {target_path.name}...")
            th = StoryVideoDownloadThread(t["task_id"], video_url, target_path, self)
            self.rh_active_threads.append(th)
            th.progress_signal.connect(self._on_story_download_progress)
            th.finished_signal.connect(self._on_story_download_finished)
            th.finished.connect(lambda thread_ref=th: self._cleanup_dl_thread(thread_ref))
            th.start()
        elif target_path and target_path.is_file():
            t["status"] = "完成"
            self._clear_task_failure_streak(t)
            t["result_msg"] = str(target_path)
            self._mark_client_quota_used(
                t.get("cid"),
                project_name=str(t.get("project_name") or ""),
                segment_name=str(t.get("segment_name") or ""),
                force=True,
            )
            self._mark_story_task_completed_lightweight(t, str(target_path))
            self._check_rh_all_done()
        else:
            t["status"] = "完成"
            self._clear_task_failure_streak(t)
            t["result_msg"] = note or "已完成（浏览器已触发下载，可点「🔍 归位下载视频」汇总）"
            self._mark_client_quota_used(
                t.get("cid"),
                project_name=str(t.get("project_name") or ""),
                segment_name=str(t.get("segment_name") or ""),
                force=True,
            )
            self._mark_story_task_completed_lightweight(t, "")
            self._check_rh_all_done()

    def _on_story_download_progress(self, task_id: str, written: int, total: int, attempt: int):
        t = next((x for x in self.rh_tasks if x.get("task_id") == task_id), None)
        if not t or t.get("status") != "下载中":
            return
        mb_done = written / (1024 * 1024)
        retry_tag = f" [重试{attempt}]" if attempt > 1 else ""
        if total > 0:
            pct = min(100, int(round(written * 100 / total)))
            mb_tot = total / (1024 * 1024)
            t["result_msg"] = f"⬇️ 下载中{retry_tag} {pct}% ({mb_done:.1f}/{mb_tot:.1f} MB)..."
        else:
            t["result_msg"] = f"⬇️ 下载中{retry_tag} {mb_done:.1f} MB..."
        coal = getattr(self, "_rh_tasks_table_coalescer", None)
        if coal is not None:
            coal.schedule()
        else:
            self._refresh_rh_tasks_table()

    def _handle_rh_browser_downloaded(self, t: dict, note: str = ""):
        if t.get("status") == "完成":
            return
        proj_dir = t.get("project_dir") or ""
        adopted_path = ""
        search_dirs = [Path.home() / "Downloads"]
        saved_adopt = self.get_story_adopt_root_dir()
        if saved_adopt:
            search_dirs.insert(0, Path(saved_adopt))
        last_dir = getattr(self, "_last_adopt_dir", "")
        if last_dir and last_dir != saved_adopt:
            search_dirs.insert(0, Path(last_dir))
        if proj_dir and Path(proj_dir).is_dir():
            try:
                proj = scan_story_project(Path(proj_dir))
                moved, _names = adopt_downloaded_videos_for_project(proj, search_dirs)
                tp = Path(t.get("target_video_path") or "")
                if (moved > 0 or tp.is_file()) and tp.is_file():
                    adopted_path = str(tp)
            except Exception:
                pass
        t["status"] = "完成"
        self._clear_task_failure_streak(t)
        if adopted_path:
            t["result_msg"] = adopted_path
            self._log_rh(f"✅ [{t.get('video_filename') or t['segment_name']}] 浏览器兜底下载并已自动归位：{adopted_path}")
        else:
            t["result_msg"] = note or f"浏览器已下载 {t.get('video_filename') or ''}，可点「🔍 归位下载视频」汇总"
            self._log_rh(f"✅ [{t.get('video_filename') or t['segment_name']}] {t['result_msg']}")
        self._mark_client_quota_used(
            t.get("cid"),
            project_name=str(t.get("project_name") or ""),
            segment_name=str(t.get("segment_name") or ""),
            force=True,
        )
        self._mark_story_task_completed_lightweight(t, adopted_path)
        self._refresh_rh_clients()
        self._check_rh_all_done()

    def _cleanup_dl_thread(self, th):
        if th in self.rh_active_threads:
            self.rh_active_threads.remove(th)
        try:
            th.deleteLater()
        except RuntimeError:
            pass

    def _on_story_download_finished(self, task_id: str, ok: bool, msg_or_path: str):
        t = next((x for x in self.rh_tasks if x.get("task_id") == task_id), None)
        meta = None if t else self._rh_manual_dl_meta.pop(task_id, None)
        if t:
            cid = t.get("cid") or ""
            label_name = t.get("video_filename") or t.get("segment_name") or task_id
            if ok:
                t["status"] = "完成"
                self._clear_task_failure_streak(t)
                t["result_msg"] = msg_or_path
                self._mark_client_quota_used(
                    cid,
                    project_name=str(t.get("project_name") or ""),
                    segment_name=str(t.get("segment_name") or ""),
                    force=True,
                )
                self._log_rh(f"✅ [{label_name}] 已保存视频：{msg_or_path}")
                _dl_seg = str(t.get("segment_name") or "").strip()
                _dl_pdir = str(t.get("project_dir") or "").strip()
                if not _dl_pdir and msg_or_path:
                    _mp = Path(msg_or_path)
                    if _mp.parent.name.lower() == "videos":
                        _dl_pdir = str(_mp.parent.parent)
                if _dl_pdir and _dl_seg and mark_project_segment_reworked(_dl_pdir, _dl_seg, str(t.get("project_name") or "")):
                    self._log_rh(f"🔄 [{label_name}] 返修视频已下载，标记自动更新为「已返修」")
                    if hasattr(self, "review_widget") and self.review_widget is not None:
                        self.review_widget.notify_external_segment_reworked(_dl_pdir, _dl_seg)
                elif _dl_pdir and hasattr(self, "review_widget") and self.review_widget is not None:
                    self.review_widget.notify_external_segment_reworked(_dl_pdir, _dl_seg, video_only=True)
                if self.plugin_server and cid and self.plugin_server.get_client(cid):
                    self.plugin_server.send_rpc_action(
                        cid,
                        "mark_task_downloaded",
                        {
                            "task_id": t.get("task_id") or "",
                            "target_video_path": msg_or_path,
                            "video_filename": t.get("video_filename") or Path(msg_or_path).name,
                        },
                    )
            elif (
                t.get("video_url")
                and not t.get("_browser_dl_fallback")
                and self.plugin_server
                and cid
                and self.plugin_server.get_client(cid)
            ):
                t["_browser_dl_fallback"] = True
                sent = self.plugin_server.send_rpc_action(
                    cid,
                    "fallback_browser_download",
                    {
                        "task_id": t.get("task_id") or "",
                        "url": t.get("video_url") or "",
                        "download_path": t.get("download_path") or "",
                        "video_filename": t.get("video_filename") or "",
                    },
                )
                if sent:
                    t["status"] = "下载中"
                    t["result_msg"] = "桌面端下载中断，已自动转由浏览器插件兜底下载..."
                    self._log_rh(f"⚠️ [{label_name}] 桌面端下载失败（{msg_or_path}），已自动触发浏览器兜底下载")
                    self._refresh_rh_clients()
                    return
                self._log_rh(f"❌ [{label_name}] 下载失败：{msg_or_path}")
                if not self._handle_story_task_failure_in_wave(
                    [t], cid, reason=f"视频下载失败: {msg_or_path}", is_browser_issue=False, check_done=False
                ):
                    t["status"] = "失败"
                    t["result_msg"] = f"{msg_or_path}（可在插件点「⬇️ 手动下载并命名」后点「🔍 归位下载视频」）"
            else:
                self._log_rh(f"❌ [{label_name}] 下载失败：{msg_or_path}")
                if not self._handle_story_task_failure_in_wave(
                    [t], cid, reason=f"视频下载失败: {msg_or_path}", is_browser_issue=False, check_done=False
                ):
                    t["status"] = "失败"
                    t["result_msg"] = f"{msg_or_path}（可在插件点「⬇️ 手动下载并命名」后点「🔍 归位下载视频」）"
        elif meta:
            cid = meta.get("cid") or ""
            label_name = meta.get("video_filename") or task_id
            if ok:
                self._log_rh(f"✅ [{label_name}] 手动触发桌面端下载已保存：{msg_or_path}")
                if self.plugin_server and cid and self.plugin_server.get_client(cid):
                    self.plugin_server.send_rpc_action(
                        cid,
                        "mark_task_downloaded",
                        {
                            "task_id": meta.get("task_id") or task_id,
                            "target_video_path": msg_or_path,
                            "video_filename": meta.get("video_filename") or Path(msg_or_path).name,
                        },
                    )
            else:
                self._log_rh(f"⚠️ [{label_name}] 桌面端手动下载失败（{msg_or_path}），已转由浏览器插件兜底下载")
                if self.plugin_server and cid and self.plugin_server.get_client(cid):
                    self.plugin_server.send_rpc_action(
                        cid,
                        "fallback_browser_download",
                        {
                            "task_id": meta.get("task_id") or task_id,
                            "url": meta.get("video_url") or "",
                            "download_path": meta.get("download_path") or "",
                            "video_filename": meta.get("video_filename") or "",
                        },
                    )
        if t:
            self._mark_story_task_completed_lightweight(t, msg_or_path if ok else "")
        else:
            self.reload_story_projects()
        self._refresh_rh_clients()
        self._check_rh_all_done()

    def _on_colab_task_updated(self, task_info: dict):
        if not isinstance(task_info, dict):
            return
        tid = str(task_info.get("task_id") or "").strip()
        seg_name = str(task_info.get("segment_name") or "").strip()
        new_status = str(task_info.get("status") or "").strip()
        matched = None
        for t in self.rh_tasks:
            if (tid and str(t.get("task_id") or "") == tid) or (seg_name and str(t.get("segment_name") or "") == seg_name and normalize_story_platform(t.get("platform")) == STORY_PLATFORM_COLAB_H3):
                matched = t
                break
        if matched is None:
            return
        if new_status:
            matched["status"] = new_status
        if task_info.get("assigned_node_id"):
            matched["assigned_node_id"] = str(task_info["assigned_node_id"])
        if task_info.get("assigned_node_name"):
            matched["cid"] = f"colab:{task_info['assigned_node_name']}"
            matched["browser_label"] = f"☁️ {task_info['assigned_node_name']}"
        if task_info.get("last_error"):
            matched["result_msg"] = str(task_info["last_error"])
        elif task_info.get("progress_msg"):
            matched["result_msg"] = str(task_info["progress_msg"])
        self._refresh_rh_tasks_table()
        if new_status in ("完成", "失败", "已取消"):
            if new_status == "完成":
                self._mark_story_task_completed_lightweight(matched, str(task_info.get("output_path") or ""))
            self._check_rh_all_done()

    def _check_rh_all_done(self):
        # 优雅收尾停止模式：只要已无任何在途（「生成中」/「下载中」）任务，立即完成彻底停止与回收
        if getattr(self, "_rh_draining_stop", False):
            # 单窗动态并发模式：已结束的分身仍需先单独回收
            if self.rh_wave_active:
                self._maybe_complete_story_rolling_clients()
            still_in_flight = [
                t for t in self.rh_tasks
                if t.get("status") in ("生成中", "下载中")
            ]
            if not still_in_flight:
                self._rh_draining_stop = False
                self.stop_rh_wave()
                self.rh_running = False
                self._clear_all_submitting_batches()
                try:
                    from services.browser_launcher import get_browser_lease_manager
                    get_browser_lease_manager().release_owner(self._manual_lease_owner_id)
                except Exception:
                    pass
                self._log_rh("✅ 优雅收尾停止完成：所有在途 Muse 视频均已处理完毕，调度已完全停止")
                if self.get_story_root_dir():
                    self.reload_story_projects(from_watcher=True)
                self._sync_rh_run_stop_buttons(just_stopped=True)
                self._refresh_rh_clients()
            return

        # 若同浏览器有“等待关窗重开”的失败分镜，且该窗其他兄弟分镜已全部结束，立即触发关窗重开（必须在单窗回收前执行！）
        if self.rh_running:
            self._flush_deferred_story_reopens()

        # 单窗动态并发模式：任意单个浏览器任务结束立即独立回收该 1 个浏览器，绝不等待其他兄弟窗口！
        if self.rh_wave_active:
            self._maybe_complete_story_rolling_clients()

        if not self.rh_running:
            return
        # 1) 传统整批波次：各自独立检测本平台波次任务是否全部完成（单窗模式由逐窗回收接管，跳过整批收尾）
        if self.rh_wave_active:
            for plat in (STORY_PLATFORM_MUSE, STORY_PLATFORM_DOLA, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_RUNNINGHUB, STORY_PLATFORM_FLOW):
                if self._is_story_rolling_platform(plat):
                    continue
                if not self._story_wave_running_plat_tasks.get(plat):
                    continue
                plat_tasks = [t for t in self.rh_tasks if normalize_story_platform(t.get("platform")) == plat]
                if any(self._is_task_still_in_flight(t) for t in plat_tasks):
                    continue
                if self._has_active_wave_replacements(platform=plat) or self._has_active_story_reopen_retries(platform=plat):
                    continue
                self._story_wave_running_plat_tasks[plat] = False
                ok_p = sum(1 for t in plat_tasks if t.get("status") == "完成")
                mod_p = sum(1 for t in plat_tasks if t.get("status") == "提示词受限")
                q_p = sum(1 for t in plat_tasks if t.get("status") in STORY_SKIPPED_STATUSES and t.get("status") != "提示词受限")
                fail_p = sum(1 for t in plat_tasks if t.get("status") == "失败")
                plat_lbl_map = {
                    STORY_PLATFORM_MUSE: "🎨 Muse 智能体",
                    STORY_PLATFORM_DOLA: "🌱 Dola Seedance 2.0",
                    STORY_PLATFORM_PIXVERSE: "🎞️ PixVerse V6",
                    STORY_PLATFORM_FLOW: "🌊 Flow 口播",
                    STORY_PLATFORM_RUNNINGHUB: "⚡ RunningHub H3 正片",
                }
                plat_lbl = plat_lbl_map.get(plat, plat)
                mod_s = f"，🚫 提示词受限(已标返修) {mod_p} 个" if mod_p > 0 else ""
                q_s = f"，⏭️ 重试仍失败跳过 {q_p} 个" if q_p > 0 else ""
                self._log_rh(f"🏁 [{plat_lbl}] 本批执行结束：✅ 完成 {ok_p} 个{mod_s}{q_s}，❌ 失败 {fail_p} 个")
                sched = self._get_wave_scheduler_for_platform(plat)
                if sched and callable(getattr(sched, "is_active", None)) and sched.is_active():
                    if self.get_story_root_dir():
                        self.reload_story_projects(from_watcher=False)
                    has_more = self._has_pending_segments_for_platform(plat)
                    if plat == STORY_PLATFORM_FLOW:
                        QTimer.singleShot(
                            1500,
                            lambda more=has_more: self._refresh_story_flow_wave_points_then_close(stop_after_close=not more),
                        )
                    else:
                        QTimer.singleShot(
                            1500,
                            lambda s=sched, more=has_more: s.notify_wave_tasks_done(stop_after_close=not more),
                        )

        # 2) 全局队列状态：只要任一平台仍有在跑任务、关窗重开重试中、补位中或单窗滚动调度器仍在运行，保持 rh_running=True
        if (
            any(self._is_task_still_in_flight(t) for t in self.rh_tasks)
            or self._has_active_story_reopen_retries()
            or self._has_active_wave_replacements()
            or self._has_active_story_rolling_platforms()
        ):
            return
        self.rh_running = False
        self._rh_draining_stop = False
        self._clear_all_submitting_batches()
        try:
            from services.browser_launcher import get_browser_lease_manager
            get_browser_lease_manager().release_owner(self._manual_lease_owner_id)
        except Exception:
            pass
        if self._rh_cruise_loop and not self._rh_cruise_manual:
            self.stop_rh_cruise("🏁 所有托管分镜已完成，已自动停止巡航")
        ok = sum(1 for t in self.rh_tasks if t.get("status") == "完成")
        skip_nl = sum(1 for t in self.rh_tasks if t.get("status") == "跳过(未登录)")
        mod_cnt = sum(1 for t in self.rh_tasks if t.get("status") == "提示词受限")
        quarantined = sum(1 for t in self.rh_tasks if t.get("status") in STORY_SKIPPED_STATUSES and t.get("status") != "提示词受限")
        fail = sum(1 for t in self.rh_tasks if t.get("status") == "失败")
        skip_part = f"，🔒 未登录跳过 {skip_nl} 个" if skip_nl > 0 else ""
        mod_part = f"，🚫 提示词受限(已标返修) {mod_cnt} 个" if mod_cnt > 0 else ""
        q_part = f"，⏭️ 重试仍失败跳过 {quarantined} 个" if quarantined > 0 else ""
        self._log_rh(f"🎉 多平台托管队列执行结束：✅ 完成 {ok} 个{skip_part}{mod_part}{q_part}，❌ 失败 {fail} 个")
        if self.get_story_root_dir():
            self.reload_story_projects(from_watcher=True)
        self._sync_rh_run_stop_buttons()
        self._refresh_rh_clients()

    def _sync_rh_run_stop_buttons(self, *, just_stopped: bool = False):
        """同步故事视频「⏹ 停止」按钮颜色与文案：收尾中=琥珀「⏳ 收尾中(强停)」，运行中=鲜红，刚点击停止=深灰「✓ 已停止」2.5s，空闲=柔和浅灰。"""
        btn = getattr(self, "btn_rh_stop", None)
        if btn is None:
            return
        is_draining = bool(getattr(self, "_rh_draining_stop", False))
        is_active = bool(
            getattr(self, "rh_running", False)
            or getattr(self, "rh_wave_active", False)
            or is_draining
            or (callable(getattr(self, "_has_active_story_rolling_platforms", None)) and self._has_active_story_rolling_platforms())
            or (callable(getattr(self, "_has_active_story_reopen_retries", None)) and self._has_active_story_reopen_retries())
            or (callable(getattr(self, "_has_active_wave_replacements", None)) and self._has_active_wave_replacements())
        )
        if is_draining and is_active:
            self._rh_stop_confirm_seq = int(getattr(self, "_rh_stop_confirm_seq", 0) or 0) + 1
            btn.setText("⏳ 收尾中(强停)")
            btn.setStyleSheet(
                "QPushButton { background: #D97706; color: #FFFFFF; font-weight: bold; "
                "padding: 3px 9px; border-radius: 5px; border: none; }"
                "QPushButton:hover { background: #B45309; }"
            )
            btn.setToolTip("不再派发新任务，正等待在途 Muse 视频自动下载归位；再次点击将强制立即中止")
            return
        if just_stopped and not is_active:
            self._rh_stop_confirm_seq = int(getattr(self, "_rh_stop_confirm_seq", 0) or 0) + 1
            seq = self._rh_stop_confirm_seq
            btn.setText("✓ 已停止")
            btn.setStyleSheet(
                "QPushButton { background: #475569; color: #FFFFFF; font-weight: bold; "
                "padding: 3px 9px; border-radius: 5px; border: none; }"
                "QPushButton:hover { background: #334155; }"
            )
            btn.setToolTip("已收到停止指令，当前托管已停止")

            def _settle(expected_seq=seq):
                if int(getattr(self, "_rh_stop_confirm_seq", 0) or 0) == expected_seq:
                    self._sync_rh_run_stop_buttons(just_stopped=False)

            QTimer.singleShot(2500, _settle)
            return

        if is_active:
            self._rh_stop_confirm_seq = int(getattr(self, "_rh_stop_confirm_seq", 0) or 0) + 1
            btn.setText("⏹ 停止")
            btn.setStyleSheet(
                "QPushButton { background: #DC2626; color: #FFFFFF; font-weight: bold; "
                "padding: 3px 9px; border-radius: 5px; border: none; }"
                "QPushButton:hover { background: #B91C1C; }"
            )
            btn.setToolTip("点击立即停止当前托管任务与调度")
        else:
            # 若刚点击停止且仍在 2.5s 确认期内，不提前刷回空闲样式
            if btn.text() == "✓ 已停止":
                return
            btn.setText("⏹ 停止")
            btn.setStyleSheet(
                "QPushButton { background: #94A3B8; color: #FFFFFF; font-weight: bold; "
                "padding: 3px 9px; border-radius: 5px; border: none; }"
                "QPushButton:hover { background: #64748B; }"
            )
            btn.setToolTip("当前未在运行托管任务")

    def on_rh_stop_run(self, _checked: bool = False, *, force: bool = False):
        in_flight_muse = [
            t for t in self.rh_tasks
            if normalize_story_platform(t.get("platform")) == STORY_PLATFORM_MUSE
            and t.get("status") in ("生成中", "下载中")
        ]
        # 第一击：若仍有正在云端生成/下载中的 Muse 视频，进入优雅收尾模式（停止发新，等完自动下载归位）
        if not force and not getattr(self, "_rh_draining_stop", False) and in_flight_muse:
            self._rh_draining_stop = True
            self.rh_running = True
            # 停止除 Muse 在途外的所有平台波次与排队启动
            if self._muse_wave_scheduler and hasattr(self._muse_wave_scheduler, "stop_new_launches_only"):
                self._muse_wave_scheduler.stop_new_launches_only()
            for other_sched in (
                self._dola_wave_scheduler,
                self._pixverse_wave_scheduler,
                self._rh_wave_scheduler,
                self._flow_wave_scheduler,
            ):
                if other_sched is not None:
                    try:
                        other_sched.stop()
                    except Exception:
                        pass
            self._story_flow_points_wait_timer.stop()
            self._story_rh_wave_wait_timer.stop()
            self._story_rh_wave_wait_ctx = None
            self._story_post_wave_points_timer.stop()
            self._story_post_wave_points_state = None
            self._clear_story_wave_replacements()
            self._clear_story_reopen_retries()
            if hasattr(self, "_story_rolling_retry_tasks"):
                self._story_rolling_retry_tasks.clear()
            self._story_flow_upload_queue = []
            self._story_flow_active_upload_cid = ""
            self._story_flow_pending_uploads.clear()
            self._muse_focus_baton_cid = ""
            self._muse_focus_baton_until = 0.0
            self.stop_rh_cruise("⏳ 优雅收尾停止中，巡航已同步停止")
            _mw_ref = getattr(self, "mw", None) or getattr(self, "main_window", None)
            colab_sched = getattr(_mw_ref, "colab_scheduler", None) if _mw_ref else None
            if colab_sched is not None and hasattr(colab_sched, "cancel_all_tasks"):
                try:
                    colab_sched.cancel_all_tasks()
                except Exception:
                    pass
            in_flight_cids = {str(t.get("cid") or "").strip() for t in in_flight_muse if t.get("cid")}
            for t in self.rh_tasks:
                if t.get("status") in ("待发送", "排队中", "已发送", "上传提交中", "上传参考图中", "换号重试...", "关窗重开重试...", "等待关窗重开..."):
                    t["status"] = "失败"
                    t["result_msg"] = "已停止(未进入生成)"
                elif t.get("status") in ("生成中", "下载中") and normalize_story_platform(t.get("platform")) != STORY_PLATFORM_MUSE:
                    t["status"] = "失败"
                    t["result_msg"] = "已手动停止"
            for c in self._story_all_clients():
                cid_c = str(c.get("client_id") or "").strip()
                if self.plugin_server and cid_c:
                    if cid_c in in_flight_cids:
                        self.plugin_server.send_rpc_action(cid_c, "stop_tasks", {"graceful": True})
                    else:
                        self.plugin_server.send_rpc_action(cid_c, "stop_tasks", {"force": True})
            self._log_rh(
                f"⏳ 已进入优雅收尾停止：不再派发新任务/开新浏览器，等待 {len(in_flight_muse)} 个在途 Muse 视频完成后自动下载归位（再次点击「收尾中(强停)」可强制中止）"
            )
            self._sync_rh_run_stop_buttons()
            self._refresh_rh_clients()
            return

        # 强制停止 / 无在途 Muse 任务时立即彻底中止
        self._rh_draining_stop = False
        self.stop_rh_wave()
        try:
            from services.browser_launcher import get_browser_lease_manager
            get_browser_lease_manager().release_owner(self._manual_lease_owner_id)
        except Exception:
            pass
        self.rh_running = False
        self._clear_all_submitting_batches()
        self._muse_focus_baton_cid = ""
        self._muse_focus_baton_until = 0.0
        self._muse_probe_last_activate_at.clear()
        self._story_flow_upload_queue = []
        self._story_flow_active_upload_cid = ""
        self._story_flow_pending_uploads.clear()
        self._clear_story_wave_replacements()
        self._clear_story_reopen_retries()
        self.stop_rh_cruise("⏹ 托管任务已停止，巡航同步停止")
        _mw_ref = getattr(self, "mw", None) or getattr(self, "main_window", None)
        colab_sched = getattr(_mw_ref, "colab_scheduler", None) if _mw_ref else None
        if colab_sched is not None and hasattr(colab_sched, "cancel_all_tasks"):
            try:
                colab_sched.cancel_all_tasks()
            except Exception:
                pass
        for c in self._story_all_clients():
            if self.plugin_server:
                self.plugin_server.send_rpc_action(c["client_id"], "stop_tasks", {"force": True})
        for t in self.rh_tasks:
            if t.get("status") in ("待发送", "排队中", "已发送", "上传提交中", "上传参考图中", "生成中", "下载中", "换号重试...", "关窗重开重试...", "等待关窗重开..."):
                t["status"] = "失败"
                t["result_msg"] = "已手动停止"
        self._log_rh("⏹ 已停止双平台故事视频托管生成")
        self._sync_rh_run_stop_buttons(just_stopped=True)
        self._refresh_rh_clients()

    def _on_rh_client_disconnected(self, client_id: str):
        if client_id:
            self._release_muse_focus_baton(client_id, trigger_next=True)
        if client_id and client_id in self._story_retired_cids:
            self._schedule_rh_refresh()
            return
        # 关窗重开重试：预期中的主动关闭断线，标记已确认关闭并等待冷却后重开，绝不二次判败
        if client_id and (
            client_id in self._story_reopen_closing_cids
            or any(str(e.get("old_cid") or "") == client_id for e in self._story_reopen_retries.values())
        ):
            now_mono = time.monotonic()
            for entry in self._story_reopen_retries.values():
                if str(entry.get("old_cid") or "") == client_id and not entry.get("saw_disconnect"):
                    entry["saw_disconnect"] = True
                    entry["closed_confirmed_at"] = now_mono
                    cd = float(entry.get("cooldown_sec", self._reopen_cooldown_sec) or 0.0)
                    entry["relaunch_at"] = max(float(entry.get("relaunch_at") or 0.0), now_mono + cd)
            released_flow_up_reopen = False
            if self._story_flow_active_upload_cid == client_id:
                self._story_flow_active_upload_cid = ""
                released_flow_up_reopen = True
            for up_id, uinfo in list(self._story_flow_pending_uploads.items()):
                if uinfo.get("cid") == client_id:
                    self._story_flow_pending_uploads.pop(up_id, None)
            if released_flow_up_reopen and self.rh_running:
                QTimer.singleShot(300, self._pump_next_story_flow_upload)
            self._schedule_rh_refresh()
            return
        # 单窗滚动模式：若正在探测登录/积分或收尾刷新积分时断开，立即单独回收该窗并触发补开
        if client_id and client_id in self._story_rolling_probes:
            pctx = self._story_rolling_probes.pop(client_id, None) or {}
            if not self._story_rolling_probes:
                self._story_rolling_probe_timer.stop()
            self._retire_story_rolling_client(
                pctx.get("platform") or STORY_PLATFORM_RUNNINGHUB,
                client_id,
                reason="探测期间连接断开",
                close_browser=True,
            )
            self._schedule_rh_refresh()
            return
        if client_id and client_id in self._story_rolling_post_points:
            pctx = self._story_rolling_post_points.pop(client_id, None) or {}
            if not self._story_rolling_post_points:
                self._story_rolling_post_points_timer.stop()
            self._retire_story_rolling_client(
                STORY_PLATFORM_FLOW,
                client_id,
                reason=str(pctx.get("reason") or "单窗任务完成"),
                close_browser=pctx.get("close_browser"),
            )
            self._schedule_rh_refresh()
            return
        changed = False
        released_lock = False
        released_flow_up = False
        soft_paused = False
        interrupted_tasks = []
        if self._story_flow_active_upload_cid == client_id:
            self._story_flow_active_upload_cid = ""
            released_flow_up = True
        for up_id, uinfo in list(self._story_flow_pending_uploads.items()):
            if uinfo.get("cid") == client_id:
                self._story_flow_pending_uploads.pop(up_id, None)
        for t in self.rh_tasks:
            if t.get("cid") != client_id:
                continue
            cur_st = t.get("status")
            if (
                cur_st in ("待发送", "已发送", "上传提交中", "上传参考图中")
                and not t.get("_failover_pending")
                and not t.get("_reopen_retry_pending")
                and not (
                    normalize_story_platform(t.get("platform")) == STORY_PLATFORM_MUSE
                    and cur_st == "待发送"
                    and float(t.get("_muse_nav_wait_until") or 0.0) > time.monotonic()
                )
            ):
                t["status"] = "连接断开"
                t["result_msg"] = "浏览器连接断开"
                changed = True
                interrupted_tasks.append(t)
                if t.get("batch_id") and self._clear_submitting_batch_by_id(str(t.get("batch_id") or "")):
                    released_lock = True
            elif cur_st == "生成中":
                # 已完成提交、云端渲染中的任务遇到短暂 WS 波动/重连时保持「生成中」，避免直接中断循环巡航与下载等待
                t["_reconnecting"] = True
                t["result_msg"] = "浏览器短暂断线，等待重连或下轮巡航唤醒..."
                soft_paused = True
        if changed:
            self._log_rh(f"⚠️ 浏览器 {client_id} 在提交阶段断开连接")
            if interrupted_tasks and self.rh_running:
                self._handle_story_task_failure_in_wave(
                    interrupted_tasks,
                    client_id,
                    reason="浏览器在提交/上传阶段断开连接",
                    is_browser_issue=False,
                    check_done=False,
                )
        elif soft_paused:
            self._log_rh(f"⚠️ 浏览器 {client_id} 暂时断开，已提交的云端生成任务保持等待并继续循环巡航")
        if released_lock and self.rh_running:
            QTimer.singleShot(500, self._dispatch_next_rh_task)
        if released_flow_up and self.rh_running:
            QTimer.singleShot(400, self._pump_next_story_flow_upload)
        self._schedule_rh_refresh()
        self._check_rh_all_done()

    def _rh_browser_group_stats(self) -> tuple[list[str], dict[str, int], int, int]:
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        bm_model = (getattr(self.mw, "browser_manager_model", None) if self.mw else None) or (
            getattr(bm_tab, "model", None) if bm_tab else None
        )
        if not bm_model:
            return ["默认分组"], {}, 0, 0
        enabled_profiles = [p for p in bm_model.profiles if p.get("enabled", True)]
        counts: dict[str, int] = {g: 0 for g in bm_model.groups}
        for p in enabled_profiles:
            for g in (bm_model.get_profile_groups(p) if hasattr(bm_model, "get_profile_groups") else [p.get("group") or "默认分组"]):
                counts[g] = counts.get(g, 0) + 1
        checked_cnt = len(bm_tab.get_profiles_for_wave(only_checked=True)) if (bm_tab and getattr(bm_tab, "_checked_ids", None)) else 0
        return list(bm_model.groups), counts, checked_cnt, len(enabled_profiles)

    def refresh_rh_browser_group_combo(self):
        groups, counts, checked_cnt, total_cnt = self._rh_browser_group_stats()
        for combo, attr in (
            (getattr(self, "combo_dola_browser_group", None), "dola_wave_group"),
            (getattr(self, "combo_pixverse_browser_group", None), "pixverse_wave_group"),
            (getattr(self, "combo_rh_browser_group", None), "rh_wave_group"),
            (getattr(self, "combo_flow_browser_group", None), "flow_wave_group"),
        ):
            if combo is None:
                continue
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(f"🌐 全部启用 ({total_cnt})", "__ALL__")
            if checked_cnt > 0:
                combo.addItem(f"☑️ 已勾选分身 ({checked_cnt})", "__CHECKED__")
            for g in groups:
                combo.addItem(f"📁 {g} ({counts.get(g, 0)})", g)
            cur_val = getattr(self, attr, "__ALL__")
            idx = combo.findData(cur_val)
            if idx < 0:
                idx = 0
                setattr(self, attr, "__ALL__")
            combo.setCurrentIndex(idx)
            combo.blockSignals(False)

    def _on_dola_browser_group_changed(self, _idx: int):
        if not hasattr(self, "combo_dola_browser_group"):
            return
        val = self.combo_dola_browser_group.currentData()
        if val:
            self.dola_wave_group = str(val)
            if self.cm:
                self.cm.story_dola_browser_group = self.dola_wave_group
                self.cm.save()

    def _on_pixverse_browser_group_changed(self, _idx: int):
        if not hasattr(self, "combo_pixverse_browser_group"):
            return
        val = self.combo_pixverse_browser_group.currentData()
        if val:
            self.pixverse_wave_group = str(val)
            if self.cm:
                self.cm.story_pixverse_browser_group = self.pixverse_wave_group
                self.cm.save()

    def _on_rh_browser_group_changed(self, _idx: int):
        if not hasattr(self, "combo_rh_browser_group"):
            return
        val = self.combo_rh_browser_group.currentData()
        if val:
            self.rh_wave_group = str(val)
            if self.cm:
                self.cm.story_rh_browser_group = self.rh_wave_group
                self.cm.save()

    def _on_flow_browser_group_changed(self, _idx: int):
        if not hasattr(self, "combo_flow_browser_group"):
            return
        val = self.combo_flow_browser_group.currentData()
        if val:
            self.flow_wave_group = str(val)
            if self.cm:
                self.cm.story_flow_browser_group = self.flow_wave_group
                self.cm.save()

    def _story_task_key(self, t: dict | None) -> str:
        if not isinstance(t, dict):
            return ""
        return str(t.get("task_id") or t.get("segment_name") or "").strip()

    def _is_task_still_in_flight(self, t: dict | None) -> bool:
        if not isinstance(t, dict):
            return False
        if t.get("_failover_pending") or t.get("_reopen_retry_pending"):
            return True
        st = str(t.get("status") or "")
        return (
            st in (
                "待发送", "排队中", "已发送", "上传提交中", "上传参考图中",
                "生成中", "下载中", "观察催促中", "补发催促中",
                "换号重试...", "关窗重开重试...", "等待关窗重开...",
            )
            or st.startswith("等待重试")
        )

    def _get_wave_scheduler_for_platform(self, platform: str = ""):
        norm = normalize_story_platform(platform or self._story_wave_current_phase or STORY_PLATFORM_RUNNINGHUB)
        if norm == STORY_PLATFORM_MUSE:
            return self._muse_wave_scheduler
        if norm == STORY_PLATFORM_DOLA:
            return self._dola_wave_scheduler
        if norm == STORY_PLATFORM_PIXVERSE:
            return self._pixverse_wave_scheduler
        if norm == STORY_PLATFORM_FLOW:
            if self._flow_wave_scheduler is not None:
                return self._flow_wave_scheduler
            if STORY_PLATFORM_RUNNINGHUB not in self._story_wave_active_platforms:
                return self._rh_wave_scheduler
            return None
        return self._rh_wave_scheduler

    def _get_wave_ready_cids_for_platform(self, platform: str = "") -> set:
        norm = normalize_story_platform(platform or self._story_wave_current_phase or STORY_PLATFORM_RUNNINGHUB)
        if norm == STORY_PLATFORM_MUSE:
            return self._muse_wave_ready_cids
        if norm == STORY_PLATFORM_DOLA:
            return self._dola_wave_ready_cids
        if norm == STORY_PLATFORM_PIXVERSE:
            return self._pixverse_wave_ready_cids
        if norm == STORY_PLATFORM_FLOW:
            if self._flow_wave_ready_cids:
                return self._flow_wave_ready_cids
            if STORY_PLATFORM_RUNNINGHUB not in self._story_wave_active_platforms:
                return self._rh_wave_ready_cids
            return self._flow_wave_ready_cids
        return self._rh_wave_ready_cids

    def _update_dual_wave_status(self, platform: str, txt: str):
        norm = normalize_story_platform(platform)
        self._story_wave_status_by_plat[norm] = str(txt or "").strip()
        if not hasattr(self, "lbl_rh_wave_status"):
            return
        tag_map = {
            STORY_PLATFORM_MUSE: "🎨Muse",
            STORY_PLATFORM_DOLA: "🌱Dola",
            STORY_PLATFORM_PIXVERSE: "🎞️PX",
            STORY_PLATFORM_FLOW: "🌊Flow",
            STORY_PLATFORM_RUNNINGHUB: "⚡H3",
        }
        active_or_seen = [
            p for p in (STORY_PLATFORM_MUSE, STORY_PLATFORM_DOLA, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_FLOW, STORY_PLATFORM_RUNNINGHUB)
            if self._story_wave_status_by_plat.get(p)
        ]
        if len(active_or_seen) >= 2:
            parts = [f"{tag_map.get(p, p)}: {self._story_wave_status_by_plat[p]}" for p in active_or_seen]
            self.lbl_rh_wave_status.setText(" | ".join(parts))
        else:
            self.lbl_rh_wave_status.setText(str(txt or ""))

    def _can_wave_hot_replace(self, platform: str = "") -> bool:
        if not self.rh_wave_active or not self.rh_running:
            return False
        if platform:
            if self._is_story_rolling_platform(platform):
                return True
            scheds = [self._get_wave_scheduler_for_platform(platform)]
        else:
            if self._has_active_story_rolling_platforms():
                return True
            scheds = [self._muse_wave_scheduler, self._dola_wave_scheduler, self._pixverse_wave_scheduler, self._rh_wave_scheduler, self._flow_wave_scheduler]
        for sched in scheds:
            if (
                sched is not None
                and callable(getattr(sched, "is_active", None))
                and sched.is_active()
                and callable(getattr(sched, "close_and_replace_client", None))
            ):
                return True
        return False

    def _has_active_wave_replacements(self, platform: str = "") -> bool:
        norm = normalize_story_platform(platform) if platform else ""
        if norm:
            q_has = any(self._story_replacement_platforms.get(tag) == norm for tag in self._story_replacement_queues)
            p_has = any((ctx or {}).get("platform") == norm for ctx in self._story_replacement_probes.values())
            sched = self._get_wave_scheduler_for_platform(norm)
            sched_pending = bool(
                sched is not None
                and callable(getattr(sched, "has_pending_replacements", None))
                and sched.has_pending_replacements()
            )
            return bool(q_has or p_has or sched_pending)
        sched_pending = False
        for sched in (self._muse_wave_scheduler, self._dola_wave_scheduler, self._pixverse_wave_scheduler, self._rh_wave_scheduler, self._flow_wave_scheduler):
            if (
                sched is not None
                and callable(getattr(sched, "has_pending_replacements", None))
                and sched.has_pending_replacements()
            ):
                sched_pending = True
                break
        return bool(self._story_replacement_queues or self._story_replacement_probes or sched_pending)

    def _clear_story_wave_replacements(self, platform: str = ""):
        norm = normalize_story_platform(platform) if platform else ""
        if not norm:
            if hasattr(self, "_story_replacement_probe_timer") and self._story_replacement_probe_timer:
                self._story_replacement_probe_timer.stop()
            self._story_replacement_queues.clear()
            self._story_replacement_platforms.clear()
            self._story_replacement_probes.clear()
            self._story_retired_cids.clear()
            for t in self.rh_tasks:
                t.pop("_failover_pending", None)
            return
        for tag in [k for k, p in list(self._story_replacement_platforms.items()) if p == norm]:
            self._story_replacement_queues.pop(tag, None)
            self._story_replacement_platforms.pop(tag, None)
            self._story_replacement_probes.pop(tag, None)
        for tag in [k for k, ctx in list(self._story_replacement_probes.items()) if (ctx or {}).get("platform") == norm]:
            self._story_replacement_probes.pop(tag, None)
        if not self._story_replacement_probes and hasattr(self, "_story_replacement_probe_timer") and self._story_replacement_probe_timer:
            self._story_replacement_probe_timer.stop()
        for t in self.rh_tasks:
            if normalize_story_platform(t.get("platform")) == norm:
                t.pop("_failover_pending", None)

    def _reset_story_task_fail_tracking(self):
        self._story_task_fail_counts.clear()
        self._story_quarantined_task_ids.clear()

    def _clear_task_failure_streak(self, t: dict | None):
        if not isinstance(t, dict):
            return
        t.pop("_failover_pending", None)
        t.pop("_rolling_retry_waiting", None)
        t.pop("_reopen_retry_pending", None)
        t.pop("_deferred_reopen_cid", None)
        t.pop("_deferred_reopen_reason", None)
        tid = self._story_task_key(t)
        if tid:
            self._story_task_fail_counts.pop(tid, None)
            self._story_quarantined_task_ids.discard(tid)

    def _build_story_wave_profile_filter(self, platform: str, min_points: int = 0):
        bm_model = self._get_bm_model()
        if not bm_model:
            return None
        norm_plat = normalize_story_platform(platform)
        if norm_plat == STORY_PLATFORM_MUSE:
            def _muse_ok(prof: dict) -> bool:
                try:
                    if callable(getattr(bm_model, "is_muse_available", None)):
                        return bool(bm_model.is_muse_available(prof))
                except Exception:
                    pass
                return True
            return _muse_ok
        if norm_plat == STORY_PLATFORM_DOLA:
            def _dola_ok(prof: dict) -> bool:
                try:
                    if callable(getattr(bm_model, "is_dola_available", None)):
                        return bool(bm_model.is_dola_available(prof))
                except Exception:
                    pass
                return True
            return _dola_ok
        if norm_plat == STORY_PLATFORM_PIXVERSE:
            def _px_ok(prof: dict) -> bool:
                try:
                    if callable(getattr(bm_model, "is_pixverse_not_logged_in", None)) and bm_model.is_pixverse_not_logged_in(prof):
                        return False
                    if callable(getattr(bm_model, "is_pixverse_used_today", None)) and bm_model.is_pixverse_used_today(prof):
                        return False
                except Exception:
                    pass
                return True
            return _px_ok
        if norm_plat == STORY_PLATFORM_RUNNINGHUB:
            def _rh_ok(prof: dict) -> bool:
                try:
                    if callable(getattr(bm_model, "is_rh_not_logged_in", None)) and bm_model.is_rh_not_logged_in(prof):
                        return False
                    if callable(getattr(bm_model, "is_rh_used_today", None)) and bm_model.is_rh_used_today(prof):
                        return False
                except Exception:
                    pass
                return True
            return _rh_ok
        if norm_plat == STORY_PLATFORM_FLOW:
            need_pts = max(1, int(min_points or 0))
            def _flow_ok(prof: dict) -> bool:
                try:
                    if callable(getattr(bm_model, "filter_and_order_flow_profiles_for_wave", None)):
                        kept, _skipped = bm_model.filter_and_order_flow_profiles_for_wave([prof], min_points=need_pts)
                        return bool(kept)
                except Exception:
                    pass
                return True
            return _flow_ok
        return None

    def _pop_next_unallocated_pending_tasks(self, platform: str, limit: int = 1) -> list[dict]:
        if limit <= 0 or getattr(self, "_rh_draining_stop", False):
            return []
        self._ensure_projects_indexed_for_scheduling()
        all_checked = bool((self._rh_wave_cfg or {}).get("all_projects", True))
        targets = self._checked_projects() if all_checked else ([self.current_project] if self.current_project else [])
        if not targets:
            return []
        payload = build_runninghub_tasks_payload(
            targets,
            only_incomplete=True,
            defaults=self._current_rh_defaults(),
            platform_filter=platform,
        )
        existing_ids = {self._story_task_key(t) for t in self.rh_tasks if self._story_task_key(t)}
        picked: list[dict] = []
        for t in (payload.get("tasks") or []):
            if t.get("engine_blocked"):
                continue
            tid = self._story_task_key(t)
            if not tid or tid in existing_ids or tid in self._story_quarantined_task_ids:
                continue
            t_item = dict(t)
            t_item["cid"] = ""
            t_item["iid"] = ""
            t_item["browser_label"] = "🔄 等待新浏览器..."
            t_item["status"] = "待发送"
            t_item["result_msg"] = ""
            picked.append(t_item)
            existing_ids.add(tid)
            if len(picked) >= limit:
                break
        return picked

    def _request_story_wave_replacement(
        self,
        tasks: list[dict],
        old_cid: str,
        *,
        reason: str = "",
        close_old: bool = True,
        request_replacement: bool = True,
        platform: str = "",
    ) -> dict:
        plat = normalize_story_platform(
            platform
            or (tasks[0].get("platform") if tasks else "")
            or self._story_wave_current_phase
            or STORY_PLATFORM_RUNNINGHUB
        )
        sched = self._get_wave_scheduler_for_platform(plat)
        if not sched or not callable(getattr(sched, "close_and_replace_client", None)):
            return {"closed": False, "replacing": False, "exhausted": True, "reason": "调度器不支持热补位"}
        if close_old and old_cid:
            self._get_wave_ready_cids_for_platform(plat).discard(old_cid)
            self._rh_wave_ready_cids.discard(old_cid)
            self._flow_wave_ready_cids.discard(old_cid)
            self._story_retired_cids.add(old_cid)
        if not request_replacement or not tasks:
            return sched.close_and_replace_client(
                old_cid,
                tag="",
                reason=reason,
                close_old=close_old,
                request_replacement=False,
            )
        import uuid as _uuid
        rep_tag = f"rep_{_uuid.uuid4().hex[:10]}"
        self._story_replacement_queues[rep_tag] = list(tasks)
        self._story_replacement_platforms[rep_tag] = plat
        res = sched.close_and_replace_client(
            old_cid,
            tag=rep_tag,
            reason=reason,
            close_old=close_old,
            request_replacement=True,
        )
        if isinstance(res, dict) and res.get("exhausted") and rep_tag in self._story_replacement_queues:
            self._on_rh_wave_replacement_exhausted(rep_tag, str(res.get("reason") or "浏览器池已耗尽"))
        return res if isinstance(res, dict) else {}

    def _chain_story_replacement(self, tag: str, bad_cid: str, *, reason: str = "", platform: str = ""):
        tasks = self._story_replacement_queues.get(tag) or []
        plat = normalize_story_platform(
            platform
            or self._story_replacement_platforms.get(tag)
            or (tasks[0].get("platform") if tasks else "")
            or self._story_wave_current_phase
            or STORY_PLATFORM_RUNNINGHUB
        )
        sched = self._get_wave_scheduler_for_platform(plat)
        if bad_cid:
            self._rh_wave_ready_cids.discard(bad_cid)
            self._flow_wave_ready_cids.discard(bad_cid)
            self._story_retired_cids.add(bad_cid)
        if not sched or not callable(getattr(sched, "close_and_replace_client", None)):
            self._on_rh_wave_replacement_exhausted(tag, reason or "浏览器池已耗尽")
            return
        res = sched.close_and_replace_client(
            bad_cid,
            tag=tag,
            reason=reason,
            close_old=bool(bad_cid),
            request_replacement=True,
        )
        if isinstance(res, dict) and res.get("exhausted") and tag in self._story_replacement_queues:
            self._on_rh_wave_replacement_exhausted(tag, str(res.get("reason") or reason or "浏览器池已耗尽"))

    # ──────────────────────────────────────────────
    # 失败关窗重开重试引擎（手动模式 / 单窗并发 / 波次模式统一生效）：
    # 任何原因导致任务失败 → 仅关闭该失败浏览器 → 冷却后重新打开同一浏览器 → 重试 1 次；
    # 若重开重试后仍失败，则标记「已跳过(重试失败)」并继续执行其他任务，绝不干扰健康兄弟浏览器！
    # ──────────────────────────────────────────────
    def _story_clients_for_platform(self, platform: str) -> list[dict]:
        norm = normalize_story_platform(platform)
        if norm == STORY_PLATFORM_FLOW:
            return self._flow_clients()
        if norm == STORY_PLATFORM_MUSE:
            return self._muse_clients()
        if norm == STORY_PLATFORM_DOLA:
            return self._dola_clients()
        if norm == STORY_PLATFORM_PIXVERSE:
            return self._pixverse_clients()
        return self._rh_clients()

    def _has_active_story_reopen_retries(self, platform: str = "") -> bool:
        norm = normalize_story_platform(platform) if platform else ""
        if norm:
            if any((e or {}).get("platform") == norm for e in self._story_reopen_retries.values()):
                return True
            return any(
                normalize_story_platform(t.get("platform")) == norm and t.get("_reopen_retry_pending")
                for t in self.rh_tasks
            )
        return bool(
            self._story_reopen_retries
            or any(t.get("_reopen_retry_pending") for t in self.rh_tasks)
        )

    def _clear_story_reopen_retries(self, platform: str = ""):
        norm = normalize_story_platform(platform) if platform else ""
        if not norm:
            if hasattr(self, "_story_reopen_timer") and self._story_reopen_timer:
                self._story_reopen_timer.stop()
            self._story_reopen_retries.clear()
            self._story_reopen_closing_cids.clear()
            self._story_force_clean_cids.clear()
            for t in self.rh_tasks:
                t.pop("_reopen_retry_pending", None)
                t.pop("_deferred_reopen_cid", None)
                t.pop("_deferred_reopen_reason", None)
            return
        for rid in [k for k, e in list(self._story_reopen_retries.items()) if (e or {}).get("platform") == norm]:
            e = self._story_reopen_retries.pop(rid, None) or {}
            if e.get("old_cid"):
                self._story_reopen_closing_cids.discard(str(e["old_cid"]))
            if e.get("new_cid"):
                self._story_force_clean_cids.discard(str(e["new_cid"]))
        if not self._story_reopen_retries and hasattr(self, "_story_reopen_timer") and self._story_reopen_timer:
            self._story_reopen_timer.stop()
        for t in self.rh_tasks:
            if normalize_story_platform(t.get("platform")) == norm:
                t.pop("_reopen_retry_pending", None)
                t.pop("_deferred_reopen_cid", None)
                t.pop("_deferred_reopen_reason", None)

    def _resolve_story_profile_for_cid(self, cid: str, platform: str) -> tuple[dict | None, str, object | None]:
        """解析任意 cid 对应的浏览器分身配置、profile_id 与所属波次调度器（手动模式返回 sched=None）。"""
        cid_s = str(cid or "").strip()
        norm_plat = normalize_story_platform(platform)
        sched = self._get_wave_scheduler_for_platform(norm_plat) if self.rh_wave_active else None
        if sched is not None and callable(getattr(sched, "is_active", None)) and sched.is_active():
            if callable(getattr(sched, "get_profile_for_client", None)):
                prof, pid_s = sched.get_profile_for_client(cid_s)
                if isinstance(prof, dict):
                    return dict(prof), str(pid_s or prof.get("id") or ""), sched
        plan_entry = (self.rh_plan or {}).get(cid_s) if cid_s else None
        if isinstance(plan_entry, dict) and isinstance(plan_entry.get("profile"), dict):
            prof = dict(plan_entry["profile"])
            pid_s = str(prof.get("id") or "")
            use_sched = sched if (sched is not None and callable(getattr(sched, "is_active", None)) and sched.is_active()) else None
            return prof, pid_s, use_sched
        bm_model = self._get_bm_model()
        if bm_model and callable(getattr(bm_model, "match_client_to_profile", None)):
            c_info = self.plugin_server.get_client(cid_s) if (self.plugin_server and cid_s) else None
            if not isinstance(c_info, dict) and isinstance(plan_entry, dict):
                c_info = plan_entry.get("client_info")
            if not isinstance(c_info, dict) and isinstance(plan_entry, dict) and plan_entry.get("iid"):
                c_info = {"client_id": cid_s, "instance_id": plan_entry.get("iid"), "email": plan_entry.get("email") or ""}
            if isinstance(c_info, dict):
                mp = bm_model.match_client_to_profile(c_info)
                if isinstance(mp, dict):
                    use_sched = sched if (sched is not None and callable(getattr(sched, "is_active", None)) and sched.is_active()) else None
                    return dict(mp), str(mp.get("id") or ""), use_sched
        return None, "", None

    def _effective_reopen_url_for_profile(self, prof: dict, platform: str, cid: str = "") -> str:
        norm_plat = normalize_story_platform(platform)
        bm_model = self._get_bm_model()
        if bm_model and callable(getattr(bm_model, "get_effective_url", None)):
            try:
                u = str(bm_model.get_effective_url(prof, norm_plat) or "").strip()
                if u:
                    return u
            except Exception:
                pass
        plan_entry = (self.rh_plan or {}).get(cid) if cid else None
        if isinstance(plan_entry, dict) and str(plan_entry.get("url") or "").strip():
            return str(plan_entry["url"]).strip()
        if norm_plat == STORY_PLATFORM_FLOW:
            return str((prof or {}).get("flow_url") or "https://labs.google/fx/zh/tools/flow")
        if norm_plat == STORY_PLATFORM_MUSE:
            return str((prof or {}).get("muse_url") or "https://muse.ai/thread/new")
        if norm_plat == STORY_PLATFORM_DOLA:
            return str((prof or {}).get("dola_url") or "https://www.dola.com/chat/")
        if norm_plat == STORY_PLATFORM_PIXVERSE:
            return str((prof or {}).get("pixverse_url") or "https://app.pixverse.ai/")
        return str((prof or {}).get("runninghub_url") or "https://www.runninghub.ai/runow/")

    def _clear_rh_local_used_marks(self, cid: str = "", iid: str = ""):
        if cid:
            self._rh_used_cids.discard(str(cid))
        if iid:
            self._rh_used_cids.discard(str(iid))

    def _mark_tasks_skipped_after_retry(
        self,
        tasks: list[dict],
        *,
        status: str = "已跳过(重试失败)",
        reason: str = "",
        log_prefix: str = "",
    ):
        why_txt = str(reason or "重试仍失败").strip()
        for t in tasks:
            tid = self._story_task_key(t)
            if tid:
                self._story_quarantined_task_ids.add(tid)
            t.pop("_failover_pending", None)
            t.pop("_reopen_retry_pending", None)
            t.pop("_deferred_reopen_cid", None)
            t.pop("_deferred_reopen_reason", None)
            t.pop("_rolling_retry_waiting", None)
            t["status"] = status
            t["batch_id"] = ""
            t["result_msg"] = why_txt
            seg_lbl = t.get("segment_name") or tid
            prefix = f"{log_prefix} " if log_prefix else ""
            self._log_rh(f"⏭️ {prefix}[{seg_lbl}] {why_txt}")

    def _start_story_reopen_retry(
        self,
        tasks: list[dict],
        cid: str,
        prof: dict,
        pid: str,
        sched,
        platform: str,
        reason: str,
    ) -> bool:
        """仅关闭该失败浏览器并在冷却后重新打开同一浏览器执行 1 次重试，绝不干扰其他运行中的兄弟浏览器。"""
        import uuid as _uuid
        from services.browser_launcher import (
            close_browser_profile,
            get_browser_lease_manager,
            is_profile_safe_to_close,
        )

        cid_s = str(cid or "").strip()
        pid_s = str(pid or (prof or {}).get("id") or "").strip()
        norm_plat = normalize_story_platform(platform)
        why_txt = str(reason or "执行失败").strip()
        label = (
            (prof or {}).get("remark")
            or (prof or {}).get("display_name")
            or (prof or {}).get("profile_dir")
            or ((self.rh_plan or {}).get(cid_s) or {}).get("label")
            or cid_s
            or pid_s
        )
        plan_entry = (self.rh_plan or {}).get(cid_s) or {}
        old_iid = str(
            plan_entry.get("iid")
            or (tasks[0].get("iid") if tasks else "")
            or (prof or {}).get("instance_id")
            or ""
        ).strip()

        # 清除该窗口在本轮运行中的临时状态，避免干扰重开重试
        if norm_plat == STORY_PLATFORM_RUNNINGHUB:
            self._clear_rh_local_used_marks(cid_s, old_iid)
        if cid_s:
            self._story_reopen_closing_cids.add(cid_s)
            self._story_rolling_probes.pop(cid_s, None)
            self._story_rolling_post_points.pop(cid_s, None)
            self._story_rolling_closing_cids.discard(cid_s)
            self._story_rolling_cleaned_cids.discard(cid_s)
            if cid_s in self._story_flow_upload_queue:
                self._story_flow_upload_queue = [x for x in self._story_flow_upload_queue if x != cid_s]
            released_up = False
            if self._story_flow_active_upload_cid == cid_s:
                self._story_flow_active_upload_cid = ""
                released_up = True
            for up_id, uinfo in list(self._story_flow_pending_uploads.items()):
                if uinfo.get("cid") == cid_s:
                    self._story_flow_pending_uploads.pop(up_id, None)
            if released_up and self.rh_running:
                QTimer.singleShot(250, self._pump_next_story_flow_upload)

        # 关闭该失败浏览器（仅关闭这一窗，波次/单窗模式保留槽位与占用锁）
        use_sched = sched if (sched is not None and callable(getattr(sched, "is_active", None)) and sched.is_active()) else None
        protected_reason = ""
        if use_sched is not None and callable(getattr(use_sched, "close_client_for_reopen", None)):
            close_res = use_sched.close_client_for_reopen(cid_s, reason=why_txt)
            if isinstance(close_res, dict) and close_res.get("protected"):
                protected_reason = str(close_res.get("reason") or "其他模块占用")
        else:
            bm_model = self._get_bm_model()
            safe, busy_reason = is_profile_safe_to_close(
                prof,
                owner_id=self._manual_lease_owner_id,
                own_platform=norm_plat,
                plugin_server=self.plugin_server,
                model=bm_model,
                lease_manager=get_browser_lease_manager(),
            )
            if not safe:
                protected_reason = busy_reason or "其他模块占用"
                self._log_rh(
                    f"🛡️ [关窗重开保护] 浏览器 [{label}] 正被「{protected_reason}」占用，跳过强关以防误伤其他模块"
                )
            else:
                closer = self._story_reopen_close_fn or close_browser_profile
                closer(prof, self.plugin_server, cid_s)
                self._log_rh(f"🔄 [关窗重开重试] 已关闭失败浏览器 [{label}]（原因：{why_txt}），冷却后重新打开重试 1 次...")

        if protected_reason:
            if cid_s:
                self._story_reopen_closing_cids.discard(cid_s)
            self._mark_tasks_skipped_after_retry(
                tasks,
                status="已跳过(重试失败)",
                reason=f"首次失败（{why_txt}），但该浏览器正被「{protected_reason}」占用无法关闭重开，已跳过",
                log_prefix="[关窗保护]",
            )
            return True

        now_mono = time.monotonic()
        cooldown_sec = max(0.0, float(getattr(self, "_reopen_cooldown_sec", 2.5)))
        old_still_online = bool(cid_s and self.plugin_server and self.plugin_server.get_client(cid_s))
        connect_timeout = max(3, int((self._rh_wave_cfg or {}).get("connect_timeout_sec") or 60))
        target_url = self._effective_reopen_url_for_profile(prof, norm_plat, cid_s)

        for t in tasks:
            t.pop("_failover_pending", None)
            t.pop("_rolling_retry_waiting", None)
            t.pop("_deferred_reopen_cid", None)
            t.pop("_deferred_reopen_reason", None)
            t.pop("_browser_dl_fallback", None)
            t.pop("_reconnecting", None)
            t["_reopen_retry_pending"] = True
            t["batch_id"] = ""
            t["status"] = "关窗重开重试..."
            t["result_msg"] = f"首次失败（{why_txt}），已关闭原浏览器 [{label}]，正在重新打开同一浏览器重试（1/1）..."

        reopen_id = f"reopen_{_uuid.uuid4().hex[:8]}"
        self._story_reopen_retries[reopen_id] = {
            "id": reopen_id,
            "platform": norm_plat,
            "old_cid": cid_s,
            "old_iid": old_iid,
            "pid": pid_s,
            "profile": dict(prof),
            "label": str(label),
            "target_url": target_url,
            "tasks": list(tasks),
            "reason": why_txt,
            "sched": use_sched,
            "phase": "waiting_relaunch",
            "created_at": now_mono,
            "cooldown_sec": cooldown_sec,
            "saw_disconnect": not old_still_online,
            "closed_confirmed_at": 0.0 if old_still_online else now_mono,
            "relaunch_at": now_mono + cooldown_sec,
            "close_wait_deadline": now_mono + max(cooldown_sec + 0.5, float(getattr(self, "_reopen_close_wait_max_sec", 8.0))),
            "force_closed_fallback": False,
            "pre_cids": set(),
            "launched_at": 0.0,
            "connect_timeout_sec": connect_timeout,
            "new_cid": "",
            "probe_started_at": 0.0,
            "probe_deadline": 0.0,
            "probe_last_retry_at": 0.0,
        }

        timer_ms = min(250, max(20, int(round(max(0.02, cooldown_sec) * 500))))
        if self._story_reopen_timer.interval() != timer_ms:
            self._story_reopen_timer.setInterval(timer_ms)
        if not self._story_reopen_timer.isActive():
            self._story_reopen_timer.start()
        if cooldown_sec <= 0.001:
            self._poll_story_reopen_retries()
        return True

    def _flush_deferred_story_reopens(self):
        """当同浏览器上的其他兄弟分镜已全部结束时，立即触发该浏览器挂起的关窗重开重试。"""
        if not self.rh_running:
            return
        deferred_by_cid: dict[str, list[dict]] = {}
        for t in self.rh_tasks:
            dcid = str(t.get("_deferred_reopen_cid") or "").strip()
            if dcid and t.get("_reopen_retry_pending") and t.get("status") == "等待关窗重开...":
                deferred_by_cid.setdefault(dcid, []).append(t)
        if not deferred_by_cid:
            return
        for dcid, dtasks in list(deferred_by_cid.items()):
            dtask_ids = {id(x) for x in dtasks}
            still_busy = any(
                id(x) not in dtask_ids
                and x.get("cid") == dcid
                and self._is_task_still_in_flight(x)
                and not x.get("_deferred_reopen_cid")
                for x in self.rh_tasks
            )
            if still_busy:
                continue
            plat = normalize_story_platform(dtasks[0].get("platform") or STORY_PLATFORM_FLOW)
            prof, pid, sched = self._resolve_story_profile_for_cid(dcid, plat)
            why = str(dtasks[0].get("_deferred_reopen_reason") or "首次执行失败")
            if prof is not None:
                self._start_story_reopen_retry(dtasks, dcid, prof, pid, sched, plat, why)
            else:
                self._mark_tasks_skipped_after_retry(
                    dtasks,
                    status="已跳过(重试失败)",
                    reason=f"首次失败（{why}），未找到浏览器分身配置无法重开，已跳过",
                )

    def _poll_story_reopen_retries(self):
        if not self.rh_running or not self._story_reopen_retries:
            self._story_reopen_timer.stop()
            return
        from services.browser_launcher import close_browser_profile, launch_browser_profile

        now_mono = time.monotonic()
        bm_model = self._get_bm_model()
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        raw_stagger = (bm_tab.model.defaults.get("launch_stagger_sec", 1.5) if (bm_tab and getattr(bm_tab, "model", None)) else 1.5)
        stagger_sec = min(1.5, max(0.0, float(1.5 if raw_stagger is None else raw_stagger)))

        for rid, entry in list(self._story_reopen_retries.items()):
            if rid not in self._story_reopen_retries:
                continue
            norm_plat = entry["platform"]
            old_cid = str(entry.get("old_cid") or "")
            pid = str(entry.get("pid") or "")
            prof = entry["profile"]
            label = entry["label"]
            sched = entry.get("sched")
            use_sched = sched if (sched is not None and callable(getattr(sched, "is_active", None)) and sched.is_active()) else None

            # Phase 1: 等待旧窗断开 + 冷却完毕 → 原位重新打开同一浏览器
            if entry["phase"] == "waiting_relaunch":
                old_online = bool(old_cid and self.plugin_server and self.plugin_server.get_client(old_cid))
                if not old_online and not entry["saw_disconnect"]:
                    entry["saw_disconnect"] = True
                    entry["closed_confirmed_at"] = now_mono
                    cd = float(entry.get("cooldown_sec", self._reopen_cooldown_sec) or 0.0)
                    entry["relaunch_at"] = max(float(entry.get("relaunch_at") or 0.0), now_mono + cd)
                elif old_online and now_mono >= float(entry.get("close_wait_deadline") or 0.0) and not entry.get("force_closed_fallback"):
                    entry["force_closed_fallback"] = True
                    if self._story_reopen_close_fn is None and use_sched is None:
                        try:
                            close_browser_profile(prof, None, "")
                        except Exception:
                            pass

                ready_to_launch = (
                    (entry["saw_disconnect"] or now_mono >= float(entry.get("close_wait_deadline") or 0.0))
                    and now_mono >= float(entry.get("relaunch_at") or 0.0)
                )
                if not ready_to_launch:
                    continue
                if self._last_reopen_launch_at > 0.0 and stagger_sec > 0.0 and (now_mono - self._last_reopen_launch_at) < stagger_sec:
                    continue

                pre_cids = {
                    str(c.get("client_id") or "")
                    for c in self._story_clients_for_platform(norm_plat)
                    if c.get("client_id")
                }
                if old_cid and not entry["saw_disconnect"]:
                    pre_cids.add(old_cid)

                if use_sched is not None and callable(getattr(use_sched, "relaunch_reopen_profile", None)):
                    ok, msg = use_sched.relaunch_reopen_profile(pid, prof, target_url=entry["target_url"])
                else:
                    launcher = self._story_reopen_launch_fn or launch_browser_profile
                    ok, msg = launcher(prof, entry["target_url"])
                self._last_reopen_launch_at = now_mono
                if not ok:
                    self._abort_story_reopen_entry(rid, f"重新打开浏览器 [{label}] 失败：{msg}，已跳过该任务")
                    continue

                entry["pre_cids"] = pre_cids
                entry["launched_at"] = now_mono
                entry["phase"] = "waiting_connect"
                names = "、".join(t.get("segment_name") or t.get("task_id") or "" for t in entry["tasks"][:3])
                for t in entry["tasks"]:
                    t["result_msg"] = f"已重新打开浏览器 [{label}]，等待插件连线重试（1/1）..."
                self._log_rh(f"🌐 [关窗重开重试] 已重新打开浏览器 [{label}]，等待连线并重跑 [{names}]...")

            # Phase 2: 等待重开的同一浏览器连上插件 WebSocket
            if entry["phase"] == "waiting_connect":
                online = [c for c in self._story_clients_for_platform(norm_plat) if not c.get("secondary_tab")]
                occupied_cids = {
                    str(t.get("cid") or "")
                    for t in self.rh_tasks
                    if t.get("cid") and not t.get("_reopen_retry_pending") and self._is_task_still_in_flight(t)
                }
                for other_rid, other_e in self._story_reopen_retries.items():
                    if other_rid != rid and other_e.get("new_cid"):
                        occupied_cids.add(str(other_e["new_cid"]))
                if use_sched is not None:
                    for ocid, opid in list(getattr(use_sched, "_rolling_cid_to_pid", {}).items()):
                        if ocid and str(opid or "") != pid:
                            occupied_cids.add(str(ocid))

                matched_cid = ""
                prof_iid = str(prof.get("instance_id") or entry.get("old_iid") or "").strip()
                prof_dir = str(prof.get("profile_dir") or "").strip()

                # Pass 1: 精确匹配同一分身（launch_profile_id / match_client_to_profile / instance_id / profile_dir）
                for c in online:
                    ccid = str(c.get("client_id") or "")
                    if not ccid or ccid in occupied_cids:
                        continue
                    if ccid == old_cid and not entry["saw_disconnect"]:
                        continue
                    mp = bm_model.match_client_to_profile(c) if (bm_model and callable(getattr(bm_model, "match_client_to_profile", None))) else None
                    if isinstance(mp, dict) and pid and str(mp.get("id") or "") == pid:
                        matched_cid = ccid
                        break
                    if prof_iid and str(c.get("instance_id") or "").strip() == prof_iid:
                        matched_cid = ccid
                        break
                    if prof_dir and str(c.get("profile_dir") or "").strip() == prof_dir:
                        matched_cid = ccid
                        break

                # Pass 2: 兜底匹配本次重开后新上线的未归属同平台客户端
                if not matched_cid:
                    pre_cids = entry.get("pre_cids") or set()
                    for c in online:
                        ccid = str(c.get("client_id") or "")
                        if not ccid or ccid in pre_cids or ccid in occupied_cids:
                            continue
                        if ccid == old_cid and not entry["saw_disconnect"]:
                            continue
                        mp = bm_model.match_client_to_profile(c) if (bm_model and callable(getattr(bm_model, "match_client_to_profile", None))) else None
                        if isinstance(mp, dict) and mp.get("id") and pid and str(mp.get("id")) != pid:
                            continue
                        matched_cid = ccid
                        break

                if matched_cid:
                    entry["new_cid"] = matched_cid
                    self._story_retired_cids.discard(matched_cid)
                    self._story_reopen_closing_cids.discard(old_cid)
                    self._story_reopen_closing_cids.discard(matched_cid)
                    if use_sched is not None and callable(getattr(use_sched, "bind_reopened_client", None)):
                        use_sched.bind_reopened_client(pid, prof, matched_cid)
                    c_hit = self.plugin_server.get_client(matched_cid) if self.plugin_server else None
                    new_iid = str((c_hit or {}).get("instance_id") or entry.get("old_iid") or "")
                    if norm_plat == STORY_PLATFORM_RUNNINGHUB:
                        self._clear_rh_local_used_marks(old_cid, entry.get("old_iid") or "")
                        self._clear_rh_local_used_marks(matched_cid, new_iid)
                    elif norm_plat == STORY_PLATFORM_FLOW:
                        self._story_force_clean_cids.add(matched_cid)
                        self._story_rolling_cleaned_cids.discard(matched_cid)
                    if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            probe_params = (
                                {"model": self._active_rh_model(), "auto_prepare": True}
                                if norm_plat == STORY_PLATFORM_RUNNINGHUB
                                else {}
                            )
                            self.plugin_server.send_rpc_action(matched_cid, "get_points", probe_params)
                        except Exception:
                            pass
                    entry["phase"] = "probing"
                    entry["probe_started_at"] = now_mono
                    entry["probe_deadline"] = now_mono + (35.0 if norm_plat == STORY_PLATFORM_FLOW else 12.0)
                    entry["probe_last_retry_at"] = now_mono
                elif (now_mono - float(entry.get("launched_at") or now_mono)) >= float(entry.get("connect_timeout_sec") or 60):
                    self._abort_story_reopen_entry(
                        rid,
                        f"重开浏览器 [{label}] 等待 {int(entry.get('connect_timeout_sec') or 60)}s 未连线，已跳过该任务",
                    )
                    continue

            # Phase 3: 等待重开页状态就绪 → 绑定并派发重试 1 次
            if entry["phase"] == "probing":
                new_cid = str(entry.get("new_cid") or "")
                c = self.plugin_server.get_client(new_cid) if (self.plugin_server and new_cid) else None
                if c is None:
                    if (now_mono - float(entry.get("probe_started_at") or now_mono)) >= 3.0 or now_mono >= float(entry.get("probe_deadline") or 0.0):
                        self._abort_story_reopen_entry(rid, f"重开浏览器 [{label}] 连线后意外断开，已跳过该任务")
                    continue
                if norm_plat == STORY_PLATFORM_MUSE:
                    ready = (
                        c.get("logged_in") is not None
                        or c.get("muse_cooldown") is not None
                        or self._is_muse_client_not_logged_in(c)
                        or self._is_muse_client_cooling(c)
                        or now_mono >= float(entry.get("probe_deadline") or 0.0)
                    )
                elif norm_plat == STORY_PLATFORM_DOLA:
                    ready = (
                        c.get("free_quota_available") is not None
                        or c.get("dola_cooldown") is not None
                        or self._is_dola_client_not_logged_in(c)
                        or self._is_dola_client_cooling(c)
                        or now_mono >= float(entry.get("probe_deadline") or 0.0)
                    )
                elif norm_plat == STORY_PLATFORM_PIXVERSE:
                    ready = (
                        c.get("free_quota_available") is not None
                        or c.get("points_known") is not None
                        or self._is_pixverse_client_not_logged_in(c)
                        or self._is_pixverse_client_used(c)
                        or now_mono >= float(entry.get("probe_deadline") or 0.0)
                    )
                elif norm_plat == STORY_PLATFORM_RUNNINGHUB:
                    ready = (
                        c.get("free_quota_available") is not None
                        or c.get("logged_in") is False
                        or now_mono >= float(entry.get("probe_deadline") or 0.0)
                    )
                else:
                    ready = bool(c.get("points_known")) or now_mono >= float(entry.get("probe_deadline") or 0.0)
                if ready:
                    self._story_reopen_retries.pop(rid, None)
                    self._finalize_story_reopen_entry(entry, c)
                elif (now_mono - float(entry.get("probe_last_retry_at") or 0.0)) >= 4.0:
                    entry["probe_last_retry_at"] = now_mono
                    if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            probe_params = (
                                {"model": self._active_rh_model(), "auto_prepare": True}
                                if norm_plat == STORY_PLATFORM_RUNNINGHUB
                                else {}
                            )
                            self.plugin_server.send_rpc_action(new_cid, "get_points", probe_params)
                        except Exception:
                            pass

        if not self._story_reopen_retries:
            self._story_reopen_timer.stop()

    def _finalize_story_reopen_entry(self, entry: dict, c: dict):
        if not self.rh_running:
            return
        norm_plat = entry["platform"]
        old_cid = str(entry.get("old_cid") or "")
        new_cid = str(entry.get("new_cid") or "")
        pid = str(entry.get("pid") or "")
        prof = entry["profile"]
        tasks = list(entry.get("tasks") or [])
        sched = entry.get("sched")
        use_sched = sched if (sched is not None and callable(getattr(sched, "is_active", None)) and sched.is_active()) else None

        iid = str(c.get("instance_id") or new_cid)
        alias = str(c.get("instance_name") or prof.get("remark") or prof.get("display_name") or "")
        label = f"{iid}（{alias}）" if alias else iid

        reopen_not_logged = (
            (norm_plat == STORY_PLATFORM_RUNNINGHUB and c.get("logged_in") is False)
            or (norm_plat == STORY_PLATFORM_MUSE and self._is_muse_client_not_logged_in(c))
            or (norm_plat == STORY_PLATFORM_DOLA and self._is_dola_client_not_logged_in(c))
            or (norm_plat == STORY_PLATFORM_PIXVERSE and self._is_pixverse_client_not_logged_in(c))
        )
        if reopen_not_logged:
            reason_nl = str(c.get("login_reason") or f"{norm_plat} 页面未登录")
            self._mark_client_not_logged_in(new_cid, reason=reason_nl)
            self._mark_tasks_skipped_after_retry(
                tasks,
                status="已跳过(重试失败)",
                reason=f"关窗重开浏览器 [{label}] 后仍未登录 {norm_plat}（{reason_nl}），已跳过",
                log_prefix="[关窗重开重试]",
            )
            if use_sched is not None:
                if self._is_story_rolling_platform(norm_plat):
                    self._retire_story_rolling_client(norm_plat, new_cid, reason="重开后仍未登录已跳过，回收浏览器", close_browser=True)
                elif callable(getattr(use_sched, "abort_reopen_slot", None)):
                    use_sched.abort_reopen_slot(pid, prof, cid=new_cid, close_browser=True, reason="重开后仍未登录")
            self._refresh_rh_clients()
            self._check_rh_all_done()
            return

        if old_cid and old_cid != new_cid:
            # 仅统计仍在途的任务（已完成的历史任务如 SEG05 绝不能阻止清理 old_cid！），彻底杜绝旧死 cid 残留在 rh_plan 里循环派单！
            if not any(t.get("cid") == old_cid and t not in tasks and self._is_task_still_in_flight(t) for t in self.rh_tasks):
                self.rh_plan.pop(old_cid, None)
                self._story_retired_cids.add(old_cid)

        plan_obj = {
            "cid": new_cid,
            "iid": iid,
            "email": c.get("email") or "",
            "label": label,
            "platform": norm_plat,
            "profile": dict(prof),
            "client_info": dict(c),
            "url": str(c.get("url") or entry.get("target_url") or ""),
        }
        if norm_plat == STORY_PLATFORM_FLOW:
            plan_obj["points"] = int(c.get("remaining_points") or 0)
        self.rh_plan[new_cid] = plan_obj

        if use_sched is not None:
            if norm_plat == STORY_PLATFORM_MUSE:
                self._muse_wave_ready_cids.add(new_cid)
            elif norm_plat == STORY_PLATFORM_DOLA:
                self._dola_wave_ready_cids.add(new_cid)
            elif norm_plat == STORY_PLATFORM_PIXVERSE:
                self._pixverse_wave_ready_cids.add(new_cid)
            elif norm_plat == STORY_PLATFORM_FLOW:
                self._flow_wave_ready_cids.add(new_cid)
                if STORY_PLATFORM_RUNNINGHUB not in self._story_wave_active_platforms:
                    self._rh_wave_ready_cids.add(new_cid)
            else:
                self._rh_wave_ready_cids.add(new_cid)

        for t in tasks:
            t.pop("_reopen_retry_pending", None)
            t.pop("_deferred_reopen_cid", None)
            t.pop("_deferred_reopen_reason", None)
            t.pop("_failover_pending", None)
            t.pop("_rolling_retry_waiting", None)
            t.pop("_browser_dl_fallback", None)
            t.pop("_reconnecting", None)
            t["cid"] = new_cid
            t["iid"] = iid
            t["browser_label"] = label
            t["batch_id"] = ""
            t["status"] = "待发送"
            t["result_msg"] = f"已关窗重开 [{label}]，正在执行第 1 次重开重试..."

        names = "、".join(t.get("segment_name") or t.get("task_id") or "" for t in tasks[:3])
        self._log_rh(f"🔁 [关窗重开重试] [{label}] 已重开就绪，立即重新执行 [{names}]（若仍失败将跳过）")
        self._refresh_rh_clients()
        if norm_plat in (STORY_PLATFORM_RUNNINGHUB, STORY_PLATFORM_MUSE, STORY_PLATFORM_DOLA, STORY_PLATFORM_PIXVERSE):
            self._dispatch_next_rh_task()
        else:
            if new_cid not in self._story_flow_upload_queue:
                self._story_flow_upload_queue.append(new_cid)
            self._pump_next_story_flow_upload()

    def _abort_story_reopen_entry(self, rid: str, reason: str):
        entry = self._story_reopen_retries.pop(rid, None)
        if not entry:
            return
        old_cid = str(entry.get("old_cid") or "")
        new_cid = str(entry.get("new_cid") or "")
        if old_cid:
            self._story_reopen_closing_cids.discard(old_cid)
        if new_cid:
            self._story_reopen_closing_cids.discard(new_cid)
            self._story_force_clean_cids.discard(new_cid)
        tasks = list(entry.get("tasks") or [])
        self._mark_tasks_skipped_after_retry(
            tasks,
            status="已跳过(重开超时)",
            reason=reason,
            log_prefix="[关窗重开重试]",
        )
        sched = entry.get("sched")
        if sched is not None and callable(getattr(sched, "is_active", None)) and sched.is_active():
            if callable(getattr(sched, "abort_reopen_slot", None)):
                sched.abort_reopen_slot(
                    str(entry.get("pid") or ""),
                    entry.get("profile"),
                    cid=new_cid,
                    close_browser=True,
                    reason=reason,
                )
        if not self._story_reopen_retries and self._story_reopen_timer.isActive():
            self._story_reopen_timer.stop()
        self._refresh_rh_clients()
        self._check_rh_all_done()

    def _handle_story_task_failure_in_wave(
        self,
        tasks: list[dict],
        cid: str,
        *,
        reason: str = "",
        is_browser_issue: bool = False,
        is_quota_exhausted: bool = False,
        check_done: bool = True,
    ) -> bool:
        """
        故事视频统一失败处理（手动模式 / 单窗并发 / 波次模式全面生效）：
        - 任意原因首次失败：仅关闭该失败浏览器 → 冷却后重新打开同一浏览器 → 重试 1 次（绝不影响其他运行中浏览器）；
        - 若重开重试 1 次后仍失败：标记为「已跳过(重试失败)」并跳过该任务，继续执行其余任务。
        - 仅波次/单窗中遇到明确「未登录 RunningHub」账号时保留即时换号补位（不消耗任务重试次数）。
        返回 True 表示已由失败重开/补位机制接管。
        """
        raw_list = [t for t in (tasks or []) if isinstance(t, dict)]
        valid = [
            t for t in raw_list
            if t.get("status") not in ("完成",) + STORY_SKIPPED_STATUSES
            and not t.get("_failover_pending")
            and not t.get("_reopen_retry_pending")
        ]
        if not valid:
            return any(t.get("_reopen_retry_pending") or t.get("_failover_pending") for t in raw_list)
        if not self.rh_running:
            return False

        task_plat = normalize_story_platform(valid[0].get("platform") or self._story_wave_current_phase or STORY_PLATFORM_RUNNINGHUB)
        why_txt = str(reason or "执行失败").strip()

        if getattr(self, "_rh_draining_stop", False):
            for t in valid:
                t["status"] = "失败"
                t["result_msg"] = f"收尾中止：{why_txt}"
            if cid and self._is_story_rolling_platform(task_plat):
                self._retire_story_rolling_client(task_plat, cid, reason=f"收尾中止({why_txt})", close_browser=True)
            if check_done:
                self._check_rh_all_done()
            return True

        for t in valid:
            old_bid = str(t.get("batch_id") or "")
            if old_bid:
                self._clear_submitting_batch_by_id(old_bid)

        task_obj_ids = {id(t) for t in valid}
        # 兄弟任务保护：仅统计同一浏览器上尚未进入挂起状态的其它在跑任务
        other_active_on_cid = bool(
            cid
            and any(
                id(x) not in task_obj_ids
                and x.get("cid") == cid
                and self._is_task_still_in_flight(x)
                and not x.get("_deferred_reopen_cid")
                for x in self.rh_tasks
            )
        )

        # 特例：账号未登录 / 额度耗尽 / 冷却受限 —— 绝不重开同一个不可用账号！直接退回任务（不计失败次数）、关闭当前废号并立即拉起下一个健康新号！
        why_low = why_txt.lower()
        is_account_unusable_hot_swap = bool(
            is_browser_issue and (
                is_quota_exhausted
                or ("未登录" in why_txt)
                or (
                    task_plat == STORY_PLATFORM_MUSE
                    and (
                        any(kw in why_low for kw in ("冷却", "上限", "额度", "用完", "耗尽", "受限", "quota", "limit", "upgrade", "升级", "浏览器未连接"))
                    )
                )
            )
        )
        if is_account_unusable_hot_swap:
            if not self._can_wave_hot_replace(task_plat):
                return False
            # 若同一 Muse 分身已有其他任务真正在跑（异常残留旧 cid 触发的误报），绝不关闭正在跑片的兄弟窗口，仅退回本条多余任务给其他健康账号！
            same_muse_profile_busy = bool(
                task_plat == STORY_PLATFORM_MUSE
                and any(self._is_muse_profile_busy(cid, exclude_task=t) for t in valid)
            )
            should_close_old = bool(cid and not other_active_on_cid and not same_muse_profile_busy and cid not in self._story_retired_cids)
            if self._is_story_rolling_platform(task_plat):
                retry_q = self._story_rolling_retry_tasks.setdefault(task_plat, [])
                existing_retry_keys = {self._story_task_key(x) for x in retry_q if self._story_task_key(x)}
                for t in valid:
                    tid = self._story_task_key(t)
                    t.pop("_failover_pending", None)
                    t.pop("_reopen_retry_pending", None)
                    t.pop("_muse_nav_wait_until", None)
                    t.pop("_profile_id", None)
                    t["_rolling_retry_waiting"] = True
                    t["status"] = "换号重试..."
                    t["cid"] = ""
                    t["iid"] = ""
                    t["batch_id"] = ""
                    t["browser_label"] = "🔄 等待新浏览器..."
                    t["result_msg"] = f"原浏览器不可用（{why_txt}），不计失败次数，已关闭该号并自动切换下一个可用账号..."
                    if not tid or tid not in existing_retry_keys:
                        retry_q.append(t)
                        if tid:
                            existing_retry_keys.add(tid)
                if should_close_old:
                    self._retire_story_rolling_client(task_plat, cid, reason=why_txt, close_browser=True)
                else:
                    if cid and cid not in self._story_retired_cids and same_muse_profile_busy:
                        self.rh_plan.pop(cid, None)
                        self._story_retired_cids.add(cid)
                    sched_r = self._get_wave_scheduler_for_platform(task_plat)
                    if sched_r and callable(getattr(sched_r, "recheck_rolling_slots", None)):
                        sched_r.recheck_rolling_slots()
            else:
                for t in valid:
                    t.pop("_profile_id", None)
                    t["_failover_pending"] = True
                    t["status"] = "换号重试..."
                    t["cid"] = ""
                    t["iid"] = ""
                    t["batch_id"] = ""
                    t["browser_label"] = "🔄 等待新浏览器..."
                    t["result_msg"] = f"原浏览器不可用（{why_txt}），不计失败次数，已关闭并立即开启新号接续..."
                self._request_story_wave_replacement(
                    valid,
                    cid,
                    reason=why_txt,
                    close_old=should_close_old,
                    request_replacement=True,
                    platform=task_plat,
                )
            self._refresh_rh_clients()
            if check_done:
                self._check_rh_all_done()
            return True

        # 通用失败规则：首次失败 → 关窗重开同一浏览器重试 1 次；重试仍失败 → 直接跳过该任务！
        reopen_tasks: list[dict] = []
        skipped_tasks: list[dict] = []
        for t in valid:
            tid = self._story_task_key(t)
            cnt = self._story_task_fail_counts.get(tid, 0) + 1
            if tid:
                self._story_task_fail_counts[tid] = cnt
            if cnt > STORY_TASK_MAX_REOPEN_RETRIES:
                skipped_tasks.append(t)
            else:
                reopen_tasks.append(t)

        if skipped_tasks:
            self._mark_tasks_skipped_after_retry(
                skipped_tasks,
                status="已跳过(重试失败)",
                reason=f"已关窗重开重试 {STORY_TASK_MAX_REOPEN_RETRIES} 次仍失败，已跳过该任务继续执行其他任务（末次原因：{why_txt}）",
            )

        reopen_started_on_cid = False
        if reopen_tasks:
            # 合并同一浏览器上此前挂起等待关窗重开的任务（避免对同一窗口重复开关）
            deferred_same = [
                x for x in self.rh_tasks
                if id(x) not in task_obj_ids
                and str(x.get("_deferred_reopen_cid") or "") == str(cid or "")
                and x.get("_reopen_retry_pending")
                and x.get("status") == "等待关窗重开..."
            ]
            prof, pid, sched = self._resolve_story_profile_for_cid(cid, task_plat)
            if prof is None:
                # 无法在浏览器管理找到对应分身配置（例如手动临时打开的未登记浏览器）
                for t in reopen_tasks:
                    tid = self._story_task_key(t)
                    if tid:
                        self._story_quarantined_task_ids.add(tid)
                    t["status"] = "失败"
                    t["result_msg"] = f"{why_txt}（该浏览器未在「🌐 浏览器管理」登记分身配置，无法自动关窗重开重试）"
                names = "、".join(t.get("segment_name") or t.get("task_id") or "" for t in reopen_tasks[:3])
                self._log_rh(
                    f"⚠️ [{names}] 失败（{why_txt}），但浏览器 {cid or '(未知)'} 未在浏览器管理登记分身配置，无法执行关窗重开重试"
                )
            elif other_active_on_cid:
                for t in reopen_tasks:
                    t["_reopen_retry_pending"] = True
                    t["_deferred_reopen_cid"] = cid
                    t["_deferred_reopen_reason"] = why_txt
                    t["batch_id"] = ""
                    t["status"] = "等待关窗重开..."
                    t["result_msg"] = f"首次失败（{why_txt}），等待同窗其他分镜完成后自动关闭并重开本浏览器重试（1/1）..."
                names = "、".join(t.get("segment_name") or t.get("task_id") or "" for t in reopen_tasks[:3])
                self._log_rh(
                    f"⏳ [关窗重开重试] [{names}] 首次失败（{why_txt}），同浏览器尚有其他分镜在跑，待其完成后立即关窗重开本浏览器重试"
                )
            else:
                batch_reopen = deferred_same + reopen_tasks
                reopen_started_on_cid = self._start_story_reopen_retry(
                    batch_reopen, cid, prof, pid, sched, task_plat, why_txt
                )

        # 若本次所有任务均已重试失败跳过（未启动重开、且该窗无其他活跃或挂起任务），在单窗/波次模式下回收并释放该槽位
        has_deferred_on_cid = bool(
            cid and any(
                str(x.get("_deferred_reopen_cid") or "") == str(cid) and x.get("_reopen_retry_pending")
                for x in self.rh_tasks
            )
        )
        should_retire_cid = bool(
            skipped_tasks
            and not reopen_started_on_cid
            and not other_active_on_cid
            and not has_deferred_on_cid
            and cid
            and cid not in self._story_retired_cids
        )
        if should_retire_cid:
            if self._is_story_rolling_platform(task_plat):
                self._retire_story_rolling_client(
                    task_plat,
                    cid,
                    reason="分镜关窗重开重试仍失败已跳过，回收浏览器",
                    close_browser=True,
                )
            elif self._can_wave_hot_replace(task_plat):
                next_tasks = self._pop_next_unallocated_pending_tasks(task_plat, limit=1)
                if next_tasks:
                    for nt in next_tasks:
                        nt["_failover_pending"] = True
                        nt["status"] = "换号重试..."
                        nt["result_msg"] = "原分镜重开重试仍失败已跳过，开启新浏览器接续下一个待生成分镜..."
                        self.rh_tasks.append(nt)
                    self._request_story_wave_replacement(
                        next_tasks,
                        cid,
                        reason="原分镜重开重试仍失败已跳过，补位执行下一任务",
                        close_old=True,
                        request_replacement=True,
                        platform=task_plat,
                    )
                else:
                    self._request_story_wave_replacement(
                        [],
                        cid,
                        reason="分镜重开重试仍失败已跳过，回收浏览器",
                        close_old=True,
                        request_replacement=False,
                        platform=task_plat,
                    )

        self._refresh_rh_clients()
        if check_done:
            self._check_rh_all_done()
        return True

    def _replace_unusable_wave_slots(self, cur_plat: str, wave_idx: int, total_waves: int):
        """本批启动后，若同批内有未登录/已用完/积分不足或上线超时浏览器且仍有待办任务，立即关窗并热补位。"""
        norm_plat = normalize_story_platform(cur_plat)
        if not self._can_wave_hot_replace(norm_plat):
            return
        sched = self._get_wave_scheduler_for_platform(norm_plat)
        ready_set = self._get_wave_ready_cids_for_platform(norm_plat)
        active_cids = {
            t.get("cid") for t in self.rh_tasks
            if t.get("cid") and self._is_task_still_in_flight(t)
        }
        init_cnt = int(getattr(sched, "_wave_initial_count", 0) or 0)
        missing_connect = max(0, init_cnt - len(ready_set)) if init_cnt > 0 else 0
        idle_ready_cids = [
            cid for cid in list(ready_set)
            if cid and cid not in active_cids and cid not in self._story_retired_cids
        ]
        probe_limit = len(idle_ready_cids) + missing_connect
        if probe_limit <= 0:
            return
        extra_tasks = self._pop_next_unallocated_pending_tasks(norm_plat, limit=probe_limit)
        min_pts = self._get_story_flow_wave_min_points(extra_tasks or self.rh_tasks) if norm_plat == STORY_PLATFORM_FLOW else 0
        unusable_entries: list[tuple[str, str]] = []
        for cid in idle_ready_cids:
            c = self.plugin_server.get_client(cid) if self.plugin_server else None
            if norm_plat == STORY_PLATFORM_MUSE:
                if not c:
                    unusable_entries.append((cid, "Muse 浏览器已断开"))
                elif self._is_muse_client_not_logged_in(c):
                    unusable_entries.append((cid, "Muse 未登录"))
                elif self._is_muse_client_cooling(c):
                    unusable_entries.append((cid, "Muse 额度冷却中"))
            elif norm_plat == STORY_PLATFORM_DOLA:
                if not c:
                    unusable_entries.append((cid, "Dola 浏览器已断开"))
                elif self._is_dola_client_not_logged_in(c):
                    unusable_entries.append((cid, "Dola 未登录"))
                elif self._is_dola_client_cooling(c):
                    unusable_entries.append((cid, "Dola 7天冷却中"))
            elif norm_plat == STORY_PLATFORM_PIXVERSE:
                if not c:
                    unusable_entries.append((cid, "PixVerse 浏览器已断开"))
                elif self._is_pixverse_client_not_logged_in(c):
                    unusable_entries.append((cid, "PixVerse 未登录"))
                elif self._is_pixverse_client_used(c):
                    unusable_entries.append((cid, "PixVerse 今日 30 积分已用完"))
            elif norm_plat == STORY_PLATFORM_RUNNINGHUB:
                if not c:
                    unusable_entries.append((cid, "RunningHub 浏览器已断开"))
                elif self._rh_is_client_not_logged_in(c):
                    unusable_entries.append((cid, "RunningHub 未登录"))
                elif self._rh_is_client_used(c):
                    unusable_entries.append((cid, "RunningHub 今日免费额度已用完"))
            else:
                if not c:
                    unusable_entries.append((cid, "Flow 浏览器已断开"))
                elif not c.get("points_known"):
                    unusable_entries.append((cid, "Flow 积分未就绪"))
                elif int(c.get("remaining_points") or 0) < max(1, min_pts):
                    self._record_story_wave_flow_points_now([cid])
                    unusable_entries.append((cid, f"Flow 积分不足（{int(c.get('remaining_points') or 0)}分）"))

        want_total = len(unusable_entries) + missing_connect
        if want_total <= 0:
            return
        extra_tasks = extra_tasks[:want_total]
        changed = False
        for bad_cid, bad_reason in unusable_entries:
            if extra_tasks:
                t_new = extra_tasks.pop(0)
                t_new["_failover_pending"] = True
                t_new["status"] = "换号重试..."
                t_new["result_msg"] = f"本批槽位不可用（{bad_reason}），已立即关闭并开启新号补位..."
                self.rh_tasks.append(t_new)
                self._request_story_wave_replacement(
                    [t_new],
                    bad_cid,
                    reason=bad_reason,
                    close_old=True,
                    request_replacement=True,
                    platform=norm_plat,
                )
                changed = True
            else:
                self._request_story_wave_replacement(
                    [],
                    bad_cid,
                    reason=bad_reason,
                    close_old=True,
                    request_replacement=False,
                    platform=norm_plat,
                )

        has_rem = callable(getattr(sched, "has_remaining_profiles", None)) and sched.has_remaining_profiles()
        for t_new in extra_tasks:
            if not has_rem:
                break
            t_new["_failover_pending"] = True
            t_new["status"] = "换号重试..."
            t_new["result_msg"] = f"第 {wave_idx}/{total_waves} 批有浏览器上线超时，已立即开启新号补位..."
            self.rh_tasks.append(t_new)
            res = self._request_story_wave_replacement(
                [t_new],
                "",
                reason="首批浏览器上线超时补位",
                close_old=False,
                request_replacement=True,
                platform=norm_plat,
            )
            changed = True
            if res.get("exhausted"):
                break
        if changed:
            self._refresh_rh_clients()

    def _on_rh_wave_replacement_ready(self, tag: str, new_cid: str, new_prof: dict):
        if not self.rh_wave_active or not self.rh_running:
            return
        tasks = self._story_replacement_queues.get(tag)
        if not tasks:
            return
        cur_plat = normalize_story_platform(
            self._story_replacement_platforms.get(tag)
            or tasks[0].get("platform")
            or self._story_wave_current_phase
            or STORY_PLATFORM_RUNNINGHUB
        )
        if new_cid:
            if cur_plat == STORY_PLATFORM_MUSE:
                self._muse_wave_ready_cids.add(new_cid)
            elif cur_plat == STORY_PLATFORM_DOLA:
                self._dola_wave_ready_cids.add(new_cid)
            elif cur_plat == STORY_PLATFORM_PIXVERSE:
                self._pixverse_wave_ready_cids.add(new_cid)
            elif cur_plat == STORY_PLATFORM_FLOW:
                self._flow_wave_ready_cids.add(new_cid)
                if STORY_PLATFORM_RUNNINGHUB not in self._story_wave_active_platforms:
                    self._rh_wave_ready_cids.add(new_cid)
            else:
                self._rh_wave_ready_cids.add(new_cid)
        if self.plugin_server and new_cid:
            sent = False
            probe_params = {"model": self._active_rh_model(), "auto_prepare": True} if cur_plat == STORY_PLATFORM_RUNNINGHUB else {}
            if callable(getattr(self.plugin_server, "send_rpc_action", None)):
                try:
                    self.plugin_server.send_rpc_action(new_cid, "get_points", probe_params)
                    sent = True
                except Exception:
                    pass
            if not sent:
                try:
                    self.plugin_server.query_all_clients_points(platform=cur_plat, params=probe_params)
                except TypeError:
                    self.plugin_server.query_all_clients_points()
        now_mono = time.monotonic()
        self._story_replacement_probes[tag] = {
            "tag": tag,
            "cid": new_cid,
            "profile": dict(new_prof or {}),
            "platform": cur_plat,
            "started_at": now_mono,
            "deadline": now_mono + (30.0 if cur_plat == STORY_PLATFORM_FLOW else 12.0),
            "last_retry_at": now_mono,
        }
        if not self._story_replacement_probe_timer.isActive():
            self._story_replacement_probe_timer.start()
        self._poll_story_replacement_probes()

    def _poll_story_replacement_probes(self):
        if not self.rh_wave_active or not self.rh_running or not self._story_replacement_probes:
            self._story_replacement_probe_timer.stop()
            return
        now_mono = time.monotonic()
        ready_items: list[tuple[str, dict]] = []
        for tag, ctx in list(self._story_replacement_probes.items()):
            cid = ctx["cid"]
            cur_plat = ctx["platform"]
            c = self.plugin_server.get_client(cid) if (self.plugin_server and cid) else None
            if c is None:
                if now_mono - ctx["started_at"] >= 3.0 or now_mono >= ctx["deadline"]:
                    ready_items.append((tag, ctx))
                continue
            if cur_plat == STORY_PLATFORM_MUSE:
                m_known = (
                    c.get("logged_in") is not None
                    or c.get("muse_cooldown") is not None
                    or self._is_muse_client_not_logged_in(c)
                    or self._is_muse_client_cooling(c)
                )
                if m_known or now_mono >= ctx["deadline"]:
                    ready_items.append((tag, ctx))
                elif now_mono - ctx["last_retry_at"] >= 4.0:
                    ctx["last_retry_at"] = now_mono
                    if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            self.plugin_server.send_rpc_action(cid, "get_points", {})
                        except Exception:
                            pass
            elif cur_plat == STORY_PLATFORM_DOLA:
                d_known = (
                    c.get("free_quota_available") is not None
                    or c.get("dola_cooldown") is not None
                    or self._is_dola_client_not_logged_in(c)
                    or self._is_dola_client_cooling(c)
                )
                if d_known or now_mono >= ctx["deadline"]:
                    ready_items.append((tag, ctx))
                elif now_mono - ctx["last_retry_at"] >= 4.0:
                    ctx["last_retry_at"] = now_mono
                    if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            self.plugin_server.send_rpc_action(cid, "get_points", {})
                        except Exception:
                            pass
            elif cur_plat == STORY_PLATFORM_PIXVERSE:
                px_known = (
                    c.get("free_quota_available") is not None
                    or c.get("points_known") is not None
                    or self._is_pixverse_client_not_logged_in(c)
                    or self._is_pixverse_client_used(c)
                )
                if px_known or now_mono >= ctx["deadline"]:
                    ready_items.append((tag, ctx))
                elif now_mono - ctx["last_retry_at"] >= 4.0:
                    ctx["last_retry_at"] = now_mono
                    if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            self.plugin_server.send_rpc_action(cid, "get_points", {"auto_claim": False})
                        except Exception:
                            pass
            elif cur_plat == STORY_PLATFORM_RUNNINGHUB:
                # 必须等到切至「视频 + MiniMax H3」返回明确的 free_quota_available（或确认未登录/已用完），绝不能在 Agent 页仅凭 logged_in=True 提前结束！
                rh_known = (
                    c.get("free_quota_available") is not None
                    or self._rh_is_client_not_logged_in(c)
                    or self._rh_is_client_used(c)
                )
                if rh_known or now_mono >= ctx["deadline"]:
                    ready_items.append((tag, ctx))
                elif now_mono - ctx["last_retry_at"] >= 4.0:
                    ctx["last_retry_at"] = now_mono
                    if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            self.plugin_server.send_rpc_action(cid, "get_points", {"model": self._active_rh_model(), "auto_prepare": True})
                        except Exception:
                            pass
            else:
                if c.get("points_known") or now_mono >= ctx["deadline"]:
                    ready_items.append((tag, ctx))
                elif now_mono - ctx["last_retry_at"] >= 4.0:
                    ctx["last_retry_at"] = now_mono
                    if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            self.plugin_server.send_rpc_action(cid, "get_points", {})
                        except Exception:
                            pass

        for tag, ctx in ready_items:
            self._story_replacement_probes.pop(tag, None)
            self._finalize_story_replacement(tag, ctx["cid"], ctx["profile"], ctx["platform"])

        if not self._story_replacement_probes:
            self._story_replacement_probe_timer.stop()

    def _finalize_story_replacement(self, tag: str, new_cid: str, new_prof: dict, cur_plat: str):
        if not self.rh_wave_active or not self.rh_running:
            return
        tasks = self._story_replacement_queues.get(tag)
        if not tasks:
            return
        c = self.plugin_server.get_client(new_cid) if (self.plugin_server and new_cid) else None
        if not c:
            self._log_rh(f"⚠️ [即时补位] 补位浏览器 {new_cid} 上线后已断开，自动切换下一个备选账号...")
            self._chain_story_replacement(tag, new_cid, reason="补位浏览器上线后断开")
            return

        iid = str(c.get("instance_id") or new_cid)
        alias = str(c.get("instance_name") or new_prof.get("remark") or new_prof.get("display_name") or "")
        label = f"{iid}（{alias}）" if alias else iid

        if cur_plat in (STORY_PLATFORM_MUSE, STORY_PLATFORM_DOLA, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_RUNNINGHUB):
            if cur_plat == STORY_PLATFORM_MUSE:
                if self._is_muse_client_not_logged_in(c):
                    reason = str(c.get("login_reason") or "Muse 页面未登录")
                    self._mark_client_not_logged_in(new_cid, reason=reason)
                    self._log_rh(f"🔒 [即时补位] 新分身 [{label}] 未登录 Muse，立即关闭并换下一个账号...")
                    self._chain_story_replacement(tag, new_cid, reason=f"补位账号未登录（{reason}）")
                    return
                if self._is_muse_client_cooling(c):
                    self._log_rh(f"❄️ [即时补位] 新分身 [{label}] 处于 Muse 冷却中，立即关闭并换下一个账号...")
                    self._chain_story_replacement(tag, new_cid, reason="补位账号 Muse 冷却中")
                    return
            elif cur_plat == STORY_PLATFORM_DOLA:
                if self._is_dola_client_not_logged_in(c):
                    reason = str(c.get("login_reason") or "Dola 页面未登录")
                    self._mark_client_not_logged_in(new_cid, reason=reason)
                    self._log_rh(f"🔒 [即时补位] 新分身 [{label}] 未登录 Dola，不计失败次数，立即关闭并换下一个账号...")
                    self._chain_story_replacement(tag, new_cid, reason=f"补位账号未登录（{reason}）")
                    return
                if self._is_dola_client_cooling(c):
                    self._log_rh(f"❄️ [即时补位] 新分身 [{label}] 处于 Dola 7 天冷却中，立即关闭并换下一个账号...")
                    self._chain_story_replacement(tag, new_cid, reason="补位账号 Dola 7天冷却中")
                    return
            elif cur_plat == STORY_PLATFORM_PIXVERSE:
                if self._is_pixverse_client_not_logged_in(c):
                    reason = str(c.get("login_reason") or "PixVerse 页面未登录")
                    self._mark_client_not_logged_in(new_cid, reason=reason)
                    self._log_rh(f"🔒 [即时补位] 新分身 [{label}] 未登录 PixVerse，不计失败次数，立即关闭并换下一个账号...")
                    self._chain_story_replacement(tag, new_cid, reason=f"补位账号未登录（{reason}）")
                    return
                if self._is_pixverse_client_used(c):
                    self._mark_client_quota_used(new_cid, force=True)
                    self._log_rh(f"⛔ [即时补位] 新分身 [{label}] PixVerse 今日 30 积分已用完，立即关闭并换下一个账号...")
                    self._chain_story_replacement(tag, new_cid, reason="补位账号 PixVerse 今日积分已用完")
                    return
            else:
                if self._rh_is_client_not_logged_in(c):
                    reason = str(c.get("login_reason") or "RunningHub 页面未登录")
                    self._mark_client_not_logged_in(new_cid, reason=reason)
                    self._log_rh(f"🔒 [即时补位] 新分身 [{label}] 未登录 RunningHub，不计失败次数，立即关闭并换下一个账号...")
                    self._chain_story_replacement(tag, new_cid, reason=f"补位账号未登录（{reason}）")
                    return
                if self._rh_is_client_used(c):
                    self._mark_client_quota_used(new_cid)
                    self._log_rh(f"⛔ [即时补位] 新分身 [{label}] 今日免费额度已用完，不计失败次数，立即关闭并换下一个账号...")
                    self._chain_story_replacement(tag, new_cid, reason="补位账号今日免费额度已用完")
                    return

            queued_tasks = self._story_replacement_queues.pop(tag, [])
            self._story_replacement_platforms.pop(tag, None)
            self.rh_plan[new_cid] = {
                "cid": new_cid,
                "iid": iid,
                "email": c.get("email") or "",
                "label": label,
                "platform": cur_plat,
                "profile": dict(new_prof) if isinstance(new_prof, dict) else None,
                "client_info": dict(c),
                "url": str(c.get("url") or ""),
            }
            for t in queued_tasks:
                t.pop("_failover_pending", None)
                t.pop("_browser_dl_fallback", None)
                t.pop("_reconnecting", None)
                t["cid"] = new_cid
                t["iid"] = iid
                t["browser_label"] = label
                t["batch_id"] = ""
                t["status"] = "待发送"
                t["result_msg"] = f"已切至补位浏览器 [{label}]，准备立即重试..."
            names = "、".join(t.get("segment_name") or t.get("task_id") or "" for t in queued_tasks[:3])
            plat_short = {"muse": "Muse", "dola": "Dola", "pixverse": "PixVerse", "runninghub": "RH"}.get(cur_plat, cur_plat)
            self._log_rh(f"🔁 [即时补位] 已将 [{names}] 切至新 {plat_short} 浏览器 [{label}] 并立即派发！")
            self._refresh_rh_clients()
            self._dispatch_next_rh_task()
            return

        # Google Flow 补位账号：按剩余积分装入任务，积分不足自动换下一个，装不下余量自动再开新号
        points_known = bool(c.get("points_known"))
        pts = int(c.get("remaining_points") or 0)
        if not points_known:
            self._log_rh(f"⚠️ [即时补位] 新 Flow 浏览器 [{label}] 读取积分超时，不计失败次数，关闭并换下一个账号...")
            self._chain_story_replacement(tag, new_cid, reason="补位 Flow 账号积分读取超时")
            return

        assigned_copies, _unalloc_copies = allocate_flow_story_tasks_by_points(
            tasks,
            [c],
            self.cm,
            max_points_per_account=self._current_flow_max_points(),
        )
        assigned_ids = {self._story_task_key(a) for a in assigned_copies}
        matched_orig = [t for t in tasks if self._story_task_key(t) in assigned_ids]
        overflow_orig = [t for t in tasks if self._story_task_key(t) not in assigned_ids]
        if not matched_orig:
            self._record_story_wave_flow_points_now([new_cid])
            self._log_rh(f"⛔ [即时补位] 新 Flow 浏览器 [{label}] 积分不足（{pts}分），不计失败次数，关闭并换下一个账号...")
            self._chain_story_replacement(tag, new_cid, reason=f"补位 Flow 账号积分不足（{pts}分）")
            return

        self._story_replacement_queues.pop(tag, None)
        self._story_replacement_platforms.pop(tag, None)
        self.rh_plan[new_cid] = {
            "cid": new_cid,
            "iid": iid,
            "email": c.get("email") or "",
            "label": label,
            "platform": STORY_PLATFORM_FLOW,
            "points": pts,
            "profile": dict(new_prof) if isinstance(new_prof, dict) else None,
            "client_info": dict(c),
            "url": str(c.get("url") or ""),
        }
        for t in matched_orig:
            t.pop("_failover_pending", None)
            t.pop("_reconnecting", None)
            t["cid"] = new_cid
            t["iid"] = iid
            t["browser_label"] = label
            t["batch_id"] = ""
            t["status"] = "待发送"
            t["result_msg"] = f"已切至补位 Flow 浏览器 [{label}]（{pts}分），准备上传并重试..."
        if new_cid not in self._story_flow_upload_queue:
            self._story_flow_upload_queue.append(new_cid)
        names = "、".join(t.get("segment_name") or t.get("task_id") or "" for t in matched_orig[:3])
        self._log_rh(f"🔁 [即时补位] 已将 {len(matched_orig)} 条 Flow 分镜 [{names}] 切至新浏览器 [{label}]（{pts}分）并立即上传派发！")

        if overflow_orig:
            for ot in overflow_orig:
                ot["_failover_pending"] = True
                ot["status"] = "换号重试..."
                ot["result_msg"] = f"补位账号 [{label}] 积分已满，正在继续开启新号接续..."
            self._request_story_wave_replacement(
                overflow_orig,
                "",
                reason="补位 Flow 账号积分已满，续开新号接续剩余任务",
                close_old=False,
                request_replacement=True,
                platform=STORY_PLATFORM_FLOW,
            )

        self._refresh_rh_clients()
        self._pump_next_story_flow_upload()

    def _on_rh_wave_replacement_exhausted(self, tag: str, reason: str):
        self._story_replacement_probes.pop(tag, None)
        self._story_replacement_platforms.pop(tag, None)
        if not self._story_replacement_probes and self._story_replacement_probe_timer.isActive():
            self._story_replacement_probe_timer.stop()
        tasks = self._story_replacement_queues.pop(tag, None)
        if not tasks:
            self._check_rh_all_done()
            return
        why = str(reason or "所有可用浏览器账号与额度已耗尽").strip()
        for t in tasks:
            t.pop("_failover_pending", None)
            if t.get("status") not in ("完成",) + STORY_SKIPPED_STATUSES:
                t["status"] = "失败"
                t["browser_label"] = "⛔ 无可用账号"
                t["result_msg"] = f"无法继续补位（{why}）"
        names = "、".join(t.get("segment_name") or t.get("task_id") or "" for t in tasks[:3])
        self._log_rh(f"⛔ [号池耗尽] [{names}] 无法再开启新浏览器接续：{why}")
        self._refresh_rh_clients()
        self._check_rh_all_done()

    # ──────────────────────────────────────────────
    # 单窗动态并发滚动池（以单个浏览器为单位，完单/异常即关即补）
    # ──────────────────────────────────────────────
    def _is_story_rolling_platform(self, platform: str = "") -> bool:
        if not self.rh_wave_active:
            return False
        norm = normalize_story_platform(platform or self._story_wave_current_phase or STORY_PLATFORM_RUNNINGHUB)
        if not self._story_rolling_mode.get(norm):
            return False
        sched = self._get_wave_scheduler_for_platform(norm)
        return bool(sched is not None and callable(getattr(sched, "is_active", None)) and sched.is_active())

    def _has_active_story_rolling_platforms(self) -> bool:
        if not self.rh_wave_active:
            return False
        return any(
            self._is_story_rolling_platform(p)
            for p in (STORY_PLATFORM_MUSE, STORY_PLATFORM_DOLA, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_RUNNINGHUB, STORY_PLATFORM_FLOW)
        )

    def _clear_story_rolling_state(self, platform: str = ""):
        norm = normalize_story_platform(platform) if platform else ""
        if not norm:
            if hasattr(self, "_story_rolling_probe_timer") and self._story_rolling_probe_timer:
                self._story_rolling_probe_timer.stop()
            if hasattr(self, "_story_rolling_post_points_timer") and self._story_rolling_post_points_timer:
                self._story_rolling_post_points_timer.stop()
            self._story_rolling_probes.clear()
            self._story_rolling_post_points.clear()
            self._story_rolling_closing_cids.clear()
            self._story_rolling_cleaned_cids.clear()
            if hasattr(self, "_muse_pending_continue") and isinstance(self._muse_pending_continue, dict):
                self._muse_pending_continue.clear()
            self._muse_focus_baton_cid = ""
            self._muse_focus_baton_until = 0.0
            self._muse_probe_last_activate_at.clear()
            self._muse_fast_dispatch_active = False
            self._fast_dispatch_queue_by_pid = {}
            for p in (STORY_PLATFORM_MUSE, STORY_PLATFORM_DOLA, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_RUNNINGHUB, STORY_PLATFORM_FLOW):
                self._story_rolling_mode[p] = False
                self._story_rolling_retry_tasks[p] = []
            return
        self._story_rolling_mode[norm] = False
        self._story_rolling_retry_tasks[norm] = []
        if norm == STORY_PLATFORM_MUSE:
            self._muse_focus_baton_cid = ""
            self._muse_focus_baton_until = 0.0
            self._muse_probe_last_activate_at.clear()
            self._muse_fast_dispatch_active = False
            self._fast_dispatch_queue_by_pid = {}
        for cid in [k for k, v in list(self._story_rolling_probes.items()) if (v or {}).get("platform") == norm]:
            self._story_rolling_probes.pop(cid, None)
        if not self._story_rolling_probes and hasattr(self, "_story_rolling_probe_timer"):
            self._story_rolling_probe_timer.stop()
        if norm == STORY_PLATFORM_FLOW:
            self._story_rolling_post_points.clear()
            self._story_rolling_cleaned_cids.clear()
            if hasattr(self, "_story_rolling_post_points_timer"):
                self._story_rolling_post_points_timer.stop()

    def _count_unassigned_pending_segments_for_platform(self, platform: str = "") -> int:
        if getattr(self, "_rh_draining_stop", False):
            return 0
        norm_plat = normalize_story_platform(platform or self._story_wave_current_phase or STORY_PLATFORM_RUNNINGHUB)
        if norm_plat == STORY_PLATFORM_MUSE and getattr(self, "_muse_fast_dispatch_active", False):
            return len(getattr(self, "_fast_dispatch_queue_by_pid", None) or {})
        self._ensure_projects_indexed_for_scheduling()
        all_checked = bool((self._rh_wave_cfg or {}).get("all_projects", True))
        targets = self._checked_projects() if all_checked else ([self.current_project] if self.current_project else [])
        excluded_ids: set[str] = set(self._story_quarantined_task_ids)
        for t in self.rh_tasks:
            if normalize_story_platform(t.get("platform")) != norm_plat:
                continue
            tid = self._story_task_key(t)
            if not tid:
                continue
            if t.get("status") in ("完成",) + STORY_SKIPPED_STATUSES:
                excluded_ids.add(tid)
            elif (t.get("cid") or t.get("_reopen_retry_pending")) and self._is_task_still_in_flight(t) and not t.get("_rolling_retry_waiting"):
                excluded_ids.add(tid)

        unassigned_keys: set[str] = set()
        for t in list(self._story_rolling_retry_tasks.get(norm_plat) or []):
            tid = self._story_task_key(t)
            if tid and tid not in self._story_quarantined_task_ids and t.get("status") != "完成":
                unassigned_keys.add(tid)

        if targets:
            payload = build_runninghub_tasks_payload(
                targets,
                only_incomplete=True,
                defaults=self._current_rh_defaults(),
                platform_filter=norm_plat,
            )
            for t in (payload.get("tasks") or []):
                if t.get("engine_blocked"):
                    continue
                tid = self._story_task_key(t)
                if tid and tid not in excluded_ids:
                    unassigned_keys.add(tid)

        probing_cnt = sum(
            1 for ctx in self._story_rolling_probes.values()
            if (ctx or {}).get("platform") == norm_plat
        )
        return max(0, len(unassigned_keys) - probing_cnt)

    def _pop_story_rolling_tasks(self, platform: str, limit: int = 1) -> list[dict]:
        norm_plat = normalize_story_platform(platform)
        if limit <= 0:
            return []
        picked: list[dict] = []
        picked_ids: set[str] = set()
        retry_q = self._story_rolling_retry_tasks.setdefault(norm_plat, [])
        while retry_q and len(picked) < limit:
            rt = retry_q.pop(0)
            tid = self._story_task_key(rt)
            if not tid or tid in self._story_quarantined_task_ids or rt.get("status") == "完成" or tid in picked_ids:
                continue
            picked.append(rt)
            picked_ids.add(tid)
        rem = limit - len(picked)
        if rem > 0:
            for nt in self._pop_next_unallocated_pending_tasks(norm_plat, limit=rem):
                tid = self._story_task_key(nt)
                if tid and tid not in picked_ids:
                    picked.append(nt)
                    picked_ids.add(tid)
        return picked

    def _on_story_rolling_client_ready(self, platform: str, cid: str, prof: dict):
        """单窗动态并发：任意 1 个浏览器连线即独立探测并派单，绝不等待同批其他兄弟浏览器！"""
        norm_plat = normalize_story_platform(platform)
        if not self.rh_wave_active or not self._story_rolling_mode.get(norm_plat):
            return
        cid_s = str(cid or "").strip()
        if not cid_s:
            return
        # 高积分分身从兜底池重新上线可能复用同一 client_id，先清除上一轮的回收标记
        self._story_retired_cids.discard(cid_s)
        self._story_rolling_closing_cids.discard(cid_s)
        c = self.plugin_server.get_client(cid_s) if self.plugin_server else None
        if not isinstance(c, dict):
            self._retire_story_rolling_client(norm_plat, cid_s, reason="连接已断开", close_browser=True)
            return

        if norm_plat == STORY_PLATFORM_MUSE:
            self._muse_wave_ready_cids.add(cid_s)
        elif norm_plat == STORY_PLATFORM_DOLA:
            self._dola_wave_ready_cids.add(cid_s)
        elif norm_plat == STORY_PLATFORM_PIXVERSE:
            self._pixverse_wave_ready_cids.add(cid_s)
        elif norm_plat == STORY_PLATFORM_FLOW:
            self._flow_wave_ready_cids.add(cid_s)
            self._story_rolling_cleaned_cids.discard(cid_s)
        else:
            self._rh_wave_ready_cids.add(cid_s)

        if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
            try:
                if norm_plat == STORY_PLATFORM_RUNNINGHUB:
                    probe_params = {"model": self._active_rh_model(), "auto_prepare": True}
                elif norm_plat == STORY_PLATFORM_PIXVERSE:
                    # 单窗探测阶段不抢弹奖励中心弹窗，避免与紧随其后的 run_tasks 争抢页面点击
                    probe_params = {"auto_claim": False}
                else:
                    probe_params = {}
                self.plugin_server.send_rpc_action(cid_s, "get_points", probe_params)
            except Exception:
                pass

        now_mono = time.monotonic()
        self._story_rolling_probes[cid_s] = {
            "cid": cid_s,
            "profile": dict(prof or {}),
            "platform": norm_plat,
            "started_at": now_mono,
            "deadline": now_mono + (35.0 if norm_plat == STORY_PLATFORM_FLOW else (30.0 if norm_plat == STORY_PLATFORM_MUSE else 12.0)),
            "last_retry_at": now_mono,
        }
        if not self._story_rolling_probe_timer.isActive():
            self._story_rolling_probe_timer.start()
        self._poll_story_rolling_probes()

    def _poll_story_rolling_probes(self):
        if not self.rh_wave_active or not self._story_rolling_probes:
            self._story_rolling_probe_timer.stop()
            return
        now_mono = time.monotonic()
        ready_items: list[tuple[str, dict]] = []
        for cid_s, ctx in list(self._story_rolling_probes.items()):
            norm_plat = ctx["platform"]
            c = self.plugin_server.get_client(cid_s) if self.plugin_server else None
            if c is None:
                if now_mono - ctx["started_at"] >= 3.0 or now_mono >= ctx["deadline"]:
                    ready_items.append((cid_s, ctx))
                continue
            if norm_plat == STORY_PLATFORM_MUSE:
                m_unusable = (
                    c.get("logged_in") is False
                    or self._is_muse_client_not_logged_in(c)
                    or self._is_muse_client_cooling(c)
                )
                m_ready = (
                    c.get("logged_in") is True
                    and c.get("page_ready", True) is not False
                )
                m_known = m_unusable or m_ready
                if m_known or now_mono >= ctx["deadline"]:
                    ready_items.append((cid_s, ctx))
                elif now_mono - ctx["last_retry_at"] >= 4.0:
                    ctx["last_retry_at"] = now_mono
                    if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            self.plugin_server.send_rpc_action(cid_s, "get_points", {})
                        except Exception:
                            pass
                    # 后台启动的 Muse 分身经常卡在水合加载中，若无其他窗口占用聚焦棒，主动 OS 置顶唤醒它完成加载
                    baton_cid = str(getattr(self, "_muse_focus_baton_cid", "") or "")
                    baton_busy = bool(
                        baton_cid
                        and baton_cid != cid_s
                        and now_mono < float(getattr(self, "_muse_focus_baton_until", 0.0) or 0.0)
                    )
                    last_act = float(self._muse_probe_last_activate_at.get(cid_s, 0.0) or 0.0)
                    if (
                        not baton_busy
                        and now_mono - ctx["started_at"] >= 3.5
                        and now_mono - last_act >= 6.0
                        and self.plugin_server
                        and hasattr(self.plugin_server, "cruise_activate_client")
                    ):
                        self._muse_probe_last_activate_at[cid_s] = now_mono
                        try:
                            self.plugin_server.cruise_activate_client(cid_s)
                        except Exception:
                            pass
            elif norm_plat == STORY_PLATFORM_DOLA:
                d_known = (
                    c.get("free_quota_available") is not None
                    or c.get("dola_cooldown") is not None
                    or self._is_dola_client_not_logged_in(c)
                    or self._is_dola_client_cooling(c)
                )
                if d_known or now_mono >= ctx["deadline"]:
                    ready_items.append((cid_s, ctx))
                elif now_mono - ctx["last_retry_at"] >= 4.0:
                    ctx["last_retry_at"] = now_mono
                    if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            self.plugin_server.send_rpc_action(cid_s, "get_points", {})
                        except Exception:
                            pass
            elif norm_plat == STORY_PLATFORM_PIXVERSE:
                px_known = (
                    c.get("free_quota_available") is not None
                    or c.get("points_known") is not None
                    or self._is_pixverse_client_not_logged_in(c)
                    or self._is_pixverse_client_used(c)
                )
                if px_known or now_mono >= ctx["deadline"]:
                    ready_items.append((cid_s, ctx))
                elif now_mono - ctx["last_retry_at"] >= 4.0:
                    ctx["last_retry_at"] = now_mono
                    if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            self.plugin_server.send_rpc_action(cid_s, "get_points", {"auto_claim": False})
                        except Exception:
                            pass
            elif norm_plat == STORY_PLATFORM_RUNNINGHUB:
                # 必须等到切至「视频 + MiniMax H3」返回明确的 free_quota_available（或确认未登录/已用完），绝不能在 Agent 页提前结束！
                rh_known = (
                    c.get("free_quota_available") is not None
                    or self._rh_is_client_not_logged_in(c)
                    or self._rh_is_client_used(c)
                )
                if rh_known or now_mono >= ctx["deadline"]:
                    ready_items.append((cid_s, ctx))
                elif now_mono - ctx["last_retry_at"] >= 4.0:
                    ctx["last_retry_at"] = now_mono
                    if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            self.plugin_server.send_rpc_action(cid_s, "get_points", {"model": self._active_rh_model(), "auto_prepare": True})
                        except Exception:
                            pass
            else:
                if c.get("points_known") or now_mono >= ctx["deadline"]:
                    ready_items.append((cid_s, ctx))
                elif now_mono - ctx["last_retry_at"] >= 4.0:
                    ctx["last_retry_at"] = now_mono
                    if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            self.plugin_server.send_rpc_action(cid_s, "get_points", {})
                        except Exception:
                            pass

        for cid_s, ctx in ready_items:
            self._story_rolling_probes.pop(cid_s, None)
            self._finalize_story_rolling_client(cid_s, ctx["profile"], ctx["platform"])

        if not self._story_rolling_probes:
            self._story_rolling_probe_timer.stop()

    def _finalize_story_rolling_client(self, cid: str, prof: dict, platform: str):
        norm_plat = normalize_story_platform(platform)
        if not self.rh_wave_active or not self._story_rolling_mode.get(norm_plat):
            return
        if cid in self._story_retired_cids or cid in self._story_rolling_closing_cids:
            return
        if getattr(self, "_rh_draining_stop", False):
            self._retire_story_rolling_client(norm_plat, cid, reason="优雅收尾停止中，不再派发新任务", close_browser=True)
            return
        c = self.plugin_server.get_client(cid) if self.plugin_server else None
        if not isinstance(c, dict):
            self._retire_story_rolling_client(norm_plat, cid, reason="浏览器已离线", close_browser=True)
            return

        iid = str(c.get("instance_id") or cid)
        alias = str(c.get("instance_name") or (prof or {}).get("remark") or (prof or {}).get("display_name") or "")
        label = f"{iid}（{alias}）" if alias else iid

        if norm_plat == STORY_PLATFORM_MUSE:
            pid_m = str((prof or {}).get("id") or "").strip()
            if getattr(self, "_muse_fast_dispatch_active", False):
                fast_q = getattr(self, "_fast_dispatch_queue_by_pid", None) or {}
                fast_t = fast_q.pop(pid_m, None)
                if self._is_muse_client_not_logged_in(c):
                    reason = str(c.get("login_reason") or "Muse 页面未登录")
                    self._mark_client_not_logged_in(cid, reason=reason)
                    if isinstance(fast_t, dict):
                        fast_t["status"] = "失败"
                        fast_t["result_msg"] = f"Muse 未登录（{reason}）"
                        try:
                            from services.muse_async_dispatch_service import upsert_async_dispatch_record
                            upsert_async_dispatch_record(
                                self.get_story_root_dir() or fast_t.get("project_dir") or "",
                                str(fast_t.get("task_id") or ""),
                                {"status": "failed", "reason": fast_t["result_msg"]},
                            )
                        except Exception:
                            pass
                    self._retire_story_rolling_client(norm_plat, cid, reason=f"Muse 未登录（{reason}）", close_browser=True)
                    return
                if self._is_muse_client_cooling(c):
                    if isinstance(fast_t, dict):
                        fast_t["status"] = "失败"
                        fast_t["result_msg"] = "Muse 账号处于额度冷却中"
                        try:
                            from services.muse_async_dispatch_service import upsert_async_dispatch_record
                            upsert_async_dispatch_record(
                                self.get_story_root_dir() or fast_t.get("project_dir") or "",
                                str(fast_t.get("task_id") or ""),
                                {"status": "failed", "reason": fast_t["result_msg"]},
                            )
                        except Exception:
                            pass
                    self._retire_story_rolling_client(norm_plat, cid, reason="Muse 额度冷却中", close_browser=True)
                    return
                if not isinstance(fast_t, dict):
                    self._retire_story_rolling_client(norm_plat, cid, reason="该分身无待快派任务", close_browser=True)
                    return
                fast_t.pop("_failover_pending", None)
                fast_t.pop("_rolling_retry_waiting", None)
                fast_t.pop("_reconnecting", None)
                fast_t["cid"] = cid
                fast_t["iid"] = iid
                fast_t["browser_label"] = label
                fast_t["batch_id"] = ""
                fast_t["status"] = "待发送"
                fast_t["result_msg"] = f"🚀 Muse 快派窗口已就绪 [{label}]，准备发单..."
                self.rh_plan[cid] = {
                    "cid": cid, "iid": iid, "email": c.get("email") or "", "label": label,
                    "platform": STORY_PLATFORM_MUSE, "profile": dict(prof) if isinstance(prof, dict) else None,
                    "client_info": dict(c), "url": str(c.get("url") or ""),
                }
                if not any(x is fast_t for x in self.rh_tasks):
                    self.rh_tasks.append(fast_t)
                self.rh_running = True
                self._story_wave_running_plat_tasks[norm_plat] = True
                self._log_rh(f"🚀 [极速快派 · 单号单发] [{label}] 已配对 [{fast_t.get('segment_name')}]，立即发单！")
                self._refresh_rh_clients()
                self._dispatch_next_rh_task()
                return
            if self._is_muse_profile_busy(cid, pid=pid_m, iid=iid):
                self._log_rh(f"🛡️ [单窗并发 · Muse] 分身 [{label}] 已有在途视频任务，严格单号串行，忽略重复认领 ({cid})")
                return
            if self._is_muse_client_not_logged_in(c):
                reason = str(c.get("login_reason") or "Muse 页面未登录")
                self._mark_client_not_logged_in(cid, reason=reason)
                self._log_rh(f"🔒 [单窗并发] Muse 浏览器 [{label}] 未登录，立即单独关闭并换下一个分身顶上")
                self._retire_story_rolling_client(norm_plat, cid, reason=f"Muse 未登录（{reason}）", close_browser=True)
                return
            if self._is_muse_client_cooling(c):
                self._log_rh(f"❄️ [单窗并发] Muse 浏览器 [{label}] 处于额度冷却中，立即单独关闭并换下一个分身顶上")
                self._retire_story_rolling_client(norm_plat, cid, reason="Muse 额度冷却中", close_browser=True)
                return
            picked = self._pop_story_rolling_tasks(STORY_PLATFORM_MUSE, limit=1)
            if not picked:
                self._log_rh(f"ℹ️ [单窗并发] Muse 浏览器 [{label}] 已无待生成分镜，立即回收该窗口")
                self._retire_story_rolling_client(norm_plat, cid, reason="已无待生成任务", close_browser=True)
                return
            self.rh_plan[cid] = {
                "cid": cid, "iid": iid, "email": c.get("email") or "", "label": label,
                "platform": STORY_PLATFORM_MUSE, "profile": dict(prof) if isinstance(prof, dict) else None,
                "client_info": dict(c), "url": str(c.get("url") or ""),
            }
            existing_objs = {id(x) for x in self.rh_tasks}
            for t in picked:
                t.pop("_failover_pending", None)
                t.pop("_rolling_retry_waiting", None)
                t.pop("_reconnecting", None)
                t["cid"] = cid
                t["iid"] = iid
                t["browser_label"] = label
                if pid_m:
                    t["_profile_id"] = pid_m
                t["batch_id"] = ""
                t["status"] = "待发送"
                t["result_msg"] = f"🎨 Muse 单窗已就绪 [{label}]，准备直存生成..."
                if id(t) not in existing_objs:
                    self.rh_tasks.append(t)
                    existing_objs.add(id(t))
            self.rh_running = True
            self._story_wave_running_plat_tasks[norm_plat] = True
            self._log_rh(f"🎨 [单窗并发 · Muse] [{label}] 已认领 [{picked[0].get('segment_name') or picked[0].get('task_id')}]，开始连续生成！")
            if hasattr(self, "chk_rh_auto_cruise") and self.chk_rh_auto_cruise.isChecked() and not self._rh_cruise_active:
                self.start_rh_cruise(loop=True, wait_first=True)
            self._refresh_rh_clients()
            self._dispatch_next_rh_task()
            return

        if norm_plat == STORY_PLATFORM_DOLA:
            if self._is_dola_client_not_logged_in(c):
                reason = str(c.get("login_reason") or "Dola 页面未登录")
                self._mark_client_not_logged_in(cid, reason=reason)
                self._log_rh(f"🔒 [单窗并发] Dola 浏览器 [{label}] 未登录，立即单独关闭并换下一个分身顶上")
                self._retire_story_rolling_client(norm_plat, cid, reason=f"Dola 未登录（{reason}）", close_browser=True)
                return
            if self._is_dola_client_cooling(c):
                self._log_rh(f"❄️ [单窗并发] Dola 浏览器 [{label}] 处于 7 天冷却中，立即单独关闭并换下一个分身顶上")
                self._retire_story_rolling_client(norm_plat, cid, reason="Dola 7天冷却中", close_browser=True)
                return
            picked = self._pop_story_rolling_tasks(STORY_PLATFORM_DOLA, limit=1)
            if not picked:
                self._log_rh(f"ℹ️ [单窗并发] Dola 浏览器 [{label}] 已无待生成分镜，立即回收该窗口")
                self._retire_story_rolling_client(norm_plat, cid, reason="已无待生成任务", close_browser=True)
                return
            self.rh_plan[cid] = {
                "cid": cid, "iid": iid, "email": c.get("email") or "", "label": label,
                "platform": STORY_PLATFORM_DOLA, "profile": dict(prof) if isinstance(prof, dict) else None,
                "client_info": dict(c), "url": str(c.get("url") or ""),
            }
            existing_objs = {id(x) for x in self.rh_tasks}
            for t in picked:
                t.pop("_failover_pending", None)
                t.pop("_rolling_retry_waiting", None)
                t.pop("_reconnecting", None)
                t["cid"] = cid
                t["iid"] = iid
                t["browser_label"] = label
                t["batch_id"] = ""
                t["status"] = "待发送"
                t["result_msg"] = f"🌱 单窗已就绪 [{label}]，准备派发 Dola..."
                if id(t) not in existing_objs:
                    self.rh_tasks.append(t)
                    existing_objs.add(id(t))
            self.rh_running = True
            self._story_wave_running_plat_tasks[norm_plat] = True
            self._log_rh(f"🌱 [单窗并发 · Dola] [{label}] 已认领 [{picked[0].get('segment_name') or picked[0].get('task_id')}]，立即派发！")
            if hasattr(self, "chk_rh_auto_cruise") and self.chk_rh_auto_cruise.isChecked() and not self._rh_cruise_active:
                self.start_rh_cruise(loop=True, wait_first=True)
            self._refresh_rh_clients()
            self._dispatch_next_rh_task()
            return

        if norm_plat == STORY_PLATFORM_PIXVERSE:
            if self._is_pixverse_client_not_logged_in(c):
                reason = str(c.get("login_reason") or "PixVerse 页面未登录")
                self._mark_client_not_logged_in(cid, reason=reason)
                self._log_rh(f"🔒 [单窗并发] PixVerse 浏览器 [{label}] 未登录，立即单独关闭并换下一个分身顶上")
                self._retire_story_rolling_client(norm_plat, cid, reason=f"PixVerse 未登录（{reason}）", close_browser=True)
                return
            if self._is_pixverse_client_used(c):
                self._mark_client_quota_used(cid, force=True)
                self._log_rh(f"⛔ [单窗并发] PixVerse 浏览器 [{label}] 今日 30 积分已用完，立即单独关闭并换下一个分身顶上")
                self._retire_story_rolling_client(norm_plat, cid, reason="PixVerse 今日已用完", close_browser=True)
                return
            picked = self._pop_story_rolling_tasks(STORY_PLATFORM_PIXVERSE, limit=1)
            if not picked:
                self._log_rh(f"ℹ️ [单窗并发] PixVerse 浏览器 [{label}] 已无待生成分镜，立即回收该窗口")
                self._retire_story_rolling_client(norm_plat, cid, reason="已无待生成任务", close_browser=True)
                return
            self.rh_plan[cid] = {
                "cid": cid, "iid": iid, "email": c.get("email") or "", "label": label,
                "platform": STORY_PLATFORM_PIXVERSE, "profile": dict(prof) if isinstance(prof, dict) else None,
                "client_info": dict(c), "url": str(c.get("url") or ""),
            }
            existing_objs = {id(x) for x in self.rh_tasks}
            for t in picked:
                t.pop("_failover_pending", None)
                t.pop("_rolling_retry_waiting", None)
                t.pop("_reconnecting", None)
                t["cid"] = cid
                t["iid"] = iid
                t["browser_label"] = label
                t["batch_id"] = ""
                t["status"] = "待发送"
                t["result_msg"] = f"🎞️ 单窗已就绪 [{label}]，准备派发 PixVerse (540P·4s)..."
                if id(t) not in existing_objs:
                    self.rh_tasks.append(t)
                    existing_objs.add(id(t))
            self.rh_running = True
            self._story_wave_running_plat_tasks[norm_plat] = True
            self._log_rh(f"🎞️ [单窗并发 · PixVerse] [{label}] 已认领 [{picked[0].get('segment_name') or picked[0].get('task_id')}]，立即派发！")
            if hasattr(self, "chk_rh_auto_cruise") and self.chk_rh_auto_cruise.isChecked() and not self._rh_cruise_active:
                self.start_rh_cruise(loop=True, wait_first=True)
            self._refresh_rh_clients()
            self._dispatch_next_rh_task()
            return

        if norm_plat == STORY_PLATFORM_RUNNINGHUB:
            if self._rh_is_client_not_logged_in(c):
                reason = str(c.get("login_reason") or "RunningHub 页面未登录")
                self._mark_client_not_logged_in(cid, reason=reason)
                self._log_rh(f"🔒 [单窗并发] RH 浏览器 [{label}] 未登录，立即单独关闭并换下一个分身顶上")
                self._retire_story_rolling_client(norm_plat, cid, reason=f"RunningHub 未登录（{reason}）", close_browser=True)
                return
            if self._rh_is_client_used(c):
                self._mark_client_quota_used(cid)
                self._log_rh(f"⛔ [单窗并发] RH 浏览器 [{label}] 今日免费额度已用完，立即单独关闭并换下一个分身顶上")
                self._retire_story_rolling_client(norm_plat, cid, reason="RunningHub 今日免费额度已用完", close_browser=True)
                return

            cap = max(1, int(self.spin_rh_per_browser.value())) if hasattr(self, "spin_rh_per_browser") else 1
            picked = self._pop_story_rolling_tasks(STORY_PLATFORM_RUNNINGHUB, limit=cap)
            if not picked:
                self._log_rh(f"ℹ️ [单窗并发] RH 浏览器 [{label}] 已无待生成正片分镜，立即回收该窗口")
                self._retire_story_rolling_client(norm_plat, cid, reason="已无待生成任务", close_browser=True)
                return

            self.rh_plan[cid] = {
                "cid": cid,
                "iid": iid,
                "email": c.get("email") or "",
                "label": label,
                "platform": STORY_PLATFORM_RUNNINGHUB,
                "profile": dict(prof) if isinstance(prof, dict) else None,
                "client_info": dict(c),
                "url": str(c.get("url") or ""),
            }
            existing_objs = {id(x) for x in self.rh_tasks}
            for t in picked:
                t.pop("_failover_pending", None)
                t.pop("_rolling_retry_waiting", None)
                t.pop("_browser_dl_fallback", None)
                t.pop("_reconnecting", None)
                t["cid"] = cid
                t["iid"] = iid
                t["browser_label"] = label
                t["batch_id"] = ""
                t["status"] = "待发送"
                t["result_msg"] = f"单窗已就绪 [{label}]，准备派发..."
                if id(t) not in existing_objs:
                    self.rh_tasks.append(t)
                    existing_objs.add(id(t))
            self.rh_running = True
            self._story_wave_running_plat_tasks[norm_plat] = True
            names = "、".join(t.get("segment_name") or t.get("task_id") or "" for t in picked[:3])
            self._log_rh(f"🚀 [单窗并发 · H3] [{label}] 已认领 {len(picked)} 条正片 [{names}]，立即派发！")
            if hasattr(self, "chk_rh_auto_cruise") and self.chk_rh_auto_cruise.isChecked() and not self._rh_cruise_active:
                self.start_rh_cruise(loop=True, wait_first=True)
            self._refresh_rh_clients()
            self._dispatch_next_rh_task()
            return

        # Google Flow 单窗并发：按该单个浏览器的剩余积分最大化装入待生成 Flow 分镜
        points_known = bool(c.get("points_known"))
        pts = int(c.get("remaining_points") or 0)
        if not points_known:
            self._log_rh(f"⚠️ [单窗并发] Flow 浏览器 [{label}] 读取积分超时，立即单独关闭并换下一个分身顶上")
            self._retire_story_rolling_client(norm_plat, cid, reason="Flow 积分读取超时", close_browser=True)
            return

        retry_cands = [
            t for t in list(self._story_rolling_retry_tasks.get(STORY_PLATFORM_FLOW) or [])
            if self._story_task_key(t) not in self._story_quarantined_task_ids and t.get("status") != "完成"
        ]
        retry_ids = {self._story_task_key(t) for t in retry_cands if self._story_task_key(t)}
        disk_cands = [
            t for t in self._pop_next_unallocated_pending_tasks(STORY_PLATFORM_FLOW, limit=999)
            if self._story_task_key(t) not in retry_ids
        ]
        all_cands = retry_cands + disk_cands
        if not all_cands:
            self._record_story_wave_flow_points_now([cid])
            self._log_rh(f"ℹ️ [单窗并发] Flow 浏览器 [{label}] 已无待生成口播分镜，立即回收该窗口")
            self._retire_story_rolling_client(norm_plat, cid, reason="已无待生成任务", close_browser=True)
            return

        flow_cap_pts = self._current_flow_max_points()
        assigned_copies, _unalloc = allocate_flow_story_tasks_by_points(
            all_cands,
            [c],
            self.cm,
            max_points_per_account=flow_cap_pts,
        )
        if not assigned_copies:
            self._record_story_wave_flow_points_now([cid])
            self._log_rh(f"⛔ [单窗并发] Flow 浏览器 [{label}] 积分不足（{pts}分），立即单独关闭并换下一个分身顶上")
            self._retire_story_rolling_client(norm_plat, cid, reason=f"Flow 积分不足（{pts}分）", close_browser=True)
            return

        assigned_by_key = {self._story_task_key(a): a for a in assigned_copies}
        assigned_keys = set(assigned_by_key.keys())
        self._story_rolling_retry_tasks[STORY_PLATFORM_FLOW] = [
            t for t in self._story_rolling_retry_tasks.get(STORY_PLATFORM_FLOW, [])
            if self._story_task_key(t) not in assigned_keys
        ]
        matched_orig = [t for t in all_cands if self._story_task_key(t) in assigned_keys]
        self.rh_plan[cid] = {
            "cid": cid,
            "iid": iid,
            "email": c.get("email") or "",
            "label": label,
            "platform": STORY_PLATFORM_FLOW,
            "points": pts,
            "profile": dict(prof) if isinstance(prof, dict) else None,
            "client_info": dict(c),
            "url": str(c.get("url") or ""),
        }
        existing_objs = {id(x) for x in self.rh_tasks}
        tot_pts = 0
        for t in matched_orig:
            ac = assigned_by_key.get(self._story_task_key(t)) or {}
            pcost = int(ac.get("points_cost") or flow_points_for_duration(t.get("duration", 10), self.cm, model=t.get("model") or self._active_flow_model(), resolution=t.get("resolution")))
            tot_pts += pcost
            t.pop("_failover_pending", None)
            t.pop("_rolling_retry_waiting", None)
            t.pop("_reconnecting", None)
            t["cid"] = cid
            t["iid"] = iid
            t["browser_label"] = label
            t["batch_id"] = ""
            t["points_cost"] = pcost
            t["status"] = "待发送"
            t["result_msg"] = f"单窗已就绪 [{label}]（{pts}分，预计消耗 {pcost} 积分）"
            if id(t) not in existing_objs:
                self.rh_tasks.append(t)
                existing_objs.add(id(t))

        self.rh_running = True
        self._story_wave_running_plat_tasks[norm_plat] = True
        if cid not in self._story_flow_upload_queue:
            self._story_flow_upload_queue.append(cid)
        names = "、".join(t.get("segment_name") or t.get("task_id") or "" for t in matched_orig[:3])
        self._log_rh(f"🌊 [单窗并发 · Flow] [{label}]（{pts}分）已认领 {len(matched_orig)} 条口播 [{names}]（共 {tot_pts} 分），立即上传并派发！")
        if hasattr(self, "chk_rh_auto_cruise") and self.chk_rh_auto_cruise.isChecked() and not self._rh_cruise_active:
            self.start_rh_cruise(loop=True, wait_first=True)
        self._refresh_rh_clients()
        self._pump_next_story_flow_upload()

    def _maybe_complete_story_rolling_clients(self):
        """单窗动态并发：扫描所有已分配浏览器，任意 1 个浏览器名下任务全部落定即刻单独关闭并补位。"""
        if not self.rh_wave_active:
            return
        for plat in (STORY_PLATFORM_MUSE, STORY_PLATFORM_DOLA, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_RUNNINGHUB, STORY_PLATFORM_FLOW):
            if not self._is_story_rolling_platform(plat):
                continue
            for cid, pinfo in list((self.rh_plan or {}).items()):
                if normalize_story_platform((pinfo or {}).get("platform")) != plat:
                    continue
                if (
                    not cid
                    or cid in self._story_retired_cids
                    or cid in self._story_rolling_closing_cids
                    or cid in self._story_rolling_probes
                    or cid in self._story_rolling_post_points
                    or cid in self._story_reopen_closing_cids
                    or any(
                        str((e or {}).get("old_cid") or "") == cid or str((e or {}).get("new_cid") or "") == cid
                        for e in self._story_reopen_retries.values()
                    )
                    or any(
                        str(t.get("_deferred_reopen_cid") or "") == cid and t.get("_reopen_retry_pending")
                        for t in self.rh_tasks
                    )
                ):
                    continue
                cid_in_flight = [
                    t for t in self.rh_tasks
                    if t.get("cid") == cid
                    and self._is_task_still_in_flight(t)
                    and not t.get("_rolling_retry_waiting")
                ]
                if cid_in_flight:
                    continue
                if plat == STORY_PLATFORM_MUSE:
                    if getattr(self, "_muse_fast_dispatch_active", False):
                        self._retire_story_rolling_client(plat, cid, reason="Muse 快派完成，释放窗口", close_browser=True)
                        continue
                    # 若同一 Muse 分身正在切新旁聊等待重连或已有新连接正在跑任务，绝不重复派发或提前误关！
                    pid_chk, iid_chk, _ = self._muse_identity_tokens(cid)
                    pending_m = getattr(self, "_muse_pending_continue", None) or {}
                    if any(k and k in pending_m for k in (pid_chk, iid_chk, cid)):
                        continue
                    if self._is_muse_profile_busy(cid, pid=pid_chk, iid=iid_chk):
                        # 旧死 cid 已被同分身新 cid 接替，静默清理旧 plan 记录而不关新窗！
                        if not (self.plugin_server and self.plugin_server.get_client(cid)):
                            self.rh_plan.pop(cid, None)
                            self._story_retired_cids.add(cid)
                        continue
                    # Muse 浏览器若仍健康（在线、未冷却、未失联）且还有未认领 Muse 任务，先喂下一条而不是关窗！
                    c_live_m = self.plugin_server.get_client(cid) if self.plugin_server else None
                    if isinstance(c_live_m, dict) and (self._is_muse_client_cooling(c_live_m) or self._is_muse_client_not_logged_in(c_live_m)):
                        self._retire_story_rolling_client(plat, cid, reason="Muse 7天/额度上限已达或未登录", close_browser=True)
                        continue
                    if self._try_continue_muse_rolling_client(cid):
                        continue
                    self._retire_story_rolling_client(plat, cid, reason="Muse 任务已完成或账号冷却", close_browser=True)
                elif plat == STORY_PLATFORM_FLOW:
                    self._refresh_single_story_flow_points_then_retire(cid, reason="单窗任务完成", close_browser=None)
                else:
                    self._retire_story_rolling_client(plat, cid, reason="单窗任务完成", close_browser=None)

    def _should_requeue_story_flow_rolling_client(self, cid_s: str, client_dict: dict | None) -> bool:
        """判断刚完单的 Flow 浏览器是否应排入「高积分兜底池」（仅允许 Pro 兜底、剩余积分够最小未完成任务且还有待跑 Flow 分镜）。"""
        if not self._current_flow_allow_pro_fallback():
            return False
        if not isinstance(client_dict, dict) or not client_dict.get("points_known"):
            return False
        pts = int(client_dict.get("remaining_points") or 0)
        if pts <= 0:
            return False
        pending_cnt = self._count_unassigned_pending_segments_for_platform(STORY_PLATFORM_FLOW)
        if pending_cnt <= 0:
            return False
        min_needed = 9
        try:
            all_checked = bool((self._rh_wave_cfg or {}).get("all_projects", True))
            targets = self._checked_projects() if all_checked else ([self.current_project] if self.current_project else [])
            if targets:
                scope = build_runninghub_tasks_payload(
                    targets, only_incomplete=True, defaults=self._current_rh_defaults(), platform_filter=STORY_PLATFORM_FLOW
                ).get("tasks") or []
                min_needed = self._get_story_flow_wave_min_points(scope)
        except Exception:
            pass
        return pts >= max(1, int(min_needed or 9))

    def _refresh_single_story_flow_points_then_retire(
        self,
        cid: str,
        *,
        reason: str = "单窗任务完成",
        close_browser: bool | None = None,
    ):
        cid_s = str(cid or "").strip()
        if not cid_s or cid_s in self._story_retired_cids or cid_s in self._story_rolling_closing_cids:
            return
        self._story_rolling_closing_cids.add(cid_s)
        c = self.plugin_server.get_client(cid_s) if self.plugin_server else None
        if not isinstance(c, dict):
            self._story_rolling_closing_cids.discard(cid_s)
            self._retire_story_rolling_client(STORY_PLATFORM_FLOW, cid_s, reason=reason, close_browser=close_browser)
            return
        baseline_ts = float(c.get("points_updated_at") or 0.0)
        sent = False
        if callable(getattr(self.plugin_server, "send_rpc_action", None)):
            try:
                sent = bool(self.plugin_server.send_rpc_action(cid_s, "get_points", {}))
            except Exception:
                sent = False
        if not sent:
            self._record_story_wave_flow_points_now([cid_s])
            rq = self._should_requeue_story_flow_rolling_client(cid_s, c)
            self._story_rolling_closing_cids.discard(cid_s)
            self._retire_story_rolling_client(
                STORY_PLATFORM_FLOW, cid_s, reason=reason, close_browser=close_browser, requeue_profile=rq
            )
            return
        self._story_rolling_post_points[cid_s] = {
            "baseline_ts": baseline_ts,
            "deadline": time.monotonic() + 8.0,
            "reason": reason,
            "close_browser": close_browser,
        }
        if not self._story_rolling_post_points_timer.isActive():
            self._story_rolling_post_points_timer.start()

    def _poll_story_rolling_post_points(self):
        if not self.rh_wave_active or not self._story_rolling_post_points:
            self._story_rolling_post_points_timer.stop()
            return
        now_mono = time.monotonic()
        done_items: list[tuple[str, dict, dict | None]] = []
        for cid_s, ctx in list(self._story_rolling_post_points.items()):
            c = self.plugin_server.get_client(cid_s) if self.plugin_server else None
            if c is None or float(c.get("points_updated_at") or 0.0) > float(ctx.get("baseline_ts") or 0.0) or now_mono >= float(ctx.get("deadline") or 0.0):
                done_items.append((cid_s, ctx, c))
        for cid_s, ctx, c in done_items:
            self._story_rolling_post_points.pop(cid_s, None)
            self._record_story_wave_flow_points_now([cid_s])
            rq = self._should_requeue_story_flow_rolling_client(cid_s, c)
            self._story_rolling_closing_cids.discard(cid_s)
            self._retire_story_rolling_client(
                STORY_PLATFORM_FLOW,
                cid_s,
                reason=str(ctx.get("reason") or "单窗任务完成"),
                close_browser=ctx.get("close_browser"),
                requeue_profile=rq,
            )
        if not self._story_rolling_post_points:
            self._story_rolling_post_points_timer.stop()

    def _retire_story_rolling_client(
        self,
        platform: str,
        cid: str,
        *,
        reason: str = "单窗任务完成",
        close_browser: bool | None = None,
        requeue_profile: bool = False,
    ):
        """单窗动态并发回收口：单独关闭这 1 个浏览器并立刻补开下 1 个分身，绝不影响其他运行中窗口。"""
        norm_plat = normalize_story_platform(platform)
        cid_s = str(cid or "").strip()
        if not cid_s or cid_s in self._story_retired_cids:
            return
        # 先解析 profile_id / prof / iid，再清理 rh_plan 与 _muse_pending_continue，避免 cid 漂移导致无法关窗或卡工位
        pid_s = ""
        fc_iid = ""
        prof_obj = None
        plan_info = (self.rh_plan or {}).get(cid_s) or {}
        if isinstance(plan_info.get("profile"), dict):
            prof_obj = plan_info.get("profile")
        if norm_plat == STORY_PLATFORM_MUSE:
            try:
                pid_s, fc_iid, _ = self._muse_identity_tokens(cid_s)
            except Exception:
                pid_s, fc_iid = "", ""
        if not pid_s:
            pid_s = str((prof_obj or {}).get("id") or "").strip()
        pending_m = getattr(self, "_muse_pending_continue", None)
        if isinstance(pending_m, dict):
            for k in (cid_s, pid_s, fc_iid):
                if k:
                    pending_m.pop(k, None)
        self.rh_plan.pop(cid_s, None)

        self._story_retired_cids.add(cid_s)
        self._story_rolling_closing_cids.discard(cid_s)
        self._story_rolling_cleaned_cids.discard(cid_s)
        self._story_rolling_probes.pop(cid_s, None)
        self._story_rolling_post_points.pop(cid_s, None)
        if not self._story_rolling_probes and self._story_rolling_probe_timer.isActive():
            self._story_rolling_probe_timer.stop()
        if not self._story_rolling_post_points and self._story_rolling_post_points_timer.isActive():
            self._story_rolling_post_points_timer.stop()
        self._rh_wave_ready_cids.discard(cid_s)
        self._flow_wave_ready_cids.discard(cid_s)
        self._dola_wave_ready_cids.discard(cid_s)
        self._pixverse_wave_ready_cids.discard(cid_s)
        self._muse_wave_ready_cids.discard(cid_s)
        if cid_s in self._story_flow_upload_queue:
            self._story_flow_upload_queue = [x for x in self._story_flow_upload_queue if x != cid_s]
        sched = self._get_wave_scheduler_for_platform(norm_plat)
        comp_res = None
        if sched and callable(getattr(sched, "complete_single_client", None)):
            to_reserve = bool(requeue_profile and norm_plat == STORY_PLATFORM_FLOW)
            try:
                comp_res = sched.complete_single_client(
                    cid_s,
                    pid=pid_s,
                    reason=reason,
                    close_browser=close_browser,
                    requeue_profile=bool(requeue_profile),
                    max_requeues=0 if to_reserve else None,
                    requeue_to_reserve=to_reserve,
                )
            except TypeError:
                comp_res = sched.complete_single_client(
                    cid_s,
                    reason=reason,
                    close_browser=close_browser,
                    requeue_profile=bool(requeue_profile),
                )
        # 强制兜底：若显式要求关窗（例如 Muse 达到 7 天上限/未登录）且调度器未能关掉或判定 already_closed，仍强制关窗、释放工位与租约并触发补位！
        if close_browser is True and (
            not isinstance(comp_res, dict) or comp_res.get("already_closed") or not comp_res.get("closed")
        ):
            try:
                if self.plugin_server and hasattr(self.plugin_server, "close_client_browser"):
                    self.plugin_server.close_client_browser(cid_s)
            except Exception:
                pass
            if isinstance(prof_obj, dict):
                try:
                    from services.browser_launcher import close_browser_profile, is_profile_safe_to_close
                    safe_c, _ = is_profile_safe_to_close(
                        prof_obj,
                        owner_id=getattr(sched, "_owner_id", "") if sched else "",
                        own_platform=norm_plat,
                        plugin_server=self.plugin_server,
                        model=self._get_bm_model(),
                    )
                    if safe_c:
                        close_browser_profile(prof_obj, self.plugin_server, cid_s)
                except Exception:
                    pass
            try:
                from services.browser_dock_manager import get_browser_dock_manager
                dock = get_browser_dock_manager()
                if pid_s:
                    dock.release_slot_by_profile(pid_s, client_id=cid_s, force=True)
                dock.release_slot_by_client(cid_s, force=True)
            except Exception:
                pass
            if pid_s:
                try:
                    from services.browser_launcher import get_browser_lease_manager
                    owner_id = str(getattr(sched, "_owner_id", "") or "") if sched else ""
                    if owner_id:
                        get_browser_lease_manager().release_profiles([pid_s], owner_id=owner_id)
                except Exception:
                    pass
            if sched and callable(getattr(sched, "recheck_rolling_slots", None)):
                try:
                    sched.recheck_rolling_slots()
                except Exception:
                    pass

    def _bind_rh_wave_replacement_signals(self, sched, platform: str = ""):
        if sched is None:
            return
        if not getattr(sched, "_story_rep_signals_bound", False):
            if hasattr(sched, "replacement_ready") and hasattr(sched.replacement_ready, "connect"):
                sched.replacement_ready.connect(self._on_rh_wave_replacement_ready)
            if hasattr(sched, "replacement_exhausted") and hasattr(sched.replacement_exhausted, "connect"):
                sched.replacement_exhausted.connect(self._on_rh_wave_replacement_exhausted)
            try:
                sched._story_rep_signals_bound = True
            except Exception:
                pass
        if platform and not getattr(sched, "_story_client_ready_bound", False):
            norm_p = normalize_story_platform(platform)
            if hasattr(sched, "client_ready") and hasattr(sched.client_ready, "connect"):
                sched.client_ready.connect(
                    lambda cid, prof, pl=norm_p: self._on_story_rolling_client_ready(pl, cid, prof)
                )
            try:
                sched._story_client_ready_bound = True
            except Exception:
                pass

    def _ensure_rh_wave_scheduler(self):
        if self._rh_wave_scheduler is not None:
            self._bind_rh_wave_replacement_signals(self._rh_wave_scheduler, STORY_PLATFORM_RUNNINGHUB)
            return self._rh_wave_scheduler
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        bm_model = (getattr(self.mw, "browser_manager_model", None) if self.mw else None) or (
            getattr(bm_tab, "model", None) if bm_tab else None
        )
        if not bm_model:
            return None
        from services.browser_launcher import BrowserWaveScheduler
        sched = BrowserWaveScheduler(bm_model, self.plugin_server, owner_label="🎬 故事视频(RH)", parent=self)
        sched.log_signal.connect(self._log_rh)
        sched.status_changed.connect(lambda txt: self._update_dual_wave_status(STORY_PLATFORM_RUNNINGHUB, txt))
        sched.wave_ready.connect(
            lambda wi, tw, cids, wps: self._on_platform_wave_ready(STORY_PLATFORM_RUNNINGHUB, wi, tw, cids, wps)
        )
        sched.all_finished.connect(
            lambda ok, summary: self._on_platform_wave_all_finished(STORY_PLATFORM_RUNNINGHUB, ok, summary)
        )
        self._bind_rh_wave_replacement_signals(sched, STORY_PLATFORM_RUNNINGHUB)
        self._rh_wave_scheduler = sched
        return sched

    def _ensure_flow_wave_scheduler(self):
        if self._flow_wave_scheduler is not None:
            self._bind_rh_wave_replacement_signals(self._flow_wave_scheduler, STORY_PLATFORM_FLOW)
            return self._flow_wave_scheduler
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        bm_model = (getattr(self.mw, "browser_manager_model", None) if self.mw else None) or (
            getattr(bm_tab, "model", None) if bm_tab else None
        )
        if not bm_model:
            return None
        from services.browser_launcher import BrowserWaveScheduler
        sched = BrowserWaveScheduler(bm_model, self.plugin_server, owner_label="🎬 故事视频(Flow)", parent=self)
        sched.log_signal.connect(self._log_rh)
        sched.status_changed.connect(lambda txt: self._update_dual_wave_status(STORY_PLATFORM_FLOW, txt))
        sched.wave_ready.connect(
            lambda wi, tw, cids, wps: self._on_platform_wave_ready(STORY_PLATFORM_FLOW, wi, tw, cids, wps)
        )
        sched.all_finished.connect(
            lambda ok, summary: self._on_platform_wave_all_finished(STORY_PLATFORM_FLOW, ok, summary)
        )
        self._bind_rh_wave_replacement_signals(sched, STORY_PLATFORM_FLOW)
        self._flow_wave_scheduler = sched
        return sched

    def _ensure_dola_wave_scheduler(self):
        if self._dola_wave_scheduler is not None:
            self._bind_rh_wave_replacement_signals(self._dola_wave_scheduler, STORY_PLATFORM_DOLA)
            return self._dola_wave_scheduler
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        bm_model = (getattr(self.mw, "browser_manager_model", None) if self.mw else None) or (
            getattr(bm_tab, "model", None) if bm_tab else None
        )
        if not bm_model:
            return None
        from services.browser_launcher import BrowserWaveScheduler
        sched = BrowserWaveScheduler(bm_model, self.plugin_server, owner_label="🌱 故事视频(Dola)", parent=self)
        sched.log_signal.connect(self._log_rh)
        sched.status_changed.connect(lambda txt: self._update_dual_wave_status(STORY_PLATFORM_DOLA, txt))
        sched.wave_ready.connect(
            lambda wi, tw, cids, wps: self._on_platform_wave_ready(STORY_PLATFORM_DOLA, wi, tw, cids, wps)
        )
        sched.all_finished.connect(
            lambda ok, summary: self._on_platform_wave_all_finished(STORY_PLATFORM_DOLA, ok, summary)
        )
        self._bind_rh_wave_replacement_signals(sched, STORY_PLATFORM_DOLA)
        self._dola_wave_scheduler = sched
        return sched

    def _ensure_pixverse_wave_scheduler(self):
        if self._pixverse_wave_scheduler is not None:
            self._bind_rh_wave_replacement_signals(self._pixverse_wave_scheduler, STORY_PLATFORM_PIXVERSE)
            return self._pixverse_wave_scheduler
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        bm_model = (getattr(self.mw, "browser_manager_model", None) if self.mw else None) or (
            getattr(bm_tab, "model", None) if bm_tab else None
        )
        if not bm_model:
            return None
        from services.browser_launcher import BrowserWaveScheduler
        sched = BrowserWaveScheduler(bm_model, self.plugin_server, owner_label="🎞️ 故事视频(PixVerse)", parent=self)
        sched.log_signal.connect(self._log_rh)
        sched.status_changed.connect(lambda txt: self._update_dual_wave_status(STORY_PLATFORM_PIXVERSE, txt))
        sched.wave_ready.connect(
            lambda wi, tw, cids, wps: self._on_platform_wave_ready(STORY_PLATFORM_PIXVERSE, wi, tw, cids, wps)
        )
        sched.all_finished.connect(
            lambda ok, summary: self._on_platform_wave_all_finished(STORY_PLATFORM_PIXVERSE, ok, summary)
        )
        self._bind_rh_wave_replacement_signals(sched, STORY_PLATFORM_PIXVERSE)
        self._pixverse_wave_scheduler = sched
        return sched

    def _ensure_muse_wave_scheduler(self):
        if self._muse_wave_scheduler is not None:
            self._bind_rh_wave_replacement_signals(self._muse_wave_scheduler, STORY_PLATFORM_MUSE)
            return self._muse_wave_scheduler
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        bm_model = (getattr(self.mw, "browser_manager_model", None) if self.mw else None) or (
            getattr(bm_tab, "model", None) if bm_tab else None
        )
        if not bm_model:
            return None
        from services.browser_launcher import BrowserWaveScheduler
        sched = BrowserWaveScheduler(bm_model, self.plugin_server, owner_label="🎨 故事视频(Muse)", parent=self)
        sched.log_signal.connect(self._log_rh)
        sched.status_changed.connect(lambda txt: self._update_dual_wave_status(STORY_PLATFORM_MUSE, txt))
        sched.wave_ready.connect(
            lambda wi, tw, cids, wps: self._on_platform_wave_ready(STORY_PLATFORM_MUSE, wi, tw, cids, wps)
        )
        sched.all_finished.connect(
            lambda ok, summary: self._on_platform_wave_all_finished(STORY_PLATFORM_MUSE, ok, summary)
        )
        self._bind_rh_wave_replacement_signals(sched, STORY_PLATFORM_MUSE)
        self._muse_wave_scheduler = sched
        return sched

    def _count_pending_segments_for_platform(self, platform: str = "") -> int:
        self._ensure_projects_indexed_for_scheduling()
        all_checked = bool((self._rh_wave_cfg or {}).get("all_projects", True))
        targets = self._checked_projects() if all_checked else ([self.current_project] if self.current_project else [])
        if not targets:
            return 0
        payload = build_runninghub_tasks_payload(
            targets,
            only_incomplete=True,
            defaults=self._current_rh_defaults(),
            platform_filter=platform,
        )
        return sum(
            1
            for t in (payload.get("tasks") or [])
            if not t.get("engine_blocked")
            and self._story_task_key(t) not in self._story_quarantined_task_ids
        )

    def _has_pending_segments_for_platform(self, platform: str = "") -> bool:
        return self._count_pending_segments_for_platform(platform) > 0

    def _has_pending_rh_segments(self) -> bool:
        return self._has_pending_segments_for_platform(self._story_wave_current_phase or "")

    def on_rh_wave_start(self):
        self._rh_draining_stop = False
        if self.rh_wave_active:
            QMessageBox.information(self, "提示", "故事视频分批启停正在运行中，点击「⏹ 停止」可立即中止。")
            return
        if self.rh_running:
            QMessageBox.warning(self, "提示", "托管队列正在执行中，请先等待或停止当前任务。")
            return
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        if not bm_tab:
            QMessageBox.warning(self, "提示", "尚未初始化「🌐 浏览器管理」模块。")
            return
        if self.get_story_root_dir():
            self.reload_story_projects(from_watcher=False)

        init_targets = self._checked_projects() or ([self.current_project] if self.current_project else [])
        init_tasks = build_runninghub_tasks_payload(init_targets, only_incomplete=True, defaults=self._current_rh_defaults()).get("tasks") or []
        dola_cnt = sum(1 for t in init_tasks if not t.get("engine_blocked") and normalize_story_platform(t.get("platform")) == STORY_PLATFORM_DOLA)
        pixverse_cnt = sum(1 for t in init_tasks if not t.get("engine_blocked") and normalize_story_platform(t.get("platform")) == STORY_PLATFORM_PIXVERSE)
        muse_cnt = sum(1 for t in init_tasks if not t.get("engine_blocked") and normalize_story_platform(t.get("platform")) == STORY_PLATFORM_MUSE)
        rh_cnt = sum(1 for t in init_tasks if not t.get("engine_blocked") and normalize_story_platform(t.get("platform")) == STORY_PLATFORM_RUNNINGHUB)
        flow_cnt = sum(1 for t in init_tasks if not t.get("engine_blocked") and normalize_story_platform(t.get("platform")) == STORY_PLATFORM_FLOW)
        colab_cnt = sum(1 for t in init_tasks if not t.get("engine_blocked") and normalize_story_platform(t.get("platform")) == STORY_PLATFORM_COLAB_H3)

        groups, counts, checked_cnt, total_cnt = self._rh_browser_group_stats()
        saved_wsize = int(getattr(self.cm, "story_wave_size", 10) or 10) if self.cm else 10
        saved_flow_wsize = int(getattr(self.cm, "story_flow_wave_size", 3) or 3) if self.cm else 3
        saved_dola_wsize = int(getattr(self.cm, "story_dola_wave_size", 4) or 4) if self.cm else 4
        saved_px_wsize = int(getattr(self.cm, "story_pixverse_wave_size", 6) or 6) if self.cm else 6
        saved_muse_wsize = int(getattr(self.cm, "story_muse_wave_size", 3) or 3) if self.cm else 3
        saved_flow_max_pts = self._current_flow_max_points()
        saved_flow_pro_fb = self._current_flow_allow_pro_fallback()
        saved_timeout = int(getattr(self.cm, "story_wave_timeout", 60) or 60) if self.cm else 60
        saved_auto_close = bool(getattr(self.cm, "story_wave_auto_close", True)) if self.cm else True
        saved_all_projs = bool(getattr(self.cm, "story_wave_all_projects", True)) if self.cm else True
        def_muse_g = "Muse分组" if ("Muse分组" in groups and self.muse_wave_group not in ("__ALL__", "__CHECKED__") and self.muse_wave_group not in groups) else (
            "__ALL__" if self.muse_wave_group in ("__ALL__", "__CHECKED__") else self.muse_wave_group
        )
        dlg = StoryDualWaveConfigDialog(
            groups=groups,
            checked_count=checked_cnt,
            total_count=total_cnt,
            rh_pending_count=rh_cnt,
            flow_pending_count=flow_cnt,
            colab_pending_count=colab_cnt,
            pending_dola=dola_cnt,
            pending_pixverse=pixverse_cnt,
            pending_muse=muse_cnt,
            default_rh_group="__ALL__" if self.rh_wave_group in ("__ALL__", "__CHECKED__") else self.rh_wave_group,
            default_rh_only_checked=(self.rh_wave_group == "__CHECKED__") and checked_cnt > 0,
            default_flow_group="__ALL__" if self.flow_wave_group in ("__ALL__", "__CHECKED__") else self.flow_wave_group,
            default_flow_only_checked=(self.flow_wave_group == "__CHECKED__") and checked_cnt > 0,
            default_dola_group="__ALL__" if self.dola_wave_group in ("__ALL__", "__CHECKED__") else self.dola_wave_group,
            default_dola_only_checked=(self.dola_wave_group == "__CHECKED__") and checked_cnt > 0,
            default_pixverse_group="__ALL__" if self.pixverse_wave_group in ("__ALL__", "__CHECKED__") else self.pixverse_wave_group,
            default_pixverse_only_checked=(self.pixverse_wave_group == "__CHECKED__") and checked_cnt > 0,
            default_muse_group=def_muse_g,
            default_muse_only_checked=(self.muse_wave_group == "__CHECKED__") and checked_cnt > 0,
            default_muse_exec_mode=self._current_muse_exec_mode(),
            default_wave_size=saved_wsize,
            default_flow_wave_size=saved_flow_wsize,
            default_dola_wave_size=saved_dola_wsize,
            default_pixverse_wave_size=saved_px_wsize,
            default_muse_wave_size=saved_muse_wsize,
            default_flow_max_points=saved_flow_max_pts,
            default_flow_allow_pro_fallback=saved_flow_pro_fb,
            default_timeout=saved_timeout,
            default_auto_close=saved_auto_close,
            default_all_projects=saved_all_projs,
            group_counts=counts,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        cfg = dlg.values()
        self.rh_wave_group = "__CHECKED__" if cfg["rh_only_checked"] else (cfg["rh_group_name"] or "__ALL__")
        self.flow_wave_group = "__CHECKED__" if cfg["flow_only_checked"] else (cfg["flow_group_name"] or "__ALL__")
        self.dola_wave_group = "__CHECKED__" if cfg.get("dola_only_checked") else (cfg.get("dola_group_name") or "__ALL__")
        self.pixverse_wave_group = "__CHECKED__" if cfg.get("pixverse_only_checked") else (cfg.get("pixverse_group_name") or "__ALL__")
        self.muse_wave_group = "__CHECKED__" if cfg.get("muse_only_checked") else (cfg.get("muse_group_name") or "Muse分组")
        self.refresh_rh_browser_group_combo()
        flow_max_pts_cfg = max(0, min(10000, int(cfg.get("flow_max_points", saved_flow_max_pts) or 0)))
        flow_pro_fb_cfg = bool(cfg.get("flow_allow_pro_fallback", saved_flow_pro_fb))
        if hasattr(self, "spin_story_flow_max_points"):
            self.spin_story_flow_max_points.blockSignals(True)
            self.spin_story_flow_max_points.setValue(flow_max_pts_cfg)
            self.spin_story_flow_max_points.blockSignals(False)
        if hasattr(self, "chk_story_flow_pro_fallback"):
            self.chk_story_flow_pro_fallback.blockSignals(True)
            self.chk_story_flow_pro_fallback.setChecked(flow_pro_fb_cfg)
            self.chk_story_flow_pro_fallback.blockSignals(False)
        if self.cm:
            self.cm.story_rh_browser_group = self.rh_wave_group
            self.cm.story_flow_browser_group = self.flow_wave_group
            self.cm.story_dola_browser_group = self.dola_wave_group
            self.cm.story_pixverse_browser_group = self.pixverse_wave_group
            self.cm.story_muse_browser_group = self.muse_wave_group
            self.cm.story_wave_size = max(1, min(50, int(cfg.get("rh_wave_size", cfg.get("wave_size", 10)) or 10)))
            self.cm.story_flow_wave_size = max(1, min(20, int(cfg.get("flow_wave_size", 3) or 3)))
            self.cm.story_dola_wave_size = max(1, min(20, int(cfg.get("dola_wave_size", 4) or 4)))
            self.cm.story_pixverse_wave_size = max(1, min(30, int(cfg.get("pixverse_wave_size", 6) or 6)))
            self.cm.story_muse_wave_size = max(1, min(20, int(cfg.get("muse_wave_size", 3) or 3)))
            self.cm.story_flow_max_points = flow_max_pts_cfg
            self.cm.story_flow_allow_pro_fallback = flow_pro_fb_cfg
            self.cm.story_wave_timeout = max(10, min(300, int(cfg.get("connect_timeout_sec", 60) or 60)))
            self.cm.story_wave_auto_close = bool(cfg.get("auto_close_wave", True))
            self.cm.story_wave_all_projects = bool(cfg.get("all_projects", True))
            chosen_m_mode = str(cfg.get("muse_exec_mode") or "").strip().lower()
            if chosen_m_mode in ("direct", "fast_async") and self.cm.muse_exec_mode != "sheet_patrol":
                self.cm.muse_exec_mode = chosen_m_mode
            self.cm.save()
        self._apply_muse_exec_mode_ui()
        self._update_rh_hosted_param_summary()
        if cfg.get("save_only"):
            self._log_rh(
                f"💾 已保存故事视频多引擎单窗并发参数（Muse {cfg.get('muse_wave_size', 3)} · Flow {cfg.get('flow_wave_size', 3)} · "
                f"Dola {cfg.get('dola_wave_size', 4)} · PixVerse {cfg.get('pixverse_wave_size', 6)} · RH {cfg.get('rh_wave_size', 10)}）"
            )
            return

        targets = self._checked_projects() if cfg["all_projects"] else ([self.current_project] if self.current_project else [])
        all_scope_tasks = build_runninghub_tasks_payload(targets, only_incomplete=True, defaults=self._current_rh_defaults()).get("tasks") or []
        blocked_scope = [t for t in all_scope_tasks if t.get("engine_blocked")]
        valid_scope = [t for t in all_scope_tasks if not t.get("engine_blocked")]
        if not valid_scope:
            msg = "所选故事项目没有可执行的未完成分镜任务。"
            if blocked_scope:
                msg += "\n\n（存在参考图超限分镜：" + "；".join(f"{b['segment_name']}" for b in blocked_scope[:4]) + "）"
            QMessageBox.information(self, "提示", msg)
            return

        engine_scope = str(cfg.get("engine_scope") or "all").strip().lower()
        if engine_scope == STORY_PLATFORM_MUSE and self._current_muse_exec_mode() == "fast_async":
            self.on_muse_fast_dispatch_start(
                retry_only=False,
                all_projects=bool(cfg.get("all_projects", True)),
            )
            return
        need_muse = engine_scope in ("all", STORY_PLATFORM_MUSE) and any(
            normalize_story_platform(t.get("platform")) == STORY_PLATFORM_MUSE for t in valid_scope
        )
        if engine_scope == "all" and need_muse and self._current_muse_exec_mode() == "fast_async":
            self._log_rh("ℹ️ 当前 Muse 处于「🚀 极速快派」模式，跳过直连 Muse 浏览器波次（请点分镜表上方「🚀 一键快派」派发 Muse）")
            need_muse = False
        need_colab = engine_scope in ("all", STORY_PLATFORM_COLAB_H3) and any(
            normalize_story_platform(t.get("platform")) == STORY_PLATFORM_COLAB_H3 for t in valid_scope
        )
        need_dola = engine_scope in ("all", STORY_PLATFORM_DOLA) and any(
            normalize_story_platform(t.get("platform")) == STORY_PLATFORM_DOLA for t in valid_scope
        )
        need_pixverse = engine_scope in ("all", STORY_PLATFORM_PIXVERSE) and any(
            normalize_story_platform(t.get("platform")) == STORY_PLATFORM_PIXVERSE for t in valid_scope
        )
        need_rh = engine_scope in ("all", STORY_PLATFORM_RUNNINGHUB) and any(
            normalize_story_platform(t.get("platform")) == STORY_PLATFORM_RUNNINGHUB for t in valid_scope
        )
        need_flow = engine_scope in ("all", STORY_PLATFORM_FLOW) and any(
            normalize_story_platform(t.get("platform")) == STORY_PLATFORM_FLOW for t in valid_scope
        )
        if not need_muse and not need_colab and not need_dola and not need_pixverse and not need_rh and not need_flow:
            scope_lbl = {
                STORY_PLATFORM_MUSE: "Muse 智能体",
                STORY_PLATFORM_COLAB_H3: "Colab H3",
                STORY_PLATFORM_DOLA: "Dola Seedance 2.0",
                STORY_PLATFORM_PIXVERSE: "PixVerse V6",
                STORY_PLATFORM_RUNNINGHUB: "RunningHub H3",
                STORY_PLATFORM_FLOW: "Google Flow",
            }.get(engine_scope, "所选引擎")
            QMessageBox.information(self, "提示", f"当前范围内没有待执行的 {scope_lbl} 分镜任务。")
            return

        bm_model = self._get_bm_model()
        phases = []
        if need_muse:
            ms_profiles = bm_tab.get_profiles_for_wave(
                group_name=cfg.get("muse_group_name", "Muse分组"),
                only_checked=bool(cfg.get("muse_only_checked")),
            )
            if not ms_profiles:
                QMessageBox.information(self, "暂无可用 Muse 分身", "Muse 执行分组为空，请先在「🌐 浏览器管理」为对应分身打上「Muse分组」标签。")
                return
            if bm_model and callable(getattr(bm_model, "filter_and_order_muse_profiles_for_wave", None)):
                kept_ms, skipped_ms = bm_model.filter_and_order_muse_profiles_for_wave(ms_profiles)
                if skipped_ms:
                    self._log_rh(f"⏭️ Muse 单窗并发已自动跳过冷却中/未登录分身 {len(skipped_ms)} 个，剩余 {len(kept_ms)} 个")
                ms_profiles = kept_ms
                if not ms_profiles:
                    QMessageBox.information(self, "暂无可用 Muse 账号", "所选 Muse 分身当前均未登录或处于额度冷却期内（可在「🌐 浏览器管理」右键清除冷却）。")
                    return
            phases.append({"platform": STORY_PLATFORM_MUSE, "profiles": ms_profiles})
        if need_dola:
            dl_profiles = bm_tab.get_profiles_for_wave(
                group_name=cfg.get("dola_group_name", "__ALL__"),
                only_checked=bool(cfg.get("dola_only_checked")),
            )
            if not dl_profiles:
                QMessageBox.information(self, "暂无可用 Dola 分身", "Dola 执行分组为空，请先在「🌐 浏览器管理」为对应分身分配标签。")
                return
            if bm_model and callable(getattr(bm_model, "filter_and_order_dola_profiles_for_wave", None)):
                kept_dl, skipped_dl = bm_model.filter_and_order_dola_profiles_for_wave(dl_profiles)
                if skipped_dl:
                    self._log_rh(f"⏭️ Dola 单窗并发已自动跳过冷却中/未登录分身 {len(skipped_dl)} 个，剩余 {len(kept_dl)} 个")
                dl_profiles = kept_dl
                if not dl_profiles:
                    QMessageBox.information(self, "暂无可用 Dola 账号", "所选 Dola 分身当前均未登录或处于 7 天冷却期内。")
                    return
            phases.append({"platform": STORY_PLATFORM_DOLA, "profiles": dl_profiles})
        if need_pixverse:
            px_profiles = bm_tab.get_profiles_for_wave(
                group_name=cfg.get("pixverse_group_name", "__ALL__"),
                only_checked=bool(cfg.get("pixverse_only_checked")),
            )
            if not px_profiles:
                QMessageBox.information(self, "暂无可用 PixVerse 分身", "PixVerse 执行分组为空，请先在「🌐 浏览器管理」为对应分身分配标签。")
                return
            if bm_model and callable(getattr(bm_model, "filter_and_order_pixverse_profiles_for_wave", None)):
                kept_px, skipped_px = bm_model.filter_and_order_pixverse_profiles_for_wave(px_profiles)
                if skipped_px:
                    self._log_rh(f"⏭️ PixVerse 单窗并发已自动跳过今日已用/未登录分身 {len(skipped_px)} 个，剩余 {len(kept_px)} 个")
                px_profiles = kept_px
                if not px_profiles:
                    QMessageBox.information(self, "今日 PixVerse 可用账号已耗尽", "所选 PixVerse 分身今日均已使用或未登录。")
                    return
            phases.append({"platform": STORY_PLATFORM_PIXVERSE, "profiles": px_profiles})
        if need_rh:
            rh_profiles = bm_tab.get_profiles_for_wave(group_name=cfg["rh_group_name"], only_checked=cfg["rh_only_checked"])
            if not rh_profiles:
                QMessageBox.information(self, "暂无可用 RH 分身", "RunningHub 执行分组为空，请先在「🌐 浏览器管理」为对应分身分配标签。")
                return
            if bm_model and callable(getattr(bm_model, "filter_and_order_rh_profiles_for_wave", None)):
                kept_rh, skipped_rh_list = bm_model.filter_and_order_rh_profiles_for_wave(rh_profiles)
                skipped_rh = len(skipped_rh_list)
                if skipped_rh > 0:
                    nl_cnt = sum(
                        1 for sp in skipped_rh_list
                        if callable(getattr(bm_model, "is_rh_not_logged_in", None)) and bm_model.is_rh_not_logged_in(sp)
                    )
                    used_cnt = skipped_rh - nl_cnt
                    parts = []
                    if used_cnt > 0:
                        parts.append(f"今日已用 {used_cnt} 个")
                    if nl_cnt > 0:
                        parts.append(f"未登录 {nl_cnt} 个")
                    detail_s = " · ".join(parts) or f"不可用 {skipped_rh} 个"
                    self._log_rh(
                        f"⏭️ RunningHub 分批启停已自动跳过 {skipped_rh} 个分身（{detail_s}），剩余 {len(kept_rh)} 个（已检可用优先）"
                    )
                rh_profiles = kept_rh
                if not rh_profiles:
                    QMessageBox.information(
                        self, "暂无可用 RunningHub 分身",
                        "所选 RunningHub 分身今日均已用完额度或标注为「H3 未登录」（请先在对应浏览器登录 RunningHub，或在「🌐 浏览器管理」右键重置 H3 状态）。",
                    )
                    return
            elif bm_model and callable(getattr(bm_model, "is_rh_used_today", None)):
                kept_rh = [p for p in rh_profiles if not bm_model.is_rh_used_today(p)]
                skipped_rh = len(rh_profiles) - len(kept_rh)
                if skipped_rh > 0:
                    self._log_rh(f"⏭️ RunningHub 分批启停已自动跳过今日已使用过 H3 额度的分身 {skipped_rh} 个，剩余 {len(kept_rh)} 个")
                rh_profiles = kept_rh
                if not rh_profiles:
                    QMessageBox.information(
                        self, "今日 RunningHub 可用分身已用完",
                        "所选 RunningHub 分身今日均已执行过 H3 任务或额度已用完（次日将自动刷新，也可在「🌐 浏览器管理」右键重置今日记录）。",
                    )
                    return
            phases.append({"platform": STORY_PLATFORM_RUNNINGHUB, "profiles": rh_profiles})
        if need_flow:
            fl_profiles = bm_tab.get_profiles_for_wave(group_name=cfg["flow_group_name"], only_checked=cfg["flow_only_checked"])
            if not fl_profiles:
                QMessageBox.information(self, "暂无可用 Flow 分身", "Flow 执行分组为空，请先在「🌐 浏览器管理」为对应分身分配标签。")
                return
            if bm_model and callable(getattr(bm_model, "filter_and_order_flow_profiles_for_wave", None)):
                min_pts = self._get_story_flow_wave_min_points(valid_scope)
                free_tier_cap = flow_max_pts_cfg if flow_max_pts_cfg > 0 else 50
                try:
                    kept_fl, skipped_fl = bm_model.filter_and_order_flow_profiles_for_wave(
                        fl_profiles, min_points=min_pts, free_tier_points=free_tier_cap
                    )
                except TypeError:
                    kept_fl, skipped_fl = bm_model.filter_and_order_flow_profiles_for_wave(fl_profiles, min_points=min_pts)
                if skipped_fl:
                    self._log_rh(
                        f"⏭️ Flow 单窗并发已自动跳过今日积分不足（<{min_pts}分）的分身 {len(skipped_fl)} 个；"
                        f"严格按「≤{free_tier_cap}分普通免费号 → 未检新号 → 高积分Pro号」排序，剩余 {len(kept_fl)} 个"
                    )
                fl_profiles = kept_fl
                if not fl_profiles:
                    QMessageBox.information(
                        self, "今日 Flow 可用积分账号已耗尽",
                        f"所选 Flow 分身今日记录的剩余积分均不足 {min_pts} 分（次日将自动刷新，也可在「🌐 浏览器管理」右键重置今日记录）。",
                    )
                    return
            phases.append({"platform": STORY_PLATFORM_FLOW, "profiles": fl_profiles})

        if need_colab and not phases:
            colab_cnt_w = self.on_rh_allocate(
                all_checked=bool(cfg.get("all_projects", True)),
                silent=True,
                platform_filter=STORY_PLATFORM_COLAB_H3,
            )
            if colab_cnt_w > 0:
                self._start_story_platform_tasks(STORY_PLATFORM_COLAB_H3, silent=True)
            else:
                QMessageBox.information(self, "提示", "没有可派发的 Colab H3 分镜任务。")
            return

        if not self._is_recognizing():
            self.on_toggle_recognition()
            if not self._is_recognizing():
                return

        if need_colab:
            colab_cnt_w = self.on_rh_allocate(
                all_checked=bool(cfg.get("all_projects", True)),
                silent=True,
                platform_filter=STORY_PLATFORM_COLAB_H3,
                merge_platform=True,
            )
            if colab_cnt_w > 0:
                self._start_story_platform_tasks(STORY_PLATFORM_COLAB_H3, silent=True)

        if need_muse and not self._ensure_muse_wave_scheduler():
            return
        if need_dola and not self._ensure_dola_wave_scheduler():
            return
        if need_pixverse and not self._ensure_pixverse_wave_scheduler():
            return
        if need_rh and not self._ensure_rh_wave_scheduler():
            return
        if need_flow and not self._ensure_flow_wave_scheduler():
            return
        self._reset_story_task_fail_tracking()
        self._clear_story_wave_replacements()
        self._rh_wave_cfg = cfg
        self._rh_wave_ready_cids = set()
        self._flow_wave_ready_cids = set()
        self._dola_wave_ready_cids = set()
        self._pixverse_wave_ready_cids = set()
        self._muse_wave_ready_cids = set()
        self._story_wave_phases = []
        self._story_wave_total_phases = len(phases)
        self._story_wave_current_phase = phases[0]["platform"] if len(phases) == 1 else ""
        self._story_wave_active_platforms = set()
        self._story_wave_running_plat_tasks = {
            STORY_PLATFORM_MUSE: False,
            STORY_PLATFORM_DOLA: False,
            STORY_PLATFORM_PIXVERSE: False,
            STORY_PLATFORM_RUNNINGHUB: False,
            STORY_PLATFORM_FLOW: False,
        }
        self._story_wave_status_by_plat = {}
        self.rh_wave_active = True
        if hasattr(self, "btn_rh_wave"):
            self.btn_rh_wave.setEnabled(False)
        self._sync_rh_run_stop_buttons()
        self._start_parallel_story_wave_phases(phases)

    def _start_single_story_wave_platform(
        self,
        plat: str,
        profiles: list[dict],
        sched,
        *,
        header_tag: str = "",
        rolling_pool: bool | None = None,
    ) -> bool:
        norm_plat = normalize_story_platform(plat)
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        raw_stagger = bm_tab.model.defaults.get("launch_stagger_sec", 1.8) if bm_tab else 1.8
        stagger = float(1.8 if raw_stagger is None else raw_stagger)
        cfg = self._rh_wave_cfg or {}
        if norm_plat == STORY_PLATFORM_MUSE:
            self._muse_wave_ready_cids = set()
            phase_wave_size = max(1, min(20, int(cfg.get("muse_wave_size", cfg.get("wave_size", 3)) or 3)))
        elif norm_plat == STORY_PLATFORM_DOLA:
            self._dola_wave_ready_cids = set()
            phase_wave_size = max(1, min(20, int(cfg.get("dola_wave_size", cfg.get("wave_size", 4)) or 4)))
        elif norm_plat == STORY_PLATFORM_PIXVERSE:
            self._pixverse_wave_ready_cids = set()
            phase_wave_size = max(1, min(30, int(cfg.get("pixverse_wave_size", cfg.get("wave_size", 6)) or 6)))
        elif norm_plat == STORY_PLATFORM_FLOW:
            self._flow_wave_ready_cids = set()
            phase_wave_size = max(1, min(20, int(cfg.get("flow_wave_size", cfg.get("wave_size", 3)) or 3)))
        else:
            self._rh_wave_ready_cids = set()
            phase_wave_size = max(1, min(50, int(cfg.get("rh_wave_size", cfg.get("wave_size", 10)) or 10)))
        self._clear_story_wave_replacements(platform=norm_plat)
        self._clear_story_rolling_state(platform=norm_plat)
        self._story_wave_active_platforms.add(norm_plat)
        self._story_wave_running_plat_tasks[norm_plat] = False

        use_rolling = (
            bool(rolling_pool)
            if rolling_pool is not None
            else callable(getattr(sched, "complete_single_client", None))
        )
        self._story_rolling_mode[norm_plat] = bool(use_rolling)
        if use_rolling:
            self._bind_rh_wave_replacement_signals(sched, norm_plat)
            # 清理本平台上一轮的旧任务列表，保留另一并发平台的在跑任务
            self.rh_tasks = [
                t for t in self.rh_tasks
                if normalize_story_platform(t.get("platform")) != norm_plat
            ]
            self.rh_plan = {
                k: v for k, v in (self.rh_plan or {}).items()
                if normalize_story_platform((v or {}).get("platform")) != norm_plat
            }

        plat_name = {
            STORY_PLATFORM_MUSE: "🎨 Muse 智能体(10~30s直存)",
            STORY_PLATFORM_DOLA: "🌱 Dola Seedance 2.0",
            STORY_PLATFORM_PIXVERSE: "🎞️ PixVerse V6 参考模式(4s)",
            STORY_PLATFORM_FLOW: "🌊 Google Flow 口播(首尾帧)",
            STORY_PLATFORM_RUNNINGHUB: "⚡ RunningHub H3 正片",
        }.get(norm_plat, norm_plat)
        prefix = f"{header_tag} " if header_tag else ""
        if use_rolling:
            self._log_rh(
                f"🚩 {prefix}启动 {plat_name} 单窗动态并发"
                f"（共 {len(profiles)} 个账号，最大同时在线 {phase_wave_size} 个；单窗完单即关即补，任意失败先关窗重开该浏览器重试 1 次，仍失败跳过）"
            )
        else:
            self._log_rh(
                f"🚩 {prefix}启动 {plat_name} 分批启停"
                f"（共 {len(profiles)} 个账号，每批并行 {phase_wave_size} 个；任意失败先关窗重开该浏览器重试 1 次，仍失败跳过）"
            )
        owner_lbl = {
            STORY_PLATFORM_MUSE: "🎬 故事视频(Muse)",
            STORY_PLATFORM_DOLA: "🎬 故事视频(Dola)",
            STORY_PLATFORM_PIXVERSE: "🎬 故事视频(PixVerse)",
            STORY_PLATFORM_FLOW: "🎬 故事视频(Flow)",
            STORY_PLATFORM_RUNNINGHUB: "🎬 故事视频(RH)",
        }.get(norm_plat, f"🎬 故事视频({norm_plat})")
        min_pts = 0
        if norm_plat == STORY_PLATFORM_FLOW:
            all_checked = bool(cfg.get("all_projects", True))
            fl_targets = self._checked_projects() if all_checked else ([self.current_project] if self.current_project else [])
            fl_scope = (
                build_runninghub_tasks_payload(
                    fl_targets, only_incomplete=True, defaults=self._current_rh_defaults(), platform_filter=STORY_PLATFORM_FLOW
                ).get("tasks") or []
                if fl_targets else []
            )
            min_pts = self._get_story_flow_wave_min_points(fl_scope)
        prof_filter = self._build_story_wave_profile_filter(norm_plat, min_points=min_pts)
        start_kwargs = dict(
            wave_size=phase_wave_size,
            platform=norm_plat,
            stagger_sec=stagger,
            connect_timeout_sec=cfg.get("connect_timeout_sec", 60),
            auto_close_wave=cfg.get("auto_close_wave", True),
            max_browsers_fn=(
                (lambda pl=norm_plat: self._count_unassigned_pending_segments_for_platform(pl))
                if use_rolling
                else (lambda pl=norm_plat: self._count_pending_segments_for_platform(pl))
            ),
            profile_filter_fn=prof_filter,
            owner_label=owner_lbl,
        )
        if use_rolling:
            start_kwargs["rolling_pool"] = True
        started = sched.start(profiles, **start_kwargs)
        if started is False:
            self._story_rolling_mode[norm_plat] = False
            self._story_wave_active_platforms.discard(norm_plat)
            return False
        return True

    def _start_parallel_story_wave_phases(self, phases: list[dict]):
        """并发同时启动 H3 正片 与 Flow 口播波次调度器（互不等待，共用分身由占用锁自动错开）。"""
        if not self.rh_wave_active or not phases:
            self._on_platform_wave_all_finished("", True, "🎉 双平台分批启停全部完成")
            return
        if len(phases) >= 2:
            self._log_rh("🚀 双平台并发调度已启动：⚡ RunningHub H3 正片 与 🌊 Google Flow 口播 同时运行、互不等待！")
        started_any = False
        for idx, phase in enumerate(phases, start=1):
            plat = normalize_story_platform(phase["platform"])
            if plat == STORY_PLATFORM_MUSE:
                sched = self._ensure_muse_wave_scheduler()
                tag_nm = "Muse"
            elif plat == STORY_PLATFORM_DOLA:
                sched = self._ensure_dola_wave_scheduler()
                tag_nm = "Dola"
            elif plat == STORY_PLATFORM_PIXVERSE:
                sched = self._ensure_pixverse_wave_scheduler()
                tag_nm = "PixVerse"
            elif plat == STORY_PLATFORM_FLOW:
                sched = self._ensure_flow_wave_scheduler()
                tag_nm = "Flow"
            else:
                sched = self._ensure_rh_wave_scheduler()
                tag_nm = "H3"
            if not sched:
                continue
            hdr = f"[并发通道 · {tag_nm}]" if len(phases) >= 2 else f"[阶段 {idx}/{len(phases)}]"
            if self._start_single_story_wave_platform(plat, phase["profiles"], sched, header_tag=hdr):
                started_any = True
        if not started_any:
            self._on_platform_wave_all_finished("", True, "ℹ️ 当前无待执行分镜，双平台波次已结束")
        elif hasattr(self, "chk_rh_auto_cruise") and self.chk_rh_auto_cruise.isChecked() and not self._rh_cruise_active:
            self.start_rh_cruise(loop=True, wait_first=True)

    def _start_next_story_wave_phase(self):
        """兼容单调度器顺序/单阶段测试入口。"""
        if not self.rh_wave_active or not self._story_wave_phases:
            self._on_rh_wave_all_finished(True, "🎉 双平台分批启停全部完成")
            return
        phase = self._story_wave_phases.pop(0)
        plat = normalize_story_platform(phase["platform"])
        self._story_wave_current_phase = plat
        sched = self._ensure_rh_wave_scheduler()
        if not sched:
            self.stop_rh_wave()
            return
        phase_no = self._story_wave_total_phases - len(self._story_wave_phases)
        self._start_single_story_wave_platform(
            plat,
            phase["profiles"],
            sched,
            header_tag=f"[阶段 {phase_no}/{max(1, self._story_wave_total_phases)}]",
            rolling_pool=False,
        )

    def _on_platform_wave_ready(self, platform: str, wave_idx: int, total_waves: int, matched_cids: list, _wave_profiles: list):
        if not self.rh_wave_active:
            return
        cur_plat = normalize_story_platform(platform or self._story_wave_current_phase or STORY_PLATFORM_RUNNINGHUB)
        self._clear_story_wave_replacements(platform=cur_plat)
        cids_set = set(matched_cids or [])
        if cur_plat == STORY_PLATFORM_MUSE:
            self._muse_wave_ready_cids = set(cids_set)
            if self.plugin_server:
                try:
                    self.plugin_server.query_all_clients_points(platform="muse")
                except TypeError:
                    pass
            self._log_rh(f"🎨 [Muse 第 {wave_idx}/{total_waves} 批] 已连接 {len(cids_set)} 个 Muse 浏览器，开始分配并连续生成...")
            self._rh_wave_allocate_and_run(wave_idx, total_waves, platform=STORY_PLATFORM_MUSE)
            return
        if cur_plat == STORY_PLATFORM_DOLA:
            self._dola_wave_ready_cids = set(cids_set)
            if self.plugin_server:
                try:
                    self.plugin_server.query_all_clients_points(platform="dola")
                except TypeError:
                    pass
            self._log_rh(f"🌱 [Dola 第 {wave_idx}/{total_waves} 批] 已连接 {len(cids_set)} 个 Dola 浏览器，开始分配并派发...")
            self._rh_wave_allocate_and_run(wave_idx, total_waves, platform=STORY_PLATFORM_DOLA)
            return
        if cur_plat == STORY_PLATFORM_PIXVERSE:
            self._pixverse_wave_ready_cids = set(cids_set)
            if self.plugin_server:
                try:
                    self.plugin_server.query_all_clients_points(platform="pixverse")
                except TypeError:
                    pass
            self._log_rh(f"🎞️ [PixVerse 第 {wave_idx}/{total_waves} 批] 已连接 {len(cids_set)} 个 PixVerse 浏览器，开始分配并派发...")
            self._rh_wave_allocate_and_run(wave_idx, total_waves, platform=STORY_PLATFORM_PIXVERSE)
            return
        if cur_plat == STORY_PLATFORM_FLOW:
            self._flow_wave_ready_cids = set(cids_set)
            if STORY_PLATFORM_RUNNINGHUB not in self._story_wave_active_platforms:
                self._rh_wave_ready_cids = set(cids_set)
            if self.plugin_server:
                try:
                    self.plugin_server.query_all_clients_points(platform="flow")
                except TypeError:
                    self.plugin_server.query_all_clients_points()
            self._log_rh(
                f"🌊 [Flow 第 {wave_idx}/{total_waves} 批] 已连接 {len(self._flow_wave_ready_cids)} 个 Flow 浏览器，"
                "正在自动识别积分（慢加载页面每 4 秒自动重试，最长等 35 秒，全部刷新后立即分配）..."
            )
            now_mono = time.monotonic()
            self._story_flow_points_wave_ctx = (wave_idx, total_waves)
            self._story_flow_points_wait_deadline = now_mono + 35.0
            self._story_flow_points_last_retry_at = now_mono
            self._story_flow_points_last_log_at = now_mono
            self._story_flow_points_wait_timer.start()
            return

        self._rh_wave_ready_cids = set(cids_set)
        if self.plugin_server:
            rh_params = {"model": self._active_rh_model(), "auto_prepare": True}
            try:
                self.plugin_server.query_all_clients_points(platform="runninghub", params=rh_params)
            except TypeError:
                try:
                    self.plugin_server.query_all_clients_points(platform="runninghub")
                except TypeError:
                    self.plugin_server.query_all_clients_points()
        self._log_rh(f"🔄 [RH 第 {wave_idx}/{total_waves} 批] 正在切至视频+MiniMax H3 刷新 RunningHub 浏览器额度，2.5 秒后自动分配并生成...")
        self._story_rh_wave_wait_ctx = (wave_idx, total_waves)
        self._story_rh_wave_wait_timer.start(2500)

    def _on_rh_wave_wait_timeout(self):
        ctx = self._story_rh_wave_wait_ctx
        self._story_rh_wave_wait_ctx = None
        if not ctx or not self.rh_wave_active:
            return
        rh_active = (
            STORY_PLATFORM_RUNNINGHUB in self._story_wave_active_platforms
            or self._story_wave_current_phase == STORY_PLATFORM_RUNNINGHUB
        )
        if not rh_active:
            return
        w_idx, t_w = ctx
        self._rh_wave_allocate_and_run(w_idx, t_w, platform=STORY_PLATFORM_RUNNINGHUB)

    def _rh_wave_on_ready(self, wave_idx: int, total_waves: int, matched_cids: list, _wave_profiles: list):
        cur_plat = self._story_wave_current_phase or STORY_PLATFORM_RUNNINGHUB
        self._on_platform_wave_ready(cur_plat, wave_idx, total_waves, matched_cids, _wave_profiles)

    def _poll_flow_wave_points_ready(self):
        flow_active = (
            STORY_PLATFORM_FLOW in self._story_wave_active_platforms
            or self._story_wave_current_phase == STORY_PLATFORM_FLOW
        )
        if not self.rh_wave_active or not flow_active:
            self._story_flow_points_wait_timer.stop()
            return
        now_mono = time.monotonic()
        ready_cids = set(self._get_wave_ready_cids_for_platform(STORY_PLATFORM_FLOW) or set())
        flow_by_cid = {c.get("client_id"): c for c in self._flow_clients() if c.get("client_id")}
        online_targets = [cid for cid in ready_cids if cid in flow_by_cid]
        unknown_cids = [cid for cid in online_targets if not (flow_by_cid.get(cid) or {}).get("points_known")]
        all_known = bool(ready_cids) and (not online_targets or len(unknown_cids) == 0)
        timed_out = now_mono >= self._story_flow_points_wait_deadline
        if all_known or timed_out:
            self._story_flow_points_wait_timer.stop()
            w_idx, t_w = self._story_flow_points_wave_ctx or (1, 1)
            if timed_out and unknown_cids:
                self._log_rh(
                    f"⚠️ [Flow 第 {w_idx}/{t_w} 批] 等待 35 秒后仍有 {len(unknown_cids)}/{len(online_targets)} 个慢加载浏览器未返回积分，"
                    "先使用已刷新积分的浏览器分配并开跑"
                )
            elif online_targets:
                self._log_rh(f"✅ [Flow 第 {w_idx}/{t_w} 批] 全部 {len(online_targets)} 个浏览器积分已就绪，开始分配任务")
            self._rh_wave_allocate_and_run(w_idx, t_w, platform=STORY_PLATFORM_FLOW)
            return

        if unknown_cids and (now_mono - self._story_flow_points_last_retry_at >= 4.0):
            self._story_flow_points_last_retry_at = now_mono
            if self.plugin_server:
                sent_any = False
                if callable(getattr(self.plugin_server, "send_rpc_action", None)):
                    for cid in unknown_cids:
                        try:
                            self.plugin_server.send_rpc_action(cid, "get_points", {})
                            sent_any = True
                        except Exception:
                            pass
                if not sent_any:
                    try:
                        self.plugin_server.query_all_clients_points(platform="flow")
                    except TypeError:
                        self.plugin_server.query_all_clients_points()
            if now_mono - self._story_flow_points_last_log_at >= 6.0:
                self._story_flow_points_last_log_at = now_mono
                w_idx, t_w = self._story_flow_points_wave_ctx or (1, 1)
                done_cnt = len(online_targets) - len(unknown_cids)
                self._log_rh(
                    f"⏳ [Flow 第 {w_idx}/{t_w} 批] 等待慢加载页面刷新积分（已就绪 {done_cnt}/{len(online_targets)}，正在重试 {len(unknown_cids)} 个）..."
                )

    def _rh_wave_allocate_and_run(self, wave_idx: int, total_waves: int, platform: str | None = None):
        if not self.rh_wave_active:
            return
        all_checked = bool((self._rh_wave_cfg or {}).get("all_projects", True))
        cur_plat = normalize_story_platform(platform or self._story_wave_current_phase or STORY_PLATFORM_RUNNINGHUB)
        if cur_plat == STORY_PLATFORM_RUNNINGHUB:
            self._story_rh_wave_wait_timer.stop()
            self._story_rh_wave_wait_ctx = None
        ready_cids = set(self._get_wave_ready_cids_for_platform(cur_plat) or set())
        cnt = self.on_rh_allocate(
            all_checked=all_checked,
            silent=True,
            restrict_cids=ready_cids or None,
            platform_filter=cur_plat,
            merge_platform=True,
        )
        if cnt > 0:
            self._start_story_platform_tasks(cur_plat, silent=True)
            if self.rh_running:
                self._replace_unusable_wave_slots(cur_plat, wave_idx, total_waves)
        else:
            plat_lbl = {
                STORY_PLATFORM_MUSE: "🎨 Muse",
                STORY_PLATFORM_DOLA: "🌱 Dola",
                STORY_PLATFORM_PIXVERSE: "🎞️ PixVerse",
                STORY_PLATFORM_FLOW: "🌊 Flow",
                STORY_PLATFORM_RUNNINGHUB: "⚡ RH",
            }.get(cur_plat, cur_plat)
            self._log_rh(f"ℹ️ [{plat_lbl} 第 {wave_idx}/{total_waves} 批] 本批无可用额度/积分或本平台分镜已分配完，准备关闭本批并进入下一步")
            has_more = self._has_pending_segments_for_platform(cur_plat)
            sched = self._get_wave_scheduler_for_platform(cur_plat)
            if sched:
                if cur_plat == STORY_PLATFORM_FLOW:
                    self._refresh_story_flow_wave_points_then_close(stop_after_close=not has_more)
                else:
                    sched.notify_wave_tasks_done(stop_after_close=not has_more)

    def _on_platform_wave_all_finished(self, platform: str, _ok: bool, _summary: str):
        norm_plat = normalize_story_platform(platform) if platform else ""
        if norm_plat == STORY_PLATFORM_MUSE or not norm_plat:
            self._muse_wave_ready_cids = set()
        if norm_plat == STORY_PLATFORM_DOLA or not norm_plat:
            self._dola_wave_ready_cids = set()
        if norm_plat == STORY_PLATFORM_PIXVERSE or not norm_plat:
            self._pixverse_wave_ready_cids = set()
        if norm_plat == STORY_PLATFORM_FLOW or not norm_plat:
            self._story_flow_points_wait_timer.stop()
            self._story_post_wave_points_timer.stop()
            self._story_post_wave_points_state = None
            self._flow_wave_ready_cids = set()
        if norm_plat == STORY_PLATFORM_RUNNINGHUB or not norm_plat:
            self._story_rh_wave_wait_timer.stop()
            self._story_rh_wave_wait_ctx = None
            self._rh_wave_ready_cids = set()
        # 单窗滚动模式：若号池耗尽时仍有留在重试队列中的任务，收口标记为失败避免卡在「换号重试...」
        cleanup_plats = [norm_plat] if norm_plat else [
            STORY_PLATFORM_MUSE, STORY_PLATFORM_DOLA, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_RUNNINGHUB, STORY_PLATFORM_FLOW
        ]
        for cp in cleanup_plats:
            leftover = list(self._story_rolling_retry_tasks.get(cp) or [])
            for t in leftover:
                t.pop("_rolling_retry_waiting", None)
                t.pop("_failover_pending", None)
                if t.get("status") not in ("完成",) + STORY_SKIPPED_STATUSES:
                    t["status"] = "失败"
                    t["browser_label"] = "⛔ 无可用账号"
                    t["result_msg"] = "号池已耗尽，无法继续换号重试"
            self._clear_story_rolling_state(platform=cp)
        if norm_plat:
            self._clear_story_wave_replacements(platform=norm_plat)
            self._clear_story_reopen_retries(platform=norm_plat)
            self._story_wave_active_platforms.discard(norm_plat)
            self._story_wave_running_plat_tasks[norm_plat] = False
            self._update_dual_wave_status(norm_plat, "✅ 已完成")
        else:
            self._clear_story_wave_replacements()
            self._clear_story_reopen_retries()
            self._clear_story_rolling_state()
            self._story_wave_active_platforms.clear()
            self._story_wave_running_plat_tasks = {
                STORY_PLATFORM_MUSE: False,
                STORY_PLATFORM_DOLA: False,
                STORY_PLATFORM_PIXVERSE: False,
                STORY_PLATFORM_RUNNINGHUB: False,
                STORY_PLATFORM_FLOW: False,
            }

        # 兼容顺序测试路径：仅当显式留有 _story_wave_phases 时切下一阶段
        if self.rh_wave_active and self._story_wave_phases and not self._story_wave_active_platforms:
            self._log_rh("⏭️ 当前平台阶段执行完毕，即将切换至下一平台分组继续调度...")
            QTimer.singleShot(800, self._start_next_story_wave_phase)
            return

        # 若另一平台仍在并发运行中，不提前结束总波次状态
        if self.rh_wave_active and self._story_wave_active_platforms:
            plat_lbl = {
                STORY_PLATFORM_MUSE: "🎨 Muse 智能体",
                STORY_PLATFORM_DOLA: "🌱 Dola Seedance 2.0",
                STORY_PLATFORM_PIXVERSE: "🎞️ PixVerse V6",
                STORY_PLATFORM_FLOW: "🌊 Flow 口播",
                STORY_PLATFORM_RUNNINGHUB: "⚡ RunningHub H3 正片",
            }.get(norm_plat, norm_plat)
            self._log_rh(f"✅ [{plat_lbl}] 全部单窗任务已结束，另一平台仍在并发运行中...")
            return

        self.rh_wave_active = False
        self._rh_wave_ready_cids = set()
        self._flow_wave_ready_cids = set()
        self._dola_wave_ready_cids = set()
        self._pixverse_wave_ready_cids = set()
        self._muse_wave_ready_cids = set()
        self._story_wave_phases = []
        self._story_wave_current_phase = ""
        self._story_wave_active_platforms.clear()
        self._story_wave_running_plat_tasks = {
            STORY_PLATFORM_MUSE: False,
            STORY_PLATFORM_DOLA: False,
            STORY_PLATFORM_PIXVERSE: False,
            STORY_PLATFORM_RUNNINGHUB: False,
            STORY_PLATFORM_FLOW: False,
        }
        if hasattr(self, "lbl_rh_wave_status"):
            self.lbl_rh_wave_status.setText("🎉 多引擎单窗并发全部完成")
        if hasattr(self, "btn_rh_wave"):
            self.btn_rh_wave.setEnabled(True)
        self._sync_rh_run_stop_buttons()
        if self.rh_running:
            self._check_rh_all_done()

    def _on_rh_wave_all_finished(self, ok: bool, summary: str):
        self._on_platform_wave_all_finished(self._story_wave_current_phase or "", ok, summary)

    def stop_rh_wave(self):
        self._rh_draining_stop = False
        self._story_flow_points_wait_timer.stop()
        self._story_rh_wave_wait_timer.stop()
        self._story_rh_wave_wait_ctx = None
        self._story_post_wave_points_timer.stop()
        self._story_post_wave_points_state = None
        self._clear_story_wave_replacements()
        self._clear_story_reopen_retries()
        self._clear_story_rolling_state()
        self._muse_focus_baton_cid = ""
        self._muse_focus_baton_until = 0.0
        self._muse_probe_last_activate_at.clear()
        self.rh_wave_active = False
        self._rh_wave_ready_cids = set()
        self._flow_wave_ready_cids = set()
        self._dola_wave_ready_cids = set()
        self._pixverse_wave_ready_cids = set()
        self._muse_wave_ready_cids = set()
        self._story_wave_phases = []
        self._story_wave_current_phase = ""
        self._story_wave_active_platforms.clear()
        self._story_wave_running_plat_tasks = {
            STORY_PLATFORM_MUSE: False,
            STORY_PLATFORM_DOLA: False,
            STORY_PLATFORM_PIXVERSE: False,
            STORY_PLATFORM_RUNNINGHUB: False,
            STORY_PLATFORM_FLOW: False,
        }
        self._story_wave_status_by_plat.clear()
        if self._muse_wave_scheduler:
            self._muse_wave_scheduler.stop()
        if self._dola_wave_scheduler:
            self._dola_wave_scheduler.stop()
        if self._pixverse_wave_scheduler:
            self._pixverse_wave_scheduler.stop()
        if self._rh_wave_scheduler:
            self._rh_wave_scheduler.stop()
        if self._flow_wave_scheduler:
            self._flow_wave_scheduler.stop()
        if hasattr(self, "btn_rh_wave"):
            self.btn_rh_wave.setEnabled(True)
        self._sync_rh_run_stop_buttons()

    def cleanup(self):
        self.stop_rh_wave()
        self._clear_story_reopen_retries()
        try:
            from services.browser_launcher import get_browser_lease_manager
            get_browser_lease_manager().release_owner(self._manual_lease_owner_id)
        except Exception:
            pass
        if hasattr(self, "_fs_debounce_timer") and self._fs_debounce_timer:
            self._fs_debounce_timer.stop()
        if hasattr(self, "_fs_watcher") and self._fs_watcher:
            try:
                all_watched = list(self._fs_watcher.directories()) + list(self._fs_watcher.files())
                if all_watched:
                    self._fs_watcher.removePaths(all_watched)
            except Exception:
                pass
        if hasattr(self, "review_widget") and self.review_widget:
            self.review_widget.cleanup()
        self._rh_cruise_timer.stop()
        if hasattr(self, "_muse_sheet_poll_timer") and self._muse_sheet_poll_timer:
            self._muse_sheet_poll_timer.stop()
        if getattr(self, "_muse_sheet_dl_thread", None) is not None:
            try:
                self._muse_sheet_dl_thread.cancel()
                if self._muse_sheet_dl_thread.isRunning():
                    self._muse_sheet_dl_thread.wait(3000)
            except RuntimeError:
                pass
        if getattr(self, "_muse_sheet_fetch_thread", None) is not None:
            try:
                if self._muse_sheet_fetch_thread.isRunning():
                    self._muse_sheet_fetch_thread.wait(2000)
            except RuntimeError:
                pass
        if hasattr(self, "_rh_cruise_wait_timer") and self._rh_cruise_wait_timer:
            self._rh_cruise_wait_timer.stop()
        if hasattr(self, "_rh_submit_watchdog") and self._rh_submit_watchdog:
            self._rh_submit_watchdog.stop()
        if hasattr(self, "_rh_close_timer") and self._rh_close_timer:
            self._rh_close_timer.stop()
        if self.rh_merge_thread is not None:
            try:
                if self.rh_merge_thread.isRunning():
                    self.rh_merge_thread.wait(3000)
            except RuntimeError:
                pass
        for th in list(self.rh_active_threads):
            try:
                if th.isRunning():
                    th.wait(2000)
            except RuntimeError:
                pass

    def _current_muse_exec_mode(self) -> str:
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        mode = str(getattr(cm, "muse_exec_mode", "direct") or "direct").strip().lower() if cm else "direct"
        return mode if mode in ("direct", "fast_async", "sheet_patrol") else "direct"

    def _on_muse_exec_mode_combo_changed(self, _idx: int = 0):
        if not hasattr(self, "combo_muse_exec_mode"):
            return
        mode = str(self.combo_muse_exec_mode.currentData() or "direct").strip().lower()
        if mode not in ("direct", "fast_async", "sheet_patrol"):
            mode = "direct"
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        if cm is not None:
            cm.muse_exec_mode = mode
            try:
                cm.save()
            except Exception:
                pass
        self._apply_muse_exec_mode_ui()
        if self.current_project is not None:
            self._refresh_current_project_review_badges()

    def _apply_muse_exec_mode_ui(self):
        mode = self._current_muse_exec_mode()
        if hasattr(self, "combo_muse_exec_mode"):
            self.combo_muse_exec_mode.blockSignals(True)
            idx = self.combo_muse_exec_mode.findData(mode)
            if idx >= 0:
                self.combo_muse_exec_mode.setCurrentIndex(idx)
            self.combo_muse_exec_mode.blockSignals(False)
        if hasattr(self, "frame_muse_fast_bar"):
            self.frame_muse_fast_bar.setVisible(mode == "fast_async")
        if hasattr(self, "frame_muse_sheet_bar"):
            self.frame_muse_sheet_bar.setVisible(mode == "sheet_patrol")
        if hasattr(self, "lbl_muse_mode_hint"):
            cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
            cloud_p = str(getattr(cm, "muse_cloud_provider", "cloudflare_r2") or "cloudflare_r2").lower() if cm else "cloudflare_r2"
            cloud_lbl = "☁️ R2(24h自动清)" if cloud_p == "cloudflare_r2" else "📁 Google Drive"
            hints = {
                "direct": "原模式：打开 Muse → 等待出片 → 灯箱提取直存 videos/",
                "fast_async": f"极速快派：单号单发 · 0 传图写 10 列骨架表 · 云端通道={cloud_lbl}",
                "sheet_patrol": "旧模式：21 列协作表 · 组长/副组长巡航领单（手动开窗点允许）",
            }
            self.lbl_muse_mode_hint.setText(hints.get(mode, ""))
        self._update_muse_fast_status_label()

    def _on_muse_poll_timer_tick(self):
        mode = self._current_muse_exec_mode()
        if mode == "fast_async":
            self.on_muse_fast_refresh(silent=True)
        elif mode == "sheet_patrol":
            self.on_muse_sheet_refresh(silent=True)

    def _sync_muse_sheet_poll_timer(self):
        if not hasattr(self, "_muse_sheet_poll_timer") or self._muse_sheet_poll_timer is None:
            return
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        sheet_url = str(getattr(cm, "muse_sheet_url", "") or "").strip() if cm else ""
        auto_poll = bool(getattr(cm, "muse_sheet_auto_poll", False)) if cm else False
        minutes = max(1, min(120, int(getattr(cm, "muse_sheet_poll_minutes", 5) or 5))) if cm else 5
        if auto_poll and sheet_url and self._current_muse_exec_mode() in ("fast_async", "sheet_patrol"):
            self._muse_sheet_poll_timer.setInterval(minutes * 60 * 1000)
            if not self._muse_sheet_poll_timer.isActive():
                self._muse_sheet_poll_timer.start()
        else:
            self._muse_sheet_poll_timer.stop()
        self._update_muse_sheet_status_label()
        self._update_muse_fast_status_label()

    def _get_active_muse_status_map(self, proj: dict | None) -> dict:
        if self._current_muse_exec_mode() == "fast_async":
            return self._get_muse_fast_status_map(proj)
        return self._get_muse_sheet_status_map(proj) if self._muse_sheet_rows else {}

    def _get_muse_fast_status_map(self, proj: dict | None) -> dict:
        if not isinstance(proj, dict) or not proj.get("segments"):
            return {}
        from services.muse_async_dispatch_service import (
            compute_project_muse_fast_status,
            load_async_dispatch_ledger,
        )
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        timeout_min = int(getattr(cm, "muse_fast_timeout_min", 30) or 30) if cm else 30
        ledger = load_async_dispatch_ledger(self.get_story_root_dir() or proj.get("dir"))
        return compute_project_muse_fast_status(
            proj,
            self._muse_fast_sheet_rows,
            ledger,
            timeout_minutes=timeout_min,
        )

    def _open_remember_muse_identity_dialog(self):
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        if bm_tab is None and self.mw and hasattr(self.mw, "_get_loaded_tab"):
            try:
                bm_tab = self.mw._get_loaded_tab("browser_manager")
            except Exception:
                bm_tab = None
        if bm_tab is None or not hasattr(bm_tab, "on_remember_muse_identity_clicked"):
            QMessageBox.information(self, "提示", "请先打开「🌐 浏览器管理」分页，再点击顶部「🪪 记Muse身份」。")
            return
        bm_tab.on_remember_muse_identity_clicked()
        self._update_muse_fast_status_label()

    def _open_muse_browser_by_name(self, muse_name: str, *, thread_url: str = ""):
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        if bm_tab is None and self.mw and hasattr(self.mw, "_get_loaded_tab"):
            try:
                bm_tab = self.mw._get_loaded_tab("browser_manager")
            except Exception:
                bm_tab = None
        if bm_tab is None or not hasattr(bm_tab, "launch_muse_by_name"):
            QMessageBox.warning(self, "未找到浏览器管理", "当前未初始化「🌐 浏览器管理」，无法按 Muse 名称打开浏览器。")
            return
        ok, msg = bm_tab.launch_muse_by_name(muse_name, target_url=thread_url)
        if not ok:
            QMessageBox.warning(self, "无法打开 Muse 浏览器", msg)
        else:
            self._log_rh(f"🌐 已按 Muse 唯一名称「{muse_name}」打开对应浏览器" + (f"（直达对话页）" if thread_url else ""))

    def _build_muse_fast_dispatch_menu(self, parent_widget) -> QMenu:
        menu = QMenu(parent_widget)
        menu.addAction("🚀 派发全部待生成（单号单发 · 自动写骨架表）").triggered.connect(
            lambda: self.on_muse_fast_dispatch_start(retry_only=False, all_projects=True)
        )
        menu.addAction("🔁 仅换号重派异常单（繁忙 / 无额度 / 超时）").triggered.connect(
            lambda: self.on_muse_fast_dispatch_start(retry_only=True, all_projects=True)
        )
        menu.addAction("📌 仅派发当前项目待生成").triggered.connect(
            lambda: self.on_muse_fast_dispatch_start(retry_only=False, all_projects=False, only_project=self.current_project)
        )
        menu.addSeparator()
        menu.addAction("🪪 打开「记 Muse 身份」绑定唯一名称...").triggered.connect(
            self._open_remember_muse_identity_dialog
        )
        menu.addAction("⚙️ 配置 R2 / Google Drive 与表格...").triggered.connect(
            self._open_unified_story_settings
        )
        return menu

    def _update_muse_fast_status_label(self):
        if not hasattr(self, "lbl_muse_fast_status"):
            return
        from services.muse_async_dispatch_service import (
            DEFAULT_MUSE_FAST_SHEET_TAB,
            load_async_dispatch_ledger,
            summarize_muse_fast_projects,
        )
        from services.muse_sheet_service import extract_spreadsheet_id
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        sheet_url = str(getattr(cm, "muse_sheet_url", "") or "").strip() if cm else ""
        tab = str(getattr(cm, "muse_fast_sheet_tab", DEFAULT_MUSE_FAST_SHEET_TAB) or DEFAULT_MUSE_FAST_SHEET_TAB).strip() if cm else DEFAULT_MUSE_FAST_SHEET_TAB
        if not extract_spreadsheet_id(sheet_url):
            self.lbl_muse_fast_status.setText("未配置表格链接（点「🚀 一键快派 ▾ -> 配置...」填入）")
            if hasattr(self, "btn_muse_fast_download"):
                self.btn_muse_fast_download.setText("⬇️ 一键下载已出片")
            return
        scope_projs = self._muse_target_projects() or list(self.projects or [])
        timeout_min = int(getattr(cm, "muse_fast_timeout_min", 30) or 30) if cm else 30
        ledger = load_async_dispatch_ledger(self.get_story_root_dir())
        counts = summarize_muse_fast_projects(scope_projs, self._muse_fast_sheet_rows, ledger, timeout_minutes=timeout_min)
        ready = counts["ready_to_download"]
        busy_cnt = len((self._muse_fast_reconcile or {}).get("busy_accounts") or set())
        retry_cnt = counts["failed_busy"] + counts["failed_quota"] + counts["timed_out"]
        ts_part = self._muse_fast_fetched_at or "未刷新"
        self.lbl_muse_fast_status.setText(
            f"表「{tab}」{ts_part}｜在跑号 {busy_cnt} · 待派 {counts['not_submitted']} · 生成中 {counts['dispatched']} · "
            f"待下载 {ready} · 异常可重派 {retry_cnt} · 受限 {counts['failed_restricted']}"
        )
        if hasattr(self, "btn_muse_fast_download"):
            self.btn_muse_fast_download.setText(f"⬇️ 一键下载已出片 ({ready})" if ready > 0 else "⬇️ 一键下载已出片")

    def _ensure_muse_fast_config(self) -> dict | None:
        from services.muse_async_dispatch_service import (
            DEFAULT_MUSE_FAST_SHEET_TAB,
            DEFAULT_MUSE_R2_WORKER_URL,
        )
        from services.muse_sheet_service import extract_spreadsheet_id
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        sheet_url = str(getattr(cm, "muse_sheet_url", "") or "").strip() if cm else ""
        sheet_id = extract_spreadsheet_id(sheet_url)
        sheet_tab = str(getattr(cm, "muse_fast_sheet_tab", DEFAULT_MUSE_FAST_SHEET_TAB) or DEFAULT_MUSE_FAST_SHEET_TAB).strip()
        provider = str(getattr(cm, "muse_cloud_provider", "cloudflare_r2") or "cloudflare_r2").strip().lower()
        provider = "google_drive" if provider == "google_drive" else "cloudflare_r2"
        worker_url = str(getattr(cm, "muse_r2_worker_url", DEFAULT_MUSE_R2_WORKER_URL) or DEFAULT_MUSE_R2_WORKER_URL).strip()
        signing_key = cm.get_effective_muse_r2_signing_key() if (cm and hasattr(cm, "get_effective_muse_r2_signing_key")) else ""
        drive_output_url = str(getattr(cm, "muse_drive_output_url", "") or "").strip() if cm else ""
        missing = []
        if not sheet_id:
            missing.append("• Google 表格链接（或 Spreadsheet ID）")
        if provider == "cloudflare_r2":
            if not worker_url.startswith(("https://", "http://")):
                missing.append("• Cloudflare R2 Worker 地址")
            if not signing_key:
                missing.append("• Cloudflare R2 签名密钥（或本地 .env 的 FLOWCUE_MUSE_R2_SIGNING_KEY）")
        else:
            if not drive_output_url:
                missing.append("• Google Drive 成品上传根目录链接")
        if missing:
            ans = QMessageBox.question(
                self,
                "尚未完成 Muse 极速快派配置",
                "请先在「⚙️ 统一设置 -> 故事视频 -> 2.2 Muse 协同与极速快派设置」补齐：\n\n"
                + "\n".join(missing)
                + "\n\n是否立即打开设置？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                self._open_unified_story_settings()
            return None
        return {
            "sheet_id": sheet_id,
            "sheet_url": f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit",
            "sheet_tab": sheet_tab,
            "cloud_provider": provider,
            "r2_worker_url": worker_url,
            "r2_signing_key": signing_key,
            "drive_output_url": drive_output_url,
            "observe_sec": int(getattr(cm, "muse_fast_observe_sec", 20) or 20) if cm else 20,
            "timeout_min": int(getattr(cm, "muse_fast_timeout_min", 30) or 30) if cm else 30,
            "send_nudge": bool(getattr(cm, "muse_fast_send_nudge", True)) if cm else True,
            "nudge_text": str(getattr(cm, "muse_fast_nudge_text", "") or "").strip() if cm else "",
        }

    def on_muse_fast_refresh(self, *, silent: bool = False):
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        from services.muse_async_dispatch_service import DEFAULT_MUSE_FAST_SHEET_TAB
        from services.muse_sheet_service import extract_spreadsheet_id
        sid = extract_spreadsheet_id(getattr(cm, "muse_sheet_url", "") if cm else "")
        tab = str(getattr(cm, "muse_fast_sheet_tab", DEFAULT_MUSE_FAST_SHEET_TAB) or DEFAULT_MUSE_FAST_SHEET_TAB).strip()
        if not sid:
            if not silent:
                self._ensure_muse_fast_config()
            return
        if self._muse_fast_fetch_thread is not None and self._muse_fast_fetch_thread.isRunning():
            return
        if hasattr(self, "btn_muse_fast_refresh"):
            self.btn_muse_fast_refresh.setEnabled(False)
            self.btn_muse_fast_refresh.setText("⏳ 刷新中...")
        proxy = str(getattr(cm, "proxy_url", "") or "").strip() if cm else ""
        from views.muse_sheet_workers import MuseFastSheetFetchThread
        th = MuseFastSheetFetchThread(sid, tab, proxy=proxy, parent=self)
        th.finished_signal.connect(lambda res, s=silent: self._on_muse_fast_fetched(res, silent=s))
        self._muse_fast_fetch_thread = th
        th.start()

    def _on_muse_fast_fetched(self, res: dict, *, silent: bool = False):
        self._muse_fast_fetch_thread = None
        if hasattr(self, "btn_muse_fast_refresh"):
            self.btn_muse_fast_refresh.setEnabled(True)
            self.btn_muse_fast_refresh.setText("🔄 刷新回执表")
        if not res.get("ok"):
            err = str(res.get("error") or "未知错误")
            if not silent:
                QMessageBox.warning(self, "刷新快派回执表失败", err)
            if hasattr(self, "lbl_muse_fast_status"):
                self.lbl_muse_fast_status.setText(f"⚠️ {err}")
            return
        from services.muse_async_dispatch_service import (
            load_async_dispatch_ledger,
            reconcile_muse_accounts_from_fast_sheet,
        )
        self._muse_fast_sheet_rows = list(res.get("rows") or [])
        self._muse_fast_fetched_at = str(res.get("fetched_at") or time.strftime("%H:%M:%S"))
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        timeout_min = int(getattr(cm, "muse_fast_timeout_min", 30) or 30) if cm else 30
        ledger = load_async_dispatch_ledger(self.get_story_root_dir())
        bm_model = self._get_bm_model()
        self._muse_fast_reconcile = reconcile_muse_accounts_from_fast_sheet(
            self._muse_fast_sheet_rows,
            ledger,
            bm_model=bm_model,
            timeout_minutes=timeout_min,
        )
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        if bm_tab is not None and callable(getattr(bm_tab, "schedule_refresh", None)):
            if self._muse_fast_reconcile.get("cooled_accounts") or self._muse_fast_reconcile.get("uncooled_accounts"):
                bm_tab.schedule_refresh()
        self._update_muse_fast_status_label()
        if self.current_project is not None:
            self._refresh_current_project_review_badges()
        if not silent:
            cooled = self._muse_fast_reconcile.get("cooled_accounts") or []
            if cooled:
                self._log_rh(f"❄️ 已根据快派回执表自动冷却无额度 Muse 账号：{', '.join(cooled)}")

    def on_muse_fast_dispatch_start(
        self,
        *,
        retry_only: bool = False,
        all_projects: bool = True,
        only_project: dict | None = None,
        only_segment_names: list[str] | None = None,
    ):
        cfg = self._ensure_muse_fast_config()
        if not cfg:
            return
        if self.rh_running:
            QMessageBox.warning(self, "提示", "当前已有托管任务在运行中，请先等待或停止后再启动极速快派。")
            return
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        bm_model = self._get_bm_model()
        if bm_tab is None or bm_model is None:
            QMessageBox.warning(self, "提示", "尚未初始化「🌐 浏览器管理」模块。")
            return
        targets = (
            [only_project]
            if isinstance(only_project, dict) and only_project.get("dir")
            else (self._checked_projects() if all_projects else ([self.current_project] if self.current_project else []))
        )
        if not targets:
            QMessageBox.information(self, "提示", "请先勾选或选中至少一个故事项目。")
            return

        from services.muse_async_dispatch_service import (
            build_fast_skeleton_batch_and_ps1,
            compute_project_muse_fast_status,
            fetch_muse_fast_sheet_rows,
            load_async_dispatch_ledger,
            make_fast_task_id,
            pair_segments_to_idle_muse_profiles,
            reconcile_muse_accounts_from_fast_sheet,
        )
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        proxy = str(getattr(cm, "proxy_url", "") or "").strip() if cm else ""
        fresh = fetch_muse_fast_sheet_rows(cfg["sheet_id"], cfg["sheet_tab"], timeout=12, proxy=proxy)
        if fresh.get("ok"):
            self._muse_fast_sheet_rows = list(fresh.get("rows") or [])
            self._muse_fast_fetched_at = str(fresh.get("fetched_at") or time.strftime("%H:%M:%S"))
        story_root = self.get_story_root_dir()
        ledger = load_async_dispatch_ledger(story_root)
        reconcile = reconcile_muse_accounts_from_fast_sheet(
            self._muse_fast_sheet_rows,
            ledger,
            bm_model=bm_model,
            timeout_minutes=cfg["timeout_min"],
        )
        self._muse_fast_reconcile = reconcile
        only_set = {str(x).strip() for x in (only_segment_names or []) if str(x).strip()} or None

        candidates: list[dict] = []
        skipped_restricted = 0
        for proj in targets:
            pname = str(proj.get("name") or "").strip()
            pdir = str(proj.get("dir") or "").strip()
            ptask_id = str((proj.get("meta") or {}).get("task_id") or "").strip()
            smap = compute_project_muse_fast_status(
                proj, self._muse_fast_sheet_rows, ledger, timeout_minutes=cfg["timeout_min"]
            )
            for seg in (proj.get("segments") or []):
                if normalize_story_platform(seg.get("platform")) != STORY_PLATFORM_MUSE:
                    continue
                sname = str(seg.get("name") or "").strip()
                if only_set is not None and sname not in only_set:
                    continue
                if seg.get("completed") and only_set is None:
                    continue
                info = smap.get(sname) or {}
                st = info.get("ui_state", "not_submitted")
                if only_set is None:
                    if st == "failed_restricted":
                        skipped_restricted += 1
                        continue
                    if retry_only:
                        if st not in ("failed_busy", "failed_quota", "failed_other", "timed_out"):
                            continue
                    else:
                        if st not in ("not_submitted", "failed_busy", "failed_quota", "failed_other", "timed_out"):
                            continue
                raw_imgs = seg.get("images") or []
                img_paths = [
                    str(im.get("path") if isinstance(im, dict) else im or "").strip()
                    for im in raw_imgs
                    if str(im.get("path") if isinstance(im, dict) else im or "").strip()
                    and Path(str(im.get("path") if isinstance(im, dict) else im or "").strip()).is_file()
                ]
                prompt_txt = str(seg.get("prompt") or "").strip()
                if not prompt_txt:
                    continue
                round_no = int(info.get("next_round") or 1)
                tid = make_fast_task_id(pname, sname, round_no=round_no, project_task_id=ptask_id)
                void_rows = [
                    {"row_number": int(ar.get("row_number") or 0), "task_id": str(ar.get("task_id") or "")}
                    for ar in (info.get("active_rows") or [])
                    if int(ar.get("row_number") or 0) > 0 and str(ar.get("task_id") or "").strip()
                ]
                candidates.append({
                    "task_id": tid,
                    "project_name": pname,
                    "project_dir": pdir,
                    "segment_name": sname,
                    "clean_stem": str(seg.get("clean_stem") or sname),
                    "duration": int(seg.get("duration") or 10),
                    "aspect_ratio": "9:16",
                    "prompt": prompt_txt,
                    "images": img_paths,
                    "reference_images": img_paths,
                    "target_video_path": str(seg.get("target_video_path") or ""),
                    "platform": STORY_PLATFORM_MUSE,
                    "void_rows": void_rows,
                    "round": round_no,
                })

        if not candidates:
            QMessageBox.information(
                self,
                "无待派发分镜",
                f"当前范围内没有可{'换号重派' if retry_only else '派发'}的 Muse 分镜。\n"
                + (f"（已跳过 {skipped_restricted} 条「失败-受限」，请先 AI 合规改词/换图后再派。）" if skipped_restricted else ""),
            )
            return

        ms_profiles = bm_tab.get_profiles_for_wave(group_name=self.muse_wave_group or "Muse分组", only_checked=False)
        paired_res = pair_segments_to_idle_muse_profiles(
            candidates,
            ms_profiles,
            busy_muse_names=reconcile.get("busy_accounts") or set(),
            bm_model=bm_model,
        )
        paired = paired_res["paired"]
        if not paired:
            miss_cnt = len(paired_res["missing_name"])
            busy_cnt = len(paired_res["busy_profiles"])
            cool_cnt = len(paired_res["cooling_or_unlogged"])
            msg = (
                f"当前没有可用的空闲 Muse 账号（待派分镜 {len(candidates)} 条）：\n\n"
                f"• 在跑锁定（单号单发）：{busy_cnt} 个\n"
                f"• 冷却中 / 未登录：{cool_cnt} 个\n"
                f"• 尚未登记唯一 Muse 名称：{miss_cnt} 个\n"
            )
            if miss_cnt > 0:
                msg += "\n请先在「🌐 浏览器管理」点击「🪪 记Muse身份」绑定唯一名称后再派发。"
            QMessageBox.warning(self, "暂无空闲 Muse 账号", msg)
            return

        cloud_desc = "☁️ Cloudflare R2（12h 签名 · 24h 自动清空）" if cfg["cloud_provider"] == "cloudflare_r2" else "📁 Google Drive 成品目录"
        confirm_txt = (
            f"即将启动【🚀 Muse 极速快派（单号单发）】：\n\n"
            f"• 本轮配对派发：{len(paired)} 条任务 → {len(paired)} 个空闲 Muse 账号（1:1 绑定）\n"
            f"• 待下轮再派：{len(paired_res['unpaired_tasks'])} 条\n"
            f"• 跳过账号：在跑 {len(paired_res['busy_profiles'])} / 冷却 {len(paired_res['cooling_or_unlogged'])} / 未命名 {len(paired_res['missing_name'])}\n"
            f"• 跳过受限分镜：{skipped_restricted} 条\n"
            f"• 预写表分页：「{cfg['sheet_tab']}」（10 列极简骨架，0 图片上传）\n"
            f"• 云端交片通道：{cloud_desc}\n"
            f"• 发后观察窗：{cfg['observe_sec']} 秒" + (" + 自动补发催促" if cfg["send_nudge"] else "") + "\n\n"
            "确认开始写入骨架表并逐个开窗极速发单？"
        )
        if QMessageBox.question(self, "确认启动 Muse 极速快派", confirm_txt, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return

        skeleton_entries = [
            {
                "task_id": t["task_id"],
                "project_name": t["project_name"],
                "segment_name": t["segment_name"],
                "muse_name": str(prof.get("muse_name") or "").strip(),
                "void_rows": t.get("void_rows") or [],
            }
            for t, prof in paired
        ]
        batch = build_fast_skeleton_batch_and_ps1(
            skeleton_entries,
            sheet_id=cfg["sheet_id"],
            sheet_tab=cfg["sheet_tab"],
            batch_root_dir=story_root or targets[0].get("dir") or ".",
            write_files=True,
        )
        self._pending_muse_fast_launch = {
            "cfg": cfg,
            "paired": paired,
            "batch": batch,
            "story_root": story_root,
        }
        import shutil as _shutil_gs
        if _shutil_gs.which("gsheets"):
            self._log_rh(f"📋 检测到本机 gsheets CLI，正在直写 {len(skeleton_entries)} 行极简骨架表（0 AI 额度）...")
            from views.muse_sheet_workers import MuseFastSkeletonDirectThread
            th = MuseFastSkeletonDirectThread(batch["script_path"], batch["result_path"], parent=self)
            th.finished_signal.connect(self._on_muse_fast_skeleton_direct_done)
            self._muse_fast_skeleton_thread = th
            th.start()
        elif self.agy_runner is not None:
            from services.agy_stage_prompts import STAGE_MUSE_FAST_SKELETON
            self._log_rh(f"📋 正在通过 Antigravity CLI 写入 {len(skeleton_entries)} 行极简骨架表...")
            self.agy_runner.submit_stage(
                STAGE_MUSE_FAST_SKELETON,
                f"Muse快派骨架表({len(skeleton_entries)}条)",
                project_dir=story_root or str(targets[0].get("dir") or "."),
                context={
                    "sheet_id": cfg["sheet_id"],
                    "sheet_tab": cfg["sheet_tab"],
                    "script_path": batch["script_path"],
                    "result_path": batch["result_path"],
                    "item_count": len(skeleton_entries),
                },
            )
        else:
            self._pending_muse_fast_launch = None
            QMessageBox.warning(self, "无法写表", "本机未找到 gsheets CLI 且未初始化 Antigravity CLI，无法预写入骨架表。")

    def _on_muse_fast_skeleton_direct_done(self, res: dict):
        self._muse_fast_skeleton_thread = None
        ctx = self._pending_muse_fast_launch
        self._pending_muse_fast_launch = None
        if not ctx:
            return
        if not res.get("ok"):
            err = str(res.get("error") or "未知错误")
            self._log_rh(f"❌ 写入 Muse 快派骨架表失败：{err}")
            QMessageBox.warning(self, "写入快派骨架表失败", err)
            return
        self._log_rh(f"✅ 已预写入 {res.get('written_count', 0)} 行极简骨架表（作废旧行 {res.get('voided_count', 0)} 条），立即开窗极速发单！")
        self._launch_muse_fast_dispatch_browsers(ctx, res.get("row_map") or {})

    def _on_muse_fast_skeleton_agy_done(self, _snap: dict):
        ctx = self._pending_muse_fast_launch
        self._pending_muse_fast_launch = None
        if not ctx:
            return
        rp = Path(str(ctx["batch"]["result_path"]))
        if not rp.is_file():
            self._log_rh("❌ 未找到快派骨架表结果 JSON，已中止开窗发单")
            return
        try:
            res = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as e:
            self._log_rh(f"❌ 解析快派骨架表结果 JSON 失败：{e}")
            return
        if not res.get("ok"):
            self._log_rh(f"❌ 骨架表写入未成功：{res.get('error')}")
            return
        self._launch_muse_fast_dispatch_browsers(ctx, res.get("row_map") or {})

    def _launch_muse_fast_dispatch_browsers(self, ctx: dict, row_map: dict):
        from services.muse_async_dispatch_service import (
            build_muse_fast_dispatch_prompt,
            build_r2_object_key,
            sign_r2_upload_url,
            upsert_async_dispatch_record,
        )
        cfg = ctx["cfg"]
        paired = ctx["paired"]
        story_root = ctx["story_root"]
        now_str = time.strftime("%Y-%m-%d %H:%M")
        now_ts = time.time()

        if not self._is_recognizing():
            self.on_toggle_recognition()
            if not self._is_recognizing():
                return

        sched = self._ensure_muse_wave_scheduler()
        if sched is None:
            self._log_rh("❌ 未能初始化 Muse 浏览器调度器")
            return

        prepared_tasks: list[dict] = []
        profiles_to_launch: list[dict] = []
        for task, prof in paired:
            mname = str(prof.get("muse_name") or "").strip()
            tid = task["task_id"]
            rno = int(row_map.get(tid) or 0)
            r2_upload_url = ""
            if cfg["cloud_provider"] == "cloudflare_r2":
                obj_key = build_r2_object_key(task["project_name"], task["segment_name"], tid)
                signed = sign_r2_upload_url(cfg["r2_worker_url"], cfg["r2_signing_key"], obj_key, ttl_sec=12 * 3600)
                r2_upload_url = signed["upload_url"]
            fast_prompt = build_muse_fast_dispatch_prompt(
                task,
                muse_name=mname,
                task_id=tid,
                sheet_url=cfg["sheet_url"],
                sheet_tab=cfg["sheet_tab"],
                row_number=rno,
                cloud_provider=cfg["cloud_provider"],
                r2_upload_url=r2_upload_url,
                drive_output_url=cfg["drive_output_url"],
                uploaded_count=len(task.get("images") or []),
            )
            upsert_async_dispatch_record(
                story_root or task["project_dir"],
                tid,
                {
                    "project_name": task["project_name"],
                    "segment_name": task["segment_name"],
                    "muse_name": mname,
                    "profile_id": str(prof.get("id") or ""),
                    "row_number": rno,
                    "dispatched_at": now_str,
                    "dispatched_ts": now_ts,
                    "status": "sending",
                },
            )
            t_item = {
                **task,
                "dispatch_mode": "fast_async",
                "assigned_muse_name": mname,
                "sheet_row_number": rno,
                "observe_sec": int(cfg["observe_sec"]),
                "send_nudge": bool(cfg["send_nudge"]),
                "nudge_text": str(cfg["nudge_text"]),
                "fast_dispatch_prompt": fast_prompt,
                "_profile_id": str(prof.get("id") or ""),
                "status": "待发送",
                "result_msg": f"等待打开 [{mname}] 极速发单...",
            }
            prepared_tasks.append(t_item)
            profiles_to_launch.append(prof)

        self._clear_story_rolling_state(STORY_PLATFORM_MUSE)
        self._story_retired_cids.clear()
        self._story_rolling_mode[STORY_PLATFORM_MUSE] = True
        self._muse_fast_dispatch_active = True
        self._fast_dispatch_queue_by_pid = {t["_profile_id"]: t for t in prepared_tasks if t.get("_profile_id")}
        self.rh_tasks = prepared_tasks
        self.rh_running = True
        self.rh_wave_active = True
        self._story_wave_active_platforms.add(STORY_PLATFORM_MUSE)
        self._story_wave_running_plat_tasks[STORY_PLATFORM_MUSE] = True
        wave_size = max(1, min(10, int(getattr(self.cm, "story_muse_wave_size", 3) or 3) if self.cm else 3))
        self._log_rh(f"🚀 [Muse 极速快派] 开始逐批打开 {len(profiles_to_launch)} 个空闲 Muse 浏览器（单号单发，并发上限 {wave_size}）")
        sched.start(
            profiles_to_launch,
            wave_size=wave_size,
            platform="muse",
            connect_timeout_sec=max(30, int(getattr(self.cm, "story_wave_timeout", 60) or 60) if self.cm else 60),
            auto_close_wave=True,
            rolling_pool=True,
        )
        self._update_muse_fast_status_label()

    def _handle_muse_fast_dispatched(self, t: dict, msg: dict, batch_id: str, cid: str):
        """Mode B2 单条快派完成：保存 thread_url、释放提交锁并立刻关闭该浏览器窗口（绝不塞第二条！）。"""
        from services.muse_async_dispatch_service import upsert_async_dispatch_record
        t_cid = str(t.get("cid") or cid or "")
        thread_url = str(msg.get("thread_url") or t.get("thread_url") or "").strip()
        mname = str(t.get("assigned_muse_name") or "").strip()
        t["status"] = "已快派"
        t["thread_url"] = thread_url
        t["result_msg"] = f"🚀 已快派给 [{mname}]，交云端执行并填表"
        upsert_async_dispatch_record(
            self.get_story_root_dir() or t.get("project_dir") or "",
            str(t.get("task_id") or ""),
            {
                "status": "dispatched",
                "thread_url": thread_url,
                "muse_name": mname,
                "dispatched_ts": time.time(),
            },
        )
        self._log_rh(f"🚀 [{t.get('segment_name')}] 已快派至 [{mname}]（观察窗与催促已完成，正在关闭窗口释放工位）")
        self._release_submit_lock_and_advance(batch_id, delay_ms=400)
        if self.rh_wave_active and t_cid:
            self._retire_story_rolling_client(
                STORY_PLATFORM_MUSE,
                t_cid,
                reason="Muse 快派完成，关闭窗口切换下一空闲账号",
                close_browser=True,
            )
        self._update_muse_fast_status_label()
        self._refresh_rh_clients()
        self._check_rh_all_done()

    def on_muse_fast_download_ready(self, *, only_project: dict | None = None, only_segment_name: str | None = None):
        cfg = self._ensure_muse_fast_config()
        if not cfg:
            return
        if self._muse_fast_dl_thread is not None and self._muse_fast_dl_thread.isRunning():
            ans = QMessageBox.question(self, "下载进行中", "当前正在批量下载快派成品，是否取消？", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if ans == QMessageBox.StandardButton.Yes:
                self._muse_fast_dl_thread.cancel()
            return
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        proxy = str(getattr(cm, "proxy_url", "") or "").strip() if cm else ""
        from services.muse_async_dispatch_service import (
            compute_project_muse_fast_status,
            fetch_muse_fast_sheet_rows,
            load_async_dispatch_ledger,
        )
        if not self._muse_fast_sheet_rows:
            fresh = fetch_muse_fast_sheet_rows(cfg["sheet_id"], cfg["sheet_tab"], timeout=12, proxy=proxy)
            if not fresh.get("ok"):
                QMessageBox.warning(self, "无法读取快派回执表", str(fresh.get("error") or ""))
                return
            self._muse_fast_sheet_rows = list(fresh.get("rows") or [])
            self._muse_fast_fetched_at = str(fresh.get("fetched_at") or time.strftime("%H:%M:%S"))
        targets = self._muse_target_projects(only_project=only_project)
        ledger = load_async_dispatch_ledger(self.get_story_root_dir())
        jobs: list[dict] = []
        for proj in targets:
            smap = compute_project_muse_fast_status(proj, self._muse_fast_sheet_rows, ledger, timeout_minutes=cfg["timeout_min"])
            for seg in (proj.get("segments") or []):
                if only_segment_name and seg["name"] != only_segment_name:
                    continue
                if not only_segment_name and normalize_story_platform(seg.get("platform")) != STORY_PLATFORM_MUSE:
                    continue
                info = smap.get(seg["name"]) or {}
                vurl = str(info.get("video_url") or "").strip()
                if not vurl:
                    continue
                if not only_segment_name and info.get("ui_state") != "ready_to_download":
                    continue
                jobs.append({
                    "project_name": proj.get("name") or "",
                    "project_dir": proj.get("dir") or "",
                    "seg": seg,
                    "video_url": vurl,
                    "task_id": info.get("task_id") or "",
                    "round": int(info.get("max_round") or 1),
                    "force": bool(only_segment_name),
                })
        if not jobs:
            QMessageBox.information(self, "没有待下载成品", "当前快派回执表中没有新的待下载视频链接。")
            return
        from views.muse_sheet_workers import MuseSheetDownloadThread
        th = MuseSheetDownloadThread(jobs, proxy=proxy, parent=self)
        th.progress_signal.connect(
            lambda _d, _t, msg: self.lbl_muse_fast_status.setText(msg) if hasattr(self, "lbl_muse_fast_status") else None
        )
        th.item_done_signal.connect(self._on_muse_download_item_done)
        th.finished_signal.connect(self._on_muse_fast_download_finished)
        self._muse_fast_dl_thread = th
        th.start()

    def _on_muse_fast_download_finished(self, summary: dict):
        self._muse_fast_dl_thread = None
        ok_cnt = len(summary.get("succeeded") or [])
        fail_list = summary.get("failed") or []
        if ok_cnt > 0 and self.get_story_root_dir():
            self.reload_story_projects(from_watcher=False)
        self._update_muse_fast_status_label()
        self._log_rh(f"📦 Muse 极速快派成品下载结束：成功 {ok_cnt} 条，失败 {len(fail_list)} 条")
        if fail_list:
            lines = [f"• {f['segment_name']}: {f.get('error')}" for f in fail_list[:8]]
            QMessageBox.warning(self, "部分视频下载失败", f"成功 {ok_cnt} 条，失败 {len(fail_list)} 条：\n\n" + "\n".join(lines))

    # ----------------------------------------------------
    # 🎨 Muse Google 表格协同（Mode B1：提交走 agy CLI，刷新与下载 0 AI 额度直连）
    # ----------------------------------------------------

    def _muse_target_projects(self, only_project: dict | None = None) -> list[dict]:
        if isinstance(only_project, dict) and only_project.get("dir"):
            return [only_project]
        checked = self._checked_projects() if hasattr(self, "_checked_projects") else []
        if checked:
            return checked
        if isinstance(self.current_project, dict) and self.current_project.get("dir"):
            return [self.current_project]
        return []

    def _get_muse_sheet_status_map(self, proj: dict | None) -> dict:
        if not isinstance(proj, dict) or not proj.get("segments"):
            return {}
        from services.muse_sheet_service import compute_project_muse_status
        return compute_project_muse_status(proj, self._muse_sheet_rows)

    def _ensure_muse_sheet_config(self, *, need_drive: bool = False) -> tuple[str, str, str, str] | None:
        from services.muse_sheet_service import (
            DEFAULT_MUSE_SHEET_TAB,
            extract_drive_folder_id,
            extract_spreadsheet_id,
        )
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        sheet_url = str(getattr(cm, "muse_sheet_url", "") or "").strip() if cm else ""
        sheet_tab = str(getattr(cm, "muse_sheet_tab", DEFAULT_MUSE_SHEET_TAB) or DEFAULT_MUSE_SHEET_TAB).strip() if cm else DEFAULT_MUSE_SHEET_TAB
        drive_url = str(getattr(cm, "muse_drive_root_url", "") or "").strip() if cm else ""
        default_model = str(getattr(cm, "muse_default_model", "") or "").strip() if cm else ""
        sheet_id = extract_spreadsheet_id(sheet_url)
        drive_id = extract_drive_folder_id(drive_url)
        missing = []
        if not sheet_id:
            missing.append("• Google 表格链接（或 Spreadsheet ID）")
        if need_drive and not drive_id:
            missing.append("• Google Drive 参考图上传根目录链接（或 Folder ID）")
        if missing:
            ans = QMessageBox.question(
                self,
                "尚未配置 Muse 表格协同",
                "执行该操作前，请先在「⚙️ 统一设置 -> 故事视频 -> Muse 表格协同」填写：\n\n"
                + "\n".join(missing)
                + "\n\n（可直接在设置中打开/复制空白模板表格，创建你自己的副本并设为「知道链接的人可查看」。）\n\n是否立即打开设置？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                self._open_unified_story_settings()
            return None
        return sheet_id, sheet_tab, drive_id, default_model

    def _update_muse_sheet_status_label(self):
        if not hasattr(self, "lbl_muse_sheet_status"):
            return
        from services.muse_sheet_service import DEFAULT_MUSE_SHEET_TAB, extract_spreadsheet_id, summarize_muse_projects
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        sheet_url = str(getattr(cm, "muse_sheet_url", "") or "").strip() if cm else ""
        tab = str(getattr(cm, "muse_sheet_tab", DEFAULT_MUSE_SHEET_TAB) or DEFAULT_MUSE_SHEET_TAB).strip() if cm else DEFAULT_MUSE_SHEET_TAB
        if not extract_spreadsheet_id(sheet_url):
            self.lbl_muse_sheet_status.setText("未配置表格链接（点「📤 提交 Muse ▾ -> 配置...」填入）")
            if hasattr(self, "btn_muse_download"):
                self.btn_muse_download.setText("⬇️ 一键下载已出片")
            return
        if not self._muse_sheet_fetched_at:
            self.lbl_muse_sheet_status.setText(f"表「{tab}」未刷新（点「🔄 刷新表格」读取进度）")
            if hasattr(self, "btn_muse_download"):
                self.btn_muse_download.setText("⬇️ 一键下载已出片")
            return
        scope_projs = self._muse_target_projects() or list(self.projects or [])
        counts = summarize_muse_projects(scope_projs, self._muse_sheet_rows)
        ready = counts["ready_to_download"]
        dl_running = bool(self._muse_sheet_dl_thread is not None and self._muse_sheet_dl_thread.isRunning())
        if not dl_running:
            rw_cnt = int(counts.get("rework", 0) or 0)
            lrw_cnt = int(counts.get("local_rework", 0) or 0)
            rw_part = f" · 待改 {rw_cnt}" if rw_cnt > 0 else ""
            lrw_part = f" · 返修待提 {lrw_cnt}" if lrw_cnt > 0 else ""
            self.lbl_muse_sheet_status.setText(
                f"表「{tab}」{self._muse_sheet_fetched_at}（共 {len(self._muse_sheet_rows)} 行）｜"
                f"未提 {counts['not_submitted']} · 待领 {counts['pending']} · 进行中 {counts['running']}{rw_part}{lrw_part} · "
                f"待下载 {ready} · 失败 {counts['failed']}"
            )
            if hasattr(self, "btn_muse_download"):
                self.btn_muse_download.setText(f"⬇️ 一键下载已出片 ({ready})" if ready > 0 else "⬇️ 一键下载已出片")

    def on_muse_open_sheet(self):
        cfg = self._ensure_muse_sheet_config(need_drive=False)
        if not cfg:
            return
        sheet_id = cfg[0]
        QDesktopServices.openUrl(QUrl(f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"))

    def _build_muse_submit_menu(self, parent_widget) -> QMenu:
        menu = QMenu(parent_widget)
        menu.addAction("📤 提交待生成并自动分配（推荐 · 仅未提/失败/已移走旧片的返修）").triggered.connect(
            lambda: self.on_muse_submit_to_sheet(include_rework=False, rework_only=False, assign_mode="auto_assign")
        )
        menu.addAction("🏊 提交待生成到抢单池（不指定人 · 同上）").triggered.connect(
            lambda: self.on_muse_submit_to_sheet(include_rework=False, rework_only=False, assign_mode="open_pool")
        )
        menu.addSeparator()
        menu.addAction("🔁 仅提交返修/缺片重提（跳过已完成 · 旧行标作废，生成 R+1）").triggered.connect(
            lambda: self.on_muse_submit_to_sheet(include_rework=False, rework_only=True, assign_mode="auto_assign")
        )
        menu.addAction("🏊 仅提交返修/缺片到抢单池（不指定人 · 生成 R+1）").triggered.connect(
            lambda: self.on_muse_submit_to_sheet(include_rework=False, rework_only=True, assign_mode="open_pool")
        )
        menu.addSeparator()
        menu.addAction("📋 打开一键指令库（入职 / 领单 / 副组长 / 反馈 / 组长）...").triggered.connect(
            lambda: self.on_muse_open_prompts("onboarding")
        )
        menu.addAction("⚙️ 配置表格链接与云端根目录...").triggered.connect(self._open_unified_story_settings)
        return menu

    def on_muse_open_prompts(self, initial_key: str = "onboarding"):
        from views.muse_prompts_dialog import MusePromptsDialog
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        dlg = MusePromptsDialog(cm, initial_key=initial_key, parent=self)
        dlg.exec()

    def on_muse_sheet_refresh(self, *, silent: bool = False):
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        if silent:
            from services.muse_sheet_service import DEFAULT_MUSE_SHEET_TAB, extract_spreadsheet_id
            sid = extract_spreadsheet_id(getattr(cm, "muse_sheet_url", "") if cm else "")
            if not sid:
                return
            tab = str(getattr(cm, "muse_sheet_tab", DEFAULT_MUSE_SHEET_TAB) or DEFAULT_MUSE_SHEET_TAB).strip()
        else:
            cfg = self._ensure_muse_sheet_config(need_drive=False)
            if not cfg:
                return
            sid, tab, _, _ = cfg

        if self._muse_sheet_fetch_thread is not None and self._muse_sheet_fetch_thread.isRunning():
            return
        if hasattr(self, "btn_muse_refresh"):
            self.btn_muse_refresh.setEnabled(False)
            self.btn_muse_refresh.setText("⏳ 刷新中...")
        proxy = str(getattr(cm, "proxy_url", "") or "").strip() if cm else ""
        from views.muse_sheet_workers import MuseSheetFetchThread
        th = MuseSheetFetchThread(sid, tab, proxy=proxy, parent=self)
        th.finished_signal.connect(lambda res, s=silent: self._on_muse_sheet_fetched(res, silent=s))
        self._muse_sheet_fetch_thread = th
        th.start()

    def _on_muse_sheet_fetched(self, res: dict, *, silent: bool = False):
        if hasattr(self, "btn_muse_refresh"):
            self.btn_muse_refresh.setEnabled(True)
            self.btn_muse_refresh.setText("🔄 刷新表格")
        if not res.get("ok"):
            err = str(res.get("error") or "未知错误")
            self._log_rh(f"❌ 刷新 Muse 表格失败：{err}")
            if hasattr(self, "lbl_muse_sheet_status"):
                self.lbl_muse_sheet_status.setText(f"❌ 刷新失败：{err[:60]}")
            if not silent:
                QMessageBox.warning(self, "刷新 Muse 表格失败", err)
            return
        self._muse_sheet_rows = list(res.get("rows") or [])
        self._muse_sheet_fetched_at = str(res.get("fetched_at") or time.strftime("%H:%M:%S"))
        if self.current_project:
            cur_row = self.tbl_segments.currentRow() if hasattr(self, "tbl_segments") else 0
            self._display_project(self.current_project, keep_seg_idx=max(0, cur_row), sync_review=False)
        else:
            self._update_muse_sheet_status_label()
        self._log_rh(f"🔄 已刷新 Muse 表格「{res.get('tab_name')}」：共读取 {len(self._muse_sheet_rows)} 条任务行")

    def on_muse_submit_to_sheet(
        self,
        *,
        include_rework: bool = False,
        rework_only: bool = False,
        assign_mode: str = "auto_assign",
        only_project: dict | None = None,
        only_segment_names: list[str] | None = None,
    ):
        cfg = self._ensure_muse_sheet_config(need_drive=True)
        if not cfg:
            return
        if self.agy_runner is None:
            QMessageBox.warning(self, "AI 引擎未就绪", "当前未初始化 Antigravity CLI 调度器，无法上传图片并写入表格。")
            return
        sheet_id, sheet_tab, drive_root_id, default_model = cfg
        targets = self._muse_target_projects(only_project=only_project)
        if not targets:
            QMessageBox.information(self, "提示", "请先在左侧选中（或勾选）至少一个故事项目。")
            return

        from services.muse_sheet_service import build_combined_submission_batch, fetch_muse_sheet_rows
        from services.agy_stage_prompts import STAGE_MUSE_SHEET_SUBMIT
        import hashlib as _hashlib_m
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        proxy = str(getattr(cm, "proxy_url", "") or "").strip() if cm else ""

        # 提交前先快速拉一次最新表（防重复提交）
        if hasattr(self, "lbl_muse_sheet_status"):
            self.lbl_muse_sheet_status.setText("⏳ 提交前正在核对表格最新行以防重提...")
            QGuiApplication.processEvents()
        fresh = fetch_muse_sheet_rows(sheet_id, sheet_tab, timeout=12, proxy=proxy)
        if fresh.get("ok"):
            self._muse_sheet_rows = list(fresh.get("rows") or [])
            self._muse_sheet_fetched_at = str(fresh.get("fetched_at") or time.strftime("%H:%M:%S"))
            self._update_muse_sheet_status_label()
        else:
            ans_c = QMessageBox.question(
                self,
                "无法预先核对表格",
                f"提交前读取表格失败：\n{fresh.get('error')}\n\n"
                "是否仍交由 Antigravity CLI 直接提交？（软件预生成脚本执行时仍会先通过 gsheets 读取实表去重，不会重复追加。）",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans_c != QMessageBox.StandardButton.Yes:
                return

        story_root = self.get_story_root_dir()
        per_project_opts: dict[str, dict] = {}
        for proj in targets:
            pdir = str(proj.get("dir") or "")
            pname = str(proj.get("name") or "")
            notes_data = load_project_edit_notes(pdir, pname) if pdir else {}
            rw_map: dict[str, str] = {}
            local_rw_set: set[str] = set()
            for s in (proj.get("segments") or []):
                st_s = get_segment_note_state(notes_data, s["name"])
                rw_map[s["name"]] = str(st_s.get("rework_note") or "").strip()
                if st_s.get("note_mode") == "rework":
                    local_rw_set.add(s["name"])
            opt_entry = {
                "local_rework_segments": local_rw_set,
                "global_notes": str(notes_data.get("global_note") or "").strip(),
                "review_notes_map": rw_map,
            }
            if pdir:
                per_project_opts[pdir] = opt_entry
            if pname:
                per_project_opts[pname] = opt_entry

        preview = build_combined_submission_batch(
            targets,
            self._muse_sheet_rows,
            sheet_id=sheet_id,
            sheet_tab=sheet_tab,
            drive_root_id=drive_root_id,
            default_model=default_model,
            include_rework=include_rework,
            rework_only=rework_only,
            only_segment_names=only_segment_names,
            per_project_options=per_project_opts,
            assign_mode=assign_mode,
            batch_root_dir=story_root,
            write_files=False,
        )
        plans = preview["plans"]
        total_items = int(preview["total_items"] or 0)
        total_imgs = int(preview["total_images"] or 0)
        upload_imgs = int(preview["unique_upload_images"] or 0)
        reused_imgs = int(preview["reused_images"] or 0)
        total_skip_done = len(preview["skipped_completed"])
        total_skip_active = len(preview["skipped_active"])
        total_skip_unmoved = len(preview["skipped_rework_unmoved"])
        total_skip_not_rw = len(preview["skipped_not_rework"])
        all_invalid = list(preview["skipped_invalid"])
        all_warnings = list(preview["warnings"])

        if total_items == 0:
            lines_empty = [
                "当前所选项目中没有需要返修重提的 Muse 分镜。"
                if rework_only
                else "没有需要新提交的 Muse 分镜。",
                "",
                f"• 跳过已完成：{total_skip_done} 条",
                f"• 跳过已在表进行中/待下载：{total_skip_active} 条",
            ]
            if total_skip_unmoved > 0:
                lines_empty.append(
                    f"• 跳过未移走旧片的返修：{total_skip_unmoved} 条（请先点左下角「🤖 AI返修」或改选「🔁 仅提交返修/缺片重提」）"
                )
            if total_skip_not_rw > 0:
                lines_empty.append(
                    f"• 跳过非返修项目的未提新片：{total_skip_not_rw} 条（如需提交新片请点「📤 提交待生成」）"
                )
            if rework_only:
                lines_empty.append("\n（如需强制重提某条已完成但未标「返修」的分镜，请在表格中右键该行点「🔁 提交 / 返修重提此镜到 Muse 表格」。）")
            if all_invalid:
                lines_empty.append("\n• 被拦截（请先修正）：\n  " + "\n  ".join(all_invalid[:8]))
            QMessageBox.information(self, "无需提交", "\n".join(lines_empty))
            return

        norm_assign = "open_pool" if str(assign_mode or "").strip().lower() == "open_pool" else "auto_assign"
        if only_segment_names:
            mode_txt = "🔁 单镜提交 / 返修重提模式（如已有旧行将标为「已作废（返修替换）」，追加新轮次）"
        elif rework_only:
            mode_txt = "🔁 仅返修 / 缺片重提模式（已自动跳过全部已完成与正常项；旧行标为「已作废（返修替换）」，追加新轮次 R+1）"
        elif include_rework:
            mode_txt = "⚠️ 强制重提模式（旧行将标为「已作废（返修替换）」，追加新轮次）"
        else:
            mode_txt = "📤 常规提交模式（自动跳过已完成、已在表及尚未移走旧片的返修分镜）"
        assign_txt = (
            "👥 自动按负载均衡分配给在岗且已授权的「故事视频」组员（无可用组员自动兜底待领取）"
            if norm_assign == "auto_assign"
            else "🏊 放入「待领取」开放抢单池（不指定个人）"
        )
        reason_counts = {"rework": 0, "rework_new": 0, "failed": 0, "new": 0, "forced_rework": 0}
        reason_labels = {
            "rework": "返修重提",
            "rework_new": "返修新增/缺片",
            "failed": "失败重提",
            "new": "首次提交",
            "forced_rework": "强制重提",
        }
        unmoved_local_cnt = 0
        detail_lines: list[str] = []
        for proj, plan in plans:
            pname = str(proj.get("name") or "")
            short_p = pname.split("-")[0] if "-" in pname else pname[:16]
            for it in plan["items"]:
                sr = str(it.get("submit_reason") or "new")
                reason_counts[sr] = reason_counts.get(sr, 0) + 1
                if it.get("old_video_still_local"):
                    unmoved_local_cnt += 1
                if len(detail_lines) < 12:
                    tag = reason_labels.get(sr, sr)
                    sup = "，替换旧行" if it.get("supersede_task_id") else ""
                    detail_lines.append(f"  - [{short_p}] {it['segment_name']}（{tag} R{it['round']}{sup}）")
        if total_items > 12:
            detail_lines.append(f"  … 其余 {total_items - 12} 条")
        bd_parts = [f"{reason_labels[k]} {reason_counts[k]} 条" for k in ("rework", "rework_new", "failed", "new", "forced_rework") if reason_counts.get(k)]
        bd_str = f"（{'、'.join(bd_parts)}）" if bd_parts else ""
        skip_parts = [f"已完成 {total_skip_done} 条", f"已在表 {total_skip_active} 条"]
        if total_skip_unmoved > 0:
            skip_parts.append(f"未移旧片返修 {total_skip_unmoved} 条")
        if total_skip_not_rw > 0:
            skip_parts.append(f"非返修新片 {total_skip_not_rw} 条")
        img_desc = (
            f"共 {total_imgs} 张参考图（需新传 {upload_imgs} 张，哈希/指纹复用 {reused_imgs} 张）"
            if reused_imgs > 0
            else f"共 {total_imgs} 张参考图（需上传 {upload_imgs} 张）"
        )

        summary = (
            f"{mode_txt}\n\n"
            f"• 目标工作表：{sheet_tab}\n"
            f"• 派单方式：{assign_txt}\n"
            f"• 涉及项目：{len(plans)} 个（从已勾选 {len(targets)} 个中筛出）\n"
            f"• 本次将提交 Muse 分镜：{total_items} 条{bd_str}（{img_desc}）\n"
            f"• 自动跳过：{'｜'.join(skip_parts)}\n"
            f"• 打包执行：全部项目合并为 1 条协同派单任务（软件预生成脚本串行传图与批量写表，杜绝多项目并发抢行并大幅节省 AI 额度）。\n"
            f"• 完成后将自动写入「重要通知」公告并提醒在岗副组长巡逻跟进。\n\n"
            f"待提交明细：\n" + "\n".join(detail_lines)
        )
        if rework_only and unmoved_local_cnt > 0:
            summary += (
                f"\n\n⚠️ 注意：其中 {unmoved_local_cnt} 条旧视频仍在本地 videos/。"
                "若尚未运行「🤖 AI返修」修改提示词/关键帧，建议先点左下角「🤖 AI返修」后再提交；"
                "若只是想原样重刷，可直接点 Yes。"
            )
        if not rework_only and total_skip_unmoved > 0:
            summary += (
                f"\n\nℹ️ 另有 {total_skip_unmoved} 条已标「🔁 返修」但旧视频仍在本地 videos/，已自动跳过"
                "（请先点「🤖 AI返修」或改选「🔁 仅提交返修/缺片重提」）。"
            )
        if all_invalid:
            summary += "\n\n⚠️ 以下分镜不合规将被跳过：\n  " + "\n  ".join(all_invalid[:6])
        if all_warnings:
            summary += "\n\nℹ️ 提示：\n  " + "\n  ".join(all_warnings[:6])
        summary += "\n\n确认合并打包为 1 条任务加入 Antigravity AI 队列执行？"
        if QMessageBox.question(self, "确认提交 Muse 任务到表格", summary, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return

        # 正式落盘联合清单 JSON + 自包含 PowerShell 批量上传写表脚本 + 逐项目清单（保留指纹历史兼容）
        batch = build_combined_submission_batch(
            targets,
            self._muse_sheet_rows,
            sheet_id=sheet_id,
            sheet_tab=sheet_tab,
            drive_root_id=drive_root_id,
            default_model=default_model,
            include_rework=include_rework,
            rework_only=rework_only,
            only_segment_names=only_segment_names,
            per_project_options=per_project_opts,
            assign_mode=norm_assign,
            batch_root_dir=story_root,
            write_files=True,
            write_per_project_manifests=True,
        )
        inc_projs = batch["projects_included"]
        if not inc_projs or not batch["items"]:
            return

        first_proj = inc_projs[0]
        first_pname = str(first_proj["project_name"] or "")
        first_pdir = str(first_proj["project_dir"] or "")
        if len(inc_projs) == 1:
            job_name = first_pname
            job_dir = first_pdir
        else:
            short_first = first_pname.split("-")[0] if "-" in first_pname else first_pname[:14]
            job_name = f"批量Muse派单({len(inc_projs)}项目·{batch['total_items']}镜): {short_first}等"
            job_dir = story_root if (story_root and Path(story_root).is_dir()) else str(Path(first_pdir).parent)

        tab_hash = _hashlib_m.sha1(sheet_tab.encode("utf-8")).hexdigest()[:8]
        ctx = {
            "project_name": job_name,
            "project_names": [p["project_name"] for p in inc_projs],
            "project_count": len(inc_projs),
            "project_dir": job_dir,
            "story_project_dir": first_pdir,
            "story_root_dir": story_root,
            "manifest_path": batch["manifest_path"],
            "script_path": batch["script_path"],
            "result_path": batch["result_path"],
            "aux_dir": batch["aux_dir"],
            "sheet_id": sheet_id,
            "sheet_tab": sheet_tab,
            "drive_root_id": drive_root_id,
            "assign_mode": norm_assign,
            "item_count": batch["total_items"],
            "total_images": batch["total_images"],
            "unique_upload_images": batch["unique_upload_images"],
            "reused_images": batch["reused_images"],
            "void_count": len(batch["void_rows"]),
            "batch_dedup_key": f"muse_sheet_{sheet_id}_{tab_hash}",
        }
        try:
            job = self.agy_runner.submit_stage(
                STAGE_MUSE_SHEET_SUBMIT,
                job_name,
                project_dir=job_dir,
                context=ctx,
            )
        except Exception as e:
            self._log_rh(f"❌ 入队合并提交 Muse 表格失败：{job_name} -> {e}")
            QMessageBox.warning(self, "入队失败", f"提交 Muse 合并派单任务失败：\n{e}")
            return

        if job.get("already_queued"):
            self._log_rh(f"ℹ️ 表格「{sheet_tab}」已有 Muse 派单任务正在执行，为避免并发抢行已跳过重复入队")
            QMessageBox.information(
                self,
                "已有派单任务正在执行",
                f"工作表「{sheet_tab}」当前已有 Muse 派单任务正在运行或排队。\n\n"
                "为避免多任务并发写表造成抢行覆盖，请待当前批次完成后再提交下一批。",
            )
        else:
            self._log_rh(
                f"📤 已合并入队 1 条 Muse 派单任务：{len(inc_projs)} 个项目 / {batch['total_items']} 条分镜"
                f"（新传 {batch['unique_upload_images']} 张图，复用 {batch['reused_images']} 张）"
            )
            if hasattr(self, "lbl_muse_sheet_status"):
                self.lbl_muse_sheet_status.setText(
                    f"🚀 已合并提交 1 条批量任务（{len(inc_projs)} 个项目 / {batch['total_items']} 条）到 AI 队列，完成后将自动刷新表格"
                )
        self._refresh_story_ai_bar()
        self._refresh_story_project_badges()

    def on_muse_download_ready(self, *, only_project: dict | None = None, only_segment_name: str | None = None):
        cfg = self._ensure_muse_sheet_config(need_drive=False)
        if not cfg:
            return
        if self._muse_sheet_dl_thread is not None and self._muse_sheet_dl_thread.isRunning():
            ans = QMessageBox.question(
                self, "正在下载中", "当前已有 Muse 成品下载任务正在运行，是否取消？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                self._muse_sheet_dl_thread.cancel()
            return
        sheet_id, sheet_tab, _, _ = cfg
        cm = getattr(self, "cm", None) or getattr(self, "config_manager", None)
        proxy = str(getattr(cm, "proxy_url", "") or "").strip() if cm else ""
        if not self._muse_sheet_rows:
            from services.muse_sheet_service import fetch_muse_sheet_rows
            fresh = fetch_muse_sheet_rows(sheet_id, sheet_tab, timeout=12, proxy=proxy)
            if not fresh.get("ok"):
                QMessageBox.warning(self, "刷新表格失败", str(fresh.get("error") or "未知错误"))
                return
            self._muse_sheet_rows = list(fresh.get("rows") or [])
            self._muse_sheet_fetched_at = str(fresh.get("fetched_at") or time.strftime("%H:%M:%S"))

        from services.muse_sheet_service import compute_project_muse_status, mark_muse_segments_synced
        scope = self._muse_target_projects(only_project=only_project) or list(self.projects or [])
        jobs: list[dict] = []
        skipped_existing = 0
        skipped_local_rework = 0
        for proj in scope:
            smap = compute_project_muse_status(proj, self._muse_sheet_rows)
            for seg in (proj.get("segments") or []):
                if only_segment_name and seg["name"] != only_segment_name:
                    continue
                if not only_segment_name and normalize_story_platform(seg.get("platform")) != STORY_PLATFORM_MUSE:
                    continue
                info = smap.get(seg["name"]) or {}
                if only_segment_name:
                    if not info.get("video_url"):
                        continue
                else:
                    ui_st = info.get("ui_state")
                    if ui_st in ("downloaded", "local_done"):
                        skipped_existing += 1
                        continue
                    if ui_st == "local_rework":
                        skipped_local_rework += 1
                        continue
                    if ui_st != "ready_to_download" or not info.get("video_url"):
                        continue
                jobs.append({
                    "project_name": proj["name"],
                    "project_dir": proj["dir"],
                    "seg": seg,
                    "video_url": info["video_url"],
                    "task_id": info.get("task_id") or "",
                    "round": int(info.get("round") or 1),
                    "download_reason": str(info.get("download_reason") or ("manual" if only_segment_name else "")),
                    "force": bool(only_segment_name),
                })

        if not jobs:
            self._update_muse_sheet_status_label()
            skip_lines = []
            if skipped_existing > 0:
                skip_lines.append(f"• 已自动跳过本地已存在且未修改的分镜：{skipped_existing} 条")
            if skipped_local_rework > 0:
                skip_lines.append(
                    f"• 已自动拦截「🔁 返修中」但表格仍为返修前旧链接的分镜：{skipped_local_rework} 条"
                    "（请先点「📤 提交 Muse ▾ -> 🔁 仅提交返修/缺片重提」，等 Muse 填回新视频后再下载）"
                )
            skip_hint = ("\n\n" + "\n".join(skip_lines) + "\n") if skip_lines else "\n"
            QMessageBox.information(
                self,
                "暂无待下载视频",
                "当前所选项目中没有「缺失或有新返修链接」的待下载 Muse 分镜。"
                f"{skip_hint}（如需强制重下某一条，可在表格中右键该分镜单独下载；或先点「🔄 刷新表格」确认最新状态。）",
            )
            return

        if not only_segment_name:
            missing_jobs = [j for j in jobs if not (j["seg"] or {}).get("completed") and j.get("download_reason") != "untracked_rework"]
            replace_jobs = [j for j in jobs if (j["seg"] or {}).get("completed") or j.get("download_reason") == "untracked_rework"]
            untracked_rw_jobs = [j for j in replace_jobs if j.get("download_reason") == "untracked_rework"]
            if replace_jobs:
                reason_labels = {
                    "rework_updated": "返修新链接",
                    "link_changed": "表格链接已变更",
                    "untracked_rework": "返修/旧无下载记录",
                }
                preview_lines = [
                    f"• {j['project_name']} / {j['seg']['name']}（{reason_labels.get(j.get('download_reason', ''), '替换旧片')}）"
                    for j in replace_jobs[:12]
                ]
                if len(replace_jobs) > 12:
                    preview_lines.append(f"  … 其余 {len(replace_jobs) - 12} 条")
                proj_names = list(dict.fromkeys(j["project_name"] for j in jobs))
                msg_lines = [
                    f"涉及项目：{len(proj_names)} 个（{', '.join(proj_names[:3])}{' 等' if len(proj_names) > 3 else ''}）",
                    f"• 新增下载（本地缺失）：{len(missing_jobs)} 条",
                    f"• 替换本地已有视频（返修/链接更新）：{len(replace_jobs)} 条（旧片自动备份至 videos/返修/）",
                ]
                if skipped_existing > 0:
                    msg_lines.append(f"• 已自动跳过未修改的本地已存在视频：{skipped_existing} 条")
                if skipped_local_rework > 0:
                    msg_lines.append(f"• 已自动拦截返修中但表仍为旧链接的视频：{skipped_local_rework} 条")
                msg_lines.append("\n待替换明细：\n" + "\n".join(preview_lines))
                box = QMessageBox(self)
                box.setIcon(QMessageBox.Icon.Question)
                box.setWindowTitle("确认下载（含替换本地已有视频）")
                box.setText("\n".join(msg_lines))
                btn_all = box.addButton(f"⬇️ 下载全部 ({len(jobs)} 条)", QMessageBox.ButtonRole.AcceptRole)
                btn_missing_only = (
                    box.addButton(f"仅下载缺失 ({len(missing_jobs)} 条)", QMessageBox.ButtonRole.ActionRole)
                    if missing_jobs
                    else None
                )
                btn_mark_synced = (
                    box.addButton(f"跳过旧返修并标记已下载 ({len(untracked_rw_jobs)} 条)", QMessageBox.ButtonRole.ActionRole)
                    if untracked_rw_jobs
                    else None
                )
                btn_cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
                box.setDefaultButton(btn_all)
                box.exec()
                clicked = box.clickedButton()
                if clicked is btn_cancel or clicked is None:
                    return
                if clicked is btn_missing_only:
                    jobs = missing_jobs
                elif clicked is btn_mark_synced:
                    by_dir: dict[str, list[dict]] = {}
                    for j in untracked_rw_jobs:
                        by_dir.setdefault(str(j["project_dir"]), []).append({
                            "segment_name": j["seg"]["name"],
                            "video_url": j["video_url"],
                            "task_id": j.get("task_id") or "",
                            "round": int(j.get("round") or 1),
                            "video_path": str((j["seg"] or {}).get("video_path") or ""),
                        })
                    for pdir, ents in by_dir.items():
                        mark_muse_segments_synced(pdir, ents)
                    skip_ids = {id(j) for j in untracked_rw_jobs}
                    jobs = [j for j in jobs if id(j) not in skip_ids]
                    self._update_muse_sheet_status_label()
                    if self.current_project:
                        cur_row = self.tbl_segments.currentRow() if hasattr(self, "tbl_segments") else 0
                        self._display_project(self.current_project, keep_seg_idx=max(0, cur_row), sync_review=False)
                    if not jobs:
                        self._log_rh(f"⏭️ 已将 {len(untracked_rw_jobs)} 条本地已有返修分镜标记为已同步，本次无需下载。")
                        return

        if hasattr(self, "review_widget") and self.review_widget is not None:
            self.review_widget._flush_pending_save()
        from views.muse_sheet_workers import MuseSheetDownloadThread
        th = MuseSheetDownloadThread(jobs, proxy=proxy, parent=self)
        def _on_dl_prog(d: int, t: int, msg: str):
            if hasattr(self, "lbl_muse_sheet_status"):
                self.lbl_muse_sheet_status.setText(msg)
            if hasattr(self, "btn_muse_download"):
                self.btn_muse_download.setText(f"⏹ 取消下载 ({d}/{t})")
        th.progress_signal.connect(_on_dl_prog)
        th.item_done_signal.connect(self._on_muse_download_item_done)
        th.finished_signal.connect(self._on_muse_download_finished)
        if hasattr(self, "btn_muse_download"):
            self.btn_muse_download.setText(f"⏹ 取消下载 (0/{len(jobs)})")
        self._log_rh(f"⬇️ 开始批量下载 {len(jobs)} 条已出片 Muse 视频...")
        self._muse_sheet_dl_thread = th
        th.start()

    def _on_muse_download_item_done(self, entry: dict):
        if entry.get("ok") and entry.get("skipped"):
            if entry.get("skip_reason") == "rework_old_link":
                self._log_rh(f"⏭️ 已阻止拉回返修前旧链接（等待 Muse 填回新视频）：{entry['project_name']} / {entry['segment_name']}")
            else:
                self._log_rh(f"⏭️ 已跳过重复下载（本地已是同链接成片）：{entry['project_name']} / {entry['segment_name']}")
        elif entry.get("ok"):
            bk = f"（旧片已备份至 {entry['backed_up_to']}）" if entry.get("backed_up_to") else ""
            rw_tag = " · 🔄 已标为「已返修」" if entry.get("marked_reworked") else ""
            mb = float(entry.get("size_bytes") or 0) / (1024 * 1024)
            self._log_rh(f"✅ Muse 成品已下载归位：{entry['project_name']} / {entry['segment_name']} ({mb:.2f} MB){bk}{rw_tag}")
            if hasattr(self, "review_widget") and self.review_widget is not None:
                self.review_widget.notify_external_segment_reworked(
                    str(entry.get("project_dir") or ""),
                    str(entry.get("segment_name") or ""),
                    video_only=not bool(entry.get("marked_reworked")),
                )
        else:
            self._log_rh(f"❌ Muse 成品下载失败：{entry['project_name']} / {entry['segment_name']} -> {entry.get('error')}")

    def _on_muse_download_finished(self, summary: dict):
        self._muse_sheet_dl_thread = None
        ok_cnt = len(summary.get("succeeded") or [])
        skip_cnt = len(summary.get("skipped") or [])
        fail_list = summary.get("failed") or []
        cancelled = bool(summary.get("cancelled"))
        if ok_cnt > 0 and self.get_story_root_dir():
            self.reload_story_projects(from_watcher=False)
        self._update_muse_sheet_status_label()
        skip_part = f"，跳过已存在 {skip_cnt} 条" if skip_cnt > 0 else ""
        self._log_rh(f"📦 Muse 批量下载结束：成功 {ok_cnt} 条{skip_part}，失败 {len(fail_list)} 条" + ("（已取消剩余）" if cancelled else ""))
        if fail_list:
            lines = [f"• {f['segment_name']}: {f.get('error')}" for f in fail_list[:8]]
            QMessageBox.warning(
                self,
                "部分 Muse 视频下载失败",
                f"成功 {ok_cnt} 条，失败 {len(fail_list)} 条：\n\n" + "\n".join(lines),
            )

    def _put_cell(self, table: QTableWidget, row: int, col: int, text: str, *, color=None, center=False, tip=None):
        s_text = str(text)
        s_color = str(color).lower() if color else ""
        s_tip = str(tip) if tip else ""
        existing = table.item(row, col)
        if existing is not None:
            prev_color = str(existing.data(int(Qt.ItemDataRole.UserRole) + 998) or "")
            prev_align = existing.textAlignment()
            want_align = Qt.AlignmentFlag.AlignCenter if center else (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            if (
                existing.text() == s_text
                and prev_color == s_color
                and existing.toolTip() == s_tip
                and (not center or prev_align == want_align)
            ):
                return
        it = QTableWidgetItem(s_text)
        if center:
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if s_color:
            it.setData(int(Qt.ItemDataRole.UserRole) + 998, s_color)
            bg, fg = ThemeManager.adapt_item_bg_fg(s_color)
            it.setBackground(bg)
            it.setForeground(fg)
        if s_tip:
            it.setToolTip(s_tip)
        table.setItem(row, col, it)
