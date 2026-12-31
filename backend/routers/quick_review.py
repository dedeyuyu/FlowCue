# -*- coding: utf-8 -*-
"""
FastAPI Router for 👁️ 快速审核 (Quick Review) in FlowCue v3.0.
100% parity with native Quick Review:
  - Load project / workspace root / external folder / drag-and-drop folders
  - Instant non-blocking suite switching with SQLite WAL metadata cache
  - Save status/note/flip_suggested atomically to `flowcue_review.json`
  - Safe Defer (`暂缓/`), Recycle Bin Delete (`SHFileOperationW`), In-place Horizontal Flip (`-vf hflip` + `_flip_backup/`)
  - Batch Flip all `flip_suggested` clips with live WS progress
  - Per-suite independent AI Audit & AI Rework submission via HeadlessAgyRunner
"""
from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from services.agy_stage_prompts import STAGE_QUICK_REVIEW_AI_AUDIT, STAGE_QUICK_REVIEW_AI_REWORK
from services.quick_review_store import (
    STATUS_APPROVED,
    STATUS_REWORK,
    STATUS_UNREVIEWED,
    collect_suite_review_items,
    discover_suites_from_folder,
    flip_video_horizontal,
    is_flip_only_item,
    is_flip_only_note,
    is_safe_local_dir,
    move_file_to_defer_folder,
    move_file_to_recycle_bin,
    normalize_review_status,
    save_suite_review_updates,
    summarize_review_items,
)

router = APIRouter(prefix="/api/quick-review", tags=["quick-review"])


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


def _enrich_item_fast(ctx: CoreContext, item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    cached = ctx.media_engine.get_cached_meta_fast(item["file_path"])
    if cached:
        out["duration"] = round(float(cached.get("duration") or 0.0), 2)
        out["width"] = int(cached.get("width") or 0)
        out["height"] = int(cached.get("height") or 0)
    else:
        out["duration"] = 0.0
        out["width"] = 0
        out["height"] = 0
    return out


def _serialize_suites_payload(ctx: CoreContext) -> dict[str, Any]:
    suites_out: list[dict[str, Any]] = []
    all_items: list[dict[str, Any]] = []
    true_rework_suites = 0
    true_rework_clips = 0

    for s in ctx.quick_review_suites:
        raw_items = list(s.get("items") or [])
        enriched = [_enrich_item_fast(ctx, it) for it in raw_items]
        all_items.extend(enriched)
        summary = summarize_review_items(enriched)
        tr = [it for it in enriched if normalize_review_status(it.get("status")) == STATUS_REWORK and not is_flip_only_item(it)]
        if tr:
            true_rework_suites += 1
            true_rework_clips += len(tr)
        suites_out.append({
            "suite_dir": s["suite_dir"],
            "suite_name": s["suite_name"],
            "is_flowcue_project": bool(s.get("is_flowcue_project")),
            "summary": summary,
            "true_rework_count": len(tr),
            "items": enriched,
        })

    return {
        "suites": suites_out,
        "summary": summarize_review_items(all_items),
        "suite_count": len(suites_out),
        "true_rework_suites": true_rework_suites,
        "true_rework_clips": true_rework_clips,
        "batch_flip_running": ctx.batch_flip_running,
    }


def _canon_norm(p: str | Path) -> str:
    try:
        return os.path.normcase(str(Path(p).resolve()))
    except OSError:
        return os.path.normcase(os.path.abspath(str(p)))


def _find_item_in_memory(ctx: CoreContext, file_path: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    norm = _canon_norm(file_path)
    for s in ctx.quick_review_suites:
        for it in s.get("items") or []:
            if _canon_norm(it["file_path"]) == norm:
                return s, it
    return None, None


def _schedule_meta_backfill(ctx: CoreContext, items: list[dict[str, Any]]) -> None:
    """Asynchronously probes missing video duration/resolution & pushes incremental WS updates."""
    missing = [
        it for it in items
        if str(it.get("media_type") or "") == "video"
        and it.get("file_path")
        and not ctx.media_engine.get_cached_meta_fast(it["file_path"])
    ]
    if not missing:
        return

    async def _worker() -> None:
        batch_updates: list[dict[str, Any]] = []
        for it in missing[:200]:
            fp = Path(it["file_path"])
            if not fp.is_file():
                continue
            try:
                meta = await ctx.media_engine.get_or_build_meta(fp)
                batch_updates.append({
                    "suite_dir": it.get("suite_dir", ""),
                    "item_key": it.get("item_key", ""),
                    "file_path": str(it["file_path"]),
                    "duration": round(float(meta.get("duration") or 0.0), 2),
                    "width": int(meta.get("width") or 0),
                    "height": int(meta.get("height") or 0),
                })
            except Exception:
                continue
            if len(batch_updates) >= 12:
                ctx.event_bus.publish_threadsafe("quick_review_meta_updated", {"updates": batch_updates})
                batch_updates = []
        if batch_updates:
            ctx.event_bus.publish_threadsafe("quick_review_meta_updated", {"updates": batch_updates})

    try:
        asyncio.get_running_loop().create_task(_worker())
    except RuntimeError:
        pass


class LoadSuitesReq(BaseModel):
    paths: list[str] = Field(default_factory=list)
    append: bool = False


class UpdateItemReq(BaseModel):
    suite_dir: str
    item_key: str = ""
    file_path: str = ""
    status: str | None = None
    note: str | None = None
    flip_suggested: bool | None = None
    source: str = "human"


class FileActionReq(BaseModel):
    file_path: str
    suite_dir: str = ""


class AiActionReq(BaseModel):
    all_suites: bool = False
    suite_dirs: list[str] = Field(default_factory=list)
    only_unreviewed: bool = True


class RevealReq(BaseModel):
    path: str


@router.get("/workspace-projects")
async def get_workspace_projects(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    return await asyncio.to_thread(ctx.list_workspace_projects)


@router.get("/suites")
async def get_suites(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    payload = _serialize_suites_payload(ctx)
    _schedule_meta_backfill(ctx, [it for s in ctx.quick_review_suites for it in (s.get("items") or [])])
    return payload


@router.post("/load-suites")
async def load_suites(req: LoadSuitesReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    valid_paths = [p.strip() for p in (req.paths or []) if p and is_safe_local_dir(p.strip())]
    if not valid_paths:
        raise HTTPException(status_code=400, detail="请提供至少一个有效的本地文件夹路径")

    def _scan_all() -> list[dict[str, Any]]:
        discovered_all: list[dict[str, Any]] = []
        seen_sd: set[str] = set()
        for folder in valid_paths:
            ctx.path_guard.register_root(folder, persist=True, source="quick_review")
            for st in discover_suites_from_folder(folder, include_images=False):
                sd = st["suite_dir"]
                norm_sd = os.path.normcase(os.path.abspath(sd))
                if norm_sd in seen_sd:
                    continue
                seen_sd.add(norm_sd)
                discovered_all.append(st)

        total = len(discovered_all)
        out: list[dict[str, Any]] = []
        for idx, st in enumerate(discovered_all, start=1):
            sd = st["suite_dir"]
            ctx.event_bus.publish_threadsafe(
                "quick_review_load_progress",
                {"current": idx, "total": total, "suite_name": st["suite_name"], "done": False},
            )
            ctx.path_guard.register_root(sd, persist=True, source="quick_review")
            items = collect_suite_review_items(sd, suite_name=st["suite_name"], include_images=False)
            out.append({
                "suite_dir": sd,
                "suite_name": st["suite_name"],
                "is_flowcue_project": bool(st.get("is_flowcue_project")),
                "items": items,
            })
        ctx.event_bus.publish_threadsafe(
            "quick_review_load_progress",
            {"current": total, "total": total, "suite_name": "", "done": True},
        )
        return out

    loaded = await asyncio.to_thread(_scan_all)
    if not req.append:
        ctx.quick_review_suites = loaded
    else:
        existing_idx = {os.path.normcase(os.path.abspath(s["suite_dir"])): i for i, s in enumerate(ctx.quick_review_suites)}
        for suite_obj in loaded:
            norm_sd = os.path.normcase(os.path.abspath(suite_obj["suite_dir"]))
            if norm_sd in existing_idx:
                ctx.quick_review_suites[existing_idx[norm_sd]] = suite_obj
            else:
                existing_idx[norm_sd] = len(ctx.quick_review_suites)
                ctx.quick_review_suites.append(suite_obj)

    # Background thumbnail + metadata prewarm (zero wait for caller!), pushing live duration/resolution via WS
    first_paths = [it["file_path"] for s in loaded for it in (s.get("items") or [])[:24]]
    ctx.media_engine.prewarm_paths_background(first_paths, limit=48)
    _schedule_meta_backfill(ctx, [it for s in loaded for it in (s.get("items") or [])])

    payload = _serialize_suites_payload(ctx)
    await ctx.event_bus.publish("quick_review_suites_changed", {"suite_count": payload["suite_count"], "summary": payload["summary"]})
    return payload


@router.post("/refresh")
async def refresh_suites(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    await asyncio.to_thread(ctx.reload_quick_review_from_disk)
    return _serialize_suites_payload(ctx)


@router.delete("/suites")
async def clear_or_remove_suites(request: Request, suite_dir: str = "") -> dict[str, Any]:
    ctx = _ctx(request)
    if suite_dir:
        norm = os.path.normcase(os.path.abspath(suite_dir))
        ctx.quick_review_suites = [
            s for s in ctx.quick_review_suites if os.path.normcase(os.path.abspath(s["suite_dir"])) != norm
        ]
    else:
        ctx.quick_review_suites = []
    return _serialize_suites_payload(ctx)


@router.post("/item/update")
async def update_item(req: UpdateItemReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok, resolved_dir, err = ctx.path_guard.is_allowed_path(req.suite_dir)
    if not ok or resolved_dir is None:
        raise HTTPException(status_code=403, detail=err)

    upd: dict[str, Any] = {
        "item_key": req.item_key,
        "file_path": req.file_path,
        "source": req.source or "human",
    }
    if req.status is not None:
        upd["status"] = req.status
    if req.note is not None:
        upd["note"] = req.note
    if req.flip_suggested is not None:
        upd["flip_suggested"] = req.flip_suggested

    res = await asyncio.to_thread(save_suite_review_updates, resolved_dir, [upd], default_source=req.source or "human")
    saved = (res.get("saved_items") or [{}])[0]

    # Patch in-memory suite item without full reload
    updated_item = None
    if req.file_path:
        _suite, it = _find_item_in_memory(ctx, req.file_path)
        if it is not None:
            if "status" in saved:
                it["status"] = saved["status"]
            if "note" in saved:
                it["note"] = saved["note"]
            if "flip_suggested" in saved:
                it["flip_suggested"] = bool(saved["flip_suggested"])
            it["source"] = saved.get("source", req.source or "human")
            it["updated_at"] = saved.get("updated_at", "")
            updated_item = _enrich_item_fast(ctx, it)

    await ctx.event_bus.publish("quick_review_item_updated", {"suite_dir": str(resolved_dir), "item": updated_item or saved})
    return {"ok": True, "saved": saved, "item": updated_item}


@router.post("/item/defer")
async def defer_item(req: FileActionReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, resolved, err_p = ctx.path_guard.is_allowed_path(req.file_path, require_media_ext=True)
    if not ok_p or resolved is None:
        raise HTTPException(status_code=403, detail=err_p)

    ok, dest_path, err = await asyncio.to_thread(move_file_to_defer_folder, resolved)
    if not ok:
        raise HTTPException(status_code=500, detail=err or "移入暂缓文件夹失败")

    ctx.media_engine.invalidate(resolved)
    norm_fp = _canon_norm(resolved)
    for s in ctx.quick_review_suites:
        s["items"] = [it for it in (s.get("items") or []) if _canon_norm(it["file_path"]) != norm_fp]

    await ctx.event_bus.publish("quick_review_item_removed", {"file_path": str(resolved), "reason": "deferred", "dest_path": dest_path})
    return {"ok": True, "dest_path": dest_path}


@router.post("/item/delete")
async def delete_item(req: FileActionReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, resolved, err_p = ctx.path_guard.is_allowed_path(req.file_path, require_media_ext=True)
    if not ok_p or resolved is None:
        raise HTTPException(status_code=403, detail=err_p)

    ok, err = await asyncio.to_thread(move_file_to_recycle_bin, resolved)
    if not ok:
        raise HTTPException(status_code=500, detail=err or "移入回收站失败")

    ctx.media_engine.invalidate(resolved)
    norm_fp = _canon_norm(resolved)
    for s in ctx.quick_review_suites:
        s["items"] = [it for it in (s.get("items") or []) if _canon_norm(it["file_path"]) != norm_fp]

    await ctx.event_bus.publish("quick_review_item_removed", {"file_path": str(resolved), "reason": "deleted"})
    return {"ok": True}


async def _flip_single_item(ctx: CoreContext, file_path: Path) -> tuple[bool, str, dict[str, Any] | None]:
    ok, err = await asyncio.to_thread(flip_video_horizontal, file_path, backup=True)
    if not ok:
        return False, err, None

    ctx.media_engine.invalidate(file_path)
    _suite, item = _find_item_in_memory(ctx, str(file_path))
    if item is not None:
        cur_note = str(item.get("note") or "").strip()
        was_flip_only = bool(item.get("flip_suggested")) and is_flip_only_note(cur_note)
        new_note = cur_note if "[已左右翻转]" in cur_note else (f"{cur_note} [已左右翻转]" if cur_note else "[已左右翻转]")
        new_status = STATUS_APPROVED if was_flip_only else normalize_review_status(item.get("status"))
        res = await asyncio.to_thread(
            save_suite_review_updates,
            item["suite_dir"],
            [{
                "item_key": item["item_key"],
                "status": new_status,
                "note": new_note,
                "flip_suggested": False,
                "source": "human",
            }],
            default_source="human",
        )
        saved = (res.get("saved_items") or [{}])[0]
        item["status"] = saved.get("status", new_status)
        item["note"] = saved.get("note", new_note)
        item["flip_suggested"] = False
        item["source"] = saved.get("source", "human")
        item["updated_at"] = saved.get("updated_at", "")
        try:
            st = file_path.stat()
            item["size_bytes"] = int(st.st_size)
            item["mtime"] = float(st.st_mtime)
        except OSError:
            pass
        # Rebuild fresh flipped thumbnail immediately
        try:
            await ctx.media_engine.get_or_build_meta(file_path)
        except Exception:
            pass
        return True, "", _enrich_item_fast(ctx, item)

    return True, "", None


@router.post("/item/flip")
async def flip_item(req: FileActionReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, resolved, err_p = ctx.path_guard.is_allowed_path(req.file_path, require_media_ext=True)
    if not ok_p or resolved is None:
        raise HTTPException(status_code=403, detail=err_p)

    ok, err, updated_item = await _flip_single_item(ctx, resolved)
    if not ok:
        raise HTTPException(status_code=500, detail=err or "左右翻转失败")

    await ctx.event_bus.publish("quick_review_item_updated", {"file_path": str(resolved), "item": updated_item})
    return {"ok": True, "item": updated_item}


@router.post("/batch-flip")
async def batch_flip(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    if ctx.batch_flip_running:
        return {"ok": False, "error": "批量翻转正在进行中"}

    targets = [
        it
        for s in ctx.quick_review_suites
        for it in (s.get("items") or [])
        if bool(it.get("flip_suggested", False)) and it.get("media_type") == "video"
    ]
    if not targets:
        return {"ok": True, "started": False, "total": 0, "message": "当前没有标记「建议翻转」的视频片段"}

    ctx.batch_flip_running = True

    async def _run_batch():
        ok_cnt = 0
        fail_cnt = 0
        errors: list[str] = []
        total = len(targets)
        try:
            for idx, it in enumerate(targets, start=1):
                fp = Path(it["file_path"])
                await ctx.event_bus.publish(
                    "quick_review_batch_flip_progress",
                    {"current": idx, "total": total, "file_name": it.get("file_name", fp.name)},
                )
                ok, err, updated = await _flip_single_item(ctx, fp)
                if ok:
                    ok_cnt += 1
                    await ctx.event_bus.publish("quick_review_item_updated", {"file_path": str(fp), "item": updated})
                else:
                    fail_cnt += 1
                    errors.append(f"{it.get('file_name', fp.name)}: {err}")
        finally:
            ctx.batch_flip_running = False
            await ctx.event_bus.publish(
                "quick_review_batch_flip_done",
                {"ok_count": ok_cnt, "fail_count": fail_cnt, "errors": errors[:10]},
            )

    asyncio.create_task(_run_batch())
    return {"ok": True, "started": True, "total": len(targets)}


@router.post("/ai-audit")
async def ai_audit(req: AiActionReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    target_dirs = [d for d in (req.suite_dirs or []) if is_safe_local_dir(d)]
    if not target_dirs and req.all_suites:
        target_dirs = [s["suite_dir"] for s in ctx.quick_review_suites if is_safe_local_dir(s["suite_dir"])]
    if not target_dirs:
        raise HTTPException(status_code=400, detail="请先载入至少一个视频项目文件夹")

    candidate_suites: list[tuple[str, int]] = []
    total_scanned = 0
    total_clips = 0
    for sd in target_dirs:
        items = collect_suite_review_items(sd, include_images=False)
        total_scanned += len(items)
        pending = [it for it in items if it.get("status") == STATUS_UNREVIEWED] if req.only_unreviewed else items
        if pending:
            candidate_suites.append((sd, len(pending)))
            total_clips += len(pending)

    if total_scanned == 0:
        return {"ok": False, "queued": 0, "error": "所选目录中未扫描到任何视频片段"}
    if not candidate_suites:
        return {"ok": True, "queued": 0, "message": f"全部 {total_scanned} 条视频均已有审核标签（勾选了「仅审未审」）"}

    # Strictly 1 independent AI job per suite!
    jobs: list[dict[str, Any]] = []
    queued_new = 0
    already_queued = 0
    for sd, cnt in candidate_suites:
        h = hashlib.sha1(f"quick_review:{os.path.normcase(os.path.abspath(sd))}:{req.only_unreviewed}".encode("utf-8")).hexdigest()[:12]
        sname = Path(sd).name
        snap = ctx.agy_runner.submit_stage(
            STAGE_QUICK_REVIEW_AI_AUDIT,
            f"AI审核: {sname} ({cnt}条)",
            project_dir=sd,
            context={
                "suite_dirs": [sd],
                "only_unreviewed": bool(req.only_unreviewed),
                "batch_dedup_key": f"quick_review_{h}",
            },
        )
        jobs.append(snap)
        if snap.get("already_queued"):
            already_queued += 1
        else:
            queued_new += 1

    return {
        "ok": True,
        "queued": queued_new,
        "already_queued": already_queued,
        "suite_count": len(candidate_suites),
        "clip_count": total_clips,
        "jobs": jobs,
    }


@router.post("/ai-rework")
async def ai_rework(req: AiActionReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    target_dirs = [d for d in (req.suite_dirs or []) if is_safe_local_dir(d)]
    if not target_dirs and req.all_suites:
        target_dirs = [s["suite_dir"] for s in ctx.quick_review_suites if is_safe_local_dir(s["suite_dir"])]
    if not target_dirs:
        raise HTTPException(status_code=400, detail="请先载入至少一个视频项目文件夹")

    candidate_suites: list[tuple[str, list[dict[str, Any]]]] = []
    total_clips = 0
    total_flip_only = 0
    for sd in target_dirs:
        items = collect_suite_review_items(sd, include_images=False)
        rework_items = [it for it in items if normalize_review_status(it.get("status")) == STATUS_REWORK]
        flip_only = [it for it in rework_items if is_flip_only_item(it)]
        true_rework = [it for it in rework_items if not is_flip_only_item(it)]
        total_flip_only += len(flip_only)
        if true_rework:
            candidate_suites.append((sd, true_rework))
            total_clips += len(true_rework)

    if not candidate_suites:
        if total_flip_only > 0:
            return {
                "ok": True,
                "queued": 0,
                "skipped_flip_only": total_flip_only,
                "message": f"当前 {total_flip_only} 条问题片段全部只是左右镜像反转，请直接点「🔄 一键翻转镜像」（省积分）",
            }
        return {"ok": True, "queued": 0, "message": "当前范围内暂无标记为「待返修」的视频片段"}

    jobs: list[dict[str, Any]] = []
    queued_new = 0
    already_queued = 0
    for sd, clips in candidate_suites:
        item_keys = [str(it["item_key"]) for it in clips]
        sig = ",".join(sorted(item_keys))
        h = hashlib.sha1(f"quick_review_rework:{os.path.normcase(os.path.abspath(sd))}:{sig}".encode("utf-8")).hexdigest()[:12]
        sname = Path(sd).name
        snap = ctx.agy_runner.submit_stage(
            STAGE_QUICK_REVIEW_AI_REWORK,
            f"AI返修: {sname} ({len(clips)}条)",
            project_dir=sd,
            context={
                "suite_dir": sd,
                "item_keys": item_keys,
                "batch_dedup_key": f"quick_review_rework_{h}",
            },
        )
        jobs.append(snap)
        if snap.get("already_queued"):
            already_queued += 1
        else:
            queued_new += 1

    return {
        "ok": True,
        "queued": queued_new,
        "already_queued": already_queued,
        "suite_count": len(candidate_suites),
        "clip_count": total_clips,
        "skipped_flip_only": total_flip_only,
        "jobs": jobs,
    }


@router.post("/reveal")
async def reveal_in_explorer(req: RevealReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, resolved, err_p = ctx.path_guard.is_allowed_path(req.path)
    if not ok_p or resolved is None:
        raise HTTPException(status_code=403, detail=err_p)
    if sys.platform == "win32":
        if resolved.is_file():
            subprocess.Popen(["explorer", "/select,", str(resolved)])
        elif resolved.is_dir():
            subprocess.Popen(["explorer", str(resolved)])
    return {"ok": True}


@router.get("/prefs")
async def get_prefs(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    defaults = {
        "bg_speed": "4x",
        "hover_speed": "2x",
        "hover_sound": True,
        "audio_device_id": "",
        "quick_delete": False,
        "auto_advance": True,
        "card_size": "中图",
        "ai_review_enabled": True,
        "ai_only_unreviewed": True,
    }
    stored = ctx.state_db.get_pref("quick_review_prefs", {})
    if isinstance(stored, dict):
        defaults.update(stored)
    return defaults


@router.put("/prefs")
async def save_prefs(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效的偏好设置")
    cur = ctx.state_db.get_pref("quick_review_prefs", {})
    if not isinstance(cur, dict):
        cur = {}
    cur.update(body)
    ctx.state_db.set_pref("quick_review_prefs", cur)
    return {"ok": True, "prefs": cur}
