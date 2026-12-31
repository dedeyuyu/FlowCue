# -*- coding: utf-8 -*-
"""Dialog displaying one-click copyable Muse collaboration & onboarding prompt templates."""
from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices, QGuiApplication
from PyQt6.QtWidgets import (
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from services.muse_prompt_templates import MUSE_PROMPT_TEMPLATES, render_muse_prompt
from services.muse_sheet_service import (
    DEFAULT_MUSE_SHEET_TAB,
    MUSE_SHEET_TEMPLATE_URL,
    extract_spreadsheet_id,
)


class MusePromptsDialog(QDialog):
    """One-click copyable prompt library for Muse onboarding, daily work, feedback & team lead patrol."""

    def __init__(self, config_manager=None, *, initial_key: str = "onboarding", parent=None):
        super().__init__(parent)
        self.cm = config_manager
        self.setWindowTitle("📋 Muse 表格协同 · 一键指令库")
        self.resize(860, 660)
        self.setMinimumSize(720, 520)

        self._editors: dict[str, QTextEdit] = {}
        self._copy_btns: dict[str, QPushButton] = {}
        self._build_ui(initial_key=initial_key)
        self._refresh_all_previews()

    def _build_ui(self, *, initial_key: str):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        banner = QFrame()
        banner.setStyleSheet(
            "QFrame { background: rgba(13, 148, 136, 0.09); border: 1px solid rgba(13, 148, 136, 0.30); border-radius: 6px; }"
        )
        b_lay = QVBoxLayout(banner)
        b_lay.setContentsMargins(10, 8, 10, 8)
        b_lay.setSpacing(2)
        lbl_title = QLabel("📋 开箱即用的一键指令（自动代入你在「统一设置 → 2.2 Muse 表格协同」填写的链接）")
        lbl_title.setStyleSheet("font-size: 13px; font-weight: bold; color: #0F766E; border: none; background: transparent;")
        lbl_sub = QLabel(
            "新 Muse 账号首次加入发「🆕 新员工入职培训」；通过授权并定岗后发「🎬 日常领单执行」；"
            "安排副组长巡逻改派发「🛡️ 副组长巡逻与改派」；遇问题引导「💬 反馈板留言」；日常总控发「🧑‍✈️ 组长巡检与管理」给 Antigravity。"
        )
        lbl_sub.setWordWrap(True)
        lbl_sub.setStyleSheet("font-size: 11px; color: #334155; border: none; background: transparent;")
        b_lay.addWidget(lbl_title)
        b_lay.addWidget(lbl_sub)
        root.addWidget(banner)

        # Quick live-substitution variables
        form_frame = QFrame()
        form_frame.setStyleSheet(
            "QFrame { background: rgba(148, 163, 184, 0.08); border: 1px solid rgba(148, 163, 184, 0.25); border-radius: 6px; }"
        )
        form = QFormLayout(form_frame)
        form.setContentsMargins(10, 8, 10, 8)
        form.setSpacing(6)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        init_sheet = str(getattr(self.cm, "muse_sheet_url", "") or "").strip() if self.cm else ""
        init_tab = str(getattr(self.cm, "muse_sheet_tab", DEFAULT_MUSE_SHEET_TAB) or DEFAULT_MUSE_SHEET_TAB).strip() if self.cm else DEFAULT_MUSE_SHEET_TAB
        init_ref = str(getattr(self.cm, "muse_drive_root_url", "") or "").strip() if self.cm else ""

        row1 = QHBoxLayout()
        self.edt_sheet_url = QLineEdit(init_sheet)
        self.edt_sheet_url.setPlaceholderText("自动读取统一设置；也可在此临时粘贴你的 Google 表格链接或 ID")
        self.edt_sheet_url.textChanged.connect(self._refresh_all_previews)
        row1.addWidget(self.edt_sheet_url, stretch=3)
        lbl_tab = QLabel("任务分页：")
        lbl_tab.setStyleSheet("border: none; background: transparent;")
        row1.addWidget(lbl_tab)
        self.edt_sheet_tab = QLineEdit(init_tab)
        self.edt_sheet_tab.setMaximumWidth(140)
        self.edt_sheet_tab.textChanged.connect(self._refresh_all_previews)
        row1.addWidget(self.edt_sheet_tab)
        form.addRow("协同表格：", row1)

        self.edt_output_dir = QLineEdit()
        self.edt_output_dir.setPlaceholderText("可选：粘贴共享只读的成品上传云端父目录链接（留空则提示组员看「总控看板」B12）")
        self.edt_output_dir.textChanged.connect(self._refresh_all_previews)
        form.addRow("成品上传目录：", self.edt_output_dir)

        row3 = QHBoxLayout()
        self.edt_member_name = QLineEdit()
        self.edt_member_name.setPlaceholderText("可选：指定本次新员工/组员名称（留空则由对方自行命名，如 Muse-01）")
        self.edt_member_name.textChanged.connect(self._refresh_all_previews)
        row3.addWidget(self.edt_member_name, stretch=2)
        lbl_patrol = QLabel("巡检间隔：")
        lbl_patrol.setStyleSheet("border: none; background: transparent;")
        row3.addWidget(lbl_patrol)
        self.spn_patrol = QSpinBox()
        self.spn_patrol.setRange(10, 180)
        self.spn_patrol.setValue(30)
        self.spn_patrol.setSuffix(" 分钟")
        self.spn_patrol.valueChanged.connect(self._refresh_all_previews)
        row3.addWidget(self.spn_patrol)
        form.addRow("接收对象/巡检：", row3)

        self._ref_drive_url = init_ref
        root.addWidget(form_frame)

        # Prompt tabs
        self.tabs = QTabWidget()
        sel_idx = 0
        for idx, tpl in enumerate(MUSE_PROMPT_TEMPLATES):
            page = QWidget()
            p_lay = QVBoxLayout(page)
            p_lay.setContentsMargins(8, 8, 8, 8)
            p_lay.setSpacing(6)

            top_row = QHBoxLayout()
            lbl_info = QLabel(f"<b>[{tpl.badge}]</b> 适用对象：{tpl.audience} — {tpl.summary}")
            lbl_info.setWordWrap(True)
            lbl_info.setStyleSheet("font-size: 11px; color: #475569;")
            top_row.addWidget(lbl_info, stretch=1)

            btn_copy = QPushButton("📋 一键复制本指令")
            btn_copy.setStyleSheet(
                "QPushButton { background: #7C3AED; color: white; font-weight: bold; padding: 5px 12px; border-radius: 5px; }"
                "QPushButton:hover { background: #6D28D9; }"
            )
            btn_copy.clicked.connect(lambda _c=False, k=tpl.key: self._copy_template(k))
            top_row.addWidget(btn_copy)
            p_lay.addLayout(top_row)

            editor = QTextEdit()
            editor.setReadOnly(True)
            editor.setStyleSheet("font-size: 12px; line-height: 1.45;")
            p_lay.addWidget(editor, stretch=1)

            self._editors[tpl.key] = editor
            self._copy_btns[tpl.key] = btn_copy
            self.tabs.addTab(page, tpl.title)
            if tpl.key == initial_key:
                sel_idx = idx
        self.tabs.setCurrentIndex(sel_idx)
        root.addWidget(self.tabs, stretch=1)

        # Bottom bar
        foot = QHBoxLayout()
        btn_open_tpl = QPushButton("🌐 打开官方空白模板表格")
        btn_open_tpl.setToolTip("包含 总控看板 / 重要通知 / 故事视频 / 人员表 / 反馈板 / 业务学习打卡 / 授权与测试 / 规则说明 / 故事视频规则 / 使用说明 共 10 张分页")
        btn_open_tpl.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(MUSE_SHEET_TEMPLATE_URL)))
        foot.addWidget(btn_open_tpl)

        btn_open_mine = QPushButton("📊 打开我当前的表格")
        btn_open_mine.clicked.connect(self._open_current_sheet)
        foot.addWidget(btn_open_mine)

        foot.addStretch(1)
        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("font-size: 11px; color: #059669;")
        foot.addWidget(self.lbl_status)

        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_close)
        root.addLayout(foot)

    def _refresh_all_previews(self):
        sheet_url = self.edt_sheet_url.text().strip()
        sheet_tab = self.edt_sheet_tab.text().strip() or DEFAULT_MUSE_SHEET_TAB
        output_dir = self.edt_output_dir.text().strip()
        member_name = self.edt_member_name.text().strip()
        patrol = int(self.spn_patrol.value())
        for tpl in MUSE_PROMPT_TEMPLATES:
            rendered = render_muse_prompt(
                tpl.key,
                sheet_url=sheet_url,
                sheet_tab=sheet_tab,
                ref_drive_url=self._ref_drive_url,
                output_drive_url=output_dir,
                member_name=member_name,
                patrol_minutes=patrol,
            )
            self._editors[tpl.key].setPlainText(rendered)

    def _copy_template(self, key: str):
        editor = self._editors.get(key)
        if not editor:
            return
        text = editor.toPlainText()
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        btn = self._copy_btns.get(key)
        if btn is not None:
            btn.setText("✅ 已复制到剪贴板")
            def _restore(b=btn):
                try:
                    b.setText("📋 一键复制本指令")
                except RuntimeError:
                    pass
            QTimer.singleShot(1800, _restore)
        tpl = next((t for t in MUSE_PROMPT_TEMPLATES if t.key == key), None)
        warn = "" if extract_spreadsheet_id(self.edt_sheet_url.text()) else "（提示：尚未填你自己的表格链接，复制内容保留了占位符）"
        self.lbl_status.setText(f"✅ 已复制「{tpl.title if tpl else key}」共 {len(text)} 字{warn}")

    def _open_current_sheet(self):
        sid = extract_spreadsheet_id(self.edt_sheet_url.text())
        if not sid:
            QMessageBox.information(self, "未填写表格链接", "请先在上方（或「统一设置 → 2.2 Muse 表格协同」）填入你自己的 Google 表格链接。")
            return
        QDesktopServices.openUrl(QUrl(f"https://docs.google.com/spreadsheets/d/{sid}/edit"))
