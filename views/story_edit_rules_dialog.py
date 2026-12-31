# -*- coding: utf-8 -*-
"""
📋 全局「剪辑通用要求」设置弹窗

持久保存至：%APPDATA%\\Flow口播工具\\story_global_edit_rules.json（软件升级永不覆盖丢失）。
每次新建 AI 对话通过 FlowCue MCP 读取备注或提交剪辑方案时，均会自动加载并合并执行。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from models.story_edit_rules import (
    default_global_edit_rules,
    get_global_edit_rules_path,
    load_global_edit_rules,
    save_global_edit_rules,
)


class StoryGlobalEditRulesDialog(QDialog):
    """Lightweight dialog to edit & persist global story AI editing rules."""

    def __init__(self, data_dir: Path | str | None = None, parent=None):
        super().__init__(parent)
        self.data_dir = Path(data_dir) if data_dir else None
        self.saved_rules: dict | None = None
        self.setWindowTitle("📋 全局剪辑通用要求（AI 极速剪辑自动合并）")
        self.resize(620, 560)
        self.setMinimumSize(480, 440)
        self._init_ui()
        self._load_into_ui(load_global_edit_rules(self.data_dir))

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        path_str = str(get_global_edit_rules_path(self.data_dir))
        tip = QLabel(
            f"全局剪辑规则持久保存于 <code>{path_str}</code>（软件升级不丢失）。<br>"
            "任何新对话窗口调用 FlowCue MCP 时都会自动读取本页配置 + 单片备注 + 成品复审备注。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet(
            "background-color: #EFF6FF; color: #1E3A8A; border: 1px solid #BFDBFE; "
            "border-radius: 6px; padding: 8px 10px; font-size: 12px;"
        )
        lay.addWidget(tip)

        # 1) Fixed transparent PNG watermark
        wm_box = QGroupBox("🖼️ 顶层固定透明水印 PNG（自动缩放到 1080×1920 顶层叠加）")
        wm_v = QVBoxLayout(wm_box)
        wm_v.setSpacing(6)
        self.chk_watermark = QCheckBox("开启固定透明水印 PNG 叠加")
        wm_v.addWidget(self.chk_watermark)

        wm_row = QHBoxLayout()
        wm_row.setSpacing(6)
        self.txt_watermark_path = QLineEdit()
        self.txt_watermark_path.setReadOnly(True)
        self.txt_watermark_path.setPlaceholderText("请选择本地透明背景 PNG 水印图片...")
        wm_row.addWidget(self.txt_watermark_path, stretch=1)

        self.btn_pick_watermark = QPushButton("📂 选择 PNG")
        self.btn_pick_watermark.setStyleSheet(
            "background-color: #2563EB; color: white; font-weight: bold; padding: 5px 10px; border-radius: 4px;"
        )
        self.btn_pick_watermark.clicked.connect(self._on_pick_watermark)
        wm_row.addWidget(self.btn_pick_watermark)

        self.btn_clear_watermark = QPushButton("🧹 清空")
        self.btn_clear_watermark.setStyleSheet(
            "background-color: #64748B; color: white; font-weight: bold; padding: 5px 8px; border-radius: 4px;"
        )
        self.btn_clear_watermark.clicked.connect(self._on_clear_watermark)
        wm_row.addWidget(self.btn_clear_watermark)
        wm_v.addLayout(wm_row)
        lay.addWidget(wm_box)

        # 2) Engine default switches (Auto-LUFS / Color enhance / HW accel)
        eng_box = QGroupBox("⚡ AI 极速剪辑引擎默认开关")
        eng_v = QVBoxLayout(eng_box)
        eng_v.setSpacing(7)

        self.chk_auto_lufs = QCheckBox("🔊 自动响度均衡（自动检测口播等偏轻片段并提亮至与正片平均响度一致 + alimiter=0.95 防破音）")
        eng_v.addWidget(self.chk_auto_lufs)

        color_row = QHBoxLayout()
        color_row.setSpacing(8)
        self.chk_color_enhance = QCheckBox("🎨 画面色彩增强（鲜艳度/对比度微调）")
        self.chk_color_enhance.toggled.connect(self._sync_color_spin_enabled)
        color_row.addWidget(self.chk_color_enhance)

        color_row.addWidget(QLabel("饱和度:"))
        self.spin_saturation = QDoubleSpinBox()
        self.spin_saturation.setRange(0.50, 2.00)
        self.spin_saturation.setSingleStep(0.02)
        self.spin_saturation.setDecimals(2)
        self.spin_saturation.setFixedWidth(72)
        self.spin_saturation.setToolTip("默认 1.12（1.00 为原片无变化）")
        color_row.addWidget(self.spin_saturation)

        color_row.addWidget(QLabel("对比度:"))
        self.spin_contrast = QDoubleSpinBox()
        self.spin_contrast.setRange(0.50, 2.00)
        self.spin_contrast.setSingleStep(0.02)
        self.spin_contrast.setDecimals(2)
        self.spin_contrast.setFixedWidth(72)
        self.spin_contrast.setToolTip("默认 1.04（1.00 为原片无变化）")
        color_row.addWidget(self.spin_contrast)
        color_row.addStretch(1)
        eng_v.addLayout(color_row)

        self.chk_hw_accel = QCheckBox("🚀 优先硬件加速编码（自动探测 h264_nvenc / h264_qsv / h264_amf，不可用自动降级 libx264）")
        eng_v.addWidget(self.chk_hw_accel)
        lay.addWidget(eng_box)

        # 3) Free-form multiline general instructions
        txt_box = QGroupBox("📝 通用剪辑要求（可自由增删改，每次剪辑自动传给 AI 合并执行）")
        tv = QVBoxLayout(txt_box)
        tv.setSpacing(4)
        self.txt_general_instructions = QTextEdit()
        self.txt_general_instructions.setPlaceholderText("输入长期通用的剪辑要求（每行一条）...")
        tv.addWidget(self.txt_general_instructions, stretch=1)
        lay.addWidget(txt_box, stretch=1)

        # Footer
        foot = QHBoxLayout()
        self.btn_reset_defaults = QPushButton("↺ 恢复默认要求")
        self.btn_reset_defaults.setStyleSheet(
            "background-color: #64748B; color: white; font-weight: bold; padding: 6px 12px; border-radius: 4px;"
        )
        self.btn_reset_defaults.clicked.connect(self._on_reset_defaults)
        foot.addWidget(self.btn_reset_defaults)
        foot.addStretch(1)

        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        foot.addWidget(btn_cancel)

        self.btn_save = QPushButton("💾 保存全局要求")
        self.btn_save.setStyleSheet(
            "background-color: #0D9488; color: white; font-weight: bold; padding: 6px 16px; border-radius: 4px;"
        )
        self.btn_save.clicked.connect(self._on_save)
        foot.addWidget(self.btn_save)
        lay.addLayout(foot)

    def _sync_color_spin_enabled(self, enabled: bool):
        self.spin_saturation.setEnabled(bool(enabled))
        self.spin_contrast.setEnabled(bool(enabled))

    def _load_into_ui(self, rules: dict):
        self.chk_watermark.setChecked(bool(rules.get("watermark_enabled", False)))
        self.txt_watermark_path.setText(str(rules.get("watermark_path") or ""))
        self.chk_auto_lufs.setChecked(bool(rules.get("auto_lufs_enabled", True)))
        color_on = bool(rules.get("color_enhance_enabled", True))
        self.chk_color_enhance.setChecked(color_on)
        self.spin_saturation.setValue(float(rules.get("color_saturation", 1.12)))
        self.spin_contrast.setValue(float(rules.get("color_contrast", 1.04)))
        self._sync_color_spin_enabled(color_on)
        self.chk_hw_accel.setChecked(bool(rules.get("hw_accel_enabled", True)))
        self.txt_general_instructions.setPlainText(str(rules.get("general_instructions") or ""))

    def collect_rules(self) -> dict:
        self.spin_saturation.interpretText()
        self.spin_contrast.interpretText()
        return {
            "watermark_enabled": bool(self.chk_watermark.isChecked()),
            "watermark_path": self.txt_watermark_path.text().strip(),
            "auto_lufs_enabled": bool(self.chk_auto_lufs.isChecked()),
            "color_enhance_enabled": bool(self.chk_color_enhance.isChecked()),
            "color_saturation": round(float(self.spin_saturation.value()), 2),
            "color_contrast": round(float(self.spin_contrast.value()), 2),
            "hw_accel_enabled": bool(self.chk_hw_accel.isChecked()),
            "general_instructions": self.txt_general_instructions.toPlainText().strip(),
        }

    def _on_pick_watermark(self):
        cur = self.txt_watermark_path.text().strip()
        start_dir = str(Path(cur).parent) if cur and Path(cur).parent.is_dir() else ""
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择透明背景水印 PNG 文件",
            start_dir,
            "PNG 透明水印 (*.png);;所有图片 (*.png *.webp *.jpg)",
        )
        if path:
            self.txt_watermark_path.setText(path)
            self.chk_watermark.setChecked(True)

    def _on_clear_watermark(self):
        self.txt_watermark_path.clear()
        self.chk_watermark.setChecked(False)

    def _on_reset_defaults(self):
        self._load_into_ui(default_global_edit_rules())

    def _on_save(self):
        rules = self.collect_rules()
        if rules["watermark_enabled"] and rules["watermark_path"]:
            if not Path(rules["watermark_path"]).is_file():
                QMessageBox.warning(self, "水印路径无效", f"所选水印文件不存在：\n{rules['watermark_path']}")
                return
        _path, normalized = save_global_edit_rules(rules, self.data_dir)
        self.saved_rules = normalized
        self.accept()
