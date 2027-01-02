# -*- coding: utf-8 -*-
"""
FlowCue Monochrome Linear SVG Icon System (PyQt6 + QtSvg).

Provides crisp, scalable Lucide/Linear-style 24x24 linear vector icons
rendered via PyQt6.QtSvg.QSvgRenderer at 2x HiDPI with color token lookup.
"""

from __future__ import annotations

import re
from functools import lru_cache

from PyQt6.QtCore import QByteArray, QRectF, Qt
from PyQt6.QtGui import QIcon, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer

from services.theme_tokens import normalize_theme_mode, token

ICON_PATHS: dict[str, str] = {
    "folder_kanban": (
        '<path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9'
        'A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>'
        '<path d="M8 10v4"/><path d="M12 10v2"/><path d="M16 10v6"/>'
    ),
    "rocket": (
        '<path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91'
        'a2.18 2.18 0 0 0-2.91-.09Z"/>'
        '<path d="m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11'
        'a22.35 22.35 0 0 1-4 2Z"/>'
        '<path d="M9 12H4s.55-3.03 2-4c1.62-1.08 5 0 5 0"/>'
        '<path d="M12 15v5s3.03-.55 4-2c1.08-1.62 0-5 0-5"/>'
    ),
    "globe": (
        '<circle cx="12" cy="12" r="9"/>'
        '<path d="M3.6 9h16.8"/><path d="M3.6 15h16.8"/>'
        '<path d="M12 3a14 14 0 0 0 0 18"/><path d="M12 3a14 14 0 0 1 0 18"/>'
    ),
    "bot": (
        '<path d="M12 8V4H8"/>'
        '<rect width="16" height="12" x="4" y="8" rx="2"/>'
        '<path d="M2 14h2"/><path d="M20 14h2"/>'
        '<path d="M15 13v2"/><path d="M9 13v2"/>'
    ),
    "clapperboard": (
        '<path d="M20.2 6 3 11l-.9-2.4c-.3-1.1.3-2.2 1.3-2.5l13.5-4c1.1-.3 2.2.3 2.5 1.3Z"/>'
        '<path d="m6.2 5.3 3.1 3.9"/><path d="m12.4 3.4 3.1 4"/>'
        '<path d="M3 11h18v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>'
    ),
    "image_spark": (
        '<rect width="16" height="16" x="3" y="5" rx="2"/>'
        '<circle cx="8.5" cy="10.5" r="1.5"/>'
        '<path d="m19 15-4.2-4.2a2 2 0 0 0-2.8 0L5 18"/>'
        '<path d="M19 3v4"/><path d="M17 5h4"/>'
    ),
    "cloud_gpu": (
        '<path d="M17.5 19H9a6 6 0 1 1 1.7-11.75A5 5 0 0 1 20 10.5a4.5 4.5 0 0 1-2.5 8.5Z"/>'
        '<path d="M13 11l-2 3h3l-2 3"/>'
    ),
    "eye": (
        '<path d="M2.5 12s3.5-7 9.5-7 9.5 7 9.5 7-3.5 7-9.5 7-9.5-7-9.5-7Z"/>'
        '<circle cx="12" cy="12" r="3"/>'
    ),
    "film": (
        '<rect width="18" height="18" x="3" y="3" rx="2"/>'
        '<path d="M7 3v18"/><path d="M17 3v18"/>'
        '<path d="M3 12h18"/><path d="M3 7.5h4"/><path d="M3 16.5h4"/>'
        '<path d="M17 7.5h4"/><path d="M17 16.5h4"/>'
    ),
    "book_open": (
        '<path d="M2 4h6a4 4 0 0 1 4 4v12a3 3 0 0 0-3-3H2Z"/>'
        '<path d="M22 4h-6a4 4 0 0 0-4 4v12a3 3 0 0 1 3-3h7Z"/>'
    ),
    "music": (
        '<path d="M9 18V5l12-2v13"/>'
        '<circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>'
    ),
    "settings": (
        '<path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08'
        'a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74'
        'l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25'
        'a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25'
        'a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08'
        'a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38'
        'a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2Z"/>'
        '<circle cx="12" cy="12" r="3"/>'
    ),
    "palette": (
        '<path d="M12 21a9 9 0 1 1 0-18c4.97 0 9 3.58 9 8 0 2.2-1.3 3.5-3.2 3.5h-1.6'
        'a1.8 1.8 0 0 0-1.6 2.6c.4.8.2 1.9-.6 2.5-.6.4-1.3.4-2 .4Z"/>'
        '<circle cx="7.5" cy="10.5" r="1"/><circle cx="10.5" cy="7.5" r="1"/>'
        '<circle cx="15" cy="8.5" r="1"/>'
    ),
    "plug_mcp": (
        '<path d="M12 22v-5"/><path d="M9 8V2"/><path d="M15 8V2"/>'
        '<path d="M18 8v5a6 6 0 0 1-12 0V8Z"/>'
    ),
    "cpu_ai": (
        '<rect width="14" height="14" x="5" y="5" rx="2"/>'
        '<rect width="6" height="6" x="9" y="9" rx="1"/>'
        '<path d="M9 2v3"/><path d="M15 2v3"/><path d="M9 19v3"/><path d="M15 19v3"/>'
        '<path d="M2 9h3"/><path d="M2 15h3"/><path d="M19 9h3"/><path d="M19 15h3"/>'
    ),
    "puzzle": (
        '<path d="M14 7V4.5a2 2 0 0 0-4 0V7H5a2 2 0 0 0-2 2v4h2.5a2 2 0 0 1 0 4H3v2'
        'a2 2 0 0 0 2 2h4v-2.5a2 2 0 0 1 4 0V21h4a2 2 0 0 0 2-2v-4h1.5a2 2 0 0 0 0-4H19V9'
        'a2 2 0 0 0-2-2Z"/>'
    ),
    "stop_circle": (
        '<circle cx="12" cy="12" r="9"/>'
        '<rect width="6" height="6" x="9" y="9" rx="1"/>'
    ),
    "arrow_up_circle": (
        '<circle cx="12" cy="12" r="9"/>'
        '<path d="m16 12-4-4-4 4"/><path d="M12 16V8"/>'
    ),
    "sun": (
        '<circle cx="12" cy="12" r="4"/>'
        '<path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/>'
        '<path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/>'
        '<path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/>'
    ),
    "moon": (
        '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>'
    ),
    "panel_left": (
        '<rect width="18" height="18" x="3" y="3" rx="2"/>'
        '<path d="M9 3v18"/><path d="m15 15-3-3 3-3"/>'
    ),
    "panel_left_open": (
        '<rect width="18" height="18" x="3" y="3" rx="2"/>'
        '<path d="M9 3v18"/><path d="m14 9 3 3-3 3"/>'
    ),
    "plus": (
        '<path d="M5 12h14"/><path d="M12 5v14"/>'
    ),
    "folder_open": (
        '<path d="m6 14 1.5-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.54 6'
        'a2 2 0 0 1-1.95 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9'
        'l.81 1.2a2 2 0 0 0 1.67.9H18a2 2 0 0 1 2 2v2"/>'
    ),
    "check_text": (
        '<path d="M9 11l3 3L21 5"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5'
        'a2 2 0 0 1 2-2h11"/>'
    ),
    "scissors": (
        '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/>'
        '<path d="M8.12 8.12 19 19"/><path d="M19 5 8.12 15.88"/>'
    ),
    "search_check": (
        '<path d="m8 11 2 2 4-4"/><circle cx="11" cy="11" r="7"/>'
        '<path d="m21 21-4.3-4.3"/>'
    ),
    "layers": (
        '<path d="m12 2 9 4.5-9 4.5-9-4.5L12 2Z"/>'
        '<path d="m3 12 9 4.5 9-4.5"/><path d="m3 17 9 4.5 9-4.5"/>'
    ),
    "table": (
        '<rect width="18" height="18" x="3" y="3" rx="2"/>'
        '<path d="M3 9h18"/><path d="M3 15h18"/><path d="M9 9v12"/>'
    ),
    "package": (
        '<path d="m7.5 4.27 9 5.15"/>'
        '<path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/>'
        '<path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>'
    ),
    "terminal": (
        '<polyline points="4 17 10 11 4 5"/><line x1="12" x2="20" y1="19" y2="19"/>'
    ),
    "sparkles": (
        '<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3Z"/>'
        '<path d="M5 17v4"/><path d="M3 19h4"/><path d="M19 3v4"/><path d="M17 5h4"/>'
    ),
    "star": (
        '<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/>'
    ),
    "copy": (
        '<rect width="14" height="14" x="8" y="8" rx="2"/>'
        '<path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>'
    ),
    "edit_pencil": (
        '<path d="M12 20h9"/>'
        '<path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/>'
    ),
    "trash": (
        '<path d="M3 6h18"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/>'
        '<path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>'
        '<line x1="10" x2="10" y1="11" y2="17"/><line x1="14" x2="14" y1="11" y2="17"/>'
    ),
    "layout_grid": (
        '<rect width="7" height="7" x="3" y="3" rx="1"/>'
        '<rect width="7" height="7" x="14" y="3" rx="1"/>'
        '<rect width="7" height="7" x="14" y="14" rx="1"/>'
        '<rect width="7" height="7" x="3" y="14" rx="1"/>'
    ),
    "list_rows": (
        '<line x1="8" x2="21" y1="6" y2="6"/><line x1="8" x2="21" y1="12" y2="12"/>'
        '<line x1="8" x2="21" y1="18" y2="18"/>'
        '<line x1="3" x2="3.01" y1="6" y2="6"/><line x1="3" x2="3.01" y1="12" y2="12"/>'
        '<line x1="3" x2="3.01" y1="18" y2="18"/>'
    ),
    "more_h": (
        '<circle cx="12" cy="12" r="1.2"/><circle cx="19" cy="12" r="1.2"/><circle cx="5" cy="12" r="1.2"/>'
    ),
    "refresh": (
        '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/>'
        '<path d="M21 3v5h-5"/>'
        '<path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/>'
        '<path d="M8 16H3v5"/>'
    ),
    "search": (
        '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>'
    ),
    "bookmark": (
        '<path d="m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2Z"/>'
    ),
    "play_circle": (
        '<circle cx="12" cy="12" r="9"/>'
        '<polygon points="10 8 16 12 10 16 10 8"/>'
    ),
}

_LEADING_EMOJI_RE = re.compile(
    r"^[\s\u2600-\u27BF\U0001F300-\U0001FAFF\u2B00-\u2BFF\uFE0E\uFE0F\u200D\uFF0B+]+",
)


def strip_leading_emoji(text: str) -> str:
    """Remove decorative leading emoji/plus symbols while keeping exact readable wording."""
    raw = str(text or "")
    cleaned = _LEADING_EMOJI_RE.sub("", raw).strip()
    return cleaned or raw.strip()


def _resolve_stroke_color(color: str | None, mode: str | None) -> str:
    if color:
        return str(color)
    return token("text_secondary", normalize_theme_mode(mode))


@lru_cache(maxsize=512)
def _render_svg_pixmap_cached(svg_xml: str, size: int, dpr: int = 2) -> QPixmap:
    px_size = max(8, int(size) * int(dpr))
    pm = QPixmap(px_size, px_size)
    pm.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(svg_xml.encode("utf-8")))
    painter = QPainter(pm)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        renderer.render(painter, QRectF(0, 0, px_size, px_size))
    finally:
        painter.end()
    pm.setDevicePixelRatio(float(dpr))
    return pm


def svg_pixmap(
    name: str,
    color: str | None = None,
    size: int = 16,
    mode: str | None = None,
) -> QPixmap:
    """Render a named linear SVG icon into a crisp 2x HiDPI QPixmap."""
    inner = ICON_PATHS.get(name) or ICON_PATHS["sparkles"]
    stroke = _resolve_stroke_color(color, mode)
    svg_xml = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" '
        f'fill="none" stroke="{stroke}" stroke-width="1.85" '
        'stroke-linecap="round" stroke-linejoin="round">'
        f"{inner}</svg>"
    )
    return _render_svg_pixmap_cached(svg_xml, int(size), 2)


def svg_icon(
    name: str,
    color: str | None = None,
    size: int = 16,
    mode: str | None = None,
) -> QIcon:
    """Return a QIcon backed by a crisp cached linear SVG pixmap."""
    return QIcon(svg_pixmap(name, color=color, size=size, mode=mode))


def brand_pixmap(size: int = 26, mode: str | None = None) -> QPixmap:
    """Render the geometric FlowCue prism logo in cyan/indigo gradient."""
    norm = normalize_theme_mode(mode)
    c1 = "#6366F1" if norm == "dark" else "#4F46E5"
    c2 = "#22D3EE" if norm == "dark" else "#06B6D4"
    svg_xml = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32">'
        "<defs>"
        '<linearGradient id="fcg" x1="0%" y1="0%" x2="100%" y2="100%">'
        f'<stop offset="0%" stop-color="{c1}"/>'
        f'<stop offset="100%" stop-color="{c2}"/>'
        "</linearGradient>"
        "</defs>"
        '<rect x="2" y="2" width="28" height="28" rx="8" fill="url(#fcg)"/>'
        '<path d="M12.2 10.5L22 16L12.2 21.5Z" fill="#FFFFFF" opacity="0.95"/>'
        '<path d="M9.5 11.2L15.5 16L9.5 20.8" fill="none" stroke="#FFFFFF" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round" opacity="0.65"/>'
        "</svg>"
    )
    return _render_svg_pixmap_cached(svg_xml, int(size), 2)
