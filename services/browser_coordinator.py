# -*- coding: utf-8 -*-
"""
全局浏览器编排协调中枢 (Global Browser Coordinator & Single-Identity Guard)

包含三大核心组件：
1. ProfileInstanceGuard（单身份单实例强制守卫）：
   - 严格跟踪每个 `profile_id` 的生命周期状态：`CLOSED` / `LAUNCHING` / `ONLINE` / `CLOSING`；
   - 绝不允许同一身份同时打开 2 个浏览器窗口；
   - 同身份续跑时返回已有 `client_id` 供原地跳链复用（`navigate_tab`）；
   - 关窗时进入 `CLOSING` 状态，确认窗口消失/断开（或超时兜底强关完成）后才回到 `CLOSED`。
2. GlobalBrowserCoordinator（方案 A：动态均分保底 + 空闲自动借用）：
   - 在右 4 格 / 全屏 8 格有限工位内，跨「全自动生图」「全局托管」「故事视频」「音乐库」动态计算各活跃模块的保底与弹性配额；
   - 例：4 格下 1 模块=4；2 模块=2+2（一方仅需 1 则自动借出变 1+3）；3 模块=2+1+1；
   - 支持在顶栏「📐 工位实时总控面板」随时手动锁定任意模块格数或恢复自动均衡。
3. 全局冷启动节流阀：
   - 跨所有模块控制同一时刻处于冷启动 `LAUNCHING` 中的浏览器上限（默认 2 个）及最小启动间隔，防止核显主机瞬间卡爆。
"""

from __future__ import annotations

import threading
import time
from typing import Callable

STATE_CLOSED = "CLOSED"
STATE_LAUNCHING = "LAUNCHING"
STATE_ONLINE = "ONLINE"
STATE_CLOSING = "CLOSING"

DEFAULT_LAUNCH_STALE_SEC = 90.0
DEFAULT_CLOSING_STALE_SEC = 10.0


class ProfileInstanceGuard:
    """线程安全的「单浏览器身份 = 单窗口实例」状态机守卫。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: dict[str, dict] = {}

    def _expire_stale_locked(self, pid: str, now: float) -> dict | None:
        entry = self._entries.get(pid)
        if not entry:
            return None
        st = entry.get("state", STATE_CLOSED)
        if st == STATE_LAUNCHING and now >= float(entry.get("launch_deadline") or 0.0):
            entry["state"] = STATE_CLOSED
            entry["client_id"] = ""
            entry["window_id"] = 0
            entry["hwnd"] = 0
            entry["updated_at"] = now
        elif st == STATE_CLOSING and now >= float(entry.get("closing_deadline") or 0.0):
            entry["state"] = STATE_CLOSED
            entry["client_id"] = ""
            entry["window_id"] = 0
            entry["hwnd"] = 0
            entry["updated_at"] = now
        return entry

    def get_state(self, profile_id: str) -> dict:
        pid = str(profile_id or "").strip()
        if not pid:
            return {"profile_id": "", "state": STATE_CLOSED, "client_id": "", "window_id": 0, "hwnd": 0}
        now = time.monotonic()
        with self._lock:
            entry = self._expire_stale_locked(pid, now)
            if not entry:
                return {"profile_id": pid, "state": STATE_CLOSED, "client_id": "", "window_id": 0, "hwnd": 0}
            return dict(entry)

    def try_begin_launch(
        self,
        profile_id: str,
        *,
        owner_id: str = "",
        platform: str = "",
        plugin_server=None,
        launch_timeout_sec: float = DEFAULT_LAUNCH_STALE_SEC,
    ) -> tuple[bool, str, str]:
        """
        尝试将 `profile_id` 从 `CLOSED` 置为 `LAUNCHING`。
        返回 `(allowed, reason, existing_client_id)`。
        """
        pid = str(profile_id or "").strip()
        if not pid:
            return (True, "ok", "")
        now = time.monotonic()
        with self._lock:
            entry = self._expire_stale_locked(pid, now)
            if entry is not None:
                st = entry.get("state", STATE_CLOSED)
                existing_cid = str(entry.get("client_id") or "").strip()
                if st == STATE_ONLINE:
                    # 若传入了 plugin_server，二次核实在线表避免陈旧状态永久阻断
                    still_online = True
                    if plugin_server is not None and existing_cid:
                        getter = getattr(plugin_server, "get_client", None)
                        if callable(getter):
                            try:
                                still_online = getter(existing_cid) is not None
                            except Exception:
                                still_online = True
                    if still_online:
                        return (False, "already_online", existing_cid)
                    # 插件实际已掉线，允许直接复位并重新启动
                    entry["state"] = STATE_CLOSED
                    entry["client_id"] = ""
                elif st == STATE_LAUNCHING:
                    return (False, "already_launching", existing_cid)
                elif st == STATE_CLOSING:
                    return (False, "closing_in_progress", existing_cid)

            self._entries[pid] = {
                "profile_id": pid,
                "state": STATE_LAUNCHING,
                "client_id": "",
                "owner_id": str(owner_id or "").strip(),
                "platform": str(platform or "").strip().lower(),
                "window_id": 0,
                "hwnd": 0,
                "updated_at": now,
                "launch_deadline": now + max(10.0, float(launch_timeout_sec)),
                "closing_deadline": 0.0,
            }
            return (True, "ok", "")

    def mark_online(
        self,
        profile_id: str,
        client_id: str,
        *,
        owner_id: str = "",
        platform: str = "",
        window_id: int = 0,
        hwnd: int = 0,
    ) -> None:
        pid = str(profile_id or "").strip()
        cid = str(client_id or "").strip()
        if not pid:
            return
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(pid)
            if entry is None:
                entry = {
                    "profile_id": pid,
                    "state": STATE_ONLINE,
                    "client_id": cid,
                    "owner_id": str(owner_id or "").strip(),
                    "platform": str(platform or "").strip().lower(),
                    "window_id": int(window_id or 0),
                    "hwnd": int(hwnd or 0),
                    "updated_at": now,
                    "launch_deadline": 0.0,
                    "closing_deadline": 0.0,
                }
                self._entries[pid] = entry
                return
            entry["state"] = STATE_ONLINE
            if cid:
                entry["client_id"] = cid
            if owner_id:
                entry["owner_id"] = str(owner_id).strip()
            if platform:
                entry["platform"] = str(platform).strip().lower()
            if window_id:
                entry["window_id"] = int(window_id)
            if hwnd:
                entry["hwnd"] = int(hwnd)
            entry["updated_at"] = now
            entry["launch_deadline"] = 0.0
            entry["closing_deadline"] = 0.0

    def mark_closing(
        self,
        profile_id: str,
        *,
        client_id: str = "",
        hwnd: int = 0,
        timeout_sec: float = DEFAULT_CLOSING_STALE_SEC,
    ) -> None:
        pid = str(profile_id or "").strip()
        cid = str(client_id or "").strip()
        now = time.monotonic()
        with self._lock:
            if not pid and cid:
                for k, v in self._entries.items():
                    if str(v.get("client_id") or "") == cid:
                        pid = k
                        break
            if not pid:
                return
            entry = self._entries.get(pid) or {
                "profile_id": pid,
                "owner_id": "",
                "platform": "",
                "window_id": 0,
            }
            entry["state"] = STATE_CLOSING
            if cid:
                entry["client_id"] = cid
            if hwnd:
                entry["hwnd"] = int(hwnd)
            entry["updated_at"] = now
            entry["launch_deadline"] = 0.0
            entry["closing_deadline"] = now + max(1.0, float(timeout_sec))
            self._entries[pid] = entry

    def mark_closed(self, profile_id: str = "", *, client_id: str = "") -> bool:
        pid = str(profile_id or "").strip()
        cid = str(client_id or "").strip()
        now = time.monotonic()
        changed = False
        with self._lock:
            targets: list[str] = []
            if pid and pid in self._entries:
                targets.append(pid)
            if cid:
                for k, v in self._entries.items():
                    if str(v.get("client_id") or "") == cid and k not in targets:
                        targets.append(k)
            for k in targets:
                entry = self._entries[k]
                if entry.get("state") != STATE_CLOSED:
                    changed = True
                entry["state"] = STATE_CLOSED
                entry["client_id"] = ""
                entry["owner_id"] = ""
                entry["window_id"] = 0
                entry["hwnd"] = 0
                entry["updated_at"] = now
                entry["launch_deadline"] = 0.0
                entry["closing_deadline"] = 0.0
        return changed

    def is_busy_or_open(self, profile_id: str) -> bool:
        st = self.get_state(profile_id).get("state", STATE_CLOSED)
        return st in (STATE_LAUNCHING, STATE_ONLINE, STATE_CLOSING)

    def active_launching_count(self) -> int:
        now = time.monotonic()
        cnt = 0
        with self._lock:
            for pid in list(self._entries.keys()):
                e = self._expire_stale_locked(pid, now)
                if e and e.get("state") == STATE_LAUNCHING:
                    cnt += 1
        return cnt

    def clear_all(self) -> None:
        with self._lock:
            self._entries.clear()


class GlobalBrowserCoordinator:
    """
    跨模块全局工位均衡配额调度器（方案 A：动态均分保底 + 空闲自动借用）。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._modules: dict[str, dict] = {}
        self._manual_quotas: dict[str, int] = {}
        self._last_cold_launch_at: float = 0.0

    def register_module(
        self,
        owner_id: str,
        *,
        owner_label: str = "",
        platform: str = "",
        desired_max: int = 1,
        active_count_fn: Callable[[], int] | None = None,
        has_demand: bool = True,
    ) -> None:
        oid = str(owner_id or "").strip()
        if not oid:
            return
        with self._lock:
            existing = self._modules.get(oid)
            reg_at = existing["registered_at"] if existing else time.monotonic()
            self._modules[oid] = {
                "owner_id": oid,
                "owner_label": str(owner_label or oid).strip(),
                "platform": str(platform or "").strip().lower(),
                "desired_max": max(0, int(desired_max or 0)),
                "active_count_fn": active_count_fn,
                "has_demand": bool(has_demand),
                "registered_at": reg_at,
            }

    def update_demand(self, owner_id: str, *, desired_max: int | None = None, has_demand: bool | None = None) -> None:
        oid = str(owner_id or "").strip()
        if not oid:
            return
        with self._lock:
            entry = self._modules.get(oid)
            if not entry:
                return
            if desired_max is not None:
                entry["desired_max"] = max(0, int(desired_max))
            if has_demand is not None:
                entry["has_demand"] = bool(has_demand)

    def unregister_module(self, owner_id: str) -> None:
        oid = str(owner_id or "").strip()
        if not oid:
            return
        with self._lock:
            self._modules.pop(oid, None)
            self._manual_quotas.pop(oid, None)

    def set_manual_quota(self, owner_id: str, quota: int | None) -> None:
        oid = str(owner_id or "").strip()
        if not oid:
            return
        with self._lock:
            if quota is None:
                self._manual_quotas.pop(oid, None)
            else:
                self._manual_quotas[oid] = max(0, int(quota))

    def get_manual_quotas(self) -> dict[str, int]:
        with self._lock:
            return dict(self._manual_quotas)

    def _compute_quotas_locked(self, cap: int) -> dict[str, dict]:
        """
        按方案 A 计算每个注册模块的 (base_floor, effective_quota, active_used, manual_quota)。
        """
        eff_cap = max(0, int(cap))
        active_mods = sorted(
            [m for m in self._modules.values() if m.get("has_demand") and int(m.get("desired_max") or 0) > 0],
            key=lambda m: (float(m.get("registered_at") or 0.0), m["owner_id"]),
        )
        result: dict[str, dict] = {}
        for m in self._modules.values():
            oid = m["owner_id"]
            used = 0
            fn = m.get("active_count_fn")
            if callable(fn):
                try:
                    used = max(0, int(fn() or 0))
                except Exception:
                    used = 0
            result[oid] = {
                "owner_id": oid,
                "owner_label": m.get("owner_label") or oid,
                "platform": m.get("platform") or "",
                "desired_max": int(m.get("desired_max") or 0),
                "manual_quota": self._manual_quotas.get(oid),
                "active_used": used,
                "base_floor": 0,
                "effective_quota": 0,
                "has_demand": bool(m.get("has_demand")),
            }

        if not active_mods or eff_cap <= 0:
            return result

        if len(active_mods) == 1:
            m = active_mods[0]
            oid = m["owner_id"]
            mq = self._manual_quotas.get(oid)
            q = min(eff_cap, int(m["desired_max"]))
            if mq is not None:
                q = min(q, mq)
            result[oid]["base_floor"] = q
            result[oid]["effective_quota"] = q
            return result

        # 1) 先扣除手动锁配额的模块
        remaining_cap = eff_cap
        auto_mods: list[dict] = []
        for m in active_mods:
            oid = m["owner_id"]
            mq = self._manual_quotas.get(oid)
            want = int(m["desired_max"])
            if mq is not None:
                alloc = min(remaining_cap, want, mq)
                result[oid]["base_floor"] = alloc
                result[oid]["effective_quota"] = alloc
                remaining_cap = max(0, remaining_cap - alloc)
            else:
                auto_mods.append(m)

        # 2) 自动模块动态均分保底（余数按先后顺序 +1：如 4 格分 3 模块 -> 2, 1, 1）
        if auto_mods and remaining_cap > 0:
            n = len(auto_mods)
            base_share = remaining_cap // n
            rem_share = remaining_cap % n
            surplus = 0
            for idx, m in enumerate(auto_mods):
                oid = m["owner_id"]
                want = int(m["desired_max"])
                raw_floor = base_share + (1 if idx < rem_share else 0)
                capped = min(raw_floor, want)
                result[oid]["base_floor"] = capped
                result[oid]["effective_quota"] = capped
                if raw_floor > capped:
                    surplus += raw_floor - capped

            # 3) 弹性空闲借用：若某模块实际需求小于均分保底，立即把多余格子借给仍吃不饱的兄弟模块
            if surplus > 0:
                progressed = True
                while surplus > 0 and progressed:
                    progressed = False
                    for m in auto_mods:
                        if surplus <= 0:
                            break
                        oid = m["owner_id"]
                        want = int(m["desired_max"])
                        cur_q = result[oid]["effective_quota"]
                        if cur_q < want:
                            result[oid]["effective_quota"] = cur_q + 1
                            surplus -= 1
                            progressed = True

        return result

    def compute_effective_quota(self, owner_id: str, *, cap: int = 4) -> dict:
        oid = str(owner_id or "").strip()
        with self._lock:
            quotas = self._compute_quotas_locked(cap)
            if oid in quotas:
                return dict(quotas[oid])
            return {
                "owner_id": oid,
                "owner_label": oid,
                "platform": "",
                "desired_max": cap,
                "manual_quota": None,
                "active_used": 0,
                "base_floor": cap,
                "effective_quota": cap,
                "has_demand": False,
            }

    def should_yield_to_starved_peer(self, owner_id: str, *, cap: int = 4) -> bool:
        """若本模块已达到或超出均分保底，而另一活跃兄弟模块尚未达到保底，则主动让位避免饿死。"""
        oid = str(owner_id or "").strip()
        with self._lock:
            quotas = self._compute_quotas_locked(cap)
            me = quotas.get(oid)
            if not me:
                return False
            if me["active_used"] < me["base_floor"]:
                return False
            for k, q in quotas.items():
                if k == oid or not q.get("has_demand"):
                    continue
                if q["active_used"] < q["base_floor"]:
                    return True
            return False

    def try_acquire_cold_launch_permit(
        self,
        *,
        max_concurrent_launching: int = 2,
        min_gap_sec: float = 2.2,
        guard: ProfileInstanceGuard | None = None,
    ) -> tuple[bool, float]:
        """
        全局冷启动节流阀：防止多个模块同时冷启 4 个 Brave 打爆核显主机 I/O。
        返回 `(allowed, retry_after_sec)`。
        """
        now = time.monotonic()
        g = guard if guard is not None else get_profile_instance_guard()
        with self._lock:
            launching = g.active_launching_count()
            if launching >= max(1, int(max_concurrent_launching)):
                return (False, 1.2)
            elapsed = now - self._last_cold_launch_at
            if self._last_cold_launch_at > 0.0 and elapsed < float(min_gap_sec):
                return (False, max(0.25, float(min_gap_sec) - elapsed))
            self._last_cold_launch_at = now
            return (True, 0.0)

    def snapshot(self, *, cap: int = 4) -> dict:
        with self._lock:
            quotas = self._compute_quotas_locked(cap)
            return {
                "cap": int(cap),
                "modules": [dict(v) for v in quotas.values()],
                "manual_quotas": dict(self._manual_quotas),
            }

    def clear_all(self) -> None:
        with self._lock:
            self._modules.clear()
            self._manual_quotas.clear()
            self._last_cold_launch_at = 0.0


_SINGLETON_LOCK = threading.Lock()
_GLOBAL_GUARD: ProfileInstanceGuard | None = None
_GLOBAL_COORDINATOR: GlobalBrowserCoordinator | None = None


def get_profile_instance_guard() -> ProfileInstanceGuard:
    global _GLOBAL_GUARD
    with _SINGLETON_LOCK:
        if _GLOBAL_GUARD is None:
            _GLOBAL_GUARD = ProfileInstanceGuard()
        return _GLOBAL_GUARD


def get_browser_coordinator() -> GlobalBrowserCoordinator:
    global _GLOBAL_COORDINATOR
    with _SINGLETON_LOCK:
        if _GLOBAL_COORDINATOR is None:
            _GLOBAL_COORDINATOR = GlobalBrowserCoordinator()
        return _GLOBAL_COORDINATOR
