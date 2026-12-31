# -*- coding: utf-8 -*-
"""
Antigravity CLI (`agy`) concurrency scheduler, process runner, stream-json parser,
and environment probe/MCP registration service for FlowCue v1.8.0.

Key guarantees:
  - Global configurable concurrency ceiling (default 1, hard range 1..5).
  - Strict per-project mutual exclusion (two different projects can run in parallel,
    while the same project never runs two AI stages simultaneously).
  - Step 2 automatic reference video pre-download via ref_video_downloader + FFmpeg.
  - Real-time NDJSON (`--output-format stream-json`) progress parsing + per-run log files.
  - Safe cancellation, retry, and process tree cleanup on exit.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal

from models.agy_config import (
    MAX_CONCURRENCY,
    MIN_CONCURRENCY,
    load_agy_config,
    normalize_agy_config,
    resolve_agy_binary,
    resolve_stage_model_and_effort,
    save_agy_config,
)
from services.agy_stage_prompts import (
    STAGE_ANALYZE_AND_ASSETS,
    STAGE_ANALYZE_AND_KEYFRAMES,
    STAGE_META,
    build_stage_prompt,
    get_stage_label,
    get_stage_short_label,
    inspect_step2_existing_artifacts,
)
_ANALYZE_STAGES = (STAGE_ANALYZE_AND_ASSETS, STAGE_ANALYZE_AND_KEYFRAMES)
from services.ref_video_downloader import download_reference_video

_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
AGY_INSTALL_SCRIPT_URL = "https://antigravity.google/cli/install.ps1"
AGY_INSTALL_ALLOWED_HOSTS = ("antigravity.google",)
AGY_INSTALL_PS_COMMAND = "irm https://antigravity.google/cli/install.ps1 | iex"
_PROMPT_CLI_CHAR_LIMIT = 10000
_MAX_AUTO_RESUME_ON_TIMEOUT = 2
_RESUME_TIMEOUT_PROMPT = (
    "上一轮因单次超时中断（你之前已经执行的工具调用、分析结论与落盘文件都保留在当前会话中）。"
    "请不要重复已完成步骤，立即从中断处继续完成剩余任务、落盘所需文件、调用 FlowCue MCP 推送并刷新界面，"
    "不要停下来询问用户确认。"
)


def is_print_timeout_error(err_text: str, stderr_lines: list[str] | None = None) -> bool:
    """Detects Antigravity CLI `print_timeout` interruptions (eligible for --resume)."""
    hay = str(err_text or "").lower()
    if "print_timeout" in hay or "print timeout" in hay:
        return True
    for ln in (stderr_lines or [])[-10:]:
        low = str(ln or "").lower()
        if "print_timeout" in low or "print timeout" in low:
            return True
    return False


def is_stream_idle_timeout_error(err_text: str, stderr_lines: list[str] | None = None) -> bool:
    """Detects Antigravity CLI gRPC `stream idle timeout` / context-bloat retry-loop failures."""
    hay = str(err_text or "").lower()
    if "stream idle timeout" in hay or "连续触发云端流" in hay:
        return True
    for ln in (stderr_lines or [])[-10:]:
        low = str(ln or "").lower()
        if "stream idle timeout" in low:
            return True
    return False


class _StreamErrorLoopDetector:
    """Detects deterministic consecutive `error_message` retry loops (e.g. 5m0s stream idle timeout
    caused by oversized multimodal context or broken long-lived proxy streams) and aborts early
    instead of letting `agy` burn 45~55 minutes spinning through 8+ consecutive timeouts.
    """

    def __init__(
        self,
        *,
        long_gap_sec: float = 240.0,
        timeout_loop_min_errors: int = 3,
        timeout_loop_min_long_gaps: int = 2,
        hard_max_consecutive_errors: int = 6,
    ) -> None:
        self.long_gap_sec = float(long_gap_sec)
        self.timeout_loop_min_errors = int(timeout_loop_min_errors)
        self.timeout_loop_min_long_gaps = int(timeout_loop_min_long_gaps)
        self.hard_max_consecutive_errors = int(hard_max_consecutive_errors)
        self.last_event_ts: float | None = None
        self.streak_start_ts: float | None = None
        self.streak_count: int = 0
        self.long_gap_count: int = 0
        self._last_error_step_idx: int | str | None = None

    def reset_streak(self, now: float) -> None:
        self.streak_count = 0
        self.long_gap_count = 0
        self.streak_start_ts = None
        self._last_error_step_idx = None
        self.last_event_ts = now

    def observe(self, parsed: dict, now: float) -> str:
        """Processes one parsed stream-json event.
        Returns a non-empty Chinese diagnostic error message if the circuit breaker trips, else ''."""
        if not isinstance(parsed, dict):
            return ""
        kind = str(parsed.get("kind") or "")
        if kind == "init":
            self.reset_streak(now)
            return ""
        if kind == "result":
            self.reset_streak(now)
            return ""
        if kind != "step_update":
            return ""

        step_type = str(parsed.get("step_type") or "").strip().lower()
        state = str(parsed.get("state") or "").strip().upper()
        tool_name = str(parsed.get("tool_name") or "").strip()
        step_idx = parsed.get("step_index")

        if step_type == "error_message":
            # Deduplicate ACTIVE + DONE notifications emitted for the same step_index
            if step_idx is not None and step_idx == self._last_error_step_idx:
                return ""
            prev_ts = self.last_event_ts if self.last_event_ts is not None else now
            gap = max(0.0, now - prev_ts)
            if self.streak_count == 0:
                self.streak_start_ts = prev_ts
            self.streak_count += 1
            if gap >= self.long_gap_sec:
                self.long_gap_count += 1
            self._last_error_step_idx = step_idx
            self.last_event_ts = now

            elapsed_min = max(0.1, (now - (self.streak_start_ts or now)) / 60.0)
            if (
                self.streak_count >= self.timeout_loop_min_errors
                and self.long_gap_count >= self.timeout_loop_min_long_gaps
            ):
                return (
                    f"连续触发云端流空闲超时重试死循环（连错 {self.streak_count} 次，其中 {self.long_gap_count} 次卡死 ≥4 分钟，已耗 {elapsed_min:.1f} 分钟），"
                    "已提前熔断避免继续空耗。常见原因：单轮读入过多大图/视频导致上下文过大，或代理长连接断流；请点击重试或切换更轻快模型。"
                )
            if self.streak_count >= self.hard_max_consecutive_errors:
                return (
                    f"连续触发 {self.streak_count} 次云端错误重试且无任何进展（已耗 {elapsed_min:.1f} 分钟），"
                    "已提前熔断。请检查代理网络稳定性后重试，或切换更轻快模型。"
                )
            return ""

        # Any real forward progress resets the error streak
        if tool_name and state not in ("ERROR", "FAILED"):
            self.reset_streak(now)
            return ""
        if step_type == "agent_response" and state in ("", "DONE", "ACTIVE"):
            self.reset_streak(now)
            return ""

        # Non-error metadata step (e.g. system_message): anchor timestamp without resetting active error streak
        if self.streak_count == 0:
            self.last_event_ts = now
        return ""


def parse_agy_models_output(stdout_text: str) -> list[dict]:
    """Parses `agy models` stdout into [{'id': ..., 'label': ...}, ...]."""
    from models.agy_config import is_banned_low_tier_model
    models: list[dict] = []
    seen: set[str] = set()
    for raw_line in str(stdout_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.lower().startswith("fetching ") or line.startswith("---"):
            continue
        if "\t" in line:
            parts = [p.strip() for p in line.split("\t", 1)]
            mid = parts[0]
            label = parts[1] if len(parts) > 1 and parts[1] else mid
        else:
            parts = re.split(r"\s{2,}", line, maxsplit=1)
            mid = parts[0].strip()
            label = parts[1].strip() if len(parts) > 1 and parts[1].strip() else mid
        if not mid or " " in mid or mid.lower() in ("id", "model", "name"):
            continue
        if is_banned_low_tier_model(mid):
            continue
        if mid not in seen:
            seen.add(mid)
            models.append({"id": mid, "label": label})
    return models


def parse_agy_mcp_list_output(stdout_text: str) -> list[dict]:
    """Parses `agy mcp list` stdout table into [{'name', 'type', 'status', 'command'}, ...]."""
    servers: list[dict] = []
    for raw_line in str(stdout_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.upper().startswith("NAME ") or line.startswith("---"):
            continue
        parts = re.split(r"\s+", line, maxsplit=3)
        if len(parts) >= 3:
            servers.append({
                "name": parts[0].strip(),
                "type": parts[1].strip(),
                "status": parts[2].strip(),
                "command": parts[3].strip() if len(parts) > 3 else "",
            })
    return servers


def _find_flowcue_mcp_command(data_dir: str) -> list[str]:
    """Determines the cleanest command to register FlowCue MCP in `agy mcp add`."""
    local_appdata = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    installed_exe = local_appdata / "Programs" / "FlowCue" / "FlowCue-MCP.exe"

    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        sibling = exe_dir / "FlowCue-MCP.exe"
        if sibling.is_file():
            return [str(sibling), "--data-dir", str(data_dir)]

    if installed_exe.is_file():
        return [str(installed_exe), "--data-dir", str(data_dir)]

    # Dev source fallback: python main.py --mcp --data-dir <data_dir>
    repo_root = Path(__file__).resolve().parent.parent
    main_py = repo_root / "main.py"
    return [sys.executable, str(main_py), "--mcp", "--data-dir", str(data_dir)]


def _quote_cli_arg_for_prompt(arg: str) -> str:
    s = str(arg or "")
    if not s or any(ch in s for ch in (' ', '\t', '"', "'")):
        return '"' + s.replace('"', '\\"') + '"'
    return s


def build_agy_assistant_setup_prompt(data_dir: str = "") -> str:
    """Builds a self-contained prompt that non-technical users can paste directly into Antigravity chat
    so Antigravity automatically installs `agy` CLI, registers FlowCue MCP, and verifies readiness."""
    clean_data_dir = str(data_dir or "").strip()
    if not clean_data_dir:
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        clean_data_dir = str(Path(appdata) / "Flow口播工具")
    mcp_cmd = _find_flowcue_mcp_command(clean_data_dir)
    mcp_cmd_str = " ".join(_quote_cli_arg_for_prompt(p) for p in mcp_cmd)
    return (
        "请帮我在本机全自动完成 FlowCue 与 Antigravity CLI (`agy`) 的安装和连接配置，"
        "我不太懂 PowerShell 和命令行，请你直接通过工具依次帮我执行并验证：\n\n"
        "1. 检查本机是否已安装 `agy`（包含 `%LOCALAPPDATA%\\agy\\bin\\agy.exe` 和系统 PATH）；\n"
        f"   如未安装，请在 PowerShell 中执行官方安装命令：`{AGY_INSTALL_PS_COMMAND}`\n"
        "   （如遇到网络超时或代理问题，请帮我自动检测本机代理并重试）；\n"
        "2. 运行 `agy --version` 确认 CLI 安装成功；\n"
        "3. 注册并启用本机 FlowCue MCP（请直接使用我电脑上的精确路径）：\n"
        f"   `agy mcp add --type stdio flowcue -- {mcp_cmd_str}`\n"
        "   `agy mcp enable flowcue`\n"
        "4. 运行 `agy mcp list` 和 `agy models` 核验 FlowCue MCP 与可用模型列表；\n"
        "   - 若提示尚未登录 Google 账号授权，请用最简单的话告诉我点击哪里完成登录；\n"
        "5. 全部配置通过后，请明确回复我：「✅ 已全部配置完成，请回到 FlowCue 点击【🩺 一键体检】即可使用」。"
    )


def _download_verified_agy_installer_script(proxy: str = "", timeout_sec: int = 30) -> tuple[bool, str, str]:
    """Downloads the official Antigravity CLI PowerShell installer script with strict HTTPS/host
    redirect verification and content sanity checks (replaces blind `irm ... | iex`).
    Returns `(ok, script_text, err_msg)`.
    """
    from urllib.parse import urljoin, urlparse
    import requests

    def _is_allowed(raw_u: str) -> bool:
        try:
            u = urlparse(str(raw_u or "").strip())
            h = (u.hostname or "").lower()
            return u.scheme.lower() == "https" and any(h == a or h.endswith("." + a) for a in AGY_INSTALL_ALLOWED_HOSTS)
        except Exception:
            return False

    clean_proxy = str(proxy or "").strip()
    with requests.Session() as sess:
        if clean_proxy:
            sess.proxies = {"http": clean_proxy, "https": clean_proxy}
        headers = {"User-Agent": "FlowCue-Agy-Installer/1.0"}
        current_url = AGY_INSTALL_SCRIPT_URL
        resp = None
        for _ in range(5):
            if not _is_allowed(current_url):
                return False, "", f"安全拦截：安装脚本重定向到了非官方域名 ({current_url[:100]})"
            r = sess.get(current_url, headers=headers, timeout=(10, max(10, int(timeout_sec))), allow_redirects=False)
            if r.status_code in (301, 302, 303, 307, 308):
                loc = (r.headers.get("Location") or "").strip()
                r.close()
                if not loc:
                    return False, "", "安装脚本重定向缺少 Location 响应头"
                current_url = urljoin(current_url, loc)
                continue
            resp = r
            break
        if resp is None:
            return False, "", "安装脚本重定向次数过多"
        try:
            if resp.status_code != 200:
                return False, "", f"官方安装脚本下载失败 (HTTP {resp.status_code})"
            raw_bytes = resp.content or b""
            if len(raw_bytes) < 64 or len(raw_bytes) > 512 * 1024:
                return False, "", f"安装脚本大小异常 ({len(raw_bytes)} bytes)"
            if b"\x00" in raw_bytes:
                return False, "", "安装脚本包含非法二进制字节"
            text = raw_bytes.decode("utf-8-sig", errors="strict")
            stripped = text.lstrip().lower()
            if stripped.startswith(("<!doctype", "<html", "<xml", "{")):
                return False, "", "下载结果是网页或报错 JSON，非有效 PowerShell 安装脚本"
            return True, text, ""
        finally:
            resp.close()


def install_agy_cli_windows(
    proxy: str = "",
    progress_cb=None,
    timeout_sec: int = 240,
) -> tuple[bool, str, str]:
    """Downloads and verifies the official Antigravity CLI installer script to a temporary file
    before executing it via PowerShell `-File` (no blind `irm | iex`, no admin rights required)
    and auto-resolves `%LOCALAPPDATA%\\agy\\bin\\agy.exe` without requiring a shell restart.
    Returns `(ok, agy_bin_path, message)`.
    """
    def _emit(line: str) -> None:
        if callable(progress_cb):
            try:
                progress_cb(str(line or "").strip())
            except Exception:
                pass

    if sys.platform != "win32":
        return False, "", "一键 PowerShell 安装仅支持 Windows，请点击「🤖 复制发给 Antigravity 帮我装」自动配置。"

    ps_exe = (
        shutil.which("powershell.exe")
        or shutil.which("powershell")
        or r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    )
    if not ps_exe or not os.path.isfile(ps_exe):
        return False, "", "未找到 Windows PowerShell，请点击「🤖 复制发给 Antigravity 帮我装」让 AI 帮你完成配置。"

    env = os.environ.copy()
    clean_proxy = str(proxy or "").strip()
    if clean_proxy:
        env["HTTP_PROXY"] = clean_proxy
        env["HTTPS_PROXY"] = clean_proxy
        env["http_proxy"] = clean_proxy
        env["https_proxy"] = clean_proxy

    _emit("⏳ 正在从官方源下载并校验 Antigravity CLI 安装脚本...")
    try:
        dl_ok, script_text, dl_err = _download_verified_agy_installer_script(proxy=clean_proxy)
    except Exception as dl_exc:
        dl_ok, script_text, dl_err = False, "", str(dl_exc)
    if not dl_ok:
        return (
            False,
            "",
            f"下载或校验官方安装脚本失败：{dl_err}。建议检查网络/代理，或点击「🤖 复制发给 Antigravity 帮我装」。",
        )

    import tempfile
    tmp_ps1 = ""
    output_lines: list[str] = []
    try:
        fd, tmp_ps1 = tempfile.mkstemp(prefix="flowcue_agy_install_", suffix=".ps1")
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="\r\n") as fh:
            fh.write("$ErrorActionPreference = 'Stop'\r\n")
            fh.write("[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12\r\n")
            fh.write(script_text)

        cmd = [
            ps_exe,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            tmp_ps1,
        ]
        _emit("⏳ 校验通过，正在运行官方安装脚本安装 Antigravity CLI (agy)...")
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=_SUBPROCESS_FLAGS,
        )
        deadline = time.monotonic() + max(30, int(timeout_sec or 240))
        assert proc.stdout is not None
        while True:
            line = proc.stdout.readline()
            if line:
                txt = line.strip()
                if txt:
                    output_lines.append(txt)
                    if len(output_lines) > 80:
                        output_lines = output_lines[-80:]
                    _emit(txt[:160])
            elif proc.poll() is not None:
                break
            else:
                if time.monotonic() > deadline:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    return (
                        False,
                        "",
                        "安装超时（可能是网络较慢或未开代理）。可在下方填好下载代理后重试，或点击「🤖 复制发给 Antigravity 帮我装」。",
                    )
                time.sleep(0.15)
        rc = proc.wait(timeout=10)
    except Exception as exc:
        return (
            False,
            "",
            f"启动安装程序失败：{exc}。建议点击「🤖 复制发给 Antigravity 帮我装」由 AI 直接帮你配置。",
        )
    finally:
        if tmp_ps1:
            try:
                if os.path.exists(tmp_ps1):
                    os.remove(tmp_ps1)
            except OSError:
                pass

    agy_bin = resolve_agy_binary("")
    if agy_bin:
        _emit(f"✅ 安装成功：{agy_bin}")
        return True, agy_bin, f"已自动安装 Antigravity CLI：{agy_bin}"

    tail = " | ".join(output_lines[-3:]) if output_lines else f"退出码 {rc}"
    return (
        False,
        "",
        f"自动安装未检测到 agy.exe（{tail[:220]}）。建议检查网络/代理，或点「🤖 复制发给 Antigravity 帮我装」粘贴给 Antigravity 自动搞定。",
    )


def launch_agy_login_terminal(agy_bin: str = "") -> tuple[bool, str]:
    """Opens a visible terminal running `agy` so first-time users can finish browser OAuth login with one click."""
    bin_path = resolve_agy_binary(agy_bin)
    if not bin_path:
        return False, "尚未安装 Antigravity CLI (agy)，请先点击「⬇️ 一键自动安装」或「🤖 复制发给 Antigravity 帮我装」。"

    if sys.platform != "win32":
        return False, f"请在终端运行：{bin_path}"

    ps_exe = (
        shutil.which("powershell.exe")
        or shutil.which("powershell")
        or r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    )
    banner = (
        "Write-Host '==================================================' -ForegroundColor Cyan; "
        "Write-Host ' FlowCue - Antigravity CLI 登录授权向导' -ForegroundColor Green; "
        "Write-Host ' 请按屏幕提示在浏览器中完成 Google 账号授权登录。' -ForegroundColor Yellow; "
        "Write-Host ' 登录成功后直接关闭本窗口，回到 FlowCue 点【一键体检】即可！' -ForegroundColor Yellow; "
        "Write-Host '==================================================' -ForegroundColor Cyan; "
        "& $env:FLOWCUE_AGY_BIN"
    )
    ps_env = os.environ.copy()
    ps_env["FLOWCUE_AGY_BIN"] = bin_path
    try:
        create_new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
        subprocess.Popen(
            [ps_exe, "-NoExit", "-ExecutionPolicy", "Bypass", "-Command", banner],
            env=ps_env,
            creationflags=create_new_console,
        )
        return True, "已弹出 Antigravity 登录窗口：请在浏览器完成登录授权后关闭黑框，再回到 FlowCue 点击「🩺 一键体检」。"
    except Exception as exc:
        return False, f"无法打开登录窗口：{exc}"


def probe_agy_environment(config: dict | None = None) -> dict:
    """Checks agy binary availability, version, FlowCue MCP registration, and available models."""
    cfg = normalize_agy_config(config or {})
    agy_bin = resolve_agy_binary(cfg.get("agy_cli_path", ""))
    result = {
        "ok": False,
        "agy_bin": agy_bin,
        "version": "",
        "mcp_servers": [],
        "flowcue_mcp_registered": False,
        "flowcue_mcp_enabled": False,
        "models": [],
        "needs_install": False,
        "needs_login": False,
        "error": "",
    }
    if not agy_bin:
        result["needs_install"] = True
        result["error"] = (
            "尚未安装 Antigravity CLI (agy)。请点击上方「⬇️ 一键自动安装并接入」；"
            "若安装受阻，点「🤖 复制发给 Antigravity 帮我装」粘贴到 Antigravity 对话框即可全自动配好。"
        )
        return result

    # 1. Version
    try:
        r_ver = subprocess.run(
            [agy_bin, "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=_SUBPROCESS_FLAGS,
        )
        if r_ver.returncode != 0:
            result["error"] = f"agy --version 返回失败: {(r_ver.stderr or r_ver.stdout).strip()[:200]}"
            return result
        result["version"] = (r_ver.stdout or "").strip().splitlines()[0].strip() if (r_ver.stdout or "").strip() else "unknown"
    except Exception as e:
        result["error"] = f"无法运行 agy: {e}"
        return result

    # 2. MCP list
    try:
        r_mcp = subprocess.run(
            [agy_bin, "mcp", "list"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=_SUBPROCESS_FLAGS,
        )
        if r_mcp.returncode == 0:
            servers = parse_agy_mcp_list_output(r_mcp.stdout)
            result["mcp_servers"] = servers
            for srv in servers:
                if srv["name"].lower() == "flowcue":
                    result["flowcue_mcp_registered"] = True
                    result["flowcue_mcp_enabled"] = (srv["status"].lower() == "enabled")
                    break
    except Exception:
        pass

    # 3. Models list
    try:
        r_mod = subprocess.run(
            [agy_bin, "models"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
            creationflags=_SUBPROCESS_FLAGS,
        )
        if r_mod.returncode == 0:
            result["models"] = parse_agy_models_output(r_mod.stdout)
        else:
            err_txt = (r_mod.stderr or r_mod.stdout or "").strip()
            result["needs_login"] = True
            if err_txt:
                result["error"] = f"尚未完成账号登录授权（请点击上方「🔑 一键登录授权」在浏览器登录后重新体检）: {err_txt[:180]}"
            else:
                result["error"] = "拉取模型列表失败，请点击上方「🔑 一键登录授权」完成后重新体检。"
    except Exception as e:
        result["error"] = f"查询 agy models 异常: {e}"

    result["ok"] = bool(result["version"]) and not result["error"]
    return result


def list_agy_models(config: dict | None = None) -> tuple[bool, list[dict], str]:
    """Fetches live model list via `agy models`."""
    cfg = normalize_agy_config(config or {})
    agy_bin = resolve_agy_binary(cfg.get("agy_cli_path", ""))
    if not agy_bin:
        return False, [], "未找到 Antigravity CLI (agy)"
    try:
        res = subprocess.run(
            [agy_bin, "models"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
            creationflags=_SUBPROCESS_FLAGS,
        )
        if res.returncode != 0:
            return False, [], (res.stderr or res.stdout or "agy models 失败").strip()[:240]
        models = parse_agy_models_output(res.stdout)
        return True, models, ""
    except Exception as e:
        return False, [], str(e)


def register_flowcue_mcp_in_agy(agy_bin: str, data_dir: str) -> tuple[bool, str]:
    """Registers FlowCue MCP into `agy` via `agy mcp add --type stdio flowcue -- <cmd...>`."""
    bin_path = resolve_agy_binary(agy_bin)
    if not bin_path:
        return False, "未找到 Antigravity CLI (agy)"
    mcp_cmd = _find_flowcue_mcp_command(data_dir)
    cmd = [bin_path, "mcp", "add", "--type", "stdio", "flowcue", "--", *mcp_cmd]
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            creationflags=_SUBPROCESS_FLAGS,
        )
        if res.returncode == 0:
            # Ensure enabled
            subprocess.run(
                [bin_path, "mcp", "enable", "flowcue"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10,
                creationflags=_SUBPROCESS_FLAGS,
            )
            return True, f"已成功接入 FlowCue MCP: {' '.join(mcp_cmd)}"
        err = (res.stderr or res.stdout or "").strip()
        return False, f"注册 FlowCue MCP 失败: {err[:300]}"
    except Exception as e:
        return False, f"注册 FlowCue MCP 异常: {e}"


def parse_stream_json_line(line: str) -> dict | None:
    """Parses one NDJSON line emitted by `agy --output-format stream-json`."""
    raw = str(line or "").strip()
    if not raw or not raw.startswith("{"):
        return None
    try:
        obj = json.loads(raw)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None

    ev = str(obj.get("event") or obj.get("type") or "").strip().lower()
    if ev == "init":
        init_body = obj.get("init") if isinstance(obj.get("init"), dict) else obj
        return {
            "kind": "init",
            "conversation_id": str(obj.get("conversation_id") or init_body.get("conversation_id") or ""),
            "summary": "🚀 Antigravity 会话已初始化",
        }

    if ev == "step_update":
        su = obj.get("step_update") if isinstance(obj.get("step_update"), dict) else obj
        step_type = str(su.get("step_type") or "").strip()
        state = str(su.get("state") or "").strip()
        tool_name = str(su.get("tool_name") or su.get("name") or "").strip()
        text_delta = str(su.get("text_delta") or su.get("text") or "").strip()
        err_detail = str(su.get("error") or su.get("message") or "").strip()
        step_idx = su.get("step_index")
        usage = su.get("usage") if isinstance(su.get("usage"), dict) else {}

        summary = ""
        if tool_name:
            summary = f"🔧 调用工具: {tool_name}" + (f" ({state})" if state else "")
        elif step_type == "agent_response" and text_delta:
            snippet = text_delta.splitlines()[0][:80]
            summary = f"💬 AI: {snippet}"
        elif step_type and step_type != "user_input":
            summary = f"⚙️ 阶段步骤 #{step_idx}: {step_type}" + (f" [{state}]" if state else "")
            if step_type.lower() == "error_message":
                extra_err = (err_detail or text_delta).splitlines()[0][:120] if (err_detail or text_delta) else ""
                if extra_err:
                    summary += f" — {extra_err}"
        return {
            "kind": "step_update",
            "conversation_id": str(su.get("conversation_id") or ""),
            "step_index": step_idx,
            "step_type": step_type,
            "state": state,
            "tool_name": tool_name,
            "text_delta": text_delta,
            "usage": usage,
            "summary": summary,
        }

    if ev == "result":
        res = obj.get("result") if isinstance(obj.get("result"), dict) else obj
        status = str(res.get("status") or "").strip().upper()
        resp_text = str(res.get("response") or "").strip()
        err_text = str(res.get("error") or "").strip()
        dur = float(res.get("duration_seconds") or 0.0)
        usage = res.get("usage") if isinstance(res.get("usage"), dict) else {}
        return {
            "kind": "result",
            "conversation_id": str(res.get("conversation_id") or ""),
            "status": status,
            "response": resp_text,
            "error": err_text,
            "duration_seconds": dur,
            "usage": usage,
            "summary": (
                f"✅ Antigravity 执行完成 ({dur:.1f}s)"
                if status in ("SUCCESS", "OK", "COMPLETED", "") and not err_text
                else f"❌ Antigravity 返回状态 {status}: {err_text or resp_text[:120]}"
            ),
        }

    # Generic fallback for any error/message event
    if obj.get("error"):
        return {"kind": "error", "error": str(obj.get("error")), "summary": f"❌ {obj.get('error')}"}
    return {"kind": "other", "raw": obj, "summary": ""}


def _kill_process_tree(proc: subprocess.Popen | None) -> None:
    """Safely terminates a child process (and its process tree on Windows)."""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=8,
                creationflags=_SUBPROCESS_FLAGS,
            )
        else:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


class AgyRunnerManager(QObject):
    """Global concurrent Antigravity CLI job scheduler shared across FlowCue tabs."""

    job_updated = pyqtSignal(dict)          # snapshot of job dict
    job_log = pyqtSignal(str, str)          # (job_id, log_line)
    job_finished = pyqtSignal(dict)         # final snapshot of job dict
    queue_changed = pyqtSignal(int, int)    # (running_count, queued_count)

    def __init__(self, data_dir: str | Path, parent=None, *, runner_hook=None):
        """
        Args:
            data_dir: FlowCue persistent config directory (%APPDATA%\\Flow口播工具)
            runner_hook: Optional callable(job_dict, is_cancelled_cb, log_cb) -> (ok, response, err)
                         used by automated unit tests to inject deterministic mock execution.
        """
        super().__init__(parent)
        self.data_dir = str(data_dir)
        self._runner_hook = runner_hook
        self._lock = threading.RLock()
        self._jobs: dict[str, dict] = {}
        self._job_order: list[str] = []
        self._queue: list[str] = []
        self._active_project_keys: set[str] = set()
        self._active_task_codes: set[str] = set()
        self._completed_analyze_keys: set[str] = set()
        self._completed_analyze_codes: set[str] = set()
        self._active_procs: dict[str, subprocess.Popen] = {}
        self._cancel_flags: set[str] = set()
        self._worker_threads: dict[str, threading.Thread] = {}
        self._config: dict = load_agy_config(self.data_dir)

    # ──────────────────────────────── Config
    def get_config(self) -> dict:
        with self._lock:
            self._config = load_agy_config(self.data_dir)
            return dict(self._config)

    def update_config(self, new_cfg: dict) -> dict:
        with self._lock:
            merged = load_agy_config(self.data_dir)
            if isinstance(new_cfg, dict):
                merged.update(new_cfg)
            saved = save_agy_config(self.data_dir, merged)
            self._config = dict(saved)
        # Concurrency ceiling may have increased -> dispatch queued jobs immediately
        self._dispatch_pending()
        return dict(saved)

    def max_concurrency(self) -> int:
        cfg = self.get_config()
        return max(MIN_CONCURRENCY, min(MAX_CONCURRENCY, int(cfg.get("max_concurrency", 1))))

    # ──────────────────────────────── Introspection
    _TASK_CODE_RE = re.compile(r"^([A-Za-z]{1,6}\d{2,10})(?:[-_\s]|$)")

    @classmethod
    def _extract_task_code(cls, project_name: str, context: dict | None = None) -> str:
        if isinstance(context, dict):
            intake = context.get("intake")
            if isinstance(intake, dict):
                tc = str(intake.get("task_code") or "").strip()
                if tc:
                    return tc.upper()
            tc_direct = str(context.get("task_code") or "").strip()
            if tc_direct:
                return tc_direct.upper()
        raw = str(project_name or "").strip()
        if not raw:
            return ""
        m = cls._TASK_CODE_RE.match(raw)
        return m.group(1).upper() if m else ""

    @staticmethod
    def _same_project(job: dict, pkey: str, tcode: str, pname_low: str = "") -> bool:
        if pkey and job.get("project_key") == pkey:
            return True
        if tcode and job.get("task_code") == tcode:
            return True
        if pname_low and str(job.get("project_name") or "").strip().lower() == pname_low:
            return True
        return False

    @staticmethod
    def _project_key(project_name: str, project_dir: str = "") -> str:
        base = str(project_dir or "").strip() or str(project_name or "").strip()
        if not base:
            return ""
        try:
            if os.path.isabs(base) or os.path.exists(base):
                return os.path.normcase(str(Path(base).resolve()))
        except Exception:
            pass
        return os.path.normcase(base)

    def _snapshot(self, job: dict) -> dict:
        snap = dict(job)
        snap["logs"] = list(job.get("logs") or [])
        snap["context"] = dict(job.get("context") or {})
        return snap

    def list_jobs(self) -> list[dict]:
        with self._lock:
            return [self._snapshot(self._jobs[jid]) for jid in reversed(self._job_order) if jid in self._jobs]

    def get_job(self, job_id: str) -> dict | None:
        with self._lock:
            j = self._jobs.get(job_id)
            return self._snapshot(j) if j else None

    def get_counts(self) -> tuple[int, int]:
        with self._lock:
            running = sum(1 for j in self._jobs.values() if j["status"] in ("downloading", "running"))
            queued = sum(1 for j in self._jobs.values() if j["status"] == "queued")
            return running, queued

    def get_active_job_for_project(self, project_name: str, project_dir: str = "") -> dict | None:
        pkey = self._project_key(project_name, project_dir)
        pname_low = str(project_name or "").strip().lower()
        tcode = self._extract_task_code(project_name)
        with self._lock:
            running_hit = None
            queued_hit = None
            queued_for_proj = 0
            for jid in self._job_order:
                j = self._jobs.get(jid)
                if not j or j["status"] not in ("queued", "downloading", "running"):
                    continue
                if self._same_project(j, pkey, tcode, pname_low):
                    if j["status"] in ("downloading", "running"):
                        running_hit = j
                    elif j["status"] == "queued":
                        queued_for_proj += 1
                        if queued_hit is None:
                            queued_hit = j
            chosen = running_hit or queued_hit
            if not chosen:
                return None
            snap = self._snapshot(chosen)
            snap["queue_position"] = (
                (self._queue.index(chosen["job_id"]) + 1)
                if chosen["status"] == "queued" and chosen["job_id"] in self._queue
                else 0
            )
            snap["project_queued_count"] = queued_for_proj
            return snap

    def get_project_queue_state(self, project_name: str, project_dir: str = "") -> dict | None:
        """Returns active/queued job state (with 1-based queue_position) for a project."""
        return self.get_active_job_for_project(project_name, project_dir)

    def is_project_busy(self, project_name: str, project_dir: str = "") -> bool:
        return self.get_active_job_for_project(project_name, project_dir) is not None

    def handle_project_renamed(self, old_name: str, new_name: str, new_dir: str = "") -> None:
        """Keeps active/recent job metadata aligned when Step 2 renames a project."""
        old_low = str(old_name or "").strip().lower()
        if not old_low or not new_name:
            return
        with self._lock:
            for j in self._jobs.values():
                if j["project_name"].lower() == old_low:
                    old_key = j["project_key"]
                    j["project_name"] = new_name
                    if new_dir:
                        j["project_dir"] = new_dir
                        j["context"]["project_dir"] = new_dir
                    j["context"]["project_name"] = new_name
                    new_key = self._project_key(new_name, j.get("project_dir", ""))
                    if old_key in self._active_project_keys:
                        self._active_project_keys.discard(old_key)
                        self._active_project_keys.add(new_key)
                    j["project_key"] = new_key

    # ──────────────────────────────── Enqueue / Control
    def submit_stage(
        self,
        stage: str,
        project_name: str,
        *,
        project_dir: str = "",
        context: dict | None = None,
        deduplicate: bool = True,
        force_rerun: bool = False,
    ) -> dict:
        """Enqueues an Antigravity CLI stage job and dispatches immediately if capacity allows.
        Deduplicates by BOTH normalized project_dir AND task_code (e.g. T000055), preventing
        renamed / '-2' duplicate shells or already-completed Step 2 projects from queuing again.
        """
        if stage not in STAGE_META:
            raise ValueError(f"不支持的阶段: {stage}")
        pname = str(project_name or "").strip()
        if not pname:
            raise ValueError("项目名称不能为空")

        ctx = dict(context or {})
        ctx.setdefault("project_name", pname)
        if project_dir:
            ctx.setdefault("project_dir", str(project_dir))
        ctx.setdefault("today_date", datetime.now().strftime("%Y-%m-%d"))

        cfg = self.get_config()
        if self._runner_hook is None:
            agy_bin = resolve_agy_binary(cfg.get("agy_cli_path", ""))
            if not agy_bin:
                raise RuntimeError(
                    "尚未找到 Antigravity CLI (agy)。请先点击顶部「🤖 AI引擎」检查安装路径。"
                )

        batch_dedup_key = str(ctx.get("batch_dedup_key") or "").strip()
        if batch_dedup_key:
            pkey = f"batch:{batch_dedup_key}"
            tcode = ""
        else:
            pkey = self._project_key(pname, str(ctx.get("project_dir") or ""))
            tcode = self._extract_task_code(pname, ctx)
        if deduplicate:
            with self._lock:
                # 1. 强去重：同项目（同目录 或 同任务编号）同阶段正在运行/下载/排队 -> 绝不重复入队
                for j in self._jobs.values():
                    if (
                        j["stage"] == stage
                        and j["status"] in ("queued", "downloading", "running")
                        and self._same_project(j, pkey, tcode)
                    ):
                        snap_dup = self._snapshot(j)
                        snap_dup["already_queued"] = True
                        snap_dup["dedup_reason"] = "active_same_stage"
                        return snap_dup

                # 2. 步2（首次分析+写资产）已完成防重：同目录或同任务编号已完成步2（且已成功脱离「待分析」改名）时，禁止再次重复排队重跑！
                # 若前一次步2虽退出但仍叫「待分析」，允许在原项目上原地增量续补！
                if stage in _ANALYZE_STAGES and not force_rerun:
                    for j in reversed([self._jobs[jid] for jid in self._job_order if jid in self._jobs]):
                        if (
                            j["stage"] in _ANALYZE_STAGES
                            and j["status"] == "done"
                            and ("待分析" not in str(j.get("project_name") or ""))
                            and self._same_project(j, pkey, tcode)
                        ):
                            snap_done = self._snapshot(j)
                            snap_done["already_queued"] = True
                            snap_done["already_done"] = True
                            snap_done["dedup_reason"] = "already_done"
                            return snap_done
                    if (
                        (pkey and pkey in self._completed_analyze_keys)
                        or (tcode and tcode in self._completed_analyze_codes)
                    ):
                        return {
                            "job_id": "",
                            "stage": stage,
                            "stage_label": get_stage_label(stage),
                            "stage_short": get_stage_short_label(stage),
                            "project_name": pname,
                            "task_code": tcode,
                            "status": "done",
                            "already_queued": True,
                            "already_done": True,
                            "dedup_reason": "already_done",
                        }

        job_id = f"agy_{datetime.now().strftime('%H%M%S')}_{uuid.uuid4().hex[:6]}"
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        stage_label = str(ctx.get("stage_label_override") or "").strip() or get_stage_label(stage)
        stage_short = str(ctx.get("stage_short_override") or "").strip() or get_stage_short_label(stage)
        if stage == "plan_story_videos" and not str(ctx.get("stage_label_override") or "").strip():
            orch_src = str(ctx.get("orchestrate_source") or "").strip().lower()
            if orch_src == "assets":
                stage_label = "步骤6·AI编排视频(绿幕资产)"
                stage_short = "AI编排视频(绿幕资产)"
            elif orch_src == "keyframes":
                stage_label = "步骤6·AI编排视频(关键帧)"
                stage_short = "AI编排视频(关键帧)"

        eff_model, eff_effort = resolve_stage_model_and_effort(stage, cfg)
        job = {
            "job_id": job_id,
            "stage": stage,
            "stage_label": stage_label,
            "stage_short": stage_short,
            "step": STAGE_META[stage]["step"],
            "scope": STAGE_META[stage]["scope"],
            "project_name": pname,
            "project_dir": str(ctx.get("project_dir") or ""),
            "project_key": pkey,
            "task_code": tcode,
            "model": eff_model,
            "effort": eff_effort,
            "status": "queued",  # queued | downloading | running | done | failed | cancelled
            "status_text": "⏳ 排队等待执行...",
            "conversation_id": "",
            "response_summary": "",
            "error": "",
            "log_file": "",
            "logs": [],
            "context": ctx,
            "created_at": now_str,
            "started_at": "",
            "finished_at": "",
            "elapsed_sec": 0.0,
        }

        with self._lock:
            self._jobs[job_id] = job
            self._job_order.append(job_id)
            self._queue.append(job_id)
            snap = self._snapshot(job)

        self.job_updated.emit(snap)
        self._emit_counts()
        self._dispatch_pending()
        return snap

    def cancel_job(self, job_id: str) -> bool:
        """Cancels a queued or running job."""
        proc_to_kill = None
        snap = None
        was_queued = False
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return False
            if job["status"] in ("done", "failed", "cancelled"):
                return False
            self._cancel_flags.add(job_id)
            if job["status"] == "queued":
                was_queued = True
                if job_id in self._queue:
                    self._queue.remove(job_id)
                job["status"] = "cancelled"
                job["status_text"] = "⏹ 已取消排队"
                job["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                snap = self._snapshot(job)
            else:
                job["status_text"] = "⏹ 正在停止任务..."
                proc_to_kill = self._active_procs.get(job_id)
                snap = self._snapshot(job)

        if proc_to_kill is not None:
            _kill_process_tree(proc_to_kill)
        if snap:
            self.job_updated.emit(snap)
            if was_queued:
                self.job_finished.emit(snap)
        self._emit_counts()
        return True

    def retry_job(self, job_id: str) -> dict | None:
        """Re-submits a failed or cancelled job with the same stage and context.
        If the previous failure was an `agy` print_timeout with a captured conversation_id,
        automatically attaches `resume_conversation_id` so retrying picks up where it left off!
        """
        orig = self.get_job(job_id)
        if not orig:
            return None
        ctx = dict(orig.get("context") or {})
        conv_id = str(orig.get("conversation_id") or "").strip()
        if conv_id and is_print_timeout_error(orig.get("error", "")):
            ctx["resume_conversation_id"] = conv_id
        else:
            ctx.pop("resume_conversation_id", None)
        return self.submit_stage(
            orig["stage"],
            orig["project_name"],
            project_dir=orig.get("project_dir", ""),
            context=ctx,
            force_rerun=(orig.get("status") in ("failed", "cancelled")),
        )

    def clear_finished_jobs(self) -> int:
        """Removes completed/failed/cancelled history entries from the queue view while keeping active/queued jobs."""
        removed = 0
        with self._lock:
            keep_ids = []
            for jid in self._job_order:
                j = self._jobs.get(jid)
                if not j:
                    continue
                if j["status"] in ("done", "failed", "cancelled"):
                    self._jobs.pop(jid, None)
                    removed += 1
                else:
                    keep_ids.append(jid)
            self._job_order = keep_ids
        if removed:
            self._emit_counts()
        return removed

    def deduplicate_queued_jobs(self) -> int:
        """Cancels redundant queued jobs that duplicate an already running or earlier queued (project/task_code, stage)."""
        to_cancel: list[str] = []
        with self._lock:
            seen_keys: set[tuple[str, str]] = set()
            seen_codes: set[tuple[str, str]] = set()
            for j in self._jobs.values():
                if j["status"] in ("downloading", "running"):
                    if j.get("project_key"):
                        seen_keys.add((j["project_key"], j["stage"]))
                    if j.get("task_code"):
                        seen_codes.add((j["task_code"], j["stage"]))
            for jid in list(self._queue):
                j = self._jobs.get(jid)
                if not j or j["status"] != "queued":
                    continue
                pk_pair = (j.get("project_key") or "", j["stage"])
                tc_pair = (j.get("task_code") or "", j["stage"])
                is_dup = (pk_pair[0] and pk_pair in seen_keys) or (tc_pair[0] and tc_pair in seen_codes)
                if is_dup:
                    to_cancel.append(jid)
                else:
                    if pk_pair[0]:
                        seen_keys.add(pk_pair)
                    if tc_pair[0]:
                        seen_codes.add(tc_pair)
        for jid in to_cancel:
            self.cancel_job(jid)
        return len(to_cancel)

    def stop_all(self) -> None:
        """Cancels all queued and running Antigravity CLI jobs safely (e.g., on app close)."""
        with self._lock:
            active_ids = [
                jid for jid, j in self._jobs.items()
                if j["status"] in ("queued", "downloading", "running")
            ]
        for jid in active_ids:
            self.cancel_job(jid)
        # Brief wait for worker threads to release subprocesses
        with self._lock:
            threads = list(self._worker_threads.values())
        for th in threads:
            if th.is_alive():
                th.join(timeout=2.5)

    def _emit_counts(self) -> None:
        r, q = self.get_counts()
        self.queue_changed.emit(r, q)

    def _dispatch_pending(self) -> None:
        """Starts as many queued jobs as concurrency limit and per-project locks allow."""
        to_start: list[str] = []
        with self._lock:
            limit = max(MIN_CONCURRENCY, min(MAX_CONCURRENCY, int(self._config.get("max_concurrency", 1))))
            running_cnt = sum(1 for j in self._jobs.values() if j["status"] in ("downloading", "running"))

            remaining: list[str] = []
            for jid in self._queue:
                job = self._jobs.get(jid)
                if not job or job["status"] != "queued":
                    continue
                tcode = str(job.get("task_code") or "")
                code_busy = bool(tcode and tcode in self._active_task_codes)
                if running_cnt < limit and job["project_key"] not in self._active_project_keys and not code_busy:
                    self._active_project_keys.add(job["project_key"])
                    if tcode:
                        self._active_task_codes.add(tcode)
                    job["status"] = "running"
                    job["started_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    job["status_text"] = "🚀 正在准备启动 Antigravity..."
                    running_cnt += 1
                    to_start.append(jid)
                else:
                    remaining.append(jid)
            self._queue = remaining

        for jid in to_start:
            th = threading.Thread(
                target=self._run_job_thread,
                args=(jid,),
                name=f"AgyJob-{jid}",
                daemon=True,
            )
            with self._lock:
                self._worker_threads[jid] = th
            th.start()

        if to_start:
            self._emit_counts()

    # ──────────────────────────────── Worker Execution
    def _append_log(self, job_id: str, line: str, *, status_text: str = "", log_fh=None) -> None:
        clean_line = str(line or "").rstrip("\r\n")
        if not clean_line:
            return
        ts_line = f"[{datetime.now().strftime('%H:%M:%S')}] {clean_line}"
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            logs = job["logs"]
            logs.append(ts_line)
            if len(logs) > 600:
                del logs[: len(logs) - 600]
            if status_text:
                job["status_text"] = status_text
            snap = self._snapshot(job)
        if log_fh is not None:
            try:
                log_fh.write(ts_line + "\n")
                log_fh.flush()
            except Exception:
                pass
        self.job_log.emit(job_id, ts_line)
        if status_text:
            self.job_updated.emit(snap)

    def _is_cancelled(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._cancel_flags

    def _prepare_log_dir(self, job: dict) -> Path:
        # 始终把运行期实时日志写入 data_dir/agy_logs，严禁在 project_dir 内持有打开的 log_fh，
        # 否则 Windows 上执行步2原子重命名 project_dir 时会触发 WinError 32 目录被占用！
        cand = Path(self.data_dir) / "agy_logs"
        cand.mkdir(parents=True, exist_ok=True)
        return cand

    def _archive_log_to_project(self, job_id: str, src_log: Path) -> None:
        """Best-effort copies finished log into the final (post-rename) project's 01_剧本与分镜/agy_logs/ after closing handles."""
        if not src_log or not src_log.is_file():
            return
        with self._lock:
            job = self._jobs.get(job_id)
            pdir = str((job or {}).get("project_dir") or "").strip()
            scope = str((job or {}).get("scope") or "").strip()
        if not pdir or not os.path.isdir(pdir) or scope not in ("gpt", "story"):
            return
        try:
            dst_dir = Path(pdir) / "01_剧本与分镜" / "agy_logs"
            dst_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src_log), str(dst_dir / src_log.name))
        except Exception:
            pass

    def _run_job_thread(self, job_id: str) -> None:
        t0 = time.monotonic()
        log_fh = None
        try:
            with self._lock:
                job = self._jobs[job_id]
                snap_init = self._snapshot(job)
                cfg = dict(self._config)
            self.job_updated.emit(snap_init)

            log_dir = self._prepare_log_dir(snap_init)
            ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
            log_file = log_dir / f"{ts_tag}_{snap_init['stage']}_{job_id}.log"
            with self._lock:
                self._jobs[job_id]["log_file"] = str(log_file)
            log_fh = open(log_file, "a", encoding="utf-8")

            self._append_log(
                job_id,
                f"▶ 开始任务 [{snap_init['stage_label']}] 项目：{snap_init['project_name']} (模型: {cfg.get('model') or '默认'})",
                status_text=f"🚀 正在启动：{snap_init['stage_short']}",
                log_fh=log_fh,
            )

            # Hook for deterministic tests
            if self._runner_hook is not None:
                ok, resp, err = self._runner_hook(
                    self.get_job(job_id),
                    lambda: self._is_cancelled(job_id),
                    lambda msg: self._append_log(job_id, msg, status_text=msg, log_fh=log_fh),
                )
                self._finalize_job(job_id, ok=ok, response=resp, error=err, elapsed=time.monotonic() - t0, log_fh=log_fh)
                return

            # Step 2 automatic pre-download hook (Facebook / Instagram / TikTok / Google Drive / local)
            ctx = dict(snap_init.get("context") or {})
            intake = ctx.get("intake") if isinstance(ctx.get("intake"), dict) else {}
            ref_url = str(ctx.get("ref_url") or intake.get("ref_url") or "").strip()
            existing_ref = str(ctx.get("ref_video_path") or intake.get("ref_video_path") or "").strip()

            if snap_init["stage"] in _ANALYZE_STAGES and ref_url and not (existing_ref and os.path.isfile(existing_ref)):
                with self._lock:
                    self._jobs[job_id]["status"] = "downloading"
                    self._jobs[job_id]["status_text"] = "📥 正在预下载参考视频..."
                    snap_dl = self._snapshot(self._jobs[job_id])
                self.job_updated.emit(snap_dl)
                self._append_log(job_id, f"📥 检测到参考视频链接，开始通过 FlowCue 预下载: {ref_url}", log_fh=log_fh)

                target_script_dir = (
                    Path(snap_init["project_dir"]) / "01_剧本与分镜"
                    if snap_init.get("project_dir")
                    else log_dir
                )
                dl_res = download_reference_video(
                    ref_url,
                    target_script_dir,
                    cookies_file=cfg.get("ref_download_cookies_file", ""),
                    proxy=cfg.get("ref_download_proxy", ""),
                    progress_cb=lambda m: self._append_log(job_id, m, status_text=m, log_fh=log_fh),
                    is_cancelled_cb=lambda: self._is_cancelled(job_id),
                )
                if self._is_cancelled(job_id):
                    self._finalize_job(job_id, ok=False, response="", error="任务已取消", cancelled=True, elapsed=time.monotonic() - t0, log_fh=log_fh)
                    return
                if not dl_res.get("ok"):
                    self._finalize_job(
                        job_id,
                        ok=False,
                        response="",
                        error=f"参考视频预下载失败：{dl_res.get('error') or '未知错误'}",
                        elapsed=time.monotonic() - t0,
                        log_fh=log_fh,
                    )
                    return

                ctx["ref_video_path"] = dl_res["video_path"]
                # Persist ref_video_path into project_intake.json if project_dir exists
                if snap_init.get("project_dir"):
                    intake_file = Path(snap_init["project_dir"]) / "project_intake.json"
                    if intake_file.is_file():
                        try:
                            idata = json.loads(intake_file.read_text(encoding="utf-8"))
                            if isinstance(idata, dict):
                                idata["ref_video_path"] = dl_res["video_path"]
                                idata["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                intake_file.write_text(json.dumps(idata, ensure_ascii=False, indent=2), encoding="utf-8")
                        except Exception:
                            pass

                with self._lock:
                    self._jobs[job_id]["status"] = "running"
                    self._jobs[job_id]["context"] = dict(ctx)

            if self._is_cancelled(job_id):
                self._finalize_job(job_id, ok=False, response="", error="任务已取消", cancelled=True, elapsed=time.monotonic() - t0, log_fh=log_fh)
                return

            # Build prompt (guard Windows CLI arg length limit)
            if snap_init["stage"] in _ANALYZE_STAGES:
                ctx["existing_artifacts"] = inspect_step2_existing_artifacts(
                    str(ctx.get("project_dir") or ""),
                    existing_assets_count=int(ctx.get("existing_assets_count") or 0),
                )
            from models.agy_config import resolve_skills_dir, resolve_stage_skill_entries
            stage_skill_entries = resolve_stage_skill_entries(snap_init["stage"], cfg)
            valid_skills = [e for e in stage_skill_entries if e.get("exists")]
            missing_skills = [e for e in stage_skill_entries if not e.get("exists")]
            if valid_skills:
                names_str = ", ".join(str(e.get("name") or e.get("folder_name") or e.get("id")) for e in valid_skills)
                self._append_log(job_id, f"🧩 本环节加载技能 ({len(valid_skills)} 个): {names_str}", log_fh=log_fh)
            if missing_skills:
                miss_str = ", ".join(str(e.get("skill_md_path") or e.get("id")) for e in missing_skills)
                self._append_log(job_id, f"⚠️ 以下已绑定技能文件未找到: {miss_str}", log_fh=log_fh)

            prompt_text = build_stage_prompt(snap_init["stage"], ctx, agy_config=cfg)
            prompt_file = log_dir / f"{ts_tag}_{snap_init['stage']}_{job_id}_prompt.md"
            prompt_file.write_text(prompt_text, encoding="utf-8")
            cli_prompt = (
                prompt_text
                if len(prompt_text) <= _PROMPT_CLI_CHAR_LIMIT
                else (
                    f"请立即读取完整任务指令文件 `{prompt_file}`，并严格按其中全部步骤自动调用工具与 FlowCue MCP 执行完毕，"
                    f"不要停下来询问确认。"
                )
            )

            agy_bin = resolve_agy_binary(cfg.get("agy_cli_path", ""))
            if not agy_bin:
                self._finalize_job(job_id, ok=False, response="", error="未找到 Antigravity CLI (agy)", elapsed=time.monotonic() - t0, log_fh=log_fh)
                return

            raw_timeout = cfg.get("stage_timeout_sec", 0)
            timeout_sec = 0 if (raw_timeout is None or int(raw_timeout) <= 0) else int(raw_timeout)

            # Grant explicit workspace visibility to project directories AND active skill directories.
            # CRITICAL on Windows: for STAGE_ANALYZE_AND_ASSETS / STAGE_ANALYZE_AND_KEYFRAMES (which rename project_dir!),
            # mount projects_root_dir (parent) instead of project_dir so agy never holds a directory lock on project_dir!
            add_dir_args: list[str] = []
            added_dirs: set[str] = set()
            roots_cand: list = list(
                (ctx.get("projects_root_dir"), ctx.get("story_root_dir"))
                if (snap_init["stage"] in _ANALYZE_STAGES and ctx.get("projects_root_dir") and os.path.isdir(str(ctx.get("projects_root_dir"))))
                else (
                    ctx.get("projects_root_dir"),
                    ctx.get("project_dir"),
                    ctx.get("story_root_dir"),
                    ctx.get("story_project_dir"),
                )
            )
            # Also grant read/exec visibility for custom skills_dir and any external skill directories bound to this stage
            cfg_skills_root = resolve_skills_dir(cfg)
            if cfg_skills_root.is_dir():
                roots_cand.append(str(cfg_skills_root))
            for sk_e in valid_skills:
                s_dir = str(sk_e.get("skill_dir") or "").strip()
                if s_dir and os.path.isdir(s_dir):
                    roots_cand.append(s_dir)
            for cand_dir in roots_cand:
                d_str = str(cand_dir or "").strip()
                if d_str and os.path.isdir(d_str):
                    norm_d = os.path.normcase(os.path.abspath(d_str))
                    if norm_d not in added_dirs:
                        added_dirs.add(norm_d)
                        add_dir_args.extend(["--add-dir", d_str])

            eff_model, eff_effort = resolve_stage_model_and_effort(snap_init["stage"], cfg)
            with self._lock:
                if job_id in self._jobs:
                    self._jobs[job_id]["model"] = eff_model
                    self._jobs[job_id]["effort"] = eff_effort
            self._append_log(
                job_id,
                f"🧠 本环节路由: 模型={eff_model or 'agy默认'} ｜ 思考深度={eff_effort or '默认'}",
                log_fh=log_fh,
            )

            def _build_agy_cmd(prompt_arg: str, *, resume_cid: str = "", force_unlimited: bool = False) -> list[str]:
                eff_to = 0 if force_unlimited else timeout_sec
                c = [
                    agy_bin,
                    "--output-format", "stream-json",
                    "--mode", "accept-edits",
                    "--print-timeout", f"{eff_to}s",
                ]
                if resume_cid:
                    c.extend(["--resume", resume_cid])
                if cfg.get("auto_approve_permissions", True):
                    c.append("--dangerously-skip-permissions")
                if eff_model:
                    c.extend(["--model", eff_model])
                if eff_effort:
                    c.extend(["--effort", eff_effort])
                c.extend(add_dir_args)
                c.extend(["-p", prompt_arg])
                return c

            # CRITICAL on Windows: NEVER set subprocess cwd inside project_dir (especially during Step 2 rename!),
            # otherwise Windows blocks os.rename(project_dir, new_dir) with WinError 32 / PermissionError!
            proj_parent = (
                str(Path(str(ctx["project_dir"])).parent)
                if ctx.get("project_dir") and os.path.isdir(str(ctx.get("project_dir")))
                else ""
            )
            cwd = (
                str(ctx["projects_root_dir"])
                if ctx.get("projects_root_dir") and os.path.isdir(str(ctx.get("projects_root_dir")))
                else (
                    proj_parent
                    if proj_parent and os.path.isdir(proj_parent)
                    else (
                        str(ctx["story_root_dir"])
                        if ctx.get("story_root_dir") and os.path.isdir(str(ctx.get("story_root_dir")))
                        else (
                            str(ctx["story_project_dir"])
                            if ctx.get("story_project_dir") and os.path.isdir(str(ctx.get("story_project_dir")))
                            else os.getcwd()
                        )
                    )
                )
            )

            env = os.environ.copy()
            env.setdefault("PYTHONIOENCODING", "utf-8")

            resume_cid = str(ctx.get("resume_conversation_id") or "").strip()
            current_prompt = _RESUME_TIMEOUT_PROMPT if resume_cid else cli_prompt
            force_unlimited = bool(resume_cid)

            ok = False
            final_response = ""
            final_error = ""
            result_status = ""
            captured_cid = resume_cid

            timeout_resumes = 0
            dropped_effort_retried = False
            just_dropped_effort = False

            while True:
                if self._is_cancelled(job_id):
                    break
                eff_to = 0 if force_unlimited else timeout_sec
                to_label = "不限时(0s)" if eff_to <= 0 else f"{eff_to}s"
                cmd = _build_agy_cmd(current_prompt, resume_cid=resume_cid, force_unlimited=force_unlimited)

                if just_dropped_effort:
                    just_dropped_effort = False
                    self._append_log(
                        job_id,
                        f"🔄 已去除冲突的 --effort 参数重试 Antigravity CLI (model={eff_model or 'default'}, timeout={to_label})...",
                        status_text=f"🔄 去除冲突参数重试：{snap_init['stage_short']}...",
                        log_fh=log_fh,
                    )
                elif timeout_resumes == 0:
                    resume_hint = f", resume={resume_cid[:12]}..." if resume_cid else ""
                    self._append_log(
                        job_id,
                        f"🤖 拉起 Antigravity CLI: {os.path.basename(agy_bin)} (model={eff_model or 'default'}, effort={eff_effort or 'default'}, timeout={to_label}{resume_hint}, cwd={cwd})",
                        status_text=f"🤖 Antigravity 正在执行：{snap_init['stage_short']}...",
                        log_fh=log_fh,
                    )
                else:
                    self._append_log(
                        job_id,
                        f"🔄 触发 print_timeout，保留已完成进度并自动断点续跑（第 {timeout_resumes}/{_MAX_AUTO_RESUME_ON_TIMEOUT} 次续跑，会话 {resume_cid[:12]}...，本次不限时 0s）...",
                        status_text=f"🔄 自动断点续跑 ({timeout_resumes}/{_MAX_AUTO_RESUME_ON_TIMEOUT})：{snap_init['stage_short']}...",
                        log_fh=log_fh,
                    )

                proc = subprocess.Popen(
                    cmd,
                    cwd=cwd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=env,
                    creationflags=_SUBPROCESS_FLAGS,
                )
                with self._lock:
                    self._active_procs[job_id] = proc

                stderr_lines: list[str] = []

                def _drain_stderr(p=proc, sink=stderr_lines):
                    try:
                        assert p.stderr is not None
                        for line in p.stderr:
                            s = line.strip()
                            if s:
                                sink.append(s)
                                if len(sink) > 80:
                                    del sink[:20]
                                self._append_log(job_id, f"[stderr] {s}", log_fh=log_fh)
                    except Exception:
                        pass

                err_th = threading.Thread(target=_drain_stderr, daemon=True)
                err_th.start()

                final_response = ""
                final_error = ""
                result_status = ""
                loop_detector = _StreamErrorLoopDetector()
                loop_detector.last_event_ts = time.monotonic()

                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    if self._is_cancelled(job_id):
                        _kill_process_tree(proc)
                        break
                    parsed = parse_stream_json_line(raw_line)
                    if parsed:
                        cid = parsed.get("conversation_id") or ""
                        if cid:
                            captured_cid = cid
                            with self._lock:
                                self._jobs[job_id]["conversation_id"] = cid
                        kind = parsed.get("kind")
                        summary = parsed.get("summary") or ""
                        if summary:
                            self._append_log(job_id, summary, status_text=summary, log_fh=log_fh)
                        if kind == "result":
                            result_status = str(parsed.get("status") or "").upper()
                            final_response = str(parsed.get("response") or "")
                            if parsed.get("error"):
                                final_error = str(parsed.get("error"))
                        elif kind == "error" and parsed.get("error"):
                            final_error = str(parsed.get("error"))
                        trip_msg = loop_detector.observe(parsed, time.monotonic())
                        if trip_msg:
                            final_error = trip_msg
                            result_status = "ERROR"
                            self._append_log(job_id, f"🛑 {trip_msg}", status_text=f"🛑 {trip_msg[:90]}", log_fh=log_fh)
                            _kill_process_tree(proc)
                            break
                    else:
                        plain = raw_line.strip()
                        if plain:
                            self._append_log(job_id, plain, log_fh=log_fh)

                try:
                    rc = proc.wait(timeout=10)
                except Exception:
                    _kill_process_tree(proc)
                    rc = -1
                err_th.join(timeout=2)

                if self._is_cancelled(job_id):
                    self._finalize_job(
                        job_id, ok=False, response=final_response, error="任务已手动停止",
                        cancelled=True, elapsed=time.monotonic() - t0, log_fh=log_fh,
                    )
                    return

                ok = (rc == 0) and (not final_error) and (result_status in ("", "SUCCESS", "OK", "COMPLETED"))
                if not ok and not final_error:
                    tail_err = " | ".join(stderr_lines[-3:]) if stderr_lines else f"agy 退出码 {rc}"
                    final_error = tail_err[:400]

                if ok:
                    break

                # 若模型 ID 与 --effort 冲突或模型不支持 --effort，自动去除 --effort 立即重试一次
                combined_err = f"{final_error}\n" + "\n".join(stderr_lines[-8:])
                combined_err_low = combined_err.lower()
                is_effort_conflict = (
                    "conflicts with --effort" in combined_err_low
                    or "--effort is not supported" in combined_err_low
                    or ("invalid model selection" in combined_err_low and "--effort" in combined_err_low)
                )
                if eff_effort and not dropped_effort_retried and is_effort_conflict:
                    dropped_effort_retried = True
                    just_dropped_effort = True
                    eff_effort = ""
                    with self._lock:
                        if job_id in self._jobs:
                            self._jobs[job_id]["effort"] = ""
                    self._append_log(
                        job_id,
                        "⚠️ 检测到模型与 --effort 参数冲突，已自动去除 --effort 重试...",
                        status_text=f"⚠️ 检测到参数冲突，自动重试：{snap_init['stage_short']}...",
                        log_fh=log_fh,
                    )
                    continue

                # 若本次因 print_timeout 中断且已捕获 conversation_id，则不浪费已执行进度，立即自动 --resume 续跑！
                if (
                    timeout_resumes < _MAX_AUTO_RESUME_ON_TIMEOUT
                    and captured_cid
                    and is_print_timeout_error(final_error, stderr_lines)
                ):
                    timeout_resumes += 1
                    resume_cid = captured_cid
                    current_prompt = _RESUME_TIMEOUT_PROMPT
                    force_unlimited = True
                    continue
                break

            self._finalize_job(
                job_id,
                ok=ok,
                response=final_response,
                error=final_error,
                elapsed=time.monotonic() - t0,
                log_fh=log_fh,
            )
        except Exception as e:
            self._finalize_job(
                job_id,
                ok=False,
                response="",
                error=f"调度异常: {e}",
                elapsed=time.monotonic() - t0,
                log_fh=log_fh,
            )
        finally:
            if log_fh is not None:
                try:
                    log_fh.close()
                except Exception:
                    pass
                try:
                    self._archive_log_to_project(job_id, Path(log_fh.name))
                except Exception:
                    pass
            with self._lock:
                self._active_procs.pop(job_id, None)
                self._worker_threads.pop(job_id, None)
                job = self._jobs.get(job_id)
                if job:
                    self._active_project_keys.discard(job["project_key"])
                    if job.get("task_code"):
                        self._active_task_codes.discard(job["task_code"])
                self._cancel_flags.discard(job_id)
            self._emit_counts()
            self._dispatch_pending()

    def _finalize_job(
        self,
        job_id: str,
        *,
        ok: bool,
        response: str,
        error: str,
        elapsed: float,
        cancelled: bool = False,
        log_fh=None,
    ) -> None:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job["elapsed_sec"] = round(max(0.0, elapsed), 2)
            job["finished_at"] = now_str
            job["response_summary"] = str(response or "").strip()[:1200]
            job["error"] = str(error or "").strip()
            if cancelled:
                job["status"] = "cancelled"
                job["status_text"] = f"⏹ 已停止 ({job['elapsed_sec']:.1f}s)"
            elif ok:
                job["status"] = "done"
                job["status_text"] = f"✅ 已完成：{job['stage_short']} ({job['elapsed_sec']:.1f}s)"
                if job.get("stage") in _ANALYZE_STAGES and ("待分析" not in str(job.get("project_name") or "")):
                    if job.get("project_key"):
                        self._completed_analyze_keys.add(job["project_key"])
                    if job.get("task_code"):
                        self._completed_analyze_codes.add(job["task_code"])
            else:
                job["status"] = "failed"
                short_err = (job["error"] or "执行失败").splitlines()[0][:80]
                job["status_text"] = f"❌ 失败：{short_err}"
            snap = self._snapshot(job)

        if log_fh is not None:
            try:
                log_fh.write(f"\n=== FINAL STATUS: {snap['status']} ({snap['elapsed_sec']:.1f}s) ===\n")
                if snap["error"]:
                    log_fh.write(f"ERROR: {snap['error']}\n")
                if snap["response_summary"]:
                    log_fh.write(f"RESPONSE:\n{snap['response_summary']}\n")
                log_fh.flush()
            except Exception:
                pass

        self.job_updated.emit(snap)
        self.job_finished.emit(snap)
