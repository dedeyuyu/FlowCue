# -*- coding: utf-8 -*-
"""
Colab 自定义引擎包管理器与工作流槽位编辑器：
1. 支持导入 ComfyUI 网页版 UI JSON 与 API JSON（自动分析模型/插件/节点槽位）。
2. 支持静态安全解析 `.ipynb` 笔记本（自动剥离 Google Drive/Sheets 代码并提取工作流与依赖）。
3. 支持查看 5 套内置引擎包（可另存为自定义副本调试）以及对自定义引擎包进行增删改与复制部署脚本。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QGuiApplication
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
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from models.colab_pool_model import GPU_TYPES, ColabPoolModel, redact_bridge_token
from services.colab_deploy_scripts import generate_colab_deploy_cell
from services.colab_workflow_engine import analyze_comfy_workflow, extract_engine_pack_from_ipynb


def _format_slot_list(slots: list[dict[str, Any]] | None) -> str:
    parts: list[str] = []
    for s in (slots or []):
        if not isinstance(s, dict) or not s.get("node_id"):
            continue
        nid = str(s["node_id"]).strip()
        key = str(s.get("input_key") or "").strip()
        parts.append(f"{nid}:{key}" if key else nid)
    return ", ".join(parts)


def _parse_slot_list(raw: str, default_key: str, existing: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    old_by_id = {
        str(s.get("node_id")): s
        for s in (existing or [])
        if isinstance(s, dict) and s.get("node_id")
    }
    out: list[dict[str, Any]] = []
    for tok in re_split_slots(raw):
        if ":" in tok:
            nid, key = tok.split(":", 1)
            nid, key = nid.strip(), key.strip() or default_key
        else:
            nid, key = tok.strip(), default_key
        if not nid:
            continue
        prev = old_by_id.get(nid) or {}
        entry: dict[str, Any] = {"node_id": nid, "input_key": key}
        if prev.get("label"):
            entry["label"] = prev["label"]
        out.append(entry)
    return out


def re_split_slots(raw: str) -> list[str]:
    return [x.strip() for x in str(raw or "").replace("，", ",").split(",") if x.strip()]


def _format_single_slot(slot: Optional[dict[str, Any]]) -> str:
    if not isinstance(slot, dict) or not slot.get("node_id"):
        return ""
    nid = str(slot["node_id"]).strip()
    key = str(slot.get("input_key") or "").strip()
    return f"{nid}:{key}" if key else nid


def _parse_single_slot(raw: str, default_key: str) -> Optional[dict[str, Any]]:
    tok = str(raw or "").strip()
    if not tok:
        return None
    if ":" in tok:
        nid, key = tok.split(":", 1)
        nid, key = nid.strip(), key.strip() or default_key
    else:
        nid, key = tok, default_key
    return {"node_id": nid, "input_key": key} if nid else None


class ColabEnginePackEditorDialog(QDialog):
    """查看或编辑引擎包基础信息、工作流节点槽位映射与模型/插件依赖。"""

    def __init__(self, pack_data: dict[str, Any], *, read_only: bool = False, parent=None):
        super().__init__(parent)
        self._pack = copy.deepcopy(pack_data or {})
        self._read_only = bool(read_only)
        self.save_as_copy_requested = False

        title_prefix = "🔍 查看内置引擎包" if self._read_only else "✏️ 编辑引擎包配方"
        self.setWindowTitle(f"{title_prefix} — {self._pack.get('name') or self._pack.get('pack_id') or '新建'}")
        self.resize(780, 620)
        self._init_ui()
        self._load_pack()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(8)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # ── Tab 1: 基础信息 & 槽位映射 ──────────────────────────────────────
        tab_slots = QWidget()
        s_lay = QVBoxLayout(tab_slots)
        s_lay.setSpacing(8)

        basic_box = QGroupBox("基础配置")
        bf = QFormLayout(basic_box)
        self.edt_name = QLineEdit()
        self.edt_name.setPlaceholderText("例如：H3 Pika 7段二采增强版 / Wan2.1 自定义工作流")
        bf.addRow("引擎包名称：", self.edt_name)

        row_gpu_mode = QHBoxLayout()
        self.combo_gpu = QComboBox()
        self.combo_gpu.addItems(list(GPU_TYPES))
        row_gpu_mode.addWidget(self.combo_gpu)
        self.chk_mode_r2v = QCheckBox("多参考 R2VA")
        self.chk_mode_fl2va = QCheckBox("首尾帧 FL2VA")
        row_gpu_mode.addWidget(self.chk_mode_r2v)
        row_gpu_mode.addWidget(self.chk_mode_fl2va)
        row_gpu_mode.addStretch(1)
        bf.addRow("推荐 GPU 与模式：", row_gpu_mode)

        self.combo_prompt_mode = QComboBox()
        self.combo_prompt_mode.addItem("仅将 @imageN 转为 <Picture N>（Pika/自然语言工作流推荐）", "passthrough")
        self.combo_prompt_mode.addItem("自动 H3-Context-IR 结构化格式化", "auto")
        self.combo_prompt_mode.addItem("完全原文直传（不作任何改写）", "raw")
        bf.addRow("提示词处理策略：", self.combo_prompt_mode)
        s_lay.addWidget(basic_box)

        slot_box = QGroupBox("工作流节点槽位映射（格式：节点ID 或 节点ID:输入字段名，多个用逗号分隔）")
        sf = QFormLayout(slot_box)

        self.edt_prompt_nodes = QLineEdit()
        self.edt_prompt_nodes.setPlaceholderText("例如：263:text, 458:text")
        sf.addRow("提示词节点：", self.edt_prompt_nodes)

        self.edt_image_nodes = QLineEdit()
        self.edt_image_nodes.setPlaceholderText("例如：51:image, 49:image, 50:image")
        sf.addRow("参考图节点 (按顺序)：", self.edt_image_nodes)

        self.edt_video_nodes = QLineEdit()
        self.edt_video_nodes.setPlaceholderText("可选，例如：27:video, 25:video")
        sf.addRow("参考视频节点：", self.edt_video_nodes)

        self.edt_audio_nodes = QLineEdit()
        self.edt_audio_nodes.setPlaceholderText("可选，例如：48:audio, 14:audio")
        sf.addRow("参考音频节点：", self.edt_audio_nodes)

        dur_row = QHBoxLayout()
        self.edt_duration_node = QLineEdit()
        self.edt_duration_node.setPlaceholderText("例如：259:value 或 104:length")
        dur_row.addWidget(self.edt_duration_node, 1)
        self.combo_duration_unit = QComboBox()
        self.combo_duration_unit.addItem("按秒数传入 (seconds)", "seconds")
        self.combo_duration_unit.addItem("按 H3 帧数传入 (frames)", "frames")
        dur_row.addWidget(self.combo_duration_unit)
        sf.addRow("总时长节点：", dur_row)

        seg_ar_row = QHBoxLayout()
        self.edt_seg_duration_node = QLineEdit()
        self.edt_seg_duration_node.setPlaceholderText("分段时长节点，如 453:value")
        self.edt_aspect_node = QLineEdit()
        self.edt_aspect_node.setPlaceholderText("宽高比节点，如 404:aspect_ratio")
        seg_ar_row.addWidget(QLabel("分段时长："))
        seg_ar_row.addWidget(self.edt_seg_duration_node, 1)
        seg_ar_row.addWidget(QLabel("画面比例："))
        seg_ar_row.addWidget(self.edt_aspect_node, 1)
        sf.addRow("分段与比例节点：", seg_ar_row)

        wh_row = QHBoxLayout()
        self.edt_width_node = QLineEdit()
        self.edt_width_node.setPlaceholderText("宽度节点，如 104:width")
        self.edt_height_node = QLineEdit()
        self.edt_height_node.setPlaceholderText("高度节点，如 104:height")
        wh_row.addWidget(QLabel("宽："))
        wh_row.addWidget(self.edt_width_node, 1)
        wh_row.addWidget(QLabel("高："))
        wh_row.addWidget(self.edt_height_node, 1)
        sf.addRow("显式宽高节点：", wh_row)

        seed_px_row = QHBoxLayout()
        self.edt_seed_nodes = QLineEdit()
        self.edt_seed_nodes.setPlaceholderText("例如：406:noise_seed, 415:noise_seed")
        self.edt_prefix_node = QLineEdit()
        self.edt_prefix_node.setPlaceholderText("前缀节点，如 724:value")
        seed_px_row.addWidget(QLabel("随机种子："))
        seed_px_row.addWidget(self.edt_seed_nodes, 1)
        seed_px_row.addWidget(QLabel("文件前缀："))
        seed_px_row.addWidget(self.edt_prefix_node, 1)
        sf.addRow("种子与输出前缀：", seed_px_row)

        self.edt_output_nodes = QLineEdit()
        self.edt_output_nodes.setPlaceholderText("优先取件节点ID，如 364, 409（二采排前面）")
        sf.addRow("输出视频节点 (按优先级)：", self.edt_output_nodes)

        s_lay.addWidget(slot_box)
        self.tabs.addTab(tab_slots, "1. 基础与槽位映射")

        # ── Tab 2: 模型与插件依赖 ──────────────────────────────────────────
        tab_deps = QWidget()
        d_lay = QVBoxLayout(tab_deps)
        d_lay.setSpacing(6)

        m_hdr = QHBoxLayout()
        m_hdr.addWidget(QLabel("HuggingFace 模型清单（Colab 部署时自动校验并软链挂载）："))
        m_hdr.addStretch(1)
        self.btn_add_model = QPushButton("➕ 添加模型")
        self.btn_del_model = QPushButton("➖ 删除选中")
        self.btn_add_model.clicked.connect(self._on_add_model_row)
        self.btn_del_model.clicked.connect(lambda: self._remove_selected_row(self.tbl_models))
        m_hdr.addWidget(self.btn_add_model)
        m_hdr.addWidget(self.btn_del_model)
        d_lay.addLayout(m_hdr)

        self.tbl_models = QTableWidget(0, 4)
        self.tbl_models.setHorizontalHeaderLabels(["目录 (subdir)", "文件名 (filename)", "HF 仓库 (repo_id)", "仓库路径 (expected_path)"])
        self.tbl_models.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        d_lay.addWidget(self.tbl_models, 3)

        r_hdr = QHBoxLayout()
        r_hdr.addWidget(QLabel("ComfyUI 自定义节点仓库（custom_nodes）："))
        r_hdr.addStretch(1)
        self.btn_add_repo = QPushButton("➕ 添加插件")
        self.btn_del_repo = QPushButton("➖ 删除选中")
        self.btn_add_repo.clicked.connect(self._on_add_repo_row)
        self.btn_del_repo.clicked.connect(lambda: self._remove_selected_row(self.tbl_repos))
        r_hdr.addWidget(self.btn_add_repo)
        r_hdr.addWidget(self.btn_del_repo)
        d_lay.addLayout(r_hdr)

        self.tbl_repos = QTableWidget(0, 2)
        self.tbl_repos.setHorizontalHeaderLabels(["文件夹名 (folder)", "Git 仓库 URL"])
        self.tbl_repos.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        d_lay.addWidget(self.tbl_repos, 2)

        pip_row = QHBoxLayout()
        pip_row.addWidget(QLabel("额外 pip 包："))
        self.edt_pips = QLineEdit()
        self.edt_pips.setPlaceholderText("逗号分隔，例如：simpleeval")
        pip_row.addWidget(self.edt_pips, 1)
        self.chk_text_compat = QCheckBox("注入内置 Text 节点兼容层")
        pip_row.addWidget(self.chk_text_compat)
        d_lay.addLayout(pip_row)
        self.tabs.addTab(tab_deps, "2. 模型与插件依赖")

        # ── Tab 3: 工作流 JSON 概览 ────────────────────────────────────────
        tab_wf = QWidget()
        w_lay = QVBoxLayout(tab_wf)
        wf_top = QHBoxLayout()
        self.lbl_wf_info = QLabel("工作流状态：-")
        wf_top.addWidget(self.lbl_wf_info, 1)
        self.btn_replace_wf = QPushButton("🔄 替换工作流 JSON...")
        self.btn_replace_wf.clicked.connect(self._on_replace_workflow)
        wf_top.addWidget(self.btn_replace_wf)
        w_lay.addLayout(wf_top)

        self.txt_wf_nodes = QPlainTextEdit()
        self.txt_wf_nodes.setReadOnly(True)
        w_lay.addWidget(self.txt_wf_nodes, 1)
        self.tabs.addTab(tab_wf, "3. 工作流节点清单")

        # ── 底部按钮 ──────────────────────────────────────────────────────
        btn_row = QHBoxLayout()
        if self._read_only:
            self.btn_save_copy = QPushButton("📋 另存为自定义副本（可修改调参）")
            self.btn_save_copy.clicked.connect(self._on_save_as_copy)
            btn_row.addWidget(self.btn_save_copy)
            btn_row.addStretch(1)
            btn_close = QPushButton("关闭")
            btn_close.clicked.connect(self.reject)
            btn_row.addWidget(btn_close)
        else:
            btn_row.addStretch(1)
            btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            btns.button(QDialogButtonBox.StandardButton.Ok).setText("💾 保存引擎包")
            btns.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
            btns.accepted.connect(self.accept)
            btns.rejected.connect(self.reject)
            btn_row.addWidget(btns)
        root.addLayout(btn_row)

        if self._read_only:
            for w in (
                self.edt_name, self.combo_gpu, self.chk_mode_r2v, self.chk_mode_fl2va,
                self.combo_prompt_mode, self.edt_prompt_nodes, self.edt_image_nodes,
                self.edt_video_nodes, self.edt_audio_nodes, self.edt_duration_node,
                self.combo_duration_unit, self.edt_seg_duration_node, self.edt_aspect_node,
                self.edt_width_node, self.edt_height_node, self.edt_seed_nodes,
                self.edt_prefix_node, self.edt_output_nodes, self.edt_pips,
                self.chk_text_compat, self.btn_add_model, self.btn_del_model,
                self.btn_add_repo, self.btn_del_repo, self.btn_replace_wf,
            ):
                w.setEnabled(False)
            self.tbl_models.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            self.tbl_repos.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)

    def _load_pack(self):
        p = self._pack
        self.edt_name.setText(str(p.get("name") or ""))
        gpu = str(p.get("recommended_gpu") or "A100").upper()
        if self.combo_gpu.findText(gpu) >= 0:
            self.combo_gpu.setCurrentText(gpu)
        modes = set(p.get("supported_modes") or ["R2VA_MULTI_REF"])
        self.chk_mode_r2v.setChecked("R2VA_MULTI_REF" in modes)
        self.chk_mode_fl2va.setChecked("FL2VA_FRAMES" in modes)

        pm = str(p.get("prompt_mode") or "passthrough").lower()
        idx_pm = self.combo_prompt_mode.findData(pm)
        if idx_pm >= 0:
            self.combo_prompt_mode.setCurrentIndex(idx_pm)

        sm = p.get("slot_map") or {}
        self.edt_prompt_nodes.setText(_format_slot_list(sm.get("prompt_nodes")))
        self.edt_image_nodes.setText(_format_slot_list(sm.get("image_nodes")))
        self.edt_video_nodes.setText(_format_slot_list(sm.get("video_nodes")))
        self.edt_audio_nodes.setText(_format_slot_list(sm.get("audio_nodes")))

        dur = sm.get("duration_node") or {}
        self.edt_duration_node.setText(_format_single_slot(dur))
        idx_u = self.combo_duration_unit.findData(str(dur.get("unit") or "seconds"))
        if idx_u >= 0:
            self.combo_duration_unit.setCurrentIndex(idx_u)

        self.edt_seg_duration_node.setText(_format_single_slot(sm.get("seg_duration_node")))
        self.edt_aspect_node.setText(_format_single_slot(sm.get("aspect_ratio_node")))
        self.edt_width_node.setText(_format_single_slot(sm.get("width_node")))
        self.edt_height_node.setText(_format_single_slot(sm.get("height_node")))
        self.edt_seed_nodes.setText(_format_slot_list(sm.get("seed_nodes")))
        self.edt_prefix_node.setText(_format_single_slot(sm.get("prefix_node")))
        self.edt_output_nodes.setText(", ".join(str(x) for x in (sm.get("output_nodes") or [])))

        models = list(p.get("models") or [])
        self.tbl_models.setRowCount(len(models))
        for r, m in enumerate(models):
            for c, k in enumerate(("subdir", "filename", "repo_id", "expected_path")):
                self.tbl_models.setItem(r, c, QTableWidgetItem(str(m.get(k) or "")))

        repos = list(p.get("custom_nodes") or [])
        self.tbl_repos.setRowCount(len(repos))
        for r, rp in enumerate(repos):
            self.tbl_repos.setItem(r, 0, QTableWidgetItem(str(rp.get("folder") or "")))
            self.tbl_repos.setItem(r, 1, QTableWidgetItem(str(rp.get("repo_url") or "")))

        self.edt_pips.setText(", ".join(str(x) for x in (p.get("pip_packages") or [])))
        self.chk_text_compat.setChecked(bool(p.get("install_text_compat", False)))
        self._refresh_wf_preview()

    def _refresh_wf_preview(self):
        p = self._pack
        wf = p.get("workflow_data")
        fmt = str(p.get("workflow_format") or ("ui" if isinstance((wf or {}).get("nodes"), list) else "api"))
        nc = p.get("node_count") or (len((wf or {}).get("nodes") or []) if fmt == "ui" else len(wf or {}))
        lc = p.get("link_count") or len((wf or {}).get("links") or [])
        self.lbl_wf_info.setText(f"格式：{fmt.upper()} | 节点数：{nc} | 连线数：{lc}")

        lines: list[str] = []
        summary = p.get("nodes_summary") or []
        if not summary and isinstance(wf, dict):
            if isinstance(wf.get("nodes"), list):
                for n in wf["nodes"]:
                    if isinstance(n, dict):
                        summary.append({"node_id": str(n.get("id")), "class_type": str(n.get("type")), "title": str(n.get("title") or "")})
            else:
                for nid, n in wf.items():
                    if isinstance(n, dict) and "class_type" in n:
                        summary.append({"node_id": str(nid), "class_type": str(n.get("class_type")), "title": str((n.get("_meta") or {}).get("title") or "")})
        for s in summary:
            t_part = f" — {s['title']}" if s.get("title") else ""
            lines.append(f"[{s.get('node_id')}] {s.get('class_type')}{t_part}")
        self.txt_wf_nodes.setPlainText("\n".join(lines) if lines else "（此引擎包使用内置代码构建工作流图）")

    def _on_add_model_row(self):
        r = self.tbl_models.rowCount()
        self.tbl_models.insertRow(r)
        self.tbl_models.setItem(r, 0, QTableWidgetItem("diffusion_models"))
        for c in (1, 2, 3):
            self.tbl_models.setItem(r, c, QTableWidgetItem(""))

    def _on_add_repo_row(self):
        r = self.tbl_repos.rowCount()
        self.tbl_repos.insertRow(r)
        self.tbl_repos.setItem(r, 0, QTableWidgetItem(""))
        self.tbl_repos.setItem(r, 1, QTableWidgetItem(""))

    @staticmethod
    def _remove_selected_row(tbl: QTableWidget):
        rows = sorted({idx.row() for idx in tbl.selectedIndexes()}, reverse=True)
        for r in rows:
            tbl.removeRow(r)

    def _on_replace_workflow(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 ComfyUI 工作流 JSON 文件", "", "ComfyUI Workflow (*.json)")
        if not path:
            return
        try:
            wf_data = json.loads(Path(path).read_text(encoding="utf-8"))
            analyzed = analyze_comfy_workflow(wf_data, name=self.edt_name.text().strip() or Path(path).stem)
        except Exception as exc:
            QMessageBox.critical(self, "工作流解析失败", str(exc))
            return
        self._pack["workflow_data"] = analyzed["workflow_data"]
        self._pack["workflow_format"] = analyzed["workflow_format"]
        self._pack["nodes_summary"] = analyzed.get("nodes_summary", [])
        self._pack["node_count"] = analyzed.get("node_count", 0)
        self._pack["link_count"] = analyzed.get("link_count", 0)
        self._refresh_wf_preview()
        QMessageBox.information(self, "已更新工作流", f"已成功导入并替换工作流 JSON（{analyzed['node_count']} 个节点）。")

    def _on_save_as_copy(self):
        self.save_as_copy_requested = True
        self.accept()

    def accept(self):
        if not self._read_only and not self.edt_name.text().strip():
            QMessageBox.warning(self, "名称为空", "请先输入引擎包名称。")
            return
        super().accept()

    def collect_pack(self) -> dict[str, Any]:
        out = copy.deepcopy(self._pack)
        if self.save_as_copy_requested:
            out.pop("pack_id", None)
            out["is_builtin"] = False
            out["name"] = f"{self.edt_name.text().strip()} (自定义副本)"
        else:
            out["name"] = self.edt_name.text().strip() or "自定义引擎包"

        out["recommended_gpu"] = self.combo_gpu.currentText()
        modes: list[str] = []
        if self.chk_mode_r2v.isChecked():
            modes.append("R2VA_MULTI_REF")
        if self.chk_mode_fl2va.isChecked():
            modes.append("FL2VA_FRAMES")
        out["supported_modes"] = modes or ["R2VA_MULTI_REF"]
        out["prompt_mode"] = str(self.combo_prompt_mode.currentData() or "passthrough")

        old_sm = out.get("slot_map") or {}
        dur_slot = _parse_single_slot(self.edt_duration_node.text(), "value")
        if dur_slot is not None:
            dur_slot["unit"] = str(self.combo_duration_unit.currentData() or "seconds")

        out["slot_map"] = {
            "prompt_nodes": _parse_slot_list(self.edt_prompt_nodes.text(), "text", old_sm.get("prompt_nodes")),
            "image_nodes": _parse_slot_list(self.edt_image_nodes.text(), "image", old_sm.get("image_nodes")),
            "video_nodes": _parse_slot_list(self.edt_video_nodes.text(), "video", old_sm.get("video_nodes")),
            "audio_nodes": _parse_slot_list(self.edt_audio_nodes.text(), "audio", old_sm.get("audio_nodes")),
            "duration_node": dur_slot,
            "seg_duration_node": _parse_single_slot(self.edt_seg_duration_node.text(), "value"),
            "aspect_ratio_node": _parse_single_slot(self.edt_aspect_node.text(), "aspect_ratio"),
            "width_node": _parse_single_slot(self.edt_width_node.text(), "width"),
            "height_node": _parse_single_slot(self.edt_height_node.text(), "height"),
            "seed_nodes": _parse_slot_list(self.edt_seed_nodes.text(), "noise_seed", old_sm.get("seed_nodes")),
            "prefix_node": _parse_single_slot(self.edt_prefix_node.text(), "value"),
            "output_nodes": re_split_slots(self.edt_output_nodes.text()),
        }

        models: list[dict[str, str]] = []
        for r in range(self.tbl_models.rowCount()):
            sd = (self.tbl_models.item(r, 0).text() if self.tbl_models.item(r, 0) else "").strip()
            fn = (self.tbl_models.item(r, 1).text() if self.tbl_models.item(r, 1) else "").strip()
            rid = (self.tbl_models.item(r, 2).text() if self.tbl_models.item(r, 2) else "").strip()
            ep = (self.tbl_models.item(r, 3).text() if self.tbl_models.item(r, 3) else "").strip()
            if fn:
                models.append({"subdir": sd or "diffusion_models", "filename": fn, "repo_id": rid, "expected_path": ep or fn})
        out["models"] = models

        repos: list[dict[str, str]] = []
        for r in range(self.tbl_repos.rowCount()):
            fd = (self.tbl_repos.item(r, 0).text() if self.tbl_repos.item(r, 0) else "").strip()
            url = (self.tbl_repos.item(r, 1).text() if self.tbl_repos.item(r, 1) else "").strip()
            if url:
                repos.append({"folder": fd or Path(url.rstrip("/")).stem, "repo_url": url})
        out["custom_nodes"] = repos

        out["pip_packages"] = re_split_slots(self.edt_pips.text())
        out["install_text_compat"] = self.chk_text_compat.isChecked()
        return out


class ColabEnginePackManagerDialog(QDialog):
    """Colab 引擎包总览、导入 ComfyUI JSON / 从 .ipynb 安全提取与管理弹窗。"""

    def __init__(self, pool_model: ColabPoolModel, parent=None):
        super().__init__(parent)
        self.pool = pool_model
        self.setWindowTitle("📦 Colab 引擎包管理 / 导入自定义工作流")
        self.resize(860, 520)
        self._packs: list[dict[str, Any]] = []
        self._init_ui()
        self.refresh_table()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(8)

        bar = QHBoxLayout()
        self.btn_import_json = QPushButton("📥 导入 ComfyUI JSON")
        self.btn_import_json.clicked.connect(self.on_import_json)
        bar.addWidget(self.btn_import_json)

        self.btn_import_ipynb = QPushButton("📓 从 Colab .ipynb 提取")
        self.btn_import_ipynb.clicked.connect(self.on_import_ipynb)
        bar.addWidget(self.btn_import_ipynb)

        self.btn_edit = QPushButton("✏️ 编辑 / 查看配方")
        self.btn_edit.clicked.connect(self.on_edit_selected)
        bar.addWidget(self.btn_edit)

        self.btn_copy_script = QPushButton("📋 复制部署脚本")
        self.btn_copy_script.clicked.connect(self.on_copy_selected_script)
        bar.addWidget(self.btn_copy_script)

        bar.addStretch(1)

        self.btn_delete = QPushButton("🗑️ 删除自定义包")
        self.btn_delete.clicked.connect(self.on_delete_selected)
        bar.addWidget(self.btn_delete)
        root.addLayout(bar)

        hint = QLabel(
            "说明：支持导入任意 ComfyUI 网页版 UI JSON 或 API JSON；从 .ipynb 导入时仅做纯静态结构提取，"
            "会自动剥离 Google 表格 / 云端硬盘代码并接入 FlowCue 8189 安全隧道与防扣费自动停机。"
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.tbl_packs = QTableWidget(0, 5)
        self.tbl_packs.setHorizontalHeaderLabels(["引擎包名称 / ID", "类型", "推荐 GPU", "模型 / 插件依赖", "提示词 / 参考图 / 输出槽位"])
        self.tbl_packs.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_packs.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_packs.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.tbl_packs.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_packs.doubleClicked.connect(lambda _idx: self.on_edit_selected())
        root.addWidget(self.tbl_packs, 1)

        close_row = QHBoxLayout()
        close_row.addStretch(1)
        btn_close = QPushButton("完成")
        btn_close.clicked.connect(self.accept)
        close_row.addWidget(btn_close)
        root.addLayout(close_row)

    def refresh_table(self):
        self._packs = self.pool.list_engine_packs(include_builtin=True)
        self.tbl_packs.setRowCount(len(self._packs))
        for r, p in enumerate(self._packs):
            pid = str(p.get("pack_id") or "")
            is_builtin = bool(p.get("is_builtin", False))
            kind_txt = "内置引擎包" if is_builtin else f"自定义 ({str(p.get('workflow_format') or 'json').upper()})"
            m_cnt = len(p.get("models") or [])
            r_cnt = len(p.get("custom_nodes") or [])
            dep_txt = f"{m_cnt} 模型 · {r_cnt} 插件" if (m_cnt or r_cnt) else "内置预设"
            sm = p.get("slot_map") or {}
            if sm:
                slot_txt = f"提示词×{len(sm.get('prompt_nodes') or [])} · 参考图×{len(sm.get('image_nodes') or [])} · 输出 {','.join(sm.get('output_nodes') or []) or '-'}"
            else:
                slot_txt = "内置动态图"

            name_item = QTableWidgetItem(f"{p.get('name', pid)}\n[{pid}]")
            name_item.setData(Qt.ItemDataRole.UserRole, pid)
            self.tbl_packs.setItem(r, 0, name_item)
            self.tbl_packs.setItem(r, 1, QTableWidgetItem(kind_txt))
            self.tbl_packs.setItem(r, 2, QTableWidgetItem(str(p.get("recommended_gpu") or "A100")))
            self.tbl_packs.setItem(r, 3, QTableWidgetItem(dep_txt))
            self.tbl_packs.setItem(r, 4, QTableWidgetItem(slot_txt))
        self.tbl_packs.resizeRowsToContents()

    def _selected_pack_id(self) -> str:
        row = self.tbl_packs.currentRow()
        if row < 0 or row >= len(self._packs):
            return ""
        return str(self._packs[row].get("pack_id") or "")

    def on_import_json(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入 ComfyUI 工作流 JSON", "", "ComfyUI Workflow (*.json)")
        if not path:
            return
        try:
            wf_data = json.loads(Path(path).read_text(encoding="utf-8"))
            draft = analyze_comfy_workflow(wf_data, name=Path(path).stem)
        except Exception as exc:
            QMessageBox.critical(self, "工作流 JSON 解析失败", str(exc))
            return
        dlg = ColabEnginePackEditorDialog(draft, read_only=False, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            saved = self.pool.save_custom_engine_pack(dlg.collect_pack())
            self.refresh_table()
            QMessageBox.information(self, "导入成功", f"已保存自定义引擎包：\n{saved['name']} ({saved['pack_id']})")

    def on_import_ipynb(self):
        path, _ = QFileDialog.getOpenFileName(self, "从 Colab 笔记本 (.ipynb) 提取工作流", "", "Colab Notebook (*.ipynb)")
        if not path:
            return
        try:
            draft = extract_engine_pack_from_ipynb(path)
        except Exception as exc:
            QMessageBox.critical(self, "Colab .ipynb 提取失败", str(exc))
            return

        ex = draft.get("extract_summary") or {}
        strip_note = "已自动剥离 Google 表格 / Drive 代码，改为 FlowCue 直连隧道。" if ex.get("stripped_drive_or_sheets") else "已静态安全提取工作流。"
        QMessageBox.information(
            self,
            "提取完成，请核对槽位与保存",
            f"{strip_note}\n\n"
            f"• 识别节点/连线：{ex.get('node_count', 0)} 节点 / {ex.get('link_count', 0)} 连线\n"
            f"• 提取模型 / 插件：{ex.get('model_count', 0)} 个模型 · {ex.get('repo_count', 0)} 个插件\n"
            f"• 推荐 GPU：{ex.get('recommended_gpu', 'A100')}\n"
            f"• 优先输出节点：{', '.join(ex.get('output_nodes') or []) or '自动探测'}",
        )
        dlg = ColabEnginePackEditorDialog(draft, read_only=False, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            saved = self.pool.save_custom_engine_pack(dlg.collect_pack())
            self.refresh_table()
            QMessageBox.information(self, "提取并保存成功", f"已保存自定义引擎包：\n{saved['name']} ({saved['pack_id']})")

    def on_edit_selected(self):
        pid = self._selected_pack_id()
        if not pid:
            QMessageBox.information(self, "提示", "请先在列表中选中一个引擎包。")
            return
        pack = self.pool.get_engine_pack(pid, include_workflow=True)
        if not pack:
            return
        is_builtin = bool(pack.get("is_builtin", False))
        dlg = ColabEnginePackEditorDialog(pack, read_only=is_builtin, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            if not is_builtin or dlg.save_as_copy_requested:
                saved = self.pool.save_custom_engine_pack(dlg.collect_pack())
                self.refresh_table()
                QMessageBox.information(self, "保存成功", f"已保存引擎包：{saved['name']} ({saved['pack_id']})")

    def on_copy_selected_script(self):
        pid = self._selected_pack_id() or "r2v_bf16"
        pack = self.pool.get_engine_pack(pid, include_workflow=False)
        s = self.pool.get_settings()
        code, tok = generate_colab_deploy_cell(
            profile=pid,
            install_te_speed=bool(s.get("enable_te_speed", True)),
            install_sage_attention=bool(s.get("enable_sage_attention", True)),
            hf_token=str(s.get("hf_token") or ""),
            custom_pack=pack if (pid == "h3_pika_hybrid_int8" or pid.startswith("custom_")) else None,
        )
        cb = QGuiApplication.clipboard()
        if cb:
            cb.setText(code)
        QMessageBox.information(
            self,
            "部署脚本已复制",
            f"已复制引擎包「{self.pool.get_profile_label(pid)}」的一键部署脚本到剪贴板！\n"
            f"Token 预览：{redact_bridge_token(tok)}",
        )

    def on_delete_selected(self):
        pid = self._selected_pack_id()
        if not pid:
            return
        pack = self.pool.get_engine_pack(pid, include_workflow=False)
        if not pack or pack.get("is_builtin"):
            QMessageBox.warning(self, "无法删除", "内置引擎包不可删除。")
            return
        if QMessageBox.question(self, "确认删除", f"确定删除自定义引擎包「{pack.get('name', pid)}」吗？\n引用它的节点将自动切回默认 r2v_bf16。") != QMessageBox.StandardButton.Yes:
            return
        self.pool.delete_custom_engine_pack(pid)
        self.refresh_table()
