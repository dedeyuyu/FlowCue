# -*- coding: utf-8 -*-
"""
通过 Windows API 关闭指定 Chrome 账号（Profile）的浏览器窗口。

背景：多个 Chrome 用户（Profile）共用同一个 chrome.exe 进程，所以绝不能结束进程，
只能精确关闭属于该 Profile 的窗口。

定位方式（按优先级）：
1. 窗口标题形如 "Chrome_Profile 509_C:|Users|...|User Data"（多开工具设置的标题）
   → 解析出 Profile 目录与 User Data 路径 → 读取 Local State 得到该 Profile 登录的邮箱
   → 与插件上报的邮箱匹配。
2. 插件把唯一标记写进网页标题，若窗口标题包含该标记则直接定位（普通 Chrome 适用）。
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import time
import logging

logger = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)

WM_CLOSE = 0x0010

EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
user32.EnumWindows.argtypes = [EnumWindowsProc, wt.LPARAM]
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindow.argtypes = [wt.HWND]
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.IsIconic.argtypes = [wt.HWND]
user32.IsZoomed.argtypes = [wt.HWND]
user32.IsZoomed.restype = wt.BOOL
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetWindowRect.restype = wt.BOOL
user32.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT]
user32.SystemParametersInfoW.restype = wt.BOOL
user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = wt.LONG
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.BringWindowToTop.argtypes = [wt.HWND]
user32.keybd_event.argtypes = [wt.BYTE, wt.BYTE, wt.DWORD, ctypes.c_size_t]
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wt.HWND
user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
user32.AttachThreadInput.restype = wt.BOOL
user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
user32.SetWindowPos.restype = wt.BOOL
try:
    _dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    _dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
    _dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
except Exception:
    _dwmapi = None
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wt.DWORD

_PROFILE_TITLE_RE = re.compile(r"^(?:Chrome|Brave|Edge|Chromium)_(.+?)_([A-Za-z]:\|.*)$", re.IGNORECASE)
_local_state_cache = {}   # user_data_dir -> (loaded_at, {profile_dir: email})


def _enum_windows():
    """Returns list of (hwnd, pid, title) for all top-level windows."""
    result = []

    def cb(hwnd, _lparam):
        try:
            n = user32.GetWindowTextLengthW(hwnd)
            title = ""
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            result.append((hwnd, pid.value, title))
        except Exception:
            pass
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return result


def _class_name(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _profile_emails(user_data_dir):
    """Reads Chrome 'Local State' → {profile_dir: email(lower)} (cached by mtime_ns + size)."""
    path = os.path.join(user_data_dir, "Local State")
    try:
        st = os.stat(path)
        sig = (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        sig = None
    cached = _local_state_cache.get(user_data_dir)
    if cached and sig is not None and cached[0] == sig:
        return cached[1]
    mapping = {}
    if sig is not None:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            for pdir, info in (data.get("profile", {}).get("info_cache", {}) or {}).items():
                email = (info.get("user_name") or "").strip().lower()
                if email:
                    mapping[pdir] = email
        except Exception as e:
            logger.warning(f"读取 Chrome Local State 失败 ({user_data_dir}): {e}")
    _local_state_cache[user_data_dir] = (sig, mapping)
    return mapping


def list_profile_windows():
    """Returns list of dicts {hwnd, pid, profile_dir, user_data_dir, email} for windows titled 'Chrome_<Profile>_<UserData>'."""
    out = []
    for hwnd, pid, title in _enum_windows():
        m = _PROFILE_TITLE_RE.match(title or "")
        if not m or not user32.IsWindowVisible(hwnd):
            continue
        if not _class_name(hwnd).startswith("Chrome_WidgetWin"):
            continue
        profile_dir = m.group(1)
        user_data_dir = m.group(2).replace("|", "\\")
        email = _profile_emails(user_data_dir).get(profile_dir, "")
        out.append({"hwnd": hwnd, "pid": pid, "profile_dir": profile_dir,
                    "user_data_dir": user_data_dir, "email": email})
    return out


def _email_matches(reported, profile_email):
    """插件读取的邮箱可能把显示名拼在前面（如 'Video' + 'bgvideo001@gmail.com'），用结尾匹配。"""
    if not reported or not profile_email:
        return False
    r = reported.strip().lower()
    return r == profile_email or r.endswith(profile_email)


def find_windows_for_email(reported_email):
    """Returns (hwnds, profile_dir, profile_email) for the Chrome profile whose email best matches."""
    wins = list_profile_windows()
    best_email = ""
    for w in wins:
        if _email_matches(reported_email, w["email"]) and len(w["email"]) > len(best_email):
            best_email = w["email"]
    if not best_email:
        return [], None, None
    hits = [w for w in wins if w["email"] == best_email]
    return [w["hwnd"] for w in hits], hits[0]["profile_dir"], best_email


import threading
_title_token_hwnd_cache: dict[str, int] = {}
_title_token_cache_lock = threading.Lock()


def find_windows_by_title_token(token):
    """Windows whose title contains the token written by the plugin (with validated HWND cache)."""
    if not token:
        return []
    with _title_token_cache_lock:
        cached_h = _title_token_hwnd_cache.get(token)
    if cached_h:
        try:
            if user32.IsWindow(cached_h) and user32.IsWindowVisible(cached_h):
                n = user32.GetWindowTextLengthW(cached_h)
                if n > 0:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(cached_h, buf, n + 1)
                    if token in (buf.value or ""):
                        return [cached_h]
        except Exception:
            pass
        with _title_token_cache_lock:
            _title_token_hwnd_cache.pop(token, None)
    hits = [hwnd for hwnd, pid, title in _enum_windows() if token in (title or "")]
    if hits:
        with _title_token_cache_lock:
            if len(_title_token_hwnd_cache) > 512:
                _title_token_hwnd_cache.clear()
            _title_token_hwnd_cache[token] = hits[0]
    return hits


def close_window(hwnd):
    return bool(user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))


def window_exists(hwnd):
    return bool(user32.IsWindow(hwnd)) and bool(user32.IsWindowVisible(hwnd))


def get_work_area_rect() -> tuple[int, int, int, int]:
    """返回主屏幕可用工作区 (left, top, right, bottom)，自动排除任务栏。"""
    try:
        SPI_GETWORKAREA = 0x0030
        rect = wt.RECT()
        if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            if rect.right > rect.left and rect.bottom > rect.top:
                return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    except Exception as exc:
        logger.debug(f"get_work_area_rect fallback: {exc}")
    return (0, 0, 1920, 1040)


def get_primary_monitor_dpi_scale() -> float:
    """获取主显示器 DPI 缩放倍率（100%=1.0, 125%=1.25, 150%=1.5, 200%=2.0），供扩展 DIP 坐标换算。"""
    if os.name != "nt":
        return 1.0
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        pt = wt.POINT(0, 0)
        MONITOR_DEFAULTTOPRIMARY = 1
        hmon = user32.MonitorFromPoint(pt, MONITOR_DEFAULTTOPRIMARY)
        if hmon:
            dpi_x = wt.UINT(0)
            dpi_y = wt.UINT(0)
            MDT_EFFECTIVE_DPI = 0
            hr = shcore.GetDpiForMonitor(hmon, MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
            if hr == 0 and dpi_x.value >= 72:
                return max(0.75, min(4.0, round(float(dpi_x.value) / 96.0, 4)))
    except Exception:
        pass
    try:
        get_dpi = getattr(user32, "GetDpiForSystem", None)
        if get_dpi is not None:
            val = int(get_dpi())
            if val >= 72:
                return max(0.75, min(4.0, round(float(val) / 96.0, 4)))
    except Exception:
        pass
    return 1.0


import queue as _queue

_win32_job_queue: "_queue.Queue | None" = None
_win32_worker_lock = threading.Lock()
_win32_worker_thread: threading.Thread | None = None


def _ensure_win32_worker() -> "_queue.Queue":
    global _win32_job_queue, _win32_worker_thread
    with _win32_worker_lock:
        if _win32_job_queue is None:
            _win32_job_queue = _queue.Queue()
        if _win32_worker_thread is None or not _win32_worker_thread.is_alive():
            q_ref = _win32_job_queue

            def _loop():
                while True:
                    item = q_ref.get()
                    if item is None:
                        break
                    fn, args, kwargs = item
                    try:
                        fn(*args, **kwargs)
                    except Exception as exc:
                        logger.debug(f"_Win32WindowWorker job error: {exc}")

            t = threading.Thread(target=_loop, daemon=True, name="FlowCue-Win32WindowWorker")
            t.start()
            _win32_worker_thread = t
        return _win32_job_queue


def submit_win32_window_job(fn, *args, **kwargs) -> bool:
    """将非紧急 Win32 窗口枚举/挪窗/强关兜底投递至后台单线程，彻底解放 Qt UI 主线程。"""
    if not callable(fn):
        return False
    try:
        _ensure_win32_worker().put((fn, args, kwargs))
        return True
    except Exception as exc:
        logger.debug(f"submit_win32_window_job failed: {exc}")
        return False


def _get_dwm_border_insets(hwnd) -> tuple[int, int, int, int]:
    """获取 Windows 10/11 不可见 DWM 阴影边框偏移 (left, top, right, bottom)，失败返回全 0。"""
    if not hwnd or _dwmapi is None:
        return (0, 0, 0, 0)
    try:
        win_rect = wt.RECT()
        ext_rect = wt.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(win_rect)):
            return (0, 0, 0, 0)
        DWMWA_EXTENDED_FRAME_BOUNDS = 9
        hr = _dwmapi.DwmGetWindowAttribute(
            hwnd,
            DWMWA_EXTENDED_FRAME_BOUNDS,
            ctypes.byref(ext_rect),
            ctypes.sizeof(ext_rect),
        )
        if hr != 0:
            return (0, 0, 0, 0)
        pad_l = max(0, min(24, int(ext_rect.left - win_rect.left)))
        pad_t = max(0, min(24, int(ext_rect.top - win_rect.top)))
        pad_r = max(0, min(24, int(win_rect.right - ext_rect.right)))
        pad_b = max(0, min(24, int(win_rect.bottom - ext_rect.bottom)))
        return (pad_l, pad_t, pad_r, pad_b)
    except Exception:
        return (0, 0, 0, 0)


def snap_window_to_rect(hwnd, x: int, y: int, w: int, h: int, *, raise_no_activate: bool = True) -> bool:
    """
    将窗口精准贴合至指定屏幕矩形 (x, y, w, h)。
    硬性铁律：
    - 绝不设置 HWND_TOPMOST（如窗口意外带有 WS_EX_TOPMOST，强制剥离为 HWND_NOTOPMOST）！
    - 默认使用 SWP_NOACTIVATE，绝不抢占用户左半屏键盘焦点。
    """
    if not hwnd:
        return False
    try:
        if not user32.IsWindow(hwnd):
            return False
        SW_SHOWNOACTIVATE = 4
        SW_RESTORE = 9
        GWL_EXSTYLE = -20
        WS_EX_TOPMOST = 0x00000008
        HWND_TOP = wt.HWND(0)
        HWND_NOTOPMOST = wt.HWND(-2)
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        SWP_SHOWWINDOW = 0x0040

        if user32.IsIconic(hwnd) or user32.IsZoomed(hwnd):
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            if user32.IsIconic(hwnd) or user32.IsZoomed(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)

        # 确保绝不置顶（非 TOPMOST）
        if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST:
            user32.SetWindowPos(
                hwnd,
                HWND_NOTOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )

        pad_l, pad_t, pad_r, pad_b = _get_dwm_border_insets(hwnd)
        adj_x = int(x) - pad_l
        adj_y = int(y) - pad_t
        adj_w = max(120, int(w) + pad_l + pad_r)
        adj_h = max(120, int(h) + pad_t + pad_b)
        flags = SWP_NOACTIVATE | SWP_SHOWWINDOW | (0 if raise_no_activate else SWP_NOZORDER)
        user32.SetWindowPos(hwnd, HWND_TOP, adj_x, adj_y, adj_w, adj_h, flags)

        # 刚从最大化恢复时，首次读取 DWM 边框偏移可能仍为 0；复查一次以消除像素缝隙
        if (pad_l, pad_t, pad_r, pad_b) == (0, 0, 0, 0):
            pad_l2, pad_t2, pad_r2, pad_b2 = _get_dwm_border_insets(hwnd)
            if (pad_l2, pad_t2, pad_r2, pad_b2) != (0, 0, 0, 0):
                adj_x2 = int(x) - pad_l2
                adj_y2 = int(y) - pad_t2
                adj_w2 = max(120, int(w) + pad_l2 + pad_r2)
                adj_h2 = max(120, int(h) + pad_t2 + pad_b2)
                user32.SetWindowPos(hwnd, HWND_TOP, adj_x2, adj_y2, adj_w2, adj_h2, flags)
        return True
    except Exception as exc:
        logger.warning(f"snap_window_to_rect 失败: {exc}")
        return False

# --- New robust closing method using TCP connection PID mapping ---
import threading

_port_map_lock = threading.Lock()
_port_map_cache = (0.0, {})      # (timestamp, {port_int: pid_int})
_tree_cache = (0.0, {})          # (timestamp, {pid: {'ppid': ppid, 'name': name}})
_cmdline_cache = {}              # pid_int -> (timestamp, cmdline_str)


def _refresh_port_map_win32():
    """Fast (<0.5ms) zero-subprocess TCP local-port -> PID lookup via iphlpapi.GetExtendedTcpTable."""
    if os.name != "nt":
        return None
    import socket

    AF_INET = 2
    TCP_TABLE_OWNER_PID_ALL = 5
    ERROR_INSUFFICIENT_BUFFER = 122

    class _MIB_TCPROW_OWNER_PID(ctypes.Structure):
        _fields_ = [
            ("dwState", wt.DWORD),
            ("dwLocalAddr", wt.DWORD),
            ("dwLocalPort", wt.DWORD),
            ("dwRemoteAddr", wt.DWORD),
            ("dwRemotePort", wt.DWORD),
            ("dwOwningPid", wt.DWORD),
        ]

    try:
        iphlpapi = ctypes.windll.iphlpapi
        size = wt.DWORD(0)
        res = iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_ALL, 0)
        if res not in (0, ERROR_INSUFFICIENT_BUFFER) or size.value <= 0:
            return None
        # Add slight headroom for sockets opened between calls
        buf_size = wt.DWORD(size.value + 4096)
        buf = ctypes.create_string_buffer(buf_size.value)
        res = iphlpapi.GetExtendedTcpTable(buf, ctypes.byref(buf_size), False, AF_INET, TCP_TABLE_OWNER_PID_ALL, 0)
        if res != 0:
            return None
        num_entries = wt.DWORD.from_buffer(buf, 0).value
        row_size = ctypes.sizeof(_MIB_TCPROW_OWNER_PID)
        offset = ctypes.sizeof(wt.DWORD)
        if offset + num_entries * row_size > len(buf):
            num_entries = max(0, (len(buf) - offset) // row_size)
        mapping = {}
        for i in range(num_entries):
            row = _MIB_TCPROW_OWNER_PID.from_buffer(buf, offset + i * row_size)
            port = socket.ntohs(int(row.dwLocalPort) & 0xFFFF)
            pid = int(row.dwOwningPid)
            if port > 0 and pid > 0:
                mapping[port] = pid
        return mapping
    except Exception as exc:
        logger.debug(f"GetExtendedTcpTable fallback to netstat: {exc}")
        return None


def _refresh_port_map():
    win_map = _refresh_port_map_win32()
    if win_map:
        return win_map
    import subprocess
    mapping = {}
    try:
        output = subprocess.check_output(
            ['netstat', '-ano'],
            creationflags=subprocess.CREATE_NO_WINDOW
        ).decode('utf-8', errors='ignore')
        for line in output.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[0] == 'TCP':
                local_addr = parts[1]
                colon_idx = local_addr.rfind(':')
                if colon_idx != -1:
                    try:
                        p = int(local_addr[colon_idx + 1:])
                        mapping[p] = int(parts[-1])
                    except ValueError:
                        pass
    except Exception as e:
        logger.error(f"netstat failed: {e}")
    return mapping


def _get_pid_from_port(port):
    """Finds the process ID owning the given local TCP port (with short-lived batch cache for 100+ browsers)."""
    global _port_map_cache
    try:
        port_int = int(port)
    except Exception:
        return None
    with _port_map_lock:
        now = time.time()
        ts, cached_map = _port_map_cache
        if now - ts < 2.5 and port_int in cached_map:
            return cached_map[port_int]
        new_map = _refresh_port_map()
        _port_map_cache = (time.time(), new_map)
        return new_map.get(port_int)


def _get_process_tree_ctypes(force_Pid=None):
    """Returns {pid: {'ppid': ppid, 'name': name}} for all processes (cached 2s)."""
    global _tree_cache
    now = time.time()
    ts, cached_tree = _tree_cache
    if now - ts < 2.0 and cached_tree and (force_Pid is None or force_Pid in cached_tree):
        return cached_tree

    TH32CS_SNAPPROCESS = 0x00000002
    class PROCESSENTRY32(ctypes.Structure):
        _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                    ("th32DefaultHeapID", ctypes.POINTER(wt.ULONG)), ("th32ModuleID", wt.DWORD),
                    ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD),
                    ("szExeFile", ctypes.c_char * 260)]
    
    kernel32 = ctypes.windll.kernel32
    tree = {}
    hProcessSnap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if hProcessSnap == -1:
        return tree
    pe32 = PROCESSENTRY32()
    pe32.dwSize = ctypes.sizeof(PROCESSENTRY32)
    
    if kernel32.Process32First(hProcessSnap, ctypes.byref(pe32)):
        while True:
            tree[pe32.th32ProcessID] = {
                'ppid': pe32.th32ParentProcessID,
                'name': pe32.szExeFile.decode('utf-8', 'ignore')
            }
            if not kernel32.Process32Next(hProcessSnap, ctypes.byref(pe32)):
                break
    kernel32.CloseHandle(hProcessSnap)
    _tree_cache = (time.time(), tree)
    return tree


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", wt.USHORT), ("MaximumLength", wt.USHORT), ("Buffer", wt.LPWSTR)]


def _get_process_cmdline_win32(pid_int):
    """Reads process command line directly via ntdll.NtQueryInformationProcess (ProcessCommandLineInformation=60) in <0.1ms."""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    ProcessCommandLineInformation = 60
    kernel32 = ctypes.windll.kernel32
    ntdll = ctypes.windll.ntdll
    hProcess = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid_int)
    if not hProcess:
        return None
    try:
        buf_size = wt.ULONG(16384)
        buf = ctypes.create_string_buffer(buf_size.value)
        status = ntdll.NtQueryInformationProcess(
            hProcess, ProcessCommandLineInformation, buf, buf_size, ctypes.byref(buf_size)
        )
        if status != 0 and buf_size.value > 16384 and buf_size.value <= 262144:
            buf = ctypes.create_string_buffer(buf_size.value)
            status = ntdll.NtQueryInformationProcess(
                hProcess, ProcessCommandLineInformation, buf, buf_size, ctypes.byref(buf_size)
            )
        if status == 0:
            us = _UNICODE_STRING.from_buffer(buf)
            if us.Buffer and us.Length > 0:
                return us.Buffer[:us.Length // 2]
            return ""
    except Exception:
        pass
    finally:
        kernel32.CloseHandle(hProcess)
    return None


def _get_process_cmdline(pid):
    try:
        pid_int = int(pid)
    except Exception:
        return ""
    now = time.time()
    cached = _cmdline_cache.get(pid_int)
    if cached and (now - cached[0] < 120):
        return cached[1]
    if len(_cmdline_cache) > 2000:
        _cmdline_cache.clear()

    # 仅使用零子进程开销的 Win32 原生 API (耗时 < 0.1ms)；彻底移除同步 powershell.exe 兜底避免卡死界面
    cmdline = _get_process_cmdline_win32(pid_int)
    val = cmdline if cmdline is not None else ""
    _cmdline_cache[pid_int] = (now, val)
    return val

def _find_main_browser_pid(start_pid, tree):
    """
    Climbs the process tree starting from start_pid.
    The Main Browser Process is identified as the first process that does NOT have '--type=' in its command line.
    """
    current_pid = start_pid
    visited = set()
    while current_pid in tree and current_pid not in visited:
        visited.add(current_pid)
        cmdline = _get_process_cmdline(current_pid)
        if cmdline and "--type=" not in cmdline:
            return current_pid, cmdline
        ppid = tree[current_pid]['ppid']
        if ppid in tree:
            current_pid = ppid
        else:
            break
    return start_pid, _get_process_cmdline(start_pid)

def get_browser_profile_by_port(port):
    """Returns the profile name/dir for the browser connected on the given port."""
    return get_browser_info_by_port(port).get("profile") or "未知端口"


def _extract_arg(cmdline, name):
    for pat in (rf'"--{name}=([^"]+)"', rf'--{name}="([^"]+)"', rf'--{name}=([^\s"]+)'):
        m = re.search(pat, cmdline or "")
        if m:
            return m.group(1)
    return ""


def get_browser_info_by_port(port):
    """
    通过 WebSocket 对端端口 → 所属进程 → 浏览器主进程，返回：
    {main_pid, exe, profile, profile_dir, user_data_dir}
    多开浏览器（Brave / Chrome / 指纹浏览器）每个实例是独立的主进程 + 独立的 user-data-dir，
    因此 main_pid 可以精确定位到「这一个」浏览器的窗口。
    """
    info = {"main_pid": None, "exe": "", "profile": "", "profile_dir": "", "user_data_dir": ""}
    pid = _get_pid_from_port(port)
    if not pid:
        info["profile"] = "未知端口"
        return info
    tree = _get_process_tree_ctypes()
    main_pid, cmdline = _find_main_browser_pid(pid, tree)
    info["main_pid"] = main_pid
    info["exe"] = tree.get(main_pid, {}).get("name", "")
    profile_dir = _extract_arg(cmdline, "profile-directory")
    user_data_dir = _extract_arg(cmdline, "user-data-dir")
    info["profile_dir"] = profile_dir
    info["user_data_dir"] = user_data_dir
    if user_data_dir:
        folder = user_data_dir.rstrip("\\/").split("\\")[-1].split("/")[-1]
        info["profile"] = f"{folder}/{profile_dir}" if profile_dir and profile_dir != "Default" else folder
    elif profile_dir:
        info["profile"] = profile_dir
    else:
        info["profile"] = f"PID:{main_pid}"
    return info


def find_windows_by_pid(pid):
    """Visible top-level browser windows (Chrome_WidgetWin_*) owned by the given process."""
    if not pid:
        return []
    out = []
    for hwnd, wpid, title in _enum_windows():
        if wpid != pid or not user32.IsWindowVisible(hwnd):
            continue
        if not _class_name(hwnd).startswith("Chrome_WidgetWin"):
            continue
        if not title:
            continue
        out.append(hwnd)
    return out


def find_windows_by_profile_dir(profile_dir: str, user_data_dir: str = "") -> list[int]:
    """Find visible multi-open browser windows titled 'Chrome_<Profile>_<UserData>' matching profile_dir (and optional user_data_dir)."""
    pdir_low = str(profile_dir or "").strip().lower()
    if not pdir_low:
        return []
    ud_norm = os.path.normcase(os.path.abspath(user_data_dir)).rstrip("\\/") if user_data_dir else ""
    hits = []
    for w in list_profile_windows():
        if str(w.get("profile_dir") or "").strip().lower() != pdir_low:
            continue
        if ud_norm:
            w_ud = os.path.normcase(os.path.abspath(w.get("user_data_dir") or "")).rstrip("\\/") if w.get("user_data_dir") else ""
            if w_ud != ud_norm:
                continue
        hits.append(w["hwnd"])
    return hits


def bring_window_to_front(hwnd, flash=True, *, allow_attach_input: bool = False):
    """Restore + bring a window to front without cross-process AttachThreadInput deadlock by default."""
    try:
        SW_RESTORE = 9
        SW_SHOW = 5
        HWND_TOPMOST = wt.HWND(-1)
        HWND_NOTOPMOST = wt.HWND(-2)
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_SHOWWINDOW = 0x0040

        is_iconic = bool(user32.IsIconic(hwnd))
        fg_hwnd = user32.GetForegroundWindow()
        if not is_iconic and fg_hwnd == hwnd:
            if flash:
                class FLASHWINFO(ctypes.Structure):
                    _fields_ = [("cbSize", wt.UINT), ("hwnd", wt.HWND), ("dwFlags", wt.DWORD),
                                ("uCount", wt.UINT), ("dwTimeout", wt.DWORD)]
                fi = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 3 | 0x0C, 6, 0)
                user32.FlashWindowEx(ctypes.byref(fi))
            return True

        if is_iconic:
            user32.ShowWindow(hwnd, SW_RESTORE)
        else:
            user32.ShowWindow(hwnd, SW_SHOW)

        if allow_attach_input:
            # Explicit legacy mode only (never used automatically by Muse/hosting loops)
            cur_tid = kernel32.GetCurrentThreadId()
            fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
            target_tid = user32.GetWindowThreadProcessId(hwnd, None)
            attached_fg = False
            attached_target = False
            try:
                if fg_tid and fg_tid != cur_tid:
                    attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
                if target_tid and target_tid != cur_tid and target_tid != fg_tid:
                    attached_target = bool(user32.AttachThreadInput(cur_tid, target_tid, True))
                user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
                user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
            finally:
                if attached_target:
                    user32.AttachThreadInput(cur_tid, target_tid, False)
                if attached_fg:
                    user32.AttachThreadInput(cur_tid, fg_tid, False)
            if user32.GetForegroundWindow() != hwnd:
                user32.keybd_event(0x12, 0, 0, 0)
                user32.keybd_event(0x12, 0, 2, 0)
                user32.SetForegroundWindow(hwnd)
                user32.BringWindowToTop(hwnd)
        else:
            # Non-blocking raise without locking our GUI thread input queue to hydrating Chromium processes
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
            user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)

        if flash:
            class FLASHWINFO(ctypes.Structure):
                _fields_ = [("cbSize", wt.UINT), ("hwnd", wt.HWND), ("dwFlags", wt.DWORD),
                            ("uCount", wt.UINT), ("dwTimeout", wt.DWORD)]
            fi = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 3 | 0x0C, 6, 0)  # FLASHW_ALL | FLASHW_TIMERNOFG
            user32.FlashWindowEx(ctypes.byref(fi))
        return True
    except Exception as e:
        logger.warning(f"置顶窗口失败: {e}")
        return False


def activate_and_click_window(hwnd, rect=None) -> bool:
    """
    Muse 启动防转圈专用唤醒：
    1) 恢复最小化并归位至目标工位 rect（若有）；
    2) 无 AttachThreadInput 轻抬窗口；
    3) 向窗口客户区安全空白点发送非破坏性 WM_LBUTTONDOWN/UP（不抢占用户物理鼠标光标），唤醒 Chromium/SPA 完成水合。
    """
    if not hwnd:
        return False
    try:
        if os.name != "nt" or not user32.IsWindow(hwnd):
            return False
        if rect and len(rect) == 4:
            try:
                snap_window_to_rect(hwnd, int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]), raise_no_activate=True)
            except Exception:
                pass
        bring_window_to_front(hwnd, flash=False, allow_attach_input=False)
        crect = wt.RECT()
        if user32.GetClientRect(hwnd, ctypes.byref(crect)):
            cw = max(60, int(crect.right - crect.left))
            ch = max(40, int(crect.bottom - crect.top))
            # 点击安全空白顶部区域，避免误点网页按钮或劫持用户光标
            cx = max(24, min(cw - 24, cw // 2))
            cy = max(10, min(ch - 10, 14))
            lparam = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
            WM_ACTIVATE = 0x0006
            WA_ACTIVE = 1
            WM_LBUTTONDOWN = 0x0201
            WM_LBUTTONUP = 0x0202
            MK_LBUTTON = 0x0001
            user32.PostMessageW(hwnd, WM_ACTIVATE, WA_ACTIVE, 0)
            user32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam)
            user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lparam)
        return True
    except Exception as exc:
        logger.debug(f"activate_and_click_window 失败: {exc}")
        return False


def close_windows_by_hwnds(hwnds):
    closed = 0
    for h in hwnds or []:
        if close_window(h):
            closed += 1
    return closed


def close_windows_for_profile(
    profile_dir: str,
    user_data_dir: str = "",
    email: str = "",
    instance_id: str = "",
    remark: str = "",
) -> int:
    """
    精确关闭指定 Chromium 分身的可见顶层窗口（按实例标记 -> 多开窗口标题 -> 独占进程启动参数 -> Local State 邮箱四级匹配）。
    绝不误杀共用同一 Brave/Chrome 主进程（同一 User Data 下多个 Profile）的兄弟分身窗口！
    """
    pdir_low = str(profile_dir or "").strip().lower()
    ud_norm = os.path.normcase(os.path.abspath(user_data_dir)).rstrip("\\/") if user_data_dir else ""
    iid_s = str(instance_id or "").strip()
    remark_s = str(remark or "").strip()
    hits: list[int] = []

    all_chrome_wins: list[tuple[int, int, str]] = []
    for hwnd, pid, title in _enum_windows():
        if not user32.IsWindowVisible(hwnd):
            continue
        if not _class_name(hwnd).startswith("Chrome_WidgetWin"):
            continue
        all_chrome_wins.append((hwnd, pid, title or ""))

    # 1. 最精准：按插件写入标题的唯一浏览器实例徽标 [FC-XXXXX ...] 精确单窗匹配
    if iid_s:
        iid_tag = f"[{iid_s}"
        for hwnd, _pid, title in all_chrome_wins:
            if iid_tag in title:
                hits.append(hwnd)

    # 2. 多开工具窗口标题直匹（Chrome_<Profile>_<UserData>）
    if not hits and pdir_low:
        for hwnd, _pid, title in all_chrome_wins:
            m = _PROFILE_TITLE_RE.match(title)
            if m:
                t_pdir = m.group(1).strip().lower()
                t_ud = os.path.normcase(os.path.abspath(m.group(2).replace("|", "\\"))).rstrip("\\/")
                if t_pdir == pdir_low and (not ud_norm or t_ud == ud_norm):
                    hits.append(hwnd)

    # 3. 进程启动参数匹配（严格防误杀：若同一 main_pid 下存在多个不同分身窗口，绝不按主进程批量关闭！）
    if not hits and pdir_low:
        tree = _get_process_tree_ctypes()
        # 统计每个 main_pid 拥有的可见浏览器窗口数，识别共用主进程多开场景（如 Brave/Chrome 同 User Data 多 Profile）
        win_main_info: list[tuple[int, int, str, int, str]] = []
        main_pid_win_counts: dict[int, int] = {}
        for hwnd, pid, title in all_chrome_wins:
            if pid not in tree:
                continue
            main_pid, cmdline = _find_main_browser_pid(pid, tree)
            if not cmdline:
                continue
            main_pid_win_counts[main_pid] = main_pid_win_counts.get(main_pid, 0) + 1
            win_main_info.append((hwnd, pid, title, main_pid, cmdline))

        for hwnd, _pid, title, main_pid, cmdline in win_main_info:
            cmd_pdir = (_extract_arg(cmdline, "profile-directory") or "Default").strip().lower()
            cmd_ud_raw = _extract_arg(cmdline, "user-data-dir")
            cmd_ud = os.path.normcase(os.path.abspath(cmd_ud_raw)).rstrip("\\/") if cmd_ud_raw else ""
            if not (cmd_pdir == pdir_low and (not ud_norm or not cmd_ud or cmd_ud == ud_norm)):
                continue
            if main_pid_win_counts.get(main_pid, 1) > 1:
                # 同一主进程托管了多个分身窗口：若窗口标题已带有其他分身的 [FC-...] 徽标，绝对不能误关！
                if re.search(r"\[FC-[0-9A-Z]{4,8}\b", title):
                    if not (iid_s and f"[{iid_s}" in title):
                        continue
                # 若仅靠共用进程 cmdline 无法区分具体哪个子窗口，仅当标题显式包含本分身备注时才关闭，宁可不关也绝不误杀兄弟窗口
                if remark_s and remark_s in title:
                    hits.append(hwnd)
                continue
            hits.append(hwnd)

    # 4. 若前面未命中，尝试通过账号邮箱匹配 Chrome Local State 窗口
    if not hits and email:
        email_hwnds, _, _ = find_windows_for_email(email)
        hits.extend(email_hwnds)

    seen = set()
    unique_hits = [h for h in hits if not (h in seen or seen.add(h))]
    return close_windows_by_hwnds(unique_hits)


def kill_browser_by_port(port):
    """
    Finds the Main Chrome/Browser process connected to this WebSocket port,
    and gracefully closes its top-level windows (simulating clicking the X button).
    This avoids crashing the browser session and avoids killing child profiles.
    Returns True if successfully sent close signals.
    """
    pid = _get_pid_from_port(port)
    if not pid:
        logger.warning(f"Could not find PID for port {port}")
        return False
        
    tree = _get_process_tree_ctypes()
    if pid not in tree:
        logger.warning(f"PID {pid} not found in process tree.")
        return False
        
    # Find the main browser process (the one without --type= in command line)
    main_pid, cmdline = _find_main_browser_pid(pid, tree)
    main_name = tree.get(main_pid, {}).get('name', 'Unknown')
    logger.info(f"Port {port} -> Main Browser Process {main_pid} ({main_name}). Sending graceful close...")
    
    try:
        import win32gui
        import win32con
        import win32process
        
        def callback(hwnd, hwnds):
            if win32gui.IsWindowVisible(hwnd):
                _, w_pid = win32process.GetWindowThreadProcessId(hwnd)
                if w_pid == main_pid:
                    hwnds.append(hwnd)
            return True

        hwnds = []
        win32gui.EnumWindows(callback, hwnds)
        
        if not hwnds:
            logger.warning(f"No visible windows found for PID {main_pid}.")
            return False
            
        for hwnd in hwnds:
            logger.info(f"Sending WM_CLOSE to HWND {hwnd} (PID: {main_pid})")
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            
        return True
    except Exception as e:
        logger.error(f"Failed to gracefully close windows for process {main_pid}: {e}")
        return False
