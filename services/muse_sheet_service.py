# -*- coding: utf-8 -*-
"""
Muse Google 表格 + Google Drive 协同服务 (services/muse_sheet_service.py)。

方案 A（免 OAuth 密钥、0 AI 额度读表与下载）：
  - 写操作（上传参考图 + 写入/更新表格行）：由 FlowCue 生成清单 JSON，交由内置 Antigravity CLI (`agy`)
    调用已登录的 `gdrive` 与 `gsheets` 插件执行；
  - 读操作（刷新表格进度 / 可选定时轮询）：由软件直接通过 `requests` 读取用户配置的 Google 表格 CSV 导出
    （要求用户自行将表格设为「知道链接的人可查看（查看者）」）；
  - 下载（单条 / 一键批量拉取成品）：复用 `services/ref_video_downloader.py` 的 Google Drive 直连下载
    （自动跳过大文件确认页、拦截 HTML 登录页、FFmpeg/OpenCV 坏片校验），保留原始 MP4 不重编码；
    如本地已有旧片，先无损备份至 `<项目目录>/videos/返修/` 再原子落盘。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from models.story_project_model import (
    MUSE_DEFAULT_DURATION,
    MUSE_MAX_REF_IMAGES,
    STORY_PLATFORM_MUSE,
    normalize_story_platform,
)
from services.ref_video_downloader import (
    DownloadCancelledError,
    _download_direct_media,
    _download_gdrive,
    _is_html_file,
    _probe_video_health,
    classify_ref_url,
    extract_gdrive_file_id,
)

MUSE_SHEET_TEMPLATE_ID = "1UR9vEAZly1sG2roIC-Wt3k1eQZVMDv7rFYULhmFTkVI"
MUSE_SHEET_TEMPLATE_URL = f"https://docs.google.com/spreadsheets/d/{MUSE_SHEET_TEMPLATE_ID}/edit"
DEFAULT_MUSE_SHEET_TAB = "故事视频"
MIN_VALID_VIDEO_BYTES = 50 * 1024  # 50 KB
DOWNLOAD_TRACKER_FILENAME = "_muse_sheet_downloads.json"
SUBMIT_MANIFEST_FILENAME = "_muse_sheet_submit.json"
SUBMIT_RESULT_FILENAME = "_muse_sheet_result.json"
SUBMIT_BATCH_SUBDIR = ".muse_submit_batch"
SUBMIT_BATCH_MANIFEST_FILENAME = "_muse_sheet_submit_batch.json"
SUBMIT_BATCH_SCRIPT_FILENAME = "_muse_batch_upload_and_write.ps1"
SUBMIT_BATCH_RESULT_FILENAME = "_muse_sheet_batch_result.json"
IMAGE_URL_CACHE_FILENAME = "_muse_image_cache.json"

MUSE_SHEET_HEADERS = (
    "子任务编号",
    "所属故事主任务",
    "段落类型",
    "时长(秒)",
    "参考图链接清单（按@image1..@imageN顺序）",
    "完整视频提示词（唯一Prompt）",
    "分配给（Muse）",
    "领取人",
    "领取时间",
    "进度",
    "成品视频链接（单段独立视频链接）",
    "质检状态",
    "不合格问题（供组长改图/改词重派）",
    "修改/重做视频链接",
    "上传目录ID（仅供上传定位，勿填K列）",
    "视频语音转录文案（无对白填无对白）",
    "标准对白文案（西语/指定语，无对白填无对白）",
    "字幕相似度(%)",
    "字幕核对结论",
    "剪辑备忘（后期剪辑留用）",
    "返修历史归档（旧版N列链接与历次意见）",
)

HEADER_SCAN_MAX_ROWS = 10

# 规范字段名 -> 允许的表头别名（同时匹配「原文去空格」与「去除括号说明后的主名称」，兼顾新版 21 列与旧版 17 列）
_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "task_id": ("子任务编号", "任务id", "taskid", "task_id", "任务编号", "分镜编号", "id"),
    "project_name": ("所属故事主任务", "所属主任务", "故事主任务", "项目名", "项目名称", "任务名", "project", "project_name"),
    "segment_name": ("分镜名", "分镜名称", "分镜目录名", "分镜", "segment", "segment_name"),
    "segment_type": ("段落类型", "分镜类型", "类型", "segment_type"),
    "round_label": ("轮次", "返修轮次", "round"),
    "aspect_ratio": ("尺寸", "比例", "宽高比", "aspect_ratio", "ratio"),
    "duration": ("时长", "时长(秒)", "时长（秒）", "秒数", "duration"),
    "model_name": ("指定模型", "模型", "model", "model_name"),
    "ref_images": ("参考图链接清单", "参考图清单", "ref_images"),
    "folder_url": ("素材链接", "参考图链接", "图片链接", "素材文件夹链接", "folder_url", "assets_url"),
    "image_order": ("图序清单", "参考图顺序", "图序", "图片顺序", "image_order"),
    "prompt": ("完整视频提示词", "视频提示词", "提示词", "描述词", "prompt"),
    "assigned_to": ("分配给", "指派给", "assigned_to"),
    "assignee": ("领取人", "制作人", "执行人", "成员", "assignee"),
    "updated_at": ("领取时间", "更新时间", "交单时间", "updated_at"),
    "submitted_at": ("提交时间", "派单时间", "submitted_at"),
    "status_raw": ("进度", "状态", "status"),
    "video_url": ("成品视频链接", "成品链接", "成片链接", "交付链接", "结果链接", "视频链接", "video_url"),
    "qc_status": ("质检状态", "审核状态", "qc_status"),
    "fail_note": ("不合格问题", "失败/备注", "失败原因", "fail_note"),
    "rework_video_url": ("修改/重做视频链接", "修改视频链接", "重做视频链接", "修改链接", "返修视频链接", "返修链接", "rework_video_url"),
    "upload_dir_id": ("上传目录id", "上传目录", "upload_dir_id"),
    "transcript": ("视频语音转录文案", "语音转录文案", "转录文案", "transcript"),
    "standard_dialogue": ("标准对白文案", "标准对白", "对白文案", "standard_dialogue"),
    "subtitle_similarity": ("字幕相似度", "相似度", "subtitle_similarity"),
    "subtitle_conclusion": ("字幕核对结论", "字幕结论", "subtitle_conclusion"),
    "edit_memo": ("剪辑备忘", "剪辑备注", "edit_memo"),
    "rework_history": ("返修历史归档", "历史归档", "rework_history"),
    "notes": ("注意事项", "备注要求", "返修要求", "notes"),
}

# 兜底前缀匹配（按更长/更具体优先，严禁按列号位置兜底以防删增/调序列导致串列！）
_HEADER_PREFIX_RULES: tuple[tuple[str, str], ...] = (
    ("返修历史归档", "rework_history"),
    ("修改/重做视频", "rework_video_url"),
    ("修改视频链接", "rework_video_url"),
    ("重做视频链接", "rework_video_url"),
    ("返修视频链接", "rework_video_url"),
    ("成品视频链接", "video_url"),
    ("参考图链接清单", "ref_images"),
    ("完整视频提示词", "prompt"),
    ("视频语音转录", "transcript"),
    ("标准对白文案", "standard_dialogue"),
    ("字幕核对结论", "subtitle_conclusion"),
    ("字幕相似度", "subtitle_similarity"),
    ("不合格问题", "fail_note"),
    ("上传目录id", "upload_dir_id"),
    ("所属故事主任务", "project_name"),
    ("子任务编号", "task_id"),
    ("剪辑备忘", "edit_memo"),
    ("质检状态", "qc_status"),
    ("段落类型", "segment_type"),
)

_HTTP_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_DRIVE_FOLDER_URL_RE = re.compile(r"https?://drive\.google\.com/drive/(?:u/\d+/)?folders/[a-zA-Z0-9_-]{10,}[^\s\"'<>]*", re.IGNORECASE)


def extract_spreadsheet_id(url_or_id: str | None) -> str:
    """从 Google Sheets URL 或纯 ID 中提取 Spreadsheet ID。"""
    text = str(url_or_id or "").strip().strip('"').strip("'")
    if not text:
        return ""
    m = re.search(r"/spreadsheets/d/([a-zA-Z0-9_-]{15,})", text)
    if m:
        return m.group(1)
    if re.fullmatch(r"[a-zA-Z0-9_-]{20,}", text):
        return text
    return ""


def extract_drive_folder_id(url_or_id: str | None) -> str:
    """从 Google Drive 文件夹 URL 或纯 ID 中提取 Folder ID。"""
    text = str(url_or_id or "").strip().strip('"').strip("'")
    if not text:
        return ""
    for pat in (
        r"/folders/([a-zA-Z0-9_-]{10,})",
        r"[?&]id=([a-zA-Z0-9_-]{10,})",
    ):
        m = re.search(pat, text)
        if m:
            return m.group(1)
    if re.fullmatch(r"[a-zA-Z0-9_-]{15,}", text):
        return text
    return ""


def build_csv_export_url(sheet_id: str, tab_name: str = DEFAULT_MUSE_SHEET_TAB) -> str:
    """构造 Google Sheets 公开只读 CSV 导出地址（显式指定 headers=1，避免 gviz 误将多行数据并入表头行）。"""
    clean_id = extract_spreadsheet_id(sheet_id) or str(sheet_id or "").strip()
    clean_tab = str(tab_name or DEFAULT_MUSE_SHEET_TAB).strip() or DEFAULT_MUSE_SHEET_TAB
    return (
        f"https://docs.google.com/spreadsheets/d/{clean_id}/gviz/tq"
        f"?tqx=out:csv&headers=1&sheet={quote(clean_tab, safe='')}"
    )


def extract_first_http_url(text: str | None) -> str:
    """从单元格文本中提取首个 http(s) 链接（兼容用户粘贴了前缀说明或括号）。"""
    raw = str(text or "").strip()
    if not raw:
        return ""
    m = _HTTP_URL_RE.search(raw)
    if not m:
        return ""
    return m.group(0).rstrip(").;,")


def parse_round_number(task_id: str = "", round_label: str = "") -> int:
    """解析轮次整数（如 R1 -> 1, R2 -> 2；默认 1）。"""
    for src in (str(round_label or "").strip(), str(task_id or "").strip()):
        if not src:
            continue
        m = re.search(r"(?:^|::|[^a-zA-Z0-9])[rR](\d+)$", src)
        if m:
            return max(1, int(m.group(1)))
        if src.isdigit():
            return max(1, int(src))
    return 1


def make_task_id(
    project_name: str,
    segment_name: str,
    round_no: int = 1,
    project_task_id: str = "",
) -> str:
    """生成全局唯一任务 ID（优先复用项目已有任务编号前缀/全名）。"""
    proj_key = str(project_task_id or "").strip() or str(project_name or "").strip()
    seg_key = str(segment_name or "").strip()
    return f"{proj_key}::{seg_key}::R{max(1, int(round_no))}"


def normalize_sheet_row_status(
    raw_status: str | None,
    video_url: str = "",
    *,
    rework_video_url: str = "",
    qc_status: str = "",
) -> str:
    """将表格进度/状态列归一化为 pending / running / rework / done / failed / void。

    规则：
    - 若未标作废/失败/待修改，且「修改/重做视频链接」或「成品视频链接」已填入有效 http(s) 链接，则视为 done；
    - 若进度为「待修改/待返修/重做」，或质检状态为「不合格/待修改」且尚未填「修改/重做视频链接」，归为 rework，
      避免软件误把旧版成品链接重新当成可下载成品。
    """
    s = str(raw_status or "").strip().lower()
    qc = str(qc_status or "").strip().lower()
    rw_url = extract_first_http_url(rework_video_url)
    url = rw_url or extract_first_http_url(video_url)
    if any(k in s for k in ("作废", "替换", "取消", "void", "cancel", "supersed")):
        return "void"
    if any(k in s for k in ("失败", "错误", "拦截", "违规", "error", "fail", "reject")):
        return "failed"
    if any(k in s for k in ("待修改", "待返修", "重做", "打回", "rework")):
        return "rework"
    if any(k in s for k in ("已修改", "已完成", "完成", "已出片", "已交", "已交付", "done", "success", "complete")):
        if ("已修改" not in s) and (not rw_url) and any(k in qc for k in ("不合格", "待修改", "待返修", "打回")):
            return "rework"
        return "done"
    if any(k in s for k in ("生成", "进行", "制作", "已领", "处理", "running", "working", "claim")):
        return "done" if url else "running"
    if url and (not qc or not any(k in qc for k in ("不合格", "待修改", "打回")) or bool(rw_url)):
        return "done"
    return "pending"


def _norm_header(cell: str) -> str:
    cleaned = re.sub(r"[\u200b\u200c\u200d\u2060\ufeff]+", "", str(cell or ""))
    return re.sub(r"\s+", "", cleaned).strip().lower()


def _looks_like_merged_gviz_header(headers: list[str], col_map: dict[str, int]) -> bool:
    """识别 Google gviz 未锁死表头时将多行数据并入表头行的异常特征。"""
    if not headers or not col_map:
        return False
    # 正常表头均较短；若核心列表头超过 80 字且含空格拼接，或核心列已命中但丢失 status_raw 且任意表头含 T000xxx/::R1 特征，判定为异常合并
    for key in ("task_id", "project_name", "status_raw", "duration", "assignee"):
        idx = col_map.get(key)
        if idx is None or idx >= len(headers):
            continue
        txt = str(headers[idx] or "").strip()
        if len(txt) > 64 and (" " in txt or "\n" in txt):
            return True
    if "task_id" in col_map and "status_raw" not in col_map:
        joined = " ".join(str(h or "") for h in headers[:12])
        if re.search(r"::R\d+\b|https?://drive\.google\.com/", joined, re.IGNORECASE):
            return True
    return False


def _resolve_sheet_tab_gid(
    sheet_id: str,
    tab_name: str,
    *,
    timeout: int = 15,
    proxy: str = "",
) -> str:
    """通过公开 htmlview 解析指定工作表分页名对应的 gid，供 export?format=csv 兜底使用。"""
    import requests

    hv_url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/htmlview"
    kwargs: dict[str, Any] = {
        "timeout": timeout,
        "headers": {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) FlowCue", "Cache-Control": "no-cache"},
        "allow_redirects": True,
    }
    if proxy:
        kwargs["proxies"] = {"http": proxy, "https": proxy}
    resp = requests.get(hv_url, **kwargs)
    if int(getattr(resp, "status_code", 0) or 0) != 200:
        return ""
    html = str(getattr(resp, "text", "") or "")
    target = str(tab_name or "").strip()
    for m in re.finditer(r'name:\s*"([^"]+)"[^}]*?gid:\s*"?(\d+)"?', html):
        if m.group(1).strip() == target:
            return m.group(2)
    for m in re.finditer(r"gid=(\d+)[^>]*>([^<]+)<", html):
        if m.group(2).strip() == target:
            return m.group(1)
    return ""


def _norm_header_base(cell: str) -> str:
    full = _norm_header(cell)
    return re.sub(r"[（(][^）)]*[）)]", "", full).strip()


def _build_col_map(header_row: list[str]) -> tuple[dict[str, int], int]:
    """根据表头行纯按名称构建列索引映射，返回 (col_map, matched_count)（绝不做列号位置兜底）。"""
    col_map: dict[str, int] = {}
    used_cols: set[int] = set()
    normed = [(_norm_header(c), _norm_header_base(c)) for c in header_row]

    # 第 1 轮：精确匹配（优先完整名，其次去括号主名）
    for idx, (full, base) in enumerate(normed):
        if not full:
            continue
        for key, aliases in _HEADER_ALIASES.items():
            if key in col_map:
                continue
            if full in aliases or (base and base in aliases):
                col_map[key] = idx
                used_cols.add(idx)
                break

    # 第 2 轮：对尚未命中的列做长前缀匹配（兼容用户在表头后追加说明文字）
    for idx, (full, base) in enumerate(normed):
        if idx in used_cols or not base:
            continue
        for prefix, key in _HEADER_PREFIX_RULES:
            if key in col_map:
                continue
            if base.startswith(prefix) or full.startswith(prefix):
                col_map[key] = idx
                used_cols.add(idx)
                break

    # 仅在仍无 fail_note 时接受裸「备注」列
    if "fail_note" not in col_map:
        for idx, (_full, base) in enumerate(normed):
            if idx not in used_cols and base == "备注":
                col_map["fail_note"] = idx
                used_cols.add(idx)
                break

    return col_map, len(col_map)


def _detect_header_row(raw_rows: list[list[str]]) -> tuple[int, dict[str, int], int]:
    """在前 HEADER_SCAN_MAX_ROWS 行中自动定位表头行（允许用户在表头上方增删空行或标题行）。"""
    best_idx = 0
    best_map: dict[str, int] = {}
    best_score = -1
    limit = min(len(raw_rows), HEADER_SCAN_MAX_ROWS)
    for r_idx in range(limit):
        row = raw_rows[r_idx]
        if not any(str(c or "").strip() for c in row):
            continue
        cmap, cnt = _build_col_map(row)
        has_id = "task_id" in cmap
        has_core = any(k in cmap for k in ("status_raw", "video_url", "rework_video_url", "project_name"))
        score = cnt * 10 + (5 if has_id else 0) + (3 if has_core else 0)
        if score > best_score:
            best_score = score
            best_idx = r_idx
            best_map = cmap
    return best_idx, best_map, len(best_map)


def parse_muse_sheet_csv(csv_text: str, tab_name: str = DEFAULT_MUSE_SHEET_TAB) -> dict[str, Any]:
    """纯按表头名称解析 Google Sheets 导出的 CSV 文本（增删/调序列或表头上方插行均安全）。"""
    text = str(csv_text or "").lstrip("\ufeff")
    stripped = text.lstrip().lower()
    if stripped.startswith(("<!doctype html", "<html", "<head", "<?xml")):
        return {
            "ok": False,
            "rows": [],
            "headers": [],
            "header_row_index": 0,
            "col_map": {},
            "error": (
                "读取表格时返回了网页/登录页而非 CSV 数据："
                "请确认该 Google 表格已设为「知道链接的人可查看（查看者）」，且链接有效。"
            ),
        }
    if not text.strip():
        return {"ok": True, "rows": [], "headers": [], "header_row_index": 0, "col_map": {}, "error": ""}

    reader = csv.reader(io.StringIO(text))
    raw_rows = list(reader)
    if not raw_rows:
        return {"ok": True, "rows": [], "headers": [], "header_row_index": 0, "col_map": {}, "error": ""}

    header_idx, col_map, matched = _detect_header_row(raw_rows)
    has_primary_id = ("task_id" in col_map) or ("project_name" in col_map and "segment_name" in col_map)
    if matched < 2 or not has_primary_id:
        # 防止 gviz/tq 在分页名不存在时静默回落到第 1 个无关工作表
        return {
            "ok": False,
            "rows": [],
            "headers": [],
            "header_row_index": 0,
            "col_map": {},
            "error": (
                f"工作表「{tab_name}」未识别到标准表头（可能分页名填错导致读到了其他工作表）。"
                f"请确认分页名为「{tab_name}」且包含「子任务编号/任务ID」「所属故事主任务/项目名」「进度/状态」「成品视频链接」等标准表头。"
            ),
        }

    header_cells = [str(c or "").lstrip("\ufeff").strip() for c in raw_rows[header_idx]]

    def _get(row: list[str], key: str) -> str:
        cidx = col_map.get(key)
        if cidx is None or cidx >= len(row):
            return ""
        return str(row[cidx] or "").strip()

    parsed_rows: list[dict[str, Any]] = []
    for offset, row in enumerate(raw_rows[header_idx + 1:], start=1):
        row_num = header_idx + 1 + offset
        if not any(str(c or "").strip() for c in row):
            continue
        task_id = _get(row, "task_id")
        proj_name = _get(row, "project_name")
        seg_name = _get(row, "segment_name")
        if not task_id and not (proj_name and seg_name):
            continue
        round_label = _get(row, "round_label")
        round_no = parse_round_number(task_id, round_label)
        orig_video_url = extract_first_http_url(_get(row, "video_url"))
        rework_video_url = extract_first_http_url(_get(row, "rework_video_url"))
        # 遵循「有 N（修改/重做视频链接）取 N、无 N 取 K（成品视频链接）」原则
        video_url = rework_video_url or orig_video_url
        ref_images_text = _get(row, "ref_images")
        raw_folder_cell = _get(row, "folder_url")
        folder_url = extract_first_http_url(raw_folder_cell)
        if not folder_url and ref_images_text:
            fm = _DRIVE_FOLDER_URL_RE.search(ref_images_text)
            if fm:
                folder_url = fm.group(0).rstrip(").;,")
        qc_status = _get(row, "qc_status")
        status_raw = _get(row, "status_raw")
        status = normalize_sheet_row_status(
            status_raw,
            orig_video_url,
            rework_video_url=rework_video_url,
            qc_status=qc_status,
        )
        assignee = _get(row, "assignee") or _get(row, "assigned_to")
        raw_by_header = {
            h: (str(row[i] or "").strip() if i < len(row) else "")
            for i, h in enumerate(header_cells)
            if h
        }
        parsed_rows.append({
            "row_number": row_num,
            "task_id": task_id,
            "project_name": proj_name,
            "segment_name": seg_name,
            "segment_type": _get(row, "segment_type"),
            "round": round_no,
            "round_label": round_label or f"R{round_no}",
            "aspect_ratio": _get(row, "aspect_ratio"),
            "duration": _get(row, "duration"),
            "model_name": _get(row, "model_name"),
            "ref_images_text": ref_images_text,
            "folder_url": folder_url,
            "image_order": _get(row, "image_order"),
            "prompt": _get(row, "prompt"),
            "notes": _get(row, "notes"),
            "submitted_at": _get(row, "submitted_at"),
            "status_raw": status_raw,
            "status": status,
            "assigned_to": _get(row, "assigned_to"),
            "assignee": assignee,
            "updated_at": _get(row, "updated_at"),
            "orig_video_url": orig_video_url,
            "rework_video_url": rework_video_url,
            "video_url": video_url,
            "video_file_id": extract_gdrive_file_id(video_url) if video_url else "",
            "qc_status": qc_status,
            "fail_note": _get(row, "fail_note"),
            "upload_dir_id": _get(row, "upload_dir_id"),
            "transcript": _get(row, "transcript"),
            "standard_dialogue": _get(row, "standard_dialogue"),
            "subtitle_similarity": _get(row, "subtitle_similarity"),
            "subtitle_conclusion": _get(row, "subtitle_conclusion"),
            "edit_memo": _get(row, "edit_memo"),
            "rework_history": _get(row, "rework_history"),
            "raw_by_header": raw_by_header,
        })
    return {
        "ok": True,
        "rows": parsed_rows,
        "headers": header_cells,
        "header_row_index": header_idx + 1,
        "col_map": col_map,
        "error": "",
    }


def fetch_muse_sheet_rows(
    sheet_url_or_id: str,
    tab_name: str = DEFAULT_MUSE_SHEET_TAB,
    *,
    timeout: int = 20,
    proxy: str = "",
    http_get: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """直连拉取公开只读 Google 表格中的 Muse 故事任务行（0 AI 额度，无需 OAuth 密钥）。"""
    sheet_id = extract_spreadsheet_id(sheet_url_or_id)
    clean_tab = str(tab_name or DEFAULT_MUSE_SHEET_TAB).strip() or DEFAULT_MUSE_SHEET_TAB
    if not sheet_id:
        return {
            "ok": False,
            "sheet_id": "",
            "tab_name": clean_tab,
            "rows": [],
            "fetched_at": "",
            "error": "尚未配置有效的 Google 表格链接或 ID，请先在「统一设置 -> Muse 表格协同」填写。",
        }

    url = build_csv_export_url(sheet_id, clean_tab)
    try:
        if http_get is None:
            import requests
            kwargs: dict[str, Any] = {
                "timeout": timeout,
                "headers": {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) FlowCue",
                    "Cache-Control": "no-cache",
                },
                "allow_redirects": True,
            }
            if proxy:
                kwargs["proxies"] = {"http": proxy, "https": proxy}
            resp = requests.get(url, **kwargs)
        else:
            resp = http_get(url, timeout=timeout)
    except Exception as e:
        return {
            "ok": False,
            "sheet_id": sheet_id,
            "tab_name": clean_tab,
            "rows": [],
            "fetched_at": "",
            "error": f"连接 Google 表格失败：{e}",
        }

    status_code = int(getattr(resp, "status_code", 0) or 0)
    final_url = str(getattr(resp, "url", "") or "").lower()
    if status_code in (401, 403) or "accounts.google.com" in final_url:
        return {
            "ok": False,
            "sheet_id": sheet_id,
            "tab_name": clean_tab,
            "rows": [],
            "fetched_at": "",
            "error": (
                f"无权读取该表格（HTTP {status_code}）："
                "请将表格共享权限设为「知道链接的人可查看（查看者）」。"
            ),
        }
    if status_code == 400:
        return {
            "ok": False,
            "sheet_id": sheet_id,
            "tab_name": clean_tab,
            "rows": [],
            "fetched_at": "",
            "error": f"表格分页「{clean_tab}」不存在或请求参数无效（HTTP 400），请检查工作表名。",
        }
    if status_code == 404:
        return {
            "ok": False,
            "sheet_id": sheet_id,
            "tab_name": clean_tab,
            "rows": [],
            "fetched_at": "",
            "error": "未找到该 Google 表格（HTTP 404），请检查表格链接是否正确。",
        }
    if status_code != 200:
        return {
            "ok": False,
            "sheet_id": sheet_id,
            "tab_name": clean_tab,
            "rows": [],
            "fetched_at": "",
            "error": f"读取 Google 表格失败（HTTP {status_code}）。",
        }

    raw_bytes = getattr(resp, "content", None)
    if isinstance(raw_bytes, (bytes, bytearray)):
        csv_text = raw_bytes.decode("utf-8", errors="replace")
    else:
        csv_text = str(getattr(resp, "text", "") or "")

    parsed = parse_muse_sheet_csv(csv_text, tab_name=clean_tab)
    # 兜底：若 gviz 仍返回异常合并表头（或表头在第 2+ 行导致 headers=1 识别失败），自动通过 gid 改走 export?format=csv 无损重拉
    if http_get is None and (not parsed["ok"] or _looks_like_merged_gviz_header(parsed.get("headers") or [], parsed.get("col_map") or {})):
        try:
            gid = _resolve_sheet_tab_gid(sheet_id, clean_tab, timeout=min(timeout, 15), proxy=proxy)
            if gid:
                import requests
                exp_url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"
                exp_kwargs: dict[str, Any] = {
                    "timeout": timeout,
                    "headers": {
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) FlowCue",
                        "Cache-Control": "no-cache",
                    },
                    "allow_redirects": True,
                }
                if proxy:
                    exp_kwargs["proxies"] = {"http": proxy, "https": proxy}
                exp_resp = requests.get(exp_url, **exp_kwargs)
                if int(getattr(exp_resp, "status_code", 0) or 0) == 200:
                    exp_bytes = getattr(exp_resp, "content", None)
                    exp_text = exp_bytes.decode("utf-8", errors="replace") if isinstance(exp_bytes, (bytes, bytearray)) else str(getattr(exp_resp, "text", "") or "")
                    exp_parsed = parse_muse_sheet_csv(exp_text, tab_name=clean_tab)
                    if exp_parsed["ok"] and (not parsed["ok"] or len(exp_parsed["rows"]) >= len(parsed["rows"])):
                        parsed = exp_parsed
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


def load_download_tracker(project_dir: str | Path) -> dict[str, dict[str, Any]]:
    p = Path(project_dir) / DOWNLOAD_TRACKER_FILENAME
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_download_tracker(project_dir: str | Path, tracker: dict[str, dict[str, Any]]) -> None:
    p = Path(project_dir) / DOWNLOAD_TRACKER_FILENAME
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(tracker, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _normalize_media_url(url: str | None) -> str:
    """Normalizes a media URL for deduplication (strips whitespace, scheme diff, and harmless Drive query params)."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    raw = str(url or "").strip().rstrip(").;,")
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        scheme = "https" if parts.scheme.lower() in ("http", "https") else parts.scheme.lower()
        netloc = parts.netloc.lower()
        path = parts.path.rstrip("/")
        if parts.query:
            is_gdrive = "drive.google.com" in netloc or "docs.google.com" in netloc or "googleusercontent.com" in netloc
            drop_keys = {"usp", "export", "confirm", "t", "authuser"} if is_gdrive else set()
            kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in drop_keys]
            kept.sort()
            query = urlencode(kept)
        else:
            query = ""
        return urlunsplit((scheme, netloc, path, query, ""))
    except Exception:
        return raw


def _tracker_known_sets(rec: dict[str, Any]) -> tuple[set[str], set[str]]:
    fids: set[str] = set()
    urls: set[str] = set()
    if not isinstance(rec, dict):
        return fids, urls
    for raw_fid in [rec.get("file_id"), *(rec.get("known_file_ids") or [])]:
        s = str(raw_fid or "").strip()
        if s:
            fids.add(s)
    for raw_url in [rec.get("video_url"), *(rec.get("known_urls") or [])]:
        nu = _normalize_media_url(raw_url)
        if nu:
            urls.add(nu)
        ef = extract_gdrive_file_id(str(raw_url or ""))
        if ef:
            fids.add(ef)
    return fids, urls


def _find_tracker_record(
    tracker: dict[str, dict[str, Any]],
    seg_name: str,
    task_id: str = "",
    cur_fid: str = "",
    cur_url: str = "",
    *,
    active_seg_names: set[str] | None = None,
) -> dict[str, Any]:
    if not isinstance(tracker, dict) or not tracker:
        return {}
    direct = tracker.get(seg_name)
    if isinstance(direct, dict) and direct:
        return direct
    tid = str(task_id or "").strip()
    fid = str(cur_fid or "").strip()
    nu = _normalize_media_url(cur_url)
    active = active_seg_names or set()
    for key_name, rec in tracker.items():
        if not isinstance(rec, dict) or not rec:
            continue
        # Only cross-match orphaned (renamed) tracker keys so two live segments sharing a pasted URL never collide
        if key_name in active and key_name != seg_name:
            continue
        if tid and str(rec.get("task_id") or "").strip() == tid:
            return rec
        rfids, rurls = _tracker_known_sets(rec)
        if (fid and fid in rfids) or (nu and nu in rurls):
            return rec
    return {}


def mark_muse_segments_synced(project_dir: str | Path, entries: list[dict[str, Any]]) -> int:
    """Marks existing local segment videos as already synced with the current sheet link without re-downloading."""
    if not project_dir or not entries:
        return 0
    proj_path = Path(project_dir)
    if not proj_path.is_dir():
        return 0
    tracker = load_download_tracker(proj_path)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    updated = 0
    for ent in entries:
        if not isinstance(ent, dict):
            continue
        seg_name = str(ent.get("segment_name") or "").strip()
        url = extract_first_http_url(ent.get("video_url"))
        if not seg_name or not url:
            continue
        fid = extract_gdrive_file_id(url)
        nu = _normalize_media_url(url)
        prev = tracker.get(seg_name) if isinstance(tracker.get(seg_name), dict) else {}
        known_fids = list(dict.fromkeys([x for x in [*(prev.get("known_file_ids") or []), prev.get("file_id"), fid] if str(x or "").strip()]))[-16:]
        known_urls = list(dict.fromkeys([x for x in [*(prev.get("known_urls") or []), _normalize_media_url(prev.get("video_url")), nu] if str(x or "").strip()]))[-16:]
        tracker[seg_name] = {
            **prev,
            "seg_name": seg_name,
            "task_id": str(ent.get("task_id") or prev.get("task_id") or "").strip(),
            "round": int(ent.get("round") or prev.get("round") or 1),
            "video_url": url,
            "file_id": fid,
            "known_file_ids": known_fids,
            "known_urls": known_urls,
            "video_path": str(ent.get("video_path") or prev.get("video_path") or ""),
            "synced_without_download": True,
            "downloaded_at": str(prev.get("downloaded_at") or now_str),
            "synced_at": now_str,
        }
        updated += 1
    if updated > 0:
        save_download_tracker(proj_path, tracker)
    return updated


def _extract_segment_number(seg_name: str, seg_index: int = 0) -> int:
    s = str(seg_name or "").strip()
    m = re.search(r"SEG(\d+)", s, re.IGNORECASE)
    if m:
        return int(m.group(1))
    m2 = re.match(r"^(\d+)[_-]", s)
    if m2:
        return int(m2.group(1))
    return max(0, int(seg_index or 0))


def _row_matches_segment(
    row: dict[str, Any],
    project_name: str,
    project_task_id: str,
    seg_name: str,
    seg_index: int = 0,
) -> bool:
    proj_keys = {k for k in (project_name, project_task_id) if k}
    rp = str(row.get("project_name") or "").strip()
    rs = str(row.get("segment_name") or "").strip()
    if rs == seg_name and rp in proj_keys:
        return True
    tid = str(row.get("task_id") or "").strip()
    for pk in proj_keys:
        if tid.startswith(f"{pk}::{seg_name}::R") or tid == f"{pk}::{seg_name}":
            return True
    # 兼容「故事分镜任务」经典编号格式：01-T000006-xxx（无 :: 与独立分镜名列）
    if "::" not in tid and not rs:
        seg_num = _extract_segment_number(seg_name, seg_index)
        if seg_num >= 1:
            m_tid = re.match(r"^(\d+)[-_]", tid)
            if m_tid and int(m_tid.group(1)) == seg_num:
                if rp in proj_keys:
                    return True
                if any(pk in tid for pk in proj_keys if len(pk) >= 4):
                    return True
    return False


def compute_project_muse_status(
    project: dict[str, Any],
    sheet_rows: list[dict[str, Any]] | None,
    *,
    local_rework_segments: set[str] | list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """计算项目中每个分镜与 Google 表格行的最新匹配状态（含新行 R+1、同行 N 列原地返修与本地已有防重下）。"""
    rows = list(sheet_rows or [])
    proj_name = str(project.get("name") or "").strip()
    proj_dir = str(project.get("dir") or "").strip()
    meta = project.get("meta") if isinstance(project.get("meta"), dict) else {}
    proj_task_id = str(meta.get("task_id") or "").strip()
    tracker = load_download_tracker(proj_dir) if proj_dir else {}
    if local_rework_segments is not None:
        local_rw_set = {str(x).strip() for x in local_rework_segments if str(x).strip()}
    elif proj_dir:
        local_rw_set = set()
        try:
            from models.story_edit_notes import get_segment_note_state, load_project_edit_notes
            en = load_project_edit_notes(proj_dir, proj_name)
            for _s in (project.get("segments") or []):
                _sn = str(_s.get("name") or "").strip()
                if _sn and get_segment_note_state(en, _sn).get("note_mode") == "rework":
                    local_rw_set.add(_sn)
        except Exception:
            pass
    else:
        local_rw_set = set()

    result: dict[str, dict[str, Any]] = {}
    all_seg_names = {str(s.get("name") or "").strip() for s in (project.get("segments") or []) if str(s.get("name") or "").strip()}
    for seg in (project.get("segments") or []):
        seg_name = str(seg.get("name") or "").strip()
        if not seg_name:
            continue
        seg_idx = int(seg.get("index") or 0)
        matched = [r for r in rows if _row_matches_segment(r, proj_name, proj_task_id, seg_name, seg_index=seg_idx)]
        matched.sort(key=lambda r: (int(r.get("round") or 1), int(r.get("row_number") or 0)))
        max_round = max((int(r.get("round") or 1) for r in matched), default=0)
        last_folder_url = ""
        last_ref_images_text = ""
        for r in reversed(matched):
            if not last_folder_url and r.get("folder_url"):
                last_folder_url = str(r["folder_url"])
            if not last_ref_images_text and r.get("ref_images_text"):
                last_ref_images_text = str(r["ref_images_text"])
            if last_folder_url and last_ref_images_text:
                break
        active_rows = [r for r in matched if r.get("status") != "void"]
        latest_active = active_rows[-1] if active_rows else None

        is_completed = bool(seg.get("completed"))
        is_local_rework = seg_name in local_rw_set
        ui_state = "not_submitted"
        download_reason = ""
        dl_rec: dict[str, Any] = {}
        if latest_active is None:
            dl_rec = tracker.get(seg_name) if isinstance(tracker.get(seg_name), dict) else {}
            if is_completed:
                ui_state = "local_rework" if is_local_rework else "local_done"
            else:
                ui_state = "not_submitted"
        else:
            st = latest_active["status"]
            cur_tid = str(latest_active.get("task_id") or "").strip()
            cur_fid = str(latest_active.get("video_file_id") or "").strip()
            cur_url = str(latest_active.get("video_url") or "").strip()
            cur_url_norm = _normalize_media_url(cur_url)
            cur_rw_url = str(latest_active.get("rework_video_url") or "").strip()
            cur_round = int(latest_active.get("round") or 1)
            cur_status_raw = str(latest_active.get("status_raw") or "").strip().lower()
            dl_rec = _find_tracker_record(tracker, seg_name, cur_tid, cur_fid, cur_url, active_seg_names=all_seg_names)
            has_tracker_record = bool(dl_rec)
            dl_tid = str(dl_rec.get("task_id") or "").strip()
            known_fids, known_urls = _tracker_known_sets(dl_rec)

            # 优先按文件 ID / 归一化 URL 比对，确保同行原地返修（新链接填入「修改/重做视频链接」列）也能触发重新下载！
            if cur_fid:
                same_as_downloaded = (cur_fid in known_fids) or bool(cur_url_norm and cur_url_norm in known_urls)
            elif cur_url_norm:
                same_as_downloaded = cur_url_norm in known_urls
            else:
                same_as_downloaded = bool(dl_tid and cur_tid and dl_tid == cur_tid)

            has_rework_signal = (
                bool(cur_rw_url)
                or cur_round > 1
                or any(k in cur_status_raw for k in ("已修改", "已重做", "已返修", "revised", "reworked"))
            )

            if st == "done":
                if not cur_url:
                    ui_state = ("local_rework" if is_local_rework else "local_done") if is_completed else "done_no_link"
                elif is_local_rework:
                    # 本地已标「🔁 返修」：严禁在表格尚未更新为新链接前把返修前的旧视频重新拉回（哪怕旧片已被 AI返修 移入「返修/」夹）！
                    if same_as_downloaded:
                        ui_state = "local_rework"
                    elif has_tracker_record:
                        ui_state = "ready_to_download"
                        download_reason = "rework_updated"
                    elif has_rework_signal:
                        ui_state = "ready_to_download"
                        download_reason = "untracked_rework"
                    else:
                        ui_state = "local_rework"
                elif not is_completed:
                    ui_state = "ready_to_download"
                    download_reason = "missing_local"
                elif same_as_downloaded:
                    ui_state = "downloaded"
                elif has_tracker_record:
                    ui_state = "ready_to_download"
                    download_reason = "rework_updated" if has_rework_signal else "link_changed"
                elif has_rework_signal:
                    ui_state = "ready_to_download"
                    download_reason = "untracked_rework"
                else:
                    # 本地已有完整视频文件、无下载追踪记录（如人工/AI提前拉取）且表格与本地均无返修信号 -> 不重复下载
                    ui_state = "local_done"
            elif st in ("pending", "running", "rework", "failed"):
                ui_state = st

        result[seg_name] = {
            "ui_state": ui_state,
            "is_local_rework": is_local_rework,
            "download_reason": download_reason,
            "max_round": max_round,
            "next_round": max_round + 1,
            "latest_active": latest_active,
            "active_rows": active_rows,
            "matched_count": len(matched),
            "last_folder_url": last_folder_url,
            "last_ref_images_text": last_ref_images_text,
            "task_id": str(latest_active.get("task_id") or "") if latest_active else "",
            "round": int(latest_active.get("round") or 0) if latest_active else 0,
            "assignee": str(latest_active.get("assignee") or "") if latest_active else "",
            "updated_at": str(latest_active.get("updated_at") or "") if latest_active else "",
            "orig_video_url": str(latest_active.get("orig_video_url") or "") if latest_active else "",
            "rework_video_url": str(latest_active.get("rework_video_url") or "") if latest_active else "",
            "video_url": str(latest_active.get("video_url") or "") if latest_active else "",
            "qc_status": str(latest_active.get("qc_status") or "") if latest_active else "",
            "fail_note": str(latest_active.get("fail_note") or "") if latest_active else "",
            "edit_memo": str(latest_active.get("edit_memo") or "") if latest_active else "",
            "downloaded_record": dl_rec,
        }
    return result


def summarize_muse_projects(
    projects: list[dict[str, Any]],
    sheet_rows: list[dict[str, Any]] | None,
) -> dict[str, int]:
    counts = {
        "total_muse": 0,
        "not_submitted": 0,
        "pending": 0,
        "running": 0,
        "rework": 0,
        "local_rework": 0,
        "ready_to_download": 0,
        "failed": 0,
        "done_no_link": 0,
        "downloaded": 0,
        "local_done": 0,
    }
    for proj in projects:
        smap = compute_project_muse_status(proj, sheet_rows)
        for seg in (proj.get("segments") or []):
            if normalize_story_platform(seg.get("platform")) != STORY_PLATFORM_MUSE:
                continue
            counts["total_muse"] += 1
            st = (smap.get(seg["name"]) or {}).get("ui_state", "not_submitted")
            if st in counts:
                counts[st] += 1
    return counts


def _file_sha256_short(path: Path) -> str:
    """Computes a stable 16-hex content SHA-256 for a local image file (streaming 64 KB chunks)."""
    h = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()[:16]
    except OSError:
        return ""


def _images_fingerprint(image_paths: list[str]) -> str:
    h = hashlib.sha256()
    for p_str in image_paths:
        p = Path(p_str)
        try:
            st = p.stat()
            content_sha = _file_sha256_short(p)
            h.update(f"{p.name}|{st.st_size}|{content_sha}\n".encode("utf-8"))
        except OSError:
            h.update(f"{p.name}|missing\n".encode("utf-8"))
    return h.hexdigest()[:16]


def load_image_url_cache(project_dir: str | Path) -> dict[str, dict[str, Any]]:
    """Loads local sha256 -> {url, file_id, filename, folder_id} upload reuse cache for a project."""
    if not project_dir:
        return {}
    p = Path(project_dir) / IMAGE_URL_CACHE_FILENAME
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _extract_ref_image_urls_by_slot(ref_images_text: str) -> dict[int, str]:
    """Parses `@image1(name): https://...` lines into `{1: url, 2: url, ...}`."""
    out: dict[int, str] = {}
    for line in str(ref_images_text or "").splitlines():
        m = re.search(r"@image(\d+)[^:：]*[:：]\s*(https?://[^\s\"'<>]+)", line, re.IGNORECASE)
        if m:
            idx = int(m.group(1))
            url = m.group(2).rstrip(").;,")
            if idx >= 1 and url:
                out[idx] = url
    return out


def build_prefilled_sheet_row(
    item: dict[str, Any],
    *,
    ref_images_text: str | None = None,
    upload_dir_id: str = "",
    assigned_to: str = "",
    status_raw: str = "待领取",
) -> list[str]:
    """Builds a deterministic 21-column row aligned 1:1 with `MUSE_SHEET_HEADERS`."""
    ref_txt = str(
        item.get("reuse_ref_images_text") or ""
        if ref_images_text is None
        else ref_images_text
    )
    return [
        str(item.get("task_id") or ""),                               # 0  A: 子任务编号
        str(item.get("project_name") or ""),                          # 1  B: 所属故事主任务
        str(item.get("segment_type") or ""),                          # 2  C: 段落类型
        str(item.get("duration") or MUSE_DEFAULT_DURATION),           # 3  D: 时长(秒)
        ref_txt,                                                      # 4  E: 参考图链接清单（按@image1..@imageN顺序）
        str(item.get("prompt") or ""),                                # 5  F: 完整视频提示词（唯一Prompt）
        str(assigned_to or ""),                                       # 6  G: 分配给（Muse）
        "",                                                           # 7  H: 领取人
        "",                                                           # 8  I: 领取时间
        str(status_raw or "待领取"),                                   # 9  J: 进度
        "",                                                           # 10 K: 成品视频链接（单段独立视频链接）
        "",                                                           # 11 L: 质检状态
        str(item.get("fail_note") or ""),                             # 12 M: 不合格问题（供组长改图/改词重派）
        "",                                                           # 13 N: 修改/重做视频链接
        str(upload_dir_id or ""),                                     # 14 O: 上传目录ID（仅供上传定位，勿填K列）
        "",                                                           # 15 P: 视频语音转录文案（无对白填无对白）
        str(item.get("standard_dialogue") or "无对白"),                # 16 Q: 标准对白文案（西语/指定语，无对白填无对白）
        "",                                                           # 17 R: 字幕相似度(%)
        "",                                                           # 18 S: 字幕核对结论
        str(item.get("edit_memo") or ""),                             # 19 T: 剪辑备忘（后期剪辑留用）
        "",                                                           # 20 U: 返修历史归档（旧版N列链接与历次意见）
    ]


def _load_prev_manifest_fingerprints(project_dir: Path) -> dict[str, str]:
    p = project_dir / SUBMIT_MANIFEST_FILENAME
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return {
            str(it.get("segment_name") or ""): str(it.get("image_fingerprint") or "")
            for it in (data.get("items") or [])
            if isinstance(it, dict) and it.get("segment_name")
        }
    except Exception:
        return {}


def build_submission_manifest(
    project: dict[str, Any],
    sheet_rows: list[dict[str, Any]] | None,
    *,
    sheet_id: str,
    sheet_tab: str = DEFAULT_MUSE_SHEET_TAB,
    drive_root_id: str = "",
    default_model: str = "",
    aspect_ratio: str = "9:16",
    include_rework: bool = False,
    rework_only: bool = False,
    include_missing_in_rework: bool = True,
    include_failed: bool = True,
    only_segment_names: set[str] | list[str] | None = None,
    local_rework_segments: set[str] | list[str] | None = None,
    global_notes: str = "",
    review_notes_map: dict[str, str] | None = None,
    assign_mode: str = "auto_assign",
    write_file: bool = True,
) -> dict[str, Any]:
    """为单个故事项目生成待提交 Muse 表格的幂等清单 JSON。

    - `rework_only=True`：仅提交本项目中标为「🔁 返修」的段落（跳过已在表进行中/待领/已出新片的项），
      以及同项目处于返修上下文（存在本地返修标记、表内待修改行或 `返修/` 归档视频）时拆出/缺失的未提与失败分镜；
      绝不会把已完成或全新未开始项目的正常分镜全量重提！
    - `include_rework=True`（且 `rework_only=False`）：显式强制覆盖模式（保留给单镜右键重提与底层调用兼容）。
    - 默认（两者均为 False）：常规提交，自动跳过已完成、已在表活跃行，以及旧视频仍在 `videos/` 尚未移走的本地返修项；
      对于已被 `AI返修` 移走旧视频的 `local_rework` 分镜会自动一并纳入重提（旧行标作废、生成 R+1）。
    """
    proj_name = str(project.get("name") or "").strip()
    proj_dir = Path(str(project.get("dir") or ""))
    meta = project.get("meta") if isinstance(project.get("meta"), dict) else {}
    proj_task_id = str(meta.get("task_id") or "").strip()
    only_set = {str(x).strip() for x in (only_segment_names or []) if str(x).strip()} or None
    rnotes = review_notes_map if isinstance(review_notes_map, dict) else {}

    smap = compute_project_muse_status(project, sheet_rows, local_rework_segments=local_rework_segments)
    prev_fps = _load_prev_manifest_fingerprints(proj_dir) if proj_dir.is_dir() else {}
    img_url_cache = load_image_url_cache(proj_dir) if proj_dir.is_dir() else {}
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    def _has_rework_archive(d: Path) -> bool:
        for cand in (d / "返修", d / "videos" / "返修"):
            try:
                if cand.is_dir() and any(f.is_file() for f in cand.iterdir()):
                    return True
            except OSError:
                continue
        return False

    muse_segs = [s for s in (project.get("segments") or []) if normalize_story_platform(s.get("platform")) == STORY_PLATFORM_MUSE]
    proj_has_rework_context = any(
        bool((smap.get(str(s.get("name") or "").strip()) or {}).get("is_local_rework"))
        or (smap.get(str(s.get("name") or "").strip()) or {}).get("ui_state") in ("rework", "local_rework")
        for s in muse_segs
    ) or (proj_dir.is_dir() and _has_rework_archive(proj_dir))

    items: list[dict[str, Any]] = []
    skipped_completed: list[str] = []
    skipped_active: list[str] = []
    skipped_rework_unmoved: list[str] = []
    skipped_not_rework: list[str] = []
    skipped_invalid: list[str] = []
    warnings: list[str] = []

    for seg in (project.get("segments") or []):
        seg_name = str(seg.get("name") or "").strip()
        if not seg_name:
            continue
        if only_set is not None and seg_name not in only_set:
            continue
        if normalize_story_platform(seg.get("platform")) != STORY_PLATFORM_MUSE:
            continue

        info = smap.get(seg_name) or {}
        ui_state = info.get("ui_state", "not_submitted")
        is_local_rw = bool(info.get("is_local_rework"))
        is_completed = bool(seg.get("completed"))
        latest_active = info.get("latest_active")
        dl_reason = str(info.get("download_reason") or "")
        submit_reason = "new"

        if only_set is not None:
            is_forced_rework = include_rework or rework_only or ui_state in (
                "downloaded", "local_done", "local_rework", "failed", "ready_to_download", "rework",
            )
            if is_completed and not is_forced_rework:
                skipped_completed.append(seg_name)
                continue
            if ui_state in ("pending", "running", "rework", "ready_to_download", "done_no_link") and not is_forced_rework:
                skipped_active.append(seg_name)
                continue
            submit_reason = "rework" if (is_local_rw or ui_state == "local_rework" or latest_active is not None or is_completed) else "new"
        elif rework_only:
            if is_local_rw:
                if ui_state in ("pending", "running", "rework", "done_no_link"):
                    skipped_active.append(seg_name)
                    continue
                if ui_state == "ready_to_download" and dl_reason == "rework_updated":
                    skipped_active.append(seg_name)
                    continue
                submit_reason = "rework"
            elif include_missing_in_rework and (not is_completed) and ui_state in ("not_submitted", "failed") and proj_has_rework_context:
                if ui_state == "failed" and not include_failed:
                    skipped_active.append(seg_name)
                    continue
                submit_reason = "failed" if ui_state == "failed" else "rework_new"
            else:
                if is_completed:
                    skipped_completed.append(seg_name)
                elif ui_state in ("pending", "running", "rework", "ready_to_download", "done_no_link", "failed"):
                    skipped_active.append(seg_name)
                else:
                    skipped_not_rework.append(seg_name)
                continue
        elif include_rework:
            submit_reason = "forced_rework" if (latest_active is not None or is_completed or is_local_rw) else "new"
        else:
            if is_completed:
                if is_local_rw:
                    skipped_rework_unmoved.append(seg_name)
                else:
                    skipped_completed.append(seg_name)
                continue
            if ui_state in ("pending", "running", "rework", "ready_to_download", "done_no_link"):
                skipped_active.append(seg_name)
                continue
            if ui_state == "failed" and not include_failed:
                skipped_active.append(seg_name)
                continue
            if is_local_rw or ui_state == "local_rework":
                submit_reason = "rework"
            elif ui_state == "failed":
                submit_reason = "failed"
            else:
                submit_reason = "new"

        raw_imgs = seg.get("images") or []
        img_paths: list[str] = []
        for im in raw_imgs:
            ip = str(im.get("path") if isinstance(im, dict) else im or "").strip()
            if ip and Path(ip).is_file():
                img_paths.append(ip)
        if MUSE_MAX_REF_IMAGES and len(img_paths) > MUSE_MAX_REF_IMAGES:
            skipped_invalid.append(f"{seg_name}（参考图 {len(img_paths)} 张，超过 Muse 上限 {MUSE_MAX_REF_IMAGES} 张）")
            continue
        if not img_paths:
            warnings.append(f"{seg_name}：未检测到本地参考图，请确认是否为纯文生视频。")

        prompt_text = str(seg.get("prompt") or "").strip()
        if not prompt_text:
            skipped_invalid.append(f"{seg_name}（缺少提示词 .txt 内容）")
            continue

        round_no = int(info.get("next_round") or 1)
        new_task_id = make_task_id(proj_name, seg_name, round_no=round_no, project_task_id=proj_task_id)
        supersede_task_id = ""
        supersede_row_number = 0
        void_rows: list[dict[str, Any]] = []
        if latest_active is not None:
            supersede_task_id = str(latest_active.get("task_id") or "").strip()
            supersede_row_number = int(latest_active.get("row_number") or 0)
        seen_void_rows: set[int] = set()
        for ar in (info.get("active_rows") or ([latest_active] if latest_active is not None else [])):
            if not isinstance(ar, dict):
                continue
            rno = int(ar.get("row_number") or 0)
            rtid = str(ar.get("task_id") or "").strip()
            if rno > 0 and rtid and rno not in seen_void_rows:
                seen_void_rows.add(rno)
                void_rows.append({
                    "row_number": rno,
                    "task_id": rtid,
                    "replaced_by": new_task_id,
                    "project_name": proj_name,
                })

        fp = _images_fingerprint(img_paths)
        fp_matched = bool(prev_fps.get(seg_name) and prev_fps.get(seg_name) == fp)
        reuse_folder_url = ""
        reuse_ref_images_text = ""
        if fp_matched:
            if info.get("last_folder_url"):
                reuse_folder_url = str(info["last_folder_url"])
            if info.get("last_ref_images_text"):
                reuse_ref_images_text = str(info["last_ref_images_text"])

        slot_urls = _extract_ref_image_urls_by_slot(reuse_ref_images_text) if fp_matched else {}
        image_files: list[dict[str, Any]] = []
        for idx_i, p_str in enumerate(img_paths, 1):
            p_obj = Path(p_str)
            sha = _file_sha256_short(p_obj)
            reused_url = ""
            if sha and isinstance(img_url_cache.get(sha), dict):
                reused_url = extract_first_http_url(img_url_cache[sha].get("url"))
            if not reused_url and idx_i in slot_urls:
                reused_url = slot_urls[idx_i]
            image_files.append({
                "slot": f"@image{idx_i}",
                "index": idx_i,
                "filename": p_obj.name,
                "path": str(p_obj),
                "sha256": sha,
                "reused_url": reused_url,
            })

        if not reuse_ref_images_text and image_files and all(im.get("reused_url") for im in image_files):
            reuse_ref_images_text = "\n".join(
                f"{im['slot']}({im['filename']}): {im['reused_url']}" for im in image_files
            )

        reused_img_cnt = (
            len(image_files)
            if reuse_ref_images_text
            else sum(1 for im in image_files if im.get("reused_url"))
        )
        upload_img_cnt = max(0, len(image_files) - reused_img_cnt)

        quoted_lines = [q.strip() for q in re.findall(r'["“]([^"”]{2,})["”]', prompt_text) if q.strip()]
        std_dialogue = " ".join(quoted_lines) if quoted_lines else "无对白"
        is_oral = any(k in seg_name.upper() for k in ("K1", "ORAL", "口播", "CTA"))
        if is_oral:
            seg_type = "结尾口播段"
        elif std_dialogue != "无对白":
            seg_type = f"剧情对白段（{len(img_paths)}关键帧）" if img_paths else "剧情对白段"
        else:
            seg_type = f"剧情画面段（{len(img_paths)}关键帧）" if img_paths else "剧情画面段"

        order_parts = [f"{i}. @image{i} = {Path(p).name}" for i, p in enumerate(img_paths, 1)]
        note_parts = []
        if global_notes.strip():
            note_parts.append(global_notes.strip())
        seg_rw = str(rnotes.get(seg_name) or "").strip()
        if seg_rw:
            note_parts.append(f"【返修要求】{seg_rw}")
        if round_no > 1 and not seg_rw:
            note_parts.append(f"第 {round_no} 轮重刷（替换 {supersede_task_id or f'R{round_no - 1}'}）")
        notes_joined = "；".join(note_parts)
        is_rework_like = (round_no > 1) or bool(seg_rw) or (submit_reason in ("rework", "failed", "forced_rework"))
        fail_note_val = notes_joined if (notes_joined and is_rework_like) else ""
        edit_memo_val = f"{seg_name} ({f'R{round_no} ' if round_no > 1 else ''}{len(img_paths)}图)"

        item_dict: dict[str, Any] = {
            "task_id": new_task_id,
            "project_name": proj_name,
            "project_dir": str(proj_dir),
            "project_task_id": proj_task_id,
            "segment_name": seg_name,
            "segment_index": int(seg.get("index") or 0),
            "segment_type": seg_type,
            "round": round_no,
            "round_label": f"R{round_no}",
            "supersede_task_id": supersede_task_id,
            "supersede_row_number": supersede_row_number,
            "void_rows": void_rows,
            "submit_reason": submit_reason,
            "old_video_still_local": is_completed,
            "aspect_ratio": str(aspect_ratio or "9:16").strip() or "9:16",
            "duration": int(seg.get("duration") or MUSE_DEFAULT_DURATION),
            "model_name": str(default_model or "").strip(),
            "image_paths": img_paths,
            "image_files": image_files,
            "upload_image_count": upload_img_cnt,
            "reused_image_count": reused_img_cnt,
            "image_order_text": " | ".join(order_parts),
            "image_fingerprint": fp,
            "reuse_folder_url": reuse_folder_url,
            "reuse_ref_images_text": reuse_ref_images_text,
            "prompt": prompt_text,
            "standard_dialogue": std_dialogue,
            "notes": notes_joined,
            "fail_note": fail_note_val,
            "edit_memo": edit_memo_val,
            "status_raw": "待领取",
            "submitted_at": now_str,
        }
        prefilled = build_prefilled_sheet_row(item_dict, status_raw="待领取")
        item_dict["prefilled_row"] = prefilled
        item_dict["row_values"] = list(prefilled)
        items.append(item_dict)

    all_void_rows: list[dict[str, Any]] = []
    _seen_v: set[tuple[int, str]] = set()
    for it in items:
        for vr in (it.get("void_rows") or []):
            vk = (int(vr.get("row_number") or 0), str(vr.get("task_id") or ""))
            if vk not in _seen_v:
                _seen_v.add(vk)
                all_void_rows.append(vr)

    manifest_path = proj_dir / SUBMIT_MANIFEST_FILENAME
    result_path = proj_dir / SUBMIT_RESULT_FILENAME
    norm_assign_mode = "open_pool" if str(assign_mode or "").strip().lower() == "open_pool" else "auto_assign"
    manifest = {
        "schema": "flowcue_muse_sheet_submit_v2",
        "generated_at": now_str,
        "sheet_id": extract_spreadsheet_id(sheet_id) or str(sheet_id or "").strip(),
        "sheet_tab": str(sheet_tab or DEFAULT_MUSE_SHEET_TAB).strip() or DEFAULT_MUSE_SHEET_TAB,
        "drive_root_id": extract_drive_folder_id(drive_root_id) or str(drive_root_id or "").strip(),
        "assign_mode": norm_assign_mode,
        "default_headers": list(MUSE_SHEET_HEADERS),
        "project_name": proj_name,
        "project_dir": str(proj_dir),
        "void_rows": all_void_rows,
        "items": items,
    }
    if write_file and proj_dir.is_dir() and items:
        tmp = manifest_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, manifest_path)

    return {
        "manifest": manifest,
        "manifest_path": str(manifest_path),
        "result_path": str(result_path),
        "items": items,
        "void_rows": all_void_rows,
        "total_images": sum(len(it["image_paths"]) for it in items),
        "upload_images_count": sum(int(it.get("upload_image_count") or 0) for it in items),
        "reused_images_count": sum(int(it.get("reused_image_count") or 0) for it in items),
        "skipped_completed": skipped_completed,
        "skipped_active": skipped_active,
        "skipped_rework_unmoved": skipped_rework_unmoved,
        "skipped_not_rework": skipped_not_rework,
        "skipped_invalid": skipped_invalid,
        "warnings": warnings,
    }


def _ps_quote(value: str) -> str:
    return "'" + str(value or "").replace("'", "''") + "'"


def build_batch_upload_ps1_snippet(
    manifest_path: str,
    skip_ids_path: str,
    upload_map_path: str,
) -> str:
    """生成单次 Windows PowerShell 5.1 批量上传脚本（直接调用裸 `gdrive` 命令，大幅节省 AI 轮数）。"""
    mp = _ps_quote(manifest_path)
    sp = _ps_quote(skip_ids_path)
    op = _ps_quote(upload_map_path)
    return "\n".join([
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8",
        "$OutputEncoding = [System.Text.Encoding]::UTF8",
        "$utf8 = New-Object System.Text.UTF8Encoding($false)",
        f"$manifest = [System.IO.File]::ReadAllText({mp}, $utf8) | ConvertFrom-Json",
        f"$skipPath = {sp}",
        "$skipSet = New-Object 'System.Collections.Generic.HashSet[string]'",
        "if (Test-Path -LiteralPath $skipPath) {",
        "    foreach ($s in @([System.IO.File]::ReadAllText($skipPath, $utf8) | ConvertFrom-Json)) { [void]$skipSet.Add([string]$s) }",
        "}",
        "function _LsItems($fid) {",
        "    $raw = gdrive readonly ls $fid --json",
        "    if ($LASTEXITCODE -ne 0) { throw \"gdrive ls failed: $fid\" }",
        "    $txt = ($raw -join \"`n\").Trim()",
        "    if (-not $txt) { return @() }",
        "    $obj = $txt | ConvertFrom-Json",
        "    if ($null -ne $obj -and -not ($obj -is [System.Array]) -and $obj.PSObject.Properties['files']) { return @($obj.files) }",
        "    return @($obj)",
        "}",
        "function _EnsureFolder($parentId, $name, $cache) {",
        "    $k = \"$parentId|$name\"",
        "    if ($cache.ContainsKey($k)) { return $cache[$k] }",
        "    foreach ($it in (_LsItems $parentId)) {",
        "        if ([string]$it.name -eq $name -and [string]$it.mimeType -eq 'application/vnd.google-apps.folder') { $cache[$k] = [string]$it.id; return $cache[$k] }",
        "    }",
        "    $mk = gdrive mutate mkdir $name --parent $parentId --json",
        "    if ($LASTEXITCODE -ne 0) { throw \"gdrive mkdir failed: $name\" }",
        "    $id = [string]((($mk -join \"`n\") | ConvertFrom-Json).id)",
        "    $cache[$k] = $id; return $id",
        "}",
        "$fc = @{}",
        "$projFid = _EnsureFolder ([string]$manifest.drive_root_id) ([string]$manifest.project_name) $fc",
        "$refFid = _EnsureFolder $projFid '01_参考图' $fc",
        "$outMap = @{}",
        "foreach ($item in @($manifest.items)) {",
        "    $tid = [string]$item.task_id",
        "    if ($skipSet.Contains($tid)) { continue }",
        "    if ($item.reuse_ref_images_text -or $item.reuse_folder_url) {",
        "        $outMap[$tid] = @{ reused = $true; folder_url = [string]$item.reuse_folder_url; ref_images_text = [string]$item.reuse_ref_images_text; files = @() }",
        "        continue",
        "    }",
        "    $sub = if ([int]$item.round -gt 1) { \"$($item.segment_name)_R$($item.round)\" } else { [string]$item.segment_name }",
        "    $segFid = _EnsureFolder $refFid $sub $fc",
        "    $exist = @{}",
        "    foreach ($ex in (_LsItems $segFid)) { if ($ex.name -and [string]$ex.mimeType -ne 'application/vnd.google-apps.folder') { $exist[[string]$ex.name] = [string]$ex.id } }",
        "    $filesOut = New-Object System.Collections.ArrayList",
        "    foreach ($fp in @($item.image_paths)) {",
        "        if (-not (Test-Path -LiteralPath $fp)) { continue }",
        "        $fn = [System.IO.Path]::GetFileName($fp)",
        "        if ($exist.ContainsKey($fn)) { $fid = $exist[$fn] } else {",
        "            $up = gdrive mutate upload $fp --parent $segFid --json",
        "            if ($LASTEXITCODE -ne 0) { throw \"gdrive upload failed: $fn\" }",
        "            $fid = [string]((($up -join \"`n\") | ConvertFrom-Json).id)",
        "            $exist[$fn] = $fid",
        "        }",
        "        [void]$filesOut.Add(@{ name = $fn; id = $fid; url = \"https://drive.google.com/file/d/$fid/view?usp=drive_link\" })",
        "    }",
        "    $outMap[$tid] = @{ reused = $false; folder_id = $segFid; folder_url = \"https://drive.google.com/drive/folders/$segFid\"; files = @($filesOut) }",
        "    Write-Host \"OK: $tid ($($filesOut.Count) files)\"",
        "}",
        f"[System.IO.File]::WriteAllText({op}, ($outMap | ConvertTo-Json -Depth 6), $utf8)",
        "Write-Host \"UPLOAD_MAP_WRITTEN=$($outMap.Count)\"",
    ])


def build_batch_upload_and_write_ps1(
    manifest_path: str | Path,
    result_path: str | Path,
    aux_dir: str | Path,
) -> str:
    """生成自包含、幂等的 Windows PowerShell 5.1 批量上传+写表执行脚本（一次调用完成全部确定性工作）。

    覆盖：
    1. 读取联合清单 JSON 与目标在线工作表（实表去重、动态按表头定位列、统计在手任务负载 `active_workload`）；
    2. 导出轻量辅助分页（`总控看板`/`人员表`/`授权与测试`/`重要通知`）供 AI 仅做派人/公告；
    3. 跨项目批量上传未缓存参考图至 Google Drive（目录列表缓存 + 按 SHA-256 哈希去重 + 持久化 `_muse_image_cache.json` + 自动创建/复用项目成品 `上传目录ID`）；
    4. 一次性通过 `gsheets mutate batch --value-input RAW` 完成：空表补表头 + 返修旧行标 `已作废（返修替换）` 与归档 + 全部项目 21 列新行批量写入（超网格行数时自动回退 `append`）；
    5. 落盘结构化结果 JSON（含 `uploaded_count`、`appended_range`、`written_rows`、`col_letters`、`active_workload`）。
    """
    mp = _ps_quote(str(manifest_path))
    rp = _ps_quote(str(result_path))
    ad = _ps_quote(str(aux_dir))
    cache_fn = _ps_quote(IMAGE_URL_CACHE_FILENAME)
    lines = [
        "# Auto-generated by FlowCue (flowcue_muse_sheet_submit_batch_v3)",
        "$ErrorActionPreference = 'Continue'",
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8",
        "$OutputEncoding = [System.Text.Encoding]::UTF8",
        "$utf8 = New-Object System.Text.UTF8Encoding($false)",
        "Add-Type -AssemblyName System.Web.Extensions",
        "$script:_jsonSer = New-Object System.Web.Script.Serialization.JavaScriptSerializer",
        "$script:_jsonSer.MaxJsonLength = 67108864",
        f"$manifestPath = {mp}",
        f"$resultPath = {rp}",
        f"$auxDir = {ad}",
        f"$imgCacheFileName = {cache_fn}",
        "",
        "function _FromJson([string]$text) {",
        "    if ([string]::IsNullOrWhiteSpace($text)) { return $null }",
        "    $clean = $text.TrimStart([char]0xFEFF).Trim()",
        "    if (-not $clean) { return $null }",
        "    return $script:_jsonSer.DeserializeObject($clean)",
        "}",
        "function _ToJson($obj, [switch]$Compress) {",
        "    if ($Compress) { return (ConvertTo-Json -InputObject $obj -Depth 12 -Compress) }",
        "    return (ConvertTo-Json -InputObject $obj -Depth 12)",
        "}",
        "function _HasKey($obj, [string]$key) {",
        "    if ($null -eq $obj) { return $false }",
        "    if ($obj -is [System.Collections.Generic.Dictionary[string,object]]) { return $obj.ContainsKey($key) }",
        "    if ($obj -is [System.Collections.IDictionary]) { return $obj.Contains($key) }",
        "    return ($null -ne $obj.PSObject.Properties[$key])",
        "}",
        "function _GetKey($obj, [string]$key, $default = $null) {",
        "    if ($null -eq $obj) { return $default }",
        "    if ($obj -is [System.Collections.IDictionary]) {",
        "        if (_HasKey $obj $key) { return $obj[$key] }",
        "        return $default",
        "    }",
        "    $prop = $obj.PSObject.Properties[$key]",
        "    if ($null -ne $prop) { return $prop.Value }",
        "    return $default",
        "}",
        "function _WriteTextAtomic([string]$path, [string]$content) {",
        "    $parent = [System.IO.Path]::GetDirectoryName($path)",
        "    if ($parent -and -not (Test-Path -LiteralPath $parent)) { [void](New-Item -ItemType Directory -Force -Path $parent) }",
        "    $tmp = \"$path.tmp\"",
        "    [System.IO.File]::WriteAllText($tmp, $content, $utf8)",
        "    Move-Item -LiteralPath $tmp -Destination $path -Force",
        "}",
        "function _ColLetter([int]$idx) {",
        "    $n = $idx + 1",
        "    $s = ''",
        "    while ($n -gt 0) {",
        "        $rem = ($n - 1) % 26",
        "        $s = [char](65 + $rem) + $s",
        "        $n = [math]::Floor(($n - 1) / 26)",
        "    }",
        "    return $s",
        "}",
        "function _FormatRange([string]$tab, [string]$a1) {",
        "    if ($tab -match '[^a-zA-Z0-9_\\u4e00-\\u9fff]') {",
        "        $q = $tab.Replace(\"'\", \"''\")",
        "        return \"'${q}'!${a1}\"",
        "    }",
        "    return \"${tab}!${a1}\"",
        "}",
        "function _NormHeader([string]$cell) {",
        "    if ($null -eq $cell) { return '' }",
        "    $c = [regex]::Replace($cell, '[\\u200b\\u200c\\u200d\\u2060\\ufeff]+', '')",
        "    return ([regex]::Replace($c, '\\s+', '')).Trim().ToLowerInvariant()",
        "}",
        "function _NormHeaderBase([string]$cell) {",
        "    $f = _NormHeader $cell",
        "    return ([regex]::Replace($f, '[（(][^）)]*[）)]', '')).Trim()",
        "}",
        "function _ExtractSheetRows($obj) {",
        "    $out = New-Object System.Collections.ArrayList",
        "    if ($null -eq $obj) { return ,$out }",
        "    $src = $obj",
        "    if ($obj -is [System.Collections.IDictionary]) {",
        "        if (_HasKey $obj 'values') { $src = $obj['values'] }",
        "        elseif (_HasKey $obj 'rows') { $src = $obj['rows'] }",
        "        elseif (_HasKey $obj 'data') { $src = $obj['data'] }",
        "        else { return ,$out }",
        "    }",
        "    foreach ($r in @($src)) {",
        "        $rowList = New-Object System.Collections.ArrayList",
        "        if ($null -ne $r) {",
        "            foreach ($c in @($r)) { [void]$rowList.Add($(if ($null -eq $c) { '' } else { [string]$c })) }",
        "        }",
        "        [void]$out.Add($rowList)",
        "    }",
        "    return ,$out",
        "}",
        "function _ExtractDriveId([string]$text) {",
        "    if ([string]::IsNullOrWhiteSpace($text)) { return '' }",
        "    $m = [regex]::Match($text, '/folders/([a-zA-Z0-9_-]{10,})')",
        "    if ($m.Success) { return $m.Groups[1].Value }",
        "    $m2 = [regex]::Match($text, '[?&]id=([a-zA-Z0-9_-]{10,})')",
        "    if ($m2.Success) { return $m2.Groups[1].Value }",
        "    $t = $text.Trim()",
        "    if ($t -match '^[a-zA-Z0-9_-]{20,}$') { return $t }",
        "    return ''",
        "}",
        "function _ExtractObjId($obj) {",
        "    $id = [string](_GetKey $obj 'id' '')",
        "    if ($id) { return $id }",
        "    $fObj = _GetKey $obj 'file' $null",
        "    if ($null -ne $fObj) { return [string](_GetKey $fObj 'id' '') }",
        "    return ''",
        "}",
        "function _BuildColMap($headerRow) {",
        "    $aliases = [ordered]@{",
        "        task_id = @('子任务编号','任务id','taskid','task_id','任务编号','分镜编号','id')",
        "        project_name = @('所属故事主任务','所属主任务','故事主任务','项目名','项目名称','任务名','project','project_name')",
        "        segment_name = @('分镜名','分镜名称','分镜目录名','分镜','segment','segment_name')",
        "        segment_type = @('段落类型','分镜类型','类型','segment_type')",
        "        round_label = @('轮次','返修轮次','round')",
        "        aspect_ratio = @('尺寸','比例','宽高比','aspect_ratio','ratio')",
        "        duration = @('时长','时长(秒)','时长（秒）','秒数','duration')",
        "        model_name = @('指定模型','模型','model','model_name')",
        "        ref_images = @('参考图链接清单','参考图清单','ref_images')",
        "        folder_url = @('素材链接','参考图链接','图片链接','素材文件夹链接','folder_url','assets_url')",
        "        image_order = @('图序清单','参考图顺序','图序','图片顺序','image_order')",
        "        prompt = @('完整视频提示词','视频提示词','提示词','描述词','prompt')",
        "        assigned_to = @('分配给','指派给','assigned_to')",
        "        assignee = @('领取人','制作人','执行人','成员','assignee')",
        "        updated_at = @('领取时间','更新时间','交单时间','updated_at')",
        "        submitted_at = @('提交时间','派单时间','submitted_at')",
        "        status_raw = @('进度','状态','status')",
        "        video_url = @('成品视频链接','成品链接','成片链接','交付链接','结果链接','视频链接','video_url')",
        "        qc_status = @('质检状态','审核状态','qc_status')",
        "        fail_note = @('不合格问题','失败/备注','失败原因','fail_note')",
        "        rework_video_url = @('修改/重做视频链接','修改视频链接','重做视频链接','修改链接','返修视频链接','返修链接','rework_video_url')",
        "        upload_dir_id = @('上传目录id','上传目录','upload_dir_id')",
        "        transcript = @('视频语音转录文案','语音转录文案','转录文案','transcript')",
        "        standard_dialogue = @('标准对白文案','标准对白','对白文案','standard_dialogue')",
        "        subtitle_similarity = @('字幕相似度','相似度','subtitle_similarity')",
        "        subtitle_conclusion = @('字幕核对结论','字幕结论','subtitle_conclusion')",
        "        edit_memo = @('剪辑备忘','剪辑备注','edit_memo')",
        "        rework_history = @('返修历史归档','历史归档','rework_history')",
        "        notes = @('注意事项','备注要求','返修要求','notes')",
        "    }",
        "    $prefixes = @(",
        "        @('返修历史归档','rework_history'), @('修改/重做视频','rework_video_url'),",
        "        @('成品视频链接','video_url'), @('参考图链接清单','ref_images'),",
        "        @('完整视频提示词','prompt'), @('视频语音转录','transcript'),",
        "        @('标准对白文案','standard_dialogue'), @('字幕核对结论','subtitle_conclusion'),",
        "        @('字幕相似度','subtitle_similarity'), @('不合格问题','fail_note'),",
        "        @('上传目录id','upload_dir_id'), @('所属故事主任务','project_name'),",
        "        @('子任务编号','task_id'), @('剪辑备忘','edit_memo'),",
        "        @('质检状态','qc_status'), @('段落类型','segment_type')",
        "    )",
        "    $cmap = @{}",
        "    $used = New-Object 'System.Collections.Generic.HashSet[int]'",
        "    $normFull = New-Object System.Collections.ArrayList",
        "    $normBase = New-Object System.Collections.ArrayList",
        "    for ($i = 0; $i -lt $headerRow.Count; $i++) {",
        "        [void]$normFull.Add((_NormHeader ([string]$headerRow[$i])))",
        "        [void]$normBase.Add((_NormHeaderBase ([string]$headerRow[$i])))",
        "    }",
        "    for ($i = 0; $i -lt $normFull.Count; $i++) {",
        "        $f = [string]$normFull[$i]; $b = [string]$normBase[$i]",
        "        if (-not $f) { continue }",
        "        foreach ($k in $aliases.Keys) {",
        "            if ($cmap.ContainsKey($k)) { continue }",
        "            $als = $aliases[$k]",
        "            if (($als -contains $f) -or ($b -and ($als -contains $b))) {",
        "                $cmap[$k] = $i; [void]$used.Add($i); break",
        "            }",
        "        }",
        "    }",
        "    for ($i = 0; $i -lt $normFull.Count; $i++) {",
        "        if ($used.Contains($i)) { continue }",
        "        $f = [string]$normFull[$i]; $b = [string]$normBase[$i]",
        "        if (-not $b) { continue }",
        "        foreach ($pair in $prefixes) {",
        "            $pf = [string]$pair[0]; $pk = [string]$pair[1]",
        "            if ($cmap.ContainsKey($pk)) { continue }",
        "            if ($b.StartsWith($pf) -or $f.StartsWith($pf)) {",
        "                $cmap[$pk] = $i; [void]$used.Add($i); break",
        "            }",
        "        }",
        "    }",
        "    return $cmap",
        "}",
        "function _CellVal($row, $colIdx) {",
        "    if ($null -eq $colIdx -or $null -eq $row) { return '' }",
        "    $ci = [int]$colIdx",
        "    if ($ci -lt 0 -or $ci -ge $row.Count) { return '' }",
        "    return ([string]$row[$ci]).Trim()",
        "}",
        "$script:_lsCache = @{}",
        "function _LsItems([string]$fid) {",
        "    if ($script:_lsCache.ContainsKey($fid)) { return ,$script:_lsCache[$fid] }",
        "    $raw = gdrive readonly ls $fid --json",
        "    if ($LASTEXITCODE -ne 0) { throw \"gdrive readonly ls failed: $fid\" }",
        "    $txt = ($raw -join \"`n\").Trim()",
        "    $out = New-Object System.Collections.ArrayList",
        "    if ($txt) {",
        "        $obj = _FromJson $txt",
        "        $arr = if ($obj -is [System.Collections.IDictionary] -and (_HasKey $obj 'files')) { $obj['files'] } else { $obj }",
        "        foreach ($x in @($arr)) { if ($null -ne $x) { [void]$out.Add($x) } }",
        "    }",
        "    $script:_lsCache[$fid] = $out",
        "    return ,$out",
        "}",
        "function _EnsureFolder([string]$parentId, [string]$name, $cache) {",
        "    $k = \"$parentId|$name\"",
        "    if ($cache.ContainsKey($k)) { return [string]$cache[$k] }",
        "    foreach ($it in (_LsItems $parentId)) {",
        "        $itName = [string](_GetKey $it 'name' '')",
        "        $itMime = [string](_GetKey $it 'mimeType' '')",
        "        if ($itName -eq $name -and $itMime -eq 'application/vnd.google-apps.folder') {",
        "            $id = [string](_GetKey $it 'id' '')",
        "            $cache[$k] = $id; return $id",
        "        }",
        "    }",
        "    $mk = gdrive mutate mkdir $name --parent $parentId --json",
        "    if ($LASTEXITCODE -ne 0) { throw \"gdrive mutate mkdir failed: $name (parent=$parentId)\" }",
        "    $id = _ExtractObjId (_FromJson ($mk -join \"`n\"))",
        "    if (-not $id) { throw \"gdrive mutate mkdir returned empty id for: $name\" }",
        "    $cache[$k] = $id",
        "    if ($script:_lsCache.ContainsKey($parentId)) {",
        "        [void]$script:_lsCache[$parentId].Add(@{ id = $id; name = $name; mimeType = 'application/vnd.google-apps.folder' })",
        "    }",
        "    return $id",
        "}",
        "function _DumpAuxTab([string]$sid, [string]$rng, [string]$outFile) {",
        "    $raw = gsheets readonly read $sid $rng --json 2>$null",
        "    if ($LASTEXITCODE -eq 0 -and $raw) {",
        "        $txt = ($raw -join \"`n\").Trim()",
        "        if ($txt) { _WriteTextAtomic $outFile $txt; return $txt }",
        "    }",
        "    _WriteTextAtomic $outFile '[]'",
        "    return '[]'",
        "}",
        "",
        "$errors = New-Object System.Collections.ArrayList",
        "try {",
        "    if (-not (Test-Path -LiteralPath $manifestPath)) { throw \"Manifest not found: $manifestPath\" }",
        "    [void](New-Item -ItemType Directory -Force -Path $auxDir)",
        "    $manifest = _FromJson ([System.IO.File]::ReadAllText($manifestPath, $utf8))",
        "    $batchId = [string](_GetKey $manifest 'batch_id' '')",
        "    $sheetId = [string](_GetKey $manifest 'sheet_id' '')",
        "    $sheetTab = [string](_GetKey $manifest 'sheet_tab' '故事视频')",
        "    $driveRootId = [string](_GetKey $manifest 'drive_root_id' '')",
        "    $assignMode = [string](_GetKey $manifest 'assign_mode' 'auto_assign')",
        "    $defaultHeaders = @(_GetKey $manifest 'default_headers' @())",
        "    $allItems = @(_GetKey $manifest 'items' @())",
        "",
        "    # 1. Verify bare plugin CLIs on agent PATH",
        "    $null = gdrive --version",
        "    if ($LASTEXITCODE -ne 0) { throw 'gdrive CLI unavailable or not authenticated' }",
        "    $null = gsheets --version",
        "    if ($LASTEXITCODE -ne 0) { throw 'gsheets CLI unavailable or not authenticated' }",
        "",
        "    # 2. Read live target sheet + dump lightweight auxiliary sheets",
        "    $storyRange = _FormatRange $sheetTab 'A1:Z2000'",
        "    $rawStory = gsheets readonly read $sheetId $storyRange --json",
        "    if ($LASTEXITCODE -ne 0) { throw \"gsheets readonly read failed for $storyRange (exit=$LASTEXITCODE)\" }",
        "    $storyRows = _ExtractSheetRows (_FromJson ($rawStory -join \"`n\"))",
        "",
        "    $dashFile = Join-Path $auxDir 'dashboard.json'",
        "    $membersFile = Join-Path $auxDir 'members.json'",
        "    $authFile = Join-Path $auxDir 'auth.json'",
        "    $noticesFile = Join-Path $auxDir 'notices.json'",
        "    $dashTxt = _DumpAuxTab $sheetId (_FormatRange '总控看板' 'A1:D30') $dashFile",
        "    $null = _DumpAuxTab $sheetId (_FormatRange '人员表' 'A1:M500') $membersFile",
        "    $null = _DumpAuxTab $sheetId (_FormatRange '授权与测试' 'A1:M500') $authFile",
        "    $null = _DumpAuxTab $sheetId (_FormatRange '重要通知' 'A1:F200') $noticesFile",
        "",
        "    # Extract configured output upload root Drive Folder ID from 总控看板 if present",
        "    $outputRootId = ''",
        "    $dashRows = _ExtractSheetRows (_FromJson $dashTxt)",
        "    foreach ($dr in $dashRows) {",
        "        $joined = ($dr -join ' ')",
        "        if ($joined -match '成品' -and $joined -notmatch '参考图') {",
        "            foreach ($dc in $dr) {",
        "                $candId = _ExtractDriveId ([string]$dc)",
        "                if ($candId) { $outputRootId = $candId; break }",
        "            }",
        "        }",
        "        if ($outputRootId) { break }",
        "    }",
        "",
        "    # 3. Detect header row, column map, live active IDs & member active workload",
        "    $hasAnyNonEmpty = $false",
        "    $lastNonEmptyRow = 0",
        "    for ($r = 0; $r -lt $storyRows.Count; $r++) {",
        "        $rowObj = $storyRows[$r]",
        "        $nonEmpty = $false",
        "        foreach ($c in $rowObj) { if (-not [string]::IsNullOrWhiteSpace([string]$c)) { $nonEmpty = $true; break } }",
        "        if ($nonEmpty) { $hasAnyNonEmpty = $true; $lastNonEmptyRow = $r + 1 }",
        "    }",
        "    $needWriteHeaders = (-not $hasAnyNonEmpty)",
        "    $headerRowIdx = 0",
        "    $headerRowNum = 1",
        "    $colMap = @{}",
        "    $isStandard21 = $true",
        "    if (-not $needWriteHeaders) {",
        "        $bestScore = -1",
        "        $scanLim = [math]::Min($storyRows.Count, 10)",
        "        for ($r = 0; $r -lt $scanLim; $r++) {",
        "            $cm = _BuildColMap $storyRows[$r]",
        "            $sc = $cm.Count * 10 + $(if ($cm.ContainsKey('task_id')) { 5 } else { 0 }) + $(if ($cm.ContainsKey('status_raw')) { 3 } else { 0 })",
        "            if ($sc -gt $bestScore) { $bestScore = $sc; $headerRowIdx = $r; $colMap = $cm }",
        "        }",
        "        $headerRowNum = $headerRowIdx + 1",
        "        $hdrLen = $storyRows[$headerRowIdx].Count",
        "        $isStandard21 = ($hdrLen -ge 21 -and ($colMap['task_id'] -eq 0) -and ($colMap['project_name'] -eq 1) -and ($colMap['segment_type'] -eq 2) -and ($colMap['duration'] -eq 3) -and ($colMap['ref_images'] -eq 4) -and ($colMap['prompt'] -eq 5) -and ($colMap['assigned_to'] -eq 6) -and ($colMap['status_raw'] -eq 9) -and ($colMap['fail_note'] -eq 12) -and ($colMap['upload_dir_id'] -eq 14) -and ($colMap['standard_dialogue'] -eq 16) -and ($colMap['edit_memo'] -eq 19) -and ($colMap['rework_history'] -eq 20))",
        "    } else {",
        "        $colMap = @{ task_id=0; project_name=1; segment_type=2; duration=3; ref_images=4; prompt=5; assigned_to=6; assignee=7; updated_at=8; status_raw=9; video_url=10; qc_status=11; fail_note=12; rework_video_url=13; upload_dir_id=14; transcript=15; standard_dialogue=16; subtitle_similarity=17; subtitle_conclusion=18; edit_memo=19; rework_history=20 }",
        "        $isStandard21 = $true",
        "    }",
        "    $colLetters = [ordered]@{}",
        "    foreach ($ck in ($colMap.Keys | Sort-Object)) { $colLetters[$ck] = _ColLetter ([int]$colMap[$ck]) }",
        "",
        "    $liveActiveIds = New-Object 'System.Collections.Generic.HashSet[string]'",
        "    $liveRowByTid = @{}",
        "    $activeWorkload = [ordered]@{}",
        "    if (-not $needWriteHeaders) {",
        "        for ($r = $headerRowIdx + 1; $r -lt $storyRows.Count; $r++) {",
        "            $rowObj = $storyRows[$r]",
        "            $tid = _CellVal $rowObj $colMap['task_id']",
        "            $stRaw = _CellVal $rowObj $colMap['status_raw']",
        "            $stLow = $stRaw.ToLowerInvariant()",
        "            $isVoid = ($stLow -match '作废|替换|取消|void|cancel|supersed')",
        "            if ($tid) {",
        "                $liveRowByTid[$tid] = @{",
        "                    row_number = ($r + 1)",
        "                    status_raw = $stRaw",
        "                    is_void = $isVoid",
        "                    rework_history = _CellVal $rowObj $colMap['rework_history']",
        "                    fail_note = _CellVal $rowObj $colMap['fail_note']",
        "                }",
        "                if (-not $isVoid) { [void]$liveActiveIds.Add($tid) }",
        "            }",
        "            if (-not $isVoid -and ($stLow -match '已分配|进行中|生成中|已领取|待修改|待返修|running|working|claim') -and ($stLow -notmatch '已完成|已修改|失败|fail|done')) {",
        "                $owner = _CellVal $rowObj $colMap['assignee']",
        "                if (-not $owner) { $owner = _CellVal $rowObj $colMap['assigned_to'] }",
        "                if ($owner) {",
        "                    if (-not $activeWorkload.Contains($owner)) { $activeWorkload[$owner] = 0 }",
        "                    $activeWorkload[$owner] = [int]$activeWorkload[$owner] + 1",
        "                }",
        "            }",
        "        }",
        "    }",
        "    $nextRow = [math]::Max($headerRowNum + 1, $lastNonEmptyRow + 1)",
        "",
        "    # 4. Live idempotent filter",
        "    $activeItems = New-Object System.Collections.ArrayList",
        "    $skippedLiveIds = New-Object System.Collections.ArrayList",
        "    foreach ($it in $allItems) {",
        "        $tid = [string](_GetKey $it 'task_id' '')",
        "        if ($tid -and $liveActiveIds.Contains($tid)) {",
        "            [void]$skippedLiveIds.Add($tid)",
        "        } else {",
        "            [void]$activeItems.Add($it)",
        "        }",
        "    }",
        "",
        "    if ($activeItems.Count -eq 0) {",
        "        $emptyRes = [ordered]@{",
        "            ok = $true; batch_id = $batchId; executed_at = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')",
        "            sheet_id = $sheetId; sheet_tab = $sheetTab; assign_mode = $assignMode",
        "            header_row = $headerRowNum; is_standard_21 = $isStandard21; col_letters = $colLetters",
        "            appended_start_row = 0; appended_end_row = 0; appended_range = ''",
        "            uploaded_count = 0; reused_image_count = 0; written_count = 0; voided_count = 0",
        "            skipped_live_count = $skippedLiveIds.Count; skipped_live_ids = $skippedLiveIds",
        "            voided_rows = (New-Object System.Collections.ArrayList)",
        "            written_rows = (New-Object System.Collections.ArrayList)",
        "            projects_summary = (New-Object System.Collections.ArrayList)",
        "            active_workload = $activeWorkload",
        "            aux_files = [ordered]@{ dashboard = $dashFile; members = $membersFile; auth = $authFile; notices = $noticesFile }",
        "            errors = $errors",
        "        }",
        "        _WriteTextAtomic $resultPath (_ToJson $emptyRes)",
        "        Write-Host \"SCRIPT_OK=1 WRITTEN=0 UPLOADED=0 VOIDED=0 SKIPPED_LIVE=$($skippedLiveIds.Count)\"",
        "        Write-Host \"RESULT_PATH=$resultPath\"",
        "        exit 0",
        "    }",
        "",
        "    # 5. Upload uncached reference images & ensure per-project output upload dirs",
        "    $folderCache = @{}",
        "    $projUploadDirs = @{}",
        "    $projCaches = @{}",
        "    $dirtyCaches = @{}",
        "    $uploadedCount = 0",
        "    $reusedImageCount = 0",
        "    $itemRefTexts = @{}",
        "    $itemFolderUrls = @{}",
        "",
        "    foreach ($it in $activeItems) {",
        "        $tid = [string](_GetKey $it 'task_id' '')",
        "        $projName = [string](_GetKey $it 'project_name' '')",
        "        $projDir = [string](_GetKey $it 'project_dir' '')",
        "        $segName = [string](_GetKey $it 'segment_name' '')",
        "        $roundNo = [int](_GetKey $it 'round' 1)",
        "",
        "        $projFid = _EnsureFolder $driveRootId $projName $folderCache",
        "        $refFid = _EnsureFolder $projFid '01_参考图' $folderCache",
        "        if (-not $projUploadDirs.ContainsKey($projName)) {",
        "            if ($outputRootId) {",
        "                try { $projUploadDirs[$projName] = _EnsureFolder $outputRootId $projName $folderCache }",
        "                catch { $projUploadDirs[$projName] = $outputRootId }",
        "            } else {",
        "                $projUploadDirs[$projName] = _EnsureFolder $projFid '02_成品视频' $folderCache",
        "            }",
        "        }",
        "",
        "        if ($projDir -and -not $projCaches.ContainsKey($projDir)) {",
        "            $cPath = Join-Path $projDir $imgCacheFileName",
        "            $cObj = @{}",
        "            if (Test-Path -LiteralPath $cPath) {",
        "                try {",
        "                    $parsedC = _FromJson ([System.IO.File]::ReadAllText($cPath, $utf8))",
        "                    if ($parsedC -is [System.Collections.IDictionary]) {",
        "                        foreach ($ck in $parsedC.Keys) { $cObj[[string]$ck] = $parsedC[$ck] }",
        "                    }",
        "                } catch {}",
        "            }",
        "            $projCaches[$projDir] = $cObj",
        "        }",
        "        $pCache = if ($projDir -and $projCaches.ContainsKey($projDir)) { $projCaches[$projDir] } else { @{} }",
        "",
        "        $reuseText = [string](_GetKey $it 'reuse_ref_images_text' '')",
        "        $reuseFolder = [string](_GetKey $it 'reuse_folder_url' '')",
        "        $imgFiles = @(_GetKey $it 'image_files' @())",
        "        if ($reuseText) {",
        "            $itemRefTexts[$tid] = $reuseText",
        "            $itemFolderUrls[$tid] = $reuseFolder",
        "            $reusedImageCount += $imgFiles.Count",
        "            continue",
        "        }",
        "        if ($imgFiles.Count -eq 0) {",
        "            $itemRefTexts[$tid] = ''",
        "            $itemFolderUrls[$tid] = $reuseFolder",
        "            continue",
        "        }",
        "",
        "        $segFid = ''",
        "        $existInSeg = $null",
        "        $refLines = New-Object System.Collections.ArrayList",
        "        foreach ($im in $imgFiles) {",
        "            $fp = [string](_GetKey $im 'path' '')",
        "            $fn = [string](_GetKey $im 'filename' '')",
        "            if (-not $fn -and $fp) { $fn = [System.IO.Path]::GetFileName($fp) }",
        "            $idxI = [int](_GetKey $im 'index' 1)",
        "            $sha = [string](_GetKey $im 'sha256' '')",
        "            $url = [string](_GetKey $im 'reused_url' '')",
        "            if (-not $url -and $sha -and $pCache.ContainsKey($sha)) {",
        "                $url = [string](_GetKey $pCache[$sha] 'url' '')",
        "            }",
        "            if ($url) {",
        "                $reusedImageCount++",
        "            } else {",
        "                if (-not $fp -or -not (Test-Path -LiteralPath $fp)) { throw \"Missing local image: $fp ($tid)\" }",
        "                if (-not $segFid) {",
        "                    $sub = if ($roundNo -gt 1) { \"${segName}_R${roundNo}\" } else { $segName }",
        "                    $segFid = _EnsureFolder $refFid $sub $folderCache",
        "                    $existInSeg = @{}",
        "                    foreach ($ex in (_LsItems $segFid)) {",
        "                        $exName = [string](_GetKey $ex 'name' '')",
        "                        $exMime = [string](_GetKey $ex 'mimeType' '')",
        "                        if ($exName -and $exMime -ne 'application/vnd.google-apps.folder') { $existInSeg[$exName] = [string](_GetKey $ex 'id' '') }",
        "                    }",
        "                }",
        "                $fid = ''",
        "                if ($roundNo -eq 1 -and $null -ne $existInSeg -and $existInSeg.ContainsKey($fn)) {",
        "                    $fid = [string]$existInSeg[$fn]",
        "                    $reusedImageCount++",
        "                } else {",
        "                    $upRaw = gdrive mutate upload $fp --parent $segFid --json",
        "                    if ($LASTEXITCODE -ne 0) { throw \"gdrive mutate upload failed: $fn ($tid)\" }",
        "                    $fid = _ExtractObjId (_FromJson ($upRaw -join \"`n\"))",
        "                    if (-not $fid) { throw \"gdrive mutate upload returned empty id: $fn ($tid)\" }",
        "                    $existInSeg[$fn] = $fid",
        "                    $uploadedCount++",
        "                }",
        "                $url = \"https://drive.google.com/file/d/$fid/view?usp=drive_link\"",
        "                if ($sha -and $projDir) {",
        "                    $pCache[$sha] = [ordered]@{ url = $url; file_id = $fid; filename = $fn; folder_id = $segFid }",
        "                    $dirtyCaches[$projDir] = $true",
        "                }",
        "            }",
        "            [void]$refLines.Add(\"@image${idxI}(${fn}): ${url}\")",
        "        }",
        "        $itemRefTexts[$tid] = ($refLines -join \"`n\")",
        "        $itemFolderUrls[$tid] = if ($segFid) { \"https://drive.google.com/drive/folders/$segFid\" } else { $reuseFolder }",
        "    }",
        "",
        "    # Persist per-project SHA-256 image URL caches immediately after upload",
        "    foreach ($pd in $dirtyCaches.Keys) {",
        "        try {",
        "            $cPath = Join-Path $pd $imgCacheFileName",
        "            _WriteTextAtomic $cPath (_ToJson $projCaches[$pd])",
        "        } catch {}",
        "    }",
        "",
        "    # 6. Build single batched sheet_ops.json (headers if empty + void old rows + all new rows)",
        "    $ops = New-Object System.Collections.ArrayList",
        "    $prefixOps = New-Object System.Collections.ArrayList",
        "    if ($needWriteHeaders -and $defaultHeaders.Count -gt 0) {",
        "        $hdrRowList = New-Object System.Collections.ArrayList",
        "        foreach ($h in $defaultHeaders) { [void]$hdrRowList.Add([string]$h) }",
        "        $hdr2d = New-Object System.Collections.ArrayList; [void]$hdr2d.Add($hdrRowList)",
        "        $lastHdrCol = _ColLetter ($hdrRowList.Count - 1)",
        "        $hdrOp = [ordered]@{ op = 'write'; range = (_FormatRange $sheetTab \"A1:${lastHdrCol}1\"); data = $hdr2d; value_input = 'RAW' }",
        "        [void]$ops.Add($hdrOp); [void]$prefixOps.Add($hdrOp)",
        "    }",
        "",
        "    # Void superseded rows (resolved against live sheet to prevent row-shift errors)",
        "    $voidedRows = New-Object System.Collections.ArrayList",
        "    $voidedRowNums = New-Object 'System.Collections.Generic.HashSet[int]'",
        "    $statusColLet = if ($colMap.ContainsKey('status_raw')) { _ColLetter ([int]$colMap['status_raw']) } else { '' }",
        "    $histKey = if ($colMap.ContainsKey('rework_history')) { 'rework_history' } elseif ($colMap.ContainsKey('fail_note')) { 'fail_note' } else { '' }",
        "    $histColLet = if ($histKey) { _ColLetter ([int]$colMap[$histKey]) } else { '' }",
        "    foreach ($it in $activeItems) {",
        "        $newTid = [string](_GetKey $it 'task_id' '')",
        "        $vList = @(_GetKey $it 'void_rows' @())",
        "        $supTid = [string](_GetKey $it 'supersede_task_id' '')",
        "        if ($vList.Count -eq 0 -and $supTid) {",
        "            $vList = @(@{ task_id = $supTid; row_number = [int](_GetKey $it 'supersede_row_number' 0); replaced_by = $newTid })",
        "        }",
        "        foreach ($vr in $vList) {",
        "            $oldTid = [string](_GetKey $vr 'task_id' '')",
        "            if (-not $oldTid) { continue }",
        "            $liveRec = if ($liveRowByTid.ContainsKey($oldTid)) { $liveRowByTid[$oldTid] } else { $null }",
        "            if ($null -eq $liveRec -or $liveRec['is_void']) { continue }",
        "            $rNo = [int]$liveRec['row_number']",
        "            if ($rNo -le $headerRowNum -or $voidedRowNums.Contains($rNo)) { continue }",
        "            [void]$voidedRowNums.Add($rNo)",
        "            if ($statusColLet) {",
        "                $dSt = New-Object System.Collections.ArrayList; $cSt = New-Object System.Collections.ArrayList; [void]$cSt.Add('已作废（返修替换）'); [void]$dSt.Add($cSt)",
        "                $vOp = [ordered]@{ op = 'write'; range = (_FormatRange $sheetTab \"${statusColLet}${rNo}:${statusColLet}${rNo}\"); data = $dSt; value_input = 'RAW' }",
        "                [void]$ops.Add($vOp); [void]$prefixOps.Add($vOp)",
        "            }",
        "            if ($histColLet) {",
        "                $prevTxt = [string]$liveRec[$histKey]",
        "                $tag = \"已被 $newTid 替换\"",
        "                $newHist = if (-not $prevTxt) { $tag } elseif ($prevTxt.Contains($tag)) { $prevTxt } else { \"$prevTxt | $tag\" }",
        "                $dHi = New-Object System.Collections.ArrayList; $cHi = New-Object System.Collections.ArrayList; [void]$cHi.Add($newHist); [void]$dHi.Add($cHi)",
        "                $hOp = [ordered]@{ op = 'write'; range = (_FormatRange $sheetTab \"${histColLet}${rNo}:${histColLet}${rNo}\"); data = $dHi; value_input = 'RAW' }",
        "                [void]$ops.Add($hOp); [void]$prefixOps.Add($hOp)",
        "            }",
        "            [void]$voidedRows.Add([ordered]@{ row_number = $rNo; task_id = $oldTid; replaced_by = $newTid })",
        "        }",
        "    }",
        "",
        "    # Prepare all new rows across all checked projects",
        "    $startRow = $nextRow",
        "    $endRow = $startRow + $activeItems.Count - 1",
        "    $newRows21 = New-Object System.Collections.ArrayList",
        "    $writtenRows = New-Object System.Collections.ArrayList",
        "    $projSummaryMap = [ordered]@{}",
        "    $itemFieldMaps = New-Object System.Collections.ArrayList",
        "",
        "    for ($idx = 0; $idx -lt $activeItems.Count; $idx++) {",
        "        $it = $activeItems[$idx]",
        "        $tid = [string](_GetKey $it 'task_id' '')",
        "        $projName = [string](_GetKey $it 'project_name' '')",
        "        $segName = [string](_GetKey $it 'segment_name' '')",
        "        $roundNo = [int](_GetKey $it 'round' 1)",
        "        $reason = [string](_GetKey $it 'submit_reason' 'new')",
        "        $refTxt = [string]$itemRefTexts[$tid]",
        "        $folderUrl = [string]$itemFolderUrls[$tid]",
        "        $upDirId = [string]$projUploadDirs[$projName]",
        "        $rowNum = $startRow + $idx",
        "",
        "        $baseRow = @(_GetKey $it 'prefilled_row' @())",
        "        $r21 = New-Object System.Collections.ArrayList",
        "        for ($c = 0; $c -lt 21; $c++) {",
        "            $v = if ($c -lt $baseRow.Count) { [string]$baseRow[$c] } else { '' }",
        "            [void]$r21.Add($v)",
        "        }",
        "        $r21[4] = $refTxt",
        "        $r21[6] = ''",
        "        $r21[9] = '待领取'",
        "        $r21[14] = $upDirId",
        "        [void]$newRows21.Add($r21)",
        "",
        "        [void]$itemFieldMaps.Add(@{",
        "            task_id = $tid; project_name = $projName; segment_name = $segName",
        "            segment_type = [string](_GetKey $it 'segment_type' '')",
        "            round_label = [string](_GetKey $it 'round_label' \"R$roundNo\")",
        "            aspect_ratio = [string](_GetKey $it 'aspect_ratio' '9:16')",
        "            duration = [string](_GetKey $it 'duration' '10')",
        "            model_name = [string](_GetKey $it 'model_name' '')",
        "            ref_images = $refTxt; folder_url = $folderUrl",
        "            image_order = [string](_GetKey $it 'image_order_text' '')",
        "            prompt = [string](_GetKey $it 'prompt' '')",
        "            assigned_to = ''; status_raw = '待领取'",
        "            fail_note = [string](_GetKey $it 'fail_note' '')",
        "            notes = [string](_GetKey $it 'notes' '')",
        "            upload_dir_id = $upDirId",
        "            standard_dialogue = [string](_GetKey $it 'standard_dialogue' '无对白')",
        "            edit_memo = [string](_GetKey $it 'edit_memo' '')",
        "            submitted_at = [string](_GetKey $it 'submitted_at' '')",
        "        })",
        "        [void]$writtenRows.Add([ordered]@{",
        "            row_number = $rowNum; task_id = $tid; project_name = $projName",
        "            segment_name = $segName; round = $roundNo; submit_reason = $reason",
        "            upload_dir_id = $upDirId",
        "        })",
        "        if (-not $projSummaryMap.Contains($projName)) {",
        "            $projSummaryMap[$projName] = [ordered]@{ project_name = $projName; written = 0; rework = 0; upload_dir_id = $upDirId }",
        "        }",
        "        $projSummaryMap[$projName]['written'] = [int]$projSummaryMap[$projName]['written'] + 1",
        "        if ($roundNo -gt 1 -or $reason -in @('rework','forced_rework','failed')) {",
        "            $projSummaryMap[$projName]['rework'] = [int]$projSummaryMap[$projName]['rework'] + 1",
        "        }",
        "    }",
        "",
        "    $appendedRange = _FormatRange $sheetTab \"A${startRow}:U${endRow}\"",
        "    if ($isStandard21) {",
        "        [void]$ops.Add([ordered]@{ op = 'write'; range = $appendedRange; data = $newRows21; value_input = 'RAW' })",
        "    } else {",
        "        $writeFields = @('task_id','project_name','segment_name','segment_type','round_label','aspect_ratio','duration','model_name','ref_images','folder_url','image_order','prompt','assigned_to','status_raw','fail_note','notes','upload_dir_id','standard_dialogue','edit_memo','submitted_at')",
        "        foreach ($fk in $writeFields) {",
        "            if (-not $colMap.ContainsKey($fk)) { continue }",
        "            $cl = _ColLetter ([int]$colMap[$fk])",
        "            $colData = New-Object System.Collections.ArrayList",
        "            $anyVal = $false",
        "            foreach ($fm in $itemFieldMaps) {",
        "                $v = [string]$fm[$fk]",
        "                if ($v) { $anyVal = $true }",
        "                $cellRow = New-Object System.Collections.ArrayList; [void]$cellRow.Add($v); [void]$colData.Add($cellRow)",
        "            }",
        "            if ($anyVal -or $fk -in @('task_id','status_raw')) {",
        "                [void]$ops.Add([ordered]@{ op = 'write'; range = (_FormatRange $sheetTab \"${cl}${startRow}:${cl}${endRow}\"); data = $colData; value_input = 'RAW' })",
        "            }",
        "        }",
        "        $appendedRange = _FormatRange $sheetTab \"A${startRow}:Z${endRow}\"",
        "    }",
        "",
        "    $opsPath = Join-Path $auxDir 'sheet_ops.json'",
        "    _WriteTextAtomic $opsPath (_ToJson $ops -Compress)",
        "",
        "    # 7. Execute single batched sheet write (auto-fallback to append if grid row limit hit)",
        "    $batchOut = gsheets mutate batch $sheetId -f $opsPath --value-input RAW --json 2>&1",
        "    if ($LASTEXITCODE -ne 0) {",
        "        $errTxt = ($batchOut -join \"`n\")",
        "        if ($isStandard21 -and ($errTxt -match 'exceeds grid limits|grid')) {",
        "            $fbOps = New-Object System.Collections.ArrayList",
        "            foreach ($po in $prefixOps) { [void]$fbOps.Add($po) }",
        "            [void]$fbOps.Add([ordered]@{ op = 'append'; range = (_FormatRange $sheetTab \"A${headerRowNum}\"); data = $newRows21; value_input = 'RAW' })",
        "            $fbPath = Join-Path $auxDir 'sheet_ops_fallback.json'",
        "            _WriteTextAtomic $fbPath (_ToJson $fbOps -Compress)",
        "            $batchOut = gsheets mutate batch $sheetId -f $fbPath --value-input RAW --json 2>&1",
        "            if ($LASTEXITCODE -ne 0) { throw \"gsheets mutate batch fallback failed: $($batchOut -join ' ')\" }",
        "            $mRng = [regex]::Match(($batchOut -join \"`n\"), '!([A-Za-z]+)(\\d+):([A-Za-z]+)(\\d+)')",
        "            if ($mRng.Success) {",
        "                $startRow = [int]$mRng.Groups[2].Value",
        "                $endRow = [int]$mRng.Groups[4].Value",
        "                $appendedRange = _FormatRange $sheetTab \"$($mRng.Groups[1].Value)${startRow}:$($mRng.Groups[3].Value)${endRow}\"",
        "                for ($k = 0; $k -lt $writtenRows.Count; $k++) { $writtenRows[$k]['row_number'] = $startRow + $k }",
        "            }",
        "        } else {",
        "            throw \"gsheets mutate batch failed: $errTxt\"",
        "        }",
        "    }",
        "",
        "    $projSummaryList = New-Object System.Collections.ArrayList",
        "    foreach ($pk in $projSummaryMap.Keys) { [void]$projSummaryList.Add($projSummaryMap[$pk]) }",
        "",
        "    $resObj = [ordered]@{",
        "        ok = $true",
        "        batch_id = $batchId",
        "        executed_at = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')",
        "        sheet_id = $sheetId",
        "        sheet_tab = $sheetTab",
        "        assign_mode = $assignMode",
        "        header_row = $headerRowNum",
        "        is_standard_21 = $isStandard21",
        "        col_letters = $colLetters",
        "        appended_start_row = $startRow",
        "        appended_end_row = $endRow",
        "        appended_range = $appendedRange",
        "        uploaded_count = $uploadedCount",
        "        reused_image_count = $reusedImageCount",
        "        written_count = $writtenRows.Count",
        "        voided_count = $voidedRows.Count",
        "        skipped_live_count = $skippedLiveIds.Count",
        "        skipped_live_ids = $skippedLiveIds",
        "        voided_rows = $voidedRows",
        "        written_rows = $writtenRows",
        "        projects_summary = $projSummaryList",
        "        active_workload = $activeWorkload",
        "        aux_files = [ordered]@{ dashboard = $dashFile; members = $membersFile; auth = $authFile; notices = $noticesFile; sheet_ops = $opsPath }",
        "        errors = $errors",
        "    }",
        "    _WriteTextAtomic $resultPath (_ToJson $resObj)",
        "    $colAssign = if ($colLetters.Contains('assigned_to')) { $colLetters['assigned_to'] } else { 'G' }",
        "    $colStatus = if ($colLetters.Contains('status_raw')) { $colLetters['status_raw'] } else { 'J' }",
        "    Write-Host \"SCRIPT_OK=1\"",
        "    Write-Host \"BATCH_ID=$batchId\"",
        "    Write-Host \"UPLOADED=$uploadedCount\"",
        "    Write-Host \"REUSED_IMAGES=$reusedImageCount\"",
        "    Write-Host \"WRITTEN=$($writtenRows.Count)\"",
        "    Write-Host \"VOIDED=$($voidedRows.Count)\"",
        "    Write-Host \"SKIPPED_LIVE=$($skippedLiveIds.Count)\"",
        "    Write-Host \"APPENDED_RANGE=$appendedRange\"",
        "    Write-Host \"COL_ASSIGN=$colAssign\"",
        "    Write-Host \"COL_STATUS=$colStatus\"",
        "    Write-Host \"RESULT_PATH=$resultPath\"",
        "} catch {",
        "    $msg = $_.Exception.Message",
        "    [void]$errors.Add($msg)",
        "    $failObj = [ordered]@{ ok = $false; executed_at = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'); errors = $errors }",
        "    try { _WriteTextAtomic $resultPath (_ToJson $failObj) } catch {}",
        "    Write-Error \"MUSE_BATCH_ERROR: $msg\"",
        "    exit 1",
        "}",
    ]
    return "\n".join(lines) + "\n"


def build_combined_submission_batch(
    projects: list[dict[str, Any]],
    sheet_rows: list[dict[str, Any]] | None,
    *,
    sheet_id: str,
    sheet_tab: str = DEFAULT_MUSE_SHEET_TAB,
    drive_root_id: str = "",
    default_model: str = "",
    aspect_ratio: str = "9:16",
    include_rework: bool = False,
    rework_only: bool = False,
    include_missing_in_rework: bool = True,
    include_failed: bool = True,
    only_segment_names: set[str] | list[str] | None = None,
    per_project_options: dict[str, dict[str, Any]] | None = None,
    assign_mode: str = "auto_assign",
    batch_root_dir: str | Path = "",
    write_files: bool = True,
    write_per_project_manifests: bool = True,
) -> dict[str, Any]:
    """将多个勾选故事项目合并打包为 1 份联合清单 JSON + 1 份自包含 PowerShell 批量执行脚本。

    核心收益：
    - 彻底消除多项目并发提交时的 Google 表格抢行/覆盖竞态（始终只入队 1 条协同任务）；
    - 软件端预计算 100% 确定性字段（含 21 列 `prefilled_row`、按 SHA-256 哈希去重映射、返修 `void_rows` 与上传+写表脚本），
      AI 仅需 1 次运行预生成脚本 + 处理轻量选人/发公告。
    """
    opts_map = per_project_options if isinstance(per_project_options, dict) else {}
    clean_sheet_id = extract_spreadsheet_id(sheet_id) or str(sheet_id or "").strip()
    clean_tab = str(sheet_tab or DEFAULT_MUSE_SHEET_TAB).strip() or DEFAULT_MUSE_SHEET_TAB
    clean_drive_root = extract_drive_folder_id(drive_root_id) or str(drive_root_id or "").strip()
    norm_assign_mode = "open_pool" if str(assign_mode or "").strip().lower() == "open_pool" else "auto_assign"
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    batch_id = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

    plans: list[tuple[dict[str, Any], dict[str, Any]]] = []
    projects_included: list[dict[str, Any]] = []
    all_items: list[dict[str, Any]] = []
    all_void_rows: list[dict[str, Any]] = []
    seen_void_keys: set[tuple[int, str]] = set()
    skipped_completed: list[str] = []
    skipped_active: list[str] = []
    skipped_rework_unmoved: list[str] = []
    skipped_not_rework: list[str] = []
    skipped_invalid: list[str] = []
    warnings: list[str] = []

    total_images = 0
    unique_upload_images = 0
    reused_images = 0

    for proj in (projects or []):
        pname = str(proj.get("name") or "").strip()
        pdir = str(proj.get("dir") or "").strip()
        p_opt = opts_map.get(pdir) or opts_map.get(pname) or {}
        plan = build_submission_manifest(
            proj,
            sheet_rows,
            sheet_id=clean_sheet_id,
            sheet_tab=clean_tab,
            drive_root_id=clean_drive_root,
            default_model=default_model,
            aspect_ratio=aspect_ratio,
            include_rework=include_rework,
            rework_only=rework_only,
            include_missing_in_rework=include_missing_in_rework,
            include_failed=include_failed,
            only_segment_names=only_segment_names,
            local_rework_segments=p_opt.get("local_rework_segments"),
            global_notes=str(p_opt.get("global_notes") or ""),
            review_notes_map=p_opt.get("review_notes_map"),
            assign_mode=norm_assign_mode,
            write_file=False,
        )
        skipped_completed.extend(f"[{pname}] {x}" for x in plan["skipped_completed"])
        skipped_active.extend(f"[{pname}] {x}" for x in plan["skipped_active"])
        skipped_rework_unmoved.extend(f"[{pname}] {x}" for x in (plan.get("skipped_rework_unmoved") or []))
        skipped_not_rework.extend(f"[{pname}] {x}" for x in (plan.get("skipped_not_rework") or []))
        skipped_invalid.extend(f"[{pname}] {x}" for x in plan["skipped_invalid"])
        warnings.extend(f"[{pname}] {x}" for x in plan["warnings"])

        if not plan["items"]:
            continue

        plans.append((proj, plan))
        # Within the same project, deduplicate identical local image SHA-256 across segments
        proj_seen_sha: set[str] = set()
        proj_upload_cnt = 0
        proj_reused_cnt = 0
        proj_rework_cnt = 0
        for it in plan["items"]:
            all_items.append(it)
            img_files = it.get("image_files") or []
            total_images += len(img_files)
            if it.get("reuse_ref_images_text"):
                proj_reused_cnt += len(img_files)
            else:
                for im in img_files:
                    sha = str(im.get("sha256") or "")
                    if im.get("reused_url") or (sha and sha in proj_seen_sha):
                        proj_reused_cnt += 1
                    else:
                        proj_upload_cnt += 1
                        if sha:
                            proj_seen_sha.add(sha)
            if int(it.get("round") or 1) > 1 or str(it.get("submit_reason") or "") in ("rework", "forced_rework", "failed"):
                proj_rework_cnt += 1
            for vr in (it.get("void_rows") or []):
                vk = (int(vr.get("row_number") or 0), str(vr.get("task_id") or ""))
                if vk not in seen_void_keys:
                    seen_void_keys.add(vk)
                    all_void_rows.append(vr)

        unique_upload_images += proj_upload_cnt
        reused_images += proj_reused_cnt
        meta = proj.get("meta") if isinstance(proj.get("meta"), dict) else {}
        projects_included.append({
            "project_name": pname,
            "project_dir": pdir,
            "project_task_id": str(meta.get("task_id") or "").strip(),
            "item_count": len(plan["items"]),
            "image_count": int(plan["total_images"] or 0),
            "upload_image_count": proj_upload_cnt,
            "reused_image_count": proj_reused_cnt,
            "rework_count": proj_rework_cnt,
            "manifest_path": str(plan["manifest_path"]),
        })

    # Choose batch directory: <batch_root_dir>/.muse_submit_batch (dot-prefixed so story scanner ignores it)
    base_dir: Path | None = None
    if str(batch_root_dir or "").strip():
        cand = Path(str(batch_root_dir).strip())
        if cand.is_dir():
            base_dir = cand
    if base_dir is None and projects_included:
        first_pdir = Path(projects_included[0]["project_dir"])
        if len(projects_included) > 1 and first_pdir.parent.is_dir():
            base_dir = first_pdir.parent
        elif first_pdir.is_dir():
            base_dir = first_pdir
        elif first_pdir.parent.is_dir():
            base_dir = first_pdir.parent
    batch_dir = (base_dir / SUBMIT_BATCH_SUBDIR) if base_dir is not None else Path(SUBMIT_BATCH_SUBDIR)
    manifest_path = batch_dir / SUBMIT_BATCH_MANIFEST_FILENAME
    script_path = batch_dir / SUBMIT_BATCH_SCRIPT_FILENAME
    result_path = batch_dir / SUBMIT_BATCH_RESULT_FILENAME
    aux_dir = batch_dir / "aux"

    batch_manifest = {
        "schema": "flowcue_muse_sheet_submit_batch_v3",
        "batch_id": batch_id,
        "generated_at": now_str,
        "sheet_id": clean_sheet_id,
        "sheet_tab": clean_tab,
        "drive_root_id": clean_drive_root,
        "assign_mode": norm_assign_mode,
        "default_headers": list(MUSE_SHEET_HEADERS),
        "project_count": len(projects_included),
        "projects": projects_included,
        "total_items": len(all_items),
        "total_images": total_images,
        "unique_upload_images": unique_upload_images,
        "reused_images": reused_images,
        "void_rows": all_void_rows,
        "items": all_items,
    }
    script_code = build_batch_upload_and_write_ps1(manifest_path, result_path, aux_dir)

    if write_files and all_items:
        batch_dir.mkdir(parents=True, exist_ok=True)
        tmp_m = manifest_path.with_suffix(".tmp")
        tmp_m.write_text(json.dumps(batch_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_m, manifest_path)

        # CRITICAL for Windows PowerShell 5.1: write .ps1 with UTF-8 BOM (utf-8-sig) so Chinese string literals parse cleanly on all locales!
        tmp_s = script_path.with_suffix(".tmp")
        tmp_s.write_text(script_code, encoding="utf-8-sig")
        os.replace(tmp_s, script_path)

        if write_per_project_manifests:
            for _proj, plan in plans:
                pm = Path(plan["manifest_path"])
                if pm.parent.is_dir():
                    tmp_p = pm.with_suffix(".tmp")
                    tmp_p.write_text(json.dumps(plan["manifest"], ensure_ascii=False, indent=2), encoding="utf-8")
                    os.replace(tmp_p, pm)

    return {
        "batch_id": batch_id,
        "batch_dir": str(batch_dir),
        "manifest": batch_manifest,
        "manifest_path": str(manifest_path),
        "script_path": str(script_path),
        "script_code": script_code,
        "result_path": str(result_path),
        "aux_dir": str(aux_dir),
        "plans": plans,
        "projects_included": projects_included,
        "items": all_items,
        "void_rows": all_void_rows,
        "total_projects": len(projects_included),
        "total_items": len(all_items),
        "total_images": total_images,
        "unique_upload_images": unique_upload_images,
        "reused_images": reused_images,
        "skipped_completed": skipped_completed,
        "skipped_active": skipped_active,
        "skipped_rework_unmoved": skipped_rework_unmoved,
        "skipped_not_rework": skipped_not_rework,
        "skipped_invalid": skipped_invalid,
        "warnings": warnings,
    }


def _backup_existing_video(project_dir: Path, existing_path: Path) -> str:
    """将已有旧视频无损移入 <项目目录>/videos/返修/，绝不直接覆写。"""
    if not existing_path.is_file():
        return ""
    backup_dir = project_dir / "videos" / "返修"
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = backup_dir / f"{existing_path.stem}_{ts}{existing_path.suffix}"
    counter = 1
    while dest.exists():
        dest = backup_dir / f"{existing_path.stem}_{ts}_{counter}{existing_path.suffix}"
        counter += 1
    shutil.move(str(existing_path), str(dest))
    return str(dest)


def download_muse_segment_video(
    project_dir: str | Path,
    seg: dict[str, Any],
    video_url: str,
    *,
    task_id: str = "",
    round_no: int = 1,
    skip_if_same: bool = False,
    proxy: str = "",
    cookies_file: str = "",
    progress_cb: Callable[[str], None] | None = None,
    is_cancelled_cb: Callable[[], bool] | None = None,
    downloader_fn: Callable[[str, Path], tuple[Path | None, str]] | None = None,
    probe_fn: Callable[[Path], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """下载单个 Muse 成品视频到 <项目目录>/videos/<clean_stem>.mp4（保留原片、自动校验、旧片备份）。"""
    proj_path = Path(project_dir)
    seg_name = str(seg.get("name") or "").strip()
    clean_stem = str(seg.get("clean_stem") or seg_name or "segment").strip()
    url = extract_first_http_url(video_url)
    if not url:
        return {"ok": False, "video_path": "", "backed_up_to": "", "error": "成品链接为空或格式无效"}

    videos_dir = proj_path / "videos"
    videos_dir.mkdir(parents=True, exist_ok=True)
    target_mp4 = Path(str(seg.get("target_video_path") or (videos_dir / f"{clean_stem}.mp4")))
    target_mp4.parent.mkdir(parents=True, exist_ok=True)

    cur_fid = extract_gdrive_file_id(url)
    cur_url_norm = _normalize_media_url(url)
    if skip_if_same and seg_name:
        existing_tracker = load_download_tracker(proj_path)
        prev_rec = _find_tracker_record(existing_tracker, seg_name, task_id, cur_fid, url)
        if prev_rec:
            known_fids, known_urls = _tracker_known_sets(prev_rec)
            matched_same = (cur_fid in known_fids) if cur_fid else bool(cur_url_norm and cur_url_norm in known_urls)
            if matched_same:
                prev_vp_str = str(seg.get("video_path") or "").strip()
                for cand in ([Path(prev_vp_str)] if prev_vp_str else []) + [target_mp4]:
                    try:
                        if cand.is_file() and cand.stat().st_size >= MIN_VALID_VIDEO_BYTES:
                            return {
                                "ok": True,
                                "skipped": True,
                                "video_path": str(cand),
                                "backed_up_to": "",
                                "size_bytes": int(cand.stat().st_size),
                                "error": "",
                            }
                    except OSError:
                        pass
                # 纵深防御：若旧片已被 AI返修 移走且本地仍标为「🔁 返修」，绝不把同一条返修前旧链接重新拉回
                try:
                    from models.story_edit_notes import get_segment_note_state, load_project_edit_notes
                    _en = load_project_edit_notes(proj_path, proj_path.name)
                    if get_segment_note_state(_en, seg_name).get("note_mode") == "rework":
                        return {
                            "ok": True,
                            "skipped": True,
                            "skip_reason": "rework_old_link",
                            "video_path": "",
                            "backed_up_to": "",
                            "size_bytes": 0,
                            "error": "",
                        }
                except Exception:
                    pass

    tmp_dir = videos_dir / f".muse_tmp_{uuid.uuid4().hex[:8]}"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    try:
        if downloader_fn is not None:
            raw_file, err = downloader_fn(url, tmp_dir)
        else:
            src_type = classify_ref_url(url)
            if src_type == "gdrive":
                raw_file, err = _download_gdrive(
                    url,
                    tmp_dir,
                    proxy=proxy,
                    cookies_file=cookies_file,
                    progress_cb=progress_cb,
                    is_cancelled_cb=is_cancelled_cb,
                )
            elif src_type in ("direct_media", "generic_web"):
                raw_file, err = _download_direct_media(
                    url,
                    tmp_dir,
                    proxy=proxy,
                    progress_cb=progress_cb,
                    is_cancelled_cb=is_cancelled_cb,
                )
            else:
                return {"ok": False, "video_path": "", "backed_up_to": "", "error": f"不支持的成品链接类型：{src_type}"}

        if not raw_file or not Path(raw_file).is_file():
            hint = err or "下载未产出文件"
            if "html" in hint.lower() or "权限" in hint or "登录" in hint or "403" in hint:
                hint += "（请确认 Muse 成品文件/父目录已设为「知道链接的人可查看」）"
            return {"ok": False, "video_path": "", "backed_up_to": "", "error": hint}

        raw_path = Path(raw_file)
        if _is_html_file(raw_path):
            return {
                "ok": False,
                "video_path": "",
                "backed_up_to": "",
                "error": "下载到的是 HTML 登录/报错页而非视频，请确认 Google Drive 成品文件或父目录已设为「知道链接的人可查看」。",
            }
        size_bytes = raw_path.stat().st_size
        if size_bytes < MIN_VALID_VIDEO_BYTES:
            return {
                "ok": False,
                "video_path": "",
                "backed_up_to": "",
                "error": f"下载文件过小（仅 {size_bytes} 字节），疑似无效或未共享的链接。",
            }

        health = (probe_fn or _probe_video_health)(raw_path)
        if not health.get("valid"):
            return {
                "ok": False,
                "video_path": "",
                "backed_up_to": "",
                "error": "视频文件完整性校验未通过（无法解析有效视频流），已保留原片未覆盖。",
            }

        # 保留原始扩展名（通常 .mp4；若是 .mov/.webm 仍按目标 .mp4 落盘以兼容现有扫描器）
        backed_up: list[str] = []
        existing_candidates: list[Path] = []
        prev_vp = str(seg.get("video_path") or "").strip()
        if prev_vp:
            existing_candidates.append(Path(prev_vp))
        existing_candidates.append(target_mp4)
        seen_resolved: set[str] = set()
        for cand in existing_candidates:
            try:
                key = str(cand.resolve()).lower()
            except OSError:
                key = str(cand).lower()
            if key in seen_resolved:
                continue
            seen_resolved.add(key)
            if cand.is_file():
                bk = _backup_existing_video(proj_path, cand)
                if bk:
                    backed_up.append(bk)

        shutil.move(str(raw_path), str(target_mp4))

        tracker = load_download_tracker(proj_path)
        prev_entry = tracker.get(seg_name) if isinstance(tracker.get(seg_name), dict) else {}
        known_fids = list(dict.fromkeys([
            x for x in [*(prev_entry.get("known_file_ids") or []), prev_entry.get("file_id"), cur_fid]
            if str(x or "").strip()
        ]))[-16:]
        known_urls = list(dict.fromkeys([
            x for x in [*(prev_entry.get("known_urls") or []), _normalize_media_url(prev_entry.get("video_url")), cur_url_norm]
            if str(x or "").strip()
        ]))[-16:]
        tracker[seg_name] = {
            "seg_name": seg_name,
            "clean_stem": clean_stem,
            "task_id": str(task_id or "").strip(),
            "round": int(round_no or 1),
            "video_url": url,
            "file_id": cur_fid,
            "known_file_ids": known_fids,
            "known_urls": known_urls,
            "video_path": str(target_mp4),
            "size_bytes": size_bytes,
            "duration": float(health.get("duration") or 0.0),
            "width": int(health.get("width") or 0),
            "height": int(health.get("height") or 0),
            "downloaded_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        save_download_tracker(proj_path, tracker)

        marked_reworked = False
        try:
            from models.story_edit_notes import mark_project_segment_reworked
            marked_reworked = bool(mark_project_segment_reworked(proj_path, seg_name, proj_path.name))
        except Exception:
            marked_reworked = False

        return {
            "ok": True,
            "video_path": str(target_mp4),
            "backed_up_to": "; ".join(backed_up),
            "size_bytes": size_bytes,
            "duration": float(health.get("duration") or 0.0),
            "width": int(health.get("width") or 0),
            "height": int(health.get("height") or 0),
            "marked_reworked": marked_reworked,
            "error": "",
        }
    except DownloadCancelledError:
        return {"ok": False, "video_path": "", "backed_up_to": "", "error": "下载已取消", "cancelled": True}
    except Exception as e:
        return {"ok": False, "video_path": "", "backed_up_to": "", "error": f"下载或归位异常：{e}"}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
