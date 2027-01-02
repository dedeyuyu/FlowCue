# -*- coding: utf-8 -*-
"""项目管理详情页（入口）。

具体功能按模块拆分在 views/project_detail/ 下：
  - segments_mixin.py   分句表格
  - property_mixin.py   片段属性面板
  - bulk_mixin.py       多选批量设置 / 复制为表格
  - media_mixin.py      素材管理页
  - dispatch_mixin.py   拆批 / 导出 / 自动分发
  - batch_export_dialog.py 批量导出对话框
"""
from views.project_detail.common import *  # noqa: F401,F403
from views.project_detail.common import (logger, NoWheelComboBox,  # noqa: F401  (保持旧的导入路径可用)
                                         flip_image_horizontally_replace, encode_image_to_data_url)
from views.project_detail.segments_mixin import SegmentsTableMixin
from views.project_detail.property_mixin import PropertyPanelMixin
from views.project_detail.bulk_mixin import BulkEditMixin
from views.project_detail.media_mixin import MediaTabMixin
from views.project_detail.dispatch_mixin import DispatchMixin
from views.project_detail.batch_export_dialog import BatchExportDialog  # noqa: F401


class ProjectDetailWidget(SegmentsTableMixin, PropertyPanelMixin, BulkEditMixin,
                          MediaTabMixin, DispatchMixin, QWidget):
    """Widget displaying detail and editing options for a selected project."""
    
    project_saved_signal = pyqtSlot() # To trigger sidebar reload if names change (not needed in v1, but good to have)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.project_path = None
        self.project_model = None
        self.download_thread = None
        self.template_manager = None
        self.config_manager = None
        self.plugin_server = None
        self.storage_manager = None
        self.workspace_page = None
        self.list_projects_widget = None
        self.copied_rows = set()
        self.dispatched_indices = set()
        self.is_auto_polling_active = False
        self.polling_timer = None
        self.active_batch_dialog = None
        self.enable_end_frame = False
        self.current_prop_row = -1
        self.init_ui()

    def set_template_manager(self, tm):
        self.template_manager = tm

    def set_config_manager(self, cm):
        self.config_manager = cm
        if hasattr(self, "refresh_gdrive_cookie_btn"):
            self.refresh_gdrive_cookie_btn()
        if hasattr(self, "refresh_resolution_combobox"):
            self.refresh_resolution_combobox()
        if hasattr(self, "refresh_prop_template_motion_combos"):
            self.refresh_prop_template_motion_combos()
        if hasattr(self, "sync_resegment_spinboxes"):
            self.sync_resegment_spinboxes()
        if self.project_model and hasattr(self, "refresh_project_points_summary"):
            for r in range(len(self.project_model.spanish_segments)):
                if hasattr(self, "refresh_table_row_resolution"):
                    self.refresh_table_row_resolution(r, update_summary=False)
            self.refresh_project_points_summary()

    def set_storage_manager(self, sm):
        self.storage_manager = sm

    def set_workspace_page(self, page):
        self.workspace_page = page
        if page is not None:
            self.storage_manager = getattr(page, "storage_manager", self.storage_manager)
            self.list_projects_widget = getattr(page, "list_projects", self.list_projects_widget)

    def set_plugin_server(self, ps):
        self.plugin_server = ps
        if self.plugin_server:
            self.plugin_server.report_received_signal.connect(self.on_plugin_report_received)
            self.plugin_server.client_connected_signal.connect(self.on_plugin_clients_changed)
            self.plugin_server.client_disconnected_signal.connect(self.on_plugin_clients_changed)
            self.plugin_server.client_updated_signal.connect(self.on_plugin_clients_changed)

    def on_plugin_clients_changed(self, info=None):
        if self.active_batch_dialog and self.active_batch_dialog.isVisible():
            self.active_batch_dialog.refresh_workers_list()

    def init_ui(self):
        # Base styling for warm theme
        self.setStyleSheet("""
            QWidget#detail_root {
                background-color: #FAF6F0;
            }
            QLabel#lbl_proj_title {
                font-size: 16px;
                font-weight: bold;
                color: #5D4037;
            }
            QLabel {
                font-size: 13px;
                color: #5D4037;
                font-weight: bold;
            }
            QPushButton {
                background-color: #E0A96D;
                color: white;
                border: none;
                border-radius: 4px;
                padding: 6px 12px;
                font-size: 12px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #D2904C;
            }
            QPushButton:pressed {
                background-color: #B87635;
            }
            QPushButton#btn_delete_segment {
                background-color: #E57373;
            }
            QPushButton#btn_delete_segment:hover {
                background-color: #EF5350;
            }
            QPushButton#btn_open_folder {
                background-color: #D7CCC8;
                color: #5D4037;
            }
            QPushButton#btn_open_folder:hover {
                background-color: #BCAAA4;
            }
            QTextEdit {
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                color: #3E2723;
                font-family: Consolas, sans-serif;
                font-size: 13px;
            }
            QTableWidget {
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                gridline-color: #EFEBE9;
                selection-background-color: #FFE0B2;
                selection-color: #5D4037;
            }
            QHeaderView::section {
                background-color: #D7CCC8;
                color: #5D4037;
                padding: 4px;
                font-weight: bold;
                border: 1px solid #EFEBE9;
            }
            QTabWidget::pane {
                border: 1px solid #D7CCC8;
                background-color: #FAF6F0;
                border-radius: 4px;
            }
            QTabBar::tab {
                background-color: #EFEBE9;
                color: #795548;
                padding: 8px 16px;
                border-top-left-radius: 4px;
                border-top-right-radius: 4px;
                font-weight: bold;
            }
            QTabBar::tab:selected {
                background-color: #FAF6F0;
                color: #5D4037;
                border: 1px solid #D7CCC8;
                border-bottom-color: #FAF6F0;
            }
        """)
        
        self.setObjectName("detail_root")
        
        # We start in a "No Selection" state
        self.layout_stack = QVBoxLayout(self)
        
        self.no_selection_widget = QLabel("请在左侧选择一个工程项目以查看详情...")
        self.no_selection_widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.no_selection_widget.setStyleSheet("font-size: 16px; color: #8D6E63; font-style: italic;")
        self.layout_stack.addWidget(self.no_selection_widget)
        
        # Create the main content widget (initially hidden)
        self.content_widget = QWidget()
        self.content_layout = QVBoxLayout(self.content_widget)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        
        # Header Row
        header_layout = QHBoxLayout()
        self.lbl_proj_title = QLabel("项目名称:")
        self.lbl_proj_title.setObjectName("lbl_proj_title")
        header_layout.addWidget(self.lbl_proj_title)
        
        header_layout.addStretch()

        self.btn_header_multi_select = QPushButton("🖼️ 批量预设")
        self.btn_header_multi_select.setToolTip(
            "打开全新的多选与图片预设可视化管理大窗：\n"
            "• 一目了然展示所有断句图片（支持 Ctrl+鼠标滚轮无级缩放）\n"
            "• 支持 Ctrl / Shift / 鼠标直接框选多个图片，在上方选项卡直接指定各种预设\n"
            "• 自带可折叠/展开的「任务资源图库」，多选断句后点击资源图即可批量更换\n"
            "• 支持在窗口内直接切换任务"
        )
        self.btn_header_multi_select.setStyleSheet("background-color: #10B981; color: white; font-weight: bold;")
        self.btn_header_multi_select.clicked.connect(self.open_bulk_edit_dialog)
        self.btn_header_multi_select.setVisible(False)
        header_layout.addWidget(self.btn_header_multi_select)
        
        self.btn_quick_review_proj = QPushButton("👁️ 快速审核")
        self.btn_quick_review_proj.setToolTip("跳转到「👁️ 快速审核」标签页并直接加载本项目的全部视频与图片素材")
        self.btn_quick_review_proj.setStyleSheet("background-color: #10B981; color: white; font-weight: bold;")
        self.btn_quick_review_proj.clicked.connect(self.jump_to_visual_review)
        self.btn_quick_review_proj.setVisible(False)
        header_layout.addWidget(self.btn_quick_review_proj)

        self.btn_open_folder = QPushButton("📂 文件夹")
        self.btn_open_folder.setObjectName("btn_open_folder")
        self.btn_open_folder.clicked.connect(self.open_project_folder)
        self.btn_open_folder.setVisible(False)
        header_layout.addWidget(self.btn_open_folder)
        
        self.content_layout.addLayout(header_layout)
        
        # Tabs
        self.tabs = QTabWidget()
        self.init_text_tab()
        self.init_media_tab()
        self.init_compare_tab()
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.content_layout.addWidget(self.tabs)
        
        self.layout_stack.addWidget(self.content_widget)
        self.content_widget.setVisible(False)

    def _on_tab_changed(self, index):
        """Lazily mounts VideoCompareWidget on first visit and pauses playback when leaving."""
        placeholder = getattr(self, "_compare_placeholder", None)
        if placeholder is not None and self.tabs.widget(index) is placeholder:
            self._ensure_video_compare_widget()
        vcw = getattr(self, "_video_compare_widget", None)
        if vcw is not None:
            compare_index = self.tabs.indexOf(vcw)
            if compare_index != -1 and index == compare_index and getattr(self, "_compare_dirty", False) and self.project_model:
                self._compare_dirty = False
                vcw.set_project(self.project_model, self.project_path, self.config_manager)
            if compare_index != -1 and index != compare_index:
                if hasattr(vcw, 'media_player') and vcw.media_player:
                    try:
                        vcw.media_player.pause()
                    except Exception:
                        pass

    def cleanup(self):
        """Cleans up active download threads and video compare widget resources."""
        if hasattr(self, 'download_thread') and self.download_thread:
            try:
                if self.download_thread.isRunning():
                    self.download_thread.stop()
            except Exception:
                pass
            self.download_thread = None
            
        vcw = getattr(self, "_video_compare_widget", None)
        if vcw is not None:
            if hasattr(vcw, 'cleanup'):
                vcw.cleanup()

        # 停止后台缩略图解码线程
        th = getattr(self, "_icon_thread", None)
        if th is not None:
            try:
                if th.isRunning():
                    th.requestInterruption()
                    th.wait(2000)
            except Exception:
                pass

    def toggle_raw_text_pane(self):
        if not hasattr(self, "text_main_splitter") or self.text_main_splitter is None:
            return
        sizes = self.text_main_splitter.sizes()
        if sizes and sizes[0] > 20:
            self.text_main_splitter.setSizes([0, 900])
        else:
            self.text_main_splitter.setSizes([260, 740])

    def toggle_property_panel(self):
        if hasattr(self, "property_scroll") and self.property_scroll is not None:
            self.property_scroll.setVisible(self.property_scroll.isHidden())

    def init_text_tab(self):
        tab_widget = QWidget()
        tab_layout = QVBoxLayout(tab_widget)
        tab_layout.setContentsMargins(6, 6, 6, 6)
        tab_layout.setSpacing(6)
        
        # 1. Top Selectors Layout
        selectors_layout = QHBoxLayout()
        selectors_layout.setSpacing(6)
        
        selectors_layout.addWidget(QLabel("统一模板:"))
        self.combo_templates = NoWheelComboBox()
        self.combo_templates.setMaxVisibleItems(12)
        self.combo_templates.view().setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.combo_templates.setStyleSheet("""
            QComboBox {
                combobox-popup: 0;
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                padding: 4px 8px;
                font-size: 12px;
            }
            QComboBox QAbstractItemView {
                border: 1px solid #D7CCC8;
                background-color: white;
                selection-background-color: #FFE0B2;
                selection-color: #5D4037;
                outline: none;
            }
            QComboBox QAbstractItemView::item {
                min-height: 24px;
            }
        """)
        self.combo_templates.currentIndexChanged.connect(self.on_template_changed)
        selectors_layout.addWidget(self.combo_templates, stretch=1)
        
        selectors_layout.addWidget(QLabel("统一运镜:"))
        self.combo_motions = NoWheelComboBox()
        self.combo_motions.setMaxVisibleItems(12)
        self.combo_motions.view().setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.combo_motions.setStyleSheet("""
            QComboBox {
                combobox-popup: 0;
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                padding: 4px 8px;
                font-size: 12px;
            }
            QComboBox QAbstractItemView {
                border: 1px solid #D7CCC8;
                background-color: white;
                selection-background-color: #FFE0B2;
                selection-color: #5D4037;
                outline: none;
            }
            QComboBox QAbstractItemView::item {
                min-height: 24px;
            }
        """)
        self.combo_motions.currentIndexChanged.connect(self.on_motion_changed)
        selectors_layout.addWidget(self.combo_motions, stretch=1)
        
        self.btn_reset_all_segments = QPushButton("⚡ 重置为统一")
        self.btn_reset_all_segments.setStyleSheet("""
            QPushButton {
                background-color: #8D6E63;
                color: white;
                border: none;
                border-radius: 4px;
                padding: 4px 9px;
                font-size: 12px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #795548;
            }
        """)
        self.btn_reset_all_segments.setToolTip("清空所有片段的单独模板与镜头设置，重新统一使用上方的全局设置。")
        self.btn_reset_all_segments.clicked.connect(self.reset_all_segments_to_unified)
        selectors_layout.addWidget(self.btn_reset_all_segments)
        
        tab_layout.addLayout(selectors_layout)

        # 1.2 Per-project Google Flow Ingredients Voice selector row
        voice_layout = QHBoxLayout()
        voice_layout.setSpacing(6)
        lbl_voice = QLabel("🎤 角色语音:")
        lbl_voice.setToolTip(
            "为当前大任务（本项目）单独指定 Google Flow「素材模式 (Ingredients)」使用的语音名称；\n"
            "同一项目内所有分句共享此语音。指定语音后导出将自动使用素材模式（先添图，再点「语音」搜索并添加）。"
        )
        voice_layout.addWidget(lbl_voice)

        self.combo_voice = NoWheelComboBox()
        self.combo_voice.setMaxVisibleItems(14)
        self.combo_voice.view().setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.combo_voice.setMinimumWidth(160)
        self.combo_voice.setStyleSheet("""
            QComboBox {
                combobox-popup: 0;
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                padding: 4px 8px;
                font-size: 12px;
            }
            QComboBox QAbstractItemView {
                border: 1px solid #D7CCC8;
                background-color: white;
                selection-background-color: #FFE0B2;
                selection-color: #5D4037;
                outline: none;
            }
            QComboBox QAbstractItemView::item {
                min-height: 24px;
            }
        """)
        self.combo_voice.setToolTip(
            "选择 Google Flow 内置语音或您添加的自定义语音名称（仅对当前项目生效；不选则不添加语音）"
        )
        self.combo_voice.currentIndexChanged.connect(self.on_voice_changed)
        voice_layout.addWidget(self.combo_voice, stretch=1)

        self.btn_manage_voices = QPushButton("➕ 自定义语音")
        self.btn_manage_voices.setStyleSheet("""
            QPushButton {
                background-color: #0EA5E9;
                color: white;
                border: none;
                border-radius: 4px;
                padding: 4px 9px;
                font-size: 12px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #0284C7;
            }
        """)
        self.btn_manage_voices.setToolTip("输入并保存自定义语音名称（或管理已保存的自定义语音库），保存后即可在本项目及其他项目中随时选用")
        self.btn_manage_voices.clicked.connect(self.open_voice_manager_dialog)
        voice_layout.addWidget(self.btn_manage_voices)

        voice_layout.addWidget(QLabel("演绎风格:"))
        self.txt_voice_style = QLineEdit()
        self.txt_voice_style.setPlaceholderText("选填：Flow 自定义演绎风格（留空不填）")
        self.txt_voice_style.setClearButtonEnabled(True)
        self.txt_voice_style.setStyleSheet("""
            QLineEdit {
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                padding: 4px 8px;
                font-size: 12px;
                color: #5D4037;
            }
            QLineEdit:focus { border: 1px solid #E0A96D; }
        """)
        self.txt_voice_style.setToolTip("选填：对应 Google Flow 语音弹窗右侧的「自定义演绎风格」输入框；仅在已选择语音时生效")
        self.txt_voice_style.editingFinished.connect(self.on_voice_style_changed)
        voice_layout.addWidget(self.txt_voice_style, stretch=1)

        # Per-project Video Resolution quick rule (default follows global 720p; supports head N 720p + rest 360p)
        lbl_proj_res = QLabel("📺 分辨率:")
        lbl_proj_res.setToolTip(
            "控制本项目所有分句的默认视频分辨率（支持「跟随全局规则」「全 720p」「全 360p」「前 N 句 720p，其余 360p」）；\n"
            "如需微调某一句，可在右侧「⚙️ 片段属性配置」或顶部「🖼️ 批量预设」中单独修改。"
        )
        voice_layout.addWidget(lbl_proj_res)

        self.combo_project_resolution = NoWheelComboBox()
        self.combo_project_resolution.setMinimumWidth(145)
        self.combo_project_resolution.setStyleSheet("""
            QComboBox {
                combobox-popup: 0;
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                padding: 4px 8px;
                font-size: 12px;
            }
            QComboBox QAbstractItemView {
                border: 1px solid #D7CCC8;
                background-color: white;
                selection-background-color: #FFE0B2;
                selection-color: #5D4037;
                outline: none;
            }
        """)
        self.combo_project_resolution.addItem("跟随全局 (720p)", "")
        self.combo_project_resolution.addItem("本项目全 720p", "720p")
        self.combo_project_resolution.addItem("本项目全 360p", "360p")
        self.combo_project_resolution.addItem("前 N 句 720p，其余 360p", "head_720p")
        self.combo_project_resolution.setToolTip(
            "选择本项目的分辨率规则（默认「跟随全局」，全局默认保持 720p）；\n"
            "选择「前 N 句 720p，其余 360p」可在右侧调整 N 的数量。"
        )
        self.combo_project_resolution.currentIndexChanged.connect(self.on_project_resolution_changed)
        voice_layout.addWidget(self.combo_project_resolution)

        self.spin_project_head_720p = NoWheelSpinBox()
        self.spin_project_head_720p.setRange(0, 100)
        self.spin_project_head_720p.setValue(3)
        self.spin_project_head_720p.setPrefix("前 ")
        self.spin_project_head_720p.setSuffix(" 句")
        self.spin_project_head_720p.setFixedWidth(84)
        self.spin_project_head_720p.setToolTip("前 N 个片段使用 720p 高清，后面的片段自动使用 360p")
        self.spin_project_head_720p.valueChanged.connect(self.on_project_head_720p_changed)
        self.spin_project_head_720p.setVisible(False)
        voice_layout.addWidget(self.spin_project_head_720p)

        voice_layout.addSpacing(8)
        lbl_proj_rep = QLabel("🔁 全部重复:")
        lbl_proj_rep.setStyleSheet("font-size: 12px; color: #5D4037; font-weight: bold;")
        voice_layout.addWidget(lbl_proj_rep)
        self.spin_project_repeat = NoWheelSpinBox()
        self.spin_project_repeat.setRange(1, 10)
        self.spin_project_repeat.setValue(1)
        self.spin_project_repeat.setSuffix(" 次")
        self.spin_project_repeat.setFixedWidth(68)
        self.spin_project_repeat.setToolTip("设置本项目所有片段默认重复生成次数（默认 1 次不加后缀；设为 N>1 时按 -a, -b, -c... 命名）")
        voice_layout.addWidget(self.spin_project_repeat)
        self.btn_apply_project_repeat = QPushButton("应用全段")
        self.btn_apply_project_repeat.setToolTip("将左侧重复生成次数一次性应用到本项目的所有片段")
        self.btn_apply_project_repeat.setStyleSheet(
            "QPushButton { background-color: #0F766E; color: white; border: none; border-radius: 4px; "
            "padding: 3px 8px; font-size: 11px; font-weight: bold; } "
            "QPushButton:hover { background-color: #0D9488; }"
        )
        self.btn_apply_project_repeat.clicked.connect(self.on_apply_project_repeat_all)
        voice_layout.addWidget(self.btn_apply_project_repeat)

        tab_layout.addLayout(voice_layout)
        
        # 2. Main Splitter
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.text_main_splitter = splitter
        
        # Left pane: Chinese & Spanish texts
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)
        
        left_layout.addWidget(QLabel("中文原文:"))
        self.txt_chinese = QTextEdit()
        left_layout.addWidget(self.txt_chinese)
        
        left_layout.addWidget(QLabel("西班牙语原文:"))
        self.txt_spanish = QTextEdit()
        left_layout.addWidget(self.txt_spanish)
        
        self.btn_segment = QPushButton("✨ 清洗并智能切分")
        self.btn_segment.clicked.connect(self.run_segmentation)
        left_layout.addWidget(self.btn_segment)
        
        left_widget.setLayout(left_layout)
        splitter.addWidget(left_widget)
        
        # Right pane: Segment Table
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(4)
        
        # Header Layout with Title, Search Input & Pane Toggles
        table_header_layout = QHBoxLayout()
        table_header_layout.setSpacing(5)
        lbl_table_title = QLabel("分句与提示词工作台")
        table_header_layout.addWidget(lbl_table_title)

        self.btn_toggle_raw_text = QPushButton("📝 原文")
        self.btn_toggle_raw_text.setToolTip("展开或收起左侧中/西语原文输入与切分面板")
        self.btn_toggle_raw_text.setStyleSheet("background-color: #D7CCC8; color: #5D4037; padding: 3px 8px; font-size: 11px;")
        self.btn_toggle_raw_text.clicked.connect(self.toggle_raw_text_pane)
        table_header_layout.addWidget(self.btn_toggle_raw_text)

        self.btn_toggle_prop_panel = QPushButton("⚙️ 属性")
        self.btn_toggle_prop_panel.setToolTip("显示或隐藏右侧片段属性面板，小屏下可释放更多表格空间")
        self.btn_toggle_prop_panel.setStyleSheet("background-color: #D7CCC8; color: #5D4037; padding: 3px 8px; font-size: 11px;")
        self.btn_toggle_prop_panel.clicked.connect(self.toggle_property_panel)
        table_header_layout.addWidget(self.btn_toggle_prop_panel)

        self.lbl_project_points_summary = QLabel("")
        self.lbl_project_points_summary.setStyleSheet(
            "QLabel { background-color: #FEF3C7; color: #92400E; border: 1px solid #F59E0B; "
            "border-radius: 4px; padding: 2px 8px; font-size: 11px; font-weight: bold; }"
        )
        self.lbl_project_points_summary.setVisible(False)
        table_header_layout.addWidget(self.lbl_project_points_summary)

        table_header_layout.addStretch()
        
        self.txt_search = QLineEdit()
        self.txt_search.setObjectName("txt_search")
        self.txt_search.setPlaceholderText("🔍 搜索文案或提示词...")
        self.txt_search.setClearButtonEnabled(True)
        self.txt_search.setMinimumWidth(110)
        self.txt_search.setMaximumWidth(200)
        self.txt_search.setStyleSheet("""
            QLineEdit#txt_search {
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                padding: 3px 8px;
                font-size: 12px;
                color: #5D4037;
            }
            QLineEdit#txt_search:focus {
                border: 1px solid #E0A96D;
            }
        """)
        self.txt_search.textChanged.connect(self.filter_segments_table)
        table_header_layout.addWidget(self.txt_search)
        
        right_layout.addLayout(table_header_layout)
        
        # Inner splitter for Table and Property Panel
        self.table_splitter = QSplitter(Qt.Orientation.Horizontal)
        
        self.table_segments = QTableWidget()
        self.table_segments.setColumnCount(6)
        self.table_segments.setHorizontalHeaderLabels([
            "序号", "分句文案 (双击可修改)", "字数", "时长 (秒)", "生成的提示词 (双击可复制)", "操作"
        ])
        self.table_segments.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        # 支持按住 Ctrl / Shift 多选分句，配合「🧩 批量设置」一次性修改多条
        self.table_segments.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table_segments.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_segments.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.table_segments.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table_segments.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        self.table_segments.cellChanged.connect(self.on_cell_changed)
        self.table_segments.cellDoubleClicked.connect(self.on_cell_double_clicked)
        self.table_segments.currentItemChanged.connect(self.on_table_selection_changed)
        # 「操作」列改为绘制按钮（不再每行创建 QPushButton 控件），大幅降低表格刷新开销
        from views.table_delegates import TableButtonDelegate
        self._copy_btn_delegate = TableButtonDelegate(["🤖 复制提示词"], self.table_segments,
                                                      colors=["#E0A96D"], hover_colors=["#D2904C"])
        self._copy_btn_delegate.clicked.connect(lambda row, _i: self.copy_segment_prompt(row))
        self.table_segments.setItemDelegateForColumn(5, self._copy_btn_delegate)
        self.table_segments.setMouseTracking(True)
        self.table_segments.setColumnWidth(5, 110)
        
        self.table_splitter.addWidget(self.table_segments)
        
        # Property Panel Scroll Area
        self.property_scroll = QScrollArea()
        self.property_scroll.setWidgetResizable(True)
        self.property_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.property_scroll.setStyleSheet("QScrollArea { border: none; background-color: #FAF6F0; }")
        
        self.property_panel = QWidget()
        self.init_property_panel()
        self.property_scroll.setWidget(self.property_panel)
        self.table_splitter.addWidget(self.property_scroll)
        
        # Set default proportions
        self.table_splitter.setSizes([640, 260])
        from PyQt6.QtWidgets import QSizePolicy
        self.table_splitter.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        
        right_layout.addWidget(self.table_splitter, 1)
        
        # Table edit buttons
        table_buttons_layout = QHBoxLayout()
        table_buttons_layout.setSpacing(5)
        self.btn_add_segment = QPushButton("＋ 加行")
        self.btn_add_segment.clicked.connect(self.add_segment_row)
        table_buttons_layout.addWidget(self.btn_add_segment)
        
        self.btn_delete_segment = QPushButton("－ 删行")
        self.btn_delete_segment.setObjectName("btn_delete_segment")
        self.btn_delete_segment.clicked.connect(self.delete_selected_segment)
        table_buttons_layout.addWidget(self.btn_delete_segment)

        self.btn_copy_table = QPushButton("📊 复制表")
        self.btn_copy_table.setToolTip("把当前项目所有分句按「序号 / 文案 / 字数 / 时长 / 提示词」5 列复制到剪贴板，\n可直接粘贴到 Excel / WPS / 飞书 / 谷歌表格中")
        self.btn_copy_table.setStyleSheet("background-color: #0F766E; color: white; font-weight: bold;")
        self.btn_copy_table.clicked.connect(self.copy_segments_as_table)
        table_buttons_layout.addWidget(self.btn_copy_table)

        self.btn_paste_table_import = QPushButton("📋 表格导入")
        self.btn_paste_table_import.setToolTip(
            "针对当前选中的单个任务，从剪贴板表格直接导入「断行后的文案 + 图片名称」两列：\n"
            "• 自动按文案字符数计算时长\n"
            "• 提示词保持当前模板与运镜选择\n"
            "• 精确按导入行数生成分句（绝不多出空任务）"
        )
        self.btn_paste_table_import.setStyleSheet("background-color: #2563EB; color: white; font-weight: bold;")
        self.btn_paste_table_import.clicked.connect(self.open_table_paste_import_dialog)
        table_buttons_layout.addWidget(self.btn_paste_table_import)

        self.btn_ai_fix_segment_text = QPushButton("✨ AI改词")
        self.btn_ai_fix_segment_text.setToolTip(
            "手动触发 AI 修改选中的顽固报错/违规分句文本（支持 Ctrl/Shift 多选）：\n"
            "• 调用「🧩 AI 技能 -> 口播 · AI 修改分句文本」绑定的技能\n"
            "• 自动同步更新字符数、时长、提示词，以及后期字幕分段文本 (custom_srt_text)"
        )
        self.btn_ai_fix_segment_text.setStyleSheet("background-color: #EA580C; color: white; font-weight: bold;")
        self.btn_ai_fix_segment_text.clicked.connect(lambda _checked=False: self.open_ai_fix_segment_text_dialog())
        table_buttons_layout.addWidget(self.btn_ai_fix_segment_text)

        cm_reseg = getattr(self, "config_manager", None)
        init_rmin = int(getattr(cm_reseg, "resegment_min_sec", 8) or 8) if cm_reseg else 8
        init_rmax = int(getattr(cm_reseg, "resegment_max_sec", 10) or 10) if cm_reseg else 10
        if init_rmin > init_rmax:
            init_rmin, init_rmax = init_rmax, init_rmin
        self.spin_reseg_min = NoWheelSpinBox()
        self.spin_reseg_min.setRange(3, 15)
        self.spin_reseg_min.setValue(max(3, min(15, init_rmin)))
        self.spin_reseg_min.setSuffix("s")
        self.spin_reseg_min.setFixedWidth(52)
        self.spin_reseg_min.setToolTip("重新分段的最小目标秒数（自动保存，默认 8s）")
        self.spin_reseg_min.valueChanged.connect(self._on_reseg_range_changed)
        table_buttons_layout.addWidget(self.spin_reseg_min)

        lbl_reseg_sep = QLabel("~")
        lbl_reseg_sep.setStyleSheet("font-weight: bold; color: #5D4037;")
        table_buttons_layout.addWidget(lbl_reseg_sep)

        self.spin_reseg_max = NoWheelSpinBox()
        self.spin_reseg_max.setRange(3, 15)
        self.spin_reseg_max.setValue(max(3, min(15, init_rmax)))
        self.spin_reseg_max.setSuffix("s")
        self.spin_reseg_max.setFixedWidth(52)
        self.spin_reseg_max.setToolTip("重新分段的最大目标秒数（自动保存，默认 10s）")
        self.spin_reseg_max.valueChanged.connect(self._on_reseg_range_changed)
        table_buttons_layout.addWidget(self.spin_reseg_max)

        self.btn_resegment = QPushButton("✂️ 重新分段")
        self.btn_resegment.setToolTip(
            "按左侧设定的目标秒数区间重新分段（不影响原「智能切分」）：\n"
            "• 优先尊重 /// 等强制分段标记，绝不跨界合并\n"
            "• 最后一段凑不够时保持原样，不强行拆短前面的段落\n"
            "• 秒数区间自动永久保存（默认 8~10s）"
        )
        self.btn_resegment.setStyleSheet("background-color: #0891B2; color: white; font-weight: bold;")
        self.btn_resegment.clicked.connect(lambda _checked=False: self.resegment_current_project())
        table_buttons_layout.addWidget(self.btn_resegment)
        
        table_buttons_layout.addStretch()
        
        self.btn_export_batch = QPushButton("📋 导出JSON")
        self.btn_export_batch.setToolTip("按单批积分上限拆分并导出批量生成 JSON")
        self.btn_export_batch.setStyleSheet("background-color: #8B5CF6; color: white; font-weight: bold;")
        self.btn_export_batch.clicked.connect(self.export_batch_json)
        table_buttons_layout.addWidget(self.btn_export_batch)

        self.btn_copy_all_projects_json = QPushButton("📦 复制勾选项目")
        self.btn_copy_all_projects_json.setToolTip(
            "将当前项目管理页下所有已勾选项目的所有待生成小任务\n"
            "一键合并复制为一份完整 JSON，按项目列表与分句顺序排列。"
        )
        self.btn_copy_all_projects_json.setStyleSheet("background-color: #0EA5E9; color: white; font-weight: bold;")
        self.btn_copy_all_projects_json.clicked.connect(
            lambda: self.copy_all_workspace_projects_json(feedback_button=self.btn_copy_all_projects_json)
        )
        table_buttons_layout.addWidget(self.btn_copy_all_projects_json)
        
        self.btn_save_project = QPushButton("💾 保存")
        self.btn_save_project.setToolTip("保存本项目文案与分句配置修改")
        self.btn_save_project.clicked.connect(self.save_project_data)
        table_buttons_layout.addWidget(self.btn_save_project)
        
        right_layout.addLayout(table_buttons_layout)
        right_widget.setLayout(right_layout)
        splitter.addWidget(right_widget)
        
        # Collapse the left widget (Chinese & Spanish text inputs) by default.
        splitter.setSizes([0, 900])
        tab_layout.addWidget(splitter, stretch=1)
        
        tab_widget.setLayout(tab_layout)
        self.tabs.addTab(tab_widget, "📝 分句与提示词")

    def reset_to_no_selection(self):
        """Resets the detail widget to the 'No Selection' state."""
        self.cleanup()
        self.project_path = None
        self.project_model = None
        self.content_widget.setVisible(False)
        self.no_selection_widget.setVisible(True)
        # Also clear the compare widget only if it was already materialized
        vcw = getattr(self, "_video_compare_widget", None)
        if vcw is not None:
            vcw.set_project(None, None)

    @property
    def video_compare_widget(self):
        return self._ensure_video_compare_widget()

    def _ensure_video_compare_widget(self):
        vcw = getattr(self, "_video_compare_widget", None)
        if vcw is not None:
            return vcw
        from views.video_compare_widget import VideoCompareWidget
        vcw = VideoCompareWidget()
        vcw.videos_deleted.connect(self.populate_segments_table)
        if hasattr(vcw, "send_to_batch_reels"):
            vcw.send_to_batch_reels.connect(self._on_send_to_batch_reels)
        self._video_compare_widget = vcw
        placeholder = getattr(self, "_compare_placeholder", None)
        if placeholder is not None and hasattr(self, "tabs"):
            p_idx = self.tabs.indexOf(placeholder)
            if p_idx != -1:
                was_cur = (self.tabs.currentIndex() == p_idx)
                self.tabs.blockSignals(True)
                try:
                    self.tabs.removeTab(p_idx)
                    self.tabs.insertTab(p_idx, vcw, "🎬 视频比对")
                    if was_cur:
                        self.tabs.setCurrentIndex(p_idx)
                finally:
                    self.tabs.blockSignals(False)
            placeholder.deleteLater()
            self._compare_placeholder = None
        return vcw

    def init_compare_tab(self):
        """Registers a lightweight placeholder for Tab 3; VideoCompareWidget mounts lazily on first visit."""
        self._video_compare_widget = None
        self._compare_placeholder = QWidget()
        self._compare_placeholder.setProperty("flowcue_lazy_placeholder", True)
        self.tabs.addTab(self._compare_placeholder, "🎬 视频比对")

    def jump_to_visual_review(self):
        """Switches to the top-level Visual Review tab and selects the current project."""
        if not self.project_path:
            return
        main_win = self.window()
        if hasattr(main_win, "open_in_visual_review"):
            main_win.open_in_visual_review(self.project_path)

    def _on_send_to_batch_reels(self, payload: dict):
        """Forwards merged video + SRT + word timings to the top-level Batch Reels tab."""
        main_win = self.window()
        if hasattr(main_win, "open_in_batch_reels"):
            main_win.open_in_batch_reels(payload)

    def set_project(self, project_path, light=False):
        """Loads and binds project data.
        light=True：仅加载拆批所需的数据（全局托管批量拆批时使用），跳过素材列表与视频比对页刷新，避免卡顿。"""
        self.project_path = Path(project_path)
        self.project_model = ProjectModel(self.project_path)
        self.copied_rows = set()
        self.dispatched_indices = set()
        self.failed_skip_indices = set()
        self.segment_retry_counts = {}
        
        # Switch visible UI
        self.no_selection_widget.setVisible(False)
        self.content_widget.setVisible(True)
        
        # Update labels and fields
        self.lbl_proj_title.setText(f"项目名称: {self.project_model.project_id} (序号: {self.project_model.index:02d})")
        self.txt_chinese.setPlainText(self.project_model.chinese_text)
        self.txt_spanish.setPlainText(self.project_model.spanish_text)
        self.txt_gdrive_url.setPlainText(self.project_model.google_drive_url)
        
        # Load end frame setting (project override or global default)
        if self.project_model.enable_end_frame is not None:
            self.enable_end_frame = bool(self.project_model.enable_end_frame)
        else:
            self.enable_end_frame = bool(getattr(self.config_manager, "enable_end_frame", False)) if self.config_manager else False

        if hasattr(self, "chk_enable_end_frame"):
            self.chk_enable_end_frame.blockSignals(True)
            self.chk_enable_end_frame.setChecked(self.enable_end_frame)
            self.chk_enable_end_frame.blockSignals(False)
        if hasattr(self, "container_end_image"):
            self.container_end_image.setVisible(self.enable_end_frame)

        # Populate table segments（refresh_template_comboboxes 内部会再刷新一次表格，因此这里只在没有模板管理器时刷新，避免重复整表重建）
        if not self.template_manager:
            self.populate_segments_table()
        
        # Refresh media list
        if not light:
            self.refresh_media_list()
        
        # Refresh templates dropdowns & prompts table
        self.refresh_voice_combobox()
        self.refresh_resolution_combobox()
        if hasattr(self, "spin_project_repeat"):
            self.spin_project_repeat.blockSignals(True)
            self.spin_project_repeat.setValue(
                max(1, min(10, int(getattr(self.project_model, "default_repeat_count", 1) or 1)))
            )
            self.spin_project_repeat.blockSignals(False)
        self.refresh_template_comboboxes()
        
        if light:
            self._compare_dirty = True
            return
        
        # Check if this project has an active background download running in MainWindow
        main_win = self.window()
        is_dl = False
        if hasattr(main_win, "is_project_downloading"):
            is_dl = main_win.is_project_downloading(self.project_path)
        elif hasattr(main_win, "active_downloads") and self.project_model.project_id in main_win.active_downloads:
            is_dl = True
        if is_dl:
            self.lbl_download_status.setText("下载状态: 正在后台自动下载中...")
            self.btn_download.setEnabled(False)
        else:
            self.lbl_download_status.setText("下载状态: 未开始")
            self.btn_download.setEnabled(True)
        
        # Refresh the video compare tab only if materialized and currently active
        vcw = getattr(self, "_video_compare_widget", None)
        if vcw is not None and self.tabs.currentWidget() is vcw:
            self._compare_dirty = False
            vcw.set_project(self.project_model, self.project_path, self.config_manager)
        else:
            self._compare_dirty = True
