# -*- coding: utf-8 -*-
"""
全局亮色 / 暗色主题管理器 (ThemeManager)
======================================
解决 Windows 11 系统深色模式下 Qt6 原生 Palette 将文字设为纯白色 (#FFFFFF)，
而局部 QSS 将表格/下拉框/输入框背景设为白色 (white)，导致「白底白字完全看不见」及
部分容器背景变纯黑的问题；同时提供完整的「☀️ 亮色模式」与「🌙 暗色模式」一键切换。
"""
import re
from PyQt6.QtCore import QObject, QEvent, Qt
from PyQt6.QtGui import QPalette, QColor
from PyQt6.QtWidgets import QApplication, QWidget, QComboBox, QTableWidget, QListWidget

from services.theme_tokens import (
    RADII,
    SPACING,
    TYPOGRAPHY,
    build_component_qss,
    get_tokens,
    normalize_theme_mode,
)


class _ThemeEventFilter(QObject):
    """监听任意新建、显示或动态修改样式的 QWidget / QDialog / QMenu，自动适配其局部 QSS。

    性能说明：仅在暗色模式下安装（亮色模式下全局 QSS 已完整覆盖文字颜色，无需逐控件转换）；
    不再处理 Polish 事件，StyleChange 事件走快速缓存路径，apply_theme 批量刷新期间直接跳过。
    """

    def eventFilter(self, obj, event):
        if ThemeManager._bulk:
            return False
        try:
            etype = event.type()
            if etype == QEvent.Type.Show:
                if isinstance(obj, QWidget):
                    is_win = obj.isWindow()
                    if (
                        is_win
                        and obj.property("_theme_win_epoch") == ThemeManager._theme_epoch
                        and obj.property("_theme_win_mode") == ThemeManager._current_mode
                    ):
                        return False
                    ThemeManager.refresh_widget_style(obj, recursive=is_win, adapt_items=is_win)
                    if is_win:
                        obj.setProperty("_theme_win_epoch", ThemeManager._theme_epoch)
                        obj.setProperty("_theme_win_mode", ThemeManager._current_mode)
            elif etype == QEvent.Type.StyleChange:
                if isinstance(obj, QWidget):
                    ThemeManager.refresh_widget_style(obj, recursive=False)
        except Exception:
            pass
        return False


class ThemeManager:
    LIGHT = "light"
    DARK = "dark"

    _current_mode: str = "light"
    _theme_epoch: int = 0
    _event_filter: _ThemeEventFilter = None
    _filter_installed: bool = False
    _bulk: bool = False
    _refreshing_ids: set = set()
    _adapt_cache: dict = {}

    # ── 暗色模式下的颜色映射表 (Obsidian Slate) ──
    _BG_MAP_DARK = {
        "white": "#151926",
        "#ffffff": "#151926",
        "#fff": "#151926",
        "#fffdf9": "#151926",
        "#fff8f0": "#10131E",
        "#fafafa": "#10131E",
        "#f9fafb": "#10131E",
        "#f8fafc": "#10131E",
        "#f8f9fa": "#10131E",
        "#f6f7f9": "#0A0C12",
        "#f5f5f5": "#10131E",
        "#f1f5f9": "#1B2032",
        "#f1f3f6": "#0D1018",
        "#f5ebe6": "#0A0C12",
        "#faf6f0": "#0A0C12",
        "#ede0d4": "#1B2032",
        "#e6ccb2": "#252B3F",
        "#efebe9": "#1B2032",
        "#f3f4f6": "#1B2032",
        "#d7ccc8": "#262D42",
        "#e0d7d3": "#262D42",
        "#b0bec5": "#262D42",
        "#cbd5e1": "#262D42",
        "#e2e8f0": "#262D42",
        "#e5e7eb": "#262D42",
        "#bcaaa4": "#333D57",
        "#90a4ae": "#333D57",
        "#ffe0b2": "#2E2412",
        "#fff8e1": "#2E2412",
        "#fff3e0": "#2E2412",
        "#fef3c7": "#2E2412",
        "#fef9c3": "#362B14",
        "#ffecb3": "#362B14",
        "#fed7aa": "#362B14",
        "#ffedd5": "#362B14",
        "#ecfdf5": "#102A22",
        "#f0fdf4": "#102A22",
        "#dcfce7": "#102A22",
        "#d1fae5": "#102A22",
        "#d4edda": "#102A22",
        "#c8e6c9": "#102A22",
        "#fee2e2": "#31161C",
        "#fecaca": "#3E1B22",
        "#fef2f2": "#31161C",
        "#ffcdd2": "#31161C",
        "#e0e7ff": "#1A2142",
        "#eef2ff": "#1A2142",
        "#dbeafe": "#152342",
        "#eff6ff": "#152342",
        "#e0f2fe": "#12293D",
        "#e3f2fd": "#152342",
    }

    _BORDER_MAP_DARK = {
        "#d7ccc8": "#262D42",
        "#e6ccb2": "#262D42",
        "#d4a373": "#333D57",
        "#e0d7d3": "#262D42",
        "#efebe9": "#1E2436",
        "#cfd8dc": "#262D42",
        "#cbd5e1": "#262D42",
        "#dde1e8": "#262D42",
        "#eaecef": "#1E2436",
        "#e2e8f0": "#262D42",
        "#e5e7eb": "#262D42",
        "#d1d5db": "#262D42",
        "#f3f4f6": "#1E2436",
        "#f5f5f5": "#1E2436",
        "#bcaaa4": "#333D57",
        "#93c5fd": "#3B82F6",
        "#bfdbfe": "#2563EB",
        "#c7d2fe": "#4F46E5",
        "#a7f3d0": "#10B981",
        "#fcd34d": "#F59E0B",
    }

    _FG_MAP_DARK = {
        "#5d4037": "#F3F5FA",
        "#5c3d2e": "#F3F5FA",
        "#3e2723": "#F3F5FA",
        "#1f2937": "#F3F5FA",
        "#1e293b": "#F3F5FA",
        "#334155": "#F3F5FA",
        "#374151": "#F3F5FA",
        "#37474f": "#F3F5FA",
        "#111827": "#F3F5FA",
        "#333333": "#F3F5FA",
        "#333": "#F3F5FA",
        "#000000": "#F3F5FA",
        "black": "#F3F5FA",
        "#795548": "#9BA4B8",
        "#8d6e63": "#9BA4B8",
        "#7f4f24": "#FDE68A",
        "#78350f": "#FDE68A",
        "#475569": "#CBD5E1",
        "#4b5563": "#9BA4B8",
        "#6b7280": "#9BA4B8",
        "#64748b": "#9BA4B8",
        "#a1887f": "#9BA4B8",
        "#9ca3af": "#9BA4B8",
        "#8c95a6": "#667085",
        "#155724": "#6EE7B7",
        "#15803d": "#4ADE80",
        "#1b5e20": "#4ADE80",
        "#047857": "#34D399",
        "#065f46": "#6EE7B7",
        "#0f766e": "#2DD4BF",
        "#059669": "#34D399",
        "#2e7d32": "#4ADE80",
        "#0284c7": "#38BDF8",
        "#0369a1": "#38BDF8",
        "#0e7490": "#22D3EE",
        "#1e3a8a": "#93C5FD",
        "#1e40af": "#93C5FD",
        "#2563eb": "#60A5FA",
        "#312e81": "#C7D2FE",
        "#d97706": "#FBBF24",
        "#b45309": "#FBBF24",
        "#f57f17": "#FBBF24",
        "#e65100": "#FB923C",
        "#9a3412": "#FB923C",
        "#dc2626": "#F87171",
        "#c62828": "#F87171",
        "#b91c1c": "#F87171",
        "#991b1b": "#F87171",
        "#b71c1c": "#F87171",
        "#4338ca": "#818CF8",
        "#4f46e5": "#818CF8",
    }

    # ── 列表/表格单元格背景色在暗色模式下的高对比映射 (dark_bg, dark_fg) ──
    _ITEM_BG_DARK_PAIR = {
        "#a7f3d0": ("#14533C", "#A7F3D0"),
        "#bbf7d0": ("#14533C", "#A7F3D0"),
        "#dcfce7": ("#14533C", "#A7F3D0"),
        "#d1fae5": ("#102A22", "#6EE7B7"),
        "#d4edda": ("#102A22", "#6EE7B7"),
        "#ecfdf5": ("#102A22", "#6EE7B7"),
        "#f0fdf4": ("#102A22", "#6EE7B7"),
        "#c8e6c9": ("#102A22", "#6EE7B7"),
        "#fee2e2": ("#31161C", "#FCA5A5"),
        "#fef2f2": ("#31161C", "#FCA5A5"),
        "#ffcdd2": ("#31161C", "#FCA5A5"),
        "#fef3c7": ("#2E2412", "#FDE68A"),
        "#fef9c3": ("#2E2412", "#FDE68A"),
        "#fff8e1": ("#2E2412", "#FDE68A"),
        "#ffe0b2": ("#2E2412", "#FDE68A"),
        "#fff3e0": ("#2E2412", "#FDE68A"),
        "#ffecb3": ("#2E2412", "#FDE68A"),
        "#dbeafe": ("#152342", "#93C5FD"),
        "#eff6ff": ("#152342", "#93C5FD"),
        "#e0f2fe": ("#12293D", "#67E8F9"),
        "#e3f2fd": ("#152342", "#93C5FD"),
        "#e0e7ff": ("#1A2142", "#C7D2FE"),
        "#eef2ff": ("#1A2142", "#C7D2FE"),
        "#f3f4f6": ("#1B2032", "#CBD5E1"),
        "#f5f5f5": ("#1B2032", "#CBD5E1"),
        "#f8fafc": ("#151926", "#F3F5FA"),
        "#f1f5f9": ("#1B2032", "#F3F5FA"),
        "#ffffff": ("#151926", "#F3F5FA"),
        "white": ("#151926", "#F3F5FA"),
    }

    @classmethod
    def get_mode(cls) -> str:
        return cls._current_mode

    @classmethod
    def is_dark(cls) -> bool:
        return cls._current_mode == cls.DARK

    @classmethod
    def build_palette(cls, mode: str) -> QPalette:
        """构建完整 QPalette，由 Design Tokens 驱动，彻底阻止系统主题篡改文字颜色。"""
        norm = normalize_theme_mode(mode)
        t = get_tokens(norm)
        palette = QPalette()
        if norm == cls.DARK:
            c_window = QColor(t["bg_canvas"])
            c_window_text = QColor(t["text_primary"])
            c_base = QColor(t["bg_card"])
            c_alt_base = QColor(t["bg_surface"])
            c_text = QColor(t["text_primary"])
            c_button = QColor(t["bg_card_elevated"])
            c_button_text = QColor(t["text_primary"])
            c_bright_text = QColor("#FFFFFF")
            c_highlight = QColor(t["accent_primary"])
            c_highlight_text = QColor("#FFFFFF")
            c_tooltip_base = QColor(t["bg_card_elevated"])
            c_tooltip_text = QColor(t["text_primary"])
            c_placeholder = QColor(t["text_muted"])
            c_disabled_text = QColor(t["text_muted"])
            c_disabled_btn = QColor(t["bg_surface"])
            c_link = QColor(t["status_info"])
        else:
            c_window = QColor(t["bg_canvas"])
            c_window_text = QColor(t["text_primary"])
            c_base = QColor(t["bg_card"])
            c_alt_base = QColor(t["bg_surface"])
            c_text = QColor(t["text_primary"])
            c_button = QColor(t["bg_card"])
            c_button_text = QColor(t["text_primary"])
            c_bright_text = QColor("#FFFFFF")
            c_highlight = QColor(t["accent_ai_soft"])
            c_highlight_text = QColor(t["accent_ai_fg"])
            c_tooltip_base = QColor("#181C25")
            c_tooltip_text = QColor("#FFFFFF")
            c_placeholder = QColor(t["text_muted"])
            c_disabled_text = QColor(t["text_muted"])
            c_disabled_btn = QColor(t["bg_sidebar"])
            c_link = QColor(t["accent_primary"])

        for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
            palette.setColor(group, QPalette.ColorRole.Window, c_window)
            palette.setColor(group, QPalette.ColorRole.WindowText, c_window_text)
            palette.setColor(group, QPalette.ColorRole.Base, c_base)
            palette.setColor(group, QPalette.ColorRole.AlternateBase, c_alt_base)
            palette.setColor(group, QPalette.ColorRole.ToolTipBase, c_tooltip_base)
            palette.setColor(group, QPalette.ColorRole.ToolTipText, c_tooltip_text)
            palette.setColor(group, QPalette.ColorRole.PlaceholderText, c_placeholder)
            palette.setColor(group, QPalette.ColorRole.Text, c_text)
            palette.setColor(group, QPalette.ColorRole.Button, c_button)
            palette.setColor(group, QPalette.ColorRole.ButtonText, c_button_text)
            palette.setColor(group, QPalette.ColorRole.BrightText, c_bright_text)
            palette.setColor(group, QPalette.ColorRole.Highlight, c_highlight)
            palette.setColor(group, QPalette.ColorRole.HighlightedText, c_highlight_text)
            palette.setColor(group, QPalette.ColorRole.Link, c_link)

        # Disabled group
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Window, c_window)
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, c_disabled_text)
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base, c_alt_base)
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.AlternateBase, c_alt_base)
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, c_disabled_text)
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button, c_disabled_btn)
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, c_disabled_text)
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Highlight, c_highlight)
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.HighlightedText, c_disabled_text)
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.PlaceholderText, c_disabled_text)
        return palette

    @classmethod
    def get_global_stylesheet(cls, mode: str) -> str:
        """返回基于 Design Tokens 的全局 QSS，含 Dark/Light 语义组件样式。"""
        norm = normalize_theme_mode(mode)
        t = get_tokens(norm)
        sel_bg = t["accent_primary_soft"]
        sel_fg = t["text_primary"]
        sb_handle = "rgba(255, 255, 255, 0.16)" if norm == cls.DARK else "rgba(15, 23, 42, 0.18)"
        sb_handle_hover = "rgba(255, 255, 255, 0.28)" if norm == cls.DARK else "rgba(15, 23, 42, 0.32)"
        tt_bg = t["bg_card_elevated"] if norm == cls.DARK else "#181C25"
        tt_fg = t["text_primary"] if norm == cls.DARK else "#FFFFFF"
        tt_border = t["border_strong"] if norm == cls.DARK else "#181C25"

        base_qss = f"""
            QMainWindow, QDialog {{
                background-color: {t["bg_canvas"]};
                color: {t["text_primary"]};
                font-family: {TYPOGRAPHY["font_sans"]};
            }}
            QWidget {{
                color: {t["text_primary"]};
                font-family: {TYPOGRAPHY["font_sans"]};
            }}
            QScrollArea, QScrollArea > QWidget > QWidget {{
                background-color: transparent;
                color: {t["text_primary"]};
            }}
            QGroupBox {{
                background-color: {t["bg_card"]};
                color: {t["text_primary"]};
                border: 1px solid {t["border_default"]};
                border-radius: {RADII["lg"]}px;
                margin-top: 12px;
                padding: 16px 12px 12px 12px;
                font-weight: 600;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                subcontrol-position: top left;
                left: 12px;
                padding: 0 6px;
                color: {t["text_secondary"]};
                font-size: {TYPOGRAPHY["sm"]}px;
                font-weight: 600;
            }}
            QLabel {{
                color: {t["text_primary"]};
                background-color: transparent;
            }}
            QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox {{
                background-color: {t["bg_input"]};
                color: {t["text_primary"]};
                border: 1px solid {t["border_default"]};
                border-radius: {RADII["sm"]}px;
                padding: 5px 8px;
                selection-background-color: {sel_bg};
                selection-color: {sel_fg};
            }}
            QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
                border: 1px solid {t["border_focus"]};
            }}
            QComboBox {{
                combobox-popup: 0;
                background-color: {t["bg_input"]};
                color: {t["text_primary"]};
                border: 1px solid {t["border_default"]};
                border-radius: {RADII["sm"]}px;
                padding: 5px 8px;
            }}
            QComboBox:hover {{
                border: 1px solid {t["border_strong"]};
            }}
            QComboBox:focus {{
                border: 1px solid {t["border_focus"]};
            }}
            QComboBox:disabled {{
                background-color: {t["bg_surface"]};
                color: {t["text_muted"]};
            }}
            QComboBox QAbstractItemView {{
                background-color: {t["bg_card_elevated"]};
                color: {t["text_primary"]};
                border: 1px solid {t["border_default"]};
                selection-background-color: {sel_bg};
                selection-color: {sel_fg};
                outline: none;
            }}
            QComboBox QAbstractItemView::item {{
                color: {t["text_primary"]};
                background-color: {t["bg_card_elevated"]};
                padding: 5px 8px;
            }}
            QComboBox QAbstractItemView::item:selected,
            QComboBox QAbstractItemView::item:hover {{
                background-color: {sel_bg};
                color: {sel_fg};
            }}
            QTableWidget, QTableView {{
                background-color: {t["bg_card"]};
                alternate-background-color: {t["bg_surface"]};
                color: {t["text_primary"]};
                border: 1px solid {t["border_default"]};
                gridline-color: {t["border_subtle"]};
                selection-background-color: {sel_bg};
                selection-color: {sel_fg};
                border-radius: {RADII["md"]}px;
            }}
            QTableWidget::item, QTableView::item {{
                color: {t["text_primary"]};
            }}
            QTableWidget::item:selected, QTableView::item:selected {{
                background-color: {sel_bg};
                color: {sel_fg};
            }}
            QTableWidget QLineEdit, QTableView QLineEdit {{
                background-color: {t["bg_input"]};
                color: {t["text_primary"]};
                border: 1px solid {t["border_focus"]};
            }}
            QHeaderView::section {{
                background-color: {t["bg_surface"]};
                color: {t["text_secondary"]};
                padding: 6px 8px;
                font-size: {TYPOGRAPHY["sm"]}px;
                font-weight: 600;
                border: none;
                border-bottom: 1px solid {t["border_default"]};
                border-right: 1px solid {t["border_subtle"]};
            }}
            QTableCornerButton::section {{
                background-color: {t["bg_surface"]};
                border: none;
                border-bottom: 1px solid {t["border_default"]};
            }}
            QListWidget, QListView {{
                background-color: {t["bg_card"]};
                color: {t["text_primary"]};
                border: 1px solid {t["border_default"]};
                border-radius: {RADII["md"]}px;
            }}
            QListWidget::item {{
                color: {t["text_primary"]};
            }}
            QListWidget::item:hover {{
                background-color: {t["bg_hover"]};
                color: {t["text_primary"]};
            }}
            QListWidget::item:selected {{
                background-color: {sel_bg};
                color: {sel_fg};
                font-weight: 600;
            }}
            QTabWidget::pane {{
                border: 1px solid {t["border_default"]};
                background-color: {t["bg_surface"]};
                border-radius: {RADII["md"]}px;
            }}
            QTabBar::tab {{
                background-color: {t["bg_sidebar"]};
                color: {t["text_secondary"]};
                padding: 6px 14px;
                font-size: {TYPOGRAPHY["sm"]}px;
                font-weight: 600;
                border: 1px solid {t["border_subtle"]};
                border-bottom: none;
                border-top-left-radius: {RADII["sm"]}px;
                border-top-right-radius: {RADII["sm"]}px;
                margin-right: 3px;
            }}
            QTabBar::tab:selected {{
                background-color: {t["bg_card"]};
                color: {t["text_primary"]};
                border-color: {t["border_default"]};
                border-bottom: 2px solid {t["accent_primary"]};
            }}
            QTabBar::tab:hover {{
                background-color: {t["bg_hover"]};
                color: {t["text_primary"]};
            }}
            QCheckBox, QRadioButton {{
                color: {t["text_primary"]};
                spacing: 6px;
            }}
            QMenu {{
                background-color: {t["bg_card_elevated"]};
                color: {t["text_primary"]};
                border: 1px solid {t["border_default"]};
                border-radius: {RADII["md"]}px;
                padding: 4px;
            }}
            QMenu::item {{
                padding: 6px 20px 6px 12px;
                color: {t["text_primary"]};
                border-radius: {RADII["xs"]}px;
            }}
            QMenu::item:selected {{
                background-color: {sel_bg};
                color: {sel_fg};
            }}
            QMenu::separator {{
                height: 1px;
                background: {t["border_subtle"]};
                margin: 4px 8px;
            }}
            QToolTip {{
                background-color: {tt_bg};
                color: {tt_fg};
                border: 1px solid {tt_border};
                border-radius: {RADII["sm"]}px;
                padding: 4px 8px;
            }}
            QMessageBox, QInputDialog {{
                background-color: {t["bg_card"]};
                color: {t["text_primary"]};
            }}
            QMessageBox QLabel, QInputDialog QLabel {{
                color: {t["text_primary"]};
            }}
            QSplitter::handle {{
                background-color: {t["border_subtle"]};
            }}
            QSplitter::handle:hover {{
                background-color: {t["accent_primary"]};
            }}
            QScrollBar:vertical {{
                background: transparent;
                width: 8px;
                margin: 2px 1px;
            }}
            QScrollBar::handle:vertical {{
                background: {sb_handle};
                min-height: 24px;
                border-radius: 4px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {sb_handle_hover};
            }}
            QScrollBar:horizontal {{
                background: transparent;
                height: 8px;
                margin: 1px 2px;
            }}
            QScrollBar::handle:horizontal {{
                background: {sb_handle};
                min-width: 24px;
                border-radius: 4px;
            }}
            QScrollBar::handle:horizontal:hover {{
                background: {sb_handle_hover};
            }}
            QScrollBar::add-line, QScrollBar::sub-line {{
                width: 0px;
                height: 0px;
            }}
            QScrollBar::add-page, QScrollBar::sub-page {{
                background: transparent;
            }}
            QPushButton {{
                background-color: {t["bg_card"]};
                color: {t["text_primary"]};
                border: 1px solid {t["border_default"]};
                border-radius: {RADII["md"]}px;
                padding: 6px 14px;
                font-weight: 500;
            }}
            QPushButton:hover {{
                background-color: {t["bg_hover"]};
                border-color: {t["border_strong"]};
            }}
            QPushButton:pressed {{
                background-color: {t["bg_active"]};
            }}
            QPushButton:disabled {{
                background-color: {t["bg_surface"]};
                color: {t["text_muted"]};
                border-color: {t["border_subtle"]};
            }}
        """
        return base_qss + "\n" + build_component_qss(norm)

    @classmethod
    def adapt_qss(cls, orig_qss: str, mode: str) -> str:
        """
        将组件原本针对亮色模式编写的局部 QSS 转换为目标模式（亮色或暗色）的安全 QSS。
        - 亮色模式：补齐缺失的文字颜色声明，确保在任何系统主题下绝不出现白底白字。
        - 暗色模式：智能映射背景色、边框色、文字色、选中高亮色，同时保留彩色功能按钮。
        """
        if not orig_qss:
            return orig_qss

        cache_key = (orig_qss, mode)
        cached = cls._adapt_cache.get(cache_key)
        if cached is not None:
            return cached
        result = cls._adapt_qss_uncached(orig_qss, mode)
        if len(cls._adapt_cache) > 4000:
            cls._adapt_cache.clear()
        cls._adapt_cache[cache_key] = result
        return result

    @classmethod
    def _adapt_qss_uncached(cls, orig_qss: str, mode: str) -> str:
        if "/* FlowCue Tokenized */" in orig_qss:
            return orig_qss

        if mode == cls.LIGHT:
            prefix_light = []
            suffix_light = []
            if "QTableWidget" in orig_qss:
                prefix_light.append("QTableWidget, QTableWidget::item { color: #111827; }\n")
                suffix_light.append(
                    "\nQTableWidget QLineEdit { background-color: #FFFFFF; color: #111827; }"
                )
            if "QComboBox" in orig_qss:
                prefix_light.append("QComboBox { combobox-popup: 0; color: #111827; }\n")
                suffix_light.append(
                    "\nQComboBox { combobox-popup: 0; }"
                    "\nQComboBox QAbstractItemView, QComboBox QAbstractItemView::item { color: #111827; background-color: #FFFFFF; }"
                    "\nQComboBox QAbstractItemView::item:selected { background-color: #EEF2FF; color: #3730A3; }"
                )
            if "QSpinBox" in orig_qss:
                prefix_light.append("QSpinBox { color: #111827; }\n")
            if "QScrollArea" in orig_qss:
                suffix_light.append("\nQScrollArea > QWidget > QWidget { background-color: #F6F7F9; color: #111827; }")
            return "".join(prefix_light) + orig_qss + "".join(suffix_light)

        # ── Dark Mode 转换 ──
        qss = orig_qss

        # 1. 替换 background-color / background / border-bottom-color / alternate-background-color
        def _replace_bg(match):
            prop = match.group(1)
            val = match.group(2).strip()
            low = val.lower()
            mapped = cls._BG_MAP_DARK.get(low, val)
            return f"{prop}: {mapped}"

        qss = re.sub(
            r"((?:alternate-)?background(?:-color)?|border-bottom-color)\s*:\s*(#[0-9a-fA-F]{3,6}|white)\b",
            _replace_bg,
            qss,
            flags=re.IGNORECASE,
        )

        # 2. 替换 selection-background-color
        def _replace_sel_bg(match):
            val = match.group(1).strip().lower()
            return "selection-background-color: #1E2A4A" if val in cls._BG_MAP_DARK else match.group(0)

        qss = re.sub(
            r"selection-background-color\s*:\s*(#[0-9a-fA-F]{3,6}|white)\b",
            _replace_sel_bg,
            qss,
            flags=re.IGNORECASE,
        )

        # 3. 替换 selection-color
        qss = re.sub(
            r"selection-color\s*:\s*(#[0-9a-fA-F]{3,6}|black)\b",
            "selection-color: #F3F5FA",
            qss,
            flags=re.IGNORECASE,
        )

        # 4. 替换 border / gridline-color 中的浅色边框
        def _replace_border_color(match):
            prefix = match.group(1)
            color_val = match.group(2).strip()
            low = color_val.lower()
            mapped = cls._BORDER_MAP_DARK.get(low, color_val)
            return f"{prefix}{mapped}"

        qss = re.sub(
            r"((?:border(?:-(?:top|bottom|left|right))?(?:-color)?|gridline-color)\s*:\s*(?:\d+px\s+\w+\s+)?)(#[0-9a-fA-F]{3,6})\b",
            _replace_border_color,
            qss,
            flags=re.IGNORECASE,
        )

        # 5. 替换前景文字 color (排除 background-color, border-color, selection-color, gridline-color)
        def _replace_fg(match):
            val = match.group(1).strip()
            low = val.lower()
            mapped = cls._FG_MAP_DARK.get(low, val)
            return f"color: {mapped}"

        qss = re.sub(
            r"(?<![-\w])color\s*:\s*(#[0-9a-fA-F]{3,6}|black)\b",
            _replace_fg,
            qss,
            flags=re.IGNORECASE,
        )

        # 6. 为常见复合组件追加暗色兜底规则（基础色前置，子视图后置，保留特定组件高亮色）
        prefix_dark = []
        suffix_dark = []
        if "QTableWidget" in orig_qss:
            prefix_dark.append("QTableWidget, QTableWidget::item { color: #F3F5FA; }\n")
            suffix_dark.append(
                "\nQTableWidget::item:selected { background-color: #1E2A4A; color: #F3F5FA; }"
                "\nQTableWidget QLineEdit { background-color: #0E111B; color: #F3F5FA; border: 1px solid #38BDF8; }"
            )
        if "QComboBox" in orig_qss:
            prefix_dark.append("QComboBox { combobox-popup: 0; color: #F3F5FA; background-color: #0E111B; }\n")
            suffix_dark.append(
                "\nQComboBox { combobox-popup: 0; }"
                "\nQComboBox QAbstractItemView, QComboBox QAbstractItemView::item { color: #F3F5FA; background-color: #1B2032; }"
                "\nQComboBox QAbstractItemView::item:selected { background-color: #1E2A4A; color: #F3F5FA; }"
            )
        if "QSpinBox" in orig_qss:
            prefix_dark.append("QSpinBox { color: #F3F5FA; background-color: #0E111B; }\n")
        if "QScrollArea" in orig_qss:
            suffix_dark.append("\nQScrollArea > QWidget > QWidget { background-color: #0A0C12; color: #F3F5FA; }")

        return "".join(prefix_dark) + qss + "".join(suffix_dark)

    @classmethod
    def refresh_widget_style(cls, widget: QWidget, recursive: bool = True, adapt_items: bool = False):
        """刷新指定控件（及其子控件）的局部 QSS，使其匹配当前亮色/暗色主题。

        adapt_items=True 时同时转换表格/列表中已存在单元格的背景与文字颜色（仅在主题切换或窗口首次显示时使用）。
        """
        if widget is None:
            return
        wid = id(widget)
        if wid in cls._refreshing_ids:
            return
        try:
            if bool(widget.property("flowcue_lazy_placeholder")):
                return
        except Exception:
            pass
        cls._refreshing_ids.add(wid)
        try:
            if isinstance(widget, QComboBox):
                if widget.maxVisibleItems() > 12 or widget.maxVisibleItems() == 10:
                    widget.setMaxVisibleItems(12)
                view = widget.view()
                if view is not None:
                    view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

            if adapt_items and isinstance(widget, (QTableWidget, QListWidget)):
                cls.adapt_table_or_list_items(widget)

            cur_qss = widget.styleSheet()
            if cur_qss and "/* FlowCue Tokenized */" not in cur_qss:
                last_applied = widget.property("_last_applied_theme_qss")
                # 快速路径：主题未变且 QSS 未被业务代码修改，直接跳过（避免祖先 setStyleSheet 引发的大量重复转换）
                if (last_applied is not None and cur_qss == last_applied
                        and widget.property("_theme_mode") == cls._current_mode):
                    pass
                else:
                    orig_qss = widget.property("_orig_light_qss")
                    # 若业务代码刚刚设置了新的 QSS，更新原始 QSS 记录
                    if orig_qss is None or (last_applied is not None and cur_qss != last_applied):
                        orig_qss = cur_qss
                        widget.setProperty("_orig_light_qss", orig_qss)

                    adapted = cls.adapt_qss(orig_qss, cls._current_mode)
                    widget.setProperty("_last_applied_theme_qss", adapted)
                    widget.setProperty("_theme_mode", cls._current_mode)
                    if cur_qss != adapted:
                        widget.setStyleSheet(adapted)
        except Exception:
            pass
        finally:
            cls._refreshing_ids.discard(wid)

        if recursive:
            try:
                from PyQt6.QtWidgets import QTabWidget
                if isinstance(widget, QTabWidget):
                    tb = widget.tabBar()
                    if tb is not None:
                        cls.refresh_widget_style(tb, recursive=True, adapt_items=adapt_items)
                    cur_page = widget.currentWidget()
                    for idx in range(widget.count()):
                        page = widget.widget(idx)
                        if page is None:
                            continue
                        if page is cur_page:
                            page.setProperty("_pending_theme_mode", None)
                            cls.refresh_widget_style(page, recursive=True, adapt_items=adapt_items)
                        else:
                            page.setProperty("_pending_theme_mode", cls._current_mode)
                else:
                    for child in widget.children():
                        if isinstance(child, QWidget):
                            cls.refresh_widget_style(child, recursive=True, adapt_items=adapt_items)
            except Exception:
                pass

    @classmethod
    def apply_theme(cls, mode: str = "light", app: QApplication = None):
        """在 QApplication 上应用亮色或暗色主题，并实时刷新所有已打开的窗口与控件。"""
        mode = cls.DARK if str(mode).lower() == cls.DARK else cls.LIGHT
        mode_changed = (mode != cls._current_mode)
        cls._current_mode = mode

        if app is None:
            app = QApplication.instance()
        if app is None:
            return

        cls._theme_epoch += 1
        top_widgets = list(app.topLevelWidgets())
        frozen = []
        cls._bulk = True
        try:
            for tw in top_widgets:
                try:
                    if tw.isVisible() and tw.updatesEnabled():
                        tw.setUpdatesEnabled(False)
                        frozen.append(tw)
                except Exception:
                    pass

            # 1. 使用跨平台一致的 Fusion 引擎，彻底隔离 Windows 11 原生深色主题对文字颜色的强制覆盖
            #    （仅在尚未是 Fusion 时设置，避免每次切换主题都重建全部控件样式，耗时数秒）
            try:
                cur_style_name = ""
                try:
                    cur_style_name = (app.style().name() or "").lower()
                except Exception:
                    cur_style_name = ""
                if cur_style_name != "fusion":
                    app.setStyle("Fusion")
            except Exception:
                pass

            # 2. 同步 Qt 6.5+ ColorScheme 提示
            try:
                hints = app.styleHints()
                if hasattr(hints, "setColorScheme") and hasattr(Qt, "ColorScheme"):
                    scheme = Qt.ColorScheme.Dark if mode == cls.DARK else Qt.ColorScheme.Light
                    hints.setColorScheme(scheme)
            except Exception:
                pass

            # 3. 设置全局 Palette 与全局兜底 QSS
            app.setPalette(cls.build_palette(mode))
            app.setStyleSheet(cls.get_global_stylesheet(mode))

            # 4. 暗色模式安装全局事件过滤器（拦截后续打开的弹窗、下拉菜单等）；亮色模式无需逐控件转换，移除过滤器以消除开销
            if cls._event_filter is None:
                cls._event_filter = _ThemeEventFilter(app)
            if mode == cls.DARK and not cls._filter_installed:
                app.installEventFilter(cls._event_filter)
                cls._filter_installed = True
            elif mode == cls.LIGHT and cls._filter_installed:
                app.removeEventFilter(cls._event_filter)
                cls._filter_installed = False

            # 5. 遍历当前所有顶层窗口与子控件，实时转换局部 QSS（首次以亮色启动时无需遍历）
            if mode == cls.DARK or mode_changed:
                for top_widget in top_widgets:
                    cls.refresh_widget_style(top_widget, recursive=True, adapt_items=True)
        finally:
            cls._bulk = False
            for tw in frozen:
                try:
                    tw.setUpdatesEnabled(True)
                except Exception:
                    pass

    # ── 提供给业务代码的动态颜色辅助函数 ──
    @classmethod
    def get_default_item_fg(cls) -> QColor:
        """获取列表/表格默认文字颜色"""
        return QColor("#F3F5FA") if cls.is_dark() else QColor("#111827")

    @classmethod
    def get_copied_row_colors(cls) -> tuple[QColor, QColor]:
        """获取已完成/已复制行的 (背景色, 文字色)（高辨识度翠绿底色，清晰区分未完成白行）"""
        if cls.is_dark():
            return QColor("#14533C"), QColor("#A7F3D0")
        return QColor("#A7F3D0"), QColor("#064E3B")

    @classmethod
    def adapt_item_bg_fg(cls, bg_color, fg_color=None) -> tuple[QColor, QColor]:
        """将表格/列表单元格的亮色背景和前景自动转换为当前主题（亮色或暗色）下高对比度的 (bg_qcolor, fg_qcolor)。"""
        if isinstance(bg_color, QColor):
            bg_hex = bg_color.name().lower()
        else:
            bg_hex = str(bg_color or "").strip().lower()

        if isinstance(fg_color, QColor):
            fg_hex = fg_color.name().lower()
        elif fg_color:
            fg_hex = str(fg_color).strip().lower()
        else:
            fg_hex = ""

        if not cls.is_dark():
            out_bg = QColor(bg_hex) if bg_hex else QColor("#FFFFFF")
            out_fg = QColor(fg_hex) if fg_hex else QColor("#111827")
            return out_bg, out_fg

        # 暗色模式：防止出现浅色底框 + 白色文字看不见的问题
        if bg_hex in cls._ITEM_BG_DARK_PAIR:
            d_bg, d_fg = cls._ITEM_BG_DARK_PAIR[bg_hex]
            if fg_hex and fg_hex in cls._FG_MAP_DARK:
                d_fg = cls._FG_MAP_DARK[fg_hex]
            return QColor(d_bg), QColor(d_fg)

        c_bg = QColor(bg_hex) if bg_hex else QColor("#151926")
        if c_bg.isValid() and c_bg.lightness() > 125:
            # 任意未登记的浅色背景自动压暗至深色底框
            h, s, _l, a = c_bg.getHsl()
            c_bg.setHsl(h, min(s, 140), 34, a)

        if fg_hex:
            mapped_fg = cls._FG_MAP_DARK.get(fg_hex, fg_hex)
            c_fg = QColor(mapped_fg)
            if c_fg.isValid() and c_fg.lightness() < 130:
                c_fg = QColor("#F3F5FA")
        else:
            c_fg = QColor("#F3F5FA")

        return c_bg, c_fg

    @classmethod
    def adapt_table_or_list_items(cls, widget):
        """动态转换已存在于 QTableWidget / QListWidget 中的单元格背景色与文字色，切换亮暗模式立即生效。"""
        ROLE_ORIG_BG = int(Qt.ItemDataRole.UserRole) + 998
        ROLE_ORIG_FG = int(Qt.ItemDataRole.UserRole) + 999
        try:
            items = []
            if isinstance(widget, QTableWidget):
                for r in range(widget.rowCount()):
                    for c in range(widget.columnCount()):
                        it = widget.item(r, c)
                        if it is not None:
                            items.append(it)
            elif isinstance(widget, QListWidget):
                for i in range(widget.count()):
                    it = widget.item(i)
                    if it is not None:
                        items.append(it)

            for it in items:
                bg_role_val = it.data(Qt.ItemDataRole.BackgroundRole)
                fg_role_val = it.data(Qt.ItemDataRole.ForegroundRole)

                orig_bg = it.data(ROLE_ORIG_BG)
                orig_fg = it.data(ROLE_ORIG_FG)

                if bg_role_val is not None:
                    cur_bg_color = it.background().color()
                    if cur_bg_color.isValid():
                        if orig_bg is None or (not cls.is_dark() and cur_bg_color.lightness() > 125):
                            orig_bg = cur_bg_color.name().lower()
                            it.setData(ROLE_ORIG_BG, orig_bg)

                if fg_role_val is not None:
                    cur_fg_color = it.foreground().color()
                    if cur_fg_color.isValid():
                        if orig_fg is None:
                            orig_fg = cur_fg_color.name().lower()
                            it.setData(ROLE_ORIG_FG, orig_fg)

                if orig_bg:
                    new_bg, new_fg = cls.adapt_item_bg_fg(orig_bg, orig_fg)
                    it.setBackground(new_bg)
                    it.setForeground(new_fg)
                elif orig_fg:
                    if cls.is_dark():
                        mapped = cls._FG_MAP_DARK.get(orig_fg, orig_fg)
                        c_fg = QColor(mapped)
                        if c_fg.isValid() and c_fg.lightness() < 120:
                            c_fg = QColor("#F3F5FA")
                        it.setForeground(c_fg)
                    else:
                        it.setForeground(QColor(orig_fg))
        except Exception:
            pass
