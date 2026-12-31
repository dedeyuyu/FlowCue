# -*- coding: utf-8 -*-
"""
🎬 RunningHub 故事视频后期审核、返修与资产修改备注数据模型

持久化格式：<project_dir>/edit_notes.json
导出剪辑/返修指令：<project_dir>/AI后期合成指令.md
导出单项目资产指令：<project_dir>/AI资产修改指令.md
导出批量资产指令：<story_root>/AI批量资产修改指令.md
"""

from __future__ import annotations

from collections import OrderedDict
import copy
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

_EDIT_NOTES_LOCK = threading.RLock()
_EDIT_NOTES_CACHE: OrderedDict[tuple[str, str], tuple[tuple[int, int], dict]] = OrderedDict()
_EDIT_NOTES_CACHE_MAX = 256

EDIT_NOTES_FILENAME = "edit_notes.json"
AI_BRIEF_FILENAME = "AI后期合成指令.md"
AI_BATCH_BRIEF_FILENAME = "AI批量返修与剪辑指令.md"
AI_ASSET_BRIEF_FILENAME = "AI资产修改指令.md"
AI_BATCH_ASSET_BRIEF_FILENAME = "AI批量资产修改指令.md"
REWORK_DIR_NAME = "返修"

NOTE_MODES = ("none", "edit", "rework", "reworked")
BGM_MODES = ("none", "library", "ai_auto_library", "generate", "song_lead")

FINAL_REVIEW_STATUSES = ("pending", "approved", "reedit")
FINAL_REVIEW_STATUS_LABELS = {
    "pending": "⏳ 待验收",
    "approved": "✅ 成品过关",
    "reedit": "🔁 需 AI 重剪",
}

SEGMENT_TAG_COLORS = [
    {"key": "green",  "label": "🟢 绿色", "short": "绿标", "emoji": "🟢", "bg": "#16A34A", "fg": "#FFFFFF", "border": "#15803D"},
    {"key": "yellow", "label": "🟡 黄色", "short": "黄标", "emoji": "🟡", "bg": "#EAB308", "fg": "#422006", "border": "#CA8A04"},
    {"key": "orange", "label": "🟠 橙色", "short": "橙标", "emoji": "🟠", "bg": "#F97316", "fg": "#FFFFFF", "border": "#EA580C"},
    {"key": "purple", "label": "🟣 紫色", "short": "紫标", "emoji": "🟣", "bg": "#9333EA", "fg": "#FFFFFF", "border": "#7E22CE"},
    {"key": "cyan",   "label": "🩵 青色", "short": "青标", "emoji": "🩵", "bg": "#06B6D4", "fg": "#FFFFFF", "border": "#0891B2"},
    {"key": "pink",   "label": "🩷 粉色", "short": "粉标", "emoji": "🩷", "bg": "#EC4899", "fg": "#FFFFFF", "border": "#DB2777"},
]
SEGMENT_TAG_COLOR_MAP = {item["key"]: item for item in SEGMENT_TAG_COLORS}

REVIEW_STATUSES = [
    "待审核",
    "✅ 通过",
    "✂️ 剪辑备注",
    "🔁 需返修",
    "🔄 已返修",
    "✂️ 需精剪",
    "🔁 需重生成",
]

EDIT_ACTION_TYPES = [
    {
        "key": "speed",
        "label": "⏩ 变速 (加速/减速)",
        "short": "变速",
        "color": "#2563EB",
        "default_params": {"speed": 1.25},
        "ai_hint": "使用 FFmpeg setpts / atempo 对指定时间区间做变速处理（注意音画同步与 atempo 范围链式串联）",
    },
    {
        "key": "delete",
        "label": "✂️ 删除 / 裁剪区间",
        "short": "裁剪删除",
        "color": "#DC2626",
        "default_params": {},
        "ai_hint": "将此时间区间从视频与音轨中完整切掉，并保持前后片段平滑衔接",
    },
    {
        "key": "blur",
        "label": "🩹 局部模糊 / 修复画面",
        "short": "模糊修复",
        "color": "#D97706",
        "default_params": {"region": "画面指定局部", "strength": 10},
        "ai_hint": "在指定时间段内对目标局部区域施加柔和遮罩模糊 / 修复（boxblur / delogo 等）以淡化瑕疵",
    },
    {
        "key": "audio",
        "label": "🔊 音频 / 配音 / 音效处理",
        "short": "音频处理",
        "color": "#059669",
        "default_params": {"mode": "保留并规范响度", "volume": 1.0},
        "ai_hint": "在指定时间段按要求保留原声、静音或调整音量与音效叠加",
    },
    {
        "key": "effect",
        "label": "✨ 转场 / 画面效果",
        "short": "画面效果",
        "color": "#7C3AED",
        "default_params": {"effect_type": "交叉淡入淡出", "duration_s": 0.3},
        "ai_hint": "在指定时间段或切点应用画面转场/特写推拉等后期效果",
    },
    {
        "key": "regenerate",
        "label": "🔁 瑕疵记录 (需重生成)",
        "short": "需重生成",
        "color": "#E11D48",
        "default_params": {},
        "ai_hint": "该区间存在较严重生成瑕疵，若无法后期修补需重跑该分镜或替换片段",
    },
    {
        "key": "note",
        "label": "📝 纯备注说明",
        "short": "备注",
        "color": "#475569",
        "default_params": {},
        "ai_hint": "按备注描述理解作者意图并在后期合成中酌情处理",
    },
]

ACTION_INFO_BY_KEY = {item["key"]: item for item in EDIT_ACTION_TYPES}


def _now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def empty_final_review() -> dict:
    return {
        "status": "pending",
        "note": "",
        "updated_at": "",
        "merged_video_path": "",
    }


def normalize_final_review_status(value: str | None) -> str:
    raw = str(value or "").strip().lower()
    if raw in ("approved", "pass", "passed", "ok", "done", "✅ 成品过关", "成品过关", "过关", "通过"):
        return "approved"
    if raw in ("reedit", "re-edit", "rework", "needs_reedit", "reject", "rejected", "🔁 需 ai 重剪", "需 ai 重剪", "需ai重剪", "需重剪", "重剪"):
        return "reedit"
    return "pending"


def normalize_final_review(raw: dict | None) -> dict:
    base = empty_final_review()
    if not isinstance(raw, dict):
        return base
    base["status"] = normalize_final_review_status(raw.get("status"))
    base["note"] = str(raw.get("note") or "").strip()
    base["updated_at"] = str(raw.get("updated_at") or "").strip()
    base["merged_video_path"] = str(raw.get("merged_video_path") or "").replace("\\", "/").strip()
    return base


def default_bgm_config() -> dict:
    return {
        "mode": "none",
        "bgm_path": "",
        "bgm_title": "",
        "bgm_task_id": "",
        "bgm_tracks": [],
        "volume": 0.16,
        "ducking": True,
        "fade_in_s": 0.6,
        "fade_out_s": 1.5,
        "song_start_s": 0.0,
        "song_end_s": None,
        "song_duration_s": 0.0,
        "song_mute_original": True,
        "song_orig_volume": 0.0,
        "song_lyrics": "",
    }


def _normalize_bgm_track_item(
    raw: dict,
    *,
    default_vol: float = 0.16,
    default_fi: float = 0.6,
    default_fo: float = 1.5,
    default_duck: bool = True,
) -> dict | None:
    if not isinstance(raw, dict):
        return None
    act = str(raw.get("act") or "").strip()
    emotion = str(raw.get("emotion") or "").strip()
    seg_range = str(raw.get("segment_range") or "").strip()
    tid = str(raw.get("bgm_task_id") or raw.get("task_id") or "").strip()
    bpath = str(raw.get("bgm_path") or raw.get("path") or "").replace("\\", "/").strip()
    btitle = str(raw.get("bgm_title") or raw.get("title") or "").strip()
    if not any((act, emotion, seg_range, tid, bpath, btitle)):
        return None
    tags_raw = raw.get("tags") or []
    tags = [str(t).strip() for t in tags_raw if str(t).strip()] if isinstance(tags_raw, (list, tuple)) else []

    def _opt_float(val, lo: float, hi: float, digits: int = 2):
        if val is None or val == "":
            return None
        try:
            return round(max(lo, min(hi, float(val))), digits)
        except (TypeError, ValueError):
            return None

    start_s = _opt_float(raw.get("start_s"), 0.0, 7200.0, 2)
    end_s = _opt_float(raw.get("end_s"), 0.0, 7200.0, 2)
    if start_s is not None and end_s is not None and end_s < start_s:
        end_s = start_s
    vol = _opt_float(raw.get("volume"), 0.01, 1.5, 3)
    fi = _opt_float(raw.get("fade_in_s"), 0.0, 5.0, 2)
    fo = _opt_float(raw.get("fade_out_s"), 0.0, 8.0, 2)
    role = str(raw.get("role") or "bgm").strip().lower()
    if role not in ("bgm", "song_lead"):
        role = "bgm"
    replace_orig = bool(raw.get("replace_original_audio", role == "song_lead"))
    orig_vol = _opt_float(raw.get("orig_audio_volume"), 0.0, 1.0, 3)
    loop_default = (role != "song_lead")
    duck_default = False if role == "song_lead" else default_duck
    item = {
        "act": act,
        "emotion": emotion,
        "segment_range": seg_range,
        "bgm_task_id": tid,
        "bgm_path": bpath,
        "bgm_title": btitle,
        "tags": tags,
        "role": role,
        "volume": vol if vol is not None else (1.0 if role == "song_lead" else default_vol),
        "fade_in_s": fi if fi is not None else (0.15 if role == "song_lead" else default_fi),
        "fade_out_s": fo if fo is not None else (0.8 if role == "song_lead" else default_fo),
        "ducking": bool(raw.get("ducking", duck_default)),
        "loop": bool(raw.get("loop", loop_default)),
        "replace_original_audio": replace_orig,
        "orig_audio_volume": orig_vol if orig_vol is not None else 0.0,
    }
    if start_s is not None:
        item["start_s"] = start_s
    if end_s is not None:
        item["end_s"] = end_s
    return item


def normalize_bgm_config(raw: dict | None) -> dict:
    base = default_bgm_config()
    if not isinstance(raw, dict):
        return base
    m = str(raw.get("mode") or "none").strip().lower()
    if m not in BGM_MODES:
        m = "none"
    base["mode"] = m
    base["bgm_path"] = str(raw.get("bgm_path") or "").replace("\\", "/").strip()
    base["bgm_title"] = str(raw.get("bgm_title") or "").strip()
    base["bgm_task_id"] = str(raw.get("bgm_task_id") or "").strip()
    try:
        default_v = 1.0 if m == "song_lead" else 0.16
        base["volume"] = round(max(0.01, min(1.5, float(raw.get("volume", default_v)))), 3)
    except (TypeError, ValueError):
        base["volume"] = 1.0 if m == "song_lead" else 0.16
    base["ducking"] = bool(raw.get("ducking", False if m == "song_lead" else True))
    try:
        base["fade_in_s"] = round(max(0.0, min(5.0, float(raw.get("fade_in_s", 0.15 if m == "song_lead" else 0.6)))), 2)
    except (TypeError, ValueError):
        base["fade_in_s"] = 0.15 if m == "song_lead" else 0.6
    try:
        base["fade_out_s"] = round(max(0.0, min(8.0, float(raw.get("fade_out_s", 0.8 if m == "song_lead" else 1.5)))), 2)
    except (TypeError, ValueError):
        base["fade_out_s"] = 0.8 if m == "song_lead" else 1.5
    try:
        base["song_start_s"] = round(max(0.0, float(raw.get("song_start_s", 0.0) or 0.0)), 3)
    except (TypeError, ValueError):
        base["song_start_s"] = 0.0
    raw_se = raw.get("song_end_s")
    if raw_se not in (None, ""):
        try:
            se_v = round(max(0.0, float(raw_se)), 3)
            base["song_end_s"] = se_v if se_v > base["song_start_s"] else None
        except (TypeError, ValueError):
            base["song_end_s"] = None
    else:
        base["song_end_s"] = None
    try:
        base["song_duration_s"] = round(max(0.0, float(raw.get("song_duration_s", 0.0) or 0.0)), 3)
    except (TypeError, ValueError):
        base["song_duration_s"] = 0.0
    base["song_mute_original"] = bool(raw.get("song_mute_original", True))
    try:
        base["song_orig_volume"] = round(max(0.0, min(1.0, float(raw.get("song_orig_volume", 0.0) or 0.0))), 3)
    except (TypeError, ValueError):
        base["song_orig_volume"] = 0.0
    base["song_lyrics"] = str(raw.get("song_lyrics") or "").strip()

    raw_tracks = raw.get("bgm_tracks")
    tracks: list[dict] = []
    if isinstance(raw_tracks, (list, tuple)):
        for rt in raw_tracks[:8]:
            nt = _normalize_bgm_track_item(
                rt,
                default_vol=base["volume"],
                default_fi=base["fade_in_s"],
                default_fo=base["fade_out_s"],
                default_duck=base["ducking"],
            )
            if nt is not None:
                tracks.append(nt)
    base["bgm_tracks"] = tracks
    if tracks:
        first_ready = next((t for t in tracks if t.get("bgm_path")), None)
        first_any = tracks[0]
        if not base["bgm_path"] and first_ready:
            base["bgm_path"] = first_ready["bgm_path"]
        if not base["bgm_title"]:
            base["bgm_title"] = (first_ready or first_any).get("bgm_title", "")
        if not base["bgm_task_id"]:
            base["bgm_task_id"] = (first_ready or first_any).get("bgm_task_id", "")
    return base


_ORAL_ENG_RE = re.compile(
    r"(?:^|[_\-\s])(oral|outro|ending[_\-\s]?oral|talk[_\-\s]?to[_\-\s]?camera)(?:$|[_\-\s])",
    re.IGNORECASE,
)


def is_oral_story_segment(seg: dict | None) -> bool:
    """判定分镜是否为人物对镜口播 / 结尾口播段（该类段落严禁铺背景音乐且不计入配乐时长预算）。"""
    if not isinstance(seg, dict):
        return False
    if str(seg.get("role") or "").strip().lower() == "oral":
        return True
    parts = [
        str(seg.get("name") or ""),
        str(seg.get("clean_stem") or ""),
        str(seg.get("video_filename") or ""),
    ]
    text = " ".join(p for p in parts if p)
    if not text:
        return False
    for kw in ("结尾口播", "对镜口播", "结尾呼吁", "口播"):
        if kw in text:
            return True
    # 剥离扩展名后再用词边界匹配英文关键词，避免误伤 floral/moral/choral
    stem_text = " ".join(Path(p).stem for p in parts if p)
    return bool(_ORAL_ENG_RE.search(stem_text))


def recommend_bgm_track_budget(
    segments: list[dict] | tuple[dict, ...] | None = None,
    *,
    non_oral_seg_count: int | None = None,
    non_oral_duration_sec: float | None = None,
) -> dict:
    """
    根据故事项目剔除口播段后的正片分镜数与有效时长，计算合理的高潮点缀配乐曲数预算。
    原则：平时日常留白、仅四大情绪高潮节点进曲、口播段零配乐、60% 轻柔音量（0.08~0.11）。
    """
    segs = list(segments or [])
    total_segments = len(segs)
    oral_segments = sum(1 for s in segs if is_oral_story_segment(s))
    calc_non_oral_segs = max(0, total_segments - oral_segments)
    calc_non_oral_dur = 0.0
    for s in segs:
        if not is_oral_story_segment(s):
            try:
                d_val = float(s.get("duration") or 10.0)
            except (TypeError, ValueError):
                d_val = 10.0
            calc_non_oral_dur += max(0.0, d_val)

    eff_non_oral_segs = int(non_oral_seg_count) if non_oral_seg_count is not None else calc_non_oral_segs
    eff_non_oral_dur = float(non_oral_duration_sec) if non_oral_duration_sec is not None else calc_non_oral_dur
    eff_non_oral_segs = max(0, eff_non_oral_segs)
    eff_non_oral_dur = round(max(0.0, eff_non_oral_dur), 1)

    if eff_non_oral_segs == 0 and eff_non_oral_dur <= 0:
        tier = "auto"
        recommended_min, recommended_max, hard_max = 1, 2, 4
        tier_label = "按正片非口播长度自适应（短片 1 首/最多 1~2 首，中片 1~2 首，长片 2~3 首/最多 4 首）"
        count_rule = (
            "先剔除全部口播段后再定曲数：短故事片（非口播 ≤ 5 段或 ≤ 60s）仅选 1 首（最多 1~2 首），"
            "中长故事片（6~10 段且 ≤ 130s）选 1~2 首（最多 3 首），多幕长故事片（≥ 11 段或 > 130s）选 2~3 首（最多 4 首）"
        )
    elif eff_non_oral_segs <= 5 or (0 < eff_non_oral_dur <= 60.0):
        tier = "short"
        if eff_non_oral_segs <= 3 or (0 < eff_non_oral_dur <= 35.0):
            recommended_min, recommended_max, hard_max = 1, 1, 2
            tier_label = "短故事片（建议 1 首，最多 1~2 首）"
            count_rule = "只需挑 1 首最贴合高潮的纯音乐（确有两个强反差高潮最多 1~2 首，严禁硬凑 3~4 首导致碎乱）"
        else:
            recommended_min, recommended_max, hard_max = 1, 2, 2
            tier_label = "短故事片（建议 1~2 首，严禁超过 2 首）"
            count_rule = "建议挑 1~2 首高潮纯音乐（严禁超过 2 首，绝不硬凑 3~4 首）"
    elif eff_non_oral_segs <= 10 and eff_non_oral_dur <= 130.0:
        tier = "medium"
        recommended_min, recommended_max, hard_max = 1, 2, 3
        tier_label = "中长故事片（建议 1~2 首，大转折最多 3 首）"
        count_rule = "建议挑 1~2 首情绪鲜明的高潮纯音乐（剧情有大转折时最多 3 首）"
    else:
        tier = "long"
        recommended_min, recommended_max, hard_max = 2, 3, 4
        tier_label = "多幕长故事片（建议 2~3 首，最多 4 首）"
        count_rule = "按核心情绪转折挑 2~3 首（最多 4 首）纯音乐分幕切入"

    if eff_non_oral_segs > 0 or eff_non_oral_dur > 0:
        scope_desc = f"剔除 {oral_segments} 段口播后，非口播正片约 {eff_non_oral_segs} 段 / {eff_non_oral_dur:.0f}s"
    else:
        scope_desc = "暂未扫描到分镜时长"

    guidance = (
        f"{scope_desc} → {tier_label}：{count_rule}。"
        "平时日常铺垫留白，仅在四大高潮节点（极度悲伤/剧情反转/温馨感人/特别喜悦）切入；"
        "口播段严格零配乐；音量用 60% 轻柔基准（FFmpeg 线性 `0.08~0.11`，硬上限 `<= 0.12`，严禁误写 `0.60`）。"
    )
    return {
        "tier": tier,
        "tier_label": tier_label,
        "total_segments": total_segments,
        "oral_segments": oral_segments,
        "non_oral_segments": eff_non_oral_segs,
        "non_oral_duration_s": eff_non_oral_dur,
        "recommended_min": recommended_min,
        "recommended_max": recommended_max,
        "hard_max": hard_max,
        "guidance": guidance,
    }


def batch_set_projects_bgm_mode(
    project_dirs: list[str | Path],
    mode: str,
    *,
    bgm_path: str = "",
    bgm_title: str = "",
    volume: float | None = None,
    ducking: bool | None = None,
    skip_song_lead: bool = True,
) -> dict:
    """批量统一设置多个故事项目的 bgm_config.mode（默认自动保护 song_lead 唱歌主唱项目）。"""
    m = str(mode or "").strip().lower()
    if m not in BGM_MODES:
        raise ValueError(f"不支持的配乐模式: {mode}（可选: {', '.join(BGM_MODES)}）")

    seen_keys: set[str] = set()
    updated_dirs: list[str] = []
    skipped_song_lead: list[str] = []
    errors: list[str] = []

    for raw_dir in project_dirs or []:
        if not raw_dir:
            continue
        d = Path(raw_dir)
        norm_key = os.path.normcase(str(d.resolve())) if d.exists() else os.path.normcase(str(d))
        if norm_key in seen_keys:
            continue
        seen_keys.add(norm_key)

        if not d.is_dir():
            errors.append(f"目录不存在: {d}")
            continue
        try:
            notes = load_project_edit_notes(d, d.name)
            cur_cfg = normalize_bgm_config(notes.get("bgm_config"))
            if skip_song_lead and cur_cfg.get("mode") == "song_lead" and m != "song_lead":
                skipped_song_lead.append(d.name)
                continue

            new_cfg = dict(cur_cfg)
            new_cfg["mode"] = m
            if m == "library":
                new_cfg["bgm_path"] = str(bgm_path or "").replace("\\", "/").strip()
                new_cfg["bgm_title"] = str(bgm_title or "").strip()
                new_cfg["bgm_task_id"] = ""
                new_cfg["bgm_tracks"] = []
            elif m in ("ai_auto_library", "none"):
                new_cfg["bgm_path"] = ""
                new_cfg["bgm_title"] = ""
                new_cfg["bgm_task_id"] = ""
                new_cfg["bgm_tracks"] = []
            elif m == "generate":
                if cur_cfg.get("mode") != "generate":
                    new_cfg["bgm_path"] = ""
                    new_cfg["bgm_title"] = ""

            if volume is not None:
                new_cfg["volume"] = volume
            elif cur_cfg.get("mode") == "song_lead" and m != "song_lead":
                new_cfg["volume"] = 0.16
                new_cfg["ducking"] = True

            if ducking is not None:
                new_cfg["ducking"] = bool(ducking)

            notes["bgm_config"] = normalize_bgm_config(new_cfg)
            save_project_edit_notes(d, notes)
            updated_dirs.append(str(d.resolve()))
        except Exception as exc:
            errors.append(f"{d.name}: {exc}")

    return {
        "ok": len(errors) == 0,
        "mode": m,
        "updated_dirs": updated_dirs,
        "updated_count": len(updated_dirs),
        "skipped_song_lead": skipped_song_lead,
        "errors": errors,
    }


def empty_edit_notes(project_name: str = "") -> dict:
    return {
        "version": 2,
        "project_name": str(project_name or ""),
        "updated_at": _now_iso(),
        "global_note": "",
        "final_review": empty_final_review(),
        "bgm_config": default_bgm_config(),
        "segments": {},
        "asset_notes": {},
    }


def _normalize_marker(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    action = str(raw.get("action") or "note").strip()
    if action not in ACTION_INFO_BY_KEY:
        action = "note"
    try:
        start_s = round(max(0.0, float(raw.get("start_s", 0.0))), 2)
    except (TypeError, ValueError):
        start_s = 0.0
    try:
        end_s = round(max(start_s, float(raw.get("end_s", start_s))), 2)
    except (TypeError, ValueError):
        end_s = start_s

    raw_params = raw.get("params")
    params = dict(raw_params) if isinstance(raw_params, dict) else {}
    return {
        "id": str(raw.get("id") or f"m_{uuid.uuid4().hex[:8]}").strip(),
        "action": action,
        "start_s": start_s,
        "end_s": end_s,
        "params": params,
        "note": str(raw.get("note") or "").strip(),
        "created_at": str(raw.get("created_at") or _now_iso()),
    }


def _markers_fallback_text(markers: list[dict]) -> str:
    parts = []
    for m in markers:
        t0 = format_sec_precise(m.get("start_s", 0.0))
        t1 = format_sec_precise(m.get("end_s", 0.0))
        info = ACTION_INFO_BY_KEY.get(m.get("action"), ACTION_INFO_BY_KEY["note"])
        note = str(m.get("note") or "").strip()
        parts.append(f"[{t0}~{t1} {info['short']}] {note}".strip())
    return "\n".join(parts)


def _derive_review_status(note_mode: str, current_status: str = "") -> str:
    if note_mode == "rework":
        return "🔁 需返修"
    if note_mode == "reworked":
        return "🔄 已返修"
    if note_mode == "edit":
        return "✂️ 剪辑备注"
    if current_status == "✅ 通过":
        return "✅ 通过"
    return "待审核"


def normalize_edit_notes(data: dict | None, project_name: str = "") -> dict:
    base = empty_edit_notes(project_name)
    if not isinstance(data, dict):
        return base
    base["project_name"] = str(data.get("project_name") or project_name or "")
    base["updated_at"] = str(data.get("updated_at") or _now_iso())
    base["global_note"] = str(data.get("global_note") or "")
    base["final_review"] = normalize_final_review(data.get("final_review"))
    base["bgm_config"] = normalize_bgm_config(data.get("bgm_config"))

    raw_segs = data.get("segments")
    if isinstance(raw_segs, dict):
        for seg_name, seg_val in raw_segs.items():
            if not seg_name or not isinstance(seg_val, dict):
                continue
            status = str(seg_val.get("review_status") or REVIEW_STATUSES[0]).strip()
            if status not in REVIEW_STATUSES:
                status = REVIEW_STATUSES[0]

            markers = []
            for m in (seg_val.get("markers") or []):
                nm = _normalize_marker(m)
                if nm is not None:
                    markers.append(nm)
            markers.sort(key=lambda x: (x["start_s"], x["end_s"], x["id"]))

            legacy_seg_note = str(seg_val.get("segment_note") or "")
            edit_note = str(seg_val.get("edit_note") if "edit_note" in seg_val else "")
            rework_note = str(seg_val.get("rework_note") if "rework_note" in seg_val else "")
            raw_mode = str(seg_val.get("note_mode") or "").strip().lower()

            if raw_mode in NOTE_MODES:
                note_mode = raw_mode
            else:
                if status in ("🔁 需返修", "🔁 需重生成"):
                    note_mode = "rework"
                    if not rework_note.strip() and legacy_seg_note.strip():
                        rework_note = legacy_seg_note
                elif status == "🔄 已返修":
                    note_mode = "reworked"
                    if not rework_note.strip() and legacy_seg_note.strip():
                        rework_note = legacy_seg_note
                elif edit_note.strip() or legacy_seg_note.strip() or markers:
                    note_mode = "edit"
                    if not edit_note.strip():
                        edit_note = legacy_seg_note.strip() or _markers_fallback_text(markers)
                else:
                    note_mode = "none"

            if note_mode == "edit" and not edit_note.strip() and legacy_seg_note.strip():
                edit_note = legacy_seg_note

            raw_tag = str(seg_val.get("tag_color") or "").strip().lower()
            tag_color = raw_tag if raw_tag in SEGMENT_TAG_COLOR_MAP else ""
            synced_seg_note = (rework_note or edit_note) if note_mode in ("rework", "reworked") else edit_note
            norm_seg = {
                "note_mode": note_mode,
                "edit_note": edit_note,
                "rework_note": rework_note,
                "review_status": _derive_review_status(note_mode, status),
                "tag_color": tag_color,
                "segment_note": synced_seg_note,
                "markers": markers,
            }
            reworked_at = str(seg_val.get("reworked_at") or "").strip()
            if reworked_at:
                norm_seg["reworked_at"] = reworked_at
            try:
                pbc = max(0, int(seg_val.get("platform_block_count") or 0))
            except (TypeError, ValueError):
                pbc = 0
            if pbc > 0:
                norm_seg["platform_block_count"] = pbc
            base["segments"][str(seg_name)] = norm_seg

    raw_assets = data.get("asset_notes")
    if isinstance(raw_assets, dict):
        for akey, aval in raw_assets.items():
            if not akey or not isinstance(aval, dict):
                continue
            note_txt = str(aval.get("note") or "").strip()
            if not note_txt:
                continue
            paths = [str(p).replace("\\", "/") for p in (aval.get("paths") or []) if str(p).strip()]
            rel_paths = [str(p).replace("\\", "/") for p in (aval.get("rel_paths") or []) if str(p).strip()]
            segments = [str(s) for s in (aval.get("segments") or []) if str(s).strip()]
            primary = str(aval.get("primary_path") or (paths[0] if paths else "")).replace("\\", "/")
            base["asset_notes"][str(akey)] = {
                "key": str(aval.get("key") or akey),
                "name": str(aval.get("name") or akey),
                "display_name": str(aval.get("display_name") or aval.get("name") or akey),
                "primary_path": primary,
                "paths": paths,
                "rel_paths": rel_paths,
                "segments": segments,
                "note": note_txt,
                "updated_at": str(aval.get("updated_at") or _now_iso()),
            }

    return base


def load_project_edit_notes(proj_dir: str | Path, project_name: str = "") -> dict:
    p = Path(proj_dir) / EDIT_NOTES_FILENAME
    proj_nm = project_name or Path(proj_dir).name
    norm_p = os.path.normcase(str(p))
    cache_key = (norm_p, proj_nm)
    try:
        st = p.stat()
        if not p.is_file():
            raise FileNotFoundError
        sig = (int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), int(st.st_size))
    except OSError:
        with _EDIT_NOTES_LOCK:
            for k in [ck for ck in _EDIT_NOTES_CACHE if ck[0] == norm_p]:
                _EDIT_NOTES_CACHE.pop(k, None)
        return empty_edit_notes(proj_nm)

    with _EDIT_NOTES_LOCK:
        cached = _EDIT_NOTES_CACHE.get(cache_key)
        if cached is not None and cached[0] == sig:
            _EDIT_NOTES_CACHE.move_to_end(cache_key)
            return copy.deepcopy(cached[1])

    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        doc = normalize_edit_notes(raw, proj_nm)
    except Exception:
        return empty_edit_notes(proj_nm)

    with _EDIT_NOTES_LOCK:
        _EDIT_NOTES_CACHE[cache_key] = (sig, copy.deepcopy(doc))
        _EDIT_NOTES_CACHE.move_to_end(cache_key)
        while len(_EDIT_NOTES_CACHE) > _EDIT_NOTES_CACHE_MAX:
            _EDIT_NOTES_CACHE.popitem(last=False)
    return doc


def save_project_edit_notes(proj_dir: str | Path, data: dict) -> Path:
    d = Path(proj_dir)
    with _EDIT_NOTES_LOCK:
        d.mkdir(parents=True, exist_ok=True)
        normalized = normalize_edit_notes(data, project_name=d.name)
        normalized["updated_at"] = _now_iso()
        p = d / EDIT_NOTES_FILENAME
        tmp = d / f".{EDIT_NOTES_FILENAME}.{os.getpid()}.{threading.get_ident()}.tmp"
        tmp.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)
        norm_p = os.path.normcase(str(p))
        for k in [ck for ck in _EDIT_NOTES_CACHE if ck[0] == norm_p]:
            _EDIT_NOTES_CACHE.pop(k, None)
        return p


def get_final_review_state(data: dict | None) -> dict:
    fr = normalize_final_review((data or {}).get("final_review") if isinstance(data, dict) else None)
    st = fr["status"]
    return {
        **fr,
        "status_label": FINAL_REVIEW_STATUS_LABELS.get(st, FINAL_REVIEW_STATUS_LABELS["pending"]),
        "is_approved": st == "approved",
        "needs_reedit": st == "reedit" or (st == "pending" and bool(fr["note"])),
    }


def set_final_review(
    data: dict,
    *,
    status: str | None = None,
    note: str | None = None,
    merged_video_path: str | None = None,
) -> dict:
    fr = normalize_final_review(data.get("final_review"))
    if status is not None:
        fr["status"] = normalize_final_review_status(status)
    if note is not None:
        fr["note"] = str(note).strip()
    if merged_video_path is not None:
        fr["merged_video_path"] = str(merged_video_path or "").replace("\\", "/").strip()
    fr["updated_at"] = _now_iso()
    data["final_review"] = fr
    return fr


def save_project_final_review(
    proj_dir: str | Path,
    *,
    project_name: str = "",
    status: str | None = None,
    note: str | None = None,
    merged_video_path: str | None = None,
) -> tuple[Path, dict]:
    """Safely reloads latest edit_notes.json, updates only final_review, and writes atomically."""
    d = Path(proj_dir)
    notes = load_project_edit_notes(d, project_name or d.name)
    fr = set_final_review(
        notes,
        status=status,
        note=note,
        merged_video_path=merged_video_path,
    )
    out = save_project_edit_notes(d, notes)
    return out, get_final_review_state({"final_review": fr})


def ensure_segment_entry(data: dict, seg_name: str) -> dict:
    segs = data.setdefault("segments", {})
    entry = segs.get(seg_name)
    if not isinstance(entry, dict):
        entry = {
            "note_mode": "none",
            "edit_note": "",
            "rework_note": "",
            "review_status": REVIEW_STATUSES[0],
            "tag_color": "",
            "segment_note": "",
            "markers": [],
        }
        segs[seg_name] = entry
    entry.setdefault("note_mode", "none")
    entry.setdefault("edit_note", "")
    entry.setdefault("rework_note", "")
    entry.setdefault("review_status", REVIEW_STATUSES[0])
    entry.setdefault("tag_color", "")
    entry.setdefault("segment_note", "")
    entry.setdefault("markers", [])
    return entry


def get_segment_note_state(data: dict, seg_name: str) -> dict:
    entry = (data.get("segments") or {}).get(seg_name)
    if not isinstance(entry, dict):
        return {
            "note_mode": "none",
            "edit_note": "",
            "rework_note": "",
            "review_status": REVIEW_STATUSES[0],
            "approved": False,
            "reworked": False,
            "reworked_at": "",
            "tag_color": "",
        }
    mode = str(entry.get("note_mode") or "none").lower()
    if mode not in NOTE_MODES:
        mode = "none"
    rstat = _derive_review_status(mode, str(entry.get("review_status") or ""))
    raw_tag = str(entry.get("tag_color") or "").strip().lower()
    tag_color = raw_tag if raw_tag in SEGMENT_TAG_COLOR_MAP else ""
    return {
        "note_mode": mode,
        "edit_note": str(entry.get("edit_note") or ""),
        "rework_note": str(entry.get("rework_note") or ""),
        "review_status": rstat,
        "approved": (mode == "none" and rstat == "✅ 通过"),
        "reworked": (mode == "reworked"),
        "reworked_at": str(entry.get("reworked_at") or "").strip(),
        "tag_color": tag_color,
    }


def set_segment_note(
    data: dict,
    seg_name: str,
    *,
    note_mode: str | None = None,
    edit_note: str | None = None,
    rework_note: str | None = None,
    review_status: str | None = None,
    tag_color: str | None = None,
) -> dict:
    entry = ensure_segment_entry(data, seg_name)
    if edit_note is not None:
        entry["edit_note"] = str(edit_note)
    if rework_note is not None:
        entry["rework_note"] = str(rework_note)
    if note_mode is not None:
        mode = str(note_mode).strip().lower()
        if mode not in NOTE_MODES:
            mode = "none"
        entry["note_mode"] = mode
    if tag_color is not None:
        tc = str(tag_color).strip().lower()
        entry["tag_color"] = tc if tc in SEGMENT_TAG_COLOR_MAP else ""

    # Auto-collapse empty edit mode to "none"; explicit "rework" stays active until cleared or switched
    if entry["note_mode"] == "edit" and not str(entry.get("edit_note") or "").strip():
        entry["note_mode"] = "none"

    mode = entry["note_mode"]
    if mode == "rework":
        entry.pop("reworked_at", None)
    elif mode == "reworked" and not str(entry.get("reworked_at") or "").strip():
        entry["reworked_at"] = _now_iso()
    elif mode == "none" and review_status == "待审核" and rework_note == "":
        entry.pop("reworked_at", None)
    base_status = str(review_status) if review_status is not None else str(entry.get("review_status", ""))
    entry["review_status"] = _derive_review_status(mode, base_status)
    entry["segment_note"] = (entry["rework_note"] or entry["edit_note"]) if mode in ("rework", "reworked") else entry["edit_note"]
    return entry


def set_segment_approved(data: dict, seg_name: str, approved: bool = True) -> dict:
    """Marks or unmarks a segment as '✅ 通过' (clears active rework/edit mode when approving)."""
    if approved:
        return set_segment_note(
            data,
            seg_name,
            note_mode="none",
            review_status="✅ 通过",
        )
    return set_segment_note(
        data,
        seg_name,
        review_status="待审核",
    )


def set_segment_tag_color(data: dict, seg_name: str, tag_color: str = "") -> dict:
    """Sets or clears a custom color tag on a segment tile (works on both generated & ungenerated clips)."""
    return set_segment_note(data, seg_name, tag_color=tag_color)


def mark_segment_reworked(data: dict, seg_name: str, *, reworked_at: str = "") -> bool:
    """Transitions a segment from active rework ('rework') to 'reworked' ('🔄 已返修'), preserving rework_note."""
    if not isinstance(data, dict) or not seg_name:
        return False
    entry = (data.get("segments") or {}).get(seg_name)
    if not isinstance(entry, dict):
        return False
    mode = str(entry.get("note_mode") or "none").strip().lower()
    rstat = str(entry.get("review_status") or "").strip()
    if mode != "rework" and rstat not in ("🔁 需返修", "🔁 需重生成"):
        return False
    entry["note_mode"] = "reworked"
    entry["review_status"] = "🔄 已返修"
    entry["reworked_at"] = str(reworked_at or _now_iso()).strip()
    entry["segment_note"] = str(entry.get("rework_note") or entry.get("edit_note") or "")
    return True


def mark_project_segment_reworked(
    proj_dir: str | Path,
    seg_name: str,
    project_name: str = "",
    *,
    reworked_at: str = "",
) -> bool:
    """Safely updates edit_notes.json on disk when a reworked segment video is newly downloaded/adopted."""
    sn = str(seg_name or "").strip()
    if not sn:
        return False
    d = Path(proj_dir)
    if not (d / EDIT_NOTES_FILENAME).is_file():
        return False
    with _EDIT_NOTES_LOCK:
        notes = load_project_edit_notes(d, project_name or d.name)
        if not mark_segment_reworked(notes, sn, reworked_at=reworked_at):
            return False
        save_project_edit_notes(d, notes)
        return True


def add_or_update_marker(data: dict, seg_name: str, marker: dict) -> dict:
    """Legacy helper retained for compatibility with older scripts."""
    entry = ensure_segment_entry(data, seg_name)
    nm = _normalize_marker(marker)
    if nm is None:
        raise ValueError("Invalid marker")
    markers = entry["markers"]
    replaced = False
    for i, existing in enumerate(markers):
        if existing.get("id") == nm["id"]:
            markers[i] = nm
            replaced = True
            break
    if not replaced:
        markers.append(nm)
    markers.sort(key=lambda x: (x["start_s"], x["end_s"], x["id"]))
    return nm


def delete_marker(data: dict, seg_name: str, marker_id: str) -> bool:
    entry = (data.get("segments") or {}).get(seg_name)
    if not isinstance(entry, dict):
        return False
    before = len(entry.get("markers") or [])
    entry["markers"] = [m for m in (entry.get("markers") or []) if m.get("id") != marker_id]
    return len(entry["markers"]) < before


def set_segment_review_meta(
    data: dict,
    seg_name: str,
    *,
    review_status: str | None = None,
    segment_note: str | None = None,
) -> dict:
    entry = ensure_segment_entry(data, seg_name)
    if review_status is not None and review_status in REVIEW_STATUSES:
        entry["review_status"] = review_status
        if review_status in ("🔁 需返修", "🔁 需重生成"):
            entry["note_mode"] = "rework"
        elif review_status == "🔄 已返修":
            entry["note_mode"] = "reworked"
            if not str(entry.get("reworked_at") or "").strip():
                entry["reworked_at"] = _now_iso()
        elif review_status in ("✂️ 剪辑备注", "✂️ 需精剪"):
            entry["note_mode"] = "edit"
    if segment_note is not None:
        txt = str(segment_note)
        entry["segment_note"] = txt
        if entry.get("note_mode") == "rework":
            entry["rework_note"] = txt
        else:
            entry["edit_note"] = txt
            if txt.strip():
                entry["note_mode"] = "edit"
    return entry


def count_segment_markers(data: dict, seg_name: str) -> int:
    entry = (data.get("segments") or {}).get(seg_name)
    if not isinstance(entry, dict):
        return 0
    return len(entry.get("markers") or [])


def get_segment_review_status(data: dict, seg_name: str) -> str:
    return get_segment_note_state(data, seg_name)["review_status"]


def set_asset_note(
    data: dict,
    asset_key: str,
    note: str,
    *,
    asset_meta: dict | None = None,
) -> dict | None:
    """Sets or removes an asset modification note under `data['asset_notes']`."""
    notes_map = data.setdefault("asset_notes", {})
    key = str(asset_key or "").strip()
    if not key:
        return None
    cleaned = str(note or "").strip()
    if not cleaned:
        notes_map.pop(key, None)
        return None

    meta = asset_meta if isinstance(asset_meta, dict) else {}
    existing = notes_map.get(key) if isinstance(notes_map.get(key), dict) else {}
    paths = [str(p).replace("\\", "/") for p in (meta.get("paths") or existing.get("paths") or []) if str(p).strip()]
    rel_paths = [str(p).replace("\\", "/") for p in (meta.get("rel_paths") or existing.get("rel_paths") or []) if str(p).strip()]
    segments = [str(s) for s in (meta.get("segments") or existing.get("segments") or []) if str(s).strip()]
    primary = str(meta.get("primary_path") or existing.get("primary_path") or (paths[0] if paths else "")).replace("\\", "/")
    entry = {
        "key": key,
        "name": str(meta.get("name") or existing.get("name") or key),
        "display_name": str(meta.get("display_name") or existing.get("display_name") or meta.get("name") or key),
        "primary_path": primary,
        "paths": paths,
        "rel_paths": rel_paths,
        "segments": segments,
        "note": cleaned,
        "updated_at": _now_iso(),
    }
    notes_map[key] = entry
    return entry


def get_asset_note(data: dict, asset_key: str) -> str:
    entry = (data.get("asset_notes") or {}).get(str(asset_key or ""))
    if not isinstance(entry, dict):
        return ""
    return str(entry.get("note") or "")


def format_sec_precise(sec: float) -> str:
    try:
        v = max(0.0, float(sec))
    except (TypeError, ValueError):
        v = 0.0
    return f"{v:.2f}s"


def format_marker_params_summary(action: str, params: dict | None) -> str:
    p = params if isinstance(params, dict) else {}
    if action == "speed":
        try:
            spd = float(p.get("speed", 1.25))
        except (TypeError, ValueError):
            spd = 1.25
        return f"倍率 {spd:.2f}x"
    if action == "blur":
        region = str(p.get("region") or "局部区域").strip()
        strength = p.get("strength", 10)
        return f"区域={region} | 强度={strength}"
    if action == "audio":
        mode = str(p.get("mode") or "保留并规范响度").strip()
        try:
            vol = float(p.get("volume", 1.0))
        except (TypeError, ValueError):
            vol = 1.0
        return f"{mode} | 音量={vol:.2f}"
    if action == "effect":
        etype = str(p.get("effect_type") or "交叉淡入淡出").strip()
        try:
            dur = float(p.get("duration_s", 0.3))
        except (TypeError, ValueError):
            dur = 0.3
        return f"{etype} | 时长={dur:.2f}s"
    if p:
        return ", ".join(f"{k}={v}" for k, v in p.items())
    return "-"


def get_project_review_summary(proj: dict, notes_data: dict | None = None) -> dict:
    """Computes rework gate status, rework segments, edit segments, and asset notes summary."""
    proj = proj or {}
    proj_dir = Path(proj.get("dir") or ".")
    proj_dir_str = str(proj.get("dir") or "").replace("\\", "/")
    proj_name = str(proj.get("name") or proj_dir.name)
    notes = normalize_edit_notes(
        notes_data if notes_data is not None else load_project_edit_notes(proj_dir, proj_name),
        proj_name,
    )
    rework_dir = (proj_dir / REWORK_DIR_NAME).as_posix()

    rework_segments = []
    reworked_segments = []
    edit_segments = []
    approved_count = 0
    segs = proj.get("segments") or []

    for seg in segs:
        seg_name = str(seg.get("name") or f"segment_{seg.get('index', 0)}")
        idx = int(seg.get("index", 0) or 0)
        st = get_segment_note_state(notes, seg_name)
        mode = st["note_mode"]
        if st.get("approved"):
            approved_count += 1
        video_path = str(seg.get("video_path") or "").replace("\\", "/")
        vid_filename = Path(video_path).name if video_path else str(seg.get("video_filename") or f"{idx:02d}.mp4")
        rework_target = f"{rework_dir}/{vid_filename}" if video_path else ""

        if mode == "rework":
            rework_segments.append({
                "index": idx,
                "name": seg_name,
                "dir": str(seg.get("dir") or "").replace("\\", "/"),
                "duration": seg.get("duration", 10),
                "completed": bool(seg.get("completed")),
                "video_path": video_path,
                "rework_target_path": rework_target,
                "rework_note": st["rework_note"].strip(),
                "prompt_file": str(seg.get("prompt_file") or "").replace("\\", "/"),
                "images": [str(im.get("path") or "").replace("\\", "/") for im in (seg.get("images") or [])],
            })
        elif mode == "reworked":
            reworked_segments.append({
                "index": idx,
                "name": seg_name,
                "dir": str(seg.get("dir") or "").replace("\\", "/"),
                "duration": seg.get("duration", 10),
                "completed": bool(seg.get("completed")),
                "video_path": video_path,
                "rework_note": st["rework_note"].strip(),
                "reworked_at": str(st.get("reworked_at") or "").strip(),
            })
        elif mode == "edit" and st["edit_note"].strip():
            edit_segments.append({
                "index": idx,
                "name": seg_name,
                "dir": str(seg.get("dir") or "").replace("\\", "/"),
                "duration": seg.get("duration", 10),
                "completed": bool(seg.get("completed")),
                "video_path": video_path,
                "edit_note": st["edit_note"].strip(),
            })

    asset_notes_map = notes.get("asset_notes") or {}
    asset_notes_list = list(asset_notes_map.values())
    has_rework = len(rework_segments) > 0
    final_review = get_final_review_state(notes)
    bgm_track_budget = recommend_bgm_track_budget((proj or {}).get("segments") or [])

    return {
        "project_name": proj_name,
        "project_dir": proj_dir_str,
        "rework_dir": rework_dir,
        "has_rework": has_rework,
        "stage": "rework" if has_rework else "edit",
        "can_enter_editing": not has_rework,
        "rework_segments": rework_segments,
        "reworked_segments": reworked_segments,
        "reworked_count": len(reworked_segments),
        "edit_segments": edit_segments,
        "approved_count": approved_count,
        "global_note": str(notes.get("global_note") or "").strip(),
        "final_review": final_review,
        "bgm_config": normalize_bgm_config(notes.get("bgm_config")),
        "bgm_track_budget": bgm_track_budget,
        "asset_notes": asset_notes_list,
        "asset_notes_count": len(asset_notes_list),
        "updated_at": notes.get("updated_at", _now_iso()),
    }


def _format_global_rules_md_lines(global_edit_rules: dict | None) -> list[str]:
    if not isinstance(global_edit_rules, dict):
        return []
    lines = ["## 📋 全局剪辑通用要求（跨项目持久规则）"]
    wm_on = bool(global_edit_rules.get("watermark_enabled"))
    wm_path = str(global_edit_rules.get("watermark_path") or "").strip()
    if wm_on and wm_path:
        lines.append(f"- **顶层透明水印**: 已启用 (`{wm_path}`，自动缩放至 1080×1920 顶层叠加)")
    else:
        lines.append("- **顶层透明水印**: 未启用")
    lines.append(
        f"- **自动响度均衡**: {'✅ 开启（口播等低音量自动拉齐至正片均响 + alimiter=0.95）' if global_edit_rules.get('auto_lufs_enabled', True) else '关闭'}"
    )
    if global_edit_rules.get("color_enhance_enabled", True):
        sat = global_edit_rules.get("color_saturation", 1.12)
        con = global_edit_rules.get("color_contrast", 1.04)
        lines.append(f"- **画面色彩增强**: ✅ 开启（saturation={sat}, contrast={con}）")
    else:
        lines.append("- **画面色彩增强**: 关闭")
    lines.append(
        f"- **硬件加速编码**: {'✅ 优先 GPU（nvenc -> qsv -> amf -> libx264）' if global_edit_rules.get('hw_accel_enabled', True) else '关闭（使用 libx264）'}"
    )
    ins_txt = str(global_edit_rules.get("general_instructions") or "").strip()
    if ins_txt:
        lines.append("- **通用文字要求**:")
        for ln in ins_txt.splitlines():
            ln_c = ln.strip()
            if ln_c:
                lines.append(f"  - {ln_c}")
    lines.append("")
    return lines


def build_ai_edit_brief_markdown(
    proj: dict,
    notes_data: dict | None = None,
    global_edit_rules: dict | None = None,
) -> str:
    proj = proj or {}
    proj_dir = str(proj.get("dir") or "").replace("\\", "/")
    proj_name = str(proj.get("name") or Path(proj_dir or "story").name)
    notes = normalize_edit_notes(
        notes_data if notes_data is not None else load_project_edit_notes(proj.get("dir") or ".", proj_name),
        proj_name,
    )
    summary = get_project_review_summary(proj, notes)
    segs = proj.get("segments") or []
    completed_cnt = sum(1 for s in segs if s.get("completed"))

    if summary["has_rework"]:
        rework_segs = summary["rework_segments"]
        rework_dir = summary["rework_dir"]
        lines = [
            f"# 🔁 AI 分镜返修指令（⛔ 暂禁进入剪辑） — {proj_name}",
            "",
            f"> **⚠️ 返修闸门提示**：本视频共有 **{len(rework_segs)} / {len(segs)}** 个片段被标记为 **【返修】**。"
            "在所有返修片段重新生成并通过审核前，**严禁进入后期剪辑与成片拼接环节**！",
            "",
            f"- **当前任务阶段**: `返修 (REWORK)`（不可剪辑）",
            f"- **项目目录**: `{proj_dir}`",
            f"- **返修隔离目录**: `{rework_dir}`",
            f"- **分镜生成进度**: {completed_cnt}/{len(segs)} 段已有视频",
            f"- **备注更新时间**: {summary['updated_at']}",
            "",
            "## ⚠️ AI 必须按以下顺序执行返修工作流",
            f"1. **创建返修目录**：在当前项目根目录下创建子文件夹 `{rework_dir}`（若不存在）。",
            "2. **移走待返修旧视频**：将下方待返修分镜现有的 `.mp4` 原视频从 `videos/` **移动**到 `返修/` 目录中（不要直接永久删除，以便保留旧版对比）；移走后 FlowCue 软件会自动识别对应分镜为「⏳ 待生成」，用户即可在软件上重新生成新视频替换。",
            "3. **按返修备注全面重制素材与方案**：针对每个返修片段的修改要求，重新设计镜头/运镜、重新生成或修改参考图片并同步更新分镜目录中的 `@imageN_*` 图片，以及重写 `prompt.txt` 视频描述词。",
            "4. **通知用户重生成**：完成后告知用户哪些分镜已整理完毕并已将旧视频移入 `返修/`，等待用户在 FlowCue 中重新生成该片段。",
            "",
            "## 一、待返修分镜清单（必须全部返修完成）",
            "",
        ]
        for rs in rework_segs:
            lines.append(f"### {rs['index']:02d}. {rs['name']}（预设 {rs['duration']}s | 状态：🔁 需返修）")
            lines.append(f"- **分镜目录**: `{rs['dir']}`")
            if rs["video_path"]:
                lines.append(f"- **当前不合格视频**: `{rs['video_path']}`")
                lines.append(f"- **请移入返修夹路径**: `{rs['rework_target_path']}`")
            else:
                lines.append("- **当前视频**: 尚未生成（或已被移出 `videos/`）")
            if rs["prompt_file"]:
                lines.append(f"- **描述词文件**: `{rs['prompt_file']}`")
            if rs["images"]:
                lines.append("- **参考图文件**: " + ", ".join(f"`{p}`" for p in rs["images"]))
            note_txt = rs["rework_note"] or "（用户标记了返修，但暂未填写具体文字，请结合分镜提示词与参考图检查并重做）"
            lines.append(f"- **返修问题与修改要求**: {note_txt}")
            lines.append("")

        if summary["edit_segments"]:
            lines.extend([
                "## 二、已记录的剪辑备注（⏳ 暂缓执行，待返修视频重生成后再统一剪辑）",
                "",
            ])
            for es in summary["edit_segments"]:
                lines.append(f"- **{es['index']:02d}. {es['name']}**: {es['edit_note']}")
            lines.append("")

        if summary["global_note"]:
            lines.extend([
                "## 三、整片全局备注（供返修与后续剪辑参考）",
                summary["global_note"],
                "",
            ])

        lines.append(f"- 关联配置文件：`{proj_dir}/{EDIT_NOTES_FILENAME}`。")
        return "\n".join(lines).strip() + "\n"

    # Branch 2: No rework -> Ready for Editing & Splicing
    fr = summary.get("final_review") or {}
    lines = [
        f"# 🎬 AI 后期剪辑与合成指令 — {proj_name}",
        "",
        f"- **当前任务阶段**: `剪辑合成 (EDIT)`（✅ 无待返修片段，可直接进入后期剪辑）",
        f"- **项目目录**: `{proj_dir}`",
        f"- **成片输出路径**: `{proj_dir}/merged/{proj_name}_AI精剪成片.mp4`",
        f"- **分镜完成情况**: {completed_cnt}/{len(segs)} 段已完成",
        f"- **成片复审状态**: {fr.get('status_label', '⏳ 待验收')}",
        f"- **备注更新时间**: {summary['updated_at']}",
        "",
    ]
    if fr.get("status") == "reedit" or fr.get("note"):
        lines.extend([
            "## 🔁 成品复审修改意见（最高优先处理）",
            f"- **复审状态**: {fr.get('status_label', '🔁 需 AI 重剪')}",
        ])
        if fr.get("merged_video_path"):
            lines.append(f"- **上次成片**: `{fr['merged_video_path']}`")
        if fr.get("updated_at"):
            lines.append(f"- **复审时间**: {fr['updated_at']}")
        lines.append(f"- **复审备注**: {fr.get('note') or '（已标记需 AI 重剪）'}")
        lines.append("")

    if global_edit_rules:
        lines.extend(_format_global_rules_md_lines(global_edit_rules))

    lines.append("## 一、本片整片剪辑备注")
    global_note = summary["global_note"]
    lines.append(
        global_note
        if global_note
        else "（无额外单片全局备注：请结合全局剪辑通用要求与下方分镜备注执行，保留 `videos/` 下分镜原片不覆写，最终输出至 `merged/`。）"
    )
    bgm_cfg = summary.get("bgm_config") or default_bgm_config()
    b_mode = bgm_cfg.get("mode", "none")
    b_tracks = list(bgm_cfg.get("bgm_tracks") or [])
    bgm_budget = summary.get("bgm_track_budget") or recommend_bgm_track_budget(segs)
    lines.extend(["", "## 🎵 本片统一配乐配置"])
    if b_mode == "song_lead" and bgm_cfg.get("bgm_path"):
        s_title = bgm_cfg.get("bgm_title") or Path(bgm_cfg["bgm_path"]).name
        s_dur = float(bgm_cfg.get("song_duration_s") or 0.0)
        s_start = float(bgm_cfg.get("song_start_s") or 0.0)
        s_end = bgm_cfg.get("song_end_s")
        s_mute = bool(bgm_cfg.get("song_mute_original", True))
        s_orig_v = float(bgm_cfg.get("song_orig_volume", 0.0) or 0.0)
        lines.append(f"- **配乐模式**: 🎤 **歌曲主唱音轨模式 (`mode=song_lead`)** — `{s_title}`" + (f"（原曲长 {s_dur:.1f}s）" if s_dur > 0 else ""))
        lines.append(f"- **主唱歌曲路径**: `{bgm_cfg['bgm_path']}`")
        lines.append(
            f"- **混音参数**: `role=\"song_lead\"`, `start_s={s_start}`, "
            f"`end_s={s_end if s_end is not None else 'auto(按歌曲真实时长自动截止，之后的结尾口播恢复原声)'}`, "
            f"`volume={bgm_cfg['volume']}`, `ducking=False`, `loop=False`, "
            f"`replace_original_audio={s_mute}`, `orig_audio_volume={s_orig_v}`, "
            f"`fade_in_s={bgm_cfg['fade_in_s']}`, `fade_out_s={bgm_cfg['fade_out_s']}`"
        )
        lines.append(
            "- **🚨 唱歌剧情合拼铁律**：在 `bgm_tracks` 中直接把上述主唱歌曲作为 `role=\"song_lead\"` 主轨写入，唱歌区间内自动静音/压低原视频杂唱防双声打架；**严禁再用普通背景音乐覆盖主唱歌曲**；唱歌结束后的结尾口播段保持原声 `1.0` 清晰发声！"
        )
    elif len(b_tracks) >= 2 and b_mode in ("library", "generate"):
        ready_cnt = sum(1 for t in b_tracks if t.get("bgm_path"))
        lines.append(
            f"- **配乐模式**: 多幕分轨情绪配乐（共 {len(b_tracks)} 首，已落盘 {ready_cnt}/{len(b_tracks)} 首；请按实际剪辑时间轴计算每幕 `start_s`/`end_s` 写入 `bgm_tracks`，幕间用 `0.8~1.5s` 交叉淡入淡出或反转前留 `0.4~0.8s` 静音空档）"
        )
        for ti, tr in enumerate(b_tracks, start=1):
            act = tr.get("act") or f"第{ti}幕"
            emo = f"｜{tr['emotion']}" if tr.get("emotion") else ""
            rng = f"｜段落 `{tr['segment_range']}`" if tr.get("segment_range") else ""
            span = ""
            if "start_s" in tr or "end_s" in tr:
                s0 = tr.get("start_s", 0.0)
                s1 = tr.get("end_s", "end")
                span = f"｜时间 `{s0}s~{s1}`"
            title = tr.get("bgm_title") or (Path(tr["bgm_path"]).name if tr.get("bgm_path") else "未命名")
            if tr.get("bgm_path"):
                loc = f"✅ `{tr['bgm_path']}`"
            else:
                loc = f"⏳ 待生成 (`task_id={tr.get('bgm_task_id') or '待排单'}`)"
            lines.append(
                f"  {ti}. **{act}{emo}**{rng}{span} — {title}：{loc}（`volume={tr.get('volume', bgm_cfg['volume'])}`, `ducking={tr.get('ducking', bgm_cfg['ducking'])}`）"
            )
    elif b_mode == "library" and bgm_cfg.get("bgm_path"):
        lines.append(
            f"- **配乐模式**: 选用本地音乐库 (`{bgm_cfg.get('bgm_title') or Path(bgm_cfg['bgm_path']).name}`)"
        )
        lines.append(f"- **音频路径**: `{bgm_cfg['bgm_path']}`")
        lines.append(
            f"- **混音参数**: `volume={bgm_cfg['volume']}`, `ducking={bgm_cfg['ducking']}`, "
            f"`fade_in_s={bgm_cfg['fade_in_s']}`, `fade_out_s={bgm_cfg['fade_out_s']}`, `loop=True`"
        )
        lines.append(f"- **曲数与高潮点缀规则**: {bgm_budget['tier_label']} — 仅在关键情绪高潮进曲，口播段严格零配乐，建议 60% 轻柔音量 (`0.08~0.11`)。")
    elif b_mode == "ai_auto_library":
        lines.append(
            f"- **配乐模式**: AI 从本地音乐库自动匹配（请先调用 `flowcue_list_bgm_library`；**{bgm_budget['tier_label']}**）"
        )
        lines.append(f"- **曲数与剪辑预算**: {bgm_budget['guidance']}")
        lines.append(
            f"- **混音参数**: 优先按 60% 轻柔基准（FFmpeg 线性 `0.08~0.11`，参考 `volume={bgm_cfg['volume']}`），`ducking={bgm_cfg['ducking']}`, "
            f"`fade_in_s={bgm_cfg['fade_in_s']}`, `fade_out_s={bgm_cfg['fade_out_s']}`, `loop=True`"
        )
    elif b_mode == "generate":
        lines.append(
            f"- **配乐模式**: 已预约 Gemini 新增生成配乐（`bgm_task_id={bgm_cfg.get('bgm_task_id') or '待执行'}`）；"
            "若仍未落盘音频，请先提醒用户在「🎵 音乐库与配乐」运行生成或改走本地音乐库。"
        )
        lines.append(f"- **曲数与高潮点缀规则**: {bgm_budget['tier_label']} — 仅在关键情绪高潮进曲，口播段严格零配乐，建议 60% 轻柔音量 (`0.08~0.11`)。")
    else:
        lines.append("- **配乐模式**: 不加统一配乐（`mode=none`）")
    lines.extend(["", "## 二、各分镜片段与剪辑修改备注（按播放顺序 01..N）", ""])

    for seg in segs:
        seg_name = seg.get("name") or f"segment_{seg.get('index', 0)}"
        st = get_segment_note_state(notes, seg_name)
        video_path = str(seg.get("video_path") or "").replace("\\", "/")
        target_path = str(seg.get("target_video_path") or "").replace("\\", "/")
        dur_s = seg.get("duration", 10)
        edit_note = st["edit_note"].strip()
        status_label = (
            "✂️ 有剪辑备注"
            if (st["note_mode"] == "edit" and edit_note)
            else ("🔄 已返修（待复核/原样拼接）" if st["note_mode"] == "reworked" else "✅ 合格（原样拼接）")
        )

        lines.append(f"### {int(seg.get('index', 0)):02d}. {seg_name}（预设 {dur_s}s | {status_label}）")
        if video_path:
            lines.append(f"- **源文件**: `{video_path}`")
        else:
            lines.append(f"- **源文件**: ⚠️ 待生成（目标路径 `{target_path}`）")
        if st["note_mode"] == "edit" and edit_note:
            lines.append(f"- **剪辑修改备注**: {edit_note}")
        else:
            lines.append("- **剪辑修改备注**: 无额外修改，直接按顺序参与拼接。")
        lines.append("")

    lines.extend([
        "## 执行原则（供 AI / FlowCue 极速剪辑引擎）",
        f"- 共 **{len(summary['edit_segments'])}** 个分镜附带剪辑修改备注；关联配置文件 `{proj_dir}/{EDIT_NOTES_FILENAME}`。",
        "- **执行原则**：请优先通过 `flowcue_submit_story_edit_plan` 提交标准化 `edit_plan` JSON（标准字段：`clips` / `auto_lufs` / `color` / `watermark` / `bgm_tracks` / `subtitles`）驱动本地高速渲染；**绝对保留 `videos/` 下的原始视频不覆写**，输出至 `merged/`。",
        "- **防超时抽帧规范**：严禁直接用 `read_file` 读取 `.mp4` 原视频，严禁单轮批量读取 4 张以上高清 PNG 大图；如需画面巡检，请合并为 ≤ 2 张轻量 JPG 接触表（单张 ≤ 400KB）查看后即清理临时图。",
    ])
    return "\n".join(lines).strip() + "\n"


def export_ai_edit_brief(
    proj: dict,
    proj_dir: str | Path | None = None,
    notes_data: dict | None = None,
    global_edit_rules: dict | None = None,
) -> tuple[Path, str]:
    target_dir = Path(proj_dir or (proj or {}).get("dir") or ".")
    target_dir.mkdir(parents=True, exist_ok=True)
    md = build_ai_edit_brief_markdown(
        proj,
        notes_data=notes_data,
        global_edit_rules=global_edit_rules,
    )
    out_path = target_dir / AI_BRIEF_FILENAME
    out_path.write_text(md, encoding="utf-8")
    return out_path, md


def build_project_asset_brief_markdown(proj: dict, notes_data: dict | None = None) -> str:
    proj = proj or {}
    proj_dir = str(proj.get("dir") or "").replace("\\", "/")
    proj_name = str(proj.get("name") or Path(proj_dir or "story").name)
    notes = normalize_edit_notes(
        notes_data if notes_data is not None else load_project_edit_notes(proj.get("dir") or ".", proj_name),
        proj_name,
    )
    asset_items = list((notes.get("asset_notes") or {}).values())

    lines = [
        f"# 🖼️ AI 故事资产修改指令 — {proj_name}",
        "",
        f"- **项目目录**: `{proj_dir}`",
        f"- **待修改资产数量**: {len(asset_items)} 张",
        f"- **备注更新时间**: {notes.get('updated_at', _now_iso())}",
        "",
    ]
    if not asset_items:
        lines.append("（本项目暂无需要修改的图片资产备注。）")
        return "\n".join(lines).strip() + "\n"

    lines.extend([
        "## 修改原则",
        "- 请严格根据每张资产图片的问题说明进行局部修正或重新生成，确保人物长相、服饰与画风在整部故事中保持高度一致。",
        "- 修改后若该资产在多个分镜目录中存在 `@imageN_*` 同步副本，请**一并替换所有引用路径文件**，以确保软件生成视频时使用的是最新图片。",
        "",
        "## 待修改资产清单",
        "",
    ])
    for idx, item in enumerate(asset_items, start=1):
        dname = item.get("display_name") or item.get("name") or item.get("key")
        segs = item.get("segments") or []
        paths = item.get("paths") or ([item["primary_path"]] if item.get("primary_path") else [])
        lines.append(f"### {idx}. {dname}")
        lines.append(f"- **引用分镜**: {', '.join(segs) if segs else '项目根级资产'}")
        if paths:
            lines.append("- **需同步更新的图片文件路径**:")
            for p in paths:
                lines.append(f"  - `{p}`")
        lines.append(f"- **修改要求**: {item.get('note', '').strip()}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def export_project_asset_brief(
    proj: dict,
    proj_dir: str | Path | None = None,
    notes_data: dict | None = None,
) -> tuple[Path, str]:
    target_dir = Path(proj_dir or (proj or {}).get("dir") or ".")
    target_dir.mkdir(parents=True, exist_ok=True)
    md = build_project_asset_brief_markdown(proj, notes_data=notes_data)
    out_path = target_dir / AI_ASSET_BRIEF_FILENAME
    out_path.write_text(md, encoding="utf-8")
    return out_path, md


def build_batch_asset_brief_markdown(
    projects_with_notes: list[tuple[dict, dict]],
    story_root: str | Path = "",
) -> str:
    """Builds one consolidated Markdown instruction across multiple story projects with asset notes."""
    non_empty: list[tuple[dict, dict, list[dict]]] = []
    total_assets = 0
    for proj, raw_notes in (projects_with_notes or []):
        proj = proj or {}
        proj_name = str(proj.get("name") or Path(proj.get("dir") or "story").name)
        norm = normalize_edit_notes(raw_notes, proj_name)
        items = list((norm.get("asset_notes") or {}).values())
        if items:
            non_empty.append((proj, norm, items))
            total_assets += len(items)

    root_str = str(story_root or "").replace("\\", "/")
    lines = [
        f"# 🖼️ AI 多任务故事资产批量修改指令（共 {len(non_empty)} 个任务 · {total_assets} 张待改资产）",
        "",
    ]
    if root_str:
        lines.append(f"- **故事总根目录**: `{root_str}`")
    lines.extend([
        f"- **生成时间**: {_now_iso()}",
        "",
        "## 执行要求",
        "- 请逐任务、逐图片按修改备注修改或重新生图，保持各任务自身角色/场景风格前后统一。",
        "- 每个资产列出了它在硬盘上对应的主文件及所有分镜 `@imageN_*` 引用副本路径，请**将列出的每个文件路径全部更新替换到位**。",
        "",
    ])

    if not non_empty:
        lines.append("（当前没有任何任务带有资产修改备注。）")
        return "\n".join(lines).strip() + "\n"

    for p_idx, (proj, _norm, items) in enumerate(non_empty, start=1):
        proj_dir = str(proj.get("dir") or "").replace("\\", "/")
        proj_name = str(proj.get("name") or Path(proj_dir or "story").name)
        lines.append(f"## 任务 {p_idx}: {proj_name}（待改 {len(items)} 张）")
        lines.append(f"- **任务目录**: `{proj_dir}`")
        lines.append("")
        for a_idx, item in enumerate(items, start=1):
            dname = item.get("display_name") or item.get("name") or item.get("key")
            segs = item.get("segments") or []
            paths = item.get("paths") or ([item["primary_path"]] if item.get("primary_path") else [])
            lines.append(f"### {p_idx}.{a_idx} `{dname}`")
            lines.append(f"- **引用分镜**: {', '.join(segs) if segs else '项目根级资产'}")
            if paths:
                lines.append("- **需同步更新的路径**:")
                for p in paths:
                    lines.append(f"  - `{p}`")
            lines.append(f"- **修改备注**: {item.get('note', '').strip()}")
            lines.append("")

    return "\n".join(lines).strip() + "\n"


def export_batch_asset_brief(
    story_root: str | Path,
    projects_with_notes: list[tuple[dict, dict]],
) -> tuple[Path, str]:
    root_dir = Path(story_root)
    root_dir.mkdir(parents=True, exist_ok=True)
    md = build_batch_asset_brief_markdown(projects_with_notes, story_root=root_dir)
    out_path = root_dir / AI_BATCH_ASSET_BRIEF_FILENAME
    out_path.write_text(md, encoding="utf-8")
    return out_path, md


def build_batch_ai_edit_brief_markdown(
    projects_with_notes: list[tuple[dict, dict | None]],
    story_root: str | Path = "",
    *,
    scope_label: str = "",
) -> str:
    """
    将多个故事项目的返修/剪辑备注去重整合为一份精简的 AI 批量执行指令：
    - 通用返修规则与剪辑规则全篇仅写一次（彻底消除逐个复制时的大量重复说明）；
    - 按「待返修任务」与「可直接剪辑任务」分区汇总，各任务仅保留自身目录、分镜路径与具体修改意见。
    """
    rework_entries: list[tuple[dict, dict, dict]] = []
    edit_entries: list[tuple[dict, dict, dict]] = []
    clean_names: list[str] = []

    for proj, raw_notes in (projects_with_notes or []):
        if not isinstance(proj, dict):
            continue
        proj_dir = str(proj.get("dir") or "").replace("\\", "/")
        proj_name = str(proj.get("name") or Path(proj_dir or "story").name)
        notes = normalize_edit_notes(
            raw_notes if raw_notes is not None else load_project_edit_notes(proj.get("dir") or ".", proj_name),
            proj_name,
        )
        summary = get_project_review_summary(proj, notes)
        if summary["has_rework"]:
            rework_entries.append((proj, notes, summary))
        elif summary["edit_segments"] or summary["global_note"]:
            edit_entries.append((proj, notes, summary))
        else:
            clean_names.append(proj_name)

    tot_rw_segs = sum(len(s["rework_segments"]) for _p, _n, s in rework_entries)
    tot_ed_segs = sum(len(s["edit_segments"]) for _p, _n, s in edit_entries)
    root_str = str(story_root or "").replace("\\", "/")

    if rework_entries and edit_entries:
        title = (
            f"# 🔁🎬 AI 批量分镜返修与剪辑指令"
            f"（返修 {len(rework_entries)} 任务/{tot_rw_segs} 段 · 剪辑 {len(edit_entries)} 任务/{tot_ed_segs} 条）"
        )
    elif rework_entries:
        title = f"# 🔁 AI 批量分镜返修指令（共 {len(rework_entries)} 个任务 · {tot_rw_segs} 个待返修片段）"
    elif edit_entries:
        title = f"# 🎬 AI 批量后期剪辑指令（共 {len(edit_entries)} 个任务 · {tot_ed_segs} 条剪辑备注）"
    else:
        title = "# 🎬 AI 批量返修与剪辑指令（当前无待处理备注）"

    lines = [title, ""]
    if scope_label:
        lines.append(f"- **汇总范围**: {scope_label}")
    if root_str:
        lines.append(f"- **故事总根目录**: `{root_str}`")
    lines.append(f"- **生成时间**: {_now_iso()}")
    lines.append("")

    if not rework_entries and not edit_entries:
        lines.append("（所选任务目前均未填写「🔁 返修」或「✂️ 剪辑备注」。）")
        if clean_names:
            lines.append(f"- 已检查无备注任务：{', '.join(clean_names)}")
        return "\n".join(lines).strip() + "\n"

    # 总览表
    lines.extend([
        "## 📋 任务总览",
        "| # | 任务名称 | 阶段 | 待返修 | 剪辑备注 | 项目目录 |",
        "|---|---|---|---:|---:|---|",
    ])
    row_no = 0
    for proj, _notes, s in rework_entries:
        row_no += 1
        lines.append(
            f"| {row_no} | {s['project_name']} | 🔁 返修（禁剪辑） | {len(s['rework_segments'])} | {len(s['edit_segments'])} | `{s['project_dir']}` |"
        )
    for proj, _notes, s in edit_entries:
        row_no += 1
        lines.append(
            f"| {row_no} | {s['project_name']} | ✂️ 可剪辑 | 0 | {len(s['edit_segments'])} | `{s['project_dir']}` |"
        )
    lines.append("")

    # 一、待返修任务（规则仅写一次）
    if rework_entries:
        lines.extend([
            "## ⚠️ 统一返修执行规则（以下所有返修任务共用，不重复赘述）",
            "1. **严禁提前剪辑**：待返修任务在全部返修片段重生成并通过前，禁止进入后期剪辑与成片拼接。",
            "2. **隔离旧视频**：在各自项目根目录下创建 `返修/` 子文件夹，将下方列出的不合格 `.mp4` 从 `videos/` **移动**到对应 `返修/` 目录（不要永久删除），FlowCue 会自动恢复对应分镜为「⏳ 待生成」。",
            "3. **重制素材与提示词**：严格按每条返修备注修改或重生图（同步替换对应分镜目录的 `@imageN_*`）并更新 `prompt.txt`。",
            "4. **批量回报**：全部整理完毕后按任务逐一列出已移入 `返修/` 并更新素材的分镜清单，通知用户重新生成。",
            "",
            "## 🔁 一、待返修任务明细",
            "",
        ])
        for t_idx, (proj, _notes, s) in enumerate(rework_entries, start=1):
            segs = proj.get("segments") or []
            done_cnt = sum(1 for x in segs if x.get("completed"))
            lines.append(
                f"### {t_idx}. {s['project_name']}（返修 {len(s['rework_segments'])}/{len(segs)} 段 · 已有视频 {done_cnt}/{len(segs)}）"
            )
            lines.append(f"- **项目目录**: `{s['project_dir']}` | **返修目录**: `{s['rework_dir']}`")
            for rs in s["rework_segments"]:
                lines.append(f"#### 片段 {rs['index']:02d}. {rs['name']}（{rs['duration']}s）")
                lines.append(f"- **分镜目录**: `{rs['dir']}`")
                if rs["video_path"]:
                    lines.append(f"- **移走旧视频**: `{rs['video_path']}` → `{rs['rework_target_path']}`")
                else:
                    lines.append("- **旧视频**: 尚未生成（或已移出 `videos/`）")
                if rs["prompt_file"]:
                    lines.append(f"- **提示词文件**: `{rs['prompt_file']}`")
                if rs["images"]:
                    lines.append("- **参考图**: " + ", ".join(f"`{p}`" for p in rs["images"]))
                note_txt = rs["rework_note"] or "（已标返修，未填具体说明，请结合提示词与参考图检查重做）"
                lines.append(f"- **返修要求**: {note_txt}")
                lines.append("")
            if s["edit_segments"]:
                lines.append("- **暂缓的剪辑备注（待返修完成后再处理）**:")
                for es in s["edit_segments"]:
                    lines.append(f"  - `{es['index']:02d}. {es['name']}`: {es['edit_note']}")
            if s["global_note"]:
                lines.append(f"- **整片全局备注**: {s['global_note']}")
            lines.append("")

    # 二、可直接剪辑任务（规则仅写一次）
    if edit_entries:
        lines.extend([
            "## ✂️ 统一剪辑合成规则（以下所有剪辑任务共用，不重复赘述）",
            "- 绝对保留各项目 `videos/` 下的原始分段视频不覆写；按备注处理指定片段后统一规格拼接输出到 `<项目目录>/merged/<任务名>_AI精剪成片.mp4`。",
            "- 未列备注的其余已生成分镜均已合格，按 01..N 原样顺序拼接。",
            "",
            "## 🎬 二、可直接剪辑任务明细",
            "",
        ])
        for e_idx, (proj, _notes, s) in enumerate(edit_entries, start=1):
            segs = proj.get("segments") or []
            done_cnt = sum(1 for x in segs if x.get("completed"))
            lines.append(f"### {e_idx}. {s['project_name']}（已完成 {done_cnt}/{len(segs)} 段 · 备注 {len(s['edit_segments'])} 条）")
            lines.append(f"- **项目目录**: `{s['project_dir']}` | **输出成片**: `{s['project_dir']}/merged/{s['project_name']}_AI精剪成片.mp4`")
            if s["global_note"]:
                lines.append(f"- **全局备注**: {s['global_note']}")
            for es in s["edit_segments"]:
                vp_txt = f" (`{es['video_path']}`)" if es["video_path"] else " (待生成)"
                lines.append(f"- **片段 {es['index']:02d}. {es['name']}**{vp_txt}: {es['edit_note']}")
            lines.append("")

    if clean_names:
        lines.append(f"> ℹ️ 另有 {len(clean_names)} 个已选任务无返修/剪辑备注，已自动省略：{', '.join(clean_names)}")

    return "\n".join(lines).strip() + "\n"


def export_batch_ai_edit_brief(
    story_root: str | Path,
    projects_with_notes: list[tuple[dict, dict | None]],
    *,
    scope_label: str = "",
) -> tuple[Path, str]:
    root_dir = Path(story_root)
    root_dir.mkdir(parents=True, exist_ok=True)
    md = build_batch_ai_edit_brief_markdown(
        projects_with_notes,
        story_root=root_dir,
        scope_label=scope_label,
    )
    out_path = root_dir / AI_BATCH_BRIEF_FILENAME
    out_path.write_text(md, encoding="utf-8")
    return out_path, md
