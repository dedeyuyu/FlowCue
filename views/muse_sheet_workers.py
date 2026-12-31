# -*- coding: utf-8 -*-
"""Background QThread workers for Muse Google Sheet refresh and batch video download."""
from __future__ import annotations

import threading
from PyQt6.QtCore import QThread, pyqtSignal

from services.muse_sheet_service import (
    download_muse_segment_video,
    fetch_muse_sheet_rows,
)


class MuseSheetFetchThread(QThread):
    """Fetches Muse story task rows from a public/read-only Google Sheet CSV endpoint."""

    finished_signal = pyqtSignal(dict)

    def __init__(self, sheet_url: str, tab_name: str, *, proxy: str = "", parent=None):
        super().__init__(parent)
        self._sheet_url = str(sheet_url or "").strip()
        self._tab_name = str(tab_name or "故事视频").strip() or "故事视频"
        self._proxy = str(proxy or "").strip()

    def run(self):
        try:
            res = fetch_muse_sheet_rows(self._sheet_url, self._tab_name, proxy=self._proxy)
        except Exception as e:
            res = {
                "ok": False,
                "sheet_id": "",
                "tab_name": self._tab_name,
                "rows": [],
                "fetched_at": "",
                "error": f"刷新表格异常：{e}",
            }
        self.finished_signal.emit(res)


class MuseSheetDownloadThread(QThread):
    """Sequentially downloads ready Muse videos from Google Drive into each project's videos/ folder."""

    progress_signal = pyqtSignal(int, int, str)  # done_count, total_count, message
    item_done_signal = pyqtSignal(dict)
    finished_signal = pyqtSignal(dict)

    def __init__(
        self,
        jobs: list[dict],
        *,
        proxy: str = "",
        cookies_file: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self._jobs = list(jobs or [])
        self._proxy = str(proxy or "").strip()
        self._cookies_file = str(cookies_file or "").strip()
        self._cancel_event = threading.Event()

    def cancel(self):
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def run(self):
        total = len(self._jobs)
        succeeded: list[dict] = []
        skipped: list[dict] = []
        failed: list[dict] = []
        cancelled = False

        for idx, job in enumerate(self._jobs, start=1):
            if self.is_cancelled():
                cancelled = True
                break
            proj_name = str(job.get("project_name") or "")
            seg = job.get("seg") or {}
            seg_name = str(seg.get("name") or "")
            self.progress_signal.emit(idx - 1, total, f"⬇️ 正在下载 ({idx}/{total})：{proj_name} / {seg_name}")
            res = download_muse_segment_video(
                job["project_dir"],
                seg,
                str(job.get("video_url") or ""),
                task_id=str(job.get("task_id") or ""),
                round_no=int(job.get("round") or 1),
                skip_if_same=not bool(job.get("force")),
                proxy=self._proxy,
                cookies_file=self._cookies_file,
                progress_cb=lambda msg, i=idx, t=total: self.progress_signal.emit(i - 1, t, f"({i}/{t}) {msg}"),
                is_cancelled_cb=self.is_cancelled,
            )
            entry = {
                "project_name": proj_name,
                "project_dir": str(job.get("project_dir") or ""),
                "segment_name": seg_name,
                **res,
            }
            if res.get("cancelled"):
                cancelled = True
                break
            if res.get("ok") and res.get("skipped"):
                skipped.append(entry)
                icon = "⏭️"
            elif res.get("ok"):
                succeeded.append(entry)
                icon = "✅"
            else:
                failed.append(entry)
                icon = "❌"
            self.item_done_signal.emit(entry)
            self.progress_signal.emit(idx, total, f"{icon} ({idx}/{total}) {seg_name}")

        self.finished_signal.emit({
            "total": total,
            "succeeded": succeeded,
            "skipped": skipped,
            "failed": failed,
            "cancelled": cancelled,
        })
