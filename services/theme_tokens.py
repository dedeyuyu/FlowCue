# -*- coding: utf-8 -*-
"""
FlowCue Dual-Mode Design System Tokens (PyQt6 + QSS).

Pure visual & layout token registry inspired by Linear / Cursor / Warp:
- Dark Mode: Deep obsidian surfaces (#0A0C12 / #10131E), 1px hairline translucent borders,
  restrained cyan/indigo AI-MCP glow accents.
- Light Mode: Soft neutral alabaster canvas (#F6F7F9 / #F1F3F6), crisp white elevated cards,
  obsidian navigation pills & subtle soft-gray hairlines, high-contrast dark CLI terminal surfaces.

Zero business-logic side effects. Safe for offscreen / headless unit tests.
"""

from __future__ import annotations

from typing import Any, Mapping

SPACING: dict[str, int] = {
    "xs": 4,
    "sm": 8,
    "md": 12,
    "lg": 16,
    "xl": 24,
    "xxl": 32,
}

RADII: dict[str, int] = {
    "xs": 4,
    "sm": 6,
    "md": 8,
    "lg": 12,
    "xl": 16,
    "pill": 999,
}

TYPOGRAPHY: dict[str, Any] = {
    "font_sans": '"Segoe UI Variable", "Segoe UI", "Microsoft YaHei UI", "PingFang SC", sans-serif',
    "font_mono": '"Cascadia Code", "JetBrains Mono", "Consolas", monospace',
    "xs": 11,
    "sm": 12,
    "base": 13,
    "md": 14,
    "lg": 16,
    "xl": 20,
    "kpi": 26,
}

DARK_TOKENS: dict[str, str] = {
    # Canvas & Surfaces
    "bg_canvas": "#0A0C12",
    "bg_sidebar": "#0D1018",
    "bg_surface": "#10131E",
    "bg_card": "#151926",
    "bg_card_elevated": "#1B2032",
    "bg_input": "#0E111B",
    "bg_hover": "rgba(255, 255, 255, 0.06)",
    "bg_active": "rgba(99, 102, 241, 0.16)",
    "bg_terminal": "#090B10",
    "bg_glass": "rgba(21, 25, 38, 0.84)",
    "nav_active_bg": "rgba(79, 109, 245, 0.20)",
    "nav_active_fg": "#F3F5FA",
    # Borders & Hairlines
    "border_subtle": "rgba(255, 255, 255, 0.07)",
    "border_default": "rgba(255, 255, 255, 0.11)",
    "border_strong": "rgba(255, 255, 255, 0.18)",
    "border_focus": "#38BDF8",
    "border_ai": "rgba(99, 102, 241, 0.45)",
    "border_mcp": "rgba(34, 211, 238, 0.40)",
    # Typography Colors
    "text_primary": "#F3F5FA",
    "text_secondary": "#9BA4B8",
    "text_muted": "#667085",
    "text_inverse": "#0A0C12",
    "text_code": "#E2E8F0",
    # Primary & Brand Accents
    "accent_primary": "#4F6DF5",
    "accent_primary_hover": "#6380FF",
    "accent_primary_pressed": "#3D5AE0",
    "accent_primary_soft": "rgba(79, 109, 245, 0.16)",
    "accent_primary_fg": "#FFFFFF",
    # AI Indigo / Violet
    "accent_ai": "#6366F1",
    "accent_ai_hover": "#818CF8",
    "accent_ai_soft": "rgba(99, 102, 241, 0.16)",
    "accent_ai_fg": "#C7D2FE",
    # MCP Cyan / Teal
    "accent_mcp": "#06B6D4",
    "accent_mcp_hover": "#22D3EE",
    "accent_mcp_soft": "rgba(6, 182, 212, 0.15)",
    "accent_mcp_fg": "#67E8F9",
    # Semantic Status
    "status_success": "#10B981",
    "status_success_hover": "#34D399",
    "status_success_soft": "rgba(16, 185, 129, 0.15)",
    "status_success_fg": "#6EE7B7",
    "status_warning": "#F59E0B",
    "status_warning_hover": "#FBBF24",
    "status_warning_soft": "rgba(245, 158, 11, 0.16)",
    "status_warning_fg": "#FDE68A",
    "status_danger": "#EF4444",
    "status_danger_hover": "#F87171",
    "status_danger_soft": "rgba(239, 68, 68, 0.16)",
    "status_danger_fg": "#FCA5A5",
    "status_info": "#38BDF8",
    "status_info_hover": "#7DD3FC",
    "status_info_soft": "rgba(56, 189, 248, 0.15)",
    "status_info_fg": "#BAE6FD",
    # Qt DropShadow Metadata
    "shadow_card_color": "rgba(0, 0, 0, 140)",
    "shadow_card_blur": "18",
    "shadow_card_y": "6",
    "shadow_elevated_blur": "28",
}

LIGHT_TOKENS: dict[str, str] = {
    # Canvas & Surfaces
    "bg_canvas": "#F6F7F9",
    "bg_sidebar": "#F1F3F6",
    "bg_surface": "#F8F9FB",
    "bg_card": "#FFFFFF",
    "bg_card_elevated": "#FFFFFF",
    "bg_input": "#FFFFFF",
    "bg_hover": "rgba(15, 23, 42, 0.045)",
    "bg_active": "rgba(79, 70, 229, 0.10)",
    "bg_terminal": "#11141D",
    "bg_glass": "rgba(255, 255, 255, 0.90)",
    "nav_active_bg": "#181C25",
    "nav_active_fg": "#FFFFFF",
    # Borders & Hairlines
    "border_subtle": "#EAECEF",
    "border_default": "#DDE1E8",
    "border_strong": "#C5CBD6",
    "border_focus": "#4F46E5",
    "border_ai": "#C7D2FE",
    "border_mcp": "#99F6E4",
    # Typography Colors
    "text_primary": "#111827",
    "text_secondary": "#4B5563",
    "text_muted": "#8C95A6",
    "text_inverse": "#FFFFFF",
    "text_code": "#E2E8F0",
    # Primary & Brand Accents
    "accent_primary": "#4F46E5",
    "accent_primary_hover": "#4338CA",
    "accent_primary_pressed": "#3730A3",
    "accent_primary_soft": "rgba(79, 70, 229, 0.10)",
    "accent_primary_fg": "#FFFFFF",
    # AI Indigo / Violet
    "accent_ai": "#4F46E5",
    "accent_ai_hover": "#4338CA",
    "accent_ai_soft": "#EEF2FF",
    "accent_ai_fg": "#3730A3",
    # MCP Cyan / Teal
    "accent_mcp": "#0D9488",
    "accent_mcp_hover": "#0F766E",
    "accent_mcp_soft": "#F0FDFA",
    "accent_mcp_fg": "#115E59",
    # Semantic Status
    "status_success": "#059669",
    "status_success_hover": "#047857",
    "status_success_soft": "#ECFDF5",
    "status_success_fg": "#065F46",
    "status_warning": "#D97706",
    "status_warning_hover": "#B45309",
    "status_warning_soft": "#FFFBEB",
    "status_warning_fg": "#92400E",
    "status_danger": "#DC2626",
    "status_danger_hover": "#B91C1C",
    "status_danger_soft": "#FEF2F2",
    "status_danger_fg": "#991B1B",
    "status_info": "#0284C7",
    "status_info_hover": "#0369A1",
    "status_info_soft": "#F0F9FF",
    "status_info_fg": "#075985",
    # Qt DropShadow Metadata
    "shadow_card_color": "rgba(15, 23, 42, 18)",
    "shadow_card_blur": "14",
    "shadow_card_y": "3",
    "shadow_elevated_blur": "22",
}


def normalize_theme_mode(mode: str | None) -> str:
    """Normalize user/config theme mode string to 'dark' or 'light'."""
    return "dark" if str(mode or "").strip().lower() == "dark" else "light"


def get_tokens(mode: str | None = None) -> dict[str, str]:
    """Return a copy of the token map for the requested theme mode ('dark' or 'light')."""
    norm = normalize_theme_mode(mode)
    return dict(DARK_TOKENS if norm == "dark" else LIGHT_TOKENS)


def token(name: str, mode: str | None = None) -> str:
    """Look up a single design token by key for the specified (or light default) mode."""
    tmap = DARK_TOKENS if normalize_theme_mode(mode) == "dark" else LIGHT_TOKENS
    if name not in tmap:
        raise KeyError(f"Unknown design token: {name!r}")
    return tmap[name]


def build_component_qss(mode: str | None = None) -> str:
    """Generate unified QSS rules keyed on Qt dynamic properties (variant/size/surface/badge/role)."""
    t: Mapping[str, str] = get_tokens(mode)
    return f"""
/* === FlowCue Design System Components ({normalize_theme_mode(mode)}) === */

/* 1. Semantic Surfaces */
QFrame[surface="canvas"] {{
    background-color: {t["bg_canvas"]};
    border: none;
}}
QFrame[surface="sidebar"] {{
    background-color: {t["bg_sidebar"]};
    border-right: 1px solid {t["border_subtle"]};
}}
QFrame[surface="card"] {{
    background-color: {t["bg_card"]};
    border: 1px solid {t["border_default"]};
    border-radius: {RADII["lg"]}px;
}}
QFrame[surface="elevated"] {{
    background-color: {t["bg_card_elevated"]};
    border: 1px solid {t["border_strong"]};
    border-radius: {RADII["lg"]}px;
}}
QFrame[surface="glass"] {{
    background-color: {t["bg_glass"]};
    border: 1px solid {t["border_default"]};
    border-radius: {RADII["lg"]}px;
}}
QFrame[surface="action_hub"] {{
    background-color: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {RADII["md"]}px;
}}
QFrame[surface="terminal"] {{
    background-color: {t["bg_terminal"]};
    border: 1px solid {t["border_default"]};
    border-radius: {RADII["lg"]}px;
}}

/* 2. Semantic Button Hierarchy */
QPushButton[variant="primary"] {{
    background-color: {t["accent_primary"]};
    color: {t["accent_primary_fg"]};
    border: 1px solid {t["accent_primary"]};
    border-radius: {RADII["md"]}px;
    padding: 6px 14px;
    font-size: {TYPOGRAPHY["base"]}px;
    font-weight: 600;
}}
QPushButton[variant="primary"]:hover {{
    background-color: {t["accent_primary_hover"]};
    border-color: {t["accent_primary_hover"]};
}}
QPushButton[variant="primary"]:pressed {{
    background-color: {t["accent_primary_pressed"]};
}}
QPushButton[variant="primary"]:disabled {{
    background-color: {t["bg_hover"]};
    color: {t["text_muted"]};
    border-color: {t["border_subtle"]};
}}

QPushButton[variant="secondary"] {{
    background-color: {t["bg_card"]};
    color: {t["text_primary"]};
    border: 1px solid {t["border_default"]};
    border-radius: {RADII["md"]}px;
    padding: 6px 12px;
    font-size: {TYPOGRAPHY["base"]}px;
    font-weight: 500;
}}
QPushButton[variant="secondary"]:hover {{
    background-color: {t["bg_hover"]};
    border-color: {t["border_strong"]};
}}
QPushButton[variant="secondary"]:disabled {{
    color: {t["text_muted"]};
    border-color: {t["border_subtle"]};
}}

QPushButton[variant="ghost"] {{
    background-color: transparent;
    color: {t["text_secondary"]};
    border: 1px solid transparent;
    border-radius: {RADII["md"]}px;
    padding: 5px 10px;
    font-size: {TYPOGRAPHY["base"]}px;
    font-weight: 500;
}}
QPushButton[variant="ghost"]:hover {{
    background-color: {t["bg_hover"]};
    color: {t["text_primary"]};
}}
QPushButton[variant="ghost"]:checked {{
    background-color: {t["nav_active_bg"]};
    color: {t["nav_active_fg"]};
    font-weight: 600;
}}

QPushButton[variant="danger"] {{
    background-color: {t["status_danger_soft"]};
    color: {t["status_danger_fg"]};
    border: 1px solid {t["status_danger"]};
    border-radius: {RADII["md"]}px;
    padding: 6px 12px;
    font-size: {TYPOGRAPHY["base"]}px;
    font-weight: 600;
}}
QPushButton[variant="danger"]:hover {{
    background-color: {t["status_danger"]};
    color: {t["accent_primary_fg"]};
}}
QPushButton[variant="danger"]:disabled {{
    background-color: {t["bg_hover"]};
    color: {t["text_muted"]};
    border-color: {t["border_subtle"]};
}}

QPushButton[variant="ai"] {{
    background-color: {t["accent_ai_soft"]};
    color: {t["accent_ai_fg"]};
    border: 1px solid {t["border_ai"]};
    border-radius: {RADII["md"]}px;
    padding: 5px 12px;
    font-size: {TYPOGRAPHY["sm"]}px;
    font-weight: 600;
}}
QPushButton[variant="ai"]:hover {{
    background-color: {t["accent_ai"]};
    color: {t["accent_primary_fg"]};
}}

QPushButton[variant="mcp"] {{
    background-color: {t["accent_mcp_soft"]};
    color: {t["accent_mcp_fg"]};
    border: 1px solid {t["border_mcp"]};
    border-radius: {RADII["md"]}px;
    padding: 5px 12px;
    font-size: {TYPOGRAPHY["sm"]}px;
    font-weight: 600;
}}
QPushButton[variant="mcp"]:hover {{
    background-color: {t["accent_mcp"]};
    color: {t["accent_primary_fg"]};
}}

QPushButton[variant="success"] {{
    background-color: {t["status_success_soft"]};
    color: {t["status_success_fg"]};
    border: 1px solid {t["status_success"]};
    border-radius: {RADII["md"]}px;
    padding: 6px 12px;
    font-size: {TYPOGRAPHY["base"]}px;
    font-weight: 600;
}}
QPushButton[variant="success"]:hover {{
    background-color: {t["status_success"]};
    color: {t["accent_primary_fg"]};
}}

/* 3. Button Size Modifiers */
QPushButton[size="sm"] {{
    padding: 4px 10px;
    font-size: {TYPOGRAPHY["sm"]}px;
    border-radius: {RADII["sm"]}px;
}}
QPushButton[size="md"] {{
    padding: 6px 14px;
    font-size: {TYPOGRAPHY["base"]}px;
    border-radius: {RADII["md"]}px;
}}
QPushButton[size="lg"] {{
    padding: 8px 18px;
    font-size: {TYPOGRAPHY["md"]}px;
    border-radius: {RADII["md"]}px;
}}

/* 4. Status Badges & Semantic Labels */
QLabel[badge="online"], QLabel[badge="running"] {{
    background-color: {t["status_success_soft"]};
    color: {t["status_success_fg"]};
    border: 1px solid {t["status_success"]};
    border-radius: {RADII["sm"]}px;
    padding: 2px 8px;
    font-size: {TYPOGRAPHY["xs"]}px;
    font-weight: 600;
}}
QLabel[badge="idle"] {{
    background-color: {t["bg_hover"]};
    color: {t["text_secondary"]};
    border: 1px solid {t["border_default"]};
    border-radius: {RADII["sm"]}px;
    padding: 2px 8px;
    font-size: {TYPOGRAPHY["xs"]}px;
    font-weight: 600;
}}
QLabel[badge="warn"] {{
    background-color: {t["status_warning_soft"]};
    color: {t["status_warning_fg"]};
    border: 1px solid {t["status_warning"]};
    border-radius: {RADII["sm"]}px;
    padding: 2px 8px;
    font-size: {TYPOGRAPHY["xs"]}px;
    font-weight: 600;
}}
QLabel[badge="error"] {{
    background-color: {t["status_danger_soft"]};
    color: {t["status_danger_fg"]};
    border: 1px solid {t["status_danger"]};
    border-radius: {RADII["sm"]}px;
    padding: 2px 8px;
    font-size: {TYPOGRAPHY["xs"]}px;
    font-weight: 600;
}}
QLabel[badge="ai"] {{
    background-color: {t["accent_ai_soft"]};
    color: {t["accent_ai_fg"]};
    border: 1px solid {t["border_ai"]};
    border-radius: {RADII["sm"]}px;
    padding: 2px 8px;
    font-size: {TYPOGRAPHY["xs"]}px;
    font-weight: 600;
}}
QLabel[badge="mcp"] {{
    background-color: {t["accent_mcp_soft"]};
    color: {t["accent_mcp_fg"]};
    border: 1px solid {t["border_mcp"]};
    border-radius: {RADII["sm"]}px;
    padding: 2px 8px;
    font-size: {TYPOGRAPHY["xs"]}px;
    font-weight: 600;
}}

/* 5. Typography Roles */
QLabel[role="title"] {{
    color: {t["text_primary"]};
    font-size: {TYPOGRAPHY["xl"]}px;
    font-weight: 700;
}}
QLabel[role="subtitle"] {{
    color: {t["text_secondary"]};
    font-size: {TYPOGRAPHY["sm"]}px;
    font-weight: 500;
}}
QLabel[role="muted"] {{
    color: {t["text_muted"]};
    font-size: {TYPOGRAPHY["xs"]}px;
    font-weight: 400;
}}
QLabel[role="kpi"] {{
    color: {t["text_primary"]};
    font-size: {TYPOGRAPHY["kpi"]}px;
    font-weight: 700;
}}
QLabel[role="shortcut"] {{
    background-color: {t["bg_hover"]};
    color: {t["text_muted"]};
    border: 1px solid {t["border_default"]};
    border-radius: {RADII["xs"]}px;
    padding: 1px 5px;
    font-family: {TYPOGRAPHY["font_mono"]};
    font-size: {TYPOGRAPHY["xs"]}px;
}}

/* 6. Developer CLI / Stream Terminal Cards */
QPlainTextEdit[role="terminal"], QTextEdit[role="terminal"] {{
    background-color: {t["bg_terminal"]};
    color: {t["text_code"]};
    border: 1px solid {t["border_default"]};
    border-radius: {RADII["md"]}px;
    padding: {SPACING["sm"]}px;
    font-family: {TYPOGRAPHY["font_mono"]};
    font-size: {TYPOGRAPHY["sm"]}px;
    selection-background-color: {t["accent_primary_soft"]};
}}
"""


def apply_widget_role(
    widget: Any,
    *,
    variant: str | None = None,
    surface: str | None = None,
    badge: str | None = None,
    size: str | None = None,
    role: str | None = None,
) -> Any:
    """Assign semantic Qt dynamic properties and safely re-polish the widget without touching logic."""
    if widget is None:
        return widget
    prop_map = {
        "variant": variant,
        "surface": surface,
        "badge": badge,
        "size": size,
        "role": role,
    }
    changed = False
    for key, val in prop_map.items():
        if val is not None:
            widget.setProperty(key, val)
            changed = True
    if changed:
        try:
            style = widget.style()
            if style is not None:
                style.unpolish(widget)
                style.polish(widget)
        except Exception:
            pass
    return widget
