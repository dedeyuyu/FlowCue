# -*- coding: utf-8 -*-
"""单个「📋 项目管理」工作区页面（拥有独立的存储路径、项目列表、分句工作台与任务 JSON 导出）。"""
import hashlib
import json
import os
import re
import shutil
from pathlib import Path

from PyQt6.QtWidgets import (
    QAbstractItemView, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QListWidget,
    QListWidgetItem, QSplitter, QMessageBox, QMenu, QToolTip, QDialog,
    QSpinBox, QLineEdit, QFrame, QComboBox, QStyle, QStyleOptionViewItem
)
from PyQt6.QtCore import Qt, QSize, QTimer, QThread, pyqtSignal
from PyQt6.QtGui import QGuiApplication, QCursor, QColor, QFont

from models.storage_manager import StorageManager
from models.project_model import ProjectModel
from services.batch_planner import collect_workspace_all_tasks_json
from views.project_detail_widget import ProjectDetailWidget


class _StatusThread(QThread):
    status_signal = pyqtSignal(int, str, dict)

    def __init__(self, gen, items, base, parent=None):
        super().__init__(parent)
        self.gen, self.items, self.base = gen, list(items), base

    def run(self):
        from services.video_checker import VideoChecker
        for path in self.items:
            if self.isInterruptionRequested():
                return
            try:
                report = VideoChecker.check_project_videos(ProjectModel(path), path, base_storage_path=self.base)
                self.status_signal.emit(self.gen, str(path), {
                    "missing": report.get("missing_count", 0),
                    "pending": report.get("pending_count", 0),
                    "already": report.get("already_count", 0),
                    "rate": report.get("completion_rate", 0.0),
                })
            except Exception as e:
                print(f"Error checking project status for {path}: {e}")


class RenameProjectDialog(QDialog):
    """Dialog for modifying all parts of a project (Index, Project Name, and Notes)."""

    def __init__(self, index, col1_name, col7_notes, parent=None):
        super().__init__(parent)
        self.setWindowTitle("✏️ 重命名项目 (Rename Project)")
        self.resize(420, 260)
        self.index_val = index
        self.col1_val = col1_name
        self.col7_val = col7_notes
        self.init_ui()

    def init_ui(self):
        self.setStyleSheet("""
            QDialog {
                background-color: #FAF6F0;
                color: #5D4037;
                font-family: "Segoe UI", sans-serif;
            }
            QLabel {
                font-size: 13px;
                color: #5D4037;
                font-weight: bold;
            }
            QLineEdit, QSpinBox {
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                padding: 6px 10px;
                font-size: 13px;
                color: #5D4037;
            }
            QLineEdit:focus, QSpinBox:focus {
                border: 1px solid #E0A96D;
            }
            QPushButton {
                background-color: #E0A96D;
                color: white;
                border: none;
                border-radius: 4px;
                padding: 6px 14px;
                font-size: 13px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #D2904C;
            }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        idx_layout = QHBoxLayout()
        idx_layout.addWidget(QLabel("项目序号 (Index):"))
        self.spin_index = QSpinBox()
        self.spin_index.setRange(1, 9999)
        self.spin_index.setValue(int(self.index_val) if self.index_val else 1)
        idx_layout.addWidget(self.spin_index, stretch=1)
        layout.addLayout(idx_layout)

        layout.addWidget(QLabel("项目名称 (Project Name):"))
        self.txt_name = QLineEdit()
        self.txt_name.setText(self.col1_val)
        layout.addWidget(self.txt_name)

        layout.addWidget(QLabel("项目备注/后缀 (Notes):"))
        self.txt_notes = QLineEdit()
        self.txt_notes.setText(self.col7_val)
        layout.addWidget(self.txt_notes)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(btn_cancel)

        btn_save = QPushButton("💾 确认修改")
        btn_save.setStyleSheet("background-color: #10B981; color: white; font-weight: bold;")
        btn_save.clicked.connect(self.accept)
        btn_layout.addWidget(btn_save)

        layout.addLayout(btn_layout)

    def get_values(self):
        return self.spin_index.value(), self.txt_name.text().strip(), self.txt_notes.text().strip()


class _FallbackTemplateDialog(QDialog):
    """当部分待合并项目尚未选择统一提示词模板时，提示用户指定默认模板与可选运镜。"""

    def __init__(self, missing_items, template_manager, default_tpl_id="", default_motion_id="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("⚙️ 指定未配置项目的默认提示词模板")
        self.resize(480, 300)
        self.tm = template_manager
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        names_preview = "\n".join(f"• {lbl}" for _p, lbl, _err in missing_items[:6])
        if len(missing_items) > 6:
            names_preview += f"\n• ... 以及其他 {len(missing_items) - 6} 个项目"
        lbl_msg = QLabel(
            f"当前有 {len(missing_items)} 个项目尚未选择「统一提示词模板」，\n"
            f"请为这些项目指定一个默认模板后继续合并复制已勾选任务 JSON：\n\n{names_preview}"
        )
        lbl_msg.setWordWrap(True)
        layout.addWidget(lbl_msg)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("默认提示词模板:"))
        self.combo_tpl = QComboBox()
        for t in (self.tm.templates if self.tm else []):
            self.combo_tpl.addItem(t["name"], t["id"])
        if default_tpl_id:
            idx = self.combo_tpl.findData(default_tpl_id)
            if idx >= 0:
                self.combo_tpl.setCurrentIndex(idx)
        row1.addWidget(self.combo_tpl, 1)
        layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("默认运镜预设(可选):"))
        self.combo_motion = QComboBox()
        self.combo_motion.addItem("-- 不指定运镜 --", "")
        for m in (self.tm.motions if self.tm else []):
            self.combo_motion.addItem(m["name"], m["id"])
        if default_motion_id:
            idx = self.combo_motion.findData(default_motion_id)
            if idx >= 0:
                self.combo_motion.setCurrentIndex(idx)
        row2.addWidget(self.combo_motion, 1)
        layout.addLayout(row2)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("✅ 应用并继续复制全部 JSON")
        btn_ok.setStyleSheet("background-color: #2563EB; color: white; font-weight: bold;")
        btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        layout.addLayout(btn_row)

    def get_selection(self):
        return (self.combo_tpl.currentData() or "", self.combo_motion.currentData() or "")


class _MultiSelectProjectListWidget(QListWidget):
    """支持单选、拉框多选、Shift 连续多选、Ctrl 跳跃多选并与复选框联动的项目列表：
    - 多选高亮多个大任务后，点击其中任意一行的复选框，或按空格键 (Space)，一次性批量勾选 / 取消勾选全部高亮项；
    - 保持拖动框选与单击预览互不干扰。
    """

    batch_check_toggled = pyqtSignal(list, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(False)
        self.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)

    def _is_point_on_check_indicator(self, item: QListWidgetItem, pos) -> bool:
        if item is None:
            return False
        rect = self.visualItemRect(item)
        if not rect.isValid():
            return False
        opt = QStyleOptionViewItem()
        self.initViewItemOption(opt)
        opt.rect = rect
        opt.features |= QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
        check_rect = self.style().subElementRect(
            QStyle.SubElement.SE_ItemViewItemCheckIndicator, opt, self
        )
        return check_rect.adjusted(-4, -4, 6, 4).contains(pos)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            item = self.itemAt(pos)
            sel = self.selectedItems()
            if (
                item is not None
                and item.isSelected()
                and len(sel) > 1
                and self._is_point_on_check_indicator(item, pos)
            ):
                new_checked = item.checkState() != Qt.CheckState.Checked
                self.batch_check_toggled.emit(list(sel), new_checked)
                event.accept()
                return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Space:
            sel = self.selectedItems()
            if sel:
                any_unchecked = any(it.checkState() != Qt.CheckState.Checked for it in sel)
                self.batch_check_toggled.emit(list(sel), any_unchecked)
                event.accept()
                return
        super().keyPressEvent(event)


class ProjectWorkspacePage(QWidget):
    """一个完整的「项目管理」工作区页签（左项目列表 + 右分句详情，独立绑定一个存储路径）。"""

    storage_path_changed = pyqtSignal(str, str)  # (workspace_id, new_base_path)

    @staticmethod
    def _norm_project_key(path_str) -> str:
        s = str(path_str or "").strip()
        if not s:
            return ""
        try:
            return os.path.normcase(os.path.abspath(s))
        except Exception:
            return os.path.normcase(s)

    def __init__(self, workspace_id: str, workspace_name: str, base_path_str: str, main_window, parent=None):
        super().__init__(parent or main_window)
        self.workspace_id = str(workspace_id or "ws_1")
        self.workspace_name = str(workspace_name or "项目管理")
        self.main_window = main_window
        self._status_gen = 0
        self._status_thread = None
        self._status_threads = set()
        self._checked_state_by_path: dict[str, bool] = {}
        self._last_base_path_key: str = self._norm_project_key(base_path_str) if base_path_str else ""
        self._loaded_base_path_key: str = self._last_base_path_key
        self._updating_check_states: bool = False
        self._load_persisted_check_states(self._last_base_path_key)
        self._rescan_debounce_timer = QTimer(self)
        self._rescan_debounce_timer.setSingleShot(True)
        self._rescan_debounce_timer.setInterval(350)
        self._rescan_debounce_timer.timeout.connect(self._run_debounced_rescan)

        self.storage_manager = StorageManager(
            main_window.workspace_dir,
            initial_base_path=base_path_str or "",
            persist_global=False,
            on_path_changed=self._on_storage_path_changed,
        )
        self._init_ui()

    def _check_states_file_path(self) -> Path | None:
        ws_dir = getattr(self.main_window, "workspace_dir", None) if self.main_window is not None else None
        if not ws_dir:
            return None
        try:
            return Path(ws_dir) / "project_check_states.json"
        except Exception:
            return None

    def _read_all_persisted_check_states(self) -> dict[str, list[str]]:
        fp = self._check_states_file_path()
        if fp is None or not fp.is_file():
            return {}
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(raw, dict):
            return {}
        by_bp = raw.get("by_base_path")
        if not isinstance(by_bp, dict):
            return {}
        out: dict[str, list[str]] = {}
        for bp_k, entry in by_bp.items():
            norm_bp = self._norm_project_key(bp_k)
            if not norm_bp:
                continue
            unchecked_raw = entry.get("unchecked") if isinstance(entry, dict) else (entry if isinstance(entry, list) else [])
            if isinstance(unchecked_raw, list):
                out[norm_bp] = [self._norm_project_key(x) for x in unchecked_raw if self._norm_project_key(x)]
        return out

    def _load_persisted_check_states(self, base_path_key: str):
        self._checked_state_by_path.clear()
        norm_bp = self._norm_project_key(base_path_key)
        if not norm_bp:
            return
        all_data = self._read_all_persisted_check_states()
        for pk in all_data.get(norm_bp, []):
            self._checked_state_by_path[pk] = False

    def _persist_check_states(self, base_path_key: str | None = None):
        norm_bp = self._norm_project_key(base_path_key if base_path_key is not None else self._last_base_path_key)
        fp = self._check_states_file_path()
        if not norm_bp or fp is None:
            return
        try:
            all_data = self._read_all_persisted_check_states()
            unchecked = sorted(k for k, v in self._checked_state_by_path.items() if v is False and k)
            if unchecked:
                all_data[norm_bp] = unchecked
            else:
                all_data.pop(norm_bp, None)
            payload = {
                "version": 1,
                "by_base_path": {k: {"unchecked": v} for k, v in sorted(all_data.items())},
            }
            fp.parent.mkdir(parents=True, exist_ok=True)
            tmp_fp = fp.with_suffix(fp.suffix + f".{os.getpid()}.tmp")
            tmp_fp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_fp, fp)
        except Exception as e:
            print(f"[ProjectWorkspacePage] persist check states warning: {e}")

    def _on_storage_path_changed(self, new_path: str):
        new_key = self._norm_project_key(new_path)
        if new_key != self._last_base_path_key:
            if self._last_base_path_key:
                self._persist_check_states(self._last_base_path_key)
            self._last_base_path_key = new_key
            self._load_persisted_check_states(new_key)
        self.storage_path_changed.emit(self.workspace_id, new_path)

    def _init_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left Panel (Sidebar Container)
        sidebar_widget = QWidget()
        sidebar_layout = QVBoxLayout(sidebar_widget)
        sidebar_layout.setContentsMargins(0, 0, 0, 0)
        sidebar_layout.setSpacing(6)

        self.pipeline_box = QFrame()
        self.pipeline_box.setObjectName("project_list_header")
        p_box_layout = QVBoxLayout(self.pipeline_box)
        p_box_layout.setContentsMargins(8, 7, 8, 7)
        p_box_layout.setSpacing(6)

        hdr_row = QHBoxLayout()
        self.lbl_project_list_title = QLabel("<b>项目列表 (Projects)</b>")
        hdr_row.addWidget(self.lbl_project_list_title)
        hdr_row.addStretch()

        self.btn_select_all_proj = QPushButton("☑️ 全选")
        self.btn_select_all_proj.setStyleSheet("font-size: 12px; padding: 3px 8px;")
        self.btn_select_all_proj.clicked.connect(self.select_all_projects)
        hdr_row.addWidget(self.btn_select_all_proj)

        self.btn_clear_all_proj = QPushButton("⏹️ 清空")
        self.btn_clear_all_proj.setStyleSheet("font-size: 12px; padding: 3px 8px;")
        self.btn_clear_all_proj.clicked.connect(self.deselect_all_projects)
        hdr_row.addWidget(self.btn_clear_all_proj)
        p_box_layout.addLayout(hdr_row)
        sidebar_layout.addWidget(self.pipeline_box)

        self.list_projects = _MultiSelectProjectListWidget()
        self.list_projects.setObjectName("project_card_list")
        self.list_projects.setSpacing(3)
        self.list_projects.setWordWrap(False)
        self.list_projects.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list_projects.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_projects.setUniformItemSizes(False)
        self.list_projects.setToolTip(
            "支持鼠标拖拉框选、Shift 连续多选、Ctrl 跳跃多选：\n"
            "• 多选多个项目后，点击其中任意一个复选框或按空格键 (Space) 可批量勾选/取消勾选\n"
            "• 右键支持「勾选选中」「取消勾选」「仅勾选选中项」\n"
            "• 所有批量操作（批量拼接 / 核对文案 / 归位 / AI选预设 / AI标题卡 / 复制JSON）仅对已勾选项目生效"
        )
        card_font = QFont(self.list_projects.font())
        card_font.setPixelSize(13)
        self.list_projects.setFont(card_font)
        self._apply_project_list_style()
        self.list_projects.itemClicked.connect(self.on_project_clicked)
        self.list_projects.itemDoubleClicked.connect(self.on_project_double_clicked)
        self.list_projects.itemChanged.connect(self._on_project_item_changed)
        self.list_projects.batch_check_toggled.connect(self._apply_batch_check_toggle)
        self.list_projects.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_projects.customContextMenuRequested.connect(self.show_project_context_menu)
        sidebar_layout.addWidget(self.list_projects)

        ai_row = QHBoxLayout()
        ai_row.setSpacing(5)
        self.btn_ai_select_presets = QPushButton("🤖 AI选预设")
        self.btn_ai_select_presets.setObjectName("btn_ai_select_presets")
        self.btn_ai_select_presets.setToolTip(
            "将左侧已勾选的全部项目打包为【1 个 AI 队列任务】一次批量选预设：\n"
            "• 勾选 14 个项目也只占 1 个 AI 队列，AI 一次性全部选完写回，无需拆成 14 个任务\n"
            "• 自动读取「🧩 AI 技能 -> 口播 · AI 自动选择预设」绑定的技能"
        )
        self.btn_ai_select_presets.setStyleSheet("""
            QPushButton#btn_ai_select_presets {
                background-color: #0284C7;
                color: white;
                font-weight: bold;
                padding: 6px 8px;
                border-radius: 4px;
            }
            QPushButton#btn_ai_select_presets:hover { background-color: #0369A1; }
        """)
        self.btn_ai_select_presets.clicked.connect(lambda _checked=False: self.enqueue_ai_select_presets())
        ai_row.addWidget(self.btn_ai_select_presets, 1)

        self.btn_ai_design_title_cards = QPushButton("🎨 AI标题卡")
        self.btn_ai_design_title_cards.setObjectName("btn_ai_design_title_cards")
        self.btn_ai_design_title_cards.setToolTip(
            "将已勾选且填写「标题与备注」的全部项目打包为【1 个 AI 队列任务】一次批量制作：\n"
            "• 勾选 7 个项目也只占 1 个 AI 队列，AI 一次性用 Canva MCP 批量做好全部标题卡并回填\n"
            "• 自动读取「🧩 AI 技能 -> Reels · AI 设计标题卡片(Canva)」绑定的技能"
        )
        self.btn_ai_design_title_cards.setStyleSheet("""
            QPushButton#btn_ai_design_title_cards {
                background-color: #D97706;
                color: white;
                font-weight: bold;
                padding: 6px 8px;
                border-radius: 4px;
            }
            QPushButton#btn_ai_design_title_cards:hover { background-color: #B45309; }
        """)
        self.btn_ai_design_title_cards.clicked.connect(lambda _checked=False: self.enqueue_ai_design_title_cards())
        ai_row.addWidget(self.btn_ai_design_title_cards, 1)
        sidebar_layout.addLayout(ai_row)

        self.btn_copy_all_ws_json = QPushButton("📦 复制勾选任务 JSON")
        self.btn_copy_all_ws_json.setObjectName("btn_copy_all_ws_json")
        self.btn_copy_all_ws_json.setToolTip(
            "将当前「项目管理」页下所有已勾选项目的所有待生成小任务\n"
            "一键合并复制为一条完整 JSON，路径与名称严格绑定本页存储路径。"
        )
        self.btn_copy_all_ws_json.setStyleSheet("""
            QPushButton#btn_copy_all_ws_json {
                background-color: #7C3AED;
                color: white;
                font-weight: bold;
                padding: 6px 10px;
                border-radius: 4px;
            }
            QPushButton#btn_copy_all_ws_json:hover {
                background-color: #6D28D9;
            }
            QPushButton#btn_copy_all_ws_json:pressed {
                background-color: #5B21B6;
            }
        """)
        self.btn_copy_all_ws_json.clicked.connect(
            lambda: self.copy_all_projects_tasks_json(feedback_button=self.btn_copy_all_ws_json)
        )
        sidebar_layout.addWidget(self.btn_copy_all_ws_json)

        self.btn_delete_project = QPushButton("🗑️ 删除选中项目")
        self.btn_delete_project.setObjectName("btn_delete_project")
        self.btn_delete_project.setStyleSheet("""
            QPushButton#btn_delete_project {
                background-color: #E57373;
                color: white;
            }
            QPushButton#btn_delete_project:hover {
                background-color: #EF5350;
            }
            QPushButton#btn_delete_project:pressed {
                background-color: #E53935;
            }
        """)
        self.btn_delete_project.clicked.connect(self.delete_selected_project)
        sidebar_layout.addWidget(self.btn_delete_project)

        sidebar_widget.setLayout(sidebar_layout)
        splitter.addWidget(sidebar_widget)

        # Right Panel (Detail Widget)
        self.detail_widget = ProjectDetailWidget()
        self.detail_widget.set_workspace_page(self)
        if getattr(self.main_window, "template_manager", None):
            self.detail_widget.set_template_manager(self.main_window.template_manager)
        if getattr(self.main_window, "config_manager", None):
            self.detail_widget.set_config_manager(self.main_window.config_manager)
        if getattr(self.main_window, "plugin_server", None):
            self.detail_widget.set_plugin_server(self.main_window.plugin_server)

        splitter.addWidget(self.detail_widget)
        splitter.setSizes([290, 910])

        root_layout.addWidget(splitter)

    def _apply_project_list_style(self):
        """Applies spacious individual card-box styling to the left project list (Light & Dark)."""
        from services.theme_manager import ThemeManager
        is_dark = ThemeManager.is_dark()
        if is_dark:
            hdr_bg = "#171E2E"
            hdr_bd = "#2A3550"
            hdr_fg = "#E2E8F0"
            list_bg = "#0D111A"
            list_bd = "#242D42"
            card_bg = "#171E2E"
            card_bd = "#2B3754"
            hover_bg = "#1E2942"
            hover_bd = "#3B82F6"
            sel_bg = "#1B2E4E"
            sel_bd = "#60A5FA"
        else:
            hdr_bg = "#F1F5F9"
            hdr_bd = "#CBD5E1"
            hdr_fg = "#1E293B"
            list_bg = "#F1F5F9"
            list_bd = "#CBD5E1"
            card_bg = "#FFFFFF"
            card_bd = "#CBD5E1"
            hover_bg = "#F8FAFF"
            hover_bd = "#93C5FD"
            sel_bg = "#EFF6FF"
            sel_bd = "#2563EB"

        if hasattr(self, "pipeline_box"):
            self.pipeline_box.setStyleSheet(
                f"QFrame#project_list_header {{"
                f"  background-color: {hdr_bg};"
                f"  border: 1px solid {hdr_bd};"
                f"  border-radius: 8px;"
                f"}}"
            )
        if hasattr(self, "lbl_project_list_title"):
            self.lbl_project_list_title.setStyleSheet(
                f"font-size: 13px; font-weight: 700; color: {hdr_fg}; background: transparent; border: none;"
            )
        if hasattr(self, "list_projects"):
            self.list_projects.setStyleSheet(f"""
                QListWidget#project_card_list {{
                    background-color: {list_bg};
                    border: 1px solid {list_bd};
                    border-radius: 8px;
                    padding: 4px 3px;
                    outline: none;
                }}
                QListWidget#project_card_list::item {{
                    background-color: {card_bg};
                    border: 1px solid {card_bd};
                    border-radius: 6px;
                    padding: 4px 8px;
                    font-size: 13px;
                }}
                QListWidget#project_card_list::item:hover {{
                    background-color: {hover_bg};
                    border: 1px solid {hover_bd};
                }}
                QListWidget#project_card_list::item:selected {{
                    background-color: {sel_bg};
                    border: 1.5px solid {sel_bd};
                    font-weight: 600;
                }}
                QListWidget#project_card_list::indicator {{
                    width: 14px;
                    height: 14px;
                    margin-right: 3px;
                }}
            """)

    def cleanup(self):
        """Stops background status scanning and cleans up detail widget threads."""
        if hasattr(self, "_rescan_debounce_timer") and self._rescan_debounce_timer:
            self._rescan_debounce_timer.stop()
        self._status_gen = getattr(self, "_status_gen", 0) + 1
        threads = list(getattr(self, "_status_threads", set()))
        cur = getattr(self, "_status_thread", None)
        if cur is not None and cur not in threads:
            threads.append(cur)
        for th in threads:
            if th is None:
                continue
            try:
                if th.isRunning():
                    th.requestInterruption()
                    th.wait(3000)
            except Exception:
                pass
        self._status_threads.clear()
        self._status_thread = None
        if getattr(self, "detail_widget", None):
            try:
                self.detail_widget.cleanup()
            except Exception:
                pass

    def _update_checked_count_label(self):
        if not hasattr(self, "lbl_project_list_title"):
            return
        total = self.list_projects.count()
        if total <= 0:
            self.lbl_project_list_title.setText("<b>项目列表 (Projects)</b>")
            return
        checked = sum(
            1 for i in range(total)
            if self.list_projects.item(i) is not None
            and self.list_projects.item(i).checkState() == Qt.CheckState.Checked
        )
        self.lbl_project_list_title.setText(f"<b>项目列表 ({checked}/{total})</b>")

    def _on_project_item_changed(self, item: QListWidgetItem):
        if self._updating_check_states or item is None:
            return
        p_val = item.data(Qt.ItemDataRole.UserRole)
        if not p_val:
            return
        p_key = self._norm_project_key(p_val)
        is_checked = (item.checkState() == Qt.CheckState.Checked)
        prev = self._checked_state_by_path.get(p_key)
        if prev is is_checked:
            return
        self._checked_state_by_path[p_key] = is_checked
        # If multiple items are currently highlighted and this item is among them, sync them too
        sel = self.list_projects.selectedItems()
        if len(sel) > 1 and item.isSelected():
            self._apply_batch_check_toggle(sel, is_checked)
            return
        self._persist_check_states()
        self._update_checked_count_label()

    def _apply_batch_check_toggle(self, items: list, checked: bool):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self._updating_check_states = True
        try:
            for it in items:
                if it is None:
                    continue
                it.setCheckState(state)
                p_val = it.data(Qt.ItemDataRole.UserRole)
                if p_val:
                    self._checked_state_by_path[self._norm_project_key(p_val)] = bool(checked)
        finally:
            self._updating_check_states = False
        self._persist_check_states()
        self._update_checked_count_label()

    def check_only_items(self, target_items: list):
        """只勾选指定的项目，其余全部取消勾选。"""
        target_keys = {
            self._norm_project_key(it.data(Qt.ItemDataRole.UserRole))
            for it in target_items
            if it is not None and it.data(Qt.ItemDataRole.UserRole)
        }
        self._updating_check_states = True
        try:
            for i in range(self.list_projects.count()):
                it = self.list_projects.item(i)
                if it is None:
                    continue
                p_val = it.data(Qt.ItemDataRole.UserRole)
                p_key = self._norm_project_key(p_val) if p_val else ""
                is_checked = p_key in target_keys
                it.setCheckState(Qt.CheckState.Checked if is_checked else Qt.CheckState.Unchecked)
                if p_key:
                    self._checked_state_by_path[p_key] = is_checked
        finally:
            self._updating_check_states = False
        self._persist_check_states()
        self._update_checked_count_label()

    def reload_projects_list(self):
        """Populates sidebar list from THIS workspace's storage_manager while preserving user check states & selection."""
        base_path = self.storage_manager.get_base_path()
        cur_bp_key = self._norm_project_key(base_path) if base_path else ""
        if cur_bp_key and cur_bp_key != self._last_base_path_key:
            if self._last_base_path_key:
                self._persist_check_states(self._last_base_path_key)
            self._last_base_path_key = cur_bp_key
            self._load_persisted_check_states(cur_bp_key)

        # Snapshot existing check states & selections BEFORE clearing ONLY when the displayed list
        # belongs to the same base_path (prevents stale items from an old folder polluting the new one).
        same_loaded_bp = (not cur_bp_key) or (self._loaded_base_path_key == cur_bp_key)
        prev_current_key = ""
        cur_item = self.list_projects.currentItem() if same_loaded_bp else None
        if cur_item and cur_item.data(Qt.ItemDataRole.UserRole):
            prev_current_key = self._norm_project_key(cur_item.data(Qt.ItemDataRole.UserRole))

        prev_selected_keys: set[str] = set()
        if same_loaded_bp:
            for it in self.list_projects.selectedItems():
                p_val = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
                if p_val:
                    prev_selected_keys.add(self._norm_project_key(p_val))

            for i in range(self.list_projects.count()):
                it = self.list_projects.item(i)
                p_val = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
                if p_val:
                    self._checked_state_by_path[self._norm_project_key(p_val)] = (
                        it.checkState() == Qt.CheckState.Checked
                    )

        projects = self.storage_manager.list_projects()
        from services.theme_manager import ThemeManager
        default_fg = ThemeManager.get_default_item_fg()

        self._updating_check_states = True
        self._project_item_by_path = {}
        live_keys: set[str] = set()
        restore_row = -1
        self.list_projects.blockSignals(True)
        self.list_projects.setUpdatesEnabled(False)
        try:
            self.list_projects.clear()
            for idx, p in enumerate(projects):
                label = f"●  {p['index_str']}  {p['col1']}"
                if p['col7']:
                    label += f" - {p['col7']}"

                p_key = self._norm_project_key(p['path'])
                live_keys.add(p_key)
                # Preserve prior user check state; default Checked ONLY for brand-new unseen projects
                is_checked = self._checked_state_by_path.get(p_key, True)
                self._checked_state_by_path[p_key] = is_checked

                item = QListWidgetItem(label)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if is_checked else Qt.CheckState.Unchecked)
                item.setData(Qt.ItemDataRole.UserRole, p['path'])
                item.setData(Qt.ItemDataRole.UserRole + 1, p)
                item.setForeground(default_fg)
                item.setSizeHint(QSize(0, 32))
                full_tip = label.replace("●", "").strip()
                item.setToolTip(full_tip)
                self.list_projects.addItem(item)
                self._project_item_by_path[str(p['path'])] = item
                if prev_current_key and p_key == prev_current_key:
                    restore_row = idx
                if p_key in prev_selected_keys:
                    item.setSelected(True)

            if restore_row >= 0:
                self.list_projects.setCurrentRow(restore_row)
                if prev_selected_keys:
                    # Re-apply multi-selection because setCurrentRow resets selection
                    for i in range(self.list_projects.count()):
                        it = self.list_projects.item(i)
                        pk = self._norm_project_key(it.data(Qt.ItemDataRole.UserRole)) if it else ""
                        it.setSelected(pk in prev_selected_keys)
        finally:
            self.list_projects.setUpdatesEnabled(True)
            self.list_projects.blockSignals(False)
            self._updating_check_states = False

        self._loaded_base_path_key = cur_bp_key

        # Prune deleted projects ONLY when the directory actually returned live items
        # (so a temporarily disconnected drive or unmounted folder never wipes saved unchecked states).
        if live_keys:
            stale = [k for k in self._checked_state_by_path if k not in live_keys]
            if stale:
                for k in stale:
                    self._checked_state_by_path.pop(k, None)
                self._persist_check_states(cur_bp_key)

        self._update_checked_count_label()
        self._start_project_status_scan(projects, base_path)

    def rescan_project_statuses(self, *, immediate: bool = False):
        if immediate or not hasattr(self, "_rescan_debounce_timer"):
            self._run_debounced_rescan()
            return
        self._rescan_debounce_timer.start()

    def _run_debounced_rescan(self):
        projects = self.storage_manager.list_projects()
        base_path = self.storage_manager.get_base_path()
        self._start_project_status_scan(projects, base_path)

    def _start_project_status_scan(self, projects, base_path):
        self._status_gen = getattr(self, "_status_gen", 0) + 1
        old = getattr(self, "_status_thread", None)
        if old is not None:
            try:
                if old.isRunning():
                    old.requestInterruption()
            except RuntimeError:
                pass
            self._status_thread = None
        if not projects:
            return
        cur_gen = self._status_gen
        mw = getattr(self, "main_window", None)
        worker = getattr(mw, "compute_worker", None) if mw is not None else None
        if worker is not None and len(projects) >= 8:
            from services.compute_tasks import compute_workspace_project_statuses
            paths_arg = [p["path"] for p in projects]
            base_arg = str(base_path or "")

            def _on_mp_done(payload, expected_gen=cur_gen, bp=base_arg):
                if expected_gen != getattr(self, "_status_gen", 0) or not isinstance(payload, dict):
                    return
                cache_rows = []
                for item in (payload.get("results") or []):
                    st = item.get("status")
                    p_str = item.get("path")
                    if p_str and isinstance(st, dict):
                        self._apply_project_status(expected_gen, p_str, st)
                        if bp:
                            cache_rows.append((
                                Path(p_str).name,
                                st.get("already", 0),
                                st.get("missing", 0),
                                st.get("pending", 0),
                            ))
                if bp and cache_rows:
                    try:
                        db = self.storage_manager._get_index_db()
                        if hasattr(db, "batch_update_project_status_cache"):
                            db.batch_update_project_status_cache(bp, cache_rows)
                        else:
                            for pid, a, m, pe in cache_rows:
                                db.update_project_status_cache(bp, pid, already=a, missing=m, pending=pe)
                    except Exception:
                        pass

            def _on_mp_err(_exc, expected_gen=cur_gen):
                if expected_gen == getattr(self, "_status_gen", 0):
                    self._start_thread_status_scan(expected_gen, projects, base_path)

            try:
                worker.submit(
                    compute_workspace_project_statuses,
                    paths_arg,
                    base_arg,
                    on_done=_on_mp_done,
                    on_error=_on_mp_err,
                )
                return
            except Exception:
                pass
        self._start_thread_status_scan(cur_gen, projects, base_path)

    def _start_thread_status_scan(self, scan_gen, projects, base_path):
        th = _StatusThread(scan_gen, [p['path'] for p in projects], base_path, self)
        self._status_threads.add(th)
        th.status_signal.connect(self._apply_project_status)

        def _on_status_done(t=th):
            self._status_threads.discard(t)
            if getattr(self, "_status_thread", None) is t:
                self._status_thread = None
            try:
                t.deleteLater()
            except RuntimeError:
                pass

        th.finished.connect(_on_status_done)
        self._status_thread = th
        th.start()

    def _apply_item_status_visual(self, item, st: dict, default_fg, is_dark: bool):
        missing, pending, already, rate = st["missing"], st["pending"], st["already"], st["rate"]
        base_name = item.text().replace("●", "").strip()
        if missing > 0:
            item.setForeground(QColor("#F87171" if is_dark else "#DC2626"))
            item.setToolTip(f"{base_name}\n❌ 缺失 {missing} 个视频片段")
        elif rate >= 100.0 and pending == 0 and already > 0:
            item.setForeground(QColor("#FBBF24" if is_dark else "#D97706"))
            item.setToolTip(f"{base_name}\n✅ 视频已全部归位且无缺失")
        elif pending > 0:
            item.setForeground(default_fg)
            item.setToolTip(f"{base_name}\n⚠️ 包含 {pending} 个未归位视频")
        else:
            item.setForeground(default_fg)
            item.setToolTip(base_name)

    def _apply_project_status(self, gen, path, st):
        if gen != getattr(self, "_status_gen", 0):
            return
        from services.theme_manager import ThemeManager
        default_fg = ThemeManager.get_default_item_fg()
        is_dark = ThemeManager.is_dark()
        item_map = getattr(self, "_project_item_by_path", None)
        item = item_map.get(str(path)) if isinstance(item_map, dict) else None
        if item is not None:
            try:
                if str(item.data(Qt.ItemDataRole.UserRole)) != str(path):
                    item = None
            except RuntimeError:
                item = None
        if item is None:
            for i in range(self.list_projects.count()):
                cand = self.list_projects.item(i)
                if str(cand.data(Qt.ItemDataRole.UserRole)) == str(path):
                    item = cand
                    if isinstance(item_map, dict):
                        item_map[str(path)] = cand
                    break
        if item is None:
            return
        item.setData(Qt.ItemDataRole.UserRole + 2, dict(st))
        self._apply_item_status_visual(item, st, default_fg, is_dark)

    def refresh_theme_colors(self):
        self._apply_project_list_style()
        from services.theme_manager import ThemeManager
        default_fg = ThemeManager.get_default_item_fg()
        is_dark = ThemeManager.is_dark()
        if self.list_projects.count() > 0:
            self.list_projects.setUpdatesEnabled(False)
            try:
                for i in range(self.list_projects.count()):
                    it = self.list_projects.item(i)
                    if it is None:
                        continue
                    cached_st = it.data(Qt.ItemDataRole.UserRole + 2)
                    if isinstance(cached_st, dict) and "missing" in cached_st:
                        self._apply_item_status_visual(it, cached_st, default_fg, is_dark)
                    else:
                        it.setForeground(default_fg)
            finally:
                self.list_projects.setUpdatesEnabled(True)
        elif self.storage_manager.get_base_path():
            self.reload_projects_list()
        if self.detail_widget and self.detail_widget.project_model:
            for r in list(getattr(self.detail_widget, "copied_rows", [])):
                self.detail_widget.change_row_color(r, copied=True)

    def select_all_projects(self):
        self._updating_check_states = True
        try:
            for i in range(self.list_projects.count()):
                it = self.list_projects.item(i)
                if it is None:
                    continue
                it.setCheckState(Qt.CheckState.Checked)
                p_val = it.data(Qt.ItemDataRole.UserRole)
                if p_val:
                    self._checked_state_by_path[self._norm_project_key(p_val)] = True
        finally:
            self._updating_check_states = False
        self._persist_check_states()
        self._update_checked_count_label()

    def deselect_all_projects(self):
        self._updating_check_states = True
        try:
            for i in range(self.list_projects.count()):
                it = self.list_projects.item(i)
                if it is None:
                    continue
                it.setCheckState(Qt.CheckState.Unchecked)
                p_val = it.data(Qt.ItemDataRole.UserRole)
                if p_val:
                    self._checked_state_by_path[self._norm_project_key(p_val)] = False
        finally:
            self._updating_check_states = False
        self._persist_check_states()
        self._update_checked_count_label()

    def on_project_clicked(self, item):
        mods = QGuiApplication.keyboardModifiers()
        if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        if path:
            self.detail_widget.set_project(path)

    def on_project_double_clicked(self, item):
        if not item:
            return
        full_name = item.text().replace("●", "").strip()
        full_name = re.sub(r' +', ' ', full_name)
        QGuiApplication.clipboard().setText(full_name)
        QToolTip.showText(QCursor.pos(), f"已复制完整项目名称:\n{full_name}", self)

    def show_project_context_menu(self, pos):
        item = self.list_projects.itemAt(pos)
        if not item:
            return
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                padding: 4px;
            }
            QMenu::item {
                padding: 6px 20px 6px 10px;
                font-size: 13px;
                color: #5D4037;
            }
            QMenu::item:selected {
                background-color: #FFE0B2;
                border-radius: 3px;
            }
        """)
        sel_items = self.list_projects.selectedItems()
        if item not in sel_items:
            sel_items = [item]
        sel_cnt = len(sel_items)

        act_check_sel = menu.addAction(f"✅ 勾选选中的 {sel_cnt} 个项目" if sel_cnt > 1 else "✅ 勾选此项目")
        act_uncheck_sel = menu.addAction(f"⬜ 取消勾选选中的 {sel_cnt} 个项目" if sel_cnt > 1 else "⬜ 取消勾选此项目")
        act_only_sel = menu.addAction(f"🎯 仅勾选这 {sel_cnt} 个项目（其余取消）" if sel_cnt > 1 else "🎯 仅勾选此项目（其余取消）")
        menu.addSeparator()
        act_table_import = menu.addAction("📋 表格复制导入断行文案与图片")
        act_edit_meta = menu.addAction("📝 批量/单独编辑任务信息（段落/标题/电话卡）...")
        menu.addSeparator()
        act_rename = menu.addAction("✏️ 重命名项目 (Rename)")
        act_copy_name = menu.addAction("📋 复制完整项目名称 (Copy Full Name)")
        menu.addSeparator()
        act_delete = menu.addAction(f"🗑️ 删除选中的 {sel_cnt} 个项目 (Delete)" if sel_cnt > 1 else "🗑️ 删除项目 (Delete)")

        action = menu.exec(self.list_projects.mapToGlobal(pos))
        if action == act_check_sel:
            self._apply_batch_check_toggle(sel_items, True)
        elif action == act_uncheck_sel:
            self._apply_batch_check_toggle(sel_items, False)
        elif action == act_only_sel:
            self.check_only_items(sel_items)
        elif action == act_table_import:
            self.list_projects.setCurrentItem(item)
            self.on_project_clicked(item)
            self.detail_widget.open_table_paste_import_dialog()
        elif action == act_edit_meta:
            self.list_projects.setCurrentItem(item)
            self.open_project_metadata_editor()
        elif action == act_rename:
            self.rename_project(item)
        elif action == act_copy_name:
            self.on_project_double_clicked(item)
        elif action == act_delete:
            self.delete_selected_project()

    def open_project_metadata_editor(self):
        """Opens the dialog to inspect and edit extra imported fields for all projects in this workspace."""
        has_projects = self.list_projects.count() > 0
        if not has_projects and getattr(self, "storage_manager", None):
            try:
                has_projects = bool(self.storage_manager.list_projects())
            except Exception:
                has_projects = False
        if not has_projects:
            QMessageBox.information(
                self,
                "暂无项目",
                "当前工作区还没有已导入的任务项目。\n\n请先点击「导入」创建任务后，再查看或修改任务扩展信息。",
            )
            return

        from views.project_metadata_editor_dialog import ProjectMetadataEditorDialog
        cm = getattr(self.main_window, "config_manager", None) if getattr(self, "main_window", None) else None
        dialog = ProjectMetadataEditorDialog(self, config_manager=cm, parent=self)
        dialog.exec()

    def rename_project(self, item):
        project_path_str = item.data(Qt.ItemDataRole.UserRole)
        if not project_path_str:
            return
        path = Path(project_path_str)
        if not path.exists():
            return
        try:
            model = ProjectModel(path)
            old_index = model.index
            old_name = model.col1_name
            old_notes = model.col7_notes
        except Exception as e:
            QMessageBox.critical(self, "错误", f"读取项目信息失败: {e}")
            return

        dialog = RenameProjectDialog(old_index, old_name, old_notes, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            new_index, new_name, new_notes = dialog.get_values()
            if not new_name:
                QMessageBox.warning(self, "警告", "项目名称不能为空！")
                return
            try:
                model.index = new_index
                model.col1_name = new_name
                model.col7_notes = new_notes
                model.save()

                invalid_chars = '<>:"/\\|?*'
                c1 = "".join(c for c in new_name if c not in invalid_chars).strip()[:50]
                c7 = "".join(c for c in new_notes if c not in invalid_chars).strip()[:50]

                new_dir_name = f"{new_index:02d}_{c1}_{c7}-flow"
                new_dir_path = path.parent / new_dir_name

                target_path = path
                if new_dir_path != path and not new_dir_path.exists():
                    try:
                        old_k = self._norm_project_key(path)
                        was_checked = self._checked_state_by_path.get(old_k, item.checkState() == Qt.CheckState.Checked)
                        path.rename(new_dir_path)
                        target_path = new_dir_path
                        self._checked_state_by_path.pop(old_k, None)
                        self._checked_state_by_path[self._norm_project_key(new_dir_path)] = was_checked
                        self._persist_check_states()
                        model.project_dir = new_dir_path
                        model.project_id = new_dir_name
                        model.save()
                    except Exception as e:
                        print(f"Directory rename failed, metadata updated: {e}")

                self.reload_projects_list()

                current_active = self.detail_widget.project_path
                if current_active and (Path(current_active) == path or Path(current_active) == target_path):
                    self.detail_widget.set_project(target_path)

                QMessageBox.information(self, "成功", "项目基本信息修改成功！")
            except Exception as e:
                QMessageBox.critical(self, "错误", f"修改项目失败: {e}")

    def delete_selected_project(self):
        sel_items = list(self.list_projects.selectedItems())
        if not sel_items:
            cur = self.list_projects.currentItem()
            if cur is not None:
                sel_items = [cur]
        if not sel_items:
            QMessageBox.warning(self, "提示", "请先在列表中选择要删除的项目！")
            return

        targets = []
        for it in sel_items:
            p_str = it.data(Qt.ItemDataRole.UserRole)
            if p_str:
                targets.append(Path(p_str))
        if not targets:
            return

        if len(targets) == 1:
            confirm_msg = (
                f"确定要永久删除项目【{targets[0].name}】吗？\n\n"
                "这将会永久删除该项目的文件夹及所有已下载的素材资源，此操作无法撤销！"
            )
        else:
            preview = "\n".join(f"• {p.name}" for p in targets[:8])
            if len(targets) > 8:
                preview += f"\n• ... 以及其他 {len(targets) - 8} 个项目"
            confirm_msg = (
                f"确定要永久删除以下 {len(targets)} 个项目吗？\n\n{preview}\n\n"
                "这将会永久删除这些项目的文件夹及所有已下载的素材资源，此操作无法撤销！"
            )

        reply = QMessageBox.question(
            self, "确认删除", confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )

        if reply != QMessageBox.StandardButton.Yes:
            return

        base = self.storage_manager.base_path.resolve() if self.storage_manager.base_path else None
        deleted = 0
        errors = []
        for project_path in targets:
            project_id = project_path.name
            if self.main_window and hasattr(self.main_window, "stop_project_download"):
                self.main_window.stop_project_download(project_path)
            try:
                resolved_target = project_path.resolve()
                if not base or not resolved_target.is_relative_to(base) or resolved_target == base:
                    errors.append(f"{project_id}（安全拦截：不在本工作区目录内）")
                    continue

                if resolved_target.exists() and resolved_target.is_dir():
                    shutil.rmtree(resolved_target)

                subtitles_dir = project_path.parent / "字幕"
                subtitle_file_path = subtitles_dir / f"{project_id}.txt"
                if subtitle_file_path.exists():
                    subtitle_file_path.unlink()

                if self.detail_widget.project_path and Path(self.detail_widget.project_path).resolve() == resolved_target:
                    self.detail_widget.reset_to_no_selection()

                self._checked_state_by_path.pop(self._norm_project_key(project_path), None)
                self._persist_check_states()
                deleted += 1
            except Exception as e:
                errors.append(f"{project_id} ({e})")

        self.reload_projects_list()
        mw = self.main_window
        br_tab = (mw._get_loaded_tab("batch_reels") if hasattr(mw, "_get_loaded_tab") else getattr(mw, "batch_reels_tab", None)) if mw else None
        if br_tab is not None:
            try:
                br_tab._sync_archived_projects_to_reels()
            except Exception:
                pass
        if errors:
            QMessageBox.warning(self, "部分删除失败", f"已删除 {deleted} 个项目，以下 {len(errors)} 个失败：\n" + "\n".join(errors[:6]))
        elif deleted == 1:
            QMessageBox.information(self, "成功", f"项目【{targets[0].name}】已成功删除！")
        elif deleted > 1:
            QMessageBox.information(self, "成功", f"已成功删除 {deleted} 个项目！")

    def ensure_active_project_selected(self) -> bool:
        if self.detail_widget and self.detail_widget.project_path:
            return True
        if self.list_projects.count() > 0:
            item = self.list_projects.currentItem() or self.list_projects.item(0)
            if item:
                self.list_projects.setCurrentItem(item)
                self.on_project_clicked(item)
                return bool(self.detail_widget.project_path)
        QMessageBox.information(self, "提示", "请先在左侧项目列表中选择一个项目（或先导入项目）！")
        return False

    def get_checked_project_items(self) -> list[tuple[str, str]]:
        """严格返回当前左侧项目列表中实际打勾的项目（未打勾任何项时返回空列表）。"""
        checked_items: list[tuple[str, str]] = []
        for i in range(self.list_projects.count()):
            it = self.list_projects.item(i)
            if it is None or it.checkState() != Qt.CheckState.Checked:
                continue
            path = it.data(Qt.ItemDataRole.UserRole)
            if not path:
                continue
            label = it.text().replace("●", "").strip()
            checked_items.append((path, label))
        return checked_items

    def get_checked_project_paths(self) -> set[str]:
        """返回当前已勾选项目的规范化路径集合。"""
        return {self._norm_project_key(p) for p, _ in self.get_checked_project_items()}

    def collect_export_project_items(self, *, fallback_to_all: bool = False):
        """收集本项目管理页下已打勾的项目；默认严格遵循勾选状态，不自动把空选误当全选。"""
        checked_items = self.get_checked_project_items()
        if checked_items or not fallback_to_all:
            return checked_items
        all_items = []
        for i in range(self.list_projects.count()):
            it = self.list_projects.item(i)
            path = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if not path:
                continue
            label = it.text().replace("●", "").strip()
            all_items.append((path, label))
        return all_items

    def copy_all_projects_tasks_json(self, feedback_button=None, silent_prompts: bool = False):
        """将该「项目管理」页下所有勾选项目的所有未完成小任务合并复制为一份 JSON。"""
        items = self.get_checked_project_items()
        if not items:
            if not silent_prompts:
                if self.list_projects.count() > 0:
                    QMessageBox.information(self, "未勾选项目", f"【{self.workspace_name}】当前未勾选任何项目，请先在左侧项目列表中勾选需要导出的任务！")
                else:
                    QMessageBox.information(self, "提示", f"【{self.workspace_name}】下没有任何项目，请先导入项目！")
            return None

        cm = getattr(self.main_window, "config_manager", None)
        tm = getattr(self.main_window, "template_manager", None)
        if cm:
            cm.load()

        if not silent_prompts:
            default_aspect = getattr(cm, "default_aspect_ratio", "9:16") if cm else "9:16"
            if default_aspect == "16:9":
                reply = QMessageBox.question(
                    self,
                    "🚨 画幅尺寸确认提醒 (16:9 横屏)",
                    "⚠️ 当前【规则设置】中的默认画面尺寸为 16:9（横屏）！\n\n"
                    "请确认本次复制的已勾选项目任务 JSON 是否确实需要 16:9 横屏尺寸？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return None

        open_proj = None
        if self.detail_widget and self.detail_widget.project_path and self.detail_widget.project_model:
            try:
                self.detail_widget.project_model.save()
            except Exception:
                pass
            overrides = (
                self.detail_widget.get_live_batch_overrides()
                if hasattr(self.detail_widget, "get_live_batch_overrides")
                else {}
            )
            open_proj = (str(self.detail_widget.project_path), overrides)

        res = collect_workspace_all_tasks_json(
            items,
            template_manager=tm,
            config_manager=cm,
            open_project=open_proj,
        )

        # 若存在尚未设置提示词模板的项目，弹窗让用户一次性指定默认模板后重新收集
        if res["missing_template_projects"] and not silent_prompts:
            if not tm or not tm.templates:
                QMessageBox.warning(self, "提示", "尚未配置任何提示词模板，请先在顶部「⚙️ 描述词预设」中添加模板。")
                return None
            default_tpl_id = (
                self.detail_widget.combo_templates.currentData()
                if self.detail_widget and hasattr(self.detail_widget, "combo_templates")
                else ""
            ) or ""
            default_mot_id = (
                self.detail_widget.combo_motions.currentData()
                if self.detail_widget and hasattr(self.detail_widget, "combo_motions")
                else ""
            ) or ""
            dlg = _FallbackTemplateDialog(
                res["missing_template_projects"],
                tm,
                default_tpl_id=default_tpl_id,
                default_motion_id=default_mot_id,
                parent=self,
            )
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return None
            fb_tpl, fb_mot = dlg.get_selection()
            res = collect_workspace_all_tasks_json(
                items,
                template_manager=tm,
                config_manager=cm,
                open_project=open_proj,
                fallback_tpl_id=fb_tpl,
                fallback_motion_id=fb_mot,
                save_fallback_on_missing=True,
            )
            if self.detail_widget and self.detail_widget.project_model:
                try:
                    self.detail_widget.set_project(self.detail_widget.project_path)
                except Exception:
                    pass

        err_projects = res.get("other_error_projects", []) + (res.get("missing_template_projects", []) if silent_prompts else [])
        if err_projects:
            preview_errs = "\n".join(f"• {lbl}：{err}" for _p, lbl, err in err_projects[:8])
            if len(err_projects) > 8:
                preview_errs += f"\n• ... 以及其他 {len(err_projects) - 8} 个项目"
            if not res["tasks"]:
                if not silent_prompts:
                    QMessageBox.warning(self, "无法导出", f"以下项目暂未准备就绪：\n\n{preview_errs}")
                return res
            if not silent_prompts:
                ans = QMessageBox.question(
                    self,
                    "部分项目未就绪",
                    f"以下 {len(err_projects)} 个项目存在未关联图片等问题：\n\n{preview_errs}\n\n"
                    f"是否跳过这些项目，仅复制其余 {res['ready_projects']} 个就绪项目的共 {len(res['tasks'])} 条任务？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return None

        tasks = res.get("tasks") or []
        if not tasks:
            if not silent_prompts:
                if res.get("completed_projects", 0) > 0:
                    QMessageBox.information(
                        self, "无需导出",
                        f"【{self.workspace_name}】下选中项目的视频已全部生成完成"
                        f"（已自动跳过 {res['skipped_segments']} 个已完成视频片段），没有需要新生成的任务！"
                    )
                else:
                    QMessageBox.information(self, "提示", "没有可导出的有效任务。")
            return res

        try:
            json_str = json.dumps(tasks, indent=2, ensure_ascii=False)
            QGuiApplication.clipboard().setText(json_str)
        except Exception as e:
            if not silent_prompts:
                QMessageBox.critical(self, "错误", f"复制已勾选项目 JSON 失败: {e}")
            return None

        if feedback_button is not None:
            orig_text = getattr(feedback_button, "_orig_btn_text", None) or feedback_button.text()
            feedback_button._orig_btn_text = orig_text
            feedback_button.setText(f"✓ 已复制 {len(tasks)} 条 ({res['ready_projects']}项目)")

            def _restore_btn(b=feedback_button, txt=orig_text):
                try:
                    b.setText(txt)
                except RuntimeError:
                    pass

            QTimer.singleShot(3500, _restore_btn)

        if not silent_prompts:
            base_dir = self.storage_manager.get_base_path() or ""
            skip_note = f"\n• 已自动跳过已完成片段：{res['skipped_segments']} 条" if res["skipped_segments"] > 0 else ""
            QMessageBox.information(
                self,
                "复制勾选项目 JSON 成功",
                f"✅ 已复制【{self.workspace_name}】下已勾选就绪项目的任务 JSON 到剪贴板！\n\n"
                f"• 所属存储路径：{base_dir}\n"
                f"• 纳入大项目数：{res['ready_projects']} 个\n"
                f"• 合计小任务数：{len(tasks)} 条{skip_note}\n\n"
                f"可在浏览器插件中一键粘贴导入运行。",
            )
        return res

    # ── 口播项目管理 -> Antigravity 全局 AI 队列（单队列批量打包：选预设 / 设计标题卡） ──
    def enqueue_ai_select_presets(self, *, silent_prompts: bool = False) -> dict:
        """将当前勾选的全部项目打包为【1 个】全局 Antigravity AI 队列任务一次完成选预设。"""
        from services.agy_stage_prompts import STAGE_PROJECT_SELECT_PRESETS

        runner = getattr(self.main_window, "agy_runner", None)
        if runner is None:
            if not silent_prompts:
                QMessageBox.warning(self, "未就绪", "全局 Antigravity AI 调度器尚未初始化，请先在顶部「🤖 AI配置」检查设置。")
            return {"queued": 0, "project_count": 0, "skipped_dup": 0, "errors": ["agy_runner unavailable"]}

        items = self.get_checked_project_items()
        if not items:
            if not silent_prompts:
                if self.list_projects.count() > 0:
                    QMessageBox.information(self, "未勾选项目", f"【{self.workspace_name}】当前未勾选任何项目，请先在左侧项目列表中勾选需要 AI 选预设的任务！")
                else:
                    QMessageBox.information(self, "提示", f"【{self.workspace_name}】下暂无可处理的项目。")
            return {"queued": 0, "project_count": 0, "skipped_dup": 0, "errors": []}

        batch_projects = []
        for proj_path, label in items:
            pdir = Path(proj_path)
            batch_projects.append({
                "project_id": pdir.name,
                "project_dir": str(pdir.resolve()),
                "label": label,
            })

        base_dir = self.storage_manager.get_base_path()
        if len(batch_projects) == 1:
            job_name = batch_projects[0]["project_id"]
            job_dir = batch_projects[0]["project_dir"]
            ctx = {
                "workspace_id": self.workspace_id,
                "project_id": batch_projects[0]["project_id"],
                "project_dir": job_dir,
                "projects": batch_projects,
            }
        else:
            sig = "|".join(sorted(p["project_id"] for p in batch_projects))
            dedup_hash = hashlib.sha1(f"{self.workspace_id}:presets:{sig}".encode("utf-8")).hexdigest()[:12]
            job_name = f"批量选预设({len(batch_projects)}个): {batch_projects[0]['project_id']} 等"
            job_dir = str(Path(base_dir).resolve()) if base_dir else batch_projects[0]["project_dir"]
            ctx = {
                "workspace_id": self.workspace_id,
                "project_id": batch_projects[0]["project_id"],
                "project_dir": job_dir,
                "projects": batch_projects,
                "batch_dedup_key": f"presets_{dedup_hash}",
            }

        queued = 0
        skipped_dup = 0
        errors: list[str] = []
        snap = None
        try:
            snap = runner.submit_stage(
                STAGE_PROJECT_SELECT_PRESETS,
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

        if hasattr(self.main_window, "_refresh_global_ai_queue_bar"):
            try:
                self.main_window._refresh_global_ai_queue_bar()
            except Exception:
                pass

        if not silent_prompts:
            if errors and queued == 0:
                QMessageBox.warning(self, "入队失败", "无法加入 AI 选预设队列：\n\n" + "\n".join(errors[:6]))
            elif skipped_dup and queued == 0:
                QMessageBox.information(self, "已在队列中", f"所选的 {len(batch_projects)} 个项目选预设批量任务已在 AI 队列中等待或运行，无需重复提交。")
            else:
                lines = [
                    f"✅ 已将勾选的 {len(batch_projects)} 个项目打包为【1 个全局 AI 队列任务】（口播 · AI 自动选择预设）！",
                    "• AI 将在同一次任务中一次性完成全部勾选项目的模板、运镜与配图选择并自动写回。",
                    "\n可在顶部 AI 队列栏实时查看进度，完成后会自动刷新预设与界面。",
                ]
                QMessageBox.information(self, "AI 批量选预设已入队", "\n".join(lines))
        return {
            "queued": queued,
            "project_count": len(batch_projects),
            "skipped_dup": skipped_dup,
            "errors": errors,
            "job": snap,
        }

    def enqueue_ai_design_title_cards(self, *, silent_prompts: bool = False) -> dict:
        """将当前勾选且包含「标题与备注」的全部项目打包为【1 个】全局 AI 队列任务一次批量设计 Canva 标题卡。"""
        from services.agy_stage_prompts import STAGE_REELS_DESIGN_TITLE_CARD
        from services.reels_card_helper import (
            extract_canva_template_name,
            extract_title_spoken_text,
            get_daily_title_cards_dir,
            suggest_title_card_output_path,
        )

        runner = getattr(self.main_window, "agy_runner", None)
        if runner is None:
            if not silent_prompts:
                QMessageBox.warning(self, "未就绪", "全局 Antigravity AI 调度器尚未初始化，请先在顶部「🤖 AI配置」检查设置。")
            return {"queued": 0, "project_count": 0, "skipped_empty": 0, "skipped_dup": 0, "errors": ["agy_runner unavailable"]}

        items = self.get_checked_project_items()
        if not items:
            if not silent_prompts:
                if self.list_projects.count() > 0:
                    QMessageBox.information(self, "未勾选项目", f"【{self.workspace_name}】当前未勾选任何项目，请先在左侧项目列表中勾选需要制作标题卡的任务！")
                else:
                    QMessageBox.information(self, "提示", f"【{self.workspace_name}】下暂无可处理的项目。")
            return {"queued": 0, "project_count": 0, "skipped_empty": 0, "skipped_dup": 0, "errors": []}

        cm = getattr(self.main_window, "config_manager", None)
        if cm:
            try:
                cm.load()
            except Exception:
                pass
        title_cards_dir = str(getattr(cm, "reels_title_cards_dir", "") or "").strip()
        daily_title_cards_dir = get_daily_title_cards_dir(title_cards_dir)
        if daily_title_cards_dir is not None:
            try:
                daily_title_cards_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
        daily_dir_str = str(daily_title_cards_dir) if daily_title_cards_dir is not None else ""

        valid_cards: list[dict] = []
        skipped_empty = 0
        errors: list[str] = []

        for proj_path, _label in items:
            pdir = Path(proj_path)
            proj_id = pdir.name
            try:
                pm = ProjectModel(pdir)
                tb = str(getattr(pm, "title_brief", "") or "").strip()
                if not tb:
                    skipped_empty += 1
                    continue
                spoken = str(getattr(pm, "title_spoken_text", "") or "").strip() or extract_title_spoken_text(tb)
                suggested_png = suggest_title_card_output_path(
                    proj_id, title_cards_dir=title_cards_dir, project_dir=pdir
                )
                canva_tpl = extract_canva_template_name(
                    proj_id,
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
                    "workspace_id": self.workspace_id,
                    "project_id": proj_id,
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
                errors.append(f"{proj_id}: {exc}")

        queued = 0
        skipped_dup = 0
        snap = None
        if valid_cards:
            base_dir = self.storage_manager.get_base_path()
            if len(valid_cards) == 1:
                c0 = valid_cards[0]
                job_name = c0["project_id"]
                job_dir = c0["project_dir"]
                ctx = dict(c0)
                ctx["projects"] = valid_cards
            else:
                sig = "|".join(sorted(c["project_id"] for c in valid_cards))
                dedup_hash = hashlib.sha1(f"{self.workspace_id}:titlecards:{sig}".encode("utf-8")).hexdigest()[:12]
                job_name = f"批量标题卡({len(valid_cards)}张): {valid_cards[0]['project_id']} 等"
                job_dir = str(Path(base_dir).resolve()) if base_dir else valid_cards[0]["project_dir"]
                ctx = {
                    "workspace_id": self.workspace_id,
                    "project_id": valid_cards[0]["project_id"],
                    "project_dir": job_dir,
                    "title_cards_dir": daily_dir_str or valid_cards[0]["title_cards_dir"],
                    "projects": valid_cards,
                    "batch_dedup_key": f"titlecards_{dedup_hash}",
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

        if hasattr(self.main_window, "_refresh_global_ai_queue_bar"):
            try:
                self.main_window._refresh_global_ai_queue_bar()
            except Exception:
                pass

        if not silent_prompts:
            if not valid_cards and not errors:
                QMessageBox.information(
                    self,
                    "未检测到待设计标题",
                    f"勾选的 {len(items)} 个项目均未填写「🏷️ 标题与备注」。\n\n"
                    "请在「新建导入」或顶栏「任务信息」弹窗中填写「标题与备注」后再提交。",
                )
            elif errors and queued == 0:
                QMessageBox.warning(self, "入队失败", "无法加入 AI 标题卡队列：\n\n" + "\n".join(errors[:6]))
            elif skipped_dup and queued == 0:
                QMessageBox.information(self, "已在队列中", f"所选的 {len(valid_cards)} 张标题卡批量任务已在 AI 队列中等待或运行，无需重复提交。")
            else:
                lines = [
                    f"✅ 已将 {len(valid_cards)} 张标题卡打包为【1 个全局 AI 队列任务】（Reels · AI 设计标题卡片）！",
                    "• AI 将在同一次会话中通过 Canva MCP 批量制作全部透明 PNG 标题卡并逐一回填。",
                ]
                if skipped_empty:
                    lines.append(f"• 已自动跳过未填写标题备注的项目：{skipped_empty} 个")
                if errors:
                    lines.append(f"• 部分项目读取失败：{len(errors)} 个（{errors[0]}）")
                QMessageBox.information(self, "AI 批量设计标题卡片已入队", "\n".join(lines))
        return {
            "queued": queued,
            "project_count": len(valid_cards),
            "skipped_empty": skipped_empty,
            "skipped_dup": skipped_dup,
            "errors": errors,
            "job": snap,
        }
