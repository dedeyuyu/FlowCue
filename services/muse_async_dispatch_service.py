# -*- coding: utf-8 -*-
"""
Muse 极速快派（Mode B2）核心服务 (services/muse_async_dispatch_service.py)。

设计特点：
- 单号单发：每条任务配对一个空闲、无冷却、已绑定唯一 `muse_name` 的 Muse 账号；完成/失败前不给同一账号再派新任务。
- 预写极简骨架表：10 列固定结构（0 图片上传！仅预写入任务ID/项目/分镜/指派Muse/派发时间/状态=已派发）。
- 二选一云端交片通道：
    * `cloudflare_r2`（推荐默认）：独立桶 `flowcue-muse-videos`（24h 自动过期清理），
      FlowCue 本地 HMAC-SHA256 签发单任务 12h 有效上传 URL（绝不向 Muse 泄露签名密钥）。
    * `google_drive`：Muse 生成后直接上传至用户指定的 Google Drive 成品文件夹并填直链。
- 标准化 4 态回执与双向冷却同步：
    * `已完成` -> 待下载，并自动解除该 `muse_name` 冷却
    * `失败-受限` -> 不冷却账号、标记待 AI 合规改词/换图
    * `失败-繁忙` -> 不冷却账号、进入可一键换号重派池
    * `失败-无额度` -> 解析恢复时间并反向冷却浏览器管理中对应的 `muse_name`
"""
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import os
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from models.browser_manager_model import normalize_muse_name
from models.story_project_model import STORY_PLATFORM_MUSE, normalize_story_platform
from services.muse_sheet_service import (
    _normalize_media_url,
    _ps_quote,
    _resolve_sheet_tab_gid,
    _tracker_known_sets,
    build_csv_export_url,
    extract_first_http_url,
    extract_gdrive_file_id,
    extract_spreadsheet_id,
    load_download_tracker,
    make_task_id,
    parse_round_number,
)

DEFAULT_MUSE_FAST_SHEET_TAB = "Muse快派"
DEFAULT_MUSE_R2_WORKER_URL = "https://flowcue-muse-relay.dedeyu.workers.dev"
DEFAULT_MUSE_CLOUD_PROVIDER = "cloudflare_r2"
DEFAULT_MUSE_FAST_OBSERVE_SEC = 20
DEFAULT_MUSE_FAST_TIMEOUT_MIN = 30
DEFAULT_MUSE_FAST_NUDGE_TEXT = (
    "请不要偷懒，尽快完成刚才派发的视频生成任务，生成完毕后立即按要求上传到云端并把视频链接与状态准确填入表格指定行。"
    "中间出现任何常规步骤都不需要向我请示或等待确认，请一口气全部完成直到填表结束。"
)

ASYNC_DISPATCH_LEDGER_FILENAME = ".muse_async_dispatch.json"
FAST_SKELETON_SUBDIR = ".muse_fast_dispatch"
FAST_SKELETON_MANIFEST_FILENAME = "_muse_fast_skeleton_manifest.json"
FAST_SKELETON_SCRIPT_FILENAME = "_muse_fast_skeleton_write.ps1"
FAST_SKELETON_RESULT_FILENAME = "_muse_fast_skeleton_result.json"

MUSE_FAST_SHEET_HEADERS = (
    "任务ID",
    "所属项目",
    "分镜名",
    "指派Muse",
    "派发时间",
    "状态",
    "成品视频链接",
    "原因详情",
    "额度恢复时间",
    "对话链接",
)

_FAST_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "task_id": ("任务id", "子任务编号", "任务编号", "taskid", "task_id"),
    "project_name": ("所属项目", "所属故事主任务", "项目名", "项目名称", "project", "project_name"),
    "segment_name": ("分镜名", "分镜名称", "分镜", "segment", "segment_name"),
    "assigned_muse": ("指派muse", "执行muse", "muse名称", "分配给", "领取人", "assigned_muse"),
    "dispatched_at": ("派发时间", "提交时间", "时间", "dispatched_at"),
    "status_raw": ("状态", "进度", "status"),
    "video_url": ("成品视频链接", "视频链接", "成品链接", "video_url"),
    "reason": ("原因详情", "失败原因", "原因", "备注", "reason"),
    "reset_at": ("额度恢复时间", "恢复时间", "reset_at"),
    "thread_url": ("对话链接", "线程链接", "thread_url"),
}


# ─────────────────────────────────────────────────────────────
# 1. Cloudflare R2 HMAC-SHA256 签名与连通性测试
# ─────────────────────────────────────────────────────────────

def _hmac_b64url(secret: str, message: str) -> str:
    digest = hmac.new(
        str(secret or "").encode("utf-8"),
        str(message or "").encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def build_r2_object_key(
    project_name: str,
    segment_name: str,
    task_id: str,
    *,
    date_str: str = "",
) -> str:
    """生成纯 ASCII、安全的 R2 对象键（例：muse/20270102/T001_SEG03_ab12cd34.mp4）。"""
    day = re.sub(r"[^0-9]", "", str(date_str or ""))[:8] or datetime.now().strftime("%Y%m%d")
    raw_slug = f"{project_name}_{segment_name}".strip()
    ascii_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", raw_slug).strip("_")[:48] or "clip"
    short_hash = hashlib.sha1(str(task_id or raw_slug).encode("utf-8")).hexdigest()[:8]
    return f"muse/{day}/{ascii_slug}_{short_hash}.mp4"


def sign_r2_upload_url(
    worker_url: str,
    signing_key: str,
    object_key: str,
    *,
    ttl_sec: int = 12 * 3600,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """为单条视频任务签发有时效的 Cloudflare R2 上传 URL（不含签名密钥明文）。"""
    base = str(worker_url or "").strip().rstrip("/")
    secret = str(signing_key or "").strip()
    key = str(object_key or "").strip().lstrip("/")
    if not base.startswith(("https://", "http://")):
        raise ValueError("Cloudflare Worker 地址无效（需以 https:// 开头）。")
    if not secret:
        raise ValueError("尚未配置 Cloudflare R2 签名密钥（FLOWCUE_MUSE_R2_SIGNING_KEY）。")
    if not re.fullmatch(r"[A-Za-z0-9_./-]{1,220}\.mp4", key) or ".." in key:
        raise ValueError(f"非法的 R2 对象键：{key}")
    now_i = int(now_ts if now_ts is not None else time.time())
    exp = now_i + max(300, min(48 * 3600, int(ttl_sec or 12 * 3600)))
    sig = _hmac_b64url(secret, f"u|{key}|{exp}")
    encoded_key = "/".join(quote(seg, safe="") for seg in key.split("/"))
    upload_url = f"{base}/u/{encoded_key}?exp={exp}&sig={sig}"
    curl_cmd = f'curl -fsS -X PUT -H "Content-Type: video/mp4" --data-binary "@VIDEO_FILE.mp4" "{upload_url}"'
    return {
        "object_key": key,
        "upload_url": upload_url,
        "expires_at": exp,
        "ttl_sec": exp - now_i,
        "curl_cmd": curl_cmd,
    }


def sign_r2_ping_url(worker_url: str, signing_key: str, *, now_ts: int | None = None) -> str:
    base = str(worker_url or "").strip().rstrip("/")
    secret = str(signing_key or "").strip()
    now_i = int(now_ts if now_ts is not None else time.time())
    exp = now_i + 300
    sig = _hmac_b64url(secret, f"ping|{exp}")
    return f"{base}/api/ping-auth?exp={exp}&sig={sig}"


def test_r2_relay_connection(
    worker_url: str,
    signing_key: str,
    *,
    proxy: str = "",
    timeout: int = 12,
) -> dict[str, Any]:
    """检测 Cloudflare R2 中转 Worker 健康状态与签名密钥一致性。"""
    import requests

    base = str(worker_url or "").strip().rstrip("/")
    secret = str(signing_key or "").strip()
    if not base.startswith(("https://", "http://")):
        return {"ok": False, "health_ok": False, "auth_ok": False, "error": "Worker 地址需以 https:// 开头", "detail": ""}
    kwargs: dict[str, Any] = {
        "timeout": timeout,
        "headers": {"User-Agent": "FlowCue-MuseRelay/1.0", "Cache-Control": "no-cache"},
    }
    if proxy:
        kwargs["proxies"] = {"http": proxy, "https": proxy}

    try:
        r_h = requests.get(f"{base}/api/health", **kwargs)
    except Exception as e:
        return {"ok": False, "health_ok": False, "auth_ok": False, "error": f"连接 Worker 失败：{e}", "detail": ""}
    if r_h.status_code != 200:
        return {"ok": False, "health_ok": False, "auth_ok": False, "error": f"/api/health 返回 HTTP {r_h.status_code}", "detail": ""}

    if not secret:
        return {
            "ok": False,
            "health_ok": True,
            "auth_ok": False,
            "error": "Worker 在线，但本地尚未配置签名密钥（请在设置或 .env 中配置 FLOWCUE_MUSE_R2_SIGNING_KEY）",
            "detail": r_h.text[:160],
        }
    try:
        ping_url = sign_r2_ping_url(base, secret)
        r_a = requests.get(ping_url, **kwargs)
    except Exception as e:
        return {"ok": False, "health_ok": True, "auth_ok": False, "error": f"签名校验请求失败：{e}", "detail": ""}
    if r_a.status_code != 200:
        return {
            "ok": False,
            "health_ok": True,
            "auth_ok": False,
            "error": f"签名密钥校验未通过（HTTP {r_a.status_code}），请确认本地密钥与 Worker Secret 一致",
            "detail": r_a.text[:160],
        }
    return {"ok": True, "health_ok": True, "auth_ok": True, "error": "", "detail": "Worker 在线且 HMAC 签名校验通过（24h 自动过期）"}


# ─────────────────────────────────────────────────────────────
# 2. 极简 10 列快派回执表解析与抓取
# ─────────────────────────────────────────────────────────────

def _norm_h(cell: str) -> str:
    cleaned = re.sub(r"[\u200b\u200c\u200d\u2060\ufeff]+", "", str(cell or ""))
    return re.sub(r"\s+", "", cleaned).strip().lower()


def _norm_h_base(cell: str) -> str:
    return re.sub(r"[（(][^）)]*[）)]", "", _norm_h(cell)).strip()


def normalize_fast_sheet_status(
    raw_status: str | None,
    video_url: str = "",
    reason: str = "",
) -> str:
    """将快派回执表状态归一化为严格枚举：
    void | done | done_no_link | failed_restricted | failed_busy | failed_quota | failed_other | dispatched
    """
    s = str(raw_status or "").strip().lower()
    rsn = str(reason or "").strip().lower()
    url = extract_first_http_url(video_url)

    if any(k in s for k in ("作废", "重派替换", "取消", "void", "cancel", "supersed")):
        return "void"
    if any(k in s for k in ("无额度", "额度用完", "额度耗尽", "上限", "quota")):
        return "failed_quota"
    if any(k in s for k in ("受限", "限制", "拦截", "违规", "restrict", "moderat", "block")):
        return "failed_restricted"
    if any(k in s for k in ("繁忙", "拥堵", "过载", "busy", "overload")):
        return "failed_busy"
    if any(k in s for k in ("失败", "错误", "fail", "error")):
        if any(k in rsn for k in ("无额度", "额度", "上限", "quota", "7天", "每周", "本周")):
            return "failed_quota"
        if any(k in rsn for k in ("受限", "限制", "拦截", "违规", "审核", "政策", "policy", "safety")):
            return "failed_restricted"
        if any(k in rsn for k in ("繁忙", "拥堵", "服务器", "busy", "503", "429", "timeout", "超时")):
            return "failed_busy"
        return "failed_other"
    if any(k in s for k in ("已完成", "完成", "已出片", "done", "success", "complete")):
        return "done" if url else "done_no_link"
    if url and not any(k in s for k in ("已派发", "进行中", "dispatched")):
        return "done"
    return "dispatched"


def _build_fast_col_map(header_row: list[str]) -> tuple[dict[str, int], int]:
    col_map: dict[str, int] = {}
    used: set[int] = set()
    normed = [(_norm_h(c), _norm_h_base(c)) for c in header_row]
    for idx, (full, base) in enumerate(normed):
        if not full:
            continue
        for key, aliases in _FAST_HEADER_ALIASES.items():
            if key in col_map:
                continue
            if full in aliases or (base and base in aliases):
                col_map[key] = idx
                used.add(idx)
                break
    return col_map, len(col_map)


def parse_muse_fast_sheet_csv(csv_text: str, tab_name: str = DEFAULT_MUSE_FAST_SHEET_TAB) -> dict[str, Any]:
    """按表头名称解析 10 列极简「Muse快派」CSV 文本（允许增删空行或调整列顺序）。"""
    text = str(csv_text or "").lstrip("\ufeff")
    if text.lstrip().lower().startswith(("<!doctype html", "<html", "<head", "<?xml")):
        return {
            "ok": False,
            "rows": [],
            "headers": [],
            "error": "读取快派表格返回了网页/登录页而非 CSV，请确认表格已设为「知道链接的人可查看（查看者）」。",
        }
    if not text.strip():
        return {"ok": True, "rows": [], "headers": [], "error": ""}

    raw_rows = list(csv.reader(io.StringIO(text)))
    if not raw_rows:
        return {"ok": True, "rows": [], "headers": [], "error": ""}

    best_idx = 0
    best_map: dict[str, int] = {}
    best_score = -1
    for r_idx in range(min(len(raw_rows), 10)):
        row = raw_rows[r_idx]
        if not any(str(c or "").strip() for c in row):
            continue
        cmap, cnt = _build_fast_col_map(row)
        score = cnt * 10 + (5 if "task_id" in cmap else 0) + (3 if "status_raw" in cmap else 0)
        if score > best_score:
            best_score = score
            best_idx = r_idx
            best_map = cmap

    if len(best_map) < 2 or "task_id" not in best_map:
        return {
            "ok": False,
            "rows": [],
            "headers": [],
            "error": (
                f"工作表「{tab_name}」未识别到标准快派表头（需包含「任务ID」「所属项目」「分镜名」「指派Muse」「状态」「成品视频链接」等）。"
            ),
        }

    headers = [str(c or "").lstrip("\ufeff").strip() for c in raw_rows[best_idx]]

    def _g(row: list[str], key: str) -> str:
        cidx = best_map.get(key)
        if cidx is None or cidx >= len(row):
            return ""
        return str(row[cidx] or "").strip()

    parsed_rows: list[dict[str, Any]] = []
    for offset, row in enumerate(raw_rows[best_idx + 1:], start=1):
        row_num = best_idx + 1 + offset
        if not any(str(c or "").strip() for c in row):
            continue
        tid = _g(row, "task_id")
        if not tid:
            continue
        status_raw = _g(row, "status_raw")
        video_url = extract_first_http_url(_g(row, "video_url"))
        reason = _g(row, "reason")
        status = normalize_fast_sheet_status(status_raw, video_url, reason)
        round_no = parse_round_number(tid)
        proj_name = _g(row, "project_name")
        seg_name = _g(row, "segment_name")
        if (not proj_name or not seg_name) and "::" in tid:
            parts = tid.split("::")
            if not proj_name and len(parts) >= 1:
                proj_name = parts[0].strip()
            if not seg_name and len(parts) >= 2:
                seg_name = parts[1].strip()
        parsed_rows.append({
            "row_number": row_num,
            "task_id": tid,
            "project_name": proj_name,
            "segment_name": seg_name,
            "round": round_no,
            "assigned_muse": normalize_muse_name(_g(row, "assigned_muse")),
            "dispatched_at": _g(row, "dispatched_at"),
            "status_raw": status_raw,
            "status": status,
            "video_url": video_url,
            "video_file_id": extract_gdrive_file_id(video_url) if video_url else "",
            "reason": reason,
            "reset_at": _g(row, "reset_at"),
            "thread_url": extract_first_http_url(_g(row, "thread_url")),
        })
    return {"ok": True, "rows": parsed_rows, "headers": headers, "error": ""}


def fetch_muse_fast_sheet_rows(
    sheet_url_or_id: str,
    tab_name: str = DEFAULT_MUSE_FAST_SHEET_TAB,
    *,
    timeout: int = 20,
    proxy: str = "",
    http_get: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """直连读取公开只读 Google 表格「Muse快派」分页（0 AI 额度）。"""
    sheet_id = extract_spreadsheet_id(sheet_url_or_id)
    clean_tab = str(tab_name or DEFAULT_MUSE_FAST_SHEET_TAB).strip() or DEFAULT_MUSE_FAST_SHEET_TAB
    if not sheet_id:
        return {
            "ok": False,
            "sheet_id": "",
            "tab_name": clean_tab,
            "rows": [],
            "fetched_at": "",
            "error": "尚未配置有效的 Google 表格链接或 ID，请先在「统一设置 -> Muse 协同设置」填写。",
        }

    url = build_csv_export_url(sheet_id, clean_tab)
    try:
        if http_get is None:
            import requests
            kwargs: dict[str, Any] = {
                "timeout": timeout,
                "headers": {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) FlowCue", "Cache-Control": "no-cache"},
                "allow_redirects": True,
            }
            if proxy:
                kwargs["proxies"] = {"http": proxy, "https": proxy}
            resp = requests.get(url, **kwargs)
        else:
            resp = http_get(url, timeout=timeout)
    except Exception as e:
        return {"ok": False, "sheet_id": sheet_id, "tab_name": clean_tab, "rows": [], "fetched_at": "", "error": f"连接 Google 表格失败：{e}"}

    sc = int(getattr(resp, "status_code", 0) or 0)
    final_url = str(getattr(resp, "url", "") or "").lower()
    if sc in (401, 403) or "accounts.google.com" in final_url:
        return {"ok": False, "sheet_id": sheet_id, "tab_name": clean_tab, "rows": [], "fetched_at": "", "error": f"无权读取该表格（HTTP {sc}），请设为「知道链接的人可查看」。"}
    if sc == 400:
        return {"ok": False, "sheet_id": sheet_id, "tab_name": clean_tab, "rows": [], "fetched_at": "", "error": f"分页「{clean_tab}」不存在（首次快派时会自动创建）。"}
    if sc != 200:
        return {"ok": False, "sheet_id": sheet_id, "tab_name": clean_tab, "rows": [], "fetched_at": "", "error": f"读取表格失败（HTTP {sc}）。"}

    raw_bytes = getattr(resp, "content", None)
    csv_text = raw_bytes.decode("utf-8", errors="replace") if isinstance(raw_bytes, (bytes, bytearray)) else str(getattr(resp, "text", "") or "")
    parsed = parse_muse_fast_sheet_csv(csv_text, tab_name=clean_tab)

    if http_get is None and not parsed["ok"]:
        try:
            gid = _resolve_sheet_tab_gid(sheet_id, clean_tab, timeout=min(timeout, 15), proxy=proxy)
            if gid:
                import requests
                exp_url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"
                kw2: dict[str, Any] = {
                    "timeout": timeout,
                    "headers": {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) FlowCue", "Cache-Control": "no-cache"},
                    "allow_redirects": True,
                }
                if proxy:
                    kw2["proxies"] = {"http": proxy, "https": proxy}
                r2 = requests.get(exp_url, **kw2)
                if int(getattr(r2, "status_code", 0) or 0) == 200:
                    rb2 = getattr(r2, "content", None)
                    t2 = rb2.decode("utf-8", errors="replace") if isinstance(rb2, (bytes, bytearray)) else str(getattr(r2, "text", "") or "")
                    p2 = parse_muse_fast_sheet_csv(t2, tab_name=clean_tab)
                    if p2["ok"]:
                        parsed = p2
        except Exception:
            pass

    return {
        "ok": parsed["ok"],
        "sheet_id": sheet_id,
        "tab_name": clean_tab,
        "rows": parsed["rows"],
        "fetched_at": datetime.now().strftime("%H:%M:%S") if parsed["ok"] else "",
        "error": parsed["error"],
    }


# ─────────────────────────────────────────────────────────────
# 3. 额度恢复时间解析、本地账本 & 双向账号对账
# ─────────────────────────────────────────────────────────────

def parse_timestamp_str(raw_text: str) -> float:
    s = str(raw_text or "").strip()
    if not s:
        return 0.0
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).timestamp()
        except ValueError:
            continue
    return 0.0


def parse_quota_reset_time(
    raw_text: str,
    *,
    now_ts: float | None = None,
    default_days: int = 7,
) -> tuple[float, bool]:
    """解析表格「额度恢复时间」为 epoch 秒，返回 (reset_ts, parsed_explicitly)。"""
    now_f = float(now_ts if now_ts is not None else time.time())
    fallback = now_f + max(1, int(default_days or 7)) * 86400.0
    s = str(raw_text or "").strip()
    if not s or re.search(r"^(?:未知|unknown|未提供|待定|none|-)$", s, re.IGNORECASE):
        return fallback, False

    m_days = re.search(r"(\d+)\s*(?:天|days?|d)\b", s, re.IGNORECASE)
    if m_days:
        return now_f + max(1, int(m_days.group(1))) * 86400.0, True

    m_hm = re.search(r"(\d+)\s*(?:小时|hours?|hrs?|h)\s*(?:(\d+)\s*(?:分钟?|mins?|minutes?|m))?", s, re.IGNORECASE)
    if m_hm:
        hrs = int(m_hm.group(1) or 0)
        mins = int(m_hm.group(2) or 0)
        if hrs > 0 or mins > 0:
            return now_f + (hrs * 60 + mins) * 60.0, True

    m_iso = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[ T](\d{1,2}):(\d{2}))?", s)
    if m_iso:
        try:
            dt = datetime(
                int(m_iso.group(1)),
                int(m_iso.group(2)),
                int(m_iso.group(3)),
                int(m_iso.group(4) or 9),
                int(m_iso.group(5) or 0),
            )
            return dt.timestamp(), True
        except ValueError:
            pass

    m_cn = re.search(r"(\d{1,2})月(\d{1,2})日(?:\s*(\d{1,2}):(\d{2}))?", s)
    if m_cn:
        ref = datetime.fromtimestamp(now_f)
        try:
            dt = datetime(ref.year, int(m_cn.group(1)), int(m_cn.group(2)), int(m_cn.group(3) or 9), int(m_cn.group(4) or 0))
            if dt.timestamp() < now_f - 3600:
                dt = datetime(ref.year + 1, dt.month, dt.day, dt.hour, dt.minute)
            return dt.timestamp(), True
        except ValueError:
            pass

    return fallback, False


def _ledger_path(root_dir: str | Path) -> Path:
    return Path(root_dir) / ASYNC_DISPATCH_LEDGER_FILENAME


def load_async_dispatch_ledger(root_dir: str | Path | None) -> dict[str, dict[str, Any]]:
    if not root_dir:
        return {}
    p = _ledger_path(root_dir)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_async_dispatch_ledger(root_dir: str | Path, ledger: dict[str, dict[str, Any]]) -> None:
    if not root_dir:
        return
    p = _ledger_path(root_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def upsert_async_dispatch_record(root_dir: str | Path, task_id: str, entry: dict[str, Any]) -> None:
    tid = str(task_id or "").strip()
    if not root_dir or not tid:
        return
    ledger = load_async_dispatch_ledger(root_dir)
    prev = dict(ledger.get(tid) or {}) if isinstance(ledger.get(tid), dict) else {}
    prev.update(entry)
    prev["task_id"] = tid
    ledger[tid] = prev
    save_async_dispatch_ledger(root_dir, ledger)


def reconcile_muse_accounts_from_fast_sheet(
    sheet_rows: list[dict[str, Any]] | None,
    ledger: dict[str, dict[str, Any]] | None = None,
    bm_model=None,
    *,
    timeout_minutes: int = DEFAULT_MUSE_FAST_TIMEOUT_MIN,
    default_cooldown_days: int = 7,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """根据快派回执表 + 本地账本计算：
    - `busy_accounts`: 当前仍有在跑未超时任务（单号单发硬锁）的 `muse_name` 集合（小写）
    - `timed_out_task_ids`: 超过 `timeout_minutes` 仍为 `已派发` 的任务 ID 集合
    - `cooled_accounts` / `uncooled_accounts`: 反向同步到浏览器管理模型的冷却变更列表
    """
    now_f = float(now_ts if now_ts is not None else time.time())
    timeout_sec = max(60.0, float(timeout_minutes or DEFAULT_MUSE_FAST_TIMEOUT_MIN) * 60.0)
    rows = list(sheet_rows or [])
    led = ledger if isinstance(ledger, dict) else {}

    busy_accounts: set[str] = set()
    timed_out_task_ids: set[str] = set()
    account_events: dict[str, list[tuple[tuple[float, int], dict[str, Any]]]] = {}
    sheet_task_states: dict[str, str] = {}

    for r in rows:
        if not isinstance(r, dict):
            continue
        tid = str(r.get("task_id") or "").strip()
        st = str(r.get("status") or "dispatched").strip()
        if tid:
            sheet_task_states[tid] = st
        if st == "void":
            continue
        mn = normalize_muse_name(r.get("assigned_muse") or "")
        mn_low = mn.lower()
        disp_ts = parse_timestamp_str(r.get("dispatched_at") or "")
        if not disp_ts and tid in led:
            disp_ts = float((led.get(tid) or {}).get("dispatched_ts") or 0.0)
        row_no = int(r.get("row_number") or 0)

        if st == "dispatched":
            if disp_ts > 0 and (now_f - disp_ts) >= timeout_sec:
                if tid:
                    timed_out_task_ids.add(tid)
            elif mn_low:
                busy_accounts.add(mn_low)
        elif st in ("done", "failed_quota") and mn_low:
            account_events.setdefault(mn_low, []).append(((disp_ts, row_no), r))

    # 补充检查本地账本中已发单但尚未出现在最新表格快照（或表格仍显示 dispatched）的账号
    for tid, rec in led.items():
        if not isinstance(rec, dict):
            continue
        if tid in sheet_task_states and sheet_task_states[tid] != "dispatched":
            continue
        if tid in timed_out_task_ids:
            continue
        mn_low = normalize_muse_name(rec.get("muse_name") or "").lower()
        if not mn_low:
            continue
        disp_ts = float(rec.get("dispatched_ts") or 0.0) or parse_timestamp_str(rec.get("dispatched_at") or "")
        if rec.get("status") in ("done", "failed", "void"):
            continue
        if disp_ts > 0 and (now_f - disp_ts) >= timeout_sec:
            timed_out_task_ids.add(tid)
        elif rec.get("status") in ("sending", "dispatched"):
            busy_accounts.add(mn_low)

    cooled_accounts: list[str] = []
    uncooled_accounts: list[str] = []
    account_latest: dict[str, dict[str, Any]] = {}
    for mn_low, evs in account_events.items():
        evs.sort(key=lambda x: x[0])
        latest = evs[-1][1]
        display_name = normalize_muse_name(latest.get("assigned_muse") or mn_low)
        account_latest[mn_low] = latest
        st_l = latest.get("status")
        if st_l == "failed_quota":
            reset_ts, explicit = parse_quota_reset_time(
                latest.get("reset_at") or "",
                now_ts=now_f,
                default_days=default_cooldown_days,
            )
            if reset_ts > now_f:
                cooled_accounts.append(display_name)
                if bm_model is not None and callable(getattr(bm_model, "mark_muse_cooldown_by_name", None)):
                    reason = str(latest.get("reason") or "Muse 快派回执：额度已用完").strip()
                    if not explicit and "未知" not in reason:
                        reason = f"{reason}（未明说恢复时间，默认冷却 {default_cooldown_days} 天）"
                    bm_model.mark_muse_cooldown_by_name(display_name, until_ts=reset_ts, reason=reason)
        elif st_l == "done":
            uncooled_accounts.append(display_name)
            if bm_model is not None and callable(getattr(bm_model, "clear_muse_cooldown_by_name", None)):
                bm_model.clear_muse_cooldown_by_name(display_name)

    return {
        "busy_accounts": busy_accounts,
        "timed_out_task_ids": timed_out_task_ids,
        "cooled_accounts": cooled_accounts,
        "uncooled_accounts": uncooled_accounts,
        "account_latest": account_latest,
    }


def _fast_row_matches_segment(row: dict[str, Any], proj_name: str, proj_task_id: str, seg_name: str) -> bool:
    tid = str(row.get("task_id") or "").strip()
    for pk in (proj_name, proj_task_id):
        if pk and (tid.startswith(f"{pk}::{seg_name}::R") or tid == f"{pk}::{seg_name}"):
            return True
    rp = str(row.get("project_name") or "").strip()
    rs = str(row.get("segment_name") or "").strip()
    return bool(rs == seg_name and rp in {k for k in (proj_name, proj_task_id) if k})


def compute_project_muse_fast_status(
    project: dict[str, Any],
    sheet_rows: list[dict[str, Any]] | None,
    ledger: dict[str, dict[str, Any]] | None = None,
    *,
    timeout_minutes: int = DEFAULT_MUSE_FAST_TIMEOUT_MIN,
    now_ts: float | None = None,
) -> dict[str, dict[str, Any]]:
    """计算项目中每个分镜在「极速快派 (Mode B2)」下的最新状态。"""
    now_f = float(now_ts if now_ts is not None else time.time())
    timeout_sec = max(60.0, float(timeout_minutes or DEFAULT_MUSE_FAST_TIMEOUT_MIN) * 60.0)
    rows = list(sheet_rows or [])
    led = ledger if isinstance(ledger, dict) else {}
    proj_name = str(project.get("name") or "").strip()
    proj_dir = str(project.get("dir") or "").strip()
    meta = project.get("meta") if isinstance(project.get("meta"), dict) else {}
    proj_task_id = str(meta.get("task_id") or "").strip()
    tracker = load_download_tracker(proj_dir) if proj_dir else {}

    out: dict[str, dict[str, Any]] = {}
    for seg in (project.get("segments") or []):
        seg_name = str(seg.get("name") or "").strip()
        if not seg_name:
            continue
        matched = [r for r in rows if _fast_row_matches_segment(r, proj_name, proj_task_id, seg_name)]
        matched.sort(key=lambda r: (int(r.get("round") or 1), int(r.get("row_number") or 0)))
        max_round = max((int(r.get("round") or 1) for r in matched), default=0)
        # Also consider local ledger rounds not yet visible in sheet
        for tid_l, rec_l in led.items():
            if not isinstance(rec_l, dict):
                continue
            if str(rec_l.get("project_name") or "") == proj_name and str(rec_l.get("segment_name") or "") == seg_name:
                max_round = max(max_round, parse_round_number(tid_l))

        active_rows = [r for r in matched if r.get("status") != "void"]
        latest = active_rows[-1] if active_rows else None
        is_completed = bool(seg.get("completed"))

        ui_state = "local_done" if is_completed else "not_submitted"
        assigned_muse = ""
        thread_url = ""
        video_url = ""
        reason = ""
        reset_at = ""
        task_id = ""
        row_number = 0
        dispatched_at = ""

        if latest is not None:
            st = str(latest.get("status") or "dispatched")
            task_id = str(latest.get("task_id") or "")
            assigned_muse = normalize_muse_name(latest.get("assigned_muse") or "")
            row_number = int(latest.get("row_number") or 0)
            dispatched_at = str(latest.get("dispatched_at") or "")
            video_url = str(latest.get("video_url") or "")
            reason = str(latest.get("reason") or "")
            reset_at = str(latest.get("reset_at") or "")
            led_rec = led.get(task_id) if isinstance(led.get(task_id), dict) else {}
            thread_url = str(latest.get("thread_url") or led_rec.get("thread_url") or "")

            if st == "done":
                cur_fid = str(latest.get("video_file_id") or "")
                cur_norm = _normalize_media_url(video_url)
                dl_rec = tracker.get(seg_name) if isinstance(tracker.get(seg_name), dict) else {}
                kfids, kurls = _tracker_known_sets(dl_rec)
                same_dl = (cur_fid in kfids) if cur_fid else bool(cur_norm and cur_norm in kurls)
                if not is_completed:
                    ui_state = "ready_to_download"
                elif same_dl:
                    ui_state = "downloaded"
                elif dl_rec:
                    ui_state = "ready_to_download"
                else:
                    ui_state = "local_done"
            elif st == "dispatched":
                disp_ts = parse_timestamp_str(dispatched_at) or float(led_rec.get("dispatched_ts") or 0.0)
                if disp_ts > 0 and (now_f - disp_ts) >= timeout_sec:
                    ui_state = "timed_out"
                else:
                    ui_state = "dispatched"
            else:
                ui_state = st
        elif not is_completed:
            # Check if locally dispatched but sheet not refreshed yet
            for tid_l, rec_l in sorted(led.items(), key=lambda kv: float((kv[1] or {}).get("dispatched_ts") or 0.0)):
                if isinstance(rec_l, dict) and str(rec_l.get("project_name") or "") == proj_name and str(rec_l.get("segment_name") or "") == seg_name:
                    if rec_l.get("status") in ("sending", "dispatched"):
                        task_id = tid_l
                        assigned_muse = normalize_muse_name(rec_l.get("muse_name") or "")
                        thread_url = str(rec_l.get("thread_url") or "")
                        row_number = int(rec_l.get("row_number") or 0)
                        dispatched_at = str(rec_l.get("dispatched_at") or "")
                        disp_ts = float(rec_l.get("dispatched_ts") or 0.0) or parse_timestamp_str(dispatched_at)
                        ui_state = "timed_out" if (disp_ts > 0 and (now_f - disp_ts) >= timeout_sec) else "dispatched"

        out[seg_name] = {
            "ui_state": ui_state,
            "task_id": task_id,
            "assigned_muse": assigned_muse,
            "row_number": row_number,
            "dispatched_at": dispatched_at,
            "thread_url": thread_url,
            "video_url": video_url,
            "reason": reason,
            "reset_at": reset_at,
            "max_round": max_round,
            "next_round": max_round + 1,
            "active_rows": active_rows,
            "latest_active": latest,
        }
    return out


def summarize_muse_fast_projects(
    projects: list[dict[str, Any]],
    sheet_rows: list[dict[str, Any]] | None,
    ledger: dict[str, dict[str, Any]] | None = None,
    *,
    timeout_minutes: int = DEFAULT_MUSE_FAST_TIMEOUT_MIN,
) -> dict[str, int]:
    counts = {
        "total_muse": 0,
        "not_submitted": 0,
        "dispatched": 0,
        "timed_out": 0,
        "ready_to_download": 0,
        "downloaded": 0,
        "local_done": 0,
        "done_no_link": 0,
        "failed_restricted": 0,
        "failed_busy": 0,
        "failed_quota": 0,
        "failed_other": 0,
    }
    for proj in (projects or []):
        smap = compute_project_muse_fast_status(proj, sheet_rows, ledger, timeout_minutes=timeout_minutes)
        for seg in (proj.get("segments") or []):
            if normalize_story_platform(seg.get("platform")) != STORY_PLATFORM_MUSE:
                continue
            counts["total_muse"] += 1
            st = (smap.get(seg["name"]) or {}).get("ui_state", "not_submitted")
            if st in counts:
                counts[st] += 1
    return counts


# ─────────────────────────────────────────────────────────────
# 4. 单号单发 1:1 配对、提示词构建 & 极简骨架表批处理脚本
# ─────────────────────────────────────────────────────────────

def pair_segments_to_idle_muse_profiles(
    candidates: list[dict[str, Any]],
    muse_profiles: list[dict[str, Any]],
    *,
    busy_muse_names: set[str] | None = None,
    bm_model=None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """严格「单号单发」1:1 配对：每个空闲、无冷却、已绑定唯一 `muse_name` 的 Muse 账号最多分配 1 条任务。"""
    busy_set = {normalize_muse_name(x).lower() for x in (busy_muse_names or set()) if normalize_muse_name(x)}
    missing_name: list[dict[str, Any]] = []
    cooling_or_unlogged: list[dict[str, Any]] = []
    busy_profiles: list[dict[str, Any]] = []
    idle_ready: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for p in (muse_profiles or []):
        if not isinstance(p, dict) or not p.get("enabled", True):
            continue
        mn = normalize_muse_name(p.get("muse_name") or "")
        if not mn:
            missing_name.append(p)
            continue
        mn_low = mn.lower()
        if mn_low in seen_names:
            continue
        seen_names.add(mn_low)
        if bm_model is not None and callable(getattr(bm_model, "get_muse_status", None)):
            st_m, _rem, _lu = bm_model.get_muse_status(p, now_ts=now_ts)
            if st_m != "available":
                cooling_or_unlogged.append(p)
                continue
        if mn_low in busy_set:
            busy_profiles.append(p)
            continue
        idle_ready.append(p)

    paired: list[tuple[dict[str, Any], dict[str, Any]]] = []
    unpaired_tasks: list[dict[str, Any]] = []
    for idx, task in enumerate(candidates or []):
        if idx < len(idle_ready):
            paired.append((task, idle_ready[idx]))
        else:
            unpaired_tasks.append(task)
    spare_profiles = idle_ready[len(paired):]

    return {
        "paired": paired,
        "unpaired_tasks": unpaired_tasks,
        "spare_profiles": spare_profiles,
        "idle_ready": idle_ready,
        "busy_profiles": busy_profiles,
        "cooling_or_unlogged": cooling_or_unlogged,
        "missing_name": missing_name,
    }


def build_muse_fast_dispatch_prompt(
    task: dict[str, Any],
    *,
    muse_name: str,
    task_id: str,
    sheet_url: str,
    sheet_tab: str,
    row_number: int,
    cloud_provider: str = DEFAULT_MUSE_CLOUD_PROVIDER,
    r2_upload_url: str = "",
    drive_output_url: str = "",
    uploaded_count: int | None = None,
) -> str:
    """构建 Mode B2 极速快派发给 Muse 的完整执行指令（写死任务编号/行号/唯一署名/严格 4 态回执）。"""
    raw_prompt = str(task.get("prompt") or task.get("text") or "").strip()
    dur = max(4, min(30, int(task.get("duration") or 10)))
    ratio = str(task.get("aspect_ratio") or "9:16").strip() or "9:16"
    orient_word = "横屏" if ratio == "16:9" else ("方屏" if ratio == "1:1" else "竖屏")
    img_cnt = int(uploaded_count if uploaded_count is not None else len(task.get("images") or task.get("reference_images") or []))
    is_assets = str(task.get("input_source") or "").lower() == "assets"

    ref_line = (
        f"严格按顺序使用本次同时上传的 {img_cnt} 张参考图（依次对应 @image1..@image{img_cnt}）"
        if img_cnt > 0
        else "按下方视频提示词直接生成"
    )
    green_line = "，自动忽略参考图中的纯绿幕背景并自然融合实景光影" if is_assets else ""

    clean_provider = "google_drive" if str(cloud_provider or "").lower() == "google_drive" else "cloudflare_r2"
    if clean_provider == "cloudflare_r2":
        upload_block = (
            "### 第 2 步：上传成品视频至 Cloudflare R2（无需登录任何账号）\n"
            "视频生成成功后，直接把本地 `.mp4` 文件用以下一次性签名命令上传（有效期 12 小时，24 小时后自动清理）：\n"
            "```bash\n"
            f'curl -fsS -X PUT -H "Content-Type: video/mp4" --data-binary "@<你的视频文件路径.mp4>" "{r2_upload_url}"\n'
            "```\n"
            "上传成功后接口会返回 JSON，提取其中的 **`download_url`** 字段作为填表用的「成品视频链接」。"
            "（如果 PUT 不便，也可改用 `curl -fsS -F \"file=@<你的视频文件路径.mp4>\" \"<同一链接>\"`。）"
        )
    else:
        drive_url = str(drive_output_url or "").strip() or "（请上传到团队指定的 Google Drive 成品目录）"
        upload_block = (
            "### 第 2 步：上传成品视频至 Google Drive\n"
            f"- 将生成的 `.mp4` 命名为 `{task_id.replace('::', '_')}.mp4`，上传至以下云端目录：\n"
            f"  {drive_url}\n"
            "- 确保该文件权限为「知道链接的人可查看（查看者）」，获取**单个视频文件直链**（`/file/d/.../view`，勿填文件夹链接）。"
        )

    row_hint = f"第 **{row_number}** 行" if int(row_number or 0) > 0 else f"「任务ID」= `{task_id}` 的那一行"
    return (
        "【系统派单执行指令（严禁把本区块任何文字写入视频画面、字幕或台词）】\n"
        f"- 你的唯一署名（Muse名称）：**`{muse_name}`**\n"
        f"- 本次唯一任务ID：**`{task_id}`**\n"
        f"- 回执 Google 表格：{sheet_url}\n"
        f"- 目标工作表（分页）：**`{sheet_tab}`**\n"
        f"- 你的专属回执位置：**{row_hint}**（**严禁修改其他任何行，严禁上传 .xlsx 覆盖整表！**）\n\n"
        "### 第 1 步：立即生成视频\n"
        f"- 立即调用视频生成工具，{ref_line}{green_line}，生成 **1 条 {ratio} {orient_word}、时长 {dur} 秒**的高清真人实拍视频，无字幕、无水印、无角标、无背景音乐。\n"
        "- 全程不要停下来向我请示或确认，直接一口气做到第 3 步填表完成。\n\n"
        f"{upload_block}\n\n"
        "### 第 3 步：严格按以下 4 种状态之一更新你的专属行（只改 `状态` / `成品视频链接` / `原因详情` / `额度恢复时间` 四列）\n"
        f"请定位 `{sheet_tab}` 中 {row_hint}（核对「任务ID」必须为 `{task_id}`）：\n"
        "1. **成功出片并上传完成**：\n"
        "   - `状态`：`已完成`\n"
        "   - `成品视频链接`：上一步获得的单个视频下载直链\n"
        "   - `原因详情`：留空（或简写时长/分辨率）｜`额度恢复时间`：留空\n"
        "2. **因提示词或参考图触发平台内容限制**：\n"
        "   - `状态`：`失败-受限`\n"
        "   - `成品视频链接`：留空\n"
        "   - `原因详情`：明确写清是提示词还是参考图受限及平台提示原文｜`额度恢复时间`：留空\n"
        "3. **服务器繁忙 / 网络过载无法生成**：\n"
        "   - `状态`：`失败-繁忙`\n"
        "   - `成品视频链接`：留空\n"
        "   - `原因详情`：明确说明服务器繁忙/超时原因｜`额度恢复时间`：留空\n"
        "4. **账号本周/每日额度已用完**：\n"
        "   - `状态`：`失败-无额度`\n"
        "   - `成品视频链接`：留空\n"
        "   - `原因详情`：明说本周/今日额度已用完\n"
        "   - `额度恢复时间`：**严格按 `YYYY-MM-DD HH:MM` 格式填写恢复时间**（若页面确实未显示则填 `未知`）\n\n"
        "【视频生成提示词】\n"
        f"{raw_prompt}"
    )


def build_fast_skeleton_batch_and_ps1(
    paired_entries: list[dict[str, Any]],
    *,
    sheet_id: str,
    sheet_tab: str = DEFAULT_MUSE_FAST_SHEET_TAB,
    batch_root_dir: str | Path = "",
    write_files: bool = True,
) -> dict[str, Any]:
    """生成极简 10 列骨架预写入清单与自包含 Windows PowerShell 5.1 脚本（0 图片上传！）。"""
    clean_sid = extract_spreadsheet_id(sheet_id) or str(sheet_id or "").strip()
    clean_tab = str(sheet_tab or DEFAULT_MUSE_FAST_SHEET_TAB).strip() or DEFAULT_MUSE_FAST_SHEET_TAB
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    batch_id = f"fast_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

    rows_payload: list[dict[str, Any]] = []
    void_rows: list[dict[str, Any]] = []
    seen_void: set[tuple[int, str]] = set()
    for ent in (paired_entries or []):
        tid = str(ent.get("task_id") or "").strip()
        pname = str(ent.get("project_name") or "").strip()
        sname = str(ent.get("segment_name") or "").strip()
        mname = normalize_muse_name(ent.get("muse_name") or "")
        if not tid or not mname:
            continue
        prefilled = [
            tid,
            pname,
            sname,
            mname,
            now_str,
            "已派发",
            "",
            "",
            "",
            "",
        ]
        rows_payload.append({
            "task_id": tid,
            "project_name": pname,
            "segment_name": sname,
            "muse_name": mname,
            "dispatched_at": now_str,
            "row_values": prefilled,
        })
        for vr in (ent.get("void_rows") or []):
            rno = int(vr.get("row_number") or 0)
            rtid = str(vr.get("task_id") or "").strip()
            vk = (rno, rtid)
            if rno > 0 and rtid and vk not in seen_void:
                seen_void.add(vk)
                void_rows.append({"row_number": rno, "task_id": rtid, "replaced_by": tid})

    base_dir = Path(str(batch_root_dir)) if str(batch_root_dir or "").strip() else Path(".")
    batch_dir = base_dir / FAST_SKELETON_SUBDIR
    manifest_path = batch_dir / FAST_SKELETON_MANIFEST_FILENAME
    script_path = batch_dir / FAST_SKELETON_SCRIPT_FILENAME
    result_path = batch_dir / FAST_SKELETON_RESULT_FILENAME

    manifest = {
        "schema": "flowcue_muse_fast_skeleton_v1",
        "batch_id": batch_id,
        "generated_at": now_str,
        "sheet_id": clean_sid,
        "sheet_tab": clean_tab,
        "headers": list(MUSE_FAST_SHEET_HEADERS),
        "void_rows": void_rows,
        "items": rows_payload,
    }

    mp_q = _ps_quote(str(manifest_path))
    rp_q = _ps_quote(str(result_path))
    ps_lines = [
        "# Auto-generated by FlowCue (flowcue_muse_fast_skeleton_v1)",
        "$ErrorActionPreference = 'Continue'",
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8",
        "$OutputEncoding = [System.Text.Encoding]::UTF8",
        "$utf8 = New-Object System.Text.UTF8Encoding($false)",
        "Add-Type -AssemblyName System.Web.Extensions",
        "$script:_jsonSer = New-Object System.Web.Script.Serialization.JavaScriptSerializer",
        "$script:_jsonSer.MaxJsonLength = 33554432",
        f"$manifestPath = {mp_q}",
        f"$resultPath = {rp_q}",
        "function _FromJson([string]$t) { if ([string]::IsNullOrWhiteSpace($t)) { return $null }; return $script:_jsonSer.DeserializeObject($t.TrimStart([char]0xFEFF).Trim()) }",
        "function _WriteAtomic([string]$p, [string]$c) { $tmp = \"$p.tmp\"; [System.IO.File]::WriteAllText($tmp, $c, $utf8); Move-Item -LiteralPath $tmp -Destination $p -Force }",
        "function _FmtRange([string]$tab, [string]$a1) { if ($tab -match '[^a-zA-Z0-9_\\u4e00-\\u9fff]') { $q = $tab.Replace(\"'\", \"''\"); return \"'${q}'!${a1}\" }; return \"${tab}!${a1}\" }",
        "function _Fail([string]$msg) { $res = @{ ok = $false; error = $msg; row_map = @{}; written_count = 0; voided_count = 0 }; _WriteAtomic $resultPath (ConvertTo-Json $res -Depth 6); Write-Error $msg; exit 1 }",
        "$manifest = _FromJson ([System.IO.File]::ReadAllText($manifestPath, $utf8))",
        "$sid = [string]$manifest['sheet_id']",
        "$tab = [string]$manifest['sheet_tab']",
        "$headers = @($manifest['headers'])",
        "$items = @($manifest['items'])",
        "$voidRows = @($manifest['void_rows'])",
        "if (-not $sid) { _Fail 'Missing sheet_id' }",
        "$rngAll = _FmtRange $tab 'A:J'",
        "$rawGet = gsheets readonly get $sid $rngAll --json 2>&1",
        "if ($LASTEXITCODE -ne 0) {",
        "    $null = gsheets mutate add-sheet $sid --title $tab 2>&1",
        "    $rawGet = gsheets readonly get $sid $rngAll --json 2>&1",
        "}",
        "$existingRows = @()",
        "if ($LASTEXITCODE -eq 0 -and $rawGet) {",
        "    try {",
        "        $obj = _FromJson (($rawGet -join \"`n\"))",
        "        if ($null -ne $obj -and $obj.ContainsKey('values')) { $existingRows = @($obj['values']) }",
        "    } catch { $existingRows = @() }",
        "}",
        "$needHeader = ($existingRows.Count -eq 0 -or (@($existingRows[0]).Count -eq 0))",
        "$startRow = if ($needHeader) { 2 } else { $existingRows.Count + 1 }",
        "$ops = New-Object System.Collections.ArrayList",
        "if ($needHeader) {",
        "    [void]$ops.Add(@{ range = (_FmtRange $tab 'A1:J1'); values = @(,$headers) })",
        "}",
        "$voidedCount = 0",
        "foreach ($vr in $voidRows) {",
        "    $rno = [int]$vr['row_number']",
        "    $rtid = [string]$vr['task_id']",
        "    if ($rno -ge 2 -and $rno -le $existingRows.Count) {",
        "        $curRow = @($existingRows[$rno - 1])",
        "        $curTid = if ($curRow.Count -ge 1) { [string]$curRow[0] } else { '' }",
        "        if (-not $rtid -or $curTid -eq $rtid) {",
        "            [void]$ops.Add(@{ range = (_FmtRange $tab \"F${rno}\"); values = @(,@('已作废(重派)')) })",
        "            $voidedCount++",
        "        }",
        "    }",
        "}",
        "$rowMap = @{}",
        "$newValues = New-Object System.Collections.ArrayList",
        "$rIdx = $startRow",
        "foreach ($it in $items) {",
        "    $tid = [string]$it['task_id']",
        "    $rv = @($it['row_values'])",
        "    [void]$newValues.Add($rv)",
        "    $rowMap[$tid] = $rIdx",
        "    $rIdx++",
        "}",
        "$endRow = $startRow + $newValues.Count - 1",
        "if ($newValues.Count -gt 0) {",
        "    $wrRange = _FmtRange $tab \"A${startRow}:J${endRow}\"",
        "    [void]$ops.Add(@{ range = $wrRange; values = @($newValues) })",
        "}",
        "$opsPath = \"$manifestPath.ops.json\"",
        "$opsPayload = @{ value_input = 'RAW'; data = @($ops) }",
        "_WriteAtomic $opsPath (ConvertTo-Json $opsPayload -Depth 8 -Compress)",
        "$rawBatch = gsheets mutate batch $sid -f $opsPath --value-input RAW 2>&1",
        "if ($LASTEXITCODE -ne 0) {",
        "    # Fallback to append if sheet grid limit reached",
        "    $rawApp = gsheets mutate append $sid (_FmtRange $tab 'A:J') --values-json (ConvertTo-Json @($newValues) -Depth 6 -Compress) --value-input RAW 2>&1",
        "    if ($LASTEXITCODE -ne 0) { _Fail \"gsheets write failed: $($rawBatch -join ' ') | $($rawApp -join ' ')\" }",
        "}",
        "Remove-Item -LiteralPath $opsPath -ErrorAction SilentlyContinue",
        "$result = @{",
        "    ok = $true",
        "    batch_id = [string]$manifest['batch_id']",
        "    sheet_id = $sid",
        "    sheet_tab = $tab",
        "    written_count = $newValues.Count",
        "    voided_count = $voidedCount",
        "    start_row = $startRow",
        "    end_row = $endRow",
        "    row_map = $rowMap",
        "}",
        "_WriteAtomic $resultPath (ConvertTo-Json $result -Depth 6)",
        "Write-Host \"FAST_SKELETON_OK written=$($newValues.Count) voided=$voidedCount range=A${startRow}:J${endRow}\"",
    ]
    script_code = "\n".join(ps_lines)

    if write_files and rows_payload:
        batch_dir.mkdir(parents=True, exist_ok=True)
        tmp_m = manifest_path.with_suffix(".tmp")
        tmp_m.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_m, manifest_path)
        tmp_s = script_path.with_suffix(".tmp")
        # CRITICAL: UTF-8 BOM for Windows PowerShell 5.1 Chinese parsing
        tmp_s.write_text(script_code, encoding="utf-8-sig")
        os.replace(tmp_s, script_path)

    return {
        "batch_id": batch_id,
        "batch_dir": str(batch_dir),
        "manifest": manifest,
        "manifest_path": str(manifest_path),
        "script_path": str(script_path),
        "script_code": script_code,
        "result_path": str(result_path),
        "written_count": len(rows_payload),
        "voided_count": len(void_rows),
    }


def make_fast_task_id(project_name: str, segment_name: str, round_no: int = 1, project_task_id: str = "") -> str:
    return make_task_id(project_name, segment_name, round_no=round_no, project_task_id=project_task_id)
