# -*- coding: utf-8 -*-
"""
📋 全局持久化「剪辑通用要求」数据模型

持久化路径：%APPDATA%\\Flow口播工具\\story_global_edit_rules.json（与安装目录隔离，软件升级永不覆盖丢失）。
供 GUI「📋 剪辑通用要求」弹窗、AI 极速剪辑引擎及 FlowCue MCP 工具共同读写。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

GLOBAL_EDIT_RULES_FILENAME = "story_global_edit_rules.json"

DEFAULT_GENERAL_INSTRUCTIONS_LIST = [
    "剪辑时自动识别并处理明显穿帮镜头（不影响剧情的直接裁除，会影响剧情的优先局部模糊保留连贯性）；",
    "自动合理化相邻片段的首尾衔接（裁除多余静音停顿，首尾做短淡入淡出避免爆音）；",
    "自动对画面中出现的国旗、车牌、中文标牌等敏感/穿帮文字元素进行局部模糊处理；",
    "隐性视觉红线：画面中若出现纯黑色、极接近黑色的暗色十字架，或木头十字架在夜景/暗光下明显发黑，严禁仅轻度模糊，必须采用背景贴片或周边墙色融合完全遮挡至不可见、与墙面/背景融为一体（正常光线下明显棕色木头或浅色/金色十字架可正常保留）；",
    "背景音乐严禁全片从头铺到尾，平时日常铺垫与普通对白段落保持无 BGM 留白，仅在四大情绪高潮节点（人物极度悲伤高潮、剧情反转高潮、最凸显温馨感人高潮、特别喜悦高潮）精准切入并柔和淡入淡出；",
    "人物口播说话段落（含结尾口播）绝对禁止添加任何背景音乐，高潮配乐须在口播开口前彻底淡出归零；",
    "高潮背景音乐须轻柔克制，统一按原基准的 60% 音量控制（FFmpeg 线性 volume 限 0.08–0.11、悲伤/温馨高潮 0.08–0.10、峰值硬上限 ≤0.12，绝不压过人声，切勿误填线性 0.60）；",
    "结尾口播及低音量片段自动放大音量，确保整片人声响度一致清晰；",
    "适度提升整片画面色彩饱和度与鲜艳度，保持观感通透自然；",
    "严禁修改或覆盖 videos/ 下的原始分镜素材。",
]

DEFAULT_GENERAL_INSTRUCTIONS_TEXT = "\n".join(DEFAULT_GENERAL_INSTRUCTIONS_LIST)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def get_default_rules_data_dir() -> Path:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return Path(base) / "Flow口播工具"


def get_global_edit_rules_path(data_dir: Path | str | None = None) -> Path:
    root = Path(data_dir) if data_dir else get_default_rules_data_dir()
    return root / GLOBAL_EDIT_RULES_FILENAME


def default_global_edit_rules() -> dict:
    return {
        "version": 1,
        "updated_at": _now_iso(),
        "watermark_enabled": False,
        "watermark_path": "",
        "watermark_opacity": 1.0,
        "auto_lufs_enabled": True,
        "color_enhance_enabled": True,
        "color_saturation": 1.12,
        "color_contrast": 1.04,
        "color_brightness": 0.0,
        "hw_accel_enabled": True,
        "general_instructions": DEFAULT_GENERAL_INSTRUCTIONS_TEXT,
    }


def _clamp_float(value, lo: float, hi: float, default: float) -> float:
    try:
        v = float(value)
        if v != v:  # NaN guard
            return default
        return max(lo, min(hi, v))
    except (TypeError, ValueError):
        return default


def parse_instructions_list(text: str | list | None) -> list[str]:
    if isinstance(text, (list, tuple)):
        return [str(x).strip() for x in text if str(x).strip()]
    raw = str(text or "")
    return [ln.strip() for ln in raw.splitlines() if ln.strip()]


def normalize_global_edit_rules(data: dict | None) -> dict:
    base = default_global_edit_rules()
    if not isinstance(data, dict):
        return base

    base["updated_at"] = str(data.get("updated_at") or base["updated_at"])
    base["watermark_enabled"] = bool(data.get("watermark_enabled", base["watermark_enabled"]))
    base["watermark_path"] = str(data.get("watermark_path") or "").strip()
    base["watermark_opacity"] = round(
        _clamp_float(data.get("watermark_opacity", base["watermark_opacity"]), 0.05, 1.0, 1.0),
        2,
    )
    base["auto_lufs_enabled"] = bool(data.get("auto_lufs_enabled", base["auto_lufs_enabled"]))
    base["color_enhance_enabled"] = bool(data.get("color_enhance_enabled", base["color_enhance_enabled"]))
    base["color_saturation"] = round(
        _clamp_float(data.get("color_saturation", base["color_saturation"]), 0.5, 2.0, 1.12),
        2,
    )
    base["color_contrast"] = round(
        _clamp_float(data.get("color_contrast", base["color_contrast"]), 0.5, 2.0, 1.04),
        2,
    )
    base["color_brightness"] = round(
        _clamp_float(data.get("color_brightness", base["color_brightness"]), -0.3, 0.3, 0.0),
        2,
    )
    base["hw_accel_enabled"] = bool(data.get("hw_accel_enabled", base["hw_accel_enabled"]))

    if "general_instructions" in data and data["general_instructions"] is not None:
        raw_ins = data["general_instructions"]
        if isinstance(raw_ins, (list, tuple)):
            base["general_instructions"] = "\n".join(str(x).strip() for x in raw_ins if str(x).strip())
        else:
            base["general_instructions"] = str(raw_ins)
    return base


def load_global_edit_rules(data_dir: Path | str | None = None, *, include_meta: bool = False) -> dict:
    """Loads persisted global edit rules; returns pre-populated defaults if file does not exist yet."""
    path = get_global_edit_rules_path(data_dir)
    existed = path.is_file()
    if existed:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            rules = normalize_global_edit_rules(raw)
        except Exception:
            rules = default_global_edit_rules()
    else:
        rules = default_global_edit_rules()

    if include_meta:
        wm_path = rules.get("watermark_path") or ""
        rules = dict(rules)
        rules["rules_list"] = parse_instructions_list(rules.get("general_instructions"))
        rules["watermark_exists"] = bool(wm_path and Path(wm_path).is_file())
        rules["rules_file_path"] = str(path)
        rules["persisted"] = existed
    return rules


def save_global_edit_rules(rules: dict, data_dir: Path | str | None = None) -> tuple[Path, dict]:
    """Atomically persists global edit rules to story_global_edit_rules.json."""
    path = get_global_edit_rules_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = normalize_global_edit_rules(rules)
    normalized["updated_at"] = _now_iso()
    tmp = path.with_name(f".{GLOBAL_EDIT_RULES_FILENAME}.tmp")
    tmp.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path, normalized
