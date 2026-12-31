# -*- coding: utf-8 -*-
"""
🎨 GPT 生图任务队列、表格批量导入、今日异常账号登记与多图落盘模型 (GptImageModel)
"""
from __future__ import annotations

import base64
import copy
import csv
import hashlib
import io
import json
import os
import re
import shutil
import threading
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from contextlib import contextmanager
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Iterable, List, Optional

from services.archive_helper import COMPLETED_ARCHIVE_DIRNAME, move_folder_to_completed
from services.file_lock import InterProcessFileLock, lock_path_for
from services.gpt_image_collage import ensure_png_if_webp, guess_image_ext

GPT_IMAGE_SIZES = ["", "9:16", "16:9", "1:1", "3:4", "4:3", "2:3", "3:2"]

GPT_STAGE_ASSETS = "assets"
GPT_STAGE_KEYFRAMES = "keyframes"
GPT_VALID_STAGES = (GPT_STAGE_ASSETS, GPT_STAGE_KEYFRAMES)
GPT_PROJECT_SUBDIRS = (
    "01_剧本与分镜",
    "02_资产库_Batch1",
    "03_剧情关键帧_Batch2",
    "04_FlowCue任务单",
    "05_Muse视频提示词与派单",
)
GPT_STAGE_SUBDIRS = {
    GPT_STAGE_ASSETS: "02_资产库_Batch1",
    GPT_STAGE_KEYFRAMES: "03_剧情关键帧_Batch2",
}
GPT_STAGE_LABELS = {
    GPT_STAGE_ASSETS: "🟢 绿幕/资产库 (Batch1)",
    GPT_STAGE_KEYFRAMES: "🎬 剧情关键帧 (Batch2)",
}
DEFAULT_PROJECT_NAME = "未分组任务"
REVIEW_NOTES_FILENAME = "gpt_review_notes.json"
SLOTS_MANIFEST_FILENAME = "gpt_slots_manifest.json"
PROJECT_INTAKE_FILENAME = "project_intake.json"
REWORK_ARCHIVE_DIRNAME = "返修"
DELETED_ARCHIVE_DIRNAME = "已删除"
_IGNORED_ROOT_DIRNAMES = {REWORK_ARCHIVE_DIRNAME, DELETED_ARCHIVE_DIRNAME, COMPLETED_ARCHIVE_DIRNAME}
ACCOUNT_COOLDOWN_HOURS = 18.0
ACCOUNT_COOLDOWN_SECONDS = int(ACCOUNT_COOLDOWN_HOURS * 3600)
QUOTA_DEFAULT_COOLDOWN_HOURS = 24.0
QUOTA_DEFAULT_COOLDOWN_SECONDS = int(QUOTA_DEFAULT_COOLDOWN_HOURS * 3600)
IMAGE_ENGINES = ("gpt", "flow", "gpt_then_flow")
FLOW_IMAGE_MODELS = ("nano_banana_3", "nano_banana_2_1", "nano_banana_2_lite")
FLOW_IMAGE_MODEL_LABELS = {
    "nano_banana_3": "🍌 Nano Banana 3",
    "nano_banana_2_1": "🍌 Nano Banana 2.1",
    "nano_banana_2_lite": "🍌 Nano Banana 2 Lite",
}
FLOW_IMAGE_RESOLUTIONS = ("2K", "1K")
FLOW_IMAGE_THINKING_LEVELS = ("中", "低", "高")
_IMAGE_FILE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
_SONG_AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac"}
SONG_ASSET_SUBDIR = "歌曲资产"

_KEYFRAME_SLOT_RE = re.compile(r"^(\d+)(?:-加(\d*))?$")
_KEYFRAME_LEADING_SLOT_RE = re.compile(r"^(\d{1,3})(?:-加(\d*))?(?:[\s_\-\.]+.+)$")
_SLOT_VARIANT_SUFFIX_RE = re.compile(r"(?:[-_](?:\d+|v\d+))$", re.I)
_VARIANT_TAIL_RE = re.compile(r"([-_])(v?)(\d+)$", re.I)
CROSS_TASK_DUP_MIN_BYTES = 8192


class CrossTaskImageCollisionError(ValueError):
    """防串图拦截：即将保存的图片与另一条不同任务已保存的图片字节完全相同。"""

    def __init__(
        self,
        message: str,
        *,
        other_task_id: str = "",
        other_slot_label: str = "",
        other_project_name: str = "",
        sha256: str = "",
    ):
        super().__init__(message)
        self.other_task_id = str(other_task_id or "")
        self.other_slot_label = str(other_slot_label or "")
        self.other_project_name = str(other_project_name or "")
        self.sha256 = str(sha256 or "")

_SAFE_FILE_RE = re.compile(r'[<>:"/\\|?*\r\n\t]')
_COL_LETTERS_RE = re.compile(r"^([A-Za-z]+)")

_NAME_ALIASES = {"任务名称", "名称", "任务名", "文件名", "图名", "name", "task_name", "title", "filename"}
_PROMPT_ALIASES = {"描述词", "提示词", "文案", "prompt", "description", "text", "desc"}
_IMAGES_ALIASES = {"图片链接", "图片", "参考图", "图片路径", "images", "image", "image_urls", "image_url", "refs", "ref"}
_SIZE_ALIASES = {"尺寸", "比例", "画幅", "size", "aspect_ratio", "ratio"}
_OUT_DIR_ALIASES = {"保存路径", "输出目录", "output_dir", "save_dir", "dir"}
_PROJECT_ALIASES = {"大任务", "大任务名", "项目名称", "项目名", "项目", "project_name", "project"}
_STAGE_ALIASES = {"阶段", "板块", "步骤", "stage", "batch"}

_INTAKE_CODE_ALIASES = {"编号", "任务编号", "序号", "项目编号", "id", "code", "task_code", "no", "num"}
_INTAKE_MANAGER_ALIASES = {"管理员", "负责人", "归属", "剪辑", "操作人", "manager", "owner", "admin", "assignee"}
_INTAKE_URL_ALIASES = {"参考", "链接", "参考链接", "参考视频链接", "视频链接", "原视频链接", "url", "link", "ref_url", "video_url"}
_INTAKE_ZH_ALIASES = {"中文文案", "中文", "中文脚本", "中文稿", "zh", "chinese", "chinese_script"}
_INTAKE_FOREIGN_ALIASES = {
    "外语文案", "葡语文案", "西语文案", "西班牙语文案", "英语文案", "英文文案",
    "法语文案", "德语文案", "意语文案", "日语文案", "韩语文案", "原文", "原文文案",
    "口播文案", "外语", "外语口播", "foreign_script", "oral_script", "script", "original",
}
_INTAKE_NOTE_ALIASES = {"备注", "老板备注", "修改备注", "需求备注", "要求", "说明", "note", "notes", "boss_note", "remark"}
_INTAKE_KEYFRAME_URL_ALIASES = {
    "关键帧链接", "关键帧", "关键帧参考", "关键帧参考链接", "截图链接", "参考图链接",
    "云盘链接", "keyframe_url", "keyframe_ref_url", "keyframes_url", "ref_images_url",
}
_LEGACY_FOUR_COL_MAPPING = ["task_code", "manager", "ref_url", "boss_note"]
_DEFAULT_SEVEN_COL_MAPPING = [
    "task_code", "manager", "ref_url", "chinese_script", "foreign_script", "boss_note", "keyframe_ref_url"
]


def _clean_name_token(raw: str) -> str:
    s = _SAFE_FILE_RE.sub("_", str(raw or "").strip())
    s = re.sub(r"\s+", "", s).strip(".-_ ")
    return s


_TASK_CODE_PREFIX_RE = re.compile(r"^([A-Za-z]{1,6}\d{2,10})(?:[-_\s]|$)")


def extract_project_task_code(project_name: str, intake: dict | None = None) -> str:
    """Extracts normalized uppercase task code (e.g. 'T000055') from intake or folder name prefix."""
    if isinstance(intake, dict):
        tc = str(intake.get("task_code") or "").strip()
        if tc:
            return tc.upper()
    raw = str(project_name or "").strip()
    if not raw:
        return ""
    m = _TASK_CODE_PREFIX_RE.match(raw)
    return m.group(1).upper() if m else ""


def _normalize_ref_url_key(url: str) -> str:
    s = str(url or "").strip()
    if not s:
        return ""
    return s.rstrip("/").lower()


def build_four_col_project_name(
    task_code: str,
    manager: str,
    short_title: str = "待分析",
    date_str: str = "",
) -> str:
    """Builds canonical FlowCue project folder name: `<编号>-<管理员>-<视频简短名称>-<YYYY-MM-DD>`."""
    dt = str(date_str or "").strip() or datetime.now().strftime("%Y-%m-%d")
    parts = [
        _clean_name_token(task_code),
        _clean_name_token(manager),
        _clean_name_token(short_title) or "待分析",
        _clean_name_token(dt),
    ]
    joined = "-".join(p for p in parts if p)
    return sanitize_project_folder_name(joined) or f"项目-{dt}"


def _rebase_path_prefix(path_str: str, old_dir: Path, new_dir: Path) -> str:
    """Rebases a file/directory path from old_dir to new_dir (case-insensitive & 8.3 short-path safe on Windows)."""
    raw = str(path_str or "").strip()
    if not raw:
        return raw
    try:
        old_abs = os.path.normpath(str(Path(old_dir).resolve()))
        new_abs = os.path.normpath(str(Path(new_dir).resolve()))
        raw_abs = os.path.normpath(str(Path(raw).resolve()))
        old_cmp = os.path.normcase(old_abs)
        raw_cmp = os.path.normcase(raw_abs)
        if raw_cmp == old_cmp:
            return new_abs
        prefix = old_cmp + os.sep
        if raw_cmp.startswith(prefix):
            rel = raw_abs[len(old_abs) + 1 :]
            return os.path.normpath(os.path.join(new_abs, rel))
    except Exception:
        pass
    return raw


@lru_cache(maxsize=2048)
def sanitize_project_folder_name(name: str, default: str = "") -> str:
    cleaned = _SAFE_FILE_RE.sub("_", str(name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(".")
    if not cleaned or cleaned in (".", ".."):
        return default
    return cleaned[:120]


def normalize_gpt_stage(raw: str, default: str = GPT_STAGE_ASSETS) -> str:
    s = str(raw or "").strip().lower()
    if not s:
        return default
    if s in ("keyframes", "keyframe", "kf", "batch2", "2", "step2") or any(k in s for k in ("关键帧", "剧情", "batch2")):
        return GPT_STAGE_KEYFRAMES
    if s in ("assets", "asset", "batch1", "1", "step1") or any(k in s for k in ("资产", "绿幕", "batch1")):
        return GPT_STAGE_ASSETS
    return default


def normalize_review_status(raw: str, default: str = "pending") -> str:
    s = str(raw or "").strip().lower()
    if not s:
        return default
    if s in ("approved", "pass", "ok", "通过", "✅"):
        return "approved"
    if s in ("rework", "fix", "reject", "需返修", "待返修", "返修", "🔧"):
        return "rework"
    if s in ("pending", "unreviewed", "待审", "待审核"):
        return "pending"
    return default


def format_keyframe_slot_label(num: int, *, insert_idx: int = 0) -> str:
    """格式化剧情关键帧纯数字序号或补插序号：`01`、`02`、`04-加`、`04-加2`。"""
    n = max(0, int(num))
    base = f"{n:02d}"
    if insert_idx <= 0:
        return base
    if insert_idx == 1:
        return f"{base}-加"
    return f"{base}-加{insert_idx}"


def normalize_keyframe_slot_label(val: str) -> str:
    """若传入值已符合关键帧纯序号/补插号规范（如 `5`、`05`、`04-加`、`04-加2`），返回规范化标签；否则返回空串。"""
    raw = str(val or "").strip()
    if not raw:
        return ""
    if "." in raw and Path(raw).suffix.lower() in _IMAGE_FILE_EXTS:
        raw = Path(raw).stem
    m = _KEYFRAME_SLOT_RE.match(raw)
    if not m:
        return ""
    num = int(m.group(1))
    if "-加" in raw:
        ins_raw = m.group(2) or ""
        ins_idx = int(ins_raw) if ins_raw.isdigit() and int(ins_raw) >= 1 else 1
        return format_keyframe_slot_label(num, insert_idx=ins_idx)
    return format_keyframe_slot_label(num)


def is_keyframe_slot_label(val: str) -> bool:
    return bool(normalize_keyframe_slot_label(val))


def extract_leading_keyframe_slot_label(val: str) -> str:
    """
    提取关键帧名称或输出名中的显式帧号前缀（防止 `05_反转近景`、`04-加_补拍` 导入时被错误顺延改号）：
    - 纯编号：`05` -> `05`，`04-加` -> `04-加`；
    - 带语义后缀：`05_反转近景` -> `05`，`04-加_补拍` -> `04-加`，`04-加2 过渡` -> `04-加2`；
    - 字母开头旧名（如 `B2_SEG01_xxx`）：返回空串，按顺序号分配。
    """
    exact = normalize_keyframe_slot_label(val)
    if exact:
        return exact
    raw = str(val or "").strip()
    if not raw:
        return ""
    if "." in raw and Path(raw).suffix.lower() in _IMAGE_FILE_EXTS:
        raw = Path(raw).stem
    m = _KEYFRAME_LEADING_SLOT_RE.match(raw)
    if not m:
        return ""
    num = int(m.group(1))
    has_add = "-加" in raw[: m.end(1) + 4]
    if num == 0 and not has_add:
        return ""
    if has_add:
        ins_raw = m.group(2) or ""
        ins_idx = int(ins_raw) if ins_raw.isdigit() and int(ins_raw) >= 1 else 1
        return format_keyframe_slot_label(num, insert_idx=ins_idx)
    return format_keyframe_slot_label(num)


def extract_slot_base_stem(stem_or_name: str) -> str:
    """从成品文件名提取所属占位主干：`05-2.png` -> `05`、`04-加-2.png` -> `04-加`、`05_2.png` -> `05`。"""
    raw = str(stem_or_name or "").strip()
    if not raw:
        return ""
    if "." in raw and Path(raw).suffix.lower() in _IMAGE_FILE_EXTS:
        raw = Path(raw).stem
    # 先判断本身是否已是合法关键帧占位号（避免误剥离）
    norm_self = normalize_keyframe_slot_label(raw)
    if norm_self:
        return norm_self
    base = _SLOT_VARIANT_SUFFIX_RE.sub("", raw).strip()
    if not base:
        return raw
    norm_base = normalize_keyframe_slot_label(base)
    return norm_base or base


def keyframe_slot_sort_key(label: str) -> tuple:
    """严格按剧情关键帧顺序排序：`00-加` < `01` < `01-加` < `01-加2` < `02` ... < `04` < `04-加` < `05`；旧版字母名自然排序在后。"""
    base = extract_slot_base_stem(label)
    norm = normalize_keyframe_slot_label(base)
    if norm:
        m = _KEYFRAME_SLOT_RE.match(norm)
        if m:
            num = int(m.group(1))
            if "-加" in norm:
                ins_raw = m.group(2) or ""
                ins_idx = int(ins_raw) if ins_raw.isdigit() else 1
                return (0, num, 1, ins_idx, norm.lower())
            return (0, num, 0, 0, norm.lower())
    parts = re.split(r"(\d+)", str(base or label or "").lower())
    nat = tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p)
    return (1, 0, 0, 0, nat)


def variant_file_sort_key(path_or_name: str) -> tuple:
    """同占位多图排序：主图 `05.png` 在前，随后 `05-1.png`、`05-2.png`、`05-3.png`、`05_2.png`。"""
    p = Path(str(path_or_name or ""))
    stem = p.stem
    base = extract_slot_base_stem(stem)
    if stem.lower() == base.lower():
        return (0, 0, p.name.lower())
    m = _VARIANT_TAIL_RE.search(stem)
    if m:
        sep, vflag, num_s = m.group(1), m.group(2), m.group(3)
        tier = 1 if (sep == "-" and not vflag) else (2 if not vflag else 3)
        return (tier, int(num_s), p.name.lower())
    return (4, 0, p.name.lower())


def next_insert_slot_label(
    after_label: str,
    existing_labels: Iterable[str],
    *,
    stage: str = GPT_STAGE_KEYFRAMES,
) -> str:
    """根据前一位占位标签生成不打乱其余序号的补插标签，例如 `04` 后 -> `04-加`，再插 -> `04-加2`。"""
    used = {str(x or "").strip().lower() for x in (existing_labels or []) if str(x or "").strip()}
    clean_after = extract_slot_base_stem(after_label)
    st = normalize_gpt_stage(stage, default=GPT_STAGE_KEYFRAMES)

    if st == GPT_STAGE_KEYFRAMES:
        norm = normalize_keyframe_slot_label(clean_after)
        if norm:
            m = _KEYFRAME_SLOT_RE.match(norm)
            base_num = int(m.group(1)) if m else 0
        elif not clean_after:
            base_num = 0
        else:
            m_digits = re.search(r"(\d+)", clean_after)
            base_num = int(m_digits.group(1)) if m_digits else 0
        idx = 1
        while True:
            cand = format_keyframe_slot_label(base_num, insert_idx=idx)
            if cand.lower() not in used:
                return cand
            idx += 1

    # 资产阶段同样延续前一位名称 + `-加`
    prefix = clean_after or "00"
    prefix = re.sub(r"-加\d*$", "", prefix) or "00"
    idx = 1
    while True:
        cand = f"{prefix}-加" if idx == 1 else f"{prefix}-加{idx}"
        if cand.lower() not in used:
            return cand
        idx += 1


_STORY_LEADING_NUM_RE = re.compile(r"^\d+[_\-\s\.]+")
_STORY_SEP_RE = re.compile(r"[\s_\-]+")
_GPT_SUBDIR_LOWER_SET = {s.lower() for s in GPT_PROJECT_SUBDIRS}


def _story_match_keys(name: str) -> tuple[set[str], set[str], set[str]]:
    """Returns (exact_keys, stripped_num_keys, sep_norm_keys) for robust GPT↔Story project matching."""
    raw = str(name or "").strip()
    if not raw:
        return set(), set(), set()
    clean = sanitize_project_folder_name(raw, "")
    exact = {v.lower() for v in (raw, clean) if v}
    stripped: set[str] = set()
    for v in list(exact):
        base = _STORY_LEADING_NUM_RE.sub("", v).strip()
        if len(base) >= 2 and not base.isdigit():
            stripped.add(base)
    sep_norm: set[str] = set()
    for v in exact | stripped:
        sn = _STORY_SEP_RE.sub("_", v).strip("_")
        if len(sn) >= 2 and not sn.isdigit():
            sep_norm.add(sn)
    return exact, stripped, sep_norm


def _same_resolved_dir(path_a: str | Path, path_b: str | Path) -> bool:
    sa = str(path_a or "").strip()
    sb = str(path_b or "").strip()
    if not sa or not sb:
        return False
    try:
        return str(Path(sa).resolve()).lower() == str(Path(sb).resolve()).lower()
    except OSError:
        return os.path.normcase(os.path.normpath(sa)) == os.path.normcase(os.path.normpath(sb))


def match_gpt_project_to_story(
    project_name: str,
    story_projects: Iterable[dict] | None,
    *,
    gpt_project_dir: str | Path = "",
) -> dict | None:
    """
    判断某个 GPT 大任务是否已经分配进入「🎬 故事视频」阶段。
    匹配优先级：1) 精确同名；2) 忽略前缀序号（如 `01_<项目名>`）；3) 忽略 `-`/`_`/空格差异。
    若 GPT 根目录与故事视频根目录重合，自动排除仅包含 GPT 阶段子目录而无真实视频分镜/大纲/成片的误判。
    """
    pname = str(project_name or "").strip()
    if not pname or pname == DEFAULT_PROJECT_NAME or not story_projects:
        return None
    p_exact, p_strip, p_sep = _story_match_keys(pname)
    if not p_exact:
        return None

    best_rank = 99
    best_info: dict | None = None

    for sp in story_projects:
        if not isinstance(sp, dict):
            continue
        sp_name = str(sp.get("name") or "").strip()
        sp_dir = str(sp.get("dir") or "").strip()
        if not sp_name:
            continue

        s_exact, s_strip, s_sep = _story_match_keys(sp_name)
        if p_exact & s_exact:
            rank = 0
        elif (p_exact & s_strip) or (p_strip & s_exact) or (p_strip & s_strip):
            rank = 1
        elif p_sep & s_sep:
            rank = 2
        else:
            continue

        if rank >= best_rank:
            continue

        raw_segs = [seg for seg in (sp.get("segments") or []) if isinstance(seg, dict)]
        has_merged = bool(str(sp.get("merged_video_path") or "").strip())
        merged_collected = bool(sp.get("merged_collected"))
        has_any_merged = has_merged or merged_collected
        if _same_resolved_dir(gpt_project_dir, sp_dir):
            real_segs = [
                seg for seg in raw_segs
                if str(seg.get("name") or "").strip().lower() not in _GPT_SUBDIR_LOWER_SET
            ]
            has_story_meta = bool(sp_dir) and (
                (Path(sp_dir) / ".story_meta.json").is_file()
                or (Path(sp_dir) / "story_outline.txt").is_file()
            )
            if not real_segs and not has_story_meta and not has_any_merged:
                continue
            total = len(real_segs)
            done = sum(1 for seg in real_segs if bool(seg.get("completed")))
        else:
            total = int(sp.get("total_segments") if sp.get("total_segments") is not None else len(raw_segs))
            done = int(
                sp.get("completed_segments")
                if sp.get("completed_segments") is not None
                else sum(1 for seg in raw_segs if bool(seg.get("completed")))
            )

        best_rank = rank
        best_info = {
            "in_story": True,
            "source": "auto",
            "story_name": sp_name,
            "story_dir": sp_dir,
            "done": max(0, done),
            "total": max(0, total),
            "completed": (total > 0 and done >= total) or has_any_merged,
            "has_merged": has_merged,
            "merged_collected": merged_collected,
            "merged_collected_date": str((sp.get("merged_collected_info") or {}).get("date") or ""),
        }
        if best_rank == 0:
            break

    return best_info


@lru_cache(maxsize=4096)
def sanitize_gpt_filename_stem(name: str, default: str = "gpt_image") -> str:
    cleaned = _SAFE_FILE_RE.sub("_", str(name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(".")
    # 若用户填写的 任务名称 自带常见图片后缀，去掉后缀以便与真实导出格式拼接
    low = cleaned.lower()
    for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
        if low.endswith(ext) and len(cleaned) > len(ext):
            cleaned = cleaned[: -len(ext)].rstrip(".")
            break
    if not cleaned or cleaned in (".", ".."):
        return default
    return cleaned[:100]


def split_image_entries(raw) -> list[str]:
    """智能拆分表格或表单中的多张参考图（支持 list[str]、换行、分号、竖线、或 URL/路径间逗号）。"""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        out: list[str] = []
        for item in raw:
            out.extend(split_image_entries(item))
        return out

    s = str(raw).strip()
    if not s:
        return []
    # 优先按换行、分号、竖线拆分
    parts = re.split(r"[\r\n;；|]+", s)
    out: list[str] = []
    for part in parts:
        p = part.strip()
        if not p:
            continue
        # 若逗号后明显跟着新 URL 或 Windows 盘符路径（例如 `https://a.png, https://b.png` 或 `C:\1.jpg, C:\2.jpg`）再拆
        sub = re.split(r"\s*,\s*(?=(?:https?://|[A-Za-z]:[/\\]|\\\\))", p)
        for x in sub:
            clean = x.strip().strip('"').strip("'")
            if clean:
                out.append(clean)
    return out


def _col_ref_to_idx(ref: str) -> int:
    m = _COL_LETTERS_RE.match(str(ref or ""))
    if not m:
        return -1
    col = 0
    for ch in m.group(1).upper():
        col = col * 26 + (ord(ch) - ord("A") + 1)
    return col - 1


def _read_xlsx_rows(path: Path) -> list[list[str]]:
    """纯标准库读取 `.xlsx` 首个工作表的全部行（不依赖 openpyxl），带防压缩炸弹体积上限。"""
    MAX_XML_BYTES = 50 * 1024 * 1024
    rows: list[list[str]] = []
    with zipfile.ZipFile(path, "r") as zf:
        def _safe_read_xml(member_name: str) -> bytes:
            info = zf.getinfo(member_name)
            if info.file_size > MAX_XML_BYTES:
                raise ValueError(f"表格内部 XML ({member_name}) 解压体积超过 50MB 安全限制")
            return zf.read(member_name)

        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root_ss = ET.fromstring(_safe_read_xml("xl/sharedStrings.xml"))
            for si in root_ss.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    txt_parts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                    shared.append("".join(txt_parts))

        sheet_names = sorted(
            n for n in zf.namelist()
            if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
        )
        if not sheet_names:
            return []

        root_ws = ET.fromstring(_safe_read_xml(sheet_names[0]))
        for row_el in root_ws.iter():
            if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                continue
            row_vals: dict[int, str] = {}
            max_col = -1
            for cell in row_el:
                if not (cell.tag.endswith("}c") or cell.tag == "c"):
                    continue
                col_idx = _col_ref_to_idx(cell.attrib.get("r", ""))
                if col_idx < 0:
                    col_idx = max_col + 1
                max_col = max(max_col, col_idx)
                ctype = cell.attrib.get("t", "")
                val = ""
                if ctype == "inlineStr":
                    val = "".join(t.text or "" for t in cell.iter() if t.tag.endswith("}t") or t.tag == "t")
                else:
                    v_el = next((ch for ch in cell if ch.tag.endswith("}v") or ch.tag == "v"), None)
                    if v_el is not None and v_el.text is not None:
                        raw_v = v_el.text
                        if ctype == "s":
                            try:
                                val = shared[int(raw_v)]
                            except Exception:
                                val = raw_v
                        else:
                            val = raw_v
                row_vals[col_idx] = val
            if max_col >= 0:
                rows.append([row_vals.get(i, "") for i in range(max_col + 1)])
    return rows


def _decode_text_bytes(raw_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


class GptImageModel:
    """持久化与调度 ChatGPT 批量生图任务与今日异常账号登记。"""

    FILE_NAME = "gpt_image_tasks.json"

    DEFAULT_SETTINGS = {
        "gpt_quota_mode": "feedback",
        "max_tasks_per_account": 3,
        "image_engine": "gpt",
        "flow_browser_group": "Flow分组",
        "flow_image_model": "nano_banana_3",
        "flow_image_resolution": "2K",
        "flow_image_thinking": "中",
        "paid_gpt_groups": [],
        "batch_concurrency": 3,
        "max_consecutive_fails": 3,
        "pro_max_consecutive_fails": 5,
        "auto_retry_rounds": 1,
        "stagger_sec": 1.5,
        "auto_collage_over_3": True,
        "web_search": False,
        "auto_nudge": True,
        "nudge_text": "请不要只回复文字，请直接生成上述图片。",
        "task_timeout_sec": 300,
        "upload_timeout_sec": 180,
        "image_load_grace_sec": 45,
        "interval_sec": 5.0,
        "run_scope": "global_all",
        "browser_group": "",
        "wave_browser_group": "__ALL__",
        "wave_size": 6,
        "wave_connect_timeout_sec": 90,
        "auto_close_wave": True,
        "wave_all_projects": True,
        "review_card_width": 200,
    }

    def __init__(self, workspace_dir: str | Path):
        self.workspace_dir = Path(workspace_dir)
        self.file_path = self.workspace_dir / self.FILE_NAME
        self._file_lock_path = lock_path_for(self.file_path)
        self._disk_digest: bytes = b""
        self._disk_stat: tuple[int, int] = (0, 0)
        self._lock = threading.RLock()
        self.projects_root_dir: str = ""
        self.registered_projects: list[str] = []
        self.output_dir: str = str((self.workspace_dir / "gpt_images").resolve())
        self.settings: dict = dict(self.DEFAULT_SETTINGS)
        self.tasks: list[dict] = []
        self._tasks_by_id: dict[str, dict] = {}
        self.daily_anomalies: dict[str, dict] = {}
        self.daily_usage: dict[str, dict[str, dict]] = {}
        self.story_marked_projects: dict[str, dict] = {}
        self._dir_img_cache: dict[str, tuple] = {}
        self._file_mtime_cache: dict[str, float] = {}
        self._review_notes_cache: dict[str, tuple[int, int, dict]] = {}
        self._intake_cache: dict[str, tuple[int, int, dict]] = {}
        self.load()

    def _rebuild_task_index(self) -> None:
        self._tasks_by_id = {
            str(t.get("id") or "").strip(): t
            for t in self.tasks
            if isinstance(t, dict) and str(t.get("id") or "").strip()
        }

    @contextmanager
    def _file_lock(self, timeout: float = 15.0):
        with self._lock, InterProcessFileLock(self._file_lock_path, timeout=timeout):
            yield

    def _compute_disk_digest(self) -> bytes:
        try:
            if not self.file_path.is_file():
                return b""
            return hashlib.blake2b(self.file_path.read_bytes(), digest_size=12).digest()
        except Exception:
            return b""

    def _reload_if_changed_unlocked(self) -> bool:
        """Reloads disk JSON if another process (e.g., parallel agy MCP) updated gpt_image_tasks.json."""
        try:
            st = self.file_path.stat()
            cur_stat = (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return False
        if self._disk_digest and cur_stat == self._disk_stat:
            return False
        cur_digest = self._compute_disk_digest()
        self._disk_stat = cur_stat
        if cur_digest and cur_digest != self._disk_digest:
            self.load()
            return True
        return False

    @staticmethod
    def today_str() -> str:
        return datetime.now().strftime("%Y-%m-%d")

    @staticmethod
    def _now_str() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _norm_key(val: str) -> str:
        return str(val or "").strip().lower()

    @staticmethod
    def is_empty_prompt_slot(task: dict | None) -> bool:
        """判断任务是否处于尚待填写描述词的空位状态（如刚补插的占位）。"""
        return bool(task) and not str(task.get("prompt") or "").strip()

    def _normalize_task(self, raw: dict) -> dict:
        name = str(raw.get("name") or raw.get("task_name") or "").strip()
        prompt = str(raw.get("prompt") or raw.get("description") or "").strip()
        is_insert_slot = bool(raw.get("is_insert_slot", False))
        if not name:
            raise ValueError("任务名称不能为空")
        if not prompt and not is_insert_slot:
            raise ValueError(f"任务「{name}」缺少描述词")

        raw_imgs = (
            raw.get("images")
            if "images" in raw
            else (raw.get("image_paths") if "image_paths" in raw else raw.get("image"))
        )
        images = split_image_entries(raw_imgs)
        now = self._now_str()
        status = str(raw.get("status") or "pending").strip().lower()
        if status not in ("pending", "running", "success", "failed"):
            status = "pending"
        saved_files = [str(x).strip() for x in (raw.get("saved_files") or []) if str(x or "").strip()]
        proj_name = sanitize_project_folder_name(raw.get("project_name") or raw.get("project") or "")
        stage = normalize_gpt_stage(raw.get("stage") or "", default=GPT_STAGE_ASSETS)
        review_status = normalize_review_status(raw.get("review_status") or "pending")
        review_note = str(raw.get("review_note") or "").strip()
        if review_note and review_status == "pending":
            review_status = "rework"
        return {
            "id": str(raw.get("id") or f"gpt_{uuid.uuid4().hex[:10]}"),
            "name": name,
            "prompt": prompt,
            "images": images,
            "size": str(raw.get("size") or "").strip(),
            "project_name": proj_name,
            "stage": stage,
            "output_dir": str(raw.get("output_dir") or "").strip(),
            "output_filename": str(raw.get("output_filename") or "").strip(),
            "slot_order": max(0, int(raw.get("slot_order") or 0)),
            "status": status,
            "message": str(raw.get("message") or "").strip(),
            "saved_files": saved_files,
            "image_hashes": [str(x).strip().lower() for x in (raw.get("image_hashes") or []) if str(x or "").strip()],
            "is_insert_slot": is_insert_slot,
            "insert_id": str(raw.get("insert_id") or "").strip(),
            "insert_after_name": str(raw.get("insert_after_name") or "").strip(),
            "insert_before_name": str(raw.get("insert_before_name") or "").strip(),
            "insert_note": str(raw.get("insert_note") or "").strip(),
            "review_status": review_status,
            "review_note": review_note,
            "last_rework_note": str(raw.get("last_rework_note") or "").strip(),
            "rework_count": int(raw.get("rework_count") or 0),
            "rework_review_pending": bool(raw.get("rework_review_pending", False)),
            "reworked_at": str(raw.get("reworked_at") or "").strip(),
            "rework_regenerated_at": str(raw.get("rework_regenerated_at") or "").strip(),
            "rework_verified_mtime": float(raw.get("rework_verified_mtime") or 0.0),
            "assigned_client": str(raw.get("assigned_client") or "").strip(),
            "assigned_email": str(raw.get("assigned_email") or "").strip(),
            "chat_url": str(raw.get("chat_url") or "").strip(),
            "attempts": int(raw.get("attempts") or 0),
            "created_at": str(raw.get("created_at") or now),
            "updated_at": str(raw.get("updated_at") or now),
        }

    def load(self) -> None:
        with self._file_lock():
            self.projects_root_dir = ""
            self.registered_projects = []
            self.output_dir = str((self.workspace_dir / "gpt_images").resolve())
            self.settings = dict(self.DEFAULT_SETTINGS)
            self.tasks = []
            self._tasks_by_id = {}
            self.daily_anomalies = {}
            self.daily_usage = {}
            self.story_marked_projects = {}
            self._dir_img_cache.clear()
            self._file_mtime_cache.clear()
            self._review_notes_cache.clear()
            self._intake_cache.clear()
            if not self.file_path.is_file():
                self._disk_digest = b""
                self._disk_stat = (0, 0)
                return
            try:
                st = self.file_path.stat()
                raw_bytes = self.file_path.read_bytes()
                self._disk_digest = hashlib.blake2b(raw_bytes, digest_size=12).digest()
                self._disk_stat = (int(st.st_mtime_ns), int(st.st_size))
                data = json.loads(raw_bytes.decode("utf-8"))
            except Exception:
                return
            if not isinstance(data, dict):
                return

            if str(data.get("projects_root_dir") or "").strip():
                self.projects_root_dir = str(data["projects_root_dir"]).strip()
            if isinstance(data.get("registered_projects"), list):
                seen_p = set()
                for p in data["registered_projects"]:
                    clean_p = sanitize_project_folder_name(p)
                    if clean_p and clean_p != DEFAULT_PROJECT_NAME and clean_p not in _IGNORED_ROOT_DIRNAMES and clean_p not in seen_p:
                        seen_p.add(clean_p)
                        self.registered_projects.append(clean_p)
            if str(data.get("output_dir") or "").strip():
                self.output_dir = str(data["output_dir"]).strip()
            if not self.projects_root_dir and self.output_dir:
                out_p = Path(self.output_dir)
                if out_p.name in (GPT_STAGE_SUBDIRS[GPT_STAGE_ASSETS], GPT_STAGE_SUBDIRS[GPT_STAGE_KEYFRAMES]):
                    cand_root = out_p.parent.parent
                    if cand_root.is_dir():
                        self.projects_root_dir = str(cand_root.resolve())
            if isinstance(data.get("settings"), dict):
                self.settings.update(data["settings"])
                # 普通账号每日上限合理收敛到 1..20（付费 Pro 账号改由 paid_gpt_groups 无限制标记，避免出现「剩46」等异常值）
                try:
                    cur_max = int(self.settings.get("max_tasks_per_account", 3) or 3)
                    self.settings["max_tasks_per_account"] = 3 if cur_max > 20 else max(1, cur_max)
                except (TypeError, ValueError):
                    self.settings["max_tasks_per_account"] = 3
                raw_paid = self.settings.get("paid_gpt_groups")
                if isinstance(raw_paid, (list, tuple, set)):
                    seen_pg: set[str] = set()
                    clean_pg: list[str] = []
                    for g in raw_paid:
                        gs = str(g or "").strip()
                        if gs and gs not in seen_pg:
                            seen_pg.add(gs)
                            clean_pg.append(gs)
                    self.settings["paid_gpt_groups"] = clean_pg
                else:
                    self.settings["paid_gpt_groups"] = []
                try:
                    self.settings["max_consecutive_fails"] = max(1, min(20, int(self.settings.get("max_consecutive_fails", 3) or 3)))
                except (TypeError, ValueError):
                    self.settings["max_consecutive_fails"] = 3
                try:
                    self.settings["pro_max_consecutive_fails"] = max(1, min(30, int(self.settings.get("pro_max_consecutive_fails", 5) or 5)))
                except (TypeError, ValueError):
                    self.settings["pro_max_consecutive_fails"] = 5
                try:
                    self.settings["auto_retry_rounds"] = max(0, min(10, int(self.settings.get("auto_retry_rounds", 1) if self.settings.get("auto_retry_rounds") is not None else 1)))
                except (TypeError, ValueError):
                    self.settings["auto_retry_rounds"] = 1
                try:
                    self.settings["upload_timeout_sec"] = max(30, min(900, int(self.settings.get("upload_timeout_sec", 180) or 180)))
                except (TypeError, ValueError):
                    self.settings["upload_timeout_sec"] = 180
                try:
                    self.settings["image_load_grace_sec"] = max(10, min(300, int(self.settings.get("image_load_grace_sec", 45) or 45)))
                except (TypeError, ValueError):
                    self.settings["image_load_grace_sec"] = 45
            if isinstance(data.get("tasks"), list):
                loaded_tasks: list[dict] = []
                for item in data["tasks"]:
                    if not isinstance(item, dict):
                        continue
                    try:
                        t = self._normalize_task(item)
                        if t["status"] == "running":
                            t["status"] = "pending"
                            t["assigned_client"] = ""
                            t["assigned_email"] = ""
                            if not t["message"]:
                                t["message"] = "上次运行中断，已重置为待生成"
                        loaded_tasks.append(t)
                    except ValueError:
                        continue
                self.tasks = loaded_tasks
                self._rebuild_task_index()
            if isinstance(data.get("daily_anomalies"), dict):
                now_ts = time.time()
                self.daily_anomalies = {
                    k: dict(v)
                    for k, v in data["daily_anomalies"].items()
                    if isinstance(v, dict) and self._is_anomaly_record_active(v, now_ts)
                }
            if isinstance(data.get("daily_usage"), dict):
                self.daily_usage = self._prune_daily_usage_dict(data["daily_usage"])
            if isinstance(data.get("story_marked_projects"), dict):
                cleaned_marks: dict[str, dict] = {}
                for k, v in data["story_marked_projects"].items():
                    clean_k = sanitize_project_folder_name(k)
                    if not clean_k or clean_k == DEFAULT_PROJECT_NAME:
                        continue
                    if isinstance(v, dict):
                        cleaned_marks[clean_k] = {
                            "marked_at": str(v.get("marked_at") or ""),
                            "note": str(v.get("note") or "").strip(),
                        }
                    elif v:
                        cleaned_marks[clean_k] = {"marked_at": "", "note": ""}
                self.story_marked_projects = cleaned_marks
            self._hydrate_slots_from_project_manifests()
            self._rebuild_task_index()
            self._hydrate_review_notes_from_projects()
            self._sync_insert_slots_unlocked(persist_if_changed=True)
            self._rebuild_task_index()

    def _slots_manifest_path(self, project_name: str) -> Path | None:
        clean = sanitize_project_folder_name(project_name)
        if not clean or clean == DEFAULT_PROJECT_NAME or not str(self.projects_root_dir or "").strip():
            return None
        return self.get_project_dir(clean) / SLOTS_MANIFEST_FILENAME

    def _save_project_slots_manifest(self, project_name: str) -> Path | None:
        p = self._slots_manifest_path(project_name)
        if p is None or not p.parent.is_dir():
            return None
        clean = sanitize_project_folder_name(project_name)
        proj_tasks = [
            dict(t) for t in self.tasks
            if sanitize_project_folder_name(t.get("project_name") or DEFAULT_PROJECT_NAME) == clean
        ]
        payload = {
            "version": 1,
            "project_name": clean,
            "updated_at": self._now_str(),
            "slots": proj_tasks,
        }
        try:
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, p)
            return p
        except OSError:
            return None

    def _save_project_manifests_for(self, project_names: Iterable[str]) -> None:
        seen: set[str] = set()
        for pn in project_names or ():
            clean = sanitize_project_folder_name(pn)
            if not clean or clean == DEFAULT_PROJECT_NAME or clean in seen:
                continue
            seen.add(clean)
            self._save_project_slots_manifest(clean)

    def _hydrate_slots_from_project_manifests(self, project_name: str = "") -> int:
        """从各项目目录下的 `gpt_slots_manifest.json` 恢复缺失的固定占位（确保已定占位绝不因切换根目录或跨项目清空而丢失）。"""
        if not str(self.projects_root_dir or "").strip():
            return 0
        root_p = Path(self.projects_root_dir)
        if not root_p.is_dir():
            return 0
        proj_filter = sanitize_project_folder_name(project_name) if project_name else ""
        existing_ids = {str(t.get("id") or "") for t in self.tasks if t.get("id")}
        existing_slot_keys = {
            (
                sanitize_project_folder_name(t.get("project_name") or DEFAULT_PROJECT_NAME).lower(),
                normalize_gpt_stage(t.get("stage")),
                self.get_task_slot_label(t).lower(),
            )
            for t in self.tasks
        }
        restored = 0
        try:
            subdirs = sorted(root_p.iterdir(), key=lambda x: x.name.lower())
        except OSError:
            return 0
        for d in subdirs:
            if not d.is_dir() or d.name.startswith(".") or d.name in _IGNORED_ROOT_DIRNAMES:
                continue
            pn = sanitize_project_folder_name(d.name)
            if not pn or (proj_filter and pn != proj_filter):
                continue
            mf = d / SLOTS_MANIFEST_FILENAME
            if not mf.is_file():
                continue
            try:
                raw_data = json.loads(mf.read_text(encoding="utf-8"))
            except Exception:
                continue
            raw_slots = raw_data.get("slots") if isinstance(raw_data, dict) else None
            if not isinstance(raw_slots, list):
                continue
            for item in raw_slots:
                if not isinstance(item, dict):
                    continue
                try:
                    t = self._normalize_task({**item, "project_name": pn})
                except ValueError:
                    continue
                if t["status"] == "running":
                    t["status"] = "pending"
                tid = str(t.get("id") or "")
                skey = (pn.lower(), normalize_gpt_stage(t.get("stage")), self.get_task_slot_label(t).lower())
                if (tid and tid in existing_ids) or (skey[2] and skey in existing_slot_keys):
                    continue
                self.tasks.append(t)
                if tid:
                    existing_ids.add(tid)
                if skey[2]:
                    existing_slot_keys.add(skey)
                if pn not in self.registered_projects:
                    self.registered_projects.append(pn)
                restored += 1
        return restored

    def save(self, *, sync_manifests: bool = True, manifest_projects: Iterable[str] | None = None) -> Path:
        with self._file_lock():
            self.workspace_dir.mkdir(parents=True, exist_ok=True)
            now_ts = time.time()
            self.daily_anomalies = {
                k: v for k, v in self.daily_anomalies.items()
                if isinstance(v, dict) and self._is_anomaly_record_active(v, now_ts)
            }
            self.daily_usage = self._prune_daily_usage_dict(self.daily_usage)
            payload = {
                "version": 2,
                "projects_root_dir": self.projects_root_dir,
                "registered_projects": self.registered_projects,
                "output_dir": self.output_dir,
                "settings": self.settings,
                "tasks": self.tasks,
                "daily_anomalies": self.daily_anomalies,
                "daily_usage": self.daily_usage,
                "story_marked_projects": self.story_marked_projects,
            }
            raw_bytes = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            tmp = self.file_path.with_suffix(".json.tmp")
            tmp.write_bytes(raw_bytes)
            os.replace(tmp, self.file_path)
            self._disk_digest = hashlib.blake2b(raw_bytes, digest_size=12).digest()
            try:
                st_saved = self.file_path.stat()
                self._disk_stat = (int(st_saved.st_mtime_ns), int(st_saved.st_size))
            except OSError:
                self._disk_stat = (0, 0)
            if sync_manifests and str(self.projects_root_dir or "").strip():
                pns = (
                    list(manifest_projects)
                    if manifest_projects is not None
                    else {
                        t.get("project_name") or ""
                        for t in self.tasks
                        if t.get("project_name") and t.get("project_name") != DEFAULT_PROJECT_NAME
                    }
                )
                self._save_project_manifests_for(pns)
            self._rebuild_task_index()
            return self.file_path

    def set_projects_root_dir(self, path: str | Path) -> str:
        clean = str(path or "").strip()
        if not clean:
            raise ValueError("总项目根目录不能为空")
        p = Path(clean)
        p.mkdir(parents=True, exist_ok=True)
        resolved = str(p.resolve())
        with self._lock:
            self.projects_root_dir = resolved
            self._dir_img_cache.clear()
            self._file_mtime_cache.clear()
            self._review_notes_cache.clear()
            self._intake_cache.clear()
            self._hydrate_slots_from_project_manifests()
            self._rebuild_task_index()
            self._hydrate_review_notes_from_projects()
            self._sync_insert_slots_unlocked(persist_if_changed=False)
            self.save(sync_manifests=False)
        return resolved

    def set_output_dir(self, path: str | Path) -> str:
        clean = str(path or "").strip()
        if not clean:
            raise ValueError("保存目录不能为空")
        p = Path(clean)
        p.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self.output_dir = str(p.resolve())
            self.save(sync_manifests=False)
        return self.output_dir

    def _effective_root_base(self) -> Path:
        base_str = str(self.projects_root_dir or "").strip() or str(self.output_dir or "").strip() or str(self.workspace_dir / "gpt_images")
        return Path(base_str)

    def get_project_dir(self, project_name: str) -> Path:
        clean = sanitize_project_folder_name(project_name)
        if not clean or clean == DEFAULT_PROJECT_NAME:
            return Path(self.output_dir or (self.workspace_dir / "gpt_images"))
        return self._effective_root_base() / clean

    def get_stage_dir(self, project_name: str, stage: str) -> Path:
        st = normalize_gpt_stage(stage)
        clean = sanitize_project_folder_name(project_name)
        if not clean or clean == DEFAULT_PROJECT_NAME:
            return Path(self.output_dir or (self.workspace_dir / "gpt_images"))
        return self.get_project_dir(clean) / GPT_STAGE_SUBDIRS[st]

    def resolve_task_output_dir(self, task: dict) -> Path:
        explicit = str((task or {}).get("output_dir") or "").strip()
        if explicit:
            return Path(explicit)
        proj = sanitize_project_folder_name((task or {}).get("project_name") or "")
        st = normalize_gpt_stage((task or {}).get("stage") or GPT_STAGE_ASSETS)
        if proj and proj != DEFAULT_PROJECT_NAME:
            return self.get_stage_dir(proj, st)
        return Path(self.output_dir or (self.workspace_dir / "gpt_images"))

    def ensure_project_structure(self, project_name: str) -> dict:
        clean = sanitize_project_folder_name(project_name)
        if not clean or clean == DEFAULT_PROJECT_NAME:
            raise ValueError("大任务名称不能为空")
        proj_dir = self.get_project_dir(clean)
        proj_dir.mkdir(parents=True, exist_ok=True)
        subdir_paths = []
        for sub in GPT_PROJECT_SUBDIRS:
            sp = proj_dir / sub
            sp.mkdir(parents=True, exist_ok=True)
            subdir_paths.append(sp)
        return {
            "project_dir": proj_dir,
            "assets_dir": proj_dir / GPT_STAGE_SUBDIRS[GPT_STAGE_ASSETS],
            "keyframes_dir": proj_dir / GPT_STAGE_SUBDIRS[GPT_STAGE_KEYFRAMES],
            "subdirs": subdir_paths,
        }

    def create_project(self, project_name: str) -> dict:
        clean = sanitize_project_folder_name(project_name)
        if not clean or clean == DEFAULT_PROJECT_NAME:
            raise ValueError("大任务名称不能为空")
        if clean in _IGNORED_ROOT_DIRNAMES:
            raise ValueError(f"「{clean}」为系统保留归档目录名称，请换一个大任务名")
        with self._file_lock():
            self._reload_if_changed_unlocked()
            if clean not in self.registered_projects:
                self.registered_projects.append(clean)
            if self.projects_root_dir:
                struct = self.ensure_project_structure(clean)
                dirs = {
                    "project_dir": str(struct["project_dir"].resolve()),
                    "assets_dir": str(struct["assets_dir"].resolve()),
                    "keyframes_dir": str(struct["keyframes_dir"].resolve()),
                    "subdirs": [str(p.resolve()) for p in struct["subdirs"]],
                }
            else:
                proj_dir = self.get_project_dir(clean)
                dirs = {
                    "project_dir": str(proj_dir),
                    "assets_dir": str(self.get_stage_dir(clean, GPT_STAGE_ASSETS)),
                    "keyframes_dir": str(self.get_stage_dir(clean, GPT_STAGE_KEYFRAMES)),
                    "subdirs": [str(proj_dir / sub) for sub in GPT_PROJECT_SUBDIRS],
                }
            self.save(sync_manifests=False)
        return {"project_name": clean, **dirs}

    # ──────────────────────────────── 4 列项目导入元信息 (project_intake.json) & 安全重命名
    def get_project_intake_path(self, project_name: str) -> Path | None:
        clean = sanitize_project_folder_name(project_name)
        if not clean or clean == DEFAULT_PROJECT_NAME:
            return None
        return self.get_project_dir(clean) / PROJECT_INTAKE_FILENAME

    def load_project_intake(self, project_name: str) -> dict:
        p = self.get_project_intake_path(project_name)
        if p is None:
            return {}
        ckey = os.path.normcase(os.path.abspath(str(p)))
        try:
            st = p.stat()
            mtime_ns = int(st.st_mtime_ns)
            size = int(st.st_size)
        except OSError:
            self._intake_cache.pop(ckey, None)
            return {}
        cached = self._intake_cache.get(ckey)
        if cached is not None and cached[0] == mtime_ns and cached[1] == size:
            return copy.deepcopy(cached[2])
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            obj = dict(data) if isinstance(data, dict) else {}
            self._intake_cache[ckey] = (mtime_ns, size, copy.deepcopy(obj))
            if len(self._intake_cache) > 256:
                self._intake_cache.pop(next(iter(self._intake_cache)))
            return obj
        except Exception:
            return {}

    def save_project_intake(self, project_name: str, data: dict) -> Path | None:
        clean = sanitize_project_folder_name(project_name)
        if not clean or clean == DEFAULT_PROJECT_NAME:
            return None
        p = self.get_project_intake_path(clean)
        if p is None:
            return None
        p.parent.mkdir(parents=True, exist_ok=True)
        existing = self.load_project_intake(clean)
        merged = dict(existing)
        merged.update(dict(data or {}))
        merged["version"] = 1
        merged["project_name"] = clean
        merged.setdefault("created_at", self._now_str())
        merged["updated_at"] = self._now_str()
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
        ckey = os.path.normcase(os.path.abspath(str(p)))
        try:
            st = p.stat()
            self._intake_cache[ckey] = (int(st.st_mtime_ns), int(st.st_size), copy.deepcopy(merged))
        except OSError:
            self._intake_cache.pop(ckey, None)
        return p

    @staticmethod
    def normalize_song_asset(raw: dict | None) -> dict:
        """Normalizes a project's optional vocal lead song asset (`project_intake.json["song_asset"]`)."""
        if not isinstance(raw, dict):
            return {}
        path_str = str(raw.get("path") or raw.get("audio_path") or "").strip()
        if not path_str:
            return {}
        try:
            dur_s = round(max(0.0, float(raw.get("duration_s") or 0.0)), 3)
        except (TypeError, ValueError):
            dur_s = 0.0
        try:
            start_s = round(max(0.0, float(raw.get("start_s") or 0.0)), 3)
        except (TypeError, ValueError):
            start_s = 0.0
        end_raw = raw.get("end_s")
        end_s = None
        if end_raw not in (None, ""):
            try:
                ev = round(max(0.0, float(end_raw)), 3)
                if ev > start_s:
                    end_s = ev
            except (TypeError, ValueError):
                end_s = None
        try:
            orig_vol = round(max(0.0, min(1.0, float(raw.get("orig_ambient_volume", 0.0) or 0.0))), 3)
        except (TypeError, ValueError):
            orig_vol = 0.0
        title = str(raw.get("title") or "").strip() or Path(path_str).stem
        out = {
            "path": path_str.replace("\\", "/"),
            "title": title,
            "duration_s": dur_s,
            "lyrics": str(raw.get("lyrics") or "").strip(),
            "start_s": start_s,
            "mute_original_audio": bool(raw.get("mute_original_audio", True)),
            "orig_ambient_volume": orig_vol,
            "updated_at": str(raw.get("updated_at") or "").strip(),
        }
        if end_s is not None:
            out["end_s"] = end_s
        return out

    def get_project_song_asset(self, project_name: str) -> dict:
        intake = self.load_project_intake(project_name)
        sa = self.normalize_song_asset(intake.get("song_asset"))
        if sa:
            sa["exists"] = os.path.isfile(sa["path"])
        return sa

    def set_project_song_asset(
        self,
        project_name: str,
        audio_path: str,
        *,
        title: str = "",
        lyrics: str = "",
        start_s: float = 0.0,
        end_s: float | None = None,
        mute_original_audio: bool = True,
        orig_ambient_volume: float = 0.0,
        copy_into_project: bool = True,
    ) -> dict:
        """Attaches a vocal lead song audio file as a project asset (archived under `02_资产库_Batch1/歌曲资产/`)."""
        clean = sanitize_project_folder_name(project_name)
        if not clean or clean == DEFAULT_PROJECT_NAME:
            raise ValueError("请先选择有效的大任务项目后再挂载歌曲资产。")
        src = Path(str(audio_path or "").strip()).expanduser()
        if not src.is_file():
            raise FileNotFoundError(f"歌曲音频文件不存在: {src}")
        if src.suffix.lower() not in _SONG_AUDIO_EXTS:
            raise ValueError(f"不支持的音频格式 {src.suffix}，请使用 {', '.join(sorted(_SONG_AUDIO_EXTS))}")

        final_path = src.resolve()
        if copy_into_project and self.projects_root_dir:
            assets_dir = self.get_stage_dir(clean, GPT_STAGE_ASSETS)
            song_dir = assets_dir / SONG_ASSET_SUBDIR
            song_dir.mkdir(parents=True, exist_ok=True)
            safe_name = _SAFE_FILE_RE.sub("_", src.name).strip() or f"song{src.suffix.lower()}"
            dst = (song_dir / safe_name).resolve()
            if dst != final_path:
                shutil.copy2(final_path, dst)
            final_path = dst

        dur_s = 0.0
        try:
            from services.ffmpeg_helper import FFmpegHelper
            info = FFmpegHelper.get_media_info(final_path)
            dur_s = round(max(0.0, float((info or {}).get("duration") or 0.0)), 3)
        except Exception:
            dur_s = 0.0

        sa = self.normalize_song_asset({
            "path": str(final_path),
            "title": str(title or "").strip() or final_path.stem,
            "duration_s": dur_s,
            "lyrics": str(lyrics or "").strip(),
            "start_s": start_s,
            "end_s": end_s,
            "mute_original_audio": bool(mute_original_audio),
            "orig_ambient_volume": orig_ambient_volume,
            "updated_at": self._now_str(),
        })
        self.save_project_intake(clean, {"song_asset": sa})
        sa["exists"] = final_path.is_file()
        return sa

    def clear_project_song_asset(self, project_name: str) -> None:
        clean = sanitize_project_folder_name(project_name)
        if not clean or clean == DEFAULT_PROJECT_NAME:
            return
        self.save_project_intake(clean, {"song_asset": {}})

    @staticmethod
    def _detect_intake_header_map(row: list[str]) -> dict[str, int]:
        cand: dict[str, int] = {}
        for ci, cell in enumerate(row):
            low = str(cell or "").strip().lower()
            if not low:
                continue
            if low in _INTAKE_CODE_ALIASES and "task_code" not in cand:
                cand["task_code"] = ci
            elif low in _INTAKE_MANAGER_ALIASES and "manager" not in cand:
                cand["manager"] = ci
            elif low in _INTAKE_URL_ALIASES and "ref_url" not in cand:
                cand["ref_url"] = ci
            elif low in _INTAKE_ZH_ALIASES and "chinese_script" not in cand:
                cand["chinese_script"] = ci
            elif low in _INTAKE_FOREIGN_ALIASES and "foreign_script" not in cand:
                cand["foreign_script"] = ci
            elif low in _INTAKE_NOTE_ALIASES and "boss_note" not in cand:
                cand["boss_note"] = ci
            elif low in _INTAKE_KEYFRAME_URL_ALIASES and "keyframe_ref_url" not in cand:
                cand["keyframe_ref_url"] = ci
        return cand

    @classmethod
    def parse_four_col_intake_rows(
        cls,
        rows: list[list[str]],
        column_mapping: list[str] | None = None,
    ) -> list[dict]:
        """解析项目导入表格（默认 7 列：编号 | 管理员 | 参考链接 | 中文文案 | 外语文案 | 老板备注 | 关键帧链接；
        支持用户自定义列顺序与列数，并自动向下兼容旧 4 列导入格式）。"""
        non_empty = [
            [str(c or "").strip() for c in r]
            for r in (rows or [])
            if any(str(c or "").strip() for c in r)
        ]
        if not non_empty:
            return []

        header_map: dict[str, int] = {}
        header_len = 0
        start_idx = 0
        for idx, hdr in enumerate(non_empty[:2]):
            cand = cls._detect_intake_header_map(hdr)
            if len(cand) >= 2:
                header_map = cand
                header_len = len(hdr)
                start_idx = idx + 1
                break

        data_rows = non_empty[start_idx:]
        if not data_rows:
            return []

        max_data_cols = max((len(r) for r in data_rows), default=0)
        eff_mapping: list[str]

        if column_mapping and isinstance(column_mapping, (list, tuple)):
            user_map = [str(c or "empty").strip() for c in column_mapping]
            is_default_7 = (user_map == _DEFAULT_SEVEN_COL_MAPPING)
            if is_default_7 and header_map and header_len <= 4 and max_data_cols <= 4:
                # 兼容旧 4 列表头粘贴（编号 | 管理员 | 参考视频链接 | 老板备注）
                eff_mapping = ["empty"] * max(header_len, max_data_cols)
                for k, ci in header_map.items():
                    if 0 <= ci < len(eff_mapping):
                        eff_mapping[ci] = k
            elif is_default_7 and (not header_map) and max_data_cols <= 4:
                # 兼容无表头旧 4 列粘贴
                eff_mapping = list(_LEGACY_FOUR_COL_MAPPING)
            else:
                # 严格按用户配置的列顺序解析（即使表头某列留空如 B 列管理员无表头也能精准对齐）
                eff_mapping = user_map
        else:
            if header_map:
                width = max(header_len, max_data_cols)
                eff_mapping = ["empty"] * width
                for k, ci in header_map.items():
                    if 0 <= ci < width:
                        eff_mapping[ci] = k
                # 兼容截图常见形态：A=编号、B=(空表头，实为管理员)、C=参考
                if (
                    "manager" not in header_map
                    and header_map.get("task_code") == 0
                    and header_map.get("ref_url") == 2
                    and width > 1
                    and eff_mapping[1] == "empty"
                ):
                    eff_mapping[1] = "manager"
            elif max_data_cols >= 5:
                eff_mapping = list(_DEFAULT_SEVEN_COL_MAPPING)
            else:
                eff_mapping = list(_LEGACY_FOUR_COL_MAPPING)

        all_fields = (
            "task_code",
            "manager",
            "ref_url",
            "chinese_script",
            "foreign_script",
            "boss_note",
            "keyframe_ref_url",
        )
        parsed: list[dict] = []
        for row in data_rows:
            buckets: dict[str, list[str]] = {k: [] for k in all_fields}
            for ci, role in enumerate(eff_mapping):
                if role not in buckets:
                    continue
                if 0 <= ci < len(row):
                    val = row[ci].strip()
                    if val:
                        buckets[role].append(val)

            item = {
                "task_code": "-".join(buckets["task_code"]),
                "manager": " ".join(buckets["manager"]),
                "ref_url": buckets["ref_url"][0] if buckets["ref_url"] else "",
                "chinese_script": "\n".join(buckets["chinese_script"]),
                "foreign_script": "\n".join(buckets["foreign_script"]),
                "boss_note": "\n".join(buckets["boss_note"]),
                "keyframe_ref_url": "\n".join(buckets["keyframe_ref_url"]),
            }
            if not any(item.values()):
                continue
            # 跳过仅含序号但其余核心内容全空的尾行（如用户多拖了一行只有编号 "5" 的空白行）
            if item["task_code"] and not any(
                item[k] for k in ("manager", "ref_url", "chinese_script", "foreign_script", "boss_note", "keyframe_ref_url")
            ):
                continue
            parsed.append(item)
        return parsed

    @classmethod
    def parse_four_col_intake_html(
        cls,
        html_text: str,
        column_mapping: list[str] | None = None,
    ) -> list[dict]:
        """从 Excel / Google Sheets 剪贴板 HTML 表格解析行数据，完整保留 `<a href>` 真实超链接。"""
        raw = str(html_text or "").strip()
        if not raw or "<tr" not in raw.lower():
            return []
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(raw, "html.parser")
        except Exception:
            return []

        raw_rows: list[list[str]] = []
        for tr in soup.find_all("tr"):
            cells = tr.find_all(["td", "th"])
            if not cells:
                continue
            row_vals: list[str] = []
            for td in cells:
                text = td.get_text(separator="\n").strip()
                hrefs: list[str] = []
                for a in td.find_all("a"):
                    href = str(a.get("href") or "").strip()
                    if href.lower().startswith(("http://", "https://")) and href not in hrefs:
                        hrefs.append(href)
                # 若单元格含真实超链接，且显示文字就是截断/折行链接或单一链接标签，优先取完整 href
                if hrefs:
                    joined_no_nl = re.sub(r"\s+", "", text)
                    if (
                        not joined_no_nl
                        or joined_no_nl.lower().startswith(("http://", "https://", "www."))
                        or len(joined_no_nl) <= 60
                    ):
                        row_vals.append("\n".join(hrefs))
                    else:
                        row_vals.append(text)
                else:
                    row_vals.append(text)
            if any(v.strip() for v in row_vals):
                raw_rows.append(row_vals)
        return cls.parse_four_col_intake_rows(raw_rows, column_mapping=column_mapping)

    @classmethod
    def parse_four_col_intake_text(
        cls,
        text: str,
        column_mapping: list[str] | None = None,
    ) -> list[dict]:
        raw = str(text or "").strip()
        if not raw:
            return []
        first_line = next((ln for ln in raw.splitlines() if ln.strip()), "")
        delimiter = "\t" if "\t" in first_line else ","
        reader = csv.reader(io.StringIO(raw), delimiter=delimiter)
        return cls.parse_four_col_intake_rows(list(reader), column_mapping=column_mapping)

    @classmethod
    def parse_four_col_intake_file(
        cls,
        file_path: str | Path,
        column_mapping: list[str] | None = None,
    ) -> list[dict]:
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"表格文件不存在: {p}")
        if p.suffix.lower() == ".xlsx":
            return cls.parse_four_col_intake_rows(_read_xlsx_rows(p), column_mapping=column_mapping)
        return cls.parse_four_col_intake_text(_decode_text_bytes(p.read_bytes()), column_mapping=column_mapping)

    def import_four_col_projects(
        self,
        rows: list[dict],
        *,
        import_date: str = "",
        skip_existing: bool = True,
        config_manager=None,
    ) -> list[dict]:
        """批量导入表格项目（默认 7 列，兼容 4 列及自定义列）：按 `<编号>-<管理员>-待分析-<YYYY-MM-DD>` 建壳并持久化 project_intake.json。
        自动按任务编号（含已被 AI 改名的历史同编号项目）与参考链接去重，严禁重复创建 `-2` 副本；
        若填写了外语文案，自动同步 FlowCue 口播分段配置生成 `oral_segments`。
        """
        self.last_four_col_skipped: list[dict] = []
        if not rows:
            return []
        from models.config_manager import segment_oral_script_with_config

        dt = str(import_date or "").strip() or self.today_str()
        created: list[dict] = []
        skipped: list[dict] = []
        with self._file_lock():
            self._reload_if_changed_unlocked()
            disc_names = self.discover_project_names()
            existing_names = {n.lower() for n in disc_names}
            existing_task_codes: dict[str, str] = {}
            existing_ref_urls: dict[str, str] = {}
            if skip_existing:
                for ex_name in disc_names:
                    if not ex_name or ex_name == DEFAULT_PROJECT_NAME:
                        continue
                    ex_intake = self.load_project_intake(ex_name)
                    ex_tc = extract_project_task_code(ex_name, ex_intake)
                    if ex_tc and ex_tc not in existing_task_codes:
                        existing_task_codes[ex_tc] = ex_name
                    ex_url = _normalize_ref_url_key((ex_intake or {}).get("ref_url", ""))
                    if ex_url and ex_url not in existing_ref_urls:
                        existing_ref_urls[ex_url] = ex_name

            for item in rows:
                if not isinstance(item, dict):
                    continue
                task_code = str(item.get("task_code") or "").strip()
                manager = str(item.get("manager") or "").strip()
                ref_url = str(item.get("ref_url") or "").strip()
                chinese_script = str(item.get("chinese_script") or "").strip()
                foreign_script = str(item.get("foreign_script") or "").strip()
                boss_note = str(item.get("boss_note") or "").strip()
                keyframe_ref_url = str(item.get("keyframe_ref_url") or "").strip()
                if not any((task_code, manager, ref_url, chinese_script, foreign_script, boss_note, keyframe_ref_url)):
                    continue

                tc_key = task_code.upper()
                url_key = _normalize_ref_url_key(ref_url)
                if skip_existing:
                    if tc_key and tc_key in existing_task_codes:
                        skipped.append({
                            "task_code": task_code,
                            "manager": manager,
                            "ref_url": ref_url,
                            "existing_project": existing_task_codes[tc_key],
                            "reason": "duplicate_task_code",
                        })
                        continue
                    if (not tc_key) and url_key and url_key in existing_ref_urls:
                        skipped.append({
                            "task_code": task_code,
                            "manager": manager,
                            "ref_url": ref_url,
                            "existing_project": existing_ref_urls[url_key],
                            "reason": "duplicate_ref_url",
                        })
                        continue

                base_name = build_four_col_project_name(task_code, manager, "待分析", dt)
                proj_name = base_name
                seq = 2
                while proj_name.lower() in existing_names or self.get_project_dir(proj_name).exists():
                    proj_name = f"{base_name}-{seq}"
                    seq += 1
                existing_names.add(proj_name.lower())
                if tc_key:
                    existing_task_codes[tc_key] = proj_name
                if url_key:
                    existing_ref_urls[url_key] = proj_name

                info = self.create_project(proj_name)
                self.ensure_project_structure(proj_name)
                oral_segments = segment_oral_script_with_config(foreign_script, config_manager) if foreign_script else []
                intake_data = {
                    "version": 2,
                    "task_code": task_code,
                    "manager": manager,
                    "ref_url": ref_url,
                    "chinese_script": chinese_script,
                    "foreign_script": foreign_script,
                    "oral_segments": oral_segments,
                    "oral_segment_count": len(oral_segments),
                    "boss_note": boss_note,
                    "keyframe_ref_url": keyframe_ref_url,
                    "import_date": dt,
                    "initial_project_name": proj_name,
                    "project_name": proj_name,
                    "short_title": "",
                    "analyzed": False,
                    "ref_video_path": "",
                    "created_at": self._now_str(),
                    "updated_at": self._now_str(),
                }
                self.save_project_intake(proj_name, intake_data)
                created.append({
                    "project_name": proj_name,
                    "project_dir": str(self.get_project_dir(proj_name).resolve()),
                    "intake": intake_data,
                    **{k: v for k, v in info.items() if k not in ("project_name", "project_dir")},
                })
        self.last_four_col_skipped = skipped
        return created

    def rename_project(
        self,
        old_project_name: str,
        new_project_name: str = "",
        *,
        short_title: str = "",
        date_str: str = "",
    ) -> dict:
        """原子重命名 GPT 大任务目录，并同步重映射队列任务路径、备注、固定占位与 intake 记录。"""
        old_clean = sanitize_project_folder_name(old_project_name)
        if not old_clean or old_clean == DEFAULT_PROJECT_NAME:
            raise ValueError("原大任务名称不能为空或为「未分组任务」")

        with self._file_lock():
            self._reload_if_changed_unlocked()
            old_dir = self.get_project_dir(old_clean)
            intake = self.load_project_intake(old_clean)

            dt = str(date_str or "").strip() or self.today_str()
            if str(new_project_name or "").strip():
                target_clean = sanitize_project_folder_name(new_project_name)
            elif str(short_title or "").strip():
                target_clean = build_four_col_project_name(
                    intake.get("task_code", ""),
                    intake.get("manager", ""),
                    short_title,
                    dt,
                )
            else:
                raise ValueError("请提供 new_project_name 或 short_title")

            if not target_clean or target_clean == DEFAULT_PROJECT_NAME:
                raise ValueError("新大任务名称无效")
            if target_clean in _IGNORED_ROOT_DIRNAMES:
                raise ValueError(f"「{target_clean}」为系统保留目录名称")

            new_dir = self.get_project_dir(target_clean)
            same_name = (old_clean == target_clean)
            same_case_win = (
                os.name == "nt"
                and old_clean.lower() == target_clean.lower()
                and old_clean != target_clean
            )

            if not same_name and not same_case_win and new_dir.exists():
                raise ValueError(f"目标大任务目录已存在: {target_clean}")

            # 1. Rename directory on disk (if it exists)
            if not same_name and old_dir.is_dir():
                renamed_ok = False
                last_err: Exception | None = None
                for attempt in range(5):
                    try:
                        if same_case_win:
                            tmp_mid = old_dir.parent / f".__ren_{uuid.uuid4().hex[:8]}"
                            old_dir.rename(tmp_mid)
                            tmp_mid.rename(new_dir)
                        else:
                            old_dir.rename(new_dir)
                        renamed_ok = True
                        break
                    except OSError as e:
                        last_err = e
                        time.sleep(0.15 * (attempt + 1))
                if not renamed_ok:
                    try:
                        shutil.move(str(old_dir), str(new_dir))
                    except Exception as e:
                        raise OSError(f"重命名项目目录失败（可能被资源管理器占用）: {last_err or e}")

            # 2. Update registered_projects & story_marked_projects
            if not same_name:
                new_reg: list[str] = []
                seen_r: set[str] = set()
                replaced = False
                for p in self.registered_projects:
                    val = target_clean if p == old_clean else p
                    if p == old_clean:
                        replaced = True
                    if val not in seen_r:
                        seen_r.add(val)
                        new_reg.append(val)
                if not replaced and target_clean not in seen_r:
                    new_reg.append(target_clean)
                self.registered_projects = new_reg

                if old_clean in self.story_marked_projects:
                    self.story_marked_projects[target_clean] = self.story_marked_projects.pop(old_clean)

            # 3. Rebase all tasks belonging to old_clean
            updated_tasks = 0
            now_s = self._now_str()
            for t in self.tasks:
                tpn = sanitize_project_folder_name(t.get("project_name") or DEFAULT_PROJECT_NAME)
                if tpn == old_clean:
                    if not same_name:
                        t["project_name"] = target_clean
                        if t.get("output_dir"):
                            t["output_dir"] = _rebase_path_prefix(t["output_dir"], old_dir, new_dir)
                        if t.get("saved_files"):
                            t["saved_files"] = [_rebase_path_prefix(fp, old_dir, new_dir) for fp in t["saved_files"]]
                        if t.get("images"):
                            t["images"] = [_rebase_path_prefix(fp, old_dir, new_dir) for fp in t["images"]]
                        t["updated_at"] = now_s
                    updated_tasks += 1

            # 4. Update review notes file paths inside new_dir
            rnotes_path = new_dir / REVIEW_NOTES_FILENAME
            if rnotes_path.is_file():
                try:
                    rdata = json.loads(rnotes_path.read_text(encoding="utf-8"))
                    if isinstance(rdata, dict):
                        rdata["project_name"] = target_clean
                        for iv in (rdata.get("items") or {}).values():
                            if isinstance(iv, dict) and iv.get("image_path"):
                                iv["image_path"] = _rebase_path_prefix(iv["image_path"], old_dir, new_dir)
                        rdata["updated_at"] = now_s
                        rnotes_path.write_text(json.dumps(rdata, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass

            # 5. Update project_intake.json
            if intake or short_title:
                intake["project_name"] = target_clean
                if short_title:
                    intake["short_title"] = str(short_title).strip()
                intake["analyzed"] = True
                if intake.get("ref_video_path"):
                    intake["ref_video_path"] = _rebase_path_prefix(intake["ref_video_path"], old_dir, new_dir)
                if isinstance(intake.get("song_asset"), dict) and intake["song_asset"].get("path"):
                    intake["song_asset"] = dict(intake["song_asset"])
                    intake["song_asset"]["path"] = _rebase_path_prefix(
                        intake["song_asset"]["path"], old_dir, new_dir
                    ).replace("\\", "/")
                if not same_name:
                    intake["renamed_from"] = old_clean
                    intake["renamed_at"] = now_s
                self.save_project_intake(target_clean, intake)

            self._dir_img_cache.clear()
            self._review_notes_cache.clear()
            self.save(manifest_projects=[target_clean])

            return {
                "ok": True,
                "old_project_name": old_clean,
                "new_project_name": target_clean,
                "old_project_dir": str(old_dir),
                "new_project_dir": str(new_dir.resolve() if new_dir.exists() else new_dir),
                "updated_tasks": updated_tasks,
                "intake": self.load_project_intake(target_clean),
            }

    def is_project_story_marked(self, project_name: str) -> bool:
        clean = sanitize_project_folder_name(project_name)
        if not clean or clean == DEFAULT_PROJECT_NAME:
            return False
        with self._lock:
            return clean in self.story_marked_projects

    def get_project_story_mark(self, project_name: str) -> dict | None:
        clean = sanitize_project_folder_name(project_name)
        if not clean or clean == DEFAULT_PROJECT_NAME:
            return None
        with self._lock:
            rec = self.story_marked_projects.get(clean)
            return dict(rec) if isinstance(rec, dict) else None

    def set_project_story_marked(self, project_name: str, marked: bool, *, note: str = "") -> bool:
        clean = sanitize_project_folder_name(project_name)
        if not clean or clean == DEFAULT_PROJECT_NAME:
            return False
        with self._lock:
            if marked:
                self.story_marked_projects[clean] = {
                    "marked_at": self._now_str(),
                    "note": str(note or "").strip(),
                }
            else:
                self.story_marked_projects.pop(clean, None)
            self.save(sync_manifests=False)
            return bool(marked)

    def resolve_project_story_status(
        self,
        project_name: str,
        story_projects: Iterable[dict] | None = None,
        *,
        gpt_project_dir: str | Path = "",
    ) -> dict:
        """综合自动匹配（故事视频目录）与手动标记，返回该 GPT 大任务是否已进入故事视频阶段。"""
        proj_dir = gpt_project_dir or self.get_project_dir(project_name)
        manual_rec = self.get_project_story_mark(project_name)
        auto_info = match_gpt_project_to_story(project_name, story_projects, gpt_project_dir=proj_dir)
        if auto_info:
            out = dict(auto_info)
            out["manual_marked"] = manual_rec is not None
            return out
        if manual_rec is not None:
            return {
                "in_story": True,
                "source": "manual",
                "manual_marked": True,
                "story_name": "",
                "story_dir": "",
                "done": 0,
                "total": 0,
                "completed": False,
                "has_merged": False,
                "marked_at": manual_rec.get("marked_at", ""),
                "note": manual_rec.get("note", ""),
            }
        return {
            "in_story": False,
            "source": "",
            "manual_marked": False,
            "story_name": "",
            "story_dir": "",
            "done": 0,
            "total": 0,
            "completed": False,
            "has_merged": False,
        }

    def update_settings(self, **kwargs) -> dict:
        with self._lock:
            if "gpt_quota_mode" in kwargs and kwargs["gpt_quota_mode"] is not None:
                qm = str(kwargs["gpt_quota_mode"]).strip().lower()
                if qm in ("feedback", "fixed"):
                    self.settings["gpt_quota_mode"] = qm
            if "image_engine" in kwargs and kwargs["image_engine"] is not None:
                eng = str(kwargs["image_engine"]).strip().lower()
                if eng in IMAGE_ENGINES:
                    self.settings["image_engine"] = eng
            if "flow_browser_group" in kwargs and kwargs["flow_browser_group"] is not None:
                self.settings["flow_browser_group"] = str(kwargs["flow_browser_group"]).strip() or "__ALL__"
            if "flow_image_model" in kwargs and kwargs["flow_image_model"] is not None:
                fm = str(kwargs["flow_image_model"]).strip()
                if fm in FLOW_IMAGE_MODELS:
                    self.settings["flow_image_model"] = fm
            if "flow_image_resolution" in kwargs and kwargs["flow_image_resolution"] is not None:
                fr = str(kwargs["flow_image_resolution"]).strip().upper()
                if fr in FLOW_IMAGE_RESOLUTIONS:
                    self.settings["flow_image_resolution"] = fr
            if "flow_image_thinking" in kwargs and kwargs["flow_image_thinking"] is not None:
                ft = str(kwargs["flow_image_thinking"]).strip()
                if ft in FLOW_IMAGE_THINKING_LEVELS:
                    self.settings["flow_image_thinking"] = ft
            if "max_tasks_per_account" in kwargs and kwargs["max_tasks_per_account"] is not None:
                self.settings["max_tasks_per_account"] = max(1, min(20, int(kwargs["max_tasks_per_account"])))
            if "paid_gpt_groups" in kwargs and kwargs["paid_gpt_groups"] is not None:
                seen_pg: set[str] = set()
                clean_pg: list[str] = []
                for g in (kwargs["paid_gpt_groups"] or []):
                    gs = str(g or "").strip()
                    if gs and gs not in seen_pg:
                        seen_pg.add(gs)
                        clean_pg.append(gs)
                self.settings["paid_gpt_groups"] = clean_pg
            if "batch_concurrency" in kwargs and kwargs["batch_concurrency"] is not None:
                self.settings["batch_concurrency"] = max(1, min(20, int(kwargs["batch_concurrency"])))
            if "max_consecutive_fails" in kwargs and kwargs["max_consecutive_fails"] is not None:
                self.settings["max_consecutive_fails"] = max(1, min(20, int(kwargs["max_consecutive_fails"])))
            if "pro_max_consecutive_fails" in kwargs and kwargs["pro_max_consecutive_fails"] is not None:
                self.settings["pro_max_consecutive_fails"] = max(1, min(30, int(kwargs["pro_max_consecutive_fails"])))
            if "auto_retry_rounds" in kwargs and kwargs["auto_retry_rounds"] is not None:
                self.settings["auto_retry_rounds"] = max(0, min(10, int(kwargs["auto_retry_rounds"])))
            if "stagger_sec" in kwargs and kwargs["stagger_sec"] is not None:
                self.settings["stagger_sec"] = max(0.0, min(30.0, float(kwargs["stagger_sec"])))
            if "auto_collage_over_3" in kwargs and kwargs["auto_collage_over_3"] is not None:
                self.settings["auto_collage_over_3"] = bool(kwargs["auto_collage_over_3"])
            if "web_search" in kwargs and kwargs["web_search"] is not None:
                self.settings["web_search"] = bool(kwargs["web_search"])
            if "auto_nudge" in kwargs and kwargs["auto_nudge"] is not None:
                self.settings["auto_nudge"] = bool(kwargs["auto_nudge"])
            if "nudge_text" in kwargs and kwargs["nudge_text"] is not None:
                self.settings["nudge_text"] = str(kwargs["nudge_text"]).strip() or self.DEFAULT_SETTINGS["nudge_text"]
            if "task_timeout_sec" in kwargs and kwargs["task_timeout_sec"] is not None:
                self.settings["task_timeout_sec"] = max(30, min(1800, int(kwargs["task_timeout_sec"])))
            if "upload_timeout_sec" in kwargs and kwargs["upload_timeout_sec"] is not None:
                self.settings["upload_timeout_sec"] = max(30, min(900, int(kwargs["upload_timeout_sec"])))
            if "image_load_grace_sec" in kwargs and kwargs["image_load_grace_sec"] is not None:
                self.settings["image_load_grace_sec"] = max(10, min(300, int(kwargs["image_load_grace_sec"])))
            if "interval_sec" in kwargs and kwargs["interval_sec"] is not None:
                self.settings["interval_sec"] = max(0.0, min(120.0, float(kwargs["interval_sec"])))
            if "run_scope" in kwargs and kwargs["run_scope"] is not None:
                sc = str(kwargs["run_scope"]).strip()
                if sc in ("global_all", "global_assets", "global_keyframes", "current_project", "current_stage", "checked_projects"):
                    self.settings["run_scope"] = sc
            if "browser_group" in kwargs and kwargs["browser_group"] is not None:
                self.settings["browser_group"] = str(kwargs["browser_group"]).strip()
            if "wave_browser_group" in kwargs and kwargs["wave_browser_group"] is not None:
                self.settings["wave_browser_group"] = str(kwargs["wave_browser_group"]).strip() or "__ALL__"
            if "wave_size" in kwargs and kwargs["wave_size"] is not None:
                self.settings["wave_size"] = max(1, min(50, int(kwargs["wave_size"])))
            if "wave_connect_timeout_sec" in kwargs and kwargs["wave_connect_timeout_sec"] is not None:
                self.settings["wave_connect_timeout_sec"] = max(10, min(300, int(kwargs["wave_connect_timeout_sec"])))
            if "auto_close_wave" in kwargs and kwargs["auto_close_wave"] is not None:
                self.settings["auto_close_wave"] = bool(kwargs["auto_close_wave"])
            if "wave_all_projects" in kwargs and kwargs["wave_all_projects"] is not None:
                self.settings["wave_all_projects"] = bool(kwargs["wave_all_projects"])
            if "review_card_width" in kwargs and kwargs["review_card_width"] is not None:
                self.settings["review_card_width"] = max(130, min(520, int(kwargs["review_card_width"])))
            self.save(sync_manifests=False)
            return dict(self.settings)

    def get_task_by_id(self, task_id: str) -> dict | None:
        """严格按唯一 `task_id` 精确查找任务，绝不回退匹配其他项目或同名任务（防止串图误写）。"""
        key = str(task_id or "").strip()
        if not key:
            return None
        with self._lock:
            hit = self._tasks_by_id.get(key)
            if hit is not None and hit.get("id") == key:
                return hit
            for t in self.tasks:
                if t.get("id") == key:
                    self._tasks_by_id[key] = t
                    return t
        return None

    def get_task(self, task_id_or_name: str) -> dict | None:
        key = str(task_id_or_name or "").strip()
        if not key:
            return None
        with self._lock:
            hit = self._tasks_by_id.get(key)
            if hit is not None and hit.get("id") == key:
                return hit
            for t in self.tasks:
                if t.get("id") == key:
                    self._tasks_by_id[key] = t
                    return t
            for t in self.tasks:
                if t.get("name") == key:
                    return t
        return None

    @staticmethod
    def get_task_slot_label(task: dict) -> str:
        """返回任务对应的标准占位/成品主干名（剧情关键帧优先纯序号如 `01`/`04-加`，资产沿用语义名）。"""
        st = normalize_gpt_stage(task.get("stage") or GPT_STAGE_ASSETS)
        out_fn = str(task.get("output_filename") or "").strip()
        if st == GPT_STAGE_KEYFRAMES and out_fn:
            norm = normalize_keyframe_slot_label(out_fn)
            return norm or sanitize_gpt_filename_stem(out_fn)
        return sanitize_gpt_filename_stem(out_fn or task.get("name") or task.get("id") or "")

    def _assign_keyframe_slot_filenames(
        self,
        normalized: list[dict],
        *,
        replace_existing: bool = False,
    ) -> None:
        """
        为所有新增的剧情关键帧 (`stage == keyframes`) 自动分配简洁纯数字顺序号 (`01`, `02`, `03`...)。
        - 若任务已显式提供合法序号或补插号（如 `05`、`04-加`、`04-加2`）且未冲突，则保留并规范补零；
        - 若传入复杂字母名（如 `B2_SEG01_F1_xxx`），成品文件名 `output_filename` 统一按序赋予 `01`/`02`/`03`...，
          原 `name` 仅保留作参考备注，确保落盘成品和检测序号绝对清晰有序。
        """
        kf_by_proj: dict[str, list[dict]] = {}
        for t in normalized:
            if normalize_gpt_stage(t.get("stage")) == GPT_STAGE_KEYFRAMES:
                pn = t.get("project_name") or DEFAULT_PROJECT_NAME
                kf_by_proj.setdefault(pn, []).append(t)
        if not kf_by_proj:
            return

        for pn, incoming in kf_by_proj.items():
            used_labels: set[str] = set()
            max_num = 0
            if not replace_existing:
                for et in self.tasks:
                    if (et.get("project_name") or DEFAULT_PROJECT_NAME) != pn:
                        continue
                    if normalize_gpt_stage(et.get("stage")) != GPT_STAGE_KEYFRAMES:
                        continue
                    elbl = self.get_task_slot_label(et)
                    enorm = normalize_keyframe_slot_label(elbl)
                    if enorm:
                        used_labels.add(enorm.lower())
                        m = _KEYFRAME_SLOT_RE.match(enorm)
                        if m and "-加" not in enorm:
                            max_num = max(max_num, int(m.group(1)))
                if pn != DEFAULT_PROJECT_NAME and self.projects_root_dir:
                    kf_dir = self.get_stage_dir(pn, GPT_STAGE_KEYFRAMES)
                    for fstem, _fname, _rp in self._list_dir_images_cached(kf_dir):
                        base = extract_slot_base_stem(fstem)
                        enorm = normalize_keyframe_slot_label(base)
                        if enorm:
                            used_labels.add(enorm.lower())
                            m = _KEYFRAME_SLOT_RE.match(enorm)
                            if m and "-加" not in enorm:
                                max_num = max(max_num, int(m.group(1)))

            next_num = max_num + 1
            for t in incoming:
                explicit = (
                    extract_leading_keyframe_slot_label(t.get("output_filename") or "")
                    or extract_leading_keyframe_slot_label(t.get("name") or "")
                )
                if explicit and explicit.lower() not in used_labels:
                    t["output_filename"] = explicit
                    used_labels.add(explicit.lower())
                    m = _KEYFRAME_SLOT_RE.match(explicit)
                    if m and "-加" not in explicit:
                        next_num = max(next_num, int(m.group(1)) + 1)
                else:
                    while format_keyframe_slot_label(next_num).lower() in used_labels:
                        next_num += 1
                    lbl = format_keyframe_slot_label(next_num)
                    t["output_filename"] = lbl
                    used_labels.add(lbl.lower())
                    next_num += 1

    def _assign_asset_slot_orders(
        self,
        normalized: list[dict],
        *,
        replace_existing: bool = False,
        replaced_scopes: set[tuple[str, str]] | None = None,
    ) -> None:
        """为绿幕/资产库任务分配稳定递增的 `slot_order` (1, 2, 3...)，保证资产固定占位序号清晰稳定。"""
        by_proj: dict[str, list[dict]] = {}
        for t in normalized:
            if normalize_gpt_stage(t.get("stage")) == GPT_STAGE_ASSETS:
                pn = t.get("project_name") or DEFAULT_PROJECT_NAME
                by_proj.setdefault(pn, []).append(t)
        if not by_proj:
            return
        for pn, incoming in by_proj.items():
            max_ord = 0
            if not (replace_existing and (replaced_scopes is None or (pn, GPT_STAGE_ASSETS) in replaced_scopes)):
                for idx_e, et in enumerate(self.tasks, start=1):
                    if (et.get("project_name") or DEFAULT_PROJECT_NAME) != pn:
                        continue
                    if normalize_gpt_stage(et.get("stage")) != GPT_STAGE_ASSETS:
                        continue
                    eo = int(et.get("slot_order") or 0)
                    max_ord = max(max_ord, eo if eo > 0 else idx_e)
            nxt = max_ord + 1
            for t in incoming:
                if int(t.get("slot_order") or 0) <= 0:
                    t["slot_order"] = nxt
                    nxt += 1
                else:
                    nxt = max(nxt, int(t["slot_order"]) + 1)

    def add_tasks(
        self,
        items: Iterable[dict],
        *,
        replace_existing: bool = False,
        default_project_name: str = "",
        default_stage: str = "",
    ) -> list[dict]:
        def_proj = sanitize_project_folder_name(default_project_name)
        def_stage = normalize_gpt_stage(default_stage) if default_stage else ""
        normalized: list[dict] = []
        for idx, raw in enumerate(items or [], start=1):
            if not isinstance(raw, dict):
                raise ValueError(f"第 {idx} 条任务格式无效")
            merged = dict(raw)
            if def_proj and not (merged.get("project_name") or merged.get("project")):
                merged["project_name"] = def_proj
            if def_stage and not merged.get("stage"):
                merged["stage"] = def_stage
            normalized.append(self._normalize_task(merged))

        with self._file_lock():
            self._reload_if_changed_unlocked()
            # 作用域安全的 replace_existing：指定项目/阶段时仅替换对应 (project_name, stage) 的固定占位，绝不误删其他项目或另一阶段！
            replaced_scopes: set[tuple[str, str]] | None = None
            if replace_existing:
                scopes: set[tuple[str, str]] = set()
                for t in normalized:
                    scopes.add((t.get("project_name") or DEFAULT_PROJECT_NAME, normalize_gpt_stage(t.get("stage"))))
                if not scopes and def_proj:
                    if def_stage:
                        scopes.add((def_proj, def_stage))
                    else:
                        scopes.add((def_proj, GPT_STAGE_ASSETS))
                        scopes.add((def_proj, GPT_STAGE_KEYFRAMES))
                if scopes:
                    replaced_scopes = scopes
                    self.tasks = [
                        et for et in self.tasks
                        if (et.get("project_name") or DEFAULT_PROJECT_NAME, normalize_gpt_stage(et.get("stage"))) not in scopes
                    ]
                    by_pn_stages: dict[str, list[str]] = {}
                    for sc_pn, sc_st in scopes:
                        by_pn_stages.setdefault(sc_pn, []).append(sc_st)
                    for sc_pn, sc_sts in by_pn_stages.items():
                        self._remove_review_inserts_matching_unlocked(sc_pn, stages=sc_sts)
                else:
                    self.tasks = []

            # 非替换模式：若同 (project_name, stage) 已存在同名固定占位，原地更新其提示词/参考图而不制造重复占位！
            result_tasks: list[dict] = []
            truly_new: list[dict] = []
            if not replace_existing:
                existing_by_key: dict[tuple[str, str, str], dict] = {}
                for et in self.tasks:
                    epn = (et.get("project_name") or DEFAULT_PROJECT_NAME).lower()
                    est = normalize_gpt_stage(et.get("stage"))
                    eslot = self.get_task_slot_label(et).lower()
                    ename = sanitize_gpt_filename_stem(et.get("name") or "", "").lower()
                    if eslot:
                        existing_by_key.setdefault((epn, est, eslot), et)
                    if ename:
                        existing_by_key.setdefault((epn, est, ename), et)
                for t in normalized:
                    tpn = (t.get("project_name") or DEFAULT_PROJECT_NAME).lower()
                    tst = normalize_gpt_stage(t.get("stage"))
                    t_out = sanitize_gpt_filename_stem(t.get("output_filename") or "", "").lower()
                    t_nm = sanitize_gpt_filename_stem(t.get("name") or "", "").lower()
                    t_kf = (
                        extract_leading_keyframe_slot_label(t.get("output_filename") or "")
                        or extract_leading_keyframe_slot_label(t.get("name") or "")
                    ).lower() if tst == GPT_STAGE_KEYFRAMES else ""
                    match = (
                        existing_by_key.get((tpn, tst, t_out)) if t_out else None
                    ) or (
                        existing_by_key.get((tpn, tst, t_kf)) if t_kf else None
                    ) or (
                        existing_by_key.get((tpn, tst, t_nm)) if t_nm else None
                    )
                    if match is not None:
                        match["name"] = t["name"]
                        if t["prompt"]:
                            match["prompt"] = t["prompt"]
                            match["is_insert_slot"] = False
                            if str(match.get("message") or "").startswith("➕ 补插空位"):
                                match["message"] = ""
                        match["images"] = list(t["images"])
                        if t.get("size"):
                            match["size"] = t["size"]
                        if t.get("output_dir"):
                            match["output_dir"] = t["output_dir"]
                        if t.get("output_filename"):
                            match["output_filename"] = t["output_filename"]
                        match["updated_at"] = self._now_str()
                        result_tasks.append(match)
                    else:
                        truly_new.append(t)
                        result_tasks.append(t)
            else:
                truly_new = normalized
                result_tasks = normalized

            self._assign_keyframe_slot_filenames(truly_new, replace_existing=replace_existing)
            self._assign_asset_slot_orders(truly_new, replace_existing=replace_existing, replaced_scopes=replaced_scopes)
            affected_projects: set[str] = set()
            for t in result_tasks:
                pn = t.get("project_name") or ""
                if pn and pn != DEFAULT_PROJECT_NAME and pn not in _IGNORED_ROOT_DIRNAMES:
                    affected_projects.add(pn)
                    if pn not in self.registered_projects:
                        self.registered_projects.append(pn)
                    if self.projects_root_dir:
                        self.ensure_project_structure(pn)
            if truly_new:
                self.tasks.extend(truly_new)
            self.save(manifest_projects=affected_projects or None)
        return result_tasks

    def _apply_task_fields_unlocked(self, task: dict, fields: dict) -> None:
        if "name" in fields and fields["name"] is not None:
            clean_name = str(fields["name"]).strip()
            if not clean_name:
                raise ValueError("任务名称不能为空")
            old_name = str(task.get("name") or "").strip()
            task["name"] = clean_name
            if (
                normalize_gpt_stage(task.get("stage")) == GPT_STAGE_ASSETS
                and "output_filename" not in fields
                and str(task.get("output_filename") or "").strip() in ("", old_name)
            ):
                task["output_filename"] = clean_name
                iid_nm = str(task.get("insert_id") or "").strip()
                pn_nm = task.get("project_name") or DEFAULT_PROJECT_NAME
                if iid_nm and pn_nm != DEFAULT_PROJECT_NAME and self.is_empty_prompt_slot(task):
                    rdata_nm = self.load_project_review_notes(pn_nm)
                    for ins in rdata_nm.get("inserts") or []:
                        if isinstance(ins, dict) and ins.get("insert_id") == iid_nm:
                            ins["slot_name"] = clean_name
                            ins["output_filename"] = clean_name
                            ins["updated_at"] = self._now_str()
                            self.save_project_review_notes(pn_nm, rdata_nm)
                            break
        if "prompt" in fields and fields["prompt"] is not None:
            clean_prompt = str(fields["prompt"]).strip()
            if not clean_prompt and not bool(task.get("is_insert_slot")):
                raise ValueError("描述词不能为空")
            task["prompt"] = clean_prompt
            if clean_prompt:
                task["is_insert_slot"] = False
                if str(task.get("message") or "").startswith("➕ 补插空位"):
                    task["message"] = ""
        if "insert_note" in fields and fields["insert_note"] is not None:
            inote = str(fields["insert_note"]).strip()
            task["insert_note"] = inote
            iid = str(task.get("insert_id") or "").strip()
            pn_t = task.get("project_name") or DEFAULT_PROJECT_NAME
            if iid and pn_t != DEFAULT_PROJECT_NAME:
                rdata = self.load_project_review_notes(pn_t)
                for ins in rdata.get("inserts") or []:
                    if isinstance(ins, dict) and ins.get("insert_id") == iid:
                        ins["note"] = inote
                        ins["updated_at"] = self._now_str()
                        self.save_project_review_notes(pn_t, rdata)
                        break
        if "images" in fields:
            task["images"] = split_image_entries(fields["images"])
        elif "image_paths" in fields:
            task["images"] = split_image_entries(fields["image_paths"])
        if "size" in fields and fields["size"] is not None:
            task["size"] = str(fields["size"]).strip()
        if "project_name" in fields and fields["project_name"] is not None:
            pn = sanitize_project_folder_name(fields["project_name"])
            task["project_name"] = pn
            if pn and pn != DEFAULT_PROJECT_NAME and pn not in self.registered_projects:
                self.registered_projects.append(pn)
                if self.projects_root_dir:
                    self.ensure_project_structure(pn)
        if "stage" in fields and fields["stage"] is not None:
            task["stage"] = normalize_gpt_stage(fields["stage"], default=task.get("stage") or GPT_STAGE_ASSETS)
        if "output_dir" in fields and fields["output_dir"] is not None:
            task["output_dir"] = str(fields["output_dir"]).strip()
        if "output_filename" in fields and fields["output_filename"] is not None:
            task["output_filename"] = str(fields["output_filename"]).strip()
        if "status" in fields and fields["status"] in ("pending", "running", "success", "failed"):
            task["status"] = fields["status"]
        if "review_status" in fields and fields["review_status"] is not None:
            task["review_status"] = normalize_review_status(fields["review_status"])
        if "review_note" in fields and fields["review_note"] is not None:
            note = str(fields["review_note"]).strip()
            task["review_note"] = note
            if note and "review_status" not in fields:
                task["review_status"] = "rework"
        if "message" in fields and fields["message"] is not None:
            task["message"] = str(fields["message"]).strip()
        if "assigned_client" in fields and fields["assigned_client"] is not None:
            task["assigned_client"] = str(fields["assigned_client"]).strip()
        if "assigned_email" in fields and fields["assigned_email"] is not None:
            task["assigned_email"] = str(fields["assigned_email"]).strip()
        if "chat_url" in fields and fields["chat_url"] is not None:
            task["chat_url"] = str(fields["chat_url"]).strip()
        if "attempts" in fields and fields["attempts"] is not None:
            task["attempts"] = int(fields["attempts"])
        task["updated_at"] = self._now_str()
        if "review_status" in fields or "review_note" in fields:
            self._sync_task_review_to_project_file(task)

    def update_task(self, task_id_or_name: str, *, persist: bool = True, **fields) -> dict | None:
        if not persist:
            with self._lock:
                task = self.get_task(task_id_or_name)
                if task is None:
                    return None
                self._apply_task_fields_unlocked(task, fields)
                return dict(task)
        with self._file_lock():
            self._reload_if_changed_unlocked()
            task = self.get_task(task_id_or_name)
            if task is None:
                return None
            old_proj = str(task.get("project_name") or "").strip()
            self._apply_task_fields_unlocked(task, fields)
            new_proj = str(task.get("project_name") or "").strip()
            affected = [p for p in dict.fromkeys((old_proj, new_proj)) if p and p != DEFAULT_PROJECT_NAME]
            _slot_keys = {"name", "prompt", "images", "image_paths", "size", "project_name", "stage", "output_dir", "output_filename", "insert_note"}
            need_manifest = bool(_slot_keys & set(fields.keys()))
            self.save(sync_manifests=need_manifest and bool(affected), manifest_projects=affected or None)
            return dict(task)

    def update_tasks_batch(self, updates: list[tuple[str, dict]], *, persist: bool = True) -> int:
        """Applies multiple `(task_id_or_name, fields)` updates under one lock and at most one `save()`."""
        if not updates:
            return 0
        _slot_keys = {"name", "prompt", "images", "image_paths", "size", "project_name", "stage", "output_dir", "output_filename", "insert_note"}
        ctx = self._file_lock() if persist else self._lock
        with ctx:
            if persist:
                self._reload_if_changed_unlocked()
            affected: set[str] = set()
            need_manifest = False
            updated_cnt = 0
            for tid, fields in updates:
                if not isinstance(fields, dict):
                    continue
                task = self.get_task(tid)
                if task is None:
                    continue
                old_p = str(task.get("project_name") or "").strip()
                self._apply_task_fields_unlocked(task, fields)
                new_p = str(task.get("project_name") or "").strip()
                for p in (old_p, new_p):
                    if p and p != DEFAULT_PROJECT_NAME:
                        affected.add(p)
                if _slot_keys & set(fields.keys()):
                    need_manifest = True
                updated_cnt += 1
            if persist and updated_cnt > 0:
                self.save(sync_manifests=need_manifest and bool(affected), manifest_projects=affected or None)
            return updated_cnt

    def delete_tasks(
        self,
        task_ids: list[str] | None = None,
        *,
        mode: str = "ids",
        project_name: str = "",
        stage: str = "",
    ) -> int:
        proj_filter = sanitize_project_folder_name(project_name) if project_name else ""
        stage_filter = normalize_gpt_stage(stage) if stage else ""

        def _matches_scope(t: dict) -> bool:
            if proj_filter:
                tp = t.get("project_name") or DEFAULT_PROJECT_NAME
                if tp != proj_filter:
                    return False
            if stage_filter and (t.get("stage") or GPT_STAGE_ASSETS) != stage_filter:
                return False
            return True

        with self._file_lock():
            self._reload_if_changed_unlocked()
            before_tasks = list(self.tasks)
            before = len(self.tasks)
            affected_projects = {
                t.get("project_name") or ""
                for t in self.tasks
                if t.get("project_name") and t.get("project_name") != DEFAULT_PROJECT_NAME
            }
            if proj_filter and proj_filter != DEFAULT_PROJECT_NAME:
                affected_projects.add(proj_filter)
            reg_changed = False
            if mode == "all":
                if proj_filter or stage_filter:
                    self.tasks = [t for t in self.tasks if not _matches_scope(t)]
                else:
                    self.tasks = []
            elif mode == "project":
                if proj_filter:
                    self.tasks = [t for t in self.tasks if not _matches_scope(t)]
                    if proj_filter in self.registered_projects:
                        self.registered_projects = [p for p in self.registered_projects if p != proj_filter]
                        reg_changed = True
            elif mode == "stage":
                if proj_filter or stage_filter:
                    self.tasks = [t for t in self.tasks if not _matches_scope(t)]
            elif mode == "completed":
                self.tasks = [
                    t for t in self.tasks
                    if not (t.get("status") == "success" and _matches_scope(t))
                ]
            else:
                id_set = {str(x).strip() for x in (task_ids or []) if str(x or "").strip()}
                self.tasks = [
                    t for t in self.tasks
                    if not ((t.get("id") in id_set or t.get("name") in id_set) and _matches_scope(t))
                ]
            kept_ids = {t.get("id") for t in self.tasks}
            removed_tasks = [t for t in before_tasks if t.get("id") not in kept_ids]
            by_proj_rm_iids: dict[str, set[str]] = {}
            by_proj_rm_slots: dict[str, set[tuple[str, str]]] = {}
            for rt in removed_tasks:
                rpn = rt.get("project_name") or DEFAULT_PROJECT_NAME
                if rpn == DEFAULT_PROJECT_NAME:
                    continue
                iid = str(rt.get("insert_id") or "").strip()
                if iid:
                    by_proj_rm_iids.setdefault(rpn, set()).add(iid)
                if rt.get("is_insert_slot") or iid:
                    rst = normalize_gpt_stage(rt.get("stage"))
                    rslot = self.get_task_slot_label(rt).lower()
                    if rslot:
                        by_proj_rm_slots.setdefault(rpn, set()).add((rst, rslot))
            for rpn in set(by_proj_rm_iids) | set(by_proj_rm_slots):
                self._remove_review_inserts_matching_unlocked(
                    rpn,
                    insert_ids=by_proj_rm_iids.get(rpn) or (),
                    stage_slot_keys=by_proj_rm_slots.get(rpn) or (),
                )
            removed = before - len(self.tasks)
            if removed > 0 or reg_changed:
                self._rebuild_task_index()
                self.save(manifest_projects=affected_projects)
            return removed

    def reset_failed_tasks_to_pending(self, task_ids: list[str] | None = None) -> int:
        id_filter = {str(x).strip() for x in (task_ids or []) if str(x or "").strip()} if task_ids else None
        count = 0
        affected: set[str] = set()
        with self._lock:
            now = self._now_str()
            for t in self.tasks:
                if id_filter is not None and t.get("id") not in id_filter:
                    continue
                if t.get("status") == "failed":
                    t["status"] = "pending"
                    t["assigned_client"] = ""
                    t["assigned_email"] = ""
                    t["message"] = "已加入延迟重试队列"
                    t["updated_at"] = now
                    pn = str(t.get("project_name") or "").strip()
                    if pn and pn != DEFAULT_PROJECT_NAME:
                        affected.add(pn)
                    count += 1
            if count > 0:
                self.save(sync_manifests=bool(affected), manifest_projects=affected or None)
        return count

    def reset_unfinished_tasks_to_pending(
        self,
        task_ids: list[str] | None = None,
        *,
        exclude_task_ids: Iterable[str] | None = None,
        include_failed: bool = True,
        include_running: bool = True,
        assigned_client: str | None = None,
        reset_attempts: bool = False,
        message: str = "已重置为待生成",
        running_message: str | None = None,
    ) -> dict[str, int]:
        """将所有未完成（非 success/pending）的任务安全重置为 pending，防止失败或僵尸「生成中」任务卡死无法重试。"""
        id_filter = (
            {str(x).strip() for x in task_ids if str(x or "").strip()}
            if task_ids is not None
            else None
        )
        exclude_set = {str(x).strip() for x in (exclude_task_ids or []) if str(x or "").strip()}
        cid_filter = str(assigned_client or "").strip() if assigned_client is not None else ""
        stats = {"total": 0, "failed": 0, "running": 0, "other": 0}
        affected: set[str] = set()
        with self._lock:
            now = self._now_str()
            for t in self.tasks:
                tid = str(t.get("id") or "").strip()
                if id_filter is not None and tid not in id_filter:
                    continue
                if tid and tid in exclude_set:
                    continue
                st = str(t.get("status") or "pending").strip().lower()
                if st in ("success", "pending"):
                    continue
                if st == "failed" and not include_failed:
                    continue
                if st == "running" and not include_running:
                    continue
                if cid_filter and str(t.get("assigned_client") or "").strip() != cid_filter:
                    continue
                t["status"] = "pending"
                t["assigned_client"] = ""
                t["assigned_email"] = ""
                if reset_attempts:
                    t["attempts"] = 0
                if st == "running" and running_message is not None:
                    t["message"] = str(running_message)
                else:
                    t["message"] = str(message)
                t["updated_at"] = now
                pn = str(t.get("project_name") or "").strip()
                if pn and pn != DEFAULT_PROJECT_NAME:
                    affected.add(pn)
                stats["total"] += 1
                if st == "failed":
                    stats["failed"] += 1
                elif st == "running":
                    stats["running"] += 1
                else:
                    stats["other"] += 1
            if stats["total"] > 0:
                self.save(sync_manifests=bool(affected), manifest_projects=affected or None)
        return stats

    # ──────────────────────────────── 18 小时异常/失败浏览器冷却登记
    @staticmethod
    def extract_account_keys(client_info: dict | str) -> list[str]:
        if isinstance(client_info, str):
            k = client_info.strip().lower()
            return [k] if k else []
        if not isinstance(client_info, dict):
            return []
        keys: list[str] = []
        for field in ("instance_id", "email", "client_id"):
            val = str(client_info.get(field) or "").strip().lower()
            if val and val not in keys:
                keys.append(val)
        pid = str(client_info.get("profile_id") or "").strip().lower()
        if not pid and client_info.get("id") and any(
            k in client_info for k in ("profile_dir", "exe_path", "user_data_dir")
        ):
            pid = str(client_info.get("id") or "").strip().lower()
        if pid:
            pkey = f"profile:{pid}"
            if pkey not in keys:
                keys.append(pkey)
        return keys

    @classmethod
    def _record_expires_ts(cls, rec: dict) -> float | None:
        if not isinstance(rec, dict):
            return None
        if rec.get("expires_ts") is not None:
            try:
                return float(rec["expires_ts"])
            except (TypeError, ValueError):
                pass
        hrs = ACCOUNT_COOLDOWN_HOURS
        if rec.get("cooldown_hours") is not None:
            try:
                hrs = max(0.01, float(rec["cooldown_hours"]))
            except (TypeError, ValueError):
                hrs = ACCOUNT_COOLDOWN_HOURS
        if rec.get("marked_ts") is not None:
            try:
                return float(rec["marked_ts"]) + hrs * 3600.0
            except (TypeError, ValueError):
                pass
        marked_at = str(rec.get("marked_at") or "").strip()
        if marked_at:
            try:
                return datetime.strptime(marked_at, "%Y-%m-%d %H:%M:%S").timestamp() + hrs * 3600.0
            except Exception:
                pass
        return None

    @classmethod
    def _is_anomaly_record_active(cls, rec: dict, now_ts: float | None = None) -> bool:
        if not isinstance(rec, dict):
            return False
        cur = float(now_ts if now_ts is not None else time.time())
        exp_ts = cls._record_expires_ts(rec)
        if exp_ts is not None:
            return cur < exp_ts
        date_str = str(rec.get("date") or "").strip()
        if date_str:
            return date_str == cls.today_str()
        return False

    def mark_account_anomaly(
        self,
        keys: Iterable[str] | dict | str,
        code: str,
        reason: str,
        *,
        email: str = "",
        client_id: str = "",
        instance_id: str = "",
        profile_id: str = "",
        platform: str = "chatgpt",
        cooldown_hours: float = ACCOUNT_COOLDOWN_HOURS,
        now_ts: float | None = None,
    ) -> dict:
        plat = "flow" if str(platform or "").strip().lower() == "flow" else "chatgpt"
        if isinstance(keys, (dict, str)):
            raw_keys = self.extract_account_keys(keys)
        else:
            raw_keys = [self._norm_key(k) for k in keys if self._norm_key(k)]
        if not raw_keys and instance_id:
            raw_keys.append(self._norm_key(instance_id))
        if not raw_keys and email:
            raw_keys.append(self._norm_key(email))
        if not raw_keys and client_id:
            raw_keys.append(self._norm_key(client_id))
        if not raw_keys and profile_id:
            raw_keys.append(f"profile:{self._norm_key(profile_id)}")
        if plat == "flow":
            raw_keys = [k if k.startswith("flowimg:") else f"flowimg:{k}" for k in raw_keys]

        base_ts = float(now_ts if now_ts is not None else time.time())
        hrs = max(0.01, float(cooldown_hours or ACCOUNT_COOLDOWN_HOURS))
        exp_ts = base_ts + hrs * 3600.0
        marked_dt = datetime.fromtimestamp(base_ts)
        exp_dt = datetime.fromtimestamp(exp_ts)

        record = {
            "date": marked_dt.strftime("%Y-%m-%d"),
            "platform": plat,
            "code": str(code or "anomaly").strip(),
            "reason": str(reason or "账号失败冷却").strip(),
            "email": str(email or "").strip(),
            "client_id": str(client_id or "").strip(),
            "instance_id": str(instance_id or "").strip(),
            "profile_id": str(profile_id or "").strip(),
            "marked_at": marked_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "marked_ts": round(base_ts, 3),
            "cooldown_hours": round(hrs, 2),
            "expires_ts": round(exp_ts, 3),
            "expires_at": exp_dt.strftime("%Y-%m-%d %H:%M:%S"),
        }
        with self._lock:
            for k in raw_keys:
                self.daily_anomalies[k] = dict(record)
            self.save(sync_manifests=False)
        return record

    def _enrich_active_record(self, rec: dict, now_ts: float) -> dict:
        out = dict(rec)
        exp_ts = self._record_expires_ts(rec)
        if exp_ts is not None:
            rem_sec = max(0.0, exp_ts - now_ts)
            out["remaining_sec"] = round(rem_sec, 1)
            out["remaining_hours"] = round(rem_sec / 3600.0, 2)
        return out

    def get_today_anomaly(
        self,
        client_info: dict | str,
        *,
        now_ts: float | None = None,
        platform: str = "chatgpt",
    ) -> dict | None:
        plat = "flow" if str(platform or "").strip().lower() == "flow" else "chatgpt"
        cur = float(now_ts if now_ts is not None else time.time())
        keys = self.extract_account_keys(client_info)
        if not keys:
            return None
        lookup_keys = [k if k.startswith("flowimg:") else f"flowimg:{k}" for k in keys] if plat == "flow" else list(keys)
        key_set = set(keys)
        with self._lock:
            for k in lookup_keys:
                rec = self.daily_anomalies.get(k)
                if isinstance(rec, dict) and self._is_anomaly_record_active(rec, cur):
                    rec_plat = "flow" if str(rec.get("platform") or "").strip().lower() == "flow" else "chatgpt"
                    if rec_plat == plat:
                        return self._enrich_active_record(rec, cur)
            for rec in self.daily_anomalies.values():
                if not isinstance(rec, dict) or not self._is_anomaly_record_active(rec, cur):
                    continue
                rec_plat = "flow" if str(rec.get("platform") or "").strip().lower() == "flow" else "chatgpt"
                if rec_plat != plat:
                    continue
                rec_keys = set(self.extract_account_keys(rec))
                if rec_keys & key_set:
                    return self._enrich_active_record(rec, cur)
        return None

    get_account_cooldown = get_today_anomaly

    def list_today_anomalies(self, *, now_ts: float | None = None) -> dict[str, dict]:
        cur = float(now_ts if now_ts is not None else time.time())
        with self._lock:
            return {
                k: self._enrich_active_record(v, cur)
                for k, v in self.daily_anomalies.items()
                if isinstance(v, dict) and self._is_anomaly_record_active(v, cur)
            }

    def list_unique_active_anomalies(self, *, now_ts: float | None = None) -> list[dict]:
        cur = float(now_ts if now_ts is not None else time.time())
        with self._lock:
            seen_ids: set[str] = set()
            unique: list[dict] = []
            for k, v in self.daily_anomalies.items():
                if not isinstance(v, dict) or not self._is_anomaly_record_active(v, cur):
                    continue
                canon = (
                    str(v.get("instance_id") or "").strip().lower()
                    or str(v.get("email") or "").strip().lower()
                    or (f"profile:{str(v['profile_id']).strip().lower()}" if v.get("profile_id") else "")
                    or str(v.get("client_id") or "").strip().lower()
                    or str(k).strip().lower()
                )
                if canon in seen_ids:
                    continue
                seen_ids.add(canon)
                item = self._enrich_active_record(v, cur)
                item["display_id"] = (
                    str(v.get("instance_id") or "").strip()
                    or str(v.get("email") or "").strip()
                    or str(v.get("client_id") or "").strip()
                    or str(k)
                )
                unique.append(item)
            return unique

    def clear_today_anomalies(self, keys: Iterable[str] | None = None) -> int:
        with self._lock:
            if keys is None:
                cnt = len(self.daily_anomalies)
                self.daily_anomalies = {}
                if cnt:
                    self.save(sync_manifests=False)
                return cnt
            key_set = {self._norm_key(k) for k in keys if self._norm_key(k)}
            removed = 0
            for k in list(self.daily_anomalies.keys()):
                if k in key_set:
                    del self.daily_anomalies[k]
                    removed += 1
            if removed:
                self.save(sync_manifests=False)
            return removed

    def clear_account_records_for_profiles(
        self,
        profiles_or_keys: Iterable[dict | str],
        *,
        clear_cooldown: bool = True,
        clear_usage: bool = True,
        date_str: str | None = None,
    ) -> int:
        """
        精准清除指定浏览器分身在 GPT 生图模块中的 18 小时冷却记录与/或今日生图次数。
        同时按 dict 键与记录内部字段（profile_id / instance_id / email / client_id）双向匹配，
        彻底避免浏览器管理右键解除冷却后 GPT 生图仍误判冷却中。
        """
        key_set: set[str] = set()
        for item in (profiles_or_keys or []):
            if isinstance(item, dict):
                key_set.update(self.extract_account_keys(item))
                pid = self._norm_key(item.get("id") or item.get("profile_id") or "")
                if pid:
                    key_set.add(pid)
                    key_set.add(f"profile:{pid}")
                iid = self._norm_key(item.get("instance_id") or "")
                if iid:
                    key_set.add(iid)
                    if not iid.endswith("@gpt"):
                        key_set.add(f"{iid}@gpt")
            elif isinstance(item, str):
                nk = self._norm_key(item)
                if nk:
                    key_set.add(nk)
                    if not nk.startswith("profile:"):
                        key_set.add(f"profile:{nk}")
        if not key_set:
            return 0

        removed = 0
        d = str(date_str or self.today_str()).strip()
        with self._lock:
            if clear_cooldown and isinstance(self.daily_anomalies, dict):
                for k in list(self.daily_anomalies.keys()):
                    rec = self.daily_anomalies.get(k)
                    rec_keys = set(self.extract_account_keys(rec)) if isinstance(rec, dict) else set()
                    if self._norm_key(k) in key_set or (rec_keys & key_set):
                        del self.daily_anomalies[k]
                        removed += 1
            if clear_usage and isinstance(self.daily_usage, dict):
                day_map = self.daily_usage.get(d)
                if isinstance(day_map, dict):
                    for k in list(day_map.keys()):
                        rec = day_map.get(k)
                        rec_keys = set(self.extract_account_keys(rec)) if isinstance(rec, dict) else set()
                        if self._norm_key(k) in key_set or (rec_keys & key_set):
                            del day_map[k]
                            removed += 1
            if removed:
                self.save(sync_manifests=False)
        return removed

    # ──────────────────────────────── 按日持久化生成次数统计（过 00:00 自动刷新）
    @classmethod
    def _prune_daily_usage_dict(cls, raw: dict) -> dict[str, dict[str, dict]]:
        if not isinstance(raw, dict):
            return {}
        valid_dates = sorted(
            [str(k) for k, v in raw.items() if isinstance(v, dict) and str(k).strip()],
            reverse=True,
        )[:7]
        out: dict[str, dict[str, dict]] = {}
        for d in valid_dates:
            day_map = {}
            for ak, rec in (raw.get(d) or {}).items():
                if isinstance(rec, dict) and ak:
                    day_map[str(ak).strip().lower()] = {
                        "count": max(0, int(rec.get("count") or 0)),
                        "last_at": str(rec.get("last_at") or "").strip(),
                        "date": str(rec.get("date") or d).strip(),
                        "client_id": str(rec.get("client_id") or "").strip(),
                        "instance_id": str(rec.get("instance_id") or "").strip(),
                        "email": str(rec.get("email") or "").strip(),
                        "profile_id": str(rec.get("profile_id") or "").strip(),
                    }
            if day_map:
                out[d] = day_map
        return out

    def record_account_success(
        self,
        keys: Iterable[str] | dict | str,
        *,
        count_delta: int = 1,
        email: str = "",
        client_id: str = "",
        instance_id: str = "",
        profile_id: str = "",
        date_str: str | None = None,
        now_str: str | None = None,
    ) -> int:
        if isinstance(keys, (dict, str)):
            raw_keys = self.extract_account_keys(keys)
        else:
            raw_keys = [self._norm_key(k) for k in keys if self._norm_key(k)]
        for v in (instance_id, email, client_id):
            nv = self._norm_key(v)
            if nv and nv not in raw_keys:
                raw_keys.append(nv)
        if profile_id:
            pk = f"profile:{self._norm_key(profile_id)}"
            if pk not in raw_keys:
                raw_keys.append(pk)
        if not raw_keys:
            return 0

        d = str(date_str or self.today_str()).strip()
        ts = str(now_str or self._now_str()).strip()
        with self._lock:
            day_map = self.daily_usage.setdefault(d, {})
            cur_cnt = 0
            key_set = set(raw_keys)
            for k in raw_keys:
                rec = day_map.get(k)
                if isinstance(rec, dict):
                    cur_cnt = max(cur_cnt, int(rec.get("count") or 0))
            for rec in day_map.values():
                if isinstance(rec, dict) and (set(self.extract_account_keys(rec)) & key_set):
                    cur_cnt = max(cur_cnt, int(rec.get("count") or 0))
            new_cnt = cur_cnt + max(1, int(count_delta or 1))
            entry = {
                "count": new_cnt,
                "last_at": ts,
                "date": d,
                "client_id": str(client_id or "").strip(),
                "instance_id": str(instance_id or "").strip(),
                "email": str(email or "").strip(),
                "profile_id": str(profile_id or "").strip(),
            }
            for k in raw_keys:
                day_map[k] = dict(entry)
            self.save(sync_manifests=False)
            return new_cnt

    def get_account_today_usage_info(self, client_info: dict | str, *, date_str: str | None = None) -> dict | None:
        keys = self.extract_account_keys(client_info)
        if not keys:
            return None
        d = str(date_str or self.today_str()).strip()
        key_set = set(keys)
        with self._lock:
            day_map = self.daily_usage.get(d) or {}
            best_rec = None
            best_cnt = -1
            for k in keys:
                rec = day_map.get(k)
                if isinstance(rec, dict) and int(rec.get("count") or 0) > best_cnt:
                    best_cnt = int(rec.get("count") or 0)
                    best_rec = rec
            for rec in day_map.values():
                if not isinstance(rec, dict):
                    continue
                if set(self.extract_account_keys(rec)) & key_set:
                    c = int(rec.get("count") or 0)
                    if c > best_cnt:
                        best_cnt = c
                        best_rec = rec
            return dict(best_rec) if best_rec is not None else None

    def get_account_today_count(self, client_info: dict | str, *, date_str: str | None = None) -> int:
        rec = self.get_account_today_usage_info(client_info, date_str=date_str)
        return int(rec.get("count") or 0) if rec else 0

    def is_account_today_exhausted(
        self,
        client_info: dict | str,
        max_per_account: int,
        *,
        date_str: str | None = None,
    ) -> bool:
        cap = max(1, int(max_per_account or 1))
        return self.get_account_today_count(client_info, date_str=date_str) >= cap

    def clear_today_usage(self, *, date_str: str | None = None) -> int:
        with self._lock:
            if date_str == "*":
                cnt = sum(len(v) for v in self.daily_usage.values() if isinstance(v, dict))
                self.daily_usage = {}
                if cnt:
                    self.save(sync_manifests=False)
                return cnt
            d = str(date_str or self.today_str()).strip()
            day_map = self.daily_usage.pop(d, None)
            cnt = len(day_map) if isinstance(day_map, dict) else 0
            if cnt:
                self.save(sync_manifests=False)
            return cnt

    # ──────────────────────────────── 生成图片多图落盘（一次出 2 张全保留）
    @staticmethod
    def _uniquify_path(target: Path, *, keyframe_style: bool = False) -> Path:
        if not target.exists():
            return target
        stem, suffix, parent = target.stem, target.suffix, target.parent
        if keyframe_style:
            base = extract_slot_base_stem(stem) or stem
            for i in range(2, 1000):
                cand = parent / f"{base}-{i}{suffix}"
                if not cand.exists():
                    return cand
        for i in range(2, 1000):
            cand = parent / f"{stem}_v{i}{suffix}"
            if not cand.exists():
                return cand
        return parent / f"{stem}_{uuid.uuid4().hex[:6]}{suffix}"

    @staticmethod
    def decode_and_normalize_generated_images(images_b64: list[str]) -> tuple[list[tuple[bytes, str, str]], int]:
        """Pure CPU helper: base64-decodes, converts WEBP->PNG, and computes SHA-256 digests."""
        decoded_items: list[tuple[bytes, str, str]] = []
        webp_converted_cnt = 0
        for item in images_b64 or []:
            raw_str = str(item or "").strip()
            if not raw_str:
                continue
            if raw_str.startswith("data:") and "," in raw_str:
                raw_str = raw_str.split(",", 1)[1]
            raw_bytes = base64.b64decode(raw_str)
            data, ext, was_converted = ensure_png_if_webp(raw_bytes)
            if was_converted:
                webp_converted_cnt += 1
            digest = hashlib.sha256(data).hexdigest()
            decoded_items.append((data, ext, digest))
        return decoded_items, webp_converted_cnt

    def save_generated_images(
        self,
        task_id: str,
        images_b64: list[str],
        *,
        chat_url: str = "",
        client_id: str = "",
        email: str = "",
        expected_project_name: str = "",
        expected_stage: str = "",
        expected_slot_label: str = "",
        check_cross_task_dup: bool | None = None,
        predecoded_images: tuple[list[tuple[bytes, str, str]], int] | None = None,
    ) -> list[str]:
        """
        解码并保存浏览器回传的所有生成图：
        - 剧情关键帧 (`keyframes`)：纯数字命名，1 张 -> `05.png`，2 张 -> `05.png` + `05-2.png`，3 张 -> `05.png` + `05-2.png` + `05-3.png`；
        - 资产库 (`assets`)：1 张 -> `资产名.png`，2 张 -> `资产名.png` + `资产名_2.png`；
        - 强制按唯一 `task_id` 查找、校验项目/阶段/占位归属，并在落盘前通过 SHA-256 拦截跨任务完全相同的串图！
        """
        with self._lock:
            task = self.get_task_by_id(task_id)
            if task is None:
                raise ValueError(f"未找到精确匹配的任务 ID: {task_id}")
            task_proj = str(task.get("project_name") or DEFAULT_PROJECT_NAME)
            task_stage = normalize_gpt_stage(task.get("stage"))
            stem = self.get_task_slot_label(task)
            exp_proj = sanitize_project_folder_name(expected_project_name) if str(expected_project_name or "").strip() else ""
            if exp_proj and exp_proj != task_proj:
                raise ValueError(f"防串图拦截：回传项目「{exp_proj}」与目标任务所属项目「{task_proj}」不一致")
            if str(expected_stage or "").strip() and normalize_gpt_stage(expected_stage) != task_stage:
                raise ValueError(f"防串图拦截：回传阶段「{expected_stage}」与目标任务阶段「{task_stage}」不一致")
            exp_slot = str(expected_slot_label or "").strip()
            if exp_slot and exp_slot.lower() != stem.lower():
                raise ValueError(f"防串图拦截：回传占位「{exp_slot}」与目标任务占位「{stem}」不一致")

            out_base = self.resolve_task_output_dir(task)
            out_base.mkdir(parents=True, exist_ok=True)
            is_kf = (task_stage == GPT_STAGE_KEYFRAMES)

            # 构建跨任务已存图 SHA-256 映射（排除当前 task_id 自身，用于落盘前最后一道防串图硬闸门）
            other_hash_owner: dict[str, tuple[str, str, str]] = {}
            for ot in self.tasks:
                otid = str(ot.get("id") or "")
                if not otid or otid == task["id"]:
                    continue
                if ot.get("status") != "success":
                    continue
                ohs = ot.get("image_hashes") or []
                if not ohs:
                    continue
                olbl = self.get_task_slot_label(ot) or str(ot.get("name") or otid)
                opn = str(ot.get("project_name") or DEFAULT_PROJECT_NAME)
                for h in ohs:
                    hs = str(h or "").strip().lower()
                    if hs:
                        other_hash_owner.setdefault(hs, (otid, olbl, opn))

        # 先在内存中完成全部解码、WEBP->PNG 转换与 SHA-256 跨任务查重，全部通过后再落盘！
        if predecoded_images is not None:
            raw_decoded, webp_converted_cnt = predecoded_images
        else:
            raw_decoded, webp_converted_cnt = self.decode_and_normalize_generated_images(images_b64)
        decoded_items: list[tuple[bytes, str, str]] = []
        for data, ext, digest in raw_decoded:
            should_check_dup = (
                bool(check_cross_task_dup)
                if check_cross_task_dup is not None
                else (len(data) >= CROSS_TASK_DUP_MIN_BYTES)
            )
            if should_check_dup and digest in other_hash_owner:
                o_tid, o_lbl, o_proj = other_hash_owner[digest]
                raise CrossTaskImageCollisionError(
                    f"防串图拦截：即将写入占位「{stem}」的图片与「{o_proj}/{o_lbl}」完全一致，已拒绝落盘",
                    other_task_id=o_tid,
                    other_slot_label=o_lbl,
                    other_project_name=o_proj,
                    sha256=digest,
                )
            decoded_items.append((data, ext, digest))

        if not decoded_items:
            raise ValueError("未收到任何有效生成图片数据")

        saved_paths: list[str] = []
        new_hashes: list[str] = []
        for idx, (data, ext, digest) in enumerate(decoded_items, start=1):
            if is_kf:
                suffix_tag = "" if idx == 1 else f"-{idx}"
                target = self._uniquify_path(out_base / f"{stem}{suffix_tag}{ext}", keyframe_style=True)
            else:
                suffix_tag = "" if idx == 1 else f"_{idx}"
                target = self._uniquify_path(out_base / f"{stem}{suffix_tag}{ext}", keyframe_style=False)
            target.write_bytes(data)
            saved_paths.append(str(target.resolve()))
            new_hashes.append(digest)

        with self._lock:
            task = self.get_task_by_id(task_id)
            if task is not None:
                self._invalidate_dir_cache(out_base)
                prev_saved = list(task.get("saved_files") or [])
                merged_saved: list[str] = []
                seen_sv: set[str] = set()
                for fp in [*prev_saved, *saved_paths]:
                    s_fp = str(fp or "").strip()
                    if s_fp and s_fp.lower() not in seen_sv and Path(s_fp).is_file():
                        seen_sv.add(s_fp.lower())
                        merged_saved.append(s_fp)
                task["saved_files"] = merged_saved or saved_paths
                all_existing = self.find_task_existing_files(task)
                if all_existing:
                    task["saved_files"] = all_existing
                prev_hashes = [str(x).strip().lower() for x in (task.get("image_hashes") or []) if str(x or "").strip()]
                merged_hashes = list(dict.fromkeys([*prev_hashes, *new_hashes]))
                task["image_hashes"] = merged_hashes
                total_on_disk = len(task["saved_files"])
                task["status"] = "success"
                task["is_insert_slot"] = False
                task["review_status"] = "pending"
                task["last_webp_converted_count"] = webp_converted_cnt
                if chat_url:
                    task["chat_url"] = str(chat_url).strip()
                if client_id:
                    task["assigned_client"] = client_id
                if email:
                    task["assigned_email"] = email
                archives_exist = bool(self.find_stem_rework_archives(out_base, stem))
                was_reworked = (
                    int(task.get("rework_count") or 0) > 0
                    or bool(str(task.get("last_rework_note") or "").strip())
                    or archives_exist
                )
                now_str = self._now_str()
                conv_tail = f" · 已转 PNG×{webp_converted_cnt}" if webp_converted_cnt > 0 else ""
                dup_tail = f" · ⚠️ 重复多图({total_on_disk}张)" if total_on_disk >= 2 else ""
                if was_reworked:
                    task["rework_count"] = max(1, int(task.get("rework_count") or 0))
                    task["rework_review_pending"] = True
                    task["rework_regenerated_at"] = now_str
                    task["rework_verified_mtime"] = 0.0
                    task["message"] = f"已生成 {len(saved_paths)} 张图片（✨ 返修新图待验收{conv_tail}{dup_tail}）"
                elif total_on_disk >= 2:
                    task["rework_review_pending"] = False
                    conv_msg = f"，已自动将 {webp_converted_cnt} 张 WEBP 转为 PNG" if webp_converted_cnt > 0 else ""
                    task["message"] = f"⚠️ 重复完成：本占位现共 {total_on_disk} 张图（可右键只留主图{conv_msg}）"
                else:
                    task["rework_review_pending"] = False
                    task["message"] = f"已生成 {len(saved_paths)} 张图片" + (f"（已自动将 {webp_converted_cnt} 张 WEBP 转为 PNG）" if webp_converted_cnt > 0 else "")
                task["updated_at"] = now_str
                if task_proj != DEFAULT_PROJECT_NAME:
                    self._remove_review_inserts_matching_unlocked(
                        task_proj,
                        insert_ids=[str(task.get("insert_id") or "").strip()],
                        stage_slot_keys=[(task_stage, stem.lower())],
                    )
                self._sync_task_review_to_project_file(task)
                self.save(sync_manifests=False)
        return saved_paths

    # ──────────────────────────────── 空槽扫描 / 大任务聚合 / 审图备注与返修归档
    _STEM_VARIANT_SUFFIX_RE = re.compile(r"(?:[-_](?:\d+|v\d+))$", re.I)
    _REWORK_VARIANT_SUFFIX_RE = re.compile(r"(?:[-_](?:\d+|v\d+|\d{8}_\d{6}(?:_\d+)?))$", re.I)

    @contextmanager
    def batch_dir_cache(self):
        """单次同步扫描/表格刷新周期内复用目录快照，避免对同一目录（尤其是空 `返修/`）重复触发数千次 os.stat。"""
        prev = getattr(self, "_active_batch_dir_snap", None)
        if prev is not None:
            yield prev
            return
        snap: dict[str, tuple] = {}
        self._active_batch_dir_snap = snap
        try:
            yield snap
        finally:
            self._active_batch_dir_snap = None

    def _get_dir_index_cached(self, dir_path: Path) -> tuple[list[tuple[str, str, str]], dict[str, str], dict[str, list[str]], dict[str, list[str]]]:
        """
        按目录 mtime_ns 缓存目录内全部图片及其 O(1) 索引：
        返回 `(entries, by_low, by_stem_main, by_stem_rework)`。
        """
        raw_str = str(dir_path)
        snap = getattr(self, "_active_batch_dir_snap", None)
        if snap is not None and raw_str in snap:
            return snap[raw_str]

        empty = ([], {}, {}, {})
        try:
            st = os.stat(dir_path)
            if not os.path.isdir(dir_path):
                if snap is not None:
                    snap[raw_str] = empty
                return empty
            mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
            dkey = os.path.normcase(os.path.abspath(raw_str))
        except OSError:
            if snap is not None:
                snap[raw_str] = empty
            return empty

        cached = self._dir_img_cache.get(dkey)
        if cached is not None and cached[0] == mtime_ns and len(cached) == 5:
            res = (cached[1], cached[2], cached[3], cached[4])
            if snap is not None:
                snap[raw_str] = res
            return res

        entries: list[tuple[str, str, str]] = []
        by_low: dict[str, str] = {}
        by_stem_main: dict[str, list[str]] = {}
        by_stem_rework: dict[str, list[str]] = {}
        try:
            resolved_dir = str(Path(dir_path).resolve())
            with os.scandir(resolved_dir) as it:
                for de in it:
                    try:
                        if not de.is_file():
                            continue
                    except OSError:
                        continue
                    fname = de.name
                    dot = fname.rfind(".")
                    if dot <= 0:
                        continue
                    ext = fname[dot:].lower()
                    if ext not in _IMAGE_FILE_EXTS:
                        continue
                    stem = fname[:dot]
                    entries.append((stem, fname, os.path.join(resolved_dir, fname)))
            entries.sort(key=lambda x: (keyframe_slot_sort_key(x[0]), variant_file_sort_key(x[1])))
            for stem, _fname, rp in entries:
                rp_low = rp.lower()
                by_low[rp_low] = rp
                s_low = stem.lower()
                by_stem_main.setdefault(s_low, []).append(rp)
                base_main = extract_slot_base_stem(stem).lower()
                if base_main and base_main != s_low:
                    by_stem_main.setdefault(base_main, []).append(rp)
                raw_base = self._STEM_VARIANT_SUFFIX_RE.sub("", s_low)
                if raw_base and raw_base not in (s_low, base_main):
                    by_stem_main.setdefault(raw_base, []).append(rp)
                by_stem_rework.setdefault(s_low, []).append(rp)
                base_rw = self._REWORK_VARIANT_SUFFIX_RE.sub("", s_low)
                if base_rw and base_rw != s_low:
                    by_stem_rework.setdefault(base_rw, []).append(rp)
                    norm_rw = normalize_keyframe_slot_label(base_rw).lower()
                    if norm_rw and norm_rw not in (s_low, base_rw):
                        by_stem_rework.setdefault(norm_rw, []).append(rp)
        except OSError:
            if snap is not None:
                snap[raw_str] = empty
            return empty

        self._dir_img_cache[dkey] = (mtime_ns, entries, by_low, by_stem_main, by_stem_rework)
        if len(self._dir_img_cache) > 512:
            self._dir_img_cache.pop(next(iter(self._dir_img_cache)))
        res = (entries, by_low, by_stem_main, by_stem_rework)
        if snap is not None:
            snap[raw_str] = res
        return res

    def _list_dir_images_cached(self, dir_path: Path) -> list[tuple[str, str, str]]:
        """
        按目录 mtime_ns 缓存某目录内的全部图片 `(stem, name, resolved_path)`。
        目录内任意增删改名都会立即更新 mtime_ns，兼顾零过期风险与 500× 扫描加速。
        """
        return self._get_dir_index_cached(dir_path)[0]

    def _get_stage_slot_stems_cached(self, project_name_low: str, stage_norm: str) -> set[str]:
        """返回指定 `(project_name_low, stage_norm)` 下所有已定义固定占位的精确主干名集合（批扫描期内 O(1) 复用）。"""
        snap = getattr(self, "_active_batch_dir_snap", None)
        cache_key = ("__slot_stems__", project_name_low, stage_norm)
        if snap is not None and cache_key in snap:
            return snap[cache_key]
        stems: set[str] = set()
        for ot in self.tasks:
            opn = sanitize_project_folder_name(ot.get("project_name") or DEFAULT_PROJECT_NAME).lower()
            if opn != project_name_low:
                continue
            if normalize_gpt_stage(ot.get("stage")) != stage_norm:
                continue
            os_lbl = self.get_task_slot_label(ot).lower()
            if os_lbl:
                stems.add(os_lbl)
        if snap is not None:
            snap[cache_key] = stems
        return stems

    def find_task_existing_files(self, task: dict) -> list[str]:
        """检查任务当前在目标目录中实际存在的成品图片（自动排除 `返修/` 与 `已删除/` 子目录，O(1) 命中目录索引缓存）。"""
        found: list[str] = []
        seen: set[str] = set()
        out_dir = self.resolve_task_output_dir(task)
        entries, by_low, by_stem_main, _by_stem_rw = self._get_dir_index_cached(out_dir)

        for raw_p in task.get("saved_files") or []:
            s = str(raw_p or "").strip()
            if not s:
                continue
            low_s = s.lower()
            cached_rp = by_low.get(low_s)
            if cached_rp is not None:
                if low_s not in seen:
                    seen.add(low_s)
                    found.append(cached_rp)
                continue
            p = Path(s)
            if p.parent.name not in (REWORK_ARCHIVE_DIRNAME, DELETED_ARCHIVE_DIRNAME) and p.is_file():
                rp = str(p.resolve())
                low = rp.lower()
                if low not in seen:
                    seen.add(low)
                    found.append(rp)

        if by_stem_main:
            stem = self.get_task_slot_label(task)
            if stem:
                stem_low = stem.lower()
                cands = by_stem_main.get(stem_low) or ()
                if cands:
                    # 仅当候选文件名主干 != 当前占位主干（例如 `S1_Room_2.png` 命中 `S1_Room`）时才检查兄弟占位，避免 O(N^2)！
                    stage_stems: set[str] | None = None
                    for rp in cands:
                        low = rp.lower()
                        if low in seen:
                            continue
                        f_stem_low = Path(rp).stem.lower()
                        if f_stem_low != stem_low:
                            if stage_stems is None:
                                cur_pn = sanitize_project_folder_name(task.get("project_name") or DEFAULT_PROJECT_NAME).lower()
                                cur_st = normalize_gpt_stage(task.get("stage"))
                                stage_stems = self._get_stage_slot_stems_cached(cur_pn, cur_st)
                            if f_stem_low in stage_stems:
                                continue
                        seen.add(low)
                        found.append(rp)
        if len(found) > 1:
            found.sort(key=variant_file_sort_key)
        return found

    def scan_stage_disk_images(self, project_name: str, stage: str) -> list[str]:
        """扫描指定大任务与阶段目录（如 `02_资产库_Batch1`）下的所有成品图片（不递归 `返修/`）。"""
        stage_dir = self.get_stage_dir(project_name, stage)
        return [rp for _fstem, _fname, rp in self._list_dir_images_cached(stage_dir)]

    def find_stem_rework_archives(self, stage_dir: Path, stem: str) -> list[str]:
        """查找同级 `返修/` 子目录中属于该文件名主干的旧版归档图片（O(1) 哈希索引查找）。"""
        clean_stem = str(stem or "").strip()
        if not clean_stem:
            return []
        rework_dir = Path(stage_dir) / REWORK_ARCHIVE_DIRNAME
        _entries, _by_low, _by_main, by_stem_rw = self._get_dir_index_cached(rework_dir)
        if not by_stem_rw:
            return []
        return list(by_stem_rw.get(clean_stem.lower()) or ())

    def is_task_rework_regenerated(self, task: dict, existing_files: list[str] | None = None) -> tuple[bool, int]:
        """判断任务当前磁盘图是否为「返修后重新生成、待验收的新图」，返回 (是否新图, 返修次数/归档数)。"""
        existing = existing_files if existing_files is not None else self.find_task_existing_files(task)
        out_dir = self.resolve_task_output_dir(task)
        stem = sanitize_gpt_filename_stem(task.get("output_filename") or task.get("name") or task.get("id") or "")
        archive_cnt = len(self.find_stem_rework_archives(out_dir, stem)) if stem else 0
        rw_cnt = max(int(task.get("rework_count") or 0), archive_cnt)
        if not existing:
            return (False, rw_cnt)

        rstat = normalize_review_status(task.get("review_status") or "pending")
        if rstat == "approved":
            v_mtime = float(task.get("rework_verified_mtime") or 0.0)
            if v_mtime > 0 and rw_cnt > 0:
                cur_mtime = 0.0
                for fp in existing:
                    mt = self._file_mtime_cache.get(fp)
                    if mt is None:
                        try:
                            mt = os.stat(fp).st_mtime
                            self._file_mtime_cache[fp] = mt
                        except OSError:
                            mt = 0.0
                    if mt > cur_mtime:
                        cur_mtime = mt
                if cur_mtime > v_mtime + 1.0:
                    return (True, rw_cnt)
            return (False, rw_cnt)

        if bool(task.get("rework_review_pending")):
            return (True, max(1, rw_cnt))
        if archive_cnt > 0:
            return (True, archive_cnt)
        return (False, rw_cnt)

    def is_disk_image_rework_regenerated(
        self,
        project_name: str,
        stage: str,
        image_path: str,
        notes_items: dict | None = None,
    ) -> tuple[bool, int]:
        """判断纯磁盘图片是否同目录 `返修/` 中存在旧图（即返修重刷后的新图），未标记通过前保持提示。"""
        img_p = Path(str(image_path))
        if not img_p.is_file():
            return (False, 0)
        archive_cnt = len(self.find_stem_rework_archives(img_p.parent, img_p.stem))
        items = notes_items if notes_items is not None else (self.load_project_review_notes(project_name).get("items") or {})
        rec = items.get(f"disk::{normalize_gpt_stage(stage)}::{img_p.name}") or {}
        rw_cnt = max(archive_cnt, int(rec.get("rework_count") or 0))
        if rw_cnt == 0 and not rec.get("rework_review_pending"):
            return (False, 0)

        rstat = normalize_review_status(rec.get("review_status") or "pending")
        if rstat == "approved":
            v_mtime = float(rec.get("verified_mtime") or 0.0)
            try:
                cur_mtime = img_p.stat().st_mtime
            except OSError:
                cur_mtime = 0.0
            if v_mtime > 0 and cur_mtime > v_mtime + 1.0:
                return (True, max(1, rw_cnt))
            return (False, rw_cnt)
        return (True, max(1, rw_cnt))

    def sync_disk_slots(self, project_name: str = "") -> int:
        """
        双向同步固定占位与磁盘实际状态：
        1) 从项目 `gpt_slots_manifest.json` 补全缺失的固定占位（防占位丢失）；
        2) 磁盘缺图但状态为 success -> 自动重置为 pending 空缺待生成；
        3) 磁盘已有成品图但状态滞留 pending/failed -> 自动对齐为 success（多图清晰提示重复完成）。
        """
        proj_filter = sanitize_project_folder_name(project_name) if project_name else ""
        changed = 0
        with self._lock, self.batch_dir_cache():
            changed += self._hydrate_slots_from_project_manifests(proj_filter)
            changed += self._sync_insert_slots_unlocked(proj_filter, persist_if_changed=False)
            for t in self.tasks:
                if proj_filter and (t.get("project_name") or DEFAULT_PROJECT_NAME) != proj_filter:
                    continue
                existing = self.find_task_existing_files(t)
                prev_saved = list(t.get("saved_files") or [])
                if existing != prev_saved:
                    t["saved_files"] = existing
                    changed += 1
                st = str(t.get("status") or "pending")
                if st == "success" and not existing:
                    t["status"] = "pending"
                    t["image_hashes"] = []
                    t["message"] = "原文件已移入返修或不存在（空占位待重生成）"
                    t["updated_at"] = self._now_str()
                    changed += 1
                elif st in ("pending", "failed") and existing:
                    t["status"] = "success"
                    if len(existing) >= 2:
                        t["message"] = f"⚠️ 重复完成：磁盘现有 {len(existing)} 张图（可右键只留主图）"
                    else:
                        t["message"] = "已检测到磁盘成品图（1 张）"
                    t["updated_at"] = self._now_str()
                    changed += 1
            if changed:
                self.save(manifest_projects=[proj_filter] if proj_filter else None)
        return changed

    def get_stage_slot_audit(self, project_name: str, stage: str) -> dict:
        """
        单阶段固定占位权威体检报告（绿幕资产 & 剧情关键帧统一口径）：
        清晰区分：总固定占位、单图已完成、重复多图完成、执行中、缺图未完成、失败、清单外多余散图。
        """
        clean_proj = sanitize_project_folder_name(project_name) or DEFAULT_PROJECT_NAME
        st = normalize_gpt_stage(stage)
        with self._lock, self.batch_dir_cache():
            stage_tasks = [
                t for t in self.tasks
                if (t.get("project_name") or DEFAULT_PROJECT_NAME) == clean_proj
                and normalize_gpt_stage(t.get("stage")) == st
            ]
            if st == GPT_STAGE_KEYFRAMES:
                stage_tasks.sort(key=lambda t: keyframe_slot_sort_key(self.get_task_slot_label(t)))
            else:
                stage_tasks.sort(key=lambda t: (int(t.get("slot_order") or 999999), str(t.get("created_at") or ""), str(t.get("id") or "")))

            seen_paths: set[str] = set()
            completed_single = 0
            completed_duplicate = 0
            running = 0
            failed = 0
            pending_missing = 0
            empty_prompt_slots = 0
            duplicate_slots: list[dict] = []
            missing_slots: list[dict] = []

            for idx, t in enumerate(stage_tasks, start=1):
                existing = self.find_task_existing_files(t)
                for fp in existing:
                    seen_paths.add(str(fp).lower())
                slot_lbl = self.get_task_slot_label(t)
                t_status = str(t.get("status") or "pending")
                if t_status == "running":
                    running += 1
                elif len(existing) >= 2:
                    completed_duplicate += 1
                    duplicate_slots.append({
                        "slot_no": idx,
                        "task_id": t["id"],
                        "slot_label": slot_lbl,
                        "name": t.get("name") or slot_lbl,
                        "count": len(existing),
                        "files": existing,
                    })
                elif len(existing) == 1:
                    completed_single += 1
                elif t_status == "success" and clean_proj == DEFAULT_PROJECT_NAME and not str(self.projects_root_dir or "").strip():
                    completed_single += 1
                else:
                    is_empty_prompt = self.is_empty_prompt_slot(t)
                    if t_status == "failed":
                        failed += 1
                    else:
                        pending_missing += 1
                        if is_empty_prompt:
                            empty_prompt_slots += 1
                    missing_slots.append({
                        "slot_no": idx,
                        "task_id": t["id"],
                        "slot_label": slot_lbl,
                        "name": t.get("name") or slot_lbl,
                        "status": "failed" if t_status == "failed" else "pending",
                        "is_empty_prompt": is_empty_prompt,
                        "message": t.get("message") or "",
                    })

            orphan_disk_files: list[str] = []
            if clean_proj != DEFAULT_PROJECT_NAME:
                for fp in self.scan_stage_disk_images(clean_proj, st):
                    if str(fp).lower() not in seen_paths:
                        orphan_disk_files.append(fp)

            return {
                "project_name": clean_proj,
                "stage": st,
                "total_slots": len(stage_tasks),
                "completed_single": completed_single,
                "completed_duplicate": completed_duplicate,
                "completed_total": completed_single + completed_duplicate,
                "running": running,
                "pending_missing": pending_missing,
                "pending_ready": max(0, pending_missing - empty_prompt_slots),
                "empty_prompt_slots": empty_prompt_slots,
                "failed": failed,
                "incomplete_total": pending_missing + failed,
                "orphan_disk_count": len(orphan_disk_files),
                "orphan_disk_files": orphan_disk_files,
                "duplicate_slots": duplicate_slots,
                "missing_slots": missing_slots,
            }

    def keep_primary_image_for_task(self, task_id: str) -> dict:
        """一键去重：对于产出 2+ 张重复图的固定占位，只保留主图，其余重复副本安全移入 `已删除/`（支持撤销）。"""
        with self._lock:
            task = self.get_task(task_id)
            if task is None:
                return {"ok": False, "error": f"未找到任务: {task_id}"}
            existing = self.find_task_existing_files(task)
            if len(existing) <= 1:
                return {"ok": True, "removed_count": 0, "kept_path": existing[0] if existing else ""}
            return self.keep_only_review_image(
                task.get("project_name") or DEFAULT_PROJECT_NAME,
                normalize_gpt_stage(task.get("stage")),
                existing[0],
                task_id=task["id"],
                all_paths=existing,
                name=self.get_task_slot_label(task),
            )

    def _review_notes_path(self, project_name: str) -> Path | None:
        clean = sanitize_project_folder_name(project_name)
        if not clean or clean == DEFAULT_PROJECT_NAME:
            return None
        return self.get_project_dir(clean) / REVIEW_NOTES_FILENAME

    def _invalidate_dir_cache(self, dir_path: Path | str | None) -> None:
        if not dir_path:
            return
        try:
            dkey = os.path.normcase(os.path.abspath(str(dir_path)))
            self._dir_img_cache.pop(dkey, None)
            prefix = dkey.rstrip("\\/") + os.sep
            stale_m = [k for k in self._file_mtime_cache if os.path.normcase(k).startswith(prefix)]
            for k in stale_m:
                self._file_mtime_cache.pop(k, None)
        except OSError:
            pass

    def load_project_review_notes(self, project_name: str) -> dict:
        p = self._review_notes_path(project_name)
        clean_pn = sanitize_project_folder_name(project_name)
        empty = {
            "version": 1,
            "project_name": clean_pn,
            "project_note": "",
            "project_note_updated_at": "",
            "items": {},
            "inserts": [],
            "deleted": [],
        }
        if p is None:
            return empty
        try:
            st = os.stat(p)
            mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
            fsize = int(st.st_size)
            ckey = os.path.normcase(os.path.abspath(str(p)))
        except OSError:
            return empty
        cached = self._review_notes_cache.get(ckey)
        if cached is not None and cached[0] == mtime_ns and cached[1] == fsize:
            raw = cached[2]
            return {
                "version": 1,
                "project_name": raw["project_name"],
                "project_note": str(raw.get("project_note") or ""),
                "project_note_updated_at": str(raw.get("project_note_updated_at") or ""),
                "items": {k: dict(v) for k, v in raw["items"].items()},
                "inserts": [dict(x) for x in raw.get("inserts") or []],
                "deleted": [dict(x) for x in raw.get("deleted") or []],
            }
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return empty
        if not isinstance(data, dict):
            return empty
        items = data.get("items") if isinstance(data.get("items"), dict) else {}
        inserts = [dict(x) for x in (data.get("inserts") or []) if isinstance(x, dict)]
        deleted = [dict(x) for x in (data.get("deleted") or []) if isinstance(x, dict)]
        project_note = str(data.get("project_note") or "").strip()
        project_note_updated_at = str(data.get("project_note_updated_at") or "").strip() if project_note else ""
        parsed = {
            "version": 1,
            "project_name": str(data.get("project_name") or clean_pn),
            "project_note": project_note,
            "project_note_updated_at": project_note_updated_at,
            "items": {str(k): dict(v) for k, v in items.items() if isinstance(v, dict)},
            "inserts": inserts,
            "deleted": deleted,
        }
        self._review_notes_cache[ckey] = (mtime_ns, fsize, parsed)
        return {
            "version": 1,
            "project_name": parsed["project_name"],
            "project_note": parsed["project_note"],
            "project_note_updated_at": parsed["project_note_updated_at"],
            "items": {k: dict(v) for k, v in parsed["items"].items()},
            "inserts": [dict(x) for x in parsed["inserts"]],
            "deleted": [dict(x) for x in parsed["deleted"]],
        }

    def save_project_review_notes(self, project_name: str, data: dict) -> Path | None:
        p = self._review_notes_path(project_name)
        if p is None:
            return None
        clean = sanitize_project_folder_name(project_name)
        items = {str(k): dict(v) for k, v in (data.get("items") or {}).items() if isinstance(v, dict)}
        inserts = [dict(x) for x in (data.get("inserts") or []) if isinstance(x, dict)]
        deleted = [dict(x) for x in (data.get("deleted") or []) if isinstance(x, dict)]
        project_note = str(data.get("project_note") or "").strip()
        project_note_updated_at = str(data.get("project_note_updated_at") or "").strip() if project_note else ""
        payload = {
            "version": 1,
            "project_name": clean,
            "updated_at": self._now_str(),
            "project_note": project_note,
            "project_note_updated_at": project_note_updated_at,
            "items": items,
            "inserts": inserts,
            "deleted": deleted,
        }
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
        try:
            st = os.stat(p)
            mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
            fsize = int(st.st_size)
            ckey = os.path.normcase(os.path.abspath(str(p)))
            self._review_notes_cache[ckey] = (
                mtime_ns,
                fsize,
                {
                    "version": 1,
                    "project_name": clean,
                    "project_note": project_note,
                    "project_note_updated_at": project_note_updated_at,
                    "items": {k: dict(v) for k, v in items.items()},
                    "inserts": [dict(x) for x in inserts],
                    "deleted": [dict(x) for x in deleted],
                },
            )
        except OSError:
            pass
        return p

    def get_project_review_note(self, project_name: str) -> str:
        """读取指定大任务的整体修改总备注（存于大任务目录 `gpt_review_notes.json` 的 `project_note` 字段）。"""
        clean_proj = sanitize_project_folder_name(project_name)
        if not clean_proj or clean_proj == DEFAULT_PROJECT_NAME:
            return ""
        return str(self.load_project_review_notes(clean_proj).get("project_note") or "").strip()

    def set_project_review_note(self, project_name: str, note: str) -> dict:
        """保存或清空指定大任务的整体修改总备注（支持整体剧情、风格或跨多帧统一调整）。"""
        clean_proj = sanitize_project_folder_name(project_name)
        if not clean_proj or clean_proj == DEFAULT_PROJECT_NAME:
            raise ValueError("请先选中具体大任务再填写总备注。")
        clean_note = str(note or "").strip()
        with self._lock:
            data = self.load_project_review_notes(clean_proj)
            updated_at = self._now_str() if clean_note else ""
            data["project_note"] = clean_note
            data["project_note_updated_at"] = updated_at
            self.save_project_review_notes(clean_proj, data)
            return {
                "project_name": clean_proj,
                "project_note": clean_note,
                "updated_at": updated_at,
                "has_project_note": bool(clean_note),
            }

    def _sync_task_review_to_project_file(self, task: dict) -> None:
        pn = str(task.get("project_name") or "").strip()
        if not pn or pn == DEFAULT_PROJECT_NAME:
            return
        p = self._review_notes_path(pn)
        if p is None:
            return
        rw_cnt = int(task.get("rework_count") or 0)
        rw_pending = bool(task.get("rework_review_pending", False))
        st = normalize_review_status(task.get("review_status") or "pending")
        note = str(task.get("review_note") or "").strip()
        # 仅当项目文件夹已存在或确实有审核/返修内容时才写入，避免污染不存在的临时目录
        if not p.parent.is_dir() and st == "pending" and not note and rw_cnt == 0 and not rw_pending:
            return
        data = self.load_project_review_notes(pn)
        key = f"task::{task['id']}"
        if st == "pending" and not note and rw_cnt == 0 and not rw_pending:
            if key in data["items"]:
                del data["items"][key]
                self.save_project_review_notes(pn, data)
            return
        existing_files = self.find_task_existing_files(task)
        data["items"][key] = {
            "kind": "task",
            "task_id": task["id"],
            "stage": normalize_gpt_stage(task.get("stage") or GPT_STAGE_ASSETS),
            "name": task.get("name") or task["id"],
            "review_status": st,
            "review_note": note,
            "rework_count": rw_cnt,
            "rework_review_pending": rw_pending,
            "last_rework_note": str(task.get("last_rework_note") or "").strip(),
            "rework_regenerated_at": str(task.get("rework_regenerated_at") or "").strip(),
            "rework_verified_mtime": float(task.get("rework_verified_mtime") or 0.0),
            "image_path": existing_files[0] if existing_files else "",
            "updated_at": self._now_str(),
        }
        self.save_project_review_notes(pn, data)

    def _hydrate_review_notes_from_projects(self) -> None:
        proj_names = {t.get("project_name") for t in self.tasks if t.get("project_name") and t.get("project_name") != DEFAULT_PROJECT_NAME}
        for pn in proj_names:
            data = self.load_project_review_notes(pn)
            items = data.get("items") or {}
            for t in self.tasks:
                if t.get("project_name") != pn:
                    continue
                rec = items.get(f"task::{t['id']}")
                if not isinstance(rec, dict):
                    continue
                if not t.get("review_note") and str(rec.get("review_note") or "").strip():
                    t["review_note"] = str(rec["review_note"]).strip()
                if t.get("review_status") == "pending" and rec.get("review_status") in ("approved", "rework"):
                    t["review_status"] = rec["review_status"]
                if not int(t.get("rework_count") or 0) and int(rec.get("rework_count") or 0) > 0:
                    t["rework_count"] = int(rec["rework_count"])
                if not t.get("rework_review_pending") and rec.get("rework_review_pending"):
                    t["rework_review_pending"] = True
                if not t.get("last_rework_note") and str(rec.get("last_rework_note") or "").strip():
                    t["last_rework_note"] = str(rec["last_rework_note"]).strip()
                if not t.get("rework_regenerated_at") and str(rec.get("rework_regenerated_at") or "").strip():
                    t["rework_regenerated_at"] = str(rec["rework_regenerated_at"]).strip()
                if not float(t.get("rework_verified_mtime") or 0.0) and float(rec.get("rework_verified_mtime") or 0.0) > 0:
                    t["rework_verified_mtime"] = float(rec["rework_verified_mtime"])

    def set_task_review(
        self,
        task_id: str,
        *,
        review_status: str | None = None,
        review_note: str | None = None,
    ) -> dict | None:
        with self._lock:
            task = self.get_task(task_id)
            if task is None:
                return None
            if review_status is not None:
                task["review_status"] = normalize_review_status(review_status)
            if review_note is not None:
                note = str(review_note).strip()
                task["review_note"] = note
                if note and review_status is None:
                    task["review_status"] = "rework"
            if task.get("review_status") == "approved":
                task["rework_review_pending"] = False
                existing = self.find_task_existing_files(task)
                try:
                    task["rework_verified_mtime"] = max(
                        (Path(fp).stat().st_mtime for fp in existing if Path(fp).is_file()),
                        default=0.0,
                    )
                except OSError:
                    task["rework_verified_mtime"] = 0.0
            task["updated_at"] = self._now_str()
            self._sync_task_review_to_project_file(task)
            t_proj = str(task.get("project_name") or "").strip()
            self.save(
                sync_manifests=False,
                manifest_projects=[t_proj] if (t_proj and t_proj != DEFAULT_PROJECT_NAME) else None,
            )
            return dict(task)

    def set_disk_image_review(
        self,
        project_name: str,
        stage: str,
        image_path: str,
        *,
        review_status: str | None = None,
        review_note: str | None = None,
    ) -> dict:
        clean_proj = sanitize_project_folder_name(project_name)
        st = normalize_gpt_stage(stage)
        img_p = Path(str(image_path))
        key = f"disk::{st}::{img_p.name}"
        with self._lock:
            data = self.load_project_review_notes(clean_proj)
            prev = dict(data["items"].get(key) or {})
            new_status = normalize_review_status(review_status) if review_status is not None else str(prev.get("review_status") or "pending")
            new_note = str(review_note).strip() if review_note is not None else str(prev.get("review_note") or "").strip()
            if new_note and review_status is None and new_status == "pending":
                new_status = "rework"
            archive_cnt = len(self.find_stem_rework_archives(img_p.parent, img_p.stem))
            rw_cnt = max(int(prev.get("rework_count") or 0), archive_cnt)
            rw_pending = bool(prev.get("rework_review_pending", False))
            verified_mtime = float(prev.get("verified_mtime") or 0.0)
            if new_status == "approved":
                rw_pending = False
                try:
                    verified_mtime = img_p.stat().st_mtime if img_p.is_file() else 0.0
                except OSError:
                    verified_mtime = 0.0
            if new_status == "pending" and not new_note and rw_cnt == 0 and not rw_pending:
                data["items"].pop(key, None)
            else:
                data["items"][key] = {
                    "kind": "disk",
                    "task_id": "",
                    "stage": st,
                    "name": img_p.stem,
                    "review_status": new_status,
                    "review_note": new_note,
                    "rework_count": rw_cnt,
                    "rework_review_pending": rw_pending,
                    "verified_mtime": verified_mtime,
                    "image_path": str(img_p),
                    "updated_at": self._now_str(),
                }
            self.save_project_review_notes(clean_proj, data)
            return dict(data["items"].get(key) or {"kind": "disk", "name": img_p.stem, "review_status": "pending", "review_note": ""})

    @staticmethod
    def _archive_file_to_rework(src_path: Path, archive_subdir: str = REWORK_ARCHIVE_DIRNAME) -> Path | None:
        if not src_path.is_file():
            return None
        safe_subdir = sanitize_project_folder_name(archive_subdir, default=REWORK_ARCHIVE_DIRNAME) or REWORK_ARCHIVE_DIRNAME
        parent_resolved = src_path.parent.resolve()
        rework_dir = (parent_resolved / safe_subdir).resolve()
        if not rework_dir.is_relative_to(parent_resolved):
            raise ValueError(f"非法归档子目录名 (目录穿越): {archive_subdir}")
        rework_dir.mkdir(parents=True, exist_ok=True)
        dest = rework_dir / src_path.name
        if dest.exists():
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            cand = rework_dir / f"{src_path.stem}_{ts}{src_path.suffix}"
            idx = 2
            while cand.exists():
                cand = rework_dir / f"{src_path.stem}_{ts}_{idx}{src_path.suffix}"
                idx += 1
            dest = cand
        shutil.move(str(src_path), str(dest))
        return dest.resolve()

    def rework_task(
        self,
        task_id_or_name: str,
        *,
        prompt: str | None = None,
        image_paths: list[str] | None = None,
        size: str | None = None,
        archive_subdir: str = REWORK_ARCHIVE_DIRNAME,
        clear_review_note: bool = True,
    ) -> dict:
        """非破坏式返修：旧图移入同目录 `返修/` 文件夹腾空槽位 → 更新新提示词/参考图 → 重置为 pending。"""
        with self._file_lock():
            self._reload_if_changed_unlocked()
            task = self.get_task(task_id_or_name)
            if task is None:
                raise ValueError(f"未找到 GPT 生图任务: {task_id_or_name}")

            existing_files = self.find_task_existing_files(task)
            archived_files: list[str] = []
            for fp in existing_files:
                moved = self._archive_file_to_rework(Path(fp), archive_subdir=archive_subdir)
                if moved is not None:
                    archived_files.append(str(moved))

            if prompt is not None:
                clean_p = str(prompt).strip()
                if not clean_p:
                    raise ValueError(f"任务「{task['name']}」的新描述词不能为空")
                task["prompt"] = clean_p
            if image_paths is not None:
                task["images"] = split_image_entries(image_paths)
            if size is not None:
                task["size"] = str(size).strip()

            prev_note = str(task.get("review_note") or "").strip()
            if prev_note:
                task["last_rework_note"] = prev_note
            if clear_review_note:
                task["review_note"] = ""
            task["rework_count"] = int(task.get("rework_count") or 0) + 1
            task["rework_review_pending"] = False
            task["reworked_at"] = self._now_str()
            task["rework_verified_mtime"] = 0.0
            task["review_status"] = "pending"
            task["saved_files"] = []
            task["status"] = "pending"
            task["message"] = f"已移入返修({len(archived_files)}图)并重置为待生成" if archived_files else "已重置为待生成（空槽待重刷）"
            task["updated_at"] = self._now_str()
            self._sync_task_review_to_project_file(task)
            t_proj = str(task.get("project_name") or "").strip()
            self.save(
                sync_manifests=bool(t_proj and t_proj != DEFAULT_PROJECT_NAME),
                manifest_projects=[t_proj] if (t_proj and t_proj != DEFAULT_PROJECT_NAME) else None,
            )
            return {
                "task": dict(task),
                "archived_files": archived_files,
            }

    def rework_tasks(self, items: list[dict]) -> dict:
        results: list[dict] = []
        total_archived = 0
        for item in items or []:
            if not isinstance(item, dict):
                raise ValueError("rework items 每项必须为对象")
            tid = str(item.get("task_id") or item.get("id") or "").strip()
            pname = str(item.get("project_name") or "").strip()
            stage_raw = str(item.get("stage") or "").strip()
            tname = str(item.get("name") or "").strip()
            img_path = str(item.get("image_path") or "").strip()

            if not tid and tname:
                # Try finding task by name (+ optional project_name / stage)
                with self._lock:
                    cand_tasks = [t for t in self.tasks if t.get("name") == tname]
                    if pname:
                        cp = sanitize_project_folder_name(pname)
                        cand_tasks = [t for t in cand_tasks if (t.get("project_name") or DEFAULT_PROJECT_NAME) == cp]
                    if stage_raw:
                        cs = normalize_gpt_stage(stage_raw)
                        cand_tasks = [t for t in cand_tasks if normalize_gpt_stage(t.get("stage")) == cs]
                    if cand_tasks:
                        tid = cand_tasks[0]["id"]

            if tid:
                r = self.rework_task(
                    tid,
                    prompt=item.get("prompt"),
                    image_paths=item.get("image_paths") if "image_paths" in item else item.get("images"),
                    size=item.get("size"),
                    archive_subdir=str(item.get("archive_subdir") or REWORK_ARCHIVE_DIRNAME),
                    clear_review_note=bool(item.get("clear_review_note", True)),
                )
                total_archived += len(r["archived_files"])
                results.append(r)
            elif img_path and pname:
                dr = self.rework_disk_image(
                    pname,
                    stage_raw or GPT_STAGE_ASSETS,
                    img_path,
                    archive_subdir=str(item.get("archive_subdir") or REWORK_ARCHIVE_DIRNAME),
                    clear_review_note=bool(item.get("clear_review_note", True)),
                )
                if dr.get("archived_file"):
                    total_archived += 1
                results.append({"disk": dr, "archived_files": [dr["archived_file"]] if dr.get("archived_file") else []})
            else:
                raise ValueError("每项返修条目必须提供 task_id（或 name，或 project_name + image_path）")
        return {
            "ok": True,
            "reworked_count": len(results),
            "archived_count": total_archived,
            "results": results,
        }

    def rework_disk_image(
        self,
        project_name: str,
        stage: str,
        image_path: str,
        *,
        archive_subdir: str = REWORK_ARCHIVE_DIRNAME,
        clear_review_note: bool = True,
    ) -> dict:
        clean_proj = sanitize_project_folder_name(project_name)
        st = normalize_gpt_stage(stage)
        raw_img = str(image_path or "").strip()
        if not raw_img or "\x00" in raw_img or raw_img.startswith(("\\\\", "//")):
            raise ValueError("安全拦截：图片路径格式非法")
        src = Path(raw_img)
        if src.suffix.lower() not in _IMAGE_FILE_EXTS:
            raise ValueError(f"仅支持归档图片文件: {src.name}")
        if src.is_symlink():
            raise ValueError("安全拦截：禁止归档符号链接文件")
        allowed_root = (
            self.get_stage_dir(clean_proj, st).resolve()
            if (not clean_proj or clean_proj == DEFAULT_PROJECT_NAME)
            else self.get_project_dir(clean_proj).resolve()
        )
        src_resolved = src.resolve()
        if not src_resolved.is_relative_to(allowed_root):
            raise ValueError("安全拦截：目标图片不在对应 GPT 大任务目录内，已拒绝归档")
        moved = self._archive_file_to_rework(src_resolved, archive_subdir=archive_subdir)
        self._invalidate_dir_cache(src_resolved.parent)
        data = self.load_project_review_notes(clean_proj)
        key = f"disk::{st}::{src_resolved.name}"
        if clear_review_note:
            data["items"].pop(key, None)
            self.save_project_review_notes(clean_proj, data)
        return {"archived_file": str(moved) if moved else "", "project_name": clean_proj, "stage": st}

    # ──────────────────────────────── 看图安全删图（移入 已删除/ + 支持撤销）、删占位、多图择一与卡间补插新占位
    def delete_review_image(
        self,
        project_name: str,
        stage: str,
        image_path: str = "",
        *,
        task_id: str = "",
        name: str = "",
        remove_empty_task: bool = False,
    ) -> dict:
        """
        看图阶段安全删除单张图片（移入同级 `已删除/` 文件夹，支持一键撤销）：
        - 若占位原本产出 2+ 张图、删其中 1 张：只移除该文件路径，占位继续保留剩余好图与 success 状态；
        - 若删掉的是该占位的最后 1 张图：
          * `remove_empty_task=False`（默认）：**保留该占位格并置为 pending 空缺状态**（缺图一目了然，方便重新生成或重刷串图）；
          * `remove_empty_task=True`：连同任务一并移除（等同删除占位）。
        """
        clean_proj = sanitize_project_folder_name(project_name) or DEFAULT_PROJECT_NAME
        st = normalize_gpt_stage(stage)
        tid = str(task_id or "").strip()
        img_str = str(image_path or "").strip()
        src_p = Path(img_str) if img_str else None
        archived_str = ""
        orig_resolved = ""

        with self._lock:
            if src_p is not None and src_p.is_file():
                orig_resolved = str(src_p.resolve())
                moved = self._archive_file_to_rework(src_p, archive_subdir=DELETED_ARCHIVE_DIRNAME)
                if moved is not None:
                    archived_str = str(moved)
                self._invalidate_dir_cache(src_p.parent)
                self._invalidate_dir_cache(src_p.parent / DELETED_ARCHIVE_DIRNAME)

            task_removed = False
            task_snapshot = None
            task_index = -1
            prev_saved_files: list[str] = []
            prev_task_message = ""
            prev_task_status = ""
            remaining_files: list[str] = []
            clean_name = str(name or (src_p.stem if src_p is not None else "") or tid).strip()

            if tid:
                for idx, t in enumerate(self.tasks):
                    if t.get("id") == tid:
                        task_index = idx
                        task_snapshot = copy.deepcopy(t)
                        prev_saved_files = list(t.get("saved_files") or [])
                        prev_task_message = str(t.get("message") or "")
                        prev_task_status = str(t.get("status") or "pending")
                        clean_name = str(name or self.get_task_slot_label(t) or t.get("name") or clean_name).strip()
                        out_dir = self.resolve_task_output_dir(t)
                        self._invalidate_dir_cache(out_dir)
                        del_low = orig_resolved.lower() if orig_resolved else (img_str.lower() if img_str else "")
                        filtered_saved = [
                            fp for fp in prev_saved_files
                            if str(fp).strip().lower() != del_low
                            and (not Path(str(fp)).exists() or str(Path(str(fp)).resolve()).lower() != del_low)
                        ]
                        t["saved_files"] = filtered_saved
                        remaining_files = self.find_task_existing_files(t)
                        if remaining_files:
                            t["saved_files"] = remaining_files
                            t["status"] = "success"
                            t["message"] = f"已保留 {len(remaining_files)} 张成品图（已删多余图）"
                            t["updated_at"] = self._now_str()
                        elif remove_empty_task:
                            self.tasks.pop(idx)
                            self._tasks_by_id.pop(tid, None)
                            task_removed = True
                        else:
                            t["saved_files"] = []
                            t["status"] = "pending"
                            t["message"] = "原图已删除（空占位待重生成）"
                            t["updated_at"] = self._now_str()
                        self.save(
                            sync_manifests=bool(clean_proj and clean_proj != DEFAULT_PROJECT_NAME),
                            manifest_projects=[clean_proj] if (clean_proj and clean_proj != DEFAULT_PROJECT_NAME) else None,
                        )
                        break

            prev_note_key = ""
            prev_note_item = None
            delete_id = ""
            was_duplicate_variant = bool(tid and not task_removed and remaining_files)
            slot_kept_empty = bool(tid and not task_removed and not remaining_files)

            if clean_proj != DEFAULT_PROJECT_NAME:
                data = self.load_project_review_notes(clean_proj)
                notes_changed = False
                if tid and task_removed:
                    k_task = f"task::{tid}"
                    if k_task in data["items"]:
                        prev_note_key = k_task
                        prev_note_item = copy.deepcopy(data["items"].pop(k_task))
                        notes_changed = True
                elif not tid and src_p is not None:
                    k_disk = f"disk::{st}::{src_p.name}"
                    if k_disk in data["items"]:
                        prev_note_key = k_disk
                        prev_note_item = copy.deepcopy(data["items"].pop(k_disk))
                        notes_changed = True

                delete_id = f"del_{uuid.uuid4().hex[:8]}"
                data.setdefault("deleted", []).append({
                    "delete_id": delete_id,
                    "stage": st,
                    "task_id": tid,
                    "name": clean_name,
                    "original_path": orig_resolved or img_str,
                    "archived_path": archived_str,
                    "was_duplicate_variant": was_duplicate_variant,
                    "slot_kept_empty": slot_kept_empty,
                    "slot_removed": task_removed or (not tid),
                    "deleted_at": self._now_str(),
                })
                notes_changed = True
                if notes_changed:
                    self.save_project_review_notes(clean_proj, data)

            return {
                "ok": True,
                "project_name": clean_proj,
                "stage": st,
                "task_id": tid,
                "name": clean_name,
                "original_path": orig_resolved or img_str,
                "archived_path": archived_str,
                "task_removed": task_removed,
                "slot_kept_empty": slot_kept_empty,
                "was_duplicate_variant": was_duplicate_variant,
                "remaining_files": remaining_files,
                "undo_token": {
                    "kind": "delete_image",
                    "project_name": clean_proj,
                    "stage": st,
                    "task_id": tid,
                    "name": clean_name,
                    "original_path": orig_resolved or img_str,
                    "archived_path": archived_str,
                    "task_removed": task_removed,
                    "task_snapshot": task_snapshot,
                    "task_index": task_index,
                    "prev_saved_files": prev_saved_files,
                    "prev_task_message": prev_task_message,
                    "prev_task_status": prev_task_status,
                    "prev_note_key": prev_note_key,
                    "prev_note_item": prev_note_item,
                    "delete_id": delete_id,
                },
            }

    def delete_review_slot(
        self,
        project_name: str,
        stage: str,
        *,
        task_id: str = "",
        image_paths: list[str] | None = None,
        name: str = "",
        insert_id: str = "",
    ) -> dict:
        """
        直接删除整个占位（移除该图片任务或补插槽位）：
        - 若占位内仍有 1 张或多张图片，全部安全移入同级 `已删除/` 文件夹；
        - 返回完整 undo_token，可一键无损恢复占位与全部图片。
        """
        clean_proj = sanitize_project_folder_name(project_name) or DEFAULT_PROJECT_NAME
        st = normalize_gpt_stage(stage)
        iid = str(insert_id or "").strip()
        if iid:
            removed_ins = self.delete_review_insert_slot(clean_proj, iid)
            return {
                "ok": bool(removed_ins),
                "project_name": clean_proj,
                "stage": st,
                "slot_removed": bool(removed_ins),
                "moved_files": [],
                "undo_token": {"kind": "delete_insert", **removed_ins} if removed_ins else None,
            }

        tid = str(task_id or "").strip()
        clean_name = str(name or tid).strip()
        moved_pairs: list[dict] = []
        task_snapshot = None
        task_index = -1
        task_removed = False
        prev_notes: dict[str, dict] = {}
        delete_id = f"del_{uuid.uuid4().hex[:8]}"

        with self._lock:
            target_paths: list[str] = []
            seen_low: set[str] = set()
            linked_ins_id = ""
            if tid:
                for idx, t in enumerate(self.tasks):
                    if t.get("id") == tid:
                        task_index = idx
                        task_snapshot = copy.deepcopy(t)
                        linked_ins_id = str(t.get("insert_id") or "").strip()
                        clean_name = str(name or self.get_task_slot_label(t) or t.get("name") or tid).strip()
                        for fp in self.find_task_existing_files(t):
                            low = str(fp).lower()
                            if low not in seen_low:
                                seen_low.add(low)
                                target_paths.append(fp)
                        self.tasks.pop(idx)
                        self._tasks_by_id.pop(tid, None)
                        task_removed = True
                        self.save(manifest_projects=[clean_proj])
                        break

            for raw_p in (image_paths or []):
                s = str(raw_p or "").strip()
                if not s:
                    continue
                low = s.lower()
                if low not in seen_low:
                    seen_low.add(low)
                    target_paths.append(s)

            for raw_p in target_paths:
                src_p = Path(raw_p)
                if src_p.is_file():
                    orig_res = str(src_p.resolve())
                    moved = self._archive_file_to_rework(src_p, archive_subdir=DELETED_ARCHIVE_DIRNAME)
                    self._invalidate_dir_cache(src_p.parent)
                    self._invalidate_dir_cache(src_p.parent / DELETED_ARCHIVE_DIRNAME)
                    moved_pairs.append({
                        "original_path": orig_res,
                        "archived_path": str(moved) if moved is not None else "",
                    })

            if clean_proj != DEFAULT_PROJECT_NAME:
                data = self.load_project_review_notes(clean_proj)
                if tid:
                    k_task = f"task::{tid}"
                    if k_task in data["items"]:
                        prev_notes[k_task] = copy.deepcopy(data["items"].pop(k_task))
                for mp in moved_pairs:
                    k_disk = f"disk::{st}::{Path(mp['original_path']).name}"
                    if k_disk in data["items"]:
                        prev_notes[k_disk] = copy.deepcopy(data["items"].pop(k_disk))
                data.setdefault("deleted", []).append({
                    "delete_id": delete_id,
                    "stage": st,
                    "task_id": tid,
                    "name": clean_name,
                    "original_path": moved_pairs[0]["original_path"] if moved_pairs else "",
                    "archived_path": moved_pairs[0]["archived_path"] if moved_pairs else "",
                    "moved_files": moved_pairs,
                    "was_duplicate_variant": False,
                    "slot_kept_empty": False,
                    "slot_removed": True,
                    "deleted_at": self._now_str(),
                })
                if linked_ins_id:
                    data["inserts"] = [
                        ins for ins in (data.get("inserts") or [])
                        if not (isinstance(ins, dict) and ins.get("insert_id") == linked_ins_id)
                    ]
                self.save_project_review_notes(clean_proj, data)

        return {
            "ok": True,
            "project_name": clean_proj,
            "stage": st,
            "task_id": tid,
            "name": clean_name,
            "task_removed": task_removed,
            "slot_removed": True,
            "moved_files": moved_pairs,
            "undo_token": {
                "kind": "delete_slot",
                "project_name": clean_proj,
                "stage": st,
                "task_id": tid,
                "name": clean_name,
                "task_removed": task_removed,
                "task_snapshot": task_snapshot,
                "task_index": task_index,
                "moved_files": moved_pairs,
                "prev_notes": prev_notes,
                "delete_id": delete_id,
            },
        }

    def keep_only_review_image(
        self,
        project_name: str,
        stage: str,
        keep_path: str,
        *,
        all_paths: list[str] | None = None,
        task_id: str = "",
        name: str = "",
    ) -> dict:
        """同占位存在多张候选图时，一键仅保留 `keep_path`，将其余候选图安全移入 `已删除/`（单步可撤销）。"""
        clean_proj = sanitize_project_folder_name(project_name) or DEFAULT_PROJECT_NAME
        st = normalize_gpt_stage(stage)
        tid = str(task_id or "").strip()
        keep_p = Path(str(keep_path or "").strip())
        if not keep_p.is_file():
            return {"ok": False, "error": "待保留的图片文件不存在"}
        keep_res = str(keep_p.resolve())
        keep_low = keep_res.lower()

        moved_pairs: list[dict] = []
        prev_saved_files: list[str] = []
        prev_task_message = ""
        delete_ids: list[str] = []
        clean_name = str(name or keep_p.stem).strip()

        with self._lock:
            candidates: list[str] = []
            seen_low: set[str] = set()
            task = self.get_task(tid) if tid else None
            if task is not None:
                prev_saved_files = list(task.get("saved_files") or [])
                prev_task_message = str(task.get("message") or "")
                clean_name = str(name or self.get_task_slot_label(task) or task.get("name") or clean_name).strip()
                for fp in self.find_task_existing_files(task):
                    low = str(fp).lower()
                    if low not in seen_low:
                        seen_low.add(low)
                        candidates.append(fp)
            for raw_p in (all_paths or []):
                s = str(raw_p or "").strip()
                if not s:
                    continue
                low = s.lower()
                if low not in seen_low:
                    seen_low.add(low)
                    candidates.append(s)

            for raw_p in candidates:
                cp = Path(raw_p)
                if not cp.is_file():
                    continue
                cp_res = str(cp.resolve())
                if cp_res.lower() == keep_low:
                    continue
                moved = self._archive_file_to_rework(cp, archive_subdir=DELETED_ARCHIVE_DIRNAME)
                self._invalidate_dir_cache(cp.parent)
                self._invalidate_dir_cache(cp.parent / DELETED_ARCHIVE_DIRNAME)
                moved_pairs.append({
                    "original_path": cp_res,
                    "archived_path": str(moved) if moved is not None else "",
                })

            if task is not None:
                task["saved_files"] = [keep_res]
                task["status"] = "success"
                task["message"] = f"已择优保留 1 张图（移除其余 {len(moved_pairs)} 张）"
                task["updated_at"] = self._now_str()
                self.save(
                    sync_manifests=bool(clean_proj and clean_proj != DEFAULT_PROJECT_NAME),
                    manifest_projects=[clean_proj] if (clean_proj and clean_proj != DEFAULT_PROJECT_NAME) else None,
                )

            if clean_proj != DEFAULT_PROJECT_NAME and moved_pairs:
                data = self.load_project_review_notes(clean_proj)
                for mp in moved_pairs:
                    did = f"del_{uuid.uuid4().hex[:8]}"
                    delete_ids.append(did)
                    data.setdefault("deleted", []).append({
                        "delete_id": did,
                        "stage": st,
                        "task_id": tid,
                        "name": clean_name,
                        "original_path": mp["original_path"],
                        "archived_path": mp["archived_path"],
                        "was_duplicate_variant": True,
                        "slot_kept_empty": False,
                        "slot_removed": False,
                        "deleted_at": self._now_str(),
                    })
                self.save_project_review_notes(clean_proj, data)

        return {
            "ok": True,
            "project_name": clean_proj,
            "stage": st,
            "task_id": tid,
            "name": clean_name,
            "kept_path": keep_res,
            "removed_count": len(moved_pairs),
            "moved_files": moved_pairs,
            "undo_token": {
                "kind": "keep_only_image",
                "project_name": clean_proj,
                "stage": st,
                "task_id": tid,
                "name": clean_name,
                "kept_path": keep_res,
                "moved_files": moved_pairs,
                "prev_saved_files": prev_saved_files,
                "prev_task_message": prev_task_message,
                "delete_ids": delete_ids,
            } if moved_pairs else None,
        }

    def restore_deleted_review_image(self, undo_token: dict) -> dict:
        """撤销 delete_review_image / delete_review_slot / keep_only_review_image：无损恢复文件、占位任务与备注。"""
        if not isinstance(undo_token, dict):
            return {"ok": False, "error": "无效的撤销记录"}
        kind = str(undo_token.get("kind") or "")
        if kind not in ("delete_image", "delete_slot", "keep_only_image"):
            return {"ok": False, "error": "无效的撤销记录"}

        clean_proj = sanitize_project_folder_name(undo_token.get("project_name") or "") or DEFAULT_PROJECT_NAME
        tid = str(undo_token.get("task_id") or "").strip()
        restored_paths: list[str] = []

        def _move_back(orig_s: str, arch_s: str):
            if not orig_s or not arch_s:
                return
            arch_p = Path(arch_s)
            orig_p = Path(orig_s)
            if arch_p.is_file():
                orig_p.parent.mkdir(parents=True, exist_ok=True)
                dest = orig_p if not orig_p.exists() else self._uniquify_path(orig_p)
                shutil.move(str(arch_p), str(dest))
                restored_paths.append(str(dest.resolve()))
                self._invalidate_dir_cache(dest.parent)
                self._invalidate_dir_cache(arch_p.parent)

        with self._lock:
            if kind == "delete_image":
                _move_back(str(undo_token.get("original_path") or "").strip(), str(undo_token.get("archived_path") or "").strip())
            else:
                for mp in (undo_token.get("moved_files") or []):
                    if isinstance(mp, dict):
                        _move_back(str(mp.get("original_path") or "").strip(), str(mp.get("archived_path") or "").strip())

            if undo_token.get("task_removed") and isinstance(undo_token.get("task_snapshot"), dict):
                snap = copy.deepcopy(undo_token["task_snapshot"])
                if not any(t.get("id") == snap.get("id") for t in self.tasks):
                    idx = int(undo_token.get("task_index", -1))
                    if 0 <= idx <= len(self.tasks):
                        self.tasks.insert(idx, snap)
                    else:
                        self.tasks.append(snap)
                    self._rebuild_task_index()
                    self.save(
                        sync_manifests=bool(clean_proj and clean_proj != DEFAULT_PROJECT_NAME),
                        manifest_projects=[clean_proj] if (clean_proj and clean_proj != DEFAULT_PROJECT_NAME) else None,
                    )
            elif tid:
                t = self.get_task(tid)
                if t is not None:
                    if isinstance(undo_token.get("prev_saved_files"), list):
                        t["saved_files"] = list(undo_token["prev_saved_files"])
                    if undo_token.get("prev_task_message") is not None:
                        t["message"] = str(undo_token["prev_task_message"])
                    if self.find_task_existing_files(t):
                        t["status"] = "success"
                    elif undo_token.get("prev_task_status"):
                        t["status"] = str(undo_token["prev_task_status"])
                    t["updated_at"] = self._now_str()
                    self.save(
                        sync_manifests=bool(clean_proj and clean_proj != DEFAULT_PROJECT_NAME),
                        manifest_projects=[clean_proj] if (clean_proj and clean_proj != DEFAULT_PROJECT_NAME) else None,
                    )

            if clean_proj != DEFAULT_PROJECT_NAME:
                data = self.load_project_review_notes(clean_proj)
                changed = False
                del_ids = set(undo_token.get("delete_ids") or [])
                del_id = str(undo_token.get("delete_id") or "").strip()
                if del_id:
                    del_ids.add(del_id)
                if del_ids:
                    before_n = len(data.get("deleted") or [])
                    data["deleted"] = [d for d in (data.get("deleted") or []) if d.get("delete_id") not in del_ids]
                    if len(data["deleted"]) != before_n:
                        changed = True
                pnk = str(undo_token.get("prev_note_key") or "").strip()
                pni = undo_token.get("prev_note_item")
                if pnk and isinstance(pni, dict):
                    data["items"][pnk] = copy.deepcopy(pni)
                    changed = True
                prev_notes = undo_token.get("prev_notes")
                if isinstance(prev_notes, dict):
                    for k_n, v_n in prev_notes.items():
                        if k_n and isinstance(v_n, dict):
                            data["items"][k_n] = copy.deepcopy(v_n)
                            changed = True
                if changed:
                    self.save_project_review_notes(clean_proj, data)

            return {
                "ok": True,
                "restored_path": restored_paths[0] if restored_paths else "",
                "restored_paths": restored_paths,
                "project_name": clean_proj,
            }

    def list_review_inserts(self, project_name: str, stage: str = "") -> list[dict]:
        clean_proj = sanitize_project_folder_name(project_name)
        if not clean_proj or clean_proj == DEFAULT_PROJECT_NAME:
            return []
        st_filter = normalize_gpt_stage(stage) if str(stage or "").strip() else ""
        data = self.load_project_review_notes(clean_proj)
        out: list[dict] = []
        for ins in data.get("inserts") or []:
            if not isinstance(ins, dict):
                continue
            ist = normalize_gpt_stage(ins.get("stage") or GPT_STAGE_KEYFRAMES)
            if st_filter and ist != st_filter:
                continue
            item = dict(ins)
            item["stage"] = ist
            out.append(item)
        return out

    def _find_task_for_insert_unlocked(
        self,
        project_name: str,
        stage: str,
        *,
        insert_id: str = "",
        task_id: str = "",
        slot_name: str = "",
    ) -> dict | None:
        """按 insert_id / task_id / (project, stage, slot_label) 精确查找补插占位关联的真实任务。"""
        clean_proj = sanitize_project_folder_name(project_name) or DEFAULT_PROJECT_NAME
        st = normalize_gpt_stage(stage, default=GPT_STAGE_KEYFRAMES)
        iid = str(insert_id or "").strip()
        tid = str(task_id or "").strip()
        sn_low = str(slot_name or "").strip().lower()
        for t in self.tasks:
            if (t.get("project_name") or DEFAULT_PROJECT_NAME) != clean_proj:
                continue
            if normalize_gpt_stage(t.get("stage")) != st:
                continue
            if iid and str(t.get("insert_id") or "").strip() == iid:
                return t
            if tid and str(t.get("id") or "").strip() == tid:
                return t
        if sn_low:
            for t in self.tasks:
                if (t.get("project_name") or DEFAULT_PROJECT_NAME) != clean_proj:
                    continue
                if normalize_gpt_stage(t.get("stage")) != st:
                    continue
                t_slot = self.get_task_slot_label(t).lower()
                t_out = sanitize_gpt_filename_stem(t.get("output_filename") or "", "").lower()
                t_nm = sanitize_gpt_filename_stem(t.get("name") or "", "").lower()
                if sn_low in (t_slot, t_out, t_nm):
                    return t
        return None

    def _compute_asset_insert_slot_order_unlocked(
        self,
        project_name: str,
        *,
        after_key: str = "",
        after_name: str = "",
        before_key: str = "",
        before_name: str = "",
    ) -> int:
        """为绿幕/资产库阶段的补插占位计算精确插入序号并顺延后续资产 slot_order。"""
        clean_proj = sanitize_project_folder_name(project_name) or DEFAULT_PROJECT_NAME
        asset_tasks = [
            t for t in self.tasks
            if (t.get("project_name") or DEFAULT_PROJECT_NAME) == clean_proj
            and normalize_gpt_stage(t.get("stage")) == GPT_STAGE_ASSETS
        ]
        asset_tasks.sort(
            key=lambda t: (int(t.get("slot_order") or 999999), str(t.get("created_at") or ""), str(t.get("id") or ""))
        )
        for idx, t in enumerate(asset_tasks, start=1):
            t["slot_order"] = idx

        if not asset_tasks:
            return 1

        def _match_idx(key_str: str, label_str: str) -> int:
            ks = str(key_str or "").strip()
            if ks.startswith("task::"):
                tid = ks[6:].strip()
                for i, t in enumerate(asset_tasks):
                    if t.get("id") == tid:
                        return i
            ls = str(label_str or "").strip().lower()
            if ls:
                ls_base = re.sub(r"-加\d*$", "", extract_slot_base_stem(ls)).lower()
                for i, t in enumerate(asset_tasks):
                    tslot = self.get_task_slot_label(t).lower()
                    tnm = str(t.get("name") or "").strip().lower()
                    if ls in (tslot, tnm) or (ls_base and ls_base in (tslot, tnm)):
                        return i
            return -1

        pos = len(asset_tasks)
        ak = str(after_key or "").strip()
        an = str(after_name or "").strip()
        anchor_idx = _match_idx(ak, an)
        if anchor_idx >= 0:
            anchor_lbl = (self.get_task_slot_label(asset_tasks[anchor_idx]) or asset_tasks[anchor_idx].get("name") or "").strip().lower()
            pos = anchor_idx + 1
            while pos < len(asset_tasks):
                cand = asset_tasks[pos]
                if bool(cand.get("is_insert_slot")):
                    c_after = str(cand.get("insert_after_name") or "").strip().lower()
                    if (an and c_after == an.lower()) or (anchor_lbl and c_after == anchor_lbl):
                        pos += 1
                        continue
                break
        else:
            before_idx = _match_idx(str(before_key or "").strip(), str(before_name or "").strip())
            if before_idx >= 0:
                pos = before_idx

        for idx in range(pos, len(asset_tasks)):
            asset_tasks[idx]["slot_order"] = idx + 2
        return pos + 1

    def _materialize_insert_slot_unlocked(self, project_name: str, slot: dict) -> tuple[dict, bool]:
        """确保 `review_notes.json['inserts']` 中的补插占位在 `self.tasks` 中拥有对应空位任务。"""
        clean_proj = sanitize_project_folder_name(project_name) or DEFAULT_PROJECT_NAME
        st = normalize_gpt_stage(slot.get("stage") or GPT_STAGE_KEYFRAMES)
        iid = str(slot.get("insert_id") or "").strip()
        sn = str(slot.get("slot_name") or slot.get("output_filename") or "").strip()
        if not sn:
            existing_labels = [
                self.get_task_slot_label(t)
                for t in self.tasks
                if (t.get("project_name") or DEFAULT_PROJECT_NAME) == clean_proj and normalize_gpt_stage(t.get("stage")) == st
            ]
            sn = next_insert_slot_label(str(slot.get("after_name") or ""), existing_labels, stage=st)
            slot["slot_name"] = sn
            slot["output_filename"] = sn

        existing_task = self._find_task_for_insert_unlocked(
            clean_proj,
            st,
            insert_id=iid,
            task_id=str(slot.get("task_id") or ""),
            slot_name=sn,
        )
        if existing_task is not None:
            slot["task_id"] = existing_task["id"]
            if self.is_empty_prompt_slot(existing_task):
                if iid and not existing_task.get("insert_id"):
                    existing_task["insert_id"] = iid
                existing_task["is_insert_slot"] = True
                if slot.get("after_name") and not existing_task.get("insert_after_name"):
                    existing_task["insert_after_name"] = str(slot.get("after_name") or "").strip()
                if slot.get("before_name") and not existing_task.get("insert_before_name"):
                    existing_task["insert_before_name"] = str(slot.get("before_name") or "").strip()
                if slot.get("note") is not None and not existing_task.get("insert_note"):
                    existing_task["insert_note"] = str(slot.get("note") or "").strip()
            return existing_task, False

        asset_order = 0
        if st == GPT_STAGE_ASSETS:
            asset_order = self._compute_asset_insert_slot_order_unlocked(
                clean_proj,
                after_key=str(slot.get("after_key") or ""),
                after_name=str(slot.get("after_name") or ""),
                before_key=str(slot.get("before_key") or ""),
                before_name=str(slot.get("before_name") or ""),
            )

        placeholder = self._normalize_task({
            "name": sn,
            "output_filename": sn,
            "prompt": "",
            "images": [],
            "size": "9:16" if st == GPT_STAGE_KEYFRAMES else "16:9",
            "project_name": clean_proj,
            "stage": st,
            "slot_order": asset_order,
            "status": "pending",
            "message": "➕ 补插空位（待填写描述词）",
            "is_insert_slot": True,
            "insert_id": iid,
            "insert_after_name": str(slot.get("after_name") or "").strip(),
            "insert_before_name": str(slot.get("before_name") or "").strip(),
            "insert_note": str(slot.get("note") or "").strip(),
            "review_status": "pending",
            "review_note": "",
        })
        self.tasks.append(placeholder)
        if placeholder.get("id"):
            self._tasks_by_id[str(placeholder["id"])] = placeholder
        if clean_proj != DEFAULT_PROJECT_NAME and clean_proj not in _IGNORED_ROOT_DIRNAMES:
            if clean_proj not in self.registered_projects:
                self.registered_projects.append(clean_proj)
            if self.projects_root_dir:
                self.ensure_project_structure(clean_proj)
        slot["task_id"] = placeholder["id"]
        return placeholder, True

    def _remove_review_inserts_matching_unlocked(
        self,
        project_name: str,
        *,
        insert_ids: Iterable[str] = (),
        stage_slot_keys: Iterable[tuple[str, str]] = (),
        stages: Iterable[str] = (),
    ) -> int:
        clean_proj = sanitize_project_folder_name(project_name)
        if not clean_proj or clean_proj == DEFAULT_PROJECT_NAME:
            return 0
        id_set = {str(x or "").strip() for x in (insert_ids or ()) if str(x or "").strip()}
        slot_set = {
            (normalize_gpt_stage(st), str(sn or "").strip().lower())
            for st, sn in (stage_slot_keys or ())
            if str(sn or "").strip()
        }
        stage_set = {normalize_gpt_stage(st) for st in (stages or ()) if str(st or "").strip()}
        if not id_set and not slot_set and not stage_set:
            return 0
        data = self.load_project_review_notes(clean_proj)
        inserts = list(data.get("inserts") or [])
        if not inserts:
            return 0
        kept: list[dict] = []
        removed = 0
        for ins in inserts:
            if not isinstance(ins, dict):
                continue
            iid = str(ins.get("insert_id") or "").strip()
            ist = normalize_gpt_stage(ins.get("stage") or GPT_STAGE_KEYFRAMES)
            sn = str(ins.get("slot_name") or ins.get("output_filename") or "").strip().lower()
            if (iid and iid in id_set) or (sn and (ist, sn) in slot_set) or (ist in stage_set):
                removed += 1
                continue
            kept.append(ins)
        if removed:
            data["inserts"] = kept
            self.save_project_review_notes(clean_proj, data)
        return removed

    def _is_insert_still_pending_unlocked(self, project_name: str, ins: dict) -> tuple[bool, dict | None]:
        """判断补插占位是否仍待 AI 补写提示词（若已写词或磁盘已生成对应成品图，则不再当作待补插请求）。"""
        clean_proj = sanitize_project_folder_name(project_name) or DEFAULT_PROJECT_NAME
        st = normalize_gpt_stage(ins.get("stage") or GPT_STAGE_KEYFRAMES)
        iid = str(ins.get("insert_id") or "").strip()
        sn = str(ins.get("slot_name") or ins.get("output_filename") or "").strip()
        linked = self._find_task_for_insert_unlocked(
            clean_proj,
            st,
            insert_id=iid,
            task_id=str(ins.get("task_id") or ""),
            slot_name=sn,
        )
        if linked is not None:
            if self.find_task_existing_files(linked):
                return False, linked
            if not self.is_empty_prompt_slot(linked):
                return False, linked
            return True, linked
        if sn and clean_proj != DEFAULT_PROJECT_NAME and self.projects_root_dir:
            sn_low = sn.lower()
            for fstem, _fn, _rp in self._list_dir_images_cached(self.get_stage_dir(clean_proj, st)):
                if extract_slot_base_stem(fstem).lower() == sn_low:
                    return False, None
        return True, None

    def _sync_insert_slots_unlocked(self, project_name: str = "", *, persist_if_changed: bool = False) -> int:
        """把历史或外部写入 `gpt_review_notes.json['inserts']` 的补插位自动补全为可见空位任务。"""
        proj_filter = sanitize_project_folder_name(project_name) if project_name else ""
        changed = 0
        affected_projects: list[str] = []
        proj_list = [proj_filter] if proj_filter else self.discover_project_names()
        for pn in proj_list:
            if not pn or pn == DEFAULT_PROJECT_NAME:
                continue
            data = self.load_project_review_notes(pn)
            inserts = list(data.get("inserts") or [])
            if not inserts:
                continue
            notes_dirty = False
            proj_changed = 0
            for ins in inserts:
                if not isinstance(ins, dict):
                    continue
                ist = normalize_gpt_stage(ins.get("stage") or GPT_STAGE_KEYFRAMES)
                sn = str(ins.get("slot_name") or ins.get("output_filename") or "").strip()
                iid = str(ins.get("insert_id") or "").strip()
                linked = self._find_task_for_insert_unlocked(
                    pn,
                    ist,
                    insert_id=iid,
                    task_id=str(ins.get("task_id") or ""),
                    slot_name=sn,
                )
                if linked is not None:
                    if str(ins.get("task_id") or "") != linked["id"]:
                        ins["task_id"] = linked["id"]
                        notes_dirty = True
                    continue
                if sn and self.projects_root_dir:
                    sn_low = sn.lower()
                    has_disk = any(
                        extract_slot_base_stem(fstem).lower() == sn_low
                        for fstem, _fn, _rp in self._list_dir_images_cached(self.get_stage_dir(pn, ist))
                    )
                    if has_disk:
                        continue
                prev_tid = str(ins.get("task_id") or "")
                t_new, created = self._materialize_insert_slot_unlocked(pn, ins)
                if created:
                    changed += 1
                    proj_changed += 1
                if str(ins.get("task_id") or "") != prev_tid or str(ins.get("task_id") or "") != t_new["id"]:
                    ins["task_id"] = t_new["id"]
                    notes_dirty = True
            if notes_dirty:
                self.save_project_review_notes(pn, data)
            if proj_changed > 0:
                affected_projects.append(pn)
        if persist_if_changed and changed > 0:
            self.save(manifest_projects=affected_projects or None)
        return changed

    def sync_insert_slots_to_tasks(self, project_name: str = "") -> int:
        """对外安全入口：确保各项目补插片段在任务清单中都有对应空位任务。"""
        with self._lock, self.batch_dir_cache():
            return self._sync_insert_slots_unlocked(project_name, persist_if_changed=True)

    def add_review_insert_slot(
        self,
        project_name: str,
        stage: str,
        *,
        after_key: str = "",
        after_name: str = "",
        after_image_path: str = "",
        before_key: str = "",
        before_name: str = "",
        before_image_path: str = "",
        note: str = "",
        slot_name: str = "",
    ) -> dict:
        clean_proj = sanitize_project_folder_name(project_name)
        if not clean_proj or clean_proj == DEFAULT_PROJECT_NAME:
            raise ValueError("请先选中一个具体大任务再插入新镜头")
        st = normalize_gpt_stage(stage, default=GPT_STAGE_KEYFRAMES)
        now = self._now_str()
        with self._lock:
            data = self.load_project_review_notes(clean_proj)
            existing_labels: list[str] = []
            for t in self.tasks:
                if (t.get("project_name") or DEFAULT_PROJECT_NAME) == clean_proj and normalize_gpt_stage(t.get("stage")) == st:
                    existing_labels.append(self.get_task_slot_label(t))
            for ins in (data.get("inserts") or []):
                if isinstance(ins, dict) and normalize_gpt_stage(ins.get("stage") or GPT_STAGE_KEYFRAMES) == st:
                    sn = str(ins.get("slot_name") or ins.get("output_filename") or "").strip()
                    if sn:
                        existing_labels.append(sn)
            if self.projects_root_dir:
                for fstem, _fn, _rp in self._list_dir_images_cached(self.get_stage_dir(clean_proj, st)):
                    existing_labels.append(extract_slot_base_stem(fstem))

            final_slot_name = str(slot_name or "").strip()
            if not final_slot_name:
                final_slot_name = next_insert_slot_label(str(after_name or "").strip(), existing_labels, stage=st)

            slot = {
                "insert_id": f"ins_{uuid.uuid4().hex[:8]}",
                "stage": st,
                "slot_name": final_slot_name,
                "output_filename": final_slot_name,
                "after_key": str(after_key or "").strip(),
                "after_name": str(after_name or "").strip(),
                "after_image_path": str(after_image_path or "").strip(),
                "before_key": str(before_key or "").strip(),
                "before_name": str(before_name or "").strip(),
                "before_image_path": str(before_image_path or "").strip(),
                "note": str(note or "").strip(),
                "created_at": now,
                "updated_at": now,
            }
            placeholder, created = self._materialize_insert_slot_unlocked(clean_proj, slot)
            data.setdefault("inserts", []).append(slot)
            self.save_project_review_notes(clean_proj, data)
            if created or placeholder:
                self.save(manifest_projects=[clean_proj])
        return dict(slot)

    def update_review_insert_slot(
        self,
        project_name: str,
        insert_id: str,
        *,
        note: str | None = None,
        after_key: str | None = None,
        after_name: str | None = None,
        after_image_path: str | None = None,
        before_key: str | None = None,
        before_name: str | None = None,
        before_image_path: str | None = None,
    ) -> dict | None:
        clean_proj = sanitize_project_folder_name(project_name)
        iid = str(insert_id or "").strip()
        if not clean_proj or clean_proj == DEFAULT_PROJECT_NAME or not iid:
            return None
        with self._lock:
            data = self.load_project_review_notes(clean_proj)
            for ins in data.get("inserts") or []:
                if ins.get("insert_id") == iid:
                    if note is not None:
                        ins["note"] = str(note).strip()
                    if after_key is not None:
                        ins["after_key"] = str(after_key).strip()
                    if after_name is not None:
                        ins["after_name"] = str(after_name).strip()
                    if after_image_path is not None:
                        ins["after_image_path"] = str(after_image_path).strip()
                    if before_key is not None:
                        ins["before_key"] = str(before_key).strip()
                    if before_name is not None:
                        ins["before_name"] = str(before_name).strip()
                    if before_image_path is not None:
                        ins["before_image_path"] = str(before_image_path).strip()
                    ins["updated_at"] = self._now_str()
                    linked = self._find_task_for_insert_unlocked(
                        clean_proj,
                        ins.get("stage") or GPT_STAGE_KEYFRAMES,
                        insert_id=iid,
                        task_id=str(ins.get("task_id") or ""),
                        slot_name=str(ins.get("slot_name") or ""),
                    )
                    if linked is not None:
                        if note is not None:
                            linked["insert_note"] = ins["note"]
                        if after_name is not None:
                            linked["insert_after_name"] = ins["after_name"]
                        if before_name is not None:
                            linked["insert_before_name"] = ins["before_name"]
                        linked["updated_at"] = ins["updated_at"]
                        self.save(manifest_projects=[clean_proj])
                    self.save_project_review_notes(clean_proj, data)
                    return dict(ins)
        return None

    def delete_review_insert_slot(self, project_name: str, insert_id: str) -> dict | None:
        clean_proj = sanitize_project_folder_name(project_name)
        iid = str(insert_id or "").strip()
        if not clean_proj or clean_proj == DEFAULT_PROJECT_NAME or not iid:
            return None
        with self._lock:
            data = self.load_project_review_notes(clean_proj)
            inserts = list(data.get("inserts") or [])
            for idx, ins in enumerate(inserts):
                if ins.get("insert_id") == iid:
                    removed = inserts.pop(idx)
                    data["inserts"] = inserts
                    self.save_project_review_notes(clean_proj, data)
                    linked = self._find_task_for_insert_unlocked(
                        clean_proj,
                        removed.get("stage") or GPT_STAGE_KEYFRAMES,
                        insert_id=iid,
                        task_id=str(removed.get("task_id") or ""),
                        slot_name=str(removed.get("slot_name") or ""),
                    )
                    task_snapshot = None
                    task_index = -1
                    if linked is not None and not self.find_task_existing_files(linked):
                        for t_i, t_obj in enumerate(self.tasks):
                            if t_obj.get("id") == linked.get("id"):
                                task_index = t_i
                                task_snapshot = copy.deepcopy(t_obj)
                                popped_tid = str(t_obj.get("id") or "")
                                self.tasks.pop(t_i)
                                self._tasks_by_id.pop(popped_tid, None)
                                self.save(manifest_projects=[clean_proj])
                                break
                    return {
                        "slot": dict(removed),
                        "index": idx,
                        "project_name": clean_proj,
                        "task_snapshot": task_snapshot,
                        "task_index": task_index,
                    }
        return None

    def restore_review_insert_slot(
        self,
        project_name: str,
        slot: dict,
        index: int | None = None,
        *,
        task_snapshot: dict | None = None,
        task_index: int | None = None,
    ) -> dict | None:
        clean_proj = sanitize_project_folder_name(project_name)
        if not clean_proj or clean_proj == DEFAULT_PROJECT_NAME or not isinstance(slot, dict):
            return None
        with self._lock:
            data = self.load_project_review_notes(clean_proj)
            inserts = list(data.get("inserts") or [])
            iid = str(slot.get("insert_id") or "")
            if iid and any(x.get("insert_id") == iid for x in inserts):
                return dict(slot)
            slot_copy = dict(slot)
            if index is not None and 0 <= int(index) <= len(inserts):
                inserts.insert(int(index), slot_copy)
            else:
                inserts.append(slot_copy)
            task_saved = False
            if isinstance(task_snapshot, dict) and task_snapshot.get("id"):
                if not any(t.get("id") == task_snapshot.get("id") for t in self.tasks):
                    snap = copy.deepcopy(task_snapshot)
                    tidx = int(task_index) if task_index is not None else -1
                    if 0 <= tidx <= len(self.tasks):
                        self.tasks.insert(tidx, snap)
                    else:
                        self.tasks.append(snap)
                    if snap.get("id"):
                        self._tasks_by_id[str(snap["id"])] = snap
                    slot_copy["task_id"] = snap["id"]
                    task_saved = True
            else:
                placeholder, created = self._materialize_insert_slot_unlocked(clean_proj, slot_copy)
                task_saved = created or bool(placeholder)
            data["inserts"] = inserts
            self.save_project_review_notes(clean_proj, data)
            if task_saved:
                self.save(manifest_projects=[clean_proj])
            return dict(slot_copy)

    def collect_project_notes(self, project_name: str = "") -> list[dict]:
        """收集一个或全部大任务的整体修改总备注（仅返回非空总备注的大任务）。"""
        proj_filter = sanitize_project_folder_name(project_name) if project_name else ""
        out: list[dict] = []
        with self._lock:
            for pn in self.discover_project_names():
                if pn == DEFAULT_PROJECT_NAME:
                    continue
                if proj_filter and pn != proj_filter:
                    continue
                r_data = self.load_project_review_notes(pn)
                note = str(r_data.get("project_note") or "").strip()
                if not note:
                    continue
                out.append({
                    "kind": "project_note",
                    "project_name": pn,
                    "project_dir": str(self.get_project_dir(pn)),
                    "note": note,
                    "updated_at": str(r_data.get("project_note_updated_at") or ""),
                })
        return out

    def collect_review_inserts(self, project_name: str = "", stage: str = "") -> list[dict]:
        """收集一个或全部大任务中通过「＋」插入且仍待补写提示词的空位/补插槽位。"""
        proj_filter = sanitize_project_folder_name(project_name) if project_name else ""
        stage_filter = normalize_gpt_stage(stage) if str(stage or "").strip() else ""
        out: list[dict] = []
        with self._lock:
            for pn in self.discover_project_names():
                if pn == DEFAULT_PROJECT_NAME:
                    continue
                if proj_filter and pn != proj_filter:
                    continue
                for ins in self.list_review_inserts(pn, stage=stage_filter):
                    still_pending, linked = self._is_insert_still_pending_unlocked(pn, ins)
                    if not still_pending:
                        continue
                    st = normalize_gpt_stage(ins.get("stage") or GPT_STAGE_KEYFRAMES)
                    out.append({
                        **ins,
                        "task_id": linked["id"] if linked is not None else str(ins.get("task_id") or ""),
                        "slot_order": int(linked.get("slot_order") or 0) if linked is not None else 0,
                        "kind": "insert",
                        "project_name": pn,
                        "stage": st,
                        "stage_label": GPT_STAGE_LABELS.get(st, st),
                        "target_dir": str(self.get_stage_dir(pn, st)),
                    })
        return out

    def collect_review_deletions(
        self,
        project_name: str = "",
        stage: str = "",
        *,
        only_whole_shots: bool = True,
    ) -> list[dict]:
        """收集用户在看图阶段手动删除的图片记录（默认仅返回整张删除的多余镜头，排除 2 选 1 删重图）。"""
        proj_filter = sanitize_project_folder_name(project_name) if project_name else ""
        stage_filter = normalize_gpt_stage(stage) if str(stage or "").strip() else ""
        out: list[dict] = []
        with self._lock:
            for pn in self.discover_project_names():
                if pn == DEFAULT_PROJECT_NAME:
                    continue
                if proj_filter and pn != proj_filter:
                    continue
                r_data = self.load_project_review_notes(pn)
                for rec in r_data.get("deleted") or []:
                    if not isinstance(rec, dict):
                        continue
                    if only_whole_shots and (bool(rec.get("was_duplicate_variant")) or bool(rec.get("slot_kept_empty"))):
                        continue
                    st = normalize_gpt_stage(rec.get("stage") or GPT_STAGE_KEYFRAMES)
                    if stage_filter and st != stage_filter:
                        continue
                    out.append({
                        **rec,
                        "kind": "deleted",
                        "project_name": pn,
                        "stage": st,
                        "stage_label": GPT_STAGE_LABELS.get(st, st),
                    })
        return out

    def discover_project_names(self) -> list[str]:
        names: list[str] = []
        seen: set[str] = set()

        def _nat_key(val: str) -> tuple:
            parts = re.split(r"(\d+)", str(val or "").lower())
            return tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p)

        def _add(n: str):
            clean = sanitize_project_folder_name(n)
            if clean and clean not in _IGNORED_ROOT_DIRNAMES and clean not in seen:
                seen.add(clean)
                names.append(clean)

        task_proj_names: set[str] = set()
        for t in self.tasks:
            tp = sanitize_project_folder_name(t.get("project_name") or DEFAULT_PROJECT_NAME) or DEFAULT_PROJECT_NAME
            task_proj_names.add(tp)

        root_str = str(self.projects_root_dir or "").strip()
        root_p = Path(root_str) if root_str else None
        if root_p is not None and root_p.is_dir():
            try:
                disk_dirs = [
                    d.name
                    for d in root_p.iterdir()
                    if d.is_dir() and not d.name.startswith(".") and d.name not in _IGNORED_ROOT_DIRNAMES
                ]
                for dn in sorted(disk_dirs, key=_nat_key):
                    _add(dn)
            except OSError:
                pass
            for t in self.tasks:
                _add(t.get("project_name") or DEFAULT_PROJECT_NAME)
            for rp in self.registered_projects:
                clean_rp = sanitize_project_folder_name(rp)
                if clean_rp and clean_rp not in _IGNORED_ROOT_DIRNAMES and ((root_p / clean_rp).is_dir() or clean_rp in task_proj_names):
                    _add(clean_rp)
        else:
            for rp in self.registered_projects:
                _add(rp)
            for t in self.tasks:
                _add(t.get("project_name") or DEFAULT_PROJECT_NAME)
        return names

    def get_completed_archive_dir(self) -> Path | None:
        root_str = str(self.projects_root_dir or "").strip()
        if not root_str:
            return None
        return Path(root_str) / COMPLETED_ARCHIVE_DIRNAME

    def archive_project_to_completed(
        self,
        project_name: str,
        *,
        pre_release_cb=None,
    ) -> dict:
        """
        将指定大任务完整移入 `<projects_root_dir>/已完成/` 目录，并同步清理其在队列中的任务与缓存。
        （不会删除任何文件，仅安全归档并自动解除软件内句柄占用）
        """
        clean = sanitize_project_folder_name(project_name)
        if not clean or clean == DEFAULT_PROJECT_NAME:
            raise ValueError("只能归档具体的大任务文件夹（不支持归档「未分组任务」）")
        if clean in _IGNORED_ROOT_DIRNAMES:
            raise ValueError(f"不能归档系统保留目录「{clean}」")

        root_str = str(self.projects_root_dir or "").strip()
        if not root_str or not Path(root_str).is_dir():
            raise ValueError("请先设置有效的 GPT 生图总项目根目录")

        root_p = Path(root_str).resolve()
        proj_dir = (root_p / clean).resolve()
        dest_str = ""
        if proj_dir.is_dir():
            dest_p = move_folder_to_completed(
                proj_dir,
                root_p,
                archive_dirname=COMPLETED_ARCHIVE_DIRNAME,
                pre_release_cb=pre_release_cb,
            )
            dest_str = str(dest_p)
        else:
            (root_p / COMPLETED_ARCHIVE_DIRNAME).mkdir(parents=True, exist_ok=True)

        with self._lock:
            before_n = len(self.tasks)
            self.tasks = [
                t for t in self.tasks
                if sanitize_project_folder_name(t.get("project_name") or DEFAULT_PROJECT_NAME) != clean
            ]
            removed_tasks = before_n - len(self.tasks)
            self.registered_projects = [p for p in self.registered_projects if p != clean]
            self.story_marked_projects.pop(clean, None)
            self._dir_img_cache.clear()
            self._file_mtime_cache.clear()
            self._review_notes_cache.clear()
            self._intake_cache.clear()
            self._rebuild_task_index()
            self.save(sync_manifests=False)

        return {
            "ok": True,
            "project_name": clean,
            "dest_dir": dest_str,
            "removed_tasks": removed_tasks,
            "completed_root": str((root_p / COMPLETED_ARCHIVE_DIRNAME).resolve()),
        }

    def list_projects_summary(self) -> list[dict]:
        """汇总所有大任务在两阶段（assets / keyframes）下的完成、待生、失败与待返修统计。"""
        with self._lock, self.batch_dir_cache():
            names = self.discover_project_names()
            tasks_by_proj: dict[str, list[dict]] = {}
            for t in self.tasks:
                tpn = t.get("project_name") or DEFAULT_PROJECT_NAME
                tasks_by_proj.setdefault(tpn, []).append(t)
            summaries: list[dict] = []
            for pn in names:
                proj_tasks = tasks_by_proj.get(pn) or []
                r_data = (
                    self.load_project_review_notes(pn)
                    if pn != DEFAULT_PROJECT_NAME
                    else {"project_note": "", "items": {}, "inserts": []}
                )
                proj_note = str(r_data.get("project_note") or "").strip()
                has_proj_note = bool(proj_note)
                disk_rework_items = [
                    v for k, v in (r_data.get("items") or {}).items()
                    if isinstance(v, dict) and k.startswith("disk::") and (v.get("review_status") == "rework" or v.get("review_note"))
                ]
                proj_inserts = [x for x in (r_data.get("inserts") or []) if isinstance(x, dict)]

                def _stage_stats(st: str) -> dict:
                    st_tasks = [t for t in proj_tasks if (t.get("stage") or GPT_STAGE_ASSETS) == st]
                    disk_imgs = self.scan_stage_disk_images(pn, st) if pn != DEFAULT_PROJECT_NAME else []
                    done = 0
                    duplicate = 0
                    missing = 0
                    pending = 0
                    empty_prompt = 0
                    running = 0
                    failed = 0
                    rework = sum(
                        1 for t in st_tasks
                        if not (bool(t.get("is_insert_slot")) and self.is_empty_prompt_slot(t))
                        and (t.get("review_status") == "rework" or bool(str(t.get("review_note") or "").strip()))
                    )
                    rework += sum(1 for dv in disk_rework_items if normalize_gpt_stage(dv.get("stage") or "") == st)
                    inserts_cnt = sum(
                        1 for ins in proj_inserts
                        if normalize_gpt_stage(ins.get("stage") or GPT_STAGE_KEYFRAMES) == st
                        and self._is_insert_still_pending_unlocked(pn, ins)[0]
                    )
                    approved = sum(1 for t in st_tasks if t.get("review_status") == "approved")

                    rw_regen_names: list[str] = []
                    seen_paths: set[str] = set()
                    for t in st_tasks:
                        existing = self.find_task_existing_files(t)
                        for fp in existing:
                            seen_paths.add(str(fp).lower())
                        tst = str(t.get("status") or "pending")
                        if tst == "running":
                            running += 1
                        elif existing:
                            done += 1
                            if len(existing) >= 2:
                                duplicate += 1
                        elif tst == "success" and pn == DEFAULT_PROJECT_NAME and not str(self.projects_root_dir or "").strip():
                            done += 1
                        elif tst == "failed":
                            failed += 1
                            missing += 1
                        else:
                            pending += 1
                            missing += 1
                            if self.is_empty_prompt_slot(t):
                                empty_prompt += 1
                        is_rw_new, _ = self.is_task_rework_regenerated(t, existing)
                        if is_rw_new:
                            rw_regen_names.append(str(t.get("name") or t["id"]))

                    notes_items = r_data.get("items") or {}
                    orphan_disk = 0
                    for fp in disk_imgs:
                        low = str(fp).lower()
                        if low in seen_paths:
                            continue
                        orphan_disk += 1
                        is_rw_new, _ = self.is_disk_image_rework_regenerated(pn, st, fp, notes_items=notes_items)
                        if is_rw_new:
                            rw_regen_names.append(Path(fp).stem)

                    return {
                        "total": len(st_tasks),
                        "done": done,
                        "duplicate": duplicate,
                        "missing": missing,
                        "orphan_disk": orphan_disk,
                        "pending": pending,
                        "empty_prompt": empty_prompt,
                        "running": running,
                        "failed": failed,
                        "rework": rework,
                        "inserts": inserts_cnt,
                        "rework_regenerated": len(rw_regen_names),
                        "rework_regenerated_names": rw_regen_names,
                        "approved": approved,
                        "disk_images": len(disk_imgs),
                        "dir": str(self.get_stage_dir(pn, st)),
                    }

                a_st = _stage_stats(GPT_STAGE_ASSETS)
                k_st = _stage_stats(GPT_STAGE_KEYFRAMES)
                total_tasks = a_st["total"] + k_st["total"]
                total_done = a_st["done"] + k_st["done"]
                total_rework = a_st["rework"] + k_st["rework"]
                total_inserts = a_st["inserts"] + k_st["inserts"]
                total_empty_prompt = a_st["empty_prompt"] + k_st["empty_prompt"]
                total_rework_regenerated = a_st["rework_regenerated"] + k_st["rework_regenerated"]
                rework_regenerated_names = list(a_st["rework_regenerated_names"]) + list(k_st["rework_regenerated_names"])
                total_disk = a_st["disk_images"] + k_st["disk_images"]
                if total_tasks > 0:
                    if total_done == total_tasks:
                        completion_state = "completed"
                    elif total_done > 0:
                        completion_state = "partial"
                    else:
                        completion_state = "empty"
                else:
                    completion_state = "completed" if total_disk > 0 else "empty"
                intake_info = self.load_project_intake(pn) if pn != DEFAULT_PROJECT_NAME else {}
                summaries.append({
                    "project_name": pn,
                    "project_dir": str(self.get_project_dir(pn)),
                    "assets": a_st,
                    "keyframes": k_st,
                    "total_tasks": total_tasks,
                    "total_done": total_done,
                    "total_rework": total_rework,
                    "total_inserts": total_inserts,
                    "total_empty_prompt": total_empty_prompt,
                    "project_note": proj_note,
                    "has_project_note": has_proj_note,
                    "total_rework_regenerated": total_rework_regenerated,
                    "rework_regenerated_names": rework_regenerated_names,
                    "total_disk_images": total_disk,
                    "completion_state": completion_state,
                    "is_completed": (
                        total_tasks > 0
                        and total_done == total_tasks
                        and total_rework == 0
                        and total_inserts == 0
                        and total_empty_prompt == 0
                        and not has_proj_note
                    ),
                    "intake": intake_info,
                    "has_intake": bool(intake_info),
                    "intake_analyzed": bool(intake_info.get("analyzed", False)) if intake_info else True,
                })
            return summaries

    def collect_review_items(self, project_name: str = "", stage: str = "") -> list[dict]:
        """收集所有标记了「需返修」或填写了修改备注的条目（含队列小任务与同目录磁盘图）。"""
        proj_filter = sanitize_project_folder_name(project_name) if project_name else ""
        stage_filter = normalize_gpt_stage(stage) if stage else ""
        items: list[dict] = []
        with self._lock:
            for t in self.tasks:
                pn = t.get("project_name") or DEFAULT_PROJECT_NAME
                st = t.get("stage") or GPT_STAGE_ASSETS
                if proj_filter and pn != proj_filter:
                    continue
                if stage_filter and st != stage_filter:
                    continue
                if bool(t.get("is_insert_slot")) and self.is_empty_prompt_slot(t):
                    continue
                note = str(t.get("review_note") or "").strip()
                rstat = str(t.get("review_status") or "pending")
                if rstat != "rework" and not note:
                    continue
                existing = self.find_task_existing_files(t)
                items.append({
                    "kind": "task",
                    "task_id": t["id"],
                    "project_name": pn,
                    "stage": st,
                    "stage_label": GPT_STAGE_LABELS.get(st, st),
                    "target_dir": str(self.resolve_task_output_dir(t)),
                    "name": t.get("name") or t["id"],
                    "size": t.get("size") or "",
                    "prompt": t.get("prompt") or "",
                    "image_paths": list(t.get("images") or []),
                    "ref_images": list(t.get("images") or []),
                    "image_path": existing[0] if existing else "",
                    "current_image_path": existing[0] if existing else "",
                    "existing_files": existing,
                    "exists": bool(existing),
                    "review_status": rstat,
                    "review_note": note,
                })

            # 补充读取各大任务 `gpt_review_notes.json` 中仅存在于磁盘的图片备注
            for pn in self.discover_project_names():
                if pn == DEFAULT_PROJECT_NAME:
                    continue
                if proj_filter and pn != proj_filter:
                    continue
                r_data = self.load_project_review_notes(pn)
                for key, rec in (r_data.get("items") or {}).items():
                    if not isinstance(rec, dict) or not key.startswith("disk::"):
                        continue
                    st = normalize_gpt_stage(rec.get("stage") or GPT_STAGE_ASSETS)
                    if stage_filter and st != stage_filter:
                        continue
                    note = str(rec.get("review_note") or "").strip()
                    rstat = str(rec.get("review_status") or "pending")
                    if rstat != "rework" and not note:
                        continue
                    disk_fp = str(rec.get("image_path") or "")
                    disk_exists = bool(disk_fp and Path(disk_fp).is_file())
                    items.append({
                        "kind": "disk",
                        "task_id": "",
                        "project_name": pn,
                        "stage": st,
                        "stage_label": GPT_STAGE_LABELS.get(st, st),
                        "target_dir": str(self.get_stage_dir(pn, st)),
                        "name": str(rec.get("name") or Path(disk_fp).stem),
                        "size": "",
                        "prompt": "",
                        "image_path": disk_fp,
                        "image_paths": [],
                        "ref_images": [],
                        "current_image_path": disk_fp,
                        "existing_files": [disk_fp] if disk_exists else [],
                        "exists": disk_exists,
                        "review_status": rstat,
                        "review_note": note,
                    })
        return items

    def collect_empty_slots(self, project_name: str = "", stage: str = "") -> list[dict]:
        """收集当前项目/阶段中尚未出图或删图后空出的占位槽位，便于缺图追踪与重生成。"""
        proj_filter = sanitize_project_folder_name(project_name) if project_name else ""
        stage_filter = normalize_gpt_stage(stage) if str(stage or "").strip() else ""
        out: list[dict] = []
        with self._lock:
            for t in self.tasks:
                pn = t.get("project_name") or DEFAULT_PROJECT_NAME
                st = normalize_gpt_stage(t.get("stage") or GPT_STAGE_ASSETS)
                if proj_filter and pn != proj_filter:
                    continue
                if stage_filter and st != stage_filter:
                    continue
                existing = self.find_task_existing_files(t)
                if existing:
                    continue
                slot_lbl = self.get_task_slot_label(t)
                out.append({
                    "kind": "empty_slot",
                    "task_id": t["id"],
                    "project_name": pn,
                    "stage": st,
                    "stage_label": GPT_STAGE_LABELS.get(st, st),
                    "slot_label": slot_lbl,
                    "name": t.get("name") or slot_lbl,
                    "output_filename": slot_lbl,
                    "target_dir": str(self.resolve_task_output_dir(t)),
                    "status": t.get("status") or "pending",
                    "message": t.get("message") or "",
                    "prompt": t.get("prompt") or "",
                    "is_insert_slot": bool(t.get("is_insert_slot")),
                    "needs_prompt": self.is_empty_prompt_slot(t),
                })
        return out

    def build_review_brief(self, project_name: str = "", stage: str = "") -> dict:
        """生成可一键发给 Antigravity 执行的 GPT 生图整体总备注 + 批量返修 + 图间补插新占位 + 缺图占位汇总指令。"""
        project_notes = self.collect_project_notes(project_name=project_name)
        items = self.collect_review_items(project_name=project_name, stage=stage)
        inserts = self.collect_review_inserts(project_name=project_name, stage=stage)
        deleted = self.collect_review_deletions(project_name=project_name, stage=stage, only_whole_shots=True)
        insert_tid_set = {str(ins.get("task_id") or "").strip() for ins in inserts if ins.get("task_id")}
        insert_slot_set = {
            (ins["project_name"], ins["stage"], str(ins.get("slot_name") or "").strip().lower())
            for ins in inserts
            if ins.get("slot_name")
        }
        empty_slots = [
            es for es in self.collect_empty_slots(project_name=project_name, stage=stage)
            if not (
                (es.get("task_id") and es["task_id"] in insert_tid_set)
                or (es["project_name"], es["stage"], str(es.get("slot_label") or "").strip().lower()) in insert_slot_set
            )
        ]
        total_actions = len(project_notes) + len(items) + len(inserts)
        proj_set = sorted(
            {p["project_name"] for p in project_notes}
            | {it["project_name"] for it in items}
            | {ins["project_name"] for ins in inserts}
            | ({d["project_name"] for d in deleted} if total_actions > 0 else set())
        )
        lines: list[str] = []
        scope_parts = []
        if project_notes:
            scope_parts.append(f"总备注 {len(project_notes)} 个")
        scope_parts.append(f"返修 {len(items)} 张")
        scope_parts.append(f"补插新占位 {len(inserts)} 处")
        scope_desc = (
            project_name.strip()
            if project_name.strip()
            else f"全部大任务（共 {len(proj_set)} 个项目，{' · '.join(scope_parts)}）"
        )
        lines.append("# FlowCue GPT 生图批量返修与补插占位指令")
        lines.append(f"- 作用范围：{scope_desc}")
        if stage:
            st = normalize_gpt_stage(stage)
            lines.append(f"- 阶段筛选：{GPT_STAGE_LABELS.get(st, st)}")
        summary_parts = []
        if project_notes:
            summary_parts.append(f"大任务总备注 {len(project_notes)} 项")
        summary_parts.append(f"待返修 {len(items)} 项")
        if inserts:
            summary_parts.append(f"待补插新占位 {len(inserts)} 处")
        if empty_slots:
            summary_parts.append(f"空缺待重生成占位 {len(empty_slots)} 个")
        if deleted:
            summary_parts.append(f"已手动删多余占位 {len(deleted)} 个")
        lines.append(f"- 处理统计：{' · '.join(summary_parts)}")
        lines.append("")

        if total_actions == 0:
            if empty_slots:
                lines.append("当前没有总备注、单图返修备注或补插位，但以下占位目前为空缺（缺图/已删图待重生成）：")
                for es in empty_slots:
                    lines.append(f"- [{es['project_name']} / {es['stage_label']}] 占位 `{es['slot_label']}`（原名：`{es['name']}`，状态：{es['status']}）")
                lines.append("")
            if deleted:
                lines.append("以下为已手动删除的冗余占位（文件已移入 `已删除/`，后续排视频时跳过即可）：")
                for d in deleted:
                    lines.append(f"- [{d['project_name']} / {d['stage_label']}] `{d.get('name') or ''}`（原文件：`{d.get('original_path') or ''}`）")
            elif not empty_slots:
                lines.append("当前没有任何大任务总备注、标记为「需返修」/填写了单图修改备注或「＋ 补插新占位」的条目。")
            return {
                "count": 0,
                "project_note_count": 0,
                "rework_count": 0,
                "insert_count": 0,
                "deleted_count": len(deleted),
                "empty_slot_count": len(empty_slots),
                "projects_count": 0,
                "project_notes": [],
                "items": [],
                "inserts": [],
                "deleted": deleted,
                "empty_slots": empty_slots,
                "ai_rework_brief": "\n".join(lines),
            }

        lines.append("## 请 Antigravity 严格按以下闭环执行：")
        step_no = 1
        if project_notes:
            lines.append(
                f"{step_no}. **优先落实「大任务总备注」（整体剧情 / 全局修改）**：总备注代表该大任务的整体剧情改动或跨多帧统一要求；"
                "请先通读总备注并通盘评估受影响的剧情节拍、角色资产与关键帧，对受波及的画面统一规划调整，再联动处理下方的单图返修与补插；"
            )
            step_no += 1
        if items:
            lines.append(
                f"{step_no}. **现有图返修**：不要直接删除旧图，调用 `flowcue_rework_gpt_image_tasks`（或人工将旧图移至同级 `返修/` 目录）腾空槽位，"
                "结合修改意见与原参考图/原提示词精准重写后重新出图（或按 StoryFlow-5 用内置生图快修局部落盘）；"
            )
            step_no += 1
        if inserts:
            lines.append(
                f"{step_no}. **图间补插新占位（＋，如 `04-加` / 资产空位）**：FlowCue 已在任务清单预留对应空位（见下方 `task_id` 与 `output_filename`）；"
                "先用 `read_file` 查看下方的「前一帧」与「后一帧」实拍图及《角色固定外貌与全身服色档案卡》，"
                "严格继承 180° 轴线、人物脸型与全身服色，通过 `flowcue_update_gpt_image_task(task_id=...)` 或 `flowcue_add_gpt_image_tasks(..., output_filename=\"<槽位名>\", clear_existing=false)` "
                "将描述词与参考图填入预留空位（绝不打乱原有编号），方便用户一键直接生图；"
                "同时核查该段总帧数（MiniMax H3 15s 保持 4–6 张且 ≤9 张，Google Flow 10s 为 1–2 张，凡含儿童一律归 H3），若补插后段落过挤请拆段，进 Step 3 排视频时自动按新顺序重排 `@image1..N`；"
            )
            step_no += 1
        if deleted:
            lines.append(
                f"{step_no}. **已手动删除的多余占位**：用户已在看图阶段移除该占位并将旧图移至 `已删除/`，无需重新生成，后续 Step 3 视频编排直接跳过即可。"
            )
        lines.append("")

        by_proj_note: dict[str, dict] = {p["project_name"]: p for p in project_notes}
        by_proj_rework: dict[str, list[dict]] = {}
        for it in items:
            by_proj_rework.setdefault(it["project_name"], []).append(it)
        by_proj_inserts: dict[str, list[dict]] = {}
        for ins in inserts:
            by_proj_inserts.setdefault(ins["project_name"], []).append(ins)
        by_proj_deleted: dict[str, list[dict]] = {}
        for d in deleted:
            by_proj_deleted.setdefault(d["project_name"], []).append(d)

        for pn in proj_set:
            lines.append(f"### 📁 大任务：{pn}")
            pnote_rec = by_proj_note.get(pn)
            if pnote_rec and pnote_rec.get("note"):
                lines.append("#### 🌐 本大任务总备注（整体剧情 / 全局修改要求）")
                for ln in str(pnote_rec["note"]).splitlines():
                    lines.append(f"> {ln}" if ln.strip() else ">")
                lines.append("")

            plist = by_proj_rework.get(pn) or []
            if plist:
                lines.append(f"#### 🔧 需返修的现有图片 ({len(plist)} 项)")
                for idx, it in enumerate(plist, start=1):
                    lines.append(f"##### {idx}. [{it['stage_label']}] `{it['name']}` (task_id=`{it['task_id'] or '磁盘图'}`)")
                    if it.get("size"):
                        lines.append(f"- 尺寸：`{it['size']}`")
                    if it.get("current_image_path"):
                        lines.append(f"- 当前待替换旧图：`{it['current_image_path']}`")
                    else:
                        lines.append(f"- 目标目录：`{it.get('target_dir')}`")
                    if it.get("image_paths"):
                        lines.append("- 原参考图列表：" + ", ".join(f"`{p}`" for p in it["image_paths"]))
                    if it.get("prompt"):
                        lines.append(f"- 原提示词：{it['prompt']}")
                    lines.append(f"- **🔧 修改意见 / 返修要求**：{it.get('review_note') or '（用户仅标为需返修，请结合画面问题优化提示词重生成）'}")
                    lines.append("")

            ilist = by_proj_inserts.get(pn) or []
            if ilist:
                lines.append(f"#### ➕ 需在图间补插的新占位 / 关键帧 ({len(ilist)} 处)")
                for idx, ins in enumerate(ilist, start=1):
                    a_nm = str(ins.get("after_name") or "").strip()
                    b_nm = str(ins.get("before_name") or "").strip()
                    sn = str(ins.get("slot_name") or ins.get("output_filename") or "").strip()
                    if a_nm and b_nm:
                        pos_desc = f"插在 `{a_nm}` 与 `{b_nm}` 之间"
                    elif a_nm:
                        pos_desc = f"插在 `{a_nm}` 之后（末尾追加）"
                    elif b_nm:
                        pos_desc = f"插在 `{b_nm}` 之前（开头插入）"
                    else:
                        pos_desc = "新增镜头占位"
                    sn_hdr = f"编号 `{sn}` · " if sn else ""
                    tid_tail = f", task_id=`{ins['task_id']}`" if ins.get("task_id") else ""
                    lines.append(f"##### 补插 {idx}. [{ins['stage_label']}] {sn_hdr}{pos_desc} (insert_id=`{ins.get('insert_id')}`{tid_tail})")
                    if ins.get("task_id"):
                        lines.append(f"- 已预留空位任务 ID：`{ins['task_id']}`（优先用 `flowcue_update_gpt_image_task` 写入 prompt + image_paths 即刻激活生图）")
                    if sn:
                        lines.append(f"- 目标文件名（严格保留不改其余序号）：`{sn}.png`（入队参数 `output_filename=\"{sn}\"`）")
                    lines.append(f"- 目标落盘目录：`{ins.get('target_dir')}`")
                    if ins.get("after_image_path"):
                        lines.append(f"- 前一帧参考图 (`{a_nm}`)：`{ins['after_image_path']}`")
                    if ins.get("before_image_path"):
                        lines.append(f"- 后一帧参考图 (`{b_nm}`)：`{ins['before_image_path']}`")
                    lines.append(f"- **➕ 补充画面/镜头要求**：{ins.get('note') or '（用户已在此处添加补插占位，请结合前后帧剧情自动设计过渡关键帧）'}")
                    lines.append("")

            dlist = by_proj_deleted.get(pn) or []
            if dlist:
                lines.append(f"#### 🗑️ 已手动删除的多余占位 ({len(dlist)} 个，旧图已移入 `已删除/` 无需重生成)")
                for d in dlist:
                    lines.append(f"- [{d['stage_label']}] `{d.get('name') or ''}`（原路径：`{d.get('original_path') or ''}`）")
                lines.append("")

        return {
            "count": total_actions,
            "project_note_count": len(project_notes),
            "rework_count": len(items),
            "insert_count": len(inserts),
            "deleted_count": len(deleted),
            "empty_slot_count": len(empty_slots),
            "projects_count": len(proj_set),
            "project_notes": project_notes,
            "items": items,
            "inserts": inserts,
            "deleted": deleted,
            "empty_slots": empty_slots,
            "ai_rework_brief": "\n".join(lines),
        }

    # ──────────────────────────────── 表格批量导入 (.xlsx / .csv / .tsv / 剪贴板粘贴)
    @staticmethod
    def parse_table_rows(rows: list[list[str]]) -> list[dict]:
        """将二维表格解析为 GPT 生图任务字典列表。仅 `任务名称` 与 `描述词` 为必填项。"""
        non_empty_rows = [
            [str(c or "").strip() for c in r]
            for r in (rows or [])
            if any(str(c or "").strip() for c in r)
        ]
        if not non_empty_rows:
            return []

        header_idx = 0
        col_map: dict[str, int] = {}
        for idx, hdr in enumerate(non_empty_rows[:3]):
            candidate_map: dict[str, int] = {}
            for ci, cell in enumerate(hdr):
                low = cell.strip().lower()
                if low in _NAME_ALIASES and "name" not in candidate_map:
                    candidate_map["name"] = ci
                elif low in _PROMPT_ALIASES and "prompt" not in candidate_map:
                    candidate_map["prompt"] = ci
                elif low in _IMAGES_ALIASES and "images" not in candidate_map:
                    candidate_map["images"] = ci
                elif low in _SIZE_ALIASES and "size" not in candidate_map:
                    candidate_map["size"] = ci
                elif low in _OUT_DIR_ALIASES and "output_dir" not in candidate_map:
                    candidate_map["output_dir"] = ci
                elif low in _PROJECT_ALIASES and "project_name" not in candidate_map:
                    candidate_map["project_name"] = ci
                elif low in _STAGE_ALIASES and "stage" not in candidate_map:
                    candidate_map["stage"] = ci
            if "name" in candidate_map and "prompt" in candidate_map:
                col_map = candidate_map
                header_idx = idx
                break

        if "name" not in col_map or "prompt" not in col_map:
            # 无表头模式默认列序：[任务名称, 描述词, 图片链接(可选), 尺寸(可选), 保存路径(可选)]
            col_map = {"name": 0, "prompt": 1, "images": 2, "size": 3, "output_dir": 4}
            start_idx = 0
        else:
            start_idx = header_idx + 1

        parsed: list[dict] = []
        for row_num, row in enumerate(non_empty_rows[start_idx:], start=start_idx + 1):
            def _cell(key: str) -> str:
                ci = col_map.get(key, -1)
                return row[ci].strip() if 0 <= ci < len(row) else ""

            name = _cell("name")
            prompt = _cell("prompt")
            if not name or not prompt:
                raise ValueError(f"第 {row_num} 行缺少必填列（任务名称 和 描述词 均为必填）")
            item = {
                "name": name,
                "prompt": prompt,
                "images": split_image_entries(_cell("images")),
                "size": _cell("size"),
                "output_dir": _cell("output_dir"),
            }
            if _cell("project_name"):
                item["project_name"] = sanitize_project_folder_name(_cell("project_name"))
            if _cell("stage"):
                item["stage"] = normalize_gpt_stage(_cell("stage"))
            parsed.append(item)
        return parsed

    @classmethod
    def parse_delimited_text(cls, text: str) -> list[dict]:
        raw = str(text or "").strip()
        if not raw:
            return []
        lines = [ln for ln in raw.splitlines() if ln.strip()]
        if not lines:
            return []
        delimiter = "\t" if "\t" in lines[0] else ","
        reader = csv.reader(io.StringIO(raw), delimiter=delimiter)
        return cls.parse_table_rows(list(reader))

    @classmethod
    def import_from_table_file(cls, file_path: str | Path) -> list[dict]:
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"表格文件不存在: {p}")
        suffix = p.suffix.lower()
        if suffix == ".xlsx":
            rows = _read_xlsx_rows(p)
            return cls.parse_table_rows(rows)
        text = _decode_text_bytes(p.read_bytes())
        return cls.parse_delimited_text(text)
