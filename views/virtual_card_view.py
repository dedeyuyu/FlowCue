# -*- coding: utf-8 -*-
"""
Virtualized QListView Card Model & QPainter Delegate (`CuratedCardDelegate`).

Zero per-item QWidgets, zero per-item setStyleSheet: handles thousands of visual cards
at 60fps with asynchronous thumbnail decoding via `AsyncThumbLoader` and Dual-Mode tokens.

Supports two card layouts:
- `variant="row"`   : Horizontal rounded card (64x64 rounded cover + title + summary + pills),
                      matching desktop Reference Option ② ("Hero + Curated Card Stream").
- `variant="poster"`: Vertical full-bleed rounded poster card with bottom gradient scrim + pills.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from PyQt6.QtCore import QAbstractListModel, QModelIndex, QRect, QRectF, QSize, Qt
from PyQt6.QtGui import QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QAbstractItemView, QListView, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QWidget

from services.theme_manager import ThemeManager
from services.theme_tokens import get_tokens
from services.thumb_cache import get_async_thumb_loader

_RGBA_RE = re.compile(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([0-9.]+)\s*)?\)", re.I)


def _qcolor(val: str) -> QColor:
    s = str(val or "").strip()
    m = _RGBA_RE.match(s)
    if m:
        r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
        a_raw = m.group(4)
        a = int(round(float(a_raw) * 255)) if (a_raw is not None and float(a_raw) <= 1.0) else (int(float(a_raw)) if a_raw is not None else 255)
        return QColor(r, g, b, max(0, min(255, a)))
    return QColor(s)

ROLE_CARD_DICT = Qt.ItemDataRole.UserRole + 101
ROLE_CARD_ID = Qt.ItemDataRole.UserRole + 102


class VirtualCardListModel(QAbstractListModel):
    """In-memory virtual list model storing lightweight card dictionaries."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._cards: list[dict[str, Any]] = []
        self._id_to_row: dict[str, int] = {}

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._cards)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._cards):
            return None
        card = self._cards[row]
        if role == Qt.ItemDataRole.DisplayRole:
            return str(card.get("title") or "")
        if role == Qt.ItemDataRole.ToolTipRole:
            alias = str(card.get("cli_alias") or "").strip()
            summary = str(card.get("summary") or "").strip()
            return f"[{alias}] {summary}" if alias else summary
        if role == ROLE_CARD_DICT:
            return card
        if role == ROLE_CARD_ID:
            return str(card.get("id") or "")
        return None

    def set_cards(self, cards: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self._cards = [dict(c) for c in (cards or [])]
        self._id_to_row = {
            str(c.get("id") or ""): i
            for i, c in enumerate(self._cards)
            if str(c.get("id") or "")
        }
        self.endResetModel()

    def cards(self) -> list[dict[str, Any]]:
        return self._cards

    def card_at(self, row: int) -> Optional[dict[str, Any]]:
        if 0 <= row < len(self._cards):
            return self._cards[row]
        return None

    def index_of_id(self, card_id: str) -> int:
        return self._id_to_row.get(str(card_id or ""), -1)

    def update_card_in_place(self, card: dict[str, Any]) -> bool:
        cid = str(card.get("id") or "")
        row = self._id_to_row.get(cid, -1)
        if row < 0 or row >= len(self._cards):
            return False
        self._cards[row] = dict(card)
        idx = self.index(row, 0)
        self.dataChanged.emit(idx, idx)
        return True


class CuratedCardDelegate(QStyledItemDelegate):
    """High-DPI QPainter delegate rendering rounded visual cards directly into QListView."""

    def __init__(
        self,
        view: Optional[QListView] = None,
        *,
        variant: str = "row",
        thumb_scope: str = "virtual_cards",
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent or view)
        self._view = view
        self.variant = "poster" if variant == "poster" else "row"
        self.thumb_scope = str(thumb_scope or "virtual_cards")
        self._gen = 0

    def bump_thumb_generation(self) -> int:
        self._gen = get_async_thumb_loader().bump_generation(self.thumb_scope)
        return self._gen

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        if self.variant == "poster":
            return QSize(188, 242)
        w = max(240, option.rect.width()) if option.rect.isValid() and option.rect.width() > 0 else 320
        return QSize(w, 84)

    def _request_thumb(self, index: QModelIndex, cover_path: str, req_w: int, req_h: int) -> Optional[QPixmap]:
        if not cover_path:
            return None
        loader = get_async_thumb_loader()
        cid = str(index.data(ROLE_CARD_ID) or index.row())

        def _on_ready(_key: Any, _pix: QPixmap) -> None:
            v = self._view
            if v is None or v.model() is None:
                return
            model = v.model()
            target_idx = index
            if hasattr(model, "index_of_id"):
                r = model.index_of_id(cid)
                if r < 0:
                    return
                target_idx = model.index(r, 0)
            if target_idx.isValid():
                v.update(target_idx)

        return loader.request(
            cover_path,
            max_w=req_w,
            max_h=req_h,
            scope=self.thumb_scope,
            generation=self._gen,
            key=cid,
            on_ready=_on_ready,
        )

    @staticmethod
    def _draw_cover_fit(painter: QPainter, rect: QRectF, pix: QPixmap, radius: float) -> None:
        painter.save()
        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)
        painter.setClipPath(clip)

        pw, ph = max(1, pix.width()), max(1, pix.height())
        rw, rh = max(1.0, rect.width()), max(1.0, rect.height())
        scale = max(rw / pw, rh / ph)
        dw, dh = pw * scale, ph * scale
        dx = rect.x() + (rw - dw) * 0.5
        dy = rect.y() + (rh - dh) * 0.5
        painter.drawPixmap(QRectF(dx, dy, dw, dh), pix, QRectF(0, 0, pw, ph))
        painter.restore()

    @staticmethod
    def _draw_pill(
        painter: QPainter,
        x: float,
        y: float,
        text: str,
        bg: QColor,
        fg: QColor,
        border: QColor,
        font_px: int = 10,
    ) -> float:
        f = QFont(painter.font())
        f.setPixelSize(font_px)
        f.setWeight(QFont.Weight.DemiBold)
        painter.setFont(f)
        fm = QFontMetrics(f)
        tw = fm.horizontalAdvance(text)
        pw = tw + 12
        ph = 18
        r = QRectF(x, y, pw, ph)
        painter.save()
        painter.setBrush(QBrush(bg))
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(r, 9, 9)
        painter.setPen(fg)
        painter.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()
        return pw + 5

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        card = index.data(ROLE_CARD_DICT)
        if not isinstance(card, dict):
            return

        mode = ThemeManager.get_mode()
        t = get_tokens(mode)
        is_dark = (mode == "dark")

        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        if self.variant == "poster":
            self._paint_poster(painter, option, index, card, t, is_dark, selected, hovered)
        else:
            self._paint_row(painter, option, index, card, t, is_dark, selected, hovered)

        painter.restore()

    def _paint_row(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
        card: dict,
        t: dict,
        is_dark: bool,
        selected: bool,
        hovered: bool,
    ) -> None:
        outer = QRectF(option.rect).adjusted(4, 3, -4, -3)
        if selected:
            bg = _qcolor(t["nav_active_bg"]) if not is_dark else QColor("#182038")
            border = _qcolor(t["accent_primary"])
        elif hovered:
            bg = _qcolor(t["bg_hover"])
            border = _qcolor(t["border_strong"])
        else:
            bg = _qcolor(t["bg_card"])
            border = _qcolor(t["border_default"])

        painter.setBrush(QBrush(bg))
        painter.setPen(QPen(border, 1.2 if selected else 1.0))
        painter.drawRoundedRect(outer, 10, 10)

        # Thumbnail (64x64 rounded)
        thumb_rect = QRectF(outer.left() + 8, outer.top() + (outer.height() - 62) * 0.5, 62, 62)
        cover_path = str(card.get("cover_abs") or "")
        pix = self._request_thumb(index, cover_path, 128, 128)
        if pix is not None and not pix.isNull():
            self._draw_cover_fit(painter, thumb_rect, pix, 8.0)
        else:
            ph_bg = _qcolor(t["bg_card_elevated"]) if is_dark else _qcolor(t["bg_surface"])
            painter.setBrush(QBrush(ph_bg))
            painter.setPen(QPen(_qcolor(t["border_subtle"]), 1.0))
            painter.drawRoundedRect(thumb_rect, 8, 8)
            f_ph = QFont(painter.font())
            f_ph.setPixelSize(11)
            painter.setFont(f_ph)
            painter.setPen(_qcolor(t["text_muted"]))
            painter.drawText(thumb_rect, Qt.AlignmentFlag.AlignCenter, str(card.get("cat_short") or "图鉴"))

        # Text region
        tx = thumb_rect.right() + 10
        tw = max(40.0, outer.right() - tx - 10)

        title = str(card.get("title") or card.get("id") or "未命名")
        pinned = bool(card.get("pinned"))
        fg_main = _qcolor(t["nav_active_fg"]) if (selected and not is_dark) else _qcolor(t["text_primary"])
        fg_sub = QColor("#D1D5DB") if (selected and not is_dark) else _qcolor(t["text_secondary"])

        f_title = QFont(painter.font())
        f_title.setPixelSize(13)
        f_title.setWeight(QFont.Weight.DemiBold)
        painter.setFont(f_title)
        painter.setPen(fg_main)
        fm_t = QFontMetrics(f_title)
        badge_reserve = 28 if pinned else 4
        elided_title = fm_t.elidedText(title, Qt.TextElideMode.ElideRight, int(tw - badge_reserve))
        painter.drawText(QRectF(tx, outer.top() + 8, tw - badge_reserve, 20), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided_title)

        if pinned:
            ai_bg = QColor(99, 102, 241, 190) if (selected and not is_dark) else _qcolor(t["accent_ai_soft"])
            ai_fg = QColor("#FFFFFF") if (selected and not is_dark) else _qcolor(t["accent_ai_fg"])
            self._draw_pill(
                painter,
                outer.right() - 42,
                outer.top() + 9,
                "AI",
                ai_bg,
                ai_fg,
                _qcolor(t["border_ai"]),
                font_px=9,
            )

        summary = str(card.get("summary") or card.get("cli_alias") or "点击查看详情与 AI 方法论骨架")
        f_sub = QFont(painter.font())
        f_sub.setPixelSize(11)
        f_sub.setWeight(QFont.Weight.Normal)
        painter.setFont(f_sub)
        painter.setPen(fg_sub)
        elided_sub = QFontMetrics(f_sub).elidedText(summary, Qt.TextElideMode.ElideRight, int(tw))
        painter.drawText(QRectF(tx, outer.top() + 30, tw, 17), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided_sub)

        # Bottom micro pills (category + use count / cli alias)
        py = outer.bottom() - 24
        cx = tx
        cat_label = str(card.get("cat_label") or card.get("category") or "").strip()
        if cat_label:
            pill_bg = QColor(255, 255, 255, 28) if (selected and not is_dark) else (_qcolor(t["bg_card_elevated"]) if is_dark else _qcolor(t["bg_surface"]))
            pill_fg = QColor("#E2E8F0") if (selected and not is_dark) else fg_sub
            cx += self._draw_pill(
                painter, cx, py, cat_label, pill_bg, pill_fg, _qcolor(t["border_subtle"]), font_px=10
            )
        alias = str(card.get("cli_alias") or "").strip()
        if alias and (cx + 70) < outer.right():
            mcp_bg = QColor(6, 182, 212, 46) if (selected and not is_dark) else _qcolor(t["accent_mcp_soft"])
            mcp_fg = QColor("#67E8F9") if (selected and not is_dark) else _qcolor(t["accent_mcp_fg"])
            cx += self._draw_pill(
                painter,
                cx,
                py,
                f"#{alias}",
                mcp_bg,
                mcp_fg,
                _qcolor(t["border_mcp"]),
                font_px=10,
            )

    def _paint_poster(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
        card: dict,
        t: dict,
        is_dark: bool,
        selected: bool,
        hovered: bool,
    ) -> None:
        outer = QRectF(option.rect).adjusted(6, 6, -6, -6)
        border = _qcolor(t["accent_primary"]) if selected else (_qcolor(t["border_strong"]) if hovered else _qcolor(t["border_default"]))

        clip = QPainterPath()
        clip.addRoundedRect(outer, 12, 12)
        painter.save()
        painter.setClipPath(clip)

        # Full-bleed cover image or sleek gradient placeholder
        cover_path = str(card.get("cover_abs") or "")
        pix = self._request_thumb(index, cover_path, 360, 480)
        if pix is not None and not pix.isNull():
            self._draw_cover_fit(painter, outer, pix, 12.0)
        else:
            grad_bg = QLinearGradient(outer.topLeft(), outer.bottomRight())
            grad_bg.setColorAt(0.0, QColor("#182036") if is_dark else QColor("#E2E8F0"))
            grad_bg.setColorAt(1.0, QColor("#0E1320") if is_dark else QColor("#CBD5E1"))
            painter.fillRect(outer, grad_bg)

        # Bottom dark scrim for crystal clear title legibility
        scrim = QLinearGradient(outer.left(), outer.center().y() - 10, outer.left(), outer.bottom())
        scrim.setColorAt(0.0, QColor(8, 10, 16, 0))
        scrim.setColorAt(0.55, QColor(8, 10, 16, 155))
        scrim.setColorAt(1.0, QColor(8, 10, 16, 232))
        painter.fillRect(outer, scrim)

        # Top-left AI pinned badge
        if card.get("pinned"):
            self._draw_pill(
                painter,
                outer.left() + 10,
                outer.top() + 10,
                "AI 首选",
                QColor(15, 23, 42, 200),
                QColor("#A5B4FC"),
                QColor("#6366F1"),
                font_px=10,
            )

        title = str(card.get("title") or card.get("id") or "未命名")
        f_title = QFont(painter.font())
        f_title.setPixelSize(13)
        f_title.setWeight(QFont.Weight.Bold)
        painter.setFont(f_title)
        painter.setPen(QColor("#F8FAFC"))
        elided_title = QFontMetrics(f_title).elidedText(title, Qt.TextElideMode.ElideRight, int(outer.width() - 20))
        painter.drawText(QRectF(outer.left() + 10, outer.bottom() - 48, outer.width() - 20, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_title)

        cat_label = str(card.get("cat_label") or card.get("category") or "")
        f_sub = QFont(painter.font())
        f_sub.setPixelSize(10)
        painter.setFont(f_sub)
        painter.setPen(QColor("#CBD5E1"))
        elided_cat = QFontMetrics(f_sub).elidedText(cat_label, Qt.TextElideMode.ElideRight, int(outer.width() - 20))
        painter.drawText(QRectF(outer.left() + 10, outer.bottom() - 26, outer.width() - 20, 16), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_cat)
        painter.restore()

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(border, 2.0 if selected else 1.0))
        painter.drawRoundedRect(outer, 12, 12)


def configure_virtual_card_list_view(view: QListView, *, variant: str = "row") -> None:
    """Apply smooth pixel-scrolling, uniform sizing, and zero-flicker settings to a virtual QListView."""
    view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    view.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    view.setMouseTracking(True)
    view.setUniformItemSizes(True)
    if variant == "poster":
        view.setViewMode(QListView.ViewMode.IconMode)
        view.setResizeMode(QListView.ResizeMode.Adjust)
        view.setWrapping(True)
        view.setFlow(QListView.Flow.LeftToRight)
        view.setSpacing(6)
    else:
        view.setViewMode(QListView.ViewMode.ListMode)
        view.setResizeMode(QListView.ResizeMode.Adjust)
        view.setWrapping(False)
        view.setSpacing(2)
