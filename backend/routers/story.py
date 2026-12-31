# -*- coding: utf-8 -*-
"""
FastAPI Router for 🎬 故事视频 (Story Video) in FlowCue v3.0.
Reuses `models/story_project_model.py`, `models/story_edit_notes.py`, `models/story_edit_rules.py`,
`services/story_edit_engine.py`, and `services/muse_sheet_service.py` (100% pure Python, zero PyQt6).
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import hashlib
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from models import story_edit_notes as sen
from models import story_edit_rules as ser
from models import story_project_model as spm
from services import muse_sheet_service as mss
from services.agy_stage_prompts import (
    STAGE_EDIT_AND_MERGE_VIDEO,
    STAGE_MUSE_COMPLIANCE_REWORK,
    STAGE_MUSE_SHEET_SUBMIT,
    STAGE_PLAN_STORY_BGM,
    STAGE_PLAN_STORY_VIDEOS,
    STAGE_REWORK_STORY_VIDEOS,
)
from services.quick_review_store import move_file_to_rework_folder

router = APIRouter(prefix="/api/story", tags=["story"])


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


def _resolve_story_root(ctx: CoreContext, override: str = "") -> str:
    if override.strip() and os.path.isdir(override.strip()):
        return str(Path(override.strip()).resolve())
    ctx.config_manager.load()
    sr = str(getattr(ctx.config_manager, "story_root_dir", "") or "").strip()
    if sr and os.path.isdir(sr):
        return str(Path(sr).resolve())
    return ""


class SetRootReq(BaseModel):
    story_root_dir: str


class SaveSegmentReq(BaseModel):
    project_dir: str
    segment_dir: str
    segment_name: str
    prompt: str | None = None
    platform: str | None = None
    duration: int | None = None
    model: str = ""
    mode: str = ""
    apply_all: bool = False


class SegmentReviewReq(BaseModel):
    project_dir: str
    segment_name: str
    status: str = "unreviewed"  # approved | rework | edit | reworked | unreviewed
    note: str = ""
    tag_color: str | None = None
    global_note: str | None = None
    archive_video: bool = False
    video_path: str = ""


class StoryDispatchReq(BaseModel):
    project_dirs: list[str] = Field(default_factory=list)
    platform: str = "muse"  # muse | flow | dola | pixverse | runninghub


class MuseSyncReq(BaseModel):
    project_dirs: list[str] = Field(default_factory=list)
    sheet_url: str = ""
    auto_download: bool = False


class MuseSubmitReq(BaseModel):
    project_dirs: list[str] = Field(default_factory=list)
    sheet_url: str = ""
    tab_name: str = ""
    drive_folder_url: str = ""
    mode: str = "all_pending"  # all_pending | only_rework | selected_segments | force_all
    only_segment_names: list[str] = Field(default_factory=list)
    assign_mode: str = "auto_assign"
    submit_to_ai: bool = True


class StoryMergeReq(BaseModel):
    project_dir: str
    bgm_path: str = ""
    bgm_volume: float = 0.16


class StoryAiStageReq(BaseModel):
    stage: str
    project_dirs: list[str] = Field(default_factory=list)
    force: bool = False
    strategy: dict[str, Any] | None = None
    orchestrate_source: str = ""
    atlas_recipe: list[str] = Field(default_factory=list)


@router.get("/overview")
async def get_overview(request: Request, root_dir: str = "") -> dict[str, Any]:
    ctx = _ctx(request)

    def _build():
        sr = _resolve_story_root(ctx, root_dir)
        projects: list[dict[str, Any]] = []
        if sr:
            ctx.path_guard.register_root(sr, persist=True, source="story_root")
            raw_list = spm.scan_story_root(Path(sr))
            for p in raw_list:
                raw_dir = p.get("dir") or p.get("project_dir") or ""
                if not raw_dir:
                    continue
                pdir = Path(raw_dir)
                segs = p.get("segments") or []
                done_cnt = int(p.get("completed_segments") or sum(1 for s in segs if s.get("video_path")))
                merged = spm.find_latest_merged_video(pdir, p.get("name") or pdir.name)
                notes = sen.load_project_edit_notes(pdir)
                rsum = sen.get_project_review_summary(p, notes)
                fr = sen.get_final_review_state(notes)
                bgm_c = sen.normalize_bgm_config(notes.get("bgm_config"))
                c_info = spm.read_merged_collected_marker(pdir) or {}
                meta = spm.load_project_meta(pdir)
                blocked_cnt = sum(
                    1
                    for s in segs
                    if int((sen.get_segment_note_state(notes, str(s.get("name") or "")) or {}).get("platform_block_count") or 0) > 0
                )
                has_merged = bool(merged.get("exists") or p.get("has_completed_merged") or c_info.get("collected"))
                projects.append({
                    "name": p.get("name") or pdir.name,
                    "project_dir": str(pdir.resolve()),
                    "segment_count": len(segs),
                    "completed_count": done_cnt,
                    "is_all_done": len(segs) > 0 and done_cnt >= len(segs),
                    "platforms": sorted({str(s.get("platform") or "flow") for s in segs}),
                    "has_merged": has_merged,
                    "merged_path": str(merged.get("path") or p.get("ai_merged_video_path") or p.get("merged_video_path") or ""),
                    "outline": str(p.get("outline") or "")[:200],
                    "rework_count": len(rsum.get("rework_segments") or []),
                    "edit_note_count": len(rsum.get("edit_segments") or []),
                    "approved_count": int(rsum.get("approved_count") or 0),
                    "blocked_count": blocked_cnt,
                    "final_review_status": str(fr.get("status") or "pending"),
                    "collected_date": str(c_info.get("date") or ""),
                    "collected_dest": str(c_info.get("dest_path") or ""),
                    "video_strategy": meta.get("video_strategy") or {},
                    "has_song_lead": bgm_c.get("mode") == "song_lead",
                })
        rules = ser.load_global_edit_rules(ctx.data_dir)
        muse_url = str(getattr(ctx.config_manager, "muse_sheet_url", "") or "")
        return {
            "story_root_dir": sr,
            "projects": projects,
            "global_edit_rules": rules,
            "muse_sheet_url": muse_url,
            "online_by_platform": ctx.gateway.get_status_dict().get("by_platform") or {},
            "story_hosted": ctx.story_hosted.get_snapshot() if hasattr(ctx, "story_hosted") else None,
        }

    return await asyncio.to_thread(_build)


@router.post("/root")
async def set_story_root(req: SetRootReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    sr = req.story_root_dir.strip()
    if not sr or not os.path.isdir(sr):
        raise HTTPException(status_code=400, detail="无效的故事视频根目录")
    ctx.config_manager.load()
    ctx.config_manager.story_root_dir = str(Path(sr).resolve())
    ctx.config_manager.save()
    ctx.path_guard.register_root(sr, persist=True, source="story_root")
    return {"ok": True, "story_root_dir": ctx.config_manager.story_root_dir}


@router.get("/detail")
async def get_story_detail(request: Request, path: str = Query(..., min_length=1)) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, resolved, err_p = ctx.path_guard.is_allowed_path(path)
    if not ok_p or resolved is None or not resolved.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")

    def _load():
        ctx.path_guard.register_root(resolved, persist=False, source="story_detail")
        proj = spm.scan_story_project(resolved)
        notes = sen.load_project_edit_notes(resolved)
        merged = spm.find_latest_merged_video(resolved, proj.get("name") or resolved.name)
        latest_job = ctx.story_edit_manager.get_latest_job_for_project(str(resolved)) if hasattr(ctx, "story_edit_manager") else None
        segs_notes = notes.get("segments") if isinstance(notes, dict) and isinstance(notes.get("segments"), dict) else {}

        segs_out = []
        for idx, s in enumerate(proj.get("segments") or []):
            sn = str(s.get("name") or f"SEG{idx + 1:02d}")
            nst = sen.get_segment_note_state(notes, sn)
            vp = str(s.get("video_path") or "")
            if vp and os.path.isfile(vp):
                ctx.path_guard.grant_file(vp)
            raw_imgs = s.get("images") or []
            norm_imgs: list[str] = []
            for img in raw_imgs:
                ip = str(img.get("path") if isinstance(img, dict) else img or "").strip()
                if ip and os.path.isfile(ip):
                    ctx.path_guard.grant_file(ip)
                    norm_imgs.append(ip)
            cached = ctx.media_engine.get_cached_meta_fast(vp) if vp else None
            rev_status = str(nst.get("review_status") or "待审核")
            n_mode = str(nst.get("note_mode") or "none")
            edit_note = str(nst.get("edit_note") or "")
            rework_note = str(nst.get("rework_note") or "")
            is_approved = bool(nst.get("approved")) or rev_status == "✅ 通过"
            is_reworked = bool(nst.get("reworked")) or n_mode == "reworked" or rev_status == "🔄 已返修"
            is_rework = n_mode == "rework" or rev_status in ("🔁 需返修", "🔁 需重生成")
            is_edit = n_mode == "edit" or rev_status in ("✂️ 剪辑备注", "✂️ 需精剪")
            display_note = rework_note if (is_rework or is_reworked) else (edit_note or rework_note)
            ui_status = "approved" if is_approved else ("reworked" if is_reworked else ("rework" if is_rework else ("edit" if is_edit else "unreviewed")))
            seg_raw_entry = segs_notes.get(sn) if isinstance(segs_notes.get(sn), dict) else {}
            pbc = max(0, int(nst.get("platform_block_count") or seg_raw_entry.get("platform_block_count") or 0))
            is_blocked = pbc > 0 or "[平台限制]" in str(display_note or "")
            row = {
                "index": idx,
                "name": sn,
                "clean_stem": str(s.get("clean_stem") or sn),
                "dir": str(s.get("dir") or ""),
                "prompt": str(s.get("prompt") or ""),
                "readme": str(s.get("readme") or ""),
                "duration": int(s.get("duration") or 10),
                "platform": str(s.get("platform") or "flow"),
                "engine_label": str(s.get("engine_label") or s.get("platform") or ""),
                "engine_model": str(s.get("engine_model") or ""),
                "mode": str(s.get("mode") or ""),
                "images": norm_imgs,
                "video_path": vp if (vp and os.path.isfile(vp)) else "",
                "completed": bool(s.get("completed") and vp and os.path.isfile(vp)),
                "muse_safety_hits": list(s.get("muse_safety_hits") or []),
                "dola_sensitive_hits": list(s.get("dola_sensitive_hits") or []),
                "review_status": ui_status,
                "note_mode": n_mode,
                "edit_note": edit_note,
                "rework_note": rework_note,
                "review_note": display_note,
                "tag_color": str(nst.get("tag_color") or ""),
                "platform_block_count": pbc,
                "is_platform_blocked": is_blocked,
                "video_duration": round(float(cached.get("duration") or 0.0), 2) if cached else 0.0,
                "video_width": int(cached.get("width") or 0) if cached else 0,
                "video_height": int(cached.get("height") or 0) if cached else 0,
            }
            segs_out.append(row)

        merged_path = str(merged.get("path") or proj.get("ai_merged_video_path") or proj.get("merged_video_path") or "")
        if merged_path and os.path.isfile(merged_path):
            ctx.path_guard.grant_file(merged_path)
            merged["path"] = merged_path
            merged["exists"] = True

        return {
            "name": proj.get("name") or resolved.name,
            "project_dir": str(resolved),
            "outline": str(proj.get("outline") or ""),
            "segments": segs_out,
            "merged": merged,
            "global_note": str((notes or {}).get("global_note") or ""),
            "final_review": sen.get_final_review_state(notes),
            "bgm_config": sen.normalize_bgm_config((notes or {}).get("bgm_config")),
            "project_meta": spm.load_project_meta(resolved),
            "review_summary": sen.get_project_review_summary(proj, notes),
            "collected_info": spm.read_merged_collected_marker(resolved) or {},
            "latest_edit_job": latest_job,
        }

    return await asyncio.to_thread(_load)


@router.put("/segment")
async def save_story_segment(req: SaveSegmentReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")

    def _save():
        if req.prompt is not None and req.segment_dir:
            sdir = Path(req.segment_dir)
            if sdir.is_dir():
                spm.save_segment_prompt(sdir, req.prompt)
        if req.platform:
            spm.set_story_segment_engine(
                pdir,
                None if req.apply_all else req.segment_name,
                req.platform,
                duration=req.duration,
                model=req.model,
                mode=req.mode,
                apply_all=req.apply_all,
            )

    await asyncio.to_thread(_save)
    return {"ok": True}


@router.post("/review")
async def review_story_segment(req: SegmentReviewReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")

    def _run():
        archived_to = ""
        if req.archive_video and req.video_path:
            ok_v, vres, _ = ctx.path_guard.is_allowed_path(req.video_path, require_media_ext=True)
            if ok_v and vres and vres.is_file():
                ok_mv, dest, _ = move_file_to_rework_folder(pdir, vres)
                if ok_mv:
                    archived_to = dest
                    ctx.media_engine.invalidate(vres)

        notes = sen.load_project_edit_notes(pdir)
        st_norm = str(req.status or "unreviewed").strip().lower()
        if req.global_note is not None:
            notes["global_note"] = str(req.global_note)
        if st_norm == "approved":
            sen.set_segment_approved(notes, req.segment_name, approved=True)
            if req.note:
                sen.set_segment_note(notes, req.segment_name, note_mode="edit", edit_note=req.note, review_status="approved")
        elif st_norm == "rework":
            sen.set_segment_note(notes, req.segment_name, note_mode="rework", rework_note=req.note, review_status="rework")
        elif st_norm == "edit":
            sen.set_segment_note(notes, req.segment_name, note_mode="edit", edit_note=req.note, review_status="unreviewed")
        elif st_norm == "reworked":
            sen.set_segment_note(notes, req.segment_name, review_status="reworked", rework_note=req.note if req.note else None)
        else:
            sen.set_segment_approved(notes, req.segment_name, approved=False)
            sen.set_segment_note(notes, req.segment_name, note_mode="none", edit_note="", rework_note="", review_status="unreviewed")
        if req.tag_color is not None:
            sen.set_segment_tag_color(notes, req.segment_name, req.tag_color)
        sen.save_project_edit_notes(pdir, notes)
        return archived_to

    archived = await asyncio.to_thread(_run)
    return {"ok": True, "archived_path": archived}


@router.post("/dispatch")
async def dispatch_story_tasks(req: StoryDispatchReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    plat = str(req.platform or "muse").strip().lower()
    clients = ctx.gateway.get_online_clients(platform=plat)
    if not clients:
        return {"ok": False, "error": f"当前没有在线的 {plat.upper()} 浏览器连接至 :18188 网关"}

    valid_projects = []
    for raw_d in req.project_dirs or []:
        ok_p, pdir, _ = ctx.path_guard.is_allowed_path(raw_d)
        if ok_p and pdir and pdir.is_dir():
            valid_projects.append(spm.scan_story_project(pdir))
    if not valid_projects:
        raise HTTPException(status_code=400, detail="请至少选择一个故事项目")

    if plat == "muse":
        built = spm.build_muse_tasks_payload(valid_projects, only_incomplete=True)
    elif plat == "dola":
        built = spm.build_dola_tasks_payload(valid_projects, only_incomplete=True)
    elif plat == "pixverse":
        built = spm.build_pixverse_tasks_payload(valid_projects, only_incomplete=True)
    elif plat == "runninghub":
        built = spm.build_runninghub_tasks_payload(valid_projects, only_incomplete=True)
    else:
        built = spm.build_story_tasks_payload(valid_projects, only_incomplete=True, platform_filter="flow")

    tasks = list(built.get("tasks") or []) if isinstance(built, dict) else []
    if not tasks:
        return {"ok": True, "dispatched": 0, "message": f"所选项目没有待生成的 {plat.upper()} 分镜"}

    # Distribute tasks evenly across available online clients of that platform
    dispatched = 0
    per_client = max(1, (len(tasks) + len(clients) - 1) // len(clients))
    for i, c in enumerate(clients):
        chunk = tasks[i * per_client : (i + 1) * per_client]
        if not chunk:
            break
        ok = await ctx.gateway.send_tasks_to_client_async(str(c["client_id"]), f"story_{plat}_{i+1}", chunk)
        if ok:
            dispatched += len(chunk)
    return {"ok": True, "dispatched": dispatched, "clients_used": min(len(clients), len(tasks))}


@router.post("/muse/sync")
async def sync_muse_sheet(req: MuseSyncReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ctx.config_manager.load()
    sheet_url = req.sheet_url.strip() or str(getattr(ctx.config_manager, "muse_sheet_url", "") or "").strip()
    tab_name = str(getattr(ctx.config_manager, "muse_sheet_tab", "") or "故事视频").strip()
    if not sheet_url:
        raise HTTPException(status_code=400, detail="请先配置 Muse 派单 Google 表格链接")

    def _sync():
        fetched = mss.fetch_muse_sheet_rows(sheet_url, tab_name=tab_name)
        if not isinstance(fetched, dict) or not fetched.get("ok"):
            raise RuntimeError(str((fetched or {}).get("error") or "拉取 Muse 表格失败"))
        rows = list(fetched.get("rows") or [])
        statuses = []
        downloaded = 0
        for raw_d in req.project_dirs or []:
            ok_p, pdir, _ = ctx.path_guard.is_allowed_path(raw_d)
            if not ok_p or pdir is None or not pdir.is_dir():
                continue
            proj = spm.scan_story_project(pdir)
            st_map = mss.compute_project_muse_status(proj, rows)
            seg_by_name = {str(s.get("name") or ""): s for s in (proj.get("segments") or [])}
            done_cnt = 0
            matched_cnt = 0
            if isinstance(st_map, dict):
                for seg_name, info in st_map.items():
                    if not isinstance(info, dict):
                        continue
                    if info.get("task_id") or info.get("sheet_status") or info.get("status"):
                        matched_cnt += 1
                    st_val = str(info.get("state") or info.get("sheet_status") or "").lower()
                    if st_val in ("done", "completed", "ready_to_download", "已出片") or info.get("video_url"):
                        done_cnt += 1
                    if req.auto_download and info.get("video_url") and info.get("ready_to_download", True):
                        seg_dict = seg_by_name.get(seg_name)
                        if seg_dict and not seg_dict.get("video_path"):
                            dl_res = mss.download_muse_segment_video(
                                pdir,
                                seg_dict,
                                str(info["video_url"]),
                                task_id=str(info.get("task_id") or ""),
                                round_no=int(info.get("round_no") or info.get("round") or 1),
                            )
                            if isinstance(dl_res, dict) and dl_res.get("ok"):
                                downloaded += 1
            statuses.append({
                "project_name": proj.get("name") or pdir.name,
                "matched_count": matched_cnt,
                "done_count": done_cnt,
                "status": st_map,
            })
        return {"rows_fetched": len(rows), "statuses": statuses, "downloaded": downloaded}

    try:
        res = await asyncio.to_thread(_sync)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"ok": True, **res}


@router.post("/muse/submit")
async def submit_muse_packed(req: MuseSubmitReq, request: Request) -> dict[str, Any]:
    """Generates combined manifest + PS1 upload script via `build_combined_submission_batch` and queues 1 AI job."""
    ctx = _ctx(request)
    valid_dirs: list[Path] = []
    for raw_d in req.project_dirs or []:
        ok_p, pdir, _ = ctx.path_guard.is_allowed_path(raw_d)
        if ok_p and pdir and pdir.is_dir():
            valid_dirs.append(pdir)
    if not valid_dirs:
        raise HTTPException(status_code=400, detail="请至少勾选一个故事项目")

    ctx.config_manager.load()
    sheet_url = req.sheet_url.strip() or str(getattr(ctx.config_manager, "muse_sheet_url", "") or "").strip()
    tab_name = req.tab_name.strip() or str(getattr(ctx.config_manager, "muse_sheet_tab", "") or "故事视频").strip()
    sheet_id = mss.extract_spreadsheet_id(sheet_url) if sheet_url else ""
    drive_id = mss.extract_drive_folder_id(req.drive_folder_url.strip()) if req.drive_folder_url.strip() else ""
    mode = str(req.mode or "all_pending").strip().lower()

    def _build_batch():
        projs = [spm.scan_story_project(d) for d in valid_dirs]
        batch_root = ctx.data_dir / "muse_batches"
        batch_root.mkdir(parents=True, exist_ok=True)
        return mss.build_combined_submission_batch(
            projs,
            None,
            sheet_id=sheet_id,
            sheet_tab=tab_name,
            drive_root_id=drive_id,
            include_rework=(mode in ("only_rework", "force_all", "selected_segments")),
            rework_only=(mode == "only_rework"),
            only_segment_names=req.only_segment_names or None,
            assign_mode=req.assign_mode or "auto_assign",
            batch_root_dir=batch_root,
            write_files=True,
            write_per_project_manifests=True,
        )

    batch_res = await asyncio.to_thread(_build_batch)
    manifest_path = str(batch_res.get("manifest_path") or batch_res.get("combined_manifest_path") or "")
    ps1_path = str(batch_res.get("ps1_path") or batch_res.get("upload_ps1_path") or "")
    row_count = int(batch_res.get("row_count") or batch_res.get("total_rows") or len(batch_res.get("rows") or []))
    skipped_count = int(batch_res.get("skipped_count") or 0)

    snap = None
    if req.submit_to_ai:
        sig = hashlib.sha1("|".join(sorted(str(d) for d in valid_dirs)).encode("utf-8")).hexdigest()[:10]
        snap = ctx.agy_runner.submit_stage(
            STAGE_MUSE_SHEET_SUBMIT,
            f"Muse 打包派单 ({len(valid_dirs)}个故事 · {row_count}行)",
            project_dir=str(valid_dirs[0].parent),
            context={
                "project_dirs": [str(d) for d in valid_dirs],
                "project_names": [d.name for d in valid_dirs],
                "sheet_url": sheet_url,
                "sheet_tab": tab_name,
                "drive_folder_url": req.drive_folder_url.strip(),
                "mode": mode,
                "manifest_path": manifest_path,
                "ps1_path": ps1_path,
                "row_count": row_count,
                "batch_dedup_key": f"muse_submit_{sig}_{mode}",
            },
        )
    return {
        "ok": True,
        "manifest_path": manifest_path,
        "ps1_path": ps1_path,
        "row_count": row_count,
        "skipped_count": skipped_count,
        "batch": batch_res,
        "job": snap,
    }


@router.post("/merge")
async def merge_story_video(req: StoryMergeReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")

    def _submit():
        proj = spm.scan_story_project(pdir)
        clips = []
        for s in proj.get("segments") or []:
            vp = str(s.get("video_path") or "")
            if vp and os.path.isfile(vp):
                clips.append({"source": vp, "segment_name": s.get("name") or ""})
        if not clips:
            raise ValueError("该项目尚无已完成的视频片段可合并")
        plan: dict[str, Any] = {
            "project_dir": str(pdir),
            "project_name": proj.get("name") or pdir.name,
            "clips": clips,
        }
        if req.bgm_path and os.path.isfile(req.bgm_path):
            plan["bgm_tracks"] = [{"path": req.bgm_path, "volume": float(req.bgm_volume)}]
        return ctx.story_edit_manager.submit_job(plan)

    try:
        job = await asyncio.to_thread(_submit)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    return {"ok": True, "job": job}


@router.get("/edit-job/{job_id}")
async def get_story_edit_job(job_id: str, request: Request) -> dict[str, Any]:
    job = _ctx(request).story_edit_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="未找到剪辑任务")
    return {"ok": True, "job": job}


@router.put("/edit-rules")
async def save_story_edit_rules(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效剪辑规则")
    saved = await asyncio.to_thread(ser.save_global_edit_rules, ctx.data_dir, body)
    return {"ok": True, "global_edit_rules": saved}


@router.post("/ai-stage")
async def trigger_story_ai_stage(req: StoryAiStageReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    allowed = {
        STAGE_PLAN_STORY_VIDEOS,
        STAGE_REWORK_STORY_VIDEOS,
        STAGE_MUSE_COMPLIANCE_REWORK,
        STAGE_PLAN_STORY_BGM,
        STAGE_EDIT_AND_MERGE_VIDEO,
    }
    if req.stage not in allowed:
        raise HTTPException(status_code=400, detail=f"不支持的故事视频 AI 阶段: {req.stage}")

    jobs = []
    for raw_d in req.project_dirs or []:
        ok_p, pdir, _ = ctx.path_guard.is_allowed_path(raw_d)
        if not ok_p or pdir is None or not pdir.is_dir():
            continue
        notes = sen.load_project_edit_notes(pdir)
        proj = spm.scan_story_project(pdir)
        rsum = sen.get_project_review_summary(proj, notes)
        if req.stage == STAGE_EDIT_AND_MERGE_VIDEO:
            rw_cnt = len(rsum.get("rework_segments") or [])
            if rw_cnt > 0 and not req.force:
                return {
                    "ok": False,
                    "rework_blocked": True,
                    "rework_count": rw_cnt,
                    "project_name": pdir.name,
                    "error": f"项目「{pdir.name}」仍有 {rw_cnt} 个待返修分镜，请先处理或确认强制剪辑",
                }
        if req.stage == STAGE_PLAN_STORY_VIDEOS and (req.strategy or req.atlas_recipe):
            meta = spm.load_project_meta(pdir)
            if req.strategy:
                meta["video_strategy"] = dict(req.strategy)
            if req.atlas_recipe:
                meta["atlas_recipe"] = list(req.atlas_recipe)
            spm.save_project_meta(pdir, meta)

        job_ctx: dict[str, Any] = {
            "project_dir": str(pdir),
            "project_name": pdir.name,
            "orchestrate_source": req.orchestrate_source,
            "atlas_recipe": list(req.atlas_recipe or []),
        }
        if req.strategy:
            job_ctx["video_strategy"] = req.strategy
        if req.stage == STAGE_EDIT_AND_MERGE_VIDEO:
            job_ctx["global_edit_rules"] = ser.load_global_edit_rules(ctx.data_dir)
            job_ctx["bgm_config"] = sen.normalize_bgm_config(notes.get("bgm_config"))
            job_ctx["final_review"] = sen.get_final_review_state(notes)
            job_ctx["review_summary"] = rsum

        snap = ctx.agy_runner.submit_stage(
            req.stage,
            pdir.name,
            project_dir=str(pdir),
            context=job_ctx,
        )
        jobs.append(snap)
    return {"ok": True, "queued": len(jobs), "jobs": jobs}
