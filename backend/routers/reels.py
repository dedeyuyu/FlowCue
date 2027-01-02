# -*- coding: utf-8 -*-
"""
FastAPI Router for 🎞️ 批量 Reels (Batch Reels) in FlowCue v3.0 (Milestone 3).
Full 100% production parity:
  - Native VideoKit Electron host lifecycle, Win32 HWND docking/popout, control proxy
  - Real `%APPDATA%\\videokit` preset store + dual backup + 14-day snapshots
  - Multi-workspace merged project scanner (`处理片段清单.json` + `reels_card_helper`)
  - Inline card-meta writeback + packed Canva AI title cards trigger
  - Pure-software 1-click Auto-Equip (both VideoKit engine mode AND local queue mode)
  - External video Gladia ASR (`POST /api/reels/external-asr`)
  - Real FFmpeg subtitle burn + `自动调速 ≤2分58秒 (SRT同步)` + parallel GPU export + cancel
  - Export titles/presets TSV/CSV
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from datetime import datetime
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from backend.reels_engine import (
    backup_presets_with_snapshots,
    read_real_videokit_presets,
    scan_merged_projects,
)
from models.project_model import ProjectModel
from models.storage_manager import StorageManager
from services.agy_stage_prompts import STAGE_REELS_DESIGN_TITLE_CARD
from services.ffmpeg_helper import FFmpegHelper
from services.quick_review_store import VIDEO_EXTENSIONS, natural_sort_key
from services.reels_card_helper import (
    extract_canva_template_name,
    extract_title_spoken_text,
    get_daily_title_cards_dir,
    parse_srt_segments,
    plan_batch_reels_auto_configure,
    resolve_phone_card_file,
    suggest_title_card_output_path,
)
from services.speech_extractor import SpeechExtractor
from services.story_edit_engine import build_video_encoder_args, detect_best_h264_encoder

router = APIRouter(prefix="/api/reels", tags=["reels"])
_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_REELS_PREF_KEY = "v3_batch_reels_tasks"
_REELS_PRESETS_PREF_KEY = "v3_batch_reels_subtitle_presets"

_EXPORT_LOCK = threading.RLock()
_EXPORT_CANCEL = False

DEFAULT_SUBTITLE_PRESETS = [
    "默认白字黑边",
    "黄字粗描边",
    "高对比字幕",
    "暖金祈祷字幕",
    "极简无底字幕",
]


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


def _load_tasks(ctx: CoreContext) -> list[dict[str, Any]]:
    stored = ctx.state_db.get_pref(_REELS_PREF_KEY, [])
    return list(stored) if isinstance(stored, list) else []


def _save_tasks(ctx: CoreContext, tasks: list[dict[str, Any]]) -> None:
    ctx.state_db.set_pref(_REELS_PREF_KEY, tasks)


def _discover_subtitle_presets(ctx: CoreContext) -> list[str]:
    presets: list[str] = []

    def _add(nm: Any) -> None:
        s = str(nm or "").strip()
        if s and s not in presets:
            presets.append(s)

    # 1. REAL `%APPDATA%\videokit\videokit-presets\local-storage-presets.json` presets first!
    try:
        real_vk = read_real_videokit_presets()
        for nm in real_vk.get("subtitle_presets") or []:
            _add(nm)
    except Exception:
        pass

    # 2. User-saved v3 Batch Reels custom presets
    custom_v3 = ctx.state_db.get_pref(_REELS_PRESETS_PREF_KEY, [])
    if isinstance(custom_v3, list):
        for item in custom_v3:
            _add(item.get("name") if isinstance(item, dict) else item)

    # 3. Any custom subtitle presets saved in ConfigManager
    cm = ctx.config_manager
    cm.load()
    raw_custom = getattr(cm, "reels_subtitle_presets", None) or getattr(cm, "subtitle_presets", None)
    if isinstance(raw_custom, dict):
        for k in raw_custom.keys():
            _add(k)
    elif isinstance(raw_custom, list):
        for item in raw_custom:
            _add(item.get("name") if isinstance(item, dict) else item)

    # 4. Fallback defaults only when nothing found
    if not presets:
        presets.extend(DEFAULT_SUBTITLE_PRESETS)
    return presets


def _build_project_lookup(ctx: CoreContext) -> dict[str, dict[str, Any]]:
    lookup: dict[str, dict[str, Any]] = {}
    for it in scan_merged_projects(ctx):
        vp = str(it.get("video_path") or "").strip()
        pdir = str(it.get("project_dir") or "").strip()
        ci = it.get("cards_info") or {}
        meta = {
            "project_id": it.get("project_name") or (Path(pdir).name if pdir else ""),
            "project_dir": pdir,
            "srt_path": it.get("srt_path") or "",
            "words": list(it.get("words") or []),
            "duration": float(it.get("duration") or 0.0),
            "col1_name": "",
            "col7_notes": "",
            "title_brief": str(ci.get("title_brief") or ""),
            "title_spoken_text": str(ci.get("title_spoken_text") or ""),
            "title_card_path": str(ci.get("title_card_path") or ""),
            "title_card_end_sec": ci.get("title_card_end_sec"),
            "phone_card_name": str(ci.get("phone_card_name") or ""),
            "phone_card_path": str(ci.get("phone_card_path") or ""),
            "phone_card_start_sec": ci.get("phone_card_start_sec", 30.0),
        }
        if pdir and os.path.isdir(pdir):
            try:
                pm = ProjectModel(Path(pdir))
                meta["project_id"] = pm.project_id or meta["project_id"]
                meta["col1_name"] = pm.col1_name or ""
                meta["col7_notes"] = pm.col7_notes or ""
                meta["title_brief"] = pm.title_brief or meta["title_brief"]
                meta["title_spoken_text"] = pm.title_spoken_text or meta["title_spoken_text"]
                meta["title_card_path"] = pm.title_card_path or meta["title_card_path"]
                meta["title_card_end_sec"] = pm.title_card_end_sec
                meta["phone_card_name"] = pm.phone_card_name or meta["phone_card_name"]
                meta["phone_card_path"] = pm.phone_card_path or meta["phone_card_path"]
            except Exception:
                pass
        if vp:
            lookup[os.path.normcase(str(Path(vp).resolve()))] = meta
            lookup[vp.replace("\\", "/").strip().lower()] = meta
        if pdir:
            lookup[os.path.normcase(str(Path(pdir).resolve()))] = meta
    return lookup


def _load_subtitle_for_video(video_path: Path) -> tuple[str, list[dict[str, Any]], str]:
    srt_cand = video_path.with_suffix(".srt")
    if srt_cand.is_file():
        segs = parse_srt_segments(srt_cand)
        raw = srt_cand.read_text(encoding="utf-8", errors="ignore")
        return str(srt_cand), segs, raw
    txt_cand = video_path.with_suffix(".txt")
    if txt_cand.is_file():
        raw = txt_cand.read_text(encoding="utf-8", errors="ignore")
        return str(txt_cand), [], raw
    return "", [], ""


def _fmt_srt_ts(sec: float) -> str:
    ms_total = max(0, int(round(float(sec) * 1000.0)))
    hh = ms_total // 3_600_000
    mm = (ms_total % 3_600_000) // 60_000
    ss = (ms_total % 60_000) // 1000
    ms = ms_total % 1000
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"


def _build_scaled_srt_text(
    srt_segments: list[dict[str, Any]],
    *,
    speed: float = 1.0,
    trim_before_sec: float = 0.0,
) -> str:
    lines: list[str] = []
    idx_out = 1
    sp = max(0.25, float(speed or 1.0))
    for seg in srt_segments:
        txt = str(seg.get("text") or "").strip()
        if not txt:
            continue
        st = float(seg.get("start") or 0.0)
        ed = float(seg.get("end") or st + 0.5)
        if trim_before_sec > 0.05:
            if ed <= trim_before_sec + 0.1:
                continue
            if st < trim_before_sec:
                st = trim_before_sec
        st_s = st / sp
        ed_s = max(st_s + 0.1, ed / sp)
        lines.append(f"{idx_out}\n{_fmt_srt_ts(st_s)} --> {_fmt_srt_ts(ed_s)}\n{txt}\n")
        idx_out += 1
    return "\n".join(lines)


def _escape_ffmpeg_sub_path(fp: Path) -> str:
    s = str(fp.resolve()).replace("\\", "/")
    s = s.replace(":", "\\:")
    s = s.replace("'", "\\'")
    return s


def _build_atempo_chain(speed: float) -> str:
    rem = float(speed)
    parts: list[str] = []
    while rem > 2.0:
        parts.append("atempo=2.0")
        rem /= 2.0
    while rem < 0.5:
        parts.append("atempo=0.5")
        rem /= 0.5
    parts.append(f"atempo={rem:.4f}")
    return ",".join(parts)


class ImportReelsReq(BaseModel):
    paths: list[str] = Field(default_factory=list)
    from_workspace: bool = False


class AutoEquipReq(BaseModel):
    date_str: str = ""
    apply_subtitle_preset: bool = True
    apply_title_card: bool = True
    trim_leading_subtitles: bool = True
    apply_phone_card: bool = True
    phone_card_start_sec: float = 30.0


class UpdateReelsTaskReq(BaseModel):
    task_id: str
    fields: dict[str, Any] = Field(default_factory=dict)


class DeleteReelsTasksReq(BaseModel):
    task_ids: list[str] = Field(default_factory=list)


class ExportReelsReq(BaseModel):
    task_ids: list[str] = Field(default_factory=list)
    output_dir: str = ""
    limit_under_3min: bool = True
    burn_subtitles: bool = True
    parallel: int = 2


class CardMetaUpdateReq(BaseModel):
    project_dir: str
    title_brief: str | None = None
    phone_card_name: str | None = None


class AiTitleCardsReq(BaseModel):
    project_dirs: list[str] = Field(default_factory=list)


class HostWindowReq(BaseModel):
    parent_hwnd: int = 0
    x: int = 0
    y: int = 0
    width: int = 800
    height: int = 600
    visible: bool = True
    docked: bool = True


class EngineLoadTaskReq(BaseModel):
    item: dict[str, Any] = Field(default_factory=dict)


class EngineLoadBatchReq(BaseModel):
    items: list[dict[str, Any]] = Field(default_factory=list)


class EngineToggleReq(BaseModel):
    enabled: bool = True


class EngineCommandReq(BaseModel):
    endpoint: str
    payload: dict[str, Any] = Field(default_factory=dict)


class ExternalAsrReq(BaseModel):
    task_id: str = ""
    video_path: str = ""
    engine: str = "gladia"


class ExportTitlesPresetsReq(BaseModel):
    use_engine: bool = False


class ReelsPresetReq(BaseModel):
    name: str
    action: str = "add"  # add | delete


@router.get("/overview")
async def get_overview(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _build():
        ctx.config_manager.load()
        tasks = _load_tasks(ctx)
        for t in tasks:
            for k in ("video_path", "title_card_path", "phone_card_path"):
                p = str(t.get(k) or "").strip()
                if p and os.path.isfile(p):
                    ctx.path_guard.grant_file(p)
        title_dir = str(getattr(ctx.config_manager, "reels_title_cards_dir", "") or "")
        phone_dir = str(getattr(ctx.config_manager, "reels_phone_cards_dir", "") or "")
        if title_dir and os.path.isdir(title_dir):
            ctx.path_guard.register_root(title_dir, persist=False, source="reels_cards")
        if phone_dir and os.path.isdir(phone_dir):
            ctx.path_guard.register_root(phone_dir, persist=False, source="reels_cards")

        enc_info = detect_best_h264_encoder()
        return {
            "tasks": tasks,
            "subtitle_presets": _discover_subtitle_presets(ctx),
            "title_cards_dir": title_dir,
            "phone_cards_dir": phone_dir,
            "encoder": str(enc_info.get("encoder") or "libx264") if isinstance(enc_info, dict) else str(enc_info),
            "hw_accelerated": bool(enc_info.get("hw_accelerated")) if isinstance(enc_info, dict) else False,
            "today_str": datetime.now().strftime("%Y-%m-%d"),
        }

    return await asyncio.to_thread(_build)


@router.get("/merged-projects")
async def get_merged_projects(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    items = await asyncio.to_thread(scan_merged_projects, ctx)
    return {"ok": True, "items": items, "count": len(items)}


@router.put("/card-meta")
async def update_card_meta(req: CardMetaUpdateReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_dir)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _save():
        ctx.config_manager.load()
        pm = ProjectModel(pdir)
        phone_dir = str(getattr(ctx.config_manager, "reels_phone_cards_dir", "") or "").strip()
        if req.title_brief is not None:
            tb = req.title_brief.strip()
            pm.title_brief = tb
            pm.title_spoken_text = extract_title_spoken_text(tb) if tb else ""
        if req.phone_card_name is not None:
            pn = req.phone_card_name.strip()
            pm.phone_card_name = pn
            pm.phone_card_path = resolve_phone_card_file(pn, phone_dir) if (pn and phone_dir) else ""
        pm.save()
        return {
            "project_dir": str(pdir),
            "title_brief": pm.title_brief,
            "title_spoken_text": pm.title_spoken_text,
            "phone_card_name": pm.phone_card_name,
            "phone_card_path": pm.phone_card_path,
        }

    return {"ok": True, **(await asyncio.to_thread(_save))}


@router.post("/ai-title-cards")
async def ai_title_cards_from_reels(req: AiTitleCardsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    valid_dirs: list[Path] = []
    for raw_p in req.project_dirs or []:
        ok_p, res, _ = ctx.path_guard.is_allowed_path(raw_p)
        if ok_p and res and res.is_dir():
            valid_dirs.append(res)
    if not valid_dirs:
        raise HTTPException(status_code=400, detail="请先在卡片台勾选至少一个项目")

    ctx.config_manager.load()
    today_str = datetime.now().strftime("%Y-%m-%d")
    title_cards_dir = str(getattr(ctx.config_manager, "reels_title_cards_dir", "") or "").strip()
    daily_dir = get_daily_title_cards_dir(title_cards_dir) if title_cards_dir else None
    if daily_dir is not None:
        daily_dir.mkdir(parents=True, exist_ok=True)
    daily_str = str(daily_dir) if daily_dir else ""

    items_meta = []
    for pdir in valid_dirs:
        pm = ProjectModel(pdir)
        tb = str(pm.title_brief or "").strip()
        if not tb:
            continue
        pid = pm.project_id or pdir.name
        c1 = pm.col1_name or pdir.name
        c7 = pm.col7_notes or ""
        spoken = str(pm.title_spoken_text or "").strip() or extract_title_spoken_text(tb)
        suggested_png = str(suggest_title_card_output_path(pid, title_cards_dir=title_cards_dir, project_dir=pdir))
        canva_tpl = extract_canva_template_name(pid, col1_name=c1, col7_notes=c7, title_brief=tb)
        opening = " ".join(str(s.get("text") or "").strip() for s in (pm.spanish_segments or [])[:3]).strip()
        items_meta.append({
            "project_id": pid,
            "project_dir": str(pdir.resolve()),
            "col1_name": c1,
            "col7_notes": c7,
            "canva_template_name": canva_tpl,
            "title_brief": tb,
            "title_spoken_text": spoken,
            "title_cards_dir": daily_str or str(Path(suggested_png).parent),
            "suggested_title_card_path": suggested_png,
            "opening_text": opening,
        })

    if not items_meta:
        raise HTTPException(status_code=400, detail="勾选的项目均未填写「标题与备注」，请先双击填入")

    first = items_meta[0]
    sig = hashlib.sha1("|".join(sorted(x["project_id"] for x in items_meta)).encode("utf-8")).hexdigest()[:12]
    snap = ctx.agy_runner.submit_stage(
        STAGE_REELS_DESIGN_TITLE_CARD,
        first["project_id"] if len(items_meta) == 1 else f"批量标题卡({len(items_meta)}张 · {today_str})",
        project_dir=daily_str or str(Path(first["project_dir"]).parent),
        context={
            **first,
            "title_cards_dir": daily_str or first["title_cards_dir"],
            "projects": items_meta,
            "batch_dedup_key": f"reels_titlecards_{sig}",
        },
    )
    return {"ok": True, "queued_count": len(items_meta), "job": snap}


# ── Native VideoKit Electron Engine Control Routes ────────────────────────────

@router.get("/engine/status")
async def engine_status(request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(_ctx(request).reels_engine.get_status)


@router.post("/engine/start")
async def engine_start(request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(_ctx(request).reels_engine.start)


@router.post("/engine/stop")
async def engine_stop(request: Request) -> dict[str, Any]:
    await asyncio.to_thread(_ctx(request).reels_engine.stop_process)
    return {"ok": True}


@router.post("/engine/restart")
async def engine_restart(request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(_ctx(request).reels_engine.restart)


@router.post("/engine/host")
async def engine_host(req: HostWindowReq, request: Request) -> dict[str, Any]:
    return _ctx(request).reels_engine.host_window(
        parent_hwnd=req.parent_hwnd,
        x=req.x,
        y=req.y,
        width=req.width,
        height=req.height,
        visible=req.visible,
        docked=req.docked,
    )


@router.post("/engine/load-task")
async def engine_load_task(req: EngineLoadTaskReq, request: Request) -> dict[str, Any]:
    ok, data, err = await asyncio.to_thread(_ctx(request).reels_engine.ctrl_request, "POST", "/load-task", req.item, 30.0)
    return data if ok else {"ok": False, "error": err}


@router.post("/engine/load-batch")
async def engine_load_batch(req: EngineLoadBatchReq, request: Request) -> dict[str, Any]:
    ok, data, err = await asyncio.to_thread(_ctx(request).reels_engine.ctrl_request, "POST", "/load-tasks-batch", {"tasks": req.items}, 60.0)
    return data if ok else {"ok": False, "error": err}


@router.post("/engine/sync-archived")
async def engine_sync_archived(request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(_ctx(request).reels_engine.sync_archived_tasks)


@router.post("/engine/clear-all")
async def engine_clear_all(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    merged = await asyncio.to_thread(scan_merged_projects, ctx)
    archive_paths = [m["video_path"] for m in merged if m.get("video_path")]
    ok, data, err = await asyncio.to_thread(
        ctx.reels_engine.ctrl_request, "POST", "/clear-all-tasks", {"archive_paths": archive_paths}, 20.0
    )
    return data if ok else {"ok": False, "error": err}


@router.post("/engine/push-cards")
async def engine_push_cards(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    merged = await asyncio.to_thread(scan_merged_projects, ctx)
    items_to_push = []
    for it in merged:
        if not it.get("video_path") or not it.get("reels_card_overlays"):
            continue
        ci = it.get("cards_info") or {}
        cutoff = float(ci.get("title_card_end_sec") or 0.0) if ci.get("title_card_path") else 0.0
        items_to_push.append({
            "video_path": it["video_path"],
            "reels_card_overlays": it["reels_card_overlays"],
            "trim_subtitle_before_sec": cutoff,
        })
    if not items_to_push:
        return {"ok": False, "error": "当前暂无已就绪的标题卡/电话卡可推送"}
    ok, data, err = await asyncio.to_thread(
        ctx.reels_engine.ctrl_request, "POST", "/inject-task-cards", {"items": items_to_push}, 25.0
    )
    return data if ok else {"ok": False, "error": err}


@router.post("/engine/auto-equip")
async def engine_auto_equip(req: AutoEquipReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _run():
        ok, ctx_data, err = ctx.reels_engine.ctrl_request("GET", "/get-auto-configure-context", timeout=15.0)
        if not ok:
            return {"ok": False, "error": err or "读取 VideoKit 任务列表失败"}
        live_tasks = list(ctx_data.get("tasks") or [])
        subtitle_presets = list(ctx_data.get("subtitlePresets") or [])
        if not live_tasks:
            return {"ok": False, "error": "当前批量Reels队列为空，请先导入视频"}
        ctx.config_manager.load()
        title_dir = str(getattr(ctx.config_manager, "reels_title_cards_dir", "") or "").strip()
        phone_dir = str(getattr(ctx.config_manager, "reels_phone_cards_dir", "") or "").strip()
        lookup = _build_project_lookup(ctx)
        plan_bundle = plan_batch_reels_auto_configure(
            live_tasks,
            available_subtitle_presets=subtitle_presets,
            project_lookup_by_video=lookup,
            title_cards_dir=title_dir,
            phone_cards_dir=phone_dir,
            date_str=req.date_str.strip() or datetime.now().strftime("%Y-%m-%d"),
            apply_subtitle_preset=req.apply_subtitle_preset,
            apply_title_card=req.apply_title_card,
            trim_leading_subtitles=req.trim_leading_subtitles,
            apply_phone_card=req.apply_phone_card,
            phone_card_start_sec=req.phone_card_start_sec,
        )
        ok_a, apply_res, err_a = ctx.reels_engine.ctrl_request(
            "POST", "/apply-auto-configure", {"plans": plan_bundle["plans"]}, timeout=30.0
        )
        if not ok_a:
            return {"ok": False, "error": err_a or "应用配装失败"}
        return {
            "ok": True,
            "plans": plan_bundle["plans"],
            "stats": plan_bundle.get("stats") or {},
            "apply_res": apply_res,
            "title_cards_dir": title_dir,
            "phone_cards_dir": phone_dir,
        }

    return await asyncio.to_thread(_run)


@router.post("/engine/restore-subtitles")
async def engine_restore_subtitles(request: Request) -> dict[str, Any]:
    ok, data, err = await asyncio.to_thread(_ctx(request).reels_engine.ctrl_request, "POST", "/restore-trimmed-subtitles", {}, 20.0)
    return data if ok else {"ok": False, "error": err}


@router.post("/engine/limit-3min")
async def engine_limit_3min(req: EngineToggleReq, request: Request) -> dict[str, Any]:
    ok, data, err = await asyncio.to_thread(
        _ctx(request).reels_engine.ctrl_request, "POST", "/set-limit-under-3min", {"checked": req.enabled}, 10.0
    )
    return data if ok else {"ok": False, "error": err}


@router.post("/engine/slim-mode")
async def engine_slim_mode(req: EngineToggleReq, request: Request) -> dict[str, Any]:
    ok, data, err = await asyncio.to_thread(
        _ctx(request).reels_engine.ctrl_request, "POST", "/set-slim-mode", {"enabled": req.enabled}, 10.0
    )
    return data if ok else {"ok": False, "error": err}


@router.post("/engine/sync-keys")
async def engine_sync_keys(request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(_ctx(request).reels_engine.sync_gladia_keys)


@router.post("/engine/command")
async def engine_command(req: EngineCommandReq, request: Request) -> dict[str, Any]:
    allowed = {"/fit-preview", "/toggle-header", "/open-export-titles-presets"}
    if req.endpoint not in allowed:
        raise HTTPException(status_code=400, detail=f"不支持的命令: {req.endpoint}")
    ok, data, err = await asyncio.to_thread(_ctx(request).reels_engine.ctrl_request, "POST", req.endpoint, req.payload, 15.0)
    return data if ok else {"ok": False, "error": err}


# ── Presets Store & Dual Backup + 14-Day Snapshots ────────────────────────────

@router.get("/presets/info")
async def presets_info(request: Request) -> dict[str, Any]:
    info = await asyncio.to_thread(read_real_videokit_presets)
    snap = await asyncio.to_thread(backup_presets_with_snapshots, 14)
    return {"ok": True, **info, "snapshots": snap.get("snapshots") or []}


@router.post("/presets/backup")
async def presets_backup(request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(backup_presets_with_snapshots, 14)


# ── External ASR (Gladia) & Export Titles/Presets ─────────────────────────────

@router.post("/external-asr")
async def external_asr(req: ExternalAsrReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _run():
        ctx.config_manager.load()
        tasks = _load_tasks(ctx)
        target_task = next((t for t in tasks if req.task_id and t.get("id") == req.task_id), None)
        vp_str = str((target_task or {}).get("video_path") or req.video_path or "").strip()
        if not vp_str or not os.path.isfile(vp_str):
            raise ValueError("视频文件不存在")
        vp = Path(vp_str).resolve()
        lang = str(getattr(ctx.config_manager, "speech_language", "es") or "es")
        pool = SpeechExtractor.create_key_pool(ctx.config_manager, engine=req.engine or "gladia")
        res = SpeechExtractor.extract_with_pool(vp, req.engine or "gladia", pool, language=lang, use_cache=False)
        if not isinstance(res, dict) or not res.get("success", True):
            raise RuntimeError(str(res))
        words = list(res.get("words") or [])
        full_txt = str(res.get("text") or "").strip()
        # Group words into ~8-word SRT cues
        cues: list[dict[str, Any]] = []
        chunk: list[dict[str, Any]] = []
        for w in words:
            chunk.append(w)
            if len(chunk) >= 8 or str(w.get("word") or w.get("text") or "").endswith((".", "!", "?", "。", "！", "？")):
                st = float(chunk[0].get("start") or 0.0)
                ed = float(chunk[-1].get("end") or st + 0.5)
                txt = " ".join(str(x.get("word") or x.get("text") or "").strip() for x in chunk).strip()
                if txt:
                    cues.append({"start": round(st, 3), "end": round(ed, 3), "text": txt})
                chunk = []
        if chunk:
            st = float(chunk[0].get("start") or 0.0)
            ed = float(chunk[-1].get("end") or st + 0.5)
            txt = " ".join(str(x.get("word") or x.get("text") or "").strip() for x in chunk).strip()
            if txt:
                cues.append({"start": round(st, 3), "end": round(ed, 3), "text": txt})
        srt_text = _build_scaled_srt_text(cues) if cues else f"1\n00:00:00,000 --> 00:00:05,000\n{full_txt}\n"
        srt_path = vp.with_suffix(".srt")
        srt_path.write_text(srt_text, encoding="utf-8")
        if target_task is not None:
            target_task["subtitle_path"] = str(srt_path)
            target_task["subtitle_text"] = srt_text
            target_task["srt_segments"] = cues
            _save_tasks(ctx, tasks)
        return {"srt_path": str(srt_path), "cue_count": len(cues), "task": target_task}

    try:
        return {"ok": True, **(await asyncio.to_thread(_run))}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"ASR 识别失败: {exc}")


@router.post("/export-titles-presets")
async def export_titles_presets(req: ExportTitlesPresetsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    if req.use_engine and ctx.reels_engine.ready:
        ok, data, err = await asyncio.to_thread(ctx.reels_engine.ctrl_request, "POST", "/open-export-titles-presets", {}, 10.0)
        return {"ok": ok, "opened_in_engine": ok, "error": err}

    tasks = _load_tasks(ctx)
    merged_lookup = _build_project_lookup(ctx)
    rows: list[dict[str, str]] = []
    tsv_lines: list[str] = []
    csv_buf = io.StringIO()
    writer = csv.writer(csv_buf)
    writer.writerow(["标题", "字幕/覆层预设", "视频文件名"])

    for t in tasks:
        vp = str(t.get("video_path") or "")
        meta = merged_lookup.get(os.path.normcase(str(Path(vp).resolve()))) if vp else None
        title = str((meta or {}).get("title_spoken_text") or (meta or {}).get("title_brief") or t.get("name") or "").replace("\r", " ").replace("\n", " ").strip()
        preset = str(t.get("subtitle_preset") or "").strip()
        fname = Path(vp).name if vp else ""
        rows.append({"title": title, "preset": preset, "file_name": fname})
        tsv_lines.append(f"{title}\t{preset}")
        writer.writerow([title, preset, fname])

    return {
        "ok": True,
        "rows": rows,
        "tsv": "\n".join(tsv_lines),
        "csv": "\ufeff" + csv_buf.getvalue(),
    }


@router.post("/import")
async def import_reels(req: ImportReelsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _imp():
        tasks = _load_tasks(ctx)
        existing_vpaths = {os.path.normcase(str(t.get("video_path") or "")) for t in tasks}
        presets = _discover_subtitle_presets(ctx)
        default_preset = presets[0] if presets else DEFAULT_SUBTITLE_PRESETS[0]
        added: list[dict[str, Any]] = []
        video_files: list[tuple[Path, str]] = []

        if req.from_workspace:
            for m in scan_merged_projects(ctx):
                vp = m.get("video_path") or ""
                if vp and os.path.isfile(vp):
                    video_files.append((Path(vp).resolve(), m.get("project_name") or Path(vp).stem))

        for raw_p in req.paths or []:
            p = Path(raw_p.strip())
            if not p.exists():
                continue
            if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS:
                ctx.path_guard.register_root(p.parent, persist=True, source="reels_import")
                video_files.append((p.resolve(), p.stem))
            elif p.is_dir():
                ctx.path_guard.register_root(p, persist=True, source="reels_import")
                for f in sorted(p.iterdir(), key=lambda x: natural_sort_key(x.name)):
                    if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS:
                        video_files.append((f.resolve(), f.stem))

        for vf, label in video_files:
            norm = os.path.normcase(str(vf))
            if norm in existing_vpaths:
                continue
            existing_vpaths.add(norm)
            ctx.path_guard.grant_file(vf)
            sub_path, srt_segs, sub_text = _load_subtitle_for_video(vf)
            item = {
                "id": f"reel_{uuid.uuid4().hex[:8]}",
                "name": label,
                "video_path": str(vf),
                "source_type": "workspace" if req.from_workspace else "external",
                "subtitle_path": sub_path,
                "subtitle_text": sub_text,
                "srt_segments": srt_segs,
                "subtitle_preset": default_preset,
                "title_card_path": "",
                "title_card_end_sec": 6.0,
                "trim_leading_subtitles": True,
                "phone_card_path": "",
                "phone_card_start_sec": 30.0,
                "export_status": "idle",
                "export_path": "",
            }
            tasks.append(item)
            added.append(item)

        _save_tasks(ctx, tasks)
        return added, tasks

    added, all_tasks = await asyncio.to_thread(_imp)
    return {"ok": True, "added_count": len(added), "tasks": all_tasks}


@router.post("/auto-equip")
async def auto_equip_reels(req: AutoEquipReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _equip():
        ctx.config_manager.load()
        tasks = _load_tasks(ctx)
        if not tasks:
            return {"ok": True, "matched_title": 0, "matched_phone": 0, "matched_sub": 0, "tasks": []}
        title_dir = str(getattr(ctx.config_manager, "reels_title_cards_dir", "") or "")
        phone_dir = str(getattr(ctx.config_manager, "reels_phone_cards_dir", "") or "")
        presets = _discover_subtitle_presets(ctx)
        proj_lookup = _build_project_lookup(ctx)

        planner_input: list[dict[str, Any]] = []
        for idx, t in enumerate(tasks):
            vp = str(t.get("video_path") or "")
            planner_input.append({
                "index": idx,
                "id": str(t.get("id") or f"task_{idx}"),
                "videoPath": vp,
                "video_path": vp,
                "fileName": Path(vp).name if vp else str(t.get("name") or ""),
                "baseName": str(t.get("name") or ""),
                "srtPath": str(t.get("subtitle_path") or ""),
                "segments": list(t.get("srt_segments") or []),
                "duration": float(t.get("duration") or 0.0),
            })

        plan = plan_batch_reels_auto_configure(
            planner_input,
            available_subtitle_presets=presets,
            project_lookup_by_video=proj_lookup,
            title_cards_dir=title_dir,
            phone_cards_dir=phone_dir,
            date_str=req.date_str.strip() or datetime.now().strftime("%Y-%m-%d"),
            apply_subtitle_preset=req.apply_subtitle_preset,
            apply_title_card=req.apply_title_card,
            trim_leading_subtitles=req.trim_leading_subtitles,
            apply_phone_card=req.apply_phone_card,
            phone_card_start_sec=req.phone_card_start_sec,
        )

        plans_by_idx: dict[int, dict[str, Any]] = {
            int(item["taskIndex"]): item for item in (plan.get("plans") or []) if isinstance(item, dict) and "taskIndex" in item
        }

        matched_title = 0
        matched_phone = 0
        matched_sub = 0
        warnings: list[str] = []
        for idx, t in enumerate(tasks):
            upd = plans_by_idx.get(idx)
            if not upd:
                continue
            if upd.get("subtitlePreset"):
                t["subtitle_preset"] = str(upd["subtitlePreset"])
                matched_sub += 1
            if upd.get("titleCardPath"):
                t["title_card_path"] = str(upd["titleCardPath"])
                ctx.path_guard.grant_file(t["title_card_path"])
                matched_title += 1
            if upd.get("titleCardEndSec") is not None and float(upd.get("titleCardEndSec") or 0) > 0:
                t["title_card_end_sec"] = float(upd["titleCardEndSec"])
            if upd.get("phoneCardPath"):
                t["phone_card_path"] = str(upd["phoneCardPath"])
                ctx.path_guard.grant_file(t["phone_card_path"])
                matched_phone += 1
            if upd.get("phoneCardStartSec") is not None:
                t["phone_card_start_sec"] = float(upd["phoneCardStartSec"])
            if req.trim_leading_subtitles and t.get("title_card_path"):
                t["trim_leading_subtitles"] = True
                t["trim_subtitle_before_sec"] = float(upd.get("trimSubtitleBeforeSec") or t.get("title_card_end_sec") or 0.0)
            for w in upd.get("warnings") or []:
                warnings.append(f"{t.get('name')}: {w}")

        _save_tasks(ctx, tasks)
        return {
            "ok": True,
            "matched_title": matched_title,
            "matched_phone": matched_phone,
            "matched_sub": matched_sub,
            "warnings": warnings,
            "plans": plan.get("plans") or [],
            "plan_summary": plan.get("stats") or {},
            "tasks": tasks,
        }

    return await asyncio.to_thread(_equip)


@router.put("/task")
async def update_reels_task(req: UpdateReelsTaskReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    tasks = _load_tasks(ctx)
    found = None
    for t in tasks:
        if t.get("id") == req.task_id:
            t.update(req.fields or {})
            for k in ("title_card_path", "phone_card_path"):
                if t.get(k) and os.path.isfile(str(t[k])):
                    ctx.path_guard.grant_file(str(t[k]))
            found = t
            break
    if found is None:
        raise HTTPException(status_code=404, detail="未找到该 Reels 任务")
    _save_tasks(ctx, tasks)
    return {"ok": True, "task": found}


@router.post("/delete")
async def delete_reels_tasks(req: DeleteReelsTasksReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    rm = set(req.task_ids or [])
    tasks = [t for t in _load_tasks(ctx) if t.get("id") not in rm]
    _save_tasks(ctx, tasks)
    return {"ok": True, "tasks": tasks}


@router.post("/presets")
async def manage_reels_preset(req: ReelsPresetReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    nm = req.name.strip()
    if not nm:
        raise HTTPException(status_code=400, detail="字幕预设名称不能为空")
    cur = ctx.state_db.get_pref(_REELS_PRESETS_PREF_KEY, [])
    items = [str(x) for x in cur if str(x).strip()] if isinstance(cur, list) else []
    if req.action == "delete":
        items = [x for x in items if x != nm]
    else:
        if nm not in items:
            items.append(nm)
    ctx.state_db.set_pref(_REELS_PRESETS_PREF_KEY, items)
    return {"ok": True, "subtitle_presets": _discover_subtitle_presets(ctx)}


@router.post("/export/cancel")
async def cancel_reels_export() -> dict[str, Any]:
    global _EXPORT_CANCEL
    with _EXPORT_LOCK:
        _EXPORT_CANCEL = True
    return {"ok": True}


@router.post("/export")
async def export_reels_batch(req: ExportReelsReq, request: Request) -> dict[str, Any]:
    """GPU-accelerated parallel FFmpeg export burning Title Card + Phone Card + Subtitles + auto speed <= 2:58."""
    global _EXPORT_CANCEL
    ctx = _ctx(request)
    ffmpeg = FFmpegHelper.get_ffmpeg_path()
    if not ffmpeg:
        raise HTTPException(status_code=500, detail="未找到 FFmpeg，无法导出 Reels")

    tasks = _load_tasks(ctx)
    wanted = set(req.task_ids or [])
    targets = [t for t in tasks if (not wanted or t.get("id") in wanted) and os.path.isfile(str(t.get("video_path") or ""))]
    if not targets:
        raise HTTPException(status_code=400, detail="没有可导出的有效 Reels 视频任务")

    with _EXPORT_LOCK:
        _EXPORT_CANCEL = False

    enc_info = detect_best_h264_encoder()
    best_enc = str(enc_info.get("encoder") or "libx264") if isinstance(enc_info, dict) else "libx264"

    out_dir_override: Path | None = None
    if req.output_dir.strip():
        ok_od, out_dir_override, err_od = ctx.path_guard.validate_safe_external_path(req.output_dir.strip())
        if not ok_od or out_dir_override is None:
            raise HTTPException(status_code=403, detail=err_od or "无效导出目录")

    def _export_one(t: dict[str, Any]) -> tuple[bool, str]:
        if _EXPORT_CANCEL:
            return False, "已取消"
        vpath = Path(t["video_path"]).resolve()
        out_dir = out_dir_override if out_dir_override is not None else (vpath.parent / "reels_export")
        out_dir.mkdir(parents=True, exist_ok=True)
        out_mp4 = out_dir / f"{vpath.stem}_reels.mp4"

        info = FFmpegHelper.get_media_info(vpath)
        dur = float(info.get("duration") or 0.0)
        has_audio = bool(info.get("has_audio", True))
        speed = 1.0
        if req.limit_under_3min and dur > 178.0:
            speed = dur / 177.5

        inputs = ["-i", str(vpath)]
        fc_parts: list[str] = []
        cur_v = "0:v"
        cur_a = "0:a" if has_audio else ""
        in_idx = 1
        tmp_srt: Path | None = None

        try:
            if speed > 1.005:
                fc_parts.append(f"[{cur_v}]setpts=PTS/{speed:.5f}[vspd]")
                cur_v = "vspd"
                if has_audio:
                    fc_parts.append(f"[{cur_a}]{_build_atempo_chain(speed)}[aspd]")
                    cur_a = "aspd"

            if req.burn_subtitles:
                srt_segs = list(t.get("srt_segments") or [])
                if not srt_segs and t.get("subtitle_path") and os.path.isfile(str(t["subtitle_path"])):
                    srt_segs = parse_srt_segments(t["subtitle_path"])
                if srt_segs:
                    trim_cut = (
                        float(t.get("trim_subtitle_before_sec") or t.get("title_card_end_sec") or 0.0)
                        if (t.get("trim_leading_subtitles") and t.get("title_card_path"))
                        else 0.0
                    )
                    scaled_srt = _build_scaled_srt_text(srt_segs, speed=speed, trim_before_sec=trim_cut)
                    if scaled_srt.strip():
                        fd, tmp_p = tempfile.mkstemp(prefix="fc_reels_", suffix=".srt")
                        os.close(fd)
                        tmp_srt = Path(tmp_p)
                        tmp_srt.write_text(scaled_srt, encoding="utf-8")
                        preset_nm = str(t.get("subtitle_preset") or "")
                        primary_col = "&H0000FFFF" if "黄" in preset_nm else ("&H008CE6FF" if "金" in preset_nm else "&H00FFFFFF")
                        esc = _escape_ffmpeg_sub_path(tmp_srt)
                        fc_parts.append(
                            f"[{cur_v}]subtitles='{esc}':force_style='FontSize=15,PrimaryColour={primary_col},OutlineColour=&H00000000,Outline=2,Bold=1,MarginV=36'[vsub]"
                        )
                        cur_v = "vsub"

            t_card = str(t.get("title_card_path") or "").strip()
            if t_card and os.path.isfile(t_card):
                inputs.extend(["-i", t_card])
                end_s = max(0.5, float(t.get("title_card_end_sec") or 6.0) / speed)
                fc_parts.append(
                    f"[{in_idx}:v][{cur_v}]scale2ref=w=iw:h=ih[tc{in_idx}][base{in_idx}];"
                    f"[base{in_idx}][tc{in_idx}]overlay=0:0:enable='between(t,0,{end_s:.2f})'[v{in_idx}]"
                )
                cur_v = f"v{in_idx}"
                in_idx += 1

            p_card = str(t.get("phone_card_path") or "").strip()
            if p_card and os.path.isfile(p_card):
                inputs.extend(["-i", p_card])
                start_s = max(0.0, float(t.get("phone_card_start_sec") or 30.0) / speed)
                fc_parts.append(
                    f"[{in_idx}:v][{cur_v}]scale2ref=w=iw:h=ih[pc{in_idx}][pbase{in_idx}];"
                    f"[pbase{in_idx}][pc{in_idx}]overlay=0:0:enable='gte(t,{start_s:.2f})'[v{in_idx}]"
                )
                cur_v = f"v{in_idx}"
                in_idx += 1

            def _run_enc(encoder_name: str) -> subprocess.CompletedProcess:
                enc_args = build_video_encoder_args(encoder_name)
                cmd = [ffmpeg, "-y", "-v", "error", *inputs]
                if fc_parts:
                    cmd.extend(["-filter_complex", ";".join(fc_parts), "-map", f"[{cur_v}]"])
                    if has_audio:
                        cmd.extend(["-map", f"[{cur_a}]" if cur_a == "aspd" else "0:a?"])
                else:
                    cmd.extend(["-map", "0:v", "-map", "0:a?"])
                cmd.extend([*enc_args, "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out_mp4)])
                return subprocess.run(cmd, capture_output=True, text=True, timeout=300, creationflags=_SUBPROCESS_FLAGS)

            res = _run_enc(best_enc)
            if res.returncode != 0 or not out_mp4.is_file():
                if best_enc != "libx264":
                    res2 = _run_enc("libx264")
                    if res2.returncode != 0 or not out_mp4.is_file():
                        return False, (res2.stderr or res.stderr or "FFmpeg 导出失败")[:240]
                else:
                    return False, (res.stderr or "FFmpeg 导出失败")[:240]
            return True, str(out_mp4.resolve())
        finally:
            if tmp_srt is not None:
                try:
                    tmp_srt.unlink(missing_ok=True)
                except OSError:
                    pass

    def _run_all():
        exported = 0
        errors: list[str] = []
        done = 0
        max_w = max(1, min(3, int(req.parallel or 2)))
        with ThreadPoolExecutor(max_workers=max_w) as ex:
            fut_map = {ex.submit(_export_one, t): t for t in targets}
            for fut in as_completed(fut_map):
                t = fut_map[fut]
                done += 1
                try:
                    ok, info = fut.result()
                except Exception as exc:
                    ok, info = False, str(exc)
                if ok:
                    t["export_status"] = "done"
                    t["export_path"] = info
                    exported += 1
                else:
                    t["export_status"] = "failed"
                    errors.append(f"{t.get('name')}: {info}")
                ctx.event_bus.publish_threadsafe(
                    "reels_export_progress", {"current": done, "total": len(targets), "name": t.get("name")}
                )
        _save_tasks(ctx, tasks)
        ctx.event_bus.publish_threadsafe("reels_export_done", {"exported": exported, "errors": errors})
        return {"ok": len(errors) == 0, "exported": exported, "errors": errors, "tasks": tasks}

    return await asyncio.to_thread(_run_all)
