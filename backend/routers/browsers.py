# -*- coding: utf-8 -*-
"""
FastAPI Router for 🌐 浏览器管理 (Browser Manager) in FlowCue v3.0.
100% backed by `models/browser_manager_model.py` + `backend/headless_browser_ops.py` + `AsyncPluginGateway`.
Supports Flow, Vids (remembered URL + normal/Pro monthly tiers), GPT, Muse, Dola, PixVerse, RunningHub, Custom URL.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from backend.headless_browser_ops import (
    close_profile_os_sync,
    focus_client_window_sync,
    launch_profiles_batch,
    validate_browser_exe_path,
)
from models.browser_manager_model import (
    DEFAULT_DOLA_URL,
    DEFAULT_FLOW_URL,
    DEFAULT_GPT_URL,
    DEFAULT_MUSE_URL,
    DEFAULT_PIXVERSE_URL,
    DEFAULT_RUNNINGHUB_URL,
    DEFAULT_VIDS_URL,
    ensure_flow_url_zh_cn,
    natural_profile_sort_key,
)

router = APIRouter(prefix="/api/browsers", tags=["browsers"])


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


def _serialize_overview(ctx: CoreContext) -> dict[str, Any]:
    bm = ctx.bm_model
    online_all = ctx.gateway.get_online_clients()
    now_ts = time.time()

    # Map matched profile_id -> list of online client snapshots
    online_by_pid: dict[str, list[dict[str, Any]]] = {}
    for c in online_all:
        prof = bm.match_client_to_profile(c)
        if prof and prof.get("id"):
            online_by_pid.setdefault(str(prof["id"]), []).append(c)

    profiles_out: list[dict[str, Any]] = []
    for p in list(bm.profiles or []):
        pid = str(p.get("id") or "")
        live_list = online_by_pid.get(pid, [])
        vids_st, vids_rem_sec, vids_reason, vids_limit = bm.get_vids_status(p, now_ts=now_ts)
        row = dict(p)
        if row.get("flow_points") is None and row.get("flow_points_last") is not None:
            row["flow_points"] = row.get("flow_points_last")
        row["groups"] = bm.get_profile_groups(p)
        row["online_clients"] = [
            {
                "client_id": c.get("client_id"),
                "platform": c.get("platform"),
                "status": c.get("status"),
                "remaining_points": c.get("remaining_points"),
                "points_known": c.get("points_known"),
                "email": c.get("email"),
                "url": c.get("url"),
            }
            for c in live_list
        ]
        row["is_online"] = len(live_list) > 0
        row["vids_status"] = vids_st
        row["vids_remaining_sec"] = vids_rem_sec
        row["vids_cooldown_short"] = bm.format_vids_cooldown_short(vids_rem_sec) if vids_rem_sec > 0 else ""
        row["vids_limit"] = vids_limit
        row["vids_is_pro"] = bm.is_vids_pro(p)
        row["quota_summary"] = bm.get_today_quota_summary(p)
        row["leased_by"] = ctx.browser_leases.get_owner(pid) if (hasattr(ctx, "browser_leases") and pid) else ""
        profiles_out.append(row)

    profiles_out.sort(key=lambda x: natural_profile_sort_key(x.get("display_name") or x.get("profile_dir") or ""))

    groups_info = [
        {"name": g, "color": bm.get_group_color(g)}
        for g in list(bm.groups or [])
    ]
    normal_lim, pro_lim = bm.get_vids_monthly_limits()

    return {
        "profiles": profiles_out,
        "total_profiles": len(profiles_out),
        "online_profiles": sum(1 for p in profiles_out if p["is_online"]),
        "groups": groups_info,
        "vids_limits": {"normal": normal_lim, "pro": pro_lim},
        "custom_entries": bm.get_custom_entries(),
        "installations": list(getattr(bm, "installations", None) or []),
        "default_urls": {
            "flow": DEFAULT_FLOW_URL,
            "vids": DEFAULT_VIDS_URL,
            "gpt": DEFAULT_GPT_URL,
            "muse": DEFAULT_MUSE_URL,
            "dola": DEFAULT_DOLA_URL,
            "pixverse": DEFAULT_PIXVERSE_URL,
            "runninghub": DEFAULT_RUNNINGHUB_URL,
        },
        "gateway": ctx.gateway.get_status_dict(),
    }


class GroupCreateReq(BaseModel):
    name: str
    color: str = ""


class GroupRenameReq(BaseModel):
    old_name: str
    new_name: str


class GroupDeleteReq(BaseModel):
    name: str


class ProfileGroupsReq(BaseModel):
    profile_ids: list[str] = Field(default_factory=list)
    group_name: str
    action: str = "add"  # "add" | "remove" | "toggle"


class VidsTierReq(BaseModel):
    profile_ids: list[str] = Field(default_factory=list)
    tier: str = "normal"  # "normal" | "pro"


class VidsLimitsReq(BaseModel):
    normal_limit: int = 25
    pro_limit: int = 150


class ClearCooldownReq(BaseModel):
    profile_ids: list[str] = Field(default_factory=list)
    platform: str = "all"  # "all" | "vids" | "gpt" | "muse" | "dola"


class ResetUrlsReq(BaseModel):
    profile_ids: list[str] = Field(default_factory=list)
    reset_flow: bool = True
    reset_vids: bool = True
    reset_rh: bool = True
    reset_gpt: bool = True


class DeleteProfilesReq(BaseModel):
    profile_ids: list[str] = Field(default_factory=list)


class LaunchBrowsersReq(BaseModel):
    profile_ids: list[str] = Field(default_factory=list)
    target: str = "flow"  # flow | vids | gpt | muse | dola | pixverse | runninghub | custom
    custom_url: str = ""
    stagger_sec: float = 0.6


class CloseBrowsersReq(BaseModel):
    profile_ids: list[str] = Field(default_factory=list)


class LocateClientReq(BaseModel):
    client_id: str
    seconds: int = 8


@router.get("/overview")
async def get_overview(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    return await asyncio.to_thread(_serialize_overview, ctx)


@router.post("/refresh")
async def refresh_browsers(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    await asyncio.to_thread(ctx.bm_model.load)
    return await asyncio.to_thread(_serialize_overview, ctx)


@router.post("/scan")
async def scan_standard(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    inst_added, prof_added, prof_updated = await asyncio.to_thread(ctx.bm_model.scan_standard_browsers)
    ov = await asyncio.to_thread(_serialize_overview, ctx)
    return {
        "ok": True,
        "installations_added": inst_added,
        "profiles_added": prof_added,
        "profiles_updated": prof_updated,
        "overview": ov,
    }


@router.post("/groups/create")
async def create_group(req: GroupCreateReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok = await asyncio.to_thread(ctx.bm_model.add_group, req.name.strip(), req.color.strip())
    return {"ok": ok, "overview": await asyncio.to_thread(_serialize_overview, ctx)}


@router.post("/groups/rename")
async def rename_group(req: GroupRenameReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok = await asyncio.to_thread(ctx.bm_model.rename_group, req.old_name.strip(), req.new_name.strip())
    return {"ok": ok, "overview": await asyncio.to_thread(_serialize_overview, ctx)}


@router.post("/groups/delete")
async def delete_group(req: GroupDeleteReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok = await asyncio.to_thread(ctx.bm_model.remove_group, req.name.strip())
    return {"ok": ok, "overview": await asyncio.to_thread(_serialize_overview, ctx)}


@router.post("/profiles/groups")
async def mutate_profile_groups(req: ProfileGroupsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    act = (req.action or "add").lower()
    if act == "remove":
        cnt = await asyncio.to_thread(ctx.bm_model.remove_group_from_profiles, req.profile_ids, req.group_name)
    elif act == "toggle":
        _, cnt = await asyncio.to_thread(ctx.bm_model.toggle_group_on_profiles, req.profile_ids, req.group_name)
    else:
        cnt = await asyncio.to_thread(ctx.bm_model.add_group_to_profiles, req.profile_ids, req.group_name)
    return {"ok": True, "affected": cnt, "overview": await asyncio.to_thread(_serialize_overview, ctx)}


@router.post("/profiles/vids-tier")
async def set_vids_tier(req: VidsTierReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    cnt = await asyncio.to_thread(ctx.bm_model.set_vids_tier, req.profile_ids, req.tier)
    return {"ok": True, "affected": cnt, "overview": await asyncio.to_thread(_serialize_overview, ctx)}


@router.put("/vids-limits")
async def set_vids_limits(req: VidsLimitsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    norm, pro = await asyncio.to_thread(ctx.bm_model.set_vids_monthly_limits, req.normal_limit, req.pro_limit)
    return {"ok": True, "normal": norm, "pro": pro}


@router.post("/profiles/clear-cooldown")
async def clear_cooldown(req: ClearCooldownReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    pids = req.profile_ids or None
    plat = (req.platform or "all").lower()
    cleared = 0
    if plat in ("all", "vids"):
        cleared += await asyncio.to_thread(ctx.bm_model.clear_vids_monthly_exhausted, pids)
    if plat in ("all", "gpt"):
        cleared += await asyncio.to_thread(ctx.bm_model.clear_gpt_cooldown_only, pids)
        cleared += await asyncio.to_thread(ctx.bm_model.clear_today_daily_records, pids, platform="gpt")
        cleared += await asyncio.to_thread(ctx.gpt_model.clear_today_anomalies)
    if plat in ("all", "muse"):
        cleared += await asyncio.to_thread(ctx.bm_model.clear_muse_cooldown, pids)
        for c in ctx.gateway.get_online_clients(platform="muse"):
            cid = str(c.get("client_id") or "")
            if cid:
                await ctx.gateway.send_rpc_action_async(cid, "clear_muse_cooldown", {})
    if plat in ("all", "dola"):
        cleared += await asyncio.to_thread(ctx.bm_model.clear_dola_cooldown, pids)
    return {"ok": True, "cleared": cleared, "overview": await asyncio.to_thread(_serialize_overview, ctx)}


class GroupColorReq(BaseModel):
    name: str
    color: str


class AddInstallationReq(BaseModel):
    name: str = ""
    exe_path: str
    user_data_dir: str = ""
    browser_kind: str = ""
    profile_dir: str = ""
    display_name: str = ""
    group: str = "默认分组"


class ImportShortcutsReq(BaseModel):
    paths: list[str] = Field(default_factory=list)
    group: str = "默认分组"


class RememberOnlineReq(BaseModel):
    client_ids: list[str] = Field(default_factory=list)


class BatchUrlsReq(BaseModel):
    profile_ids: list[str] = Field(default_factory=list)
    urls: dict[str, str] = Field(default_factory=dict)


class CustomEntryReq(BaseModel):
    name: str
    url: str


class LaunchVidsBatchReq(BaseModel):
    group: str = ""
    count: int = 5
    stagger_sec: float = 0.6
    skip_exhausted: bool = True


@router.post("/groups/color")
async def set_group_color(req: GroupColorReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    await asyncio.to_thread(ctx.bm_model.set_group_color, req.name.strip(), req.color.strip())
    return {"ok": True, "overview": await asyncio.to_thread(_serialize_overview, ctx)}


@router.post("/installations/add")
async def add_installation_or_profile(req: AddInstallationReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    try:
        safe_exe = validate_browser_exe_path(req.exe_path, require_exists=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    def _run():
        inst = ctx.bm_model.register_installation(
            req.name.strip() or "自定义浏览器",
            safe_exe,
            req.user_data_dir.strip(),
            req.browser_kind.strip(),
        )
        added = 0
        if req.profile_dir.strip():
            ctx.bm_model.add_profile({
                "installation_id": inst["id"],
                "exe_path": safe_exe,
                "user_data_dir": req.user_data_dir.strip(),
                "profile_dir": req.profile_dir.strip(),
                "display_name": req.display_name.strip() or req.profile_dir.strip(),
                "browser_kind": req.browser_kind.strip() or inst.get("browser_kind") or "chrome",
                "group": req.group or "默认分组",
            })
            added = 1
        elif req.user_data_dir.strip():
            added, _upd = ctx.bm_model.scan_user_data_profiles(inst, group=req.group or "默认分组")
        return inst, added

    inst, added = await asyncio.to_thread(_run)
    return {"ok": True, "installation": inst, "added": added, "overview": await asyncio.to_thread(_serialize_overview, ctx)}


@router.post("/import-shortcuts")
async def import_shortcuts(req: ImportShortcutsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    imported, skipped = await asyncio.to_thread(ctx.bm_model.import_shortcut_files, req.paths, group=req.group or "默认分组")
    return {"ok": True, "imported": imported, "skipped": skipped, "overview": await asyncio.to_thread(_serialize_overview, ctx)}


@router.post("/remember-online")
async def remember_online_urls(req: RememberOnlineReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    wanted = set(req.client_ids or [])
    clients = ctx.gateway.get_online_clients()
    updated = 0
    for c in clients:
        cid = str(c.get("client_id") or "")
        if wanted and cid not in wanted:
            continue
        url = str(c.get("url") or "").strip()
        if not url:
            continue
        c_copy = dict(c)
        if str(c.get("platform") or "").lower() == "flow":
            c_copy["url"] = ensure_flow_url_zh_cn(url)
        if await asyncio.to_thread(ctx.bm_model.remember_client_url, c_copy, force=True):
            updated += 1
    return {"ok": True, "updated": updated, "overview": await asyncio.to_thread(_serialize_overview, ctx)}


@router.post("/batch-urls")
async def batch_update_urls(req: BatchUrlsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    allowed_keys = {"flow_url", "vids_url", "gpt_url", "muse_url", "dola_url", "pixverse_url", "runninghub_url", "colab_url"}
    clean_urls: dict[str, str] = {}
    for k, v in (req.urls or {}).items():
        if k in allowed_keys and str(v or "").strip():
            clean_urls[k] = ensure_flow_url_zh_cn(str(v).strip()) if k == "flow_url" else str(v).strip()
    if not clean_urls:
        return {"ok": True, "affected": 0, "overview": await asyncio.to_thread(_serialize_overview, ctx)}
    affected = 0
    for pid in req.profile_ids or []:
        if await asyncio.to_thread(ctx.bm_model.update_profile_fields, pid, **clean_urls):
            affected += 1
    return {"ok": True, "affected": affected, "overview": await asyncio.to_thread(_serialize_overview, ctx)}


@router.get("/custom-entries")
async def get_custom_entries(request: Request) -> dict[str, Any]:
    return {"ok": True, "entries": await asyncio.to_thread(_ctx(request).bm_model.get_custom_entries)}


@router.post("/custom-entries")
async def add_custom_entry(req: CustomEntryReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    entry = await asyncio.to_thread(ctx.bm_model.add_custom_entry, req.name.strip(), req.url.strip())
    return {"ok": True, "entry": entry, "entries": ctx.bm_model.get_custom_entries()}


@router.delete("/custom-entries/{entry_id}")
async def delete_custom_entry(entry_id: str, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok = await asyncio.to_thread(ctx.bm_model.remove_custom_entry, entry_id)
    return {"ok": bool(ok), "entries": ctx.bm_model.get_custom_entries()}


@router.post("/launch-vids-batch")
async def launch_vids_batch(req: LaunchVidsBatchReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    cands: list[dict[str, Any]] = []
    for p in list(ctx.bm_model.profiles or []):
        if req.group and req.group not in ("全部", "__ALL__") and req.group not in ctx.bm_model.get_profile_groups(p):
            continue
        if req.skip_exhausted:
            st, _r, _rs, _l = ctx.bm_model.get_vids_status(p)
            if st == "exhausted":
                continue
        cands.append(p)
    targets = cands[: max(1, min(30, int(req.count or 5)))]
    if not targets:
        return {"ok": False, "launched": 0, "error": "没有符合条件的可用 Vids 分身"}
    res = await launch_profiles_batch(targets, target="vids", stagger_sec=req.stagger_sec)
    return {"ok": True, **res}


@router.post("/profiles/reset-urls")
async def reset_urls(req: ResetUrlsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    cnt = await asyncio.to_thread(
        ctx.bm_model.reset_profile_urls,
        req.profile_ids,
        reset_flow=req.reset_flow,
        reset_vids=req.reset_vids,
        reset_rh=req.reset_rh,
        reset_gpt=req.reset_gpt,
    )
    return {"ok": True, "affected": cnt, "overview": await asyncio.to_thread(_serialize_overview, ctx)}


@router.post("/profiles/delete")
async def delete_profiles(req: DeleteProfilesReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    cnt = await asyncio.to_thread(ctx.bm_model.remove_profiles, req.profile_ids)
    return {"ok": True, "removed": cnt, "overview": await asyncio.to_thread(_serialize_overview, ctx)}


@router.put("/profiles/{profile_id}")
async def update_profile(profile_id: str, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效请求")
    allowed = {
        "display_name", "email", "notes", "flow_url", "vids_url", "gpt_url",
        "muse_url", "dola_url", "pixverse_url", "runninghub_url", "colab_url", "vids_tier",
    }
    fields = {k: v for k, v in body.items() if k in allowed}
    updated = await asyncio.to_thread(ctx.bm_model.update_profile_fields, profile_id, **fields)
    if updated is None:
        raise HTTPException(status_code=404, detail="未找到目标浏览器分身")
    return {"ok": True, "profile": updated}


@router.post("/launch")
async def launch_browsers(req: LaunchBrowsersReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    pid_set = set(req.profile_ids or [])
    targets = [p for p in (ctx.bm_model.profiles or []) if str(p.get("id") or "") in pid_set]
    if not targets:
        raise HTTPException(status_code=400, detail="请先勾选至少一个浏览器分身")
    res = await launch_profiles_batch(targets, target=req.target, custom_url=req.custom_url, stagger_sec=req.stagger_sec)
    return {"ok": True, **res}


@router.post("/close")
async def close_browsers(req: CloseBrowsersReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    pid_set = set(req.profile_ids or [])
    targets = [p for p in (ctx.bm_model.profiles or []) if str(p.get("id") or "") in pid_set]
    online_all = ctx.gateway.get_online_clients()
    closed = 0
    for prof in targets:
        matched_clients = [c for c in online_all if (ctx.bm_model.match_client_to_profile(c) or {}).get("id") == prof.get("id")]
        sent_rpc = False
        for c in matched_clients:
            cid = str(c.get("client_id") or "")
            if cid:
                await ctx.gateway.send_rpc_action_async(cid, "close_browser", {"token": ""})
                sent_rpc = True
        ok_os, _ = await asyncio.to_thread(close_profile_os_sync, prof, matched_clients[0] if matched_clients else None)
        if sent_rpc or ok_os:
            closed += 1
    return {"ok": True, "closed": closed}


@router.post("/locate")
async def locate_client(req: LocateClientReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    info = ctx.gateway.get_client(req.client_id)
    if not info:
        raise HTTPException(status_code=404, detail="该浏览器未在线连接")
    await ctx.gateway.send_rpc_action_async(req.client_id, "locate_browser", {"seconds": req.seconds})
    await asyncio.to_thread(focus_client_window_sync, info, True)
    return {"ok": True}
