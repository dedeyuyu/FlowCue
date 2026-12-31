# -*- coding: utf-8 -*-
"""
多工作区并行「全局托管」容器 (HostedModeContainerWidget)。

核心能力：
1. 自动为「项目管理」中的每个工作区（如「项目管理」「小孩」）创建独立的 `HostedModeWidget` 托管通道页签。
2. 每个通道拥有独立配置 (`hosted_mode.json` / `hosted_mode_<ws_id>.json`)、独立队列、独立 `batch_id` 命名空间与独立 `BrowserWaveScheduler`。
3. 所有通道共享底层 `BrowserProfileLeaseManager` 与 `get_other_busy_cids()`，确保多路并行托管时绝不抢同一个浏览器窗口、绝不串台。
4. 通过 `__getattr__` 透明代理到当前活动通道，100% 兼容既有外部调用与 UI 测试。
"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from views.hosted_mode_widget import HostedModeWidget


class HostedModeContainerWidget(QWidget):
    """多工作区并行全局托管容器。"""

    def __init__(self, plugin_server, main_window, parent=None):
        super().__init__(parent)
        self.plugin_server = plugin_server
        self.mw = main_window
        self._channels: dict[str, HostedModeWidget] = {}
        self._channel_labels: dict[str, str] = {}
        self._channel_status: dict[str, tuple[bool, str]] = {}
        self._external_channel_id = "external_duet"

        self._init_ui()
        self.sync_workspaces()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(2)

        hdr = QWidget(self)
        hdr.setFixedHeight(32)
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(8, 2, 8, 2)
        hl.setSpacing(8)

        self.lbl_multi_summary = QLabel("🔀 多工作区并行全局托管：初始化中...")
        self.lbl_multi_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_multi_summary.setMinimumWidth(120)
        self.lbl_multi_summary.setStyleSheet("font-size: 12px; font-weight: bold;")
        hl.addWidget(self.lbl_multi_summary, 1)

        self.btn_open_colab = QPushButton("☁️ 打开 Colab 算力中心")
        self.btn_open_colab.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_colab.setToolTip("需要用 Colab H3 挂机跑口播/故事时，直接前往独立的「Colab 算力」中心整包打包执行")
        self.btn_open_colab.setStyleSheet(
            "QPushButton { background: #0284C7; color: #fff; font-size: 11px; font-weight: bold; "
            "padding: 3px 10px; border-radius: 4px; border: none; }"
            "QPushButton:hover { background: #0369A1; }"
        )
        self.btn_open_colab.clicked.connect(self._on_open_colab_center)
        hl.addWidget(self.btn_open_colab)
        root.addWidget(hdr)

        self.channel_tabs = QTabWidget(self)
        self.channel_tabs.setDocumentMode(True)
        self.channel_tabs.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        root.addWidget(self.channel_tabs, 1)

    def _on_open_colab_center(self):
        if not self.mw:
            return
        if hasattr(self.mw, "_switch_to_tab_key"):
            try:
                self.mw._switch_to_tab_key("colab_compute")
                return
            except Exception:
                pass
        if hasattr(self.mw, "main_tab_widget") and hasattr(self.mw, "colab_compute_tab"):
            try:
                idx = self.mw.main_tab_widget.indexOf(self.mw.colab_compute_tab)
                if idx >= 0:
                    self.mw.main_tab_widget.setCurrentIndex(idx)
            except Exception:
                pass

    def _create_channel(
        self,
        channel_id: str,
        label: str,
        *,
        bound_workspace_id: str = "",
    ) -> HostedModeWidget:
        ch = HostedModeWidget(
            self.plugin_server,
            self.mw,
            self.channel_tabs,
            bound_workspace_id=bound_workspace_id,
            channel_id=channel_id,
            channel_label=label,
        )
        ch._host_container = self
        ch.channel_status_changed.connect(self._on_channel_status_changed)
        self._channels[channel_id] = ch
        self._channel_labels[channel_id] = label
        self._channel_status[channel_id] = (False, "")
        self.channel_tabs.addTab(ch, f"📁 {label}")
        return ch

    def _on_channel_status_changed(self, channel_id: str, is_active: bool, summary: str):
        self._channel_status[channel_id] = (bool(is_active), str(summary or ""))
        self._refresh_tab_titles_and_summary()

    def _refresh_tab_titles_and_summary(self):
        running_cnt = 0
        for cid, ch in self._channels.items():
            base_lbl = self._channel_labels.get(cid, cid)
            is_act, summary = self._channel_status.get(cid, (False, ""))
            if is_act:
                running_cnt += 1
                title = f"🟢 {base_lbl} · {summary or '运行中'}"
            elif summary:
                title = f"🟡 {base_lbl} · {summary}"
            elif cid == self._external_channel_id:
                title = f"🎭 {base_lbl}"
            else:
                title = f"📁 {base_lbl}"
            idx = self.channel_tabs.indexOf(ch)
            if idx >= 0:
                self.channel_tabs.setTabText(idx, title)

        total = len(self._channels)
        self.lbl_multi_summary.setText(
            f"🔀 多工作区并行全局托管：{total} 个独立通道（运行中 {running_cnt} 个）· 共享分身锁防抢号"
        )

    def sync_workspaces(self):
        """同步所有「项目管理」工作区为独立托管通道子页签。"""
        workspaces = list(self.mw.get_all_workspaces() or []) if (self.mw and hasattr(self.mw, "get_all_workspaces")) else []
        prev_cur = self.channel_tabs.currentWidget()

        if not workspaces:
            if not self._channels:
                self._create_channel("ws_1", "项目管理", bound_workspace_id="ws_1")
            self._refresh_tab_titles_and_summary()
            return

        valid_ws_ids = {str(ws.workspace_id) for ws in workspaces}
        # 1. Add or rename channels matching current workspaces
        for ws in workspaces:
            wid = str(ws.workspace_id)
            wname = str(ws.workspace_name or wid)
            if wid not in self._channels:
                self._create_channel(wid, wname, bound_workspace_id=wid)
            else:
                self._channel_labels[wid] = wname
                ch = self._channels[wid]
                ch.channel_label = wname
                ch.refresh_workspace_combo()

        # 2. Remove deleted workspace channels (preserve optional external duet channel)
        for cid in list(self._channels.keys()):
            if cid == self._external_channel_id:
                continue
            if cid not in valid_ws_ids:
                ch = self._channels.pop(cid)
                self._channel_labels.pop(cid, None)
                self._channel_status.pop(cid, None)
                idx = self.channel_tabs.indexOf(ch)
                if idx >= 0:
                    self.channel_tabs.removeTab(idx)
                try:
                    ch.cleanup()
                except Exception:
                    pass
                ch.deleteLater()

        if prev_cur is not None and self.channel_tabs.indexOf(prev_cur) >= 0:
            self.channel_tabs.setCurrentWidget(prev_cur)
        self._refresh_tab_titles_and_summary()

    def refresh_workspace_combo(self):
        """兼容 MainWindow 既有回调：自动增删/重命名独立工作区通道并刷新各通道下拉框。"""
        self.sync_workspaces()

    def refresh_browser_group_combo(self):
        for ch in self._channels.values():
            try:
                ch.refresh_browser_group_combo()
            except Exception:
                pass

    def sync_from_config_manager(self):
        for ch in self._channels.values():
            try:
                ch.sync_from_config_manager()
            except Exception:
                pass

    def get_all_channels(self) -> list[HostedModeWidget]:
        return list(self._channels.values())

    def get_channel_for_workspace(self, workspace_id: str) -> Optional[HostedModeWidget]:
        return self._channels.get(str(workspace_id or ""))

    def active_channel(self) -> Optional[HostedModeWidget]:
        w = self.channel_tabs.currentWidget()
        if isinstance(w, HostedModeWidget):
            return w
        return next(iter(self._channels.values()), None)

    def get_other_busy_cids(self, exclude_widget: HostedModeWidget) -> set[str]:
        busy: set[str] = set()
        for ch in self._channels.values():
            if ch is exclude_widget:
                continue
            try:
                busy.update(ch.get_owned_cids())
            except Exception:
                pass
        return busy

    def get_other_busy_channel_names(self, exclude_widget: HostedModeWidget) -> list[str]:
        names: list[str] = []
        for cid, ch in self._channels.items():
            if ch is exclude_widget:
                continue
            is_act, _sum = self._channel_status.get(cid, (False, ""))
            if is_act or ch._busy() or getattr(ch, "flow_wave_active", False):
                names.append(self._channel_labels.get(cid, cid))
        return names

    def on_refresh_points(self):
        ch = self.active_channel()
        if ch is not None:
            ch.on_refresh_points()

    def load_external_batches(self, raw_batches, *, browser_group_name: str = "", source_label: str = "合拍人物生成"):
        """优先投递给当前空闲通道；若全部工作区通道都在忙，自动开启独立「🎭 合拍托管」通道并行运行。"""
        cur = self.active_channel()
        target = None
        if cur is not None and not cur._busy() and not getattr(cur, "flow_wave_active", False):
            target = cur
        else:
            for ch in self._channels.values():
                if not ch._busy() and not getattr(ch, "flow_wave_active", False):
                    target = ch
                    break
        if target is None:
            target = self._channels.get(self._external_channel_id)
            if target is None:
                target = self._create_channel(self._external_channel_id, "合拍托管", bound_workspace_id="")
        self.channel_tabs.setCurrentWidget(target)
        return target.load_external_batches(
            raw_batches,
            browser_group_name=browser_group_name,
            source_label=source_label,
        )

    def stop_all_planner_threads(self):
        for ch in self._channels.values():
            th = getattr(ch, "_planner_thread", None)
            if th is not None:
                try:
                    if th.isRunning():
                        th.requestInterruption()
                        th.wait(3000)
                except Exception:
                    pass

    def cleanup(self):
        self.stop_all_planner_threads()
        for ch in list(self._channels.values()):
            try:
                ch.cleanup()
            except Exception:
                pass

    def __getattr__(self, name: str):
        # 避免初始化阶段递归
        channels = self.__dict__.get("_channels")
        if channels:
            cur = self.active_channel()
            if cur is not None and cur is not self:
                return getattr(cur, name)
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")
