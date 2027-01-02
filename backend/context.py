# -*- coding: utf-8 -*-
"""
Shared Application Context (`CoreContext`) for FlowCue-Core v3.0.
Holds all pure-Python models, SQLite WAL state DB, PathGuard, MediaEngine,
AsyncPluginGateway, HeadlessAgyRunner, and AutoImageOrchestrator.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from backend.async_plugin_gateway import AsyncPluginGateway
from backend.auto_image_orchestrator import AutoImageOrchestrator
from backend.bgm_orchestrator import HeadlessBgmOrchestrator
from backend.browser_lease import BrowserProfileLeaseManager
from backend.colab_scheduler import HeadlessColabH3Scheduler
from backend.event_bus import UIEventBus
from backend.headless_agy import HeadlessAgyRunner
from backend.hosted_orchestrator import HostedOrchestrator
from backend.mcp_bridge import HeadlessMCPBridge
from backend.media_engine import MediaEngine
from backend.reels_engine import HeadlessReelsEngine
from backend.story_hosted_orchestrator import StoryHostedOrchestrator
from backend.state_db import PathGuard, StateDB, resolve_data_dir, resolve_thumb_cache_dir
from models.agy_config import load_agy_config, resolve_skills_dir
from models.batch_model import BatchProjectModel
from models.bgm_library_model import BgmLibraryModel
from models.browser_manager_model import BrowserManagerModel
from models.colab_pool_model import ColabPoolModel
from models.config_manager import ConfigManager
from models.creative_atlas_model import CreativeAtlasModel
from models.gpt_image_model import GptImageModel
from models.template_manager import TemplateManager
from services.story_edit_engine import StoryEditJobManager
from services.quick_review_store import (
    collect_suite_review_items,
    discover_suites_from_folder,
    is_safe_local_dir,
    natural_sort_key,
)


class CoreContext:
    def __init__(
        self,
        *,
        data_dir: str | Path | None = None,
        ws_ports: tuple[int, ...] = (18188,),
    ) -> None:
        self.data_dir = resolve_data_dir(data_dir)
        self.thumb_dir = resolve_thumb_cache_dir(self.data_dir)
        self.state_db = StateDB(self.data_dir / "flowcue_v3_cache.db")
        self.path_guard = PathGuard(self.state_db, self.data_dir)
        self.event_bus = UIEventBus()

        # Load existing v2.x persistent models (100% compatible with %APPDATA%\Flow口播工具)
        self.config_manager = ConfigManager(str(self.data_dir))
        self.template_manager = TemplateManager(str(self.data_dir))
        self.gpt_model = GptImageModel(str(self.data_dir))
        self.bm_model = BrowserManagerModel(str(self.data_dir))
        self.atlas_model = CreativeAtlasModel(str(getattr(self.config_manager, "atlas_root_dir", "") or ""))
        self.bgm_model = BgmLibraryModel(
            self.data_dir,
            library_dir=str(getattr(self.config_manager, "bgm_library_dir", "") or ""),
        )
        self.batch_model = BatchProjectModel(str(self.data_dir))
        self.colab_model = ColabPoolModel(self.config_manager)
        self.story_edit_manager = StoryEditJobManager(
            self.data_dir,
            on_progress=lambda payload: self.event_bus.publish_threadsafe("story_edit_progress", payload),
        )

        self.media_engine = MediaEngine(self.state_db, self.path_guard, self.thumb_dir, max_workers=4)
        self.browser_leases = BrowserProfileLeaseManager()
        self.gateway = AsyncPluginGateway(self.event_bus, self.path_guard, ports=ws_ports)
        self.agy_runner = HeadlessAgyRunner(self.data_dir, self.event_bus)
        self.auto_image = AutoImageOrchestrator(
            self.data_dir,
            self.gpt_model,
            self.bm_model,
            self.gateway,
            self.event_bus,
        )
        self.hosted = HostedOrchestrator(
            self.data_dir,
            self.config_manager,
            self.template_manager,
            self.bm_model,
            self.gateway,
            self.event_bus,
            browser_leases=self.browser_leases,
        )
        self.colab_scheduler = HeadlessColabH3Scheduler(
            self.data_dir,
            self.colab_model,
            self.bm_model,
            self.gateway,
            self.event_bus,
            browser_leases=self.browser_leases,
        )
        self.bgm_orchestrator = HeadlessBgmOrchestrator(
            self.data_dir,
            self.bgm_model,
            self.bm_model,
            self.gateway,
            self.event_bus,
        )
        self.mcp_bridge = HeadlessMCPBridge(self.data_dir, self)
        self.reels_engine = HeadlessReelsEngine(self)
        self.story_hosted = StoryHostedOrchestrator(
            self.data_dir,
            self.config_manager,
            self.bm_model,
            self.gateway,
            self.event_bus,
            self.path_guard,
        )

        # In-memory loaded Quick Review suites
        self.quick_review_suites: list[dict[str, Any]] = []
        self.batch_flip_running: bool = False

        self.sync_authorized_roots()

    def sync_authorized_roots(self) -> None:
        """Registers all configured FlowCue project/workspace roots in PathGuard."""
        roots: list[str] = []
        cm = self.config_manager
        for attr in (
            "base_path",
            "story_root_dir",
            "story_export_root_dir",
            "story_adopt_root_dir",
            "batch_generate_dir",
            "batch_dir",
            "batch_browser_download_dir",
            "atlas_root_dir",
            "gpt_projects_root_dir",
            "reels_title_cards_dir",
            "reels_phone_cards_dir",
            "duet_viral_library_dir",
            "duet_workspace_dir",
            "bgm_library_dir",
        ):
            v = str(getattr(cm, attr, "") or "").strip()
            if v and os.path.isdir(v):
                roots.append(v)
        ws_list = getattr(cm, "project_workspaces", None) or getattr(cm, "workspaces", None) or []
        for ws in ws_list:
            if isinstance(ws, dict):
                bp = str(ws.get("base_path") or ws.get("path") or "").strip()
                if bp and os.path.isdir(bp):
                    roots.append(bp)
        gpt_root = str(getattr(self.gpt_model, "projects_root_dir", "") or "").strip()
        if gpt_root and os.path.isdir(gpt_root):
            roots.append(gpt_root)
        dl_home = Path.home() / "Downloads"
        for sub in ("Flow", "FlowCue_Story", "合拍"):
            sub_p = dl_home / sub
            try:
                if sub_p.is_dir():
                    roots.append(str(sub_p))
            except OSError:
                continue
        try:
            sk_dir = resolve_skills_dir(load_agy_config(self.data_dir))
            if sk_dir and sk_dir.is_dir():
                roots.append(str(sk_dir))
        except Exception:
            pass
        self.path_guard.register_roots(roots, persist=False, source="config")

    def resolve_active_workspace_base_path(self) -> str:
        from models.storage_manager import StorageManager
        sm = StorageManager(self.data_dir, persist_global=True)
        if sm.base_path and os.path.isdir(str(sm.base_path)):
            return str(sm.base_path)
        cm = self.config_manager
        try:
            cm.load()
        except Exception:
            pass
        bp = str(getattr(cm, "base_path", "") or "").strip()
        if bp and os.path.isdir(bp):
            return bp
        ws_list = getattr(cm, "project_workspaces", None) or getattr(cm, "workspaces", None) or []
        for ws in ws_list:
            if isinstance(ws, dict):
                p = str(ws.get("base_path") or ws.get("path") or "").strip()
                if p and os.path.isdir(p):
                    return p
        return ""

    def list_workspace_projects(self) -> dict[str, Any]:
        """Lists FlowCue projects across ALL configured workspaces for 1-click loading into Quick Review."""
        self.sync_authorized_roots()
        self.config_manager.load()
        base_path = self.resolve_active_workspace_base_path()
        story_root = str(getattr(self.config_manager, "story_root_dir", "") or "").strip()
        raw_ws = list(getattr(self.config_manager, "project_workspaces", None) or getattr(self.config_manager, "workspaces", None) or [])
        ws_entries: list[tuple[str, str]] = []
        seen_roots: set[str] = set()
        if base_path and is_safe_local_dir(base_path):
            matched = next(
                (w for w in raw_ws if isinstance(w, dict) and str(w.get("base_path") or w.get("path") or "").strip() and os.path.normcase(os.path.abspath(str(w.get("base_path") or w.get("path")))) == os.path.normcase(os.path.abspath(base_path))),
                None,
            )
            ws_entries.append((base_path, str((matched or {}).get("name") or Path(base_path).name or "口播工作区")))
            seen_roots.add(os.path.normcase(os.path.abspath(base_path)))
        for idx_w, w in enumerate(raw_ws):
            if not isinstance(w, dict):
                continue
            wbp = str(w.get("base_path") or w.get("path") or "").strip()
            if not wbp or not is_safe_local_dir(wbp):
                continue
            norm = os.path.normcase(os.path.abspath(wbp))
            if norm in seen_roots:
                continue
            seen_roots.add(norm)
            ws_entries.append((wbp, str(w.get("name") or Path(wbp).name or f"工作区{idx_w + 1}")))

        multi_ws = len(ws_entries) > 1
        projects: list[dict[str, Any]] = []
        seen: set[str] = set()

        def _scan_root(root_str: str, group_label: str):
            if not root_str or not is_safe_local_dir(root_str):
                return
            root = Path(root_str).resolve()
            try:
                children = sorted(
                    [c for c in root.iterdir() if c.is_dir() and not c.is_symlink() and not c.name.startswith(".")],
                    key=lambda p: natural_sort_key(p.name),
                )
            except OSError:
                return
            for c in children:
                key = os.path.normcase(str(c.resolve()))
                if key in seen:
                    continue
                is_fc = (
                    c.name.lower().endswith("-flow")
                    or (c / "metadata.json").is_file()
                    or (c / "project_data.json").is_file()
                    or is_safe_local_dir(c / "downloads" / "videos")
                    or is_safe_local_dir(c / "videos")
                )
                if not is_fc:
                    continue
                seen.add(key)
                projects.append({
                    "label": c.name,
                    "path": str(c.resolve()),
                    "group": group_label,
                })

        for r_path, r_name in ws_entries:
            _scan_root(r_path, r_name if multi_ws else "口播工作区")
        if story_root and os.path.normcase(story_root) not in seen_roots:
            _scan_root(story_root, "故事视频")

        return {
            "base_path": base_path,
            "story_root_dir": story_root,
            "projects": projects,
        }

    def reload_quick_review_from_disk(self) -> list[dict[str, Any]]:
        updated: list[dict[str, Any]] = []
        for s in self.quick_review_suites:
            sd = s["suite_dir"]
            if not is_safe_local_dir(sd):
                continue
            items = collect_suite_review_items(sd, suite_name=s["suite_name"], include_images=False)
            updated.append({
                "suite_dir": sd,
                "suite_name": s["suite_name"],
                "is_flowcue_project": bool(s.get("is_flowcue_project")),
                "items": items,
            })
        self.quick_review_suites = updated
        return updated

    def shutdown(self) -> None:
        try:
            if hasattr(self.hosted, "shutdown"):
                self.hosted.shutdown()
        except Exception:
            pass
        try:
            if hasattr(self.colab_scheduler, "shutdown"):
                self.colab_scheduler.shutdown()
        except Exception:
            pass
        try:
            if hasattr(self.auto_image, "shutdown"):
                self.auto_image.shutdown()
        except Exception:
            pass
        try:
            self.story_hosted.shutdown()
        except Exception:
            pass
        try:
            self.reels_engine.shutdown()
        except Exception:
            pass
        self.media_engine.shutdown()
        self.state_db.close()
