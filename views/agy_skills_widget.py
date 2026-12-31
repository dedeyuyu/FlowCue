# -*- coding: utf-8 -*-
"""
Reusable UI component for configuring Antigravity skills per FlowCue AI workflow stage.
Embedded in both AgyConfigDialog (Tab 2: 🧩 环节技能配置) and UnifiedSettingsDialog (Tab 5: 🧩 AI 技能).
"""
from __future__ import annotations

import os
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from models.agy_config import (
    STAGE_ORDER,
    canonicalize_external_skill_path,
    discover_available_skills,
    get_default_skills_dir,
    get_default_stage_skills,
    import_skill_into_skills_dir,
    normalize_agy_config,
    resolve_skills_dir,
)
from services.agy_stage_prompts import STAGE_META


class AgySkillsConfigWidget(QWidget):
    """Per-stage Antigravity skill picker with live directory scanning, external skill linking, and import."""

    config_modified = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._skills_dir: str = ""
        self._extra_skill_paths: list[str] = []
        self._stage_skills: dict[str, list[str]] = get_default_stage_skills()
        self._discovered_skills: list[dict] = []
        self._current_stage: str = STAGE_ORDER[0]
        self._suppress_item_changed: bool = False
        self._init_ui()

    @staticmethod
    def _mk_btn(text: str, bg: str = "#475569", hover: str = "#334155") -> QPushButton:
        b = QPushButton(text)
        b.setStyleSheet(
            f"QPushButton {{ background-color: {bg}; color: white; font-weight: bold; "
            f"padding: 4px 10px; border-radius: 5px; font-size: 12px; border: none; }}"
            f"QPushButton:hover {{ background-color: {hover}; }}"
            f"QPushButton:disabled {{ background-color: #CBD5E1; color: #64748B; }}"
        )
        return b

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        # ── Row 1: Antigravity skills directory + Scan / Add actions
        top_row = QHBoxLayout()
        top_row.setSpacing(6)

        lbl_dir = QLabel("技能库目录:")
        lbl_dir.setStyleSheet("font-weight: bold; font-size: 12px;")
        top_row.addWidget(lbl_dir)

        self.txt_skills_dir = QLineEdit()
        self.txt_skills_dir.setPlaceholderText(f"留空自动使用默认目录 ({get_default_skills_dir()})")
        self.txt_skills_dir.editingFinished.connect(self._on_skills_dir_edited)
        top_row.addWidget(self.txt_skills_dir, 1)

        self.btn_browse_dir = self._mk_btn("📁 浏览", "#64748B", "#475569")
        self.btn_browse_dir.setToolTip("选择自定义的 Antigravity 技能根目录（其子文件夹下应包含 SKILL.md）")
        self.btn_browse_dir.clicked.connect(self._browse_skills_dir)
        top_row.addWidget(self.btn_browse_dir)

        self.btn_open_dir = self._mk_btn("📂 打开", "#475569", "#334155")
        self.btn_open_dir.setToolTip("在资源管理器中打开当前技能库目录，便于查看或编辑 SKILL.md")
        self.btn_open_dir.clicked.connect(self._open_skills_dir)
        top_row.addWidget(self.btn_open_dir)

        self.btn_rescan = self._mk_btn("🔄 刷新扫描", "#0284C7", "#0369A1")
        self.btn_rescan.setToolTip("重新扫描技能目录与已关联外部技能；在 Antigravity 中新增/修改技能后点此立即识别")
        self.btn_rescan.clicked.connect(self.refresh_skills)
        top_row.addWidget(self.btn_rescan)

        self.btn_add_skill = self._mk_btn("➕ 加载技能 ▾", "#059669", "#047857")
        self.btn_add_skill.setToolTip("关联外部技能路径（实时引用）或直接导入到 Antigravity 技能库")
        add_menu = QMenu(self)
        act_link_dir = add_menu.addAction("📁 关联外部技能文件夹（路径引用，修改自动同步）")
        act_link_dir.triggered.connect(self._link_external_skill_folder)
        act_link_md = add_menu.addAction("📄 关联单个 .md 技能文件（路径引用，修改自动同步）")
        act_link_md.triggered.connect(self._link_external_skill_file)
        add_menu.addSeparator()
        act_imp_dir = add_menu.addAction("📥 导入技能文件夹到 Antigravity 技能库（推荐）")
        act_imp_dir.triggered.connect(self._import_skill_folder)
        act_imp_md = add_menu.addAction("📥 导入单个 .md 文件到 Antigravity 技能库")
        act_imp_md.triggered.connect(self._import_skill_file)
        self.btn_add_skill.setMenu(add_menu)
        top_row.addWidget(self.btn_add_skill)

        root.addLayout(top_row)

        # ── Info banner
        self.lbl_info_banner = QLabel(
            "💡 FlowCue 直接引用 Antigravity 技能真实路径：在 Antigravity 中优化/修改技能后自动生效，无需重复导入；"
            "新增技能后点「🔄 刷新扫描」或「➕ 加载技能」并在下方按环节勾选即可。"
        )
        self.lbl_info_banner.setWordWrap(True)
        self.lbl_info_banner.setStyleSheet(
            "padding: 6px 10px; border-radius: 6px; background: #EFF6FF; "
            "border: 1px solid #BFDBFE; color: #1E40AF; font-size: 11px;"
        )
        root.addWidget(self.lbl_info_banner)

        # ── Main split: Left = Stages, Right = Skills checklist for selected stage
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # Left pane: Stages
        left_pane = QWidget()
        left_v = QVBoxLayout(left_pane)
        left_v.setContentsMargins(0, 0, 4, 0)
        left_v.setSpacing(6)

        lbl_stages = QLabel("📌 选择 AI 执行环节")
        lbl_stages.setStyleSheet("font-weight: bold; font-size: 12px;")
        left_v.addWidget(lbl_stages)

        self.list_stages = QListWidget()
        self.list_stages.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list_stages.setMinimumWidth(215)
        self.list_stages.setMaximumWidth(270)
        self.list_stages.setStyleSheet(
            "QListWidget { border: 1px solid #CBD5E1; border-radius: 6px; padding: 3px; font-size: 12px; }"
            "QListWidget::item { padding: 7px 6px; border-radius: 4px; }"
            "QListWidget::item:selected { background: #DBEAFE; color: #1E3A8A; font-weight: bold; }"
        )
        self.list_stages.currentRowChanged.connect(self._on_stage_selected)
        left_v.addWidget(self.list_stages, 1)
        splitter.addWidget(left_pane)

        # Right pane: Skills for current stage
        right_pane = QWidget()
        right_v = QVBoxLayout(right_pane)
        right_v.setContentsMargins(4, 0, 0, 0)
        right_v.setSpacing(6)

        # Right Header
        r_hdr = QHBoxLayout()
        r_hdr.setSpacing(5)
        self.lbl_stage_title = QLabel("当前环节技能")
        self.lbl_stage_title.setStyleSheet("font-weight: bold; font-size: 12px; color: #0F172A;")
        r_hdr.addWidget(self.lbl_stage_title, 1)

        self.btn_move_up = self._mk_btn("⬆️ 上移", "#64748B", "#475569")
        self.btn_move_up.setToolTip("提高所选已启用技能的阅读优先级")
        self.btn_move_up.clicked.connect(lambda: self._move_selected_skill(-1))
        r_hdr.addWidget(self.btn_move_up)

        self.btn_move_down = self._mk_btn("⬇️ 下移", "#64748B", "#475569")
        self.btn_move_down.setToolTip("降低所选已启用技能的阅读优先级")
        self.btn_move_down.clicked.connect(lambda: self._move_selected_skill(1))
        r_hdr.addWidget(self.btn_move_down)

        self.btn_reset_stage = self._mk_btn("↩ 本环节默认", "#D97706", "#B45309")
        self.btn_reset_stage.setToolTip("将当前环节恢复为 FlowCue 默认技能绑定")
        self.btn_reset_stage.clicked.connect(self._reset_current_stage_default)
        r_hdr.addWidget(self.btn_reset_stage)

        self.btn_reset_all = self._mk_btn("🔄 全部默认", "#64748B", "#475569")
        self.btn_reset_all.setToolTip(f"将全部 {len(STAGE_ORDER)} 个环节恢复为默认技能绑定")
        self.btn_reset_all.clicked.connect(self._reset_all_stages_default)
        r_hdr.addWidget(self.btn_reset_all)
        right_v.addLayout(r_hdr)

        # Search + Item quick actions
        r_search = QHBoxLayout()
        r_search.setSpacing(6)
        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("🔍 筛选技能名称、文件夹或说明...")
        self.txt_search.textChanged.connect(lambda _: self._rebuild_skills_list())
        r_search.addWidget(self.txt_search, 1)

        self.btn_open_skill_md = self._mk_btn("📄 打开技能", "#4F46E5", "#4338CA")
        self.btn_open_skill_md.setToolTip("用系统默认编辑器打开当前选中技能的 SKILL.md 文件")
        self.btn_open_skill_md.clicked.connect(self._open_selected_skill_file)
        r_search.addWidget(self.btn_open_skill_md)

        self.btn_remove_external = self._mk_btn("🗑️ 移除外部", "#DC2626", "#B91C1C")
        self.btn_remove_external.setToolTip("仅从 FlowCue 移除该外部路径引用（不会删除磁盘原文件）")
        self.btn_remove_external.setEnabled(False)
        self.btn_remove_external.clicked.connect(self._remove_selected_external_skill)
        r_search.addWidget(self.btn_remove_external)
        right_v.addLayout(r_search)

        # Skills checklist
        self.list_skills = QListWidget()
        self.list_skills.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list_skills.setStyleSheet(
            "QListWidget { border: 1px solid #CBD5E1; border-radius: 6px; padding: 3px; font-size: 12px; }"
            "QListWidget::item { padding: 5px 6px; border-bottom: 1px solid #F1F5F9; }"
            "QListWidget::item:selected { background: #E0E7FF; color: #1E1B4B; }"
        )
        self.list_skills.itemChanged.connect(self._on_skill_item_changed)
        self.list_skills.currentRowChanged.connect(self._on_skill_selection_changed)
        self.list_skills.itemDoubleClicked.connect(lambda _: self._open_selected_skill_file())
        right_v.addWidget(self.list_skills, 1)

        # Detail card
        detail_box = QFrame()
        detail_box.setStyleSheet(
            "QFrame { background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 6px; }"
        )
        dv = QVBoxLayout(detail_box)
        dv.setContentsMargins(8, 6, 8, 6)
        dv.setSpacing(2)
        self.lbl_skill_detail = QLabel("点击上方任意技能可查看其真实文件路径与功能说明（双击直接打开 SKILL.md）。")
        self.lbl_skill_detail.setWordWrap(True)
        self.lbl_skill_detail.setStyleSheet("font-size: 11px; color: #334155; border: none;")
        dv.addWidget(self.lbl_skill_detail)
        right_v.addWidget(detail_box)

        splitter.addWidget(right_pane)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter, 1)

    # ── Public API ─────────────────────────────────────────
    def load_from_config(self, cfg: dict | None):
        norm = normalize_agy_config(cfg or {})
        self._skills_dir = str(norm.get("skills_dir") or "").strip()
        self._extra_skill_paths = list(norm.get("extra_skill_paths") or [])
        self._stage_skills = {
            k: list(v) for k, v in (norm.get("stage_skills") or get_default_stage_skills()).items()
        }
        self.txt_skills_dir.blockSignals(True)
        self.txt_skills_dir.setText(self._skills_dir)
        self.txt_skills_dir.blockSignals(False)
        self.refresh_skills(emit_change=False)

    def collect_skills_config(self) -> dict:
        return {
            "skills_dir": self.txt_skills_dir.text().strip(),
            "extra_skill_paths": list(self._extra_skill_paths),
            "stage_skills": {k: list(v) for k, v in self._stage_skills.items()},
        }

    def refresh_skills(self, *, emit_change: bool = False):
        self._skills_dir = self.txt_skills_dir.text().strip()
        snap_cfg = self.collect_skills_config()
        self._discovered_skills = discover_available_skills(snap_cfg)

        active_root = resolve_skills_dir(snap_cfg)
        cnt_dir = sum(1 for s in self._discovered_skills if s.get("source") == "skills_dir")
        cnt_ext = sum(1 for s in self._discovered_skills if s.get("source") == "external")
        root_state = "✅ 已扫描" if active_root.is_dir() else "⚠️ 目录暂不存在"
        self.lbl_info_banner.setText(
            f"💡 当前技能库：{active_root}（{root_state}，共发现 {cnt_dir} 个技能库技能"
            f"{f' + {cnt_ext} 个外部关联技能' if cnt_ext else ''}）。"
            f"在 Antigravity 中修改技能后自动实时生效，新增技能点「🔄 刷新扫描」或「➕ 加载技能」即可勾选。"
        )
        self._rebuild_stages_list()
        self._rebuild_skills_list()
        if emit_change:
            self.config_modified.emit()

    # ── Stage & Skill List Rendering ───────────────────────
    def _rebuild_stages_list(self):
        prev_stage = self._current_stage
        self.list_stages.blockSignals(True)
        self.list_stages.clear()
        sel_row = 0
        for row_idx, st_id in enumerate(STAGE_ORDER):
            meta = STAGE_META.get(st_id, {})
            step_num = meta.get("step", row_idx + 2)
            label = meta.get("label", st_id)
            bound_cnt = len(self._stage_skills.get(st_id, []))
            badge = f"[{bound_cnt} 技能]" if bound_cnt > 0 else "[未绑]"
            item = QListWidgetItem(f"步{step_num} · {label}  {badge}")
            item.setData(Qt.ItemDataRole.UserRole, st_id)
            if bound_cnt == 0:
                item.setForeground(QColor("#64748B"))
            self.list_stages.addItem(item)
            if st_id == prev_stage:
                sel_row = row_idx
        self.list_stages.setCurrentRow(sel_row)
        self._current_stage = STAGE_ORDER[sel_row]
        self.list_stages.blockSignals(False)

    def _find_entry_for_id(self, raw_id: str) -> dict | None:
        rid = str(raw_id or "").strip()
        if not rid:
            return None
        rid_low = rid.lower()
        rid_norm = os.path.normcase(canonicalize_external_skill_path(rid))
        for e in self._discovered_skills:
            if str(e.get("id") or "").lower() == rid_low:
                return e
            if os.path.normcase(str(e.get("skill_md_path") or "")) == rid_norm:
                return e
            if os.path.normcase(str(e.get("skill_dir") or "")) == rid_norm:
                return e
        return None

    def _canonical_id_for_stage(self, raw_id: str) -> str:
        hit = self._find_entry_for_id(raw_id)
        return str(hit["id"]) if hit else str(raw_id or "").strip()

    def _rebuild_skills_list(self, *, keep_selected_id: str = ""):
        stage = self._current_stage
        meta = STAGE_META.get(stage, {})
        bound_raw = list(self._stage_skills.get(stage, []))
        # Canonicalize bound IDs against discovered skills
        bound_ids: list[str] = []
        seen_bound: set[str] = set()
        for rid in bound_raw:
            cid = self._canonical_id_for_stage(rid)
            if cid and cid.lower() not in seen_bound:
                seen_bound.add(cid.lower())
                bound_ids.append(cid)
        self._stage_skills[stage] = bound_ids

        self.lbl_stage_title.setText(
            f"步骤 {meta.get('step', '?')} · {meta.get('label', stage)}（已勾选 {len(bound_ids)} 个技能）"
        )

        query = self.txt_search.text().strip().lower()
        entries_by_low = {str(e["id"]).lower(): e for e in self._discovered_skills}

        # Build ordered rows: checked first (in exact execution order), then unchecked
        rows: list[tuple[bool, int, dict]] = []
        for order_i, bid in enumerate(bound_ids):
            entry = entries_by_low.get(bid.lower())
            if entry is None:
                # Missing skill entry (kept visible so user can inspect or uncheck it)
                is_abs = os.path.isabs(bid) or ("/" in bid) or ("\\" in bid)
                md_guess = bid if is_abs else str(resolve_skills_dir(self.collect_skills_config()) / bid / "SKILL.md")
                entry = {
                    "id": bid,
                    "name": Path(bid).name if is_abs else bid,
                    "folder_name": Path(bid).name if is_abs else bid,
                    "description": "未在磁盘找到该技能文件，可能已被移动或重命名。",
                    "skill_md_path": md_guess,
                    "skill_dir": str(Path(md_guess).parent),
                    "source": "external" if is_abs else "skills_dir",
                    "exists": False,
                }
            rows.append((True, order_i + 1, entry))

        for entry in self._discovered_skills:
            if str(entry["id"]).lower() not in seen_bound:
                rows.append((False, 0, entry))

        self._suppress_item_changed = True
        self.list_skills.blockSignals(True)
        self.list_skills.clear()

        select_row = -1
        for checked, order_no, entry in rows:
            name = str(entry.get("name") or entry.get("folder_name") or entry.get("id"))
            folder = str(entry.get("folder_name") or "")
            desc = str(entry.get("description") or "").strip()
            md_path = str(entry.get("skill_md_path") or "")
            exists = bool(entry.get("exists", True))
            source = str(entry.get("source") or "skills_dir")

            if query:
                hay = f"{name} {folder} {desc} {md_path}".lower()
                if query not in hay:
                    continue

            src_tag = "外部" if source == "external" else "技能库"
            prefix = f"[#{order_no}] " if checked else ""
            warn_tag = " ⚠️ 文件缺失" if not exists else ""
            short_desc = f" — {desc[:68]}{'...' if len(desc) > 68 else ''}" if desc else ""
            item_txt = f"{prefix}{name}  ({src_tag}){warn_tag}{short_desc}"

            item = QListWidgetItem(item_txt)
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, entry)
            item.setToolTip(
                f"技能名称：{name}\n"
                f"来源：{'外部路径引用' if source == 'external' else 'Antigravity 技能库'}\n"
                f"状态：{'✅ 正常（实时读取）' if exists else '⚠️ 未找到文件'}\n"
                f"文件路径：{md_path}\n"
                f"说明：{desc or '（无简介）'}"
            )
            if not exists:
                item.setForeground(QColor("#DC2626"))
            elif checked:
                item.setForeground(QColor("#0F766E"))
                f = item.font()
                f.setBold(True)
                item.setFont(f)

            self.list_skills.addItem(item)
            if keep_selected_id and str(entry.get("id") or "").lower() == keep_selected_id.lower():
                select_row = self.list_skills.count() - 1

        self.list_skills.blockSignals(False)
        self._suppress_item_changed = False

        if select_row >= 0:
            self.list_skills.setCurrentRow(select_row)
        elif self.list_skills.count() > 0:
            self.list_skills.setCurrentRow(0)
        else:
            self._on_skill_selection_changed(-1)

    # ── Interaction Handlers ───────────────────────────────
    def _on_stage_selected(self, row: int):
        if row < 0 or row >= self.list_stages.count():
            return
        item = self.list_stages.item(row)
        st_id = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
        if st_id and st_id != self._current_stage:
            self._current_stage = st_id
            self._rebuild_skills_list()

    def _on_skill_item_changed(self, item: QListWidgetItem):
        if self._suppress_item_changed or item is None:
            return
        entry = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(entry, dict):
            return
        sid = str(entry.get("id") or "").strip()
        if not sid:
            return

        cur_list = list(self._stage_skills.get(self._current_stage, []))
        is_checked = (item.checkState() == Qt.CheckState.Checked)
        if is_checked:
            if all(x.lower() != sid.lower() for x in cur_list):
                cur_list.append(sid)
        else:
            cur_list = [x for x in cur_list if x.lower() != sid.lower()]

        self._stage_skills[self._current_stage] = cur_list
        self._rebuild_stages_list()
        self._rebuild_skills_list(keep_selected_id=sid)
        self.config_modified.emit()

    def _on_skill_selection_changed(self, row: int):
        item = self.list_skills.item(row) if row >= 0 else None
        entry = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(entry, dict):
            self.lbl_skill_detail.setText("点击上方任意技能可查看其真实文件路径与功能说明（双击直接打开 SKILL.md）。")
            self.btn_move_up.setEnabled(False)
            self.btn_move_down.setEnabled(False)
            self.btn_open_skill_md.setEnabled(False)
            self.btn_remove_external.setEnabled(False)
            return

        sid = str(entry.get("id") or "")
        name = str(entry.get("name") or sid)
        md_path = str(entry.get("skill_md_path") or "")
        desc = str(entry.get("description") or "").strip()
        exists = bool(entry.get("exists", True))
        source = str(entry.get("source") or "skills_dir")

        cur_list = list(self._stage_skills.get(self._current_stage, []))
        pos = next((i for i, x in enumerate(cur_list) if x.lower() == sid.lower()), -1)
        self.btn_move_up.setEnabled(pos > 0)
        self.btn_move_down.setEnabled(0 <= pos < len(cur_list) - 1)
        self.btn_open_skill_md.setEnabled(exists and bool(md_path))
        self.btn_remove_external.setEnabled(source == "external")

        src_lbl = "外部路径引用" if source == "external" else "Antigravity 技能库"
        st_lbl = "✅ 实时引用" if exists else "⚠️ 文件未找到"
        self.lbl_skill_detail.setText(
            f"<b>{name}</b> [{src_lbl} · {st_lbl}]　路径：<code>{md_path}</code>"
            + (f"<br/>说明：{desc}" if desc else "")
        )

    def _move_selected_skill(self, delta: int):
        item = self.list_skills.currentItem()
        if not item:
            return
        entry = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(entry, dict):
            return
        sid = str(entry.get("id") or "")
        cur_list = list(self._stage_skills.get(self._current_stage, []))
        pos = next((i for i, x in enumerate(cur_list) if x.lower() == sid.lower()), -1)
        if pos < 0:
            return
        new_pos = pos + delta
        if not (0 <= new_pos < len(cur_list)):
            return
        cur_list[pos], cur_list[new_pos] = cur_list[new_pos], cur_list[pos]
        self._stage_skills[self._current_stage] = cur_list
        self._rebuild_skills_list(keep_selected_id=sid)
        self.config_modified.emit()

    def _reset_current_stage_default(self):
        self._stage_skills[self._current_stage] = list(get_default_stage_skills(self._current_stage))
        self._rebuild_stages_list()
        self._rebuild_skills_list()
        self.config_modified.emit()

    def _reset_all_stages_default(self):
        reply = QMessageBox.question(
            self,
            "恢复全部默认技能",
            f"确定要将全部 {len(STAGE_ORDER)} 个环节恢复为 FlowCue 默认的 StoryFlow 技能绑定吗？\n（不会删除已关联的外部技能或磁盘文件）",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._stage_skills = get_default_stage_skills()
        self._rebuild_stages_list()
        self._rebuild_skills_list()
        self.config_modified.emit()

    # ── Directory & External Skill Operations ──────────────
    def _on_skills_dir_edited(self):
        new_val = self.txt_skills_dir.text().strip()
        if new_val != self._skills_dir:
            self._skills_dir = new_val
            self.refresh_skills(emit_change=True)

    def _browse_skills_dir(self):
        cur = self.txt_skills_dir.text().strip() or str(get_default_skills_dir())
        start = cur if os.path.isdir(cur) else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "选择 Antigravity 技能库根目录", start)
        if chosen:
            self.txt_skills_dir.setText(chosen)
            self._skills_dir = chosen
            self.refresh_skills(emit_change=True)

    def _open_skills_dir(self):
        d = resolve_skills_dir(self.collect_skills_config())
        try:
            d.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            QMessageBox.warning(self, "打开失败", f"技能库目录不存在且无法创建：\n{exc}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def _open_selected_skill_file(self):
        item = self.list_skills.currentItem()
        if not item:
            return
        entry = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(entry, dict):
            return
        md_p = str(entry.get("skill_md_path") or "")
        if md_p and os.path.isfile(md_p):
            QDesktopServices.openUrl(QUrl.fromLocalFile(md_p))
        else:
            QMessageBox.warning(self, "文件不存在", f"未找到技能文件：\n{md_p}")

    def _add_external_and_bind(self, raw_path: str):
        canon = canonicalize_external_skill_path(raw_path)
        if not canon:
            return
        if all(os.path.normcase(x) != os.path.normcase(canon) for x in self._extra_skill_paths):
            self._extra_skill_paths.append(canon)
        # Re-scan and automatically check this skill onto the currently selected stage!
        self.refresh_skills(emit_change=False)
        resolved_id = self._canonical_id_for_stage(canon)
        cur_list = list(self._stage_skills.get(self._current_stage, []))
        if all(x.lower() != resolved_id.lower() for x in cur_list):
            cur_list.append(resolved_id)
            self._stage_skills[self._current_stage] = cur_list
        self._rebuild_stages_list()
        self._rebuild_skills_list(keep_selected_id=resolved_id)
        self.config_modified.emit()

    def _link_external_skill_folder(self):
        chosen = QFileDialog.getExistingDirectory(self, "选择包含 SKILL.md 的外部技能文件夹", "")
        if not chosen:
            return
        p = Path(chosen)
        if not ((p / "SKILL.md").is_file() or (p / "skill.md").is_file()):
            QMessageBox.warning(
                self,
                "未找到 SKILL.md",
                f"所选文件夹中未包含 SKILL.md：\n{chosen}\n\n"
                "提示：如果您的技能是单个 .md 文件，请点「➕ 加载技能 → 📄 关联单个 .md 技能文件」。",
            )
            return
        self._add_external_and_bind(chosen)

    def _link_external_skill_file(self):
        chosen, _ = QFileDialog.getOpenFileName(
            self, "选择外部 .md 技能文件", "", "Markdown 技能文件 (*.md);;所有文件 (*)"
        )
        if not chosen:
            return
        self._add_external_and_bind(chosen)

    def _import_skill_from_path(self, src_path: str):
        snap_cfg = self.collect_skills_config()
        ok, folder_id, msg = import_skill_into_skills_dir(src_path, snap_cfg, overwrite=False)
        if not ok and folder_id:
            reply = QMessageBox.question(
                self,
                "覆盖已有技能？",
                f"{msg}\n\n是否覆盖更新技能库中的「{folder_id}」？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            ok, folder_id, msg = import_skill_into_skills_dir(src_path, snap_cfg, overwrite=True)

        if not ok:
            QMessageBox.warning(self, "导入失败", msg)
            return

        self.refresh_skills(emit_change=False)
        cur_list = list(self._stage_skills.get(self._current_stage, []))
        if all(x.lower() != folder_id.lower() for x in cur_list):
            cur_list.append(folder_id)
            self._stage_skills[self._current_stage] = cur_list
        self._rebuild_stages_list()
        self._rebuild_skills_list(keep_selected_id=folder_id)
        self.config_modified.emit()
        QMessageBox.information(
            self,
            "导入成功",
            f"✅ {msg}\n\n已自动勾选到当前环节！后续在 Antigravity 中直接优化修改此技能时，FlowCue 将自动使用最新版本。",
        )

    def _import_skill_folder(self):
        chosen = QFileDialog.getExistingDirectory(self, "选择要导入到 Antigravity 技能库的技能文件夹", "")
        if chosen:
            self._import_skill_from_path(chosen)

    def _import_skill_file(self):
        chosen, _ = QFileDialog.getOpenFileName(
            self, "选择要导入到 Antigravity 技能库的 .md 文件", "", "Markdown 技能文件 (*.md);;所有文件 (*)"
        )
        if chosen:
            self._import_skill_from_path(chosen)

    def _remove_selected_external_skill(self):
        item = self.list_skills.currentItem()
        if not item:
            return
        entry = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(entry, dict) or entry.get("source") != "external":
            return
        sid = str(entry.get("id") or "")
        sid_norm = os.path.normcase(canonicalize_external_skill_path(sid))
        self._extra_skill_paths = [
            x for x in self._extra_skill_paths
            if os.path.normcase(canonicalize_external_skill_path(x)) != sid_norm
        ]
        # Also remove from all stage bindings
        for st_k, vals in list(self._stage_skills.items()):
            self._stage_skills[st_k] = [
                v for v in vals
                if v.lower() != sid.lower() and os.path.normcase(canonicalize_external_skill_path(v)) != sid_norm
            ]
        self.refresh_skills(emit_change=True)
