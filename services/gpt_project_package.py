# -*- coding: utf-8 -*-
"""
全自动生图工程导出/导入核心服务（.fcproj）。

纯 Python 实现（零 PyQt6 依赖），支持：
1. 将「🎨 全自动生图」中一个或多个大任务打包为自包含 `.fcproj` 压缩包（标准 ZIP）：
   - 自动排除原参考视频（`01_剧本与分镜/ref_video.mp4` 及 `01_剧本与分镜/` 下所有视频文件）、
     拆帧临时目录、`已删除/` 与默认排除 `返修/`；
   - 保留完整剧本、分镜分析、蓝图 JSON、Batch1 绿幕资产、角色服色档案卡、主唱歌曲资产、
     Batch2 剧情关键帧、`04_FlowCue任务单/`、`05_Muse视频提示词与派单/`、
     `gpt_slots_manifest.json`、`gpt_review_notes.json`、`project_intake.json`；
   - 所有员工 A 本机绝对路径统一转换为可移植占位符 `__FLOWCUE_PROJ_ROOT__`，
     项目外引用的本地图片与主唱歌曲自动归档入包（HTTP/HTTPS 链接原样保留）。
2. 创作图鉴智能随包同步、四级查重防重复与显式排除：
   - 导出端：自动识别所选项目关联的图鉴卡，并允许用户额外勾选本地新增图鉴卡或显式排除；
   - 导入端：按 `id` → `cli_alias` → 归一化 `(category, title)` → 内容指纹四级查重；
     本地已有图鉴绝不重复创建并自动将项目 `atlas_recipe.card_ids` 映射到本机 ID；
     新增图鉴默认导入到本地图鉴库（含封面与媒体文件、合并分类并重建索引），支持按需排除。
3. 导入端路径自动重定位与 Zip-Slip 安全防护，支持 `rename` / `overwrite` / `skip` 冲突策略。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from models.creative_atlas_model import CreativeAtlasModel, _safe_slug
from models.gpt_image_model import (
    DEFAULT_PROJECT_NAME,
    GPT_STAGE_ASSETS,
    GPT_STAGE_KEYFRAMES,
    GPT_STAGE_SUBDIRS,
    PROJECT_INTAKE_FILENAME,
    REVIEW_NOTES_FILENAME,
    SLOTS_MANIFEST_FILENAME,
    SONG_ASSET_SUBDIR,
    GptImageModel,
    sanitize_project_folder_name,
)

PACKAGE_EXT = ".fcproj"
PACKAGE_FORMAT_VERSION = 1
PACKAGE_MANIFEST_NAME = "flowcue_package.json"
PORTABLE_ROOT_TOKEN = "__FLOWCUE_PROJ_ROOT__"

_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".flv", ".m4v"}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
_TEXT_COMPRESS_EXTS = {
    ".json", ".md", ".txt", ".csv", ".tsv", ".yaml", ".yml", ".srt", ".vtt", ".xml", ".ini",
}
_EXCLUDED_DIR_NAMES = {"返修", "已删除", "已完成", "__pycache__", ".tmp"}
_TEMP_SCRIPT_SUBDIR_NAMES = {
    "ref_shots", "shots", "frames", "keyframes_tmp", "_tmp", "_tmp_check", "tmp",
}
_SCRIPT_SUBDIR = "01_剧本与分镜"
_TASK_MANIFEST_SUBDIR = "04_FlowCue任务单"
_SPECIAL_TOP_JSONS = {
    SLOTS_MANIFEST_FILENAME,
    REVIEW_NOTES_FILENAME,
    PROJECT_INTAKE_FILENAME,
}
_MANIFEST_PATH_KEYS_LIST = {"reference_images", "image_paths", "images"}
_MANIFEST_PATH_KEYS_STR = {"output_dir", "project_dir", "image_path", "path"}
_NORM_STRIP_RE = re.compile(r"[\s\-_—–·.,，。:：;；!?！？()（）\[\]【】\"'`#]+")


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def format_bytes(num_bytes: int | float) -> str:
    n = max(0.0, float(num_bytes or 0))
    if n < 1024:
        return f"{int(n)} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    if n < 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{n / (1024 * 1024 * 1024):.2f} GB"


def _is_http_url(value: str) -> bool:
    s = str(value or "").strip().lower()
    return s.startswith("http://") or s.startswith("https://")


def _is_portable_path(value: str) -> bool:
    s = str(value or "").strip()
    return s == PORTABLE_ROOT_TOKEN or s.startswith(f"{PORTABLE_ROOT_TOKEN}/") or s.startswith(f"{PORTABLE_ROOT_TOKEN}\\")


def _compress_type_for(filename: str) -> int:
    return zipfile.ZIP_DEFLATED if Path(filename).suffix.lower() in _TEXT_COMPRESS_EXTS else zipfile.ZIP_STORED


def _is_safe_archive_member(parts: tuple[str, ...]) -> bool:
    if not parts:
        return False
    for p in parts:
        if not p or p in (".", "..") or ":" in p or p.startswith("/") or p.startswith("\\"):
            return False
    return True


def _safe_extract_path(base_dir: Path, rel_parts: tuple[str, ...]) -> Path | None:
    if not _is_safe_archive_member(rel_parts):
        return None
    base_resolved = base_dir.resolve()
    target = (base_resolved.joinpath(*rel_parts)).resolve()
    try:
        target.relative_to(base_resolved)
    except ValueError:
        return None
    if target == base_resolved:
        return None
    return target


def _to_portable_path(raw_path: str, proj_dir: Path) -> str:
    raw = str(raw_path or "").strip()
    if not raw or _is_http_url(raw) or _is_portable_path(raw):
        return raw
    try:
        proj_abs = os.path.normpath(str(proj_dir.resolve()))
        raw_abs = os.path.normpath(str(Path(raw).resolve()))
        proj_cmp = os.path.normcase(proj_abs)
        raw_cmp = os.path.normcase(raw_abs)
        if raw_cmp == proj_cmp:
            return PORTABLE_ROOT_TOKEN
        prefix = proj_cmp + os.sep
        if raw_cmp.startswith(prefix):
            rel = raw_abs[len(proj_abs) + 1:].replace("\\", "/")
            return f"{PORTABLE_ROOT_TOKEN}/{rel}"
    except Exception:
        pass
    return raw


def _from_portable_path(raw_path: str, target_proj_dir: Path) -> str:
    raw = str(raw_path or "").strip()
    if not raw or _is_http_url(raw):
        return raw
    base = target_proj_dir.resolve()
    if raw == PORTABLE_ROOT_TOKEN:
        return str(base)
    if raw.startswith(f"{PORTABLE_ROOT_TOKEN}/") or raw.startswith(f"{PORTABLE_ROOT_TOKEN}\\"):
        tail = raw[len(PORTABLE_ROOT_TOKEN) + 1:].replace("\\", "/").lstrip("/")
        if not tail:
            return str(base)
        rel_parts = tuple(p for p in tail.split("/") if p)
        safe = _safe_extract_path(base, rel_parts)
        if safe is not None:
            return str(safe)
        return str(base)
    return raw


def _short_file_sha8(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            chunk = f.read(1024 * 1024)
            if chunk:
                h.update(chunk)
        return h.hexdigest()[:8]
    except OSError:
        return uuid.uuid4().hex[:8]


def _archive_external_file(
    src_path: Path,
    rel_dest_dir: str,
    staged_extras: dict[str, Path],
    *,
    prefix_hash: bool = True,
) -> str:
    """将项目目录外的本地文件登记到 `staged_extras`（相对路径 -> 源文件）并返回可移植路径。"""
    src_resolved = src_path.resolve()
    clean_dir = rel_dest_dir.strip("/").replace("\\", "/")
    safe_name = src_resolved.name.replace("\\", "_").replace("/", "_")
    if prefix_hash:
        digest = _short_file_sha8(src_resolved)
        rel_posix = f"{clean_dir}/{digest}_{safe_name}" if clean_dir else f"{digest}_{safe_name}"
    else:
        rel_posix = f"{clean_dir}/{safe_name}" if clean_dir else safe_name
        if rel_posix in staged_extras and staged_extras[rel_posix].resolve() != src_resolved:
            digest = _short_file_sha8(src_resolved)
            rel_posix = f"{clean_dir}/{digest}_{safe_name}" if clean_dir else f"{digest}_{safe_name}"
    staged_extras[rel_posix] = src_resolved
    return f"{PORTABLE_ROOT_TOKEN}/{rel_posix}"


def _convert_export_path(
    raw_path: str,
    proj_dir: Path,
    staged_extras: dict[str, Path],
    *,
    archive_external: bool,
    ext_subdir: str = "_extra_refs",
    prefix_hash: bool = True,
) -> str:
    raw = str(raw_path or "").strip()
    if not raw or _is_http_url(raw) or _is_portable_path(raw):
        return raw
    converted = _to_portable_path(raw, proj_dir)
    if _is_portable_path(converted):
        return converted
    if archive_external:
        cand = Path(raw)
        if cand.is_file():
            try:
                return _archive_external_file(cand, ext_subdir, staged_extras, prefix_hash=prefix_hash)
            except OSError:
                pass
    return raw


def _should_skip_project_rel_path(rel_parts: tuple[str, ...], *, include_rework_archive: bool) -> bool:
    if not rel_parts:
        return True
    # Top-level special JSONs are rewritten separately with portable paths
    if len(rel_parts) == 1 and rel_parts[0] in _SPECIAL_TOP_JSONS:
        return True
    # Skip hidden temp/lock files
    if any(p.endswith(".tmp") or p.endswith(".lock") for p in rel_parts):
        return True
    # Skip excluded archive/system folders at any level
    for part in rel_parts[:-1]:
        if part in _EXCLUDED_DIR_NAMES:
            if include_rework_archive and part == "返修":
                continue
            return True
    # Inside 01_剧本与分镜/: strictly exclude all video files (incl. ref_video.mp4) and temp extraction folders
    if rel_parts[0] == _SCRIPT_SUBDIR:
        for part in rel_parts[1:-1]:
            low = part.lower()
            if low in _TEMP_SCRIPT_SUBDIR_NAMES or low.startswith(("_tmp", "tmp_", "ref_shots")):
                return True
        if Path(rel_parts[-1]).suffix.lower() in _VIDEO_EXTS:
            return True
    return False


# ──────────────────────────────── 创作图鉴四级查重引擎

def _norm_text_key(text: str) -> str:
    s = str(text or "").strip().lower()
    return _NORM_STRIP_RE.sub("", s)


def _norm_alias_key(alias: str) -> str:
    return str(alias or "").strip().lstrip("#").strip().lower()


def _card_content_fingerprint(card: dict[str, Any]) -> str:
    core = _norm_text_key(str(card.get("core_principles") or ""))
    bp = _norm_text_key(str(card.get("prompt_blueprint") or ""))
    combined = f"{core}|{bp}"
    if len(core) + len(bp) < 24:
        return ""
    return hashlib.sha256(combined.encode("utf-8")).hexdigest()


def match_local_atlas_card(
    pkg_card: dict[str, Any],
    local_cards: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, str]:
    """
    四级图鉴查重：
    1. exact `id`
    2. normalized `cli_alias`
    3. same `category` + normalized `title`
    4. normalized content fingerprint (`core_principles` + `prompt_blueprint`)
    """
    pkg_id = str(pkg_card.get("id") or "").strip()
    if pkg_id:
        for lc in local_cards:
            if str(lc.get("id") or "").strip() == pkg_id:
                return lc, "id"

    pkg_alias = _norm_alias_key(str(pkg_card.get("cli_alias") or ""))
    if pkg_alias:
        for lc in local_cards:
            if _norm_alias_key(str(lc.get("cli_alias") or "")) == pkg_alias:
                return lc, "alias"

    pkg_cat = str(pkg_card.get("category") or "").strip().lower()
    pkg_title = _norm_text_key(str(pkg_card.get("title") or ""))
    if pkg_title:
        for lc in local_cards:
            if str(lc.get("category") or "").strip().lower() == pkg_cat and _norm_text_key(str(lc.get("title") or "")) == pkg_title:
                return lc, "title"

    pkg_fp = _card_content_fingerprint(pkg_card)
    if pkg_fp:
        for lc in local_cards:
            if _card_content_fingerprint(lc) == pkg_fp:
                return lc, "content"

    return None, ""


_MATCH_REASON_LABELS = {
    "id": "ID相同",
    "alias": "别名相同",
    "title": "同类同名",
    "content": "内容指纹相同",
}


def format_match_reason(reason: str) -> str:
    return _MATCH_REASON_LABELS.get(str(reason or "").strip(), str(reason or ""))


def _extract_project_atlas_card_ids(intake: dict[str, Any] | None) -> list[str]:
    if not isinstance(intake, dict):
        return []
    rec = intake.get("atlas_recipe")
    if not isinstance(rec, dict):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for raw in (rec.get("card_ids") or []):
        cid = str(raw or "").strip()
        if cid and cid not in seen:
            seen.add(cid)
            out.append(cid)
    return out


def _dir_size_and_media_count(card_dir: Path) -> tuple[int, int]:
    total = 0
    media_cnt = 0
    if not card_dir.is_dir():
        return 0, 0
    for f in card_dir.rglob("*"):
        if not f.is_file():
            continue
        try:
            total += int(f.stat().st_size)
        except OSError:
            pass
        if "media" in f.relative_to(card_dir).parts:
            media_cnt += 1
    return total, media_cnt


# ──────────────────────────────── 导出前 JSON 可移植路径改写

def _rewrite_manifest_json_for_export(
    obj: Any,
    proj_dir: Path,
    staged_extras: dict[str, Path],
    *,
    archive_external: bool,
) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k in _MANIFEST_PATH_KEYS_LIST and isinstance(v, list):
                out[k] = [
                    _convert_export_path(
                        item, proj_dir, staged_extras, archive_external=archive_external
                    ) if isinstance(item, str) else item
                    for item in v
                ]
            elif k in _MANIFEST_PATH_KEYS_STR and isinstance(v, str):
                out[k] = _convert_export_path(
                    v, proj_dir, staged_extras, archive_external=archive_external
                )
            else:
                out[k] = _rewrite_manifest_json_for_export(
                    v, proj_dir, staged_extras, archive_external=archive_external
                )
        return out
    if isinstance(obj, list):
        return [
            _rewrite_manifest_json_for_export(
                item, proj_dir, staged_extras, archive_external=archive_external
            )
            for item in obj
        ]
    return obj


def _rewrite_manifest_json_for_import(
    obj: Any,
    target_proj_dir: Path,
    target_project_name: str,
    old_project_name: str,
) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k in _MANIFEST_PATH_KEYS_LIST and isinstance(v, list):
                out[k] = [
                    _from_portable_path(item, target_proj_dir) if isinstance(item, str) else item
                    for item in v
                ]
            elif k in _MANIFEST_PATH_KEYS_STR and isinstance(v, str):
                out[k] = _from_portable_path(v, target_proj_dir)
            elif k == "project_name" and isinstance(v, str) and (not old_project_name or v == old_project_name):
                out[k] = target_project_name
            else:
                out[k] = _rewrite_manifest_json_for_import(
                    v, target_proj_dir, target_project_name, old_project_name
                )
        return out
    if isinstance(obj, list):
        return [
            _rewrite_manifest_json_for_import(
                item, target_proj_dir, target_project_name, old_project_name
            )
            for item in obj
        ]
    return obj


def _build_portable_slots_manifest(
    model: GptImageModel,
    project_name: str,
    proj_dir: Path,
    staged_extras: dict[str, Path],
    *,
    archive_external: bool,
) -> dict[str, Any]:
    clean = sanitize_project_folder_name(project_name)
    slots: list[dict[str, Any]] = []
    for t in model.tasks:
        if sanitize_project_folder_name(t.get("project_name") or DEFAULT_PROJECT_NAME) != clean:
            continue
        item = dict(t)
        if item.get("status") == "running":
            item["status"] = "pending"
            item["assigned_client"] = ""
            item["assigned_email"] = ""
        if item.get("output_dir"):
            item["output_dir"] = _convert_export_path(
                str(item["output_dir"]), proj_dir, staged_extras, archive_external=False
            )
        if isinstance(item.get("saved_files"), list):
            item["saved_files"] = [
                _convert_export_path(str(fp), proj_dir, staged_extras, archive_external=False)
                for fp in item["saved_files"]
                if str(fp or "").strip()
            ]
        if isinstance(item.get("images"), list):
            item["images"] = [
                _convert_export_path(
                    str(fp), proj_dir, staged_extras, archive_external=archive_external, ext_subdir="_extra_refs"
                )
                for fp in item["images"]
                if str(fp or "").strip()
            ]
        slots.append(item)

    if not slots:
        mf_path = proj_dir / SLOTS_MANIFEST_FILENAME
        if mf_path.is_file():
            try:
                raw_mf = json.loads(mf_path.read_text(encoding="utf-8"))
                raw_slots = raw_mf.get("slots") if isinstance(raw_mf, dict) else []
                for s in (raw_slots or []):
                    if not isinstance(s, dict):
                        continue
                    item = dict(s)
                    if item.get("status") == "running":
                        item["status"] = "pending"
                    if item.get("output_dir"):
                        item["output_dir"] = _convert_export_path(
                            str(item["output_dir"]), proj_dir, staged_extras, archive_external=False
                        )
                    if isinstance(item.get("saved_files"), list):
                        item["saved_files"] = [
                            _convert_export_path(str(fp), proj_dir, staged_extras, archive_external=False)
                            for fp in item["saved_files"]
                            if str(fp or "").strip()
                        ]
                    if isinstance(item.get("images"), list):
                        item["images"] = [
                            _convert_export_path(
                                str(fp), proj_dir, staged_extras, archive_external=archive_external, ext_subdir="_extra_refs"
                            )
                            for fp in item["images"]
                            if str(fp or "").strip()
                        ]
                    slots.append(item)
            except Exception:
                pass

    return {
        "version": 1,
        "project_name": clean,
        "updated_at": _now_str(),
        "slots": slots,
    }


def _build_portable_review_notes(
    model: GptImageModel,
    project_name: str,
    proj_dir: Path,
) -> dict[str, Any]:
    data = model.load_project_review_notes(project_name)
    out = dict(data)
    out["project_name"] = sanitize_project_folder_name(project_name)
    items: dict[str, dict[str, Any]] = {}
    for k, v in (data.get("items") or {}).items():
        if not isinstance(v, dict):
            continue
        nv = dict(v)
        if nv.get("image_path"):
            nv["image_path"] = _to_portable_path(str(nv["image_path"]), proj_dir)
        items[str(k)] = nv
    out["items"] = items
    return out


def _build_portable_intake(
    model: GptImageModel,
    project_name: str,
    proj_dir: Path,
    staged_extras: dict[str, Path],
    *,
    archive_external: bool,
) -> dict[str, Any]:
    data = dict(model.load_project_intake(project_name) or {})
    data["project_name"] = sanitize_project_folder_name(project_name)
    # 明确排除原参考视频（ref_video.mp4），保留 ref_url 供备查
    if "ref_video_path" in data:
        data["ref_video_path"] = ""
    sa = data.get("song_asset")
    if isinstance(sa, dict) and str(sa.get("path") or "").strip():
        nsa = dict(sa)
        song_dest = f"{GPT_STAGE_SUBDIRS[GPT_STAGE_ASSETS]}/{SONG_ASSET_SUBDIR}"
        nsa["path"] = _convert_export_path(
            str(sa["path"]),
            proj_dir,
            staged_extras,
            archive_external=archive_external,
            ext_subdir=song_dest,
            prefix_hash=False,
        )
        data["song_asset"] = nsa
    return data


# ──────────────────────────────── 导出预览与执行

def collect_export_preview(
    model: GptImageModel,
    project_names: list[str],
    *,
    atlas_model: CreativeAtlasModel | None = None,
    include_rework_archive: bool = False,
) -> dict[str, Any]:
    """扫描待导出项目与本地图鉴，返回导出对话框所需的完整体检与预估体积信息。"""
    clean_names: list[str] = []
    seen_p: set[str] = set()
    for raw in (project_names or []):
        pn = sanitize_project_folder_name(raw)
        if pn and pn != DEFAULT_PROJECT_NAME and pn not in seen_p:
            seen_p.add(pn)
            clean_names.append(pn)

    atlas_configured = bool(atlas_model is not None and atlas_model.is_configured())
    local_atlas_cards: list[dict[str, Any]] = []
    if atlas_configured and atlas_model is not None:
        try:
            local_atlas_cards = atlas_model.list_cards(limit=10000)
        except Exception:
            local_atlas_cards = []

    linked_projects_by_card_id: dict[str, list[str]] = {}
    linked_atlas_order: list[str] = []
    linked_atlas_seen: set[str] = set()
    project_items: list[dict[str, Any]] = []
    total_est_bytes = 0

    for pname in clean_names:
        proj_dir = model.get_project_dir(pname)
        exists = proj_dir.is_dir()
        intake = model.load_project_intake(pname) if exists else {}
        ref_card_ids = _extract_project_atlas_card_ids(intake)
        # 将 project_intake 中的 ID / cli_alias 解析为本地规范 card_id（如果图鉴已配置）
        resolved_ref_ids: list[str] = []
        for raw_cid in ref_card_ids:
            eff_id = raw_cid
            if atlas_configured and atlas_model is not None:
                try:
                    resolved = atlas_model.resolve_card(raw_cid)
                    if resolved and resolved.get("id"):
                        eff_id = str(resolved["id"])
                except Exception:
                    pass
            resolved_ref_ids.append(eff_id)
            linked_projects_by_card_id.setdefault(eff_id, [])
            if pname not in linked_projects_by_card_id[eff_id]:
                linked_projects_by_card_id[eff_id].append(pname)
            if eff_id not in linked_atlas_seen:
                linked_atlas_seen.add(eff_id)
                linked_atlas_order.append(eff_id)

        est_bytes = 0
        script_files = 0
        assets_imgs = 0
        kf_imgs = 0
        has_song = False
        if exists:
            for f in proj_dir.rglob("*"):
                if not f.is_file():
                    continue
                rel_parts = f.relative_to(proj_dir).parts
                if _should_skip_project_rel_path(rel_parts, include_rework_archive=include_rework_archive):
                    continue
                try:
                    est_bytes += int(f.stat().st_size)
                except OSError:
                    pass
                ext_low = f.suffix.lower()
                if rel_parts[0] == _SCRIPT_SUBDIR and ext_low in (".md", ".json", ".txt"):
                    script_files += 1
                elif rel_parts[0] == GPT_STAGE_SUBDIRS[GPT_STAGE_ASSETS] and ext_low in _IMAGE_EXTS:
                    assets_imgs += 1
                elif rel_parts[0] == GPT_STAGE_SUBDIRS[GPT_STAGE_KEYFRAMES] and ext_low in _IMAGE_EXTS:
                    kf_imgs += 1

        sa = intake.get("song_asset") if isinstance(intake.get("song_asset"), dict) else {}
        if str(sa.get("path") or "").strip():
            has_song = True
            sa_p = Path(str(sa["path"]))
            if sa_p.is_file():
                try:
                    _ = sa_p.relative_to(proj_dir.resolve())
                except Exception:
                    try:
                        est_bytes += int(sa_p.stat().st_size)
                    except OSError:
                        pass

        proj_tasks = [
            t for t in model.tasks
            if sanitize_project_folder_name(t.get("project_name") or DEFAULT_PROJECT_NAME) == pname
        ]
        tasks_total = len(proj_tasks)
        tasks_done = sum(1 for t in proj_tasks if t.get("status") == "success")
        tasks_rework = sum(1 for t in proj_tasks if t.get("review_status") == "rework")
        warnings: list[str] = []
        if not exists:
            warnings.append("磁盘目录不存在")
        if tasks_rework > 0:
            warnings.append(f"存在 {tasks_rework} 条待返修")
        if tasks_total == 0 and assets_imgs == 0 and kf_imgs == 0:
            warnings.append("暂无任务与图片")

        total_est_bytes += est_bytes
        project_items.append({
            "project_name": pname,
            "project_dir": str(proj_dir),
            "exists": exists,
            "script_files": script_files,
            "assets_images": assets_imgs,
            "keyframes_images": kf_imgs,
            "tasks_total": tasks_total,
            "tasks_done": tasks_done,
            "tasks_rework": tasks_rework,
            "has_song": has_song,
            "estimated_bytes": est_bytes,
            "linked_atlas_ids": resolved_ref_ids,
            "warnings": warnings,
            "exported_at": str(intake.get("handoff_exported_at") or "").strip(),
        })

    atlas_entries: list[dict[str, Any]] = []
    if atlas_configured and atlas_model is not None:
        cat_map = {str(c.get("id")): c for c in (atlas_model.list_categories() or [])}
        for c in local_atlas_cards:
            cid = str(c.get("id") or "").strip()
            if not cid:
                continue
            cdir = Path(str(c.get("card_dir") or "")) if c.get("card_dir") else None
            c_bytes, c_media = _dir_size_and_media_count(cdir) if cdir else (0, len(c.get("media_files") or []))
            cat_id = str(c.get("category") or "")
            cat_info = cat_map.get(cat_id) or {}
            linked_projs = linked_projects_by_card_id.get(cid, [])
            atlas_entries.append({
                "id": cid,
                "title": str(c.get("title") or cid),
                "category": cat_id,
                "category_name": str(cat_info.get("name") or cat_id),
                "category_icon": str(cat_info.get("icon") or "📚"),
                "cli_alias": str(c.get("cli_alias") or "").strip(),
                "summary": str(c.get("summary") or "").strip(),
                "tags": list(c.get("tags") or []),
                "media_count": c_media,
                "size_bytes": c_bytes,
                "linked": bool(linked_projs),
                "linked_projects": linked_projs,
            })
        # 关联图鉴排在最前，其余按标题排序
        atlas_entries.sort(key=lambda x: (0 if x["linked"] else 1, x["category"], x["title"].lower()))

    return {
        "projects": project_items,
        "atlas_configured": atlas_configured,
        "atlas_cards": atlas_entries,
        "linked_atlas_ids": linked_atlas_order,
        "total_estimated_bytes": total_est_bytes,
    }


def export_gpt_projects_package(
    model: GptImageModel,
    project_names: list[str],
    dest_path: str | Path,
    *,
    atlas_model: CreativeAtlasModel | None = None,
    include_atlas_card_ids: Iterable[str] | None = None,
    excluded_atlas_card_ids: Iterable[str] | None = None,
    include_rework_archive: bool = False,
    include_extra_external_refs: bool = True,
    mark_exported: bool = True,
    app_version: str = "",
) -> dict[str, Any]:
    """将指定大任务（及所选未排除的创作图鉴卡）原子打包为 `.fcproj` 文件。"""
    clean_names: list[str] = []
    seen_p: set[str] = set()
    for raw in (project_names or []):
        pn = sanitize_project_folder_name(raw)
        if pn and pn != DEFAULT_PROJECT_NAME and pn not in seen_p:
            seen_p.add(pn)
            clean_names.append(pn)
    if not clean_names:
        raise ValueError("未选中任何可导出的大任务。")

    dest = Path(dest_path)
    if dest.suffix.lower() != PACKAGE_EXT:
        dest = dest.with_suffix(PACKAGE_EXT)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_suffix(f"{PACKAGE_EXT}.tmp")

    # 确保磁盘上的 gpt_slots_manifest.json 与内存任务一致
    try:
        model.save(sync_manifests=True, manifest_projects=clean_names)
    except Exception:
        pass

    atlas_configured = bool(atlas_model is not None and atlas_model.is_configured())
    excluded_set = {str(x).strip() for x in (excluded_atlas_card_ids or []) if str(x or "").strip()}

    # 若未显式指定 include_atlas_card_ids，则自动收集所选项目关联的图鉴卡
    if include_atlas_card_ids is None:
        raw_included: list[str] = []
        seen_inc: set[str] = set()
        for pname in clean_names:
            intake = model.load_project_intake(pname)
            for cid in _extract_project_atlas_card_ids(intake):
                if cid not in seen_inc:
                    seen_inc.add(cid)
                    raw_included.append(cid)
    else:
        raw_included = []
        seen_inc = set()
        for cid in include_atlas_card_ids:
            cs = str(cid or "").strip()
            if cs and cs not in seen_inc:
                seen_inc.add(cs)
                raw_included.append(cs)

    # 显式排除优先级最高；将别名也规范为真实 card_id 再排除
    resolved_excluded_ids: set[str] = set(excluded_set)
    effective_atlas_cards: list[dict[str, Any]] = []
    if atlas_configured and atlas_model is not None:
        for ex_raw in list(excluded_set):
            try:
                rc = atlas_model.resolve_card(ex_raw)
                if rc and rc.get("id"):
                    resolved_excluded_ids.add(str(rc["id"]))
            except Exception:
                pass
        seen_real: set[str] = set()
        for raw_cid in raw_included:
            if raw_cid in resolved_excluded_ids:
                continue
            try:
                card = atlas_model.resolve_card(raw_cid)
            except Exception:
                card = None
            if not card or not card.get("id"):
                continue
            real_id = str(card["id"])
            if real_id in resolved_excluded_ids or real_id in seen_real:
                continue
            seen_real.add(real_id)
            effective_atlas_cards.append(card)

    exported_at = _now_str()
    pkg_projects_meta: list[dict[str, Any]] = []
    pkg_atlas_meta: list[dict[str, Any]] = []
    file_count = 0

    try:
        with zipfile.ZipFile(tmp_path, "w", allowZip64=True) as zf:
            for pname in clean_names:
                proj_dir = model.get_project_dir(pname)
                staged_extras: dict[str, Path] = {}
                proj_arc_prefix = f"projects/{pname}"
                written_arcs: set[str] = set()

                def _write_arc_bytes(rel_posix: str, data_bytes: bytes, compress: int = zipfile.ZIP_DEFLATED) -> None:
                    nonlocal file_count
                    arc_name = f"{proj_arc_prefix}/{rel_posix}".replace("\\", "/")
                    if arc_name in written_arcs:
                        return
                    written_arcs.add(arc_name)
                    zf.writestr(zipfile.ZipInfo(arc_name), data_bytes, compress_type=compress)
                    file_count += 1

                def _write_arc_file(rel_posix: str, src_file: Path) -> None:
                    nonlocal file_count
                    arc_name = f"{proj_arc_prefix}/{rel_posix}".replace("\\", "/")
                    if arc_name in written_arcs:
                        return
                    written_arcs.add(arc_name)
                    zf.write(src_file, arcname=arc_name, compress_type=_compress_type_for(src_file.name))
                    file_count += 1

                # 1. 构建可移植的 3 份核心 JSON（顺便收集外部引用文件）
                slots_manifest = _build_portable_slots_manifest(
                    model, pname, proj_dir, staged_extras, archive_external=include_extra_external_refs
                )
                review_notes = _build_portable_review_notes(model, pname, proj_dir)
                intake_data = _build_portable_intake(
                    model, pname, proj_dir, staged_extras, archive_external=include_extra_external_refs
                )

                assets_imgs = 0
                kf_imgs = 0
                script_files = 0
                has_song = bool(isinstance(intake_data.get("song_asset"), dict) and intake_data["song_asset"].get("path"))

                # 2. 打包项目目录下所有非排除文件（严格跳过 ref_video.mp4 及 01_剧本与分镜/ 下所有视频）
                if proj_dir.is_dir():
                    for f in sorted(proj_dir.rglob("*"), key=lambda x: str(x).lower()):
                        if not f.is_file():
                            continue
                        rel_parts = f.relative_to(proj_dir).parts
                        if _should_skip_project_rel_path(rel_parts, include_rework_archive=include_rework_archive):
                            continue
                        rel_posix = "/".join(rel_parts)
                        ext_low = f.suffix.lower()
                        if rel_parts[0] == _SCRIPT_SUBDIR and ext_low in (".md", ".json", ".txt"):
                            script_files += 1
                        elif rel_parts[0] == GPT_STAGE_SUBDIRS[GPT_STAGE_ASSETS] and ext_low in _IMAGE_EXTS:
                            assets_imgs += 1
                        elif rel_parts[0] == GPT_STAGE_SUBDIRS[GPT_STAGE_KEYFRAMES] and ext_low in _IMAGE_EXTS:
                            kf_imgs += 1

                        if rel_parts[0] == _TASK_MANIFEST_SUBDIR and ext_low == ".json":
                            try:
                                raw_obj = json.loads(f.read_text(encoding="utf-8"))
                                rewritten = _rewrite_manifest_json_for_export(
                                    raw_obj, proj_dir, staged_extras, archive_external=include_extra_external_refs
                                )
                                _write_arc_bytes(
                                    rel_posix,
                                    json.dumps(rewritten, ensure_ascii=False, indent=2).encode("utf-8"),
                                    compress=zipfile.ZIP_DEFLATED,
                                )
                                continue
                            except Exception:
                                pass
                        _write_arc_file(rel_posix, f)

                # 3. 写入项目外引用的附加文件（外部主唱歌曲 / 外部参考图）
                for ext_rel, ext_src in sorted(staged_extras.items()):
                    if ext_src.is_file():
                        _write_arc_file(ext_rel, ext_src)

                # 4. 写入 3 份可移植核心 JSON
                _write_arc_bytes(
                    SLOTS_MANIFEST_FILENAME,
                    json.dumps(slots_manifest, ensure_ascii=False, indent=2).encode("utf-8"),
                    compress=zipfile.ZIP_DEFLATED,
                )
                _write_arc_bytes(
                    REVIEW_NOTES_FILENAME,
                    json.dumps(review_notes, ensure_ascii=False, indent=2).encode("utf-8"),
                    compress=zipfile.ZIP_DEFLATED,
                )
                _write_arc_bytes(
                    PROJECT_INTAKE_FILENAME,
                    json.dumps(intake_data, ensure_ascii=False, indent=2).encode("utf-8"),
                    compress=zipfile.ZIP_DEFLATED,
                )

                pkg_projects_meta.append({
                    "project_name": pname,
                    "script_files": script_files,
                    "assets_images": assets_imgs,
                    "keyframes_images": kf_imgs,
                    "tasks_total": len(slots_manifest.get("slots") or []),
                    "has_song": has_song,
                    "linked_atlas_ids": _extract_project_atlas_card_ids(intake_data),
                })

            # 5. 打包选中的（未被排除的）创作图鉴卡
            if atlas_configured and atlas_model is not None and effective_atlas_cards:
                cats_bytes = json.dumps(
                    atlas_model.list_categories() or [], ensure_ascii=False, indent=2
                ).encode("utf-8")
                zf.writestr(zipfile.ZipInfo("atlas/categories.json"), cats_bytes, compress_type=zipfile.ZIP_DEFLATED)
                file_count += 1
                for card in effective_atlas_cards:
                    cid = str(card["id"])
                    cdir = Path(str(card.get("card_dir") or ""))
                    if not cdir.is_dir():
                        continue
                    for f in sorted(cdir.rglob("*"), key=lambda x: str(x).lower()):
                        if not f.is_file():
                            continue
                        rel_posix = "/".join(f.relative_to(cdir).parts)
                        arc_name = f"atlas/cards/{cid}/{rel_posix}".replace("\\", "/")
                        zf.write(f, arcname=arc_name, compress_type=_compress_type_for(f.name))
                        file_count += 1
                    pkg_atlas_meta.append({
                        "id": cid,
                        "title": str(card.get("title") or cid),
                        "category": str(card.get("category") or ""),
                        "cli_alias": str(card.get("cli_alias") or "").strip(),
                        "summary": str(card.get("summary") or "").strip(),
                        "tags": list(card.get("tags") or []),
                    })

            # 6. 写入总包清单 flowcue_package.json
            pkg_manifest = {
                "format": "flowcue_gpt_project_package",
                "format_version": PACKAGE_FORMAT_VERSION,
                "app_version": str(app_version or ""),
                "exported_at": exported_at,
                "excludes_ref_video": True,
                "includes_rework_archive": bool(include_rework_archive),
                "projects": pkg_projects_meta,
                "atlas_cards": pkg_atlas_meta,
                "excluded_atlas_card_ids": sorted(resolved_excluded_ids),
            }
            zf.writestr(
                zipfile.ZipInfo(PACKAGE_MANIFEST_NAME),
                json.dumps(pkg_manifest, ensure_ascii=False, indent=2).encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )
            file_count += 1

        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    if mark_exported:
        for pname in clean_names:
            try:
                if model.get_project_dir(pname).is_dir():
                    model.save_project_intake(pname, {"handoff_exported_at": exported_at})
            except Exception:
                pass

    size_bytes = int(dest.stat().st_size) if dest.is_file() else 0
    return {
        "ok": True,
        "package_path": str(dest.resolve()),
        "size_bytes": size_bytes,
        "projects_exported": [p["project_name"] for p in pkg_projects_meta],
        "atlas_exported": [c["id"] for c in pkg_atlas_meta],
        "atlas_excluded": sorted(resolved_excluded_ids),
        "file_count": file_count,
        "exported_at": exported_at,
    }


def export_gpt_projects_individually(
    model: GptImageModel,
    project_names: list[str],
    dest_dir: str | Path,
    *,
    atlas_model: CreativeAtlasModel | None = None,
    extra_atlas_card_ids: Iterable[str] | None = None,
    excluded_atlas_card_ids: Iterable[str] | None = None,
    include_atlas: bool = True,
    include_rework_archive: bool = False,
    include_extra_external_refs: bool = True,
    mark_exported: bool = True,
    app_version: str = "",
) -> dict[str, Any]:
    """将多个大任务分别导出为 `<dest_dir>/<项目名>.fcproj` 独立工程包。"""
    out_dir = Path(dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    extra_ids = [str(x).strip() for x in (extra_atlas_card_ids or []) if str(x or "").strip()]
    excluded_set = {str(x).strip() for x in (excluded_atlas_card_ids or []) if str(x or "").strip()}
    results: list[dict[str, Any]] = []
    total_size = 0

    for raw in (project_names or []):
        pn = sanitize_project_folder_name(raw)
        if not pn or pn == DEFAULT_PROJECT_NAME:
            continue
        if not include_atlas:
            inc_ids: list[str] | None = []
        else:
            intake = model.load_project_intake(pn)
            linked = _extract_project_atlas_card_ids(intake)
            inc_ids = []
            seen_c: set[str] = set()
            for cid in linked + extra_ids:
                if cid and cid not in seen_c:
                    seen_c.add(cid)
                    inc_ids.append(cid)
        target_file = out_dir / f"{pn}{PACKAGE_EXT}"
        res = export_gpt_projects_package(
            model,
            [pn],
            target_file,
            atlas_model=atlas_model if include_atlas else None,
            include_atlas_card_ids=inc_ids,
            excluded_atlas_card_ids=excluded_set,
            include_rework_archive=include_rework_archive,
            include_extra_external_refs=include_extra_external_refs,
            mark_exported=mark_exported,
            app_version=app_version,
        )
        results.append(res)
        total_size += int(res.get("size_bytes") or 0)

    return {
        "ok": True,
        "dest_dir": str(out_dir.resolve()),
        "packages": results,
        "projects_exported": [pn for r in results for pn in (r.get("projects_exported") or [])],
        "size_bytes": total_size,
    }


# ──────────────────────────────── 导入预检与执行

def _local_project_exists(model: GptImageModel, project_name: str) -> bool:
    clean = sanitize_project_folder_name(project_name)
    if not clean:
        return False
    if clean in (model.registered_projects or []):
        return True
    if any(sanitize_project_folder_name(t.get("project_name") or "") == clean for t in model.tasks):
        return True
    try:
        if model.get_project_dir(clean).is_dir():
            return True
    except Exception:
        pass
    return False


def _pick_non_conflicting_name(model: GptImageModel, base_name: str) -> str:
    clean = sanitize_project_folder_name(base_name, default="导入项目")
    if not _local_project_exists(model, clean):
        return clean
    cand = sanitize_project_folder_name(f"{clean}_导入")
    if not _local_project_exists(model, cand):
        return cand
    idx = 2
    while True:
        cand = sanitize_project_folder_name(f"{clean}_导入{idx}")
        if not _local_project_exists(model, cand):
            return cand
        idx += 1


def inspect_gpt_project_package(
    package_path: str | Path,
    model: GptImageModel,
    *,
    atlas_model: CreativeAtlasModel | None = None,
) -> dict[str, Any]:
    """预检 `.fcproj` 工程包内容、同名冲突与图鉴查重结果（不写磁盘）。"""
    zp = Path(package_path)
    if not zp.is_file():
        raise FileNotFoundError(f"工程包文件不存在: {zp}")
    if not zipfile.is_zipfile(zp):
        raise ValueError("所选文件不是有效的 FlowCue 工程包（.fcproj）。")

    atlas_configured = bool(atlas_model is not None and atlas_model.is_configured())
    local_cards: list[dict[str, Any]] = []
    cat_map: dict[str, dict[str, Any]] = {}
    if atlas_configured and atlas_model is not None:
        try:
            local_cards = atlas_model.list_cards(limit=10000)
            cat_map = {str(c.get("id")): c for c in (atlas_model.list_categories() or [])}
        except Exception:
            local_cards = []

    with zipfile.ZipFile(zp, "r") as zf:
        names = zf.namelist()
        if PACKAGE_MANIFEST_NAME not in names:
            raise ValueError("工程包缺少 flowcue_package.json 清单文件，无法识别。")
        manifest = json.loads(zf.read(PACKAGE_MANIFEST_NAME).decode("utf-8"))
        if not isinstance(manifest, dict) or manifest.get("format") not in (None, "flowcue_gpt_project_package"):
            raise ValueError("工程包清单格式不受支持。")

        if "atlas/categories.json" in names:
            try:
                for c in (json.loads(zf.read("atlas/categories.json").decode("utf-8")) or []):
                    if isinstance(c, dict) and c.get("id") and str(c["id"]) not in cat_map:
                        cat_map[str(c["id"])] = c
            except Exception:
                pass

        proj_entries: list[dict[str, Any]] = []
        for pm in (manifest.get("projects") or []):
            if not isinstance(pm, dict):
                continue
            pname = str(pm.get("project_name") or "").strip()
            if not pname:
                continue
            proj_entries.append({
                "project_name": pname,
                "script_files": int(pm.get("script_files") or 0),
                "assets_images": int(pm.get("assets_images") or 0),
                "keyframes_images": int(pm.get("keyframes_images") or 0),
                "tasks_total": int(pm.get("tasks_total") or 0),
                "has_song": bool(pm.get("has_song", False)),
                "linked_atlas_ids": list(pm.get("linked_atlas_ids") or []),
                "exists_locally": _local_project_exists(model, pname),
            })

        # 读取包内所有 atlas/cards/<cid>/card.json 并执行四级查重
        atlas_entries: list[dict[str, Any]] = []
        seen_cids: set[str] = set()
        for nm in sorted(names):
            norm_nm = nm.replace("\\", "/")
            parts = norm_nm.split("/")
            if len(parts) == 4 and parts[0] == "atlas" and parts[1] == "cards" and parts[3] == "card.json":
                pkg_cid = parts[2]
                if pkg_cid in seen_cids:
                    continue
                seen_cids.add(pkg_cid)
                try:
                    pkg_card = json.loads(zf.read(nm).decode("utf-8"))
                except Exception:
                    continue
                if not isinstance(pkg_card, dict):
                    continue
                card_id = str(pkg_card.get("id") or pkg_cid).strip()
                cat_id = str(pkg_card.get("category") or "")
                cat_info = cat_map.get(cat_id) or {}
                media_cnt = sum(
                    1
                    for m in names
                    if m.replace("\\", "/").startswith(f"atlas/cards/{pkg_cid}/media/")
                    and not m.endswith("/")
                )
                matched, reason = (
                    match_local_atlas_card(pkg_card, local_cards) if atlas_configured else (None, "")
                )
                atlas_entries.append({
                    "id": card_id,
                    "archive_id": pkg_cid,
                    "title": str(pkg_card.get("title") or card_id),
                    "category": cat_id,
                    "category_name": str(cat_info.get("name") or cat_id),
                    "category_icon": str(cat_info.get("icon") or "📚"),
                    "cli_alias": str(pkg_card.get("cli_alias") or "").strip(),
                    "summary": str(pkg_card.get("summary") or "").strip(),
                    "tags": list(pkg_card.get("tags") or []),
                    "media_count": media_cnt,
                    "status": "exists_local" if matched is not None else "new",
                    "matched_local_id": str(matched.get("id") or "") if matched else "",
                    "matched_local_title": str(matched.get("title") or "") if matched else "",
                    "match_reason": reason,
                    "match_reason_label": format_match_reason(reason) if matched else "",
                })

    return {
        "package_path": str(zp.resolve()),
        "file_size_bytes": int(zp.stat().st_size),
        "format_version": int(manifest.get("format_version") or 1),
        "app_version": str(manifest.get("app_version") or ""),
        "exported_at": str(manifest.get("exported_at") or ""),
        "excludes_ref_video": bool(manifest.get("excludes_ref_video", True)),
        "projects": proj_entries,
        "atlas_configured": atlas_configured,
        "atlas_cards": atlas_entries,
        "atlas_new_count": sum(1 for c in atlas_entries if c["status"] == "new"),
        "atlas_existing_count": sum(1 for c in atlas_entries if c["status"] == "exists_local"),
    }


def import_gpt_projects_package(
    package_path: str | Path,
    model: GptImageModel,
    *,
    selected_project_names: Iterable[str] | None = None,
    conflict_policy: str = "rename",
    atlas_model: CreativeAtlasModel | None = None,
    import_new_atlas_card_ids: Iterable[str] | None = None,
    excluded_atlas_card_ids: Iterable[str] | None = None,
    import_atlas_enabled: bool = True,
) -> dict[str, Any]:
    """导入 `.fcproj` 工程包到本机「全自动生图」，自动重定位路径并对图鉴查重/按需新建/排除。"""
    zp = Path(package_path)
    if not zp.is_file():
        raise FileNotFoundError(f"工程包文件不存在: {zp}")
    if conflict_policy not in ("rename", "overwrite", "skip"):
        conflict_policy = "rename"

    # 确保本机总项目根目录已就绪（新电脑未设置过根目录时自动采用默认有效目录）
    if not str(model.projects_root_dir or "").strip():
        fallback_root = model._effective_root_base()
        fallback_root.mkdir(parents=True, exist_ok=True)
        model.set_projects_root_dir(fallback_root)

    excluded_set = {str(x).strip() for x in (excluded_atlas_card_ids or []) if str(x or "").strip()}
    allowed_new_set = (
        {str(x).strip() for x in import_new_atlas_card_ids if str(x or "").strip()}
        if import_new_atlas_card_ids is not None
        else None
    )

    atlas_configured = bool(atlas_model is not None and atlas_model.is_configured())
    card_id_remap: dict[str, str] = {}
    atlas_created: list[dict[str, str]] = []
    atlas_reused: list[dict[str, str]] = []
    atlas_excluded: list[str] = []
    atlas_skipped_unconfigured: list[str] = []
    projects_imported: list[dict[str, Any]] = []
    projects_skipped: list[str] = []
    warnings: list[str] = []

    with zipfile.ZipFile(zp, "r") as zf:
        all_members = zf.namelist()
        if PACKAGE_MANIFEST_NAME not in all_members:
            raise ValueError("工程包缺少 flowcue_package.json 清单文件，无法导入。")
        manifest = json.loads(zf.read(PACKAGE_MANIFEST_NAME).decode("utf-8"))
        manifest_projects = [
            str(pm.get("project_name") or "").strip()
            for pm in (manifest.get("projects") or [])
            if isinstance(pm, dict) and str(pm.get("project_name") or "").strip()
        ]
        if selected_project_names is not None:
            wanted_set = {str(x).strip() for x in selected_project_names if str(x or "").strip()}
            to_import = [pn for pn in manifest_projects if pn in wanted_set]
        else:
            to_import = list(manifest_projects)
        if not to_import:
            raise ValueError("未选择任何要导入的大任务。")

        # ── Phase A: 创作图鉴智能查重、选择性新建与排除
        pkg_card_jsons: list[tuple[str, dict[str, Any]]] = []
        for nm in sorted(all_members):
            parts = nm.replace("\\", "/").split("/")
            if len(parts) == 4 and parts[0] == "atlas" and parts[1] == "cards" and parts[3] == "card.json":
                try:
                    cobj = json.loads(zf.read(nm).decode("utf-8"))
                    if isinstance(cobj, dict):
                        pkg_card_jsons.append((parts[2], cobj))
                except Exception:
                    continue

        if pkg_card_jsons:
            if not atlas_configured or atlas_model is None:
                for arch_cid, cobj in pkg_card_jsons:
                    atlas_skipped_unconfigured.append(str(cobj.get("id") or arch_cid))
                warnings.append("本机尚未配置「创作图鉴存储目录」，已跳过包内图鉴导入（不影响图文项目导入）。")
            else:
                atlas_model.ensure_initialized()
                cards_root = atlas_model._cards_root().resolve()
                local_cards = atlas_model.list_cards(limit=10000)
                cats_merged = False

                # Pre-index archive members per card
                members_by_card: dict[str, list[zipfile.ZipInfo]] = {}
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    parts = info.filename.replace("\\", "/").split("/")
                    if len(parts) >= 4 and parts[0] == "atlas" and parts[1] == "cards":
                        members_by_card.setdefault(parts[2], []).append(info)

                for arch_cid, pkg_card in pkg_card_jsons:
                    pkg_id = str(pkg_card.get("id") or arch_cid).strip()
                    matched, reason = match_local_atlas_card(pkg_card, local_cards)
                    if matched is not None:
                        local_id = str(matched["id"])
                        card_id_remap[pkg_id] = local_id
                        card_id_remap[arch_cid] = local_id
                        atlas_reused.append({
                            "pkg_id": pkg_id,
                            "local_id": local_id,
                            "title": str(matched.get("title") or local_id),
                            "reason": reason,
                        })
                        continue

                    # 检查是否被用户排除
                    is_excluded = (
                        not import_atlas_enabled
                        or pkg_id in excluded_set
                        or arch_cid in excluded_set
                        or (
                            allowed_new_set is not None
                            and pkg_id not in allowed_new_set
                            and arch_cid not in allowed_new_set
                        )
                    )
                    if is_excluded:
                        atlas_excluded.append(pkg_id)
                        continue

                    # 合并包内自定义分类（仅在真正需要新建卡片时执行一次）
                    if not cats_merged and "atlas/categories.json" in all_members:
                        cats_merged = True
                        try:
                            extra_cats = json.loads(zf.read("atlas/categories.json").decode("utf-8"))
                            for cat in (extra_cats or []):
                                if isinstance(cat, dict) and cat.get("name"):
                                    atlas_model.add_category(
                                        str(cat["name"]),
                                        cat_id=str(cat.get("id") or ""),
                                        icon=str(cat.get("icon") or "📌"),
                                        description=str(cat.get("description") or ""),
                                    )
                        except Exception:
                            pass

                    # 避免与本地已有不同卡片目录名冲突
                    target_cid = _safe_slug(pkg_id, f"card_{uuid.uuid4().hex[:8]}")
                    if (cards_root / target_cid).exists():
                        target_cid = f"{target_cid}_{uuid.uuid4().hex[:4]}"
                    dest_card_dir = cards_root / target_cid
                    dest_card_dir.mkdir(parents=True, exist_ok=True)

                    for info in members_by_card.get(arch_cid, []):
                        parts = info.filename.replace("\\", "/").split("/")
                        sub_parts = tuple(parts[3:])
                        target_file = _safe_extract_path(dest_card_dir, sub_parts)
                        if target_file is None:
                            continue
                        target_file.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info, "r") as src_f, open(target_file, "wb") as dst_f:
                            shutil.copyfileobj(src_f, dst_f)

                    # 若目录名调整过，同步更新 card.json 的 id
                    cjson_path = dest_card_dir / "card.json"
                    if cjson_path.is_file() and target_cid != pkg_id:
                        try:
                            cobj = json.loads(cjson_path.read_text(encoding="utf-8"))
                            if isinstance(cobj, dict):
                                cobj["id"] = target_cid
                                cjson_path.write_text(json.dumps(cobj, ensure_ascii=False, indent=2), encoding="utf-8")
                        except Exception:
                            pass

                    card_id_remap[pkg_id] = target_cid
                    card_id_remap[arch_cid] = target_cid
                    atlas_created.append({
                        "pkg_id": pkg_id,
                        "local_id": target_cid,
                        "title": str(pkg_card.get("title") or target_cid),
                    })
                    new_local_copy = dict(pkg_card)
                    new_local_copy["id"] = target_cid
                    local_cards.append(new_local_copy)

                if atlas_created:
                    try:
                        atlas_model.rebuild_index()
                    except Exception as exc:
                        warnings.append(f"图鉴索引重建提示：{exc}")

        # ── Phase B: 解压大任务、重定位路径并安全注册进 GptImageModel
        members_by_proj: dict[str, list[zipfile.ZipInfo]] = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = info.filename.replace("\\", "/").split("/")
            if len(parts) >= 3 and parts[0] == "projects":
                members_by_proj.setdefault(parts[1], []).append(info)

        imported_target_names: list[str] = []
        imported_at = _now_str()
        valid_local_card_ids: set[str] = set()
        if atlas_configured and atlas_model is not None:
            try:
                valid_local_card_ids = {
                    str(c.get("id") or "") for c in (atlas_model.build_compact_index() or []) if c.get("id")
                }
            except Exception:
                valid_local_card_ids = set()

        for src_name in to_import:
            proj_members = members_by_proj.get(src_name, [])
            if not proj_members:
                warnings.append(f"工程包内未找到项目「{src_name}」的文件，已跳过。")
                continue

            exists_now = _local_project_exists(model, src_name)
            if exists_now and conflict_policy == "skip":
                projects_skipped.append(src_name)
                continue
            if exists_now and conflict_policy == "rename":
                target_name = _pick_non_conflicting_name(model, src_name)
            else:
                target_name = sanitize_project_folder_name(src_name, default="导入项目")

            target_dir = model.get_project_dir(target_name)
            target_dir.mkdir(parents=True, exist_ok=True)
            renamed = (target_name != sanitize_project_folder_name(src_name))

            for info in proj_members:
                parts = info.filename.replace("\\", "/").split("/")
                sub_parts = tuple(parts[2:])
                out_file = _safe_extract_path(target_dir, sub_parts)
                if out_file is None:
                    continue
                out_file.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src_f, open(out_file, "wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)

            # 1. 重定位 04_FlowCue任务单/*.json
            task_manifest_dir = target_dir / _TASK_MANIFEST_SUBDIR
            if task_manifest_dir.is_dir():
                for jf in task_manifest_dir.glob("*.json"):
                    try:
                        raw_obj = json.loads(jf.read_text(encoding="utf-8"))
                        rebased = _rewrite_manifest_json_for_import(raw_obj, target_dir, target_name, src_name)
                        jf.write_text(json.dumps(rebased, ensure_ascii=False, indent=2), encoding="utf-8")
                    except Exception:
                        pass

            # 2. 重定位 gpt_review_notes.json
            rn_path = target_dir / REVIEW_NOTES_FILENAME
            if rn_path.is_file():
                try:
                    rdata = json.loads(rn_path.read_text(encoding="utf-8"))
                    if isinstance(rdata, dict):
                        rdata["project_name"] = target_name
                        for iv in (rdata.get("items") or {}).values():
                            if isinstance(iv, dict) and iv.get("image_path"):
                                iv["image_path"] = _from_portable_path(str(iv["image_path"]), target_dir)
                        rdata["updated_at"] = imported_at
                        rn_path.write_text(json.dumps(rdata, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass

            # 3. 重定位 project_intake.json 并回填图鉴 ID 映射（自动剔除被排除且本地不存在的死 ID）
            intake_path = target_dir / PROJECT_INTAKE_FILENAME
            if intake_path.is_file():
                try:
                    idata = json.loads(intake_path.read_text(encoding="utf-8"))
                    if isinstance(idata, dict):
                        idata["project_name"] = target_name
                        idata["ref_video_path"] = ""
                        if isinstance(idata.get("song_asset"), dict) and idata["song_asset"].get("path"):
                            nsa = dict(idata["song_asset"])
                            nsa["path"] = _from_portable_path(str(nsa["path"]), target_dir).replace("\\", "/")
                            idata["song_asset"] = nsa
                        if isinstance(idata.get("atlas_recipe"), dict):
                            nrec = dict(idata["atlas_recipe"])
                            old_ids = [str(x).strip() for x in (nrec.get("card_ids") or []) if str(x or "").strip()]
                            new_ids: list[str] = []
                            seen_nid: set[str] = set()
                            for oid in old_ids:
                                mapped = card_id_remap.get(oid, "")
                                if mapped:
                                    if mapped not in seen_nid:
                                        seen_nid.add(mapped)
                                        new_ids.append(mapped)
                                elif atlas_configured:
                                    # 若本机已直接存在同名 ID（未被包内携带），保留它；否则已被排除，剔除死 ID
                                    if oid in valid_local_card_ids and oid not in seen_nid:
                                        seen_nid.add(oid)
                                        new_ids.append(oid)
                                else:
                                    if oid not in seen_nid:
                                        seen_nid.add(oid)
                                        new_ids.append(oid)
                            nrec["card_ids"] = new_ids
                            idata["atlas_recipe"] = nrec
                        idata["handoff_imported_at"] = imported_at
                        idata["handoff_source_project"] = src_name
                        intake_path.write_text(json.dumps(idata, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass

            # 4. 重定位 gpt_slots_manifest.json 并准备导入任务列表
            mf_path = target_dir / SLOTS_MANIFEST_FILENAME
            new_slots: list[dict[str, Any]] = []
            if mf_path.is_file():
                try:
                    mdata = json.loads(mf_path.read_text(encoding="utf-8"))
                    raw_slots = mdata.get("slots") if isinstance(mdata, dict) else []
                    for s in (raw_slots or []):
                        if not isinstance(s, dict):
                            continue
                        ns = dict(s)
                        ns["project_name"] = target_name
                        if ns.get("status") == "running":
                            ns["status"] = "pending"
                        ns["assigned_client"] = ""
                        ns["assigned_email"] = ""
                        if ns.get("output_dir"):
                            ns["output_dir"] = _from_portable_path(str(ns["output_dir"]), target_dir)
                        if isinstance(ns.get("saved_files"), list):
                            ns["saved_files"] = [
                                _from_portable_path(str(fp), target_dir)
                                for fp in ns["saved_files"]
                                if str(fp or "").strip()
                            ]
                        if isinstance(ns.get("images"), list):
                            ns["images"] = [
                                _from_portable_path(str(fp), target_dir)
                                for fp in ns["images"]
                                if str(fp or "").strip()
                            ]
                        if renamed:
                            ns["id"] = f"gpt_{uuid.uuid4().hex[:10]}"
                        new_slots.append(ns)
                except Exception:
                    new_slots = []

            # 5. 安全写入 GptImageModel
            with model._file_lock():
                model._reload_if_changed_unlocked()
                if target_name not in model.registered_projects:
                    model.registered_projects.append(target_name)
                # 清除目标项目旧槽位（rename 模式下必为空，overwrite 模式下无损替换为新导入槽位）
                model.tasks = [
                    t for t in model.tasks
                    if sanitize_project_folder_name(t.get("project_name") or DEFAULT_PROJECT_NAME) != target_name
                ]
                existing_ids = {str(t.get("id") or "") for t in model.tasks if t.get("id")}
                imported_task_count = 0
                for ns in new_slots:
                    try:
                        norm_t = model._normalize_task(ns)
                    except ValueError:
                        continue
                    if norm_t["id"] in existing_ids:
                        norm_t["id"] = f"gpt_{uuid.uuid4().hex[:10]}"
                    existing_ids.add(norm_t["id"])
                    model.tasks.append(norm_t)
                    imported_task_count += 1
                model._rebuild_task_index()
                model._dir_img_cache.clear()
                model._file_mtime_cache.clear()
                model._review_notes_cache.clear()
                model._intake_cache.clear()
                model.save(sync_manifests=True, manifest_projects=[target_name])

            imported_target_names.append(target_name)
            projects_imported.append({
                "source_name": src_name,
                "target_name": target_name,
                "project_dir": str(target_dir.resolve()),
                "tasks_imported": imported_task_count,
                "renamed": renamed,
            })

    return {
        "ok": True,
        "package_path": str(zp.resolve()),
        "projects_imported": projects_imported,
        "projects_skipped": projects_skipped,
        "atlas_created": atlas_created,
        "atlas_reused": atlas_reused,
        "atlas_excluded": atlas_excluded,
        "atlas_skipped_unconfigured": atlas_skipped_unconfigured,
        "warnings": warnings,
    }
