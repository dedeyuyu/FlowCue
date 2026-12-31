# -*- coding: utf-8 -*-
"""
「👁️ 快速审核」FlowCue 原生 PyQt6 工作台 (Native Visual Review + AI Video Audit)

特性：
- 100% 原生 PyQt6 实现（秒开、零 Electron 额外进程占用、无 Win32 嵌入焦点割裂）。
- 完整支持 FlowCue 单任务载入、总目录按项目分套载入，以及导入任意外部文件夹（按钮选择或直接拖入）。
- 异步 OpenCV + 磁盘缓存极速封面网格；单共享 QMediaPlayer 悬停/点选即时倍速预览（1x/2x/4x，含声音开关）；
  双击弹出高清大图逐帧播放器（进度拖动、快捷键、上一条/下一条、即时改标写备注）。
- 原生接入 Antigravity CLI + 专属技能 + FlowCue MCP：
  • 顶栏「🤖 AI 审核」开关与一键「🚀 AI 审核当前套 / 全部套」入队；
  • AI 逐片审核后自动写入「✅ 通过」/「🔧 待返修」标签及具体返修原因备注到 `flowcue_review.json`，界面实时刷新；
  • 一键「🔧 汇总全部待返修」与状态筛选栏（全部 / 待返修 / 通过 / 未审 / 暂缓 + 跨全部任务汇总），快速定位所有待返修片段。
- 删除操作全部先卸载播放器句柄再安全移入 Windows 系统回收站，绝不误删且不触发文件占用报错。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from collections import OrderedDict
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any

from PyQt6.QtCore import (
    QEvent,
    QObject,
    QRunnable,
    QSettings,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import QAction, QColor, QCursor, QGuiApplication, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSplitter,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from services.quick_review_store import (
    STATUS_APPROVED,
    STATUS_DEFERRED,
    STATUS_LABELS,
    STATUS_REJECTED,
    STATUS_REWORK,
    STATUS_UNREVIEWED,
    collect_suite_review_items,
    discover_suites_from_folder,
    filter_review_items,
    flip_video_horizontal,
    is_flip_only_item,
    is_flip_only_note,
    is_safe_local_dir,
    keep_repeat_variant_and_clean_siblings,
    move_file_to_defer_folder,
    move_file_to_recycle_bin,
    normalize_review_status,
    save_suite_review_updates,
    summarize_review_items,
)

try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PyQt6.QtMultimediaWidgets import QVideoWidget
    HAS_QTMULTIMEDIA = True
except Exception:
    HAS_QTMULTIMEDIA = False
    QAudioOutput = None
    QMediaPlayer = None
    QVideoWidget = None

try:
    import cv2
except Exception:
    cv2 = None


def _format_task_combo_label(p, p_path: str, ws_name: str = "", multi_ws: bool = False) -> str:
    """格式化「快速审核」任务下拉项文本：序号严格前置、项目名居中、多工作区标识后置。"""
    is_dict = isinstance(p, dict)
    idx_str = str(p.get("index_str", "") or "").strip() if is_dict else ""
    col1 = str(p.get("col1", "") or "").strip() if is_dict else ""
    col7 = str(p.get("col7", "") or "").strip() if is_dict else ""

    base_dir_name = os.path.basename(str(p_path or "").rstrip("\\/"))
    if not idx_str and base_dir_name:
        m_lead = re.match(r"^(\d+)(?:[_\-\s·]|$)", base_dir_name)
        if m_lead:
            idx_str = m_lead.group(1)

    main_name = col1
    if col7:
        main_name = f"{main_name} - {col7}".strip(" -") if main_name else col7
    if not main_name:
        main_name = base_dir_name or "未命名任务"

    if idx_str:
        stripped = re.sub(rf"^{re.escape(idx_str)}(?:[_\-\s·]+|$)", "", main_name).strip()
        if stripped:
            base = f"{idx_str} · {stripped}"
        else:
            base = f"{idx_str} · {main_name}" if not main_name.startswith(idx_str) else main_name
    else:
        base = main_name

    if multi_ws and ws_name:
        return f"{base} [{ws_name}]"
    return base


def _format_duration_mmss(seconds: float) -> str:
    sec = max(0, int(round(float(seconds or 0.0))))
    m, s = divmod(sec, 60)
    return f"{m:02d}:{s:02d}"


def _format_size_mb(size_bytes: int) -> str:
    b = max(0, int(size_bytes or 0))
    if b < 1024 * 1024:
        return f"{max(1, b // 1024)} KB"
    return f"{b / (1024 * 1024):.1f} MB"


def _open_path_in_explorer(target_path: str) -> None:
    if not target_path:
        return
    p = Path(target_path)
    try:
        if sys.platform == "win32":
            if p.is_file():
                subprocess.Popen(["explorer", f"/select,{str(p)}"])
            elif p.is_dir():
                os.startfile(str(p))
        else:
            from PyQt6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p if p.is_dir() else p.parent)))
    except Exception:
        pass


# ── Asynchronous Video First-Frame Cover + Metadata Cache & Workers ────────────────────

# Cache entry: (cover_pixmap, meta_dict)
_VR_MEM_CACHE: OrderedDict[tuple[str, int, int], tuple[QPixmap, dict[str, Any]]] = OrderedDict()
_VR_MEM_CACHE_MAX = 480
_RE_FFMPEG_DUR = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_RE_FFMPEG_DIM = re.compile(r"Video:[^\r\n]*?\b(\d{2,5})x(\d{2,5})\b")


def _media_cache_key_from_item(item: dict[str, Any]) -> tuple[str, int, int] | None:
    """Zero-syscall cache key using already-scanned item metadata (avoids Path.stat() on GUI thread)."""
    fp = str(item.get("file_path") or "")
    sz = int(item.get("size_bytes") or 0)
    mt = float(item.get("mtime") or 0.0)
    if fp and sz > 0 and mt > 0:
        return (os.path.normcase(fp), int(round(mt * 1000)), sz)
    return _media_cache_key(fp)


def _media_cache_key(file_path: str) -> tuple[str, int, int] | None:
    try:
        p = Path(file_path)
        st = p.stat()
        if not p.is_file() or st.st_size <= 0:
            return None
        return (os.path.normcase(str(p.resolve())), int(round(float(st.st_mtime) * 1000)), int(st.st_size))
    except OSError:
        return None


def _invalidate_mem_cache_for_path(file_path: str) -> None:
    try:
        norm = os.path.normcase(str(Path(file_path).resolve()))
    except Exception:
        norm = os.path.normcase(str(file_path or ""))
    stale_keys = [k for k in list(_VR_MEM_CACHE.keys()) if k and k[0] == norm]
    for k in stale_keys:
        _VR_MEM_CACHE.pop(k, None)


def _get_disk_thumb_path(key: tuple[str, int, int]) -> Path | None:
    try:
        from services.thumb_cache import get_disk_cache_dir
        d = get_disk_cache_dir()
        if d is None:
            return None
        d.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha1(f"vr_hd2|{key[0]}|{key[1]}|{key[2]}".encode("utf-8", errors="ignore")).hexdigest()
        return d / f"vr_hd2_{digest}.jpg"
    except Exception:
        return None


def _extract_cover_and_meta_fast(
    file_path: str,
    media_type: str = "video",
    *,
    max_edge: int = 640,
    cache_key: tuple[str, int, int] | None = None,
) -> tuple[QImage | None, dict[str, Any]]:
    """Extracts crisp first-frame cover + duration/resolution in a SINGLE fast worker call.
    Uses disk cache first, then OpenCV (dev) or single-process FFmpeg (frozen exe; zero extra ffprobe spawn!).
    """
    qimg: QImage | None = None
    meta: dict[str, Any] = {"duration": 0.0, "width": 0, "height": 0}
    try:
        key = cache_key or _media_cache_key(file_path)
        disk_jpg = _get_disk_thumb_path(key) if key else None
        if media_type == "image":
            img = QImage(file_path)
            if not img.isNull():
                meta["width"] = img.width()
                meta["height"] = img.height()
                qimg = img.scaled(max_edge, max_edge, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            return qimg, meta

        meta_json = disk_jpg.with_suffix(".json") if disk_jpg is not None else None
        if disk_jpg and disk_jpg.is_file():
            cached_img = QImage(str(disk_jpg))
            if not cached_img.isNull():
                qimg = cached_img
        if meta_json and meta_json.is_file():
            try:
                import json as _json
                m_cached = _json.loads(meta_json.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(m_cached, dict):
                    meta["duration"] = float(m_cached.get("duration") or 0.0)
                    meta["width"] = int(m_cached.get("width") or 0)
                    meta["height"] = int(m_cached.get("height") or 0)
            except Exception:
                pass

        if qimg is not None and meta["duration"] > 0 and meta["width"] > 0:
            return qimg, meta

        # Path A: OpenCV when available (dev / non-frozen)
        if cv2 is not None:
            cap = None
            try:
                cap = cv2.VideoCapture(file_path)
                if cap is not None and cap.isOpened():
                    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
                    frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
                    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
                    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                    if w > 0 and h > 0:
                        meta["width"] = w
                        meta["height"] = h
                    if fps > 0.1 and frames > 0:
                        meta["duration"] = frames / fps

                    if qimg is None:
                        best_frame = None
                        for f_idx in ([0, 3] if frames > 4 else [0]):
                            if f_idx > 0:
                                cap.set(cv2.CAP_PROP_POS_FRAMES, f_idx)
                            ok, frame = cap.read()
                            if ok and frame is not None and frame.size > 0:
                                best_frame = frame
                                if float(frame.mean()) > 5.0:
                                    break
                        if best_frame is not None:
                            rgb = cv2.cvtColor(best_frame, cv2.COLOR_BGR2RGB)
                            fh, fw, ch = rgb.shape
                            tmp_img = QImage(rgb.data, fw, fh, ch * fw, QImage.Format.Format_RGB888).copy()
                            qimg = tmp_img.scaled(
                                max_edge,
                                max_edge,
                                Qt.AspectRatioMode.KeepAspectRatio,
                                Qt.TransformationMode.SmoothTransformation,
                            )
                            if disk_jpg is not None:
                                try:
                                    qimg.save(str(disk_jpg), "JPG", 85)
                                except Exception:
                                    pass
            finally:
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass

        # Path B: Single-process FFmpeg (primary in frozen FlowCue.exe — extracts cover + parses Duration & WxH from stderr in ONE spawn!)
        if qimg is None or meta["duration"] <= 0 or meta["width"] <= 0:
            try:
                from services.ffmpeg_helper import FFmpegHelper

                cflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                ffmpeg = FFmpegHelper.get_ffmpeg_path()
                if ffmpeg:
                    cmd = [
                        ffmpeg,
                        "-hide_banner",
                        "-loglevel", "info",
                        "-y",
                        "-threads", "1",
                        "-i", file_path,
                        "-frames:v", "1",
                        "-vf", f"scale='min(420,iw)':-2",
                        "-f", "image2pipe",
                        "-vcodec", "mjpeg",
                        "-q:v", "4",
                        "pipe:1",
                    ]
                    fr = subprocess.run(
                        cmd,
                        capture_output=True,
                        timeout=7,
                        creationflags=cflags,
                    )
                    if fr.stderr:
                        err_txt = fr.stderr.decode("utf-8", errors="ignore")
                        if meta["duration"] <= 0:
                            md = _RE_FFMPEG_DUR.search(err_txt)
                            if md:
                                meta["duration"] = int(md.group(1)) * 3600 + int(md.group(2)) * 60 + float(md.group(3))
                        if meta["width"] <= 0 or meta["height"] <= 0:
                            msz = _RE_FFMPEG_DIM.search(err_txt)
                            if msz:
                                meta["width"] = int(msz.group(1))
                                meta["height"] = int(msz.group(2))
                    if qimg is None and fr.returncode == 0 and fr.stdout:
                        loaded = QImage.fromData(fr.stdout, "JPG")
                        if not loaded.isNull():
                            qimg = loaded
                            if disk_jpg is not None:
                                try:
                                    tmp_jpg = disk_jpg.with_suffix(".jpg.tmp")
                                    tmp_jpg.write_bytes(fr.stdout)
                                    os.replace(str(tmp_jpg), str(disk_jpg))
                                except Exception:
                                    pass
            except Exception:
                pass

        if meta_json is not None and (meta["duration"] > 0 or meta["width"] > 0):
            try:
                import json as _json
                tmp_meta = meta_json.with_suffix(".json.tmp")
                tmp_meta.write_text(_json.dumps(meta), encoding="utf-8")
                os.replace(str(tmp_meta), str(meta_json))
            except Exception:
                pass
    except Exception:
        pass
    return qimg, meta


_is_flip_only_note = is_flip_only_note


class _CircularSpinnerWidget(QWidget):
    """Lightweight QPainter rotating circular loading ring (zero external assets, 60fps smooth)."""

    def __init__(self, size: int = 44, parent=None):
        super().__init__(parent)
        self._angle = 0
        self.setFixedSize(size, size)
        self._timer = QTimer(self)
        self._timer.setInterval(28)
        self._timer.timeout.connect(self._step)

    def start(self):
        if not self._timer.isActive():
            self._timer.start()

    def stop(self):
        if self._timer.isActive():
            self._timer.stop()

    def _step(self):
        self._angle = (self._angle + 10) % 360
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        margin = 5
        rect = self.rect().adjusted(margin, margin, -margin, -margin)
        track_pen = QPen(QColor("#E6CCB2"), 4)
        p.setPen(track_pen)
        p.drawEllipse(rect)
        arc_pen = QPen(QColor("#6C5CE7"), 4)
        arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(arc_pen)
        p.drawArc(rect, -self._angle * 16, 110 * 16)
        p.end()


class _LoadingOverlayPage(QWidget):
    """Centered circular spinner + progress bar shown while async loading & pre-warming suites."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("background: #FAF6F1;")
        outer = QVBoxLayout(self)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        card = QFrame()
        card.setFixedWidth(400)
        card.setStyleSheet(
            "QFrame { background: #FFFDF9; border: 1px solid #E6CCB2; border-radius: 14px; }"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(28, 26, 28, 26)
        lay.setSpacing(12)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.spinner = _CircularSpinnerWidget(48, card)
        lay.addWidget(self.spinner, 0, Qt.AlignmentFlag.AlignCenter)

        self.lbl_title = QLabel("正在载入快速审核任务...")
        self.lbl_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_title.setStyleSheet("font-size: 15px; font-weight: bold; color: #3B281E; border: none;")
        lay.addWidget(self.lbl_title)

        self.progress = QProgressBar()
        self.progress.setFixedHeight(10)
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 0)  # indeterminate until total known
        self.progress.setStyleSheet(
            "QProgressBar { background: #EFE6DD; border: none; border-radius: 5px; }"
            "QProgressBar::chunk { background: #6C5CE7; border-radius: 5px; }"
        )
        lay.addWidget(self.progress)

        self.lbl_detail = QLabel("请稍候，正在扫描目录并预热首帧封面，加载完成后切换零卡顿...")
        self.lbl_detail.setWordWrap(True)
        self.lbl_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_detail.setStyleSheet("font-size: 12px; color: #7F5A43; border: none;")
        lay.addWidget(self.lbl_detail)

        outer.addWidget(card, 0, Qt.AlignmentFlag.AlignCenter)

    def start_loading(self, title: str = "正在载入快速审核任务...", detail: str = "正在扫描目录..."):
        self.lbl_title.setText(title)
        self.lbl_detail.setText(detail)
        self.progress.setRange(0, 0)
        self.spinner.start()

    def set_progress(self, current: int, total: int, detail: str):
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(max(0, min(total, current)))
        else:
            self.progress.setRange(0, 0)
        self.lbl_detail.setText(detail)

    def stop_loading(self):
        self.spinner.stop()


class _LoadSuitesSignals(QObject):
    progress = pyqtSignal(int, int, int, str)  # load_gen, cur, total, detail
    finished = pyqtSignal(int, bool, list, dict)  # load_gen, append, suites_list, preloaded_map(norm_fp -> (ck, QImage|None, meta))


class _LoadSuitesTask(QRunnable):
    """Background worker that scans folders + review JSONs AND pre-warms initial first-frame covers
    so switching between tasks afterwards is instantaneous (<1ms, zero UI freeze!).
    """

    def __init__(self, load_gen: int, folder_paths: list[str], append: bool, signals: _LoadSuitesSignals):
        super().__init__()
        self.setAutoDelete(True)
        self.load_gen = load_gen
        self.folder_paths = list(folder_paths)
        self.append = bool(append)
        self.signals = signals

    def run(self):
        suites_out: list[dict[str, Any]] = []
        preloaded: dict[str, tuple[tuple[str, int, int] | None, QImage | None, dict[str, Any]]] = {}
        try:
            discovered: list[dict[str, Any]] = []
            seen_dirs: set[str] = set()
            for fp in self.folder_paths:
                for st in discover_suites_from_folder(fp, include_images=False, include_files=True):
                    norm_d = os.path.normcase(os.path.abspath(st["suite_dir"]))
                    if norm_d not in seen_dirs:
                        seen_dirs.add(norm_d)
                        discovered.append(st)

            n_suites = len(discovered)
            for idx, st in enumerate(discovered, start=1):
                try:
                    self.signals.progress.emit(self.load_gen, idx, max(1, n_suites * 2), f"正在扫描任务 ({idx}/{n_suites})：{st['suite_name']}")
                except RuntimeError:
                    return
                sd = st["suite_dir"]
                items = collect_suite_review_items(
                    sd,
                    suite_name=st["suite_name"],
                    include_images=False,
                    precollected_files=st.get("_files"),
                )
                suites_out.append({
                    "suite_dir": sd,
                    "suite_name": st["suite_name"],
                    "is_flowcue_project": bool(st.get("is_flowcue_project")),
                    "items": items,
                })

            # Pre-warm first 2 covers per suite (capped at 16 suites -> <= 32 clips total) so switching tasks shows crisp covers IMMEDIATELY!
            warm_targets: list[dict[str, Any]] = []
            for s in suites_out[:16]:
                for it in (s.get("items") or [])[:2]:
                    warm_targets.append(it)

            total_steps = n_suites + len(warm_targets)
            done_warm = 0

            def _warm_one(it: dict[str, Any]):
                fp = it["file_path"]
                ck = _media_cache_key_from_item(it)
                qimg, meta = _extract_cover_and_meta_fast(fp, it.get("media_type", "video"), cache_key=ck)
                return os.path.normcase(fp), ck, qimg, meta, it.get("file_name", "")

            if warm_targets:
                with ThreadPoolExecutor(max_workers=3) as ex:
                    for norm_fp, ck, qimg, meta, fname in ex.map(_warm_one, warm_targets):
                        done_warm += 1
                        if qimg is not None:
                            preloaded[norm_fp] = (ck, qimg, meta)
                        try:
                            self.signals.progress.emit(
                                self.load_gen,
                                n_suites + done_warm,
                                max(1, total_steps),
                                f"正在预热首帧封面 ({done_warm}/{len(warm_targets)})：{fname}",
                            )
                        except RuntimeError:
                            return
        except Exception:
            pass

        try:
            self.signals.finished.emit(self.load_gen, self.append, suites_out, preloaded)
        except RuntimeError:
            pass


class _ThumbWorkerSignals(QObject):
    ready = pyqtSignal(int, str, object, object, dict)  # generation, file_path, cache_key, cover_QImage|None, meta


class _FlipWorkerSignals(QObject):
    finished = pyqtSignal(str, bool, str, bool)  # file_path, ok, err_msg, is_batch
    batch_progress = pyqtSignal(int, int, str)    # done_idx, total, file_name
    batch_done = pyqtSignal(int, int, list)       # ok_count, fail_count, errors


class _FlipVideoTask(QRunnable):
    """Background worker for single-clip FFmpeg horizontal mirror flip (never freezes UI)."""

    def __init__(self, file_path: str, signals: _FlipWorkerSignals):
        super().__init__()
        self.setAutoDelete(True)
        self.file_path = file_path
        self.signals = signals

    def run(self):
        ok, err = flip_video_horizontal(self.file_path, backup=True)
        try:
            self.signals.finished.emit(self.file_path, bool(ok), str(err or ""), False)
        except RuntimeError:
            pass


class _BatchFlipVideosTask(QRunnable):
    """Background worker for batch flipping all AI-flagged mirror-reversed clips."""

    def __init__(self, items: list[dict[str, Any]], signals: _FlipWorkerSignals):
        super().__init__()
        self.setAutoDelete(True)
        self.items = list(items or [])
        self.signals = signals

    def run(self):
        ok_cnt = 0
        fail_cnt = 0
        errors: list[str] = []
        total = len(self.items)
        for idx, it in enumerate(self.items, start=1):
            fp = str(it.get("file_path") or "")
            fname = str(it.get("file_name") or Path(fp).name)
            try:
                self.signals.batch_progress.emit(idx, total, fname)
            except RuntimeError:
                return
            ok, err = flip_video_horizontal(fp, backup=True)
            if ok:
                ok_cnt += 1
            else:
                fail_cnt += 1
                errors.append(f"{fname}: {err}")
            try:
                self.signals.finished.emit(fp, bool(ok), str(err or ""), True)
            except RuntimeError:
                return
        try:
            self.signals.batch_done.emit(ok_cnt, fail_cnt, errors)
        except RuntimeError:
            pass


class _VideoMetaThumbTask(QRunnable):
    """Extracts crisp first-frame HD cover + duration/resolution metadata off the GUI thread."""

    def __init__(
        self,
        generation: int,
        file_path: str,
        media_type: str,
        signals: _ThumbWorkerSignals,
        *,
        cache_key: tuple[str, int, int] | None = None,
    ):
        super().__init__()
        self.setAutoDelete(True)
        self.generation = generation
        self.file_path = file_path
        self.media_type = media_type
        self.signals = signals
        self.cache_key = cache_key

    def run(self):
        ck = self.cache_key or _media_cache_key(self.file_path)
        qimg, meta = _extract_cover_and_meta_fast(self.file_path, self.media_type, cache_key=ck)
        try:
            self.signals.ready.emit(self.generation, self.file_path, ck, qimg, meta)
        except RuntimeError:
            pass


# ── Status Styling Palette ──────────────────────────────────────────────────────────────

_STATUS_STYLE = {
    STATUS_APPROVED: {
        "badge_bg": "#10B981",
        "badge_fg": "#FFFFFF",
        "border": "#10B981",
        "card_bg": "#F0FDF4",
        "label": "✅ 通过",
    },
    STATUS_REWORK: {
        "badge_bg": "#EF4444",
        "badge_fg": "#FFFFFF",
        "border": "#EF4444",
        "card_bg": "#FEF2F2",
        "label": "🔧 待返修",
    },
    STATUS_DEFERRED: {
        "badge_bg": "#F59E0B",
        "badge_fg": "#FFFFFF",
        "border": "#F59E0B",
        "card_bg": "#FFFBEB",
        "label": "⏸️ 暂缓",
    },
    STATUS_REJECTED: {
        "badge_bg": "#6B7280",
        "badge_fg": "#FFFFFF",
        "border": "#9CA3AF",
        "card_bg": "#F3F4F6",
        "label": "✕ 淘汰",
    },
    STATUS_UNREVIEWED: {
        "badge_bg": "#64748B",
        "badge_fg": "#FFFFFF",
        "border": "#E2D5C8",
        "card_bg": "#FFFFFF",
        "label": "⬜ 未审",
    },
}


# ── HD Full-Size Video Review Dialog ────────────────────────────────────────────────────

class _FullVideoReviewDialog(QDialog):
    """双击视频卡片弹出的高清大图复核对话框（含进度拖动、倍速、上一条/下一条、即时改标与返修备注、安全删除）。"""

    item_updated = pyqtSignal(dict)
    item_deleted = pyqtSignal(dict)
    item_deferred = pyqtSignal(dict)
    item_flipped = pyqtSignal(dict)
    item_keep_variant = pyqtSignal(dict)

    def __init__(self, items: list[dict[str, Any]], start_index: int = 0, parent=None):
        super().__init__(parent)
        self._items = list(items)
        self._idx = max(0, min(len(self._items) - 1, int(start_index))) if self._items else -1
        self._player = None
        self._audio = None
        self._video_widget = None
        self._slider_dragging = False
        self._duration_ms = 0

        self.setWindowTitle("👁️ 高清审片复核")
        self.resize(1040, 740)
        self._build_ui()
        self._setup_shortcuts()
        if self._idx >= 0:
            self._load_current_item()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Header info
        hdr = QHBoxLayout()
        self.lbl_title = QLabel("")
        self.lbl_title.setStyleSheet("font-size: 14px; font-weight: bold; color: #1E293B;")
        hdr.addWidget(self.lbl_title, 1)

        self.lbl_status_pill = QLabel("")
        self.lbl_status_pill.setStyleSheet("padding: 3px 10px; border-radius: 10px; font-weight: bold; font-size: 12px;")
        hdr.addWidget(self.lbl_status_pill)
        root.addLayout(hdr)

        # Body: Video left + Inspector right
        body = QHBoxLayout()
        body.setSpacing(12)

        left_box = QVBoxLayout()
        left_box.setSpacing(6)

        self.preview_stack = QStackedWidget()
        self.preview_stack.setStyleSheet("background: #0F172A; border-radius: 8px;")
        self.preview_stack.setMinimumSize(460, 480)

        self.lbl_image_view = QLabel("加载画面中...")
        self.lbl_image_view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_image_view.setStyleSheet("color: #CBD5E1; background: #0F172A; border-radius: 8px;")
        self.preview_stack.addWidget(self.lbl_image_view)

        if HAS_QTMULTIMEDIA:
            self._video_widget = QVideoWidget()
            self._video_widget.setStyleSheet("background: #0F172A;")
            self.preview_stack.addWidget(self._video_widget)
            self._player = QMediaPlayer(self)
            self._audio = QAudioOutput(self)
            self._audio.setVolume(0.85)
            self._player.setAudioOutput(self._audio)
            self._player.setVideoOutput(self._video_widget)
            self._player.setLoops(QMediaPlayer.Loops.Infinite)
            self._player.positionChanged.connect(self._on_position_changed)
            self._player.durationChanged.connect(self._on_duration_changed)

        left_box.addWidget(self.preview_stack, 1)

        # Playback controls
        ctrl = QHBoxLayout()
        ctrl.setSpacing(6)
        self.btn_play = QPushButton("⏸ 暂停")
        self.btn_play.clicked.connect(self._toggle_play)
        ctrl.addWidget(self.btn_play)

        self.slider_pos = QSlider(Qt.Orientation.Horizontal)
        self.slider_pos.setRange(0, 1000)
        self.slider_pos.sliderPressed.connect(lambda: setattr(self, "_slider_dragging", True))
        self.slider_pos.sliderReleased.connect(self._on_slider_released)
        ctrl.addWidget(self.slider_pos, 1)

        self.lbl_time = QLabel("00:00 / 00:00")
        self.lbl_time.setStyleSheet("font-size: 11px; color: #475569; min-width: 82px;")
        ctrl.addWidget(self.lbl_time)

        self.cmb_speed = QComboBox()
        self.cmb_speed.addItems(["0.5x", "1x", "2x", "4x"])
        self.cmb_speed.setCurrentText("1x")
        self.cmb_speed.currentTextChanged.connect(self._on_speed_changed)
        ctrl.addWidget(self.cmb_speed)

        self.chk_mute = QCheckBox("🔇静音")
        self.chk_mute.toggled.connect(self._on_mute_toggled)
        ctrl.addWidget(self.chk_mute)
        left_box.addLayout(ctrl)

        nav = QHBoxLayout()
        self.btn_prev = QPushButton("⬅️ 上一条 (←)")
        self.btn_prev.clicked.connect(lambda: self._step(-1))
        nav.addWidget(self.btn_prev)
        self.btn_next = QPushButton("下一条 ➡️ (→)")
        self.btn_next.clicked.connect(lambda: self._step(1))
        nav.addWidget(self.btn_next)
        nav.addStretch(1)
        self.btn_open_dir = QPushButton("📂 定位文件")
        self.btn_open_dir.clicked.connect(self._open_current_in_explorer)
        nav.addWidget(self.btn_open_dir)
        left_box.addLayout(nav)

        body.addLayout(left_box, 3)

        # Right inspector
        right_panel = QFrame()
        right_panel.setFixedWidth(310)
        right_panel.setStyleSheet("QFrame { background: #FFFDF9; border: 1px solid #E6CCB2; border-radius: 8px; }")
        rlay = QVBoxLayout(right_panel)
        rlay.setContentsMargins(12, 12, 12, 12)
        rlay.setSpacing(10)

        self.lbl_meta = QLabel("")
        self.lbl_meta.setWordWrap(True)
        self.lbl_meta.setStyleSheet("font-size: 12px; color: #5C3D2E; border: none;")
        rlay.addWidget(self.lbl_meta)

        lbl_st = QLabel("审片结论（快捷键 1 / 2 / 3）:")
        lbl_st.setStyleSheet("font-weight: bold; font-size: 12px; color: #334155; border: none;")
        rlay.addWidget(lbl_st)

        st_row1 = QHBoxLayout()
        self.btn_approve = QPushButton("✅ 通过 (1)")
        self.btn_approve.setStyleSheet("QPushButton { background: #10B981; color: white; font-weight: bold; padding: 7px; border-radius: 6px; border: none; } QPushButton:hover { background: #059669; }")
        self.btn_approve.clicked.connect(lambda: self._set_status(STATUS_APPROVED))
        st_row1.addWidget(self.btn_approve)

        self.btn_rework = QPushButton("🔧 待返修 (2)")
        self.btn_rework.setStyleSheet("QPushButton { background: #EF4444; color: white; font-weight: bold; padding: 7px; border-radius: 6px; border: none; } QPushButton:hover { background: #DC2626; }")
        self.btn_rework.clicked.connect(lambda: self._set_status(STATUS_REWORK, focus_note=True))
        st_row1.addWidget(self.btn_rework)
        rlay.addLayout(st_row1)

        self.btn_keep_variant = QPushButton("⭐ 保留此版（去后缀并删其他）")
        self.btn_keep_variant.setToolTip("删除同片段的其他重复候选 (-a/-b/-c) 到回收站，并将此文件去掉后缀改回标准名")
        self.btn_keep_variant.setStyleSheet(
            "QPushButton { background: #0D9488; color: white; font-weight: bold; padding: 7px; border-radius: 6px; border: none; } "
            "QPushButton:hover { background: #0F766E; }"
        )
        self.btn_keep_variant.clicked.connect(self._keep_variant_current_item)
        self.btn_keep_variant.setVisible(False)
        rlay.addWidget(self.btn_keep_variant)

        st_row2 = QHBoxLayout()
        self.btn_defer = QPushButton("⏸️ 移入暂缓 (3)")
        self.btn_defer.setToolTip("将视频移入同级「暂缓」文件夹（无损不删除，随时可取回）")
        self.btn_defer.setStyleSheet("QPushButton { background: #F59E0B; color: white; font-weight: bold; padding: 6px; border-radius: 6px; border: none; } QPushButton:hover { background: #D97706; }")
        self.btn_defer.clicked.connect(self._defer_current_item)
        st_row2.addWidget(self.btn_defer)

        self.btn_flip = QPushButton("🔄 左右翻转")
        self.btn_flip.setToolTip("将视频画面水平镜像翻转（自动备份原片到 _flip_backup/）")
        self.btn_flip.setStyleSheet("QPushButton { background: #0EA5E9; color: white; font-weight: bold; padding: 6px; border-radius: 6px; border: none; } QPushButton:hover { background: #0284C7; }")
        self.btn_flip.clicked.connect(self._flip_current_item)
        st_row2.addWidget(self.btn_flip)
        rlay.addLayout(st_row2)

        self.btn_reset = QPushButton("⬜ 重置未审")
        self.btn_reset.setStyleSheet("QPushButton { background: #E2E8F0; color: #334155; font-weight: bold; padding: 5px; border-radius: 6px; border: none; } QPushButton:hover { background: #CBD5E1; }")
        self.btn_reset.clicked.connect(lambda: self._set_status(STATUS_UNREVIEWED))
        rlay.addWidget(self.btn_reset)

        lbl_note = QLabel("📝 返修原因 / AI 审核备注:")
        lbl_note.setStyleSheet("font-weight: bold; font-size: 12px; color: #334155; border: none;")
        rlay.addWidget(lbl_note)

        self.txt_note = QTextEdit()
        self.txt_note.setPlaceholderText("填写具体返修点（例如：第 2.5 秒手部多指穿帮、末尾口型未说完等）...")
        self.txt_note.setStyleSheet("QTextEdit { background: #FFFFFF; border: 1px solid #D4A373; border-radius: 6px; padding: 6px; font-size: 12px; }")
        rlay.addWidget(self.txt_note, 1)

        self.btn_save_note = QPushButton("💾 保存备注")
        self.btn_save_note.setStyleSheet("QPushButton { background: #2563EB; color: white; font-weight: bold; padding: 7px; border-radius: 6px; border: none; } QPushButton:hover { background: #1D4ED8; }")
        self.btn_save_note.clicked.connect(self._save_note_clicked)
        rlay.addWidget(self.btn_save_note)

        self.btn_delete = QPushButton("🗑️ 移入回收站 (Delete)")
        self.btn_delete.setStyleSheet("QPushButton { background: #FEE2E2; color: #B91C1C; font-weight: bold; padding: 7px; border-radius: 6px; border: 1px solid #FCA5A5; } QPushButton:hover { background: #FECACA; }")
        self.btn_delete.clicked.connect(self._delete_current_item)
        rlay.addWidget(self.btn_delete)

        body.addWidget(right_panel, 0)
        root.addLayout(body, 1)

    def _setup_shortcuts(self):
        QShortcut(QKeySequence(Qt.Key.Key_Left), self, activated=lambda: self._step(-1))
        QShortcut(QKeySequence(Qt.Key.Key_Right), self, activated=lambda: self._step(1))
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, activated=self._toggle_play_if_not_typing)
        QShortcut(QKeySequence("1"), self, activated=lambda: self._shortcut_status(STATUS_APPROVED))
        QShortcut(QKeySequence("2"), self, activated=lambda: self._shortcut_status(STATUS_REWORK))
        QShortcut(QKeySequence("3"), self, activated=self._shortcut_defer)

    def _is_typing_note(self) -> bool:
        return self.focusWidget() is self.txt_note

    def _toggle_play_if_not_typing(self):
        if not self._is_typing_note():
            self._toggle_play()

    def _shortcut_status(self, st: str):
        if not self._is_typing_note():
            self._set_status(st, focus_note=(st == STATUS_REWORK))

    def _shortcut_defer(self):
        if not self._is_typing_note():
            self._defer_current_item()

    def _stop_player(self):
        if self._player is not None:
            try:
                self._player.stop()
                self._player.setSource(QUrl())
            except Exception:
                pass

    def _current(self) -> dict[str, Any] | None:
        if 0 <= self._idx < len(self._items):
            return self._items[self._idx]
        return None

    def _load_current_item(self):
        self._stop_player()
        item = self._current()
        if not item:
            self.accept()
            return

        total = len(self._items)
        self.lbl_title.setText(f"[{self._idx + 1}/{total}]  {item.get('suite_name', '')}  /  {item.get('file_name', '')}")
        self._refresh_status_badge(item)

        src_tag = "🤖 AI 审核" if item.get("source") == "ai" else ("👤 人工审核" if item.get("source") == "human" else "未标注")
        updated = item.get("updated_at") or "—"
        self.lbl_meta.setText(
            f"所属套：{item.get('suite_name', '')}\n"
            f"文件：{item.get('file_name', '')}（{_format_size_mb(item.get('size_bytes', 0))}）\n"
            f"标注来源：{src_tag}  |  更新时间：{updated}"
        )
        self.txt_note.setPlainText(str(item.get("note") or ""))
        if hasattr(self, "btn_keep_variant"):
            rep_tag = str(item.get("repeat_tag") or "")
            rep_base = str(item.get("repeat_base") or "")
            self.btn_keep_variant.setVisible(bool(rep_tag))
            if rep_tag:
                self.btn_keep_variant.setText(f"⭐ 保留此版（去 {rep_tag} → {rep_base}）")
        self.btn_prev.setEnabled(self._idx > 0)
        self.btn_next.setEnabled(self._idx < total - 1)

        fp = str(item.get("file_path") or "")
        if item.get("media_type") == "video" and HAS_QTMULTIMEDIA and self._player is not None and os.path.isfile(fp):
            self.preview_stack.setCurrentWidget(self._video_widget)
            self._player.setSource(QUrl.fromLocalFile(fp))
            self._on_speed_changed(self.cmb_speed.currentText())
            self._player.play()
            self.btn_play.setText("⏸ 暂停")
        else:
            self.preview_stack.setCurrentWidget(self.lbl_image_view)
            pix = QPixmap(fp) if os.path.isfile(fp) else QPixmap()
            if not pix.isNull():
                self.lbl_image_view.setPixmap(pix.scaled(520, 520, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            else:
                self.lbl_image_view.setText(f"无法预览：{item.get('file_name', '')}")

    def _refresh_status_badge(self, item: dict[str, Any]):
        st = normalize_review_status(item.get("status"))
        sty = _STATUS_STYLE.get(st, _STATUS_STYLE[STATUS_UNREVIEWED])
        ai_mark = " 🤖" if item.get("source") == "ai" else ""
        self.lbl_status_pill.setText(f"{sty['label']}{ai_mark}")
        self.lbl_status_pill.setStyleSheet(
            f"background: {sty['badge_bg']}; color: {sty['badge_fg']}; padding: 3px 10px; "
            f"border-radius: 10px; font-weight: bold; font-size: 12px;"
        )

    def _persist_current(self, status: str, note: str):
        item = self._current()
        if not item:
            return
        res = save_suite_review_updates(
            item["suite_dir"],
            [{"item_key": item["item_key"], "status": status, "note": note, "source": "human"}],
            default_source="human",
        )
        saved = (res.get("saved_items") or [{}])[0]
        item["status"] = saved.get("status", status)
        item["note"] = saved.get("note", note)
        item["source"] = saved.get("source", "human")
        item["updated_at"] = saved.get("updated_at", "")
        self._refresh_status_badge(item)
        self.item_updated.emit(dict(item))

    def _set_status(self, status: str, focus_note: bool = False):
        self._persist_current(status, self.txt_note.toPlainText().strip())
        if focus_note:
            self.txt_note.setFocus()

    def _save_note_clicked(self):
        item = self._current()
        if not item:
            return
        note = self.txt_note.toPlainText().strip()
        cur_status = normalize_review_status(item.get("status"))
        if note and cur_status == STATUS_UNREVIEWED:
            cur_status = STATUS_REWORK
        self._persist_current(cur_status, note)

    def _keep_variant_current_item(self):
        item = self._current()
        if not item:
            return
        rep_base = str(item.get("repeat_base") or "")
        rep_tag = str(item.get("repeat_tag") or "")
        sib_cnt = len(item.get("repeat_siblings") or [])
        tip = f"确定保留「{item.get('file_name')}」？\n\n"
        if sib_cnt > 0:
            tip += f"• 将同片段其他 {sib_cnt} 个重复版本移入系统回收站；\n"
        tip += f"• 去掉「{rep_tag}」后缀并重命名为「{rep_base}{Path(item.get('file_name','')).suffix}」，同时标记为「✅ 通过」。"
        if QMessageBox.question(
            self,
            "保留此版重复视频",
            tip,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        ) != QMessageBox.StandardButton.Yes:
            return
        self._stop_player()
        QApplication.processEvents()
        res = keep_repeat_variant_and_clean_siblings(item["suite_dir"], item["file_path"])
        if not res.get("ok"):
            QMessageBox.warning(self, "保留失败", str(res.get("error") or "未知错误"))
            self._load_current_item()
            return
        # Update local dialog list in place
        removed_norm = {os.path.normcase(os.path.abspath(p)) for p in (res.get("removed_paths") or [])}
        old_norm = os.path.normcase(os.path.abspath(item["file_path"]))
        self._items = [
            it for it in self._items
            if os.path.normcase(os.path.abspath(it["file_path"])) == old_norm
            or os.path.normcase(os.path.abspath(it["file_path"])) not in removed_norm
        ]
        for i, it in enumerate(self._items):
            if os.path.normcase(os.path.abspath(it["file_path"])) == old_norm:
                it["file_path"] = res["kept_path"]
                it["file_name"] = res["kept_name"]
                it["item_key"] = res.get("kept_item_key", res["kept_name"])
                it["status"] = STATUS_APPROVED
                it["source"] = "human"
                it["repeat_base"] = ""
                it["repeat_letter"] = ""
                it["repeat_tag"] = ""
                it["repeat_group_size"] = 0
                it["repeat_siblings"] = []
                self._idx = i
                break
        self.item_keep_variant.emit({"suite_dir": item["suite_dir"], **res})
        self._load_current_item()

    def _defer_current_item(self):
        item = self._current()
        if not item:
            return
        self._stop_player()
        QApplication.processEvents()
        ok, _dest, err = move_file_to_defer_folder(item["file_path"])
        if not ok:
            QMessageBox.warning(self, "移入暂缓失败", err)
            self._load_current_item()
            return
        deferred = self._items.pop(self._idx)
        self.item_deferred.emit(deferred)
        if not self._items:
            self.accept()
            return
        self._idx = min(self._idx, len(self._items) - 1)
        self._load_current_item()

    def _flip_current_item(self):
        item = self._current()
        if not item or item.get("media_type") != "video":
            return
        self._stop_player()
        self.btn_flip.setEnabled(False)
        self.btn_flip.setText("⏳ 翻转中...")
        QApplication.processEvents()
        ok, err = flip_video_horizontal(item["file_path"], backup=True)
        self.btn_flip.setEnabled(True)
        self.btn_flip.setText("🔄 左右翻转")
        if not ok:
            QMessageBox.warning(self, "左右翻转失败", err)
            self._load_current_item()
            return
        _invalidate_mem_cache_for_path(item["file_path"])
        cur_note = self.txt_note.toPlainText().strip()
        was_flip_only = bool(item.get("flip_suggested")) and _is_flip_only_note(cur_note)
        new_note = cur_note if "[已左右翻转]" in cur_note else (f"{cur_note} [已左右翻转]" if cur_note else "[已左右翻转]")
        new_status = STATUS_APPROVED if was_flip_only else normalize_review_status(item.get("status"))
        res = save_suite_review_updates(
            item["suite_dir"],
            [{
                "item_key": item["item_key"],
                "status": new_status,
                "note": new_note,
                "flip_suggested": False,
                "source": "human",
            }],
            default_source="human",
        )
        saved = (res.get("saved_items") or [{}])[0]
        item["status"] = saved.get("status", new_status)
        item["note"] = saved.get("note", new_note)
        item["flip_suggested"] = False
        item["source"] = saved.get("source", "human")
        item["updated_at"] = saved.get("updated_at", "")
        self.item_flipped.emit(dict(item))
        self._load_current_item()

    def _delete_current_item(self):
        item = self._current()
        if not item:
            return
        reply = QMessageBox.question(
            self,
            "确认移入回收站",
            f"确定将以下文件移入系统回收站？\n\n{item.get('file_name')}\n（可在回收站随时找回）",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._stop_player()
        QApplication.processEvents()
        ok, err = move_file_to_recycle_bin(item["file_path"])
        if not ok:
            QMessageBox.warning(self, "删除失败", err)
            self._load_current_item()
            return
        deleted = self._items.pop(self._idx)
        self.item_deleted.emit(deleted)
        if not self._items:
            self.accept()
            return
        self._idx = min(self._idx, len(self._items) - 1)
        self._load_current_item()

    def _step(self, delta: int):
        item = self._current()
        if item and self.txt_note.toPlainText().strip() != str(item.get("note") or ""):
            self._save_note_clicked()
        nxt = self._idx + delta
        if 0 <= nxt < len(self._items):
            self._idx = nxt
            self._load_current_item()

    def _toggle_play(self):
        if self._player is None:
            return
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
            self.btn_play.setText("▶ 播放")
        else:
            self._player.play()
            self.btn_play.setText("⏸ 暂停")

    def _on_speed_changed(self, txt: str):
        if self._player is None:
            return
        try:
            rate = float(str(txt).replace("x", "").strip())
            self._player.setPlaybackRate(rate)
        except Exception:
            pass

    def _on_mute_toggled(self, muted: bool):
        if self._audio is not None:
            self._audio.setMuted(bool(muted))

    def _on_duration_changed(self, dur_ms: int):
        self._duration_ms = max(0, int(dur_ms))
        self.lbl_time.setText(f"00:00 / {_format_duration_mmss(self._duration_ms / 1000.0)}")

    def _on_position_changed(self, pos_ms: int):
        if not self._slider_dragging and self._duration_ms > 0:
            self.slider_pos.setValue(int(min(1000, max(0, (pos_ms / self._duration_ms) * 1000))))
        self.lbl_time.setText(
            f"{_format_duration_mmss(pos_ms / 1000.0)} / {_format_duration_mmss(self._duration_ms / 1000.0)}"
        )

    def _on_slider_released(self):
        self._slider_dragging = False
        if self._player is not None and self._duration_ms > 0:
            target = int((self.slider_pos.value() / 1000.0) * self._duration_ms)
            self._player.setPosition(target)

    def _open_current_in_explorer(self):
        item = self._current()
        if item:
            _open_path_in_explorer(item.get("file_path", ""))

    def closeEvent(self, event):
        self._stop_player()
        super().closeEvent(event)


# ── Single Video Review Row Widget (1 Clip = 1 Full-Width Row) ──────────────────────────

class _ReviewMediaCard(QFrame):
    """快速审核列表中的单条视频行（视频居左占满行高，右侧宽敞留白+操作区）：
    - 未悬停：静止显示高清首帧，零占用；
    - 鼠标悬停本行右侧空白区（除视频外区域）：4x / 5x / 6x 静音高速播放；
    - 鼠标悬停左侧视频画面本身：2x 有声精听播放。
    """

    clicked = pyqtSignal(dict)
    double_clicked = pyqtSignal(dict)
    pointer_activity = pyqtSignal(object)   # self (any enter/move/leave triggers live zone sync)
    status_action = pyqtSignal(dict, str)
    defer_action = pyqtSignal(dict)
    flip_action = pyqtSignal(dict)
    delete_action = pyqtSignal(dict)
    keep_variant_action = pyqtSignal(dict)

    def __init__(
        self,
        item: dict[str, Any],
        *,
        row_video_size: tuple[int, int] = (290, 516),
        show_suite_tag: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self.item = item
        self._vid_w = max(180, int(row_video_size[0]))
        self._vid_h = max(300, int(row_video_size[1]))
        self._show_suite_tag = bool(show_suite_tag)
        self._selected = False
        self._thumb_pix: QPixmap | None = None
        self._cover_scaled: QPixmap | None = None
        self._flipping: bool = False
        self._hover_zone: str = ""  # "" | "row_blank" | "video"
        self._hover_rate: float = 0.0
        self._hover_muted: bool = True
        self._meta_info: dict[str, Any] = {}

        self.setObjectName("vrMediaCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self._vid_h + 16)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)

        root_lay = QHBoxLayout(self)
        root_lay.setContentsMargins(8, 8, 12, 8)
        root_lay.setSpacing(14)

        # ── Left: Full-height Video Preview Box (2x larger, crisp 9:16 portrait) ──
        self.preview_stack = QStackedWidget()
        self.preview_stack.setFixedSize(self._vid_w, self._vid_h)
        self.preview_stack.setMouseTracking(True)
        self.preview_stack.setStyleSheet(
            "background: #0F172A; border-radius: 8px; border: 2px solid #1E293B;"
        )

        self.lbl_cover = QLabel("🎬 加载首帧中...")
        self.lbl_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_cover.setMouseTracking(True)
        self.lbl_cover.setStyleSheet(
            "color: #94A3B8; font-size: 12px; background: #0F172A; border-radius: 6px; border: none;"
        )
        self.preview_stack.addWidget(self.lbl_cover)

        self.video_host = QWidget()
        self.video_host.setMouseTracking(True)
        self.video_host.setStyleSheet("background: #0F172A; border-radius: 6px; border: none;")
        self.video_host_layout = QVBoxLayout(self.video_host)
        self.video_host_layout.setContentsMargins(0, 0, 0, 0)
        self.video_host_layout.setSpacing(0)
        self.preview_stack.addWidget(self.video_host)
        root_lay.addWidget(self.preview_stack, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        # ── Right: Spacious Info + Actions + Wide Blank Hover Zone (4x/5x/6x muted zone) ──
        right_col = QVBoxLayout()
        right_col.setContentsMargins(2, 4, 4, 4)
        right_col.setSpacing(8)

        # Header line: Filename + Status badge + Suite tag + Live hover playback state badge
        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(8)

        self.lbl_file = QLabel(str(item.get("file_name") or ""))
        self.lbl_file.setToolTip(f"{item.get('suite_name', '')}\n{item.get('file_path', '')}")
        self.lbl_file.setStyleSheet("font-size: 15px; font-weight: bold; color: #1E293B; border: none; background: transparent;")
        hdr_row.addWidget(self.lbl_file, 0)

        self.lbl_badge = QLabel("")
        self.lbl_badge.setStyleSheet("font-size: 11px; font-weight: bold; padding: 3px 10px; border-radius: 10px; border: none;")
        hdr_row.addWidget(self.lbl_badge, 0)

        if self._show_suite_tag:
            lbl_suite = QLabel(f"📁 {item.get('suite_name', '')}")
            lbl_suite.setToolTip(str(item.get("suite_dir") or ""))
            lbl_suite.setStyleSheet(
                "font-size: 11px; color: #6D28D9; background: #EDE9FE; border-radius: 5px; "
                "padding: 2px 8px; border: none;"
            )
            hdr_row.addWidget(lbl_suite, 0)

        rep_tag = str(item.get("repeat_tag") or "")
        if rep_tag:
            rep_base = str(item.get("repeat_base") or "")
            rep_sz = int(item.get("repeat_group_size") or 0)
            rep_lbl_txt = (
                f"🔁 片段 {rep_base} · 候选 {rep_tag} (共{rep_sz}版)"
                if rep_sz >= 2
                else f"🔁 片段 {rep_base} · 候选 {rep_tag}"
            )
            lbl_rep = QLabel(rep_lbl_txt)
            lbl_rep.setToolTip("重复生成的候选版本；点击下方「⭐ 保留此版」可自动删掉其他版本并去掉后缀恢复标准名")
            lbl_rep.setStyleSheet(
                "font-size: 11px; font-weight: bold; color: #0F766E; background: #CCFBF1; "
                "border: 1px solid #5EEAD4; border-radius: 10px; padding: 2px 9px;"
            )
            hdr_row.addWidget(lbl_rep, 0)

        self.lbl_play_state = QLabel("⏸ 静止首帧  ·  移到右侧空白区高倍静音速览 / 移到左侧视频有声精听")
        self.lbl_play_state.setStyleSheet(
            "font-size: 11px; color: #64748B; background: #F1F5F9; border: 1px solid #E2E8F0; "
            "border-radius: 10px; padding: 2px 10px;"
        )
        hdr_row.addWidget(self.lbl_play_state, 0)
        hdr_row.addStretch(1)
        right_col.addLayout(hdr_row)

        # Meta strip (duration / resolution / size / source)
        self.lbl_meta = QLabel(_format_size_mb(item.get("size_bytes", 0)))
        self.lbl_meta.setStyleSheet("font-size: 12px; color: #64748B; border: none; background: transparent;")
        right_col.addWidget(self.lbl_meta)

        # Flip suggestion banner (highlighted when AI flags mirror reversal)
        self.lbl_flip_tag = QLabel("🔄 AI 建议左右翻转（画面与本套多数片段左右镜像相反，点下方「🔄 翻转」即可无损修复）")
        self.lbl_flip_tag.setWordWrap(True)
        self.lbl_flip_tag.setMaximumWidth(640)
        self.lbl_flip_tag.setStyleSheet(
            "font-size: 12px; font-weight: bold; color: #0369A1; background: #E0F2FE; "
            "border: 1px solid #7DD3FC; border-radius: 6px; padding: 5px 10px;"
        )
        self.lbl_flip_tag.setVisible(False)
        right_col.addWidget(self.lbl_flip_tag)

        # Rework / AI note banner (spacious readable box when note exists)
        self.lbl_note = QLabel("")
        self.lbl_note.setWordWrap(True)
        self.lbl_note.setMaximumWidth(640)
        self.lbl_note.setMaximumHeight(160)
        self.lbl_note.setStyleSheet(
            "font-size: 12px; color: #991B1B; background: #FEE2E2; border: 1px solid #FCA5A5; "
            "border-radius: 6px; padding: 6px 10px;"
        )
        right_col.addWidget(self.lbl_note)

        # Generous blank vertical hover zone for effortless sweeping
        right_col.addStretch(1)

        # Action bar at bottom-left of right zone (leaves ample blank space to its right)
        act_row = QHBoxLayout()
        act_row.setContentsMargins(0, 0, 0, 0)
        act_row.setSpacing(6)

        self.btn_defer = QPushButton("⏸ 暂缓")
        self.btn_defer.setObjectName("vrBtnDefer")
        self.btn_defer.setToolTip("移入同级「暂缓」文件夹（无损不删除，随时可取回）")
        self.btn_defer.setFixedHeight(30)
        self.btn_defer.clicked.connect(lambda: self.defer_action.emit(self.item))
        act_row.addWidget(self.btn_defer)

        self.btn_flip = QPushButton("🔄 左右翻转")
        self.btn_flip.setObjectName("vrBtnFlip")
        self.btn_flip.setToolTip("水平左右镜像翻转视频（自动备份原片到 _flip_backup/）")
        self.btn_flip.setFixedHeight(30)
        self.btn_flip.clicked.connect(lambda: self.flip_action.emit(self.item))
        act_row.addWidget(self.btn_flip)

        self.btn_del = QPushButton("🗑️ 删除")
        self.btn_del.setObjectName("vrBtnDel")
        self.btn_del.setToolTip("移入系统回收站")
        self.btn_del.setFixedHeight(30)
        self.btn_del.clicked.connect(lambda: self.delete_action.emit(self.item))
        act_row.addWidget(self.btn_del)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setStyleSheet("color: #E2D5C8;")
        sep.setFixedHeight(20)
        act_row.addWidget(sep)

        self.btn_pass = QPushButton("✅ 通过")
        self.btn_pass.setObjectName("vrBtnPass")
        self.btn_pass.setToolTip("标记通过 (快捷键 1)")
        self.btn_pass.setFixedHeight(30)
        self.btn_pass.clicked.connect(lambda: self.status_action.emit(self.item, STATUS_APPROVED))
        act_row.addWidget(self.btn_pass)

        self.btn_keep_variant = QPushButton("⭐ 保留此版")
        self.btn_keep_variant.setObjectName("vrBtnKeepVariant")
        self.btn_keep_variant.setToolTip("将同片段其他重复版移入回收站，并去掉 -a/-b/-c 后缀恢复标准文件名以便合并")
        self.btn_keep_variant.setFixedHeight(30)
        self.btn_keep_variant.clicked.connect(lambda: self.keep_variant_action.emit(self.item))
        self.btn_keep_variant.setVisible(bool(item.get("repeat_tag")))
        act_row.addWidget(self.btn_keep_variant)

        self.btn_rework = QPushButton("🔧 待返修")
        self.btn_rework.setObjectName("vrBtnRework")
        self.btn_rework.setToolTip("标记待返修并填写原因 (快捷键 2)")
        self.btn_rework.setFixedHeight(30)
        self.btn_rework.clicked.connect(lambda: self.status_action.emit(self.item, STATUS_REWORK))
        act_row.addWidget(self.btn_rework)

        self.btn_zoom = QPushButton("🔍 大图")
        self.btn_zoom.setObjectName("vrBtnZoom")
        self.btn_zoom.setToolTip("打开高清大图逐帧复核窗口（也可直接双击本行）")
        self.btn_zoom.setFixedHeight(30)
        self.btn_zoom.clicked.connect(lambda: self.double_clicked.emit(self.item))
        act_row.addWidget(self.btn_zoom)

        act_row.addStretch(1)
        right_col.addLayout(act_row)

        root_lay.addLayout(right_col, 1)
        self.refresh_visual_state()

    def set_thumbnail(self, pix: QPixmap | None, meta: dict[str, Any] | None = None):
        if isinstance(meta, dict):
            self._meta_info = dict(meta)
        parts = []
        dur = float((self._meta_info or {}).get("duration") or 0.0)
        w = int((self._meta_info or {}).get("width") or 0)
        h = int((self._meta_info or {}).get("height") or 0)
        if dur > 0.05:
            parts.append(f"⏱ {_format_duration_mmss(dur)}")
        if w > 0 and h > 0:
            parts.append(f"{w}×{h}")
        parts.append(_format_size_mb(self.item.get("size_bytes", 0)))
        src_val = self.item.get("source")
        if src_val == "ai":
            parts.append("🤖 AI 审核")
        elif src_val == "human":
            parts.append("👤 人工审核")
        self.lbl_meta.setText("   ·   ".join(parts))

        # Adapt video container width cleanly if this is a landscape (16:9) video while keeping portrait rows aligned
        if w > 0 and h > 0 and w > int(h * 1.15):
            land_w = min(560, max(self._vid_w, int(round(self._vid_h * 0.72 * (w / max(1, h))))))
            self.preview_stack.setFixedSize(land_w, self._vid_h)
        else:
            self.preview_stack.setFixedSize(self._vid_w, self._vid_h)

        target_sz = self.preview_stack.size()
        if pix is not None and not pix.isNull():
            self._thumb_pix = pix
            self._cover_scaled = pix.scaled(
                target_sz,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation,
            )
            self.lbl_cover.setPixmap(self._cover_scaled)
        else:
            self._cover_scaled = None
            self.lbl_cover.setText("🎞️ 视频")

    def reset_to_cover(self):
        if self._cover_scaled is not None and not self._cover_scaled.isNull():
            self.lbl_cover.setPixmap(self._cover_scaled)

    def set_hover_play_state(self, zone: str, rate: float = 0.0, muted: bool = True):
        """Updates visual indicator for idle / row-blank high-speed muted / video precision audio."""
        self._hover_zone = str(zone or "")
        self._hover_rate = float(rate or 0.0)
        self._hover_muted = bool(muted)
        rate_str = f"{self._hover_rate:g}x" if self._hover_rate > 0 else ""

        if self._hover_zone == "video":
            snd_tag = "🔇 静音精听" if self._hover_muted else "🔊 有声精听"
            self.lbl_play_state.setText(f"{snd_tag}  {rate_str}（悬停视频中）")
            self.lbl_play_state.setStyleSheet(
                "font-size: 11px; font-weight: bold; color: #FFFFFF; background: #10B981; "
                "border: 1px solid #059669; border-radius: 10px; padding: 2px 10px;"
            )
            self.preview_stack.setStyleSheet(
                "background: #0F172A; border-radius: 8px; border: 3px solid #10B981;"
            )
        elif self._hover_zone == "row_blank":
            self.lbl_play_state.setText(f"⚡ 静音高速速览  {rate_str}（悬停空白区）")
            self.lbl_play_state.setStyleSheet(
                "font-size: 11px; font-weight: bold; color: #FFFFFF; background: #F59E0B; "
                "border: 1px solid #D97706; border-radius: 10px; padding: 2px 10px;"
            )
            self.preview_stack.setStyleSheet(
                "background: #0F172A; border-radius: 8px; border: 3px solid #F59E0B;"
            )
        else:
            self.lbl_play_state.setText("⏸ 静止首帧  ·  移到右侧空白区高倍静音速览 / 移到左侧视频有声精听")
            self.lbl_play_state.setStyleSheet(
                "font-size: 11px; color: #64748B; background: #F1F5F9; border: 1px solid #E2E8F0; "
                "border-radius: 10px; padding: 2px 10px;"
            )
            self.preview_stack.setStyleSheet(
                "background: #0F172A; border-radius: 8px; border: 2px solid #1E293B;"
            )

    def set_flipping(self, busy: bool):
        self._flipping = bool(busy)
        self.btn_flip.setEnabled(not busy)
        self.btn_flip.setText("⏳ 翻转中..." if busy else "🔄 左右翻转")
        if busy:
            self.lbl_cover.setText("🔄 正在左右翻转...")

    def set_selected(self, selected: bool):
        self._selected = bool(selected)
        self.refresh_visual_state()

    def refresh_visual_state(self):
        st = normalize_review_status(self.item.get("status"))
        sty = _STATUS_STYLE.get(st, _STATUS_STYLE[STATUS_UNREVIEWED])
        ai_mark = " 🤖" if self.item.get("source") == "ai" else ""
        self.lbl_badge.setText(f"{sty['label']}{ai_mark}")
        self.lbl_badge.setStyleSheet(
            f"font-size: 11px; font-weight: bold; padding: 3px 10px; border-radius: 10px; "
            f"background: {sty['badge_bg']}; color: {sty['badge_fg']}; border: none;"
        )

        is_flip = bool(self.item.get("flip_suggested", False))
        self.lbl_flip_tag.setVisible(is_flip)
        if is_flip:
            self.btn_flip.setStyleSheet(
                "QPushButton { background: #0EA5E9; color: white; border: 1px solid #0284C7; border-radius: 6px; font-size: 12px; font-weight: bold; padding: 0 12px; }"
                "QPushButton:hover { background: #0284C7; }"
            )
        else:
            self.btn_flip.setStyleSheet("")

        note = str(self.item.get("note") or "").strip()
        if note:
            prefix = "🔧 " if st == STATUS_REWORK else "📝 "
            self.lbl_note.setText(prefix + note)
            self.lbl_note.setToolTip(note)
            if st == STATUS_REWORK:
                self.lbl_note.setStyleSheet(
                    "font-size: 12px; color: #991B1B; background: #FEE2E2; border: 1px solid #FCA5A5; "
                    "border-radius: 6px; padding: 6px 10px;"
                )
            else:
                self.lbl_note.setStyleSheet(
                    "font-size: 12px; color: #1E3A8A; background: #EFF6FF; border: 1px solid #BFDBFE; "
                    "border-radius: 6px; padding: 6px 10px;"
                )
            self.lbl_note.setVisible(True)
        else:
            self.lbl_note.setVisible(False)

        border_color = "#2563EB" if self._selected else ("#0EA5E9" if is_flip else sty["border"])
        border_w = 2 if (self._selected or is_flip or st in (STATUS_REWORK, STATUS_APPROVED)) else 1
        self.setStyleSheet(
            f"QFrame#vrMediaCard {{ background-color: {sty['card_bg']}; "
            f"border: {border_w}px solid {border_color}; border-radius: 10px; }}"
        )

    def enterEvent(self, event):
        super().enterEvent(event)
        self.pointer_activity.emit(self)

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        self.pointer_activity.emit(self)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.pointer_activity.emit(self)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.item)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.item)
        super().mouseDoubleClickEvent(event)


# ── Cached Per-Suite Scroll Page (Enables <1ms Zero-Lag Suite Switching!) ───────────────

class _SuiteScrollPage(QScrollArea):
    """Caches materialized rows & scroll position for a suite/filter view so switching suites is instant."""

    def __init__(self, cache_key: tuple, items: list[dict[str, Any]], *, vid_size: tuple[int, int], is_cross: bool, page_gen: int, parent=None):
        super().__init__(parent)
        self.cache_key = cache_key
        self.items = list(items)
        self.vid_size = vid_size
        self.is_cross = bool(is_cross)
        self.page_gen = int(page_gen)
        self.cards: list[_ReviewMediaCard] = []
        self.cards_by_path: dict[str, _ReviewMediaCard] = {}
        self.next_idx: int = 0
        self.thumb_queued_paths: set[str] = set()
        self.thumb_loaded_paths: set[str] = set()

        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        if self.viewport() is not None:
            self.viewport().setMouseTracking(True)

        self.container = QWidget()
        self.container.setMouseTracking(True)
        self.container.setStyleSheet("background: transparent;")
        self.rows_layout = QVBoxLayout(self.container)
        self.rows_layout.setContentsMargins(6, 4, 8, 16)
        self.rows_layout.setSpacing(10)
        self.rows_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(self.container)


_PAGES_SHARED_QSS = """
QPushButton#vrBtnDefer { background: #FFFBEB; color: #B45309; border: 1px solid #FDE68A; border-radius: 6px; font-size: 12px; font-weight: bold; padding: 0 12px; }
QPushButton#vrBtnDefer:hover { background: #F59E0B; color: white; }
QPushButton#vrBtnFlip { background: #F0F9FF; color: #0369A1; border: 1px solid #BAE6FD; border-radius: 6px; font-size: 12px; font-weight: bold; padding: 0 12px; }
QPushButton#vrBtnFlip:hover { background: #0EA5E9; color: white; }
QPushButton#vrBtnDel { background: #FEF2F2; color: #B91C1C; border: 1px solid #FECACA; border-radius: 6px; font-size: 12px; font-weight: bold; padding: 0 12px; }
QPushButton#vrBtnDel:hover { background: #EF4444; color: white; border-color: #EF4444; }
QPushButton#vrBtnPass { background: #ECFDF5; color: #047857; border: 1px solid #A7F3D0; border-radius: 6px; font-size: 12px; font-weight: bold; padding: 0 12px; }
QPushButton#vrBtnPass:hover { background: #10B981; color: white; }
QPushButton#vrBtnKeepVariant { background: #CCFBF1; color: #0F766E; border: 1px solid #5EEAD4; border-radius: 6px; font-size: 12px; font-weight: bold; padding: 0 12px; }
QPushButton#vrBtnKeepVariant:hover { background: #0D9488; color: white; }
QPushButton#vrBtnRework { background: #FFF1F2; color: #BE123C; border: 1px solid #FECDD3; border-radius: 6px; font-size: 12px; font-weight: bold; padding: 0 12px; }
QPushButton#vrBtnRework:hover { background: #E11D48; color: white; }
QPushButton#vrBtnZoom { background: #EDE9FE; color: #5B21B6; border: 1px solid #C4B5FD; border-radius: 6px; font-size: 12px; font-weight: bold; padding: 0 10px; }
QPushButton#vrBtnZoom:hover { background: #7C3AED; color: white; }
"""


# ── Main Native Quick Review Tab Widget ─────────────────────────────────────────────────

class VisualReviewTabWidget(QWidget):
    """👁️ 原生素材快速审核 + 🤖 AI 视频质检与跨任务返修筛选工作台。"""

    project_review_updated = pyqtSignal(str)
    VIDEOKIT_ROOT = ""  # Legacy attribute retained for compatibility

    _ALL_SUITES_KEY = "__ALL_SUITES__"
    _PAGE_CACHE_MAX = 18

    def __init__(self, storage_manager=None, config_manager=None, parent=None):
        super().__init__(parent)
        self.storage_manager = storage_manager
        self.config_manager = config_manager
        self.electron_proc = None  # Pure PyQt6 native tab; retained for legacy startup checks

        self._project_entries: list[dict[str, str]] = []
        self._suites: list[dict[str, Any]] = []  # [{"suite_dir", "suite_name", "is_flowcue_project", "items"}]
        self._active_suite_key: str = self._ALL_SUITES_KEY
        self._status_filter: str = "all"
        self._cross_suite_filter: bool = False
        self._selected_item_path: str = ""
        self._visible_items: list[dict[str, Any]] = []
        self._cards: list[_ReviewMediaCard] = []
        self._cards_by_path: dict[str, _ReviewMediaCard] = {}
        self._render_generation: int = 0
        self._load_generation: int = 0
        self._is_loading: bool = False
        self._auto_loaded_initial: bool = False
        self._page_cache: OrderedDict[tuple, _SuiteScrollPage] = OrderedDict()
        self._transient_search_page: _SuiteScrollPage | None = None
        self._active_page: _SuiteScrollPage | None = None
        from services.perf_runtime import CoalescedInvoker
        self._search_coalescer = CoalescedInvoker(self._rebuild_grid, delay_ms=140, parent=self)

        # Background async suite loader (1 worker; shows circular spinner overlay without blocking UI)
        self._load_pool = QThreadPool(self)
        self._load_pool.setMaxThreadCount(1)
        self._load_signals = _LoadSuitesSignals(self)
        self._load_signals.progress.connect(self._on_async_load_progress)
        self._load_signals.finished.connect(self._on_async_load_finished)

        # Background first-frame cover pool (bounded to 2 workers so UI & QMediaPlayer stay silky 60fps)
        self._thumb_pool = QThreadPool(self)
        self._thumb_pool.setMaxThreadCount(2)
        self._thumb_signals = _ThumbWorkerSignals(self)
        self._thumb_signals.ready.connect(self._on_thumb_ready)

        # Incremental lazy row materializer (appends off-screen rows smoothly in 16ms chunks)
        self._batch_render_timer = QTimer(self)
        self._batch_render_timer.setInterval(16)
        self._batch_render_timer.timeout.connect(self._materialize_next_row_chunk)

        # Background FFmpeg horizontal flip pool
        self._flip_pool = QThreadPool(self)
        self._flip_pool.setMaxThreadCount(2)
        self._flip_signals = _FlipWorkerSignals(self)
        self._flip_signals.finished.connect(self._on_flip_finished)
        self._flip_signals.batch_progress.connect(self._on_batch_flip_progress)
        self._flip_signals.batch_done.connect(self._on_batch_flip_done)
        self._batch_flip_running: bool = False

        # Shared single inline hover preview player (dual-zone: row blank = 4x/5x/6x muted; video box = 2x + sound ON; idle = static 1st frame)
        self._hover_player = None
        self._hover_audio = None
        self._hover_video_widget = None
        self._player_has_source: bool = False
        self._hover_holder = QWidget(self)
        self._hover_holder.hide()
        self._hover_holder_layout = QVBoxLayout(self._hover_holder)
        self._hover_holder_layout.setContentsMargins(0, 0, 0, 0)
        self._active_hover_card: _ReviewMediaCard | None = None
        self._active_hover_zone: str = ""  # "" | "row_blank" | "video"
        self._pending_hover_card: _ReviewMediaCard | None = None
        self._pending_hover_zone: str = ""
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(55)
        self._hover_timer.timeout.connect(self._start_pending_hover_preview)
        self._hover_poll_timer = QTimer(self)
        self._hover_poll_timer.setInterval(55)
        self._hover_poll_timer.timeout.connect(self._evaluate_cursor_zone)

        self._settings = QSettings("FlowCue", "NativeVisualReview")
        self.setAcceptDrops(True)
        self._init_inline_player()
        self._init_ui()
        self._setup_shortcuts()
        self.refresh_flowcue_tasks()

    def _init_inline_player(self):
        if not HAS_QTMULTIMEDIA:
            return
        try:
            self._hover_video_widget = QVideoWidget(self._hover_holder)
            self._hover_video_widget.setStyleSheet("background: #0F172A;")
            self._hover_video_widget.setMouseTracking(True)
            self._hover_video_widget.installEventFilter(self)
            self._hover_holder_layout.addWidget(self._hover_video_widget)
            self._hover_player = QMediaPlayer(self)
            self._hover_audio = QAudioOutput(self)
            self._hover_audio.setVolume(0.85)
            self._hover_audio.setMuted(True)
            self._hover_player.setAudioOutput(self._hover_audio)
            self._hover_player.setVideoOutput(self._hover_video_widget)
            self._hover_player.setLoops(QMediaPlayer.Loops.Infinite)
            self._hover_player.mediaStatusChanged.connect(self._on_hover_media_status_changed)
        except Exception as e:
            print(f"[VisualReviewTab] QMediaPlayer init warning: {e}")
            self._hover_player = None

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # ── Top Bar Row 1: Source Loading + External Import + AI Review Switch ──
        top_card = QFrame()
        top_card.setStyleSheet("QFrame { background-color: #FFFDF9; border: 1px solid #E6CCB2; border-radius: 8px; }")
        top_vbox = QVBoxLayout(top_card)
        top_vbox.setContentsMargins(10, 6, 10, 6)
        top_vbox.setSpacing(6)

        row1 = QHBoxLayout()
        row1.setSpacing(6)

        self.status_badge = QLabel("🟢 原生快速审核就绪")
        self.status_badge.setStyleSheet(
            "font-size: 11px; font-weight: bold; color: #065F46; padding: 3px 8px; "
            "background: #D1FAE5; border-radius: 4px; border: none;"
        )
        row1.addWidget(self.status_badge)

        lbl_proj = QLabel("任务:")
        lbl_proj.setStyleSheet("font-size: 12px; font-weight: bold; color: #5C3D2E; border: none;")
        row1.addWidget(lbl_proj)

        self.project_combo = QComboBox()
        self.project_combo.setMinimumWidth(175)
        self.project_combo.setMaximumWidth(340)
        self.project_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.project_combo.setMinimumContentsLength(18)
        v = self.project_combo.view()
        if v is not None:
            v.setMinimumWidth(420)
            v.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.project_combo.setStyleSheet(
            "QComboBox { padding: 4px 8px; border: 1px solid #D4A373; border-radius: 4px; background: #FFFFFF; font-size: 12px; color: #5D4037; }"
        )
        self.project_combo.activated.connect(self._on_project_combo_activated)
        row1.addWidget(self.project_combo)

        btn_refresh = QPushButton("🔄")
        btn_refresh.setToolTip("刷新 FlowCue 任务列表并重载审核状态")
        btn_refresh.setFixedWidth(28)
        btn_refresh.setStyleSheet(
            "QPushButton { background: #EDE0D4; color: #5C3D2E; border: 1px solid #D4A373; border-radius: 4px; padding: 4px; font-weight: bold; }"
            "QPushButton:hover { background: #E6CCB2; }"
        )
        btn_refresh.clicked.connect(self._on_manual_refresh)
        row1.addWidget(btn_refresh)

        self.btn_load_selected = QPushButton("📥 载入任务")
        self.btn_load_selected.setToolTip("载入下拉框选中的单个 FlowCue 任务")
        self.btn_load_selected.setStyleSheet(
            "QPushButton { background-color: #6C5CE7; color: white; font-weight: bold; font-size: 12px; padding: 5px 9px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background-color: #5A4AD1; }"
        )
        self.btn_load_selected.clicked.connect(self._on_load_selected_project)
        row1.addWidget(self.btn_load_selected)

        self.btn_load_all_suites = QPushButton("📚 载入总目录")
        self.btn_load_all_suites.setToolTip("载入当前工作区全部项目（左侧按项目分套）")
        self.btn_load_all_suites.setStyleSheet(
            "QPushButton { background-color: #0984E3; color: white; font-weight: bold; font-size: 12px; padding: 5px 9px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background-color: #0770C2; }"
        )
        self.btn_load_all_suites.clicked.connect(self._on_load_all_projects_root)
        row1.addWidget(self.btn_load_all_suites)

        self.btn_import_external = QPushButton("📂 导入外部文件夹")
        self.btn_import_external.setToolTip("导入电脑上任意外部视频文件夹（也可直接将文件夹拖拽到此页面）")
        self.btn_import_external.setStyleSheet(
            "QPushButton { background-color: #0D9488; color: white; font-weight: bold; font-size: 12px; padding: 5px 9px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background-color: #0F766E; }"
        )
        self.btn_import_external.clicked.connect(self._on_import_external_folder)
        row1.addWidget(self.btn_import_external)

        row1.addStretch(1)

        # ── AI Review Switch & Controls ──
        self.chk_ai_review_enabled = QCheckBox("🤖 AI 审核")
        self.chk_ai_review_enabled.setToolTip("开启后显示 AI 视频质检操作栏，可调用 Antigravity CLI + 你的审核技能逐片打标与写返修原因")
        self.chk_ai_review_enabled.setStyleSheet(
            "QCheckBox { font-size: 12px; font-weight: bold; color: #6D28D9; padding: 3px 8px; "
            "background: #F5F3FF; border: 1px solid #C4B5FD; border-radius: 6px; }"
        )
        saved_ai_on = self._settings.value("ai_review_enabled", True, type=bool)
        self.chk_ai_review_enabled.setChecked(bool(saved_ai_on))
        self.chk_ai_review_enabled.toggled.connect(self._on_ai_switch_toggled)
        row1.addWidget(self.chk_ai_review_enabled)

        self.ai_controls_wrap = QWidget()
        self.ai_controls_wrap.setStyleSheet("background: transparent; border: none;")
        ai_lay = QHBoxLayout(self.ai_controls_wrap)
        ai_lay.setContentsMargins(0, 0, 0, 0)
        ai_lay.setSpacing(5)

        self.chk_ai_only_unreviewed = QCheckBox("仅审未审")
        self.chk_ai_only_unreviewed.setChecked(True)
        self.chk_ai_only_unreviewed.setToolTip("勾选后仅让 AI 审核尚未打标的片段，跳过已通过或已标待返修的片段")
        self.chk_ai_only_unreviewed.setStyleSheet("QCheckBox { font-size: 11px; color: #4C1D95; border: none; }")
        ai_lay.addWidget(self.chk_ai_only_unreviewed)

        self.btn_ai_audit_current = QPushButton("🚀 AI 审当前套")
        self.btn_ai_audit_current.setToolTip("将当前选中的这一套视频提交给 Antigravity AI 队列，按审核技能逐片标「通过 / 待返修 + 原因」")
        self.btn_ai_audit_current.setStyleSheet(
            "QPushButton { background: #7C3AED; color: white; font-weight: bold; font-size: 11px; padding: 5px 8px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background: #6D28D9; }"
        )
        self.btn_ai_audit_current.clicked.connect(lambda: self.enqueue_ai_video_audit(all_suites=False))
        ai_lay.addWidget(self.btn_ai_audit_current)

        self.btn_ai_audit_all = QPushButton("🚀 AI 审全部套")
        self.btn_ai_audit_all.setToolTip("将左侧已载入的每套任务分别拆分为独立 AI 队列任务依次排队完成质检（每套单独审核，避免单次视频过多超时）")
        self.btn_ai_audit_all.setStyleSheet(
            "QPushButton { background: #4F46E5; color: white; font-weight: bold; font-size: 11px; padding: 5px 8px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background: #4338CA; }"
        )
        self.btn_ai_audit_all.clicked.connect(lambda: self.enqueue_ai_video_audit(all_suites=True))
        ai_lay.addWidget(self.btn_ai_audit_all)

        self.btn_ai_rework_current = QPushButton("🛠️ AI 返修当前套")
        self.btn_ai_rework_current.setToolTip(
            "对当前套中仍保留「🔧 待返修」标签的片段（已人工点通过的自动跳过、纯镜像问题提示用一键翻转）：\n"
            "1. 自动将不合格视频无损移至本任务根目录「返修/」夹腾出槽位；\n"
            "2. 保留原预设/运镜/外语文案不变，自动追加针对性英文防穿帮物理约束词，随后可直接去全局托管重跑！"
        )
        self.btn_ai_rework_current.setStyleSheet(
            "QPushButton { background: #EA580C; color: white; font-weight: bold; font-size: 11px; padding: 5px 8px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background: #C2410C; }"
        )
        self.btn_ai_rework_current.clicked.connect(lambda: self.enqueue_ai_video_rework(all_suites=False))
        ai_lay.addWidget(self.btn_ai_rework_current)

        self.btn_ai_rework_all = QPushButton("🛠️ AI 返修全部 (0)")
        self.btn_ai_rework_all.setToolTip(
            "按项目拆分为独立 AI 返修任务排队处理全部含「🔧 待返修」的套（自动跳过 0 返修套与纯镜像翻转片段）：\n"
            "• 归档旧不合格视频至各任务「返修/」目录（不覆盖已通过片段的审核结果）；\n"
            "• 仅追加英文防穿帮约束词（不动预设与西语文案），改完即可一键重新生成！"
        )
        self.btn_ai_rework_all.setStyleSheet(
            "QPushButton { background: #D97706; color: white; font-weight: bold; font-size: 11px; padding: 5px 8px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background: #B45309; }"
        )
        self.btn_ai_rework_all.clicked.connect(lambda: self.enqueue_ai_video_rework(all_suites=True))
        ai_lay.addWidget(self.btn_ai_rework_all)

        self.btn_ai_skills = QPushButton("🎯 技能")
        self.btn_ai_skills.setToolTip("配置「快速审核 · AI 视频质检」与「快速审核 · AI 视觉返修」环节所使用的 Antigravity 技能")
        self.btn_ai_skills.setStyleSheet(
            "QPushButton { background: #EDE9FE; color: #5B21B6; font-weight: bold; font-size: 11px; padding: 4px 8px; border-radius: 5px; border: 1px solid #C4B5FD; }"
            "QPushButton:hover { background: #DDD6FE; }"
        )
        self.btn_ai_skills.clicked.connect(self._open_ai_skills_config)
        ai_lay.addWidget(self.btn_ai_skills)

        row1.addWidget(self.ai_controls_wrap)
        self.ai_controls_wrap.setVisible(self.chk_ai_review_enabled.isChecked())
        top_vbox.addLayout(row1)

        # ── Top Bar Row 2: Status Filter Pills + Cross-Suite Rework Shortcut + Playback Controls ──
        row2 = QHBoxLayout()
        row2.setSpacing(5)

        self._filter_group = QButtonGroup(self)
        self._filter_group.setExclusive(True)
        self._filter_buttons: dict[str, QPushButton] = {}
        filter_specs = [
            ("all", "全部 (0)"),
            (STATUS_REWORK, "🔧 待返修 (0)"),
            ("flip", "🔄 待翻转 (0)"),
            (STATUS_APPROVED, "✅ 通过 (0)"),
            (STATUS_UNREVIEWED, "⬜ 未审 (0)"),
            (STATUS_DEFERRED, "⏸️ 暂缓 (0)"),
        ]
        for key, label in filter_specs:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(key == "all")
            btn.setProperty("filterKey", key)
            btn.clicked.connect(lambda _checked, fk=key: self.set_status_filter(fk))
            self._filter_group.addButton(btn)
            self._filter_buttons[key] = btn
            row2.addWidget(btn)
        self._style_filter_buttons()

        self.btn_jump_all_rework = QPushButton("🔍 汇总全部待返修 (0)")
        self.btn_jump_all_rework.setToolTip("一键跨全部已载入任务筛出所有标了「待返修」的片段，集中复核 AI 写下的返修原因")
        self.btn_jump_all_rework.setStyleSheet(
            "QPushButton { background: #FEE2E2; color: #B91C1C; font-weight: bold; font-size: 11px; "
            "padding: 4px 8px; border-radius: 5px; border: 1px solid #FCA5A5; }"
            "QPushButton:hover { background: #EF4444; color: white; }"
        )
        self.btn_jump_all_rework.clicked.connect(self.show_all_rework_across_suites)
        row2.addWidget(self.btn_jump_all_rework)

        self.btn_batch_flip_all = QPushButton("🔄 一键翻转镜像 (0)")
        self.btn_batch_flip_all.setToolTip("一键将全部标记为「建议翻转」的视频执行水平左右翻转（自动备份原片到 _flip_backup/）")
        self.btn_batch_flip_all.setStyleSheet(
            "QPushButton { background: #E0F2FE; color: #0369A1; font-weight: bold; font-size: 11px; "
            "padding: 4px 8px; border-radius: 5px; border: 1px solid #7DD3FC; }"
            "QPushButton:hover { background: #0EA5E9; color: white; }"
            "QPushButton:disabled { background: #F1F5F9; color: #94A3B8; border-color: #E2E8F0; }"
        )
        self.btn_batch_flip_all.setEnabled(False)
        self.btn_batch_flip_all.clicked.connect(self._batch_flip_all_suggested)
        row2.addWidget(self.btn_batch_flip_all)

        self.chk_cross_suite = QCheckBox("🌐 跨任务")
        self.chk_cross_suite.setToolTip("勾选后在全部已载入任务/文件夹范围内应用当前状态与关键字筛选")
        self.chk_cross_suite.setStyleSheet("QCheckBox { font-size: 11px; color: #334155; border: none; }")
        self.chk_cross_suite.toggled.connect(self._on_cross_suite_toggled)
        row2.addWidget(self.chk_cross_suite)

        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("🔎 搜文件名 / 原因...")
        self.txt_search.setClearButtonEnabled(True)
        self.txt_search.setMaximumWidth(155)
        self.txt_search.setStyleSheet("QLineEdit { padding: 3px 8px; border: 1px solid #D4A373; border-radius: 4px; background: white; font-size: 11px; }")
        self.txt_search.textChanged.connect(lambda _t: self._search_coalescer.schedule())
        row2.addWidget(self.txt_search)

        row2.addStretch(1)

        lbl_bg = QLabel("空白区:")
        lbl_bg.setStyleSheet("font-size: 11px; color: #5C3D2E; border: none;")
        row2.addWidget(lbl_bg)

        self.cmb_bg_speed = QComboBox()
        self.cmb_bg_speed.addItems(["停止", "3x", "4x", "5x", "6x"])
        saved_bg = str(self._settings.value("bg_speed", "4x") or "4x")
        self.cmb_bg_speed.setCurrentText(saved_bg if saved_bg in ("停止", "3x", "4x", "5x", "6x") else "4x")
        self.cmb_bg_speed.setFixedWidth(56)
        self.cmb_bg_speed.setToolTip("鼠标悬停在某一行右侧空白区（除视频外区域）时的静音高速播放倍速（默认 4x，可选 5x/6x）")
        self.cmb_bg_speed.currentTextChanged.connect(self._on_bg_speed_changed)
        row2.addWidget(self.cmb_bg_speed)

        lbl_spd = QLabel("视频区:")
        lbl_spd.setStyleSheet("font-size: 11px; color: #5C3D2E; border: none;")
        row2.addWidget(lbl_spd)

        self.cmb_hover_speed = QComboBox()
        self.cmb_hover_speed.addItems(["1x", "1.5x", "2x"])
        saved_hv = str(self._settings.value("hover_speed", "2x") or "2x")
        self.cmb_hover_speed.setCurrentText(saved_hv if saved_hv in ("1x", "1.5x", "2x") else "2x")
        self.cmb_hover_speed.setFixedWidth(56)
        self.cmb_hover_speed.setToolTip("鼠标悬停在左侧视频画面本身时的精听播放倍速（默认 2x）")
        self.cmb_hover_speed.currentTextChanged.connect(self._on_hover_speed_changed)
        row2.addWidget(self.cmb_hover_speed)

        self.chk_hover_sound = QCheckBox("🔊出声")
        saved_snd = self._settings.value("hover_sound", True, type=bool)
        self.chk_hover_sound.setChecked(bool(saved_snd))
        self.chk_hover_sound.setToolTip("鼠标悬停在视频画面本身时默认有声音；移到右侧空白区自动静音高速播放，移出整行停止回首帧")
        self.chk_hover_sound.setStyleSheet("QCheckBox { font-size: 11px; color: #5C3D2E; border: none; }")
        self.chk_hover_sound.toggled.connect(self._on_hover_sound_toggled)
        row2.addWidget(self.chk_hover_sound)

        self.chk_quick_delete = QCheckBox("⚡直删")
        self.chk_quick_delete.setChecked(False)
        self.chk_quick_delete.setToolTip("勾选后点击「🗑️ 删除」免弹窗直接移入系统回收站（适合人工极速筛片，回收站仍可随时恢复）")
        self.chk_quick_delete.setStyleSheet("QCheckBox { font-size: 11px; color: #991B1B; border: none; }")
        row2.addWidget(self.chk_quick_delete)

        self.chk_auto_advance = QCheckBox("⤵ 跳下条")
        saved_adv = self._settings.value("auto_advance_on_pass", True, type=bool)
        self.chk_auto_advance.setChecked(bool(saved_adv))
        self.chk_auto_advance.setToolTip("勾选后点击「✅ 通过」或按快捷键 1 自动滚动定位到下一条片段（支持 ↑/↓ 切换行、Delete 删当前行）")
        self.chk_auto_advance.setStyleSheet("QCheckBox { font-size: 11px; color: #047857; border: none; }")
        self.chk_auto_advance.toggled.connect(lambda v: self._settings.setValue("auto_advance_on_pass", bool(v)))
        row2.addWidget(self.chk_auto_advance)

        self.cmb_card_size = QComboBox()
        self.cmb_card_size.addItems(["小图", "中图", "大图"])
        saved_sz = str(self._settings.value("row_video_size", "中图") or "中图")
        self.cmb_card_size.setCurrentText(saved_sz if saved_sz in ("小图", "中图", "大图") else "中图")
        self.cmb_card_size.setFixedWidth(58)
        self.cmb_card_size.setToolTip("调整每行左侧视频预览画面的尺寸（默认中图已是旧版的 2 倍大）")
        self.cmb_card_size.currentTextChanged.connect(self._on_row_size_changed)
        row2.addWidget(self.cmb_card_size)

        self.btn_copy_rework_report = QPushButton("📋 复制")
        self.btn_copy_rework_report.setToolTip("将当前视图中全部「待返修」片段路径与原因复制到剪贴板")
        self.btn_copy_rework_report.setStyleSheet(
            "QPushButton { background: #F1F5F9; color: #334155; font-size: 11px; font-weight: bold; padding: 4px 7px; border-radius: 4px; border: 1px solid #CBD5E1; }"
            "QPushButton:hover { background: #E2E8F0; }"
        )
        self.btn_copy_rework_report.clicked.connect(self._copy_rework_summary_to_clipboard)
        row2.addWidget(self.btn_copy_rework_report)

        top_vbox.addLayout(row2)
        root.addWidget(top_card)

        # ── Main 3-Pane Splitter: Left Suites | Center Video Grid | Right Inspector ──
        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left Pane: Suites list
        left_frame = QFrame()
        left_frame.setMinimumWidth(210)
        left_frame.setMaximumWidth(340)
        left_frame.setStyleSheet("QFrame { background: #FFFDF9; border: 1px solid #E6CCB2; border-radius: 8px; }")
        left_lay = QVBoxLayout(left_frame)
        left_lay.setContentsMargins(6, 6, 6, 6)
        left_lay.setSpacing(4)

        left_hdr = QHBoxLayout()
        self.lbl_suites_hdr = QLabel("📚 已载入套列表 (0)")
        self.lbl_suites_hdr.setStyleSheet("font-size: 12px; font-weight: bold; color: #5C3D2E; border: none;")
        left_hdr.addWidget(self.lbl_suites_hdr, 1)

        btn_clear_suites = QPushButton("清空")
        btn_clear_suites.setToolTip("清空左侧已载入列表（不删除任何本地文件）")
        btn_clear_suites.setStyleSheet("QPushButton { font-size: 10px; color: #7F4F24; background: #EDE0D4; border: none; border-radius: 4px; padding: 2px 6px; } QPushButton:hover { background: #E6CCB2; }")
        btn_clear_suites.clicked.connect(self._clear_loaded_suites)
        left_hdr.addWidget(btn_clear_suites)
        left_lay.addLayout(left_hdr)

        self.list_suites = QListWidget()
        self.list_suites.setStyleSheet(
            "QListWidget { border: none; background: transparent; font-size: 12px; outline: 0; }"
            "QListWidget::item { padding: 7px 6px; border-radius: 6px; margin-bottom: 3px; border: 1px solid #F0E6DC; background: #FFFFFF; }"
            "QListWidget::item:selected { background: #EDE9FE; border: 1px solid #8B5CF6; color: #3B0764; font-weight: bold; }"
            "QListWidget::item:hover:!selected { background: #FFF7ED; }"
        )
        self.list_suites.currentItemChanged.connect(self._on_suite_selection_changed)
        self.list_suites.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_suites.customContextMenuRequested.connect(self._show_suite_context_menu)
        left_lay.addWidget(self.list_suites, 1)

        lbl_drop_hint = QLabel("💡 可直接将任意外部文件夹拖入此处")
        lbl_drop_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_drop_hint.setStyleSheet("font-size: 10px; color: #9C7A5B; border: none; padding: 2px;")
        left_lay.addWidget(lbl_drop_hint)
        self.splitter.addWidget(left_frame)

        # Center Pane: Cached Per-Suite Scroll Stack + Animated Circular Loading Overlay
        center_frame = QFrame()
        center_frame.setStyleSheet("QFrame { background: #FAF6F1; border: 1px solid #E6CCB2; border-radius: 8px; }")
        center_lay = QVBoxLayout(center_frame)
        center_lay.setContentsMargins(6, 6, 6, 6)
        center_lay.setSpacing(4)

        self.lbl_grid_banner = QLabel("请载入 FlowCue 任务或拖入外部视频文件夹开始快速审核")
        self.lbl_grid_banner.setStyleSheet("font-size: 12px; font-weight: bold; color: #5C3D2E; border: none; padding: 2px 4px;")
        center_lay.addWidget(self.lbl_grid_banner)

        self.center_stack = QStackedWidget()
        self.center_stack.setStyleSheet("background: transparent; border: none;")

        self.pages_stack = QStackedWidget()
        self.pages_stack.setStyleSheet(_PAGES_SHARED_QSS + "QStackedWidget { background: transparent; border: none; }")
        self._empty_page = _SuiteScrollPage(
            ("__EMPTY__", "all", "", "中图"),
            [],
            vid_size=(290, 516),
            is_cross=False,
            page_gen=0,
            parent=self.pages_stack,
        )
        self.pages_stack.addWidget(self._empty_page)
        self.pages_stack.setCurrentWidget(self._empty_page)
        self.scroll_area = self._empty_page
        self.grid_container = self._empty_page.container
        self.grid_layout = self._empty_page.rows_layout

        self._loading_overlay = _LoadingOverlayPage(self.center_stack)
        self.center_stack.addWidget(self.pages_stack)
        self.center_stack.addWidget(self._loading_overlay)
        self.center_stack.setCurrentWidget(self.pages_stack)
        center_lay.addWidget(self.center_stack, 1)
        self.splitter.addWidget(center_frame)

        # Right Pane: Selected Clip Inspector & Rework Note Editor
        self.inspector_frame = QFrame()
        self.inspector_frame.setMinimumWidth(250)
        self.inspector_frame.setMaximumWidth(360)
        self.inspector_frame.setStyleSheet("QFrame { background: #FFFDF9; border: 1px solid #E6CCB2; border-radius: 8px; }")
        ins_lay = QVBoxLayout(self.inspector_frame)
        ins_lay.setContentsMargins(10, 10, 10, 10)
        ins_lay.setSpacing(8)

        lbl_ins_hdr = QLabel("📋 片段审核与返修备注")
        lbl_ins_hdr.setStyleSheet("font-size: 13px; font-weight: bold; color: #5C3D2E; border: none;")
        ins_lay.addWidget(lbl_ins_hdr)

        self.lbl_ins_file = QLabel("未选中片段")
        self.lbl_ins_file.setWordWrap(True)
        self.lbl_ins_file.setStyleSheet("font-size: 12px; font-weight: bold; color: #1E293B; border: none;")
        ins_lay.addWidget(self.lbl_ins_file)

        self.lbl_ins_meta = QLabel("单击左侧任意视频卡片即可查看/修改标签与返修原因；双击弹出高清逐帧复核窗口。")
        self.lbl_ins_meta.setWordWrap(True)
        self.lbl_ins_meta.setStyleSheet("font-size: 11px; color: #64748B; border: none;")
        ins_lay.addWidget(self.lbl_ins_meta)

        ins_st1 = QHBoxLayout()
        self.btn_ins_pass = QPushButton("✅ 通过 (1)")
        self.btn_ins_pass.setStyleSheet("QPushButton { background: #10B981; color: white; font-weight: bold; padding: 6px; border-radius: 5px; border: none; } QPushButton:hover { background: #059669; }")
        self.btn_ins_pass.clicked.connect(lambda: self._apply_status_to_selected(STATUS_APPROVED, auto_advance=True))
        ins_st1.addWidget(self.btn_ins_pass)

        self.btn_ins_rework = QPushButton("🔧 待返修 (2)")
        self.btn_ins_rework.setStyleSheet("QPushButton { background: #EF4444; color: white; font-weight: bold; padding: 6px; border-radius: 5px; border: none; } QPushButton:hover { background: #DC2626; }")
        self.btn_ins_rework.clicked.connect(lambda: self._apply_status_to_selected(STATUS_REWORK, focus_note=True))
        ins_st1.addWidget(self.btn_ins_rework)
        ins_lay.addLayout(ins_st1)

        ins_st2 = QHBoxLayout()
        self.btn_ins_defer = QPushButton("⏸️ 移入暂缓 (3)")
        self.btn_ins_defer.setToolTip("将选中片段移入同级「暂缓」文件夹（无损不删除）")
        self.btn_ins_defer.setStyleSheet("QPushButton { background: #F59E0B; color: white; font-weight: bold; padding: 5px; border-radius: 5px; border: none; } QPushButton:hover { background: #D97706; }")
        self.btn_ins_defer.clicked.connect(self._defer_selected_item)
        ins_st2.addWidget(self.btn_ins_defer)

        self.btn_ins_flip = QPushButton("🔄 左右翻转")
        self.btn_ins_flip.setToolTip("将选中视频执行水平左右翻转（自动备份原片到 _flip_backup/）")
        self.btn_ins_flip.setStyleSheet("QPushButton { background: #0EA5E9; color: white; font-weight: bold; padding: 5px; border-radius: 5px; border: none; } QPushButton:hover { background: #0284C7; }")
        self.btn_ins_flip.clicked.connect(self._flip_selected_item)
        ins_st2.addWidget(self.btn_ins_flip)
        ins_lay.addLayout(ins_st2)

        self.btn_ins_unreview = QPushButton("⬜ 重置未审")
        self.btn_ins_unreview.setStyleSheet("QPushButton { background: #E2E8F0; color: #334155; font-weight: bold; padding: 4px; border-radius: 5px; border: none; } QPushButton:hover { background: #CBD5E1; }")
        self.btn_ins_unreview.clicked.connect(lambda: self._apply_status_to_selected(STATUS_UNREVIEWED))
        ins_lay.addWidget(self.btn_ins_unreview)

        lbl_ins_note = QLabel("返修原因 / 备注（AI 审片结果也会写在此处）:")
        lbl_ins_note.setStyleSheet("font-size: 11px; font-weight: bold; color: #5C3D2E; border: none;")
        ins_lay.addWidget(lbl_ins_note)

        self.txt_ins_note = QTextEdit()
        self.txt_ins_note.setPlaceholderText("例如：第 2 秒左手多指穿帮，需重新生成...")
        self.txt_ins_note.setStyleSheet("QTextEdit { background: #FFFFFF; border: 1px solid #D4A373; border-radius: 6px; padding: 6px; font-size: 12px; }")
        ins_lay.addWidget(self.txt_ins_note, 1)

        self.btn_ins_save_note = QPushButton("💾 保存备注")
        self.btn_ins_save_note.setStyleSheet("QPushButton { background: #2563EB; color: white; font-weight: bold; padding: 6px; border-radius: 5px; border: none; } QPushButton:hover { background: #1D4ED8; }")
        self.btn_ins_save_note.clicked.connect(self._save_inspector_note)
        ins_lay.addWidget(self.btn_ins_save_note)

        ins_ops = QHBoxLayout()
        self.btn_ins_zoom = QPushButton("🔍 大图播放")
        self.btn_ins_zoom.setStyleSheet("QPushButton { background: #EDE9FE; color: #5B21B6; font-weight: bold; padding: 5px 8px; border-radius: 5px; border: 1px solid #C4B5FD; }")
        self.btn_ins_zoom.clicked.connect(self._open_selected_in_dialog)
        ins_ops.addWidget(self.btn_ins_zoom)

        self.btn_ins_folder = QPushButton("📂 定位")
        self.btn_ins_folder.setStyleSheet("QPushButton { background: #EDE0D4; color: #5C3D2E; font-weight: bold; padding: 5px 8px; border-radius: 5px; border: 1px solid #D4A373; }")
        self.btn_ins_folder.clicked.connect(self._open_selected_folder)
        ins_ops.addWidget(self.btn_ins_folder)
        ins_lay.addLayout(ins_ops)

        self.btn_ins_delete = QPushButton("🗑️ 移入回收站")
        self.btn_ins_delete.setStyleSheet("QPushButton { background: #FEE2E2; color: #B91C1C; font-weight: bold; padding: 6px; border-radius: 5px; border: 1px solid #FCA5A5; } QPushButton:hover { background: #FECACA; }")
        self.btn_ins_delete.clicked.connect(self._delete_selected_item)
        ins_lay.addWidget(self.btn_ins_delete)

        self._set_inspector_enabled(False)
        self.splitter.addWidget(self.inspector_frame)
        self.splitter.setSizes([240, 760, 280])
        self.splitter.setStretchFactor(1, 1)

        root.addWidget(self.splitter, 1)

    def _setup_shortcuts(self):
        QShortcut(QKeySequence("1"), self, activated=lambda: self._on_shortcut_status(STATUS_APPROVED))
        QShortcut(QKeySequence("2"), self, activated=lambda: self._on_shortcut_status(STATUS_REWORK))
        QShortcut(QKeySequence("3"), self, activated=self._on_shortcut_defer)
        QShortcut(QKeySequence(Qt.Key.Key_Up), self, activated=lambda: self._on_shortcut_step(-1))
        QShortcut(QKeySequence(Qt.Key.Key_Down), self, activated=lambda: self._on_shortcut_step(1))
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self, activated=self._on_shortcut_delete)

    def _is_typing_input(self) -> bool:
        fw = self.focusWidget()
        return fw in (self.txt_ins_note, self.txt_search)

    def _on_shortcut_status(self, st: str):
        if self.isVisible() and not self._is_typing_input():
            self._apply_status_to_selected(
                st,
                focus_note=(st == STATUS_REWORK),
                auto_advance=(st == STATUS_APPROVED),
            )

    def _on_shortcut_defer(self):
        if self.isVisible() and not self._is_typing_input():
            self._defer_selected_item()

    def _on_shortcut_step(self, delta: int):
        if self.isVisible() and not self._is_typing_input():
            self._step_selected_row(delta)

    def _on_shortcut_delete(self):
        if self.isVisible() and not self._is_typing_input():
            item = self._find_item_by_path(self._selected_item_path)
            if item:
                self._delete_item_safe(item, confirm=not self.chk_quick_delete.isChecked())

    def _style_filter_buttons(self):
        for key, btn in self._filter_buttons.items():
            checked = btn.isChecked()
            if key == STATUS_REWORK:
                if checked:
                    btn.setStyleSheet("QPushButton { background: #EF4444; color: white; font-weight: bold; font-size: 11px; padding: 4px 8px; border-radius: 5px; border: 1px solid #DC2626; }")
                else:
                    btn.setStyleSheet("QPushButton { background: #FEF2F2; color: #B91C1C; font-weight: bold; font-size: 11px; padding: 4px 8px; border-radius: 5px; border: 1px solid #FECACA; } QPushButton:hover { background: #FEE2E2; }")
            elif key == "flip":
                if checked:
                    btn.setStyleSheet("QPushButton { background: #0EA5E9; color: white; font-weight: bold; font-size: 11px; padding: 4px 8px; border-radius: 5px; border: 1px solid #0284C7; }")
                else:
                    btn.setStyleSheet("QPushButton { background: #F0F9FF; color: #0369A1; font-weight: bold; font-size: 11px; padding: 4px 8px; border-radius: 5px; border: 1px solid #BAE6FD; } QPushButton:hover { background: #E0F2FE; }")
            elif key == STATUS_APPROVED:
                if checked:
                    btn.setStyleSheet("QPushButton { background: #10B981; color: white; font-weight: bold; font-size: 11px; padding: 4px 8px; border-radius: 5px; border: 1px solid #059669; }")
                else:
                    btn.setStyleSheet("QPushButton { background: #ECFDF5; color: #047857; font-weight: bold; font-size: 11px; padding: 4px 8px; border-radius: 5px; border: 1px solid #A7F3D0; } QPushButton:hover { background: #D1FAE5; }")
            else:
                if checked:
                    btn.setStyleSheet("QPushButton { background: #5C3D2E; color: white; font-weight: bold; font-size: 11px; padding: 4px 8px; border-radius: 5px; border: 1px solid #4A3022; }")
                else:
                    btn.setStyleSheet("QPushButton { background: #F5EFE9; color: #5C3D2E; font-weight: bold; font-size: 11px; padding: 4px 8px; border-radius: 5px; border: 1px solid #E6CCB2; } QPushButton:hover { background: #EDE0D4; }")

    # ── Lifecycle & Drag-and-Drop ──────────────────────────────────────────────────────

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_flowcue_tasks()
        if not self._auto_loaded_initial and not self._suites and not self._is_loading:
            self._auto_loaded_initial = True
            base_p = self._resolve_active_workspace_base_path()
            if base_p and os.path.isdir(base_p):
                self.load_folder_async(base_p, append=False)

    def hideEvent(self, event):
        self._batch_render_timer.stop()
        self.stop_all_video_previews()
        super().hideEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)

    def eventFilter(self, watched, event):
        etype = event.type()
        if watched is self._hover_video_widget:
            if etype in (QEvent.Type.MouseMove, QEvent.Type.Enter, QEvent.Type.Leave):
                self._evaluate_cursor_zone()
            elif etype == QEvent.Type.MouseButtonPress and self._active_hover_card is not None:
                try:
                    if event.button() == Qt.MouseButton.LeftButton:
                        self._on_card_clicked(self._active_hover_card.item)
                except Exception:
                    pass
            elif etype == QEvent.Type.MouseButtonDblClick and self._active_hover_card is not None:
                try:
                    if event.button() == Qt.MouseButton.LeftButton:
                        self._on_card_double_clicked(self._active_hover_card.item)
                except Exception:
                    pass
        elif self.scroll_area is not None and watched is self.scroll_area.viewport():
            if etype == QEvent.Type.Leave:
                self._evaluate_cursor_zone()
            elif etype == QEvent.Type.MouseMove:
                self._evaluate_cursor_zone()
        return super().eventFilter(watched, event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                if u.isLocalFile() and os.path.isdir(u.toLocalFile()):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event):
        dirs = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile() and os.path.isdir(u.toLocalFile())]
        if dirs:
            self.load_folder_async(dirs, append=bool(self._suites))
            event.acceptProposedAction()

    # ── FlowCue Task Discovery & Folder Loading ────────────────────────────────────────

    def _resolve_active_workspace_base_path(self) -> str:
        mw = self.window()
        active_ws = getattr(mw, "active_workspace", None) if mw is not None else None
        sm = getattr(active_ws, "storage_manager", None) if active_ws is not None else None
        if not sm and mw is not None and hasattr(mw, "storage_manager"):
            sm = getattr(mw, "storage_manager", None)
        if not sm:
            sm = self.storage_manager
        base_p = sm.get_base_path() if sm else None
        return str(base_p) if base_p else ""

    def refresh_flowcue_tasks(self):
        """扫描所有 FlowCue 项目任务，填充顶部任务下拉框。"""
        cur_data = self.project_combo.currentData()
        self.project_combo.blockSignals(True)
        self.project_combo.clear()
        entries = []

        main_win = self.window()
        if main_win is not None and hasattr(main_win, "storage_manager"):
            self.storage_manager = getattr(main_win, "storage_manager", self.storage_manager)

        try:
            seen_paths = set()
            if main_win is not None and hasattr(main_win, "get_all_workspaces"):
                workspaces = list(main_win.get_all_workspaces() or [])
                active_ws = getattr(main_win, "active_workspace", None)
                if active_ws in workspaces:
                    workspaces = [active_ws] + [w for w in workspaces if w is not active_ws]
                multi_ws = len(workspaces) > 1
                for ws in workspaces:
                    sm = getattr(ws, "storage_manager", None)
                    if not sm:
                        continue
                    ws_name = getattr(ws, "workspace_name", "") or "项目管理"
                    for p in sm.list_projects():
                        p_path = str(p.get("path", "") if isinstance(p, dict) else p)
                        if not p_path or not os.path.isdir(p_path):
                            continue
                        norm_p = os.path.normcase(os.path.abspath(p_path))
                        if norm_p in seen_paths:
                            continue
                        seen_paths.add(norm_p)
                        entries.append({"label": _format_task_combo_label(p, p_path, ws_name, multi_ws), "path": p_path})
            elif self.storage_manager:
                for p in self.storage_manager.list_projects():
                    p_path = str(p.get("path", "") if isinstance(p, dict) else p)
                    if not p_path or not os.path.isdir(p_path):
                        continue
                    entries.append({"label": _format_task_combo_label(p, p_path, "", False), "path": p_path})
        except Exception as e:
            print(f"[VisualReviewTab] refresh_flowcue_tasks warning: {e}")

        self._project_entries = entries
        if not entries:
            self.project_combo.addItem("（暂无项目任务）", "")
            self.btn_load_selected.setEnabled(False)
        else:
            restore_idx = 0
            widest_px = 0
            fm = self.project_combo.fontMetrics()
            for idx, item in enumerate(entries):
                self.project_combo.addItem(item["label"], item["path"])
                self.project_combo.setItemData(idx, f"{item['label']}\n{item['path']}", Qt.ItemDataRole.ToolTipRole)
                widest_px = max(widest_px, fm.horizontalAdvance(item["label"]))
                if cur_data and os.path.normcase(str(cur_data)) == os.path.normcase(item["path"]):
                    restore_idx = idx
            view = self.project_combo.view()
            if view is not None:
                view.setMinimumWidth(min(560, max(420, widest_px + 42)))
            self.project_combo.setCurrentIndex(restore_idx)
            self.btn_load_selected.setEnabled(True)
        self.project_combo.blockSignals(False)

    def _on_manual_refresh(self):
        self.refresh_flowcue_tasks()
        self.reload_review_states_from_disk()

    def _on_project_combo_activated(self, _index: int):
        folder_path = self.project_combo.currentData()
        if folder_path and os.path.isdir(str(folder_path)):
            self.load_folder_async(str(folder_path), append=False)

    def _on_load_selected_project(self):
        folder_path = self.project_combo.currentData()
        if not folder_path or not os.path.isdir(str(folder_path)):
            QMessageBox.information(self, "提示", "请先选择一个有效的 FlowCue 任务。")
            return
        self.load_folder_async(str(folder_path), append=False)

    def _on_load_all_projects_root(self):
        base_path = self._resolve_active_workspace_base_path()
        if not base_path or not os.path.isdir(base_path):
            QMessageBox.information(self, "提示", "当前工作区尚未设置有效存储路径。")
            return
        self.load_folder_async(base_path, append=False)

    def _on_import_external_folder(self):
        start_dir = str(self._settings.value("last_external_dir", "") or "")
        if not start_dir or not os.path.isdir(start_dir):
            start_dir = self._resolve_active_workspace_base_path() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "导入外部视频文件夹（支持含多个子文件夹分套）", start_dir)
        if not chosen or not os.path.isdir(chosen):
            return
        self._settings.setValue("last_external_dir", chosen)
        self.load_folder_async(chosen, append=bool(self._suites))

    def select_project_by_path(self, project_path):
        """供 MainWindow.open_in_visual_review(project_path) 调用，直接定位并加载对应项目。"""
        if not project_path:
            return
        target = str(project_path)
        self.refresh_flowcue_tasks()
        for i in range(self.project_combo.count()):
            data_p = self.project_combo.itemData(i)
            if data_p and os.path.normcase(str(data_p)) == os.path.normcase(target):
                self.project_combo.setCurrentIndex(i)
                break
        self._auto_loaded_initial = True
        self.load_folder_async(target, append=False)

    def load_folder_async(self, folder_path: str | list[str], *, append: bool = False):
        """后台异步载入任务目录并预热各套首帧封面（显示圆形加载转圈与进度条，不卡界面，载入完切换任务零卡顿）。"""
        raw_list = [folder_path] if isinstance(folder_path, str) else list(folder_path or [])
        valid_paths = [p for p in raw_list if p and is_safe_local_dir(p)]
        if not valid_paths:
            return
        self._auto_loaded_initial = True
        self._is_loading = True
        self._batch_render_timer.stop()
        self.stop_all_video_previews()
        self._load_generation += 1
        lgen = self._load_generation

        title = f"正在载入：{Path(valid_paths[0]).name}" if len(valid_paths) == 1 else f"正在载入 {len(valid_paths)} 个文件夹..."
        self._loading_overlay.start_loading(title, "正在后台扫描任务并预热首帧封面，请稍候...")
        self.center_stack.setCurrentWidget(self._loading_overlay)
        self.status_badge.setText("⏳ 正在载入任务...")
        self._load_pool.start(_LoadSuitesTask(lgen, valid_paths, append, self._load_signals))

    def _on_async_load_progress(self, load_gen: int, cur: int, total: int, detail: str):
        if load_gen != self._load_generation:
            return
        self._loading_overlay.set_progress(cur, total, detail)
        self.status_badge.setText(f"⏳ {detail[:26]}")

    def _on_async_load_finished(self, load_gen: int, append: bool, loaded_suites: list, preloaded: dict):
        if load_gen != self._load_generation:
            return
        self._is_loading = False
        self._loading_overlay.stop_loading()

        # Populate L1 memory cover cache from background pre-warmed QImages (zero disk/FFmpeg cost on switch!)
        for _norm_fp, tup in (preloaded or {}).items():
            try:
                ck, qimg, meta = tup
                if ck and isinstance(qimg, QImage) and not qimg.isNull():
                    pix = QPixmap.fromImage(qimg)
                    if not pix.isNull():
                        _VR_MEM_CACHE[ck] = (pix, dict(meta or {}))
                        _VR_MEM_CACHE.move_to_end(ck)
            except Exception:
                continue
        while len(_VR_MEM_CACHE) > _VR_MEM_CACHE_MAX:
            _VR_MEM_CACHE.popitem(last=False)

        self._apply_loaded_suites(loaded_suites, append=append)
        self.center_stack.setCurrentWidget(self.pages_stack)

    def _apply_loaded_suites(self, loaded_suites: list[dict[str, Any]], *, append: bool = False):
        self._invalidate_page_cache()
        if not append:
            self._suites = []

        existing_map = {os.path.normcase(os.path.abspath(s["suite_dir"])): idx for idx, s in enumerate(self._suites)}
        first_new_dir = ""
        for suite_obj in (loaded_suites or []):
            sd = suite_obj["suite_dir"]
            norm_sd = os.path.normcase(os.path.abspath(sd))
            if norm_sd in existing_map:
                self._suites[existing_map[norm_sd]] = suite_obj
            else:
                existing_map[norm_sd] = len(self._suites)
                self._suites.append(suite_obj)
            if not first_new_dir:
                first_new_dir = sd

        if len(self._suites) == 1:
            self._active_suite_key = self._suites[0]["suite_dir"]
            self._cross_suite_filter = False
            self.chk_cross_suite.blockSignals(True)
            self.chk_cross_suite.setChecked(False)
            self.chk_cross_suite.blockSignals(False)
        elif not append and len(self._suites) > 1:
            self._active_suite_key = self._suites[0]["suite_dir"]
            self._cross_suite_filter = False
            self.chk_cross_suite.blockSignals(True)
            self.chk_cross_suite.setChecked(False)
            self.chk_cross_suite.blockSignals(False)
        elif first_new_dir:
            self._active_suite_key = first_new_dir

        self._refresh_suites_sidebar()
        self._rebuild_grid()
        total_clips = sum(len(s["items"]) for s in self._suites)
        self.status_badge.setText(f"🟢 已载入 {len(self._suites)} 套 · {total_clips} 条")

    def load_folder_in_visual_review(self, folder_path: str, *, append: bool = False):
        """同步载入目录接口（兼容编程调用与自动化测试）。"""
        if not folder_path or not is_safe_local_dir(folder_path):
            return
        self._auto_loaded_initial = True
        self.stop_all_video_previews()
        discovered = discover_suites_from_folder(folder_path, include_images=False)
        loaded_suites: list[dict[str, Any]] = []
        for st in discovered:
            sd = st["suite_dir"]
            items = collect_suite_review_items(sd, suite_name=st["suite_name"], include_images=False)
            loaded_suites.append({
                "suite_dir": sd,
                "suite_name": st["suite_name"],
                "is_flowcue_project": bool(st.get("is_flowcue_project")),
                "items": items,
            })
        self._apply_loaded_suites(loaded_suites, append=append)
        self.center_stack.setCurrentWidget(self.pages_stack)

    def reload_review_states_from_disk(self, payload: dict | None = None):
        """重新从磁盘 `flowcue_review.json` 刷新已载入套的审核状态与备注（支持按 `suite_dir` 局部刷新）。"""
        if not self._suites:
            return
        self.stop_all_video_previews()
        target_dir_raw = str((payload or {}).get("suite_dir") or "").strip() if isinstance(payload, dict) else ""
        matched_suite = None
        if target_dir_raw:
            norm_t = os.path.normcase(os.path.abspath(target_dir_raw))
            for s in self._suites:
                if os.path.normcase(os.path.abspath(s["suite_dir"])) == norm_t:
                    matched_suite = s
                    break
        if matched_suite is not None:
            self._invalidate_page_cache(suite_dir=matched_suite["suite_dir"])
            matched_suite["items"] = collect_suite_review_items(
                matched_suite["suite_dir"],
                suite_name=matched_suite["suite_name"],
                include_images=False,
            )
        else:
            self._invalidate_page_cache()
            for s in self._suites:
                s["items"] = collect_suite_review_items(
                    s["suite_dir"],
                    suite_name=s["suite_name"],
                    include_images=False,
                )
        self._refresh_suites_sidebar()
        self._rebuild_grid()
        self._refresh_inspector_for_selected()

    def _clear_loaded_suites(self):
        self._load_generation += 1
        self._is_loading = False
        self._loading_overlay.stop_loading()
        self.center_stack.setCurrentWidget(self.pages_stack)
        self.stop_all_video_previews()
        self._invalidate_page_cache()
        self._suites = []
        self._selected_item_path = ""
        self._active_suite_key = self._ALL_SUITES_KEY
        self._refresh_suites_sidebar()
        self._rebuild_grid()
        self._set_inspector_enabled(False)
        self.status_badge.setText("🟢 原生快速审核就绪")

    # ── Sidebar & Filtering ────────────────────────────────────────────────────────────

    def _all_loaded_items(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for s in self._suites:
            out.extend(s.get("items") or [])
        return out

    def _get_scope_items(self) -> list[dict[str, Any]]:
        if self._cross_suite_filter or self._active_suite_key == self._ALL_SUITES_KEY:
            return self._all_loaded_items()
        norm_active = os.path.normcase(os.path.abspath(self._active_suite_key)) if self._active_suite_key else ""
        for s in self._suites:
            if os.path.normcase(os.path.abspath(s["suite_dir"])) == norm_active:
                return list(s.get("items") or [])
        return self._all_loaded_items()

    def _refresh_suites_sidebar(self):
        self.list_suites.blockSignals(True)
        self.list_suites.clear()

        all_items = self._all_loaded_items()
        all_sum = summarize_review_items(all_items)
        self.lbl_suites_hdr.setText(f"📚 已载入套列表 ({len(self._suites)})")
        self.btn_ai_audit_all.setText(f"🚀 AI 审全部 ({len(self._suites)}套)")
        self.btn_jump_all_rework.setText(f"🔍 汇总全部待返修 ({all_sum[STATUS_REWORK]})")
        flip_cnt = int(all_sum.get("flip", 0))
        self.btn_batch_flip_all.setText(f"🔄 一键翻转镜像 ({flip_cnt})")
        self.btn_batch_flip_all.setEnabled(flip_cnt > 0 and not self._batch_flip_running)

        true_rework_suites = 0
        true_rework_clips = 0
        for s in self._suites:
            tr = [
                it for it in (s.get("items") or [])
                if normalize_review_status(it.get("status")) == STATUS_REWORK and not is_flip_only_item(it)
            ]
            if tr:
                true_rework_suites += 1
                true_rework_clips += len(tr)
        if true_rework_clips > 0:
            self.btn_ai_rework_all.setText(f"🛠️ AI 返修全部 ({true_rework_suites}套·{true_rework_clips}条)")
        else:
            self.btn_ai_rework_all.setText("🛠️ AI 返修全部 (0)")

        if self._suites:
            top_it = QListWidgetItem(
                f"🌐 全部已载入汇总 ({len(self._suites)} 套)\n"
                f"   总{all_sum['total']} · ✅{all_sum[STATUS_APPROVED]} · 🔧{all_sum[STATUS_REWORK]} · ⬜{all_sum[STATUS_UNREVIEWED]}"
            )
            top_it.setData(Qt.ItemDataRole.UserRole, self._ALL_SUITES_KEY)
            if all_sum[STATUS_REWORK] > 0:
                top_it.setForeground(QColor("#B91C1C"))
            self.list_suites.addItem(top_it)

        select_row = 0
        norm_active = (
            os.path.normcase(os.path.abspath(self._active_suite_key))
            if self._active_suite_key and self._active_suite_key != self._ALL_SUITES_KEY
            else ""
        )
        for s in self._suites:
            st = summarize_review_items(s.get("items") or [])
            rework_cnt = st[STATUS_REWORK]
            prefix = "🔧 " if rework_cnt > 0 else ("✅ " if st["total"] > 0 and st[STATUS_APPROVED] == st["total"] else "📁 ")
            txt = (
                f"{prefix}{s['suite_name']}\n"
                f"   总{st['total']} · ✅{st[STATUS_APPROVED]} · 🔧{rework_cnt} · ⬜{st[STATUS_UNREVIEWED]}"
            )
            li = QListWidgetItem(txt)
            li.setData(Qt.ItemDataRole.UserRole, s["suite_dir"])
            li.setToolTip(f"{s['suite_name']}\n{s['suite_dir']}")
            if rework_cnt > 0:
                li.setForeground(QColor("#B91C1C"))
            self.list_suites.addItem(li)
            if norm_active and os.path.normcase(os.path.abspath(s["suite_dir"])) == norm_active:
                select_row = self.list_suites.count() - 1

        if self.list_suites.count() > 0:
            if self._cross_suite_filter or self._active_suite_key == self._ALL_SUITES_KEY:
                self.list_suites.setCurrentRow(0)
            else:
                self.list_suites.setCurrentRow(select_row)
        self.list_suites.blockSignals(False)

    def _on_suite_selection_changed(self, current: QListWidgetItem | None, _previous):
        if current is None:
            return
        key = str(current.data(Qt.ItemDataRole.UserRole) or "")
        if key == self._ALL_SUITES_KEY:
            self._active_suite_key = self._ALL_SUITES_KEY
            self._cross_suite_filter = True
            self.chk_cross_suite.blockSignals(True)
            self.chk_cross_suite.setChecked(True)
            self.chk_cross_suite.blockSignals(False)
        else:
            self._active_suite_key = key
            self._cross_suite_filter = False
            self.chk_cross_suite.blockSignals(True)
            self.chk_cross_suite.setChecked(False)
            self.chk_cross_suite.blockSignals(False)
        self._rebuild_grid()

    def _show_suite_context_menu(self, pos):
        it = self.list_suites.itemAt(pos)
        if it is None:
            return
        key = str(it.data(Qt.ItemDataRole.UserRole) or "")
        if not key or key == self._ALL_SUITES_KEY:
            return
        menu = QMenu(self)
        act_ai = QAction("🤖 AI 审核此套视频", self)
        act_ai.triggered.connect(lambda: self.enqueue_ai_video_audit(all_suites=False, override_suite_dirs=[key]))
        menu.addAction(act_ai)

        act_rework = QAction("🛠️ AI 返修此套待返修视频", self)
        act_rework.triggered.connect(lambda: self.enqueue_ai_video_rework(all_suites=False, override_suite_dirs=[key]))
        menu.addAction(act_rework)

        act_open = QAction("📂 在资源管理器中打开", self)
        act_open.triggered.connect(lambda: _open_path_in_explorer(key))
        menu.addAction(act_open)

        act_rm = QAction("✕ 从列表移除（不删本地文件）", self)
        act_rm.triggered.connect(lambda: self._remove_suite_from_list(key))
        menu.addAction(act_rm)
        menu.exec(self.list_suites.mapToGlobal(pos))

    def _remove_suite_from_list(self, suite_dir: str):
        norm_rm = os.path.normcase(os.path.abspath(suite_dir))
        self.stop_all_video_previews()
        self._invalidate_page_cache(suite_dir)
        self._suites = [s for s in self._suites if os.path.normcase(os.path.abspath(s["suite_dir"])) != norm_rm]
        if self._active_suite_key != self._ALL_SUITES_KEY and os.path.normcase(os.path.abspath(self._active_suite_key)) == norm_rm:
            self._active_suite_key = self._suites[0]["suite_dir"] if self._suites else self._ALL_SUITES_KEY
        self._refresh_suites_sidebar()
        self._rebuild_grid()

    def set_status_filter(self, status_key: str):
        self._status_filter = str(status_key or "all")
        for k, btn in self._filter_buttons.items():
            btn.setChecked(k == self._status_filter)
        self._style_filter_buttons()
        self._rebuild_grid()

    def _on_cross_suite_toggled(self, checked: bool):
        self._cross_suite_filter = bool(checked)
        if checked:
            self._active_suite_key = self._ALL_SUITES_KEY
        elif self._suites and self._active_suite_key == self._ALL_SUITES_KEY:
            self._active_suite_key = self._suites[0]["suite_dir"]
        self._refresh_suites_sidebar()
        self._rebuild_grid()

    def show_all_rework_across_suites(self):
        """一键跨全部已载入任务汇总筛出所有「🔧 待返修」片段。"""
        self._cross_suite_filter = True
        self._active_suite_key = self._ALL_SUITES_KEY
        self.chk_cross_suite.blockSignals(True)
        self.chk_cross_suite.setChecked(True)
        self.chk_cross_suite.blockSignals(False)
        self._status_filter = STATUS_REWORK
        for k, btn in self._filter_buttons.items():
            btn.setChecked(k == STATUS_REWORK)
        self._style_filter_buttons()
        self._refresh_suites_sidebar()
        self._rebuild_grid()

    # ── Cached Suite Pages, Lazy Row Materialization & Viewport-Priority Cover Loading ─

    def _current_row_video_size(self) -> tuple[int, int]:
        sz = self.cmb_card_size.currentText() if hasattr(self, "cmb_card_size") else "中图"
        if sz == "小图":
            return (220, 390)
        if sz == "大图":
            return (360, 640)
        return (290, 516)  # 默认中图：比旧版缩略图大 2 倍，9:16 竖屏高清满高

    def _on_row_size_changed(self, txt: str):
        self._settings.setValue("row_video_size", str(txt or "中图"))
        self._invalidate_page_cache()
        self._rebuild_grid()

    def _invalidate_page_cache(self, suite_dir: str | None = None, *, keep_active: bool = False):
        """Evicts cached suite pages safely so modified/deleted/reloaded suites stay 100% fresh."""
        self._batch_render_timer.stop()
        norm_target = (
            os.path.normcase(os.path.abspath(suite_dir))
            if suite_dir and suite_dir != self._ALL_SUITES_KEY
            else ""
        )
        active_key = self._active_page.cache_key if (keep_active and self._active_page is not None) else None
        evict_keys = []
        for k, page in list(self._page_cache.items()):
            if active_key is not None and k == active_key:
                continue
            if norm_target:
                page_sk = str(k[0] or "")
                if page_sk != self._ALL_SUITES_KEY and page_sk != norm_target:
                    continue
            evict_keys.append(k)

        for k in evict_keys:
            page = self._page_cache.pop(k, None)
            if page is None:
                continue
            if page is self._active_page:
                self._active_page = None
            try:
                self.pages_stack.removeWidget(page)
            except Exception:
                pass
            page.deleteLater()

        if self._active_page is None:
            self.pages_stack.setCurrentWidget(self._empty_page)
            self.scroll_area = self._empty_page
            self.grid_container = self._empty_page.container
            self.grid_layout = self._empty_page.rows_layout
            self._cards = []
            self._cards_by_path = {}

    def _bind_active_page(self, page: _SuiteScrollPage):
        self._active_page = page
        self.pages_stack.setCurrentWidget(page)
        self.scroll_area = page
        self.grid_container = page.container
        self.grid_layout = page.rows_layout
        self._cards = page.cards
        self._cards_by_path = page.cards_by_path
        self._visible_items = page.items

        # Sync selected border without rebuilding
        norm_sel = os.path.normcase(os.path.abspath(self._selected_item_path)) if self._selected_item_path else ""
        for fp_norm, card in page.cards_by_path.items():
            want = bool(norm_sel and fp_norm == norm_sel)
            if card._selected != want:
                card.set_selected(want)

    def _create_row_widget_for_page(self, page: _SuiteScrollPage, item: dict[str, Any]) -> _ReviewMediaCard:
        row = _ReviewMediaCard(item, row_video_size=page.vid_size, show_suite_tag=page.is_cross, parent=page.container)
        row.clicked.connect(self._on_card_clicked)
        row.double_clicked.connect(self._on_card_double_clicked)
        row.pointer_activity.connect(self._on_row_pointer_activity)
        row.status_action.connect(self._on_card_status_action)
        row.defer_action.connect(self._on_card_defer_action)
        row.flip_action.connect(self._on_card_flip_action)
        row.delete_action.connect(self._on_card_delete_action)
        row.keep_variant_action.connect(self._on_card_keep_variant_action)

        fp = item["file_path"]
        norm_fp = os.path.normcase(os.path.abspath(fp))
        if self._selected_item_path and norm_fp == os.path.normcase(os.path.abspath(self._selected_item_path)):
            row.set_selected(True)
        page.cards.append(row)
        page.cards_by_path[norm_fp] = row
        page.rows_layout.addWidget(row)

        # Instant L1 memory cache hit (ZERO syscall on main thread!)
        ck = _media_cache_key_from_item(item)
        cached = _VR_MEM_CACHE.get(ck) if ck else None
        if cached is not None:
            _VR_MEM_CACHE.move_to_end(ck)
            row.set_thumbnail(cached[0], cached[1])
            page.thumb_loaded_paths.add(norm_fp)
        return row

    def _materialize_rows_on_page(self, page: _SuiteScrollPage, count: int) -> int:
        created = 0
        total = len(page.items)
        while page.next_idx < total and created < count:
            item = page.items[page.next_idx]
            page.next_idx += 1
            self._create_row_widget_for_page(page, item)
            created += 1
        return created

    def _materialize_next_row_chunk(self):
        page = self._active_page
        if page is None or page.next_idx >= len(page.items):
            self._batch_render_timer.stop()
            if page is not None:
                self._schedule_visible_thumbnails(page)
            return
        self._materialize_rows_on_page(page, 4)
        self._schedule_visible_thumbnails(page)
        if page.next_idx >= len(page.items):
            self._batch_render_timer.stop()

    def _schedule_visible_thumbnails(self, page: _SuiteScrollPage | None = None):
        """Viewport-priority thumbnail decoding: decodes visible & nearby rows FIRST so switching/scrolling never stalls."""
        target_page = page or self._active_page
        if target_page is None or not target_page.cards:
            return
        vp = target_page.viewport()
        vp_h = vp.height() if vp is not None else 700
        y_top = target_page.verticalScrollBar().value() if target_page.verticalScrollBar() is not None else 0
        y_min = y_top - 400
        y_max = y_top + max(600, vp_h) + 1200

        # Priority 1: Visible + near-viewport rows
        scheduled = 0
        for row in target_page.cards:
            fp = row.item["file_path"]
            norm_fp = os.path.normcase(os.path.abspath(fp))
            if norm_fp in target_page.thumb_loaded_paths or norm_fp in target_page.thumb_queued_paths:
                continue
            g = row.geometry()
            # When layout hasn't settled yet (g.height()==0), treat first 6 rows as visible
            in_window = (g.height() == 0 and scheduled < 6) or (g.bottom() >= y_min and g.top() <= y_max)
            if not in_window:
                continue
            ck = _media_cache_key_from_item(row.item)
            cached = _VR_MEM_CACHE.get(ck) if ck else None
            if cached is not None:
                _VR_MEM_CACHE.move_to_end(ck)
                row.set_thumbnail(cached[0], cached[1])
                target_page.thumb_loaded_paths.add(norm_fp)
                continue
            target_page.thumb_queued_paths.add(norm_fp)
            self._thumb_pool.start(
                _VideoMetaThumbTask(
                    target_page.page_gen,
                    fp,
                    row.item.get("media_type", "video"),
                    self._thumb_signals,
                    cache_key=ck,
                )
            )
            scheduled += 1
            if scheduled >= 8:
                break

    def _on_page_scrolled(self, page: _SuiteScrollPage):
        if page is not self._active_page:
            return
        # If user scrolled near the bottom while rows are still lazily trickling, immediately materialize ahead
        sb = page.verticalScrollBar()
        if sb is not None and page.next_idx < len(page.items):
            if sb.maximum() - sb.value() < 900:
                self._materialize_rows_on_page(page, 6)
        self._schedule_visible_thumbnails(page)
        QTimer.singleShot(15, self._evaluate_cursor_zone)

    def _rebuild_grid(self, *, force_rebuild: bool = False):
        self.stop_all_video_previews()
        self._batch_render_timer.stop()

        scope_items = self._get_scope_items()
        summary = summarize_review_items(scope_items)
        self._filter_buttons["all"].setText(f"全部 ({summary['total']})")
        self._filter_buttons[STATUS_REWORK].setText(f"🔧 待返修 ({summary[STATUS_REWORK]})")
        self._filter_buttons["flip"].setText(f"🔄 待翻转 ({summary['flip']})")
        self._filter_buttons[STATUS_APPROVED].setText(f"✅ 通过 ({summary[STATUS_APPROVED]})")
        self._filter_buttons[STATUS_UNREVIEWED].setText(f"⬜ 未审 ({summary[STATUS_UNREVIEWED]})")
        self._filter_buttons[STATUS_DEFERRED].setText(f"⏸️ 暂缓 ({summary[STATUS_DEFERRED]})")

        is_cross = self._cross_suite_filter or self._active_suite_key == self._ALL_SUITES_KEY
        norm_sk = (
            self._ALL_SUITES_KEY
            if is_cross
            else (os.path.normcase(os.path.abspath(self._active_suite_key)) if self._active_suite_key else self._ALL_SUITES_KEY)
        )
        q_norm = self.txt_search.text().strip().lower()
        sz_label = self.cmb_card_size.currentText() if hasattr(self, "cmb_card_size") else "中图"
        cache_key = (norm_sk, self._status_filter, q_norm, sz_label)

        scope_label = f"🌐 全部 {len(self._suites)} 套汇总" if is_cross else (
            next((s["suite_name"] for s in self._suites if os.path.normcase(os.path.abspath(s["suite_dir"])) == norm_sk), "")
            if self._active_suite_key else "未选择"
        )
        filter_label = (
            "全部" if self._status_filter == "all"
            else ("🔄 待翻转" if self._status_filter == "flip" else STATUS_LABELS.get(self._status_filter, self._status_filter))
        )

        # ⚡ FAST PATH (<1ms): Instant switch to already-materialized cached suite page!
        if not force_rebuild and not q_norm and cache_key in self._page_cache:
            page = self._page_cache[cache_key]
            self._page_cache.move_to_end(cache_key)
            self._bind_active_page(page)
            self.lbl_grid_banner.setText(
                f"{scope_label}  |  筛选：{filter_label}  ·  显示 {len(page.items)}/{summary['total']} 条"
                f"（✅ {summary[STATUS_APPROVED]}  ·  🔧 {summary[STATUS_REWORK]}  ·  🔄 {summary['flip']}  ·  ⬜ {summary[STATUS_UNREVIEWED]}）"
            )
            if page.next_idx < len(page.items):
                self._batch_render_timer.start()
            self._schedule_visible_thumbnails(page)
            return

        if force_rebuild and cache_key in self._page_cache:
            old_p = self._page_cache.pop(cache_key)
            try:
                self.pages_stack.removeWidget(old_p)
            except Exception:
                pass
            old_p.deleteLater()

        filtered = filter_review_items(
            scope_items,
            status_filter=self._status_filter,
            query=self.txt_search.text(),
        )
        self.lbl_grid_banner.setText(
            f"{scope_label}  |  筛选：{filter_label}  ·  显示 {len(filtered)}/{summary['total']} 条"
            f"（✅ {summary[STATUS_APPROVED]}  ·  🔧 {summary[STATUS_REWORK]}  ·  🔄 {summary['flip']}  ·  ⬜ {summary[STATUS_UNREVIEWED]}）"
        )

        if not filtered:
            self._active_page = None
            self._visible_items = []
            self._cards = []
            self._cards_by_path = {}
            while self._empty_page.rows_layout.count():
                ch = self._empty_page.rows_layout.takeAt(0)
                if ch.widget() is not None:
                    ch.widget().deleteLater()
            empty_msg = (
                "🎉 当前筛选条件下没有待返修片段！"
                if self._status_filter == STATUS_REWORK and self._suites
                else ("🎉 当前筛选条件下没有需要翻转的镜像片段！" if self._status_filter == "flip" and self._suites else ("当前筛选条件下无匹配视频片段。" if self._suites else "请点击顶部「📥 载入任务 / 📚 载入总目录 / 📂 导入外部文件夹」，或直接将文件夹拖入此区域。"))
            )
            lbl_empty = QLabel(empty_msg)
            lbl_empty.setStyleSheet("font-size: 14px; color: #7F4F24; padding: 48px;")
            self._empty_page.rows_layout.addWidget(lbl_empty)
            self.pages_stack.setCurrentWidget(self._empty_page)
            self.scroll_area = self._empty_page
            self.grid_container = self._empty_page.container
            self.grid_layout = self._empty_page.rows_layout
            return

        self._render_generation += 1
        gen = self._render_generation
        vid_size = self._current_row_video_size()
        page = _SuiteScrollPage(
            cache_key,
            filtered,
            vid_size=vid_size,
            is_cross=is_cross,
            page_gen=gen,
            parent=self.pages_stack,
        )
        if page.viewport() is not None:
            page.viewport().installEventFilter(self)
        if page.verticalScrollBar() is not None:
            page.verticalScrollBar().valueChanged.connect(lambda _v, p=page: self._on_page_scrolled(p))

        self.pages_stack.addWidget(page)
        if q_norm:
            old_ts = getattr(self, "_transient_search_page", None)
            if old_ts is not None and old_ts is not page:
                try:
                    self.pages_stack.removeWidget(old_ts)
                except Exception:
                    pass
                old_ts.deleteLater()
            self._transient_search_page = page
        else:
            self._page_cache[cache_key] = page
            self._page_cache.move_to_end(cache_key)
            while len(self._page_cache) > self._PAGE_CACHE_MAX:
                _old_k, old_page = self._page_cache.popitem(last=False)
                if old_page is page:
                    break
                try:
                    self.pages_stack.removeWidget(old_page)
                except Exception:
                    pass
                old_page.deleteLater()

        # Materialize ONLY first 6 visible rows synchronously (~6ms!) so switching NEVER stalls;
        # trickle remaining rows smoothly at 60fps via QTimer!
        self._materialize_rows_on_page(page, 6)
        self._bind_active_page(page)
        self._schedule_visible_thumbnails(page)
        if page.next_idx < len(page.items):
            self._batch_render_timer.start()

    def _on_thumb_ready(self, generation: int, file_path: str, cache_key, qimg, meta: dict):
        norm_fp = os.path.normcase(os.path.abspath(file_path)) if file_path else ""
        pix = QPixmap.fromImage(qimg) if (isinstance(qimg, QImage) and not qimg.isNull()) else None
        ck = cache_key or _media_cache_key(file_path)
        if ck and pix is not None:
            _VR_MEM_CACHE[ck] = (pix, dict(meta or {}))
            _VR_MEM_CACHE.move_to_end(ck)
            while len(_VR_MEM_CACHE) > _VR_MEM_CACHE_MAX:
                _VR_MEM_CACHE.popitem(last=False)

        # Deliver decoded cover to ANY cached page holding this clip (even if user switched mid-decode!)
        for page in list(self._page_cache.values()):
            row = page.cards_by_path.get(norm_fp)
            if row is not None:
                row.set_thumbnail(pix, meta)
                page.thumb_loaded_paths.add(norm_fp)
                page.thumb_queued_paths.discard(norm_fp)

    # ── Dual-Zone Instant Hover Playback (Blank=4x/5x/6x Muted | Video=2x Audio | Idle=1st Frame) ─

    def _get_bg_speed_value(self) -> float:
        txt = self.cmb_bg_speed.currentText() if hasattr(self, "cmb_bg_speed") else "4x"
        if not txt or txt == "停止":
            return 0.0
        try:
            return max(0.0, float(str(txt).replace("x", "").strip()))
        except Exception:
            return 4.0

    def _get_hover_speed_value(self) -> float:
        txt = self.cmb_hover_speed.currentText() if hasattr(self, "cmb_hover_speed") else "2x"
        try:
            return max(0.25, float(str(txt).replace("x", "").strip()))
        except Exception:
            return 2.0

    def _zone_playback_params(self, zone: str) -> tuple[float, bool]:
        """Returns (playback_rate, muted) for the active hover zone."""
        if zone == "video":
            return self._get_hover_speed_value(), (not self.chk_hover_sound.isChecked())
        return self._get_bg_speed_value(), True

    def _on_bg_speed_changed(self, txt: str):
        self._settings.setValue("bg_speed", str(txt or "4x"))
        if self._active_hover_card is not None and self._active_hover_zone == "row_blank":
            rate = self._get_bg_speed_value()
            if rate <= 0.0:
                self.stop_all_video_previews()
            else:
                self._apply_live_rate_and_mute("row_blank")

    def _on_hover_speed_changed(self, txt: str):
        self._settings.setValue("hover_speed", str(txt or "2x"))
        if self._active_hover_card is not None and self._active_hover_zone == "video":
            self._apply_live_rate_and_mute("video")

    def _on_hover_sound_toggled(self, enabled: bool):
        self._settings.setValue("hover_sound", bool(enabled))
        if self._active_hover_card is not None and self._active_hover_zone == "video":
            self._apply_live_rate_and_mute("video")

    def _apply_live_rate_and_mute(self, zone: str):
        """Applies speed + audio state immediately on the currently playing video without reloading."""
        if self._hover_player is None:
            return
        rate, muted = self._zone_playback_params(zone)
        if rate <= 0.0:
            self.stop_all_video_previews()
            return
        try:
            if self._hover_audio is not None:
                self._hover_audio.setMuted(bool(muted))
            self._hover_player.setPlaybackRate(float(rate))
        except Exception:
            pass
        if self._active_hover_card is not None:
            try:
                self._active_hover_card.set_hover_play_state(zone, rate, muted)
            except RuntimeError:
                pass

    def _on_hover_media_status_changed(self, status):
        """Re-applies target playbackRate & mute once media loads (Windows backend resets rate on load)."""
        if self._active_hover_card is None or not self._active_hover_zone:
            return
        if HAS_QTMULTIMEDIA and QMediaPlayer is not None:
            if status in (
                QMediaPlayer.MediaStatus.LoadedMedia,
                QMediaPlayer.MediaStatus.BufferedMedia,
                QMediaPlayer.MediaStatus.BufferingMedia,
            ):
                self._apply_live_rate_and_mute(self._active_hover_zone)

    def _on_row_pointer_activity(self, _row: _ReviewMediaCard):
        self._evaluate_cursor_zone()

    def _detect_cursor_row_and_zone(self) -> tuple[_ReviewMediaCard | None, str]:
        """Determines which row (if any) the cursor is over and whether it's on 'video' or 'row_blank'."""
        if not self.isVisible() or not self._cards:
            return None, ""
        if QApplication.activeModalWidget() is not None:
            return None, ""
        vp = self.scroll_area.viewport() if self.scroll_area is not None else None
        if vp is None:
            return None, ""
        gpos = QCursor.pos()
        w_under = QApplication.widgetAt(gpos)
        if w_under is None or not (w_under is self or self.isAncestorOf(w_under)):
            return None, ""
        if not vp.rect().contains(vp.mapFromGlobal(gpos)):
            return None, ""

        # O(depth <= 5) ancestor walk instead of scanning every card
        w = w_under
        while w is not None and w is not self:
            if isinstance(w, _ReviewMediaCard):
                try:
                    if not w.isVisible():
                        return None, ""
                    vid_local = w.preview_stack.mapFromGlobal(gpos)
                    in_video = w.preview_stack.rect().contains(vid_local)
                    return w, ("video" if in_video else "row_blank")
                except RuntimeError:
                    return None, ""
            w = w.parentWidget()
        return None, ""

    def _evaluate_cursor_zone(self):
        if not HAS_QTMULTIMEDIA or self._hover_player is None:
            return
        row, zone = self._detect_cursor_row_and_zone()
        if row is None or row.item.get("media_type") != "video" or row._flipping:
            self.stop_all_video_previews()
            return

        if zone == "row_blank" and self._get_bg_speed_value() <= 0.0:
            self.stop_all_video_previews()
            return

        # Same row already actively playing -> 0ms INSTANT seamless speed/audio switch (zero flicker!)
        if row is self._active_hover_card:
            if not self._hover_poll_timer.isActive():
                self._hover_poll_timer.start()
            if zone != self._active_hover_zone:
                self._active_hover_zone = zone
                self._apply_live_rate_and_mute(zone)
            return

        # Different row (or transitioning from idle) -> short debounce so wheel sweep never thrashes decoder
        if row is self._pending_hover_card:
            self._pending_hover_zone = zone
            if not self._hover_timer.isActive():
                self._hover_timer.start()
            return

        self._pending_hover_card = row
        self._pending_hover_zone = zone
        self._hover_timer.start()
        if not self._hover_poll_timer.isActive():
            self._hover_poll_timer.start()

    def _start_pending_hover_preview(self):
        if not HAS_QTMULTIMEDIA or self._hover_player is None or self._hover_video_widget is None:
            return
        # Re-read live cursor position so fast mouse movement across rows lands on the true current row & zone
        live_row, live_zone = self._detect_cursor_row_and_zone()
        card = live_row if live_row is not None else self._pending_hover_card
        zone = live_zone if live_row is not None else self._pending_hover_zone
        self._pending_hover_card = None
        self._pending_hover_zone = ""

        if card is None or card not in self._cards or card.item.get("media_type") != "video" or card._flipping:
            self.stop_all_video_previews()
            return
        if zone == "row_blank" and self._get_bg_speed_value() <= 0.0:
            self.stop_all_video_previews()
            return
        fp = str(card.item.get("file_path") or "")
        if not fp or not os.path.isfile(fp):
            self.stop_all_video_previews()
            return

        if card is self._active_hover_card:
            self._active_hover_zone = zone
            self._apply_live_rate_and_mute(zone)
            return

        try:
            self.stop_all_video_previews()
            card.video_host_layout.addWidget(self._hover_video_widget)
            self._hover_video_widget.show()
            card.preview_stack.setCurrentWidget(card.video_host)
            self._active_hover_card = card
            self._active_hover_zone = zone
            rate, muted = self._zone_playback_params(zone)
            if self._hover_audio is not None:
                self._hover_audio.setMuted(bool(muted))
            self._hover_player.setSource(QUrl.fromLocalFile(fp))
            self._player_has_source = True
            self._hover_player.setPlaybackRate(float(rate))
            self._hover_player.play()
            card.set_hover_play_state(zone, rate, muted)
            if not self._hover_poll_timer.isActive():
                self._hover_poll_timer.start()
        except Exception:
            self.stop_all_video_previews()

    def stop_all_video_previews(self):
        """立即停止播放并释放媒体文件句柄，所有行回到静止首帧画面（空闲时零 WMF 开销，瞬间返回）。"""
        self._hover_timer.stop()
        self._hover_poll_timer.stop()
        self._pending_hover_card = None
        self._pending_hover_zone = ""
        if self._hover_player is not None and self._player_has_source:
            self._player_has_source = False
            try:
                self._hover_player.stop()
                self._hover_player.setSource(QUrl())
            except Exception:
                pass
        if self._active_hover_card is not None:
            try:
                self._active_hover_card.set_hover_play_state("")
                self._active_hover_card.preview_stack.setCurrentWidget(self._active_hover_card.lbl_cover)
            except RuntimeError:
                pass
            self._active_hover_card = None
            if self._hover_video_widget is not None:
                try:
                    self._hover_holder_layout.addWidget(self._hover_video_widget)
                except RuntimeError:
                    pass
        self._active_hover_zone = ""

    # ── Selection, Inspector, Status & Safe Deletion ───────────────────────────────────

    def _find_item_by_path(self, file_path: str) -> dict[str, Any] | None:
        if not file_path:
            return None
        norm_p = os.path.normcase(os.path.abspath(file_path))
        for s in self._suites:
            for it in (s.get("items") or []):
                if os.path.normcase(os.path.abspath(it["file_path"])) == norm_p:
                    return it
        return None

    def _set_inspector_enabled(self, enabled: bool):
        for w in (
            self.btn_ins_pass,
            self.btn_ins_rework,
            self.btn_ins_defer,
            self.btn_ins_flip,
            self.btn_ins_unreview,
            self.txt_ins_note,
            self.btn_ins_save_note,
            self.btn_ins_zoom,
            self.btn_ins_folder,
            self.btn_ins_delete,
        ):
            w.setEnabled(bool(enabled))

    def _refresh_inspector_for_selected(self):
        item = self._find_item_by_path(self._selected_item_path)
        if item is None:
            self.lbl_ins_file.setText("未选中片段")
            self.lbl_ins_meta.setText("单击任意卡片即可查看/修改标签与返修原因；双击弹出高清大图复核。")
            self.txt_ins_note.setPlainText("")
            self._set_inspector_enabled(False)
            return

        self._set_inspector_enabled(True)
        st = normalize_review_status(item.get("status"))
        src_txt = "🤖 AI 审核" if item.get("source") == "ai" else ("👤 人工审核" if item.get("source") == "human" else "未标注")
        self.lbl_ins_file.setText(f"{STATUS_LABELS.get(st, st)}  {item.get('file_name', '')}")
        self.lbl_ins_meta.setText(
            f"所属套：{item.get('suite_name', '')}\n"
            f"大小：{_format_size_mb(item.get('size_bytes', 0))}  |  来源：{src_txt}\n"
            f"更新：{item.get('updated_at') or '—'}"
        )
        self.txt_ins_note.blockSignals(True)
        self.txt_ins_note.setPlainText(str(item.get("note") or ""))
        self.txt_ins_note.blockSignals(False)

    def _on_card_clicked(self, item: dict[str, Any]):
        self._selected_item_path = item["file_path"]
        norm_sel = os.path.normcase(os.path.abspath(self._selected_item_path))
        for fp_norm, card in self._cards_by_path.items():
            card.set_selected(fp_norm == norm_sel)
        self._refresh_inspector_for_selected()

    def _on_card_double_clicked(self, item: dict[str, Any]):
        self._on_card_clicked(item)
        self._open_selected_in_dialog()

    def _refresh_scope_header_counts(self, displayed_count: int | None = None):
        """Refreshes filter pill counters and center banner without rebuilding the active page."""
        scope_items = self._get_scope_items()
        summary = summarize_review_items(scope_items)
        self._filter_buttons["all"].setText(f"全部 ({summary['total']})")
        self._filter_buttons[STATUS_REWORK].setText(f"🔧 待返修 ({summary[STATUS_REWORK]})")
        self._filter_buttons["flip"].setText(f"🔄 待翻转 ({summary['flip']})")
        self._filter_buttons[STATUS_APPROVED].setText(f"✅ 通过 ({summary[STATUS_APPROVED]})")
        self._filter_buttons[STATUS_UNREVIEWED].setText(f"⬜ 未审 ({summary[STATUS_UNREVIEWED]})")
        self._filter_buttons[STATUS_DEFERRED].setText(f"⏸️ 暂缓 ({summary[STATUS_DEFERRED]})")

        is_cross = self._cross_suite_filter or self._active_suite_key == self._ALL_SUITES_KEY
        norm_sk = (
            self._ALL_SUITES_KEY
            if is_cross
            else (os.path.normcase(os.path.abspath(self._active_suite_key)) if self._active_suite_key else self._ALL_SUITES_KEY)
        )
        scope_label = f"🌐 全部 {len(self._suites)} 套汇总" if is_cross else (
            next((s["suite_name"] for s in self._suites if os.path.normcase(os.path.abspath(s["suite_dir"])) == norm_sk), "")
            if self._active_suite_key else "未选择"
        )
        filter_label = (
            "全部" if self._status_filter == "all"
            else ("🔄 待翻转" if self._status_filter == "flip" else STATUS_LABELS.get(self._status_filter, self._status_filter))
        )
        shown = len(self._active_page.items) if (displayed_count is None and self._active_page is not None) else int(displayed_count or 0)
        self.lbl_grid_banner.setText(
            f"{scope_label}  |  筛选：{filter_label}  ·  显示 {shown}/{summary['total']} 条"
            f"（✅ {summary[STATUS_APPROVED]}  ·  🔧 {summary[STATUS_REWORK]}  ·  🔄 {summary['flip']}  ·  ⬜ {summary[STATUS_UNREVIEWED]}）"
        )

    def _pin_scroll_to_card(
        self,
        page: _SuiteScrollPage | None,
        card: _ReviewMediaCard | None,
        fallback_idx: int = 0,
        align_top_margin: int = 14,
    ):
        if page is None or card is None or page is not self._active_page:
            return
        try:
            sb = page.verticalScrollBar()
            if sb is None:
                return
            cy = int(card.y())
            if cy <= 0 and fallback_idx > 0:
                row_step = page.vid_size[1] + 16 + 10
                cy = 4 + fallback_idx * row_step
            target = max(sb.minimum(), min(sb.maximum(), max(0, cy - align_top_margin)))
            sb.setValue(target)
        except RuntimeError:
            pass

    def _step_selected_row(self, delta: int):
        """Steps selection up/down by `delta` rows and scrolls smoothly to keep it in view."""
        page = self._active_page
        if page is None or not page.cards:
            return
        cur_idx = -1
        if self._selected_item_path:
            norm_sel = os.path.normcase(os.path.abspath(self._selected_item_path))
            for i, c in enumerate(page.cards):
                if os.path.normcase(os.path.abspath(c.item["file_path"])) == norm_sel:
                    cur_idx = i
                    break
        if cur_idx < 0:
            target_idx = 0 if delta >= 0 else len(page.cards) - 1
        else:
            target_idx = cur_idx + int(delta)
        if target_idx >= len(page.cards) and page.next_idx < len(page.items):
            self._materialize_rows_on_page(page, max(4, target_idx - len(page.cards) + 4))
            self._cards = page.cards
            self._cards_by_path = page.cards_by_path
        target_idx = max(0, min(target_idx, len(page.cards) - 1))
        target_card = page.cards[target_idx]
        self._on_card_clicked(target_card.item)
        page.rows_layout.activate()
        self._pin_scroll_to_card(page, target_card, target_idx)
        self._schedule_visible_thumbnails(page)

    def _remove_row_in_place(self, item: dict[str, Any], *, anchor_mode: str = "prev") -> bool:
        """Removes ONE row widget directly from the active _SuiteScrollPage with repaint locked —
        ZERO page rebuild, ZERO collapse stutter, and ZERO jump back to row #1!
        - anchor_mode='prev' (Delete / Defer): anchors cleanly on the previous clip (#16 -> #15; #1 -> new #1).
        - anchor_mode='next' (Filter-hide after Pass/Flip): anchors on the next clip sliding into this slot.
        """
        page = self._active_page
        fp = str(item.get("file_path") or "")
        if page is None or not fp:
            return False
        norm_fp = os.path.normcase(os.path.abspath(fp))
        removed_card = page.cards_by_path.get(norm_fp)
        if removed_card is None or removed_card not in page.cards:
            return False

        pos = page.cards.index(removed_card)
        vp = page.viewport()
        page.container.setUpdatesEnabled(False)
        if vp is not None:
            vp.setUpdatesEnabled(False)
        try:
            page.rows_layout.removeWidget(removed_card)
            page.cards.pop(pos)
            page.cards_by_path.pop(norm_fp, None)
            page.thumb_queued_paths.discard(norm_fp)
            page.thumb_loaded_paths.discard(norm_fp)
            removed_card.hide()
            removed_card.setParent(None)
            removed_card.deleteLater()

            item_pos = -1
            for i, it in enumerate(page.items):
                if os.path.normcase(os.path.abspath(it["file_path"])) == norm_fp:
                    item_pos = i
                    break
            if item_pos >= 0:
                page.items.pop(item_pos)
                if item_pos < page.next_idx:
                    page.next_idx = max(0, page.next_idx - 1)

            # Evict ONLY other cached pages; keep the active page and its scroll position intact!
            self._invalidate_page_cache(item.get("suite_dir"), keep_active=True)

            if not page.cards and page.next_idx < len(page.items):
                self._materialize_rows_on_page(page, 6)

            self._cards = page.cards
            self._cards_by_path = page.cards_by_path
            self._visible_items = page.items

            if not page.cards:
                self._selected_item_path = ""
                return False

            if anchor_mode == "next":
                anchor_idx = min(pos, len(page.cards) - 1)
            else:
                anchor_idx = max(0, pos - 1)
            anchor_idx = max(0, min(anchor_idx, len(page.cards) - 1))
            anchor_card = page.cards[anchor_idx]

            self._selected_item_path = anchor_card.item["file_path"]
            norm_sel = os.path.normcase(os.path.abspath(self._selected_item_path))
            for fp_k, c in page.cards_by_path.items():
                want = (fp_k == norm_sel)
                if c._selected != want:
                    c.set_selected(want)

            page.rows_layout.activate()
            page.container.adjustSize()
            self._pin_scroll_to_card(page, anchor_card, anchor_idx)
        finally:
            page.container.setUpdatesEnabled(True)
            if vp is not None:
                vp.setUpdatesEnabled(True)

        self._refresh_suites_sidebar()
        self._refresh_scope_header_counts(displayed_count=len(page.items))
        self._refresh_inspector_for_selected()
        if page.next_idx < len(page.items):
            self._batch_render_timer.start()
        self._schedule_visible_thumbnails(page)
        QTimer.singleShot(0, lambda p=page, c=anchor_card, idx=anchor_idx: self._pin_scroll_to_card(p, c, idx))
        return True

    def _open_selected_in_dialog(self):
        if not self._visible_items:
            return
        self.stop_all_video_previews()
        norm_sel = os.path.normcase(os.path.abspath(self._selected_item_path)) if self._selected_item_path else ""
        start_idx = 0
        for idx, it in enumerate(self._visible_items):
            if os.path.normcase(os.path.abspath(it["file_path"])) == norm_sel:
                start_idx = idx
                break
        dlg = _FullVideoReviewDialog(self._visible_items, start_index=start_idx, parent=self)
        dlg.item_updated.connect(self._on_dialog_item_updated)
        dlg.item_deleted.connect(self._on_dialog_item_deleted)
        dlg.item_deferred.connect(self._on_dialog_item_deleted)
        dlg.item_flipped.connect(self._on_dialog_item_updated)
        dlg.item_keep_variant.connect(self._on_dialog_keep_variant)
        dlg.exec()
        cur_after = dlg._current()
        if cur_after and cur_after.get("file_path"):
            self._selected_item_path = str(cur_after["file_path"])
        self._refresh_suites_sidebar()
        self._rebuild_grid()
        self._refresh_inspector_for_selected()

    def _on_dialog_item_updated(self, updated_item: dict[str, Any]):
        target = self._find_item_by_path(updated_item.get("file_path", ""))
        if target is not None:
            target.update(updated_item)
            self._invalidate_page_cache(target.get("suite_dir"))
            self.project_review_updated.emit(str(target.get("suite_dir") or ""))

    def _on_dialog_item_deleted(self, deleted_item: dict[str, Any]):
        fp = str(deleted_item.get("file_path") or "")
        norm_fp = os.path.normcase(os.path.abspath(fp)) if fp else ""
        for s in self._suites:
            s["items"] = [it for it in (s.get("items") or []) if os.path.normcase(os.path.abspath(it["file_path"])) != norm_fp]
        self._invalidate_page_cache(deleted_item.get("suite_dir"))
        self.project_review_updated.emit(str(deleted_item.get("suite_dir") or ""))

    def _save_item_status_and_note(self, item: dict[str, Any], status: str, note: str | None = None) -> bool:
        """Persists status/note and updates UI in-place. Returns True if row was removed due to active filter."""
        final_note = str(item.get("note") or "") if note is None else str(note).strip()
        res = save_suite_review_updates(
            item["suite_dir"],
            [{"item_key": item["item_key"], "status": status, "note": final_note, "source": "human"}],
            default_source="human",
        )
        saved = (res.get("saved_items") or [{}])[0]
        item["status"] = saved.get("status", status)
        item["note"] = saved.get("note", final_note)
        item["flip_suggested"] = bool(saved.get("flip_suggested", item.get("flip_suggested", False)))
        item["source"] = saved.get("source", "human")
        item["updated_at"] = saved.get("updated_at", "")

        hidden_by_filter = (
            (self._status_filter == "flip" and not bool(item.get("flip_suggested", False)))
            or (self._status_filter not in ("all", "flip") and item["status"] != self._status_filter)
        )
        if hidden_by_filter:
            self.stop_all_video_previews()
            if not self._remove_row_in_place(item, anchor_mode="next"):
                self._invalidate_page_cache(item.get("suite_dir"))
                self._refresh_suites_sidebar()
                self._rebuild_grid(force_rebuild=True)
                self._refresh_inspector_for_selected()
        else:
            self._refresh_suites_sidebar()
            self._invalidate_page_cache(item.get("suite_dir"), keep_active=True)
            norm_fp = os.path.normcase(os.path.abspath(item["file_path"]))
            card = self._cards_by_path.get(norm_fp)
            if card is not None:
                card.refresh_visual_state()
            self._refresh_scope_header_counts()
            self._refresh_inspector_for_selected()
        self.project_review_updated.emit(str(item.get("suite_dir") or ""))
        return hidden_by_filter

    def _on_card_status_action(self, item: dict[str, Any], status: str):
        self._on_card_clicked(item)
        removed_by_filter = self._save_item_status_and_note(item, status)
        if status == STATUS_REWORK:
            self.txt_ins_note.setFocus()
        elif status == STATUS_APPROVED and not removed_by_filter and self.chk_auto_advance.isChecked():
            self._step_selected_row(1)

    def _apply_status_to_selected(self, status: str, focus_note: bool = False, *, auto_advance: bool = False):
        item = self._find_item_by_path(self._selected_item_path)
        if item is None:
            return
        removed_by_filter = self._save_item_status_and_note(item, status, note=self.txt_ins_note.toPlainText().strip())
        if focus_note:
            self.txt_ins_note.setFocus()
        elif auto_advance and status == STATUS_APPROVED and not removed_by_filter and self.chk_auto_advance.isChecked():
            self._step_selected_row(1)

    def _save_inspector_note(self):
        item = self._find_item_by_path(self._selected_item_path)
        if item is None:
            return
        note = self.txt_ins_note.toPlainText().strip()
        cur_st = normalize_review_status(item.get("status"))
        if note and cur_st == STATUS_UNREVIEWED:
            cur_st = STATUS_REWORK
        self._save_item_status_and_note(item, cur_st, note=note)

    def _open_selected_folder(self):
        item = self._find_item_by_path(self._selected_item_path)
        if item:
            _open_path_in_explorer(item.get("file_path", ""))

    def _on_card_defer_action(self, item: dict[str, Any]):
        self._defer_item_safe(item)

    def _defer_selected_item(self):
        item = self._find_item_by_path(self._selected_item_path)
        if item:
            self._defer_item_safe(item)

    def _defer_item_safe(self, item: dict[str, Any]) -> bool:
        """经典人工快审「⏸ 暂缓」：先释放播放器句柄，再无损移入同级「暂缓」文件夹，原地移除该行并停在上一条（不跳回第1条）。"""
        self.stop_all_video_previews()
        QApplication.processEvents()
        ok, dest_path, err = move_file_to_defer_folder(item["file_path"])
        if not ok:
            QMessageBox.warning(self, "移入暂缓失败", err)
            return False

        norm_fp = os.path.normcase(os.path.abspath(item["file_path"]))
        _invalidate_mem_cache_for_path(item["file_path"])
        for s in self._suites:
            s["items"] = [it for it in (s.get("items") or []) if os.path.normcase(os.path.abspath(it["file_path"])) != norm_fp]
        if not self._remove_row_in_place(item, anchor_mode="prev"):
            if self._selected_item_path and os.path.normcase(os.path.abspath(self._selected_item_path)) == norm_fp:
                self._selected_item_path = ""
            self._invalidate_page_cache(item.get("suite_dir"))
            self._refresh_suites_sidebar()
            self._rebuild_grid(force_rebuild=True)
            self._refresh_inspector_for_selected()
        self.status_badge.setText(f"⏸️ 已移入「暂缓」：{item.get('file_name', '')}")
        self.status_badge.setToolTip(f"目标路径：{dest_path}")
        self.project_review_updated.emit(str(item.get("suite_dir") or ""))
        return True

    def _on_card_flip_action(self, item: dict[str, Any]):
        self._on_card_clicked(item)
        self._flip_item_async(item)

    def _flip_selected_item(self):
        item = self._find_item_by_path(self._selected_item_path)
        if item:
            self._flip_item_async(item)

    def _flip_item_async(self, item: dict[str, Any]):
        if item.get("media_type") != "video":
            QMessageBox.information(self, "提示", "仅视频片段支持水平左右翻转。")
            return
        fp = str(item.get("file_path") or "")
        if not fp or not os.path.isfile(fp):
            return
        self.stop_all_video_previews()
        norm_fp = os.path.normcase(os.path.abspath(fp))
        card = self._cards_by_path.get(norm_fp)
        if card is not None:
            card.set_flipping(True)
        self.btn_ins_flip.setEnabled(False)
        self.status_badge.setText(f"🔄 正在左右翻转：{item.get('file_name', '')}...")
        self._flip_pool.start(_FlipVideoTask(fp, self._flip_signals))

    def _on_flip_finished(self, file_path: str, ok: bool, err_msg: str, is_batch: bool):
        norm_fp = os.path.normcase(os.path.abspath(file_path)) if file_path else ""
        card = self._cards_by_path.get(norm_fp)
        item = self._find_item_by_path(file_path)

        if not ok:
            if card is not None:
                card.set_flipping(False)
                card.reset_to_cover()
            if not is_batch:
                self.btn_ins_flip.setEnabled(True)
                self.status_badge.setText("❌ 左右翻转失败")
                QMessageBox.warning(self, "左右翻转失败", err_msg or "未知错误")
            return

        _invalidate_mem_cache_for_path(file_path)
        if item is not None:
            cur_note = str(item.get("note") or "").strip()
            was_flip_only = bool(item.get("flip_suggested")) and _is_flip_only_note(cur_note)
            new_note = cur_note if "[已左右翻转]" in cur_note else (f"{cur_note} [已左右翻转]" if cur_note else "[已左右翻转]")
            new_status = STATUS_APPROVED if was_flip_only else normalize_review_status(item.get("status"))
            try:
                res = save_suite_review_updates(
                    item["suite_dir"],
                    [{
                        "item_key": item["item_key"],
                        "status": new_status,
                        "note": new_note,
                        "flip_suggested": False,
                        "source": "human",
                    }],
                    default_source="human",
                )
                saved = (res.get("saved_items") or [{}])[0]
                item["status"] = saved.get("status", new_status)
                item["note"] = saved.get("note", new_note)
                item["flip_suggested"] = False
                item["source"] = saved.get("source", "human")
                item["updated_at"] = saved.get("updated_at", "")
            except Exception:
                item["flip_suggested"] = False

            try:
                st = Path(file_path).stat()
                item["size_bytes"] = int(st.st_size)
                item["mtime"] = float(st.st_mtime)
            except OSError:
                pass

            if not is_batch:
                hidden_by_filter = (
                    self._status_filter == "flip"
                    or (self._status_filter not in ("all", "flip") and item["status"] != self._status_filter)
                )
                if hidden_by_filter:
                    if not self._remove_row_in_place(item, anchor_mode="next"):
                        self._invalidate_page_cache(item.get("suite_dir"))
                        self._refresh_suites_sidebar()
                        self._rebuild_grid(force_rebuild=True)
                        self._refresh_inspector_for_selected()
                else:
                    self._refresh_suites_sidebar()
                    self._invalidate_page_cache(item.get("suite_dir"), keep_active=True)
                    if card is not None:
                        card.set_flipping(False)
                        card.refresh_visual_state()
                        ck_new = _media_cache_key_from_item(item)
                        self._thumb_pool.start(_VideoMetaThumbTask(self._render_generation, file_path, "video", self._thumb_signals, cache_key=ck_new))
                    self._refresh_scope_header_counts()
                    self._refresh_inspector_for_selected()
                self.status_badge.setText(f"✅ 已完成左右翻转：{item.get('file_name', '')}（原片已备至 _flip_backup/）")
                self.project_review_updated.emit(str(item.get("suite_dir") or ""))

    def _batch_flip_all_suggested(self):
        if self._batch_flip_running:
            return
        targets = [it for it in self._all_loaded_items() if bool(it.get("flip_suggested", False)) and it.get("media_type") == "video"]
        if not targets:
            QMessageBox.information(self, "提示", "当前已载入项目中没有 AI 标记「建议翻转」的视频片段。")
            return
        reply = QMessageBox.question(
            self,
            "确认一键翻转全部镜像视频",
            f"即将对 {len(targets)} 条标记为「🔄 建议翻转」的视频执行水平左右翻转：\n"
            f"• 原始未翻转视频将自动无损备份至各自的 `_flip_backup/` 目录；\n"
            f"• 仅因镜像方向问题待返修的片段，翻转后将自动标记为「✅ 通过」。\n\n是否立即开始？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.stop_all_video_previews()
        self._batch_flip_running = True
        self.btn_batch_flip_all.setEnabled(False)
        self.btn_batch_flip_all.setText(f"⏳ 翻转中 (0/{len(targets)})")
        for it in targets:
            card = self._cards_by_path.get(os.path.normcase(os.path.abspath(it["file_path"])))
            if card is not None:
                card.set_flipping(True)
        self._flip_pool.start(_BatchFlipVideosTask(targets, self._flip_signals))

    def _on_batch_flip_progress(self, idx: int, total: int, file_name: str):
        self.btn_batch_flip_all.setText(f"⏳ 翻转中 ({idx}/{total})")
        self.status_badge.setText(f"🔄 一键翻转进度 {idx}/{total}：{file_name}")

    def _on_batch_flip_done(self, ok_cnt: int, fail_cnt: int, errors: list):
        self._batch_flip_running = False
        self._invalidate_page_cache()
        self._refresh_suites_sidebar()
        self._rebuild_grid()
        self._refresh_inspector_for_selected()
        if fail_cnt == 0:
            self.status_badge.setText(f"✅ 一键翻转完成：成功 {ok_cnt} 条（原片已备份 _flip_backup/）")
            QMessageBox.information(self, "批量翻转完成", f"✅ 已成功左右翻转 {ok_cnt} 条镜像视频，画面已即时更新！\n原始视频均已安全备份到各自目录的 `_flip_backup/` 文件夹。")
        else:
            self.status_badge.setText(f"⚠️ 翻转完成：成功 {ok_cnt} · 失败 {fail_cnt}")
            detail = "\n".join(str(e) for e in errors[:8])
            QMessageBox.warning(self, "部分翻转失败", f"成功 {ok_cnt} 条，失败 {fail_cnt} 条：\n\n{detail}")

    def _on_dialog_keep_variant(self, res: dict[str, Any]):
        suite_dir = str(res.get("suite_dir") or "")
        for p in [res.get("kept_path")] + list(res.get("removed_paths") or []):
            if p:
                _invalidate_mem_cache_for_path(p)
        if suite_dir:
            self._reload_single_suite_items(suite_dir)
            self._invalidate_page_cache(suite_dir)
            self.project_review_updated.emit(suite_dir)
        kept_name = str(res.get("kept_name") or "")
        rem_cnt = int(res.get("removed_count") or 0)
        self.status_badge.setText(f"⭐ 已保留并重命名为 {kept_name}" + (f"（已移除 {rem_cnt} 个重复版到回收站）" if rem_cnt else ""))

    def _reload_single_suite_items(self, suite_dir: str):
        norm_sd = os.path.normcase(os.path.abspath(suite_dir))
        for s in self._suites:
            if os.path.normcase(os.path.abspath(s.get("suite_dir", ""))) == norm_sd:
                s["items"] = collect_suite_review_items(
                    s["suite_dir"],
                    suite_name=s.get("suite_name", ""),
                    include_images=False,
                )
                break

    def _on_card_keep_variant_action(self, item: dict[str, Any]) -> bool:
        rep_base = str(item.get("repeat_base") or "")
        rep_tag = str(item.get("repeat_tag") or "")
        sib_cnt = len(item.get("repeat_siblings") or [])
        ext = Path(str(item.get("file_name") or "")).suffix
        tip = f"确定保留候选「{item.get('file_name')}」？\n\n"
        if sib_cnt > 0:
            tip += f"• 将同片段其他 {sib_cnt} 个重复版本移入系统回收站；\n"
        tip += f"• 去掉「{rep_tag}」后缀并重命名为「{rep_base}{ext}」，并标记为「✅ 通过」。"
        reply = QMessageBox.question(
            self,
            "保留此版重复视频",
            tip,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return False

        self.stop_all_video_previews()
        QApplication.processEvents()
        res = keep_repeat_variant_and_clean_siblings(item["suite_dir"], item["file_path"])
        if not res.get("ok"):
            QMessageBox.warning(self, "保留失败", str(res.get("error") or "未知错误"))
            return False

        _invalidate_mem_cache_for_path(item["file_path"])
        for p in [res.get("kept_path")] + list(res.get("removed_paths") or []):
            if p:
                _invalidate_mem_cache_for_path(p)

        suite_dir = str(item.get("suite_dir") or "")
        self._reload_single_suite_items(suite_dir)
        self._selected_item_path = str(res.get("kept_path") or "")
        self._invalidate_page_cache(suite_dir)
        self._refresh_suites_sidebar()
        self._rebuild_grid(force_rebuild=True)
        self._refresh_inspector_for_selected()
        self.project_review_updated.emit(suite_dir)
        kept_name = str(res.get("kept_name") or "")
        rem_cnt = int(res.get("removed_count") or 0)
        self.status_badge.setText(
            f"⭐ 已保留并重命名为 {kept_name}" + (f"（已移除 {rem_cnt} 个重复版到回收站）" if rem_cnt else "")
        )
        return True

    def _on_card_delete_action(self, item: dict[str, Any]):
        self._delete_item_safe(item, confirm=not self.chk_quick_delete.isChecked())

    def _delete_selected_item(self):
        item = self._find_item_by_path(self._selected_item_path)
        if item:
            self._delete_item_safe(item)

    def _delete_item_safe(self, item: dict[str, Any], *, confirm: bool = True) -> bool:
        if confirm:
            reply = QMessageBox.question(
                self,
                "确认移入回收站",
                f"确定将以下片段移入系统回收站？\n\n{item.get('suite_name')} / {item.get('file_name')}\n（移入回收站后可随时恢复）",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return False

        self.stop_all_video_previews()
        QApplication.processEvents()
        ok, err = move_file_to_recycle_bin(item["file_path"])
        if not ok:
            if confirm:
                QMessageBox.warning(self, "删除失败", err)
            return False

        norm_fp = os.path.normcase(os.path.abspath(item["file_path"]))
        _invalidate_mem_cache_for_path(item["file_path"])
        for s in self._suites:
            s["items"] = [it for it in (s.get("items") or []) if os.path.normcase(os.path.abspath(it["file_path"])) != norm_fp]
        if not self._remove_row_in_place(item, anchor_mode="prev"):
            if self._selected_item_path and os.path.normcase(os.path.abspath(self._selected_item_path)) == norm_fp:
                self._selected_item_path = ""
            self._invalidate_page_cache(item.get("suite_dir"))
            self._refresh_suites_sidebar()
            self._rebuild_grid(force_rebuild=True)
            self._refresh_inspector_for_selected()
        self.project_review_updated.emit(str(item.get("suite_dir") or ""))
        return True

    # ── AI Video Audit Integration (Antigravity CLI + Skills + MCP) ────────────────────

    def _on_ai_switch_toggled(self, enabled: bool):
        self._settings.setValue("ai_review_enabled", bool(enabled))
        self.ai_controls_wrap.setVisible(bool(enabled))

    def _open_ai_skills_config(self):
        mw = self.window()
        if mw is not None and hasattr(mw, "open_agy_config_dialog"):
            mw.open_agy_config_dialog(initial_tab=2)
        else:
            QMessageBox.information(self, "提示", "请点击顶栏「🤖 AI配置」进入「🎯 技能配置」绑定「快速审核 · AI 视频质检」技能。")

    def enqueue_ai_video_audit(
        self,
        *,
        all_suites: bool = False,
        override_suite_dirs: list[str] | None = None,
        silent_prompts: bool = False,
    ) -> dict[str, Any]:
        """将当前套或全部已载入套提交至全局 Antigravity AI 队列执行视频审核。"""
        from services.agy_stage_prompts import STAGE_QUICK_REVIEW_AI_AUDIT

        if not self.chk_ai_review_enabled.isChecked() and override_suite_dirs is None:
            if not silent_prompts:
                QMessageBox.information(self, "提示", "请先打开顶栏的「🤖 AI 审核」开关。")
            return {"queued": 0, "suite_count": 0, "errors": ["ai_review_disabled"]}

        mw = self.window()
        runner = getattr(mw, "agy_runner", None) if mw is not None else None
        if runner is None:
            if not silent_prompts:
                QMessageBox.warning(self, "未就绪", "全局 Antigravity AI 调度器尚未初始化，请先检查「🤖 AI配置」。")
            return {"queued": 0, "suite_count": 0, "errors": ["agy_runner unavailable"]}

        target_dirs: list[str] = []
        if override_suite_dirs:
            target_dirs = [d for d in override_suite_dirs if is_safe_local_dir(d)]
        elif all_suites or self._cross_suite_filter or self._active_suite_key == self._ALL_SUITES_KEY:
            target_dirs = [s["suite_dir"] for s in self._suites if is_safe_local_dir(s["suite_dir"])]
        elif self._active_suite_key and is_safe_local_dir(self._active_suite_key):
            target_dirs = [self._active_suite_key]

        if not target_dirs:
            if not silent_prompts:
                QMessageBox.information(self, "提示", "请先载入至少一个 FlowCue 任务或外部视频文件夹。")
            return {"queued": 0, "suite_count": 0, "errors": ["no_suites"]}

        only_unreviewed = bool(self.chk_ai_only_unreviewed.isChecked())
        # Count total scanned clips separately from unreviewed clips AND keep per-suite pending counts
        candidate_suites: list[tuple[str, int]] = []
        total_scanned_clips = 0
        total_clips = 0
        for sd in target_dirs:
            items = collect_suite_review_items(sd, include_images=False)
            total_scanned_clips += len(items)
            pending = [it for it in items if it.get("status") == STATUS_UNREVIEWED] if only_unreviewed else items
            if pending:
                candidate_suites.append((sd, len(pending)))
                total_clips += len(pending)

        if total_scanned_clips == 0:
            if not silent_prompts:
                QMessageBox.warning(
                    self,
                    "未扫描到视频片段",
                    f"在已选中的 {len(target_dirs)} 套目录中均未找到视频文件（已扫描 `downloads/videos/`、`videos/` 与目录顶层）。\n\n"
                    f"请确认视频片段已经下载或归位到项目目录中，再点击顶部「🔄」刷新后重试。",
                )
            return {"queued": 0, "suite_count": 0, "empty_videos": True, "errors": ["no_videos_found"]}

        if not candidate_suites:
            if not silent_prompts:
                QMessageBox.information(
                    self,
                    "无需重复审核",
                    f"当前范围内共 {total_scanned_clips} 条视频均已有审核标签（勾选了「仅审未审」）。\n"
                    f"如需让 AI 重新复核全部片段，请取消勾选「仅审未审」。",
                )
            return {"queued": 0, "suite_count": 0, "skipped_already_reviewed": len(target_dirs), "errors": []}

        # Submit ONE independent AI Queue job per suite (never bundle 12 projects / hundreds of videos into 1 giant AI turn!)
        submitted_jobs: list[dict[str, Any]] = []
        queued_new = 0
        already_queued_cnt = 0
        errors: list[str] = []

        for sd, clip_cnt in candidate_suites:
            dedup_hash = hashlib.sha1(f"quick_review:{os.path.normcase(os.path.abspath(sd))}:{only_unreviewed}".encode("utf-8")).hexdigest()[:12]
            sname = Path(sd).name
            job_name = f"AI审核: {sname} ({clip_cnt}条)"
            try:
                snap = runner.submit_stage(
                    STAGE_QUICK_REVIEW_AI_AUDIT,
                    job_name,
                    project_dir=sd,
                    context={
                        "suite_dirs": [sd],
                        "only_unreviewed": only_unreviewed,
                        "batch_dedup_key": f"quick_review_{dedup_hash}",
                    },
                )
                submitted_jobs.append(snap)
                if bool(snap.get("already_queued")):
                    already_queued_cnt += 1
                else:
                    queued_new += 1
            except Exception as exc:
                errors.append(f"{sname}: {exc}")

        if mw is not None and hasattr(mw, "_refresh_global_ai_queue_bar"):
            try:
                mw._refresh_global_ai_queue_bar()
            except Exception:
                pass

        if not silent_prompts:
            if errors and queued_new == 0 and already_queued_cnt == 0:
                QMessageBox.warning(self, "入队失败", "提交 AI 视频审核任务失败：\n" + "\n".join(errors[:6]))
            elif queued_new == 0 and already_queued_cnt > 0:
                QMessageBox.information(
                    self,
                    "已在队列中",
                    f"选中的 {already_queued_cnt} 个任务（共 {total_clips} 条视频）均已在 AI 队列中运行或排队。",
                )
            else:
                extra_dup = f"\n• 另有 {already_queued_cnt} 个任务已在队列中，已自动去重跳过" if already_queued_cnt > 0 else ""
                extra_err = f"\n• {len(errors)} 个任务入队失败" if errors else ""
                QMessageBox.information(
                    self,
                    "已加入 AI 审核队列",
                    f"✅ 已按项目拆分为 **{queued_new} 个独立 AI 视频质检任务** 加入队列（共 {total_clips} 条视频）：\n"
                    f"• 每套任务独立排队逐个审核，避免单次视频过多导致 AI 超载；\n"
                    f"• 每审完一套会立即自动写回「✅ 通过 / 🔧 待返修 / 🔄 建议翻转」标签并实时刷新界面！"
                    f"{extra_dup}{extra_err}",
                )

        return {
            "queued": queued_new,
            "already_queued": (queued_new == 0 and already_queued_cnt > 0),
            "already_queued_count": already_queued_cnt,
            "suite_count": len(candidate_suites),
            "clip_count": total_clips,
            "jobs": submitted_jobs,
            "job": submitted_jobs[0] if submitted_jobs else None,
            "errors": errors,
        }

    def enqueue_ai_video_rework(
        self,
        *,
        all_suites: bool = False,
        override_suite_dirs: list[str] | None = None,
        silent_prompts: bool = False,
    ) -> dict[str, Any]:
        """将当前套或全部套中确认保留「🔧 待返修」标签的视频拆分为每套独立 AI 返修任务加入队列：
        - 自动跳过 0 待返修套及人工已改为「✅ 通过」的片段；
        - 自动排除仅需左右翻转的镜像片段并提示使用「🔄 一键翻转镜像」（省积分）；
        - AI 先通过 MCP 将旧不合格视频移入 `<套目录>/返修/` 腾出槽位（不损其他片段审核结果），
          再在保留原预设/运镜/外语文案的基础上追加针对性英文防穿帮约束词（rework_constraints）。
        """
        from services.agy_stage_prompts import STAGE_QUICK_REVIEW_AI_REWORK

        if not self.chk_ai_review_enabled.isChecked() and override_suite_dirs is None:
            if not silent_prompts:
                QMessageBox.information(self, "提示", "请先打开顶栏的「🤖 AI 审核」开关。")
            return {"queued": 0, "suite_count": 0, "clip_count": 0, "errors": ["ai_review_disabled"]}

        mw = self.window()
        runner = getattr(mw, "agy_runner", None) if mw is not None else None
        if runner is None:
            if not silent_prompts:
                QMessageBox.warning(self, "未就绪", "全局 Antigravity AI 调度器尚未初始化，请先检查「🤖 AI配置」。")
            return {"queued": 0, "suite_count": 0, "clip_count": 0, "errors": ["agy_runner unavailable"]}

        target_dirs: list[str] = []
        if override_suite_dirs:
            target_dirs = [d for d in override_suite_dirs if is_safe_local_dir(d)]
        elif all_suites or self._cross_suite_filter or self._active_suite_key == self._ALL_SUITES_KEY:
            target_dirs = [s["suite_dir"] for s in self._suites if is_safe_local_dir(s["suite_dir"])]
        elif self._active_suite_key and is_safe_local_dir(self._active_suite_key):
            target_dirs = [self._active_suite_key]

        if not target_dirs:
            if not silent_prompts:
                QMessageBox.information(self, "提示", "请先载入至少一个 FlowCue 任务或视频文件夹。")
            return {"queued": 0, "suite_count": 0, "clip_count": 0, "errors": ["no_suites"]}

        candidate_suites: list[tuple[str, list[dict[str, Any]]]] = []
        total_clips = 0
        total_flip_only = 0
        skipped_zero_suites = 0

        for sd in target_dirs:
            items = collect_suite_review_items(sd, include_images=False)
            rework_items = [it for it in items if normalize_review_status(it.get("status")) == STATUS_REWORK]
            flip_only = [it for it in rework_items if is_flip_only_item(it)]
            true_rework = [it for it in rework_items if not is_flip_only_item(it)]
            total_flip_only += len(flip_only)
            if true_rework:
                candidate_suites.append((sd, true_rework))
                total_clips += len(true_rework)
            else:
                skipped_zero_suites += 1

        if not candidate_suites:
            if total_flip_only > 0:
                if not silent_prompts:
                    QMessageBox.information(
                        self,
                        "仅需一键翻转镜像（省积分）",
                        f"当前范围内的 {total_flip_only} 条待处理片段全部只是「🔄 左右镜像反转」问题，无需消耗积分重新生成！\n\n"
                        f"请直接点击顶栏「🔄 一键翻转镜像」按钮，秒级无损修复并自动标为「✅ 通过」。",
                    )
                return {
                    "queued": 0,
                    "suite_count": 0,
                    "clip_count": 0,
                    "skipped_flip_only": total_flip_only,
                    "errors": [],
                }
            if not silent_prompts:
                QMessageBox.information(
                    self,
                    "暂无待返修片段",
                    "当前范围内没有标记为「🔧 待返修」的视频片段。\n"
                    "（您已人工点击「✅ 通过」的片段会自动保留，不会进入 AI 返修。）",
                )
            return {
                "queued": 0,
                "suite_count": 0,
                "clip_count": 0,
                "no_rework_items": True,
                "errors": [],
            }

        submitted_jobs: list[dict[str, Any]] = []
        queued_new = 0
        already_queued_cnt = 0
        errors: list[str] = []

        for sd, clips in candidate_suites:
            item_keys = [str(it["item_key"]) for it in clips]
            keys_sig = ",".join(sorted(item_keys))
            dedup_hash = hashlib.sha1(
                f"quick_review_rework:{os.path.normcase(os.path.abspath(sd))}:{keys_sig}".encode("utf-8")
            ).hexdigest()[:12]
            sname = Path(sd).name
            job_name = f"AI返修: {sname} ({len(clips)}条)"
            try:
                snap = runner.submit_stage(
                    STAGE_QUICK_REVIEW_AI_REWORK,
                    job_name,
                    project_dir=sd,
                    context={
                        "suite_dir": sd,
                        "item_keys": item_keys,
                        "batch_dedup_key": f"quick_review_rework_{dedup_hash}",
                    },
                )
                submitted_jobs.append(snap)
                if bool(snap.get("already_queued")):
                    already_queued_cnt += 1
                else:
                    queued_new += 1
            except Exception as exc:
                errors.append(f"{sname}: {exc}")

        if mw is not None and hasattr(mw, "_refresh_global_ai_queue_bar"):
            try:
                mw._refresh_global_ai_queue_bar()
            except Exception:
                pass

        if not silent_prompts:
            if errors and queued_new == 0 and already_queued_cnt == 0:
                QMessageBox.warning(self, "入队失败", "提交 AI 视觉返修任务失败：\n" + "\n".join(errors[:6]))
            elif queued_new == 0 and already_queued_cnt > 0:
                QMessageBox.information(
                    self,
                    "已在队列中",
                    f"选中的 {already_queued_cnt} 个返修任务（共 {total_clips} 条待返修视频）均已在 AI 队列中运行或排队。",
                )
            else:
                extras: list[str] = []
                if skipped_zero_suites > 0:
                    extras.append(f"• 已自动跳过 {skipped_zero_suites} 套无待返修片段的任务")
                if total_flip_only > 0:
                    extras.append(f"• 已自动排除 {total_flip_only} 条仅需左右翻转的镜像片段（请点顶栏「🔄 一键翻转镜像」省积分直修）")
                if already_queued_cnt > 0:
                    extras.append(f"• 另有 {already_queued_cnt} 个返修任务已在队列中，已自动去重跳过")
                if errors:
                    extras.append(f"• {len(errors)} 个任务入队失败")
                extra_txt = ("\n" + "\n".join(extras)) if extras else ""
                QMessageBox.information(
                    self,
                    "已加入 AI 视觉返修队列",
                    f"✅ 已按项目拆分为 {queued_new} 个独立 AI 视觉返修任务加入队列（共 {total_clips} 条待返修片段）：\n"
                    f"• 自动把不合格视频安全移入各项目根目录「返修/」文件夹腾出槽位（不删除、不损其他片段审核记录）；\n"
                    f"• 保留原有提示词预设、运镜预设与外语文案一字不动，仅追加针对性英文防穿帮物理约束词；\n"
                    f"• AI 改完后，前往「全局托管」即可一键只重跑这些腾出槽位的片段！"
                    f"{extra_txt}",
                )

        return {
            "queued": queued_new,
            "already_queued": (queued_new == 0 and already_queued_cnt > 0),
            "already_queued_count": already_queued_cnt,
            "suite_count": len(candidate_suites),
            "clip_count": total_clips,
            "skipped_flip_only": total_flip_only,
            "skipped_zero_suites": skipped_zero_suites,
            "jobs": submitted_jobs,
            "job": submitted_jobs[0] if submitted_jobs else None,
            "errors": errors,
        }

    def _copy_rework_summary_to_clipboard(self):
        scope_items = self._get_scope_items()
        rework_items = [it for it in scope_items if normalize_review_status(it.get("status")) == STATUS_REWORK]
        if not rework_items:
            QMessageBox.information(self, "提示", "当前范围内暂无标记为「🔧 待返修」的片段。")
            return
        lines = [f"# 待返修片段清单（共 {len(rework_items)} 条）"]
        cur_suite = None
        for it in rework_items:
            sn = it.get("suite_name") or ""
            if sn != cur_suite:
                cur_suite = sn
                lines.append(f"\n## {sn}")
            reason = it.get("note") or "（未填写原因）"
            lines.append(f"- `{it.get('file_name')}`：{reason}")
        QGuiApplication.clipboard().setText("\n".join(lines))
        self.status_badge.setText(f"📋 已复制 {len(rework_items)} 条待返修清单")

    # ── Compatibility No-Ops & Cleanup ─────────────────────────────────────────────────

    def ensure_engine_started(self):
        """原生 PyQt6 快速审核无需启动外部 Electron 进程，保留兼容接口。"""
        pass

    def restart_engine(self):
        self.reload_review_states_from_disk()

    def cleanup(self):
        self.shutdown()

    def shutdown(self):
        self._load_generation += 1
        self._batch_render_timer.stop()
        try:
            self._loading_overlay.stop_loading()
        except Exception:
            pass
        self.stop_all_video_previews()
        for pool in (self._load_pool, self._thumb_pool, self._flip_pool):
            try:
                pool.clear()
                pool.waitForDone(2000)
            except Exception:
                pass
