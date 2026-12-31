# -*- coding: utf-8 -*-
"""
Out-of-process pure-Python compute kernels for FlowCue (Stage 2 GIL Decoupling).

IMPORTANT: This module MUST NEVER import PyQt6 so worker processes spawned by
`ProcessPoolExecutor` stay ultra-lightweight, fast-spawning, and fork/spawn safe on Windows.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def compute_workspace_project_statuses(project_paths: list[str], base_path: str = "") -> dict[str, Any]:
    """Scan a batch of project folders via `VideoChecker` inside a worker process."""
    from models.project_model import ProjectModel
    from services.video_checker import VideoChecker

    results: list[dict[str, Any]] = []
    for raw_path in (project_paths or []):
        p_str = str(raw_path or "").strip()
        if not p_str:
            continue
        try:
            report = VideoChecker.check_project_videos(
                ProjectModel(p_str),
                p_str,
                base_storage_path=str(base_path or ""),
            )
            results.append({
                "path": p_str,
                "ok": True,
                "status": {
                    "missing": int(report.get("missing_count", 0) or 0),
                    "pending": int(report.get("pending_count", 0) or 0),
                    "already": int(report.get("already_count", 0) or 0),
                    "rate": float(report.get("completion_rate", 0.0) or 0.0),
                },
            })
        except Exception as exc:
            results.append({
                "path": p_str,
                "ok": False,
                "error": str(exc),
                "status": {"missing": 0, "pending": 0, "already": 0, "rate": 0.0},
            })
    return {
        "pid": os.getpid(),
        "results": results,
    }


def compute_atlas_cover_and_blur(
    src_path: str,
    cover_dst: str,
    blur_dst: str = "",
    cover_max: tuple[int, int] = (640, 640),
    blur_size: tuple[int, int] = (360, 200),
    blur_radius: int = 18,
) -> dict[str, Any]:
    """Generate compressed JPEG cover thumbnail + optional ambient Gaussian backdrop off the GUI GIL."""
    from PIL import Image, ImageFilter, ImageOps

    src = Path(str(src_path or ""))
    c_dst = Path(str(cover_dst or "")) if str(cover_dst or "").strip() else None
    b_dst = Path(str(blur_dst or "")) if str(blur_dst or "").strip() else None

    cover_ok = False
    blur_ok = False
    if src.is_file():
        with Image.open(src) as im:
            rgb = ImageOps.exif_transpose(im).convert("RGB")
            if c_dst is not None:
                c_dst.parent.mkdir(parents=True, exist_ok=True)
                cov = rgb.copy()
                cov.thumbnail((max(32, int(cover_max[0])), max(32, int(cover_max[1]))), Image.Resampling.LANCZOS)
                tmp_c = c_dst.with_suffix(".tmp.jpg")
                cov.save(tmp_c, format="JPEG", quality=88)
                tmp_c.replace(c_dst)
                cover_ok = c_dst.is_file()
            if b_dst is not None:
                b_dst.parent.mkdir(parents=True, exist_ok=True)
                bl = rgb.copy()
                bl.thumbnail((max(32, int(blur_size[0])), max(32, int(blur_size[1]))), Image.Resampling.BILINEAR)
                bl = bl.filter(ImageFilter.GaussianBlur(radius=max(1, int(blur_radius or 18))))
                tmp_b = b_dst.with_suffix(".tmp.jpg")
                bl.save(tmp_b, format="JPEG", quality=82)
                tmp_b.replace(b_dst)
                blur_ok = b_dst.is_file()

    return {
        "pid": os.getpid(),
        "cover_ok": cover_ok,
        "blur_ok": blur_ok,
        "cover_dst": str(c_dst) if c_dst else "",
        "blur_dst": str(b_dst) if b_dst else "",
    }


def compute_sync_atlas_sqlite(root_dir: str, db_path: str = "") -> dict[str, Any]:
    """Synchronize a Creative Atlas directory into WAL+FTS5 SQLite index inside a child process."""
    from services.local_index_db import LocalIndexDB

    root = Path(str(root_dir or ""))
    target_db = Path(db_path) if str(db_path or "").strip() else (root / ".atlas_index.sqlite3")
    db = LocalIndexDB(target_db)
    stats = db.sync_atlas_root(root)
    return {
        "pid": os.getpid(),
        **stats,
    }
