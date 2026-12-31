# -*- coding: utf-8 -*-
"""Shared compact UI primitives (CollapsibleLogDrawer, CompactPaneHeader)."""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class CollapsibleLogDrawer(QWidget):
    """默认折叠的底部运行日志抽屉，在折叠状态栏实时展示最新 1 条日志摘要。"""

    toggled = pyqtSignal(bool)

    def __init__(self, title: str = "运行日志", default_expanded: bool = False, max_height: int = 150, parent=None):
        super().__init__(parent)
        self._title = str(title or "运行日志")
        self._expanded = bool(default_expanded)
        self._max_height = max(80, int(max_height or 150))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)

        bar = QWidget()
        bar.setFixedHeight(26)
        bar.setStyleSheet(
            "QWidget { background-color: #1E293B; border: 1px solid #334155; border-radius: 4px; }"
        )
        bh = QHBoxLayout(bar)
        bh.setContentsMargins(6, 2, 6, 2)
        bh.setSpacing(6)

        self.btn_toggle = QPushButton()
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.setStyleSheet(
            "QPushButton { background-color: transparent; color: #93C5FD; font-size: 11px; "
            "font-weight: bold; border: none; padding: 1px 4px; }"
            "QPushButton:hover { color: #FFFFFF; background-color: #334155; border-radius: 3px; }"
        )
        self.btn_toggle.clicked.connect(self.toggle)
        bh.addWidget(self.btn_toggle)

        self.lbl_latest = QLabel("暂无日志（需要排查进度时点击左侧展开）")
        self.lbl_latest.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_latest.setStyleSheet(
            "QLabel { color: #CBD5E1; font-family: Consolas, monospace; font-size: 11px; font-weight: normal; border: none; }"
        )
        bh.addWidget(self.lbl_latest, stretch=1)

        self.btn_clear = QPushButton("清空")
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.setStyleSheet(
            "QPushButton { background-color: #334155; color: #E2E8F0; font-size: 10px; "
            "font-weight: bold; border: none; padding: 2px 8px; border-radius: 3px; }"
            "QPushButton:hover { background-color: #475569; }"
        )
        self.btn_clear.clicked.connect(self.clear)
        bh.addWidget(self.btn_clear)
        lay.addWidget(bar)

        self.text_edit = QTextEdit()
        self.text_edit.setReadOnly(True)
        self.text_edit.setMinimumHeight(90)
        self.text_edit.setMaximumHeight(self._max_height)
        self.text_edit.setStyleSheet(
            "background-color: #0F172A; color: #E2E8F0; font-family: Consolas, monospace; "
            "font-size: 11px; border: 1px solid #334155; border-radius: 4px;"
        )
        lay.addWidget(self.text_edit)

        self.set_expanded(self._expanded)

    def is_expanded(self) -> bool:
        return bool(self._expanded)

    def set_expanded(self, expanded: bool):
        self._expanded = bool(expanded)
        self.text_edit.setVisible(self._expanded)
        self.btn_clear.setVisible(self._expanded)
        arrow = "▾ 收起" if self._expanded else "▸ 展开"
        self.btn_toggle.setText(f"📋 {self._title} {arrow}")
        self.toggled.emit(self._expanded)

    def toggle(self):
        self.set_expanded(not self._expanded)

    def append_log(self, line: str):
        text = str(line or "").strip()
        if not text:
            return
        self.text_edit.append(text)
        one_line = " ".join(text.splitlines()).strip()
        if len(one_line) > 120:
            one_line = one_line[:119] + "…"
        self.lbl_latest.setText(one_line)
        self.lbl_latest.setToolTip(text)

    def clear(self):
        self.text_edit.clear()
        self.lbl_latest.setText("已清空日志")
        self.lbl_latest.setToolTip("")


class CompactPaneHeader(QWidget):
    """紧凑分栏面板标题条：左侧显示标题，右侧放置该表格高频小按钮。"""

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setFixedHeight(28)
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(2, 0, 2, 0)
        self._lay.setSpacing(4)

        self.lbl_title = QLabel(str(title or ""))
        self.lbl_title.setStyleSheet("font-size: 12px; font-weight: bold;")
        self._lay.addWidget(self.lbl_title)
        self._lay.addStretch(1)

    def add_widget(self, w: QWidget):
        self._lay.addWidget(w)


def _find_scrollable_ancestor(widget: QWidget, event) -> QWidget | None:
    """Finds the nearest ancestor QAbstractScrollArea viewport that can consume a wheel event."""
    from PyQt6.QtWidgets import QAbstractScrollArea

    try:
        angle = event.angleDelta()
        want_horiz = abs(int(angle.x())) > abs(int(angle.y()))
    except Exception:
        want_horiz = False

    first_area: QWidget | None = None
    cur = widget.parentWidget() if widget is not None else None
    while cur is not None:
        if isinstance(cur, QAbstractScrollArea):
            vp = cur.viewport() or cur
            if first_area is None:
                first_area = vp
            try:
                sb = cur.horizontalScrollBar() if want_horiz else cur.verticalScrollBar()
                if sb is not None and sb.maximum() > sb.minimum():
                    return vp
            except Exception:
                pass
        cur = cur.parentWidget()
    return first_area


def install_global_no_wheel_filter(app=None):
    """Installs an idempotent QApplication event filter preventing mouse-wheel changes on QComboBox / QAbstractSpinBox.

    - Users must explicitly click a dropdown to open and choose an item (scrolling inside an opened popup list
      targets the popup's QAbstractItemView viewport, so it continues to work normally).
    - Wheel events over a closed/focused dropdown or spinbox are forwarded to the nearest scrollable ancestor
      (e.g. segment table or settings scroll area) so page scrolling never gets stuck.
    """
    from PyQt6.QtCore import QEvent, QObject, QPointF
    from PyQt6.QtGui import QWheelEvent
    from PyQt6.QtWidgets import QAbstractSpinBox, QApplication, QComboBox, QLineEdit

    target_app = app if app is not None else QApplication.instance()
    if target_app is None:
        return None
    existing = getattr(target_app, "_flowcue_no_wheel_filter", None)
    if existing is not None:
        return existing

    class _GlobalNoWheelFilter(QObject):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._forwarding = False

        def eventFilter(self, obj, event):
            if self._forwarding or event is None or event.type() != QEvent.Type.Wheel:
                return False
            is_guarded = isinstance(obj, (QComboBox, QAbstractSpinBox))
            if not is_guarded and isinstance(obj, QLineEdit):
                is_guarded = isinstance(obj.parentWidget(), (QComboBox, QAbstractSpinBox))
            if not is_guarded:
                return False
            event.ignore()
            if isinstance(obj, QWidget) and isinstance(event, QWheelEvent):
                scroll_target = _find_scrollable_ancestor(obj, event)
                if scroll_target is not None:
                    self._forwarding = True
                    try:
                        gpos = event.globalPosition()
                        lpos = QPointF(scroll_target.mapFromGlobal(gpos.toPoint()))
                        fwd = QWheelEvent(
                            lpos,
                            gpos,
                            event.pixelDelta(),
                            event.angleDelta(),
                            event.buttons(),
                            event.modifiers(),
                            event.phase(),
                            event.inverted(),
                        )
                        QApplication.sendEvent(scroll_target, fwd)
                    except Exception:
                        pass
                    finally:
                        self._forwarding = False
            return True

    filt = _GlobalNoWheelFilter(target_app)
    target_app.installEventFilter(filt)
    target_app._flowcue_no_wheel_filter = filt
    return filt
