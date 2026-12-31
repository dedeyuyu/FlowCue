# -*- coding: utf-8 -*-
"""
FlowCue MCP Core Service.
Provides safe, validated operations for AI agents (Antigravity / Codex / Muse) across:
- Global workspace discovery & UI live sync
- Prompt template & camera motion preset CRUD
- Project Manager creation/import, image path inspection, and per-segment preset/image assignment
- RunningHub Story Video directory discovery, project setup (@image1..N + .txt), and review notes reading

Safety boundary: strictly read/author/preset/sync operations only; does NOT expose credit-spending
browser execution or destructive video deletion.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from pathlib import Path

from models.config_manager import ConfigManager
from models.project_model import IMAGE_EXTENSIONS, ProjectModel
from models.storage_manager import StorageManager
from models.story_edit_notes import (
    export_ai_edit_brief,
    export_batch_asset_brief,
    export_project_asset_brief,
    get_project_review_summary,
    load_project_edit_notes,
    normalize_bgm_config,
    save_project_edit_notes,
)
from models.story_edit_rules import load_global_edit_rules
from models.story_project_model import (
    DEFAULT_FLOW_STORY_MODEL,
    DEFAULT_FLOW_STORY_MODE,
    DEFAULT_FLOW_STORY_RATIO,
    DEFAULT_FLOW_STORY_RESOLUTION,
    DEFAULT_RH_MODE,
    DEFAULT_RH_MODEL,
    DEFAULT_RH_RATIO,
    DEFAULT_RH_RESOLUTION,
    FLOW_STORY_MODES,
    IMAGE_EXTS as STORY_IMAGE_EXTS,
    MUSE_DEFAULT_DURATION,
    MUSE_MAX_DURATION,
    MUSE_MIN_DURATION,
    PIXVERSE_DEFAULT_DURATION,
    PIXVERSE_DEFAULT_MODE,
    PIXVERSE_DEFAULT_MODEL,
    STORY_PLATFORM_COLAB_H3,
    STORY_PLATFORM_DOLA,
    STORY_PLATFORM_FLOW,
    STORY_PLATFORM_MUSE,
    STORY_PLATFORM_PIXVERSE,
    STORY_PLATFORM_RUNNINGHUB,
    DEFAULT_COLAB_H3_MODE,
    DOLA_DEFAULT_DURATION,
    DOLA_DEFAULT_INPUT_SOURCE,
    DOLA_DEFAULT_MODE,
    DOLA_DEFAULT_MODEL,
    DOLA_MAX_DURATION,
    DOLA_MIN_DURATION,
    clamp_duration,
    is_flow_omni_1_2,
    load_project_meta,
    normalize_colab_h3_mode,
    normalize_flow_story_mode,
    normalize_story_platform,
    sanitize_filename_part,
    save_project_meta,
    save_segment_prompt,
    save_story_outline,
    scan_project_assets,
    scan_story_project,
    scan_story_root,
    set_story_segment_engine,
    validate_segment_engine_constraints,
)
from models.template_manager import PRESET_COLOR_PALETTE, TemplateManager
from models.gpt_image_model import GptImageModel
from services.mcp_bridge_server import notify_running_gui, probe_running_gui
from services.story_edit_engine import StoryEditJobManager, detect_best_h264_encoder
from services.text_processor import TextProcessor
from version import __version__


_FLOW_ORAL_TEMPLATE_MARKER = "保持图片中的人物一致性，视频不要穿帮，让人物开口说话"
_HYBRID_FLOW_STRATEGY_MODES = (
    "muse_primary",
    "flow_muse_primary",
    "pixverse_primary",
    "dola_primary",
    "multi_channel_smart",
)
_ORAL_NAME_RE = re.compile(r"(口播|ending|cta|(?<![a-z0-9])k1(?![a-z0-9])|oral)", re.IGNORECASE)
_CHILD_HINT_RE = re.compile(
    r"(小孩|儿童|男童|女童|婴儿|幼童|小女孩|小男孩|孩子|宝宝|未成年|\b(?:child|children|kid|kids|toddler|baby|infant|little\s+boy|little\s+girl)\b)",
    re.IGNORECASE,
)
_ASSET_GREENSCREEN_RE = re.compile(r"(02_资产库|greenscreen|绿幕|四宫格|^b1_)", re.IGNORECASE)


def _detect_story_oral_segment_kind(
    seg_raw_name: str,
    prompt_text: str,
    image_paths: list | None = None,
) -> tuple[bool, bool]:
    """Return (is_oral, has_child) for Option B oral-to-Flow routing guardrails."""
    name_s = str(seg_raw_name or "")
    prompt_s = str(prompt_text or "")
    is_oral = bool(_ORAL_NAME_RE.search(name_s)) or (_FLOW_ORAL_TEMPLATE_MARKER in prompt_s)
    img_names = " ".join(Path(str(p)).name for p in (image_paths or []))
    combined = f"{name_s}\n{prompt_s}\n{img_names}"
    has_child = bool(_CHILD_HINT_RE.search(combined))
    return is_oral, has_child


def _is_greenscreen_or_asset_image(path_str: str) -> bool:
    """Return True if path looks like a Batch 1 green-screen/asset image rather than a real-scene keyframe."""
    raw = str(path_str or "").strip()
    if not raw:
        return False
    p = Path(raw)
    name = p.name
    parent_name = p.parent.name if p.parent else ""
    return bool(_ASSET_GREENSCREEN_RE.search(name) or _ASSET_GREENSCREEN_RE.search(parent_name))


def _extract_video_strategy_mode(raw_strategy) -> str:
    if isinstance(raw_strategy, dict):
        return str(raw_strategy.get("mode") or "").strip().lower()
    if isinstance(raw_strategy, str):
        return raw_strategy.strip().lower()
    return ""


class FlowCueMCPCore:
    """Stateless-friendly coordinator backing FlowCue MCP tools."""

    def __init__(self, data_dir: Path | str, notify_ui: bool = True):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.notify_ui = bool(notify_ui)
        self._edit_job_manager: StoryEditJobManager | None = None

    def _edit_mgr(self) -> StoryEditJobManager:
        if self._edit_job_manager is None:
            def _on_edit_progress(snap: dict):
                self._notify("story_edit_progress", snap)

            self._edit_job_manager = StoryEditJobManager(
                self.data_dir,
                on_progress=_on_edit_progress,
            )
        return self._edit_job_manager

    def _cm(self) -> ConfigManager:
        return ConfigManager(self.data_dir)

    def _tm(self) -> TemplateManager:
        return TemplateManager(self.data_dir)

    def _notify(self, event: str, payload: dict | None = None) -> bool:
        if not self.notify_ui:
            return False
        ok, _ = notify_running_gui(self.data_dir, event, payload)
        return ok

    # ── Workspaces & Status ──────────────────────────
    def _resolve_workspace(self, cm: ConfigManager, workspace_id: str = "") -> dict:
        workspaces = list(cm.project_workspaces or [])
        if not workspaces:
            workspaces = [{"id": "ws_1", "name": "项目管理", "base_path": cm.base_path or ""}]
        target_id = str(workspace_id or "").strip()
        if target_id:
            for ws in workspaces:
                if ws.get("id") == target_id or ws.get("name") == target_id:
                    return ws
            raise ValueError(f"未找到工作区: {target_id}")
        active_id = str(getattr(cm, "active_workspace_id", "") or "").strip()
        for ws in workspaces:
            if ws.get("id") == active_id:
                return ws
        return workspaces[0]

    def _storage_for_workspace(self, ws: dict) -> StorageManager:
        return StorageManager(
            self.data_dir,
            initial_base_path=ws.get("base_path") or "",
            persist_global=False,
        )

    def _resolve_project_dir(self, cm: ConfigManager, project_id: str, workspace_id: str = "") -> tuple[dict, StorageManager, Path]:
        ws = self._resolve_workspace(cm, workspace_id)
        sm = self._storage_for_workspace(ws)
        base = sm.get_base_path()
        if not base or not base.is_dir():
            raise ValueError(f"工作区 [{ws.get('name')}] 尚未设置有效的本地存储路径 (base_path)。")
        pid = str(project_id or "").strip()
        if not pid:
            raise ValueError("project_id 不能为空。")

        # Support either folder name/id, absolute path inside workspace, or leading index
        cand_path = Path(pid)
        if cand_path.is_absolute() and cand_path.is_dir() and (cand_path / "metadata.json").is_file():
            if cand_path.resolve().is_relative_to(base.resolve()):
                return ws, sm, cand_path.resolve()

        projects = sm.list_projects()
        for p in projects:
            if p["id"] == pid or p["path"] == pid or p["index_str"] == pid:
                return ws, sm, Path(p["path"]).resolve()

        direct = (base / pid).resolve()
        if direct.is_relative_to(base.resolve()) and direct.is_dir():
            return ws, sm, direct

        raise ValueError(f"在工作区 [{ws.get('name')}] 下未找到项目: {pid}")

    def get_status(self) -> dict:
        cm = self._cm()
        active_id = getattr(cm, "active_workspace_id", "ws_1")
        workspaces_out = []
        for ws in (cm.project_workspaces or []):
            sm = self._storage_for_workspace(ws)
            bp = sm.get_base_path()
            proj_cnt = len(sm.list_projects()) if (bp and bp.is_dir()) else 0
            workspaces_out.append({
                "id": ws.get("id"),
                "name": ws.get("name"),
                "base_path": str(bp) if bp else (ws.get("base_path") or ""),
                "path_exists": bool(bp and bp.is_dir()),
                "is_active": ws.get("id") == active_id,
                "project_count": proj_cnt,
            })

        bridge = probe_running_gui(self.data_dir)
        story_root = str(getattr(cm, "story_root_dir", "") or "").strip()
        batch_dir = str(getattr(cm, "batch_generate_dir", "") or "").strip()
        batch_dl_dir = str(getattr(cm, "batch_browser_download_dir", "") or "").strip()
        try:
            batch_cnt = len(self._batch_model().projects)
        except Exception:
            batch_cnt = 0
        supported_models = [
            {
                "id": m_id,
                "label": m_lbl,
                "is_free": ConfigManager.is_free_video_model(m_id),
            }
            for m_id, m_lbl in ConfigManager.SUPPORTED_VIDEO_MODELS
        ]
        return {
            "app": "FlowCue",
            "version": __version__,
            "data_dir": str(self.data_dir.resolve()),
            "gui_bridge": bridge,
            "workspaces": workspaces_out,
            "batch_generate_dir": batch_dir,
            "batch_generate_dir_exists": bool(batch_dir and Path(batch_dir).is_dir()),
            "batch_browser_download_dir": batch_dl_dir,
            "batch_browser_download_dir_exists": bool(batch_dl_dir and Path(batch_dl_dir).is_dir()),
            "batch_project_count": batch_cnt,
            "supported_video_models": supported_models,
            "story_root_dir": story_root,
            "story_root_exists": bool(story_root and Path(story_root).is_dir()),
            "runninghub_defaults": {
                "model": getattr(cm, "rh_model", DEFAULT_RH_MODEL),
                "mode": getattr(cm, "rh_mode", DEFAULT_RH_MODE),
                "aspect_ratio": getattr(cm, "rh_aspect_ratio", DEFAULT_RH_RATIO),
                "resolution": getattr(cm, "rh_resolution", DEFAULT_RH_RESOLUTION),
            },
            "safety_policy": {
                "read_and_author_only": True,
                "credit_spending_execution_disabled": True,
                "destructive_video_deletion_disabled": True,
            },
        }

    def list_workspaces(self) -> dict:
        return {"workspaces": self.get_status()["workspaces"]}

    # ── Preset CRUD ───────────────────────────────────
    @staticmethod
    def _normalize_preset_kind(kind: str) -> str:
        k = str(kind or "").strip().lower()
        if k in ("template", "templates", "prompt", "prompt_template"):
            return "template"
        if k in ("motion", "motions", "camera", "camera_motion"):
            return "motion"
        raise ValueError("kind 必须是 'template' 或 'motion'。")

    def list_presets(self, kind: str = "all", group_id: str = "", keyword: str = "") -> dict:
        tm = self._tm()
        k = str(kind or "all").strip().lower()
        kw = str(keyword or "").strip().lower()
        gid = str(group_id or "").strip()

        out: dict = {}
        if k in ("all", "template", "templates"):
            tpls = list(tm.templates)
            if gid:
                grp = tm.get_template_group(gid)
                allowed = set(grp.get("preset_ids") or []) if grp else set()
                tpls = [t for t in tpls if t.get("id") in allowed]
            if kw:
                tpls = [
                    t for t in tpls
                    if kw in (t.get("name", "") + "\n" + t.get("content", "")).lower()
                ]
            out["templates"] = tpls
            out["template_groups"] = list(tm.template_groups)

        if k in ("all", "motion", "motions"):
            mots = list(tm.motions)
            if gid:
                grp = tm.get_motion_group(gid)
                allowed = set(grp.get("preset_ids") or []) if grp else set()
                mots = [m for m in mots if m.get("id") in allowed]
            if kw:
                mots = [
                    m for m in mots
                    if kw in (m.get("name", "") + "\n" + m.get("content", "")).lower()
                ]
            out["motions"] = mots
            out["motion_groups"] = list(tm.motion_groups)

        out["available_colors"] = [
            {"key": c["key"], "name": c["name"]} for c in PRESET_COLOR_PALETTE
        ]
        return out

    def create_preset(self, kind: str, name: str, content: str, color: str = "", group_id: str = "") -> dict:
        norm_kind = self._normalize_preset_kind(kind)
        clean_name = str(name or "").strip()
        clean_content = str(content or "").strip()
        clean_color = str(color or "").strip().lower()
        if not clean_name:
            raise ValueError("预设名称 name 不能为空。")
        if not clean_content:
            raise ValueError("预设内容 content 不能为空。")

        tm = self._tm()
        if norm_kind == "template":
            new_id = f"tpl_{uuid.uuid4().hex[:8]}"
            item = {
                "id": new_id,
                "name": clean_name,
                "content": clean_content,
                "color": clean_color,
            }
            tm.templates.append(item)
            tm.save_templates()
            if group_id:
                grp = tm.get_template_group(group_id)
                if grp and new_id not in grp["preset_ids"]:
                    grp["preset_ids"].append(new_id)
                    tm.save_template_groups()
        else:
            new_id = f"motion_{uuid.uuid4().hex[:8]}"
            item = {
                "id": new_id,
                "name": clean_name,
                "content": clean_content,
                "color": clean_color,
            }
            tm.motions.append(item)
            tm.save_motions()
            if group_id:
                grp = tm.get_motion_group(group_id)
                if grp and new_id not in grp["preset_ids"]:
                    grp["preset_ids"].append(new_id)
                    tm.save_motion_groups()

        notified = self._notify("presets_changed", {"kind": norm_kind, "preset_id": item["id"]})
        return {"ok": True, "kind": norm_kind, "preset": item, "gui_notified": notified}

    def update_preset(
        self,
        kind: str,
        preset_id: str,
        name: str | None = None,
        content: str | None = None,
        color: str | None = None,
    ) -> dict:
        norm_kind = self._normalize_preset_kind(kind)
        key = str(preset_id or "").strip()
        if not key:
            raise ValueError("preset_id 不能为空。")

        tm = self._tm()
        pool = tm.templates if norm_kind == "template" else tm.motions
        target = next((x for x in pool if x.get("id") == key), None)
        if target is None:
            target = next((x for x in pool if x.get("name") == key), None)
        if target is None:
            raise ValueError(f"未找到预设: {key}")

        if name is not None:
            nm = str(name).strip()
            if not nm:
                raise ValueError("预设名称不能为空。")
            target["name"] = nm
        if content is not None:
            ct = str(content).strip()
            if not ct:
                raise ValueError("预设内容不能为空。")
            target["content"] = ct
        if color is not None:
            target["color"] = str(color).strip().lower()

        if norm_kind == "template":
            tm.save_templates()
        else:
            tm.save_motions()

        notified = self._notify("presets_changed", {"kind": norm_kind, "preset_id": target["id"]})
        return {"ok": True, "kind": norm_kind, "preset": target, "gui_notified": notified}

    def delete_preset(self, kind: str, preset_id: str) -> dict:
        norm_kind = self._normalize_preset_kind(kind)
        key = str(preset_id or "").strip()
        if not key:
            raise ValueError("preset_id 不能为空。")

        tm = self._tm()
        pool = tm.templates if norm_kind == "template" else tm.motions
        target = next((x for x in pool if x.get("id") == key), None)
        if target is None:
            target = next((x for x in pool if x.get("name") == key), None)
        if target is None:
            raise ValueError(f"未找到预设: {key}")

        removed_id = target["id"]
        if norm_kind == "template":
            tm.templates = [x for x in tm.templates if x.get("id") != removed_id]
            tm.save_templates()
            for g in tm.template_groups:
                if removed_id in (g.get("preset_ids") or []):
                    g["preset_ids"] = [pid for pid in g["preset_ids"] if pid != removed_id]
            tm.save_template_groups()
        else:
            tm.motions = [x for x in tm.motions if x.get("id") != removed_id]
            tm.save_motions()
            for g in tm.motion_groups:
                if removed_id in (g.get("preset_ids") or []):
                    g["preset_ids"] = [pid for pid in g["preset_ids"] if pid != removed_id]
            tm.save_motion_groups()

        notified = self._notify("presets_changed", {"kind": norm_kind, "deleted_id": removed_id})
        return {"ok": True, "kind": norm_kind, "deleted_id": removed_id, "deleted_name": target.get("name"), "gui_notified": notified}

    # ── Project Manager: List, Detail, Images, Create, Per-Segment Update ──
    @staticmethod
    def _scan_downloads_images(downloads_dir: Path) -> list[dict]:
        if not downloads_dir.is_dir():
            return []
        exts = set(IMAGE_EXTENSIONS) | {".bmp"}
        out = []
        for f in sorted(downloads_dir.iterdir(), key=lambda x: x.name.lower()):
            if f.is_file() and f.suffix.lower() in exts and not f.name.startswith("."):
                try:
                    sz = f.stat().st_size
                except OSError:
                    sz = 0
                out.append({
                    "name": f.name,
                    "path": str(f.resolve()),
                    "size_bytes": sz,
                })
        return out

    def list_projects(self, workspace_id: str = "") -> dict:
        cm = self._cm()
        ws = self._resolve_workspace(cm, workspace_id)
        sm = self._storage_for_workspace(ws)
        bp = sm.get_base_path()
        if not bp or not bp.is_dir():
            return {
                "workspace": {"id": ws.get("id"), "name": ws.get("name"), "base_path": ws.get("base_path") or ""},
                "projects": [],
            }
        items = []
        for p in sm.list_projects():
            pdir = Path(p["path"])
            pm = ProjectModel(pdir)
            imgs = self._scan_downloads_images(pdir / "downloads")
            items.append({
                "project_id": p["id"],
                "index": pm.index,
                "col1_name": pm.col1_name,
                "col7_notes": pm.col7_notes,
                "path": str(pdir.resolve()),
                "downloads_dir": str((pdir / "downloads").resolve()),
                "segment_count": len(pm.spanish_segments or []),
                "image_count": len(imgs),
                "selected_template_id": pm.selected_template_id,
                "selected_motion_id": pm.selected_motion_id,
            })
        return {
            "workspace": {"id": ws.get("id"), "name": ws.get("name"), "base_path": str(bp.resolve())},
            "projects": items,
        }

    def get_project_detail(self, project_id: str, workspace_id: str = "") -> dict:
        cm = self._cm()
        tm = self._tm()
        ws, _sm, pdir = self._resolve_project_dir(cm, project_id, workspace_id)
        pm = ProjectModel(pdir)
        downloads_dir = pdir / "downloads"
        imgs = self._scan_downloads_images(downloads_dir)
        img_by_name = {im["name"]: im["path"] for im in imgs}

        tpl_map = {t["id"]: t.get("name", "") for t in tm.templates}
        mot_map = {m["id"]: m.get("name", "") for m in tm.motions}

        from services.batch_planner import compose_segment_final_prompt
        segs_out = []
        for idx, seg in enumerate(pm.spanish_segments or []):
            if not isinstance(seg, dict):
                continue
            tid = str(seg.get("template_id") or "")
            mid = str(seg.get("motion_id") or "")
            img_name = str(seg.get("image_name") or "")
            end_name = str(seg.get("end_image_name") or "")
            seg_key = ProjectModel.get_segment_key(seg, idx)
            eff_tpl = tm.get_template(tid or pm.selected_template_id)
            eff_mot = tm.get_motion(mid or pm.selected_motion_id)
            clean_txt = TextProcessor.remove_punctuation(seg.get("text", ""))
            eff_prompt = compose_segment_final_prompt(
                seg,
                eff_tpl["content"] if eff_tpl else "{spanish_text}",
                eff_mot["content"] if eff_mot else "",
                clean_txt,
            )
            eff_res = ConfigManager.resolve_segment_resolution(seg, idx, project_model=pm, config_manager=cm)
            seg_dur = seg.get("duration", 8)
            segs_out.append({
                "index": idx,
                "index_1based": idx + 1,
                "segment_key": seg_key,
                "video_filename": f"{seg_key}.mp4",
                "text": seg.get("text", ""),
                "length": seg.get("length", len(seg.get("text", ""))),
                "duration": seg_dur,
                "template_id": tid,
                "template_name": tpl_map.get(tid, ""),
                "motion_id": mid,
                "motion_name": mot_map.get(mid, ""),
                "mode": seg.get("mode", "") if seg.get("mode_overridden") else "",
                "resolution": ConfigManager.normalize_video_resolution(seg.get("resolution", ""), allow_empty=True, default=""),
                "effective_resolution": eff_res,
                "points_cost": cm.get_points_for_duration(seg_dur, resolution=eff_res),
                "image_name": img_name,
                "image_path": img_by_name.get(img_name, str((downloads_dir / img_name).resolve()) if img_name else ""),
                "end_image_name": end_name,
                "end_image_path": img_by_name.get(end_name, str((downloads_dir / end_name).resolve()) if end_name else ""),
                "custom_prompt": seg.get("custom_prompt", ""),
                "rework_constraints": str(seg.get("rework_constraints") or ""),
                "effective_prompt": eff_prompt,
            })

        from services.reels_card_helper import (
            extract_canva_template_name,
            get_daily_title_cards_dir,
            suggest_title_card_output_path,
        )
        raw_title_cards_dir = str(getattr(cm, "reels_title_cards_dir", "") or "").strip()
        daily_title_cards_dir = get_daily_title_cards_dir(raw_title_cards_dir)
        suggested_title_png = suggest_title_card_output_path(
            pm.project_id,
            title_cards_dir=raw_title_cards_dir,
            project_dir=pdir,
        )
        canva_tpl_name = extract_canva_template_name(
            pm.project_id,
            col1_name=pm.col1_name,
            col7_notes=pm.col7_notes,
            title_brief=getattr(pm, "title_brief", "") or "",
        )

        return {
            "workspace": {"id": ws.get("id"), "name": ws.get("name")},
            "project_id": pm.project_id,
            "path": str(pdir.resolve()),
            "downloads_dir": str(downloads_dir.resolve()),
            "index": pm.index,
            "col1_name": pm.col1_name,
            "col7_notes": pm.col7_notes,
            "google_drive_url": pm.google_drive_url,
            "chinese_text": pm.chinese_text,
            "spanish_text": pm.spanish_text,
            "custom_srt_text": pm.custom_srt_text,
            "selected_template_id": pm.selected_template_id,
            "selected_template_name": tpl_map.get(pm.selected_template_id, ""),
            "selected_motion_id": pm.selected_motion_id,
            "selected_motion_name": mot_map.get(pm.selected_motion_id, ""),
            "selected_resolution": str(getattr(pm, "selected_resolution", "") or ""),
            "head_720p_count": int(getattr(pm, "head_720p_count", ConfigManager.DEFAULT_HEAD_720P_COUNT) or 0),
            "default_video_resolution": str(getattr(cm, "default_video_resolution", ConfigManager.DEFAULT_VIDEO_RESOLUTION)),
            "default_head_720p_count": int(getattr(cm, "default_head_720p_count", ConfigManager.DEFAULT_HEAD_720P_COUNT) or 0),
            "estimated_total_points": sum(int(s.get("points_cost") or 0) for s in segs_out),
            "enable_end_frame": pm.enable_end_frame,
            "canva_template_name": canva_tpl_name,
            "title_brief": getattr(pm, "title_brief", "") or "",
            "title_spoken_text": getattr(pm, "title_spoken_text", "") or "",
            "title_card_path": str(getattr(pm, "title_card_path", "") or "").strip(),
            "suggested_title_card_path": str(suggested_title_png),
            "title_card_end_sec": getattr(pm, "title_card_end_sec", None),
            "phone_card_name": str(getattr(pm, "phone_card_name", "") or "").strip(),
            "phone_card_path": str(getattr(pm, "phone_card_path", "") or "").strip(),
            "phone_card_start_sec": float(getattr(pm, "phone_card_start_sec", 30.0) if getattr(pm, "phone_card_start_sec", 30.0) is not None else 30.0),
            "reels_title_cards_dir": raw_title_cards_dir,
            "reels_title_cards_daily_dir": str(daily_title_cards_dir) if daily_title_cards_dir else "",
            "reels_phone_cards_dir": str(getattr(cm, "reels_phone_cards_dir", "") or "").strip(),
            "available_images": imgs,
            "segments": segs_out,
        }

    def list_project_images(self, project_id: str, workspace_id: str = "", extra_dir: str = "") -> dict:
        cm = self._cm()
        _ws, _sm, pdir = self._resolve_project_dir(cm, project_id, workspace_id)
        downloads_dir = pdir / "downloads"
        out = {
            "project_id": pdir.name,
            "downloads_dir": str(downloads_dir.resolve()),
            "images": self._scan_downloads_images(downloads_dir),
        }
        if extra_dir:
            ed = Path(extra_dir)
            if not ed.is_dir():
                raise ValueError(f"extra_dir 不存在或不是目录: {extra_dir}")
            out["extra_dir"] = str(ed.resolve())
            out["extra_images"] = self._scan_downloads_images(ed)
        return out

    @staticmethod
    def _resolve_preset_id(pool: list[dict], value: str | None) -> str | None:
        if value is None:
            return None
        v = str(value).strip()
        if v == "":
            return ""
        for item in pool:
            if item.get("id") == v:
                return v
        for item in pool:
            if item.get("name") == v:
                return str(item.get("id") or "")
        raise ValueError(f"未找到匹配的预设 ID 或名称: {v}")

    @staticmethod
    def _file_sha256(p: Path) -> str:
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    @classmethod
    def _bind_image_into_downloads(cls, downloads_dir: Path, raw_ref: str, copy_external: bool = True) -> str:
        ref = str(raw_ref or "").strip()
        if ref == "":
            return ""
        downloads_dir.mkdir(parents=True, exist_ok=True)
        # Check if raw_ref matches a filename directly inside downloads/
        direct = downloads_dir / ref
        if direct.is_file() and Path(ref).name == ref:
            return direct.name

        src = Path(ref)
        if not src.is_file():
            raise ValueError(f"指定的图片文件不存在: {raw_ref}")
        if src.suffix.lower() not in (set(IMAGE_EXTENSIONS) | {".bmp"}):
            raise ValueError(f"不支持的图片格式: {src.suffix}")

        if src.resolve().parent == downloads_dir.resolve():
            return src.name
        if not copy_external:
            raise ValueError(f"图片不在项目 downloads/ 目录内且未允许复制: {raw_ref}")

        dst = downloads_dir / src.name
        if dst.is_file():
            if dst.stat().st_size == src.stat().st_size and cls._file_sha256(dst) == cls._file_sha256(src):
                return dst.name
            dst = downloads_dir / f"{src.stem}_{uuid.uuid4().hex[:6]}{src.suffix}"
        shutil.copy2(src, dst)
        return dst.name

    def create_project(
        self,
        col1_name: str,
        spanish_text: str = "",
        chinese_text: str = "",
        col7_notes: str = "",
        google_drive_url: str = "",
        custom_srt_text: str = "",
        segments: list[dict] | None = None,
        image_paths: list[str] | None = None,
        selected_template_id: str = "",
        selected_motion_id: str = "",
        selected_resolution: str = "",
        head_720p_count: int | None = None,
        workspace_id: str = "",
    ) -> dict:
        cm = self._cm()
        tm = self._tm()
        ws = self._resolve_workspace(cm, workspace_id)
        sm = self._storage_for_workspace(ws)
        bp = sm.get_base_path()
        if not bp:
            raise ValueError(f"工作区 [{ws.get('name')}] 尚未设置本地存储路径 (base_path)。")
        bp.mkdir(parents=True, exist_ok=True)

        c1 = str(col1_name or "").strip()
        if not c1:
            raise ValueError("col1_name（项目名称）不能为空。")

        existing = sm.list_projects()
        next_idx = 1
        if existing:
            nums = []
            for p in existing:
                try:
                    nums.append(int(p["index_str"]))
                except ValueError:
                    pass
            next_idx = (max(nums) + 1) if nums else (len(existing) + 1)

        proj_dir, proj_id = sm.create_project_dir(next_idx, c1, str(col7_notes or "").strip())
        pm = ProjectModel(proj_dir)
        pm.index = next_idx
        pm.col1_name = c1
        pm.col7_notes = str(col7_notes or "").strip()
        pm.google_drive_url = str(google_drive_url or "").strip()
        pm.chinese_text = str(chinese_text or "")
        pm.spanish_text = str(spanish_text or "")
        pm.custom_srt_text = str(custom_srt_text or "").strip()

        resolved_tid = self._resolve_preset_id(tm.templates, selected_template_id)
        resolved_mid = self._resolve_preset_id(tm.motions, selected_motion_id)
        if resolved_tid is not None:
            pm.selected_template_id = resolved_tid
            tpl_obj = tm.get_template(resolved_tid)
            if tpl_obj:
                pm.prompt_template = tpl_obj.get("content", "")
        if resolved_mid is not None:
            pm.selected_motion_id = resolved_mid
        if selected_resolution:
            pm.selected_resolution = ConfigManager.normalize_video_resolution(
                selected_resolution, allow_empty=True, allow_head_rule=True, default=""
            )
        if head_720p_count is not None:
            pm.head_720p_count = ConfigManager._clamp_int(head_720p_count, 0, 100, ConfigManager.DEFAULT_HEAD_720P_COUNT)

        downloads_dir = proj_dir / "downloads"
        imported_imgs = []
        for ip in (image_paths or []):
            name = self._bind_image_into_downloads(downloads_dir, ip, copy_external=True)
            if name:
                imported_imgs.append(name)

        if segments is not None:
            clean_segs = []
            for s in segments:
                if isinstance(s, str):
                    txt = s.strip()
                    clean_segs.append({"text": txt, "length": len(txt), "duration": 8})
                elif isinstance(s, dict):
                    txt = str(s.get("text") or "").strip()
                    seg_obj = {
                        "text": txt,
                        "length": len(txt),
                        "duration": int(s.get("duration") or 8),
                    }
                    if s.get("template_id") is not None:
                        seg_obj["template_id"] = self._resolve_preset_id(tm.templates, s["template_id"]) or ""
                    if s.get("motion_id") is not None:
                        seg_obj["motion_id"] = self._resolve_preset_id(tm.motions, s["motion_id"]) or ""
                    img_ref = s.get("image_path") if s.get("image_path") is not None else s.get("image_name")
                    if img_ref:
                        seg_obj["image_name"] = self._bind_image_into_downloads(downloads_dir, img_ref, copy_external=True)
                    if s.get("resolution") is not None:
                        r_val = ConfigManager.normalize_video_resolution(s.get("resolution"), allow_empty=True, default="")
                        if r_val:
                            seg_obj["resolution"] = r_val
                    clean_segs.append(seg_obj)
            pm.spanish_segments = clean_segs
            if not pm.spanish_text and clean_segs:
                pm.spanish_text = " ".join(s.get("text", "") for s in clean_segs if s.get("text"))
        elif pm.spanish_text.strip():
            pm.spanish_segments = TextProcessor.segment_spanish_text(pm.spanish_text, cm)
        else:
            pm.spanish_segments = []

        pm.save()
        notified = self._notify("projects_changed", {"workspace_id": ws.get("id"), "project_id": proj_id})
        detail = self.get_project_detail(proj_id, workspace_id=ws.get("id") or "")
        detail["imported_images"] = imported_imgs
        detail["gui_notified"] = notified
        return detail

    def update_project_segments(
        self,
        project_id: str,
        workspace_id: str = "",
        selected_template_id: str | None = None,
        selected_motion_id: str | None = None,
        selected_resolution: str | None = None,
        head_720p_count: int | None = None,
        enable_end_frame: bool | None = None,
        chinese_text: str | None = None,
        spanish_text: str | None = None,
        custom_srt_text: str | None = None,
        sync_spanish_text: bool = False,
        segment_updates: list[dict] | None = None,
        copy_external_images: bool = True,
    ) -> dict:
        cm = self._cm()
        tm = self._tm()
        ws, _sm, pdir = self._resolve_project_dir(cm, project_id, workspace_id)
        pm = ProjectModel(pdir)
        downloads_dir = pdir / "downloads"

        if selected_template_id is not None:
            tid = self._resolve_preset_id(tm.templates, selected_template_id) or ""
            pm.selected_template_id = tid
            tpl_obj = tm.get_template(tid)
            if tpl_obj:
                pm.prompt_template = tpl_obj.get("content", "")
        if selected_motion_id is not None:
            pm.selected_motion_id = self._resolve_preset_id(tm.motions, selected_motion_id) or ""
        if selected_resolution is not None:
            pm.selected_resolution = ConfigManager.normalize_video_resolution(
                selected_resolution, allow_empty=True, allow_head_rule=True, default=""
            )
        if head_720p_count is not None:
            pm.head_720p_count = ConfigManager._clamp_int(head_720p_count, 0, 100, ConfigManager.DEFAULT_HEAD_720P_COUNT)
        if enable_end_frame is not None:
            pm.enable_end_frame = bool(enable_end_frame)
        if chinese_text is not None:
            pm.chinese_text = str(chinese_text)
        if spanish_text is not None:
            pm.spanish_text = str(spanish_text)
            if not pm.spanish_segments and pm.spanish_text.strip():
                pm.spanish_segments = TextProcessor.segment_spanish_text(pm.spanish_text, cm)
        if custom_srt_text is not None:
            pm.custom_srt_text = str(custom_srt_text)

        segs = pm.spanish_segments or []
        updated_indices = []
        any_text_changed = False
        for upd in (segment_updates or []):
            if not isinstance(upd, dict):
                continue
            raw_idx = upd.get("index") if upd.get("index") is not None else upd.get("segment_index")
            if raw_idx == "all":
                target_idxs = list(range(len(segs)))
            else:
                idx = int(raw_idx)
                if not (0 <= idx < len(segs)):
                    raise ValueError(f"分句索引越界: {idx} (有效范围 0..{max(0, len(segs) - 1)})")
                target_idxs = [idx]

            for idx in target_idxs:
                seg = segs[idx]
                if "template_id" in upd:
                    seg["template_id"] = self._resolve_preset_id(tm.templates, upd["template_id"]) or ""
                if "motion_id" in upd:
                    seg["motion_id"] = self._resolve_preset_id(tm.motions, upd["motion_id"]) or ""
                if "image_path" in upd and upd["image_path"] is not None:
                    seg["image_name"] = self._bind_image_into_downloads(
                        downloads_dir, upd["image_path"], copy_external=copy_external_images
                    )
                elif "image_name" in upd and upd["image_name"] is not None:
                    seg["image_name"] = self._bind_image_into_downloads(
                        downloads_dir, upd["image_name"], copy_external=copy_external_images
                    )
                if "end_image_path" in upd and upd["end_image_path"] is not None:
                    seg["end_image_name"] = self._bind_image_into_downloads(
                        downloads_dir, upd["end_image_path"], copy_external=copy_external_images
                    )
                elif "end_image_name" in upd and upd["end_image_name"] is not None:
                    seg["end_image_name"] = self._bind_image_into_downloads(
                        downloads_dir, upd["end_image_name"], copy_external=copy_external_images
                    )
                if "text" in upd and upd["text"] is not None:
                    old_txt = str(seg.get("text") or "")
                    txt = TextProcessor.remove_punctuation(str(upd["text"]).strip())
                    seg["text"] = txt
                    seg["length"] = len(txt)
                    any_text_changed = True
                    # Auto-recalculate duration using ConfigManager rules unless explicitly overridden
                    if upd.get("duration") is None or bool(upd.get("auto_recalc_duration", False)):
                        is_edge = (idx == 0 or idx == len(segs) - 1)
                        try:
                            seg["duration"] = int(cm.get_duration_for_length(len(txt), is_edge=is_edge))
                        except Exception:
                            pass
                    # Keep prompt in sync: clear stale custom_prompt if requested or if it still embedded old text
                    if "custom_prompt" not in upd:
                        if bool(upd.get("clear_custom_prompt", False)) or (
                            seg.get("custom_prompt") and old_txt and old_txt in str(seg.get("custom_prompt") or "")
                        ):
                            seg["custom_prompt"] = ""
                if "duration" in upd and upd["duration"] is not None and not bool(upd.get("auto_recalc_duration", False)):
                    seg["duration"] = int(upd["duration"])
                if "custom_prompt" in upd and upd["custom_prompt"] is not None:
                    seg["custom_prompt"] = str(upd["custom_prompt"])
                if bool(upd.get("clear_rework_constraints", False)):
                    seg["rework_constraints"] = ""
                elif "rework_constraints" in upd and upd["rework_constraints"] is not None:
                    seg["rework_constraints"] = str(upd["rework_constraints"]).strip()
                if "mode" in upd and upd["mode"] is not None:
                    m_val = str(upd["mode"]).strip()
                    if m_val:
                        seg["mode"] = m_val
                        seg["mode_overridden"] = True
                    else:
                        seg["mode"] = ""
                        seg["mode_overridden"] = False
                if "resolution" in upd and upd["resolution"] is not None:
                    r_val = ConfigManager.normalize_video_resolution(
                        upd["resolution"], allow_empty=True, allow_head_rule=False, default=""
                    )
                    if r_val:
                        seg["resolution"] = r_val
                    else:
                        seg.pop("resolution", None)
                if idx not in updated_indices:
                    updated_indices.append(idx)

        if (sync_spanish_text or any_text_changed) and spanish_text is None and segs:
            pm.spanish_text = " ".join(str(s.get("text") or "").strip() for s in segs if str(s.get("text") or "").strip())

        pm.save()
        if any_text_changed or custom_srt_text is not None:
            try:
                pm.save_subtitle_file()
            except Exception:
                pass
        notified = self._notify("projects_changed", {"workspace_id": ws.get("id"), "project_id": pm.project_id})
        detail = self.get_project_detail(pm.project_id, workspace_id=ws.get("id") or "")
        detail["updated_indices"] = updated_indices
        detail["gui_notified"] = notified
        return detail

    def update_project_reels_cards(
        self,
        project_id: str,
        workspace_id: str = "",
        title_brief: str | None = None,
        title_spoken_text: str | None = None,
        title_card_path: str | None = None,
        title_card_end_sec: float | None = None,
        phone_card_name: str | None = None,
        phone_card_path: str | None = None,
        phone_card_start_sec: float | None = None,
    ) -> dict:
        """Updates a project's Batch Reels transparent PNG title card & phone card metadata."""
        cm = self._cm()
        ws, _sm, pdir = self._resolve_project_dir(cm, project_id, workspace_id)
        pm = ProjectModel(pdir)

        def _validate_card_path(raw: str, label: str) -> str:
            s = str(raw or "").strip()
            if not s:
                return ""
            if s.startswith(("\\\\", "//")) or any(ch in s for ch in ("\x00", "\r", "\n")):
                raise ValueError(f"安全拦截：{label} 禁止使用网络共享 (UNC) 或非法路径")
            p = Path(s)
            if p.is_symlink():
                raise ValueError(f"安全拦截：{label} 禁止使用符号链接")
            if p.suffix.lower() not in {".png", ".webp", ".jpg", ".jpeg"}:
                raise ValueError(f"{label} 必须是图片文件 (.png/.webp/.jpg/.jpeg): {s}")
            return str(p.resolve()) if p.exists() else str(p)

        if title_brief is not None:
            pm.title_brief = str(title_brief)
        if title_spoken_text is not None:
            pm.title_spoken_text = str(title_spoken_text).strip()
        if title_card_path is not None:
            pm.title_card_path = _validate_card_path(title_card_path, "title_card_path")
        if title_card_end_sec is not None:
            val = float(title_card_end_sec)
            pm.title_card_end_sec = val if val > 0 else None
        if phone_card_name is not None:
            pm.phone_card_name = str(phone_card_name).strip()
        if phone_card_path is not None:
            pm.phone_card_path = _validate_card_path(phone_card_path, "phone_card_path")
        if phone_card_start_sec is not None:
            pm.phone_card_start_sec = max(0.0, float(phone_card_start_sec))

        pm.save()
        notified = self._notify("projects_changed", {"workspace_id": ws.get("id"), "project_id": pm.project_id})
        detail = self.get_project_detail(pm.project_id, workspace_id=ws.get("id") or "")
        detail["gui_notified"] = notified
        return detail

    # ── RunningHub Story Video Tools ──────────────────
    def get_story_workspace(self) -> dict:
        cm = self._cm()
        root_str = str(getattr(cm, "story_root_dir", "") or "").strip()
        story_flow_model = getattr(cm, "story_flow_model", DEFAULT_FLOW_STORY_MODEL)
        projs = scan_story_root(Path(root_str), default_flow_model=story_flow_model) if (root_str and Path(root_str).is_dir()) else []
        summary = [
            {
                "name": p["name"],
                "dir": p["dir"],
                "total_segments": p["total_segments"],
                "completed_segments": p["completed_segments"],
                "pending_segments": p["pending_segments"],
                "merged_video_path": p.get("merged_video_path", ""),
            }
            for p in projs
        ]
        flow_pts_rules = [dict(r) for r in ConfigManager.OMNI_1_2_DURATION_POINTS_RULES]
        flow_pts_rules_360p = cm.get_duration_points_rules_360p()
        return {
            "story_root_dir": root_str,
            "story_root_exists": bool(root_str and Path(root_str).is_dir()),
            "runninghub_defaults": {
                "model": getattr(cm, "rh_model", DEFAULT_RH_MODEL),
                "mode": getattr(cm, "rh_mode", DEFAULT_RH_MODE),
                "aspect_ratio": getattr(cm, "rh_aspect_ratio", DEFAULT_RH_RATIO),
                "resolution": getattr(cm, "rh_resolution", DEFAULT_RH_RESOLUTION),
            },
            "flow_defaults": {
                "model": DEFAULT_FLOW_STORY_MODEL,
                "mode": DEFAULT_FLOW_STORY_MODE,
                "supported_modes": list(FLOW_STORY_MODES),
                "single_start_frame": True,
                "prompt_requires_image_ref": False,
                "aspect_ratio": getattr(cm, "story_flow_aspect_ratio", DEFAULT_FLOW_STORY_RATIO),
                "resolution": getattr(cm, "story_flow_resolution", DEFAULT_FLOW_STORY_RESOLUTION),
                "points_rules": flow_pts_rules,
                "points_rules_360p": flow_pts_rules_360p,
                "supported_durations": list(range(3, 16)),
                "free_account_max_points": ConfigManager.OMNI_1_2_FREE_ACCOUNT_POINTS,
                "free_account_max_duration": ConfigManager.OMNI_1_2_FREE_MAX_DURATION,
                "max_images_by_duration": {"3s-15s": 10},
            },
            "projects": summary,
        }

    def set_story_root(self, story_root_dir: str) -> dict:
        raw = str(story_root_dir or "").strip()
        if not raw:
            raise ValueError("story_root_dir 不能为空。")
        p = Path(raw)
        p.mkdir(parents=True, exist_ok=True)
        resolved = str(p.resolve())
        cm = self._cm()
        cm.story_root_dir = resolved
        cm.save()
        notified = self._notify("story_changed", {"story_root_dir": resolved})
        out = self.get_story_workspace()
        out["gui_notified"] = notified
        return out

    def list_story_projects(self, story_root_dir: str = "") -> dict:
        cm = self._cm()
        root_str = str(story_root_dir or getattr(cm, "story_root_dir", "") or "").strip()
        if not root_str:
            return {"story_root_dir": "", "projects": []}
        root_p = Path(root_str)
        if not root_p.is_dir():
            return {"story_root_dir": root_str, "projects": []}
        story_flow_model = getattr(cm, "story_flow_model", DEFAULT_FLOW_STORY_MODEL)
        projs = scan_story_root(root_p, default_flow_model=story_flow_model)
        for proj in projs:
            notes = load_project_edit_notes(proj["dir"], proj.get("name") or "")
            seg_notes = notes.get("segments") if isinstance(notes.get("segments"), dict) else {}
            for seg in (proj.get("segments") or []):
                sn = seg_notes.get(seg["name"]) or {}
                seg["review_status"] = sn.get("review_status", "待审核")
                seg["review_marker_count"] = len(sn.get("markers") or [])
        return {"story_root_dir": str(root_p.resolve()), "projects": projs}

    def prepare_story_project(
        self,
        project_name: str,
        story_root_dir: str = "",
        outline: str | None = None,
        segments: list[dict] | None = None,
        auto_number: bool = True,
        default_platform: str = "",
        default_flow_mode: str = "",
        song_asset: dict | None = None,
    ) -> dict:
        cm = self._cm()
        root_str = str(story_root_dir or getattr(cm, "story_root_dir", "") or "").strip()
        if not root_str:
            raise ValueError("尚未设置 story_root_dir，请先传参或调用 flowcue_set_story_root。")
        root_p = Path(root_str)
        root_p.mkdir(parents=True, exist_ok=True)

        clean_name = sanitize_filename_part(project_name, fallback="story")
        # Reuse existing exact folder if found
        proj_dir = None
        if (root_p / clean_name).is_dir():
            proj_dir = root_p / clean_name
        else:
            for d in root_p.iterdir():
                if d.is_dir() and (d.name == clean_name or d.name.endswith(f"_{clean_name}")):
                    proj_dir = d
                    break

        if proj_dir is None:
            if auto_number and not (len(clean_name) >= 3 and clean_name[:2].isdigit() and clean_name[2] == "_"):
                nums = []
                for d in root_p.iterdir():
                    if d.is_dir():
                        m = d.name.split("_", 1)[0]
                        if m.isdigit():
                            nums.append(int(m))
                next_num = (max(nums) + 1) if nums else 1
                folder_name = f"{next_num:02d}_{clean_name}"
            else:
                folder_name = clean_name
            proj_dir = root_p / folder_name

        proj_dir.mkdir(parents=True, exist_ok=True)
        (proj_dir / "videos").mkdir(parents=True, exist_ok=True)
        (proj_dir / "merged").mkdir(parents=True, exist_ok=True)
        meta = load_project_meta(proj_dir)
        if str(default_platform or "").strip():
            meta["default_platform"] = normalize_story_platform(default_platform)
        if str(default_flow_mode or "").strip():
            meta["flow_mode"] = normalize_flow_story_mode(default_flow_mode, DEFAULT_FLOW_STORY_MODE)
        proj_def_plat = normalize_story_platform(meta.get("default_platform"), STORY_PLATFORM_RUNNINGHUB)
        proj_def_flow_mode = normalize_flow_story_mode(meta.get("flow_mode"), DEFAULT_FLOW_STORY_MODE)
        seg_ovs = meta.setdefault("segment_overrides", {})
        if not isinstance(seg_ovs, dict):
            seg_ovs = {}
            meta["segment_overrides"] = seg_ovs

        if outline is not None:
            save_story_outline(proj_dir, str(outline))

        story_flow_model = str(meta.get("flow_model") or getattr(cm, "story_flow_model", DEFAULT_FLOW_STORY_MODEL) or DEFAULT_FLOW_STORY_MODEL).strip()
        strategy_mode = _extract_video_strategy_mode(meta.get("video_strategy"))
        if not strategy_mode:
            try:
                gm = self._gim()
                intake_data = gm.load_project_intake(clean_name) or gm.load_project_intake(project_name) or {}
                if isinstance(intake_data, dict):
                    strategy_mode = _extract_video_strategy_mode(intake_data.get("video_strategy"))
            except Exception:
                strategy_mode = ""

        oral_auto_routed_to_flow: list[str] = []
        oral_routing_warnings: list[str] = []

        for seg in (segments or []):
            if not isinstance(seg, dict):
                continue
            seg_raw_name = str(seg.get("name") or "").strip()
            if not seg_raw_name:
                raise ValueError("每个分镜必须提供 name。")
            raw_seg_plat = str(seg.get("platform") or "").strip()
            seg_plat = normalize_story_platform(raw_seg_plat, proj_def_plat) if raw_seg_plat else proj_def_plat
            raw_seg_mode = str(seg.get("mode") or "").strip()
            seg_prompt_text = str(seg.get("prompt") or "")
            raw_img_list = list(seg.get("image_paths") or []) if seg.get("image_paths") is not None else []
            auto_routed_flow = False

            # Option B guardrail: in hybrid modes with Flow (or when Flow standard oral template is used outside muse_only),
            # pure adult oral segments must be routed to Flow VIDEO_FRAMES rather than Muse/other platforms.
            is_oral, has_child = _detect_story_oral_segment_kind(seg_raw_name, seg_prompt_text, raw_img_list)
            should_enforce_flow_oral = (
                strategy_mode in _HYBRID_FLOW_STRATEGY_MODES
                or (strategy_mode != "muse_only" and _FLOW_ORAL_TEMPLATE_MARKER in seg_prompt_text)
            )
            if is_oral and not has_child and seg_plat != STORY_PLATFORM_FLOW and should_enforce_flow_oral:
                has_asset_img = any(_is_greenscreen_or_asset_image(str(p)) for p in raw_img_list)
                if len(raw_img_list) <= 1 and not has_asset_img:
                    seg_plat = STORY_PLATFORM_FLOW
                    raw_seg_plat = STORY_PLATFORM_FLOW
                    raw_seg_mode = "VIDEO_FRAMES"
                    auto_routed_flow = True
                else:
                    reason_parts = []
                    if len(raw_img_list) > 1:
                        reason_parts.append(f"当前传入 {len(raw_img_list)} 张图片（Flow 首尾帧仅支持 1 张 K1 实景首帧）")
                    if has_asset_img:
                        reason_parts.append("检测到绿幕/资产库图片（Flow 口播需实景 K1 首帧）")
                    oral_routing_warnings.append(
                        f"分镜「{seg_raw_name}」疑似纯成人口播，但保留在 {seg_plat}：{ '；'.join(reason_parts) }。"
                    )

            if seg_plat == STORY_PLATFORM_FLOW:
                seg_mode = normalize_flow_story_mode(raw_seg_mode, proj_def_flow_mode)
            elif seg_plat == STORY_PLATFORM_COLAB_H3:
                seg_mode = normalize_colab_h3_mode(raw_seg_mode, DEFAULT_COLAB_H3_MODE)
            elif seg_plat == STORY_PLATFORM_PIXVERSE:
                seg_mode = PIXVERSE_DEFAULT_MODE
            elif seg_plat == STORY_PLATFORM_DOLA:
                seg_mode = DOLA_DEFAULT_MODE
            else:
                seg_mode = ""
            if auto_routed_flow:
                seg_input_source = "keyframes"
                seg_model = story_flow_model
            else:
                seg_input_source = str(seg.get("input_source") or (DOLA_DEFAULT_INPUT_SOURCE if seg_plat == STORY_PLATFORM_DOLA else "keyframes")).strip().lower()
                if seg_input_source not in ("assets", "keyframes"):
                    seg_input_source = DOLA_DEFAULT_INPUT_SOURCE if seg_plat == STORY_PLATFORM_DOLA else "keyframes"
                seg_model = str(seg.get("model") or "").strip() or (
                    story_flow_model if seg_plat == STORY_PLATFORM_FLOW
                    else (PIXVERSE_DEFAULT_MODEL if seg_plat == STORY_PLATFORM_PIXVERSE
                    else (DOLA_DEFAULT_MODEL if seg_plat == STORY_PLATFORM_DOLA
                    else ("muse_10s" if seg_plat == STORY_PLATFORM_MUSE else "")))
                )
            if seg_plat == STORY_PLATFORM_FLOW and ConfigManager.is_omni_1_1_model(seg_model):
                seg_model = DEFAULT_FLOW_STORY_MODEL
            if seg_plat == STORY_PLATFORM_MUSE:
                dur = clamp_duration(
                    seg.get("duration", MUSE_DEFAULT_DURATION),
                    lo=MUSE_MIN_DURATION,
                    hi=MUSE_MAX_DURATION,
                    default=MUSE_DEFAULT_DURATION,
                )
                eff_dur = dur
            elif seg_plat == STORY_PLATFORM_PIXVERSE:
                dur = PIXVERSE_DEFAULT_DURATION
                eff_dur = PIXVERSE_DEFAULT_DURATION
            elif seg_plat == STORY_PLATFORM_DOLA:
                dur = clamp_duration(
                    seg.get("duration", DOLA_DEFAULT_DURATION),
                    lo=DOLA_MIN_DURATION,
                    hi=DOLA_MAX_DURATION,
                    default=DOLA_DEFAULT_DURATION,
                )
                eff_dur = dur
            else:
                dur_lo = 3 if seg_plat == STORY_PLATFORM_FLOW else 4
                dur_hi = 15
                dur = clamp_duration(seg.get("duration", 10), lo=dur_lo, hi=dur_hi, default=10) if seg.get("duration") is not None else None
                eff_dur = dur if dur is not None else 10
            seg_dir_name = sanitize_filename_part(seg_raw_name, fallback="SEG")
            if dur is not None and f"_{dur}s_" not in seg_dir_name and not seg_dir_name.endswith(f"_{dur}s"):
                seg_dir_name = f"{seg_dir_name}_{dur}s"
            seg_dir = proj_dir / seg_dir_name
            if auto_routed_flow:
                oral_auto_routed_to_flow.append(seg_dir.name)

            if "image_paths" in seg and seg["image_paths"] is not None:
                img_paths = list(seg["image_paths"])
                c_res = validate_segment_engine_constraints(
                    seg_plat,
                    eff_dur,
                    len(img_paths),
                    model=seg_model,
                    mode=(seg_mode if seg_plat in (STORY_PLATFORM_FLOW, STORY_PLATFORM_COLAB_H3, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_DOLA) else None),
                    prompt_text=seg_prompt_text,
                )
                if not c_res["ok"]:
                    raise ValueError(f"分镜 {seg_dir_name}: {c_res['warning']}")
                seg_dir.mkdir(parents=True, exist_ok=True)
                is_flow_frames = (seg_plat == STORY_PLATFORM_FLOW and seg_mode == "VIDEO_FRAMES")
                # Clear existing images only if explicitly replacing image_paths
                for old_f in list(seg_dir.iterdir()):
                    if old_f.is_file() and old_f.suffix.lower() in STORY_IMAGE_EXTS:
                        if is_flow_frames or old_f.name.lower().startswith(("@image", "@图片")):
                            old_f.unlink()
                for idx, ip in enumerate(img_paths, start=1):
                    src = Path(str(ip))
                    if not src.is_file():
                        raise ValueError(f"分镜 {seg_dir_name} 参考图不存在: {ip}")
                    if src.suffix.lower() not in STORY_IMAGE_EXTS:
                        raise ValueError(f"不支持的分镜图片格式: {src.suffix}")
                    base_name = src.name
                    if is_flow_frames:
                        # 首尾帧单首帧模式保留干净原始文件名（如 K1.png），不强加 @image1_ 前缀
                        target_name = base_name
                    elif base_name.lower().startswith(("@image", "@图片")):
                        # Strip old @imageN_ prefix to ensure strict continuous @image1..@imageN
                        parts = base_name.split("_", 1)
                        tail = parts[1] if len(parts) == 2 else base_name
                        target_name = f"@image{idx}_{tail}"
                    else:
                        target_name = f"@image{idx}_{base_name}"
                    dst = seg_dir / target_name
                    if src.resolve() != dst.resolve():
                        shutil.copy2(src, dst)
            else:
                seg_dir.mkdir(parents=True, exist_ok=True)

            if raw_seg_plat or dur is not None or seg.get("model") or seg_mode or seg_plat in (STORY_PLATFORM_DOLA, STORY_PLATFORM_MUSE):
                ov = seg_ovs.setdefault(seg_dir.name, {})
                if not isinstance(ov, dict):
                    ov = {}
                    seg_ovs[seg_dir.name] = ov
                if raw_seg_plat:
                    ov["platform"] = seg_plat
                if seg_plat in (STORY_PLATFORM_FLOW, STORY_PLATFORM_COLAB_H3, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_DOLA) and seg_mode:
                    ov["mode"] = seg_mode
                if seg_plat == STORY_PLATFORM_DOLA or (seg_plat == STORY_PLATFORM_MUSE and seg.get("input_source")):
                    ov["input_source"] = seg_input_source
                elif auto_routed_flow:
                    ov["input_source"] = "keyframes"
                if dur is not None:
                    ov["duration"] = dur
                if auto_routed_flow:
                    ov["model"] = seg_model
                elif seg.get("model"):
                    ov["model"] = str(seg["model"]).strip()

            if "prompt" in seg and seg["prompt"] is not None:
                save_segment_prompt(seg_dir, str(seg["prompt"]))

            if "readme" in seg and seg["readme"] is not None:
                (seg_dir / "读取说明.md").write_text(str(seg["readme"]), encoding="utf-8")

        save_project_meta(proj_dir, meta)

        # 自动绑定或继承主唱歌曲资产（唱歌剧情模式）：若显式传入 song_asset 或同名 GPT 项目已挂载 song_asset，
        # 直接在 edit_notes.json 中配置 bgm_config.mode="song_lead"，合并成片时自动把原唱印为主音轨！
        eff_song_asset = None
        try:
            from models.gpt_image_model import GptImageModel
            if isinstance(song_asset, dict) and str(song_asset.get("path") or song_asset.get("audio_path") or "").strip():
                eff_song_asset = GptImageModel.normalize_song_asset(song_asset)
            else:
                gm = self._gim()
                cand = gm.get_project_song_asset(clean_name) or gm.get_project_song_asset(project_name)
                if cand and cand.get("path"):
                    eff_song_asset = cand
        except Exception:
            eff_song_asset = None

        song_asset_bound = False
        if eff_song_asset and eff_song_asset.get("path"):
            try:
                notes = load_project_edit_notes(proj_dir, proj_dir.name)
                notes["bgm_config"] = normalize_bgm_config({
                    "mode": "song_lead",
                    "bgm_path": eff_song_asset["path"],
                    "bgm_title": eff_song_asset.get("title") or Path(eff_song_asset["path"]).stem,
                    "volume": 1.0,
                    "ducking": False,
                    "fade_in_s": 0.15,
                    "fade_out_s": 0.8,
                    "song_start_s": eff_song_asset.get("start_s", 0.0),
                    "song_end_s": eff_song_asset.get("end_s"),
                    "song_duration_s": eff_song_asset.get("duration_s", 0.0),
                    "song_mute_original": eff_song_asset.get("mute_original_audio", True),
                    "song_orig_volume": eff_song_asset.get("orig_ambient_volume", 0.0),
                    "song_lyrics": eff_song_asset.get("lyrics", ""),
                })
                save_project_edit_notes(proj_dir, notes)
                song_asset_bound = True
            except Exception:
                song_asset_bound = False

        scanned = scan_story_project(proj_dir, default_flow_model=story_flow_model)
        notified = self._notify("story_changed", {"story_root_dir": str(root_p.resolve()), "project_dir": scanned["dir"]})
        scanned["gui_notified"] = notified
        scanned["song_asset_bound"] = song_asset_bound
        if song_asset_bound and eff_song_asset:
            scanned["song_asset"] = eff_song_asset
        if oral_auto_routed_to_flow:
            scanned["oral_auto_routed_to_flow"] = oral_auto_routed_to_flow
        if oral_routing_warnings:
            scanned["warnings"] = list(scanned.get("warnings") or []) + oral_routing_warnings
        return scanned

    def set_story_segment_engines(
        self,
        project_name_or_dir: str,
        *,
        story_root_dir: str = "",
        default_platform: str = "",
        flow_mode: str = "",
        apply_all: bool = False,
        segment_updates: list[dict] | None = None,
    ) -> dict:
        cm = self._cm()
        story_flow_model = getattr(cm, "story_flow_model", DEFAULT_FLOW_STORY_MODEL)
        proj_dir = self._resolve_story_project_dir(project_name_or_dir, story_root_dir=story_root_dir)
        proj_before = scan_story_project(proj_dir, default_flow_model=story_flow_model)
        segs_by_name = {s["name"]: s for s in (proj_before.get("segments") or [])}
        norm_top_flow_mode = normalize_flow_story_mode(flow_mode, DEFAULT_FLOW_STORY_MODE) if str(flow_mode or "").strip() else ""

        if apply_all and str(default_platform or "").strip():
            norm_all = normalize_story_platform(default_platform)
            all_mode = ""
            if norm_all == STORY_PLATFORM_FLOW:
                all_mode = norm_top_flow_mode
            elif norm_all == STORY_PLATFORM_COLAB_H3:
                all_mode = normalize_colab_h3_mode(flow_mode, DEFAULT_COLAB_H3_MODE) if str(flow_mode or "").strip() else DEFAULT_COLAB_H3_MODE
            set_story_segment_engine(
                proj_dir,
                None,
                norm_all,
                mode=all_mode,
                apply_all=True,
            )
        elif str(default_platform or "").strip() or norm_top_flow_mode:
            meta = load_project_meta(proj_dir)
            if str(default_platform or "").strip():
                meta["default_platform"] = normalize_story_platform(default_platform)
            if norm_top_flow_mode and str(flow_mode or "").strip().upper() in ("VIDEO_FRAMES", "VIDEO_REFERENCES"):
                meta["flow_mode"] = norm_top_flow_mode
            save_project_meta(proj_dir, meta)

        updated_segments = []
        warnings = []
        for upd in (segment_updates or []):
            if not isinstance(upd, dict):
                continue
            raw_seg = str(upd.get("segment_name") or upd.get("name") or "").strip()
            if not raw_seg:
                raise ValueError("segment_updates 每项必须包含 segment_name。")
            matched_seg = segs_by_name.get(raw_seg)
            if matched_seg is None:
                matched_seg = next(
                    (s for s in (proj_before.get("segments") or []) if raw_seg in s.get("name", "") or s.get("clean_stem") == raw_seg),
                    None,
                )
            target_name = matched_seg["name"] if matched_seg else raw_seg
            seg_plat = normalize_story_platform(
                upd.get("platform"),
                default_platform or (matched_seg or {}).get("platform") or STORY_PLATFORM_RUNNINGHUB,
            )
            raw_upd_mode = str(upd.get("mode") or "").strip()
            if seg_plat == STORY_PLATFORM_FLOW:
                eff_mode = normalize_flow_story_mode(
                    raw_upd_mode,
                    norm_top_flow_mode or (matched_seg or {}).get("flow_mode") or DEFAULT_FLOW_STORY_MODE,
                )
            elif seg_plat == STORY_PLATFORM_COLAB_H3:
                eff_mode = normalize_colab_h3_mode(
                    raw_upd_mode,
                    (matched_seg or {}).get("colab_mode") or DEFAULT_COLAB_H3_MODE,
                )
            elif seg_plat == STORY_PLATFORM_PIXVERSE:
                eff_mode = PIXVERSE_DEFAULT_MODE
            elif seg_plat == STORY_PLATFORM_DOLA:
                eff_mode = DOLA_DEFAULT_MODE
            else:
                eff_mode = ""
            dur_val = upd.get("duration")
            if seg_plat == STORY_PLATFORM_MUSE:
                raw_muse_dur = dur_val if dur_val is not None else ((matched_seg or {}).get("duration") or MUSE_DEFAULT_DURATION)
                eff_dur = clamp_duration(
                    raw_muse_dur,
                    lo=MUSE_MIN_DURATION,
                    hi=MUSE_MAX_DURATION,
                    default=MUSE_DEFAULT_DURATION,
                )
                if dur_val is not None:
                    dur_val = eff_dur
            elif seg_plat == STORY_PLATFORM_PIXVERSE:
                eff_dur = PIXVERSE_DEFAULT_DURATION
                dur_val = PIXVERSE_DEFAULT_DURATION
            elif seg_plat == STORY_PLATFORM_DOLA:
                raw_dola_dur = dur_val if dur_val is not None else ((matched_seg or {}).get("duration") or DOLA_DEFAULT_DURATION)
                eff_dur = clamp_duration(
                    raw_dola_dur,
                    lo=DOLA_MIN_DURATION,
                    hi=DOLA_MAX_DURATION,
                    default=DOLA_DEFAULT_DURATION,
                )
                if dur_val is not None:
                    dur_val = eff_dur
            else:
                eff_dur = int(dur_val) if dur_val is not None else int((matched_seg or {}).get("duration") or 10)
            img_cnt = len((matched_seg or {}).get("images") or [])
            upd_model = str(upd.get("model") or "").strip()
            upd_input_src = str(upd.get("input_source") or (DOLA_DEFAULT_INPUT_SOURCE if seg_plat == STORY_PLATFORM_DOLA else "")).strip().lower()
            if seg_plat == STORY_PLATFORM_FLOW and ConfigManager.is_omni_1_1_model(upd_model):
                upd_model = DEFAULT_FLOW_STORY_MODEL
            eff_model = upd_model or (story_flow_model if seg_plat == STORY_PLATFORM_FLOW else "")
            c_res = validate_segment_engine_constraints(
                seg_plat,
                eff_dur,
                img_cnt,
                model=eff_model,
                mode=(eff_mode if seg_plat in (STORY_PLATFORM_FLOW, STORY_PLATFORM_COLAB_H3, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_DOLA) else None),
                prompt_text=str((matched_seg or {}).get("prompt") or ""),
            )
            if not c_res["ok"]:
                raise ValueError(f"分镜 {target_name}: {c_res['warning']}")
            set_story_segment_engine(
                proj_dir,
                target_name,
                seg_plat,
                duration=(int(dur_val) if dur_val is not None else None),
                model=upd_model,
                mode=(eff_mode if seg_plat in (STORY_PLATFORM_FLOW, STORY_PLATFORM_COLAB_H3, STORY_PLATFORM_PIXVERSE, STORY_PLATFORM_DOLA) else ""),
                input_source=upd_input_src,
                apply_all=False,
            )
            updated_segments.append(target_name)

        scanned = scan_story_project(proj_dir, default_flow_model=story_flow_model)
        for s in (scanned.get("segments") or []):
            if s.get("engine_warning"):
                warnings.append({"segment_name": s["name"], "warning": s["engine_warning"], "can_upgrade_10s": s.get("engine_can_upgrade_10s", False)})
        notified = self._notify("story_changed", {"story_root_dir": str(proj_dir.parent), "project_dir": scanned["dir"]})
        return {
            "ok": True,
            "project_name": scanned["name"],
            "project_dir": scanned["dir"],
            "default_platform": (scanned.get("meta") or {}).get("default_platform", STORY_PLATFORM_RUNNINGHUB),
            "updated_segments": updated_segments,
            "warnings": warnings,
            "segments": scanned.get("segments") or [],
            "gui_notified": notified,
        }

    def _resolve_story_project_dir(self, project_name_or_dir: str, story_root_dir: str = "") -> Path:
        cm = self._cm()
        root_str = str(story_root_dir or getattr(cm, "story_root_dir", "") or "").strip()
        target = str(project_name_or_dir or "").strip()
        if not target:
            raise ValueError("project_name_or_dir 不能为空。")

        cand = Path(target)
        if cand.is_dir():
            return cand.resolve()
        if root_str and Path(root_str).is_dir():
            for p in scan_story_root(Path(root_str)):
                if p["name"] == target or Path(p["dir"]).name == target:
                    return Path(p["dir"]).resolve()
        raise ValueError(f"未找到故事项目: {target}")

    def get_story_review_notes(self, project_name_or_dir: str, story_root_dir: str = "") -> dict:
        proj_dir = self._resolve_story_project_dir(project_name_or_dir, story_root_dir=story_root_dir)
        proj = scan_story_project(proj_dir)
        notes = load_project_edit_notes(proj_dir, proj["name"])
        global_edit_rules = load_global_edit_rules(self.data_dir, include_meta=True)
        summary = get_project_review_summary(proj, notes)
        out_md, brief_text = export_ai_edit_brief(
            proj,
            notes_data=notes,
            global_edit_rules=global_edit_rules,
        )
        return {
            "project_name": proj["name"],
            "project_dir": proj["dir"],
            "stage": summary["stage"],
            "can_enter_editing": summary["can_enter_editing"],
            "has_rework": summary["has_rework"],
            "rework_dir": summary["rework_dir"],
            "rework_segments": summary["rework_segments"],
            "edit_segments": summary["edit_segments"],
            "asset_notes": summary["asset_notes"],
            "global_edit_rules": global_edit_rules,
            "bgm_config": summary["bgm_config"],
            "bgm_track_budget": summary["bgm_track_budget"],
            "final_review": summary["final_review"],
            "latest_merged_video": proj.get("ai_merged_info") or {},
            "brief_md_path": str(out_md),
            "suggested_merged_output": str((proj_dir / "merged" / f"{proj['name']}_AI精剪成片.mp4").resolve()),
            "notes_data": notes,
            "ai_edit_brief": brief_text,
        }

    # ── AI Fast Edit Engine & Global Edit Rules ───────
    def get_edit_rules(self) -> dict:
        rules = load_global_edit_rules(self.data_dir, include_meta=True)
        try:
            enc_info = detect_best_h264_encoder(prefer_hw=bool(rules.get("hw_accel_enabled", True)))
        except Exception:
            enc_info = {"encoder": "libx264", "hw_accelerated": False, "tried": []}
        return {
            "ok": True,
            **rules,
            "detected_encoder": enc_info,
        }

    def submit_story_edit_plan(
        self,
        edit_plan: dict,
        project_name_or_dir: str = "",
        story_root_dir: str = "",
    ) -> dict:
        if not isinstance(edit_plan, dict):
            raise ValueError("edit_plan 必须是 JSON 对象。")
        plan = dict(edit_plan)
        raw_proj = str(project_name_or_dir or plan.get("project_dir") or plan.get("project_name") or "").strip()
        if raw_proj:
            cand = Path(raw_proj)
            if cand.is_dir():
                plan["project_dir"] = str(cand.resolve())
            else:
                try:
                    resolved_dir = self._resolve_story_project_dir(raw_proj, story_root_dir=story_root_dir)
                    plan["project_dir"] = str(resolved_dir)
                except ValueError:
                    if not plan.get("output_path"):
                        raise

        global_rules = load_global_edit_rules(self.data_dir)
        job = self._edit_mgr().submit_job(plan, global_rules=global_rules)
        gui_notified = self._notify("story_edit_progress", job)
        return {
            "ok": True,
            "job_id": job["job_id"],
            "status": job["status"],
            "project_name": job["project_name"],
            "project_dir": job["project_dir"],
            "output_path": job["output_path"],
            "summary_path": job["summary_path"],
            "encoder": job["encoder"],
            "hw_accelerated": job["hw_accelerated"],
            "total_clips": job["total_clips"],
            "gui_notified": gui_notified,
            "job": job,
        }

    def get_story_edit_job(
        self,
        job_id: str = "",
        project_name_or_dir: str = "",
        story_root_dir: str = "",
    ) -> dict:
        mgr = self._edit_mgr()
        jid = str(job_id or "").strip()
        job = None
        if jid:
            job = mgr.get_job(jid)
        elif str(project_name_or_dir or "").strip():
            proj_dir = self._resolve_story_project_dir(project_name_or_dir, story_root_dir=story_root_dir)
            job = mgr.get_latest_job_for_project(proj_dir)
        else:
            raise ValueError("请提供 job_id 或 project_name_or_dir。")

        if job is None:
            raise ValueError(f"未找到剪辑任务: {jid or project_name_or_dir}")
        return {"ok": True, **job}

    def get_story_asset_notes(
        self,
        project_name_or_dir: str = "",
        story_root_dir: str = "",
        include_all_assets: bool = False,
    ) -> dict:
        cm = self._cm()
        root_str = str(story_root_dir or getattr(cm, "story_root_dir", "") or "").strip()
        target = str(project_name_or_dir or "").strip()

        if target:
            proj_dir = self._resolve_story_project_dir(target, story_root_dir=root_str)
            proj = scan_story_project(proj_dir)
            notes = load_project_edit_notes(proj_dir, proj["name"])
            out_md, brief_text = export_project_asset_brief(proj, notes_data=notes)
            asset_notes_map = notes.get("asset_notes") or {}
            assets = scan_project_assets(proj_dir, segments=proj.get("segments")) if include_all_assets else []
            return {
                "mode": "single",
                "project_name": proj["name"],
                "project_dir": proj["dir"],
                "asset_notes": list(asset_notes_map.values()),
                "asset_notes_count": len(asset_notes_map),
                "all_assets": assets if include_all_assets else None,
                "brief_md_path": str(out_md),
                "ai_asset_brief": brief_text,
            }

        if not root_str or not Path(root_str).is_dir():
            raise ValueError("请先配置有效故事根目录，或传入具体的 project_name_or_dir。")

        root_path = Path(root_str).resolve()
        all_projects = scan_story_root(root_path)
        pairs: list[tuple[dict, dict]] = []
        proj_entries: list[dict] = []
        total_remarked_assets = 0

        for proj in all_projects:
            notes = load_project_edit_notes(proj["dir"], proj["name"])
            an_map = notes.get("asset_notes") or {}
            pairs.append((proj, notes))
            if an_map or include_all_assets:
                total_remarked_assets += len(an_map)
                item = {
                    "project_name": proj["name"],
                    "project_dir": proj["dir"],
                    "asset_notes_count": len(an_map),
                    "asset_notes": list(an_map.values()),
                }
                if include_all_assets:
                    item["all_assets"] = scan_project_assets(proj["dir"], segments=proj.get("segments"))
                proj_entries.append(item)

        out_md, brief_text = export_batch_asset_brief(root_path, pairs)
        return {
            "mode": "batch",
            "story_root_dir": str(root_path),
            "total_projects_scanned": len(all_projects),
            "total_projects_with_notes": sum(1 for _, n in pairs if (n.get("asset_notes") or {})),
            "total_remarked_assets": total_remarked_assets,
            "projects": proj_entries,
            "brief_md_path": str(out_md),
            "ai_asset_brief": brief_text,
        }

    def _gim(self) -> GptImageModel:
        return GptImageModel(self.data_dir)

    # ── GPT 生图任务管理 ─────────────────────────────
    def list_gpt_image_tasks(
        self,
        status: str = "",
        project_name: str = "",
        stage: str = "",
    ) -> dict:
        from models.gpt_image_model import (
            DEFAULT_PROJECT_NAME,
            GPT_STAGE_ASSETS,
            GPT_STAGE_KEYFRAMES,
            normalize_gpt_stage,
        )

        gm = self._gim()
        gm.sync_disk_slots(project_name=str(project_name or "").strip())
        st_filter = str(status or "").strip().lower()
        if st_filter == "done":
            st_filter = "success"
        proj_filter = str(project_name or "").strip()
        stage_filter = normalize_gpt_stage(stage) if str(stage or "").strip() else ""

        filtered_tasks: list[dict] = []
        for t in gm.tasks:
            t_status = str(t.get("status") or "pending").lower()
            t_proj = str(t.get("project_name") or DEFAULT_PROJECT_NAME).strip()
            t_stage = normalize_gpt_stage(t.get("stage"))
            if st_filter and t_status != st_filter:
                continue
            if proj_filter and t_proj != proj_filter:
                continue
            if stage_filter and t_stage != stage_filter:
                continue
            t_copy = dict(t)
            existing_files = gm.find_task_existing_files(t)
            t_copy["slot_label"] = gm.get_task_slot_label(t)
            t_copy["resolved_output_dir"] = str(gm.resolve_task_output_dir(t))
            t_copy["existing_files"] = existing_files
            t_copy["file_count"] = len(existing_files)
            t_copy["is_duplicate"] = len(existing_files) >= 2
            filtered_tasks.append(t_copy)

        summary = {}
        for t in gm.tasks:
            s = str(t.get("status") or "pending")
            summary[s] = summary.get(s, 0) + 1

        if proj_filter:
            if stage_filter:
                slot_audit: dict = gm.get_stage_slot_audit(proj_filter, stage_filter)
            else:
                slot_audit = {
                    GPT_STAGE_ASSETS: gm.get_stage_slot_audit(proj_filter, GPT_STAGE_ASSETS),
                    GPT_STAGE_KEYFRAMES: gm.get_stage_slot_audit(proj_filter, GPT_STAGE_KEYFRAMES),
                }
        else:
            slot_audit = {}
            for pn in gm.discover_project_names():
                if stage_filter:
                    slot_audit[pn] = gm.get_stage_slot_audit(pn, stage_filter)
                else:
                    slot_audit[pn] = {
                        GPT_STAGE_ASSETS: gm.get_stage_slot_audit(pn, GPT_STAGE_ASSETS),
                        GPT_STAGE_KEYFRAMES: gm.get_stage_slot_audit(pn, GPT_STAGE_KEYFRAMES),
                    }

        return {
            "total": len(gm.tasks),
            "filtered": len(filtered_tasks),
            "projects_root_dir": gm.projects_root_dir,
            "output_dir": gm.output_dir,
            "summary": summary,
            "slot_audit": slot_audit,
            "projects_summary": gm.list_projects_summary(),
            "settings": dict(gm.settings),
            "today_anomalies": gm.list_today_anomalies(),
            "tasks": filtered_tasks,
        }

    def add_gpt_image_tasks(
        self,
        tasks: list[dict] | None = None,
        project_name: str = "",
        stage: str = "",
        projects_root_dir: str = "",
        default_output_dir: str = "",
        clear_existing: bool = False,
        manifest_path: str = "",
    ) -> dict:
        resolved_tasks: list[dict] = list(tasks or [])
        mpath_str = str(manifest_path or "").strip().strip('"').strip("'")
        eff_proj = str(project_name or "").strip()
        eff_stage = str(stage or "").strip()

        if mpath_str:
            mp = Path(mpath_str)
            if not mp.is_file():
                raise FileNotFoundError(f"manifest_path 文件不存在: {mp}")
            raw_obj = json.loads(mp.read_text(encoding="utf-8"))
            if isinstance(raw_obj, dict):
                raw_list = raw_obj.get("tasks") or raw_obj.get("items") or []
                if not eff_proj:
                    eff_proj = str(raw_obj.get("project_name") or "").strip()
                if not eff_stage:
                    eff_stage = str(raw_obj.get("stage") or raw_obj.get("batch") or "").strip()
            elif isinstance(raw_obj, list):
                raw_list = raw_obj
            else:
                raise ValueError("manifest_path JSON 顶层必须是包含 tasks 列表的对象或任务数组。")

            if not eff_stage:
                low_name = mp.name.lower()
                if "keyframe" in low_name or "batch2" in low_name:
                    eff_stage = "keyframes"
                elif "asset" in low_name or "batch1" in low_name:
                    eff_stage = "assets"
            if not eff_proj and mp.parent.name == "04_FlowCue任务单":
                eff_proj = mp.parent.parent.name

            for raw_item in raw_list:
                if not isinstance(raw_item, dict):
                    continue
                t_name = str(
                    raw_item.get("name") or raw_item.get("task_id") or raw_item.get("task_name") or raw_item.get("title") or ""
                ).strip()
                t_prompt = str(raw_item.get("prompt") or raw_item.get("description") or "").strip()
                if not t_name or not t_prompt:
                    continue
                t_imgs = (
                    raw_item.get("images")
                    if "images" in raw_item
                    else (
                        raw_item.get("image_paths")
                        if "image_paths" in raw_item
                        else raw_item.get("reference_images")
                    )
                )
                mapped = {
                    "name": t_name,
                    "prompt": t_prompt,
                    "images": t_imgs or [],
                    "size": str(raw_item.get("size") or raw_item.get("aspect_ratio") or "").strip(),
                }
                if raw_item.get("project_name") or raw_item.get("project"):
                    mapped["project_name"] = str(raw_item.get("project_name") or raw_item.get("project")).strip()
                if raw_item.get("stage"):
                    mapped["stage"] = str(raw_item.get("stage")).strip()
                if raw_item.get("output_dir"):
                    mapped["output_dir"] = str(raw_item.get("output_dir")).strip()
                if raw_item.get("output_filename"):
                    mapped["output_filename"] = str(raw_item.get("output_filename")).strip()
                resolved_tasks.append(mapped)

        if not resolved_tasks:
            raise ValueError("tasks 必须是非空任务列表，或提供有效的 manifest_path JSON 任务单路径。")

        gm = self._gim()
        if str(projects_root_dir or "").strip():
            gm.set_projects_root_dir(str(projects_root_dir).strip())
        if str(default_output_dir or "").strip():
            gm.set_output_dir(str(default_output_dir).strip())
        before = len(gm.tasks)
        added_items = gm.add_tasks(
            resolved_tasks,
            replace_existing=bool(clear_existing),
            default_project_name=eff_proj,
            default_stage=eff_stage,
        )
        added = len(added_items)
        if added <= 0 and not clear_existing:
            raise ValueError("未添加任何有效任务（每条任务均需包含非空 name 与 prompt）。")
        # Return compact summaries when bulk-importing via manifest_path so MCP responses stay concise
        if mpath_str and added > 20:
            enriched = [
                {
                    "id": it.get("id"),
                    "name": it.get("name"),
                    "output_filename": it.get("output_filename"),
                    "stage": it.get("stage"),
                    "status": it.get("status"),
                }
                for it in added_items
            ]
        else:
            enriched = []
            for it in added_items:
                c = dict(it)
                c["resolved_output_dir"] = str(gm.resolve_task_output_dir(it))
                enriched.append(c)
        notified = self._notify("gpt_images_changed", {"added": added, "total": len(gm.tasks)})
        return {
            "ok": True,
            "added": added,
            "previous_total": before,
            "total": len(gm.tasks),
            "project_name": eff_proj,
            "stage": eff_stage,
            "manifest_path": mpath_str,
            "projects_root_dir": gm.projects_root_dir,
            "output_dir": gm.output_dir,
            "tasks": enriched,
            "gui_notified": notified,
        }

    def update_gpt_image_task(
        self,
        task_id: str,
        name: str | None = None,
        prompt: str | None = None,
        size: str | None = None,
        image_paths: list[str] | None = None,
        project_name: str | None = None,
        stage: str | None = None,
        output_dir: str | None = None,
        output_filename: str | None = None,
        status: str | None = None,
        review_status: str | None = None,
        review_note: str | None = None,
    ) -> dict:
        gm = self._gim()
        fields = {}
        if name is not None:
            fields["name"] = str(name).strip()
        if prompt is not None:
            fields["prompt"] = str(prompt).strip()
        if size is not None:
            fields["size"] = str(size).strip()
        if image_paths is not None:
            fields["images"] = [str(p).strip() for p in list(image_paths) if str(p).strip()]
        if project_name is not None:
            fields["project_name"] = str(project_name).strip()
        if stage is not None:
            fields["stage"] = str(stage).strip()
        if output_dir is not None:
            fields["output_dir"] = str(output_dir).strip()
        if output_filename is not None:
            fields["output_filename"] = str(output_filename).strip()
        if status is not None:
            st = str(status).strip().lower()
            if st == "done":
                st = "success"
            fields["status"] = st
        if review_status is not None:
            fields["review_status"] = str(review_status).strip()
        if review_note is not None:
            fields["review_note"] = str(review_note).strip()
        updated = gm.update_task(str(task_id or "").strip(), **fields)
        if not updated:
            raise ValueError(f"未找到 GPT 生图任务: {task_id}")
        notified = self._notify("gpt_images_changed", {"task_id": updated["id"]})
        return {"ok": True, "task": updated, "gui_notified": notified}

    def delete_gpt_image_tasks(
        self,
        task_ids: list[str] | None = None,
        clear_all: bool = False,
        project_name: str = "",
        stage: str = "",
    ) -> dict:
        gm = self._gim()
        if clear_all:
            removed = gm.delete_tasks(mode="all")
        elif str(project_name or "").strip() and str(stage or "").strip():
            removed = gm.delete_tasks(mode="stage", project_name=project_name, stage=stage)
        elif str(project_name or "").strip():
            removed = gm.delete_tasks(mode="project", project_name=project_name)
        else:
            removed = gm.delete_tasks(list(task_ids or []), mode="ids")
        notified = self._notify("gpt_images_changed", {"removed": removed, "total": len(gm.tasks)})
        return {"ok": True, "removed": removed, "total": len(gm.tasks), "gui_notified": notified}

    def set_gpt_image_settings(
        self,
        projects_root_dir: str | None = None,
        default_output_dir: str | None = None,
        max_tasks_per_account: int | None = None,
        batch_concurrency: int | None = None,
        task_timeout_sec: int | None = None,
        collage_over_3: bool | None = None,
        auto_nudge: bool | None = None,
        web_search: bool | None = None,
        browser_group: str | None = None,
        clear_today_anomalies: bool = False,
    ) -> dict:
        gm = self._gim()
        if projects_root_dir is not None and str(projects_root_dir).strip():
            gm.set_projects_root_dir(str(projects_root_dir).strip())
        if default_output_dir is not None and str(default_output_dir).strip():
            gm.set_output_dir(str(default_output_dir).strip())
        updates = {}
        if max_tasks_per_account is not None:
            updates["max_tasks_per_account"] = int(max_tasks_per_account)
        if batch_concurrency is not None:
            updates["batch_concurrency"] = int(batch_concurrency)
        if task_timeout_sec is not None:
            updates["task_timeout_sec"] = int(task_timeout_sec)
        if collage_over_3 is not None:
            updates["auto_collage_over_3"] = bool(collage_over_3)
        if auto_nudge is not None:
            updates["auto_nudge"] = bool(auto_nudge)
        if web_search is not None:
            updates["web_search"] = bool(web_search)
        if browser_group is not None:
            updates["browser_group"] = str(browser_group).strip() or "__ALL__"
        settings = gm.update_settings(**updates) if updates else dict(gm.settings)
        cleared_anomalies = gm.clear_today_anomalies() if clear_today_anomalies else 0
        notified = self._notify("gpt_images_changed", {"settings": settings})
        return {
            "ok": True,
            "projects_root_dir": gm.projects_root_dir,
            "output_dir": gm.output_dir,
            "settings": settings,
            "cleared_anomalies": cleared_anomalies,
            "today_anomalies": gm.list_today_anomalies(),
            "gui_notified": notified,
        }

    def get_gpt_image_review_notes(self, project_name: str = "", stage: str = "") -> dict:
        gm = self._gim()
        gm.sync_disk_slots()
        res = gm.build_review_brief(project_name=str(project_name or "").strip(), stage=str(stage or "").strip())
        cnt = int(res.get("count") or 0)
        project_note_cnt = int(res.get("project_note_count") or 0)
        rework_cnt = int(res.get("rework_count") or 0)
        insert_cnt = int(res.get("insert_count") or 0)
        deleted_cnt = int(res.get("deleted_count") or 0)
        empty_cnt = int(res.get("empty_slot_count") or 0)
        brief_txt = str(res.get("ai_rework_brief") or "")
        return {
            "ok": True,
            "projects_root_dir": gm.projects_root_dir,
            "project_name": str(project_name or "").strip(),
            "stage": str(stage or "").strip(),
            "count": cnt,
            "total_rework": cnt,
            "project_note_count": project_note_cnt,
            "rework_count": rework_cnt,
            "insert_count": insert_cnt,
            "deleted_count": deleted_cnt,
            "empty_slot_count": empty_cnt,
            "projects_count": int(res.get("projects_count") or 0),
            "ai_rework_brief": brief_txt,
            "brief": brief_txt,
            "project_notes": res.get("project_notes") or [],
            "items": res.get("items") or [],
            "inserts": res.get("inserts") or [],
            "deleted": res.get("deleted") or [],
            "empty_slots": res.get("empty_slots") or [],
            "projects_summary": gm.list_projects_summary(),
        }

    def rework_gpt_image_tasks(self, items: list[dict]) -> dict:
        if not isinstance(items, list) or not items:
            raise ValueError("items 必须是非空返修列表。")
        gm = self._gim()
        res = gm.rework_tasks(items)
        notified = self._notify("gpt_images_changed", {"reworked": res.get("reworked_count", 0)})
        return {
            **res,
            "gui_notified": notified,
        }

    def _enrich_intake_with_live_oral_segments(self, intake: dict) -> dict:
        if not isinstance(intake, dict) or not intake:
            return {}
        enriched = dict(intake)
        foreign = str(enriched.get("foreign_script") or "").strip()
        if foreign:
            try:
                cm = self._cm()
                segs = cm.segment_foreign_oral_script(foreign)
                enriched["oral_segments"] = segs
                enriched["oral_segment_count"] = len(segs)
                enriched["oral_rules_summary"] = cm.get_oral_segmentation_summary()
            except Exception:
                pass
        return enriched

    def get_project_intake(self, project_name: str = "") -> dict:
        gm = self._gim()
        pname = str(project_name or "").strip()
        if pname:
            pdir = gm.get_project_dir(pname)
            intake = self._enrich_intake_with_live_oral_segments(gm.load_project_intake(pname))
            ref_path = str(intake.get("ref_video_path") or "").strip()
            default_ref = pdir / "01_剧本与分镜" / "ref_video.mp4"
            if not ref_path and default_ref.is_file():
                ref_path = str(default_ref.resolve())
            sa = gm.normalize_song_asset(intake.get("song_asset"))
            if sa:
                sa["exists"] = os.path.isfile(sa["path"])
            return {
                "ok": True,
                "mode": "single",
                "project_name": pname,
                "project_dir": str(pdir),
                "has_intake": bool(intake),
                "intake": intake,
                "ref_video_path": ref_path,
                "ref_video_exists": bool(ref_path and os.path.isfile(ref_path)),
                "foreign_script": str(intake.get("foreign_script") or ""),
                "oral_segments": list(intake.get("oral_segments") or []),
                "keyframe_ref_url": str(intake.get("keyframe_ref_url") or ""),
                "song_asset": sa,
            }

        items: list[dict] = []
        for pn in gm.discover_project_names():
            intake = self._enrich_intake_with_live_oral_segments(gm.load_project_intake(pn))
            pdir = gm.get_project_dir(pn)
            default_ref = pdir / "01_剧本与分镜" / "ref_video.mp4"
            ref_path = str(intake.get("ref_video_path") or "").strip() or (
                str(default_ref.resolve()) if default_ref.is_file() else ""
            )
            items.append({
                "project_name": pn,
                "project_dir": str(pdir),
                "has_intake": bool(intake),
                "intake": intake,
                "ref_video_path": ref_path,
                "ref_video_exists": bool(ref_path and os.path.isfile(ref_path)),
                "foreign_script": str(intake.get("foreign_script") or ""),
                "oral_segments": list(intake.get("oral_segments") or []),
                "keyframe_ref_url": str(intake.get("keyframe_ref_url") or ""),
            })
        return {
            "ok": True,
            "mode": "all",
            "projects_root_dir": gm.projects_root_dir,
            "count": len(items),
            "projects": items,
        }

    def rename_gpt_project(
        self,
        old_project_name: str,
        new_project_name: str = "",
        short_title: str = "",
        date_str: str = "",
    ) -> dict:
        gm = self._gim()
        res = gm.rename_project(
            old_project_name,
            new_project_name=str(new_project_name or "").strip(),
            short_title=str(short_title or "").strip(),
            date_str=str(date_str or "").strip(),
        )
        notified = self._notify(
            "gpt_images_changed",
            {
                "renamed_from": res["old_project_name"],
                "renamed_to": res["new_project_name"],
                "new_project_dir": res["new_project_dir"],
            },
        )
        return {
            **res,
            "gui_notified": notified,
        }

    def download_ref_video(
        self,
        project_name: str = "",
        ref_url: str = "",
        target_dir: str = "",
        force: bool = False,
    ) -> dict:
        from models.agy_config import load_agy_config
        from services.ref_video_downloader import download_reference_video

        gm = self._gim()
        pname = str(project_name or "").strip()
        intake = gm.load_project_intake(pname) if pname else {}
        url_to_dl = str(ref_url or intake.get("ref_url") or "").strip()
        if not url_to_dl:
            raise ValueError("未提供 ref_url，且项目的 project_intake.json 中无参考视频链接。")

        if str(target_dir or "").strip():
            out_dir = Path(str(target_dir).strip())
        elif pname:
            gm.ensure_project_structure(pname)
            out_dir = gm.get_project_dir(pname) / "01_剧本与分镜"
        else:
            raise ValueError("请提供 project_name 或 target_dir。")

        agy_cfg = load_agy_config(self.data_dir)
        res = download_reference_video(
            url_to_dl,
            out_dir,
            cookies_file=agy_cfg.get("ref_download_cookies_file", ""),
            proxy=agy_cfg.get("ref_download_proxy", ""),
            force=bool(force),
        )
        if res.get("ok") and pname:
            gm.save_project_intake(pname, {"ref_video_path": res["video_path"]})
            self._notify("gpt_images_changed", {"project_name": pname, "ref_video_path": res["video_path"]})
        return {
            **res,
            "project_name": pname,
            "target_dir": str(out_dir),
        }

    # ── Creative Atlas (📚 创作图鉴) ─────────────────────────────────────
    def _atlas_model(self):
        from models.creative_atlas_model import CreativeAtlasModel
        cm = self._cm()
        return CreativeAtlasModel(getattr(cm, "atlas_root_dir", "") or "")

    def list_atlas_index(self, category: str = "", stage: str = "", pinned_only: bool = False) -> dict:
        m = self._atlas_model()
        if not m.is_configured():
            return {
                "configured": False,
                "atlas_root_dir": "",
                "categories": m.list_categories(),
                "index": [],
                "message": "尚未配置创作图鉴存储目录，请先在统一设置 -> 目录路径中设置 atlas_root_dir。",
            }
        idx = m.build_compact_index(category=category, stage=stage, pinned_only=bool(pinned_only))
        return {
            "configured": True,
            "atlas_root_dir": str(m.root_dir),
            "categories": m.list_categories(),
            "count": len(idx),
            "index": idx,
        }

    def search_atlas_cards(self, query: str = "", category: str = "", stage: str = "", pinned_only: bool = False, limit: int = 20) -> dict:
        m = self._atlas_model()
        if not m.is_configured():
            return {"configured": False, "cards": []}
        cards = m.list_cards(
            category=category,
            query=query,
            stage=stage,
            pinned_only=bool(pinned_only),
            limit=int(limit or 20),
        )
        compact = [
            {
                "id": c["id"],
                "cli_alias": c.get("cli_alias") or "",
                "pinned": bool(c.get("pinned", False)),
                "use_count": int(c.get("use_count") or 0),
                "title": c["title"],
                "category": c["category"],
                "tags": c.get("tags") or [],
                "summary": c.get("summary") or "",
                "target_stages": c.get("target_stages") or [],
                "cover_abs_path": c.get("cover_abs_path") or "",
                "media_count": len(c.get("media_files") or []),
                "source_url": c.get("source_url") or "",
            }
            for c in cards
        ]
        return {"configured": True, "count": len(compact), "cards": compact}

    def get_atlas_card(self, card_id: str) -> dict:
        m = self._atlas_model()
        if not m.is_configured():
            raise ValueError("创作图鉴路径尚未配置。")
        card = m.resolve_card(card_id)
        if not card:
            raise ValueError(f"未找到图鉴卡牌: {card_id}")
        return {"configured": True, "card": card}

    def save_atlas_card(
        self,
        title: str,
        category: str,
        summary: str,
        core_principles: str,
        prompt_blueprint: str,
        *,
        pitfalls: list[str] | None = None,
        target_stages: list[str] | None = None,
        tags: list[str] | None = None,
        media_paths: list[str] | None = None,
        card_id: str = "",
        source_project: str = "",
        source_url: str = "",
        pinned: bool = False,
        cli_alias: str = "",
    ) -> dict:
        m = self._atlas_model()
        if not m.is_configured():
            raise ValueError("尚未配置「📚 创作图鉴存储目录」，无法保存图鉴卡牌。")
        card = m.save_card(
            {
                "id": card_id,
                "title": title,
                "category": category,
                "summary": summary,
                "core_principles": core_principles,
                "prompt_blueprint": prompt_blueprint,
                "pitfalls": list(pitfalls or []),
                "target_stages": list(target_stages or []),
                "tags": list(tags or []),
                "source_project": source_project,
                "source_url": str(source_url or "").strip(),
                "pinned": bool(pinned),
                "cli_alias": str(cli_alias or "").strip(),
            },
            attach_media_paths=list(media_paths or []),
        )
        notified = self._notify("atlas_changed", {"card_id": card["id"], "category": card["category"]})
        return {"ok": True, "card": card, "gui_notified": notified}

    def set_project_atlas_recipe(
        self,
        project_name: str,
        card_ids: list[str] | None = None,
        *,
        reason: str = "",
        max_cards: int = 3,
    ) -> dict:
        pname = str(project_name or "").strip()
        if not pname:
            raise ValueError("project_name 不能为空。")
        gm = self._gim()
        m = self._atlas_model()
        if not m.is_configured():
            raise ValueError("尚未配置「📚 创作图鉴存储目录」，无法绑定项目图鉴配方。")
        cap = max(1, min(5, int(max_cards if max_cards not in (None, "") else 3)))
        raw_ids = [str(x).strip() for x in (card_ids or []) if str(x).strip()]
        resolved_ids: list[str] = []
        unknown_ids: list[str] = []
        by_cat: dict[str, list[str]] = {}
        seen: set[str] = set()
        for raw_id in raw_ids:
            card = m.resolve_card(raw_id)
            if not card:
                unknown_ids.append(raw_id)
                continue
            real_id = str(card.get("id") or raw_id)
            if real_id in seen:
                continue
            seen.add(real_id)
            resolved_ids.append(real_id)
            cat = str(card.get("category") or "other")
            by_cat.setdefault(cat, []).append(real_id)
        truncated = len(resolved_ids) > cap
        if truncated:
            resolved_ids = resolved_ids[:cap]
            kept = set(resolved_ids)
            by_cat = {cat: [cid for cid in ids if cid in kept] for cat, ids in by_cat.items()}
            by_cat = {cat: ids for cat, ids in by_cat.items() if ids}
        clean_reason = str(reason or "").strip()[:200]
        recipe = {
            "mode": "ai_auto",
            "selected_by": "ai",
            "max_cards": cap,
            "selection_reason": clean_reason,
            "card_ids": resolved_ids,
            "by_category": by_cat,
        }
        saved_path = gm.save_project_intake(pname, {"atlas_recipe": recipe})
        if saved_path is None:
            raise ValueError(f"无法保存项目图鉴配方：{pname}")
        notified = self._notify("gpt_images_changed", {"project_name": pname, "atlas_recipe_updated": True})
        return {
            "ok": True,
            "project_name": pname,
            "atlas_recipe": recipe,
            "unknown_ids": unknown_ids,
            "truncated": truncated,
            "gui_notified": notified,
        }

    # ── Batch Generate（「🚀 批量生成」）CRUD & Directory ─────────
    def _batch_model(self):
        from models.batch_model import BatchProjectModel
        return BatchProjectModel(self.data_dir)

    def _active_base_path_str(self, cm: ConfigManager) -> str:
        active_id = getattr(cm, "active_workspace_id", "")
        for ws in (cm.project_workspaces or []):
            if ws.get("id") == active_id and str(ws.get("base_path") or "").strip():
                return str(ws.get("base_path")).strip()
        return str(getattr(cm, "base_path", "") or "").strip()

    def _format_batch_project(self, bm, proj: dict, *, cm: ConfigManager, include_items: bool = True) -> dict:
        batch_dir = str(getattr(cm, "batch_generate_dir", "") or "").strip()
        fallback_bp = self._active_base_path_str(cm)
        default_model = getattr(cm, "default_video_model", ConfigManager.DEFAULT_VIDEO_MODEL)
        proj_model = ConfigManager.normalize_video_model(proj.get("model"), default=default_model)
        proj_dur = bm.normalize_duration(proj.get("duration", 8), default=8)
        raw_items = proj.get("images") or []
        out = {
            "id": proj.get("id", ""),
            "name": proj.get("name", ""),
            "model": proj_model,
            "duration": proj_dur,
            "aspect_ratio": proj.get("aspect_ratio") or getattr(cm, "batch_default_aspect_ratio", "9:16") or "9:16",
            "resolution": ConfigManager.normalize_video_resolution(
                proj.get("resolution", ""), allow_empty=True, allow_head_rule=True, default=""
            ),
            "head_720p_count": ConfigManager._clamp_int(
                proj.get("head_720p_count", ConfigManager.DEFAULT_HEAD_720P_COUNT),
                0,
                100,
                ConfigManager.DEFAULT_HEAD_720P_COUNT,
            ),
            "points_cost": int(proj.get("points_cost", 50) or 50),
            "output_dir": str(proj.get("output_dir") or "").strip(),
            "template_id": str(proj.get("template_id") or "").strip(),
            "created_at": proj.get("created_at", 0),
            "item_count": len(raw_items),
        }
        if include_items:
            formatted_items = []
            for idx, it in enumerate(raw_items):
                img_p = str(it.get("path") or "").strip()
                eff_model = bm.resolve_item_model(proj, it, default_model=proj_model)
                eff_res = bm.resolve_item_resolution(proj, it, index=idx, config_manager=cm)
                eff_dl = bm.resolve_item_download_path(
                    proj,
                    it,
                    batch_generate_dir=batch_dir,
                    fallback_base_path=fallback_bp,
                    index=idx,
                )
                item_dur = bm.normalize_duration(it.get("duration", proj_dur), default=proj_dur)
                formatted_items.append({
                    "index": idx,
                    "image_path": img_p,
                    "path": img_p,
                    "prompt": str(it.get("prompt") or ""),
                    "duration": item_dur,
                    "model": str(it.get("model") or "").strip(),
                    "effective_model": eff_model,
                    "resolution": ConfigManager.normalize_video_resolution(it.get("resolution", ""), allow_empty=True, default=""),
                    "effective_resolution": eff_res,
                    "points_cost": cm.get_points_for_duration(item_dur, model=eff_model, resolution=eff_res),
                    "download_path": str(it.get("download_path") or "").strip(),
                    "effective_download_path": str(eff_dl),
                    "template_id": str(it.get("template_id") or "").strip(),
                    "image_exists": bool(img_p and Path(img_p).is_file()),
                    "video_exists": bool(eff_dl.is_file() and eff_dl.stat().st_size > 0),
                })
            out["items"] = formatted_items
        return out

    def set_batch_dir(self, batch_generate_dir: str | None = None, batch_browser_download_dir: str | None = None) -> dict:
        cm = self._cm()
        if batch_generate_dir is not None:
            raw = str(batch_generate_dir or "").strip()
            if raw:
                target = Path(raw).expanduser().resolve()
                target.mkdir(parents=True, exist_ok=True)
                cm.batch_generate_dir = str(target)
            else:
                cm.batch_generate_dir = ""
        if batch_browser_download_dir is not None:
            raw_dl = str(batch_browser_download_dir or "").strip()
            if raw_dl:
                target_dl = Path(raw_dl).expanduser().resolve()
                target_dl.mkdir(parents=True, exist_ok=True)
                cm.batch_browser_download_dir = str(target_dl)
            else:
                cm.batch_browser_download_dir = ""
        cm.save()
        notified = self._notify(
            "batch_projects_changed",
            {
                "batch_generate_dir": cm.batch_generate_dir,
                "batch_browser_download_dir": cm.batch_browser_download_dir,
            },
        )
        return {
            "ok": True,
            "batch_generate_dir": cm.batch_generate_dir,
            "exists": bool(cm.batch_generate_dir and Path(cm.batch_generate_dir).is_dir()),
            "batch_browser_download_dir": cm.batch_browser_download_dir,
            "browser_download_exists": bool(cm.batch_browser_download_dir and Path(cm.batch_browser_download_dir).is_dir()),
            "gui_notified": notified,
        }

    def list_batch_projects(self) -> dict:
        cm = self._cm()
        bm = self._batch_model()
        batch_dir = str(getattr(cm, "batch_generate_dir", "") or "").strip()
        batch_dl_dir = str(getattr(cm, "batch_browser_download_dir", "") or "").strip()
        return {
            "batch_generate_dir": batch_dir,
            "batch_generate_dir_exists": bool(batch_dir and Path(batch_dir).is_dir()),
            "batch_browser_download_dir": batch_dl_dir,
            "batch_browser_download_dir_exists": bool(batch_dl_dir and Path(batch_dl_dir).is_dir()),
            "supported_video_models": [
                {"id": m_id, "label": m_lbl, "is_free": ConfigManager.is_free_video_model(m_id)}
                for m_id, m_lbl in ConfigManager.SUPPORTED_VIDEO_MODELS
            ],
            "count": len(bm.projects),
            "projects": [self._format_batch_project(bm, p, cm=cm, include_items=False) for p in bm.projects],
        }

    def get_batch_project(self, project_id_or_name: str) -> dict:
        cm = self._cm()
        bm = self._batch_model()
        proj = bm.get_project(project_id_or_name)
        if not proj:
            raise ValueError(f"未找到批量生成任务: {project_id_or_name}")
        return {
            "batch_generate_dir": str(getattr(cm, "batch_generate_dir", "") or "").strip(),
            "project": self._format_batch_project(bm, proj, cm=cm, include_items=True),
        }

    def create_batch_project(
        self,
        items: list[dict],
        *,
        name: str = "",
        model: str = "",
        duration: int = 8,
        aspect_ratio: str = "9:16",
        resolution: str = "",
        head_720p_count: int = 3,
        points_cost: int = 50,
        output_dir: str = "",
        template_id: str = "",
    ) -> dict:
        if not isinstance(items, list):
            raise ValueError("items 必须是任务数组（每条可包含 image_path/path、prompt、download_path、duration、model、resolution）。")
        cm = self._cm()
        bm = self._batch_model()
        proj = bm.create_project(
            name=str(name or "").strip() or bm.next_default_task_name(),
            images=items,
            model=model or getattr(cm, "default_video_model", ConfigManager.DEFAULT_VIDEO_MODEL),
            duration=duration,
            aspect_ratio=aspect_ratio or getattr(cm, "batch_default_aspect_ratio", "9:16"),
            resolution=resolution,
            head_720p_count=head_720p_count,
            points_cost=points_cost,
            template_id=template_id,
            output_dir=output_dir,
        )
        notified = self._notify("batch_projects_changed", {"project_id": proj["id"]})
        return {
            "ok": True,
            "project": self._format_batch_project(bm, proj, cm=cm, include_items=True),
            "gui_notified": notified,
        }

    def update_batch_project(
        self,
        project_id_or_name: str,
        *,
        name: str | None = None,
        model: str | None = None,
        duration: int | None = None,
        aspect_ratio: str | None = None,
        resolution: str | None = None,
        head_720p_count: int | None = None,
        points_cost: int | None = None,
        output_dir: str | None = None,
        template_id: str | None = None,
        items: list[dict] | None = None,
        append_items: list[dict] | None = None,
        item_updates: list[dict] | None = None,
    ) -> dict:
        cm = self._cm()
        bm = self._batch_model()
        proj = bm.get_project(project_id_or_name)
        if not proj:
            raise ValueError(f"未找到批量生成任务: {project_id_or_name}")

        if name is not None and str(name).strip():
            proj["name"] = str(name).strip()
        if model is not None and str(model).strip():
            proj["model"] = ConfigManager.normalize_video_model(model)
        if duration is not None:
            proj["duration"] = bm.normalize_duration(duration, default=proj.get("duration", 8))
        if aspect_ratio is not None and str(aspect_ratio).strip():
            valid_aspects = {a[0] for a in ConfigManager.SUPPORTED_ASPECT_RATIOS}
            ar = str(aspect_ratio).strip()
            if ar in valid_aspects:
                proj["aspect_ratio"] = ar
        if resolution is not None:
            proj["resolution"] = ConfigManager.normalize_video_resolution(
                resolution, allow_empty=True, allow_head_rule=True, default=""
            )
        if head_720p_count is not None:
            proj["head_720p_count"] = ConfigManager._clamp_int(
                head_720p_count, 0, 100, ConfigManager.DEFAULT_HEAD_720P_COUNT
            )
        if points_cost is not None:
            try:
                proj["points_cost"] = max(1, min(1000, int(points_cost)))
            except (TypeError, ValueError):
                pass
        if output_dir is not None:
            proj["output_dir"] = str(output_dir).strip()
        if template_id is not None:
            proj["template_id"] = str(template_id).strip()

        proj_dur = bm.normalize_duration(proj.get("duration", 8), default=8)
        if items is not None:
            if not isinstance(items, list):
                raise ValueError("items 必须是数组。")
            proj["images"] = [bm.normalize_item(it, default_duration=proj_dur) for it in items]

        if append_items:
            if not isinstance(append_items, list):
                raise ValueError("append_items 必须是数组。")
            cur_list = proj.setdefault("images", [])
            for it in append_items:
                cur_list.append(bm.normalize_item(it, default_duration=proj_dur))

        if item_updates:
            if not isinstance(item_updates, list):
                raise ValueError("item_updates 必须是数组。")
            cur_list = proj.setdefault("images", [])
            for patch in item_updates:
                if not isinstance(patch, dict) or "index" not in patch:
                    continue
                try:
                    idx = int(patch["index"])
                except (TypeError, ValueError):
                    continue
                if not (0 <= idx < len(cur_list)):
                    raise ValueError(f"item_updates 索引越界: {idx}（当前共 {len(cur_list)} 条）")
                row = cur_list[idx]
                if "image_path" in patch or "path" in patch:
                    row["path"] = str(patch.get("image_path") if "image_path" in patch else patch.get("path") or "").strip()
                if "prompt" in patch:
                    row["prompt"] = str(patch.get("prompt") or "")
                if "duration" in patch and patch["duration"] is not None:
                    row["duration"] = bm.normalize_duration(patch["duration"], default=proj_dur)
                if "template_id" in patch:
                    row["template_id"] = str(patch.get("template_id") or "").strip()
                if "model" in patch:
                    raw_m = str(patch.get("model") or "").strip()
                    if raw_m:
                        row["model"] = ConfigManager.normalize_video_model(raw_m)
                    else:
                        row.pop("model", None)
                if "resolution" in patch:
                    r_val = ConfigManager.normalize_video_resolution(
                        patch.get("resolution"), allow_empty=True, allow_head_rule=False, default=""
                    )
                    if r_val:
                        row["resolution"] = r_val
                    else:
                        row.pop("resolution", None)
                if "download_path" in patch or "target_video_path" in patch:
                    raw_dl = str(
                        patch.get("download_path")
                        if "download_path" in patch
                        else patch.get("target_video_path") or ""
                    ).strip()
                    if raw_dl:
                        row["download_path"] = raw_dl
                    else:
                        row.pop("download_path", None)

        bm.save_project(proj)
        notified = self._notify("batch_projects_changed", {"project_id": proj["id"]})
        return {
            "ok": True,
            "project": self._format_batch_project(bm, proj, cm=cm, include_items=True),
            "gui_notified": notified,
        }

    def delete_batch_project(self, project_id_or_name: str) -> dict:
        bm = self._batch_model()
        proj = bm.get_project(project_id_or_name)
        if not proj:
            raise ValueError(f"未找到批量生成任务: {project_id_or_name}")
        pid = proj["id"]
        pname = proj.get("name", "")
        bm.delete_project(pid)
        notified = self._notify("batch_projects_changed", {"deleted_id": pid})
        return {"ok": True, "deleted_id": pid, "deleted_name": pname, "gui_notified": notified}

    # ── Native Quick Review (👁️ 快速审核 + AI 质检回写) ─────────────────────────

    def get_quick_review_items(
        self,
        suite_dirs: list[str] | None = None,
        folder_path: str = "",
        only_unreviewed: bool = False,
        include_images: bool = False,
    ) -> dict:
        from services.quick_review_store import (
            STATUS_UNREVIEWED,
            collect_suite_reference_images,
            collect_suite_review_items,
            discover_suites_from_folder,
            is_safe_local_dir,
            summarize_review_items,
        )

        target_suites: list[dict] = []
        seen_dirs: set[str] = set()

        def _append_from_path(raw_p: str):
            if not is_safe_local_dir(raw_p):
                return
            for st in discover_suites_from_folder(raw_p, include_images=bool(include_images)):
                norm_d = os.path.normcase(os.path.abspath(st["suite_dir"]))
                if norm_d not in seen_dirs:
                    seen_dirs.add(norm_d)
                    target_suites.append(st)

        if isinstance(suite_dirs, list) and suite_dirs:
            for raw_d in suite_dirs:
                _append_from_path(str(raw_d or "").strip())
        elif str(folder_path or "").strip():
            _append_from_path(str(folder_path).strip())
        else:
            cm = self._cm()
            ws = cm.get_active_workspace()
            base_p = str(ws.get("base_path") or "").strip() if isinstance(ws, dict) else ""
            if base_p:
                _append_from_path(base_p)

        suites_out: list[dict] = []
        all_items: list[dict] = []
        for st in target_suites:
            items = collect_suite_review_items(
                st["suite_dir"],
                suite_name=st["suite_name"],
                include_images=bool(include_images),
            )
            full_summary = summarize_review_items(items)
            filtered = (
                [it for it in items if it.get("status") == STATUS_UNREVIEWED]
                if only_unreviewed
                else items
            )
            ref_images = collect_suite_reference_images(st["suite_dir"])
            suites_out.append({
                "suite_dir": st["suite_dir"],
                "suite_name": st["suite_name"],
                "is_flowcue_project": bool(st.get("is_flowcue_project")),
                "reference_images": ref_images,
                "summary": full_summary,
                "returned_count": len(filtered),
                "items": filtered,
            })
            all_items.extend(items)

        return {
            "ok": True,
            "suite_count": len(suites_out),
            "summary": summarize_review_items(all_items),
            "only_unreviewed": bool(only_unreviewed),
            "suites": suites_out,
        }

    def save_quick_review_results(
        self,
        results: list[dict],
        folder_path: str = "",
        source: str = "ai",
    ) -> dict:
        from services.quick_review_store import is_safe_local_dir, save_suite_review_updates

        if not isinstance(results, list) or not results:
            raise ValueError("results 必须是非空数组，每项需包含 suite_dir(或 folder_path)、item_key(或 file_path)、status 与 note。")

        grouped: dict[str, list[dict]] = {}
        fallback_dir = str(folder_path or "").strip()
        for row in results:
            if not isinstance(row, dict):
                continue
            sd_raw = str(row.get("suite_dir") or row.get("folder_path") or fallback_dir).strip()
            fp_raw = str(row.get("file_path") or "").strip()
            if not sd_raw and fp_raw:
                p_fp = Path(fp_raw)
                parent_low = p_fp.parent.name.lower()
                if parent_low == "videos" and p_fp.parent.parent.name.lower() == "downloads":
                    sd_raw = str(p_fp.parent.parent.parent)
                elif parent_low in ("videos", "视频", "clips", "segments"):
                    sd_raw = str(p_fp.parent.parent)
                else:
                    sd_raw = str(p_fp.parent)
            if not sd_raw or not is_safe_local_dir(sd_raw):
                raise ValueError(f"无效或不安全的 suite_dir 路径: {sd_raw or '(空)'}")
            sd_abs = str(Path(sd_raw).resolve())
            grouped.setdefault(sd_abs, []).append(row)

        if not grouped:
            raise ValueError("results 中未包含可写入的有效条目。")

        updated_suites: list[dict] = []
        total_saved = 0
        for sd_abs, upd_list in grouped.items():
            res = save_suite_review_updates(sd_abs, upd_list, default_source=str(source or "ai"))
            total_saved += int(res.get("saved_count", 0))
            updated_suites.append({
                "suite_dir": res["suite_dir"],
                "saved_count": res["saved_count"],
                "store_path": res["store_path"],
            })

        notified = self._notify("quick_review_changed", {
            "suite_dirs": list(grouped.keys()),
            "saved_count": total_saved,
        })
        return {
            "ok": True,
            "total_saved": total_saved,
            "updated_suites": updated_suites,
            "gui_notified": notified,
        }

    def archive_rework_videos(
        self,
        suite_dir: str,
        item_keys: list[str] | None = None,
        skip_flip_only: bool = True,
    ) -> dict:
        """Moves confirmed `rework` clips in `suite_dir` into `<suite_dir>/返修/`, clears their old
        review status for next-round re-audit, and maps each archived file to its FlowCue oral project
        segment (`project_id`, `workspace_id`, `segment_index`, `effective_prompt`, `review_note`).
        """
        from services.batch_planner import compose_segment_final_prompt
        from services.quick_review_store import archive_rework_videos_for_suite, is_safe_local_dir
        from services.video_checker import VideoChecker

        sd_raw = str(suite_dir or "").strip()
        if not sd_raw or not is_safe_local_dir(sd_raw):
            raise ValueError(f"无效或不安全的 suite_dir 路径: {sd_raw or '(空)'}")

        sd = Path(sd_raw).resolve()
        arc_res = archive_rework_videos_for_suite(
            sd,
            item_keys=item_keys,
            skip_flip_only=bool(skip_flip_only),
        )

        # Match suite_dir to a FlowCue oral workspace/project if `metadata.json` exists
        matched_ws_id = ""
        matched_project_id = ""
        matched_segments: list[dict] = []
        if (sd / ProjectModel.METADATA_FILE_NAME).is_file():
            cm = self._cm()
            tm = self._tm()
            pm = ProjectModel(sd)
            matched_project_id = pm.project_id or sd.name
            sd_norm = os.path.normcase(str(sd))
            ws_list = list(cm.project_workspaces or [])
            if not ws_list and getattr(cm, "base_path", ""):
                ws_list = [{"id": "ws_1", "name": "项目管理", "base_path": cm.base_path}]
            for ws in ws_list:
                bp = str(ws.get("base_path") or "").strip()
                if bp and os.path.isdir(bp):
                    try:
                        if sd.is_relative_to(Path(bp).resolve()):
                            matched_ws_id = str(ws.get("id") or "")
                            break
                    except Exception:
                        pass
            segs = pm.spanish_segments or []
            for arc in arc_res.get("archived_items") or []:
                fname = str(arc.get("file_name") or "")
                found_idx = None
                found_key = ""
                found_seg = None
                for idx, seg in enumerate(segs):
                    if not isinstance(seg, dict):
                        continue
                    sk = ProjectModel.get_segment_key(seg, idx)
                    if VideoChecker.is_matching_video_file(fname, sk):
                        found_idx = idx
                        found_key = sk
                        found_seg = seg
                        break
                if found_idx is not None and found_seg is not None:
                    tpl = tm.get_template(str(found_seg.get("template_id") or "") or pm.selected_template_id)
                    mot = tm.get_motion(str(found_seg.get("motion_id") or "") or pm.selected_motion_id)
                    clean_txt = TextProcessor.remove_punctuation(found_seg.get("text", ""))
                    eff_prompt = compose_segment_final_prompt(
                        found_seg,
                        tpl["content"] if tpl else "{spanish_text}",
                        mot["content"] if mot else "",
                        clean_txt,
                    )
                    arc["segment_index"] = found_idx
                    arc["segment_index_1based"] = found_idx + 1
                    arc["segment_key"] = found_key
                    arc["text"] = str(found_seg.get("text") or "")
                    arc["existing_rework_constraints"] = str(found_seg.get("rework_constraints") or "")
                    arc["effective_prompt"] = eff_prompt
                    matched_segments.append({
                        "index": found_idx,
                        "segment_key": found_key,
                        "file_name": fname,
                        "review_note": arc.get("review_note", ""),
                        "text": arc["text"],
                        "existing_rework_constraints": arc["existing_rework_constraints"],
                        "effective_prompt": eff_prompt,
                    })

        notified_qr = self._notify("quick_review_changed", {"suite_dirs": [str(sd)]})
        notified_proj = False
        if matched_project_id:
            notified_proj = self._notify("projects_changed", {"workspace_id": matched_ws_id, "project_id": matched_project_id})

        return {
            "ok": True,
            **arc_res,
            "workspace_id": matched_ws_id,
            "project_id": matched_project_id,
            "matched_segments": matched_segments,
            "gui_notified": bool(notified_qr or notified_proj),
        }

    def _bgm_model(self):
        from models.bgm_library_model import BgmLibraryModel
        cm = self._cm()
        return BgmLibraryModel(self.data_dir, getattr(cm, "bgm_library_dir", "") or "")

    def list_bgm_library(self, tag: str = "", search: str = "") -> dict:
        m = self._bgm_model()
        tracks = m.scan_tracks(tag_filter=tag, search_text=search)
        return {
            "library_dir": str(m.library_dir),
            "tags": m.list_all_tags(),
            "count": len(tracks),
            "tracks": tracks,
        }

    def list_bgm_tasks(self, status: str = "", project_name: str = "") -> dict:
        m = self._bgm_model()
        tasks = m.list_tasks(status=status, project_name=project_name)
        return {"count": len(tasks), "tasks": tasks}

    def add_bgm_tasks(self, tasks: list[dict]) -> dict:
        m = self._bgm_model()
        created = m.add_tasks(tasks or [])
        notified = self._notify("bgm_changed", {"added": len(created)})
        return {"ok": True, "added_count": len(created), "tasks": created, "gui_notified": notified}

    def set_project_bgm(
        self,
        project_name_or_dir: str,
        mode: str = "library",
        *,
        bgm_path: str = "",
        bgm_title: str = "",
        bgm_task_id: str = "",
        bgm_tracks: list[dict] | None = None,
        volume: float | None = None,
        ducking: bool | None = None,
        fade_in_s: float | None = None,
        fade_out_s: float | None = None,
        song_start_s: float = 0.0,
        song_end_s: float | None = None,
        song_duration_s: float = 0.0,
        song_mute_original: bool = True,
        song_orig_volume: float = 0.0,
        song_lyrics: str = "",
        story_root_dir: str = "",
    ) -> dict:
        proj_dir = self._resolve_story_project_dir(project_name_or_dir, story_root_dir=story_root_dir)
        notes = load_project_edit_notes(proj_dir, proj_dir.name)
        is_song_lead = str(mode or "").strip().lower() == "song_lead"
        payload = {
            "mode": mode,
            "bgm_path": bgm_path,
            "bgm_title": bgm_title,
            "bgm_task_id": bgm_task_id,
            "volume": (1.0 if is_song_lead else 0.16) if volume is None else volume,
            "ducking": (False if is_song_lead else True) if ducking is None else ducking,
            "fade_in_s": (0.15 if is_song_lead else 0.6) if fade_in_s is None else fade_in_s,
            "fade_out_s": (0.8 if is_song_lead else 1.5) if fade_out_s is None else fade_out_s,
            "song_start_s": song_start_s,
            "song_end_s": song_end_s,
            "song_duration_s": song_duration_s,
            "song_mute_original": song_mute_original,
            "song_orig_volume": song_orig_volume,
            "song_lyrics": song_lyrics,
        }
        if bgm_tracks is not None:
            payload["bgm_tracks"] = list(bgm_tracks)
        cfg = normalize_bgm_config(payload)
        notes["bgm_config"] = cfg
        save_project_edit_notes(proj_dir, notes)
        notified = self._notify("bgm_changed", {"project_dir": str(proj_dir)})
        return {"ok": True, "project_dir": str(proj_dir), "bgm_config": cfg, "gui_notified": notified}

    # ── 合拍（制作合成）工作台 MCP 工具集 ──────────────────

    def _duet_models(self):
        from models.duet_merge_model import DuetMergeProjectModel
        from models.duet_person_model import DuetPersonModel
        from models.duet_viral_library import DuetViralLibraryModel

        cm = self._cm()
        vdir = str(getattr(cm, "duet_viral_library_dir", "") or "").strip() or str(self.data_dir / "Output" / "合拍_原视频库")
        wdir = str(getattr(cm, "duet_workspace_dir", "") or "").strip() or str(self.data_dir / "Output" / "合拍_工作台")
        return DuetViralLibraryModel(vdir), DuetPersonModel(wdir, config_manager=cm), DuetMergeProjectModel(wdir, config_manager=cm)

    def list_duet_viral_videos(self, query: str = "", limit: int = 200) -> dict:
        vlib, _, _ = self._duet_models()
        items = vlib.build_ai_compact_index(query=query, limit=max(1, min(500, int(limit or 200))))
        return {
            "library_dir": str(vlib.root_dir or ""),
            "count": len(items),
            "videos": items,
        }

    def get_duet_viral_detail(self, video_id: str) -> dict:
        vlib, _, _ = self._duet_models()
        item = vlib.get_video(video_id)
        if not item:
            raise ValueError(f"原视频库中未找到视频: {video_id}")
        return item

    def list_duet_person_tasks(self, date_str: str = "") -> dict:
        from models.duet_person_model import today_date_str
        _, pmodel, _ = self._duet_models()
        ds = str(date_str or today_date_str()).strip()
        day_data = pmodel.load_day_data(ds)
        ready = pmodel.list_ready_person_videos(ds)
        return {
            "date": ds,
            "available_dates": pmodel.list_available_dates(),
            "download_dir": str(pmodel.day_videos_dir(ds)),
            "default_model": day_data.get("default_model", "omni_1_2_flash"),
            "default_resolution": day_data.get("default_resolution", "720p"),
            "task_count": len(day_data.get("tasks") or []),
            "ready_video_count": len(ready),
            "tasks": day_data.get("tasks") or [],
            "ready_videos": ready,
        }

    def update_duet_person_tasks(self, updates: list[dict], date_str: str = "") -> dict:
        from models.duet_person_model import today_date_str
        _, pmodel, _ = self._duet_models()
        ds = str(date_str or today_date_str()).strip()
        res = pmodel.update_tasks_bulk(updates or [], date_str=ds)
        notified = self._notify("duet_changed", {"part": "person", "date": ds})
        return {"ok": True, **res, "gui_notified": notified}

    def list_duet_reaction_presets(self) -> dict:
        _, pmodel, _ = self._duet_models()
        presets = pmodel.list_presets()
        return {"count": len(presets), "presets": presets}

    def save_duet_reaction_preset(
        self,
        name: str,
        prompt: str,
        *,
        preset_id: str = "",
        category: str = "自定义反应",
        description: str = "",
    ) -> dict:
        _, pmodel, _ = self._duet_models()
        entry = pmodel.save_preset(
            name=name,
            prompt=prompt,
            preset_id=preset_id,
            category=category,
            description=description,
        )
        notified = self._notify("duet_changed", {"part": "presets"})
        return {"ok": True, "preset": entry, "gui_notified": notified}

    def get_duet_merge_workspace(self, date_str: str = "", person_date: str = "") -> dict:
        from models.duet_person_model import today_date_str
        from services.duet_card_renderer import summarize_card_presets_for_ai
        from services.duet_engine import load_all_templates, summarize_templates_for_ai

        vlib, pmodel, mmodel = self._duet_models()
        ds = str(date_str or today_date_str()).strip()
        proj = mmodel.load_project(ds)
        pds = str(person_date or proj.get("person_date") or ds).strip()

        templates = load_all_templates(mmodel.user_templates_path)
        atlas_duet_cards: list[dict] = []
        try:
            am = self._atlas_model()
            if am.is_configured():
                for cat in ("duet_reaction", "duet_layout", "duet_title_card", "duet_phone_card"):
                    atlas_duet_cards.extend(am.build_compact_index(category=cat))
        except Exception:
            pass

        return {
            "date": ds,
            "person_date": pds,
            "project": proj,
            "task_count": len(proj.get("tasks") or []),
            "ready_person_videos": pmodel.list_ready_person_videos(pds),
            "viral_videos": vlib.build_ai_compact_index(limit=300),
            "templates": summarize_templates_for_ai(templates),
            "title_card_presets": summarize_card_presets_for_ai("title", mmodel.user_card_presets_path, limit=30),
            "phone_card_presets": summarize_card_presets_for_ai("phone", mmodel.user_card_presets_path, limit=20),
            "atlas_duet_index": atlas_duet_cards,
            "cards_cache_dir": str(mmodel.cards_cache_dir),
        }

    def render_duet_card_png(
        self,
        *,
        engine: str = "html",
        out_filename: str = "",
        html_content: str = "",
        extra_css: str = "",
        font_families: list[str] | None = None,
        preset_name: str = "",
        text: str = "",
        cfg: dict | None = None,
        width: int = 1080,
        height: int = 1920,
        split_y: int = 960,
    ) -> dict:
        from services.duet_card_renderer import render_html_card_to_png, render_qpainter_card_to_png

        _, _, mmodel = self._duet_models()
        fn = str(out_filename or "").strip()
        if not fn:
            fn = f"ai_card_{uuid.uuid4().hex[:8]}.png"
        if not fn.lower().endswith(".png"):
            fn += ".png"
        safe_fn = Path(fn).name
        out_p = mmodel.cards_cache_dir / safe_fn

        eng = str(engine or "html").strip().lower()
        if eng == "html":
            return render_html_card_to_png(
                html_content,
                out_p,
                width=int(width or 1080),
                height=int(height or 1920),
                extra_css=extra_css,
                font_families=font_families,
            )
        return render_qpainter_card_to_png(
            cfg or {},
            text,
            out_p,
            split_y=int(split_y or 960),
            canvas_wh=(int(width or 1080), int(height or 1920)),
            preset_name=preset_name,
            user_presets_path=mmodel.user_card_presets_path,
        )

    def save_duet_merge_plan(
        self,
        task_plans: list[dict],
        *,
        date_str: str = "",
        person_date: str = "",
        render_cards: bool = True,
    ) -> dict:
        from models.duet_person_model import today_date_str
        from services.duet_engine import find_template_by_name, load_all_templates, resolve_phone_start_sec
        from services.duet_merge_service import ensure_task_card_pngs
        from services.reels_card_helper import compute_title_card_end_sec

        vlib, pmodel, mmodel = self._duet_models()
        ds = str(date_str or today_date_str()).strip()
        proj = mmodel.load_project(ds)
        if person_date:
            proj["person_date"] = str(person_date).strip()
        pds = str(proj.get("person_date") or ds).strip()

        tasks = proj.get("tasks") or []
        by_id = {str(t.get("task_id")): t for t in tasks}
        ready_persons = pmodel.list_ready_person_videos(pds)
        p_by_id = {p["person_id"]: p for p in ready_persons}
        p_by_name = {p["name"]: p for p in ready_persons}
        templates = load_all_templates(mmodel.user_templates_path)

        updated = 0
        errors: list[str] = []
        for plan in task_plans or []:
            if not isinstance(plan, dict):
                continue
            tid = str(plan.get("task_id") or "").strip()
            t = by_id.get(tid)
            if t is None and plan.get("index") is not None:
                try:
                    idx0 = int(plan["index"]) - 1
                    if 0 <= idx0 < len(tasks):
                        t = tasks[idx0]
                except (TypeError, ValueError):
                    pass
            if t is None:
                errors.append(f"未找到合拍任务: {tid or plan.get('index')}")
                continue

            # Resolve viral video
            vid_key = str(plan.get("viral_video_id") or plan.get("viral_filename") or "").strip()
            v_obj = vlib.get_video(vid_key) if vid_key else None
            if v_obj:
                t["viral_video_id"] = v_obj["video_id"]
                t["viral_video_path"] = v_obj["abs_path"]
                t["viral_filename"] = v_obj["filename"]
                t["viral_duration"] = float(v_obj.get("duration") or 0.0)

            # Template
            if plan.get("template_name"):
                t_found = find_template_by_name(str(plan["template_name"]), templates)
                t["template_name"] = t_found["name"] if t_found else str(plan["template_name"]).strip()

            # Person videos (enforce zero duplicates within the same video!)
            if "person_ids" in plan or "person_names" in plan or "person_videos" in plan:
                raw_ps = plan.get("person_videos") or plan.get("person_ids") or plan.get("person_names") or []
                resolved_ps = []
                seen_pids = set()
                for rp in raw_ps:
                    if isinstance(rp, dict):
                        rk = str(rp.get("person_id") or rp.get("name") or "").strip()
                        vp_direct = str(rp.get("video_path") or "").strip()
                    else:
                        rk = str(rp or "").strip()
                        vp_direct = ""
                    matched_p = p_by_id.get(rk) or p_by_name.get(rk)
                    if matched_p and matched_p["person_id"] not in seen_pids:
                        seen_pids.add(matched_p["person_id"])
                        resolved_ps.append({
                            "person_id": matched_p["person_id"],
                            "name": matched_p["name"],
                            "video_path": matched_p["video_path"],
                        })
                    elif vp_direct and os.path.isfile(vp_direct):
                        pid_fb = rk or Path(vp_direct).stem
                        if pid_fb not in seen_pids:
                            seen_pids.add(pid_fb)
                            resolved_ps.append({"person_id": pid_fb, "name": Path(vp_direct).stem, "video_path": vp_direct})
                t["person_videos"] = resolved_ps

            # Cards & timings
            for field in (
                "title_card_mode", "title_card_preset", "title_card_cfg", "title_card_html", "title_card_png",
                "phone_card_mode", "phone_card_preset", "phone_card_cfg", "phone_card_html", "phone_card_png",
                "output_name", "match_reason", "adj",
            ):
                if field in plan and plan[field] is not None:
                    t[field] = plan[field]

            if plan.get("title_end_sec") is not None:
                t["title_end_sec"] = round(float(plan["title_end_sec"]), 2)
            elif v_obj and t.get("title_end_sec") is None:
                esec, _src = compute_title_card_end_sec(
                    str(t.get("title_text") or ""),
                    merged_words=v_obj.get("opening_words") or [],
                    video_duration=float(t.get("viral_duration") or 0.0),
                    fallback_sec=6.0,
                )
                t["title_end_sec"] = round(float(esec), 2)

            if "phone_start_sec" in plan:
                t["phone_start_sec"] = None if plan["phone_start_sec"] is None else round(float(plan["phone_start_sec"]), 2)
            elif str(t.get("phone_number") or "").strip():
                t["phone_start_sec"] = resolve_phone_start_sec(
                    float(t.get("viral_duration") or 0.0),
                    base_start=30.0,
                    short_rule=str(proj.get("short_phone_rule") or "adaptive_55"),
                )

            if render_cards:
                tpl_obj = find_template_by_name(str(t.get("template_name") or ""), templates) or templates[0]
                try:
                    ensure_task_card_pngs(t, mmodel, tpl_obj)
                except Exception as exc:
                    errors.append(f"任务 {t['task_id']} 渲染卡片警告: {exc}")

            t["status"] = "planned" if (t.get("viral_video_path") and t.get("person_videos")) else "draft"
            updated += 1

        mmodel.save_project(proj, ds)
        notified = self._notify("duet_changed", {"part": "merge", "date": ds})
        return {"ok": True, "date": ds, "updated_count": updated, "errors": errors, "gui_notified": notified}

    def refresh_ui(self, scope: str = "all") -> dict:
        sc = str(scope or "all").strip().lower()
        event_map = {
            "all": "refresh_all",
            "presets": "presets_changed",
            "projects": "projects_changed",
            "batch": "batch_projects_changed",
            "story": "story_changed",
            "gpt_images": "gpt_images_changed",
            "atlas": "atlas_changed",
            "bgm": "bgm_changed",
            "quick_review": "quick_review_changed",
            "duet": "duet_changed",
        }
        event = event_map.get(sc, "refresh_all")
        ok, detail = notify_running_gui(self.data_dir, event, {"scope": sc})
        return {"ok": True, "gui_notified": ok, "detail": detail, "event": event}
