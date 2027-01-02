# -*- coding: utf-8 -*-
"""
顶栏「📐 工位实时总控面板」弹出对话框 (DockDashboardDialog)

提供一站式可视化管控：
1. 模式切换：`右半屏 4 宫格` / `全屏 8 宫格` / `启用固定工位` / 网页缩放比例 (`30%~100%`) / `🔄 全部重排并校准`。
2. 实时工位卡片（2×2 或 2×4）：展示每个工位的归属模块、浏览器身份、平台、实测缩放/分格状态（`50% ✅` / `校准中 ⏳`），
   并提供单格快捷操作：`📍定位`、`📐重排`、`❌关闭`。
3. 活跃模块动态配额条（方案 A：均分保底 + 空闲借用）：展示每个活跃模块 `已用 / 生效配额`，
   支持随时手动选择 `自动均衡` 或 `锁 1..cap 格`。
"""
from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from services.browser_coordinator import get_browser_coordinator, get_profile_instance_guard
from services.browser_dock_manager import (
    DOCK_MODE_FULL_8,
    DOCK_MODE_RIGHT_4,
    BrowserDockSlotManager,
    get_browser_dock_manager,
    get_dock_mode_label,
    list_dock_modes,
)
from services.theme_tokens import apply_widget_role, get_tokens

_ZOOM_PRESETS = (30, 40, 50, 60, 75, 100)
_PLATFORM_LABELS = {
    "flow": "Flow",
    "chatgpt": "GPT",
    "gpt": "GPT",
    "runninghub": "RH",
    "muse": "Muse",
    "dola": "Dola",
    "seedance": "Dola",
    "pixverse": "PixVerse",
    "vids": "Vids",
    "gemini": "Gemini",
    "gemini_music": "Gemini",
    "colab": "Colab",
    "colab_h3": "Colab",
}


class DockDashboardDialog(QDialog):
    """全局浏览器固定工位实时总控面板（非阻塞自动刷新，关闭即停定时器）。"""

    def __init__(self, main_window=None, parent=None) -> None:
        q_parent = parent if isinstance(parent, QWidget) else (main_window if isinstance(main_window, QWidget) else None)
        super().__init__(q_parent)
        self.mw = main_window
        self.setObjectName("DockDashboardDialog")
        self.setWindowTitle("📐 工位实时总控面板")
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setMinimumWidth(680)
        self._last_quota_sig = None
        self._last_grid_cap = 0
        self._slot_widgets: dict[int, dict] = {}
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(1200)
        self._refresh_timer.timeout.connect(self.refresh_state)

        self._build_ui()
        self.refresh_state(force=True)

    @property
    def dock(self):
        d = getattr(self.mw, "browser_dock_manager", None) if self.mw is not None else None
        return d if d is not None else get_browser_dock_manager()

    @property
    def plugin_server(self):
        return getattr(self.mw, "plugin_server", None) if self.mw is not None else None

    @property
    def config_manager(self):
        return getattr(self.mw, "config_manager", None) if self.mw is not None else None

    def _build_ui(self) -> None:
        tk = get_tokens()
        bg = tk.get("bg_surface", "#FFFFFF")
        border = tk.get("border", "#E2E8F0")
        subtle = tk.get("bg_subtle", "#F8FAFC")
        text_primary = tk.get("text_primary", "#0F172A")
        text_muted = tk.get("text_secondary", "#64748B")

        self.setStyleSheet(
            f"""
            QDialog#DockDashboardDialog {{
                background: {subtle};
                color: {text_primary};
            }}
            QFrame#DockSlotCard {{
                background: {bg};
                border: 1px solid {border};
                border-radius: 10px;
            }}
            QFrame#DockSlotCard[occupied="true"] {{
                border: 1px solid #93C5FD;
            }}
            QFrame#DockSectionBox {{
                background: {bg};
                border: 1px solid {border};
                border-radius: 10px;
            }}
            QLabel#DockMuted {{
                color: {text_muted};
                font-size: 12px;
            }}
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        # 1) 顶部模式控制栏
        ctrl_box = QFrame()
        ctrl_box.setObjectName("DockSectionBox")
        ctrl_row = QHBoxLayout(ctrl_box)
        ctrl_row.setContentsMargins(10, 8, 10, 8)
        ctrl_row.setSpacing(8)

        lbl_mode = QLabel("工位:")
        lbl_mode.setObjectName("DockMuted")
        ctrl_row.addWidget(lbl_mode)

        self.cmb_mode = QComboBox()
        self.cmb_mode.setMinimumWidth(165)
        self.cmb_mode.setToolTip("支持 9 种固定工位布局（右半屏/左半屏 4/6/8 格 · 全屏 8/12/16 格），切换立即生效")
        for spec in list_dock_modes():
            self.cmb_mode.addItem(f"{spec['label']} (上限{spec['max_slots']})", spec["key"])
        self.cmb_mode.currentIndexChanged.connect(self._on_mode_combo_changed)
        ctrl_row.addWidget(self.cmb_mode)

        self.btn_mode_r4 = QPushButton("右4格")
        self.btn_mode_r4.setCheckable(True)
        self.btn_mode_r4.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mode_r4.clicked.connect(lambda: self._on_switch_mode(DOCK_MODE_RIGHT_4))
        apply_widget_role(self.btn_mode_r4, variant="secondary", size="sm")
        ctrl_row.addWidget(self.btn_mode_r4)

        self.btn_mode_f8 = QPushButton("全8格")
        self.btn_mode_f8.setCheckable(True)
        self.btn_mode_f8.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mode_f8.clicked.connect(lambda: self._on_switch_mode(DOCK_MODE_FULL_8))
        apply_widget_role(self.btn_mode_f8, variant="secondary", size="sm")
        ctrl_row.addWidget(self.btn_mode_f8)

        self.chk_enabled = QCheckBox("启用固定工位")
        self.chk_enabled.toggled.connect(self._on_toggle_enabled)
        ctrl_row.addWidget(self.chk_enabled)

        ctrl_row.addStretch(1)

        lbl_zoom = QLabel("缩放:")
        lbl_zoom.setObjectName("DockMuted")
        ctrl_row.addWidget(lbl_zoom)

        self.cmb_zoom = QComboBox()
        for z in _ZOOM_PRESETS:
            self.cmb_zoom.addItem(f"{z}%", z)
        self.cmb_zoom.setMinimumWidth(72)
        self.cmb_zoom.currentIndexChanged.connect(self._on_zoom_changed)
        ctrl_row.addWidget(self.cmb_zoom)

        self.btn_tile_all = QPushButton("🔄 全部重排并校准 50%")
        self.btn_tile_all.setToolTip(
            "仅重排与校准已绑定受管任务、已激活插件并停留在生成任务页的浏览器窗口；\n"
            "自动跳过未安装插件、未激活插件、以及正在看表格/文档的普通浏览器。"
        )
        self.btn_tile_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_tile_all.clicked.connect(self._on_tile_all)
        apply_widget_role(self.btn_tile_all, variant="primary", size="sm")
        ctrl_row.addWidget(self.btn_tile_all)

        root.addWidget(ctrl_box)

        # 2) 概要状态行
        info_row = QHBoxLayout()
        info_row.setContentsMargins(2, 0, 2, 0)
        self.lbl_summary = QLabel("正在读取工位状态...")
        self.lbl_summary.setObjectName("DockMuted")
        info_row.addWidget(self.lbl_summary, 1)
        self.btn_clear_unowned = QPushButton("🧹 清理非托管")
        self.btn_clear_unowned.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_unowned.setToolTip("一键释放所有「手动/未标记」占用的非托管工位（不会影响运行中的自动任务）")
        self.btn_clear_unowned.clicked.connect(self._on_release_unowned_slots)
        apply_widget_role(self.btn_clear_unowned, variant="ghost", size="sm")
        info_row.addWidget(self.btn_clear_unowned)
        self.lbl_feedback = QLabel("")
        self.lbl_feedback.setObjectName("DockMuted")
        info_row.addWidget(self.lbl_feedback)
        root.addLayout(info_row)

        # 3) 可视化宫格工位卡片区域（支持 4/6/8/12/16 格，自动滚动不撑爆小屏）
        self.grid_scroll = QScrollArea()
        self.grid_scroll.setWidgetResizable(True)
        self.grid_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.grid_scroll.setMaximumHeight(460)
        self.grid_host = QWidget()
        self.grid_layout = QGridLayout(self.grid_host)
        self.grid_layout.setContentsMargins(0, 0, 0, 0)
        self.grid_layout.setSpacing(6)
        self.grid_scroll.setWidget(self.grid_host)
        root.addWidget(self.grid_scroll)

        # 4) 活跃模块动态配额控制栏
        quota_box = QFrame()
        quota_box.setObjectName("DockSectionBox")
        quota_v = QVBoxLayout(quota_box)
        quota_v.setContentsMargins(10, 8, 10, 8)
        quota_v.setSpacing(6)

        qh = QHBoxLayout()
        q_title = QLabel("⚖️ 活跃模块动态配额（方案 A：均分保底 + 空闲自动借用）")
        q_title.setStyleSheet("font-weight: 600; font-size: 12px;")
        qh.addWidget(q_title, 1)
        btn_reset_q = QPushButton("全部恢复自动")
        btn_reset_q.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_reset_q.clicked.connect(self._on_reset_all_quotas)
        apply_widget_role(btn_reset_q, variant="ghost", size="sm")
        qh.addWidget(btn_reset_q)
        quota_v.addLayout(qh)

        self.quota_scroll = QScrollArea()
        self.quota_scroll.setWidgetResizable(True)
        self.quota_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.quota_scroll.setMaximumHeight(165)
        self.quota_inner = QWidget()
        self.quota_layout = QVBoxLayout(self.quota_inner)
        self.quota_layout.setContentsMargins(0, 0, 0, 0)
        self.quota_layout.setSpacing(4)
        self.quota_scroll.setWidget(self.quota_inner)
        quota_v.addWidget(self.quota_scroll)

        root.addWidget(quota_box)

        # 5) 底部按钮
        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_settings = QPushButton("⚙️ 详细设置...")
        btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_settings.clicked.connect(self._on_open_settings)
        apply_widget_role(btn_settings, variant="ghost", size="sm")
        foot.addWidget(btn_settings)

        btn_close = QPushButton("关闭")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.close)
        apply_widget_role(btn_close, variant="secondary", size="sm")
        foot.addWidget(btn_close)
        root.addLayout(foot)

    def _rebuild_slot_cards(self, cap: int) -> None:
        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._slot_widgets.clear()
        cols = 4 if cap >= 8 else (3 if cap == 6 else 2)
        compact = cap >= 12
        for idx in range(cap):
            card = QFrame()
            card.setObjectName("DockSlotCard")
            card.setProperty("occupied", False)
            card.setMinimumWidth(156 if cols == 4 else (200 if cols == 3 else 280))
            cv = QVBoxLayout(card)
            cv.setContentsMargins(8 if compact else 10, 6 if compact else 8, 8 if compact else 10, 6 if compact else 8)
            cv.setSpacing(2 if compact else 4)

            hdr = QHBoxLayout()
            hdr.setSpacing(6)
            lbl_num = QLabel(f"工位 {idx + 1}")
            lbl_num.setStyleSheet("font-weight: 700; font-size: 13px;")
            hdr.addWidget(lbl_num)
            hdr.addStretch(1)
            lbl_badge = QLabel("空闲")
            lbl_badge.setStyleSheet("font-size: 11px; color: #64748B;")
            hdr.addWidget(lbl_badge)
            cv.addLayout(hdr)

            lbl_owner = QLabel("—")
            lbl_owner.setStyleSheet("font-size: 12px;")
            lbl_owner.setWordWrap(False)
            cv.addWidget(lbl_owner)

            lbl_prof = QLabel("等待分配任务")
            lbl_prof.setObjectName("DockMuted")
            lbl_prof.setWordWrap(False)
            cv.addWidget(lbl_prof)

            btn_row = QHBoxLayout()
            btn_row.setSpacing(4)
            b_loc = QPushButton("📍定位")
            b_tile = QPushButton("📐重排")
            b_cls = QPushButton("❌关闭")
            for b in (b_loc, b_tile, b_cls):
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                apply_widget_role(b, variant="ghost", size="sm")
                b.setEnabled(False)
                btn_row.addWidget(b)
            btn_row.addStretch(1)
            b_loc.clicked.connect(lambda _=False, s=idx: self._on_slot_locate(s))
            b_tile.clicked.connect(lambda _=False, s=idx: self._on_slot_realign(s))
            b_cls.clicked.connect(lambda _=False, s=idx: self._on_slot_close(s))
            cv.addLayout(btn_row)

            self.grid_layout.addWidget(card, idx // cols, idx % cols)
            self._slot_widgets[idx] = {
                "card": card,
                "badge": lbl_badge,
                "owner": lbl_owner,
                "prof": lbl_prof,
                "btn_loc": b_loc,
                "btn_tile": b_tile,
                "btn_cls": b_cls,
                "client_id": "",
                "profile_id": "",
            }
        self._last_grid_cap = cap
        self.setMinimumWidth(780 if cap >= 8 else 640)

    def _rebuild_quota_rows(self, modules: list[dict], cap: int) -> None:
        while self.quota_layout.count():
            item = self.quota_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if not modules:
            lbl = QLabel("当前无活跃多窗调度器；启动全自动生图 / 全局托管 / 故事视频后可在此实时查看与锁定格数。")
            lbl.setObjectName("DockMuted")
            lbl.setWordWrap(True)
            self.quota_layout.addWidget(lbl)
            return

        coord = get_browser_coordinator()
        for m in modules:
            oid = str(m.get("owner_id") or "")
            row_w = QWidget()
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(2, 2, 2, 2)
            rl.setSpacing(8)

            lbl_name = QLabel(str(m.get("owner_label") or oid))
            lbl_name.setStyleSheet("font-weight: 600; font-size: 12px;")
            rl.addWidget(lbl_name, 1)

            used = int(m.get("active_used") or 0)
            eff_q = int(m.get("effective_quota") or 0)
            base_f = int(m.get("base_floor") or 0)
            want = int(m.get("desired_max") or 0)
            lbl_stat = QLabel(f"已用 {used} / 生效 {eff_q} 格  (保底 {base_f} · 需求 {want})")
            lbl_stat.setObjectName("DockMuted")
            rl.addWidget(lbl_stat)

            cmb = QComboBox()
            cmb.addItem("自动均衡", None)
            for k in range(1, max(1, cap) + 1):
                cmb.addItem(f"锁 {k} 格", k)
            mq = m.get("manual_quota")
            sel_idx = 0
            if mq is not None:
                for i in range(1, cmb.count()):
                    if cmb.itemData(i) == int(mq):
                        sel_idx = i
                        break
            cmb.setCurrentIndex(sel_idx)
            cmb.setMinimumWidth(96)

            def _on_q_change(_i, _oid=oid, _cmb=cmb):
                val = _cmb.currentData()
                coord.set_manual_quota(_oid, None if val is None else int(val))
                self.dock._emit_changed()
                self.refresh_state(force=True)

            cmb.currentIndexChanged.connect(_on_q_change)
            rl.addWidget(cmb)
            self.quota_layout.addWidget(row_w)

    def refresh_state(self, force: bool = False) -> None:
        dock = self.dock
        snap = dock.snapshot()
        enabled = bool(snap.get("enabled", True))
        mode = str(snap.get("mode") or DOCK_MODE_RIGHT_4)
        cap = int(snap.get("max_slots") or 4)
        used = int(snap.get("used_slots") or 0)
        zoom_pct = int(snap.get("zoom_pct") or 50)
        slots_map = snap.get("slots") or {}

        # 同步顶部控件（阻止信号回环）
        self.cmb_mode.blockSignals(True)
        self.btn_mode_r4.blockSignals(True)
        self.btn_mode_f8.blockSignals(True)
        self.chk_enabled.blockSignals(True)
        self.cmb_zoom.blockSignals(True)
        try:
            m_idx = self.cmb_mode.findData(mode)
            if m_idx >= 0:
                self.cmb_mode.setCurrentIndex(m_idx)
            self.btn_mode_r4.setChecked(enabled and mode == DOCK_MODE_RIGHT_4)
            self.btn_mode_f8.setChecked(enabled and mode == DOCK_MODE_FULL_8)
            self.chk_enabled.setChecked(enabled)
            z_idx = self.cmb_zoom.findData(zoom_pct)
            if z_idx >= 0:
                self.cmb_zoom.setCurrentIndex(z_idx)
            else:
                self.cmb_zoom.addItem(f"{zoom_pct}%", zoom_pct)
                self.cmb_zoom.setCurrentIndex(self.cmb_zoom.count() - 1)
            self.btn_tile_all.setText(f"🔄 全部重排并校准 {zoom_pct}%")
            self.btn_tile_all.setEnabled(enabled)
        finally:
            self.cmb_mode.blockSignals(False)
            self.btn_mode_r4.blockSignals(False)
            self.btn_mode_f8.blockSignals(False)
            self.chk_enabled.blockSignals(False)
            self.cmb_zoom.blockSignals(False)

        mode_lbl = get_dock_mode_label(mode)
        state_lbl = "已启用" if enabled else "已暂停"
        usage_txt = dock.describe_usage() if hasattr(dock, "describe_usage") else ""
        self.lbl_summary.setText(
            f"{state_lbl} · {mode_lbl} · 占用 {used}/{cap} · 目标缩放 {zoom_pct}% · 分布：{usage_txt or '空闲'}"
        )

        if self._last_grid_cap != cap:
            self._rebuild_slot_cards(cap)

        ps = self.plugin_server
        for idx in range(cap):
            w = self._slot_widgets.get(idx)
            if not w:
                continue
            entry = slots_map.get(idx)
            card: QFrame = w["card"]
            if not entry:
                card.setProperty("occupied", False)
                w["badge"].setText("空闲")
                w["badge"].setStyleSheet("font-size: 11px; color: #94A3B8;")
                w["owner"].setText("—")
                w["prof"].setText("等待分配任务")
                w["client_id"] = ""
                w["profile_id"] = ""
                w["btn_loc"].setEnabled(False)
                w["btn_tile"].setEnabled(False)
                w["btn_cls"].setEnabled(False)
            else:
                cid = str(entry.get("client_id") or "").strip()
                pid = str(entry.get("profile_id") or "").strip()
                plat = str(entry.get("platform") or "").strip().lower()
                plat_lbl = _PLATFORM_LABELS.get(plat, plat.upper() if plat else "未知")
                owner_lbl = str(entry.get("owner_label") or entry.get("owner_id") or "手动/未标记").strip()
                prof_lbl = str(entry.get("profile_label") or pid or cid or "未命名").strip()
                az = entry.get("actual_zoom")
                verified = bool(entry.get("layout_verified", False))
                disc_at = float(entry.get("disconnected_at") or 0.0)
                if disc_at > 0.0:
                    badge_txt = "断线宽限"
                    badge_css = "font-size: 11px; color: #D97706; font-weight: 600;"
                elif not cid:
                    badge_txt = "启动中 ⏳"
                    badge_css = "font-size: 11px; color: #2563EB; font-weight: 600;"
                elif verified:
                    pct = int(round(float(az if az is not None else zoom_pct / 100.0) * 100))
                    badge_txt = f"{pct}% ✅"
                    badge_css = "font-size: 11px; color: #16A34A; font-weight: 600;"
                else:
                    pct_part = f"{int(round(float(az) * 100))}% " if az is not None else ""
                    badge_txt = f"{pct_part}校准中 ⏳"
                    badge_css = "font-size: 11px; color: #D97706; font-weight: 600;"

                card.setProperty("occupied", True)
                w["badge"].setText(badge_txt)
                w["badge"].setStyleSheet(badge_css)
                w["owner"].setText(f"[{plat_lbl}] {owner_lbl}")
                w["prof"].setText(prof_lbl)
                w["client_id"] = cid
                w["profile_id"] = pid
                online_ok = bool(cid) and (ps is None or ps.get_client(cid) is not None)
                w["btn_loc"].setEnabled(online_ok)
                w["btn_tile"].setEnabled(online_ok and enabled)
                w["btn_cls"].setEnabled(bool(cid or pid))

            card.style().unpolish(card)
            card.style().polish(card)

        q_snap = get_browser_coordinator().snapshot(cap=cap)
        mods = list(q_snap.get("modules") or [])
        q_sig = tuple(
            (
                m.get("owner_id"),
                m.get("owner_label"),
                m.get("active_used"),
                m.get("effective_quota"),
                m.get("base_floor"),
                m.get("desired_max"),
                m.get("manual_quota"),
            )
            for m in mods
        )
        if force or q_sig != self._last_quota_sig:
            self._last_quota_sig = q_sig
            self._rebuild_quota_rows(mods, cap)

    def _on_mode_combo_changed(self, _idx: int) -> None:
        raw = self.cmb_mode.currentData()
        if raw:
            self._on_switch_mode(str(raw))

    def _on_switch_mode(self, mode: str) -> None:
        norm_mode = BrowserDockSlotManager.normalize_mode(mode)
        if self.mw is not None and hasattr(self.mw, "_switch_browser_dock_mode"):
            self.mw._switch_browser_dock_mode(norm_mode, enabled=True)
        else:
            self.dock.configure(enabled=True, mode=norm_mode)
        self.lbl_feedback.setText(f"已切换为{get_dock_mode_label(norm_mode)}")
        self.refresh_state(force=True)

    def _on_toggle_enabled(self, checked: bool) -> None:
        if self.mw is not None and hasattr(self.mw, "_switch_browser_dock_mode"):
            self.mw._switch_browser_dock_mode(self.dock.mode, enabled=bool(checked))
        else:
            self.dock.configure(enabled=bool(checked))
        self.lbl_feedback.setText("已启用固定工位" if checked else "已暂停固定工位")
        self.refresh_state(force=True)

    def _on_zoom_changed(self, _idx: int) -> None:
        raw = self.cmb_zoom.currentData()
        if raw is None:
            return
        z = int(raw)
        cm = self.config_manager
        if cm is not None:
            cm.browser_dock_zoom_pct = z
            try:
                cm.save()
            except Exception:
                pass
        self.dock.configure(zoom_pct=z)
        ps = self.plugin_server
        if ps is not None and self.dock.enabled:
            try:
                ps.tile_all_online_clients(raise_no_activate=True)
            except Exception:
                pass
        self.lbl_feedback.setText(f"已更新目标缩放为 {z}%")
        self.refresh_state(force=True)

    def _on_tile_all(self) -> None:
        ps = self.plugin_server
        if ps is None:
            self.lbl_feedback.setText("插件服务未就绪")
            return
        try:
            tiled, skipped = ps.tile_all_online_clients(raise_no_activate=True)
            if tiled == 0:
                extra = f"（已跳过 {skipped} 个非受管/未激活/非生成页窗口）" if skipped else ""
                self.lbl_feedback.setText(f"当前无受管生成窗口可重排{extra}")
            else:
                extra = f"（已跳过 {skipped} 个非受管/未激活/非生成页窗口）" if skipped else ""
                self.lbl_feedback.setText(f"已校准 {tiled} 个受管生成窗口{extra}")
        except Exception as exc:
            self.lbl_feedback.setText(f"重排异常：{exc}")
        self.refresh_state(force=True)

    def _on_slot_locate(self, slot_idx: int) -> None:
        w = self._slot_widgets.get(slot_idx) or {}
        cid = w.get("client_id") or ""
        if not cid or self.plugin_server is None:
            return
        try:
            self.plugin_server.locate_client(cid)
            self.lbl_feedback.setText(f"已定位工位 {slot_idx + 1}")
        except Exception as exc:
            self.lbl_feedback.setText(f"定位失败：{exc}")

    def _on_slot_realign(self, slot_idx: int) -> None:
        w = self._slot_widgets.get(slot_idx) or {}
        cid = w.get("client_id") or ""
        if not cid or self.plugin_server is None:
            return
        try:
            res = self.plugin_server.snap_and_zoom_client(cid, allow_assign=False, raise_no_activate=True, retries=True)
            if res.get("docked"):
                self.lbl_feedback.setText(f"已重新校准工位 {slot_idx + 1}")
            else:
                self.lbl_feedback.setText(f"已跳过工位 {slot_idx + 1}（未激活插件或不在生成任务页）")
        except Exception as exc:
            self.lbl_feedback.setText(f"重排失败：{exc}")
        self.refresh_state(force=True)

    def _on_release_unowned_slots(self) -> None:
        removed = 0
        if hasattr(self.dock, "release_unowned_slots"):
            removed = int(self.dock.release_unowned_slots() or 0)
        self.lbl_feedback.setText(f"已释放 {removed} 个非托管工位" if removed else "当前无非托管残留工位")
        self.refresh_state(force=True)

    def _on_slot_close(self, slot_idx: int) -> None:
        w = self._slot_widgets.get(slot_idx) or {}
        cid = w.get("client_id") or ""
        pid = w.get("profile_id") or ""
        ps = self.plugin_server
        if cid and ps is not None and hasattr(ps, "close_client_browser"):
            try:
                ps.close_client_browser(cid)
            except Exception:
                pass
        if cid or pid:
            get_profile_instance_guard().mark_closing(pid, client_id=cid, timeout_sec=6.0)
            self.dock.release_slot_by_profile(pid, client_id=cid, force=True)
        if cid and ps is not None and hasattr(ps, "force_drop_client"):
            QTimer.singleShot(
                1200,
                lambda _cid=cid: (
                    ps.force_drop_client(_cid)
                    if (ps is not None and ps.get_client(_cid) is not None)
                    else None
                ),
            )
        self.lbl_feedback.setText(f"已关闭并释放工位 {slot_idx + 1}")
        self.refresh_state(force=True)

    def _on_reset_all_quotas(self) -> None:
        coord = get_browser_coordinator()
        for oid in list(coord.get_manual_quotas().keys()):
            coord.set_manual_quota(oid, None)
        self.dock._emit_changed()
        self.lbl_feedback.setText("已恢复所有模块为自动均衡配额")
        self.refresh_state(force=True)

    def _on_open_settings(self) -> None:
        if self.mw is not None and hasattr(self.mw, "open_settings_dialog"):
            self.close()
            self.mw.open_settings_dialog(initial_tab=0)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_state(force=True)
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def hideEvent(self, event) -> None:
        self._refresh_timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._refresh_timer.stop()
        super().closeEvent(event)
