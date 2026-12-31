# -*- coding: utf-8 -*-
"""
全自动生图交接工程包（.fcproj）导出与导入可视化弹窗。

- ExportGptProjectDialog:
  - 体检展示待导出大任务（脚本数 / 资产图 / 关键帧 / 主唱歌曲 / 预估体积 / 返修提醒）
  - 明确提示已自动排除原参考视频（ref_video.mp4）与拆帧临时缓存
  - 多项目支持「合并为 1 个合集包」或「逐个导出为独立 .fcproj」
  - 内置「📚 附带创作图鉴与排除」：默认勾选项目关联图鉴，支持切换显示全部本地图鉴以附带新图鉴，
    支持搜索、一键「仅选关联 / 全选当前 / 全部排除」与逐张取消勾选排除
- ImportGptProjectDialog:
  - 预检包内项目清单与本地同名冲突，支持「自动改名保留两份 / 覆盖更新 / 跳过」
  - 内置「📚 创作图鉴智能查重 + 排除」：自动区分「本地已有·自动复用（不重复创建）」与
    「✨ 新增（可勾选新建或取消排除）」
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QColor, QDesktopServices
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from models.creative_atlas_model import CreativeAtlasModel
from models.gpt_image_model import GptImageModel
from services.gpt_project_package import (
    PACKAGE_EXT,
    collect_export_preview,
    export_gpt_projects_individually,
    export_gpt_projects_package,
    format_bytes,
    import_gpt_projects_package,
    inspect_gpt_project_package,
)
from version import __version__


def _styled_btn(text: str, bg: str, hover: str, *, fg: str = "#FFFFFF") -> QPushButton:
    btn = QPushButton(text)
    btn.setStyleSheet(
        f"QPushButton {{ background-color:{bg}; color:{fg}; font-weight:bold; "
        f"padding:5px 10px; border-radius:4px; font-size:12px; border:none; }}"
        f"QPushButton:hover {{ background-color:{hover}; }}"
        f"QPushButton:disabled {{ background-color:#CBD5E1; color:#64748B; }}"
    )
    return btn


class ExportGptProjectDialog(QDialog):
    """员工 A：在「🎨 全自动生图」中导出 .fcproj 交接工程包。"""

    def __init__(
        self,
        model: GptImageModel,
        project_names: list[str],
        *,
        atlas_model: CreativeAtlasModel | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.model = model
        self.atlas_model = atlas_model
        self.export_result: dict[str, Any] | None = None

        self._initial_project_names = [str(p).strip() for p in (project_names or []) if str(p or "").strip()]
        self._preview: dict[str, Any] = {}
        self._checked_project_names: set[str] = set()
        self._checked_atlas_ids: set[str] = set()
        self._linked_atlas_ids: set[str] = set()
        self._all_atlas_entries: list[dict[str, Any]] = []
        self._updating_atlas_list = False
        self._updating_proj_list = False

        self.setWindowTitle("📤 导出全自动生图交接工程 (.fcproj)")
        self.resize(760, 680)
        self._init_ui()
        self._load_preview(reset_atlas_checks=True)

    def _init_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # 顶部说明条
        banner = QLabel(
            "📦 将「全自动生图」大任务打包为自包含 <b>.fcproj</b> 工程包，发给同事在「全自动生图」导入后即可无缝继续生图或提交视频编排。<br/>"
            "<span style='color:#047857;'>✅ 已自动排除原参考视频（ref_video.mp4）与拆帧临时缓存，显著减小体积、省流量秒传。</span>"
        )
        banner.setWordWrap(True)
        banner.setStyleSheet(
            "background:#F0FDF4; border:1px solid #BBF7D0; border-radius:6px; "
            "padding:8px 10px; font-size:12px; color:#0F172A;"
        )
        root.addWidget(banner)

        # 1. 待导出大任务清单
        proj_box = QGroupBox("📁 待导出大任务")
        proj_box.setStyleSheet("QGroupBox { font-weight:bold; font-size:12px; color:#0F172A; }")
        proj_lay = QVBoxLayout(proj_box)
        proj_lay.setSpacing(6)

        self.lbl_proj_summary = QLabel("正在扫描项目...")
        self.lbl_proj_summary.setStyleSheet("font-size:11px; color:#334155; font-weight:normal;")
        proj_lay.addWidget(self.lbl_proj_summary)

        self.list_projects = QListWidget()
        self.list_projects.setMaximumHeight(165)
        self.list_projects.setStyleSheet("QListWidget::item { padding:4px 6px; border-bottom:1px solid #F1F5F9; }")
        self.list_projects.itemChanged.connect(self._on_project_item_changed)
        proj_lay.addWidget(self.list_projects)

        # 多项目导出方式
        self.mode_row = QWidget()
        mode_lay = QHBoxLayout(self.mode_row)
        mode_lay.setContentsMargins(0, 2, 0, 0)
        mode_lay.setSpacing(14)
        lbl_mode = QLabel("多项目导出方式:")
        lbl_mode.setStyleSheet("font-size:11px; color:#475569; font-weight:bold;")
        mode_lay.addWidget(lbl_mode)
        self.rad_merged = QRadioButton("合并为 1 个合集工程包 (.fcproj)")
        self.rad_split = QRadioButton("每个大任务单独导出为独立 .fcproj（选目录）")
        self.rad_merged.setChecked(True)
        self._mode_group = QButtonGroup(self)
        self._mode_group.addButton(self.rad_merged)
        self._mode_group.addButton(self.rad_split)
        mode_lay.addWidget(self.rad_merged)
        mode_lay.addWidget(self.rad_split)
        mode_lay.addStretch(1)
        proj_lay.addWidget(self.mode_row)
        root.addWidget(proj_box)

        # 2. 创作图鉴附带与排除
        atlas_box = QGroupBox("📚 附带创作图鉴与排除（同事导入时自动查重，已有不重复）")
        atlas_box.setStyleSheet("QGroupBox { font-weight:bold; font-size:12px; color:#0F172A; }")
        atlas_lay = QVBoxLayout(atlas_box)
        atlas_lay.setSpacing(6)

        self.chk_include_atlas = QCheckBox("附带创作图鉴卡到工程包（取消勾选则完全排除全部图鉴）")
        self.chk_include_atlas.setChecked(True)
        self.chk_include_atlas.toggled.connect(self._on_include_atlas_toggled)
        atlas_lay.addWidget(self.chk_include_atlas)

        atlas_toolbar = QHBoxLayout()
        atlas_toolbar.setSpacing(6)
        self.combo_atlas_view = QComboBox()
        self.combo_atlas_view.addItem("仅看本项目关联 (0)", "linked")
        self.combo_atlas_view.addItem("显示全部本地图鉴 (0)", "all")
        self.combo_atlas_view.currentIndexChanged.connect(lambda _idx: self._render_atlas_list())
        atlas_toolbar.addWidget(self.combo_atlas_view)

        self.edt_atlas_search = QLineEdit()
        self.edt_atlas_search.setPlaceholderText("搜索图鉴标题 / #别名 / 标签...")
        self.edt_atlas_search.textChanged.connect(lambda _t: self._render_atlas_list())
        atlas_toolbar.addWidget(self.edt_atlas_search, 1)

        self.btn_atlas_only_linked = _styled_btn("✅ 仅选关联", "#0284C7", "#0369A1")
        self.btn_atlas_only_linked.clicked.connect(self._on_atlas_select_only_linked)
        atlas_toolbar.addWidget(self.btn_atlas_only_linked)

        self.btn_atlas_select_all = _styled_btn("☑️ 全选当前", "#475569", "#334155")
        self.btn_atlas_select_all.clicked.connect(self._on_atlas_select_all_visible)
        atlas_toolbar.addWidget(self.btn_atlas_select_all)

        self.btn_atlas_exclude_all = _styled_btn("🚫 全部排除", "#DC2626", "#B91C1C")
        self.btn_atlas_exclude_all.clicked.connect(self._on_atlas_exclude_all)
        atlas_toolbar.addWidget(self.btn_atlas_exclude_all)
        atlas_lay.addLayout(atlas_toolbar)

        self.lbl_atlas_hint = QLabel("")
        self.lbl_atlas_hint.setWordWrap(True)
        self.lbl_atlas_hint.setStyleSheet("font-size:11px; color:#64748B; font-weight:normal;")
        atlas_lay.addWidget(self.lbl_atlas_hint)

        self.list_atlas = QListWidget()
        self.list_atlas.setMinimumHeight(180)
        self.list_atlas.setStyleSheet("QListWidget::item { padding:4px 6px; border-bottom:1px solid #F1F5F9; }")
        self.list_atlas.itemChanged.connect(self._on_atlas_item_changed)
        atlas_lay.addWidget(self.list_atlas, 1)

        self.lbl_atlas_status = QLabel("")
        self.lbl_atlas_status.setStyleSheet("font-size:11px; color:#0F172A; font-weight:bold;")
        atlas_lay.addWidget(self.lbl_atlas_status)
        root.addWidget(atlas_box, 1)

        # 3. 高级选项
        opt_row = QHBoxLayout()
        opt_row.setSpacing(14)
        self.chk_include_rework = QCheckBox("额外包含历史「返修/」废图（默认不勾选以减小体积）")
        self.chk_include_rework.setChecked(False)
        self.chk_include_rework.toggled.connect(lambda _c: self._load_preview(reset_atlas_checks=False))
        opt_row.addWidget(self.chk_include_rework)

        self.chk_mark_exported = QCheckBox("导出后标记「📤 已导出」")
        self.chk_mark_exported.setChecked(True)
        opt_row.addWidget(self.chk_mark_exported)
        opt_row.addStretch(1)
        root.addLayout(opt_row)

        # 底部按钮
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_cancel = _styled_btn("取消", "#64748B", "#475569")
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)
        self.btn_export = _styled_btn("📤 选择保存位置并导出", "#0284C7", "#0369A1")
        self.btn_export.clicked.connect(self._on_do_export)
        btn_row.addWidget(self.btn_export)
        root.addLayout(btn_row)

    def _load_preview(self, *, reset_atlas_checks: bool) -> None:
        self._preview = collect_export_preview(
            self.model,
            self._initial_project_names,
            atlas_model=self.atlas_model,
            include_rework_archive=self.chk_include_rework.isChecked(),
        )
        projects = list(self._preview.get("projects") or [])
        if not self._checked_project_names:
            self._checked_project_names = {p["project_name"] for p in projects}

        self._updating_proj_list = True
        try:
            self.list_projects.clear()
            for p in projects:
                pn = p["project_name"]
                warn_s = f"  ⚠️ {'；'.join(p['warnings'])}" if p.get("warnings") else ""
                song_s = " · 🎵含主唱歌曲" if p.get("has_song") else ""
                text = (
                    f"{pn}\n"
                    f"   剧本文件 {p['script_files']} · 资产图 {p['assets_images']} · "
                    f"关键帧 {p['keyframes_images']} · 任务 {p['tasks_done']}/{p['tasks_total']}"
                    f"{song_s} · 预估 {format_bytes(p['estimated_bytes'])}{warn_s}"
                )
                it = QListWidgetItem(text)
                it.setData(Qt.ItemDataRole.UserRole, pn)
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Checked if pn in self._checked_project_names else Qt.CheckState.Unchecked)
                if p.get("warnings"):
                    it.setForeground(QColor("#B45309"))
                self.list_projects.addItem(it)
        finally:
            self._updating_proj_list = False

        self.mode_row.setVisible(len(projects) >= 2)
        self._all_atlas_entries = list(self._preview.get("atlas_cards") or [])
        self._linked_atlas_ids = set(self._preview.get("linked_atlas_ids") or [])

        atlas_cfg = bool(self._preview.get("atlas_configured"))
        if not atlas_cfg:
            self.chk_include_atlas.setChecked(False)
            self.chk_include_atlas.setEnabled(False)
            self.lbl_atlas_hint.setText("ℹ️ 当前尚未在「统一设置」配置创作图鉴目录，本次导出将不包含图鉴卡。")
            self._checked_atlas_ids.clear()
        else:
            self.chk_include_atlas.setEnabled(True)
            if reset_atlas_checks:
                self._checked_atlas_ids = set(self._linked_atlas_ids)
                if self._linked_atlas_ids:
                    self.combo_atlas_view.setCurrentIndex(0)
                else:
                    self.combo_atlas_view.setCurrentIndex(1)
            self.lbl_atlas_hint.setText(
                "默认勾选所选项目已关联的图鉴；如想顺便分享新增的本地图鉴，切换「显示全部本地图鉴」勾选即可。取消勾选的图鉴将被彻底排除。"
            )

        self.combo_atlas_view.setItemText(0, f"仅看本项目关联 ({len(self._linked_atlas_ids)})")
        self.combo_atlas_view.setItemText(1, f"显示全部本地图鉴 ({len(self._all_atlas_entries)})")
        self._update_project_summary()
        self._on_include_atlas_toggled(self.chk_include_atlas.isChecked())

    def _on_project_item_changed(self, item: QListWidgetItem) -> None:
        if self._updating_proj_list:
            return
        pn = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not pn:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_project_names.add(pn)
        else:
            self._checked_project_names.discard(pn)
        self._update_project_summary()

    def _update_project_summary(self) -> None:
        projects = list(self._preview.get("projects") or [])
        sel = [p for p in projects if p["project_name"] in self._checked_project_names]
        est_proj = sum(int(p.get("estimated_bytes") or 0) for p in sel)
        est_atlas = (
            sum(
                int(c.get("size_bytes") or 0)
                for c in self._all_atlas_entries
                if c["id"] in self._checked_atlas_ids
            )
            if self.chk_include_atlas.isChecked()
            else 0
        )
        self.lbl_proj_summary.setText(
            f"已选 {len(sel)}/{len(projects)} 个大任务 · 项目预估 {format_bytes(est_proj)}"
            + (f" + 图鉴 {format_bytes(est_atlas)}" if est_atlas > 0 else "")
            + f" · 合计约 {format_bytes(est_proj + est_atlas)}"
        )
        self.btn_export.setEnabled(bool(sel))

    def _on_include_atlas_toggled(self, checked: bool) -> None:
        enabled = bool(checked) and bool(self._preview.get("atlas_configured"))
        self.combo_atlas_view.setEnabled(enabled)
        self.edt_atlas_search.setEnabled(enabled)
        self.btn_atlas_only_linked.setEnabled(enabled)
        self.btn_atlas_select_all.setEnabled(enabled)
        self.btn_atlas_exclude_all.setEnabled(enabled)
        self.list_atlas.setEnabled(enabled)
        self._render_atlas_list()
        self._update_project_summary()

    def _visible_atlas_entries(self) -> list[dict[str, Any]]:
        view_mode = str(self.combo_atlas_view.currentData() or "linked")
        q = self.edt_atlas_search.text().strip().lower()
        rows: list[dict[str, Any]] = []
        for c in self._all_atlas_entries:
            if view_mode == "linked" and not c.get("linked"):
                continue
            if q:
                hay = " ".join([
                    str(c.get("title") or ""),
                    str(c.get("cli_alias") or ""),
                    str(c.get("category_name") or ""),
                    str(c.get("summary") or ""),
                    " ".join(str(t) for t in (c.get("tags") or [])),
                ]).lower()
                if q not in hay:
                    continue
            rows.append(c)
        return rows

    def _render_atlas_list(self) -> None:
        self._updating_atlas_list = True
        try:
            self.list_atlas.clear()
            rows = self._visible_atlas_entries()
            if not rows:
                hint = "暂无匹配图鉴卡"
                if self.combo_atlas_view.currentData() == "linked" and not self._linked_atlas_ids:
                    hint = "所选项目暂无关联图鉴（可切换到「显示全部本地图鉴」手动勾选新增图鉴）"
                empty_it = QListWidgetItem(hint)
                empty_it.setFlags(Qt.ItemFlag.NoItemFlags)
                empty_it.setForeground(QColor("#94A3B8"))
                self.list_atlas.addItem(empty_it)
            else:
                for c in rows:
                    cid = c["id"]
                    alias_s = f" (#{c['cli_alias']})" if c.get("cli_alias") else ""
                    link_tag = "[项目关联] " if c.get("linked") else ""
                    sz_s = format_bytes(c.get("size_bytes") or 0)
                    label = (
                        f"{link_tag}{c['category_icon']} [{c['category_name']}] {c['title']}{alias_s}"
                        f"  ·  附件 {c['media_count']} · {sz_s}"
                    )
                    it = QListWidgetItem(label)
                    it.setData(Qt.ItemDataRole.UserRole, cid)
                    it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    it.setCheckState(
                        Qt.CheckState.Checked
                        if (self.chk_include_atlas.isChecked() and cid in self._checked_atlas_ids)
                        else Qt.CheckState.Unchecked
                    )
                    if c.get("linked"):
                        it.setForeground(QColor("#1D4ED8"))
                    self.list_atlas.addItem(it)
        finally:
            self._updating_atlas_list = False
        self._update_atlas_status()

    def _on_atlas_item_changed(self, item: QListWidgetItem) -> None:
        if self._updating_atlas_list:
            return
        cid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not cid:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_atlas_ids.add(cid)
        else:
            self._checked_atlas_ids.discard(cid)
        self._update_atlas_status()
        self._update_project_summary()

    def _on_atlas_select_only_linked(self) -> None:
        self._checked_atlas_ids = set(self._linked_atlas_ids)
        self._render_atlas_list()
        self._update_project_summary()

    def _on_atlas_select_all_visible(self) -> None:
        for c in self._visible_atlas_entries():
            self._checked_atlas_ids.add(c["id"])
        self._render_atlas_list()
        self._update_project_summary()

    def _on_atlas_exclude_all(self) -> None:
        self._checked_atlas_ids.clear()
        self._render_atlas_list()
        self._update_project_summary()

    def _update_atlas_status(self) -> None:
        if not self._preview.get("atlas_configured"):
            self.lbl_atlas_status.setText("未配置本地图鉴库（跳过图鉴导出）")
            return
        if not self.chk_include_atlas.isChecked():
            self.lbl_atlas_status.setText(
                f"🚫 已关闭附带图鉴：将排除全部 {len(self._linked_atlas_ids)} 张关联图鉴"
            )
            return
        excluded_linked = len(self._linked_atlas_ids - self._checked_atlas_ids)
        extra_non_linked = len(self._checked_atlas_ids - self._linked_atlas_ids)
        extra_s = f"（含手动追加 {extra_non_linked} 张）" if extra_non_linked > 0 else ""
        self.lbl_atlas_status.setText(
            f"已选导出 {len(self._checked_atlas_ids)} 张图鉴{extra_s} · 已排除关联图鉴 {excluded_linked} 张"
        )

    def _on_do_export(self) -> None:
        selected_projects = [
            p["project_name"]
            for p in (self._preview.get("projects") or [])
            if p["project_name"] in self._checked_project_names
        ]
        if not selected_projects:
            QMessageBox.information(self, "提示", "请至少勾选 1 个大任务。")
            return

        include_atlas = self.chk_include_atlas.isChecked() and bool(self._preview.get("atlas_configured"))
        selected_atlas_ids = sorted(self._checked_atlas_ids) if include_atlas else []
        excluded_atlas_ids = sorted(
            {c["id"] for c in self._all_atlas_entries if c["id"] not in self._checked_atlas_ids}
        ) if include_atlas else sorted(self._linked_atlas_ids)

        is_split = (len(selected_projects) >= 2 and self.rad_split.isChecked())
        default_base = str(Path(self.model.projects_root_dir or Path.home()))

        try:
            if is_split:
                dest_dir = QFileDialog.getExistingDirectory(self, "选择独立工程包导出目录", default_base)
                if not dest_dir:
                    return
                extra_atlas = sorted(self._checked_atlas_ids - self._linked_atlas_ids) if include_atlas else []
                res = export_gpt_projects_individually(
                    self.model,
                    selected_projects,
                    dest_dir,
                    atlas_model=self.atlas_model if include_atlas else None,
                    extra_atlas_card_ids=extra_atlas,
                    excluded_atlas_card_ids=excluded_atlas_ids,
                    include_atlas=include_atlas,
                    include_rework_archive=self.chk_include_rework.isChecked(),
                    mark_exported=self.chk_mark_exported.isChecked(),
                    app_version=__version__,
                )
                self.export_result = res
                msg = (
                    f"已分别导出 {len(res['projects_exported'])} 个独立工程包到：\n{res['dest_dir']}\n\n"
                    f"总大小：{format_bytes(res['size_bytes'])}\n"
                    f"已自动排除原参考视频 (ref_video.mp4) 与拆帧缓存。"
                )
                open_dir = res["dest_dir"]
            else:
                default_name = (
                    f"{selected_projects[0]}{PACKAGE_EXT}"
                    if len(selected_projects) == 1
                    else f"FlowCue生图合集_{len(selected_projects)}个项目{PACKAGE_EXT}"
                )
                save_path, _ = QFileDialog.getSaveFileName(
                    self,
                    "保存 FlowCue 交接工程包",
                    str(Path(default_base) / default_name),
                    f"FlowCue 工程包 (*{PACKAGE_EXT});;所有文件 (*.*)",
                )
                if not save_path:
                    return
                res = export_gpt_projects_package(
                    self.model,
                    selected_projects,
                    save_path,
                    atlas_model=self.atlas_model if include_atlas else None,
                    include_atlas_card_ids=selected_atlas_ids,
                    excluded_atlas_card_ids=excluded_atlas_ids,
                    include_rework_archive=self.chk_include_rework.isChecked(),
                    mark_exported=self.chk_mark_exported.isChecked(),
                    app_version=__version__,
                )
                self.export_result = res
                msg = (
                    f"导出成功！\n\n"
                    f"文件：{res['package_path']}\n"
                    f"大小：{format_bytes(res['size_bytes'])}（共 {res['file_count']} 个文件）\n"
                    f"项目：{len(res['projects_exported'])} 个\n"
                    f"图鉴：附带 {len(res['atlas_exported'])} 张 / 排除 {len(res['atlas_excluded'])} 张\n"
                    f"（已自动排除原参考视频 ref_video.mp4 与拆帧缓存）"
                )
                open_dir = str(Path(res["package_path"]).parent)

            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Information)
            box.setWindowTitle("导出完成")
            box.setText(msg)
            btn_open = box.addButton("📂 打开所在文件夹", QMessageBox.ButtonRole.ActionRole)
            box.addButton("确定", QMessageBox.ButtonRole.AcceptRole)
            box.exec()
            if box.clickedButton() == btn_open and open_dir:
                QDesktopServices.openUrl(QUrl.fromLocalFile(open_dir))
            self.accept()
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", str(exc))


class ImportGptProjectDialog(QDialog):
    """员工 B：在「🎨 全自动生图」中导入 .fcproj 交接工程包（含图鉴四级查重与排除）。"""

    def __init__(
        self,
        package_path: str | Path,
        model: GptImageModel,
        *,
        atlas_model: CreativeAtlasModel | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.package_path = str(package_path)
        self.model = model
        self.atlas_model = atlas_model
        self.import_result: dict[str, Any] | None = None
        self._info: dict[str, Any] = {}
        self._checked_projects: set[str] = set()
        self._checked_new_atlas: set[str] = set()
        self._updating_lists = False

        self.setWindowTitle("📥 导入全自动生图交接工程 (.fcproj)")
        self.resize(760, 660)

        self._info = inspect_gpt_project_package(
            self.package_path,
            self.model,
            atlas_model=self.atlas_model,
        )
        self._checked_projects = {p["project_name"] for p in (self._info.get("projects") or [])}
        self._checked_new_atlas = {
            c["id"]
            for c in (self._info.get("atlas_cards") or [])
            if c.get("status") == "new"
        }
        self._init_ui()

    def _init_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        pkg_name = Path(self.package_path).name
        exp_at = self._info.get("exported_at") or "未知"
        fsize = format_bytes(self._info.get("file_size_bytes") or 0)
        proj_cnt = len(self._info.get("projects") or [])
        top_lbl = QLabel(
            f"📦 <b>{pkg_name}</b> &nbsp;|&nbsp; 大小：{fsize} &nbsp;|&nbsp; "
            f"导出时间：{exp_at} &nbsp;|&nbsp; 包含 <b>{proj_cnt}</b> 个大任务<br/>"
            f"<span style='color:#0369A1;'>导入时会自动将全部图片、歌曲与任务单路径重定位到本机目录，之后可直接在本机继续生图或点击「AI编排视频」。</span>"
        )
        top_lbl.setWordWrap(True)
        top_lbl.setStyleSheet(
            "background:#F0F9FF; border:1px solid #BAE6FD; border-radius:6px; "
            "padding:8px 10px; font-size:12px; color:#0F172A;"
        )
        root.addWidget(top_lbl)

        # 1. 待导入大任务
        proj_box = QGroupBox("📁 待导入大任务")
        proj_box.setStyleSheet("QGroupBox { font-weight:bold; font-size:12px; color:#0F172A; }")
        proj_lay = QVBoxLayout(proj_box)
        proj_lay.setSpacing(6)

        proj_bar = QHBoxLayout()
        btn_p_all = _styled_btn("☑️ 全选", "#475569", "#334155")
        btn_p_all.clicked.connect(lambda: self._set_all_projects_checked(True))
        proj_bar.addWidget(btn_p_all)
        btn_p_none = _styled_btn("☐ 全不选", "#94A3B8", "#64748B")
        btn_p_none.clicked.connect(lambda: self._set_all_projects_checked(False))
        proj_bar.addWidget(btn_p_none)
        proj_bar.addStretch(1)
        proj_bar.addWidget(QLabel("同名项目处理:"))
        self.combo_conflict = QComboBox()
        self.combo_conflict.addItem("自动改名保留两份（推荐，绝不覆盖本地）", "rename")
        self.combo_conflict.addItem("覆盖更新同名项目（更新图文与任务单）", "overwrite")
        self.combo_conflict.addItem("跳过本地已有同名项目", "skip")
        proj_bar.addWidget(self.combo_conflict)
        proj_lay.addLayout(proj_bar)

        self.list_projects = QListWidget()
        self.list_projects.setMaximumHeight(175)
        self.list_projects.setStyleSheet("QListWidget::item { padding:4px 6px; border-bottom:1px solid #F1F5F9; }")
        self.list_projects.itemChanged.connect(self._on_project_changed)
        proj_lay.addWidget(self.list_projects)
        root.addWidget(proj_box)

        # 2. 图鉴智能查重与排除
        atlas_box = QGroupBox("📚 工程包附带创作图鉴（自动查重 + 排除）")
        atlas_box.setStyleSheet("QGroupBox { font-weight:bold; font-size:12px; color:#0F172A; }")
        atlas_lay = QVBoxLayout(atlas_box)
        atlas_lay.setSpacing(6)

        cards = list(self._info.get("atlas_cards") or [])
        atlas_cfg = bool(self._info.get("atlas_configured"))
        self.chk_import_atlas = QCheckBox("启用导入包内新增图鉴（取消勾选则完全跳过新建图鉴）")
        self.chk_import_atlas.setChecked(atlas_cfg and bool(cards))
        self.chk_import_atlas.toggled.connect(self._refresh_atlas_controls)

        self.list_atlas = QListWidget()
        self.list_atlas.setMinimumHeight(180)
        self.list_atlas.setStyleSheet("QListWidget::item { padding:4px 6px; border-bottom:1px solid #F1F5F9; }")
        self.list_atlas.itemChanged.connect(self._on_atlas_changed)

        if not cards:
            lbl_empty = QLabel("ℹ️ 此工程包未附带任何创作图鉴卡。")
            lbl_empty.setStyleSheet("font-size:12px; color:#64748B; font-weight:normal; padding:8px 2px;")
            atlas_lay.addWidget(lbl_empty)
            self.chk_import_atlas.setVisible(False)
            self.list_atlas.setVisible(False)
            self.btn_new_all = None
            self.btn_new_none = None
            self.lbl_atlas_summary = None
        else:
            if not atlas_cfg:
                warn_lbl = QLabel(
                    "⚠️ 本机尚未在「⚙️ 统一设置 → 目录路径」配置创作图鉴存储目录，本次将自动跳过图鉴导入（不影响图文项目导入）。"
                )
                warn_lbl.setWordWrap(True)
                warn_lbl.setStyleSheet(
                    "background:#FFFBEB; border:1px solid #FDE68A; border-radius:4px; "
                    "padding:6px 8px; font-size:11px; color:#92400E; font-weight:normal;"
                )
                atlas_lay.addWidget(warn_lbl)
                self.chk_import_atlas.setEnabled(False)

            new_cnt = int(self._info.get("atlas_new_count") or 0)
            old_cnt = int(self._info.get("atlas_existing_count") or 0)
            self.lbl_atlas_summary = QLabel(
                f"共 {len(cards)} 张：✨ 新增 <b>{new_cnt}</b> 张（可勾选新建或取消排除） · "
                f"🟢 本地已有 <b>{old_cnt}</b> 张（自动复用，绝不重复创建）"
            )
            self.lbl_atlas_summary.setStyleSheet("font-size:12px; color:#0F172A; font-weight:normal;")
            atlas_lay.addWidget(self.lbl_atlas_summary)

            a_bar = QHBoxLayout()
            a_bar.addWidget(self.chk_import_atlas, 1)
            self.btn_new_all = _styled_btn("✅ 全选新增", "#059669", "#047857")
            self.btn_new_all.clicked.connect(lambda: self._set_all_new_atlas_checked(True))
            a_bar.addWidget(self.btn_new_all)
            self.btn_new_none = _styled_btn("🚫 全部排除新增", "#DC2626", "#B91C1C")
            self.btn_new_none.clicked.connect(lambda: self._set_all_new_atlas_checked(False))
            a_bar.addWidget(self.btn_new_none)
            atlas_lay.addLayout(a_bar)
            atlas_lay.addWidget(self.list_atlas, 1)

        root.addWidget(atlas_box, 1)

        # 底部按钮
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_cancel = _styled_btn("取消", "#64748B", "#475569")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)
        self.btn_import = _styled_btn("📥 开始导入", "#0D9488", "#0F766E")
        self.btn_import.clicked.connect(self._on_do_import)
        btn_row.addWidget(self.btn_import)
        root.addLayout(btn_row)

        self._render_projects()
        self._render_atlas()
        self._refresh_atlas_controls()

    def _render_projects(self) -> None:
        self._updating_lists = True
        try:
            self.list_projects.clear()
            for p in (self._info.get("projects") or []):
                pn = p["project_name"]
                song_s = " · 🎵含主唱歌曲" if p.get("has_song") else ""
                conflict_s = "  ⚠️ 本地已有同名项目" if p.get("exists_locally") else ""
                it = QListWidgetItem(
                    f"{pn}{conflict_s}\n"
                    f"   剧本文件 {p['script_files']} · 资产图 {p['assets_images']} · "
                    f"关键帧 {p['keyframes_images']} · 任务 {p['tasks_total']}{song_s}"
                )
                it.setData(Qt.ItemDataRole.UserRole, pn)
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Checked if pn in self._checked_projects else Qt.CheckState.Unchecked)
                if p.get("exists_locally"):
                    it.setForeground(QColor("#B45309"))
                self.list_projects.addItem(it)
        finally:
            self._updating_lists = False
        self.btn_import.setEnabled(bool(self._checked_projects))

    def _render_atlas(self) -> None:
        if not (self._info.get("atlas_cards") or []):
            return
        self._updating_lists = True
        try:
            self.list_atlas.clear()
            for c in (self._info.get("atlas_cards") or []):
                cid = c["id"]
                alias_s = f" (#{c['cli_alias']})" if c.get("cli_alias") else ""
                if c.get("status") == "exists_local":
                    txt = (
                        f"🟢 [本地已有·自动复用] {c['category_icon']} [{c['category_name']}] {c['title']}{alias_s}"
                        f"  →  匹配本地「{c['matched_local_title']}」（{c['match_reason_label']}）"
                    )
                    it = QListWidgetItem(txt)
                    it.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    it.setForeground(QColor("#047857"))
                    it.setBackground(QColor("#F0FDF4"))
                else:
                    txt = (
                        f"✨ [新增] {c['category_icon']} [{c['category_name']}] {c['title']}{alias_s}"
                        f"  ·  附件 {c['media_count']}（取消勾选即排除）"
                    )
                    it = QListWidgetItem(txt)
                    it.setData(Qt.ItemDataRole.UserRole, cid)
                    it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    it.setCheckState(
                        Qt.CheckState.Checked
                        if (self.chk_import_atlas.isChecked() and cid in self._checked_new_atlas)
                        else Qt.CheckState.Unchecked
                    )
                    it.setForeground(QColor("#1D4ED8"))
                self.list_atlas.addItem(it)
        finally:
            self._updating_lists = False

    def _refresh_atlas_controls(self) -> None:
        en = bool(self._info.get("atlas_configured")) and self.chk_import_atlas.isChecked()
        if self.btn_new_all is not None:
            self.btn_new_all.setEnabled(en)
        if self.btn_new_none is not None:
            self.btn_new_none.setEnabled(en)
        if self._info.get("atlas_cards"):
            self.list_atlas.setEnabled(bool(self._info.get("atlas_configured")))
            self._render_atlas()

    def _on_project_changed(self, item: QListWidgetItem) -> None:
        if self._updating_lists:
            return
        pn = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not pn:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_projects.add(pn)
        else:
            self._checked_projects.discard(pn)
        self.btn_import.setEnabled(bool(self._checked_projects))

    def _on_atlas_changed(self, item: QListWidgetItem) -> None:
        if self._updating_lists:
            return
        cid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not cid:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_new_atlas.add(cid)
        else:
            self._checked_new_atlas.discard(cid)

    def _set_all_projects_checked(self, checked: bool) -> None:
        if checked:
            self._checked_projects = {p["project_name"] for p in (self._info.get("projects") or [])}
        else:
            self._checked_projects.clear()
        self._render_projects()

    def _set_all_new_atlas_checked(self, checked: bool) -> None:
        if checked:
            self._checked_new_atlas = {
                c["id"]
                for c in (self._info.get("atlas_cards") or [])
                if c.get("status") == "new"
            }
        else:
            self._checked_new_atlas.clear()
        self._render_atlas()

    def _on_do_import(self) -> None:
        if not self._checked_projects:
            QMessageBox.information(self, "提示", "请至少勾选 1 个要导入的大任务。")
            return
        selected = [
            p["project_name"]
            for p in (self._info.get("projects") or [])
            if p["project_name"] in self._checked_projects
        ]
        policy = str(self.combo_conflict.currentData() or "rename")
        new_atlas_all = {
            c["id"]
            for c in (self._info.get("atlas_cards") or [])
            if c.get("status") == "new"
        }
        import_atlas_enabled = bool(self._info.get("atlas_configured")) and self.chk_import_atlas.isChecked()
        excluded_atlas = sorted(new_atlas_all - self._checked_new_atlas) if import_atlas_enabled else sorted(new_atlas_all)
        allowed_new_atlas = sorted(self._checked_new_atlas) if import_atlas_enabled else []

        try:
            res = import_gpt_projects_package(
                self.package_path,
                self.model,
                selected_project_names=selected,
                conflict_policy=policy,
                atlas_model=self.atlas_model,
                import_new_atlas_card_ids=allowed_new_atlas,
                excluded_atlas_card_ids=excluded_atlas,
                import_atlas_enabled=import_atlas_enabled,
            )
            self.import_result = res
            self.accept()
        except Exception as exc:
            QMessageBox.critical(self, "导入失败", str(exc))
