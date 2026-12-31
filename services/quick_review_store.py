# -*- coding: utf-8 -*-
"""
Native Quick Review (👁️ 快速审核) Data Store, Folder Scanner, & Recycle Bin Helper.

Manages:
- Scanning FlowCue project folders (`*-flow`), workspace roots (multi-suite), and arbitrary external folders.
- Reading & atomically writing `flowcue_review.json` per suite folder (with seamless backward-compatible
  fallback reading of legacy VideoKit `review.json`).
- Canonical review statuses: `approved` (通过), `rework` (待返修), `deferred` (暂缓), `rejected` (淘汰), `unreviewed` (未审).
- Cross-suite aggregation, status/text filtering, and safe Recycle Bin deletion (Win32 SHFileOperationW).
"""
from __future__ import annotations

from datetime import datetime
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any

from services.file_lock import InterProcessFileLock, lock_path_for

REVIEW_STORE_FILENAME = "flowcue_review.json"
LEGACY_REVIEW_FILENAME = "review.json"

VIDEO_EXTENSIONS = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".ts")
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")

EXCLUDED_DIR_NAMES = {
    "_auto_edit",
    "_flip_backup",
    "backup_clips",
    "已排除素材",
    "已排除",
    "返修",
    "暂缓",
    "merged_output",
    "downloads",
    "__pycache__",
    "node_modules",
    ".git",
}

STATUS_UNREVIEWED = "unreviewed"
STATUS_APPROVED = "approved"
STATUS_REWORK = "rework"
STATUS_DEFERRED = "deferred"
STATUS_REJECTED = "rejected"

VALID_STATUSES = {
    STATUS_UNREVIEWED,
    STATUS_APPROVED,
    STATUS_REWORK,
    STATUS_DEFERRED,
    STATUS_REJECTED,
}

STATUS_LABELS = {
    STATUS_UNREVIEWED: "⬜ 未审",
    STATUS_APPROVED: "✅ 通过",
    STATUS_REWORK: "🔧 待返修",
    STATUS_DEFERRED: "⏸️ 暂缓",
    STATUS_REJECTED: "✕ 淘汰",
}

_STATUS_ALIASES = {
    "": STATUS_UNREVIEWED,
    "unreviewed": STATUS_UNREVIEWED,
    "pending": STATUS_UNREVIEWED,
    "none": STATUS_UNREVIEWED,
    "未审": STATUS_UNREVIEWED,
    "未审核": STATUS_UNREVIEWED,
    "approved": STATUS_APPROVED,
    "pass": STATUS_APPROVED,
    "passed": STATUS_APPROVED,
    "ok": STATUS_APPROVED,
    "通过": STATUS_APPROVED,
    "合格": STATUS_APPROVED,
    "rework": STATUS_REWORK,
    "fix": STATUS_REWORK,
    "fail": STATUS_REWORK,
    "failed": STATUS_REWORK,
    "needs_rework": STATUS_REWORK,
    "flip": STATUS_REWORK,
    "mirror": STATUS_REWORK,
    "翻转": STATUS_REWORK,
    "左右翻转": STATUS_REWORK,
    "需翻转": STATUS_REWORK,
    "待翻转": STATUS_REWORK,
    "建议翻转": STATUS_REWORK,
    "待返修": STATUS_REWORK,
    "返修": STATUS_REWORK,
    "需返修": STATUS_REWORK,
    "需要返修": STATUS_REWORK,
    "deferred": STATUS_DEFERRED,
    "maybe": STATUS_DEFERRED,
    "hold": STATUS_DEFERRED,
    "暂缓": STATUS_DEFERRED,
    "勉强": STATUS_DEFERRED,
    "rejected": STATUS_REJECTED,
    "reject": STATUS_REJECTED,
    "delete": STATUS_REJECTED,
    "淘汰": STATUS_REJECTED,
}


def normalize_review_status(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if s in _STATUS_ALIASES:
        return _STATUS_ALIASES[s]
    raw_s = str(raw or "").strip()
    if raw_s in _STATUS_ALIASES:
        return _STATUS_ALIASES[raw_s]
    return STATUS_UNREVIEWED


def natural_sort_key(text: str) -> list:
    parts = re.split(r"(\d+)", str(text or "").lower())
    out = []
    for p in parts:
        if p.isdigit():
            out.append((0, int(p)))
        else:
            out.append((1, p))
    return out


def is_safe_local_dir(path_val: str | Path) -> bool:
    raw = str(path_val or "").strip()
    if not raw or raw.startswith(("\\\\", "//")):
        return False
    try:
        p = Path(raw)
        return p.exists() and p.is_dir() and not p.is_symlink()
    except OSError:
        return False


def is_safe_local_file(path_val: str | Path) -> bool:
    raw = str(path_val or "").strip()
    if not raw or raw.startswith(("\\\\", "//")):
        return False
    try:
        p = Path(raw)
        return p.exists() and p.is_file() and not p.is_symlink()
    except OSError:
        return False


def _should_skip_dir_name(name: str) -> bool:
    low = str(name or "").strip().lower()
    if not low or low.startswith("."):
        return True
    if low in EXCLUDED_DIR_NAMES:
        return True
    if low.startswith("审核批次"):
        return True
    return False


def _is_media_file(p: Path, include_images: bool = False) -> bool:
    if not p.is_file() or p.is_symlink() or p.name.startswith("."):
        return False
    ext = p.suffix.lower()
    if ext in VIDEO_EXTENSIONS:
        return True
    if include_images and ext in IMAGE_EXTENSIONS:
        return True
    return False


def _collect_media_files_in_suite(suite_dir: Path, include_images: bool = False) -> list[Path]:
    """Collects reviewable media files inside a single suite folder.

    For FlowCue project folders (`*-flow` or folders containing `metadata.json`), prioritizes `videos/`
    and top-level video clips while excluding `downloads/` source images and `merged_output/`.
    For general external folders, collects top-level media files (and 1-level `videos/` if present).
    """
    if not is_safe_local_dir(suite_dir):
        return []

    is_flowcue_proj = (
        suite_dir.name.lower().endswith("-flow")
        or (suite_dir / "metadata.json").is_file()
        or (suite_dir / "project_data.json").is_file()
        or is_safe_local_dir(suite_dir / "downloads" / "videos")
    )
    files: list[Path] = []
    seen: set[str] = set()

    def _add(fp: Path):
        try:
            key = os.path.normcase(str(fp.resolve()))
        except OSError:
            key = os.path.normcase(str(fp))
        if key not in seen:
            seen.add(key)
            files.append(fp)

    # Priority 1: `downloads/videos/` (standard FlowCue oral-video relocated clips folder!)
    dl_videos_sub = suite_dir / "downloads" / "videos"
    if is_safe_local_dir(dl_videos_sub):
        try:
            for item in dl_videos_sub.iterdir():
                if _is_media_file(item, include_images=False):
                    _add(item)
        except OSError:
            pass

    # Priority 2: `videos/` subfolder
    videos_sub = suite_dir / "videos"
    if is_safe_local_dir(videos_sub):
        try:
            for item in videos_sub.iterdir():
                if _is_media_file(item, include_images=(include_images and not is_flowcue_proj)):
                    _add(item)
        except OSError:
            pass

    # Priority 3: top-level files inside suite_dir
    try:
        for item in suite_dir.iterdir():
            if _is_media_file(item, include_images=(include_images and not is_flowcue_proj)):
                _add(item)
    except OSError:
        pass

    # Priority 4: Story-style or alternate clip subfolders (`视频/`, `clips/`, `segments/`)
    for alt_sub_name in ("视频", "clips", "segments"):
        alt_sub = suite_dir / alt_sub_name
        if is_safe_local_dir(alt_sub):
            try:
                for item in alt_sub.iterdir():
                    if _is_media_file(item, include_images=False):
                        _add(item)
            except OSError:
                pass

    files.sort(key=lambda fp: natural_sort_key(fp.name))
    return files


def collect_suite_reference_images(suite_dir: str | Path, *, limit: int = 12) -> list[str]:
    """Collects original character reference images inside `<suite_dir>/downloads/` (non-recursive)
    for AI visual consistency auditing (face/hair/outfit reference).
    """
    if not is_safe_local_dir(suite_dir):
        return []
    sd = Path(suite_dir).resolve()
    ref_dirs = [sd / "downloads", sd / "02_素材", sd / "assets"]
    found: list[Path] = []
    seen: set[str] = set()
    for rd in ref_dirs:
        if not is_safe_local_dir(rd):
            continue
        try:
            for item in sorted(rd.iterdir(), key=lambda p: natural_sort_key(p.name)):
                if item.is_file() and not item.is_symlink() and not item.name.startswith("."):
                    if item.suffix.lower() in IMAGE_EXTENSIONS:
                        k = os.path.normcase(str(item.resolve()))
                        if k not in seen:
                            seen.add(k)
                            found.append(item.resolve())
                            if len(found) >= limit:
                                return [str(p) for p in found]
        except OSError:
            pass
    return [str(p) for p in found]


def discover_suites_from_folder(
    folder_path: str | Path,
    *,
    include_images: bool = False,
    include_files: bool = False,
) -> list[dict[str, Any]]:
    """Discovers one or more review suites from a single project dir, workspace root, or external folder.

    Returns a list of suite dicts: `{"suite_dir": str, "suite_name": str, "is_flowcue_project": bool}`.
    When `include_files=True`, attaches `"_files": list[Path]` where media files were already scanned.
    """
    if not is_safe_local_dir(folder_path):
        return []
    root = Path(folder_path).resolve()

    # Case 1: Explicitly a FlowCue project directory (`*-flow`, `metadata.json`, `project_data.json`, or `downloads/videos`)
    if (
        root.name.lower().endswith("-flow")
        or (root / "metadata.json").is_file()
        or (root / "project_data.json").is_file()
        or is_safe_local_dir(root / "downloads" / "videos")
    ):
        return [{
            "suite_dir": str(root),
            "suite_name": root.name,
            "is_flowcue_project": True,
        }]

    # Case 2: Inspect direct media and child directories
    direct_media = _collect_media_files_in_suite(root, include_images=include_images)
    child_suites: list[dict[str, Any]] = []
    try:
        children = sorted(
            [c for c in root.iterdir() if c.is_dir() and not c.is_symlink() and not _should_skip_dir_name(c.name)],
            key=lambda p: natural_sort_key(p.name),
        )
    except OSError:
        children = []

    for child in children:
        # Don't duplicate `videos` / `clips` as a separate suite if root itself holds direct media
        if child.name.lower() in ("videos", "视频", "clips", "segments"):
            continue
        is_fc = (
            child.name.lower().endswith("-flow")
            or (child / "metadata.json").is_file()
            or (child / "project_data.json").is_file()
            or is_safe_local_dir(child / "downloads" / "videos")
        )
        c_media = _collect_media_files_in_suite(child, include_images=include_images)
        if c_media or is_fc:
            entry_d: dict[str, Any] = {
                "suite_dir": str(child.resolve()),
                "suite_name": child.name,
                "is_flowcue_project": is_fc,
            }
            if include_files:
                entry_d["_files"] = c_media
            child_suites.append(entry_d)

    suites: list[dict[str, Any]] = []
    if direct_media:
        root_entry: dict[str, Any] = {
            "suite_dir": str(root),
            "suite_name": root.name,
            "is_flowcue_project": False,
        }
        if include_files:
            root_entry["_files"] = direct_media
        suites.append(root_entry)
    suites.extend(child_suites)

    # Even if folder is currently empty (e.g. newly imported folder), return it as 1 suite so user sees it cleanly
    if not suites:
        empty_entry: dict[str, Any] = {
            "suite_dir": str(root),
            "suite_name": root.name,
            "is_flowcue_project": False,
        }
        if include_files:
            empty_entry["_files"] = []
        suites.append(empty_entry)
    return suites


def _item_key_for_file(suite_dir: Path, file_path: Path) -> str:
    try:
        rel = file_path.resolve().relative_to(suite_dir.resolve())
        return rel.as_posix()
    except Exception:
        return file_path.name


def _read_legacy_videokit_review(suite_dir: Path) -> dict[str, dict[str, Any]]:
    """Best-effort import of legacy VideoKit `review.json` statuses if present."""
    legacy_path = suite_dir / LEGACY_REVIEW_FILENAME
    if not legacy_path.is_file():
        return {}
    try:
        raw = json.loads(legacy_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict[str, dict[str, Any]] = {}
    if isinstance(raw, dict):
        # VideoKit review.json may store {items: {name: {status: ...}}} or {statuses: {path: status}} or flat map
        src_map = raw.get("items") if isinstance(raw.get("items"), dict) else (
            raw.get("statuses") if isinstance(raw.get("statuses"), dict) else raw
        )
        for k, v in src_map.items():
            if not isinstance(k, str):
                continue
            key_name = Path(k).name
            if isinstance(v, str):
                st = normalize_review_status(v)
                note = ""
            elif isinstance(v, dict):
                st = normalize_review_status(v.get("status") or v.get("state") or v.get("verdict"))
                note = str(v.get("note") or v.get("reason") or "").strip()
            else:
                continue
            if st != STATUS_UNREVIEWED or note:
                out[key_name] = {
                    "status": st,
                    "note": note,
                    "source": "legacy",
                    "updated_at": "",
                }
    return out


def load_suite_review_map(suite_dir: str | Path) -> dict[str, dict[str, Any]]:
    """Loads persisted review entries (`item_key -> {status, note, source, updated_at}`) for a suite dir."""
    sd = Path(suite_dir)
    merged: dict[str, dict[str, Any]] = {}

    # Seed with legacy VideoKit statuses (lowest priority)
    legacy = _read_legacy_videokit_review(sd)
    merged.update(legacy)

    store_path = sd / REVIEW_STORE_FILENAME
    if not store_path.is_file():
        return merged

    try:
        with InterProcessFileLock(lock_path_for(store_path), timeout=5.0):
            data = json.loads(store_path.read_text(encoding="utf-8"))
    except Exception:
        return merged

    raw_items = data.get("items") if isinstance(data, dict) else None
    if isinstance(raw_items, dict):
        for k, entry in raw_items.items():
            if not isinstance(k, str) or not isinstance(entry, dict):
                continue
            norm_k = k.replace("\\", "/").strip()
            merged[norm_k] = {
                "status": normalize_review_status(entry.get("status")),
                "note": str(entry.get("note") or "").strip(),
                "flip_suggested": bool(entry.get("flip_suggested", False)),
                "source": str(entry.get("source") or "human").strip() or "human",
                "updated_at": str(entry.get("updated_at") or "").strip(),
            }
    return merged


def save_suite_review_updates(
    suite_dir: str | Path,
    updates: list[dict[str, Any]],
    *,
    default_source: str = "human",
) -> dict[str, Any]:
    """Atomically merges a batch of review updates into `<suite_dir>/flowcue_review.json`.

    Each update dict supports:
      - `item_key` (relative posix path like `videos/01.mp4` or filename `01.mp4`) or `file_path`
      - `status` (`approved` / `rework` / `deferred` / `rejected` / `unreviewed` or Chinese aliases)
      - `note` (optional string; rework reason or remark)
      - `source` (optional `"ai"` / `"human"`)
    """
    if not is_safe_local_dir(suite_dir):
        raise ValueError(f"无效的审核目录: {suite_dir}")
    sd = Path(suite_dir).resolve()
    store_path = sd / REVIEW_STORE_FILENAME
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Fast-path canonical key lookup: avoid full recursive dir walk on every status click
    # when every update already points to an existing relative path inside `sd`.
    by_rel: dict[str, str] = {}
    by_name: dict[str, str] = {}
    need_full_scan = False
    resolved_raw_keys: list[tuple[dict[str, Any], str]] = []
    for upd in (updates or []):
        if not isinstance(upd, dict):
            continue
        raw_key = str(upd.get("item_key") or "").strip().replace("\\", "/")
        raw_fp = str(upd.get("file_path") or "").strip()
        if not raw_key and raw_fp:
            try:
                fp_obj = Path(raw_fp).resolve()
                if fp_obj.is_relative_to(sd):
                    raw_key = fp_obj.relative_to(sd).as_posix()
                else:
                    raw_key = fp_obj.name
            except Exception:
                raw_key = Path(raw_fp).name
        if not raw_key:
            continue
        resolved_raw_keys.append((upd, raw_key))
        cand_ok = False
        if not raw_key.startswith("/") and ".." not in Path(raw_key).parts:
            cand = sd / raw_key
            try:
                if cand.is_file() and cand.resolve().is_relative_to(sd):
                    by_rel[raw_key.lower()] = raw_key
                    cand_ok = True
            except OSError:
                pass
        if not cand_ok:
            need_full_scan = True

    if need_full_scan:
        existing_files = _collect_media_files_in_suite(sd, include_images=True)
        for fp in existing_files:
            rk = _item_key_for_file(sd, fp)
            by_rel[rk.lower()] = rk
            by_name.setdefault(fp.name.lower(), rk)

    saved_count = 0
    saved_items: list[dict[str, Any]] = []

    with InterProcessFileLock(lock_path_for(store_path), timeout=10.0):
        current: dict[str, Any] = {"version": 1, "updated_at": now_iso, "items": {}}
        if store_path.is_file():
            try:
                loaded = json.loads(store_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("items"), dict):
                    current["items"] = dict(loaded["items"])
            except Exception:
                pass

        items_dict: dict[str, dict[str, Any]] = current["items"]
        for upd, raw_key in resolved_raw_keys:
            # Resolve canonical key
            canon_key = by_rel.get(raw_key.lower()) or by_name.get(Path(raw_key).name.lower()) or raw_key
            prev = items_dict.get(canon_key, {}) if isinstance(items_dict.get(canon_key), dict) else {}

            raw_status_str = str(upd.get("status") or "").strip().lower()
            if "status" in upd and upd.get("status") is not None:
                status_val = normalize_review_status(upd.get("status"))
            else:
                status_val = normalize_review_status(prev.get("status"))

            if "note" in upd and upd.get("note") is not None:
                note_val = str(upd.get("note") or "").strip()
            else:
                note_val = str(prev.get("note") or "").strip()

            if "flip_suggested" in upd and upd.get("flip_suggested") is not None:
                flip_suggested = bool(upd.get("flip_suggested"))
            elif raw_status_str in ("flip", "mirror", "翻转", "左右翻转", "需翻转", "待翻转", "建议翻转"):
                flip_suggested = True
            elif status_val == STATUS_REWORK and any(
                kw in note_val for kw in ("左右翻转", "水平翻转", "镜像翻转", "建议翻转", "可翻转修复", "镜像反")
            ):
                flip_suggested = True
            elif status_val in (STATUS_APPROVED, STATUS_UNREVIEWED):
                flip_suggested = False
            else:
                flip_suggested = bool(prev.get("flip_suggested", False))

            source_val = str(upd.get("source") or default_source or "human").strip() or "human"

            # Remove stale basename duplicate if canonical key has subdir prefix (e.g. `downloads/videos/01.mp4`)
            base_only = Path(canon_key).name
            if base_only != canon_key and base_only in items_dict:
                items_dict.pop(base_only, None)

            record = {
                "status": status_val,
                "note": note_val,
                "flip_suggested": flip_suggested,
                "source": source_val,
                "updated_at": now_iso,
            }
            items_dict[canon_key] = record
            saved_count += 1
            saved_items.append({"item_key": canon_key, **record})

        current["updated_at"] = now_iso
        tmp_path = store_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp_path), str(store_path))

    return {
        "suite_dir": str(sd),
        "saved_count": saved_count,
        "saved_items": saved_items,
        "store_path": str(store_path),
    }


def parse_repeat_variant_filename(filename: str) -> tuple[str, str, str] | None:
    """Parses repeat variant filenames like '01-a.mp4', '11-后-b.mp4' -> ('01', 'a', '.mp4')."""
    p = Path(str(filename or "").strip())
    stem = p.stem.strip()
    m = re.match(r"^(.+)-([a-zA-Z])$", stem)
    if not m:
        return None
    base = m.group(1).strip()
    if not base or base.endswith("-"):
        return None
    return base, m.group(2).lower(), p.suffix


def _is_oral_segment_base(base: str) -> bool:
    return bool(re.match(r"^\d+(?:-(?:前|后)\d*)?$", str(base or "").strip()))


def collect_suite_review_items(
    suite_dir: str | Path,
    *,
    suite_name: str = "",
    include_images: bool = False,
    precollected_files: list[Path] | None = None,
) -> list[dict[str, Any]]:
    """Returns enriched review items for all media files in `suite_dir` merged with persisted review state."""
    if not is_safe_local_dir(suite_dir):
        return []
    sd = Path(suite_dir).resolve()
    sname = str(suite_name or sd.name).strip() or sd.name
    review_map = load_suite_review_map(sd)
    files = (
        list(precollected_files)
        if precollected_files is not None
        else _collect_media_files_in_suite(sd, include_images=include_images)
    )
    is_flowcue_oral = (
        sd.name.lower().endswith("-flow")
        or (sd / "metadata.json").is_file()
        or is_safe_local_dir(sd / "downloads" / "videos")
    )

    # Pre-group potential repeat variants sharing (parent_dir, base_stem_lower, ext_lower)
    repeat_groups: dict[tuple[str, str, str], list[Path]] = {}
    parsed_by_path: dict[str, tuple[str, str, str]] = {}
    for fp in files:
        if fp.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        pv = parse_repeat_variant_filename(fp.name)
        if pv is None:
            continue
        base_s, letter_s, ext_s = pv
        fkey = os.path.normcase(str(fp))
        parsed_by_path[fkey] = pv
        gkey = (os.path.normcase(str(fp.parent)), base_s.lower(), ext_s.lower())
        repeat_groups.setdefault(gkey, []).append(fp)

    out: list[dict[str, Any]] = []
    for idx, fp in enumerate(files):
        item_key = _item_key_for_file(sd, fp)
        rec = review_map.get(item_key) or review_map.get(fp.name) or {}
        try:
            st = fp.stat()
            size_bytes = int(st.st_size)
            mtime = float(st.st_mtime)
        except OSError:
            size_bytes = 0
            mtime = 0.0
        ext = fp.suffix.lower()

        fkey = os.path.normcase(str(fp))
        pv = parsed_by_path.get(fkey)
        repeat_base = ""
        repeat_letter = ""
        repeat_tag = ""
        repeat_group_size = 0
        repeat_siblings: list[str] = []
        if pv is not None:
            base_s, letter_s, ext_s = pv
            gkey = (os.path.normcase(str(fp.parent)), base_s.lower(), ext_s.lower())
            grp = repeat_groups.get(gkey) or []
            if len(grp) >= 2 or _is_oral_segment_base(base_s) or is_flowcue_oral:
                repeat_base = base_s
                repeat_letter = letter_s
                repeat_tag = f"-{letter_s}"
                repeat_group_size = len(grp)
                fp_norm = os.path.normcase(str(fp.resolve()))
                repeat_siblings = [
                    str(sf.resolve())
                    for sf in grp
                    if os.path.normcase(str(sf.resolve())) != fp_norm
                ]

        out.append({
            "index": idx,
            "suite_dir": str(sd),
            "suite_name": sname,
            "item_key": item_key,
            "file_name": fp.name,
            "file_path": str(fp.resolve()),
            "media_type": "video" if ext in VIDEO_EXTENSIONS else "image",
            "size_bytes": size_bytes,
            "mtime": mtime,
            "status": normalize_review_status(rec.get("status")),
            "note": str(rec.get("note") or "").strip(),
            "flip_suggested": bool(rec.get("flip_suggested", False)),
            "source": str(rec.get("source") or "").strip(),
            "updated_at": str(rec.get("updated_at") or "").strip(),
            "repeat_base": repeat_base,
            "repeat_letter": repeat_letter,
            "repeat_tag": repeat_tag,
            "repeat_group_size": repeat_group_size,
            "repeat_siblings": repeat_siblings,
        })
    return out


def summarize_review_items(items: list[dict[str, Any]]) -> dict[str, int]:
    counts = {
        "total": len(items),
        "flip": 0,
        STATUS_APPROVED: 0,
        STATUS_REWORK: 0,
        STATUS_DEFERRED: 0,
        STATUS_REJECTED: 0,
        STATUS_UNREVIEWED: 0,
    }
    for it in items:
        if not isinstance(it, dict):
            continue
        st = normalize_review_status(it.get("status"))
        counts[st] = counts.get(st, 0) + 1
        if bool(it.get("flip_suggested", False)):
            counts["flip"] += 1
    return counts


def filter_review_items(
    items: list[dict[str, Any]],
    *,
    status_filter: str = "all",
    query: str = "",
) -> list[dict[str, Any]]:
    sf = str(status_filter or "all").strip().lower()
    is_flip_filter = sf == "flip"
    if not is_flip_filter and sf not in ("all", "") and sf not in VALID_STATUSES:
        sf = normalize_review_status(sf)
    q = str(query or "").strip().lower()

    out: list[dict[str, Any]] = []
    for it in items:
        if is_flip_filter:
            if not bool(it.get("flip_suggested", False)):
                continue
        elif sf not in ("all", ""):
            if normalize_review_status(it.get("status")) != sf:
                continue
        if q:
            hay = " ".join([
                str(it.get("suite_name") or ""),
                str(it.get("file_name") or ""),
                str(it.get("item_key") or ""),
                str(it.get("note") or ""),
            ]).lower()
            if q not in hay:
                continue
        out.append(it)
    return out


def is_flip_only_note(note: str) -> bool:
    """Returns True if a rework note ONLY indicates mirror-flip without other visual defects."""
    s = str(note or "").strip()
    if not s:
        return True
    other_defect_kws = (
        "穿帮", "变形", "畸变", "多指", "少指", "悬空", "消失", "穿模", "穿过",
        "重合", "换装", "服装", "发型", "发色", "变脸", "脸部", "面部", "眼睛",
        "口型", "嘴型", "瞬移", "卡顿", "花屏", "黑屏", "乱码", "字幕", "观众",
        "折断", "断裂", "手串", "变大", "分身", "重影",
    )
    return not any(kw in s for kw in other_defect_kws)


def is_flip_only_item(item: dict[str, Any]) -> bool:
    """Returns True if an item is marked for flip and has NO other visual defect requiring regeneration."""
    if not isinstance(item, dict):
        return False
    return bool(item.get("flip_suggested", False)) and is_flip_only_note(str(item.get("note") or ""))


def move_file_to_rework_folder(suite_dir: str | Path, file_path: str | Path) -> tuple[bool, str, str]:
    """Moves a confirmed rework clip into `<suite_dir>/返修/` (versioned `_r1/_r2` on name collision, never deletes).
    Returns `(ok, dest_path_str, err_msg)`.
    """
    if not is_safe_local_dir(suite_dir):
        return False, "", f"无效的项目根目录: {suite_dir}"
    if not is_safe_local_file(file_path):
        return False, "", f"文件不存在或路径不安全: {file_path}"
    sd = Path(suite_dir).resolve()
    src = Path(file_path).resolve()
    rework_dir = sd / "返修"
    try:
        rework_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, "", f"无法创建「返修」目录: {exc}"

    dest = rework_dir / src.name
    round_num = 1
    while dest.exists() and dest.resolve() != src:
        dest = rework_dir / f"{src.stem}_r{round_num}{src.suffix}"
        round_num += 1

    last_err = ""
    for _ in range(6):
        try:
            src.rename(dest)
            return True, str(dest), ""
        except Exception as exc:
            last_err = str(exc)
            time.sleep(0.12)
    try:
        shutil.copy2(str(src), str(dest))
        src.unlink()
        return True, str(dest), ""
    except Exception as exc:
        last_err = str(exc)
    return False, "", f"移入「返修」目录失败: {last_err}"


def archive_rework_videos_for_suite(
    suite_dir: str | Path,
    *,
    item_keys: list[str] | None = None,
    skip_flip_only: bool = True,
) -> dict[str, Any]:
    """Moves confirmed `rework` videos in `suite_dir` into `<suite_dir>/返修/` so FlowCue's
    Project Management & Global Hosted Mode immediately recognize them as pending regeneration.

    Preserves ALL other clips' review statuses (`approved`, etc.) untouched in `flowcue_review.json`,
    resets ONLY the archived clips back to `unreviewed` (ready for next-round re-audit after regeneration),
    and appends their rework notes to `rework_history` for full audit traceability.
    """
    if not is_safe_local_dir(suite_dir):
        raise ValueError(f"无效的项目目录: {suite_dir}")
    sd = Path(suite_dir).resolve()
    items = collect_suite_review_items(sd, include_images=False)

    wanted_keys: set[str] | None = None
    if item_keys:
        wanted_keys = set()
        for raw_k in item_keys:
            rk = str(raw_k or "").strip().replace("\\", "/")
            if rk:
                wanted_keys.add(rk.lower())
                wanted_keys.add(Path(rk).name.lower())

    archived: list[dict[str, Any]] = []
    skipped_flip_only: list[dict[str, Any]] = []
    errors: list[str] = []

    for it in items:
        if normalize_review_status(it.get("status")) != STATUS_REWORK:
            continue
        ik = str(it.get("item_key") or "")
        fn = str(it.get("file_name") or "")
        if wanted_keys is not None and (ik.lower() not in wanted_keys and fn.lower() not in wanted_keys):
            continue
        if skip_flip_only and is_flip_only_item(it):
            skipped_flip_only.append({
                "item_key": ik,
                "file_name": fn,
                "note": str(it.get("note") or ""),
            })
            continue

        ok, dest_path, err = move_file_to_rework_folder(sd, it["file_path"])
        if not ok:
            errors.append(f"{fn}: {err}")
            continue
        archived.append({
            "item_key": ik,
            "file_name": fn,
            "file_stem": Path(fn).stem,
            "original_path": it["file_path"],
            "archived_path": dest_path,
            "review_note": str(it.get("note") or ""),
            "source": str(it.get("source") or ""),
        })

    # Atomically reset ONLY archived items to `unreviewed` & log into `rework_history` (never touch other clips!)
    if archived:
        store_path = sd / REVIEW_STORE_FILENAME
        now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with InterProcessFileLock(lock_path_for(store_path), timeout=10.0):
            current: dict[str, Any] = {"version": 1, "updated_at": now_iso, "items": {}, "rework_history": []}
            if store_path.is_file():
                try:
                    loaded = json.loads(store_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        current.update(loaded)
                        if not isinstance(current.get("items"), dict):
                            current["items"] = {}
                        if not isinstance(current.get("rework_history"), list):
                            current["rework_history"] = []
                except Exception:
                    pass

            items_dict: dict[str, Any] = current["items"]
            hist_list: list[dict[str, Any]] = current["rework_history"]
            for arc in archived:
                ik = arc["item_key"]
                fn = arc["file_name"]
                hist_list.append({
                    "archived_at": now_iso,
                    "item_key": ik,
                    "file_name": fn,
                    "archived_path": arc["archived_path"],
                    "note": arc["review_note"],
                })
                # Remove old rework status so newly regenerated clip arrives cleanly as `unreviewed`
                items_dict.pop(ik, None)
                items_dict.pop(fn, None)

            current["updated_at"] = now_iso
            tmp_path = store_path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp_path), str(store_path))

    return {
        "suite_dir": str(sd),
        "rework_dir": str(sd / "返修"),
        "archived_count": len(archived),
        "archived_items": archived,
        "skipped_flip_only_count": len(skipped_flip_only),
        "skipped_flip_only": skipped_flip_only,
        "errors": errors,
    }


def move_file_to_defer_folder(file_path: str | Path) -> tuple[bool, str, str]:
    """Moves a local review clip into a sibling `暂缓` folder (restoring classic manual review Defer workflow).
    Returns `(ok, dest_path_str, err_msg)`.
    """
    if not is_safe_local_file(file_path):
        return False, "", f"文件不存在或路径不安全: {file_path}"
    src = Path(file_path).resolve()
    defer_dir = src.parent / "暂缓"
    try:
        defer_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, "", f"无法创建「暂缓」目录: {exc}"

    dest = defer_dir / src.name
    suffix = 1
    while dest.exists() and dest.resolve() != src:
        dest = defer_dir / f"{src.stem}_{suffix}{src.suffix}"
        suffix += 1

    last_err = ""
    for _ in range(6):
        try:
            src.rename(dest)
            return True, str(dest), ""
        except Exception as exc:
            last_err = str(exc)
            time.sleep(0.12)
    try:
        shutil.copy2(str(src), str(dest))
        src.unlink()
        return True, str(dest), ""
    except Exception as exc:
        last_err = str(exc)
    return False, "", f"移入「暂缓」目录失败: {last_err}"


def flip_video_horizontal(file_path: str | Path, *, backup: bool = True, timeout_sec: int = 120) -> tuple[bool, str]:
    """Horizontally mirrors a video clip in-place via FFmpeg (`-vf hflip`, audio stream copy).

    Backs up the original untouched file once into `<parent>/_flip_backup/<name>` so the user can always
    recover the unflipped original even if flipped multiple times.
    """
    if not is_safe_local_file(file_path):
        return False, f"文件不存在或路径不安全: {file_path}"
    target = Path(file_path).resolve()
    if target.suffix.lower() not in VIDEO_EXTENSIONS:
        return False, f"仅支持翻转视频文件: {target.name}"

    from services.ffmpeg_helper import FFmpegHelper

    ffmpeg = FFmpegHelper.get_ffmpeg_path()
    if not ffmpeg:
        return False, "未找到 FFmpeg，无法执行左右翻转"

    tmp_out = target.with_name(f"{target.stem}.__fc_hflip_tmp__{target.suffix}")
    cflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    cmd = [
        ffmpeg,
        "-y",
        "-v", "error",
        "-i", str(target),
        "-vf", "hflip",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "17",
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        "-movflags", "+faststart",
        str(tmp_out),
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout_sec,
            creationflags=cflags,
        )
        if res.returncode != 0 or not tmp_out.is_file() or tmp_out.stat().st_size < 1024:
            err_detail = (res.stderr or "").strip()[:300]
            try:
                if tmp_out.exists():
                    tmp_out.unlink()
            except OSError:
                pass
            return False, f"FFmpeg 左右翻转失败: {err_detail or f'exit={res.returncode}'}"

        if backup:
            backup_dir = target.parent / "_flip_backup"
            try:
                backup_dir.mkdir(parents=True, exist_ok=True)
                backup_file = backup_dir / target.name
                if not backup_file.exists():
                    shutil.copy2(str(target), str(backup_file))
            except OSError:
                pass

        last_err = ""
        for _ in range(8):
            try:
                os.replace(str(tmp_out), str(target))
                return True, ""
            except Exception as exc:
                last_err = str(exc)
                time.sleep(0.15)
        try:
            if tmp_out.exists():
                tmp_out.unlink()
        except OSError:
            pass
        return False, f"替换翻转后的视频失败（可能文件正被占用）: {last_err}"
    except Exception as exc:
        try:
            if tmp_out.exists():
                tmp_out.unlink()
        except OSError:
            pass
        return False, f"左右翻转异常: {exc}"


def move_file_to_recycle_bin(file_path: str | Path) -> tuple[bool, str]:
    """Safely moves a local file to the OS Recycle Bin (Windows SHFileOperationW; never hard-deletes on Windows)."""
    if not is_safe_local_file(file_path):
        return False, f"文件不存在或路径不安全: {file_path}"
    target = str(Path(file_path).resolve())

    if sys.platform == "win32":
        try:
            class _SHFILEOPSTRUCTW(ctypes.Structure):
                _fields_ = [
                    ("hwnd", wintypes.HWND),
                    ("wFunc", wintypes.UINT),
                    ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR),
                    ("fFlags", ctypes.c_uint16),
                    ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wintypes.LPCWSTR),
                ]

            FO_DELETE = 0x0003
            FOF_SILENT = 0x0004
            FOF_NOCONFIRMATION = 0x0010
            FOF_ALLOWUNDO = 0x0040
            FOF_NOERRORUI = 0x0400

            op = _SHFILEOPSTRUCTW()
            op.hwnd = None
            op.wFunc = FO_DELETE
            op.pFrom = target + "\0\0"
            op.pTo = None
            op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
            op.fAnyOperationsAborted = False
            op.hNameMappings = None
            op.lpszProgressTitle = None

            shell32 = ctypes.windll.shell32
            res = shell32.SHFileOperationW(ctypes.byref(op))
            if res == 0 and not op.fAnyOperationsAborted and not os.path.exists(target):
                return True, ""
            return False, f"移入回收站失败 (错误码={res}，可能文件正被其他程序占用)"
        except Exception as exc:
            return False, f"移入回收站异常: {exc}"

    # Non-Windows fallback: move into sibling `.trash/` folder instead of unlinking permanently
    try:
        p = Path(target)
        trash_dir = p.parent / ".flowcue_trash"
        trash_dir.mkdir(exist_ok=True)
        dest = trash_dir / p.name
        if dest.exists():
            dest = trash_dir / f"{p.stem}_{int(datetime.now().timestamp())}{p.suffix}"
        p.rename(dest)
        return True, ""
    except Exception as exc:
        return False, str(exc)


def keep_repeat_variant_and_clean_siblings(
    suite_dir: str | Path,
    file_path: str | Path,
) -> dict[str, Any]:
    """
    保留选中的重复生成候选视频（如 `01-a.mp4`），执行：
    1. 将同目录同组的其他重复候选（如 `01-b.mp4`、`01-c.mp4`）移入系统回收站；
    2. 将本文件去掉 `-a` 后缀重命名为标准名（如 `01.mp4`），以便合并对账；
    3. 原子更新 `flowcue_review.json`：移除旧 `-a/-b/-c` 条目，标记 `01.mp4` 为 `approved`。
    """
    if not is_safe_local_dir(suite_dir):
        return {"ok": False, "kept_path": "", "kept_name": "", "removed_paths": [], "removed_count": 0, "error": f"无效的审核目录: {suite_dir}"}
    if not is_safe_local_file(file_path):
        return {"ok": False, "kept_path": "", "kept_name": "", "removed_paths": [], "removed_count": 0, "error": f"文件不存在或路径不安全: {file_path}"}

    sd = Path(suite_dir).resolve()
    src = Path(file_path).resolve()
    pv = parse_repeat_variant_filename(src.name)
    if pv is None:
        return {"ok": False, "kept_path": "", "kept_name": "", "removed_paths": [], "removed_count": 0, "error": f"文件不含重复后缀 (-a/-b/-c): {src.name}"}

    base_stem, _letter, ext = pv
    target = src.parent / f"{base_stem}{ext}"

    # 1. Discover sibling variants sharing (same dir, base_stem, ext)
    siblings: list[Path] = []
    try:
        for entry in src.parent.iterdir():
            if not entry.is_file() or entry.is_symlink():
                continue
            if entry.resolve() == src:
                continue
            epv = parse_repeat_variant_filename(entry.name)
            if epv is None:
                continue
            if epv[0].lower() == base_stem.lower() and epv[2].lower() == ext.lower():
                siblings.append(entry.resolve())
    except OSError as exc:
        return {"ok": False, "kept_path": "", "kept_name": "", "removed_paths": [], "removed_count": 0, "error": str(exc)}

    # 2. Move siblings (and any pre-existing target file) to Recycle Bin safely
    removed_paths: list[str] = []
    obsolete_keys: set[str] = {_item_key_for_file(sd, src), src.name}
    for sib in siblings:
        ok, err = move_file_to_recycle_bin(sib)
        if not ok:
            return {
                "ok": False,
                "kept_path": "",
                "kept_name": "",
                "removed_paths": removed_paths,
                "removed_count": len(removed_paths),
                "error": f"移入回收站失败 ({sib.name}): {err}",
            }
        removed_paths.append(str(sib))
        obsolete_keys.add(_item_key_for_file(sd, sib))
        obsolete_keys.add(sib.name)

    if target.exists() and target.resolve() != src:
        ok_t, err_t = move_file_to_recycle_bin(target)
        if not ok_t:
            return {
                "ok": False,
                "kept_path": "",
                "kept_name": "",
                "removed_paths": removed_paths,
                "removed_count": len(removed_paths),
                "error": f"清理旧同名文件失败 ({target.name}): {err_t}",
            }
        removed_paths.append(str(target.resolve()))

    # 3. Rename kept variant -> clean standard filename (e.g. 01-a.mp4 -> 01.mp4)
    last_err = ""
    renamed_ok = False
    for _ in range(8):
        try:
            os.replace(str(src), str(target))
            renamed_ok = True
            break
        except OSError as exc:
            last_err = str(exc)
            time.sleep(0.15)
    if not renamed_ok:
        return {
            "ok": False,
            "kept_path": "",
            "kept_name": "",
            "removed_paths": removed_paths,
            "removed_count": len(removed_paths),
            "error": f"重命名失败（可能视频正被占用）: {last_err}",
        }

    # 4. Update flowcue_review.json atomically
    kept_key = _item_key_for_file(sd, target)
    store_path = sd / REVIEW_STORE_FILENAME
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    preserved_note = ""
    try:
        with InterProcessFileLock(lock_path_for(store_path), timeout=10.0):
            current: dict[str, Any] = {"version": 1, "updated_at": now_iso, "items": {}}
            if store_path.is_file():
                try:
                    loaded = json.loads(store_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict) and isinstance(loaded.get("items"), dict):
                        current["items"] = dict(loaded["items"])
                except Exception:
                    pass
            items_dict: dict[str, dict[str, Any]] = current["items"]
            for ok_key in obsolete_keys:
                rec = items_dict.pop(ok_key, None)
                if isinstance(rec, dict) and not preserved_note and str(rec.get("note") or "").strip():
                    preserved_note = str(rec["note"]).strip()
            items_dict.pop(target.name, None) if kept_key != target.name else None
            items_dict[kept_key] = {
                "status": STATUS_APPROVED,
                "note": preserved_note,
                "flip_suggested": False,
                "source": "human",
                "updated_at": now_iso,
            }
            current["updated_at"] = now_iso
            tmp_path = store_path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp_path), str(store_path))
    except Exception as exc:
        logger.warning(f"更新 flowcue_review.json 失败: {exc}") if "logger" in globals() else None

    return {
        "ok": True,
        "kept_path": str(target.resolve()),
        "kept_name": target.name,
        "kept_item_key": kept_key,
        "removed_paths": removed_paths,
        "removed_count": len(removed_paths),
        "error": "",
    }
