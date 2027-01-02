# -*- coding: utf-8 -*-
"""
views/skill_pack_tab.py — FlowCue「📦 技能包」保密下载中心（Classic PyQt6）。

核心特性：
  - 页面最顶部永久置顶**超大醒目红框保密警告**（无论锁定还是解锁都可见）。
  - 与「使用教程」共享同一个进程内密码会话；解锁前不显示任何技能条目。
  - 支持单个技能「下载并安装到技能目录 / 保存 ZIP」，也支持「一键下载全部并解压 / 下载全部 ZIP」。
  - 下载、校验与 Zip Slip 防护解压全部在后台线程完成，不阻塞主界面。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from models.skill_pack_model import (
    SKILL_PACK_WARNING_TEXT,
    SKILL_PACK_WARNING_TITLE,
    SkillPackModel,
    get_default_install_dir,
)


def _is_dark() -> bool:
    try:
        from services.theme_manager import ThemeManager

        return bool(ThemeManager.is_dark())
    except Exception:
        return False


def _palette() -> dict[str, str]:
    if _is_dark():
        return {
            "bg": "#0F172A",
            "surface": "#1E293B",
            "surface_alt": "#162033",
            "border": "#334155",
            "border_hover": "#475569",
            "text": "#F1F5F9",
            "text_sec": "#94A3B8",
            "text_muted": "#64748B",
            "accent": "#3B82F6",
            "accent_hover": "#2563EB",
            "green_bg": "#064E3B",
            "green_fg": "#6EE7B7",
            "chip_bg": "#1E293B",
            "chip_active_bg": "#2563EB",
            "chip_active_fg": "#FFFFFF",
            "warn_bg": "#450A0A",
            "warn_bd": "#EF4444",
            "warn_title": "#FCA5A5",
            "warn_text": "#FECACA",
            "cat_story_bg": "#4C1D95",
            "cat_story_fg": "#C4B5FD",
            "cat_th_bg": "#1E3A8A",
            "cat_th_fg": "#93C5FD",
            "cat_tool_bg": "#064E3B",
            "cat_tool_fg": "#6EE7B7",
        }
    return {
        "bg": "#F8FAFC",
        "surface": "#FFFFFF",
        "surface_alt": "#F1F5F9",
        "border": "#E2E8F0",
        "border_hover": "#CBD5E1",
        "text": "#0F172A",
        "text_sec": "#475569",
        "text_muted": "#94A3B8",
        "accent": "#2563EB",
        "accent_hover": "#1D4ED8",
        "green_bg": "#ECFDF5",
        "green_fg": "#047857",
        "chip_bg": "#FFFFFF",
        "chip_active_bg": "#0F172A",
        "chip_active_fg": "#FFFFFF",
        "warn_bg": "#FEF2F2",
        "warn_bd": "#DC2626",
        "warn_title": "#DC2626",
        "warn_text": "#991B1B",
        "cat_story_bg": "#F5F3FF",
        "cat_story_fg": "#6D28D9",
        "cat_th_bg": "#EFF6FF",
        "cat_th_fg": "#1D4ED8",
        "cat_tool_bg": "#ECFDF5",
        "cat_tool_fg": "#047857",
    }


def _fmt_size(num_bytes: int) -> str:
    b = max(0, int(num_bytes or 0))
    if b < 1024:
        return f"{b} B"
    if b < 1024 * 1024:
        return f"{b / 1024:.1f} KB"
    return f"{b / (1024 * 1024):.2f} MB"


class _SkillPackWorker(QThread):
    finished_result = pyqtSignal(bool, str, object)

    def __init__(self, fn, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            ok, msg, payload = self._fn()
            self.finished_result.emit(bool(ok), str(msg or ""), payload)
        except Exception as exc:
            self.finished_result.emit(False, str(exc), None)


class SkillPackTabWidget(QWidget):
    """「📦 技能包」主视图：顶部超大保密警告 + 密码解锁 + 单个/全部下载与一键安装。"""

    def __init__(
        self,
        workspace_dir: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.workspace_dir = workspace_dir
        self.model = SkillPackModel()
        self._install_dir: Path = get_default_install_dir()
        self._active_category = ""
        self._cat_buttons: dict[str, QPushButton] = {}
        self._worker: _SkillPackWorker | None = None
        self._busy = False
        self._build_ui()
        self.reload()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)

        # ── 顶部永久置顶：超大醒目红框保密警告 ──
        self.warning_banner = QFrame()
        self.warning_banner.setObjectName("skillPackWarningBanner")
        warn_lay = QVBoxLayout(self.warning_banner)
        warn_lay.setContentsMargins(22, 18, 22, 18)
        warn_lay.setSpacing(8)

        self.lbl_warning_title = QLabel(SKILL_PACK_WARNING_TITLE)
        self.lbl_warning_title.setWordWrap(True)
        warn_lay.addWidget(self.lbl_warning_title)

        self.lbl_warning_text = QLabel(SKILL_PACK_WARNING_TEXT)
        self.lbl_warning_text.setWordWrap(True)
        self.lbl_warning_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        warn_lay.addWidget(self.lbl_warning_text)

        root.addWidget(self.warning_banner)

        # ── 标题与操作栏 ──
        top_bar = QHBoxLayout()
        top_bar.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.lbl_heading = QLabel("📦 团队技能包 · 加密下载中心")
        self.lbl_summary = QLabel("请输入访问密码解锁技能包")
        title_col.addWidget(self.lbl_heading)
        title_col.addWidget(self.lbl_summary)
        top_bar.addLayout(title_col, 1)

        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("🔍 搜索技能名称或说明…")
        self.ed_search.setClearButtonEnabled(True)
        self.ed_search.setFixedWidth(250)
        self.ed_search.textChanged.connect(self._render_list)
        top_bar.addWidget(self.ed_search)

        self.btn_refresh = QPushButton("🔄 刷新列表")
        self.btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh.setToolTip("重新拉取技能包目录并续签 2 小时有效下载链接")
        self.btn_refresh.clicked.connect(self._on_refresh_clicked)
        top_bar.addWidget(self.btn_refresh)

        root.addLayout(top_bar)

        # ── 密码解锁栏（与使用教程共享会话） ──
        self.lock_box = QFrame()
        self.lock_box.setObjectName("skillPackLockBox")
        lock_row = QHBoxLayout(self.lock_box)
        lock_row.setContentsMargins(12, 8, 12, 8)
        lock_row.setSpacing(8)
        self.lbl_lock = QLabel("🔒 技能包已受密码保护（与使用教程密码相同），请输入密码解锁后查看与下载")
        lock_row.addWidget(self.lbl_lock)
        self.ed_password = QLineEdit()
        self.ed_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_password.setPlaceholderText("输入访问密码")
        self.ed_password.setFixedWidth(220)
        self.ed_password.returnPressed.connect(self._on_unlock_clicked)
        lock_row.addWidget(self.ed_password)
        self.btn_unlock = QPushButton("🔓 解锁技能包")
        self.btn_unlock.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_unlock.clicked.connect(self._on_unlock_clicked)
        lock_row.addWidget(self.btn_unlock)
        self.lbl_hint = QLabel(f"💡 密码提示：{self.model.password_hint}")
        lock_row.addWidget(self.lbl_hint)
        lock_row.addStretch(1)
        self.btn_relock = QPushButton("🔒 重新锁定")
        self.btn_relock.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_relock.clicked.connect(self._on_relock_clicked)
        lock_row.addWidget(self.btn_relock)
        root.addWidget(self.lock_box)

        # ── 安装目录与「全部下载」栏（仅解锁后显示） ──
        self.toolbar_box = QFrame()
        self.toolbar_box.setObjectName("skillPackToolbar")
        tb_row = QHBoxLayout(self.toolbar_box)
        tb_row.setContentsMargins(12, 8, 12, 8)
        tb_row.setSpacing(8)

        self.lbl_install_dir = QLabel(f"📁 安装目录：{self._install_dir}")
        self.lbl_install_dir.setWordWrap(True)
        tb_row.addWidget(self.lbl_install_dir, 1)

        self.btn_change_dir = QPushButton("更改目录")
        self.btn_change_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_change_dir.clicked.connect(self._on_change_install_dir)
        tb_row.addWidget(self.btn_change_dir)

        self.btn_open_dir = QPushButton("打开目录")
        self.btn_open_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_dir.clicked.connect(self._on_open_install_dir)
        tb_row.addWidget(self.btn_open_dir)

        self.btn_download_all_install = QPushButton("⬇️ 一键下载全部并解压")
        self.btn_download_all_install.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_download_all_install.clicked.connect(self._on_install_all_clicked)
        tb_row.addWidget(self.btn_download_all_install)

        self.btn_download_all_zip = QPushButton("📦 下载全部 ZIP")
        self.btn_download_all_zip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_download_all_zip.clicked.connect(self._on_save_all_zip_clicked)
        tb_row.addWidget(self.btn_download_all_zip)

        root.addWidget(self.toolbar_box)

        # ── 分类筛选栏（仅解锁后显示） ──
        self.chip_bar_widget = QWidget()
        self.chip_bar = QHBoxLayout(self.chip_bar_widget)
        self.chip_bar.setContentsMargins(0, 0, 0, 0)
        self.chip_bar.setSpacing(6)
        root.addWidget(self.chip_bar_widget)

        # ── 状态栏 ──
        self.lbl_status = QLabel("")
        self.lbl_status.setVisible(False)
        root.addWidget(self.lbl_status)

        # ── 可滚动技能列表 ──
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_body = QWidget()
        self.list_layout = QVBoxLayout(self.scroll_body)
        self.list_layout.setContentsMargins(0, 4, 8, 24)
        self.list_layout.setSpacing(10)
        self.scroll.setWidget(self.scroll_body)
        root.addWidget(self.scroll, 1)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        # 若用户已在「使用教程」解锁，切过来自动拉取技能包目录
        if self.model.is_unlocked and not self.model.is_catalog_loaded and not self._busy:
            self._run_bg(
                "正在自动同步技能包目录…",
                lambda: (self.model.ensure_catalog_loaded(), self.model.last_error, None),
                on_done=lambda ok, msg, _p: (
                    self._set_status(msg if not ok else "", is_error=not ok),
                    self.reload(),
                ),
            )

    def _set_status(self, text: str, *, is_error: bool = False) -> None:
        t = str(text or "").strip()
        self.lbl_status.setVisible(bool(t))
        self.lbl_status.setText(t)
        pal = _palette()
        color = pal["warn_title"] if is_error else pal["accent"]
        self.lbl_status.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {color}; padding: 2px 4px;")

    def _run_bg(self, busy_text: str, fn, on_done) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self._busy = True
        self._set_status(busy_text)
        self._set_controls_enabled(False)
        worker = _SkillPackWorker(fn, self)

        def _finish(ok: bool, msg: str, payload: Any) -> None:
            self._busy = False
            self._set_controls_enabled(True)
            on_done(ok, msg, payload)

        worker.finished_result.connect(_finish)
        self._worker = worker
        worker.start()

    def _set_controls_enabled(self, enabled: bool) -> None:
        for btn in (
            self.btn_unlock,
            self.btn_refresh,
            self.btn_download_all_install,
            self.btn_download_all_zip,
            self.btn_change_dir,
        ):
            btn.setEnabled(enabled)

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
            elif item.layout() is not None:
                sub = item.layout()
                self._clear_layout(sub)
                sub.setParent(None)

    def _style_chrome(self, pal: dict[str, str]) -> None:
        # 超大醒目红框保密警告
        self.warning_banner.setStyleSheet(
            f"QFrame#skillPackWarningBanner {{"
            f"  background: {pal['warn_bg']};"
            f"  border: 3px solid {pal['warn_bd']};"
            f"  border-radius: 12px;"
            f"}}"
            f"QLabel {{ border: none; background: transparent; }}"
        )
        self.lbl_warning_title.setStyleSheet(
            f"font-size: 22px; font-weight: 800; color: {pal['warn_title']}; letter-spacing: 0.5px;"
        )
        self.lbl_warning_text.setStyleSheet(
            f"font-size: 18px; font-weight: 700; color: {pal['warn_text']}; line-height: 1.5;"
        )

        self.lbl_heading.setStyleSheet(f"font-size: 16px; font-weight: 700; color: {pal['text']};")
        self.lbl_summary.setStyleSheet(f"font-size: 12px; color: {pal['text_sec']};")
        self.btn_refresh.setStyleSheet(
            f"QPushButton {{ background: {pal['surface']}; color: {pal['text']}; "
            f"border: 1px solid {pal['border']}; border-radius: 6px; padding: 6px 12px; font-size: 12px; }}"
            f"QPushButton:hover {{ border-color: {pal['border_hover']}; }}"
        )
        self.lock_box.setStyleSheet(
            f"QFrame#skillPackLockBox {{ background: {pal['surface']}; border: 1px solid {pal['border']}; border-radius: 8px; }}"
            f"QLabel {{ color: {pal['text_sec']}; font-size: 12px; border: none; background: transparent; }}"
        )
        self.btn_unlock.setStyleSheet(
            f"QPushButton {{ background: {pal['accent']}; color: #FFFFFF; border: none; "
            f"border-radius: 6px; padding: 6px 14px; font-size: 12px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {pal['accent_hover']}; }}"
        )
        self.toolbar_box.setStyleSheet(
            f"QFrame#skillPackToolbar {{ background: {pal['surface']}; border: 1px solid {pal['border']}; border-radius: 8px; }}"
            f"QLabel {{ color: {pal['text_sec']}; font-size: 12px; border: none; background: transparent; }}"
        )
        for b in (self.btn_change_dir, self.btn_open_dir, self.btn_download_all_zip):
            b.setStyleSheet(
                f"QPushButton {{ background: {pal['surface_alt']}; color: {pal['text']}; "
                f"border: 1px solid {pal['border']}; border-radius: 6px; padding: 6px 12px; font-size: 12px; }}"
                f"QPushButton:hover {{ border-color: {pal['border_hover']}; }}"
            )
        self.btn_download_all_install.setStyleSheet(
            f"QPushButton {{ background: {pal['accent']}; color: #FFFFFF; border: none; "
            f"border-radius: 6px; padding: 6px 14px; font-size: 12px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {pal['accent_hover']}; }}"
        )

    def _rebuild_chips(self, categories: list[dict[str, Any]], pal: dict[str, str]) -> None:
        self._clear_layout(self.chip_bar)
        self._cat_buttons.clear()
        defs = [{"id": "", "label": "全部"}] + categories
        for cdef in defs:
            cid = str(cdef.get("id") or "")
            label = str(cdef.get("label") or cid or "全部")
            btn = QPushButton(label)
            btn.setCheckable(True)
            active = (cid == self._active_category)
            btn.setChecked(active)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background: {pal['chip_active_bg']}; color: {pal['chip_active_fg']}; "
                    f"border: 1px solid {pal['chip_active_bg']}; border-radius: 13px; "
                    f"padding: 4px 12px; font-size: 12px; font-weight: 600; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background: {pal['chip_bg']}; color: {pal['text_sec']}; "
                    f"border: 1px solid {pal['border']}; border-radius: 13px; "
                    f"padding: 4px 12px; font-size: 12px; }}"
                    f"QPushButton:hover {{ border-color: {pal['border_hover']}; color: {pal['text']}; }}"
                )
            btn.clicked.connect(lambda _c=False, k=cid: self.set_category(k))
            self._cat_buttons[cid] = btn
            self.chip_bar.addWidget(btn)
        self.chip_bar.addStretch(1)

    def set_category(self, category: str) -> None:
        self._active_category = str(category or "")
        self._render_list()

    def reload(self) -> None:
        self._render_list()

    def _category_badge_colors(self, cat: str, pal: dict[str, str]) -> tuple[str, str]:
        if cat == "story":
            return pal["cat_story_bg"], pal["cat_story_fg"]
        if cat == "talking_head":
            return pal["cat_th_bg"], pal["cat_th_fg"]
        return pal["cat_tool_bg"], pal["cat_tool_fg"]

    def _make_card(self, item: dict[str, Any], cat_labels: dict[str, str], pal: dict[str, str]) -> QFrame:
        card = QFrame()
        card.setObjectName("skillPackCard")
        card.setProperty("skill_id", item.get("id", ""))
        card.setStyleSheet(
            f"QFrame#skillPackCard {{ background: {pal['surface']}; "
            f"border: 1px solid {pal['border']}; border-radius: 10px; }}"
            f"QFrame#skillPackCard:hover {{ border-color: {pal['border_hover']}; }}"
        )
        row = QHBoxLayout(card)
        row.setContentsMargins(14, 12, 14, 12)
        row.setSpacing(12)

        mid = QVBoxLayout()
        mid.setSpacing(4)

        title_row = QHBoxLayout()
        title_row.setSpacing(6)
        lbl_title = QLabel(str(item.get("title") or item.get("folder_name") or ""))
        lbl_title.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {pal['text']}; border: none; background: transparent;")
        title_row.addWidget(lbl_title)

        cid = str(item.get("category") or "")
        if cid in cat_labels:
            bg, fg = self._category_badge_colors(cid, pal)
            chip = QLabel(cat_labels[cid])
            chip.setStyleSheet(
                f"background: {bg}; color: {fg}; border-radius: 9px; padding: 1px 8px; font-size: 11px; font-weight: 600;"
            )
            title_row.addWidget(chip)

        if item.get("installed"):
            inst_chip = QLabel("✅ 本地已安装")
            inst_chip.setStyleSheet(
                f"background: {pal['green_bg']}; color: {pal['green_fg']}; "
                f"border-radius: 9px; padding: 1px 8px; font-size: 11px; font-weight: 600;"
            )
            title_row.addWidget(inst_chip)

        meta = QLabel(f"{int(item.get('file_count') or 0)} 个文件 · {_fmt_size(int(item.get('zip_size_bytes') or 0))}")
        meta.setStyleSheet(f"font-size: 11px; color: {pal['text_muted']}; border: none; background: transparent;")
        title_row.addWidget(meta)
        title_row.addStretch(1)
        mid.addLayout(title_row)

        lbl_desc = QLabel(str(item.get("description") or "暂无简介说明"))
        lbl_desc.setWordWrap(True)
        lbl_desc.setStyleSheet(f"font-size: 12px; color: {pal['text_sec']}; border: none; background: transparent;")
        mid.addWidget(lbl_desc)
        row.addLayout(mid, 1)

        act = QHBoxLayout()
        act.setSpacing(6)
        btn_inst = QPushButton("⬇️ 下载并安装")
        btn_inst.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_inst.setStyleSheet(
            f"QPushButton {{ background: {pal['accent']}; color: #FFFFFF; border: none; "
            f"border-radius: 6px; padding: 6px 12px; font-size: 12px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {pal['accent_hover']}; }}"
        )
        btn_inst.clicked.connect(lambda _c=False, it=dict(item): self._on_install_single_clicked(it))
        act.addWidget(btn_inst)

        btn_zip = QPushButton("📦 保存 ZIP")
        btn_zip.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_zip.setStyleSheet(
            f"QPushButton {{ background: {pal['surface_alt']}; color: {pal['text']}; "
            f"border: 1px solid {pal['border']}; border-radius: 6px; padding: 6px 10px; font-size: 12px; }}"
            f"QPushButton:hover {{ border-color: {pal['border_hover']}; }}"
        )
        btn_zip.clicked.connect(lambda _c=False, it=dict(item): self._on_save_single_zip_clicked(it))
        act.addWidget(btn_zip)

        row.addLayout(act)
        return card

    def _render_list(self) -> None:
        pal = _palette()
        self._style_chrome(pal)
        snap = self.model.get_catalog_snapshot(
            category=self._active_category,
            query=self.ed_search.text().strip(),
            install_dir=self._install_dir,
        )
        unlocked = bool(snap["unlocked"])
        self.ed_password.setVisible(not unlocked)
        self.btn_unlock.setVisible(not unlocked)
        self.lbl_hint.setVisible(not unlocked)
        self.btn_relock.setVisible(unlocked)
        self.ed_search.setVisible(unlocked)
        self.toolbar_box.setVisible(unlocked)
        self.chip_bar_widget.setVisible(unlocked)
        self.lbl_install_dir.setText(f"📁 安装目录：{self._install_dir}")

        if unlocked:
            bundle_sz = _fmt_size(int(snap.get("bundle_size_bytes") or 0))
            self.lbl_lock.setText("🔓 已解锁（与使用教程共享本次会话 · 下载链接 2 小时内有效，关闭软件后需重新输入密码）")
            self.lbl_summary.setText(
                f"共 {snap['total_count']} 个技能包 · 全量合集 {bundle_sz} · 更新日期：{snap['updated_at'] or '-'}"
            )
            self.btn_download_all_install.setText(f"⬇️ 一键下载全部并解压 ({snap['total_count']} 个)")
            self.btn_download_all_zip.setText(f"📦 下载全部 ZIP ({bundle_sz})")
        else:
            self.lbl_lock.setText("🔒 技能包已受密码保护（与使用教程密码相同），请输入密码解锁后查看与下载")
            self.lbl_summary.setText("受密码保护 · 解锁后可单独下载任意技能或一键下载全部技能")

        self._clear_layout(self.list_layout)

        if not unlocked:
            locked_card = QFrame()
            locked_card.setObjectName("skillPackLockedState")
            locked_card.setStyleSheet(
                f"QFrame#skillPackLockedState {{ background: {pal['surface']}; border: 1px dashed {pal['border_hover']}; border-radius: 12px; }}"
            )
            lc_lay = QVBoxLayout(locked_card)
            lc_lay.setContentsMargins(24, 48, 24, 48)
            lc_lay.setSpacing(8)
            lbl_l1 = QLabel("🔒 请输入密码解锁技能包")
            lbl_l1.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_l1.setStyleSheet(f"font-size: 16px; font-weight: 700; color: {pal['text']}; border: none; background: transparent;")
            lbl_l2 = QLabel("解锁后可按需单独下载某个技能，或一键下载全部技能并自动解压到技能目录。")
            lbl_l2.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_l2.setStyleSheet(f"font-size: 13px; color: {pal['text_sec']}; border: none; background: transparent;")
            lc_lay.addWidget(lbl_l1)
            lc_lay.addWidget(lbl_l2)
            self.list_layout.addWidget(locked_card)
            self.list_layout.addStretch(1)
            return

        categories = list(snap.get("categories") or [])
        self._rebuild_chips(categories, pal)
        cat_labels = {str(c.get("id") or ""): str(c.get("label") or "") for c in categories}

        items = list(snap.get("items") or [])
        if not items:
            empty = QLabel("没有匹配的技能包，试试清空搜索词或切换分类。" if self.model.is_catalog_loaded else "正在等待云端目录加载，请点击「刷新列表」。")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet(f"color: {pal['text_muted']}; padding: 48px 0; font-size: 13px;")
            self.list_layout.addWidget(empty)
            self.list_layout.addStretch(1)
            return

        for it in items:
            self.list_layout.addWidget(self._make_card(it, cat_labels, pal))
        self.list_layout.addStretch(1)

    def _on_unlock_clicked(self) -> None:
        pwd = self.ed_password.text()
        self.ed_password.clear()
        if not pwd:
            return

        def _do():
            ok = self.model.unlock(pwd)
            return ok, self.model.last_error, None

        self._run_bg(
            "正在验证密码并拉取技能包目录…",
            _do,
            on_done=lambda ok, msg, _p: (
                self._set_status("" if ok else (msg or "访问密码不正确"), is_error=not ok),
                QMessageBox.warning(self, "无法解锁", f"{msg or '访问密码不正确'}\n密码提示：{self.model.password_hint}") if not ok else None,
                self.reload(),
            ),
        )

    def _on_refresh_clicked(self) -> None:
        if not self.model.is_unlocked:
            self.reload()
            return
        self._run_bg(
            "正在刷新技能包目录与下载链接…",
            lambda: (self.model.refresh_catalog(), self.model.last_error, None),
            on_done=lambda ok, msg, _p: (
                self._set_status("已刷新最新技能包目录与下载链接" if ok else (msg or "刷新失败"), is_error=not ok),
                self.reload(),
            ),
        )

    def _on_relock_clicked(self) -> None:
        self.model.lock()
        self._set_status("")
        self.reload()

    def _on_change_install_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择技能安装目录", str(self._install_dir))
        if chosen:
            self._install_dir = Path(chosen)
            self.reload()

    def _on_open_install_dir(self) -> None:
        self._install_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._install_dir)))

    def _on_install_single_clicked(self, item: dict[str, Any]) -> None:
        url = str(item.get("download_url") or "")
        title = str(item.get("title") or item.get("folder_name") or "技能")
        target = self._install_dir
        self._run_bg(
            f"正在下载并安装「{title}」…",
            lambda: (True, "", self.model.download_and_extract(url, target)),
            on_done=lambda ok, msg, payload: self._handle_install_done(ok, msg, payload, title),
        )

    def _on_install_all_clicked(self) -> None:
        b = self.model.get_bundle_info()
        url = b["download_url"]
        target = self._install_dir
        self._run_bg(
            "正在下载全部技能包并解压安装…",
            lambda: (True, "", self.model.download_and_extract(url, target)),
            on_done=lambda ok, msg, payload: self._handle_install_done(ok, msg, payload, "全部技能包"),
        )

    def _handle_install_done(self, ok: bool, msg: str, payload: Any, label: str) -> None:
        if not ok:
            self._set_status(f"安装失败：{msg}", is_error=True)
            QMessageBox.warning(self, "安装失败", f"{label} 安装失败：\n{msg}")
            return
        res = payload if isinstance(payload, dict) else {}
        fc = int(res.get("file_count") or 0)
        folders = res.get("folders") or []
        summary = f"已完成「{label}」安装：共 {len(folders)} 个技能 / {fc} 个文件 → {res.get('target_dir', '')}"
        self._set_status(summary, is_error=False)
        self.reload()
        QMessageBox.information(self, "安装完成", summary)

    def _on_save_single_zip_clicked(self, item: dict[str, Any]) -> None:
        url = str(item.get("download_url") or "")
        default_name = str(item.get("zip_filename") or f"{item.get('folder_name') or 'skill'}.zip")
        dest, _ = QFileDialog.getSaveFileName(self, "保存技能 ZIP", str(Path.home() / "Downloads" / default_name), "ZIP 压缩包 (*.zip)")
        if not dest:
            return
        self._run_bg(
            f"正在保存 {default_name}…",
            lambda: (True, "", str(self.model.download_zip_to_path(url, dest))),
            on_done=lambda ok, msg, p: (
                self._set_status(f"已保存：{p}" if ok else f"下载失败：{msg}", is_error=not ok),
                QMessageBox.information(self, "下载完成", f"技能包已保存至：\n{p}") if ok else QMessageBox.warning(self, "下载失败", msg),
            ),
        )

    def _on_save_all_zip_clicked(self) -> None:
        b = self.model.get_bundle_info()
        url = b["download_url"]
        default_name = b["filename"]
        dest, _ = QFileDialog.getSaveFileName(self, "保存全部技能包 ZIP", str(Path.home() / "Downloads" / default_name), "ZIP 压缩包 (*.zip)")
        if not dest:
            return
        self._run_bg(
            f"正在保存 {default_name}…",
            lambda: (True, "", str(self.model.download_zip_to_path(url, dest))),
            on_done=lambda ok, msg, p: (
                self._set_status(f"已保存：{p}" if ok else f"下载失败：{msg}", is_error=not ok),
                QMessageBox.information(self, "下载完成", f"全部技能包已保存至：\n{p}") if ok else QMessageBox.warning(self, "下载失败", msg),
            ),
        )
