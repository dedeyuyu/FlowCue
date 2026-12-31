# -*- coding: utf-8 -*-
"""
FastAPI Router for 🎨 全自动生图 (Auto Image Generation & 🖼️ 看图与返修) in FlowCue v3.0.
Wraps `models/gpt_image_model.py`, `models/browser_manager_model.py`, `backend/auto_image_orchestrator.py`,
and `backend/headless_agy.py` with full feature parity:
  - Virtualizable project list + 2-stage slots (绿幕/资产库 Batch1, 剧情关键帧 Batch2)
  - 3 engines: GPT / Flow / Dual (gpt_then_flow) + feedback quota (+24h fallback)
  - 7-column table import / task CRUD / retry failed / recover stuck running / rework / clear anomalies
  - Full 🖼️ 看图与返修 API (review notes, non-destructive archive delete + undo, keep-only, rework image)
  - AI stage dispatch (analyze_and_assets / rework_assets / generate_keyframes / rework_keyframes / plan_story_videos)
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from models.gpt_image_model import (
    DEFAULT_PROJECT_NAME,
    FLOW_IMAGE_MODELS,
    FLOW_IMAGE_RESOLUTIONS,
    FLOW_IMAGE_THINKING_LEVELS,
    GPT_IMAGE_SIZES,
    GPT_STAGE_ASSETS,
    GPT_STAGE_KEYFRAMES,
    IMAGE_ENGINES,
    match_gpt_project_to_story,
    normalize_gpt_stage,
    sanitize_project_folder_name,
)
from models import story_project_model as spm
import os

router = APIRouter(prefix="/api/auto-image", tags=["auto-image"])


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


def _build_overview(ctx: CoreContext) -> dict[str, Any]:
    ctx.sync_authorized_roots()
    model = ctx.gpt_model
    projects = model.list_projects_summary()
    story_root = str(getattr(ctx.config_manager, "story_root_dir", "") or "").strip()
    story_projects = spm.scan_story_root(Path(story_root)) if (story_root and os.path.isdir(story_root)) else []
    for p in projects:
        pn = str(p.get("project_name") or "")
        if pn and pn != DEFAULT_PROJECT_NAME:
            intake = model.load_project_intake(pn) or {}
            notes_doc = model.load_project_review_notes(pn) or {}
            p["intake_meta"] = {
                "task_code": str(intake.get("task_code") or ""),
                "manager": str(intake.get("manager") or ""),
                "has_oral_segments": bool(intake.get("oral_segments")),
                "atlas_recipe_count": len(intake.get("atlas_recipe") or []),
                "has_song_asset": bool((intake.get("song_asset") or {}).get("path")),
                "rework_note_count": sum(
                    1 for v in (notes_doc.get("items") or {}).values()
                    if isinstance(v, dict) and (v.get("review_status") == "rework" or str(v.get("review_note") or "").strip())
                ),
                "insert_count": len(notes_doc.get("inserts") or []),
                "has_project_note": bool(str(notes_doc.get("project_note") or "").strip()),
            }
            if story_projects:
                matched = match_gpt_project_to_story(pn, story_projects)
                if matched:
                    p["story_status"] = {
                        "matched": True,
                        "story_name": str(matched.get("name") or ""),
                        "story_dir": str(matched.get("dir") or ""),
                        "completed_segments": int(matched.get("completed_segments") or 0),
                        "total_segments": len(matched.get("segments") or []),
                        "has_merged": bool(matched.get("has_completed_merged")),
                    }
    groups = list(getattr(ctx.bm_model, "groups", None) or [])
    if "全部" not in groups:
        groups = ["全部"] + groups
    gpt_online = ctx.gateway.get_online_clients(platform="chatgpt")
    flow_online = ctx.gateway.get_online_clients(platform="flow")
    anomalies = model.list_unique_active_anomalies()

    return {
        "projects_root_dir": str(model.projects_root_dir or ""),
        "projects": projects,
        "settings": dict(model.settings or {}),
        "browser_groups": groups,
        "online": {
            "gpt": len(gpt_online),
            "flow": len(flow_online),
            "gpt_clients": gpt_online,
            "flow_clients": flow_online,
        },
        "anomalies_count": len(anomalies),
        "anomalies": anomalies,
        "run_state": ctx.auto_image.get_run_state(),
        "constants": {
            "sizes": list(GPT_IMAGE_SIZES),
            "engines": list(IMAGE_ENGINES),
            "flow_models": list(FLOW_IMAGE_MODELS),
            "flow_resolutions": list(FLOW_IMAGE_RESOLUTIONS),
            "flow_thinking_levels": list(FLOW_IMAGE_THINKING_LEVELS),
        },
    }


def _build_stage_slots(ctx: CoreContext, project_name: str, stage: str) -> dict[str, Any]:
    model = ctx.gpt_model
    st = normalize_gpt_stage(stage)
    pname = sanitize_project_folder_name(project_name, default=DEFAULT_PROJECT_NAME)
    pdir = model.get_project_dir(pname)
    if pdir.is_dir():
        ctx.path_guard.register_root(pdir, persist=False, source="gpt_project")

    tasks: list[dict[str, Any]] = []
    with model.batch_dir_cache():
        for idx, t in enumerate(model.tasks):
            tp = sanitize_project_folder_name(t.get("project_name") or DEFAULT_PROJECT_NAME, default=DEFAULT_PROJECT_NAME)
            if tp != pname or normalize_gpt_stage(t.get("stage")) != st:
                continue
            existing_files = model.find_task_existing_files(t)
            reworked_regen, rework_cnt = model.is_task_rework_regenerated(t, existing_files)
            slot_obj = dict(t)
            imgs = list(t.get("images") or t.get("image_paths") or [])
            slot_obj["images"] = imgs
            slot_obj["image_paths"] = imgs
            slot_obj["slot_label"] = model.get_task_slot_label(t)
            slot_obj["existing_files"] = existing_files
            slot_obj["file_count"] = len(existing_files)
            slot_obj["primary_file"] = existing_files[0] if existing_files else ""
            slot_obj["is_empty_prompt"] = model.is_empty_prompt_slot(t)
            slot_obj["rework_regenerated"] = bool(reworked_regen)
            slot_obj["rework_archive_count"] = int(rework_cnt)
            tasks.append(slot_obj)

    audit = model.get_stage_slot_audit(pname, st)
    return {
        "project_name": pname,
        "stage": st,
        "stage_dir": str(model.get_stage_dir(pname, st)),
        "audit": audit,
        "project_review_note": model.get_project_review_note(pname),
        "tasks": tasks,
    }


class CreateProjectReq(BaseModel):
    project_name: str


class AddTasksReq(BaseModel):
    items: list[dict[str, Any]] = Field(default_factory=list)
    replace_existing: bool = False
    default_project_name: str = ""
    default_stage: str = GPT_STAGE_ASSETS


class DeleteTasksReq(BaseModel):
    task_ids: list[str] = Field(default_factory=list)


class ReworkTasksReq(BaseModel):
    task_ids: list[str] = Field(default_factory=list)


class InsertEmptySlotReq(BaseModel):
    project_name: str
    stage: str = GPT_STAGE_ASSETS
    name: str = ""
    size: str = "9:16"


class ImportTableReq(BaseModel):
    text: str
    default_project_name: str = ""
    default_stage: str = GPT_STAGE_ASSETS
    replace_existing: bool = False


class StartRunReq(BaseModel):
    scope: str = "global_all"
    project_name: str = ""
    stage: str = GPT_STAGE_ASSETS
    checked_projects: list[str] = Field(default_factory=list)


class ReviewItemUpdateReq(BaseModel):
    project_name: str
    stage: str = GPT_STAGE_ASSETS
    image_path: str = ""
    task_id: str = ""
    review_status: str | None = None
    review_note: str | None = None


class ReviewProjectNoteReq(BaseModel):
    project_name: str
    note: str = ""


class ReviewDeleteImageReq(BaseModel):
    project_name: str
    stage: str = GPT_STAGE_ASSETS
    image_path: str = ""
    task_id: str = ""
    name: str = ""
    remove_empty_task: bool = False


class ReviewRestoreImageReq(BaseModel):
    undo_token: dict[str, Any]


class ReviewKeepOnlyReq(BaseModel):
    project_name: str
    stage: str = GPT_STAGE_ASSETS
    keep_path: str
    all_paths: list[str] = Field(default_factory=list)
    task_id: str = ""
    name: str = ""


class ReviewReworkImageReq(BaseModel):
    project_name: str
    stage: str = GPT_STAGE_ASSETS
    image_path: str


class ClearAnomaliesReq(BaseModel):
    clear_cooldown: bool = True
    clear_usage: bool = False


class AiStageReq(BaseModel):
    stage: str
    project_names: list[str] = Field(default_factory=list)
    orchestrate_source: str = ""


@router.get("/overview")
async def get_overview(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    return await asyncio.to_thread(_build_overview, ctx)


@router.get("/projects/{project_name}/slots")
async def get_project_slots(project_name: str, request: Request, stage: str = GPT_STAGE_ASSETS) -> dict[str, Any]:
    ctx = _ctx(request)
    return await asyncio.to_thread(_build_stage_slots, ctx, project_name, stage)


@router.get("/projects/{project_name}/review-items")
async def get_review_items(project_name: str, request: Request, stage: str = GPT_STAGE_ASSETS) -> dict[str, Any]:
    ctx = _ctx(request)

    def _collect():
        import os as _os
        from services.quick_review_store import IMAGE_EXTENSIONS as _IMG_EXTS, natural_sort_key as _nsort

        model = ctx.gpt_model
        pname = sanitize_project_folder_name(project_name, default=DEFAULT_PROJECT_NAME)
        st = normalize_gpt_stage(stage)
        pdir = model.get_project_dir(pname)
        if pdir.is_dir():
            ctx.path_guard.register_root(pdir, persist=False, source="gpt_project")

        notes_doc = model.load_project_review_notes(pname)
        notes_items = notes_doc.get("items") if isinstance(notes_doc, dict) and isinstance(notes_doc.get("items"), dict) else {}

        gallery_items: list[dict[str, Any]] = []
        covered_paths: set[str] = set()

        with model.batch_dir_cache():
            for t in model.tasks:
                tp = sanitize_project_folder_name(t.get("project_name") or DEFAULT_PROJECT_NAME, default=DEFAULT_PROJECT_NAME)
                if tp != pname or normalize_gpt_stage(t.get("stage")) != st:
                    continue
                ef = model.find_task_existing_files(t)
                for p in ef:
                    try:
                        covered_paths.add(_os.path.normcase(str(Path(p).resolve())))
                    except OSError:
                        covered_paths.add(_os.path.normcase(str(p)))

                # Merge disk-level review note if task note empty (Classic uses `disk::{stage}::{filename}`)
                rev_st = str(t.get("review_status") or "pending")
                rev_note = str(t.get("review_note") or "")
                if ef:
                    fname = Path(ef[0]).name
                    disk_rec = (
                        notes_items.get(f"disk::{st}::{fname}")
                        or notes_items.get(f"{st}/{fname}")
                        or notes_items.get(fname)
                        or {}
                    )
                    if isinstance(disk_rec, dict):
                        if rev_st == "pending" and disk_rec.get("review_status"):
                            rev_st = str(disk_rec.get("review_status"))
                        if not rev_note and disk_rec.get("review_note"):
                            rev_note = str(disk_rec.get("review_note"))

                gallery_items.append({
                    "key": t["id"],
                    "task_id": t["id"],
                    "name": t.get("name") or t["id"],
                    "slot_label": model.get_task_slot_label(t),
                    "image_path": ef[0] if ef else "",
                    "image_paths": ef,
                    "prompt": str(t.get("prompt") or ""),
                    "size": str(t.get("size") or ""),
                    "review_status": rev_st,
                    "review_note": rev_note,
                    "is_missing": len(ef) == 0,
                    "is_duplicate": len(ef) >= 2,
                })

        # Also include any disk-only images in stage_dir not bound to a task
        stage_dir = model.get_stage_dir(pname, st)
        if stage_dir.is_dir():
            try:
                disk_files = sorted(
                    [f for f in stage_dir.iterdir() if f.is_file() and f.suffix.lower() in _IMG_EXTS],
                    key=lambda p: _nsort(p.name),
                )
            except OSError:
                disk_files = []
            for fp in disk_files:
                norm_k = _os.path.normcase(str(fp.resolve()))
                if norm_k in covered_paths:
                    continue
                disk_rec = (
                    notes_items.get(f"disk::{st}::{fp.name}")
                    or notes_items.get(f"{st}/{fp.name}")
                    or notes_items.get(fp.name)
                    or {}
                )
                gallery_items.append({
                    "key": str(fp.resolve()),
                    "task_id": "",
                    "name": fp.stem,
                    "slot_label": fp.stem,
                    "image_path": str(fp.resolve()),
                    "image_paths": [str(fp.resolve())],
                    "prompt": "",
                    "size": "",
                    "review_status": str(disk_rec.get("review_status") or "pending") if isinstance(disk_rec, dict) else "pending",
                    "review_note": str(disk_rec.get("review_note") or "") if isinstance(disk_rec, dict) else "",
                    "is_missing": False,
                    "is_duplicate": False,
                })

        return {
            "project_name": pname,
            "stage": st,
            "project_review_note": model.get_project_review_note(pname),
            "inserts": model.list_review_inserts(pname, st),
            "items": gallery_items,
        }

    return await asyncio.to_thread(_collect)


@router.post("/projects")
async def create_project(req: CreateProjectReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    pname = str(req.project_name or "").strip()
    if not pname:
        raise HTTPException(status_code=400, detail="项目名称不能为空")
    res = await asyncio.to_thread(ctx.gpt_model.create_project, pname)
    ctx.sync_authorized_roots()
    return {"ok": True, "project": res}


@router.post("/refresh")
async def refresh_from_disk(request: Request, project_name: str = "") -> dict[str, Any]:
    ctx = _ctx(request)

    def _sync():
        ctx.gpt_model.load()
        changed = ctx.gpt_model.sync_disk_slots(project_name=project_name)
        return changed, _build_overview(ctx)

    changed, overview = await asyncio.to_thread(_sync)
    return {"ok": True, "synced_changes": changed, "overview": overview}


@router.post("/tasks")
async def add_tasks(req: AddTasksReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    added = await asyncio.to_thread(
        ctx.gpt_model.add_tasks,
        req.items,
        replace_existing=req.replace_existing,
        default_project_name=req.default_project_name or DEFAULT_PROJECT_NAME,
        default_stage=normalize_gpt_stage(req.default_stage),
    )
    return {"ok": True, "added_count": len(added), "tasks": added}


@router.put("/tasks/{task_id}")
async def update_task(task_id: str, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效请求体")
    allowed = {"name", "prompt", "size", "images", "image_paths", "project_name", "stage", "status", "message", "review_status", "review_note"}
    fields = {k: v for k, v in body.items() if k in allowed}
    if "image_paths" in fields and "images" not in fields:
        fields["images"] = fields.pop("image_paths")
    else:
        fields.pop("image_paths", None)
    updated = await asyncio.to_thread(ctx.gpt_model.update_task, task_id, **fields)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"未找到任务 {task_id}")
    return {"ok": True, "task": updated}


@router.post("/tasks/delete")
async def delete_tasks(req: DeleteTasksReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    deleted = await asyncio.to_thread(ctx.gpt_model.delete_tasks, req.task_ids)
    return {"ok": True, "deleted_count": deleted}


@router.post("/tasks/rework")
async def rework_tasks(req: ReworkTasksReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    items = [{"task_id": tid} for tid in (req.task_ids or []) if tid]
    res = await asyncio.to_thread(ctx.gpt_model.rework_tasks, items)
    return {"ok": True, **res}


@router.post("/tasks/retry-failed")
async def retry_failed_tasks(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    res = await asyncio.to_thread(
        ctx.gpt_model.reset_unfinished_tasks_to_pending,
        include_failed=True,
        include_running=True,
        reset_attempts=True,
        message="已重置为待生成，可重新执行",
        running_message="原「生成中」任务已中断/卡住，已手动重置为待生成",
    )
    return {"ok": True, **res}


@router.post("/tasks/insert-empty")
async def insert_empty_slot(req: InsertEmptySlotReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    pname = sanitize_project_folder_name(req.project_name, default=DEFAULT_PROJECT_NAME)
    st = normalize_gpt_stage(req.stage)
    existing = [
        t for t in ctx.gpt_model.tasks
        if sanitize_project_folder_name(t.get("project_name") or DEFAULT_PROJECT_NAME, default=DEFAULT_PROJECT_NAME) == pname
        and normalize_gpt_stage(t.get("stage")) == st
    ]
    slot_name = str(req.name or "").strip() or (f"{len(existing) + 1:02d}" if st == GPT_STAGE_KEYFRAMES else f"B1_Slot_{len(existing) + 1:02d}")
    added = await asyncio.to_thread(
        ctx.gpt_model.add_tasks,
        [{"name": slot_name, "prompt": "", "size": req.size or "9:16", "project_name": pname, "stage": st}],
        default_project_name=pname,
        default_stage=st,
    )
    return {"ok": True, "task": added[0] if added else None}


@router.post("/import-table")
async def import_table(req: ImportTableReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    raw_text = str(req.text or "").strip()
    if not raw_text:
        raise HTTPException(status_code=400, detail="导入文本不能为空")

    lines = [ln for ln in raw_text.splitlines() if ln.strip()]
    items: list[dict[str, Any]] = []
    for idx, ln in enumerate(lines):
        cols = [c.strip() for c in ln.split("\t")]
        if idx == 0 and any(h in cols[0] for h in ("任务名称", "名称", "name", "序号", "编号")):
            continue
        if len(cols) >= 2:
            name = cols[0] or f"Task_{idx + 1:02d}"
            prompt = cols[1]
            size = cols[2] if len(cols) >= 3 and cols[2] in GPT_IMAGE_SIZES else "9:16"
            img_raw = cols[3] if len(cols) >= 4 else ""
            img_paths = [p.strip() for p in img_raw.replace(";", "\n").splitlines() if p.strip()]
            items.append({
                "name": name,
                "prompt": prompt,
                "size": size,
                "images": img_paths,
            })
        elif len(cols) == 1 and cols[0]:
            items.append({"name": f"Task_{idx + 1:02d}", "prompt": cols[0], "size": "9:16"})

    if not items:
        raise HTTPException(status_code=400, detail="未解析到有效任务行（请使用 Tab 分隔：名称\\t描述词[\\t尺寸][\\t参考图路径]）")

    added = await asyncio.to_thread(
        ctx.gpt_model.add_tasks,
        items,
        replace_existing=req.replace_existing,
        default_project_name=req.default_project_name or DEFAULT_PROJECT_NAME,
        default_stage=normalize_gpt_stage(req.default_stage),
    )
    return {"ok": True, "added_count": len(added), "tasks": added}


@router.put("/settings")
async def update_settings(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效设置")
    norm = dict(body)
    if norm.get("gpt_quota_mode") == "fixed_cap":
        norm["gpt_quota_mode"] = "fixed"
    if "max_per_account" in norm and "max_tasks_per_account" not in norm:
        norm["max_tasks_per_account"] = norm.pop("max_per_account")
    if "collage_over_3" in norm and "auto_collage_over_3" not in norm:
        norm["auto_collage_over_3"] = norm.pop("collage_over_3")
    updated = await asyncio.to_thread(ctx.gpt_model.update_settings, **norm)
    return {"ok": True, "settings": updated}


@router.post("/anomalies/clear")
async def clear_anomalies(req: ClearAnomaliesReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    cleared_anom = 0
    cleared_usage = 0
    if req.clear_cooldown:
        cleared_anom = await asyncio.to_thread(ctx.gpt_model.clear_today_anomalies)
    if req.clear_usage:
        cleared_usage = await asyncio.to_thread(ctx.gpt_model.clear_today_usage)
    return {"ok": True, "cleared_anomalies": cleared_anom, "cleared_usage": cleared_usage}


@router.post("/review/item")
async def update_review_item(req: ReviewItemUpdateReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    pname = sanitize_project_folder_name(req.project_name, default=DEFAULT_PROJECT_NAME)
    st = normalize_gpt_stage(req.stage)
    if req.task_id:
        res = await asyncio.to_thread(
            ctx.gpt_model.set_task_review,
            req.task_id,
            review_status=req.review_status,
            review_note=req.review_note,
        )
        return {"ok": True, "result": res}
    if req.image_path:
        res = await asyncio.to_thread(
            ctx.gpt_model.set_disk_image_review,
            pname,
            st,
            req.image_path,
            review_status=req.review_status,
            review_note=req.review_note,
        )
        return {"ok": True, "result": res}
    raise HTTPException(status_code=400, detail="需要提供 image_path 或 task_id")


@router.post("/review/project-note")
async def update_review_project_note(req: ReviewProjectNoteReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    res = await asyncio.to_thread(ctx.gpt_model.set_project_review_note, req.project_name, req.note)
    return {"ok": True, "result": res}


@router.post("/review/delete-image")
async def delete_review_image(req: ReviewDeleteImageReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    res = await asyncio.to_thread(
        ctx.gpt_model.delete_review_image,
        req.project_name,
        normalize_gpt_stage(req.stage),
        req.image_path,
        task_id=req.task_id,
        name=req.name,
        remove_empty_task=req.remove_empty_task,
    )
    if req.image_path:
        ctx.media_engine.invalidate(req.image_path)
    return {"ok": True, **res}


@router.post("/review/restore-image")
async def restore_review_image(req: ReviewRestoreImageReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    tok = req.undo_token or {}
    if tok.get("kind") == "delete_insert":
        slot = tok.get("slot") or tok.get("insert") or {}
        res = await asyncio.to_thread(
            ctx.gpt_model.restore_review_insert_slot,
            str(tok.get("project_name") or ""),
            slot,
            tok.get("index"),
            task_snapshot=tok.get("task_snapshot"),
            task_index=tok.get("task_index"),
        )
        return {"ok": bool(res), "restored_insert": res}
    res = await asyncio.to_thread(ctx.gpt_model.restore_deleted_review_image, tok)
    return {"ok": True, **res}


@router.post("/review/keep-only")
async def keep_only_image(req: ReviewKeepOnlyReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    res = await asyncio.to_thread(
        ctx.gpt_model.keep_only_review_image,
        req.project_name,
        normalize_gpt_stage(req.stage),
        req.keep_path,
        all_paths=req.all_paths or None,
        task_id=req.task_id,
        name=req.name,
    )
    return {"ok": True, **res}


@router.post("/review/rework-image")
async def rework_single_image(req: ReviewReworkImageReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    res = await asyncio.to_thread(
        ctx.gpt_model.rework_disk_image,
        req.project_name,
        normalize_gpt_stage(req.stage),
        req.image_path,
    )
    ctx.media_engine.invalidate(req.image_path)
    return {"ok": True, **res}


@router.post("/run/start")
async def start_auto_image(req: StartRunReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    return await ctx.auto_image.start_run(
        scope=req.scope,
        project_name=req.project_name,
        stage=req.stage,
        checked_projects=req.checked_projects,
    )


@router.post("/run/stop")
async def stop_auto_image(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    return await ctx.auto_image.stop_run()


@router.post("/ai-stage")
async def trigger_ai_stage(req: AiStageReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    targets = [p.strip() for p in (req.project_names or []) if p.strip()]
    if not targets:
        raise HTTPException(status_code=400, detail="请至少选择一个大任务")

    jobs: list[dict[str, Any]] = []
    skipped_no_notes: list[str] = []
    queued_new = 0
    for pname in targets:
        if req.stage in ("rework_assets", "rework_keyframes"):
            st_filter = GPT_STAGE_ASSETS if req.stage == "rework_assets" else GPT_STAGE_KEYFRAMES
            brief = await asyncio.to_thread(ctx.gpt_model.build_review_brief, project_name=pname, stage=st_filter)
            if int(brief.get("count") or 0) <= 0:
                skipped_no_notes.append(pname)
                continue
        pdir = str(ctx.gpt_model.get_project_dir(pname))
        intake = ctx.gpt_model.load_project_intake(pname) or {}
        job_ctx: dict[str, Any] = {
            "project_name": pname,
            "project_dir": pdir,
            "projects_root_dir": str(ctx.gpt_model.projects_root_dir or ""),
            "story_root_dir": str(getattr(ctx.config_manager, "story_root_dir", "") or ""),
            "atlas_root_dir": str(getattr(ctx.config_manager, "atlas_root_dir", "") or ""),
            "intake": intake,
            "oral_segments": list(intake.get("oral_segments") or []),
            "atlas_recipe": list(intake.get("atlas_recipe") or []),
            "video_strategy": dict(intake.get("video_strategy") or {}),
            "song_asset": ctx.gpt_model.get_project_song_asset(pname),
        }
        if req.orchestrate_source:
            job_ctx["orchestrate_source"] = req.orchestrate_source
        snap = ctx.agy_runner.submit_stage(req.stage, pname, project_dir=pdir, context=job_ctx)
        jobs.append(snap)
        if not snap.get("already_queued"):
            queued_new += 1

    return {"ok": True, "queued": queued_new, "skipped_no_notes": skipped_no_notes, "jobs": jobs}
