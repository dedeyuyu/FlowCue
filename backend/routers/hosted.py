# -*- coding: utf-8 -*-
"""
FastAPI Router for 🌐 全局托管 (Global Hosted Mode: Flow / Vids / Dual) in FlowCue v3.0.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from models.project_model import ProjectModel
from models.storage_manager import StorageManager
from services.video_checker import VideoChecker

router = APIRouter(prefix="/api/hosted", tags=["hosted"])


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


class AllocateReq(BaseModel):
    project_paths: list[str] = Field(default_factory=list)
    engine: str | None = None  # "flow" | "vids" | "dual" | "muse"
    vids_quota_per_browser: int = 25
    workspace_base_path: str = ""


class PreuploadReq(BaseModel):
    flip_failed: bool = False


class CruiseReq(BaseModel):
    mode: str = "once"  # "once" | "loop" | "stop"
    group: str = ""
    interval_min: int = 10


@router.get("/snapshot")
async def get_snapshot(request: Request) -> dict[str, Any]:
    return _ctx(request).hosted.get_snapshot()


@router.put("/config")
async def update_config(request: Request) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效配置")
    return _ctx(request).hosted.update_config(body)


@router.post("/allocate")
async def allocate_tasks(req: AllocateReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    paths = list(req.project_paths or [])
    if not paths:
        bp = req.workspace_base_path.strip() or ctx.resolve_active_workspace_base_path()
        sm = StorageManager(ctx.data_dir, initial_base_path=bp or None, persist_global=False)
        paths = [p["path"] for p in sm.list_projects()]
    if not paths:
        raise HTTPException(status_code=400, detail="当前工作区暂无可分配项目")
    return await asyncio.to_thread(
        ctx.hosted.allocate_projects,
        paths,
        engine=req.engine,
        vids_quota_per_browser=req.vids_quota_per_browser,
    )


@router.post("/confirm-preview")
async def confirm_preview(req: AllocateReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    paths = list(req.project_paths or [])
    if not paths:
        bp = req.workspace_base_path.strip() or ctx.resolve_active_workspace_base_path()
        sm = StorageManager(ctx.data_dir, initial_base_path=bp or None, persist_global=False)
        paths = [p["path"] for p in sm.list_projects()]
    return await asyncio.to_thread(
        ctx.hosted.confirm_preview,
        paths,
        engine=req.engine,
        vids_quota_per_browser=req.vids_quota_per_browser,
    )


@router.post("/preupload")
async def preupload_images(req: PreuploadReq, request: Request) -> dict[str, Any]:
    return await _ctx(request).hosted.preupload_batches(flip_failed=req.flip_failed)


@router.post("/cruise")
async def toggle_cruise(req: CruiseReq, request: Request) -> dict[str, Any]:
    return await _ctx(request).hosted.start_cruise(mode=req.mode, group=req.group, interval_min=req.interval_min)


@router.post("/sync-window-titles")
async def sync_window_titles(request: Request) -> dict[str, Any]:
    return await _ctx(request).hosted.sync_window_titles()


@router.post("/clear")
async def clear_batches(request: Request) -> dict[str, Any]:
    return _ctx(request).hosted.clear_batches()


@router.post("/start")
async def start_hosted(request: Request) -> dict[str, Any]:
    return await _ctx(request).hosted.start_execution()


@router.post("/stop")
async def stop_hosted(request: Request) -> dict[str, Any]:
    return await _ctx(request).hosted.stop_execution()


@router.post("/clear-flow-media")
async def clear_flow_media(request: Request) -> dict[str, Any]:
    """Strictly clears Flow browser media ONLY — never touches Vids tabs."""
    return await _ctx(request).hosted.clear_flow_media_only()


@router.post("/refresh-points")
async def refresh_points(request: Request) -> dict[str, Any]:
    sent = await _ctx(request).gateway.query_all_clients_points_async(platform="flow")
    return {"ok": True, "queried": sent}


@router.get("/completion-summary")
async def completion_summary(request: Request, workspace_base_path: str = "") -> dict[str, Any]:
    ctx = _ctx(request)

    def _scan():
        bp = workspace_base_path.strip() or ctx.resolve_active_workspace_base_path()
        sm = StorageManager(ctx.data_dir, initial_base_path=bp or None, persist_global=False)
        proj_list = sm.list_projects()
        rows: list[dict[str, Any]] = []
        total_ready = 0
        total_waiting = 0
        total_missing = 0
        for p in proj_list:
            pdir = Path(p["path"])
            pm = ProjectModel(pdir)
            rep = VideoChecker.check_project_videos(pm, pdir, base_storage_path=bp)
            total_segs = int(rep.get("total_segments") or len(pm.spanish_segments or [])) if isinstance(rep, dict) else len(pm.spanish_segments or [])
            relocated = int(rep.get("already_count") or 0) if isinstance(rep, dict) else 0
            waiting = int(rep.get("pending_count") or 0) if isinstance(rep, dict) else 0
            missing = int(rep.get("missing_count") if isinstance(rep, dict) and "missing_count" in rep else max(0, total_segs - relocated - waiting))
            if missing == 0 and total_segs > 0:
                total_ready += 1
            total_waiting += waiting
            total_missing += missing
            pct = round(((relocated + waiting) / total_segs) * 100, 1) if total_segs > 0 else 0.0
            rows.append({
                "project_id": pm.project_id or pdir.name,
                "path": str(pdir.resolve()),
                "col1_name": pm.col1_name or p.get("col1") or pdir.name,
                "total_segments": total_segs,
                "relocated": relocated,
                "waiting_relocate": waiting,
                "missing": missing,
                "completion_pct": pct,
            })
        return {
            "total_projects": len(rows),
            "ready_projects": total_ready,
            "total_waiting_relocate": total_waiting,
            "total_missing": total_missing,
            "rows": rows,
        }

    return await asyncio.to_thread(_scan)
