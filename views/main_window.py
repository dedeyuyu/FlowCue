# -*- coding: utf-8 -*-
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

from PyQt6.QtWidgets import (QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
                             QLabel, QLineEdit, QPushButton, QListWidget, QScrollArea,
                             QListWidgetItem, QSplitter, QFileDialog, QMessageBox,
                             QInputDialog, QMenu, QToolTip, QDialog, QSpinBox,
                             QProgressBar, QFrame, QTabWidget, QSizePolicy)
from PyQt6.QtCore import Qt, QSize, QTimer, QThread, pyqtSignal
from PyQt6.QtGui import QGuiApplication, QCursor, QColor
from models.storage_manager import StorageManager
from services.svg_icons import brand_pixmap, strip_leading_emoji, svg_icon
from services.theme_tokens import (
    RADII,
    SPACING,
    TYPOGRAPHY,
    apply_widget_role,
    get_tokens,
    normalize_theme_mode,
)
from views.import_dialog import ImportDialog
from views.project_detail_widget import ProjectDetailWidget
from views.project_workspace_page import ProjectWorkspacePage, RenameProjectDialog, _StatusThread


class MainWindow(QMainWindow):
    """Main window of the Project Manager application (supports multiple independent Project Workspaces)."""

    def __init__(self, workspace_dir, config_manager=None):
        super().__init__()
        self.workspace_dir = Path(workspace_dir)
        self._fallback_storage_manager = StorageManager(self.workspace_dir, persist_global=False)
        self.workspace_pages = []
        self._active_workspace_page = None
        self.active_downloads = {}
        self._pending_downloads = []
        self._finishing_downloads = set()
        self._max_concurrent_downloads = 3
        self._lazy_tab_slots = {}
        self._loaded_tabs = {}
        self._lazy_tab_factories = {}
        self._cross_wired = set()
        self._swapping_lazy_tab = False

        # Out-of-process worker pool (Stage 2 GIL decoupling)
        # 在 Windows PyInstaller 冻结无控制台 EXE 中采用线程池，避免导入多项目触发子进程 fork 闪烁或崩溃
        from services.compute_worker import ComputeWorkerManager
        _use_mp = not (getattr(sys, "frozen", False) and sys.platform == "win32")
        self.compute_worker = ComputeWorkerManager(self, use_processes=_use_mp)

        # Initialize TemplateManager & ConfigManager
        from models.template_manager import TemplateManager
        from models.config_manager import ConfigManager
        from services.plugin_server import PluginServer
        self.template_manager = TemplateManager(self.workspace_dir)
        self.config_manager = config_manager if config_manager is not None else ConfigManager(self.workspace_dir)

        from services.browser_dock_manager import get_browser_dock_manager
        self.browser_dock_manager = get_browser_dock_manager()
        self.browser_dock_manager.sync_from_config(self.config_manager)

        # Initialize PluginServer
        # 默认不启动：只有在「全局托管」页点击「🔌 开始识别浏览器」或「🔄 刷新积分」时才开启监听。
        # 未开启时浏览器插件处于休眠状态，手动模式（复制 JSON + 闪电一键）完全不受影响。
        self.plugin_server = PluginServer(port=self.config_manager.plugin_server_port, parent=self)
        self.plugin_server.set_allowed_roots_provider(self._get_plugin_allowed_file_roots)

        from services.mcp_bridge_server import MCPBridgeController
        from services.perf_runtime import EventBatchCoalescer
        self.mcp_bridge = MCPBridgeController(self.workspace_dir, parent=self)
        self.mcp_event_coalescer = EventBatchCoalescer(delay_ms=80, parent=self)
        self.mcp_event_coalescer.batch_ready.connect(self._on_mcp_bridge_event)
        self.mcp_bridge.event_received.connect(self.mcp_event_coalescer.push)

        from services.agy_runner import AgyRunnerManager
        self.agy_runner = AgyRunnerManager(self.workspace_dir, parent=self)
        self.agy_runner.queue_changed.connect(self._on_agy_queue_changed)
        self.agy_runner.job_updated.connect(lambda _snap: self._refresh_global_ai_queue_bar())
        self.agy_runner.job_finished.connect(lambda _snap: self._refresh_global_ai_queue_bar())

        try:
            from views.ui_widgets import install_global_no_wheel_filter
            install_global_no_wheel_filter()
        except Exception:
            pass
        self.init_ui()

        if os.environ.get("FLOWCUE_DISABLE_MCP_BRIDGE") != "1":
            self.mcp_bridge.start()
        self._refresh_sidebar_status_card()

        self._plugin_status_timer = QTimer(self)
        self._plugin_status_timer.setSingleShot(True)
        self._plugin_status_timer.setInterval(200)
        self._plugin_status_timer.timeout.connect(self.update_plugin_status_ui)
        self._last_plugin_status_sig = None

        self.plugin_server.client_connected_signal.connect(self._schedule_plugin_status_ui)
        self.plugin_server.client_disconnected_signal.connect(self._schedule_plugin_status_ui)
        self.plugin_server.client_updated_signal.connect(self._schedule_plugin_status_ui)
        self.plugin_server.alarm_detected_signal.connect(self.on_plugin_alarm_detected)
        self.update_plugin_status_ui()

        self._dock_pill_timer = QTimer(self)
        self._dock_pill_timer.setSingleShot(True)
        self._dock_pill_timer.setInterval(120)
        self._dock_pill_timer.timeout.connect(self._refresh_dock_header_pill)
        if hasattr(self.browser_dock_manager, "slots_changed"):
            self.browser_dock_manager.slots_changed.connect(self._schedule_dock_header_pill)
        self._refresh_dock_header_pill()

        self.load_initial_state()
        QTimer.singleShot(500, self._check_and_install_runtime_on_startup)
        QTimer.singleShot(1200, self._auto_sync_local_extensions_on_startup)

    # ── 多「项目管理」工作区统一访问属性（对外部历史调用保持 100% 兼容） ──
    @property
    def active_workspace(self):
        if hasattr(self, "main_tab_widget") and self.main_tab_widget is not None:
            cur = self.main_tab_widget.currentWidget()
            if isinstance(cur, ProjectWorkspacePage) and cur in self.workspace_pages:
                self._active_workspace_page = cur
                return cur
        if self._active_workspace_page in self.workspace_pages:
            return self._active_workspace_page
        if self.workspace_pages:
            self._active_workspace_page = self.workspace_pages[0]
            return self._active_workspace_page
        return None

    @property
    def storage_manager(self):
        ws = self.active_workspace
        return ws.storage_manager if ws is not None else self._fallback_storage_manager

    @property
    def list_projects(self):
        ws = self.active_workspace
        return ws.list_projects if ws is not None else None

    @property
    def detail_widget(self):
        ws = self.active_workspace
        return ws.detail_widget if ws is not None else None

    def get_all_workspaces(self):
        return list(self.workspace_pages)

    # ── 按需懒加载标签页 (Stage 1 启动加速：首次访问/属性引用时再实例化重型页) ──
    _LAZY_TAB_SUBTITLES = {
        "batch_generate": "Google Flow 高效批处理作业台",
        "browser_manager": "多开浏览器环境与今日积分监控",
        "hosted_mode": "多开浏览器全自动识别与滚动分发",
        "story_video": "AI 全自动参考拆解 × 双引擎分镜成片",
        "duet_video": "原视频库防重 × 人物反应生成 × AI 智能合拍成片",
        "gpt_image": "ChatGPT + Google Flow 全自动多账号波次出图 × 图鉴精修",
        "bgm_library": "本地配乐库管理 × Gemini 网页纯音乐全局托管生成",
        "colab_compute": "Google Colab 多节点 GPU H3 算力池",
        "visual_review": "成片高速预览与视觉质量核查",
        "batch_reels": "Reels 成片批处理合成与导出",
        "creative_atlas": "导演运镜 / 服设 / 剧情创意图鉴库",
        "tutorials": "三大板块录屏教学 · 必看 / 口播 / 故事（自动标注最新）",
        "skill_pack": "团队内部专用 AI 技能包 · 需密码解锁下载（严禁公开传播）",
    }

    def is_tab_loaded(self, key: str) -> bool:
        return key in self._loaded_tabs

    def _get_loaded_tab(self, key: str):
        return self._loaded_tabs.get(key)

    def _get_tab_slot_widget(self, key: str):
        return self._loaded_tabs.get(key) or self._lazy_tab_slots.get(key)

    def _ensure_tab_loaded(self, key: str):
        if key in self._loaded_tabs:
            return self._loaded_tabs[key]
        spec = self._lazy_tab_factories.get(key)
        if spec is None:
            return None
        title, factory_fn = spec
        real_w = factory_fn()
        real_w.setProperty("flowcue_tab_key", key)
        self._loaded_tabs[key] = real_w

        placeholder = self._lazy_tab_slots.get(key)
        idx = self.main_tab_widget.indexOf(placeholder) if placeholder is not None else -1
        was_current = (idx >= 0 and self.main_tab_widget.currentIndex() == idx)
        self._swapping_lazy_tab = True
        self.main_tab_widget.blockSignals(True)
        try:
            if idx >= 0:
                self.main_tab_widget.removeTab(idx)
                self.main_tab_widget.insertTab(idx, real_w, title)
                if was_current:
                    self.main_tab_widget.setCurrentIndex(idx)
            else:
                self.main_tab_widget.addTab(real_w, title)
        finally:
            self.main_tab_widget.blockSignals(False)
            self._swapping_lazy_tab = False

        if placeholder is not None:
            placeholder.deleteLater()
        self._lazy_tab_slots[key] = real_w

        for btn in getattr(self, "_sidebar_nav_buttons", []):
            if btn.property("tab_key") == key:
                btn._target_widget = real_w
                btn.setProperty("target_widget_id", id(real_w))

        try:
            from services.theme_manager import ThemeManager
            if ThemeManager.is_dark():
                ThemeManager.refresh_widget_style(real_w, recursive=True, adapt_items=True)
        except Exception:
            pass

        self._wire_cross_tab_signals()
        self._sync_sidebar_selection()
        return real_w

    def _wire_cross_tab_signals(self):
        bm = self._get_loaded_tab("browser_manager")
        hm = self._get_loaded_tab("hosted_mode")
        sv = self._get_loaded_tab("story_video")
        gpt = self._get_loaded_tab("gpt_image")
        vr = self._get_loaded_tab("visual_review")

        if bm is not None and "bm_plugin" not in self._cross_wired:
            self._cross_wired.add("bm_plugin")
            if self.plugin_server:
                if hasattr(self.plugin_server, "set_browser_model") and getattr(bm, "model", None) is not None:
                    self.plugin_server.set_browser_model(bm.model)
                self.plugin_server.client_connected_signal.connect(bm.on_client_online_or_updated)
                self.plugin_server.client_updated_signal.connect(bm.on_client_online_or_updated)
                self.plugin_server.client_disconnected_signal.connect(bm.on_client_disconnected)
                try:
                    for c in (self.plugin_server.get_online_clients() or []):
                        bm.on_client_online_or_updated(c)
                except Exception:
                    pass

        if hm is not None and "hm_init" not in self._cross_wired:
            self._cross_wired.add("hm_init")
            hm.refresh_browser_group_combo()
        if bm is not None and hm is not None and "bm_hm" not in self._cross_wired:
            self._cross_wired.add("bm_hm")
            bm.groups_changed.connect(hm.refresh_browser_group_combo)

        if sv is not None and "sv_init" not in self._cross_wired:
            self._cross_wired.add("sv_init")
            sv.refresh_rh_browser_group_combo()
        if bm is not None and sv is not None and "bm_sv" not in self._cross_wired:
            self._cross_wired.add("bm_sv")
            bm.groups_changed.connect(sv.refresh_rh_browser_group_combo)

        if gpt is not None and "gpt_init" not in self._cross_wired:
            self._cross_wired.add("gpt_init")
            gpt.refresh_gpt_browser_group_combo()
        if bm is not None and gpt is not None and "bm_gpt" not in self._cross_wired:
            self._cross_wired.add("bm_gpt")
            bm.groups_changed.connect(gpt.refresh_gpt_browser_group_combo)

        if sv is not None and gpt is not None and "sv_gpt" not in self._cross_wired:
            self._cross_wired.add("sv_gpt")
            sv.story_projects_reloaded.connect(gpt.on_story_projects_updated)

        bgm = self._get_loaded_tab("bgm_library")
        if bm is not None and bgm is not None and "bm_bgm" not in self._cross_wired:
            self._cross_wired.add("bm_bgm")
            bm.groups_changed.connect(bgm.refresh_browser_group_combo)
        if sv is not None and bgm is not None and "sv_bgm" not in self._cross_wired:
            self._cross_wired.add("sv_bgm")
            if hasattr(sv, "refresh_bgm_selector"):
                bgm.bgm_library_changed.connect(sv.refresh_bgm_selector)

        if vr is not None and "vr_init" not in self._cross_wired:
            self._cross_wired.add("vr_init")
            vr.project_review_updated.connect(self._on_visual_review_updated)

        duet = self._get_loaded_tab("duet_video")
        if bm is not None and duet is not None and "bm_duet" not in self._cross_wired:
            self._cross_wired.add("bm_duet")
            bm.groups_changed.connect(duet.refresh_flow_browser_groups)

    @property
    def batch_generate_tab(self):
        return self._ensure_tab_loaded("batch_generate")

    @property
    def browser_manager_tab(self):
        return self._ensure_tab_loaded("browser_manager")

    @property
    def hosted_mode(self):
        return self._ensure_tab_loaded("hosted_mode")

    @property
    def story_video_tab(self):
        return self._ensure_tab_loaded("story_video")

    @property
    def gpt_image_tab(self):
        return self._ensure_tab_loaded("gpt_image")

    @property
    def colab_compute_tab(self):
        return self._ensure_tab_loaded("colab_compute")

    @property
    def visual_review_tab(self):
        return self._ensure_tab_loaded("visual_review")

    @property
    def batch_reels_tab(self):
        return self._ensure_tab_loaded("batch_reels")

    @property
    def creative_atlas_tab(self):
        return self._ensure_tab_loaded("creative_atlas")

    @property
    def bgm_library_tab(self):
        return self._ensure_tab_loaded("bgm_library")

    @property
    def duet_video_tab(self):
        return self._ensure_tab_loaded("duet_video")

    @property
    def tutorial_tab(self):
        return self._ensure_tab_loaded("tutorials")

    @property
    def skill_pack_tab(self):
        return self._ensure_tab_loaded("skill_pack")

    def _get_plugin_allowed_file_roots(self) -> dict:
        """汇总 FlowCue 已授权的工作区/故事/GPT 目录，供 PluginServer 限制本地读图与视频直存范围。"""
        read_roots: list[str] = []
        write_roots: list[str] = []

        def _add(target: list[str], p_val):
            s = str(p_val or "").strip()
            if s and s not in target:
                target.append(s)

        _add(read_roots, self.workspace_dir)
        _add(write_roots, self.workspace_dir)

        cm = getattr(self, "config_manager", None)
        if cm is not None:
            for attr in ("base_path", "batch_generate_dir", "batch_browser_download_dir", "story_root_dir", "story_adopt_root_dir"):
                v = getattr(cm, attr, "")
                _add(read_roots, v)
                _add(write_roots, v)
            for ws_def in (getattr(cm, "project_workspaces", None) or []):
                if isinstance(ws_def, dict):
                    bp = ws_def.get("base_path") or ws_def.get("path") or ""
                    _add(read_roots, bp)
                    _add(write_roots, bp)

        batch_tab = self._get_loaded_tab("batch_generate")
        if batch_tab is not None and getattr(batch_tab, "model", None):
            for proj in (batch_tab.model.projects or []):
                if not isinstance(proj, dict):
                    continue
                out_d = str(proj.get("output_dir") or "").strip()
                if out_d:
                    _add(read_roots, out_d)
                    _add(write_roots, out_d)
                for it in (proj.get("images") or []):
                    if not isinstance(it, dict):
                        continue
                    img_p = str(it.get("path") or "").strip()
                    if img_p:
                        try:
                            _add(read_roots, str(Path(img_p).parent))
                        except Exception:
                            pass
                    dl_p = str(it.get("download_path") or "").strip()
                    if dl_p:
                        try:
                            dp = Path(dl_p)
                            _add(write_roots, str(dp.parent if dp.suffix.lower() == ".mp4" else dp))
                        except Exception:
                            pass

        for ws in (getattr(self, "workspace_pages", None) or []):
            try:
                bp = ws.storage_manager.get_base_path() if getattr(ws, "storage_manager", None) else None
                _add(read_roots, bp)
                _add(write_roots, bp)
            except Exception:
                pass

        story_tab = self._get_loaded_tab("story_video")
        if story_tab is not None:
            for fn_name in ("get_story_root_dir", "get_story_adopt_root_dir"):
                fn = getattr(story_tab, fn_name, None)
                if callable(fn):
                    try:
                        v = fn()
                        _add(read_roots, v)
                        _add(write_roots, v)
                    except Exception:
                        pass

        gpt_tab = self._get_loaded_tab("gpt_image")
        if gpt_tab is not None:
            gpt_model = getattr(gpt_tab, "model", None)
            if gpt_model is not None:
                _add(read_roots, getattr(gpt_model, "projects_root_dir", ""))
                _add(read_roots, getattr(gpt_model, "data_dir", ""))
            _add(read_roots, getattr(gpt_tab, "_prep_dir", ""))
        elif self.config_manager:
            _add(read_roots, getattr(self.config_manager, "gpt_projects_root_dir", ""))

        # 创作图鉴根目录放行
        atlas_dir = str(getattr(self.config_manager, "atlas_root_dir", "") or "").strip() if self.config_manager else ""
        if atlas_dir:
            _add(read_roots, atlas_dir)
            _add(write_roots, atlas_dir)

        # 本地统一配乐库根目录放行
        bgm_model = getattr(self, "bgm_library_model", None)
        if bgm_model is not None:
            _add(read_roots, str(bgm_model.library_dir))
            _add(write_roots, str(bgm_model.library_dir))

        # 合拍（制作合成）原视频库与工作目录放行
        if self.config_manager:
            for attr in ("duet_viral_library_dir", "duet_workspace_dir"):
                dv = str(getattr(self.config_manager, attr, "") or "").strip()
                if dv:
                    _add(read_roots, dv)
                    _add(write_roots, dv)

        # 仅放行系统下载目录下 FlowCue 专属子目录，绝不放行整个 Downloads 根目录
        for sub in ("Flow", "FlowCue_Story", "合拍"):
            dl_sub = Path.home() / "Downloads" / sub
            _add(read_roots, dl_sub)
            _add(write_roots, dl_sub)

        return {"read_roots": read_roots, "write_roots": write_roots}

    @staticmethod
    def _norm_path_key(path_val) -> str:
        if not path_val:
            return ""
        try:
            return os.path.normcase(str(Path(path_val).resolve()))
        except Exception:
            return os.path.normcase(str(path_val).strip())

    @staticmethod
    def _workspace_tab_title(name: str) -> str:
        clean = str(name or "项目管理").strip() or "项目管理"
        return f"📋 {clean}"

    def find_workspace_for_project_path(self, project_path):
        """根据项目文件夹路径精确定位所属的 ProjectWorkspacePage。"""
        if not project_path:
            return self.active_workspace
        try:
            target = Path(project_path).resolve()
        except Exception:
            return self.active_workspace

        for ws in self.workspace_pages:
            base = ws.storage_manager.get_base_path() if ws.storage_manager else None
            if not base:
                continue
            try:
                base_res = Path(base).resolve()
                if target == base_res or target.is_relative_to(base_res) or target.parent == base_res:
                    return ws
            except Exception:
                continue

        target_key = self._norm_path_key(project_path)
        for ws in self.workspace_pages:
            if ws.detail_widget and ws.detail_widget.project_path:
                if self._norm_path_key(ws.detail_widget.project_path) == target_key:
                    return ws
        return self.active_workspace

    def _is_path_used_by_other_workspace(self, candidate_path: str, exclude_ws=None):
        """检查目标存储路径是否已被其它「项目管理」工作区占用，防止路径混用错乱。"""
        cand_key = self._norm_path_key(candidate_path)
        if not cand_key:
            return None
        for ws in self.workspace_pages:
            if ws is exclude_ws:
                continue
            existing = ws.storage_manager.get_base_path() if ws.storage_manager else None
            if existing and self._norm_path_key(existing) == cand_key:
                return ws
        return None

    def _persist_workspaces_to_config(self):
        """将全部工作区定义与当前激活工作区同步写入 .app_config.json。"""
        if not self.config_manager:
            return
        ws_list = []
        for ws in self.workspace_pages:
            bp = ws.storage_manager.get_base_path()
            ws_list.append({
                "id": ws.workspace_id,
                "name": ws.workspace_name,
                "base_path": str(bp) if bp else "",
            })
        self.config_manager.project_workspaces = ws_list
        active = self.active_workspace
        self.config_manager.active_workspace_id = active.workspace_id if active else (ws_list[0]["id"] if ws_list else "ws_1")
        active_bp = active.storage_manager.get_base_path() if active else None
        self.config_manager.base_path = str(active_bp) if active_bp else ""
        self.config_manager.save()

    def _on_workspace_storage_path_changed(self, workspace_id: str, new_base_path: str):
        self._persist_workspaces_to_config()
        self._sync_top_bar_workspace_ui()

    def _create_workspace_page(self, ws_id: str, ws_name: str, base_path_str: str) -> ProjectWorkspacePage:
        page = ProjectWorkspacePage(
            workspace_id=ws_id,
            workspace_name=ws_name,
            base_path_str=base_path_str,
            main_window=self,
            parent=self,
        )
        page.storage_path_changed.connect(self._on_workspace_storage_path_changed)
        return page

    def _sync_top_bar_workspace_ui(self):
        """根据当前激活的「项目管理」工作区更新存储路径缓存与按钮提示。"""
        ws = self.active_workspace
        if not ws:
            return
        bp = ws.storage_manager.get_base_path()
        bp_str = str(bp) if bp else ""
        if hasattr(self, "lbl_storage_path"):
            if len(self.workspace_pages) > 1:
                self.lbl_storage_path.setText(f"路径 [{ws.workspace_name}]")
            else:
                self.lbl_storage_path.setText("路径")
        if hasattr(self, "txt_base_path"):
            self.txt_base_path.setText(bp_str)
        if hasattr(self, "btn_select_path"):
            path_hint = f"\n当前目录：{bp_str}" if bp_str else "\n当前尚未设置目录（也可在顶部「统一设置」中统一配置）"
            self.btn_select_path.setToolTip(f"设置或更换当前工作区【{ws.workspace_name}】的独立存储路径{path_hint}")
        if hasattr(self, "btn_top_open_folder"):
            path_hint = f"\n当前工作区目录：{bp_str}" if bp_str else ""
            self.btn_top_open_folder.setToolTip(f"在系统资源管理器中打开当前项目的文件夹{path_hint}")

    def _dl_key(self, project_dir) -> str:
        return self._norm_path_key(project_dir)

    def is_project_downloading(self, project_dir) -> bool:
        key = self._dl_key(project_dir)
        if not key:
            return False
        if key in self.active_downloads:
            return True
        return any(item[0] == key for item in getattr(self, "_pending_downloads", []))

    def stop_project_download(self, project_dir):
        key = self._dl_key(project_dir)
        if not key:
            return
        if hasattr(self, "_pending_downloads"):
            self._pending_downloads = [item for item in self._pending_downloads if item[0] != key]
        if key not in self.active_downloads:
            return
        thread = self.active_downloads.pop(key, None)
        if thread is not None:
            self._finishing_downloads.add(thread)
        try:
            if thread and thread.isRunning():
                thread.stop()
        except RuntimeError:
            pass
        if thread is not None:
            try:
                if not thread.isRunning():
                    self._finishing_downloads.discard(thread)
            except RuntimeError:
                self._finishing_downloads.discard(thread)
        self._pump_background_downloads()

    def _auto_sync_local_extensions_on_startup(self):
        """静默检查本地已安装的解压版浏览器插件文件夹，自动将其同步为当前软件最新插件版本。"""
        def _run():
            try:
                from services.extension_sync import auto_sync_local_extension_dirs
                synced = auto_sync_local_extension_dirs(config_manager=self.config_manager)
                for path, old_v, new_v in synced:
                    print(f"[MainWindow] Auto-synced local extension dir: {path} (v{old_v} -> v{new_v})")
            except Exception as e:
                print(f"[MainWindow] _auto_sync_local_extensions_on_startup warning: {e}")

        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            _run()
        else:
            import threading
            threading.Thread(target=_run, daemon=True, name="flowcue-ext-sync").start()

    def _show_missing_runtime_dialog(self, missing):
        if not missing:
            return
        try:
            from services.runtime_installer import RuntimeInstallDialog
            dlg = RuntimeInstallDialog(missing, parent=self, auto_start=True)
            if dlg.exec() == RuntimeInstallDialog.DialogCode.Accepted or dlg.install_succeeded:
                br_tab = self._get_loaded_tab("batch_reels")
                if br_tab is not None and br_tab.isVisible():
                    br_tab.ensure_engine_started()
                vr_tab = self._get_loaded_tab("visual_review")
                if vr_tab is not None and vr_tab.isVisible():
                    vr_tab.ensure_engine_started()
        except Exception as e:
            print(f"[MainWindow] _show_missing_runtime_dialog warning: {e}")

    def _check_and_install_runtime_on_startup(self):
        """首次启动检测是否已安装 FFmpeg 与 VideoKit (批量Reels/素材快速审核) 运行环境。
        若未安装，自动弹窗一键下载并配置到 %LOCALAPPDATA%\\FlowCue\\runtime；
        若已安装，则完全静默跳过（后续版本更新绝不重复下载）。"""
        def _probe():
            try:
                from services.runtime_installer import get_missing_runtime_components
                missing = get_missing_runtime_components()
                if missing:
                    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
                        self._show_missing_runtime_dialog(missing)
                    else:
                        QTimer.singleShot(0, self, lambda m=missing: self._show_missing_runtime_dialog(m))
            except Exception as e:
                print(f"[MainWindow] _check_and_install_runtime_on_startup warning: {e}")

        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            _probe()
        else:
            import threading
            threading.Thread(target=_probe, daemon=True, name="flowcue-runtime-check").start()

    def init_ui(self):
        from version import __version__
        self.setWindowTitle(f"FlowCue v{__version__}")
        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else None
        init_w = min(1260, max(820, int(avail.width() * 0.94))) if avail else 1200
        init_h = min(820, max(560, int(avail.height() * 0.92))) if avail else 800
        self.resize(init_w, init_h)
        self.setMinimumSize(780, 520)
        
        self._sidebar_collapsed = False
        self._sidebar_nav_buttons = []
        self._sidebar_section_labels = []

        central_widget = QWidget()
        central_widget.setObjectName("central_widget")
        self.setCentralWidget(central_widget)

        root_shell_layout = QHBoxLayout(central_widget)
        root_shell_layout.setContentsMargins(0, 0, 0, 0)
        root_shell_layout.setSpacing(0)

        # ── Left Collapsible Navigation Sidebar ──
        self.sidebar_frame = QFrame()
        self.sidebar_frame.setObjectName("sidebar_frame")
        self.sidebar_frame.setFixedWidth(212)
        apply_widget_role(self.sidebar_frame, surface="sidebar")
        sidebar_vbox = QVBoxLayout(self.sidebar_frame)
        sidebar_vbox.setContentsMargins(8, 10, 8, 10)
        sidebar_vbox.setSpacing(8)

        # Brand Header + Collapse Toggle
        self.sidebar_brand_box = QWidget()
        brand_row = QHBoxLayout(self.sidebar_brand_box)
        brand_row.setContentsMargins(2, 2, 2, 4)
        brand_row.setSpacing(8)

        self.lbl_brand_logo = QLabel()
        self.lbl_brand_logo.setFixedSize(24, 24)
        brand_row.addWidget(self.lbl_brand_logo)

        brand_txt_col = QVBoxLayout()
        brand_txt_col.setContentsMargins(0, 0, 0, 0)
        brand_txt_col.setSpacing(0)
        self.lbl_brand_name = QLabel("FlowCue")
        self.lbl_brand_name.setObjectName("lbl_brand_name")
        self.lbl_brand_ver = QLabel(f"v{__version__}")
        self.lbl_brand_ver.setObjectName("lbl_brand_ver")
        apply_widget_role(self.lbl_brand_ver, role="muted")
        brand_txt_col.addWidget(self.lbl_brand_name)
        brand_txt_col.addWidget(self.lbl_brand_ver)
        brand_row.addLayout(brand_txt_col, 1)

        self.btn_sidebar_toggle = QPushButton("")
        self.btn_sidebar_toggle.setObjectName("btn_sidebar_toggle")
        self.btn_sidebar_toggle.setFixedSize(26, 26)
        self.btn_sidebar_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sidebar_toggle.setToolTip("折叠 / 展开左侧导航栏")
        self.btn_sidebar_toggle.clicked.connect(self.toggle_sidebar)
        apply_widget_role(self.btn_sidebar_toggle, variant="ghost", size="sm")
        brand_row.addWidget(self.btn_sidebar_toggle)
        sidebar_vbox.addWidget(self.sidebar_brand_box)

        # Scrollable Sidebar Navigation List
        self.sidebar_nav_scroll = QScrollArea()
        self.sidebar_nav_scroll.setObjectName("sidebar_nav_scroll")
        self.sidebar_nav_scroll.setWidgetResizable(True)
        self.sidebar_nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.sidebar_nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sidebar_nav_container = QWidget()
        self.sidebar_nav_container.setObjectName("sidebar_nav_container")
        self.sidebar_nav_layout = QVBoxLayout(self.sidebar_nav_container)
        self.sidebar_nav_layout.setContentsMargins(0, 2, 0, 2)
        self.sidebar_nav_layout.setSpacing(3)
        self.sidebar_nav_scroll.setWidget(self.sidebar_nav_container)
        sidebar_vbox.addWidget(self.sidebar_nav_scroll, 1)

        # Bottom Quick Settings & Live Status Card
        self.sidebar_footer_card = QFrame()
        self.sidebar_footer_card.setObjectName("sidebar_footer_card")
        apply_widget_role(self.sidebar_footer_card, surface="card")
        footer_vbox = QVBoxLayout(self.sidebar_footer_card)
        footer_vbox.setContentsMargins(7, 7, 7, 7)
        footer_vbox.setSpacing(6)

        self.sidebar_status_row = QWidget()
        st_row = QHBoxLayout(self.sidebar_status_row)
        st_row.setContentsMargins(0, 0, 0, 0)
        st_row.setSpacing(4)
        self.lbl_sidebar_mcp_status = QLabel("MCP · 待命")
        self.lbl_sidebar_mcp_status.setObjectName("lbl_sidebar_mcp_status")
        apply_widget_role(self.lbl_sidebar_mcp_status, badge="idle")
        self.lbl_sidebar_ai_status = QLabel("AI 空闲")
        self.lbl_sidebar_ai_status.setObjectName("lbl_sidebar_ai_status")
        apply_widget_role(self.lbl_sidebar_ai_status, badge="ai")
        st_row.addWidget(self.lbl_sidebar_mcp_status)
        st_row.addStretch(1)
        st_row.addWidget(self.lbl_sidebar_ai_status)
        footer_vbox.addWidget(self.sidebar_status_row)

        self.btn_rules_config = QPushButton("统一设置")
        self.btn_rules_config.setObjectName("btn_rules_config")
        self.btn_rules_config.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_rules_config.setToolTip("打开「统一设置中心」：集中配置全部目录路径、AI引擎与MCP、全自动生图参数、故事视频/剪辑规则与外观缩放")
        self.btn_rules_config.clicked.connect(lambda: self.open_settings_dialog(initial_tab=0))
        apply_widget_role(self.btn_rules_config, variant="secondary", size="sm")

        self.btn_template_config = QPushButton("预设")
        self.btn_template_config.setObjectName("btn_template_config")
        self.btn_template_config.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_template_config.setToolTip("配置提示词模板与运镜预设")
        self.btn_template_config.clicked.connect(self.open_template_config_dialog)
        apply_widget_role(self.btn_template_config, variant="secondary", size="sm")

        self.btn_mcp_config = QPushButton("MCP")
        self.btn_mcp_config.setObjectName("btn_mcp_config")
        self.btn_mcp_config.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mcp_config.setToolTip("查看并复制 Antigravity / Codex / Muse 接入 FlowCue MCP 的配置与状态")
        self.btn_mcp_config.clicked.connect(self.open_mcp_config_dialog)
        apply_widget_role(self.btn_mcp_config, variant="mcp", size="sm")

        self._available_update_version = ""
        self.btn_check_update = QPushButton("更新")
        self.btn_check_update.setObjectName("btn_check_update")
        self.btn_check_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_check_update.setToolTip("检查 GitHub 上是否有新版本，并可一键下载安装")
        self.btn_check_update.clicked.connect(self.open_update_dialog)
        apply_widget_role(self.btn_check_update, variant="ghost", size="sm")
        QTimer.singleShot(6000, self._silent_update_check)

        self.btn_theme_toggle = QPushButton("暗色")
        self.btn_theme_toggle.setObjectName("btn_theme_toggle")
        self.btn_theme_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_theme_toggle.setToolTip("一键切换【亮色模式】与【暗色模式】")
        self.btn_theme_toggle.clicked.connect(self.toggle_theme_mode)
        apply_widget_role(self.btn_theme_toggle, variant="ghost", size="sm")

        self.sidebar_footer_grid = QGridLayout()
        self.sidebar_footer_grid.setContentsMargins(0, 0, 0, 0)
        self.sidebar_footer_grid.setSpacing(3)
        self.sidebar_footer_grid.setColumnStretch(0, 6)
        self.sidebar_footer_grid.setColumnStretch(1, 5)
        self.sidebar_footer_grid.setColumnStretch(2, 5)
        footer_vbox.addLayout(self.sidebar_footer_grid)
        self._layout_sidebar_footer_buttons()
        sidebar_vbox.addWidget(self.sidebar_footer_card)

        root_shell_layout.addWidget(self.sidebar_frame)

        # ── Right Content Shell ──
        self.content_shell = QWidget()
        self.content_shell.setObjectName("content_shell")
        main_layout = QVBoxLayout(self.content_shell)
        main_layout.setContentsMargins(12, 8, 12, 8)
        main_layout.setSpacing(6)
        root_shell_layout.addWidget(self.content_shell, 1)

        # 1. Top Chrome: Page Header + Global AI Queue Bar + Contextual Workspace Action Hub
        top_container_layout = QVBoxLayout()
        top_container_layout.setContentsMargins(0, 0, 0, 0)
        top_container_layout.setSpacing(5)

        self.page_header_bar = QFrame()
        self.page_header_bar.setObjectName("page_header_bar")
        hdr_row = QHBoxLayout(self.page_header_bar)
        hdr_row.setContentsMargins(2, 0, 2, 0)
        hdr_row.setSpacing(8)

        self.lbl_active_page_title = QLabel("项目管理")
        self.lbl_active_page_title.setObjectName("lbl_active_page_title")
        apply_widget_role(self.lbl_active_page_title, role="title")
        hdr_row.addWidget(self.lbl_active_page_title)

        self.lbl_active_page_sub = QLabel("AI 工作区调度与项目矩阵")
        self.lbl_active_page_sub.setObjectName("lbl_active_page_sub")
        self.lbl_active_page_sub.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        apply_widget_role(self.lbl_active_page_sub, role="subtitle")
        hdr_row.addWidget(self.lbl_active_page_sub, 1)

        self.btn_header_dock_pill = QPushButton("📐 右4格 · 50%")
        self.btn_header_dock_pill.setObjectName("btn_header_dock_pill")
        self.btn_header_dock_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_header_dock_pill.setToolTip("全局浏览器固定工位（默认右半屏 4 宫格 / 挂机全屏 8 宫格 · 严格不置顶 · 独立缩放 50%）")
        self.btn_header_dock_pill.clicked.connect(self._open_dock_quick_menu)
        apply_widget_role(self.btn_header_dock_pill, variant="secondary", size="sm")
        hdr_row.addWidget(self.btn_header_dock_pill)

        self.btn_header_mcp_pill = QPushButton("MCP · 待命")
        self.btn_header_mcp_pill.setObjectName("btn_header_mcp_pill")
        self.btn_header_mcp_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_header_mcp_pill.setToolTip("打开 MCP 服务存活监控、安全边界说明与客户端一键接入配置")
        self.btn_header_mcp_pill.clicked.connect(self.open_mcp_config_dialog)
        apply_widget_role(self.btn_header_mcp_pill, variant="mcp", size="sm")
        hdr_row.addWidget(self.btn_header_mcp_pill)
        top_container_layout.addWidget(self.page_header_bar)

        # ── 全局常驻：「🤖 AI + CLI 任务指挥条」 ──
        self.global_ai_queue_bar = QFrame()
        self.global_ai_queue_bar.setObjectName("global_ai_queue_bar")
        apply_widget_role(self.global_ai_queue_bar, surface="glass")
        ai_q_row = QHBoxLayout(self.global_ai_queue_bar)
        ai_q_row.setContentsMargins(8, 5, 8, 5)
        ai_q_row.setSpacing(6)

        self.btn_agy_engine = QPushButton("AI 队列 (空闲)")
        self.btn_agy_engine.setObjectName("btn_agy_engine")
        self.btn_agy_engine.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_agy_engine.setToolTip("打开全局 Antigravity AI 任务队列与实时 CLI 日志监控窗口")
        self.btn_agy_engine.clicked.connect(lambda: self.open_agy_config_dialog(initial_tab=1))
        apply_widget_role(self.btn_agy_engine, variant="ai", size="sm")
        ai_q_row.addWidget(self.btn_agy_engine)

        self.lbl_global_ai_queue = QLabel("Antigravity 引擎就绪 · 所有全自动生图与故事视频 AI 任务统一在此排队调度")
        self.lbl_global_ai_queue.setObjectName("lbl_global_ai_queue")
        self.lbl_global_ai_queue.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        ai_q_row.addWidget(self.lbl_global_ai_queue, 1)

        self.btn_global_ai_skills = QPushButton("AI 技能")
        self.btn_global_ai_skills.setObjectName("btn_global_ai_skills")
        self.btn_global_ai_skills.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_global_ai_skills.setToolTip("按环节自由选择/加载/排序 Antigravity 技能（修改技能自动生效）")
        self.btn_global_ai_skills.clicked.connect(lambda: self.open_agy_config_dialog(initial_tab=2))
        apply_widget_role(self.btn_global_ai_skills, variant="mcp", size="sm")
        ai_q_row.addWidget(self.btn_global_ai_skills)

        self.btn_global_ai_cfg = QPushButton("AI 配置")
        self.btn_global_ai_cfg.setObjectName("btn_global_ai_cfg")
        self.btn_global_ai_cfg.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_global_ai_cfg.setToolTip("直达「统一设置中心 → AI 引擎与 MCP」（切换统一模型、并发数与超时）")
        self.btn_global_ai_cfg.clicked.connect(lambda: self.open_settings_dialog(initial_tab=1))
        apply_widget_role(self.btn_global_ai_cfg, variant="secondary", size="sm")
        ai_q_row.addWidget(self.btn_global_ai_cfg)

        self.btn_global_ai_stop_all = QPushButton("全部停止")
        self.btn_global_ai_stop_all.setObjectName("btn_global_ai_stop_all")
        self.btn_global_ai_stop_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_global_ai_stop_all.setEnabled(False)
        self.btn_global_ai_stop_all.setToolTip("停止全部运行中与排队中的 Antigravity AI 任务")
        self.btn_global_ai_stop_all.clicked.connect(self._on_global_ai_stop_all)
        apply_widget_role(self.btn_global_ai_stop_all, variant="danger", size="sm")
        ai_q_row.addWidget(self.btn_global_ai_stop_all)

        top_container_layout.addWidget(self.global_ai_queue_bar)

        # ── 上下文 Action Hub：仅在「项目管理（口播）」标签页显示 ──
        self.workspace_action_bar = QFrame()
        self.workspace_action_bar.setObjectName("workspace_action_bar")
        apply_widget_role(self.workspace_action_bar, surface="action_hub")
        ws_bar_v = QVBoxLayout(self.workspace_action_bar)
        ws_bar_v.setContentsMargins(6, 4, 6, 4)
        ws_bar_v.setSpacing(4)

        # 保留隐藏态控件对象以兼容历史属性访问
        self.lbl_storage_path = QLabel("路径", self.workspace_action_bar)
        self.lbl_storage_path.setVisible(False)
        self.txt_base_path = QLineEdit(self.workspace_action_bar)
        self.txt_base_path.setReadOnly(True)
        self.txt_base_path.setPlaceholderText("请选择项目存放总目录...")
        self.txt_base_path.setVisible(False)

        self.btn_select_path = QPushButton("选择")
        self.btn_select_path.setObjectName("btn_select_path")
        self.btn_select_path.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_select_path.setToolTip("选择当前工作区的独立存储总目录（也可在「统一设置」中统一管理）")
        self.btn_select_path.clicked.connect(self.select_base_path)
        apply_widget_role(self.btn_select_path, variant="secondary", size="sm")

        self.btn_import = QPushButton("导入")
        self.btn_import.setObjectName("btn_import")
        self.btn_import.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_import.setToolTip("新建或从表格批量导入项目")
        self.btn_import.clicked.connect(self.open_import_dialog)
        apply_widget_role(self.btn_import, variant="primary", size="sm")

        self.btn_top_open_folder = QPushButton("文件夹")
        self.btn_top_open_folder.setObjectName("btn_top_open_folder")
        self.btn_top_open_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_top_open_folder.setToolTip("在系统资源管理器中打开当前项目的文件夹")
        self.btn_top_open_folder.clicked.connect(self.open_current_project_folder)
        apply_widget_role(self.btn_top_open_folder, variant="ghost", size="sm")

        top_row2 = QHBoxLayout()
        top_row2.setSpacing(4)

        def _make_v_divider():
            div = QFrame()
            div.setObjectName("action_divider")
            div.setFixedWidth(1)
            div.setFixedHeight(18)
            return div

        self.btn_batch_verify_all = QPushButton("核对文案")
        self.btn_batch_verify_all.setObjectName("btn_batch_verify_all")
        self.btn_batch_verify_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_batch_verify_all.setToolTip("全任务一键多Key并行核对文案与自动气口剪切（最大支持 4任务×40分段=160并发，按Key数自动限流）")
        self.btn_batch_verify_all.clicked.connect(self.open_batch_verify_all_dialog)
        apply_widget_role(self.btn_batch_verify_all, variant="secondary", size="sm")
        top_row2.addWidget(self.btn_batch_verify_all)

        self.btn_batch_splice_all = QPushButton("批量拼接")
        self.btn_batch_splice_all.setObjectName("btn_batch_splice_all")
        self.btn_batch_splice_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_batch_splice_all.setToolTip("所有任务一键拼接（支持 4 线程并行合成 MP4 + SRT，并自动送入【批量Reels】）")
        self.btn_batch_splice_all.clicked.connect(self.open_batch_splice_all_dialog)
        apply_widget_role(self.btn_batch_splice_all, variant="secondary", size="sm")
        top_row2.addWidget(self.btn_batch_splice_all)

        self.btn_top_quick_review = QPushButton("快速审核")
        self.btn_top_quick_review.setObjectName("btn_top_quick_review")
        self.btn_top_quick_review.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_top_quick_review.setToolTip("跳转到「快速审核」标签页并直接加载当前项目的全部视频与图片素材")
        self.btn_top_quick_review.clicked.connect(self.open_current_project_quick_review)
        apply_widget_role(self.btn_top_quick_review, variant="secondary", size="sm")
        top_row2.addWidget(self.btn_top_quick_review)

        top_row2.addWidget(_make_v_divider())
        top_row2.addStretch(1)

        top_row2.addWidget(self.btn_select_path)
        top_row2.addWidget(self.btn_import)
        top_row2.addWidget(self.btn_top_open_folder)
        top_row2.addWidget(_make_v_divider())

        self.btn_batch_check_video = QPushButton("归位")
        self.btn_batch_check_video.setObjectName("btn_batch_check_video")
        self.btn_batch_check_video.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_batch_check_video.setToolTip("全项目视频完整性核查与一键批量归位")
        self.btn_batch_check_video.clicked.connect(self.open_batch_video_check_dialog)
        apply_widget_role(self.btn_batch_check_video, variant="secondary", size="sm")
        top_row2.addWidget(self.btn_batch_check_video)

        self.btn_top_multi_select = QPushButton("批量预设")
        self.btn_top_multi_select.setObjectName("btn_top_multi_select")
        self.btn_top_multi_select.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_top_multi_select.setToolTip(
            "打开多选与图片预设可视化管理大窗：\n"
            "• 一目了然展示所有断句图片（支持 Ctrl+鼠标滚轮无级缩放）\n"
            "• 支持 Ctrl / Shift / 鼠标直接框选多个图片，在上方选项卡直接指定各种预设\n"
            "• 自带可折叠/展开的「任务资源图库」，多选断句后点击资源图即可批量更换\n"
            "• 支持在窗口内直接切换任务"
        )
        self.btn_top_multi_select.clicked.connect(self.open_current_project_bulk_edit)
        apply_widget_role(self.btn_top_multi_select, variant="secondary", size="sm")
        top_row2.addWidget(self.btn_top_multi_select)

        self.btn_top_table_import = QPushButton("表格导入")
        self.btn_top_table_import.setObjectName("btn_top_table_import")
        self.btn_top_table_import.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_top_table_import.setToolTip(
            "选中左侧单个任务后，从剪贴板表格一键导入「断行后的文案 + 图片名称」：\n"
            "• 仅支持针对单个选中任务导入\n"
            "• 时长按每句文案字符数自动计算，提示词保持原选择方式\n"
            "• 严格按本次导入行数生成小任务（绝不多出空任务）"
        )
        self.btn_top_table_import.clicked.connect(self.open_current_project_table_import)
        apply_widget_role(self.btn_top_table_import, variant="secondary", size="sm")
        top_row2.addWidget(self.btn_top_table_import)

        self.btn_top_edit_project_meta = QPushButton("任务信息")
        self.btn_top_edit_project_meta.setObjectName("btn_top_edit_project_meta")
        self.btn_top_edit_project_meta.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_top_edit_project_meta.setToolTip(
            "查看并批量/单独修改当前工作区已导入任务的扩展信息：\n"
            "• ✂️ 段落/断行文案 (SRT)\n"
            "• 🎨 标题与备注（自动同步提取口播标题句）\n"
            "• 📞 电话卡片预设名称（自动匹配本地卡片文件）\n"
            "• 🇨🇳 中文文案\n"
            "• 支持从表格整列复制一键替换，也支持单格双击或放大修改"
        )
        self.btn_top_edit_project_meta.clicked.connect(self.open_current_workspace_metadata_editor)
        apply_widget_role(self.btn_top_edit_project_meta, variant="secondary", size="sm")
        top_row2.addWidget(self.btn_top_edit_project_meta)

        self.btn_top_resegment = QPushButton("重新分段")
        self.btn_top_resegment.setObjectName("btn_top_resegment")
        self.btn_top_resegment.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_top_resegment.setToolTip(
            "按自定义秒数区间（默认 8~10 秒，自动保存不还原）重新分段：\n"
            "• 优先保留 /// 等强制分段标记\n"
            "• 最后一段凑不够不强凑\n"
            "• 支持仅当前项目或全部已勾选项目批量重分"
        )
        self.btn_top_resegment.clicked.connect(self.open_current_workspace_resegment_dialog)
        apply_widget_role(self.btn_top_resegment, variant="secondary", size="sm")
        top_row2.addWidget(self.btn_top_resegment)

        ws_bar_v.addLayout(top_row2)
        top_container_layout.addWidget(self.workspace_action_bar)
        main_layout.addLayout(top_container_layout)

        # 2. Main Stacked Workspace Area (underlying QTabWidget preserved with hidden tabBar for 100% API compatibility)
        self.main_tab_widget = QTabWidget()
        self.main_tab_widget.setObjectName("main_tab_widget")
        self.main_tab_widget.setDocumentMode(True)
        self.main_tab_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.main_tab_widget.setMinimumSize(560, 360)
        self.main_tab_widget.tabBar().hide()
        self.main_tab_widget.tabBar().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.main_tab_widget.tabBar().customContextMenuRequested.connect(self._show_tab_context_menu)
        self.main_tab_widget.tabBarDoubleClicked.connect(self._on_tab_double_clicked)

        ws_defs = list(getattr(self.config_manager, "project_workspaces", None) or [])
        if not ws_defs:
            ws_defs = [{"id": "ws_1", "name": "项目管理", "base_path": getattr(self.config_manager, "base_path", "") or ""}]

        initial_ws_page = None
        target_active_id = getattr(self.config_manager, "active_workspace_id", "")
        for ws_def in ws_defs:
            page = self._create_workspace_page(
                ws_def.get("id") or f"ws_{len(self.workspace_pages) + 1}",
                ws_def.get("name") or "项目管理",
                ws_def.get("base_path") or "",
            )
            self.workspace_pages.append(page)
            self.main_tab_widget.addTab(page, self._workspace_tab_title(page.workspace_name))
            if page.workspace_id == target_active_id:
                initial_ws_page = page

        if initial_ws_page is None and self.workspace_pages:
            initial_ws_page = self.workspace_pages[0]
        self._active_workspace_page = initial_ws_page

        # Lightweight shared domain models & headless schedulers stay eager;
        # all 9 heavy UI tab widgets mount lazily on first visit or property access.
        from models.bgm_library_model import BgmLibraryModel
        from models.browser_manager_model import BrowserManagerModel
        from models.colab_pool_model import ColabPoolModel
        from services.colab_h3_scheduler import ColabH3Scheduler
        from services.perf_runtime import LazyTabPlaceholder

        self.browser_manager_model = BrowserManagerModel(self.workspace_dir)
        self.bgm_library_model = BgmLibraryModel(
            self.workspace_dir,
            getattr(self.config_manager, "bgm_library_dir", "") if self.config_manager else "",
        )
        self.colab_pool_model = ColabPoolModel(self.workspace_dir)
        self.colab_scheduler = ColabH3Scheduler(
            self.colab_pool_model,
            self.plugin_server,
            self.browser_manager_model,
            parent=self,
        )

        def _make_batch_generate():
            from views.batch_generate_tab import BatchGenerateTabWidget
            return BatchGenerateTabWidget(self.plugin_server, self)

        def _make_browser_manager():
            from views.browser_manager_tab import BrowserManagerTabWidget
            return BrowserManagerTabWidget(self.browser_manager_model, self.plugin_server, self)

        def _make_hosted_mode():
            from views.hosted_mode_container import HostedModeContainerWidget
            return HostedModeContainerWidget(self.plugin_server, self)

        def _make_story_video():
            from views.story_video_tab import StoryVideoTabWidget
            return StoryVideoTabWidget(self.plugin_server, self.config_manager, self)

        def _make_gpt_image():
            from views.gpt_image_tab import GptImageTabWidget
            return GptImageTabWidget(self.plugin_server, self.config_manager, self)

        def _make_colab_compute():
            from views.colab_compute_tab import ColabComputeTabWidget
            return ColabComputeTabWidget(
                self.colab_pool_model,
                self.colab_scheduler,
                self.browser_manager_model,
                self,
            )

        def _make_visual_review():
            from views.visual_review_tab import VisualReviewTabWidget
            return VisualReviewTabWidget(self.storage_manager, self.config_manager, self)

        def _make_batch_reels():
            from views.batch_reels_tab import BatchReelsTabWidget
            return BatchReelsTabWidget(self.storage_manager, self.config_manager, self)

        def _make_creative_atlas():
            from views.creative_atlas_tab import CreativeAtlasTabWidget
            return CreativeAtlasTabWidget(self.config_manager, getattr(self, "agy_runner", None), self, self)

        def _make_bgm_library():
            from views.bgm_library_tab import BgmLibraryTabWidget
            return BgmLibraryTabWidget(
                self.bgm_library_model,
                self.browser_manager_model,
                self.plugin_server,
                self,
                self,
            )

        def _make_duet_video():
            from views.duet_video_tab import DuetVideoTabWidget
            return DuetVideoTabWidget(self.config_manager, getattr(self, "agy_runner", None), self, self)

        def _make_tutorials():
            from views.tutorial_tab import TutorialTabWidget
            return TutorialTabWidget(self.workspace_dir, self)

        def _make_skill_pack():
            from views.skill_pack_tab import SkillPackTabWidget
            return SkillPackTabWidget(self.workspace_dir, self)

        lazy_defs = [
            ("batch_generate", "🚀 批量生成", _make_batch_generate),
            ("browser_manager", "🌐 浏览器管理", _make_browser_manager),
            ("hosted_mode", "🤖 全局托管", _make_hosted_mode),
            ("story_video", "🎬 故事视频", _make_story_video),
            ("duet_video", "🎭 制作合成", _make_duet_video),
            ("gpt_image", "🎨 全自动生图", _make_gpt_image),
            ("bgm_library", "🎵 音乐与配乐库", _make_bgm_library),
            ("colab_compute", "☁️ Colab 算力", _make_colab_compute),
            ("visual_review", "👁️ 快速审核", _make_visual_review),
            ("batch_reels", "🎞️ 批量Reels", _make_batch_reels),
            ("creative_atlas", "📚 创作图鉴", _make_creative_atlas),
            ("tutorials", "📖 使用教程", _make_tutorials),
            ("skill_pack", "📦 技能包", _make_skill_pack),
        ]
        for tab_key, tab_title, factory_fn in lazy_defs:
            self._lazy_tab_factories[tab_key] = (tab_title, factory_fn)
            stub = LazyTabPlaceholder(tab_key, strip_leading_emoji(tab_title), self)
            self._lazy_tab_slots[tab_key] = stub
            self.main_tab_widget.addTab(stub, tab_title)

        if initial_ws_page is not None:
            self.main_tab_widget.setCurrentWidget(initial_ws_page)
        if hasattr(self, "workspace_action_bar") and self.workspace_action_bar is not None:
            cur_w = self.main_tab_widget.currentWidget()
            self.workspace_action_bar.setVisible(isinstance(cur_w, ProjectWorkspacePage) and cur_w in self.workspace_pages)

        self.main_tab_widget.currentChanged.connect(self._on_main_tab_changed)
        self.account_monitor = None
        main_layout.addWidget(self.main_tab_widget, stretch=1)

        self._rebuild_sidebar_nav()
        self._update_theme_toggle_btn()
        self._refresh_global_ai_queue_bar()
        self._refresh_sidebar_status_card()
        self._apply_chrome_theme()
        # VisualReview / BatchReels 渲染引擎改为切换到对应标签页时按需启动，避免开机后台常驻两个 Chromium+Vite 进程拖慢整机。

    def _layout_sidebar_footer_buttons(self):
        """Re-arrange bottom quick-settings buttons cleanly for expanded vs collapsed sidebar."""
        grid = getattr(self, "sidebar_footer_grid", None)
        if grid is None:
            return
        while grid.count():
            grid.takeAt(0)
        collapsed = bool(getattr(self, "_sidebar_collapsed", False))
        btns = [
            (self.btn_rules_config, "统一设置", "settings"),
            (self.btn_template_config, "预设", "palette"),
            (self.btn_mcp_config, "MCP", "plug_mcp"),
            (self.btn_check_update, "更新", "arrow_up_circle"),
            (self.btn_theme_toggle, "亮色" if normalize_theme_mode(self._cur_theme_mode()) == "dark" else "暗色", "sun" if normalize_theme_mode(self._cur_theme_mode()) == "dark" else "moon"),
        ]
        if collapsed:
            for row_i, (b, _lbl, _ic) in enumerate(btns):
                b.setText("")
                b.setIconSize(QSize(15, 15))
                b.setFixedSize(32, 28)
                grid.addWidget(b, row_i, 0, Qt.AlignmentFlag.AlignCenter)
        else:
            for b, lbl, _ic in btns:
                b.setText(lbl)
                b.setIconSize(QSize(13, 13))
                b.setMinimumSize(0, 26)
                b.setMaximumSize(16777215, 16777215)
            grid.addWidget(self.btn_rules_config, 0, 0, 1, 2)
            grid.addWidget(self.btn_template_config, 0, 2, 1, 1)
            grid.addWidget(self.btn_mcp_config, 1, 0, 1, 1)
            grid.addWidget(self.btn_check_update, 1, 1, 1, 1)
            grid.addWidget(self.btn_theme_toggle, 1, 2, 1, 1)
        self._apply_update_badge_state()

    @staticmethod
    def _cur_theme_mode() -> str:
        from services.theme_manager import ThemeManager
        return ThemeManager.get_mode()

    def toggle_sidebar(self):
        """Collapse or expand the left navigation sidebar cleanly."""
        self._sidebar_collapsed = not bool(getattr(self, "_sidebar_collapsed", False))
        collapsed = self._sidebar_collapsed
        if hasattr(self, "sidebar_frame"):
            self.sidebar_frame.setFixedWidth(56 if collapsed else 212)
        for attr in ("lbl_brand_name", "lbl_brand_ver", "sidebar_status_row"):
            w = getattr(self, attr, None)
            if w is not None:
                w.setVisible(not collapsed)
        if hasattr(self, "btn_sidebar_add_ws") and self.btn_sidebar_add_ws is not None:
            self.btn_sidebar_add_ws.setVisible(not collapsed)
        for sec_lbl in getattr(self, "_sidebar_section_labels", []):
            sec_lbl.setVisible(not collapsed)
        for btn in getattr(self, "_sidebar_nav_buttons", []):
            full_label = btn.property("nav_label") or ""
            btn.setText("" if collapsed else full_label)
            btn.setProperty("collapsed", collapsed)
        self._layout_sidebar_footer_buttons()
        self._apply_chrome_theme()

    def _rebuild_sidebar_nav(self):
        """Rebuild left vertical navigation groups bound to existing self.main_tab_widget pages."""
        lay = getattr(self, "sidebar_nav_layout", None)
        if lay is None or not hasattr(self, "main_tab_widget"):
            return
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._sidebar_nav_buttons = []
        self._sidebar_section_labels = []
        self.btn_sidebar_add_ws = None

        collapsed = bool(getattr(self, "_sidebar_collapsed", False))

        def _add_section_header(title: str, add_ws_btn: bool = False):
            hdr = QWidget()
            hl = QHBoxLayout(hdr)
            hl.setContentsMargins(6, 6, 4, 2)
            hl.setSpacing(4)
            lbl = QLabel(title)
            lbl.setObjectName("sidebar_section_lbl")
            apply_widget_role(lbl, role="muted")
            hl.addWidget(lbl, 1)
            if add_ws_btn:
                b_add = QPushButton("")
                b_add.setObjectName("btn_sidebar_add_ws")
                b_add.setFixedSize(20, 20)
                b_add.setCursor(Qt.CursorShape.PointingHandCursor)
                b_add.setToolTip("新增独立项目管理工作区")
                b_add.clicked.connect(lambda: self.add_new_workspace_page())
                apply_widget_role(b_add, variant="ghost", size="sm")
                self.btn_sidebar_add_ws = b_add
                hl.addWidget(b_add)
            hdr.setVisible(not collapsed)
            self._sidebar_section_labels.append(hdr)
            lay.addWidget(hdr)

        def _add_nav_btn(target_widget, label: str, icon_name: str, is_ws: bool = False, tab_key: str = ""):
            if target_widget is None or self.main_tab_widget.indexOf(target_widget) < 0:
                return
            btn = QPushButton("" if collapsed else label)
            btn.setObjectName("sidebar_nav_btn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setIconSize(QSize(16, 16))
            btn.setToolTip(f"{label}（右键管理工作区 / 双击重命名）" if is_ws else label)
            btn.setProperty("nav_label", label)
            btn.setProperty("icon_name", icon_name)
            btn.setProperty("collapsed", collapsed)
            btn.setProperty("tab_key", tab_key)
            btn.setProperty("target_widget_id", id(target_widget))
            btn._target_widget = target_widget
            if tab_key:
                def _on_nav_tab_clicked(_checked=False, k=tab_key):
                    slot = self._get_tab_slot_widget(k)
                    if k == "story_video" and self.main_tab_widget.currentWidget() is not slot:
                        sv = self._get_loaded_tab("story_video")
                        if sv is not None and hasattr(sv, "reset_review_tab_to_segments"):
                            sv.reset_review_tab_to_segments()
                    self.main_tab_widget.setCurrentWidget(slot)
                btn.clicked.connect(_on_nav_tab_clicked)
            else:
                btn.clicked.connect(lambda _checked=False, tw=target_widget: self.main_tab_widget.setCurrentWidget(tw))
            if is_ws:
                btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                btn.customContextMenuRequested.connect(
                    lambda pos, ws=target_widget, b=btn: self._show_workspace_context_menu(ws, b.mapToGlobal(pos))
                )
            self._sidebar_nav_buttons.append(btn)
            lay.addWidget(btn)

        _add_section_header("工作区", add_ws_btn=True)
        for ws in list(self.workspace_pages):
            _add_nav_btn(ws, strip_leading_emoji(ws.workspace_name), "folder_kanban", is_ws=True)

        _add_section_header("AI 创作")
        _add_nav_btn(self._get_tab_slot_widget("story_video"), "故事视频", "clapperboard", tab_key="story_video")
        _add_nav_btn(self._get_tab_slot_widget("duet_video"), "制作合成", "film", tab_key="duet_video")
        _add_nav_btn(self._get_tab_slot_widget("gpt_image"), "全自动生图", "image_spark", tab_key="gpt_image")
        _add_nav_btn(self._get_tab_slot_widget("creative_atlas"), "创作图鉴", "book_open", tab_key="creative_atlas")
        _add_nav_btn(self._get_tab_slot_widget("bgm_library"), "音乐与配乐库", "music", tab_key="bgm_library")
        _add_nav_btn(self._get_tab_slot_widget("batch_generate"), "批量生成", "rocket", tab_key="batch_generate")

        _add_section_header("算力与托管")
        _add_nav_btn(self._get_tab_slot_widget("colab_compute"), "Colab 算力", "cloud_gpu", tab_key="colab_compute")
        _add_nav_btn(self._get_tab_slot_widget("hosted_mode"), "全局托管", "bot", tab_key="hosted_mode")
        _add_nav_btn(self._get_tab_slot_widget("browser_manager"), "浏览器管理", "globe", tab_key="browser_manager")

        _add_section_header("审片与成片")
        _add_nav_btn(self._get_tab_slot_widget("visual_review"), "快速审核", "eye", tab_key="visual_review")
        _add_nav_btn(self._get_tab_slot_widget("batch_reels"), "批量Reels", "film", tab_key="batch_reels")

        _add_section_header("帮助与教程")
        _add_nav_btn(self._get_tab_slot_widget("tutorials"), "使用教程", "play_circle", tab_key="tutorials")
        _add_nav_btn(self._get_tab_slot_widget("skill_pack"), "技能包", "package", tab_key="skill_pack")

        lay.addStretch(1)
        self._sync_sidebar_selection()
        self._apply_chrome_theme()

    def _sync_sidebar_selection(self):
        """Synchronize sidebar active state and top page header with current main_tab_widget tab."""
        if not hasattr(self, "main_tab_widget") or self.main_tab_widget is None:
            return
        cur_w = self.main_tab_widget.currentWidget()
        idx = self.main_tab_widget.currentIndex()
        raw_title = self.main_tab_widget.tabText(idx) if idx >= 0 else "FlowCue"
        clean_title = strip_leading_emoji(raw_title)

        cur_key = ""
        try:
            cur_key = str(cur_w.property("flowcue_tab_key") or "") if cur_w is not None else ""
        except Exception:
            cur_key = ""

        if hasattr(self, "lbl_active_page_title"):
            self.lbl_active_page_title.setText(clean_title)
        if hasattr(self, "lbl_active_page_sub"):
            sub = self._LAZY_TAB_SUBTITLES.get(cur_key, "独立项目管理工作区 × 批量动作矩阵")
            self.lbl_active_page_sub.setText(sub)

        mode = self._cur_theme_mode()
        t = get_tokens(mode)
        for btn in getattr(self, "_sidebar_nav_buttons", []):
            active = (getattr(btn, "_target_widget", None) is cur_w)
            btn.setChecked(active)
            btn.setProperty("nav_active", active)
            ic_name = btn.property("icon_name") or "sparkles"
            ic_col = t["nav_active_fg"] if active else t["text_secondary"]
            btn.setIcon(svg_icon(ic_name, color=ic_col, size=16, mode=mode))
            try:
                btn.style().unpolish(btn)
                btn.style().polish(btn)
            except Exception:
                pass

    def _refresh_sidebar_status_card(self):
        """Update sidebar footer and header MCP live bridge badges."""
        bridge = getattr(self, "mcp_bridge", None)
        mcp_online = bool(bridge and bridge.is_running())
        mcp_port = getattr(bridge, "port", 0) if mcp_online else 0
        mode = self._cur_theme_mode()
        t = get_tokens(mode)
        if hasattr(self, "lbl_sidebar_mcp_status"):
            self.lbl_sidebar_mcp_status.setText("MCP · 在线" if mcp_online else "MCP · 待命")
            apply_widget_role(self.lbl_sidebar_mcp_status, badge="mcp" if mcp_online else "idle")
        if hasattr(self, "btn_header_mcp_pill"):
            txt = f"MCP 本地桥接 · :{mcp_port}" if mcp_online else "MCP · 待命"
            self.btn_header_mcp_pill.setText(txt)
            self.btn_header_mcp_pill.setIcon(svg_icon("plug_mcp", color=t["accent_mcp_fg"], size=13, mode=mode))

    def _apply_chrome_theme(self):
        """Apply Dual-Mode DesignTokens QSS & crisp linear SVG icons to the MainWindow shell."""
        mode = normalize_theme_mode(self._cur_theme_mode())
        t = get_tokens(mode)
        is_dark = (mode == "dark")

        chrome_qss = f"""
            /* FlowCue Tokenized */
            QMainWindow, QWidget#central_widget, QWidget#content_shell {{
                background-color: {t["bg_canvas"]};
                color: {t["text_primary"]};
            }}
            QFrame#sidebar_frame {{
                background-color: {t["bg_sidebar"]};
                border-right: 1px solid {t["border_subtle"]};
            }}
            QScrollArea#sidebar_nav_scroll, QWidget#sidebar_nav_container {{
                background-color: transparent;
                border: none;
            }}
            QLabel#lbl_brand_name {{
                color: {t["text_primary"]};
                font-size: 14px;
                font-weight: 700;
            }}
            QLabel#sidebar_section_lbl {{
                color: {t["text_muted"]};
                font-size: 10px;
                font-weight: 700;
                letter-spacing: 0.5px;
            }}
            QPushButton#sidebar_nav_btn {{
                background-color: transparent;
                color: {t["text_secondary"]};
                border: 1px solid transparent;
                border-radius: {RADII["md"]}px;
                padding: 7px 10px;
                text-align: left;
                font-size: {TYPOGRAPHY["sm"]}px;
                font-weight: 500;
            }}
            QPushButton#sidebar_nav_btn[collapsed="true"] {{
                padding: 7px 0px;
                text-align: center;
            }}
            QPushButton#sidebar_nav_btn:hover {{
                background-color: {t["bg_hover"]};
                color: {t["text_primary"]};
            }}
            QPushButton#sidebar_nav_btn[nav_active="true"] {{
                background-color: {t["nav_active_bg"]};
                color: {t["nav_active_fg"]};
                border: 1px solid {t["border_ai"] if is_dark else t["nav_active_bg"]};
                font-weight: 600;
            }}
            QFrame#sidebar_footer_card {{
                background-color: {t["bg_card"]};
                border: 1px solid {t["border_default"]};
                border-radius: {RADII["lg"]}px;
            }}
            QFrame#sidebar_footer_card QLabel {{
                padding: 2px 6px;
                font-size: 10px;
            }}
            QFrame#sidebar_footer_card QPushButton,
            QFrame#sidebar_footer_card QPushButton[size="sm"] {{
                padding: 4px 4px;
                font-size: 11px;
                min-width: 0px;
            }}
            QFrame#page_header_bar {{
                background-color: transparent;
                border: none;
            }}
            QFrame#global_ai_queue_bar {{
                background-color: {t["bg_glass"]};
                border: 1px solid {t["border_ai"]};
                border-radius: {RADII["md"]}px;
            }}
            QLabel#lbl_global_ai_queue {{
                color: {t["text_secondary"]};
                font-size: {TYPOGRAPHY["xs"]}px;
                font-weight: 600;
            }}
            QFrame#workspace_action_bar {{
                background-color: {t["bg_surface"]};
                border: 1px solid {t["border_subtle"]};
                border-radius: {RADII["md"]}px;
            }}
            QFrame#workspace_action_bar QPushButton,
            QFrame#workspace_action_bar QPushButton[size="sm"] {{
                padding: 4px 8px;
                min-width: 0px;
            }}
            QFrame#action_divider {{
                background-color: {t["border_default"]};
                border: none;
            }}
            QTabWidget#main_tab_widget::pane {{
                border: 1px solid {t["border_subtle"]};
                border-radius: {RADII["lg"]}px;
                background-color: {t["bg_surface"]};
            }}
        """
        self.setStyleSheet(chrome_qss)
        self.setProperty("_orig_light_qss", chrome_qss)
        self.setProperty("_last_applied_theme_qss", chrome_qss)

        if hasattr(self, "lbl_brand_logo"):
            self.lbl_brand_logo.setPixmap(brand_pixmap(24, mode))
        if hasattr(self, "btn_sidebar_toggle"):
            tog_ic = "panel_left_open" if getattr(self, "_sidebar_collapsed", False) else "panel_left"
            self.btn_sidebar_toggle.setIcon(svg_icon(tog_ic, color=t["text_secondary"], size=15, mode=mode))
        if hasattr(self, "btn_sidebar_add_ws") and self.btn_sidebar_add_ws is not None:
            self.btn_sidebar_add_ws.setIcon(svg_icon("plus", color=t["text_muted"], size=13, mode=mode))

        btn_icon_map = [
            ("btn_rules_config", "settings", t["text_primary"]),
            ("btn_template_config", "palette", t["text_primary"]),
            ("btn_mcp_config", "plug_mcp", t["accent_mcp_fg"]),
            ("btn_check_update", "arrow_up_circle", t["text_secondary"]),
            ("btn_theme_toggle", "sun" if is_dark else "moon", t["text_secondary"]),
            ("btn_agy_engine", "cpu_ai", t["accent_ai_fg"]),
            ("btn_global_ai_skills", "puzzle", t["accent_mcp_fg"]),
            ("btn_global_ai_cfg", "settings", t["text_primary"]),
            ("btn_global_ai_stop_all", "stop_circle", t["status_danger_fg"]),
            ("btn_batch_verify_all", "check_text", t["text_primary"]),
            ("btn_batch_splice_all", "scissors", t["text_primary"]),
            ("btn_top_quick_review", "eye", t["text_primary"]),
            ("btn_select_path", "folder_open", t["text_primary"]),
            ("btn_import", "plus", t["accent_primary_fg"]),
            ("btn_top_open_folder", "folder_open", t["text_secondary"]),
            ("btn_batch_check_video", "search_check", t["text_primary"]),
            ("btn_top_multi_select", "layers", t["text_primary"]),
            ("btn_top_table_import", "table", t["text_primary"]),
            ("btn_top_edit_project_meta", "book_open", t["text_primary"]),
        ]
        for attr, ic_name, ic_col in btn_icon_map:
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.setIcon(svg_icon(ic_name, color=ic_col, size=14, mode=mode))
                btn.setIconSize(QSize(14, 14))
                try:
                    btn.style().unpolish(btn)
                    btn.style().polish(btn)
                except Exception:
                    pass
        self._apply_update_badge_state()

        for w in (
            getattr(self, "sidebar_frame", None),
            getattr(self, "sidebar_footer_card", None),
            getattr(self, "global_ai_queue_bar", None),
            getattr(self, "workspace_action_bar", None),
            getattr(self, "lbl_active_page_title", None),
            getattr(self, "lbl_active_page_sub", None),
        ):
            if w is not None:
                try:
                    w.style().unpolish(w)
                    w.style().polish(w)
                except Exception:
                    pass

        self._sync_sidebar_selection()
        self._refresh_sidebar_status_card()

    def _prewarm_visual_review_engine(self):
        try:
            vr_tab = self._get_loaded_tab("visual_review")
            if vr_tab is not None:
                vr_tab.ensure_engine_started()
        except Exception as e:
            print(f"[MainWindow] prewarm visual_review_tab warning: {e}")

    def _prewarm_batch_reels_engine(self):
        try:
            br_tab = self._get_loaded_tab("batch_reels")
            if br_tab is not None:
                br_tab.ensure_engine_started()
        except Exception as e:
            print(f"[MainWindow] prewarm batch_reels_tab warning: {e}")

    def load_initial_state(self):
        """Displays saved base paths for all workspace pages and loads project lists."""
        for ws in self.workspace_pages:
            if ws.storage_manager.get_base_path():
                ws.reload_projects_list()
        self._sync_top_bar_workspace_ui()

        active_ws = self.active_workspace
        base_path = active_ws.storage_manager.get_base_path() if active_ws else None
        if not base_path and len(self.workspace_pages) == 1:
            self.txt_base_path.setText("")
            QMessageBox.information(self, "欢迎", "首次使用，请先点击 ［选择路径］ 设置数据存放的总目录！")

    def select_base_path(self, target_ws=None):
        """Opens a folder selection dialog to set the independent base path for the target/active workspace."""
        ws = target_ws or self.active_workspace
        if not ws:
            return False
        cur_bp = ws.storage_manager.get_base_path()
        start_dir = str(cur_bp) if cur_bp else str(self.workspace_dir)
        dir_path = QFileDialog.getExistingDirectory(self, f"选择【{ws.workspace_name}】的独立存储路径", start_dir)
        if not dir_path:
            return False

        conflict_ws = self._is_path_used_by_other_workspace(dir_path, exclude_ws=ws)
        if conflict_ws is not None:
            QMessageBox.warning(
                self, "路径冲突提醒",
                f"路径：{dir_path}\n已被工作区【{conflict_ws.workspace_name}】占用！\n\n"
                "为确保不同「项目管理」页面的命名、下载与视频归位互不干扰，请为每个项目管理页面选择不同的存储文件夹。"
            )
            return False

        old_bp = ws.storage_manager.get_base_path()
        if ws.storage_manager.set_base_path(dir_path):
            if old_bp and self._norm_path_key(old_bp) != self._norm_path_key(dir_path):
                ws.detail_widget.reset_to_no_selection()
            ws.reload_projects_list()
            self._persist_workspaces_to_config()
            self._sync_top_bar_workspace_ui()
            hm = self._get_loaded_tab("hosted_mode")
            if hm is not None and hasattr(hm, "refresh_workspace_combo"):
                hm.refresh_workspace_combo()
            vr = self._get_loaded_tab("visual_review")
            if vr is not None:
                vr.refresh_flowcue_tasks()
            br = self._get_loaded_tab("batch_reels")
            if br is not None:
                br.refresh_merged_projects_list()
            QMessageBox.information(self, "成功", f"已为【{ws.workspace_name}】设置独立存储路径：\n{dir_path}")
            return True
        else:
            QMessageBox.critical(self, "错误", "无法使用该存储路径，请检查权限。")
            return False

    def add_new_workspace_page(self, name: str = None, base_path: str = None, prompt_if_none: bool = True):
        """Creates a new independent '项目管理' workspace tab with its own storage path."""
        default_name = f"项目管理 {len(self.workspace_pages) + 1}"
        if name is None:
            if not prompt_if_none:
                name = default_name
            else:
                entered, ok = QInputDialog.getText(
                    self, "新增项目管理页面",
                    "请输入新「项目管理」页面的名称（例如：西语频道B / 测试任务区）：",
                    QLineEdit.EchoMode.Normal, default_name
                )
                if not ok:
                    return None
                name = entered.strip() or default_name
        else:
            name = str(name).strip() or default_name

        chosen_path = str(base_path or "").strip() if base_path is not None else ""
        if base_path is None and prompt_if_none:
            picked = QFileDialog.getExistingDirectory(
                self, f"为【{name}】选择独立的存储总目录", str(self.workspace_dir)
            )
            chosen_path = picked or ""

        if chosen_path:
            conflict_ws = self._is_path_used_by_other_workspace(chosen_path)
            if conflict_ws is not None:
                if prompt_if_none:
                    QMessageBox.warning(
                        self, "路径冲突提醒",
                        f"该存储路径已被工作区【{conflict_ws.workspace_name}】使用！\n"
                        "请另选一个不同的文件夹以保持完全隔离。"
                    )
                return None
            try:
                Path(chosen_path).mkdir(parents=True, exist_ok=True)
            except Exception as e:
                if prompt_if_none:
                    QMessageBox.critical(self, "错误", f"创建存储目录失败：{e}")
                return None

        ws_id = f"ws_{uuid.uuid4().hex[:8]}"
        page = self._create_workspace_page(ws_id, name, chosen_path)
        insert_idx = len(self.workspace_pages)
        self.workspace_pages.append(page)
        self.main_tab_widget.insertTab(insert_idx, page, self._workspace_tab_title(name))
        self.main_tab_widget.setCurrentWidget(page)
        self._active_workspace_page = page
        if page.storage_manager.get_base_path():
            page.reload_projects_list()

        self._persist_workspaces_to_config()
        self._sync_top_bar_workspace_ui()
        self._rebuild_sidebar_nav()
        hm = self._get_loaded_tab("hosted_mode")
        if hm is not None and hasattr(hm, "refresh_workspace_combo"):
            hm.refresh_workspace_combo()
        vr = self._get_loaded_tab("visual_review")
        if vr is not None:
            vr.refresh_flowcue_tasks()
        br = self._get_loaded_tab("batch_reels")
        if br is not None:
            br.refresh_merged_projects_list()
        return page

    def rename_workspace_page(self, page: ProjectWorkspacePage, new_name: str = None):
        if page not in self.workspace_pages:
            return False
        if new_name is None:
            entered, ok = QInputDialog.getText(
                self, "重命名项目管理页面",
                "请输入新的页面名称：",
                QLineEdit.EchoMode.Normal, page.workspace_name
            )
            if not ok or not entered.strip():
                return False
            new_name = entered.strip()
        else:
            new_name = str(new_name).strip()
            if not new_name:
                return False

        page.workspace_name = new_name
        idx = self.main_tab_widget.indexOf(page)
        if idx >= 0:
            self.main_tab_widget.setTabText(idx, self._workspace_tab_title(new_name))
        self._persist_workspaces_to_config()
        self._sync_top_bar_workspace_ui()
        self._rebuild_sidebar_nav()
        hm = self._get_loaded_tab("hosted_mode")
        if hm is not None and hasattr(hm, "refresh_workspace_combo"):
            hm.refresh_workspace_combo()
        vr = self._get_loaded_tab("visual_review")
        if vr is not None:
            vr.refresh_flowcue_tasks()
        br = self._get_loaded_tab("batch_reels")
        if br is not None:
            br.refresh_merged_projects_list()
        return True

    def remove_workspace_page(self, page: ProjectWorkspacePage, confirm: bool = True):
        if page not in self.workspace_pages:
            return False
        if len(self.workspace_pages) <= 1:
            if confirm:
                QMessageBox.information(self, "提示", "至少需要保留一个「项目管理」页面！")
            return False
        if confirm:
            ans = QMessageBox.question(
                self, "移除项目管理页面",
                f"确定要移除工作区页签【{page.workspace_name}】吗？\n\n"
                "（仅从软件界面移除此管理标签页，绝不会删除您硬盘上的任何项目文件夹或视频文件。）",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return False

        idx = self.main_tab_widget.indexOf(page)
        page.cleanup()
        self.workspace_pages.remove(page)
        if idx >= 0:
            self.main_tab_widget.removeTab(idx)
        page.deleteLater()

        if self._active_workspace_page is page or self._active_workspace_page not in self.workspace_pages:
            self._active_workspace_page = self.workspace_pages[0] if self.workspace_pages else None
        if self._active_workspace_page is not None:
            self.main_tab_widget.setCurrentWidget(self._active_workspace_page)

        self._persist_workspaces_to_config()
        self._sync_top_bar_workspace_ui()
        self._rebuild_sidebar_nav()
        hm = self._get_loaded_tab("hosted_mode")
        if hm is not None and hasattr(hm, "refresh_workspace_combo"):
            hm.refresh_workspace_combo()
        vr = self._get_loaded_tab("visual_review")
        if vr is not None:
            vr.refresh_flowcue_tasks()
        br = self._get_loaded_tab("batch_reels")
        if br is not None:
            br.refresh_merged_projects_list()
        return True

    def _on_tab_double_clicked(self, index: int):
        w = self.main_tab_widget.widget(index) if hasattr(self, "main_tab_widget") else None
        if isinstance(w, ProjectWorkspacePage):
            self.rename_workspace_page(w)

    def _show_workspace_context_menu(self, w, global_pos):
        if not isinstance(w, ProjectWorkspacePage):
            return

        menu = QMenu(self)
        act_add = menu.addAction("➕ 新增项目管理页面")
        act_rename = menu.addAction("✏️ 重命名此项目管理页面")
        act_path = menu.addAction("📂 选择 / 更换此页存储路径")
        act_copy_all = menu.addAction("📦 复制此页已勾选项目任务 JSON")
        menu.addSeparator()
        act_remove = menu.addAction("🗑️ 移除此项目管理页面（保留本地文件）")
        act_remove.setEnabled(len(self.workspace_pages) > 1)

        chosen = menu.exec(global_pos)
        if chosen == act_add:
            self.add_new_workspace_page()
        elif chosen == act_rename:
            self.rename_workspace_page(w)
        elif chosen == act_path:
            self.main_tab_widget.setCurrentWidget(w)
            self.select_base_path(target_ws=w)
        elif chosen == act_copy_all:
            w.copy_all_projects_tasks_json()
        elif chosen == act_remove:
            self.remove_workspace_page(w)

    def _show_tab_context_menu(self, pos):
        if not hasattr(self, "main_tab_widget"):
            return
        idx = self.main_tab_widget.tabBar().tabAt(pos)
        w = self.main_tab_widget.widget(idx) if idx >= 0 else None
        if isinstance(w, ProjectWorkspacePage):
            self._show_workspace_context_menu(w, self.main_tab_widget.tabBar().mapToGlobal(pos))

    def reload_projects_list(self, workspace_page=None):
        """Fetches current projects and populates sidebar list widget for the target/active workspace."""
        ws = workspace_page or self.active_workspace
        if ws is not None:
            ws.reload_projects_list()

    def _start_project_status_scan(self, projects, base_path):
        ws = self.active_workspace
        if ws is not None:
            ws._start_project_status_scan(projects, base_path)

    def _update_theme_toggle_btn(self):
        """Updates the sidebar theme toggle button text and icon."""
        if not hasattr(self, "btn_theme_toggle"):
            return
        from services.theme_manager import ThemeManager
        collapsed = bool(getattr(self, "_sidebar_collapsed", False))
        mode = ThemeManager.get_mode()
        if ThemeManager.is_dark():
            self.btn_theme_toggle.setText("" if collapsed else "亮色")
            self.btn_theme_toggle.setToolTip("当前：暗色模式 · 点击切换亮色模式")
            self.btn_theme_toggle.setIcon(svg_icon("sun", color=get_tokens(mode)["text_secondary"], size=14, mode=mode))
        else:
            self.btn_theme_toggle.setText("" if collapsed else "暗色")
            self.btn_theme_toggle.setToolTip("当前：亮色模式 · 点击切换暗色模式")
            self.btn_theme_toggle.setIcon(svg_icon("moon", color=get_tokens(mode)["text_secondary"], size=14, mode=mode))

    def toggle_theme_mode(self):
        """Toggles between Light Mode and Dark Mode and persists the setting."""
        from services.theme_manager import ThemeManager
        new_mode = ThemeManager.LIGHT if ThemeManager.is_dark() else ThemeManager.DARK
        self.apply_theme_mode(new_mode, save_config=True)

    def apply_theme_mode(self, mode: str, save_config: bool = False):
        """Applies the given theme mode across the entire application and refreshes item colors."""
        from services.theme_manager import ThemeManager
        mode = ThemeManager.DARK if str(mode).lower() == ThemeManager.DARK else ThemeManager.LIGHT
        if self.config_manager:
            self.config_manager.theme_mode = mode
            if save_config:
                self.config_manager.save()
        ThemeManager.apply_theme(mode)
        self._apply_chrome_theme()
        self._update_theme_toggle_btn()
        self._refresh_global_ai_queue_bar()
        self._refresh_sidebar_status_card()

        # Refresh project list & table row colors across all workspace pages
        for ws in self.workspace_pages:
            ws.refresh_theme_colors()
        bg_tab = self._get_loaded_tab("batch_generate")
        if bg_tab is not None and bg_tab.current_project:
            for r in list(getattr(bg_tab, "copied_rows", [])):
                bg_tab.change_row_color(r, copied=True)
        atlas_tab = self._get_loaded_tab("creative_atlas")
        if atlas_tab is not None and hasattr(atlas_tab, "refresh_theme"):
            atlas_tab.refresh_theme()

    def open_import_dialog(self):
        """Opens the clipboard import dialog targeting the currently active Project Workspace."""
        ws = self.active_workspace
        if not ws or not ws.storage_manager.get_base_path():
            ws_name = f"【{ws.workspace_name}】" if ws else "当前工作区"
            QMessageBox.warning(self, "错误", f"请先为{ws_name}设置独立存储路径后再导入项目！")
            return

        dialog = ImportDialog(
            ws.storage_manager,
            self,
            config_manager=self.config_manager,
            workspace_page=ws,
            defer_downloads=True,
        )
        if dialog.exec() == ImportDialog.DialogCode.Accepted:
            ws.reload_projects_list()
            vr_tab = self._get_loaded_tab("visual_review")
            if vr_tab is not None:
                vr_tab.refresh_flowcue_tasks()
            for proj_id, dl_url, proj_dir in list(getattr(dialog, "created_downloads", []) or []):
                self.start_background_download(proj_id, dl_url, proj_dir, workspace_page=ws)

    def restart_application(self):
        """Cleanly tears down services & launches a fresh process so updated QT_SCALE_FACTOR takes effect."""
        try:
            sv_tab = self._get_loaded_tab("story_video")
            if sv_tab is not None:
                sv_tab._flush_final_review_save()
        except Exception:
            pass
        try:
            if getattr(self, "compute_worker", None):
                self.compute_worker.shutdown(wait=False)
        except Exception:
            pass
        try:
            from services.thumb_cache import get_async_thumb_loader
            get_async_thumb_loader().shutdown()
        except Exception:
            pass
        try:
            if hasattr(self, "colab_scheduler") and self.colab_scheduler:
                self.colab_scheduler.cleanup()
        except Exception:
            pass
        try:
            if hasattr(self, "agy_runner") and self.agy_runner:
                self.agy_runner.stop_all()
        except Exception:
            pass
        try:
            if hasattr(self, "mcp_bridge") and self.mcp_bridge:
                self.mcp_bridge.stop()
        except Exception:
            pass
        try:
            if hasattr(self, "plugin_server") and self.plugin_server:
                self.plugin_server.stop()
        except Exception:
            pass
        for ws in list(getattr(self, "workspace_pages", [])):
            try:
                ws.cleanup()
            except Exception:
                pass
        for key in ("story_video", "visual_review", "browser_manager", "hosted_mode", "gpt_image"):
            w = self._get_loaded_tab(key)
            if w and hasattr(w, "cleanup"):
                try:
                    w.cleanup()
                except Exception:
                    pass
        br_tab = self._get_loaded_tab("batch_reels")
        if br_tab is not None and hasattr(br_tab, "shutdown"):
            try:
                br_tab.shutdown()
            except Exception:
                pass

        child_env = dict(os.environ)
        child_env.pop("QT_SCALE_FACTOR", None)
        if getattr(sys, "frozen", False):
            cmd = [sys.executable] + list(sys.argv[1:])
        else:
            main_py = str(Path(__file__).resolve().parent.parent / "main.py")
            cmd = [sys.executable, main_py]
        try:
            subprocess.Popen(cmd, env=child_env, close_fds=True)
        except Exception as e:
            QMessageBox.warning(self, "重启失败", f"无法自动重启程序，请手动关闭后重新打开。\n{e}")
            return
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app:
            app.quit()

    def _schedule_dock_header_pill(self):
        t = getattr(self, "_dock_pill_timer", None)
        if t is not None:
            t.start()
        else:
            self._refresh_dock_header_pill()

    def _refresh_dock_header_pill(self):
        btn = getattr(self, "btn_header_dock_pill", None)
        dock = getattr(self, "browser_dock_manager", None)
        if btn is None or dock is None:
            return
        from services.browser_dock_manager import get_dock_mode_label, get_dock_mode_short_label
        snap = dock.snapshot()
        if not snap.get("enabled"):
            btn.setText("📐 工位已关")
            btn.setToolTip("全局浏览器固定工位当前已暂停（点击可快速开启或切换 9 种宫格布局）")
            return
        mode_lbl = get_dock_mode_short_label(snap.get("mode"))
        mode_full = get_dock_mode_label(snap.get("mode"))
        used = int(snap.get("used_slots") or 0)
        cap = int(snap.get("max_slots") or 4)
        zoom = int(snap.get("zoom_pct") or 50)
        if used > 0:
            btn.setText(f"📐 {mode_lbl} ({used}/{cap}) · {zoom}%")
        else:
            btn.setText(f"📐 {mode_lbl} · {zoom}%")
        usage = dock.describe_usage() if hasattr(dock, "describe_usage") else ""
        usage_line = f" | 分布：{usage}" if usage else ""
        btn.setToolTip(
            f"全局固定工位：{mode_full}（占用 {used}/{cap}{usage_line}，网页缩放 {zoom}% · 绝不置顶）\n"
            "点击打开「工位实时总控面板」切换 9 种宫格布局、手动调整配额或一键校准 50%"
        )

    def _switch_browser_dock_mode(self, mode: str, *, enabled: bool | None = None):
        from services.browser_dock_manager import BrowserDockSlotManager
        norm_mode = BrowserDockSlotManager.normalize_mode(mode)
        if self.config_manager:
            if enabled is not None:
                self.config_manager.browser_dock_enabled = bool(enabled)
            self.config_manager.browser_dock_mode = norm_mode
            self.config_manager.save()
        dock = getattr(self, "browser_dock_manager", None)
        if dock is not None:
            dock.sync_from_config(self.config_manager)
            if dock.enabled and getattr(self, "plugin_server", None) is not None:
                try:
                    self.plugin_server.tile_all_online_clients(raise_no_activate=True)
                except Exception:
                    pass
        self._refresh_dock_header_pill()

    def _open_dock_quick_menu(self):
        dock = getattr(self, "browser_dock_manager", None)
        btn = getattr(self, "btn_header_dock_pill", None)
        if dock is None or btn is None:
            return
        from views.dock_dashboard_popup import DockDashboardDialog
        dlg = getattr(self, "_dock_dashboard_dialog", None)
        if dlg is None:
            dlg = DockDashboardDialog(main_window=self, parent=self)
            self._dock_dashboard_dialog = dlg
        if dlg.isVisible():
            dlg.refresh_state(force=True)
            dlg.raise_()
            dlg.activateWindow()
            return
        dlg.refresh_state(force=True)
        dlg.adjustSize()
        anchor = btn.mapToGlobal(btn.rect().bottomLeft())
        x = max(8, anchor.x() - max(0, dlg.width() - btn.width()))
        y = anchor.y() + 6
        dlg.move(x, y)
        dlg.show()
        dlg.raise_()

    def open_settings_dialog(self, initial_tab: int = 0):
        """Opens the Unified Settings Center (all paths, AI engine, GPT, Story, Appearance)."""
        from views.unified_settings_dialog import UnifiedSettingsDialog
        dialog = UnifiedSettingsDialog(self, initial_tab=initial_tab, parent=self)
        if dialog.exec() == UnifiedSettingsDialog.DialogCode.Accepted:
            self._refresh_global_ai_queue_bar()
            br_tab = self._get_loaded_tab("batch_reels")
            if br_tab is not None and getattr(br_tab, "_engine_ready", False) and hasattr(br_tab, "_sync_flowcue_api_keys"):
                try:
                    br_tab._sync_flowcue_api_keys()
                except Exception:
                    pass
            if getattr(dialog, "ui_scale_changed", False):
                pct = int(round(float(getattr(self.config_manager, "ui_scale", 1.0) or 1.0) * 100))
                reply = QMessageBox.question(
                    self,
                    "重启生效新缩放比例",
                    f"设置已保存！界面缩放比例已调整为 {pct}%。\n\n"
                    "是否立即自动重启 FlowCue 以应用新缩放比例？\n（若选「否」，将在下次打开软件时生效）",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    self.restart_application()

    def open_legacy_rules_dialog(self):
        """Opens the detailed Flow口播 rules/points/Gladia/import-columns SettingsDialog."""
        from views.settings_dialog import SettingsDialog
        dialog = SettingsDialog(self.config_manager, self)
        if dialog.exec() == SettingsDialog.DialogCode.Accepted:
            self.apply_theme_mode(getattr(self.config_manager, "theme_mode", "light"), save_config=False)
            for ws in self.workspace_pages:
                if ws.detail_widget:
                    ws.detail_widget.set_config_manager(self.config_manager)
                    if ws.detail_widget.project_model:
                        ws.detail_widget.populate_segments_table()
            hm_tab = self._get_loaded_tab("hosted_mode")
            if hm_tab is not None and hasattr(hm_tab, "sync_from_config_manager"):
                hm_tab.sync_from_config_manager()
            br_tab = self._get_loaded_tab("batch_reels")
            if br_tab is not None and getattr(br_tab, "_engine_ready", False) and hasattr(br_tab, "_sync_flowcue_api_keys"):
                try:
                    br_tab._sync_flowcue_api_keys()
                except Exception:
                    pass
            if getattr(dialog, "ui_scale_changed", False):
                pct = int(round(float(getattr(self.config_manager, "ui_scale", 1.0) or 1.0) * 100))
                reply = QMessageBox.question(
                    self,
                    "重启生效新缩放比例",
                    f"设置已保存！界面缩放比例已调整为 {pct}%。\n\n"
                    "是否立即自动重启 FlowCue 以应用新缩放比例？\n（若选「否」，将在下次打开软件时生效）",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    self.restart_application()

    def on_project_clicked(self, item):
        if self.active_workspace is not None:
            self.active_workspace.on_project_clicked(item)

    def on_project_double_clicked(self, item):
        if self.active_workspace is not None:
            self.active_workspace.on_project_double_clicked(item)

    def show_project_context_menu(self, pos):
        if self.active_workspace is not None:
            self.active_workspace.show_project_context_menu(pos)

    def rename_project(self, item):
        if self.active_workspace is not None:
            self.active_workspace.rename_project(item)

    def start_background_download(self, project_id, url, project_dir, workspace_page=None):
        """Enqueues a background Google Drive / local media import into the throttled worker queue."""
        if not url or not project_dir:
            return

        dl_key = self._dl_key(project_dir)
        if not dl_key:
            return
        if dl_key in self.active_downloads or any(item[0] == dl_key for item in self._pending_downloads):
            return

        proj_path_obj = Path(project_dir)
        self._pending_downloads.append((dl_key, project_id, url, proj_path_obj))
        self._pump_background_downloads()

    def _pump_background_downloads(self):
        """Starts queued DownloadThreads up to _max_concurrent_downloads (default 3) with safe QThread ownership."""
        max_conc = max(1, int(getattr(self, "_max_concurrent_downloads", 3) or 3))
        if not self._pending_downloads or len(self.active_downloads) >= max_conc:
            return

        from services.downloader import DownloadThread
        while self._pending_downloads and len(self.active_downloads) < max_conc:
            dl_key, _project_id, url, proj_path_obj = self._pending_downloads.pop(0)
            if dl_key in self.active_downloads:
                continue
            downloads_dir = proj_path_obj / "downloads"
            gd_cookies = str(getattr(self.config_manager, "gdrive_cookies_file", "") or "").strip()
            thread = DownloadThread(url, downloads_dir, parent=self, cookies_file=gd_cookies)
            self.active_downloads[dl_key] = thread

            thread.status_signal.connect(
                lambda msg, k=dl_key, p_dir=proj_path_obj: self.on_background_download_status(msg, k, p_dir)
            )
            thread.finished_signal.connect(
                lambda success, msg, k=dl_key, p_dir=proj_path_obj, th=thread: self.on_background_download_finished(
                    success, msg, k, p_dir, thread_ref=th
                )
            )
            thread.finished.connect(
                lambda k=dl_key, th=thread: self._on_download_qthread_exited(k, th)
            )
            thread.start()

    def _on_download_qthread_exited(self, dl_key, thread_ref):
        """Releases Python/Qt ownership ONLY after the OS thread has genuinely exited (prevents qFatal crash)."""
        if self.active_downloads.get(dl_key) is thread_ref:
            self.active_downloads.pop(dl_key, None)
        self._finishing_downloads.discard(thread_ref)
        try:
            thread_ref.deleteLater()
        except RuntimeError:
            pass
        self._pump_background_downloads()

    def on_background_download_status(self, msg, dl_key, project_dir=None):
        """Dispatches status updates strictly to the owning workspace detail widget."""
        target_dir = project_dir if project_dir is not None else dl_key
        ws = self.find_workspace_for_project_path(target_dir)
        dw = ws.detail_widget if ws else None
        if dw and dw.project_path and self._dl_key(dw.project_path) == dl_key:
            dw.on_download_status_updated(msg)

    def on_background_download_finished(self, success, msg, dl_key, project_dir=None, *, thread_ref=None):
        """Updates project metadata on download completion while keeping QThread alive until QThread.finished."""
        popped = self.active_downloads.pop(dl_key, None)
        th = thread_ref or popped
        if th is not None:
            try:
                if th.isRunning():
                    self._finishing_downloads.add(th)
            except RuntimeError:
                pass

        proj_path = Path(project_dir) if project_dir is not None else self.storage_manager.resolve_path(dl_key)
        if proj_path.exists():
            from models.project_model import ProjectModel
            try:
                proj = ProjectModel(proj_path)
                proj.rename_images()
                proj.update_media_files()
            except Exception as e:
                print(f"Error updating project files: {e}")

        ws = self.find_workspace_for_project_path(proj_path)
        dw = ws.detail_widget if ws else None
        if dw and dw.project_path and self._dl_key(dw.project_path) == self._dl_key(proj_path):
            dw.on_download_finished(success, msg)
        if ws is not None:
            ws.rescan_project_statuses()
        self._pump_background_downloads()

    def open_update_dialog(self):
        from views.update_dialog import UpdateDialog
        dlg = UpdateDialog(self, auto_check=True)
        dlg.exec()

    def _apply_update_badge_state(self):
        """发现新版本后在侧栏底栏保持醒目红标，防止切换主题或折叠侧栏时被重置回「更新」。"""
        ver = str(getattr(self, "_available_update_version", "") or "").lstrip("vV").strip()
        btn = getattr(self, "btn_check_update", None)
        if btn is None or not ver:
            return
        collapsed = bool(getattr(self, "_sidebar_collapsed", False))
        from version import __version__
        btn.setText("" if collapsed else f"🆕 v{ver}")
        btn.setToolTip(f"发现新版本 v{ver}（当前 v{__version__}），点击查看并一键更新")
        btn.setStyleSheet(
            "QPushButton { background-color: #DC2626; color: white; font-size: 11px;"
            " font-weight: bold; padding: 3px 6px; border-radius: 4px; border: none; }"
            "QPushButton:hover { background-color: #B91C1C; }"
        )

    def _silent_update_check(self):
        """启动后静默检查一次；有新版本时仅把按钮改成醒目提示，不弹窗打扰。"""
        try:
            from services.updater import CheckUpdateThread
            self._silent_check_thread = CheckUpdateThread()

            def _done(res):
                if res.get("has_update") or res.get("remote_newer"):
                    self._available_update_version = str(res.get("version") or "").lstrip("vV").strip()
                    self._apply_update_badge_state()
            self._silent_check_thread.finished_signal.connect(_done)
            self._silent_check_thread.start()
        except Exception:
            pass

    def delete_selected_project(self):
        if self.active_workspace is not None:
            self.active_workspace.delete_selected_project()

    def open_template_config_dialog(self):
        """Opens the templates and motions configuration dialog."""
        from views.template_config_dialog import TemplateConfigDialog
        dialog = TemplateConfigDialog(self.template_manager, self)
        dialog.exec()
        # Refresh project details dropdowns across all workspace pages that have a loaded project
        for ws in self.workspace_pages:
            if ws.detail_widget and ws.detail_widget.project_model:
                ws.detail_widget.refresh_template_comboboxes()
        bg_tab = self._get_loaded_tab("batch_generate")
        if bg_tab is not None:
            bg_tab.refresh_template_list()

    def open_mcp_config_dialog(self):
        """Opens the MCP connection & configuration dialog for Antigravity/Codex/Muse."""
        from views.mcp_config_dialog import MCPConfigDialog
        dlg = MCPConfigDialog(self.workspace_dir, mcp_bridge=getattr(self, "mcp_bridge", None), parent=self)
        dlg.exec()

    def _on_mcp_bridge_event(self, event: str, payload: dict):
        """Handles live refresh events emitted by FlowCue MCP Server via local IPC bridge."""
        ev = str(event or "refresh_all")
        if ev in ("presets_changed", "refresh_all"):
            if self.template_manager:
                self.template_manager.load_all()
            for ws in self.workspace_pages:
                if ws.detail_widget and ws.detail_widget.project_model:
                    ws.detail_widget.refresh_template_comboboxes()
            bg_tab = self._get_loaded_tab("batch_generate")
            if bg_tab is not None:
                bg_tab.refresh_template_list()

        if ev in ("projects_changed", "refresh_all"):
            target_ws_id = (payload or {}).get("workspace_id")
            for ws in self.workspace_pages:
                if target_ws_id and ws.workspace_id != target_ws_id:
                    continue
                if ws.storage_manager.get_base_path():
                    ws.reload_projects_list()
                dw = ws.detail_widget
                if dw and dw.project_path and Path(dw.project_path).is_dir():
                    target_pid = str((payload or {}).get("project_id") or "").strip()
                    cur_pid = str(getattr(dw.project_model, "project_id", "") or "")
                    if not target_pid or target_pid == cur_pid:
                        dw.set_project(dw.project_path)
            vr_tab = self._get_loaded_tab("visual_review")
            if vr_tab is not None:
                vr_tab.refresh_flowcue_tasks()
            br_tab = self._get_loaded_tab("batch_reels")
            if br_tab is not None:
                br_tab.refresh_merged_projects_list()

        if ev in ("story_changed", "refresh_all"):
            if self.config_manager:
                self.config_manager.load()
            sv_tab = self._get_loaded_tab("story_video")
            gpt_tab = self._get_loaded_tab("gpt_image")
            if sv_tab is not None:
                sv_tab.txt_root_dir.setText(str(getattr(self.config_manager, "story_root_dir", "") or ""))
                if sv_tab.get_story_root_dir():
                    sv_tab.reload_story_projects(from_watcher=False)
                elif gpt_tab is not None:
                    gpt_tab.refresh_projects_list(force_story_refresh=True)
            elif gpt_tab is not None:
                gpt_tab.refresh_projects_list(force_story_refresh=True)
        if ev == "story_edit_progress":
            sv_tab = self._get_loaded_tab("story_video")
            if sv_tab is not None:
                sv_tab.on_story_edit_progress(payload or {})
        if ev in ("gpt_images_changed", "refresh_all"):
            gpt_tab = self._get_loaded_tab("gpt_image")
            if gpt_tab is not None:
                gpt_tab.reload_from_disk(payload or {})
        if ev in ("batch_projects_changed", "refresh_all"):
            if self.config_manager:
                self.config_manager.load()
            bg_tab = self._get_loaded_tab("batch_generate")
            if bg_tab is not None:
                bg_tab.reload_from_disk(
                    select_project_id=str((payload or {}).get("project_id") or "")
                )
        if ev in ("atlas_changed", "refresh_all"):
            atlas_tab = self._get_loaded_tab("creative_atlas")
            if atlas_tab is not None:
                atlas_tab.reload_atlas()
        if ev in ("bgm_changed", "refresh_all"):
            bgm_tab = self._get_loaded_tab("bgm_library")
            if bgm_tab is not None:
                bgm_tab.reload_all()
            sv_tab = self._get_loaded_tab("story_video")
            if sv_tab is not None and hasattr(sv_tab, "refresh_bgm_selector"):
                sv_tab.refresh_bgm_selector()
        if ev in ("quick_review_changed", "refresh_all"):
            vr_tab = self._get_loaded_tab("visual_review")
            if vr_tab is not None and hasattr(vr_tab, "reload_review_states_from_disk"):
                vr_tab.reload_review_states_from_disk(payload or {})
        if ev in ("duet_changed", "refresh_all"):
            duet_tab = self._get_loaded_tab("duet_video")
            if duet_tab is not None and hasattr(duet_tab, "reload_all"):
                duet_tab.reload_all()

    def open_agy_config_dialog(self, initial_tab: int = 1):
        from views.agy_config_dialog import AgyConfigDialog
        dlg = AgyConfigDialog(self.agy_runner, self, initial_tab=initial_tab)
        dlg.exec()
        self._refresh_global_ai_queue_bar()
        gpt_tab = self._get_loaded_tab("gpt_image")
        if gpt_tab is not None:
            gpt_tab._refresh_ai_pipeline_bar()

    def _on_global_ai_stop_all(self):
        if self.agy_runner:
            self.agy_runner.stop_all()
            self._refresh_global_ai_queue_bar()

    def _refresh_global_ai_queue_bar(self):
        if not hasattr(self, "btn_agy_engine") or self.btn_agy_engine is None:
            return
        if not getattr(self, "agy_runner", None):
            return
        r_cnt, q_cnt = self.agy_runner.get_counts()
        cfg = self.agy_runner.get_config()
        max_c = int(cfg.get("max_concurrency", 1) or 1)
        model_lbl = str(cfg.get("model") or "默认模型")
        total_active = int(r_cnt) + int(q_cnt)
        mode = self._cur_theme_mode()
        t = get_tokens(mode)

        if total_active > 0:
            self.btn_agy_engine.setText(f"AI 队列 ({r_cnt}执行 / {q_cnt}排队)")
            apply_widget_role(self.btn_agy_engine, variant="primary", size="sm")
            self.btn_agy_engine.setIcon(svg_icon("cpu_ai", color=t["accent_primary_fg"], size=14, mode=mode))
            active_jobs = [
                j for j in self.agy_runner.list_jobs()
                if j.get("status") in ("running", "downloading")
            ]
            if active_jobs:
                parts = []
                for aj in active_jobs[:2]:
                    p_short = str(aj.get("project_name") or "")[:24]
                    st_short = str(aj.get("stage_short") or "")
                    st_txt = str(aj.get("status_text") or "")[:28]
                    parts.append(f"[{st_short}] {p_short} ({st_txt})")
                extra = f" 等 {len(active_jobs)} 路" if len(active_jobs) > 2 else ""
                summary = f"并发 {r_cnt}/{max_c} · 排队 {q_cnt} ｜ " + "  ·  ".join(parts) + extra
            else:
                summary = f"并发 {r_cnt}/{max_c} · 排队 {q_cnt} ｜ 等待启动下一项任务..."
            if hasattr(self, "lbl_global_ai_queue"):
                self.lbl_global_ai_queue.setText(summary)
                self.lbl_global_ai_queue.setToolTip(summary)
            if hasattr(self, "btn_global_ai_stop_all"):
                self.btn_global_ai_stop_all.setEnabled(True)
            if hasattr(self, "lbl_sidebar_ai_status"):
                self.lbl_sidebar_ai_status.setText(f"AI {r_cnt}运行")
                apply_widget_role(self.lbl_sidebar_ai_status, badge="running")
        else:
            self.btn_agy_engine.setText("AI 队列 (空闲)")
            apply_widget_role(self.btn_agy_engine, variant="ai", size="sm")
            self.btn_agy_engine.setIcon(svg_icon("cpu_ai", color=t["accent_ai_fg"], size=14, mode=mode))
            to_val = int(cfg.get("stage_timeout_sec", 0) or 0)
            to_tag = "不限时" if to_val <= 0 else f"超时{to_val}s"
            route_hint = ""
            if cfg.get("stage_routing_enabled", True):
                lm = str(cfg.get("light_model") or "").strip()
                lm_short = lm.replace("gemini-4-", "").replace("gemini-", "") if lm else "随主力"
                route_hint = f" · 省额路由(轻:{lm_short})"
            idle_txt = f"就绪 · 最大并发 {max_c} 路 · 模型: {model_lbl}{route_hint} · {to_tag}（全自动生图与故事视频 AI 任务统一在此调度）"
            if hasattr(self, "lbl_global_ai_queue"):
                self.lbl_global_ai_queue.setText(idle_txt)
                self.lbl_global_ai_queue.setToolTip(idle_txt)
            if hasattr(self, "btn_global_ai_stop_all"):
                self.btn_global_ai_stop_all.setEnabled(False)
            if hasattr(self, "lbl_sidebar_ai_status"):
                self.lbl_sidebar_ai_status.setText("AI 空闲")
                apply_widget_role(self.lbl_sidebar_ai_status, badge="ai")

    def _on_agy_queue_changed(self, _running_count: int, _queued_count: int):
        self._refresh_global_ai_queue_bar()

    def open_batch_video_check_dialog(self, workspace_page=None):
        """Opens batch video completeness dialog scoped strictly to target/active workspace's checked projects."""
        ws = workspace_page or self.active_workspace
        if not ws:
            return
        projects = ws.storage_manager.list_projects()
        if not projects:
            QMessageBox.warning(self, "提示", f"【{ws.workspace_name}】当前存储路径下没有找到任何项目！")
            return

        if ws.list_projects.count() > 0:
            checked_paths = ws.get_checked_project_paths()
            if not checked_paths:
                QMessageBox.information(
                    self,
                    "未勾选项目",
                    f"【{ws.workspace_name}】当前未勾选任何项目！\n\n请先在左侧项目列表中勾选需要核查与归位的任务。",
                )
                return
            projects = [p for p in projects if ws._norm_project_key(p.get("path")) in checked_paths]
            if not projects:
                QMessageBox.information(self, "提示", "勾选的项目均不存在或已被移除，请刷新后重试。")
                return

        base_storage_path = ws.storage_manager.get_base_path()
        from views.video_check_dialog import BatchVideoCheckDialog
        dialog = BatchVideoCheckDialog(projects, base_storage_path, self)
        dialog.exec()

    def _schedule_plugin_status_ui(self, *_args):
        if hasattr(self, "_plugin_status_timer") and not self._plugin_status_timer.isActive():
            self._plugin_status_timer.start()

    def _set_plugin_status_badge(self, text: str, style: str, tooltip: str = ""):
        if not hasattr(self, "lbl_plugin_status"):
            return
        sig = (text, style, tooltip)
        if getattr(self, "_last_plugin_status_sig", None) == sig:
            return
        self._last_plugin_status_sig = sig
        self.lbl_plugin_status.setText(text)
        self.lbl_plugin_status.setStyleSheet(style)
        if tooltip is not None:
            self.lbl_plugin_status.setToolTip(tooltip)

    def update_plugin_status_ui(self, info=None):
        """Updates the plugin connection status (coalesced & style-cached)."""
        if hasattr(self, "lbl_plugin_status"):
            if not hasattr(self, "plugin_server") or not self.plugin_server:
                self._set_plugin_status_badge(
                    "🔌 插件未连接",
                    "color: #64748B; font-size: 12px; font-weight: bold; padding: 4px 8px; border: 1px solid #CBD5E1; border-radius: 4px; background-color: #F8FAFC;",
                )
                return

            if not self.plugin_server.is_running():
                self._set_plugin_status_badge(
                    "⚪ 未开启识别（手动模式）",
                    "color: #64748B; font-size: 12px; font-weight: bold; padding: 4px 8px; border: 1px solid #CBD5E1; border-radius: 4px; background-color: #F8FAFC;",
                    "需要全局托管时，到「🤖 全局托管」页点击「🔌 开始识别浏览器」",
                )
                return

            try:
                clients = self.plugin_server.get_online_clients(platform="flow")
                rh_clients = self.plugin_server.get_online_clients(platform="runninghub")
            except TypeError:
                clients = [c for c in self.plugin_server.get_online_clients() if c.get("platform", "flow") != "runninghub"]
                rh_clients = [c for c in self.plugin_server.get_online_clients() if c.get("platform") == "runninghub"]
            count = len(clients)
            rh_count = len(rh_clients)
            if count == 0 and rh_count == 0:
                self._set_plugin_status_badge(
                    "🟡 识别中，等待浏览器连接...",
                    "color: #D97706; font-size: 12px; font-weight: bold; padding: 4px 8px; border: 1px solid #FCD34D; border-radius: 4px; background-color: #FEF3C7;",
                )
            else:
                parts = []
                if count > 0:
                    pts_summary = ", ".join(f"{(c.get('email') or c.get('client_id', '')).split('@')[0]}:{c.get('remaining_points', 0)}分" for c in clients[:3])
                    if len(clients) > 3:
                        pts_summary += "..."
                    parts.append(f"Flow {count} 个 ({pts_summary})")
                if rh_count > 0:
                    parts.append(f"RunningHub {rh_count} 个")
                text = "🟢 插件在线: " + " | ".join(parts)
                self._set_plugin_status_badge(
                    text,
                    "color: #059669; font-size: 12px; font-weight: bold; padding: 4px 8px; border: 1px solid #A7F3D0; border-radius: 4px; background-color: #ECFDF5;",
                )

    def manual_refresh_plugin_points(self):
        """Broadcasts get_points RPC request to all connected browsers to probe points."""
        if not hasattr(self, "plugin_server") or not self.plugin_server:
            QMessageBox.warning(self, "提示", "插件服务未启动。")
            return

        # 与「全局托管 → 刷新积分」走同一套逻辑：未开启识别时先开启，等待浏览器连上后再读积分
        if hasattr(self, "hosted_mode"):
            self.hosted_mode.on_refresh_points()
            return

        clients = self.plugin_server.get_online_clients()
        if not clients:
            QMessageBox.information(self, "提示", "当前没有在线的浏览器插件。请先打开 Google Flow 网页。")
            return

        sent_count = self.plugin_server.query_all_clients_points()
        if hasattr(self, "lbl_plugin_status"):
            self.lbl_plugin_status.setText("⏳ 正在探测各浏览器最新点数...")
            self.lbl_plugin_status.setStyleSheet("color: #D97706; font-size: 12px; font-weight: bold; padding: 4px 8px; border: 1px solid #FCD34D; border-radius: 4px; background-color: #FEF3C7;")
            QTimer.singleShot(2500, self.update_plugin_status_ui)
        else:
            self.statusBar().showMessage(f"已向 {sent_count} 个浏览器发送探测点数指令...", 3000)

    def on_plugin_alarm_detected(self, alarm_info):
        """Handles safety / unusual activity limit notification from Google Flow plugin."""
        client_id = alarm_info.get("client_id", "")
        msg = alarm_info.get("message", "检测到 Google 安全限制（异常活动）")
        if hasattr(self, "lbl_plugin_status"):
            self.lbl_plugin_status.setText(f"🚨 {client_id} 安全风控挂起")
            self.lbl_plugin_status.setStyleSheet("color: #DC2626; font-size: 12px; font-weight: bold; padding: 4px 8px; border: 1px solid #DC2626; border-radius: 4px; background-color: #FEE2E2;")
        QMessageBox.warning(
            self, "Google 安全限制警报",
            f"收到浏览器 Worker 【{client_id}】的告警：\n\n{msg}\n\n"
            "建议：请切到该浏览器窗口查看并手动消除网页安全验证，或等待插件自动刷新重试。"
        )

    def select_all_projects_for_pipeline(self):
        if self.active_workspace is not None:
            self.active_workspace.select_all_projects()

    def deselect_all_projects_for_pipeline(self):
        if self.active_workspace is not None:
            self.active_workspace.deselect_all_projects()

    def select_project_by_info(self, proj_info):
        """Selects and opens project in UI given its info dict (auto-switching to owning workspace)."""
        target_path = proj_info.get("path") if isinstance(proj_info, dict) else str(proj_info)
        ws = self.find_workspace_for_project_path(target_path) or self.active_workspace
        if not ws:
            return
        if hasattr(self, "main_tab_widget"):
            self.main_tab_widget.setCurrentWidget(ws)
        target_key = self._norm_path_key(target_path)
        for i in range(ws.list_projects.count()):
            item = ws.list_projects.item(i)
            if self._norm_path_key(item.data(Qt.ItemDataRole.UserRole)) == target_key:
                ws.list_projects.setCurrentItem(item)
                ws.detail_widget.set_project(target_path)
                break

    def batch_rename_all_images(self, workspace_page=None):
        """Iterates strictly through projects in the target workspace and auto-renames their images."""
        ws = workspace_page or self.active_workspace
        if not ws:
            return
        projects = ws.storage_manager.list_projects()
        if not projects:
            QMessageBox.information(self, "提示", f"【{ws.workspace_name}】当前没有任何项目。")
            return

        try:
            projects.sort(key=lambda p: int(p.get("index_str", "0")))
        except Exception:
            projects.sort(key=lambda p: p.get("id", ""))

        reply = QMessageBox.question(
            self, "确认批量重命名",
            f"是否要为工作区【{ws.workspace_name}】下的所有项目自动重命名里面的图片？\n\n"
            "(规则：仅在本工作区存储路径内依次命名为 FC0001.jpg, FC0002.jpg... 与其它工作区互不干扰)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            from models.project_model import ProjectModel
            total_renamed = 0
            current_idx = 1
            for p in projects:
                proj_path = ws.storage_manager.resolve_path(p["id"])
                try:
                    proj = ProjectModel(proj_path)
                    renamed, current_idx = proj.rename_images(start_idx=current_idx, return_next_idx=True)
                    total_renamed += renamed
                except Exception as e:
                    print(f"Failed to rename project {p['id']}: {e}")

            current_item = ws.list_projects.currentItem()
            if current_item:
                ws.on_project_clicked(current_item)
            QMessageBox.information(self, "完成", f"【{ws.workspace_name}】批量重命名完成，共重命名了 {total_renamed} 张图片！")

    def _on_main_tab_changed(self, index):
        """Handles top-level tab switches across multiple workspaces and lazy feature tabs."""
        if getattr(self, "_swapping_lazy_tab", False):
            return
        current_w = self.main_tab_widget.widget(index)
        if current_w is not None:
            try:
                is_placeholder = bool(current_w.property("flowcue_lazy_placeholder"))
                tab_key = str(current_w.property("flowcue_tab_key") or "")
            except Exception:
                is_placeholder = False
                tab_key = ""
            if is_placeholder and tab_key:
                loaded_w = self._ensure_tab_loaded(tab_key)
                if loaded_w is not None:
                    current_w = loaded_w
            try:
                if current_w.property("_pending_theme_mode") is not None:
                    current_w.setProperty("_pending_theme_mode", None)
                    from services.theme_manager import ThemeManager
                    ThemeManager.refresh_widget_style(current_w, recursive=True, adapt_items=True)
            except Exception:
                pass

        is_ws_page = isinstance(current_w, ProjectWorkspacePage) and current_w in self.workspace_pages
        if hasattr(self, "workspace_action_bar") and self.workspace_action_bar is not None:
            self.workspace_action_bar.setVisible(is_ws_page)
        self._sync_sidebar_selection()
        if is_ws_page:
            prev_id = self._active_workspace_page.workspace_id if self._active_workspace_page else ""
            self._active_workspace_page = current_w
            self._sync_top_bar_workspace_ui()
            if prev_id != current_w.workspace_id:
                self._persist_workspaces_to_config()

        hm_tab = self._get_loaded_tab("hosted_mode")
        if hm_tab is not None and current_w is hm_tab:
            if hasattr(hm_tab, "refresh_workspace_combo"):
                hm_tab.refresh_workspace_combo()
        sv_tab = self._get_loaded_tab("story_video")
        if sv_tab is not None:
            if current_w is sv_tab:
                if hasattr(sv_tab, "reset_review_tab_to_segments"):
                    sv_tab.reset_review_tab_to_segments()
                import time as _t
                if hasattr(sv_tab, "reload_story_projects") and sv_tab.get_story_root_dir():
                    if not sv_tab.projects or (_t.monotonic() - getattr(sv_tab, "_last_story_scan_at", 0.0) > 5.0):
                        sv_tab.reload_story_projects(from_watcher=True)
                if hasattr(sv_tab, "_refresh_rh_clients"):
                    sv_tab._refresh_rh_clients()
            else:
                if hasattr(sv_tab, "reset_review_tab_to_segments"):
                    sv_tab.reset_review_tab_to_segments()
                else:
                    rw = getattr(sv_tab, "review_widget", None)
                    if rw is not None and hasattr(rw, "stop_all_video_previews"):
                        rw.stop_all_video_previews()
        gpt_tab = self._get_loaded_tab("gpt_image")
        if gpt_tab is not None and current_w is gpt_tab:
            gpt_tab.refresh_projects_list(force_story_refresh=False)
        vr_tab = self._get_loaded_tab("visual_review")
        if vr_tab is not None:
            if current_w is vr_tab:
                vr_tab.refresh_flowcue_tasks()
            else:
                vr_tab.stop_all_video_previews()
        br_tab = self._get_loaded_tab("batch_reels")
        if br_tab is not None and current_w is br_tab:
            br_tab.refresh_merged_projects_list()

    def _on_visual_review_updated(self, project_path_str):
        """Synchronizes review changes from VisualReviewTabWidget back to the owning workspace."""
        try:
            ws = self.find_workspace_for_project_path(project_path_str)
            if ws is None:
                ws = self.active_workspace
            if ws is None:
                return
            if ws.detail_widget and ws.detail_widget.project_path:
                if self._norm_path_key(ws.detail_widget.project_path) == self._norm_path_key(project_path_str):
                    ws.detail_widget.set_project(ws.detail_widget.project_path)
            ws.reload_projects_list()
        except Exception as e:
            print(f"Error syncing visual review update: {e}")

    def open_in_visual_review(self, project_path=None):
        """Switches to the Visual Review tab and selects the specified project."""
        if not hasattr(self, "visual_review_tab") or not self.visual_review_tab:
            return
        idx = self.main_tab_widget.indexOf(self.visual_review_tab)
        if idx >= 0:
            self.main_tab_widget.setCurrentIndex(idx)
        if project_path:
            self.visual_review_tab.select_project_by_path(project_path)

    def open_in_batch_reels(self, payload=None):
        """Switches to the Batch Reels tab and loads the merged video + SRT + word timings."""
        if not hasattr(self, "batch_reels_tab") or not self.batch_reels_tab:
            return
        idx = self.main_tab_widget.indexOf(self.batch_reels_tab)
        if idx >= 0:
            self.main_tab_widget.setCurrentIndex(idx)
        if payload:
            self.batch_reels_tab.load_flowcue_merged_task(payload)

    def open_batch_in_batch_reels(self, payloads=None):
        """Switches to the Batch Reels tab and batch-loads multiple merged videos + SRT + word timings."""
        if not hasattr(self, "batch_reels_tab") or not self.batch_reels_tab:
            return
        idx = self.main_tab_widget.indexOf(self.batch_reels_tab)
        if idx >= 0:
            self.main_tab_widget.setCurrentIndex(idx)
        if payloads:
            self.batch_reels_tab.load_flowcue_merged_tasks_batch(payloads)

    def _ensure_active_project_selected(self) -> bool:
        """Ensures a project is loaded in the active workspace's detail_widget."""
        ws = self.active_workspace
        if not ws:
            return False
        return ws.ensure_active_project_selected()

    def open_current_project_bulk_edit(self):
        """Opens the visual multi-select & preset batch manager dialog for the active workspace's current project."""
        if not self._ensure_active_project_selected():
            return
        self.detail_widget.open_bulk_edit_dialog()

    def open_current_project_table_import(self):
        """Opens the single-task Table Copy-Paste Import dialog for the active workspace's selected task."""
        ws = self.active_workspace
        if not ws:
            return
        if hasattr(self, "main_tab_widget") and self.main_tab_widget.currentWidget() is not ws:
            self.main_tab_widget.setCurrentWidget(ws)

        selected_items = ws.list_projects.selectedItems()
        if len(selected_items) > 1:
            QMessageBox.information(
                self,
                "仅支持单个任务",
                "「表格复制导入」仅支持选中单个任务后导入断行文案与图片名称，请只选中一个任务后再操作。",
            )
            return

        if selected_items:
            item = selected_items[0]
            path = item.data(Qt.ItemDataRole.UserRole)
            if path and (not ws.detail_widget.project_path or Path(ws.detail_widget.project_path) != Path(path)):
                ws.on_project_clicked(item)

        if not ws.detail_widget or not ws.detail_widget.project_model or not ws.detail_widget.project_path:
            QMessageBox.information(
                self,
                "请先选中任务",
                "该功能仅支持用户选中任务后，针对单个任务导入断行文案和图片名称。\n\n请先在左侧项目列表中点击选中一个任务！",
            )
            return

        ws.detail_widget.open_table_paste_import_dialog()

    def open_current_workspace_metadata_editor(self):
        """Opens the batch/single-cell Project Metadata Editor for all projects in the active workspace."""
        ws = self.active_workspace
        if not ws:
            return
        if hasattr(self, "main_tab_widget") and self.main_tab_widget.currentWidget() is not ws:
            self.main_tab_widget.setCurrentWidget(ws)
        ws.open_project_metadata_editor()

    def sync_all_workspace_resegment_ranges(self, min_sec: int, max_sec: int, exclude_detail=None):
        """Keeps inline re-segment spinboxes synchronized across all open workspace pages."""
        for ws in (self.get_all_workspaces() if hasattr(self, "get_all_workspaces") else []):
            d = getattr(ws, "detail_widget", None)
            if d is not None and d is not exclude_detail and hasattr(d, "sync_resegment_spinboxes"):
                try:
                    d.sync_resegment_spinboxes(min_sec, max_sec)
                except Exception:
                    pass

    def open_current_workspace_resegment_dialog(self):
        """Opens a dialog to re-segment the active project or all checked projects with persisted [min_sec, max_sec]."""
        ws = self.active_workspace
        if not ws:
            return
        from PyQt6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QSpinBox, QRadioButton, QPushButton, QMessageBox
        from views.project_detail.segments_mixin import SegmentsTableMixin

        cm = getattr(self, "config_manager", None)
        cur_min = int(getattr(cm, "resegment_min_sec", 8) or 8) if cm else 8
        cur_max = int(getattr(cm, "resegment_max_sec", 10) or 10) if cm else 10
        if cur_min > cur_max:
            cur_min, cur_max = cur_max, cur_min

        checked_items = []
        if getattr(ws, "list_projects", None) is not None:
            for i in range(ws.list_projects.count()):
                it = ws.list_projects.item(i)
                if it and it.checkState() == Qt.CheckState.Checked and it.data(Qt.ItemDataRole.UserRole):
                    checked_items.append((it.data(Qt.ItemDataRole.UserRole), it.text().replace("●", "").strip()))

        has_current = bool(ws.detail_widget and ws.detail_widget.project_path)
        if not has_current and not checked_items:
            QMessageBox.information(self, "提示", "请先选中一个项目或勾选需要重新分段的任务。")
            return

        dlg = QDialog(self)
        dlg.setWindowTitle("✂️ 重新分段（自定义秒数区间）")
        dlg.setMinimumWidth(420)
        lay = QVBoxLayout(dlg)
        lay.setSpacing(10)

        hint = QLabel(
            "按设定的目标秒数区间重新分段（不影响原「智能切分」）：\n"
            "• /// 等强制分段标记始终优先保留，绝不跨界合并\n"
            "• 最后一段凑不够时保持原样，不强凑、不拆短前段\n"
            "• 修改后的秒数区间自动永久保存，下次无需重设"
        )
        hint.setWordWrap(True)
        lay.addWidget(hint)

        range_row = QHBoxLayout()
        range_row.addWidget(QLabel("目标时长区间:"))
        spin_min = QSpinBox()
        spin_min.setRange(3, 15)
        spin_min.setValue(max(3, min(15, cur_min)))
        spin_min.setSuffix(" 秒")
        range_row.addWidget(spin_min)
        range_row.addWidget(QLabel("至"))
        spin_max = QSpinBox()
        spin_max.setRange(3, 15)
        spin_max.setValue(max(3, min(15, cur_max)))
        spin_max.setSuffix(" 秒")
        range_row.addWidget(spin_max)
        range_row.addStretch()
        lay.addLayout(range_row)

        def _clamp_min():
            if spin_min.value() > spin_max.value():
                spin_max.setValue(spin_min.value())

        def _clamp_max():
            if spin_max.value() < spin_min.value():
                spin_min.setValue(spin_max.value())

        spin_min.valueChanged.connect(_clamp_min)
        spin_max.valueChanged.connect(_clamp_max)

        rad_cur = QRadioButton("仅重新分段当前打开的项目")
        rad_cur.setEnabled(has_current)
        rad_chk = QRadioButton(f"批量重新分段当前工作区已勾选项目（{len(checked_items)} 个）")
        rad_chk.setEnabled(bool(checked_items))
        if has_current:
            rad_cur.setChecked(True)
        else:
            rad_chk.setChecked(True)
        lay.addWidget(rad_cur)
        lay.addWidget(rad_chk)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(dlg.reject)
        btn_ok = QPushButton("✂️ 开始重新分段")
        btn_ok.setStyleSheet("background-color: #0891B2; color: white; font-weight: bold; padding: 6px 14px; border-radius: 4px;")
        btn_ok.clicked.connect(dlg.accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        rmin = int(spin_min.value())
        rmax = int(spin_max.value())
        if rmin > rmax:
            rmin, rmax = rmax, rmin
        if cm:
            cm.resegment_min_sec = rmin
            cm.resegment_max_sec = rmax
            try:
                cm.save()
            except Exception:
                pass
        self.sync_all_workspace_resegment_ranges(rmin, rmax)

        if rad_cur.isChecked() and has_current:
            ws.detail_widget.resegment_current_project(rmin, rmax)
            return

        ok_cnt = 0
        fail_msgs = []
        cur_pp = str(ws.detail_widget.project_path) if (ws.detail_widget and ws.detail_widget.project_path) else ""
        for p_path, p_lbl in checked_items:
            if cur_pp and str(p_path) == cur_pp:
                ok_one, err_or_msg = ws.detail_widget.resegment_current_project(rmin, rmax, silent=True)
                if ok_one:
                    ok_cnt += 1
                else:
                    fail_msgs.append(f"{p_lbl}: {err_or_msg}")
            else:
                ok_one, _cnt, err_one = SegmentsTableMixin.resegment_project_model(p_path, rmin, rmax, cm)
                if ok_one:
                    ok_cnt += 1
                else:
                    fail_msgs.append(f"{p_lbl}: {err_one}")
        ws.reload_projects_list()
        summary = f"已完成 {ok_cnt}/{len(checked_items)} 个项目的重新分段（目标 {rmin}~{rmax} 秒，已保存）。"
        if fail_msgs:
            summary += "\n\n跳过/失败:\n" + "\n".join(fail_msgs[:8])
        QMessageBox.information(self, "批量重新分段完成", summary)

    def open_current_project_quick_review(self):
        """Jumps to Visual Review tab for the active workspace's current project."""
        ws = self.active_workspace
        if ws and ws.detail_widget and ws.detail_widget.project_path:
            ws.detail_widget.jump_to_visual_review()
            return
        if ws and ws.list_projects.count() > 0:
            item = ws.list_projects.currentItem() or ws.list_projects.item(0)
            if item:
                ws.list_projects.setCurrentItem(item)
                ws.on_project_clicked(item)
                if ws.detail_widget.project_path:
                    ws.detail_widget.jump_to_visual_review()
                    return
        self.open_in_visual_review()

    def open_current_project_folder(self):
        """Opens the current project's folder in Explorer."""
        ws = self.active_workspace
        if ws and ws.detail_widget and ws.detail_widget.project_path:
            ws.detail_widget.open_project_folder()
            return
        if self._ensure_active_project_selected():
            self.detail_widget.open_project_folder()

    def open_batch_splice_all_dialog(self, workspace_page=None):
        """Opens multi-task batch splice dialog scoped to target/active workspace's checked projects."""
        ws = workspace_page or self.active_workspace
        if not ws:
            return
        allowed_paths = None
        if ws.list_projects.count() > 0:
            checked_paths = ws.get_checked_project_paths()
            if not checked_paths:
                QMessageBox.information(
                    self,
                    "未勾选项目",
                    f"【{ws.workspace_name}】当前未勾选任何项目！\n\n请先在左侧项目列表中勾选需要拼接的任务（未勾选的任务不会参与拼接）。",
                )
                return
            allowed_paths = checked_paths
        try:
            from services.runtime_installer import is_ffmpeg_runtime_installed, RuntimeInstallDialog
            if not is_ffmpeg_runtime_installed():
                install_dlg = RuntimeInstallDialog(["ffmpeg"], parent=self, auto_start=True)
                if install_dlg.exec() != RuntimeInstallDialog.DialogCode.Accepted and not install_dlg.install_succeeded:
                    return
        except Exception as e:
            print(f"[MainWindow] FFmpeg runtime check warning: {e}")

        from views.video_compare_widget import BatchAllTasksSpliceDialog
        dlg = BatchAllTasksSpliceDialog(
            storage_manager=ws.storage_manager,
            main_window=self,
            parent=self,
            allowed_project_paths=allowed_paths,
        )
        dlg.exec()
        try:
            br_tab = self._get_loaded_tab("batch_reels")
            if br_tab is not None:
                br_tab.refresh_merged_projects_list()
        except Exception as e:
            print(f"Error refreshing after batch splice: {e}")

    def open_batch_verify_all_dialog(self, workspace_page=None):
        """Opens parallel multi-task batch subtitle verification dialog scoped to target/active workspace's checked projects."""
        ws = workspace_page or self.active_workspace
        if not ws:
            return
        allowed_paths = None
        if ws.list_projects.count() > 0:
            checked_paths = ws.get_checked_project_paths()
            if not checked_paths:
                QMessageBox.information(
                    self,
                    "未勾选项目",
                    f"【{ws.workspace_name}】当前未勾选任何项目！\n\n请先在左侧项目列表中勾选需要核对文案的任务。",
                )
                return
            allowed_paths = checked_paths
        from views.video_compare_widget import BatchAllTasksVerifyDialog
        dlg = BatchAllTasksVerifyDialog(
            storage_manager=ws.storage_manager,
            config_manager=self.config_manager,
            default_engine="gladia",
            parent=self,
            allowed_project_paths=allowed_paths,
        )
        dlg.exec()
        try:
            if ws.detail_widget and ws.detail_widget.project_path:
                ws.detail_widget.set_project(ws.detail_widget.project_path)
            ws.reload_projects_list()
        except Exception as e:
            print(f"Error refreshing after batch verify: {e}")

    def closeEvent(self, event):
        """Clean up background tasks, plugin server, and media players across all loaded tabs before quitting."""
        hm_tab = self._get_loaded_tab("hosted_mode")
        if hm_tab is not None and hasattr(hm_tab, "stop_all_planner_threads"):
            try:
                hm_tab.stop_all_planner_threads()
            except Exception:
                pass
        else:
            th_hosted = getattr(hm_tab, "_planner_thread", None) if hm_tab is not None else None
            if th_hosted is not None:
                try:
                    if th_hosted.isRunning():
                        th_hosted.requestInterruption()
                        th_hosted.wait(3000)
                except Exception:
                    pass
        sv_tab = self._get_loaded_tab("story_video")
        if sv_tab is not None:
            try:
                sv_tab._flush_final_review_save()
            except Exception:
                pass
        if getattr(self, "compute_worker", None):
            try:
                self.compute_worker.shutdown(wait=False)
            except Exception:
                pass
        try:
            from services.thumb_cache import get_async_thumb_loader
            get_async_thumb_loader().shutdown()
        except Exception:
            pass
        if hasattr(self, "colab_scheduler") and self.colab_scheduler:
            try:
                self.colab_scheduler.cleanup()
            except Exception:
                pass
        if hasattr(self, "browser_manager_model") and self.browser_manager_model and callable(getattr(self.browser_manager_model, "flush_save", None)):
            try:
                self.browser_manager_model.flush_save()
            except Exception:
                pass
        if hasattr(self, "agy_runner") and self.agy_runner:
            try:
                self.agy_runner.stop_all()
            except Exception:
                pass
        if hasattr(self, "mcp_bridge") and self.mcp_bridge:
            try:
                self.mcp_bridge.stop()
            except Exception:
                pass
        if hasattr(self, "plugin_server") and self.plugin_server:
            try:
                self.plugin_server.stop()
            except Exception:
                pass

        if hasattr(self, "_pending_downloads"):
            self._pending_downloads.clear()
        if hasattr(self, "active_downloads"):
            for _k, thread in list(self.active_downloads.items()):
                try:
                    if thread and thread.isRunning():
                        thread.stop()
                except RuntimeError:
                    pass
            self.active_downloads.clear()
        if hasattr(self, "_finishing_downloads"):
            for thread in list(self._finishing_downloads):
                try:
                    if thread and thread.isRunning():
                        thread.wait(2000)
                except RuntimeError:
                    pass
            self._finishing_downloads.clear()

        for ws in list(getattr(self, "workspace_pages", [])):
            try:
                ws.cleanup()
            except Exception:
                pass

        for key in ("browser_manager", "hosted_mode", "visual_review", "story_video", "gpt_image"):
            tab_w = self._get_loaded_tab(key)
            if tab_w is not None and hasattr(tab_w, "cleanup"):
                try:
                    tab_w.cleanup()
                except Exception:
                    pass

        br_tab = self._get_loaded_tab("batch_reels")
        if br_tab is not None:
            try:
                br_tab.shutdown()
            except Exception:
                pass

        super().closeEvent(event)


