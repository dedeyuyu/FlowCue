# -*- coding: utf-8 -*-
import os
import json
import logging
from pathlib import Path
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, 
                             QPushButton, QTextEdit, QTableWidget, QTableWidgetItem, 
                             QHeaderView, QComboBox, QSpinBox, QFileDialog, QMessageBox,
                             QSplitter, QListWidget, QFrame, QInputDialog, QDialog, QMenu, QToolTip,
                             QLineEdit, QGroupBox, QAbstractItemView)
from PyQt6.QtCore import Qt, pyqtSlot, QUrl
from PyQt6.QtGui import QGuiApplication, QPixmap, QDesktopServices, QShortcut, QKeySequence, QCursor

logger = logging.getLogger(__name__)
from models.batch_model import BatchProjectModel
from views.project_detail_widget import BatchExportDialog

class NoWheelComboBox(QComboBox):
    """QComboBox that ignores mouse wheel events unless its popup view is open, preventing accidental changes while scrolling the table."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setMaxVisibleItems(12)
        if self.view():
            self.view().setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    def wheelEvent(self, event):
        if self.view() and self.view().isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()


class NoWheelSpinBox(QSpinBox):
    """QSpinBox that ignores mouse wheel events to prevent accidental changes while scrolling."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, event):
        event.ignore()


class BatchGenerateTabWidget(QWidget):
    def __init__(self, plugin_server, parent=None):
        super().__init__(parent)
        self.plugin_server = plugin_server
        self.main_window = parent
        self._thumb_cache = {}
        self._is_rendering_table = False
        
        workspace = "."
        if self.main_window and hasattr(self.main_window, "workspace_dir"):
            workspace = self.main_window.workspace_dir
            
        self.model = BatchProjectModel(workspace)
        self.current_project = None
        self.init_ui()
        self.refresh_project_list()
        if self.model.projects and self.list_projects.currentRow() < 0:
            self.list_projects.setCurrentRow(0)

    def init_ui(self):
        self.setStyleSheet("""
            QWidget#batch_root { background-color: #FAF6F0; }
            QLabel { font-size: 13px; color: #5D4037; font-weight: bold; }
            QPushButton { background-color: #E0A96D; color: white; border: none; border-radius: 4px; padding: 6px 12px; font-weight: bold; }
            QPushButton:hover { background-color: #D2904C; }
            QPushButton:pressed { background-color: #B87635; }
            QPushButton#btn_delete { background-color: #E57373; }
            QPushButton#btn_delete:hover { background-color: #EF5350; }
            QTextEdit, QTableWidget, QSpinBox, QComboBox, QListWidget { border: 1px solid #D7CCC8; border-radius: 4px; background-color: white; }
        """)
        self.setObjectName("batch_root")
        
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(6, 6, 6, 6)
        main_layout.setSpacing(6)
        
        splitter = QSplitter(Qt.Orientation.Horizontal)
        main_layout.addWidget(splitter, stretch=1)
        
        # ================= LEFT PANEL =================
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 6, 0)
        left_layout.setSpacing(5)
        
        h_import = QHBoxLayout()
        h_import.setSpacing(4)
        self.btn_import_folder = QPushButton("📁 导入文件夹")
        self.btn_import_folder.clicked.connect(self.import_folder)
        self.btn_import_images = QPushButton("🖼️ 导入图片")
        self.btn_import_images.clicked.connect(self.import_images)
        h_import.addWidget(self.btn_import_folder)
        h_import.addWidget(self.btn_import_images)
        left_layout.addLayout(h_import)
        
        self.list_projects = QListWidget()
        self.list_projects.currentRowChanged.connect(self.on_project_selected)
        left_layout.addWidget(self.list_projects)
        
        self.btn_delete_project = QPushButton("🗑️ 删除选中任务")
        self.btn_delete_project.setObjectName("btn_delete")
        self.btn_delete_project.clicked.connect(self.delete_selected_project)
        left_layout.addWidget(self.btn_delete_project)
        
        # ================= RIGHT PANEL =================
        self.right_panel = QWidget()
        right_layout = QVBoxLayout(self.right_panel)
        right_layout.setContentsMargins(6, 0, 0, 0)
        right_layout.setSpacing(6)
        
        config_frame = QFrame()
        config_frame.setStyleSheet("QFrame { background-color: white; border: 1px solid #D7CCC8; border-radius: 6px; }")
        config_vbox = QVBoxLayout(config_frame)
        config_vbox.setContentsMargins(8, 6, 8, 6)
        config_vbox.setSpacing(5)

        config_layout = QHBoxLayout()
        config_layout.setSpacing(5)
        
        config_layout.addWidget(QLabel("整体预设:"))
        self.cb_template = NoWheelComboBox()
        self.cb_template.setSizeAdjustPolicy(self.cb_template.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cb_template.setMinimumContentsLength(4)
        self.cb_template.setMinimumWidth(72)
        self.cb_template.view().setMinimumWidth(200)
        self.cb_template.setToolTip("设置当前任务的整体默认描述词预设（未单独指定预设的单条任务将自动跟随此预设）")
        self.cb_template.currentIndexChanged.connect(self.on_template_changed)
        config_layout.addWidget(self.cb_template)

        self.btn_reset_row_presets = QPushButton("🔄 跟随整体")
        self.btn_reset_row_presets.setToolTip("清除列表中所有单条任务的独立预设，统一恢复为跟随左侧的「整体预设」")
        self.btn_reset_row_presets.setStyleSheet("background-color: #8D6E63; color: white; padding: 4px 8px; font-size: 12px;")
        self.btn_reset_row_presets.clicked.connect(self.reset_all_row_templates_to_global)
        config_layout.addWidget(self.btn_reset_row_presets)
        
        config_layout.addWidget(QLabel("模型:"))
        self.cb_model = NoWheelComboBox()
        self.cb_model.setSizeAdjustPolicy(self.cb_model.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cb_model.setMinimumContentsLength(6)
        self.cb_model.setMinimumWidth(115)
        self.cb_model.setMaximumWidth(215)
        self.cb_model.view().setMinimumWidth(390)
        self.cb_model.setToolTip(
            "为当前批量任务选择 Google Flow 视频生成模型：\n"
            "• Omni 1.2 Flash：支持 3~15 秒阶梯计费（默认）\n"
            "• Veo 3.1 - Lite (普通号)：固定 8 秒，消耗 10 积分（50分可配5任务）\n"
            "• Veo 3.1 - Lite (Ultra号)：4/6/8 秒，消耗 5 积分（50分可配10任务）\n"
            "• Veo 3.1 - Lite [Lower Priority]：Ultra 免费无水印模型（4/6/8秒 · 0 积分）"
        )
        try:
            from models.config_manager import ConfigManager
            _models = list(getattr(ConfigManager, "SUPPORTED_VIDEO_MODELS", []))
        except Exception:
            _models = []
        if not _models:
            _models = [
                ("omni_1_2_flash", "Omni 1.2 Flash"),
                ("veo_3_1_lite", "Veo 3.1 - Lite (普通号 · 固定8秒 · 10分)"),
                ("veo_3_1_lite_ultra", "Veo 3.1 - Lite (Ultra号 · 4/6/8秒 · 5分)"),
                ("veo_3_1_lite_low_priority", "Veo 3.1 - Lite [Lower Priority] (Ultra免费 · 0积分)"),
            ]
        _short_model_labels = {
            "omni_1_2_flash": "Omni 1.2 Flash",
            "veo_3_1_lite": "Veo 3.1 - Lite (普通·10分)",
            "veo_3_1_lite_ultra": "Veo 3.1 - Lite (Ultra·5分)",
            "veo_3_1_lite_low_priority": "Veo 3.1 - Lite [Lower Priority] (Ultra免费)",
        }
        for m_code, m_label in _models:
            self.cb_model.addItem(_short_model_labels.get(m_code, m_label), m_code)
        self.cb_model.currentIndexChanged.connect(self.on_model_changed)
        config_layout.addWidget(self.cb_model)

        config_layout.addWidget(QLabel("时长:"))
        self.cb_duration = NoWheelComboBox()
        self.cb_duration.setSizeAdjustPolicy(self.cb_duration.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cb_duration.setMinimumContentsLength(3)
        self.cb_duration.setMaximumWidth(115)
        self.cb_duration.view().setMinimumWidth(145)
        for _sec in range(3, 16):
            _lbl = f"{_sec}秒" if _sec <= 10 else f"{_sec}秒 ({30 + (_sec - 10) * 6}分)"
            self.cb_duration.addItem(_lbl, _sec)
        self.cb_duration.setCurrentIndex(self.cb_duration.findData(8))
        self.cb_duration.setToolTip("Omni 1.2 支持 3~15 秒（3~10s 3分/秒；11~15s +6分/秒；免费号 50 积分最高 13s/48分）")
        self.cb_duration.currentIndexChanged.connect(self.on_duration_changed)
        config_layout.addWidget(self.cb_duration)

        config_layout.addWidget(QLabel("比例:"))
        self.cb_aspect = NoWheelComboBox()
        self.cb_aspect.setSizeAdjustPolicy(self.cb_aspect.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cb_aspect.setMinimumContentsLength(5)
        self.cb_aspect.view().setMinimumWidth(120)
        self.cb_aspect.setToolTip("每个批量任务单独设置画面尺寸比例（不再跟随规则设置），导出 JSON / 一键多开分配时使用此尺寸")
        try:
            from models.config_manager import ConfigManager
            _aspects = list(getattr(ConfigManager, "SUPPORTED_ASPECT_RATIOS", []))
        except Exception:
            _aspects = []
        if not _aspects:
            _aspects = [("9:16", "9:16 (竖屏)"), ("16:9", "16:9 (横屏)")]
        for a_code, a_label in _aspects:
            self.cb_aspect.addItem(a_label, a_code)
        self.cb_aspect.currentIndexChanged.connect(self.on_aspect_changed)
        config_layout.addWidget(self.cb_aspect)
        config_layout.addStretch()
        config_vbox.addLayout(config_layout)

        # Row 1.5: Per-task Google Flow Ingredients Voice selector
        voice_bar = QHBoxLayout()
        voice_bar.setSpacing(5)
        voice_bar.addWidget(QLabel("🎤 角色语音:"))
        self.cb_voice = NoWheelComboBox()
        self.cb_voice.setSizeAdjustPolicy(self.cb_voice.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cb_voice.setMinimumContentsLength(6)
        self.cb_voice.setMaximumWidth(240)
        self.cb_voice.view().setMinimumWidth(240)
        self.cb_voice.setToolTip("为当前批量任务指定 Google Flow「素材模式」语音名称（每个任务独立选择，不选则不添加语音）")
        self.cb_voice.currentIndexChanged.connect(self.on_voice_changed)
        voice_bar.addWidget(self.cb_voice)

        self.btn_batch_voice_mgr = QPushButton("➕ 自定义语音")
        self.btn_batch_voice_mgr.setStyleSheet(
            "QPushButton { background-color: #0EA5E9; color: white; padding: 3px 9px; font-size: 12px; font-weight: bold; border-radius: 4px; }"
            "QPushButton:hover { background-color: #0284C7; }"
        )
        self.btn_batch_voice_mgr.setToolTip("添加或管理自定义 Google Flow 语音名称")
        self.btn_batch_voice_mgr.clicked.connect(self.open_voice_manager_dialog)
        voice_bar.addWidget(self.btn_batch_voice_mgr)

        voice_bar.addSpacing(8)
        voice_bar.addWidget(QLabel("📺 分辨率:"))
        self.cb_resolution = NoWheelComboBox()
        self.cb_resolution.setSizeAdjustPolicy(self.cb_resolution.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cb_resolution.setMinimumContentsLength(6)
        self.cb_resolution.setMaximumWidth(210)
        self.cb_resolution.view().setMinimumWidth(210)
        self.cb_resolution.addItem("跟随全局 (720p)", "")
        self.cb_resolution.addItem("全部 720p (高清)", "720p")
        self.cb_resolution.addItem("全部 360p (极速)", "360p")
        self.cb_resolution.addItem("前 N 条 720p，其余 360p", "head_720p")
        self.cb_resolution.setToolTip("为当前批量任务设置视频分辨率（默认跟随全局 720p，也可设为全 360p 或前 N 条 720p、其余 360p）")
        self.cb_resolution.currentIndexChanged.connect(self.on_resolution_changed)
        voice_bar.addWidget(self.cb_resolution)

        self.sb_head_720p = NoWheelSpinBox()
        self.sb_head_720p.setRange(0, 100)
        self.sb_head_720p.setValue(3)
        self.sb_head_720p.setPrefix("前 ")
        self.sb_head_720p.setSuffix(" 条")
        self.sb_head_720p.setFixedWidth(80)
        self.sb_head_720p.setVisible(False)
        self.sb_head_720p.valueChanged.connect(self.on_head_720p_changed)
        voice_bar.addWidget(self.sb_head_720p)

        self.lbl_batch_points_summary = QLabel("")
        self.lbl_batch_points_summary.setStyleSheet(
            "QLabel { background-color: #FEF3C7; color: #92400E; border: 1px solid #F59E0B; "
            "border-radius: 4px; padding: 2px 8px; font-size: 11px; font-weight: bold; }"
        )
        self.lbl_batch_points_summary.setVisible(False)
        voice_bar.addWidget(self.lbl_batch_points_summary)

        voice_bar.addStretch()
        config_vbox.addLayout(voice_bar)

        # Row 2: Batch points limit + Category selection & sequential/cycle distribution ("随机发放") + Paste prompts
        cat_distribute_layout = QHBoxLayout()
        cat_distribute_layout.setSpacing(5)
        cat_distribute_layout.addWidget(QLabel("批次上限:"))
        self.sb_points = NoWheelSpinBox()
        self.sb_points.setRange(1, 1000)
        self.sb_points.setValue(50)
        self.sb_points.setToolTip("每个导出的JSON任务块最高消耗积分（修改此数值不会触发重算卡顿，仅在点击一键多开分配生成时按此上限计算）")
        self.sb_points.valueChanged.connect(self.on_points_limit_changed)
        self.sb_points.editingFinished.connect(self.on_points_editing_finished)
        cat_distribute_layout.addWidget(self.sb_points)

        cat_distribute_layout.addWidget(QLabel("分类:"))
        self.cb_category = NoWheelComboBox()
        self.cb_category.setSizeAdjustPolicy(self.cb_category.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cb_category.setMinimumContentsLength(5)
        self.cb_category.setMinimumWidth(90)
        self.cb_category.view().setMinimumWidth(180)
        self.cb_category.setToolTip("选择在「模板配置 -> 批量模板」中设置好的预设分类")
        cat_distribute_layout.addWidget(self.cb_category)

        self.btn_distribute_category = QPushButton("🎲 随机发放")
        self.btn_distribute_category.setToolTip(
            "将所选分类下的预设按顺序（1、2、3...）依次分配给下方每一条任务的「单独预设」，\n"
            "尽量不重复；当任务数多于该分类的预设数时自动从头循环铺满全部任务。"
        )
        self.btn_distribute_category.setStyleSheet(
            "QPushButton { background-color: #7E57C2; color: white; padding: 4px 10px; font-size: 12px; font-weight: bold; border-radius: 4px; }"
            "QPushButton:hover { background-color: #673AB7; }"
            "QPushButton:pressed { background-color: #512DA8; }"
        )
        self.btn_distribute_category.clicked.connect(self.distribute_category_presets_to_rows)
        cat_distribute_layout.addWidget(self.btn_distribute_category)

        cat_distribute_layout.addSpacing(8)
        cat_distribute_layout.addWidget(QLabel("起始行:"))
        self.sb_paste_start_row = NoWheelSpinBox()
        self.sb_paste_start_row.setRange(1, 9999)
        self.sb_paste_start_row.setValue(1)
        self.sb_paste_start_row.setPrefix("第 ")
        self.sb_paste_start_row.setSuffix(" 行")
        self.sb_paste_start_row.setToolTip(
            "设置从第几行开始粘贴表格提示词（点击下方表格任意行也会自动同步此起始行号；粘贴完成后会自动推进到下一行）"
        )
        cat_distribute_layout.addWidget(self.sb_paste_start_row)

        self.btn_paste_prompts_table = QPushButton("📋 表格粘贴提示词")
        self.btn_paste_prompts_table.setToolTip(
            "直接在表格（Excel / WPS / 飞书 / 谷歌表格）中复制多行「提示词」，\n"
            "点击此按钮即可从指定的「起始行」开始依次往下批量填充到「提示词」列（也支持在表格中选中起始行后直接按 Ctrl+V 或右键粘贴）！"
        )
        self.btn_paste_prompts_table.setStyleSheet(
            "QPushButton { background-color: #0288D1; color: white; padding: 4px 10px; font-size: 12px; font-weight: bold; border-radius: 4px; }"
            "QPushButton:hover { background-color: #0277BD; }"
            "QPushButton:pressed { background-color: #01579B; }"
        )
        self.btn_paste_prompts_table.clicked.connect(
            lambda: self.paste_prompts_from_clipboard(start_row=self.sb_paste_start_row.value() - 1)
        )
        cat_distribute_layout.addWidget(self.btn_paste_prompts_table)
        cat_distribute_layout.addStretch()
        config_vbox.addLayout(cat_distribute_layout)
        
        right_layout.addWidget(config_frame)
        
        h_action = QHBoxLayout()
        h_action.setSpacing(6)
        self.btn_save_settings = QPushButton("💾 保存设置")
        self.btn_save_settings.setToolTip("保存当前任务的整体预设、每个单任务的独立预设、时长及手动修改的提示词")
        self.btn_save_settings.setStyleSheet("background-color: #1976D2; color: white; font-size: 13px; padding: 5px 12px;")
        self.btn_save_settings.clicked.connect(self.save_all_settings_manual)
        h_action.addWidget(self.btn_save_settings)

        self.btn_allocate = QPushButton("🚀 一键多开分配生成 (分批JSON)")
        self.btn_allocate.setToolTip("针对当前选中的批量任务进行分批拆单导出（弹窗内同样支持一键复制本任务全部 JSON）")
        self.btn_allocate.setStyleSheet("background-color: #4CAF50; font-size: 13px; padding: 5px 12px;")
        self.btn_allocate.clicked.connect(self.export_batch_json)
        h_action.addWidget(self.btn_allocate, stretch=1)
        
        self.btn_export_all = QPushButton("📤 导出全部JSON")
        self.btn_export_all.setToolTip(
            "将左侧列表中【所有批量任务】的待生成条目一次性合并导出为一个 JSON 数组并复制到剪贴板\n"
            "（自动跳过已在目标目录或 Flow 下载目录中生成的视频）"
        )
        self.btn_export_all.clicked.connect(self.export_all_json)
        h_action.addWidget(self.btn_export_all)

        self.btn_batch_relocate = QPushButton("🔍 归位")
        self.btn_batch_relocate.setObjectName("btn_batch_relocate")
        self.btn_batch_relocate.setStyleSheet(
            "QPushButton#btn_batch_relocate { background-color: #EC4899; color: white; font-size: 13px; padding: 5px 12px; border-radius: 4px; font-weight: bold; }"
            "QPushButton#btn_batch_relocate:hover { background-color: #DB2777; }"
        )
        self.btn_batch_relocate.setToolTip(
            "扫描「浏览器下载目录/Flow/<任务名称>/」中已生成的视频，一键移动归位到「批量生成目录/<任务名称>/」"
        )
        self.btn_batch_relocate.clicked.connect(self.open_batch_relocate_dialog)
        h_action.addWidget(self.btn_batch_relocate)
        right_layout.addLayout(h_action)
        
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["序号", "图片预览", "图片名称", "时长", "单独预设", "提示词", "操作"])
        self.table.verticalHeader().setDefaultSectionSize(78)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(1, 118)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(4, 185)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.table.cellDoubleClicked.connect(self.on_table_cell_double_clicked)
        self.table.cellClicked.connect(self._on_table_cell_clicked)
        self.table.itemChanged.connect(self.on_table_item_changed)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.on_table_context_menu)
        self._paste_shortcut = QShortcut(QKeySequence.StandardKey.Paste, self.table)
        self._paste_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        self._paste_shortcut.activated.connect(self._on_table_paste_shortcut)

        # 轻量委托：缩略图按需加载、预设下拉框点击才创建、操作按钮直接绘制（不再每行创建多个控件）
        from views.table_delegates import ThumbnailDelegate, ComboDelegate, TableButtonDelegate
        self._thumb_delegate = ThumbnailDelegate(lambda p: self._get_thumbnail_pixmap(p, 102, 64), self.table)
        self.table.setItemDelegateForColumn(1, self._thumb_delegate)
        self._preset_delegate = ComboDelegate(self._row_preset_items, self._on_row_preset_committed, self.table,
                                              combo_factory=lambda parent: NoWheelComboBox(parent))
        self.table.setItemDelegateForColumn(4, self._preset_delegate)
        self._action_delegate = TableButtonDelegate(["复制提示词", "复制路径", "导出JSON"], self.table,
                                                    colors=["#E0A96D"] * 3, hover_colors=["#D2904C"] * 3)
        self._action_delegate.clicked.connect(self._on_row_action_clicked)
        self.table.setItemDelegateForColumn(6, self._action_delegate)
        self.table.setMouseTracking(True)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(6, 250)
        right_layout.addWidget(self.table)
        
        splitter.addWidget(left_panel)
        splitter.addWidget(self.right_panel)
        splitter.setSizes([300, 700])
        self.right_panel.setEnabled(False)

    def _get_batch_templates_list(self):
        """Return the list of batch templates from template_manager."""
        if self.main_window and hasattr(self.main_window, "template_manager"):
            tm = self.main_window.template_manager
            if hasattr(tm, "batch_templates"):
                return tm.batch_templates
        return []

    def _get_template_content_by_id(self, tpl_id: str) -> str:
        """Look up batch template content by template ID or preset name."""
        if not tpl_id:
            return ""
        tpl = self._find_batch_template(tpl_id)
        if tpl:
            return tpl.get("content", "")
        return ""

    def _find_batch_template(self, identifier: str):
        """
        Look up a batch template using preset Name as ID (or internal ID).
        Supports:
        1. Exact match on preset name (e.g. '男声1')
        2. Exact match on internal id (e.g. 'bt-xxxx')
        3. Case-insensitive match on preset name
        4. Match after stripping category prefix like '【分类】名称', '[分类] 名称', '📌 [分类] 名称'
        """
        import re
        key = (identifier or "").strip()
        if not key:
            return None
        batch_templates = self._get_batch_templates_list()
        if not batch_templates:
            return None

        # 1. Exact match on name
        for t in batch_templates:
            if (t.get("name") or "").strip() == key:
                return t
        # 2. Exact match on id
        for t in batch_templates:
            if (t.get("id") or "").strip() == key:
                return t
        # 3. Case-insensitive match on name
        key_lower = key.lower()
        for t in batch_templates:
            if (t.get("name") or "").strip().lower() == key_lower:
                return t
        # 4. Strip optional category badge prefix e.g. "📌 [分类] 名称" or "【分类】名称"
        stripped_key = re.sub(r'^(?:📌\s*)?(?:[\[【][^\]】]*[\]】]\s*)?', '', key).strip()
        if stripped_key and stripped_key != key:
            stripped_lower = stripped_key.lower()
            for t in batch_templates:
                t_name = (t.get("name") or "").strip()
                if t_name == stripped_key or t_name.lower() == stripped_lower:
                    return t
        return None

    def refresh_project_list(self):
        self.list_projects.clear()
        for p in self.model.projects:
            self.list_projects.addItem(self._project_list_label(p))

    def _project_list_label(self, p):
        from models.config_manager import ConfigManager
        m = self._get_project_model(p)
        if ConfigManager.is_free_video_model(m):
            m_tag = "Ultra免费"
        elif m == "omni_1_2_flash":
            m_tag = "Omni 1.2"
        elif m == "veo_3_1_lite_ultra":
            m_tag = "Veo Lite Ultra"
        elif m == "veo_3_1_lite":
            m_tag = "Veo Lite 10分"
        else:
            m_tag = m
        return f"{p['name']} ({len(p.get('images', []))}图 · {self._get_project_aspect(p)} · {m_tag})"

    def reload_from_disk(self, select_project_id: str = ""):
        """Reload batch projects from disk (triggered by MCP edits or Unified Settings changes)."""
        prev_id = select_project_id or (self.current_project.get("id", "") if self.current_project else "")
        cm = getattr(self.main_window, "config_manager", None) if self.main_window else None
        if cm:
            try:
                cm.load()
            except Exception:
                pass
        self.model.load_all()
        self.list_projects.blockSignals(True)
        self.refresh_project_list()
        target_row = -1
        if prev_id:
            for i, p in enumerate(self.model.projects):
                if p.get("id") == prev_id or p.get("name") == prev_id:
                    target_row = i
                    break
        if target_row < 0 and self.model.projects:
            target_row = 0
        self.list_projects.setCurrentRow(target_row)
        self.list_projects.blockSignals(False)
        self.on_project_selected(target_row)
            
    def refresh_template_list(self):
        prev_tpl_id = self.cb_template.currentData()
        if not prev_tpl_id and self.current_project:
            prev_tpl_id = self.current_project.get("template_id", "")
        batch_templates = self._get_batch_templates_list()
        self.cb_template.blockSignals(True)
        self.cb_template.clear()
        self.cb_template.addItem("未选择", "")
        for t in batch_templates:
            cat = (t.get("category") or "").strip()
            label = f"【{cat}】{t.get('name', '未命名')}" if cat else t.get("name", "未命名")
            self.cb_template.addItem(label, t.get("id"))
        if prev_tpl_id:
            idx = self.cb_template.findData(prev_tpl_id)
            if idx >= 0:
                self.cb_template.setCurrentIndex(idx)
        self.cb_template.blockSignals(False)

        if hasattr(self, "cb_category"):
            prev_cat = self.cb_category.currentData()
            self.cb_category.blockSignals(True)
            self.cb_category.clear()
            tm = getattr(self.main_window, "template_manager", None) if self.main_window else None
            categories = tm.get_batch_categories() if (tm and hasattr(tm, "get_batch_categories")) else []
            for c in categories:
                cnt = sum(1 for t in batch_templates if (t.get("category") or "").strip() == c)
                self.cb_category.addItem(f"📂 {c} ({cnt}个预设)", c)
            self.cb_category.addItem(f"📋 全部批量预设 ({len(batch_templates)}个)", "__ALL__")
            if prev_cat:
                c_idx = self.cb_category.findData(prev_cat)
                if c_idx >= 0:
                    self.cb_category.setCurrentIndex(c_idx)
            self.cb_category.blockSignals(False)

        if self.current_project and not self._is_rendering_table:
            self.render_table()

    def _get_next_task_name(self):
        return self.model.next_default_task_name()

    def import_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择图片文件夹")
        if not folder:
            return
        
        valid_exts = {'.png', '.jpg', '.jpeg', '.webp'}
        images = []
        try:
            for f in os.listdir(folder):
                if Path(f).suffix.lower() in valid_exts:
                    images.append(os.path.join(folder, f))
            images.sort()
        except Exception as e:
            logger.error(f"Error reading directory: {e}")
            
        if not images:
            QMessageBox.warning(self, "无图片", "该文件夹下没有支持的图片文件。")
            return
            
        name = self._get_next_task_name()
        self.create_new_project(name, images)

    def import_images(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择图片", "", "Images (*.png *.jpg *.jpeg *.webp)")
        if not files:
            return
        files.sort()
        name = self._get_next_task_name()
        self.create_new_project(name, files)
        
    def create_new_project(self, name, files):
        images_data = []
        for f in files:
            images_data.append({
                "path": f,
                "prompt": "",
                "template_id": "",
                "duration": 8
            })
        self.model.create_project(name, images_data)
        self.refresh_project_list()
        self.list_projects.setCurrentRow(len(self.model.projects) - 1)

    def delete_selected_project(self):
        row = self.list_projects.currentRow()
        if row < 0: return
        p = self.model.projects[row]
        reply = QMessageBox.question(self, "删除确认", f"确定要删除任务 '{p['name']}' 吗？", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            self.model.delete_project(p["id"])
            self.refresh_project_list()
            self.right_panel.setEnabled(False)

    def on_project_selected(self, row):
        if row < 0 or row >= len(self.model.projects):
            self.current_project = None
            self.right_panel.setEnabled(False)
            return
            
        self.current_project = self.model.projects[row]
        self.right_panel.setEnabled(True)
        self._is_rendering_table = True
        self.refresh_template_list()
        self._is_rendering_table = False
        
        self.cb_duration.blockSignals(True)
        self.sb_points.blockSignals(True)
        self.cb_template.blockSignals(True)
        if hasattr(self, "cb_model"):
            self.cb_model.blockSignals(True)
            m_idx = self.cb_model.findData(self._get_project_model())
            self.cb_model.setCurrentIndex(m_idx if m_idx >= 0 else 0)
            self.cb_model.blockSignals(False)
        self._refresh_duration_choices_for_model(self._get_project_model(), preferred_dur=int(self.current_project.get("duration", 8) or 8))
        self.sb_points.setValue(self.current_project.get('points_cost', 50))
        self.cb_aspect.blockSignals(True)
        a_idx = self.cb_aspect.findData(self._get_project_aspect())
        self.cb_aspect.setCurrentIndex(a_idx if a_idx >= 0 else 0)
        self.cb_aspect.blockSignals(False)
        self.refresh_voice_list()
        self.refresh_resolution_control()
        
        tpl_id = self.current_project.get("template_id", "")
        idx = self.cb_template.findData(tpl_id)
        if idx >= 0:
            self.cb_template.setCurrentIndex(idx)
        else:
            self.cb_template.setCurrentIndex(0)
            
        self.cb_duration.blockSignals(False)
        self.sb_points.blockSignals(False)
        self.cb_template.blockSignals(False)
        if hasattr(self, "sb_paste_start_row"):
            img_cnt = max(1, len(self.current_project.get("images", [])))
            self.sb_paste_start_row.setRange(1, img_cnt)
            self.sb_paste_start_row.setValue(1)
        
        self.render_table()

    def on_template_changed(self):
        if not self.current_project: return
        tpl_id = self.cb_template.currentData()
        self.current_project["template_id"] = tpl_id
        content = self._get_template_content_by_id(tpl_id)
                        
        for img in self.current_project["images"]:
            # If user manually pasted/typed a custom prompt and tpl_id is cleared ("未选择"), keep user's prompt
            if not tpl_id and img.get("prompt"):
                continue
            # Only overwrite rows that follow the global preset (no individual template_id set)
            if not img.get("template_id"):
                img["prompt"] = content
            
        self.model.save_project(self.current_project)
        self.render_table()

    def reset_all_row_templates_to_global(self):
        """Reset all individual row presets to follow the global preset."""
        if not self.current_project:
            return
        global_tpl_id = self.cb_template.currentData() or ""
        global_content = self._get_template_content_by_id(global_tpl_id)
        for img in self.current_project.get("images", []):
            img["template_id"] = ""
            img["prompt"] = global_content
        self.model.save_project(self.current_project)
        self.render_table()
        QMessageBox.information(self, "已恢复跟随整体预设", "所有单条任务的单独预设已清除，现已统一跟随上方的「整体预设」！")

    def distribute_category_presets_to_rows(self):
        """
        将所选分类下的预设按顺序（1, 2, 3, ..., K）依次循环发放给所有单条任务的「单独预设」，
        若任务数大于预设数（如 20 个任务、10 个预设），则发完一轮 1~10 后继续从 1~10 循环铺满。
        """
        if not self.current_project:
            QMessageBox.warning(self, "提示", "请先在左侧选择或导入一个批量任务！")
            return

        images = self.current_project.get("images", [])
        if not images:
            QMessageBox.warning(self, "提示", "当前批量任务中没有图片条目。")
            return

        selected_cat = self.cb_category.currentData() if hasattr(self, "cb_category") else "__ALL__"
        all_templates = self._get_batch_templates_list()
        if selected_cat in ("__ALL__", None, ""):
            pool = list(all_templates)
            cat_display = "全部批量预设"
        else:
            pool = [t for t in all_templates if (t.get("category") or "").strip() == selected_cat]
            cat_display = selected_cat

        if not pool:
            QMessageBox.warning(
                self,
                "该分类下无预设",
                f"分类【{cat_display}】下还没有任何预设！\n\n"
                "请先点击顶部「⚙️ 模板配置」->「🚀 批量模板」，将预设设置到该分类后再点击随机发放。"
            )
            return

        pool_len = len(pool)
        for i, img in enumerate(images):
            chosen_tpl = pool[i % pool_len]
            img["template_id"] = chosen_tpl.get("id", "")
            img["prompt"] = chosen_tpl.get("content", "")

        self.model.save_project(self.current_project)
        self.render_table()
        QMessageBox.information(
            self,
            "发放完成",
            f"🎲 已按分类【{cat_display}】（共 {pool_len} 个预设）依次循环发放，\n"
            f"已将全部 {len(images)} 条任务的「单独预设」与「提示词」自动铺满并保存！"
        )

    def _on_table_cell_clicked(self, row: int, col: int):
        """Sync the paste starting row spinbox when user clicks a row in the table."""
        if hasattr(self, "sb_paste_start_row") and row >= 0:
            self.sb_paste_start_row.setValue(row + 1)
        if row < 0 or not self.current_project:
            return
        if col == 4:
            it = self.table.item(row, 4)
            if it is not None:
                self.table.editItem(it)
        elif col == 1:
            images = self.current_project.get("images", [])
            if row < len(images):
                self._show_large_image_preview(images[row].get("path", ""), row + 1)

    def _parse_prompts_from_clipboard(self) -> list:
        """
        Parse multi-row prompts copied from a spreadsheet (Excel / WPS / Feishu / Google Sheets) or plain text.
        Supports multiline cells inside Excel (quoted TSV or HTML <table>) and preserves row alignment.
        """
        import csv
        import io
        import re
        from bs4 import BeautifulSoup

        clipboard = QGuiApplication.clipboard()
        mime_data = clipboard.mimeData()
        if not mime_data:
            return []

        tsv_rows = []
        html_rows = []

        if mime_data.hasText():
            text = mime_data.text()
            if text and text.strip():
                cleaned = text.rstrip("\r\n")
                try:
                    reader = csv.reader(io.StringIO(cleaned), delimiter="\t")
                    for cols in reader:
                        tsv_rows.append([c.strip() for c in cols] if cols else [""])
                except Exception:
                    tsv_rows = [[line.strip()] for line in cleaned.splitlines()]

        if mime_data.hasHtml():
            html_text = mime_data.html()
            if html_text and "<tr" in html_text.lower():
                soup = BeautifulSoup(html_text, "html.parser")
                for tr in soup.find_all("tr"):
                    tds = tr.find_all(["td", "th"])
                    if not tds:
                        continue
                    row_cells = []
                    for td in tds:
                        for br in td.find_all("br"):
                            br.replace_with("\n")
                        block_tags = td.find_all(["p", "div"])
                        if block_tags:
                            lines = [re.sub(r"\s+", " ", b.get_text()).strip() for b in block_tags if b.get_text().strip()]
                            cell_txt = "\n".join(lines) if lines else td.get_text().strip()
                        else:
                            raw = td.get_text()
                            parts = [re.sub(r"[ \t\r]+", " ", ln).strip() for ln in raw.split("\n")]
                            cell_txt = "\n".join(p for p in parts if p) if len(parts) > 1 else re.sub(r"\s+", " ", raw).strip()
                        row_cells.append(cell_txt)
                    html_rows.append(row_cells)

        # Prefer TSV when row counts match or HTML is absent; use HTML if unquoted newlines split TSV rows
        if tsv_rows and (not html_rows or len(tsv_rows) == len(html_rows)):
            raw_rows = tsv_rows
        elif html_rows:
            raw_rows = html_rows
        else:
            raw_rows = tsv_rows

        if not raw_rows:
            return []

        # If user copied 2+ columns (e.g. [序号 | 提示词]), pick the column that contains the actual prompt text
        max_cols = max(len(r) for r in raw_rows)
        best_col = 0
        if max_cols > 1:
            # Choose the column with the longest average text length (ignoring purely numeric index columns)
            best_len = -1
            for col_idx in range(max_cols):
                vals = [r[col_idx].strip() for r in raw_rows if col_idx < len(r) and r[col_idx].strip()]
                if not vals:
                    continue
                if all(v.isdigit() for v in vals):
                    continue
                avg_len = sum(len(v) for v in vals) / len(vals)
                if avg_len > best_len:
                    best_len = avg_len
                    best_col = col_idx

        extracted = [(r[best_col].strip() if best_col < len(r) else "") for r in raw_rows]

        # Auto-skip header row if the user copied the column header "提示词" / "描述词" / "Prompt"
        header_keywords = {"提示词", "描述词", "模板内容", "预设内容", "内容", "prompt", "prompts"}
        if len(extracted) > 1 and extracted[0].strip().lower() in header_keywords:
            extracted = extracted[1:]

        return extracted

    def paste_prompts_from_clipboard(self, start_row: int = 0):
        """
        Paste multi-row prompts from clipboard directly into the '提示词' column (Col 5)
        starting from `start_row` (0-based). User-filled prompts take top priority.
        After pasting N rows, automatically advances `sb_paste_start_row` to `start_row + N + 1`.
        """
        if not self.current_project:
            QMessageBox.warning(self, "提示", "请先在左侧选择或导入一个批量任务！")
            return

        images = self.current_project.get("images", [])
        if not images:
            QMessageBox.warning(self, "提示", "当前批量任务中没有图片条目。")
            return

        prompts = self._parse_prompts_from_clipboard()
        if not prompts or not any(p.strip() for p in prompts):
            QMessageBox.warning(
                self,
                "剪贴板无有效提示词",
                "未能从剪贴板读取到提示词内容！\n\n"
                "📌 使用方法：\n"
                "1. 在表格（Excel / WPS / 飞书 / 谷歌表格）中直接复制 1 行或多行「提示词」\n"
                "2. 选择好「粘贴起始行」（或直接在下方表格中点击目标起始行）\n"
                "3. 点击「📋 表格粘贴提示词」或直接按 Ctrl+V / 右键粘贴，即可从起始行开始依次往下填充提示词！"
            )
            return

        if start_row < 0:
            start_row = 0
        if start_row >= len(images):
            QMessageBox.warning(
                self,
                "起始行超出范围",
                f"当前任务共有 {len(images)} 行，而您选择的起始行为第 {start_row + 1} 行，请重新选择起始行！"
            )
            return

        filled_count = 0
        actual_start_1based = start_row + 1
        actual_end_1based = start_row + 1

        self._is_rendering_table = True
        try:
            for offset, text in enumerate(prompts):
                target_row = start_row + offset
                if target_row >= len(images):
                    break
                clean_text = (text or "").strip()
                images[target_row]["prompt"] = clean_text
                prompt_item = self.table.item(target_row, 5)
                if prompt_item is not None:
                    prompt_item.setText(clean_text)
                else:
                    self.table.setItem(target_row, 5, QTableWidgetItem(clean_text))
                filled_count += 1
                actual_end_1based = target_row + 1
        finally:
            self._is_rendering_table = False

        self.model.save_project(self.current_project)

        # Advance starting row to the next unfilled row for convenient continuous pasting
        next_row_0based = min(start_row + filled_count, len(images) - 1)
        if hasattr(self, "sb_paste_start_row"):
            self.sb_paste_start_row.setRange(1, max(1, len(images)))
            self.sb_paste_start_row.setValue(min(start_row + filled_count + 1, len(images)))
        self.table.setCurrentCell(next_row_0based, 5)

        extra_cnt = max(0, len(prompts) - filled_count)
        extra_note = f"\n• 超出任务总行数的 {extra_cnt} 行已自动忽略" if extra_cnt > 0 else ""
        next_hint = (
            f"\n• 下一次粘贴起始行已自动推进至：第 {start_row + filled_count + 1} 行"
            if (start_row + filled_count) < len(images)
            else "\n• 已粘贴至最后一行"
        )
        QMessageBox.information(
            self,
            "表格提示词粘贴成功",
            f"✅ 已成功粘贴 {filled_count} 行提示词！\n\n"
            f"• 填充范围：第 {actual_start_1based} 行 ～ 第 {actual_end_1based} 行"
            f"{extra_note}"
            f"{next_hint}"
        )

    def _on_table_paste_shortcut(self):
        """Handle Ctrl+V on the table to paste multi-row prompts starting from current selected row."""
        if not self.current_project:
            return
        cur_row = self.table.currentRow()
        if cur_row < 0:
            cur_row = (self.sb_paste_start_row.value() - 1) if hasattr(self, "sb_paste_start_row") else 0
        self.paste_prompts_from_clipboard(start_row=max(0, cur_row))

    def on_table_context_menu(self, pos):
        """Right-click context menu on the batch table for multi-row prompt pasting from any starting row."""
        if not self.current_project:
            return
        item = self.table.itemAt(pos)
        clicked_row = item.row() if item else max(0, self.table.currentRow())
        if hasattr(self, "sb_paste_start_row") and clicked_row >= 0:
            self.sb_paste_start_row.setValue(clicked_row + 1)

        menu = QMenu(self)
        act_paste_from_cur = menu.addAction(f"📋 从第 {clicked_row + 1} 行开始粘贴表格提示词 (Ctrl+V)")
        act_paste_from_top = None
        if clicked_row > 0:
            act_paste_from_top = menu.addAction("📋 从第 1 行开始粘贴表格提示词")
        menu.addSeparator()
        act_edit_row_dur = menu.addAction(f"⏱️ 修改第 {clicked_row + 1} 行时长...")
        act_edit_row_model = menu.addAction(f"🤖 修改第 {clicked_row + 1} 行模型...")
        act_edit_row_dl = menu.addAction(f"💾 修改第 {clicked_row + 1} 行下载路径...")
        menu.addSeparator()
        act_clear_cur_prompt = menu.addAction(f"🧹 清空第 {clicked_row + 1} 行提示词")
        act_reset_all = menu.addAction("🔄 将全部行恢复为「跟随整体预设」")

        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen == act_paste_from_cur:
            self.paste_prompts_from_clipboard(start_row=clicked_row)
        elif act_paste_from_top and chosen == act_paste_from_top:
            self.paste_prompts_from_clipboard(start_row=0)
        elif chosen == act_edit_row_dur:
            images = self.current_project.get("images", [])
            if 0 <= clicked_row < len(images):
                cur_d = int(images[clicked_row].get("duration", self.current_project.get("duration", 8)) or 8)
                val, ok = QInputDialog.getInt(self, "修改单行时长", f"第 {clicked_row + 1} 行时长（秒，3~15）：", cur_d, 3, 15, 1)
                if ok:
                    images[clicked_row]["duration"] = val
                    self.model.save_project(self.current_project)
                    self.render_table()
        elif chosen == act_edit_row_model:
            images = self.current_project.get("images", [])
            if 0 <= clicked_row < len(images):
                from models.config_manager import ConfigManager
                opts = ["（跟随当前任务整体模型）"] + [f"{c} | {lbl}" for c, lbl in ConfigManager.SUPPORTED_VIDEO_MODELS]
                cur_m = str(images[clicked_row].get("model") or "").strip()
                cur_idx = 0
                for idx_o, (c, _lbl) in enumerate(ConfigManager.SUPPORTED_VIDEO_MODELS, start=1):
                    if c == cur_m:
                        cur_idx = idx_o
                        break
                picked, ok = QInputDialog.getItem(self, "修改单行模型", f"第 {clicked_row + 1} 行视频模型：", opts, cur_idx, False)
                if ok:
                    if picked.startswith("（跟随"):
                        images[clicked_row].pop("model", None)
                    else:
                        images[clicked_row]["model"] = picked.split(" | ", 1)[0].strip()
                    self.model.save_project(self.current_project)
                    self.render_table()
        elif chosen == act_edit_row_dl:
            images = self.current_project.get("images", [])
            if 0 <= clicked_row < len(images):
                cur_dl = str(images[clicked_row].get("download_path") or "").strip()
                txt, ok = QInputDialog.getText(
                    self,
                    "修改单行下载路径",
                    f"第 {clicked_row + 1} 行自定义下载路径（支持完整 .mp4 文件路径或目录路径；留空则跟随统一设置「批量生成目录」）：",
                    text=cur_dl,
                )
                if ok:
                    clean_dl = txt.strip()
                    if clean_dl:
                        images[clicked_row]["download_path"] = clean_dl
                    else:
                        images[clicked_row].pop("download_path", None)
                    self.model.save_project(self.current_project)
                    self.render_table()
        elif chosen == act_clear_cur_prompt:
            images = self.current_project.get("images", [])
            if 0 <= clicked_row < len(images):
                images[clicked_row]["prompt"] = ""
                self._is_rendering_table = True
                prompt_item = self.table.item(clicked_row, 5)
                if prompt_item:
                    prompt_item.setText("")
                self._is_rendering_table = False
                self.model.save_project(self.current_project)
        elif chosen == act_reset_all:
            self.reset_all_row_templates_to_global()

    def _find_batch_template_by_id(self, tpl_id):
        for t in self._get_batch_templates_list():
            if t.get("id") == tpl_id:
                return t
        return None

    def _row_preset_items(self):
        """Items for the per-row preset dropdown (built only when the user clicks the cell)."""
        items = [("🔗 跟随整体预设", "")]
        for t in self._get_batch_templates_list():
            cat = (t.get("category") or "").strip()
            label = f"📌 [{cat}] {t.get('name', '未命名')}" if cat else f"📌 {t.get('name', '未命名')}"
            items.append((label, t.get("id", "")))
        return items

    def _set_preset_item(self, item, tpl):
        """Show the preset name in the cell, highlighting rows with a custom preset."""
        from PyQt6.QtGui import QColor, QFont
        if tpl:
            cat = (tpl.get("category") or "").strip()
            item.setText((f"📌 [{cat}] {tpl.get('name', '未命名')}" if cat else f"📌 {tpl.get('name', '未命名')}") + " ▾")
            item.setData(Qt.ItemDataRole.UserRole, tpl.get("id", ""))
            item.setForeground(QColor("#E65100"))
            f = QFont()
            f.setBold(True)
            item.setFont(f)
        else:
            item.setText("🔗 跟随整体预设 ▾")
            item.setData(Qt.ItemDataRole.UserRole, "")
            item.setData(Qt.ItemDataRole.ForegroundRole, None)
            item.setFont(QFont())
        item.setToolTip("单击选择该单条任务的独立描述词预设（默认跟随整体预设）")

    def _on_row_preset_committed(self, row: int, tpl_id: str):
        self.on_row_template_changed(row, tpl_id)

    def _on_row_action_clicked(self, row: int, which: int):
        if not self.current_project:
            return
        images = self.current_project.get("images", [])
        if not (0 <= row < len(images)):
            return
        if which == 0:
            QGuiApplication.clipboard().setText(images[row].get("prompt", ""))
            QToolTip.showText(QCursor.pos(), "已复制提示词", self.table)
        elif which == 1:
            QGuiApplication.clipboard().setText(images[row].get("path", ""))
            QToolTip.showText(QCursor.pos(), "已复制图片路径", self.table)
        elif which == 2:
            self.export_single_json(row)

    def on_row_template_changed(self, row: int, row_tpl_id: str):
        """Handle changing a single row's individual template preset."""
        if self._is_rendering_table or not self.current_project:
            return
        images = self.current_project.get("images", [])
        if row < 0 or row >= len(images):
            return

        row_tpl_id = row_tpl_id or ""
        images[row]["template_id"] = row_tpl_id
        if row_tpl_id:
            new_prompt = self._get_template_content_by_id(row_tpl_id)
        else:
            global_tpl_id = self.cb_template.currentData() or self.current_project.get("template_id", "")
            new_prompt = self._get_template_content_by_id(global_tpl_id)

        images[row]["prompt"] = new_prompt

        # Update cells in place without rebuilding the table
        self._is_rendering_table = True
        try:
            preset_item = self.table.item(row, 4)
            if preset_item is not None:
                self._set_preset_item(preset_item, self._find_batch_template_by_id(row_tpl_id) if row_tpl_id else None)
            prompt_item = self.table.item(row, 5)
            if prompt_item:
                prompt_item.setText(new_prompt)
            else:
                self.table.setItem(row, 5, QTableWidgetItem(new_prompt))
        finally:
            self._is_rendering_table = False

        self.model.save_project(self.current_project)

    def on_table_item_changed(self, item: QTableWidgetItem):
        """Persist manual edits to the Prompt column (col 5) immediately."""
        if self._is_rendering_table or not self.current_project:
            return
        row = item.row()
        col = item.column()
        images = self.current_project.get("images", [])
        if col == 5 and 0 <= row < len(images):
            images[row]["prompt"] = item.text()
            self.model.save_project(self.current_project)

    def _selected_duration_seconds(self) -> int:
        d_val = self.cb_duration.currentData()
        if d_val is not None:
            try:
                return int(d_val)
            except (TypeError, ValueError):
                pass
        raw_txt = self.cb_duration.currentText().split("(", 1)[0].replace("秒", "").strip()
        try:
            return int(raw_txt)
        except ValueError:
            return 8

    def on_duration_changed(self):
        """Update duration in-place without rebuilding the entire table or recalculating batches."""
        if not self.current_project:
            return
        new_dur = self._selected_duration_seconds()
        self.current_project["duration"] = new_dur
        dur_str = f"{new_dur}秒"
        images = self.current_project.get("images", [])
        self._is_rendering_table = True
        try:
            for i, img in enumerate(images):
                img["duration"] = new_dur
                if i < self.table.rowCount():
                    item = self.table.item(i, 3)
                    if item is not None:
                        item.setText(dur_str)
        finally:
            self._is_rendering_table = False
        self.model.save_project(self.current_project)

    def _get_project_model(self, project=None) -> str:
        from models.config_manager import ConfigManager
        p = project if project is not None else self.current_project
        raw = (p or {}).get("model") if p else None
        if raw:
            return ConfigManager.normalize_video_model(raw)
        cm = getattr(self.main_window, "config_manager", None) if self.main_window else None
        fallback = getattr(cm, "default_video_model", ConfigManager.DEFAULT_VIDEO_MODEL) if cm else ConfigManager.DEFAULT_VIDEO_MODEL
        return ConfigManager.normalize_video_model(fallback)

    def _get_batch_output_roots(self) -> tuple[str, str]:
        cm = getattr(self.main_window, "config_manager", None) if self.main_window else None
        batch_dir = str(getattr(cm, "batch_generate_dir", "") or "").strip() if cm else ""
        base_path = ""
        if self.main_window and hasattr(self.main_window, "storage_manager") and self.main_window.storage_manager:
            bp = self.main_window.storage_manager.get_base_path()
            base_path = str(bp) if bp else ""
        return batch_dir, base_path

    def _get_batch_browser_download_dir(self) -> str:
        cm = getattr(self.main_window, "config_manager", None) if self.main_window else None
        return str(getattr(cm, "batch_browser_download_dir", "") or "").strip() if cm else ""

    def _resolve_item_download_path(self, img: dict, index: int = 0, project=None) -> Path:
        p = project if project is not None else self.current_project
        batch_dir, base_path = self._get_batch_output_roots()
        return self.model.resolve_item_download_path(
            p or {},
            img or {},
            batch_generate_dir=batch_dir,
            fallback_base_path=base_path,
            index=index,
        )

    def _build_project_video_lookup(self, project=None) -> dict[str, Path]:
        """Pre-scans candidate video output folders ONCE per render pass (O(1) lookup per row)."""
        p = project if project is not None else self.current_project
        if not p:
            return {}
        batch_dir, base_path = self._get_batch_output_roots()
        browser_dl_dir = self._get_batch_browser_download_dir()
        project_name = str((p or {}).get("name") or "批量任务").strip() or "批量任务"
        san_name = self.model.sanitize_flow_folder_name(project_name)
        flow_src = self.model.resolve_flow_source_root(browser_dl_dir)

        candidate_dirs: list[Path] = []
        seen_dirs: set[str] = set()

        def _add_dir(d: Path) -> None:
            try:
                key = os.path.normcase(str(d))
            except Exception:
                return
            if key in seen_dirs:
                return
            seen_dirs.add(key)
            if d.is_dir():
                candidate_dirs.append(d)

        # Primary output directory first (sample from row 0 if available)
        imgs = (p or {}).get("images") or []
        if imgs:
            try:
                primary_dl = self._resolve_item_download_path(imgs[0], index=0, project=p)
                _add_dir(primary_dl.parent)
            except Exception:
                pass
        for folder_name in (project_name, san_name):
            _add_dir(flow_src / folder_name)
            if base_path:
                _add_dir(Path(base_path) / "Flow" / folder_name)
            _add_dir(Path.home() / "Downloads" / "Flow" / folder_name)

        lookup: dict[str, Path] = {}
        for d in candidate_dirs:
            try:
                with os.scandir(d) as it:
                    for entry in it:
                        nm = entry.name
                        if not nm.lower().endswith(".mp4"):
                            continue
                        nm_low = nm.lower()
                        if nm_low in lookup:
                            continue
                        try:
                            if entry.is_file() and entry.stat().st_size > 0:
                                lookup[nm_low] = Path(entry.path)
                        except OSError:
                            pass
            except OSError:
                pass
        return lookup

    def _is_item_video_done(
        self,
        img: dict,
        index: int = 0,
        project=None,
        *,
        prelisted_videos: dict[str, Path] | None = None,
    ) -> tuple[bool, Path]:
        p = project if project is not None else self.current_project
        dl_path = self._resolve_item_download_path(img, index=index, project=p)
        if prelisted_videos is not None:
            stem = Path(str((img or {}).get("path") or "")).stem or f"task_{index + 1}"
            hit = prelisted_videos.get(dl_path.name.lower()) or prelisted_videos.get(f"{stem}.mp4".lower())
            if hit is not None:
                return True, hit
            return False, dl_path
        if dl_path.exists() and dl_path.stat().st_size > 0:
            return True, dl_path
        # Compatibility check: configured browser download Flow/<project_name>/ & legacy Downloads/Flow
        _batch_dir, base_path = self._get_batch_output_roots()
        browser_dl_dir = self._get_batch_browser_download_dir()
        project_name = str((p or {}).get("name") or "批量任务").strip() or "批量任务"
        san_name = self.model.sanitize_flow_folder_name(project_name)
        stem = Path(str((img or {}).get("path") or "")).stem or f"task_{index + 1}"
        legacy_roots = []
        flow_src = self.model.resolve_flow_source_root(browser_dl_dir)
        for folder_name in (project_name, san_name):
            legacy_roots.append(flow_src / folder_name / f"{stem}.mp4")
            if base_path:
                legacy_roots.append(Path(base_path) / "Flow" / folder_name / f"{stem}.mp4")
            legacy_roots.append(Path.home() / "Downloads" / "Flow" / folder_name / f"{stem}.mp4")
        for cand in legacy_roots:
            try:
                if cand != dl_path and cand.exists() and cand.stat().st_size > 0:
                    return True, cand
            except OSError:
                pass
        return False, dl_path

    def _refresh_duration_choices_for_model(self, model_id: str, preferred_dur: int | None = None):
        """Syncs cb_duration options with the selected model (Veo 3.1 Lite: 4/6/8s; Omni 1.2: 3~15s)."""
        from models.config_manager import ConfigManager
        if preferred_dur is None:
            preferred_dur = self._selected_duration_seconds()
        is_free = ConfigManager.is_free_video_model(model_id)
        is_lite_fixed = ConfigManager.is_veo_3_1_lite_fixed_model(model_id)
        is_lite_ultra = ConfigManager.is_veo_3_1_lite_ultra_model(model_id)
        durs = ConfigManager.supported_durations_for_model(model_id)
        snapped = ConfigManager.snap_duration_for_model(preferred_dur, model_id)
        self.cb_duration.blockSignals(True)
        self.cb_duration.clear()
        for sec in durs:
            if is_free:
                lbl = f"{sec}秒 (0分)"
            elif is_lite_fixed:
                lbl = f"{sec}秒 (固定·10分)"
            elif is_lite_ultra:
                lbl = f"{sec}秒 (5分)"
            else:
                lbl = f"{sec}秒" if sec <= 10 else f"{sec}秒 ({30 + (sec - 10) * 6}分)"
            self.cb_duration.addItem(lbl, sec)
        idx = self.cb_duration.findData(snapped)
        self.cb_duration.setCurrentIndex(idx if idx >= 0 else 0)
        if is_free:
            self.cb_duration.setToolTip("Veo 3.1 - Lite [Lower Priority] 仅支持 4 / 6 / 8 秒（Ultra 免费 · 0 积分）")
        elif is_lite_fixed:
            self.cb_duration.setToolTip("普通号 Veo 3.1 - Lite 不可选时长（固定 8 秒），固定消耗 10 积分（单号 50 积分可分配 5 任务）")
        elif is_lite_ultra:
            self.cb_duration.setToolTip("Ultra号 Veo 3.1 - Lite 支持 4 / 6 / 8 秒，统一固定消耗 5 积分（单号 50 积分可分配 10 任务）")
        else:
            self.cb_duration.setToolTip(
                "Omni 1.2 支持 3~15 秒（720p: 3~10s 3分/秒，11~15s +6分/秒，免费号50分最高13s/48分；"
                "360p: 3~10s 1分/秒，11~15s 12/14/16/18/20分）"
            )
        self.cb_duration.blockSignals(False)
        return snapped

    def on_model_changed(self):
        if not self.current_project:
            return
        from models.config_manager import ConfigManager
        new_model = ConfigManager.normalize_video_model(self.cb_model.currentData() or ConfigManager.DEFAULT_VIDEO_MODEL)
        self.current_project["model"] = new_model
        cur_dur = int(self.current_project.get("duration", 8) or 8)
        snapped_dur = self._refresh_duration_choices_for_model(new_model, preferred_dur=cur_dur)
        if snapped_dur != cur_dur or ConfigManager.is_veo_3_1_lite_model(new_model):
            self.current_project["duration"] = snapped_dur
            for img in self.current_project.get("images", []):
                img["duration"] = ConfigManager.snap_duration_for_model(img.get("duration", snapped_dur), new_model)
        self.model.save_project(self.current_project)
        row = self.list_projects.currentRow()
        it = self.list_projects.item(row) if row >= 0 else None
        if it is not None:
            it.setText(self._project_list_label(self.current_project))
        self.render_table()

    def _get_project_aspect(self, project=None):
        """Per-task aspect ratio; legacy tasks without one fall back to the old global batch setting, then 9:16."""
        p = project if project is not None else self.current_project
        val = (p or {}).get("aspect_ratio") if p else None
        if val:
            return val
        cm = getattr(self.main_window, "config_manager", None) if self.main_window else None
        return getattr(cm, "batch_default_aspect_ratio", None) or "9:16"

    def on_aspect_changed(self):
        if not self.current_project:
            return
        self.current_project["aspect_ratio"] = self.cb_aspect.currentData() or "9:16"
        self.model.save_project(self.current_project)
        row = self.list_projects.currentRow()
        it = self.list_projects.item(row) if row >= 0 else None
        if it is not None:
            it.setText(self._project_list_label(self.current_project))

    def refresh_voice_list(self):
        if not hasattr(self, "cb_voice"):
            return
        cm = getattr(self.main_window, "config_manager", None) if self.main_window else None
        if cm and hasattr(cm, "get_flow_voices"):
            voices = cm.get_flow_voices()
        else:
            from models.config_manager import ConfigManager
            voices = [{"name": n, "desc": d, "style": "", "custom": False} for n, d in ConfigManager.DEFAULT_FLOW_VOICES]
        cur_voice = str((self.current_project or {}).get("voice_name") or "").strip()
        self.cb_voice.blockSignals(True)
        self.cb_voice.clear()
        self.cb_voice.addItem("不指定", "")
        seen = set()
        for v in voices:
            vn = v["name"]
            seen.add(vn.lower())
            lbl = f"⭐ {vn}" if v.get("custom") else f"{vn} ({v['desc']})" if v.get("desc") else vn
            self.cb_voice.addItem(lbl, vn)
        if cur_voice and cur_voice.lower() not in seen:
            self.cb_voice.addItem(f"⭐ {cur_voice}", cur_voice)
        idx = self.cb_voice.findData(cur_voice) if cur_voice else 0
        if idx < 0 and cur_voice:
            for i in range(self.cb_voice.count()):
                if str(self.cb_voice.itemData(i) or "").lower() == cur_voice.lower():
                    idx = i
                    break
        self.cb_voice.setCurrentIndex(idx if idx >= 0 else 0)
        self.cb_voice.blockSignals(False)

    def on_voice_changed(self):
        if not self.current_project or not hasattr(self, "cb_voice"):
            return
        voice_name = str(self.cb_voice.currentData() or "").strip()
        self.current_project["voice_name"] = voice_name
        if voice_name:
            cm = getattr(self.main_window, "config_manager", None) if self.main_window else None
            if cm and hasattr(cm, "get_flow_voices"):
                for v in cm.get_flow_voices():
                    if v["name"].lower() == voice_name.lower() and v.get("style"):
                        self.current_project["voice_style"] = v["style"]
                        break
        else:
            self.current_project["voice_style"] = ""
        self.model.save_project(self.current_project)

    def open_voice_manager_dialog(self):
        from views.flow_voice_manager_dialog import FlowVoiceManagerDialog
        cm = getattr(self.main_window, "config_manager", None) if self.main_window else None
        cur_voice = str((self.current_project or {}).get("voice_name") or "").strip()
        dlg = FlowVoiceManagerDialog(cm, current_voice=cur_voice, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and self.current_project and dlg.selected_voice_name:
            self.current_project["voice_name"] = dlg.selected_voice_name
            if dlg.selected_voice_style:
                self.current_project["voice_style"] = dlg.selected_voice_style
            self.model.save_project(self.current_project)
        self.refresh_voice_list()

    def refresh_resolution_control(self):
        if not hasattr(self, "cb_resolution"):
            return
        from models.config_manager import ConfigManager
        cm = getattr(self.main_window, "config_manager", None) if self.main_window else None
        g_pol = getattr(cm, "default_video_resolution", ConfigManager.DEFAULT_VIDEO_RESOLUTION) if cm else ConfigManager.DEFAULT_VIDEO_RESOLUTION
        g_n = getattr(cm, "default_head_720p_count", ConfigManager.DEFAULT_HEAD_720P_COUNT) if cm else ConfigManager.DEFAULT_HEAD_720P_COUNT
        g_desc = ConfigManager.describe_resolution_policy(g_pol, g_n)

        cur_res = ConfigManager.normalize_video_resolution(
            (self.current_project or {}).get("resolution", ""),
            allow_empty=True,
            allow_head_rule=True,
            default="",
        )
        cur_n = ConfigManager._clamp_int(
            (self.current_project or {}).get("head_720p_count", g_n),
            0,
            100,
            ConfigManager.DEFAULT_HEAD_720P_COUNT,
        )
        self.cb_resolution.blockSignals(True)
        self.cb_resolution.setItemText(0, f"跟随全局 ({g_desc})")
        idx = self.cb_resolution.findData(cur_res)
        self.cb_resolution.setCurrentIndex(idx if idx >= 0 else 0)
        self.cb_resolution.blockSignals(False)
        if hasattr(self, "sb_head_720p"):
            self.sb_head_720p.blockSignals(True)
            self.sb_head_720p.setValue(cur_n)
            self.sb_head_720p.setVisible(cur_res == "head_720p")
            self.sb_head_720p.blockSignals(False)

    def on_resolution_changed(self):
        if not self.current_project or not hasattr(self, "cb_resolution"):
            return
        from models.config_manager import ConfigManager
        pol = ConfigManager.normalize_video_resolution(
            self.cb_resolution.currentData(),
            allow_empty=True,
            allow_head_rule=True,
            default="",
        )
        self.current_project["resolution"] = pol
        if hasattr(self, "sb_head_720p"):
            self.sb_head_720p.setVisible(pol == "head_720p")
            if pol == "head_720p":
                self.current_project["head_720p_count"] = int(self.sb_head_720p.value())
        self.model.save_project(self.current_project)
        self.render_table()

    def on_head_720p_changed(self, value: int):
        if not self.current_project:
            return
        self.current_project["head_720p_count"] = max(0, min(100, int(value)))
        self.model.save_project(self.current_project)
        self.render_table()

    def on_points_limit_changed(self, value: int):
        """Lightweight in-memory update when points spinbox value changes; zero table rebuild or disk I/O."""
        if not self.current_project:
            return
        self.current_project["points_cost"] = int(value)

    def on_points_editing_finished(self):
        """Persist points_cost once user finishes editing the spinbox."""
        if not self.current_project:
            return
        self.current_project["points_cost"] = self.sb_points.value()
        self.model.save_project(self.current_project)

    def _sync_ui_to_current_project(self):
        """Sync all top-bar settings and table row presets/prompts into self.current_project."""
        if not self.current_project:
            return
        from models.config_manager import ConfigManager
        new_dur = self._selected_duration_seconds()
        self.current_project["duration"] = new_dur
        self.current_project["points_cost"] = self.sb_points.value()
        self.current_project["template_id"] = self.cb_template.currentData() or ""
        self.current_project["aspect_ratio"] = self.cb_aspect.currentData() or "9:16"
        if hasattr(self, "cb_model"):
            self.current_project["model"] = ConfigManager.normalize_video_model(
                self.cb_model.currentData() or ConfigManager.DEFAULT_VIDEO_MODEL
            )
        if hasattr(self, "cb_voice"):
            self.current_project["voice_name"] = str(self.cb_voice.currentData() or "").strip()
        if hasattr(self, "cb_resolution"):
            self.current_project["resolution"] = ConfigManager.normalize_video_resolution(
                self.cb_resolution.currentData(),
                allow_empty=True,
                allow_head_rule=True,
                default="",
            )
        if hasattr(self, "sb_head_720p"):
            self.current_project["head_720p_count"] = int(self.sb_head_720p.value())

        images = self.current_project.get("images", [])
        for i, img in enumerate(images):
            if not img.get("duration"):
                img["duration"] = new_dur
            if i < self.table.rowCount():
                preset_item = self.table.item(i, 4)
                if preset_item is not None:
                    img["template_id"] = preset_item.data(Qt.ItemDataRole.UserRole) or ""
                prompt_item = self.table.item(i, 5)
                if prompt_item is not None:
                    img["prompt"] = prompt_item.text()

    def save_current_project(self):
        if not self.current_project: return
        self._sync_ui_to_current_project()
        self.model.save_project(self.current_project)
        self.render_table()

    def save_all_settings_manual(self):
        """Explicit 'Save Settings' button handler with visual feedback."""
        if not self.current_project:
            QMessageBox.warning(self, "提示", "请先在左侧选择或导入一个批量任务。")
            return
        self._sync_ui_to_current_project()
        self.model.save_project(self.current_project)
        custom_count = sum(1 for img in self.current_project.get("images", []) if img.get("template_id"))
        total_count = len(self.current_project.get("images", []))
        QMessageBox.information(
            self,
            "保存成功",
            f"✅ 当前批量任务设置已成功保存！\n\n"
            f"• 总图片任务数：{total_count} 条\n"
            f"• 单独指定预设：{custom_count} 条\n"
            f"• 跟随整体预设：{total_count - custom_count} 条"
        )

    def export_batch_json(self):
        if not self.current_project: return
        self._sync_ui_to_current_project()
        self.model.save_project(self.current_project)
        
        images = self.current_project["images"]
        if not images:
            QMessageBox.warning(self, "提示", "没有可导出的任务。")
            return
            
        # Format tasks for batch dialog
        all_tasks = []
        skipped_count = 0
        
        cm = getattr(self.main_window, "config_manager", None) if self.main_window else None
        if cm:
            cm.load()
        from models.config_manager import ConfigManager
        default_mode = getattr(cm, "default_generation_mode", "VIDEO_FRAMES") if cm else "VIDEO_FRAMES"
        project_model = self._get_project_model()
        batch_aspect = self._get_project_aspect()
        task_interval = getattr(cm, "task_interval", 5) if cm else 5
        
        project_voice = str(self.current_project.get("voice_name") or "").strip()
        project_voice_style = str(self.current_project.get("voice_style") or "").strip()
        eff_mode = "VIDEO_REFERENCES" if project_voice else default_mode

        for idx, img in enumerate(images):
            raw_img = str(img.get("path", "") or "").strip()
            image_path = Path(raw_img) if raw_img else Path(f"task_{idx + 1}.png")
            is_done, download_path_obj = self._is_item_video_done(img, index=idx)
            if is_done:
                skipped_count += 1
                continue
            item_model = self.model.resolve_item_model(self.current_project, img, default_model=project_model)
            item_res = self.model.resolve_item_resolution(self.current_project, img, index=idx, config_manager=cm)
            resolved_dl = str(download_path_obj.resolve())
            task_dict = {
                "_original_index": idx,
                "index": idx + 1,
                "prompt": img.get("prompt", ""),
                "single_prompt": True,
                "image_name": image_path.name,
                "local_image_path": str(image_path.resolve()) if raw_img else "",
                "duration": ConfigManager.snap_duration_for_model(img.get("duration", self.current_project.get("duration", 8)), item_model),
                "mode": eff_mode,
                "model": item_model,
                "resolution": ConfigManager.to_flow_resolution_code(item_res),
                "_resolution_label": item_res,
                "interval": task_interval,
                "aspect_ratio": batch_aspect,
                "download_path": resolved_dl,
                "target_video_path": resolved_dl,
            }
            if project_voice:
                task_dict["voice_name"] = project_voice
                if project_voice_style:
                    task_dict["voice_style"] = project_voice_style
            all_tasks.append(task_dict)
            
        if not all_tasks:
            if skipped_count > 0:
                QMessageBox.information(self, "提示", f"该任务中的 {skipped_count} 个视频已全部生成成功，无需再次分配！")
            else:
                QMessageBox.warning(self, "提示", "没有可导出的任务。")
            return
            
        # Partition tasks using 0/1 Knapsack optimal subset packing (0-point free models chunked cleanly)
        batches = []
        max_batch_points = self.sb_points.value()
        
        class MockCM:
            def __init__(self, pts, real_cm=None, aspect_override="9:16", model_override=None):
                self._real_cm = real_cm
                self.max_batch_points = pts
                self.default_generation_mode = getattr(real_cm, "default_generation_mode", "VIDEO_FRAMES") if real_cm else "VIDEO_FRAMES"
                self.default_aspect_ratio = aspect_override
                self.batch_default_aspect_ratio = aspect_override
                self.default_video_model = model_override or (
                    getattr(real_cm, "default_video_model", ConfigManager.DEFAULT_VIDEO_MODEL) if real_cm else ConfigManager.DEFAULT_VIDEO_MODEL
                )
                self.task_interval = getattr(real_cm, "task_interval", 5) if real_cm else 5
            def get_points_for_duration(self, dur, model=None, resolution=None):
                eff_m = model or self.default_video_model
                if ConfigManager.is_free_video_model(eff_m):
                    return 0
                if self._real_cm and hasattr(self._real_cm, "get_points_for_duration"):
                    return self._real_cm.get_points_for_duration(dur, model=eff_m, resolution=resolution)
                if ConfigManager.is_veo_3_1_lite_ultra_model(eff_m):
                    return 5
                if ConfigManager.is_veo_3_1_lite_model(eff_m):
                    return 10
                return ConfigManager.omni_1_2_points_for_duration(dur, resolution=resolution)
                
        cm_mock = MockCM(max_batch_points, cm, batch_aspect, model_override=project_model)
        
        def get_task_points(task):
            return cm_mock.get_points_for_duration(
                task.get("duration", 8),
                model=task.get("model"),
                resolution=task.get("resolution") or task.get("_resolution_label"),
            )

        from services.batch_planner import pack_optimal_subset
        paid_tasks = [t for t in all_tasks if get_task_points(t) > 0]
        free_tasks = [t for t in all_tasks if get_task_points(t) <= 0]

        remaining = list(paid_tasks)
        while remaining:
            picked = pack_optimal_subset(
                remaining,
                get_task_points,
                max_batch_points,
                order_key_fn=lambda t: t["_original_index"],
            )
            if not picked:
                remaining.sort(key=lambda t: (-get_task_points(t), t["_original_index"]))
                picked = [remaining[0]]
            picked_ids = {id(t) for t in picked}
            remaining = [t for t in remaining if id(t) not in picked_ids]
            batches.append(picked)

        if free_tasks:
            max_sub = int(getattr(cm, "max_subtasks_per_batch", 0) or 0) if cm else 0
            free_chunk_size = max_sub if max_sub > 0 else 10
            for start_i in range(0, len(free_tasks), free_chunk_size):
                batches.append(free_tasks[start_i:start_i + free_chunk_size])
                
        # Sort back to original chronological index for clear display
        for batch in batches:
            batch.sort(key=lambda t: t["_original_index"])
        batches.sort(key=lambda b: b[0]["_original_index"] if b else 0)
            
        # Open the standard batch dialog
        dialog = BatchExportDialog(self, batches, cm_mock, skipped_count=skipped_count)
        # Override the dialog title/label to reflect the current batch points
        dialog.setWindowTitle(f"分批生成与多浏览器调度 (最高{max_batch_points}积分/批)")
        dialog.exec()

    def change_row_color(self, row, copied=True):
        from services.theme_manager import ThemeManager
        if copied:
            bg_color, text_color = ThemeManager.get_copied_row_colors()
        
        for col in range(self.table.columnCount()):
            item = self.table.item(row, col)
            if item:
                if copied:
                    item.setBackground(bg_color)
                    item.setForeground(text_color)
                else:
                    item.setData(Qt.ItemDataRole.BackgroundRole, None)
                    item.setData(Qt.ItemDataRole.ForegroundRole, None)

    def _get_thumbnail_pixmap(self, path_str: str, max_w: int = 104, max_h: int = 66):
        """Load and cache a smooth thumbnail QPixmap via shared L1/L2 thumb_cache."""
        if not path_str:
            return None
        try:
            from services.thumb_cache import load_scaled_pixmap_cached
            thumb = load_scaled_pixmap_cached(path_str, max_w=max_w, max_h=max_h)
            if not thumb.isNull():
                return thumb
            if not os.path.exists(path_str):
                return None
            # Fallback via Pillow for special WebP/EXIF formats
            from PIL import Image, ImageOps
            from PyQt6.QtGui import QImage
            with Image.open(path_str) as pil_img:
                pil_img = ImageOps.exif_transpose(pil_img)
                pil_img.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
                pil_img = pil_img.convert("RGBA")
                data = pil_img.tobytes("raw", "RGBA")
                qimg = QImage(data, pil_img.width, pil_img.height, QImage.Format.Format_RGBA8888).copy()
                pix = QPixmap.fromImage(qimg)
            if not pix.isNull():
                return pix
        except Exception as e:
            logger.debug(f"Failed to load thumbnail for {path_str}: {e}")
        return None

    def on_table_cell_double_clicked(self, row: int, col: int):
        """Double-clicking image preview or image name opens large image preview."""
        if not self.current_project:
            return
        images = self.current_project.get("images", [])
        if 0 <= row < len(images) and col in (1, 2):
            self._show_large_image_preview(images[row].get("path", ""), row + 1)

    def _show_large_image_preview(self, path_str: str, index_num: int = 1):
        """Pop up a high-resolution preview dialog for the selected image."""
        if not path_str or not os.path.exists(path_str):
            QMessageBox.warning(self, "文件不存在", f"找不到图片文件：\n{path_str}")
            return

        dlg = QDialog(self)
        img_name = os.path.basename(path_str)
        dlg.setWindowTitle(f"🖼️ 图片预览 - #{index_num} {img_name}")
        dlg.resize(760, 620)
        dlg.setStyleSheet("""
            QDialog { background-color: #FAF6F0; }
            QLabel { color: #5D4037; font-size: 13px; font-weight: bold; }
            QPushButton { background-color: #E0A96D; color: white; border: none; border-radius: 4px; padding: 6px 14px; font-weight: bold; }
            QPushButton:hover { background-color: #D2904C; }
        """)
        v_layout = QVBoxLayout(dlg)

        pix = QPixmap(path_str)
        info_text = f"📄 文件名: {img_name}"
        if not pix.isNull():
            info_text += f"    📐 分辨率: {pix.width()} × {pix.height()}"
        info_lbl = QLabel(info_text)
        v_layout.addWidget(info_lbl)

        img_lbl = QLabel()
        img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        img_lbl.setStyleSheet("background-color: #263238; border: 1px solid #D7CCC8; border-radius: 6px; padding: 8px;")
        if not pix.isNull():
            scaled_pix = pix.scaled(
                720, 490,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation
            )
            img_lbl.setPixmap(scaled_pix)
        else:
            img_lbl.setText("⚠️ 无法预览该图片格式")
            img_lbl.setStyleSheet("color: white; background-color: #263238; border-radius: 6px; padding: 20px;")
        v_layout.addWidget(img_lbl, stretch=1)

        btn_row = QHBoxLayout()
        btn_open_sys = QPushButton("🖼️ 用系统看图打开")
        btn_open_sys.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(path_str)))
        btn_open_dir = QPushButton("📂 打开所在文件夹")
        btn_open_dir.setStyleSheet("background-color: #8D6E63; color: white;")
        btn_open_dir.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path_str).parent))))
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(dlg.accept)

        btn_row.addWidget(btn_open_sys)
        btn_row.addWidget(btn_open_dir)
        btn_row.addStretch()
        btn_row.addWidget(btn_close)
        v_layout.addLayout(btn_row)

        dlg.exec()

    def render_table(self):
        if not self.current_project: return
        from views.table_delegates import bulk_table_update
        with bulk_table_update(self.table):
            self._render_table_impl()

    def _render_table_impl(self):
        if not self.current_project: return
        self._is_rendering_table = True
        try:
            images = self.current_project["images"]
            self.table.setRowCount(len(images))
            
            project_model = self._get_project_model()
            self.table.setUpdatesEnabled(False)
            from models.config_manager import ConfigManager as _CMBatchTbl
            cm_render = getattr(self.main_window, "config_manager", None) if self.main_window else None
            prelisted_videos = self._build_project_video_lookup(self.current_project)
            pending_cnt = 0
            pending_pts = 0
            total_pts = 0
            c720_pend = 0
            c360_pend = 0

            for i, img in enumerate(images):
                raw_path = img.get("path", "")
                image_path = Path(raw_path) if raw_path else Path(f"task_{i + 1}.png")
                name = image_path.name
                row_dur = int(img.get("duration", self.current_project.get("duration", 8)) or 8)
                item_model = self.model.resolve_item_model(self.current_project, img, default_model=project_model)
                item_res = self.model.resolve_item_resolution(self.current_project, img, index=i, config_manager=cm_render)
                if cm_render and hasattr(cm_render, "get_points_for_duration"):
                    row_pts = int(cm_render.get_points_for_duration(row_dur, model=item_model, resolution=item_res))
                elif _CMBatchTbl.is_free_video_model(item_model):
                    row_pts = 0
                elif _CMBatchTbl.is_veo_3_1_lite_ultra_model(item_model):
                    row_pts = 5
                elif _CMBatchTbl.is_veo_3_1_lite_model(item_model):
                    row_pts = 10
                else:
                    row_pts = int(_CMBatchTbl.omni_1_2_points_for_duration(row_dur, resolution=item_res))
                is_done, resolved_dl = self._is_item_video_done(
                    img,
                    index=i,
                    prelisted_videos=prelisted_videos,
                )
                total_pts += row_pts
                if not is_done:
                    pending_cnt += 1
                    pending_pts += row_pts
                    if item_res == "360p":
                        c360_pend += 1
                    else:
                        c720_pend += 1
                dur = f"{row_dur}秒 · 360p · {row_pts}分" if item_res == "360p" else f"{row_dur}秒 · {row_pts}分"
                if img.get("model") and item_model != project_model:
                    m_short = "Ultra免费" if item_model == _CMBatchTbl.FREE_ULTRA_VIDEO_MODEL else item_model
                    dur = f"{dur}\n[{m_short}]"
                prompt = img.get("prompt", "")
                row_tpl_id = img.get("template_id", "")
                
                # Col 0: 序号
                idx_item = QTableWidgetItem(str(i + 1))
                idx_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                idx_item.setFlags(idx_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(i, 0, idx_item)

                # Col 1: 图片预览（由 ThumbnailDelegate 按需绘制，单击查看大图）
                thumb_item = QTableWidgetItem("")
                thumb_item.setData(Qt.ItemDataRole.UserRole, raw_path if os.path.exists(raw_path) else "")
                thumb_item.setToolTip(f"🔍 点击查看大图预览\n文件: {name}\n图片路径: {raw_path}\n模型: {item_model}\n下载路径: {resolved_dl}")
                thumb_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.table.setItem(i, 1, thumb_item)

                # Col 2: 图片名称
                name_item = QTableWidgetItem(name)
                name_item.setToolTip(f"双击查看大图\n图片路径: {raw_path}\n模型: {item_model}\n下载路径: {resolved_dl}")
                name_item.setFlags(name_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(i, 2, name_item)

                # Col 3: 时长 & 积分
                dur_item = QTableWidgetItem(dur)
                dur_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                dur_item.setToolTip(
                    f"时长: {row_dur}秒\n分辨率: {item_res}\n预计消耗: {row_pts} 积分\n模型: {item_model}\n右键可单独修改本行时长/模型/下载路径"
                )
                dur_item.setFlags(dur_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(i, 3, dur_item)

                # Col 4: 单独预设（平时只显示文字，单击时才弹出下拉框，由 ComboDelegate 处理）
                found_t = self._find_batch_template_by_id(row_tpl_id) if row_tpl_id else None
                if not found_t and (row_tpl_id or img.get("template_name")):
                    matched_t = self._find_batch_template(img.get("template_name") or row_tpl_id)
                    if matched_t:
                        row_tpl_id = matched_t.get("id", "")
                        img["template_id"] = row_tpl_id
                        found_t = matched_t
                preset_item = QTableWidgetItem("")
                preset_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable)
                self._set_preset_item(preset_item, found_t)
                self.table.setItem(i, 4, preset_item)

                # Col 5: 提示词 (Editable)
                prompt_item = QTableWidgetItem(prompt)
                prompt_item.setToolTip("双击可直接手动编辑此任务的提示词，修改后自动保存")
                self.table.setItem(i, 5, prompt_item)
                
                # Col 6: 操作（复制提示词 / 复制路径 / 导出JSON 三个按钮由 TableButtonDelegate 绘制）
                op_item = QTableWidgetItem("")
                op_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.table.setItem(i, 6, op_item)
                if is_done:
                    self.change_row_color(i, copied=True)
                else:
                    self.change_row_color(i, copied=False)
            if hasattr(self, "lbl_batch_points_summary"):
                if images:
                    res_part = ""
                    if c360_pend and c720_pend:
                        res_part = f"（720p×{c720_pend} + 360p×{c360_pend}）"
                    elif c360_pend:
                        res_part = "（全 360p）"
                    if pending_cnt == len(images):
                        self.lbl_batch_points_summary.setText(f"⚡ 共 {len(images)} 条 · 预计 {pending_pts} 积分{res_part}")
                    else:
                        self.lbl_batch_points_summary.setText(f"⚡ 待生成 {pending_cnt}/{len(images)} 条 · 预计 {pending_pts} 积分{res_part}")
                    self.lbl_batch_points_summary.setToolTip(
                        f"全部 {len(images)} 条总计: {total_pts} 积分\n"
                        f"待生成 {pending_cnt} 条预计: {pending_pts} 积分（720p: {c720_pend} / 360p: {c360_pend}）"
                    )
                    self.lbl_batch_points_summary.setVisible(True)
                else:
                    self.lbl_batch_points_summary.setText("")
                    self.lbl_batch_points_summary.setVisible(False)
        finally:
            self.table.setUpdatesEnabled(True)
            self._is_rendering_table = False

    def export_single_json(self, index):
        self._sync_ui_to_current_project()
        self.model.save_project(self.current_project)
        img = self.current_project["images"][index]
        raw_p = str(img.get("path", "") or "").strip()
        image_path = Path(raw_p) if raw_p else Path(f"task_{index + 1}.png")
        cm = getattr(self.main_window, "config_manager", None) if self.main_window else None
        if cm:
            cm.load()
        default_mode = getattr(cm, "default_generation_mode", "VIDEO_FRAMES") if cm else "VIDEO_FRAMES"
        project_model = self._get_project_model()
        item_model = self.model.resolve_item_model(self.current_project, img, default_model=project_model)
        batch_aspect = self._get_project_aspect()
        task_interval = getattr(cm, "task_interval", 5) if cm else 5
        resolved_img_path = str(image_path.resolve()) if raw_p else ""
        download_path = str(self._resolve_item_download_path(img, index=index).resolve())
        project_voice = str(self.current_project.get("voice_name") or "").strip()
        project_voice_style = str(self.current_project.get("voice_style") or "").strip()
        from models.config_manager import ConfigManager as _CMOne
        item_res = self.model.resolve_item_resolution(self.current_project, img, index=index, config_manager=cm)
        one_item = {
            "prompt": img.get("prompt", ""),
            "single_prompt": True,
            "image": image_path.name,
            "image_name": image_path.name,
            "local_image_path": resolved_img_path,
            "duration": _CMOne.snap_duration_for_model(img.get("duration", self.current_project.get("duration", 8)), item_model),
            "mode": "VIDEO_REFERENCES" if project_voice else default_mode,
            "model": item_model,
            "resolution": _CMOne.to_flow_resolution_code(item_res),
            "interval": task_interval,
            "aspect_ratio": batch_aspect,
            "download_path": download_path,
            "target_video_path": download_path,
        }
        if project_voice:
            one_item["voice_name"] = project_voice
            if project_voice_style:
                one_item["voice_style"] = project_voice_style
        data = [one_item]
        json_str = json.dumps(data, ensure_ascii=False, indent=2)
        QGuiApplication.clipboard().setText(json_str)
        QMessageBox.information(self, "复制成功", "单条 JSON 已复制到剪贴板！")
        
    def build_all_projects_export_payload(self, *, skip_completed: bool = True) -> tuple[list[dict], int, int]:
        """Builds a combined JSON task list across ALL batch projects in self.model.projects.
        Returns (tasks_list, projects_included_count, skipped_completed_count).
        """
        if self.current_project:
            self._sync_ui_to_current_project()
            self.model.save_project(self.current_project)
        cm = getattr(self.main_window, "config_manager", None) if self.main_window else None
        if cm:
            cm.load()
        default_mode = getattr(cm, "default_generation_mode", "VIDEO_FRAMES") if cm else "VIDEO_FRAMES"
        task_interval = getattr(cm, "task_interval", 5) if cm else 5

        out: list[dict] = []
        projects_used = 0
        skipped_count = 0

        for proj in (self.model.projects or []):
            images = proj.get("images") or []
            if not images:
                continue
            proj_model = self._get_project_model(proj)
            proj_aspect = self._get_project_aspect(proj)
            proj_dur = int(proj.get("duration", 8) or 8)
            proj_name = str(proj.get("name") or "批量任务").strip() or "批量任务"
            proj_voice = str(proj.get("voice_name") or "").strip()
            proj_voice_style = str(proj.get("voice_style") or "").strip()
            proj_mode = "VIDEO_REFERENCES" if proj_voice else default_mode
            proj_added = 0
            from models.config_manager import ConfigManager as _CMAll
            for idx, img in enumerate(images):
                if skip_completed:
                    is_done, _found_path = self._is_item_video_done(img, index=idx, project=proj)
                    if is_done:
                        skipped_count += 1
                        continue
                raw_p = str(img.get("path", "") or "").strip()
                image_path = Path(raw_p) if raw_p else Path(f"task_{idx + 1}.png")
                resolved_img_path = str(image_path.resolve()) if raw_p else ""
                item_model = self.model.resolve_item_model(proj, img, default_model=proj_model)
                item_res = self.model.resolve_item_resolution(proj, img, index=idx, config_manager=cm)
                download_path = str(self._resolve_item_download_path(img, index=idx, project=proj).resolve())
                entry = {
                    "project_name": proj_name,
                    "prompt": img.get("prompt", ""),
                    "single_prompt": True,
                    "image": image_path.name,
                    "image_name": image_path.name,
                    "local_image_path": resolved_img_path,
                    "duration": _CMAll.snap_duration_for_model(img.get("duration", proj_dur), item_model),
                    "mode": proj_mode,
                    "model": item_model,
                    "resolution": _CMAll.to_flow_resolution_code(item_res),
                    "interval": task_interval,
                    "aspect_ratio": proj_aspect,
                    "download_path": download_path,
                    "target_video_path": download_path,
                }
                if proj_voice:
                    entry["voice_name"] = proj_voice
                    if proj_voice_style:
                        entry["voice_style"] = proj_voice_style
                out.append(entry)
                proj_added += 1
            if proj_added > 0:
                projects_used += 1

        return out, projects_used, skipped_count

    def export_all_json(self):
        """Exports pending tasks across ALL batch projects in the left list into one JSON array."""
        if not self.model.projects:
            QMessageBox.warning(self, "提示", "当前左侧还没有任何批量任务。")
            return

        out, projects_used, skipped_count = self.build_all_projects_export_payload(skip_completed=True)
        if not out:
            if skipped_count > 0:
                QMessageBox.information(
                    self,
                    "提示",
                    f"全部 {len(self.model.projects)} 个批量任务的 {skipped_count} 个视频均已生成完成，无需再次导出！",
                )
            else:
                QMessageBox.warning(self, "提示", "所有批量任务中均没有可导出的图片条目。")
            return

        QGuiApplication.clipboard().setText(json.dumps(out, ensure_ascii=False, indent=2))
        skip_note = f"\n• 已自动跳过已完成视频：{skipped_count} 条" if skipped_count > 0 else ""
        QMessageBox.information(
            self,
            "复制成功",
            f"✅ 已将全部批量任务的待生成 JSON 合并复制到剪贴板！\n\n"
            f"• 包含批量任务数：{projects_used} 个（总任务 {len(self.model.projects)} 个）\n"
            f"• 导出待生成条目：{len(out)} 条"
            f"{skip_note}",
        )

    def open_batch_relocate_dialog(self):
        """Opens the Batch Generate video relocation dialog (BrowserDownload/Flow/<task>/ -> BatchDir/<task>/)."""
        if self.current_project:
            self._sync_ui_to_current_project()
            self.model.save_project(self.current_project)
        dlg = BatchRelocateDialog(self, parent=self)
        dlg.exec()
        if self.current_project:
            self.render_table()


class BatchRelocateDialog(QDialog):
    """Dialog to scan `<browser_download_dir>/Flow/<task_name>/` and relocate generated videos
    into `<batch_generate_dir>/<task_name>/` for all Batch Generate projects."""

    def __init__(self, batch_tab: BatchGenerateTabWidget, parent=None):
        super().__init__(parent or batch_tab)
        self.batch_tab = batch_tab
        self.mw = getattr(batch_tab, "main_window", None)
        self.cm = getattr(self.mw, "config_manager", None) if self.mw else None
        self.report = None
        self.setWindowTitle("🔍 批量生成视频一键归位")
        self.resize(900, 560)
        self._init_ui()
        self.refresh_scan()

    def _init_ui(self):
        self.setStyleSheet("""
            QDialog { background-color: #FAF6F0; color: #5D4037; font-family: "Segoe UI", "Microsoft YaHei", sans-serif; }
            QGroupBox { font-weight: bold; font-size: 12px; border: 1px solid #D7CCC8; border-radius: 6px; margin-top: 6px; padding-top: 10px; background-color: white; }
            QLabel { font-size: 12px; color: #5D4037; }
            QLineEdit { background-color: white; border: 1px solid #D7CCC8; border-radius: 4px; padding: 4px 8px; font-size: 12px; color: #5D4037; }
            QTableWidget { background-color: white; border: 1px solid #EFEBE9; border-radius: 4px; font-size: 12px; }
            QHeaderView::section { background-color: #EFEBE9; color: #5D4037; font-weight: bold; padding: 5px; border: 1px solid #D7CCC8; }
            QPushButton { background-color: #E0A96D; color: white; border: none; border-radius: 4px; padding: 5px 12px; font-size: 12px; font-weight: bold; }
            QPushButton:hover { background-color: #D2904C; }
        """)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        # 1. Source & Destination path controls (synced directly with Unified Settings / ConfigManager)
        grp_paths = QGroupBox("📁 归位路径配置（修改后自动同步到「统一设置」）")
        pl = QVBoxLayout(grp_paths)
        pl.setContentsMargins(10, 10, 10, 10)
        pl.setSpacing(6)

        row_src = QHBoxLayout()
        row_src.addWidget(QLabel("<b>📥 浏览器下载目录:</b>"))
        self.edt_dl_dir = QLineEdit()
        self.edt_dl_dir.setReadOnly(True)
        self.edt_dl_dir.setPlaceholderText("留空默认扫描系统 Downloads/Flow/<任务名称>/ ...")
        row_src.addWidget(self.edt_dl_dir, 1)
        b_pick_src = QPushButton("📂 选择")
        b_pick_src.setStyleSheet("background-color: #2563EB; color: white;")
        b_pick_src.clicked.connect(self._pick_browser_dl_dir)
        row_src.addWidget(b_pick_src)
        b_open_src = QPushButton("📁 打开 Flow")
        b_open_src.setStyleSheet("background-color: #64748B; color: white;")
        b_open_src.clicked.connect(self._open_flow_source_dir)
        row_src.addWidget(b_open_src)
        pl.addLayout(row_src)

        self.lbl_flow_hint = QLabel("")
        self.lbl_flow_hint.setStyleSheet("font-size: 11px; color: #64748B;")
        pl.addWidget(self.lbl_flow_hint)

        row_dst = QHBoxLayout()
        row_dst.addWidget(QLabel("<b>🚀 批量生成目录:</b>"))
        self.edt_out_dir = QLineEdit()
        self.edt_out_dir.setReadOnly(True)
        self.edt_out_dir.setPlaceholderText("归位目标根目录（每个任务自动归位到 <此目录>/<任务名称>/）...")
        row_dst.addWidget(self.edt_out_dir, 1)
        b_pick_dst = QPushButton("📂 选择")
        b_pick_dst.setStyleSheet("background-color: #2563EB; color: white;")
        b_pick_dst.clicked.connect(self._pick_batch_out_dir)
        row_dst.addWidget(b_pick_dst)
        b_open_dst = QPushButton("📁 打开目录")
        b_open_dst.setStyleSheet("background-color: #64748B; color: white;")
        b_open_dst.clicked.connect(self._open_batch_out_dir)
        row_dst.addWidget(b_open_dst)
        pl.addLayout(row_dst)
        lay.addWidget(grp_paths)

        # 2. Summary row
        sum_row = QHBoxLayout()
        self.lbl_tot_proj = QLabel("任务数: <b>0</b>")
        self.lbl_already = QLabel("✅ 已归位: <b>0</b>")
        self.lbl_already.setStyleSheet("color: #059669; font-weight: bold;")
        self.lbl_pending = QLabel("⚠️ 待归位: <b>0</b>")
        self.lbl_pending.setStyleSheet("color: #D97706; font-weight: bold;")
        self.lbl_missing = QLabel("❌ 缺失: <b>0</b>")
        self.lbl_missing.setStyleSheet("color: #DC2626; font-weight: bold;")
        sum_row.addWidget(self.lbl_tot_proj)
        sum_row.addSpacing(14)
        sum_row.addWidget(self.lbl_already)
        sum_row.addSpacing(14)
        sum_row.addWidget(self.lbl_pending)
        sum_row.addSpacing(14)
        sum_row.addWidget(self.lbl_missing)
        sum_row.addStretch(1)
        lay.addLayout(sum_row)

        # 3. Projects table
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["任务名称", "总条目", "✅ 已归位", "⚠️ 待归位", "❌ 缺失", "Flow 来源子文件夹", "操作"])
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(0, 150)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        lay.addWidget(self.table, 1)

        # 4. Bottom buttons
        bot = QHBoxLayout()
        self.btn_relocate_all = QPushButton("📦 一键全部归位")
        self.btn_relocate_all.setStyleSheet("background-color: #10B981; color: white; font-weight: bold; padding: 6px 16px;")
        self.btn_relocate_all.clicked.connect(self._do_relocate_all)
        bot.addWidget(self.btn_relocate_all)

        b_rescan = QPushButton("🔄 重新扫描")
        b_rescan.clicked.connect(self.refresh_scan)
        bot.addWidget(b_rescan)
        bot.addStretch(1)
        b_close = QPushButton("关闭")
        b_close.clicked.connect(self.accept)
        bot.addWidget(b_close)
        lay.addLayout(bot)

    def _pick_browser_dl_dir(self):
        cur = self.edt_dl_dir.text().strip()
        start = cur if cur and os.path.isdir(cur) else ""
        chosen = QFileDialog.getExistingDirectory(self, "选择浏览器下载根目录（含 Flow 文件夹）", start)
        if chosen and self.cm:
            self.cm.batch_browser_download_dir = chosen
            self.cm.save()
            self.refresh_scan()

    def _pick_batch_out_dir(self):
        cur = self.edt_out_dir.text().strip()
        start = cur if cur and os.path.isdir(cur) else ""
        chosen = QFileDialog.getExistingDirectory(self, "选择批量生成视频目标目录", start)
        if chosen and self.cm:
            self.cm.batch_generate_dir = chosen
            self.cm.save()
            self.refresh_scan()

    def _open_flow_source_dir(self):
        if self.report and self.report.get("flow_root"):
            p = Path(self.report["flow_root"])
            target = p if p.is_dir() else p.parent
            if target.is_dir():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
                return
        QMessageBox.information(self, "提示", "尚未找到浏览器下载 Flow 目录，请先选择浏览器下载目录。")

    def _open_batch_out_dir(self):
        raw = self.edt_out_dir.text().strip()
        if raw:
            p = Path(raw)
            p.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
        else:
            QMessageBox.information(self, "提示", "请先选择「🚀 批量生成目录」。")

    def refresh_scan(self):
        if self.cm:
            self.cm.load()
        batch_dir, base_path = self.batch_tab._get_batch_output_roots()
        dl_dir = self.batch_tab._get_batch_browser_download_dir()
        self.edt_dl_dir.setText(dl_dir)
        self.edt_out_dir.setText(batch_dir or base_path)

        self.report = self.batch_tab.model.scan_relocate_status(
            browser_download_dir=dl_dir,
            batch_generate_dir=batch_dir,
            fallback_base_path=base_path,
        )
        flow_root = self.report.get("flow_root", "")
        exists_tag = "✅ 目录存在" if self.report.get("flow_root_exists") else "⚠️ 目录暂不存在"
        self.lbl_flow_hint.setText(f"当前扫描 Flow 路径：{flow_root}（{exists_tag}）")

        self.lbl_tot_proj.setText(f"总任务数: <b>{self.report['total_projects']}</b>")
        self.lbl_already.setText(f"✅ 已归位: <b>{self.report['already_count']}</b>")
        self.lbl_pending.setText(f"⚠️ 待归位: <b>{self.report['pending_count']}</b>")
        self.lbl_missing.setText(f"❌ 缺失: <b>{self.report['missing_count']}</b>")

        pending_tot = self.report["pending_count"]
        if pending_tot > 0:
            self.btn_relocate_all.setEnabled(True)
            self.btn_relocate_all.setText(f"📦 一键全部归位 ({pending_tot} 个待归位视频)")
            self.btn_relocate_all.setStyleSheet("background-color: #10B981; color: white; font-weight: bold; padding: 6px 16px;")
        else:
            self.btn_relocate_all.setEnabled(False)
            self.btn_relocate_all.setText("📦 暂无待归位视频")
            self.btn_relocate_all.setStyleSheet("background-color: #9CA3AF; color: white; font-weight: bold; padding: 6px 16px;")

        rows = self.report.get("projects_reports") or []
        self.table.setRowCount(len(rows))
        for r, pr in enumerate(rows):
            self.table.setItem(r, 0, QTableWidgetItem(pr["project_name"]))
            self.table.setItem(r, 1, QTableWidgetItem(str(pr["total_items"])))
            self.table.setItem(r, 2, QTableWidgetItem(str(pr["already_count"])))
            self.table.setItem(r, 3, QTableWidgetItem(str(pr["pending_count"])))
            self.table.setItem(r, 4, QTableWidgetItem(str(pr["missing_count"])))
            src_txt = pr["source_folder"] + (" (已找到)" if pr["source_exists"] else " (未找到)")
            it_src = QTableWidgetItem(src_txt)
            it_src.setToolTip(f"来源: {pr['source_folder']}\n目标: {pr['dest_folder']}")
            self.table.setItem(r, 5, it_src)

            op_w = QWidget()
            op_l = QHBoxLayout(op_w)
            op_l.setContentsMargins(3, 2, 3, 2)
            op_l.setSpacing(4)
            if pr["pending_count"] > 0:
                b_one = QPushButton("📦 归位")
                b_one.setStyleSheet("background-color: #10B981; color: white; padding: 3px 8px; font-size: 11px;")
                b_one.clicked.connect(lambda _=False, rep=pr: self._do_relocate_single(rep))
                op_l.addWidget(b_one)
            b_open = QPushButton("📂 目录")
            b_open.setStyleSheet("background-color: #64748B; color: white; padding: 3px 8px; font-size: 11px;")
            b_open.clicked.connect(lambda _=False, dst=pr["dest_folder"]: (Path(dst).mkdir(parents=True, exist_ok=True), QDesktopServices.openUrl(QUrl.fromLocalFile(dst))))
            op_l.addWidget(b_open)
            self.table.setCellWidget(r, 6, op_w)

    def _do_relocate_single(self, proj_rep: dict):
        res = self.batch_tab.model.relocate_videos(proj_rep)
        moved = res["moved_count"]
        errs = res["errors"]
        msg = f"✅ 任务「{proj_rep['project_name']}」成功归位 {moved} 个视频！" if moved > 0 else "暂无可归位视频。"
        if errs:
            msg += "\n\n部分失败：\n" + "\n".join(errs)
        QMessageBox.information(self, "单任务归位结果", msg)
        self.refresh_scan()
        if self.batch_tab.current_project:
            self.batch_tab.render_table()

    def _do_relocate_all(self):
        if not self.report:
            return
        res = self.batch_tab.model.relocate_videos(self.report)
        moved = res["moved_count"]
        errs = res["errors"]
        msg = f"🎉 已成功归位 {moved} 个批量生成视频到对应任务文件夹！" if moved > 0 else "暂无可归位视频。"
        if errs:
            msg += "\n\n部分文件归位出错：\n" + "\n".join(errs)
        QMessageBox.information(self, "一键归位完成", msg)
        self.refresh_scan()
        if self.batch_tab.current_project:
            self.batch_tab.render_table()
