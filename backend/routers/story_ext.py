# -*- coding: utf-8 -*-
"""
FastAPI Router for 🎬 故事视频 (Story Video) Extended APIs in FlowCue v3.0 (Milestone 4).
Covers:
  - Final Review (`approved` / `reedit` / `pending`) + optional AI re-edit trigger
  - Video Strategy (`video_strategy`, `atlas_recipe`, `song_mode_enabled`)
  - 5-Mode BGM config (`bgm_tracks` + `song_lead`) & Song Asset import/clear
  - Segment Reference-Image CRUD (add / replace backing up to `返修/` / remove+renumber / move)
  - Segment Actions: `delete-rerun`, `clear-blocked`, `quick-10s`, `copy-json`
  - Assets Review (`scan_project_assets`, `set_asset_note`, `export_project_asset_brief`, `export_batch_asset_brief`)
  - AI Edit Brief Markdown export (single & batch)
  - Date Collect (zero double copy), Archive `已完成/`, Download Adopt
  - Outlines TSV import & save
  - 5 dynamic Muse Prompt Templates
  - 5-Platform Single-Window Rolling Pool & RunningHub Anti-Sleep Cruise
  - Colab H3 payload dispatch
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import shutil
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from backend.story_hosted_orchestrator import clear_platform_block
from models import story_edit_notes as sen
from models import story_project_model as spm
from services import muse_sheet_service as mss
from services import story_video_service as svs
from services.agy_stage_prompts import STAGE_EDIT_AND_MERGE_VIDEO
from services.ffmpeg_helper import FFmpegHelper
from services.quick_review_store import move_file_to_rework_folder

router = APIRouter(prefix="/api/story", tags=["story-ext"])


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


def _resolve_root(ctx: CoreContext) -> str:
    ctx.config_manager.load()
    sr = str(getattr(ctx.config_manager, "story_root_dir", "") or "").strip()
    return str(Path(sr).resolve()) if (sr and os.path.isdir(sr)) else ""


# ── Final Review ──────────────────────────────────────────────────────────────

class FinalReviewReq(BaseModel):
    project_dir: str
    status: str = "pending"  # approved | reedit | pending
    note: str = ""
    merged_video_path: str = ""
    trigger_ai_reedit: bool = False


@router.post("/final-review")
async def save_final_review(req: FinalReviewReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")

    def _run():
        _fp, fr_state = sen.save_project_final_review(
            pdir,
            project_name=pdir.name,
            status=req.status,
            note=req.note,
            merged_video_path=req.merged_video_path or None,
        )
        return fr_state

    fr = await asyncio.to_thread(_run)
    job = None
    if req.trigger_ai_reedit and fr.get("status") == "reedit":
        job = ctx.agy_runner.submit_stage(
            STAGE_EDIT_AND_MERGE_VIDEO,
            f"AI重剪: {pdir.name}",
            project_dir=str(pdir),
            context={"project_dir": str(pdir), "project_name": pdir.name, "final_review": fr},
        )
    return {"ok": True, "final_review": fr, "job": job}


# ── Strategy, Atlas Recipe & 5-Mode BGM / Song Lead ───────────────────────────

class StrategySaveReq(BaseModel):
    project_dir: str
    video_strategy: dict[str, Any] = Field(default_factory=dict)
    atlas_recipe: list[str] = Field(default_factory=list)
    song_mode_enabled: bool | None = None


class BgmConfigSaveReq(BaseModel):
    project_dir: str
    bgm_config: dict[str, Any] = Field(default_factory=dict)


class SongImportReq(BaseModel):
    project_dir: str
    audio_path: str
    lyrics: str = ""


@router.get("/strategy")
async def get_strategy(request: Request, path: str = Query(..., min_length=1)) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")
    meta = await asyncio.to_thread(spm.load_project_meta, pdir)
    return {
        "ok": True,
        "video_strategy": meta.get("video_strategy") or {},
        "atlas_recipe": list(meta.get("atlas_recipe") or []),
        "song_mode_enabled": bool(meta.get("song_mode_enabled", False)),
    }


@router.put("/strategy")
async def save_strategy(req: StrategySaveReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")

    def _save():
        meta = spm.load_project_meta(pdir)
        meta["video_strategy"] = dict(req.video_strategy or {})
        meta["atlas_recipe"] = list(req.atlas_recipe or [])
        if req.song_mode_enabled is not None:
            meta["song_mode_enabled"] = bool(req.song_mode_enabled)
        spm.save_project_meta(pdir, meta)
        return meta

    meta = await asyncio.to_thread(_save)
    return {"ok": True, "project_meta": meta}


@router.put("/bgm-config")
async def save_bgm_config(req: BgmConfigSaveReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")

    def _save():
        notes = sen.load_project_edit_notes(pdir)
        norm = sen.normalize_bgm_config(req.bgm_config)
        notes["bgm_config"] = norm
        sen.save_project_edit_notes(pdir, notes)
        return norm

    return {"ok": True, "bgm_config": await asyncio.to_thread(_save)}


@router.post("/song-asset/import")
async def import_song_asset(req: SongImportReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")
    ok_a, src, err_a = ctx.path_guard.validate_safe_external_path(
        req.audio_path.strip(),
        allowed_exts={".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"},
    )
    if not ok_a or src is None:
        raise HTTPException(status_code=403, detail=err_a or "无效音频路径")
    if not src.is_file():
        raise HTTPException(status_code=400, detail="音频文件不存在")

    def _run():
        song_dir = pdir / "song"
        song_dir.mkdir(parents=True, exist_ok=True)
        dest = song_dir / src.name
        if os.path.normcase(str(dest.resolve())) != os.path.normcase(str(src.resolve())):
            shutil.copy2(str(src), str(dest))
        ctx.path_guard.grant_file(dest)
        info = FFmpegHelper.get_media_info(dest)
        dur = float(info.get("duration") or 0.0)
        notes = sen.load_project_edit_notes(pdir)
        cfg = sen.normalize_bgm_config(notes.get("bgm_config"))
        cfg.update({
            "mode": "song_lead",
            "bgm_path": str(dest.resolve()).replace("\\", "/"),
            "bgm_title": dest.stem,
            "song_duration_s": round(dur, 2),
            "song_lyrics": req.lyrics.strip() or cfg.get("song_lyrics", ""),
            "volume": 1.0,
            "ducking": False,
            "song_mute_original": True,
        })
        notes["bgm_config"] = sen.normalize_bgm_config(cfg)
        sen.save_project_edit_notes(pdir, notes)
        meta = spm.load_project_meta(pdir)
        meta["song_mode_enabled"] = True
        spm.save_project_meta(pdir, meta)
        return notes["bgm_config"]

    return {"ok": True, "bgm_config": await asyncio.to_thread(_run)}


@router.delete("/song-asset")
async def clear_song_asset(request: Request, project_dir: str = Query(..., min_length=1)) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")

    def _run():
        notes = sen.load_project_edit_notes(pdir)
        cfg = sen.normalize_bgm_config(notes.get("bgm_config"))
        if cfg.get("mode") == "song_lead":
            cfg["mode"] = "none"
        cfg["bgm_path"] = ""
        cfg["bgm_title"] = ""
        cfg["song_duration_s"] = 0.0
        notes["bgm_config"] = sen.normalize_bgm_config(cfg)
        sen.save_project_edit_notes(pdir, notes)
        meta = spm.load_project_meta(pdir)
        meta["song_mode_enabled"] = False
        spm.save_project_meta(pdir, meta)
        return notes["bgm_config"]

    return {"ok": True, "bgm_config": await asyncio.to_thread(_run)}


# ── Segment Ref-Image CRUD & Actions ──────────────────────────────────────────

class RefAddReq(BaseModel):
    segment_dir: str
    source_paths: list[str] = Field(default_factory=list)


class RefReplaceReq(BaseModel):
    segment_dir: str
    old_image_path: str
    new_source_path: str


class RefRemoveReq(BaseModel):
    segment_dir: str
    image_path: str


class RefMoveReq(BaseModel):
    segment_dir: str
    image_path: str
    delta: int = -1


class SegDeleteRerunReq(BaseModel):
    project_dir: str
    segment_name: str
    video_path: str = ""
    rerun_platform: str = ""


class SegClearBlockedReq(BaseModel):
    project_dir: str
    segment_dir: str = ""
    segment_name: str
    prompt: str | None = None


class SegQuick10sReq(BaseModel):
    project_dir: str
    segment_name: str = ""
    apply_all: bool = False
    duration: int = 10


class SegCopyJsonReq(BaseModel):
    project_dir: str
    segment_name: str = ""
    platform: str = "flow"


@router.post("/segment/ref-images/add")
async def ref_images_add(req: RefAddReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, sdir, err_p = ctx.path_guard.is_allowed_path(req.segment_dir)
    if not ok_p or sdir is None or not sdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效分镜目录")
    valid_srcs: list[str] = []
    for p in req.source_paths:
        ok_s, s_res, _ = ctx.path_guard.validate_safe_external_path(
            p,
            allowed_exts={".png", ".jpg", ".jpeg", ".webp", ".bmp"},
        )
        if ok_s and s_res is not None and s_res.is_file():
            valid_srcs.append(str(s_res))
    if not valid_srcs:
        raise HTTPException(status_code=400, detail="请选择有效的本地图片文件")
    res = await asyncio.to_thread(spm.add_segment_ref_images, sdir, valid_srcs)
    return {"ok": True, "images": res}


@router.post("/segment/ref-images/replace")
async def ref_images_replace(req: RefReplaceReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, sdir, err_p = ctx.path_guard.is_allowed_path(req.segment_dir)
    if not ok_p or sdir is None or not sdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效分镜目录")
    ok_ns, ns_res, err_ns = ctx.path_guard.validate_safe_external_path(
        req.new_source_path,
        allowed_exts={".png", ".jpg", ".jpeg", ".webp", ".bmp"},
    )
    if not ok_ns or ns_res is None:
        raise HTTPException(status_code=403, detail=err_ns or "无效新图片路径")
    if not ns_res.is_file():
        raise HTTPException(status_code=400, detail="新图片文件不存在")
    ok_old, old_res, err_old = ctx.path_guard.is_allowed_path(req.old_image_path, require_media_ext=True)
    if not ok_old or old_res is None:
        raise HTTPException(status_code=403, detail=err_old or "无效旧图片路径")
    new_p = await asyncio.to_thread(spm.replace_segment_ref_image, sdir, str(old_res), str(ns_res))
    ctx.media_engine.invalidate(old_res)
    ctx.path_guard.grant_file(new_p)
    return {"ok": True, "new_path": str(new_p)}


@router.post("/segment/ref-images/remove")
async def ref_images_remove(req: RefRemoveReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, sdir, err_p = ctx.path_guard.is_allowed_path(req.segment_dir)
    if not ok_p or sdir is None or not sdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效分镜目录")
    res = await asyncio.to_thread(spm.remove_segment_ref_image, sdir, req.image_path)
    return {"ok": True, "images": res}


@router.post("/segment/ref-images/move")
async def ref_images_move(req: RefMoveReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, sdir, err_p = ctx.path_guard.is_allowed_path(req.segment_dir)
    if not ok_p or sdir is None or not sdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效分镜目录")
    res = await asyncio.to_thread(spm.move_segment_ref_image, sdir, req.image_path, req.delta)
    return {"ok": True, "images": res}


@router.post("/segment/delete-rerun")
async def segment_delete_rerun(req: SegDeleteRerunReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")
    archived_to = ""
    if req.video_path:
        ok_v, v_res, err_v = ctx.path_guard.is_allowed_path(req.video_path, require_media_ext=True)
        if not ok_v or v_res is None:
            raise HTTPException(status_code=403, detail=err_v or "无效视频路径")
        if v_res.is_file():
            ok_mv, dest, _ = await asyncio.to_thread(move_file_to_rework_folder, pdir, v_res)
            if ok_mv:
                archived_to = dest
                ctx.media_engine.invalidate(v_res)
    if req.rerun_platform:
        await asyncio.to_thread(
            ctx.story_hosted.start_rolling_pool,
            req.rerun_platform,
            [str(pdir)],
            single_window=False,
        )
    return {"ok": True, "archived_path": archived_to}


@router.post("/segment/clear-blocked")
async def segment_clear_blocked(req: SegClearBlockedReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")
    if req.prompt is not None and req.segment_dir:
        ok_sd, sd_res, err_sd = ctx.path_guard.is_allowed_path(req.segment_dir)
        if not ok_sd or sd_res is None:
            raise HTTPException(status_code=403, detail=err_sd or "无效分镜目录")
        if sd_res.is_dir():
            await asyncio.to_thread(spm.save_segment_prompt, sd_res, req.prompt)
    ok = await asyncio.to_thread(clear_platform_block, pdir, req.segment_name)
    return {"ok": ok}


@router.post("/segment/quick-10s")
async def segment_quick_10s(req: SegQuick10sReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")

    def _run():
        proj = spm.scan_story_project(pdir)
        segs = proj.get("segments") or []
        updated = 0
        for s in segs:
            sn = str(s.get("name") or "")
            if not req.apply_all and req.segment_name and sn != req.segment_name:
                continue
            plat = str(s.get("platform") or "flow")
            spm.set_story_segment_engine(pdir, sn, plat, duration=max(3, min(30, int(req.duration or 10))))
            updated += 1
        return updated

    return {"ok": True, "updated": await asyncio.to_thread(_run)}


@router.post("/segment/copy-json")
async def segment_copy_json(req: SegCopyJsonReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")

    def _build():
        proj = spm.scan_story_project(pdir)
        if req.segment_name:
            seg = next((s for s in (proj.get("segments") or []) if str(s.get("name") or "") == req.segment_name), None)
            if not seg:
                raise ValueError("未找到指定分镜")
            plat = str(seg.get("platform") or req.platform or "flow").lower()
            if plat == "runninghub":
                return spm.build_single_segment_runninghub_payload(proj, seg)
            return spm.build_single_segment_story_payload(proj, seg)
        plat = str(req.platform or "flow").lower()
        if plat == "muse":
            return spm.build_muse_tasks_payload([proj], only_incomplete=False)
        if plat == "dola":
            return spm.build_dola_tasks_payload([proj], only_incomplete=False)
        if plat == "pixverse":
            return spm.build_pixverse_tasks_payload([proj], only_incomplete=False)
        if plat == "runninghub":
            return spm.build_runninghub_tasks_payload([proj], only_incomplete=False)
        if plat == "colab_h3":
            return spm.build_colab_h3_tasks_payload([proj], only_incomplete=False)
        return spm.build_story_tasks_payload([proj], only_incomplete=False)

    try:
        payload = await asyncio.to_thread(_build)
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    return {"ok": True, "payload": payload}


# ── Assets Review & Brief Exports ─────────────────────────────────────────────

class AssetNoteReq(BaseModel):
    project_dir: str
    asset_key: str
    note: str
    asset_meta: dict[str, Any] = Field(default_factory=dict)


class ExportBriefReq(BaseModel):
    project_dirs: list[str] = Field(default_factory=list)
    scope_label: str = ""


@router.get("/assets")
async def get_story_assets(request: Request, path: str = Query(..., min_length=1)) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")

    def _run():
        proj = spm.scan_story_project(pdir)
        raw_assets = spm.scan_project_assets(pdir, segments=proj.get("segments"))
        notes = sen.load_project_edit_notes(pdir)
        out = []
        for a in raw_assets:
            item = dict(a)
            ap = str(item.get("path") or "")
            if ap and os.path.isfile(ap):
                ctx.path_guard.grant_file(ap)
            key = str(item.get("key") or item.get("rel_path") or item.get("name") or "")
            item["asset_key"] = key
            item["note"] = sen.get_asset_note(notes, key)
            out.append(item)
        return out

    return {"ok": True, "assets": await asyncio.to_thread(_run)}


@router.put("/assets/note")
async def save_story_asset_note(req: AssetNoteReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")

    def _save():
        notes = sen.load_project_edit_notes(pdir)
        sen.set_asset_note(notes, req.asset_key, req.note, asset_meta=req.asset_meta or None)
        sen.save_project_edit_notes(pdir, notes)

    await asyncio.to_thread(_save)
    return {"ok": True}


@router.post("/assets/export-brief")
async def export_asset_brief(req: ExportBriefReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    valid: list[Path] = []
    for p in req.project_dirs:
        if not p:
            continue
        ok_d, d_res, _ = ctx.path_guard.is_allowed_path(p)
        if ok_d and d_res is not None and d_res.is_dir():
            valid.append(d_res)
    if not valid:
        raise HTTPException(status_code=400, detail="请选择至少一个有效的已授权故事项目")

    def _run():
        if len(valid) == 1:
            pdir = valid[0]
            proj = spm.scan_story_project(pdir)
            notes = sen.load_project_edit_notes(pdir)
            out_p, md = sen.export_project_asset_brief(proj, pdir, notes)
            return str(out_p), md
        sr = _resolve_root(ctx) or str(valid[0].parent)
        pairs = [(spm.scan_story_project(d), sen.load_project_edit_notes(d)) for d in valid]
        out_p, md = sen.export_batch_asset_brief(sr, pairs)
        return str(out_p), md

    out_p, md = await asyncio.to_thread(_run)
    return {"ok": True, "path": out_p, "markdown": md}


@router.post("/export-brief")
async def export_edit_brief(req: ExportBriefReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    valid: list[Path] = []
    for p in req.project_dirs:
        if not p:
            continue
        ok_d, d_res, _ = ctx.path_guard.is_allowed_path(p)
        if ok_d and d_res is not None and d_res.is_dir():
            valid.append(d_res)
    if not valid:
        raise HTTPException(status_code=400, detail="请选择至少一个有效的已授权故事项目")

    def _run():
        from models import story_edit_rules as ser
        rules = ser.load_global_edit_rules(ctx.data_dir)
        if len(valid) == 1:
            pdir = valid[0]
            proj = spm.scan_story_project(pdir)
            notes = sen.load_project_edit_notes(pdir)
            out_p, md = sen.export_ai_edit_brief(proj, pdir, notes, global_edit_rules=rules)
            return str(out_p), md
        sr = _resolve_root(ctx) or str(valid[0].parent)
        pairs = [(spm.scan_story_project(d), sen.load_project_edit_notes(d)) for d in valid]
        out_p, md = sen.export_batch_ai_edit_brief(sr, pairs, scope_label=req.scope_label)
        return str(out_p), md

    out_p, md = await asyncio.to_thread(_run)
    return {"ok": True, "path": out_p, "markdown": md}


# ── Collect by Date, Archive, Download Adopt, Outlines, Muse Prompts ──────────

class ProjectDirsReq(BaseModel):
    project_dirs: list[str] = Field(default_factory=list)
    export_root_dir: str = ""
    date_str: str = ""


class OutlinesImportReq(BaseModel):
    root_dir: str = ""
    raw_text: str


class OutlineSaveReq(BaseModel):
    project_dir: str
    outline: str


@router.post("/collect-by-date")
async def collect_by_date(req: ProjectDirsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ctx.config_manager.load()
    export_root = req.export_root_dir.strip() or str(getattr(ctx.config_manager, "story_export_root_dir", "") or "").strip()
    if not export_root:
        raise HTTPException(status_code=400, detail="请先在「统一设置 -> 目录路径」配置故事成片归位上传目录")
    ok_er, er_res, err_er = ctx.path_guard.validate_safe_external_path(export_root)
    if not ok_er or er_res is None:
        raise HTTPException(status_code=403, detail=err_er or "无效归位目录")

    valid_dirs: list[Path] = []
    for d in req.project_dirs:
        if not d:
            continue
        ok_d, d_res, _ = ctx.path_guard.is_allowed_path(d)
        if ok_d and d_res is not None and d_res.is_dir():
            valid_dirs.append(d_res)

    def _run():
        projs = [spm.scan_story_project(d) for d in valid_dirs]
        if not projs:
            raise ValueError("未找到有效故事项目")
        return spm.collect_story_merged_videos_by_date(projs, str(er_res), date_str=req.date_str.strip())

    try:
        res = await asyncio.to_thread(_run)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    return {"ok": True, **res}


@router.post("/archive-completed")
async def archive_completed(req: ProjectDirsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    sr = _resolve_root(ctx)
    if not sr:
        raise HTTPException(status_code=400, detail="尚未配置故事视频根目录")

    def _run():
        archive_dir = Path(sr) / "已完成"
        archive_dir.mkdir(parents=True, exist_ok=True)
        moved: list[str] = []
        errors: list[str] = []
        for raw_d in req.project_dirs:
            ok_d, src, _ = ctx.path_guard.is_allowed_path(raw_d)
            if not ok_d or src is None or not src.is_dir():
                continue
            dest = archive_dir / src.name
            i = 2
            while dest.exists():
                dest = archive_dir / f"{src.name}_{i}"
                i += 1
            try:
                shutil.move(str(src), str(dest))
                moved.append(str(dest))
            except Exception as exc:
                errors.append(f"{src.name}: {exc}")
        return moved, errors

    moved, errors = await asyncio.to_thread(_run)
    return {"ok": len(errors) == 0, "moved_count": len(moved), "moved": moved, "errors": errors}


@router.post("/adopt-downloads")
async def adopt_downloads(req: ProjectDirsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ctx.config_manager.load()
    adopt_root = str(getattr(ctx.config_manager, "story_adopt_root_dir", "") or "").strip()

    valid_dirs: list[Path] = []
    for d in req.project_dirs:
        if not d:
            continue
        ok_d, d_res, _ = ctx.path_guard.is_allowed_path(d)
        if ok_d and d_res is not None and d_res.is_dir():
            valid_dirs.append(d_res)

    def _run():
        projs = [spm.scan_story_project(d) for d in valid_dirs]
        extra = [adopt_root] if adopt_root and os.path.isdir(adopt_root) else None
        return svs.adopt_downloaded_videos_for_projects(projs, extra_dirs=extra)

    res = await asyncio.to_thread(_run)
    return {"ok": True, **(res if isinstance(res, dict) else {"result": res})}


@router.post("/outlines/import")
async def import_outlines(req: OutlinesImportReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    sr = req.root_dir.strip() or _resolve_root(ctx)
    if not sr or not os.path.isdir(sr):
        raise HTTPException(status_code=400, detail="请先配置有效的故事视频根目录")
    created = await asyncio.to_thread(spm.import_story_outlines_from_tsv, Path(sr), req.raw_text)
    return {"ok": True, "created_count": len(created), "created": created}


@router.put("/outline")
async def save_outline(req: OutlineSaveReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效故事项目路径")
    await asyncio.to_thread(spm.save_story_outline, pdir, req.outline)
    return {"ok": True}


@router.get("/muse/prompts")
async def get_muse_prompts(request: Request, path: str = Query("")) -> dict[str, Any]:
    ctx = _ctx(request)
    ctx.config_manager.load()
    sheet_url = str(getattr(ctx.config_manager, "muse_sheet_url", "") or "（请在设置中填写 Muse 表格链接）")
    tab_name = str(getattr(ctx.config_manager, "muse_sheet_tab", "") or "故事视频")
    proj_name = Path(path).name if path else "当前项目"
    templates = [
        {
            "id": "submit_all",
            "title": "1. 全量/待生成派单指令",
            "prompt": f"请使用 FlowCue MCP 读取故事项目【{proj_name}】的待生成分镜，上传参考图至 Google Drive 并按标准列顺序追加写入 Muse 派单表（{sheet_url}，工作表：{tab_name}）。绝不覆盖已有行。",
        },
        {
            "id": "submit_rework",
            "title": "2. 仅返修重提派单指令",
            "prompt": f"请检查故事项目【{proj_name}】的 edit_notes.json 中标记为「需返修」的分镜，使用最新版本提示词与参考图重新提交一轮（Round+1）至 Muse 派单表（{sheet_url}，工作表：{tab_name}）。",
        },
        {
            "id": "check_and_download",
            "title": "3. 轮询检查进度并回收视频",
            "prompt": f"请读取 Muse 派单表（{sheet_url}，工作表：{tab_name}）中项目【{proj_name}】的所有任务状态，将已完成且尚未本地保存的 MP4 下载到该项目 videos/ 目录，并自动将原返修片段升级为「已返修」。",
        },
        {
            "id": "compliance_rewrite",
            "title": "4. Muse 合规改词过审指令",
            "prompt": f"请扫描故事项目【{proj_name}】中触发 [平台限制] 或 Muse 敏感词拦截的分镜提示词，保持剧情反转爽感与镜头语言不变，改写为 100% 过审安全版并保存回对应分镜。",
        },
        {
            "id": "batch_submit",
            "title": "5. 多项目合并打包提交指令",
            "prompt": f"请将所有已勾选的故事项目按同一批次 manifest 与上传脚本（PS1）顺序合并写入 Muse 派单表（{sheet_url}，工作表：{tab_name}），严禁并发抢行写入。",
        },
    ]
    return {"ok": True, "templates": templates}


# ── 5-Platform Rolling Pool & RH Cruise & Colab H3 Dispatch ───────────────────

class RollingPoolStartReq(BaseModel):
    platform: str
    project_dirs: list[str] = Field(default_factory=list)
    group: str = ""
    pro_group: str = ""
    max_parallel: int = 2
    single_window: bool = True


class PlatformOnlyReq(BaseModel):
    platform: str


class RhCruiseReq(BaseModel):
    enable: bool = True


class ColabDispatchReq(BaseModel):
    project_dirs: list[str] = Field(default_factory=list)
    only_incomplete: bool = True


@router.get("/hosted/status")
async def story_hosted_status(request: Request) -> dict[str, Any]:
    return {"ok": True, **_ctx(request).story_hosted.get_snapshot()}


@router.post("/hosted/start-pool")
async def story_hosted_start_pool(req: RollingPoolStartReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    valid: list[str] = []
    for p in req.project_dirs:
        if not p:
            continue
        ok_d, d_res, _ = ctx.path_guard.is_allowed_path(p)
        if ok_d and d_res is not None and d_res.is_dir():
            valid.append(str(d_res))
    if not valid:
        raise HTTPException(status_code=400, detail="请先勾选至少一个有效的已授权故事项目")
    return await asyncio.to_thread(
        ctx.story_hosted.start_rolling_pool,
        req.platform,
        valid,
        group=req.group,
        pro_group=req.pro_group,
        max_parallel=req.max_parallel,
        single_window=req.single_window,
    )


@router.post("/hosted/stop-pool")
async def story_hosted_stop_pool(req: PlatformOnlyReq, request: Request) -> dict[str, Any]:
    return _ctx(request).story_hosted.stop_rolling_pool(req.platform)


@router.post("/hosted/rh-cruise")
async def story_rh_cruise(req: RhCruiseReq, request: Request) -> dict[str, Any]:
    sh = _ctx(request).story_hosted
    return sh.start_rh_cruise() if req.enable else sh.stop_rh_cruise()


@router.post("/colab/dispatch")
async def story_colab_dispatch(req: ColabDispatchReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    valid_dirs: list[Path] = []
    for d in req.project_dirs:
        if not d:
            continue
        ok_d, d_res, _ = ctx.path_guard.is_allowed_path(d)
        if ok_d and d_res is not None and d_res.is_dir():
            valid_dirs.append(d_res)
    valid = [spm.scan_story_project(d) for d in valid_dirs]
    if not valid:
        raise HTTPException(status_code=400, detail="请至少选择一个有效的已授权故事项目")
    payload = await asyncio.to_thread(spm.build_colab_h3_tasks_payload, valid, only_incomplete=req.only_incomplete)
    tasks = list((payload or {}).get("tasks") or [])
    clients = ctx.gateway.get_online_clients(platform="colab")
    dispatched = 0
    if clients and tasks:
        cid = str(clients[0]["client_id"])
        ok = await ctx.gateway.send_tasks_to_client_async(cid, "story_colab_h3", tasks)
        if ok:
            dispatched = len(tasks)
    return {"ok": True, "task_count": len(tasks), "online_colab": len(clients), "dispatched": dispatched, "payload": payload}
