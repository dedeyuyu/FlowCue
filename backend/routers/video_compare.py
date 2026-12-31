# -*- coding: utf-8 -*-
"""
FastAPI Router for 🎬 视频比对与语音核对 + 并行气口拼接送 Reels in FlowCue v3.0.
Zero PyQt6 — reuses `services/speech_extractor.py` and `services/video_splice_service.py` verbatim!
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor, as_completed
import difflib
import os
from pathlib import Path
import threading
import time
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from models.project_model import ProjectModel
from services.ffmpeg_helper import FFmpegHelper
from services.quick_review_store import move_file_to_recycle_bin
from services.speech_extractor import SpeechExtractor
from services.video_splice_service import VideoSpliceService

router = APIRouter(prefix="/api/video-compare", tags=["video-compare"])

_STATE_LOCK = threading.RLock()
_VERIFY_STATE: dict[str, Any] = {"running": False, "cancel": False, "job_id": "", "done": 0, "total": 0, "errors": [], "rows": []}
_SPLICE_STATE: dict[str, Any] = {"running": False, "cancel": False, "job_id": "", "done": 0, "total": 0, "outputs": [], "errors": [], "progress": {}}


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


def _build_word_diff(expected: str, actual: str) -> list[dict[str, str]]:
    ew = [w for w in str(expected or "").split() if w]
    aw = [w for w in str(actual or "").split() if w]
    sm = difflib.SequenceMatcher(None, [w.lower() for w in ew], [w.lower() for w in aw])
    out: list[dict[str, str]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            out.append({"type": "equal", "expected": " ".join(ew[i1:i2]), "actual": " ".join(aw[j1:j2])})
        elif tag == "replace":
            out.append({"type": "wrong", "expected": " ".join(ew[i1:i2]), "actual": " ".join(aw[j1:j2])})
        elif tag == "delete":
            out.append({"type": "missing", "expected": " ".join(ew[i1:i2]), "actual": ""})
        elif tag == "insert":
            out.append({"type": "extra", "expected": "", "actual": " ".join(aw[j1:j2])})
    return out


def _get_project_compare_state(ctx: CoreContext, pdir: Path) -> dict[str, Any]:
    ctx.config_manager.load()
    pm = ProjectModel(pdir)
    vdir = pdir / "downloads" / "videos"
    pad_b = float(getattr(ctx.config_manager, "breath_pad_before", 0.15) or 0.15)
    pad_a = float(getattr(ctx.config_manager, "breath_pad_after", 0.15) or 0.15)
    rows: list[dict[str, Any]] = []

    for idx, seg in enumerate(pm.spanish_segments or []):
        sk = ProjectModel.get_segment_key(seg, idx)
        vp = vdir / f"{sk}.mp4"
        has_vid = vp.is_file() and vp.stat().st_size > 0
        if has_vid:
            ctx.path_guard.grant_file(vp)
        cached_asr = SpeechExtractor.load_cached_transcription(vp) if has_vid else None
        asr_text = str((cached_asr or {}).get("text") or seg.get("asr_text") or "")
        words = list((cached_asr or {}).get("words") or seg.get("words") or [])
        vid_dur = float((cached_asr or {}).get("video_duration") or seg.get("actual_duration") or 0.0)
        if has_vid and vid_dur <= 0:
            meta = ctx.media_engine.get_cached_meta_fast(str(vp))
            if meta:
                vid_dur = float(meta.get("duration") or 0.0)
        target_text = str(seg.get("text") or "")
        sim = float(seg.get("similarity") or 0.0)
        if asr_text and target_text and sim <= 0:
            try:
                sim = round(float(SpeechExtractor.calculate_similarity(target_text, asr_text)) * 100.0, 1)
            except Exception:
                sim = 0.0
        cut_in = seg.get("cut_in")
        cut_out = seg.get("cut_out")
        if cut_in is None and words and vid_dur > 0:
            try:
                cr = SpeechExtractor.compute_breath_cut_range(words, target_text, vid_dur, pad_before=pad_b, pad_after=pad_a)
                cut_in = cr.get("cut_in", 0.0)
                cut_out = cr.get("cut_out", vid_dur)
            except Exception:
                cut_in, cut_out = 0.0, vid_dur
        rows.append({
            "index": idx,
            "segment_key": sk,
            "text": target_text,
            "duration": int(seg.get("duration") or 6),
            "has_video": has_vid,
            "video_path": str(vp.resolve()) if has_vid else "",
            "video_duration": round(vid_dur, 3),
            "asr_text": asr_text,
            "words": words,
            "similarity": sim,
            "diff": _build_word_diff(target_text, asr_text) if asr_text else [],
            "cut_in": float(cut_in) if cut_in is not None else 0.0,
            "cut_out": float(cut_out) if cut_out is not None else round(vid_dur, 3),
            "verified_ok": bool(seg.get("verified_ok", False)),
            "marked_delete": bool(seg.get("marked_delete", False)),
        })

    out_dir = pdir / "merged_output"
    merged_mp4 = ""
    manifest_path = ""
    if out_dir.is_dir():
        mp4s = sorted(out_dir.glob("*.mp4"), key=lambda x: x.stat().st_mtime, reverse=True)
        if mp4s:
            merged_mp4 = str(mp4s[0].resolve())
            mp = VideoSpliceService.resolve_manifest_path(mp4s[0])
            if mp and mp.is_file():
                manifest_path = str(mp.resolve())
    return {
        "path": str(pdir.resolve()),
        "project_id": pm.project_id or pdir.name,
        "col1_name": pm.col1_name or pdir.name,
        "custom_srt_text": pm.custom_srt_text or "",
        "pad_before": pad_b,
        "pad_after": pad_a,
        "merged_video_path": merged_mp4,
        "manifest_path": manifest_path,
        "segments": rows,
    }


def build_splice_segments_plan(pdir: Path, pm: ProjectModel, pad_before: float = 0.15, pad_after: float = 0.15) -> list[dict[str, Any]]:
    vdir = pdir / "downloads" / "videos"
    plan: list[dict[str, Any]] = []
    for idx, seg in enumerate(pm.spanish_segments or []):
        sk = ProjectModel.get_segment_key(seg, idx)
        vp = vdir / f"{sk}.mp4"
        if not (vp.is_file() and vp.stat().st_size > 0):
            continue
        cached = SpeechExtractor.load_cached_transcription(vp)
        words = list((cached or {}).get("words") or seg.get("words") or [])
        info = FFmpegHelper.get_media_info(vp)
        vid_dur = float(info.get("duration") or (cached or {}).get("video_duration") or seg.get("duration") or 0.0)
        cut_in = seg.get("cut_in")
        cut_out = seg.get("cut_out")
        if (cut_in is None or cut_out is None) and words and vid_dur > 0:
            try:
                cr = SpeechExtractor.compute_breath_cut_range(words, str(seg.get("text") or ""), vid_dur, pad_before=pad_before, pad_after=pad_after)
                cut_in = cr.get("cut_in", 0.0)
                cut_out = cr.get("cut_out", vid_dur)
            except Exception:
                cut_in, cut_out = 0.0, vid_dur
        ci = max(0.0, float(cut_in or 0.0))
        co = float(cut_out) if (cut_out is not None and float(cut_out) > ci + 0.05) else vid_dur
        plan.append({
            "index": idx,
            "segment_key": sk,
            "video_path": str(vp.resolve()),
            "text": str(seg.get("text") or ""),
            "cut_in": ci,
            "cut_out": max(ci + 0.1, co),
            "words": words,
            "video_duration": vid_dur,
        })
    return plan


def splice_single_project_real(
    ctx: CoreContext,
    pdir: Path,
    *,
    custom_srt_text: str | None = None,
    reuse_existing: bool = False,
    progress_cb=None,
    is_cancelled_cb=None,
) -> tuple[bool, dict[str, Any]]:
    pm = ProjectModel(pdir)
    if custom_srt_text is not None:
        pm.custom_srt_text = custom_srt_text
        pm.save()
    out_dir = pdir / "merged_output"
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = VideoSpliceService.make_safe_output_stem(pm.project_id or pdir.name, max_chars=60)
    out_mp4 = out_dir / f"{safe_stem}.mp4"
    if reuse_existing and out_mp4.is_file() and out_mp4.stat().st_size > 1024:
        mp = VideoSpliceService.resolve_manifest_path(out_mp4)
        return True, {"output_video_path": str(out_mp4.resolve()), "manifest_path": str(mp) if mp else "", "reused": True}

    ctx.config_manager.load()
    pad_b = float(getattr(ctx.config_manager, "breath_pad_before", 0.15) or 0.15)
    pad_a = float(getattr(ctx.config_manager, "breath_pad_after", 0.15) or 0.15)
    seg_plan = build_splice_segments_plan(pdir, pm, pad_before=pad_b, pad_after=pad_a)
    if not seg_plan:
        return False, {"error": "没有可合并的已完成视频片段"}

    ok, res = VideoSpliceService.splice_single_project_plan(
        seg_plan,
        out_mp4,
        project_path=pdir,
        progress_cb=progress_cb,
        is_cancelled_cb=is_cancelled_cb,
    )
    if ok:
        ctx.path_guard.grant_file(out_mp4)
        res.setdefault("output_video_path", str(out_mp4.resolve()))
    return ok, res


class CutPointsReq(BaseModel):
    path: str
    segment_index: int
    cut_in: float = 0.0
    cut_out: float = 0.0
    restore_ai: bool = False


class RecalcCutsReq(BaseModel):
    path: str
    pad_before: float = 0.15
    pad_after: float = 0.15


class MarkReq(BaseModel):
    path: str
    action: str  # mark_ok | unmark | mark_delete | direct_delete | delete_all_marked
    segment_index: int = -1


class VerifyReq(BaseModel):
    project_paths: list[str] = Field(default_factory=list)
    engine: str = "gladia"
    parallel_tasks: int = 2
    parallel_segments: int = 6
    skip_verified: bool = True
    ignore_cache: bool = False
    pad_before: float = 0.15
    pad_after: float = 0.15


class SpliceReq(BaseModel):
    project_paths: list[str] = Field(default_factory=list)
    parallel_tasks: int = 2
    reuse_existing: bool = False
    custom_srt_by_path: dict[str, str] = Field(default_factory=dict)
    send_to_reels: bool = False


@router.get("/state")
async def get_compare_state(request: Request, path: str = Query(..., min_length=1)) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")
    return await asyncio.to_thread(_get_project_compare_state, ctx, pdir)


@router.post("/cut-points")
async def update_cut_points(req: CutPointsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _update():
        pm = ProjectModel(pdir)
        segs = pm.spanish_segments or []
        if not (0 <= req.segment_index < len(segs)):
            raise ValueError("分句索引越界")
        seg = segs[req.segment_index]
        if req.restore_ai:
            seg.pop("cut_in", None)
            seg.pop("cut_out", None)
        else:
            ci = max(0.0, float(req.cut_in))
            co = max(ci + 0.05, float(req.cut_out))
            seg["cut_in"] = round(ci, 3)
            seg["cut_out"] = round(co, 3)
        pm.save()
        return _get_project_compare_state(ctx, pdir)

    try:
        return {"ok": True, **(await asyncio.to_thread(_update))}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))


@router.post("/recalc-cuts")
async def recalc_all_cuts(req: RecalcCutsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _run():
        pm = ProjectModel(pdir)
        vdir = pdir / "downloads" / "videos"
        updated = 0
        for idx, seg in enumerate(pm.spanish_segments or []):
            sk = ProjectModel.get_segment_key(seg, idx)
            vp = vdir / f"{sk}.mp4"
            if not vp.is_file():
                continue
            cached = SpeechExtractor.load_cached_transcription(vp)
            words = list((cached or {}).get("words") or seg.get("words") or [])
            vid_dur = float((cached or {}).get("video_duration") or FFmpegHelper.get_media_info(vp).get("duration") or 0.0)
            if words and vid_dur > 0:
                cr = SpeechExtractor.compute_breath_cut_range(words, str(seg.get("text") or ""), vid_dur, pad_before=req.pad_before, pad_after=req.pad_after)
                seg["cut_in"] = round(float(cr.get("cut_in", 0.0)), 3)
                seg["cut_out"] = round(float(cr.get("cut_out", vid_dur)), 3)
                updated += 1
        pm.save()
        return updated, _get_project_compare_state(ctx, pdir)

    updated, st = await asyncio.to_thread(_run)
    return {"ok": True, "updated": updated, **st}


@router.post("/mark")
async def mark_segment(req: MarkReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _delete_seg_video(pm: ProjectModel, idx: int) -> bool:
        vdir = pdir / "downloads" / "videos"
        seg = pm.spanish_segments[idx]
        sk = ProjectModel.get_segment_key(seg, idx)
        vp = vdir / f"{sk}.mp4"
        if vp.is_file():
            move_file_to_recycle_bin(vp)
            try:
                SpeechExtractor.invalidate_cache(vp)
            except Exception:
                pass
            ctx.media_engine.invalidate(vp)
        seg.pop("cut_in", None)
        seg.pop("cut_out", None)
        seg.pop("asr_text", None)
        seg.pop("words", None)
        seg.pop("similarity", None)
        seg["verified_ok"] = False
        seg["marked_delete"] = False
        return True

    def _run():
        pm = ProjectModel(pdir)
        segs = pm.spanish_segments or []
        deleted = 0
        if req.action == "delete_all_marked":
            for i, s in enumerate(segs):
                if s.get("marked_delete"):
                    _delete_seg_video(pm, i)
                    deleted += 1
        elif 0 <= req.segment_index < len(segs):
            s = segs[req.segment_index]
            if req.action == "mark_ok":
                s["verified_ok"] = True
                s["marked_delete"] = False
            elif req.action == "unmark":
                s["verified_ok"] = False
                s["marked_delete"] = False
            elif req.action == "mark_delete":
                s["marked_delete"] = True
                s["verified_ok"] = False
            elif req.action == "direct_delete":
                _delete_seg_video(pm, req.segment_index)
                deleted = 1
        else:
            raise ValueError("分句索引越界")
        pm.save()
        return deleted, _get_project_compare_state(ctx, pdir)

    try:
        deleted, st = await asyncio.to_thread(_run)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    return {"ok": True, "deleted": deleted, **st}


@router.get("/verify/status")
async def verify_status() -> dict[str, Any]:
    with _STATE_LOCK:
        return dict(_VERIFY_STATE)


@router.post("/verify/stop")
async def verify_stop() -> dict[str, Any]:
    with _STATE_LOCK:
        _VERIFY_STATE["cancel"] = True
    return {"ok": True}


@router.post("/verify")
async def start_verify(req: VerifyReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    valid_dirs = []
    for raw_p in req.project_paths or []:
        ok_p, res, _ = ctx.path_guard.is_allowed_path(raw_p)
        if ok_p and res and res.is_dir():
            valid_dirs.append(res)
    if not valid_dirs:
        raise HTTPException(status_code=400, detail="请至少选择一个项目")
    with _STATE_LOCK:
        if _VERIFY_STATE["running"]:
            return {"ok": False, "error": "已有语音核对任务运行中"}
        job_id = f"verify_{uuid.uuid4().hex[:8]}"
        _VERIFY_STATE.update({"running": True, "cancel": False, "job_id": job_id, "done": 0, "total": 0, "errors": [], "rows": []})

    def _run():
        try:
            ctx.config_manager.load()
            lang = str(getattr(ctx.config_manager, "speech_language", "es") or "es")
            key_pool = SpeechExtractor.create_key_pool(ctx.config_manager, engine=req.engine)
            work_items = []
            for pdir in valid_dirs:
                pm = ProjectModel(pdir)
                vdir = pdir / "downloads" / "videos"
                for idx, seg in enumerate(pm.spanish_segments or []):
                    if req.skip_verified and seg.get("verified_ok"):
                        continue
                    sk = ProjectModel.get_segment_key(seg, idx)
                    vp = vdir / f"{sk}.mp4"
                    if vp.is_file() and vp.stat().st_size > 0:
                        work_items.append((pdir, idx, sk, vp, str(seg.get("text") or "")))
            with _STATE_LOCK:
                _VERIFY_STATE["total"] = len(work_items)
            ctx.event_bus.publish_threadsafe("verify_progress", dict(_VERIFY_STATE))

            def _do_one(item):
                pdir, idx, sk, vp, expected = item
                res = SpeechExtractor.extract_with_pool(
                    vp, req.engine, key_pool, language=lang, use_cache=not req.ignore_cache,
                    cancel_check=lambda: bool(_VERIFY_STATE.get("cancel")),
                )
                return pdir, idx, sk, vp, expected, res

            per_proj_updates: dict[Path, list[tuple[int, dict[str, Any]]]] = {}
            max_w = max(1, min(16, int(req.parallel_segments or 6)))
            with ThreadPoolExecutor(max_workers=max_w) as ex:
                futs = [ex.submit(_do_one, wi) for wi in work_items]
                for fut in as_completed(futs):
                    if _VERIFY_STATE.get("cancel"):
                        break
                    try:
                        pdir, idx, sk, vp, expected, res = fut.result()
                        if isinstance(res, dict) and res.get("success", True) and res.get("text") is not None:
                            txt = str(res.get("text") or "")
                            words = list(res.get("words") or [])
                            vd = float(res.get("video_duration") or FFmpegHelper.get_media_info(vp).get("duration") or 0.0)
                            sim = round(float(SpeechExtractor.calculate_similarity(expected, txt)) * 100.0, 1) if expected and txt else 0.0
                            cr = SpeechExtractor.compute_breath_cut_range(words, expected, vd, pad_before=req.pad_before, pad_after=req.pad_after) if words and vd > 0 else {}
                            upd = {
                                "asr_text": txt,
                                "words": words,
                                "similarity": sim,
                                "cut_in": round(float(cr.get("cut_in", 0.0)), 3) if cr else 0.0,
                                "cut_out": round(float(cr.get("cut_out", vd)), 3) if cr else round(vd, 3),
                                "verified_ok": sim >= 90.0,
                            }
                            per_proj_updates.setdefault(pdir, []).append((idx, upd))
                        else:
                            with _STATE_LOCK:
                                _VERIFY_STATE["errors"].append(f"{pdir.name}/{sk}: {res}")
                    except Exception as exc:
                        with _STATE_LOCK:
                            _VERIFY_STATE["errors"].append(str(exc))
                    with _STATE_LOCK:
                        _VERIFY_STATE["done"] += 1
                    ctx.event_bus.publish_threadsafe("verify_progress", dict(_VERIFY_STATE))

            for pdir, items in per_proj_updates.items():
                pm = ProjectModel(pdir)
                for idx, upd in items:
                    if 0 <= idx < len(pm.spanish_segments or []):
                        pm.spanish_segments[idx].update(upd)
                pm.save()
        finally:
            with _STATE_LOCK:
                _VERIFY_STATE["running"] = False
            ctx.event_bus.publish_threadsafe("verify_progress", dict(_VERIFY_STATE))

    threading.Thread(target=_run, daemon=True, name=f"Verify-{job_id}").start()
    return {"ok": True, "job_id": job_id}


@router.get("/splice/status")
async def splice_status() -> dict[str, Any]:
    with _STATE_LOCK:
        return dict(_SPLICE_STATE)


@router.post("/splice/stop")
async def splice_stop() -> dict[str, Any]:
    with _STATE_LOCK:
        _SPLICE_STATE["cancel"] = True
    return {"ok": True}


@router.post("/splice")
async def start_splice(req: SpliceReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    valid_dirs = []
    for raw_p in req.project_paths or []:
        ok_p, res, _ = ctx.path_guard.is_allowed_path(raw_p)
        if ok_p and res and res.is_dir():
            valid_dirs.append(res)
    if not valid_dirs:
        raise HTTPException(status_code=400, detail="请至少选择一个项目")
    with _STATE_LOCK:
        if _SPLICE_STATE["running"]:
            return {"ok": False, "error": "已有拼接任务运行中"}
        job_id = f"splice_{uuid.uuid4().hex[:8]}"
        _SPLICE_STATE.update({"running": True, "cancel": False, "job_id": job_id, "done": 0, "total": len(valid_dirs), "outputs": [], "errors": [], "progress": {}})

    def _run():
        try:
            def _one(pdir: Path):
                def _pcb(pct: int, msg: str):
                    with _STATE_LOCK:
                        _SPLICE_STATE["progress"][str(pdir)] = {"pct": pct, "msg": msg}
                    ctx.event_bus.publish_threadsafe("splice_progress", dict(_SPLICE_STATE))

                custom_srt = req.custom_srt_by_path.get(str(pdir))
                return splice_single_project_real(
                    ctx,
                    pdir,
                    custom_srt_text=custom_srt,
                    reuse_existing=req.reuse_existing,
                    progress_cb=_pcb,
                    is_cancelled_cb=lambda: bool(_SPLICE_STATE.get("cancel")),
                )

            max_w = max(1, min(4, int(req.parallel_tasks or 2)))
            succeeded_dirs: list[Path] = []
            with ThreadPoolExecutor(max_workers=max_w) as ex:
                fut_map = {ex.submit(_one, d): d for d in valid_dirs}
                for fut in as_completed(fut_map):
                    d = fut_map[fut]
                    try:
                        ok, res = fut.result()
                        if ok:
                            out_p = str(res.get("output_video_path") or "")
                            succeeded_dirs.append(d)
                            with _STATE_LOCK:
                                _SPLICE_STATE["outputs"].append(out_p)
                            if req.send_to_reels and out_p:
                                ctx.event_bus.publish_threadsafe("reels_push_ready", {"video_path": out_p, "project_dir": str(d)})
                        else:
                            with _STATE_LOCK:
                                _SPLICE_STATE["errors"].append(f"{d.name}: {res.get('error', '拼接失败')}")
                    except Exception as exc:
                        with _STATE_LOCK:
                            _SPLICE_STATE["errors"].append(f"{d.name}: {exc}")
                    with _STATE_LOCK:
                        _SPLICE_STATE["done"] += 1
                    ctx.event_bus.publish_threadsafe("splice_progress", dict(_SPLICE_STATE))
            if req.send_to_reels and succeeded_dirs:
                try:
                    ctx.reels_engine.push_spliced_outputs(ctx, succeeded_dirs)
                except Exception:
                    pass
        finally:
            with _STATE_LOCK:
                _SPLICE_STATE["running"] = False
            ctx.event_bus.publish_threadsafe("splice_progress", dict(_SPLICE_STATE))

    threading.Thread(target=_run, daemon=True, name=f"Splice-{job_id}").start()
    return {"ok": True, "job_id": job_id, "total": len(valid_dirs)}
