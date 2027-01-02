# -*- coding: utf-8 -*-
"""
SQLite WAL hot cache, UI preference storage, and strict local PathGuard for FlowCue v3.0.
Never uses blocking InterProcessFileLock for hot UI reads; shares %APPDATA%\\Flow口播工具 cleanly.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from services.quick_review_store import VIDEO_EXTENSIONS, IMAGE_EXTENSIONS

ALLOWED_MEDIA_EXTS = set(VIDEO_EXTENSIONS) | set(IMAGE_EXTENSIONS) | {".gif", ".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"}


def resolve_data_dir(explicit: str | Path | None = None) -> Path:
    """Returns FlowCue's persistent data dir (%APPDATA%\\Flow口播工具 by default)."""
    raw = str(explicit or os.environ.get("FLOWCUE_DATA_DIR") or "").strip()
    if raw:
        p = Path(raw).resolve()
    else:
        base = os.environ.get("APPDATA") or str(Path.home())
        p = (Path(base) / "Flow口播工具").resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def resolve_thumb_cache_dir(data_dir: Path) -> Path:
    """Returns fast local SSD thumbnail cache folder."""
    custom = os.environ.get("FLOWCUE_THUMB_DIR")
    if custom:
        d = Path(custom).resolve()
    elif os.environ.get("FLOWCUE_DATA_DIR"):
        # Isolated test/custom data dir -> keep thumbs inside it so tests stay clean
        d = (data_dir / "v3_thumb_cache").resolve()
    else:
        local_app = os.environ.get("LOCALAPPDATA") or str(data_dir)
        d = (Path(local_app) / "FlowCue" / "v3_thumb_cache").resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _norm_path_key(p: str | Path) -> str:
    try:
        return os.path.normcase(str(Path(p).resolve()))
    except OSError:
        return os.path.normcase(os.path.abspath(str(p)))


class StateDB:
    """Thread-safe SQLite WAL store for media metadata cache, UI preferences, and authorized roots."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS media_cache (
                    norm_path TEXT PRIMARY KEY,
                    raw_path TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    duration REAL NOT NULL DEFAULT 0.0,
                    width INTEGER NOT NULL DEFAULT 0,
                    height INTEGER NOT NULL DEFAULT 0,
                    thumb_path TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ui_prefs (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS allowed_roots (
                    norm_root TEXT PRIMARY KEY,
                    raw_path TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'user',
                    added_at REAL NOT NULL
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    # ── Media metadata & thumbnail cache ────────────────────────────────────────

    def get_media_cache(self, file_path: str | Path, *, size_bytes: int, mtime_ns: int) -> dict[str, Any] | None:
        key = _norm_path_key(file_path)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM media_cache WHERE norm_path = ?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        if int(row["size_bytes"]) != int(size_bytes) or int(row["mtime_ns"]) != int(mtime_ns):
            return None
        return {
            "path": row["raw_path"],
            "size_bytes": int(row["size_bytes"]),
            "mtime_ns": int(row["mtime_ns"]),
            "duration": float(row["duration"] or 0.0),
            "width": int(row["width"] or 0),
            "height": int(row["height"] or 0),
            "thumb_path": str(row["thumb_path"] or ""),
        }

    def put_media_cache(
        self,
        file_path: str | Path,
        *,
        size_bytes: int,
        mtime_ns: int,
        duration: float = 0.0,
        width: int = 0,
        height: int = 0,
        thumb_path: str = "",
    ) -> None:
        key = _norm_path_key(file_path)
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO media_cache (norm_path, raw_path, size_bytes, mtime_ns, duration, width, height, thumb_path, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(norm_path) DO UPDATE SET
                    raw_path = excluded.raw_path,
                    size_bytes = excluded.size_bytes,
                    mtime_ns = excluded.mtime_ns,
                    duration = excluded.duration,
                    width = excluded.width,
                    height = excluded.height,
                    thumb_path = excluded.thumb_path,
                    updated_at = excluded.updated_at
                """,
                (key, str(file_path), int(size_bytes), int(mtime_ns), float(duration), int(width), int(height), str(thumb_path), now),
            )
            self._conn.commit()

    def delete_media_cache(self, file_path: str | Path) -> str:
        """Deletes cache row and returns previously recorded thumb_path (if any)."""
        key = _norm_path_key(file_path)
        with self._lock:
            row = self._conn.execute(
                "SELECT thumb_path FROM media_cache WHERE norm_path = ?",
                (key,),
            ).fetchone()
            old_thumb = str(row["thumb_path"] or "") if row else ""
            self._conn.execute("DELETE FROM media_cache WHERE norm_path = ?", (key,))
            self._conn.commit()
        return old_thumb

    # ── UI Preferences ──────────────────────────────────────────────────────────

    def get_pref(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM ui_prefs WHERE key = ?",
                (str(key),),
            ).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value_json"])
        except Exception:
            return default

    def set_pref(self, key: str, value: Any) -> None:
        raw = json.dumps(value, ensure_ascii=False)
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO ui_prefs (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (str(key), raw, now),
            )
            self._conn.commit()

    # ── Authorized local roots ──────────────────────────────────────────────────

    def add_allowed_root(self, root_path: str | Path, *, source: str = "user") -> None:
        raw = str(root_path or "").strip()
        if not raw or raw.startswith(("\\\\", "//")):
            return
        try:
            resolved = Path(raw).resolve()
        except OSError:
            return
        key = _norm_path_key(resolved)
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO allowed_roots (norm_root, raw_path, source, added_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(norm_root) DO UPDATE SET
                    raw_path = excluded.raw_path,
                    source = excluded.source,
                    added_at = excluded.added_at
                """,
                (key, str(resolved), str(source or "user"), now),
            )
            self._conn.commit()

    def list_allowed_roots(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute("SELECT raw_path FROM allowed_roots ORDER BY added_at DESC").fetchall()
        return [str(r["raw_path"]) for r in rows]


class PathGuard:
    """Validates local media & mutation paths against authorized workspace/suite roots."""

    def __init__(self, state_db: StateDB, data_dir: Path):
        self._db = state_db
        self._data_dir = Path(data_dir).resolve()
        self._lock = threading.RLock()
        self._dynamic_roots: set[str] = set()
        self._granted_files: set[str] = set()

    @staticmethod
    def is_unc_or_unsafe(raw_path: str | Path) -> bool:
        s = str(raw_path or "").strip()
        if not s or "\x00" in s or "\r" in s or "\n" in s:
            return True
        if s.startswith(("\\\\", "//")):
            return True
        return False

    @staticmethod
    def _is_sensitive_or_system_root(resolved: Path, data_dir: Path) -> bool:
        norm_res = _norm_path_key(resolved)
        norm_data = _norm_path_key(data_dir)
        # Never block FlowCue's own data_dir or subdirs inside it (except .ssh/.aws/.gnupg)
        parts_lower = [pt.lower() for pt in resolved.parts]
        if any(seg in parts_lower for seg in (".ssh", ".aws", ".gnupg")):
            return True
        if norm_res == norm_data or norm_res.startswith(norm_data + os.sep):
            return False
        # Block drive roots / filesystem root (e.g. C:\ or /)
        if resolved.parent == resolved:
            return True
        # Block user home itself (subdirs like ~/Downloads/Flow or ~/Projects are fine)
        try:
            home_resolved = Path.home().resolve()
            if norm_res == _norm_path_key(home_resolved):
                return True
        except OSError:
            pass
        # Block critical Windows / OS top-level dirs
        if os.name == "nt":
            if len(parts_lower) == 2 and parts_lower[1] in (
                "windows",
                "program files",
                "program files (x86)",
                "programdata",
                "users",
                "system volume information",
                "$recycle.bin",
            ):
                return True
            for env_k in ("APPDATA", "LOCALAPPDATA"):
                ev = str(os.environ.get(env_k) or "").strip()
                if ev:
                    try:
                        if norm_res == _norm_path_key(Path(ev).resolve()):
                            return True
                    except OSError:
                        pass
        else:
            if norm_res in ("/etc", "/usr", "/bin", "/sbin", "/var", "/proc", "/sys", "/dev", "/root", "/home"):
                return True
        return False

    def register_root(self, root_path: str | Path, *, persist: bool = True, source: str = "user") -> None:
        if self.is_unc_or_unsafe(root_path):
            return
        try:
            resolved = Path(root_path).resolve()
        except OSError:
            return
        if self._is_sensitive_or_system_root(resolved, self._data_dir):
            return
        with self._lock:
            self._dynamic_roots.add(_norm_path_key(resolved))
        if persist:
            self._db.add_allowed_root(resolved, source=source)

    def register_roots(self, roots: Iterable[str | Path], *, persist: bool = False, source: str = "config") -> None:
        for r in roots:
            if r:
                self.register_root(r, persist=persist, source=source)

    def grant_file(self, file_path: str | Path) -> None:
        if self.is_unc_or_unsafe(file_path):
            return
        try:
            resolved = Path(file_path).resolve()
        except OSError:
            return
        with self._lock:
            self._granted_files.add(_norm_path_key(resolved))

    def _all_norm_roots(self) -> list[str]:
        roots: set[str] = {_norm_path_key(self._data_dir)}
        with self._lock:
            roots.update(self._dynamic_roots)
        for p in self._db.list_allowed_roots():
            if p and not self.is_unc_or_unsafe(p):
                roots.add(_norm_path_key(p))
        return list(roots)

    def validate_safe_external_path(
        self,
        target_path: str | Path,
        *,
        allowed_exts: set[str] | frozenset[str] | None = None,
    ) -> tuple[bool, Path | None, str]:
        """Validates a user-picked local path against UNC, traversal, symlinks, and sensitive/system dirs."""
        raw = str(target_path or "").strip()
        if self.is_unc_or_unsafe(raw):
            return False, None, "安全拦截：禁止访问网络共享 (UNC) 或非法路径"
        p = Path(raw)
        if not p.is_absolute():
            return False, None, "安全拦截：路径必须是绝对路径"
        if ".." in p.parts:
            return False, None, "安全拦截：路径包含非法目录穿越 (..)"
        try:
            if p.is_symlink():
                return False, None, "安全拦截：禁止访问符号链接"
            resolved = p.resolve()
        except OSError as exc:
            return False, None, f"无效路径: {exc}"
        if self._is_sensitive_or_system_root(resolved, self._data_dir):
            return False, None, "安全拦截：禁止访问系统目录或敏感凭据目录"
        # Check parent dirs against .ssh/.aws/.gnupg already handled by _is_sensitive_or_system_root
        if allowed_exts is not None and resolved.suffix.lower() not in allowed_exts:
            return False, None, f"不支持的文件扩展名: {resolved.suffix}"
        return True, resolved, ""

    def is_allowed_path(self, target_path: str | Path, *, require_media_ext: bool = False) -> tuple[bool, Path | None, str]:
        raw = str(target_path or "").strip()
        if self.is_unc_or_unsafe(raw):
            return False, None, "安全拦截：禁止访问网络共享 (UNC) 或非法路径"
        p = Path(raw)
        if not p.is_absolute():
            return False, None, "安全拦截：路径必须是绝对路径"
        if ".." in p.parts:
            return False, None, "安全拦截：路径包含非法目录穿越 (..)"
        try:
            if p.is_symlink():
                return False, None, "安全拦截：禁止访问符号链接"
            resolved = p.resolve()
        except OSError as exc:
            return False, None, f"无效路径: {exc}"

        if require_media_ext and resolved.suffix.lower() not in ALLOWED_MEDIA_EXTS:
            return False, None, f"不支持的媒体文件扩展名: {resolved.suffix}"

        norm_target = _norm_path_key(resolved)
        with self._lock:
            if norm_target in self._granted_files:
                return True, resolved, ""

        for root in self._all_norm_roots():
            if norm_target == root or norm_target.startswith(root + os.sep):
                return True, resolved, ""

        return False, None, "安全拦截：目标路径不在 FlowCue 已授权工作区或载入目录内"
