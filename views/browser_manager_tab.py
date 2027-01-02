# -*- coding: utf-8 -*-
"""
🌐 浏览器分身与专属页面记忆管理工作台 (Browser Manager Tab)

功能：
1. 集中管理上百个已登录 Chrome / Brave / Edge / 便携多开浏览器分身，免重复登录。
2. 支持扫描本机浏览器 `Local State`（仅读分身目录与非敏感显示名/邮箱）、手动添加目录或分身、批量导入桌面 `.lnk` 快捷方式。
3. 为每个分身独立记忆专属 Flow 项目页与 RunningHub 项目页（支持自动记忆在线页、手动编辑、批量设置）。
4. 支持一键按分身打开 Flow / RunningHub 网页、精准关闭单分身或批量分身窗口，并为「全局托管」和「故事视频」提供分批启停分身池。
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from PyQt6.QtCore import QItemSelectionModel, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QCompleter,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from models.browser_manager_model import (
    BrowserManagerModel,
    DEFAULT_COLAB_URL,
    DEFAULT_FLOW_URL,
    DEFAULT_GEMINI_URL,
    DEFAULT_GPT_URL,
    DEFAULT_MUSE_URL,
    DEFAULT_RUNNINGHUB_URL,
    DEFAULT_VIDS_URL,
    _browser_kind_label,
    is_default_flow_url,
    is_default_gpt_url,
    is_default_runninghub_url,
    is_default_vids_url,
    natural_profile_sort_key,
    normalize_custom_web_url,
)
from services.browser_launcher import close_browser_profile, get_browser_lease_manager, launch_browser_profile
from views.table_delegates import (
    MemoryDotsDelegate,
    QuotaPillsDelegate,
    TableButtonDelegate,
    TagPillsDelegate,
    bulk_table_update,
)


def _is_dark_theme(widget: QWidget | None) -> bool:
    try:
        mw = widget.window() if widget else None
        cm = getattr(mw, "config_manager", None)
        return str(getattr(cm, "theme_mode", "light")).lower() == "dark"
    except Exception:
        return False


def _make_color_dot_icon(hex_color: str, size: int = 12) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    c = QColor(hex_color or "#64748B")
    if not c.isValid():
        c = QColor("#64748B")
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(c)
    p.drawEllipse(1, 1, size - 2, size - 2)
    p.end()
    return QIcon(pix)


class _AddBrowserDialog(QDialog):
    """添加浏览器根目录（自动扫出内部分身）或单条分身配置。"""

    def __init__(self, groups: list[str], defaults: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("➕ 添加浏览器 / 分身配置")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        hint = QLabel(
            "说明：\n"
            "• 如果填写了浏览器的可执行文件（如 chrome.exe / brave.exe）和 User Data 目录，"
            "将自动扫描该目录下所有已登录分身；\n"
            "• 若需指定单个独立分身，可填写具体分身目录名（如 Profile 1 / Default）。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("font-size: 12px; color: #5D4037; background: #FFF8EB; padding: 8px; border-radius: 6px; border: 1px solid #E6CCB2;")
        lay.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)

        self.edt_name = QLineEdit()
        self.edt_name.setPlaceholderText("例如：Brave 主力号 / Chrome 多开目录1")
        form.addRow("名称 / 备注:", self.edt_name)

        exe_row = QHBoxLayout()
        self.edt_exe = QLineEdit()
        self.edt_exe.setPlaceholderText(r"例如：C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe")
        btn_exe = QPushButton("选择...")
        btn_exe.clicked.connect(self._pick_exe)
        exe_row.addWidget(self.edt_exe, 1)
        exe_row.addWidget(btn_exe)
        form.addRow("浏览器程序 (.exe):", exe_row)

        ud_row = QHBoxLayout()
        self.edt_ud = QLineEdit()
        self.edt_ud.setPlaceholderText(r"例如：C:\Users\你的用户名\AppData\Local\BraveSoftware\Brave-Browser\User Data")
        btn_ud = QPushButton("选择目录...")
        btn_ud.clicked.connect(self._pick_ud)
        ud_row.addWidget(self.edt_ud, 1)
        ud_row.addWidget(btn_ud)
        form.addRow("User Data 目录:", ud_row)

        self.chk_scan_all = QCheckBox("自动扫描该 User Data 目录内的全部分身（从 Local State 读取）")
        self.chk_scan_all.setChecked(True)
        form.addRow("", self.chk_scan_all)

        self.edt_pdir = QLineEdit("Default")
        self.edt_pdir.setPlaceholderText("仅在取消勾选上方「自动扫描」时生效，如 Profile 1")
        self.edt_pdir.setEnabled(False)
        self.chk_scan_all.toggled.connect(lambda on: self.edt_pdir.setEnabled(not on))
        form.addRow("指定分身目录:", self.edt_pdir)

        self.list_groups = QListWidget()
        self.list_groups.setMaximumHeight(86)
        for g in groups:
            it = QListWidgetItem(g)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if g == "默认分组" else Qt.CheckState.Unchecked)
            self.list_groups.addItem(it)
        form.addRow("初始标签分组:", self.list_groups)

        self.edt_flow_url = QLineEdit(defaults.get("flow_url", DEFAULT_FLOW_URL))
        form.addRow("默认 Flow 页面:", self.edt_flow_url)

        self.edt_vids_url = QLineEdit(defaults.get("vids_url", DEFAULT_VIDS_URL))
        form.addRow("默认 Vids 页面:", self.edt_vids_url)

        self.edt_rh_url = QLineEdit(defaults.get("runninghub_url", DEFAULT_RUNNINGHUB_URL))
        form.addRow("默认 RunningHub 页:", self.edt_rh_url)

        self.edt_gpt_url = QLineEdit(defaults.get("gpt_url", DEFAULT_GPT_URL))
        form.addRow("默认 GPT 页面:", self.edt_gpt_url)

        lay.addLayout(form)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("✅ 确认添加")
        btn_ok.setStyleSheet("background: #2563EB; color: white; font-weight: bold; padding: 6px 16px; border-radius: 5px; border: none;")
        btn_ok.clicked.connect(self._on_accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)

    def _pick_exe(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择浏览器可执行文件", r"C:\Program Files", "Executable (*.exe)")
        if path:
            self.edt_exe.setText(path)
            if not self.edt_name.text().strip():
                self.edt_name.setText(Path(path).stem)

    def _pick_ud(self):
        d = QFileDialog.getExistingDirectory(self, "选择浏览器 User Data 目录")
        if d:
            self.edt_ud.setText(d)

    def _on_accept(self):
        exe = self.edt_exe.text().strip()
        ud = self.edt_ud.text().strip()
        if not exe and not ud:
            QMessageBox.warning(self, "提示", "请至少选择浏览器程序或 User Data 目录。")
            return
        self.accept()

    def values(self) -> dict:
        sel_groups = [
            self.list_groups.item(i).text().strip()
            for i in range(self.list_groups.count())
            if self.list_groups.item(i).checkState() == Qt.CheckState.Checked
        ] or ["默认分组"]
        return {
            "name": self.edt_name.text().strip(),
            "exe_path": self.edt_exe.text().strip(),
            "user_data_dir": self.edt_ud.text().strip(),
            "scan_all": self.chk_scan_all.isChecked(),
            "profile_dir": self.edt_pdir.text().strip() or "Default",
            "group": sel_groups[0],
            "groups": sel_groups,
            "flow_url": self.edt_flow_url.text().strip(),
            "vids_url": self.edt_vids_url.text().strip(),
            "runninghub_url": self.edt_rh_url.text().strip(),
            "gpt_url": self.edt_gpt_url.text().strip(),
        }


class _GroupManageDialog(QDialog):
    """分组与标签颜色管理弹窗：新建、重命名、换色与删除。"""

    def __init__(self, model: BrowserManagerModel, parent=None):
        super().__init__(parent)
        self.model = model
        self.changed = False
        self.setWindowTitle("🏷️ 标签分组与颜色管理")
        self.setMinimumSize(420, 360)

        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        self.list_widget = QListWidget()
        lay.addWidget(self.list_widget, 1)

        btn_row = QHBoxLayout()
        b_add = QPushButton("➕ 新建标签")
        b_add.clicked.connect(self._on_add)
        b_rename = QPushButton("✏️ 重命名")
        b_rename.clicked.connect(self._on_rename)
        b_color = QPushButton("🎨 改颜色")
        b_color.clicked.connect(self._on_color)
        b_del = QPushButton("🗑️ 删除")
        b_del.clicked.connect(self._on_delete)
        btn_row.addWidget(b_add)
        btn_row.addWidget(b_rename)
        btn_row.addWidget(b_color)
        btn_row.addWidget(b_del)
        lay.addLayout(btn_row)

        bot = QHBoxLayout()
        bot.addStretch()
        b_close = QPushButton("完成")
        b_close.clicked.connect(self.accept)
        bot.addWidget(b_close)
        lay.addLayout(bot)

        self._reload()

    def _reload(self):
        cur_name = self.list_widget.currentItem().data(Qt.ItemDataRole.UserRole) if self.list_widget.currentItem() else ""
        self.list_widget.clear()
        for g in self.model.groups:
            cnt = sum(1 for p in self.model.profiles if self.model.profile_in_group(p, g))
            col = self.model.get_group_color(g)
            it = QListWidgetItem(_make_color_dot_icon(col, 14), f"{g}   ({cnt} 个分身)")
            it.setData(Qt.ItemDataRole.UserRole, g)
            self.list_widget.addItem(it)
            if g == cur_name:
                self.list_widget.setCurrentItem(it)

    def _current_group(self) -> str:
        it = self.list_widget.currentItem()
        return str(it.data(Qt.ItemDataRole.UserRole) or "") if it else ""

    def _on_add(self):
        name, ok = QInputDialog.getText(self, "新建标签分组", "请输入新标签名称（例如：ChatGPT主力 / 养号组）：")
        if ok and name.strip():
            if self.model.add_group(name.strip()):
                self.changed = True
                self._reload()
            else:
                QMessageBox.information(self, "提示", "该标签分组已存在或名称无效。")

    def _on_rename(self):
        old_g = self._current_group()
        if not old_g or old_g == "默认分组":
            QMessageBox.information(self, "提示", "请选中一个非「默认分组」的标签分组。")
            return
        new_g, ok = QInputDialog.getText(self, "重命名标签分组", "新名称：", text=old_g)
        if ok and new_g.strip() and self.model.rename_group(old_g, new_g.strip()):
            self.changed = True
            self._reload()

    def _on_color(self):
        g = self._current_group()
        if not g:
            return
        col = QColorDialog.getColor(QColor(self.model.get_group_color(g)), self, f"选择「{g}」标签颜色")
        if col.isValid():
            self.model.set_group_color(g, col.name())
            self.changed = True
            self._reload()

    def _on_delete(self):
        g = self._current_group()
        if not g or g == "默认分组":
            QMessageBox.information(self, "提示", "「默认分组」不能删除，请选中其他标签分组。")
            return
        if self.model.remove_group(g):
            self.changed = True
            self._reload()


class BrowserPageSettingsDialog(QDialog):
    """统一网页与默认参数设置弹窗（收纳 批量Flow/RH/GPT记忆页、Flow加中文 及默认入口配置）。"""

    def __init__(
        self,
        model: BrowserManagerModel,
        *,
        selected_ids: list[str] | None = None,
        filtered_ids: list[str] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.model = model
        self._selected_ids = list(selected_ids or [])
        self._filtered_ids = list(filtered_ids or [p["id"] for p in model.profiles])
        self.applied_any = False

        self.setWindowTitle("⚙️ 浏览器记忆网页与全局设置")
        self.setMinimumWidth(620)
        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        # 1) 批量设置选中分身的记忆网页
        grp_batch = QGroupBox("批量统一设置记忆页面 (Flow / Vids / RunningHub / ChatGPT)")
        bl = QVBoxLayout(grp_batch)
        bl.setSpacing(6)

        scope_row = QHBoxLayout()
        self.rb_scope_selected = QRadioButton(f"仅应用到已选中的 {len(self._selected_ids)} 个分身")
        self.rb_scope_all = QRadioButton(f"应用到当前筛选的全部 {len(self._filtered_ids)} 个分身")
        if self._selected_ids:
            self.rb_scope_selected.setChecked(True)
        else:
            self.rb_scope_selected.setEnabled(False)
            self.rb_scope_all.setChecked(True)
        scope_row.addWidget(self.rb_scope_selected)
        scope_row.addWidget(self.rb_scope_all)
        scope_row.addStretch()
        bl.addLayout(scope_row)

        def _url_row(label: str, def_url: str):
            r = QHBoxLayout()
            chk = QCheckBox(label)
            chk.setMinimumWidth(120)
            edt = QLineEdit(def_url)
            edt.setEnabled(False)
            chk.toggled.connect(edt.setEnabled)
            b_def = QPushButton("默认")
            b_def.setMaximumWidth(48)
            b_def.clicked.connect(lambda: (chk.setChecked(True), edt.setText(def_url)))
            r.addWidget(chk)
            r.addWidget(edt, 1)
            r.addWidget(b_def)
            bl.addLayout(r)
            return chk, edt

        self.chk_apply_flow, self.edt_flow_url = _url_row(
            "Flow 记忆页", str(model.defaults.get("flow_url") or DEFAULT_FLOW_URL)
        )
        self.chk_apply_vids, self.edt_vids_url = _url_row(
            "Vids 记忆页", str(model.defaults.get("vids_url") or DEFAULT_VIDS_URL)
        )
        self.chk_apply_rh, self.edt_rh_url = _url_row(
            "RunningHub 记忆页", str(model.defaults.get("runninghub_url") or DEFAULT_RUNNINGHUB_URL)
        )
        self.chk_apply_gpt, self.edt_gpt_url = _url_row(
            "ChatGPT 记忆页", str(model.defaults.get("gpt_url") or DEFAULT_GPT_URL)
        )

        act_row = QHBoxLayout()
        self.lbl_batch_result = QLabel("勾选上方需要统一修改的平台后点击右侧应用按钮")
        self.lbl_batch_result.setStyleSheet("font-size: 11px; color: #64748B;")
        act_row.addWidget(self.lbl_batch_result, 1)
        self.btn_apply_batch = QPushButton("✅ 应用批量记忆页面")
        self.btn_apply_batch.setStyleSheet("background:#2563EB;color:#fff;font-weight:bold;padding:5px 14px;border-radius:4px;border:none;")
        self.btn_apply_batch.clicked.connect(self._on_apply_batch_urls)
        act_row.addWidget(self.btn_apply_batch)
        bl.addLayout(act_row)
        lay.addWidget(grp_batch)

        # 2) Flow 简体中文规范化
        grp_zh = QGroupBox("Flow 简体中文 (?hl=zh-CN) 自动化设置")
        zl = QVBoxLayout(grp_zh)
        zl.setSpacing(6)
        self.chk_auto_flow_zh = QCheckBox("记住 / 保存 / 启动非默认 Flow 项目页时自动补全 ?hl=zh-CN")
        self.chk_auto_flow_zh.setChecked(bool(model.defaults.get("auto_flow_zh_cn", True)))
        self.chk_auto_flow_zh.toggled.connect(self._on_toggle_auto_zh)
        zl.addWidget(self.chk_auto_flow_zh)

        zh_row = QHBoxLayout()
        self.btn_flow_zh_now = QPushButton("🌐 立即批量检查并补全全部 Flow 记忆页 (?hl=zh-CN)")
        self.btn_flow_zh_now.setStyleSheet("background:#0D9488;color:#fff;font-weight:bold;padding:5px 12px;border-radius:4px;border:none;")
        self.btn_flow_zh_now.clicked.connect(self._on_apply_zh_now)
        self.lbl_zh_result = QLabel("")
        self.lbl_zh_result.setStyleSheet("font-size: 11px; color: #0F766E;")
        zh_row.addWidget(self.btn_flow_zh_now)
        zh_row.addWidget(self.lbl_zh_result, 1)
        zl.addLayout(zh_row)
        lay.addWidget(grp_zh)

        # 3) 默认新分身入口 & 启动间隔
        grp_def = QGroupBox("新分身默认入口与批量启动节流")
        df = QFormLayout(grp_def)
        df.setSpacing(6)
        self.edt_def_flow = QLineEdit(str(model.defaults.get("flow_url") or DEFAULT_FLOW_URL))
        df.addRow("默认 Flow 入口:", self.edt_def_flow)
        self.edt_def_vids = QLineEdit(str(model.defaults.get("vids_url") or DEFAULT_VIDS_URL))
        df.addRow("默认 Vids 入口:", self.edt_def_vids)
        self.edt_def_rh = QLineEdit(str(model.defaults.get("runninghub_url") or DEFAULT_RUNNINGHUB_URL))
        df.addRow("默认 RH 入口:", self.edt_def_rh)
        self.edt_def_gpt = QLineEdit(str(model.defaults.get("gpt_url") or DEFAULT_GPT_URL))
        df.addRow("默认 GPT 入口:", self.edt_def_gpt)
        self.edt_def_muse = QLineEdit(str(model.defaults.get("muse_url") or DEFAULT_MUSE_URL))
        df.addRow("默认 Muse 入口:", self.edt_def_muse)
        self.spin_muse_cd = QSpinBox()
        self.spin_muse_cd.setRange(1, 168)
        self.spin_muse_cd.setValue(int(model.get_default_muse_cooldown_hours() if hasattr(model, "get_default_muse_cooldown_hours") else 24))
        self.spin_muse_cd.setSuffix(" 小时")
        self.spin_muse_cd.setToolTip("Muse 账号触发视频额度耗尽后自动避让冷却的小时数（默认 24 小时，可在分身右键菜单随时一键清除）")
        df.addRow("Muse 冷却时长:", self.spin_muse_cd)
        self.edt_def_gemini = QLineEdit(str(model.defaults.get("gemini_url") or DEFAULT_GEMINI_URL))
        df.addRow("默认 Gemini 入口:", self.edt_def_gemini)
        self.spin_gemini_cd = QSpinBox()
        self.spin_gemini_cd.setRange(1, 168)
        self.spin_gemini_cd.setValue(int(model.get_default_gemini_cooldown_hours() if hasattr(model, "get_default_gemini_cooldown_hours") else 24))
        self.spin_gemini_cd.setSuffix(" 小时")
        self.spin_gemini_cd.setToolTip("Gemini 账号触发视频额度耗尽后自动避让冷却的小时数（默认 24 小时，可在分身右键菜单随时一键清除）")
        df.addRow("Gemini 冷却时长:", self.spin_gemini_cd)
        v_norm, v_pro = model.get_vids_monthly_limits() if hasattr(model, "get_vids_monthly_limits") else (25, 150)
        self.spin_vids_normal_limit = QSpinBox()
        self.spin_vids_normal_limit.setRange(1, 10000)
        self.spin_vids_normal_limit.setValue(int(v_norm))
        self.spin_vids_normal_limit.setSuffix(" 次/月")
        self.spin_vids_normal_limit.setToolTip("Google Vids 普通账号每月分配任务上限（开始执行即标记本月已满，月末自动解锁）")
        df.addRow("Vids 普通月额度:", self.spin_vids_normal_limit)
        self.spin_vids_pro_limit = QSpinBox()
        self.spin_vids_pro_limit.setRange(1, 10000)
        self.spin_vids_pro_limit.setValue(int(v_pro))
        self.spin_vids_pro_limit.setSuffix(" 次/月")
        self.spin_vids_pro_limit.setToolTip("Google Vids Pro 账号每月分配任务上限（分身右键设为 Vids Pro 或含 Vids Pro 分组标签时生效）")
        df.addRow("Vids Pro 月额度:", self.spin_vids_pro_limit)
        self.spin_stagger = QDoubleSpinBox()
        self.spin_stagger.setRange(0.2, 15.0)
        self.spin_stagger.setSingleStep(0.2)
        self.spin_stagger.setValue(float(model.defaults.get("launch_stagger_sec", 1.8) or 1.8))
        self.spin_stagger.setSuffix(" 秒")
        df.addRow("批量启动间隔:", self.spin_stagger)
        lay.addWidget(grp_def)

        # 4) 用户自定义网站预设入口（供底部「🌐 开自定义」一键选择并批量打开）
        grp_custom = QGroupBox("自定义默认网站预设（新增后统一收纳在底部「🌐 开自定义」中批量打开）")
        cl = QVBoxLayout(grp_custom)
        cl.setSpacing(6)

        self.list_custom_entries = QListWidget()
        self.list_custom_entries.setMaximumHeight(115)
        self.list_custom_entries.setStyleSheet(
            "QListWidget { border: 1px solid #CBD5E1; border-radius: 4px; font-size: 12px; }"
            "QListWidget::item { padding: 4px 6px; }"
        )
        self.list_custom_entries.currentRowChanged.connect(self._on_custom_entry_selected)
        self.list_custom_entries.itemClicked.connect(
            lambda it: self._on_custom_entry_selected(self.list_custom_entries.row(it))
        )
        cl.addWidget(self.list_custom_entries)

        edit_row = QHBoxLayout()
        edit_row.setSpacing(6)
        self.edt_custom_name = QLineEdit()
        self.edt_custom_name.setPlaceholderText("网站名称（如 YouTube / Gmail）")
        self.edt_custom_name.setMinimumWidth(155)
        self.edt_custom_name.setMaximumWidth(200)
        edit_row.addWidget(self.edt_custom_name)

        self.edt_custom_url = QLineEdit()
        self.edt_custom_url.setPlaceholderText("自定义网址（如 https://studio.youtube.com/ 或 brave://settings/downloads）")
        edit_row.addWidget(self.edt_custom_url, 1)
        cl.addLayout(edit_row)

        c_btn_row = QHBoxLayout()
        c_btn_row.setSpacing(6)
        self.btn_add_custom = QPushButton("➕ 新增预设")
        self.btn_add_custom.setStyleSheet("background:#059669;color:#fff;font-weight:bold;padding:4px 10px;border-radius:4px;border:none;")
        self.btn_add_custom.clicked.connect(self._on_add_custom_entry)
        c_btn_row.addWidget(self.btn_add_custom)

        self.btn_update_custom = QPushButton("✏️ 更新选中")
        self.btn_update_custom.setStyleSheet("background:#2563EB;color:#fff;font-weight:bold;padding:4px 10px;border-radius:4px;border:none;")
        self.btn_update_custom.setEnabled(False)
        self.btn_update_custom.clicked.connect(self._on_update_custom_entry)
        c_btn_row.addWidget(self.btn_update_custom)

        self.btn_del_custom = QPushButton("🗑️ 删除选中")
        self.btn_del_custom.setStyleSheet("background:#DC2626;color:#fff;font-weight:bold;padding:4px 10px;border-radius:4px;border:none;")
        self.btn_del_custom.setEnabled(False)
        self.btn_del_custom.clicked.connect(self._on_delete_custom_entry)
        c_btn_row.addWidget(self.btn_del_custom)

        self.lbl_custom_status = QLabel("提示：在此维护常用自定义入口，无需额外增加按钮")
        self.lbl_custom_status.setStyleSheet("font-size: 11px; color: #64748B;")
        c_btn_row.addWidget(self.lbl_custom_status, 1)
        cl.addLayout(c_btn_row)
        lay.addWidget(grp_custom)
        self._reload_custom_entries_list()

        bot = QHBoxLayout()
        bot.addStretch()
        self.btn_save_defaults = QPushButton("💾 保存默认设置并关闭")
        self.btn_save_defaults.setStyleSheet("background:#059669;color:#fff;font-weight:bold;padding:6px 16px;border-radius:4px;border:none;")
        self.btn_save_defaults.clicked.connect(self._on_save_and_close)
        b_cancel = QPushButton("关闭")
        b_cancel.clicked.connect(self.accept)
        bot.addWidget(self.btn_save_defaults)
        bot.addWidget(b_cancel)
        lay.addLayout(bot)

    def _target_ids(self) -> list[str]:
        if self.rb_scope_selected.isChecked() and self._selected_ids:
            return list(self._selected_ids)
        return list(self._filtered_ids)

    def _on_toggle_auto_zh(self, checked: bool):
        self.model.defaults["auto_flow_zh_cn"] = bool(checked)
        self.model.save()
        self.applied_any = True

    def _on_apply_batch_urls(self):
        tids = self._target_ids()
        if not tids:
            QMessageBox.information(self, "提示", "当前范围内没有可设置的分身。")
            return
        fields = {}
        if self.chk_apply_flow.isChecked():
            fields["flow_url"] = self.edt_flow_url.text().strip() or DEFAULT_FLOW_URL
        if self.chk_apply_vids.isChecked():
            fields["vids_url"] = self.edt_vids_url.text().strip() or DEFAULT_VIDS_URL
        if self.chk_apply_rh.isChecked():
            fields["runninghub_url"] = self.edt_rh_url.text().strip() or DEFAULT_RUNNINGHUB_URL
        if self.chk_apply_gpt.isChecked():
            fields["gpt_url"] = self.edt_gpt_url.text().strip() or DEFAULT_GPT_URL
        if not fields:
            QMessageBox.information(self, "提示", "请先勾选至少一个要批量设置的平台（Flow / Vids / RunningHub / ChatGPT）。")
            return
        for pid in tids:
            self.model.update_profile_fields(pid, **fields)
        self.applied_any = True
        self.lbl_batch_result.setText(f"✅ 已更新 {len(tids)} 个分身的 {', '.join(fields.keys())}")
        self.lbl_batch_result.setStyleSheet("font-size: 11px; font-weight: bold; color: #059669;")

    def _on_apply_zh_now(self):
        upd, skip_ex, skip_def = self.model.apply_zh_cn_to_all_flow_urls()
        self.applied_any = True
        self.lbl_zh_result.setText(f"新增 {upd} · 已有跳过 {skip_ex} · 默认跳过 {skip_def}")

    def _reload_custom_entries_list(self, select_id: str = ""):
        entries = self.model.get_custom_entries()
        self.list_custom_entries.blockSignals(True)
        self.list_custom_entries.clear()
        sel_row = -1
        for i, e in enumerate(entries):
            item = QListWidgetItem(f"🌐 {e['name']}  —  {e['url']}")
            item.setData(Qt.ItemDataRole.UserRole, e)
            item.setToolTip(f"{e['name']}\n{e['url']}")
            self.list_custom_entries.addItem(item)
            if select_id and e["id"] == select_id:
                sel_row = i
        self.list_custom_entries.blockSignals(False)
        if sel_row >= 0:
            self.list_custom_entries.setCurrentRow(sel_row)
        else:
            self._on_custom_entry_selected(-1)

    def _on_custom_entry_selected(self, row: int):
        item = self.list_custom_entries.item(row) if row >= 0 else None
        entry = item.data(Qt.ItemDataRole.UserRole) if item else None
        if isinstance(entry, dict):
            self.edt_custom_name.setText(str(entry.get("name") or ""))
            self.edt_custom_url.setText(str(entry.get("url") or ""))
            self.btn_update_custom.setEnabled(True)
            self.btn_del_custom.setEnabled(True)
        else:
            self.btn_update_custom.setEnabled(False)
            self.btn_del_custom.setEnabled(False)

    def _on_add_custom_entry(self):
        name = self.edt_custom_name.text().strip()
        raw_url = self.edt_custom_url.text().strip()
        try:
            entry = self.model.add_custom_entry(name, raw_url)
        except ValueError as exc:
            QMessageBox.warning(self, "网址格式提示", str(exc))
            return
        self.applied_any = True
        self._reload_custom_entries_list()
        self.edt_custom_name.clear()
        self.edt_custom_url.clear()
        self.list_custom_entries.setCurrentRow(-1)
        self.list_custom_entries.clearSelection()
        self.btn_update_custom.setEnabled(False)
        self.btn_del_custom.setEnabled(False)
        self.lbl_custom_status.setText(f"✅ 已新增预设「{entry['name']}」")
        self.lbl_custom_status.setStyleSheet("font-size: 11px; font-weight: bold; color: #059669;")

    def _on_update_custom_entry(self):
        item = self.list_custom_entries.currentItem()
        entry = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(entry, dict):
            return
        try:
            updated = self.model.update_custom_entry(
                entry["id"],
                self.edt_custom_name.text().strip(),
                self.edt_custom_url.text().strip(),
            )
        except ValueError as exc:
            QMessageBox.warning(self, "网址格式提示", str(exc))
            return
        if updated:
            self.applied_any = True
            self._reload_custom_entries_list(select_id=updated["id"])
            self.lbl_custom_status.setText(f"✅ 已更新预设「{updated['name']}」")
            self.lbl_custom_status.setStyleSheet("font-size: 11px; font-weight: bold; color: #2563EB;")

    def _on_delete_custom_entry(self):
        item = self.list_custom_entries.currentItem()
        entry = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(entry, dict):
            return
        if self.model.remove_custom_entry(entry["id"]):
            self.applied_any = True
            self.edt_custom_name.clear()
            self.edt_custom_url.clear()
            self._reload_custom_entries_list()
            self.lbl_custom_status.setText(f"🗑️ 已删除预设「{entry.get('name', '')}」")
            self.lbl_custom_status.setStyleSheet("font-size: 11px; color: #DC2626;")

    def _on_save_and_close(self):
        # 如果用户在自定义网址框里填了新网址但忘记点「➕ 新增预设」，询问是否顺带保存
        pending_url = self.edt_custom_url.text().strip()
        if pending_url and not self.btn_update_custom.isEnabled():
            try:
                norm_p = normalize_custom_web_url(pending_url)
                existing_urls = {e["url"] for e in self.model.get_custom_entries()}
                if norm_p not in existing_urls:
                    self.model.add_custom_entry(self.edt_custom_name.text().strip(), norm_p)
            except ValueError:
                pass
        self.model.defaults["flow_url"] = self.edt_def_flow.text().strip() or DEFAULT_FLOW_URL
        self.model.defaults["vids_url"] = self.edt_def_vids.text().strip() or DEFAULT_VIDS_URL
        self.model.defaults["runninghub_url"] = self.edt_def_rh.text().strip() or DEFAULT_RUNNINGHUB_URL
        self.model.defaults["gpt_url"] = self.edt_def_gpt.text().strip() or DEFAULT_GPT_URL
        self.model.defaults["muse_url"] = self.edt_def_muse.text().strip() or DEFAULT_MUSE_URL
        self.model.defaults["muse_cooldown_hours"] = int(self.spin_muse_cd.value())
        if hasattr(self, "edt_def_gemini"):
            self.model.defaults["gemini_url"] = self.edt_def_gemini.text().strip() or DEFAULT_GEMINI_URL
        if hasattr(self, "spin_gemini_cd"):
            self.model.defaults["gemini_cooldown_hours"] = int(self.spin_gemini_cd.value())
        if hasattr(self, "spin_vids_normal_limit") and hasattr(self, "spin_vids_pro_limit"):
            self.model.defaults["vids_normal_monthly_limit"] = int(self.spin_vids_normal_limit.value())
            self.model.defaults["vids_pro_monthly_limit"] = int(self.spin_vids_pro_limit.value())
        self.model.defaults["launch_stagger_sec"] = float(self.spin_stagger.value())
        self.model.defaults["auto_flow_zh_cn"] = self.chk_auto_flow_zh.isChecked()
        self.model.save()
        self.applied_any = True
        self.accept()


class CustomUrlBatchLaunchDialog(QDialog):
    """「🌐 开自定义」弹窗：支持从预设自定义网站一键选择，或直接输入任意链接并批量打开。"""

    def __init__(self, model: BrowserManagerModel, target_count: int, parent=None):
        super().__init__(parent)
        self.model = model
        self._target_count = max(1, int(target_count or 1))
        self.selected_url: str = ""

        self.setWindowTitle("🌐 打开自定义网页")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        lbl_head = QLabel(
            f"<b>准备为选中的 {self._target_count} 个浏览器分身批量打开自定义网页</b><br/>"
            "<span style='font-size:11px;color:#64748B;'>可直接选择已保存的自定义预设（双击立即打开），或在下方输入任意网址。</span>"
        )
        lbl_head.setWordWrap(True)
        lay.addWidget(lbl_head)

        # 预设列表区
        preset_hdr = QHBoxLayout()
        lbl_preset = QLabel("📌 已预设自定义网页:")
        lbl_preset.setStyleSheet("font-weight: bold; font-size: 12px;")
        preset_hdr.addWidget(lbl_preset, 1)
        self.btn_manage_presets = QPushButton("⚙️ 管理预设")
        self.btn_manage_presets.setStyleSheet("background:#64748B;color:#fff;font-weight:bold;padding:3px 9px;border-radius:4px;border:none;font-size:11px;")
        self.btn_manage_presets.clicked.connect(self._open_manage_presets)
        preset_hdr.addWidget(self.btn_manage_presets)
        lay.addLayout(preset_hdr)

        self.list_presets = QListWidget()
        self.list_presets.setMaximumHeight(165)
        self.list_presets.setStyleSheet(
            "QListWidget { border: 1px solid #CBD5E1; border-radius: 5px; font-size: 12px; }"
            "QListWidget::item { padding: 6px 8px; border-bottom: 1px solid #F1F5F9; }"
            "QListWidget::item:selected { background: #E0E7FF; color: #1E1B4B; font-weight: bold; }"
        )
        self.list_presets.itemClicked.connect(self._on_preset_clicked)
        self.list_presets.itemDoubleClicked.connect(self._on_preset_double_clicked)
        lay.addWidget(self.list_presets)

        # 手动输入网址区
        url_row = QHBoxLayout()
        url_row.setSpacing(6)
        lbl_u = QLabel("自定义链接:")
        lbl_u.setStyleSheet("font-weight: bold; font-size: 12px;")
        url_row.addWidget(lbl_u)
        self.edt_url = QLineEdit()
        self.edt_url.setPlaceholderText("输入或粘贴网址（如 https://studio.youtube.com/ 或 brave://settings/downloads）")
        url_row.addWidget(self.edt_url, 1)
        lay.addLayout(url_row)

        # 顺手保存为预设
        save_row = QHBoxLayout()
        save_row.setSpacing(6)
        self.chk_save_preset = QCheckBox("💾 同时保存为自定义预设")
        self.edt_preset_name = QLineEdit()
        self.edt_preset_name.setPlaceholderText("预设名称（留空自动生成）")
        self.edt_preset_name.setEnabled(False)
        self.chk_save_preset.toggled.connect(self.edt_preset_name.setEnabled)
        save_row.addWidget(self.chk_save_preset)
        save_row.addWidget(self.edt_preset_name, 1)
        lay.addLayout(save_row)

        # 底部按钮
        bot = QHBoxLayout()
        bot.addStretch()
        self.btn_launch = QPushButton(f"🚀 立即打开 ({self._target_count} 个分身)")
        self.btn_launch.setDefault(True)
        self.btn_launch.setStyleSheet("background:#7C3AED;color:#fff;font-weight:bold;padding:6px 16px;border-radius:4px;border:none;")
        self.btn_launch.clicked.connect(self._on_confirm_launch)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        bot.addWidget(self.btn_launch)
        bot.addWidget(btn_cancel)
        lay.addLayout(bot)

        self._reload_presets()
        last_u = str(self.model.defaults.get("last_custom_url") or "").strip()
        if not self.edt_url.text().strip() and last_u:
            self.edt_url.setText(last_u)
        self.edt_url.setFocus()

    def _reload_presets(self):
        entries = self.model.get_custom_entries()
        self.list_presets.clear()
        if not entries:
            empty_item = QListWidgetItem("（暂无预设自定义网站：可直接在下方输入链接并勾选保存，或点右上角「⚙️ 管理预设」添加）")
            empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
            empty_item.setForeground(QColor("#94A3B8"))
            self.list_presets.addItem(empty_item)
            return
        for e in entries:
            item = QListWidgetItem(f"🌐 {e['name']}   —   {e['url']}")
            item.setData(Qt.ItemDataRole.UserRole, e)
            item.setToolTip(f"双击立即批量打开：{e['url']}")
            self.list_presets.addItem(item)

    def _on_preset_clicked(self, item: QListWidgetItem):
        entry = item.data(Qt.ItemDataRole.UserRole) if item else None
        if isinstance(entry, dict) and entry.get("url"):
            self.edt_url.setText(str(entry["url"]))

    def _on_preset_double_clicked(self, item: QListWidgetItem):
        entry = item.data(Qt.ItemDataRole.UserRole) if item else None
        if isinstance(entry, dict) and entry.get("url"):
            self.edt_url.setText(str(entry["url"]))
            self._on_confirm_launch()

    def _open_manage_presets(self):
        dlg = BrowserPageSettingsDialog(self.model, parent=self)
        dlg.exec()
        self._reload_presets()

    def _on_confirm_launch(self):
        raw = self.edt_url.text().strip()
        try:
            norm_url = normalize_custom_web_url(raw)
        except ValueError as exc:
            QMessageBox.warning(self, "网址无效", str(exc))
            self.edt_url.setFocus()
            return

        if self.chk_save_preset.isChecked():
            pname = self.edt_preset_name.text().strip()
            existing = self.model.get_custom_entries()
            if not any(e["url"] == norm_url and (not pname or e["name"] == pname) for e in existing):
                try:
                    self.model.add_custom_entry(pname, norm_url)
                except ValueError:
                    pass

        try:
            self.model.set_last_custom_url(norm_url)
        except ValueError:
            pass

        self.selected_url = norm_url
        self.accept()


class BatchOpenVidsDialog(QDialog):
    """「🎥 批量打开 Google Vids 页面」对话框：
    支持按分组筛选分身、快捷勾选（全选/已记忆/未在线）、以及三种打开模式：
      1. 各自打开已记忆的 Vids 页面（未记忆时打开默认首页 https://docs.google.com/videos/）
      2. 统一打开指定的 Vids 链接
      3. 多条 Vids 链接逐一对应打开（每行一条 URL，按勾选顺序分配给浏览器分身）
    """

    def __init__(
        self,
        model: BrowserManagerModel,
        online_profile_ids: set[str] | None = None,
        initial_checked_ids: list[str] | None = None,
        default_group: str | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.model = model
        self.online_profile_ids = set(online_profile_ids or ())
        self._checked_ids: set[str] = set(initial_checked_ids or ())
        self.launch_plan: list[tuple[str, str]] = []  # [(profile_id, url), ...]
        self.stagger_sec: float = float(self.model.defaults.get("launch_stagger_sec", 1.8) or 1.8)
        self._visible_pids: list[str] = []
        self.setWindowTitle("🎥 批量打开 Google Vids 页面")
        self.resize(680, 560)
        self._init_ui(default_group)
        self._refresh_list()

    def _init_ui(self, default_group: str | None):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        lbl_intro = QLabel(
            "选择要启动的浏览器分身与 Google Vids 目标页面，软件将按间隔依次打开对应浏览器直达 Vids。"
        )
        lbl_intro.setWordWrap(True)
        lbl_intro.setStyleSheet("color: #475569; font-size: 12px;")
        lay.addWidget(lbl_intro)

        # 筛选与快捷勾选栏
        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        filter_row.addWidget(QLabel("分组筛选:"))
        self.combo_group = QComboBox()
        self.combo_group.addItem("全部分组", "__ALL__")
        for g in self.model.groups:
            self.combo_group.addItem(g, g)
        target_grp = default_group
        if not target_grp:
            has_vids_grp = any(self.model.profile_in_group(p, "Vids分组") for p in self.model.profiles)
            target_grp = "Vids分组" if has_vids_grp else "__ALL__"
        g_idx = self.combo_group.findData(target_grp)
        if g_idx >= 0:
            self.combo_group.setCurrentIndex(g_idx)
        self.combo_group.currentIndexChanged.connect(lambda _i: self._refresh_list())
        filter_row.addWidget(self.combo_group)

        btn_sel_all = QPushButton("全选")
        btn_sel_all.clicked.connect(self._select_all_visible)
        btn_sel_none = QPushButton("全不选")
        btn_sel_none.clicked.connect(self._select_none_visible)
        btn_sel_mem = QPushButton("仅已记忆")
        btn_sel_mem.setToolTip("仅勾选已记忆专属 Google Vids 文档页 (/d/...) 的分身")
        btn_sel_mem.clicked.connect(self._select_memorized_visible)
        btn_sel_offline = QPushButton("仅未在线")
        btn_sel_offline.setToolTip("仅勾选当前未在线的分身")
        btn_sel_offline.clicked.connect(self._select_offline_visible)
        for b in (btn_sel_all, btn_sel_none, btn_sel_mem, btn_sel_offline):
            b.setStyleSheet("padding: 3px 8px; font-size: 11px;")
            filter_row.addWidget(b)
        filter_row.addStretch(1)
        self.lbl_selected_cnt = QLabel("已选: 0 个")
        self.lbl_selected_cnt.setStyleSheet("color: #EA580C; font-weight: bold; font-size: 12px;")
        filter_row.addWidget(self.lbl_selected_cnt)
        lay.addLayout(filter_row)

        # 分身列表
        self.list_profiles = QListWidget()
        self.list_profiles.setStyleSheet("""
            QListWidget {
                background: white;
                border: 1px solid #CBD5E1;
                border-radius: 5px;
                font-size: 12px;
            }
            QListWidget::item { padding: 4px 6px; }
        """)
        self.list_profiles.itemChanged.connect(self._on_item_changed)
        lay.addWidget(self.list_profiles, 1)

        # 目标网址模式
        grp_url = QGroupBox("目标 Google Vids 网址模式")
        u_lay = QVBoxLayout(grp_url)
        u_lay.setSpacing(6)

        self.rad_mode_remembered = QRadioButton(
            f"各自打开已记忆的 Vids 页面（未记忆时打开首页 {DEFAULT_VIDS_URL}）"
        )
        self.rad_mode_single = QRadioButton("统一打开指定的 Vids 链接：")
        self.rad_mode_multi = QRadioButton("多条 Vids 链接逐一对应打开（每行一条，按勾选顺序分配）：")
        self.rad_mode_remembered.setChecked(True)

        u_lay.addWidget(self.rad_mode_remembered)
        u_lay.addWidget(self.rad_mode_single)
        self.edt_single_url = QLineEdit(str(self.model.defaults.get("vids_url") or DEFAULT_VIDS_URL))
        self.edt_single_url.setPlaceholderText("例如：https://docs.google.com/videos/d/xxxx/edit")
        u_lay.addWidget(self.edt_single_url)

        u_lay.addWidget(self.rad_mode_multi)
        self.txt_multi_urls = QPlainTextEdit()
        self.txt_multi_urls.setPlaceholderText(
            "粘贴多条 Google Vids 链接（每行一条），将按勾选顺序一一分配给各浏览器分身：\n"
            "https://docs.google.com/videos/d/doc_1/edit\n"
            "https://docs.google.com/videos/d/doc_2/edit"
        )
        self.txt_multi_urls.setFixedHeight(86)
        self.txt_multi_urls.textChanged.connect(self._update_summary)
        u_lay.addWidget(self.txt_multi_urls)

        for r in (self.rad_mode_remembered, self.rad_mode_single, self.rad_mode_multi):
            r.toggled.connect(self._sync_url_mode_enabled)
        lay.addWidget(grp_url)

        # 底部操作行
        bot = QHBoxLayout()
        bot.setSpacing(8)
        bot.addWidget(QLabel("启动间隔:"))
        self.spin_stagger = QDoubleSpinBox()
        self.spin_stagger.setRange(0.3, 30.0)
        self.spin_stagger.setSingleStep(0.3)
        self.spin_stagger.setSuffix(" 秒")
        self.spin_stagger.setValue(max(0.3, self.stagger_sec))
        bot.addWidget(self.spin_stagger)
        bot.addStretch(1)

        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        self.btn_go = QPushButton("🎥 开始批量打开 (0 个)")
        self.btn_go.setStyleSheet(
            "QPushButton { background-color: #EA580C; color: white; border: none; border-radius: 5px; "
            "padding: 7px 16px; font-weight: bold; font-size: 12px; }"
            "QPushButton:hover { background-color: #C2410C; }"
        )
        self.btn_go.clicked.connect(self._on_accept)
        bot.addWidget(btn_cancel)
        bot.addWidget(self.btn_go)
        lay.addLayout(bot)
        self._sync_url_mode_enabled()

    def _sync_url_mode_enabled(self):
        self.edt_single_url.setEnabled(self.rad_mode_single.isChecked())
        self.txt_multi_urls.setEnabled(self.rad_mode_multi.isChecked())
        self._update_summary()

    def _filtered_profiles(self) -> list[dict]:
        grp = self.combo_group.currentData()
        out = []
        for p in self.model.profiles:
            if not p.get("enabled", True):
                continue
            if grp and grp != "__ALL__" and not self.model.profile_in_group(p, grp):
                continue
            out.append(p)
        return out

    def _refresh_list(self):
        self.list_profiles.blockSignals(True)
        self.list_profiles.clear()
        self._visible_pids = []
        for p in self._filtered_profiles():
            pid = p.get("id", "")
            self._visible_pids.append(pid)
            name = p.get("display_name") or p.get("remark") or pid
            email = p.get("email") or ""
            v_url = p.get("vids_url") or DEFAULT_VIDS_URL
            v_tag = "已记忆文档" if not is_default_vids_url(v_url) else "默认首页"
            on_tag = " · 🟢在线" if pid in self.online_profile_ids else ""
            label = f"{name}  ({email or '未识别邮箱'})  [{v_tag}]{on_tag}"
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, pid)
            it.setToolTip(f"Vids 目标页: {v_url}")
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if pid in self._checked_ids else Qt.CheckState.Unchecked)
            self.list_profiles.addItem(it)
        self.list_profiles.blockSignals(False)
        self._update_summary()

    def _on_item_changed(self, item: QListWidgetItem):
        pid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not pid:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_ids.add(pid)
        else:
            self._checked_ids.discard(pid)
        self._update_summary()

    def _select_all_visible(self):
        self.list_profiles.blockSignals(True)
        for i in range(self.list_profiles.count()):
            it = self.list_profiles.item(i)
            it.setCheckState(Qt.CheckState.Checked)
            self._checked_ids.add(str(it.data(Qt.ItemDataRole.UserRole) or ""))
        self.list_profiles.blockSignals(False)
        self._update_summary()

    def _select_none_visible(self):
        self.list_profiles.blockSignals(True)
        for i in range(self.list_profiles.count()):
            it = self.list_profiles.item(i)
            it.setCheckState(Qt.CheckState.Unchecked)
            self._checked_ids.discard(str(it.data(Qt.ItemDataRole.UserRole) or ""))
        self.list_profiles.blockSignals(False)
        self._update_summary()

    def _select_memorized_visible(self):
        self.list_profiles.blockSignals(True)
        for i in range(self.list_profiles.count()):
            it = self.list_profiles.item(i)
            pid = str(it.data(Qt.ItemDataRole.UserRole) or "")
            p = self.model.get_profile(pid) or {}
            ok = not is_default_vids_url(p.get("vids_url") or DEFAULT_VIDS_URL)
            it.setCheckState(Qt.CheckState.Checked if ok else Qt.CheckState.Unchecked)
            if ok:
                self._checked_ids.add(pid)
            else:
                self._checked_ids.discard(pid)
        self.list_profiles.blockSignals(False)
        self._update_summary()

    def _select_offline_visible(self):
        self.list_profiles.blockSignals(True)
        for i in range(self.list_profiles.count()):
            it = self.list_profiles.item(i)
            pid = str(it.data(Qt.ItemDataRole.UserRole) or "")
            ok = pid not in self.online_profile_ids
            it.setCheckState(Qt.CheckState.Checked if ok else Qt.CheckState.Unchecked)
            if ok:
                self._checked_ids.add(pid)
            else:
                self._checked_ids.discard(pid)
        self.list_profiles.blockSignals(False)
        self._update_summary()

    def _selected_pids_ordered(self) -> list[str]:
        return [pid for pid in self._visible_pids if pid in self._checked_ids]

    def _parse_multi_urls(self) -> list[str]:
        out = []
        for ln in self.txt_multi_urls.toPlainText().splitlines():
            u = ln.strip()
            if u:
                out.append(u)
        return out

    def _update_summary(self):
        pids = self._selected_pids_ordered()
        if self.rad_mode_multi.isChecked():
            urls = self._parse_multi_urls()
            n_run = min(len(pids), len(urls))
            self.lbl_selected_cnt.setText(f"已选分身: {len(pids)} | 链接: {len(urls)} 条")
            self.btn_go.setText(f"🎥 开始批量打开 ({n_run} 个)")
        else:
            self.lbl_selected_cnt.setText(f"已选: {len(pids)} 个")
            self.btn_go.setText(f"🎥 开始批量打开 ({len(pids)} 个)")

    def _on_accept(self):
        pids = self._selected_pids_ordered()
        if not pids:
            QMessageBox.information(self, "提示", "请先勾选至少一个浏览器分身。")
            return
        plan: list[tuple[str, str]] = []
        if self.rad_mode_remembered.isChecked():
            for pid in pids:
                prof = self.model.get_profile(pid)
                if prof:
                    plan.append((pid, self.model.get_effective_url(prof, "vids")))
        elif self.rad_mode_single.isChecked():
            u = self.edt_single_url.text().strip() or DEFAULT_VIDS_URL
            if not u.lower().startswith(("http://", "https://")):
                QMessageBox.warning(self, "链接无效", "请输入以 https:// 或 http:// 开头的 Google Vids 链接。")
                return
            for pid in pids:
                plan.append((pid, u))
        else:
            urls = self._parse_multi_urls()
            if not urls:
                QMessageBox.warning(self, "提示", "请先在文本框中粘贴至少一条 Google Vids 链接（每行一条）。")
                return
            bad = [u for u in urls if not u.lower().startswith(("http://", "https://"))]
            if bad:
                QMessageBox.warning(self, "链接无效", f"存在非 http(s) 链接：{bad[0]}")
                return
            for pid, u in zip(pids, urls):
                plan.append((pid, u))

        self.launch_plan = plan
        self.stagger_sec = float(self.spin_stagger.value())
        self.accept()


class BrowserManagerTabWidget(QWidget):
    """🌐 浏览器管理页签（支持多标签分组、三色记忆页圆球、Ctrl/Shift/拖拽多选及统一网页设置）。"""

    groups_changed = pyqtSignal()

    COL_INDEX = 0
    COL_KIND = 1
    COL_NAME = 2
    COL_EMAIL = 3
    COL_TAGS = 4
    COL_MEM_DOTS = 5
    COL_QUOTA = 6
    COL_STATUS = 7
    COL_ACTIONS = 8

    def __init__(self, model: BrowserManagerModel, plugin_server, main_window=None, parent=None):
        super().__init__(parent)
        self.model = model
        self.plugin_server = plugin_server
        self.mw = main_window
        self._checked_ids: set[str] = set()
        self._visible_profile_ids: list[str] = []
        self._recent_launches: list[tuple[str, float]] = []
        self._refresh_dirty: bool = False
        self._quick_tag_buttons: dict[str, QPushButton] = {}
        self._quick_tag_delete_buttons: dict[str, QPushButton] = {}

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(250)
        self._refresh_timer.timeout.connect(self._on_refresh_timer_timeout)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(180)
        self._search_timer.timeout.connect(self.refresh_table)

        self._init_ui()
        try:
            get_browser_lease_manager().leases_changed.connect(self._on_leases_changed)
        except Exception:
            pass
        self.refresh_group_filter()
        self.refresh_table()

    def _on_leases_changed(self):
        if hasattr(self, "_schedule_refresh"):
            self._schedule_refresh()
        else:
            self.refresh_table()

    @staticmethod
    def _btn(text: str, color: str, hover: str, compact: bool = True) -> QPushButton:
        b = QPushButton(text)
        pad = "4px 5px" if compact else "6px 12px"
        fs = "11px" if compact else "12px"
        b.setStyleSheet(
            f"QPushButton {{ background-color: {color}; color: white; font-weight: bold; "
            f"padding: {pad}; border-radius: 4px; font-size: {fs}; border: none; }}"
            f"QPushButton:hover {{ background-color: {hover}; }}"
            f"QPushButton:disabled {{ background-color: #9CA3AF; }}"
        )
        return b

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        # 顶部工具栏（保留核心操作 + 统一「⚙️ 网页设置」）
        top = QHBoxLayout()
        top.setSpacing(4)

        self.btn_scan = self._btn("🔍 扫描浏览器", "#0EA5E9", "#0284C7")
        self.btn_scan.setToolTip("探测本机 Chrome / Brave / Edge 的多开分身（仅读取 Local State 分身列表，不读取任何隐私凭据）")
        self.btn_scan.clicked.connect(self.on_scan_standard_browsers)
        top.addWidget(self.btn_scan)

        self.btn_add = self._btn("➕ 添加", "#2563EB", "#1D4ED8")
        self.btn_add.setToolTip("手动添加其他 Chromium 浏览器程序 / User Data 目录或单个分身")
        self.btn_add.clicked.connect(self.on_add_browser_dialog)
        top.addWidget(self.btn_add)

        self.btn_import_lnk = self._btn("🔗 导快捷方式", "#7C3AED", "#6D28D9")
        self.btn_import_lnk.setToolTip("批量选择桌面的浏览器分身 .lnk 快捷方式，自动解析分身参数并导入")
        self.btn_import_lnk.clicked.connect(self.on_import_shortcuts)
        top.addWidget(self.btn_import_lnk)

        self.btn_remember_online = self._btn("📌 记在线页", "#059669", "#047857")
        self.btn_remember_online.setToolTip("手动抓取当前在线浏览器的固定网页并保存到对应分身（打开或切换网页时不会自动覆盖已记忆页面）")
        self.btn_remember_online.clicked.connect(self.on_remember_online_clicked)
        top.addWidget(self.btn_remember_online)

        self.btn_remember_muse_id = self._btn("🪪 记Muse身份", "#4F46E5", "#4338CA")
        self.btn_remember_muse_id.setToolTip("为在线的 Muse 浏览器分身记录全局唯一的 Muse 名称（用于极速快派表格回执、冷却同步与按名一键打开）")
        self.btn_remember_muse_id.clicked.connect(self.on_remember_muse_identity_clicked)
        top.addWidget(self.btn_remember_muse_id)

        self.btn_page_settings = self._btn("⚙️ 网页设置", "#475569", "#334155")
        self.btn_page_settings.setToolTip("统一配置批量 Flow/Vids/RH/GPT 记忆页面、Flow 自动加 ?hl=zh-CN 及默认入口")
        self.btn_page_settings.clicked.connect(self.on_open_page_settings)
        top.addWidget(self.btn_page_settings)

        top.addSpacing(4)
        top.addWidget(QLabel("筛选:"))
        self.combo_group_filter = QComboBox()
        self.combo_group_filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_group_filter.setMinimumContentsLength(6)
        self.combo_group_filter.setMinimumWidth(84)
        self.combo_group_filter.setMaximumWidth(145)
        self.combo_group_filter.view().setMinimumWidth(165)
        self.combo_group_filter.view().setTextElideMode(Qt.TextElideMode.ElideNone)
        self.combo_group_filter.currentIndexChanged.connect(lambda _i: self.refresh_table())
        top.addWidget(self.combo_group_filter)

        self.edt_search = QLineEdit()
        self.edt_search.setPlaceholderText("🔍 搜索备注/Muse名/邮箱/标签")
        self.edt_search.setMinimumWidth(70)
        self.edt_search.setMaximumWidth(170)
        self.edt_search.textChanged.connect(lambda _t: self._search_timer.start())
        top.addWidget(self.edt_search)

        top.addStretch(1)
        self.lbl_stats = QLabel("")
        self.lbl_stats.setStyleSheet("font-size: 11px; font-weight: bold; color: #5D4037;")
        top.addWidget(self.lbl_stats)
        root.addLayout(top)

        # 快捷多标签打标条（选多行后点击任意标签胶囊直接打/消标签） + 今日额度筛选
        self._tag_bar = QFrame()
        self._tag_bar.setStyleSheet(
            "QFrame { background:#F8FAFC; border:1px solid #E2E8F0; border-radius:6px; }"
        )
        self._tag_bar.setFixedHeight(38)
        tag_bar_lay = QHBoxLayout(self._tag_bar)
        tag_bar_lay.setContentsMargins(8, 3, 8, 3)
        tag_bar_lay.setSpacing(6)

        lbl_tb = QLabel("🏷️ 快捷打标:")
        lbl_tb.setStyleSheet("border:none;font-size:11px;font-weight:bold;color:#334155;background:transparent;")
        tag_bar_lay.addWidget(lbl_tb)

        self._tag_scroll = QScrollArea()
        self._tag_scroll.setWidgetResizable(True)
        self._tag_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._tag_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._tag_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._tag_scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._tag_scroll.setFixedHeight(28)
        self._tag_scroll.setStyleSheet("background:transparent;border:none;")

        self._tag_chips_widget = QWidget()
        self._tag_chips_widget.setStyleSheet("background:transparent;")
        self._tag_chips_layout = QHBoxLayout(self._tag_chips_widget)
        self._tag_chips_layout.setContentsMargins(0, 1, 0, 1)
        self._tag_chips_layout.setSpacing(5)
        self._tag_chips_layout.addStretch(1)
        self._tag_scroll.setWidget(self._tag_chips_widget)
        tag_bar_lay.addWidget(self._tag_scroll, 1)

        lbl_qf = QLabel("额度:")
        lbl_qf.setStyleSheet("border:none;font-size:11px;font-weight:bold;color:#475569;background:transparent;")
        tag_bar_lay.addWidget(lbl_qf)

        self.combo_quota_filter = QComboBox()
        self.combo_quota_filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_quota_filter.setMinimumWidth(98)
        self.combo_quota_filter.setMaximumWidth(142)
        self.combo_quota_filter.view().setMinimumWidth(168)
        self.combo_quota_filter.setToolTip("按多平台额度与冷却状态（Flow / Muse 冷却 / PixVerse / Dola 7天冷却 / GPT / RH）快速筛选浏览器分身")
        for lbl, key in (
            ("全部额度", "all"),
            ("🌊 Flow可用(含未检)", "flow_usable"),
            ("🌊 Flow有积分", "flow_positive"),
            ("✨ Muse 可用", "muse_available"),
            ("❄️ Muse 冷却中/未登录", "muse_unavailable"),
            ("💎 Gemini 可用", "gemini_available"),
            ("❄️ Gemini 冷却中/未登录", "gemini_unavailable"),
            ("🎥 Vids 本月可用", "vids_available"),
            ("⛔ Vids 本月已满", "vids_exhausted"),
            ("🎞️ PixVerse可用(含未检)", "pixverse_usable"),
            ("🔒 PixVerse未登录", "pixverse_not_logged_in"),
            ("🌟 Dola 7天冷却可用", "dola_available"),
            ("⏳ Dola 冷却中/未登录", "dola_unavailable"),
            ("⚡ H3可用(含未检)", "rh_usable"),
            ("🔒 H3未登录", "rh_not_logged_in"),
            ("🎨 GPT可用(含未检)", "gpt_usable"),
            ("🔒 GPT未登录", "gpt_not_logged_in"),
            ("❌ 任意已用完/异常", "any_exhausted"),
        ):
            self.combo_quota_filter.addItem(lbl, key)
        self.combo_quota_filter.currentIndexChanged.connect(lambda _i: self.refresh_table())
        tag_bar_lay.addWidget(self.combo_quota_filter)

        self.btn_add_group_menu = self._btn("🏷️ 添加组 ▾", "#0F766E", "#115E59")
        self.btn_add_group_menu.setToolTip("展开选择分组添加给所选分身，或新建/管理标签颜色")
        self.btn_add_group_menu.clicked.connect(self._on_open_add_group_menu)
        tag_bar_lay.addWidget(self.btn_add_group_menu)

        self.lbl_tag_hint = QLabel("未选中行")
        self.lbl_tag_hint.setStyleSheet("border:none;font-size:11px;color:#64748B;background:transparent;")
        tag_bar_lay.addWidget(self.lbl_tag_hint)
        root.addWidget(self._tag_bar)

        # 主表格（9 列：支持拖拽/Ctrl/Shift 多选 + 彩色多标签 + 三色记忆页圆球 + 三平台彩色额度胶囊）
        self.tbl_profiles = QTableWidget(0, 9)
        self.tbl_profiles.setHorizontalHeaderLabels([
            "#", "浏览器", "分身 / 备注", "账号邮箱",
            "标签分组 (点击可改)", "记忆页", "额度 (F·DL·PX·G)", "状态", "快捷操作",
        ])
        self.tbl_profiles.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_profiles.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tbl_profiles.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_profiles.verticalHeader().setVisible(False)
        self.tbl_profiles.verticalHeader().setDefaultSectionSize(32)
        hdr = self.tbl_profiles.horizontalHeader()
        hdr.setSectionResizeMode(self.COL_INDEX, QHeaderView.ResizeMode.Fixed)
        self.tbl_profiles.setColumnWidth(self.COL_INDEX, 36)
        hdr.setSectionResizeMode(self.COL_KIND, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_NAME, QHeaderView.ResizeMode.Interactive)
        self.tbl_profiles.setColumnWidth(self.COL_NAME, 145)
        hdr.setSectionResizeMode(self.COL_EMAIL, QHeaderView.ResizeMode.Interactive)
        self.tbl_profiles.setColumnWidth(self.COL_EMAIL, 138)
        hdr.setSectionResizeMode(self.COL_TAGS, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(self.COL_MEM_DOTS, QHeaderView.ResizeMode.Fixed)
        self.tbl_profiles.setColumnWidth(self.COL_MEM_DOTS, 86)
        hdr.setSectionResizeMode(self.COL_QUOTA, QHeaderView.ResizeMode.Fixed)
        self.tbl_profiles.setColumnWidth(self.COL_QUOTA, 224)
        hdr.setSectionResizeMode(self.COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_ACTIONS, QHeaderView.ResizeMode.Fixed)
        self.tbl_profiles.setColumnWidth(self.COL_ACTIONS, 334)
        self.tbl_profiles.setMouseTracking(True)

        self._tags_delegate = TagPillsDelegate(parent=self.tbl_profiles)
        self._tags_delegate.clicked.connect(self._on_tag_cell_clicked)
        self.tbl_profiles.setItemDelegateForColumn(self.COL_TAGS, self._tags_delegate)

        self._dots_delegate = MemoryDotsDelegate(parent=self.tbl_profiles)
        self._dots_delegate.dot_clicked.connect(self._on_mem_dot_clicked)
        self.tbl_profiles.setItemDelegateForColumn(self.COL_MEM_DOTS, self._dots_delegate)

        self._quota_delegate = QuotaPillsDelegate(parent=self.tbl_profiles)
        self.tbl_profiles.setItemDelegateForColumn(self.COL_QUOTA, self._quota_delegate)

        self._action_delegate = TableButtonDelegate(
            ["Flow", "Vids", "Dola", "PX", "Muse", "Gem", "GPT", "关"],
            parent=self.tbl_profiles,
            colors=["#2563EB", "#EA580C", "#0EA5E9", "#DB2777", "#4F46E5", "#0891B2", "#0F766E", "#E11D48"],
            hover_colors=["#1D4ED8", "#C2410C", "#0284C7", "#BE185D", "#4338CA", "#0E7490", "#115E59", "#BE123C"],
            font_px=11,
            padding=3,
        )
        self._action_delegate.clicked.connect(self._on_action_btn_clicked)
        self.tbl_profiles.setItemDelegateForColumn(self.COL_ACTIONS, self._action_delegate)

        self.tbl_profiles.itemSelectionChanged.connect(self._on_table_selection_changed)
        self.tbl_profiles.cellDoubleClicked.connect(self._on_cell_double_clicked)
        self.tbl_profiles.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tbl_profiles.customContextMenuRequested.connect(self._on_table_context_menu)
        root.addWidget(self.tbl_profiles, 1)

        # 底部单行紧凑操作栏
        bot = QHBoxLayout()
        bot.setSpacing(3)

        self.btn_toggle_all = self._btn("☑️ 全选", "#475569", "#334155")
        self.btn_toggle_all.setToolTip("全选 / 取消全选当前筛选的分身（也可直接拖拽或 Ctrl / Shift 多选）")
        self.btn_toggle_all.clicked.connect(self.on_toggle_select_all)
        bot.addWidget(self.btn_toggle_all)

        self.btn_batch_open_flow = self._btn("🚀 开Flow", "#16A34A", "#15803D")
        self.btn_batch_open_flow.setToolTip("依次打开选中的分身并直达其 Flow 记忆页面")
        self.btn_batch_open_flow.clicked.connect(lambda: self.on_batch_launch("flow"))
        bot.addWidget(self.btn_batch_open_flow)

        self.btn_batch_open_vids = self._btn("🎥 开Vids", "#EA580C", "#C2410C")
        self.btn_batch_open_vids.setToolTip(
            "选中分身时直接依次打开 Google Vids 记忆页面；\n"
            "未选中分身时打开「批量打开 Google Vids 页面」配置窗（支持按分组/多条链接批量打开）"
        )
        self.btn_batch_open_vids.clicked.connect(lambda: self.on_batch_launch("vids"))
        bot.addWidget(self.btn_batch_open_vids)

        self.btn_batch_open_dola = self._btn("🌱 开Dola", "#0EA5E9", "#0284C7")
        self.btn_batch_open_dola.setToolTip("依次打开选中的分身并直达 Dola (Seedance 2.0) 页面")
        self.btn_batch_open_dola.clicked.connect(lambda: self.on_batch_launch("dola"))
        bot.addWidget(self.btn_batch_open_dola)

        self.btn_batch_open_pixverse = self._btn("🎞️ 开PX", "#DB2777", "#BE185D")
        self.btn_batch_open_pixverse.setToolTip("依次打开选中的分身并直达 PixVerse (app.pixverse.ai) 页面")
        self.btn_batch_open_pixverse.clicked.connect(lambda: self.on_batch_launch("pixverse"))
        bot.addWidget(self.btn_batch_open_pixverse)

        self.btn_batch_open_muse = self._btn("✨ 开Muse", "#4F46E5", "#4338CA")
        self.btn_batch_open_muse.setToolTip("依次打开选中的分身并直达 Muse 新旁聊 (https://muse.ai/thread/new) 页面")
        self.btn_batch_open_muse.clicked.connect(lambda: self.on_batch_launch("muse"))
        bot.addWidget(self.btn_batch_open_muse)

        self.btn_batch_open_gemini = self._btn("💎 开Gem", "#0891B2", "#0E7490")
        self.btn_batch_open_gemini.setToolTip("依次打开选中的分身并直达 Gemini 页面 (https://gemini.google.com/app)")
        self.btn_batch_open_gemini.clicked.connect(lambda: self.on_batch_launch("gemini"))
        bot.addWidget(self.btn_batch_open_gemini)

        self.btn_batch_open_rh = self._btn("🎬 开RH", "#0EA5E9", "#0284C7")
        self.btn_batch_open_rh.setToolTip("依次打开选中的分身并直达其 RunningHub 记忆页面")
        self.btn_batch_open_rh.clicked.connect(lambda: self.on_batch_launch("runninghub"))
        bot.addWidget(self.btn_batch_open_rh)

        self.btn_batch_open_gpt = self._btn("🤖 开GPT", "#10A37F", "#0E8A6D")
        self.btn_batch_open_gpt.setToolTip("依次打开选中的分身并直达其 ChatGPT 生图页面")
        self.btn_batch_open_gpt.clicked.connect(lambda: self.on_batch_launch("chatgpt"))
        bot.addWidget(self.btn_batch_open_gpt)

        self.btn_batch_open_custom = self._btn("🌐 开自定义", "#7C3AED", "#6D28D9")
        self.btn_batch_open_custom.setToolTip("输入自定义链接，或从「网页设置」中预设的自定义网站列表选择并批量打开所选分身")
        self.btn_batch_open_custom.clicked.connect(self.on_batch_launch_custom)
        bot.addWidget(self.btn_batch_open_custom)

        self.btn_batch_close = self._btn("❌ 关窗", "#E11D48", "#BE123C")
        self.btn_batch_close.setToolTip("批量精准关闭所选分身窗口")
        self.btn_batch_close.clicked.connect(self.on_batch_close)
        bot.addWidget(self.btn_batch_close)

        self.btn_delete = self._btn("🗑️ 移除", "#DC2626", "#B91C1C")
        self.btn_delete.setToolTip("从列表中移除选中的分身（不删除本地浏览器数据）")
        self.btn_delete.clicked.connect(self.on_delete_selected)
        bot.addWidget(self.btn_delete)

        lbl_tip = QLabel("💡 拖拽 / Ctrl / Shift 多选 · 点小圆球直接修改记忆网页")
        lbl_tip.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_tip.setStyleSheet("font-size: 11px; color: #64748B;")
        bot.addWidget(lbl_tip, 1)

        root.addLayout(bot)

    def _ensure_plugin_server_started(self):
        if self.plugin_server and hasattr(self.plugin_server, "is_running") and not self.plugin_server.is_running():
            try:
                started = self.plugin_server.start()
                if started and self.mw and hasattr(self.mw, "update_plugin_status_ui"):
                    self.mw.update_plugin_status_ui()
            except Exception:
                pass

    def _on_refresh_timer_timeout(self):
        if not self.isVisible():
            self._refresh_dirty = True
            return
        self._refresh_dirty = False
        self.refresh_table()

    def _on_action_btn_clicked(self, row: int, btn_idx: int):
        if not (0 <= row < len(self._visible_profile_ids)):
            return
        pid = self._visible_profile_ids[row]
        if btn_idx == 0:
            self._launch_single(pid, "flow")
        elif btn_idx == 1:
            self._launch_single(pid, "vids")
        elif btn_idx == 2:
            self._launch_single(pid, "dola")
        elif btn_idx == 3:
            self._launch_single(pid, "pixverse")
        elif btn_idx == 4:
            self._launch_single(pid, "muse")
        elif btn_idx == 5:
            self._launch_single(pid, "gemini")
        elif btn_idx == 6:
            self._launch_single(pid, "chatgpt")
        elif btn_idx == 7:
            self._close_single(pid)

    def showEvent(self, event):
        super().showEvent(event)
        self._ensure_plugin_server_started()
        if self._refresh_dirty or self.tbl_profiles.rowCount() == 0:
            self._refresh_dirty = False
            self.refresh_table()

    def refresh_group_filter(self):
        cur = self.combo_group_filter.currentData() if self.combo_group_filter.count() else None
        self.combo_group_filter.blockSignals(True)
        self.combo_group_filter.clear()
        self.combo_group_filter.addItem("全部分组", "__ALL__")
        for g in self.model.groups:
            self.combo_group_filter.addItem(_make_color_dot_icon(self.model.get_group_color(g), 10), g, g)
        if cur:
            idx = self.combo_group_filter.findData(cur)
            if idx >= 0:
                self.combo_group_filter.setCurrentIndex(idx)
        self.combo_group_filter.blockSignals(False)
        self._rebuild_quick_tag_chips()

    def _rebuild_quick_tag_chips(self):
        if not hasattr(self, "_tag_chips_layout"):
            return
        while self._tag_chips_layout.count():
            item = self._tag_chips_layout.takeAt(0)
            if item and item.widget():
                item.widget().deleteLater()
        self._quick_tag_buttons.clear()
        self._quick_tag_delete_buttons.clear()

        ordered = [g for g in self.model.groups if g != "默认分组"]
        if "默认分组" in self.model.groups:
            ordered.append("默认分组")

        for g in ordered:
            col = self.model.get_group_color(g)
            can_delete = g != "默认分组"

            pill = QFrame()
            pill.setObjectName("tagChipPill")
            pill.setFixedHeight(22)
            pill.setStyleSheet(
                f"QFrame#tagChipPill {{ background:{col}; border-radius:10px; border:none; }}"
            )
            pill_lay = QHBoxLayout(pill)
            pill_lay.setContentsMargins(0, 0, 0, 0)
            pill_lay.setSpacing(0)

            btn = QPushButton(f"+ {g}")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
            if can_delete:
                btn.setToolTip(f"为选中分身添加 / 移除「{g}」标签（支持多标签共存；右键或点右侧 × 可删除）")
                btn.setStyleSheet(
                    "QPushButton { background:transparent; color:#FFFFFF; font-weight:bold; font-size:11px; "
                    "padding:0px 5px 0px 8px; border:none; border-top-left-radius:10px; border-bottom-left-radius:10px; }"
                    "QPushButton:hover { background:rgba(15, 23, 42, 0.16); }"
                )
            else:
                btn.setToolTip(f"为选中分身添加 / 移除「{g}」标签（默认分组不可删除；右键可修改颜色）")
                btn.setStyleSheet(
                    "QPushButton { background:transparent; color:#FFFFFF; font-weight:bold; font-size:11px; "
                    "padding:0px 9px; border:none; border-radius:10px; }"
                    "QPushButton:hover { background:rgba(15, 23, 42, 0.16); }"
                )
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, b=btn, grp=g: self._on_tag_chip_context_menu(grp, b.mapToGlobal(pos))
            )
            btn.clicked.connect(lambda _chk=False, grp=g: self._on_quick_tag_clicked(grp))
            pill_lay.addWidget(btn)
            self._quick_tag_buttons[g] = btn

            if can_delete:
                btn_del = QPushButton("×")
                btn_del.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_del.setFixedWidth(18)
                btn_del.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
                btn_del.setToolTip(f"删除「{g}」标签分组（会先弹出确认）")
                btn_del.setStyleSheet(
                    "QPushButton { background:transparent; color:rgba(255,255,255,0.88); font-weight:bold; "
                    "font-size:12px; padding:0px 1px 1px 0px; border:none; "
                    "border-left:1px solid rgba(255,255,255,0.28); "
                    "border-top-right-radius:10px; border-bottom-right-radius:10px; }"
                    "QPushButton:hover { background:#DC2626; color:#FFFFFF; }"
                )
                btn_del.clicked.connect(lambda _chk=False, grp=g: self._on_delete_group_requested(grp))
                pill_lay.addWidget(btn_del)
                self._quick_tag_delete_buttons[g] = btn_del

            self._tag_chips_layout.addWidget(pill)
        self._tag_chips_layout.addStretch(1)

    def _sync_tag_hint(self):
        if not hasattr(self, "lbl_tag_hint"):
            return
        cnt = len(self._checked_ids)
        self.lbl_tag_hint.setText(f"已选 {cnt} 行 · 点标签切换" if cnt else "未选中 · 可拖拽/Ctrl/Shift多选")

    def _apply_checked_selection_to_table(self):
        sel_model = self.tbl_profiles.selectionModel()
        if not sel_model:
            return
        self.tbl_profiles.blockSignals(True)
        try:
            sel_model.clearSelection()
            m = self.tbl_profiles.model()
            flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
            for r, pid in enumerate(self._visible_profile_ids):
                if pid in self._checked_ids:
                    sel_model.select(m.index(r, 0), flags)
        finally:
            self.tbl_profiles.blockSignals(False)
        self._sync_tag_hint()

    def _current_gpt_daily_limit(self) -> int:
        mw = getattr(self, "mw", None)
        if mw is not None:
            gtab = mw._get_loaded_tab("gpt_image") if hasattr(mw, "_get_loaded_tab") else getattr(mw, "gpt_image_tab", None)
            if gtab is not None:
                gmodel = getattr(gtab, "model", None)
                if gmodel is not None and isinstance(getattr(gmodel, "settings", None), dict):
                    mode = str(gmodel.settings.get("gpt_quota_mode") or "feedback").strip().lower()
                    if mode != "fixed":
                        return 0
                    try:
                        return max(1, min(20, int(gmodel.settings.get("max_tasks_per_account", 3) or 3)))
                    except Exception:
                        pass
                if hasattr(gtab, "spin_max_per_acc"):
                    try:
                        return max(1, min(20, int(gtab.spin_max_per_acc.value())))
                    except Exception:
                        pass
        return 0

    def _paid_gpt_groups(self) -> list[str]:
        mw = getattr(self, "mw", None)
        if mw is not None:
            gtab = mw._get_loaded_tab("gpt_image") if hasattr(mw, "_get_loaded_tab") else getattr(mw, "gpt_image_tab", None)
            gmodel = getattr(gtab, "model", None) if gtab is not None else None
            if gmodel is not None and isinstance(getattr(gmodel, "settings", None), dict):
                raw = gmodel.settings.get("paid_gpt_groups") or []
                return [str(g).strip() for g in raw if str(g or "").strip()]
        return []

    def _filtered_profiles(self) -> list[dict]:
        grp = self.combo_group_filter.currentData()
        q_filter = str(self.combo_quota_filter.currentData() or "all") if hasattr(self, "combo_quota_filter") else "all"
        q = self.edt_search.text().strip().lower()
        gpt_lim = self._current_gpt_daily_limit()
        paid_groups = self._paid_gpt_groups()
        has_qsum = callable(getattr(self.model, "get_today_quota_summary", None))
        out = []
        for p in self.model.profiles:
            if grp and grp != "__ALL__" and not self.model.profile_in_group(p, str(grp)):
                continue
            if q_filter != "all" and has_qsum:
                qs = self.model.get_today_quota_summary(p, gpt_limit=gpt_lim, paid_gpt_groups=paid_groups)
                fs = qs["flow"]["state"]
                rs = qs["rh"]["state"]
                gs = qs["gpt"]["state"]
                pxs = (qs.get("pixverse") or {}).get("state", "untested")
                dls = (qs.get("dola") or {}).get("state", "available")
                mss = (qs.get("muse") or {}).get("state", "available")
                gms = (qs.get("gemini") or {}).get("state", "available")
                vss = (qs.get("vids") or {}).get("state", "available")
                if q_filter == "flow_usable" and fs == "exhausted":
                    continue
                elif q_filter == "flow_positive" and fs != "available":
                    continue
                elif q_filter == "muse_available" and mss != "available":
                    continue
                elif q_filter == "muse_unavailable" and mss == "available":
                    continue
                elif q_filter == "gemini_available" and gms != "available":
                    continue
                elif q_filter == "gemini_unavailable" and gms == "available":
                    continue
                elif q_filter == "vids_available" and vss != "available":
                    continue
                elif q_filter == "vids_exhausted" and vss != "exhausted":
                    continue
                elif q_filter == "pixverse_usable" and pxs in ("used", "not_logged_in"):
                    continue
                elif q_filter == "pixverse_not_logged_in" and pxs != "not_logged_in":
                    continue
                elif q_filter == "dola_available" and dls != "available":
                    continue
                elif q_filter == "dola_unavailable" and dls == "available":
                    continue
                elif q_filter == "rh_usable" and rs in ("used", "not_logged_in"):
                    continue
                elif q_filter == "rh_not_logged_in" and rs != "not_logged_in":
                    continue
                elif q_filter == "gpt_usable" and gs in ("exhausted", "cooldown", "not_logged_in"):
                    continue
                elif q_filter == "gpt_not_logged_in" and gs != "not_logged_in":
                    continue
                elif q_filter == "any_exhausted" and not (
                    fs == "exhausted"
                    or rs in ("used", "not_logged_in")
                    or gs in ("exhausted", "cooldown", "not_logged_in")
                    or gms in ("cooldown", "not_logged_in")
                ):
                    continue
            if q:
                blob = " ".join([
                    str(p.get("remark") or ""),
                    str(p.get("muse_name") or ""),
                    str(p.get("display_name") or ""),
                    str(p.get("profile_dir") or ""),
                    str(p.get("email") or ""),
                    " ".join(self.model.get_profile_groups(p)),
                    str(p.get("flow_url") or ""),
                    str(p.get("vids_url") or ""),
                    str(p.get("runninghub_url") or ""),
                    str(p.get("gpt_url") or ""),
                ]).lower()
                if q not in blob:
                    continue
            out.append(p)
        out.sort(
            key=lambda p: (
                str(p.get("browser_kind") or ""),
                natural_profile_sort_key(p.get("profile_dir") or p.get("display_name") or ""),
            )
        )
        return out

    def _online_client_map(self) -> tuple[dict[str, dict], int]:
        """返回 (profile_id -> online client dict, 未匹配主标签页数)。"""
        out = {}
        if not self.plugin_server:
            return out, 0
        try:
            getter = getattr(self.plugin_server, "get_online_clients", None) or getattr(self.plugin_server, "get_all_clients", None)
            clients = list((getter() if getter else []) or [])
        except Exception:
            return out, 0
        unmatched = 0
        for c in clients:
            if not isinstance(c, dict) or c.get("secondary_tab"):
                continue
            matched = self.model.match_client_to_profile(c)
            if matched and matched.get("id"):
                mpid = matched["id"]
                raw_plat = str(c.get("platform") or "flow").strip().lower()
                lbl = {
                    "runninghub": "RH",
                    "chatgpt": "GPT",
                    "gpt": "GPT",
                    "vids": "Vids",
                    "dola": "Dola",
                    "seedance": "Dola",
                    "muse": "Muse",
                    "pixverse": "PX",
                    "gemini": "Gemini",
                    "gemini_music": "Gemini",
                    "colab": "Colab",
                    "colab_h3": "Colab",
                }.get(raw_plat, "Flow")
                if mpid not in out:
                    entry = dict(c)
                    entry["_platforms"] = [lbl]
                    entry["_not_logged_plats"] = [lbl] if (raw_plat in ("runninghub", "chatgpt", "gpt", "muse", "gemini", "gemini_music", "dola", "pixverse") and c.get("logged_in") is False) else []
                    out[mpid] = entry
                else:
                    plats = out[mpid].setdefault("_platforms", [])
                    if lbl not in plats:
                        plats.append(lbl)
                    if raw_plat in ("runninghub", "chatgpt", "gpt", "muse", "gemini", "gemini_music", "dola", "pixverse") and c.get("logged_in") is False:
                        nl_plats = out[mpid].setdefault("_not_logged_plats", [])
                        if lbl not in nl_plats:
                            nl_plats.append(lbl)
            elif c.get("instance_id") or c.get("email") or c.get("url"):
                unmatched += 1
        return out, unmatched

    def refresh_table(self):
        self._refresh_dirty = False
        rows = self._filtered_profiles()
        online_map, unmatched_online = self._online_client_map()
        self._visible_profile_ids = [p["id"] for p in rows]

        online_cnt = 0
        leased_cnt = 0
        mem_flow_cnt = 0
        mem_vids_cnt = 0
        mem_rh_cnt = 0
        mem_gpt_cnt = 0
        try:
            all_leases = get_browser_lease_manager().get_all_leases()
        except Exception:
            all_leases = {}

        self.tbl_profiles.blockSignals(True)
        try:
            with bulk_table_update(self.tbl_profiles):
                self.tbl_profiles.setRowCount(len(rows))
                for r, p in enumerate(rows):
                    pid = p["id"]

                    idx_item = QTableWidgetItem(str(r + 1))
                    idx_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    idx_item.setData(Qt.ItemDataRole.UserRole, pid)
                    idx_item.setToolTip(f"第 {r + 1} 行 · 分身目录：{p.get('profile_dir') or 'Default'}")
                    self.tbl_profiles.setItem(r, self.COL_INDEX, idx_item)

                    kind_item = QTableWidgetItem(_browser_kind_label(p.get("browser_kind", "")))
                    kind_item.setToolTip(p.get("exe_path") or "")
                    self.tbl_profiles.setItem(r, self.COL_KIND, kind_item)

                    remark = p.get("remark") or ""
                    muse_name = str(p.get("muse_name") or "").strip()
                    disp = p.get("display_name") or p.get("profile_dir") or "Default"
                    pdir = p.get("profile_dir") or ""
                    name_txt = f"{remark} ({pdir})" if remark and pdir and remark != pdir else (remark or f"{disp} [{pdir}]" if pdir and disp != pdir else disp)
                    if muse_name:
                        name_txt = f"{name_txt} [🪪 {muse_name}]"
                    name_item = QTableWidgetItem(name_txt)
                    name_item.setToolTip(
                        f"备注: {remark or '-'}\n"
                        f"Muse 唯一名称: {muse_name or '-'}\n"
                        f"显示名: {disp}\n分身目录: {pdir}\n实例ID: {p.get('instance_id') or '-'}\nUser Data: {p.get('user_data_dir') or '-'}"
                    )
                    self.tbl_profiles.setItem(r, self.COL_NAME, name_item)

                    email_item = QTableWidgetItem(p.get("email") or "-")
                    self.tbl_profiles.setItem(r, self.COL_EMAIL, email_item)

                    tags = self.model.get_profile_groups(p)
                    tag_pairs = [(g, self.model.get_group_color(g)) for g in tags]
                    grp_item = QTableWidgetItem("")
                    grp_item.setData(Qt.ItemDataRole.UserRole, tag_pairs)
                    grp_item.setToolTip(f"所属标签：{', '.join(tags)}\n（点击可快速增删标签）")
                    self.tbl_profiles.setItem(r, self.COL_TAGS, grp_item)

                    flow_url = p.get("flow_url") or DEFAULT_FLOW_URL
                    flow_is_mem = not is_default_flow_url(flow_url)
                    if flow_is_mem:
                        mem_flow_cnt += 1
                    vids_url = p.get("vids_url") or DEFAULT_VIDS_URL
                    vids_is_mem = not is_default_vids_url(vids_url)
                    if vids_is_mem:
                        mem_vids_cnt += 1
                    rh_url = p.get("runninghub_url") or DEFAULT_RUNNINGHUB_URL
                    rh_is_mem = not is_default_runninghub_url(rh_url)
                    if rh_is_mem:
                        mem_rh_cnt += 1
                    gpt_url = p.get("gpt_url") or DEFAULT_GPT_URL
                    gpt_is_mem = not is_default_gpt_url(gpt_url)
                    if gpt_is_mem:
                        mem_gpt_cnt += 1

                    dots_item = QTableWidgetItem("")
                    dots_item.setData(Qt.ItemDataRole.UserRole, {
                        "flow_mem": flow_is_mem,
                        "vids_mem": vids_is_mem,
                        "rh_mem": rh_is_mem,
                        "gpt_mem": gpt_is_mem,
                        "flow_url": flow_url,
                        "vids_url": vids_url,
                        "rh_url": rh_url,
                        "gpt_url": gpt_url,
                    })
                    self.tbl_profiles.setItem(r, self.COL_MEM_DOTS, dots_item)

                    # COL_QUOTA: 今日三平台彩色额度胶囊 (Flow 积分 / RunningHub H3 / GPT 次数或 Pro 无限)
                    gpt_lim = self._current_gpt_daily_limit()
                    paid_groups = self._paid_gpt_groups()
                    if callable(getattr(self.model, "get_today_quota_summary", None)):
                        try:
                            qsum = self.model.get_today_quota_summary(pid, gpt_limit=gpt_lim, paid_gpt_groups=paid_groups)
                        except Exception:
                            qsum = {
                                "flow": {"state": "untested", "points": None, "updated_at": ""},
                                "rh": {"state": "untested", "updated_at": ""},
                                "gpt": {"state": "untested", "is_pro": False, "used": 0, "limit": gpt_lim, "remaining": gpt_lim, "updated_at": ""},
                            }
                    else:
                        qsum = {
                            "flow": {"state": "untested", "points": None, "updated_at": ""},
                            "rh": {"state": "untested", "updated_at": ""},
                            "gpt": {"state": "untested", "is_pro": False, "used": 0, "limit": gpt_lim, "remaining": gpt_lim, "updated_at": ""},
                        }

                    f_info = qsum["flow"]
                    rh_info = qsum["rh"]
                    g_info = qsum["gpt"]
                    q_tip_lines = []
                    if f_info["state"] == "untested" or f_info["points"] is None:
                        q_tip_lines.append("🌊 Flow 积分：未检测（自动分批可打开检测并分配）")
                    elif int(f_info["points"]) <= 0:
                        q_tip_lines.append(f"🌊 Flow 积分：0 分（今日已耗尽，自动分批将跳过）" + (f" · {f_info['updated_at']}" if f_info.get("updated_at") else ""))
                    else:
                        q_tip_lines.append(f"🌊 Flow 积分：剩 {int(f_info['points'])} 分（优先分配）" + (f" · {f_info['updated_at']}" if f_info.get("updated_at") else ""))

                    if rh_info["state"] == "not_logged_in":
                        r_why = f"（{rh_info['reason']}）" if rh_info.get("reason") else ""
                        q_tip_lines.append(
                            f"🔒 RunningHub H3：未登录{r_why}（自动分批与分配将自动跳过；登录 RunningHub 后自动恢复，右键也可重置）"
                            + (f" · {rh_info['updated_at']}" if rh_info.get("updated_at") else "")
                        )
                    elif rh_info["state"] == "available":
                        q_tip_lines.append("⚡ RunningHub H3：今日免费额度可用（优先分配）" + (f" · {rh_info['updated_at']}" if rh_info.get("updated_at") else ""))
                    elif rh_info["state"] == "used":
                        q_tip_lines.append("⚡ RunningHub H3：今日免费额度已用完（自动分批将跳过）" + (f" · {rh_info['updated_at']}" if rh_info.get("updated_at") else ""))
                    else:
                        q_tip_lines.append("⚡ RunningHub H3：未检测（自动分批可打开检测）")

                    if g_info["state"] == "not_logged_in":
                        g_why = f"（{g_info['reason']}）" if g_info.get("reason") else ""
                        q_tip_lines.append(
                            f"🔒 GPT 生图：未登录{g_why}（自动分批与分配将自动跳过；登录 ChatGPT 后自动恢复，右键也可重置）"
                            + (f" · {g_info['updated_at']}" if g_info.get("updated_at") else "")
                        )
                    elif g_info["state"] == "cooldown":
                        cd_ts = float(g_info.get("cooldown_until") or 0.0)
                        rem_h = max(0.1, (cd_ts - time.time()) / 3600.0)
                        until_str = time.strftime("%m-%d %H:%M", time.localtime(cd_ts)) if cd_ts > 0 else ""
                        pro_tag = " [付费 Pro]" if g_info.get("is_pro") else ""
                        cd_why = f" · {g_info['cooldown_reason']}" if g_info.get("cooldown_reason") else ""
                        until_hint = f"预计 {until_str} 解锁，" if until_str else ""
                        q_tip_lines.append(
                            f"🎨 全自动生图(GPT){pro_tag}：配额/异常冷却中（{until_hint}剩余约 {rem_h:.1f} 小时{cd_why}，右键可立即解除冷却）"
                        )
                    elif g_info["state"] == "pro_unlimited" or g_info.get("is_pro"):
                        q_tip_lines.append(f"👑 全自动生图(GPT) [付费 Pro 分组]：无每日额度限制（今日已生成 {g_info.get('used', 0)} 张，持续优先分配）" + (f" · {g_info['updated_at']}" if g_info.get("updated_at") else ""))
                    elif g_info.get("feedback_mode"):
                        if g_info["state"] == "available":
                            q_tip_lines.append(
                                f"🎨 全自动生图(GPT)：实时反馈检测额度（不限固定次数，今日已生成 {g_info.get('used', 0)} 张，触达上限将按页面反馈自动记录解锁时间或冷却 24h）"
                                + (f" · {g_info['updated_at']}" if g_info.get("updated_at") else "")
                            )
                        else:
                            q_tip_lines.append("🎨 全自动生图(GPT)：实时反馈检测额度（未检测，自动分批将持续出图直至页面反馈额度不足后冷却）")
                    elif g_info["state"] == "exhausted":
                        q_tip_lines.append(f"🎨 全自动生图(GPT)：今日已刷 {g_info['used']}/{g_info['limit']} 次，剩余 0 次（自动分批将跳过）" + (f" · {g_info['updated_at']}" if g_info.get("updated_at") else ""))
                    elif g_info["state"] == "available":
                        q_tip_lines.append(f"🎨 全自动生图(GPT)：今日已刷 {g_info['used']}/{g_info['limit']} 次，剩余 {g_info['remaining']} 次（优先分配）" + (f" · {g_info['updated_at']}" if g_info.get("updated_at") else ""))
                    else:
                        q_tip_lines.append(f"🎨 全自动生图(GPT)：未检测（普通账号每日 {g_info['limit']} 次，自动分批可满额分配）")
                    px_info = qsum.get("pixverse") or {}
                    dl_info = qsum.get("dola") or {}
                    if px_info.get("state") == "not_logged_in":
                        q_tip_lines.append("🔒 PixVerse：未登录（自动轮换将跳过）")
                    elif px_info.get("state") == "used":
                        q_tip_lines.append("🎞️ PixVerse：今日 30 积分已用完（次日重置）")
                    elif px_info.get("state") == "available":
                        q_tip_lines.append(f"🎞️ PixVerse：今日可用（积分 {px_info.get('points') if px_info.get('points') is not None else 30}）")
                    else:
                        q_tip_lines.append("🎞️ PixVerse：未检测（每日可领 30 分生成 1 条 540P·4s）")

                    if dl_info.get("state") == "not_logged_in":
                        q_tip_lines.append("🔒 Dola：未登录（自动轮换将跳过）")
                    elif dl_info.get("state") == "cooldown":
                        rem_s = float(dl_info.get("remaining_sec") or 0.0)
                        rem_lbl = self.model.format_dola_cooldown_short(rem_s) if hasattr(self.model, "format_dola_cooldown_short") else f"剩{rem_s/86400:.1f}天"
                        q_tip_lines.append(f"⏳ Dola (Seedance 2.0)：7 天冷却中（{rem_lbl} · 上次成功：{dl_info.get('last_used_at') or '-'}）")
                    else:
                        last_dl = dl_info.get("last_used_at") or "未使用"
                        q_tip_lines.append(f"🌟 Dola (Seedance 2.0)：当前可用（4~10s 资产图直出 · 上次使用：{last_dl}）")
                    ms_info = qsum.get("muse") or {}
                    if ms_info.get("state") == "not_logged_in":
                        q_tip_lines.append("🔒 Muse：未登录（自动轮换将跳过）")
                    elif ms_info.get("state") == "cooldown":
                        rem_ms = float(ms_info.get("remaining_sec") or 0.0)
                        rem_ms_lbl = self.model.format_muse_cooldown_short(rem_ms) if hasattr(self.model, "format_muse_cooldown_short") else f"剩{rem_ms/3600:.1f}h"
                        ms_why = f" · {ms_info['reason']}" if ms_info.get("reason") else ""
                        q_tip_lines.append(f"❄️ Muse：视频额度冷却中（{rem_ms_lbl}{ms_why} · 右键可随时清除冷却）")
                    else:
                        last_ms = ms_info.get("last_used_at") or "未使用"
                        q_tip_lines.append(f"✨ Muse：当前可用（10~30s 故事/口播直存落盘 · 上次耗尽：{last_ms}）")
                    gm_info = qsum.get("gemini") or {}
                    if gm_info.get("state") == "not_logged_in":
                        q_tip_lines.append("🔒 Gemini：未登录（自动轮换将跳过）")
                    elif gm_info.get("state") == "cooldown":
                        rem_gm = float(gm_info.get("remaining_sec") or 0.0)
                        rem_gm_lbl = self.model.format_gemini_cooldown_short(rem_gm) if hasattr(self.model, "format_gemini_cooldown_short") else f"剩{rem_gm/3600:.1f}h"
                        gm_why = f" · {gm_info['reason']}" if gm_info.get("reason") else ""
                        q_tip_lines.append(f"❄️ Gemini：视频额度冷却中（{rem_gm_lbl}{gm_why} · 右键可随时清除冷却）")
                    else:
                        last_gm = gm_info.get("last_used_at") or "未使用"
                        q_tip_lines.append(f"💎 Gemini：当前可用（创作视频 8~10s 直存落盘 · 上次耗尽：{last_gm}）")
                    vs_info = qsum.get("vids") or {}
                    vs_tier_lbl = "Pro" if vs_info.get("is_pro") else "普通"
                    vs_lim = int(vs_info.get("limit") or (150 if vs_info.get("is_pro") else 25))
                    if vs_info.get("state") == "exhausted":
                        vs_rem = float(vs_info.get("remaining_sec") or 0.0)
                        vs_short = self.model.format_vids_cooldown_short(vs_rem) if hasattr(self.model, "format_vids_cooldown_short") else "本月已满"
                        q_tip_lines.append(
                            f"⛔ Vids [{vs_tier_lbl} {vs_lim}次/月]：本月次数已满（{vs_short} · 标记时间：{vs_info.get('marked_at') or '-'} · 月末自动解锁，右键可清除）"
                        )
                    else:
                        q_tip_lines.append(
                            f"🎥 Vids [{vs_tier_lbl} {vs_lim}次/月]：本月可用（开始任务即标记本月已满，月末自动解锁）"
                        )
                    q_tip_lines.append("（右键该行可解除 Gemini/Muse/Vids/GPT/Dola 冷却或重置额度记录）")

                    quota_item = QTableWidgetItem("")
                    quota_item.setData(Qt.ItemDataRole.UserRole, qsum)
                    quota_item.setToolTip("\n".join(q_tip_lines))
                    self.tbl_profiles.setItem(r, self.COL_QUOTA, quota_item)

                    online_c = online_map.get(pid)
                    if online_c:
                        online_cnt += 1
                        _plat_lbl_map = {
                            "runninghub": "RH",
                            "chatgpt": "GPT",
                            "gpt": "GPT",
                            "vids": "Vids",
                            "dola": "Dola",
                            "seedance": "Dola",
                            "muse": "Muse",
                            "gemini": "Gemini",
                            "gemini_music": "Gemini",
                            "pixverse": "PX",
                        }
                        plats = online_c.get("_platforms") or [
                            _plat_lbl_map.get(str(online_c.get("platform") or "").lower(), "Flow")
                        ]
                        plat = "+".join(plats)
                        nl_plats = online_c.get("_not_logged_plats") or (
                            [plat]
                            if (online_c.get("platform") in ("runninghub", "chatgpt", "gpt", "muse", "gemini", "gemini_music", "dola", "pixverse") and online_c.get("logged_in") is False)
                            else []
                        )
                        if nl_plats:
                            st_txt = f"🔒 未登录 ({'+'.join(nl_plats)})"
                            st_col = QColor("#DC2626")
                        else:
                            st_txt = f"🟢 在线 ({plat})"
                            st_col = QColor("#047857")
                    elif rh_info["state"] == "not_logged_in" and g_info["state"] == "not_logged_in":
                        st_txt = "⚪ 离线 · 🔒RH/GPT未登录"
                        st_col = QColor("#B91C1C")
                    elif rh_info["state"] == "not_logged_in":
                        st_txt = "⚪ 离线 · 🔒RH未登录"
                        st_col = QColor("#B91C1C")
                    elif g_info["state"] == "not_logged_in":
                        st_txt = "⚪ 离线 · 🔒GPT未登录"
                        st_col = QColor("#B91C1C")
                    else:
                        st_txt = "⚪ 离线"
                        st_col = QColor("#6B7280")
                    tooltip_parts = []
                    lease_owners = all_leases.get(pid) or []
                    if lease_owners:
                        leased_cnt += 1
                        owner_names = []
                        for o in lease_owners:
                            lbl = str(o.get("owner_label") or o.get("owner_id") or "").strip()
                            if lbl and lbl not in owner_names:
                                owner_names.append(lbl)
                        who_txt = "/".join(owner_names) if owner_names else "占用中"
                        st_txt += f" · 🔒{who_txt}"
                        st_col = QColor("#6D28D9")
                        tooltip_parts.append(
                            f"🔒 当前占用模块: {'、'.join(owner_names)}（其他分批任务将自动错开此分身，且关窗自动防误杀）"
                        )
                    st_item = QTableWidgetItem(st_txt)
                    st_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    st_item.setForeground(st_col)
                    if lease_owners:
                        st_item.setBackground(QColor("#F5F3FF"))
                    if tooltip_parts:
                        st_item.setToolTip("\n".join(tooltip_parts))
                    self.tbl_profiles.setItem(r, self.COL_STATUS, st_item)

                    act_item = QTableWidgetItem("")
                    act_item.setToolTip("点击按钮打开 Flow / Vids / Dola / PixVerse / Muse / Gemini / ChatGPT 页面，或精准关闭该分身（右键可打开 RunningHub 历史页）")
                    self.tbl_profiles.setItem(r, self.COL_ACTIONS, act_item)
        finally:
            self.tbl_profiles.blockSignals(False)

        self._apply_checked_selection_to_table()

        stats_txt = f"共{len(self.model.profiles)}·筛{len(rows)}·在线{online_cnt}"
        if leased_cnt > 0:
            stats_txt += f" · 🔒占用 {leased_cnt}"
        if unmatched_online > 0:
            stats_txt += f" (+{unmatched_online}未绑)"
        stats_txt += f" · F:{mem_flow_cnt}/V:{mem_vids_cnt}/RH:{mem_rh_cnt}/G:{mem_gpt_cnt}"
        self.lbl_stats.setText(stats_txt)
        if unmatched_online > 0:
            self.lbl_stats.setStyleSheet("font-size: 11px; font-weight: bold; color: #B45309;")
        else:
            self.lbl_stats.setStyleSheet("font-size: 11px; font-weight: bold; color: #5D4037;")
        self.lbl_stats.setToolTip(
            f"共 {len(self.model.profiles)} 个分身\n"
            f"当前筛选：{len(rows)} 个\n"
            f"已配对在线：{online_cnt} 个\n"
            f"当前任务占用（自动错开锁）：{leased_cnt} 个\n"
            f"未绑定在线：{unmatched_online} 个（点击「📌 记在线页」可绑定并记录 URL）\n"
            f"已记忆专属页面：Flow {mem_flow_cnt} 个 / Vids {mem_vids_cnt} 个 / RunningHub {mem_rh_cnt} 个 / ChatGPT {mem_gpt_cnt} 个"
        )

    def _on_table_selection_changed(self):
        sel_model = self.tbl_profiles.selectionModel()
        if not sel_model:
            return
        selected_rows = sel_model.selectedRows()
        new_ids: set[str] = set()
        for idx in selected_rows:
            r = idx.row()
            if 0 <= r < len(self._visible_profile_ids):
                new_ids.add(self._visible_profile_ids[r])
        self._checked_ids = new_ids
        self._sync_tag_hint()

    def _on_quick_tag_clicked(self, group_name: str):
        ids = self._selected_or_checked_ids()
        if not ids:
            QMessageBox.information(self, "提示", "请先选中一个或多个浏览器分身（支持拖拽框选、Ctrl / Shift 多选）。")
            return
        added, changed = self.model.toggle_group_on_profiles(ids, group_name)
        self._checked_ids = set(ids)
        self.refresh_group_filter()
        self.refresh_table()
        self.groups_changed.emit()
        action_txt = "已打标" if added else "已移除"
        self.lbl_tag_hint.setText(f"{action_txt}「{group_name}」({changed}/{len(ids)})")

    def _on_open_add_group_menu(self):
        menu = QMenu(self)
        ids = self._selected_or_checked_ids()
        for g in self.model.groups:
            col = self.model.get_group_color(g)
            act = menu.addAction(_make_color_dot_icon(col, 12), f"切换标签：{g}" if ids else g)
            act.setEnabled(bool(ids))
            act.triggered.connect(lambda _c=False, grp=g: self._on_quick_tag_clicked(grp))
        menu.addSeparator()
        act_new = menu.addAction("➕ 新建标签组...")
        act_new.triggered.connect(self._on_create_and_apply_group)
        del_menu = menu.addMenu("🗑️ 删除标签")
        deletable = [g for g in self.model.groups if g != "默认分组"]
        if deletable:
            for g in deletable:
                col = self.model.get_group_color(g)
                cnt = sum(1 for p in self.model.profiles if self.model.profile_in_group(p, g))
                act_del = del_menu.addAction(_make_color_dot_icon(col, 12), f"{g}（{cnt} 个分身）")
                act_del.triggered.connect(lambda _c=False, grp=g: self._on_delete_group_requested(grp))
        else:
            act_empty = del_menu.addAction("（暂无可删除的自定义标签）")
            act_empty.setEnabled(False)
        act_mgr = menu.addAction("🎨 管理分组与颜色...")
        act_mgr.triggered.connect(self.on_manage_groups)
        pos = self.btn_add_group_menu.mapToGlobal(self.btn_add_group_menu.rect().bottomLeft())
        menu.exec(pos)

    def _on_tag_chip_context_menu(self, group_name: str, global_pos):
        g = str(group_name or "").strip()
        if not g or g not in self.model.groups:
            return
        menu = QMenu(self)
        ids = self._selected_or_checked_ids()
        act_toggle = menu.addAction(f"切换标签：{g}" if ids else f"选中行后可切换：{g}")
        act_toggle.setEnabled(bool(ids))
        act_toggle.triggered.connect(lambda _c=False, grp=g: self._on_quick_tag_clicked(grp))
        act_color = menu.addAction("🎨 修改颜色...")
        act_color.triggered.connect(lambda _c=False, grp=g: self._on_change_group_color(grp))
        if g != "默认分组":
            act_rename = menu.addAction("✏️ 重命名...")
            act_rename.triggered.connect(lambda _c=False, grp=g: self._on_rename_group_requested(grp))
            menu.addSeparator()
            act_del = menu.addAction(f"🗑️ 删除标签「{g}」")
            act_del.triggered.connect(lambda _c=False, grp=g: self._on_delete_group_requested(grp))
        menu.exec(global_pos)

    def _on_change_group_color(self, group_name: str):
        g = str(group_name or "").strip()
        if not g or g not in self.model.groups:
            return
        cur = QColor(self.model.get_group_color(g))
        picked = QColorDialog.getColor(cur, self, f"选择标签「{g}」的颜色")
        if not picked.isValid():
            return
        self.model.set_group_color(g, picked.name())
        self.refresh_group_filter()
        self.refresh_table()
        self.groups_changed.emit()

    def _on_rename_group_requested(self, group_name: str):
        old_g = str(group_name or "").strip()
        if not old_g or old_g == "默认分组" or old_g not in self.model.groups:
            return
        new_name, ok = QInputDialog.getText(self, "重命名标签分组", f"请输入「{old_g}」的新名称：", text=old_g)
        if not ok:
            return
        new_g = new_name.strip()
        if not new_g or new_g == old_g:
            return
        if not self.model.rename_group(old_g, new_g):
            QMessageBox.warning(self, "无法重命名", f"标签名称「{new_g}」已存在或无效。")
            return
        self.refresh_group_filter()
        self.refresh_table()
        self.groups_changed.emit()
        if hasattr(self, "lbl_tag_hint"):
            self.lbl_tag_hint.setText(f"已重命名标签「{old_g}」→「{new_g}」")

    def _on_delete_group_requested(self, group_name: str) -> bool:
        g = str(group_name or "").strip()
        if not g or g == "默认分组" or g not in self.model.groups:
            return False
        cnt = sum(1 for p in self.model.profiles if self.model.profile_in_group(p, g))
        extra = (
            f"目前有 {cnt} 个浏览器分身带有此标签。\n"
            "删除后只会移除该标签（若某分身没有其他标签，将自动归入「默认分组」），\n"
            "不会删除任何浏览器分身或账号数据。"
            if cnt
            else "目前没有浏览器分身使用此标签，删除后仅移除该标签按钮。"
        )
        ans = QMessageBox.question(
            self,
            "确认删除标签",
            f"确定要删除标签「{g}」吗？\n\n{extra}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return False
        if not self.model.remove_group(g):
            return False
        self.refresh_group_filter()
        self.refresh_table()
        self.groups_changed.emit()
        if hasattr(self, "lbl_tag_hint"):
            self.lbl_tag_hint.setText(f"已删除标签「{g}」")
        return True

    def _on_create_and_apply_group(self):
        name, ok = QInputDialog.getText(self, "新建标签分组", "请输入新标签名称（例如：ChatGPT主力）：")
        if not ok or not name.strip():
            return
        g = name.strip()
        self.model.add_group(g)
        ids = self._selected_or_checked_ids()
        if ids:
            self.model.add_group_to_profiles(ids, g)
            self._checked_ids = set(ids)
        self.refresh_group_filter()
        self.refresh_table()
        self.groups_changed.emit()

    def _on_tag_cell_clicked(self, row: int):
        if not (0 <= row < len(self._visible_profile_ids)):
            return
        pid = self._visible_profile_ids[row]
        prof = self.model.get_profile(pid)
        if not prof:
            return
        cur_groups = set(self.model.get_profile_groups(prof))
        menu = QMenu(self)
        for g in self.model.groups:
            act = menu.addAction(_make_color_dot_icon(self.model.get_group_color(g), 12), g)
            act.setCheckable(True)
            act.setChecked(g in cur_groups)
            act.triggered.connect(lambda _chk=False, p_id=pid, grp=g: self._toggle_single_profile_tag(p_id, grp))
        menu.addSeparator()
        act_new = menu.addAction("➕ 新建标签并打上...")
        act_new.triggered.connect(lambda _chk=False, p_id=pid: self._create_tag_for_profile(p_id))
        rect = self.tbl_profiles.visualRect(self.tbl_profiles.model().index(row, self.COL_TAGS))
        menu.exec(self.tbl_profiles.viewport().mapToGlobal(rect.bottomLeft()))

    def _toggle_single_profile_tag(self, pid: str, group_name: str):
        self.model.toggle_group_on_profiles([pid], group_name)
        self.refresh_group_filter()
        self.refresh_table()
        self.groups_changed.emit()

    def _create_tag_for_profile(self, pid: str):
        name, ok = QInputDialog.getText(self, "新建标签", "输入新标签名称：")
        if ok and name.strip():
            g = name.strip()
            self.model.add_group(g)
            self.model.add_group_to_profiles([pid], g)
            self.refresh_group_filter()
            self.refresh_table()
            self.groups_changed.emit()

    def _edit_profile_platform_url(self, pid: str, plat_idx: int):
        prof = self.model.get_profile(pid)
        if not prof:
            return
        if plat_idx == 0:
            val, ok = QInputDialog.getText(
                self, "编辑 Flow 记忆页面",
                "为该分身设置专属 Flow 项目页 URL（含独立 Project ID）：",
                text=prof.get("flow_url") or DEFAULT_FLOW_URL,
            )
            if ok:
                self.model.update_profile_fields(pid, flow_url=val.strip() or DEFAULT_FLOW_URL)
                self.refresh_table()
        elif plat_idx == 1:
            val, ok = QInputDialog.getText(
                self, "编辑 Vids 记忆页面",
                "为该分身设置专属 Google Vids 文档页 URL（留空恢复首页 https://docs.google.com/videos/）：",
                text=prof.get("vids_url") or DEFAULT_VIDS_URL,
            )
            if ok:
                self.model.update_profile_fields(pid, vids_url=val.strip() or DEFAULT_VIDS_URL)
                self.refresh_table()
        elif plat_idx == 2:
            val, ok = QInputDialog.getText(
                self, "编辑 RunningHub 记忆页面",
                "为该分身设置专属 RunningHub 项目页 URL：",
                text=prof.get("runninghub_url") or DEFAULT_RUNNINGHUB_URL,
            )
            if ok:
                self.model.update_profile_fields(pid, runninghub_url=val.strip() or DEFAULT_RUNNINGHUB_URL)
                self.refresh_table()
        elif plat_idx == 3:
            val, ok = QInputDialog.getText(
                self, "编辑 GPT 记忆页面",
                "为该分身设置专属 ChatGPT 页面 URL（通常为 https://chatgpt.com/）：",
                text=prof.get("gpt_url") or DEFAULT_GPT_URL,
            )
            if ok:
                self.model.update_profile_fields(pid, gpt_url=val.strip() or DEFAULT_GPT_URL)
                self.refresh_table()

    def _on_mem_dot_clicked(self, row: int, dot_idx: int):
        if not (0 <= row < len(self._visible_profile_ids)):
            return
        self._edit_profile_platform_url(self._visible_profile_ids[row], dot_idx)

    def _on_cell_double_clicked(self, row: int, col: int):
        if not (0 <= row < len(self._visible_profile_ids)):
            return
        pid = self._visible_profile_ids[row]
        prof = self.model.get_profile(pid)
        if not prof:
            return
        if col == self.COL_NAME:
            val, ok = QInputDialog.getText(self, "修改分身备注", "输入备注名称（如 Brave-001）：", text=prof.get("remark") or "")
            if ok:
                self.model.update_profile_fields(pid, remark=val.strip())
                self.refresh_table()
        elif col == self.COL_EMAIL:
            val, ok = QInputDialog.getText(self, "修改账号邮箱", "输入账号邮箱（用于更准确识别在线浏览器）：", text=prof.get("email") or "")
            if ok:
                self.model.update_profile_fields(pid, email=val.strip())
                self.refresh_table()
        elif col == self.COL_TAGS:
            self._on_tag_cell_clicked(row)

    def _on_table_context_menu(self, pos):
        item = self.tbl_profiles.itemAt(pos)
        if item is not None:
            row = item.row()
            if 0 <= row < len(self._visible_profile_ids):
                pid = self._visible_profile_ids[row]
                ids = self._selected_or_checked_ids()
                if pid not in ids:
                    self.tbl_profiles.selectRow(row)
                    ids = [pid]
            else:
                ids = self._selected_or_checked_ids()
        else:
            ids = self._selected_or_checked_ids()
        if not ids:
            return

        menu = QMenu(self)
        act_flow = menu.addAction("🚀 打开 Flow 记忆页")
        act_vids = menu.addAction("🎥 打开 Vids 记忆页")
        act_batch_vids_dlg = menu.addAction("🎥 批量打开 Vids 页面...")
        act_pixverse = menu.addAction("🎞️ 打开 PixVerse (app.pixverse.ai)")
        act_dola = menu.addAction("🌟 打开 Dola (dola.com)")
        act_muse = menu.addAction("✨ 打开 Muse 新旁聊 (muse.ai/thread/new)")
        act_set_muse_name = menu.addAction("🪪 设置 Muse 唯一名称...") if len(ids) == 1 else None
        act_gemini = menu.addAction("💎 打开 Gemini 页面 (gemini.google.com/app)")
        act_gpt = menu.addAction("🎨 打开 GPT 记忆页")
        act_rh = menu.addAction("🎬 打开 RunningHub 记忆页（历史备用）")
        act_custom = menu.addAction("🌐 打开自定义网页...")
        menu.addSeparator()

        tag_menu = menu.addMenu(f"🏷️ 添加/移除标签 ({len(ids)} 个所选)")
        for g in self.model.groups:
            col = self.model.get_group_color(g)
            t_act = tag_menu.addAction(_make_color_dot_icon(col, 12), g)
            t_act.setCheckable(True)
            t_act.setChecked(all(self.model.profile_in_group(self.model.get_profile(i) or {}, g) for i in ids))
            t_act.triggered.connect(lambda _c=False, grp=g: self._on_quick_tag_clicked(grp))
        tag_menu.addSeparator()
        t_new = tag_menu.addAction("➕ 新建并添加标签...")
        t_new.triggered.connect(self._on_create_and_apply_group)

        menu.addSeparator()
        act_clear_gpt_cd = menu.addAction(f"🔓 解除 GPT 18h 冷却 ({len(ids)} 个 · 同步生效于 GPT 生图)")
        act_clear_muse_cd_top = menu.addAction(f"🔓 清除 Muse 冷却标记 ({len(ids)} 个 · 立即恢复可用)")
        act_clear_gemini_cd_top = menu.addAction(f"🔓 清除 Gemini 冷却标记 ({len(ids)} 个 · 立即恢复可用)")
        act_clear_vids_cd_top = menu.addAction(f"🔓 清除 Vids 本月已满标记 ({len(ids)} 个 · 恢复本月可用)")
        act_unbind = menu.addAction(f"🔓 解除选中分身的实例绑定 ({len(ids)} 个 · 修复串行错配)")
        act_reset_urls = menu.addAction(f"🧹 重置选中分身的记忆页为默认 ({len(ids)} 个)")
        reset_quota_menu = menu.addMenu(f"🧹 重置额度 / 冷却记录 ({len(ids)} 个)")
        act_reset_daily_all = reset_quota_menu.addAction("全部重置（Flow + Vids + Muse + Gemini + PixVerse + Dola + H3 + GPT）")
        act_reset_daily_flow = reset_quota_menu.addAction("🌊 仅重置 Flow 今日积分")
        act_clear_vids_cd = reset_quota_menu.addAction("🎥 清除 Vids 本月已满（恢复可用）")
        act_mark_vids_full = reset_quota_menu.addAction("⛔ 手动标记 Vids 本月已满（月末解锁）")
        act_set_vids_pro = reset_quota_menu.addAction("⭐ 设为 Vids Pro (150次/月)")
        act_set_vids_normal = reset_quota_menu.addAction("🎥 设为 Vids 普通 (25次/月)")
        act_clear_muse_cd = reset_quota_menu.addAction("✨ 清除 Muse 冷却（设为可用）")
        act_mark_muse_cd = reset_quota_menu.addAction("❄️ 手动标记 Muse 冷却（默认 24h）")
        act_clear_gemini_cd = reset_quota_menu.addAction("💎 清除 Gemini 冷却（设为可用）")
        act_mark_gemini_cd = reset_quota_menu.addAction("❄️ 手动标记 Gemini 冷却（默认 24h）")
        act_reset_daily_px = reset_quota_menu.addAction("🎞️ 仅重置 PixVerse 今日额度状态")
        act_clear_dola_cd = reset_quota_menu.addAction("🌟 清除 Dola 7天冷却（设为可用）")
        act_mark_dola_used = reset_quota_menu.addAction("⏳ 手动标记 Dola 已用（记 7 天冷却）")
        act_reset_daily_gpt = reset_quota_menu.addAction("🎨 重置 GPT 今日次数与 18h 冷却")
        act_reset_gpt_cd_only = reset_quota_menu.addAction("🔓 仅解除 GPT 18h 冷却（保留今日次数）")
        act_reset_daily_rh = reset_quota_menu.addAction("⚡ 仅重置 RunningHub H3 状态（历史兼容）")
        chosen = menu.exec(self.tbl_profiles.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if act_set_muse_name is not None and chosen == act_set_muse_name:
            target_pid = ids[0]
            prof_cur = self.model.get_profile(target_pid)
            if prof_cur:
                cur_mn = str(prof_cur.get("muse_name") or "").strip()
                val, ok = QInputDialog.getText(
                    self,
                    "设置 Muse 唯一名称",
                    "请输入该浏览器分身的全局唯一 Muse 名称（留空可清除）：\n"
                    "用于极速快派表格填表署名、额度冷却双向同步及一键打开对应浏览器。",
                    text=cur_mn,
                )
                if ok:
                    ok_set, msg_or_name = self.model.set_profile_muse_name(target_pid, val)
                    if not ok_set:
                        QMessageBox.warning(self, "Muse 名称冲突", msg_or_name)
                    else:
                        self.refresh_table()
            return
        if chosen in (act_clear_gpt_cd, act_reset_gpt_cd_only):
            if callable(getattr(self.model, "clear_gpt_cooldown_only", None)):
                self.model.clear_gpt_cooldown_only(ids)
            self._clear_gpt_model_records_for_profiles(ids, clear_cooldown=True, clear_usage=False)
            self.refresh_table()
            return
        if chosen in (act_clear_muse_cd_top, act_clear_muse_cd):
            if callable(getattr(self.model, "clear_muse_cooldown", None)):
                self.model.clear_muse_cooldown(ids)
            # 若在线插件当前有 Muse 窗口，顺便通知插件清掉本地冷却缓存
            if self.plugin_server:
                try:
                    online_m = self.plugin_server.get_online_clients(platform="muse") or []
                    id_set = set(ids)
                    for oc in online_m:
                        mp = self.model.match_client_to_profile(oc)
                        if mp and mp.get("id") in id_set and oc.get("client_id"):
                            self.plugin_server.send_rpc_action(oc["client_id"], "clear_cooldown", {})
                except Exception:
                    pass
            self.refresh_table()
            return
        if chosen in (act_clear_gemini_cd_top, act_clear_gemini_cd):
            if callable(getattr(self.model, "clear_gemini_cooldown", None)):
                self.model.clear_gemini_cooldown(ids)
            if self.plugin_server:
                try:
                    online_g = self.plugin_server.get_online_clients(platform="gemini") or []
                    id_set = set(ids)
                    for oc in online_g:
                        mp = self.model.match_client_to_profile(oc)
                        if mp and mp.get("id") in id_set and oc.get("client_id"):
                            self.plugin_server.send_rpc_action(oc["client_id"], "clear_cooldown", {})
                except Exception:
                    pass
            self.refresh_table()
            return
        if chosen == act_mark_gemini_cd:
            if callable(getattr(self.model, "mark_gemini_cooldown", None)):
                cm_ctx = self.model.batch_save(rebuild_indexes=False) if hasattr(self.model, "batch_save") else None
                if cm_ctx is not None:
                    with cm_ctx:
                        for p_id in ids:
                            self.model.mark_gemini_cooldown(p_id, reason="手动标记冷却")
                else:
                    for p_id in ids:
                        self.model.mark_gemini_cooldown(p_id, reason="手动标记冷却")
            self.refresh_table()
            return
        if chosen in (act_clear_vids_cd_top, act_clear_vids_cd):
            if callable(getattr(self.model, "clear_vids_monthly_exhausted", None)):
                self.model.clear_vids_monthly_exhausted(ids)
            self.refresh_table()
            return
        if chosen == act_mark_vids_full:
            if callable(getattr(self.model, "mark_vids_monthly_exhausted", None)):
                cm_ctx = self.model.batch_save(rebuild_indexes=False) if hasattr(self.model, "batch_save") else None
                if cm_ctx is not None:
                    with cm_ctx:
                        for p_id in ids:
                            self.model.mark_vids_monthly_exhausted(p_id, reason="手动标记本月已满")
                else:
                    for p_id in ids:
                        self.model.mark_vids_monthly_exhausted(p_id, reason="手动标记本月已满")
            self.refresh_table()
            return
        if chosen == act_set_vids_pro:
            if callable(getattr(self.model, "set_vids_tier", None)):
                self.model.set_vids_tier(ids, "pro")
            self.refresh_table()
            return
        if chosen == act_set_vids_normal:
            if callable(getattr(self.model, "set_vids_tier", None)):
                self.model.set_vids_tier(ids, "normal")
            self.refresh_table()
            return
        if chosen == act_mark_muse_cd:
            if callable(getattr(self.model, "mark_muse_cooldown", None)):
                cm_ctx = self.model.batch_save(rebuild_indexes=False) if hasattr(self.model, "batch_save") else None
                if cm_ctx is not None:
                    with cm_ctx:
                        for p_id in ids:
                            self.model.mark_muse_cooldown(p_id, reason="手动标记冷却")
                else:
                    for p_id in ids:
                        self.model.mark_muse_cooldown(p_id, reason="手动标记冷却")
            self.refresh_table()
            return
        if chosen == act_clear_dola_cd:
            if callable(getattr(self.model, "clear_dola_cooldown", None)):
                self.model.clear_dola_cooldown(ids)
            self.refresh_table()
            return
        if chosen == act_mark_dola_used:
            if callable(getattr(self.model, "record_dola_used", None)):
                cm_ctx = self.model.batch_save(rebuild_indexes=False) if hasattr(self.model, "batch_save") else None
                if cm_ctx is not None:
                    with cm_ctx:
                        for p_id in ids:
                            self.model.record_dola_used(p_id)
                else:
                    for p_id in ids:
                        self.model.record_dola_used(p_id)
            self.refresh_table()
            return
        if chosen in (act_reset_daily_all, act_reset_daily_flow, act_reset_daily_px, act_reset_daily_rh, act_reset_daily_gpt):
            plat_key = (
                "all" if chosen == act_reset_daily_all else
                "flow" if chosen == act_reset_daily_flow else
                "pixverse" if chosen == act_reset_daily_px else
                "rh" if chosen == act_reset_daily_rh else "gpt"
            )
            if callable(getattr(self.model, "clear_today_daily_records", None)):
                self.model.clear_today_daily_records(ids, platform=plat_key)
            if plat_key in ("all", "gpt"):
                self._clear_gpt_model_records_for_profiles(ids, clear_cooldown=True, clear_usage=True)
            self.refresh_table()
            return
        if chosen == act_flow:
            for p_id in ids:
                self._launch_single(p_id, "flow")
        elif chosen == act_vids:
            for p_id in ids:
                self._launch_single(p_id, "vids")
        elif chosen == act_batch_vids_dlg:
            self.open_batch_vids_dialog(target_ids=ids)
        elif chosen == act_pixverse:
            for p_id in ids:
                self._launch_single(p_id, "pixverse")
        elif chosen == act_dola:
            for p_id in ids:
                self._launch_single(p_id, "dola")
        elif chosen == act_muse:
            for p_id in ids:
                self._launch_single(p_id, "muse")
        elif chosen == act_gemini:
            for p_id in ids:
                self._launch_single(p_id, "gemini")
        elif chosen == act_rh:
            for p_id in ids:
                self._launch_single(p_id, "runninghub")
        elif chosen == act_gpt:
            for p_id in ids:
                self._launch_single(p_id, "chatgpt")
        elif chosen == act_custom:
            self.on_batch_launch_custom(target_ids=ids)
        elif chosen == act_unbind:
            cleared = self.model.clear_instance_bindings(ids)
            self.refresh_table()
            QMessageBox.information(
                self,
                "已解除实例绑定",
                f"已清除 {cleared} 个分身的旧实例 ID 绑定（保留备注、标签与已记住网页；下次开启将按分身重新精确配对）。",
            )
        elif chosen == act_reset_urls:
            ans = QMessageBox.question(
                self,
                "确认重置记忆页面",
                f"确定将选中的 {len(ids)} 个分身的 Flow、Vids、RunningHub 和 ChatGPT 记忆页面都恢复为默认入口链接吗？",
            )
            if ans == QMessageBox.StandardButton.Yes:
                cnt = self.model.reset_profile_urls(ids)
                self.refresh_table()
                QMessageBox.information(self, "已重置记忆页面", f"已将 {cnt} 个分身的记忆页面恢复为默认入口。")

    # ──────────────────────────────── 工具栏按钮事件
    def on_scan_standard_browsers(self):
        inst_cnt, added, updated = self.model.scan_standard_browsers()
        self.refresh_group_filter()
        self.refresh_table()
        self.groups_changed.emit()
        if inst_cnt == 0:
            QMessageBox.information(
                self, "未扫描到标准浏览器",
                "未在系统默认安装位置发现 Chrome / Brave / Edge，请点击「➕ 添加浏览器」或「🔗 导入快捷方式」手动添加。",
            )
        else:
            QMessageBox.information(
                self, "扫描完成",
                f"已识别 {inst_cnt} 个本机浏览器环境：\n• 新增分身：{added} 个\n• 更新分身信息：{updated} 个",
            )

    def on_add_browser_dialog(self):
        dlg = _AddBrowserDialog(self.model.groups, self.model.defaults, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.values()
        inst = self.model.register_installation(vals["name"], vals["exe_path"], vals["user_data_dir"])
        if vals["scan_all"] and vals["user_data_dir"]:
            added, updated = self.model.scan_user_data_profiles(inst, group=vals["group"])
            if added == 0 and updated == 0:
                self.model.add_profile({
                    "installation_id": inst["id"],
                    "browser_kind": inst["browser_kind"],
                    "exe_path": vals["exe_path"],
                    "user_data_dir": vals["user_data_dir"],
                    "profile_dir": vals["profile_dir"],
                    "display_name": vals["name"] or vals["profile_dir"],
                    "remark": vals["name"],
                    "group": vals["group"],
                    "groups": vals.get("groups") or [vals["group"]],
                    "flow_url": vals["flow_url"],
                    "vids_url": vals["vids_url"],
                    "runninghub_url": vals["runninghub_url"],
                    "gpt_url": vals["gpt_url"],
                })
                added = 1
            self.refresh_group_filter()
            self.refresh_table()
            self.groups_changed.emit()
            QMessageBox.information(self, "添加完成", f"已从目录添加/扫描分身：新增 {added} 个，更新 {updated} 个。")
        else:
            self.model.add_profile({
                "installation_id": inst["id"],
                "browser_kind": inst["browser_kind"],
                "exe_path": vals["exe_path"],
                "user_data_dir": vals["user_data_dir"],
                "profile_dir": vals["profile_dir"],
                "display_name": vals["name"] or vals["profile_dir"],
                "remark": vals["name"],
                "group": vals["group"],
                "groups": vals.get("groups") or [vals["group"]],
                "flow_url": vals["flow_url"],
                "vids_url": vals["vids_url"],
                "runninghub_url": vals["runninghub_url"],
                "gpt_url": vals["gpt_url"],
            })
            self.refresh_group_filter()
            self.refresh_table()
            self.groups_changed.emit()

    def on_import_shortcuts(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "选择浏览器分身快捷方式 (.lnk)",
            str(Path.home() / "Desktop"),
            "Windows Shortcut (*.lnk)",
        )
        if not paths:
            return
        grp_filter = self.combo_group_filter.currentData()
        target_group = grp_filter if grp_filter and grp_filter != "__ALL__" else "默认分组"
        imported, skipped = self.model.import_shortcut_files(paths, group=target_group)
        self.refresh_group_filter()
        self.refresh_table()
        self.groups_changed.emit()
        msg = f"成功导入 {imported} 个浏览器分身快捷方式到「{target_group}」。"
        if skipped:
            msg += f"\n另有 {len(skipped)} 个文件未解析出有效浏览器路径或已存在。"
        QMessageBox.information(self, "导入结果", msg)

    def remember_all_online_urls(self) -> int:
        if not self.plugin_server:
            return 0
        getter = getattr(self.plugin_server, "get_online_clients", None) or getattr(self.plugin_server, "get_all_clients", None)
        clients = list((getter() if getter else []) or [])
        saved_count = 0
        for c in clients:
            if c.get("secondary_tab"):
                continue
            prof, changed = self.model.remember_client_url(c, force=True)
            if prof and changed:
                saved_count += 1
        self.refresh_table()
        return saved_count

    def on_remember_online_clicked(self):
        if not self.plugin_server:
            QMessageBox.warning(self, "提示", "尚未初始化浏览器连接服务。")
            return
        self._ensure_plugin_server_started()
        dlg = RememberOnlinePagesDialog(
            model=self.model,
            plugin_server=self.plugin_server,
            recent_launches=self._recent_launches,
            checked_profile_ids=list(self._checked_ids),
            selected_profile_ids=self._selected_or_checked_ids(),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh_table()

    def on_remember_muse_identity_clicked(self):
        if not self.plugin_server:
            QMessageBox.warning(self, "提示", "尚未初始化浏览器连接服务。")
            return
        self._ensure_plugin_server_started()
        dlg = RememberMuseIdentityDialog(
            model=self.model,
            plugin_server=self.plugin_server,
            recent_launches=self._recent_launches,
            checked_profile_ids=list(self._checked_ids),
            selected_profile_ids=self._selected_or_checked_ids(),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh_table()

    def launch_muse_by_name(self, muse_name: str, *, target_url: str = "") -> tuple[bool, str]:
        """按全局唯一的 Muse 名称精准启动对应浏览器分身（优先打开指定对话链接）。"""
        clean_name = str(muse_name or "").strip()
        if not clean_name:
            return False, "任务尚未记录对应的 Muse 名称。"
        prof = self.model.get_profile_by_muse_name(clean_name) if hasattr(self.model, "get_profile_by_muse_name") else None
        if not prof:
            return (
                False,
                f"未在浏览器管理中找到 Muse 名称「{clean_name}」对应的分身，请先点击「🪪 记Muse身份」绑定。",
            )
        self._ensure_plugin_server_started()
        clean_url = str(target_url or "").strip()
        if clean_url.startswith(("https://muse.ai/", "http://muse.ai/")):
            url = clean_url
        else:
            url = self.model.get_effective_url(prof, "muse")
        ok, msg = launch_browser_profile(prof, url, attach_profile_tag=True)
        if ok:
            pid = str(prof.get("id") or "")
            if pid:
                self._recent_launches.append((pid, time.time()))
                if len(self._recent_launches) > 30:
                    self._recent_launches = self._recent_launches[-30:]
                self.model.update_profile_fields(pid, last_used_at=time.strftime("%Y-%m-%d %H:%M:%S"))
        return ok, msg

    def on_open_page_settings(self):
        dlg = BrowserPageSettingsDialog(
            self.model,
            selected_ids=self._selected_or_checked_ids(),
            filtered_ids=list(self._visible_profile_ids),
            parent=self,
        )
        dlg.exec()
        if dlg.applied_any:
            self.refresh_table()

    def on_manage_groups(self):
        dlg = _GroupManageDialog(self.model, parent=self)
        dlg.exec()
        if dlg.changed:
            self.refresh_group_filter()
            self.refresh_table()
            self.groups_changed.emit()

    # ──────────────────────────────── 勾选与批量操作
    def _selected_or_checked_ids(self) -> list[str]:
        sel_model = self.tbl_profiles.selectionModel()
        if sel_model:
            sel_rows = sorted({idx.row() for idx in sel_model.selectedRows()})
            if sel_rows:
                return [self._visible_profile_ids[r] for r in sel_rows if 0 <= r < len(self._visible_profile_ids)]
        if self._checked_ids:
            return [pid for pid in self._visible_profile_ids if pid in self._checked_ids] or list(self._checked_ids)
        return []

    def on_toggle_select_all(self):
        visible = set(self._visible_profile_ids)
        if visible and visible.issubset(self._checked_ids):
            self._checked_ids -= visible
        else:
            self._checked_ids |= visible
        self._apply_checked_selection_to_table()

    def on_batch_assign_group(self):
        ids = self._selected_or_checked_ids()
        if not ids:
            QMessageBox.information(self, "提示", "请先勾选或选中至少一个浏览器分身。")
            return
        grp, ok = QInputDialog.getItem(self, "批量修改分组", f"为 {len(ids)} 个分身设置分组：", self.model.groups, 0, True)
        if ok and grp.strip():
            for pid in ids:
                self.model.update_profile_fields(pid, group=grp.strip())
            self.refresh_group_filter()
            self.refresh_table()
            self.groups_changed.emit()

    def on_batch_set_url(self, platform: str):
        ids = self._selected_or_checked_ids()
        if not ids:
            QMessageBox.information(self, "提示", "请先勾选或选中至少一个浏览器分身。")
            return
        plat = str(platform or "flow").strip().lower()
        if plat == "runninghub":
            title = "批量设置 RunningHub 记忆页面"
            default_u = DEFAULT_RUNNINGHUB_URL
            field = "runninghub_url"
        elif plat == "vids":
            title = "批量设置 Vids 记忆页面"
            default_u = DEFAULT_VIDS_URL
            field = "vids_url"
        elif plat == "muse":
            title = "批量设置 Muse 页面"
            default_u = DEFAULT_MUSE_URL
            field = "muse_url"
        elif plat in ("gemini", "gemini_music"):
            title = "批量设置 Gemini 页面"
            default_u = DEFAULT_GEMINI_URL
            field = "gemini_url"
        elif plat in ("chatgpt", "gpt"):
            title = "批量设置 GPT 记忆页面"
            default_u = DEFAULT_GPT_URL
            field = "gpt_url"
        elif plat in ("colab", "colab_h3"):
            title = "批量设置 Colab Notebook 页面"
            default_u = DEFAULT_COLAB_URL
            field = "colab_url"
        else:
            title = "批量设置 Flow 记忆页面"
            default_u = DEFAULT_FLOW_URL
            field = "flow_url"
        url, ok = QInputDialog.getText(self, title, f"为选中的 {len(ids)} 个分身统一设置 URL：", text=default_u)
        if not ok:
            return
        clean = url.strip() or default_u
        for pid in ids:
            self.model.update_profile_fields(pid, **{field: clean})
        self.refresh_table()

    def on_apply_flow_zh_cn(self):
        updated, skipped_existing, skipped_default = self.model.apply_zh_cn_to_all_flow_urls()
        self.refresh_table()
        QMessageBox.information(
            self,
            "Flow 记忆页面简体中文检查",
            f"Flow 记忆页面简体中文检查完成：\n"
            f"• 新增 ?hl=zh-CN：{updated} 个\n"
            f"• 已有跳过：{skipped_existing} 个\n"
            f"• 原始默认链接跳过：{skipped_default} 个",
        )

    def _launch_single(self, profile_id: str, platform: str):
        prof = self.model.get_profile(profile_id)
        if not prof:
            return
        self._ensure_plugin_server_started()
        target_url = self.model.get_effective_url(prof, platform)
        attach_tag = True
        ok, msg = launch_browser_profile(prof, target_url, attach_profile_tag=attach_tag)
        if not ok:
            QMessageBox.warning(self, "启动失败", msg)
        else:
            self._recent_launches.append((profile_id, time.time()))
            if len(self._recent_launches) > 30:
                self._recent_launches = self._recent_launches[-30:]
            self.model.update_profile_fields(profile_id, last_used_at=time.strftime("%Y-%m-%d %H:%M:%S"))

    def _close_single(self, profile_id: str):
        prof = self.model.get_profile(profile_id)
        if not prof:
            return
        online_map, _ = self._online_client_map()
        online_c = online_map.get(profile_id)
        cid = online_c.get("client_id", "") if online_c else ""
        ok, msg = close_browser_profile(prof, self.plugin_server, cid)
        if not ok:
            QMessageBox.information(self, "提示", msg)

    def _launch_single_custom(self, profile_id: str, custom_url: str):
        prof = self.model.get_profile(profile_id)
        if not prof:
            return
        self._ensure_plugin_server_started()
        try:
            ok, msg = launch_browser_profile(prof, custom_url, attach_profile_tag=False)
        except ValueError as exc:
            ok, msg = False, str(exc)
        if not ok:
            QMessageBox.warning(self, "启动失败", msg)
        else:
            self._recent_launches.append((profile_id, time.time()))
            if len(self._recent_launches) > 30:
                self._recent_launches = self._recent_launches[-30:]
            self.model.update_profile_fields(profile_id, last_used_at=time.strftime("%Y-%m-%d %H:%M:%S"))

    def on_batch_launch_custom(self, target_ids: list[str] | None = None):
        ids = list(target_ids) if isinstance(target_ids, (list, tuple)) and target_ids else self._selected_or_checked_ids()
        if not ids:
            QMessageBox.information(self, "提示", "请先勾选或选中要打开的分身。")
            return
        dlg = CustomUrlBatchLaunchDialog(self.model, len(ids), parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        custom_url = str(dlg.selected_url or "").strip()
        if not custom_url:
            return
        self._ensure_plugin_server_started()
        if len(ids) > 15:
            r = QMessageBox.question(
                self,
                "确认批量打开",
                f"准备依次启动 {len(ids)} 个浏览器分身并打开：\n{custom_url}\n\n确定现在全部打开吗？",
            )
            if r != QMessageBox.StandardButton.Yes:
                return
        stagger = float(self.model.defaults.get("launch_stagger_sec", 1.8) or 1.2)
        delay_ms = 0
        step_ms = max(300, int(round(stagger * 1000)))
        for pid in ids:
            QTimer.singleShot(delay_ms, lambda p_id=pid, u=custom_url: self._launch_single_custom(p_id, u))
            delay_ms += step_ms

    def open_batch_vids_dialog(self, target_ids: list[str] | None = None, parent=None):
        """打开「批量打开 Google Vids 页面」配置对话框，支持按分组、记忆页或链接列表批量启动。"""
        online_map, _ = self._online_client_map()
        init_checked = list(target_ids) if isinstance(target_ids, (list, tuple)) and target_ids else self._selected_or_checked_ids()
        dlg = BatchOpenVidsDialog(
            model=self.model,
            online_profile_ids=set(online_map.keys()),
            initial_checked_ids=init_checked,
            parent=parent or self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.launch_plan:
            return
        plan = dlg.launch_plan
        self._ensure_plugin_server_started()
        if len(plan) > 15:
            r = QMessageBox.question(
                parent or self,
                "确认批量打开 Vids",
                f"准备依次启动 {len(plan)} 个浏览器分身并打开 Google Vids 页面。\n确定现在全部打开吗？",
            )
            if r != QMessageBox.StandardButton.Yes:
                return
        step_ms = max(300, int(round(dlg.stagger_sec * 1000)))
        delay_ms = 0
        for pid, target_url in plan:
            QTimer.singleShot(delay_ms, lambda p_id=pid, u=target_url: self._launch_single_vids_url(p_id, u))
            delay_ms += step_ms

    def _launch_single_vids_url(self, profile_id: str, url: str):
        prof = self.model.get_profile(profile_id)
        if not prof:
            return
        self._ensure_plugin_server_started()
        try:
            ok, msg = launch_browser_profile(prof, url, attach_profile_tag=True)
        except ValueError as exc:
            ok, msg = False, str(exc)
        if not ok:
            QMessageBox.warning(self, "启动失败", msg)
        else:
            self._recent_launches.append((profile_id, time.time()))
            if len(self._recent_launches) > 30:
                self._recent_launches = self._recent_launches[-30:]
            self.model.update_profile_fields(profile_id, last_used_at=time.strftime("%Y-%m-%d %H:%M:%S"))

    def on_batch_launch(self, platform: str):
        ids = self._selected_or_checked_ids()
        if not ids:
            if str(platform or "").strip().lower() == "vids":
                self.open_batch_vids_dialog()
                return
            QMessageBox.information(self, "提示", "请先勾选或选中要打开的分身。")
            return
        self._ensure_plugin_server_started()
        if len(ids) > 15:
            r = QMessageBox.question(
                self,
                "确认批量打开",
                f"准备依次启动 {len(ids)} 个浏览器分身（如需防卡顿，也可在「全局托管」或「故事视频」点击「🌐 分批启停」自动分批开/关）。\n确定现在全部打开吗？",
            )
            if r != QMessageBox.StandardButton.Yes:
                return
        stagger = float(self.model.defaults.get("launch_stagger_sec", 1.8) or 1.2)
        delay_ms = 0
        step_ms = max(300, int(round(stagger * 1000)))
        for pid in ids:
            QTimer.singleShot(delay_ms, lambda p_id=pid, plat=platform: self._launch_single(p_id, plat))
            delay_ms += step_ms

    def on_batch_close(self):
        ids = self._selected_or_checked_ids()
        if not ids:
            QMessageBox.information(self, "提示", "请先勾选或选中要关闭的分身。")
            return
        online_map, _ = self._online_client_map()
        closed = 0
        for pid in ids:
            prof = self.model.get_profile(pid)
            if not prof:
                continue
            cid = (online_map.get(pid) or {}).get("client_id", "")
            ok, _ = close_browser_profile(prof, self.plugin_server, cid)
            if ok:
                closed += 1
        QMessageBox.information(self, "批量关闭", f"已向 {closed}/{len(ids)} 个分身发送关闭窗口指令。")

    def on_delete_selected(self):
        ids = self._selected_or_checked_ids()
        if not ids:
            QMessageBox.information(self, "提示", "请先勾选或选中要删除的分身条目（仅从 FlowCue 列表移除，不会删除浏览器本地数据）。")
            return
        r = QMessageBox.question(
            self,
            "确认移除",
            f"确定从浏览器管理列表中移除选中的 {len(ids)} 条配置吗？\n（仅移除列表记录，不会删除浏览器本身的数据或登录状态）",
        )
        if r != QMessageBox.StandardButton.Yes:
            return
        self.model.remove_profiles(ids)
        self._checked_ids -= set(ids)
        self.refresh_table()
        self.groups_changed.emit()

    # ──────────────────────────────── 供「全局托管 / 故事视频」调用的接口
    def get_profiles_for_wave(self, group_name: str | None = None, only_checked: bool = False) -> list[dict]:
        """按分组（多标签）或勾选状态返回可用分身列表。"""
        base = [p for p in self.model.profiles if p.get("enabled", True)]
        if only_checked and self._checked_ids:
            base = [p for p in base if p.get("id") in self._checked_ids]
        elif group_name and group_name != "__ALL__":
            base = [p for p in base if self.model.profile_in_group(p, group_name)]
        return [dict(p) for p in base]

    def on_client_online_or_updated(self, client_info: dict):
        if not isinstance(client_info, dict) or client_info.get("secondary_tab"):
            return
        prof = self.model.match_client_to_profile(client_info)
        if prof is not None:
            matched_pid = prof.get("id")
            if matched_pid and self._recent_launches:
                self._recent_launches = [(pid, ts) for pid, ts in self._recent_launches if pid != matched_pid]
            self.model.sync_client_identity(client_info)
        elif client_info.get("instance_id") and self._recent_launches:
            now = time.time()
            self._recent_launches = [(pid, ts) for pid, ts in self._recent_launches if now - ts <= 180.0]
            if self._recent_launches:
                iid = str(client_info.get("instance_id") or "").strip()
                email = str(client_info.get("email") or "").strip().lower()
                online_map, _ = self._online_client_map()
                pending_cands: list[str] = []
                seen_pids: set[str] = set()
                for pid, _ts in self._recent_launches:
                    if pid in seen_pids or pid in online_map:
                        continue
                    seen_pids.add(pid)
                    cand = self.model.get_profile(pid)
                    if cand and not self.model._conflicts_with_client(cand, iid, email):
                        pending_cands.append(pid)
                # 仅当当前只有一个未绑定且待连线的启动分身时才安全自动绑定，
                # 多开并发时绝不能逆序/猜序绑定，避免整列往下串行错配！
                if len(pending_cands) == 1:
                    only_pid = pending_cands[0]
                    self.model.bind_client_to_profile(only_pid, client_info, remember_url=False)
                    self._recent_launches = [(pid, ts) for pid, ts in self._recent_launches if pid != only_pid]
        plat = str(client_info.get("platform") or "").lower()
        if plat == "flow" and client_info.get("points_known") and client_info.get("remaining_points") is not None:
            if callable(getattr(self.model, "record_flow_points", None)):
                try:
                    pts = int(client_info.get("remaining_points"))
                    self.model.record_flow_points(client_info, pts, deferred=True)
                except Exception:
                    pass
        elif plat == "pixverse":
            if client_info.get("logged_in") is False:
                if callable(getattr(self.model, "record_pixverse_not_logged_in", None)):
                    try:
                        self.model.record_pixverse_not_logged_in(
                            client_info,
                            reason=str(client_info.get("login_reason") or "PixVerse 页面未登录"),
                        )
                    except Exception:
                        pass
            else:
                if client_info.get("logged_in") is True and callable(getattr(self.model, "clear_pixverse_not_logged_in", None)):
                    try:
                        self.model.clear_pixverse_not_logged_in(client_info)
                    except Exception:
                        pass
                px_pts = client_info.get("remaining_points")
                if client_info.get("free_quota_available") is False or (px_pts is not None and int(px_pts) < 30):
                    if callable(getattr(self.model, "record_pixverse_used_today", None)):
                        try:
                            self.model.record_pixverse_used_today(client_info, points=(int(px_pts) if px_pts is not None else 0))
                        except Exception:
                            pass
                elif client_info.get("free_quota_available") is True or (px_pts is not None and int(px_pts) >= 30):
                    if callable(getattr(self.model, "record_pixverse_status_today", None)):
                        try:
                            self.model.record_pixverse_status_today(client_info, "available", points=(int(px_pts) if px_pts is not None else 30))
                        except Exception:
                            pass
        elif plat == "dola":
            if client_info.get("logged_in") is False:
                if callable(getattr(self.model, "record_dola_not_logged_in", None)):
                    try:
                        self.model.record_dola_not_logged_in(
                            client_info,
                            reason=str(client_info.get("login_reason") or "Dola 页面未登录"),
                        )
                    except Exception:
                        pass
            else:
                if client_info.get("logged_in") is True and callable(getattr(self.model, "clear_dola_not_logged_in", None)):
                    try:
                        self.model.clear_dola_not_logged_in(client_info)
                    except Exception:
                        pass
                if client_info.get("dola_cooldown") is True or client_info.get("free_quota_available") is False:
                    if callable(getattr(self.model, "record_dola_used", None)):
                        try:
                            st_cur, _rem_cur, _lu = self.model.get_dola_status(client_info)
                            if st_cur != "cooldown":
                                self.model.record_dola_used(client_info)
                        except Exception:
                            pass
        elif plat == "muse":
            if client_info.get("logged_in") is False:
                if callable(getattr(self.model, "record_muse_not_logged_in", None)):
                    try:
                        self.model.record_muse_not_logged_in(
                            client_info,
                            reason=str(client_info.get("login_reason") or "Muse 页面未登录"),
                        )
                    except Exception:
                        pass
            else:
                if client_info.get("logged_in") is True and callable(getattr(self.model, "clear_muse_not_logged_in", None)):
                    try:
                        self.model.clear_muse_not_logged_in(client_info)
                    except Exception:
                        pass
                if client_info.get("muse_cooldown") is True or client_info.get("free_quota_available") is False:
                    if callable(getattr(self.model, "mark_muse_cooldown", None)):
                        try:
                            st_cur, _rem_cur, _lu = self.model.get_muse_status(client_info)
                            if st_cur != "cooldown":
                                self.model.mark_muse_cooldown(
                                    client_info,
                                    until_ts=float(client_info.get("muse_cooldown_until") or 0.0),
                                    reason=str(client_info.get("muse_cooldown_reason") or "Muse 视频额度耗尽"),
                                )
                        except Exception:
                            pass
        elif plat in ("gemini", "gemini_music"):
            if client_info.get("logged_in") is False:
                if callable(getattr(self.model, "record_gemini_not_logged_in", None)):
                    try:
                        self.model.record_gemini_not_logged_in(
                            client_info,
                            reason=str(client_info.get("login_reason") or "Gemini 页面未登录"),
                        )
                    except Exception:
                        pass
            else:
                if client_info.get("logged_in") is True and callable(getattr(self.model, "clear_gemini_not_logged_in", None)):
                    try:
                        self.model.clear_gemini_not_logged_in(client_info)
                    except Exception:
                        pass
                if client_info.get("gemini_cooldown") is True:
                    if callable(getattr(self.model, "mark_gemini_cooldown", None)):
                        try:
                            st_cur, _rem_cur, _lu = self.model.get_gemini_status(client_info)
                            if st_cur != "cooldown":
                                self.model.mark_gemini_cooldown(
                                    client_info,
                                    until_ts=float(client_info.get("gemini_cooldown_until") or 0.0),
                                    reason=str(client_info.get("gemini_cooldown_reason") or "Gemini 视频额度耗尽"),
                                )
                        except Exception:
                            pass
        elif plat == "runninghub":
            if client_info.get("logged_in") is False:
                if callable(getattr(self.model, "record_rh_not_logged_in", None)):
                    try:
                        self.model.record_rh_not_logged_in(
                            client_info,
                            reason=str(client_info.get("login_reason") or "RunningHub 页面未登录"),
                        )
                    except Exception:
                        pass
            else:
                if client_info.get("logged_in") is True and callable(getattr(self.model, "clear_rh_not_logged_in", None)):
                    try:
                        self.model.clear_rh_not_logged_in(client_info)
                    except Exception:
                        pass
                if client_info.get("free_quota_available") is False:
                    if callable(getattr(self.model, "record_rh_used_today", None)):
                        try:
                            self.model.record_rh_used_today(client_info)
                        except Exception:
                            pass
                elif client_info.get("free_quota_available") is True:
                    if callable(getattr(self.model, "record_rh_status_today", None)):
                        try:
                            self.model.record_rh_status_today(client_info, "available")
                        except Exception:
                            pass
        elif plat in ("chatgpt", "gpt"):
            if client_info.get("logged_in") is False:
                if callable(getattr(self.model, "record_gpt_not_logged_in", None)):
                    try:
                        self.model.record_gpt_not_logged_in(
                            client_info,
                            reason=str(client_info.get("login_reason") or "ChatGPT 页面未登录"),
                        )
                    except Exception:
                        pass
            else:
                if client_info.get("logged_in") is True and callable(getattr(self.model, "clear_gpt_not_logged_in", None)):
                    try:
                        self.model.clear_gpt_not_logged_in(client_info)
                    except Exception:
                        pass
                if callable(getattr(self.model, "record_gpt_checked_today", None)):
                    try:
                        self.model.record_gpt_checked_today(client_info, limit=self._current_gpt_daily_limit())
                    except Exception:
                        pass
        self.schedule_refresh()

    def schedule_refresh(self):
        """对外公开的轻量防抖刷新入口（供 Flow/RH/GPT 模块更新额度后实时同步胶囊显示）。"""
        if not self.isVisible():
            self._refresh_dirty = True
            return
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def _clear_gpt_model_records_for_profiles(
        self,
        profile_ids: list[str],
        *,
        clear_cooldown: bool = True,
        clear_usage: bool = True,
    ):
        """重置浏览器管理中的 GPT 今日额度/冷却时，双向彻底同步清除 GPT 生图模块的 daily_anomalies、daily_usage 与连败计数。"""
        mw = getattr(self, "mw", None)
        gtab = (mw._get_loaded_tab("gpt_image") if hasattr(mw, "_get_loaded_tab") else getattr(mw, "gpt_image_tab", None)) if mw is not None else None
        gmodel = getattr(gtab, "model", None) if gtab is not None else None
        if gmodel is None:
            return
        targets: list[dict | str] = []
        fail_keys: set[str] = set()
        for pid in profile_ids or []:
            prof = self.model.get_profile(pid) if callable(getattr(self.model, "get_profile", None)) else None
            if isinstance(prof, dict):
                targets.append(prof)
                p_low = str(prof.get("id") or pid or "").strip().lower()
                if p_low:
                    fail_keys.add(p_low)
                    fail_keys.add(f"profile:{p_low}")
                iid_low = str(prof.get("instance_id") or "").strip().lower()
                if iid_low:
                    fail_keys.add(iid_low)
                    fail_keys.add(f"{iid_low}@gpt")
                em_low = str(prof.get("email") or "").strip().lower()
                if em_low:
                    fail_keys.add(em_low)
            elif pid:
                targets.append(str(pid))
                p_low = str(pid).strip().lower()
                fail_keys.add(p_low)
                fail_keys.add(f"profile:{p_low}")

        if callable(getattr(gmodel, "clear_account_records_for_profiles", None)):
            gmodel.clear_account_records_for_profiles(
                targets,
                clear_cooldown=clear_cooldown,
                clear_usage=clear_usage,
            )
        if clear_cooldown and gtab is not None and isinstance(getattr(gtab, "_account_consecutive_fails", None), dict):
            for fk in list(gtab._account_consecutive_fails.keys()):
                if str(fk).strip().lower() in fail_keys:
                    gtab._account_consecutive_fails.pop(fk, None)
        if gtab is not None and callable(getattr(gtab, "_refresh_online_badge", None)):
            try:
                gtab._refresh_online_badge()
            except Exception:
                pass

    def on_client_disconnected(self, _client_id: str = ""):
        if not self.isVisible():
            self._refresh_dirty = True
            return
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def cleanup(self):
        self._refresh_timer.stop()
        if hasattr(self, "_search_timer"):
            self._search_timer.stop()
        try:
            self.model.save()
        except Exception:
            pass


class RememberOnlinePagesDialog(QDialog):
    """「📌 记在线页」交互弹窗：实时拉取在线浏览器当前停留网页，并指定写入 Flow 或 RunningHub 记忆字段。"""

    def __init__(
        self,
        model: BrowserManagerModel,
        plugin_server,
        recent_launches: list[tuple[str, float]] | None = None,
        checked_profile_ids: list[str] | None = None,
        selected_profile_ids: list[str] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.model = model
        self.plugin_server = plugin_server
        self.recent_launches = list(recent_launches or [])
        self.selected_profile_ids = list(selected_profile_ids or [])
        self.checked_profile_ids = list(checked_profile_ids or [])
        self._row_cids: list[str] = []
        self._row_keys: list[str] = []
        self._row_combos: list[QComboBox] = []
        self._row_checks: list[QCheckBox] = []
        self._row_clients: dict[str, dict] = {}
        self._row_checked_state: dict[str, bool] = {}
        self._row_selected_pid: dict[str, str] = {}
        self._signals_connected = False
        self._sorted_profiles = sorted(
            self.model.profiles,
            key=lambda p: (
                str(p.get("browser_kind") or ""),
                natural_profile_sort_key(p.get("profile_dir") or p.get("display_name") or ""),
            ),
        )

        self.setWindowTitle("📌 记住在线浏览器当前停留页面")
        self.setMinimumSize(840, 480)
        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        hint = QLabel(
            "使用说明：记忆页面为手动固定模式（平常打开浏览器或切换网页绝不会自动覆盖已有记忆）。\n"
            "请先将浏览器停留在固定的目标项目页（如某个 Flow Project、Google Vids 文档或 RunningHub Runow 页），核对右侧对应分身（可点「🔍 定位」确认），再点击「✅ 保存记忆页面」即可永久记住！"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(
            "font-size: 12px; color: #3E2723; background: #FFF8EB; padding: 8px; border-radius: 6px; border: 1px solid #E6CCB2;"
        )
        lay.addWidget(hint)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        bar.addWidget(QLabel("目标写入字段:"))
        self.combo_target_mode = QComboBox()
        self.combo_target_mode.addItem("✨ 按网址自动识别（Flow / Vids / RH / GPT 自动归档）", "auto")
        self.combo_target_mode.addItem("🔵 强制记入「Flow 记忆页面」", "flow")
        self.combo_target_mode.addItem("🟠 强制记入「Vids 记忆页面」", "vids")
        self.combo_target_mode.addItem("🟣 强制记入「RunningHub 记忆页面」", "runninghub")
        self.combo_target_mode.addItem("🎨 强制记入「GPT 记忆页面」", "chatgpt")
        bar.addWidget(self.combo_target_mode, 1)

        self.btn_poll_now = QPushButton("🔄 刷新在线页面")
        self.btn_poll_now.setStyleSheet(
            "background: #0EA5E9; color: white; font-weight: bold; padding: 5px 12px; border-radius: 4px; border: none;"
        )
        self.btn_poll_now.clicked.connect(self.poll_and_refresh)
        bar.addWidget(self.btn_poll_now)
        lay.addLayout(bar)

        self.lbl_status = QLabel("⏳ 正在同步在线浏览器当前网页 URL...")
        self.lbl_status.setStyleSheet("font-size: 11px; color: #0369A1; font-weight: bold;")
        lay.addWidget(self.lbl_status)

        self.tbl_online = QTableWidget(0, 6)
        self.tbl_online.setHorizontalHeaderLabels(["选", "平台", "浏览器ID / 邮箱", "当前停留页面 (实时URL)", "绑定到管理列表分身 (可输关键字搜索)", "定位"])
        self.tbl_online.verticalHeader().setVisible(False)
        self.tbl_online.verticalHeader().setDefaultSectionSize(34)
        hdr = self.tbl_online.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.tbl_online.setColumnWidth(0, 34)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.tbl_online.setColumnWidth(2, 160)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.tbl_online.setColumnWidth(4, 240)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.tbl_online.setColumnWidth(5, 68)
        lay.addWidget(self.tbl_online, 1)

        bot = QHBoxLayout()
        self.btn_clear_bindings = QPushButton("🔓 清除旧实例绑定")
        self.btn_clear_bindings.setToolTip(
            "如果之前因浏览器串行导致记错位置，点击此处清除旧的浏览器 ID 自动配对记录（保留所有备注与 URL）"
        )
        self.btn_clear_bindings.setStyleSheet(
            "background: #F59E0B; color: white; font-weight: bold; padding: 6px 12px; border-radius: 5px; border: none;"
        )
        self.btn_clear_bindings.clicked.connect(self._on_clear_bindings_clicked)
        bot.addWidget(self.btn_clear_bindings)
        bot.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        self.btn_save = QPushButton("✅ 保存记忆页面")
        self.btn_save.setStyleSheet(
            "background: #059669; color: white; font-weight: bold; padding: 6px 18px; border-radius: 5px; border: none;"
        )
        self.btn_save.clicked.connect(self._on_save_clicked)
        bot.addWidget(b_cancel)
        bot.addWidget(self.btn_save)
        lay.addLayout(bot)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(2000)
        self._poll_timer.timeout.connect(self.poll_and_refresh)

        self._sig_refresh_timer = QTimer(self)
        self._sig_refresh_timer.setSingleShot(True)
        self._sig_refresh_timer.setInterval(120)
        self._sig_refresh_timer.timeout.connect(self.refresh_rows)

        if self.plugin_server and hasattr(self.plugin_server, "is_running") and not self.plugin_server.is_running():
            try:
                self.plugin_server.start()
            except Exception:
                pass
        if self.plugin_server:
            for sig_name in ("client_connected_signal", "client_updated_signal", "client_disconnected_signal"):
                sig = getattr(self.plugin_server, sig_name, None)
                if sig is not None and hasattr(sig, "connect"):
                    try:
                        sig.connect(self._schedule_signal_refresh)
                        self._signals_connected = True
                    except Exception:
                        pass
            if hasattr(self.plugin_server, "query_all_clients_points"):
                try:
                    self.plugin_server.query_all_clients_points()
                except Exception:
                    pass
        self.poll_and_refresh()
        self._poll_timer.start()

    def _schedule_signal_refresh(self, *_args):
        if not self._sig_refresh_timer.isActive():
            self._sig_refresh_timer.start()

    @staticmethod
    def _client_stable_key(client: dict) -> str:
        iid = str(client.get("instance_id") or "").strip()
        if iid:
            raw_plat = str(client.get("platform") or "").strip().lower()
            plat = {
                "runninghub": "rh",
                "chatgpt": "gpt",
                "gpt": "gpt",
                "vids": "vids",
                "dola": "dola",
                "seedance": "dola",
                "muse": "muse",
                "pixverse": "px",
            }.get(raw_plat, "flow")
            sec = "#2" if client.get("secondary_tab") else ""
            return f"{iid}@{plat}{sec}"
        return str(client.get("client_id") or "")

    @staticmethod
    def _combo_selected_pid(combo: QComboBox | None) -> str:
        if combo is None:
            return "__NONE__"
        txt = combo.currentText()
        idx = combo.currentIndex()
        if 0 <= idx < combo.count() and combo.itemText(idx) == txt:
            return str(combo.itemData(idx) or "__NONE__")
        hit = combo.findText(txt, Qt.MatchFlag.MatchFixedString)
        if hit >= 0:
            return str(combo.itemData(hit) or "__NONE__")
        return str(combo.currentData() or "__NONE__")

    def _guess_profile_for_client(self, client: dict, used_pids: set[str], *, total_online: int = 1) -> str:
        matched = self.model.match_client_to_profile(client)
        if matched and matched.get("id"):
            return matched["id"]
        # 次选：仅当最近启动队列中只剩 1 个未分配分身时安全预填，绝不对多并发启动猜顺序
        pending_recent: list[str] = []
        seen_recent: set[str] = set()
        for pid, _ts in self.recent_launches:
            if pid not in seen_recent and pid not in used_pids and self.model.get_profile(pid):
                seen_recent.add(pid)
                pending_recent.append(pid)
        if len(pending_recent) == 1:
            return pending_recent[0]
        # 末选：仅当在线列表只有 1 个或用户只选中了 1 个分身时自动预填，防止多行选错
        sel_pool: list[str] = []
        seen_sel: set[str] = set()
        for pid in list(self.selected_profile_ids) + list(self.checked_profile_ids):
            if pid not in seen_sel and pid not in used_pids and self.model.get_profile(pid):
                seen_sel.add(pid)
                sel_pool.append(pid)
        if sel_pool and (total_online == 1 or len(sel_pool) == 1):
            return sel_pool[0]
        return "__NONE__"

    def _make_profile_combo(self, default_pid: str) -> QComboBox:
        combo = QComboBox()
        combo.addItem("（暂不绑定 / 跳过）", "__NONE__")
        for p in self._sorted_profiles:
            label = p.get("remark") or p.get("display_name") or p.get("profile_dir") or p["id"]
            pdir = p.get("profile_dir") or ""
            em = p.get("email") or ""
            txt = f"{label} [{pdir}]" if (pdir and label != pdir) else label
            if em:
                txt += f" · {em}"
            combo.addItem(txt, p["id"])
        idx_hit = combo.findData(default_pid)
        combo.setCurrentIndex(idx_hit if idx_hit >= 0 else 0)
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        comp = QCompleter(combo.model(), combo)
        comp.setFilterMode(Qt.MatchFlag.MatchContains)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        comp.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)

        def _sync_combo_index(text: str, cb=combo):
            hit = cb.findText(text, Qt.MatchFlag.MatchFixedString)
            if hit >= 0 and cb.currentIndex() != hit:
                cb.setCurrentIndex(hit)

        comp.activated[str].connect(_sync_combo_index)
        combo.setCompleter(comp)
        return combo

    def _on_clear_bindings_clicked(self):
        ans = QMessageBox.question(
            self,
            "确认清除旧实例绑定",
            "将清除所有分身已保存的浏览器实例 ID 绑定记录（不会删除分身、备注、分组或已记忆网址）。\n"
            "如果之前因为串行导致自动配对错了位置，清除后可重新准确匹配。\n\n确定现在清除吗？",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        cleared = self.model.clear_instance_bindings()
        self._row_selected_pid.clear()
        self.refresh_rows()
        QMessageBox.information(self, "已清除绑定", f"已重置 {cleared} 个分身的旧实例绑定，请检查右侧匹配或点「🔍 定位」确认。")

    def _locate_client(self, cid: str):
        if self.plugin_server and hasattr(self.plugin_server, "locate_client"):
            try:
                self.plugin_server.locate_client(cid, seconds=6)
            except Exception:
                pass

    def poll_and_refresh(self):
        if not self.plugin_server:
            self.lbl_status.setText("⚠️ 浏览器连接服务未就绪")
            return
        if hasattr(self.plugin_server, "query_all_clients_urls"):
            try:
                self.plugin_server.query_all_clients_urls()
            except Exception:
                pass
        self.refresh_rows()

    def refresh_rows(self):
        if not self.plugin_server:
            return
        getter = getattr(self.plugin_server, "get_online_clients", None) or getattr(self.plugin_server, "get_all_clients", None)
        raw_clients = [dict(c) for c in ((getter() if getter else []) or []) if isinstance(c, dict)]
        # 主标签页优先显示在前，同一客户端列表按 client_id 去重
        seen_cids = set()
        clients = []
        for c in sorted(raw_clients, key=lambda x: (1 if x.get("secondary_tab") else 0)):
            cid = str(c.get("client_id") or "")
            if not cid or cid in seen_cids:
                continue
            seen_cids.add(cid)
            clients.append(c)

        if not clients:
            self.lbl_status.setText("⚪ 暂未检测到已连接的在线浏览器。请保持浏览器打开 Flow / Vids / RunningHub 页面，若刚打开可等 2 秒或点「🔄 刷新在线页面」。")
        else:
            self.lbl_status.setText(f"🟢 当前检测到 {len(clients)} 个在线浏览器标签页（实时监听中；若某窗口未匹配请确认右侧分身选择）")

        # 先记录用户当前每一行已选的勾选状态与下拉框选择（按稳定 key 保存）
        for i, key in enumerate(self._row_keys):
            if i < len(self._row_checks):
                self._row_checked_state[key] = self._row_checks[i].isChecked()
            if i < len(self._row_combos):
                sel_pid = self._combo_selected_pid(self._row_combos[i])
                self._row_selected_pid[key] = sel_pid

        def _fmt_plat(c_obj: dict) -> str:
            rp = str(c_obj.get("platform") or "").strip().lower()
            if rp == "runninghub":
                return "RunningHub"
            if rp in ("chatgpt", "gpt"):
                return "ChatGPT"
            if rp == "vids":
                return "Vids"
            if rp in ("dola", "seedance"):
                return "Dola"
            if rp == "muse":
                return "Muse"
            if rp == "pixverse":
                return "PixVerse"
            return "Flow"

        new_cids = [str(c.get("client_id") or "") for c in clients]
        if new_cids == self._row_cids:
            for r, c in enumerate(clients):
                cid = str(c.get("client_id") or "")
                self._row_clients[cid] = c
                plat = _fmt_plat(c)
                id_txt = f"{c.get('instance_id') or cid}\n{c.get('email') or c.get('profile') or '-'}"
                url_txt = str(c.get("url") or "").strip() or "（等待插件返回当前 URL，请稍候 1~2 秒...）"
                self.tbl_online.item(r, 1).setText(plat)
                self.tbl_online.item(r, 2).setText(id_txt)
                u_item = self.tbl_online.item(r, 3)
                u_item.setText(url_txt)
                u_item.setToolTip(url_txt)
            return

        self.tbl_online.setRowCount(0)
        self._row_cids = []
        self._row_keys = []
        self._row_checks = []
        self._row_combos = []
        self._row_clients = {}

        used_pids: set[str] = set()
        for r, c in enumerate(clients):
            cid = str(c.get("client_id") or "")
            skey = self._client_stable_key(c)
            self._row_clients[cid] = c
            self._row_cids.append(cid)
            self._row_keys.append(skey)
            self.tbl_online.insertRow(r)

            plat = _fmt_plat(c)
            id_txt = f"{c.get('instance_id') or cid}\n{c.get('email') or c.get('profile') or '-'}"
            url_txt = str(c.get("url") or "").strip() or "（等待插件返回当前 URL，请稍候 1~2 秒...）"

            chk = QCheckBox()
            default_chk = self._row_checked_state.get(skey, not bool(c.get("secondary_tab")))
            chk.setChecked(bool(default_chk))
            chk_wrap = QWidget()
            chk_l = QHBoxLayout(chk_wrap)
            chk_l.setContentsMargins(0, 0, 0, 0)
            chk_l.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chk_l.addWidget(chk)
            self.tbl_online.setCellWidget(r, 0, chk_wrap)
            self._row_checks.append(chk)

            p_it = QTableWidgetItem(plat)
            p_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tbl_online.setItem(r, 1, p_it)

            id_it = QTableWidgetItem(id_txt)
            self.tbl_online.setItem(r, 2, id_it)

            u_it = QTableWidgetItem(url_txt)
            u_it.setToolTip(url_txt)
            self.tbl_online.setItem(r, 3, u_it)

            prev_pid = self._row_selected_pid.get(skey, "")
            if prev_pid and prev_pid != "__NONE__" and self.model.get_profile(prev_pid):
                guess_pid = prev_pid
            else:
                guess_pid = self._guess_profile_for_client(c, used_pids, total_online=len(clients))
            if guess_pid != "__NONE__":
                used_pids.add(guess_pid)
            combo = self._make_profile_combo(guess_pid)
            self.tbl_online.setCellWidget(r, 4, combo)
            self._row_combos.append(combo)

            b_loc = QPushButton("🔍 定位")
            b_loc.setToolTip("将这个浏览器窗口置顶闪烁，便于核对当前是哪个分身")
            b_loc.setStyleSheet("background: #3B82F6; color: white; font-weight: bold; padding: 3px 6px; border-radius: 4px; font-size: 11px; border: none;")
            b_loc.clicked.connect(lambda _chk=False, target_cid=cid: self._locate_client(target_cid))
            self.tbl_online.setCellWidget(r, 5, b_loc)

    def save_selected(self) -> tuple[int, str]:
        mode = str(self.combo_target_mode.currentData() or "auto")
        saved = 0
        details = []
        for idx, cid in enumerate(self._row_cids):
            chk = self._row_checks[idx] if idx < len(self._row_checks) else None
            if chk and not chk.isChecked():
                continue
            combo = self._row_combos[idx] if idx < len(self._row_combos) else None
            pid = self._combo_selected_pid(combo)
            if not pid or pid == "__NONE__":
                continue
            c = self._row_clients.get(cid) or {}
            url = str(c.get("url") or "").strip()
            if not url:
                continue
            prof, field = self.model.remember_url_for_profile(
                pid,
                url,
                mode,
                instance_id=str(c.get("instance_id") or ""),
                email=str(c.get("email") or ""),
            )
            if prof:
                saved += 1
                lbl = prof.get("remark") or prof.get("display_name") or prof.get("profile_dir")
                field_cn = {
                    "runninghub_url": "RunningHub页",
                    "gpt_url": "GPT页",
                    "vids_url": "Vids页",
                    "dola_url": "Dola页",
                    "pixverse_url": "PixVerse页",
                    "muse_url": "Muse页",
                    "gemini_url": "Gemini页",
                }.get(field, "Flow页")
                details.append(f"• {lbl} → {field_cn}")
        summary = f"已记住 {saved} 个分身的专属打开页面。" + ("\n" + "\n".join(details[:8]) if details else "")
        return saved, summary

    def _on_save_clicked(self):
        saved, summary = self.save_selected()
        if saved <= 0:
            QMessageBox.information(
                self,
                "未保存任何记录",
                "请确认已勾选至少一个在线浏览器、获取到了有效网页 URL，并在右侧「绑定到管理列表分身」选择了对应分身。",
            )
            return
        QMessageBox.information(self, "记忆页面已保存", summary)
        self.accept()

    def done(self, result: int):
        self._poll_timer.stop()
        self._sig_refresh_timer.stop()
        if self._signals_connected and self.plugin_server:
            for sig_name in ("client_connected_signal", "client_updated_signal", "client_disconnected_signal"):
                sig = getattr(self.plugin_server, sig_name, None)
                if sig is not None and hasattr(sig, "disconnect"):
                    try:
                        sig.disconnect(self._schedule_signal_refresh)
                    except Exception:
                        pass
            self._signals_connected = False
        super().done(result)


class WaveRunConfigDialog(QDialog):
    """「🌐 分批启停」波次调度参数配置弹窗（供全局托管与 RunningHub 故事视频共用）。"""

    def __init__(
        self,
        groups: list[str],
        checked_count: int,
        total_count: int,
        platform_label: str = "Flow 全局托管",
        *,
        default_group: str = "__ALL__",
        default_only_checked: bool = False,
        default_wave_size: int = 3,
        default_timeout: int = 60,
        default_auto_close: bool = True,
        default_all_projects: bool = True,
        scope_options: list[tuple[str, str]] | None = None,
        default_scope: str | None = None,
        show_max_consecutive_fails: bool = False,
        default_max_consecutive_fails: int = 3,
        show_auto_retry_rounds: bool = False,
        default_auto_retry_rounds: int = 1,
        show_max_points_per_account: bool = False,
        default_max_points_per_account: int = 50,
        default_allow_pro_fallback: bool = True,
        extra_hint: str = "",
        group_counts: dict[str, int] | None = None,
        pending_tasks_count: int | None = None,
        rolling_mode: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._total_count = int(total_count or 0)
        self._checked_count = int(checked_count or 0)
        self._group_counts = dict(group_counts or {})
        self._pending_tasks_count = (
            max(0, int(pending_tasks_count)) if pending_tasks_count is not None else None
        )
        self._custom_scope_mode = bool(scope_options)
        self._rolling_mode = bool(rolling_mode)
        self.save_only = False
        self.setWindowTitle(
            f"🌐 {platform_label} · 单窗动态并发调度" if self._rolling_mode else f"🌐 {platform_label} · 分批自动启停浏览器"
        )
        self.setMinimumWidth(490)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        tip = QLabel(
            "以单个浏览器为独立单位动态滚动调度：设置的数字为「最大同时在线浏览器数」，而非整组绑定。"
            "任意 1 个浏览器完成额度、未登录或遇到异常时，立即单独关闭该窗口并秒补下一个可用分身顶上，绝不因单个卡顿拖累其他浏览器！"
            if self._rolling_mode
            else "按每批并发数量自动拉起所选分组的已登录浏览器分身（直达各分身记忆页面）→ 插件上线后自动分配并执行任务 → "
            "本批任务全部完成后自动关闭本批窗口 → 自动开启下一批，彻底告别同时开上百个浏览器卡顿！"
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
                    "实时切换全软件共享浏览器固定工位上限（切换立即生效，不会关闭或跳动已有窗口）"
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

        form = QFormLayout()
        form.setSpacing(8)

        self.combo_scope = QComboBox()
        if scope_options:
            for lbl, val in scope_options:
                self.combo_scope.addItem(lbl, val)
            if default_scope is not None:
                sc_idx = self.combo_scope.findData(default_scope)
                if sc_idx >= 0:
                    self.combo_scope.setCurrentIndex(sc_idx)
        else:
            self.combo_scope.addItem("📚 所有勾选的项目（按项目顺序持续跑完为止）", True)
            self.combo_scope.addItem("📌 仅当前打开/选中的单个项目", False)
            self.combo_scope.setCurrentIndex(0 if default_all_projects else 1)
        form.addRow("任务范围:", self.combo_scope)

        self.combo_pool = QComboBox()
        self.combo_pool.addItem(f"全部启用分身（共 {self._total_count} 个）", "__ALL__")
        if self._checked_count > 0:
            self.combo_pool.addItem(f"☑️ 仅浏览器管理中已勾选的分身（{self._checked_count} 个）", "__CHECKED__")
        for g in groups or []:
            cnt = self._group_counts.get(g)
            lbl = f"📁 分组：{g}（{cnt} 个）" if cnt is not None else f"📁 分组：{g}"
            self.combo_pool.addItem(lbl, f"GRP::{g}")

        if default_only_checked and self._checked_count > 0:
            target_idx = self.combo_pool.findData("__CHECKED__")
        elif default_group and default_group != "__ALL__":
            target_idx = self.combo_pool.findData(f"GRP::{default_group}")
        else:
            target_idx = 0
        if target_idx >= 0:
            self.combo_pool.setCurrentIndex(target_idx)
        form.addRow("执行浏览器分组:", self.combo_pool)

        self.spin_wave_size = QSpinBox()
        self.spin_wave_size.setRange(1, 50)
        self.spin_wave_size.setValue(max(1, min(50, int(default_wave_size or 10))))
        if self._rolling_mode:
            self.spin_wave_size.setSuffix(" 个浏览器")
            self.spin_wave_size.setToolTip(
                "最大同时在线浏览器数量（非整组绑定）：每个浏览器独立运行，完成 1 个立刻关闭 1 个并开启下 1 个补位。"
            )
            form.addRow("最大同时在线:", self.spin_wave_size)
        else:
            self.spin_wave_size.setSuffix(" 个/批")
            form.addRow("每批并行打开:", self.spin_wave_size)

        self.spin_timeout = QSpinBox()
        self.spin_timeout.setRange(10, 300)
        self.spin_timeout.setValue(max(10, min(300, int(default_timeout or 60))))
        self.spin_timeout.setSuffix(" 秒")
        form.addRow("等待上线超时:", self.spin_timeout)

        self.spin_max_consec_fails = None
        if show_max_consecutive_fails:
            self.spin_max_consec_fails = QSpinBox()
            self.spin_max_consec_fails.setRange(1, 20)
            self.spin_max_consec_fails.setValue(max(1, min(20, int(default_max_consecutive_fails or 3))))
            self.spin_max_consec_fails.setSuffix(" 次")
            self.spin_max_consec_fails.setToolTip(
                "普通账号因图片违规/超时等非额度原因连续失败达到此次数后，才停止该浏览器并进入 18h 冷却；"
                "若明确识别为「额度不够/配额用完/登录失效」，会立即停止。成功出图 1 次自动清零连败计数。"
            )
            form.addRow("普通号连败冷却:", self.spin_max_consec_fails)

        self.spin_auto_retry_rounds = None
        if show_auto_retry_rounds:
            self.spin_auto_retry_rounds = QSpinBox()
            self.spin_auto_retry_rounds.setRange(0, 10)
            self.spin_auto_retry_rounds.setValue(max(0, min(10, int(default_auto_retry_rounds if default_auto_retry_rounds is not None else 1))))
            self.spin_auto_retry_rounds.setSuffix(" 遍")
            self.spin_auto_retry_rounds.setSpecialValueText("不自动重试 (0 遍)")
            self.spin_auto_retry_rounds.setToolTip(
                "全部批次跑完后，若仍有失败任务且还有可用账号额度，自动将失败任务重置并再重跑的轮数（默认 1 遍）。"
            )
            form.addRow("失败自动重试:", self.spin_auto_retry_rounds)

        self.spin_max_points_per_account = None
        self.chk_allow_pro_fallback = None
        if show_max_points_per_account:
            self.spin_max_points_per_account = QSpinBox()
            self.spin_max_points_per_account.setRange(0, 10000)
            self.spin_max_points_per_account.setSingleStep(10)
            self.spin_max_points_per_account.setSpecialValueText("不限（按号全额积分）")
            self.spin_max_points_per_account.setSuffix(" 分/号")
            self.spin_max_points_per_account.setValue(
                max(0, min(10000, int(default_max_points_per_account if default_max_points_per_account is not None else 50)))
            )
            self.spin_max_points_per_account.setToolTip(
                "限制单个 Flow 账号每轮最多消耗的积分（默认 50 分）：先把普通免费账号每日 50 积分用完，避免一次性榨干 Pro 高积分账号；0=不限"
            )
            form.addRow("单号每轮最大积分:", self.spin_max_points_per_account)

            self.chk_allow_pro_fallback = QCheckBox(
                "全部普通号首轮用尽后，如仍有剩余任务允许高积分号(Pro)按单轮上限继续补刀"
            )
            self.chk_allow_pro_fallback.setChecked(bool(default_allow_pro_fallback))
            self.chk_allow_pro_fallback.setToolTip(
                "勾选：所有普通免费号首轮跑完且仍有未完成任务时，才从兜底池按单轮上限轮流调用 Pro 高积分账号；\n"
                "取消勾选：每个账号（含 Pro）严格最多只跑 1 轮上限积分。"
            )
            form.addRow("", self.chk_allow_pro_fallback)

        self.chk_auto_close = QCheckBox(
            "单个浏览器完成额度或异常后立即关闭该窗口（并自动开启下一个分身补位）"
            if self._rolling_mode
            else "每批任务全部完成后自动关闭本批浏览器（再启动下一批）"
        )
        self.chk_auto_close.setChecked(bool(default_auto_close))
        form.addRow("", self.chk_auto_close)

        lay.addLayout(form)

        if str(extra_hint or "").strip():
            lbl_extra = QLabel(str(extra_hint).strip())
            lbl_extra.setWordWrap(True)
            lbl_extra.setStyleSheet(
                "font-size: 11px; color: #92400E; background: #FFFBEB; padding: 6px 8px; border-radius: 5px; border: 1px solid #FDE68A;"
            )
            lay.addWidget(lbl_extra)

        self.lbl_wave_preview = QLabel("")
        self.lbl_wave_preview.setStyleSheet("font-size: 12px; font-weight: bold; color: #0F766E; padding: 4px 2px;")
        lay.addWidget(self.lbl_wave_preview)
        self.combo_pool.currentIndexChanged.connect(lambda _i: self._update_wave_preview())
        self.spin_wave_size.valueChanged.connect(lambda _v: self._update_wave_preview())
        self._update_wave_preview()

        row = QHBoxLayout()
        row.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        b_save = QPushButton("💾 仅保存参数")
        b_save.setToolTip("立即保存当前修改的分批参数，暂不启动浏览器")
        b_save.setStyleSheet("background: #475569; color: white; font-weight: bold; padding: 6px 12px; border-radius: 5px; border: none;")
        b_save.clicked.connect(self._on_save_only)
        b_go = QPushButton("🌊 启动单窗并发运行" if self._rolling_mode else "🌊 开始分批启停运行")
        b_go.setStyleSheet("background: #0D9488; color: white; font-weight: bold; padding: 6px 16px; border-radius: 5px; border: none;")
        b_go.clicked.connect(self._on_start_run)
        row.addWidget(b_cancel)
        row.addWidget(b_save)
        row.addWidget(b_go)
        lay.addLayout(row)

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
        self._update_wave_preview()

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
            self._dock_lbl.setText(
                f"🪟 {dm_name} · 已用 {used}/{cap}{usage_part} · 剩余 {free} 空位 · 缩放 {zoom}%"
            )
            if free <= 1:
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

    def _update_wave_preview(self):
        pool_key, only_checked = self._decode_pool_token(self.combo_pool.currentData())
        if only_checked:
            pool_cnt = self._checked_count
            pool_name = "已勾选分身"
        elif pool_key == "__ALL__":
            pool_cnt = self._total_count
            pool_name = "全部启用分身"
        else:
            pool_cnt = self._group_counts.get(pool_key, 0)
            pool_name = f"分组「{pool_key}」"
        wsize = max(1, int(self.spin_wave_size.value()))
        dock_warn = ""
        try:
            from services.browser_dock_manager import get_browser_dock_manager

            dock = get_browser_dock_manager()
            if dock is not None and dock.enabled and pool_cnt > 0:
                snap = dock.snapshot()
                free = int(snap.get("free_slots") or 0)
                used = int(snap.get("used_slots") or 0)
                cap = int(snap.get("max_slots") or 4)
                eff_want = min(pool_cnt, wsize, self._pending_tasks_count) if self._pending_tasks_count is not None else min(pool_cnt, wsize)
                if eff_want > free:
                    from services.browser_dock_manager import get_dock_mode_label
                    dm_lbl = get_dock_mode_label(dock.mode)
                    hint_tail = "；上方切更大宫格（如全屏 12/16 宫格）或「暂停固定工位」可立即跑满！" if cap < 16 else "；其余窗口将自动排队等待释放后补位。"
                    dock_warn = f"\n⚠️ 当前「{dm_lbl}」仅剩 {free}/{cap} 个空位（已占用 {used} 个），启动后本模块最多先开 {free} 个{hint_tail}"
        except Exception:
            pass

        if pool_cnt > 0:
            if self._rolling_mode:
                if self._pending_tasks_count is not None:
                    init_open = min(pool_cnt, wsize, self._pending_tasks_count)
                    self.lbl_wave_preview.setText(
                        f"📊 {pool_name} 共 {pool_cnt} 个分身 · 待执行 {self._pending_tasks_count} 条 → "
                        f"最大同时在线 {wsize} 个（首批开 {init_open} 个，单窗完成即关、空位即补）{dock_warn}"
                    )
                else:
                    self.lbl_wave_preview.setText(
                        f"📊 {pool_name} 共 {pool_cnt} 个分身 → 最大同时在线 {wsize} 个浏览器（单窗独立滚动补位）{dock_warn}"
                    )
            elif self._pending_tasks_count is not None:
                eff_total = min(pool_cnt, self._pending_tasks_count)
                eff_waves = max(1, (eff_total + wsize - 1) // wsize) if eff_total > 0 else 0
                if eff_total > 0 and self._pending_tasks_count < wsize:
                    first_cnt = min(pool_cnt, self._pending_tasks_count)
                    self.lbl_wave_preview.setText(
                        f"📊 {pool_name} 共 {pool_cnt} 个分身 · 当前仅 {self._pending_tasks_count} 条待执行任务 → 本批按需仅开 {first_cnt} 个浏览器{dock_warn}"
                    )
                else:
                    self.lbl_wave_preview.setText(
                        f"📊 {pool_name} 共 {pool_cnt} 个分身 · 待执行 {self._pending_tasks_count} 条 → 每批 {wsize} 个，预计分 {eff_waves} 批依次执行{dock_warn}"
                    )
            else:
                waves = (pool_cnt + wsize - 1) // wsize
                self.lbl_wave_preview.setText(f"📊 {pool_name} 共 {pool_cnt} 个分身 → 每批 {wsize} 个，将分 {waves} 批依次执行{dock_warn}")
            self.lbl_wave_preview.setWordWrap(True)
            self.lbl_wave_preview.setStyleSheet(
                "font-size: 12px; font-weight: bold; color: #B45309; padding: 4px 2px;"
                if dock_warn else
                "font-size: 12px; font-weight: bold; color: #0F766E; padding: 4px 2px;"
            )
        else:
            self.lbl_wave_preview.setText(f"⚠️ {pool_name} 当前没有可用分身（请先在「🌐 浏览器管理」分配分组）")
            self.lbl_wave_preview.setStyleSheet("font-size: 12px; font-weight: bold; color: #B45309; padding: 4px 2px;")

    def values(self) -> dict:
        self.spin_wave_size.interpretText()
        self.spin_timeout.interpretText()
        if self.spin_max_consec_fails is not None:
            self.spin_max_consec_fails.interpretText()
        if self.spin_auto_retry_rounds is not None:
            self.spin_auto_retry_rounds.interpretText()
        if self.spin_max_points_per_account is not None:
            self.spin_max_points_per_account.interpretText()
        pool_key, only_checked = self._decode_pool_token(self.combo_pool.currentData())
        raw_scope = self.combo_scope.currentData()
        out = {
            "all_projects": bool(raw_scope) if not self._custom_scope_mode else (str(raw_scope or "") != "current_project"),
            "scope": str(raw_scope or "") if self._custom_scope_mode else ("all" if raw_scope else "current"),
            "group_name": str(pool_key),
            "only_checked": bool(only_checked),
            "wave_size": int(self.spin_wave_size.value()),
            "connect_timeout_sec": int(self.spin_timeout.value()),
            "auto_close_wave": bool(self.chk_auto_close.isChecked()),
            "save_only": bool(self.save_only),
        }
        if self.spin_max_consec_fails is not None:
            out["max_consecutive_fails"] = int(self.spin_max_consec_fails.value())
        if self.spin_auto_retry_rounds is not None:
            out["auto_retry_rounds"] = int(self.spin_auto_retry_rounds.value())
        if self.spin_max_points_per_account is not None:
            out["max_points_per_account"] = int(self.spin_max_points_per_account.value())
        if self.chk_allow_pro_fallback is not None:
            out["allow_pro_fallback"] = bool(self.chk_allow_pro_fallback.isChecked())
        return out


class RememberMuseIdentityDialog(QDialog):
    """「🪪 记Muse身份」弹窗：实时拉取在线 Muse 浏览器并记录全局唯一的 Muse 名称（强校验不可重名）。"""

    def __init__(
        self,
        model: BrowserManagerModel,
        plugin_server,
        recent_launches: list[tuple[str, float]] | None = None,
        checked_profile_ids: list[str] | None = None,
        selected_profile_ids: list[str] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.model = model
        self.plugin_server = plugin_server
        self.recent_launches = list(recent_launches or [])
        self.checked_profile_ids = list(checked_profile_ids or [])
        self.selected_profile_ids = list(selected_profile_ids or [])
        self._row_cids: list[str] = []
        self._row_keys: list[str] = []
        self._row_checks: list[QCheckBox] = []
        self._row_name_edits: list[QLineEdit] = []
        self._row_combos: list[QComboBox] = []
        self._row_clients: dict[str, dict] = {}
        self._row_checked_state: dict[str, bool] = {}
        self._row_name_draft: dict[str, str] = {}
        self._row_selected_pid: dict[str, str] = {}
        self._signals_connected = False
        self._sorted_profiles = sorted(
            self.model.profiles,
            key=lambda p: (
                str(p.get("browser_kind") or ""),
                natural_profile_sort_key(p.get("profile_dir") or p.get("display_name") or ""),
            ),
        )

        self.setWindowTitle("🪪 记住在线 Muse 浏览器唯一身份名称")
        self.setMinimumSize(880, 460)
        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        hint = QLabel(
            "使用说明：每个 Muse 浏览器分身必须绑定一个**全局唯一**的 Muse 名称（例如 Muse-01、Videostaff LD）。\n"
            "保存后，极速快派会自动把此名称写入任务指令与回执表格；软件可通过名称双向同步账号冷却，并支持在分镜表中一键打开对应浏览器！"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(
            "font-size: 12px; color: #312E81; background: #EEF2FF; padding: 8px; border-radius: 6px; border: 1px solid #C7D2FE;"
        )
        lay.addWidget(hint)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.lbl_status = QLabel("⏳ 正在同步在线 Muse 浏览器...")
        self.lbl_status.setStyleSheet("font-size: 11px; color: #4338CA; font-weight: bold;")
        bar.addWidget(self.lbl_status, 1)
        self.btn_poll_now = QPushButton("🔄 刷新在线 Muse")
        self.btn_poll_now.setStyleSheet(
            "background: #4F46E5; color: white; font-weight: bold; padding: 5px 12px; border-radius: 4px; border: none;"
        )
        self.btn_poll_now.clicked.connect(self.poll_and_refresh)
        bar.addWidget(self.btn_poll_now)
        lay.addLayout(bar)

        self.tbl_online = QTableWidget(0, 6)
        self.tbl_online.setHorizontalHeaderLabels([
            "选", "浏览器ID / 识别名", "当前页面", "唯一 Muse 名称 (必填不可重名)", "绑定分身 (可搜索)", "定位"
        ])
        self.tbl_online.verticalHeader().setVisible(False)
        self.tbl_online.verticalHeader().setDefaultSectionSize(36)
        hdr = self.tbl_online.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.tbl_online.setColumnWidth(0, 34)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.tbl_online.setColumnWidth(1, 155)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        self.tbl_online.setColumnWidth(3, 195)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.tbl_online.setColumnWidth(4, 215)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.tbl_online.setColumnWidth(5, 68)
        lay.addWidget(self.tbl_online, 1)

        bot = QHBoxLayout()
        bot.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        self.btn_save = QPushButton("✅ 保存 Muse 唯一身份")
        self.btn_save.setStyleSheet(
            "background: #4F46E5; color: white; font-weight: bold; padding: 6px 18px; border-radius: 5px; border: none;"
        )
        self.btn_save.clicked.connect(self._on_save_clicked)
        bot.addWidget(b_cancel)
        bot.addWidget(self.btn_save)
        lay.addLayout(bot)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(2000)
        self._poll_timer.timeout.connect(self.poll_and_refresh)
        self._sig_refresh_timer = QTimer(self)
        self._sig_refresh_timer.setSingleShot(True)
        self._sig_refresh_timer.setInterval(120)
        self._sig_refresh_timer.timeout.connect(self.refresh_rows)

        if self.plugin_server:
            for sig_name in ("client_connected_signal", "client_updated_signal", "client_disconnected_signal"):
                sig = getattr(self.plugin_server, sig_name, None)
                if sig is not None and hasattr(sig, "connect"):
                    try:
                        sig.connect(self._schedule_signal_refresh)
                        self._signals_connected = True
                    except Exception:
                        pass
        self.poll_and_refresh()
        self._poll_timer.start()

    def _schedule_signal_refresh(self, *_args):
        if not self._sig_refresh_timer.isActive():
            self._sig_refresh_timer.start()

    def _client_key(self, c: dict) -> str:
        iid = str(c.get("instance_id") or "").strip()
        return f"{iid}@muse" if iid else str(c.get("client_id") or "")

    def _make_profile_combo(self, selected_pid: str = "__NONE__") -> QComboBox:
        combo = QComboBox()
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        combo.addItem("（请选择绑定分身）", "__NONE__")
        sel_idx = 0
        for p in self._sorted_profiles:
            pid = str(p.get("id") or "")
            remark = str(p.get("remark") or "").strip()
            disp = str(p.get("display_name") or p.get("profile_dir") or "Default").strip()
            mn = str(p.get("muse_name") or "").strip()
            lbl = f"{remark or disp} [{p.get('profile_dir') or 'Default'}]"
            if mn:
                lbl += f" · {mn}"
            combo.addItem(lbl, pid)
            if pid == selected_pid:
                sel_idx = combo.count() - 1
        combo.setCurrentIndex(sel_idx)
        return combo

    def _suggest_muse_name(self, client: dict, prof: dict | None) -> str:
        if prof and str(prof.get("muse_name") or "").strip():
            return str(prof.get("muse_name") or "").strip()
        det = str(client.get("muse_detected_name") or client.get("email") or client.get("name") or "").strip()
        if det and det.lower() not in ("muse", "muse ai", "new thread", "新对话", "新旁聊", "chat", "home", "untitled"):
            return det
        if prof:
            for k in ("remark", "display_name", "profile_dir"):
                v = str(prof.get(k) or "").strip()
                if v:
                    return v
        return ""

    def _guess_profile(self, client: dict, used_pids: set[str], total_online: int) -> str:
        matched = self.model.match_client_to_profile(client)
        if matched and matched.get("id"):
            return str(matched["id"])
        pending_recent = []
        seen_r = set()
        for pid, _ts in self.recent_launches:
            if pid not in seen_r and pid not in used_pids and self.model.get_profile(pid):
                seen_r.add(pid)
                pending_recent.append(pid)
        if len(pending_recent) == 1:
            return pending_recent[0]
        if total_online == 1:
            sel_pool = []
            seen_s = set()
            for pid in list(self.selected_profile_ids) + list(self.checked_profile_ids):
                if pid not in seen_s and pid not in used_pids and self.model.get_profile(pid):
                    seen_s.add(pid)
                    sel_pool.append(pid)
            if len(sel_pool) == 1:
                return sel_pool[0]
        return "__NONE__"

    def _locate_client(self, cid: str):
        if self.plugin_server and hasattr(self.plugin_server, "send_rpc_action"):
            try:
                self.plugin_server.send_rpc_action(cid, "locate_browser", {})
            except Exception:
                pass

    def poll_and_refresh(self):
        if self.plugin_server and hasattr(self.plugin_server, "query_all_clients_points"):
            try:
                self.plugin_server.query_all_clients_points(platform="muse")
            except TypeError:
                try:
                    self.plugin_server.query_all_clients_points()
                except Exception:
                    pass
        self.refresh_rows()

    def _capture_drafts(self):
        for i, skey in enumerate(self._row_keys):
            if i < len(self._row_checks):
                self._row_checked_state[skey] = bool(self._row_checks[i].isChecked())
            if i < len(self._row_name_edits):
                self._row_name_draft[skey] = self._row_name_edits[i].text().strip()
            if i < len(self._row_combos):
                self._row_selected_pid[skey] = RememberOnlinePagesDialog._combo_selected_pid(self._row_combos[i])

    def refresh_rows(self):
        self._capture_drafts()
        clients = []
        if self.plugin_server:
            try:
                getter = getattr(self.plugin_server, "get_online_clients", None) or getattr(self.plugin_server, "get_all_clients", None)
                raw = list((getter(platform="muse") if getter else []) or [])
            except TypeError:
                raw = [c for c in (getter() or []) if str(c.get("platform") or "").lower() == "muse"]
            except Exception:
                raw = []
            clients = [c for c in raw if isinstance(c, dict) and not c.get("secondary_tab")]
        self.lbl_status.setText(
            f"🟢 当前检测到 {len(clients)} 个在线 Muse 浏览器主页面"
            if clients
            else "⚪ 暂无在线 Muse 浏览器（请先在浏览器管理中点击「✨ 开Muse」打开需要登记的窗口）"
        )
        new_cids = [str(c.get("client_id") or "") for c in clients]
        if new_cids == self._row_cids:
            for r, c in enumerate(clients):
                cid = str(c.get("client_id") or "")
                self._row_clients[cid] = c
                det = str(c.get("muse_detected_name") or c.get("email") or "").strip() or "-"
                self.tbl_online.item(r, 1).setText(f"{c.get('instance_id') or cid}\n{det}")
                url_txt = str(c.get("url") or "").strip() or "-"
                self.tbl_online.item(r, 2).setText(url_txt)
                self.tbl_online.item(r, 2).setToolTip(url_txt)
            return

        self.tbl_online.setRowCount(0)
        self._row_cids = []
        self._row_keys = []
        self._row_checks = []
        self._row_name_edits = []
        self._row_combos = []
        self._row_clients = {}
        used_pids: set[str] = set()

        for r, c in enumerate(clients):
            cid = str(c.get("client_id") or "")
            skey = self._client_key(c)
            self._row_clients[cid] = c
            self._row_cids.append(cid)
            self._row_keys.append(skey)
            self.tbl_online.insertRow(r)

            chk = QCheckBox()
            chk.setChecked(bool(self._row_checked_state.get(skey, True)))
            cw = QWidget()
            cl = QHBoxLayout(cw)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cl.addWidget(chk)
            self.tbl_online.setCellWidget(r, 0, cw)
            self._row_checks.append(chk)

            det = str(c.get("muse_detected_name") or c.get("email") or "").strip() or "-"
            self.tbl_online.setItem(r, 1, QTableWidgetItem(f"{c.get('instance_id') or cid}\n{det}"))

            url_txt = str(c.get("url") or "").strip() or "-"
            u_it = QTableWidgetItem(url_txt)
            u_it.setToolTip(url_txt)
            self.tbl_online.setItem(r, 2, u_it)

            prev_pid = self._row_selected_pid.get(skey, "")
            if prev_pid and prev_pid != "__NONE__" and self.model.get_profile(prev_pid):
                guess_pid = prev_pid
            else:
                guess_pid = self._guess_profile(c, used_pids, len(clients))
            if guess_pid != "__NONE__":
                used_pids.add(guess_pid)
            prof_obj = self.model.get_profile(guess_pid) if guess_pid != "__NONE__" else None

            edt_name = QLineEdit()
            edt_name.setPlaceholderText("如 Muse-01 / Videostaff LD")
            draft_val = self._row_name_draft.get(skey, "")
            edt_name.setText(draft_val if draft_val else self._suggest_muse_name(c, prof_obj))
            self.tbl_online.setCellWidget(r, 3, edt_name)
            self._row_name_edits.append(edt_name)

            combo = self._make_profile_combo(guess_pid)
            self.tbl_online.setCellWidget(r, 4, combo)
            self._row_combos.append(combo)

            b_loc = QPushButton("🔍 定位")
            b_loc.setStyleSheet("background: #3B82F6; color: white; font-weight: bold; padding: 3px 6px; border-radius: 4px; font-size: 11px; border: none;")
            b_loc.clicked.connect(lambda _chk=False, target_cid=cid: self._locate_client(target_cid))
            self.tbl_online.setCellWidget(r, 5, b_loc)

    def save_selected(self) -> tuple[bool, int, str]:
        """校验唯一性并保存勾选项。返回 (ok, saved_count, message)。"""
        pending: list[tuple[str, str, str, dict]] = []
        seen_names_lower: dict[str, str] = {}
        seen_pids: set[str] = set()
        for idx, cid in enumerate(self._row_cids):
            chk = self._row_checks[idx] if idx < len(self._row_checks) else None
            if chk and not chk.isChecked():
                continue
            edt = self._row_name_edits[idx] if idx < len(self._row_name_edits) else None
            combo = self._row_combos[idx] if idx < len(self._row_combos) else None
            name_val = re.sub(r"\s+", " ", (edt.text() if edt else "").strip())
            pid = RememberOnlinePagesDialog._combo_selected_pid(combo)
            if not pid or pid == "__NONE__":
                return False, 0, f"第 {idx + 1} 行尚未选择绑定的浏览器分身。"
            if not name_val:
                return False, 0, f"第 {idx + 1} 行的 Muse 唯一名称不能为空。"
            low = name_val.lower()
            if low in seen_names_lower:
                return False, 0, f"勾选项中存在重复的 Muse 名称「{name_val}」，请保证每个窗口唯一。"
            if pid in seen_pids:
                return False, 0, f"第 {idx + 1} 行重复选择了同一个浏览器分身。"
            dup = self.model.find_duplicate_muse_name(name_val, exclude_profile_id=pid)
            if dup is not None:
                dup_lbl = dup.get("remark") or dup.get("display_name") or dup.get("profile_dir") or dup.get("id")
                return False, 0, f"Muse 名称「{name_val}」已被其他分身「{dup_lbl}」占用，请更换唯一名称。"
            seen_names_lower[low] = pid
            seen_pids.add(pid)
            pending.append((cid, pid, name_val, self._row_clients.get(cid) or {}))

        if not pending:
            return False, 0, "请先勾选至少一个在线 Muse 浏览器。"

        saved = 0
        lines = []
        with self.model.batch_save():
            for _cid, pid, name_val, client in pending:
                if hasattr(self.model, "bind_client_to_profile"):
                    try:
                        self.model.bind_client_to_profile(pid, client, remember_url=False)
                    except Exception:
                        pass
                ok_set, res_msg = self.model.set_profile_muse_name(pid, name_val, save=False)
                if not ok_set:
                    return False, saved, res_msg
                prof = self.model.get_profile(pid) or {}
                lbl = prof.get("remark") or prof.get("display_name") or prof.get("profile_dir") or pid
                lines.append(f"• {lbl} → 🪪 {name_val}")
                saved += 1
        self.model.save()
        return True, saved, f"已保存 {saved} 个分身的 Muse 唯一身份：\n" + "\n".join(lines[:10])

    def _on_save_clicked(self):
        ok, saved, msg = self.save_selected()
        if not ok:
            QMessageBox.warning(self, "无法保存 Muse 身份", msg)
            return
        QMessageBox.information(self, "Muse 身份已保存", msg)
        self.accept()

    def done(self, result: int):
        self._poll_timer.stop()
        self._sig_refresh_timer.stop()
        if self._signals_connected and self.plugin_server:
            for sig_name in ("client_connected_signal", "client_updated_signal", "client_disconnected_signal"):
                sig = getattr(self.plugin_server, sig_name, None)
                if sig is not None and hasattr(sig, "disconnect"):
                    try:
                        sig.disconnect(self._schedule_signal_refresh)
                    except Exception:
                        pass
        super().done(result)


