# -*- coding: utf-8 -*-
"""
FastAPI Extended Router for 🚀 批量生成 (Batch Generate, Milestone 6) in FlowCue v3.0.
Covers:
  - Knapsack batch planning (`POST /plan-batches`) with `skip_completed` & optional push to online Flow clients
  - Video relocate scan & execute (`POST /relocate/scan`, `POST /relocate/execute`)
  - Import folder into new batch project (`POST /import-folder`)
  - Parse multiline TSV/CSV/HTML table rows (`POST /parse-table`)
  - Apply overall or random category presets (`POST /apply-presets`)
"""
from __future__ import annotations

import asyncio
import csv
import io
import os
from pathlib import Path
import random
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from backend.hosted_orchestrator import pack_points_knapsack
from models.batch_model import BatchProjectModel
from models.config_manager import ConfigManager
from services.quick_review_store import IMAGE_EXTENSIONS, natural_sort_key

router = APIRouter(prefix="/api/batch", tags=["batch-ext"])


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


class PlanBatchesReq(BaseModel):
    project_id: str
    max_batch_points: int = 50
    model: str = ""
    aspect_ratio: str = "9:16"
    resolution: str = ""
    skip_completed: bool = True
    push_to_online: bool = False


class RelocateExecReq(BaseModel):
    project_id: str = ""


class ImportFolderReq(BaseModel):
    folder_path: str
    project_name: str = ""


class ParseTableReq(BaseModel):
    text: str = ""
    html: str = ""


class ApplyPresetsReq(BaseModel):
    project_id: str
    mode: str = "overall"  # "overall" | "random_category"
    template_id: str = ""
    category: str = ""


def _serialize_relocate_report(rep: dict[str, Any]) -> dict[str, Any]:
    out = dict(rep)
    proj_reps = []
    for pr in rep.get("projects_reports") or []:
        p_copy = dict(pr)
        p_copy["pending_moves"] = [
            {
                "src": str(m.get("src") or ""),
                "dst": str(m.get("dst") or ""),
                "name": str(m.get("name") or ""),
                "item_index": int(m.get("item_index", -1)),
            }
            for m in (pr.get("pending_moves") or [])
        ]
        proj_reps.append(p_copy)
    out["projects_reports"] = proj_reps
    return out


@router.post("/plan-batches")
async def plan_batches(req: PlanBatchesReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ctx.batch_model.load_all()
    proj = ctx.batch_model.get_project(req.project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="未找到批量生成项目")

    ctx.config_manager.load()
    ctx.template_manager.load_all()
    batch_dir = str(getattr(ctx.config_manager, "batch_generate_dir", "") or "")
    fallback_bp = ctx.resolve_active_workspace_base_path()
    eff_model = req.model.strip() or str(proj.get("model") or getattr(ctx.config_manager, "default_video_model", ConfigManager.DEFAULT_VIDEO_MODEL))
    eff_ar = req.aspect_ratio.strip() or str(proj.get("aspect_ratio") or getattr(ctx.config_manager, "default_aspect_ratio", "9:16"))
    max_pts = max(10, int(req.max_batch_points or getattr(ctx.config_manager, "max_batch_points", 50) or 50))

    tasks: list[dict[str, Any]] = []
    skipped_completed = 0
    for idx, img in enumerate(proj.get("images") or []):
        if not isinstance(img, dict):
            continue
        dst_path = ctx.batch_model.resolve_item_download_path(
            proj, img, batch_generate_dir=batch_dir, fallback_base_path=fallback_bp, index=idx,
        )
        if req.skip_completed and dst_path.is_file() and dst_path.stat().st_size > 0:
            skipped_completed += 1
            continue
        dur = int(img.get("duration") or proj.get("duration") or 4)
        eff_res = req.resolution.strip() or BatchProjectModel.resolve_item_resolution(proj, img, idx, ctx.config_manager)
        pts = int(ctx.config_manager.get_points_for_duration(dur, model=eff_model, resolution=eff_res))
        tpl_id = str(img.get("template_id") or proj.get("template_id") or "")
        tpl = ctx.template_manager.get_batch_template(tpl_id) if hasattr(ctx.template_manager, "get_batch_template") else None
        raw_p = str(img.get("prompt") or "").strip()
        if not raw_p and tpl:
            raw_p = str(tpl.get("content") or "")
        tasks.append({
            "task_uid": f"{proj['id']}::{idx + 1:03d}",
            "project_id": proj["id"],
            "project_name": proj.get("name") or proj["id"],
            "index": idx + 1,
            "prompt": raw_p,
            "single_prompt": True,
            "mode": "VIDEO_FRAMES",
            "model": eff_model,
            "aspect_ratio": eff_ar,
            "resolution": ConfigManager.to_flow_resolution_code(eff_res),
            "resolution_label": eff_res,
            "duration": dur,
            "points": pts,
            "local_image_path": str(img.get("path") or ""),
            "image_name": Path(str(img.get("path") or "")).name,
            "download_path": str(dst_path),
            "voice": str(img.get("voice") or proj.get("voice") or ""),
        })

    remaining = list(tasks)
    batches: list[dict[str, Any]] = []
    b_idx = 0
    while remaining:
        picked = pack_points_knapsack(remaining, max_pts, max_items=0)
        if not picked:
            picked = [remaining[0]]
        uids = {t["task_uid"] for t in picked}
        remaining = [t for t in remaining if t["task_uid"] not in uids]
        b_idx += 1
        batches.append({
            "batch_index": b_idx,
            "batch_id": f"batch_{proj['id']}_{b_idx:02d}",
            "task_count": len(picked),
            "total_points": sum(int(t.get("points") or 0) for t in picked),
            "tasks": picked,
        })

    pushed_count = 0
    if req.push_to_online and batches:
        online = ctx.gateway.get_online_clients(platform="flow")
        for b, c in zip(batches, online):
            cid = str(c.get("client_id") or "")
            if cid and await ctx.gateway.send_run_tasks_to_client_async(cid, b["batch_id"], b["tasks"]):
                pushed_count += 1

    return {
        "ok": True,
        "total_tasks": len(tasks),
        "skipped_completed": skipped_completed,
        "batch_count": len(batches),
        "batches": batches,
        "all_tasks_json": tasks,
        "pushed_count": pushed_count,
    }


@router.post("/relocate/scan")
async def relocate_scan(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ctx.config_manager.load()
    ctx.batch_model.load_all()
    rep = await asyncio.to_thread(
        ctx.batch_model.scan_relocate_status,
        browser_download_dir=str(getattr(ctx.config_manager, "batch_browser_download_dir", "") or ""),
        batch_generate_dir=str(getattr(ctx.config_manager, "batch_generate_dir", "") or ""),
        fallback_base_path=ctx.resolve_active_workspace_base_path(),
    )
    return {"ok": True, **_serialize_relocate_report(rep)}


@router.post("/relocate/execute")
async def relocate_execute(req: RelocateExecReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ctx.config_manager.load()
    ctx.batch_model.load_all()
    rep = await asyncio.to_thread(
        ctx.batch_model.scan_relocate_status,
        browser_download_dir=str(getattr(ctx.config_manager, "batch_browser_download_dir", "") or ""),
        batch_generate_dir=str(getattr(ctx.config_manager, "batch_generate_dir", "") or ""),
        fallback_base_path=ctx.resolve_active_workspace_base_path(),
    )
    if req.project_id:
        filtered = [p for p in (rep.get("projects_reports") or []) if p.get("project_id") == req.project_id]
        rep = {"projects_reports": filtered}
    res = await asyncio.to_thread(BatchProjectModel.relocate_videos, rep)
    return {"ok": True, **res}


@router.post("/import-folder")
async def import_folder(req: ImportFolderReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    fp = Path(req.folder_path.strip())
    if not fp.is_dir():
        raise HTTPException(status_code=400, detail="无效的文件夹路径")
    ctx.path_guard.register_root(fp, persist=True, source="batch_import")
    imgs = sorted(
        [f for f in fp.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS],
        key=lambda x: natural_sort_key(x.name),
    )
    if not imgs:
        raise HTTPException(status_code=400, detail="该文件夹内没有图片文件")
    items = [{"path": str(im.resolve()), "prompt": "", "duration": 4, "single_prompt": True} for im in imgs]
    pname = req.project_name.strip() or fp.name
    proj = await asyncio.to_thread(ctx.batch_model.create_project, pname, items)
    return {"ok": True, "project": proj, "image_count": len(items)}


@router.post("/parse-table")
async def parse_table(req: ParseTableReq) -> dict[str, Any]:
    rows: list[list[str]] = []
    if req.html and "<tr" in req.html.lower():
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(req.html, "html.parser")
            for tr in soup.find_all("tr"):
                cells = [td.get_text(separator="\n").strip() for td in tr.find_all(["td", "th"])]
                if any(cells):
                    rows.append(cells)
        except Exception:
            rows = []
    if not rows and req.text.strip():
        first_ln = next((ln for ln in req.text.splitlines() if ln.strip()), "")
        delim = "\t" if "\t" in first_ln else ","
        rows = [r for r in csv.reader(io.StringIO(req.text), delimiter=delim) if any(c.strip() for c in r)]

    items: list[dict[str, Any]] = []
    for idx, r in enumerate(rows):
        if idx == 0 and any(h in (r[0] if r else "") for h in ("图片", "路径", "path", "name")):
            continue
        p = r[0].strip() if len(r) > 0 else ""
        pr = r[1].strip() if len(r) > 1 else ""
        dur_raw = r[2].strip() if len(r) > 2 else "4"
        try:
            dur = max(3, min(15, int(float(dur_raw))))
        except ValueError:
            dur = 4
        voice = r[3].strip() if len(r) > 3 else ""
        if p or pr:
            items.append({"path": p, "prompt": pr, "duration": dur, "voice": voice, "single_prompt": True})
    return {"ok": True, "count": len(items), "items": items}


@router.post("/apply-presets")
async def apply_presets(req: ApplyPresetsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ctx.batch_model.load_all()
    ctx.template_manager.load_all()
    proj = ctx.batch_model.get_project(req.project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="未找到批量生成项目")

    all_tpls = list(ctx.template_manager.batch_templates or [])
    if req.mode == "random_category":
        pool = [t for t in all_tpls if not req.category or str(t.get("category") or "") == req.category]
        if not pool:
            raise HTTPException(status_code=400, detail="所选分类下暂无可用批量预设模板")
        for img in proj.get("images") or []:
            if isinstance(img, dict):
                chosen = random.choice(pool)
                img["template_id"] = chosen.get("id", "")
                img["prompt"] = str(chosen.get("content") or "")
                img["single_prompt"] = True
    else:
        chosen = next((t for t in all_tpls if str(t.get("id") or "") == req.template_id), None)
        if not chosen:
            raise HTTPException(status_code=404, detail="未找到指定批量预设模板")
        proj["template_id"] = chosen.get("id", "")
        for img in proj.get("images") or []:
            if isinstance(img, dict):
                img["template_id"] = chosen.get("id", "")
                if not str(img.get("prompt") or "").strip():
                    img["prompt"] = str(chosen.get("content") or "")
                img["single_prompt"] = True

    await asyncio.to_thread(ctx.batch_model.save_project, proj)
    return {"ok": True, "project": proj}
