# -*- coding: utf-8 -*-
"""
Zero-PyQt6 Cross-Module Browser Profile Lease Manager & Wave Scheduler for FlowCue v3.0 (Milestone 6).
Prevents Global Hosted, Auto-Image, Story Hosted, BGM Orchestrator, and Colab Scheduler from
fighting over the same Chrome/Edge profile simultaneously.
"""
from __future__ import annotations

import asyncio
import threading
from typing import Any, Callable

from backend.headless_browser_ops import launch_profile_sync


class BrowserProfileLeaseManager:
    """Thread-safe lease registry mapping `profile_id -> owner_module`."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._leases: dict[str, str] = {}

    def acquire(self, profile_id: str, owner: str) -> bool:
        pid = str(profile_id or "").strip()
        own = str(owner or "").strip()
        if not pid or not own:
            return False
        with self._lock:
            cur = self._leases.get(pid)
            if cur is None or cur == own:
                self._leases[pid] = own
                return True
            return False

    def release(self, profile_id: str, owner: str = "") -> bool:
        pid = str(profile_id or "").strip()
        own = str(owner or "").strip()
        if not pid:
            return False
        with self._lock:
            cur = self._leases.get(pid)
            if cur is None:
                return False
            if own and cur != own:
                return False
            self._leases.pop(pid, None)
            return True

    def release_all(self, owner: str) -> int:
        own = str(owner or "").strip()
        if not own:
            return 0
        with self._lock:
            to_rm = [pid for pid, o in self._leases.items() if o == own]
            for pid in to_rm:
                self._leases.pop(pid, None)
            return len(to_rm)

    def get_owner(self, profile_id: str) -> str:
        pid = str(profile_id or "").strip()
        if not pid:
            return ""
        with self._lock:
            return str(self._leases.get(pid) or "")

    def is_leased(self, profile_id: str, exclude_owner: str = "") -> bool:
        pid = str(profile_id or "").strip()
        if not pid:
            return False
        with self._lock:
            cur = self._leases.get(pid)
            if not cur:
                return False
            if exclude_owner and cur == exclude_owner:
                return False
            return True

    def list_leases(self) -> dict[str, str]:
        with self._lock:
            return dict(self._leases)


class BrowserWaveScheduler:
    """Async wave launcher respecting `BrowserProfileLeaseManager`."""

    @staticmethod
    async def launch_wave(
        profiles: list[dict[str, Any]],
        url_fn: Callable[[dict[str, Any]], str],
        lease_mgr: BrowserProfileLeaseManager | None,
        owner: str,
        stagger_sec: float = 0.6,
    ) -> dict[str, Any]:
        launched: list[str] = []
        skipped_leased: list[str] = []
        failed: list[str] = []
        for idx, prof in enumerate(profiles or []):
            pid = str(prof.get("id") or "").strip()
            if not pid:
                continue
            if lease_mgr is not None and not lease_mgr.acquire(pid, owner):
                skipped_leased.append(pid)
                continue
            url = str(url_fn(prof) or "").strip()
            try:
                ok = await asyncio.to_thread(launch_profile_sync, prof, url)
                if ok:
                    launched.append(pid)
                else:
                    if lease_mgr is not None:
                        lease_mgr.release(pid, owner)
                    failed.append(pid)
            except Exception:
                if lease_mgr is not None:
                    lease_mgr.release(pid, owner)
                failed.append(pid)
            if idx < len(profiles) - 1 and stagger_sec > 0:
                await asyncio.sleep(min(5.0, float(stagger_sec)))
        return {
            "launched": launched,
            "skipped_leased": skipped_leased,
            "failed": failed,
        }
