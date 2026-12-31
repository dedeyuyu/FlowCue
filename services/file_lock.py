# -*- coding: utf-8 -*-
"""
Cross-process + cross-thread exclusive file lock for FlowCue.
Protects concurrent reads/writes from multiple Antigravity CLI (agy) -> FlowCue-MCP
processes and the desktop GUI sharing gpt_image_tasks.json / project_intake.json.
"""
from __future__ import annotations

import os
import sys
import time
import threading
from pathlib import Path

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


_META_LOCK = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}
_THREAD_STATE: dict[tuple[int, str], dict] = {}


def _get_path_rlock(key: str) -> threading.RLock:
    with _META_LOCK:
        rlock = _PATH_LOCKS.get(key)
        if rlock is None:
            rlock = threading.RLock()
            _PATH_LOCKS[key] = rlock
        return rlock


class InterProcessFileLock:
    """Reentrant cross-thread + cross-process exclusive file lock.

    Usage:
        with InterProcessFileLock("/path/to/data.json.lock", timeout=15.0):
            ...
    """

    def __init__(self, lock_path: str | Path, timeout: float = 15.0, poll_interval: float = 0.04):
        self.lock_path = Path(lock_path)
        self.timeout = max(0.5, float(timeout or 15.0))
        self.poll_interval = max(0.01, float(poll_interval or 0.04))
        self._key = os.path.normcase(os.path.abspath(str(self.lock_path)))
        self._rlock = _get_path_rlock(self._key)
        self._acquired_local = False

    def _acquire_os_lock(self, deadline: float):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.lock_path, "a+b")
        try:
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"0")
                fh.flush()
            while True:
                try:
                    fh.seek(0)
                    if sys.platform == "win32":
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return fh
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"等待文件锁超时 ({self.timeout:.1f}s): {self.lock_path}"
                        )
                    time.sleep(self.poll_interval)
        except Exception:
            try:
                fh.close()
            except Exception:
                pass
            raise

    def _release_os_lock(self, fh) -> None:
        if fh is None:
            return
        try:
            fh.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        finally:
            try:
                fh.close()
            except Exception:
                pass

    def acquire(self) -> "InterProcessFileLock":
        deadline = time.monotonic() + self.timeout
        if not self._rlock.acquire(timeout=self.timeout):
            raise TimeoutError(f"等待线程文件锁超时 ({self.timeout:.1f}s): {self.lock_path}")
        self._acquired_local = True
        tid = threading.get_ident()
        state_key = (tid, self._key)
        try:
            with _META_LOCK:
                entry = _THREAD_STATE.get(state_key)
                if entry is not None:
                    entry["depth"] += 1
                    return self
            fh = self._acquire_os_lock(deadline)
            with _META_LOCK:
                _THREAD_STATE[state_key] = {"depth": 1, "fh": fh}
            return self
        except Exception:
            self._acquired_local = False
            self._rlock.release()
            raise

    def release(self) -> None:
        if not self._acquired_local:
            return
        tid = threading.get_ident()
        state_key = (tid, self._key)
        fh_to_release = None
        try:
            with _META_LOCK:
                entry = _THREAD_STATE.get(state_key)
                if entry is not None:
                    entry["depth"] -= 1
                    if entry["depth"] <= 0:
                        fh_to_release = entry.get("fh")
                        _THREAD_STATE.pop(state_key, None)
            if fh_to_release is not None:
                self._release_os_lock(fh_to_release)
        finally:
            self._acquired_local = False
            self._rlock.release()

    def __enter__(self) -> "InterProcessFileLock":
        return self.acquire()

    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        self.release()
        return False


def lock_path_for(target_file: str | Path) -> Path:
    """Returns canonical sidecar .lock path for a target JSON/data file."""
    p = Path(target_file)
    return p.parent / f"{p.name}.lock"
