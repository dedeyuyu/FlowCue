# -*- coding: utf-8 -*-
"""Google Flow 语音库管理与自定义语音添加弹窗（支持内置语音快速选用 + 自定义语音增删）。"""
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QListWidget, QListWidgetItem, QMessageBox, QGroupBox, QWidget,
)
from PyQt6.QtCore import Qt


class FlowVoiceManagerDialog(QDialog):
    """Dialog for adding/removing custom Google Flow voices and selecting a voice for a project."""

    def __init__(self, config_manager, current_voice: str = "", parent=None):
        super().__init__(parent)
        self.cm = config_manager
        self.selected_voice_name = str(current_voice or "").strip()
        self.selected_voice_style = ""
        self.setWindowTitle("🎤 管理与添加自定义语音 (Google Flow 素材模式)")
        self.resize(520, 460)
        self._init_ui()
        self._reload_lists()

    def _init_ui(self):
        self.setStyleSheet("""
            QDialog {
                background-color: #FAF6F0;
                color: #5D4037;
                font-family: "Segoe UI", "Microsoft YaHei", sans-serif;
            }
            QGroupBox {
                font-weight: bold;
                font-size: 12px;
                border: 1px solid #D7CCC8;
                border-radius: 6px;
                margin-top: 8px;
                padding-top: 12px;
                background-color: white;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                subcontrol-position: top left;
                padding: 0 6px;
                color: #5D4037;
            }
            QLabel { font-size: 12px; color: #5D4037; }
            QLineEdit {
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                padding: 5px 8px;
                font-size: 12px;
                color: #3E2723;
            }
            QLineEdit:focus { border: 1px solid #E0A96D; }
            QListWidget {
                background-color: #FFFDF9;
                border: 1px solid #EFEBE9;
                border-radius: 4px;
                font-size: 12px;
                color: #3E2723;
            }
            QListWidget::item { padding: 5px 8px; }
            QListWidget::item:selected { background-color: #FFE0B2; color: #5D4037; }
            QPushButton {
                background-color: #E0A96D;
                color: white;
                border: none;
                border-radius: 4px;
                padding: 6px 12px;
                font-size: 12px;
                font-weight: bold;
            }
            QPushButton:hover { background-color: #D2904C; }
        """)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        hint = QLabel(
            "💡 在 Google Flow「素材模式 (Ingredients)」下，可先添加图片再自动点击「语音」搜索语音名称并添加到提示。\n"
            "每个大任务（项目）可独立选择一个内置或自定义语音名称。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #0284C7; font-size: 11px;")
        lay.addWidget(hint)

        # Section 1: Add Custom Voice
        grp_add = QGroupBox("➕ 添加自定义语音（输入 Google Flow 中的语音名称）")
        add_lay = QVBoxLayout(grp_add)
        add_lay.setContentsMargins(10, 10, 10, 10)
        add_lay.setSpacing(6)

        row_name = QHBoxLayout()
        row_name.addWidget(QLabel("语音名称*:"))
        self.txt_voice_name = QLineEdit()
        self.txt_voice_name.setPlaceholderText("例如：Achernar、Kore 或您在 Flow 中自建的语音名称...")
        self.txt_voice_name.returnPressed.connect(self._on_add_and_use)
        row_name.addWidget(self.txt_voice_name, stretch=1)
        add_lay.addLayout(row_name)

        row_style = QHBoxLayout()
        row_style.addWidget(QLabel("演绎风格:"))
        self.txt_voice_style = QLineEdit()
        self.txt_voice_style.setPlaceholderText("选填：对应 Flow 的「自定义演绎风格」，留空则不填写")
        row_style.addWidget(self.txt_voice_style, stretch=1)
        add_lay.addLayout(row_style)

        row_add_btns = QHBoxLayout()
        row_add_btns.addStretch()
        self.btn_add_only = QPushButton("💾 保存到语音库")
        self.btn_add_only.setStyleSheet("background-color: #0284C7; color: white;")
        self.btn_add_only.clicked.connect(self._on_add_only)
        row_add_btns.addWidget(self.btn_add_only)

        self.btn_add_and_use = QPushButton("✅ 保存并选用此语音")
        self.btn_add_and_use.setStyleSheet("background-color: #10B981; color: white;")
        self.btn_add_and_use.clicked.connect(self._on_add_and_use)
        row_add_btns.addWidget(self.btn_add_and_use)
        add_lay.addLayout(row_add_btns)

        lay.addWidget(grp_add)

        # Section 2: Saved Custom Voices List
        grp_list = QGroupBox("⭐ 已保存的自定义语音（双击直接选用）")
        list_lay = QVBoxLayout(grp_list)
        list_lay.setContentsMargins(10, 10, 10, 10)
        list_lay.setSpacing(6)

        self.list_custom = QListWidget()
        self.list_custom.itemDoubleClicked.connect(self._on_custom_item_double_clicked)
        list_lay.addWidget(self.list_custom, stretch=1)

        list_btns = QHBoxLayout()
        self.btn_del_custom = QPushButton("🗑️ 删除选中自定义语音")
        self.btn_del_custom.setStyleSheet("background-color: #E57373; color: white;")
        self.btn_del_custom.clicked.connect(self._on_delete_selected)
        list_btns.addWidget(self.btn_del_custom)
        list_btns.addStretch()
        self.btn_use_selected = QPushButton("🎯 选用当前选中")
        self.btn_use_selected.setStyleSheet("background-color: #10B981; color: white;")
        self.btn_use_selected.clicked.connect(self._on_use_selected)
        list_btns.addWidget(self.btn_use_selected)
        list_lay.addLayout(list_btns)

        lay.addWidget(grp_list, stretch=1)

        # Bottom close row
        bot = QHBoxLayout()
        bot.addStretch()
        btn_close = QPushButton("关闭")
        btn_close.setStyleSheet("background-color: #8D6E63; color: white;")
        btn_close.clicked.connect(self.reject)
        bot.addWidget(btn_close)
        lay.addLayout(bot)

    def _reload_lists(self):
        self.list_custom.clear()
        customs = []
        if self.cm and hasattr(self.cm, "normalize_custom_flow_voices"):
            customs = self.cm.normalize_custom_flow_voices(getattr(self.cm, "custom_flow_voices", None))
        for item in customs:
            name = item["name"]
            style = item.get("style", "")
            label = f"⭐ {name}" + (f"  —  演绎风格: {style}" if style else "")
            li = QListWidgetItem(label)
            li.setData(Qt.ItemDataRole.UserRole, item)
            self.list_custom.addItem(li)
        if not customs:
            empty_li = QListWidgetItem("（暂无自定义语音，请在上方输入语音名称添加）")
            empty_li.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list_custom.addItem(empty_li)

    def _save_input_voice(self) -> dict | None:
        name = self.txt_voice_name.text().strip()
        style = self.txt_voice_style.text().strip()
        if not name:
            QMessageBox.warning(self, "提示", "请先输入语音名称！")
            self.txt_voice_name.setFocus()
            return None
        if self.cm and hasattr(self.cm, "add_custom_flow_voice"):
            entry = self.cm.add_custom_flow_voice(name, style=style, save=True)
        else:
            entry = {"name": name, "style": style}
        self._reload_lists()
        return entry

    def _on_add_only(self):
        entry = self._save_input_voice()
        if entry:
            self.txt_voice_name.clear()
            self.txt_voice_style.clear()

    def _on_add_and_use(self):
        entry = self._save_input_voice()
        if entry:
            self.selected_voice_name = entry["name"]
            self.selected_voice_style = entry.get("style", "")
            self.accept()

    def _on_delete_selected(self):
        cur = self.list_custom.currentItem()
        data = cur.data(Qt.ItemDataRole.UserRole) if cur else None
        if not isinstance(data, dict) or not data.get("name"):
            return
        if self.cm and hasattr(self.cm, "remove_custom_flow_voice"):
            self.cm.remove_custom_flow_voice(data["name"], save=True)
        self._reload_lists()

    def _on_use_selected(self):
        cur = self.list_custom.currentItem()
        data = cur.data(Qt.ItemDataRole.UserRole) if cur else None
        if isinstance(data, dict) and data.get("name"):
            self.selected_voice_name = data["name"]
            self.selected_voice_style = data.get("style", "")
            self.accept()
            return
        if self.txt_voice_name.text().strip():
            self._on_add_and_use()

    def _on_custom_item_double_clicked(self, item):
        data = item.data(Qt.ItemDataRole.UserRole) if item else None
        if isinstance(data, dict) and data.get("name"):
            self.selected_voice_name = data["name"]
            self.selected_voice_style = data.get("style", "")
            self.accept()
