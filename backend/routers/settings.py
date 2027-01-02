# -*- coding: utf-8 -*-
"""
Unified Settings, Presets CRUD, AI Engine/Skills, MCP Config, Custom Voices,
Update Check, Extension Sync & Runtime Status Router for FlowCue v3.0.
Zero PyQt6 dependency — 100% compatible with Classic `.app_config.json`, `templates.json`,
`motions.json`, `batch_templates.json`, `agy_config.json`, and `story_edit_rules.json`.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from models.agy_config import (
    STAGE_ORDER,
    canonicalize_external_skill_path,
    discover_available_skills,
    get_default_stage_skills,
    import_skill_into_skills_dir,
    load_agy_config,
    resolve_agy_binary,
    resolve_skills_dir,
    save_agy_config,
)
from models.config_manager import ConfigManager
from models import story_edit_rules as ser
from models.template_manager import PRESET_COLOR_PALETTE
from services import extension_sync
from services.agy_stage_prompts import STAGE_META, get_stage_label
from services.ffmpeg_helper import FFmpegHelper
from version import GITHUB_REPO, __version__ as LEGACY_VERSION

router = APIRouter()
_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

_CONFIG_KEYS = (
    # Directories (all 12+ unified paths)
    "base_path",
    "story_root_dir",
    "story_export_root_dir",
    "story_adopt_root_dir",
    "batch_generate_dir",
    "batch_browser_download_dir",
    "gpt_projects_root_dir",
    "atlas_root_dir",
    "bgm_library_dir",
    "reels_title_cards_dir",
    "reels_phone_cards_dir",
    "duet_viral_library_dir",
    "duet_workspace_dir",
    # Appearance
    "theme_mode",
    "ui_scale",
    # Oral & segmentation rules
    "forced_split_marker",
    "char_duration_rules",
    "duration_points_rules",
    "duration_points_rules_360p",
    "default_video_model",
    "default_generation_mode",
    "default_aspect_ratio",
    "default_video_resolution",
    "default_head_720p_count",
    "enable_end_frame",
    "task_interval",
    "max_batch_points",
    "max_subtasks_per_batch",
    "min_segment_chars",
    "edge_extra_duration",
    "speech_language",
    "gladia_api_keys",
    "elevenlabs_api_keys",
    "breath_pad_before",
    "breath_pad_after",
    "import_columns",
    # Story / RH / Flow / Muse / Dola / PixVerse / Cruise
    "rh_default_model",
    "rh_default_mode",
    "rh_default_aspect_ratio",
    "rh_default_resolution",
    "rh_max_per_browser",
    "story_flow_model",
    "story_flow_aspect_ratio",
    "story_flow_resolution",
    "story_flow_max_points",
    "story_flow_allow_pro_fallback",
    "story_mixed_res_720p",
    "dola_keyframe_policy",
    "dola_cooldown_days",
    "muse_sheet_url",
    "muse_sheet_tab",
    "muse_default_model",
    "muse_drive_root_url",
    "muse_sheet_auto_poll",
    "muse_sheet_poll_minutes",
    "muse_cooldown_hours",
    "rh_cruise_dwell",
    "rh_cruise_interval",
    "rh_auto_cruise",
    # Download cookies & proxy
    "gdrive_cookies_file",
    "ref_download_cookies_file",
    "ref_download_proxy",
    # Extension sync custom path
    "custom_extension_dir",
)


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


def _serialize_all_settings(ctx: CoreContext) -> dict[str, Any]:
    cm = ctx.config_manager
    cm.load()
    cfg: dict[str, Any] = {}
    for k in _CONFIG_KEYS:
        if hasattr(cm, k):
            cfg[k] = getattr(cm, k)
    cfg["base_path"] = ctx.resolve_active_workspace_base_path() or str(getattr(cm, "base_path", "") or "")
    cfg["gpt_projects_root_dir"] = str(getattr(ctx.gpt_model, "projects_root_dir", "") or getattr(cm, "gpt_projects_root_dir", "") or "")
    cfg["atlas_root_dir"] = str(getattr(ctx.atlas_model, "root_dir", "") or getattr(cm, "atlas_root_dir", "") or "")
    cfg["bgm_library_dir"] = str(getattr(ctx.bgm_model, "library_dir", "") or getattr(cm, "bgm_library_dir", "") or "")
    cfg["supported_video_models"] = list(getattr(ConfigManager, "SUPPORTED_VIDEO_MODELS", []) or [])
    cfg["agy"] = load_agy_config(ctx.data_dir)
    cfg["gpt_settings"] = dict(getattr(ctx.gpt_model, "settings", {}) or {})
    cfg["global_edit_rules"] = ser.load_global_edit_rules(ctx.data_dir)
    return cfg


# ── 1. Unified Settings ───────────────────────────────────────────────────────

@router.get("/api/system/settings")
async def get_unified_settings(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    return await asyncio.to_thread(_serialize_all_settings, ctx)


@router.put("/api/system/settings")
async def save_unified_settings(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效配置请求")

    def _save() -> dict[str, Any]:
        cm = ctx.config_manager
        cm.load()
        for k in _CONFIG_KEYS:
            if k in body and hasattr(cm, k):
                setattr(cm, k, body[k])
        # Keep specialized model roots synchronized
        if "gpt_projects_root_dir" in body:
            groot = str(body["gpt_projects_root_dir"] or "").strip()
            if groot and hasattr(ctx.gpt_model, "set_projects_root_dir"):
                ctx.gpt_model.set_projects_root_dir(groot)
        if "atlas_root_dir" in body:
            aroot = str(body["atlas_root_dir"] or "").strip()
            if aroot:
                ctx.atlas_model.set_root_dir(aroot)
        if "bgm_library_dir" in body:
            broot = str(body["bgm_library_dir"] or "").strip()
            if broot and hasattr(ctx.bgm_model, "set_library_dir"):
                ctx.bgm_model.set_library_dir(broot)
        cm.save()

        if isinstance(body.get("agy"), dict):
            ctx.agy_runner.update_config(body["agy"])
        if isinstance(body.get("gpt_settings"), dict):
            norm_g = dict(body["gpt_settings"])
            if norm_g.get("gpt_quota_mode") == "fixed_cap":
                norm_g["gpt_quota_mode"] = "fixed"
            if "max_per_account" in norm_g and "max_tasks_per_account" not in norm_g:
                norm_g["max_tasks_per_account"] = norm_g.pop("max_per_account")
            if "collage_over_3" in norm_g and "auto_collage_over_3" not in norm_g:
                norm_g["auto_collage_over_3"] = norm_g.pop("collage_over_3")
            ctx.gpt_model.update_settings(**norm_g)
        if isinstance(body.get("global_edit_rules"), dict):
            ser.save_global_edit_rules(ctx.data_dir, body["global_edit_rules"])

        if body.get("base_path") and os.path.isdir(str(body["base_path"])):
            target_bp = str(Path(str(body["base_path"]).strip()).resolve())
            norm_bp = os.path.normcase(os.path.abspath(target_bp))
            ws_list = list(getattr(cm, "project_workspaces", None) or [])
            active_id = str(getattr(cm, "active_workspace_id", "") or "")
            for w in ws_list:
                if not isinstance(w, dict):
                    continue
                wid = str(w.get("id") or "")
                wbp = str(w.get("base_path") or "").strip()
                if wid and wid != active_id and wbp and os.path.normcase(os.path.abspath(wbp)) == norm_bp:
                    raise HTTPException(
                        status_code=409,
                        detail=f"该目录已被工作区【{w.get('name') or wid}】使用，请选择独立目录以保持工作区隔离",
                    )
            for w in ws_list:
                if isinstance(w, dict) and str(w.get("id") or "") == active_id:
                    w["base_path"] = target_bp
                    break
            cm.project_workspaces = ws_list
            cm.base_path = target_bp
            cm.save()
            from models.storage_manager import StorageManager
            StorageManager(ctx.data_dir, persist_global=True).set_base_path(target_bp)

        ctx.sync_authorized_roots()
        return _serialize_all_settings(ctx)

    saved = await asyncio.to_thread(_save)
    return {"ok": True, "settings": saved}


@router.post("/api/system/settings/apply-model-defaults")
async def apply_model_defaults(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    body = await request.json()
    model_name = str((body or {}).get("model") or "").strip()
    if not model_name:
        raise HTTPException(status_code=400, detail="请指定视频模型名称")
    norm_model = ConfigManager.normalize_video_model(model_name)
    char_rules = ConfigManager.default_char_rules_for_model(norm_model)
    pts_rules = ConfigManager.default_points_rules_for_model(norm_model)
    pts_360 = ConfigManager.default_points_rules_360p()
    return {
        "ok": True,
        "model": norm_model,
        "char_duration_rules": char_rules,
        "duration_points_rules": pts_rules,
        "duration_points_rules_360p": pts_360,
    }


@router.post("/api/system/settings/restore-oral-defaults")
async def restore_oral_defaults(request: Request) -> dict[str, Any]:
    return {
        "ok": True,
        "forced_split_marker": ConfigManager.DEFAULT_FORCED_SPLIT_MARKER,
        "default_video_model": ConfigManager.DEFAULT_VIDEO_MODEL,
        "default_generation_mode": ConfigManager.DEFAULT_GENERATION_MODE,
        "default_aspect_ratio": ConfigManager.DEFAULT_ASPECT_RATIO,
        "default_video_resolution": ConfigManager.DEFAULT_VIDEO_RESOLUTION,
        "default_head_720p_count": ConfigManager.DEFAULT_HEAD_720P_COUNT,
        "max_batch_points": ConfigManager.DEFAULT_MAX_BATCH_POINTS,
        "max_subtasks_per_batch": ConfigManager.DEFAULT_MAX_SUBTASKS_PER_BATCH,
        "min_segment_chars": ConfigManager.DEFAULT_MIN_SEGMENT_CHARS,
        "edge_extra_duration": ConfigManager.DEFAULT_EDGE_EXTRA_DURATION,
        "task_interval": ConfigManager.DEFAULT_TASK_INTERVAL,
        "breath_pad_before": ConfigManager.DEFAULT_BREATH_PAD_BEFORE,
        "breath_pad_after": ConfigManager.DEFAULT_BREATH_PAD_AFTER,
        "char_duration_rules": list(ConfigManager.DEFAULT_CHAR_DURATION_RULES),
        "duration_points_rules": list(ConfigManager.DEFAULT_DURATION_POINTS_RULES),
        "duration_points_rules_360p": list(ConfigManager.DEFAULT_DURATION_POINTS_RULES_360P),
        "import_columns": list(ConfigManager.DEFAULT_IMPORT_COLUMNS),
    }


# ── 2. Full Presets Management (Templates / Motions / Batch Templates) ────────

class PresetSaveFullReq(BaseModel):
    kind: str  # "template" | "motion" | "batch_template"
    id: str = ""
    name: str
    content: str
    color: str = ""
    group: str = ""
    category: str = ""


class PresetDeleteFullReq(BaseModel):
    kind: str
    id: str


class PresetReorderReq(BaseModel):
    kind: str
    ordered_ids: list[str] = Field(default_factory=list)


class PresetResetReq(BaseModel):
    kind: str


class BatchCatReq(BaseModel):
    action: str  # "add" | "delete" | "assign"
    category: str = ""
    template_ids: list[str] = Field(default_factory=list)


class PresetTableImportReq(BaseModel):
    kind: str
    text: str
    mode: str = "append"  # "append" | "overwrite"
    category: str = ""


def _presets_snapshot(ctx: CoreContext) -> dict[str, Any]:
    tm = ctx.template_manager
    tm.load_all()
    return {
        "templates": list(tm.templates or []),
        "motions": list(tm.motions or []),
        "batch_templates": list(tm.batch_templates or []),
        "batch_categories": list(tm.get_batch_categories() or []),
        "color_palette": list(PRESET_COLOR_PALETTE or []),
    }


@router.get("/api/presets/all")
async def get_all_presets(request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(_presets_snapshot, _ctx(request))


@router.post("/api/presets/save")
async def save_preset_full(req: PresetSaveFullReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _run():
        tm = ctx.template_manager
        tm.load_all()
        if req.kind == "template":
            lst, save_fn = tm.templates, tm.save_templates
        elif req.kind == "motion":
            lst, save_fn = tm.motions, tm.save_motions
        elif req.kind == "batch_template":
            lst, save_fn = tm.batch_templates, tm.save_batch_templates
        else:
            raise ValueError(f"未知预设类型: {req.kind}")

        pid = req.id.strip() or f"{req.kind}_{uuid.uuid4().hex[:8]}"
        found = next((x for x in lst if str(x.get("id") or "") == pid), None)
        if found:
            found["name"] = req.name.strip()
            found["content"] = req.content
            found["color"] = req.color
            if req.kind == "batch_template":
                found["category"] = req.category
            else:
                found["group"] = req.group
        else:
            entry: dict[str, Any] = {
                "id": pid,
                "name": req.name.strip(),
                "content": req.content,
                "color": req.color,
            }
            if req.kind == "batch_template":
                entry["category"] = req.category
            else:
                entry["group"] = req.group
            lst.append(entry)
        save_fn()
        return _presets_snapshot(ctx)

    try:
        return {"ok": True, **(await asyncio.to_thread(_run))}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))


@router.post("/api/presets/delete")
async def delete_preset_full(req: PresetDeleteFullReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _run():
        tm = ctx.template_manager
        tm.load_all()
        if req.kind == "template":
            tm.templates = [x for x in tm.templates if str(x.get("id") or "") != req.id]
            tm.save_templates()
        elif req.kind == "motion":
            tm.motions = [x for x in tm.motions if str(x.get("id") or "") != req.id]
            tm.save_motions()
        elif req.kind == "batch_template":
            tm.batch_templates = [x for x in tm.batch_templates if str(x.get("id") or "") != req.id]
            tm.save_batch_templates()
        return _presets_snapshot(ctx)

    return {"ok": True, **(await asyncio.to_thread(_run))}


@router.post("/api/presets/reorder")
async def reorder_presets(req: PresetReorderReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _run():
        tm = ctx.template_manager
        tm.load_all()
        if req.kind == "template":
            src, save_fn, attr = tm.templates, tm.save_templates, "templates"
        elif req.kind == "motion":
            src, save_fn, attr = tm.motions, tm.save_motions, "motions"
        else:
            src, save_fn, attr = tm.batch_templates, tm.save_batch_templates, "batch_templates"
        by_id = {str(x.get("id") or ""): x for x in src}
        reordered = [by_id[i] for i in req.ordered_ids if i in by_id]
        for x in src:
            if str(x.get("id") or "") not in set(req.ordered_ids):
                reordered.append(x)
        setattr(tm, attr, reordered)
        save_fn()
        return _presets_snapshot(ctx)

    return {"ok": True, **(await asyncio.to_thread(_run))}


@router.post("/api/presets/reset")
async def reset_presets(req: PresetResetReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _run():
        tm = ctx.template_manager
        if req.kind == "template":
            tm.init_default_templates()
        elif req.kind == "motion":
            tm.init_default_motions()
        elif req.kind == "batch_template":
            tm.init_default_batch_templates()
        return _presets_snapshot(ctx)

    return {"ok": True, **(await asyncio.to_thread(_run))}


@router.post("/api/presets/batch-categories")
async def manage_batch_categories(req: BatchCatReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _run():
        tm = ctx.template_manager
        tm.load_all()
        cat = req.category.strip()
        if req.action == "add" and cat:
            tm.add_batch_category(cat)
        elif req.action == "delete" and cat:
            tm.delete_batch_category(cat)
        elif req.action == "assign":
            id_set = set(req.template_ids or [])
            for bt in tm.batch_templates:
                if str(bt.get("id") or "") in id_set:
                    bt["category"] = cat
            tm.save_batch_templates()
        return _presets_snapshot(ctx)

    return {"ok": True, **(await asyncio.to_thread(_run))}


@router.post("/api/presets/import-table")
async def import_presets_table(req: PresetTableImportReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    raw = str(req.text or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="粘贴内容不能为空")

    def _run():
        tm = ctx.template_manager
        tm.load_all()
        if req.kind == "template":
            lst, save_fn = tm.templates, tm.save_templates
        elif req.kind == "motion":
            lst, save_fn = tm.motions, tm.save_motions
        else:
            lst, save_fn = tm.batch_templates, tm.save_batch_templates

        by_name = {str(x.get("name") or "").strip(): x for x in lst}
        added = 0
        updated = 0
        for ln in raw.splitlines():
            if not ln.strip():
                continue
            parts = ln.split("\t", 1)
            if len(parts) < 2:
                continue
            name, content = parts[0].strip(), parts[1].strip()
            if not name or not content:
                continue
            if name in by_name:
                if req.mode == "overwrite":
                    by_name[name]["content"] = content
                    if req.kind == "batch_template" and req.category:
                        by_name[name]["category"] = req.category
                    updated += 1
                continue
            item: dict[str, Any] = {
                "id": f"{req.kind}_{uuid.uuid4().hex[:8]}",
                "name": name,
                "content": content,
                "color": "",
            }
            if req.kind == "batch_template":
                item["category"] = req.category
            lst.append(item)
            by_name[name] = item
            added += 1
        save_fn()
        return {"added": added, "updated": updated, **_presets_snapshot(ctx)}

    return {"ok": True, **(await asyncio.to_thread(_run))}


@router.get("/api/presets/export-json")
async def export_presets_json(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    return await asyncio.to_thread(lambda: (ctx.template_manager.load_all(), ctx.template_manager.export_all())[1])


@router.post("/api/presets/import-json")
async def import_presets_json(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效预设 JSON")
    await asyncio.to_thread(ctx.template_manager.import_all, body)
    return {"ok": True, **_presets_snapshot(ctx)}


# ── 3. AI Engine Probe / Models / Register MCP / Skills ───────────────────────

def _run_agy_cmd(args: list[str], timeout: int = 15) -> tuple[bool, str]:
    try:
        r = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_SUBPROCESS_FLAGS,
        )
        out = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
        return r.returncode == 0, out
    except Exception as exc:
        return False, str(exc)


@router.post("/api/system/agy/probe")
async def probe_agy(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    cfg = load_agy_config(ctx.data_dir)
    agy_bin = resolve_agy_binary(cfg.get("agy_cli_path") or "") or ""
    if not agy_bin:
        return {"ok": False, "installed": False, "binary": "", "version": "", "mcp_registered": False, "error": "未找到 agy CLI"}

    ok_v, out_v = await asyncio.to_thread(_run_agy_cmd, [agy_bin, "--version"], 10)
    ok_m, out_m = await asyncio.to_thread(_run_agy_cmd, [agy_bin, "mcp", "list"], 10)
    mcp_ok = ok_m and ("flowcue" in out_m.lower())
    return {
        "ok": True,
        "installed": True,
        "binary": agy_bin,
        "version": (out_v.splitlines()[0] if ok_v and out_v else "未知版本"),
        "mcp_registered": mcp_ok,
        "mcp_output": out_m[:500],
    }


@router.post("/api/system/agy/models")
async def list_agy_models(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    cfg = load_agy_config(ctx.data_dir)
    agy_bin = resolve_agy_binary(cfg.get("agy_cli_path") or "") or ""
    if not agy_bin:
        return {"ok": False, "models": [], "error": "未找到 agy CLI"}
    ok, out = await asyncio.to_thread(_run_agy_cmd, [agy_bin, "models"], 15)
    models = []
    if ok and out:
        for ln in out.splitlines():
            s = ln.strip().lstrip("-*• ")
            if s and not s.lower().startswith(("available", "usage", "models:")):
                models.append(s.split()[0])
    return {"ok": ok, "models": models, "raw": out[:1000]}


@router.post("/api/system/agy/register-mcp")
async def register_agy_mcp(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    cfg = load_agy_config(ctx.data_dir)
    agy_bin = resolve_agy_binary(cfg.get("agy_cli_path") or "") or ""
    if not agy_bin:
        raise HTTPException(status_code=400, detail="未找到 agy CLI")
    local_app = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    mcp_exe = local_app / "Programs" / "FlowCue" / "FlowCue-MCP.exe"
    if mcp_exe.is_file():
        cmd = [agy_bin, "mcp", "add", "flowcue", str(mcp_exe)]
    else:
        script = Path(__file__).resolve().parent.parent.parent / "services" / "mcp_server.py"
        cmd = [agy_bin, "mcp", "add", "flowcue", sys.executable, str(script)]
    ok, out = await asyncio.to_thread(_run_agy_cmd, cmd, 15)
    return {"ok": ok, "output": out[:800]}


class SkillsDirReq(BaseModel):
    skills_dir: str


class SkillImportReq(BaseModel):
    source_path: str
    mode: str = "link"  # "link" | "import" | "remove_external"


class StageSkillsReq(BaseModel):
    stage: str
    skills: list[str] | None = None
    reset_default: bool = False
    reset_all: bool = False


@router.get("/api/system/agy/skills")
async def get_agy_skills(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _build():
        cfg = load_agy_config(ctx.data_dir)
        skills_dir = str(resolve_skills_dir(cfg))
        avail = discover_available_skills(cfg)
        stages = []
        for st in STAGE_ORDER:
            meta = STAGE_META.get(st, {})
            stages.append({
                "stage": st,
                "label": get_stage_label(st),
                "scope": str(meta.get("scope") or "general"),
                "skills": list((cfg.get("stage_skills") or {}).get(st) or get_default_stage_skills(st)),
                "defaults": list(get_default_stage_skills(st)),
            })
        return {
            "skills_dir": skills_dir,
            "available_skills": avail,
            "stages": stages,
            "external_skills": list(cfg.get("external_skills") or []),
        }

    return await asyncio.to_thread(_build)


@router.put("/api/system/agy/skills-dir")
async def set_agy_skills_dir(req: SkillsDirReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    p = req.skills_dir.strip()
    if p and not os.path.isdir(p):
        raise HTTPException(status_code=400, detail="目录不存在")
    saved = ctx.agy_runner.update_config({"skills_dir": p})
    ctx.sync_authorized_roots()
    return {"ok": True, "skills_dir": str(resolve_skills_dir(saved))}


@router.post("/api/system/agy/skills/import")
async def import_or_link_skill(req: SkillImportReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    cfg = load_agy_config(ctx.data_dir)
    src = req.source_path.strip()
    if not src:
        raise HTTPException(status_code=400, detail="路径不能为空")
    if req.mode == "remove_external":
        canon = canonicalize_external_skill_path(src)
        ext = [e for e in (cfg.get("external_skills") or []) if canonicalize_external_skill_path(e) != canon]
        ctx.agy_runner.update_config({"external_skills": ext})
        return {"ok": True, "external_skills": ext}
    if req.mode == "import":
        res = await asyncio.to_thread(import_skill_into_skills_dir, src, cfg)
        return {"ok": bool(res.get("ok")), "result": res}
    canon = canonicalize_external_skill_path(src)
    ext = list(cfg.get("external_skills") or [])
    if canon and canon not in ext:
        ext.append(canon)
        ctx.agy_runner.update_config({"external_skills": ext})
    return {"ok": True, "external_skills": ext}


@router.put("/api/system/agy/stage-skills")
async def save_stage_skills(req: StageSkillsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    cfg = load_agy_config(ctx.data_dir)
    stage_skills = dict(cfg.get("stage_skills") or {})
    if req.reset_all:
        stage_skills = {st: list(get_default_stage_skills(st)) for st in STAGE_ORDER}
    elif req.reset_default:
        stage_skills[req.stage] = list(get_default_stage_skills(req.stage))
    elif req.skills is not None:
        stage_skills[req.stage] = [str(s).strip() for s in req.skills if str(s).strip()]
    ctx.agy_runner.update_config({"stage_skills": stage_skills})
    return {"ok": True, "stage_skills": stage_skills}


# ── 4. MCP Config Info & Self-Test ────────────────────────────────────────────

@router.get("/api/system/mcp/info")
async def get_mcp_info(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    bridge_st = ctx.mcp_bridge.get_status() if hasattr(ctx, "mcp_bridge") else {"online": False, "port": 0}
    local_app = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    mcp_exe = local_app / "Programs" / "FlowCue" / "FlowCue-MCP.exe"
    if mcp_exe.is_file():
        cmd_str = str(mcp_exe)
        args_list: list[str] = []
    else:
        cmd_str = sys.executable
        args_list = [str(Path(__file__).resolve().parent.parent.parent / "services" / "mcp_server.py")]

    json_cfg = {
        "mcpServers": {
            "flowcue": {
                "command": cmd_str,
                "args": args_list,
            }
        }
    }
    codex_cmd = f'codex mcp add flowcue -- "{cmd_str}"' + (f' "{args_list[0]}"' if args_list else "")
    tools = []
    try:
        from services.mcp_server import get_mcp_tools_schema
        raw_tools = get_mcp_tools_schema() or []
        tools = [{"name": t.get("name", ""), "description": str(t.get("description") or "")[:160]} for t in raw_tools if isinstance(t, dict)]
    except Exception:
        pass
    return {
        "ok": True,
        "bridge": bridge_st,
        "command": cmd_str,
        "args": args_list,
        "mcp_json": json.dumps(json_cfg, ensure_ascii=False, indent=2),
        "codex_cmd": codex_cmd,
        "tools": tools,
        "tool_count": len(tools),
    }


@router.post("/api/system/mcp/self-test")
async def mcp_self_test(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _test():
        from services.mcp_core import FlowCueMCPCore
        core = FlowCueMCPCore(ctx.data_dir, notify_ui=False)
        return core.get_status()

    try:
        res = await asyncio.to_thread(_test)
        return {"ok": True, "status": res}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ── 5. Custom Flow Voices ─────────────────────────────────────────────────────

class VoiceSaveReq(BaseModel):
    name: str
    style: str = ""
    desc: str = ""


@router.get("/api/system/voices")
async def list_voices(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ctx.config_manager.load()
    voices = ctx.config_manager.get_flow_voices()
    return {"ok": True, "voices": voices}


@router.post("/api/system/voices")
async def add_voice(req: VoiceSaveReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="语音名称不能为空")
    ctx.config_manager.load()
    added = ctx.config_manager.add_custom_flow_voice(req.name.strip(), style=req.style.strip(), desc=req.desc.strip(), save=True)
    return {"ok": bool(added), "voice": added, "voices": ctx.config_manager.get_flow_voices()}


@router.delete("/api/system/voices/{name}")
async def delete_voice(name: str, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ctx.config_manager.load()
    ok = ctx.config_manager.remove_custom_flow_voice(name, save=True)
    return {"ok": bool(ok), "voices": ctx.config_manager.get_flow_voices()}


# ── 6. Update Check, Extension Sync & Runtime Status ──────────────────────────

@router.get("/api/system/update/check")
async def check_for_updates(request: Request) -> dict[str, Any]:
    def _parse(v: str) -> tuple[int, ...]:
        nums = re.findall(r"\d+", str(v or ""))
        t = tuple(int(n) for n in nums[:4])
        return t + (0,) * (3 - len(t)) if len(t) < 3 else t

    def _check():
        import requests
        url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
        try:
            r = requests.get(url, timeout=10, headers={"Accept": "application/vnd.github+json"})
            if r.status_code != 200:
                return {"ok": False, "error": f"GitHub API 返回 HTTP {r.status_code}", "current_version": LEGACY_VERSION}
            data = r.json()
            tag = str(data.get("tag_name") or "").strip()
            has_update = _parse(tag) > _parse(LEGACY_VERSION)
            assets = data.get("assets") or []
            setup_url = ""
            ext_url = ""
            for a in assets:
                name = str(a.get("name") or "")
                if re.match(r"^FlowCue-Setup-.*\.exe$", name, re.I):
                    setup_url = str(a.get("browser_download_url") or "")
                elif re.match(r"^FlowCue-Extension.*\.(7z|zip)$", name, re.I):
                    ext_url = str(a.get("browser_download_url") or "")
            return {
                "ok": True,
                "current_version": LEGACY_VERSION,
                "latest_version": tag,
                "has_update": has_update,
                "notes": str(data.get("body") or "")[:3000],
                "page_url": str(data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases/latest"),
                "setup_url": setup_url,
                "ext_url": ext_url,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc), "current_version": LEGACY_VERSION}

    return await asyncio.to_thread(_check)


@router.post("/api/system/update/sync-extension")
async def sync_extension_now(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    target_dir = str((body or {}).get("target_dir") or "").strip()
    if target_dir:
        ok_t, t_resolved, err_t = ctx.path_guard.validate_safe_external_path(target_dir)
        if not ok_t or t_resolved is None:
            raise HTTPException(status_code=403, detail=err_t or "无效的目标插件目录")
        if t_resolved.exists():
            if not t_resolved.is_dir():
                raise HTTPException(status_code=400, detail="目标路径不是文件夹")
            entries = list(t_resolved.iterdir())
            if entries and not (t_resolved / "manifest.json").is_file():
                raise HTTPException(status_code=403, detail="安全拦截：目标目录非空且不包含 manifest.json")
        target_dir = str(t_resolved)

    def _sync():
        bundled = extension_sync.get_bundled_extension_dir()
        bundled_ver = extension_sync.read_extension_version(bundled) if bundled else ""
        if target_dir:
            res = extension_sync.sync_extension_files(bundled, target_dir)
            return {"ok": True, "bundled_dir": str(bundled), "bundled_version": bundled_ver, "synced": [res]}
        dirs = extension_sync.discover_local_extension_dirs(ctx.data_dir)
        synced = extension_sync.auto_sync_local_extension_dirs(ctx.data_dir)
        return {
            "ok": True,
            "bundled_dir": str(bundled) if bundled else "",
            "bundled_version": bundled_ver,
            "discovered_dirs": [str(d) for d in dirs],
            "synced": synced,
        }

    return await asyncio.to_thread(_sync)


@router.get("/api/system/runtime/status")
async def runtime_status(request: Request) -> dict[str, Any]:
    local_app = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    ffmpeg = FFmpegHelper.get_ffmpeg_path() or ""
    ffprobe = FFmpegHelper.get_ffprobe_path() or ""
    vk_candidates = [
        local_app / "FlowCue" / "runtime" / "videokit",
        local_app / "FlowCue" / "runtime" / "FlowCue-VideoKit-Runtime-win64",
        local_app / "FlowCue" / "videokit",
    ]
    vk_dir = next((str(c) for c in vk_candidates if (c / "src" / "index.html").is_file()), "")
    bundled_ext = extension_sync.get_bundled_extension_dir()
    return {
        "ok": True,
        "ffmpeg_path": ffmpeg,
        "ffmpeg_ready": bool(ffmpeg and os.path.isfile(ffmpeg)),
        "ffprobe_path": ffprobe,
        "ffprobe_ready": bool(ffprobe and os.path.isfile(ffprobe)),
        "videokit_dir": vk_dir,
        "videokit_ready": bool(vk_dir),
        "bundled_extension_dir": str(bundled_ext) if bundled_ext else "",
        "bundled_extension_version": extension_sync.read_extension_version(bundled_ext) if bundled_ext else "",
    }


@router.get("/api/system/agy/install-info")
async def agy_install_info(request: Request) -> dict[str, Any]:
    import shutil as _shutil
    agy_path = _shutil.which("agy") or ""
    return {
        "ok": True,
        "installed": bool(agy_path),
        "agy_path": agy_path,
        "install_cmd": "npm install -g @google/antigravity-cli",
        "login_cmd": "agy login",
    }
