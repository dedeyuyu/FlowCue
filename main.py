# -*- coding: utf-8 -*-
import sys
import os
import faulthandler
import multiprocessing
import threading
import traceback

# 在 Windows PyInstaller 无控制台 (console=False) 模式下，sys.stdout / sys.stderr 可能为 None；
# gdown / tqdm / print 等向 stderr 写入时若遇到 None 会抛出异常，这里安全重定向至 devnull。
if sys.stdout is None:
    try:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    except Exception:
        pass
if sys.stderr is None:
    try:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    except Exception:
        pass

def _resolve_mcp_data_dir():
    for i, arg in enumerate(sys.argv[1:], start=1):
        if arg == "--data-dir" and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
        if arg.startswith("--data-dir="):
            return arg.split("=", 1)[1]
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "Flow口播工具")


def _is_mcp_invocation():
    exe_stem = os.path.splitext(os.path.basename(sys.executable))[0].lower()
    return ("--mcp" in sys.argv) or (exe_stem == "flowcue-mcp")


if __name__ == "__main__":
    multiprocessing.freeze_support()
    if _is_mcp_invocation():
        from services.mcp_server import run_stdio_server

        run_stdio_server(data_dir=_resolve_mcp_data_dir(), notify_ui=True)
        sys.exit(0)

# Force PyInstaller static analysis to bundle third-party packages without paying cold-import cost
if False:
    import PIL
    import bs4
    import gdown
    import requests

def get_workspace_dir():
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(sys.executable)
        if exe_dir.endswith("Contents/MacOS"):
            return os.path.dirname(os.path.dirname(os.path.dirname(exe_dir)))
        return exe_dir
    return os.path.dirname(os.path.abspath(__file__))

# 用户设置文件（模板配置 / 规则设置 / 账号备注等）
USER_SETTINGS_FILES = [
    ".app_config.json",        # 规则设置、存储路径、API Key 等
    "prompt_templates.json",   # 模板配置
    "camera_motions.json",     # 运镜模板
    "account_aliases.json",    # 账号备注
    "account_monitor.json",    # 积分阈值
    "story_global_edit_rules.json",  # 全局故事剪辑通用要求
    "agy_automation_config.json",    # Antigravity CLI 自动化模型与并发配置
]

def get_data_dir():
    """
    用户设置的固定保存目录：%APPDATA%\\Flow口播工具
    与程序安装目录分离，重新安装 / 覆盖 / 卸载程序都不会丢失设置。
    首次使用时自动把程序目录中已有的设置迁移过来（已存在的文件不会被覆盖）。
    """
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    data_dir = os.path.join(base, "Flow口播工具")
    try:
        os.makedirs(data_dir, exist_ok=True)
        import shutil
        old_dir = get_workspace_dir()
        for name in USER_SETTINGS_FILES:
            dst = os.path.join(data_dir, name)
            if os.path.exists(dst):
                continue  # 用户已有设置，永不覆盖（升级安装不会丢失预设/规则）
            for src in (os.path.join(old_dir, name), os.path.join(old_dir, "_internal", name)):
                if os.path.isfile(src):
                    shutil.copy2(src, dst)
                    break
        return data_dir
    except Exception as e:
        log_error(f"无法使用用户设置目录 {data_dir}，回退到程序目录: {e}")
        return get_workspace_dir()

_FAULT_LOG_FH = None


def _enable_crash_faulthandler(data_dir: str):
    """将底层原生崩溃堆栈记录到用户数据目录 crash_fault.log，便于事后定位。"""
    global _FAULT_LOG_FH
    try:
        os.makedirs(data_dir, exist_ok=True)
        fault_path = os.path.join(data_dir, "crash_fault.log")
        _FAULT_LOG_FH = open(fault_path, "a", encoding="utf-8")
        faulthandler.enable(file=_FAULT_LOG_FH, all_threads=True)
    except Exception:
        pass


def log_error(err_str):
    for base_fn in (get_data_dir, get_workspace_dir):
        try:
            target_dir = base_fn()
            os.makedirs(target_dir, exist_ok=True)
            log_path = os.path.join(target_dir, "error.log")
            with open(log_path, "a", encoding="utf-8") as f:
                f.write("=" * 50 + "\n")
                f.write(err_str + "\n\n")
            return
        except Exception:
            continue


def handle_thread_exception(args):
    try:
        err_str = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        tname = getattr(args.thread, "name", "unknown")
        log_error(f"[Thread {tname}] Unhandled exception:\n{err_str}")
    except Exception:
        pass


def handle_exception(exc_type, exc_value, exc_traceback):
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    err_str = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
    log_error(err_str)
    try:
        from PyQt6.QtCore import QThread
        from PyQt6.QtWidgets import QApplication, QMessageBox
        app = QApplication.instance()
        if app is not None and QThread.currentThread() != app.thread():
            return  # 严禁在子线程弹出 QMessageBox，否则会导致 Qt 致命崩溃
        if app is None:
            app = QApplication(sys.argv)
        QMessageBox.critical(
            None,
            "程序运行异常 (Error)",
            f"应用发生异常：\n\n{exc_value}\n\n详细日志已保存至 error.log"
        )
    except Exception:
        pass

def qt_message_handler(mode, context, message):
    if "Point size <= 0" in message:
        return
    if sys.stderr is not None:
        try:
            sys.stderr.write(f"{message}\n")
        except Exception:
            pass

def _read_saved_ui_scale(data_dir: str) -> float:
    """Reads persisted global UI scale from .app_config.json before QApplication starts."""
    try:
        import json
        cfg_path = os.path.join(data_dir, ".app_config.json")
        if os.path.isfile(cfg_path):
            with open(cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            val = float(data.get("ui_scale", 1.0))
            return round(max(0.65, min(1.75, val)), 2)
    except Exception:
        pass
    return 1.0


def _apply_qt_scale_before_app(data_dir: str) -> float:
    """Applies fractional Qt HighDPI scaling before QApplication construction."""
    try:
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QGuiApplication
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    except Exception:
        pass

    scale = _read_saved_ui_scale(data_dir)
    if os.environ.get("FLOWCUE_DISABLE_SCALE") != "1" and "QT_SCALE_FACTOR" not in os.environ:
        if abs(scale - 1.0) >= 0.01:
            os.environ["QT_SCALE_FACTOR"] = f"{scale:.2f}"
    return scale


def main():
    sys.excepthook = handle_exception
    if hasattr(threading, "excepthook"):
        threading.excepthook = handle_thread_exception
    try:
        # Set Windows taskbar icon (AppUserModelID) so the taskbar shows our custom icon
        # instead of the default Python icon
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("flow.oral.video.tool")
        except Exception:
            pass

        data_dir = get_data_dir()
        _enable_crash_faulthandler(data_dir)
        _apply_qt_scale_before_app(data_dir)

        from PyQt6.QtWidgets import QApplication
        from PyQt6.QtCore import qInstallMessageHandler
        from PyQt6.QtGui import QIcon
        from models.config_manager import ConfigManager
        from services.theme_manager import ThemeManager
        from views.main_window import MainWindow

        qInstallMessageHandler(qt_message_handler)
        app = QApplication(sys.argv)
        try:
            from views.ui_widgets import install_global_no_wheel_filter
            install_global_no_wheel_filter(app)
        except Exception:
            pass

        init_cm = None
        try:
            init_cm = ConfigManager(data_dir)
            ThemeManager.apply_theme(getattr(init_cm, "theme_mode", "light"), app)
        except Exception:
            ThemeManager.apply_theme("light", app)
        
        # Set application icon from logo.ico
        workspace_dir = get_workspace_dir()
        icon_path = None
        # 打包后 logo.ico 在 _internal 目录中 (PyInstaller datas)
        candidates = [
            os.path.join(workspace_dir, "logo.ico"),
            os.path.join(workspace_dir, "_internal", "logo.ico"),
        ]
        if getattr(sys, '_MEIPASS', None):
            candidates.insert(0, os.path.join(sys._MEIPASS, "logo.ico"))
        for p in candidates:
            if os.path.exists(p):
                icon_path = p
                break
        if icon_path:
            app_icon = QIcon(icon_path)
            app.setWindowIcon(app_icon)
        
        window = MainWindow(data_dir, config_manager=init_cm)
        # 暗色模式下由 ThemeManager 的全局过滤器在窗口 Show 时统一递归适配，亮色模式无需逐控件转换
        window.show()
        
        sys.exit(app.exec())
    except Exception as e:
        handle_exception(type(e), e, e.__traceback__)

if __name__ == "__main__":
    main()

