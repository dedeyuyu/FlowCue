# -*- coding: utf-8 -*-
"""
Shared 3-Tier Thumbnail & Ambient Backdrop Cache (L1 Memory LRU + L2 Disk Cache + L3 Async Worker Pool).

Backwards-compatible synchronous APIs:
- `load_scaled_pixmap_cached(img_path, max_w=128, max_h=128)`
- `get_image_dims_cached(img_path, fallback="磁盘图")`
- `get_thumb_cache_stats()` / `clear_thumb_cache()`

Asynchronous non-blocking APIs (safe for high-density 60fps virtualized views):
- `decode_scaled_qimage(...)` (worker-safe: uses QImage/Pillow only, never QPixmap on background threads)
- `AsyncThumbLoader` / `get_async_thumb_loader()`: bounded QThreadPool, deduplicated requests,
  L2 JPEG disk cache, scope generation cancellation, and blurred ambient backdrop generation.
"""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Optional

from PyQt6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, pyqtSignal
from PyQt6.QtGui import QImage, QImageReader, QPixmap

_MAX_CACHE_ITEMS = 640
_THUMB_LRU: OrderedDict[tuple, QPixmap] = OrderedDict()
_DIMS_MAX_ITEMS = 1024
_DIMS_LRU: OrderedDict[tuple[str, int, int], str] = OrderedDict()
_STATS = {"hits": 0, "misses": 0, "disk_hits": 0, "async_jobs": 0}
_LRU_LOCK = threading.RLock()

_DISK_CACHE_LIMIT = 1500
_DISK_CACHE_DIR_OVERRIDE: Optional[Path] = None
_DISK_CLEAN_COUNTER = 0


def _default_disk_cache_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "FlowCue" / "thumb_cache"
    return Path.home() / ".flowcue_thumb_cache"


def set_disk_cache_dir(path: Optional[str | Path]) -> None:
    global _DISK_CACHE_DIR_OVERRIDE
    if path is None:
        _DISK_CACHE_DIR_OVERRIDE = None
    else:
        raw = str(path).strip()
        _DISK_CACHE_DIR_OVERRIDE = Path(raw) if raw else None


def get_disk_cache_dir() -> Optional[Path]:
    return _DISK_CACHE_DIR_OVERRIDE if _DISK_CACHE_DIR_OVERRIDE is not None else _default_disk_cache_dir()


def clear_thumb_cache(clear_disk: bool = False):
    with _LRU_LOCK:
        _THUMB_LRU.clear()
        _DIMS_LRU.clear()
        _STATS["hits"] = 0
        _STATS["misses"] = 0
        _STATS["disk_hits"] = 0
        _STATS["async_jobs"] = 0
    if clear_disk:
        d = get_disk_cache_dir()
        if d is not None and d.is_dir():
            for fp in d.glob("*.jpg"):
                try:
                    fp.unlink(missing_ok=True)
                except OSError:
                    pass


def _norm_key_path(p: Path) -> str:
    try:
        return os.path.normcase(str(p.resolve()))
    except OSError:
        return os.path.normcase(str(p))


def _l2_disk_path(norm_path: str, mtime_ns: int, fsize: int, w_lim: int, h_lim: int, blur_radius: int) -> Optional[Path]:
    d = get_disk_cache_dir()
    if d is None:
        return None
    digest = hashlib.sha1(
        f"{norm_path}|{mtime_ns}|{fsize}|{w_lim}|{h_lim}|{int(blur_radius)}".encode("utf-8", errors="ignore")
    ).hexdigest()
    return d / f"{digest}.jpg"


def _evict_disk_cache_if_needed(d: Path) -> None:
    global _DISK_CLEAN_COUNTER
    _DISK_CLEAN_COUNTER += 1
    if _DISK_CLEAN_COUNTER % 64 != 0:
        return
    try:
        files = [fp for fp in d.iterdir() if fp.is_file() and fp.suffix.lower() == ".jpg"]
        if len(files) <= _DISK_CACHE_LIMIT:
            return
        files.sort(key=lambda fp: fp.stat().st_mtime)
        to_remove = len(files) - int(_DISK_CACHE_LIMIT * 0.8)
        for fp in files[:max(0, to_remove)]:
            try:
                fp.unlink(missing_ok=True)
            except OSError:
                pass
    except Exception:
        pass


def get_image_dims_cached(img_path: str | Path, fallback: str = "磁盘图") -> str:
    """LRU-cached fast image dimension lookup keyed by (resolved_path, mtime_ns, size)."""
    raw = str(img_path or "").strip()
    if not raw:
        return fallback
    p = Path(raw)
    try:
        st = p.stat()
        if not p.is_file():
            return fallback
        key = (_norm_key_path(p), int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), int(st.st_size))
    except OSError:
        return fallback
    with _LRU_LOCK:
        cached = _DIMS_LRU.get(key)
        if cached is not None:
            _DIMS_LRU.move_to_end(key)
            return cached
    val = fallback
    try:
        reader = QImageReader(str(p))
        sz = reader.size()
        if sz.isValid() and sz.width() > 0 and sz.height() > 0:
            val = f"{sz.width()}×{sz.height()}"
    except Exception:
        val = fallback
    with _LRU_LOCK:
        _DIMS_LRU[key] = val
        _DIMS_LRU.move_to_end(key)
        while len(_DIMS_LRU) > _DIMS_MAX_ITEMS:
            _DIMS_LRU.popitem(last=False)
    return val


def get_thumb_cache_stats() -> dict:
    with _LRU_LOCK:
        return {
            "hits": _STATS["hits"],
            "misses": _STATS["misses"],
            "disk_hits": _STATS["disk_hits"],
            "async_jobs": _STATS["async_jobs"],
            "size": len(_THUMB_LRU),
            "capacity": _MAX_CACHE_ITEMS,
        }


def decode_scaled_qimage(
    img_path: str | Path,
    max_w: int = 128,
    max_h: int = 128,
    *,
    blur_radius: int = 0,
    use_disk_cache: bool = True,
) -> tuple[QImage, Optional[tuple], bool]:
    """
    Thread-safe image decode + optional Gaussian blur + L2 disk cache.
    NEVER touches QPixmap so it runs safely on QThreadPool worker threads.
    Returns `(qimage, cache_key_or_none, disk_hit)`.
    """
    raw = str(img_path or "").strip()
    if not raw:
        return QImage(), None, False
    p = Path(raw)
    try:
        st = p.stat()
        if not p.is_file():
            return QImage(), None, False
        mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
        fsize = int(st.st_size)
    except OSError:
        return QImage(), None, False

    w_lim = max(16, int(max_w or 128))
    h_lim = max(16, int(max_h or 128))
    b_rad = max(0, int(blur_radius or 0))
    norm_p = _norm_key_path(p)
    cache_key = (norm_p, mtime_ns, fsize, w_lim, h_lim, b_rad)

    disk_fp = _l2_disk_path(norm_p, mtime_ns, fsize, w_lim, h_lim, b_rad) if use_disk_cache else None
    if disk_fp is not None and disk_fp.is_file():
        try:
            qimg = QImage(str(disk_fp))
            if not qimg.isNull():
                return qimg, cache_key, True
        except Exception:
            pass

    qimg = QImage()
    if b_rad > 0:
        # Ambient blur path via Pillow so QImage stays fast & crisp
        try:
            from PIL import Image, ImageFilter, ImageOps

            with Image.open(p) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((w_lim, h_lim), Image.Resampling.BILINEAR)
                im = im.filter(ImageFilter.GaussianBlur(radius=b_rad))
                rgba = im.convert("RGBA")
                iw, ih = rgba.size
                raw_bytes = rgba.tobytes("raw", "RGBA")
                qimg = QImage(raw_bytes, iw, ih, QImage.Format.Format_RGBA8888).copy()
        except Exception:
            qimg = QImage()

    if qimg.isNull():
        try:
            reader = QImageReader(str(p))
            reader.setAutoTransform(True)
            orig_sz = reader.size()
            if orig_sz.isValid() and orig_sz.width() > 0 and orig_sz.height() > 0:
                if orig_sz.width() > w_lim or orig_sz.height() > h_lim:
                    target_sz = orig_sz.scaled(QSize(w_lim, h_lim), Qt.AspectRatioMode.KeepAspectRatio)
                    if target_sz.width() > 0 and target_sz.height() > 0:
                        reader.setScaledSize(target_sz)
            qimg = reader.read()
        except Exception:
            qimg = QImage()

    if qimg.isNull():
        try:
            from PIL import Image, ImageOps

            with Image.open(p) as im:
                im = ImageOps.exif_transpose(im)
                im.thumbnail((w_lim, h_lim), Image.Resampling.LANCZOS)
                rgba = im.convert("RGBA")
                iw, ih = rgba.size
                raw_bytes = rgba.tobytes("raw", "RGBA")
                qimg = QImage(raw_bytes, iw, ih, QImage.Format.Format_RGBA8888).copy()
        except Exception:
            qimg = QImage()

    if qimg.isNull():
        try:
            qimg.loadFromData(p.read_bytes())
        except Exception:
            qimg = QImage()

    if not qimg.isNull() and (qimg.width() > w_lim or qimg.height() > h_lim):
        qimg = qimg.scaled(
            w_lim,
            h_lim,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )

    if not qimg.isNull() and disk_fp is not None:
        try:
            disk_fp.parent.mkdir(parents=True, exist_ok=True)
            tmp_fp = disk_fp.with_name(f"{disk_fp.stem}.{os.getpid()}.{threading.get_ident()}.tmp.jpg")
            if qimg.save(str(tmp_fp), "JPG", 88):
                tmp_fp.replace(disk_fp)
                _evict_disk_cache_if_needed(disk_fp.parent)
            else:
                tmp_fp.unlink(missing_ok=True)
        except Exception:
            pass

    return qimg, cache_key, False


def _store_l1_pixmap(cache_key: tuple, pix: QPixmap) -> None:
    if pix.isNull():
        return
    with _LRU_LOCK:
        _THUMB_LRU[cache_key] = pix
        _THUMB_LRU.move_to_end(cache_key)
        while len(_THUMB_LRU) > _MAX_CACHE_ITEMS:
            _THUMB_LRU.popitem(last=False)


def _lookup_l1_pixmap(cache_key: tuple) -> Optional[QPixmap]:
    with _LRU_LOCK:
        cached = _THUMB_LRU.get(cache_key)
        if cached is not None:
            _THUMB_LRU.move_to_end(cache_key)
            _STATS["hits"] += 1
            return cached
        return None


def _build_cache_key(img_path: str | Path, max_w: int = 128, max_h: int = 128, blur_radius: int = 0) -> Optional[tuple]:
    raw = str(img_path or "").strip()
    if not raw:
        return None
    p = Path(raw)
    try:
        st = p.stat()
        if not p.is_file():
            return None
        mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
        fsize = int(st.st_size)
    except OSError:
        return None
    w_lim = max(16, int(max_w or 128))
    h_lim = max(16, int(max_h or 128))
    b_rad = max(0, int(blur_radius or 0))
    return (_norm_key_path(p), mtime_ns, fsize, w_lim, h_lim, b_rad)


def load_scaled_pixmap_cached(img_path: str | Path, max_w: int = 128, max_h: int = 128, *, blur_radius: int = 0) -> QPixmap:
    """Synchronous 2-tier cached thumbnail loader (L1 Memory -> L2 Disk -> Decode)."""
    cache_key = _build_cache_key(img_path, max_w, max_h, blur_radius)
    if cache_key is None:
        return QPixmap()

    cached = _lookup_l1_pixmap(cache_key)
    if cached is not None:
        return cached

    with _LRU_LOCK:
        _STATS["misses"] += 1

    qimg, built_key, disk_hit = decode_scaled_qimage(
        img_path,
        max_w=max_w,
        max_h=max_h,
        blur_radius=blur_radius,
        use_disk_cache=True,
    )
    if qimg.isNull():
        return QPixmap()

    if disk_hit:
        with _LRU_LOCK:
            _STATS["disk_hits"] += 1

    pix = QPixmap.fromImage(qimg)
    _store_l1_pixmap(built_key or cache_key, pix)
    return pix


class _DecodeRunnable(QRunnable):
    def __init__(self, loader: "AsyncThumbLoader", img_path: str, max_w: int, max_h: int, blur_radius: int, cache_key: tuple):
        super().__init__()
        self.loader = loader
        self.img_path = img_path
        self.max_w = max_w
        self.max_h = max_h
        self.blur_radius = blur_radius
        self.cache_key = cache_key

    def run(self):
        qimg = QImage()
        disk_hit = False
        try:
            qimg, _k, disk_hit = decode_scaled_qimage(
                self.img_path,
                max_w=self.max_w,
                max_h=self.max_h,
                blur_radius=self.blur_radius,
                use_disk_cache=True,
            )
        except Exception:
            qimg = QImage()
        try:
            self.loader._decoded_signal.emit(self.cache_key, qimg, bool(disk_hit))
        except RuntimeError:
            pass


class AsyncThumbLoader(QObject):
    """Non-blocking L1+L2+QThreadPool thumbnail & ambient backdrop loader with generation cancellation."""

    _decoded_signal = pyqtSignal(object, QImage, bool)

    def __init__(self, max_workers: Optional[int] = None, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(max_workers or min(4, max(2, os.cpu_count() or 2)))
        self._generations: dict[str, int] = {}
        # cache_key -> list[(scope, generation, callback_key, callback)]
        self._waiters: dict[tuple, list[tuple[str, int, Any, Callable[[Any, QPixmap], Any]]]] = {}
        self._in_flight: set[tuple] = set()
        self._decoded_signal.connect(self._on_worker_decoded)

    def bump_generation(self, scope: str = "default") -> int:
        sc = str(scope or "default")
        nxt = int(self._generations.get(sc, 0)) + 1
        self._generations[sc] = nxt
        return nxt

    def current_generation(self, scope: str = "default") -> int:
        return int(self._generations.get(str(scope or "default"), 0))

    def request(
        self,
        img_path: str | Path,
        max_w: int = 128,
        max_h: int = 128,
        *,
        scope: str = "default",
        generation: Optional[int] = None,
        blur_radius: int = 0,
        key: Any = None,
        on_ready: Optional[Callable[[Any, QPixmap], Any]] = None,
    ) -> Optional[QPixmap]:
        cache_key = _build_cache_key(img_path, max_w, max_h, blur_radius)
        if cache_key is None:
            return None

        cached = _lookup_l1_pixmap(cache_key)
        if cached is not None:
            return cached

        with _LRU_LOCK:
            _STATS["misses"] += 1

        sc = str(scope or "default")
        gen = self.current_generation(sc) if generation is None else int(generation)
        cb_key = str(img_path) if key is None else key
        if callable(on_ready):
            self._waiters.setdefault(cache_key, []).append((sc, gen, cb_key, on_ready))

        if cache_key not in self._in_flight:
            self._in_flight.add(cache_key)
            with _LRU_LOCK:
                _STATS["async_jobs"] += 1
            job = _DecodeRunnable(
                self,
                str(img_path),
                max(16, int(max_w or 128)),
                max(16, int(max_h or 128)),
                max(0, int(blur_radius or 0)),
                cache_key,
            )
            self._pool.start(job)
        return None

    def request_blurred_backdrop(
        self,
        img_path: str | Path,
        max_w: int = 480,
        max_h: int = 270,
        blur_radius: int = 18,
        *,
        scope: str = "backdrop",
        generation: Optional[int] = None,
        key: Any = None,
        on_ready: Optional[Callable[[Any, QPixmap], Any]] = None,
    ) -> Optional[QPixmap]:
        return self.request(
            img_path,
            max_w=max_w,
            max_h=max_h,
            scope=scope,
            generation=generation,
            blur_radius=blur_radius,
            key=key,
            on_ready=on_ready,
        )

    def _on_worker_decoded(self, cache_key: tuple, qimg: QImage, disk_hit: bool) -> None:
        self._in_flight.discard(cache_key)
        waiters = self._waiters.pop(cache_key, [])
        if qimg.isNull():
            return
        if disk_hit:
            with _LRU_LOCK:
                _STATS["disk_hits"] += 1
        pix = QPixmap.fromImage(qimg)
        _store_l1_pixmap(cache_key, pix)
        for sc, gen, cb_key, cb in waiters:
            if gen != self.current_generation(sc):
                continue
            try:
                cb(cb_key, pix)
            except Exception:
                pass

    def wait_for_done(self, timeout_ms: int = 3000) -> bool:
        return bool(self._pool.waitForDone(int(timeout_ms)))

    def shutdown(self, timeout_ms: int = 1500) -> None:
        self._waiters.clear()
        self._in_flight.clear()
        try:
            self._pool.waitForDone(int(timeout_ms))
        except Exception:
            pass


_GLOBAL_ASYNC_LOADER: Optional[AsyncThumbLoader] = None


def get_async_thumb_loader() -> AsyncThumbLoader:
    global _GLOBAL_ASYNC_LOADER
    if _GLOBAL_ASYNC_LOADER is None:
        _GLOBAL_ASYNC_LOADER = AsyncThumbLoader()
    return _GLOBAL_ASYNC_LOADER


def video_cover_cache_key(file_path: str | Path | None) -> Optional[tuple[str, int, int]]:
    """Normalized (normcase_resolved_path, mtime_ns, size_bytes) key shared with VisualReviewTabWidget."""
    if not file_path:
        return None
    try:
        p = Path(file_path)
        if not p.is_file():
            return None
        st = p.stat()
        if st.st_size <= 0:
            return None
        return (_norm_key_path(p), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None


def _is_qimage_nearly_black(img: QImage, threshold: float = 4.0) -> bool:
    if img is None or img.isNull():
        return True
    try:
        tiny = img.scaled(24, 24, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
        gray = tiny.convertToFormat(QImage.Format.Format_Grayscale8)
        ptr = gray.bits()
        if ptr is None:
            return False
        ptr.setsize(gray.sizeInBytes())
        raw = bytes(ptr)
        if not raw:
            return False
        return (sum(raw) / len(raw)) < threshold
    except Exception:
        return False


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
    except Exception:
        try:
            if "tmp" in locals() and tmp.exists():
                tmp.unlink(missing_ok=True)
        except OSError:
            pass


def extract_video_first_frame_and_meta(
    file_path: str | Path,
    *,
    max_edge: int = 640,
    cache_key: Optional[tuple[str, int, int]] = None,
) -> tuple[Optional[QImage], dict[str, Any]]:
    """Worker-safe extractor for a video's first non-black frame + (duration, width, height).

    Shares the `vr_hd2_*.jpg` + `.json` disk cache with VisualReviewTabWidget:
      1. L2 disk cache hit -> instant QImage + metadata.
      2. OpenCV (`cv2.VideoCapture`) when available and able to decode the codec.
      3. Single-process FFmpeg fallback (same path used by VisualReviewTabWidget in frozen builds;
         extracts cover via image2pipe and parses Duration & WxH from stderr in one spawn, with one
         quick `-ss 0.5` retry when frame 0 is solid black).
    """
    import json as _json
    import re as _re
    import subprocess as _subprocess
    import sys as _sys

    qimg: Optional[QImage] = None
    meta: dict[str, Any] = {"duration": 0.0, "width": 0, "height": 0}
    fp_str = str(file_path or "").strip()
    if not fp_str:
        return None, meta
    try:
        key = cache_key or video_cover_cache_key(fp_str)
        if key is None:
            return None, meta
        norm_key = (os.path.normcase(str(key[0])), int(key[1]), int(key[2]))
        meta["size_bytes"] = int(norm_key[2])

        disk_jpg: Optional[Path] = None
        d = get_disk_cache_dir()
        if d is not None:
            try:
                d.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha1(
                    f"vr_hd2|{norm_key[0]}|{norm_key[1]}|{norm_key[2]}".encode("utf-8", errors="ignore")
                ).hexdigest()
                disk_jpg = d / f"vr_hd2_{digest}.jpg"
            except Exception:
                disk_jpg = None

        meta_json = disk_jpg.with_suffix(".json") if disk_jpg is not None else None
        if disk_jpg is not None and disk_jpg.is_file():
            cached_img = QImage(str(disk_jpg))
            if not cached_img.isNull():
                qimg = cached_img
        if meta_json is not None and meta_json.is_file():
            try:
                m_cached = _json.loads(meta_json.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(m_cached, dict):
                    meta["duration"] = float(m_cached.get("duration") or 0.0)
                    meta["width"] = int(m_cached.get("width") or 0)
                    meta["height"] = int(m_cached.get("height") or 0)
            except Exception:
                pass

        if qimg is not None and meta["duration"] > 0 and meta["width"] > 0:
            return qimg, meta

        # Path A: OpenCV (fast when codec & videoio backend are supported)
        try:
            import cv2 as _cv2
        except Exception:
            _cv2 = None
        if _cv2 is not None:
            cap = None
            try:
                cap = _cv2.VideoCapture(fp_str)
                if cap is not None and cap.isOpened():
                    fps = float(cap.get(_cv2.CAP_PROP_FPS) or 0.0)
                    frames = float(cap.get(_cv2.CAP_PROP_FRAME_COUNT) or 0.0)
                    w = int(cap.get(_cv2.CAP_PROP_FRAME_WIDTH) or 0)
                    h = int(cap.get(_cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                    if w > 0 and h > 0:
                        meta["width"] = w
                        meta["height"] = h
                    if fps > 0.1 and frames > 0:
                        meta["duration"] = frames / fps
                    if qimg is None:
                        best_frame = None
                        for _ in range(6):
                            ok, frame = cap.read()
                            if not ok or frame is None or frame.size == 0:
                                break
                            if best_frame is None:
                                best_frame = frame
                            if float(frame.mean()) >= 3.0:
                                best_frame = frame
                                break
                        if best_frame is not None:
                            fh, fw = best_frame.shape[:2]
                            if meta["width"] <= 0 or meta["height"] <= 0:
                                meta["width"] = int(fw)
                                meta["height"] = int(fh)
                            rgb = _cv2.cvtColor(best_frame, _cv2.COLOR_BGR2RGB)
                            rh, rw, ch = rgb.shape
                            tmp_img = QImage(rgb.data, rw, rh, ch * rw, QImage.Format.Format_RGB888).copy()
                            if not tmp_img.isNull():
                                qimg = tmp_img.scaled(
                                    max_edge,
                                    max_edge,
                                    Qt.AspectRatioMode.KeepAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation,
                                )
                                if disk_jpg is not None:
                                    try:
                                        from PyQt6.QtCore import QBuffer, QIODevice
                                        buf = QBuffer()
                                        buf.open(QIODevice.OpenModeFlag.WriteOnly)
                                        if qimg.save(buf, "JPG", 85):
                                            _atomic_write_bytes(disk_jpg, bytes(buf.data()))
                                        buf.close()
                                    except Exception:
                                        pass
            except Exception:
                pass
            finally:
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass

        # Path B: Single-process FFmpeg fallback (handles HEVC/AV1/frozen builds/Unicode paths cleanly)
        if qimg is None or meta["duration"] <= 0 or meta["width"] <= 0:
            try:
                from services.ffmpeg_helper import FFmpegHelper

                ffmpeg = FFmpegHelper.get_ffmpeg_path()
                if ffmpeg:
                    cflags = _subprocess.CREATE_NO_WINDOW if _sys.platform == "win32" else 0
                    scale_lim = max(320, min(640, int(max_edge)))
                    re_dur = _re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
                    re_dim = _re.compile(r"Video:[^\r\n]*?,\s*(\d{2,5})x(\d{2,5})\b")
                    re_dim_fb = _re.compile(r"Video:[^\r\n]*?\b([1-9]\d{1,4})x([1-9]\d{1,4})\b")

                    def _run_ff(seek_sec: float = 0.0):
                        cmd = [ffmpeg, "-hide_banner", "-loglevel", "info", "-y", "-threads", "1"]
                        if seek_sec > 0:
                            cmd += ["-ss", f"{seek_sec:.2f}"]
                        cmd += [
                            "-i", fp_str,
                            "-frames:v", "1",
                            "-vf", f"scale='min({scale_lim},iw)':-2",
                            "-f", "image2pipe",
                            "-vcodec", "mjpeg",
                            "-q:v", "4",
                            "pipe:1",
                        ]
                        return _subprocess.run(cmd, capture_output=True, timeout=8, creationflags=cflags)

                    fr = _run_ff(0.0)
                    if fr.stderr:
                        err_txt = fr.stderr.decode("utf-8", errors="ignore")
                        if meta["duration"] <= 0:
                            md = re_dur.search(err_txt)
                            if md:
                                meta["duration"] = int(md.group(1)) * 3600 + int(md.group(2)) * 60 + float(md.group(3))
                        if meta["width"] <= 0 or meta["height"] <= 0:
                            msz = re_dim.search(err_txt) or re_dim_fb.search(err_txt)
                            if msz:
                                meta["width"] = int(msz.group(1))
                                meta["height"] = int(msz.group(2))
                    if qimg is None and fr.returncode == 0 and fr.stdout:
                        loaded = QImage.fromData(fr.stdout, "JPG")
                        jpg_bytes = fr.stdout
                        if not loaded.isNull() and _is_qimage_nearly_black(loaded) and meta["duration"] > 0.6:
                            fr2 = _run_ff(0.5)
                            if fr2.returncode == 0 and fr2.stdout:
                                loaded2 = QImage.fromData(fr2.stdout, "JPG")
                                if not loaded2.isNull():
                                    loaded = loaded2
                                    jpg_bytes = fr2.stdout
                        if not loaded.isNull():
                            qimg = loaded
                            if disk_jpg is not None:
                                _atomic_write_bytes(disk_jpg, jpg_bytes)
            except Exception:
                pass

        if meta_json is not None and (meta["duration"] > 0 or meta["width"] > 0):
            _atomic_write_bytes(
                meta_json,
                _json.dumps(
                    {"duration": meta["duration"], "width": meta["width"], "height": meta["height"]}
                ).encode("utf-8"),
            )
    except Exception:
        pass
    return qimg, meta
