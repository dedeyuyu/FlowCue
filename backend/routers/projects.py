# -*- coding: utf-8 -*-
"""
FastAPI Router for 📋 项目管理 (Project Management) in FlowCue v3.0.
Full parity:
  - Workspaces switcher + fast project list with completion/points stats
  - Per-segment table (720P vs 360P tiered points 3s=3..10s=10, 11s=12..15s=20; head-N 720P + rest 360P; multi-reference images)
  - Batch Metadata & Column Editor (Title & Note / Paragraph Script / Phone Card Preset — per-row OR full-column paste!)
  - Spreadsheet import (auto oral segmentation via ConfigManager)
  - Single-queue packed AI Select Presets + AI Title Cards (YYYY-MM-DD + auto template prefix) + per-segment AI Fix Text
  - Headless FFmpeg fast video splice (`极速合并`) + Video relocation (`归位`)
  - Unified inline Oral & Points Rules (`外观与口播规则` directly without nested sub-buttons) + Preset CRUD
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from models.config_manager import ConfigManager
from models.project_model import IMAGE_EXTENSIONS, ProjectModel
from models.storage_manager import StorageManager
from services.agy_stage_prompts import (
    STAGE_PROJECT_FIX_SEGMENT_TEXT,
    STAGE_PROJECT_SELECT_PRESETS,
    STAGE_REELS_DESIGN_TITLE_CARD,
)
from services.ffmpeg_helper import FFmpegHelper
from services.quick_review_store import move_file_to_recycle_bin
from services.text_processor import TextProcessor
from services.video_checker import VideoChecker

router = APIRouter(prefix="/api/projects", tags=["projects"])
_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


def _get_storage(ctx: CoreContext, base_path: str = "") -> StorageManager:
    bp = base_path.strip() or ctx.resolve_active_workspace_base_path()
    return StorageManager(ctx.data_dir, initial_base_path=bp or None, persist_global=False)


def _extract_template_prefix(project_name: str) -> str:
    """Extracts canonical Canva template prefix (`某某-某某`) from project folder/col1 name."""
    raw = str(project_name or "").strip()
    raw = re.sub(r"^\d+_", "", raw)
    raw = re.sub(r"-flow$", "", raw, flags=re.IGNORECASE)
    parts = [p.strip() for p in raw.split("-") if p.strip()]
    if len(parts) >= 2:
        return f"{parts[0]}-{parts[1]}"
    return parts[0] if parts else raw


def _serialize_project_summary(proj_entry: dict[str, Any], cm: ConfigManager, base_path: str) -> dict[str, Any]:
    pdir = Path(proj_entry["path"])
    pm = ProjectModel(pdir)
    segs = pm.spanish_segments or []
    videos_dir = pdir / "downloads" / "videos"
    completed = 0
    total_pts = 0
    p360_count = 0
    default_model = getattr(cm, "default_video_model", ConfigManager.DEFAULT_VIDEO_MODEL)

    for idx, seg in enumerate(segs):
        sk = ProjectModel.get_segment_key(seg, idx)
        vp = videos_dir / f"{sk}.mp4"
        if vp.is_file() and vp.stat().st_size > 0:
            completed += 1
        eff_res = ConfigManager.resolve_segment_resolution(seg, idx, project_model=pm, config_manager=cm)
        if eff_res == "360p":
            p360_count += 1
        dur = int(seg.get("duration") or 6)
        total_pts += int(cm.get_points_for_duration(dur, model=default_model, resolution=eff_res))

    downloads_dir = pdir / "downloads"
    img_count = 0
    if downloads_dir.is_dir():
        try:
            img_count = sum(1 for f in downloads_dir.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS)
        except OSError:
            img_count = 0

    return {
        "id": pm.project_id or pdir.name,
        "path": str(pdir.resolve()),
        "index": pm.index,
        "col1_name": pm.col1_name or proj_entry.get("col1") or pdir.name,
        "col7_notes": pm.col7_notes or "",
        "segment_count": len(segs),
        "completed_count": completed,
        "missing_count": max(0, len(segs) - completed),
        "total_points": total_pts,
        "p360_count": p360_count,
        "image_count": img_count,
        "selected_template_id": pm.selected_template_id or "",
        "selected_motion_id": pm.selected_motion_id or "",
        "selected_resolution": pm.selected_resolution or "",
        "head_720p_count": pm.head_720p_count,
        "title_brief": pm.title_brief or "",
        "phone_card_name": pm.phone_card_name or "",
        "spanish_text": pm.spanish_text or "",
        "chinese_text": pm.chinese_text or "",
        "custom_srt_text": pm.custom_srt_text or "",
        "template_prefix": _extract_template_prefix(pm.col1_name or pm.project_id),
    }


def _serialize_rules(cm: ConfigManager) -> dict[str, Any]:
    return {
        "base_path": str(getattr(cm, "base_path", "") or ""),
        "default_video_model": getattr(cm, "default_video_model", ConfigManager.DEFAULT_VIDEO_MODEL),
        "default_generation_mode": getattr(cm, "default_generation_mode", "VIDEO_FRAMES"),
        "default_aspect_ratio": getattr(cm, "default_aspect_ratio", "9:16"),
        "default_video_resolution": getattr(cm, "default_video_resolution", "720p"),
        "default_head_720p_count": int(getattr(cm, "default_head_720p_count", 3) or 3),
        "enable_end_frame": bool(getattr(cm, "enable_end_frame", False)),
        "max_batch_points": int(getattr(cm, "max_batch_points", 50) or 50),
        "max_subtasks_per_batch": int(getattr(cm, "max_subtasks_per_batch", 10) or 10),
        "min_segment_chars": int(getattr(cm, "min_segment_chars", 45) or 45),
        "edge_extra_duration": int(getattr(cm, "edge_extra_duration", 1) or 1),
        "task_interval": int(getattr(cm, "task_interval", 5) or 5),
        "char_duration_rules": cm.get_char_duration_rules(),
        "duration_points_rules": cm.get_duration_points_rules(),
        "duration_points_rules_360p": cm.get_duration_points_rules_360p(),
        "title_cards_output_dir": str(getattr(cm, "reels_title_cards_dir", "") or ""),
        "phone_cards_dir": str(getattr(cm, "reels_phone_cards_dir", "") or ""),
    }


class SwitchWorkspaceReq(BaseModel):
    base_path: str


class ProjectDetailSaveReq(BaseModel):
    path: str
    fields: dict[str, Any] = Field(default_factory=dict)
    auto_recalc: bool = True
    strip_punctuation: bool = False


class ResolutionRuleReq(BaseModel):
    project_paths: list[str] = Field(default_factory=list)
    rule: str = "720p"  # "720p" | "360p" | "head_720p" | ""
    head_720p_count: int = 3
    clear_segment_overrides: bool = True


class BatchMetadataReq(BaseModel):
    updates: list[dict[str, Any]] = Field(default_factory=list)


class ImportProjectsReq(BaseModel):
    text: str = ""
    html: str = ""
    base_path: str = ""
    use_import_columns: bool | None = None
    auto_download_links: bool = True


class ProjectPathsReq(BaseModel):
    project_paths: list[str] = Field(default_factory=list)


class AiFixSegmentReq(BaseModel):
    project_path: str
    segment_index: int = -1
    segment_indices: list[int] = Field(default_factory=list)
    reason: str = ""
    user_note: str = ""


class PresetSaveReq(BaseModel):
    kind: str = "template"  # "template" | "motion"
    id: str = ""
    name: str
    content: str
    color: str = ""
    group: str = ""


class PresetDeleteReq(BaseModel):
    kind: str = "template"
    id: str


@router.get("/overview")
async def get_overview(request: Request, base_path: str = "") -> dict[str, Any]:
    ctx = _ctx(request)

    def _build():
        ctx.config_manager.load()
        ctx.template_manager.load_all()
        ctx.sync_authorized_roots()
        active_bp = base_path.strip() or ctx.resolve_active_workspace_base_path()
        sm = _get_storage(ctx, active_bp)
        raw_list = sm.list_projects()
        projects = [_serialize_project_summary(p, ctx.config_manager, active_bp) for p in raw_list]
        raw_ws = list(getattr(ctx.config_manager, "project_workspaces", None) or getattr(ctx.config_manager, "workspaces", None) or [])
        workspaces: list[dict[str, Any]] = []
        for idx_w, w in enumerate(raw_ws):
            if not isinstance(w, dict):
                continue
            wc = dict(w)
            if not str(wc.get("id") or "").strip():
                wc["id"] = "ws_default" if idx_w == 0 else f"ws_{idx_w}"
            workspaces.append(wc)
        if active_bp and not any(os.path.normcase(str(w.get("base_path") or w.get("path") or "")) == os.path.normcase(active_bp) for w in workspaces):
            workspaces.insert(0, {"id": "ws_default", "name": Path(active_bp).name or "默认工作区", "base_path": active_bp})
        active_ws_id = str(getattr(ctx.config_manager, "active_workspace_id", "") or "")
        if not active_ws_id and workspaces:
            active_ws_id = str(workspaces[0].get("id") or "ws_default")
        return {
            "base_path": active_bp,
            "active_workspace_id": active_ws_id,
            "workspaces": workspaces,
            "projects": projects,
            "templates": list(ctx.template_manager.templates or []),
            "motions": list(ctx.template_manager.motions or []),
            "rules": _serialize_rules(ctx.config_manager),
        }

    return await asyncio.to_thread(_build)


@router.post("/workspace")
async def switch_workspace(req: SwitchWorkspaceReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    bp = str(Path(req.base_path.strip()).resolve()) if req.base_path.strip() else ""
    if not bp or not os.path.isdir(bp):
        raise HTTPException(status_code=400, detail="无效的工作区目录路径")
    cm = ctx.config_manager
    cm.load()
    ws_list = list(getattr(cm, "project_workspaces", None) or [])
    active_id = str(getattr(cm, "active_workspace_id", "") or "")
    norm_bp = os.path.normcase(os.path.abspath(bp))
    for w in ws_list:
        if not isinstance(w, dict):
            continue
        wid = str(w.get("id") or "")
        wbp = str(w.get("base_path") or "").strip()
        if wid and wid != active_id and wbp and os.path.normcase(os.path.abspath(wbp)) == norm_bp:
            raise HTTPException(
                status_code=409,
                detail=f"该目录已被工作区【{w.get('name') or wid}】使用，请选择独立目录或直接切换该工作区",
            )
    updated_active = False
    for w in ws_list:
        if isinstance(w, dict) and str(w.get("id") or "") == active_id:
            w["base_path"] = bp
            updated_active = True
            break
    if updated_active:
        cm.project_workspaces = ws_list
    cm.base_path = bp
    cm.save()
    sm = StorageManager(ctx.data_dir, persist_global=True)
    sm.set_base_path(bp)
    ctx.config_manager.load()
    ctx.path_guard.register_root(bp, persist=True, source="workspace")
    return {"ok": True, "base_path": bp}


@router.get("/detail")
async def get_project_detail(request: Request, path: str = Query(..., min_length=1)) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, resolved, err_p = ctx.path_guard.is_allowed_path(path)
    if not ok_p or resolved is None or not resolved.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _load():
        from services.batch_planner import compose_segment_final_prompt

        ctx.config_manager.load()
        ctx.template_manager.load_all()
        tpl_map = {str(t.get("id") or ""): str(t.get("content") or "") for t in (ctx.template_manager.templates or []) if isinstance(t, dict)}
        mot_map = {str(m.get("id") or ""): str(m.get("content") or "") for m in (ctx.template_manager.motions or []) if isinstance(m, dict)}
        pm = ProjectModel(resolved)
        dl_dir = resolved / "downloads"
        vid_dir = dl_dir / "videos"
        images: list[dict[str, str]] = []
        if dl_dir.is_dir():
            for f in sorted(dl_dir.iterdir(), key=lambda x: x.name):
                if f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS:
                    images.append({"name": f.name, "path": str(f.resolve())})

        default_model = getattr(ctx.config_manager, "default_video_model", ConfigManager.DEFAULT_VIDEO_MODEL)
        segs_out: list[dict[str, Any]] = []
        for idx, seg in enumerate(pm.spanish_segments or []):
            sk = ProjectModel.get_segment_key(seg, idx)
            vpath = vid_dir / f"{sk}.mp4"
            has_vid = vpath.is_file() and vpath.stat().st_size > 0
            eff_res = ConfigManager.resolve_segment_resolution(seg, idx, project_model=pm, config_manager=ctx.config_manager)
            dur = int(seg.get("duration") or 6)
            pts = int(ctx.config_manager.get_points_for_duration(dur, model=default_model, resolution=eff_res))
            eff_tpl_id = str(seg.get("template_id") or pm.selected_template_id or "")
            eff_mot_id = str(seg.get("motion_id") or pm.selected_motion_id or "")
            clean_txt = TextProcessor.remove_punctuation(str(seg.get("text") or "")).strip() or str(seg.get("text") or "").strip()
            final_prompt = compose_segment_final_prompt(
                seg,
                tpl_map.get(eff_tpl_id, ""),
                mot_map.get(eff_mot_id, ""),
                clean_txt,
            )
            s_copy = dict(seg)
            s_copy["index"] = idx
            s_copy["segment_key"] = sk
            s_copy["has_video"] = has_vid
            s_copy["video_path"] = str(vpath.resolve()) if has_vid else ""
            s_copy["effective_resolution"] = eff_res
            s_copy["points"] = pts
            s_copy["final_prompt"] = final_prompt
            s_copy["reference_images"] = ProjectModel.get_segment_reference_images(seg)
            segs_out.append(s_copy)

        return {
            "path": str(resolved),
            "project_id": pm.project_id,
            "index": pm.index,
            "col1_name": pm.col1_name,
            "col7_notes": pm.col7_notes,
            "google_drive_url": pm.google_drive_url,
            "chinese_text": pm.chinese_text,
            "spanish_text": pm.spanish_text,
            "selected_template_id": pm.selected_template_id,
            "selected_motion_id": pm.selected_motion_id,
            "selected_voice": pm.selected_voice,
            "selected_voice_style": pm.selected_voice_style,
            "selected_resolution": pm.selected_resolution,
            "head_720p_count": pm.head_720p_count,
            "enable_end_frame": pm.enable_end_frame,
            "title_brief": pm.title_brief,
            "title_spoken_text": pm.title_spoken_text,
            "title_card_path": pm.title_card_path,
            "phone_card_name": pm.phone_card_name,
            "phone_card_path": pm.phone_card_path,
            "phone_card_start_sec": pm.phone_card_start_sec,
            "custom_srt_text": pm.custom_srt_text,
            "images": images,
            "segments": segs_out,
        }

    return await asyncio.to_thread(_load)


@router.put("/detail")
async def save_project_detail(req: ProjectDetailSaveReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, resolved, err_p = ctx.path_guard.is_allowed_path(req.path)
    if not ok_p or resolved is None or not resolved.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _save():
        pm = ProjectModel(resolved)
        f = req.fields or {}
        scalar_fields = (
            "col1_name", "col7_notes", "google_drive_url", "chinese_text", "spanish_text",
            "selected_template_id", "selected_motion_id", "selected_voice", "selected_voice_style",
            "selected_resolution", "head_720p_count", "enable_end_frame", "custom_srt_text",
            "title_brief", "title_spoken_text", "title_card_path", "title_card_end_sec",
            "phone_card_name", "phone_card_path", "phone_card_start_sec",
        )
        for k in scalar_fields:
            if k in f:
                setattr(pm, k, f[k])

        if "spanish_segments" in f and isinstance(f["spanish_segments"], list):
            ctx.config_manager.load()
            clean_segs = []
            for idx, seg in enumerate(f["spanish_segments"]):
                if not isinstance(seg, dict):
                    continue
                s = {k: v for k, v in seg.items() if k not in ("index", "has_video", "video_path", "effective_resolution", "points")}
                if req.auto_recalc and "text" in s:
                    raw_t = str(s.get("text") or "")
                    if req.strip_punctuation:
                        raw_t = TextProcessor.remove_punctuation(raw_t).strip()
                    s["text"] = raw_t
                    s["length"] = len(raw_t)
                    if not s.get("duration_locked") and raw_t:
                        try:
                            s["duration"] = int(ctx.config_manager.get_duration_for_length(len(raw_t)))
                        except Exception:
                            pass
                clean_segs.append(s)
            pm.spanish_segments = clean_segs
            pm.spanish_text = " ".join(str(s.get("text") or "").strip() for s in clean_segs if str(s.get("text") or "").strip())

        pm.save()
        return True

    await asyncio.to_thread(_save)
    return {"ok": True}


@router.post("/apply-resolution-rule")
async def apply_resolution_rule(req: ResolutionRuleReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    rule = ConfigManager.normalize_video_resolution(req.rule, allow_empty=True, allow_head_rule=True, default="720p")
    head_n = max(0, min(100, int(req.head_720p_count or 3)))
    updated = 0

    def _apply():
        nonlocal updated
        for p in req.project_paths:
            ok_p, res, _ = ctx.path_guard.is_allowed_path(p)
            if not ok_p or res is None or not res.is_dir():
                continue
            pm = ProjectModel(res)
            pm.selected_resolution = rule
            pm.head_720p_count = head_n
            if req.clear_segment_overrides:
                for seg in pm.spanish_segments or []:
                    if isinstance(seg, dict):
                        seg.pop("resolution", None)
            pm.save()
            updated += 1

    await asyncio.to_thread(_apply)
    return {"ok": True, "updated_projects": updated, "rule": rule, "head_720p_count": head_n}


@router.post("/batch-metadata")
async def batch_update_metadata(req: BatchMetadataReq, request: Request) -> dict[str, Any]:
    """Updates Title & Note, Paragraph Script (auto re-segment if changed), and Phone Card Preset across N projects."""
    ctx = _ctx(request)

    def _run():
        from services.reels_card_helper import extract_title_spoken_text, resolve_phone_card_file

        ctx.config_manager.load()
        phone_cards_dir = str(getattr(ctx.config_manager, "reels_phone_cards_dir", "") or "").strip()
        updated = 0
        for row in req.updates or []:
            raw_p = str(row.get("path") or "").strip()
            ok_p, res, _ = ctx.path_guard.is_allowed_path(raw_p)
            if not ok_p or res is None or not res.is_dir():
                continue
            pm = ProjectModel(res)
            changed = False
            for fld in ("title_brief", "phone_card_name", "col7_notes", "chinese_text", "custom_srt_text"):
                if fld in row and row[fld] is not None:
                    setattr(pm, fld, str(row[fld]))
                    changed = True
            if "title_brief" in row and row["title_brief"] is not None:
                tb = str(row["title_brief"]).strip()
                pm.title_spoken_text = extract_title_spoken_text(tb) if tb else ""
            if "phone_card_name" in row and row["phone_card_name"] is not None:
                pc = str(row["phone_card_name"]).strip()
                pm.phone_card_path = resolve_phone_card_file(pc, phone_cards_dir) if pc else ""
            if "spanish_text" in row and row["spanish_text"] is not None:
                new_es = str(row["spanish_text"]).strip()
                if new_es != (pm.spanish_text or "").strip():
                    pm.spanish_text = new_es
                    if bool(row.get("resegment", False)) and new_es:
                        segs = ctx.config_manager.segment_foreign_oral_script(new_es)
                        pm.spanish_segments = [
                            {"text": s["text"], "length": len(s["text"]), "duration": int(s.get("duration") or 6)}
                            for s in segs
                        ]
                    changed = True
            if changed:
                pm.save()
                updated += 1
        return updated

    cnt = await asyncio.to_thread(_run)
    return {"ok": True, "updated_count": cnt}


@router.post("/import")
async def import_projects(req: ImportProjectsReq, request: Request) -> dict[str, Any]:
    """Creates new FlowCue oral-video project folders from HTML tables or quoted multiline TSV rows."""
    from backend.routers.projects_ext import parse_clipboard_grid
    from services.reels_card_helper import extract_title_spoken_text, resolve_phone_card_file

    ctx = _ctx(request)
    raw_text = str(req.text or "").strip()
    raw_html = str(req.html or "").strip()
    if not raw_text and not raw_html:
        raise HTTPException(status_code=400, detail="导入内容不能为空")

    def _do_import():
        ctx.config_manager.load()
        sm = _get_storage(ctx, req.base_path)
        if not sm.base_path or not sm.base_path.is_dir():
            raise ValueError("尚未设置有效的工作区存储路径")
        existing = sm.list_projects()
        next_idx = max([int(p.get("index_str") or 0) for p in existing if str(p.get("index_str") or "").isdigit()] + [0]) + 1
        cols_cfg = list(getattr(ctx.config_manager, "import_columns", None) or ConfigManager.DEFAULT_IMPORT_COLUMNS)
        phone_cards_dir = str(getattr(ctx.config_manager, "reels_phone_cards_dir", "") or "").strip()
        grid = parse_clipboard_grid(raw_text, raw_html)
        created: list[str] = []

        for row_idx, row in enumerate(grid):
            first_txt = row[0]["text"].strip() if row else ""
            if row_idx == 0 and any(h in first_txt for h in ("项目名", "名称", "标题", "编号")):
                continue

            use_cfg = req.use_import_columns if req.use_import_columns is not None else (bool(raw_html) or len(row) >= 6)
            name = ""
            chinese = ""
            spanish = ""
            link = ""
            title_brief = ""
            phone_card = ""
            notes = ""
            custom_srt = ""

            if use_cfg:
                for i, ctype in enumerate(cols_cfg):
                    if i >= len(row) or ctype == "empty":
                        continue
                    cell = row[i]
                    val = (cell["href"] if ctype == "link" and cell["href"] else cell["text"]).strip()
                    if not val:
                        continue
                    if ctype == "name":
                        if not name:
                            name = val
                        else:
                            notes = val
                    elif ctype == "chinese":
                        chinese = val
                    elif ctype == "original":
                        spanish = val
                    elif ctype == "link":
                        link = val
                    elif ctype == "srt_lines":
                        custom_srt = val
                    elif ctype == "title":
                        title_brief = val
                    elif ctype == "phone":
                        phone_card = val
                    elif ctype == "notes":
                        notes = val
            else:
                name = row[0]["text"].strip() if len(row) >= 1 else ""
                spanish = row[1]["text"].strip() if len(row) >= 2 else ""
                title_brief = row[2]["text"].strip() if len(row) >= 3 else ""
                phone_card = row[3]["text"].strip() if len(row) >= 4 else ""
                notes = row[4]["text"].strip() if len(row) >= 5 else ""

            if not name:
                name = f"项目_{next_idx:02d}"

            pdir, _dir_name = sm.create_project_dir(next_idx, name, notes[:20])
            (pdir / "downloads" / "videos").mkdir(parents=True, exist_ok=True)
            pm = ProjectModel(pdir)
            pm.index = next_idx
            pm.col1_name = name
            pm.col7_notes = notes
            pm.google_drive_url = link
            pm.chinese_text = chinese
            pm.title_brief = title_brief
            if title_brief:
                pm.title_spoken_text = extract_title_spoken_text(title_brief)
            pm.phone_card_name = phone_card
            if phone_card:
                pm.phone_card_path = resolve_phone_card_file(phone_card, phone_cards_dir)
            pm.custom_srt_text = custom_srt
            pm.spanish_text = spanish
            if spanish:
                segs = ctx.config_manager.segment_foreign_oral_script(spanish)
                pm.spanish_segments = [
                    {"text": s["text"], "length": len(s["text"]), "duration": int(s.get("duration") or 6)}
                    for s in segs
                ]
            pm.save()
            created.append(str(pdir))
            if req.auto_download_links and pm.google_drive_url.strip():
                download_targets.append((pdir, pm.google_drive_url.strip()))
            next_idx += 1
        return created, download_targets

    download_targets: list[tuple[Path, str]] = []
    try:
        created, dl_targets = await asyncio.to_thread(_do_import)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    download_jobs: list[dict[str, Any]] = []
    if dl_targets:
        from backend.routers.project_media import enqueue_project_download

        for pdir, url_text in dl_targets:
            res = enqueue_project_download(ctx, pdir, url_text, auto_rename=True)
            if res.get("ok"):
                download_jobs.append({"project_path": str(pdir), "job_id": res["job_id"], "entry_count": res["entry_count"]})
    return {"ok": True, "created_count": len(created), "paths": created, "download_jobs": download_jobs}


@router.post("/delete")
async def delete_projects(req: ProjectPathsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    deleted = 0
    errors: list[str] = []
    for raw_p in req.project_paths or []:
        ok_p, res, err_p = ctx.path_guard.is_allowed_path(raw_p)
        if not ok_p or res is None or not res.is_dir():
            errors.append(err_p or f"无效路径: {raw_p}")
            continue
        ok, err = await asyncio.to_thread(move_file_to_recycle_bin, res)
        if ok:
            deleted += 1
        else:
            errors.append(f"{res.name}: {err}")
    return {"ok": True, "deleted": deleted, "errors": errors}


@router.post("/relocate")
async def relocate_videos(req: ProjectPathsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _reloc():
        bp = ctx.resolve_active_workspace_base_path()
        paths = req.project_paths
        if not paths:
            sm = _get_storage(ctx, bp)
            paths = [p["path"] for p in sm.list_projects()]
        moved_total = 0
        for raw_p in paths:
            ok_p, res, _ = ctx.path_guard.is_allowed_path(raw_p)
            if not ok_p or res is None or not res.is_dir():
                continue
            pm = ProjectModel(res)
            rep = VideoChecker.check_project_videos(pm, res, base_storage_path=bp)
            r_res = VideoChecker.relocate_found_videos(rep)
            moved_total += int(r_res.get("moved_count") or 0) if isinstance(r_res, dict) else 0
        return moved_total

    moved = await asyncio.to_thread(_reloc)
    return {"ok": True, "moved_count": moved}


@router.post("/splice")
async def splice_projects(req: ProjectPathsReq, request: Request) -> dict[str, Any]:
    """Upgraded splice delegating to `VideoSpliceService` (cut-points, 60-char safe stem, SRT + manifest, preserves 16:9)."""
    from backend.routers.video_compare import splice_single_project_real

    ctx = _ctx(request)
    if not FFmpegHelper.get_ffmpeg_path():
        raise HTTPException(status_code=500, detail="未找到 FFmpeg，无法执行极速合并")

    valid_dirs: list[Path] = []
    for raw_p in req.project_paths or []:
        ok_p, res, _ = ctx.path_guard.is_allowed_path(raw_p)
        if ok_p and res and res.is_dir():
            valid_dirs.append(res)
    if not valid_dirs:
        raise HTTPException(status_code=400, detail="请先勾选至少一个项目")

    outputs: list[str] = []
    errors: list[str] = []
    for pdir in valid_dirs:
        ok, info = await asyncio.to_thread(splice_single_project_real, ctx, pdir)
        if ok:
            outputs.append(str(info.get("output_video_path") or ""))
        else:
            errors.append(f"{pdir.name}: {info.get('error') or info}")
    return {"ok": len(errors) == 0, "merged_count": len(outputs), "outputs": outputs, "errors": errors}


@router.post("/ai-select-presets")
async def ai_select_presets(req: ProjectPathsReq, request: Request) -> dict[str, Any]:
    """Packs ALL selected projects into ONE single AI queue job aligned with `agy_stage_prompts.py`."""
    ctx = _ctx(request)
    valid = [p for p in (req.project_paths or []) if os.path.isdir(p)]
    if not valid:
        raise HTTPException(status_code=400, detail="请先勾选至少一个大任务")
    projects_meta = []
    for p in valid:
        pdir = Path(p).resolve()
        pm = ProjectModel(pdir)
        projects_meta.append({
            "project_id": pm.project_id or pdir.name,
            "project_dir": str(pdir),
        })
    ws_id = ctx.resolve_active_workspace_base_path()
    sig = hashlib.sha1("|".join(sorted(valid)).encode("utf-8")).hexdigest()[:10]
    first_meta = projects_meta[0]
    snap = ctx.agy_runner.submit_stage(
        STAGE_PROJECT_SELECT_PRESETS,
        first_meta["project_id"] if len(projects_meta) == 1 else f"AI选预设 ({len(projects_meta)}个任务打包)",
        project_dir=first_meta["project_dir"] if len(projects_meta) == 1 else str(Path(valid[0]).parent),
        context={
            "workspace_id": ws_id,
            "project_id": first_meta["project_id"],
            "projects": projects_meta,
            "project_paths": valid,
            "batch_dedup_key": f"select_presets_{sig}",
        },
    )
    return {"ok": True, "job": snap}


@router.post("/ai-title-cards")
async def ai_title_cards(req: ProjectPathsReq, request: Request) -> dict[str, Any]:
    """Packs ALL selected projects (with non-empty title_brief) into ONE AI job aligned with `agy_stage_prompts.py`."""
    from services.reels_card_helper import (
        extract_canva_template_name,
        extract_title_spoken_text,
        get_daily_title_cards_dir,
        suggest_title_card_output_path,
    )

    ctx = _ctx(request)
    valid = [p for p in (req.project_paths or []) if os.path.isdir(p)]
    if not valid:
        raise HTTPException(status_code=400, detail="请先勾选至少一个大任务")

    ctx.config_manager.load()
    today_dir_name = datetime.now().strftime("%Y-%m-%d")
    base_cards_dir = str(getattr(ctx.config_manager, "reels_title_cards_dir", "") or "").strip()
    dated_out_dir = ""
    if base_cards_dir:
        try:
            dated_path = get_daily_title_cards_dir(base_cards_dir)
            dated_path.mkdir(parents=True, exist_ok=True)
            dated_out_dir = str(dated_path.resolve())
        except Exception:
            dated_path = Path(base_cards_dir) / today_dir_name
            dated_path.mkdir(parents=True, exist_ok=True)
            dated_out_dir = str(dated_path.resolve())

    ws_id = ctx.resolve_active_workspace_base_path()
    items_meta = []
    for p in valid:
        pdir = Path(p).resolve()
        pm = ProjectModel(pdir)
        tb = str(pm.title_brief or "").strip()
        if not tb:
            continue
        pid = pm.project_id or pdir.name
        c1 = pm.col1_name or pdir.name
        c7 = pm.col7_notes or ""
        tpl_name = extract_canva_template_name(pid, col1_name=c1, col7_notes=c7, title_brief=tb)
        spoken = str(pm.title_spoken_text or "").strip() or extract_title_spoken_text(tb)
        opening = " ".join(str(s.get("text") or "").strip() for s in (pm.spanish_segments or [])[:3]).strip()
        suggested_png = ""
        if dated_out_dir:
            try:
                suggested_png = str(suggest_title_card_output_path(pid, dated_out_dir, col1_name=c1))
            except Exception:
                suggested_png = str(Path(dated_out_dir) / f"{pid}_title_card.png")
        items_meta.append({
            "project_path": str(pdir),
            "project_id": pid,
            "workspace_id": ws_id,
            "col1_name": c1,
            "col7_notes": c7,
            "canva_template_name": tpl_name,
            "canva_template_prefix": tpl_name,
            "title_brief": tb,
            "title_spoken_text": spoken,
            "suggested_title_card_path": suggested_png,
            "opening_text": opening,
        })

    if not items_meta:
        raise HTTPException(status_code=400, detail="所选项目的标题文案 (title_brief) 均为空，请先填写标题文案后再生成标题卡")

    first = items_meta[0]
    sig = hashlib.sha1("|".join(sorted(x["project_path"] for x in items_meta)).encode("utf-8")).hexdigest()[:10]
    snap = ctx.agy_runner.submit_stage(
        STAGE_REELS_DESIGN_TITLE_CARD,
        first["project_id"] if len(items_meta) == 1 else f"AI标题卡 ({len(items_meta)}张打包 · {today_dir_name})",
        project_dir=dated_out_dir or str(Path(first["project_path"]).parent),
        context={
            "workspace_id": ws_id,
            "project_id": first["project_id"],
            "col1_name": first["col1_name"],
            "col7_notes": first["col7_notes"],
            "canva_template_name": first["canva_template_name"],
            "title_brief": first["title_brief"],
            "title_spoken_text": first["title_spoken_text"],
            "suggested_title_card_path": first["suggested_title_card_path"],
            "opening_text": first["opening_text"],
            "title_cards_dir": dated_out_dir,
            "output_date_dir": dated_out_dir,
            "date_folder": today_dir_name,
            "projects": items_meta,
            "batch_dedup_key": f"title_cards_{sig}",
        },
    )
    return {"ok": True, "output_date_dir": dated_out_dir, "job": snap}


@router.post("/ai-fix-segment")
async def ai_fix_segment(req: AiFixSegmentReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, res, err_p = ctx.path_guard.is_allowed_path(req.project_path)
    if not ok_p or res is None or not res.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")
    pm = ProjectModel(res)
    indices = list(req.segment_indices or [])
    if not indices and req.segment_index >= 0:
        indices = [req.segment_index]
    target_segments = []
    segs = pm.spanish_segments or []
    for idx in indices:
        if 0 <= idx < len(segs):
            seg = segs[idx]
            target_segments.append({
                "index": idx,
                "label": ProjectModel.get_segment_key(seg, idx),
                "text": str(seg.get("text") or ""),
                "duration": int(seg.get("duration") or 6),
            })
    pid = pm.project_id or res.name
    ws_id = ctx.resolve_active_workspace_base_path()
    note = (req.user_note or req.reason or "").strip()
    label = f"AI改词: {pid} ({len(target_segments)}句)" if len(target_segments) != 1 else f"AI改词: {pid} #{target_segments[0]['label']}"
    snap = ctx.agy_runner.submit_stage(
        STAGE_PROJECT_FIX_SEGMENT_TEXT,
        label,
        project_dir=str(res),
        context={
            "workspace_id": ws_id,
            "project_id": pid,
            "project_path": str(res),
            "target_segments": target_segments,
            "user_note": note,
        },
    )
    return {"ok": True, "job": snap}


@router.get("/rules")
async def get_rules(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ctx.config_manager.load()
    return _serialize_rules(ctx.config_manager)


@router.put("/rules")
async def save_rules(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效规则配置")

    def _save():
        prev_bp = ctx.resolve_active_workspace_base_path()
        cm = ctx.config_manager
        cm.load()
        direct_keys = (
            "default_video_model", "default_generation_mode", "default_aspect_ratio",
            "default_video_resolution", "default_head_720p_count", "enable_end_frame",
            "max_batch_points", "max_subtasks_per_batch", "min_segment_chars",
            "edge_extra_duration", "task_interval", "reels_title_cards_dir", "reels_phone_cards_dir",
            "char_duration_rules", "duration_points_rules", "duration_points_rules_360p",
        )
        for k in direct_keys:
            if k in body and hasattr(cm, k):
                setattr(cm, k, body[k])
        if "title_cards_output_dir" in body:
            cm.reels_title_cards_dir = str(body["title_cards_output_dir"] or "").strip()
        if "phone_cards_dir" in body:
            cm.reels_phone_cards_dir = str(body["phone_cards_dir"] or "").strip()
        cm.save()
        if prev_bp and os.path.isdir(prev_bp):
            StorageManager(ctx.data_dir, persist_global=True).set_base_path(prev_bp)
        return _serialize_rules(cm)

    saved = await asyncio.to_thread(_save)
    return {"ok": True, "rules": saved}


@router.post("/presets")
async def save_preset(req: PresetSaveReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _save():
        tm = ctx.template_manager
        tm.load_all()
        target_list = tm.templates if req.kind == "template" else tm.motions
        pid = req.id.strip() or f"{req.kind}_{uuid.uuid4().hex[:8]}"
        found = None
        for item in target_list:
            if str(item.get("id") or "") == pid:
                found = item
                break
        if found:
            found["name"] = req.name.strip()
            found["content"] = req.content
            if req.color is not None:
                found["color"] = req.color
            if req.group is not None:
                found["group"] = req.group
        else:
            target_list.append({
                "id": pid,
                "name": req.name.strip(),
                "content": req.content,
                "color": req.color,
                "group": req.group,
            })
        if req.kind == "template":
            tm.save_templates()
        else:
            tm.save_motions()
        return {"templates": tm.templates, "motions": tm.motions}

    data = await asyncio.to_thread(_save)
    return {"ok": True, **data}


@router.post("/presets/delete")
async def delete_preset(req: PresetDeleteReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _del():
        tm = ctx.template_manager
        tm.load_all()
        if req.kind == "template":
            tm.templates = [t for t in tm.templates if str(t.get("id") or "") != req.id]
            tm.save_templates()
        else:
            tm.motions = [m for m in tm.motions if str(m.get("id") or "") != req.id]
            tm.save_motions()
        return {"templates": tm.templates, "motions": tm.motions}

    data = await asyncio.to_thread(_del)
    return {"ok": True, **data}
