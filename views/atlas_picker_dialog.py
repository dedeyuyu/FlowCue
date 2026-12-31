# -*- coding: utf-8 -*-
"""
创作图鉴项目配方选择器 (AtlasRecipePickerDialog) 与实战一键收藏弹窗 (QuickSaveToAtlasDialog)。
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from models.creative_atlas_model import (
    ATLAS_STAGE_LABELS,
    ATLAS_TARGET_STAGES,
    CreativeAtlasModel,
)
from services.svg_icons import strip_leading_emoji
from services.theme_manager import ThemeManager
from services.theme_tokens import RADII, TYPOGRAPHY, apply_widget_role, get_tokens


def summarize_atlas_recipe(atlas_model: CreativeAtlasModel, recipe: dict | None) -> str:
    if not isinstance(recipe, dict):
        return ""
    mode = str(recipe.get("mode") or "").strip().lower()
    selected_by = str(recipe.get("selected_by") or "").strip().lower()
    try:
        max_cards = max(1, min(5, int(recipe.get("max_cards") or 3)))
    except (TypeError, ValueError):
        max_cards = 3
    ids = [str(x).strip() for x in (recipe.get("card_ids") or []) if str(x).strip()]
    if mode == "none":
        return "暂不使用图鉴配方"
    if mode == "ai_auto" and not ids:
        if selected_by == "ai":
            return "🤖 AI 已评估：本片无需图鉴卡牌"
        return f"🤖 AI 自动按适用场景选卡（最多 {max_cards} 张，省 Token）"
    if not ids:
        return ""
    prefix = "🤖 AI 已选：" if selected_by == "ai" else ""
    if not atlas_model.is_configured():
        return f"{prefix}已选 {len(ids)} 张图鉴卡牌"
    names = []
    for cid in ids[:3]:
        c = atlas_model.resolve_card(cid) if hasattr(atlas_model, "resolve_card") else atlas_model.get_card(cid)
        names.append(c["title"] if c else cid)
    tail = f" 等共 {len(ids)} 张" if len(ids) > 3 else f"（共 {len(ids)} 张）"
    return prefix + "、".join(names) + tail


class AtlasRecipePickerDialog(QDialog):
    """为单个故事项目配置创作图鉴配方：支持 AI 自动按轻量目录选卡（省 Token）、手动勾选或暂不使用。"""

    def __init__(self, atlas_model: CreativeAtlasModel, initial_recipe: dict | None = None, parent=None):
        super().__init__(parent)
        self.atlas_model = atlas_model
        raw_rec = initial_recipe if isinstance(initial_recipe, dict) else {}
        self._selected_ids: set[str] = {str(x).strip() for x in (raw_rec.get("card_ids") or []) if str(x).strip()}
        self._selected_by: str = str(raw_rec.get("selected_by") or "").strip().lower()
        self._selection_reason: str = str(raw_rec.get("selection_reason") or "").strip()
        raw_mode = str(raw_rec.get("mode") or "").strip().lower()
        if raw_mode in ("ai_auto", "manual", "none"):
            self._init_mode = raw_mode
        elif self._selected_ids:
            self._init_mode = "manual"
        else:
            self._init_mode = "ai_auto"
        try:
            self._init_max_cards = max(1, min(5, int(raw_rec.get("max_cards") or 3)))
        except (TypeError, ValueError):
            self._init_max_cards = 3
        self.setWindowTitle("📚 配置本片创作图鉴配方（支持 AI 自动省 Token 选卡）")
        self.setMinimumSize(700, 560)
        self._init_ui()
        self._apply_mode_ui()
        self._refresh_list()

    def _init_ui(self):
        mode = ThemeManager.get_mode()
        t = get_tokens(mode)
        self.setStyleSheet(
            f"""
            /* FlowCue Tokenized */
            QDialog {{ background-color: {t["bg_surface"]}; color: {t["text_primary"]}; }}
            QLabel#picker_hint {{
                background-color: {t["accent_ai_soft"]};
                color: {t["accent_ai_fg"]};
                border: 1px solid {t["border_ai"]};
                border-radius: {RADII["md"]}px;
                padding: 8px 10px;
                font-size: {TYPOGRAPHY["sm"]}px;
            }}
            QLabel#lbl_picker_count {{
                color: {t["accent_ai_fg"]};
                font-weight: 700;
            }}
            """
        )
        root = QVBoxLayout(self)
        root.setSpacing(8)

        hint = QLabel(
            "推荐选「🤖 AI 自动选卡」：AI 只读每张卡牌的标题/标签/适用阶段/一句话摘要（绝不读全部正文），\n"
            "自动挑出最匹配本片的 1~3 张并保存回本片配方供后续步骤复用，既省人工又极省 Token。"
        )
        hint.setObjectName("picker_hint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        mode_bar = QHBoxLayout()
        mode_bar.addWidget(QLabel("使用方式："))
        self.combo_mode = QComboBox()
        self.combo_mode.addItem("🤖 AI 自动按适用场景选卡（省 Token，推荐）", "ai_auto")
        self.combo_mode.addItem("📌 手动勾选固定配方", "manual")
        self.combo_mode.addItem("⏭️ 暂不使用图鉴配方", "none")
        m_idx = self.combo_mode.findData(self._init_mode)
        if m_idx >= 0:
            self.combo_mode.setCurrentIndex(m_idx)
        self.combo_mode.currentIndexChanged.connect(lambda _: self._apply_mode_ui())
        mode_bar.addWidget(self.combo_mode, 1)

        self.lbl_max_cards = QLabel("最多：")
        mode_bar.addWidget(self.lbl_max_cards)
        self.spin_max_cards = QSpinBox()
        self.spin_max_cards.setRange(1, 5)
        self.spin_max_cards.setValue(self._init_max_cards)
        self.spin_max_cards.setSuffix(" 张")
        self.spin_max_cards.setFixedWidth(72)
        self.spin_max_cards.setToolTip("AI 自动选卡上限（推荐 1~3 张，最多 5 张，防止浪费 Token）")
        self.spin_max_cards.valueChanged.connect(lambda _: self._update_count())
        mode_bar.addWidget(self.spin_max_cards)
        root.addLayout(mode_bar)

        self.lbl_ai_banner = QLabel("")
        self.lbl_ai_banner.setWordWrap(True)
        self.lbl_ai_banner.setStyleSheet(
            f"background-color: {t['bg_card']}; border: 1px solid {t['border_default']}; "
            f"border-radius: {RADII['md']}px; padding: 6px 10px; font-size: {TYPOGRAPHY['sm']}px;"
        )
        root.addWidget(self.lbl_ai_banner)

        filter_bar = QHBoxLayout()
        self.combo_cat = QComboBox()
        self.combo_cat.addItem("全部分类", "")
        for cat in self.atlas_model.list_categories():
            self.combo_cat.addItem(strip_leading_emoji(cat["name"]), cat["id"])
        self.combo_cat.currentIndexChanged.connect(lambda _: self._refresh_list())
        filter_bar.addWidget(self.combo_cat)

        self.edt_search = QLineEdit()
        self.edt_search.setPlaceholderText("搜索标题 / CLI 别名 #alias / 标签 / 摘要...")
        self.edt_search.textChanged.connect(lambda _: self._refresh_list())
        filter_bar.addWidget(self.edt_search, stretch=1)

        self.chk_pinned_only = QCheckBox("仅看 AI 首选")
        self.chk_pinned_only.toggled.connect(lambda _: self._refresh_list())
        filter_bar.addWidget(self.chk_pinned_only)

        self.lbl_count = QLabel("已选：0 张")
        self.lbl_count.setObjectName("lbl_picker_count")
        filter_bar.addWidget(self.lbl_count)
        root.addLayout(filter_bar)

        self.list_cards = QListWidget()
        self.list_cards.itemChanged.connect(self._on_item_changed)
        self.list_cards.currentItemChanged.connect(self._on_current_changed)
        root.addWidget(self.list_cards, stretch=2)

        self.txt_preview = QPlainTextEdit()
        self.txt_preview.setReadOnly(True)
        self.txt_preview.setMaximumHeight(130)
        self.txt_preview.setPlaceholderText("选中上方卡牌可预览其核心方法论与提示词骨架...")
        root.addWidget(self.txt_preview, stretch=1)

        foot = QHBoxLayout()
        self.btn_select_pinned = QPushButton("一键勾选 AI 首选")
        apply_widget_role(self.btn_select_pinned, variant="ai", size="sm")
        self.btn_select_pinned.clicked.connect(self._select_all_pinned)
        foot.addWidget(self.btn_select_pinned)

        btn_clear = QPushButton("清空已选")
        apply_widget_role(btn_clear, variant="ghost", size="sm")
        btn_clear.clicked.connect(self._clear_all)
        foot.addWidget(btn_clear)
        foot.addStretch(1)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        foot.addWidget(btns)
        root.addLayout(foot)

    def _refresh_list(self):
        cat_f = str(self.combo_cat.currentData() or "")
        q = self.edt_search.text().strip()
        pinned_only = bool(self.chk_pinned_only.isChecked()) if hasattr(self, "chk_pinned_only") else False
        cards = self.atlas_model.list_cards(category=cat_f, query=q, pinned_only=pinned_only) if self.atlas_model.is_configured() else []
        cat_map = {c["id"]: strip_leading_emoji(c["name"]) for c in self.atlas_model.list_categories()}

        self.list_cards.blockSignals(True)
        self.list_cards.clear()
        for c in cards:
            cid = c["id"]
            stages_str = " / ".join(ATLAS_STAGE_LABELS.get(s, s) for s in (c.get("target_stages") or []))
            tags_str = (" · #" + " #".join(c["tags"])) if c.get("tags") else ""
            star_prefix = "★ " if c.get("pinned") else ""
            alias_s = f" [CLI:#{c['cli_alias']}]" if c.get("cli_alias") else ""
            text = f"{star_prefix}[{cat_map.get(c['category'], c['category'])}] {c['title']}{alias_s}  ({stages_str}){tags_str}"
            it = QListWidgetItem(text)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if cid in self._selected_ids else Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, cid)
            self.list_cards.addItem(it)
        self.list_cards.blockSignals(False)
        self._update_count()

    def _select_all_pinned(self):
        if not self.atlas_model.is_configured():
            return
        for c in self.atlas_model.list_cards(pinned_only=True, limit=50):
            self._selected_ids.add(c["id"])
        self._refresh_list()

    def _on_item_changed(self, item: QListWidgetItem):
        cid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not cid:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._selected_ids.add(cid)
        else:
            self._selected_ids.discard(cid)
        self._update_count()

    def _on_current_changed(self, cur: Optional[QListWidgetItem], _prev):
        if not cur:
            self.txt_preview.clear()
            return
        cid = str(cur.data(Qt.ItemDataRole.UserRole) or "")
        card = self.atlas_model.get_card(cid)
        if not card:
            self.txt_preview.clear()
            return
        lines = [
            f"【摘要】{card.get('summary') or '无'}",
            f"【核心要点】{card.get('core_principles') or '无'}",
            f"【提示词骨架】{card.get('prompt_blueprint') or '无'}",
        ]
        self.txt_preview.setPlainText("\n".join(lines))

    def _clear_all(self):
        self._selected_ids.clear()
        self._selected_by = ""
        self._selection_reason = ""
        self._refresh_list()
        self._apply_mode_ui()

    def _current_mode(self) -> str:
        if not hasattr(self, "combo_mode"):
            return "manual"
        val = str(self.combo_mode.currentData() or "ai_auto").strip().lower()
        return val if val in ("ai_auto", "manual", "none") else "ai_auto"

    def _apply_mode_ui(self):
        mode = self._current_mode()
        is_ai = mode == "ai_auto"
        is_manual = mode == "manual"
        self.lbl_max_cards.setVisible(is_ai)
        self.spin_max_cards.setVisible(is_ai)
        self.combo_cat.setEnabled(is_manual)
        self.edt_search.setEnabled(is_manual)
        self.chk_pinned_only.setEnabled(is_manual)
        self.list_cards.setEnabled(is_manual)
        self.btn_select_pinned.setEnabled(is_manual)
        if is_ai and self._selected_by == "ai" and self._selected_ids:
            rsn = f"（理由：{self._selection_reason}）" if self._selection_reason else ""
            self.lbl_ai_banner.setText(
                f"🤖 AI 已为本片自动选中 {len(self._selected_ids)} 张卡牌{rsn}。如需重新让 AI 挑，点下方「清空已选」。"
            )
            self.lbl_ai_banner.show()
        elif is_ai:
            self.lbl_ai_banner.setText(
                "🤖 执行 AI 步骤时，只会给 AI 看轻量化目录（标题/标签/适用阶段/一句话摘要），挑中后自动保存回本片并复用。"
            )
            self.lbl_ai_banner.show()
        elif mode == "none":
            self.lbl_ai_banner.setText("⏭️ 本项目将跳过图鉴配方注入（零额外图鉴 Token 消耗）。")
            self.lbl_ai_banner.show()
        else:
            self.lbl_ai_banner.hide()
        self._update_count()

    def _update_count(self):
        cnt = len(self._selected_ids)
        if self._current_mode() == "manual" and cnt > 5:
            self.lbl_count.setText(f"已选：{cnt} 张（⚠️ >5张耗Token）")
        elif self._current_mode() == "none":
            self.lbl_count.setText("已禁用")
        elif self._current_mode() == "ai_auto" and cnt == 0:
            self.lbl_count.setText(f"AI 自动 ≤{self.spin_max_cards.value()} 张")
        else:
            self.lbl_count.setText(f"已选：{cnt} 张")

    def recipe(self) -> dict:
        mode = self._current_mode()
        cap = int(self.spin_max_cards.value()) if hasattr(self, "spin_max_cards") else 3
        if mode == "none":
            return {"mode": "none", "card_ids": [], "by_category": {}}
        if mode == "ai_auto":
            if self._selected_by == "ai" and self._selected_ids:
                ordered_ids = sorted(self._selected_ids)
                by_cat: dict[str, list[str]] = {}
                for cid in ordered_ids:
                    c = self.atlas_model.get_card(cid)
                    cat = (c or {}).get("category") or "other"
                    by_cat.setdefault(cat, []).append(cid)
                return {
                    "mode": "ai_auto",
                    "selected_by": "ai",
                    "max_cards": cap,
                    "selection_reason": self._selection_reason,
                    "card_ids": ordered_ids,
                    "by_category": by_cat,
                }
            return {"mode": "ai_auto", "max_cards": cap, "card_ids": [], "by_category": {}}
        ordered_ids = sorted(self._selected_ids)
        by_cat = {}
        for cid in ordered_ids:
            c = self.atlas_model.get_card(cid)
            cat = (c or {}).get("category") or "other"
            by_cat.setdefault(cat, []).append(cid)
        return {"mode": "manual", "selected_by": "user", "card_ids": ordered_ids, "by_category": by_cat}


class QuickSaveToAtlasDialog(QDialog):
    """右键一键收藏实拍好图/好分镜进入创作图鉴的快速建卡弹窗。"""

    def __init__(
        self,
        atlas_model: CreativeAtlasModel,
        *,
        default_title: str = "",
        default_category: str = "image_look",
        default_prompt: str = "",
        media_paths: list[str] | None = None,
        source_project: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self.atlas_model = atlas_model
        self._media_paths = [str(p) for p in (media_paths or []) if p and Path(p).is_file()]
        self._source_project = source_project
        self.saved_card: Optional[dict] = None
        self.setWindowTitle("⭐ 收藏到 📚 创作图鉴")
        self.setMinimumWidth(520)
        self._init_ui(default_title, default_category, default_prompt)

    def _init_ui(self, default_title: str, default_category: str, default_prompt: str):
        lay = QFormLayout(self)
        self.edt_title = QLineEdit(default_title)
        self.edt_title.setPlaceholderText("例如：马德里雨夜霓虹特写 / 教堂圣光反打运镜")
        lay.addRow("卡牌标题：", self.edt_title)

        meta_row = QHBoxLayout()
        self.combo_cat = QComboBox()
        for c in self.atlas_model.list_categories():
            self.combo_cat.addItem(strip_leading_emoji(c["name"]), c["id"])
        idx = self.combo_cat.findData(default_category)
        if idx >= 0:
            self.combo_cat.setCurrentIndex(idx)
        meta_row.addWidget(self.combo_cat, 2)

        self.edt_cli_alias = QLineEdit()
        self.edt_cli_alias.setPlaceholderText("可选 CLI 短别名，如 warm-backlight")
        meta_row.addWidget(self.edt_cli_alias, 2)

        self.chk_pinned = QCheckBox("设为 AI 首选")
        meta_row.addWidget(self.chk_pinned)
        lay.addRow("板块与 CLI：", meta_row)

        self.edt_tags = QLineEdit()
        self.edt_tags.setPlaceholderText("逗号分隔，如：逆光, 悬疑开场, 实拍特写")
        lay.addRow("风格标签：", self.edt_tags)

        stage_row = QHBoxLayout()
        self._stage_chks: dict[str, QCheckBox] = {}
        for st in ATLAS_TARGET_STAGES:
            cb = QCheckBox(ATLAS_STAGE_LABELS.get(st, st))
            if st in ("assets", "keyframes", "video_prompt"):
                cb.setChecked(True)
            self._stage_chks[st] = cb
            stage_row.addWidget(cb)
        lay.addRow("适用阶段：", stage_row)

        self.edt_summary = QLineEdit()
        self.edt_summary.setPlaceholderText("一句话说明为什么这张图/镜头值得复用...")
        lay.addRow("效果亮点：", self.edt_summary)

        self.txt_principles = QPlainTextEdit()
        self.txt_principles.setMaximumHeight(90)
        self.txt_principles.setPlaceholderText("总结给 AI 的核心指导原则（机位、光影、节奏、人物动作等）...")
        lay.addRow("AI 核心原则：", self.txt_principles)

        self.txt_blueprint = QPlainTextEdit(default_prompt)
        self.txt_blueprint.setMaximumHeight(110)
        lay.addRow("提示词参考：", self.txt_blueprint)

        media_lbl = QLabel(f"将自动复制附带 {len(self._media_paths)} 个本地参考文件至图鉴自包含目录" if self._media_paths else "无附带媒体文件")
        lay.addRow("参考素材：", media_lbl)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._on_save)
        btns.rejected.connect(self.reject)
        lay.addRow(btns)

    def _on_save(self):
        title = self.edt_title.text().strip()
        if not title:
            QMessageBox.warning(self, "提示", "请填写卡牌标题。")
            return
        if not self.atlas_model.is_configured():
            QMessageBox.warning(self, "尚未配置图鉴路径", "请先在「⚙️ 统一设置 -> 📁 目录路径」配置「📚 创作图鉴存储目录」。")
            return
        stages = [st for st, cb in self._stage_chks.items() if cb.isChecked()]
        tags = [t.strip() for t in self.edt_tags.text().replace("，", ",").split(",") if t.strip()]
        alias = self.edt_cli_alias.text().strip().lstrip("#") if hasattr(self, "edt_cli_alias") else ""
        pinned = bool(self.chk_pinned.isChecked()) if hasattr(self, "chk_pinned") else False
        card = self.atlas_model.save_card(
            {
                "title": title,
                "category": str(self.combo_cat.currentData() or "image_look"),
                "tags": tags,
                "target_stages": stages,
                "summary": self.edt_summary.text().strip() or title,
                "core_principles": self.txt_principles.toPlainText().strip() or self.edt_summary.text().strip(),
                "prompt_blueprint": self.txt_blueprint.toPlainText().strip(),
                "source_project": self._source_project,
                "cli_alias": alias,
                "pinned": pinned,
            },
            attach_media_paths=self._media_paths,
        )
        self.saved_card = card
        self.accept()
