# -*- coding: utf-8 -*-
"""
Main-thread Qt manager for FlowCue out-of-process compute tasks (ProcessPoolExecutor).

Keeps Pillow blur/resize, FFmpeg checks, batch VideoChecker scans, and SQLite reindexing
off the GUI Python GIL while marshalling completion/error callbacks safely back to the
Qt main thread via `pyqtSignal`.
"""

from __future__ import annotations

from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
import os
import sys
import traceback
from typing import Any, Callable, Optional

from PyQt6.QtCore import QObject, pyqtSignal


class ComputeWorkerManager(QObject):
    """Lazy multi-process executor with Qt main-thread signal delivery."""

    _task_finished = pyqtSignal(int, object, object)

    def __init__(
        self,
        parent: Optional[QObject] = None,
        *,
        max_workers: Optional[int] = None,
        use_processes: bool = True,
    ):
        super().__init__(parent)
        self._max_workers = max(1, int(max_workers or min(2, os.cpu_count() or 1)))
        self._use_processes = bool(use_processes)
        self._executor: ProcessPoolExecutor | ThreadPoolExecutor | None = None
        self._callbacks: dict[int, tuple[Optional[Callable[[Any], Any]], Optional[Callable[[Exception], Any]]]] = {}
        self._next_id = 1
        self._shutting_down = False
        self._task_finished.connect(self._on_main_thread_result)

    def _ensure_executor(self):
        if self._shutting_down:
            raise RuntimeError("ComputeWorkerManager is shutting down")
        if self._executor is not None:
            return self._executor
        if self._use_processes:
            try:
                # Frozen PyInstaller binaries require multiprocessing.freeze_support() in main.py
                self._executor = ProcessPoolExecutor(max_workers=self._max_workers)
                return self._executor
            except Exception:
                self._executor = ThreadPoolExecutor(max_workers=self._max_workers, thread_name_prefix="flowcue-compute")
                return self._executor
        self._executor = ThreadPoolExecutor(max_workers=self._max_workers, thread_name_prefix="flowcue-compute")
        return self._executor

    def submit(
        self,
        fn: Callable[..., Any],
        *args,
        on_done: Optional[Callable[[Any], Any]] = None,
        on_error: Optional[Callable[[Exception], Any]] = None,
        **kwargs,
    ) -> Future:
        ex = self._ensure_executor()
        task_id = self._next_id
        self._next_id += 1
        self._callbacks[task_id] = (on_done, on_error)
        fut = ex.submit(fn, *args, **kwargs)

        def _done_cb(f: Future):
            if self._shutting_down:
                self._callbacks.pop(task_id, None)
                return
            try:
                res = f.result()
                err = None
            except Exception as exc:
                res = None
                err = exc
            try:
                self._task_finished.emit(task_id, res, err)
            except RuntimeError:
                self._callbacks.pop(task_id, None)

        fut.add_done_callback(_done_cb)
        return fut

    def _on_main_thread_result(self, task_id: int, res: Any, err: Any) -> None:
        on_done, on_error = self._callbacks.pop(task_id, (None, None))
        if self._shutting_down:
            return
        if err is not None:
            if callable(on_error):
                try:
                    on_error(err)
                except Exception:
                    traceback.print_exc()
            return
        if callable(on_done):
            try:
                on_done(res)
            except Exception:
                traceback.print_exc()

    def is_using_processes(self) -> bool:
        return isinstance(self._executor, ProcessPoolExecutor)

    def shutdown(self, wait: bool = False) -> None:
        self._shutting_down = True
        self._callbacks.clear()
        ex = self._executor
        self._executor = None
        if ex is not None:
            try:
                ex.shutdown(wait=wait, cancel_futures=True)
            except TypeError:
                ex.shutdown(wait=wait)
            except Exception:
                pass
