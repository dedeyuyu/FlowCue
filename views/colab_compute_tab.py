# -*- coding: utf-8 -*-
"""
Google Colab 多账号 GPU 算力中心面板 (☁️ Colab 算力)。

功能清单：
1. 管理多个 Colab Ultra / Pro+ / Pro / Free 账号节点：
   - 浏览器分身节点（一键拉起浏览器 -> 自动选 GPU -> 注入部署脚本 -> 捕获 trycloudflare 隧道）
   - 手动隧道节点（复制一键部署脚本 -> 粘贴 Bridge URL & Token 瞬连）
2. 全局算力设置：TE-Speed / SageAttention 加速开关、并发节点上限、自动停机防扣费（任务完成即断开删除运行时 + 空闲超时回收）。
3. 实时节点状态表、操作按钮（启动/重连/健康体检/停止并删除运行时）与 Colab 任务队列监控日志。
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QGuiApplication
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from models.colab_pool_model import (
    ACCOUNT_TIERS,
    DEPLOY_PROFILES,
    GPU_TYPES,
    ColabPoolModel,
    redact_bridge_token,
)
from services.colab_deploy_scripts import DEPLOY_PROFILE_LABELS, generate_colab_deploy_cell
from services.colab_h3_scheduler import ColabH3Scheduler
from services.colab_task_packager import (
    export_colab_bundle_json,
    import_colab_bundle_json,
    pack_oral_projects_for_colab,
    pack_story_projects_for_colab,
)
from views.colab_engine_pack_dialog import ColabEnginePackManagerDialog


_BROWSER_KIND_NAMES = {
    "chrome": "Chrome",
    "brave": "Brave",
    "edge": "Edge",
    "chromium": "Chromium",
}


def _profile_groups(profile: dict) -> list[str]:
    """提取浏览器分身所属分组列表（去重保序）。"""
    raw_groups = profile.get("groups")
    if isinstance(raw_groups, (list, tuple)):
        candidates = [str(g or "").strip() for g in raw_groups if str(g or "").strip()]
    else:
        g_single = str(profile.get("group") or "").strip()
        candidates = [g_single] if g_single else []
    return list(dict.fromkeys(candidates)) or ["默认分组"]


def _profile_browser_kind_label(profile: dict) -> str:
    kind = str(profile.get("browser_kind") or "").strip().lower()
    return _BROWSER_KIND_NAMES.get(kind, kind.capitalize() if kind else "Browser")


def format_browser_profile_label(profile: dict) -> str:
    """生成可读的浏览器分身选项文案：优先显示分组与备注，并附带分身名、邮箱和浏览器目录。"""
    remark = str(profile.get("remark") or "").strip()
    disp = str(profile.get("display_name") or "").strip()
    email = str(profile.get("email") or "").strip()
    pdir = str(profile.get("profile_dir") or "").strip()
    pid = str(profile.get("id") or "").strip()
    kind_lbl = _profile_browser_kind_label(profile)

    non_default_groups = [g for g in _profile_groups(profile) if g != "默认分组"]
    group_prefix = f"[{'/'.join(non_default_groups)}] " if non_default_groups else ""

    distinct_disp = disp if (disp and disp != pdir) else ""
    primary = remark or distinct_disp or email or pdir or pid or "未命名分身"

    details: list[str] = []
    if remark and distinct_disp and distinct_disp != remark:
        details.append(distinct_disp)
    if email and email != primary:
        details.append(email)

    loc_parts = [x for x in (kind_lbl, pdir) if x]
    if not remark and not email and not distinct_disp and pid:
        loc_parts.append(pid[:8])
    loc_text = f" ({' · '.join(loc_parts)})" if loc_parts else ""
    detail_text = f" — {' · '.join(details)}" if details else ""
    return f"{group_prefix}{primary}{detail_text}{loc_text}"


def format_browser_profile_tooltip(profile: dict) -> str:
    """生成浏览器分身完整悬停详情。"""
    lines = [
        f"备注：{str(profile.get('remark') or '').strip() or '（无）'}",
        f"分组：{', '.join(_profile_groups(profile))}",
        f"分身名称：{str(profile.get('display_name') or '').strip() or '（无）'}",
        f"账号邮箱：{str(profile.get('email') or '').strip() or '（未记录）'}",
        f"浏览器：{_profile_browser_kind_label(profile)} ({str(profile.get('profile_dir') or 'Default').strip()})",
        f"分身 ID：{str(profile.get('id') or '').strip() or '-'}",
    ]
    return "\n".join(lines)


def format_browser_profile_node_source(profile: dict | None, fallback_pid: str) -> str:
    """生成节点表「来源 / 分身」列的简洁可读文本。"""
    if not isinstance(profile, dict):
        return f"浏览器 ({fallback_pid})"
    remark = str(profile.get("remark") or "").strip()
    disp = str(profile.get("display_name") or "").strip()
    pdir = str(profile.get("profile_dir") or "").strip()
    email = str(profile.get("email") or "").strip()
    kind_lbl = _profile_browser_kind_label(profile)
    name_part = remark or (disp if disp and disp != pdir else "") or email or fallback_pid
    loc_parts = [x for x in (kind_lbl, pdir) if x]
    loc_suffix = f" ({' · '.join(loc_parts)})" if loc_parts else ""
    return f"🌐 {name_part}{loc_suffix}"


class _AddColabBrowserNodeDialog(QDialog):
    def __init__(
        self,
        profiles: list[dict],
        parent=None,
        *,
        engine_packs: Optional[list[dict]] = None,
        existing_node: Optional[dict] = None,
    ):
        super().__init__(parent)
        self._existing = dict(existing_node) if isinstance(existing_node, dict) else None
        self.setWindowTitle("⚙️ 编辑 Colab 浏览器分身节点" if self._existing else "➕ 添加 Colab 浏览器分身节点")
        self.setMinimumWidth(560)
        self._all_profiles = [dict(p) for p in (profiles or []) if isinstance(p, dict)]
        self._engine_packs = list(engine_packs or [])
        self._pack_gpu_map = {
            str(p.get("pack_id") or ""): str(p.get("recommended_gpu") or "").upper()
            for p in self._engine_packs
            if isinstance(p, dict) and p.get("pack_id")
        }
        self._gpu_user_overridden = bool(self._existing)
        lay = QFormLayout(self)

        self.edt_name = QLineEdit()
        self.edt_name.setPlaceholderText("留空则默认使用所选分身备注，如：Colab Ultra 主力1号")
        lay.addRow("节点名称：", self.edt_name)

        filter_row = QHBoxLayout()
        filter_row.setContentsMargins(0, 0, 0, 0)
        filter_row.setSpacing(6)
        self.combo_group_filter = QComboBox()
        self.combo_group_filter.addItem("全部分组", "")
        seen_groups: set[str] = set()
        for p in self._all_profiles:
            for g in _profile_groups(p):
                if g not in seen_groups:
                    seen_groups.add(g)
                    self.combo_group_filter.addItem(g, g)
        filter_row.addWidget(self.combo_group_filter)

        self.edt_profile_search = QLineEdit()
        self.edt_profile_search.setPlaceholderText("🔍 搜索备注 / 邮箱 / 分身名 / 目录...")
        self.edt_profile_search.setClearButtonEnabled(True)
        filter_row.addWidget(self.edt_profile_search, 1)
        lay.addRow("筛选分身：", filter_row)

        self.combo_profile = QComboBox()
        self.combo_profile.setMaxVisibleItems(18)
        self.combo_profile.view().setTextElideMode(Qt.TextElideMode.ElideNone)
        lay.addRow("绑定浏览器分身：", self.combo_profile)

        self.combo_tier = QComboBox()
        self.combo_tier.addItems(list(ACCOUNT_TIERS))
        self.combo_tier.setCurrentText("Pro")
        lay.addRow("账号等级：", self.combo_tier)

        self.combo_gpu = QComboBox()
        self.combo_gpu.addItems(list(GPU_TYPES))
        self.combo_gpu.setCurrentText("A100")
        lay.addRow("目标 GPU：", self.combo_gpu)

        self.combo_deploy = QComboBox()
        if self._engine_packs:
            for p in self._engine_packs:
                pid_p = str(p.get("pack_id") or "")
                self.combo_deploy.addItem(str(p.get("name") or pid_p), pid_p)
        else:
            for k in DEPLOY_PROFILES:
                self.combo_deploy.addItem(DEPLOY_PROFILE_LABELS.get(k, k), k)
        lay.addRow("模型引擎包：", self.combo_deploy)

        self.edt_nb_url = QLineEdit("https://colab.research.google.com/#create=true")
        lay.addRow("Colab 页面：", self.edt_nb_url)

        self.btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.btns.accepted.connect(self.accept)
        self.btns.rejected.connect(self.reject)
        lay.addRow(self.btns)

        self.combo_group_filter.currentIndexChanged.connect(self._rebuild_profile_combo)
        self.edt_profile_search.textChanged.connect(self._rebuild_profile_combo)
        self.combo_gpu.activated.connect(self._on_gpu_manual_pick)
        self.combo_deploy.currentIndexChanged.connect(self._on_deploy_changed)
        self._rebuild_profile_combo()

        if self._existing:
            self.edt_name.setText(str(self._existing.get("name") or ""))
            self.combo_tier.setCurrentText(str(self._existing.get("account_tier") or "Pro"))
            self.combo_gpu.setCurrentText(str(self._existing.get("preferred_gpu") or "A100"))
            idx_dp = self.combo_deploy.findData(str(self._existing.get("deploy_profile") or "r2v_bf16"))
            if idx_dp >= 0:
                self.combo_deploy.setCurrentIndex(idx_dp)
            self.edt_nb_url.setText(str(self._existing.get("colab_notebook_url") or "https://colab.research.google.com/#create=true"))
            ex_pid = str(self._existing.get("profile_id") or "")
            idx_prof = self.combo_profile.findData(ex_pid)
            if idx_prof >= 0:
                self.combo_profile.setCurrentIndex(idx_prof)

    def _on_gpu_manual_pick(self):
        self._gpu_user_overridden = True

    def _on_deploy_changed(self):
        if self._gpu_user_overridden:
            return
        pid_p = str(self.combo_deploy.currentData() or "")
        rec_gpu = self._pack_gpu_map.get(pid_p)
        if rec_gpu and self.combo_gpu.findText(rec_gpu) >= 0:
            self.combo_gpu.setCurrentText(rec_gpu)

    def _rebuild_profile_combo(self):
        cur_pid = str(self.combo_profile.currentData() or "").strip()
        grp = str(self.combo_group_filter.currentData() or "").strip()
        kw = self.edt_profile_search.text().strip().lower()

        matched: list[dict] = []
        for p in self._all_profiles:
            if grp and grp not in _profile_groups(p):
                continue
            if kw:
                haystack = " ".join([
                    str(p.get("remark") or ""),
                    str(p.get("display_name") or ""),
                    str(p.get("email") or ""),
                    str(p.get("profile_dir") or ""),
                    str(p.get("browser_kind") or ""),
                    " ".join(_profile_groups(p)),
                    str(p.get("id") or ""),
                ]).lower()
                if kw not in haystack:
                    continue
            matched.append(p)

        self.combo_profile.blockSignals(True)
        try:
            self.combo_profile.clear()
            restore_idx = -1
            for idx, p in enumerate(matched):
                pid = str(p.get("id") or "")
                self.combo_profile.addItem(format_browser_profile_label(p), pid)
                self.combo_profile.setItemData(idx, format_browser_profile_tooltip(p), Qt.ItemDataRole.ToolTipRole)
                if cur_pid and pid == cur_pid:
                    restore_idx = idx
            if not matched:
                self.combo_profile.addItem("（无匹配的浏览器分身，请调整筛选条件）", "")
            elif restore_idx >= 0:
                self.combo_profile.setCurrentIndex(restore_idx)
        finally:
            self.combo_profile.blockSignals(False)

        ok_btn = self.btns.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setEnabled(bool(matched))

    def accept(self):
        if not str(self.combo_profile.currentData() or "").strip():
            QMessageBox.warning(self, "未选择分身", "请先选择一个有效的浏览器分身。")
            return
        super().accept()

    def values(self) -> dict:
        pid = str(self.combo_profile.currentData() or "").strip()
        selected_prof = next((p for p in self._all_profiles if str(p.get("id") or "") == pid), None)
        if isinstance(selected_prof, dict):
            pdir = str(selected_prof.get("profile_dir") or "").strip()
            disp = str(selected_prof.get("display_name") or "").strip()
            default_name = (
                str(selected_prof.get("remark") or "").strip()
                or (disp if disp and disp != pdir else "")
                or str(selected_prof.get("email") or "").strip()
                or self.combo_profile.currentText()
                or "Colab 节点"
            )
        else:
            default_name = self.combo_profile.currentText() or "Colab 节点"
        name = self.edt_name.text().strip() or default_name
        node_id = str((self._existing or {}).get("node_id") or f"cb_{uuid.uuid4().hex[:8]}")
        return {
            "node_id": node_id,
            "name": name,
            "source_type": "browser_profile",
            "profile_id": pid,
            "account_tier": self.combo_tier.currentText(),
            "preferred_gpu": self.combo_gpu.currentText(),
            "deploy_profile": str(self.combo_deploy.currentData() or "r2v_bf16"),
            "colab_notebook_url": self.edt_nb_url.text().strip() or "https://colab.research.google.com/#create=true",
            "enabled": True,
        }


class _ManualTunnelDialog(QDialog):
    def __init__(
        self,
        initial_url: str = "",
        initial_name: str = "",
        parent=None,
        *,
        engine_packs: Optional[list[dict]] = None,
        existing_node: Optional[dict] = None,
    ):
        super().__init__(parent)
        self._existing = dict(existing_node) if isinstance(existing_node, dict) else None
        self.setWindowTitle("⚙️ 编辑手动 Colab 隧道节点" if self._existing else "🔗 手动连接 Colab 隧道节点")
        self.setMinimumWidth(520)
        lay = QFormLayout(self)

        self.edt_name = QLineEdit((self._existing or {}).get("name") or initial_name or "手动 Colab 节点")
        lay.addRow("节点名称：", self.edt_name)

        self.edt_url = QLineEdit((self._existing or {}).get("bridge_url") or initial_url)
        self.edt_url.setPlaceholderText("https://xxxx.trycloudflare.com")
        lay.addRow("Bridge URL：", self.edt_url)

        self.edt_token = QLineEdit()
        self.edt_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.edt_token.setPlaceholderText(
            "留空则保持当前内存 Token" if self._existing else "粘贴 Colab 输出的 BRIDGE_TOKEN（仅保留内存）"
        )
        lay.addRow("X-Bridge-Token：", self.edt_token)

        self.combo_tier = QComboBox()
        self.combo_tier.addItems(list(ACCOUNT_TIERS))
        if self._existing:
            self.combo_tier.setCurrentText(str(self._existing.get("account_tier") or "Pro"))
        lay.addRow("账号等级：", self.combo_tier)

        self.combo_deploy = QComboBox()
        if engine_packs:
            for p in engine_packs:
                pid_p = str(p.get("pack_id") or "")
                self.combo_deploy.addItem(str(p.get("name") or pid_p), pid_p)
        else:
            for k in DEPLOY_PROFILES:
                self.combo_deploy.addItem(DEPLOY_PROFILE_LABELS.get(k, k), k)
        if self._existing:
            idx_dp = self.combo_deploy.findData(str(self._existing.get("deploy_profile") or "r2v_bf16"))
            if idx_dp >= 0:
                self.combo_deploy.setCurrentIndex(idx_dp)
        lay.addRow("已部署引擎：", self.combo_deploy)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addRow(btns)

    def values(self) -> dict:
        out = {
            "name": self.edt_name.text().strip() or "手动 Colab 节点",
            "source_type": "manual_tunnel",
            "bridge_url": self.edt_url.text().strip().rstrip("/"),
            "bridge_token": self.edt_token.text().strip(),
            "account_tier": self.combo_tier.currentText(),
            "deploy_profile": str(self.combo_deploy.currentData() or "r2v_bf16"),
            "enabled": True,
        }
        if self._existing and self._existing.get("node_id"):
            out["node_id"] = self._existing["node_id"]
        return out


def _node_capability_badge(node: dict) -> str:
    parts: list[str] = []
    if node.get("has_pika_hybrid") or node.get("detected_pipeline") == "h3_pika_hybrid_int8":
        parts.append("Pika Hybrid")
    else:
        if node.get("has_r2v_bf16"):
            parts.append("R2VA")
        if node.get("has_hyperflow"):
            parts.append("HyperFlow")
        if node.get("has_fl2va"):
            parts.append("FL2VA")
    return "+".join(parts)


class _PackOralColabDialog(QDialog):
    """从「项目管理」工作区（如「项目管理」「小孩」）勾选项目并打包进 Colab 任务队列。"""

    def __init__(self, mw, pool_model: ColabPoolModel, parent=None):
        super().__init__(parent)
        self.mw = mw
        self.pool = pool_model
        self.setWindowTitle("📦 打包口播 / 项目管理任务到 Colab 队列")
        self.resize(620, 560)
        self._init_ui()
        self._load_workspaces()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(8)

        form = QFormLayout()
        self.combo_workspace = QComboBox()
        self.combo_workspace.currentIndexChanged.connect(self._reload_projects)
        form.addRow("选择工作区：", self.combo_workspace)

        self.combo_mode = QComboBox()
        self.combo_mode.addItem("自动匹配在线节点模型（推荐）", "AUTO")
        self.combo_mode.addItem("FL2VA 首尾帧 / 单图口播", "FL2VA_FRAMES")
        self.combo_mode.addItem("R2VA 多参考图模式", "R2VA_MULTI_REF")
        form.addRow("推理模式：", self.combo_mode)

        self.combo_pack = QComboBox()
        self.combo_pack.addItem("不限（自动使用当前在线节点引擎包）", "")
        for p in self.pool.list_engine_packs(include_builtin=True):
            pid = str(p.get("pack_id") or "")
            self.combo_pack.addItem(str(p.get("name") or pid), pid)
        form.addRow("指定引擎包：", self.combo_pack)
        root.addLayout(form)

        sel_bar = QHBoxLayout()
        self.lbl_proj_hint = QLabel("勾选要打包交给 Colab 挂机生成的项目：")
        sel_bar.addWidget(self.lbl_proj_hint, 1)
        btn_all = QPushButton("全选")
        btn_all.clicked.connect(lambda: self._set_all_checked(True))
        btn_none = QPushButton("全不选")
        btn_none.clicked.connect(lambda: self._set_all_checked(False))
        btn_sync_ws = QPushButton("同步工作区勾选")
        btn_sync_ws.clicked.connect(self._sync_from_workspace_checks)
        sel_bar.addWidget(btn_all)
        sel_bar.addWidget(btn_none)
        sel_bar.addWidget(btn_sync_ws)
        root.addLayout(sel_bar)

        self.list_projects = QListWidget()
        root.addWidget(self.list_projects, 1)

        opts = QHBoxLayout()
        self.chk_skip_done = QCheckBox("跳过磁盘已完成的视频（断点续跑）")
        self.chk_skip_done.setChecked(True)
        self.chk_auto_start = QCheckBox("入队后若节点在线立即开始执行")
        self.chk_auto_start.setChecked(False)
        opts.addWidget(self.chk_skip_done)
        opts.addWidget(self.chk_auto_start)
        opts.addStretch(1)
        root.addLayout(opts)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Ok).setText("📦 打包加入 Colab 队列")
        btns.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

    def _load_workspaces(self):
        workspaces = self.mw.get_all_workspaces() if (self.mw and hasattr(self.mw, "get_all_workspaces")) else []
        active_ws = getattr(self.mw, "active_workspace", None) if self.mw else None
        active_id = getattr(active_ws, "workspace_id", "") if active_ws else ""
        self.combo_workspace.blockSignals(True)
        self.combo_workspace.clear()
        sel_idx = 0
        for i, ws in enumerate(workspaces):
            bp = ws.storage_manager.get_base_path() if getattr(ws, "storage_manager", None) else ""
            self.combo_workspace.addItem(f"{ws.workspace_name} ({bp or '未设路径'})", ws.workspace_id)
            if active_id and ws.workspace_id == active_id:
                sel_idx = i
        if self.combo_workspace.count() > 0:
            self.combo_workspace.setCurrentIndex(sel_idx)
        self.combo_workspace.blockSignals(False)
        self._reload_projects()

    def _current_ws(self):
        if not self.mw or not hasattr(self.mw, "get_all_workspaces"):
            return None
        wid = self.combo_workspace.currentData()
        for ws in self.mw.get_all_workspaces():
            if ws.workspace_id == wid:
                return ws
        return None

    def _reload_projects(self):
        self.list_projects.clear()
        ws = self._current_ws()
        if ws is None:
            return
        ws_list = getattr(ws, "list_projects", None)
        entries: list[tuple[str, str, bool]] = []
        if ws_list is not None and ws_list.count() > 0:
            for i in range(ws_list.count()):
                it = ws_list.item(i)
                pp = str(it.data(Qt.ItemDataRole.UserRole) or "")
                lbl = it.text().replace("●", "").strip()
                chk = (it.checkState() == Qt.CheckState.Checked)
                if pp:
                    entries.append((pp, lbl, chk))
        else:
            sm = getattr(ws, "storage_manager", None)
            if sm and hasattr(sm, "get_projects"):
                try:
                    for p in sm.get_projects():
                        pp = str(p.get("path") or p.get("project_path") or "")
                        lbl = str(p.get("name") or Path(pp).name)
                        if pp:
                            entries.append((pp, lbl, False))
                except Exception:
                    pass

        for pp, lbl, chk in entries:
            item = QListWidgetItem(lbl)
            item.setData(Qt.ItemDataRole.UserRole, pp)
            item.setToolTip(pp)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if chk else Qt.CheckState.Unchecked)
            self.list_projects.addItem(item)
        self.lbl_proj_hint.setText(f"共 {len(entries)} 个项目，勾选要打包交给 Colab 的项目：")

    def _set_all_checked(self, checked: bool):
        st = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.list_projects.count()):
            self.list_projects.item(i).setCheckState(st)

    def _sync_from_workspace_checks(self):
        ws = self._current_ws()
        ws_list = getattr(ws, "list_projects", None) if ws else None
        if ws_list is None:
            return
        checked_paths = {
            str(ws_list.item(i).data(Qt.ItemDataRole.UserRole) or "")
            for i in range(ws_list.count())
            if ws_list.item(i).checkState() == Qt.CheckState.Checked
        }
        for i in range(self.list_projects.count()):
            it = self.list_projects.item(i)
            it.setCheckState(
                Qt.CheckState.Checked
                if str(it.data(Qt.ItemDataRole.UserRole) or "") in checked_paths
                else Qt.CheckState.Unchecked
            )

    def values(self) -> dict:
        ws = self._current_ws()
        items = []
        for i in range(self.list_projects.count()):
            it = self.list_projects.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                items.append((str(it.data(Qt.ItemDataRole.UserRole) or ""), it.text().strip()))
        open_proj = None
        if ws is not None:
            dw = getattr(ws, "detail_widget", None)
            if dw and getattr(dw, "project_path", None) and getattr(dw, "project_model", None):
                try:
                    dw.project_model.save()
                except Exception:
                    pass
                ov = dw.get_live_batch_overrides() if hasattr(dw, "get_live_batch_overrides") else {}
                open_proj = (str(dw.project_path), ov)
        return {
            "workspace_id": str(getattr(ws, "workspace_id", "") or ""),
            "workspace_name": str(getattr(ws, "workspace_name", "") or ""),
            "project_items": items,
            "open_project": open_proj,
            "colab_mode": str(self.combo_mode.currentData() or "AUTO"),
            "preferred_pack_id": str(self.combo_pack.currentData() or ""),
            "skip_completed": self.chk_skip_done.isChecked(),
            "auto_start": self.chk_auto_start.isChecked(),
        }


class _PackStoryColabDialog(QDialog):
    """从「🎬 故事视频」勾选项目并打包未完成分镜到 Colab 任务队列。"""

    def __init__(self, mw, pool_model: ColabPoolModel, parent=None):
        super().__init__(parent)
        self.mw = mw
        self.pool = pool_model
        self._story_projects: list[dict] = []
        self.setWindowTitle("🎬 打包故事视频分镜到 Colab 队列")
        self.resize(620, 540)
        self._init_ui()
        self._load_story_projects()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(8)

        form = QFormLayout()
        self.combo_mode = QComboBox()
        self.combo_mode.addItem("自动（按分镜设定或在线节点能力）", "AUTO")
        self.combo_mode.addItem("R2VA 多参考图模式", "R2VA_MULTI_REF")
        self.combo_mode.addItem("FL2VA 首尾帧模式", "FL2VA_FRAMES")
        form.addRow("推理模式：", self.combo_mode)

        self.combo_pack = QComboBox()
        self.combo_pack.addItem("不限（自动使用当前在线节点引擎包）", "")
        for p in self.pool.list_engine_packs(include_builtin=True):
            pid = str(p.get("pack_id") or "")
            self.combo_pack.addItem(str(p.get("name") or pid), pid)
        form.addRow("指定引擎包：", self.combo_pack)
        root.addLayout(form)

        sel_bar = QHBoxLayout()
        self.lbl_hint = QLabel("勾选要打包的故事项目：")
        sel_bar.addWidget(self.lbl_hint, 1)
        btn_all = QPushButton("全选")
        btn_all.clicked.connect(lambda: self._set_all_checked(True))
        btn_none = QPushButton("全不选")
        btn_none.clicked.connect(lambda: self._set_all_checked(False))
        sel_bar.addWidget(btn_all)
        sel_bar.addWidget(btn_none)
        root.addLayout(sel_bar)

        self.list_projects = QListWidget()
        root.addWidget(self.list_projects, 1)

        opts = QHBoxLayout()
        self.chk_only_tagged = QCheckBox("仅打包已标记为 Colab H3 的分镜")
        self.chk_only_tagged.setChecked(False)
        self.chk_skip_done = QCheckBox("跳过已完成视频")
        self.chk_skip_done.setChecked(True)
        self.chk_auto_start = QCheckBox("入队后若节点在线立即开始")
        self.chk_auto_start.setChecked(False)
        opts.addWidget(self.chk_only_tagged)
        opts.addWidget(self.chk_skip_done)
        opts.addWidget(self.chk_auto_start)
        opts.addStretch(1)
        root.addLayout(opts)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Ok).setText("🎬 打包加入 Colab 队列")
        btns.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

    def _load_story_projects(self):
        self.list_projects.clear()
        self._story_projects = []
        cm = getattr(self.mw, "config_manager", None) if self.mw else None
        story_root = str(getattr(cm, "story_root_dir", "") or "").strip()
        if story_root and Path(story_root).is_dir():
            try:
                from models.story_project_model import scan_story_root
                self._story_projects = list(scan_story_root(Path(story_root)) or [])
            except Exception:
                self._story_projects = []
        for proj in self._story_projects:
            name = str(proj.get("name") or Path(str(proj.get("dir") or "")).name)
            segs = proj.get("segments") or []
            done = sum(1 for s in segs if s.get("completed"))
            it = QListWidgetItem(f"{name}（已完成 {done}/{len(segs)}）")
            it.setData(Qt.ItemDataRole.UserRole, proj.get("dir") or name)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked)
            self.list_projects.addItem(it)
        self.lbl_hint.setText(f"共扫描到 {len(self._story_projects)} 个故事项目（根目录：{story_root or '未配置'}）")

    def _set_all_checked(self, checked: bool):
        st = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.list_projects.count()):
            self.list_projects.item(i).setCheckState(st)

    def values(self) -> dict:
        picked = []
        for i in range(self.list_projects.count()):
            if self.list_projects.item(i).checkState() == Qt.CheckState.Checked and i < len(self._story_projects):
                picked.append(self._story_projects[i])
        return {
            "story_projects": picked,
            "only_colab_tagged": self.chk_only_tagged.isChecked(),
            "skip_completed": self.chk_skip_done.isChecked(),
            "colab_mode": str(self.combo_mode.currentData() or "AUTO"),
            "preferred_pack_id": str(self.combo_pack.currentData() or ""),
            "auto_start": self.chk_auto_start.isChecked(),
        }


class ColabComputeTabWidget(QWidget):
    """☁️ Colab 算力中心主标签页（独立任务打包 / 断点续跑 / 挂机逐条自动归位）。"""

    def __init__(
        self,
        pool_model: ColabPoolModel,
        scheduler: ColabH3Scheduler,
        browser_manager_model=None,
        parent=None,
    ):
        super().__init__(parent)
        self.pool = pool_model
        self.scheduler = scheduler
        self.browser_manager_model = browser_manager_model
        self.mw = parent if (parent is not None and hasattr(parent, "get_all_workspaces")) else None
        self._init_ui()
        self._bind_signals()
        self.load_settings_into_ui()
        self.refresh_nodes_table()
        self.refresh_tasks_table()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # 1. Top Toolbar
        bar = QHBoxLayout()
        self.btn_add_browser = QPushButton("➕ 添加浏览器分身节点")
        self.btn_add_browser.clicked.connect(self.on_add_browser_node)
        bar.addWidget(self.btn_add_browser)

        self.btn_add_manual = QPushButton("🔗 手动粘贴隧道连接")
        self.btn_add_manual.clicked.connect(self.on_add_manual_node)
        bar.addWidget(self.btn_add_manual)

        self.btn_copy_deploy = QPushButton("📋 复制一键部署格代码")
        self.btn_copy_deploy.clicked.connect(self.on_copy_deploy_script)
        bar.addWidget(self.btn_copy_deploy)

        self.btn_manage_packs = QPushButton("📦 引擎包 / 导入工作流")
        self.btn_manage_packs.clicked.connect(self.on_manage_engine_packs)
        bar.addWidget(self.btn_manage_packs)

        bar.addStretch(1)

        self.btn_stop_all = QPushButton("🛑 全部停机并释放运行时（防扣费）")
        self.btn_stop_all.setStyleSheet("QPushButton { background: #dc2626; color: #fff; font-weight: bold; padding: 5px 12px; border-radius: 5px; }")
        self.btn_stop_all.clicked.connect(self.on_shutdown_all)
        bar.addWidget(self.btn_stop_all)
        root.addLayout(bar)

        # 2. Global Settings Box
        cfg_box = QGroupBox("⚡ 算力推理与防扣费策略")
        cfg_vbox = QVBoxLayout(cfg_box)
        cfg_vbox.setSpacing(6)
        cfg_row1 = QHBoxLayout()
        cfg_row2 = QHBoxLayout()
        self.chk_te_speed = QCheckBox("开启 TE-Speed 缓存加速")
        self.chk_sage_attn = QCheckBox("开启 SageAttention")
        self.chk_auto_shutdown = QCheckBox("队列完成后自动停机销毁运行时")
        self.spin_max_conc = QSpinBox()
        self.spin_max_conc.setRange(1, 8)
        self.spin_idle_min = QSpinBox()
        self.spin_idle_min.setRange(3, 60)
        self.spin_idle_min.setSuffix(" 分钟")
        self.combo_prompt_mode = QComboBox()
        self.combo_prompt_mode.addItem("自动 H3-Context-IR", "auto")
        self.combo_prompt_mode.addItem("直传不改写 (Passthrough)", "passthrough")
        self.combo_prompt_mode.addItem("HyperFlow 自然语言", "hyperflow_natural")

        cfg_row1.addWidget(self.chk_te_speed)
        cfg_row1.addWidget(self.chk_sage_attn)
        cfg_row1.addWidget(self.chk_auto_shutdown)
        cfg_row1.addStretch(1)

        cfg_row2.addWidget(QLabel("并发节点："))
        cfg_row2.addWidget(self.spin_max_conc)
        cfg_row2.addWidget(QLabel("空闲回收："))
        cfg_row2.addWidget(self.spin_idle_min)
        cfg_row2.addWidget(QLabel("提示词格式："))
        cfg_row2.addWidget(self.combo_prompt_mode)
        cfg_row2.addStretch(1)

        cfg_vbox.addLayout(cfg_row1)
        cfg_vbox.addLayout(cfg_row2)

        for w in (self.chk_te_speed, self.chk_sage_attn, self.chk_auto_shutdown):
            w.stateChanged.connect(self._save_ui_settings)
        self.spin_max_conc.valueChanged.connect(self._save_ui_settings)
        self.spin_idle_min.valueChanged.connect(self._save_ui_settings)
        self.combo_prompt_mode.currentIndexChanged.connect(self._save_ui_settings)
        root.addWidget(cfg_box)

        # 3. Splitter: Nodes Table + Tasks/Log
        split = QSplitter(Qt.Orientation.Vertical)

        node_panel = QWidget()
        n_lay = QVBoxLayout(node_panel)
        n_lay.setContentsMargins(0, 0, 0, 0)
        self.lbl_pool_summary = QLabel("算力池节点：0 在线 / 0 总计")
        n_lay.addWidget(self.lbl_pool_summary)

        self.tbl_nodes = QTableWidget(0, 8)
        self.tbl_nodes.setHorizontalHeaderLabels([
            "节点名称", "来源 / 分身", "等级 / 目标GPU", "引擎包", "状态", "GPU / 显存", "已完成", "操作"
        ])
        self.tbl_nodes.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_nodes.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_nodes.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        n_lay.addWidget(self.tbl_nodes)
        split.addWidget(node_panel)

        bottom_split = QSplitter(Qt.Orientation.Horizontal)
        task_box = QGroupBox("🎬 Colab H3 挂机任务队列（支持整包打包 · 断点续跑 · 逐条自动归位）")
        t_lay = QVBoxLayout(task_box)
        t_lay.setSpacing(5)

        t_bar1 = QHBoxLayout()
        t_bar1.setSpacing(4)
        self.btn_pack_oral = QPushButton("📦 打包口播/项目管理")
        self.btn_pack_oral.clicked.connect(self.on_pack_oral_projects)
        self.btn_pack_story = QPushButton("🎬 打包故事视频")
        self.btn_pack_story.clicked.connect(self.on_pack_story_projects)
        self.btn_import_bundle = QPushButton("📂 导入任务包")
        self.btn_import_bundle.clicked.connect(self.on_import_bundle)
        self.btn_export_bundle = QPushButton("💾 导出任务包")
        self.btn_export_bundle.clicked.connect(self.on_export_bundle)
        t_bar1.addWidget(self.btn_pack_oral)
        t_bar1.addWidget(self.btn_pack_story)
        t_bar1.addWidget(self.btn_import_bundle)
        t_bar1.addWidget(self.btn_export_bundle)
        t_bar1.addStretch(1)
        t_lay.addLayout(t_bar1)

        t_bar2 = QHBoxLayout()
        t_bar2.setSpacing(4)
        self.btn_start_queue = QPushButton("▶ 开始挂机执行")
        self.btn_start_queue.setStyleSheet("QPushButton { background: #16a34a; color: #fff; font-weight: bold; padding: 3px 10px; border-radius: 4px; }")
        self.btn_start_queue.clicked.connect(self.on_start_queue)
        self.btn_pause_queue = QPushButton("⏸ 暂停派发")
        self.btn_pause_queue.clicked.connect(self.on_pause_queue)
        self.btn_retry_failed = QPushButton("🔁 重试失败")
        self.btn_retry_failed.clicked.connect(self.on_retry_failed)
        self.btn_clear_done = QPushButton("🧹 清空已完成")
        self.btn_clear_done.clicked.connect(self.on_clear_finished)
        self.btn_clear_all = QPushButton("🗑️ 清空队列")
        self.btn_clear_all.clicked.connect(self.on_clear_all_tasks)
        t_bar2.addWidget(self.btn_start_queue)
        t_bar2.addWidget(self.btn_pause_queue)
        t_bar2.addWidget(self.btn_retry_failed)
        t_bar2.addWidget(self.btn_clear_done)
        t_bar2.addWidget(self.btn_clear_all)
        t_bar2.addStretch(1)
        t_lay.addLayout(t_bar2)

        self.lbl_queue_summary = QLabel("队列状态：待执行 0 · 推理中 0 · 已完成 0 · 失败 0")
        t_lay.addWidget(self.lbl_queue_summary)

        self.tbl_tasks = QTableWidget(0, 6)
        self.tbl_tasks.setHorizontalHeaderLabels(["项目 / 来源", "分镜", "模式", "分配节点", "状态", "进度 / 目标路径 / 错误"])
        self.tbl_tasks.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_tasks.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_tasks.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_tasks.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tbl_tasks.customContextMenuRequested.connect(self._on_tasks_context_menu)
        t_lay.addWidget(self.tbl_tasks, 1)
        bottom_split.addWidget(task_box)

        log_box = QGroupBox("📜 算力调度实时日志")
        l_lay = QVBoxLayout(log_box)
        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        l_lay.addWidget(self.txt_log)
        bottom_split.addWidget(log_box)
        bottom_split.setStretchFactor(0, 3)
        bottom_split.setStretchFactor(1, 2)
        split.addWidget(bottom_split)

        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        root.addWidget(split, stretch=1)

    def _bind_signals(self):
        self.scheduler.node_updated.connect(lambda _n: self.refresh_nodes_table())
        self.scheduler.task_updated.connect(self._on_task_updated)
        self.scheduler.log_signal.connect(self._append_log)

    def _on_task_updated(self, task: dict):
        self.refresh_tasks_table()
        if (
            isinstance(task, dict)
            and task.get("status") == "完成"
            and task.get("source_type") == "oral"
            and task.get("project_path")
            and self.mw is not None
        ):
            try:
                finder = getattr(self.mw, "find_workspace_for_project", None)
                ws = finder(task["project_path"]) if callable(finder) else None
                if ws is not None:
                    if hasattr(ws, "reload_projects_list"):
                        ws.reload_projects_list()
                    dw = getattr(ws, "detail_widget", None)
                    if dw and getattr(dw, "project_path", None) and Path(str(dw.project_path)) == Path(str(task["project_path"])):
                        dw.populate_segments_table()
            except Exception:
                pass

    def _append_log(self, msg: str):
        self.txt_log.appendPlainText(str(msg))

    def load_settings_into_ui(self):
        s = self.pool.get_settings()
        for w in (self.chk_te_speed, self.chk_sage_attn, self.chk_auto_shutdown, self.spin_max_conc, self.spin_idle_min, self.combo_prompt_mode):
            w.blockSignals(True)
        try:
            self.chk_te_speed.setChecked(bool(s.get("enable_te_speed", False)))
            self.chk_sage_attn.setChecked(bool(s.get("enable_sage_attention", False)))
            self.chk_auto_shutdown.setChecked(bool(s.get("auto_shutdown_on_complete", False)))
            self.spin_max_conc.setValue(int(s.get("max_concurrent_nodes", 2)))
            self.spin_idle_min.setValue(int(s.get("idle_shutdown_minutes", 15)))
            idx = self.combo_prompt_mode.findData(s.get("prompt_format_mode", "auto"))
            if idx >= 0:
                self.combo_prompt_mode.setCurrentIndex(idx)
        finally:
            for w in (self.chk_te_speed, self.chk_sage_attn, self.chk_auto_shutdown, self.spin_max_conc, self.spin_idle_min, self.combo_prompt_mode):
                w.blockSignals(False)

    def _save_ui_settings(self):
        self.pool.update_settings({
            "enable_te_speed": self.chk_te_speed.isChecked(),
            "enable_sage_attention": self.chk_sage_attn.isChecked(),
            "auto_shutdown_on_complete": self.chk_auto_shutdown.isChecked(),
            "max_concurrent_nodes": int(self.spin_max_conc.value()),
            "idle_shutdown_minutes": int(self.spin_idle_min.value()),
            "prompt_format_mode": str(self.combo_prompt_mode.currentData() or "auto"),
        })

    def refresh_nodes_table(self):
        nodes = self.pool.list_nodes()
        summary = self.pool.summary()
        self.lbl_pool_summary.setText(
            f"算力池节点：{summary['online']} 在线（空闲 {summary['ready']} · 推理 {summary['busy']} · 启动中 {summary['booting']}）/ {summary['total']} 总计"
        )
        prof_by_id = {
            str(p.get("id") or ""): p
            for p in (getattr(self.browser_manager_model, "profiles", None) or [])
            if isinstance(p, dict) and p.get("id")
        }
        self.tbl_nodes.setRowCount(len(nodes))
        for r, n in enumerate(nodes):
            nid = n["node_id"]
            prof = prof_by_id.get(str(n.get("profile_id") or "")) if n.get("source_type") == "browser_profile" else None
            src_txt = (
                format_browser_profile_node_source(prof, str(n.get("profile_id") or ""))
                if n.get("source_type") == "browser_profile"
                else f"手动隧道 ({redact_bridge_token(n.get('bridge_token', ''))})"
            )
            tier_txt = f"{n.get('account_tier', 'Pro')} · {n.get('preferred_gpu', 'A100')}"
            state_txt = str(n.get("state") or "offline")
            cap_badge = _node_capability_badge(n)
            if state_txt in ("ready", "busy") and cap_badge:
                state_txt = f"{state_txt} · {cap_badge}"
            if n.get("last_error"):
                state_txt += f" ({str(n['last_error'])[:28]})"
            gpu_txt = n.get("gpu_name") or "-"
            if n.get("vram_gb"):
                gpu_txt = f"{gpu_txt} ({n['vram_gb']}GB)"

            self.tbl_nodes.setItem(r, 0, QTableWidgetItem(n.get("name", nid)))
            src_item = QTableWidgetItem(src_txt)
            if isinstance(prof, dict):
                src_item.setToolTip(format_browser_profile_tooltip(prof))
            self.tbl_nodes.setItem(r, 1, src_item)
            self.tbl_nodes.setItem(r, 2, QTableWidgetItem(tier_txt))
            pack_id = str(n.get("deploy_profile") or "r2v_bf16")
            pack_item = QTableWidgetItem(self.pool.get_profile_label(pack_id))
            pack_item.setToolTip(pack_id)
            self.tbl_nodes.setItem(r, 3, pack_item)
            self.tbl_nodes.setItem(r, 4, QTableWidgetItem(state_txt))
            self.tbl_nodes.setItem(r, 5, QTableWidgetItem(gpu_txt))
            self.tbl_nodes.setItem(r, 6, QTableWidgetItem(str(n.get("tasks_completed", 0))))

            act_w = QWidget()
            act_l = QHBoxLayout(act_w)
            act_l.setContentsMargins(2, 2, 2, 2)
            act_l.setSpacing(4)
            if n.get("source_type") == "browser_profile":
                btn_go = QPushButton("🚀 启动部署")
                btn_go.clicked.connect(lambda _c=False, node_id=nid: self.scheduler.start_browser_node(node_id))
                act_l.addWidget(btn_go)
            else:
                btn_conn = QPushButton("🔌 重连")
                btn_conn.clicked.connect(lambda _c=False, node_id=nid: self._reconnect_manual(node_id))
                act_l.addWidget(btn_conn)

            btn_probe = QPushButton("🩺")
            btn_probe.setToolTip("健康体检：重新探测远程 GPU / 显存 / 已装模型能力")
            btn_probe.clicked.connect(lambda _c=False, node_id=nid: self.scheduler.probe_node_health(node_id))
            act_l.addWidget(btn_probe)

            btn_edit = QPushButton("⚙️")
            btn_edit.setToolTip("编辑节点配置（切换 GPU / 引擎包）")
            btn_edit.clicked.connect(lambda _c=False, node_id=nid: self._edit_node(node_id))
            act_l.addWidget(btn_edit)

            btn_stop = QPushButton("⏹️ 停机")
            btn_stop.clicked.connect(lambda _c=False, node_id=nid: self.scheduler.shutdown_node(node_id))
            act_l.addWidget(btn_stop)

            btn_del = QPushButton("🗑️")
            btn_del.setToolTip("删除节点")
            btn_del.clicked.connect(lambda _c=False, node_id=nid: self._delete_node(node_id))
            act_l.addWidget(btn_del)
            self.tbl_nodes.setCellWidget(r, 7, act_w)

    def refresh_tasks_table(self):
        snap = self.scheduler.get_queue_snapshot()
        active = snap["active"]
        pending = snap["pending"]
        completed = snap["completed"]
        failed = snap["failed"]
        if hasattr(self, "lbl_queue_summary"):
            mode_badge = "⏸ 已暂停" if snap.get("paused") else ("▶ 挂机运行中" if snap.get("running") else "⚪ 待命")
            self.lbl_queue_summary.setText(
                f"{mode_badge} | 待执行 {len(pending)} · 推理中 {len(active)} · 已完成 {len(completed)} · 失败 {len(failed)} · 每完1条自动校验归位"
            )

        rows = active + pending + completed[-60:] + failed[-60:]
        self.tbl_tasks.setRowCount(len(rows))
        for r, t in enumerate(rows):
            src_tag = "故事" if t.get("source_type") == "story" else (t.get("workspace_name") or "口播")
            proj_txt = f"[{src_tag}] {t.get('project_name') or '-'}"
            seg_txt = str(t.get("segment_name") or t.get("task_id") or "")
            mode_txt = str(t.get("colab_mode") or "AUTO")
            node_txt = str(t.get("assigned_node_name") or "-")
            st_txt = str(t.get("status") or "-")
            info = t.get("last_error") or t.get("progress_msg") or t.get("target_video_path") or ""

            item0 = QTableWidgetItem(proj_txt)
            item0.setData(Qt.ItemDataRole.UserRole, str(t.get("task_id") or ""))
            tip = f"目标路径：{t.get('target_video_path') or '-'}\n模式：{mode_txt}\n状态：{st_txt}"
            if t.get("last_error"):
                tip += f"\n错误：{t['last_error']}"
            item0.setToolTip(tip)

            self.tbl_tasks.setItem(r, 0, item0)
            self.tbl_tasks.setItem(r, 1, QTableWidgetItem(seg_txt))
            self.tbl_tasks.setItem(r, 2, QTableWidgetItem(mode_txt))
            self.tbl_tasks.setItem(r, 3, QTableWidgetItem(node_txt))
            self.tbl_tasks.setItem(r, 4, QTableWidgetItem(st_txt))
            info_item = QTableWidgetItem(str(info))
            info_item.setToolTip(tip)
            self.tbl_tasks.setItem(r, 5, info_item)

    def _selected_task_ids(self) -> list[str]:
        rows = sorted({idx.row() for idx in self.tbl_tasks.selectedIndexes()})
        ids = []
        for r in rows:
            it = self.tbl_tasks.item(r, 0)
            tid = str(it.data(Qt.ItemDataRole.UserRole) or "") if it else ""
            if tid:
                ids.append(tid)
        return ids

    def _find_task_by_id(self, tid: str) -> Optional[dict]:
        snap = self.scheduler.get_queue_snapshot()
        for bucket in ("active", "pending", "failed", "completed"):
            for t in snap[bucket]:
                if str(t.get("task_id")) == tid:
                    return t
        return None

    def _on_tasks_context_menu(self, pos):
        ids = self._selected_task_ids()
        if not ids:
            return
        menu = QMenu(self)
        act_open = menu.addAction("📂 打开目标视频文件夹")
        act_retry = menu.addAction("🔁 重试选中失败任务")
        act_del = menu.addAction("🗑️ 移除选中任务")
        chosen = menu.exec(self.tbl_tasks.viewport().mapToGlobal(pos))
        if chosen is act_open:
            t = self._find_task_by_id(ids[0])
            tp = str((t or {}).get("target_video_path") or "")
            if tp:
                folder = Path(tp).parent
                folder.mkdir(parents=True, exist_ok=True)
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        elif chosen is act_retry:
            self.scheduler.retry_failed_tasks(ids, auto_start=not self.scheduler.is_queue_paused())
            self.refresh_tasks_table()
        elif chosen is act_del:
            self.scheduler.remove_tasks(ids)
            self.refresh_tasks_table()

    def on_pack_oral_projects(self):
        if self.mw is None or not hasattr(self.mw, "get_all_workspaces"):
            QMessageBox.information(self, "提示", "当前窗口未关联主工作区。")
            return
        dlg = _PackOralColabDialog(self.mw, self.pool, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.values()
        if not vals["project_items"]:
            QMessageBox.information(self, "未选择项目", "请至少勾选一个项目。")
            return
        tasks, errs = pack_oral_projects_for_colab(
            vals["project_items"],
            getattr(self.mw, "template_manager", None),
            getattr(self.mw, "config_manager", None),
            workspace_id=vals["workspace_id"],
            workspace_name=vals["workspace_name"],
            colab_mode=vals["colab_mode"],
            preferred_pack_id=vals["preferred_pack_id"],
            skip_completed=vals["skip_completed"],
            open_project=vals["open_project"],
        )
        added = self.scheduler.enqueue_tasks(tasks, auto_start=vals["auto_start"])
        self.refresh_tasks_table()
        summary = (
            f"已从「{vals['workspace_name']}」打包并入队 {added} 条分镜任务"
            + (f"（含 {len(errs)} 条跳过/提示）" if errs else "")
            + ("。\n已尝试自动启动挂机执行！" if vals["auto_start"] else "。\n连接好 Colab 节点后点击「▶ 开始挂机执行」即可。")
        )
        if errs:
            summary += "\n\n提示摘要：\n• " + "\n• ".join(errs[:8])
        self._append_log(f"📦 {summary.splitlines()[0]}")
        QMessageBox.information(self, "打包完成", summary)

    def on_pack_story_projects(self):
        if self.mw is None:
            QMessageBox.information(self, "提示", "当前窗口未关联故事视频配置。")
            return
        dlg = _PackStoryColabDialog(self.mw, self.pool, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.values()
        if not vals["story_projects"]:
            QMessageBox.information(self, "未选择故事项目", "请至少勾选一个故事项目。")
            return
        tasks, errs = pack_story_projects_for_colab(
            vals["story_projects"],
            only_colab_tagged=vals["only_colab_tagged"],
            skip_completed=vals["skip_completed"],
            colab_mode=vals["colab_mode"],
            preferred_pack_id=vals["preferred_pack_id"],
        )
        added = self.scheduler.enqueue_tasks(tasks, auto_start=vals["auto_start"])
        self.refresh_tasks_table()
        summary = (
            f"已从故事视频打包并入队 {added} 条分镜任务"
            + (f"（含 {len(errs)} 条跳过/提示）" if errs else "")
            + ("。" if vals["auto_start"] else "。\n连接好 Colab 节点后点击「▶ 开始挂机执行」即可。")
        )
        if errs:
            summary += "\n\n提示摘要：\n• " + "\n• ".join(errs[:8])
        self._append_log(f"🎬 {summary.splitlines()[0]}")
        QMessageBox.information(self, "打包完成", summary)

    def on_import_bundle(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入 Colab 任务包 JSON", "", "JSON (*.json)")
        if not path:
            return
        try:
            tasks, skipped_done = import_colab_bundle_json(path, skip_completed=True)
        except Exception as exc:
            QMessageBox.critical(self, "导入失败", str(exc))
            return
        added = self.scheduler.enqueue_tasks(tasks, auto_start=False)
        self.refresh_tasks_table()
        self._append_log(f"📂 导入任务包：{Path(path).name} -> 入队 {added} 条（自动跳过磁盘已完成 {skipped_done} 条）")
        QMessageBox.information(
            self,
            "任务包已导入",
            f"已入队 {added} 条待执行任务（自动跳过磁盘已完成 {skipped_done} 条）。\n点击「▶ 开始挂机执行」即可启动。",
        )

    def on_export_bundle(self):
        snap = self.scheduler.get_queue_snapshot()
        export_items = snap["active"] + snap["pending"] + snap["failed"]
        if not export_items:
            export_items = snap["completed"]
        if not export_items:
            QMessageBox.information(self, "队列为空", "当前没有可导出的任务，请先打包口播或故事项目。")
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出 Colab 任务包 JSON", "colab_task_bundle.json", "JSON (*.json)")
        if not path:
            return
        try:
            payload = export_colab_bundle_json(export_items, path, bundle_name=Path(path).stem)
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", str(exc))
            return
        self._append_log(f"💾 已导出任务包：{path}（共 {payload['task_count']} 条）")
        QMessageBox.information(self, "导出成功", f"已导出 {payload['task_count']} 条任务到：\n{path}")

    def on_start_queue(self):
        res = self.scheduler.start_queue()
        self.refresh_tasks_table()
        if res["started"] == 0:
            msg = "当前没有待执行的任务。"
            if res["skipped_existing"]:
                msg += f"（已自动跳过 {res['skipped_existing']} 条磁盘已完成的视频）"
            QMessageBox.information(self, "提示", msg)
        elif res["ready_nodes"] == 0:
            QMessageBox.information(
                self,
                "已进入待命",
                f"队列中 {res['started']} 条任务已准备就绪。\n目前尚未连接在线 Colab 节点；连上任意节点后将自动开始挂机执行并逐条落盘归位。",
            )

    def on_pause_queue(self):
        self.scheduler.pause_queue()
        self.refresh_tasks_table()

    def on_retry_failed(self):
        cnt = self.scheduler.retry_failed_tasks(auto_start=not self.scheduler.is_queue_paused())
        self.refresh_tasks_table()
        if cnt == 0:
            QMessageBox.information(self, "提示", "当前没有失败的任务。")

    def on_clear_finished(self):
        self.scheduler.clear_finished_tasks()
        self.refresh_tasks_table()

    def on_clear_all_tasks(self):
        snap = self.scheduler.get_queue_snapshot()
        total = len(snap["pending"]) + len(snap["completed"]) + len(snap["failed"])
        if total == 0:
            return
        if QMessageBox.question(self, "确认清空队列", f"确定清空 {total} 条待执行/已完成/失败任务记录吗？（不会删除已生成的本地视频）") != QMessageBox.StandardButton.Yes:
            return
        self.scheduler.clear_all_tasks()
        self.refresh_tasks_table()

    def on_add_browser_node(self):
        profs = list(getattr(self.browser_manager_model, "profiles", None) or [])
        if not profs:
            QMessageBox.information(self, "无浏览器分身", "请先在「🌐 浏览器管理」标签页添加或扫描至少一个浏览器分身。")
            return
        packs = self.pool.list_engine_packs(include_builtin=True)
        dlg = _AddColabBrowserNodeDialog(profs, self, engine_packs=packs)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.pool.upsert_node(dlg.values())
            self.refresh_nodes_table()

    def on_add_manual_node(self):
        packs = self.pool.list_engine_packs(include_builtin=True)
        dlg = _ManualTunnelDialog(parent=self, engine_packs=packs)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            vals = dlg.values()
            if not vals["bridge_url"] or not vals["bridge_token"]:
                QMessageBox.warning(self, "信息不完整", "请同时填写 Bridge URL 与 X-Bridge-Token。")
                return
            vals["node_id"] = f"cm_{uuid.uuid4().hex[:8]}"
            node = self.pool.upsert_node(vals)
            self.scheduler.connect_manual_node(node["node_id"], vals["bridge_url"], vals["bridge_token"])
            self.refresh_nodes_table()

    def _edit_node(self, node_id: str):
        n = self.pool.get_node(node_id)
        if not n:
            return
        packs = self.pool.list_engine_packs(include_builtin=True)
        if n.get("source_type") == "browser_profile":
            profs = list(getattr(self.browser_manager_model, "profiles", None) or [])
            if not profs:
                pid = str(n.get("profile_id") or "")
                profs = [{"id": pid, "profile_dir": pid, "remark": n.get("name", pid)}]
            dlg = _AddColabBrowserNodeDialog(profs, self, engine_packs=packs, existing_node=n)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self.pool.upsert_node(dlg.values())
                self.refresh_nodes_table()
        else:
            dlg = _ManualTunnelDialog(parent=self, engine_packs=packs, existing_node=n)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                vals = dlg.values()
                if not vals["bridge_token"]:
                    vals["bridge_token"] = str(n.get("bridge_token") or "")
                self.pool.upsert_node(vals)
                if vals["bridge_url"] and vals["bridge_token"] and dlg.edt_token.text().strip():
                    self.scheduler.connect_manual_node(node_id, vals["bridge_url"], vals["bridge_token"])
                self.refresh_nodes_table()

    def _reconnect_manual(self, node_id: str):
        n = self.pool.get_node(node_id)
        if not n:
            return
        packs = self.pool.list_engine_packs(include_builtin=True)
        dlg = _ManualTunnelDialog(n.get("bridge_url", ""), n.get("name", ""), self, engine_packs=packs, existing_node=n)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            vals = dlg.values()
            tok = vals["bridge_token"] or str(n.get("bridge_token") or "")
            if vals["bridge_url"] and tok:
                self.pool.upsert_node(vals)
                self.scheduler.connect_manual_node(node_id, vals["bridge_url"], tok)
                self.refresh_nodes_table()

    def _delete_node(self, node_id: str):
        self.scheduler.shutdown_node(node_id, close_browser=False)
        self.pool.remove_node(node_id)
        self.refresh_nodes_table()

    def on_manage_engine_packs(self):
        dlg = ColabEnginePackManagerDialog(self.pool, self)
        dlg.exec()
        self.refresh_nodes_table()

    def on_copy_deploy_script(self):
        packs = self.pool.list_engine_packs(include_builtin=True)
        labels = [f"{p.get('name', p['pack_id'])} [{p['pack_id']}]" for p in packs]
        default_idx = 0
        sel_row = self.tbl_nodes.currentRow()
        if sel_row >= 0:
            nodes = self.pool.list_nodes()
            if sel_row < len(nodes):
                sel_pid = nodes[sel_row].get("deploy_profile")
                for i, p in enumerate(packs):
                    if p.get("pack_id") == sel_pid:
                        default_idx = i
                        break

        choice, ok = QInputDialog.getItem(
            self,
            "选择要复制的引擎包部署脚本",
            "请选择要部署到 Colab 的引擎包配方：",
            labels,
            default_idx,
            False,
        )
        if not ok or not choice:
            return
        chosen_pack = packs[labels.index(choice)]
        pid = str(chosen_pack["pack_id"])
        full_pack = (
            self.pool.get_engine_pack(pid, include_workflow=False)
            if (pid == "h3_pika_hybrid_int8" or pid.startswith("custom_"))
            else None
        )

        s = self.pool.get_settings()
        code, tok = generate_colab_deploy_cell(
            profile=pid,
            install_te_speed=bool(s.get("enable_te_speed", False)),
            install_sage_attention=bool(s.get("enable_sage_attention", False)),
            hf_token=str(s.get("hf_token") or ""),
            custom_pack=full_pack,
        )
        cb = QGuiApplication.clipboard()
        if cb:
            cb.setText(code)
        QMessageBox.information(
            self,
            "部署脚本已复制",
            f"已复制引擎包「{self.pool.get_profile_label(pid)}」的一键部署脚本到剪贴板！\n随机 Token 预览：{redact_bridge_token(tok)}\n\n"
            "粘贴到 Colab 单元格运行后，若采用手动连接，请复制输出中的 FLOWCUE_COLAB_READY 行里的 URL 与 Token。",
        )

    def on_shutdown_all(self):
        self.scheduler.shutdown_all_nodes(wait=False)
        self._append_log("🛑 已对全部在线节点触发停机与运行时销毁指令。")
