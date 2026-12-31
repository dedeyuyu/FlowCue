# -*- coding: utf-8 -*-
"""
🎨 GPT 生图 (https://chatgpt.com/) 项目化双阶段生产与可视化审片返修页签

核心能力（v1.5.0）：
1. 固定单一「总项目根目录 (`projects_root_dir`)」：
   - 大任务 (`project_name`) 对应 `<projects_root_dir>/<project_name>/`
   - 阶段 `assets` -> `02_资产库_Batch1/`
   - 阶段 `keyframes` -> `03_剧情关键帧_Batch2/`
2. 左大任务 + 右双阶段主从联动界面，支持全局并发调度（跨大任务池派发，各归各盘）。
3. 表格内嵌缩略图 / 空缺槽状态，支持右键无损「🔧 移入返修/并重置」与一键打开「🖼️ 看图与返修」工作台。
4. 100% 兼容浏览器分身池、每号上限、按批并发、今日异常账号隔离及分批自动启停 (WaveScheduler)。
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from pathlib import Path

from PyQt6.QtCore import Qt, QSize, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QDesktopServices, QFont, QGuiApplication, QIcon, QImageReader, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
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
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTabBar,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from models.gpt_image_model import (
    ACCOUNT_COOLDOWN_HOURS,
    COMPLETED_ARCHIVE_DIRNAME,
    CrossTaskImageCollisionError,
    DEFAULT_PROJECT_NAME,
    FLOW_IMAGE_MODEL_LABELS,
    GPT_IMAGE_SIZES,
    GPT_STAGE_ASSETS,
    GPT_STAGE_KEYFRAMES,
    GPT_STAGE_LABELS,
    GptImageModel,
    QUOTA_DEFAULT_COOLDOWN_HOURS,
    keyframe_slot_sort_key,
    normalize_gpt_stage,
    normalize_review_status,
    sanitize_project_folder_name,
)
from services.agy_stage_prompts import (
    STAGE_ANALYZE_AND_ASSETS,
    STAGE_ANALYZE_AND_KEYFRAMES,
    STAGE_GENERATE_KEYFRAMES,
    STAGE_PLAN_STORY_VIDEOS,
    STAGE_REWORK_ASSETS,
    STAGE_REWORK_KEYFRAMES,
)
from services.gpt_image_collage import build_gpt_final_prompt, prepare_gpt_upload_files
from services.gpt_project_package import PACKAGE_EXT
from services.thumb_cache import get_image_dims_cached, load_scaled_pixmap_cached
from views.agy_config_dialog import AgyConfigDialog
from views.gpt_four_col_import_dialog import GptFourColImportDialog, GptIntakeEditDialog
from views.gpt_image_review_dialog import GptImageReviewDialog, _ImageLightboxDialog
from views.gpt_package_dialog import ExportGptProjectDialog, ImportGptProjectDialog
from views.story_strategy_dialog import StoryVideoStrategyDialog, format_strategy_summary, normalize_strategy_dict
from views.ui_widgets import CollapsibleLogDrawer

logger = logging.getLogger(__name__)


class _PrepUploadWorker(QThread):
    """后台线程：校验/拼合参考图并构造待派发给插件的任务载荷。"""

    finished_signal = pyqtSignal(dict)

    def __init__(
        self,
        assignments: list[tuple[str, dict, list[dict]]],
        prep_dir: Path,
        collage_over_3: bool,
        batch_settings: dict,
        parent=None,
    ):
        super().__init__(parent)
        self.assignments = assignments
        self.prep_dir = Path(prep_dir)
        self.collage_over_3 = bool(collage_over_3)
        self.batch_settings = dict(batch_settings or {})

    def run(self):
        dispatches: list[dict] = []
        prep_errors: list[tuple[str, str]] = []
        logs: list[str] = []

        for cid, client_info, task_list in self.assignments:
            prepared_payloads: list[dict] = []
            for t in task_list:
                tid = str(t.get("id") or "")
                tname = str(t.get("name") or tid)
                raw_imgs = list(t.get("images") or t.get("image_paths") or [])
                resolved_out = str(t.get("_resolved_output_dir") or t.get("output_dir") or "").strip()
                if resolved_out:
                    try:
                        Path(resolved_out).mkdir(parents=True, exist_ok=True)
                    except Exception:
                        pass
                try:
                    upload_files, was_collaged, ref_legend = prepare_gpt_upload_files(
                        raw_imgs,
                        self.prep_dir / tid,
                        tid,
                        auto_collage_over_3=self.collage_over_3,
                    )
                    upload_paths = [str(p) for p in upload_files]
                    final_prompt = build_gpt_final_prompt(
                        str(t.get("prompt") or ""),
                        size=str(t.get("size") or ""),
                        ref_legend=ref_legend,
                        used_collage=was_collaged,
                    )
                    if was_collaged:
                        logs.append(f"🧩 [{tname}] {len(raw_imgs)} 张参考图已拼合为 {len(upload_paths)} 张拼图")
                    prepared_payloads.append({
                        "task_id": tid,
                        "name": tname,
                        "slot_label": GptImageModel.get_task_slot_label(t),
                        "project_name": str(t.get("project_name") or DEFAULT_PROJECT_NAME),
                        "stage": normalize_gpt_stage(t.get("stage")),
                        "prompt": str(t.get("prompt") or ""),
                        "final_prompt": final_prompt,
                        "size": str(t.get("size") or ""),
                        "upload_paths": upload_paths,
                        "output_dir": resolved_out,
                    })
                except Exception as exc:
                    err = str(exc)
                    prep_errors.append((tid, err))
                    logs.append(f"❌ [{tname}] 参考图预处理失败: {err}")
            if prepared_payloads:
                dispatches.append({
                    "client_id": cid,
                    "client_info": client_info,
                    "tasks": prepared_payloads,
                })

        self.finished_signal.emit({
            "dispatches": dispatches,
            "prep_errors": prep_errors,
            "logs": logs,
            "batch_settings": self.batch_settings,
        })


class _GptTaskEditDialog(QDialog):
    """新增 / 编辑单条 GPT 生图任务对话框（支持大任务名与生产阶段选择）。"""

    def __init__(
        self,
        task: dict | None = None,
        *,
        default_project_name: str = DEFAULT_PROJECT_NAME,
        default_stage: str = GPT_STAGE_ASSETS,
        project_choices: list[str] | None = None,
        default_output_dir: str = "",
        parent=None,
    ):
        super().__init__(parent)
        t = dict(task or {})
        self._orig_task = t
        self._allow_empty_prompt = bool(t.get("is_insert_slot")) or (bool(task) and not str(t.get("prompt") or "").strip())
        self._show_insert_meta = bool(
            t.get("is_insert_slot")
            or t.get("insert_id")
            or t.get("insert_note")
            or t.get("insert_after_name")
            or t.get("insert_before_name")
        )
        if not task:
            self.setWindowTitle("➕ 添加 GPT 生图任务")
        elif self._allow_empty_prompt and not str(t.get("prompt") or "").strip():
            self.setWindowTitle("✏️ 填写空位描述词与参考图")
        else:
            self.setWindowTitle("✏️ 编辑 GPT 生图任务")
        self.setMinimumWidth(540)

        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        if self._show_insert_meta:
            a_nm = str(t.get("insert_after_name") or "").strip()
            b_nm = str(t.get("insert_before_name") or "").strip()
            if a_nm and b_nm:
                pos_s = f"插在「{a_nm}」与「{b_nm}」之间"
            elif a_nm:
                pos_s = f"插在「{a_nm}」之后"
            elif b_nm:
                pos_s = f"插在「{b_nm}」之前"
            else:
                pos_s = "新增预留空位"
            banner = QLabel(f"➕ 当前为预留补插空位（{pos_s}）。填写描述词后即可点击「🚀 开始」一键生图。")
            banner.setWordWrap(True)
            banner.setStyleSheet(
                "background:#F5F3FF;color:#5B21B6;border:1px solid #C4B5FD;"
                "border-radius:5px;padding:6px 10px;font-weight:bold;font-size:11px;"
            )
            lay.addWidget(banner)
        form = QFormLayout()
        form.setSpacing(6)

        self.combo_project = QComboBox()
        self.combo_project.setEditable(True)
        choices = list(dict.fromkeys([c for c in (project_choices or []) if c] + [default_project_name or DEFAULT_PROJECT_NAME]))
        for c in choices:
            self.combo_project.addItem(c)
        cur_proj = str(t.get("project_name") or default_project_name or DEFAULT_PROJECT_NAME).strip()
        self.combo_project.setCurrentText(cur_proj)
        form.addRow("所属大任务:", self.combo_project)

        self.combo_stage = QComboBox()
        self.combo_stage.addItem(GPT_STAGE_LABELS[GPT_STAGE_ASSETS], GPT_STAGE_ASSETS)
        self.combo_stage.addItem(GPT_STAGE_LABELS[GPT_STAGE_KEYFRAMES], GPT_STAGE_KEYFRAMES)
        cur_stage = normalize_gpt_stage(t.get("stage") or default_stage)
        sidx = self.combo_stage.findData(cur_stage)
        if sidx >= 0:
            self.combo_stage.setCurrentIndex(sidx)
        form.addRow("生产阶段:", self.combo_stage)

        self.edt_name = QLineEdit(str(t.get("name") or ""))
        self.edt_name.setPlaceholderText("例如：A1_主角绿幕四视图 或 B1_教堂外景（必填，用于输出文件名）")
        form.addRow("任务名称*:", self.edt_name)

        self.combo_size = QComboBox()
        self.combo_size.setEditable(True)
        for s in GPT_IMAGE_SIZES:
            self.combo_size.addItem(s or "默认 (不追加尺寸)", s)
        cur_size = str(t.get("size") or "").strip()
        if cur_size:
            idx = self.combo_size.findData(cur_size)
            if idx >= 0:
                self.combo_size.setCurrentIndex(idx)
            else:
                self.combo_size.setEditText(cur_size)
        form.addRow("尺寸比例:", self.combo_size)

        self.edt_out_dir = QLineEdit(str(t.get("output_dir") or default_output_dir or ""))
        self.edt_out_dir.setPlaceholderText("留空则自动按「大任务 + 阶段」路由保存（推荐留空）")
        out_row = QHBoxLayout()
        out_row.addWidget(self.edt_out_dir, 1)
        b_out = QPushButton("📂 选择")
        b_out.clicked.connect(self._pick_out_dir)
        out_row.addWidget(b_out)
        form.addRow("自定义目录:", out_row)

        self.edt_insert_note: QLineEdit | None = None
        if self._show_insert_meta:
            self.edt_insert_note = QLineEdit(str(t.get("insert_note") or ""))
            self.edt_insert_note.setPlaceholderText("填写/补充此空位画面或镜头要求（与看图台备注同步）")
            form.addRow("补插备注:", self.edt_insert_note)

        lay.addLayout(form)

        prompt_hdr = (
            "描述词 / 提示词（可先留空保留空位；填词后立即可一键生图）:"
            if self._allow_empty_prompt
            else "描述词 / 提示词*:"
        )
        lay.addWidget(QLabel(prompt_hdr))
        self.txt_prompt = QTextEdit()
        self.txt_prompt.setMinimumHeight(110)
        self.txt_prompt.setPlainText(str(t.get("prompt") or ""))
        self.txt_prompt.setPlaceholderText("输入发送给 ChatGPT 的画面描述词...")
        lay.addWidget(self.txt_prompt)

        img_hdr = QHBoxLayout()
        img_hdr.addWidget(QLabel("参考图片（可为空，支持多张；超过 3 张按选项自动拼图）:"))
        img_hdr.addStretch()
        b_add_img = QPushButton("➕ 添加图片")
        b_add_img.clicked.connect(self._pick_images)
        b_rm_img = QPushButton("🗑️ 移除")
        b_rm_img.clicked.connect(self._remove_selected_images)
        b_clr_img = QPushButton("🧹 清空")
        b_clr_img.clicked.connect(lambda: self.list_images.clear())
        img_hdr.addWidget(b_add_img)
        img_hdr.addWidget(b_rm_img)
        img_hdr.addWidget(b_clr_img)
        lay.addLayout(img_hdr)

        self.list_images = QListWidget()
        self.list_images.setMaximumHeight(110)
        for p in (t.get("images") or t.get("image_paths") or []):
            if str(p).strip():
                self.list_images.addItem(str(p).strip())
        lay.addWidget(self.list_images)

        btns = QHBoxLayout()
        btns.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        b_ok = QPushButton("✅ 保存")
        b_ok.setStyleSheet("background:#0F766E;color:#fff;font-weight:bold;padding:6px 16px;border-radius:5px;border:none;")
        b_ok.clicked.connect(self._on_accept)
        btns.addWidget(b_cancel)
        btns.addWidget(b_ok)
        lay.addLayout(btns)

    def _pick_out_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择单条任务自定义保存目录", self.edt_out_dir.text().strip())
        if d:
            self.edt_out_dir.setText(d)

    def _pick_images(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "选择参考图片（可多选）",
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp *.gif);;All Files (*)",
        )
        for p in paths:
            if p:
                self.list_images.addItem(p)

    def _remove_selected_images(self):
        for it in self.list_images.selectedItems():
            self.list_images.takeItem(self.list_images.row(it))

    def _on_accept(self):
        if not self.edt_name.text().strip():
            QMessageBox.warning(self, "提示", "任务名称不能为空。")
            return
        if not self.txt_prompt.toPlainText().strip() and not self._allow_empty_prompt:
            QMessageBox.warning(self, "提示", "描述词不能为空。")
            return
        self.accept()

    def values(self) -> dict:
        size_data = self.combo_size.currentData()
        size_txt = self.combo_size.currentText().strip()
        if size_txt.startswith("默认"):
            size_val = ""
        elif size_data is not None and size_txt == str(size_data):
            size_val = str(size_data)
        else:
            size_val = size_txt
        imgs = [self.list_images.item(i).text().strip() for i in range(self.list_images.count())]
        out = {
            "project_name": self.combo_project.currentText().strip() or DEFAULT_PROJECT_NAME,
            "stage": self.combo_stage.currentData() or GPT_STAGE_ASSETS,
            "name": self.edt_name.text().strip(),
            "prompt": self.txt_prompt.toPlainText().strip(),
            "size": size_val,
            "images": [x for x in imgs if x],
            "output_dir": self.edt_out_dir.text().strip(),
        }
        if self.edt_insert_note is not None:
            out["insert_note"] = self.edt_insert_note.text().strip()
        return out


class _GptTableImportDialog(QDialog):
    """表格批量导入弹窗：支持 .xlsx / .csv / .tsv 文件与剪贴板粘贴，并可指定默认大任务与阶段。"""

    def __init__(
        self,
        *,
        default_project_name: str = DEFAULT_PROJECT_NAME,
        default_stage: str = GPT_STAGE_ASSETS,
        project_choices: list[str] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle("📥 表格批量导入 GPT 生图任务")
        self.setMinimumSize(720, 500)
        self._parsed_items: list[dict] = []

        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        tip = QLabel(
            "列格式：支持含表头（任务名称、描述词、图片链接、尺寸、大任务、阶段、保存路径）或无表头顺序。\n"
            "• 若表格未指定「大任务 / 阶段」，将自动归入下方默认选定的大任务与阶段。\n"
            "• 多张参考图可用 换行 / 逗号 / 分号 / 竖线(|) 分隔（支持本地路径或 http(s) 图片链接）。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("font-size:11px;color:#0F766E;background:#F0FDFA;padding:8px;border-radius:6px;border:1px solid #99F6E4;")
        lay.addWidget(tip)

        target_row = QHBoxLayout()
        target_row.addWidget(QLabel("默认大任务:"))
        self.combo_project = QComboBox()
        self.combo_project.setEditable(True)
        self.combo_project.setMinimumWidth(200)
        for c in list(dict.fromkeys([c for c in (project_choices or []) if c] + [default_project_name or DEFAULT_PROJECT_NAME])):
            self.combo_project.addItem(c)
        self.combo_project.setCurrentText(default_project_name or DEFAULT_PROJECT_NAME)
        target_row.addWidget(self.combo_project, 1)

        target_row.addWidget(QLabel("默认阶段:"))
        self.combo_stage = QComboBox()
        self.combo_stage.addItem(GPT_STAGE_LABELS[GPT_STAGE_ASSETS], GPT_STAGE_ASSETS)
        self.combo_stage.addItem(GPT_STAGE_LABELS[GPT_STAGE_KEYFRAMES], GPT_STAGE_KEYFRAMES)
        sidx = self.combo_stage.findData(normalize_gpt_stage(default_stage))
        if sidx >= 0:
            self.combo_stage.setCurrentIndex(sidx)
        target_row.addWidget(self.combo_stage)
        lay.addLayout(target_row)

        top = QHBoxLayout()
        b_file = QPushButton("📄 选择表格文件 (.xlsx / .csv / .tsv)")
        b_file.setStyleSheet("background:#2563EB;color:#fff;font-weight:bold;padding:5px 12px;border-radius:4px;border:none;")
        b_file.clicked.connect(self._on_pick_file)
        b_paste = QPushButton("📋 读取剪贴板表格")
        b_paste.setStyleSheet("background:#0F766E;color:#fff;font-weight:bold;padding:5px 12px;border-radius:4px;border:none;")
        b_paste.clicked.connect(self._on_paste_clipboard)
        self.chk_replace = QCheckBox("导入前清空全部任务")
        top.addWidget(b_file)
        top.addWidget(b_paste)
        top.addWidget(self.chk_replace)
        top.addStretch()
        lay.addLayout(top)

        self.txt_raw = QTextEdit()
        self.txt_raw.setMaximumHeight(115)
        self.txt_raw.setPlaceholderText("也可直接在此粘贴 Excel / 表格文本 (Tab 分隔或 CSV)...")
        self.txt_raw.textChanged.connect(self._reparse_text)
        lay.addWidget(self.txt_raw)

        self.lbl_preview = QLabel("待解析：0 条有效任务")
        self.lbl_preview.setStyleSheet("font-weight:bold;color:#374151;")
        lay.addWidget(self.lbl_preview)

        self.tbl_prev = QTableWidget(0, 6)
        self.tbl_prev.setHorizontalHeaderLabels(["任务名称", "所属大任务", "阶段", "描述词", "尺寸", "参考图"])
        self.tbl_prev.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_prev.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_prev.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_prev.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tbl_prev.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_prev.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_prev.verticalHeader().setVisible(False)
        self.tbl_prev.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        lay.addWidget(self.tbl_prev, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        self.b_ok = QPushButton("✅ 确认导入")
        self.b_ok.setStyleSheet("background:#059669;color:#fff;font-weight:bold;padding:6px 18px;border-radius:5px;border:none;")
        self.b_ok.clicked.connect(self._on_accept)
        btns.addWidget(b_cancel)
        btns.addWidget(self.b_ok)
        lay.addLayout(btns)

    def _populate_preview(self, items: list[dict], source_desc: str):
        self._parsed_items = list(items or [])
        self.lbl_preview.setText(f"{source_desc} · 解析到 {len(self._parsed_items)} 条有效任务")
        self.tbl_prev.setRowCount(0)
        def_proj = self.combo_project.currentText().strip() or DEFAULT_PROJECT_NAME
        def_stage = self.combo_stage.currentData() or GPT_STAGE_ASSETS
        for idx, it in enumerate(self._parsed_items[:200]):
            self.tbl_prev.insertRow(idx)
            self.tbl_prev.setItem(idx, 0, QTableWidgetItem(it.get("name") or ""))
            self.tbl_prev.setItem(idx, 1, QTableWidgetItem(it.get("project_name") or def_proj))
            self.tbl_prev.setItem(idx, 2, QTableWidgetItem(normalize_gpt_stage(it.get("stage") or def_stage)))
            p = str(it.get("prompt") or "")
            self.tbl_prev.setItem(idx, 3, QTableWidgetItem(p[:90] + ("…" if len(p) > 90 else "")))
            self.tbl_prev.setItem(idx, 4, QTableWidgetItem(it.get("size") or "默认"))
            imgs = it.get("images") or it.get("image_paths") or []
            self.tbl_prev.setItem(idx, 5, QTableWidgetItem(f"{len(imgs)} 张" if imgs else "无"))

    def _on_pick_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择任务表格",
            "",
            "Tables (*.xlsx *.csv *.tsv *.txt);;All Files (*)",
        )
        if not path:
            return
        try:
            items = GptImageModel.import_from_table_file(path)
            self.txt_raw.blockSignals(True)
            self.txt_raw.setPlainText(f"[已载入文件] {path}")
            self.txt_raw.blockSignals(False)
            self._populate_preview(items, f"文件 {Path(path).name}")
        except Exception as exc:
            QMessageBox.warning(self, "解析失败", f"读取表格失败：{exc}")

    def _on_paste_clipboard(self):
        cb = QGuiApplication.clipboard()
        txt = cb.text() if cb else ""
        if not txt.strip():
            QMessageBox.information(self, "提示", "剪贴板为空，请先在表格软件中复制行数据。")
            return
        self.txt_raw.setPlainText(txt)

    def _reparse_text(self):
        txt = self.txt_raw.toPlainText()
        if txt.startswith("[已载入文件]"):
            return
        try:
            items = GptImageModel.parse_delimited_text(txt)
            self._populate_preview(items, "文本粘贴")
        except Exception as exc:
            self._parsed_items = []
            self.tbl_prev.setRowCount(0)
            self.lbl_preview.setText(f"等待补全必填列：{exc}")

    def _on_accept(self):
        if not self._parsed_items:
            QMessageBox.warning(self, "提示", "尚未解析到任何包含「任务名称」和「描述词」的有效行。")
            return
        self.accept()

    def values(self) -> tuple[list[dict], bool, str, str]:
        return (
            self._parsed_items,
            self.chk_replace.isChecked(),
            self.combo_project.currentText().strip() or DEFAULT_PROJECT_NAME,
            str(self.combo_stage.currentData() or GPT_STAGE_ASSETS),
        )


class GptRunSettingsDialog(QDialog):
    """⚙️ 全自动生图运行参数统一设置弹窗（GPT 实时反馈额度/Pro 分组、Flow 生图参数、连续失败冷却与自动重试）。"""

    def __init__(
        self,
        settings: dict,
        *,
        browser_groups: list[str] | None = None,
        group_counts: dict[str, int] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle("⚙️ 全自动生图参数设置")
        self.setMinimumWidth(520)
        s = dict(settings or {})
        groups = list(browser_groups or [])
        counts = dict(group_counts or {})
        saved_paid = [str(g).strip() for g in (s.get("paid_gpt_groups") or []) if str(g or "").strip()]
        for g in saved_paid:
            if g not in groups:
                groups.append(g)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        # 1) ChatGPT 配额检测与付费 Pro 分组
        grp_quota = QGroupBox("ChatGPT 配额检测与付费 Pro 分组")
        qf = QFormLayout(grp_quota)
        qf.setSpacing(8)

        is_fb = str(s.get("gpt_quota_mode") or "feedback").strip().lower() != "fixed"
        self.chk_feedback_quota = QCheckBox("按 ChatGPT 实时反馈检测额度（推荐，不死记固定次数，无解锁时间默认冷却 24h）")
        self.chk_feedback_quota.setChecked(is_fb)
        qf.addRow("额度检测方式:", self.chk_feedback_quota)

        self.spin_max_per_acc = QSpinBox()
        self.spin_max_per_acc.setRange(1, 20)
        self.spin_max_per_acc.setValue(max(1, min(20, int(s.get("max_tasks_per_account", 3) or 3))))
        self.spin_max_per_acc.setSuffix(" 次/天")
        self.spin_max_per_acc.setEnabled(not is_fb)
        self.chk_feedback_quota.toggled.connect(lambda checked: self.spin_max_per_acc.setEnabled(not checked))
        self.spin_max_per_acc.setToolTip("仅在关闭「实时反馈检测额度」时生效，按固定次数限制普通 ChatGPT 账号每日上限。")
        qf.addRow("固定每日上限:", self.spin_max_per_acc)

        self.list_paid_groups = QListWidget()
        self.list_paid_groups.setMaximumHeight(112)
        self.list_paid_groups.setStyleSheet(
            "QListWidget { border:1px solid #CBD5E1; border-radius:4px; background:#FFFFFF; }"
            "QListWidget::item { padding:3px 6px; }"
        )
        paid_set = set(saved_paid)
        if groups:
            for g in groups:
                cnt = counts.get(g)
                txt = f"👑 {g}（{cnt} 个分身）" if cnt is not None else f"👑 {g}"
                it = QListWidgetItem(txt)
                it.setData(Qt.ItemDataRole.UserRole, g)
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Checked if g in paid_set else Qt.CheckState.Unchecked)
                self.list_paid_groups.addItem(it)
        else:
            empty_it = QListWidgetItem("（暂无浏览器分组，请先在「🌐 浏览器管理」建立付费账号分组）")
            empty_it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list_paid_groups.addItem(empty_it)
        qf.addRow("付费 Pro 无限分组:", self.list_paid_groups)

        lbl_paid_tip = QLabel(
            "💡 勾选的浏览器分组将被识别为「付费 Pro GPT 账号」：无每日 3 次限制、持续不间断生图，且浏览器管理显示金色「G Pro」徽标。"
        )
        lbl_paid_tip.setWordWrap(True)
        lbl_paid_tip.setStyleSheet("font-size:11px;color:#92400E;")
        qf.addRow("", lbl_paid_tip)
        lay.addWidget(grp_quota)

        # 2) 连续失败冷却与自动重试
        grp_retry = QGroupBox("连续失败冷却与失败自动重试")
        rf = QFormLayout(grp_retry)
        rf.setSpacing(8)

        self.spin_max_consec_fails = QSpinBox()
        self.spin_max_consec_fails.setRange(1, 20)
        self.spin_max_consec_fails.setValue(max(1, min(20, int(s.get("max_consecutive_fails", 3) or 3))))
        self.spin_max_consec_fails.setSuffix(" 次连续失败")
        self.spin_max_consec_fails.setToolTip(
            "普通账号因图片违规/超时等连续失败达到此次数后，才停止该浏览器并进入 18h 冷却；成功出图 1 次立即清零计数。"
        )
        rf.addRow("普通号连续失败冷却:", self.spin_max_consec_fails)

        self.spin_pro_max_consec_fails = QSpinBox()
        self.spin_pro_max_consec_fails.setRange(1, 30)
        self.spin_pro_max_consec_fails.setValue(max(1, min(30, int(s.get("pro_max_consecutive_fails", 5) or 5))))
        self.spin_pro_max_consec_fails.setSuffix(" 次连续失败")
        self.spin_pro_max_consec_fails.setToolTip(
            "付费 Pro 账号连续失败达到此次数后，才停止该浏览器并进入 18h 冷却；成功出图 1 次立即清零计数。"
        )
        rf.addRow("付费 Pro 连败冷却:", self.spin_pro_max_consec_fails)

        self.spin_auto_retry_rounds = QSpinBox()
        self.spin_auto_retry_rounds.setRange(0, 10)
        raw_rr = s.get("auto_retry_rounds", 1)
        self.spin_auto_retry_rounds.setValue(max(0, min(10, int(1 if raw_rr is None else raw_rr))))
        self.spin_auto_retry_rounds.setSuffix(" 遍")
        self.spin_auto_retry_rounds.setSpecialValueText("不自动重试 (0 遍)")
        self.spin_auto_retry_rounds.setToolTip(
            "分批全流程跑完后，若仍有失败任务且所选分组仍有可用额度，自动重置失败任务并重跑的遍数（默认 1 遍）。"
        )
        rf.addRow("全流程后失败自动重试:", self.spin_auto_retry_rounds)
        lay.addWidget(grp_retry)

        # 3) 并发与生图选项
        grp_exec = QGroupBox("执行与生图选项")
        ef = QFormLayout(grp_exec)
        ef.setSpacing(6)

        self.spin_batch_concurrency = QSpinBox()
        self.spin_batch_concurrency.setRange(1, 20)
        self.spin_batch_concurrency.setValue(max(1, min(20, int(s.get("batch_concurrency", 3) or 3))))
        self.spin_batch_concurrency.setSuffix(" 个/批")
        self.spin_batch_concurrency.setToolTip("点击「🚀 全局开始」手动运行时每批并行的浏览器数量（分批启停以弹窗每批数为准）。")
        ef.addRow("手动全局开始并发:", self.spin_batch_concurrency)

        self.spin_task_timeout = QSpinBox()
        self.spin_task_timeout.setRange(60, 1200)
        self.spin_task_timeout.setSingleStep(30)
        self.spin_task_timeout.setValue(max(60, min(1200, int(s.get("task_timeout_sec", 300) or 300))))
        self.spin_task_timeout.setSuffix(" 秒")
        ef.addRow("单任务出图超时:", self.spin_task_timeout)

        self.spin_upload_timeout = QSpinBox()
        self.spin_upload_timeout.setRange(30, 900)
        self.spin_upload_timeout.setSingleStep(30)
        self.spin_upload_timeout.setValue(max(30, min(900, int(s.get("upload_timeout_sec", 180) or 180))))
        self.spin_upload_timeout.setSuffix(" 秒")
        self.spin_upload_timeout.setToolTip(
            "上传参考图阶段最长等待图片传完的时间（默认 180 秒 / 3 分钟）；网络较慢时可调大。\n"
            "图片传完后会立刻填写提示词并发送，不会空等。"
        )
        ef.addRow("参考图上传等待上限:", self.spin_upload_timeout)

        self.spin_image_load_grace = QSpinBox()
        self.spin_image_load_grace.setRange(10, 300)
        self.spin_image_load_grace.setSingleStep(10)
        self.spin_image_load_grace.setValue(max(10, min(300, int(s.get("image_load_grace_sec", 45) or 45))))
        self.spin_image_load_grace.setSuffix(" 秒")
        self.spin_image_load_grace.setToolTip(
            "ChatGPT 出现文字回复后，触发「请不要只回复文字」自动补发前等待成品图加载完成的缓冲时间（默认 45 秒；慢网可调大）。\n"
            "若已检测到「图片生成成功」或图片卡片会自动延长至 ≥90 秒，图片加载完毕后立刻收图。"
        )
        ef.addRow("成图加载等待(防误补发):", self.spin_image_load_grace)

        self.chk_collage_over_3 = QCheckBox("单条任务参考图超过 3 张时自动横向拼合带序号文字头")
        self.chk_collage_over_3.setChecked(bool(s.get("auto_collage_over_3", True)))
        ef.addRow("", self.chk_collage_over_3)

        self.chk_auto_nudge = QCheckBox("当 ChatGPT 仅回复文字未出图时自动补发一次生图指令")
        self.chk_auto_nudge.setChecked(bool(s.get("auto_nudge", True)))
        ef.addRow("", self.chk_auto_nudge)

        self.chk_web_search = QCheckBox("发送描述词前同步启用 ChatGPT 网页搜索工具")
        self.chk_web_search.setChecked(bool(s.get("web_search", False)))
        ef.addRow("", self.chk_web_search)
        lay.addWidget(grp_exec)

        # 4) Google Flow 生图参数
        grp_flow = QGroupBox("Google Flow 生图参数（图片模式 · 0 点数生图）")
        ff = QFormLayout(grp_flow)
        ff.setSpacing(6)
        self.combo_flow_img_model = QComboBox()
        for mid, mlbl in FLOW_IMAGE_MODEL_LABELS.items():
            self.combo_flow_img_model.addItem(mlbl, mid)
        fi_idx = self.combo_flow_img_model.findData(str(s.get("flow_image_model") or "nano_banana_3"))
        self.combo_flow_img_model.setCurrentIndex(fi_idx if fi_idx >= 0 else 0)
        ff.addRow("Flow 图片模型:", self.combo_flow_img_model)

        self.combo_flow_img_res = QComboBox()
        self.combo_flow_img_res.addItems(["2K", "1K"])
        r_idx = self.combo_flow_img_res.findText(str(s.get("flow_image_resolution") or "2K"))
        if r_idx >= 0:
            self.combo_flow_img_res.setCurrentIndex(r_idx)
        ff.addRow("图片分辨率:", self.combo_flow_img_res)

        self.combo_flow_img_thinking = QComboBox()
        self.combo_flow_img_thinking.addItems(["中", "低", "高"])
        t_idx = self.combo_flow_img_thinking.findText(str(s.get("flow_image_thinking") or "中"))
        if t_idx >= 0:
            self.combo_flow_img_thinking.setCurrentIndex(t_idx)
        ff.addRow("思考等级:", self.combo_flow_img_thinking)
        lay.addWidget(grp_flow)

        bot = QHBoxLayout()
        bot.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        b_ok = QPushButton("💾 保存设置")
        b_ok.setStyleSheet(
            "background:#059669;color:#FFFFFF;font-weight:bold;padding:6px 18px;border-radius:5px;border:none;"
        )
        b_ok.clicked.connect(self.accept)
        bot.addWidget(b_cancel)
        bot.addWidget(b_ok)
        lay.addLayout(bot)

    def values(self) -> dict:
        self.spin_max_per_acc.interpretText()
        self.spin_max_consec_fails.interpretText()
        self.spin_pro_max_consec_fails.interpretText()
        self.spin_auto_retry_rounds.interpretText()
        self.spin_batch_concurrency.interpretText()
        self.spin_task_timeout.interpretText()
        self.spin_upload_timeout.interpretText()
        self.spin_image_load_grace.interpretText()
        paid: list[str] = []
        for i in range(self.list_paid_groups.count()):
            it = self.list_paid_groups.item(i)
            g = str(it.data(Qt.ItemDataRole.UserRole) or "").strip()
            if g and it.checkState() == Qt.CheckState.Checked:
                paid.append(g)
        return {
            "gpt_quota_mode": "feedback" if self.chk_feedback_quota.isChecked() else "fixed",
            "max_tasks_per_account": int(self.spin_max_per_acc.value()),
            "paid_gpt_groups": paid,
            "max_consecutive_fails": int(self.spin_max_consec_fails.value()),
            "pro_max_consecutive_fails": int(self.spin_pro_max_consec_fails.value()),
            "auto_retry_rounds": int(self.spin_auto_retry_rounds.value()),
            "batch_concurrency": int(self.spin_batch_concurrency.value()),
            "task_timeout_sec": int(self.spin_task_timeout.value()),
            "upload_timeout_sec": int(self.spin_upload_timeout.value()),
            "image_load_grace_sec": int(self.spin_image_load_grace.value()),
            "auto_collage_over_3": bool(self.chk_collage_over_3.isChecked()),
            "auto_nudge": bool(self.chk_auto_nudge.isChecked()),
            "web_search": bool(self.chk_web_search.isChecked()),
            "flow_image_model": str(self.combo_flow_img_model.currentData() or "nano_banana_3"),
            "flow_image_resolution": self.combo_flow_img_res.currentText() or "2K",
            "flow_image_thinking": self.combo_flow_img_thinking.currentText() or "中",
        }


class GptAllocationPlanDialog(QDialog):
    """📋 GPT 生图分配预览与顺序执行确认弹窗（清晰查看每个浏览器依次领到的占位小任务）。"""

    def __init__(self, plan: dict, *, scope_label: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("📋 GPT 生图分配任务预览")
        self.setMinimumSize(700, 440)
        self.resize(780, 520)
        self._action: str = ""
        self._plan = dict(plan or {})

        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        lay.setContentsMargins(10, 10, 10, 10)

        tot_slots = int(self._plan.get("total_slots") or 0)
        done_cnt = int(self._plan.get("completed_total") or 0)
        dup_cnt = int(self._plan.get("completed_duplicate") or 0)
        pend_cnt = int(self._plan.get("pending_count") or 0)
        fail_cnt = int(self._plan.get("failed_count") or 0)
        assign_total = int(self._plan.get("assigned_task_count") or 0)
        overflow_cnt = int(self._plan.get("unassigned_overflow_count") or 0)
        stats = self._plan.get("browser_stats") or {}

        dup_note = f"（含 ⚠️ 重复多图 {dup_cnt}）" if dup_cnt > 0 else ""
        hdr = QLabel(
            f"📌 范围：{scope_label or self._plan.get('scope') or '全局'}  ·  "
            f"固定占位 {tot_slots} | ✅ 已完成 {done_cnt}{dup_note} | ⏳ 待生成 {pend_cnt} | ❌ 失败 {fail_cnt}"
        )
        hdr.setWordWrap(True)
        hdr.setStyleSheet(
            "font-weight:bold;font-size:12px;color:#0F172A;background:#F1F5F9;"
            "border:1px solid #CBD5E1;border-radius:6px;padding:7px 10px;"
        )
        self.lbl_hdr = hdr
        lay.addWidget(hdr)

        b_summary = QLabel(
            f"🌐 在线浏览器体检：🟢 可派单 {int(self._plan.get('eligible_browsers_count') or 0)} 个  ·  "
            f"🔒 未登录跳过 {int(stats.get('not_logged_in') or 0)} 个  ·  "
            f"⛔ 冷却中 {int(stats.get('cooldown') or 0)} 个  ·  "
            f"🈵 今日已满 {int(stats.get('quota_done') or 0)} 个  |  "
            f"本轮可立即分配 {assign_total} 条"
            + (f"（剩余 {overflow_cnt} 条将自动排队或改用「🌐 分批」开启更多浏览器）" if overflow_cnt > 0 else "")
        )
        b_summary.setWordWrap(True)
        b_summary.setStyleSheet("font-size:11px;color:#334155;padding:2px 4px;")
        lay.addWidget(b_summary)

        assignments = list(self._plan.get("assignments") or [])
        tbl = QTableWidget(len(assignments), 4)
        tbl.setHorizontalHeaderLabels(["浏览器 / 账号", "今日剩余额度", "本轮分配数", "顺序执行占位队列 (1 → N)"])
        tbl.verticalHeader().setVisible(False)
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        th = tbl.horizontalHeader()
        th.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        tbl.setColumnWidth(0, 175)
        th.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        tbl.setColumnWidth(1, 95)
        th.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        tbl.setColumnWidth(2, 80)
        th.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for r, item in enumerate(assignments):
            cid = str(item.get("client_id") or "")
            email = str(item.get("email") or "")
            disp = f"{cid}\n{email}" if email and email not in cid else cid
            c0 = QTableWidgetItem(disp)
            c0.setToolTip(disp)
            tbl.setItem(r, 0, c0)

            rem = item.get("remaining_quota")
            c1 = QTableWidgetItem("👑 Pro无限" if item.get("is_pro") else f"剩 {rem} 次")
            c1.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            tbl.setItem(r, 1, c1)

            tlist = list(item.get("tasks") or [])
            c2 = QTableWidgetItem(f"{len(tlist)} 条")
            c2.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            tbl.setItem(r, 2, c2)

            q_txt = "  →  ".join(
                f"[{i}] {t.get('slot_label') or t.get('name')}"
                for i, t in enumerate(tlist, start=1)
            )
            c3 = QTableWidgetItem(q_txt or "（空闲）")
            c3.setToolTip("\n".join(f"{i}. {t.get('slot_label') or t.get('name')} ({t.get('project_name')})" for i, t in enumerate(tlist, start=1)))
            tbl.setItem(r, 3, c3)
        self.tbl_plan = tbl
        lay.addWidget(tbl, 1)

        if not assignments:
            tip = QLabel("ℹ️ 当前暂无可分配的在线健康浏览器或待生成占位，可先打开浏览器、勾选「含失败重派」或直接使用「🌐 分批自动启停」。")
            tip.setWordWrap(True)
            tip.setStyleSheet("color:#B45309;font-size:11px;font-weight:bold;")
            lay.addWidget(tip)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        b_run = QPushButton(f"🚀 按此分配立即执行 ({pend_cnt} 待生成)")
        b_run.setEnabled(pend_cnt > 0 and assign_total > 0)
        b_run.setStyleSheet("background:#10A37F;color:#fff;font-weight:bold;padding:6px 12px;border-radius:4px;border:none;")
        b_run.clicked.connect(lambda: self._pick("run_pending"))
        btn_row.addWidget(b_run)

        b_retry_run = QPushButton(f"🔄 含失败一起分配执行 ({pend_cnt + fail_cnt} 条)")
        b_retry_run.setEnabled(fail_cnt > 0 and int(self._plan.get("eligible_browsers_count") or 0) > 0)
        b_retry_run.setStyleSheet("background:#D97706;color:#fff;font-weight:bold;padding:6px 12px;border-radius:4px;border:none;")
        b_retry_run.clicked.connect(lambda: self._pick("run_with_failed"))
        btn_row.addWidget(b_retry_run)

        b_wave = QPushButton("🌐 改用分批自动启停")
        b_wave.setStyleSheet("background:#0D9488;color:#fff;font-weight:bold;padding:6px 12px;border-radius:4px;border:none;")
        b_wave.clicked.connect(lambda: self._pick("run_wave"))
        btn_row.addWidget(b_wave)

        btn_row.addStretch(1)
        b_cancel = QPushButton("关闭")
        b_cancel.clicked.connect(self.reject)
        btn_row.addWidget(b_cancel)
        lay.addLayout(btn_row)

    def _pick(self, act: str):
        self._action = act
        self.accept()

    def chosen_action(self) -> str:
        return self._action


class GptImageTabWidget(QWidget):
    """🎨 GPT 生图项目化双阶段生产与审片页签主控件。"""

    _HARD_ACCOUNT_STOP_REASONS = frozenset({
        "quota_exceeded",
        "upload_quota_exceeded",
        "upload_limit",
        "human_check",
        "logged_out",
        "not_logged_in",
        "auth_expired",
        "consecutive_failures",
        "disconnected",
        "watchdog_timeout",
        "dispatch_failed",
    })
    _SKIP_ONLY_TASK_REASONS = frozenset({
        "content_refusal",
        "message_too_long",
    })
    _ISOLATION_ABORT_REASONS = frozenset({
        "new_chat_failed",
        "prompt_mismatch",
        "cross_task_duplicate_image",
    })
    _IMAGE_ENGINE_OPTIONS = (
        ("🎨 GPT", "gpt"),
        ("🌊 Flow", "flow"),
        ("🎨→🌊 先GPT后Flow", "gpt_then_flow"),
    )
    _RUN_SCOPE_OPTIONS = (
        ("🌐 全局全部", "global_all"),
        ("🎯 当前阶段", "current_stage"),
        ("📌 当前项目", "current_project"),
        ("🟢 全局资产", "global_assets"),
        ("🎬 全局关键帧", "global_keyframes"),
        ("☑️ 勾选项目", "checked_projects"),
    )

    def __init__(self, plugin_server, config_manager=None, main_window=None, parent=None, *, agy_runner=None):
        super().__init__(parent)
        self.plugin_server = plugin_server
        self.config_manager = config_manager
        self.mw = main_window
        self.agy_runner = agy_runner or getattr(main_window, "agy_runner", None)

        data_dir = (
            getattr(config_manager, "workspace_dir", None)
            or getattr(config_manager, "data_dir", None)
            or (Path.home() / ".flowcue")
        )
        self.model = GptImageModel(data_dir)
        self._prep_dir = Path(data_dir) / ".gpt_prep_cache"

        self._checked_ids: set[str] = set()
        self._checked_projects: set[str] = set()
        self._visible_task_ids: list[str] = []
        self._visible_rows: list[dict] = []
        self._current_project_name: str = ""
        self._current_stage: str = GPT_STAGE_ASSETS
        self._project_filter: str = "all"
        self._slot_status_filter: str = "all"
        self._run_only_task_ids: set[str] | None = None

        self._gpt_wave_group: str = str(
            self.model.settings.get("browser_group")
            or self.model.settings.get("wave_browser_group")
            or "__ALL__"
        )
        raw_eng = str(self.model.settings.get("image_engine") or "gpt").strip().lower()
        self._image_engine: str = raw_eng if raw_eng in ("gpt", "flow", "gpt_then_flow") else "gpt"
        self._flow_wave_group: str = str(self.model.settings.get("flow_browser_group") or "Flow分组").strip() or "__ALL__"
        self._active_run_platform: str = "flow" if self._image_engine == "flow" else "chatgpt"
        self._dual_phase: str = "gpt"
        self._dual_flow_started: bool = False
        self._account_consecutive_fails: dict[str, int] = {}
        self._wave_scheduler = None
        self._wave_active: bool = False
        self._rolling_mode: bool = False
        self._wave_scope: str = "global_all"
        self._wave_retry_round: int = 0
        self._wave_max_retry_rounds: int = 1
        self._wave_user_stopped: bool = False
        self._wave_pending_followup_passes: int = 0
        self._manual_lease_owner_id: str = f"gpt_manual_{uuid.uuid4().hex[:8]}"
        self._wave_ready_cids: set[str] = set()
        self._wave_cfg: dict = {}
        self._wave_ready_wait_timer = QTimer(self)
        self._wave_ready_wait_timer.setInterval(1000)
        self._wave_ready_wait_timer.timeout.connect(self._poll_wave_pages_ready)
        self._wave_ready_wait_deadline: float = 0.0
        self._wave_ready_wait_ctx: tuple[int, int] | None = None
        self._rolling_ready_waiting: dict[str, dict] = {}
        self._rolling_dispatchable_cids: set[str] = set()
        self._rolling_retired_cids: set[str] = set()
        self._rolling_retire_meta: dict[str, tuple[str, bool]] = {}
        self._isolation_blocked_cids: set[str] = set()

        self._is_running: bool = False
        self._prep_in_flight: bool = False
        self._active_batches: dict[str, dict] = {}
        self._closed_batch_ids: list[str] = []
        self._watchdog_expired_batch_ids: list[str] = []
        self._saved_batch_task_keys: dict[tuple[str, str], list[str]] = {}
        self._warned_old_ext_cids: set[str] = set()
        self._prep_worker: _PrepUploadWorker | None = None

        self._run_restrict_cids: set[str] | None = None
        self._run_scope: str = "global_all"
        self._run_account_counts: dict[str, int] = {}
        self._run_account_last_seq: dict[str, int] = {}
        self._run_seq_counter: int = 0
        self._run_rr_cursor: int = 0
        self._run_batch_idx: int = 0
        self._run_stop_requested: bool = False
        self._run_done_count: int = 0
        self._run_fail_count: int = 0
        self._stagger_queue: list[dict] = []
        self._stagger_settings: dict = {}
        self._stagger_timer = QTimer(self)
        self._stagger_timer.setSingleShot(True)
        self._stagger_timer.timeout.connect(self._send_next_staggered_dispatch)
        self._batch_watchdog_timer = QTimer(self)
        self._batch_watchdog_timer.setInterval(15000)
        self._batch_watchdog_timer.timeout.connect(self._on_batch_watchdog_tick)

        self._story_projects_cache: list[dict] = []
        self._story_projects_cache_root: str = ""
        self._story_projects_cache_at: float = 0.0
        self._ai_list_refresh_timer = QTimer(self)
        self._ai_list_refresh_timer.setSingleShot(True)
        self._ai_list_refresh_timer.setInterval(150)
        self._ai_list_refresh_timer.timeout.connect(self._on_ai_list_refresh_timeout)

        self._init_ui()
        self._connect_signals()
        self._connect_agy_signals()
        self._load_settings_to_ui()
        self.model.sync_insert_slots_to_tasks()
        self.refresh_all()
        self._refresh_online_badge()
        self._refresh_ai_pipeline_bar()

    @staticmethod
    def _btn(text: str, bg: str, hover: str) -> QPushButton:
        b = QPushButton(text)
        b.setStyleSheet(
            f"QPushButton {{ background-color:{bg}; color:#FFFFFF; font-weight:bold; "
            f"padding:4px 6px; border-radius:4px; font-size:11px; border:none; }}"
            f"QPushButton:hover {{ background-color:{hover}; }}"
            f"QPushButton:disabled {{ background-color:#9CA3AF; }}"
        )
        return b

    def _init_ui(self):
        self.setAcceptDrops(True)
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(5)

        # ── 精简单行主工具栏（总根目录与高级参数已收归「⚙️ 统一设置中心」，低频操作收进「🧰 更多 ▾」）──
        top_bar = QHBoxLayout()
        top_bar.setSpacing(4)

        self.btn_four_col_import = self._btn("📥 导入", "#4F46E5", "#4338CA")
        self.btn_four_col_import.setToolTip("默认 7 列表格导入（编号 | 管理员 | 参考链接 | 中文文案 | 外语文案 | 老板备注 | 关键帧链接），支持自定义列顺序并一键启动 AI 分析")
        self.btn_four_col_import.clicked.connect(self.on_four_col_import)
        top_bar.addWidget(self.btn_four_col_import)

        self.btn_review_center = self._btn("🖼️ 看图返修", "#7C3AED", "#6D28D9")
        self.btn_review_center.setToolTip("打开独立可视化审片工作台：大图查看、填写返修意见、无损归档返修、一键复制返修清单")
        self.btn_review_center.clicked.connect(self.on_open_review_dialog)
        top_bar.addWidget(self.btn_review_center)

        self.combo_image_engine = QComboBox()
        self.combo_image_engine.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_image_engine.setMinimumContentsLength(4)
        self.combo_image_engine.setMinimumWidth(78)
        self.combo_image_engine.setMaximumWidth(122)
        for lbl, val in self._IMAGE_ENGINE_OPTIONS:
            self.combo_image_engine.addItem(lbl, val)
        self.combo_image_engine.view().setMinimumWidth(165)
        self.combo_image_engine.view().setTextElideMode(Qt.TextElideMode.ElideNone)
        self.combo_image_engine.setToolTip(
            "选择全自动生图引擎：\n"
            "• 🎨 GPT：使用 ChatGPT 自动生图（默认实时反馈检测额度，无解锁时间冷却 24h）\n"
            "• 🌊 Flow：使用 Google Flow 图片模式生图（Nano Banana 0 点数生图）\n"
            "• 🎨→🌊 先GPT后Flow：先跑完可用 ChatGPT 账号，剩余待生成任务自动接力切至 Flow 生图"
        )
        self.combo_image_engine.currentIndexChanged.connect(self._on_image_engine_changed)
        top_bar.addWidget(self.combo_image_engine)

        top_bar.addWidget(QLabel("范围:"))
        self.combo_run_scope = QComboBox()
        self.combo_run_scope.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_run_scope.setMinimumContentsLength(4)
        self.combo_run_scope.setMinimumWidth(78)
        self.combo_run_scope.setMaximumWidth(114)
        for lbl, val in self._RUN_SCOPE_OPTIONS:
            self.combo_run_scope.addItem(lbl, val)
        self.combo_run_scope.view().setMinimumWidth(175)
        self.combo_run_scope.view().setTextElideMode(Qt.TextElideMode.ElideNone)
        self.combo_run_scope.setToolTip("选择开始生图时的调度范围（支持跨所有大任务并行生产并各自落盘）")
        self.combo_run_scope.currentIndexChanged.connect(self._save_ui_settings)
        top_bar.addWidget(self.combo_run_scope)

        self.lbl_primary_group = QLabel("分组:")
        top_bar.addWidget(self.lbl_primary_group)
        self.combo_browser_group = QComboBox()
        self.combo_browser_group.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_browser_group.setMinimumContentsLength(4)
        self.combo_browser_group.setMinimumWidth(78)
        self.combo_browser_group.setMaximumWidth(116)
        self.combo_browser_group.view().setMinimumWidth(190)
        self.combo_browser_group.view().setTextElideMode(Qt.TextElideMode.ElideNone)
        self.combo_browser_group.currentIndexChanged.connect(self._on_browser_group_changed)
        top_bar.addWidget(self.combo_browser_group)

        self.lbl_flow_group = QLabel("Flow:")
        top_bar.addWidget(self.lbl_flow_group)
        self.combo_flow_browser_group = QComboBox()
        self.combo_flow_browser_group.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_flow_browser_group.setMinimumContentsLength(4)
        self.combo_flow_browser_group.setMinimumWidth(72)
        self.combo_flow_browser_group.setMaximumWidth(104)
        self.combo_flow_browser_group.view().setMinimumWidth(190)
        self.combo_flow_browser_group.view().setTextElideMode(Qt.TextElideMode.ElideNone)
        self.combo_flow_browser_group.setToolTip("双引擎「先 GPT 后 Flow」模式下，GPT 跑完后自动接力使用的 Flow 浏览器分组")
        self.combo_flow_browser_group.currentIndexChanged.connect(self._on_flow_browser_group_changed)
        top_bar.addWidget(self.combo_flow_browser_group)
        self.lbl_flow_group.setVisible(False)
        self.combo_flow_browser_group.setVisible(False)

        self.btn_start = self._btn("🚀 开始", "#10A37F", "#0E8A6D")
        self.btn_start.setToolTip("按所选引擎与范围直接向在线健康浏览器开始顺序生成")
        self.btn_start.clicked.connect(lambda: self.on_start_run())
        top_bar.addWidget(self.btn_start)

        self.btn_wave = self._btn("🌐 分批", "#0D9488", "#0F766E")
        self.btn_wave.setToolTip("分批自动启停：按所选引擎（GPT / Flow / 先GPT后Flow）调度分组内可用账号并支持失败自动重试")
        self.btn_wave.clicked.connect(self.on_gpt_wave_start)
        top_bar.addWidget(self.btn_wave)

        self.btn_stop = self._btn("⏹ 停止", "#E11D48", "#BE123C")
        self.btn_stop.setToolTip("立即停止当前全局生图或分批启停任务")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.on_stop_run)
        top_bar.addWidget(self.btn_stop)

        top_bar.addStretch(1)

        self.btn_refresh_projects = self._btn("🔄 刷新", "#0284C7", "#0369A1")
        self.btn_refresh_projects.setToolTip("同步总根目录磁盘大任务与各阶段图片落盘/空槽状态")
        self.btn_refresh_projects.clicked.connect(self.on_refresh_projects)
        top_bar.addWidget(self.btn_refresh_projects)

        self.btn_run_settings = self._btn("⚙️", "#475569", "#334155")
        self.btn_run_settings.setToolTip("打开「统一设置中心 → 全自动生图参数」（GPT 反馈额度与 Flow 图片模型设置）")
        self.btn_run_settings.clicked.connect(self._open_unified_gpt_settings)
        top_bar.addWidget(self.btn_run_settings)

        self.btn_gpt_more = self._btn("🧰 更多 ▾", "#64748B", "#475569")
        gpt_more_menu = QMenu(self.btn_gpt_more)
        gpt_more_menu.addAction("➕ 新建空大任务").triggered.connect(self.on_create_project)
        gpt_more_menu.addAction("📤 导出交接工程 (.fcproj)...").triggered.connect(self.on_export_project_package)
        gpt_more_menu.addAction("📥 导入交接工程 (.fcproj)...").triggered.connect(self.on_import_project_package)
        gpt_more_menu.addAction("📂 选择总根目录...").triggered.connect(self.on_select_output_dir)
        gpt_more_menu.addAction("📁 打开总根目录").triggered.connect(self.on_open_output_dir)
        gpt_more_menu.addAction("📂 打开当前阶段目录").triggered.connect(self._on_open_current_stage_dir)
        gpt_more_menu.addSeparator()
        gpt_more_menu.addAction("📋 预览浏览器分配队列").triggered.connect(self.on_open_allocation_plan)
        gpt_more_menu.addAction("⚙️ 全自动生图参数弹窗（旧版直达）").triggered.connect(self.on_open_run_settings)
        gpt_more_menu.addAction("🧹 清除今日账号异常冷却").triggered.connect(self.on_clear_today_anomalies)
        gpt_more_menu.addSeparator()
        gpt_more_menu.addAction("➕ 插入空位（当前阶段）").triggered.connect(lambda: self.on_insert_empty_slot())
        gpt_more_menu.addAction("➕ 手工添加单条占位").triggered.connect(self.on_add_task)
        gpt_more_menu.addAction("📥 旧表格导入 (.xlsx/.tsv)").triggered.connect(self.on_import_table)
        gpt_more_menu.addAction("✏️ 编辑选中占位").triggered.connect(self.on_edit_selected)
        gpt_more_menu.addAction("🗑️ 删除选中占位").triggered.connect(self.on_delete_selected)
        gpt_more_menu.addAction("🔧 选中项移入返修").triggered.connect(self.on_rework_selected)
        gpt_more_menu.addAction("📋 复制返修汇总清单").triggered.connect(self.on_copy_rework_brief)
        self.btn_gpt_more.setMenu(gpt_more_menu)
        top_bar.addWidget(self.btn_gpt_more)
        root.addLayout(top_bar)

        # 内部隐藏同步/向后兼容控件（不占用顶栏宽度，保持代码与测试 100% 兼容）
        self._legacy_controls_holder = QWidget(self)
        self._legacy_controls_holder.hide()

        self.edt_projects_root = QLineEdit(self._legacy_controls_holder)
        self.edt_projects_root.editingFinished.connect(self._on_projects_root_edited)
        self.edt_output_dir = self.edt_projects_root

        self.btn_pick_out = self._btn("📂 选根目录", "#2563EB", "#1D4ED8")
        self.btn_pick_out.setParent(self._legacy_controls_holder)
        self.btn_pick_out.clicked.connect(self.on_select_output_dir)

        self.btn_open_out = self._btn("📁 打开", "#64748B", "#475569")
        self.btn_open_out.setParent(self._legacy_controls_holder)
        self.btn_open_out.clicked.connect(self.on_open_output_dir)

        self.btn_new_project = self._btn("➕ 新建", "#059669", "#047857")
        self.btn_new_project.setParent(self._legacy_controls_holder)
        self.btn_new_project.clicked.connect(self.on_create_project)

        self.lbl_run_params_summary = QLabel("", self._legacy_controls_holder)
        self.btn_allocate_plan = self._btn("📋 分配", "#2563EB", "#1D4ED8")
        self.btn_allocate_plan.setParent(self._legacy_controls_holder)
        self.btn_allocate_plan.clicked.connect(self.on_open_allocation_plan)

        self.chk_feedback_quota = QCheckBox(self._legacy_controls_holder)
        self.chk_feedback_quota.setChecked(True)
        self.chk_feedback_quota.toggled.connect(self._save_ui_settings)

        self.spin_max_per_acc = QSpinBox(self._legacy_controls_holder)
        self.spin_max_per_acc.setRange(1, 20)
        self.spin_max_per_acc.setValue(3)
        self.spin_max_per_acc.valueChanged.connect(self._save_ui_settings)

        self.spin_batch_concurrency = QSpinBox(self._legacy_controls_holder)
        self.spin_batch_concurrency.setRange(1, 20)
        self.spin_batch_concurrency.setValue(3)
        self.spin_batch_concurrency.valueChanged.connect(self._save_ui_settings)

        self.spin_max_consec_fails = QSpinBox(self._legacy_controls_holder)
        self.spin_max_consec_fails.setRange(1, 20)
        self.spin_max_consec_fails.setValue(3)
        self.spin_max_consec_fails.valueChanged.connect(self._save_ui_settings)

        self.chk_collage_over_3 = QCheckBox(self._legacy_controls_holder)
        self.chk_collage_over_3.setChecked(True)
        self.chk_collage_over_3.toggled.connect(self._save_ui_settings)

        self.chk_auto_nudge = QCheckBox(self._legacy_controls_holder)
        self.chk_auto_nudge.setChecked(True)
        self.chk_auto_nudge.toggled.connect(self._save_ui_settings)

        self.chk_web_search = QCheckBox(self._legacy_controls_holder)
        self.chk_web_search.setChecked(False)
        self.chk_web_search.toggled.connect(self._save_ui_settings)

        self.btn_open_stage_dir = self._btn("📂 阶段目录", "#64748B", "#475569")
        self.btn_open_stage_dir.setParent(self._legacy_controls_holder)
        self.btn_open_stage_dir.clicked.connect(self._on_open_current_stage_dir)

        self.btn_add = self._btn("➕ 添加", "#059669", "#047857")
        self.btn_add.setParent(self._legacy_controls_holder)
        self.btn_add.clicked.connect(self.on_add_task)

        self.btn_import = self._btn("📥 导入", "#7C3AED", "#6D28D9")
        self.btn_import.setParent(self._legacy_controls_holder)
        self.btn_import.clicked.connect(self.on_import_table)

        self.btn_edit = self._btn("✏️ 编辑", "#0284C7", "#0369A1")
        self.btn_edit.setParent(self._legacy_controls_holder)
        self.btn_edit.clicked.connect(self.on_edit_selected)

        self.btn_delete = self._btn("🗑️ 删除", "#DC2626", "#B91C1C")
        self.btn_delete.setParent(self._legacy_controls_holder)
        self.btn_delete.clicked.connect(self.on_delete_selected)

        self.btn_rework_selected = self._btn("🔧 移入返修", "#EA580C", "#C2410C")
        self.btn_rework_selected.setParent(self._legacy_controls_holder)
        self.btn_rework_selected.clicked.connect(self.on_rework_selected)

        self.btn_stage_review = self._btn("🖼️ 本阶段审片", "#0D9488", "#0F766E")
        self.btn_stage_review.setParent(self._legacy_controls_holder)
        self.btn_stage_review.clicked.connect(self.on_open_review_dialog)

        self.btn_copy_rework = self._btn("📋 复制返修", "#4338CA", "#3730A3")
        self.btn_copy_rework.setParent(self._legacy_controls_holder)
        self.btn_copy_rework.clicked.connect(self.on_copy_rework_brief)

        self.chk_only_reworked_new = QCheckBox("✨返修新图", self._legacy_controls_holder)
        self.chk_only_reworked_new.toggled.connect(lambda _chk: self.refresh_table())

        self.lbl_stage_dir = QLabel("", self._legacy_controls_holder)
        self.lbl_ai_job_status = QLabel("Antigravity 就绪", self._legacy_controls_holder)
        self.btn_ai_monitor = self._btn("📋 AI队列", "#6366F1", "#4F46E5")
        self.btn_ai_monitor.setParent(self._legacy_controls_holder)
        self.btn_ai_monitor.clicked.connect(self._on_open_ai_monitor)

        # 主工作区：左大任务列表 + 右双阶段子任务工作区
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)

        # 左侧栏：大任务列表（双行抬头防止标题与筛选下拉遮挡截断）
        left_pane = QWidget()
        left_pane.setMinimumWidth(215)
        left_lay = QVBoxLayout(left_pane)
        left_lay.setContentsMargins(0, 0, 2, 0)
        left_lay.setSpacing(4)

        left_hdr_top = QHBoxLayout()
        left_hdr_top.setSpacing(4)
        self.lbl_projects_hdr = QLabel("📁 大任务 (0)")
        self.lbl_projects_hdr.setStyleSheet("font-weight:bold;font-size:12px;color:#0F172A;")
        left_hdr_top.addWidget(self.lbl_projects_hdr, 1)

        self.btn_toggle_check_projects = self._btn("☑️ 全选", "#475569", "#334155")
        self.btn_toggle_check_projects.setToolTip("全选或取消勾选当前列表中的大任务（供批量入 AI 队列、批量生图或一键归档）")
        self.btn_toggle_check_projects.clicked.connect(self._on_toggle_check_all_projects)
        left_hdr_top.addWidget(self.btn_toggle_check_projects)

        self.btn_archive_completed = self._btn("📦 归档", "#059669", "#047857")
        self.btn_archive_completed.setToolTip(
            f"将勾选的大任务（未勾选则归档当前选中项）完整移入根目录下的「{COMPLETED_ARCHIVE_DIRNAME}」文件夹（不删文件，自动解锁占用）"
        )
        self.btn_archive_completed.clicked.connect(self.on_archive_completed_projects)
        left_hdr_top.addWidget(self.btn_archive_completed)
        left_lay.addLayout(left_hdr_top)

        left_pkg_row = QHBoxLayout()
        left_pkg_row.setSpacing(4)
        self.btn_export_project_pkg = self._btn("📤 导出工程", "#0284C7", "#0369A1")
        self.btn_export_project_pkg.setToolTip(
            "将勾选的大任务（未勾选则导出当前选中项）打包为 .fcproj 交接给其他电脑\n"
            "（自动排除原参考视频 ref_video.mp4，支持附带/排除创作图鉴）"
        )
        self.btn_export_project_pkg.clicked.connect(self.on_export_project_package)
        left_pkg_row.addWidget(self.btn_export_project_pkg, 1)

        self.btn_import_project_pkg = self._btn("📥 导入工程", "#0D9488", "#0F766E")
        self.btn_import_project_pkg.setToolTip(
            "导入同事导出的 .fcproj 工程包到本机全自动生图（也支持直接拖拽 .fcproj 到此页面）\n"
            "（自动重定位全部路径；本地已有图鉴自动复用不重复，新增图鉴可新建或排除）"
        )
        self.btn_import_project_pkg.clicked.connect(self.on_import_project_package)
        left_pkg_row.addWidget(self.btn_import_project_pkg, 1)
        left_lay.addLayout(left_pkg_row)

        left_hdr_flt = QHBoxLayout()
        left_hdr_flt.setSpacing(4)
        left_hdr_flt.addWidget(QLabel("筛选:"))
        self.combo_project_filter = QComboBox()
        self.combo_project_filter.addItem("全部大任务", "all")
        self.combo_project_filter.addItem("🤖 AI队列/执行中", "ai_busy")
        self.combo_project_filter.addItem("🖼️ 已有图片", "has_images")
        self.combo_project_filter.addItem("⚪ 暂无图片", "no_images")
        self.combo_project_filter.addItem("进行中", "active")
        self.combo_project_filter.addItem("待返修", "rework")
        self.combo_project_filter.addItem("✨ 有返修新图", "reworked_new")
        self.combo_project_filter.addItem("已完成", "done")
        self.combo_project_filter.addItem("🎬 已进视频", "in_story")
        self.combo_project_filter.addItem("⏳ 未进视频", "not_in_story")
        self.combo_project_filter.view().setMinimumWidth(148)
        self.combo_project_filter.view().setTextElideMode(Qt.TextElideMode.ElideNone)
        self.combo_project_filter.currentIndexChanged.connect(self._on_project_filter_changed)
        left_hdr_flt.addWidget(self.combo_project_filter, 1)
        left_lay.addLayout(left_hdr_flt)

        lbl_dot_legend = QLabel("🟢全图 🟡部分 ⚪无图 · 🤖AI中 ⏳排队 · 🎬视频/📦归位")
        lbl_dot_legend.setStyleSheet("font-size:10px;color:#475569;padding:0 2px;")
        left_lay.addWidget(lbl_dot_legend)

        self.list_projects = QListWidget()
        self.list_projects.setIconSize(QSize(16, 16))
        self.list_projects.setStyleSheet(
            "QListWidget::item { padding:6px 6px; border-bottom:1px solid #E2E8F0; }"
            "QListWidget::item:selected { background:#ECFEFF; color:#0F172A; font-weight:bold; }"
        )
        self.list_projects.currentItemChanged.connect(self._on_project_selected)
        self.list_projects.itemChanged.connect(self._on_project_check_changed)
        self.list_projects.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_projects.customContextMenuRequested.connect(self._on_project_context_menu)
        left_lay.addWidget(self.list_projects, 1)
        self.splitter.addWidget(left_pane)

        # 右侧区：单行阶段切换 + 当前阶段专属 AI 按钮 + 占位筛选栏 + 任务表
        right_pane = QWidget()
        right_pane.setMinimumWidth(460)
        right_lay = QVBoxLayout(right_pane)
        right_lay.setContentsMargins(2, 0, 0, 0)
        right_lay.setSpacing(4)

        stage_top = QHBoxLayout()
        stage_top.setSpacing(5)
        self.stage_tab_bar = QTabBar()
        self.stage_tab_bar.setExpanding(False)
        self.stage_tab_bar.setStyleSheet(
            "QTabBar::tab { padding:5px 10px; font-weight:bold; font-size:11px; border:1px solid #CBD5E1;"
            "border-bottom:none; border-top-left-radius:5px; border-top-right-radius:5px; background:#F8FAFC; color:#475569; }"
            "QTabBar::tab:selected { background:#0F766E; color:#FFFFFF; border-color:#0F766E; }"
        )
        self.stage_tab_bar.addTab("🟢 1.绿幕/资产库")
        self.stage_tab_bar.setTabData(0, GPT_STAGE_ASSETS)
        self.stage_tab_bar.addTab("🎬 2.剧情关键帧")
        self.stage_tab_bar.setTabData(1, GPT_STAGE_KEYFRAMES)
        self.stage_tab_bar.currentChanged.connect(self._on_stage_tab_changed)
        stage_top.addWidget(self.stage_tab_bar)

        stage_top.addStretch(1)

        # 当前阶段专属 AI 调度按钮（动态显示 2~3 个；全局 AI 队列状态已升格至窗口顶部第二排）
        self.btn_ai_analyze_assets = self._btn("🤖 AI分析+写资产", "#4F46E5", "#4338CA")
        self.btn_ai_analyze_assets.setToolTip("步骤 2：支持左侧勾选多项目批量加入 AI 队列")
        self.btn_ai_analyze_assets.clicked.connect(lambda: self._submit_ai_stage(STAGE_ANALYZE_AND_ASSETS, allow_checked_batch=True))
        stage_top.addWidget(self.btn_ai_analyze_assets)

        self.btn_ai_rework_assets = self._btn("🤖 AI返修资产", "#EA580C", "#C2410C")
        self.btn_ai_rework_assets.setToolTip(
            "步骤 3：支持左侧勾选多项目一键提交——软件自动筛选仅含用户资产返修备注或补插空位的项目入队，无备注项目自动跳过"
        )
        self.btn_ai_rework_assets.clicked.connect(lambda: self._submit_ai_stage(STAGE_REWORK_ASSETS, allow_checked_batch=True))
        stage_top.addWidget(self.btn_ai_rework_assets)

        self.btn_ai_analyze_keyframes = self._btn("⚡ AI分析+写关键帧", "#0284C7", "#0369A1")
        self.btn_ai_analyze_keyframes.setToolTip(
            "步骤 2B（短片直出模式 · 跳过绿幕资产）：支持左侧勾选多项目批量加入 AI 队列——自动下载分析参考视频、原子改名并直接生成剧情关键帧任务"
        )
        self.btn_ai_analyze_keyframes.clicked.connect(
            lambda: self._submit_ai_stage(STAGE_ANALYZE_AND_KEYFRAMES, allow_checked_batch=True)
        )
        stage_top.addWidget(self.btn_ai_analyze_keyframes)

        self.btn_ai_gen_keyframes = self._btn("🤖 AI写关键帧", "#4F46E5", "#4338CA")
        self.btn_ai_gen_keyframes.setToolTip("步骤 4（基于绿幕资产）：支持左侧勾选多项目批量加入 AI 队列，审资产并秒推关键帧")
        self.btn_ai_gen_keyframes.clicked.connect(lambda: self._submit_ai_stage(STAGE_GENERATE_KEYFRAMES, allow_checked_batch=True))
        stage_top.addWidget(self.btn_ai_gen_keyframes)

        self.btn_ai_rework_keyframes = self._btn("🤖 AI返修关键帧", "#EA580C", "#C2410C")
        self.btn_ai_rework_keyframes.setToolTip(
            "步骤 5：支持左侧勾选多项目一键提交——软件自动筛选仅含用户关键帧返修备注/补插占位的项目入队，无备注项目自动跳过"
        )
        self.btn_ai_rework_keyframes.clicked.connect(lambda: self._submit_ai_stage(STAGE_REWORK_KEYFRAMES, allow_checked_batch=True))
        stage_top.addWidget(self.btn_ai_rework_keyframes)

        self.btn_ai_plan_videos = self._btn("🎬 AI编排视频(资产)", "#0D9488", "#0F766E")
        self.btn_ai_plan_videos.setToolTip(
            "步骤 6（绿幕/资产图直排）：直接基于「02_资产库_Batch1」绿幕/资产图编排故事视频分镜（无需生成或等待剧情关键帧），支持左侧勾选多项目批量加入 AI 队列"
        )
        self.btn_ai_plan_videos.clicked.connect(lambda: self._submit_ai_stage(STAGE_PLAN_STORY_VIDEOS, allow_checked_batch=True))
        stage_top.addWidget(self.btn_ai_plan_videos)

        self.btn_atlas_recipe = self._btn("📚 图鉴配方", "#7C3AED", "#6D28D9")
        self.btn_atlas_recipe.setToolTip("为当前大任务设置「🤖 AI 自动选卡（省 Token）」、手动勾选或暂不使用创作图鉴配方")
        self.btn_atlas_recipe.clicked.connect(self._on_configure_atlas_recipe)
        stage_top.addWidget(self.btn_atlas_recipe)

        self.btn_song_asset = self._btn("🎵 歌曲资产", "#2563EB", "#1D4ED8")
        self.btn_song_asset.setToolTip(
            "唱歌剧情模式：在点「🎬 AI编排视频」前挂载提前生成的整首主唱歌曲（作为资产存档），"
            "AI 将按歌曲时长与歌词精准切分 Muse 分镜，成片合并时自动印为主唱主音轨"
        )
        self.btn_song_asset.clicked.connect(self._on_configure_song_asset)
        stage_top.addWidget(self.btn_song_asset)

        self.btn_ai_stop = self._btn("⏹ 停AI", "#DC2626", "#B91C1C")
        self.btn_ai_stop.setToolTip("停止当前大任务正在执行的 Antigravity 任务")
        self.btn_ai_stop.clicked.connect(self._on_ai_stop_current)
        self.btn_ai_stop.hide()
        stage_top.addWidget(self.btn_ai_stop)

        self.btn_retry_failed = self._btn("🔄 重试失败", "#D97706", "#B45309")
        self.btn_retry_failed.setToolTip("将所有失败及卡在「生成中/未完成」状态的任务重置为待生成（自动跳过当前仍在真实运行的任务），可再次一键执行")
        self.btn_retry_failed.clicked.connect(self.on_retry_failed_clicked)
        stage_top.addWidget(self.btn_retry_failed)
        right_lay.addLayout(stage_top)

        # 固定占位体检与状态筛选栏
        audit_bar = QHBoxLayout()
        audit_bar.setContentsMargins(0, 0, 0, 0)
        audit_bar.setSpacing(6)
        self.lbl_slot_audit = QLabel("📌 固定占位 0 | ✅ 单图 0 | ⏳ 未完成 0 | ❌ 失败 0")
        self.lbl_slot_audit.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_slot_audit.setStyleSheet(
            "font-size:11px;font-weight:bold;color:#0F172A;background:#F8FAFC;"
            "border:1px solid #CBD5E1;border-radius:4px;padding:3px 8px;"
        )
        audit_bar.addWidget(self.lbl_slot_audit, 1)

        self.btn_insert_empty_slot = self._btn("➕ 插入空位", "#7C3AED", "#6D28D9")
        self.btn_insert_empty_slot.setToolTip("在当前选中行之后（或末尾）插入预留空位（同步至「看图与返修」，支持资产与关键帧）")
        self.btn_insert_empty_slot.clicked.connect(lambda: self.on_insert_empty_slot())
        audit_bar.addWidget(self.btn_insert_empty_slot)

        lbl_sf = QLabel("筛选:")
        lbl_sf.setStyleSheet("font-size:11px;color:#475569;font-weight:bold;")
        audit_bar.addWidget(lbl_sf)
        self.combo_slot_status_filter = QComboBox()
        self.combo_slot_status_filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_slot_status_filter.setMinimumWidth(104)
        self.combo_slot_status_filter.setMaximumWidth(138)
        self.combo_slot_status_filter.view().setMinimumWidth(182)
        self.combo_slot_status_filter.view().setTextElideMode(Qt.TextElideMode.ElideNone)
        for sf_lbl, sf_val in (
            ("全部占位", "all"),
            ("➕ 空位待写词", "empty_prompt"),
            ("⏳ 未完成(缺图+失败)", "incomplete"),
            ("❌ 仅看失败", "failed"),
            ("⚠️ 重复多图", "duplicate"),
            ("✅ 已完成", "done"),
            ("🔄 执行中", "running"),
            ("✨ 返修新图", "reworked_new"),
            ("❓ 清单外散图", "orphan"),
        ):
            self.combo_slot_status_filter.addItem(sf_lbl, sf_val)
        self.combo_slot_status_filter.currentIndexChanged.connect(self._on_slot_status_filter_changed)
        audit_bar.addWidget(self.combo_slot_status_filter)
        right_lay.addLayout(audit_bar)

        # 任务表（9 列）
        self.tbl_tasks = QTableWidget(0, 9)
        self.tbl_tasks.setHorizontalHeaderLabels([
            "选", "占位#", "预览", "小任务名称", "图/尺寸", "分配 / 轮次", "描述词", "占位状态 / 审核", "落盘文件",
        ])
        self.tbl_tasks.setIconSize(QSize(38, 38))
        self.tbl_tasks.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_tasks.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tbl_tasks.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_tasks.verticalHeader().setVisible(False)
        self.tbl_tasks.verticalHeader().setDefaultSectionSize(44)
        hdr = self.tbl_tasks.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.tbl_tasks.setColumnWidth(0, 28)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.tbl_tasks.setColumnWidth(1, 46)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.tbl_tasks.setColumnWidth(2, 54)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        self.tbl_tasks.setColumnWidth(3, 140)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        self.tbl_tasks.setColumnWidth(5, 112)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(7, QHeaderView.ResizeMode.Interactive)
        self.tbl_tasks.setColumnWidth(7, 168)
        hdr.setSectionResizeMode(8, QHeaderView.ResizeMode.Interactive)
        self.tbl_tasks.setColumnWidth(8, 138)
        self.tbl_tasks.cellClicked.connect(self._on_cell_clicked)
        self.tbl_tasks.cellDoubleClicked.connect(self._on_cell_double_clicked)
        self.tbl_tasks.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tbl_tasks.customContextMenuRequested.connect(self._on_context_menu)
        right_lay.addWidget(self.tbl_tasks, 1)

        self.splitter.addWidget(right_pane)
        self.splitter.setSizes([260, 740])
        root.addWidget(self.splitter, 1)

        # 底部状态与日志抽屉
        bot_bar = QHBoxLayout()
        bot_bar.setSpacing(6)
        self.lbl_summary = QLabel("当前 0 条 · 全局 0 条")
        self.lbl_summary.setStyleSheet("font-size:11px;color:#4B5563;")
        bot_bar.addWidget(self.lbl_summary)
        bot_bar.addSpacing(6)
        self.lbl_batch_progress = QLabel("")
        self.lbl_batch_progress.setStyleSheet("font-size:11px;font-weight:bold;color:#0369A1;")
        bot_bar.addWidget(self.lbl_batch_progress)
        bot_bar.addStretch(1)
        self.lbl_online_status = QLabel("🟢 在线可用: 0 | 今日异常账号: 0")
        self.lbl_online_status.setStyleSheet("font-size:11px;font-weight:bold;color:#0F766E;")
        bot_bar.addWidget(self.lbl_online_status)

        self.btn_clear_anomaly = self._btn("🧹 清异常", "#64748B", "#475569")
        self.btn_clear_anomaly.setParent(self._legacy_controls_holder)
        self.btn_clear_anomaly.clicked.connect(self.on_clear_today_anomalies)
        root.addLayout(bot_bar)

        self.log_drawer = CollapsibleLogDrawer("全自动生图执行日志", default_expanded=False, max_height=130, parent=self)
        root.addWidget(self.log_drawer)

    def _open_unified_gpt_settings(self):
        if self.mw and hasattr(self.mw, "open_settings_dialog"):
            self.mw.open_settings_dialog(initial_tab=2)
        else:
            self.on_open_run_settings()

    def _connect_signals(self):
        if not self.plugin_server:
            return
        for sig_name, slot in (
            ("client_connected_signal", self._on_clients_changed),
            ("client_disconnected_signal", self._on_client_disconnected),
            ("client_updated_signal", self._on_clients_changed),
            ("hosted_event_signal", self._on_hosted_event),
        ):
            sig = getattr(self.plugin_server, sig_name, None)
            if sig is not None and hasattr(sig, "connect"):
                try:
                    sig.connect(slot)
                except Exception:
                    pass

    def _log(self, msg: str):
        ts = time.strftime("%H:%M:%S")
        self.log_drawer.append_log(f"[{ts}] {msg}")

    def _load_settings_to_ui(self):
        s = self.model.settings
        root_txt = str(self.model.projects_root_dir or "")
        self.edt_projects_root.blockSignals(True)
        self.edt_projects_root.setText(root_txt)
        self.edt_projects_root.blockSignals(False)

        self.spin_max_per_acc.blockSignals(True)
        self.spin_max_per_acc.setValue(max(1, min(20, int(s.get("max_tasks_per_account", 3) or 3))))
        self.spin_max_per_acc.blockSignals(False)

        self.spin_batch_concurrency.blockSignals(True)
        self.spin_batch_concurrency.setValue(max(1, min(20, int(s.get("batch_concurrency", 3) or 3))))
        self.spin_batch_concurrency.blockSignals(False)

        self.spin_max_consec_fails.blockSignals(True)
        self.spin_max_consec_fails.setValue(max(1, min(20, int(s.get("max_consecutive_fails", 3) or 3))))
        self.spin_max_consec_fails.blockSignals(False)

        saved_scope = str(s.get("run_scope") or "global_all")
        self.combo_run_scope.blockSignals(True)
        sc_idx = self.combo_run_scope.findData(saved_scope)
        self.combo_run_scope.setCurrentIndex(sc_idx if sc_idx >= 0 else 0)
        self.combo_run_scope.blockSignals(False)

        self.chk_collage_over_3.blockSignals(True)
        self.chk_collage_over_3.setChecked(bool(s.get("auto_collage_over_3", True)))
        self.chk_collage_over_3.blockSignals(False)

        self.chk_auto_nudge.blockSignals(True)
        self.chk_auto_nudge.setChecked(bool(s.get("auto_nudge", True)))
        self.chk_auto_nudge.blockSignals(False)

        self.chk_web_search.blockSignals(True)
        self.chk_web_search.setChecked(bool(s.get("web_search", False)))
        self.chk_web_search.blockSignals(False)

        self.chk_feedback_quota.blockSignals(True)
        self.chk_feedback_quota.setChecked(str(s.get("gpt_quota_mode") or "feedback").strip().lower() != "fixed")
        self.chk_feedback_quota.blockSignals(False)

        raw_eng = str(s.get("image_engine") or "gpt").strip().lower()
        self._image_engine = raw_eng if raw_eng in ("gpt", "flow", "gpt_then_flow") else "gpt"
        self.combo_image_engine.blockSignals(True)
        eng_idx = self.combo_image_engine.findData(self._image_engine)
        self.combo_image_engine.setCurrentIndex(eng_idx if eng_idx >= 0 else 0)
        self.combo_image_engine.blockSignals(False)

        self._gpt_wave_group = str(s.get("browser_group") or s.get("wave_browser_group") or "__ALL__")
        self._flow_wave_group = str(s.get("flow_browser_group") or "Flow分组").strip() or "__ALL__"
        self._sync_engine_group_ui()
        self._update_run_params_summary()

    def _save_ui_settings(self):
        root_dir = self.edt_projects_root.text().strip()
        if root_dir and root_dir != str(self.model.projects_root_dir or "").strip():
            try:
                self.model.set_projects_root_dir(root_dir)
            except Exception:
                pass
        self.model.update_settings(
            gpt_quota_mode="feedback" if self.chk_feedback_quota.isChecked() else "fixed",
            max_tasks_per_account=self.spin_max_per_acc.value(),
            batch_concurrency=self.spin_batch_concurrency.value(),
            max_consecutive_fails=self.spin_max_consec_fails.value(),
            run_scope=self._current_run_scope(),
            auto_collage_over_3=self.chk_collage_over_3.isChecked(),
            auto_nudge=self.chk_auto_nudge.isChecked(),
            web_search=self.chk_web_search.isChecked(),
            image_engine=self._current_image_engine(),
            browser_group=self._gpt_wave_group,
            flow_browser_group=self._flow_wave_group,
        )
        self._update_run_params_summary()

    def _update_run_params_summary(self):
        if not hasattr(self, "lbl_run_params_summary") or self.lbl_run_params_summary is None:
            return
        free_lim = max(1, min(20, int(self.spin_max_per_acc.value() or 3)))
        free_cf = max(1, min(20, int(self.spin_max_consec_fails.value() or 3)))
        pro_cf = self._current_pro_max_consecutive_fails()
        retry_r = self._current_auto_retry_rounds()
        paid_grps = self._paid_gpt_groups()
        pro_txt = f"👑Pro({len(paid_grps)}组)无限/连败{pro_cf}" if paid_grps else f"👑Pro未设(连败{pro_cf})"
        retry_txt = f"重试{retry_r}遍" if retry_r > 0 else "不重试"
        quota_txt = f"实时反馈/连败{free_cf}" if self._is_feedback_quota_mode() else f"普通{free_lim}次/连败{free_cf}"
        flow_m = FLOW_IMAGE_MODEL_LABELS.get(str(self.model.settings.get("flow_image_model") or "nano_banana_3"), "Nano Banana 3")
        self.lbl_run_params_summary.setText(f"{quota_txt} · {pro_txt} · {retry_txt} · {flow_m}")
        paid_detail = "、".join(paid_grps) if paid_grps else "暂未勾选（点击「⚙️ 参数设置」指定付费分组）"
        self.lbl_run_params_summary.setToolTip(
            f"GPT 配额模式：{'实时反馈检测（触发页面额度提示记录解锁时间，无具体时间默认冷却 24h）' if self._is_feedback_quota_mode() else f'固定每日上限 {free_lim} 次'}\n"
            f"普通账号连续失败 {free_cf} 次进入 18h 冷却\n"
            f"付费 Pro 分组：{paid_detail}\n"
            f"付费 Pro 账号：无每日次数限制，连续失败 {pro_cf} 次进入 18h 冷却\n"
            f"Flow 生图模型：{flow_m} ({self.model.settings.get('flow_image_resolution', '2K')} / 思考:{self.model.settings.get('flow_image_thinking', '中')})\n"
            f"全流程结束后失败自动重试：{retry_r} 遍\n"
            f"手动全局并发：{self.spin_batch_concurrency.value()} · 超时：{int(self.model.settings.get('task_timeout_sec', 300) or 300)}s"
        )

    def on_open_run_settings(self):
        groups, counts, _chk_cnt, _tot_cnt = self._gpt_browser_group_stats()
        cur_s = dict(self.model.settings)
        cur_s["gpt_quota_mode"] = "feedback" if self.chk_feedback_quota.isChecked() else "fixed"
        cur_s["max_tasks_per_account"] = self.spin_max_per_acc.value()
        cur_s["batch_concurrency"] = self.spin_batch_concurrency.value()
        cur_s["max_consecutive_fails"] = self.spin_max_consec_fails.value()
        cur_s["auto_collage_over_3"] = self.chk_collage_over_3.isChecked()
        cur_s["auto_nudge"] = self.chk_auto_nudge.isChecked()
        cur_s["web_search"] = self.chk_web_search.isChecked()
        dlg = GptRunSettingsDialog(
            cur_s,
            browser_groups=groups,
            group_counts=counts,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.values()
        self.model.update_settings(**vals)
        self._load_settings_to_ui()
        self._refresh_online_badge()
        _bm_model, bm_tab = self._get_bm_model_and_tab()
        if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
            try:
                bm_tab.schedule_refresh()
            except Exception:
                pass
        paid_desc = "、".join(vals["paid_gpt_groups"]) if vals["paid_gpt_groups"] else "无"
        mode_desc = "实时反馈检测(默认24h冷却)" if vals.get("gpt_quota_mode") != "fixed" else f"固定 {vals['max_tasks_per_account']}次/天"
        flow_m = FLOW_IMAGE_MODEL_LABELS.get(vals.get("flow_image_model", "nano_banana_3"), vals.get("flow_image_model", "nano_banana_3"))
        self._log(
            f"⚙️ 已保存全自动生图参数：GPT={mode_desc}(连败{vals['max_consecutive_fails']}) · "
            f"Pro分组=[{paid_desc}](无限/连败{vals['pro_max_consecutive_fails']}) · Flow={flow_m}({vals.get('flow_image_resolution','2K')}) · 失败自动重试 {vals['auto_retry_rounds']} 遍"
        )

    def _on_projects_root_edited(self):
        old_root = str(self.model.projects_root_dir or "").strip()
        self._save_ui_settings()
        if str(self.model.projects_root_dir or "").strip() != old_root:
            self._current_project_name = ""
            self._checked_projects.clear()
        self.model.sync_disk_slots()
        self.refresh_all()

    def reload_from_disk(self, payload: dict | None = None):
        """供 MCP Bridge 事件触发：重新读取磁盘数据并刷新界面（支持安全重命名后保持选中）。"""
        if isinstance(payload, dict):
            ren_from = str(payload.get("renamed_from") or "").strip()
            ren_to = str(payload.get("renamed_to") or "").strip()
            if ren_from and ren_to:
                if self._current_project_name == ren_from:
                    self._current_project_name = ren_to
                if ren_from in self._checked_projects:
                    self._checked_projects.discard(ren_from)
                    self._checked_projects.add(ren_to)
                if self.agy_runner is not None:
                    self.agy_runner.handle_project_renamed(
                        ren_from, ren_to, str(payload.get("new_project_dir") or "")
                    )
        self.model.load()
        self.model.sync_disk_slots()
        self._load_settings_to_ui()
        self.refresh_gpt_browser_group_combo()
        self.refresh_all(force_story_refresh=True)
        self._refresh_online_badge()
        self._refresh_ai_pipeline_bar()

    # ── 浏览器分组与账号状态 ─────────────────────────────
    def _gpt_browser_group_stats(self) -> tuple[list[str], dict[str, int], int, int]:
        bm_tab = (self.mw._get_loaded_tab("browser_manager") if hasattr(self.mw, "_get_loaded_tab") else getattr(self.mw, "browser_manager_tab", None)) if self.mw else None
        bm_model = (getattr(self.mw, "browser_manager_model", None) if self.mw else None) or (
            getattr(bm_tab, "model", None) if bm_tab else None
        )
        if not bm_model:
            return [], {}, 0, 0
        counts: dict[str, int] = {g: 0 for g in bm_model.groups}
        checked_ids = set(bm_tab._checked_ids) if (bm_tab and hasattr(bm_tab, "_checked_ids")) else set()
        enabled_profiles = [p for p in bm_model.profiles if p.get("enabled", True)]
        checked_cnt = 0
        for p in enabled_profiles:
            for g in bm_model.get_profile_groups(p):
                counts[g] = counts.get(g, 0) + 1
            if p.get("id") in checked_ids:
                checked_cnt += 1
        return list(bm_model.groups), counts, checked_cnt, len(enabled_profiles)

    def _current_image_engine(self) -> str:
        if hasattr(self, "combo_image_engine"):
            val = str(self.combo_image_engine.currentData() or "").strip().lower()
            if val in ("gpt", "flow", "gpt_then_flow"):
                return val
        return self._image_engine if self._image_engine in ("gpt", "flow", "gpt_then_flow") else "gpt"

    def _effective_phase_platform(self) -> str:
        if self._is_running or self._wave_active:
            return "flow" if self._active_run_platform == "flow" else "chatgpt"
        return "flow" if self._current_image_engine() == "flow" else "chatgpt"

    def _is_feedback_quota_mode(self) -> bool:
        return str(self.model.settings.get("gpt_quota_mode") or "feedback").strip().lower() != "fixed"

    def _active_group_for_platform(self, platform: str) -> str:
        return self._flow_wave_group if str(platform or "").strip().lower() == "flow" else self._gpt_wave_group

    def _online_clients_for_platform(self, platform: str) -> list[dict]:
        if not self.plugin_server:
            return []
        getter = getattr(self.plugin_server, "get_online_clients", None)
        if not getter:
            return []
        plat = str(platform or "chatgpt").strip().lower()
        if plat == "flow":
            raw = getter(platform="flow") or []
            out = []
            for c in raw:
                if not isinstance(c, dict) or c.get("secondary_tab"):
                    continue
                cp = str(c.get("platform") or "flow").strip().lower()
                curl = str(c.get("url") or "").lower()
                if cp != "flow" or "docs.google.com" in curl:
                    continue
                out.append(c)
            return out
        return [
            c for c in (getter(platform="chatgpt") or [])
            if isinstance(c, dict) and not c.get("secondary_tab")
        ]

    @staticmethod
    def _flow_anomaly_lookup_dict(raw: dict | None) -> dict:
        if not isinstance(raw, dict):
            return {}
        out: dict[str, str] = {}
        for k in ("client_id", "instance_id", "email", "profile_id", "id"):
            val = str(raw.get(k) or "").strip()
            if val:
                out[k] = f"flowimg:{val}"
        return out

    def _sync_engine_group_ui(self):
        eng = self._current_image_engine()
        self._image_engine = eng
        is_dual = (eng == "gpt_then_flow")
        if hasattr(self, "lbl_primary_group"):
            self.lbl_primary_group.setText("GPT:" if is_dual else ("Flow:" if eng == "flow" else "分组:"))
        if hasattr(self, "lbl_flow_group"):
            self.lbl_flow_group.setVisible(is_dual)
        if hasattr(self, "combo_flow_browser_group"):
            self.combo_flow_browser_group.setVisible(is_dual)
        self.refresh_gpt_browser_group_combo()

    def _on_image_engine_changed(self, _idx: int):
        eng = self._current_image_engine()
        self._image_engine = eng
        self.model.update_settings(image_engine=eng)
        self._sync_engine_group_ui()
        self._refresh_online_badge()

    def refresh_gpt_browser_group_combo(self):
        if not hasattr(self, "combo_browser_group"):
            return
        groups, counts, checked_cnt, total_cnt = self._gpt_browser_group_stats()
        eng = self._current_image_engine()

        def _fill_combo(combo: QComboBox, cur_val: str) -> str:
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(f"🌐 全部 ({total_cnt})", "__ALL__")
            if checked_cnt > 0:
                combo.addItem(f"☑️ 已勾选 ({checked_cnt})", "__CHECKED__")
            for g in groups:
                combo.addItem(f"📁 {g} ({counts.get(g, 0)})", g)
            idx = combo.findData(cur_val)
            resolved = cur_val
            if idx < 0:
                idx = 0
                if groups and cur_val not in ("__ALL__", "__CHECKED__", ""):
                    resolved = "__ALL__"
            combo.setCurrentIndex(idx)
            combo.blockSignals(False)
            return resolved

        if eng == "flow":
            self._flow_wave_group = _fill_combo(self.combo_browser_group, self._flow_wave_group)
        else:
            self._gpt_wave_group = _fill_combo(self.combo_browser_group, self._gpt_wave_group)

        if hasattr(self, "combo_flow_browser_group"):
            self._flow_wave_group = _fill_combo(self.combo_flow_browser_group, self._flow_wave_group)

    def _on_browser_group_changed(self, _idx: int):
        val = self.combo_browser_group.currentData()
        if not val:
            return
        if self._current_image_engine() == "flow":
            self._flow_wave_group = str(val)
            self.model.update_settings(flow_browser_group=self._flow_wave_group)
            if hasattr(self, "combo_flow_browser_group"):
                self.combo_flow_browser_group.blockSignals(True)
                fidx = self.combo_flow_browser_group.findData(self._flow_wave_group)
                if fidx >= 0:
                    self.combo_flow_browser_group.setCurrentIndex(fidx)
                self.combo_flow_browser_group.blockSignals(False)
        else:
            self._gpt_wave_group = str(val)
            self.model.update_settings(
                browser_group=self._gpt_wave_group,
                wave_browser_group=self._gpt_wave_group,
            )

    def _on_flow_browser_group_changed(self, _idx: int):
        if not hasattr(self, "combo_flow_browser_group"):
            return
        val = self.combo_flow_browser_group.currentData()
        if val:
            self._flow_wave_group = str(val)
            self.model.update_settings(flow_browser_group=self._flow_wave_group)

    @staticmethod
    def _account_key_for_client(c: dict) -> str:
        return str(c.get("instance_id") or c.get("email") or c.get("client_id") or "").strip()

    def _resolve_client_profile_id(self, cinfo: dict | None) -> str:
        if not isinstance(cinfo, dict):
            return ""
        pid = str(cinfo.get("profile_id") or "").strip()
        if pid:
            return pid
        bm_model = getattr(self.mw, "browser_manager_model", None) if self.mw else None
        if bm_model is None and self.mw:
            bm_tab = self.mw._get_loaded_tab("browser_manager") if hasattr(self.mw, "_get_loaded_tab") else getattr(self.mw, "browser_manager_tab", None)
            bm_model = getattr(bm_tab, "model", None) if bm_tab else None
        if bm_model and hasattr(bm_model, "match_client_to_profile"):
            try:
                prof = bm_model.match_client_to_profile(cinfo)
                if prof and prof.get("id"):
                    return str(prof["id"])
            except Exception:
                pass
        return ""

    def _client_lookup_dict(self, c: dict | None) -> dict:
        if not isinstance(c, dict):
            return {}
        lookup = dict(c)
        pid = self._resolve_client_profile_id(c)
        if pid:
            lookup["profile_id"] = pid
        return lookup

    @staticmethod
    def _profile_lookup_dict(prof: dict | None) -> dict:
        if not isinstance(prof, dict):
            return {}
        return {
            "id": prof.get("id") or "",
            "profile_dir": prof.get("profile_dir") or "",
            "exe_path": prof.get("exe_path") or "",
            "user_data_dir": prof.get("user_data_dir") or "",
            "instance_id": prof.get("instance_id") or "",
            "email": prof.get("email") or "",
        }

    def _is_profile_in_cooldown(self, prof: dict | None) -> dict | None:
        if not isinstance(prof, dict):
            return None
        return self.model.get_today_anomaly(self._profile_lookup_dict(prof))

    def _get_bm_model_and_tab(self):
        mw = getattr(self, "mw", None) or getattr(self, "main_window", None)
        bm_tab = (mw._get_loaded_tab("browser_manager") if hasattr(mw, "_get_loaded_tab") else getattr(mw, "browser_manager_tab", None)) if mw else None
        bm_model = (getattr(mw, "browser_manager_model", None) if mw else None) or (
            getattr(bm_tab, "model", None) if bm_tab else None
        )
        return bm_model, bm_tab

    def _paid_gpt_groups(self) -> list[str]:
        raw = self.model.settings.get("paid_gpt_groups") or []
        return [str(g).strip() for g in raw if str(g or "").strip()]

    def _current_pro_max_consecutive_fails(self) -> int:
        try:
            return max(1, min(30, int(self.model.settings.get("pro_max_consecutive_fails", 5) or 5)))
        except (TypeError, ValueError):
            return 5

    def _current_auto_retry_rounds(self) -> int:
        raw = self.model.settings.get("auto_retry_rounds", 1)
        try:
            return max(0, min(10, int(1 if raw is None else raw)))
        except (TypeError, ValueError):
            return 1

    def _is_profile_paid_gpt(self, prof: dict | None) -> bool:
        if not isinstance(prof, dict):
            return False
        if bool(prof.get("gpt_is_pro")):
            return True
        paid_groups = self._paid_gpt_groups()
        if not paid_groups:
            return False
        bm_model, _bm_tab = self._get_bm_model_and_tab()
        if bm_model and callable(getattr(bm_model, "is_profile_paid_gpt", None)):
            try:
                return bool(bm_model.is_profile_paid_gpt(prof, paid_groups))
            except Exception:
                pass
        paid_set = set(paid_groups)
        prof_groups = prof.get("groups") if isinstance(prof.get("groups"), (list, tuple, set)) else ([prof.get("group")] if prof.get("group") else [])
        return bool({str(g or "").strip() for g in prof_groups} & paid_set)

    def _is_client_paid_gpt(self, cinfo: dict | None, batch_info: dict | None = None) -> bool:
        paid_groups = self._paid_gpt_groups()
        bm_model, _bm_tab = self._get_bm_model_and_tab()
        if not bm_model:
            return False
        pid = str((batch_info or {}).get("profile_id") or "").strip()
        prof = bm_model.get_profile(pid) if (pid and callable(getattr(bm_model, "get_profile", None))) else None
        if prof is None and isinstance(cinfo, dict) and callable(getattr(bm_model, "match_client_to_profile", None)):
            try:
                prof = bm_model.match_client_to_profile(cinfo)
            except Exception:
                prof = None
        if prof is None:
            return False
        if callable(getattr(bm_model, "is_profile_paid_gpt", None)):
            return bool(bm_model.is_profile_paid_gpt(prof, paid_groups))
        return self._is_profile_paid_gpt(prof)

    def _max_consecutive_fails_for_client(
        self,
        cid: str,
        batch_info: dict | None = None,
        cinfo: dict | None = None,
    ) -> int:
        ci = cinfo
        if ci is None and self.plugin_server and hasattr(self.plugin_server, "get_client") and cid:
            try:
                ci = self.plugin_server.get_client(cid)
            except Exception:
                ci = None
        if self._is_client_paid_gpt(ci, batch_info):
            return self._current_pro_max_consecutive_fails()
        return self._current_max_consecutive_fails()

    def _is_profile_eligible_today(
        self,
        prof: dict | None,
        max_per_acc: int | None = None,
        *,
        platform: str = "chatgpt",
    ) -> tuple[bool, str]:
        if not isinstance(prof, dict):
            return False, "invalid"
        plat = str(platform or "chatgpt").strip().lower()
        lookup = self._profile_lookup_dict(prof)
        if plat == "flow":
            # Flow 图片模式消耗 0 点数，且与 ChatGPT 冷却隔离（仅检查 Flow 生图专属异常冷却）
            if self.model.get_today_anomaly(lookup, platform="flow") is not None:
                return False, "cooldown"
            return True, ""

        if prof.get("gpt_not_logged_in"):
            return False, "not_logged_in"
        if self.model.get_today_anomaly(lookup) is not None:
            return False, "cooldown"
        is_pro = self._is_profile_paid_gpt(prof)
        is_feedback = self._is_feedback_quota_mode()
        paid_groups = self._paid_gpt_groups()
        cap = max(1, min(20, int(max_per_acc if max_per_acc is not None else (self.spin_max_per_acc.value() or 3))))
        if (not is_pro) and (not is_feedback) and self.model.is_account_today_exhausted(lookup, cap):
            return False, "quota_done"
        bm_model, _bm_tab = self._get_bm_model_and_tab()
        if bm_model and callable(getattr(bm_model, "get_today_gpt_quota", None)):
            try:
                gq = bm_model.get_today_gpt_quota(
                    prof,
                    default_limit=(0 if is_feedback else cap),
                    paid_gpt_groups=paid_groups,
                )
                if gq.get("state") == "not_logged_in":
                    return False, "not_logged_in"
                if gq.get("state") == "cooldown":
                    return False, "cooldown"
                if is_feedback or gq.get("state") == "pro_unlimited" or gq.get("is_pro"):
                    return True, ""
                if gq.get("state") == "exhausted" or (gq.get("state") == "available" and int(gq.get("used") or 0) >= cap):
                    return False, "quota_done"
            except Exception:
                pass
        return True, ""

    def _is_client_not_logged_in(self, c: dict | None) -> bool:
        if not isinstance(c, dict):
            return False
        if c.get("logged_in") is False:
            return True
        if c.get("logged_in") is True:
            return False
        bm_model, _bm_tab = self._get_bm_model_and_tab()
        if bm_model and callable(getattr(bm_model, "is_gpt_not_logged_in", None)):
            try:
                return bool(bm_model.is_gpt_not_logged_in(c))
            except Exception:
                pass
        return False

    @staticmethod
    def _is_not_logged_in_event(reason: str, err_msg: str = "", msg: dict | None = None) -> bool:
        code = str(reason or "").strip().lower()
        if code in ("logged_out", "not_logged_in", "auth_expired"):
            return True
        if isinstance(msg, dict):
            if msg.get("logged_in") is False:
                return True
            if str(msg.get("error_code") or "").strip().upper() == "NOT_LOGGED_IN":
                return True
        low = str(err_msg or "").lower()
        if any(k in low for k in ("未登录", "登录已失效", "请先登录", "log in or sign up", "sign in to chatgpt")):
            return True
        return False

    def _mark_client_not_logged_in(
        self,
        cid: str,
        reason: str = "",
        *,
        batch_info: dict | None = None,
        extra_iid: str = "",
        extra_email: str = "",
    ) -> bool:
        """标注 ChatGPT 浏览器未登录：在浏览器管理持久标注「G 未登录」并跳过，不计入 18h 冷却或每日次数。"""
        cid_s = str(cid or "").strip()
        cinfo = None
        if self.plugin_server and hasattr(self.plugin_server, "get_client") and cid_s:
            try:
                cinfo = self.plugin_server.get_client(cid_s)
            except Exception:
                cinfo = None
        reason_str = str(reason or (cinfo.get("login_reason") if isinstance(cinfo, dict) else "") or "ChatGPT 页面未登录").strip()
        if isinstance(cinfo, dict):
            cinfo["logged_in"] = False
            cinfo["login_reason"] = reason_str
        else:
            cinfo = {}
        iid = str(extra_iid or cinfo.get("instance_id") or (batch_info or {}).get("account_key") or "").strip()
        email = str(extra_email or cinfo.get("email") or (batch_info or {}).get("email") or "").strip()
        pid = str((batch_info or {}).get("profile_id") or self._resolve_client_profile_id({
            **cinfo,
            "client_id": cid_s,
            "instance_id": iid,
            "email": email,
        }) or "").strip()

        bm_model, bm_tab = self._get_bm_model_and_tab()
        if bm_model and callable(getattr(bm_model, "record_gpt_not_logged_in", None)):
            try:
                sync_obj = {"id": pid, "instance_id": iid, "email": email, "client_id": cid_s}
                bm_model.record_gpt_not_logged_in(sync_obj, reason=reason_str)
                if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                    bm_tab.schedule_refresh()
            except Exception:
                pass

        if self._stagger_queue and cid_s:
            kept_q = []
            for item in self._stagger_queue:
                if item.get("client_id") == cid_s:
                    for pt in item.get("tasks") or []:
                        self.model.update_task(
                            pt["task_id"],
                            status="pending",
                            assigned_client="",
                            message="浏览器未登录 ChatGPT，任务退回待生成",
                        )
                else:
                    kept_q.append(item)
            self._stagger_queue = kept_q

        acc_disp = iid or email or cid_s
        self._log(f"🔒 浏览器 {acc_disp} ({cid_s}) 未登录 ChatGPT，已跳过并在浏览器管理标注「GPT 未登录」：{reason_str}")
        self._refresh_online_badge()
        return True

    def _in_flight_count_for_account(self, account_key: str) -> int:
        if not account_key:
            return 0
        cnt = 0
        for b in self._active_batches.values():
            if (b.get("account_key") or b.get("client_id")) != account_key:
                continue
            for tid in b.get("task_ids") or []:
                t = self.model.get_task(tid)
                if t and t.get("status") == "running":
                    cnt += 1
        for d in self._stagger_queue:
            cinfo = d.get("client_info") or {}
            ak = self._account_key_for_client(cinfo) or d.get("client_id")
            if ak == account_key:
                cnt += len(d.get("tasks") or [])
        return cnt

    def _remaining_today_quota_for_client(self, c: dict, max_per_acc: int, *, platform: str | None = None) -> int:
        plat = str(platform or self._effective_phase_platform() or "chatgpt").strip().lower()
        ak = self._account_key_for_client(c) or str(c.get("client_id") or "")
        in_flight = self._in_flight_count_for_account(ak)
        if plat == "flow" or self._is_feedback_quota_mode() or self._is_client_paid_gpt(c):
            # Flow 生图 / GPT 实时反馈检测 / 付费 Pro：不按固定每日次数截断，按流式小批连续派发直至任务完成或页面反馈额度不足！
            stream_chunk = max(3, min(5, int(max_per_acc or 3)))
            return max(0, stream_chunk - in_flight)
        lookup = self._client_lookup_dict(c)
        today_done = self.model.get_account_today_count(lookup)
        free_cap = max(1, min(20, int(max_per_acc or 3)))
        return max(0, free_cap - today_done - in_flight)

    def _mark_client_cooldown(
        self,
        cid: str,
        code: str,
        reason: str,
        *,
        batch_info: dict | None = None,
        extra_iid: str = "",
        extra_email: str = "",
        cooldown_hours: float | None = None,
        cooldown_until: float | None = None,
        reset_time: str = "",
        platform: str | None = None,
    ) -> dict | None:
        cid_s = str(cid or "").strip()
        cinfo = None
        if self.plugin_server and hasattr(self.plugin_server, "get_client") and cid_s:
            try:
                cinfo = self.plugin_server.get_client(cid_s)
            except Exception:
                cinfo = None
        if not isinstance(cinfo, dict):
            cinfo = {}
        eff_plat = str(
            platform
            or (batch_info or {}).get("platform")
            or cinfo.get("platform")
            or self._effective_phase_platform()
            or "chatgpt"
        ).strip().lower()
        is_flow_plat = (eff_plat == "flow")

        iid = str(extra_iid or cinfo.get("instance_id") or (batch_info or {}).get("account_key") or "").strip()
        email = str(extra_email or cinfo.get("email") or (batch_info or {}).get("email") or "").strip()
        pid = str((batch_info or {}).get("profile_id") or self._resolve_client_profile_id({
            **cinfo,
            "client_id": cid_s,
            "instance_id": iid,
            "email": email,
        }) or "").strip()

        keys: list[str] = []
        for val in (iid, email, cid_s):
            if val and val.lower() not in keys:
                keys.append(val.lower())
        if pid:
            pk = f"profile:{pid.lower()}"
            if pk not in keys:
                keys.append(pk)
        if not keys:
            return None

        now_ts = time.time()
        code_low = str(code or "").strip().lower()
        is_quota_code = code_low in ("quota_exceeded", "upload_quota_exceeded", "upload_limit", "rate_limited")
        eff_hours = float(QUOTA_DEFAULT_COOLDOWN_HOURS) if is_quota_code else float(ACCOUNT_COOLDOWN_HOURS)
        if cooldown_until is not None:
            try:
                cu = float(cooldown_until)
                if cu > now_ts + 60.0:
                    eff_hours = max(0.15, min(48.0, (cu - now_ts) / 3600.0))
            except (TypeError, ValueError):
                pass
        elif cooldown_hours is not None:
            try:
                ch = float(cooldown_hours)
                if ch > 0.0:
                    eff_hours = max(0.15, min(48.0, ch))
            except (TypeError, ValueError):
                pass

        rec = self.model.mark_account_anomaly(
            keys,
            code or "failed",
            reason or f"生图失败触发 {eff_hours:.1f} 小时冷却",
            email=email,
            client_id=cid_s,
            instance_id=iid,
            profile_id=pid,
            platform=("flow" if is_flow_plat else "chatgpt"),
            cooldown_hours=eff_hours,
            now_ts=now_ts,
        )
        until_val = float(rec.get("expires_ts") or rec.get("until") or (now_ts + eff_hours * 3600.0))
        if not is_flow_plat:
            bm_model, bm_tab = self._get_bm_model_and_tab()
            if bm_model and callable(getattr(bm_model, "record_gpt_cooldown", None)):
                try:
                    sync_obj = {"id": pid, "instance_id": iid, "email": email, "client_id": cid_s}
                    bm_model.record_gpt_cooldown(sync_obj, until_val, reason=str(rec.get("reason") or reason or ""))
                    if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                        bm_tab.schedule_refresh()
                except Exception:
                    pass

        # 若 stagger 队列里还有派给该浏览器的未发出任务，立即退回 pending
        if self._stagger_queue and cid_s:
            kept_q = []
            for item in self._stagger_queue:
                if item.get("client_id") == cid_s:
                    for pt in item.get("tasks") or []:
                        self.model.update_task(
                            pt["task_id"],
                            status="pending",
                            assigned_client="",
                            message="浏览器已进入冷却，任务退回待生成",
                        )
                else:
                    kept_q.append(item)
            self._stagger_queue = kept_q

        acc_disp = iid or email or cid_s
        reset_s = str(reset_time or "").strip()
        unlock_clock = time.strftime("%m-%d %H:%M", time.localtime(until_val)) if until_val > 0 else ""
        plat_tag = "[Flow] " if is_flow_plat else ""
        cd_desc = (
            f"冷却至 {reset_s}（约 {eff_hours:.1f}h）"
            if reset_s
            else (f"冷却 {eff_hours:.1f}h（预计 {unlock_clock} 解锁）" if unlock_clock else f"{eff_hours:.1f} 小时冷却")
        )
        self._log(f"⛔ {plat_tag}浏览器 {acc_disp} ({cid_s}) 已标记 {cd_desc} [{rec['code']}]：{rec['reason']}")
        self._refresh_online_badge()
        return rec

    def _eligible_online_clients(
        self,
        *,
        restrict_cids: set[str] | None = None,
        ignore_quota: bool = False,
        platform: str | None = None,
    ) -> tuple[list[dict], list[dict]]:
        self._last_client_filter_stats = {
            "total_online": 0,
            "group_excluded": 0,
            "not_logged_in": 0,
            "cooldown": 0,
            "quota_done": 0,
        }
        if not self.plugin_server:
            return [], []
        plat = str(platform or self._effective_phase_platform() or "chatgpt").strip().lower()
        is_flow_plat = (plat == "flow")
        all_clients = self._online_clients_for_platform(plat)
        self._last_client_filter_stats["total_online"] = len(all_clients)
        active_grp = self._active_group_for_platform(plat)
        if restrict_cids is not None:
            all_clients = [c for c in all_clients if c.get("client_id") in restrict_cids]
        elif active_grp and active_grp != "__ALL__":
            bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
            bm_model = (getattr(self.mw, "browser_manager_model", None) if self.mw else None) or (
                getattr(bm_tab, "model", None) if bm_tab else None
            )
            if bm_model:
                before_cnt = len(all_clients)
                checked_ids = set(getattr(bm_tab, "_checked_ids", set()) or set())
                filtered = []
                for c in all_clients:
                    prof = bm_model.match_client_to_profile(c)
                    if active_grp == "__CHECKED__":
                        if prof and prof.get("id") in checked_ids:
                            filtered.append(c)
                    elif prof and bm_model.profile_in_group(prof, active_grp):
                        filtered.append(c)
                all_clients = filtered
                self._last_client_filter_stats["group_excluded"] = max(0, before_cnt - len(all_clients))

        max_per_acc = max(1, min(20, int(self.spin_max_per_acc.value() or 3)))
        is_feedback = self._is_feedback_quota_mode()
        bm_model, bm_tab = self._get_bm_model_and_tab()
        ok_clients: list[dict] = []
        anom_clients: list[dict] = []
        for c in all_clients:
            cid_cur = str(c.get("client_id") or "")
            if cid_cur and (cid_cur in self._rolling_retired_cids or cid_cur in self._isolation_blocked_cids):
                continue
            lookup = self._client_lookup_dict(c)
            if is_flow_plat:
                if self.model.get_today_anomaly(lookup, platform="flow") is not None:
                    self._last_client_filter_stats["cooldown"] += 1
                    anom_clients.append(c)
                else:
                    ok_clients.append(c)
                continue

            if self._is_client_not_logged_in(c):
                self._last_client_filter_stats["not_logged_in"] += 1
                if c.get("logged_in") is False and bm_model and callable(getattr(bm_model, "record_gpt_not_logged_in", None)):
                    try:
                        bm_model.record_gpt_not_logged_in(
                            c,
                            reason=str(c.get("login_reason") or "ChatGPT 页面未登录"),
                        )
                        if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                            bm_tab.schedule_refresh()
                    except Exception:
                        pass
                continue
            is_pro = self._is_client_paid_gpt(c)
            if self.model.get_today_anomaly(lookup) is not None:
                self._last_client_filter_stats["cooldown"] += 1
                anom_clients.append(c)
            elif (not ignore_quota) and (not is_pro) and (not is_feedback) and self.model.is_account_today_exhausted(lookup, max_per_acc):
                self._last_client_filter_stats["quota_done"] += 1
            else:
                ok_clients.append(c)
        return ok_clients, anom_clients

    def _refresh_online_badge(self):
        max_per_acc = max(1, min(20, int(self.spin_max_per_acc.value() or 3)))
        is_feedback = self._is_feedback_quota_mode()
        eng = self._current_image_engine()
        exhausted_online = 0
        anom_online = 0
        not_logged_online = 0
        gpt_ok_cnt = 0
        flow_ok_cnt = 0
        flow_anom_online = 0
        if self.plugin_server:
            for c in self._online_clients_for_platform("chatgpt"):
                if self._is_client_not_logged_in(c):
                    not_logged_online += 1
                    continue
                lookup = self._client_lookup_dict(c)
                is_pro = self._is_client_paid_gpt(c)
                if self.model.get_today_anomaly(lookup) is not None:
                    anom_online += 1
                elif (not is_pro) and (not is_feedback) and self.model.is_account_today_exhausted(lookup, max_per_acc):
                    exhausted_online += 1
                else:
                    gpt_ok_cnt += 1
            for fc in self._online_clients_for_platform("flow"):
                if self.model.get_today_anomaly(self._client_lookup_dict(fc), platform="flow") is not None:
                    flow_anom_online += 1
                else:
                    flow_ok_cnt += 1

        uniq_anom = self.model.list_unique_active_anomalies()
        total_anom = len(uniq_anom)
        today_used_accs = len(self.model.daily_usage.get(self.model.today_str()) or {})
        if eng == "flow":
            parts = [f"🌊 Flow可用:{flow_ok_cnt}"]
            if flow_anom_online:
                parts.append(f"冷却:{flow_anom_online}")
        elif eng == "gpt_then_flow":
            parts = [f"🎨 GPT可用:{gpt_ok_cnt}", f"🌊 Flow可用:{flow_ok_cnt}"]
            if not_logged_online:
                parts.append(f"未登录:{not_logged_online}")
            if anom_online + flow_anom_online:
                parts.append(f"冷却:{anom_online + flow_anom_online}")
        else:
            parts = [f"🟢 可用:{gpt_ok_cnt}"]
            if not_logged_online:
                parts.append(f"未登录:{not_logged_online}")
            if exhausted_online:
                parts.append(f"今日已满:{exhausted_online}")
            if anom_online:
                parts.append(f"冷却:{anom_online}")
        self.lbl_online_status.setText(" · ".join(parts) + f" | 冷却:{total_anom}")
        self.lbl_online_status.setStyleSheet(
            "font-size:11px;font-weight:bold;color:#B45309;" if (total_anom > 0 or not_logged_online > 0)
            else "font-size:11px;font-weight:bold;color:#0F766E;"
        )
        quota_tip = (
            "GPT 额度模式：按页面实时反馈检测（不死记次数，触达上限后按页面提示解锁时间或默认 24h 冷却）"
            if is_feedback
            else f"今日（{self.model.today_str()}）单号固定上限：{max_per_acc} 个，过本地 00:00 自动刷新"
        )
        tips = [
            quota_tip,
            f"当前在线可用：GPT {gpt_ok_cnt} 个 · Flow {flow_ok_cnt} 个 · 未登录：{not_logged_online} 个 · 冷却中：{anom_online + flow_anom_online} 个",
        ]
        if today_used_accs:
            tips.append("右键右侧「🧹 清异常」可单独重置今日生成次数统计")
        if uniq_anom:
            tips.append("── 冷却中账号 ──")
            tips.extend(
                f"• {a['display_id']}（剩 {a.get('remaining_hours', 24.0):.1f}h）：{a.get('reason', '')}"
                for a in uniq_anom[:12]
            )
            if len(uniq_anom) > 12:
                tips.append(f"… 共 {len(uniq_anom)} 个冷却浏览器（点击右侧「🧹 清异常」可立即解除）")
        self.lbl_online_status.setToolTip("\n".join(tips))

    def _on_clients_changed(self, info=None, *_args):
        if isinstance(info, dict):
            plat = str(info.get("platform") or "").strip().lower()
            if plat and plat not in ("chatgpt", "gpt", "flow", "google"):
                return
        self._refresh_online_badge()

    def _on_client_disconnected(self, client_id: str = ""):
        self._refresh_online_badge()
        cid = str(client_id or "").strip()
        if not cid:
            return
        if not self._is_running:
            # 即使当前已无活跃轮次，也回收该断线浏览器名下残留的僵尸「生成中」任务
            res = self.model.reset_unfinished_tasks_to_pending(
                include_failed=False,
                include_running=True,
                assigned_client=cid,
                message="浏览器已断开连接，任务已自动退回待生成",
            )
            if res["total"] > 0:
                self._log(f"⚠️ 浏览器 {cid} 已断开连接，已将 {res['total']} 条残留「生成中」任务退回待生成")
                self.refresh_all()
            return
        kept_q = []
        for item in self._stagger_queue:
            if item.get("client_id") == cid:
                for pt in item.get("tasks") or []:
                    self.model.update_task(pt["task_id"], status="pending", assigned_client="", message="浏览器断线，未发出")
            else:
                kept_q.append(item)
        self._stagger_queue = kept_q

        removed_any = False
        for bid in [k for k, v in list(self._active_batches.items()) if v.get("client_id") == cid]:
            binfo = self._active_batches.pop(bid, {})
            if bid:
                self._record_closed_batch_id(bid)
            removed_any = True
            self._requeue_or_fail_batch_tasks(
                binfo,
                failed_tid="",
                reason="disconnected",
                err_msg="浏览器连接断开，留待重试",
            )
            self._mark_client_cooldown(cid, "disconnected", "浏览器执行过程中断开连接", batch_info=binfo)
            self._log(
                f"⚠️ 浏览器 {cid} 在执行过程中断开连接，"
                + ("未完成任务已退回待生成（留给下一批），原浏览器进入 18h 冷却" if self._wave_active else "当前任务已标记失败并进入 18h 冷却")
            )
        # 兜底回收任何未登记在 _active_batches 中、但仍挂在该断线浏览器名下的残留 running 任务
        orphan_res = self.model.reset_unfinished_tasks_to_pending(
            exclude_task_ids=self._live_in_flight_task_ids(),
            include_failed=False,
            include_running=True,
            assigned_client=cid,
            message="浏览器已断开连接，残留任务已自动退回待生成",
        )
        if removed_any or orphan_res["total"] > 0:
            if orphan_res["total"] > 0:
                self._log(f"♻️ 已额外回收 {cid} 名下 {orphan_res['total']} 条孤立「生成中」任务为待生成")
            self.refresh_all()
            if removed_any:
                self._check_batch_complete_or_advance()

    # ── 左大任务列表 + 右两阶段联动刷新 ───────────────────
    def _get_story_root_dir(self) -> str:
        story_tab = (self.mw._get_loaded_tab("story_video") if hasattr(self.mw, "_get_loaded_tab") else getattr(self.mw, "story_video_tab", None)) if self.mw else None
        if story_tab is not None and hasattr(story_tab, "get_story_root_dir"):
            try:
                root = str(story_tab.get_story_root_dir() or "").strip()
                if root:
                    return root
            except Exception:
                pass
        return str(getattr(self.config_manager, "story_root_dir", "") or "").strip()

    def _get_story_projects_snapshot(self, force_refresh: bool = False) -> list[dict]:
        root_str = self._get_story_root_dir()
        if not root_str:
            self._story_projects_cache = []
            self._story_projects_cache_root = ""
            self._story_projects_cache_at = 0.0
            return []

        now = time.monotonic()
        story_tab = (self.mw._get_loaded_tab("story_video") if hasattr(self.mw, "_get_loaded_tab") else getattr(self.mw, "story_video_tab", None)) if self.mw else None
        if not force_refresh and story_tab is not None:
            tab_projects = getattr(story_tab, "projects", None)
            tab_scan_at = float(getattr(story_tab, "_last_story_scan_at", 0.0) or 0.0)
            if isinstance(tab_projects, list) and tab_scan_at > 0.0 and tab_scan_at >= self._story_projects_cache_at:
                self._story_projects_cache = list(tab_projects)
                self._story_projects_cache_root = root_str
                self._story_projects_cache_at = tab_scan_at
                return list(self._story_projects_cache)

        if (
            not force_refresh
            and self._story_projects_cache_root == root_str
            and self._story_projects_cache_at > 0.0
            and (now - self._story_projects_cache_at) < 4.0
        ):
            return list(self._story_projects_cache)

        try:
            from models.story_project_model import scan_story_root
            root_p = Path(root_str)
            projs = scan_story_root(root_p) if root_p.is_dir() else []
        except Exception:
            projs = []
        self._story_projects_cache = list(projs)
        self._story_projects_cache_root = root_str
        self._story_projects_cache_at = time.monotonic()
        return list(self._story_projects_cache)

    def on_story_projects_updated(self, projects: list | None = None):
        """接收「🎬 故事视频」页签重载完成信号，立即同步左侧大任务「已进视频」标记。"""
        self._story_projects_cache = list(projects or [])
        self._story_projects_cache_root = self._get_story_root_dir()
        self._story_projects_cache_at = time.monotonic()
        self.refresh_projects_list(force_story_refresh=False)

    def _matches_project_filter(self, summary: dict, story_info: dict | None = None) -> bool:
        flt = self._project_filter
        if flt == "all":
            return True
        if flt == "ai_busy":
            if self.agy_runner is None:
                return False
            return self.agy_runner.get_active_job_for_project(
                summary.get("project_name") or "", summary.get("project_dir") or ""
            ) is not None
        if flt == "has_images":
            return int(summary.get("total_disk_images") or 0) > 0 or int(summary.get("total_done") or 0) > 0
        if flt == "no_images":
            return int(summary.get("total_disk_images") or 0) == 0 and int(summary.get("total_done") or 0) == 0
        if flt == "in_story":
            return bool((story_info or {}).get("in_story"))
        if flt == "not_in_story":
            return not bool((story_info or {}).get("in_story"))
        a = summary.get("assets") or {}
        k = summary.get("keyframes") or {}
        rework_cnt = int(summary.get("total_rework") or 0)
        insert_cnt = max(int(summary.get("total_inserts") or 0), int(summary.get("total_empty_prompt") or 0))
        has_proj_note = bool(summary.get("has_project_note"))
        rework_new_cnt = int(summary.get("total_rework_regenerated") or 0)
        tot = int(summary.get("total_tasks") or 0)
        done = int(summary.get("total_done") or 0)
        pending = int(a.get("pending") or 0) + int(k.get("pending") or 0)
        running = int(a.get("running") or 0) + int(k.get("running") or 0)
        failed = int(a.get("failed") or 0) + int(k.get("failed") or 0)
        if flt == "rework":
            return rework_cnt > 0 or insert_cnt > 0 or has_proj_note
        if flt == "reworked_new":
            return rework_new_cnt > 0
        if flt == "done":
            has_any_disk = (int(a.get("disk_images") or 0) + int(k.get("disk_images") or 0)) > 0
            return (
                (tot > 0 and done == tot and rework_cnt == 0 and insert_cnt == 0 and not has_proj_note)
                or (tot == 0 and has_any_disk and rework_cnt == 0 and insert_cnt == 0 and not has_proj_note)
            )
        if flt == "active":
            return (pending + running + failed) > 0 or rework_cnt > 0 or has_proj_note
        return True

    @staticmethod
    def _status_dot_icon(state: str) -> QIcon:
        palette = {
            "completed": ("#22C55E", "#15803D"),
            "partial": ("#FACC15", "#CA8A04"),
            "empty": ("#FFFFFF", "#64748B"),
        }
        fill_hex, border_hex = palette.get(state, palette["empty"])
        pm = QPixmap(16, 16)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(border_hex), 1.8))
        painter.setBrush(QBrush(QColor(fill_hex)))
        painter.drawEllipse(2, 2, 12, 12)
        painter.end()
        return QIcon(pm)

    def refresh_projects_list(self, force_story_refresh: bool = False):
        summaries = self.model.list_projects_summary()
        story_projects = self._get_story_projects_snapshot(force_refresh=force_story_refresh)
        story_info_map = {
            s["project_name"]: self.model.resolve_project_story_status(
                s["project_name"],
                story_projects,
                gpt_project_dir=s.get("project_dir") or "",
            )
            for s in summaries
        }
        filtered = [s for s in summaries if self._matches_project_filter(s, story_info_map.get(s["project_name"]))]

        self.list_projects.setUpdatesEnabled(False)
        self.list_projects.blockSignals(True)
        try:
            self.list_projects.clear()

            state_desc_map = {
                "completed": "🟢 全部完成",
                "partial": "🟡 部分完成（含未生成或失败）",
                "empty": "⚪ 尚未生成",
            }

            target_row = -1
            for idx, s in enumerate(filtered):
                pname = s["project_name"]
                a = s.get("assets") or {}
                k = s.get("keyframes") or {}
                a_tot, a_done, a_disk = int(a.get("total") or 0), int(a.get("done") or 0), int(a.get("disk_images") or 0)
                k_tot, k_done, k_disk = int(k.get("total") or 0), int(k.get("done") or 0), int(k.get("disk_images") or 0)
                a_dup, k_dup = int(a.get("duplicate") or 0), int(k.get("duplicate") or 0)
                a_miss, k_miss = int(a.get("missing") or 0), int(k.get("missing") or 0)
                a_orph = int(a.get("orphan_disk") or 0) if a_tot > 0 else 0
                k_orph = int(k.get("orphan_disk") or 0) if k_tot > 0 else 0
                tot_dup = a_dup + k_dup
                tot_orph = a_orph + k_orph
                rw = int(s.get("total_rework") or 0)
                tot_empty = max(int(s.get("total_empty_prompt") or 0), int(s.get("total_inserts") or 0))
                proj_note = str(s.get("project_note") or "").strip()
                has_proj_note = bool(s.get("has_project_note") or proj_note)
                rw_new = int(s.get("total_rework_regenerated") or 0)
                rw_new_names = list(s.get("rework_regenerated_names") or [])
                comp_state = str(s.get("completion_state") or "empty")
                st_info = story_info_map.get(pname) or {"in_story": False}
                in_story = bool(st_info.get("in_story"))
                st_done = int(st_info.get("done") or 0)
                st_tot = int(st_info.get("total") or 0)
                st_completed = bool(st_info.get("completed"))
                st_source = str(st_info.get("source") or "")

                a_prog = f"{a_done}/{a_tot}" if a_tot else f"{a_disk}图"
                k_prog = f"{k_done}/{k_tot}" if k_tot else f"{k_disk}图"
                dup_tail = f" · ⚠️重{tot_dup}" if tot_dup > 0 else ""
                orph_tail = f" · ❓散{tot_orph}" if tot_orph > 0 else ""
                pnote_tail = " · 🌐总备注" if has_proj_note else ""
                empty_tail = f" · ➕{tot_empty}空位" if tot_empty > 0 else ""
                rw_tail = f" · 🔧{rw}" if rw > 0 else ""
                rw_new_tail = f" · ✨{rw_new}返修新图" if rw_new > 0 else ""
                intake_info = s.get("intake") if isinstance(s.get("intake"), dict) else {}
                has_intake = bool(s.get("has_intake") or intake_info)
                intake_analyzed = bool(s.get("intake_analyzed", True))
                intake_tail = " · 📥待分析" if (has_intake and not intake_analyzed) else ""
                exported_at = str(intake_info.get("handoff_exported_at") or "").strip()
                exported_tail = " · 📤已导出" if (exported_at and not in_story) else ""
                active_ai = (
                    self.agy_runner.get_project_queue_state(pname, s.get("project_dir") or "")
                    if self.agy_runner is not None
                    else None
                )
                ai_status = str((active_ai or {}).get("status") or "")
                ai_prefix = ""
                ai_tail = ""
                if active_ai:
                    if ai_status == "downloading":
                        ai_prefix = "📥 "
                        ai_tail = f" · 📥下载参考({active_ai['stage_short']})"
                    elif ai_status == "running":
                        ai_prefix = "🤖 "
                        ai_tail = f" · 🤖AI执行中({active_ai['stage_short']})"
                    elif ai_status == "queued":
                        qpos = int(active_ai.get("queue_position") or 0)
                        qtag = f"#{qpos}" if qpos > 0 else ""
                        ai_prefix = "⏳ "
                        ai_tail = f" · ⏳AI排队{qtag}({active_ai['stage_short']})"

                total_disk_imgs = int(s.get("total_disk_images") or 0)
                if total_disk_imgs > 0 or (a_done + k_done) > 0:
                    img_flag_txt = "🖼️有图" if comp_state != "completed" else "🖼️全图"
                else:
                    img_flag_txt = "⚪无图"

                if in_story:
                    base_title = f"🎬 {pname}"
                    has_story_merged = bool(st_info.get("has_merged"))
                    is_story_collected = bool(st_info.get("merged_collected"))
                    if has_story_merged:
                        story_tail = " · 🏆已出成片"
                    elif is_story_collected:
                        cdate = str(st_info.get("merged_collected_date") or "")
                        short_d = cdate[5:] if len(cdate) == 10 else cdate
                        story_tail = f" · 📦已归位({short_d})" if short_d else " · 📦已归位"
                    elif st_tot > 0 and st_completed:
                        story_tail = f" · 🎬视频完({st_done}/{st_tot})"
                    elif st_tot > 0 and st_done > 0:
                        story_tail = f" · 🎬做视频({st_done}/{st_tot})"
                    elif st_tot > 0:
                        story_tail = f" · 🎬已进视频(0/{st_tot})"
                    elif st_source == "manual":
                        story_tail = " · 🎬已进视频(手动)"
                    else:
                        story_tail = " · 🎬已进视频"
                else:
                    base_title = pname
                    story_tail = ""

                title_line = f"{ai_prefix}{base_title}" if ai_prefix else base_title
                item = QListWidgetItem(
                    f"{title_line}\n   {img_flag_txt} · 资产 {a_prog} · 帧 {k_prog}{intake_tail}{ai_tail}"
                    f"{dup_tail}{orph_tail}{pnote_tail}{empty_tail}{rw_tail}{rw_new_tail}{story_tail}{exported_tail}"
                )
                item.setIcon(self._status_dot_icon(comp_state))
                item.setData(Qt.ItemDataRole.UserRole, pname)
                item.setData(Qt.ItemDataRole.UserRole + 1, comp_state)
                item.setData(Qt.ItemDataRole.UserRole + 2, rw_new)
                item.setData(Qt.ItemDataRole.UserRole + 3, st_info)
                if ai_status in ("downloading", "running"):
                    item.setBackground(QColor("#E0E7FF"))
                    item.setForeground(QColor("#3730A3"))
                elif ai_status == "queued":
                    item.setBackground(QColor("#FEF3C7"))
                    item.setForeground(QColor("#92400E"))
                elif rw_new > 0:
                    item.setBackground(QColor("#F5F3FF"))
                    item.setForeground(QColor("#6D28D9"))
                elif has_proj_note:
                    item.setBackground(QColor("#FFFBEB"))
                    item.setForeground(QColor("#B45309"))
                elif in_story:
                    if st_completed:
                        item.setBackground(QColor("#ECFDF5"))
                        item.setForeground(QColor("#047857"))
                    else:
                        item.setBackground(QColor("#EFF6FF"))
                        item.setForeground(QColor("#1D4ED8"))
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if pname in self._checked_projects else Qt.CheckState.Unchecked)
                pnote_tip = (
                    f"\n🌐 大任务总备注: {proj_note[:120]}" + ("..." if len(proj_note) > 120 else "")
                    if has_proj_note else ""
                )
                rw_tip = (
                    f"\n✨ 返修新图待验收 ({rw_new} 张): {', '.join(rw_new_names[:10])}"
                    + ("..." if len(rw_new_names) > 10 else "")
                    if rw_new > 0 else ""
                )
                if in_story and st_source == "auto":
                    merged_hint = "（已合并成片）" if st_info.get("has_merged") else ""
                    prog_hint = f"已完成 {st_done}/{st_tot} 段{merged_hint}" if st_tot > 0 else f"已建故事项目{merged_hint}"
                    story_tip = f"\n🎬 故事视频: 已分配进入视频阶段（{prog_hint}）\n   故事目录: {st_info.get('story_dir') or st_info.get('story_name')}"
                elif in_story and st_source == "manual":
                    story_tip = "\n🎬 故事视频: 已手动标记为进入视频阶段（右键可取消）"
                else:
                    story_tip = "\n🎬 故事视频: 尚未分配至故事视频"
                intake_tip = ""
                if has_intake:
                    intake_tip = (
                        f"\n📥 4列导入: 编号={intake_info.get('task_code') or '-'} · 管理员={intake_info.get('manager') or '-'}"
                        f"\n   参考链接: {(intake_info.get('ref_url') or '无')[:100]}"
                        f"\n   老板备注: {(intake_info.get('boss_note') or '无')[:120]}"
                    )
                empty_tip = f"\n➕ 预留补插空位: {tot_empty} 个（待填写描述词）" if tot_empty > 0 else ""
                item.setToolTip(
                    f"状态: {state_desc_map.get(comp_state, '⚪ 尚未生成')}\n"
                    f"大任务: {pname}\n目录: {s['project_dir']}\n"
                    f"资产阶段: 固定占位 {a_done}/{a_tot}（缺图 {a_miss} · 重复 {a_dup} · 清单外 {a_orph} · 磁盘 {a_disk} 张）\n"
                    f"关键帧阶段: 固定占位 {k_done}/{k_tot}（缺图 {k_miss} · 重复 {k_dup} · 清单外 {k_orph} · 磁盘 {k_disk} 张）\n待返修: {rw}{empty_tip}{intake_tip}{pnote_tip}{rw_tip}{story_tip}"
                )
                self.list_projects.addItem(item)
                if pname == self._current_project_name:
                    target_row = idx

            self.lbl_projects_hdr.setText(f"📁 大任务 ({len(filtered)}/{len(summaries)})")
            if filtered:
                if target_row < 0:
                    target_row = 0
                    self._current_project_name = filtered[0]["project_name"]
                self.list_projects.setCurrentRow(target_row)
            else:
                self._current_project_name = ""
        finally:
            self.list_projects.blockSignals(False)
            self.list_projects.setUpdatesEnabled(True)

    def _update_stage_header(self):
        pname = self._current_project_name or DEFAULT_PROJECT_NAME
        has_real_proj = bool(self._current_project_name and pname != DEFAULT_PROJECT_NAME)
        a_audit = self.model.get_stage_slot_audit(pname, GPT_STAGE_ASSETS)
        k_audit = self.model.get_stage_slot_audit(pname, GPT_STAGE_KEYFRAMES)
        a_tot = int(a_audit.get("total_slots") or 0)
        k_tot = int(k_audit.get("total_slots") or 0)
        a_done = int(a_audit.get("completed_total") or 0)
        k_done = int(k_audit.get("completed_total") or 0)
        a_dup = int(a_audit.get("completed_duplicate") or 0)
        k_dup = int(k_audit.get("completed_duplicate") or 0)
        a_empty = int(a_audit.get("empty_prompt_slots") or 0)
        k_empty = int(k_audit.get("empty_prompt_slots") or 0)
        a_disk = len(self.model.scan_stage_disk_images(pname, GPT_STAGE_ASSETS)) if has_real_proj else 0
        k_disk = len(self.model.scan_stage_disk_images(pname, GPT_STAGE_KEYFRAMES)) if has_real_proj else 0

        if a_tot:
            a_extra_parts = []
            if a_empty > 0:
                a_extra_parts.append(f"➕{a_empty}空位")
            if a_dup > 0:
                a_extra_parts.append(f"⚠️重{a_dup}")
            elif has_real_proj and a_disk != a_done:
                a_extra_parts.append(f"{a_disk}图")
            a_extra = (" · " + " · ".join(a_extra_parts)) if a_extra_parts else ""
            a_lbl = f"🟢 1.绿幕/资产库 ({a_done}/{a_tot}{a_extra})"
        else:
            a_lbl = f"🟢 1.绿幕/资产库 ({a_disk}图)"
        if k_tot:
            k_extra_parts = []
            if k_empty > 0:
                k_extra_parts.append(f"➕{k_empty}空位")
            if k_dup > 0:
                k_extra_parts.append(f"⚠️重{k_dup}")
            elif has_real_proj and k_disk != k_done:
                k_extra_parts.append(f"{k_disk}图")
            k_extra = (" · " + " · ".join(k_extra_parts)) if k_extra_parts else ""
            k_lbl = f"🎬 2.剧情关键帧 ({k_done}/{k_tot}{k_extra})"
        else:
            k_lbl = f"🎬 2.剧情关键帧 ({k_disk}图)"
        self.stage_tab_bar.setTabText(0, a_lbl)
        self.stage_tab_bar.setTabText(1, k_lbl)

        if self._current_project_name:
            stage_dir = self.model.get_stage_dir(self._current_project_name, self._current_stage)
            self.lbl_stage_dir.setText(f"📂 {stage_dir}")
            self.lbl_stage_dir.setToolTip(str(stage_dir))
        else:
            self.lbl_stage_dir.setText("📂 暂无选中大任务（点击「📥 4列导入」或「➕ 新建」）")
            self.lbl_stage_dir.setToolTip("")
        self._refresh_ai_pipeline_bar()

    def refresh_all(self, force_story_refresh: bool = False):
        self.refresh_projects_list(force_story_refresh=force_story_refresh)
        self._update_stage_header()
        self.refresh_table()

    def _on_project_filter_changed(self, _idx: int):
        self._project_filter = str(self.combo_project_filter.currentData() or "all")
        self.refresh_all()

    def _on_project_selected(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None):
        if current is None:
            return
        pname = str(current.data(Qt.ItemDataRole.UserRole) or "")
        if pname and pname != self._current_project_name:
            self._current_project_name = pname
            self._update_stage_header()
            self.refresh_table()

    def _on_project_check_changed(self, item: QListWidgetItem):
        pname = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not pname:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_projects.add(pname)
        else:
            self._checked_projects.discard(pname)
        self._refresh_ai_pipeline_bar()

    def _on_toggle_check_all_projects(self):
        visible_names = [
            str(self.list_projects.item(i).data(Qt.ItemDataRole.UserRole) or "")
            for i in range(self.list_projects.count())
        ]
        visible_names = [x for x in visible_names if x]
        if not visible_names:
            return
        all_checked = all(n in self._checked_projects for n in visible_names)
        if all_checked:
            self._checked_projects.difference_update(visible_names)
        else:
            self._checked_projects.update(visible_names)
        self.refresh_projects_list()
        self._refresh_ai_pipeline_bar()

    def _on_stage_tab_changed(self, idx: int):
        st = self.stage_tab_bar.tabData(idx)
        self._current_stage = normalize_gpt_stage(st)
        self._update_stage_header()
        self.refresh_table()

    def _on_slot_status_filter_changed(self, _idx: int):
        self._slot_status_filter = str(self.combo_slot_status_filter.currentData() or "all")
        self.refresh_table()

    def _filtered_tasks_for_view(self) -> list[dict]:
        if not self._current_project_name:
            tasks = [t for t in self.model.tasks if normalize_gpt_stage(t.get("stage")) == self._current_stage]
        else:
            tasks = [
                t for t in self.model.tasks
                if (t.get("project_name") or DEFAULT_PROJECT_NAME) == self._current_project_name
                and normalize_gpt_stage(t.get("stage")) == self._current_stage
            ]
        if self._current_stage == GPT_STAGE_KEYFRAMES:
            tasks.sort(key=lambda t: keyframe_slot_sort_key(self.model.get_task_slot_label(t)))
        else:
            tasks.sort(key=lambda t: (int(t.get("slot_order") or 999999), str(t.get("created_at") or ""), str(t.get("id") or "")))
        return tasks

    def _build_task_alloc_item(self, t: dict, existing_files: list[str] | None = None) -> QTableWidgetItem:
        """构造 Col 5（分配浏览器 / 队列顺序 / 重试轮次），让每个占位的归属与执行链路一目了然。"""
        tid = str(t.get("id") or "")
        st = str(t.get("status") or "pending")
        attempts = int(t.get("attempts") or 0)
        cid_raw = str(t.get("assigned_client") or "").strip()
        cid_short = cid_raw.replace("@gpt", "") if cid_raw else ""

        # 检查是否处于当前活跃批次或错峰排队中
        for binfo in self._active_batches.values():
            tids = list(binfo.get("task_ids") or [])
            if tid in tids:
                pos = tids.index(tid) + 1
                bcid = str(binfo.get("client_id") or cid_raw).replace("@gpt", "")
                if st == "running":
                    it = QTableWidgetItem(f"🔄 {pos}/{len(tids)} · {bcid}")
                    it.setForeground(QColor("#B45309"))
                    it.setBackground(QColor("#FEF3C7"))
                else:
                    it = QTableWidgetItem(f"📋 {pos}/{len(tids)} · {bcid}")
                    it.setForeground(QColor("#1D4ED8"))
                    it.setBackground(QColor("#EFF6FF"))
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                it.setToolTip(f"已分配给浏览器 {binfo.get('client_id')}，本批队列第 {pos}/{len(tids)} 个（累计尝试 {max(1, attempts)} 次）")
                return it
        for d in self._stagger_queue:
            pts = list(d.get("tasks") or [])
            for idx_q, pt in enumerate(pts, start=1):
                if pt.get("task_id") == tid:
                    scid = str(d.get("client_id") or "").replace("@gpt", "")
                    it = QTableWidgetItem(f"⏳ 错峰{idx_q}/{len(pts)} · {scid}")
                    it.setForeground(QColor("#0369A1"))
                    it.setBackground(QColor("#F0F9FF"))
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    it.setToolTip(f"错峰排队等待发往 {d.get('client_id')}（第 {idx_q}/{len(pts)} 个）")
                    return it

        n_files = len(existing_files) if existing_files is not None else len(self.model.find_task_existing_files(t))
        if st == "running":
            txt = f"🔄 {cid_short or '执行中'}" + (f" (试{attempts}次)" if attempts > 1 else "")
            it = QTableWidgetItem(txt)
            it.setForeground(QColor("#B45309"))
            it.setBackground(QColor("#FEF3C7"))
        elif n_files > 0 or (st == "success" and not str(self.model.projects_root_dir or "").strip()):
            att_tail = f" · 试{attempts}次" if attempts > 1 else ""
            txt = f"✅ {cid_short or '已完成'}{att_tail}"
            it = QTableWidgetItem(txt)
            it.setForeground(QColor("#047857"))
        elif st == "failed":
            att_s = f"试{max(1, attempts)}次"
            txt = f"❌ {cid_short} ({att_s})" if cid_short else f"❌ 失败 ({att_s})"
            it = QTableWidgetItem(txt)
            it.setForeground(QColor("#B91C1C"))
            it.setBackground(QColor("#FEE2E2"))
        elif attempts > 0:
            txt = f"🔁 待重派 (已试{attempts}次)"
            it = QTableWidgetItem(txt)
            it.setForeground(QColor("#B45309"))
            it.setBackground(QColor("#FFFBEB"))
        elif self.model.is_empty_prompt_slot(t):
            txt = "⬜ 空位待填词"
            it = QTableWidgetItem(txt)
            it.setForeground(QColor("#7C3AED"))
            it.setBackground(QColor("#F5F3FF"))
        else:
            txt = "⏳ 待分配"
            it = QTableWidgetItem(txt)
            it.setForeground(QColor("#64748B"))
        it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        it.setToolTip(
            f"分配浏览器：{cid_raw or '尚未分配'}\n累计执行次数：{attempts} 次\n当前状态：{st}"
        )
        return it

    # ── 表格渲染与交互 ───────────────────────────────────
    @staticmethod
    def _fast_image_dims(img_path: str) -> str:
        return get_image_dims_cached(str(img_path), fallback="磁盘图")

    def _build_task_status_item(
        self,
        t: dict,
        is_rw_new: bool,
        rw_arch_cnt: int,
        *,
        existing_files: list[str] | None = None,
        stage_has_done: bool = False,
    ) -> QTableWidgetItem:
        review_map = {
            "approved": "✅ 通过",
            "rework": "🔧 需返修",
            "pending": "",
        }
        st = str(t.get("status") or "pending")
        files = existing_files if existing_files is not None else self.model.find_task_existing_files(t)
        n_files = len(files)
        has_root = bool(str(self.model.projects_root_dir or "").strip()) and (t.get("project_name") or DEFAULT_PROJECT_NAME) != DEFAULT_PROJECT_NAME
        if st == "running":
            eff_state = "running"
            st_label, fg, bg = ("🔄 生成中", QColor("#B45309"), QColor("#FEF3C7"))
        elif n_files >= 2:
            eff_state = "duplicate"
            st_label, fg, bg = (f"⚠️ 重复完成 ({n_files}张)", QColor("#B45309"), QColor("#FEF3C7"))
        elif n_files == 1 or (st == "success" and not has_root):
            eff_state = "done"
            st_label, fg, bg = ("✅ 已完成 (1张)" if n_files == 1 else "✅ 已完成", QColor("#047857"), QColor("#DCFCE7"))
        elif st == "failed":
            eff_state = "failed"
            st_label, fg, bg = ("❌ 失败", QColor("#B91C1C"), QColor("#FEE2E2"))
        elif self.model.is_empty_prompt_slot(t):
            eff_state = "empty_prompt"
            st_label, fg, bg = ("➕ 空位 (待写词)", QColor("#7C3AED"), QColor("#F3E8FF"))
        else:
            eff_state = "missing"
            if bool(t.get("is_insert_slot")):
                st_label, fg, bg = ("⏳ 空位待生图 (已写词)", QColor("#0F766E"), QColor("#ECFEFF"))
            elif stage_has_done:
                st_label, fg, bg = ("⬜ 未完成 (缺图)", QColor("#92400E"), QColor("#FFFBEB"))
            else:
                st_label, fg, bg = ("⏳ 未完成 (待生成)", QColor("#475569"), None)

        rstat_task = normalize_review_status(t.get("review_status"))
        rv_tag = review_map.get(rstat_task, "")
        rw_new_tag = "✨ 返修新图" if is_rw_new and rstat_task != "rework" else ""
        tag_parts = [p for p in (rw_new_tag, rv_tag) if p]
        rv_tail = f" | {' · '.join(tag_parts)}" if tag_parts else ""
        msg_str = str(t.get("message") or "")
        msg_tail = f": {msg_str}" if (eff_state in ("failed", "running") and msg_str) else ""
        st_it = QTableWidgetItem(f"{st_label}{rv_tail}{msg_tail}")
        if rstat_task == "rework":
            st_it.setForeground(fg)
            st_it.setBackground(QColor("#FFF7ED"))
        elif is_rw_new and rstat_task == "pending":
            st_it.setForeground(QColor("#6D28D9"))
            st_it.setBackground(QColor("#F3E8FF"))
        else:
            st_it.setForeground(fg)
            if bg:
                st_it.setBackground(bg)
        tip_lines = [
            x for x in (
                f"磁盘实图数：{n_files} 张" + ("（⚠️ 存在重复多图，右键可「⭐ 去重·只留主图」）" if n_files >= 2 else ("（⬜ 缺图未完成）" if n_files == 0 else "")),
                msg_str,
                f"✨ 返修后重新生成（旧版归档 {max(1, rw_arch_cnt)} 张，审核标记通过后自动消除）" if is_rw_new else "",
                f"上次返修意见: {t.get('last_rework_note')}" if t.get("last_rework_note") else "",
                f"审核备注: {t.get('review_note')}" if t.get("review_note") else "",
            )
            if x
        ]
        st_it.setToolTip("\n".join(tip_lines) if tip_lines else st_label)
        return st_it

    def _update_single_task_row_inplace(self, task_id: str) -> bool:
        """高频运行心跳（如进度文字变化）原地更新单行分配列与状态列，避免整表重建和缩略图重绘。"""
        tid = str(task_id or "")
        if not tid:
            return False
        t = self.model.get_task(tid)
        if not t:
            return False
        for r, rd in enumerate(self._visible_rows):
            if rd.get("kind") == "task" and rd.get("task_id") == tid:
                rd["task"] = t
                if r < self.tbl_tasks.rowCount():
                    ef = rd.get("existing_files") or []
                    self.tbl_tasks.setItem(r, 5, self._build_task_alloc_item(t, ef))
                    st_it = self._build_task_status_item(
                        t,
                        bool(rd.get("is_reworked_new")),
                        int(rd.get("rework_archive_count") or 0),
                        existing_files=ef,
                    )
                    self.tbl_tasks.setItem(r, 7, st_it)
                return True
        return False

    def refresh_table(self):
        self._update_stage_header()
        view_tasks = self._filtered_tasks_for_view()
        all_rows_data: list[dict] = []
        seen_paths: set[str] = set()

        cnt_single_done = 0
        cnt_dup_done = 0
        cnt_running = 0
        cnt_fail = 0
        cnt_missing = 0
        cnt_empty_prompt = 0
        has_defined_slots = len(view_tasks) > 0
        has_root = bool(str(self.model.projects_root_dir or "").strip()) and bool(self._current_project_name and self._current_project_name != DEFAULT_PROJECT_NAME)

        with self.model.batch_dir_cache():
            for slot_no, t in enumerate(view_tasks, start=1):
                existing_files = self.model.find_task_existing_files(t)
                for fp in existing_files:
                    seen_paths.add(str(fp).lower())
                is_rw_new, rw_arch_cnt = self.model.is_task_rework_regenerated(t, existing_files)
                tst = str(t.get("status") or "pending")
                n_ef = len(existing_files)
                is_empty_prompt = False
                if tst == "running":
                    eff_bucket = "running"
                    cnt_running += 1
                elif n_ef >= 2:
                    eff_bucket = "duplicate"
                    cnt_dup_done += 1
                elif n_ef == 1 or (tst == "success" and not has_root):
                    eff_bucket = "done"
                    cnt_single_done += 1
                elif tst == "failed":
                    eff_bucket = "failed"
                    cnt_fail += 1
                elif self.model.is_empty_prompt_slot(t):
                    eff_bucket = "empty_prompt"
                    is_empty_prompt = True
                    cnt_missing += 1
                    cnt_empty_prompt += 1
                else:
                    eff_bucket = "missing"
                    cnt_missing += 1
                all_rows_data.append({
                    "kind": "task",
                    "slot_no": slot_no,
                    "task_id": t["id"],
                    "task": t,
                    "existing_files": existing_files,
                    "eff_bucket": eff_bucket,
                    "is_empty_prompt": is_empty_prompt,
                    "is_reworked_new": is_rw_new,
                    "rework_archive_count": rw_arch_cnt,
                })

            disk_only_count = 0
            if self._current_project_name and self._current_project_name != DEFAULT_PROJECT_NAME:
                notes_items = self.model.load_project_review_notes(self._current_project_name).get("items") or {}
                for fp in self.model.scan_stage_disk_images(self._current_project_name, self._current_stage):
                    low = str(fp).lower()
                    if low in seen_paths:
                        continue
                    seen_paths.add(low)
                    p_obj = Path(fp)
                    rec = notes_items.get(f"disk::{self._current_stage}::{p_obj.name}") or {}
                    is_rw_new, rw_arch_cnt = self.model.is_disk_image_rework_regenerated(
                        self._current_project_name,
                        self._current_stage,
                        fp,
                        notes_items=notes_items,
                    )
                    all_rows_data.append({
                        "kind": "disk",
                        "slot_no": 0,
                        "task_id": "",
                        "image_path": fp,
                        "project_name": self._current_project_name,
                        "stage": self._current_stage,
                        "name": p_obj.stem,
                        "eff_bucket": "orphan" if has_defined_slots else "disk_ok",
                        "is_orphan": has_defined_slots,
                        "review_status": normalize_review_status(rec.get("review_status") or "pending"),
                        "review_note": str(rec.get("review_note") or "").strip(),
                        "is_reworked_new": is_rw_new,
                        "rework_archive_count": rw_arch_cnt,
                    })
                    disk_only_count += 1

        # 更新固定占位体检栏（永远展示全阶段真实计数，不受下拉筛选隐藏影响）
        cnt_done_total = cnt_single_done + cnt_dup_done
        if hasattr(self, "lbl_slot_audit"):
            if has_defined_slots:
                parts = [f"📌 固定占位 {len(view_tasks)}"]
                parts.append(f"✅ 单图 {cnt_single_done}")
                if cnt_dup_done > 0:
                    parts.append(f"⚠️ 重复多图 {cnt_dup_done}")
                if cnt_running > 0:
                    parts.append(f"🔄 执行中 {cnt_running}")
                if cnt_empty_prompt > 0:
                    parts.append(f"➕ 空位待写词 {cnt_empty_prompt}")
                parts.append(f"⏳ 未完成 {cnt_missing}")
                if cnt_fail > 0:
                    parts.append(f"❌ 失败 {cnt_fail}")
                if disk_only_count > 0:
                    parts.append(f"❓ 清单外散图 {disk_only_count}")
                self.lbl_slot_audit.setText(" | ".join(parts))
                if cnt_dup_done > 0 or cnt_fail > 0 or disk_only_count > 0:
                    self.lbl_slot_audit.setStyleSheet(
                        "font-size:11px;font-weight:bold;color:#92400E;background:#FFFBEB;"
                        "border:1px solid #F59E0B;border-radius:4px;padding:3px 8px;"
                    )
                elif cnt_empty_prompt > 0:
                    self.lbl_slot_audit.setStyleSheet(
                        "font-size:11px;font-weight:bold;color:#6D28D9;background:#F5F3FF;"
                        "border:1px solid #C4B5FD;border-radius:4px;padding:3px 8px;"
                    )
                elif cnt_missing == 0 and cnt_running == 0:
                    self.lbl_slot_audit.setStyleSheet(
                        "font-size:11px;font-weight:bold;color:#065F46;background:#ECFDF5;"
                        "border:1px solid #10B981;border-radius:4px;padding:3px 8px;"
                    )
                else:
                    self.lbl_slot_audit.setStyleSheet(
                        "font-size:11px;font-weight:bold;color:#0F172A;background:#F8FAFC;"
                        "border:1px solid #CBD5E1;border-radius:4px;padding:3px 8px;"
                    )
            else:
                self.lbl_slot_audit.setText(
                    f"📁 磁盘实图 {disk_only_count} 张（当前阶段尚未导入固定占位清单，可点「➕ 添加 / 📥 导入」建立固定占位）"
                )
                self.lbl_slot_audit.setStyleSheet(
                    "font-size:11px;font-weight:bold;color:#475569;background:#F8FAFC;"
                    "border:1px solid #CBD5E1;border-radius:4px;padding:3px 8px;"
                )

        rows_data = list(all_rows_data)
        sf = str(getattr(self, "_slot_status_filter", "all") or "all")
        if sf == "empty_prompt":
            rows_data = [rd for rd in rows_data if rd.get("eff_bucket") == "empty_prompt"]
        elif sf == "incomplete":
            rows_data = [rd for rd in rows_data if rd.get("eff_bucket") in ("missing", "empty_prompt", "failed")]
        elif sf == "failed":
            rows_data = [rd for rd in rows_data if rd.get("eff_bucket") == "failed"]
        elif sf == "duplicate":
            rows_data = [rd for rd in rows_data if rd.get("eff_bucket") == "duplicate"]
        elif sf == "done":
            rows_data = [rd for rd in rows_data if rd.get("eff_bucket") in ("done", "duplicate", "disk_ok")]
        elif sf == "running":
            rows_data = [rd for rd in rows_data if rd.get("eff_bucket") == "running"]
        elif sf == "reworked_new":
            rows_data = [rd for rd in rows_data if rd.get("is_reworked_new")]
        elif sf == "orphan":
            rows_data = [rd for rd in rows_data if rd.get("kind") == "disk"]

        if self.chk_only_reworked_new.isChecked():
            rows_data = [rd for rd in rows_data if rd.get("is_reworked_new")]

        self._visible_rows = rows_data
        self._visible_task_ids = [rd["task_id"] for rd in rows_data if rd["kind"] == "task"]

        review_map = {
            "approved": "✅ 通过",
            "rework": "🔧 需返修",
            "pending": "",
        }

        stage_has_done = cnt_done_total > 0
        cnt_rw_new = sum(1 for rd in rows_data if rd.get("is_reworked_new"))
        bold_font = QFont()
        bold_font.setBold(True)

        self.tbl_tasks.setUpdatesEnabled(False)
        try:
            self.tbl_tasks.setRowCount(0)
            self.tbl_tasks.setRowCount(len(rows_data))

            for r, rd in enumerate(rows_data):
                is_rw_new = bool(rd.get("is_reworked_new"))
                rw_arch_cnt = int(rd.get("rework_archive_count") or 0)
                if rd["kind"] == "disk":
                    fp = rd["image_path"]
                    is_orphan = bool(rd.get("is_orphan"))
                    chk = QTableWidgetItem("⚠️" if is_orphan else "🖼️")
                    chk.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.tbl_tasks.setItem(r, 0, chk)

                    idx_it = QTableWidgetItem("❓外" if is_orphan else str(r + 1))
                    idx_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if is_orphan:
                        idx_it.setForeground(QColor("#C2410C"))
                        idx_it.setFont(bold_font)
                    self.tbl_tasks.setItem(r, 1, idx_it)

                    prev_it = QTableWidgetItem()
                    prev_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    pix = load_scaled_pixmap_cached(fp, 38, 38)
                    if not pix.isNull():
                        prev_it.setIcon(QIcon(pix))
                    else:
                        prev_it.setText("🖼️")
                    prev_it.setToolTip(f"双击查看大图：{fp}")
                    self.tbl_tasks.setItem(r, 2, prev_it)

                    disp_name = f"✨ {rd['name']}" if is_rw_new else rd["name"]
                    nm_it = QTableWidgetItem(disp_name)
                    nm_it.setFont(bold_font)
                    if is_rw_new:
                        nm_it.setForeground(QColor("#6D28D9"))
                        nm_it.setToolTip(f"✨ 返修新图（同目录 返修/ 已归档旧图 {rw_arch_cnt} 张），双击审片或右键标记通过")
                    elif is_orphan:
                        nm_it.setForeground(QColor("#C2410C"))
                        nm_it.setToolTip(f"⚠️ 此磁盘图片不在本阶段 {len(view_tasks)} 个固定占位清单内（可能是命名不匹配或手动多放的图）")
                    self.tbl_tasks.setItem(r, 3, nm_it)

                    ref_it = QTableWidgetItem(self._fast_image_dims(fp))
                    ref_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.tbl_tasks.setItem(r, 4, ref_it)

                    alloc_it = QTableWidgetItem("⚠️ 清单外" if is_orphan else "📁 磁盘")
                    alloc_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    alloc_it.setForeground(QColor("#C2410C") if is_orphan else QColor("#64748B"))
                    self.tbl_tasks.setItem(r, 5, alloc_it)

                    rnote = rd["review_note"]
                    desc_txt = (
                        f"📝 {rnote}" if rnote
                        else (
                            "⚠️ 磁盘多出的图片（未匹配任何固定占位，请检查文件名或移入返修/删除）"
                            if is_orphan
                            else ("✨ 返修后重新生成待验收（双击查看大图 / 右键标记通过）" if is_rw_new else "📁 磁盘已有成品图（双击查看大图 / 右键审片或移入返修）")
                        )
                    )
                    pr_it = QTableWidgetItem(desc_txt.replace("\n", " ")[:120])
                    pr_it.setForeground(QColor("#C2410C") if (rnote or is_orphan) else (QColor("#6D28D9") if is_rw_new else QColor("#64748B")))
                    pr_it.setToolTip(rnote or fp)
                    self.tbl_tasks.setItem(r, 6, pr_it)

                    rstat = rd["review_status"]
                    rv_tag = review_map.get(rstat, "")
                    rw_new_tag = "✨ 返修新图" if is_rw_new and rstat != "rework" else ""
                    st_txt = "⚠️ 额外多余图 (不在清单内)" if is_orphan else "📁 磁盘已落盘"
                    if rw_new_tag:
                        st_txt += f" | {rw_new_tag}"
                    if rv_tag:
                        st_txt += f" | {rv_tag}"
                    st_it = QTableWidgetItem(st_txt)
                    if is_orphan:
                        st_it.setForeground(QColor("#C2410C"))
                        st_it.setBackground(QColor("#FFF7ED"))
                    elif rstat == "rework":
                        st_it.setForeground(QColor("#EA580C"))
                        st_it.setBackground(QColor("#FFF7ED"))
                    elif rstat == "approved":
                        st_it.setForeground(QColor("#047857"))
                        st_it.setBackground(QColor("#DCFCE7"))
                    elif is_rw_new:
                        st_it.setForeground(QColor("#6D28D9"))
                        st_it.setBackground(QColor("#F3E8FF"))
                    else:
                        st_it.setForeground(QColor("#047857"))
                    tip_extra = f"\n✨ 返修归档旧图：{rw_arch_cnt} 张" if is_rw_new else ""
                    st_it.setToolTip(f"磁盘路径：{fp}{tip_extra}" + (f"\n审核备注：{rnote}" if rnote else ""))
                    self.tbl_tasks.setItem(r, 7, st_it)

                    out_it = QTableWidgetItem(Path(fp).name)
                    out_it.setToolTip(fp)
                    self.tbl_tasks.setItem(r, 8, out_it)
                    continue

                t = rd["task"]
                tid = t["id"]
                slot_no = int(rd.get("slot_no") or (r + 1))
                existing_files = rd["existing_files"]
                raw_name = str(t.get("name") or tid)
                is_kf_task = normalize_gpt_stage(t.get("stage")) == GPT_STAGE_KEYFRAMES
                slot_lbl = self.model.get_task_slot_label(t)

                is_empty_prompt = bool(rd.get("is_empty_prompt")) or self.model.is_empty_prompt_slot(t)
                is_insert_origin = bool(t.get("is_insert_slot"))

                chk = QTableWidgetItem("☑" if tid in self._checked_ids else "☐")
                chk.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.tbl_tasks.setItem(r, 0, chk)

                slot_tag = slot_lbl if (is_kf_task and slot_lbl) else (f"#{slot_no:02d}➕" if is_empty_prompt else f"#{slot_no:02d}")
                idx_it = QTableWidgetItem(slot_tag)
                idx_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                idx_it.setFont(bold_font)
                idx_it.setForeground(QColor("#7C3AED") if is_empty_prompt else (QColor("#0F766E") if not is_kf_task else QColor("#2563EB")))
                if is_empty_prompt:
                    idx_it.setBackground(QColor("#F5F3FF"))
                idx_it.setToolTip(f"固定占位序号：{slot_tag}（第 {slot_no}/{len(view_tasks)} 个，除非手动删除占位否则永久保留）")
                self.tbl_tasks.setItem(r, 1, idx_it)

                # Col 2: 38x38 预览缩略图或空缺状态
                prev_it = QTableWidgetItem()
                prev_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if existing_files:
                    pix = load_scaled_pixmap_cached(existing_files[0], 38, 38)
                    if not pix.isNull():
                        prev_it.setIcon(QIcon(pix))
                    else:
                        prev_it.setText("🖼️")
                    dup_tip = f"\n⚠️ 检测到 {len(existing_files)} 张重复图！双击对比或右键「⭐ 去重·只留主图」" if len(existing_files) >= 2 else ""
                    prev_it.setToolTip(f"双击查看大图：{existing_files[0]}{dup_tip}")
                else:
                    if is_empty_prompt:
                        prev_it.setText("➕空位")
                        prev_it.setFont(bold_font)
                        prev_it.setForeground(QColor("#7C3AED"))
                        prev_it.setBackground(QColor("#F5F3FF"))
                        prev_it.setToolTip(f"补插预留空位（期望文件：{slot_lbl}.png），双击填写描述词或由 AI 返修填入")
                    elif t.get("last_rework_note"):
                        prev_it.setText("🔧空槽")
                        prev_it.setForeground(QColor("#EA580C"))
                        prev_it.setToolTip(f"旧图已归档返修：{t.get('last_rework_note')}")
                    elif is_insert_origin:
                        prev_it.setText("➕待生")
                        prev_it.setForeground(QColor("#0F766E"))
                        prev_it.setToolTip(f"补插空位已写词，等待生成（期望文件：{slot_lbl}.png）")
                    else:
                        prev_it.setText("⬜缺图")
                        prev_it.setForeground(QColor("#B45309") if stage_has_done else QColor("#94A3B8"))
                        prev_it.setToolTip(f"当前固定占位缺少成品图（期望文件：{slot_lbl}.png）")
                self.tbl_tasks.setItem(r, 2, prev_it)

                shown_name = slot_lbl if (is_kf_task and slot_lbl) else raw_name
                if is_rw_new:
                    disp_name = f"✨ {shown_name}"
                elif is_empty_prompt:
                    disp_name = f"➕ {shown_name}"
                else:
                    disp_name = shown_name
                nm_it = QTableWidgetItem(disp_name)
                nm_it.setFont(bold_font)
                tip_parts = [f"固定占位 #{slot_no:02d}/{len(view_tasks)} · 期望主文件：{slot_lbl}.png"]
                if is_kf_task and raw_name and raw_name != slot_lbl:
                    tip_parts.append(f"原任务名：{raw_name}")
                if is_empty_prompt:
                    nm_it.setForeground(QColor("#6D28D9"))
                    nm_it.setBackground(QColor("#F5F3FF"))
                    tip_parts.append("➕ 补插预留空位（双击直接填写描述词，或用 AI 返修自动生成提示词）")
                elif len(existing_files) >= 2:
                    nm_it.setForeground(QColor("#B45309"))
                    tip_parts.append(f"⚠️ 存在 {len(existing_files)} 张重复图：" + ", ".join(Path(x).name for x in existing_files))
                elif is_rw_new:
                    nm_it.setForeground(QColor("#6D28D9"))
                    last_note = str(t.get("last_rework_note") or "").strip()
                    tip_parts.append(f"✨ 返修后重新生成待验收（已归档旧图 {max(1, rw_arch_cnt)} 张）")
                    if last_note:
                        tip_parts.append(f"📌 上次返修意见：{last_note}")
                nm_it.setToolTip("\n".join(tip_parts))
                self.tbl_tasks.setItem(r, 3, nm_it)

                imgs = t.get("images") or t.get("image_paths") or []
                sz_s = str(t.get("size") or "").strip()
                if not imgs:
                    img_txt = "待配图" if is_empty_prompt else "无"
                elif len(imgs) > 3 and self.chk_collage_over_3.isChecked():
                    img_txt = f"{len(imgs)}张(拼)"
                else:
                    img_txt = f"{len(imgs)}张"
                col4_txt = f"{img_txt}·{sz_s}" if sz_s else img_txt
                img_it = QTableWidgetItem(col4_txt)
                img_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                c4_tip = [f"尺寸：{sz_s or '默认'}"]
                if imgs:
                    c4_tip.append("参考图：\n" + "\n".join(str(x) for x in imgs))
                img_it.setToolTip("\n".join(c4_tip))
                self.tbl_tasks.setItem(r, 4, img_it)

                # Col 5: 独立分配浏览器 / 轮次列
                self.tbl_tasks.setItem(r, 5, self._build_task_alloc_item(t, existing_files))

                pr = str(t.get("prompt") or "")
                if not pr.strip() and is_empty_prompt:
                    a_nm = str(t.get("insert_after_name") or "").strip()
                    b_nm = str(t.get("insert_before_name") or "").strip()
                    if a_nm and b_nm:
                        pos_hint = f"插在「{a_nm}」与「{b_nm}」之间"
                    elif a_nm:
                        pos_hint = f"插在「{a_nm}」之后"
                    elif b_nm:
                        pos_hint = f"插在「{b_nm}」之前"
                    else:
                        pos_hint = "新增补插空位"
                    inote = str(t.get("insert_note") or "").strip()
                    note_part = f" | 📝 {inote}" if inote else ""
                    shown_pr = f"📌 {pos_hint}{note_part}（双击填词 / 点 AI 返修）"
                    pr_it = QTableWidgetItem(shown_pr[:120] + ("…" if len(shown_pr) > 120 else ""))
                    pr_it.setForeground(QColor("#6D28D9"))
                    pr_it.setBackground(QColor("#F5F3FF"))
                    pr_it.setToolTip(f"{pos_hint}\n备注：{inote or '暂无'}\n双击此行可立即填写描述词与参考图。")
                else:
                    pr_it = QTableWidgetItem(pr.replace("\n", " ")[:120] + ("…" if len(pr) > 120 else ""))
                    pr_it.setToolTip(pr)
                self.tbl_tasks.setItem(r, 6, pr_it)

                st_it = self._build_task_status_item(
                    t,
                    is_rw_new,
                    rw_arch_cnt,
                    existing_files=existing_files,
                    stage_has_done=stage_has_done,
                )
                self.tbl_tasks.setItem(r, 7, st_it)

                if existing_files:
                    if len(existing_files) == 1:
                        out_txt = Path(existing_files[0]).name
                        out_it = QTableWidgetItem(out_txt)
                    else:
                        out_txt = f"⚠️ 重复 {len(existing_files)}张 ({Path(existing_files[0]).name})"
                        out_it = QTableWidgetItem(out_txt)
                        out_it.setForeground(QColor("#B45309"))
                        out_it.setFont(bold_font)
                    out_tip = "\n".join(existing_files)
                else:
                    out_txt = f"➕ 预留空位 ({slot_lbl}.png)" if is_empty_prompt else f"⬜ 缺图 ({slot_lbl}.png)"
                    out_it = QTableWidgetItem(out_txt)
                    out_it.setForeground(QColor("#7C3AED") if is_empty_prompt else QColor("#94A3B8"))
                    out_tip = f"期望落盘目录：{self.model.resolve_task_output_dir(t)}\n期望文件名：{slot_lbl}.png"
                out_it.setToolTip(out_tip)
                self.tbl_tasks.setItem(r, 8, out_it)
        finally:
            self.tbl_tasks.setUpdatesEnabled(True)

        all_pending = sum(1 for t in self.model.tasks if t.get("status") == "pending")
        all_rework = sum(1 for t in self.model.tasks if normalize_review_status(t.get("review_status")) == "rework")
        dup_tail = f" · ⚠️重复 {cnt_dup_done}" if cnt_dup_done else ""
        empty_tail = f" · ➕空位 {cnt_empty_prompt}" if cnt_empty_prompt else ""
        disk_tail = f" · ❓清单外 {disk_only_count}" if (has_defined_slots and disk_only_count) else (f" · 磁盘图 {disk_only_count}" if disk_only_count else "")
        rw_new_tail = f" · ✨返修新图 {cnt_rw_new}" if cnt_rw_new else ""
        self.lbl_summary.setText(
            f"本阶段 {len(view_tasks)} 占位{empty_tail}{dup_tail}{disk_tail}{rw_new_tail}（未完成 {cnt_missing} · 已完成 {cnt_done_total} · 失败 {cnt_fail}）"
            f" | 全局 {len(self.model.tasks)} 条（待生成 {all_pending} · 需返修 {all_rework}）"
        )

    def _selected_or_checked_ids(self) -> list[str]:
        if self._checked_ids:
            in_view = [tid for tid in self._visible_task_ids if tid in self._checked_ids]
            if in_view:
                return in_view
        rows = sorted({idx.row() for idx in self.tbl_tasks.selectedIndexes()})
        out: list[str] = []
        for r in rows:
            if 0 <= r < len(self._visible_rows) and self._visible_rows[r]["kind"] == "task":
                out.append(self._visible_rows[r]["task_id"])
        return out

    def _on_cell_clicked(self, row: int, col: int):
        if col != 0 or not (0 <= row < len(self._visible_rows)):
            return
        rd = self._visible_rows[row]
        if rd["kind"] != "task":
            return
        tid = rd["task_id"]
        if tid in self._checked_ids:
            self._checked_ids.remove(tid)
            self.tbl_tasks.item(row, 0).setText("☐")
        else:
            self._checked_ids.add(tid)
            self.tbl_tasks.item(row, 0).setText("☑")

    def _open_task_lightbox(self, target_id_or_path: str) -> bool:
        entries: list[dict] = []
        start_idx = -1
        for rd in self._visible_rows:
            if rd["kind"] == "disk":
                fp = rd["image_path"]
                if target_id_or_path == fp and start_idx < 0:
                    start_idx = len(entries)
                entries.append({
                    "entry_key": f"disk::{rd['stage']}::{Path(fp).name}",
                    "task_id": "",
                    "project_name": rd["project_name"],
                    "stage": rd["stage"],
                    "name": rd["name"],
                    "size": "",
                    "prompt": "",
                    "ref_images": [],
                    "image_path": fp,
                    "target_dir": str(Path(fp).parent),
                    "review_status": rd.get("review_status") or "pending",
                    "review_note": rd.get("review_note") or "",
                    "is_reworked_new": bool(rd.get("is_reworked_new")),
                    "rework_archive_count": int(rd.get("rework_archive_count") or 0),
                    "last_rework_note": "",
                })
                continue

            t = rd["task"]
            existing = rd["existing_files"]
            if not existing:
                continue
            target_dir = str(self.model.resolve_task_output_dir(t))
            for i, fp in enumerate(existing, start=1):
                if (target_id_or_path == t["id"] or target_id_or_path == fp) and start_idx < 0:
                    start_idx = len(entries)
                entries.append({
                    "entry_key": f"task::{t['id']}::{i}",
                    "task_id": t["id"],
                    "project_name": t.get("project_name") or DEFAULT_PROJECT_NAME,
                    "stage": normalize_gpt_stage(t.get("stage")),
                    "name": (t.get("name") or t["id"]) if len(existing) == 1 else f"{t.get('name') or t['id']} (#{i})",
                    "size": t.get("size") or "",
                    "prompt": t.get("prompt") or "",
                    "ref_images": list(t.get("images") or []),
                    "image_path": fp,
                    "target_dir": target_dir,
                    "review_status": t.get("review_status") or "pending",
                    "review_note": t.get("review_note") or "",
                    "is_reworked_new": bool(rd.get("is_reworked_new")),
                    "rework_archive_count": int(rd.get("rework_archive_count") or 0),
                    "last_rework_note": str(t.get("last_rework_note") or "").strip(),
                })
        if start_idx < 0 or not entries:
            return False
        dlg = _ImageLightboxDialog(entries, start_idx, self.model, parent=self)
        has_changes = [False]
        dlg.changed.connect(lambda: has_changes.__setitem__(0, True))
        dlg.exec()
        if has_changes[0]:
            self.refresh_all()
        return True

    def _on_cell_double_clicked(self, row: int, col: int):
        if not (0 <= row < len(self._visible_rows)):
            return
        rd = self._visible_rows[row]
        if rd["kind"] == "disk":
            self._open_task_lightbox(rd["image_path"])
            return
        tid = rd["task_id"]
        t = self.model.get_task(tid)
        if not t:
            return
        if col == 2 and self._open_task_lightbox(tid):
            return
        dlg = _GptTaskEditDialog(
            t,
            default_project_name=self._current_project_name or DEFAULT_PROJECT_NAME,
            default_stage=self._current_stage,
            project_choices=self.model.discover_project_names(),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.model.update_task(tid, **dlg.values())
            self.refresh_all()

    def _on_context_menu(self, pos):
        it_at = self.tbl_tasks.itemAt(pos)
        clicked_row = it_at.row() if it_at else self.tbl_tasks.currentRow()
        if 0 <= clicked_row < len(self._visible_rows) and self._visible_rows[clicked_row]["kind"] == "disk":
            rd = self._visible_rows[clicked_row]
            fp = rd["image_path"]
            menu = QMenu(self)
            act_lightbox = menu.addAction("🔍 查看高清大图 / 审片")
            act_ins_after = menu.addAction("➕ 在此图之后插入空位")
            menu.addSeparator()
            act_approve = menu.addAction("✅ 标记为已通过")
            act_rework_note = menu.addAction("🔧 标记需返修并填写意见...")
            act_archive = menu.addAction("📦 移入同级「返修/」目录")
            act_open_dir = menu.addAction("📁 打开所属阶段文件夹")
            act_save_atlas = menu.addAction("⭐ 收藏该图到 📚 创作图鉴...")
            chosen = menu.exec(self.tbl_tasks.viewport().mapToGlobal(pos))
            if not chosen:
                return
            if chosen == act_ins_after:
                self.on_insert_empty_slot(anchor_row=clicked_row, before=False)
                return
            if chosen == act_save_atlas:
                self._quick_save_to_atlas(rd.get("project_name") or "", str(Path(fp).stem), "", [fp])
                return
            if chosen == act_lightbox:
                self._open_task_lightbox(fp)
            elif chosen == act_approve:
                self.model.set_disk_image_review(rd["project_name"], rd["stage"], fp, review_status="approved")
                self.refresh_all()
            elif chosen == act_rework_note:
                note, ok = QInputDialog.getMultiLineText(
                    self,
                    "🔧 填写图片返修意见",
                    f"图片：{Path(fp).name}",
                    rd.get("review_note") or "",
                )
                if ok:
                    self.model.set_disk_image_review(rd["project_name"], rd["stage"], fp, review_status="rework", review_note=note.strip())
                    self.refresh_all()
            elif chosen == act_archive:
                self.model.rework_disk_image(rd["project_name"], rd["stage"], fp, clear_review_note=False)
                self.refresh_all()
            elif chosen == act_open_dir:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(fp).parent)))
            return

        ids = self._selected_or_checked_ids()
        if not ids:
            if self._current_project_name and self._current_project_name != DEFAULT_PROJECT_NAME:
                menu = QMenu(self)
                act_ins_end = menu.addAction("➕ 在当前阶段末尾插入空位")
                if menu.exec(self.tbl_tasks.viewport().mapToGlobal(pos)) == act_ins_end:
                    self.on_insert_empty_slot(anchor_row=None, before=False)
            return
        anchor_row = clicked_row if (0 <= clicked_row < len(self._visible_rows)) else None
        dup_ids = [tid for tid in ids if len(self.model.find_task_existing_files(self.model.get_task(tid) or {})) >= 2]
        menu = QMenu(self)
        act_lightbox = menu.addAction("🔍 查看高清大图 / 审片")
        act_run_selected = menu.addAction(f"🎯 仅执行所选占位 ({len(ids)} 条)")
        act_ins_before = menu.addAction("➕ 在此行之前插入空位")
        act_ins_after = menu.addAction("➕ 在此行之后插入空位")
        act_dedup = menu.addAction(f"⭐ 去重·只留主图 ({len(dup_ids)} 个重复占位)") if dup_ids else None
        menu.addSeparator()
        act_approve = menu.addAction(f"✅ 标记通过 / 确认返修新图 ({len(ids)} 条)")
        act_edit = menu.addAction("✏️ 编辑 / 填写空位描述词")
        act_reset = menu.addAction(f"🔄 重置所选为待生成 ({len(ids)} 条)")
        act_rework = menu.addAction(f"🔧 移入「返修/」并重置为待生成 ({len(ids)} 条)")
        act_open_out = menu.addAction("📁 打开所属阶段文件夹")
        act_save_atlas = menu.addAction("⭐ 收藏当前产物到 📚 创作图鉴...")
        menu.addSeparator()
        act_del = menu.addAction(f"🗑️ 删除固定占位 ({len(ids)} 条，将从清单移除)")
        chosen = menu.exec(self.tbl_tasks.viewport().mapToGlobal(pos))
        if not chosen:
            return
        if chosen == act_ins_before:
            self.on_insert_empty_slot(anchor_row=anchor_row, before=True)
            return
        if chosen == act_ins_after:
            self.on_insert_empty_slot(anchor_row=anchor_row, before=False)
            return
        if chosen == act_save_atlas:
            t0 = self.model.get_task(ids[0]) or {}
            files = self.model.find_task_existing_files(t0)
            cat_def = "character" if normalize_gpt_stage(t0.get("stage")) == GPT_STAGE_ASSETS else "image_look"
            self._quick_save_to_atlas(
                str(t0.get("project_name") or ""),
                str(t0.get("name") or t0.get("task_id") or ""),
                str(t0.get("prompt") or ""),
                files,
                default_category=cat_def,
            )
            return
        if chosen == act_lightbox:
            if not self._open_task_lightbox(ids[0]):
                QMessageBox.information(self, "提示", "该任务磁盘上暂无可预览的生成图片。")
        elif chosen == act_run_selected:
            for tid in ids:
                t_sel = self.model.get_task(tid)
                if t_sel and t_sel.get("status") == "failed":
                    self.model.update_task(tid, status="pending", message="用户指定重新执行")
            self.on_start_run(only_task_ids=set(ids))
        elif act_dedup is not None and chosen == act_dedup:
            removed_total = 0
            for tid in dup_ids:
                res_d = self.model.keep_primary_image_for_task(tid)
                removed_total += int(res_d.get("removed_count") or 0)
            self.refresh_all()
            self._log(f"⭐ 已对 {len(dup_ids)} 个重复占位完成去重，共将 {removed_total} 张多余副本安全移入「已删除/」")
        elif chosen == act_approve:
            for tid in ids:
                self.model.set_task_review(tid, review_status="approved")
            self.refresh_all()
        elif chosen == act_edit:
            t = self.model.get_task(ids[0])
            if t:
                dlg = _GptTaskEditDialog(
                    t,
                    default_project_name=self._current_project_name or DEFAULT_PROJECT_NAME,
                    default_stage=self._current_stage,
                    project_choices=self.model.discover_project_names(),
                    parent=self,
                )
                if dlg.exec() == QDialog.DialogCode.Accepted:
                    self.model.update_task(ids[0], **dlg.values())
                    self.refresh_all()
        elif chosen == act_reset:
            for tid in ids:
                self.model.update_task(tid, status="pending", message="", assigned_client="")
            self.refresh_all()
        elif chosen == act_rework:
            self._rework_task_ids(ids)
        elif chosen == act_open_out:
            t = self.model.get_task(ids[0])
            if t:
                target_dir = self.model.resolve_task_output_dir(t)
                target_dir.mkdir(parents=True, exist_ok=True)
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(target_dir)))
        elif chosen == act_del:
            ans = QMessageBox.question(
                self,
                "确认删除固定占位",
                f"确定将选中的 {len(ids)} 个固定占位从清单中永久移除吗？\n"
                "（如只需删除错误图片并保留空占位重刷，请用「🔧 移入返修」或打开「🖼️ 看图与返修」按 Delete 删图留占位）",
            )
            if ans == QMessageBox.StandardButton.Yes:
                self.model.delete_tasks(ids, mode="ids")
                self._checked_ids.difference_update(ids)
                self.refresh_all()

    def _on_project_context_menu(self, pos):
        item = self.list_projects.itemAt(pos)
        if not item:
            return
        pname = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not pname:
            return
        st_info = item.data(Qt.ItemDataRole.UserRole + 3) or {}
        is_manual_story = self.model.is_project_story_marked(pname)
        story_dir = str(st_info.get("story_dir") or "").strip()
        story_name = str(st_info.get("story_name") or "").strip()

        menu = QMenu(self)
        act_open_root = menu.addAction("📁 打开大任务根目录")
        act_open_assets = menu.addAction("🟢 打开 02_资产库_Batch1")
        act_open_kf = menu.addAction("🎬 打开 03_剧情关键帧_Batch2")
        menu.addSeparator()
        act_review = menu.addAction("🖼️ 打开看图与返修工作台")
        act_copy_brief = menu.addAction("📋 复制本大任务返修清单")
        act_add_task = menu.addAction("➕ 在本大任务新增任务")
        menu.addSeparator()
        act_edit_intake = None
        act_song_asset = None
        act_export_pkg = None
        export_targets: list[str] = []
        ai_stage_actions = {}
        if pname != DEFAULT_PROJECT_NAME:
            act_edit_intake = menu.addAction("📝 查看/编辑 4 列导入信息")
            act_song_asset = menu.addAction("🎵 挂载/编辑主唱歌曲资产（唱歌剧情模式）")
            export_targets = (
                [p for p in self.model.discover_project_names() if p in self._checked_projects and p != DEFAULT_PROJECT_NAME]
                if (pname in self._checked_projects and len(self._checked_projects) > 1)
                else [pname]
            )
            export_scope_lbl = f"（已勾选 {len(export_targets)} 项）" if len(export_targets) > 1 else ""
            act_export_pkg = menu.addAction(f"📤 导出交接工程 (.fcproj){export_scope_lbl}")
            ai_targets = export_targets
            ai_scope_lbl = f"（已勾选 {len(ai_targets)} 项）" if len(ai_targets) > 1 else "（此项目）"
            ai_sub = menu.addMenu(f"🤖 加入 AI 队列{ai_scope_lbl}")
            for lbl, st_id, orch_src in (
                ("步骤 2 · AI分析+写资产", STAGE_ANALYZE_AND_ASSETS, ""),
                ("步骤 2B · AI分析+写关键帧（跳资产）", STAGE_ANALYZE_AND_KEYFRAMES, ""),
                ("步骤 3 · AI返修资产", STAGE_REWORK_ASSETS, ""),
                ("步骤 4 · AI写关键帧（基于资产）", STAGE_GENERATE_KEYFRAMES, ""),
                ("步骤 5 · AI返修关键帧", STAGE_REWORK_KEYFRAMES, ""),
                ("步骤 6 · AI编排视频（绿幕资产直排）", STAGE_PLAN_STORY_VIDEOS, "assets"),
                ("步骤 6 · AI编排视频（剧情关键帧）", STAGE_PLAN_STORY_VIDEOS, "keyframes"),
            ):
                ai_stage_actions[ai_sub.addAction(lbl)] = (st_id, ai_targets, orch_src)
        menu.addSeparator()
        act_jump_story = None
        if story_dir and self.mw and hasattr(self.mw, "story_video_tab") and hasattr(self.mw, "main_tab_widget"):
            act_jump_story = menu.addAction(f"🎬 跳转到「故事视频」查看 ({story_name or pname})")
        act_toggle_story_mark = None
        if pname != DEFAULT_PROJECT_NAME:
            act_toggle_story_mark = menu.addAction(
                "↩️ 取消手动「已进故事视频」标记" if is_manual_story else "🎬 手动标记为「已进故事视频」"
            )
        menu.addSeparator()
        act_archive_one = None
        act_open_completed = None
        if pname != DEFAULT_PROJECT_NAME:
            act_archive_one = menu.addAction(f"📦 归入「{COMPLETED_ARCHIVE_DIRNAME}」文件夹（保留文件）")
        comp_dir = self.model.get_completed_archive_dir()
        if comp_dir is not None:
            act_open_completed = menu.addAction(f"📂 打开「{COMPLETED_ARCHIVE_DIRNAME}」归档目录")
        menu.addSeparator()
        act_del_proj = menu.addAction("🗑️ 删除此大任务的所有队列任务（保留磁盘文件）")
        chosen = menu.exec(self.list_projects.viewport().mapToGlobal(pos))
        if not chosen:
            return
        if act_archive_one is not None and chosen == act_archive_one:
            self.on_archive_completed_projects(explicit_names=[pname])
            return
        if act_open_completed is not None and chosen == act_open_completed:
            comp_dir.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(comp_dir)))
            return
        if chosen == act_open_root:
            d = self.model.get_project_dir(pname)
            d.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))
        elif chosen == act_open_assets:
            d = self.model.get_stage_dir(pname, GPT_STAGE_ASSETS)
            d.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))
        elif chosen == act_open_kf:
            d = self.model.get_stage_dir(pname, GPT_STAGE_KEYFRAMES)
            d.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))
        elif chosen == act_review:
            self._current_project_name = pname
            self.on_open_review_dialog()
        elif chosen == act_copy_brief:
            self._copy_rework_brief_for(pname)
        elif chosen == act_add_task:
            self._current_project_name = pname
            self.refresh_all()
            self.on_add_task()
        elif act_edit_intake is not None and chosen == act_edit_intake:
            self._edit_project_intake(pname)
        elif act_song_asset is not None and chosen == act_song_asset:
            self._current_project_name = pname
            self._on_configure_song_asset()
        elif act_export_pkg is not None and chosen == act_export_pkg:
            self.on_export_project_package(explicit_names=export_targets)
        elif chosen in ai_stage_actions:
            st_id, ai_targets, orch_src = ai_stage_actions[chosen]
            self._submit_ai_stage(st_id, explicit_projects=ai_targets, orchestrate_source=orch_src)
        elif act_jump_story is not None and chosen == act_jump_story:
            story_tab = getattr(self.mw, "story_video_tab", None)
            main_tabs = getattr(self.mw, "main_tab_widget", None)
            if story_tab is not None and main_tabs is not None:
                main_tabs.setCurrentWidget(story_tab)
                if hasattr(story_tab, "select_project_by_dir"):
                    story_tab.select_project_by_dir(story_dir)
        elif act_toggle_story_mark is not None and chosen == act_toggle_story_mark:
            self.model.set_project_story_marked(pname, not is_manual_story)
            self.refresh_projects_list(force_story_refresh=False)
            self._log(
                f"↩️ 已取消大任务「{pname}」的手动「已进故事视频」标记"
                if is_manual_story
                else f"🎬 已手动标记大任务「{pname}」为「已进故事视频」"
            )
        elif chosen == act_del_proj:
            ans = QMessageBox.question(self, "确认删除", f"确定清空大任务「{pname}」队列中的任务吗？（磁盘已生成的图片不会被删除）")
            if ans == QMessageBox.StandardButton.Yes:
                proj_task_ids = {
                    t.get("id") for t in self.model.tasks
                    if (t.get("project_name") or DEFAULT_PROJECT_NAME) == pname
                }
                removed = self.model.delete_tasks(mode="project", project_name=pname)
                self._checked_ids.difference_update(proj_task_ids)
                self._checked_projects.discard(pname)
                if self._current_project_name == pname:
                    self._current_project_name = ""
                self.refresh_all()
                self._log(f"🗑️ 已移除大任务「{pname}」的 {removed} 条队列任务")

    def _release_cross_tab_folder_locks(self, target_dirs: list[Path]) -> None:
        """移动大任务文件夹前释放故事视频监控/播放器以及缩略图缓存占用，彻底避免 Windows WinError 32。"""
        story_tab = getattr(self.mw, "story_video_tab", None) if self.mw is not None else None
        if story_tab is not None and hasattr(story_tab, "release_project_locks"):
            try:
                story_tab.release_project_locks(target_dirs)
            except Exception:
                pass

    def archive_projects_to_completed(self, project_names: list[str], *, silent: bool = False) -> dict:
        """将指定大任务安全移入 `<projects_root_dir>/已完成/` 并清理其内存队列与勾选状态。"""
        clean_names: list[str] = []
        seen: set[str] = set()
        for raw_n in (project_names or []):
            cn = str(raw_n or "").strip()
            if cn and cn != DEFAULT_PROJECT_NAME and cn != COMPLETED_ARCHIVE_DIRNAME and cn not in seen:
                seen.add(cn)
                clean_names.append(cn)
        if not clean_names:
            return {"ok": False, "moved": [], "errors": ["未选择可归档的大任务"]}

        # 检查是否有正在生图中的任务属于待归档项目
        running_projs = {
            str(t.get("project_name") or "").strip()
            for t in self.model.tasks
            if t.get("status") == "running"
        }
        busy = [n for n in clean_names if n in running_projs]
        if busy:
            msg = f"以下大任务正在执行 GPT 生图，请先停止后再归档：{', '.join(busy)}"
            if not silent:
                QMessageBox.warning(self, "任务运行中", msg)
            return {"ok": False, "moved": [], "errors": [msg]}

        moved_list: list[dict] = []
        errors: list[str] = []
        archived_set: set[str] = set()

        for pn in clean_names:
            try:
                res = self.model.archive_project_to_completed(
                    pn,
                    pre_release_cb=self._release_cross_tab_folder_locks,
                )
                moved_list.append(res)
                archived_set.add(pn)
                self._checked_projects.discard(pn)
                if self._current_project_name == pn:
                    self._current_project_name = ""
            except Exception as exc:
                errors.append(f"{pn}: {exc}")

        if archived_set:
            valid_tids = {t.get("id") for t in self.model.tasks}
            self._checked_ids.intersection_update(valid_tids)
            self.refresh_all(force_story_refresh=True)
            # 若故事视频页签使用相同或关联目录，同步刷新列表与监控句柄
            story_tab = getattr(self.mw, "story_video_tab", None) if self.mw is not None else None
            if story_tab is not None and hasattr(story_tab, "reload_story_projects"):
                try:
                    if story_tab.get_story_root_dir():
                        story_tab.reload_story_projects(from_watcher=False)
                except Exception:
                    pass
            self._log(f"📦 已将 {len(moved_list)} 个大任务归档至「{COMPLETED_ARCHIVE_DIRNAME}」：{', '.join(sorted(archived_set))}")

        if errors and not silent:
            QMessageBox.warning(
                self,
                "部分归档失败",
                "以下大任务未能移动到「已完成」文件夹：\n\n" + "\n".join(errors),
            )
        elif moved_list and not silent:
            QMessageBox.information(
                self,
                "归档完成",
                f"已将 {len(moved_list)} 个大任务移入「{COMPLETED_ARCHIVE_DIRNAME}」文件夹！\n"
                f"（所有文件均完整保留，随时可在根目录的「{COMPLETED_ARCHIVE_DIRNAME}」文件夹中查看或删除）",
            )
        return {"ok": not errors, "moved": moved_list, "errors": errors}

    def on_archive_completed_projects(self, _checked: bool = False, *, explicit_names: list[str] | None = None):
        if explicit_names is not None:
            targets = [n for n in explicit_names if n and n != DEFAULT_PROJECT_NAME]
        else:
            visible_names = {
                str(self.list_projects.item(i).data(Qt.ItemDataRole.UserRole) or "")
                for i in range(self.list_projects.count())
            }
            targets = [n for n in sorted(self._checked_projects) if n in visible_names and n != DEFAULT_PROJECT_NAME]
            if not targets and self._current_project_name and self._current_project_name != DEFAULT_PROJECT_NAME:
                targets = [self._current_project_name]

        if not targets:
            QMessageBox.information(self, "提示", "请先勾选或选中至少一个大任务，再点击「📦 已完成」进行归档。")
            return
        if not self.model.projects_root_dir or not Path(self.model.projects_root_dir).is_dir():
            QMessageBox.warning(self, "未设置根目录", "请先设置有效的 GPT 生图总项目根目录。")
            return

        preview = "\n".join(f"• {n}" for n in targets[:10])
        if len(targets) > 10:
            preview += f"\n... 共 {len(targets)} 个大任务"
        ans = QMessageBox.question(
            self,
            "确认归入「已完成」",
            f"确定将以下 {len(targets)} 个大任务完整移动到根目录下的「{COMPLETED_ARCHIVE_DIRNAME}」文件夹吗？\n\n"
            f"{preview}\n\n"
            f"说明：不会删除任何文件；移入后软件将不再读取「{COMPLETED_ARCHIVE_DIRNAME}」内的任务，您可以日后自行决定是否删除。",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.archive_projects_to_completed(targets, silent=False)

    # ── 交接工程导出/导入 (.fcproj) ───────────────────────
    def _get_atlas_model(self):
        atlas_dir = str(getattr(self.config_manager, "atlas_root_dir", "") or "").strip() if self.config_manager else ""
        if not atlas_dir:
            return None
        from models.creative_atlas_model import CreativeAtlasModel
        return CreativeAtlasModel(atlas_dir)

    def dragEnterEvent(self, event):
        md = event.mimeData()
        if md is not None and md.hasUrls():
            for u in md.urls():
                if u.isLocalFile() and u.toLocalFile().lower().endswith(PACKAGE_EXT):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        md = event.mimeData()
        if md is not None and md.hasUrls():
            for u in md.urls():
                if u.isLocalFile() and u.toLocalFile().lower().endswith(PACKAGE_EXT):
                    event.acceptProposedAction()
                    self.on_import_project_package(package_path=u.toLocalFile())
                    return
        super().dropEvent(event)

    def on_export_project_package(self, _checked: bool = False, *, explicit_names: list[str] | None = None):
        if explicit_names is not None:
            targets = [n for n in explicit_names if n and n != DEFAULT_PROJECT_NAME]
        else:
            visible_names = {
                str(self.list_projects.item(i).data(Qt.ItemDataRole.UserRole) or "")
                for i in range(self.list_projects.count())
            }
            targets = [n for n in sorted(self._checked_projects) if n in visible_names and n != DEFAULT_PROJECT_NAME]
            if not targets and self._current_project_name and self._current_project_name != DEFAULT_PROJECT_NAME:
                targets = [self._current_project_name]

        if not targets:
            QMessageBox.information(self, "提示", "请先在左侧勾选或选中至少一个要导出的大任务。")
            return

        dlg = ExportGptProjectDialog(
            self.model,
            targets,
            atlas_model=self._get_atlas_model(),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.export_result:
            res = dlg.export_result
            exported = list(res.get("projects_exported") or [])
            self._log(
                f"📤 已导出 {len(exported)} 个大任务工程包（自动排除 ref_video.mp4）：{', '.join(exported)}"
            )
            self.refresh_projects_list(force_story_refresh=False)

    def on_import_project_package(self, _checked: bool = False, *, package_path: str = ""):
        pkg_path = str(package_path or "").strip()
        if not pkg_path:
            start_dir = str(self.model.projects_root_dir or Path.home())
            picked, _ = QFileDialog.getOpenFileName(
                self,
                "选择要导入的 FlowCue 交接工程包 (.fcproj)",
                start_dir,
                f"FlowCue 工程包 (*{PACKAGE_EXT});;所有文件 (*.*)",
            )
            if not picked:
                return
            pkg_path = picked

        try:
            dlg = ImportGptProjectDialog(
                pkg_path,
                self.model,
                atlas_model=self._get_atlas_model(),
                parent=self,
            )
        except Exception as exc:
            QMessageBox.critical(self, "无法读取工程包", str(exc))
            return

        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.import_result:
            return

        res = dlg.import_result
        imported = list(res.get("projects_imported") or [])
        skipped = list(res.get("projects_skipped") or [])
        atlas_new = list(res.get("atlas_created") or [])
        atlas_reused = list(res.get("atlas_reused") or [])
        atlas_excl = list(res.get("atlas_excluded") or [])
        warns = list(res.get("warnings") or [])

        if imported:
            self._current_project_name = imported[0]["target_name"]
        self.refresh_all()

        if atlas_new and self.mw is not None:
            atlas_tab = (
                self.mw._get_loaded_tab("creative_atlas")
                if hasattr(self.mw, "_get_loaded_tab")
                else getattr(self.mw, "creative_atlas_tab", None)
            )
            if atlas_tab is not None and hasattr(atlas_tab, "reload_atlas"):
                try:
                    atlas_tab.reload_atlas()
                except Exception:
                    pass

        summary_lines = [f"✅ 已导入 {len(imported)} 个大任务到「全自动生图」："]
        for p in imported:
            ren_s = f"（已自动改名自 {p['source_name']}）" if p.get("renamed") else ""
            summary_lines.append(f"• {p['target_name']}{ren_s} · 任务 {p['tasks_imported']} 条")
        if skipped:
            summary_lines.append(f"\n⏭️ 已跳过同名项目 {len(skipped)} 个：{', '.join(skipped)}")
        if atlas_new or atlas_reused or atlas_excl:
            summary_lines.append(
                f"\n📚 创作图鉴：新建 {len(atlas_new)} 张 · 复用本地 {len(atlas_reused)} 张 · 排除 {len(atlas_excl)} 张"
            )
        if warns:
            summary_lines.append("\n⚠️ 提示：" + "；".join(warns))
        summary_lines.append("\n现在可以直接继续生图，或选中项目后提交「AI编排视频」进入故事视频。")

        self._log(
            f"📥 导入工程包完成：项目 {len(imported)} 个"
            + (f"（图鉴新建 {len(atlas_new)} / 复用 {len(atlas_reused)} / 排除 {len(atlas_excl)}）"
               if (atlas_new or atlas_reused or atlas_excl) else "")
        )
        QMessageBox.information(self, "导入完成", "\n".join(summary_lines))

    # ── 工具栏按钮动作 ───────────────────────────────────
    def on_select_output_dir(self):
        cur = self.edt_projects_root.text().strip() or str(self.model.projects_root_dir or "")
        d = QFileDialog.getExistingDirectory(self, "选择 GPT 生图总项目根目录（只需设置一次）", cur)
        if d:
            self.edt_projects_root.setText(d)
            self._current_project_name = ""
            self._checked_projects.clear()
            self._save_ui_settings()
            self.model.sync_disk_slots()
            self.refresh_all()
            self._log(f"📂 已设置总项目根目录: {d}")

    def on_open_output_dir(self):
        if self._current_project_name:
            d = str(self.model.get_project_dir(self._current_project_name))
        else:
            d = self.edt_projects_root.text().strip() or str(self.model.projects_root_dir or "")
        if not d:
            QMessageBox.information(self, "提示", "尚未设置总项目根目录。")
            return
        Path(d).mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(d))

    def _on_open_current_stage_dir(self):
        pname = self._current_project_name or DEFAULT_PROJECT_NAME
        d = self.model.get_stage_dir(pname, self._current_stage)
        d.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def on_refresh_projects(self):
        self.model.load()
        changed = self.model.sync_disk_slots()
        self.refresh_all(force_story_refresh=True)
        self._log(f"🔄 已刷新总项目根目录、磁盘落盘与故事视频分配状态（同步更新 {changed} 条记录）")

    def on_create_project(self):
        if not str(self.model.projects_root_dir or "").strip():
            QMessageBox.information(self, "提示", "请先选择总项目根目录（projects_root_dir）。")
            return
        name, ok = QInputDialog.getText(
            self,
            "➕ 新建大任务",
            "请输入大任务/视频目录名称（例如 T000028-西班牙奇迹故事-2026-12-03）：",
        )
        if not ok or not name.strip():
            return
        info = self.model.create_project(name.strip())
        self._current_project_name = info["project_name"]
        self.refresh_all()
        self._log(f"📁 已新建大任务「{info['project_name']}」并创建 02_资产库_Batch1 / 03_剧情关键帧_Batch2")

    def on_insert_empty_slot(self, *, anchor_row: int | None = None, before: bool = False) -> dict | None:
        """在当前阶段（绿幕/资产库 或 剧情关键帧）插入预留空位任务，并与看图台补插清单实时双向同步。"""
        pn = str(self._current_project_name or "").strip()
        if not pn or pn == DEFAULT_PROJECT_NAME:
            QMessageBox.information(self, "提示", "请先在左侧选中一个具体大任务后再插入空位。")
            return None

        task_rows = [
            i for i, rd in enumerate(self._visible_rows)
            if rd.get("kind") in ("task", "disk")
        ]
        if anchor_row is not None and 0 <= anchor_row < len(self._visible_rows):
            idx = anchor_row
        else:
            cur_r = self.tbl_tasks.currentRow()
            if 0 <= cur_r < len(self._visible_rows):
                idx = cur_r
            elif task_rows:
                idx = task_rows[-1]
            else:
                idx = -1

        left_rd = None
        right_rd = None
        if idx >= 0:
            if before:
                right_rd = self._visible_rows[idx]
                left_rd = self._visible_rows[idx - 1] if idx - 1 >= 0 else None
            else:
                left_rd = self._visible_rows[idx]
                right_rd = self._visible_rows[idx + 1] if idx + 1 < len(self._visible_rows) else None

        def _extract_anchor(rd: dict | None) -> tuple[str, str, str]:
            if not rd:
                return "", "", ""
            if rd.get("kind") == "task":
                t_obj = rd.get("task") or {}
                tid_a = str(t_obj.get("id") or "")
                lbl_a = str(self.model.get_task_slot_label(t_obj) or t_obj.get("name") or tid_a)
                efs_a = rd.get("existing_files") or []
                return f"task::{tid_a}", lbl_a, (str(efs_a[0]) if efs_a else "")
            if rd.get("kind") == "disk":
                fp_a = str(rd.get("image_path") or "")
                lbl_a = str(rd.get("name") or (Path(fp_a).stem if fp_a else ""))
                return f"disk::{rd.get('stage') or self._current_stage}::{lbl_a}", lbl_a, fp_a
            return "", "", ""

        ak, an, aimg = _extract_anchor(left_rd)
        bk, bn, bimg = _extract_anchor(right_rd)
        slot = self.model.add_review_insert_slot(
            pn,
            self._current_stage,
            after_key=ak,
            after_name=an,
            after_image_path=aimg,
            before_key=bk,
            before_name=bn,
            before_image_path=bimg,
            note="",
        )
        if getattr(self, "_slot_status_filter", "all") not in ("all", "incomplete", "empty_prompt"):
            idx_all = self.combo_slot_status_filter.findData("all")
            if idx_all >= 0:
                self.combo_slot_status_filter.setCurrentIndex(idx_all)
        self.refresh_all()
        new_tid = str(slot.get("task_id") or "")
        if new_tid:
            for r_i, rd in enumerate(self._visible_rows):
                if rd.get("kind") == "task" and rd.get("task_id") == new_tid:
                    self.tbl_tasks.setCurrentCell(r_i, 3)
                    self.tbl_tasks.scrollToItem(self.tbl_tasks.item(r_i, 3))
                    break
        st_cn = "绿幕/资产库" if self._current_stage == GPT_STAGE_ASSETS else "剧情关键帧"
        sn = str(slot.get("slot_name") or "新空位")
        self._log(f"➕ 已在「{pn} / {st_cn}」预留空位「{sn}」（双击行填词或点 AI 返修填入后即可一键生图）")
        return slot

    def on_open_review_dialog(self):
        self.model.sync_insert_slots_to_tasks()
        dlg = GptImageReviewDialog(
            self.model,
            initial_project=self._current_project_name,
            initial_stage=self._current_stage,
            parent=self,
            agy_runner=self.agy_runner,
        )
        has_changes = [False]

        def _on_rev_changed():
            has_changes[0] = True
            self.refresh_all()

        dlg.review_changed.connect(_on_rev_changed)
        dlg.exec()
        if has_changes[0]:
            self.refresh_all()

    # ── Antigravity CLI 自动化流程（步骤 1 ~ 6）─────────────────────
    def set_agy_runner(self, runner) -> None:
        self.agy_runner = runner
        self._connect_agy_signals()
        self._refresh_ai_pipeline_bar()

    def _connect_agy_signals(self) -> None:
        if self.agy_runner is None:
            return
        for sig, slot in (
            (self.agy_runner.job_updated, self._on_agy_job_updated),
            (self.agy_runner.job_finished, self._on_agy_job_finished),
            (self.agy_runner.queue_changed, self._on_agy_queue_changed),
        ):
            try:
                sig.disconnect(slot)
            except Exception:
                pass
            sig.connect(slot)

    def _schedule_ai_list_refresh(self) -> None:
        if hasattr(self, "_ai_list_refresh_timer"):
            self._ai_list_refresh_timer.start()

    def _on_ai_list_refresh_timeout(self) -> None:
        self.refresh_projects_list(force_story_refresh=False)
        self._refresh_ai_pipeline_bar()

    def _refresh_ai_pipeline_bar(self) -> None:
        is_assets = (self._current_stage == GPT_STAGE_ASSETS)
        self.btn_ai_analyze_assets.setVisible(is_assets)
        self.btn_ai_rework_assets.setVisible(is_assets)
        self.btn_ai_analyze_keyframes.setVisible(not is_assets)
        self.btn_ai_gen_keyframes.setVisible(not is_assets)
        self.btn_ai_rework_keyframes.setVisible(not is_assets)
        self.btn_ai_plan_videos.setVisible(True)
        if is_assets:
            self.btn_ai_plan_videos.setText("🎬 AI编排视频(资产)")
            self.btn_ai_plan_videos.setToolTip(
                "步骤 6（绿幕/资产图直排）：直接基于「02_资产库_Batch1」绿幕/资产图编排故事视频分镜（无需生成或等待剧情关键帧），支持左侧勾选多项目批量加入 AI 队列"
            )
        else:
            self.btn_ai_plan_videos.setText("🎬 AI编排视频(关键帧)")
            self.btn_ai_plan_videos.setToolTip(
                "步骤 6（剧情关键帧编排）：基于「03_剧情关键帧_Batch2」已生成关键帧（及资产参考）编排故事视频分镜，支持左侧勾选多项目批量加入 AI 队列"
            )
        self._refresh_song_asset_btn()

        if self.agy_runner is None:
            self.lbl_ai_job_status.setText("Antigravity 引擎未初始化")
            self.btn_ai_stop.hide()
            return

        r_cnt, q_cnt = self.agy_runner.get_counts()
        active_cur = (
            self.agy_runner.get_active_job_for_project(
                self._current_project_name,
                str(self.model.get_project_dir(self._current_project_name)),
            )
            if self._current_project_name and self._current_project_name != DEFAULT_PROJECT_NAME
            else None
        )
        if active_cur:
            self.lbl_ai_job_status.setText(f"{active_cur['status_text']}")
            self.lbl_ai_job_status.setStyleSheet(
                "font-size:11px; font-weight:bold; color:#1E40AF; background:#DBEAFE; "
                "border:1px solid #93C5FD; border-radius:4px; padding:2px 7px;"
            )
            self.btn_ai_stop.show()
        elif r_cnt > 0 or q_cnt > 0:
            self.lbl_ai_job_status.setText(f"🤖 后台并行 AI 运行中 {r_cnt} · 排队 {q_cnt}")
            self.lbl_ai_job_status.setStyleSheet(
                "font-size:11px; font-weight:bold; color:#4338CA; background:#EEF2FF; "
                "border:1px solid #A5B4FC; border-radius:4px; padding:2px 7px;"
            )
            self.btn_ai_stop.hide()
        else:
            cfg = self.agy_runner.get_config()
            mod_lbl = cfg.get("model") or "默认模型"
            chk_n = len(self._checked_projects)
            chk_hint = f" · ☑️已勾选{chk_n}项(点击批量入队)" if chk_n > 0 else ""
            self.lbl_ai_job_status.setText(f"AI就绪 · {mod_lbl} · 并发{cfg.get('max_concurrency', 1)}{chk_hint}")
            self.lbl_ai_job_status.setStyleSheet(
                "font-size:11px; color:#475569; background:#F8FAFC; "
                "border:1px solid #CBD5E1; border-radius:4px; padding:2px 7px;"
            )
            self.btn_ai_stop.hide()

    def on_four_col_import(self):
        """步骤 1：表格导入项目（默认 7 列，支持自定义列顺序及旧 4 列兼容）。"""
        if not str(self.model.projects_root_dir or "").strip():
            QMessageBox.information(self, "提示", "请先选择总项目根目录（projects_root_dir）。")
            return
        dlg = GptFourColImportDialog(self, config_manager=self.config_manager)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            created = self.model.import_four_col_projects(
                dlg.parsed_rows,
                import_date=dlg.import_date,
                config_manager=self.config_manager,
            )
        except Exception as e:
            QMessageBox.warning(self, "表格导入失败", str(e))
            return
        skipped = list(getattr(self.model, "last_four_col_skipped", []) or [])
        if skipped:
            dup_codes = [str(s.get("task_code") or s.get("existing_project") or "") for s in skipped[:6]]
            more_hint = f" 等 {len(skipped)} 项" if len(skipped) > 6 else f"（共 {len(skipped)} 项）"
            self._log(f"🛡️ 表格导入自动去重跳过已存在项目：{'、'.join(dup_codes)}{more_hint}")
        if not created:
            if skipped:
                preview = "\n".join(
                    f"• {s.get('task_code') or '(无编号)'} → 已存在：{s.get('existing_project')}"
                    for s in skipped[:10]
                )
                extra = f"\n... 共跳过 {len(skipped)} 个重复项" if len(skipped) > 10 else ""
                QMessageBox.information(
                    self,
                    "已自动跳过重复任务",
                    f"本次粘贴的全部 {len(skipped)} 条任务编号均已存在（含已完成并改名的项目），已自动去重跳过，不会重复建目录或入队：\n\n{preview}{extra}",
                )
            return
        self._current_project_name = created[0]["project_name"]
        import_recipe = getattr(dlg, "atlas_recipe", None)
        if isinstance(import_recipe, dict):
            for c in created:
                try:
                    self.model.save_project_intake(c["project_name"], {"atlas_recipe": dict(import_recipe)})
                except Exception:
                    pass
        self.refresh_all()
        skip_note = f"（已自动跳过 {len(skipped)} 个重复编号）" if skipped else ""
        rec_mode = str((import_recipe or {}).get("mode") or "") if isinstance(import_recipe, dict) else ""
        rec_note = (
            f" · 图鉴=AI自动≤{int((import_recipe or {}).get('max_cards') or 3)}张"
            if rec_mode == "ai_auto"
            else (
                f" · 图鉴=手动{len((import_recipe or {}).get('card_ids') or [])}张"
                if rec_mode == "manual"
                else (" · 图鉴=暂不使用" if rec_mode == "none" else "")
            )
        )
        self._log(f"📥 已通过表格导入创建 {len(created)} 个大任务{skip_note}{rec_note}（首个：{created[0]['project_name']}）")
        if dlg.auto_start_ai:
            names = [c["project_name"] for c in created]
            self._submit_ai_stage(STAGE_ANALYZE_AND_ASSETS, explicit_projects=names)

    def _edit_project_intake(self, project_name: str):
        intake = self.model.load_project_intake(project_name)
        dlg = GptIntakeEditDialog(project_name, intake, self, config_manager=self.config_manager)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.model.save_project_intake(project_name, dlg.result_intake)
            self.refresh_projects_list()
            self._log(f"📝 已保存大任务「{project_name}」的导入信息")

    def _refresh_song_asset_btn(self):
        btn = getattr(self, "btn_song_asset", None)
        if btn is None:
            return
        pname = self._current_project_name
        sa = self.model.get_project_song_asset(pname) if (pname and pname != DEFAULT_PROJECT_NAME) else {}
        if sa and sa.get("path"):
            dur_s = float(sa.get("duration_s") or 0.0)
            dur_tag = f" {int(dur_s // 60)}:{int(dur_s % 60):02d}" if dur_s > 0 else ""
            if sa.get("exists", True):
                btn.setText(f"🎵 歌曲✓{dur_tag}")
                btn.setStyleSheet(
                    "QPushButton { background:#059669; color:#FFFFFF; font-weight:bold; padding:4px 9px; border-radius:4px; border:none; font-size:11px; }"
                    "QPushButton:hover { background:#047857; }"
                )
                btn.setToolTip(
                    f"已挂载主唱歌曲资产：{sa.get('title') or Path(sa['path']).name}\n"
                    f"路径：{sa['path']}\n"
                    f"时长：{dur_s:.1f}s ｜ 起唱：{sa.get('start_s', 0.0)}s ｜ 歌词：{'已填' if sa.get('lyrics') else '未填'}\n"
                    "点击「AI编排视频」时 AI 将自动按此歌精准切分 Muse 分镜，合并时自动印为主唱音轨！"
                )
            else:
                btn.setText("🎵 歌曲缺失")
                btn.setStyleSheet(
                    "QPushButton { background:#D97706; color:#FFFFFF; font-weight:bold; padding:4px 9px; border-radius:4px; border:none; font-size:11px; }"
                    "QPushButton:hover { background:#B45309; }"
                )
                btn.setToolTip(f"歌曲资产文件不存在：{sa['path']}\n请点击重新选择或清除。")
        else:
            btn.setText("🎵 歌曲资产")
            btn.setStyleSheet(
                "QPushButton { background:#2563EB; color:#FFFFFF; font-weight:bold; padding:4px 9px; border-radius:4px; border:none; font-size:11px; }"
                "QPushButton:hover { background:#1D4ED8; }"
            )
            btn.setToolTip(
                "唱歌剧情模式：在点「🎬 AI编排视频」前挂载提前生成的整首主唱歌曲（作为资产存档），"
                "AI 将按歌曲时长与歌词精准切分 Muse 分镜，成片合并时自动印为主唱主音轨"
            )

    def _on_configure_song_asset(self):
        pname = self._current_project_name
        if not pname or pname == DEFAULT_PROJECT_NAME:
            QMessageBox.information(self, "提示", "请先在左侧选中一个有效大任务。")
            return
        cur_sa = self.model.get_project_song_asset(pname) or {}

        dlg = QDialog(self)
        dlg.setWindowTitle(f"🎵 歌曲资产配置（唱歌剧情模式）— {pname}")
        dlg.setMinimumSize(560, 440)
        lay = QVBoxLayout(dlg)
        lay.setSpacing(8)
        lay.setContentsMargins(12, 12, 12, 12)

        tip = QLabel(
            "挂载提前生成的整首主唱歌曲作为本项目资产（自动归档至「02_资产库_Batch1/歌曲资产/」）：\n"
            "• 点击「🎬 AI编排视频」时，AI 会自动测算歌曲时长与歌词时间轴，按乐句精准切分 Muse 分镜（85%~90%+ 自然对口型）；\n"
            "• 生成完视频进入「🎬 故事视频」合并成片时，软件会自动把这首原唱印为主唱主音轨，并在唱歌段静音原视频杂唱，结尾口播自动恢复原声！"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet(
            "background:#EFF6FF; color:#1E3A8A; border:1px solid #BFDBFE; border-radius:6px; padding:8px 10px; font-size:11px;"
        )
        lay.addWidget(tip)

        form = QFormLayout()
        form.setSpacing(8)

        row_path = QHBoxLayout()
        edt_path = QLineEdit(str(cur_sa.get("path") or ""))
        edt_path.setPlaceholderText("选择提前生成的整首歌曲音频 (.mp3 / .wav / .m4a / .flac)...")
        row_path.addWidget(edt_path, 1)
        b_pick = QPushButton("📁 选音频文件")
        row_path.addWidget(b_pick)
        form.addRow("歌曲文件:", row_path)

        edt_title = QLineEdit(str(cur_sa.get("title") or ""))
        edt_title.setPlaceholderText("歌曲名称（留空自动取文件名）")
        form.addRow("歌曲名称:", edt_title)

        lbl_dur = QLabel("")
        lbl_dur.setStyleSheet("font-size:11px; color:#0F766E; font-weight:bold;")
        cur_dur = float(cur_sa.get("duration_s") or 0.0)
        lbl_dur.setText(f"⏱️ 已探测时长：{cur_dur:.2f} 秒 ({int(cur_dur // 60)}:{int(cur_dur % 60):02d})" if cur_dur > 0 else "⏱️ 选择音频后自动探测精确时长")
        form.addRow("精确时长:", lbl_dur)

        row_timing = QHBoxLayout()
        spn_start = QDoubleSpinBox()
        spn_start.setRange(0.0, 3600.0)
        spn_start.setDecimals(1)
        spn_start.setSuffix(" 秒")
        spn_start.setValue(float(cur_sa.get("start_s") or 0.0))
        spn_start.setToolTip("主唱歌曲从成片第几秒起唱（默认 0.0 秒开场即唱；若片头有 8 秒纯对白引子可填 8.0）")
        row_timing.addWidget(QLabel("起唱时间:"))
        row_timing.addWidget(spn_start)

        chk_mute = QCheckBox("唱歌区间静音原视频人声（防双声重唱）")
        chk_mute.setChecked(bool(cur_sa.get("mute_original_audio", True)))
        row_timing.addWidget(chk_mute)

        spn_amb = QSpinBox()
        spn_amb.setRange(0, 30)
        spn_amb.setSuffix("%")
        spn_amb.setValue(int(round(float(cur_sa.get("orig_ambient_volume", 0.0) or 0.0) * 100)))
        spn_amb.setToolTip("唱歌区间保留原视频环境音比例（默认 0% 最干净；如需一点环境底噪可设 5%~10%）")
        row_timing.addWidget(QLabel("环境残留:"))
        row_timing.addWidget(spn_amb)
        row_timing.addStretch(1)
        form.addRow("合拼声轨:", row_timing)
        lay.addLayout(form)

        lay.addWidget(QLabel("歌词文本（可选，强烈建议粘贴完整外语歌词，方便 AI 按每句歌词精准对齐 Muse 镜头秒数）："))
        txt_lyrics = QPlainTextEdit()
        txt_lyrics.setPlaceholderText("例如：\n[Verse 1]\nMamá, yo solita calenté el arroz,\ntu plato te lo dejé, mamá, con amor...\n[Chorus]\nHoy es tu día, tu cumpleaños, mamá...")
        txt_lyrics.setPlainText(str(cur_sa.get("lyrics") or ""))
        lay.addWidget(txt_lyrics, 1)

        def _probe_and_fill(p_str: str):
            p_clean = str(p_str or "").strip()
            if not p_clean or not os.path.isfile(p_clean):
                return
            if not edt_title.text().strip():
                edt_title.setText(Path(p_clean).stem)
            try:
                from services.ffmpeg_helper import FFmpegHelper
                info = FFmpegHelper.get_media_info(p_clean)
                d = float((info or {}).get("duration") or 0.0)
                if d > 0:
                    lbl_dur.setText(f"⏱️ 探测时长：{d:.2f} 秒 ({int(d // 60)}:{int(d % 60):02d})")
            except Exception:
                pass

        def _pick_audio():
            start_d = os.path.dirname(edt_path.text().strip()) if edt_path.text().strip() else ""
            if not start_d and self.config_manager:
                bgm_d = str(getattr(self.config_manager, "bgm_library_dir", "") or "").strip()
                if bgm_d and os.path.isdir(bgm_d):
                    start_d = bgm_d
            chosen, _ = QFileDialog.getOpenFileName(
                dlg,
                "选择主唱歌曲音频文件",
                start_d,
                "音频文件 (*.mp3 *.wav *.m4a *.flac *.ogg *.aac);;所有文件 (*)",
            )
            if chosen:
                edt_path.setText(os.path.normpath(chosen))
                _probe_and_fill(chosen)

        b_pick.clicked.connect(_pick_audio)

        action_state = {"mode": "cancel"}
        btn_row = QHBoxLayout()
        if cur_sa.get("path"):
            b_clear = QPushButton("🗑️ 清除歌曲资产")
            b_clear.setStyleSheet("background:#DC2626;color:#fff;font-weight:bold;padding:6px 12px;border-radius:4px;border:none;")
            def _do_clear():
                action_state["mode"] = "clear"
                dlg.accept()
            b_clear.clicked.connect(_do_clear)
            btn_row.addWidget(b_clear)
        btn_row.addStretch(1)
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(dlg.reject)
        b_save = QPushButton("💾 保存歌曲资产")
        b_save.setStyleSheet("background:#059669;color:#fff;font-weight:bold;padding:6px 16px;border-radius:4px;border:none;")
        def _do_save():
            if not edt_path.text().strip() or not os.path.isfile(edt_path.text().strip()):
                QMessageBox.warning(dlg, "请选择歌曲文件", "请先选择一个有效的本地歌曲音频文件。")
                return
            action_state["mode"] = "save"
            dlg.accept()
        b_save.clicked.connect(_do_save)
        btn_row.addWidget(b_cancel)
        btn_row.addWidget(b_save)
        lay.addLayout(btn_row)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        if action_state["mode"] == "clear":
            self.model.clear_project_song_asset(pname)
            self._refresh_song_asset_btn()
            self._log(f"🗑️ 已清除项目「{pname}」的主唱歌曲资产")
            return
        if action_state["mode"] == "save":
            try:
                saved_sa = self.model.set_project_song_asset(
                    pname,
                    edt_path.text().strip(),
                    title=edt_title.text().strip(),
                    lyrics=txt_lyrics.toPlainText().strip(),
                    start_s=float(spn_start.value()),
                    mute_original_audio=bool(chk_mute.isChecked()),
                    orig_ambient_volume=round(spn_amb.value() / 100.0, 3),
                    copy_into_project=True,
                )
                self._refresh_song_asset_btn()
                self._log(
                    f"🎵 已为项目「{pname}」挂载主唱歌曲资产：{saved_sa['title']} "
                    f"({saved_sa.get('duration_s', 0.0):.1f}s) → {saved_sa['path']}"
                )
            except Exception as exc:
                QMessageBox.warning(self, "保存歌曲资产失败", str(exc))

    def _on_configure_atlas_recipe(self):
        pname = self._current_project_name
        if not pname or pname == DEFAULT_PROJECT_NAME:
            QMessageBox.information(self, "提示", "请先在左侧选中一个有效大任务。")
            return
        atlas_dir = str(getattr(self.config_manager, "atlas_root_dir", "") or "").strip() if self.config_manager else ""
        if not atlas_dir:
            QMessageBox.information(self, "尚未配置图鉴存储路径", "请先在「⚙️ 统一设置 -> 📁 目录路径」配置「📚 创作图鉴存储目录」。")
            return
        from models.creative_atlas_model import CreativeAtlasModel
        from views.atlas_picker_dialog import AtlasRecipePickerDialog, summarize_atlas_recipe
        atlas_model = CreativeAtlasModel(atlas_dir)
        intake = self.model.load_project_intake(pname) or {}
        dlg = AtlasRecipePickerDialog(atlas_model, intake.get("atlas_recipe"), self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            rec = dlg.recipe()
            self.model.save_project_intake(pname, {"atlas_recipe": rec})
            summary_s = summarize_atlas_recipe(atlas_model, rec)
            self._log(f"📚 已保存项目「{pname}」创作图鉴配方：{summary_s or '已清空'}")

    def _quick_save_to_atlas(self, project_name: str, default_title: str, default_prompt: str, media_paths: list[str], *, default_category: str = "image_look"):
        atlas_dir = str(getattr(self.config_manager, "atlas_root_dir", "") or "").strip() if self.config_manager else ""
        if not atlas_dir:
            QMessageBox.information(self, "尚未配置图鉴存储路径", "请先在「⚙️ 统一设置 -> 📁 目录路径」配置「📚 创作图鉴存储目录」。")
            return
        from models.creative_atlas_model import CreativeAtlasModel
        from views.atlas_picker_dialog import QuickSaveToAtlasDialog
        dlg = QuickSaveToAtlasDialog(
            CreativeAtlasModel(atlas_dir),
            default_title=default_title,
            default_category=default_category,
            default_prompt=default_prompt,
            media_paths=media_paths,
            source_project=project_name,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            atlas_tab = (self.mw._get_loaded_tab("creative_atlas") if hasattr(self.mw, "_get_loaded_tab") else getattr(self.mw, "creative_atlas_tab", None)) if self.mw else None
            if atlas_tab and hasattr(atlas_tab, "reload_atlas"):
                atlas_tab.reload_atlas()

    def _prompt_step6_video_strategy(self, targets: list[str], *, orchestrate_source: str = "") -> dict | None:
        """步骤 6 触发前弹窗让用户选择视频引擎与分流策略，并保存偏好。返回 None 表示用户取消。"""
        saved = getattr(self.config_manager, "story_step6_strategy", None) if self.config_manager else None
        atlas_summary = ""
        atlas_dir = str(getattr(self.config_manager, "atlas_root_dir", "") or "").strip() if self.config_manager else ""
        if len(targets) == 1:
            p_intake = self.model.load_project_intake(targets[0]) or {}
            if isinstance(p_intake.get("video_strategy"), dict):
                saved = p_intake["video_strategy"]
            if atlas_dir and isinstance(p_intake.get("atlas_recipe"), dict):
                try:
                    from models.creative_atlas_model import CreativeAtlasModel
                    from views.atlas_picker_dialog import summarize_atlas_recipe
                    atlas_summary = summarize_atlas_recipe(CreativeAtlasModel(atlas_dir), p_intake.get("atlas_recipe"))
                except Exception:
                    pass
        dlg = StoryVideoStrategyDialog(
            project_names=targets,
            initial_strategy=saved,
            atlas_summary_text=atlas_summary,
            on_pick_atlas_recipe=self._on_configure_atlas_recipe if len(targets) == 1 else None,
            orchestrate_source=orchestrate_source,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        chosen = normalize_strategy_dict(dlg.values())
        if self.config_manager is not None:
            self.config_manager.story_step6_strategy = dict(chosen)
            self.config_manager.save()
        return chosen

    def _submit_ai_stage(
        self,
        stage: str,
        *,
        explicit_projects: list[str] | None = None,
        allow_checked_batch: bool = True,
        orchestrate_source: str = "",
    ):
        if self.agy_runner is None:
            QMessageBox.warning(self, "AI 引擎未就绪", "当前未初始化 Antigravity 调度器。")
            return

        targets: list[str] = []
        if explicit_projects:
            targets = [p for p in explicit_projects if p and p != DEFAULT_PROJECT_NAME]
        elif allow_checked_batch and self._checked_projects:
            targets = [p for p in self.model.discover_project_names() if p in self._checked_projects and p != DEFAULT_PROJECT_NAME]
        elif allow_checked_batch and len(self.list_projects.selectedItems()) > 1:
            targets = [
                str(it.data(Qt.ItemDataRole.UserRole) or "")
                for it in self.list_projects.selectedItems()
                if str(it.data(Qt.ItemDataRole.UserRole) or "") not in ("", DEFAULT_PROJECT_NAME)
            ]
        elif self._current_project_name and self._current_project_name != DEFAULT_PROJECT_NAME:
            targets = [self._current_project_name]

        if not targets:
            QMessageBox.information(self, "提示", "请先选中（或在左侧勾选多个）至少一个有效大任务。")
            return

        errors: list[str] = []
        selected_video_strategy = None
        eff_orch_source = ""
        if stage == STAGE_PLAN_STORY_VIDEOS:
            eff_orch_source = str(orchestrate_source or "").strip().lower()
            if eff_orch_source not in ("assets", "keyframes"):
                eff_orch_source = "assets" if self._current_stage == GPT_STAGE_ASSETS else "keyframes"
            root_dir_str = str(self.model.projects_root_dir or "").strip()
            if not root_dir_str or not Path(root_dir_str).is_dir():
                QMessageBox.warning(
                    self,
                    "未设置总项目根目录",
                    "请先在设置中配置有效的 GPT 生图总项目根目录（projects_root_dir），再执行 AI 编排视频。",
                )
                return
            root_resolved = Path(root_dir_str).resolve()
            valid_targets: list[str] = []
            missing_targets: list[str] = []
            for pname in targets:
                pdir_p = self.model.get_project_dir(pname)
                try:
                    pdir_res = pdir_p.resolve()
                    under_root = (pdir_res == root_resolved) or pdir_res.is_relative_to(root_resolved)
                except Exception:
                    under_root = False
                if pdir_p.is_dir() and under_root:
                    valid_targets.append(pname)
                else:
                    missing_targets.append(f"{pname}: 项目文件夹不存在于总项目根目录下 ({pdir_p})")
            if not valid_targets:
                QMessageBox.warning(
                    self,
                    "项目目录不存在",
                    "所选大任务在总项目根目录下未找到对应的项目文件夹，无法编排视频：\n\n" + "\n".join(missing_targets),
                )
                return
            if missing_targets:
                errors.extend(missing_targets)
            targets = valid_targets

            selected_video_strategy = self._prompt_step6_video_strategy(
                targets,
                orchestrate_source=eff_orch_source,
            )
            if selected_video_strategy is None:
                return
            src_cn = "绿幕资产直排" if eff_orch_source == "assets" else "剧情关键帧"
            self._log(f"🎬 步骤 6 引擎策略已选定（{src_cn}）：{format_strategy_summary(selected_video_strategy)}")

        story_root_dir = str(getattr(self.config_manager, "story_root_dir", "") or "")
        submitted: list[dict] = []
        skipped_dup: list[str] = []
        skipped_done: list[str] = []
        skipped_no_rework: list[str] = []
        is_batch_multi = len(targets) > 1
        rework_gpt_stage = (
            GPT_STAGE_ASSETS if stage == STAGE_REWORK_ASSETS else (
                GPT_STAGE_KEYFRAMES if stage == STAGE_REWORK_KEYFRAMES else ""
            )
        )
        rework_stage_cn = "资产库" if rework_gpt_stage == GPT_STAGE_ASSETS else ("关键帧" if rework_gpt_stage == GPT_STAGE_KEYFRAMES else "")
        for pname in targets:
            pdir = str(self.model.get_project_dir(pname))
            intake = self.model.load_project_intake(pname)
            if selected_video_strategy is not None:
                try:
                    self.model.save_project_intake(pname, {"video_strategy": selected_video_strategy})
                    intake = self.model.load_project_intake(pname)
                except Exception:
                    pass
            still_pending_rename = ("待分析" in pname)
            if is_batch_multi and stage in (STAGE_ANALYZE_AND_ASSETS, STAGE_ANALYZE_AND_KEYFRAMES) and bool((intake or {}).get("analyzed")) and not still_pending_rename:
                skipped_done.append(pname)
                self._log(f"ℹ️ 项目「{pname}」已完成首次分析建档，批量入队时已自动跳过")
                continue
            if rework_gpt_stage:
                brief = self.model.build_review_brief(project_name=pname, stage=rework_gpt_stage)
                if int(brief.get("count") or 0) <= 0:
                    skipped_no_rework.append(pname)
                    self._log(f"⏭️ 项目「{pname}」在「{rework_stage_cn}」阶段无用户返修备注，已自动跳过，不提交 AI 返修队列")
                    continue
            existing_assets_cnt = sum(
                1
                for t in (self.model.tasks or [])
                if sanitize_project_folder_name(t.get("project_name") or DEFAULT_PROJECT_NAME) == pname
                and normalize_gpt_stage(t.get("stage")) == GPT_STAGE_ASSETS
            )
            existing_keyframes_cnt = sum(
                1
                for t in (self.model.tasks or [])
                if sanitize_project_folder_name(t.get("project_name") or DEFAULT_PROJECT_NAME) == pname
                and normalize_gpt_stage(t.get("stage")) == GPT_STAGE_KEYFRAMES
            )
            live_oral_segs = []
            live_oral_rules = ""
            if self.config_manager is not None:
                try:
                    self.config_manager.load()
                except Exception:
                    pass
                f_script = str((intake or {}).get("foreign_script") or "").strip()
                if f_script and hasattr(self.config_manager, "segment_foreign_oral_script"):
                    live_oral_segs = self.config_manager.segment_foreign_oral_script(f_script)
                    live_oral_rules = self.config_manager.get_oral_segmentation_summary()
            ctx = {
                "project_name": pname,
                "project_dir": pdir,
                "projects_root_dir": str(self.model.projects_root_dir or ""),
                "story_root_dir": story_root_dir,
                "atlas_root_dir": str(getattr(self.config_manager, "atlas_root_dir", "") or "") if self.config_manager else "",
                "intake": intake,
                "song_asset": self.model.get_project_song_asset(pname),
                "oral_segments": live_oral_segs,
                "oral_rules_summary": live_oral_rules,
                "existing_assets_count": existing_assets_cnt,
                "existing_keyframes_count": existing_keyframes_cnt,
            }
            if selected_video_strategy is not None:
                ctx["video_strategy"] = selected_video_strategy
            if eff_orch_source:
                ctx["orchestrate_source"] = eff_orch_source
            try:
                job = self.agy_runner.submit_stage(stage, pname, project_dir=pdir, context=ctx)
                if job.get("already_done"):
                    skipped_done.append(pname)
                    self._log(f"ℹ️ 项目「{pname}」（同编号）已完成「{job.get('stage_label') or stage}」，已自动去重跳过")
                elif job.get("already_queued"):
                    skipped_dup.append(pname)
                    self._log(f"ℹ️ 项目「{pname}」（同编号）已在 AI 队列执行/等待同一阶段，已自动去重跳过")
                else:
                    submitted.append(job)
                    self._log(f"🤖 已加入 AI 队列 [{job['stage_label']}] -> {pname} (job={job['job_id']})")
            except Exception as e:
                errors.append(f"{pname}: {e}")

        self.refresh_projects_list(force_story_refresh=False)
        self._refresh_ai_pipeline_bar()
        if errors:
            QMessageBox.warning(self, "部分任务提交失败", "\n".join(errors))
        elif submitted and (len(submitted) > 1 or skipped_no_rework):
            skip_parts = []
            if skipped_no_rework:
                skip_parts.append(f"无返修备注 {len(skipped_no_rework)} 个")
            if skipped_dup or skipped_done:
                skip_parts.append(f"重复/已完成 {len(skipped_dup) + len(skipped_done)} 个")
            skip_note = f"；已自动跳过 {'、'.join(skip_parts)}" if skip_parts else ""
            self._log(
                f"🚀 已筛选提交 {len(submitted)} 个大任务至 Antigravity 队列（并发上限 {self.agy_runner.max_concurrency()} 路，其余自动排队{skip_note}）"
            )
        elif not submitted and skipped_no_rework:
            extra_parts = []
            if skipped_dup:
                extra_parts.append(f"已在执行/排队中 {len(skipped_dup)} 个")
            if skipped_done:
                extra_parts.append(f"已完成 {len(skipped_done)} 个")
            extra_txt = f"（另有 {'、'.join(extra_parts)}）" if extra_parts else ""
            QMessageBox.information(
                self,
                "无需 AI 返修",
                f"所选项目中 {len(skipped_no_rework)} 个在「{rework_stage_cn}」阶段均未填写用户返修备注"
                f"（单图备注 / 需返修标记 / 补插占位 / 大任务总备注）{extra_txt}，已全部自动跳过，未消耗 AI 算力。",
            )
        elif not submitted and (skipped_dup or skipped_done):
            parts = []
            if skipped_dup:
                parts.append(f"已在执行/排队中 {len(skipped_dup)} 个")
            if skipped_done:
                parts.append(f"已完成分析 {len(skipped_done)} 个")
            QMessageBox.information(self, "已自动去重跳过", f"所选项目无需重复加入 AI 队列（{'，'.join(parts)}）。")

    def _on_ai_stop_current(self):
        if self.agy_runner is None or not self._current_project_name:
            return
        active = self.agy_runner.get_active_job_for_project(
            self._current_project_name,
            str(self.model.get_project_dir(self._current_project_name)),
        )
        if active:
            self.agy_runner.cancel_job(active["job_id"])
            self._log(f"⏹ 已请求停止大任务「{self._current_project_name}」的 Antigravity 任务")
            self._refresh_ai_pipeline_bar()

    def _on_open_ai_monitor(self):
        if self.agy_runner is None:
            return
        dlg = AgyConfigDialog(self.agy_runner, self, initial_tab=1)
        dlg.exec()
        self._refresh_ai_pipeline_bar()

    def _on_agy_job_updated(self, snap: dict):
        if snap.get("scope") == "gpt":
            self._refresh_ai_pipeline_bar()
            self._schedule_ai_list_refresh()

    def _on_agy_queue_changed(self, _r: int, _q: int):
        self._refresh_ai_pipeline_bar()
        self._schedule_ai_list_refresh()

    def _on_agy_job_finished(self, snap: dict):
        if snap.get("scope") == "gpt":
            status = snap.get("status")
            pname = snap.get("project_name")
            if status == "done":
                self._log(f"✅ Antigravity 完成 [{snap.get('stage_label')}]：{pname} ({snap.get('elapsed_sec', 0):.1f}s)")
            elif status == "failed":
                self._log(f"❌ Antigravity 失败 [{snap.get('stage_label')}]：{pname} -> {snap.get('error')}")
            self.reload_from_disk()
            if snap.get("stage") == STAGE_PLAN_STORY_VIDEOS and self.mw is not None:
                story_tab = getattr(self.mw, "story_video_tab", None)
                if story_tab is not None and hasattr(story_tab, "refresh_projects"):
                    try:
                        story_tab.refresh_projects()
                    except Exception:
                        pass

    def _copy_rework_brief_for(self, project_name: str = ""):
        used_global = not bool(project_name)
        res = self.model.build_review_brief(project_name=project_name)
        if int(res.get("count") or 0) == 0 and project_name:
            # 当前大任务没有待返修项时，自动检查全局是否有待返修项
            global_res = self.model.build_review_brief(project_name="")
            if int(global_res.get("count") or 0) > 0:
                res = global_res
                used_global = True
        text = res.get("ai_rework_brief") or ""
        cb = QGuiApplication.clipboard()
        if cb:
            cb.setText(text)
        cnt = int(res.get("count") or 0)
        scope_txt = "全部大任务" if used_global else "当前大任务"
        detail_parts = []
        if res.get("project_note_count"):
            detail_parts.append(f"总备注 {res['project_note_count']} 项")
        if res.get("rework_count"):
            detail_parts.append(f"返修图 {res['rework_count']} 张")
        if res.get("insert_count"):
            detail_parts.append(f"补插占位 {res['insert_count']} 处")
        detail_txt = " + ".join(detail_parts) if detail_parts else f"{cnt} 条"
        self._log(f"📋 已复制 {scope_txt} 返修清单到剪贴板（{detail_txt}）")
        QMessageBox.information(
            self,
            "已复制返修清单",
            f"已将「{scope_txt}」的 {detail_txt} 返修说明及文件路径复制到剪贴板，可直接粘贴给 AI 执行返修。"
            if cnt > 0
            else "当前暂无大任务总备注、「🔧 需返修」标记或补插占位，已复制空清单摘要到剪贴板。",
        )

    def on_copy_rework_brief(self):
        self._copy_rework_brief_for(self._current_project_name)

    def on_add_task(self):
        dlg = _GptTaskEditDialog(
            None,
            default_project_name=self._current_project_name or DEFAULT_PROJECT_NAME,
            default_stage=self._current_stage,
            project_choices=self.model.discover_project_names(),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            vals = dlg.values()
            self._current_project_name = vals["project_name"]
            self._current_stage = normalize_gpt_stage(vals["stage"])
            tab_idx = 0 if self._current_stage == GPT_STAGE_ASSETS else 1
            self.stage_tab_bar.blockSignals(True)
            self.stage_tab_bar.setCurrentIndex(tab_idx)
            self.stage_tab_bar.blockSignals(False)
            self.model.add_tasks([vals])
            self.refresh_all()

    def on_import_table(self):
        dlg = _GptTableImportDialog(
            default_project_name=self._current_project_name or DEFAULT_PROJECT_NAME,
            default_stage=self._current_stage,
            project_choices=self.model.discover_project_names(),
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        items, replace, def_proj, def_stage = dlg.values()
        added_list = self.model.add_tasks(
            items,
            replace_existing=replace,
            default_project_name=def_proj,
            default_stage=def_stage,
        )
        if added_list:
            self._current_project_name = str(added_list[0].get("project_name") or def_proj)
            self._current_stage = normalize_gpt_stage(added_list[0].get("stage") or def_stage)
            tab_idx = 0 if self._current_stage == GPT_STAGE_ASSETS else 1
            self.stage_tab_bar.blockSignals(True)
            self.stage_tab_bar.setCurrentIndex(tab_idx)
            self.stage_tab_bar.blockSignals(False)
        self.refresh_all()
        self._log(f"📥 表格导入完成：新增 {len(added_list)} 条 GPT 生图任务")

    def on_edit_selected(self):
        ids = self._selected_or_checked_ids()
        if not ids:
            QMessageBox.information(self, "提示", "请先选择一条任务。")
            return
        t = self.model.get_task(ids[0])
        if not t:
            return
        dlg = _GptTaskEditDialog(
            t,
            default_project_name=self._current_project_name or DEFAULT_PROJECT_NAME,
            default_stage=self._current_stage,
            project_choices=self.model.discover_project_names(),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.model.update_task(ids[0], **dlg.values())
            self.refresh_all()

    def on_delete_selected(self):
        ids = self._selected_or_checked_ids()
        if not ids:
            QMessageBox.information(self, "提示", "请先选择或勾选要删除的固定占位任务。")
            return
        ans = QMessageBox.question(
            self,
            "确认删除固定占位",
            f"确定从固定占位清单中永久移除选中的 {len(ids)} 个占位吗？\n"
            "（如果只是图不好看需要重生成，请点「🔧 返修」或到看图台删图留空占位，不要删除占位本身）",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.model.delete_tasks(ids)
            self._checked_ids.difference_update(ids)
            self.refresh_all()

    def _rework_task_ids(self, ids: list[str]):
        if not ids:
            return
        res = self.model.rework_tasks([{"task_id": tid} for tid in ids])
        self.refresh_all()
        archived = int(res.get("archived_count") or 0)
        reset_cnt = int(res.get("reworked_count") or 0)
        self._log(f"🔧 已将 {reset_cnt} 条任务重置为待生成，无损归档 {archived} 个旧图至「返修/」")

    def on_rework_selected(self):
        ids = self._selected_or_checked_ids()
        if not ids:
            QMessageBox.information(self, "提示", "请先选择或勾选需要移入返修的任务。")
            return
        self._rework_task_ids(ids)

    def _live_in_flight_task_ids(self, *, prune_offline_batches: bool = False) -> set[str]:
        """返回当前确实处于真实活跃批次/错峰发送队列中的 task_id 集合。"""
        if not self._is_running and not self._wave_active:
            if prune_offline_batches and self._active_batches:
                for bid in list(self._active_batches.keys()):
                    self._active_batches.pop(bid, None)
                    self._record_closed_batch_id(bid)
            return set()
        online_cids: set[str] = set()
        online_cids_known = False
        if prune_offline_batches and self.plugin_server and hasattr(self.plugin_server, "get_online_clients"):
            try:
                online_cids = {
                    str(c.get("client_id") or "")
                    for c in (self.plugin_server.get_online_clients(platform="chatgpt") or [])
                    if str(c.get("client_id") or "")
                }
                online_cids_known = True
            except Exception:
                online_cids = set()
                online_cids_known = False

        live: set[str] = set()
        for bid, binfo in list(self._active_batches.items()):
            cid = str((binfo or {}).get("client_id") or "").strip()
            if prune_offline_batches and online_cids_known and cid and cid not in online_cids:
                self._active_batches.pop(bid, None)
                self._record_closed_batch_id(bid)
                continue
            for tid in (binfo or {}).get("task_ids") or []:
                s = str(tid or "").strip()
                if s:
                    live.add(s)
        for item in list(self._stagger_queue or []):
            for pt in (item or {}).get("tasks") or []:
                s = str((pt or {}).get("task_id") or "").strip()
                if s:
                    live.add(s)
        return live

    def _recover_stale_running_tasks(
        self,
        *,
        message: str = "上次执行中断或卡住，已自动恢复为待生成",
        force_all: bool = False,
        prune_offline_batches: bool = False,
        log_prefix: str = "♻️",
    ) -> int:
        """将不属于任何活跃批次的残留「生成中」任务安全退回 pending。"""
        exclude_ids = set() if force_all else self._live_in_flight_task_ids(prune_offline_batches=prune_offline_batches)
        res = self.model.reset_unfinished_tasks_to_pending(
            exclude_task_ids=exclude_ids,
            include_failed=False,
            include_running=True,
            message=message,
        )
        cnt = int(res.get("total") or 0)
        if cnt > 0:
            self._log(f"{log_prefix} 检测到 {cnt} 条残留「生成中」任务（已无活跃批次/浏览器），已自动恢复为待生成")
        return cnt

    def on_retry_failed_clicked(self):
        live_ids = self._live_in_flight_task_ids(prune_offline_batches=True)
        res = self.model.reset_unfinished_tasks_to_pending(
            exclude_task_ids=live_ids,
            include_failed=True,
            include_running=True,
            reset_attempts=True,
            message="已重置为待生成，可重新执行",
            running_message="原「生成中」任务已中断/卡住，已手动重置为待生成",
        )
        if (
            self._is_running
            and not self._wave_active
            and not self._active_batches
            and not self._stagger_queue
            and not self._prep_in_flight
        ):
            self._finish_gpt_run(notify_wave=False)
        else:
            self.refresh_all()
        total = res["total"]
        if total > 0:
            parts = []
            if res["failed"]:
                parts.append(f"失败 {res['failed']} 条")
            if res["running"]:
                parts.append(f"卡住/生成中 {res['running']} 条")
            if res["other"]:
                parts.append(f"其他未完成 {res['other']} 条")
            detail = "（" + "、".join(parts) + "）" if parts else ""
            skip_note = f"，已跳过 {len(live_ids)} 条正在真实运行的任务" if live_ids else ""
            self._log(f"🔄 已将 {total} 条未完成任务{detail}重置为待生成{skip_note}，可点击「🚀 开始」或「🌐 分批」重新执行")
        elif live_ids:
            QMessageBox.information(self, "提示", f"当前没有失败或卡住的任务（另有 {len(live_ids)} 条任务正在真实运行中，已跳过保护）。")
        else:
            QMessageBox.information(self, "提示", "当前没有失败或卡住的未完成任务。")

    def on_clear_today_anomalies(self):
        cnt = self.model.clear_today_anomalies()
        self._account_consecutive_fails.clear()
        bm_model, bm_tab = self._get_bm_model_and_tab()
        if bm_model and callable(getattr(bm_model, "clear_gpt_cooldown_only", None)):
            try:
                bm_model.clear_gpt_cooldown_only(None)
                if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                    bm_tab.schedule_refresh()
            except Exception:
                pass
        self._refresh_online_badge()
        self._log(f"🧹 已同步清除 {cnt} 条 18 小时冷却/异常账号标记及连续失败计数（已联动浏览器管理）")

    def _current_max_consecutive_fails(self) -> int:
        if hasattr(self, "spin_max_consec_fails") and self.spin_max_consec_fails is not None:
            return max(1, min(20, int(self.spin_max_consec_fails.value() or 3)))
        return max(1, min(20, int(self.model.settings.get("max_consecutive_fails", 3) or 3)))

    def _account_fail_key(self, cid: str, batch_info: dict | None = None, cinfo: dict | None = None) -> str:
        bi = batch_info if isinstance(batch_info, dict) else {}
        ci = cinfo if isinstance(cinfo, dict) else {}
        pid = str(bi.get("profile_id") or ci.get("profile_id") or self._resolve_client_profile_id(ci) or "").strip()
        if pid:
            return f"profile:{pid.lower()}"
        ak = str(bi.get("account_key") or ci.get("instance_id") or bi.get("email") or ci.get("email") or cid or "").strip().lower()
        return ak or str(cid or "").strip().lower()

    def _is_hard_account_stop_failure(self, reason: str, err_msg: str = "", explicit_hard: bool = False) -> bool:
        code = str(reason or "").strip().lower()
        if explicit_hard or code in self._HARD_ACCOUNT_STOP_REASONS:
            return True
        if code in self._SKIP_ONLY_TASK_REASONS:
            return False
        txt = str(err_msg or "")
        if not txt:
            return False
        low = txt.lower()
        # 明确识别额度/配额上限或登录/人机验证类硬停提示，绝不把内容违规/青少年防护限制误判成额度耗尽
        if any(
            k in low
            for k in (
                "没有配额", "无配额", "配额已用完", "配额用完", "配额用尽", "配额不足", "配额已满", "配额上限", "配额重置",
                "额度已用完", "额度用完", "额度用尽", "额度不足", "额度限制", "已达到上传上限", "达到文件上传上限",
                "达到上传限制", "上传限制", "上传配额", "上传次数已满",
                "文件附件数量限制", "附件数量限制", "文件附件限制", "附件上限", "文件上传数量限制", "升级订阅即可立即添加更多文件",
                "no quota", "out of quota", "quota exceeded", "image generation limit", "image creation limit",
                "free plan limit", "rate limit exceeded", "file upload limit", "upload limit reached",
                "file attachment limit", "attachment limit", "maximum number of file attachments", "upgrade to add more files",
                "还可生成 0 张", "还可生成0张", "0 张图像", "0 张图片", "0张图像", "0张图片",
                "0 images remaining", "0 images left",
                "人机验证", "verify you are human", "登录已失效", "未登录", "请先登录", "log in or sign up",
            )
        ):
            return True
        return False

    def _is_skip_only_task_failure(self, reason: str, err_msg: str = "", explicit_skip: bool = False) -> bool:
        """
        判断是否为「仅跳过本条任务、不计入连败、不终止/不冷却浏览器」的内容安全/防护拒画类提醒
        （例如 ChatGPT 提示违反青少年与儿童形象适当描绘的防护限制、内容政策拒画、单条提示过长）。
        """
        if explicit_skip:
            return True
        code = str(reason or "").strip().lower()
        if code in self._SKIP_ONLY_TASK_REASONS:
            return True
        if self._is_hard_account_stop_failure(code, err_msg, False):
            return False
        low = str(err_msg or "").lower()
        if not low:
            return False
        return any(
            k in low
            for k in (
                "防护限制", "青少年与儿童形象适当描绘", "关于青少年与儿童形象", "适当描绘的防护限制",
                "如果你认为此判断有误", "请重试或修改提示语",
                "内容防护", "内容防护跳过", "内容政策", "违反我们的内容", "违反了关于", "可能违反了", "违反了规则", "违反规则",
                "我们的安全系统", "无法生成这张图片", "非常抱歉，生成的图片", "消息过长",
                "content policy", "content policies", "our safety system",
                "safety guardrail", "content guardrail", "policy guardrail", "our guardrails",
                "depiction of minors", "depictions of minors", "appropriate depiction", "message is too long",
            )
        )

    def _reset_account_consecutive_fails(self, ak: str) -> None:
        if ak:
            self._account_consecutive_fails.pop(ak, None)

    def _bump_account_consecutive_fails(self, ak: str, reported=None) -> int:
        cur = int(self._account_consecutive_fails.get(ak, 0)) + 1
        try:
            rep = int(reported) if reported is not None else 0
        except (TypeError, ValueError):
            rep = 0
        nxt = max(cur, rep)
        if ak:
            self._account_consecutive_fails[ak] = nxt
        return nxt

    def on_clear_today_usage(self):
        cnt = self.model.clear_today_usage()
        bm_model, bm_tab = self._get_bm_model_and_tab()
        if bm_model and callable(getattr(bm_model, "clear_today_daily_records", None)):
            try:
                bm_model.clear_today_daily_records(None, platform="gpt")
                if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                    bm_tab.schedule_refresh()
            except Exception:
                pass
        self._refresh_online_badge()
        self._log(f"📅 已同步重置今日（{self.model.today_str()}）GPT 生图账号次数统计（{cnt} 条键，已联动浏览器管理）")

    def _on_clear_menu(self, pos):
        menu = QMenu(self)
        act_anom = menu.addAction("🧹 清除 18 小时失败冷却")
        act_usage = menu.addAction("📅 重置今日 GPT 生图次数记录")
        act_both = menu.addAction("✨ 全部清除（冷却 + 今日次数）")
        chosen = menu.exec(self.btn_clear_anomaly.mapToGlobal(pos))
        if chosen == act_anom:
            self.on_clear_today_anomalies()
        elif chosen == act_usage:
            self.on_clear_today_usage()
        elif chosen == act_both:
            self.on_clear_today_anomalies()
            self.on_clear_today_usage()

    # ── 范围过滤与全局并行调度 ────────────────────────────
    def _current_run_scope(self) -> str:
        return str(self.combo_run_scope.currentData() or "global_all")

    def _tasks_for_scope_by_status(self, status: str, scope: str | None = None) -> list[dict]:
        sc = scope or (self._run_scope if self._is_running else "") or self._current_run_scope()
        matched = [t for t in self.model.tasks if t.get("status") == status]
        if self._run_only_task_ids is not None:
            matched = [t for t in matched if t.get("id") in self._run_only_task_ids]
        if sc == "global_assets":
            return [t for t in matched if normalize_gpt_stage(t.get("stage")) == GPT_STAGE_ASSETS]
        if sc == "global_keyframes":
            return [t for t in matched if normalize_gpt_stage(t.get("stage")) == GPT_STAGE_KEYFRAMES]
        if sc == "current_stage" and self._current_project_name:
            return [
                t for t in matched
                if (t.get("project_name") or DEFAULT_PROJECT_NAME) == self._current_project_name
                and normalize_gpt_stage(t.get("stage")) == self._current_stage
            ]
        if sc == "current_project" and self._current_project_name:
            return [t for t in matched if (t.get("project_name") or DEFAULT_PROJECT_NAME) == self._current_project_name]
        if sc == "checked_projects" and self._checked_projects:
            return [t for t in matched if (t.get("project_name") or DEFAULT_PROJECT_NAME) in self._checked_projects]
        return matched

    def _all_tasks_for_scope(self, scope: str | None = None) -> list[dict]:
        sc = scope or self._current_run_scope()
        tasks = list(self.model.tasks)
        if sc == "global_assets":
            return [t for t in tasks if normalize_gpt_stage(t.get("stage")) == GPT_STAGE_ASSETS]
        if sc == "global_keyframes":
            return [t for t in tasks if normalize_gpt_stage(t.get("stage")) == GPT_STAGE_KEYFRAMES]
        if sc == "current_stage" and self._current_project_name:
            return [
                t for t in tasks
                if (t.get("project_name") or DEFAULT_PROJECT_NAME) == self._current_project_name
                and normalize_gpt_stage(t.get("stage")) == self._current_stage
            ]
        if sc == "current_project" and self._current_project_name:
            return [t for t in tasks if (t.get("project_name") or DEFAULT_PROJECT_NAME) == self._current_project_name]
        if sc == "checked_projects" and self._checked_projects:
            return [t for t in tasks if (t.get("project_name") or DEFAULT_PROJECT_NAME) in self._checked_projects]
        return tasks

    def build_allocation_plan(
        self,
        *,
        scope: str | None = None,
        include_failed: bool = False,
        restrict_cids: set[str] | None = None,
    ) -> dict:
        """构建可视化的 GPT 生图分配预览计划（清晰展示每个在线健康浏览器将按序领取的占位任务列表）。"""
        sc = scope or self._current_run_scope()
        scoped_all = self._all_tasks_for_scope(sc)
        completed_total = 0
        completed_dup = 0
        pending_list: list[dict] = []
        empty_prompt_list: list[dict] = []
        failed_list: list[dict] = []
        with self.model.batch_dir_cache():
            for t in scoped_all:
                ef = self.model.find_task_existing_files(t)
                st = str(t.get("status") or "pending")
                if len(ef) >= 1 and st != "running":
                    completed_total += 1
                    if len(ef) >= 2:
                        completed_dup += 1
                elif st == "failed":
                    failed_list.append(t)
                elif st == "pending":
                    if self.model.is_empty_prompt_slot(t):
                        empty_prompt_list.append(t)
                    else:
                        pending_list.append(t)

        queue_tasks = list(pending_list) + (list(failed_list) if include_failed else [])
        ok_clients, _anom = self._eligible_online_clients(restrict_cids=restrict_cids)
        b_stats = dict(getattr(self, "_last_client_filter_stats", {}) or {})
        max_per_acc = max(1, int(self.spin_max_per_acc.value() or 3))

        buckets: dict[str, dict] = {}
        ordered_cids: list[str] = []
        for c in ok_clients:
            cid = str(c.get("client_id") or "")
            if not cid:
                continue
            rem = self._remaining_today_quota_for_client(c, max_per_acc)
            if rem <= 0:
                continue
            ordered_cids.append(cid)
            buckets[cid] = {
                "client_id": cid,
                "email": str(c.get("email") or ""),
                "is_pro": self._is_client_paid_gpt(c),
                "remaining_quota": rem,
                "tasks": [],
            }

        idx = 0
        progressed = True
        while idx < len(queue_tasks) and progressed and ordered_cids:
            progressed = False
            for cid in ordered_cids:
                if idx >= len(queue_tasks):
                    break
                b = buckets[cid]
                if len(b["tasks"]) < int(b["remaining_quota"]):
                    t = queue_tasks[idx]
                    idx += 1
                    b["tasks"].append({
                        "task_id": t["id"],
                        "name": t.get("name") or t["id"],
                        "slot_label": self.model.get_task_slot_label(t),
                        "project_name": t.get("project_name") or DEFAULT_PROJECT_NAME,
                        "stage": normalize_gpt_stage(t.get("stage")),
                    })
                    progressed = True

        assignments = [buckets[cid] for cid in ordered_cids]
        assigned_cnt = sum(len(a["tasks"]) for a in assignments)
        return {
            "scope": sc,
            "total_slots": len(scoped_all),
            "completed_total": completed_total,
            "completed_duplicate": completed_dup,
            "pending_count": len(pending_list),
            "empty_prompt_count": len(empty_prompt_list),
            "failed_count": len(failed_list),
            "eligible_browsers_count": len(ordered_cids),
            "browser_stats": b_stats,
            "assignments": assignments,
            "assigned_task_count": assigned_cnt,
            "unassigned_overflow_count": max(0, len(queue_tasks) - assigned_cnt),
        }

    def on_open_allocation_plan(self):
        self.model.sync_disk_slots()
        self.refresh_all()
        sc = self._current_run_scope()
        sc_lbl = self.combo_run_scope.currentText()
        if sc == "current_stage" and self._current_project_name:
            st_txt = "绿幕/资产库" if self._current_stage == GPT_STAGE_ASSETS else "剧情关键帧"
            sc_lbl = f"{self._current_project_name} · {st_txt}"
        elif sc == "current_project" and self._current_project_name:
            sc_lbl = f"{self._current_project_name} (全部阶段)"
        plan = self.build_allocation_plan(scope=sc, include_failed=False)
        dlg = GptAllocationPlanDialog(plan, scope_label=sc_lbl, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        act = dlg.chosen_action()
        if act == "run_pending":
            self.on_start_run(scope=sc)
        elif act == "run_with_failed":
            failed_in_scope = [t["id"] for t in self._failed_tasks_for_scope(sc)]
            if failed_in_scope:
                self.model.reset_failed_tasks_to_pending(failed_in_scope)
                self.refresh_all()
            self.on_start_run(scope=sc)
        elif act == "run_wave":
            self.on_gpt_wave_start()

    def _pending_tasks_for_scope(self, scope: str | None = None) -> list[dict]:
        """仅返回已具备有效描述词、可直接一键生图派单的待生成任务（跳过尚待填词的预留空位）。"""
        return [
            t for t in self._tasks_for_scope_by_status("pending", scope)
            if not self.model.is_empty_prompt_slot(t)
        ]

    def _empty_prompt_tasks_for_scope(self, scope: str | None = None) -> list[dict]:
        """返回所选范围内尚待填写描述词的预留空位任务。"""
        return [
            t for t in self._tasks_for_scope_by_status("pending", scope)
            if self.model.is_empty_prompt_slot(t)
        ]

    def _failed_tasks_for_scope(self, scope: str | None = None) -> list[dict]:
        return self._tasks_for_scope_by_status("failed", scope)

    def _update_batch_progress_label(self):
        if not self._is_running:
            if self._run_batch_idx > 0:
                self.lbl_batch_progress.setText(f"🏁 本轮结束（共 {self._run_batch_idx} 批 · 成功 {self._run_done_count} · 失败 {self._run_fail_count}）")
            else:
                self.lbl_batch_progress.setText("")
            return
        in_flight = sum(len(v.get("task_ids") or []) for v in self._active_batches.values())
        queued_cnt = sum(len(d.get("tasks") or []) for d in self._stagger_queue)
        if self._rolling_mode and self._wave_active and self._wave_scheduler and callable(getattr(self._wave_scheduler, "rolling_status_snapshot", None)):
            snap = self._wave_scheduler.rolling_status_snapshot()
            self.lbl_batch_progress.setText(
                f"⚡ 单窗并发中（窗口 {snap['total_slots']}/{snap['max_online']} · 并行 {in_flight + queued_cnt} · 已完成 {self._run_done_count} · 失败 {self._run_fail_count} · 池余 {snap['remaining_pool']}）"
            )
            return
        self.lbl_batch_progress.setText(
            f"📦 第 {self._run_batch_idx} 批执行中（并行 {in_flight + queued_cnt} · 已完成 {self._run_done_count} · 失败 {self._run_fail_count}）"
        )

    def _sync_run_controls_state(self):
        """统一维护「📋 分配 / 🚀 开始 / ⏹ 停止 / 🌐 分批」按钮状态：全局模式与分批启停模式均由同一个「⏹ 停止」按钮随时一键中止。"""
        busy = bool(self._is_running or self._wave_active)
        if hasattr(self, "btn_allocate_plan"):
            self.btn_allocate_plan.setEnabled(not busy)
        self.btn_start.setEnabled(not busy)
        self.btn_wave.setEnabled(not busy)
        self.btn_stop.setEnabled(busy)
        if self._wave_active:
            self.btn_stop.setText("⏹ 停止分批")
            self.btn_stop.setToolTip("立即停止分批启停调度（取消开窗/等待/后续批次与自动重试）并中止正在执行的 GPT 任务")
        else:
            self.btn_stop.setText("⏹ 停止")
            self.btn_stop.setToolTip("立即停止当前全局生图或分批启停任务")

    def on_start_run(
        self,
        *,
        silent: bool = False,
        restrict_cids: set[str] | None = None,
        scope: str | None = None,
        only_task_ids: set[str] | None = None,
        force_platform: str | None = None,
    ) -> int:
        if self._is_running:
            if not silent:
                QMessageBox.information(self, "提示", "全自动生图任务正在执行中，请先等待完成或点击「⏹ 停止」。")
            return 0

        if self.plugin_server and hasattr(self.plugin_server, "is_running") and not self.plugin_server.is_running():
            try:
                self.plugin_server.start()
                if self.mw and hasattr(self.mw, "update_plugin_status_ui"):
                    self.mw.update_plugin_status_ui()
            except Exception:
                pass

        chosen_scope = scope or self._current_run_scope()
        self._run_only_task_ids = set(only_task_ids) if only_task_ids is not None else None
        if self._recover_stale_running_tasks(
            message="检测到残留「生成中」状态（已无活跃批次），已自动恢复为待生成",
            prune_offline_batches=True,
        ) > 0:
            self.refresh_all()
        pending = self._pending_tasks_for_scope(chosen_scope)
        empty_slots = self._empty_prompt_tasks_for_scope(chosen_scope)
        if not pending:
            self._run_only_task_ids = None
            if not silent:
                if empty_slots:
                    QMessageBox.information(
                        self,
                        "空位尚待填写描述词",
                        f"所选范围内有 {len(empty_slots)} 个「➕ 预留空位」尚未填写描述词，暂不能直接生图。\n"
                        "请先双击对应空位填写描述词，或点击「🤖 AI返修资产 / AI返修关键帧」由 AI 自动写词后再点「🚀 开始」。",
                    )
                else:
                    QMessageBox.information(self, "提示", "所选范围内没有「待生成」状态的任务（如需重跑失败任务请点「🔄 重试失败」或「📋 分配」）。")
            return 0
        if empty_slots:
            self._log(f"⏭️ 已自动跳过 {len(empty_slots)} 个尚待填词的空位，其余 {len(pending)} 个已就绪占位正常派单")

        eng = self._current_image_engine()
        if force_platform:
            run_plat = "flow" if str(force_platform).strip().lower() == "flow" else "chatgpt"
        elif eng == "flow":
            run_plat = "flow"
        else:
            run_plat = "chatgpt"

        if not force_platform and not self._wave_active:
            self._dual_flow_started = (run_plat == "flow")
            self._dual_phase = "flow" if run_plat == "flow" else "gpt"

        clients, anom_clients = self._eligible_online_clients(restrict_cids=restrict_cids, platform=run_plat)
        if not clients and eng == "gpt_then_flow" and run_plat == "chatgpt" and not force_platform and not self._wave_active:
            flow_clients, flow_anom = self._eligible_online_clients(restrict_cids=restrict_cids, platform="flow")
            if flow_clients:
                run_plat = "flow"
                self._dual_phase = "flow"
                self._dual_flow_started = True
                clients, anom_clients = flow_clients, flow_anom
                self._log("ℹ️ 当前无可用在线 ChatGPT 浏览器，双引擎「先 GPT 后 Flow」自动直接切换至 Flow 生图！")

        if not clients:
            if not silent:
                stats = getattr(self, "_last_client_filter_stats", {}) or {}
                parts = []
                if stats.get("not_logged_in"):
                    parts.append(f"{stats['not_logged_in']} 个未登录 ChatGPT（已在浏览器管理标注「G 未登录」）")
                if stats.get("quota_done"):
                    parts.append(f"{stats['quota_done']} 个今日已达每号上限（明日 0 点自动刷新，可右键「🧹 清异常」重置）")
                if anom_clients or stats.get("cooldown"):
                    parts.append(f"{len(anom_clients)} 个处于配额/异常冷却")
                if stats.get("group_excluded"):
                    parts.append(f"{stats['group_excluded']} 个因当前「分组」筛选被排除")
                extra = "\n（" + "；".join(parts) + "）" if parts else ""
                plat_title = "无可用 Google Flow 浏览器" if run_plat == "flow" else "无可用生图浏览器"
                plat_hint = (
                    "当前没有可派单的在线 flow.google.com 项目标签页，请先在「🌐 浏览器管理」打开 Flow 账号或点击「🌐 分批」。"
                    if run_plat == "flow"
                    else "当前没有可派单的在线 chatgpt.com 标签页，请先在「🌐 浏览器管理」打开账号或点击「🌐 分批」。"
                )
                QMessageBox.warning(self, plat_title, f"{plat_hint}{extra}")
            return 0

        self._active_run_platform = run_plat
        self._save_ui_settings()
        self._is_running = True
        self._prep_in_flight = False
        self._run_stop_requested = False
        self._run_restrict_cids = set(restrict_cids) if restrict_cids is not None else None
        self._run_scope = chosen_scope
        self._run_account_counts = {}
        self._run_account_last_seq = {}
        self._account_consecutive_fails = {}
        self._isolation_blocked_cids.clear()
        self._run_seq_counter = 0
        self._run_rr_cursor = 0
        self._run_batch_idx = 0
        self._run_done_count = 0
        self._run_fail_count = 0
        self._active_batches.clear()
        self._stagger_queue.clear()
        self._stagger_timer.stop()

        self._sync_run_controls_state()
        self._batch_watchdog_timer.start()

        dispatched_cnt = self._dispatch_next_gpt_batch()
        if dispatched_cnt <= 0:
            self._finish_gpt_run()
        return dispatched_cnt

    def _dispatch_next_gpt_batch(self) -> int:
        if not self._is_running or self._run_stop_requested or self._prep_in_flight:
            return 0

        pending = self._pending_tasks_for_scope(self._run_scope)
        if not pending:
            return 0

        eff_plat = self._effective_phase_platform()
        eff_restrict_cids = self._run_restrict_cids
        if self._rolling_mode and self._wave_active:
            cand_cids = set(self._rolling_dispatchable_cids) - set(self._rolling_retired_cids) - set(self._isolation_blocked_cids)
            if not cand_cids:
                return 0
            eff_restrict_cids = cand_cids

        clients, _anom = self._eligible_online_clients(restrict_cids=eff_restrict_cids, platform=eff_plat)
        if not clients:
            return 0

        max_per_acc = max(1, int(self.spin_max_per_acc.value() or 3))
        concurrency = max(1, int(self.spin_batch_concurrency.value() or 3))
        busy_cids = {v.get("client_id") for v in self._active_batches.values()}
        busy_cids.update(
            d.get("client_id") for d in self._stagger_queue
            if isinstance(d, dict) and d.get("client_id")
        )

        eligible_with_cap: list[dict] = []
        cap_by_cid: dict[str, int] = {}
        used_by_cid: dict[str, int] = {}
        for c in clients:
            cid = str(c.get("client_id") or "")
            if cid in busy_cids:
                continue
            rem_cap = self._remaining_today_quota_for_client(c, max_per_acc, platform=eff_plat)
            if rem_cap > 0:
                eligible_with_cap.append(c)
                cap_by_cid[cid] = rem_cap
                ak = self._account_key_for_client(c) or cid
                used_by_cid[cid] = self._run_account_counts.get(ak, 0) if (eff_plat == "flow" or self._is_feedback_quota_mode()) else max(0, max_per_acc - rem_cap)

        if not eligible_with_cap:
            return 0

        is_wave_multi = bool(self._wave_active and (self._rolling_mode or self._run_restrict_cids is not None))
        assignments: list[tuple[str, dict, list[dict]]] = []

        if is_wave_multi:
            # 分批/单窗动态并发模式：按本波就绪浏览器分配任务；
            # 单窗动态并发下结合「正在启动/连线/加载中的兄弟浏览器数量」计算公平上限，
            # 防止第 1 个最先连线的浏览器一口吞光全部 3~5 条待生成任务，导致其余并行浏览器刚连线就因「无待生成任务」被秒关！
            ordered_clients = list(eligible_with_cap)
            eff_cap_by_cid = dict(cap_by_cid)
            if self._rolling_mode and self._wave_active and self._wave_scheduler is not None:
                try:
                    snap = self._wave_scheduler.rolling_status_snapshot()
                    total_wave_slots = int(snap.get("total_slots") or 0)
                    max_online = max(1, int(snap.get("max_online") or len(ordered_clients) or 1))
                    # 计算当前波次内所有“尚未领到批次的空闲 + 正在启动/连线”兄弟浏览器总数，
                    # 防止先连线的 1 个浏览器把全部 3~5 条待生成任务吞光导致其他并行窗口被饿死关窗！
                    idle_or_booting = max(len(ordered_clients), total_wave_slots - len(busy_cids))
                    target_parallel = max(len(ordered_clients), min(max_online, idle_or_booting))
                    if target_parallel > len(ordered_clients):
                        fair_share = max(1, len(pending) // target_parallel)
                        for cid_k in list(eff_cap_by_cid.keys()):
                            eff_cap_by_cid[cid_k] = min(eff_cap_by_cid[cid_k], fair_share)
                except Exception:
                    pass
            buckets: dict[str, list[dict]] = {str(c["client_id"]): [] for c in ordered_clients}
            pending_idx = 0
            made_progress = True
            while pending_idx < len(pending) and made_progress:
                made_progress = False
                for c in ordered_clients:
                    if pending_idx >= len(pending):
                        break
                    cid = str(c["client_id"])
                    if len(buckets[cid]) < eff_cap_by_cid[cid]:
                        t = pending[pending_idx]
                        pending_idx += 1
                        t_copy = dict(t)
                        t_copy["_resolved_output_dir"] = str(self.model.resolve_task_output_dir(t))
                        buckets[cid].append(t_copy)
                        made_progress = True

            for c in ordered_clients:
                cid = str(c["client_id"])
                if not buckets[cid]:
                    continue
                ak = self._account_key_for_client(c) or cid
                self._run_account_counts[ak] = self._run_account_counts.get(ak, 0) + len(buckets[cid])
                self._run_seq_counter += 1
                self._run_account_last_seq[ak] = self._run_seq_counter
                assignments.append((cid, c, buckets[cid]))
            dispatched_task_count = sum(len(ts) for _cid, _c, ts in assignments)
        else:
            # 全局开始模式：按「已完成+进行中次数最少、最久未派单」公平轮转
            indexed = list(enumerate(eligible_with_cap))
            indexed.sort(
                key=lambda item: (
                    used_by_cid[str(item[1]["client_id"])],
                    self._run_account_last_seq.get(
                        self._account_key_for_client(item[1]) or str(item[1]["client_id"]),
                        0,
                    ),
                    item[0],
                )
            )
            ordered_clients = [item[1] for item in indexed]
            avail_slots = max(0, concurrency - len(busy_cids))
            if avail_slots <= 0:
                return 0
            batch_size = min(avail_slots, len(ordered_clients), len(pending))
            picked_clients = ordered_clients[:batch_size]
            picked_tasks = pending[:batch_size]

            for c, t in zip(picked_clients, picked_tasks):
                cid = str(c["client_id"])
                ak = self._account_key_for_client(c) or cid
                self._run_account_counts[ak] = self._run_account_counts.get(ak, 0) + 1
                self._run_seq_counter += 1
                self._run_account_last_seq[ak] = self._run_seq_counter
                t_copy = dict(t)
                t_copy["_resolved_output_dir"] = str(self.model.resolve_task_output_dir(t))
                assignments.append((cid, c, [t_copy]))
            dispatched_task_count = len(assignments)

        if not assignments or dispatched_task_count <= 0:
            return 0

        if self._rolling_mode and self._wave_active:
            for cid, _c, _tl in assignments:
                self._rolling_dispatchable_cids.discard(cid)

        self._run_batch_idx += 1
        self._prep_in_flight = True
        for cid, _c, t_list in assignments:
            for t in t_list:
                self.model.update_task(
                    t["id"],
                    status="running",
                    assigned_client=cid,
                    message=f"第 {self._run_batch_idx} 批准备参考图中...",
                )

        rem_after = max(0, len(pending) - dispatched_task_count)
        plat_tag = "🌊 Flow" if eff_plat == "flow" else "🎨 GPT"
        quota_desc = "反馈检测" if (eff_plat == "chatgpt" and self._is_feedback_quota_mode()) else (
            "0点数生图" if eff_plat == "flow" else f"每号上限 {max_per_acc}"
        )
        self._log(
            f"📦 [{plat_tag}] 启动第 {self._run_batch_idx} 批 [{self._run_scope}]（{len(assignments)} 个浏览器 · 共 {dispatched_task_count} 任务 · {quota_desc} · 剩余待生成 {rem_after} 条）"
        )
        self._update_batch_progress_label()

        timeout_sec = max(60, int(self.model.settings.get("task_timeout_sec", 300) or 300))
        upload_timeout_sec = max(30, min(900, int(self.model.settings.get("upload_timeout_sec", 180) or 180)))
        image_load_grace_sec = max(10, min(300, int(self.model.settings.get("image_load_grace_sec", 45) or 45)))
        batch_settings = {
            "platform": eff_plat,
            "create_image": True,
            "web_search": self.chk_web_search.isChecked(),
            "auto_nudge": self.chk_auto_nudge.isChecked(),
            "timeout_ms": timeout_sec * 1000,
            "upload_timeout_ms": upload_timeout_sec * 1000,
            "image_load_grace_ms": image_load_grace_sec * 1000,
            "max_consecutive_fails": self._current_max_consecutive_fails(),
            "flow_image_model": str(self.model.settings.get("flow_image_model") or "nano_banana_3"),
            "flow_image_resolution": str(self.model.settings.get("flow_image_resolution") or "2K"),
            "flow_image_thinking": str(self.model.settings.get("flow_image_thinking") or "中"),
        }

        self._prep_worker = _PrepUploadWorker(
            assignments=assignments,
            prep_dir=self._prep_dir,
            collage_over_3=self.chk_collage_over_3.isChecked(),
            batch_settings=batch_settings,
            parent=self,
        )
        self._prep_worker.finished_signal.connect(self._on_prep_finished)
        self._prep_worker.start()
        return dispatched_task_count

    def _send_single_dispatch(self, d: dict, batch_settings: dict) -> bool:
        cid = d["client_id"]
        cinfo = d["client_info"]
        payload_tasks = d["tasks"]
        eff_plat = str((batch_settings or {}).get("platform") or cinfo.get("platform") or self._effective_phase_platform() or "chatgpt").strip().lower()
        is_flow_plat = (eff_plat == "flow")
        # 防幽灵派单：若该浏览器在参考图准备期间已被回收/关闭/防串图隔离，安全退回 pending 不发送！
        if cid in self._rolling_retired_cids or cid in self._isolation_blocked_cids:
            for pt in payload_tasks:
                t = self.model.get_task(pt["task_id"])
                if t and t.get("status") == "running":
                    self.model.update_task(
                        pt["task_id"],
                        status="pending",
                        assigned_client="",
                        message="原浏览器已关闭回收，任务自动退回待派发",
                    )
            return False
        bid = f"{'flowimg' if is_flow_plat else 'gptbatch'}_{uuid.uuid4().hex[:8]}"
        pid_res = self._resolve_client_profile_id(cinfo)
        send_settings = dict(batch_settings or {})
        ak_fail = self._account_fail_key(
            cid,
            {"profile_id": pid_res, "account_key": self._account_key_for_client(cinfo), "email": cinfo.get("email") or ""},
            cinfo,
        )
        send_settings["max_consecutive_fails"] = self._max_consecutive_fails_for_client(
            cid,
            {"profile_id": pid_res, "account_key": self._account_key_for_client(cinfo), "email": cinfo.get("email") or ""},
            cinfo,
        )
        send_settings["initial_consecutive_fails"] = int(self._account_consecutive_fails.get(ak_fail, 0))
        ext_ver = str(cinfo.get("ext_version") or "").strip()
        if ext_ver and cid not in self._warned_old_ext_cids:
            try:
                from version import __version__ as _app_ver
                from services.extension_sync import _ver_tuple as _vt
                if _vt(ext_ver) < _vt(_app_ver):
                    self._warned_old_ext_cids.add(cid)
                    self._log(
                        f"⚠️ [{cid}] 浏览器插件版本过旧 (v{ext_ver} < v{_app_ver})，缺少最新防丢图/慢网修复！请在浏览器扩展页刷新 FlowCue 插件或重新加载最新插件目录。"
                    )
            except Exception:
                pass
        ok = False
        if self.plugin_server and hasattr(self.plugin_server, "send_gpt_tasks_to_client"):
            ok = self.plugin_server.send_gpt_tasks_to_client(cid, bid, payload_tasks, settings=send_settings)
        if ok:
            tids = [pt["task_id"] for pt in payload_tasks]
            now_mono = time.monotonic()
            self._active_batches[bid] = {
                "client_id": cid,
                "platform": eff_plat,
                "account_key": self._account_key_for_client(cinfo),
                "email": str(cinfo.get("email") or ""),
                "profile_id": pid_res,
                "task_ids": tids,
                "started_at": now_mono,
                "last_activity_at": now_mono,
                "timeout_sec": max(
                    120.0,
                    (float(batch_settings.get("timeout_ms", 300000)) + float(batch_settings.get("upload_timeout_ms", 180000))) / 1000.0,
                ),
            }
            if not self._wave_active and pid_res:
                try:
                    from services.browser_launcher import get_browser_lease_manager
                    get_browser_lease_manager().acquire_profiles(
                        [pid_res],
                        owner_id=self._manual_lease_owner_id,
                        owner_label="🌊 全自动生图(Flow)" if is_flow_plat else "🎨 全自动生图(GPT)",
                        platform="flow" if is_flow_plat else "chatgpt",
                    )
                except Exception:
                    pass
            for idx_t, tid in enumerate(tids, start=1):
                prog_hint = f"第 {self._run_batch_idx} 批队列 {idx_t}/{len(tids)}" if len(tids) > 1 else f"第 {self._run_batch_idx} 批进行中"
                self.model.update_task(
                    tid,
                    status="running",
                    assigned_client=cid,
                    assigned_email=str(cinfo.get("email") or ""),
                    message=prog_hint,
                )
            ref_total = sum(len(pt.get("upload_paths") or []) for pt in payload_tasks)
            ref_hint = f"，含 {ref_total} 张参考图" if ref_total > 0 else "，无参考图"
            plat_lbl = "Flow 生图" if is_flow_plat else "GPT 生图"
            self._log(f"🚀 [第 {self._run_batch_idx} 批] 已向 {cid} 派发 {len(tids)} 条 {plat_lbl}任务{ref_hint} (batch={bid})")
            return True

        b_fail = {
            "client_id": cid,
            "platform": eff_plat,
            "account_key": self._account_key_for_client(cinfo),
            "email": str(cinfo.get("email") or ""),
            "profile_id": self._resolve_client_profile_id(cinfo),
            "task_ids": [pt["task_id"] for pt in payload_tasks],
        }
        self._requeue_or_fail_batch_tasks(
            b_fail,
            failed_tid="",
            reason="dispatch_failed",
            err_msg=f"向 {cid} 发送任务失败",
        )
        self._mark_client_cooldown(cid, "dispatch_failed", f"向 {cid} 发送生图任务失败", batch_info=b_fail, platform=eff_plat)
        if self._rolling_mode and self._wave_active:
            self._retire_rolling_client(cid, reason="发送任务失败", requeue_profile=False)
        return False

    def _send_next_staggered_dispatch(self):
        if not self._is_running or self._run_stop_requested or not self._stagger_queue:
            return
        d = self._stagger_queue.pop(0)
        self._send_single_dispatch(d, self._stagger_settings)
        if self._stagger_queue and not self._run_stop_requested:
            stagger_ms = int(round(max(0.0, float(self.model.settings.get("stagger_sec", 1.5) or 0.0)) * 1000))
            if stagger_ms > 0:
                self._stagger_timer.start(stagger_ms)
            else:
                while self._stagger_queue and not self._run_stop_requested:
                    self._send_single_dispatch(self._stagger_queue.pop(0), self._stagger_settings)
        self.refresh_all()
        self._update_batch_progress_label()
        self._check_batch_complete_or_advance()

    def _on_prep_finished(self, res: dict):
        self._prep_in_flight = False
        for line in res.get("logs") or []:
            self._log(line)
        for tid, err in res.get("prep_errors") or []:
            self.model.update_task(tid, status="failed", message=f"参考图准备失败: {err}")
            self._run_fail_count += 1

        if self._run_stop_requested:
            for d in (res.get("dispatches") or []):
                for pt in (d.get("tasks") or []):
                    t = self.model.get_task(pt["task_id"])
                    if t and t.get("status") == "running":
                        self.model.update_task(pt["task_id"], status="pending", assigned_client="", message="已手动停止，退回待生成")
            self.refresh_all()
            self._finish_gpt_run()
            return

        raw_dispatches = res.get("dispatches") or []
        dispatches = []
        for d in raw_dispatches:
            dcid = str(d.get("client_id") or "")
            if dcid in self._rolling_retired_cids or dcid in self._isolation_blocked_cids:
                for pt in (d.get("tasks") or []):
                    t = self.model.get_task(pt["task_id"])
                    if t and t.get("status") == "running":
                        self.model.update_task(
                            pt["task_id"],
                            status="pending",
                            assigned_client="",
                            message="原浏览器已关闭回收，任务自动退回待派发",
                        )
                continue
            dispatches.append(d)
        batch_settings = res.get("batch_settings") or {}
        if not dispatches:
            self.refresh_all()
            if self._rolling_mode and self._wave_active and self._rolling_dispatchable_cids:
                self._trigger_rolling_dispatch()
            self._check_batch_complete_or_advance()
            return

        stagger_ms = int(round(max(0.0, float(self.model.settings.get("stagger_sec", 1.5) or 0.0)) * 1000))
        if stagger_ms <= 0 or len(dispatches) <= 1:
            for d in dispatches:
                self._send_single_dispatch(d, batch_settings)
        else:
            self._stagger_settings = batch_settings
            first = dispatches[0]
            rest = dispatches[1:]
            self._stagger_queue = list(rest)
            for d in rest:
                for pt in d.get("tasks") or []:
                    self.model.update_task(
                        pt["task_id"],
                        status="running",
                        assigned_client=d["client_id"],
                        message=f"第 {self._run_batch_idx} 批错峰等待发送...",
                    )
            self._send_single_dispatch(first, batch_settings)
            if self._stagger_queue:
                self._stagger_timer.start(stagger_ms)

        self.refresh_all()
        self._update_batch_progress_label()
        if self._rolling_mode and self._wave_active and not self._run_stop_requested and self._rolling_dispatchable_cids:
            self._trigger_rolling_dispatch()
        self._check_batch_complete_or_advance()

    def _check_batch_complete_or_advance(self):
        if not self._is_running:
            return
        if self._rolling_mode and self._wave_active:
            if self._prep_in_flight or self._active_batches or self._stagger_queue or self._rolling_ready_waiting:
                return
            if not self._run_stop_requested and self._rolling_dispatchable_cids:
                self._trigger_rolling_dispatch()
                if self._prep_in_flight or self._active_batches or self._stagger_queue:
                    return
            if self._wave_scheduler and callable(getattr(self._wave_scheduler, "recheck_rolling_slots", None)):
                self._wave_scheduler.recheck_rolling_slots()
            if self._wave_scheduler and self._wave_scheduler.is_active():
                return
            self._finish_gpt_run(notify_wave=False)
            return
        if self._active_batches or self._stagger_queue:
            return
        if not self._run_stop_requested:
            if self._dispatch_next_gpt_batch() > 0:
                return
        self._finish_gpt_run()

    def _finish_gpt_run(self, *, notify_wave: bool = True):
        self._stagger_timer.stop()
        self._stagger_queue.clear()
        self._batch_watchdog_timer.stop()
        for bid in list(self._active_batches.keys()):
            self._active_batches.pop(bid, None)
            self._record_closed_batch_id(bid)
        self._prep_in_flight = False
        self._is_running = False
        self._run_only_task_ids = None
        # 兜底回收：本轮已结束，任何仍停留在 running 状态的任务一律退回 pending 防止永久卡死
        self._recover_stale_running_tasks(
            message="本轮运行已结束，未完成任务已自动退回待生成",
            force_all=True,
        )
        try:
            from services.browser_launcher import get_browser_lease_manager
            get_browser_lease_manager().release_owner(self._manual_lease_owner_id)
        except Exception:
            pass
        self._sync_run_controls_state()
        self.refresh_all()
        self._refresh_online_badge()
        self._update_batch_progress_label()
        rem_pending = len(self._pending_tasks_for_scope(self._run_scope))
        finished_plat = "flow" if self._active_run_platform == "flow" else "chatgpt"
        plat_lbl = "Flow 生图" if finished_plat == "flow" else "GPT 生图"
        self._log(
            f"🏁 本轮 {plat_lbl}结束（共 {self._run_batch_idx} 批）：完成 {self._run_done_count}，失败 {self._run_fail_count}"
            + (f"，范围剩余待生成 {rem_pending} 条" if rem_pending else "")
        )
        if notify_wave and self._wave_active and not self._rolling_mode and self._wave_scheduler and not self._wave_user_stopped:
            self._wave_scheduler.notify_wave_tasks_done(stop_after_close=(rem_pending == 0))
            return

        # 手动运行模式下的「先 GPT 后 Flow」双引擎自动接力
        if (
            not self._wave_active
            and not self._run_stop_requested
            and self._current_image_engine() == "gpt_then_flow"
            and finished_plat == "chatgpt"
            and not self._dual_flow_started
            and rem_pending > 0
        ):
            flow_c, _flow_an = self._eligible_online_clients(platform="flow")
            if flow_c:
                self._dual_flow_started = True
                self._dual_phase = "flow"
                sc_next = self._run_scope
                self._log(
                    f"🌊 双引擎接力：GPT 阶段已结束，剩余 {rem_pending} 条待生成任务，检测到 {len(flow_c)} 个在线 Flow 浏览器，自动切换至 Flow 生图！"
                )
                QTimer.singleShot(300, lambda sc=sc_next: self.on_start_run(silent=True, scope=sc, force_platform="flow"))

    def _requeue_or_fail_batch_tasks(
        self,
        batch_info: dict | None,
        *,
        failed_tid: str = "",
        reason: str = "",
        err_msg: str = "",
        force_requeue_if_eligible: bool = False,
    ) -> tuple[int, int]:
        """
        将异常/断线批次中未完成任务安全回收：
        - 未轮到执行的排队任务：无论哪种模式一律退回 pending；
        - 当前失败的任务：若处于分批启停模式且非提示词合规拦截（content_refusal / message_too_long），
          在重试上限 (<3) 内退回 pending 留给下一批继续生成；
          若是账号级未登录/0次配额且当前仍有其他健康在线浏览器，同样退回 pending 立即改派其他账号（且不消耗任务重试次数）；
          否则标为 failed。
        返回 (退回 pending 数量, 标记 failed 数量)。
        """
        if not isinstance(batch_info, dict):
            return 0, 0
        prompt_blocked = reason in ("content_refusal", "message_too_long")
        is_account_skip = (
            reason in ("not_logged_in", "logged_out", "auth_expired", "quota_exceeded", "upload_quota_exceeded", "upload_limit")
            or reason in self._ISOLATION_ABORT_REASONS
        )
        has_other_healthy = False
        if force_requeue_if_eligible and not self._wave_active and not prompt_blocked:
            try:
                ok_c, _an_c = self._eligible_online_clients(restrict_cids=self._run_restrict_cids)
                has_other_healthy = bool(ok_c)
            except Exception:
                has_other_healthy = False
        requeued = 0
        failed_marked = 0
        batch_updates: list[tuple[str, dict]] = []
        for tid in list(batch_info.get("task_ids") or []):
            t = self.model.get_task(tid)
            if not t or t.get("status") != "running":
                continue
            is_target_failed = bool(failed_tid and tid == failed_tid) or (not failed_tid and not batch_info.get("_has_failure"))
            if failed_tid and tid != failed_tid:
                # 队列中尚未执行的后续任务：一律退回 pending
                batch_updates.append((
                    tid,
                    {
                        "status": "pending",
                        "assigned_client": "",
                        "message": f"原账号异常({reason or 'failed'})，未执行任务已自动退回待生成",
                    },
                ))
                requeued += 1
            elif (self._wave_active or has_other_healthy) and not prompt_blocked and (is_account_skip or int(t.get("attempts") or 0) < 3):
                next_attempts = int(t.get("attempts") or 0) if is_account_skip else (int(t.get("attempts") or 0) + 1)
                requeue_msg = (
                    f"原账号未登录或配额/附件已达上限({reason})，任务已自动退回改派其他账号"
                    if is_account_skip
                    else f"原账号异常({reason or 'failed'})，任务已自动留给下一批生成"
                )
                batch_updates.append((
                    tid,
                    {
                        "status": "pending",
                        "assigned_client": "",
                        "attempts": next_attempts,
                        "message": requeue_msg,
                    },
                ))
                requeued += 1
            else:
                batch_updates.append((
                    tid,
                    {
                        "status": "failed",
                        "attempts": int(t.get("attempts") or 0) + (1 if is_target_failed else 0),
                        "message": err_msg or f"浏览器异常({reason or 'failed'})，留待重试",
                    },
                ))
                failed_marked += 1
                self._run_fail_count += 1
        if batch_updates:
            self.model.update_tasks_batch(batch_updates, persist=True)
        batch_info["_has_failure"] = True
        return requeued, failed_marked

    def _on_batch_watchdog_tick(self):
        if not self._is_running:
            self._batch_watchdog_timer.stop()
            return
        if not self._active_batches:
            return
        now_mono = time.monotonic()
        online_cids = set()
        online_cids_known = False
        if self.plugin_server and hasattr(self.plugin_server, "get_online_clients"):
            try:
                eff_plat = self._effective_phase_platform()
                online_cids = {str(c.get("client_id") or "") for c in self._online_clients_for_platform(eff_plat)}
                online_cids_known = True
            except Exception:
                online_cids = set()
                online_cids_known = False

        stale_bids = []
        for bid, binfo in list(self._active_batches.items()):
            cid = str(binfo.get("client_id") or "")
            last_act = float(binfo.get("last_activity_at") or binfo.get("started_at") or now_mono)
            task_cnt = max(1, len(binfo.get("task_ids") or []))
            per_task_to = float(binfo.get("timeout_sec") or 300.0)
            max_idle = per_task_to * task_cnt + 120.0
            # 放宽短暂离线容忍窗口至 90s（防止慢网或扩展后台短暂重连时过早判死批次、丢弃即将完成的成图）；
            # 注意：用 online_cids_known 而非 bool(online_cids)，避免「所有浏览器都关闭（集合为空）」时跳过离线判定！
            if (cid and online_cids_known and cid not in online_cids and now_mono - last_act > 90.0) or (now_mono - last_act > max_idle):
                stale_bids.append((bid, online_cids_known and cid not in online_cids))

        if not stale_bids:
            return
        for bid, was_offline in stale_bids:
            binfo = self._active_batches.pop(bid, None)
            if bid:
                self._record_watchdog_expired_batch_id(bid)
            if not binfo:
                continue
            cid = str(binfo.get("client_id") or "")
            if (not was_offline) and self.plugin_server and cid:
                try:
                    self.plugin_server.send_rpc_action(cid, "stop_gpt_tasks", {"batch_id": bid})
                except Exception:
                    pass
            reason = "disconnected" if was_offline else "watchdog_timeout"
            msg = "浏览器已离线超时(90s)" if was_offline else "长时间未返回进度"
            self._requeue_or_fail_batch_tasks(binfo, failed_tid="", reason=reason, err_msg=msg)
            self._mark_client_cooldown(cid, reason, msg, batch_info=binfo)
            self._log(f"⏱️ [{cid}] {msg}，已收回未完成任务并推进后续调度（若迟到成图回传且任务未完成将自动抢救落盘）")
            if self._rolling_mode and self._wave_active:
                self._retire_rolling_client(cid, reason=msg, requeue_profile=False)
        self.refresh_all()
        self._update_batch_progress_label()
        self._check_batch_complete_or_advance()

    def on_stop_run(self):
        was_wave = bool(self._wave_active)
        was_running = bool(self._is_running)
        self._run_stop_requested = True
        self._wave_user_stopped = True
        self._dual_flow_started = False
        self._dual_phase = "gpt"
        self._stagger_timer.stop()
        self._batch_watchdog_timer.stop()
        self._wave_ready_wait_timer.stop()
        self._wave_ready_wait_ctx = None

        reverted = 0
        if self._stagger_queue:
            for d in self._stagger_queue:
                for pt in d.get("tasks") or []:
                    t = self.model.get_task(pt["task_id"])
                    if t and t.get("status") == "running":
                        self.model.update_task(pt["task_id"], status="pending", assigned_client="", message="已手动停止，退回待生成")
                        reverted += 1
            self._stagger_queue.clear()

        stopped_cids = 0
        active_snapshot = list(self._active_batches.items())
        self._active_batches.clear()
        for bid, info in active_snapshot:
            if bid:
                self._record_closed_batch_id(bid)
            cid = str(info.get("client_id") or "")
            if self.plugin_server and cid:
                try:
                    self.plugin_server.send_rpc_action(cid, "stop_gpt_tasks", {"batch_id": bid})
                    stopped_cids += 1
                except Exception:
                    pass
            for tid in info.get("task_ids") or []:
                t = self.model.get_task(tid)
                if t and t.get("status") == "running":
                    self.model.update_task(tid, status="pending", assigned_client="", message="已手动停止，退回待生成")
                    reverted += 1

        reverted += self._recover_stale_running_tasks(
            message="已手动停止，未完成任务已自动退回待生成",
            force_all=True,
        )

        if was_wave or (self._wave_scheduler and self._wave_scheduler.is_active()):
            self.stop_gpt_wave()

        try:
            from services.browser_launcher import get_browser_lease_manager
            get_browser_lease_manager().release_owner(self._manual_lease_owner_id)
        except Exception:
            pass

        if was_wave and stopped_cids:
            self._log(f"⏹ 已停止分批启停调度，并向 {stopped_cids} 个运行中的 ChatGPT 浏览器发送停止指令（{reverted} 条进行中任务退回待生成）")
        elif was_wave:
            self._log("⏹ 已立即停止分批启停调度（取消后续开窗、等待与自动重试）")
        elif stopped_cids or was_running:
            self._log(f"⏹ 已向 {stopped_cids} 个运行中的 ChatGPT 标签页发送停止指令（{reverted} 条进行中任务退回待生成）")
        else:
            self._log("⏹ 当前任务已停止")

        if was_running or self._is_running:
            self._finish_gpt_run()
        else:
            self._prep_in_flight = False
            self._sync_run_controls_state()
            self.refresh_all()
            self._update_batch_progress_label()

    def _record_closed_batch_id(self, bid: str):
        clean = str(bid or "").strip()
        if not clean:
            return
        if clean not in self._closed_batch_ids:
            self._closed_batch_ids.append(clean)
            if len(self._closed_batch_ids) > 200:
                self._closed_batch_ids = self._closed_batch_ids[-120:]

    def _record_watchdog_expired_batch_id(self, bid: str):
        clean = str(bid or "").strip()
        if not clean:
            return
        if clean not in self._watchdog_expired_batch_ids:
            self._watchdog_expired_batch_ids.append(clean)
            if len(self._watchdog_expired_batch_ids) > 200:
                self._watchdog_expired_batch_ids = self._watchdog_expired_batch_ids[-120:]

    def _send_gpt_result_ack(
        self,
        cid: str,
        req_id: str,
        *,
        ok: bool,
        saved_paths: list[str] | None = None,
        error: str = "",
        reason: str = "",
        retryable: bool = False,
        rescued: bool = False,
    ):
        if not (cid and req_id and self.plugin_server and hasattr(self.plugin_server, "send_rpc_action")):
            return
        names = [Path(p).name for p in (saved_paths or []) if str(p or "").strip()]
        try:
            self.plugin_server.send_rpc_action(
                cid,
                "gpt_task_result_ack",
                {
                    "ok": bool(ok),
                    "saved_count": len(names),
                    "saved_names": names,
                    "error": str(error or ""),
                    "reason": str(reason or ""),
                    "retryable": bool(retryable),
                    "rescued": bool(rescued),
                },
                request_id=req_id,
            )
        except Exception:
            pass

    def _on_hosted_event(self, payload: dict):
        if not isinstance(payload, dict):
            return
        ev_type = str(payload.get("type") or "")
        if not ev_type.startswith("gpt_"):
            return
        cid = str(payload.get("client_id") or "")
        msg = payload.get("message") if isinstance(payload.get("message"), dict) else {}
        bid = str(msg.get("batch_id") or "")
        tid = str(msg.get("task_id") or "")

        if bid and bid in self._active_batches:
            self._active_batches[bid]["last_activity_at"] = time.monotonic()

        if ev_type == "gpt_task_status":
            if bid and bid in self._closed_batch_ids:
                return
            raw_st = str(msg.get("status") or "running").strip().lower()
            st = "failed" if raw_st == "failed" else ("success" if raw_st in ("success", "done") else "running")
            err_or_prog = str(msg.get("error") or msg.get("progress_text") or ("执行失败" if st == "failed" else ""))
            if st == "failed":
                reason = str(msg.get("reason") or "task_failed").strip().lower() or "task_failed"
                batch_info = self._active_batches.get(bid, {})
                explicit_hard = bool(msg.get("hard_stop"))
                explicit_skip = bool(msg.get("skip_only"))
                is_not_logged = self._is_not_logged_in_event(reason, err_or_prog, msg)
                is_isolation_abort = (not is_not_logged) and (reason in self._ISOLATION_ABORT_REASONS)
                is_hard = (not is_not_logged) and (not is_isolation_abort) and self._is_hard_account_stop_failure(reason, err_or_prog, explicit_hard)
                is_skip_only = (not is_not_logged) and (not is_isolation_abort) and (not is_hard) and self._is_skip_only_task_failure(reason, err_or_prog, explicit_skip)
                max_consec = self._max_consecutive_fails_for_client(cid, batch_info)
                ak = self._account_fail_key(cid, batch_info)

                if is_isolation_abort:
                    if cid:
                        self._isolation_blocked_cids.add(cid)
                        if self._rolling_mode and self._wave_active:
                            self._rolling_retire_meta[cid] = (f"防串图隔离({reason})", True)
                    self._log(
                        f"🛡️ [{cid}] 任务 {tid} 触发防串图隔离({reason}): {err_or_prog}（已中止该标签页本批任务并安全退回待生成，不误伤账号冷却）"
                    )
                    self._requeue_or_fail_batch_tasks(
                        batch_info,
                        failed_tid=tid,
                        reason=reason,
                        err_msg=f"防串图隔离({reason})：{err_or_prog}",
                        force_requeue_if_eligible=True,
                    )
                    self.refresh_table()
                    return

                if is_not_logged:
                    if cid and self._rolling_mode and self._wave_active:
                        self._rolling_retire_meta[cid] = ("ChatGPT 未登录", False)
                    self._mark_client_not_logged_in(
                        cid,
                        str(msg.get("login_reason") or err_or_prog or "ChatGPT 页面未登录"),
                        batch_info=batch_info,
                    )
                    self._requeue_or_fail_batch_tasks(
                        batch_info,
                        failed_tid=tid,
                        reason="not_logged_in",
                        err_msg=err_or_prog,
                        force_requeue_if_eligible=True,
                    )
                    self._refresh_online_badge()
                    self.refresh_table()
                    return

                if is_hard:
                    if cid and self._rolling_mode and self._wave_active:
                        self._rolling_retire_meta[cid] = (f"账号冷却({reason})", False)
                    cd_h = msg.get("cooldown_hours")
                    cd_u = msg.get("cooldown_until")
                    rst_t = str(msg.get("reset_time") or "").strip()
                    cd_hint = f"冷却至 {rst_t}" if rst_t else "标记冷却"
                    self._mark_client_cooldown(
                        cid,
                        reason,
                        err_or_prog,
                        batch_info=batch_info,
                        cooldown_hours=cd_h,
                        cooldown_until=cd_u,
                        reset_time=rst_t,
                        platform=msg.get("platform"),
                    )
                    requeued_cnt, _ = self._requeue_or_fail_batch_tasks(
                        batch_info,
                        failed_tid=tid,
                        reason=reason,
                        err_msg=err_or_prog,
                        force_requeue_if_eligible=True,
                    )
                    self._log(
                        f"❌ [{cid}] 任务 {tid} 触发账号级停止({reason}): {err_or_prog}（该浏览器立即停用并{cd_hint}"
                        + (f"，已将 {requeued_cnt} 条任务退回改派下一个账号" if requeued_cnt > 0 else "")
                        + "）"
                    )
                    self._refresh_online_badge()
                    self.refresh_table()
                    return

                # 内容安全/青少年防护限制/提示词过长：仅跳过本条任务，不计入连败、不停止、不冷却该浏览器，让浏览器开新对话继续生成！
                if is_skip_only:
                    t = self.model.get_task(tid) if tid else None
                    t_name = (t.get("name") if t else "") or tid
                    skip_msg = err_or_prog if err_or_prog.startswith("已跳过") else f"已跳过(内容防护): {err_or_prog}"
                    if t:
                        self.model.update_task(
                            tid,
                            status="failed",
                            attempts=int(t.get("attempts") or 0) + 1,
                            message=skip_msg,
                        )
                    self._run_fail_count += 1
                    self._log(
                        f"⏭️ [{cid}] 任务「{t_name}」触发内容防护/拒画({reason}): {err_or_prog}"
                        f"（已跳过本条任务，不计入连败、不终止浏览器，将自动开启新对话继续生成后续任务）"
                    )
                    self._update_batch_progress_label()
                    self.refresh_table()
                    return

                consec = self._bump_account_consecutive_fails(ak, reported=msg.get("consecutive_fails"))
                if consec >= max_consec:
                    if cid and self._rolling_mode and self._wave_active:
                        self._rolling_retire_meta[cid] = (f"连续失败{consec}次冷却", False)
                    stop_msg = f"连续失败 {consec}/{max_consec} 次，已停用该浏览器并切换（最近：{err_or_prog}）"
                    self._log(f"🛑 [{cid}] {stop_msg}")
                    self._mark_client_cooldown(
                        cid,
                        "consecutive_failures",
                        stop_msg,
                        batch_info=batch_info,
                    )
                    self._requeue_or_fail_batch_tasks(
                        batch_info,
                        failed_tid=tid,
                        reason=reason,
                        err_msg=err_or_prog,
                    )
                    self._refresh_online_badge()
                    self.refresh_table()
                    return

                # 非额度/登录类单任务失败，且未达到连败上限：仅处理本条任务，不冷却、不停止该浏览器！
                t = self.model.get_task(tid) if tid else None
                t_name = (t.get("name") if t else "") or tid
                if t and self._wave_active and int(t.get("attempts") or 0) < 3:
                    self.model.update_task(
                        tid,
                        status="pending",
                        assigned_client="",
                        attempts=int(t.get("attempts") or 0) + 1,
                        message=f"执行失败({reason})，已自动退回重试：{err_or_prog}",
                    )
                    self._log(
                        f"⚠️ [{cid}] 任务「{t_name}」失败({reason}): {err_or_prog}"
                        f"（连续失败 {consec}/{max_consec}，任务已退回重试，浏览器继续执行其他任务）"
                    )
                else:
                    if t:
                        self.model.update_task(
                            tid,
                            status="failed",
                            attempts=int(t.get("attempts") or 0) + 1,
                            message=err_or_prog,
                        )
                    self._run_fail_count += 1
                    self._log(
                        f"⚠️ [{cid}] 任务「{t_name}」标注为失败({reason}): {err_or_prog}"
                        f"（连续失败 {consec}/{max_consec}，浏览器不停止，继续执行后续任务）"
                    )
                self._update_batch_progress_label()
                self.refresh_table()
                return
            is_transient_running = (st == "running")
            if is_transient_running:
                # 防止已结束/已停止/看门狗回收批次的迟到进度事件把 pending/success 任务重新写回僵尸 running！
                if not self._is_running:
                    return
                if bid:
                    binfo_cur = self._active_batches.get(bid)
                    if not binfo_cur:
                        return
                    b_tids = list(binfo_cur.get("task_ids") or [])
                    if b_tids and tid and tid not in b_tids:
                        return
                cur_t = self.model.get_task(tid) if tid else None
                if cur_t and cur_t.get("status") == "success":
                    return
            self.model.update_task(
                tid,
                status=st,
                assigned_client=cid,
                message=err_or_prog,
                persist=not is_transient_running,
            )
            if is_transient_running:
                self._update_single_task_row_inplace(tid)
            else:
                self.refresh_table()
            return

        if ev_type == "gpt_task_result":
            req_id = str(msg.get("request_id") or "").strip()
            imgs = msg.get("images") or []
            raw_b64_list = [
                (im.get("data_url") if isinstance(im, dict) else str(im or ""))
                for im in imgs
            ]
            # 0) 幂等重传去重：若同一 (batch_id, task_id) 刚落盘但 ACK 丢包触发客户端重传，直接回 ACK 不重复落盘 _2.png
            bt_key = (bid, tid)
            if bid and tid and bt_key in self._saved_batch_task_keys:
                prev_paths = self._saved_batch_task_keys.get(bt_key) or []
                self._send_gpt_result_ack(cid, req_id, ok=True, saved_paths=prev_paths)
                return

            # 1) 防串图：严禁接收手动停止/串图隔离/已完结批次的迟到结果
            if bid and bid in self._closed_batch_ids:
                self._log(f"🛡️ [{cid}] 已拦截过期/已中止批次 {bid} 的迟到生图结果 (task={tid})，防止覆盖占位")
                self._send_gpt_result_ack(
                    cid,
                    req_id,
                    ok=False,
                    reason="closed_batch",
                    error=f"批次 {bid} 已中止或已完结，已拒收迟到结果",
                    retryable=False,
                )
                return

            # 1.5) 迟到抢救通道：若批次仅因短暂离线/看门狗超时被收回，且该任务仍未成功落盘，则抢救保存（依然严格走项目/阶段/占位与 SHA-256 防串图校验！）
            is_watchdog_rescue = bool(bid and bid in self._watchdog_expired_batch_ids)
            if is_watchdog_rescue:
                cur_t = self.model.get_task_by_id(tid)
                if cur_t and cur_t.get("status") == "success":
                    self._log(f"ℹ️ [{cid}] 超时批次 {bid} 的迟到结果 (task={tid}) 已有成功成图，跳过覆盖")
                    self._send_gpt_result_ack(
                        cid,
                        req_id,
                        ok=False,
                        reason="already_completed",
                        error="目标任务已由其他浏览器完成保存，跳过重复写入",
                        retryable=False,
                    )
                    return

            batch_info = self._active_batches.get(bid, {})
            # 2) 防串图：活跃批次存在时，强制核验 client_id 与 task_id 必须归属该批次
            if bid and batch_info:
                b_cid = str(batch_info.get("client_id") or "")
                b_tids = list(batch_info.get("task_ids") or [])
                if (b_cid and cid and b_cid != cid) or (b_tids and tid not in b_tids):
                    self._log(
                        f"🛡️ [{cid}] 防串图拦截：收到不属于批次 {bid} (归属={b_cid}) 或不在队列内的任务结果 (task={tid})，已拒收"
                    )
                    self._send_gpt_result_ack(
                        cid,
                        req_id,
                        ok=False,
                        reason="batch_mismatch",
                        error=f"任务归属校验未通过 (batch={bid}, task={tid})",
                        retryable=False,
                    )
                    return
            try:
                saved_paths = self.model.save_generated_images(
                    tid,
                    raw_b64_list,
                    chat_url=str(msg.get("chat_url") or ""),
                    client_id=cid,
                    expected_project_name=str(msg.get("project_name") or ""),
                    expected_stage=str(msg.get("stage") or ""),
                    expected_slot_label=str(msg.get("slot_label") or ""),
                )
                if bid and tid:
                    self._saved_batch_task_keys[bt_key] = list(saved_paths)
                    if len(self._saved_batch_task_keys) > 400:
                        for old_k in list(self._saved_batch_task_keys.keys())[:-250]:
                            self._saved_batch_task_keys.pop(old_k, None)
                self._send_gpt_result_ack(
                    cid,
                    req_id,
                    ok=True,
                    saved_paths=saved_paths,
                    rescued=is_watchdog_rescue,
                )
                self._run_done_count += 1
                cinfo = self.plugin_server.get_client(cid) if (self.plugin_server and hasattr(self.plugin_server, "get_client")) else None
                cinfo = cinfo if isinstance(cinfo, dict) else {}
                res_plat = str(msg.get("platform") or batch_info.get("platform") or cinfo.get("platform") or self._effective_phase_platform() or "chatgpt").strip().lower()
                is_flow_res = (res_plat == "flow")
                iid = str(cinfo.get("instance_id") or batch_info.get("account_key") or "").strip()
                email = str(cinfo.get("email") or batch_info.get("email") or "").strip()
                pid = str(batch_info.get("profile_id") or self._resolve_client_profile_id(cinfo) or "").strip()
                self._reset_account_consecutive_fails(self._account_fail_key(cid, batch_info, cinfo))
                new_cnt = 0
                if not is_flow_res:
                    keys = [k for k in (iid, email, cid) if k]
                    if pid:
                        keys.append(f"profile:{pid}")
                    new_cnt = self.model.record_account_success(
                        keys,
                        email=email,
                        client_id=cid,
                        instance_id=iid,
                        profile_id=pid,
                    )
                    bm_model, bm_tab = self._get_bm_model_and_tab()
                    if bm_model and callable(getattr(bm_model, "record_gpt_used_today", None)):
                        try:
                            gpt_cap = max(1, int(self.spin_max_per_acc.value() or 3))
                            sync_obj = {"id": pid, "instance_id": iid, "email": email, "client_id": cid}
                            bm_model.record_gpt_used_today(sync_obj, used_count=new_cnt, limit=gpt_cap)
                            if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                                bm_tab.schedule_refresh()
                        except Exception:
                            pass
                t = self.model.get_task_by_id(tid) or {}
                webp_conv = int(t.get("last_webp_converted_count") or 0)
                conv_note = f"，已自动将 {webp_conv} 张 WEBP 转为 PNG" if webp_conv > 0 else ""
                rescue_prefix = "🛟 抢救迟到成图 · " if is_watchdog_rescue else ""
                plat_note = "（Flow 生图）" if is_flow_res else f"（今日第 {new_cnt} 个）"
                self._log(
                    f"✅ [{cid}] {rescue_prefix}[{t.get('project_name') or DEFAULT_PROJECT_NAME}/{normalize_gpt_stage(t.get('stage'))}] "
                    f"「{t.get('name') or tid}」完成，保存 {len(saved_paths)} 张图片{conv_note}{plat_note}"
                )
            except CrossTaskImageCollisionError as dup_exc:
                # 3) 防串图最后闸门：收到与另一条任务 SHA-256 完全相同的图片 -> 绝不落盘、立即叫停该污染标签页并退回任务！
                self._send_gpt_result_ack(
                    cid,
                    req_id,
                    ok=False,
                    reason="cross_task_duplicate_image",
                    error=str(dup_exc),
                    retryable=False,
                )
                self._log(f"🛡️ [{cid}] {dup_exc}（已拦截落盘、叫停该浏览器当前批次并退回待生成）")
                if self.plugin_server and cid:
                    try:
                        self.plugin_server.send_rpc_action(cid, "stop_gpt_tasks", {"batch_id": bid})
                    except Exception:
                        pass
                if bid and bid in self._active_batches:
                    popped_dup = self._active_batches.pop(bid, None)
                    self._record_closed_batch_id(bid)
                else:
                    popped_dup = batch_info
                if popped_dup:
                    self._requeue_or_fail_batch_tasks(
                        popped_dup,
                        failed_tid=tid,
                        reason="cross_task_duplicate_image",
                        err_msg=str(dup_exc),
                        force_requeue_if_eligible=True,
                    )
                else:
                    self.model.update_task(
                        tid,
                        status="pending" if self._wave_active else "failed",
                        assigned_client="",
                        message=str(dup_exc),
                    )
                if cid:
                    self._isolation_blocked_cids.add(cid)
                    if self._rolling_mode and self._wave_active:
                        self._retire_rolling_client(cid, reason="防串图拦截回收", requeue_profile=True)
                self._update_batch_progress_label()
                self.refresh_all()
                self._check_batch_complete_or_advance()
                return
            except Exception as exc:
                self._send_gpt_result_ack(
                    cid,
                    req_id,
                    ok=False,
                    reason="save_failed",
                    error=f"保存图片失败: {exc}",
                    retryable=False,
                )
                self._run_fail_count += 1
                self.model.update_task(tid, status="failed", message=f"保存图片失败: {exc}")
                ak = self._account_fail_key(cid, batch_info)
                consec = self._bump_account_consecutive_fails(ak)
                max_consec = self._max_consecutive_fails_for_client(cid, batch_info)
                self._log(f"❌ [{cid}] 任务 {tid} 保存图片失败: {exc}（连续失败 {consec}/{max_consec}）")
                if consec >= max_consec:
                    self._mark_client_cooldown(cid, "save_failed", f"保存图片连续失败 {consec} 次: {exc}", batch_info=batch_info)
            self.refresh_all()
            return

        if ev_type == "gpt_account_anomaly":
            batch_info = self._active_batches.get(bid, {})
            acc_key = str(msg.get("instance_id") or batch_info.get("account_key") or cid)
            reason = str(msg.get("reason") or "anomaly").strip().lower() or "anomaly"
            err_msg = str(msg.get("message") or "账号触发异常")
            email = str(msg.get("email") or batch_info.get("email") or "")
            explicit_hard = bool(msg.get("hard_stop"))
            ak = self._account_fail_key(cid, batch_info, {"instance_id": acc_key, "email": email})
            max_consec = self._max_consecutive_fails_for_client(cid, batch_info, {"instance_id": acc_key, "email": email})
            cur_consec = int(self._account_consecutive_fails.get(ak, 0))
            try:
                rep_consec = int(msg.get("consecutive_fails") or 0)
            except (TypeError, ValueError):
                rep_consec = 0
            eff_consec = max(cur_consec, rep_consec)
            is_not_logged = self._is_not_logged_in_event(reason, err_msg, msg)
            is_isolation_abort = (not is_not_logged) and (reason in self._ISOLATION_ABORT_REASONS)
            is_hard = (not is_not_logged) and (not is_isolation_abort) and self._is_hard_account_stop_failure(reason, err_msg, explicit_hard)
            is_skip_only = (not is_not_logged) and (not is_isolation_abort) and (not is_hard) and self._is_skip_only_task_failure(reason, err_msg, bool(msg.get("skip_only")))

            if is_not_logged:
                if cid and self._rolling_mode and self._wave_active:
                    self._rolling_retire_meta[cid] = ("ChatGPT 未登录", False)
                self._mark_client_not_logged_in(
                    cid,
                    str(msg.get("login_reason") or err_msg or "ChatGPT 页面未登录"),
                    batch_info=batch_info,
                    extra_iid=acc_key,
                    extra_email=email,
                )
                self._requeue_or_fail_batch_tasks(
                    batch_info,
                    failed_tid=tid,
                    reason="not_logged_in",
                    err_msg=err_msg or "浏览器未登录 ChatGPT，留待其他账号生成",
                    force_requeue_if_eligible=True,
                )
            elif is_isolation_abort:
                if cid:
                    self._isolation_blocked_cids.add(cid)
                    if self._rolling_mode and self._wave_active:
                        self._rolling_retire_meta[cid] = (f"防串图隔离({reason})", True)
                self._requeue_or_fail_batch_tasks(
                    batch_info,
                    failed_tid=tid,
                    reason=reason,
                    err_msg=f"防串图隔离({reason})：{err_msg}",
                    force_requeue_if_eligible=True,
                )
                self._log(
                    f"🛡️ [{cid}] 收到防串图隔离中止({reason})，已回收未完成占位退回待生成（不误伤账号 18h 冷却）"
                )
            elif is_skip_only:
                self._requeue_or_fail_batch_tasks(
                    batch_info,
                    failed_tid=tid,
                    reason=reason,
                    err_msg=f"已跳过(内容防护): {err_msg}",
                )
                self._log(
                    f"⏭️ [{cid}] 收到内容防护拒画提醒({reason})，已跳过该任务且不冷却、不停止浏览器"
                )
            elif is_hard or eff_consec >= max_consec:
                if cid and self._rolling_mode and self._wave_active:
                    self._rolling_retire_meta[cid] = (f"账号冷却({reason})", False)
                cd_h = msg.get("cooldown_hours")
                cd_u = msg.get("cooldown_until")
                rst_t = str(msg.get("reset_time") or "").strip()
                self._mark_client_cooldown(
                    cid,
                    reason,
                    err_msg,
                    batch_info=batch_info,
                    extra_iid=acc_key,
                    extra_email=email,
                    cooldown_hours=cd_h,
                    cooldown_until=cd_u,
                    reset_time=rst_t,
                    platform=msg.get("platform"),
                )
                self._requeue_or_fail_batch_tasks(
                    batch_info,
                    failed_tid=tid,
                    reason=reason,
                    err_msg=err_msg or f"浏览器触发配额/异常冷却({reason})，留待重试",
                    force_requeue_if_eligible=True,
                )
            else:
                # 兼容旧版插件发来的非额度异常事件：未达连败上限时绝不误冷却浏览器
                self._requeue_or_fail_batch_tasks(
                    batch_info,
                    failed_tid=tid,
                    reason=reason,
                    err_msg=err_msg,
                )
                self._log(
                    f"⚠️ [{cid}] 收到单次非额度异常({reason})，当前连续失败 {eff_consec}/{max_consec}，保留该浏览器继续调度"
                )
            self._refresh_online_badge()
            self.refresh_all()
            return

        if ev_type == "gpt_batch_finished":
            popped_infos: list[dict] = []
            if bid in self._active_batches:
                pi = self._active_batches.pop(bid, None)
                if isinstance(pi, dict):
                    popped_infos.append(pi)
                self._record_closed_batch_id(bid)
            else:
                for k in [k for k, v in list(self._active_batches.items()) if v.get("client_id") == cid]:
                    pi = self._active_batches.pop(k, None)
                    if isinstance(pi, dict):
                        popped_infos.append(pi)
                    self._record_closed_batch_id(k)
            rem_updates: list[tuple[str, dict]] = []
            for popped_info in popped_infos:
                # 兜底：若批次结束时仍有队列任务滞留 running 状态，退回 pending 防止卡死
                for rem_tid in popped_info.get("task_ids") or []:
                    rt = self.model.get_task(rem_tid)
                    if rt and rt.get("status") == "running":
                        rem_updates.append((
                            rem_tid,
                            {
                                "status": "pending",
                                "assigned_client": "",
                                "assigned_email": "",
                                "message": "批次结束时任务未完成，已自动退回待生成",
                            },
                        ))
            if rem_updates:
                self.model.update_tasks_batch(rem_updates, persist=True)
            self._log(
                f"🏁 [{cid}] 批次结束：成功 {msg.get('done_count', 0)}，失败 {msg.get('fail_count', 0)}"
                + ("（异常中止）" if msg.get("halted_by_anomaly") else "")
            )
            self.refresh_all()
            self._update_batch_progress_label()

            # 单窗动态并发模式：每个浏览器完全独立结算——
            # 若该单窗触发异常/防串图隔离/已达今日上限/已无待生成任务 -> 立即单独关闭该 1 个浏览器并秒补下一个分身顶上！
            # 若该单窗依然健康且还有剩余额度（如 Pro 号或单条内容拒画后未满 3 次）且有待生成任务 -> 立即为它续派，不中断其他浏览器！
            if self._rolling_mode and self._wave_active and not self._run_stop_requested:
                retire_meta = self._rolling_retire_meta.pop(cid, None)
                if retire_meta is not None:
                    why, rq_prof = retire_meta
                    self._retire_rolling_client(cid, reason=why, requeue_profile=rq_prof)
                elif bool(msg.get("halted_by_anomaly")):
                    anom_obj = msg.get("anomaly") if isinstance(msg.get("anomaly"), dict) else {}
                    anom_reason = str(anom_obj.get("reason") or "anomaly").strip().lower()
                    is_iso = anom_reason in self._ISOLATION_ABORT_REASONS or cid in self._isolation_blocked_cids
                    if is_iso and cid:
                        self._isolation_blocked_cids.add(cid)
                    self._retire_rolling_client(
                        cid,
                        reason=f"防串图隔离({anom_reason})" if is_iso else f"异常中止({anom_reason})",
                        requeue_profile=is_iso,
                    )
                else:
                    cinfo_now = (
                        self.plugin_server.get_client(cid)
                        if (self.plugin_server and hasattr(self.plugin_server, "get_client") and cid)
                        else None
                    )
                    max_per_acc = max(1, int(self.spin_max_per_acc.value() or 3))
                    has_pending = bool(self._pending_tasks_for_scope(self._run_scope))
                    can_continue = False
                    retire_reason = "本窗任务完成"
                    if isinstance(cinfo_now, dict) and cid not in self._isolation_blocked_cids and cid not in self._rolling_retired_cids:
                        eff_plat = self._effective_phase_platform()
                        is_flow_p = (eff_plat == "flow")
                        if (not is_flow_p) and self._is_client_not_logged_in(cinfo_now):
                            retire_reason = "ChatGPT 未登录"
                        elif self.model.get_today_anomaly(self._client_lookup_dict(cinfo_now), platform=eff_plat) is not None:
                            retire_reason = "已进入冷却"
                        else:
                            rem_cap = self._remaining_today_quota_for_client(cinfo_now, max_per_acc, platform=eff_plat)
                            if not has_pending:
                                retire_reason = "已无待生成任务"
                            elif rem_cap <= 0:
                                retire_reason = f"已完成今日上限({max_per_acc}次)"
                            else:
                                can_continue = True
                    else:
                        retire_reason = "浏览器已离线或隔离"

                    if can_continue:
                        self._rolling_dispatchable_cids.add(cid)
                        self._trigger_rolling_dispatch()
                    else:
                        self._retire_rolling_client(cid, reason=retire_reason, requeue_profile=False)
                self._check_batch_complete_or_advance()
                return

            # 立即补位调度（传统分批 / 全局多开模式）：
            should_fill_idle = (
                self._is_running
                and not self._run_stop_requested
                and not self._prep_in_flight
                and bool(self._active_batches)
                and (
                    bool(msg.get("halted_by_anomaly"))
                    or (
                        self._wave_active
                        and (int(msg.get("done_count") or 0) > 0 or int(msg.get("skipped_count") or 0) > 0)
                    )
                )
            )
            if should_fill_idle:
                self._dispatch_next_gpt_batch()
            self._check_batch_complete_or_advance()

    # ── 单窗动态并发 / 分批自动启停 (WaveScheduler) ───────────
    def _ensure_wave_scheduler(self):
        if self._wave_scheduler is not None:
            return self._wave_scheduler
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        bm_model = (getattr(self.mw, "browser_manager_model", None) if self.mw else None) or (
            getattr(bm_tab, "model", None) if bm_tab else None
        )
        if not bm_model:
            return None
        from services.browser_launcher import BrowserWaveScheduler
        sched = BrowserWaveScheduler(bm_model, self.plugin_server, owner_label="🎨 GPT生图", parent=self)
        sched.log_signal.connect(self._log)
        sched.status_changed.connect(lambda txt: txt and self._log(txt))
        sched.wave_ready.connect(self._on_wave_ready)
        sched.client_ready.connect(self._on_rolling_client_ready)
        sched.all_finished.connect(self._on_wave_all_finished)
        self._wave_scheduler = sched
        return sched

    def _collect_eligible_wave_profiles(
        self,
        group_name: str,
        only_checked: bool,
        *,
        max_per_acc: int | None = None,
        platform: str = "chatgpt",
    ) -> tuple[list[dict], int, int, int, int]:
        """
        汇总当前分批池内所有可用分身：
        - Flow 生图模式：仅跳过 Flow 生图冷却分身（0 点数即可生图，不受 Flow 视频积分与 GPT 冷却影响）；
        - GPT 实时反馈模式（默认）：不按固定 3 次跳过，纳入全部未登录/未冷却分身，持续出图直至页面反馈额度不足；
        - GPT 固定限额模式：Pro 无限最优先，其次已检测仍有余量与未检测分身。
        返回: (ordered_profiles, skipped_cooldown, skipped_quota, pro_count, normal_total_remaining_quota)
        """
        bm_model, bm_tab = self._get_bm_model_and_tab()
        if not bm_tab:
            return [], 0, 0, 0, 0
        plat = str(platform or "chatgpt").strip().lower()
        profiles = bm_tab.get_profiles_for_wave(group_name=group_name, only_checked=only_checked)
        if plat == "flow":
            clean_profiles: list[dict] = []
            skipped_anom = 0
            for p in profiles:
                ok, _why = self._is_profile_eligible_today(p, platform="flow")
                if ok:
                    clean_profiles.append(p)
                else:
                    skipped_anom += 1
            self._last_wave_skipped_not_logged_in = 0
            return clean_profiles, skipped_anom, 0, 0, 0

        free_cap = max(1, min(20, int(max_per_acc if max_per_acc is not None else (self.spin_max_per_acc.value() or 3))))
        is_feedback = self._is_feedback_quota_mode()
        paid_groups = self._paid_gpt_groups()
        clean_profiles = []
        skipped_anom = 0
        skipped_quota = 0
        skipped_not_logged = 0
        for p in profiles:
            ok, why = self._is_profile_eligible_today(p, free_cap, platform="chatgpt")
            if not ok:
                if why == "not_logged_in":
                    skipped_not_logged += 1
                elif why == "cooldown":
                    skipped_anom += 1
                else:
                    skipped_quota += 1
            else:
                clean_profiles.append(p)
        self._last_wave_skipped_not_logged_in = skipped_not_logged
        if clean_profiles and bm_model and callable(getattr(bm_model, "filter_and_order_gpt_profiles_for_wave", None)):
            try:
                clean_profiles, extra_skipped = bm_model.filter_and_order_gpt_profiles_for_wave(
                    clean_profiles,
                    max_per_account=(0 if is_feedback else free_cap),
                    paid_gpt_groups=paid_groups,
                )
                skipped_quota += len(extra_skipped)
            except Exception:
                pass

        pro_cnt = 0
        normal_rem_quota = 0
        for p in clean_profiles:
            if self._is_profile_paid_gpt(p):
                pro_cnt += 1
            elif not is_feedback:
                used = self.model.get_account_today_count(self._profile_lookup_dict(p))
                if bm_model and callable(getattr(bm_model, "get_today_gpt_quota", None)):
                    try:
                        gq = bm_model.get_today_gpt_quota(p, default_limit=free_cap, paid_gpt_groups=paid_groups)
                        if gq.get("state") in ("available", "exhausted"):
                            used = max(used, int(gq.get("used") or 0))
                    except Exception:
                        pass
                normal_rem_quota += max(0, free_cap - used)
        return clean_profiles, skipped_anom, skipped_quota, pro_cnt, normal_rem_quota

    def _start_wave_pass(self, clean_profiles: list[dict], *, pass_label: str = "", platform: str | None = None) -> bool:
        if self._wave_user_stopped:
            self._wave_active = False
            self._rolling_mode = False
            self._sync_run_controls_state()
            return False
        bm_model, bm_tab = self._get_bm_model_and_tab()
        sched = self._ensure_wave_scheduler()
        if not sched or not bm_tab or not clean_profiles:
            return False
        if self.plugin_server and not self.plugin_server.is_running():
            self.plugin_server.start()
        eff_plat = "flow" if str(platform or self._active_run_platform or "chatgpt").strip().lower() == "flow" else "chatgpt"
        self._active_run_platform = eff_plat
        cfg = dict(self._wave_cfg or {})
        chosen_scope = self._wave_scope or self._current_run_scope()
        free_cap = max(1, min(20, int(self.spin_max_per_acc.value() or 3)))
        raw_stagger = bm_tab.model.defaults.get("launch_stagger_sec", 1.8)
        stagger = float(1.8 if raw_stagger is None else raw_stagger)
        use_rolling = callable(getattr(sched, "complete_single_client", None))
        self._wave_ready_cids = set()
        self._wave_active = True
        self._rolling_mode = bool(use_rolling)
        self._rolling_ready_waiting.clear()
        self._rolling_dispatchable_cids.clear()
        self._rolling_retired_cids.clear()
        self._rolling_retire_meta.clear()
        self._isolation_blocked_cids.clear()

        if use_rolling:
            self._save_ui_settings()
            self._is_running = True
            self._prep_in_flight = False
            self._run_stop_requested = False
            self._run_only_task_ids = None
            self._run_restrict_cids = set()
            self._run_scope = chosen_scope
            self._run_account_counts = {}
            self._run_account_last_seq = {}
            self._account_consecutive_fails = {}
            self._run_seq_counter = 0
            self._run_rr_cursor = 0
            self._run_batch_idx = 0
            self._run_done_count = 0
            self._run_fail_count = 0
            self._active_batches.clear()
            self._stagger_queue.clear()
            self._stagger_timer.stop()
            self._batch_watchdog_timer.start()

        self._sync_run_controls_state()
        if pass_label:
            self._log(pass_label)

        owner_lbl = "🌊 全自动生图(Flow)" if eff_plat == "flow" else "🎨 全自动生图(GPT)"
        start_kwargs = dict(
            wave_size=int(cfg.get("wave_size") or 6),
            platform=eff_plat,
            stagger_sec=stagger,
            connect_timeout_sec=int(cfg.get("connect_timeout_sec") or 90),
            auto_close_wave=bool(cfg.get("auto_close_wave", True)),
            max_browsers_fn=lambda sc=chosen_scope: len(self._pending_tasks_for_scope(sc)),
            profile_filter_fn=lambda p, m=free_cap, pl=eff_plat: self._is_profile_eligible_today(p, m, platform=pl)[0],
            owner_label=owner_lbl,
        )
        if use_rolling:
            start_kwargs["rolling_pool"] = True
        started = sched.start(clean_profiles, **start_kwargs)
        if not started:
            self._wave_active = False
            self._rolling_mode = False
            if use_rolling:
                self._is_running = False
                self._batch_watchdog_timer.stop()
            self._sync_run_controls_state()
        return bool(started)

    def on_gpt_wave_start(self):
        if self._wave_active or self._is_running:
            QMessageBox.information(self, "提示", "全自动生图或分批启停正在运行中，请先等待或停止。")
            return
        bm_tab = getattr(self.mw, "browser_manager_tab", None) if self.mw else None
        if not bm_tab:
            QMessageBox.warning(self, "提示", "尚未初始化「🌐 浏览器管理」模块。")
            return
        init_scope = self._current_run_scope()
        if self._recover_stale_running_tasks(
            message="检测到残留「生成中」状态（已无活跃批次），已自动恢复为待生成",
            force_all=True,
        ) > 0:
            self.refresh_all()
        init_pending = self._pending_tasks_for_scope(init_scope)

        from views.browser_manager_tab import WaveRunConfigDialog
        eng = self._current_image_engine()
        groups, counts, checked_cnt, total_cnt = self._gpt_browser_group_stats()
        wave_grp_saved = (
            self._flow_wave_group
            if eng == "flow"
            else str(
                self.model.settings.get("wave_browser_group")
                or self.model.settings.get("browser_group")
                or self._gpt_wave_group
                or "__ALL__"
            )
        )
        default_only_checked = (wave_grp_saved == "__CHECKED__") and checked_cnt > 0
        default_grp = "__ALL__" if wave_grp_saved in ("__ALL__", "__CHECKED__", "") else wave_grp_saved
        saved_wave_size = max(1, min(50, int(self.model.settings.get("wave_size", 6) or 6)))
        saved_timeout = max(10, min(300, int(self.model.settings.get("wave_connect_timeout_sec", 90) or 90)))
        saved_auto_close = bool(self.model.settings.get("auto_close_wave", True))
        saved_max_consec = self._current_max_consecutive_fails()
        saved_retry_rounds = self._current_auto_retry_rounds()
        free_cap = max(1, min(20, int(self.spin_max_per_acc.value() or 3)))
        paid_grps = self._paid_gpt_groups()
        pro_cf = self._current_pro_max_consecutive_fails()
        if eng == "flow":
            flow_m = FLOW_IMAGE_MODEL_LABELS.get(str(self.model.settings.get("flow_image_model") or "nano_banana_3"), "Nano Banana 3")
            plat_label = "全自动生图 (Flow)"
            extra_hint = f"🌊 Flow 图片模式（{flow_m} · 0 点数生图）：按任务尺寸自动切换比例并拉取高清原图。"
        elif eng == "gpt_then_flow":
            plat_label = "全自动生图 (先GPT后Flow)"
            extra_hint = (
                f"🎨→🌊 双引擎：先调度 GPT 分组（实时反馈检测额度，触达上限记录解锁时间或冷却 24h），"
                f"GPT 跑完后自动接力调度 Flow 分组「{self._flow_wave_group}」完成剩余任务！"
            )
        else:
            plat_label = "全自动生图 (GPT)"
            if self._is_feedback_quota_mode():
                extra_hint = "🎨 实时反馈检测额度：不死记固定次数，持续出图直至页面反馈额度不足，自动记录解锁时间（无具体时间冷却 24h）。"
            else:
                pro_hint = f"👑 付费 Pro 分组 [{', '.join(paid_grps)}] 无每日上限（连败 {pro_cf} 次冷却）" if paid_grps else "👑 尚未指定付费 Pro 分组"
                extra_hint = f"普通账号：固定每日 {free_cap} 次；{pro_hint}"

        dlg = WaveRunConfigDialog(
            groups=groups,
            checked_count=checked_cnt,
            total_count=total_cnt,
            platform_label=plat_label,
            default_group=default_grp,
            default_only_checked=default_only_checked,
            default_wave_size=saved_wave_size,
            default_timeout=saved_timeout,
            default_auto_close=saved_auto_close,
            scope_options=list(self._RUN_SCOPE_OPTIONS),
            default_scope=init_scope,
            show_max_consecutive_fails=True,
            default_max_consecutive_fails=saved_max_consec,
            show_auto_retry_rounds=True,
            default_auto_retry_rounds=saved_retry_rounds,
            extra_hint=extra_hint,
            group_counts=counts,
            pending_tasks_count=len(init_pending),
            rolling_mode=True,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        cfg = dlg.values()
        wave_grp_choice = "__CHECKED__" if cfg["only_checked"] else (cfg["group_name"] or "__ALL__")
        chosen_scope = str(cfg.get("scope") or init_scope or "global_all")
        cfg_max_consec = max(1, min(20, int(cfg.get("max_consecutive_fails", saved_max_consec) or 3)))
        raw_rr = cfg.get("auto_retry_rounds", saved_retry_rounds)
        cfg_retry_rounds = max(0, min(10, int(saved_retry_rounds if raw_rr is None else raw_rr)))
        upd_kwargs = dict(
            wave_size=cfg["wave_size"],
            wave_connect_timeout_sec=cfg["connect_timeout_sec"],
            auto_close_wave=cfg["auto_close_wave"],
            run_scope=chosen_scope,
            max_consecutive_fails=cfg_max_consec,
            auto_retry_rounds=cfg_retry_rounds,
        )
        if eng == "flow":
            upd_kwargs["flow_browser_group"] = wave_grp_choice
            self._flow_wave_group = wave_grp_choice
        else:
            upd_kwargs["wave_browser_group"] = wave_grp_choice
            upd_kwargs["browser_group"] = wave_grp_choice
            self._gpt_wave_group = wave_grp_choice
        self.model.update_settings(**upd_kwargs)
        self.refresh_gpt_browser_group_combo()
        self.combo_run_scope.blockSignals(True)
        sc_idx = self.combo_run_scope.findData(chosen_scope)
        if sc_idx >= 0:
            self.combo_run_scope.setCurrentIndex(sc_idx)
        self.combo_run_scope.blockSignals(False)
        self.spin_max_consec_fails.blockSignals(True)
        self.spin_max_consec_fails.setValue(cfg_max_consec)
        self.spin_max_consec_fails.blockSignals(False)
        self._update_run_params_summary()

        if cfg.get("save_only"):
            self._log(
                f"💾 已保存 {plat_label} 单窗并发参数（分组={wave_grp_choice} · 最大同时在线 {cfg['wave_size']} 个 · "
                f"超时 {cfg['connect_timeout_sec']}s · 连败停号 {cfg_max_consec} 次 · 失败自动重试 {cfg_retry_rounds} 遍）"
            )
            return

        pending = self._pending_tasks_for_scope(chosen_scope)
        empty_slots = self._empty_prompt_tasks_for_scope(chosen_scope)
        if not pending:
            if empty_slots:
                QMessageBox.information(
                    self,
                    "空位尚待填写描述词",
                    f"所选范围内有 {len(empty_slots)} 个「➕ 预留空位」尚未填写描述词，请先双击填词或点「🤖 AI返修」补齐后再分批生图。",
                )
            else:
                QMessageBox.information(self, "提示", "所选范围内没有「待生成」的生图任务。")
            return
        if empty_slots:
            self._log(f"⏭️ 已自动跳过 {len(empty_slots)} 个尚待填词的空位，其余 {len(pending)} 个已就绪占位正常分批派单")

        start_plat = "flow" if eng == "flow" else "chatgpt"
        clean_profiles, skipped_anom, skipped_quota, pro_cnt, normal_rem_quota = self._collect_eligible_wave_profiles(
            cfg["group_name"],
            cfg["only_checked"],
            max_per_acc=free_cap,
            platform=start_plat,
        )
        skip_parts = []
        skipped_nl = int(getattr(self, "_last_wave_skipped_not_logged_in", 0) or 0)
        if skipped_nl:
            skip_parts.append(f"{skipped_nl} 个未登录 ChatGPT 分身")
        if skipped_anom:
            skip_parts.append(f"{skipped_anom} 个配额/异常冷却分身")
        if skipped_quota:
            skip_parts.append(f"{skipped_quota} 个今日已生成满 {free_cap} 个的普通账号")
        if skip_parts:
            self._log("⏭️ 已跳过 " + "、".join(skip_parts))

        self._dual_phase = "flow" if start_plat == "flow" else "gpt"
        self._dual_flow_started = (start_plat == "flow")

        if not clean_profiles and eng == "gpt_then_flow":
            flow_grp = self._flow_wave_group
            flow_only_chk = (flow_grp == "__CHECKED__")
            flow_profs, f_anom, _fq, _fp, _fn = self._collect_eligible_wave_profiles(
                "__ALL__" if flow_only_chk else flow_grp,
                flow_only_chk,
                platform="flow",
            )
            if flow_profs:
                start_plat = "flow"
                self._dual_phase = "flow"
                self._dual_flow_started = True
                clean_profiles = flow_profs
                self._log(f"ℹ️ GPT 分组暂无可用分身，双引擎模式直接切入 Flow 分组「{flow_grp}」（{len(flow_profs)} 个分身）！")

        if not clean_profiles:
            QMessageBox.information(
                self,
                "提示",
                "所选分身池为空（或均处于未登录 / 冷却状态，可在「🌐 浏览器管理」登录后自动恢复、右键解除或点「🧹 清异常」）。",
            )
            return

        self._wave_cfg = cfg
        self._wave_scope = chosen_scope
        self._wave_retry_round = 0
        self._wave_max_retry_rounds = cfg_retry_rounds
        self._wave_user_stopped = False
        self._wave_pending_followup_passes = 0

        if start_plat == "flow":
            pass_lbl = (
                f"🌊 [Flow 生图] 单窗动态并发调度：可用分身 {len(clean_profiles)} 个（0 点数图片模式），"
                f"最大同时在线 {cfg['wave_size']} 个，待生成 {len(pending)} 条，失败自动重试 {cfg_retry_rounds} 遍"
            )
        else:
            norm_cnt = len(clean_profiles) - pro_cnt
            if self._is_feedback_quota_mode():
                cap_desc = f"实时反馈检测 {len(clean_profiles)} 个" + (f"（含 👑Pro {pro_cnt} 个）" if pro_cnt > 0 else "")
            else:
                cap_desc = f"👑Pro无限 {pro_cnt} 个 + 普通 {norm_cnt} 个(约 {normal_rem_quota} 额度)" if pro_cnt > 0 else f"普通 {norm_cnt} 个(最大约 {normal_rem_quota} 额度)"
            pass_lbl = (
                f"📊 [GPT 生图] 单窗动态并发调度：可用分身 {len(clean_profiles)} 个（{cap_desc}），"
                f"最大同时在线 {cfg['wave_size']} 个，待生成 {len(pending)} 条，全流程后失败自动重试 {cfg_retry_rounds} 遍"
            )
        self._start_wave_pass(clean_profiles, pass_label=pass_lbl, platform=start_plat)

    def _on_rolling_client_ready(self, cid: str, prof: dict):
        """单窗动态并发模式：任意 1 个浏览器连线后立即独立检验并派单，绝不等待其他兄弟浏览器！"""
        if not self._wave_active or not self._rolling_mode or self._run_stop_requested:
            return
        cid_s = str(cid or "").strip()
        if not cid_s or cid_s in self._rolling_retired_cids:
            return
        cinfo = (
            self.plugin_server.get_client(cid_s)
            if (self.plugin_server and hasattr(self.plugin_server, "get_client"))
            else None
        )
        if not isinstance(cinfo, dict):
            self._retire_rolling_client(cid_s, reason="连接已断开", requeue_profile=False)
            return

        # 1) 未登录秒判（仅 ChatGPT 模式）：立即标注 + 单独关窗 + 补开下一个分身，零等待！
        is_flow_p = (self._effective_phase_platform() == "flow")
        if (not is_flow_p) and (cinfo.get("logged_in") is False or self._is_client_not_logged_in(cinfo)):
            bm_model, bm_tab = self._get_bm_model_and_tab()
            if bm_model and callable(getattr(bm_model, "record_gpt_not_logged_in", None)):
                try:
                    bm_model.record_gpt_not_logged_in(
                        cinfo,
                        reason=str(cinfo.get("login_reason") or "ChatGPT 页面未登录"),
                    )
                    if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                        bm_tab.schedule_refresh()
                except Exception:
                    pass
            self._log(f"🔒 [单窗调度] [{cid_s}] 检测到未登录 ChatGPT，已标注「G 未登录」并立即关闭换下一个分身顶上")
            self._refresh_online_badge()
            self._retire_rolling_client(cid_s, reason="ChatGPT 未登录", requeue_profile=False)
            return

        # 2) 页面仍在加载：仅单独将该 1 个窗口放入独立等待表，不影响其他浏览器！
        if cinfo.get("page_ready") is False:
            wait_sec = min(45, max(15, int((self._wave_cfg or {}).get("connect_timeout_sec", 90) or 90)))
            self._rolling_ready_waiting[cid_s] = {
                "cid": cid_s,
                "profile": dict(prof or {}),
                "deadline": time.monotonic() + wait_sec,
            }
            self._log(f"⏳ [单窗调度] [{cid_s}] 已连线，单独等待其页面加载完成（最长 {wait_sec}s，不影响其他窗口）...")
            if not self._wave_ready_wait_timer.isActive():
                self._wave_ready_wait_timer.start()
            return

        # 3) 页面已就绪：立即独立加入可派单集合并秒派任务！
        self._wave_ready_cids.add(cid_s)
        self._rolling_dispatchable_cids.add(cid_s)
        self._run_restrict_cids = set(self._wave_ready_cids)
        self._trigger_rolling_dispatch()

    def _trigger_rolling_dispatch(self):
        if not self._wave_active or not self._rolling_mode or self._run_stop_requested or self._prep_in_flight:
            return
        busy_cids = {v.get("client_id") for v in self._active_batches.values()}
        busy_cids.update(
            d.get("client_id") for d in self._stagger_queue
            if isinstance(d, dict) and d.get("client_id")
        )
        self._rolling_dispatchable_cids -= (self._rolling_retired_cids | self._isolation_blocked_cids | busy_cids)
        if not self._rolling_dispatchable_cids:
            return

        pending = self._pending_tasks_for_scope(self._run_scope)
        if not pending:
            for idle_cid in list(self._rolling_dispatchable_cids):
                self._retire_rolling_client(idle_cid, reason="已无待生成任务", requeue_profile=False)
            return

        max_per_acc = max(1, int(self.spin_max_per_acc.value() or 3))
        eff_plat = self._effective_phase_platform()
        is_flow_p = (eff_plat == "flow")
        for cand_cid in list(self._rolling_dispatchable_cids):
            cinfo = (
                self.plugin_server.get_client(cand_cid)
                if (self.plugin_server and hasattr(self.plugin_server, "get_client"))
                else None
            )
            if not isinstance(cinfo, dict):
                self._retire_rolling_client(cand_cid, reason="浏览器已离线", requeue_profile=False)
                continue
            if (not is_flow_p) and self._is_client_not_logged_in(cinfo):
                self._retire_rolling_client(cand_cid, reason="ChatGPT 未登录", requeue_profile=False)
                continue
            if self.model.get_today_anomaly(self._client_lookup_dict(cinfo), platform=eff_plat) is not None:
                self._retire_rolling_client(cand_cid, reason="已处于冷却状态", requeue_profile=False)
                continue
            if self._remaining_today_quota_for_client(cinfo, max_per_acc, platform=eff_plat) <= 0:
                self._retire_rolling_client(cand_cid, reason=f"今日已达上限({max_per_acc}次)", requeue_profile=False)
                continue

        if not self._rolling_dispatchable_cids:
            return

        self._dispatch_next_gpt_batch()
        # 若待生成任务数量少于就绪空闲浏览器数，立即关闭未领到任务的富余空闲窗口
        if self._rolling_dispatchable_cids and not self._pending_tasks_for_scope(self._run_scope):
            for idle_cid in list(self._rolling_dispatchable_cids):
                self._retire_rolling_client(idle_cid, reason="已无待生成任务", requeue_profile=False)

    def _retire_rolling_client(self, cid: str, *, reason: str = "任务完成", requeue_profile: bool = False):
        """单窗动态并发核心回收口：仅关闭该 1 个浏览器并立刻触发空位补开，绝不干扰其他运行中浏览器。"""
        cid_s = str(cid or "").strip()
        if not cid_s or cid_s in self._rolling_retired_cids:
            return
        self._rolling_retired_cids.add(cid_s)
        self._rolling_ready_waiting.pop(cid_s, None)
        self._rolling_dispatchable_cids.discard(cid_s)
        self._rolling_retire_meta.pop(cid_s, None)
        self._wave_ready_cids.discard(cid_s)
        if self._run_restrict_cids is not None:
            self._run_restrict_cids.discard(cid_s)
        if self._stagger_queue:
            kept_q = []
            for item in self._stagger_queue:
                if item.get("client_id") == cid_s:
                    for pt in item.get("tasks") or []:
                        t = self.model.get_task(pt["task_id"])
                        if t and t.get("status") == "running":
                            self.model.update_task(
                                pt["task_id"],
                                status="pending",
                                assigned_client="",
                                message=f"原浏览器已关闭回收({reason})，任务退回待派发",
                            )
                else:
                    kept_q.append(item)
            self._stagger_queue = kept_q
        if self._wave_scheduler and callable(getattr(self._wave_scheduler, "complete_single_client", None)):
            self._wave_scheduler.complete_single_client(
                cid_s,
                reason=reason,
                requeue_profile=bool(requeue_profile),
            )

    def _on_wave_ready(self, wave_idx: int, total_waves: int, matched_cids: list, _wave_profiles: list):
        if not self._wave_active:
            return
        self._wave_ready_cids = set(matched_cids or [])
        ready_info = self._wave_page_ready_counts()
        if ready_info.get("not_logged_in", 0) > 0:
            # 立刻将所有未登录的 ChatGPT 浏览器持久化标注到「浏览器管理」，不等 1.5s 派单延迟
            bm_model, bm_tab = self._get_bm_model_and_tab()
            if self.plugin_server and hasattr(self.plugin_server, "get_online_clients") and bm_model and callable(getattr(bm_model, "record_gpt_not_logged_in", None)):
                try:
                    for c in (self.plugin_server.get_online_clients(platform="chatgpt") or []):
                        if isinstance(c, dict) and c.get("client_id") in self._wave_ready_cids and c.get("logged_in") is False:
                            bm_model.record_gpt_not_logged_in(
                                c,
                                reason=str(c.get("login_reason") or "ChatGPT 页面未登录"),
                            )
                    if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                        bm_tab.schedule_refresh()
                except Exception:
                    pass
            self._log(
                f"🔒 [第 {wave_idx}/{total_waves} 批] 检测到 {ready_info['not_logged_in']} 个浏览器未登录 ChatGPT，"
                "已自动跳过并在「🌐 浏览器管理」标注「G 未登录」（不卡等待）"
            )
            self._refresh_online_badge()
        if ready_info["not_ready"] > 0:
            self._wave_ready_wait_ctx = (wave_idx, total_waves)
            wait_sec = max(45, int((self._wave_cfg or {}).get("connect_timeout_sec", 90) or 90))
            self._wave_ready_wait_deadline = time.monotonic() + wait_sec
            self._log(
                f"⏳ [第 {wave_idx}/{total_waves} 批] {ready_info['online']} 个浏览器已连线，"
                f"其中 {ready_info['not_ready']} 个页面仍在加载，等待全部完全就绪（最长 {wait_sec}s）..."
            )
            self._wave_ready_wait_timer.start()
            return
        self._log(f"🔄 [第 {wave_idx}/{total_waves} 批] ChatGPT 浏览器就绪，1.5 秒后自动派发任务...")
        QTimer.singleShot(1500, lambda: self._wave_dispatch(wave_idx, total_waves))

    def _wave_page_ready_counts(self) -> dict[str, int]:
        online_c = []
        eff_plat = self._effective_phase_platform()
        if self.plugin_server and hasattr(self.plugin_server, "get_online_clients"):
            try:
                all_c = self._online_clients_for_platform(eff_plat)
                online_c = [c for c in all_c if c.get("client_id") in self._wave_ready_cids]
            except Exception:
                online_c = []
        if eff_plat == "flow":
            return {"online": len(online_c), "ready": len(online_c), "not_ready": 0, "not_logged_in": 0}
        not_logged_in = sum(1 for c in online_c if c.get("logged_in") is False)
        # 未登录的页面不可能变为 page_ready=True，必须排除出 not_ready，防止整波白白卡等 90 秒！
        not_ready = sum(
            1 for c in online_c
            if c.get("logged_in") is not False and c.get("page_ready") is False
        )
        return {
            "online": len(online_c),
            "ready": max(0, len(online_c) - not_ready - not_logged_in),
            "not_ready": not_ready,
            "not_logged_in": not_logged_in,
        }

    def _poll_wave_pages_ready(self):
        if not self._wave_active:
            self._wave_ready_wait_timer.stop()
            return
        if self._rolling_mode:
            if not self._rolling_ready_waiting:
                self._wave_ready_wait_timer.stop()
                return
            now_mono = time.monotonic()
            ready_now: list[str] = []
            retire_now: list[tuple[str, str]] = []
            bm_model, bm_tab = self._get_bm_model_and_tab()
            for cid_s, entry in list(self._rolling_ready_waiting.items()):
                if cid_s in self._rolling_retired_cids:
                    self._rolling_ready_waiting.pop(cid_s, None)
                    continue
                cinfo = (
                    self.plugin_server.get_client(cid_s)
                    if (self.plugin_server and hasattr(self.plugin_server, "get_client"))
                    else None
                )
                timed_out = now_mono >= float(entry.get("deadline") or 0.0)
                if isinstance(cinfo, dict) and (cinfo.get("logged_in") is False or self._is_client_not_logged_in(cinfo)):
                    self._rolling_ready_waiting.pop(cid_s, None)
                    if bm_model and callable(getattr(bm_model, "record_gpt_not_logged_in", None)):
                        try:
                            bm_model.record_gpt_not_logged_in(
                                cinfo,
                                reason=str(cinfo.get("login_reason") or "ChatGPT 页面未登录"),
                            )
                            if bm_tab and callable(getattr(bm_tab, "schedule_refresh", None)):
                                bm_tab.schedule_refresh()
                        except Exception:
                            pass
                    retire_now.append((cid_s, "ChatGPT 未登录"))
                elif isinstance(cinfo, dict) and cinfo.get("page_ready") is not False:
                    self._rolling_ready_waiting.pop(cid_s, None)
                    self._log(f"✅ [单窗调度] [{cid_s}] 页面已加载完成，立即派发任务！")
                    ready_now.append(cid_s)
                elif timed_out:
                    self._rolling_ready_waiting.pop(cid_s, None)
                    if isinstance(cinfo, dict):
                        self._log(f"⏱️ [单窗调度] [{cid_s}] 页面就绪等待超时，直接下发由插件继续等待输入框...")
                        ready_now.append(cid_s)
                    else:
                        retire_now.append((cid_s, "页面加载超时离线"))
            if not self._rolling_ready_waiting:
                self._wave_ready_wait_timer.stop()
            for r_cid, r_why in retire_now:
                self._retire_rolling_client(r_cid, reason=r_why, requeue_profile=False)
            if ready_now:
                for ok_cid in ready_now:
                    self._wave_ready_cids.add(ok_cid)
                    self._rolling_dispatchable_cids.add(ok_cid)
                self._run_restrict_cids = set(self._wave_ready_cids)
                self._trigger_rolling_dispatch()
            return
        if not self._wave_ready_wait_ctx:
            self._wave_ready_wait_timer.stop()
            return
        wave_idx, total_waves = self._wave_ready_wait_ctx
        info = self._wave_page_ready_counts()
        timed_out = time.monotonic() >= self._wave_ready_wait_deadline
        if info["not_ready"] == 0 or timed_out:
            self._wave_ready_wait_timer.stop()
            self._wave_ready_wait_ctx = None
            if timed_out and info["not_ready"] > 0:
                self._log(
                    f"⏱️ [第 {wave_idx}/{total_waves} 批] 页面就绪等待超时（{info['ready']}/{info['online']} 已就绪），"
                    "插件端将继续自动等待输入框完全就绪并开始生成..."
                )
            else:
                self._log(f"✅ [第 {wave_idx}/{total_waves} 批] 全部 {info['online']} 个页面已加载完成，开始并发派发！")
            QTimer.singleShot(400, lambda: self._wave_dispatch(wave_idx, total_waves))

    def _wave_dispatch(self, wave_idx: int, total_waves: int):
        if not self._wave_active:
            return
        scope = self._wave_scope or self._current_run_scope()
        eff_plat = self._effective_phase_platform()
        cnt = self.on_start_run(silent=True, restrict_cids=self._wave_ready_cids or None, scope=scope, force_platform=eff_plat)
        if cnt <= 0:
            self._log(f"ℹ️ [第 {wave_idx}/{total_waves} 批] 无可用账号或已无待生成任务")
            has_more = bool(self._pending_tasks_for_scope(scope))
            if self._wave_scheduler:
                self._wave_scheduler.notify_wave_tasks_done(stop_after_close=not has_more)
            return
        # 若本批同时包含已登录健康号与未登录号，且开启了自动关窗，立即精准关闭未登录浏览器窗口（受跨模块占用锁保护）
        if (
            eff_plat == "chatgpt"
            and self._wave_scheduler
            and bool((self._wave_cfg or {}).get("auto_close_wave", True))
            and callable(getattr(self._wave_scheduler, "close_and_replace_client", None))
            and self.plugin_server
            and hasattr(self.plugin_server, "get_online_clients")
        ):
            try:
                for c in (self.plugin_server.get_online_clients(platform="chatgpt") or []):
                    cid = str(c.get("client_id") or "")
                    if cid and cid in self._wave_ready_cids and self._is_client_not_logged_in(c):
                        self._wave_ready_cids.discard(cid)
                        self._wave_scheduler.close_and_replace_client(
                            cid,
                            close_old=True,
                            request_replacement=False,
                            reason="ChatGPT 未登录",
                        )
            except Exception:
                pass

    def _on_wave_all_finished(self, _ok: bool, _summary: str):
        self._wave_ready_wait_timer.stop()
        self._wave_ready_wait_ctx = None
        self._wave_ready_cids = set()
        was_rolling = bool(self._rolling_mode)
        finished_plat = "flow" if self._active_run_platform == "flow" else "chatgpt"
        self._rolling_mode = False
        self._rolling_ready_waiting.clear()
        self._rolling_dispatchable_cids.clear()
        self._rolling_retired_cids.clear()
        self._rolling_retire_meta.clear()
        self._isolation_blocked_cids.clear()
        if was_rolling and self._is_running:
            self._finish_gpt_run(notify_wave=False)
        elif not self._is_running:
            if self._recover_stale_running_tasks(
                message="分批调度已结束，残留未完成任务已自动恢复为待生成",
                force_all=True,
            ) > 0:
                self.refresh_all()

        # 非用户手动停止时：1) 检查同引擎是否仍有待生成任务与可用分身；2) 同引擎失败重试；3) 双引擎「先 GPT 后 Flow」自动接力！
        if not self._wave_user_stopped and self._wave_cfg:
            scope = self._wave_scope or self._current_run_scope()
            cfg = dict(self._wave_cfg)
            free_cap = max(1, min(20, int(self.spin_max_per_acc.value() or 3)))
            active_grp_name = (
                ("__ALL__" if self._flow_wave_group == "__CHECKED__" else self._flow_wave_group)
                if finished_plat == "flow"
                else (cfg.get("group_name") or "__ALL__")
            )
            active_only_chk = (self._flow_wave_group == "__CHECKED__") if finished_plat == "flow" else bool(cfg.get("only_checked"))

            rem_pending = self._pending_tasks_for_scope(scope)
            if rem_pending and self._wave_pending_followup_passes < 1:
                next_profs, _sa, _sq, pro_cnt, norm_q = self._collect_eligible_wave_profiles(
                    active_grp_name,
                    active_only_chk,
                    max_per_acc=free_cap,
                    platform=finished_plat,
                )
                if next_profs:
                    self._wave_pending_followup_passes += 1
                    label = (
                        f"🔁 [{'Flow' if finished_plat == 'flow' else 'GPT'}] 仍有 {len(rem_pending)} 条待生成任务，检测到池内仍有 {len(next_profs)} 个可用分身，继续补跑..."
                    )
                    QTimer.singleShot(
                        300,
                        (lambda pr=next_profs, lb=label: self._start_wave_pass(pr, pass_label=lb, platform="flow"))
                        if finished_plat == "flow"
                        else (lambda pr=next_profs, lb=label: self._start_wave_pass(pr, pass_label=lb)),
                    )
                    return

            failed_list = self._failed_tasks_for_scope(scope)
            if failed_list and self._wave_retry_round < self._wave_max_retry_rounds:
                retry_profs, _sa, _sq, pro_cnt, norm_q = self._collect_eligible_wave_profiles(
                    active_grp_name,
                    active_only_chk,
                    max_per_acc=free_cap,
                    platform=finished_plat,
                )
                if retry_profs:
                    self._wave_retry_round += 1
                    self._wave_pending_followup_passes = 0
                    for ft in failed_list:
                        self.model.update_task(
                            ft["id"],
                            status="pending",
                            assigned_client="",
                            attempts=0,
                            message=f"第 {self._wave_retry_round}/{self._wave_max_retry_rounds} 遍全流程自动重试待生成",
                        )
                    self.refresh_all()
                    label = (
                        f"🔄 [{'Flow' if finished_plat == 'flow' else 'GPT'} 自动重试第 {self._wave_retry_round}/{self._wave_max_retry_rounds} 遍] "
                        f"已将 {len(failed_list)} 条失败任务重置为待生成，调度 {len(retry_profs)} 个可用分身重新执行..."
                    )
                    QTimer.singleShot(
                        350,
                        (lambda pr=retry_profs, lb=label: self._start_wave_pass(pr, pass_label=lb, platform="flow"))
                        if finished_plat == "flow"
                        else (lambda pr=retry_profs, lb=label: self._start_wave_pass(pr, pass_label=lb)),
                    )
                    return

            # 双引擎「🎨→🌊 先 GPT 后 Flow」：GPT 阶段跑完后若仍有未完成待生成/失败任务，自动接力切换 Flow 分组继续生图！
            if (
                self._current_image_engine() == "gpt_then_flow"
                and finished_plat == "chatgpt"
                and not self._dual_flow_started
            ):
                rem_after_gpt = self._pending_tasks_for_scope(scope)
                failed_after_gpt = self._failed_tasks_for_scope(scope)
                if (not rem_after_gpt) and failed_after_gpt and self._wave_max_retry_rounds > 0:
                    for ft in failed_after_gpt:
                        self.model.update_task(
                            ft["id"],
                            status="pending",
                            assigned_client="",
                            attempts=0,
                            message="GPT 阶段失败，双引擎自动移交 Flow 生图接力",
                        )
                    self.refresh_all()
                    rem_after_gpt = self._pending_tasks_for_scope(scope)
                if rem_after_gpt:
                    f_grp = self._flow_wave_group
                    f_only_chk = (f_grp == "__CHECKED__")
                    flow_profs, _fa, _fq, _fp, _fn = self._collect_eligible_wave_profiles(
                        "__ALL__" if f_only_chk else f_grp,
                        f_only_chk,
                        platform="flow",
                    )
                    if flow_profs:
                        self._dual_flow_started = True
                        self._dual_phase = "flow"
                        self._active_run_platform = "flow"
                        self._wave_pending_followup_passes = 0
                        self._wave_retry_round = 0
                        label = (
                            f"🌊 [双引擎自动接力] GPT 阶段分批已结束，剩余 {len(rem_after_gpt)} 条待生成任务，"
                            f"自动切换至 Flow 分组「{f_grp}」（{len(flow_profs)} 个可用分身）继续生图！"
                        )
                        QTimer.singleShot(400, lambda pr=flow_profs, lb=label: self._start_wave_pass(pr, pass_label=lb, platform="flow"))
                        return
                    self._log(
                        f"ℹ️ [双引擎] GPT 阶段已结束，仍有 {len(rem_after_gpt)} 条待生成任务，但 Flow 分组「{f_grp}」暂无可用分身。"
                    )
            elif failed_list:
                self._log(
                    f"ℹ️ 全流程已结束：仍有 {len(failed_list)} 条失败任务，但所选分组已无可用分身或均处于冷却，跳过自动重试。"
                )

        self._wave_active = False
        self._dual_phase = "gpt"
        self._sync_run_controls_state()

    def stop_gpt_wave(self):
        self._wave_user_stopped = True
        self._dual_flow_started = False
        self._dual_phase = "gpt"
        self._wave_ready_wait_timer.stop()
        self._wave_ready_wait_ctx = None
        self._wave_active = False
        self._rolling_mode = False
        self._wave_ready_cids = set()
        self._rolling_ready_waiting.clear()
        self._rolling_dispatchable_cids.clear()
        self._rolling_retired_cids.clear()
        self._rolling_retire_meta.clear()
        self._isolation_blocked_cids.clear()
        if self._wave_scheduler:
            self._wave_scheduler.stop()
        self._sync_run_controls_state()

    def cleanup(self):
        self.stop_gpt_wave()
        try:
            from services.browser_launcher import get_browser_lease_manager
            get_browser_lease_manager().release_owner(self._manual_lease_owner_id)
        except Exception:
            pass
        self._batch_watchdog_timer.stop()
        if hasattr(self, "_stagger_timer") and self._stagger_timer:
            self._stagger_timer.stop()
        if self._prep_worker and self._prep_worker.isRunning():
            try:
                self._prep_worker.wait(2000)
            except RuntimeError:
                pass
