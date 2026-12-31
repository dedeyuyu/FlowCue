# -*- coding: utf-8 -*-
"""
步骤 6「🤖 AI编排视频」视频引擎与分流策略选择弹窗 (StoryVideoStrategyDialog)。

置顶 3 种主力编排模式：
  1. muse_only：全片仅用 Muse（10~30s · 插件托管直存）
  2. muse_primary：Muse 为主（10~30s · 插件托管），Flow 为辅（默认）
  3. flow_muse_primary：Flow 为主，Muse 为辅（10~30s · 插件托管）

其余历史/兼容模式（PixVerse / Dola / Colab H3 / RunningHub / 旧版 Flow+H3）全部保留，
默认折叠在弹窗底部「展开其他/历史模式」区域（若当前项目已选旧模式则自动展开）。
"""
from __future__ import annotations

import importlib.util

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

PRIMARY_STRATEGY_KEYS = ("muse_only", "muse_primary", "flow_muse_primary")

STRATEGY_MODES = [
    (
        "muse_only",
        "🎨 全片仅用 Muse（10~30s · 绿幕资产直出 / 插件全自动托管）",
        "全片正片剧情与结尾口播全部交由 Muse 生成（支持 10~30s，主力控在 10~20s 防穿帮，少量连续段可至 30s；不限参考图张数，主力绿幕资产直出并按需补挂少数说明性关键帧；双速分层节奏）。"
        "编排完成后直接在「多引擎托管」启动 Muse 插件全自动托管，支持单号连刷至冷却自动换号，视频直存项目目录免归位。",
    ),
    (
        "muse_primary",
        "🎨 Muse 为主（10~30s · 资产直出 / 插件托管），🌊 Flow 为辅（推荐）",
        "正片主力剧情及所有含小孩（含硬性需要小孩出镜的口播）、血腥、强冲突/易触发 Flow 审核的镜头全部交由 Muse（10~30s 推荐 ≤20s，不限图数，支持绿幕资产直出 + 少数刚需关键帧，走 Muse 插件全自动托管直存免归位）；"
        "【方案 B 铁律】所有纯成人正面口播（结尾/过渡/祷告/祝福/CTA，画面无小孩）100% 强制归 Flow Omni 1.2（首尾帧单 K1 首帧，严禁派给 Muse；K1 优先纯成人单独出镜），Flow 也可按需分担少量纯成人稳态剧情段（≤13s 免费号保护），两边可并行刷片。",
    ),
    (
        "flow_muse_primary",
        "🌊 Flow 为主，🎨 Muse 为辅（10~30s · 插件托管）",
        "纯成人、无血腥/无敏感冲突的常规剧情、情感对话与口播优先由 Flow Omni 1.2 生成（≤10 图，免费号 ≤13s）；"
        "所有含小孩、血腥、高敏审核严的镜头（以及 Flow 刷失败的片段）统一转派 Muse（10~30s 推荐 ≤20s，不限图数，走 Muse 插件全自动托管直存免归位）兜底。",
    ),
    (
        "pixverse_primary",
        "🎞️ PixVerse V6 为主（4s 参考模式），Flow Omni 1.2 为辅",
        "正片剧情主力使用 PixVerse V6「参考模式 (@image1..@imageN)」（540P·4s·含音频=30积分/天，单段描述词严禁超 5000 字符，含小孩与高敏动作亦可直接承接）；"
        "结尾纯成人口播走 Flow 首尾帧单首帧（10s），少量纯成人稳态对话/慢情绪段可选 Flow Omni 1.2 辅助，后期合并自动对齐 720×1280。",
    ),
    (
        "pixverse_only",
        "🎞️ 全片仅用 PixVerse V6（参考模式 · 540P · 4s · 30积分/天）",
        "全片均按 ≤4s 短平快节拍拆段，强制使用 PixVerse V6「参考模式 (@image1..@imageN)」生成（540P·4s·含音频=30积分，每号每天免费1条，单段描述词严禁超 5000 字符），后期合并自动对齐 720×1280。",
    ),
    (
        "dola_primary",
        "🌱 Dola Seedance 2.0 为主（10s 资产图直出），PixVerse / Colab H3 / Flow 为辅",
        "温和叙事/神迹揭示/情绪对话直走 Dola Seedance 2.0（4~10s，直吃 Batch 1 绿幕四宫格+空景+道具 ≤25 张，7天冷却 1 次）；"
        "涉及暴力霸凌/羞辱/未成年人受伤/偷盗/车祸/血腥/烟酒武器赌博等高敏场景自动切给兜底引擎（默认 PixVerse 4s），结尾纯成人口播走 Flow 首尾帧。",
    ),
    (
        "multi_channel_smart",
        "🤖 全引擎智能混配（Dola 10s + PixVerse 4s + Colab H3 + Flow）",
        "温和 6~10s 叙事用 Dola 资产图直出；高敏激烈冲突用 PixVerse (4s) 或 Colab H3；纯成人微表情与结尾口播用 Flow Omni 1.2，最大化多号免费算力。",
    ),
    (
        "flow_only",
        "🌊 全片仅用 Flow Omni 1.2",
        "正片剧情使用 Omni 1.2 素材模式（≤10 张参考图，按剧情 3~13s），结尾纯成人口播使用 Flow 首尾帧单首帧。",
    ),
    (
        "flow_primary",
        "🌊 Omni 1.2 为主，H3 为辅（历史）",
        "人物情感/对话/常规走动/低穿帮剧情优先用 Flow Omni 1.2（≤10 图），仅含小孩或强冲击力高动态画面转 H3。",
    ),
    (
        "h3_primary",
        "⚡ H3 为主，Omni 1.2 为辅（历史）",
        "正片剧情默认由 H3 主力生成（Colab H3 推荐 6~10s，RunningHub 备用 8~15s），结尾纯成人口播及少量纯成人稳态过场由 Flow Omni 1.2 承担。",
    ),
    (
        "h3_only",
        "⚡ 全片仅用 H3（历史）",
        "全片正片剧情与结尾口播全部交由 H3 生成（Colab H3 按剧情 6~10s；适合全含小孩或统一 H3 质感项目）。",
    ),
    (
        "smart_hybrid",
        "🎯 按角色与画面冲击力智能混合分流（历史 · Flow+H3）",
        "按画面表现力与角色自动分流：含小孩、画面冲击力极强/高动态/神迹特效 → H3（Colab 6~10s）；"
        "纯成人情感宣泄、神态流露、对话、简单走动、低穿帮稳态剧情与结尾口播 → Flow Omni 1.2。",
    ),
]


def _default_colab_available() -> bool:
    try:
        return importlib.util.find_spec("services.colab_h3_scheduler") is not None
    except Exception:
        return False


def _clamp_colab_max_duration(raw_val) -> int:
    try:
        val = int(round(float(raw_val)))
    except (TypeError, ValueError):
        return 10
    return max(6, min(15, val))


def normalize_strategy_dict(raw: dict | None) -> dict:
    """规范化步骤 6 策略配置字典，保证字段齐全与默认值有效。"""
    src = dict(raw or {}) if isinstance(raw, dict) else {}
    valid_modes = {m[0] for m in STRATEGY_MODES}
    mode = str(src.get("mode") or "muse_primary").strip()
    if mode not in valid_modes:
        mode = "muse_primary"

    h3_backend = str(src.get("h3_backend") or "colab_h3").strip().lower()
    if h3_backend not in ("runninghub", "colab_h3"):
        h3_backend = "colab_h3"

    colab_h3_mode = str(src.get("colab_h3_mode") or "R2VA_MULTI_REF").strip().upper()
    if colab_h3_mode not in ("R2VA_MULTI_REF", "FL2VA_FRAMES"):
        colab_h3_mode = "R2VA_MULTI_REF"

    colab_max_duration = _clamp_colab_max_duration(src.get("colab_max_duration", 10))
    force_child_h3 = bool(src.get("force_child_h3", True))
    free_guard = bool(src.get("free_account_50pt_guard", True))
    dola_fb = str(src.get("dola_fallback_engine") or "pixverse").strip().lower()
    if dola_fb not in ("pixverse", "colab_h3", "flow"):
        dola_fb = "pixverse"
    dola_inp = str(src.get("dola_input_source") or "assets").strip().lower()
    if dola_inp not in ("assets", "keyframes"):
        dola_inp = "assets"
    dola_pol = str(src.get("dola_keyframe_policy") or "full_keyframes").strip().lower()
    if dola_pol not in ("full_keyframes", "selective_keyframes"):
        dola_pol = "full_keyframes"
    return {
        "mode": mode,
        "h3_backend": h3_backend,
        "colab_h3_mode": colab_h3_mode,
        "colab_max_duration": colab_max_duration,
        "force_child_h3": force_child_h3,
        "free_account_50pt_guard": free_guard,
        "dola_fallback_engine": dola_fb,
        "dola_input_source": dola_inp,
        "dola_keyframe_policy": dola_pol,
    }


def strategy_needs_h3(strategy: dict | None) -> bool:
    cfg = normalize_strategy_dict(strategy)
    if cfg["mode"] in ("muse_only", "muse_primary", "flow_muse_primary", "pixverse_only", "pixverse_primary"):
        return False
    if cfg["mode"] == "dola_primary":
        return cfg["dola_fallback_engine"] == "colab_h3" or bool(cfg["force_child_h3"])
    if cfg["mode"] == "multi_channel_smart":
        return True
    return cfg["mode"] != "flow_only" or bool(cfg["force_child_h3"])


def format_strategy_summary(strategy: dict | None) -> str:
    cfg = normalize_strategy_dict(strategy)
    mode_lbl = dict((m[0], m[1]) for m in STRATEGY_MODES).get(cfg["mode"], cfg["mode"])
    parts = [mode_lbl]
    if cfg["mode"] in ("dola_primary", "multi_channel_smart"):
        fb_lbl = {"pixverse": "PixVerse 4s", "colab_h3": "Colab H3", "flow": "Flow"}.get(cfg["dola_fallback_engine"], cfg["dola_fallback_engine"])
        pol_lbl = "方案A(全量关键帧)" if cfg["dola_keyframe_policy"] == "full_keyframes" else "方案B(省图跳过温和关键帧)"
        parts.append(f"高敏兜底: {fb_lbl} · {pol_lbl}")
    if strategy_needs_h3(cfg):
        if cfg["h3_backend"] == "colab_h3":
            sub = "R2VA多图" if cfg["colab_h3_mode"] == "R2VA_MULTI_REF" else "FL2VA首尾帧"
            parts.append(f"H3通道: ☁️ Colab H3 ({sub} · ≤{cfg['colab_max_duration']}s)")
        else:
            parts.append("H3通道: ⚡ RunningHub H3 (历史兼容)")
    if cfg["mode"] == "muse_only":
        parts.append("🎨 10~30s(推荐≤20s) · 不限图 · Muse 插件托管直存")
    elif cfg["mode"] in ("muse_primary", "flow_muse_primary"):
        parts.append("🎨 Muse 10~30s · 插件托管直存")
        parts.append("👶 含小孩/血腥/敏感留Muse避Flow" if cfg["force_child_h3"] else "含小孩不强转")
        parts.append("💰 Flow≤13s(48分/免费号)" if cfg["free_account_50pt_guard"] else "💳 Flow≤15s(60分/付费号)")
    elif cfg["mode"] == "pixverse_only":
        parts.append("🎞️ 参考模式 540P·4s·30分/天")
    elif cfg["mode"] == "pixverse_primary":
        parts.append("🎞️ 参考模式 540P·4s·30分/天")
        parts.append("👶 含小孩留PixVerse避Flow" if cfg["force_child_h3"] else "含小孩不强转")
        parts.append("💰 Flow≤13s(48分/免费号)" if cfg["free_account_50pt_guard"] else "💳 Flow≤15s(60分/付费号)")
    else:
        parts.append("👶 含小孩转H3" if cfg["force_child_h3"] else "含小孩不强转")
        if cfg["mode"] != "h3_only":
            parts.append("💰 Flow≤13s(48分/免费号)" if cfg["free_account_50pt_guard"] else "💳 Flow≤15s(60分/付费号)")
    return " ｜ ".join(parts)


class StoryVideoStrategyDialog(QDialog):
    """步骤 6「🤖 AI编排视频」策略弹窗：选择 Omni 1.2 / H3 主副方案、H3 通道与 50 积分护栏。"""

    def __init__(
        self,
        *,
        project_names: list[str] | None = None,
        initial_strategy: dict | None = None,
        colab_enabled: bool | None = None,
        atlas_summary_text: str = "",
        on_pick_atlas_recipe=None,
        orchestrate_source: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self._projects = list(project_names or [])
        self._init_cfg = normalize_strategy_dict(initial_strategy)
        self._colab_enabled = _default_colab_available() if colab_enabled is None else bool(colab_enabled)
        self._on_pick_atlas_recipe = on_pick_atlas_recipe
        self._atlas_summary_text = str(atlas_summary_text or "").strip()
        self._orchestrate_source = str(orchestrate_source or "").strip().lower()

        if not self._colab_enabled and self._init_cfg["h3_backend"] == "colab_h3":
            self._init_cfg["h3_backend"] = "runninghub"

        if self._orchestrate_source == "assets":
            self.setWindowTitle("🎬 步骤 6 · 视频引擎与分流策略设置（绿幕/资产图直排）")
        elif self._orchestrate_source == "keyframes":
            self.setWindowTitle("🎬 步骤 6 · 视频引擎与分流策略设置（剧情关键帧编排）")
        else:
            self.setWindowTitle("🎬 步骤 6 · 视频引擎与分流策略设置")
        self.setMinimumWidth(650)
        self.resize(690, 740)
        self._init_ui()
        self._apply_initial()
        self._refresh_conditional_ui()

    def _init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(8)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body_widget = QWidget()
        root = QVBoxLayout(body_widget)
        root.setContentsMargins(2, 2, 6, 2)
        root.setSpacing(8)

        target_txt = (
            f"当前即将编排 <b>{len(self._projects)}</b> 个项目：{', '.join(self._projects[:3])}"
            + (f" 等共 {len(self._projects)} 个" if len(self._projects) > 3 else "")
            if self._projects
            else "配置步骤 6「AI 编排故事视频」的模型分配策略"
        )
        if self._orchestrate_source == "assets":
            source_line = (
                "<b>🟢 当前模式：绿幕/资产图直排</b> — 直接使用 <code>02_资产库_Batch1</code> 绿幕/资产图编排视频，"
                "<b>无需生成或等待剧情关键帧</b>。<br>"
            )
        elif self._orchestrate_source == "keyframes":
            source_line = (
                "<b>🎬 当前模式：剧情关键帧编排</b> — 使用 <code>03_剧情关键帧_Batch2</code> 已生成关键帧及资产参考编排视频。<br>"
            )
        else:
            source_line = ""
        banner = QLabel(
            f"{target_txt}<br>"
            f"{source_line}"
            "<b>Muse 插件全自动托管</b>：支持 <b>10~30s</b>（主力控在 <b>10~20s</b> 防穿帮，少量可至 30s），<b>不限参考图数量</b>（按情节需要上传绿幕资产与少数说明性关键帧），采用双速分层节奏，编排后直接在「多引擎托管」一键启动多号轮转自动换号，视频直存项目目录免归位。<br>"
            "<b>Omni 1.2 阶梯积分</b>：3~10s 3分/秒，11s=36，12s=42，13s=48（免费号 50 分上限 <b>13s</b>），14s=54，15s=60。"
        )
        banner.setWordWrap(True)
        banner.setStyleSheet(
            "background: #EFF6FF; color: #1E3A8A; border: 1px solid #BFDBFE; "
            "border-radius: 6px; padding: 8px 10px; font-size: 12px;"
        )
        root.addWidget(banner)

        # 1. 主分配策略（置顶 3 种主力模式，其余旧模式折叠保留在下方）
        grp_mode = QGroupBox("1. 选择主分配策略（单选 · 推荐前 3 种）")
        mode_lay = QVBoxLayout(grp_mode)
        mode_lay.setSpacing(4)
        self.btn_grp_mode = QButtonGroup(self)
        self._mode_radios: dict[str, QRadioButton] = {}

        def _add_mode_item(target_lay: QVBoxLayout, idx: int, m_key: str, m_title: str, m_desc: str, *, is_primary: bool):
            rb = QRadioButton(m_title)
            rb.setStyleSheet("font-weight: bold; font-size: 13px;" if is_primary else "font-weight: 600; font-size: 12px; color: #334155;")
            self.btn_grp_mode.addButton(rb, idx)
            self._mode_radios[m_key] = rb
            target_lay.addWidget(rb)

            lbl = QLabel(m_desc)
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color: #475569; font-size: 11px; margin-left: 22px; margin-bottom: 3px;")
            target_lay.addWidget(lbl)
            rb.toggled.connect(lambda _chk: self._refresh_conditional_ui())

        primary_items = [(i, m) for i, m in enumerate(STRATEGY_MODES) if m[0] in PRIMARY_STRATEGY_KEYS]
        legacy_items = [(i, m) for i, m in enumerate(STRATEGY_MODES) if m[0] not in PRIMARY_STRATEGY_KEYS]

        for idx, (m_key, m_title, m_desc) in primary_items:
            _add_mode_item(mode_lay, idx, m_key, m_title, m_desc, is_primary=True)

        self.btn_toggle_legacy = QPushButton(f"▸ 展开其他/历史模式（共 {len(legacy_items)} 种 · PixVerse / Dola / Colab H3 / RH 等）")
        self.btn_toggle_legacy.setCheckable(True)
        self.btn_toggle_legacy.setFlat(True)
        self.btn_toggle_legacy.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_legacy.setStyleSheet(
            "QPushButton { text-align: left; color: #64748B; font-size: 12px; font-weight: 600; padding: 5px 2px; border-top: 1px dashed #CBD5E1; margin-top: 4px; }"
            "QPushButton:hover { color: #0F172A; }"
        )
        mode_lay.addWidget(self.btn_toggle_legacy)

        self.frame_legacy_modes = QFrame()
        self.frame_legacy_modes.setStyleSheet("QFrame { background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 6px; }")
        legacy_lay = QVBoxLayout(self.frame_legacy_modes)
        legacy_lay.setContentsMargins(8, 6, 8, 6)
        legacy_lay.setSpacing(3)
        for idx, (m_key, m_title, m_desc) in legacy_items:
            _add_mode_item(legacy_lay, idx, m_key, m_title, m_desc, is_primary=False)
        mode_lay.addWidget(self.frame_legacy_modes)

        def _on_toggle_legacy(checked: bool):
            self.frame_legacy_modes.setVisible(checked)
            arrow = "▾ 收起" if checked else "▸ 展开"
            self.btn_toggle_legacy.setText(f"{arrow}其他/历史模式（共 {len(legacy_items)} 种 · PixVerse / Dola / Colab H3 / RH 等）")

        self._on_toggle_legacy = _on_toggle_legacy
        self.btn_toggle_legacy.toggled.connect(_on_toggle_legacy)
        init_is_legacy = self._init_cfg["mode"] not in PRIMARY_STRATEGY_KEYS
        self.btn_toggle_legacy.setChecked(init_is_legacy)
        _on_toggle_legacy(init_is_legacy)
        root.addWidget(grp_mode)

        # 2. 条件联动：H3 调用通道（仅当会用到 H3 时展示）
        self.grp_h3_backend = QGroupBox("2. H3 调用通道（当方案涉及 H3 生成时生效）")
        h3_lay = QVBoxLayout(self.grp_h3_backend)
        h3_lay.setSpacing(6)

        row_h3 = QHBoxLayout()
        row_h3.setSpacing(14)
        self.btn_grp_h3 = QButtonGroup(self)
        self.rb_h3_colab = QRadioButton(
            "☁️ Colab 算力 H3（主力推荐 · 多 Pro/Ultra 账号）"
            if self._colab_enabled
            else "☁️ Colab 算力 H3（阶段二上线后启用）"
        )
        self.rb_h3_colab.setEnabled(self._colab_enabled)
        self.rb_h3_rh = QRadioButton("⚡ RunningHub H3（已停用/历史兼容）")
        self.btn_grp_h3.addButton(self.rb_h3_colab, 1)
        self.btn_grp_h3.addButton(self.rb_h3_rh, 0)
        self.rb_h3_rh.toggled.connect(lambda _c: self._refresh_conditional_ui())
        self.rb_h3_colab.toggled.connect(lambda _c: self._refresh_conditional_ui())
        row_h3.addWidget(self.rb_h3_colab)
        row_h3.addWidget(self.rb_h3_rh)
        row_h3.addStretch(1)
        h3_lay.addLayout(row_h3)

        self.frame_colab_sub = QFrame()
        self.frame_colab_sub.setStyleSheet(
            "QFrame { background: #FFF7ED; border: 1px solid #FED7AA; border-radius: 5px; }"
        )
        colab_sub_v = QVBoxLayout(self.frame_colab_sub)
        colab_sub_v.setContentsMargins(10, 6, 10, 6)
        colab_sub_v.setSpacing(5)

        colab_sub_row1 = QHBoxLayout()
        colab_sub_row1.addWidget(QLabel("☁️ Colab H3 推理模式："))
        self.btn_grp_colab_mode = QButtonGroup(self)
        self.rb_colab_r2v = QRadioButton("多图参考 R2VA（主力推荐，2~4张推荐/≤9张）")
        self.rb_colab_fl2va = QRadioButton("单首尾帧高清 FL2VA（单/双画面与唱歌适用）")
        self.btn_grp_colab_mode.addButton(self.rb_colab_r2v, 0)
        self.btn_grp_colab_mode.addButton(self.rb_colab_fl2va, 1)
        colab_sub_row1.addWidget(self.rb_colab_r2v)
        colab_sub_row1.addWidget(self.rb_colab_fl2va)
        colab_sub_row1.addStretch(1)
        colab_sub_v.addLayout(colab_sub_row1)

        colab_sub_row2 = QHBoxLayout()
        colab_sub_row2.addWidget(QLabel("⏱️ Colab 单段时长上限："))
        self.btn_grp_colab_dur = QButtonGroup(self)
        self.rb_colab_dur_10 = QRadioButton("≤ 10 秒（强烈推荐 · 各显卡更稳定防串行）")
        self.rb_colab_dur_12 = QRadioButton("≤ 12 秒")
        self.rb_colab_dur_15 = QRadioButton("≤ 15 秒（仅高显存 A100/H100 建议）")
        self.btn_grp_colab_dur.addButton(self.rb_colab_dur_10, 10)
        self.btn_grp_colab_dur.addButton(self.rb_colab_dur_12, 12)
        self.btn_grp_colab_dur.addButton(self.rb_colab_dur_15, 15)
        colab_sub_row2.addWidget(self.rb_colab_dur_10)
        colab_sub_row2.addWidget(self.rb_colab_dur_12)
        colab_sub_row2.addWidget(self.rb_colab_dur_15)
        colab_sub_row2.addStretch(1)
        colab_sub_v.addLayout(colab_sub_row2)

        h3_lay.addWidget(self.frame_colab_sub)
        root.addWidget(self.grp_h3_backend)

        # 2.5 条件联动：Dola Seedance 2.0 资产图与风控分流子选项
        self.frame_dola_sub = QFrame()
        self.frame_dola_sub.setStyleSheet(
            "QFrame { background: #ECFDF5; border: 1px solid #A7F3D0; border-radius: 6px; }"
        )
        dola_lay = QVBoxLayout(self.frame_dola_sub)
        dola_lay.setContentsMargins(10, 8, 10, 8)
        dola_lay.setSpacing(6)
        dola_r1 = QHBoxLayout()
        dola_r1.addWidget(QLabel("🌱 Dola 高敏段默认兜底引擎："))
        self.cmb_dola_fallback = QComboBox()
        self.cmb_dola_fallback.addItem("🎞️ PixVerse 4s（默认推荐 · 避免打人/偷钱/车祸在 Dola 被拒）", "pixverse")
        self.cmb_dola_fallback.addItem("☁️ Colab 算力 H3 (6~10s)", "colab_h3")
        self.cmb_dola_fallback.addItem("🌊 Google Flow Omni 1.2 (低敏感纯成人)", "flow")
        self.cmb_dola_fallback.currentIndexChanged.connect(lambda _i: self._refresh_conditional_ui())
        dola_r1.addWidget(self.cmb_dola_fallback, 1)
        dola_lay.addLayout(dola_r1)

        dola_r2 = QHBoxLayout()
        dola_r2.addWidget(QLabel("🖼️ Dola 期间 Batch 2 关键帧策略："))
        self.cmb_dola_keyframe_policy = QComboBox()
        self.cmb_dola_keyframe_policy.addItem(
            "方案 A（账号充足 · 推荐）：全量生成关键帧，Dola 直吃 Batch 1 资产，关键帧兜底",
            "full_keyframes",
        )
        self.cmb_dola_keyframe_policy.addItem(
            "方案 B（账号紧张）：温和 Dola 段跳过 Batch 2 关键帧，仅高敏冲突段与结尾口播生成",
            "selective_keyframes",
        )
        dola_r2.addWidget(self.cmb_dola_keyframe_policy, 1)
        dola_lay.addLayout(dola_r2)
        root.addWidget(self.frame_dola_sub)

        # 3. 安全护栏开关
        grp_guard = QGroupBox("3. 账号额度与内容风控护栏")
        g_lay = QVBoxLayout(grp_guard)
        g_lay.setSpacing(5)

        self.chk_force_child_h3 = QCheckBox(
            "👶 涉及小孩 / 儿童 / 未成年人的分镜，强制改派 H3 生成（推荐开启，最高优先级防风控拦截）"
        )
        self.chk_force_child_h3.toggled.connect(lambda _c: self._refresh_conditional_ui())
        g_lay.addWidget(self.chk_force_child_h3)

        self.chk_free_50pt = QCheckBox(
            "💰 免费号 50 积分保护：Flow 单段时长硬上限 ≤ 13 秒（48 分；取消勾选则允许 14~15s 需付费高积分号）"
        )
        self.chk_free_50pt.toggled.connect(lambda _c: self._refresh_conditional_ui())
        g_lay.addWidget(self.chk_free_50pt)

        self.lbl_guard_hint = QLabel("")
        self.lbl_guard_hint.setWordWrap(True)
        self.lbl_guard_hint.setStyleSheet("font-size: 11px; color: #92400E; padding-left: 4px;")
        g_lay.addWidget(self.lbl_guard_hint)
        root.addWidget(grp_guard)

        # 4. 可选创作图鉴配方挂载区
        self.grp_atlas = QGroupBox("4. 📚 创作图鉴配方（可选）")
        atl_lay = QHBoxLayout(self.grp_atlas)
        self.lbl_atlas_summary = QLabel(self._atlas_summary_text or "未绑定特定图鉴配方")
        self.lbl_atlas_summary.setWordWrap(True)
        self.lbl_atlas_summary.setStyleSheet("font-size: 12px; color: #334155;")
        atl_lay.addWidget(self.lbl_atlas_summary, 1)
        if callable(self._on_pick_atlas_recipe):
            self.btn_pick_atlas = QPushButton("🎯 选择/调整图鉴配方...")
            self.btn_pick_atlas.clicked.connect(self._handle_pick_atlas)
            atl_lay.addWidget(self.btn_pick_atlas)
        self.grp_atlas.setVisible(bool(self._atlas_summary_text or callable(self._on_pick_atlas_recipe)))
        root.addWidget(self.grp_atlas)
        root.addStretch(1)

        scroll.setWidget(body_widget)
        outer.addWidget(scroll, 1)

        # 底部按钮
        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        foot.addWidget(btn_cancel)

        self.btn_confirm = QPushButton("🚀 确认策略并加入 AI 编排队列")
        self.btn_confirm.setStyleSheet(
            "QPushButton { background: #0D9488; color: white; font-weight: bold; padding: 7px 16px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background: #0F766E; }"
        )
        self.btn_confirm.clicked.connect(self.accept)
        foot.addWidget(self.btn_confirm)
        outer.addLayout(foot)

    def _handle_pick_atlas(self):
        if callable(self._on_pick_atlas_recipe):
            new_summary = self._on_pick_atlas_recipe(self)
            if isinstance(new_summary, str) and new_summary.strip():
                self.lbl_atlas_summary.setText(new_summary.strip())

    def _apply_initial(self):
        cfg = self._init_cfg
        rb = self._mode_radios.get(cfg["mode"]) or self._mode_radios["muse_primary"]
        rb.setChecked(True)
        if cfg["h3_backend"] == "colab_h3" and self._colab_enabled:
            self.rb_h3_colab.setChecked(True)
        else:
            self.rb_h3_rh.setChecked(True)
        if cfg["colab_h3_mode"] == "FL2VA_FRAMES":
            self.rb_colab_fl2va.setChecked(True)
        else:
            self.rb_colab_r2v.setChecked(True)
        max_dur = int(cfg.get("colab_max_duration") or 10)
        if max_dur >= 14:
            self.rb_colab_dur_15.setChecked(True)
        elif max_dur >= 11:
            self.rb_colab_dur_12.setChecked(True)
        else:
            self.rb_colab_dur_10.setChecked(True)
        self.chk_force_child_h3.setChecked(bool(cfg["force_child_h3"]))
        self.chk_free_50pt.setChecked(bool(cfg["free_account_50pt_guard"]))
        idx_fb = self.cmb_dola_fallback.findData(cfg.get("dola_fallback_engine", "pixverse"))
        self.cmb_dola_fallback.setCurrentIndex(idx_fb if idx_fb >= 0 else 0)
        idx_pol = self.cmb_dola_keyframe_policy.findData(cfg.get("dola_keyframe_policy", "full_keyframes"))
        self.cmb_dola_keyframe_policy.setCurrentIndex(idx_pol if idx_pol >= 0 else 0)

    def _selected_mode(self) -> str:
        for k, rb in self._mode_radios.items():
            if rb.isChecked():
                return k
        return "muse_primary"

    def _selected_colab_max_duration(self) -> int:
        if self.rb_colab_dur_15.isChecked():
            return 15
        if self.rb_colab_dur_12.isChecked():
            return 12
        return 10

    def _refresh_conditional_ui(self):
        mode = self._selected_mode()
        force_child = self.chk_force_child_h3.isChecked()
        dola_fb = str(self.cmb_dola_fallback.currentData() or "pixverse")
        if mode in ("muse_only", "muse_primary", "flow_muse_primary", "pixverse_only", "pixverse_primary"):
            needs_h3 = False
        elif mode == "dola_primary":
            needs_h3 = (dola_fb == "colab_h3") or force_child
        elif mode == "multi_channel_smart":
            needs_h3 = True
        else:
            needs_h3 = (mode != "flow_only") or force_child
        self.grp_h3_backend.setVisible(needs_h3)

        if mode in ("muse_only", "muse_primary", "flow_muse_primary"):
            self.chk_force_child_h3.setText(
                "👶 含小孩 / 血腥 / 敏感冲突的分镜，严禁派给 Flow，强制留/转给 Muse 生成（推荐开启，最高优先级防审核拦截）"
            )
        elif mode == "pixverse_primary":
            self.chk_force_child_h3.setText(
                "👶 涉及小孩 / 儿童 / 未成年人的分镜，严禁派给 Flow，强制留在 PixVerse V6 生成（推荐开启）"
            )
        else:
            self.chk_force_child_h3.setText(
                "👶 涉及小孩 / 儿童 / 未成年人的分镜，强制改派 H3 生成（推荐开启，最高优先级防风控拦截）"
            )
        self.chk_free_50pt.setVisible(mode not in ("muse_only", "h3_only", "pixverse_only"))

        show_colab_sub = needs_h3 and self.rb_h3_colab.isChecked() and self._colab_enabled
        self.frame_colab_sub.setVisible(show_colab_sub)
        self.frame_dola_sub.setVisible(mode in ("dola_primary", "multi_channel_smart"))

        hints = []
        if mode == "flow_only" and not force_child:
            hints.append("⚠️ 已关闭「含小孩转 H3」兜底，若出现未成年人画面可能触发 Flow 审核拦截。")
        if mode in ("muse_primary", "flow_muse_primary") and not force_child:
            hints.append("⚠️ 已关闭「含小孩/血腥/敏感留 Muse」兜底，Flow 审核较严，请注意避开未成年人与血腥冲突镜头。")
        if mode not in ("h3_only", "muse_only", "pixverse_only") and not self.chk_free_50pt.isChecked():
            hints.append("⚠️ 已放开至 14~15s（54/60 分），免费 50 积分号将无法分配此类超长分段，仅限付费号。")
        if mode == "smart_hybrid":
            hints.append("ℹ️ 智能混合分流已选中：AI 将逐段评估角色年龄与画面动态冲击力自动分配 Flow / H3。")
        if mode == "muse_only":
            hints.append("🎨 全片 Muse（10~30s 主力推荐 ≤20s 防穿帮 · 不限参考图数量）：编排完成后请在「故事视频 → 多引擎托管」选择 Muse分组 启动全自动轮转生成，视频直接落盘项目目录免归位。")
        if mode in ("muse_primary", "flow_muse_primary"):
            hints.append("🎨 Muse 段（10~30s 主力推荐 ≤20s · 不限参考图数量）走 Muse 插件全自动托管（直存免归位）；🌊 Flow 段继续在本地浏览器并行刷片，互不冲突。")
        if mode in ("dola_primary", "multi_channel_smart"):
            hints.append("🌱 Dola 段将直接传入 02_资产库_Batch1/ 绿幕四宫格+空景+道具（≤25图）；审片拦截不消耗7天冷却，高敏动作自动切给兜底引擎。")
        if mode == "pixverse_primary":
            hints.append("🎞️ PixVerse V6 为主（参考模式 540P·4s·30分/天，单段描述词严禁超 5000 字符，含小孩与高敏段留给 PixVerse 避开 Flow）+ 🌊 Flow Omni 1.2 辅助（结尾纯成人口播与稳态对话），后期合并自动对齐 720×1280。")
        if mode == "pixverse_only":
            hints.append("🎞️ PixVerse 严格仅用参考模式 (@image1..@imageN) 生成 540P·4s（30分/天，单段描述词严禁超 5000 字符），后期合并自动对齐 720×1280。")
        self.lbl_guard_hint.setText(" ".join(hints))
        self.lbl_guard_hint.setVisible(bool(hints))

    def values(self) -> dict:
        mode = self._selected_mode()
        h3_backend = "colab_h3" if (self.rb_h3_colab.isChecked() and self._colab_enabled) else "runninghub"
        colab_mode = "FL2VA_FRAMES" if self.rb_colab_fl2va.isChecked() else "R2VA_MULTI_REF"
        return {
            "mode": mode,
            "h3_backend": h3_backend,
            "colab_h3_mode": colab_mode,
            "colab_max_duration": self._selected_colab_max_duration(),
            "force_child_h3": bool(self.chk_force_child_h3.isChecked()),
            "free_account_50pt_guard": bool(self.chk_free_50pt.isChecked()),
            "dola_fallback_engine": str(self.cmb_dola_fallback.currentData() or "pixverse"),
            "dola_input_source": "assets",
            "dola_keyframe_policy": str(self.cmb_dola_keyframe_policy.currentData() or "full_keyframes"),
        }
