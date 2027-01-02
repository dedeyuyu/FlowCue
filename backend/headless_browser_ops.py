# -*- coding: utf-8 -*-
"""
Headless (Zero-PyQt6) Browser Profile Launch, Close & Window Locate Operations for FlowCue v3.0.
100% compatible with `models/browser_manager_model.py` and `services/browser_closer.py`.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from models.browser_manager_model import (
    DEFAULT_COLAB_URL,
    DEFAULT_DOLA_URL,
    DEFAULT_FLOW_URL,
    DEFAULT_GEMINI_URL,
    DEFAULT_GPT_URL,
    DEFAULT_MUSE_URL,
    DEFAULT_PIXVERSE_URL,
    DEFAULT_RUNNINGHUB_URL,
    DEFAULT_VIDS_URL,
    attach_launch_profile_tag,
    is_allowed_browser_launch_url,
)
from services import browser_closer

_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

PLATFORM_URL_FIELDS: dict[str, tuple[str, str]] = {
    "flow": ("flow_url", DEFAULT_FLOW_URL),
    "vids": ("vids_url", DEFAULT_VIDS_URL),
    "gpt": ("gpt_url", DEFAULT_GPT_URL),
    "chatgpt": ("gpt_url", DEFAULT_GPT_URL),
    "muse": ("muse_url", DEFAULT_MUSE_URL),
    "dola": ("dola_url", DEFAULT_DOLA_URL),
    "pixverse": ("pixverse_url", DEFAULT_PIXVERSE_URL),
    "runninghub": ("runninghub_url", DEFAULT_RUNNINGHUB_URL),
    "colab": ("colab_url", DEFAULT_COLAB_URL),
    "gemini": ("gemini_url", DEFAULT_GEMINI_URL),
}


def resolve_target_url_for_profile(profile: dict[str, Any], target: str, custom_url: str = "") -> str:
    t = str(target or "flow").strip().lower()
    if t == "custom" and custom_url.strip():
        return custom_url.strip()
    field, default_url = PLATFORM_URL_FIELDS.get(t, ("flow_url", DEFAULT_FLOW_URL))
    saved = str(profile.get(field) or "").strip()
    return saved or default_url


_BLOCKED_BROWSER_EXE_NAMES = frozenset({
    "cmd.exe", "powershell.exe", "pwsh.exe", "wscript.exe", "cscript.exe",
    "mshta.exe", "rundll32.exe", "regsvr32.exe", "certutil.exe", "bitsadmin.exe",
    "python.exe", "pythonw.exe", "node.exe", "bash.exe", "sh.exe", "wsl.exe",
    "conhost.exe", "explorer.exe", "cmd", "powershell", "pwsh", "bash", "sh",
    "python", "python3", "node",
})


def validate_browser_exe_path(exe_path: str, *, require_exists: bool = True) -> str:
    """Validates a configured browser executable path against UNC, LOLBins, interpreters, and non-exe targets."""
    raw = str(exe_path or "").strip().strip('"')
    if not raw:
        raise ValueError("浏览器可执行文件路径不能为空")
    if any(ord(ch) < 32 for ch in raw):
        raise ValueError(f"安全拦截：路径包含非法控制字符: {raw}")
    if raw.startswith(("\\\\", "//")):
        raise ValueError(f"安全拦截：禁止使用 UNC 网络路径作为浏览器程序: {raw}")
    if not os.path.isabs(raw):
        raise ValueError(f"安全拦截：浏览器路径必须为绝对路径: {raw}")
    name = os.path.basename(raw).lower()
    if name in _BLOCKED_BROWSER_EXE_NAMES:
        raise ValueError(f"安全拦截：禁止将系统命令或脚本解释器作为浏览器程序: {name}")
    if sys.platform == "win32" and not name.endswith(".exe"):
        raise ValueError(f"安全拦截：Windows 下浏览器可执行文件必须为 .exe: {name}")
    if require_exists:
        if not os.path.isfile(raw):
            raise ValueError(f"浏览器可执行文件不存在: {raw}")
        return str(Path(raw).resolve())
    return os.path.normpath(raw)


def build_headless_launch_cmd(
    profile: dict[str, Any],
    target_url: str,
    *,
    attach_profile_tag: bool = True,
    window_rect: tuple[int, int, int, int] | None = None,
) -> list[str]:
    exe = validate_browser_exe_path(str(profile.get("exe_path") or ""))
    url = str(target_url or "").strip()
    if not url or not is_allowed_browser_launch_url(url):
        raise ValueError(f"安全拦截：不允许的启动 URL: {url}")
    if attach_profile_tag and profile.get("id"):
        url = attach_launch_profile_tag(url, str(profile["id"]))

    cmd = [exe]
    udir = str(profile.get("user_data_dir") or "").strip()
    pdir = str(profile.get("profile_dir") or "").strip()
    if udir:
        cmd.append(f"--user-data-dir={udir}")
    if pdir:
        cmd.append(f"--profile-directory={pdir}")
    cmd.append("--no-first-run")
    cmd.append("--no-default-browser-check")
    cmd.append("--new-window")
    if (
        isinstance(window_rect, (tuple, list))
        and len(window_rect) == 4
        and int(window_rect[2]) > 0
        and int(window_rect[3]) > 0
    ):
        wx, wy, ww, wh = (int(window_rect[0]), int(window_rect[1]), int(window_rect[2]), int(window_rect[3]))
        cmd.append(f"--window-position={wx},{wy}")
        cmd.append(f"--window-size={ww},{wh}")
    cmd.append(url)
    return cmd


def launch_profile_sync(
    profile: dict[str, Any],
    target: str = "flow",
    *,
    custom_url: str = "",
    attach_profile_tag: bool = True,
    use_dock: bool = True,
) -> tuple[bool, str, str]:
    """Launches a single Chromium profile cleanly (docked into global 4/8 fixed slot when enabled). Returns (ok, url_used, err)."""
    try:
        url = resolve_target_url_for_profile(profile, target, custom_url=custom_url)
        window_rect = None
        if use_dock:
            try:
                from services.browser_dock_manager import get_browser_dock_manager

                dock = get_browser_dock_manager()
                if dock is not None and dock.enabled:
                    _slot_idx, window_rect = dock.acquire_slot(
                        str(profile.get("id") or ""),
                        platform=str(target or ""),
                        instance_id=str(profile.get("instance_id") or ""),
                    )
            except Exception:
                window_rect = None
        cmd = build_headless_launch_cmd(
            profile,
            url,
            attach_profile_tag=attach_profile_tag,
            window_rect=window_rect,
        )
        subprocess.Popen(cmd, cwd=str(Path(cmd[0]).parent))
        return True, url, ""
    except Exception as exc:
        return False, "", str(exc)


async def launch_profiles_batch(
    profiles: list[dict[str, Any]],
    target: str = "flow",
    *,
    custom_url: str = "",
    stagger_sec: float = 0.65,
) -> dict[str, Any]:
    launched = 0
    failed: list[str] = []
    for idx, prof in enumerate(profiles):
        ok, _url, err = await asyncio.to_thread(launch_profile_sync, prof, target, custom_url=custom_url)
        if ok:
            launched += 1
        else:
            failed.append(f"{prof.get('display_name') or prof.get('id')}: {err}")
        if idx + 1 < len(profiles) and stagger_sec > 0:
            await asyncio.sleep(stagger_sec)
    return {"launched": launched, "failed": failed}


def close_profile_os_sync(profile: dict[str, Any], client_info: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Best-effort Win32 WM_CLOSE for a specific browser profile (never kills unrelated profiles)."""
    try:
        iid = str((client_info or {}).get("instance_id") or profile.get("instance_id") or "").strip()
        if iid and hasattr(browser_closer, "find_windows_by_title_token") and hasattr(browser_closer, "close_windows_by_hwnds"):
            wins = browser_closer.find_windows_by_title_token(f"[{iid}")
            if wins:
                closed = browser_closer.close_windows_by_hwnds(wins)
                if closed:
                    return True, f"已按窗口徽标 [{iid}] 关闭 ({closed})"
        email = str((client_info or {}).get("email") or profile.get("email") or "").strip()
        if hasattr(browser_closer, "close_windows_for_profile"):
            closed = browser_closer.close_windows_for_profile(
                profile_dir=str(profile.get("profile_dir") or ""),
                user_data_dir=str(profile.get("user_data_dir") or ""),
                email=email,
                instance_id=iid,
                remark=str(profile.get("notes") or profile.get("display_name") or ""),
            )
            if closed:
                return True, f"已按分身精确关闭 ({closed})"
        if email and hasattr(browser_closer, "find_windows_for_email") and hasattr(browser_closer, "close_windows_by_hwnds"):
            hwnds, _, _ = browser_closer.find_windows_for_email(email)
            if hwnds:
                closed = browser_closer.close_windows_by_hwnds(hwnds)
                if closed:
                    return True, f"已按账号窗口 ({email}) 关闭 ({closed})"
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            pid = str(profile.get("id") or "").strip()
            if pid:
                from services.browser_dock_manager import get_browser_dock_manager

                dock = get_browser_dock_manager()
                slot = dock.get_slot_for_profile(pid)
                if slot is not None and not slot.get("reopening") and not str(slot.get("owner_id") or "").startswith("wave_"):
                    dock.release_slot_by_profile(pid)
        except Exception:
            pass
    return False, "未找到运行中的目标浏览器窗口"


def snap_client_window_sync(
    client_info: dict[str, Any],
    rect: tuple[int, int, int, int],
    *,
    slot_index: int | None = None,
    raise_no_activate: bool = True,
) -> bool:
    """无置顶贴合在线浏览器窗口到指定工位矩形 (x, y, w, h)，绝不抢占用户焦点。"""
    if not client_info or not rect or len(rect) != 4:
        return False
    try:
        hwnd = None
        iid = str(client_info.get("instance_id") or "").strip()
        if iid and hasattr(browser_closer, "find_windows_by_title_token"):
            wins = browser_closer.find_windows_by_title_token(f"[{iid}")
            if wins:
                hwnd = wins[0]
        if hwnd is None:
            pdir = str(client_info.get("profile_dir") or "").strip()
            udir = str(client_info.get("user_data_dir") or "").strip()
            if pdir and hasattr(browser_closer, "find_windows_by_profile_dir"):
                wins = browser_closer.find_windows_by_profile_dir(pdir, udir)
                if len(wins) == 1:
                    hwnd = wins[0]
        if hwnd is None and client_info.get("browser_pid") and hasattr(browser_closer, "find_windows_by_pid"):
            wins = browser_closer.find_windows_by_pid(client_info.get("browser_pid"))
            if len(wins) == 1:
                hwnd = wins[0]
        if hwnd is None:
            email = str(client_info.get("email") or "").strip()
            if email and hasattr(browser_closer, "find_windows_for_email"):
                hwnds, _, _ = browser_closer.find_windows_for_email(email)
                if hwnds:
                    hwnd = hwnds[0]
        if hwnd is not None and hasattr(browser_closer, "snap_window_to_rect"):
            if slot_index is not None:
                try:
                    from services.browser_dock_manager import get_browser_dock_manager

                    get_browser_dock_manager().update_hwnd(slot_index, int(hwnd))
                except Exception:
                    pass
            return bool(
                browser_closer.snap_window_to_rect(
                    hwnd,
                    int(rect[0]),
                    int(rect[1]),
                    int(rect[2]),
                    int(rect[3]),
                    raise_no_activate=raise_no_activate,
                )
            )
    except Exception:
        pass
    return False


def focus_client_window_sync(client_info: dict[str, Any], flash: bool = True) -> bool:
    try:
        iid = str(client_info.get("instance_id") or "").strip()
        if iid and hasattr(browser_closer, "find_windows_by_title_token"):
            wins = browser_closer.find_windows_by_title_token(f"[{iid}")
            if wins and hasattr(browser_closer, "bring_window_to_front"):
                browser_closer.bring_window_to_front(wins[0], flash=flash)
                return True
        email = str(client_info.get("email") or "").strip()
        if email and hasattr(browser_closer, "find_windows_for_email"):
            hwnds, _, _ = browser_closer.find_windows_for_email(email)
            if hwnds and hasattr(browser_closer, "bring_window_to_front"):
                browser_closer.bring_window_to_front(hwnds[0], flash=flash)
                return True
    except Exception:
        pass
    return False
