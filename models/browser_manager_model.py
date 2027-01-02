# -*- coding: utf-8 -*-
"""
🌐 浏览器分身与专属页面记忆数据模型 (Browser Manager Model)

职责：
1. 管理多个本机 Chromium 系浏览器（Chrome / Brave / Edge / 自定义便携浏览器）与分身配置。
2. 仅读取用户显式扫描或添加的浏览器根目录中的 `Local State` -> `profile.info_cache`
   （仅取分身目录名、显示名称与非敏感账号邮箱，绝不触碰 Cookie / 密码 / 凭据库）。
3. 支持导入桌面 `.lnk` 多开快捷方式（解析 `--user-data-dir` 与 `--profile-directory`）。
4. 为每个浏览器分身独立记忆专属打开页面：
   - `flow_url`：Google Flow 专属项目 URL（含独立 Project ID）
   - `runninghub_url`：RunningHub Runow 专属项目 URL
5. 持久化到工作区 `.browser_manager.json`。
"""

from __future__ import annotations

import atexit
from contextlib import contextmanager
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
import weakref
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse


DEFAULT_FLOW_URL = "https://labs.google/fx/zh/tools/flow"
DEFAULT_VIDS_URL = "https://docs.google.com/videos/"
DEFAULT_RUNNINGHUB_URL = "https://www.runninghub.ai/runow/"
DEFAULT_GPT_URL = "https://chatgpt.com/"
DEFAULT_COLAB_URL = "https://colab.research.google.com/#create=true"
DEFAULT_GEMINI_URL = "https://gemini.google.com/app"
DEFAULT_PIXVERSE_URL = "https://app.pixverse.ai/"
DEFAULT_DOLA_URL = "https://www.dola.com/chat/"
DEFAULT_MUSE_URL = "https://muse.ai/thread/new"
DEFAULT_DOLA_COOLDOWN_DAYS = 7
DEFAULT_MUSE_COOLDOWN_HOURS = 24
DEFAULT_GEMINI_COOLDOWN_HOURS = 24
DEFAULT_VIDS_NORMAL_MONTHLY_LIMIT = 25
DEFAULT_VIDS_PRO_MONTHLY_LIMIT = 150


def normalize_muse_name(name: str) -> str:
    """规范化 Muse 唯一名称：去除首尾空白并折叠连续空格。"""
    return re.sub(r"\s+", " ", str(name or "").strip())

DEFAULT_GROUP_COLORS = {
    "默认分组": "#64748B",
    "Flow分组": "#2563EB",
    "Flow Pro分组": "#0284C7",
    "Flow Ultra分组": "#9333EA",
    "Vids分组": "#EA580C",
    "Dola分组": "#0EA5E9",
    "PixVerse分组": "#EC4899",
    "Muse分组": "#4F46E5",
    "Gemini分组": "#0891B2",
    "RunningHub分组": "#7C3AED",
    "ChatGPT分组": "#10A37F",
    "Colab算力分组": "#F59E0B",
}
EXTRA_GROUP_PALETTE = [
    "#0EA5E9", "#EA580C", "#DB2777", "#16A34A",
    "#D97706", "#4F46E5", "#0D9488", "#DC2626",
    "#9333EA", "#0284C7", "#65A30D", "#BE123C",
]


def _norm_path_key(path_val: str) -> str:
    raw = str(path_val or "").strip()
    if not raw:
        return ""
    try:
        return os.path.normcase(os.path.abspath(raw)).rstrip("\\/")
    except Exception:
        return os.path.normcase(raw).rstrip("\\/")


def _extract_cli_flag(args_str: str, flag_name: str) -> str:
    for pat in (
        rf'"--{re.escape(flag_name)}=([^"]+)"',
        rf'--{re.escape(flag_name)}="([^"]+)"',
        rf"--{re.escape(flag_name)}='([^']+)'",
        rf"--{re.escape(flag_name)}=([^\s\"']+)",
    ):
        m = re.search(pat, str(args_str or ""), re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return ""


def _guess_browser_kind(exe_path: str, hint: str = "") -> str:
    low = f"{hint} {exe_path}".lower()
    if "brave" in low:
        return "brave"
    if "msedge" in low or "edge" in low:
        return "edge"
    if "chrome" in low:
        return "chrome"
    return "chromium"


def _browser_kind_label(kind: str) -> str:
    return {
        "chrome": "Chrome",
        "brave": "Brave",
        "edge": "Edge",
        "chromium": "Chromium",
    }.get(str(kind or "").lower(), "Chromium")


def natural_profile_sort_key(text: str) -> tuple:
    """自然排序键：Default 排最前，其余按数字块大小顺序排列 (Profile 2 < Profile 12 < Profile 120)。"""
    raw = str(text or "").strip()
    low = raw.lower()
    is_default = 0 if low == "default" else 1
    parts = [
        (0, int(tok)) if tok.isdigit() else (1, tok)
        for tok in re.split(r"(\d+)", low)
        if tok != ""
    ]
    return (is_default, parts, low)


_FC_PID_TOKEN_RE = re.compile(r"^fc_pid=([A-Za-z0-9_-]{1,64})$")
_FC_PID_VALID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def extract_launch_profile_id(url: str) -> tuple[str, str]:
    """从 URL fragment 中提取并剥离 `#fc_pid=<profile_id>` 启动标识，返回 (profile_id, clean_url)。"""
    raw = str(url or "").strip()
    if not raw or "fc_pid=" not in raw:
        return "", raw
    try:
        p = urlparse(raw)
    except Exception:
        return "", raw
    frag = p.fragment or ""
    if not frag:
        return "", raw
    pid = ""
    kept = []
    for part in frag.split("&"):
        if not part:
            continue
        m = _FC_PID_TOKEN_RE.match(part)
        if m:
            if not pid:
                pid = m.group(1)
            continue
        kept.append(part)
    clean_url = urlunparse((p.scheme, p.netloc, p.path, p.params, p.query, "&".join(kept)))
    return pid, clean_url


def strip_launch_profile_tag(url: str) -> str:
    """移除 URL 中的 `#fc_pid=...` 临时启动标识，保证记忆网页永远干净。"""
    return extract_launch_profile_id(url)[1]


def attach_launch_profile_tag(url: str, profile_id: str) -> str:
    """为浏览器启动链接附加自清理 `#fc_pid=<profile_id>` 锚点，确保上线 100% 精确对号。"""
    clean_url = strip_launch_profile_tag(url)
    pid = str(profile_id or "").strip()
    if not clean_url or not pid or not _FC_PID_VALID_RE.match(pid):
        return clean_url or str(url or "").strip()
    try:
        p = urlparse(clean_url)
    except Exception:
        return clean_url
    # 浏览器内置页面（如 brave://settings/downloads、chrome://extensions）无需也不应追加 #fc_pid 锚点
    if (p.scheme or "").lower() in ALLOWED_BROWSER_INTERNAL_SCHEMES:
        return clean_url
    frag = p.fragment or ""
    new_frag = f"{frag}&fc_pid={pid}" if frag else f"fc_pid={pid}"
    return urlunparse((p.scheme, p.netloc, p.path, p.params, p.query, new_frag))


def _is_concrete_flow_url(url: str) -> bool:
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        p = urlparse(raw)
    except Exception:
        return False
    host = (p.hostname or "").lower()
    if host == "flow.google.com" or host.endswith(".flow.google.com"):
        return "/project/" in p.path or len(p.path.strip("/")) > 0
    if host == "labs.google" or host.endswith(".labs.google"):
        return "/tools/flow" in p.path
    return False


def is_default_flow_url(url: str) -> bool:
    """判断是否为 Flow 原始默认入口链接（这类原始入口无需追加 ?hl=zh-CN）。"""
    raw = str(url or "").strip()
    if not raw:
        return True
    if raw.rstrip("/") == DEFAULT_FLOW_URL.rstrip("/"):
        return True
    try:
        p = urlparse(raw)
    except Exception:
        return False
    if p.query or p.fragment:
        return False
    host = (p.hostname or "").lower()
    path = (p.path or "").rstrip("/")
    if host == "labs.google" or host.endswith(".labs.google"):
        return bool(re.match(r"^/fx(?:/[a-z]{2}(?:-[a-z]{2,4})?)?/tools/flow$", path, re.IGNORECASE))
    if host == "flow.google.com" or host.endswith(".flow.google.com"):
        return path == ""
    return False


def is_default_runninghub_url(url: str) -> bool:
    """判断是否为 RunningHub 原始默认入口链接。"""
    raw = str(url or "").strip()
    if not raw:
        return True
    if raw.rstrip("/") == DEFAULT_RUNNINGHUB_URL.rstrip("/"):
        return True
    try:
        p = urlparse(raw)
    except Exception:
        return False
    if p.query or p.fragment:
        return False
    host = (p.hostname or "").lower()
    path = (p.path or "").rstrip("/").lower()
    return (host == "runninghub.ai" or host.endswith(".runninghub.ai")) and path == "/runow"


def ensure_flow_url_zh_cn(url: str) -> str:
    """对非原始默认链接的 Flow 页面自动追加 ?hl=zh-CN（已有 hl=zh-CN 则不重复添加）。"""
    raw = strip_launch_profile_tag(url)
    if not raw or is_default_flow_url(raw):
        return raw
    try:
        p = urlparse(raw)
    except Exception:
        return raw
    host = (p.hostname or "").lower()
    if not (
        host == "labs.google"
        or host.endswith(".labs.google")
        or host == "flow.google.com"
        or host.endswith(".flow.google.com")
    ):
        return raw

    qsl = parse_qsl(p.query, keep_blank_values=True)
    for k, v in qsl:
        if k.lower() == "hl" and v.lower() == "zh-cn":
            return raw

    if any(k.lower() == "hl" for k, _v in qsl):
        seen_hl = False
        new_pairs = []
        for k, v in qsl:
            if k.lower() == "hl":
                if not seen_hl:
                    new_pairs.append(("hl", "zh-CN"))
                    seen_hl = True
            else:
                new_pairs.append((k, v))
        new_q = urlencode(new_pairs, doseq=True)
    else:
        new_q = f"{p.query}&hl=zh-CN" if p.query else "hl=zh-CN"

    return urlunparse((p.scheme, p.netloc, p.path, p.params, new_q, p.fragment))


def _is_concrete_runninghub_url(url: str) -> bool:
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        p = urlparse(raw)
    except Exception:
        return False
    host = (p.hostname or "").lower()
    return (host == "runninghub.ai" or host.endswith(".runninghub.ai")) and "/runow" in p.path.lower()


def is_default_gpt_url(url: str) -> bool:
    """判断是否为 ChatGPT 默认入口链接（未进入具体会话/项目）。"""
    raw = str(url or "").strip()
    if not raw:
        return True
    try:
        p = urlparse(raw)
    except Exception:
        return False
    host = (p.hostname or "").lower()
    path = (p.path or "/").rstrip("/")
    return (host == "chatgpt.com" or host.endswith(".chatgpt.com")) and path == ""


def _is_concrete_gpt_url(url: str) -> bool:
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        p = urlparse(raw)
    except Exception:
        return False
    host = (p.hostname or "").lower()
    return host == "chatgpt.com" or host.endswith(".chatgpt.com")


def is_default_vids_url(url: str) -> bool:
    """判断是否为 Google Vids 原始默认首页链接（未进入具体 Vids 文档项目）。"""
    raw = strip_launch_profile_tag(str(url or "").strip())
    if not raw:
        return True
    if raw.rstrip("/") == DEFAULT_VIDS_URL.rstrip("/"):
        return True
    try:
        p = urlparse(raw)
    except Exception:
        return False
    host = (p.hostname or "").lower()
    if host != "docs.google.com":
        return False
    path = (p.path or "").rstrip("/").lower()
    return bool(re.match(r"^/videos(?:/u/\d+)?$", path))


def _is_concrete_vids_url(url: str) -> bool:
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        p = urlparse(raw)
    except Exception:
        return False
    host = (p.hostname or "").lower()
    path = (p.path or "").lower()
    return host == "docs.google.com" and (path == "/videos" or path.startswith("/videos/"))


ALLOWED_BROWSER_INTERNAL_SCHEMES = (
    "brave",
    "chrome",
    "edge",
    "vivaldi",
    "opera",
    "chromium",
    "arc",
)
_INTERNAL_HOST_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")


def is_allowed_browser_launch_url(raw_url: str) -> bool:
    """检查启动浏览器的目标 URL 是否属于安全允许协议（http/https 或 Chromium 系浏览器内置设置页）。"""
    url = str(raw_url or "").strip()
    if not url or any(ch in url for ch in ("\x00", "\r", "\n")):
        return False
    low = url.lower()
    if low.startswith(("https://", "http://")):
        try:
            p = urlparse(url)
        except Exception:
            return False
        host = (p.hostname or "").strip()
        return bool(host) and not any(ch.isspace() for ch in (p.netloc or ""))
    if "://" in url:
        scheme = low.split("://", 1)[0]
        if scheme in ALLOWED_BROWSER_INTERNAL_SCHEMES:
            try:
                p = urlparse(url)
            except Exception:
                return False
            host = (p.hostname or "").strip()
            return bool(host) and bool(_INTERNAL_HOST_RE.match(host)) and not any(ch.isspace() for ch in (p.netloc or ""))
    return False


def _default_custom_entry_name(url: str) -> str:
    """生成自定义入口的默认显示名称（内置设置页保留协议+路径，常规网站取域名）。"""
    try:
        p = urlparse(url)
        scheme = (p.scheme or "").lower()
        if scheme in ALLOWED_BROWSER_INTERNAL_SCHEMES:
            short = f"{scheme}://{p.netloc}{p.path}".rstrip("/")
            return (short or url)[:40]
        return (p.hostname or url)[:40]
    except Exception:
        return str(url or "")[:40]


def normalize_custom_web_url(raw_url: str) -> str:
    """规范化并严格校验用户自定义的网页链接（允许 http://、https:// 及 Chromium 系浏览器内置页如 brave://settings/downloads）。"""
    raw = str(raw_url or "").strip()
    if not raw:
        raise ValueError("请输入网址链接。")
    if any(ch in raw for ch in ("\x00", "\r", "\n")):
        raise ValueError("网址包含非法控制字符。")
    low = raw.lower()
    if "://" not in raw:
        # 拦截 javascript:/file:/data: 等危险或无 // 的非标准协议
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+\-.]*:", raw):
            raise ValueError("仅支持 http://、https:// 或浏览器内置页面（如 brave://、chrome://、edge://）。")
        raw = "https://" + raw
        low = raw.lower()
    scheme, rest = raw.split("://", 1)
    scheme_low = scheme.lower()
    if scheme_low in ("https", "http"):
        norm = f"{scheme_low}://{rest}"
        try:
            p = urlparse(norm)
        except Exception as exc:
            raise ValueError(f"网址格式无效：{exc}")
        host = (p.hostname or "").strip()
        if not host or any(ch.isspace() for ch in (p.netloc or "")):
            raise ValueError("请输入包含有效域名的网址（例如 https://example.com）。")
        return norm
    if scheme_low in ALLOWED_BROWSER_INTERNAL_SCHEMES:
        norm = f"{scheme_low}://{rest}"
        try:
            p = urlparse(norm)
        except Exception as exc:
            raise ValueError(f"浏览器内置页面格式无效：{exc}")
        host = (p.hostname or "").strip()
        if not host or not _INTERNAL_HOST_RE.match(host) or any(ch.isspace() for ch in (p.netloc or "")):
            raise ValueError(f"请输入有效的浏览器内置页面地址（例如 {scheme_low}://settings/downloads）。")
        return norm
    raise ValueError("仅支持 http://、https:// 或浏览器内置页面（如 brave://、chrome://、edge://）。")


def _normalize_custom_entries_list(raw_list) -> list[dict]:
    out: list[dict] = []
    seen_ids: set[str] = set()
    if not isinstance(raw_list, list):
        return out
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        raw_url = str(item.get("url") or "").strip()
        if not raw_url:
            continue
        try:
            url = normalize_custom_web_url(raw_url)
        except ValueError:
            continue
        eid = str(item.get("id") or "").strip() or f"cw_{uuid.uuid4().hex[:10]}"
        if eid in seen_ids:
            eid = f"cw_{uuid.uuid4().hex[:10]}"
        seen_ids.add(eid)
        name = str(item.get("name") or "").strip()
        if not name:
            name = _default_custom_entry_name(url)
        out.append({"id": eid, "name": name, "url": url})
    return out


class BrowserManagerModel:
    """持久化与管理 Chromium 多分身列表、分组、页面记忆及插件在线匹配。"""

    FILE_NAME = ".browser_manager.json"

    def __init__(self, workspace_dir: str | Path):
        self.workspace_dir = Path(workspace_dir)
        self.file_path = self.workspace_dir / self.FILE_NAME
        self.installations: list[dict] = []
        self.groups: list[str] = [
            "默认分组",
            "Flow分组",
            "Flow Pro分组",
            "Flow Ultra分组",
            "Vids分组",
            "Dola分组",
            "PixVerse分组",
            "Muse分组",
            "Gemini分组",
            "RunningHub分组",
            "ChatGPT分组",
        ]
        self.group_colors: dict[str, str] = dict(DEFAULT_GROUP_COLORS)
        self.profiles: list[dict] = []
        self.daily_flow_points: dict[str, dict[str, dict]] = {}
        self.daily_rh_used: dict[str, dict[str, str]] = {}
        self.daily_rh_status: dict[str, dict[str, dict]] = {}
        self.daily_pixverse_used: dict[str, dict[str, str]] = {}
        self.daily_pixverse_status: dict[str, dict[str, dict]] = {}
        self.dola_cooldown_map: dict[str, dict] = {}
        self.muse_cooldown_map: dict[str, dict] = {}
        self.gemini_cooldown_map: dict[str, dict] = {}
        self.vids_monthly_map: dict[str, dict] = {}
        self.daily_gpt_quota: dict[str, dict[str, dict]] = {}
        self.defaults: dict = {
            "flow_url": DEFAULT_FLOW_URL,
            "vids_url": DEFAULT_VIDS_URL,
            "runninghub_url": DEFAULT_RUNNINGHUB_URL,
            "gpt_url": DEFAULT_GPT_URL,
            "gemini_url": DEFAULT_GEMINI_URL,
            "gemini_cooldown_hours": DEFAULT_GEMINI_COOLDOWN_HOURS,
            "pixverse_url": DEFAULT_PIXVERSE_URL,
            "dola_url": DEFAULT_DOLA_URL,
            "muse_url": DEFAULT_MUSE_URL,
            "muse_cooldown_hours": DEFAULT_MUSE_COOLDOWN_HOURS,
            "vids_normal_monthly_limit": DEFAULT_VIDS_NORMAL_MONTHLY_LIMIT,
            "vids_pro_monthly_limit": DEFAULT_VIDS_PRO_MONTHLY_LIMIT,
            "launch_stagger_sec": 1.8,
            "connect_timeout_sec": 60,
            "auto_remember_urls": False,
            "auto_flow_zh_cn": True,
            "custom_entries": [],
            "last_custom_url": "",
            "builtin_groups_vids_dola_px_migrated": True,
            "builtin_groups_muse_migrated": True,
            "builtin_groups_gemini_migrated": True,
        }
        self._idx_by_id: dict[str, dict] = {}
        self._idx_by_iid: dict[str, dict] = {}
        self._idx_by_email: dict[str, list[dict]] = {}
        self._idx_by_ud: dict[str, list[dict]] = {}
        self._idx_by_ud_pdir: dict[tuple[str, str], list[dict]] = {}
        self._idx_by_muse_name: dict[str, dict] = {}
        self._idx_profile_count: int = -1
        self._save_lock = threading.RLock()
        self._batch_depth: int = 0
        self._batch_dirty: bool = False
        self._batch_rebuild_idx: bool = False
        self._last_saved_json: str = ""
        self._deferred_timer: threading.Timer | None = None
        self._deferred_dirty: bool = False
        self._deferred_rebuild_idx: bool = False
        self.load()
        self._rebuild_indexes()
        _self_ref = weakref.ref(self)

        def _flush_on_exit() -> None:
            inst = _self_ref()
            if inst is not None:
                try:
                    inst.flush_save()
                except Exception:
                    pass

        atexit.register(_flush_on_exit)

    @contextmanager
    def batch_save(self, *, rebuild_indexes: bool = True):
        """Coalesces multiple model mutations into a single atomic `.browser_manager.json` write."""
        with self._save_lock:
            self._batch_depth += 1
        try:
            yield self
        finally:
            should_flush = False
            do_rebuild = False
            with self._save_lock:
                self._batch_depth = max(0, self._batch_depth - 1)
                if self._batch_depth == 0 and self._batch_dirty:
                    should_flush = True
                    do_rebuild = bool(self._batch_rebuild_idx and rebuild_indexes) or self._batch_rebuild_idx
                    self._batch_dirty = False
                    self._batch_rebuild_idx = False
            if should_flush:
                self.save(rebuild_indexes=do_rebuild, deferred=False)

    def flush_save(self) -> bool:
        """Immediately persists any pending deferred/batched writes."""
        with self._save_lock:
            tmr = self._deferred_timer
            self._deferred_timer = None
            if tmr is not None:
                try:
                    tmr.cancel()
                except Exception:
                    pass
            if not self._deferred_dirty and not self._batch_dirty:
                return False
            do_rebuild = bool(self._deferred_rebuild_idx or self._batch_rebuild_idx)
            self._deferred_dirty = False
            self._deferred_rebuild_idx = False
            self._batch_dirty = False
            self._batch_rebuild_idx = False
        self.save(rebuild_indexes=do_rebuild, deferred=False)
        return True

    def _rebuild_indexes(self) -> None:
        by_id: dict[str, dict] = {}
        by_iid: dict[str, dict] = {}
        by_email: dict[str, list[dict]] = {}
        by_ud: dict[str, list[dict]] = {}
        by_ud_pdir: dict[tuple[str, str], list[dict]] = {}
        by_muse_name: dict[str, dict] = {}
        for p in self.profiles:
            pid = p.get("id")
            if pid:
                by_id[pid] = p
            iid = str(p.get("instance_id") or "").strip()
            if iid and iid not in by_iid:
                by_iid[iid] = p
            em = str(p.get("email") or "").strip().lower()
            if em:
                by_email.setdefault(em, []).append(p)
            mn = normalize_muse_name(p.get("muse_name") or "").lower()
            if mn and mn not in by_muse_name:
                by_muse_name[mn] = p
            ud = _norm_path_key(p.get("user_data_dir", ""))
            pdir = str(p.get("profile_dir") or "").lower()
            if ud:
                by_ud.setdefault(ud, []).append(p)
            if ud and pdir:
                by_ud_pdir.setdefault((ud, pdir), []).append(p)
        self._idx_by_id = by_id
        self._idx_by_iid = by_iid
        self._idx_by_email = by_email
        self._idx_by_ud = by_ud
        self._idx_by_ud_pdir = by_ud_pdir
        self._idx_by_muse_name = by_muse_name
        self._idx_profile_count = len(self.profiles)

    def _ensure_indexes(self) -> None:
        if self._idx_profile_count != len(self.profiles):
            self._rebuild_indexes()

    def load(self) -> None:
        if not self.file_path.is_file():
            return
        try:
            data = json.loads(self.file_path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(data, dict):
            return

        if isinstance(data.get("installations"), list):
            self.installations = [dict(x) for x in data["installations"] if isinstance(x, dict)]
        if isinstance(data.get("groups"), list):
            loaded_groups = [str(g).strip() for g in data["groups"] if str(g).strip()]
            if loaded_groups:
                self.groups = loaded_groups
        if "默认分组" not in self.groups:
            self.groups.insert(0, "默认分组")
        loaded_defaults = data.get("defaults") if isinstance(data.get("defaults"), dict) else {}
        # 无损迁移：确保内置 Flow 三分组及 Vids / Dola / PixVerse 分组存在，绝不改写任何既有分身的分组
        migrated_builtin_groups = False
        if "Flow分组" not in self.groups:
            ins_at = 1 if "默认分组" in self.groups else 0
            self.groups.insert(ins_at, "Flow分组")
            migrated_builtin_groups = True
        for extra_flow_g in ("Flow Ultra分组", "Flow Pro分组"):
            if extra_flow_g not in self.groups:
                flow_idx = self.groups.index("Flow分组")
                self.groups.insert(flow_idx + 1, extra_flow_g)
                migrated_builtin_groups = True
        if not loaded_defaults.get("builtin_groups_vids_dola_px_migrated"):
            if "Flow Ultra分组" in self.groups:
                anchor = self.groups.index("Flow Ultra分组") + 1
            elif "Flow分组" in self.groups:
                anchor = self.groups.index("Flow分组") + 1
            else:
                anchor = 1 if "默认分组" in self.groups else 0
            for extra_plat_g in ("Vids分组", "Dola分组", "PixVerse分组"):
                if extra_plat_g not in self.groups:
                    self.groups.insert(anchor, extra_plat_g)
                    anchor += 1
            migrated_builtin_groups = True
        if not loaded_defaults.get("builtin_groups_muse_migrated"):
            if "Muse分组" not in self.groups:
                anchor = None
                for ref_g in ("PixVerse分组", "Dola分组", "Vids分组", "Flow Ultra分组", "Flow分组"):
                    if ref_g in self.groups:
                        anchor = self.groups.index(ref_g) + 1
                        break
                if anchor is None:
                    anchor = 1 if "默认分组" in self.groups else 0
                self.groups.insert(anchor, "Muse分组")
            migrated_builtin_groups = True
        if not loaded_defaults.get("builtin_groups_gemini_migrated"):
            if "Gemini分组" not in self.groups:
                anchor = None
                for ref_g in ("Muse分组", "PixVerse分组", "Dola分组", "Vids分组", "Flow Ultra分组", "Flow分组"):
                    if ref_g in self.groups:
                        anchor = self.groups.index(ref_g) + 1
                        break
                if anchor is None:
                    anchor = 1 if "默认分组" in self.groups else 0
                self.groups.insert(anchor, "Gemini分组")
            migrated_builtin_groups = True
        self.group_colors = dict(DEFAULT_GROUP_COLORS)
        if isinstance(data.get("group_colors"), dict):
            for gk, gv in data["group_colors"].items():
                if str(gk).strip() and str(gv).strip():
                    self.group_colors[str(gk).strip()] = str(gv).strip()
        for g in self.groups:
            if g not in self.group_colors:
                self.group_colors[g] = self._pick_group_color(g)
        if loaded_defaults:
            self.defaults.update(loaded_defaults)
        self.defaults["builtin_groups_vids_dola_px_migrated"] = True
        self.defaults["builtin_groups_muse_migrated"] = True
        self.defaults["builtin_groups_gemini_migrated"] = True
        if not str(self.defaults.get("vids_url") or "").strip():
            self.defaults["vids_url"] = DEFAULT_VIDS_URL
            migrated_builtin_groups = True
        cur_def_muse = str(self.defaults.get("muse_url") or "").strip()
        if not cur_def_muse or cur_def_muse.rstrip("/").lower() in ("https://muse.ai", "https://www.muse.ai"):
            self.defaults["muse_url"] = DEFAULT_MUSE_URL
            migrated_builtin_groups = True
        if not self.defaults.get("muse_cooldown_hours"):
            self.defaults["muse_cooldown_hours"] = DEFAULT_MUSE_COOLDOWN_HOURS
        if not str(self.defaults.get("gemini_url") or "").strip():
            self.defaults["gemini_url"] = DEFAULT_GEMINI_URL
            migrated_builtin_groups = True
        if not self.defaults.get("gemini_cooldown_hours"):
            self.defaults["gemini_cooldown_hours"] = DEFAULT_GEMINI_COOLDOWN_HOURS
        if not str(self.defaults.get("pixverse_url") or "").strip():
            self.defaults["pixverse_url"] = DEFAULT_PIXVERSE_URL
        if not str(self.defaults.get("dola_url") or "").strip():
            self.defaults["dola_url"] = DEFAULT_DOLA_URL
        self.defaults["custom_entries"] = _normalize_custom_entries_list(self.defaults.get("custom_entries"))
        self.defaults["last_custom_url"] = str(self.defaults.get("last_custom_url") or "").strip()
        if isinstance(data.get("profiles"), list):
            self.profiles = [self._normalize_profile(x) for x in data["profiles"] if isinstance(x, dict)]
        if isinstance(data.get("daily_flow_points"), dict):
            self.daily_flow_points = self._prune_daily_map(data["daily_flow_points"])
        if isinstance(data.get("daily_rh_used"), dict):
            self.daily_rh_used = self._prune_daily_map(data["daily_rh_used"])
        if isinstance(data.get("daily_rh_status"), dict):
            self.daily_rh_status = self._prune_daily_map(data["daily_rh_status"])
        if isinstance(data.get("daily_pixverse_used"), dict):
            self.daily_pixverse_used = self._prune_daily_map(data["daily_pixverse_used"])
        if isinstance(data.get("daily_pixverse_status"), dict):
            self.daily_pixverse_status = self._prune_daily_map(data["daily_pixverse_status"])
        if isinstance(data.get("dola_cooldown_map"), dict):
            self.dola_cooldown_map = dict(data["dola_cooldown_map"])
        if isinstance(data.get("muse_cooldown_map"), dict):
            self.muse_cooldown_map = dict(data["muse_cooldown_map"])
        if isinstance(data.get("gemini_cooldown_map"), dict):
            self.gemini_cooldown_map = dict(data["gemini_cooldown_map"])
        if isinstance(data.get("vids_monthly_map"), dict):
            self.vids_monthly_map = dict(data["vids_monthly_map"])
        if isinstance(data.get("daily_gpt_quota"), dict):
            self.daily_gpt_quota = self._prune_daily_map(data["daily_gpt_quota"])

        upgraded = bool(migrated_builtin_groups)
        # 记忆页面改为固定页模式：仅在用户显式点击「记在线页」时保存，关闭任何自动后台改写
        if self.defaults.get("auto_remember_urls"):
            self.defaults["auto_remember_urls"] = False
            upgraded = True

        # 自动为已有非原始默认 Flow 记忆页补全 ?hl=zh-CN（不重复添加，不改原始默认链接），并清理残留临时 fc_pid 锚点
        if self.defaults.get("auto_flow_zh_cn", True):
            for p in self.profiles:
                cur_flow = str(p.get("flow_url") or "").strip()
                cleaned_flow = strip_launch_profile_tag(cur_flow)
                if cleaned_flow != cur_flow:
                    p["flow_url"] = cleaned_flow
                    cur_flow = cleaned_flow
                    upgraded = True
                if cur_flow and not is_default_flow_url(cur_flow):
                    new_flow = ensure_flow_url_zh_cn(cur_flow)
                    if new_flow != cur_flow:
                        p["flow_url"] = new_flow
                        upgraded = True
                cur_rh = str(p.get("runninghub_url") or "").strip()
                cleaned_rh = strip_launch_profile_tag(cur_rh)
                if cleaned_rh != cur_rh:
                    p["runninghub_url"] = cleaned_rh
                    upgraded = True
                cur_gpt = str(p.get("gpt_url") or "").strip()
                cleaned_gpt = strip_launch_profile_tag(cur_gpt)
                if cleaned_gpt != cur_gpt:
                    p["gpt_url"] = cleaned_gpt
                    upgraded = True
                if not p.get("gpt_url"):
                    p["gpt_url"] = str(self.defaults.get("gpt_url") or DEFAULT_GPT_URL)
                    upgraded = True
                cur_vids = str(p.get("vids_url") or "").strip()
                cleaned_vids = strip_launch_profile_tag(cur_vids)
                if cleaned_vids != cur_vids:
                    p["vids_url"] = cleaned_vids
                    upgraded = True
                if not p.get("vids_url"):
                    p["vids_url"] = str(self.defaults.get("vids_url") or DEFAULT_VIDS_URL)
                    upgraded = True
                cur_gem = str(p.get("gemini_url") or "").strip()
                cleaned_gem = strip_launch_profile_tag(cur_gem)
                if cleaned_gem != cur_gem:
                    p["gemini_url"] = cleaned_gem
                    upgraded = True
                if not p.get("gemini_url"):
                    p["gemini_url"] = str(self.defaults.get("gemini_url") or DEFAULT_GEMINI_URL)
                    upgraded = True
        else:
            for p in self.profiles:
                cur_vids = str(p.get("vids_url") or "").strip()
                cleaned_vids = strip_launch_profile_tag(cur_vids)
                if cleaned_vids != cur_vids:
                    p["vids_url"] = cleaned_vids
                    upgraded = True
                if not p.get("vids_url"):
                    p["vids_url"] = str(self.defaults.get("vids_url") or DEFAULT_VIDS_URL)
                    upgraded = True
                if not p.get("gpt_url"):
                    p["gpt_url"] = str(self.defaults.get("gpt_url") or DEFAULT_GPT_URL)
                    upgraded = True
                cur_gem = str(p.get("gemini_url") or "").strip()
                cleaned_gem = strip_launch_profile_tag(cur_gem)
                if cleaned_gem != cur_gem:
                    p["gemini_url"] = cleaned_gem
                    upgraded = True
                if not p.get("gemini_url"):
                    p["gemini_url"] = str(self.defaults.get("gemini_url") or DEFAULT_GEMINI_URL)
                    upgraded = True
        if upgraded:
            self.save()
        self._rebuild_indexes()

    def save(self, *, rebuild_indexes: bool = True, deferred: bool = False) -> Path:
        with self._save_lock:
            if self._batch_depth > 0:
                self._batch_dirty = True
                if rebuild_indexes:
                    self._batch_rebuild_idx = True
                return self.file_path
            if deferred:
                self._deferred_dirty = True
                if rebuild_indexes:
                    self._deferred_rebuild_idx = True
                if self._deferred_timer is not None:
                    try:
                        self._deferred_timer.cancel()
                    except Exception:
                        pass
                tmr = threading.Timer(0.4, self.flush_save)
                tmr.daemon = True
                self._deferred_timer = tmr
                tmr.start()
                return self.file_path
            # Immediate save cancels any pending deferred timer covering the same state
            if self._deferred_timer is not None:
                try:
                    self._deferred_timer.cancel()
                except Exception:
                    pass
                self._deferred_timer = None
            self._deferred_dirty = False
            self._deferred_rebuild_idx = False

            self.workspace_dir.mkdir(parents=True, exist_ok=True)
            self.daily_flow_points = self._prune_daily_map(self.daily_flow_points)
            self.daily_rh_used = self._prune_daily_map(self.daily_rh_used)
            self.daily_rh_status = self._prune_daily_map(self.daily_rh_status)
            self.daily_pixverse_used = self._prune_daily_map(self.daily_pixverse_used)
            self.daily_pixverse_status = self._prune_daily_map(self.daily_pixverse_status)
            self.daily_gpt_quota = self._prune_daily_map(self.daily_gpt_quota)
            payload = {
                "version": 2,
                "installations": self.installations,
                "groups": self.groups,
                "group_colors": self.group_colors,
                "profiles": self.profiles,
                "daily_flow_points": self.daily_flow_points,
                "daily_rh_used": self.daily_rh_used,
                "daily_rh_status": self.daily_rh_status,
                "daily_pixverse_used": self.daily_pixverse_used,
                "daily_pixverse_status": self.daily_pixverse_status,
                "dola_cooldown_map": self.dola_cooldown_map,
                "muse_cooldown_map": self.muse_cooldown_map,
                "gemini_cooldown_map": self.gemini_cooldown_map,
                "vids_monthly_map": self.vids_monthly_map,
                "daily_gpt_quota": self.daily_gpt_quota,
                "defaults": self.defaults,
            }
            serialized = json.dumps(payload, ensure_ascii=False, indent=2)
            if serialized != self._last_saved_json or not self.file_path.is_file():
                tmp = self.file_path.with_suffix(".json.tmp")
                tmp.write_text(serialized, encoding="utf-8")
                os.replace(tmp, self.file_path)
                self._last_saved_json = serialized
            if rebuild_indexes:
                self._rebuild_indexes()
            return self.file_path

    def _pick_group_color(self, name: str) -> str:
        g = str(name or "").strip()
        if g in DEFAULT_GROUP_COLORS:
            return DEFAULT_GROUP_COLORS[g]
        low = g.lower()
        if "ultra" in low:
            return "#9333EA"
        if "pro" in low and "flow" in low:
            return "#0284C7"
        if "flow" in low:
            return "#2563EB"
        if "vids" in low:
            return "#EA580C"
        if "dola" in low or "seedance" in low:
            return "#0EA5E9"
        if "pixverse" in low or "pixi" in low:
            return "#EC4899"
        if "muse" in low:
            return "#4F46E5"
        if "gemini" in low:
            return "#0891B2"
        if "rh" in low or "runninghub" in low:
            return "#7C3AED"
        if "gpt" in low or "chatgpt" in low:
            return "#10A37F"
        used = {c for k, c in self.group_colors.items() if k in self.groups}
        for c in EXTRA_GROUP_PALETTE:
            if c not in used:
                return c
        idx = abs(sum(ord(ch) for ch in g)) % len(EXTRA_GROUP_PALETTE)
        return EXTRA_GROUP_PALETTE[idx]

    @staticmethod
    def _clean_group_list(raw_groups) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        if isinstance(raw_groups, str):
            raw_list = [x.strip() for x in re.split(r"[,，|;；]+", raw_groups) if x.strip()]
        elif isinstance(raw_groups, (list, tuple, set)):
            raw_list = [str(x or "").strip() for x in raw_groups if str(x or "").strip()]
        else:
            raw_list = []
        for g in raw_list:
            if g not in seen:
                seen.add(g)
                out.append(g)
        return out or ["默认分组"]

    def _normalize_profile(self, raw: dict) -> dict:
        kind = _guess_browser_kind(raw.get("exe_path", ""), raw.get("browser_kind", ""))
        raw_groups = raw.get("groups")
        if not raw_groups:
            raw_groups = [raw.get("group") or "默认分组"]
        groups = self._clean_group_list(raw_groups)
        for g in groups:
            if g not in self.groups:
                self.groups.append(g)
            if g not in self.group_colors:
                self.group_colors[g] = self._pick_group_color(g)
        return {
            "id": str(raw.get("id") or uuid.uuid4().hex[:12]),
            "installation_id": str(raw.get("installation_id") or ""),
            "browser_kind": kind,
            "exe_path": str(raw.get("exe_path") or "").strip(),
            "user_data_dir": str(raw.get("user_data_dir") or "").strip(),
            "profile_dir": str(raw.get("profile_dir") or "Default").strip() or "Default",
            "display_name": str(raw.get("display_name") or raw.get("profile_dir") or "Default").strip(),
            "remark": str(raw.get("remark") or "").strip(),
            "email": str(raw.get("email") or "").strip(),
            "group": groups[0],
            "groups": groups,
            "flow_url": str(raw.get("flow_url") or "").strip(),
            "vids_url": str(raw.get("vids_url") or "").strip(),
            "runninghub_url": str(raw.get("runninghub_url") or "").strip(),
            "gpt_url": str(raw.get("gpt_url") or "").strip(),
            "gemini_url": str(raw.get("gemini_url") or "").strip(),
            "pixverse_url": str(raw.get("pixverse_url") or "").strip(),
            "dola_url": str(raw.get("dola_url") or "").strip(),
            "muse_url": str(raw.get("muse_url") or "").strip(),
            "muse_name": normalize_muse_name(raw.get("muse_name") or ""),
            "instance_id": str(raw.get("instance_id") or "").strip(),
            "enabled": bool(raw.get("enabled", True)),
            "last_used_at": str(raw.get("last_used_at") or "").strip(),
            "flow_points_last": int(raw["flow_points_last"]) if raw.get("flow_points_last") is not None else None,
            "flow_points_date": str(raw.get("flow_points_date") or "").strip(),
            "flow_points_updated_at": str(raw.get("flow_points_updated_at") or "").strip(),
            "rh_used_date": str(raw.get("rh_used_date") or "").strip(),
            "rh_used_at": str(raw.get("rh_used_at") or "").strip(),
            "rh_status_today": str(raw.get("rh_status_today") or "").strip().lower(),
            "rh_status_date": str(raw.get("rh_status_date") or "").strip(),
            "rh_status_updated_at": str(raw.get("rh_status_updated_at") or "").strip(),
            "rh_not_logged_in": bool(raw.get("rh_not_logged_in", False)),
            "rh_not_logged_in_at": str(raw.get("rh_not_logged_in_at") or "").strip(),
            "rh_not_logged_in_reason": str(raw.get("rh_not_logged_in_reason") or "").strip(),
            "pixverse_used_date": str(raw.get("pixverse_used_date") or "").strip(),
            "pixverse_used_at": str(raw.get("pixverse_used_at") or "").strip(),
            "pixverse_points": int(raw["pixverse_points"]) if raw.get("pixverse_points") is not None else None,
            "pixverse_points_date": str(raw.get("pixverse_points_date") or "").strip(),
            "pixverse_status_today": str(raw.get("pixverse_status_today") or "").strip().lower(),
            "pixverse_status_date": str(raw.get("pixverse_status_date") or "").strip(),
            "pixverse_status_updated_at": str(raw.get("pixverse_status_updated_at") or "").strip(),
            "pixverse_not_logged_in": bool(raw.get("pixverse_not_logged_in", False)),
            "pixverse_not_logged_in_at": str(raw.get("pixverse_not_logged_in_at") or "").strip(),
            "pixverse_not_logged_in_reason": str(raw.get("pixverse_not_logged_in_reason") or "").strip(),
            "dola_last_used_at": str(raw.get("dola_last_used_at") or "").strip(),
            "dola_cooldown_until": float(raw.get("dola_cooldown_until") or 0.0),
            "dola_cooldown_days": max(1, int(raw.get("dola_cooldown_days") or DEFAULT_DOLA_COOLDOWN_DAYS)),
            "dola_not_logged_in": bool(raw.get("dola_not_logged_in", False)),
            "dola_not_logged_in_at": str(raw.get("dola_not_logged_in_at") or "").strip(),
            "dola_not_logged_in_reason": str(raw.get("dola_not_logged_in_reason") or "").strip(),
            "dola_last_block_reason": str(raw.get("dola_last_block_reason") or "").strip(),
            "muse_last_used_at": str(raw.get("muse_last_used_at") or "").strip(),
            "muse_cooldown_until": float(raw.get("muse_cooldown_until") or 0.0),
            "muse_cooldown_hours": max(1, int(raw.get("muse_cooldown_hours") or DEFAULT_MUSE_COOLDOWN_HOURS)),
            "muse_cooldown_reason": str(raw.get("muse_cooldown_reason") or "").strip(),
            "muse_not_logged_in": bool(raw.get("muse_not_logged_in", False)),
            "muse_not_logged_in_at": str(raw.get("muse_not_logged_in_at") or "").strip(),
            "muse_not_logged_in_reason": str(raw.get("muse_not_logged_in_reason") or "").strip(),
            "muse_last_block_reason": str(raw.get("muse_last_block_reason") or "").strip(),
            "gemini_last_used_at": str(raw.get("gemini_last_used_at") or "").strip(),
            "gemini_cooldown_until": float(raw.get("gemini_cooldown_until") or 0.0),
            "gemini_cooldown_hours": max(1, int(raw.get("gemini_cooldown_hours") or DEFAULT_GEMINI_COOLDOWN_HOURS)),
            "gemini_cooldown_reason": str(raw.get("gemini_cooldown_reason") or "").strip(),
            "gemini_not_logged_in": bool(raw.get("gemini_not_logged_in", False)),
            "gemini_not_logged_in_at": str(raw.get("gemini_not_logged_in_at") or "").strip(),
            "gemini_not_logged_in_reason": str(raw.get("gemini_not_logged_in_reason") or "").strip(),
            "gemini_last_block_reason": str(raw.get("gemini_last_block_reason") or "").strip(),
            "vids_tier": (
                "pro" if str(raw.get("vids_tier") or "").strip().lower() == "pro"
                else ("normal" if str(raw.get("vids_tier") or "").strip().lower() == "normal" else "")
            ),
            "vids_exhausted_until": float(raw.get("vids_exhausted_until") or 0.0),
            "vids_exhausted_month": str(raw.get("vids_exhausted_month") or "").strip(),
            "vids_exhausted_at": str(raw.get("vids_exhausted_at") or "").strip(),
            "vids_exhausted_reason": str(raw.get("vids_exhausted_reason") or "").strip(),
            "gpt_used_today": int(raw["gpt_used_today"]) if raw.get("gpt_used_today") is not None else None,
            "gpt_limit_today": max(1, int(raw.get("gpt_limit_today") or 3)),
            "gpt_quota_date": str(raw.get("gpt_quota_date") or "").strip(),
            "gpt_quota_updated_at": str(raw.get("gpt_quota_updated_at") or "").strip(),
            "gpt_cooldown_until": float(raw.get("gpt_cooldown_until") or 0.0),
            "gpt_cooldown_reason": str(raw.get("gpt_cooldown_reason") or "").strip(),
        }

    # ──────────────────────────────── 安装目录探测 & 扫描
    @staticmethod
    def discover_standard_installations() -> list[dict]:
        """探测本机常见 Chrome / Brave / Edge 可执行文件与默认 User Data 路径。"""
        pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        pf86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        local = os.environ.get("LOCALAPPDATA", "")

        candidates = [
            (
                "chrome",
                "Google Chrome",
                [
                    os.path.join(pf, r"Google\Chrome\Application\chrome.exe"),
                    os.path.join(pf86, r"Google\Chrome\Application\chrome.exe"),
                    os.path.join(local, r"Google\Chrome\Application\chrome.exe") if local else "",
                ],
                os.path.join(local, r"Google\Chrome\User Data") if local else "",
            ),
            (
                "brave",
                "Brave Browser (狮子头)",
                [
                    os.path.join(pf, r"BraveSoftware\Brave-Browser\Application\brave.exe"),
                    os.path.join(pf86, r"BraveSoftware\Brave-Browser\Application\brave.exe"),
                    os.path.join(local, r"BraveSoftware\Brave-Browser\Application\brave.exe") if local else "",
                ],
                os.path.join(local, r"BraveSoftware\Brave-Browser\User Data") if local else "",
            ),
            (
                "edge",
                "Microsoft Edge",
                [
                    os.path.join(pf86, r"Microsoft\Edge\Application\msedge.exe"),
                    os.path.join(pf, r"Microsoft\Edge\Application\msedge.exe"),
                ],
                os.path.join(local, r"Microsoft\Edge\User Data") if local else "",
            ),
        ]

        found = []
        for kind, name, exe_list, ud_dir in candidates:
            exe_hit = next((p for p in exe_list if p and os.path.isfile(p)), "")
            if not exe_hit:
                continue
            found.append({
                "id": f"inst_{kind}",
                "name": name,
                "browser_kind": kind,
                "exe_path": exe_hit,
                "user_data_dir": ud_dir if (ud_dir and os.path.isdir(ud_dir)) else "",
            })
        return found

    def register_installation(self, name: str, exe_path: str, user_data_dir: str = "", browser_kind: str = "") -> dict:
        exe_norm = _norm_path_key(exe_path)
        ud_norm = _norm_path_key(user_data_dir)
        kind = browser_kind or _guess_browser_kind(exe_path, name)
        for inst in self.installations:
            if _norm_path_key(inst.get("exe_path", "")) == exe_norm and _norm_path_key(inst.get("user_data_dir", "")) == ud_norm:
                inst["name"] = name or inst.get("name") or _browser_kind_label(kind)
                inst["browser_kind"] = kind
                return inst
        inst = {
            "id": f"inst_{uuid.uuid4().hex[:8]}",
            "name": name or _browser_kind_label(kind),
            "browser_kind": kind,
            "exe_path": str(exe_path).strip(),
            "user_data_dir": str(user_data_dir).strip(),
        }
        self.installations.append(inst)
        return inst

    def scan_user_data_profiles(self, installation: dict, *, group: str = "默认分组") -> tuple[int, int]:
        """
        从单个 Chromium User Data 目录的 `Local State` 读取 `profile.info_cache`，
        增量合并至 `self.profiles`（保留已有分组、备注与记忆 URL）。
        """
        ud_raw = str((installation or {}).get("user_data_dir") or "").strip()
        if not ud_raw:
            return 0, 0
        ud_path = Path(ud_raw)
        local_state = ud_path / "Local State"
        if not local_state.is_file():
            return 0, 0
        try:
            data = json.loads(local_state.read_text(encoding="utf-8"))
        except Exception:
            return 0, 0

        info_cache = (data.get("profile") or {}).get("info_cache")
        if not isinstance(info_cache, dict):
            return 0, 0

        exe_path = str((installation or {}).get("exe_path") or "").strip()
        kind = str((installation or {}).get("browser_kind") or _guess_browser_kind(exe_path, (installation or {}).get("name", "")))
        inst_id = str((installation or {}).get("id") or "")

        existing_map = {
            (_norm_path_key(p.get("user_data_dir", "")), str(p.get("profile_dir") or "")): p
            for p in self.profiles
        }

        added = 0
        updated = 0
        for pdir, info in sorted(info_cache.items(), key=lambda kv: natural_profile_sort_key(str(kv[0]))):
            if not isinstance(info, dict):
                continue
            pdir_str = str(pdir).strip()
            if not pdir_str:
                continue
            disp = str(info.get("name") or info.get("shortcut_name") or pdir_str).strip()
            email = str(info.get("user_name") or "").strip()
            key = (_norm_path_key(ud_raw), pdir_str)
            cur = existing_map.get(key)
            if cur is not None:
                changed = False
                if exe_path and cur.get("exe_path") != exe_path:
                    cur["exe_path"] = exe_path
                    changed = True
                if inst_id and not cur.get("installation_id"):
                    cur["installation_id"] = inst_id
                    changed = True
                if disp and cur.get("display_name") != disp:
                    cur["display_name"] = disp
                    changed = True
                if email and not cur.get("email"):
                    cur["email"] = email
                    changed = True
                if changed:
                    updated += 1
            else:
                prof = self._normalize_profile({
                    "installation_id": inst_id,
                    "browser_kind": kind,
                    "exe_path": exe_path,
                    "user_data_dir": str(ud_path),
                    "profile_dir": pdir_str,
                    "display_name": disp,
                    "remark": "",
                    "email": email,
                    "group": group or "默认分组",
                    "flow_url": self.defaults.get("flow_url", DEFAULT_FLOW_URL),
                    "vids_url": self.defaults.get("vids_url", DEFAULT_VIDS_URL),
                    "runninghub_url": self.defaults.get("runninghub_url", DEFAULT_RUNNINGHUB_URL),
                    "gpt_url": self.defaults.get("gpt_url", DEFAULT_GPT_URL),
                })
                self.profiles.append(prof)
                existing_map[key] = prof
                added += 1

        if added or updated:
            self.save()
        return added, updated

    def scan_standard_browsers(self) -> tuple[int, int, int]:
        """探测本机标准浏览器并扫描各自的 Local State 分身列表。"""
        discovered = self.discover_standard_installations()
        total_added = 0
        total_updated = 0
        for d in discovered:
            inst = self.register_installation(d["name"], d["exe_path"], d["user_data_dir"], d["browser_kind"])
            a, u = self.scan_user_data_profiles(inst)
            total_added += a
            total_updated += u
        if discovered:
            self.save()
        return len(discovered), total_added, total_updated

    # ──────────────────────────────── .lnk 快捷方式导入
    @staticmethod
    def parse_shortcut_lnk(lnk_path: str, _runner=None) -> dict | None:
        """解析单个 Windows `.lnk` 快捷方式中的浏览器可执行文件与分身参数。"""
        path_obj = Path(str(lnk_path or "").strip())
        if not path_obj.is_file():
            return None

        ps_cmd = (
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:FLOWCUE_LNK_PATH); "
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
            "ConvertTo-Json @{TargetPath=$s.TargetPath; Arguments=$s.Arguments; Description=$s.Description}"
        )
        ps_env = os.environ.copy()
        ps_env["FLOWCUE_LNK_PATH"] = str(path_obj.resolve())
        try:
            if _runner is not None:
                raw_out = _runner(ps_cmd)
            else:
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    env=ps_env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    timeout=10,
                )
                if res.returncode != 0:
                    return None
                raw_out = res.stdout or ""
            info = json.loads(raw_out.strip() or "{}")
        except Exception:
            return None

        target = str(info.get("TargetPath") or "").strip()
        args = str(info.get("Arguments") or "").strip()
        if not target:
            return None

        ud_dir = _extract_cli_flag(args, "user-data-dir")
        prof_dir = _extract_cli_flag(args, "profile-directory") or "Default"
        kind = _guess_browser_kind(target)
        return {
            "exe_path": target,
            "user_data_dir": ud_dir,
            "profile_dir": prof_dir,
            "browser_kind": kind,
            "display_name": path_obj.stem,
            "remark": path_obj.stem,
        }

    @staticmethod
    def parse_shortcut_lnks_batch(lnk_paths: list[str], _runner=None) -> dict[str, dict | None]:
        """批量解析多个 Windows `.lnk` 快捷方式（单次 PowerShell COM 调用，避免 N 次进程启动）。"""
        raw_list = [str(p or "").strip() for p in (lnk_paths or []) if str(p or "").strip()]
        out: dict[str, dict | None] = {}
        existing: list[tuple[str, Path]] = []
        for p_str in raw_list:
            po = Path(p_str)
            if not po.is_file():
                out[p_str] = None
            else:
                existing.append((p_str, po))
        if not existing:
            return out
        if _runner is not None or len(existing) == 1:
            for p_str, _po in existing:
                out[p_str] = BrowserManagerModel.parse_shortcut_lnk(p_str, _runner=_runner)
            return out

        tmp_list_path = ""
        try:
            with tempfile.NamedTemporaryFile(mode="w", suffix=".json", encoding="utf-8", delete=False) as tf:
                json.dump([str(po.resolve()) for _s, po in existing], tf, ensure_ascii=False)
                tmp_list_path = tf.name
            ps_cmd = (
                "$sh=New-Object -ComObject WScript.Shell; "
                "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
                "$paths=Get-Content -Raw -Encoding UTF8 -LiteralPath $env:FLOWCUE_LNK_LIST | ConvertFrom-Json; "
                "$res=@(); "
                "foreach($p in @($paths)){ "
                "  try { $s=$sh.CreateShortcut([string]$p); $res += @{Path=[string]$p; TargetPath=[string]$s.TargetPath; Arguments=[string]$s.Arguments; Description=[string]$s.Description} } "
                "  catch { $res += @{Path=[string]$p; TargetPath=''; Arguments=''; Description=''} } "
                "}; "
                "ConvertTo-Json -InputObject @($res) -Compress"
            )
            ps_env = os.environ.copy()
            ps_env["FLOWCUE_LNK_LIST"] = tmp_list_path
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                env=ps_env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=max(15, min(60, 10 + len(existing))),
            )
            if res.returncode != 0:
                raise RuntimeError(res.stderr or "batch shortcut parse failed")
            parsed_arr = json.loads((res.stdout or "").strip() or "[]")
            if isinstance(parsed_arr, dict):
                parsed_arr = [parsed_arr]
            by_idx_items = list(parsed_arr)
            for idx, (orig_s, po) in enumerate(existing):
                info = by_idx_items[idx] if idx < len(by_idx_items) and isinstance(by_idx_items[idx], dict) else {}
                target = str(info.get("TargetPath") or "").strip()
                args = str(info.get("Arguments") or "").strip()
                if not target:
                    out[orig_s] = None
                    continue
                ud_dir = _extract_cli_flag(args, "user-data-dir")
                prof_dir = _extract_cli_flag(args, "profile-directory") or "Default"
                kind = _guess_browser_kind(target)
                out[orig_s] = {
                    "exe_path": target,
                    "user_data_dir": ud_dir,
                    "profile_dir": prof_dir,
                    "browser_kind": kind,
                    "display_name": po.stem,
                    "remark": po.stem,
                }
            return out
        except Exception:
            for p_str, _po in existing:
                out[p_str] = BrowserManagerModel.parse_shortcut_lnk(p_str, _runner=_runner)
            return out
        finally:
            if tmp_list_path:
                try:
                    os.unlink(tmp_list_path)
                except OSError:
                    pass

    def import_shortcut_files(self, paths: list[str], *, group: str = "默认分组", _runner=None) -> tuple[int, list[str]]:
        imported = 0
        skipped: list[str] = []
        existing = {
            (_norm_path_key(p.get("exe_path", "")), _norm_path_key(p.get("user_data_dir", "")), str(p.get("profile_dir") or ""))
            for p in self.profiles
        }
        parsed_map = self.parse_shortcut_lnks_batch(list(paths or []), _runner=_runner)
        with self.batch_save(rebuild_indexes=True):
            for p_str in paths or []:
                parsed = parsed_map.get(str(p_str or "").strip())
                if not parsed:
                    skipped.append(str(p_str))
                    continue
                inst = self.register_installation(
                    _browser_kind_label(parsed["browser_kind"]),
                    parsed["exe_path"],
                    parsed["user_data_dir"],
                    parsed["browser_kind"],
                )
                key = (_norm_path_key(parsed["exe_path"]), _norm_path_key(parsed["user_data_dir"]), parsed["profile_dir"])
                if key in existing:
                    continue
                prof = self._normalize_profile({
                    **parsed,
                    "installation_id": inst["id"],
                    "group": group or "默认分组",
                    "flow_url": self.defaults.get("flow_url", DEFAULT_FLOW_URL),
                    "vids_url": self.defaults.get("vids_url", DEFAULT_VIDS_URL),
                    "runninghub_url": self.defaults.get("runninghub_url", DEFAULT_RUNNINGHUB_URL),
                    "gpt_url": self.defaults.get("gpt_url", DEFAULT_GPT_URL),
                })
                self.profiles.append(prof)
                existing.add(key)
                imported += 1
            if imported:
                self.save()

        return imported, skipped

    # ──────────────────────────────── 分身增删改 & 分组操作
    def add_profile(self, data: dict) -> dict:
        prof = self._normalize_profile(data)
        if not prof["flow_url"]:
            prof["flow_url"] = self.defaults.get("flow_url", DEFAULT_FLOW_URL)
        else:
            prof["flow_url"] = ensure_flow_url_zh_cn(prof["flow_url"])
        if not prof.get("vids_url"):
            prof["vids_url"] = self.defaults.get("vids_url", DEFAULT_VIDS_URL)
        else:
            prof["vids_url"] = strip_launch_profile_tag(prof["vids_url"])
        if not prof["runninghub_url"]:
            prof["runninghub_url"] = self.defaults.get("runninghub_url", DEFAULT_RUNNINGHUB_URL)
        if not prof.get("gpt_url"):
            prof["gpt_url"] = self.defaults.get("gpt_url", DEFAULT_GPT_URL)
        self.profiles.append(prof)
        self.save()
        return prof

    def get_profile(self, profile_id: str) -> dict | None:
        self._ensure_indexes()
        hit = self._idx_by_id.get(profile_id)
        if hit is not None:
            return hit
        return next((p for p in self.profiles if p.get("id") == profile_id), None)

    @staticmethod
    def get_profile_groups(profile: dict) -> list[str]:
        raw_gs = (profile or {}).get("groups")
        if isinstance(raw_gs, list) and raw_gs:
            out: list[str] = []
            seen: set[str] = set()
            for x in raw_gs:
                s = str(x or "").strip()
                if s and s not in seen:
                    seen.add(s)
                    out.append(s)
            if out:
                return out
        g = str((profile or {}).get("group") or "默认分组").strip() or "默认分组"
        return [g]

    @classmethod
    def profile_in_group(cls, profile: dict, group_name: str) -> bool:
        target = str(group_name or "").strip()
        if not target or target == "__ALL__":
            return True
        return target in cls.get_profile_groups(profile)

    def get_group_color(self, group_name: str) -> str:
        g = str(group_name or "").strip() or "默认分组"
        col = self.group_colors.get(g)
        if not col:
            col = self._pick_group_color(g)
            self.group_colors[g] = col
        return col

    def set_group_color(self, group_name: str, color_hex: str) -> None:
        g = str(group_name or "").strip()
        c = str(color_hex or "").strip()
        if g and c:
            self.group_colors[g] = c
            self.save()

    def set_profile_groups(self, profile_id: str, groups: list[str]) -> dict | None:
        prof = self.get_profile(profile_id)
        if not prof:
            return None
        clean_gs = self._clean_group_list(groups)
        for g in clean_gs:
            if g not in self.groups:
                self.groups.append(g)
            if g not in self.group_colors:
                self.group_colors[g] = self._pick_group_color(g)
        prof["groups"] = clean_gs
        prof["group"] = clean_gs[0]
        self.save()
        return prof

    def add_group_to_profiles(self, profile_ids: list[str], group_name: str) -> int:
        g = str(group_name or "").strip()
        if not g:
            return 0
        if g not in self.groups:
            self.groups.append(g)
        if g not in self.group_colors:
            self.group_colors[g] = self._pick_group_color(g)
        id_set = set(profile_ids or [])
        changed = 0
        for p in self.profiles:
            if p.get("id") not in id_set:
                continue
            cur = self.get_profile_groups(p)
            if g in cur:
                continue
            if cur == ["默认分组"] and g != "默认分组":
                new_gs = [g]
            else:
                new_gs = cur + [g]
            p["groups"] = new_gs
            p["group"] = new_gs[0]
            changed += 1
        if changed:
            self.save()
        return changed

    def remove_group_from_profiles(self, profile_ids: list[str], group_name: str) -> int:
        g = str(group_name or "").strip()
        if not g:
            return 0
        id_set = set(profile_ids or [])
        changed = 0
        for p in self.profiles:
            if p.get("id") not in id_set:
                continue
            cur = self.get_profile_groups(p)
            if g not in cur:
                continue
            new_gs = [x for x in cur if x != g] or ["默认分组"]
            p["groups"] = new_gs
            p["group"] = new_gs[0]
            changed += 1
        if changed:
            self.save()
        return changed

    def toggle_group_on_profiles(self, profile_ids: list[str], group_name: str) -> tuple[bool, int]:
        g = str(group_name or "").strip()
        if not g:
            return False, 0
        id_set = set(profile_ids or [])
        targets = [p for p in self.profiles if p.get("id") in id_set]
        if not targets:
            return False, 0
        all_have = all(g in self.get_profile_groups(p) for p in targets)
        if all_have:
            cnt = self.remove_group_from_profiles(profile_ids, g)
            return False, cnt
        cnt = self.add_group_to_profiles(profile_ids, g)
        return True, cnt

    def update_profile_fields(self, profile_id: str, **fields) -> dict | None:
        prof = self.get_profile(profile_id)
        if not prof:
            return None
        for k, v in fields.items():
            if k in prof and k not in ("group", "groups"):
                prof[k] = v
        if "groups" in fields and fields["groups"] is not None:
            clean_gs = self._clean_group_list(fields["groups"])
            prof["groups"] = clean_gs
            prof["group"] = clean_gs[0]
        elif "group" in fields and fields["group"] is not None:
            g = str(fields["group"] or "").strip() or "默认分组"
            prof["group"] = g
            prof["groups"] = [g]
        if "flow_url" in fields:
            cleaned_f = strip_launch_profile_tag(str(prof.get("flow_url") or "").strip())
            if self.defaults.get("auto_flow_zh_cn", True):
                cleaned_f = ensure_flow_url_zh_cn(cleaned_f)
            prof["flow_url"] = cleaned_f
        if "vids_url" in fields:
            prof["vids_url"] = strip_launch_profile_tag(str(prof.get("vids_url") or "").strip())
        if "runninghub_url" in fields:
            prof["runninghub_url"] = strip_launch_profile_tag(str(prof.get("runninghub_url") or "").strip())
        if "gpt_url" in fields:
            prof["gpt_url"] = strip_launch_profile_tag(str(prof.get("gpt_url") or "").strip())
        if "pixverse_url" in fields:
            prof["pixverse_url"] = strip_launch_profile_tag(str(prof.get("pixverse_url") or "").strip())
        if "dola_url" in fields:
            prof["dola_url"] = strip_launch_profile_tag(str(prof.get("dola_url") or "").strip())
        if "muse_url" in fields:
            prof["muse_url"] = strip_launch_profile_tag(str(prof.get("muse_url") or "").strip())
        if "muse_name" in fields:
            clean_mn = normalize_muse_name(fields.get("muse_name") or "")
            if clean_mn:
                dup = self.find_duplicate_muse_name(clean_mn, exclude_profile_id=str(prof.get("id") or ""))
                if dup is not None:
                    dup_lbl = dup.get("remark") or dup.get("display_name") or dup.get("profile_dir") or dup.get("id")
                    raise ValueError(f"Muse 名称「{clean_mn}」已被分身「{dup_lbl}」占用，请使用唯一名称。")
            prof["muse_name"] = clean_mn
            self._rebuild_indexes()
        for g in self.get_profile_groups(prof):
            if g not in self.groups:
                self.groups.append(g)
            if g not in self.group_colors:
                self.group_colors[g] = self._pick_group_color(g)
        self.save()
        return prof

    def remove_profiles(self, profile_ids: list[str]) -> int:
        id_set = set(profile_ids or [])
        before = len(self.profiles)
        self.profiles = [p for p in self.profiles if p.get("id") not in id_set]
        removed = before - len(self.profiles)
        if removed:
            self.save()
        return removed

    def add_group(self, name: str, color: str = "") -> bool:
        g = str(name or "").strip()
        if not g or g in self.groups:
            return False
        self.groups.append(g)
        self.group_colors[g] = str(color or "").strip() or self._pick_group_color(g)
        self.save()
        return True

    def rename_group(self, old_name: str, new_name: str) -> bool:
        old_g = str(old_name or "").strip()
        new_g = str(new_name or "").strip()
        if not old_g or not new_g or old_g == "默认分组" or new_g in self.groups or old_g not in self.groups:
            return False
        idx = self.groups.index(old_g)
        self.groups[idx] = new_g
        if old_g in self.group_colors:
            self.group_colors[new_g] = self.group_colors.pop(old_g)
        for p in self.profiles:
            cur = self.get_profile_groups(p)
            if old_g in cur:
                new_gs = self._clean_group_list([new_g if x == old_g else x for x in cur])
                p["groups"] = new_gs
                p["group"] = new_gs[0]
        self.save()
        return True

    def remove_group(self, name: str) -> bool:
        g = str(name or "").strip()
        if not g or g == "默认分组" or g not in self.groups:
            return False
        self.groups.remove(g)
        self.group_colors.pop(g, None)
        for p in self.profiles:
            cur = self.get_profile_groups(p)
            if g in cur:
                new_gs = [x for x in cur if x != g] or ["默认分组"]
                p["groups"] = new_gs
                p["group"] = new_gs[0]
        self.save()
        return True

    # ──────────────────────────────── 在线客户端匹配与页面记忆
    @staticmethod
    def _conflicts_with_client(prof: dict, iid: str, email: str) -> bool:
        p_iid = str(prof.get("instance_id") or "").strip()
        if iid and p_iid and p_iid != iid:
            return True
        p_email = str(prof.get("email") or "").strip().lower()
        if email and p_email and p_email != email:
            return True
        return False

    def _claim_instance_id(self, target_prof: dict, iid: str) -> bool:
        """确保每个 instance_id 全局唯一绑定到一个分身（自动剥离之前被错绑/串行占用的旧记录）。"""
        clean_iid = str(iid or "").strip()
        if not clean_iid or target_prof is None:
            return False
        changed = False
        for other in self.profiles:
            if other is not target_prof and str(other.get("instance_id") or "").strip() == clean_iid:
                other["instance_id"] = ""
                changed = True
        if str(target_prof.get("instance_id") or "").strip() != clean_iid:
            target_prof["instance_id"] = clean_iid
            changed = True
        return changed

    def clear_instance_bindings(self, profile_ids: list[str] | None = None) -> int:
        """解除指定分身（或全部分身）的旧 instance_id 绑定，用于一键修复历史串行错配。"""
        id_filter = set(profile_ids) if profile_ids is not None else None
        cleared = 0
        for p in self.profiles:
            if id_filter is not None and p.get("id") not in id_filter:
                continue
            if str(p.get("instance_id") or "").strip():
                p["instance_id"] = ""
                cleared += 1
        if cleared:
            self.save()
        return cleared

    def reset_profile_urls(
        self,
        profile_ids: list[str],
        *,
        reset_flow: bool = True,
        reset_vids: bool = True,
        reset_rh: bool = True,
        reset_gpt: bool = True,
    ) -> int:
        """将指定分身的 Flow / Vids / RunningHub / ChatGPT 记忆页恢复为默认入口链接。"""
        id_set = set(profile_ids or [])
        if not id_set:
            return 0
        def_flow = str(self.defaults.get("flow_url") or DEFAULT_FLOW_URL)
        def_vids = str(self.defaults.get("vids_url") or DEFAULT_VIDS_URL)
        def_rh = str(self.defaults.get("runninghub_url") or DEFAULT_RUNNINGHUB_URL)
        def_gpt = str(self.defaults.get("gpt_url") or DEFAULT_GPT_URL)
        changed = 0
        for p in self.profiles:
            if p.get("id") not in id_set:
                continue
            row_changed = False
            if reset_flow and p.get("flow_url") != def_flow:
                p["flow_url"] = def_flow
                row_changed = True
            if reset_vids and p.get("vids_url") != def_vids:
                p["vids_url"] = def_vids
                row_changed = True
            if reset_rh and p.get("runninghub_url") != def_rh:
                p["runninghub_url"] = def_rh
                row_changed = True
            if reset_gpt and p.get("gpt_url") != def_gpt:
                p["gpt_url"] = def_gpt
                row_changed = True
            if row_changed:
                changed += 1
        if changed:
            self.save()
        return changed

    def match_client_to_profile(self, client_info: dict) -> dict | None:
        if not isinstance(client_info, dict):
            return None
        self._ensure_indexes()

        # Priority 0: 确定性启动标识 (#fc_pid=<profile_id>) — 即使多开乱序上线/共享 User Data 也 100% 精确对号
        lpid = str(client_info.get("launch_profile_id") or "").strip()
        if not lpid and client_info.get("url"):
            lpid, _ = extract_launch_profile_id(client_info.get("url") or "")
        if lpid:
            hit = self.get_profile(lpid)
            if hit is not None:
                return hit

        iid = str(client_info.get("instance_id") or "").strip()
        if iid:
            hit = self._idx_by_iid.get(iid)
            if hit is not None and hit.get("instance_id") == iid:
                return hit
            hit = next((p for p in self.profiles if p.get("instance_id") == iid), None)
            if hit is not None:
                self._idx_by_iid[iid] = hit
                return hit

        email = str(client_info.get("email") or "").strip().lower()
        c_ud = _norm_path_key(client_info.get("user_data_dir") or "")
        c_pdir = str(client_info.get("profile_dir") or "").strip()

        if email:
            em_cands = self._idx_by_email.get(email) or []
            if c_pdir:
                c_pdir_low = c_pdir.lower()
                for p in em_cands:
                    if (
                        str(p.get("profile_dir") or "").lower() == c_pdir_low
                        and not (iid and p.get("instance_id") and p.get("instance_id") != iid)
                    ):
                        return p
            for p in em_cands:
                if not (iid and p.get("instance_id") and p.get("instance_id") != iid):
                    return p

        # 仅当该 User Data 目录是“单分身独立隔离目录”时才允许按 (user_data_dir, profile_dir) 兜底，
        # 共享同一个 User Data 的多开浏览器命令行只会报告首个启动分身的 profile_dir，绝不能跨分身误配！
        is_isolated_ud = bool(c_ud) and len(self._idx_by_ud.get(c_ud, ())) <= 1
        if is_isolated_ud and c_pdir:
            for p in self._idx_by_ud_pdir.get((c_ud, c_pdir.lower()), ()):
                if not self._conflicts_with_client(p, iid, email):
                    return p

        # Safe fallback in case external code mutated profile dicts in-place without saving
        if email and c_pdir:
            hit = next(
                (
                    p for p in self.profiles
                    if (p.get("email") or "").strip().lower() == email
                    and str(p.get("profile_dir") or "").lower() == c_pdir.lower()
                    and not (iid and p.get("instance_id") and p.get("instance_id") != iid)
                ),
                None,
            )
            if hit is not None:
                return hit

        if email:
            hit = next(
                (
                    p for p in self.profiles
                    if (p.get("email") or "").strip().lower() == email
                    and not (iid and p.get("instance_id") and p.get("instance_id") != iid)
                ),
                None,
            )
            if hit is not None:
                return hit

        if c_ud and c_pdir:
            ud_cnt = sum(1 for p in self.profiles if _norm_path_key(p.get("user_data_dir", "")) == c_ud)
            if ud_cnt <= 1:
                hit = next(
                    (
                        p for p in self.profiles
                        if _norm_path_key(p.get("user_data_dir", "")) == c_ud
                        and str(p.get("profile_dir") or "").lower() == c_pdir.lower()
                        and not self._conflicts_with_client(p, iid, email)
                    ),
                    None,
                )
                if hit is not None:
                    return hit

        return None

    def bind_client_to_profile(
        self,
        profile_id: str,
        client_info: dict,
        *,
        remember_url: bool = False,
    ) -> dict | None:
        """将新上线的浏览器客户端绑定到指定分身档案（仅同步 instance_id / 邮箱，默认不自动覆写固定记忆页面）。"""
        prof = self.get_profile(profile_id)
        if prof is None or not isinstance(client_info, dict):
            return None

        changed = False
        iid = str(client_info.get("instance_id") or "").strip()
        if iid and self._claim_instance_id(prof, iid):
            changed = True

        email = str(client_info.get("email") or "").strip()
        if email and not prof.get("email"):
            prof["email"] = email
            changed = True

        if remember_url:
            url = strip_launch_profile_tag(str(client_info.get("url") or "").strip())
            platform = str(client_info.get("platform") or "").strip().lower()
            if url:
                if (platform == "runninghub" or _is_concrete_runninghub_url(url)) and _is_concrete_runninghub_url(url):
                    if prof.get("runninghub_url") != url:
                        prof["runninghub_url"] = url
                        changed = True
                elif (platform in ("chatgpt", "gpt") or _is_concrete_gpt_url(url)) and _is_concrete_gpt_url(url):
                    if prof.get("gpt_url") != url:
                        prof["gpt_url"] = url
                        changed = True
                elif (platform == "vids" or _is_concrete_vids_url(url)) and _is_concrete_vids_url(url):
                    cur_vids = prof.get("vids_url") or ""
                    if "/d/" in url or "/d/" not in cur_vids:
                        if cur_vids != url:
                            prof["vids_url"] = url
                            changed = True
                elif (platform in ("", "flow") or _is_concrete_flow_url(url)) and _is_concrete_flow_url(url):
                    url = ensure_flow_url_zh_cn(url)
                    cur_flow = prof.get("flow_url") or ""
                    if "/project/" in url or "/project/" not in cur_flow:
                        if cur_flow != url:
                            prof["flow_url"] = url
                            changed = True

        if changed:
            prof["last_used_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self.save()
        return prof

    def sync_client_identity(self, client_info: dict) -> dict | None:
        """仅同步已匹配分身的 instance_id / 空邮箱，绝不在浏览或启动时自动覆盖已记忆的固定页面 URL。"""
        prof = self.match_client_to_profile(client_info)
        if prof is None:
            return None

        changed = False
        iid = str(client_info.get("instance_id") or "").strip()
        if iid and self._claim_instance_id(prof, iid):
            changed = True

        email = str(client_info.get("email") or "").strip()
        if email and not prof.get("email"):
            prof["email"] = email
            changed = True

        if changed:
            prof["last_used_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self.save()
        return prof

    def remember_client_url(self, client_info: dict, *, force: bool = False) -> tuple[dict | None, bool]:
        """根据插件上报的当前页面 URL，显式保存 Flow / RunningHub 固定项目链接（仅当 force=True 时写入）。"""
        if not force and not self.defaults.get("auto_remember_urls", False):
            return None, False
        prof = self.match_client_to_profile(client_info)
        if prof is None:
            return None, False

        changed = False
        iid = str(client_info.get("instance_id") or "").strip()
        if iid and self._claim_instance_id(prof, iid):
            changed = True

        email = str(client_info.get("email") or "").strip()
        if email and not prof.get("email"):
            prof["email"] = email
            changed = True

        url = strip_launch_profile_tag(str(client_info.get("url") or "").strip())
        platform = str(client_info.get("platform") or "").strip().lower()
        if url:
            if (platform == "runninghub" or _is_concrete_runninghub_url(url)) and _is_concrete_runninghub_url(url):
                if prof.get("runninghub_url") != url:
                    prof["runninghub_url"] = url
                    changed = True
            elif (platform in ("chatgpt", "gpt") or _is_concrete_gpt_url(url)) and _is_concrete_gpt_url(url):
                if prof.get("gpt_url") != url:
                    prof["gpt_url"] = url
                    changed = True
            elif (platform == "vids" or _is_concrete_vids_url(url)) and _is_concrete_vids_url(url):
                # 优先保留含 /d/ 的具体 Vids 文档页，避免被首页列表页覆盖已有文档 ID
                cur_vids = prof.get("vids_url") or ""
                if "/d/" in url or "/d/" not in cur_vids:
                    if cur_vids != url:
                        prof["vids_url"] = url
                        changed = True
            elif (platform in ("", "flow") or _is_concrete_flow_url(url)) and _is_concrete_flow_url(url):
                if self.defaults.get("auto_flow_zh_cn", True):
                    url = ensure_flow_url_zh_cn(url)
                # 优先保留含 /project/ 的具体项目页，避免被首页列表页覆盖已有项目 ID
                cur_flow = prof.get("flow_url") or ""
                if "/project/" in url or "/project/" not in cur_flow:
                    if cur_flow != url:
                        prof["flow_url"] = url
                        changed = True

        if changed:
            prof["last_used_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self.save()
        return prof, changed

    def remember_url_for_profile(
        self,
        profile_id: str,
        url: str,
        target_mode: str = "auto",
        *,
        instance_id: str = "",
        email: str = "",
    ) -> tuple[dict | None, str]:
        """显式将指定网页链接写入某分身的 Flow / RunningHub 记忆字段，并绑定 instance_id / 邮箱。"""
        prof = self.get_profile(profile_id)
        if prof is None:
            return None, ""

        clean_url = strip_launch_profile_tag(str(url or "").strip())
        mode = str(target_mode or "auto").strip().lower()
        if mode == "runninghub":
            field = "runninghub_url"
        elif mode in ("chatgpt", "gpt"):
            field = "gpt_url"
        elif mode in ("gemini", "gemini_music"):
            field = "gemini_url"
        elif mode == "vids":
            field = "vids_url"
        elif mode == "pixverse":
            field = "pixverse_url"
        elif mode in ("dola", "seedance"):
            field = "dola_url"
        elif mode == "muse":
            field = "muse_url"
        elif mode == "flow":
            field = "flow_url"
        else:
            lower_u = clean_url.lower()
            if "runninghub.ai" in lower_u:
                field = "runninghub_url"
            elif "chatgpt.com" in lower_u:
                field = "gpt_url"
            elif "gemini.google.com" in lower_u:
                field = "gemini_url"
            elif _is_concrete_vids_url(clean_url):
                field = "vids_url"
            elif "pixverse.ai" in lower_u:
                field = "pixverse_url"
            elif "dola.com" in lower_u:
                field = "dola_url"
            elif "muse.ai" in lower_u:
                field = "muse_url"
            else:
                field = "flow_url"

        if clean_url:
            if field == "flow_url" and self.defaults.get("auto_flow_zh_cn", True):
                clean_url = ensure_flow_url_zh_cn(clean_url)
            prof[field] = clean_url
        iid = str(instance_id or "").strip()
        if iid:
            self._claim_instance_id(prof, iid)
        em = str(email or "").strip()
        if em and not prof.get("email"):
            prof["email"] = em
        prof["last_used_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self.save()
        return prof, field

    def apply_zh_cn_to_all_flow_urls(self, profile_ids: list[str] | None = None) -> tuple[int, int, int]:
        """检查全部或指定分身的 Flow 记忆页：非原始链接且不含 ?hl=zh-CN 时追加 ?hl=zh-CN。"""
        id_filter = set(profile_ids) if profile_ids is not None else None
        updated = 0
        skipped_existing = 0
        skipped_default = 0
        for p in self.profiles:
            if id_filter is not None and p.get("id") not in id_filter:
                continue
            cur = str(p.get("flow_url") or "").strip()
            if not cur or is_default_flow_url(cur):
                skipped_default += 1
                continue
            new_u = ensure_flow_url_zh_cn(cur)
            if new_u == cur:
                skipped_existing += 1
            else:
                p["flow_url"] = new_u
                updated += 1
        if updated > 0:
            self.save()
        return updated, skipped_existing, skipped_default

    def get_effective_url(self, profile: dict, platform: str) -> str:
        plat = str(platform or "flow").strip().lower()
        if plat == "vids":
            raw_vids = (
                str((profile or {}).get("vids_url") or "").strip()
                or str(self.defaults.get("vids_url") or DEFAULT_VIDS_URL)
            )
            return strip_launch_profile_tag(raw_vids)
        if plat == "pixverse":
            return (
                str((profile or {}).get("pixverse_url") or "").strip()
                or str(self.defaults.get("pixverse_url") or DEFAULT_PIXVERSE_URL)
            )
        if plat in ("dola", "seedance"):
            return (
                str((profile or {}).get("dola_url") or "").strip()
                or str(self.defaults.get("dola_url") or DEFAULT_DOLA_URL)
            )
        if plat == "muse":
            raw_muse = (
                str((profile or {}).get("muse_url") or "").strip()
                or str(self.defaults.get("muse_url") or DEFAULT_MUSE_URL)
            )
            cleaned_muse = strip_launch_profile_tag(raw_muse)
            if cleaned_muse.rstrip("/").lower() in ("https://muse.ai", "https://www.muse.ai"):
                return DEFAULT_MUSE_URL
            return cleaned_muse
        if plat == "runninghub":
            return (
                str((profile or {}).get("runninghub_url") or "").strip()
                or str(self.defaults.get("runninghub_url") or DEFAULT_RUNNINGHUB_URL)
            )
        if plat in ("chatgpt", "gpt"):
            return (
                str((profile or {}).get("gpt_url") or "").strip()
                or str(self.defaults.get("gpt_url") or DEFAULT_GPT_URL)
            )
        if plat in ("gemini", "gemini_music"):
            return (
                str((profile or {}).get("gemini_url") or "").strip()
                or str(self.defaults.get("gemini_url") or DEFAULT_GEMINI_URL)
            )
        raw_flow = (
            str((profile or {}).get("flow_url") or "").strip()
            or str(self.defaults.get("flow_url") or DEFAULT_FLOW_URL)
        )
        return ensure_flow_url_zh_cn(raw_flow) if self.defaults.get("auto_flow_zh_cn", True) else strip_launch_profile_tag(raw_flow)

    # ──────────────────────────────── 按日持久化 Flow 积分与 RunningHub 免费额度状态
    @staticmethod
    def today_str() -> str:
        return time.strftime("%Y-%m-%d")

    @staticmethod
    def _now_str() -> str:
        return time.strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _prune_daily_map(raw: dict) -> dict[str, dict]:
        if not isinstance(raw, dict):
            return {}
        keep_dates = sorted([str(k) for k, v in raw.items() if isinstance(v, dict) and str(k).strip()], reverse=True)[:7]
        return {d: dict(raw[d]) for d in keep_dates}

    @staticmethod
    def _extract_tracking_keys(obj: dict | str) -> list[str]:
        if isinstance(obj, str):
            k = obj.strip().lower()
            if not k:
                return []
            if k.startswith("profile:"):
                raw_pid = k[8:].strip()
                return [k, raw_pid] if raw_pid else [k]
            return [k, f"profile:{k}"]
        if not isinstance(obj, dict):
            return []
        keys: list[str] = []
        pid = str(obj.get("profile_id") or "").strip().lower()
        if not pid and obj.get("id") and any(k in obj for k in ("profile_dir", "exe_path", "user_data_dir")):
            pid = str(obj.get("id") or "").strip().lower()
        if pid:
            keys.append(f"profile:{pid}")
        for field in ("instance_id", "email", "client_id"):
            val = str(obj.get(field) or "").strip().lower()
            if val and val not in keys:
                keys.append(val)
        return keys

    def _resolve_profile_for_tracking(self, profile_or_client: dict | str) -> dict | None:
        if isinstance(profile_or_client, dict):
            if profile_or_client.get("id") and any(
                k in profile_or_client for k in ("profile_dir", "exe_path", "user_data_dir")
            ):
                hit = self.get_profile(str(profile_or_client["id"]))
                return hit if hit is not None else profile_or_client
            if profile_or_client.get("profile_id"):
                hit = self.get_profile(str(profile_or_client["profile_id"]))
                if hit is not None:
                    return hit
            return self.match_client_to_profile(profile_or_client)
        if isinstance(profile_or_client, str):
            s = profile_or_client.strip()
            if not s:
                return None
            hit = self.get_profile(s)
            if hit is not None:
                return hit
            if s.lower().startswith("profile:"):
                return self.get_profile(s[8:].strip())
        return None

    def record_flow_points(
        self,
        profile_or_client: dict,
        points: int,
        *,
        date_str: str | None = None,
        now_str: str | None = None,
        force_save: bool = False,
        deferred: bool = False,
    ) -> dict | None:
        d = str(date_str or self.today_str()).strip()
        ts = str(now_str or self._now_str()).strip()
        pts = max(0, int(points))
        prof = self._resolve_profile_for_tracking(profile_or_client)
        changed = False
        if prof is not None:
            if prof.get("flow_points_last") != pts or prof.get("flow_points_date") != d or force_save:
                changed = True
            prof["flow_points_last"] = pts
            prof["flow_points_date"] = d
            prof["flow_points_updated_at"] = ts

        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        day_map = self.daily_flow_points.setdefault(d, {})
        for k in keys:
            prev = day_map.get(k)
            if not isinstance(prev, dict) or prev.get("points") != pts or force_save:
                changed = True
            day_map[k] = {"points": pts, "updated_at": ts}
        if changed or force_save:
            self.save(rebuild_indexes=False, deferred=deferred and not force_save)
        return prof

    def get_today_flow_points(
        self,
        profile_or_client: dict | str,
        *,
        date_str: str | None = None,
    ) -> tuple[int | None, str]:
        d = str(date_str or self.today_str()).strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        if prof is not None and prof.get("flow_points_date") == d and prof.get("flow_points_last") is not None:
            return int(prof["flow_points_last"]), str(prof.get("flow_points_updated_at") or "")
        day_map = self.daily_flow_points.get(d) or {}
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        for k in keys:
            rec = day_map.get(k)
            if isinstance(rec, dict) and rec.get("points") is not None:
                return int(rec["points"]), str(rec.get("updated_at") or "")
        return None, ""

    def is_flow_profile_exhausted_today(
        self,
        profile: dict,
        *,
        min_points: int = 1,
        date_str: str | None = None,
    ) -> bool:
        pts, _ts = self.get_today_flow_points(profile, date_str=date_str)
        if pts is None:
            return False  # 今日未识别积分：必须保留，不能误跳过
        return pts < max(1, int(min_points or 1))

    def filter_and_order_flow_profiles_for_wave(
        self,
        profiles: list[dict],
        *,
        min_points: int = 1,
        free_tier_points: int = 50,
        date_str: str | None = None,
    ) -> tuple[list[dict], list[dict]]:
        """
        Flow 波次 / 单窗并发分身调度过滤与排序（严格「先免费 50 分普通号、后高积分 Pro 号」）：
        1. 今日已刷新且明确积分不足（< min_points）→ 跳过，当天不再重复打开
        2. Tier 0（普通免费号优先）：今日已知积分在 [min_points, free_tier_points] 内（默认 ≤ 50 分），按积分从低到高排序，先把零头与每日免费 50 分用光
        3. Tier 1（待识别新号）：今日尚未识别过（pts is None，绝大多数为未用过的每日 50 分免费号），保持原序排在已知 Pro 大号前面
        4. Tier 2（Pro / 高积分大号压轴）：今日已知积分 > free_tier_points（默认 > 50 分），按积分从低到高排在最后，仅当前面普通号不够时才上场
        """
        threshold = max(1, int(min_points or 1))
        free_cap = max(0, int(free_tier_points or 0))
        free_known: list[tuple[int, int, dict]] = []
        unrecognized: list[dict] = []
        high_points_pro: list[tuple[int, int, dict]] = []
        skipped_exhausted: list[dict] = []
        for idx, p in enumerate(profiles or []):
            pts, _ts = self.get_today_flow_points(p, date_str=date_str)
            if pts is None:
                unrecognized.append(p)
            elif pts >= threshold:
                if free_cap > 0 and pts > free_cap:
                    high_points_pro.append((pts, idx, p))
                else:
                    free_known.append((pts, idx, p))
            else:
                skipped_exhausted.append(p)
        free_known.sort(key=lambda item: (item[0], item[1]))
        high_points_pro.sort(key=lambda item: (item[0], item[1]))
        ordered = [item[2] for item in free_known] + unrecognized + [item[2] for item in high_points_pro]
        return ordered, skipped_exhausted

    def record_rh_status_today(
        self,
        profile_or_client: dict | str,
        status: str,
        *,
        force: bool = False,
        reason: str = "",
        date_str: str | None = None,
        now_str: str | None = None,
    ) -> bool:
        """登记今日 RunningHub H3 状态（available=可用 / used=已用完 / not_logged_in=未登录）。"""
        raw_st = str(status or "").strip().lower()
        if raw_st in ("not_logged_in", "logged_out", "unlogged", "unauthenticated"):
            st = "not_logged_in"
        elif raw_st in ("used", "exhausted", "0", "false"):
            st = "used"
        else:
            st = "available"
        d = str(date_str or self.today_str()).strip()
        ts = str(now_str or self._now_str()).strip()
        reason_str = str(reason or "").strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        # 若今日已登记为 used，避免偶发旧心跳降级回 available（除非显式 force）
        cur_st, _cur_ts = self.get_today_rh_status(profile_or_client, date_str=d)
        if cur_st == "used" and st == "available" and not force:
            return True

        status_map = self.daily_rh_status.setdefault(d, {})
        used_map = self.daily_rh_used.setdefault(d, {})
        if st == "not_logged_in":
            already_same = (
                (prof is None or (
                    bool(prof.get("rh_not_logged_in"))
                    and prof.get("rh_status_date") == d
                    and prof.get("rh_status_today") == "not_logged_in"
                ))
                and bool(keys)
                and all(
                    isinstance(status_map.get(k), dict)
                    and status_map[k].get("status") == "not_logged_in"
                    for k in keys
                )
            )
        else:
            already_same = (
                (prof is None or (
                    not bool(prof.get("rh_not_logged_in"))
                    and prof.get("rh_status_date") == d
                    and prof.get("rh_status_today") == st
                    and (st != "used" or prof.get("rh_used_date") == d)
                ))
                and bool(keys)
                and all(
                    isinstance(status_map.get(k), dict)
                    and status_map[k].get("status") == st
                    and (st != "used" or k in used_map)
                    for k in keys
                )
            )
        if already_same and not force:
            return True

        if prof is not None:
            prof["rh_status_today"] = st
            prof["rh_status_date"] = d
            prof["rh_status_updated_at"] = ts
            if st == "not_logged_in":
                prof["rh_not_logged_in"] = True
                prof["rh_not_logged_in_at"] = ts
                if reason_str:
                    prof["rh_not_logged_in_reason"] = reason_str
            else:
                prof["rh_not_logged_in"] = False
                prof["rh_not_logged_in_at"] = ""
                prof["rh_not_logged_in_reason"] = ""
                if st == "used":
                    prof["rh_used_date"] = d
                    prof["rh_used_at"] = ts
                elif force and prof.get("rh_used_date") == d:
                    prof["rh_used_date"] = ""
                    prof["rh_used_at"] = ""
        for k in keys:
            rec = {"status": st, "updated_at": ts}
            if st == "not_logged_in" and reason_str:
                rec["reason"] = reason_str
            status_map[k] = rec
            if st == "used":
                used_map[k] = ts
            elif force and st != "not_logged_in":
                used_map.pop(k, None)
        self.save()
        return True

    def record_rh_not_logged_in(
        self,
        profile_or_client: dict | str,
        *,
        reason: str = "",
        date_str: str | None = None,
        now_str: str | None = None,
    ) -> bool:
        """标注该浏览器分身 RunningHub 页面未登录（跨天持久保留，登录恢复或重置后自动清除）。"""
        return self.record_rh_status_today(
            profile_or_client,
            "not_logged_in",
            force=False,
            reason=reason or "RunningHub 页面未登录",
            date_str=date_str,
            now_str=now_str,
        )

    def clear_rh_not_logged_in(
        self,
        profile_or_client: dict | str,
        *,
        date_str: str | None = None,
    ) -> bool:
        """当 RunningHub 浏览器已重新登录时清除「未登录」标注。仅在状态实际变更时落盘。"""
        d = str(date_str or self.today_str()).strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        changed = False
        if prof is not None and (
            prof.get("rh_not_logged_in")
            or prof.get("rh_status_today") == "not_logged_in"
        ):
            prof["rh_not_logged_in"] = False
            prof["rh_not_logged_in_at"] = ""
            prof["rh_not_logged_in_reason"] = ""
            if prof.get("rh_status_today") == "not_logged_in":
                prof["rh_status_today"] = ""
                prof["rh_status_date"] = ""
                prof["rh_status_updated_at"] = ""
            changed = True
        status_map = self.daily_rh_status.get(d) or {}
        for k in keys:
            rec = status_map.get(k)
            if isinstance(rec, dict) and rec.get("status") == "not_logged_in":
                status_map.pop(k, None)
                changed = True
        if changed:
            self.save()
        return changed

    def record_rh_used_today(
        self,
        profile_or_client: dict | str,
        *,
        date_str: str | None = None,
        now_str: str | None = None,
    ) -> bool:
        return self.record_rh_status_today(
            profile_or_client,
            "used",
            force=False,
            date_str=date_str,
            now_str=now_str,
        )

    def get_today_rh_status(
        self,
        profile_or_client: dict | str,
        *,
        date_str: str | None = None,
    ) -> tuple[str, str]:
        """返回 RunningHub H3 状态: ('untested' | 'available' | 'used' | 'not_logged_in', updated_at)。"""
        d = str(date_str or self.today_str()).strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        if prof is not None:
            if prof.get("rh_not_logged_in"):
                return "not_logged_in", str(prof.get("rh_not_logged_in_at") or prof.get("rh_status_updated_at") or "")
            if prof.get("rh_used_date") == d:
                return "used", str(prof.get("rh_used_at") or prof.get("rh_status_updated_at") or "")
            if prof.get("rh_status_date") == d and prof.get("rh_status_today") in ("available", "used", "not_logged_in"):
                return str(prof["rh_status_today"]), str(prof.get("rh_status_updated_at") or "")
        used_map = self.daily_rh_used.get(d) or {}
        status_map = self.daily_rh_status.get(d) or {}
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        for k in keys:
            rec = status_map.get(k)
            if isinstance(rec, dict) and rec.get("status") == "not_logged_in":
                return "not_logged_in", str(rec.get("updated_at") or "")
        for k in keys:
            if k in used_map:
                return "used", str(used_map.get(k) or "")
        for k in keys:
            rec = status_map.get(k)
            if isinstance(rec, dict) and rec.get("status") in ("available", "used"):
                return str(rec["status"]), str(rec.get("updated_at") or "")
        return "untested", ""

    def is_rh_used_today(
        self,
        profile_or_client: dict | str,
        *,
        date_str: str | None = None,
    ) -> bool:
        return self.get_today_rh_status(profile_or_client, date_str=date_str)[0] == "used"

    def is_rh_not_logged_in(
        self,
        profile_or_client: dict | str,
        *,
        date_str: str | None = None,
    ) -> bool:
        return self.get_today_rh_status(profile_or_client, date_str=date_str)[0] == "not_logged_in"

    def filter_and_order_rh_profiles_for_wave(
        self,
        profiles: list[dict],
        *,
        date_str: str | None = None,
    ) -> tuple[list[dict], list[dict]]:
        """
        RunningHub H3 波次调度标准：
        1. 今日已用完（used）或 RunningHub 未登录（not_logged_in）→ 自动跳过，不重复打开
        2. 今日已打开且明确有免费额度（available，Tier 0）→ 优先分配
        3. 今日未检测（untested，Tier 1）→ 紧随其后打开检测并分配
        """
        available: list[dict] = []
        untested: list[dict] = []
        skipped_used: list[dict] = []
        for p in profiles or []:
            st, _ts = self.get_today_rh_status(p, date_str=date_str)
            if st in ("used", "not_logged_in"):
                skipped_used.append(p)
            elif st == "available":
                available.append(p)
            else:
                untested.append(p)
        return (available + untested), skipped_used

    # ──────────────────────────────── PixVerse 每日 30 积分额度账本
    def record_pixverse_status_today(
        self,
        profile_or_client: dict | str,
        status: str,
        *,
        points: int | None = None,
        force: bool = False,
        reason: str = "",
        date_str: str | None = None,
        now_str: str | None = None,
    ) -> bool:
        d = str(date_str or self.today_str()).strip()
        ts = str(now_str or self._now_str()).strip()
        st = str(status or "").strip().lower()
        if st not in ("available", "used", "not_logged_in"):
            return False
        pts = int(points) if points is not None else None
        reason_str = str(reason or "").strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        cur_st, _cur_pts, _cur_ts = self.get_today_pixverse_status(profile_or_client, date_str=d)
        if cur_st == "used" and st == "available" and not force:
            return True

        status_map = self.daily_pixverse_status.setdefault(d, {})
        used_map = self.daily_pixverse_used.setdefault(d, {})
        if prof is not None:
            prof["pixverse_status_today"] = st
            prof["pixverse_status_date"] = d
            prof["pixverse_status_updated_at"] = ts
            if pts is not None:
                prof["pixverse_points"] = pts
                prof["pixverse_points_date"] = d
            if st == "not_logged_in":
                prof["pixverse_not_logged_in"] = True
                prof["pixverse_not_logged_in_at"] = ts
                if reason_str:
                    prof["pixverse_not_logged_in_reason"] = reason_str
            else:
                prof["pixverse_not_logged_in"] = False
                prof["pixverse_not_logged_in_at"] = ""
                prof["pixverse_not_logged_in_reason"] = ""
                if st == "used":
                    prof["pixverse_used_date"] = d
                    prof["pixverse_used_at"] = ts
                    if pts is None:
                        prof["pixverse_points"] = 0
                        prof["pixverse_points_date"] = d
                elif force and prof.get("pixverse_used_date") == d:
                    prof["pixverse_used_date"] = ""
                    prof["pixverse_used_at"] = ""
        for k in keys:
            rec = {"status": st, "updated_at": ts}
            if pts is not None:
                rec["points"] = pts
            if st == "not_logged_in" and reason_str:
                rec["reason"] = reason_str
            status_map[k] = rec
            if st == "used":
                used_map[k] = ts
            elif force and st != "not_logged_in":
                used_map.pop(k, None)
        self.save()
        return True

    def record_pixverse_used_today(
        self,
        profile_or_client: dict | str,
        *,
        points: int | None = 0,
        date_str: str | None = None,
        now_str: str | None = None,
    ) -> bool:
        return self.record_pixverse_status_today(
            profile_or_client,
            "used",
            points=points,
            force=False,
            date_str=date_str,
            now_str=now_str,
        )

    def record_pixverse_not_logged_in(
        self,
        profile_or_client: dict | str,
        *,
        reason: str = "",
        date_str: str | None = None,
        now_str: str | None = None,
    ) -> bool:
        return self.record_pixverse_status_today(
            profile_or_client,
            "not_logged_in",
            force=False,
            reason=reason or "PixVerse 页面未登录",
            date_str=date_str,
            now_str=now_str,
        )

    def clear_pixverse_not_logged_in(
        self,
        profile_or_client: dict | str,
        *,
        date_str: str | None = None,
    ) -> bool:
        d = str(date_str or self.today_str()).strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        changed = False
        if prof is not None and (
            prof.get("pixverse_not_logged_in")
            or prof.get("pixverse_status_today") == "not_logged_in"
        ):
            prof["pixverse_not_logged_in"] = False
            prof["pixverse_not_logged_in_at"] = ""
            prof["pixverse_not_logged_in_reason"] = ""
            if prof.get("pixverse_status_today") == "not_logged_in":
                prof["pixverse_status_today"] = ""
                prof["pixverse_status_date"] = ""
                prof["pixverse_status_updated_at"] = ""
            changed = True
        status_map = self.daily_pixverse_status.get(d) or {}
        for k in keys:
            rec = status_map.get(k)
            if isinstance(rec, dict) and rec.get("status") == "not_logged_in":
                status_map.pop(k, None)
                changed = True
        if changed:
            self.save()
        return changed

    def get_today_pixverse_status(
        self,
        profile_or_client: dict | str,
        *,
        date_str: str | None = None,
    ) -> tuple[str, int | None, str]:
        """返回 PixVerse 今日状态: ('untested' | 'available' | 'used' | 'not_logged_in', points, updated_at)。"""
        d = str(date_str or self.today_str()).strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        if prof is not None:
            pts = int(prof["pixverse_points"]) if (prof.get("pixverse_points") is not None and prof.get("pixverse_points_date") == d) else None
            if prof.get("pixverse_not_logged_in"):
                return "not_logged_in", pts, str(prof.get("pixverse_not_logged_in_at") or prof.get("pixverse_status_updated_at") or "")
            if prof.get("pixverse_used_date") == d:
                return "used", pts if pts is not None else 0, str(prof.get("pixverse_used_at") or prof.get("pixverse_status_updated_at") or "")
            if prof.get("pixverse_status_date") == d and prof.get("pixverse_status_today") in ("available", "used", "not_logged_in"):
                return str(prof["pixverse_status_today"]), pts, str(prof.get("pixverse_status_updated_at") or "")
        used_map = self.daily_pixverse_used.get(d) or {}
        status_map = self.daily_pixverse_status.get(d) or {}
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        for k in keys:
            rec = status_map.get(k)
            if isinstance(rec, dict) and rec.get("status") == "not_logged_in":
                return "not_logged_in", rec.get("points"), str(rec.get("updated_at") or "")
        for k in keys:
            if k in used_map:
                rec = status_map.get(k)
                return "used", (rec.get("points") if isinstance(rec, dict) else 0), str(used_map.get(k) or "")
        for k in keys:
            rec = status_map.get(k)
            if isinstance(rec, dict) and rec.get("status") in ("available", "used"):
                return str(rec["status"]), rec.get("points"), str(rec.get("updated_at") or "")
        return "untested", None, ""

    def is_pixverse_used_today(self, profile_or_client: dict | str, *, date_str: str | None = None) -> bool:
        return self.get_today_pixverse_status(profile_or_client, date_str=date_str)[0] == "used"

    def is_pixverse_not_logged_in(self, profile_or_client: dict | str, *, date_str: str | None = None) -> bool:
        return self.get_today_pixverse_status(profile_or_client, date_str=date_str)[0] == "not_logged_in"

    def filter_and_order_pixverse_profiles_for_wave(
        self,
        profiles: list[dict],
        *,
        min_points: int = 30,
        date_str: str | None = None,
    ) -> tuple[list[dict], list[dict]]:
        """PixVerse 每日波次过滤与排序：跳过已用/未登录/<30分，优先已检可用再未检。"""
        available: list[dict] = []
        untested: list[dict] = []
        skipped: list[dict] = []
        for p in profiles or []:
            st, pts, _ts = self.get_today_pixverse_status(p, date_str=date_str)
            if st in ("used", "not_logged_in") or (pts is not None and int(pts) < int(min_points or 30)):
                skipped.append(p)
            elif st == "available":
                available.append(p)
            else:
                untested.append(p)
        return (available + untested), skipped

    # ──────────────────────────────── Dola Seedance 2.0 7天滑动冷却账本
    @staticmethod
    def format_dola_cooldown_short(remaining_sec: float) -> str:
        rem = max(0.0, float(remaining_sec or 0.0))
        if rem <= 0:
            return "可用"
        days = int(rem // 86400)
        hours = int((rem % 86400) // 3600)
        if days >= 1:
            return f"冷却{days}天{hours}h" if hours > 0 else f"冷却{days}天"
        if hours >= 1:
            return f"冷却{hours}h"
        mins = max(1, int(rem // 60))
        return f"冷却{mins}m"

    def record_dola_used(
        self,
        profile_or_client: dict | str,
        *,
        cooldown_days: int = DEFAULT_DOLA_COOLDOWN_DAYS,
        now_ts: float | None = None,
        now_str: str | None = None,
    ) -> bool:
        """仅当 Dola 成功生成并消耗周额度时写入 7 天滑动冷却期（审核拦截不调用此方法）。"""
        ts_epoch = float(now_ts if now_ts is not None else time.time())
        ts_label = str(now_str or time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts_epoch))).strip()
        cd_days = max(1, min(30, int(cooldown_days or DEFAULT_DOLA_COOLDOWN_DAYS)))
        until_ts = ts_epoch + float(cd_days) * 86400.0
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
            prof["dola_last_used_at"] = ts_label
            prof["dola_cooldown_until"] = until_ts
            prof["dola_cooldown_days"] = cd_days
            prof["dola_not_logged_in"] = False
            prof["dola_not_logged_in_at"] = ""
            prof["dola_not_logged_in_reason"] = ""
            prof["dola_last_block_reason"] = ""
        for k in keys:
            self.dola_cooldown_map[k] = {
                "used_at": ts_label,
                "until": until_ts,
                "cooldown_days": cd_days,
            }
        self.save()
        return True

    def record_dola_moderation_blocked(
        self,
        profile_or_client: dict | str,
        *,
        reason: str = "",
    ) -> bool:
        """记录 Dola 触发审核拦截的原因，严格不写入 7 天冷却期，保护账号周额度。"""
        prof = self._resolve_profile_for_tracking(profile_or_client)
        reason_str = str(reason or "Dola 内容审核拦截（未消耗7天额度）").strip()
        if prof is not None:
            prof["dola_last_block_reason"] = reason_str
            self.save()
        return True

    def record_dola_not_logged_in(
        self,
        profile_or_client: dict | str,
        *,
        reason: str = "",
        now_str: str | None = None,
    ) -> bool:
        ts = str(now_str or self._now_str()).strip()
        reason_str = str(reason or "Dola 页面未登录").strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
            prof["dola_not_logged_in"] = True
            prof["dola_not_logged_in_at"] = ts
            prof["dola_not_logged_in_reason"] = reason_str
        for k in keys:
            prev = dict(self.dola_cooldown_map.get(k) or {}) if isinstance(self.dola_cooldown_map.get(k), dict) else {}
            prev["not_logged_in"] = True
            prev["not_logged_in_at"] = ts
            prev["not_logged_in_reason"] = reason_str
            self.dola_cooldown_map[k] = prev
        self.save()
        return True

    def clear_dola_not_logged_in(self, profile_or_client: dict | str) -> bool:
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        changed = False
        if prof is not None and prof.get("dola_not_logged_in"):
            prof["dola_not_logged_in"] = False
            prof["dola_not_logged_in_at"] = ""
            prof["dola_not_logged_in_reason"] = ""
            changed = True
        for k in keys:
            rec = self.dola_cooldown_map.get(k)
            if isinstance(rec, dict) and rec.get("not_logged_in"):
                rec["not_logged_in"] = False
                rec.pop("not_logged_in_at", None)
                rec.pop("not_logged_in_reason", None)
                changed = True
        if changed:
            self.save()
        return changed

    def clear_dola_cooldown(self, profile_ids: list[str] | None = None) -> int:
        id_set = set(profile_ids) if profile_ids is not None else None
        changed = 0
        target_keys: set[str] = set()
        for p in self.profiles:
            if id_set is not None and p.get("id") not in id_set:
                continue
            target_keys.update(self._extract_tracking_keys(p))
            if (
                float(p.get("dola_cooldown_until") or 0.0) > 0.0
                or p.get("dola_last_used_at")
                or p.get("dola_not_logged_in")
                or p.get("dola_last_block_reason")
            ):
                p["dola_last_used_at"] = ""
                p["dola_cooldown_until"] = 0.0
                p["dola_not_logged_in"] = False
                p["dola_not_logged_in_at"] = ""
                p["dola_not_logged_in_reason"] = ""
                p["dola_last_block_reason"] = ""
                changed += 1
        if id_set is None:
            if self.dola_cooldown_map:
                self.dola_cooldown_map.clear()
                changed += 1
        else:
            for k in list(self.dola_cooldown_map.keys()):
                if k in target_keys:
                    del self.dola_cooldown_map[k]
                    changed += 1
        if changed:
            self.save()
        return changed

    def get_dola_status(
        self,
        profile_or_client: dict | str,
        *,
        now_ts: float | None = None,
    ) -> tuple[str, float, str]:
        """返回 Dola 状态: ('not_logged_in' | 'cooldown' | 'available', remaining_seconds, last_used_at)。"""
        now_epoch = float(now_ts if now_ts is not None else time.time())
        prof = self._resolve_profile_for_tracking(profile_or_client)
        if prof is not None:
            if prof.get("dola_not_logged_in"):
                return "not_logged_in", 0.0, str(prof.get("dola_not_logged_in_at") or "")
            until_ts = float(prof.get("dola_cooldown_until") or 0.0)
            last_used = str(prof.get("dola_last_used_at") or "")
            if until_ts > now_epoch:
                return "cooldown", until_ts - now_epoch, last_used
            if last_used:
                return "available", 0.0, last_used
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        for k in keys:
            rec = self.dola_cooldown_map.get(k)
            if not isinstance(rec, dict):
                continue
            if rec.get("not_logged_in"):
                return "not_logged_in", 0.0, str(rec.get("not_logged_in_at") or "")
            until_ts = float(rec.get("until") or 0.0)
            if until_ts > now_epoch:
                return "cooldown", until_ts - now_epoch, str(rec.get("used_at") or "")
        return "available", 0.0, ""

    def is_dola_available(self, profile_or_client: dict | str, *, now_ts: float | None = None) -> bool:
        return self.get_dola_status(profile_or_client, now_ts=now_ts)[0] == "available"

    def filter_and_order_dola_profiles_for_wave(
        self,
        profiles: list[dict],
        *,
        now_ts: float | None = None,
    ) -> tuple[list[dict], list[dict]]:
        """Dola 波次过滤与排序：跳过 7 天冷却中与未登录账号，优先从未用过或最早恢复的可用分身。"""
        now_epoch = float(now_ts if now_ts is not None else time.time())
        fresh: list[dict] = []
        recovered: list[tuple[str, dict]] = []
        skipped: list[dict] = []
        for p in profiles or []:
            st, _rem, last_used = self.get_dola_status(p, now_ts=now_epoch)
            if st in ("cooldown", "not_logged_in"):
                skipped.append(p)
            elif last_used:
                recovered.append((last_used, p))
            else:
                fresh.append(p)
        recovered.sort(key=lambda item: item[0])
        return (fresh + [item[1] for item in recovered]), skipped

    def filter_and_order_gemini_profiles_for_wave(
        self,
        profiles: list[dict],
        *,
        now_ts: float | None = None,
    ) -> tuple[list[dict], list[dict]]:
        """Gemini 视频波次过滤与排序：跳过冷却中与未登录账号，优先从未用过或最早恢复的可用分身。"""
        now_epoch = float(now_ts if now_ts is not None else time.time())
        fresh: list[dict] = []
        recovered: list[tuple[str, dict]] = []
        skipped: list[dict] = []
        for p in profiles or []:
            st, _rem, last_used = self.get_gemini_status(p, now_ts=now_epoch)
            if st in ("cooldown", "not_logged_in"):
                skipped.append(p)
            elif last_used:
                recovered.append((last_used, p))
            else:
                fresh.append(p)
        recovered.sort(key=lambda item: item[0])
        return (fresh + [item[1] for item in recovered]), skipped

    # ──────────────────────────────── Muse 视频额度冷却账本（默认 24 小时，可配置、可右键秒清）
    @staticmethod
    def format_muse_cooldown_short(remaining_sec: float) -> str:
        rem = max(0.0, float(remaining_sec or 0.0))
        if rem <= 0:
            return "可用"
        days = int(rem // 86400)
        hours = int((rem % 86400) // 3600)
        if days >= 1:
            return f"冷却{days}天{hours}h" if hours > 0 else f"冷却{days}天"
        if hours >= 1:
            mins = int((rem % 3600) // 60)
            return f"冷却{hours}h{mins}m" if mins > 0 else f"冷却{hours}h"
        mins = max(1, int(rem // 60))
        return f"冷却{mins}m"

    def get_default_muse_cooldown_hours(self) -> int:
        try:
            return max(1, min(168, int(self.defaults.get("muse_cooldown_hours") or DEFAULT_MUSE_COOLDOWN_HOURS)))
        except (TypeError, ValueError):
            return DEFAULT_MUSE_COOLDOWN_HOURS

    def set_default_muse_cooldown_hours(self, hours: int) -> int:
        val = max(1, min(168, int(hours or DEFAULT_MUSE_COOLDOWN_HOURS)))
        if self.defaults.get("muse_cooldown_hours") != val:
            self.defaults["muse_cooldown_hours"] = val
            self.save()
        return val

    def mark_muse_cooldown(
        self,
        profile_or_client: dict | str,
        *,
        until_ts: float = 0.0,
        hours: int | None = None,
        reason: str = "",
        now_ts: float | None = None,
        now_str: str | None = None,
    ) -> float:
        """当 Muse 真实耗尽视频额度时写入冷却期（支持指定恢复时间戳或默认 24h，审核拦截严禁调用）。"""
        ts_epoch = float(now_ts if now_ts is not None else time.time())
        ts_label = str(now_str or time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts_epoch))).strip()
        cd_hours = max(1, min(168, int(hours if hours is not None else self.get_default_muse_cooldown_hours())))
        raw_until = float(until_ts or 0.0)
        # 若传入毫秒级时间戳自动折算为秒
        if raw_until > 1e12:
            raw_until = raw_until / 1000.0
        target_until = raw_until if raw_until > ts_epoch + 60.0 else (ts_epoch + float(cd_hours) * 3600.0)
        reason_str = str(reason or "Muse 视频额度已用完").strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
            prof["muse_last_used_at"] = ts_label
            prof["muse_cooldown_until"] = target_until
            prof["muse_cooldown_hours"] = cd_hours
            prof["muse_cooldown_reason"] = reason_str
            prof["muse_not_logged_in"] = False
            prof["muse_not_logged_in_at"] = ""
            prof["muse_not_logged_in_reason"] = ""
            prof["muse_last_block_reason"] = ""
        for k in keys:
            self.muse_cooldown_map[k] = {
                "used_at": ts_label,
                "until": target_until,
                "cooldown_hours": cd_hours,
                "reason": reason_str,
                "profile_id": str(prof.get("id") or "") if prof is not None else "",
            }
        self.save()
        return target_until

    def record_muse_moderation_blocked(
        self,
        profile_or_client: dict | str,
        *,
        reason: str = "",
    ) -> bool:
        """记录 Muse 触发内容审核拦截，严禁写入账号冷却期。"""
        prof = self._resolve_profile_for_tracking(profile_or_client)
        reason_str = str(reason or "Muse 内容审核拦截（未冷却账号）").strip()
        if prof is not None:
            prof["muse_last_block_reason"] = reason_str
            self.save()
        return True

    def record_muse_not_logged_in(
        self,
        profile_or_client: dict | str,
        *,
        reason: str = "",
        now_str: str | None = None,
    ) -> bool:
        ts = str(now_str or self._now_str()).strip()
        reason_str = str(reason or "Muse 页面未登录").strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
            prof["muse_not_logged_in"] = True
            prof["muse_not_logged_in_at"] = ts
            prof["muse_not_logged_in_reason"] = reason_str
        for k in keys:
            prev = dict(self.muse_cooldown_map.get(k) or {}) if isinstance(self.muse_cooldown_map.get(k), dict) else {}
            prev["not_logged_in"] = True
            prev["not_logged_in_at"] = ts
            prev["not_logged_in_reason"] = reason_str
            if prof is not None and prof.get("id"):
                prev["profile_id"] = str(prof.get("id"))
            self.muse_cooldown_map[k] = prev
        self.save()
        return True

    def clear_muse_not_logged_in(self, profile_or_client: dict | str) -> bool:
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        changed = False
        if prof is not None and prof.get("muse_not_logged_in"):
            prof["muse_not_logged_in"] = False
            prof["muse_not_logged_in_at"] = ""
            prof["muse_not_logged_in_reason"] = ""
            changed = True
        for k in keys:
            rec = self.muse_cooldown_map.get(k)
            if isinstance(rec, dict) and rec.get("not_logged_in"):
                rec["not_logged_in"] = False
                rec.pop("not_logged_in_at", None)
                rec.pop("not_logged_in_reason", None)
                changed = True
        if changed:
            self.save()
        return changed

    def clear_muse_cooldown(self, profile_ids: list[str] | dict | str | None = None) -> int:
        if isinstance(profile_ids, dict):
            pid_one = str(profile_ids.get("id") or profile_ids.get("profile_id") or "").strip()
            id_set = {pid_one} if pid_one else set()
        elif isinstance(profile_ids, str):
            id_set = {profile_ids.strip()} if profile_ids.strip() else set()
        elif profile_ids is not None:
            id_set = {str(x).strip() for x in profile_ids if str(x).strip()}
        else:
            id_set = None
        changed = 0
        target_keys: set[str] = set()
        for p in self.profiles:
            if id_set is not None and p.get("id") not in id_set:
                continue
            target_keys.update(self._extract_tracking_keys(p))
            if (
                float(p.get("muse_cooldown_until") or 0.0) > 0.0
                or p.get("muse_last_used_at")
                or p.get("muse_not_logged_in")
                or p.get("muse_cooldown_reason")
                or p.get("muse_last_block_reason")
            ):
                p["muse_last_used_at"] = ""
                p["muse_cooldown_until"] = 0.0
                p["muse_cooldown_reason"] = ""
                p["muse_not_logged_in"] = False
                p["muse_not_logged_in_at"] = ""
                p["muse_not_logged_in_reason"] = ""
                p["muse_last_block_reason"] = ""
                changed += 1
        if id_set is None:
            if self.muse_cooldown_map:
                self.muse_cooldown_map.clear()
                changed += 1
        else:
            for k in list(self.muse_cooldown_map.keys()):
                rec = self.muse_cooldown_map.get(k)
                rec_pid = str(rec.get("profile_id") or "").strip() if isinstance(rec, dict) else ""
                if k in target_keys or (rec_pid and rec_pid in id_set):
                    del self.muse_cooldown_map[k]
                    changed += 1
        if changed:
            self.save()
        return changed

    def get_muse_status(
        self,
        profile_or_client: dict | str,
        *,
        now_ts: float | None = None,
    ) -> tuple[str, float, str]:
        """返回 Muse 状态: ('not_logged_in' | 'cooldown' | 'available', remaining_seconds, last_used_at)。"""
        now_epoch = float(now_ts if now_ts is not None else time.time())
        prof = self._resolve_profile_for_tracking(profile_or_client)
        if prof is not None:
            if prof.get("muse_not_logged_in"):
                return "not_logged_in", 0.0, str(prof.get("muse_not_logged_in_at") or "")
            until_ts = float(prof.get("muse_cooldown_until") or 0.0)
            last_used = str(prof.get("muse_last_used_at") or "")
            if until_ts > now_epoch:
                return "cooldown", until_ts - now_epoch, last_used
            return "available", 0.0, last_used
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        for k in keys:
            rec = self.muse_cooldown_map.get(k)
            if not isinstance(rec, dict):
                continue
            if rec.get("not_logged_in"):
                return "not_logged_in", 0.0, str(rec.get("not_logged_in_at") or "")
            until_ts = float(rec.get("until") or 0.0)
            if until_ts > now_epoch:
                return "cooldown", until_ts - now_epoch, str(rec.get("used_at") or "")
        return "available", 0.0, ""

    def find_duplicate_muse_name(self, name: str, *, exclude_profile_id: str = "") -> dict | None:
        """检查 Muse 唯一名称是否已被其他分身占用（不区分大小写）。"""
        clean = normalize_muse_name(name).lower()
        if not clean:
            return None
        excl = str(exclude_profile_id or "").strip()
        for p in self.profiles:
            if excl and str(p.get("id") or "") == excl:
                continue
            if normalize_muse_name(p.get("muse_name") or "").lower() == clean:
                return p
        return None

    def get_profile_by_muse_name(self, name: str) -> dict | None:
        """按 Muse 唯一名称（忽略大小写与首尾空白）精确查找分身配置。"""
        clean = normalize_muse_name(name).lower()
        if not clean:
            return None
        self._ensure_indexes()
        hit = self._idx_by_muse_name.get(clean)
        if hit is not None and normalize_muse_name(hit.get("muse_name") or "").lower() == clean:
            return hit
        for p in self.profiles:
            if normalize_muse_name(p.get("muse_name") or "").lower() == clean:
                self._rebuild_indexes()
                return p
        return None

    def set_profile_muse_name(self, profile_id: str, muse_name: str, *, save: bool = True) -> tuple[bool, str]:
        """为指定分身绑定全局唯一的 Muse 名称（传空串可清除）。"""
        prof = self.get_profile(profile_id)
        if prof is None:
            return False, "未找到对应的浏览器分身。"
        clean = normalize_muse_name(muse_name)
        if clean:
            dup = self.find_duplicate_muse_name(clean, exclude_profile_id=str(profile_id))
            if dup is not None:
                dup_lbl = dup.get("remark") or dup.get("display_name") or dup.get("profile_dir") or dup.get("id")
                return False, f"Muse 名称「{clean}」已被分身「{dup_lbl}」占用，请使用唯一名称。"
        prof["muse_name"] = clean
        self._rebuild_indexes()
        if save:
            self.save()
        return True, clean

    def mark_muse_cooldown_by_name(
        self,
        muse_name: str,
        *,
        until_ts: float = 0.0,
        hours: int | None = None,
        reason: str = "",
    ) -> bool:
        """按唯一 Muse 名称反向同步冷却状态（表格回执「失败-无额度」时调用）。"""
        prof = self.get_profile_by_muse_name(muse_name)
        if prof is None:
            return False
        self.mark_muse_cooldown(
            str(prof.get("id") or "") or prof,
            until_ts=float(until_ts or 0.0),
            hours=hours,
            reason=str(reason or "Muse 表格回执：额度已用完").strip(),
        )
        return True

    def clear_muse_cooldown_by_name(self, muse_name: str) -> bool:
        """按唯一 Muse 名称清除冷却标记（表格回执「已完成」时调用）。"""
        prof = self.get_profile_by_muse_name(muse_name)
        if prof is None:
            return False
        return bool(self.clear_muse_cooldown([str(prof.get("id") or "")]))

    def is_muse_cooling(self, profile_or_client: dict | str, *, now_ts: float | None = None) -> bool:
        return self.get_muse_status(profile_or_client, now_ts=now_ts)[0] == "cooldown"

    def is_muse_available(self, profile_or_client: dict | str, *, now_ts: float | None = None) -> bool:
        return self.get_muse_status(profile_or_client, now_ts=now_ts)[0] == "available"

    # ──────────────────────────────── Gemini 视频额度冷却账本（默认 24 小时，可配置、可右键秒清）
    @staticmethod
    def format_gemini_cooldown_short(remaining_sec: float) -> str:
        rem = max(0.0, float(remaining_sec or 0.0))
        if rem <= 0:
            return "可用"
        days = int(rem // 86400)
        hours = int((rem % 86400) // 3600)
        if days >= 1:
            return f"冷却{days}天{hours}h" if hours > 0 else f"冷却{days}天"
        if hours >= 1:
            mins = int((rem % 3600) // 60)
            return f"冷却{hours}h{mins}m" if mins > 0 else f"冷却{hours}h"
        mins = max(1, int(rem // 60))
        return f"冷却{mins}m"

    def get_default_gemini_cooldown_hours(self) -> int:
        try:
            return max(1, min(168, int(self.defaults.get("gemini_cooldown_hours") or DEFAULT_GEMINI_COOLDOWN_HOURS)))
        except (TypeError, ValueError):
            return DEFAULT_GEMINI_COOLDOWN_HOURS

    def set_default_gemini_cooldown_hours(self, hours: int) -> int:
        val = max(1, min(168, int(hours or DEFAULT_GEMINI_COOLDOWN_HOURS)))
        if self.defaults.get("gemini_cooldown_hours") != val:
            self.defaults["gemini_cooldown_hours"] = val
            self.save()
        return val

    def mark_gemini_cooldown(
        self,
        profile_or_client: dict | str,
        *,
        until_ts: float = 0.0,
        hours: int | None = None,
        reason: str = "",
        now_ts: float | None = None,
        now_str: str | None = None,
    ) -> float:
        """当 Gemini 真实耗尽视频额度时写入冷却期（支持指定恢复时间戳或默认 24h，审核拦截严禁调用）。"""
        ts_epoch = float(now_ts if now_ts is not None else time.time())
        ts_label = str(now_str or time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts_epoch))).strip()
        cd_hours = max(1, min(168, int(hours if hours is not None else self.get_default_gemini_cooldown_hours())))
        raw_until = float(until_ts or 0.0)
        if raw_until > 1e12:
            raw_until = raw_until / 1000.0
        target_until = raw_until if raw_until > ts_epoch + 60.0 else (ts_epoch + float(cd_hours) * 3600.0)
        reason_str = str(reason or "Gemini 视频额度已用完").strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
            prof["gemini_last_used_at"] = ts_label
            prof["gemini_cooldown_until"] = target_until
            prof["gemini_cooldown_hours"] = cd_hours
            prof["gemini_cooldown_reason"] = reason_str
            prof["gemini_not_logged_in"] = False
            prof["gemini_not_logged_in_at"] = ""
            prof["gemini_not_logged_in_reason"] = ""
            prof["gemini_last_block_reason"] = ""
        for k in keys:
            self.gemini_cooldown_map[k] = {
                "used_at": ts_label,
                "until": target_until,
                "cooldown_hours": cd_hours,
                "reason": reason_str,
                "profile_id": str(prof.get("id") or "") if prof is not None else "",
            }
        self.save()
        return target_until

    def record_gemini_moderation_blocked(
        self,
        profile_or_client: dict | str,
        *,
        reason: str = "",
    ) -> bool:
        """记录 Gemini 触发内容审核拦截，严禁写入账号冷却期。"""
        prof = self._resolve_profile_for_tracking(profile_or_client)
        reason_str = str(reason or "Gemini 内容审核拦截（未冷却账号）").strip()
        if prof is not None:
            prof["gemini_last_block_reason"] = reason_str
            self.save()
        return True

    def record_gemini_not_logged_in(
        self,
        profile_or_client: dict | str,
        *,
        reason: str = "",
        now_str: str | None = None,
    ) -> bool:
        ts = str(now_str or self._now_str()).strip()
        reason_str = str(reason or "Gemini 页面未登录").strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
            prof["gemini_not_logged_in"] = True
            prof["gemini_not_logged_in_at"] = ts
            prof["gemini_not_logged_in_reason"] = reason_str
        for k in keys:
            prev = dict(self.gemini_cooldown_map.get(k) or {}) if isinstance(self.gemini_cooldown_map.get(k), dict) else {}
            prev["not_logged_in"] = True
            prev["not_logged_in_at"] = ts
            prev["not_logged_in_reason"] = reason_str
            if prof is not None and prof.get("id"):
                prev["profile_id"] = str(prof.get("id"))
            self.gemini_cooldown_map[k] = prev
        self.save()
        return True

    def clear_gemini_not_logged_in(self, profile_or_client: dict | str) -> bool:
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        changed = False
        if prof is not None and prof.get("gemini_not_logged_in"):
            prof["gemini_not_logged_in"] = False
            prof["gemini_not_logged_in_at"] = ""
            prof["gemini_not_logged_in_reason"] = ""
            changed = True
        for k in keys:
            rec = self.gemini_cooldown_map.get(k)
            if isinstance(rec, dict) and rec.get("not_logged_in"):
                rec["not_logged_in"] = False
                rec.pop("not_logged_in_at", None)
                rec.pop("not_logged_in_reason", None)
                changed = True
        if changed:
            self.save()
        return changed

    def clear_gemini_cooldown(self, profile_ids: list[str] | dict | str | None = None) -> int:
        if isinstance(profile_ids, dict):
            pid_one = str(profile_ids.get("id") or profile_ids.get("profile_id") or "").strip()
            id_set = {pid_one} if pid_one else set()
        elif isinstance(profile_ids, str):
            id_set = {profile_ids.strip()} if profile_ids.strip() else set()
        elif profile_ids is not None:
            id_set = {str(x).strip() for x in profile_ids if str(x).strip()}
        else:
            id_set = None
        changed = 0
        target_keys: set[str] = set()
        for p in self.profiles:
            if id_set is not None and p.get("id") not in id_set:
                continue
            target_keys.update(self._extract_tracking_keys(p))
            if (
                float(p.get("gemini_cooldown_until") or 0.0) > 0.0
                or p.get("gemini_last_used_at")
                or p.get("gemini_not_logged_in")
                or p.get("gemini_cooldown_reason")
                or p.get("gemini_last_block_reason")
            ):
                p["gemini_last_used_at"] = ""
                p["gemini_cooldown_until"] = 0.0
                p["gemini_cooldown_reason"] = ""
                p["gemini_not_logged_in"] = False
                p["gemini_not_logged_in_at"] = ""
                p["gemini_not_logged_in_reason"] = ""
                p["gemini_last_block_reason"] = ""
                changed += 1
        if id_set is None:
            if self.gemini_cooldown_map:
                self.gemini_cooldown_map.clear()
                changed += 1
        else:
            for k in list(self.gemini_cooldown_map.keys()):
                rec = self.gemini_cooldown_map.get(k)
                rec_pid = str(rec.get("profile_id") or "").strip() if isinstance(rec, dict) else ""
                if k in target_keys or (rec_pid and rec_pid in id_set):
                    del self.gemini_cooldown_map[k]
                    changed += 1
        if changed:
            self.save()
        return changed

    def get_gemini_status(
        self,
        profile_or_client: dict | str,
        *,
        now_ts: float | None = None,
    ) -> tuple[str, float, str]:
        """返回 Gemini 视频状态: ('not_logged_in' | 'cooldown' | 'available', remaining_seconds, last_used_at)。"""
        now_epoch = float(now_ts if now_ts is not None else time.time())
        prof = self._resolve_profile_for_tracking(profile_or_client)
        if prof is not None:
            if prof.get("gemini_not_logged_in"):
                return "not_logged_in", 0.0, str(prof.get("gemini_not_logged_in_at") or "")
            until_ts = float(prof.get("gemini_cooldown_until") or 0.0)
            last_used = str(prof.get("gemini_last_used_at") or "")
            if until_ts > now_epoch:
                return "cooldown", until_ts - now_epoch, last_used
            return "available", 0.0, last_used
        keys = list(self._extract_tracking_keys(profile_or_client))
        for k in keys:
            rec = self.gemini_cooldown_map.get(k)
            if not isinstance(rec, dict):
                continue
            if rec.get("not_logged_in"):
                return "not_logged_in", 0.0, str(rec.get("not_logged_in_at") or "")
            until_ts = float(rec.get("until") or 0.0)
            if until_ts > now_epoch:
                return "cooldown", until_ts - now_epoch, str(rec.get("used_at") or "")
        return "available", 0.0, ""

    def is_gemini_cooling(self, profile_or_client: dict | str, *, now_ts: float | None = None) -> bool:
        return self.get_gemini_status(profile_or_client, now_ts=now_ts)[0] == "cooldown"

    def is_gemini_available(self, profile_or_client: dict | str, *, now_ts: float | None = None) -> bool:
        return self.get_gemini_status(profile_or_client, now_ts=now_ts)[0] == "available"

    # ──────────────────────────────── Google Vids 月度额度追踪（普通 25/月 · Pro 150/月 · 月末自动解锁）
    @staticmethod
    def _current_month_str(now_ts: float | None = None) -> str:
        lt = time.localtime(float(now_ts if now_ts is not None else time.time()))
        return time.strftime("%Y-%m", lt)

    @staticmethod
    def _end_of_current_month_ts(now_ts: float | None = None) -> float:
        import calendar
        import datetime
        epoch = float(now_ts if now_ts is not None else time.time())
        dt = datetime.datetime.fromtimestamp(epoch)
        last_day = calendar.monthrange(dt.year, dt.month)[1]
        end_dt = datetime.datetime(dt.year, dt.month, last_day, 23, 59, 59)
        return float(end_dt.timestamp())

    @staticmethod
    def format_vids_cooldown_short(remaining_seconds: float) -> str:
        rem = max(0.0, float(remaining_seconds or 0.0))
        if rem >= 86400:
            days = max(1, int((rem + 43200) // 86400))
            return f"本月满·剩{days}天"
        if rem >= 3600:
            hours = max(1, int(rem // 3600))
            return f"本月满·剩{hours}h"
        if rem > 0:
            mins = max(1, int(rem // 60))
            return f"本月满·剩{mins}m"
        return "本月已满"

    def get_vids_monthly_limits(self) -> tuple[int, int]:
        try:
            norm = max(1, min(10000, int(self.defaults.get("vids_normal_monthly_limit") or DEFAULT_VIDS_NORMAL_MONTHLY_LIMIT)))
        except (TypeError, ValueError):
            norm = DEFAULT_VIDS_NORMAL_MONTHLY_LIMIT
        try:
            pro = max(1, min(10000, int(self.defaults.get("vids_pro_monthly_limit") or DEFAULT_VIDS_PRO_MONTHLY_LIMIT)))
        except (TypeError, ValueError):
            pro = DEFAULT_VIDS_PRO_MONTHLY_LIMIT
        return norm, pro

    def set_vids_monthly_limits(self, normal_limit: int, pro_limit: int) -> tuple[int, int]:
        norm = max(1, min(10000, int(normal_limit or DEFAULT_VIDS_NORMAL_MONTHLY_LIMIT)))
        pro = max(1, min(10000, int(pro_limit or DEFAULT_VIDS_PRO_MONTHLY_LIMIT)))
        self.defaults["vids_normal_monthly_limit"] = norm
        self.defaults["vids_pro_monthly_limit"] = pro
        self.save()
        return norm, pro

    def is_vids_pro(self, profile_or_client: dict | str) -> bool:
        prof = self._resolve_profile_for_tracking(profile_or_client)
        if isinstance(prof, dict):
            tier = str(prof.get("vids_tier") or "").strip().lower()
            if tier == "pro":
                return True
            if tier == "normal":
                return False
            for g in self.get_profile_groups(prof):
                gl = g.lower()
                if "vids" in gl and "pro" in gl:
                    return True
        if isinstance(profile_or_client, dict):
            tier_c = str(profile_or_client.get("vids_tier") or "").strip().lower()
            if tier_c == "pro":
                return True
            if tier_c == "normal":
                return False
        return False

    def get_vids_monthly_limit(self, profile_or_client: dict | str) -> int:
        norm, pro = self.get_vids_monthly_limits()
        return pro if self.is_vids_pro(profile_or_client) else norm

    def set_vids_tier(self, profile_ids: list[str] | str, tier: str) -> int:
        t = str(tier or "").strip().lower()
        t_val = t if t in ("pro", "normal") else ""
        if isinstance(profile_ids, str):
            id_set = {profile_ids.strip()} if profile_ids.strip() else set()
        else:
            id_set = {str(x).strip() for x in (profile_ids or []) if str(x).strip()}
        changed = 0
        for p in self.profiles:
            if id_set and p.get("id") not in id_set:
                continue
            if p.get("vids_tier", "") != t_val:
                p["vids_tier"] = t_val
                changed += 1
        if changed:
            self.save()
        return changed

    def mark_vids_monthly_exhausted(
        self,
        profile_or_client: dict | str,
        *,
        reason: str = "",
        now_ts: float | None = None,
        now_str: str | None = None,
    ) -> float:
        """一旦 Vids 账号开始执行任务，立即打标记「本月次数已满」，锁定至本月末（次月 1 日自动解锁）。"""
        ts_epoch = float(now_ts if now_ts is not None else time.time())
        ts_label = str(now_str or time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts_epoch))).strip()
        month_str = self._current_month_str(ts_epoch)
        target_until = self._end_of_current_month_ts(ts_epoch)
        reason_str = str(reason or "本月 Vids 额度已分配使用（月末自动解锁）").strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
            prof["vids_exhausted_until"] = target_until
            prof["vids_exhausted_month"] = month_str
            prof["vids_exhausted_at"] = ts_label
            prof["vids_exhausted_reason"] = reason_str
        for k in keys:
            self.vids_monthly_map[k] = {
                "month": month_str,
                "until": target_until,
                "marked_at": ts_label,
                "reason": reason_str,
                "profile_id": str(prof.get("id") or "") if prof is not None else "",
            }
        self.save()
        return target_until

    def clear_vids_monthly_exhausted(self, profile_ids: list[str] | dict | str | None = None) -> int:
        if isinstance(profile_ids, dict):
            pid_one = str(profile_ids.get("id") or profile_ids.get("profile_id") or "").strip()
            id_set = {pid_one} if pid_one else set()
        elif isinstance(profile_ids, str):
            id_set = {profile_ids.strip()} if profile_ids.strip() else set()
        elif profile_ids is not None:
            id_set = {str(x).strip() for x in profile_ids if str(x).strip()}
        else:
            id_set = None
        changed = 0
        target_keys: set[str] = set()
        for p in self.profiles:
            if id_set is not None and p.get("id") not in id_set:
                continue
            target_keys.update(self._extract_tracking_keys(p))
            if (
                float(p.get("vids_exhausted_until") or 0.0) > 0.0
                or p.get("vids_exhausted_month")
                or p.get("vids_exhausted_at")
                or p.get("vids_exhausted_reason")
            ):
                p["vids_exhausted_until"] = 0.0
                p["vids_exhausted_month"] = ""
                p["vids_exhausted_at"] = ""
                p["vids_exhausted_reason"] = ""
                changed += 1
        if id_set is None:
            if self.vids_monthly_map:
                self.vids_monthly_map.clear()
                changed += 1
        else:
            for k in list(self.vids_monthly_map.keys()):
                rec = self.vids_monthly_map.get(k)
                rec_pid = str(rec.get("profile_id") or "").strip() if isinstance(rec, dict) else ""
                if k in target_keys or (rec_pid and rec_pid in id_set):
                    del self.vids_monthly_map[k]
                    changed += 1
        if changed:
            self.save()
        return changed

    def get_vids_status(
        self,
        profile_or_client: dict | str,
        *,
        now_ts: float | None = None,
    ) -> tuple[str, float, str, int]:
        """返回 Vids 月度状态: ('available' | 'exhausted', remaining_seconds, marked_at, monthly_limit)。"""
        now_epoch = float(now_ts if now_ts is not None else time.time())
        cur_month = self._current_month_str(now_epoch)
        limit = self.get_vids_monthly_limit(profile_or_client)
        prof = self._resolve_profile_for_tracking(profile_or_client)
        if prof is not None:
            until_ts = float(prof.get("vids_exhausted_until") or 0.0)
            m_str = str(prof.get("vids_exhausted_month") or "").strip()
            marked_at = str(prof.get("vids_exhausted_at") or "")
            if until_ts > now_epoch and (not m_str or m_str == cur_month):
                return "exhausted", until_ts - now_epoch, marked_at, limit
            return "available", 0.0, marked_at, limit
        for k in self._extract_tracking_keys(profile_or_client):
            rec = self.vids_monthly_map.get(k)
            if not isinstance(rec, dict):
                continue
            until_ts = float(rec.get("until") or 0.0)
            m_str = str(rec.get("month") or "").strip()
            if until_ts > now_epoch and (not m_str or m_str == cur_month):
                return "exhausted", until_ts - now_epoch, str(rec.get("marked_at") or ""), limit
        return "available", 0.0, "", limit

    def is_vids_available(self, profile_or_client: dict | str, *, now_ts: float | None = None) -> bool:
        return self.get_vids_status(profile_or_client, now_ts=now_ts)[0] == "available"

    def filter_and_order_vids_profiles_for_wave(
        self,
        profiles: list[dict],
        *,
        now_ts: float | None = None,
    ) -> tuple[list[dict], list[dict]]:
        """Vids 波次过滤与排序：跳过本月已满账号，保留所有可用普通/Pro分身。"""
        now_epoch = float(now_ts if now_ts is not None else time.time())
        kept: list[dict] = []
        skipped: list[dict] = []
        for p in profiles or []:
            st, _rem, _marked, _limit = self.get_vids_status(p, now_ts=now_epoch)
            if st == "exhausted":
                skipped.append(p)
            else:
                kept.append(p)
        return kept, skipped

    def filter_and_order_muse_profiles_for_wave(
        self,
        profiles: list[dict],
        *,
        now_ts: float | None = None,
    ) -> tuple[list[dict], list[dict]]:
        """Muse 波次过滤与排序：跳过冷却中与未登录账号，优先从未用过或最早恢复的可用分身。"""
        now_epoch = float(now_ts if now_ts is not None else time.time())
        fresh: list[dict] = []
        recovered: list[tuple[str, dict]] = []
        skipped: list[dict] = []
        for p in profiles or []:
            st, _rem, last_used = self.get_muse_status(p, now_ts=now_epoch)
            if st in ("cooldown", "not_logged_in"):
                skipped.append(p)
            elif last_used:
                recovered.append((last_used, p))
            else:
                fresh.append(p)
        recovered.sort(key=lambda item: item[0])
        return (fresh + [item[1] for item in recovered]), skipped

    def filter_and_order_gemini_profiles_for_wave(
        self,
        profiles: list[dict],
        *,
        now_ts: float | None = None,
    ) -> tuple[list[dict], list[dict]]:
        """Gemini 视频波次过滤与排序：跳过冷却中与未登录账号，优先从未用过或最早恢复的可用分身。"""
        now_epoch = float(now_ts if now_ts is not None else time.time())
        fresh: list[dict] = []
        recovered: list[tuple[str, dict]] = []
        skipped: list[dict] = []
        for p in profiles or []:
            st, _rem, last_used = self.get_gemini_status(p, now_ts=now_epoch)
            if st in ("cooldown", "not_logged_in"):
                skipped.append(p)
            elif last_used:
                recovered.append((last_used, p))
            else:
                fresh.append(p)
        recovered.sort(key=lambda item: item[0])
        return (fresh + [item[1] for item in recovered]), skipped

    def record_gpt_not_logged_in(
        self,
        profile_or_client: dict | str,
        *,
        reason: str = "",
        date_str: str | None = None,
        now_str: str | None = None,
    ) -> bool:
        """标注该浏览器分身 ChatGPT 页面未登录（跨天持久保留，登录恢复或手动清除后自动解除）。"""
        d = str(date_str or self.today_str()).strip()
        ts = str(now_str or self._now_str()).strip()
        reason_str = str(reason or "ChatGPT 页面未登录").strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        day_map = self.daily_gpt_quota.setdefault(d, {})
        already_same = (
            (prof is None or (
                bool(prof.get("gpt_not_logged_in"))
                and str(prof.get("gpt_not_logged_in_reason") or "") == reason_str
            ))
            and (
                not keys
                or all(
                    isinstance(day_map.get(k), dict)
                    and bool(day_map[k].get("not_logged_in"))
                    for k in keys
                )
            )
        )
        if already_same:
            return True
        if prof is not None:
            prof["gpt_not_logged_in"] = True
            prof["gpt_not_logged_in_at"] = ts
            prof["gpt_not_logged_in_reason"] = reason_str
        for k in keys:
            prev = dict(day_map.get(k) or {}) if isinstance(day_map.get(k), dict) else {}
            prev["not_logged_in"] = True
            prev["not_logged_in_at"] = ts
            prev["not_logged_in_reason"] = reason_str
            day_map[k] = prev
        self.save()
        return True

    def clear_gpt_not_logged_in(
        self,
        profile_or_client: dict | str,
        *,
        date_str: str | None = None,
    ) -> bool:
        """当 ChatGPT 浏览器已重新登录时清除「未登录」标注。仅在状态实际变更时落盘。"""
        d = str(date_str or self.today_str()).strip()
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)
        changed = False
        if prof is not None and (
            prof.get("gpt_not_logged_in")
            or prof.get("gpt_not_logged_in_reason")
        ):
            prof["gpt_not_logged_in"] = False
            prof["gpt_not_logged_in_at"] = ""
            prof["gpt_not_logged_in_reason"] = ""
            changed = True
        day_map = self.daily_gpt_quota.get(d) or {}
        for k in keys:
            rec = day_map.get(k)
            if isinstance(rec, dict) and rec.get("not_logged_in"):
                rec.pop("not_logged_in", None)
                rec.pop("not_logged_in_at", None)
                rec.pop("not_logged_in_reason", None)
                if rec.get("used") is None:
                    day_map.pop(k, None)
                changed = True
        if changed:
            self.save()
        return changed

    def is_gpt_not_logged_in(
        self,
        profile_or_client: dict | str,
        *,
        date_str: str | None = None,
    ) -> bool:
        return self.get_today_gpt_quota(profile_or_client, date_str=date_str).get("state") == "not_logged_in"

    def record_gpt_checked_today(
        self,
        profile_or_client: dict | str,
        *,
        limit: int = 3,
        date_str: str | None = None,
        now_str: str | None = None,
    ) -> dict:
        """ChatGPT 浏览器打开上线后登记今日已检测（不覆盖已累计的刷图次数与未登录标注）。"""
        d = str(date_str or self.today_str()).strip()
        ts = str(now_str or self._now_str()).strip()
        lim = max(1, int(limit or 3))
        cur = self.get_today_gpt_quota(profile_or_client, default_limit=lim, date_str=d)
        if cur["state"] == "not_logged_in":
            return cur
        if cur["state"] != "untested" and cur["limit"] == lim:
            return cur
        used = int(cur["used"]) if cur["state"] != "untested" else 0
        return self.record_gpt_used_today(
            profile_or_client,
            used_count=used,
            limit=lim,
            date_str=d,
            now_str=ts,
        )

    def record_gpt_used_today(
        self,
        profile_or_client: dict | str,
        *,
        used_count: int | None = None,
        delta: int = 1,
        limit: int = 3,
        date_str: str | None = None,
        now_str: str | None = None,
        deferred: bool = False,
    ) -> dict:
        """登记今日 GPT 生图次数（默认每日 3 次上限），同步记录在 profile 与 daily_gpt_quota。"""
        d = str(date_str or self.today_str()).strip()
        ts = str(now_str or self._now_str()).strip()
        lim = max(1, int(limit or 3))
        prof = self._resolve_profile_for_tracking(profile_or_client)
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)

        prev = self.get_today_gpt_quota(profile_or_client, default_limit=lim, date_str=d)
        prev_used = int(prev["used"]) if prev["state"] != "untested" else 0
        if used_count is not None:
            new_used = max(0, int(used_count))
        else:
            new_used = max(0, prev_used + int(delta))

        day_map = self.daily_gpt_quota.setdefault(d, {})
        already_same = (
            (prof is None or (
                prof.get("gpt_quota_date") == d
                and prof.get("gpt_used_today") == new_used
                and int(prof.get("gpt_limit_today") or lim) == lim
            ))
            and bool(keys)
            and all(
                isinstance(day_map.get(k), dict)
                and int(day_map[k].get("used", -1)) == new_used
                and int(day_map[k].get("limit", -1)) == lim
                for k in keys
            )
        )
        if not already_same:
            if prof is not None:
                prof["gpt_used_today"] = new_used
                prof["gpt_limit_today"] = lim
                prof["gpt_quota_date"] = d
                prof["gpt_quota_updated_at"] = ts
            for k in keys:
                day_map[k] = {"used": new_used, "limit": lim, "updated_at": ts}
            self.save(rebuild_indexes=False, deferred=deferred)
        return self.get_today_gpt_quota(profile_or_client, default_limit=lim, date_str=d)

    def record_gpt_cooldown(
        self,
        profile_or_client: dict | str,
        until_ts: float,
        *,
        reason: str = "",
    ) -> bool:
        """记录 GPT 账号 18 小时异常冷却时间戳，用于浏览器管理直观展示与自动波次避让。"""
        until_val = max(0.0, float(until_ts or 0.0))
        prof = self._resolve_profile_for_tracking(profile_or_client)
        if prof is None:
            return False
        if abs(float(prof.get("gpt_cooldown_until") or 0.0) - until_val) < 1.0 and str(prof.get("gpt_cooldown_reason") or "") == str(reason or ""):
            return True
        prof["gpt_cooldown_until"] = until_val
        prof["gpt_cooldown_reason"] = str(reason or "").strip()
        self.save()
        return True

    def is_profile_paid_gpt(
        self,
        profile_or_client: dict | str,
        paid_gpt_groups: list[str] | set[str] | tuple[str, ...] | None = None,
    ) -> bool:
        """判断分身是否属于「付费 / Pro GPT 账号」（在付费分组内或显式标记 gpt_is_pro）。"""
        prof = self._resolve_profile_for_tracking(profile_or_client)
        if prof is None:
            return False
        if bool(prof.get("gpt_is_pro")):
            return True
        if not paid_gpt_groups:
            return False
        paid_set = {str(g or "").strip() for g in paid_gpt_groups if str(g or "").strip()}
        if not paid_set:
            return False
        return bool(set(self.get_profile_groups(prof)) & paid_set)

    def clear_gpt_cooldown_only(self, profile_ids: list[str] | None = None) -> int:
        """仅解除指定分身（或全部分身）的 GPT 冷却与未登录异常标注，保留今日已生图次数统计。"""
        id_set = set(profile_ids) if profile_ids is not None else None
        changed = 0
        cleared_keys: set[str] = set()
        for p in self.profiles:
            if id_set is not None and p.get("id") not in id_set:
                continue
            had_flag = False
            if float(p.get("gpt_cooldown_until") or 0.0) > 0.0 or str(p.get("gpt_cooldown_reason") or ""):
                p["gpt_cooldown_until"] = 0.0
                p["gpt_cooldown_reason"] = ""
                had_flag = True
            if p.get("gpt_not_logged_in") or str(p.get("gpt_not_logged_in_reason") or ""):
                p["gpt_not_logged_in"] = False
                p["gpt_not_logged_in_at"] = ""
                p["gpt_not_logged_in_reason"] = ""
                had_flag = True
            if had_flag:
                cleared_keys.update(self._extract_tracking_keys(p))
                changed += 1
        d = self.today_str()
        day_g = self.daily_gpt_quota.get(d) or {}
        for k in list(day_g.keys()):
            if id_set is None or k in cleared_keys:
                rec = day_g.get(k)
                if isinstance(rec, dict) and rec.get("not_logged_in"):
                    rec.pop("not_logged_in", None)
                    rec.pop("not_logged_in_at", None)
                    rec.pop("not_logged_in_reason", None)
                    if rec.get("used") is None:
                        day_g.pop(k, None)
                    changed += 1
        if changed:
            self.save()
        return changed

    def get_today_gpt_quota(
        self,
        profile_or_client: dict | str,
        *,
        default_limit: int = 3,
        date_str: str | None = None,
        is_pro: bool = False,
        paid_gpt_groups: list[str] | set[str] | tuple[str, ...] | None = None,
    ) -> dict:
        """返回今日 GPT 生图额度状态: state in ('not_logged_in', 'pro_unlimited', 'untested', 'available', 'exhausted', 'cooldown')。
        当 default_limit <= 0 时启用「反馈实时检测额度」模式（不按固定 3 次锁死，仅以未登录/实际冷却为准）。
        """
        d = str(date_str or self.today_str()).strip()
        is_feedback_mode = default_limit is not None and int(default_limit) <= 0
        lim = 0 if is_feedback_mode else max(1, min(20, int(default_limit or 3)))
        prof = self._resolve_profile_for_tracking(profile_or_client)
        pro = bool(is_pro) or self.is_profile_paid_gpt(prof or profile_or_client, paid_gpt_groups)
        now_ts = time.time()
        cd_until = float((prof or {}).get("gpt_cooldown_until") or 0.0)
        cd_reason = str((prof or {}).get("gpt_cooldown_reason") or "")
        in_cooldown = cd_until > now_ts

        day_map = self.daily_gpt_quota.get(d) or {}
        keys = list(self._extract_tracking_keys(profile_or_client))
        if prof is not None:
            for k in self._extract_tracking_keys(prof):
                if k not in keys:
                    keys.append(k)

        used: int | None = None
        updated_at = ""
        if prof is not None and prof.get("gpt_quota_date") == d and prof.get("gpt_used_today") is not None:
            used = max(0, int(prof["gpt_used_today"]))
            updated_at = str(prof.get("gpt_quota_updated_at") or "")
        else:
            for k in keys:
                rec = day_map.get(k)
                if isinstance(rec, dict) and rec.get("used") is not None:
                    used = max(0, int(rec["used"]))
                    updated_at = str(rec.get("updated_at") or "")
                    break

        not_logged_flag = bool(prof is not None and prof.get("gpt_not_logged_in"))
        nl_reason = str((prof or {}).get("gpt_not_logged_in_reason") or "") if not_logged_flag else ""
        nl_at = str((prof or {}).get("gpt_not_logged_in_at") or "") if not_logged_flag else ""
        if not not_logged_flag:
            for k in keys:
                rec = day_map.get(k)
                if isinstance(rec, dict) and rec.get("not_logged_in"):
                    not_logged_flag = True
                    nl_reason = str(rec.get("not_logged_in_reason") or "")
                    nl_at = str(rec.get("not_logged_in_at") or "")
                    break
        if not_logged_flag:
            u = used if used is not None else 0
            return {
                "state": "not_logged_in",
                "is_pro": pro,
                "feedback_mode": is_feedback_mode,
                "used": u,
                "limit": 0 if (pro or is_feedback_mode) else lim,
                "remaining": 0,
                "updated_at": nl_at or updated_at,
                "reason": nl_reason or "ChatGPT 页面未登录",
                "cooldown_until": 0.0,
                "cooldown_reason": "",
            }

        if in_cooldown:
            u = used if used is not None else 0
            return {
                "state": "cooldown",
                "is_pro": pro,
                "feedback_mode": is_feedback_mode,
                "used": u,
                "limit": 0 if (pro or is_feedback_mode) else lim,
                "remaining": None if (pro or is_feedback_mode) else max(0, lim - u),
                "updated_at": updated_at,
                "cooldown_until": cd_until,
                "cooldown_reason": cd_reason,
            }
        if pro:
            u = used if used is not None else 0
            return {
                "state": "pro_unlimited",
                "is_pro": True,
                "feedback_mode": is_feedback_mode,
                "used": u,
                "limit": 0,
                "remaining": None,
                "updated_at": updated_at,
                "cooldown_until": 0.0,
                "cooldown_reason": "",
            }
        if is_feedback_mode:
            u = used if used is not None else 0
            return {
                "state": "untested" if used is None else "available",
                "is_pro": False,
                "feedback_mode": True,
                "used": u,
                "limit": 0,
                "remaining": None,
                "updated_at": updated_at,
                "cooldown_until": 0.0,
                "cooldown_reason": "",
            }
        if used is None:
            return {
                "state": "untested",
                "is_pro": False,
                "feedback_mode": False,
                "used": 0,
                "limit": lim,
                "remaining": lim,
                "updated_at": "",
                "cooldown_until": 0.0,
                "cooldown_reason": "",
            }
        # 始终按当前普通账号每日上限 lim 计算剩余次数，彻底杜绝历史脏数据导致「剩46」
        rem = max(0, lim - used)
        return {
            "state": "exhausted" if rem <= 0 else "available",
            "is_pro": False,
            "feedback_mode": False,
            "used": used,
            "limit": lim,
            "remaining": rem,
            "updated_at": updated_at,
            "cooldown_until": 0.0,
            "cooldown_reason": "",
        }

    def filter_and_order_gpt_profiles_for_wave(
        self,
        profiles: list[dict],
        *,
        max_per_account: int = 3,
        paid_gpt_groups: list[str] | set[str] | tuple[str, ...] | None = None,
        date_str: str | None = None,
    ) -> tuple[list[dict], list[dict]]:
        """
        GPT 生图波次调度标准：
        1. 处于冷却、未登录，或固定限额模式下普通账号今日已用完 → 自动跳过
        2. 当 max_per_account <= 0 时启用「反馈检测额度」模式：不按固定次数跳过，直到收到 ChatGPT 额度不足反馈进入冷却
        3. 付费 / Pro 账号（Tier 0）→ 最优先分配，其次已检测可用（已用少靠前），最后未检测分身
        """
        is_feedback = max_per_account is not None and int(max_per_account) <= 0
        cap = 0 if is_feedback else max(1, min(20, int(max_per_account or 3)))
        pro_list: list[tuple[int, int, dict]] = []
        available: list[tuple[int, int, dict]] = []
        untested: list[dict] = []
        skipped: list[dict] = []
        for idx, p in enumerate(profiles or []):
            q = self.get_today_gpt_quota(p, default_limit=cap, date_str=date_str, paid_gpt_groups=paid_gpt_groups)
            if q["state"] in ("cooldown", "not_logged_in"):
                skipped.append(p)
            elif q["state"] == "pro_unlimited":
                pro_list.append((q["used"], idx, p))
            elif (not is_feedback) and (q["state"] == "exhausted" or (q["state"] == "available" and q["used"] >= cap)):
                skipped.append(p)
            elif q["state"] == "available":
                available.append((q["used"], idx, p))
            else:
                untested.append(p)
        pro_list.sort(key=lambda item: (item[0], item[1]))
        available.sort(key=lambda item: (item[0], item[1]))
        return ([item[2] for item in pro_list] + [item[2] for item in available] + untested), skipped

    def get_today_quota_summary(
        self,
        profile_or_client: dict | str,
        *,
        gpt_limit: int = 3,
        paid_gpt_groups: list[str] | set[str] | tuple[str, ...] | None = None,
        date_str: str | None = None,
    ) -> dict:
        """统一汇总单个分身今日三平台额度（Flow 积分 / RunningHub H3 / GPT 次数或 Pro 无限）。"""
        d = str(date_str or self.today_str()).strip()
        f_pts, f_ts = self.get_today_flow_points(profile_or_client, date_str=d)
        f_state = "untested" if f_pts is None else ("exhausted" if int(f_pts) <= 0 else "available")
        rh_st, rh_ts = self.get_today_rh_status(profile_or_client, date_str=d)
        prof_obj = self._resolve_profile_for_tracking(profile_or_client)
        rh_reason = str(prof_obj.get("rh_not_logged_in_reason") or "") if isinstance(prof_obj, dict) else ""
        px_st, px_pts, px_ts = self.get_today_pixverse_status(profile_or_client, date_str=d)
        px_reason = str(prof_obj.get("pixverse_not_logged_in_reason") or "") if isinstance(prof_obj, dict) else ""
        dl_st, dl_rem, dl_last = self.get_dola_status(profile_or_client)
        dl_reason = str(prof_obj.get("dola_not_logged_in_reason") or "") if isinstance(prof_obj, dict) else ""
        ms_st, ms_rem, ms_last = self.get_muse_status(profile_or_client)
        ms_reason = str(
            (prof_obj.get("muse_not_logged_in_reason") or prof_obj.get("muse_cooldown_reason") or "")
            if isinstance(prof_obj, dict) else ""
        )
        gm_st, gm_rem, gm_last = self.get_gemini_status(profile_or_client)
        gm_reason = str(
            (prof_obj.get("gemini_not_logged_in_reason") or prof_obj.get("gemini_cooldown_reason") or "")
            if isinstance(prof_obj, dict) else ""
        )
        vs_st, vs_rem, vs_at, vs_lim = self.get_vids_status(profile_or_client)
        vs_is_pro = self.is_vids_pro(profile_or_client)
        vs_reason = str(prof_obj.get("vids_exhausted_reason") or "") if isinstance(prof_obj, dict) else ""
        gpt_q = self.get_today_gpt_quota(
            profile_or_client,
            default_limit=gpt_limit,
            date_str=d,
            paid_gpt_groups=paid_gpt_groups,
        )
        return {
            "flow": {"state": f_state, "points": f_pts, "updated_at": f_ts},
            "rh": {"state": rh_st, "updated_at": rh_ts, "reason": rh_reason},
            "pixverse": {"state": px_st, "points": px_pts, "updated_at": px_ts, "reason": px_reason},
            "dola": {"state": dl_st, "remaining_sec": dl_rem, "last_used_at": dl_last, "reason": dl_reason},
            "muse": {"state": ms_st, "remaining_sec": ms_rem, "last_used_at": ms_last, "reason": ms_reason},
            "gemini": {"state": gm_st, "remaining_sec": gm_rem, "last_used_at": gm_last, "reason": gm_reason},
            "vids": {
                "state": vs_st,
                "remaining_sec": vs_rem,
                "marked_at": vs_at,
                "limit": vs_lim,
                "is_pro": vs_is_pro,
                "reason": vs_reason,
            },
            "gpt": gpt_q,
        }

    def clear_today_daily_records(
        self,
        profile_ids: list[str] | None = None,
        *,
        platform: str = "all",
        date_str: str | None = None,
    ) -> int:
        d = str(date_str or self.today_str()).strip()
        plat = str(platform or "all").strip().lower()
        clear_flow = plat in ("all", "flow")
        clear_rh = plat in ("all", "runninghub", "rh", "h3")
        clear_px = plat in ("all", "pixverse", "px")
        clear_dola = plat in ("all", "dola", "seedance")
        clear_muse = plat in ("all", "muse")
        clear_gemini = plat in ("all", "gemini", "gemini_music")
        clear_vids = plat in ("all", "vids")
        clear_gpt = plat in ("all", "gpt", "chatgpt")
        id_set = set(profile_ids) if profile_ids is not None else None
        changed = 0

        target_keys: set[str] = set()
        for p in self.profiles:
            if id_set is not None and p.get("id") not in id_set:
                continue
            target_keys.update(self._extract_tracking_keys(p))
            if clear_flow and (p.get("flow_points_date") == d or (id_set is not None and p.get("flow_points_last") is not None)):
                p["flow_points_last"] = None
                p["flow_points_date"] = ""
                p["flow_points_updated_at"] = ""
                changed += 1
            if clear_rh and (
                p.get("rh_used_date") == d
                or p.get("rh_status_date") == d
                or p.get("rh_not_logged_in")
                or (id_set is not None and (p.get("rh_used_date") or p.get("rh_status_today") or p.get("rh_not_logged_in")))
            ):
                p["rh_used_date"] = ""
                p["rh_used_at"] = ""
                p["rh_status_today"] = ""
                p["rh_status_date"] = ""
                p["rh_status_updated_at"] = ""
                p["rh_not_logged_in"] = False
                p["rh_not_logged_in_at"] = ""
                p["rh_not_logged_in_reason"] = ""
                changed += 1
            if clear_px and (
                p.get("pixverse_used_date") == d
                or p.get("pixverse_status_date") == d
                or p.get("pixverse_not_logged_in")
                or (id_set is not None and (p.get("pixverse_used_date") or p.get("pixverse_status_today") or p.get("pixverse_not_logged_in")))
            ):
                p["pixverse_used_date"] = ""
                p["pixverse_used_at"] = ""
                p["pixverse_points"] = None
                p["pixverse_points_date"] = ""
                p["pixverse_status_today"] = ""
                p["pixverse_status_date"] = ""
                p["pixverse_status_updated_at"] = ""
                p["pixverse_not_logged_in"] = False
                p["pixverse_not_logged_in_at"] = ""
                p["pixverse_not_logged_in_reason"] = ""
                changed += 1
            if clear_gpt and (
                p.get("gpt_quota_date") == d
                or float(p.get("gpt_cooldown_until") or 0.0) > 0.0
                or p.get("gpt_not_logged_in")
                or (id_set is not None and (p.get("gpt_used_today") is not None or p.get("gpt_not_logged_in")))
            ):
                p["gpt_used_today"] = None
                p["gpt_quota_date"] = ""
                p["gpt_quota_updated_at"] = ""
                p["gpt_cooldown_until"] = 0.0
                p["gpt_cooldown_reason"] = ""
                p["gpt_not_logged_in"] = False
                p["gpt_not_logged_in_at"] = ""
                p["gpt_not_logged_in_reason"] = ""
                changed += 1

        if clear_px:
            if id_set is None:
                if self.daily_pixverse_used.pop(d, None):
                    changed += 1
                if self.daily_pixverse_status.pop(d, None):
                    changed += 1
            else:
                for dm in (self.daily_pixverse_used.get(d) or {}, self.daily_pixverse_status.get(d) or {}):
                    for k in list(dm.keys()):
                        if k in target_keys:
                            del dm[k]
                            changed += 1

        if clear_dola:
            self.clear_dola_cooldown(list(id_set) if id_set is not None else None)
        if clear_muse:
            self.clear_muse_cooldown(list(id_set) if id_set is not None else None)
        if clear_gemini:
            self.clear_gemini_cooldown(list(id_set) if id_set is not None else None)
        if clear_vids:
            self.clear_vids_monthly_exhausted(list(id_set) if id_set is not None else None)

        if clear_flow:
            if id_set is None:
                if self.daily_flow_points.pop(d, None):
                    changed += 1
            else:
                day_f = self.daily_flow_points.get(d) or {}
                for k in list(day_f.keys()):
                    if k in target_keys:
                        del day_f[k]
                        changed += 1
        if clear_rh:
            if id_set is None:
                if self.daily_rh_used.pop(d, None):
                    changed += 1
                if self.daily_rh_status.pop(d, None):
                    changed += 1
            else:
                for dm in (self.daily_rh_used.get(d) or {}, self.daily_rh_status.get(d) or {}):
                    for k in list(dm.keys()):
                        if k in target_keys:
                            del dm[k]
                            changed += 1
        if clear_gpt:
            if id_set is None:
                if self.daily_gpt_quota.pop(d, None):
                    changed += 1
            else:
                day_g = self.daily_gpt_quota.get(d) or {}
                for k in list(day_g.keys()):
                    if k in target_keys:
                        del day_g[k]
                        changed += 1

        if changed:
            self.save()
        return changed

    # ── 用户自定义网站预设入口（供「开自定义」批量打开） ─────────────────────────
    def get_custom_entries(self) -> list[dict]:
        """返回用户保存的自定义网站预设列表：[{'id', 'name', 'url'}, ...]。"""
        entries = _normalize_custom_entries_list(self.defaults.get("custom_entries"))
        self.defaults["custom_entries"] = entries
        return [dict(e) for e in entries]

    def add_custom_entry(self, name: str, url: str) -> dict:
        """新增一条自定义网站预设并持久化。"""
        norm_url = normalize_custom_web_url(url)
        clean_name = str(name or "").strip() or _default_custom_entry_name(norm_url)
        entries = self.get_custom_entries()
        entry = {
            "id": f"cw_{uuid.uuid4().hex[:10]}",
            "name": clean_name,
            "url": norm_url,
        }
        entries.append(entry)
        self.defaults["custom_entries"] = entries
        self.save()
        return dict(entry)

    def update_custom_entry(self, entry_id: str, name: str, url: str) -> dict | None:
        """修改指定的自定义网站预设并持久化。"""
        eid = str(entry_id or "").strip()
        if not eid:
            return None
        norm_url = normalize_custom_web_url(url)
        clean_name = str(name or "").strip() or _default_custom_entry_name(norm_url)
        entries = self.get_custom_entries()
        for e in entries:
            if e["id"] == eid:
                e["name"] = clean_name
                e["url"] = norm_url
                self.defaults["custom_entries"] = entries
                self.save()
                return dict(e)
        return None

    def remove_custom_entry(self, entry_id: str) -> bool:
        """删除指定的自定义网站预设并持久化。"""
        eid = str(entry_id or "").strip()
        if not eid:
            return False
        entries = self.get_custom_entries()
        new_entries = [e for e in entries if e["id"] != eid]
        if len(new_entries) == len(entries):
            return False
        self.defaults["custom_entries"] = new_entries
        self.save()
        return True

    def set_last_custom_url(self, url: str) -> None:
        """记住最近一次「开自定义」使用的链接，方便下次复用。"""
        norm = normalize_custom_web_url(url)
        if self.defaults.get("last_custom_url") != norm:
            self.defaults["last_custom_url"] = norm
            self.save()
