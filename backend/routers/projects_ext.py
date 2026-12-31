# -*- coding: utf-8 -*-
"""
Extended Project Management & Preset Groups APIs for FlowCue v3.0 (Milestone 2 Part A):
  - Multi-workspace CRUD (add / rename / delete / select)
  - Disk check-states persistence (`project_check_states.json` compatible with Classic)
  - Rename project (syncs disk folder name + `project_id`)
  - Video integrity check reports (single & batch + custom search dir)
  - Segment resegment (preserves bindings), insert-sub-segment (`11-前`/`11-后`), reset-segments
  - Batch JSON export (0/1 knapsack + image paths + Vids full JSON + end-frame list + TSV) & report import
  - HTML/quoted-multiline TSV import preview & single-task segment table import
  - Preset groups CRUD & bulk preset/group (`round_robin`/`block`) application
"""
from __future__ import annotations

import asyncio
import csv
from html.parser import HTMLParser
import io
import json
import os
from pathlib import Path
import re
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend.context import CoreContext
from models.config_manager import ConfigManager
from models.project_model import IMAGE_EXTENSIONS, ProjectModel
from models.storage_manager import StorageManager
from services.batch_planner import collect_workspace_all_tasks_json, compute_project_batches
from services.reels_card_helper import extract_title_spoken_text, resolve_phone_card_file
from services.text_processor import TextProcessor
from services.video_checker import VideoChecker

router = APIRouter()


def _ctx(request: Request) -> CoreContext:
    return request.app.state.ctx


# ── HTML Table + Quoted Multiline TSV Parser ──────────────────────────────────

class _HtmlTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[dict[str, str]]] = []
        self._in_tr = False
        self._in_cell = False
        self._cur_row: list[dict[str, str]] = []
        self._cur_text: list[str] = []
        self._cur_hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._in_tr = True
            self._cur_row = []
        elif t in ("td", "th") and self._in_tr:
            self._in_cell = True
            self._cur_text = []
            self._cur_hrefs = []
        elif t == "br" and self._in_cell:
            self._cur_text.append("\n")
        elif t == "a" and self._in_cell:
            for k, v in attrs:
                if k.lower() == "href" and v:
                    self._cur_hrefs.append(v.strip())

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cur_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            self._in_cell = False
            txt = "".join(self._cur_text).strip()
            href = self._cur_hrefs[0] if self._cur_hrefs else ""
            self._cur_row.append({"text": txt, "href": href})
        elif t == "tr" and self._in_tr:
            self._in_tr = False
            if self._cur_row:
                self.rows.append(self._cur_row)


def parse_clipboard_grid(text: str = "", html: str = "") -> list[list[dict[str, str]]]:
    if html and "<table" in html.lower():
        p = _HtmlTableParser()
        p.feed(html)
        if p.rows:
            return p.rows
    if not text or not text.strip():
        return []
    reader = csv.reader(io.StringIO(text), delimiter="\t")
    rows: list[list[dict[str, str]]] = []
    for raw in reader:
        if any(c.strip() for c in raw):
            rows.append([{"text": c.strip(), "href": ""} for c in raw])
    return rows


# ── 1. Multi-Workspace Management ─────────────────────────────────────────────

class WorkspaceCreateReq(BaseModel):
    name: str
    base_path: str


class WorkspaceSelectReq(BaseModel):
    ws_id: str = ""
    base_path: str = ""


def _ensure_workspaces(cm: ConfigManager) -> list[dict[str, Any]]:
    cm.load()
    ws_list = list(getattr(cm, "project_workspaces", None) or [])
    if not ws_list:
        bp = str(getattr(cm, "base_path", "") or "").strip()
        ws_list = [{"id": "ws_default", "name": Path(bp).name if bp else "默认工作区", "base_path": bp}]
        cm.project_workspaces = ws_list
    return ws_list


def _has_path_conflict(ws_list: list[dict[str, Any]], candidate: str, ignore_id: str = "") -> bool:
    norm_c = os.path.normcase(os.path.abspath(candidate))
    for w in ws_list:
        if ignore_id and str(w.get("id") or "") == ignore_id:
            continue
        wbp = str(w.get("base_path") or w.get("path") or "").strip()
        if wbp and os.path.normcase(os.path.abspath(wbp)) == norm_c:
            return True
    return False


@router.post("/api/projects/workspaces/add")
async def add_workspace(req: WorkspaceCreateReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    bp = str(Path(req.base_path.strip()).resolve()) if req.base_path.strip() else ""
    if not bp or not os.path.isdir(bp):
        raise HTTPException(status_code=400, detail="工作区目录不存在")
    cm = ctx.config_manager
    ws_list = _ensure_workspaces(cm)
    if _has_path_conflict(ws_list, bp):
        raise HTTPException(status_code=409, detail="该目录已被其他工作区使用")
    ws_id = f"ws_{uuid.uuid4().hex[:8]}"
    entry = {"id": ws_id, "name": req.name.strip() or Path(bp).name, "base_path": bp}
    ws_list.append(entry)
    cm.project_workspaces = ws_list
    cm.active_workspace_id = ws_id
    cm.save()
    StorageManager(ctx.data_dir, persist_global=True).set_base_path(bp)
    ctx.path_guard.register_root(bp, persist=True, source="workspace")
    return {"ok": True, "workspace": entry, "workspaces": ws_list, "active_workspace_id": ws_id}


@router.put("/api/projects/workspaces/{ws_id}")
async def update_workspace(ws_id: str, req: WorkspaceCreateReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    cm = ctx.config_manager
    ws_list = _ensure_workspaces(cm)
    target = next((w for w in ws_list if str(w.get("id") or "") == ws_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="未找到指定工作区")
    if req.base_path.strip():
        bp = str(Path(req.base_path.strip()).resolve())
        if not os.path.isdir(bp):
            raise HTTPException(status_code=400, detail="工作区目录不存在")
        if _has_path_conflict(ws_list, bp, ignore_id=ws_id):
            raise HTTPException(status_code=409, detail="该目录已被其他工作区使用")
        target["base_path"] = bp
        ctx.path_guard.register_root(bp, persist=True, source="workspace")
    if req.name.strip():
        target["name"] = req.name.strip()
    cm.project_workspaces = ws_list
    cm.save()
    return {"ok": True, "workspace": target, "workspaces": ws_list}


@router.delete("/api/projects/workspaces/{ws_id}")
async def delete_workspace(ws_id: str, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    cm = ctx.config_manager
    ws_list = _ensure_workspaces(cm)
    if len(ws_list) <= 1:
        raise HTTPException(status_code=400, detail="至少需要保留 1 个工作区")
    nxt = [w for w in ws_list if str(w.get("id") or "") != ws_id]
    if len(nxt) == len(ws_list):
        raise HTTPException(status_code=404, detail="未找到指定工作区")
    cm.project_workspaces = nxt
    if str(getattr(cm, "active_workspace_id", "")) == ws_id:
        cm.active_workspace_id = str(nxt[0].get("id") or "")
        nbp = str(nxt[0].get("base_path") or "")
        if nbp and os.path.isdir(nbp):
            StorageManager(ctx.data_dir, persist_global=True).set_base_path(nbp)
    cm.save()
    return {"ok": True, "workspaces": nxt, "active_workspace_id": cm.active_workspace_id}


@router.post("/api/projects/workspaces/select")
async def select_workspace(req: WorkspaceSelectReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    cm = ctx.config_manager
    ws_list = _ensure_workspaces(cm)
    target = None
    if req.ws_id:
        target = next((w for w in ws_list if str(w.get("id") or "") == req.ws_id), None)
    if not target and req.base_path:
        norm = os.path.normcase(os.path.abspath(req.base_path.strip()))
        target = next((w for w in ws_list if w.get("base_path") and os.path.normcase(os.path.abspath(str(w["base_path"]))) == norm), None)
    bp = str((target or {}).get("base_path") or req.base_path or "").strip()
    if not bp or not os.path.isdir(bp):
        raise HTTPException(status_code=400, detail="无效的工作区目录")
    if target:
        cm.active_workspace_id = str(target.get("id") or "")
        cm.save()
    StorageManager(ctx.data_dir, persist_global=True).set_base_path(bp)
    ctx.path_guard.register_root(bp, persist=True, source="workspace")
    return {"ok": True, "base_path": bp, "active_workspace_id": getattr(cm, "active_workspace_id", "")}


# ── 2. Disk-Persisted Check States (`project_check_states.json`) ──────────────

class CheckStatesReq(BaseModel):
    base_path: str = ""
    checked_paths: list[str] = Field(default_factory=list)


def _check_states_file(ctx: CoreContext, base_path: str) -> Path:
    bp = base_path.strip() or ctx.resolve_active_workspace_base_path()
    if bp and os.path.isdir(bp):
        return Path(bp) / "project_check_states.json"
    return ctx.data_dir / "project_check_states.json"


@router.get("/api/projects/check-states")
async def get_check_states(request: Request, base_path: str = "") -> dict[str, Any]:
    ctx = _ctx(request)
    fp = _check_states_file(ctx, base_path)
    if not fp.is_file():
        return {"ok": True, "checked_paths": []}
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
        key = os.path.normcase(str(fp.parent.resolve()))
        if isinstance(data, dict):
            lst = data.get(key) or data.get("checked") or []
            return {"ok": True, "checked_paths": list(lst) if isinstance(lst, list) else []}
        if isinstance(data, list):
            return {"ok": True, "checked_paths": data}
    except Exception:
        pass
    return {"ok": True, "checked_paths": []}


@router.put("/api/projects/check-states")
async def save_check_states(req: CheckStatesReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    fp = _check_states_file(ctx, req.base_path)
    fp.parent.mkdir(parents=True, exist_ok=True)
    key = os.path.normcase(str(fp.parent.resolve()))
    data: dict[str, Any] = {}
    if fp.is_file():
        try:
            old = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(old, dict):
                data = old
        except Exception:
            pass
    data[key] = list(req.checked_paths or [])
    fp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "count": len(data[key])}


# ── 3. Rename Project (syncs folder & project_id) ─────────────────────────────

class RenameProjectReq(BaseModel):
    path: str
    index: int | None = None
    col1_name: str = ""
    col7_notes: str = ""


@router.post("/api/projects/rename")
async def rename_project(req: RenameProjectReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _rename():
        pm = ProjectModel(pdir)
        new_idx = int(req.index) if req.index is not None else int(pm.index or 1)
        new_c1 = (req.col1_name or pm.col1_name or pdir.name).strip()
        new_c7 = req.col7_notes if req.col7_notes is not None else (pm.col7_notes or "")
        safe_c1 = re.sub(r'[\\/:*?"<>|]+', "_", new_c1).strip(" .")
        safe_c7 = re.sub(r'[\\/:*?"<>|]+', "_", new_c7).strip(" .")
        parts = [f"{new_idx:02d}_{safe_c1}"]
        if safe_c7:
            parts.append(safe_c7)
        new_folder_name = "-".join(parts) + ("-flow" if pdir.name.lower().endswith("-flow") else "")
        target = pdir.parent / new_folder_name
        if os.path.normcase(str(target.resolve())) != os.path.normcase(str(pdir.resolve())):
            if target.exists():
                raise ValueError(f"目标文件夹已存在: {new_folder_name}")
            os.rename(pdir, target)
        else:
            target = pdir
        pm2 = ProjectModel(target)
        pm2.index = new_idx
        pm2.col1_name = new_c1
        pm2.col7_notes = new_c7
        pm2.project_id = target.name
        pm2.save()
        return str(target.resolve()), target.name

    try:
        new_path, new_id = await asyncio.to_thread(_rename)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    return {"ok": True, "old_path": req.path, "new_path": new_path, "project_id": new_id}


# ── 4. Video Integrity Check (Single & Batch + Custom Search Dir) ─────────────

class CheckVideosReq(BaseModel):
    project_paths: list[str] = Field(default_factory=list)
    custom_search_dir: str = ""


@router.post("/api/projects/check-videos")
async def check_videos(req: CheckVideosReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _run():
        bp = ctx.resolve_active_workspace_base_path()
        search_base = req.custom_search_dir.strip() if (req.custom_search_dir.strip() and os.path.isdir(req.custom_search_dir.strip())) else bp
        paths = req.project_paths
        if not paths:
            sm = StorageManager(ctx.data_dir, initial_base_path=bp or None, persist_global=False)
            paths = [p["path"] for p in sm.list_projects()]
        reports = []
        tot_ready = 0
        tot_pending = 0
        tot_missing = 0
        for raw_p in paths:
            ok_p, res, _ = ctx.path_guard.is_allowed_path(raw_p)
            if not ok_p or res is None or not res.is_dir():
                continue
            pm = ProjectModel(res)
            rep = VideoChecker.check_project_videos(pm, res, base_storage_path=search_base)
            reports.append(rep)
            if rep.get("missing_count", 0) == 0 and rep.get("total_segments", 0) > 0:
                tot_ready += 1
            tot_pending += int(rep.get("pending_count") or 0)
            tot_missing += int(rep.get("missing_count") or 0)
        return {
            "total_projects": len(reports),
            "ready_projects": tot_ready,
            "total_pending": tot_pending,
            "total_missing": tot_missing,
            "reports": reports,
        }

    return {"ok": True, **(await asyncio.to_thread(_run))}


# ── 5. Resegment, Insert Sub-Segment & Reset Segments ─────────────────────────

class ResegmentReq(BaseModel):
    path: str
    chinese_text: str | None = None
    spanish_text: str


class InsertSubSegReq(BaseModel):
    path: str
    anchor_index: int
    direction: str = "after"  # "before" | "after"
    text: str
    duration: int | None = None


class ResetSegmentsReq(BaseModel):
    path: str
    action: str  # "reset_to_unified" | "reset_uncompleted"


@router.post("/api/projects/resegment")
async def resegment_project(req: ResegmentReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _run():
        ctx.config_manager.load()
        pm = ProjectModel(pdir)
        old_segs = list(pm.spanish_segments or [])
        if req.chinese_text is not None:
            pm.chinese_text = req.chinese_text
        pm.spanish_text = req.spanish_text
        new_raw = ctx.config_manager.segment_foreign_oral_script(req.spanish_text or "")
        new_segs = []
        for idx, s in enumerate(new_raw):
            entry: dict[str, Any] = {
                "text": s["text"],
                "length": len(s["text"]),
                "duration": int(s.get("duration") or 6),
            }
            if idx < len(old_segs) and isinstance(old_segs[idx], dict):
                for keep in ("image_name", "end_image_name", "reference_images", "template_id", "motion_id", "mode", "mode_overridden", "resolution"):
                    if keep in old_segs[idx]:
                        entry[keep] = old_segs[idx][keep]
            new_segs.append(entry)
        pm.spanish_segments = new_segs
        pm.save()
        return len(new_segs)

    cnt = await asyncio.to_thread(_run)
    return {"ok": True, "segment_count": cnt}


@router.post("/api/projects/insert-sub-segment")
async def insert_sub_segment(req: InsertSubSegReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _run():
        ctx.config_manager.load()
        pm = ProjectModel(pdir)
        new_idx, new_seg = pm.insert_sub_segment(req.anchor_index, req.direction, req.text, config_manager=ctx.config_manager)
        if req.duration is not None and 3 <= int(req.duration) <= 15:
            new_seg["duration"] = int(req.duration)
        pm.save()
        return new_idx, new_seg

    try:
        new_idx, new_seg = await asyncio.to_thread(_run)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "index": new_idx, "segment": new_seg}


@router.post("/api/projects/reset-segments")
async def reset_segments(req: ResetSegmentsReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _run():
        pm = ProjectModel(pdir)
        for seg in pm.spanish_segments or []:
            if not isinstance(seg, dict):
                continue
            if req.action == "reset_to_unified":
                for k in ("template_id", "motion_id", "mode", "mode_overridden", "resolution"):
                    seg.pop(k, None)
            elif req.action == "reset_uncompleted":
                seg.pop("copied", None)
                seg.pop("verified_ok", None)
                seg.pop("status", None)
        pm.save()
        return len(pm.spanish_segments or [])

    cnt = await asyncio.to_thread(_run)
    return {"ok": True, "affected": cnt}


# ── 6. Batch Export JSON & Import Execution Report ────────────────────────────

class ExportBatchesReq(BaseModel):
    project_paths: list[str] = Field(default_factory=list)
    fallback_template_id: str = ""
    fallback_motion_id: str = ""


class ImportReportReq(BaseModel):
    path: str
    report_json: str


@router.post("/api/projects/export-batches")
async def export_batches(req: ExportBatchesReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)

    def _run():
        ctx.config_manager.load()
        ctx.template_manager.load_all()
        valid_items = []
        batches_out = []
        missing_tpl_projects = []
        tsv_lines = []
        end_frame_lines = []
        is_16_9 = str(getattr(ctx.config_manager, "default_aspect_ratio", "9:16")) == "16:9"

        for raw_p in req.project_paths or []:
            ok_p, res, _ = ctx.path_guard.is_allowed_path(raw_p)
            if not ok_p or res is None or not res.is_dir():
                continue
            pm = ProjectModel(res)
            valid_items.append((str(res), pm.project_id or res.name))
            if not (pm.selected_template_id or req.fallback_template_id):
                missing_tpl_projects.append(pm.project_id or res.name)
            b_res = compute_project_batches(
                pm,
                res,
                ctx.template_manager,
                ctx.config_manager,
                global_tpl_id=pm.selected_template_id or req.fallback_template_id,
                global_motion_id=pm.selected_motion_id or req.fallback_motion_id,
            )
            dl_dir = res / "downloads"
            for bi, batch in enumerate(b_res.get("batches") or [], start=1):
                img_names = [str(t.get("image_name") or "").strip() for t in batch if str(t.get("image_name") or "").strip()]
                img_cmd = (f'{dl_dir} ' + " ".join(f'"{n}"' for n in dict.fromkeys(img_names))) if img_names else ""
                clean_tasks = [{k: v for k, v in t.items() if not k.startswith("_")} for t in batch]
                batches_out.append({
                    "project_id": pm.project_id or res.name,
                    "batch_no": bi,
                    "task_count": len(clean_tasks),
                    "total_points": sum(int(t.get("points") or 0) for t in clean_tasks),
                    "tasks": clean_tasks,
                    "tasks_json": json.dumps(clean_tasks, ensure_ascii=False, indent=2),
                    "image_paths_str": img_cmd,
                })
                for t in clean_tasks:
                    end_frame_lines.append(str(t.get("end_image_name") or ""))
                    tsv_lines.append("\t".join([
                        str(t.get("segment_no") or ""),
                        str(t.get("text") or "").replace("\n", " "),
                        str(t.get("duration") or ""),
                        str(t.get("image_name") or ""),
                        str(t.get("prompt") or "").replace("\n", " "),
                    ]))

        all_vids = collect_workspace_all_tasks_json(
            valid_items,
            ctx.template_manager,
            ctx.config_manager,
            fallback_tpl_id=req.fallback_template_id,
            fallback_motion_id=req.fallback_motion_id,
        )
        return {
            "batches": batches_out,
            "vids_all_json": json.dumps(all_vids.get("tasks") or [], ensure_ascii=False, indent=2),
            "vids_task_count": len(all_vids.get("tasks") or []),
            "end_frame_column": "\n".join(end_frame_lines),
            "tsv_text": "\n".join(tsv_lines),
            "is_16_9": is_16_9,
            "missing_template_projects": missing_tpl_projects,
        }

    return {"ok": True, **(await asyncio.to_thread(_run))}


@router.post("/api/projects/import-report")
async def import_execution_report(req: ImportReportReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")
    try:
        rep = json.loads(req.report_json)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"报告 JSON 解析失败: {exc}")
    results = rep.get("results") if isinstance(rep, dict) else (rep if isinstance(rep, list) else [])
    ok_cnt = sum(1 for r in results if isinstance(r, dict) and str(r.get("status") or "").lower() in ("success", "done"))
    fail_cnt = sum(1 for r in results if isinstance(r, dict) and str(r.get("status") or "").lower() in ("failed", "error"))
    return {"ok": True, "total": len(results), "success_count": ok_cnt, "fail_count": fail_cnt}


# ── 7. HTML / Quoted Multiline Import Preview & Single-Task Segment Import ────

class ImportPreviewReq(BaseModel):
    text: str = ""
    html: str = ""


class TableSegImportReq(BaseModel):
    path: str
    text: str = ""
    html: str = ""
    skip_header: bool = True
    text_col: int = 0
    image_col: int = 1
    preview_only: bool = True


@router.post("/api/projects/import-preview")
async def import_preview(req: ImportPreviewReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ctx.config_manager.load()
    cols_cfg = list(getattr(ctx.config_manager, "import_columns", None) or ConfigManager.DEFAULT_IMPORT_COLUMNS)
    grid = parse_clipboard_grid(req.text, req.html)
    parsed_rows = []
    for row in grid:
        mapped: dict[str, str] = {}
        for i, col_type in enumerate(cols_cfg):
            if i >= len(row) or col_type == "empty":
                continue
            cell = row[i]
            val = (cell["href"] if col_type == "link" and cell["href"] else cell["text"]).strip()
            if not val:
                continue
            if col_type == "name" and mapped.get("name"):
                mapped["col7_notes"] = val
            else:
                mapped[col_type] = val
        parsed_rows.append(mapped)
    return {"ok": True, "columns": cols_cfg, "row_count": len(parsed_rows), "rows": parsed_rows}


@router.post("/api/projects/table-import-segments")
async def table_import_segments(req: TableSegImportReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _run():
        ctx.config_manager.load()
        grid = parse_clipboard_grid(req.text, req.html)
        if req.skip_header and grid:
            grid = grid[1:]
        dl_dir = pdir / "downloads"
        local_imgs = {f.name.lower(): f.name for f in dl_dir.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS} if dl_dir.is_dir() else {}
        segs = []
        preview = []
        for row in grid:
            raw_t = row[req.text_col]["text"] if req.text_col < len(row) else ""
            clean_t = TextProcessor.remove_punctuation(raw_t).strip()
            if not clean_t:
                continue
            raw_img = row[req.image_col]["text"].strip() if 0 <= req.image_col < len(row) else ""
            matched = local_imgs.get(raw_img.lower(), "") if raw_img else ""
            dur = int(ctx.config_manager.get_duration_for_length(len(clean_t)))
            preview.append({
                "text": clean_t,
                "length": len(clean_t),
                "duration": dur,
                "raw_image": raw_img,
                "matched_image": matched,
                "image_status": "✅ 已匹配" if matched else ("⚠️ 本地未找到" if raw_img else "—"),
            })
            segs.append({
                "text": clean_t,
                "length": len(clean_t),
                "duration": dur,
                "image_name": matched or raw_img,
            })
        if not req.preview_only:
            pm = ProjectModel(pdir)
            pm.spanish_segments = segs
            pm.spanish_text = " ".join(s["text"] for s in segs)
            pm.save()
        return preview

    rows = await asyncio.to_thread(_run)
    return {"ok": True, "count": len(rows), "rows": rows, "applied": not req.preview_only}


# ── 8. Preset Groups & Bulk Apply (`round_robin` / `block`) ───────────────────

class PresetGroupSaveReq(BaseModel):
    kind: str  # "template" | "motion"
    id: str = ""
    name: str
    item_ids: list[str] = Field(default_factory=list)


class PresetGroupDeleteReq(BaseModel):
    kind: str
    id: str


class ApplyPresetBatchReq(BaseModel):
    path: str
    segment_indices: list[int] = Field(default_factory=list)
    template_id: str | None = None
    motion_id: str | None = None
    mode: str | None = None
    duration: int | None = None
    resolution: str | None = None
    image_name: str | None = None
    end_image_name: str | None = None
    group_kind: str = ""  # "template" | "motion"
    group_id: str = ""
    distribution: str = "round_robin"  # "round_robin" | "block"
    reset_to_default: bool = False


@router.get("/api/presets/groups")
async def get_preset_groups(request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    tm = ctx.template_manager
    tm.load_all()
    return {
        "ok": True,
        "template_groups": list(getattr(tm, "template_groups", None) or []),
        "motion_groups": list(getattr(tm, "motion_groups", None) or []),
    }


@router.post("/api/presets/groups/save")
async def save_preset_group(req: PresetGroupSaveReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    tm = ctx.template_manager
    tm.load_all()
    is_tpl = req.kind == "template"
    lst = tm.template_groups if is_tpl else tm.motion_groups
    gid = req.id.strip() or f"{req.kind}_grp_{uuid.uuid4().hex[:6]}"
    found = next((g for g in lst if str(g.get("id") or "") == gid), None)
    if found:
        found["name"] = req.name.strip()
        found["item_ids"] = list(req.item_ids or [])
    else:
        lst.append({"id": gid, "name": req.name.strip(), "item_ids": list(req.item_ids or [])})
    if is_tpl:
        tm.save_template_groups()
    else:
        tm.save_motion_groups()
    return {"ok": True, "template_groups": tm.template_groups, "motion_groups": tm.motion_groups}


@router.post("/api/presets/groups/delete")
async def delete_preset_group(req: PresetGroupDeleteReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    tm = ctx.template_manager
    tm.load_all()
    if req.kind == "template":
        tm.template_groups = [g for g in tm.template_groups if str(g.get("id") or "") != req.id]
        tm.save_template_groups()
    else:
        tm.motion_groups = [g for g in tm.motion_groups if str(g.get("id") or "") != req.id]
        tm.save_motion_groups()
    return {"ok": True, "template_groups": tm.template_groups, "motion_groups": tm.motion_groups}


@router.post("/api/projects/apply-preset-batch")
async def apply_preset_batch(req: ApplyPresetBatchReq, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    ok_p, pdir, err_p = ctx.path_guard.is_allowed_path(req.path)
    if not ok_p or pdir is None or not pdir.is_dir():
        raise HTTPException(status_code=403, detail=err_p or "无效项目路径")

    def _run():
        ctx.template_manager.load_all()
        pm = ProjectModel(pdir)
        segs = pm.spanish_segments or []
        indices = [i for i in (req.segment_indices or []) if 0 <= i < len(segs)]
        if not indices:
            return 0
        # Resolve group distribution items if requested
        grp_items: list[str] = []
        if req.group_kind and req.group_id:
            grps = ctx.template_manager.template_groups if req.group_kind == "template" else ctx.template_manager.motion_groups
            g = next((x for x in grps if str(x.get("id") or "") == req.group_id), None)
            grp_items = list((g or {}).get("item_ids") or [])

        for pos, idx in enumerate(indices):
            s = segs[idx]
            if req.reset_to_default:
                for k in ("template_id", "motion_id", "mode", "mode_overridden", "resolution"):
                    s.pop(k, None)
                continue
            if req.template_id is not None:
                s["template_id"] = req.template_id
            if req.motion_id is not None:
                s["motion_id"] = req.motion_id
            if req.mode is not None:
                s["mode"] = req.mode
                s["mode_overridden"] = bool(req.mode)
            if req.duration is not None and 3 <= int(req.duration) <= 15:
                s["duration"] = int(req.duration)
            if req.resolution is not None:
                s["resolution"] = req.resolution
            if req.image_name is not None:
                s["image_name"] = req.image_name
            if req.end_image_name is not None:
                s["end_image_name"] = req.end_image_name
                if req.end_image_name and idx + 1 < len(segs):
                    segs[idx + 1]["image_name"] = req.end_image_name  # End-frame linkage!
            if grp_items:
                if req.distribution == "block":
                    block_sz = max(1, (len(indices) + len(grp_items) - 1) // len(grp_items))
                    pick = grp_items[min(len(grp_items) - 1, pos // block_sz)]
                else:
                    pick = grp_items[pos % len(grp_items)]
                s["template_id" if req.group_kind == "template" else "motion_id"] = pick
        pm.save()
        return len(indices)

    cnt = await asyncio.to_thread(_run)
    return {"ok": True, "updated_count": cnt}
