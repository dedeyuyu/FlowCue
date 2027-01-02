# -*- coding: utf-8 -*-
"""
High-performance Media Engine for FlowCue v3.0:
1. HTTP 206 Partial Content Range streamer (zero persistent open file handles -> zero WinError 32).
2. Subprocess/Worker-Pool thumbnail + metadata extractor backed by SQLite WAL cache (never blocks event loop or GIL).
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, AsyncIterator

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse

from backend.state_db import PathGuard, StateDB
from services.ffmpeg_helper import FFmpegHelper
from services.quick_review_store import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS

_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")

_MIME_OVERRIDES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".ts": "video/mp2t",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
}


def guess_media_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _MIME_OVERRIDES:
        return _MIME_OVERRIDES[ext]
    mime, _ = mimetypes.guess_type(str(path))
    return mime or "application/octet-stream"


async def _iter_file_range(file_path: Path, start: int, length: int, chunk_size: int = 256 * 1024) -> AsyncIterator[bytes]:
    """Reads requested byte slice in chunks and IMMEDIATELY closes the OS file handle on finish or client abort."""
    fh = open(file_path, "rb")
    try:
        fh.seek(start)
        remaining = length
        while remaining > 0:
            to_read = min(chunk_size, remaining)
            data = fh.read(to_read)
            if not data:
                break
            remaining -= len(data)
            yield data
    finally:
        try:
            fh.close()
        except Exception:
            pass


def build_range_media_response(request: Request, file_path: Path) -> Response:
    """Serves any local video/image/audio with strict RFC 7233 HTTP 206 Partial Content support."""
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="媒体文件不存在")
    try:
        st = file_path.stat()
    except OSError as exc:
        raise HTTPException(status_code=404, detail=f"无法读取文件状态: {exc}")

    file_size = int(st.st_size)
    mime = guess_media_mime(file_path)
    etag = f'W/"{file_size}-{st.st_mtime_ns}"'
    base_headers = {
        "Accept-Ranges": "bytes",
        "ETag": etag,
        "Cache-Control": "no-cache",
        "X-Content-Type-Options": "nosniff",
    }

    range_header = request.headers.get("range") or request.headers.get("Range")
    if file_size == 0:
        return Response(content=b"", status_code=200, media_type=mime, headers={**base_headers, "Content-Length": "0"})

    if not range_header:
        return StreamingResponse(
            _iter_file_range(file_path, 0, file_size),
            status_code=200,
            media_type=mime,
            headers={**base_headers, "Content-Length": str(file_size)},
        )

    m = _RANGE_RE.match(range_header.strip())
    if not m:
        raise HTTPException(status_code=416, detail="Invalid Range header", headers={"Content-Range": f"bytes */{file_size}"})

    start_s, end_s = m.group(1), m.group(2)
    if start_s == "" and end_s == "":
        raise HTTPException(status_code=416, detail="Empty Range", headers={"Content-Range": f"bytes */{file_size}"})
    if start_s == "":
        # suffix-byte-range-spec: bytes=-500
        suffix = int(end_s)
        start = max(0, file_size - suffix)
        end = file_size - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else (file_size - 1)

    if start >= file_size or start > end:
        raise HTTPException(status_code=416, detail="Range Not Satisfiable", headers={"Content-Range": f"bytes */{file_size}"})
    end = min(end, file_size - 1)
    # Cap single open-ended chunk at 4MB so Chromium hardware video decoder streams smoothly
    # and releases OS file handles rapidly between range requests!
    if not end_s and (end - start + 1) > 4 * 1024 * 1024:
        end = start + 4 * 1024 * 1024 - 1

    content_len = end - start + 1
    headers = {
        **base_headers,
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Content-Length": str(content_len),
    }
    return StreamingResponse(
        _iter_file_range(file_path, start, content_len),
        status_code=206,
        media_type=mime,
        headers=headers,
    )


def _probe_video_sync(file_path: Path) -> tuple[float, int, int]:
    """Runs ffprobe in a short-lived no-window subprocess to get (duration, width, height)."""
    ffprobe = FFmpegHelper.get_ffprobe_path()
    if not ffprobe:
        return 0.0, 0, 0
    cmd = [
        ffprobe,
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height:format=duration",
        "-of", "json",
        str(file_path),
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=10,
            creationflags=_SUBPROCESS_FLAGS,
        )
        if res.returncode != 0 or not res.stdout:
            return 0.0, 0, 0
        parsed = json.loads(res.stdout)
        dur = 0.0
        w, h = 0, 0
        fmt = parsed.get("format") or {}
        if fmt.get("duration") is not None:
            try:
                dur = float(fmt["duration"])
            except (TypeError, ValueError):
                dur = 0.0
        streams = parsed.get("streams") or []
        if streams and isinstance(streams[0], dict):
            w = int(streams[0].get("width") or 0)
            h = int(streams[0].get("height") or 0)
        return dur, w, h
    except Exception:
        return 0.0, 0, 0


def _extract_video_thumb_sync(file_path: Path, thumb_out: Path, max_dim: int = 560) -> bool:
    """Extracts a crisp JPEG first frame using FFmpeg subprocess (completely outside Python GIL)."""
    ffmpeg = FFmpegHelper.get_ffmpeg_path()
    if not ffmpeg:
        return False
    thumb_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = thumb_out.with_suffix(".tmp.jpg")
    scale_expr = f"scale='if(gte(iw,ih),min({max_dim},iw),-2)':'if(gte(iw,ih),-2,min({max_dim},ih))'"
    for seek in ("0.20", "0.0"):
        cmd = [
            ffmpeg,
            "-y",
            "-v", "error",
            "-ss", seek,
            "-i", str(file_path),
            "-frames:v", "1",
            "-vf", scale_expr,
            "-q:v", "4",
            str(tmp_out),
        ]
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                timeout=15,
                creationflags=_SUBPROCESS_FLAGS,
            )
            if res.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 200:
                os.replace(str(tmp_out), str(thumb_out))
                return True
        except Exception:
            pass
        finally:
            try:
                if tmp_out.exists():
                    tmp_out.unlink()
            except OSError:
                pass
    return False


def _extract_image_thumb_sync(file_path: Path, thumb_out: Path, max_dim: int = 560) -> tuple[bool, int, int]:
    """Generates a cached JPEG thumbnail for an image file using Pillow."""
    try:
        from PIL import Image, ImageOps

        thumb_out.parent.mkdir(parents=True, exist_ok=True)
        tmp_out = thumb_out.with_suffix(".tmp.jpg")
        with Image.open(file_path) as im:
            im = ImageOps.exif_transpose(im)
            w, h = im.size
            if im.mode not in ("RGB",):
                if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                    bg = Image.new("RGB", im.size, (245, 246, 250))
                    rgba = im.convert("RGBA")
                    bg.paste(rgba, mask=rgba.split()[-1])
                    im = bg
                else:
                    im = im.convert("RGB")
            im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            im.save(tmp_out, format="JPEG", quality=86, optimize=True)
        if tmp_out.is_file() and tmp_out.stat().st_size > 100:
            os.replace(str(tmp_out), str(thumb_out))
            return True, int(w), int(h)
        return False, int(w), int(h)
    except Exception:
        return False, 0, 0


class MediaEngine:
    """Async thumbnail + metadata cache engine powered by bounded worker pool & SQLite WAL."""

    def __init__(self, state_db: StateDB, path_guard: PathGuard, thumb_cache_dir: Path, max_workers: int = 4):
        self.db = state_db
        self.guard = path_guard
        self.thumb_dir = Path(thumb_cache_dir)
        self.thumb_dir.mkdir(parents=True, exist_ok=True)
        self._pool = ThreadPoolExecutor(max_workers=max(2, int(max_workers)), thread_name_prefix="FlowCueMedia")
        self._inflight: dict[str, asyncio.Future] = {}

    def shutdown(self) -> None:
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    def _thumb_filename_for(self, file_path: Path, size_bytes: int, mtime_ns: int, max_dim: int = 560) -> Path:
        sig = f"{os.path.normcase(str(file_path.resolve()))}|{size_bytes}|{mtime_ns}|{max_dim}"
        h = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:24]
        return self.thumb_dir / f"{h}.jpg"

    def _compute_entry_sync(self, file_path: Path, size_bytes: int, mtime_ns: int, max_dim: int = 560) -> dict[str, Any]:
        ext = file_path.suffix.lower()
        thumb_out = self._thumb_filename_for(file_path, size_bytes, mtime_ns, max_dim=max_dim)
        dur, w, h = 0.0, 0, 0
        thumb_str = ""
        if ext in VIDEO_EXTENSIONS:
            dur, w, h = _probe_video_sync(file_path)
            if thumb_out.is_file() or _extract_video_thumb_sync(file_path, thumb_out, max_dim=max_dim):
                thumb_str = str(thumb_out)
        elif ext in IMAGE_EXTENSIONS or ext == ".gif":
            ok, w, h = _extract_image_thumb_sync(file_path, thumb_out, max_dim=max_dim)
            if ok:
                thumb_str = str(thumb_out)

        self.db.put_media_cache(
            file_path,
            size_bytes=size_bytes,
            mtime_ns=mtime_ns,
            duration=dur,
            width=w,
            height=h,
            thumb_path=thumb_str,
        )
        return {
            "path": str(file_path),
            "size_bytes": size_bytes,
            "mtime_ns": mtime_ns,
            "duration": dur,
            "width": w,
            "height": h,
            "thumb_path": thumb_str,
        }

    async def get_or_build_meta(self, file_path: Path, *, max_dim: int = 560) -> dict[str, Any]:
        if not file_path.is_file():
            raise FileNotFoundError(str(file_path))
        st = file_path.stat()
        size_bytes = int(st.st_size)
        mtime_ns = int(st.st_mtime_ns)

        # L1 fast SQLite WAL cache hit
        cached = self.db.get_media_cache(file_path, size_bytes=size_bytes, mtime_ns=mtime_ns)
        if cached is not None:
            tp = cached.get("thumb_path") or ""
            if tp and Path(tp).is_file():
                return cached

        # Deduplicate concurrent extraction of same file
        inflight_key = f"{os.path.normcase(str(file_path))}|{size_bytes}|{mtime_ns}|{max_dim}"
        existing = self._inflight.get(inflight_key)
        if existing is not None and not existing.done():
            return await existing

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._inflight[inflight_key] = fut

        async def _run():
            try:
                res = await loop.run_in_executor(
                    self._pool,
                    self._compute_entry_sync,
                    file_path,
                    size_bytes,
                    mtime_ns,
                    max_dim,
                )
                if not fut.done():
                    fut.set_result(res)
            except Exception as exc:
                if not fut.done():
                    fut.set_exception(exc)
            finally:
                self._inflight.pop(inflight_key, None)

        asyncio.create_task(_run())
        return await fut

    def get_cached_meta_fast(self, file_path: str | Path) -> dict[str, Any] | None:
        """Non-blocking cache lookup used when building suite item lists (never spawns FFmpeg)."""
        try:
            p = Path(file_path)
            st = p.stat()
            return self.db.get_media_cache(p, size_bytes=int(st.st_size), mtime_ns=int(st.st_mtime_ns))
        except OSError:
            return None

    def invalidate(self, file_path: str | Path) -> None:
        old_thumb = self.db.delete_media_cache(file_path)
        if old_thumb:
            try:
                p = Path(old_thumb)
                if p.is_file():
                    p.unlink()
            except OSError:
                pass

    def prewarm_paths_background(self, paths: list[str], *, limit: int = 40) -> None:
        """Schedules low-priority background thumbnail prewarming for first N clips without blocking response."""
        loop = None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        sample = [Path(p) for p in paths[:limit] if p]

        async def _warm():
            sem = asyncio.Semaphore(3)

            async def _one(fp: Path):
                async with sem:
                    try:
                        if fp.is_file():
                            await self.get_or_build_meta(fp)
                    except Exception:
                        pass

            await asyncio.gather(*(_one(fp) for fp in sample), return_exceptions=True)

        loop.create_task(_warm())
