# -*- coding: utf-8 -*-
"""
FastAPI Router for 📁 项目资源管理 (Project Media Manager) in FlowCue v3.0.
Covers:
  - Google Drive / local folder batch resource download & import (with WS progress)
  - Local image upload into `downloads/`
  - In-place horizontal flip (clears thumb cache)
  - Single rename (syncs ALL segment image_name / end_image_name / reference_images!)
  - Project / workspace auto-numbering (`FC0001.jpg...`)
  - Recycle-bin delete (clears segment references cleanly)
  - Google Drive cookies.txt inspect / save / clear
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from PIL import Image
from pydantic import BaseModel, Field

from backend.context import CoreContext
from models.project_model import IMAGE_EXTENSIONS, ProjectModel
from models.storage_manager import StorageManager
from services import downloader as dl_svc
from services.quick_review_store import move_file_to_recycle_bin, natural_sort_key

router = APIRouter(prefix="/api/projects/media", tags=["project-media"])
_MEDIA_DL_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="OralMediaDL")


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


def _list_downloads_images(pdir: Path) -> list[dict[str, Any]]:
    dl_dir = pdir / "downloads"
    if not dl_dir.is_dir():
        return []
    out = []
    for f in sorted(dl_dir.iterdir(), key=lambda x: natural_sort_key(x.name)):
        if f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS:
            out.append({
                "name": f.name,
                "path": str(f.resolve()),
                "size_bytes": f.stat().st_size,
            })
    return out


class MediaUploadReq(BaseModel):
    project_path: str
    file_paths: list[str] = Field(default_factory=list)


class MediaNamesReq(BaseModel):
    project_path: str
    image_names: list[str] = Field(default_factory=list)


class MediaRenameReq(BaseModel):
    project_path: str
    old_name: str
    new_name: str


class MediaAutoNumberReq(BaseModel):
    scope: str = "project"  # "project" | "workspace"
    project_path: str = ""
    base_path: str = ""
    start_index: int | None = None


class MediaDownloadReq(BaseModel):
    project_path: str
    urls_text: str
    auto_rename: bool = True


class GDriveCookiesReq(BaseModel):
    file_path: str = ""
    content: str = ""


@router.post("/upload-local")
async def upload_local_images(req: MediaUploadReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _copy():
        dl_dir = pdir / "downloads"
        dl_dir.mkdir(parents=True, exist_ok=True)
        copied = []
        for raw_fp in req.file_paths or []:
            ok_s, src, _err_s = ctx.path_guard.validate_safe_external_path(raw_fp.strip(), allowed_exts=IMAGE_EXTENSIONS)
            if not ok_s or src is None or not src.is_file():
                continue
            dest = dl_dir / src.name
            if dest.exists() and os.path.normcase(str(dest.resolve())) != os.path.normcase(str(src.resolve())):
                stem, suf = src.stem, src.suffix
                i = 2
                while (dl_dir / f"{stem}_{i}{suf}").exists():
                    i += 1
                dest = dl_dir / f"{stem}_{i}{suf}"
            if not dest.exists():
                shutil.copy2(str(src), str(dest))
            ctx.path_guard.grant_file(dest)
            copied.append(dest.name)
        return copied, _list_downloads_images(pdir)

    copied, images = await asyncio.to_thread(_copy)
    return {"ok": True, "copied": copied, "copied_count": len(copied), "images": images}


@router.post("/flip")
async def flip_images(req: MediaNamesReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _flip():
        dl_dir = pdir / "downloads"
        flipped = 0
        errors = []
        for name in req.image_names or []:
            fp = dl_dir / Path(name).name
            if not fp.is_file() or fp.suffix.lower() not in IMAGE_EXTENSIONS:
                errors.append(f"{name}: 文件不存在")
                continue
            try:
                with Image.open(fp) as im:
                    out = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                    save_fmt = im.format or ("JPEG" if fp.suffix.lower() in (".jpg", ".jpeg") else "PNG")
                    if save_fmt.upper() == "JPEG" and out.mode in ("RGBA", "P"):
                        out = out.convert("RGB")
                    out.save(fp, format=save_fmt, quality=95)
                ctx.media_engine.invalidate(fp)
                flipped += 1
            except Exception as exc:
                errors.append(f"{name}: {exc}")
        return flipped, errors, _list_downloads_images(pdir)

    flipped, errors, images = await asyncio.to_thread(_flip)
    return {"ok": flipped > 0 or not errors, "flipped": flipped, "errors": errors, "images": images}


@router.post("/rename")
async def rename_image(req: MediaRenameReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _rename():
        dl_dir = pdir / "downloads"
        old_n = Path(req.old_name).name
        raw_new = Path(req.new_name.strip()).name
        if not old_n or not raw_new:
            raise ValueError("文件名不能为空")
        src = dl_dir / old_n
        if not src.is_file():
            raise ValueError(f"源文件不存在: {old_n}")
        new_n = raw_new if Path(raw_new).suffix else f"{raw_new}{src.suffix}"
        dest = dl_dir / new_n
        if dest.exists() and os.path.normcase(str(dest.resolve())) != os.path.normcase(str(src.resolve())):
            raise ValueError(f"目标文件名已存在: {new_n}")
        os.rename(src, dest)
        ctx.media_engine.invalidate(src)

        # Sync ALL segment references!
        pm = ProjectModel(pdir)
        updated_refs = 0
        for seg in pm.spanish_segments or []:
            if not isinstance(seg, dict):
                continue
            if seg.get("image_name") == old_n:
                seg["image_name"] = new_n
                updated_refs += 1
            if seg.get("end_image_name") == old_n:
                seg["end_image_name"] = new_n
                updated_refs += 1
            refs = seg.get("reference_images")
            if isinstance(refs, list) and old_n in refs:
                seg["reference_images"] = [new_n if x == old_n else x for x in refs]
                updated_refs += 1
        pm.save()
        return new_n, updated_refs, _list_downloads_images(pdir)

    try:
        new_n, updated_refs, images = await asyncio.to_thread(_rename)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    return {"ok": True, "old_name": req.old_name, "new_name": new_n, "updated_refs": updated_refs, "images": images}


@router.post("/auto-number")
async def auto_number_images(req: MediaAutoNumberReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _run():
        if req.scope == "workspace":
            bp = req.base_path.strip() or ctx.resolve_active_workspace_base_path()
            if not bp or not os.path.isdir(bp):
                raise ValueError("无效工作区路径")
            sm = StorageManager(ctx.data_dir, initial_base_path=bp, persist_global=False)
            next_idx = int(req.start_index) if req.start_index else 1
            count = 0
            for proj in sm.list_projects():
                pdir = Path(proj["path"])
                if not pdir.is_dir():
                    continue
                pm = ProjectModel(pdir)
                res = pm.rename_images(start_idx=next_idx, return_next_idx=True)
                if isinstance(res, tuple) and len(res) == 2:
                    _, next_idx = res
                count += 1
            return {"scope": "workspace", "projects_renumbered": count, "next_index": next_idx}

        ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_path)
        if not ok_p or pdir is None or not pdir.is_dir():
            raise ValueError(err_p or "无效项目路径")
        pm = ProjectModel(pdir)
        pm.rename_images(start_idx=req.start_index, return_next_idx=False)
        return {"scope": "project", "images": _list_downloads_images(pdir)}

    try:
        res = await asyncio.to_thread(_run)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    return {"ok": True, **res}


@router.post("/delete")
async def delete_images(req: MediaNamesReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _del():
        dl_dir = pdir / "downloads"
        deleted_names: set[str] = set()
        errors: list[str] = []
        for name in req.image_names or []:
            clean_n = Path(name).name
            fp = dl_dir / clean_n
            if not fp.is_file():
                continue
            ok_rm, err_rm = move_file_to_recycle_bin(fp)
            if ok_rm:
                ctx.media_engine.invalidate(fp)
                deleted_names.add(clean_n)
            else:
                errors.append(f"{clean_n}: {err_rm}")
        if deleted_names:
            pm = ProjectModel(pdir)
            for seg in pm.spanish_segments or []:
                if not isinstance(seg, dict):
                    continue
                if seg.get("image_name") in deleted_names:
                    seg["image_name"] = ""
                if seg.get("end_image_name") in deleted_names:
                    seg["end_image_name"] = ""
                refs = seg.get("reference_images")
                if isinstance(refs, list):
                    seg["reference_images"] = [r for r in refs if r not in deleted_names]
            pm.save()
        return len(deleted_names), errors, _list_downloads_images(pdir)

    cnt, errors, images = await asyncio.to_thread(_del)
    return {"ok": True, "deleted": cnt, "errors": errors, "images": images}


def enqueue_project_download(ctx: CoreContext, pdir: Path, urls_text: str, auto_rename: bool = True) -> dict[str, Any]:
    """Queues a Google Drive / local-folder resource download onto the bounded 3-worker pool."""
    entries = dl_svc.parse_resource_entries(urls_text or "")
    if not entries:
        return {"ok": False, "job_id": "", "entry_count": 0}

    job_id = f"dl_{uuid.uuid4().hex[:8]}"

    def _worker():
        import requests as _requests
        dl_dir = pdir / "downloads"
        dl_dir.mkdir(parents=True, exist_ok=True)
        ctx.config_manager.load()
        cookies_file = str(getattr(ctx.config_manager, "gdrive_cookies_file", "") or "").strip()
        if not cookies_file:
            cookies_file = dl_svc.get_default_gdrive_cookies_file() or ""
        downloaded = 0
        errors: list[str] = []
        sess = _requests.Session()
        if cookies_file and os.path.isfile(cookies_file):
            try:
                dl_svc.load_gdrive_cookies_into_session(sess, cookies_file)
            except Exception:
                pass
        try:
            for idx, entry in enumerate(entries):
                ctx.event_bus.publish_threadsafe("media_download_progress", {
                    "job_id": job_id,
                    "project_path": str(pdir),
                    "current": idx + 1,
                    "total": len(entries),
                    "entry": str(entry),
                    "status": "running",
                })
                try:
                    if dl_svc.looks_like_local_resource(entry):
                        lp = Path(dl_svc.normalize_local_path(entry))
                        if lp.is_dir():
                            for f in sorted(lp.iterdir(), key=lambda x: natural_sort_key(x.name)):
                                if f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS:
                                    dest = dl_dir / f.name
                                    if not dest.exists():
                                        shutil.copy2(str(f), str(dest))
                                    downloaded += 1
                        elif lp.is_file() and lp.suffix.lower() in IMAGE_EXTENSIONS:
                            dest = dl_dir / lp.name
                            if not dest.exists():
                                shutil.copy2(str(lp), str(dest))
                            downloaded += 1
                    else:
                        folder_id = dl_svc.extract_gdrive_folder_id(entry)
                        if folder_id:
                            files = dl_svc.list_gdrive_folder_files(entry, cookies_file=cookies_file) or []
                            for fobj in files:
                                fid = fobj.get("id") or ""
                                fname = fobj.get("name") or f"{fid}.jpg"
                                if fid:
                                    dl_svc.download_gdrive_file_with_session(sess, f"https://drive.google.com/uc?id={fid}", dl_dir / fname)
                                    downloaded += 1
                        else:
                            fid = dl_svc.extract_gdrive_file_id(entry)
                            if fid:
                                dl_svc.download_gdrive_file_with_session(sess, entry, dl_dir / f"gd_{fid[:10]}.jpg")
                                downloaded += 1
                except Exception as exc:
                    errors.append(f"{entry}: {exc}")

            if auto_rename and downloaded > 0:
                try:
                    pm = ProjectModel(pdir)
                    pm.rename_images(return_next_idx=False)
                except Exception:
                    pass
        finally:
            sess.close()

        ctx.event_bus.publish_threadsafe("media_download_progress", {
            "job_id": job_id,
            "project_path": str(pdir),
            "downloaded": downloaded,
            "errors": errors,
            "status": "done",
        })

    _MEDIA_DL_POOL.submit(_worker)
    return {"ok": True, "job_id": job_id, "entry_count": len(entries)}


@router.post("/download")
async def download_resources(req: MediaDownloadReq, request: Request) -> dict[str, Any]:
    """Starts background Google Drive / local-folder image import and streams `media_download_progress`."""
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.project_path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")
    res = enqueue_project_download(ctx, pdir, req.urls_text or "", auto_rename=req.auto_rename)
    if not res["ok"]:
        raise HTTPException(status_code=400, detail="未识别到有效的 Google Drive 链接或本地路径")
    return res


@router.get("/gdrive-cookies")
async def get_gdrive_cookies(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ctx.config_manager.load()
    fp = str(getattr(ctx.config_manager, "gdrive_cookies_file", "") or "").strip()
    if not fp:
        fp = dl_svc.get_default_gdrive_cookies_file() or ""
    exists = bool(fp and os.path.isfile(fp))
    summary = dl_svc.summarize_gdrive_cookies_file(fp) if exists else {}
    return {"ok": True, "file_path": fp, "exists": exists, "summary": summary}


@router.post("/gdrive-cookies")
async def save_gdrive_cookies(req: GDriveCookiesReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    target = ""
    if req.content.strip():
        cookies_dir = ctx.data_dir / "cookies"
        cookies_dir.mkdir(parents=True, exist_ok=True)
        out = cookies_dir / "gdrive_cookies.txt"
        out.write_text(req.content, encoding="utf-8")
        target = str(out.resolve())
    elif req.file_path.strip():
        ok_c, ck_p, err_c = ctx.path_guard.validate_safe_external_path(req.file_path.strip(), allowed_exts={".txt"})
        if not ok_c or ck_p is None or not ck_p.is_file():
            raise HTTPException(status_code=403, detail=err_c or "无效的 cookies.txt 文件路径")
        target = str(ck_p)
    else:
        raise HTTPException(status_code=400, detail="请提供有效的 cookies.txt 文件路径或粘贴内容")
    ctx.config_manager.load()
    ctx.config_manager.gdrive_cookies_file = target
    ctx.config_manager.save()
    return {"ok": True, "file_path": target, "summary": dl_svc.summarize_gdrive_cookies_file(target)}


@router.delete("/gdrive-cookies")
async def clear_gdrive_cookies(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ctx.config_manager.load()
    ctx.config_manager.gdrive_cookies_file = ""
    ctx.config_manager.save()
    return {"ok": True}
