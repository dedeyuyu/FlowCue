# -*- coding: utf-8 -*-
"""
Configurable Multi-Column Project Import Dialog (default 7 columns, Step 1),
Column Order Config Dialog, and Project Intake Editor for FlowCue.

Default 7 columns:
  1. 序号/编号 (task_code)
  2. 管理员 (manager)
  3. 参考链接 (ref_url)
  4. 中文文案 (chinese_script, 可忽略)
  5. 外语文案 (foreign_script, 结尾口播原文，按 FlowCue 口播设置自动分段)
  6. 老板备注 (boss_note)
  7. 关键帧链接 (keyframe_ref_url, 用户截图参考)

Initial folder name preview: <编号>-<管理员>-待分析-<YYYY-MM-DD>
"""
from __future__ import annotations

from datetime import datetime
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from models.config_manager import ConfigManager, segment_oral_script_with_config
from models.gpt_image_model import GptImageModel, build_four_col_project_name


_GPT_COL_SHORT_NAMES = {
    "task_code": "序号/编号",
    "manager": "管理员",
    "ref_url": "参考链接",
    "chinese_script": "中文文案",
    "foreign_script": "外语文案",
    "boss_note": "老板备注",
    "keyframe_ref_url": "关键帧链接",
    "empty": "空列",
}


class _NoWheelComboBox(QComboBox):
    def wheelEvent(self, event):
        event.ignore()


def format_gpt_import_columns_summary(cols: list[str] | None) -> str:
    eff = list(cols or ConfigManager.DEFAULT_GPT_IMPORT_COLUMNS)
    return " | ".join(f"第{i + 1}列:{_GPT_COL_SHORT_NAMES.get(c, c)}" for i, c in enumerate(eff))


def format_oral_segments_preview(foreign_script: str, config_manager=None) -> str:
    raw = str(foreign_script or "").strip()
    if not raw:
        return "（未填写外语文案；若填写则结尾口播必须严格按此原文一字不差说出来）"
    segs = segment_oral_script_with_config(raw, config_manager)
    if not segs:
        return "（外语文案无有效字符）"
    parts = [f"第{s['index']}段 {s['duration']}s ({s['length']}字)" for s in segs]
    return f"✂️ 同步 FlowCue 口播规则：自动切分为 {len(segs)} 个口播片段 → " + " / ".join(parts)


class GptImportColumnsConfigDialog(QDialog):
    """「⚙️ 自定义 GPT 表格导入列顺序与选项」弹窗（交互与 Flow 口播列设置保持一致）。"""

    def __init__(self, config_manager=None, current_columns: list[str] | None = None, parent=None):
        super().__init__(parent)
        self.cm = config_manager
        base_cols = (
            list(current_columns)
            if current_columns
            else list(getattr(config_manager, "gpt_import_columns", None) or ConfigManager.DEFAULT_GPT_IMPORT_COLUMNS)
        )
        self.result_columns: list[str] = list(base_cols)
        self._col_labels: list[QLabel] = []
        self._col_combos: list[QComboBox] = []

        self.setWindowTitle("⚙️ 自定义 GPT 表格导入列顺序与选项")
        self.resize(740, 420)
        self._init_ui(base_cols)

    def _init_ui(self, initial_cols: list[str]):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel("<b>导入总列数:</b>"))

        self.spin_count = QSpinBox()
        self.spin_count.setRange(1, 15)
        self.spin_count.setValue(max(1, min(15, len(initial_cols))))
        self.spin_count.setSuffix(" 列")
        self.spin_count.valueChanged.connect(self._on_count_changed)
        top.addWidget(self.spin_count)

        btn_add = QPushButton("＋ 增加一列")
        btn_add.clicked.connect(lambda: self.spin_count.setValue(min(15, self.spin_count.value() + 1)))
        top.addWidget(btn_add)

        btn_del = QPushButton("－ 减少一列")
        btn_del.clicked.connect(lambda: self.spin_count.setValue(max(1, self.spin_count.value() - 1)))
        top.addWidget(btn_del)

        btn_def = QPushButton("🔄 恢复默认7列")
        btn_def.setStyleSheet("background-color: #64748B; color: white; font-weight: bold; padding: 4px 10px; border-radius: 4px; border: none;")
        btn_def.clicked.connect(self._reset_default)
        top.addWidget(btn_def)
        top.addStretch(1)
        root.addLayout(top)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet(
            "background: #F1F5F9; color: #1E293B; padding: 6px 10px; border-radius: 6px; font-size: 12px;"
        )
        root.addWidget(self.lbl_status)

        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(0, 4, 0, 4)
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(8)
        root.addWidget(self.grid_host)

        hint = QLabel(
            "💡 说明：\n"
            "• 默认 7 列：<b>序号/编号 | 管理员 | 参考链接 | 中文文案 | 外语文案 | 老板备注 | 关键帧链接</b>。\n"
            "• 「🇨🇳 中文文案」仅保留备查（AI 制作口播时可忽略）；「🌍 外语文案」会按 FlowCue 口播字符/时长设置自动分段，并要求结尾口播一字不差说出。\n"
            "• 「🖼️ 关键帧链接」将与参考视频一并传给 Antigravity 作为截图参考；「⬜ 空列」在导入时自动跳过。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #0284C7; font-size: 11px;")
        root.addWidget(hint)
        root.addStretch(1)

        bot = QHBoxLayout()
        bot.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        bot.addWidget(btn_cancel)

        btn_save = QPushButton("💾 保存列配置")
        btn_save.setStyleSheet(
            "background-color: #10B981; color: white; font-weight: bold; padding: 6px 18px; border-radius: 6px; border: none;"
        )
        btn_save.clicked.connect(self._on_save)
        bot.addWidget(btn_save)
        root.addLayout(bot)

        self._rebuild_grid(initial_cols)

    def _rebuild_grid(self, col_types: list[str]):
        while self.grid.count():
            it = self.grid.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()
        self._col_labels = []
        self._col_combos = []

        cols_per_row = 3
        for idx, c_type in enumerate(col_types):
            lbl = QLabel(f"第 {idx + 1} 列:")
            lbl.setStyleSheet("font-weight: bold; font-size: 12px;")
            lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
            cb = _NoWheelComboBox()
            cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(6)
            cb.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            for code, label in ConfigManager.SUPPORTED_GPT_IMPORT_COLUMN_TYPES:
                cb.addItem(label, code)
            hit = cb.findData(c_type)
            cb.setCurrentIndex(hit if hit >= 0 else cb.findData("empty"))
            cb.currentIndexChanged.connect(self._update_status)

            r = idx // cols_per_row
            cg = (idx % cols_per_row) * 2
            self.grid.addWidget(lbl, r, cg)
            self.grid.addWidget(cb, r, cg + 1)
            self._col_labels.append(lbl)
            self._col_combos.append(cb)

        for g in range(cols_per_row):
            self.grid.setColumnStretch(g * 2 + 1, 1)

        self._update_status()

    def _current_types(self) -> list[str]:
        return [str(cb.currentData() or "empty") for cb in self._col_combos]

    def _update_status(self):
        types = self._current_types()
        self.lbl_status.setText(f"当前共 {len(types)} 列：{format_gpt_import_columns_summary(types)}")

    def _on_count_changed(self, new_count: int):
        cur = self._current_types()
        if new_count > len(cur):
            cur.extend(["empty"] * (new_count - len(cur)))
        else:
            cur = cur[:new_count]
        self._rebuild_grid(cur)

    def _reset_default(self):
        defs = list(ConfigManager.DEFAULT_GPT_IMPORT_COLUMNS)
        self.spin_count.blockSignals(True)
        self.spin_count.setValue(len(defs))
        self.spin_count.blockSignals(False)
        self._rebuild_grid(defs)

    def _on_save(self):
        cols = self._current_types()
        if not any(c != "empty" for c in cols):
            QMessageBox.warning(self, "配置无效", "请至少保留一个非空列。")
            return
        self.result_columns = list(cols)
        if self.cm is not None:
            self.cm.gpt_import_columns = list(cols)
            self.cm.save()
        self.accept()


class GptFourColImportDialog(QDialog):
    """「📥 表格导入项目（默认 7 列，可自定义列数与顺序）」弹窗。"""

    COL_CODE = 0
    COL_MANAGER = 1
    COL_REF_URL = 2
    COL_CHINESE = 3
    COL_FOREIGN = 4
    COL_NOTE = 5
    COL_KEYFRAME_URL = 6
    COL_PREVIEW = 7

    def __init__(self, parent=None, *, import_date: str = "", config_manager=None):
        super().__init__(parent)
        self.import_date = str(import_date or "").strip() or datetime.now().strftime("%Y-%m-%d")
        self.config_manager = config_manager or getattr(parent, "config_manager", None)
        if self.config_manager is not None and hasattr(self.config_manager, "load"):
            try:
                self.config_manager.load()
            except Exception:
                pass
        self.import_columns: list[str] = list(
            getattr(self.config_manager, "gpt_import_columns", None) or ConfigManager.DEFAULT_GPT_IMPORT_COLUMNS
        )
        self._last_pasted_html: str = ""
        self.parsed_rows: list[dict] = []
        _init_auto_ai = getattr(self.config_manager, "gpt_import_auto_start_ai", True) if self.config_manager else True
        self.auto_start_ai: bool = True if _init_auto_ai is None else bool(_init_auto_ai)
        _init_am = str(getattr(self.config_manager, "gpt_import_atlas_mode", "ai_auto") or "ai_auto").strip().lower() if self.config_manager else "ai_auto"
        self._init_atlas_mode: str = _init_am if _init_am in ("ai_auto", "manual", "none") else "ai_auto"
        try:
            _raw_mc = getattr(self.config_manager, "gpt_import_atlas_max_cards", 3) if self.config_manager else 3
            self._init_atlas_max_cards: int = max(1, min(5, 3 if _raw_mc is None or _raw_mc == "" else int(_raw_mc)))
        except (TypeError, ValueError):
            self._init_atlas_max_cards = 3
        self._manual_atlas_recipe: dict = {"mode": "manual", "selected_by": "user", "card_ids": [], "by_category": {}}
        self.atlas_recipe: dict = {"mode": self._init_atlas_mode, "max_cards": self._init_atlas_max_cards, "card_ids": [], "by_category": {}}

        self.setWindowTitle("📥 导入项目（默认 7 列，支持自定义列顺序）")
        self.resize(1080, 660)
        self._init_ui()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(9)

        self.lbl_hint = QLabel("")
        self.lbl_hint.setWordWrap(True)
        self.lbl_hint.setStyleSheet(
            "background: #EFF6FF; color: #1E3A8A; padding: 8px 10px; border-radius: 6px; font-size: 12px;"
        )
        root.addWidget(self.lbl_hint)
        self._refresh_hint_label()

        bar = QHBoxLayout()
        btn_paste = QPushButton("📋 从剪贴板粘贴")
        btn_paste.setToolTip("自动优先读取 Excel / Google 表格 HTML 超链接，完整保留截断网址")
        btn_paste.clicked.connect(self._paste_from_clipboard)
        bar.addWidget(btn_paste)

        btn_file = QPushButton("📂 选择表格文件 (.xlsx/.csv/.tsv)")
        btn_file.clicked.connect(self._choose_table_file)
        bar.addWidget(btn_file)

        btn_parse = QPushButton("🔄 解析到预览表")
        btn_parse.clicked.connect(self._parse_raw_text)
        bar.addWidget(btn_parse)

        self.btn_config_cols = QPushButton("⚙️ 自定义列顺序")
        self.btn_config_cols.setStyleSheet(
            "background-color: #0D9488; color: white; font-weight: bold; padding: 5px 11px; border-radius: 5px; border: none;"
        )
        self.btn_config_cols.setToolTip("与 Flow 口播设置一致：自由增减列数、调整每列字段与顺序")
        self.btn_config_cols.clicked.connect(self._open_columns_config)
        bar.addWidget(self.btn_config_cols)

        bar.addStretch(1)

        btn_add_row = QPushButton("＋ 手动加一行")
        btn_add_row.clicked.connect(self._append_empty_row)
        bar.addWidget(btn_add_row)

        btn_del_row = QPushButton("🗑 删除选中行")
        btn_del_row.clicked.connect(self._delete_selected_rows)
        bar.addWidget(btn_del_row)
        root.addLayout(bar)

        self.txt_raw = QPlainTextEdit()
        self.txt_raw.setPlaceholderText(
            "直接从 Excel / Google 表格复制行后点「📋 从剪贴板粘贴」，或直接粘贴到这里（自动跳过表头，支持 7 列及自定义列顺序），例如：\n"
            "1\t心志\thttps://www.facebook.com/...\t中文文案(可忽略)\tSe Deus já te salvou...\t老板备注...\thttps://drive.google.com/drive/folders/..."
        )
        self.txt_raw.setMaximumHeight(110)
        self.txt_raw.textChanged.connect(self._on_raw_text_changed)
        root.addWidget(self.txt_raw)

        self.lbl_preview_count = QLabel(f"预览列表（日期后缀：{self.import_date}，当前 0 个项目）:")
        self.lbl_preview_count.setStyleSheet("font-weight: bold; color: #1E293B;")
        root.addWidget(self.lbl_preview_count)

        self.tbl = QTableWidget(0, 8)
        self.tbl.setHorizontalHeaderLabels([
            "编号",
            "管理员",
            "参考链接",
            "中文文案(可忽略)",
            "外语文案(结尾口播)",
            "老板备注",
            "关键帧链接",
            "初始大任务名预览",
        ])
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl.verticalHeader().setVisible(True)
        hdr = self.tbl.horizontalHeader()
        for c in range(8):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(self.COL_NOTE, QHeaderView.ResizeMode.Stretch)
        self.tbl.setColumnWidth(self.COL_CODE, 72)
        self.tbl.setColumnWidth(self.COL_MANAGER, 74)
        self.tbl.setColumnWidth(self.COL_REF_URL, 155)
        self.tbl.setColumnWidth(self.COL_CHINESE, 125)
        self.tbl.setColumnWidth(self.COL_FOREIGN, 175)
        self.tbl.setColumnWidth(self.COL_KEYFRAME_URL, 155)
        self.tbl.setColumnWidth(self.COL_PREVIEW, 175)
        self.tbl.itemChanged.connect(self._on_table_item_changed)
        root.addWidget(self.tbl, 1)

        atlas_bar = QHBoxLayout()
        atlas_bar.setSpacing(8)
        lbl_atl = QLabel("📚 图鉴配方:")
        lbl_atl.setStyleSheet("font-weight: bold; color: #5B21B6;")
        atlas_bar.addWidget(lbl_atl)

        self.combo_atlas_mode = QComboBox()
        self.combo_atlas_mode.addItem("🤖 AI 自动按适用场景选卡（省 Token，推荐）", "ai_auto")
        self.combo_atlas_mode.addItem("📌 手动指定统一配方", "manual")
        self.combo_atlas_mode.addItem("⏭️ 暂不使用图鉴", "none")
        _am_idx = self.combo_atlas_mode.findData(self._init_atlas_mode)
        if _am_idx >= 0:
            self.combo_atlas_mode.setCurrentIndex(_am_idx)
        self.combo_atlas_mode.currentIndexChanged.connect(lambda _: self._sync_atlas_mode_ui())
        atlas_bar.addWidget(self.combo_atlas_mode)

        self.lbl_atlas_max = QLabel("最多:")
        atlas_bar.addWidget(self.lbl_atlas_max)
        self.spin_atlas_max = QSpinBox()
        self.spin_atlas_max.setRange(1, 5)
        self.spin_atlas_max.setValue(self._init_atlas_max_cards)
        self.spin_atlas_max.setSuffix(" 张")
        self.spin_atlas_max.setFixedWidth(70)
        self.spin_atlas_max.setToolTip("AI 仅读取每张卡牌的标题/标签/适用阶段/一句话摘要，最多挑选此数量并保存供后续步骤复用")
        self.spin_atlas_max.valueChanged.connect(lambda _: self._sync_atlas_mode_ui())
        atlas_bar.addWidget(self.spin_atlas_max)

        self.btn_pick_atlas = QPushButton("🎯 选择配方...")
        self.btn_pick_atlas.clicked.connect(self._open_import_atlas_picker)
        atlas_bar.addWidget(self.btn_pick_atlas)

        self.lbl_atlas_summary = QLabel("")
        self.lbl_atlas_summary.setStyleSheet("font-size: 11px; color: #475569;")
        atlas_bar.addWidget(self.lbl_atlas_summary, 1)
        root.addLayout(atlas_bar)
        self._sync_atlas_mode_ui()

        bottom = QHBoxLayout()
        self.chk_auto_ai = QCheckBox("🚀 导入后立即启动 Antigravity AI 分析、改名并生成绿幕资产任务")
        self.chk_auto_ai.setChecked(self.auto_start_ai)
        self.chk_auto_ai.setStyleSheet("font-weight: bold; color: #1D4ED8;")
        self.chk_auto_ai.setToolTip("会自动记住上次勾选状态；取消勾选则先导入项目，方便你逐个手动配好「📚 图鉴配方」后再点 AI 分析")
        bottom.addWidget(self.chk_auto_ai, 1)

        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(btn_cancel)

        self.btn_confirm = QPushButton("✅ 确认导入项目")
        self.btn_confirm.setStyleSheet(
            "background-color: #2563EB; color: white; font-weight: bold; padding: 6px 18px; border-radius: 6px; border: none;"
        )
        self.btn_confirm.clicked.connect(self._confirm_import)
        bottom.addWidget(self.btn_confirm)
        root.addLayout(bottom)

    def _refresh_hint_label(self):
        col_desc = format_gpt_import_columns_summary(self.import_columns)
        oral_rule = (
            self.config_manager.get_oral_segmentation_summary()
            if (self.config_manager and hasattr(self.config_manager, "get_oral_segmentation_summary"))
            else "同步 FlowCue 默认口播分档（3~10s）"
        )
        self.lbl_hint.setText(
            f"<b>当前列规则（共 {len(self.import_columns)} 列）</b>：{col_desc}<br/>"
            f"<span style='font-size:11px;color:#334155;'>"
            f"• 填写<b>外语文案</b>时，结尾口播将严格一字不差使用该原文，并同步口播分段配置自动拆段：{oral_rule}；"
            f"<b>中文文案</b>可忽略；<b>关键帧链接</b>作为额外截图参考传给 Antigravity。</span>"
        )

    def _open_columns_config(self):
        dlg = GptImportColumnsConfigDialog(
            config_manager=self.config_manager,
            current_columns=self.import_columns,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.import_columns = list(dlg.result_columns)
        self._refresh_hint_label()
        # Re-parse existing pasted content using the newly saved column rule
        if self._last_pasted_html:
            rows = GptImageModel.parse_four_col_intake_html(self._last_pasted_html, column_mapping=self.import_columns)
            if rows:
                self._populate_table(rows)
                return
        if self.txt_raw.toPlainText().strip():
            self._parse_raw_text()

    def _paste_from_clipboard(self):
        cb = QApplication.clipboard()
        if cb is None:
            return
        mime = cb.mimeData()
        txt = cb.text() or ""
        html = mime.html() if (mime and mime.hasHtml()) else ""

        rows: list[dict] = []
        if html:
            rows = GptImageModel.parse_four_col_intake_html(html, column_mapping=self.import_columns)
        if rows:
            self._last_pasted_html = html
            self.txt_raw.blockSignals(True)
            self.txt_raw.setPlainText(txt)
            self.txt_raw.blockSignals(False)
            self._populate_table(rows)
            return

        self._last_pasted_html = ""
        if not txt.strip():
            QMessageBox.information(
                self, "剪贴板为空", f"请先从 Excel / Google 表格复制 {len(self.import_columns)} 列数据。"
            )
            return
        self.txt_raw.setPlainText(txt)
        self._parse_raw_text()

    def _choose_table_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择项目导入表格", "", "表格文件 (*.xlsx *.csv *.tsv *.txt);;所有文件 (*)"
        )
        if not path:
            return
        try:
            self._last_pasted_html = ""
            rows = GptImageModel.parse_four_col_intake_file(path, column_mapping=self.import_columns)
            if not rows:
                QMessageBox.warning(self, "未解析到数据", "所选表格中未发现有效的项目数据，请检查列顺序设置。")
                return
            self._populate_table(rows)
        except Exception as e:
            QMessageBox.warning(self, "读取表格失败", str(e))

    def _on_raw_text_changed(self):
        self._last_pasted_html = ""
        if self.txt_raw.toPlainText().strip():
            self._parse_raw_text()

    def _parse_raw_text(self):
        raw = self.txt_raw.toPlainText().strip()
        if not raw:
            self._populate_table([])
            return
        try:
            rows = GptImageModel.parse_four_col_intake_text(raw, column_mapping=self.import_columns)
            self._populate_table(rows)
        except Exception as e:
            QMessageBox.warning(self, "解析失败", str(e))

    def _apply_foreign_tooltip(self, item: QTableWidgetItem | None):
        if item is None:
            return
        txt = item.text().strip()
        if txt:
            item.setToolTip(format_oral_segments_preview(txt, self.config_manager) + "\n\n" + txt)
        else:
            item.setToolTip("未填写外语文案")

    def _populate_table(self, rows: list[dict]):
        self.tbl.blockSignals(True)
        self.tbl.setRowCount(len(rows))
        for r_idx, row in enumerate(rows):
            code = str(row.get("task_code") or "").strip()
            mgr = str(row.get("manager") or "").strip()
            url = str(row.get("ref_url") or "").strip()
            zh = str(row.get("chinese_script") or "").strip()
            foreign = str(row.get("foreign_script") or "").strip()
            note = str(row.get("boss_note") or "").strip()
            kf_url = str(row.get("keyframe_ref_url") or "").strip()
            preview = build_four_col_project_name(code, mgr, "待分析", self.import_date)

            self.tbl.setItem(r_idx, self.COL_CODE, QTableWidgetItem(code))
            self.tbl.setItem(r_idx, self.COL_MANAGER, QTableWidgetItem(mgr))
            self.tbl.setItem(r_idx, self.COL_REF_URL, QTableWidgetItem(url))
            self.tbl.setItem(r_idx, self.COL_CHINESE, QTableWidgetItem(zh))
            it_for = QTableWidgetItem(foreign)
            self._apply_foreign_tooltip(it_for)
            self.tbl.setItem(r_idx, self.COL_FOREIGN, it_for)
            self.tbl.setItem(r_idx, self.COL_NOTE, QTableWidgetItem(note))
            self.tbl.setItem(r_idx, self.COL_KEYFRAME_URL, QTableWidgetItem(kf_url))

            it_prev = QTableWidgetItem(preview)
            it_prev.setFlags(it_prev.flags() & ~Qt.ItemFlag.ItemIsEditable)
            it_prev.setForeground(Qt.GlobalColor.darkBlue)
            self.tbl.setItem(r_idx, self.COL_PREVIEW, it_prev)
        self.tbl.blockSignals(False)
        self._update_count_label()

    def _on_table_item_changed(self, item: QTableWidgetItem):
        col = item.column()
        if col in (self.COL_CODE, self.COL_MANAGER):
            r = item.row()
            code = (self.tbl.item(r, self.COL_CODE).text() if self.tbl.item(r, self.COL_CODE) else "").strip()
            mgr = (self.tbl.item(r, self.COL_MANAGER).text() if self.tbl.item(r, self.COL_MANAGER) else "").strip()
            preview = build_four_col_project_name(code, mgr, "待分析", self.import_date)
            self.tbl.blockSignals(True)
            it_prev = self.tbl.item(r, self.COL_PREVIEW)
            if it_prev is None:
                it_prev = QTableWidgetItem(preview)
                it_prev.setFlags(it_prev.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.tbl.setItem(r, self.COL_PREVIEW, it_prev)
            else:
                it_prev.setText(preview)
            self.tbl.blockSignals(False)
        elif col == self.COL_FOREIGN:
            self._apply_foreign_tooltip(item)

    def _append_empty_row(self):
        r = self.tbl.rowCount()
        self.tbl.blockSignals(True)
        self.tbl.insertRow(r)
        for c in range(self.COL_PREVIEW):
            self.tbl.setItem(r, c, QTableWidgetItem(""))
        it_prev = QTableWidgetItem(build_four_col_project_name("", "", "待分析", self.import_date))
        it_prev.setFlags(it_prev.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.tbl.setItem(r, self.COL_PREVIEW, it_prev)
        self.tbl.blockSignals(False)
        self._update_count_label()

    def _delete_selected_rows(self):
        rows = sorted({idx.row() for idx in self.tbl.selectionModel().selectedRows()}, reverse=True)
        for r in rows:
            self.tbl.removeRow(r)
        self._update_count_label()

    def _update_count_label(self):
        self.lbl_preview_count.setText(
            f"预览列表（日期后缀：{self.import_date}，当前 {self.tbl.rowCount()} 个项目，单元格可直接双击微调，悬浮「外语文案」可预览口播自动分段）:"
        )

    def collect_rows(self) -> list[dict]:
        rows: list[dict] = []
        for r in range(self.tbl.rowCount()):
            def _cell(c: int) -> str:
                it = self.tbl.item(r, c)
                return it.text().strip() if it else ""

            code = _cell(self.COL_CODE)
            mgr = _cell(self.COL_MANAGER)
            url = _cell(self.COL_REF_URL)
            zh = _cell(self.COL_CHINESE)
            foreign = _cell(self.COL_FOREIGN)
            note = _cell(self.COL_NOTE)
            kf_url = _cell(self.COL_KEYFRAME_URL)
            if not any((code, mgr, url, zh, foreign, note, kf_url)):
                continue
            rows.append({
                "task_code": code,
                "manager": mgr,
                "ref_url": url,
                "chinese_script": zh,
                "foreign_script": foreign,
                "boss_note": note,
                "keyframe_ref_url": kf_url,
            })
        return rows

    def _sync_atlas_mode_ui(self):
        mode = str(self.combo_atlas_mode.currentData() or "ai_auto").strip().lower()
        is_ai = mode == "ai_auto"
        is_manual = mode == "manual"
        self.lbl_atlas_max.setVisible(is_ai)
        self.spin_atlas_max.setVisible(is_ai)
        self.btn_pick_atlas.setVisible(is_manual)
        if is_ai:
            self.lbl_atlas_summary.setText(
                f"只读轻量目录（标题/适用场景/标签），自动挑 ≤{self.spin_atlas_max.value()} 张并保存到本项目"
            )
        elif is_manual:
            cnt = len(self._manual_atlas_recipe.get("card_ids") or [])
            if cnt > 0:
                warn = "（⚠️ >5张耗Token）" if cnt > 5 else ""
                self.lbl_atlas_summary.setText(f"已选 {cnt} 张统一配方{warn}")
            else:
                self.lbl_atlas_summary.setText("尚未选卡（可点「选择配方...」或导入后再选）")
        else:
            self.lbl_atlas_summary.setText("跳过图鉴注入（零额外图鉴 Token）")

    def _open_import_atlas_picker(self):
        atlas_dir = str(getattr(self.config_manager, "atlas_root_dir", "") or "").strip() if self.config_manager else ""
        if not atlas_dir:
            QMessageBox.information(self, "尚未配置图鉴存储路径", "请先在「⚙️ 统一设置 -> 📁 目录路径」配置「📚 创作图鉴存储目录」。")
            return
        from models.creative_atlas_model import CreativeAtlasModel
        from views.atlas_picker_dialog import AtlasRecipePickerDialog, summarize_atlas_recipe
        atlas_model = CreativeAtlasModel(atlas_dir)
        init_rec = dict(self._manual_atlas_recipe)
        init_rec["mode"] = "manual"
        dlg = AtlasRecipePickerDialog(atlas_model, init_rec, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            rec = dlg.recipe()
            chosen_mode = str(rec.get("mode") or "manual").strip().lower()
            if chosen_mode in ("ai_auto", "none"):
                idx = self.combo_atlas_mode.findData(chosen_mode)
                if idx >= 0:
                    self.combo_atlas_mode.setCurrentIndex(idx)
                if chosen_mode == "ai_auto" and rec.get("max_cards"):
                    self.spin_atlas_max.setValue(int(rec["max_cards"]))
            else:
                self._manual_atlas_recipe = dict(rec)
                summary_s = summarize_atlas_recipe(atlas_model, rec)
                self._sync_atlas_mode_ui()
                if summary_s:
                    self.lbl_atlas_summary.setText(summary_s)

    def _confirm_import(self):
        rows = self.collect_rows()
        if not rows:
            QMessageBox.warning(self, "暂无可导入项目", "请先粘贴表格数据、选择表格文件或手动新增至少一行。")
            return
        self.parsed_rows = rows
        self.auto_start_ai = self.chk_auto_ai.isChecked()
        am = str(self.combo_atlas_mode.currentData() or "ai_auto").strip().lower()
        mc = int(self.spin_atlas_max.value())
        if am == "none":
            self.atlas_recipe = {"mode": "none", "card_ids": [], "by_category": {}}
        elif am == "manual":
            self.atlas_recipe = {
                "mode": "manual",
                "selected_by": "user",
                "card_ids": list(self._manual_atlas_recipe.get("card_ids") or []),
                "by_category": dict(self._manual_atlas_recipe.get("by_category") or {}),
            }
        else:
            self.atlas_recipe = {"mode": "ai_auto", "max_cards": mc, "card_ids": [], "by_category": {}}
        if self.config_manager is not None:
            self.config_manager.gpt_import_auto_start_ai = bool(self.auto_start_ai)
            self.config_manager.gpt_import_atlas_mode = am if am in ("ai_auto", "manual", "none") else "ai_auto"
            self.config_manager.gpt_import_atlas_max_cards = mc
            if hasattr(self.config_manager, "save"):
                try:
                    self.config_manager.save()
                except Exception:
                    pass
        self.accept()


class GptIntakeEditDialog(QDialog):
    """查看/编辑单个大任务的导入元信息（project_intake.json，含外语文案口播分段预览与关键帧参考链接）。"""

    def __init__(self, project_name: str, intake: dict, parent=None, *, config_manager=None):
        super().__init__(parent)
        self.project_name = project_name
        self.config_manager = config_manager or getattr(parent, "config_manager", None)
        self.result_intake: dict = dict(intake or {})
        self.setWindowTitle(f"📝 项目导入信息 — {project_name}")
        self.resize(660, 560)

        root = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(8)

        self.txt_code = QLineEdit(str(self.result_intake.get("task_code") or ""))
        self.txt_mgr = QLineEdit(str(self.result_intake.get("manager") or ""))
        self.txt_url = QLineEdit(str(self.result_intake.get("ref_url") or ""))
        self.txt_ref_local = QLineEdit(str(self.result_intake.get("ref_video_path") or ""))
        self.txt_ref_local.setPlaceholderText("自动预下载后落盘至 01_剧本与分镜/ref_video.mp4")

        self.txt_zh = QPlainTextEdit(str(self.result_intake.get("chinese_script") or ""))
        self.txt_zh.setMaximumHeight(64)
        self.txt_zh.setPlaceholderText("可选（仅作备查，AI 口播制作时可忽略）")

        self.txt_foreign = QPlainTextEdit(str(self.result_intake.get("foreign_script") or ""))
        self.txt_foreign.setMinimumHeight(82)
        self.txt_foreign.setPlaceholderText("填写后，结尾口播将严格一字不差使用此原文，并按 FlowCue 口播设置自动分段...")
        self.txt_foreign.textChanged.connect(self._refresh_oral_preview)

        self.lbl_oral_preview = QLabel("")
        self.lbl_oral_preview.setWordWrap(True)
        self.lbl_oral_preview.setStyleSheet("font-size: 11px; color: #0F766E; font-weight: bold;")

        self.txt_note = QPlainTextEdit(str(self.result_intake.get("boss_note") or ""))
        self.txt_note.setMinimumHeight(82)

        self.txt_keyframe_url = QLineEdit(str(self.result_intake.get("keyframe_ref_url") or ""))
        self.txt_keyframe_url.setPlaceholderText("用户截取的关键帧参考链接（如 Google Drive 文件夹链接），将作为参考发给 Antigravity")

        form.addRow("任务编号:", self.txt_code)
        form.addRow("管理员:", self.txt_mgr)
        form.addRow("参考视频链接:", self.txt_url)
        form.addRow("本地参考视频:", self.txt_ref_local)
        form.addRow("中文文案(忽略):", self.txt_zh)
        form.addRow("外语文案(口播):", self.txt_foreign)
        form.addRow("口播自动分段:", self.lbl_oral_preview)
        form.addRow("老板备注:", self.txt_note)
        form.addRow("关键帧链接:", self.txt_keyframe_url)
        root.addLayout(form, 1)

        self._refresh_oral_preview()

        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_cancel)
        b_ok = QPushButton("💾 保存信息")
        b_ok.setStyleSheet(
            "background-color: #2563EB; color: white; font-weight: bold; padding: 5px 16px; border-radius: 6px; border: none;"
        )
        b_ok.clicked.connect(self._on_save)
        btns.addWidget(b_ok)
        root.addLayout(btns)

    def _refresh_oral_preview(self):
        self.lbl_oral_preview.setText(
            format_oral_segments_preview(self.txt_foreign.toPlainText(), self.config_manager)
        )

    def _on_save(self):
        foreign_txt = self.txt_foreign.toPlainText().strip()
        oral_segs = segment_oral_script_with_config(foreign_txt, self.config_manager) if foreign_txt else []
        self.result_intake["task_code"] = self.txt_code.text().strip()
        self.result_intake["manager"] = self.txt_mgr.text().strip()
        self.result_intake["ref_url"] = self.txt_url.text().strip()
        self.result_intake["ref_video_path"] = self.txt_ref_local.text().strip()
        self.result_intake["chinese_script"] = self.txt_zh.toPlainText().strip()
        self.result_intake["foreign_script"] = foreign_txt
        self.result_intake["oral_segments"] = oral_segs
        self.result_intake["oral_segment_count"] = len(oral_segs)
        self.result_intake["boss_note"] = self.txt_note.toPlainText().strip()
        self.result_intake["keyframe_ref_url"] = self.txt_keyframe_url.text().strip()
        self.accept()
