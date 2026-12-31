# -*- coding: utf-8 -*-
"""
Safe folder archiving helper for moving completed project directories into `<root>/已完成/`.

Handles Windows directory/file handle release (QFileSystemWatcher, QMediaPlayer,
pixmap/thumbnail caches, GC latency) and collision-free timestamped destination naming.
"""
from __future__ import annotations

import gc
import os
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable

COMPLETED_ARCHIVE_DIRNAME = "已完成"


def _pump_qt_events():
    try:
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            app.processEvents()
    except Exception:
        pass


def build_unique_archive_dest(completed_dir: Path, folder_name: str) -> Path:
    """Computes a non-colliding destination path inside `completed_dir`."""
    dest = completed_dir / folder_name
    if not dest.exists():
        return dest
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    cand = completed_dir / f"{folder_name}_{ts}"
    idx = 2
    while cand.exists():
        cand = completed_dir / f"{folder_name}_{ts}_{idx}"
        idx += 1
    return cand


def move_folder_to_completed(
    src_dir: str | Path,
    root_dir: str | Path,
    *,
    archive_dirname: str = COMPLETED_ARCHIVE_DIRNAME,
    pre_release_cb: Callable[[list[Path]], None] | None = None,
    max_attempts: int = 6,
) -> Path:
    """
    Safely moves `src_dir` into `<root_dir>/<archive_dirname>/<src_dir.name>`.

    - Automatically creates `<root_dir>/<archive_dirname>` if missing.
    - Invokes `pre_release_cb([src_path])`, clears thumbnail cache, pumps Qt events,
      and runs `gc.collect()` to release Windows handles before moving.
    - Retries with short backoff on transient Windows lock (`WinError 32` / `PermissionError`).
    """
    src_path = Path(src_dir).resolve()
    root_path = Path(root_dir).resolve()

    if not src_path.is_dir():
        raise FileNotFoundError(f"项目目录不存在: {src_path}")
    if src_path == root_path:
        raise ValueError("不能归档根目录本身")
    if src_path.name == archive_dirname:
        raise ValueError(f"不能将「{archive_dirname}」目录自身归档")

    completed_dir = (root_path / archive_dirname).resolve()
    if src_path.is_relative_to(completed_dir):
        return src_path

    completed_dir.mkdir(parents=True, exist_ok=True)
    dest = build_unique_archive_dest(completed_dir, src_path.name)

    def _release_handles():
        if pre_release_cb is not None:
            try:
                pre_release_cb([src_path])
            except Exception:
                pass
        try:
            from services.thumb_cache import clear_thumb_cache
            clear_thumb_cache()
        except Exception:
            pass
        _pump_qt_events()
        gc.collect()
        _pump_qt_events()

    _release_handles()

    delays = (0.12, 0.25, 0.4, 0.6, 0.8, 1.0)
    last_err: Exception | None = None
    attempts = max(1, int(max_attempts))

    for attempt in range(attempts):
        try:
            # Prefer atomic same-volume os.rename first; fall back to shutil.move for cross-drive
            try:
                os.rename(str(src_path), str(dest))
            except OSError as rename_exc:
                # EXDEV (cross-device) or other rename error -> try shutil.move
                if getattr(rename_exc, "winerror", None) in (5, 32, 33):
                    raise
                shutil.move(str(src_path), str(dest))
            return dest.resolve()
        except (PermissionError, OSError) as exc:
            last_err = exc
            if attempt + 1 >= attempts:
                break
            _release_handles()
            time.sleep(delays[min(attempt, len(delays) - 1)])

    win_code = getattr(last_err, "winerror", None)
    hint = (
        "（Windows 检测到该目录内仍有文件被外部程序占用，例如播放器、资源管理器预览窗格或命令行终端，"
        "请先关闭正在打开该目录文件的外部程序后重试）"
        if win_code in (5, 32, 33) or isinstance(last_err, PermissionError)
        else ""
    )
    raise PermissionError(f"无法移动「{src_path.name}」至「{archive_dirname}」: {last_err}{hint}") from last_err


def release_watcher_paths_under(watcher, target_dirs: Iterable[Path] | None = None) -> int:
    """
    Removes all watched directories and files from a QFileSystemWatcher that match
    or reside inside any path in `target_dirs` (or ALL watched paths if `target_dirs is None`).
    Returns the number of removed watched paths.
    """
    if watcher is None:
        return 0
    try:
        cur_dirs = list(watcher.directories())
        cur_files = list(watcher.files())
    except Exception:
        return 0

    if target_dirs is None:
        all_paths = cur_dirs + cur_files
        if all_paths:
            try:
                watcher.removePaths(all_paths)
            except Exception:
                pass
        return len(all_paths)

    norm_targets: list[Path] = []
    for td in target_dirs:
        try:
            norm_targets.append(Path(td).resolve())
        except OSError:
            pass
    if not norm_targets:
        return 0

    to_remove: list[str] = []
    for raw_p in cur_dirs + cur_files:
        try:
            rp = Path(raw_p).resolve()
        except OSError:
            continue
        if any(rp == t or rp.is_relative_to(t) for t in norm_targets):
            to_remove.append(raw_p)

    if to_remove:
        try:
            watcher.removePaths(to_remove)
        except Exception:
            pass
    return len(to_remove)
