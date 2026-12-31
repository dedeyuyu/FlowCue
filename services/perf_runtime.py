# -*- coding: utf-8 -*-
"""
FlowCue Stage-1 Performance Runtime Primitives.

Provides zero-overhead main-thread fluency helpers:
1. `CoalescedInvoker`: merges high-frequency burst calls within `delay_ms` into one invocation.
2. `EventBatchCoalescer`: batches MCP bridge `(event, payload)` signals, letting urgent progress
   events pass immediately while collapsing redundant partial refreshes into `refresh_all`.
3. `VisibilityTimerGate` / `gate_timer_by_visibility`: pauses non-essential polling timers while
   their owning tab/widget is hidden (`Hide` event) and resumes cleanly on `Show`.
4. `LazyTabPlaceholder`: ultra-lightweight tab stub swapped in-place on first visit or access.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from PyQt6.QtCore import QEvent, QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget


class CoalescedInvoker(QObject):
    """Coalesces repeated `schedule(...)` calls within `delay_ms` into a single execution."""

    def __init__(self, callback: Optional[Callable[..., Any]] = None, delay_ms: int = 80, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._callback = callback
        self._delay_ms = max(0, int(delay_ms or 0))
        self._pending_fn: Optional[Callable[..., Any]] = callback
        self._pending_args: tuple = ()
        self._pending_kwargs: dict = {}
        self._has_pending = False

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._fire)

    def schedule(self, fn: Optional[Callable[..., Any]] = None, *args, **kwargs) -> None:
        if fn is not None:
            self._pending_fn = fn
        elif self._pending_fn is None:
            self._pending_fn = self._callback
        self._pending_args = args
        self._pending_kwargs = kwargs
        self._has_pending = True
        self._timer.start(self._delay_ms)

    def is_pending(self) -> bool:
        return bool(self._has_pending and self._timer.isActive())

    def cancel(self) -> None:
        self._timer.stop()
        self._has_pending = False
        self._pending_args = ()
        self._pending_kwargs = {}

    def flush(self) -> None:
        self._timer.stop()
        self._fire()

    def _fire(self) -> None:
        if not self._has_pending:
            return
        fn = self._pending_fn or self._callback
        args = self._pending_args
        kwargs = self._pending_kwargs
        self._has_pending = False
        self._pending_args = ()
        self._pending_kwargs = {}
        if callable(fn):
            fn(*args, **kwargs)


class EventBatchCoalescer(QObject):
    """Coalesces burst `(event, payload)` notifications from out-of-process MCP bridges."""

    batch_ready = pyqtSignal(str, dict)

    _COLLAPSED_BY_REFRESH_ALL = frozenset({
        "presets_changed",
        "projects_changed",
        "story_changed",
        "gpt_images_changed",
        "batch_projects_changed",
        "atlas_changed",
    })

    def __init__(
        self,
        delay_ms: int = 80,
        immediate_events: Optional[set[str] | frozenset[str]] = None,
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent)
        self._delay_ms = max(0, int(delay_ms or 0))
        self._immediate = frozenset(immediate_events or {"story_edit_progress"})
        self._pending: dict[str, dict] = {}
        self._order: list[str] = []

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.flush)

    def push(self, event: str, payload: Optional[dict] = None) -> None:
        ev = str(event or "refresh_all").strip() or "refresh_all"
        pl = dict(payload or {}) if isinstance(payload, dict) else {}
        if ev in self._immediate:
            self.batch_ready.emit(ev, pl)
            return

        if ev == "refresh_all":
            self._pending = {
                k: v for k, v in self._pending.items()
                if k not in self._COLLAPSED_BY_REFRESH_ALL
            }
            self._order = [k for k in self._order if k not in self._COLLAPSED_BY_REFRESH_ALL]

        if ev != "refresh_all" and "refresh_all" in self._pending and ev in self._COLLAPSED_BY_REFRESH_ALL:
            merged = dict(self._pending["refresh_all"])
            merged.update(pl)
            self._pending["refresh_all"] = merged
            self._timer.start(self._delay_ms)
            return

        if ev in self._pending:
            merged = dict(self._pending[ev])
            merged.update(pl)
            self._pending[ev] = merged
        else:
            self._pending[ev] = pl
            self._order.append(ev)

        self._timer.start(self._delay_ms)

    def pending_count(self) -> int:
        return len(self._pending)

    def flush(self) -> None:
        self._timer.stop()
        if not self._pending:
            return
        order = list(self._order)
        items = dict(self._pending)
        self._order.clear()
        self._pending.clear()
        for ev in order:
            if ev in items:
                self.batch_ready.emit(ev, items[ev])


class VisibilityTimerGate(QObject):
    """Pauses a QTimer while target widget is hidden and resumes on Show."""

    def __init__(
        self,
        widget: QWidget,
        timer: QTimer,
        interval_ms: int,
        on_show_callback: Optional[Callable[[], Any]] = None,
        pause_predicate: Optional[Callable[[], bool]] = None,
    ):
        super().__init__(widget)
        self._widget = widget
        self._timer = timer
        self._interval_ms = max(50, int(interval_ms or 1000))
        self._on_show_callback = on_show_callback
        self._pause_predicate = pause_predicate
        self._armed = bool(timer.isActive())
        widget.installEventFilter(self)

        # If currently hidden at construction time, honor predicate immediately.
        if not widget.isVisible() and self._timer.isActive():
            if self._should_pause():
                self._armed = True
                self._timer.stop()

    def _should_pause(self) -> bool:
        if self._pause_predicate is None:
            return True
        try:
            return bool(self._pause_predicate())
        except Exception:
            return True

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self._widget:
            etype = event.type()
            if etype == QEvent.Type.Hide:
                if self._should_pause():
                    if self._timer.isActive():
                        self._armed = True
                        self._timer.stop()
            elif etype == QEvent.Type.Show:
                if self._armed and not self._timer.isActive():
                    self._timer.start(self._interval_ms)
                if callable(self._on_show_callback):
                    QTimer.singleShot(0, self._on_show_callback)
        return False


def gate_timer_by_visibility(
    widget: QWidget,
    timer: QTimer,
    interval_ms: int,
    on_show_callback: Optional[Callable[[], Any]] = None,
    pause_predicate: Optional[Callable[[], bool]] = None,
) -> VisibilityTimerGate:
    """Attach a VisibilityTimerGate to `widget` and retain it on `_visibility_timer_gates`."""
    gate = VisibilityTimerGate(
        widget=widget,
        timer=timer,
        interval_ms=interval_ms,
        on_show_callback=on_show_callback,
        pause_predicate=pause_predicate,
    )
    gates = getattr(widget, "_visibility_timer_gates", None)
    if not isinstance(gates, list):
        gates = []
        setattr(widget, "_visibility_timer_gates", gates)
    gates.append(gate)
    return gate


class LazyTabPlaceholder(QWidget):
    """Lightweight placeholder tab swapped out seamlessly on first user visit or property access."""

    def __init__(self, tab_key: str, tab_title: str = "", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.tab_key = str(tab_key or "")
        self.tab_title = str(tab_title or tab_key or "")
        self.setProperty("flowcue_tab_key", self.tab_key)
        self.setProperty("flowcue_lazy_placeholder", True)
        self.setMinimumSize(320, 240)

        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl = QLabel(f"正在按需载入「{self.tab_title}」...")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setProperty("role", "muted")
        lay.addWidget(lbl)
