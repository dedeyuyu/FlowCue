# -*- coding: utf-8 -*-
"""
🎵 本地音乐库与 Gemini 网页纯音乐生成任务模型 (BGM Library & Task Model)

职责：
1. 管理用户指定的本地统一配乐库目录（支持自定义命名、多标签分类 `[标签1_标签2]_曲名.mp3`、
   内置试听元信息、安全移入 `回收站/`、手动导入外部音频）；
2. 管理 Gemini 网页版纯音乐生成任务队列 (`bgm_tasks.json`)，支持进程间文件锁并发读写；
3. 生成完成自动落盘进本地音乐库并写入标签与描述词索引；若任务关联了故事项目，
   自动把产出音乐绑定至该项目 `story_edit_notes.json` 的 `bgm_config`。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from models.story_edit_notes import load_project_edit_notes, save_project_edit_notes
from services.ffmpeg_helper import FFmpegHelper
from services.file_lock import InterProcessFileLock, lock_path_for

AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"}
PRESET_BGM_TAGS = [
    "温暖治愈",
    "压抑委屈",
    "紧张悬疑",
    "反转高燃",
    "神圣庄重",
    "悲伤催泪",
    "轻松日常",
    "史诗宏大",
]
TRASH_DIR_NAME = "回收站"
INDEX_FILENAME = "bgm_library_index.json"
TASKS_FILENAME = "bgm_tasks.json"

_TAG_PREFIX_RE = re.compile(r"^\[([^\]]+)\][_\-\s]*(.+)$")
_TAG_SPLIT_RE = re.compile(r"[_,，、+|/\s]+")
_FORBIDDEN_WIN_CHARS_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def sanitize_filename_part(text: str, default: str = "未命名配乐") -> str:
    """Strip Windows-forbidden characters from a track title or tag."""
    cleaned = _FORBIDDEN_WIN_CHARS_RE.sub("_", str(text or "")).strip(" ._-")
    cleaned = re.sub(r"_+", "_", cleaned)
    return cleaned[:96] if cleaned else default


def normalize_tags(raw_tags: list[str] | str | None) -> list[str]:
    """Normalize tags into a clean deduplicated list."""
    if isinstance(raw_tags, str):
        items = _TAG_SPLIT_RE.split(raw_tags)
    elif isinstance(raw_tags, (list, tuple, set)):
        items = []
        for t in raw_tags:
            items.extend(_TAG_SPLIT_RE.split(str(t or "")))
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        s = sanitize_filename_part(it, default="")
        if not s or s in ("未分类", "全部"):
            continue
        low = s.lower()
        if low not in seen:
            seen.add(low)
            out.append(s)
    return out


def parse_tags_and_title(stem: str) -> tuple[list[str], str]:
    """Parse `[tag1_tag2]_title` stem into `(tags, title)`."""
    raw = str(stem or "").strip()
    if not raw:
        return [], "未命名配乐"
    m = _TAG_PREFIX_RE.match(raw)
    if not m:
        return [], raw
    tags = normalize_tags(m.group(1))
    title = str(m.group(2) or "").strip() or raw
    return tags, title


def build_tagged_filename(title: str, tags: list[str] | str | None, ext: str = ".mp3") -> str:
    """Build `[tag1_tag2]_title.ext` (or `title.ext` when no tags)."""
    clean_title = sanitize_filename_part(title, default="未命名配乐")
    clean_tags = normalize_tags(tags)
    norm_ext = str(ext or ".mp3").strip().lower()
    if not norm_ext.startswith("."):
        norm_ext = f".{norm_ext}"
    if clean_tags:
        return f"[{'_'.join(clean_tags)}]_{clean_title}{norm_ext}"
    return f"{clean_title}{norm_ext}"


def default_bgm_library_dir(data_dir: Path | str) -> Path:
    videos_dir = Path.home() / "Videos"
    if videos_dir.is_dir():
        return videos_dir / "FlowCue音乐库"
    return Path(data_dir) / "bgm_library"


def _probe_audio_duration(path: Path) -> float | None:
    """Return audio duration in seconds using ffprobe, or None if unavailable."""
    try:
        fp = FFmpegHelper.get_ffprobe_path()
        if not fp:
            return None
        res = subprocess.run(
            [
                fp,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            creationflags=_SUBPROCESS_FLAGS,
        )
        if res.returncode == 0:
            val = float((res.stdout or "").strip())
            if val > 0:
                return round(val, 2)
    except Exception:
        pass
    return None


class BgmLibraryModel:
    """Local music library manager + Gemini web music generation task queue."""

    def __init__(self, data_dir: Path | str, library_dir: Path | str = ""):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.tasks_path = self.data_dir / TASKS_FILENAME
        raw_lib = str(library_dir or "").strip()
        self.library_dir = Path(raw_lib).expanduser() if raw_lib else default_bgm_library_dir(self.data_dir)
        self.library_dir.mkdir(parents=True, exist_ok=True)
        self._tracks_cache_sig: tuple | None = None
        self._tracks_cache_all: list[dict[str, Any]] | None = None

    @property
    def index_path(self) -> Path:
        return self.library_dir / INDEX_FILENAME

    def _invalidate_tracks_cache(self) -> None:
        self._tracks_cache_sig = None
        self._tracks_cache_all = None

    def _compute_tracks_sig(self) -> tuple | None:
        try:
            st_d = self.library_dir.stat()
            dir_mt = int(getattr(st_d, "st_mtime_ns", int(st_d.st_mtime * 1e9)))
        except OSError:
            return None
        try:
            st_i = self.index_path.stat()
            idx_mt = int(getattr(st_i, "st_mtime_ns", int(st_i.st_mtime * 1e9)))
            idx_sz = int(st_i.st_size)
        except OSError:
            idx_mt = 0
            idx_sz = 0
        return (str(self.library_dir), dir_mt, idx_mt, idx_sz)

    def set_library_dir(self, new_dir: str | Path) -> Path:
        raw = str(new_dir or "").strip()
        self.library_dir = Path(raw).expanduser() if raw else default_bgm_library_dir(self.data_dir)
        self.library_dir.mkdir(parents=True, exist_ok=True)
        self._invalidate_tracks_cache()
        return self.library_dir

    def _load_index_unlocked(self) -> dict[str, dict]:
        if not self.index_path.is_file():
            return {}
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("tracks"), dict):
                return dict(data["tracks"])
        except Exception:
            pass
        return {}

    def _save_index_unlocked(self, tracks_map: dict[str, dict]) -> None:
        self.library_dir.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "updated_at": _now_iso(), "tracks": tracks_map}
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(self.index_path))
        self._invalidate_tracks_cache()

    def _unique_target_path(self, filename: str, *, exclude_path: Path | None = None) -> Path:
        cand = self.library_dir / filename
        if exclude_path is not None and cand.resolve() == exclude_path.resolve():
            return cand
        if not cand.exists():
            return cand
        stem = cand.stem
        ext = cand.suffix
        idx = 2
        while True:
            alt = self.library_dir / f"{stem}_{idx}{ext}"
            if exclude_path is not None and alt.resolve() == exclude_path.resolve():
                return alt
            if not alt.exists():
                return alt
            idx += 1

    # ── Library scanning & management ─────────────────────────────────────────

    def scan_tracks(
        self,
        tag_filter: str = "",
        search_text: str = "",
        *,
        force_rescan: bool = False,
    ) -> list[dict[str, Any]]:
        """Scan `library_dir` for audio files, parse filename tags, and apply filters (stat-cached)."""
        if not self.library_dir.is_dir():
            return []

        sig = self._compute_tracks_sig()
        if not force_rescan and sig is not None and sig == self._tracks_cache_sig and self._tracks_cache_all is not None:
            tracks = list(self._tracks_cache_all)
        else:
            idx_lock = InterProcessFileLock(lock_path_for(self.index_path), timeout=5.0)
            tracks = []
            with idx_lock:
                index_map = self._load_index_unlocked()
                index_dirty = False
                live_names: set[str] = set()

                for entry in self.library_dir.iterdir():
                    if not entry.is_file():
                        continue
                    if entry.suffix.lower() not in AUDIO_EXTENSIONS:
                        continue
                    fname = entry.name
                    live_names.add(fname)
                    try:
                        stat = entry.stat()
                        mtime = float(stat.st_mtime)
                        size_bytes = int(stat.st_size)
                    except OSError:
                        continue

                    file_tags, title = parse_tags_and_title(entry.stem)
                    meta = dict(index_map.get(fname) or {})
                    merged_tags = file_tags if file_tags else normalize_tags(meta.get("tags"))
                    display_tags = merged_tags if merged_tags else ["未分类"]

                    cached_dur = meta.get("duration_sec")
                    file_changed = (
                        meta.get("size_bytes") != size_bytes
                        or abs(float(meta.get("mtime", 0.0)) - mtime) > 1.0
                    )
                    if file_changed or (cached_dur is None and not meta.get("duration_probed")):
                        probed = _probe_audio_duration(entry)
                        if probed is not None:
                            cached_dur = probed
                        elif file_changed:
                            cached_dur = None
                        meta["duration_sec"] = cached_dur
                        meta["duration_probed"] = True
                        meta["size_bytes"] = size_bytes
                        meta["mtime"] = mtime
                        meta.setdefault("created_at", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime)))
                        index_map[fname] = meta
                        index_dirty = True

                    tracks.append(
                        {
                            "filename": fname,
                            "path": str(entry.resolve()),
                            "title": title,
                            "tags": merged_tags,
                            "display_tags": display_tags,
                            "duration_sec": cached_dur,
                            "size_bytes": size_bytes,
                            "mtime": mtime,
                            "created_at": str(meta.get("created_at") or time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime))),
                            "prompt": str(meta.get("prompt") or "").strip(),
                            "source": str(meta.get("source") or "local").strip(),
                            "linked_project": str(meta.get("linked_project") or "").strip(),
                            "favorite": bool(meta.get("favorite", False)),
                        }
                    )

                if index_dirty:
                    self._save_index_unlocked(index_map)

            tracks.sort(key=lambda t: (1 if t["favorite"] else 0, float(t["mtime"])), reverse=True)
            self._tracks_cache_all = list(tracks)
            self._tracks_cache_sig = self._compute_tracks_sig()

        tf = str(tag_filter or "").strip()
        if tf and tf != "__ALL__":
            tracks = [t for t in tracks if tf in t["display_tags"] or tf in t["tags"]]

        q = str(search_text or "").strip().lower()
        if q:
            tracks = [
                t
                for t in tracks
                if q in t["title"].lower()
                or q in t["filename"].lower()
                or q in t["prompt"].lower()
                or q in t["linked_project"].lower()
                or any(q in tg.lower() for tg in t["display_tags"])
            ]

        return tracks

    def list_all_tags(self, tracks: list[dict[str, Any]] | None = None) -> list[str]:
        """Return preset tags plus any custom tags present in the library."""
        seen: set[str] = set()
        ordered: list[str] = []
        for tg in PRESET_BGM_TAGS:
            if tg.lower() not in seen:
                seen.add(tg.lower())
                ordered.append(tg)
        src_tracks = tracks if tracks is not None else self.scan_tracks()
        for tr in src_tracks:
            for tg in tr.get("tags") or []:
                if tg.lower() not in seen:
                    seen.add(tg.lower())
                    ordered.append(tg)
        return ordered

    def rename_and_retag_track(
        self,
        old_path: str | Path,
        new_title: str,
        new_tags: list[str] | str | None,
    ) -> dict[str, Any]:
        """Rename a track file on disk to `[tag1_tag2]_new_title.ext` and update index."""
        src = Path(old_path)
        if not src.is_file():
            raise FileNotFoundError(f"Audio file not found: {src}")
        target_name = build_tagged_filename(new_title, new_tags, src.suffix or ".mp3")
        dst = self._unique_target_path(target_name, exclude_path=src)

        idx_lock = InterProcessFileLock(lock_path_for(self.index_path), timeout=5.0)
        with idx_lock:
            index_map = self._load_index_unlocked()
            meta = dict(index_map.pop(src.name, {}) or {})
            if dst.resolve() != src.resolve():
                os.replace(str(src), str(dst))
            clean_tags = normalize_tags(new_tags)
            meta["tags"] = clean_tags
            try:
                st = dst.stat()
                meta["size_bytes"] = int(st.st_size)
                meta["mtime"] = float(st.st_mtime)
            except OSError:
                pass
            index_map[dst.name] = meta
            self._save_index_unlocked(index_map)

        parsed_tags, parsed_title = parse_tags_and_title(dst.stem)
        return {
            "filename": dst.name,
            "path": str(dst.resolve()),
            "title": parsed_title,
            "tags": parsed_tags,
            "display_tags": parsed_tags or ["未分类"],
            "duration_sec": meta.get("duration_sec"),
            "prompt": str(meta.get("prompt") or ""),
            "source": str(meta.get("source") or "local"),
            "linked_project": str(meta.get("linked_project") or ""),
            "favorite": bool(meta.get("favorite", False)),
        }

    def import_audio_file(
        self,
        src_path: str | Path,
        title: str = "",
        tags: list[str] | str | None = None,
    ) -> dict[str, Any]:
        """Copy an external audio file into `library_dir` with optional tags and title."""
        src = Path(src_path)
        if not src.is_file():
            raise FileNotFoundError(f"Source audio not found: {src}")
        ext = src.suffix.lower()
        if ext not in AUDIO_EXTENSIONS:
            raise ValueError(f"Unsupported audio format: {ext}")
        parsed_tags, parsed_title = parse_tags_and_title(src.stem)
        use_tags = normalize_tags(tags) if tags is not None else parsed_tags
        use_title = str(title or "").strip() or parsed_title
        target_name = build_tagged_filename(use_title, use_tags, ext)
        dst = self._unique_target_path(target_name)
        self.library_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(src), str(dst))

        dur = _probe_audio_duration(dst)
        st = dst.stat()
        idx_lock = InterProcessFileLock(lock_path_for(self.index_path), timeout=5.0)
        with idx_lock:
            index_map = self._load_index_unlocked()
            index_map[dst.name] = {
                "tags": use_tags,
                "duration_sec": dur,
                "size_bytes": int(st.st_size),
                "mtime": float(st.st_mtime),
                "created_at": _now_iso(),
                "source": "manual_import",
                "prompt": "",
                "linked_project": "",
                "favorite": False,
            }
            self._save_index_unlocked(index_map)

        return {
            "filename": dst.name,
            "path": str(dst.resolve()),
            "title": parse_tags_and_title(dst.stem)[1],
            "tags": use_tags,
            "display_tags": use_tags or ["未分类"],
            "duration_sec": dur,
            "source": "manual_import",
            "favorite": False,
        }

    def delete_track(self, track_path: str | Path) -> Path:
        """Safely move a track into `<library_dir>/回收站/` instead of hard deleting."""
        src = Path(track_path)
        if not src.is_file():
            raise FileNotFoundError(f"Track not found: {src}")
        trash_dir = self.library_dir / TRASH_DIR_NAME
        trash_dir.mkdir(parents=True, exist_ok=True)
        dst = trash_dir / src.name
        if dst.exists():
            dst = trash_dir / f"{src.stem}_{int(time.time())}{src.suffix}"
        os.replace(str(src), str(dst))

        idx_lock = InterProcessFileLock(lock_path_for(self.index_path), timeout=5.0)
        with idx_lock:
            index_map = self._load_index_unlocked()
            if src.name in index_map:
                index_map.pop(src.name, None)
                self._save_index_unlocked(index_map)
        return dst

    def toggle_favorite(self, track_path: str | Path) -> bool:
        src = Path(track_path)
        idx_lock = InterProcessFileLock(lock_path_for(self.index_path), timeout=5.0)
        with idx_lock:
            index_map = self._load_index_unlocked()
            meta = dict(index_map.get(src.name) or {})
            new_val = not bool(meta.get("favorite", False))
            meta["favorite"] = new_val
            index_map[src.name] = meta
            self._save_index_unlocked(index_map)
        return new_val

    # ── Gemini Web Music Task Queue ───────────────────────────────────────────

    def _load_tasks_unlocked(self) -> list[dict[str, Any]]:
        if not self.tasks_path.is_file():
            return []
        try:
            data = json.loads(self.tasks_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("tasks"), list):
                return [dict(t) for t in data["tasks"] if isinstance(t, dict)]
        except Exception:
            pass
        return []

    def _save_tasks_unlocked(self, tasks: list[dict[str, Any]]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "updated_at": _now_iso(), "tasks": tasks}
        tmp = self.tasks_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(self.tasks_path))

    def list_tasks(self, status: str = "", project_name: str = "") -> list[dict[str, Any]]:
        lock = InterProcessFileLock(lock_path_for(self.tasks_path), timeout=5.0)
        with lock:
            tasks = self._load_tasks_unlocked()
        st = str(status or "").strip().lower()
        pn = str(project_name or "").strip().lower()
        if st:
            tasks = [t for t in tasks if str(t.get("status") or "").lower() == st]
        if pn:
            tasks = [t for t in tasks if pn in str(t.get("linked_project_name") or "").lower()]
        return tasks

    def add_tasks(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not isinstance(items, list) or not items:
            return []
        created: list[dict[str, Any]] = []
        lock = InterProcessFileLock(lock_path_for(self.tasks_path), timeout=5.0)
        with lock:
            tasks = self._load_tasks_unlocked()
            for raw in items:
                if not isinstance(raw, dict):
                    continue
                prompt = str(raw.get("prompt") or "").strip()
                if not prompt:
                    continue
                tid = str(raw.get("task_id") or f"bgm_{uuid.uuid4().hex[:8]}").strip()
                tags = normalize_tags(raw.get("tags"))
                title = sanitize_filename_part(str(raw.get("title") or "AI纯音乐配乐"), default="AI纯音乐配乐")
                entry = {
                    "task_id": tid,
                    "title": title,
                    "tags": tags,
                    "prompt": prompt,
                    "linked_project_name": str(raw.get("linked_project_name") or raw.get("project_name") or "").strip(),
                    "linked_project_dir": str(raw.get("linked_project_dir") or raw.get("project_dir") or "").strip(),
                    "status": "pending",
                    "output_path": "",
                    "error": "",
                    "created_at": _now_iso(),
                    "updated_at": _now_iso(),
                }
                tasks.append(entry)
                created.append(entry)
            if created:
                self._save_tasks_unlocked(tasks)
        return created

    def update_task(self, task_id: str, **fields) -> dict[str, Any] | None:
        tid = str(task_id or "").strip()
        if not tid:
            return None
        lock = InterProcessFileLock(lock_path_for(self.tasks_path), timeout=5.0)
        with lock:
            tasks = self._load_tasks_unlocked()
            updated = None
            for t in tasks:
                if t.get("task_id") == tid:
                    for k, v in fields.items():
                        if k == "tags":
                            t["tags"] = normalize_tags(v)
                        elif k == "title":
                            t["title"] = sanitize_filename_part(str(v), default=t.get("title") or "AI纯音乐配乐")
                        else:
                            t[k] = v
                    t["updated_at"] = _now_iso()
                    updated = dict(t)
                    break
            if updated is not None:
                self._save_tasks_unlocked(tasks)
            return updated

    def delete_tasks(self, task_ids: list[str]) -> int:
        id_set = {str(x).strip() for x in (task_ids or []) if str(x).strip()}
        if not id_set:
            return 0
        lock = InterProcessFileLock(lock_path_for(self.tasks_path), timeout=5.0)
        with lock:
            tasks = self._load_tasks_unlocked()
            kept = [t for t in tasks if t.get("task_id") not in id_set]
            removed = len(tasks) - len(kept)
            if removed > 0:
                self._save_tasks_unlocked(kept)
            return removed

    def reset_failed_or_running_tasks(self, task_ids: list[str] | None = None, *, include_running: bool = False) -> int:
        id_set = {str(x).strip() for x in task_ids if str(x).strip()} if task_ids else None
        target_states = {"failed", "running"} if include_running else {"failed"}
        count = 0
        lock = InterProcessFileLock(lock_path_for(self.tasks_path), timeout=5.0)
        with lock:
            tasks = self._load_tasks_unlocked()
            for t in tasks:
                if id_set is not None and t.get("task_id") not in id_set:
                    continue
                if str(t.get("status") or "").lower() in target_states:
                    t["status"] = "pending"
                    t["error"] = ""
                    t["progress_text"] = ""
                    t["updated_at"] = _now_iso()
                    count += 1
            if count > 0:
                self._save_tasks_unlocked(tasks)
        return count

    def save_generated_audio(
        self,
        task_id: str,
        audio_bytes: bytes,
        *,
        ext: str = ".mp3",
        original_filename: str = "",
    ) -> dict[str, Any]:
        """Save Gemini-generated MP3 into `library_dir`, update index/task, and auto-bind story project."""
        if not audio_bytes or len(audio_bytes) < 4096:
            raise ValueError(f"Generated audio too small ({len(audio_bytes) if audio_bytes else 0} bytes)")

        task = None
        lock = InterProcessFileLock(lock_path_for(self.tasks_path), timeout=5.0)
        with lock:
            for t in self._load_tasks_unlocked():
                if t.get("task_id") == task_id:
                    task = dict(t)
                    break

        use_tags = normalize_tags((task or {}).get("tags"))
        raw_title = str((task or {}).get("title") or "").strip()
        if not raw_title and original_filename:
            raw_title = Path(original_filename).stem
        use_title = sanitize_filename_part(raw_title, default=f"Gemini配乐_{task_id}")
        norm_ext = str(ext or ".mp3").strip().lower()
        if not norm_ext.startswith("."):
            norm_ext = f".{norm_ext}"
        target_name = build_tagged_filename(use_title, use_tags, norm_ext)
        dst = self._unique_target_path(target_name)
        self.library_dir.mkdir(parents=True, exist_ok=True)
        tmp_out = dst.with_name(f".bgm_tmp_{uuid.uuid4().hex[:8]}{norm_ext}")
        tmp_out.write_bytes(audio_bytes)
        os.replace(str(tmp_out), str(dst))

        dur = _probe_audio_duration(dst)
        st = dst.stat()
        prompt = str((task or {}).get("prompt") or "").strip()
        linked_name = str((task or {}).get("linked_project_name") or "").strip()
        linked_dir = str((task or {}).get("linked_project_dir") or "").strip()

        idx_lock = InterProcessFileLock(lock_path_for(self.index_path), timeout=5.0)
        with idx_lock:
            index_map = self._load_index_unlocked()
            index_map[dst.name] = {
                "tags": use_tags,
                "duration_sec": dur,
                "size_bytes": int(st.st_size),
                "mtime": float(st.st_mtime),
                "created_at": _now_iso(),
                "source": "gemini_web",
                "prompt": prompt,
                "linked_project": linked_name,
                "favorite": False,
            }
            self._save_index_unlocked(index_map)

        updated_task = self.update_task(
            task_id,
            status="done",
            output_path=str(dst.resolve()),
            error="",
        )

        linked_updated = False
        if linked_dir and Path(linked_dir).is_dir():
            try:
                from models.story_edit_notes import normalize_bgm_config
                notes = load_project_edit_notes(linked_dir, linked_name or Path(linked_dir).name)
                bgm_cfg = normalize_bgm_config(notes.get("bgm_config"))
                resolved_posix = str(dst.resolve()).replace("\\", "/")
                tracks = list(bgm_cfg.get("bgm_tracks") or [])
                if tracks:
                    matched = False
                    for slot in tracks:
                        if str(slot.get("bgm_task_id") or "").strip() == str(task_id):
                            slot["bgm_path"] = resolved_posix
                            slot["bgm_title"] = use_title
                            if use_tags and not slot.get("tags"):
                                slot["tags"] = list(use_tags)
                            matched = True
                            break
                    if not matched:
                        tracks.append({
                            "act": f"第{len(tracks) + 1}幕",
                            "bgm_task_id": task_id,
                            "bgm_path": resolved_posix,
                            "bgm_title": use_title,
                            "tags": list(use_tags),
                        })
                    bgm_cfg["bgm_tracks"] = tracks
                    first_ready = next((t for t in tracks if str(t.get("bgm_path") or "").strip()), None)
                    if first_ready:
                        bgm_cfg["bgm_path"] = first_ready["bgm_path"]
                        bgm_cfg["bgm_title"] = first_ready.get("bgm_title") or use_title
                        bgm_cfg["bgm_task_id"] = first_ready.get("bgm_task_id") or task_id
                    queued_slots = [t for t in tracks if str(t.get("bgm_task_id") or "").strip() or str(t.get("bgm_path") or "").strip()]
                    all_ready = bool(queued_slots) and all(str(t.get("bgm_path") or "").strip() for t in queued_slots)
                    bgm_cfg["mode"] = "library" if all_ready else "generate"
                else:
                    bgm_cfg["mode"] = "library"
                    bgm_cfg["bgm_path"] = resolved_posix
                    bgm_cfg["bgm_title"] = use_title
                    bgm_cfg["bgm_task_id"] = task_id
                notes["bgm_config"] = bgm_cfg
                save_project_edit_notes(linked_dir, notes)
                linked_updated = True
            except Exception:
                linked_updated = False

        track = {
            "filename": dst.name,
            "path": str(dst.resolve()),
            "title": use_title,
            "tags": use_tags,
            "display_tags": use_tags or ["未分类"],
            "duration_sec": dur,
            "prompt": prompt,
            "source": "gemini_web",
            "linked_project": linked_name,
            "favorite": False,
        }
        return {"task": updated_task, "track": track, "linked_updated": linked_updated}
