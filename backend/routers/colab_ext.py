# -*- coding: utf-8 -*-
"""
FastAPI Extended Router for ⚡ Colab 算力池 & 引擎包管理器 (Milestone 6) in FlowCue v3.0.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from services.colab_workflow_engine import analyze_comfy_workflow, extract_engine_pack_from_ipynb

router = APIRouter(prefix="/api/colab", tags=["colab-ext"])


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


class DeployScriptReq(BaseModel):
    profile: str = "h3_pika_hybrid_int8"
    bridge_token: str = ""
    hf_token: str = ""


class ManualConnectReq(BaseModel):
    bridge_url: str
    bridge_token: str = ""


class ShutdownNodeReq(BaseModel):
    close_browser: bool = True


class EnqueueTasksReq(BaseModel):
    tasks: list[dict[str, Any]] = Field(default_factory=list)


class AnalyzeJsonReq(BaseModel):
    workflow_json: dict[str, Any]
    name: str = ""


class ExtractIpynbReq(BaseModel):
    ipynb_path: str = ""
    ipynb_json: dict[str, Any] | None = None
    name: str = ""


class SavePackReq(BaseModel):
    pack: dict[str, Any]


@router.post("/deploy-script")
async def deploy_script(req: DeployScriptReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    try:
        code, token = await asyncio.to_thread(
            ctx.colab_scheduler.build_deploy_script,
            req.profile,
            bridge_token=req.bridge_token,
            hf_token=req.hf_token,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "cell_code": code, "bridge_token": token}


@router.post("/nodes/{node_id}/connect-manual")
async def connect_manual(node_id: str, req: ManualConnectReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    return await asyncio.to_thread(ctx.colab_scheduler.connect_manual_node, node_id, req.bridge_url, req.bridge_token)


@router.post("/nodes/{node_id}/deploy")
async def deploy_node(node_id: str, request: Request) -> dict[str, Any]:
    return await _ctx(request).colab_scheduler.deploy_browser_node(node_id)


@router.post("/nodes/{node_id}/shutdown")
async def shutdown_node(node_id: str, req: ShutdownNodeReq, request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(_ctx(request).colab_scheduler.shutdown_node, node_id, close_browser=req.close_browser)


@router.post("/shutdown-all")
async def shutdown_all(request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(_ctx(request).colab_scheduler.shutdown_all_nodes, close_browser=True)


@router.get("/queue")
async def get_queue(request: Request) -> dict[str, Any]:
    return {"ok": True, **_ctx(request).colab_scheduler.get_queue_snapshot()}


@router.post("/queue/enqueue")
async def enqueue_tasks(req: EnqueueTasksReq, request: Request) -> dict[str, Any]:
    return _ctx(request).colab_scheduler.enqueue_tasks(req.tasks)


@router.post("/queue/cancel")
async def cancel_queue(request: Request) -> dict[str, Any]:
    return _ctx(request).colab_scheduler.cancel_all_tasks()


@router.post("/packs/analyze-json")
async def analyze_pack_json(req: AnalyzeJsonReq) -> dict[str, Any]:
    try:
        res = await asyncio.to_thread(analyze_comfy_workflow, req.workflow_json, name=req.name)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "analysis": res}


@router.post("/packs/extract-ipynb")
async def extract_pack_ipynb(req: ExtractIpynbReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    target: Any = req.ipynb_json
    if target is None and req.ipynb_path.strip():
        ok_i, p, err_i = ctx.path_guard.validate_safe_external_path(req.ipynb_path.strip(), allowed_exts={".ipynb"})
        if not ok_i or p is None:
            raise HTTPException(status_code=403, detail=err_i or "无效的 .ipynb 路径")
        if not p.is_file():
            raise HTTPException(status_code=404, detail="未找到 .ipynb 文件")
        target = p
    if target is None:
        raise HTTPException(status_code=400, detail="请提供 ipynb_path 或 ipynb_json")
    try:
        pack = await asyncio.to_thread(extract_engine_pack_from_ipynb, target, name=req.name)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "pack": pack}


@router.post("/packs/save")
async def save_pack(req: SavePackReq, request: Request) -> dict[str, Any]:
    try:
        saved = await asyncio.to_thread(_ctx(request).colab_model.save_custom_engine_pack, req.pack)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "pack": saved}


@router.delete("/packs/{pack_id}")
async def delete_pack(pack_id: str, request: Request) -> dict[str, Any]:
    ok = await asyncio.to_thread(_ctx(request).colab_model.delete_custom_engine_pack, pack_id)
    return {"ok": bool(ok)}
