# -*- coding: utf-8 -*-
"""
FastAPI Extended Router for 🎨 全自动生图 (Milestone 5) in FlowCue v3.0.
Covers:
  - Root directory switching (`POST /root`)
  - 7-column customizable intake preview/import (`POST /intake/preview`, `POST /intake/import`)
  - `project_intake.json` GET/PUT with auto `oral_segments` recompute
  - Singing `song_asset` attach/clear (`POST/DELETE /projects/{project_name}/song-asset`)
  - Project archive to `已完成/` (`POST /projects/{project_name}/archive`)
  - Review insert slots CRUD (`POST /review/inserts`, `PUT/DELETE /review/inserts/{insert_id}`)
  - Delete whole slot (`POST /review/delete-slot`) with undo token
  - Build AI rework brief (`POST /review/brief`)
  - Run selected tasks (`POST /tasks/run-selected`), keep primary (`POST /tasks/keep-primary`)
  - Allocation dry-run preview (`POST /run/preview`)
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from models.config_manager import segment_oral_script_with_config
from models.gpt_image_model import (
    DEFAULT_PROJECT_NAME,
    GPT_STAGE_ASSETS,
    GptImageModel,
    normalize_gpt_stage,
    sanitize_project_folder_name,
)

router = APIRouter(prefix="/api/auto-image", tags=["auto-image-ext"])


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


class RootReq(BaseModel):
    root_dir: str


class IntakePreviewReq(BaseModel):
    html: str = ""
    text: str = ""
    column_mapping: list[str] | None = None


class IntakeImportReq(BaseModel):
    rows: list[dict[str, Any]] = Field(default_factory=list)
    import_date: str = ""
    skip_existing: bool = True


class SongAssetReq(BaseModel):
    audio_path: str
    title: str = ""
    lyrics: str = ""
    start_s: float = 0.0
    end_s: float | None = None
    mute_original_audio: bool = True
    orig_ambient_volume: float = 0.0


class InsertCreateReq(BaseModel):
    project_name: str
    stage: str = "keyframes"
    after_key: str = ""
    after_name: str = ""
    after_image_path: str = ""
    before_key: str = ""
    before_name: str = ""
    before_image_path: str = ""
    note: str = ""
    slot_name: str = ""


class InsertUpdateReq(BaseModel):
    project_name: str
    note: str | None = None
    after_key: str | None = None
    after_name: str | None = None
    after_image_path: str | None = None
    before_key: str | None = None
    before_name: str | None = None
    before_image_path: str | None = None


class DeleteSlotReq(BaseModel):
    project_name: str
    stage: str = GPT_STAGE_ASSETS
    task_id: str = ""
    image_paths: list[str] = Field(default_factory=list)
    name: str = ""
    insert_id: str = ""


class ReviewBriefReq(BaseModel):
    project_name: str = ""
    stage: str = ""


class RunSelectedReq(BaseModel):
    task_ids: list[str] = Field(default_factory=list)
    project_name: str = ""
    stage: str = GPT_STAGE_ASSETS


class KeepPrimaryReq(BaseModel):
    task_id: str


class PreviewAllocReq(BaseModel):
    scope: str = "global_all"
    project_name: str = ""
    stage: str = GPT_STAGE_ASSETS
    checked_projects: list[str] = Field(default_factory=list)
    only_task_ids: list[str] = Field(default_factory=list)


@router.post("/root")
async def set_projects_root(req: RootReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    p = req.root_dir.strip()
    if not p or not os.path.isdir(p):
        raise HTTPException(status_code=400, detail="无效的生图总项目根目录")
    res = await asyncio.to_thread(ctx.gpt_model.set_projects_root_dir, p)
    ctx.config_manager.load()
    ctx.config_manager.gpt_projects_root_dir = str(Path(p).resolve())
    ctx.config_manager.save()
    ctx.path_guard.register_root(p, persist=True, source="gpt_root")
    return {"ok": True, "projects_root_dir": res}


@router.post("/intake/preview")
async def intake_preview(req: IntakePreviewReq) -> dict[str, Any]:
    mapping = req.column_mapping if req.column_mapping else None
    if req.html and "<tr" in req.html.lower():
        rows = GptImageModel.parse_four_col_intake_html(req.html, column_mapping=mapping)
    else:
        rows = GptImageModel.parse_four_col_intake_text(req.text, column_mapping=mapping)
    return {"ok": True, "count": len(rows), "rows": rows}


@router.post("/intake/import")
async def intake_import(req: IntakeImportReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    if not req.rows:
        raise HTTPException(status_code=400, detail="待导入行不能为空")

    def _run():
        created = ctx.gpt_model.import_four_col_projects(
            req.rows,
            import_date=req.import_date,
            skip_existing=req.skip_existing,
            config_manager=ctx.config_manager,
        )
        skipped = list(getattr(ctx.gpt_model, "last_four_col_skipped", []) or [])
        return created, skipped

    created, skipped = await asyncio.to_thread(_run)
    ctx.sync_authorized_roots()
    return {"ok": True, "created_count": len(created), "created": created, "skipped": skipped}


@router.get("/projects/{project_name}/intake")
async def get_project_intake(project_name: str, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    pname = sanitize_project_folder_name(project_name, default=DEFAULT_PROJECT_NAME)
    intake = await asyncio.to_thread(ctx.gpt_model.load_project_intake, pname)
    song = await asyncio.to_thread(ctx.gpt_model.get_project_song_asset, pname)
    return {"ok": True, "project_name": pname, "intake": intake or {}, "song_asset": song or {}}


@router.put("/projects/{project_name}/intake")
async def save_project_intake(project_name: str, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效请求体")
    pname = sanitize_project_folder_name(project_name, default=DEFAULT_PROJECT_NAME)

    def _save():
        existing = ctx.gpt_model.load_project_intake(pname) or {}
        merged = dict(existing)
        merged.update(body)
        if "foreign_script" in body:
            fs = str(body.get("foreign_script") or "").strip()
            merged["oral_segments"] = segment_oral_script_with_config(fs, ctx.config_manager) if fs else []
        ctx.gpt_model.save_project_intake(pname, merged)
        return ctx.gpt_model.load_project_intake(pname) or merged

    saved = await asyncio.to_thread(_save)
    return {"ok": True, "project_name": pname, "intake": saved}


@router.post("/projects/{project_name}/song-asset")
async def attach_song_asset(project_name: str, req: SongAssetReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    pname = sanitize_project_folder_name(project_name, default=DEFAULT_PROJECT_NAME)
    try:
        sa = await asyncio.to_thread(
            ctx.gpt_model.set_project_song_asset,
            pname,
            req.audio_path,
            title=req.title,
            lyrics=req.lyrics,
            start_s=req.start_s,
            end_s=req.end_s,
            mute_original_audio=req.mute_original_audio,
            orig_ambient_volume=req.orig_ambient_volume,
        )
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if sa.get("path"):
        ctx.path_guard.grant_file(sa["path"])
    return {"ok": True, "song_asset": sa}


@router.delete("/projects/{project_name}/song-asset")
async def remove_song_asset(project_name: str, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    pname = sanitize_project_folder_name(project_name, default=DEFAULT_PROJECT_NAME)
    await asyncio.to_thread(ctx.gpt_model.clear_project_song_asset, pname)
    return {"ok": True}


@router.post("/projects/{project_name}/archive")
async def archive_project(project_name: str, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    try:
        res = await asyncio.to_thread(ctx.gpt_model.archive_project_to_completed, project_name)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    return res


@router.post("/review/inserts")
async def add_insert_slot(req: InsertCreateReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    try:
        slot = await asyncio.to_thread(
            ctx.gpt_model.add_review_insert_slot,
            req.project_name,
            req.stage,
            after_key=req.after_key,
            after_name=req.after_name,
            after_image_path=req.after_image_path,
            before_key=req.before_key,
            before_name=req.before_name,
            before_image_path=req.before_image_path,
            note=req.note,
            slot_name=req.slot_name,
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    return {"ok": True, "insert": slot}


@router.put("/review/inserts/{insert_id}")
async def update_insert_slot(insert_id: str, req: InsertUpdateReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    updated = await asyncio.to_thread(
        ctx.gpt_model.update_review_insert_slot,
        req.project_name,
        insert_id,
        note=req.note,
        after_key=req.after_key,
        after_name=req.after_name,
        after_image_path=req.after_image_path,
        before_key=req.before_key,
        before_name=req.before_name,
        before_image_path=req.before_image_path,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="未找到补插占位")
    return {"ok": True, "insert": updated}


@router.delete("/review/inserts/{insert_id}")
async def delete_insert_slot(insert_id: str, project_name: str, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    removed = await asyncio.to_thread(ctx.gpt_model.delete_review_insert_slot, project_name, insert_id)
    if not removed:
        raise HTTPException(status_code=404, detail="未找到补插占位")
    return {"ok": True, "undo_token": {"kind": "delete_insert", **removed}}


@router.post("/review/delete-slot")
async def delete_review_slot(req: DeleteSlotReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    res = await asyncio.to_thread(
        ctx.gpt_model.delete_review_slot,
        req.project_name,
        normalize_gpt_stage(req.stage),
        task_id=req.task_id,
        image_paths=req.image_paths or None,
        name=req.name,
        insert_id=req.insert_id,
    )
    for p in req.image_paths or []:
        if p:
            ctx.media_engine.invalidate(p)
    return res


@router.post("/review/brief")
async def get_review_brief(req: ReviewBriefReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    brief = await asyncio.to_thread(
        ctx.gpt_model.build_review_brief,
        project_name=req.project_name,
        stage=req.stage,
    )
    return {"ok": True, **brief}


@router.post("/tasks/run-selected")
async def run_selected_tasks(req: RunSelectedReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    if not req.task_ids:
        raise HTTPException(status_code=400, detail="请先勾选要执行的任务")
    return await ctx.auto_image.start_run(
        scope="global_all",
        project_name=req.project_name,
        stage=req.stage,
        only_task_ids=req.task_ids,
    )


@router.post("/tasks/keep-primary")
async def keep_primary_image(req: KeepPrimaryReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    res = await asyncio.to_thread(ctx.gpt_model.keep_primary_image_for_task, req.task_id)
    return {"ok": True, **res}


@router.post("/run/preview")
async def preview_allocation(req: PreviewAllocReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    data = await asyncio.to_thread(
        ctx.auto_image.preview_allocation,
        scope=req.scope,
        project_name=req.project_name,
        stage=req.stage,
        checked_projects=req.checked_projects,
        only_task_ids=req.only_task_ids or None,
    )
    return {"ok": True, **data}
