# -*- coding: utf-8 -*-
"""
🪟 全局固定工位浏览器槽位管理器 (Browser Dock Slot Manager)

核心设计（全软件所有自动化生成统一生效）：
1. 默认模式 `right_4`（右半屏 4 宫格）：
   - 屏幕可用工作区左半屏 100% 留空给用户办公；
   - 右半屏均匀切为 2×2 四个互不重叠工位（工位 1~4）；
   - 全软件跨模块共享硬上限 = 4，超出自动排队等待任一窗口关闭后补入原空位。
2. 挂机模式 `full_8`（全屏 8 宫格）：
   - 工位 1~4 与 `right_4` 坐标完全一致（右半屏 2×2），切模式绝不跳窗；
   - 工位 5~8 位于左半屏 2×2，全软件共享硬上限 = 8，超出自动排队。
3. 严禁置顶（NO HWND_TOPMOST）：所有工位窗口绝不设 TOPMOST，用户随时可覆盖操作。
4. 默认网页独立缩放 50%（per-tab zoom，可调 30%~100%），不污染日常手动浏览。
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Callable

logger = logging.getLogger(__name__)

DOCK_MODE_RIGHT_4 = "right_4"
DOCK_MODE_LEFT_4 = "left_4"
DOCK_MODE_RIGHT_6 = "right_6"
DOCK_MODE_LEFT_6 = "left_6"
DOCK_MODE_RIGHT_8 = "right_8"
DOCK_MODE_LEFT_8 = "left_8"
DOCK_MODE_FULL_8 = "full_8"
DOCK_MODE_FULL_12 = "full_12"
DOCK_MODE_FULL_16 = "full_16"

# 统一 9 种固定工位模式规格表：
# - region: "right" | "left" | "full"
# - half_cols / rows: 每个半屏内部的列×行数（full 模式自动先排右半屏、再排左半屏，确保 full_8[:4]==right_4, full_12[:6]==right_6, full_16[:8]==right_8）
DOCK_MODE_SPECS: dict[str, dict] = {
    DOCK_MODE_RIGHT_4: {
        "key": DOCK_MODE_RIGHT_4,
        "label": "右半屏 4 宫格",
        "short_label": "右4格",
        "desc": "右半屏 2×2 · 左半屏留空",
        "region": "right",
        "half_cols": 2,
        "rows": 2,
        "max_slots": 4,
    },
    DOCK_MODE_LEFT_4: {
        "key": DOCK_MODE_LEFT_4,
        "label": "左半屏 4 宫格",
        "short_label": "左4格",
        "desc": "左半屏 2×2 · 右半屏留空",
        "region": "left",
        "half_cols": 2,
        "rows": 2,
        "max_slots": 4,
    },
    DOCK_MODE_RIGHT_6: {
        "key": DOCK_MODE_RIGHT_6,
        "label": "右半屏 6 宫格",
        "short_label": "右6格",
        "desc": "右半屏 2×3 · 左半屏留空",
        "region": "right",
        "half_cols": 2,
        "rows": 3,
        "max_slots": 6,
    },
    DOCK_MODE_LEFT_6: {
        "key": DOCK_MODE_LEFT_6,
        "label": "左半屏 6 宫格",
        "short_label": "左6格",
        "desc": "左半屏 2×3 · 右半屏留空",
        "region": "left",
        "half_cols": 2,
        "rows": 3,
        "max_slots": 6,
    },
    DOCK_MODE_RIGHT_8: {
        "key": DOCK_MODE_RIGHT_8,
        "label": "右半屏 8 宫格",
        "short_label": "右8格",
        "desc": "右半屏 2×4 · 左半屏留空",
        "region": "right",
        "half_cols": 2,
        "rows": 4,
        "max_slots": 8,
    },
    DOCK_MODE_LEFT_8: {
        "key": DOCK_MODE_LEFT_8,
        "label": "左半屏 8 宫格",
        "short_label": "左8格",
        "desc": "左半屏 2×4 · 右半屏留空",
        "region": "left",
        "half_cols": 2,
        "rows": 4,
        "max_slots": 8,
    },
    DOCK_MODE_FULL_8: {
        "key": DOCK_MODE_FULL_8,
        "label": "全屏 8 宫格",
        "short_label": "全8格",
        "desc": "全屏 4×2 · 左右全用",
        "region": "full",
        "half_cols": 2,
        "rows": 2,
        "max_slots": 8,
    },
    DOCK_MODE_FULL_12: {
        "key": DOCK_MODE_FULL_12,
        "label": "全屏 12 宫格",
        "short_label": "全12格",
        "desc": "全屏 4×3 · 左右全用",
        "region": "full",
        "half_cols": 2,
        "rows": 3,
        "max_slots": 12,
    },
    DOCK_MODE_FULL_16: {
        "key": DOCK_MODE_FULL_16,
        "label": "全屏 16 宫格",
        "short_label": "全16格",
        "desc": "全屏 4×4 · 左右全用",
        "region": "full",
        "half_cols": 2,
        "rows": 4,
        "max_slots": 16,
    },
}

_MODE_ALIASES: dict[str, str] = {
    "right_4": DOCK_MODE_RIGHT_4, "right4": DOCK_MODE_RIGHT_4, "r4": DOCK_MODE_RIGHT_4, "4": DOCK_MODE_RIGHT_4,
    "left_4": DOCK_MODE_LEFT_4, "left4": DOCK_MODE_LEFT_4, "l4": DOCK_MODE_LEFT_4,
    "right_6": DOCK_MODE_RIGHT_6, "right6": DOCK_MODE_RIGHT_6, "r6": DOCK_MODE_RIGHT_6,
    "left_6": DOCK_MODE_LEFT_6, "left6": DOCK_MODE_LEFT_6, "l6": DOCK_MODE_LEFT_6,
    "right_8": DOCK_MODE_RIGHT_8, "right8": DOCK_MODE_RIGHT_8, "r8": DOCK_MODE_RIGHT_8,
    "left_8": DOCK_MODE_LEFT_8, "left8": DOCK_MODE_LEFT_8, "l8": DOCK_MODE_LEFT_8,
    "full_8": DOCK_MODE_FULL_8, "full8": DOCK_MODE_FULL_8, "8": DOCK_MODE_FULL_8, "8_grid": DOCK_MODE_FULL_8,
    "full_12": DOCK_MODE_FULL_12, "full12": DOCK_MODE_FULL_12, "12": DOCK_MODE_FULL_12, "12_grid": DOCK_MODE_FULL_12,
    "full_16": DOCK_MODE_FULL_16, "full16": DOCK_MODE_FULL_16, "16": DOCK_MODE_FULL_16, "16_grid": DOCK_MODE_FULL_16,
}

DEFAULT_DOCK_ENABLED = True
DEFAULT_DOCK_MODE = DOCK_MODE_RIGHT_4
DEFAULT_DOCK_ZOOM_PCT = 50
MIN_DOCK_ZOOM_PCT = 30
MAX_DOCK_ZOOM_PCT = 100


def list_dock_modes() -> list[dict]:
    """按顺序返回全部 9 种固定工位模式规格字典列表。"""
    return [dict(spec) for spec in DOCK_MODE_SPECS.values()]


def get_dock_mode_spec(mode: str | None) -> dict:
    return dict(DOCK_MODE_SPECS[BrowserDockSlotManager.normalize_mode(mode)])


def get_dock_mode_max_slots(mode: str | None) -> int:
    return int(DOCK_MODE_SPECS[BrowserDockSlotManager.normalize_mode(mode)]["max_slots"])


def get_dock_mode_label(mode: str | None) -> str:
    return str(DOCK_MODE_SPECS[BrowserDockSlotManager.normalize_mode(mode)]["label"])


def get_dock_mode_short_label(mode: str | None) -> str:
    return str(DOCK_MODE_SPECS[BrowserDockSlotManager.normalize_mode(mode)]["short_label"])


def _split_grid_exact(x0: int, y0: int, x1: int, y1: int, cols: int, rows: int) -> list[tuple[int, int, int, int]]:
    """按整除边界将矩形 [x0, x1) × [y0, y1) 无重叠、无缝隙切分为 rows × cols 个子矩形。"""
    c = max(1, int(cols))
    r = max(1, int(rows))
    xs = [x0 + ((x1 - x0) * i) // c for i in range(c + 1)]
    ys = [y0 + ((y1 - y0) * j) // r for j in range(r + 1)]
    out: list[tuple[int, int, int, int]] = []
    for row in range(r):
        for col in range(c):
            out.append((xs[col], ys[row], xs[col + 1] - xs[col], ys[row + 1] - ys[row]))
    return out


class _SimpleSignal:
    """无 PyQt6 环境下（如 v3 headless 后端）的轻量信号兼容实现。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._callbacks: list[Callable[[], None]] = []

    def connect(self, fn: Callable[[], None]) -> None:
        if not callable(fn):
            return
        with self._lock:
            if fn not in self._callbacks:
                self._callbacks.append(fn)

    def disconnect(self, fn: Callable[[], None]) -> None:
        with self._lock:
            try:
                self._callbacks.remove(fn)
            except ValueError:
                pass

    def emit(self) -> None:
        with self._lock:
            cbs = list(self._callbacks)
        for cb in cbs:
            try:
                cb()
            except Exception:
                pass


try:
    from PyQt6.QtCore import QObject, pyqtSignal

    _QT_AVAILABLE = True
except Exception:
    QObject = object  # type: ignore[assignment,misc]
    pyqtSignal = None  # type: ignore[assignment]
    _QT_AVAILABLE = False


def compute_dock_slot_rects(
    mode: str = DOCK_MODE_RIGHT_4,
    work_area: tuple[int, int, int, int] | None = None,
) -> list[tuple[int, int, int, int]]:
    """
    根据工作区矩形 (left, top, right, bottom) 计算固定工位矩形列表 [(x, y, w, h), ...]。
    支持全部 9 种模式：right_4/left_4/right_6/left_6/right_8/left_8/full_8/full_12/full_16。
    - full_* 模式下先排右半屏、再排左半屏，保证：
      full_8[:4] == right_4, full_12[:6] == right_6, full_16[:8] == right_8（切模式不跳窗）。
    - 全程使用整除边界切分，任意奇数分辨率均零重叠、零缝隙、面积 100% 精确覆盖。
    """
    if work_area is None:
        try:
            from services.browser_closer import get_work_area_rect

            work_area = get_work_area_rect()
        except Exception:
            work_area = (0, 0, 1920, 1040)

    L, T, R, B = (int(work_area[0]), int(work_area[1]), int(work_area[2]), int(work_area[3]))
    W = max(640, R - L)
    H = max(480, B - T)
    R_eff = L + W
    B_eff = T + H
    mid_x = L + W // 2

    spec = DOCK_MODE_SPECS[BrowserDockSlotManager.normalize_mode(mode)]
    region = spec["region"]
    half_cols = int(spec["half_cols"])
    rows = int(spec["rows"])

    rects: list[tuple[int, int, int, int]] = []
    if region == "right":
        rects.extend(_split_grid_exact(mid_x, T, R_eff, B_eff, half_cols, rows))
    elif region == "left":
        rects.extend(_split_grid_exact(L, T, mid_x, B_eff, half_cols, rows))
    else:
        rects.extend(_split_grid_exact(mid_x, T, R_eff, B_eff, half_cols, rows))
        rects.extend(_split_grid_exact(L, T, mid_x, B_eff, half_cols, rows))
    return rects


def compute_dock_slot_rects_dip(
    mode: str = DOCK_MODE_RIGHT_4,
    work_area: tuple[int, int, int, int] | None = None,
    dpi_scale: float | None = None,
) -> list[tuple[int, int, int, int]]:
    """
    计算浏览器扩展 `chrome.windows.update` / Chromium `--window-position` 所需的 DIP 逻辑像素矩形列表。
    先将工作区按 DPI 缩放因子换算为 DIP 逻辑矩形，再用同一整除切分算法确保 100%~200% 缩放下严丝合缝零重叠。
    """
    if work_area is None:
        try:
            from services.browser_closer import get_work_area_rect

            work_area = get_work_area_rect()
        except Exception:
            work_area = (0, 0, 1920, 1040)
    scale = dpi_scale
    if scale is None:
        try:
            from services.browser_closer import get_primary_monitor_dpi_scale

            scale = get_primary_monitor_dpi_scale()
        except Exception:
            scale = 1.0
    try:
        eff_scale = max(0.75, min(4.0, float(scale or 1.0)))
    except (TypeError, ValueError):
        eff_scale = 1.0
    L, T, R, B = (
        int(round(int(work_area[0]) / eff_scale)),
        int(round(int(work_area[1]) / eff_scale)),
        int(round(int(work_area[2]) / eff_scale)),
        int(round(int(work_area[3]) / eff_scale)),
    )
    return compute_dock_slot_rects(mode, work_area=(L, T, R, B))


class BrowserDockSlotManager(QObject):
    """全软件共享的浏览器固定工位与并发上限管理器（线程安全单例）。"""

    if _QT_AVAILABLE:
        slots_changed = pyqtSignal()

    def __init__(self, parent=None) -> None:
        if _QT_AVAILABLE:
            super().__init__(parent)
        else:
            self.slots_changed = _SimpleSignal()  # type: ignore[assignment]
        self._lock = threading.RLock()
        self._enabled: bool = DEFAULT_DOCK_ENABLED
        self._mode: str = DEFAULT_DOCK_MODE
        self._zoom_pct: int = DEFAULT_DOCK_ZOOM_PCT
        # slot_index -> slot dict
        self._slots: dict[int, dict] = {}
        # 正在排队等待工位的调度器 owner_id 集合（用于跨模块公平让位，杜绝单模块 0ms 同步回抢饿死兄弟模块）
        self._waiters: set[str] = set()

    @staticmethod
    def normalize_mode(raw: str | None) -> str:
        val = str(raw or "").strip().lower()
        return _MODE_ALIASES.get(val, DOCK_MODE_RIGHT_4)

    @staticmethod
    def clamp_zoom_pct(raw) -> int:
        try:
            v = int(round(float(raw)))
        except (TypeError, ValueError):
            return DEFAULT_DOCK_ZOOM_PCT
        return max(MIN_DOCK_ZOOM_PCT, min(MAX_DOCK_ZOOM_PCT, v))

    @property
    def enabled(self) -> bool:
        with self._lock:
            return bool(self._enabled)

    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    @property
    def zoom_pct(self) -> int:
        with self._lock:
            return int(self._zoom_pct)

    @property
    def zoom_factor(self) -> float:
        with self._lock:
            return round(self._zoom_pct / 100.0, 2)

    @property
    def max_slots(self) -> int:
        with self._lock:
            return int(DOCK_MODE_SPECS[self._mode]["max_slots"])

    def _emit_changed(self) -> None:
        try:
            self.slots_changed.emit()
        except Exception:
            pass

    def configure(
        self,
        *,
        enabled: bool | None = None,
        mode: str | None = None,
        zoom_pct: int | None = None,
    ) -> bool:
        changed = False
        with self._lock:
            if enabled is not None:
                new_en = bool(enabled)
                if new_en != self._enabled:
                    self._enabled = new_en
                    changed = True
            if mode is not None:
                new_mode = self.normalize_mode(mode)
                if new_mode != self._mode:
                    self._mode = new_mode
                    changed = True
                    new_cap = int(DOCK_MODE_SPECS[self._mode]["max_slots"])
                    for idx in list(self._slots.keys()):
                        entry = self._slots[idx]
                        if idx >= new_cap and not str(entry.get("owner_id") or "").startswith("wave_"):
                            self._slots.pop(idx, None)
                            changed = True
            if zoom_pct is not None:
                new_zoom = self.clamp_zoom_pct(zoom_pct)
                if new_zoom != self._zoom_pct:
                    self._zoom_pct = new_zoom
                    changed = True
        if changed:
            self._emit_changed()
        return changed

    def sync_from_config(self, config_manager) -> bool:
        if config_manager is None:
            return False
        en = getattr(config_manager, "browser_dock_enabled", DEFAULT_DOCK_ENABLED)
        mode = getattr(config_manager, "browser_dock_mode", DEFAULT_DOCK_MODE)
        zoom = getattr(config_manager, "browser_dock_zoom_pct", DEFAULT_DOCK_ZOOM_PCT)
        return self.configure(enabled=bool(en), mode=str(mode or DEFAULT_DOCK_MODE), zoom_pct=zoom)

    def get_slot_rect(
        self,
        slot_index: int,
        work_area: tuple[int, int, int, int] | None = None,
    ) -> tuple[int, int, int, int]:
        idx = max(0, int(slot_index))
        cur_mode = self.mode
        cur_cap = int(DOCK_MODE_SPECS[cur_mode]["max_slots"])
        mode_for_rect = cur_mode
        if idx >= cur_cap:
            mode_for_rect = DOCK_MODE_FULL_16 if idx >= 12 else (DOCK_MODE_FULL_12 if idx >= 8 else DOCK_MODE_FULL_8)
        rects = compute_dock_slot_rects(mode_for_rect, work_area=work_area)
        if idx < len(rects):
            return rects[idx]
        return rects[idx % len(rects)]

    def get_slot_rect_dip(
        self,
        slot_index: int,
        work_area: tuple[int, int, int, int] | None = None,
        dpi_scale: float | None = None,
    ) -> tuple[int, int, int, int]:
        idx = max(0, int(slot_index))
        cur_mode = self.mode
        cur_cap = int(DOCK_MODE_SPECS[cur_mode]["max_slots"])
        mode_for_rect = cur_mode
        if idx >= cur_cap:
            mode_for_rect = DOCK_MODE_FULL_16 if idx >= 12 else (DOCK_MODE_FULL_12 if idx >= 8 else DOCK_MODE_FULL_8)
        rects = compute_dock_slot_rects_dip(mode_for_rect, work_area=work_area, dpi_scale=dpi_scale)
        if idx < len(rects):
            return rects[idx]
        return rects[idx % len(rects)]

    def _find_slot_locked(
        self,
        *,
        profile_id: str = "",
        client_id: str = "",
        instance_id: str = "",
    ) -> int | None:
        pid = str(profile_id or "").strip()
        cid = str(client_id or "").strip()
        iid = str(instance_id or "").strip()
        if pid:
            for idx, entry in self._slots.items():
                if entry.get("profile_id") == pid:
                    return idx
        if cid:
            for idx, entry in self._slots.items():
                if entry.get("client_id") == cid:
                    return idx
        if iid:
            for idx, entry in self._slots.items():
                if entry.get("instance_id") == iid:
                    return idx
        return None

    def has_unbound_wave_slot(self, platform: str = "") -> bool:
        """检查当前是否存在尚未绑定 client_id 的波次预留工位，防止早期 online 事件抢占重复孤儿槽。"""
        plat = str(platform or "").strip().lower()
        with self._lock:
            self._prune_expired_disconnected_locked()
            for entry in self._slots.values():
                if not str(entry.get("owner_id") or "").startswith("wave_"):
                    continue
                if str(entry.get("client_id") or "").strip():
                    continue
                e_plat = str(entry.get("platform") or "").strip().lower()
                if not plat or not e_plat or e_plat == plat:
                    return True
            return False

    def describe_usage(self) -> str:
        """返回当前工位按平台/来源聚合的简短占用说明（用于日志与弹窗提示）。"""
        label_map = {
            "flow": "Flow",
            "chatgpt": "GPT",
            "gpt": "GPT",
            "runninghub": "RH",
            "muse": "Muse",
            "dola": "Dola",
            "seedance": "Dola",
            "pixverse": "PixVerse",
            "vids": "Vids",
            "gemini": "Gemini",
            "gemini_music": "Gemini",
            "colab": "Colab",
            "colab_h3": "Colab",
        }
        with self._lock:
            self._prune_expired_disconnected_locked()
            cap = int(DOCK_MODE_SPECS[self._mode]["max_slots"])
            in_range_slots = [entry for idx, entry in self._slots.items() if 0 <= idx < cap]
            if not in_range_slots:
                return "空闲"
            counts: dict[str, int] = {}
            for entry in in_range_slots:
                plat = str(entry.get("platform") or "").strip().lower()
                lbl = label_map.get(plat, plat.upper() if plat else "其他")
                counts[lbl] = counts.get(lbl, 0) + 1
            return "、".join(f"{k}×{v}" for k, v in counts.items())

    def register_waiter(self, owner_id: str) -> None:
        oid = str(owner_id or "").strip()
        if not oid:
            return
        with self._lock:
            self._waiters.add(oid)

    def unregister_waiter(self, owner_id: str) -> None:
        oid = str(owner_id or "").strip()
        if not oid:
            return
        with self._lock:
            self._waiters.discard(oid)

    def has_other_waiters(self, owner_id: str = "") -> bool:
        oid = str(owner_id or "").strip()
        with self._lock:
            return any(w != oid for w in self._waiters)

    def prune_stale_non_wave_slots(self, online_client_ids: set[str] | list[str] | tuple[str, ...]) -> int:
        """根据 plugin_server 当前真实在线的 client_id 集合，回收已掉线/僵尸的非波次工位，防止幽灵槽位卡死跨模块并发。"""
        online_set = {str(x or "").strip() for x in (online_client_ids or ()) if str(x or "").strip()}
        now_wall = time.time()
        removed = 0
        with self._lock:
            self._prune_expired_disconnected_locked()
            for idx in list(self._slots.keys()):
                entry = self._slots[idx]
                if entry.get("reopening"):
                    continue
                if str(entry.get("owner_id") or "").startswith("wave_"):
                    continue
                cid = str(entry.get("client_id") or "").strip()
                if not cid:
                    continue
                if cid in online_set:
                    continue
                acq_at = float(entry.get("acquired_at") or 0.0)
                if acq_at <= 0.0 or (now_wall - acq_at) >= 3.0:
                    self._slots.pop(idx, None)
                    removed += 1
        if removed > 0:
            self._emit_changed()
        return removed

    def _prune_expired_disconnected_locked(self, now_mono: float | None = None) -> bool:
        if not self._slots:
            return False
        now = time.monotonic() if now_mono is None else now_mono
        skip_win32 = bool(os.environ.get("FLOWCUE_TEST_NO_WIN32_PRUNE"))
        removed = False
        bc = None
        for idx in list(self._slots.keys()):
            entry = self._slots[idx]
            disc_at = float(entry.get("disconnected_at") or 0.0)
            if disc_at <= 0.0:
                continue
            if entry.get("reopening"):
                continue
            if str(entry.get("owner_id") or "").startswith("wave_"):
                continue
            grace = float(entry.get("grace_sec") or 12.0)
            dead_hwnd = False
            hwnd = int(entry.get("hwnd") or 0)
            if hwnd and not skip_win32:
                try:
                    if bc is None:
                        from services import browser_closer as bc_mod

                        bc = bc_mod
                    dead_hwnd = not bc.window_exists(hwnd)
                except Exception:
                    dead_hwnd = False
            if dead_hwnd or (now - disc_at) >= grace:
                self._slots.pop(idx, None)
                removed = True
        return removed

    def available_slot_count(self, *, include_reclaimable_unowned: bool = False) -> int:
        changed = False
        with self._lock:
            if not self._enabled:
                return 999
            changed = self._prune_expired_disconnected_locked()
            cap = int(DOCK_MODE_SPECS[self._mode]["max_slots"])
            if include_reclaimable_unowned:
                used_in_range = sum(
                    1
                    for idx, e in self._slots.items()
                    if 0 <= idx < cap and str(e.get("owner_id") or "").strip()
                )
            else:
                used_in_range = sum(1 for idx in self._slots if 0 <= idx < cap)
            free = max(0, cap - used_in_range)
        if changed:
            self._emit_changed()
        return free

    def release_unowned_slots(self) -> int:
        """一键释放所有非托管（手动/未标记，owner_id 为空）的工位占用。"""
        removed = 0
        with self._lock:
            for idx in list(self._slots.keys()):
                if not str(self._slots[idx].get("owner_id") or "").strip():
                    self._slots.pop(idx, None)
                    removed += 1
        if removed > 0:
            self._emit_changed()
        return removed

    def acquire_slot(
        self,
        profile_id: str,
        *,
        owner_id: str = "",
        owner_label: str = "",
        profile_label: str = "",
        platform: str = "",
        client_id: str = "",
        instance_id: str = "",
        work_area: tuple[int, int, int, int] | None = None,
    ) -> tuple[int | None, tuple[int, int, int, int] | None]:
        pid = str(profile_id or "").strip()
        oid = str(owner_id or "").strip()
        olbl = str(owner_label or "").strip()
        plbl = str(profile_label or "").strip()
        plat = str(platform or "").strip().lower()
        cid = str(client_id or "").strip()
        iid = str(instance_id or "").strip()
        changed = False
        with self._lock:
            if not self._enabled:
                return (None, None)
            changed = self._prune_expired_disconnected_locked()
            existing = self._find_slot_locked(profile_id=pid, client_id=cid, instance_id=iid)
            if existing is not None:
                entry = self._slots[existing]
                cur_owner = str(entry.get("owner_id") or "").strip()
                # 严禁跨调度器抢占同一工位：若目标分身/客户端的槽位已归属其他活跃波次调度器，直接拒绝撞槽
                if oid and cur_owner and cur_owner != oid:
                    result = (None, None)
                else:
                    if pid and not entry.get("profile_id"):
                        entry["profile_id"] = pid
                    if oid and not cur_owner:
                        entry["owner_id"] = oid
                    if olbl:
                        entry["owner_label"] = olbl
                    if plbl:
                        entry["profile_label"] = plbl
                    if plat:
                        entry["platform"] = plat
                    if cid:
                        entry["client_id"] = cid
                    if iid:
                        entry["instance_id"] = iid
                    entry["reopening"] = False
                    entry["disconnected_at"] = 0.0
                    rect = self.get_slot_rect(existing, work_area=work_area)
                    result = (existing, rect)
            else:
                cap = int(DOCK_MODE_SPECS[self._mode]["max_slots"])
                free_idx = next((i for i in range(cap) if i not in self._slots), None)
                if free_idx is None and oid.startswith("wave_"):
                    unowned = [
                        (idx, e)
                        for idx, e in self._slots.items()
                        if 0 <= idx < cap and not str(e.get("owner_id") or "").strip()
                    ]
                    if unowned:
                        unowned.sort(
                            key=lambda pair: (
                                0 if float(pair[1].get("disconnected_at") or 0.0) > 0.0 else 1,
                                0 if not pair[1].get("layout_verified") else 1,
                                float(pair[1].get("acquired_at") or 0.0),
                                pair[0],
                            )
                        )
                        reclaim_idx = unowned[0][0]
                        self._slots.pop(reclaim_idx, None)
                        free_idx = reclaim_idx
                        changed = True
                if free_idx is None:
                    result = (None, None)
                else:
                    self._slots[free_idx] = {
                        "slot_index": free_idx,
                        "profile_id": pid,
                        "profile_label": plbl,
                        "client_id": cid,
                        "instance_id": iid,
                        "owner_id": oid,
                        "owner_label": olbl,
                        "platform": plat,
                        "hwnd": 0,
                        "window_id": 0,
                        "actual_zoom": None,
                        "bounds_ok": False,
                        "layout_verified": False,
                        "last_layout_sent_at": 0.0,
                        "last_ack_at": 0.0,
                        "acquired_at": time.time(),
                        "reopening": False,
                        "disconnected_at": 0.0,
                        "grace_sec": 12.0,
                    }
                    changed = True
                    rect = self.get_slot_rect(free_idx, work_area=work_area)
                    result = (free_idx, rect)
        if changed:
            self._emit_changed()
        return result

    def bind_client(
        self,
        client_id: str,
        *,
        profile_id: str = "",
        instance_id: str = "",
        platform: str = "",
        hwnd: int = 0,
        allow_assign: bool = True,
        work_area: tuple[int, int, int, int] | None = None,
    ) -> tuple[int | None, tuple[int, int, int, int] | None]:
        cid = str(client_id or "").strip()
        pid = str(profile_id or "").strip()
        iid = str(instance_id or "").strip()
        plat = str(platform or "").strip().lower()
        hwnd_i = int(hwnd or 0)
        changed = False
        with self._lock:
            changed = self._prune_expired_disconnected_locked()
            pid_slot = self._find_slot_locked(profile_id=pid) if pid else None
            cid_slot = self._find_slot_locked(client_id=cid) if cid else None
            iid_slot = self._find_slot_locked(instance_id=iid) if iid else None

            # 原子合并去重：若同一浏览器同时存在 wave 预留槽(pid_slot)与早期 online 孤儿槽(cid_slot/iid_slot)，
            # 立即将孤儿槽数据合并回预留槽并释放重复工位，根治“1个浏览器吞掉2个工位”！
            existing = pid_slot
            dup_slots: list[int] = []
            if existing is not None:
                for cand in (cid_slot, iid_slot):
                    if cand is not None and cand != existing and cand not in dup_slots:
                        dup_entry = self._slots.get(cand) or {}
                        # 仅合并无 owner 或同 owner 的孤儿槽，绝不误删其他独立波次槽
                        cur_owner = str(self._slots[existing].get("owner_id") or "")
                        dup_owner = str(dup_entry.get("owner_id") or "")
                        if not dup_owner or dup_owner == cur_owner:
                            dup_slots.append(cand)
            else:
                existing = cid_slot if cid_slot is not None else iid_slot

            if existing is not None:
                entry = self._slots[existing]
                for ds in dup_slots:
                    de = self._slots.pop(ds, None)
                    if isinstance(de, dict):
                        if not hwnd_i and int(de.get("hwnd") or 0):
                            hwnd_i = int(de["hwnd"])
                        if not iid and str(de.get("instance_id") or "").strip():
                            iid = str(de["instance_id"]).strip()
                        changed = True
                if cid:
                    entry["client_id"] = cid
                if pid and not entry.get("profile_id"):
                    entry["profile_id"] = pid
                if iid:
                    entry["instance_id"] = iid
                if plat:
                    entry["platform"] = plat
                if hwnd_i:
                    entry["hwnd"] = hwnd_i
                entry["reopening"] = False
                entry["disconnected_at"] = 0.0
                rect = self.get_slot_rect(existing, work_area=work_area)
                result = (existing, rect)
            else:
                result = None  # type: ignore[assignment]
        if result is not None:
            if changed:
                self._emit_changed()
            return result
        if changed:
            self._emit_changed()
        if allow_assign and self.enabled:
            slot_idx, rect = self.acquire_slot(
                pid or cid or iid,
                client_id=cid,
                instance_id=iid,
                platform=plat,
                work_area=work_area,
            )
            if slot_idx is not None and hwnd_i:
                self.update_hwnd(slot_idx, hwnd_i)
            return (slot_idx, rect)
        return (None, None)

    def update_hwnd(self, slot_index: int | None, hwnd: int) -> None:
        if slot_index is None or not hwnd:
            return
        with self._lock:
            entry = self._slots.get(int(slot_index))
            if entry is not None:
                entry["hwnd"] = int(hwnd)

    def mark_layout_sent(self, slot_index: int | None) -> None:
        if slot_index is None:
            return
        with self._lock:
            entry = self._slots.get(int(slot_index))
            if entry is not None:
                entry["last_layout_sent_at"] = time.monotonic()

    def update_slot_layout_ack(
        self,
        client_id: str = "",
        *,
        profile_id: str = "",
        slot_index: int | None = None,
        window_id: int = 0,
        actual_zoom: float | None = None,
        bounds_ok: bool | None = None,
        hwnd: int = 0,
    ) -> bool:
        """更新插件回传的实际缩放比例、窗口 ID 与落位校验状态；仅在关键展示字段变化时发信号。"""
        changed = False
        target_zoom = self.zoom_factor
        with self._lock:
            idx = slot_index if (slot_index is not None and int(slot_index) in self._slots) else self._find_slot_locked(
                profile_id=profile_id, client_id=client_id
            )
            if idx is None:
                return False
            entry = self._slots[int(idx)]
            prev_key = (
                int(entry.get("window_id") or 0),
                entry.get("actual_zoom"),
                bool(entry.get("bounds_ok", False)),
                bool(entry.get("layout_verified", False)),
            )
            if window_id:
                entry["window_id"] = int(window_id)
            if hwnd:
                entry["hwnd"] = int(hwnd)
            if actual_zoom is not None:
                try:
                    entry["actual_zoom"] = round(float(actual_zoom), 2)
                except (TypeError, ValueError):
                    pass
            if bounds_ok is not None:
                entry["bounds_ok"] = bool(bounds_ok)
            zoom_ok = (
                entry.get("actual_zoom") is not None
                and abs(float(entry["actual_zoom"]) - target_zoom) <= 0.025
            )
            entry["layout_verified"] = bool(zoom_ok and entry.get("bounds_ok", False))
            entry["last_ack_at"] = time.monotonic()
            new_key = (
                int(entry.get("window_id") or 0),
                entry.get("actual_zoom"),
                bool(entry.get("bounds_ok", False)),
                bool(entry.get("layout_verified", False)),
            )
            changed = (new_key != prev_key)
        if changed:
            self._emit_changed()
        return True

    def get_unverified_slots(self, *, stale_after_sec: float = 4.5) -> list[dict]:
        """返回已绑定在线 client_id 但尚未校验通过（分格偏差或缩放未达标）的工位列表。"""
        now_m = time.monotonic()
        target_zoom = self.zoom_factor
        out: list[dict] = []
        with self._lock:
            if not self._enabled:
                return []
            for entry in self._slots.values():
                cid = str(entry.get("client_id") or "").strip()
                if not cid or entry.get("reopening"):
                    continue
                if float(entry.get("disconnected_at") or 0.0) > 0.0:
                    continue
                last_sent = float(entry.get("last_layout_sent_at") or 0.0)
                if last_sent > 0.0 and (now_m - last_sent) < stale_after_sec:
                    continue
                az = entry.get("actual_zoom")
                zoom_ok = (az is not None and abs(float(az) - target_zoom) <= 0.025)
                if not entry.get("layout_verified") or not zoom_ok:
                    out.append(dict(entry))
        return out

    def get_slot_for_client(
        self,
        client_id: str = "",
        *,
        profile_id: str = "",
        instance_id: str = "",
    ) -> dict | None:
        with self._lock:
            idx = self._find_slot_locked(profile_id=profile_id, client_id=client_id, instance_id=instance_id)
            if idx is None:
                return None
            return dict(self._slots[idx])

    def get_slot_for_profile(self, profile_id: str) -> dict | None:
        pid = str(profile_id or "").strip()
        if not pid:
            return None
        with self._lock:
            idx = self._find_slot_locked(profile_id=pid)
            return dict(self._slots[idx]) if idx is not None else None

    def mark_reopening(self, profile_id: str = "", *, client_id: str = "") -> bool:
        with self._lock:
            idx = self._find_slot_locked(profile_id=profile_id, client_id=client_id)
            if idx is None:
                return False
            self._slots[idx]["reopening"] = True
            self._slots[idx]["disconnected_at"] = 0.0
            return True

    def is_reopening(self, profile_id: str = "", *, client_id: str = "") -> bool:
        with self._lock:
            idx = self._find_slot_locked(profile_id=profile_id, client_id=client_id)
            if idx is None:
                return False
            return bool(self._slots[idx].get("reopening"))

    def mark_client_disconnected(self, client_id: str, *, grace_sec: float = 12.0) -> bool:
        cid = str(client_id or "").strip()
        if not cid:
            return False
        removed = False
        with self._lock:
            idx = self._find_slot_locked(client_id=cid)
            if idx is None:
                return False
            entry = self._slots[idx]
            if entry.get("reopening") or str(entry.get("owner_id") or "").startswith("wave_"):
                return False
            entry["disconnected_at"] = time.monotonic()
            entry["grace_sec"] = max(0.0, float(grace_sec))
            removed = self._prune_expired_disconnected_locked()
        if removed:
            self._emit_changed()
        return removed

    def release_slot_by_profile(
        self,
        profile_id: str,
        *,
        owner_id: str = "",
        client_id: str = "",
        force: bool = False,
    ) -> bool:
        pid = str(profile_id or "").strip()
        oid = str(owner_id or "").strip()
        cid = str(client_id or "").strip()
        if not pid and not cid:
            return False
        removed = False
        with self._lock:
            if pid:
                idx = self._find_slot_locked(profile_id=pid)
                if idx is not None:
                    entry = self._slots[idx]
                    cur_owner = str(entry.get("owner_id") or "")
                    if force or not oid or not cur_owner or cur_owner == oid:
                        self._slots.pop(idx, None)
                        removed = True
            if cid:
                cidx = self._find_slot_locked(client_id=cid)
                if cidx is not None:
                    centry = self._slots[cidx]
                    cur_owner = str(centry.get("owner_id") or "")
                    if force or not cur_owner or (oid and cur_owner == oid):
                        self._slots.pop(cidx, None)
                        removed = True
        if removed:
            self._emit_changed()
        return removed

    def release_slot_by_client(self, client_id: str, *, force: bool = False) -> bool:
        cid = str(client_id or "").strip()
        if not cid:
            return False
        removed = False
        with self._lock:
            idx = self._find_slot_locked(client_id=cid)
            if idx is not None:
                entry = self._slots[idx]
                if force or not str(entry.get("owner_id") or "").startswith("wave_"):
                    self._slots.pop(idx, None)
                    removed = True
        if removed:
            self._emit_changed()
        return removed

    def release_owner(self, owner_id: str) -> int:
        oid = str(owner_id or "").strip()
        if not oid:
            return 0
        removed = 0
        with self._lock:
            self._waiters.discard(oid)
            for idx in list(self._slots.keys()):
                if str(self._slots[idx].get("owner_id") or "") == oid:
                    self._slots.pop(idx, None)
                    removed += 1
        if removed > 0:
            self._emit_changed()
        return removed

    def snapshot(self) -> dict:
        changed = False
        with self._lock:
            changed = self._prune_expired_disconnected_locked()
            cap = int(DOCK_MODE_SPECS[self._mode]["max_slots"])
            used = sum(1 for idx in self._slots if 0 <= idx < cap)
            snap = {
                "enabled": bool(self._enabled),
                "mode": self._mode,
                "max_slots": cap,
                "zoom_pct": int(self._zoom_pct),
                "zoom_factor": round(self._zoom_pct / 100.0, 2),
                "used_slots": used,
                "total_assigned": len(self._slots),
                "free_slots": max(0, cap - used) if self._enabled else 999,
                "slots": {idx: dict(v) for idx, v in sorted(self._slots.items())},
            }
        if changed:
            self._emit_changed()
        return snap

    def clear_all(self) -> None:
        had = False
        with self._lock:
            had = bool(self._slots)
            self._slots.clear()
            self._waiters.clear()
        if had:
            self._emit_changed()


_GLOBAL_DOCK_LOCK = threading.Lock()
_GLOBAL_DOCK_MANAGER: BrowserDockSlotManager | None = None


def get_browser_dock_manager() -> BrowserDockSlotManager:
    global _GLOBAL_DOCK_MANAGER
    with _GLOBAL_DOCK_LOCK:
        if _GLOBAL_DOCK_MANAGER is None:
            _GLOBAL_DOCK_MANAGER = BrowserDockSlotManager()
        return _GLOBAL_DOCK_MANAGER
