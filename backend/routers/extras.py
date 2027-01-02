# -*- coding: utf-8 -*-
"""
FastAPI Routers for the 5 Phase-3 Specialist Modules in FlowCue v3.0:
  1. 📖 创作图鉴 (/api/atlas/*)      — CreativeAtlasModel
  2. 🎵 音乐库与配乐 (/api/music/*)  — BgmLibraryModel + Gemini Web Music dispatch
  3. 🎬 制作合成 (/api/composer/*)   — Fast FFmpeg clip concat + optional BGM mix
  4. 🚀 批量生成 (/api/batch/*)      — BatchProjectModel (single_prompt=True preserved)
  5. ⚡ Colab 算力 (/api/colab/*)    — ColabPoolModel + live bridge health probe
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
import sys
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from models.bgm_library_model import PRESET_BGM_TAGS
from models.creative_atlas_model import (
    ATLAS_STAGE_LABELS,
    DUET_ATLAS_CATEGORY_IDS,
    STORY_ATLAS_CATEGORY_IDS,
)
from models import story_project_model as spm
from services.agy_stage_prompts import STAGE_DISTILL_ATLAS_CARD
from services.ffmpeg_helper import FFmpegHelper
from services.quick_review_store import VIDEO_EXTENSIONS, natural_sort_key

router = APIRouter()
_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


# ═══════════════════════════════════════════════════════════════════════════════
# 1. 📖 Creative Atlas (/api/atlas/*)
# ═══════════════════════════════════════════════════════════════════════════════

class AtlasRootReq(BaseModel):
    root_dir: str


class AtlasSaveCardReq(BaseModel):
    card: dict[str, Any]
    attach_media_paths: list[str] = Field(default_factory=list)


class AtlasAddCategoryReq(BaseModel):
    name: str
    cat_id: str = ""
    icon: str = "📌"
    description: str = ""


class AtlasZipExportReq(BaseModel):
    card_ids: list[str] | None = None
    dest_path: str


class AtlasZipImportReq(BaseModel):
    zip_path: str


class AtlasCollectImageReq(BaseModel):
    title: str
    category: str = "image_look"
    summary: str = ""
    prompt_blueprint: str = ""
    image_paths: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class AtlasAiDistillReq(BaseModel):
    material_text: str = ""
    notes: str = ""
    category: str = "auto"
    title_hint: str = ""
    ref_url: str = ""
    media_paths: list[str] = Field(default_factory=list)


@router.get("/api/atlas/overview")
async def atlas_overview(request: Request, category: str = "", query: str = "", domain: str = "", stage: str = "") -> dict[str, Any]:
    ctx = _ctx(request)

    def _build():
        atlas = ctx.atlas_model
        root_str = str(getattr(atlas, "root_dir", "") or "")
        if root_str and os.path.isdir(root_str):
            ctx.path_guard.register_root(root_str, persist=False, source="atlas")
        cards = atlas.list_cards(category=category or "", query=query or "", stage=stage or "") if atlas.is_configured() else []
        categories = atlas.list_categories() if atlas.is_configured() else []
        if domain == "story":
            cards = [c for c in cards if c.get("category") in STORY_ATLAS_CATEGORY_IDS or not any(cat.get("id") == c.get("category") and cat.get("group") == "duet" for cat in categories)]
        elif domain == "duet":
            cards = [c for c in cards if c.get("category") in DUET_ATLAS_CATEGORY_IDS or any(cat.get("id") == c.get("category") and cat.get("group") == "duet" for cat in categories)]
        for c in cards:
            cp = str(c.get("cover_abs_path") or "").strip()
            if cp and os.path.isfile(cp):
                ctx.path_guard.grant_file(cp)
            for mp in c.get("media_abs_paths") or []:
                if mp and os.path.isfile(str(mp)):
                    ctx.path_guard.grant_file(str(mp))
        return {
            "configured": atlas.is_configured(),
            "root_dir": root_str,
            "categories": categories,
            "cards": cards,
            "stage_labels": dict(ATLAS_STAGE_LABELS),
            "story_category_ids": sorted(STORY_ATLAS_CATEGORY_IDS),
            "duet_category_ids": sorted(DUET_ATLAS_CATEGORY_IDS),
        }

    return await asyncio.to_thread(_build)


@router.post("/api/atlas/root")
async def atlas_set_root(req: AtlasRootReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    p = req.root_dir.strip()
    if not p:
        raise HTTPException(status_code=400, detail="目录不能为空")
    Path(p).mkdir(parents=True, exist_ok=True)
    ctx.atlas_model.set_root_dir(p)
    ctx.atlas_model.ensure_initialized()
    ctx.config_manager.load()
    ctx.config_manager.atlas_root_dir = str(Path(p).resolve())
    ctx.config_manager.save()
    ctx.path_guard.register_root(p, persist=True, source="atlas")
    return {"ok": True, "root_dir": str(Path(p).resolve())}


@router.get("/api/atlas/card/{card_id}")
async def atlas_get_card(card_id: str, request: Request) -> dict[str, Any]:
    card = await asyncio.to_thread(_ctx(request).atlas_model.get_card, card_id)
    if not card:
        raise HTTPException(status_code=404, detail="未找到图鉴卡片")
    return {"ok": True, "card": card}


@router.post("/api/atlas/card")
async def atlas_save_card(req: AtlasSaveCardReq, request: Request) -> dict[str, Any]:
    attach = [p for p in (req.attach_media_paths or []) if p and os.path.isfile(p)]
    saved = await asyncio.to_thread(_ctx(request).atlas_model.save_card, req.card, attach_media_paths=attach or None)
    return {"ok": True, "card": saved}


@router.post("/api/atlas/categories")
async def atlas_add_category(req: AtlasAddCategoryReq, request: Request) -> dict[str, Any]:
    try:
        cat = await asyncio.to_thread(
            _ctx(request).atlas_model.add_category,
            req.name,
            cat_id=req.cat_id,
            icon=req.icon,
            description=req.description,
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    return {"ok": True, "category": cat}


@router.post("/api/atlas/export-zip")
async def atlas_export_zip(req: AtlasZipExportReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_d, dest_p, err_d = ctx.path_guard.validate_safe_external_path(req.dest_path, allowed_exts={".zip"})
    if not ok_d or dest_p is None:
        raise HTTPException(status_code=403, detail=err_d or "无效导出路径")
    dest = await asyncio.to_thread(ctx.atlas_model.export_cards_zip, req.card_ids, dest_p)
    return {"ok": True, "zip_path": str(dest)}


@router.post("/api/atlas/import-zip")
async def atlas_import_zip(req: AtlasZipImportReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_z, zip_p, err_z = ctx.path_guard.validate_safe_external_path(req.zip_path, allowed_exts={".zip"})
    if not ok_z or zip_p is None:
        raise HTTPException(status_code=403, detail=err_z or "无效压缩包路径")
    try:
        count = await asyncio.to_thread(ctx.atlas_model.import_cards_zip, zip_p)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"ok": True, "imported_count": count}


@router.post("/api/atlas/collect-from-image")
async def atlas_collect_from_image(req: AtlasCollectImageReq, request: Request) -> dict[str, Any]:
    atlas = _ctx(request).atlas_model
    if not atlas.is_configured():
        raise HTTPException(status_code=400, detail="请先配置创作图鉴库目录")
    attach = [p for p in (req.image_paths or []) if p and os.path.isfile(p)]
    card = {
        "title": req.title.strip() or "收藏参考图",
        "category": req.category or "image_look",
        "summary": req.summary.strip(),
        "prompt_blueprint": req.prompt_blueprint.strip(),
        "tags": req.tags,
        "target_stages": ["assets", "keyframes"],
    }
    saved = await asyncio.to_thread(atlas.save_card, card, attach_media_paths=attach or None)
    return {"ok": True, "card": saved}


@router.delete("/api/atlas/card/{card_id}")
async def atlas_delete_card(card_id: str, request: Request) -> dict[str, Any]:
    ok = await asyncio.to_thread(_ctx(request).atlas_model.delete_card, card_id)
    return {"ok": bool(ok)}


@router.post("/api/atlas/pin/{card_id}")
async def atlas_pin_card(card_id: str, request: Request, pinned: bool = True) -> dict[str, Any]:
    ok = await asyncio.to_thread(_ctx(request).atlas_model.set_card_pinned, card_id, pinned)
    return {"ok": bool(ok)}


@router.post("/api/atlas/ai-distill")
async def atlas_ai_distill(req: AtlasAiDistillReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    notes_txt = (req.notes or req.material_text or "").strip()
    if not notes_txt and not req.ref_url.strip() and not req.media_paths:
        raise HTTPException(status_code=400, detail="请至少填写素材笔记、参考链接或选择本地媒体附件")
    distill_req = {
        "category": (req.category or "auto").strip() or "auto",
        "title_hint": req.title_hint.strip(),
        "ref_url": req.ref_url.strip(),
        "notes": notes_txt,
        "media_paths": [str(p).strip() for p in (req.media_paths or []) if str(p).strip()],
    }
    snap = ctx.agy_runner.submit_stage(
        STAGE_DISTILL_ATLAS_CARD,
        req.title_hint.strip() or "AI 提炼新图鉴卡",
        project_dir=str(ctx.atlas_model.root_dir or ctx.data_dir),
        context={
            "atlas_root_dir": str(ctx.atlas_model.root_dir or ""),
            "distill_request": distill_req,
        },
    )
    return {"ok": True, "job": snap}


# ═══════════════════════════════════════════════════════════════════════════════
# 2. 🎵 Music Library & BGM (/api/music/*)
# ═══════════════════════════════════════════════════════════════════════════════

class MusicImportReq(BaseModel):
    file_paths: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class MusicTrackActionReq(BaseModel):
    file_path: str
    new_title: str = ""
    tags: list[str] = Field(default_factory=list)


class MusicAddTaskReq(BaseModel):
    title: str
    prompt: str
    tags: list[str] = Field(default_factory=list)
    duration: int = 60
    linked_project_name: str = ""
    linked_project_dir: str = ""


class MusicRootReq(BaseModel):
    library_dir: str


class MusicDispatchReq(BaseModel):
    browser_group: str = ""
    auto_launch: bool = False
    max_parallel: int = 2
    warmup_sec: int = 0
    task_ids: list[str] | None = None


class MusicDeleteTasksReq(BaseModel):
    task_ids: list[str] = Field(default_factory=list)


@router.get("/api/music/overview")
async def music_overview(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _build():
        bgm = ctx.bgm_model
        lib_dir = str(getattr(bgm, "library_dir", "") or "")
        if lib_dir and os.path.isdir(lib_dir):
            ctx.path_guard.register_root(lib_dir, persist=False, source="bgm")
        tracks = bgm.scan_tracks()
        tasks = bgm.list_tasks()
        for t in tracks:
            fp = str(t.get("path") or t.get("file_path") or "").strip()
            if fp and os.path.isfile(fp):
                ctx.path_guard.grant_file(fp)
        tags = bgm.list_all_tags()
        gemini_clients = ctx.bgm_orchestrator.get_gemini_clients_snapshot()
        gemini_online = sum(1 for c in gemini_clients if not c.get("secondary_tab"))
        groups = list(getattr(ctx.bm_model, "groups", None) or [])
        story_root = str(getattr(ctx.config_manager, "story_root_dir", "") or "").strip()
        story_projects = [
            {"name": str(sp.get("name") or ""), "project_dir": str(sp.get("dir") or "")}
            for sp in (spm.scan_story_root(Path(story_root)) if (story_root and os.path.isdir(story_root)) else [])
            if sp.get("dir")
        ]
        return {
            "library_dir": lib_dir,
            "tracks": tracks,
            "tasks": tasks,
            "tags": tags,
            "preset_tags": list(PRESET_BGM_TAGS),
            "browser_groups": groups,
            "story_projects": story_projects,
            "gemini_online": gemini_online,
            "gemini_clients": gemini_clients,
            "run_state": ctx.bgm_orchestrator.get_run_state(),
        }

    return await asyncio.to_thread(_build)


@router.post("/api/music/root")
async def music_set_root(req: MusicRootReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    p = req.library_dir.strip()
    if not p:
        raise HTTPException(status_code=400, detail="音乐库目录不能为空")
    Path(p).mkdir(parents=True, exist_ok=True)
    new_dir = await asyncio.to_thread(ctx.bgm_model.set_library_dir, p)
    ctx.config_manager.load()
    ctx.config_manager.bgm_library_dir = str(new_dir)
    ctx.config_manager.save()
    ctx.path_guard.register_root(new_dir, persist=True, source="bgm")
    return {"ok": True, "library_dir": str(new_dir)}


@router.post("/api/music/import")
async def music_import(req: MusicImportReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    imported = 0
    # Pass tags=None when empty so filename-embedded [Tag1_Tag2]_Title.mp3 tags are preserved!
    eff_tags = [t.strip() for t in (req.tags or []) if str(t).strip()] or None
    for fp in req.file_paths or []:
        if os.path.isfile(fp):
            await asyncio.to_thread(ctx.bgm_model.import_audio_file, fp, tags=eff_tags)
            imported += 1
    return {"ok": True, "imported": imported}


@router.post("/api/music/track/favorite")
async def music_toggle_fav(req: MusicTrackActionReq, request: Request) -> dict[str, Any]:
    fav = await asyncio.to_thread(_ctx(request).bgm_model.toggle_favorite, req.file_path)
    return {"ok": True, "favorite": fav}


@router.post("/api/music/track/rename")
async def music_rename_track(req: MusicTrackActionReq, request: Request) -> dict[str, Any]:
    res = await asyncio.to_thread(_ctx(request).bgm_model.rename_and_retag_track, req.file_path, req.new_title, req.tags)
    return {"ok": True, "track": res}


@router.post("/api/music/track/delete")
async def music_delete_track(req: MusicTrackActionReq, request: Request) -> dict[str, Any]:
    ok = await asyncio.to_thread(_ctx(request).bgm_model.delete_track, req.file_path)
    return {"ok": bool(ok)}


@router.post("/api/music/tasks/add")
async def music_add_task(req: MusicAddTaskReq, request: Request) -> dict[str, Any]:
    item: dict[str, Any] = {
        "title": req.title.strip(),
        "prompt": req.prompt.strip(),
        "tags": req.tags,
        "duration": req.duration,
    }
    if req.linked_project_name:
        item["linked_project_name"] = req.linked_project_name.strip()
    if req.linked_project_dir:
        item["linked_project_dir"] = req.linked_project_dir.strip()
    added = await asyncio.to_thread(_ctx(request).bgm_model.add_tasks, [item])
    return {"ok": True, "added": added}


@router.put("/api/music/tasks/{task_id}")
async def music_update_task(task_id: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效请求体")
    allowed = {"title", "prompt", "tags", "duration", "linked_project_name", "linked_project_dir", "status"}
    fields = {k: v for k, v in body.items() if k in allowed}
    updated = await asyncio.to_thread(_ctx(request).bgm_model.update_task, task_id, **fields)
    if not updated:
        raise HTTPException(status_code=404, detail="未找到音乐任务")
    return {"ok": True, "task": updated}


@router.post("/api/music/tasks/delete")
async def music_delete_tasks(req: MusicDeleteTasksReq, request: Request) -> dict[str, Any]:
    cnt = await asyncio.to_thread(_ctx(request).bgm_model.delete_tasks, req.task_ids)
    return {"ok": True, "deleted": cnt}


@router.post("/api/music/tasks/dispatch")
async def music_dispatch_gemini(request: Request) -> dict[str, Any]:
    try:
        raw = await request.json()
        opts = MusicDispatchReq(**(raw if isinstance(raw, dict) else {}))
    except Exception:
        opts = MusicDispatchReq()
    return await _ctx(request).bgm_orchestrator.start_run(
        task_ids=opts.task_ids,
        browser_group=opts.browser_group,
        auto_launch=opts.auto_launch,
        max_parallel=opts.max_parallel,
        warmup_sec=opts.warmup_sec,
    )


@router.post("/api/music/tasks/stop")
async def music_stop_gemini(request: Request) -> dict[str, Any]:
    return await _ctx(request).bgm_orchestrator.stop_run()


@router.post("/api/music/tasks/retry-failed")
async def music_retry_failed(request: Request) -> dict[str, Any]:
    return _ctx(request).bgm_orchestrator.retry_failed()


@router.get("/api/music/run-state")
async def music_run_state(request: Request) -> dict[str, Any]:
    return _ctx(request).bgm_orchestrator.get_run_state()


class MusicBrowserOpenReq(BaseModel):
    browser_group: str = ""


class MusicBrowserLocateReq(BaseModel):
    client_id: str


class MusicBrowserCloseReq(BaseModel):
    client_ids: list[str] = Field(default_factory=list)


@router.post("/api/music/browser/open")
async def music_browser_open(req: MusicBrowserOpenReq, request: Request) -> dict[str, Any]:
    return await _ctx(request).bgm_orchestrator.open_single_gemini_browser(req.browser_group)


@router.post("/api/music/browser/locate")
async def music_browser_locate(req: MusicBrowserLocateReq, request: Request) -> dict[str, Any]:
    return await _ctx(request).bgm_orchestrator.locate_gemini_browser(req.client_id)


@router.post("/api/music/browser/close")
async def music_browser_close(req: MusicBrowserCloseReq, request: Request) -> dict[str, Any]:
    return await _ctx(request).bgm_orchestrator.close_gemini_browsers(req.client_ids)


# ═══════════════════════════════════════════════════════════════════════════════
# 3. 🎬 Composer / Fast Splice (/api/composer/*)
# ═══════════════════════════════════════════════════════════════════════════════

class ComposerScanReq(BaseModel):
    folder_path: str


class ComposerMergeReq(BaseModel):
    clip_paths: list[str] = Field(default_factory=list)
    output_path: str = ""
    bgm_path: str = ""
    bgm_volume: float = 0.18
    reencode: bool = False


@router.post("/api/composer/scan-folder")
async def composer_scan_folder(req: ComposerScanReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    p = Path(req.folder_path.strip())
    if not p.is_dir():
        raise HTTPException(status_code=400, detail="无效的文件夹路径")
    ctx.path_guard.register_root(p, persist=True, source="composer")
    clips = []
    search_dirs = [p / "downloads" / "videos", p / "videos", p]
    seen = set()
    for d in search_dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.iterdir(), key=lambda x: natural_sort_key(x.name)):
            if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS:
                k = os.path.normcase(str(f.resolve()))
                if k not in seen:
                    seen.add(k)
                    clips.append({"name": f.name, "path": str(f.resolve()), "size_bytes": f.stat().st_size})
        if clips:
            break
    return {"ok": True, "folder": str(p.resolve()), "clips": clips}


@router.post("/api/composer/merge")
async def composer_merge(req: ComposerMergeReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ffmpeg = FFmpegHelper.get_ffmpeg_path()
    if not ffmpeg:
        raise HTTPException(status_code=500, detail="未找到 FFmpeg")
    valid_clips: list[Path] = []
    for raw_p in req.clip_paths or []:
        ok_p, res, _ = ctx.path_guard.is_allowed_path(raw_p, require_media_ext=True)
        if ok_p and res and res.is_file():
            valid_clips.append(res)
    if len(valid_clips) < 1:
        raise HTTPException(status_code=400, detail="请至少添加 1 条有效视频片段")

    out_override: Path | None = None
    if req.output_path.strip():
        ok_o, out_override, err_o = ctx.path_guard.validate_safe_external_path(
            req.output_path.strip(),
            allowed_exts={".mp4", ".mkv", ".mov", ".webm"},
        )
        if not ok_o or out_override is None:
            raise HTTPException(status_code=403, detail=err_o or "无效输出路径")

    bgm_resolved: Path | None = None
    if req.bgm_path.strip():
        ok_b, bgm_cand, err_b = ctx.path_guard.validate_safe_external_path(
            req.bgm_path.strip(),
            allowed_exts={".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"},
        )
        if not ok_b or bgm_cand is None:
            raise HTTPException(status_code=403, detail=err_b or "无效背景音乐路径")
        if bgm_cand.is_file():
            bgm_resolved = bgm_cand

    def _run():
        out_p = out_override if out_override is not None else (valid_clips[0].parent / f"merged_{uuid.uuid4().hex[:6]}.mp4")
        out_p.parent.mkdir(parents=True, exist_ok=True)
        list_txt = out_p.parent / f".fc_concat_{uuid.uuid4().hex[:8]}.txt"
        try:
            list_txt.write_text(
                "\n".join(f"file '{str(c).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for c in valid_clips),
                encoding="utf-8",
            )
            has_bgm = bgm_resolved is not None
            bgm_str = str(bgm_resolved) if bgm_resolved is not None else ""
            if not req.reencode and not has_bgm:
                cmd = [ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(list_txt), "-c", "copy", "-movflags", "+faststart", str(out_p)]
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=180, creationflags=_SUBPROCESS_FLAGS)
                if r.returncode == 0 and out_p.is_file() and out_p.stat().st_size > 1024:
                    return True, str(out_p.resolve())

            # Probe first clip dimensions & audio stream presence (never force landscape into 720x1280 or crash on silent video!)
            ffprobe = FFmpegHelper.get_ffprobe_path()
            src_w, src_h, has_audio = 720, 1280, True
            if ffprobe:
                try:
                    pr = subprocess.run(
                        [
                            ffprobe, "-v", "error", "-show_entries", "stream=codec_type,width,height",
                            "-of", "json", str(valid_clips[0]),
                        ],
                        capture_output=True, text=True, timeout=15, creationflags=_SUBPROCESS_FLAGS,
                    )
                    if pr.returncode == 0 and pr.stdout.strip():
                        import json as _json
                        streams = _json.loads(pr.stdout).get("streams") or []
                        has_audio = any(s.get("codec_type") == "audio" for s in streams)
                        vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
                        if vstream:
                            vw = int(vstream.get("width") or 0)
                            vh = int(vstream.get("height") or 0)
                            if vw > 0 and vh > 0:
                                src_w, src_h = (1280, 720) if vw > vh else (720, 1280)
                except Exception:
                    pass

            # Re-encode & optional BGM mix
            cmd = [ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(list_txt)]
            if has_bgm:
                vol = max(0.02, min(1.0, float(req.bgm_volume or 0.18)))
                if has_audio:
                    cmd.extend([
                        "-stream_loop", "-1", "-i", bgm_str,
                        "-filter_complex", f"[1:a]volume={vol:.2f}[bgm];[0:a][bgm]amix=inputs=2:duration=first:dropout_transition=2[aout]",
                        "-map", "0:v", "-map", "[aout]",
                    ])
                else:
                    cmd.extend([
                        "-stream_loop", "-1", "-i", bgm_str,
                        "-filter_complex", f"[1:a]volume={vol:.2f}[aout]",
                        "-map", "0:v", "-map", "[aout]", "-shortest",
                    ])
            cmd.extend([
                "-vf", f"scale={src_w}:{src_h}:force_original_aspect_ratio=decrease,pad={src_w}:{src_h}:(ow-iw)/2:(oh-ih)/2,fps=30",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out_p),
            ])
            r2 = subprocess.run(cmd, capture_output=True, text=True, timeout=300, creationflags=_SUBPROCESS_FLAGS)
            if r2.returncode != 0 or not out_p.is_file():
                return False, (r2.stderr or "FFmpeg 合并失败")[:240]
            return True, str(out_p.resolve())
        finally:
            list_txt.unlink(missing_ok=True)

    ok, info = await asyncio.to_thread(_run)
    if not ok:
        raise HTTPException(status_code=500, detail=info)
    ctx.path_guard.grant_file(info)
    return {"ok": True, "output_path": info}


# ═══════════════════════════════════════════════════════════════════════════════
# 4. 🚀 Batch Generation (/api/batch/*)
# ═══════════════════════════════════════════════════════════════════════════════

class BatchCreateReq(BaseModel):
    name: str
    images: list[dict[str, Any]] = Field(default_factory=list)
    items: list[dict[str, Any]] = Field(default_factory=list)


class BatchUpdateReq(BaseModel):
    project: dict[str, Any]


@router.get("/api/batch/overview")
async def batch_overview(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _build():
        bm = ctx.batch_model
        bm.load_all()
        projs = list(getattr(bm, "projects", None) or [])
        for pr in projs:
            od = str(pr.get("output_dir") or "").strip()
            if od and os.path.isdir(od):
                ctx.path_guard.register_root(od, persist=False, source="batch")
            for img in pr.get("images") or []:
                if isinstance(img, dict):
                    for k in ("path", "download_path"):
                        fp = str(img.get(k) or "").strip()
                        if fp and os.path.isfile(fp):
                            ctx.path_guard.grant_file(fp)
        return {
            "projects": projs,
            "total_projects": len(projs),
            "batch_templates": list(ctx.template_manager.batch_templates or []),
            "batch_categories": list(getattr(ctx.template_manager, "batch_categories", None) or []),
            "voices": list(getattr(ctx.config_manager, "flow_voices", None) or []),
            "batch_generate_dir": str(getattr(ctx.config_manager, "batch_generate_dir", "") or ""),
            "default_model": str(getattr(ctx.config_manager, "default_video_model", "") or ""),
            "default_resolution": str(getattr(ctx.config_manager, "default_video_resolution", "") or ""),
        }

    return await asyncio.to_thread(_build)


@router.post("/api/batch/projects")
async def batch_create_project(req: BatchCreateReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _create():
        raw_imgs = [dict(it, single_prompt=True) for it in (req.images or req.items)]
        proj = ctx.batch_model.create_project(req.name.strip() or "新批量任务", raw_imgs)
        for img in proj.get("images") or []:
            if isinstance(img, dict):
                img["single_prompt"] = True
        return proj

    proj = await asyncio.to_thread(_create)
    return {"ok": True, "project": proj}


@router.put("/api/batch/projects/{project_id}")
async def batch_update_project(project_id: str, req: BatchUpdateReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    proj = dict(req.project or {})
    proj["id"] = project_id
    for key in ("images", "items"):
        for it in proj.get(key) or []:
            if isinstance(it, dict):
                it["single_prompt"] = True  # Enforce single-task rule (newlines never split!)
    await asyncio.to_thread(ctx.batch_model.save_project, proj)
    return {"ok": True, "project": proj}


@router.delete("/api/batch/projects/{project_id}")
async def batch_delete_project(project_id: str, request: Request) -> dict[str, Any]:
    ok = await asyncio.to_thread(_ctx(request).batch_model.delete_project, project_id)
    return {"ok": bool(ok)}


# ═══════════════════════════════════════════════════════════════════════════════
# 5. ⚡ Colab Compute Pool (/api/colab/*)
# ═══════════════════════════════════════════════════════════════════════════════

class ColabNodeUpsertReq(BaseModel):
    node: dict[str, Any]


@router.get("/api/colab/overview")
async def colab_overview(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _build():
        cp = ctx.colab_model
        cp.load()
        return {
            "nodes": cp.list_nodes(),
            "summary": cp.summary(),
            "settings": cp.get_settings(),
            "engine_packs": cp.list_engine_packs(),
            "online_colab_tabs": len(ctx.gateway.get_online_clients(platform="colab")),
        }

    return await asyncio.to_thread(_build)


@router.post("/api/colab/node")
async def colab_upsert_node(req: ColabNodeUpsertReq, request: Request) -> dict[str, Any]:
    saved = await asyncio.to_thread(_ctx(request).colab_model.upsert_node, req.node)
    return {"ok": True, "node": saved}


@router.delete("/api/colab/node/{node_id}")
async def colab_delete_node(node_id: str, request: Request) -> dict[str, Any]:
    ok = await asyncio.to_thread(_ctx(request).colab_model.remove_node, node_id)
    return {"ok": bool(ok)}


@router.put("/api/colab/settings")
async def colab_update_settings(request: Request) -> dict[str, Any]:
    body = await request.json()
    saved = await asyncio.to_thread(_ctx(request).colab_model.update_settings, body if isinstance(body, dict) else {})
    return {"ok": True, "settings": saved}


@router.post("/api/colab/probe/{node_id}")
async def colab_probe_node(node_id: str, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    node = ctx.colab_model.get_node(node_id)
    if not node:
        raise HTTPException(status_code=404, detail="未找到 Colab 节点")
    url = str(node.get("bridge_url") or node.get("url") or "").strip().rstrip("/")
    token = str(node.get("bridge_token") or "").strip()
    if not url:
        return {"ok": False, "online": False, "error": "节点尚未配置 bridge_url"}

    def _probe():
        from services.colab_comfy_client import ColabComfyClient
        client = ColabComfyClient(url, bridge_token=token) if "bridge_token" in ColabComfyClient.__init__.__code__.co_varnames else ColabComfyClient(url, token)
        res = client.health_check() if hasattr(client, "health_check") else {}
        if isinstance(res, dict):
            ok_hc = bool(res.get("ok") or res.get("online") or res.get("status") == "ok")
            return ok_hc, res
        return bool(res), {"message": str(res)}

    try:
        online, info = await asyncio.to_thread(_probe)
    except Exception as exc:
        online, info = False, {"error": str(exc)}

    rt_updates: dict[str, Any] = {
        "state": "ready" if online else "offline",
        "last_error": "" if online else str(info.get("error") or info.get("message") or "健康检查失败"),
    }
    if online:
        for k in ("gpu_name", "vram_gb", "detected_pipeline"):
            if info.get(k):
                rt_updates[k] = info[k]
    ctx.colab_model.update_runtime(node_id, **rt_updates)
    return {"ok": True, "online": online, "message": str(info.get("gpu_name") or info.get("message") or info.get("error") or ("在线" if online else "离线")), "info": info}


# ═══════════════════════════════════════════════════════════════════════════════
# 6. 📖 Tutorials Catalog (/api/tutorials/*)
# ═══════════════════════════════════════════════════════════════════════════════

def _tutorial_model(ctx: CoreContext):
    from models.tutorial_catalog_model import TutorialCatalogModel
    ws_dir = str(getattr(ctx.config_manager, "workspace_dir", "") or "").strip() or str(ctx.data_dir)
    return TutorialCatalogModel(workspace_dir=ws_dir)


@router.get("/api/tutorials/catalog")
async def tutorials_catalog(
    request: Request,
    section: str = "",
    priority: str = "",
    only_new: bool = False,
    query: str = "",
) -> dict[str, Any]:
    ctx = _ctx(request)

    def _build():
        model = _tutorial_model(ctx)
        items = model.list_tutorials(section=section, priority=priority, only_new=only_new, query=query)
        groups = model.grouped_sections(section=section, priority=priority, only_new=only_new, query=query)
        summary = model.get_summary()
        return {
            "ok": True,
            "items": items,
            "sections": groups,
            "summary": summary,
            "folder_url": "",
            "read_only": True,
            "unlocked": model.is_unlocked,
            "link_ttl_sec": model.link_ttl_sec,
            "password_hint": model.password_hint,
        }

    return await asyncio.to_thread(_build)


@router.post("/api/tutorials/unlock")
async def tutorials_unlock(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    body = await request.json()
    pwd = str((body or {}).get("password") or "") if isinstance(body, dict) else ""

    def _do_unlock():
        model = _tutorial_model(ctx)
        ok = model.unlock(pwd)
        return ok, model.last_status_code, model.last_error

    ok, status_code, err = await asyncio.to_thread(_do_unlock)
    pwd = ""
    if not ok:
        http_code = status_code if status_code in (400, 401, 403, 429, 503) else 502
        raise HTTPException(status_code=http_code, detail=err or "教程密码不正确")
    return {"ok": True, "unlocked": True}


@router.post("/api/tutorials/refresh")
async def tutorials_refresh(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _do_refresh():
        model = _tutorial_model(ctx)
        ok = model.refresh_catalog()
        return ok, model.last_status_code, model.last_error

    ok, status_code, err = await asyncio.to_thread(_do_refresh)
    if not ok:
        http_code = status_code if status_code in (401, 403, 429, 503) else 502
        raise HTTPException(status_code=http_code, detail=err or "刷新教程目录失败")
    return {"ok": True, "unlocked": True}


@router.post("/api/tutorials/lock")
async def tutorials_lock(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    await asyncio.to_thread(_tutorial_model(ctx).lock)
    return {"ok": True, "unlocked": False}


@router.post("/api/tutorials/save")
async def tutorials_save(request: Request) -> dict[str, Any]:
    raise HTTPException(status_code=403, detail="使用教程目录为只读官方配置，仅由开发者统一维护")


@router.delete("/api/tutorials/{item_id}")
async def tutorials_delete(item_id: str, request: Request) -> dict[str, Any]:
    raise HTTPException(status_code=403, detail="使用教程目录为只读官方配置，仅由开发者统一维护")


# ═══════════════════════════════════════════════════════════════════════════════
# 7. 📦 Skill Pack (/api/skills-pack/*)
# ═══════════════════════════════════════════════════════════════════════════════

def _skill_pack_model():
    from models.skill_pack_model import SkillPackModel
    return SkillPackModel()


class SkillPackInstallReq(BaseModel):
    skill_id: str = ""
    all: bool = False
    target_dir: str = ""


@router.get("/api/skills-pack/catalog")
async def skill_pack_catalog(
    request: Request,
    category: str = "",
    query: str = "",
    install_dir: str = "",
) -> dict[str, Any]:
    def _build():
        model = _skill_pack_model()
        if model.is_unlocked and not model.is_catalog_loaded:
            model.ensure_catalog_loaded()
        return model.get_catalog_snapshot(
            category=category,
            query=query,
            install_dir=install_dir.strip() or None,
        )

    return await asyncio.to_thread(_build)


@router.post("/api/skills-pack/unlock")
async def skill_pack_unlock(request: Request) -> dict[str, Any]:
    body = await request.json()
    pwd = str((body or {}).get("password") or "") if isinstance(body, dict) else ""

    def _do_unlock():
        model = _skill_pack_model()
        ok = model.unlock(pwd)
        return ok, model.last_status_code, model.last_error

    ok, status_code, err = await asyncio.to_thread(_do_unlock)
    pwd = ""
    if not ok:
        http_code = status_code if status_code in (400, 401, 403, 429, 503) else 502
        raise HTTPException(status_code=http_code, detail=err or "访问密码不正确")
    return {"ok": True, "unlocked": True}


@router.post("/api/skills-pack/refresh")
async def skill_pack_refresh(request: Request) -> dict[str, Any]:
    def _do_refresh():
        model = _skill_pack_model()
        ok = model.refresh_catalog()
        return ok, model.last_status_code, model.last_error

    ok, status_code, err = await asyncio.to_thread(_do_refresh)
    if not ok:
        http_code = status_code if status_code in (401, 403, 429, 503) else 502
        raise HTTPException(status_code=http_code, detail=err or "刷新技能包目录失败")
    return {"ok": True, "unlocked": True}


@router.post("/api/skills-pack/lock")
async def skill_pack_lock(request: Request) -> dict[str, Any]:
    await asyncio.to_thread(_skill_pack_model().lock)
    return {"ok": True, "unlocked": False}


@router.post("/api/skills-pack/install")
async def skill_pack_install(req: SkillPackInstallReq, request: Request) -> dict[str, Any]:
    from models.skill_pack_model import get_default_install_dir

    def _do_install():
        model = _skill_pack_model()
        if not model.is_unlocked:
            raise HTTPException(status_code=401, detail="请先输入密码解锁技能包")
        model.ensure_catalog_loaded()
        if req.all:
            url = model.get_bundle_info().get("download_url") or ""
        else:
            item = model.find_item(req.skill_id)
            if not item:
                raise HTTPException(status_code=404, detail="未找到指定技能包")
            url = str(item.get("download_url") or "")
        if not url:
            raise HTTPException(status_code=404, detail="下载链接不可用，请刷新列表重试")
        target = Path(req.target_dir.strip()) if req.target_dir.strip() else get_default_install_dir()
        try:
            return model.download_and_extract(url, target)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    return await asyncio.to_thread(_do_install)
