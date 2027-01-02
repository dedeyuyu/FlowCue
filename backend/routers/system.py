# -*- coding: utf-8 -*-
"""
System, Media Streaming (HTTP 206), Thumbnail Cache, AI Queue, & Real-time /ws/ui Router.
"""
from __future__ import annotations

import asyncio
import hmac
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response

from backend import __version__ as CORE_VERSION
from backend.context import CoreContext
from backend.media_engine import build_range_media_response
from version import __version__ as LEGACY_VERSION

router = APIRouter()
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


@router.get("/api/health")
async def health(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    expected_token = getattr(request.app.state, "core_token", "")
    if expected_token:
        provided = (request.headers.get("x-flowcue-core-token") or "").strip()
        if not hmac.compare_digest(provided.encode("utf-8"), expected_token.encode("utf-8")):
            return {
                "ok": True,
                "service": "FlowCue-Core",
                "version": CORE_VERSION,
            }
    return {
        "ok": True,
        "service": "FlowCue-Core",
        "version": CORE_VERSION,
        "legacy_compat_version": LEGACY_VERSION,
        "pid": os.getpid(),
        "data_dir": str(ctx.data_dir),
        "gateway": ctx.gateway.get_status_dict(),
    }


@router.get("/api/system/status")
async def system_status(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    return {
        "ok": True,
        "version": CORE_VERSION,
        "legacy_version": LEGACY_VERSION,
        "pid": os.getpid(),
        "data_dir": str(ctx.data_dir),
        "gateway": ctx.gateway.get_status_dict(),
        "ai_queue": ctx.agy_runner.get_snapshot(),
        "mcp_bridge": ctx.mcp_bridge.get_status() if hasattr(ctx, "mcp_bridge") else {"online": False, "port": 0},
        "ws_ui_clients": ctx.event_bus.client_count,
    }


@router.post("/api/system/plugin-gateway/retry")
async def retry_plugin_gateway(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    if ctx.gateway.is_running():
        return {"ok": True, "gateway": ctx.gateway.get_status_dict()}
    ok = await ctx.gateway.start()
    return {"ok": ok, "gateway": ctx.gateway.get_status_dict()}


@router.post("/api/system/launch-legacy")
async def launch_legacy_pyqt(request: Request) -> dict[str, Any]:
    """Launches existing FlowCue v2.x PyQt6 desktop app for Phase 2/3 tabs not yet migrated."""
    local_app = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    installed_exe = local_app / "Programs" / "FlowCue" / "FlowCue.exe"
    repo_main = Path(__file__).resolve().parent.parent.parent / "main.py"
    cflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        if installed_exe.is_file():
            subprocess.Popen([str(installed_exe)], cwd=str(installed_exe.parent))
            return {"ok": True, "launched": str(installed_exe)}
        if repo_main.is_file():
            subprocess.Popen([sys.executable, str(repo_main)], cwd=str(repo_main.parent), creationflags=cflags)
            return {"ok": True, "launched": str(repo_main)}
        return {"ok": False, "error": "未找到旧版 FlowCue.exe 或 main.py"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ── AI Queue API ───────────────────────────────────────────────────────────────

@router.get("/api/ai-queue")
async def get_ai_queue(request: Request) -> dict[str, Any]:
    return _ctx(request).agy_runner.get_snapshot()


@router.post("/api/ai-queue/{job_id}/cancel")
async def cancel_ai_job(job_id: str, request: Request) -> dict[str, Any]:
    ok = _ctx(request).agy_runner.cancel_job(job_id)
    return {"ok": ok, "ai_queue": _ctx(request).agy_runner.get_snapshot()}


@router.post("/api/ai-queue/stop-all")
async def stop_all_ai_jobs(request: Request) -> dict[str, Any]:
    stopped = _ctx(request).agy_runner.stop_all()
    return {"ok": True, "stopped": stopped, "ai_queue": _ctx(request).agy_runner.get_snapshot()}


@router.post("/api/ai-queue/{job_id}/retry")
async def retry_ai_job(job_id: str, request: Request) -> dict[str, Any]:
    snap = _ctx(request).agy_runner.retry_job(job_id)
    if not snap:
        raise HTTPException(status_code=404, detail="未找到该任务记录")
    return {"ok": True, "job": snap, "ai_queue": _ctx(request).agy_runner.get_snapshot()}


@router.post("/api/ai-queue/clear-finished")
async def clear_finished_ai_jobs(request: Request) -> dict[str, Any]:
    res = _ctx(request).agy_runner.clear_finished_jobs()
    return {"ok": True, **res, "ai_queue": _ctx(request).agy_runner.get_snapshot()}


@router.get("/api/ai-queue/{job_id}/log")
async def get_ai_job_log(job_id: str, request: Request) -> dict[str, Any]:
    if not _JOB_ID_RE.fullmatch(job_id):
        raise HTTPException(status_code=400, detail="无效的 job_id")
    ctx = _ctx(request)
    text = ctx.agy_runner.get_job_log(job_id)
    return {"ok": True, "job_id": job_id, "log": text, "log_path": str(ctx.agy_runner._logs_dir / f"{job_id}.log")}


@router.get("/api/ai-queue/config")
async def get_ai_config(request: Request) -> dict[str, Any]:
    return _ctx(request).agy_runner.get_config()


@router.put("/api/ai-queue/config")
async def update_ai_config(request: Request) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效配置")
    saved = _ctx(request).agy_runner.update_config(body)
    return {"ok": True, "config": saved}


# ── HTTP 206 Media Streaming & Non-Blocking Thumbnail Engine ─────────────────────

@router.get("/api/media/stream")
async def stream_media(request: Request, path: str = Query(..., min_length=1)) -> Response:
    ctx = _ctx(request)
    ok, resolved, err = ctx.path_guard.is_allowed_path(path, require_media_ext=True)
    if not ok or resolved is None:
        raise HTTPException(status_code=403, detail=err)
    return build_range_media_response(request, resolved)


@router.get("/api/media/thumb")
async def get_media_thumb(
    request: Request,
    path: str = Query(..., min_length=1),
    max_dim: int = Query(560, ge=120, le=1280),
) -> Response:
    ctx = _ctx(request)
    ok, resolved, err = ctx.path_guard.is_allowed_path(path, require_media_ext=True)
    if not ok or resolved is None:
        raise HTTPException(status_code=403, detail=err)
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="媒体文件不存在")

    try:
        meta = await ctx.media_engine.get_or_build_meta(resolved, max_dim=max_dim)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="媒体文件不存在")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"提取缩略图失败: {exc}")

    thumb_path = Path(meta.get("thumb_path") or "")
    if thumb_path.is_file():
        return FileResponse(
            path=str(thumb_path),
            media_type="image/jpeg",
            headers={
                "Cache-Control": "public, max-age=604800, immutable",
                "X-Media-Duration": str(meta.get("duration") or 0),
                "X-Media-Width": str(meta.get("width") or 0),
                "X-Media-Height": str(meta.get("height") or 0),
            },
        )
    # Fallback for direct image files if thumbnail generation failed
    if resolved.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"):
        return build_range_media_response(request, resolved)
    raise HTTPException(status_code=404, detail="未能生成缩略图")


@router.get("/api/media/meta")
async def get_media_meta(request: Request, path: str = Query(..., min_length=1)) -> dict[str, Any]:
    ctx = _ctx(request)
    ok, resolved, err = ctx.path_guard.is_allowed_path(path, require_media_ext=True)
    if not ok or resolved is None:
        raise HTTPException(status_code=403, detail=err)
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="媒体文件不存在")
    meta = await ctx.media_engine.get_or_build_meta(resolved)
    return {
        "path": str(resolved),
        "duration": round(float(meta.get("duration") or 0.0), 2),
        "width": int(meta.get("width") or 0),
        "height": int(meta.get("height") or 0),
        "size_bytes": int(meta.get("size_bytes") or 0),
    }


# ── Real-time UI Push Bus (/ws/ui) ─────────────────────────────────────────────

@router.websocket("/ws/ui")
async def ui_websocket(ws: WebSocket) -> None:
    from backend.server import is_allowed_ui_ws_origin, is_core_token_valid

    origin = ws.headers.get("origin", "")
    if not is_allowed_ui_ws_origin(origin):
        await ws.close(code=1008)
        return
    expected_token = getattr(ws.app.state, "core_token", "")
    if expected_token:
        provided = (ws.query_params.get("token") or ws.headers.get("x-flowcue-core-token") or "").strip()
        if not is_core_token_valid(provided, expected_token):
            await ws.close(code=1008)
            return

    ctx: CoreContext = ws.app.state.ctx
    await ctx.event_bus.connect(ws)
    try:
        # Send immediate bootstrap snapshot upon connect
        await ws.send_json({
            "type": "hello",
            "data": {
                "version": CORE_VERSION,
                "gateway": ctx.gateway.get_status_dict(),
                "ai_queue": ctx.agy_runner.get_snapshot(),
                "auto_image_run": ctx.auto_image.get_run_state(),
            },
        })
        while True:
            text = await ws.receive_text()
            if text == "ping":
                await ws.send_text('{"type":"pong"}')
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        ctx.event_bus.disconnect(ws)
