# -*- coding: utf-8 -*-
"""
⚡ FlowCue 内置「AI 极速剪辑与合拼引擎」

核心能力：
1. 标准化 `edit_plan` JSON 解析与自动合并全局剪辑通用要求 (`story_global_edit_rules.json`)；
2. 片段顺序重排、多段裁剪 (`trim` / `trims` / `exclude_ranges`)、L-cut / J-cut 音画错位衔接、变速、静音 (`mute`)；
3. 自定义增益 + `auto_lufs` 自动响度均衡（自动将口播等低音量片段拉齐至正片平均响度 + `alimiter=limit=0.95:level=disabled` 防破音）；
4. 画面色彩增强 (`eq=saturation=...:contrast=...:brightness=...`) 与局部高斯模糊 (`blur_boxes`: `[t0, t1, x, y, w, h, sigma]`)；
5. 分段低音量配乐 (`bgm_tracks`) 与人声闪避 (`sidechaincompress`)；
6. ASS 字幕烧录与顶层固定透明水印 PNG 叠加（自动缩放到 `1080×1920`）；
7. 硬件加速自动探测与降级：`h264_nvenc` -> `h264_qsv` -> `h264_amf` -> `libx264 -preset veryfast`；
8. 多线程并行渲染中间片 + 无损/极速拼接，统一 `1080×1920 @ 24fps` + `AAC 48kHz 192k +faststart`；
9. 严禁修改或覆盖 `videos/` 原片，输出至 `merged/<项目名>_AI精剪成片.mp4` 并写入执行摘要 JSON；
10. 后台异步任务管理 (`StoryEditJobManager`)，支持跨进程状态持久化与实时进度回调。
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

from models.story_edit_rules import load_global_edit_rules
from models.story_project_model import (
    MIN_VALID_VIDEO_BYTES,
    sanitize_filename_part,
    scan_story_project,
)
from services.ffmpeg_helper import FFmpegHelper, _SUBPROCESS_FLAGS

DEFAULT_WIDTH = 1080
DEFAULT_HEIGHT = 1920
MIXED_RES_540P_TARGET_WIDTH = 720
MIXED_RES_540P_TARGET_HEIGHT = 1280
LOW_RES_SHORT_EDGE_THRESHOLD = 580
DEFAULT_FPS = 24
DEFAULT_AUDIO_RATE = 48000
DEFAULT_AUDIO_BITRATE = "192k"

HW_ENCODER_PRIORITY = ("h264_nvenc", "h264_qsv", "h264_amf")
SW_FALLBACK_ENCODER = "libx264"

JOBS_SUBDIR = "story_edit_jobs"
MAX_PERSISTED_JOBS = 60

_ENCODER_CACHE_LOCK = threading.Lock()
_ENCODER_CACHE: dict[tuple[str, bool], dict] = {}

_EBUR128_I_RE = re.compile(r"^\s*I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", re.MULTILINE)
_MEAN_VOL_RE = re.compile(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB")


def _now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def clear_encoder_cache() -> None:
    """Clears cached hardware encoder probe results (mainly for tests or hardware changes)."""
    with _ENCODER_CACHE_LOCK:
        _ENCODER_CACHE.clear()


def build_video_encoder_args(encoder: str) -> list[str]:
    """Returns tuned FFmpeg H.264 encoder flags producing standard 8-bit 4:2:0 MP4 streams."""
    enc = str(encoder or SW_FALLBACK_ENCODER).strip().lower()
    if enc == "h264_nvenc":
        return [
            "-c:v", "h264_nvenc",
            "-preset", "p4",
            "-rc", "vbr",
            "-cq", "21",
            "-b:v", "0",
            "-pix_fmt", "yuv420p",
        ]
    if enc == "h264_qsv":
        return [
            "-c:v", "h264_qsv",
            "-preset", "faster",
            "-global_quality", "21",
            "-pix_fmt", "nv12",
        ]
    if enc == "h264_amf":
        return [
            "-c:v", "h264_amf",
            "-quality", "balanced",
            "-rc", "cqp",
            "-qp_i", "21",
            "-qp_p", "21",
            "-pix_fmt", "yuv420p",
        ]
    return [
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "20",
        "-pix_fmt", "yuv420p",
    ]


def _probe_single_encoder(ffmpeg_bin: str, encoder: str, timeout: float = 8.0) -> tuple[bool, str]:
    """Tests whether FFmpeg can actually initialize and encode 2 frames with `encoder`."""
    cmd = [
        ffmpeg_bin,
        "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.1:r=24",
        "-frames:v", "2",
        *build_video_encoder_args(encoder),
        "-f", "null", "-",
    ]
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=_SUBPROCESS_FLAGS,
        )
        if res.returncode == 0:
            return True, ""
        err = (res.stderr or b"").decode("utf-8", errors="replace").strip()
        return False, err[:240]
    except Exception as exc:
        return False, str(exc)[:240]


def detect_best_h264_encoder(
    *,
    prefer_hw: bool = True,
    ffmpeg_bin: str | None = None,
    force_reprobe: bool = False,
    probe_fn: Callable[[str], tuple[bool, str]] | None = None,
) -> dict:
    """
    Auto-probes and selects the best working H.264 encoder in strict priority order:
    `h264_nvenc` -> `h264_qsv` -> `h264_amf` -> `libx264` (`-preset veryfast`).
    """
    ff = ffmpeg_bin or FFmpegHelper.get_ffmpeg_path()
    cache_key = (str(ff), bool(prefer_hw))

    if probe_fn is None and not force_reprobe:
        with _ENCODER_CACHE_LOCK:
            cached = _ENCODER_CACHE.get(cache_key)
            if cached is not None:
                return copy.deepcopy(cached)

    tried: list[dict] = []
    if not prefer_hw:
        res = {
            "encoder": SW_FALLBACK_ENCODER,
            "hw_accelerated": False,
            "tried": [{"encoder": SW_FALLBACK_ENCODER, "ok": True, "reason": "prefer_hw=False"}],
        }
        if probe_fn is None:
            with _ENCODER_CACHE_LOCK:
                _ENCODER_CACHE[cache_key] = copy.deepcopy(res)
        return res

    runner = probe_fn if callable(probe_fn) else (lambda enc: _probe_single_encoder(ff, enc))
    chosen = SW_FALLBACK_ENCODER
    hw_accel = False

    for enc in HW_ENCODER_PRIORITY:
        ok, err = runner(enc)
        tried.append({"encoder": enc, "ok": bool(ok), "reason": "" if ok else str(err or "unavailable")})
        if ok:
            chosen = enc
            hw_accel = True
            break

    if not hw_accel:
        tried.append({"encoder": SW_FALLBACK_ENCODER, "ok": True, "reason": "software fallback"})

    result = {
        "encoder": chosen,
        "hw_accelerated": hw_accel,
        "tried": tried,
    }
    if probe_fn is None:
        with _ENCODER_CACHE_LOCK:
            _ENCODER_CACHE[cache_key] = copy.deepcopy(result)
    return result


def _safe_float(val, default: float = 0.0) -> float:
    try:
        v = float(val)
        return default if v != v else v
    except (TypeError, ValueError):
        return default


def _safe_int(val, default: int = 0) -> int:
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return default


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def merge_global_rules_into_plan(edit_plan: dict, global_rules: dict | None = None) -> dict:
    """Merges persisted global edit rules into `edit_plan` without overriding explicit plan keys."""
    plan = copy.deepcopy(edit_plan) if isinstance(edit_plan, dict) else {}
    # Backward-compatible field aliases for AI-generated edit_plans
    if plan.get("color") is None and plan.get("eq") is not None:
        plan["color"] = plan["eq"]
    if plan.get("clips") is None and isinstance(plan.get("segments"), list):
        plan["clips"] = plan["segments"]
    if plan.get("subtitles") is None and plan.get("ass_subtitles") is not None:
        plan["subtitles"] = plan["ass_subtitles"]
    if not plan.get("use_global_rules", True) or not isinstance(global_rules, dict):
        return plan

    if "hw_accel" not in plan or plan["hw_accel"] is None:
        plan["hw_accel"] = bool(global_rules.get("hw_accel_enabled", True))

    # auto_lufs
    raw_lufs = plan.get("auto_lufs")
    if raw_lufs is None:
        plan["auto_lufs"] = {"enabled": bool(global_rules.get("auto_lufs_enabled", True))}
    elif isinstance(raw_lufs, bool):
        plan["auto_lufs"] = {"enabled": raw_lufs}
    elif isinstance(raw_lufs, dict) and "enabled" not in raw_lufs:
        raw_lufs["enabled"] = bool(global_rules.get("auto_lufs_enabled", True))

    # color
    raw_color = plan.get("color")
    if raw_color is None:
        plan["color"] = {
            "enabled": bool(global_rules.get("color_enhance_enabled", True)),
            "saturation": _safe_float(global_rules.get("color_saturation"), 1.12),
            "contrast": _safe_float(global_rules.get("color_contrast"), 1.04),
            "brightness": _safe_float(global_rules.get("color_brightness"), 0.0),
        }
    elif isinstance(raw_color, bool):
        plan["color"] = {
            "enabled": raw_color,
            "saturation": _safe_float(global_rules.get("color_saturation"), 1.12),
            "contrast": _safe_float(global_rules.get("color_contrast"), 1.04),
            "brightness": _safe_float(global_rules.get("color_brightness"), 0.0),
        }
    elif isinstance(raw_color, dict):
        raw_color.setdefault("enabled", bool(global_rules.get("color_enhance_enabled", True)))
        raw_color.setdefault("saturation", _safe_float(global_rules.get("color_saturation"), 1.12))
        raw_color.setdefault("contrast", _safe_float(global_rules.get("color_contrast"), 1.04))
        raw_color.setdefault("brightness", _safe_float(global_rules.get("color_brightness"), 0.0))

    # watermark
    raw_wm = plan.get("watermark")
    if raw_wm is None:
        plan["watermark"] = {
            "enabled": bool(global_rules.get("watermark_enabled", False)),
            "path": str(global_rules.get("watermark_path") or "").strip(),
            "opacity": _safe_float(global_rules.get("watermark_opacity"), 1.0),
            "_from_global": True,
        }
    elif isinstance(raw_wm, str):
        plan["watermark"] = {
            "enabled": bool(raw_wm.strip()),
            "path": raw_wm.strip(),
            "opacity": _safe_float(global_rules.get("watermark_opacity"), 1.0),
            "_from_global": False,
        }
    elif isinstance(raw_wm, bool):
        plan["watermark"] = {
            "enabled": raw_wm,
            "path": str(global_rules.get("watermark_path") or "").strip(),
            "opacity": _safe_float(global_rules.get("watermark_opacity"), 1.0),
            "_from_global": True,
        }
    elif isinstance(raw_wm, dict):
        raw_wm.setdefault("enabled", bool(raw_wm.get("path")) or bool(global_rules.get("watermark_enabled", False)))
        if not raw_wm.get("path"):
            raw_wm["path"] = str(global_rules.get("watermark_path") or "").strip()
        raw_wm.setdefault("opacity", _safe_float(global_rules.get("watermark_opacity"), 1.0))

    return plan


def resolve_clip_source(
    raw_source,
    project_dir: Path | None = None,
    scanned_segments: list[dict] | None = None,
) -> Path:
    """Resolves a clip source reference (absolute path, relative filename, segment name, or 1-based index)."""
    segs = scanned_segments or []
    if isinstance(raw_source, int):
        idx = raw_source - 1
        if 0 <= idx < len(segs) and segs[idx].get("video_path"):
            p = Path(segs[idx]["video_path"])
            if p.is_file():
                return p.resolve()
        raise ValueError(f"未找到第 {raw_source} 段分镜视频")

    src_str = str(raw_source or "").strip()
    if not src_str:
        raise ValueError("片段缺少有效视频源路径 (source)")

    direct = Path(src_str)
    if direct.is_file():
        return direct.resolve()

    if project_dir is not None:
        for cand in (
            project_dir / src_str,
            project_dir / "videos" / src_str,
            project_dir / "videos" / f"{src_str}.mp4",
        ):
            if cand.is_file():
                return cand.resolve()

    if src_str.isdigit():
        idx = int(src_str) - 1
        if 0 <= idx < len(segs) and segs[idx].get("video_path"):
            p = Path(segs[idx]["video_path"])
            if p.is_file():
                return p.resolve()

    low = src_str.lower()
    stem_low = Path(src_str).stem.lower()
    for seg in segs:
        vp = str(seg.get("video_path") or "")
        if not vp:
            continue
        names = {
            str(seg.get("name") or "").lower(),
            str(seg.get("clean_stem") or "").lower(),
            str(seg.get("video_filename") or "").lower(),
            Path(vp).name.lower(),
            Path(vp).stem.lower(),
        }
        if low in names or stem_low in names:
            p = Path(vp)
            if p.is_file():
                return p.resolve()

    raise ValueError(f"找不到片段源视频文件: {src_str}")


def normalize_blur_boxes(
    raw_boxes,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    *,
    time_offset: float = 0.0,
    max_duration: float | None = None,
) -> list[dict]:
    """
    Normalizes blur boxes `[t0, t1, x, y, w, h, sigma]` (or dict format) into clamped pixel boxes.
    Supports optional normalized 0..1 coordinates when all box dims fall inside (0, 1].
    """
    if not raw_boxes:
        return []
    out: list[dict] = []
    for item in raw_boxes:
        if isinstance(item, (list, tuple)) and len(item) >= 6:
            t0 = _safe_float(item[0], 0.0)
            t1 = _safe_float(item[1], 0.0)
            x = _safe_float(item[2], 0.0)
            y = _safe_float(item[3], 0.0)
            w = _safe_float(item[4], 0.0)
            h = _safe_float(item[5], 0.0)
            sigma = _safe_float(item[6], 20.0) if len(item) >= 7 else 20.0
            src_time = False
        elif isinstance(item, dict):
            t0 = _safe_float(item.get("t0", item.get("start_s", item.get("start", 0.0))), 0.0)
            t1 = _safe_float(item.get("t1", item.get("end_s", item.get("end", 0.0))), 0.0)
            x = _safe_float(item.get("x", 0.0), 0.0)
            y = _safe_float(item.get("y", 0.0), 0.0)
            w = _safe_float(item.get("w", item.get("width", 0.0)), 0.0)
            h = _safe_float(item.get("h", item.get("height", 0.0)), 0.0)
            sigma = _safe_float(item.get("sigma", item.get("strength", 20.0)), 20.0)
            src_time = bool(item.get("source_time", False))
        else:
            continue

        if src_time or time_offset > 0.0:
            t0 -= time_offset
            t1 -= time_offset

        if max_duration is not None:
            if t1 <= 0.0 or t0 >= max_duration:
                continue
            t0 = max(0.0, t0)
            t1 = min(max_duration, t1)
        else:
            t0 = max(0.0, t0)

        if t1 <= t0 + 0.01:
            continue

        # Support normalized [0..1] ratios if clearly fractional
        if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 and 0.0 < w <= 1.0 and 0.0 < h <= 1.0 and (w < 1.0 or h < 1.0):
            x *= width
            y *= height
            w *= width
            h *= height

        xi = max(0, min(width - 2, int(round(x))))
        yi = max(0, min(height - 2, int(round(y))))
        wi = max(2, min(width - xi, int(round(w))))
        hi = max(2, min(height - yi, int(round(h))))
        # Make dimensions even for safe YUV subsampling
        if wi > 2 and wi % 2 == 1:
            wi -= 1
        if hi > 2 and hi % 2 == 1:
            hi -= 1

        max_sigma = max(1.0, min(60.0, min(wi, hi) / 2.0))
        sig = round(_clamp(sigma, 0.5, max_sigma), 2)
        out.append({
            "t0": round(t0, 3),
            "t1": round(t1, 3),
            "x": xi,
            "y": yi,
            "w": wi,
            "h": hi,
            "sigma": sig,
        })
    return out


def _subtract_exclude_ranges(base_start: float, base_end: float, excludes: list) -> list[tuple[float, float]]:
    """Computes kept intervals within [base_start, base_end] after removing `excludes`."""
    cuts: list[tuple[float, float]] = []
    for ex in (excludes or []):
        if isinstance(ex, (list, tuple)) and len(ex) >= 2:
            a, b = _safe_float(ex[0], 0.0), _safe_float(ex[1], 0.0)
        elif isinstance(ex, dict):
            a = _safe_float(ex.get("start_s", ex.get("start", ex.get("t0", 0.0))), 0.0)
            b = _safe_float(ex.get("end_s", ex.get("end", ex.get("t1", 0.0))), 0.0)
        else:
            continue
        if b > a:
            cuts.append((max(base_start, a), min(base_end, b)))
    cuts.sort()
    kept: list[tuple[float, float]] = []
    cursor = base_start
    for c0, c1 in cuts:
        if c0 > cursor + 0.04:
            kept.append((cursor, c0))
        cursor = max(cursor, c1)
    if base_end > cursor + 0.04:
        kept.append((cursor, base_end))
    return kept


def _normalize_color_cfg(raw_color) -> dict:
    if isinstance(raw_color, bool):
        return {"enabled": raw_color, "saturation": 1.12, "contrast": 1.04, "brightness": 0.0}
    if not isinstance(raw_color, dict):
        return {"enabled": False, "saturation": 1.0, "contrast": 1.0, "brightness": 0.0}
    enabled = bool(raw_color.get("enabled", True))
    sat = round(_clamp(_safe_float(raw_color.get("saturation", 1.12), 1.12), 0.5, 2.0), 3)
    con = round(_clamp(_safe_float(raw_color.get("contrast", 1.04), 1.04), 0.5, 2.0), 3)
    bri = round(_clamp(_safe_float(raw_color.get("brightness", 0.0), 0.0), -0.3, 0.3), 3)
    return {"enabled": enabled, "saturation": sat, "contrast": con, "brightness": bri}


def _color_is_active(cfg: dict | None) -> bool:
    if not isinstance(cfg, dict) or not cfg.get("enabled"):
        return False
    return (
        abs(_safe_float(cfg.get("saturation", 1.0), 1.0) - 1.0) >= 0.005
        or abs(_safe_float(cfg.get("contrast", 1.0), 1.0) - 1.0) >= 0.005
        or abs(_safe_float(cfg.get("brightness", 0.0), 0.0)) >= 0.005
    )


def _assert_safe_output_path(output_path: Path, project_dir: Path | None, source_paths: list[Path]) -> None:
    """Strictly prevents overwriting or writing into `videos/` or any source clip file."""
    resolved_out = output_path.resolve()
    if project_dir is not None:
        videos_dir = (project_dir / "videos").resolve()
        try:
            if resolved_out == videos_dir or resolved_out.is_relative_to(videos_dir):
                raise ValueError(f"安全拦截：成片禁止输出到 videos/ 原片目录 ({resolved_out})")
        except ValueError:
            raise
        except Exception:
            pass
    for sp in source_paths:
        try:
            if resolved_out == sp.resolve():
                raise ValueError(f"安全拦截：成片路径与原始素材冲突，禁止覆写原片 ({resolved_out})")
        except ValueError:
            raise
        except Exception:
            pass


def parse_edit_plan(
    raw_plan: dict,
    *,
    global_rules: dict | None = None,
    probe_media: bool = True,
) -> dict:
    """
    Validates and normalizes a raw `edit_plan` dict into an executable render specification.
    Never modifies files under `videos/`.
    """
    if not isinstance(raw_plan, dict):
        raise ValueError("edit_plan 必须是 JSON 对象 (dict)")

    plan = merge_global_rules_into_plan(raw_plan, global_rules)

    proj_dir_raw = str(plan.get("project_dir") or "").strip()
    project_dir = Path(proj_dir_raw).resolve() if proj_dir_raw else None
    if project_dir is not None and not project_dir.is_dir():
        raise ValueError(f"project_dir 不存在或不是目录: {project_dir}")

    scanned_proj = scan_story_project(project_dir) if project_dir is not None else None
    scanned_segs = (scanned_proj or {}).get("segments") or []

    proj_name = str(plan.get("project_name") or (project_dir.name if project_dir else "story_project")).strip()
    safe_proj_name = sanitize_filename_part(proj_name, fallback="story_project")

    explicit_dims = (plan.get("width") is not None) or (plan.get("height") is not None)
    auto_mixed_res_720p = bool(plan.get("auto_mixed_res_720p", True))
    mixed_res_auto_720p = False
    width = max(64, _safe_int(plan.get("width", DEFAULT_WIDTH), DEFAULT_WIDTH))
    height = max(64, _safe_int(plan.get("height", DEFAULT_HEIGHT), DEFAULT_HEIGHT))
    if width % 2 == 1:
        width -= 1
    if height % 2 == 1:
        height -= 1
    fps = _clamp(_safe_float(plan.get("fps", DEFAULT_FPS), DEFAULT_FPS), 12.0, 60.0)

    raw_output = str(plan.get("output_path") or "").strip()
    if raw_output:
        output_path = Path(raw_output)
        if not output_path.is_absolute() and project_dir is not None:
            output_path = project_dir / output_path
    elif project_dir is not None:
        output_path = project_dir / "merged" / f"{safe_proj_name}_AI精剪成片.mp4"
    else:
        raise ValueError("edit_plan 必须提供 project_dir 或 output_path")

    # Auto-lufs config
    raw_lufs = plan.get("auto_lufs")
    if isinstance(raw_lufs, bool):
        lufs_cfg = {"enabled": raw_lufs}
    elif isinstance(raw_lufs, dict):
        lufs_cfg = dict(raw_lufs)
    else:
        lufs_cfg = {"enabled": True}
    auto_lufs = {
        "enabled": bool(lufs_cfg.get("enabled", True)),
        "target_lufs": (
            _clamp(_safe_float(lufs_cfg["target_lufs"]), -30.0, -8.0)
            if lufs_cfg.get("target_lufs") is not None
            else None
        ),
        "max_gain_db": _clamp(_safe_float(lufs_cfg.get("max_gain_db", 18.0), 18.0), 0.0, 30.0),
        "min_gain_db": _clamp(_safe_float(lufs_cfg.get("min_gain_db", -12.0), -12.0), -30.0, 0.0),
        "limiter_limit": round(_clamp(_safe_float(lufs_cfg.get("limiter_limit", 0.95), 0.95), 0.5, 1.0), 3),
    }

    # Global plan color config
    plan_color = _normalize_color_cfg(plan.get("color"))

    # Watermark config
    raw_wm = plan.get("watermark")
    wm_warning = ""
    watermark = {"enabled": False, "path": "", "opacity": 1.0}
    if isinstance(raw_wm, dict) and bool(raw_wm.get("enabled")):
        wm_path_str = str(raw_wm.get("path") or "").strip()
        wm_from_global = bool(raw_wm.get("_from_global", False))
        if wm_path_str:
            wm_p = Path(wm_path_str)
            if not wm_p.is_absolute() and project_dir is not None:
                wm_p = project_dir / wm_p
            if wm_p.is_file():
                watermark = {
                    "enabled": True,
                    "path": str(wm_p.resolve()),
                    "opacity": round(_clamp(_safe_float(raw_wm.get("opacity", 1.0), 1.0), 0.05, 1.0), 2),
                }
            elif wm_from_global:
                wm_warning = f"全局水印文件不存在，已自动跳过: {wm_path_str}"
            else:
                raise ValueError(f"指定的水印 PNG 文件不存在: {wm_path_str}")
        elif not wm_from_global:
            wm_warning = "水印已开启但未设置路径，已自动跳过"

    # Subtitles config (ASS)
    raw_sub = plan.get("subtitles")
    subtitles = {"enabled": False, "ass_path": "", "ass_content": ""}
    if isinstance(raw_sub, str) and raw_sub.strip():
        raw_sub = {"ass_path": raw_sub.strip()}
    if isinstance(raw_sub, dict):
        ass_content = str(raw_sub.get("ass_content") or "")
        ass_path_str = str(raw_sub.get("ass_path") or raw_sub.get("path") or "").strip()
        if ass_path_str:
            ap = Path(ass_path_str)
            if not ap.is_absolute() and project_dir is not None:
                ap = project_dir / ap
            if not ap.is_file():
                raise ValueError(f"指定的 ASS 字幕文件不存在: {ass_path_str}")
            subtitles = {"enabled": True, "ass_path": str(ap.resolve()), "ass_content": ""}
        elif ass_content.strip():
            subtitles = {"enabled": True, "ass_path": "", "ass_content": ass_content}

    # Resolve clips
    raw_clips = plan.get("clips")
    if raw_clips is None or raw_clips == "auto" or (isinstance(raw_clips, list) and len(raw_clips) == 0):
        if not scanned_segs:
            raise ValueError("edit_plan 未提供 clips，且项目目录下未找到可用分镜视频")
        raw_clips = []
        for seg in scanned_segs:
            if seg.get("completed") and seg.get("video_path"):
                role = "oral" if seg.get("platform") == "flow" else "story"
                raw_clips.append({
                    "id": seg.get("clean_stem") or seg.get("name"),
                    "source": seg["video_path"],
                    "role": role,
                })
        if not raw_clips:
            raise ValueError("当前项目尚无已完成的视频片段可供合拼")

    if not isinstance(raw_clips, list):
        raise ValueError("edit_plan.clips 必须是列表")

    media_info_cache: dict[str, dict] = {}

    def _get_media_info_cached(p: Path) -> dict:
        key = str(p)
        if key not in media_info_cache:
            if probe_media:
                media_info_cache[key] = FFmpegHelper.get_media_info(p)
            else:
                media_info_cache[key] = {"duration": 10.0, "width": width, "height": height, "fps": fps, "has_audio": True}
        return media_info_cache[key]

    # Pre-resolve source dimensions so 540P (PixVerse) + 720P/1080P mixed edits
    # auto-align canvas to 720x1280 before normalizing blur_boxes.
    pre_resolved_clips: list[tuple[dict, Path, dict]] = []
    has_low_res_clip = False
    low_res_landscape = False
    for c_idx, raw_c in enumerate(raw_clips, start=1):
        if isinstance(raw_c, (str, int)):
            raw_c = {"source": raw_c}
        if not isinstance(raw_c, dict):
            raise ValueError(f"clips[{c_idx - 1}] 必须是对象或文件路径")
        src_ref = (
            raw_c.get("source")
            or raw_c.get("video_path")
            or raw_c.get("path")
            or raw_c.get("file")
            or raw_c.get("segment_name")
        )
        src_path = resolve_clip_source(src_ref, project_dir=project_dir, scanned_segments=scanned_segs)
        minfo = _get_media_info_cached(src_path)
        src_w = _safe_int(raw_c.get("source_width") or minfo.get("width"), 0)
        src_h = _safe_int(raw_c.get("source_height") or minfo.get("height"), 0)
        if src_w > 0 and src_h > 0 and min(src_w, src_h) <= LOW_RES_SHORT_EDGE_THRESHOLD:
            has_low_res_clip = True
            if src_w > src_h:
                low_res_landscape = True
        pre_resolved_clips.append((raw_c, src_path, minfo))

    if has_low_res_clip and auto_mixed_res_720p and not explicit_dims:
        if low_res_landscape and width > height:
            width = MIXED_RES_540P_TARGET_HEIGHT
            height = MIXED_RES_540P_TARGET_WIDTH
        else:
            width = MIXED_RES_540P_TARGET_WIDTH
            height = MIXED_RES_540P_TARGET_HEIGHT
        mixed_res_auto_720p = True

    normalized_clips: list[dict] = []
    source_paths_used: list[Path] = []

    for c_idx, (raw_c, src_path, minfo) in enumerate(pre_resolved_clips, start=1):
        source_paths_used.append(src_path)
        src_dur = max(0.1, _safe_float(raw_c.get("source_duration") or minfo.get("duration"), 10.0))
        src_w = _safe_int(raw_c.get("source_width") or minfo.get("width"), 0)
        src_h = _safe_int(raw_c.get("source_height") or minfo.get("height"), 0)
        has_audio = bool(minfo.get("has_audio", True))

        # Determine trim interval(s)
        intervals: list[tuple[float, float]] = []
        multi_trim_mode = False
        if isinstance(raw_c.get("trims"), list) and raw_c["trims"]:
            multi_trim_mode = True
            for tr in raw_c["trims"]:
                if isinstance(tr, (list, tuple)) and len(tr) >= 2:
                    t0 = max(0.0, _safe_float(tr[0], 0.0))
                    t1 = min(src_dur, _safe_float(tr[1], src_dur)) if tr[1] is not None else src_dur
                    if t1 > t0 + 0.04:
                        intervals.append((t0, t1))
        elif isinstance(raw_c.get("trim"), (list, tuple)) and len(raw_c["trim"]) >= 2:
            t0 = max(0.0, _safe_float(raw_c["trim"][0], 0.0))
            t1 = min(src_dur, _safe_float(raw_c["trim"][1], src_dur)) if raw_c["trim"][1] is not None else src_dur
            if t1 > t0 + 0.04:
                intervals.append((t0, t1))
        elif any(k in raw_c for k in ("start_s", "end_s", "cut_in", "cut_out")):
            t0 = max(0.0, _safe_float(raw_c.get("start_s", raw_c.get("cut_in", 0.0)), 0.0))
            raw_end = raw_c.get("end_s", raw_c.get("cut_out", None))
            t1 = min(src_dur, _safe_float(raw_end, src_dur)) if raw_end is not None else src_dur
            if t1 > t0 + 0.04:
                intervals.append((t0, t1))
        else:
            intervals.append((0.0, src_dur))

        # Apply exclude_ranges / cuts if provided
        excludes = raw_c.get("exclude_ranges") or raw_c.get("cuts")
        if isinstance(excludes, list) and excludes:
            multi_trim_mode = True
            expanded: list[tuple[float, float]] = []
            for a, b in intervals:
                expanded.extend(_subtract_exclude_ranges(a, b, excludes))
            intervals = expanded

        if not intervals:
            continue

        # Gain (accepts gain_db or linear volume multiplier)
        gain_db = _safe_float(raw_c.get("gain_db", 0.0), 0.0)
        if "volume" in raw_c and raw_c["volume"] is not None and "gain_db" not in raw_c:
            import math
            vol_lin = max(0.001, _safe_float(raw_c["volume"], 1.0))
            gain_db = 20.0 * math.log10(vol_lin)
        gain_db = round(_clamp(gain_db, -40.0, 30.0), 2)

        speed = round(_clamp(_safe_float(raw_c.get("speed", 1.0), 1.0), 0.25, 4.0), 3)
        muted = bool(raw_c.get("mute", False) or raw_c.get("muted", False))
        clip_auto_lufs = bool(raw_c.get("auto_lufs", True)) and not muted
        role = str(raw_c.get("role") or "story").strip().lower()
        fade_in_s = round(_clamp(_safe_float(raw_c.get("fade_in_s", 0.02), 0.02), 0.0, 2.0), 3)
        fade_out_s = round(_clamp(_safe_float(raw_c.get("fade_out_s", 0.02), 0.02), 0.0, 2.0), 3)
        clip_color = _normalize_color_cfg(raw_c["color"]) if raw_c.get("color") is not None else dict(plan_color)

        # L-cut / J-cut config
        raw_lcut = raw_c.get("l_cut") if isinstance(raw_c.get("l_cut"), dict) else {}
        audio_lead_in_s = round(_clamp(_safe_float(raw_lcut.get("audio_lead_in_s", raw_lcut.get("lead_s", raw_c.get("audio_lead_in_s", 0.0))), 0.0), 0.0, 10.0), 3)
        audio_tail_out_s = round(_clamp(_safe_float(raw_lcut.get("audio_tail_out_s", raw_lcut.get("tail_s", raw_c.get("audio_tail_out_s", 0.0))), 0.0), 0.0, 10.0), 3)

        ind_audio_source: Path | None = None
        if raw_lcut.get("audio_source"):
            ind_audio_source = resolve_clip_source(raw_lcut["audio_source"], project_dir=project_dir, scanned_segments=scanned_segs)
            source_paths_used.append(ind_audio_source)
        ind_audio_trim = raw_c.get("audio_trim")
        ind_a_start = raw_lcut.get("audio_start_s", raw_lcut.get("audio_start"))
        ind_a_end = raw_lcut.get("audio_end_s", raw_lcut.get("audio_end"))
        if isinstance(ind_audio_trim, (list, tuple)) and len(ind_audio_trim) >= 2:
            ind_a_start = ind_audio_trim[0]
            ind_a_end = ind_audio_trim[1]

        base_id = str(raw_c.get("id") or f"clip_{c_idx:02d}").strip()
        for sub_idx, (t0, t1) in enumerate(intervals, start=1):
            sub_dur = max(0.05, (t1 - t0) / speed)
            clip_id = base_id if len(intervals) == 1 else f"{base_id}_p{sub_idx}"

            # Normalize blur boxes
            box_offset = t0 if multi_trim_mode else 0.0
            blur_boxes = normalize_blur_boxes(
                raw_c.get("blur_boxes"),
                width=width,
                height=height,
                time_offset=box_offset,
                max_duration=sub_dur,
            )

            # Restrict cross-clip L-cut bleed to first/last sub-clip and available source span
            eff_lead = audio_lead_in_s if (sub_idx == 1 and not muted and has_audio) else 0.0
            eff_tail = audio_tail_out_s if (sub_idx == len(intervals) and not muted and has_audio) else 0.0
            eff_lead = min(eff_lead, t0)
            eff_tail = min(eff_tail, max(0.0, src_dur - t1))

            a_start_val = max(0.0, _safe_float(ind_a_start, t0)) if ind_a_start is not None else None
            a_end_val = max(0.0, _safe_float(ind_a_end, t1)) if ind_a_end is not None else None

            normalized_clips.append({
                "index": len(normalized_clips) + 1,
                "id": clip_id,
                "source": str(src_path),
                "source_name": src_path.name,
                "source_duration": round(src_dur, 3),
                "source_width": src_w,
                "source_height": src_h,
                "has_audio": has_audio,
                "role": role,
                "start_s": round(t0, 3),
                "end_s": round(t1, 3),
                "out_duration_s": round(sub_dur, 3),
                "speed": speed,
                "mute": muted,
                "gain_db": gain_db,
                "auto_lufs": clip_auto_lufs,
                "fade_in_s": min(fade_in_s, round(sub_dur * 0.4, 3)),
                "fade_out_s": min(fade_out_s, round(sub_dur * 0.4, 3)),
                "color": clip_color,
                "blur_boxes": blur_boxes,
                "l_cut": {
                    "audio_lead_in_s": round(eff_lead, 3),
                    "audio_tail_out_s": round(eff_tail, 3),
                    "audio_source": str(ind_audio_source) if ind_audio_source else "",
                    "audio_start_s": round(a_start_val, 3) if a_start_val is not None else None,
                    "audio_end_s": round(a_end_val, 3) if a_end_val is not None else None,
                },
            })

    if not normalized_clips:
        raise ValueError("裁剪后没有剩余有效视频片段")

    # Safety check: output path MUST NEVER collide with videos/ or any source file
    _assert_safe_output_path(output_path, project_dir, source_paths_used)

    # Normalize BGM tracks
    raw_bgms = plan.get("bgm_tracks")
    if raw_bgms is None and plan.get("bgm"):
        raw_bgms = [plan["bgm"]] if isinstance(plan["bgm"], dict) else plan["bgm"]
    bgm_tracks: list[dict] = []
    for b_idx, bgm in enumerate(raw_bgms or [], start=1):
        if isinstance(bgm, str) and bgm.strip():
            bgm = {"path": bgm.strip()}
        if not isinstance(bgm, dict):
            continue
        bpath_str = str(bgm.get("path") or bgm.get("source") or "").strip()
        if not bpath_str:
            continue
        bp = Path(bpath_str)
        if not bp.is_absolute() and project_dir is not None:
            bp = project_dir / bp
        if not bp.is_file():
            raise ValueError(f"配乐文件不存在 (bgm_tracks[{b_idx - 1}]): {bpath_str}")
        role = str(bgm.get("role") or "bgm").strip().lower()
        if role not in ("bgm", "song_lead"):
            role = "bgm"
        is_song_lead = (role == "song_lead")
        default_vol = 1.0 if is_song_lead else 0.15
        vol = _clamp(_safe_float(bgm.get("volume", default_vol), default_vol), 0.005, 1.5)
        if "volume_db" in bgm and bgm["volume_db"] is not None:
            vol = _clamp(10.0 ** (_safe_float(bgm["volume_db"], -16.0) / 20.0), 0.005, 1.5)
        default_fi = 0.15 if is_song_lead else 0.6
        default_fo = 0.8 if is_song_lead else 1.0
        default_loop = not is_song_lead
        default_duck = not is_song_lead
        replace_orig = bool(bgm.get("replace_original_audio", is_song_lead))
        orig_audio_vol = round(_clamp(_safe_float(bgm.get("orig_audio_volume", 0.0), 0.0), 0.0, 1.0), 4)
        bgm_tracks.append({
            "index": b_idx,
            "path": str(bp.resolve()),
            "role": role,
            "start_s": max(0.0, _safe_float(bgm.get("start_s", 0.0), 0.0)),
            "end_s": (_safe_float(bgm["end_s"]) if bgm.get("end_s") is not None else None),
            "source_start_s": max(0.0, _safe_float(bgm.get("source_start_s", 0.0), 0.0)),
            "volume": round(vol, 4),
            "fade_in_s": round(_clamp(_safe_float(bgm.get("fade_in_s", default_fi), default_fi), 0.0, 10.0), 3),
            "fade_out_s": round(_clamp(_safe_float(bgm.get("fade_out_s", default_fo), default_fo), 0.0, 10.0), 3),
            "loop": bool(bgm.get("loop", default_loop)),
            "ducking": bool(bgm.get("ducking", default_duck)),
            "replace_original_audio": replace_orig,
            "orig_audio_volume": orig_audio_vol,
            "duck_threshold": round(_clamp(_safe_float(bgm.get("duck_threshold", 0.02), 0.02), 0.001, 0.5), 4),
            "duck_ratio": round(_clamp(_safe_float(bgm.get("duck_ratio", 4.0), 4.0), 1.2, 20.0), 2),
            "duck_attack": round(_clamp(_safe_float(bgm.get("duck_attack", 20.0), 20.0), 1.0, 500.0), 1),
            "duck_release": round(_clamp(_safe_float(bgm.get("duck_release", 350.0), 350.0), 20.0, 3000.0), 1),
        })

    cpu_cnt = os.cpu_count() or 4
    default_workers = max(1, min(4, cpu_cnt // 2 or 2))
    max_workers = max(1, min(8, _safe_int(plan.get("max_workers", default_workers), default_workers)))

    summary_path = output_path.parent / f"{safe_proj_name}_AI精剪摘要.json"

    return {
        "project_dir": str(project_dir) if project_dir else "",
        "project_name": proj_name,
        "safe_project_name": safe_proj_name,
        "output_path": str(output_path.resolve()),
        "summary_path": str(summary_path.resolve()),
        "width": width,
        "height": height,
        "mixed_res_auto_720p": mixed_res_auto_720p,
        "fps": fps,
        "hw_accel": bool(plan.get("hw_accel", True)),
        "max_workers": max_workers,
        "auto_lufs": auto_lufs,
        "color": plan_color,
        "watermark": watermark,
        "watermark_warning": wm_warning,
        "subtitles": subtitles,
        "bgm_tracks": bgm_tracks,
        "clips": normalized_clips,
    }


def measure_audio_lufs(
    media_path: Path | str,
    *,
    start_s: float | None = None,
    end_s: float | None = None,
    ffmpeg_bin: str | None = None,
) -> float | None:
    """Measures Integrated Loudness (LUFS) via fast audio-only FFmpeg `ebur128`, with `volumedetect` fallback."""
    ff = ffmpeg_bin or FFmpegHelper.get_ffmpeg_path()
    cmd = [ff, "-hide_banner", "-nostats"]
    if start_s is not None and start_s > 0.0:
        cmd.extend(["-ss", f"{start_s:.3f}"])
    if end_s is not None and (start_s is None or end_s > start_s):
        dur = end_s - (start_s or 0.0)
        cmd.extend(["-t", f"{dur:.3f}"])
    cmd.extend([
        "-i", str(media_path),
        "-map", "0:a:0?",
        "-vn",
        "-af", "ebur128=framelog=quiet",
        "-f", "null", "-",
    ])
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            creationflags=_SUBPROCESS_FLAGS,
        )
        stderr_txt = (res.stderr or b"").decode("utf-8", errors="replace")
        matches = _EBUR128_I_RE.findall(stderr_txt)
        if matches:
            val = float(matches[-1])
            if val > -68.0:
                return round(val, 2)
    except Exception:
        pass

    # Fallback for very short clips (< 0.4s) where ebur128 returns -70 LUFS
    cmd2 = [ff, "-hide_banner", "-nostats"]
    if start_s is not None and start_s > 0.0:
        cmd2.extend(["-ss", f"{start_s:.3f}"])
    if end_s is not None and (start_s is None or end_s > start_s):
        cmd2.extend(["-t", f"{end_s - (start_s or 0.0):.3f}"])
    cmd2.extend([
        "-i", str(media_path),
        "-map", "0:a:0?",
        "-vn",
        "-af", "volumedetect",
        "-f", "null", "-",
    ])
    try:
        res2 = subprocess.run(
            cmd2,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=20,
            creationflags=_SUBPROCESS_FLAGS,
        )
        stderr_txt2 = (res2.stderr or b"").decode("utf-8", errors="replace")
        m2 = _MEAN_VOL_RE.search(stderr_txt2)
        if m2:
            val2 = float(m2.group(1))
            if val2 > -85.0:
                return round(val2, 2)
    except Exception:
        pass
    return None


def compute_auto_lufs_gains(
    clips: list[dict],
    measured_lufs: dict[int, float | None],
    auto_lufs_cfg: dict,
) -> tuple[float | None, dict[int, float]]:
    """
    Computes target reference LUFS (anchored to main story clips so quiet oral clips are lifted up)
    and per-clip auto gain adjustments in dB.
    """
    gains: dict[int, float] = {int(c["index"]): 0.0 for c in clips}
    if not auto_lufs_cfg.get("enabled", True):
        return None, gains

    oral_roles = {"oral", "ending", "outro", "flow_oral", "flow"}
    active_all: list[tuple[int, float, str]] = []
    for c in clips:
        idx = int(c["index"])
        if c.get("mute") or not c.get("has_audio", True):
            continue
        val = measured_lufs.get(idx)
        if val is not None and val > -55.0:
            active_all.append((idx, float(val), str(c.get("role") or "story").lower()))

    if not active_all:
        return None, gains

    if auto_lufs_cfg.get("target_lufs") is not None:
        target = float(auto_lufs_cfg["target_lufs"])
    else:
        story_vals = [v for (_i, v, r) in active_all if r not in oral_roles]
        ref_pool = story_vals if story_vals else [v for (_i, v, _r) in active_all]
        max_v = max(ref_pool)
        # Filter out quiet outlier clips (e.g. untagged quiet oral clip > 8 dB below main story)
        main_cluster = [v for v in ref_pool if v >= max_v - 8.0]
        if not main_cluster:
            main_cluster = ref_pool
        target = sum(main_cluster) / len(main_cluster)
        target = _clamp(target, -24.0, -11.0)

    target = round(target, 2)
    max_g = _safe_float(auto_lufs_cfg.get("max_gain_db", 18.0), 18.0)
    min_g = _safe_float(auto_lufs_cfg.get("min_gain_db", -12.0), -12.0)

    for c in clips:
        idx = int(c["index"])
        if not c.get("auto_lufs", True) or c.get("mute") or not c.get("has_audio", True):
            continue
        val = measured_lufs.get(idx)
        if val is None or val <= -55.0:
            continue
        delta = target - float(val)
        if abs(delta) < 0.25:
            delta = 0.0
        gains[idx] = round(_clamp(delta, min_g, max_g), 2)

    return target, gains


def _build_atempo_chain(speed: float) -> list[str]:
    """Builds a valid chain of FFmpeg `atempo` filters (each stage in [0.5, 2.0])."""
    spd = _clamp(float(speed), 0.25, 4.0)
    if abs(spd - 1.0) < 0.005:
        return []
    chain: list[str] = []
    rem = spd
    while rem > 2.0:
        chain.append("atempo=2.0")
        rem /= 2.0
    while rem < 0.5:
        chain.append("atempo=0.5")
        rem /= 0.5
    if abs(rem - 1.0) >= 0.005:
        chain.append(f"atempo={rem:.5f}")
    return chain


def _render_single_clip(
    clip: dict,
    out_clip_path: Path,
    *,
    width: int,
    height: int,
    fps: float,
    encoder: str,
    auto_gain_db: float,
    limiter_limit: float,
    inline_watermark: dict | None,
    ffmpeg_bin: str,
    is_cancelled_cb=None,
) -> dict:
    """Renders one normalized intermediate clip (1080x1920 @ 24fps, AAC 48kHz 192k)."""
    start_s = float(clip["start_s"])
    end_s = float(clip["end_s"])
    src_span = max(0.05, end_s - start_s)
    speed = float(clip["speed"])
    out_dur = max(0.05, src_span / speed)
    muted = bool(clip["mute"])
    has_audio = bool(clip.get("has_audio", True))
    lcut = clip.get("l_cut") or {}
    ind_a_src = str(lcut.get("audio_source") or "").strip()
    ind_a_start = lcut.get("audio_start_s")
    ind_a_end = lcut.get("audio_end_s")
    use_separate_audio = (not muted) and (bool(ind_a_src) or ind_a_start is not None or ind_a_end is not None)

    cmd = [
        ffmpeg_bin,
        "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{start_s:.3f}",
        "-t", f"{src_span:.3f}",
        "-i", clip["source"],
    ]

    next_input_idx = 1
    audio_in_label = ""
    if muted or (not has_audio and not use_separate_audio):
        cmd.extend(["-f", "lavfi", "-t", f"{out_dur:.3f}", "-i", f"anullsrc=r={DEFAULT_AUDIO_RATE}:cl=stereo"])
        audio_in_label = f"[{next_input_idx}:a]"
        next_input_idx += 1
    elif use_separate_audio:
        a_src_file = ind_a_src or clip["source"]
        a_s0 = float(ind_a_start) if ind_a_start is not None else start_s
        a_span = (
            max(0.05, float(ind_a_end) - a_s0)
            if ind_a_end is not None and float(ind_a_end) > a_s0
            else src_span
        )
        cmd.extend(["-ss", f"{a_s0:.3f}", "-t", f"{a_span:.3f}", "-i", a_src_file])
        audio_in_label = f"[{next_input_idx}:a]"
        next_input_idx += 1
    else:
        audio_in_label = "[0:a]"

    wm_idx = -1
    if inline_watermark and inline_watermark.get("enabled") and inline_watermark.get("path"):
        cmd.extend(["-i", inline_watermark["path"]])
        wm_idx = next_input_idx
        next_input_idx += 1

    # Video filter chain (apply speed BEFORE fps so output stays strict CFR 24fps)
    pts_expr = f"(PTS-STARTPTS)/{speed:.5f}" if abs(speed - 1.0) >= 0.005 else "PTS-STARTPTS"
    src_w = _safe_int(clip.get("source_width"), 0)
    src_h = _safe_int(clip.get("source_height"), 0)
    upscaling_low_res = (
        src_w > 0
        and src_h > 0
        and min(src_w, src_h) <= LOW_RES_SHORT_EDGE_THRESHOLD
        and min(width, height) >= 700
    )
    scale_filter = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos"
        if upscaling_low_res
        else f"scale={width}:{height}:force_original_aspect_ratio=decrease"
    )
    vf_parts = [
        f"setpts={pts_expr}",
        scale_filter,
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black",
        f"fps={fps:g}",
        "setsar=1",
    ]
    if upscaling_low_res:
        vf_parts.append("unsharp=3:3:0.35:3:3:0.0")
    color_cfg = clip.get("color") or {}
    if _color_is_active(color_cfg):
        vf_parts.append(
            f"eq=saturation={color_cfg['saturation']:.3f}:contrast={color_cfg['contrast']:.3f}:brightness={color_cfg['brightness']:.3f}"
        )

    fc_chains: list[str] = [f"[0:v]{','.join(vf_parts)}[v_base]"]
    cur_v = "[v_base]"

    # Local Gaussian blur boxes
    for b_idx, box in enumerate(clip.get("blur_boxes") or []):
        m_lbl = f"[vm_{b_idx}]"
        b_lbl = f"[vb_{b_idx}]"
        bl_lbl = f"[vbl_{b_idx}]"
        out_lbl = f"[va_{b_idx}]"
        fc_chains.append(f"{cur_v}split=2{m_lbl}{b_lbl}")
        fc_chains.append(
            f"{b_lbl}crop=w={box['w']}:h={box['h']}:x={box['x']}:y={box['y']},gblur=sigma={box['sigma']:.2f}:steps=2{bl_lbl}"
        )
        fc_chains.append(
            f"{m_lbl}{bl_lbl}overlay=x={box['x']}:y={box['y']}:enable='between(t,{box['t0']:.3f},{box['t1']:.3f})'{out_lbl}"
        )
        cur_v = out_lbl

    # Inline top-layer watermark PNG (when no ASS subtitles require post-concat pass)
    if wm_idx >= 0:
        op = float(inline_watermark.get("opacity", 1.0))
        wm_chain = f"[{wm_idx}:v]format=rgba,scale={width}:{height}:flags=lanczos"
        if op < 0.995:
            wm_chain += f",colorchannelmixer=aa={op:.3f}"
        wm_chain += "[v_wm]"
        fc_chains.append(wm_chain)
        fc_chains.append(f"{cur_v}[v_wm]overlay=0:0[v_out]")
        cur_v = "[v_out]"

    # Audio filter chain
    af_parts = [
        "asetpts=PTS-STARTPTS",
        f"aformat=sample_rates={DEFAULT_AUDIO_RATE}:channel_layouts=stereo",
    ]
    total_gain_db = round(float(clip.get("gain_db", 0.0)) + float(auto_gain_db), 2)
    if not muted and (has_audio or use_separate_audio):
        if abs(speed - 1.0) >= 0.005:
            af_parts.extend(_build_atempo_chain(speed))
        if abs(total_gain_db) >= 0.05:
            af_parts.append(f"volume={total_gain_db:+.2f}dB")
        fi = float(clip.get("fade_in_s", 0.0))
        fo = float(clip.get("fade_out_s", 0.0))
        if fi > 0.004:
            af_parts.append(f"afade=t=in:st=0:d={fi:.3f}")
        if fo > 0.004 and out_dur > fo + 0.02:
            af_parts.append(f"afade=t=out:st={max(0.0, out_dur - fo):.3f}:d={fo:.3f}")
        af_parts.append(f"alimiter=limit={limiter_limit:.3f}:level=disabled")

    # Guarantee exact audio length matching video duration for drift-free concat
    af_parts.append("apad")
    af_parts.append(f"atrim=0:{out_dur:.3f}")
    fc_chains.append(f"{audio_in_label}{','.join(af_parts)}[a_out]")

    filter_complex = ";".join(fc_chains)

    def _run_with_encoder(enc_name: str) -> tuple[int, bytes, bytes, bool]:
        full_cmd = list(cmd) + [
            "-filter_complex", filter_complex,
            "-map", cur_v,
            "-map", "[a_out]",
            *build_video_encoder_args(enc_name),
            "-c:a", "aac",
            "-ar", str(DEFAULT_AUDIO_RATE),
            "-ac", "2",
            "-b:a", DEFAULT_AUDIO_BITRATE,
            "-avoid_negative_ts", "make_zero",
            "-shortest",
            str(out_clip_path),
        ]
        return FFmpegHelper.run_cancellable(full_cmd, timeout=600, is_cancelled_cb=is_cancelled_cb)

    used_encoder = encoder
    rc, _out, err, cancelled = _run_with_encoder(encoder)
    if cancelled:
        raise RuntimeError("剪辑任务已取消")

    if (rc != 0 or not out_clip_path.is_file() or out_clip_path.stat().st_size < 1024) and encoder != SW_FALLBACK_ENCODER:
        # Seamless runtime fallback to libx264 if GPU session limit or driver issue occurs
        try:
            if out_clip_path.exists():
                out_clip_path.unlink()
        except OSError:
            pass
        used_encoder = SW_FALLBACK_ENCODER
        rc, _out, err, cancelled = _run_with_encoder(SW_FALLBACK_ENCODER)
        if cancelled:
            raise RuntimeError("剪辑任务已取消")

    if rc != 0 or not out_clip_path.is_file() or out_clip_path.stat().st_size < 1024:
        err_txt = (err or b"").decode("utf-8", errors="replace").strip()[:350]
        raise RuntimeError(f"片段 #{clip['index']} ({clip['source_name']}) 渲染失败: {err_txt}")

    actual_dur = FFmpegHelper.get_media_duration(out_clip_path)
    if actual_dur <= 0:
        actual_dur = out_dur

    return {
        "index": clip["index"],
        "path": str(out_clip_path),
        "duration_sec": round(actual_dur, 3),
        "encoder": used_encoder,
        "total_gain_db": 0.0 if muted else total_gain_db,
    }


def _extract_lcut_spill_audio(
    clip: dict,
    spill_start: float,
    spill_dur: float,
    out_wav_path: Path,
    *,
    total_gain_db: float,
    limiter_limit: float,
    fade_type: str,
    ffmpeg_bin: str,
    is_cancelled_cb=None,
) -> bool:
    """Extracts a cross-clip L-cut / J-cut audio spill segment into a WAV file."""
    af = [
        "asetpts=PTS-STARTPTS",
        f"aformat=sample_rates={DEFAULT_AUDIO_RATE}:channel_layouts=stereo",
    ]
    if abs(total_gain_db) >= 0.05:
        af.append(f"volume={total_gain_db:+.2f}dB")
    fd = min(0.15, max(0.02, spill_dur * 0.3))
    if fade_type == "in":
        af.append(f"afade=t=in:st=0:d={fd:.3f}")
    else:
        af.append(f"afade=t=out:st={max(0.0, spill_dur - fd):.3f}:d={fd:.3f}")
    af.append(f"alimiter=limit={limiter_limit:.3f}:level=disabled")

    cmd = [
        ffmpeg_bin,
        "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{spill_start:.3f}",
        "-t", f"{spill_dur:.3f}",
        "-i", clip["source"],
        "-map", "0:a:0?",
        "-vn",
        "-af", ",".join(af),
        "-c:a", "pcm_s16le",
        str(out_wav_path),
    ]
    rc, _o, _e, cancelled = FFmpegHelper.run_cancellable(cmd, timeout=120, is_cancelled_cb=is_cancelled_cb)
    return (not cancelled) and rc == 0 and out_wav_path.is_file() and out_wav_path.stat().st_size > 128


def _assemble_master_output(
    rendered_clips: list[dict],
    lcut_spills: list[dict],
    plan: dict,
    *,
    tmp_dir: Path,
    encoder: str,
    watermark_already_inline: bool,
    ffmpeg_bin: str,
    is_cancelled_cb=None,
) -> tuple[Path, str]:
    """Concatenates intermediate clips and applies any master-level ASS subtitles, watermark, L-cut spills, or BGM."""
    output_path = Path(plan["output_path"])
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_final = output_path.with_name(f".ai_edit_tmp_{uuid.uuid4().hex[:8]}.mp4")

    concat_list = tmp_dir / "concat_list.txt"
    concat_lines = []
    for rc in rendered_clips:
        escaped = str(Path(rc["path"]).resolve()).replace("\\", "/").replace("'", "'\\''")
        concat_lines.append(f"file '{escaped}'")
    concat_list.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")

    total_dur = sum(float(rc["duration_sec"]) for rc in rendered_clips)
    sub_cfg = plan["subtitles"]
    wm_cfg = plan["watermark"]
    bgm_tracks = plan["bgm_tracks"]
    limiter_limit = float(plan["auto_lufs"]["limiter_limit"])

    need_ass = bool(sub_cfg.get("enabled"))
    need_master_wm = bool(wm_cfg.get("enabled") and wm_cfg.get("path") and not watermark_already_inline)
    need_video_reencode = need_ass or need_master_wm
    need_audio_mix = bool(bgm_tracks) or bool(lcut_spills)

    used_master_enc = "copy"

    try:
        # 1) Pure lossless fast path (instant when all intermediate clips share the same encoder)
        encoders_used = {str(rc.get("encoder") or "") for rc in rendered_clips}
        if not need_video_reencode and not need_audio_mix:
            if len(encoders_used) <= 1:
                cmd = [
                    ffmpeg_bin,
                    "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "concat", "-safe", "0",
                    "-i", str(concat_list),
                    "-c", "copy",
                    "-movflags", "+faststart",
                    str(tmp_final),
                ]
                rc, _o, err, cancelled = FFmpegHelper.run_cancellable(cmd, timeout=600, is_cancelled_cb=is_cancelled_cb)
                if cancelled:
                    raise RuntimeError("剪辑任务已取消")
                if rc == 0 and tmp_final.is_file() and tmp_final.stat().st_size >= 1024:
                    os.replace(str(tmp_final), str(output_path))
                    return output_path, used_master_enc
                try:
                    if tmp_final.exists():
                        tmp_final.unlink()
                except OSError:
                    pass

            # Fallback re-encode if clips used mixed encoders or stream-copy failed
            used_master_enc = SW_FALLBACK_ENCODER
            cmd_fb = [
                ffmpeg_bin,
                "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0",
                "-i", str(concat_list),
                *build_video_encoder_args(SW_FALLBACK_ENCODER),
                "-c:a", "aac", "-ar", str(DEFAULT_AUDIO_RATE), "-ac", "2", "-b:a", DEFAULT_AUDIO_BITRATE,
                "-movflags", "+faststart",
                str(tmp_final),
            ]
            rc2, _o2, err2, cancelled2 = FFmpegHelper.run_cancellable(cmd_fb, timeout=900, is_cancelled_cb=is_cancelled_cb)
            if cancelled2:
                raise RuntimeError("剪辑任务已取消")
            if rc2 != 0 or not tmp_final.is_file() or tmp_final.stat().st_size < 1024:
                err_txt = (err2 or b"").decode("utf-8", errors="replace").strip()[:300]
                raise RuntimeError(f"拼接封装失败: {err_txt}")
            os.replace(str(tmp_final), str(output_path))
            return output_path, used_master_enc

        # 2) Master assembly with filter_complex (video copy OR GPU encode + audio mix)
        cmd = [
            ffmpeg_bin,
            "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0",
            "-i", str(concat_list),
        ]
        next_in = 1
        fc_chains: list[str] = []

        # Video graph (only if ASS or master watermark needed)
        v_map = "0:v"
        if need_video_reencode:
            cur_v = "[0:v]"
            if need_ass:
                local_ass = tmp_dir / "subtitles.ass"
                if sub_cfg.get("ass_path"):
                    shutil.copy2(sub_cfg["ass_path"], local_ass)
                else:
                    local_ass.write_text(str(sub_cfg.get("ass_content") or ""), encoding="utf-8")
                fc_chains.append(f"{cur_v}ass=subtitles.ass[v_sub]")
                cur_v = "[v_sub]"
            if need_master_wm:
                cmd.extend(["-i", wm_cfg["path"]])
                wm_in = next_in
                next_in += 1
                w = int(plan["width"])
                h = int(plan["height"])
                op = float(wm_cfg.get("opacity", 1.0))
                wm_f = f"[{wm_in}:v]format=rgba,scale={w}:{h}:flags=lanczos"
                if op < 0.995:
                    wm_f += f",colorchannelmixer=aa={op:.3f}"
                wm_f += "[v_wm]"
                fc_chains.append(wm_f)
                fc_chains.append(f"{cur_v}[v_wm]overlay=0:0[v_out]")
                cur_v = "[v_out]"
            v_map = cur_v

        # Audio graph (L-cut spills + segmented BGM with sidechaincompress)
        a_map = "0:a"
        if need_audio_mix:
            fc_chains.append(
                f"[0:a]aformat=sample_rates={DEFAULT_AUDIO_RATE}:channel_layouts=stereo[a_base]"
            )
            voice_lbl = "[a_base]"

            # Mix L-cut / J-cut audio spills into voice bus
            if lcut_spills:
                spill_labels = [voice_lbl]
                for s_idx, sp in enumerate(lcut_spills):
                    cmd.extend(["-i", sp["path"]])
                    in_i = next_in
                    next_in += 1
                    delay_ms = max(0, int(round(float(sp["timeline_s"]) * 1000.0)))
                    lbl = f"[sp_{s_idx}]"
                    fc_chains.append(
                        f"[{in_i}:a]aformat=sample_rates={DEFAULT_AUDIO_RATE}:channel_layouts=stereo,"
                        f"adelay={delay_ms}|{delay_ms}{lbl}"
                    )
                    spill_labels.append(lbl)
                fc_chains.append(
                    f"{''.join(spill_labels)}amix=inputs={len(spill_labels)}:duration=first:dropout_transition=0:normalize=0[a_voice_all]"
                )
                voice_lbl = "[a_voice_all]"

            if bgm_tracks:
                duck_labels: list[str] = []
                noduck_labels: list[str] = []
                voice_replace_windows: list[tuple[float, float, float]] = []
                duck_params = None

                for b_idx, bgm in enumerate(bgm_tracks):
                    b_start = max(0.0, float(bgm["start_s"]))
                    src_start = max(0.0, float(bgm.get("source_start_s", 0.0)))
                    if bgm.get("end_s") is not None:
                        b_end = float(bgm["end_s"])
                    elif not bgm.get("loop", True):
                        # Non-looping lead song: auto-cap end_s at song's actual remaining duration
                        # so spoken outro clips after the song finishes keep 100% original audio.
                        try:
                            a_info = FFmpegHelper.get_media_info(bgm["path"])
                            a_dur = float((a_info or {}).get("duration") or 0.0)
                        except Exception:
                            a_dur = 0.0
                        rem_dur = max(0.0, a_dur - src_start) if a_dur > 0.0 else total_dur
                        b_end = b_start + rem_dur if rem_dur > 0.05 else total_dur
                    else:
                        b_end = total_dur
                    b_end = min(total_dur, b_end)
                    b_dur = b_end - b_start
                    if b_dur <= 0.05:
                        continue

                    if bgm.get("replace_original_audio", False):
                        ov = _clamp(_safe_float(bgm.get("orig_audio_volume", 0.0), 0.0), 0.0, 1.0)
                        voice_replace_windows.append((b_start, b_end, ov))

                    if bgm.get("loop", True):
                        cmd.extend(["-stream_loop", "-1"])
                    if src_start > 0.0:
                        cmd.extend(["-ss", f"{src_start:.3f}"])
                    cmd.extend(["-i", bgm["path"]])
                    in_i = next_in
                    next_in += 1

                    b_parts = [
                        f"atrim=0:{b_dur:.3f}",
                        "asetpts=PTS-STARTPTS",
                        f"aformat=sample_rates={DEFAULT_AUDIO_RATE}:channel_layouts=stereo",
                        f"volume={float(bgm['volume']):.4f}",
                    ]
                    fi = min(float(bgm["fade_in_s"]), b_dur * 0.45)
                    fo = min(float(bgm["fade_out_s"]), b_dur * 0.45)
                    if fi > 0.01:
                        b_parts.append(f"afade=t=in:st=0:d={fi:.3f}")
                    if fo > 0.01 and b_dur > fo + 0.01:
                        b_parts.append(f"afade=t=out:st={max(0.0, b_dur - fo):.3f}:d={fo:.3f}")
                    delay_ms = int(round(b_start * 1000.0))
                    if delay_ms > 0:
                        b_parts.append(f"adelay={delay_ms}|{delay_ms}")

                    lbl = f"[bgm_{b_idx}]"
                    fc_chains.append(f"[{in_i}:a]{','.join(b_parts)}{lbl}")
                    if bgm.get("ducking", True):
                        duck_labels.append(lbl)
                        if duck_params is None:
                            duck_params = bgm
                    else:
                        noduck_labels.append(lbl)

                # Mute/attenuate original video audio inside lead-song singing windows so two voices never clash,
                # while keeping intro/outro spoken segments outside those windows at full original loudness.
                if voice_replace_windows:
                    gate_filters = [
                        f"volume=enable='between(t,{w0:.3f},{w1:.3f})':volume={ov:.4f}"
                        for w0, w1, ov in voice_replace_windows
                        if w1 > w0 + 0.02
                    ]
                    if gate_filters:
                        fc_chains.append(f"{voice_lbl}{','.join(gate_filters)}[a_voice_gated]")
                        voice_lbl = "[a_voice_gated]"

                mix_inputs: list[str] = []
                if duck_labels:
                    if len(duck_labels) == 1:
                        bgm_duck_bus = duck_labels[0]
                    else:
                        bgm_duck_bus = "[bgm_duck_sum]"
                        fc_chains.append(
                            f"{''.join(duck_labels)}amix=inputs={len(duck_labels)}:duration=longest:dropout_transition=0:normalize=0{bgm_duck_bus}"
                        )
                    fc_chains.append(f"{voice_lbl}asplit=2[v_main][v_sc]")
                    dp = duck_params or {}
                    thr = float(dp.get("duck_threshold", 0.02))
                    rat = float(dp.get("duck_ratio", 4.0))
                    atk = float(dp.get("duck_attack", 20.0))
                    rel = float(dp.get("duck_release", 350.0))
                    fc_chains.append(
                        f"{bgm_duck_bus}[v_sc]sidechaincompress=threshold={thr}:ratio={rat}:attack={atk}:release={rel}:makeup=1[bgm_ducked]"
                    )
                    mix_inputs.extend(["[v_main]", "[bgm_ducked]"])
                else:
                    mix_inputs.append(voice_lbl)

                mix_inputs.extend(noduck_labels)
                if len(mix_inputs) == 1:
                    fc_chains.append(f"{mix_inputs[0]}alimiter=limit={limiter_limit:.3f}:level=disabled[a_out]")
                else:
                    fc_chains.append(
                        f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:dropout_transition=0:normalize=0,"
                        f"alimiter=limit={limiter_limit:.3f}:level=disabled[a_out]"
                    )
                a_map = "[a_out]"
            else:
                fc_chains.append(f"{voice_lbl}alimiter=limit={limiter_limit:.3f}:level=disabled[a_out]")
                a_map = "[a_out]"

        def _run_master(enc_name: str) -> tuple[int, bytes, bytes, bool]:
            full_cmd = list(cmd) + [
                "-filter_complex", ";".join(fc_chains),
                "-map", v_map,
                "-map", a_map,
            ]
            if need_video_reencode:
                full_cmd.extend(build_video_encoder_args(enc_name))
            else:
                full_cmd.extend(["-c:v", "copy"])

            if need_audio_mix:
                full_cmd.extend([
                    "-c:a", "aac",
                    "-ar", str(DEFAULT_AUDIO_RATE),
                    "-ac", "2",
                    "-b:a", DEFAULT_AUDIO_BITRATE,
                ])
            else:
                full_cmd.extend(["-c:a", "copy"])

            full_cmd.extend(["-movflags", "+faststart", str(tmp_final)])
            # Use cwd=tmp_dir so `ass=subtitles.ass` avoids all Windows drive-letter / Unicode path escaping bugs
            proc = subprocess.Popen(
                full_cmd,
                cwd=str(tmp_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=_SUBPROCESS_FLAGS,
            )
            start_t = time.monotonic()
            out_c, err_c = b"", b""
            while True:
                try:
                    o, e = proc.communicate(timeout=0.3)
                    out_c += o or b""
                    err_c += e or b""
                    return proc.returncode, out_c, err_c, False
                except subprocess.TimeoutExpired:
                    is_c = bool(callable(is_cancelled_cb) and is_cancelled_cb())
                    if is_c or (time.monotonic() - start_t) > 900.0:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                        try:
                            o, e = proc.communicate(timeout=5)
                            out_c += o or b""
                            err_c += e or b""
                        except Exception:
                            pass
                        return -1, out_c, err_c + (b"\ncancelled" if is_c else b"\ntimeout"), is_c

        used_master_enc = encoder if need_video_reencode else "copy"
        rc, _o, err, cancelled = _run_master(encoder)
        if cancelled:
            raise RuntimeError("剪辑任务已取消")
        if (rc != 0 or not tmp_final.is_file() or tmp_final.stat().st_size < 1024) and need_video_reencode and encoder != SW_FALLBACK_ENCODER:
            try:
                if tmp_final.exists():
                    tmp_final.unlink()
            except OSError:
                pass
            used_master_enc = SW_FALLBACK_ENCODER
            rc, _o, err, cancelled = _run_master(SW_FALLBACK_ENCODER)
            if cancelled:
                raise RuntimeError("剪辑任务已取消")

        if rc != 0 or not tmp_final.is_file() or tmp_final.stat().st_size < 1024:
            err_txt = (err or b"").decode("utf-8", errors="replace").strip()[:350]
            raise RuntimeError(f"成片总装渲染失败: {err_txt}")

        os.replace(str(tmp_final), str(output_path))
        return output_path, used_master_enc
    finally:
        if tmp_final.exists():
            try:
                tmp_final.unlink()
            except OSError:
                pass


def render_story_edit_plan(
    raw_plan: dict,
    *,
    global_rules: dict | None = None,
    job_id: str = "",
    progress_cb: Callable[[dict], None] | None = None,
    is_cancelled_cb: Callable[[], bool] | None = None,
) -> dict:
    """
    Executes a complete AI fast edit & splice job synchronously and returns the execution summary dict.
    """
    t_start = time.monotonic()
    jid = str(job_id or f"edit_{int(time.time())}_{uuid.uuid4().hex[:6]}")
    ffmpeg_bin = FFmpegHelper.get_ffmpeg_path()
    if not FFmpegHelper.is_available():
        raise RuntimeError("未检测到可用的 FFmpeg 运行时，无法执行本地极速剪辑。")

    plan = parse_edit_plan(raw_plan, global_rules=global_rules, probe_media=True)
    clips = plan["clips"]
    total_clips = len(clips)

    def _emit(progress: int, stage: str, message: str, **extra):
        if not callable(progress_cb):
            return
        elapsed = round(max(0.0, time.monotonic() - t_start), 2)
        eta_sec = extra.pop("eta_sec", None)
        if eta_sec is None and 5 <= progress < 100 and elapsed > 0.3:
            eta_sec = round(elapsed * (100 - progress) / max(1, progress), 1)
        payload = {
            "job_id": jid,
            "project_name": plan["project_name"],
            "project_dir": plan["project_dir"],
            "output_path": plan["output_path"],
            "progress": int(max(0, min(100, progress))),
            "stage": stage,
            "message": message,
            "total_clips": total_clips,
            "elapsed_sec": elapsed,
            "eta_sec": eta_sec,
            **extra,
        }
        try:
            progress_cb(payload)
        except Exception:
            pass

    _emit(3, "probe_encoder", "正在探测硬件加速编码器...", completed_clips=0, current_clip="")
    enc_info = detect_best_h264_encoder(prefer_hw=plan["hw_accel"], ffmpeg_bin=ffmpeg_bin)
    encoder = enc_info["encoder"]
    hw_accel = bool(enc_info["hw_accelerated"])

    _emit(
        8,
        "analyze_loudness",
        f"正在并行分析 {total_clips} 个片段响度（编码器：{encoder}）...",
        encoder=encoder,
        hw_accelerated=hw_accel,
        completed_clips=0,
        current_clip="",
    )

    # Step 1: Parallel loudness analysis (for auto_lufs & loudness comparison summary)
    measured_before: dict[int, float | None] = {}
    with ThreadPoolExecutor(max_workers=min(plan["max_workers"], max(1, total_clips))) as ex:
        fut_map = {}
        for c in clips:
            if c["mute"] or not c.get("has_audio", True):
                measured_before[c["index"]] = None
                continue
            lcut = c.get("l_cut") or {}
            a_src = lcut.get("audio_source") or c["source"]
            a_s0 = lcut["audio_start_s"] if lcut.get("audio_start_s") is not None else c["start_s"]
            a_s1 = lcut["audio_end_s"] if lcut.get("audio_end_s") is not None else c["end_s"]
            fut_map[ex.submit(measure_audio_lufs, a_src, start_s=a_s0, end_s=a_s1, ffmpeg_bin=ffmpeg_bin)] = c["index"]
        for fut in as_completed(fut_map):
            idx = fut_map[fut]
            try:
                measured_before[idx] = fut.result()
            except Exception:
                measured_before[idx] = None

    target_lufs, auto_gains = compute_auto_lufs_gains(clips, measured_before, plan["auto_lufs"])

    _emit(
        18,
        "render_clips",
        f"正在并行高速渲染 {total_clips} 个片段（{encoder}）...",
        encoder=encoder,
        hw_accelerated=hw_accel,
        target_lufs=target_lufs,
        completed_clips=0,
        current_clip=clips[0]["source_name"],
    )

    # Watermark can be applied inline in parallel if there are NO ASS subtitles
    inline_wm = (
        plan["watermark"]
        if (plan["watermark"].get("enabled") and not plan["subtitles"].get("enabled"))
        else None
    )

    tmp_root = Path(tempfile.mkdtemp(prefix="flowcue_ai_edit_"))
    try:
        rendered_by_idx: dict[int, dict] = {}
        completed_clips = 0
        render_t0 = time.monotonic()

        # Cap concurrent HW sessions moderately (3) to avoid consumer GPU session exhaustion while keeping high speed
        clip_workers = min(plan["max_workers"], 3 if hw_accel else plan["max_workers"], max(1, total_clips))
        with ThreadPoolExecutor(max_workers=clip_workers) as ex:
            fut_to_clip = {}
            for c in clips:
                out_c = tmp_root / f"clip_{c['index']:03d}.mp4"
                fut = ex.submit(
                    _render_single_clip,
                    c,
                    out_c,
                    width=plan["width"],
                    height=plan["height"],
                    fps=plan["fps"],
                    encoder=encoder,
                    auto_gain_db=auto_gains.get(c["index"], 0.0),
                    limiter_limit=float(plan["auto_lufs"]["limiter_limit"]),
                    inline_watermark=inline_wm,
                    ffmpeg_bin=ffmpeg_bin,
                    is_cancelled_cb=is_cancelled_cb,
                )
                fut_to_clip[fut] = c

            for fut in as_completed(fut_to_clip):
                c = fut_to_clip[fut]
                res_c = fut.result()
                rendered_by_idx[c["index"]] = res_c
                completed_clips += 1
                pct = 18 + int((completed_clips / max(1, total_clips)) * 64)
                render_elapsed = max(0.05, time.monotonic() - render_t0)
                rem_clips = total_clips - completed_clips
                eta_clip = round((render_elapsed / completed_clips) * rem_clips + 1.2, 1)
                _emit(
                    pct,
                    "render_clips",
                    f"已渲染 {completed_clips}/{total_clips} 段 · {c['source_name']} ({res_c['encoder']})",
                    encoder=res_c["encoder"],
                    hw_accelerated=(res_c["encoder"] != SW_FALLBACK_ENCODER),
                    completed_clips=completed_clips,
                    current_clip=c["source_name"],
                    eta_sec=eta_clip,
                )

        ordered_rendered = [rendered_by_idx[c["index"]] for c in clips]

        # Extract cross-clip L-cut / J-cut audio spills at exact timeline offsets
        lcut_spills: list[dict] = []
        cursor_t = 0.0
        for c, rc in zip(clips, ordered_rendered):
            lcut = c.get("l_cut") or {}
            lead_s = float(lcut.get("audio_lead_in_s") or 0.0)
            tail_s = float(lcut.get("audio_tail_out_s") or 0.0)
            tot_gain = float(rc["total_gain_db"])
            clip_dur = float(rc["duration_sec"])
            if lead_s > 0.02 and cursor_t > 0.02:
                eff_lead = min(lead_s, cursor_t, float(c["start_s"]))
                if eff_lead > 0.02:
                    wav_p = tmp_root / f"jcut_{c['index']:03d}.wav"
                    if _extract_lcut_spill_audio(
                        c,
                        float(c["start_s"]) - eff_lead,
                        eff_lead,
                        wav_p,
                        total_gain_db=tot_gain,
                        limiter_limit=float(plan["auto_lufs"]["limiter_limit"]),
                        fade_type="in",
                        ffmpeg_bin=ffmpeg_bin,
                        is_cancelled_cb=is_cancelled_cb,
                    ):
                        lcut_spills.append({"path": str(wav_p), "timeline_s": round(cursor_t - eff_lead, 3)})
            if tail_s > 0.02:
                wav_p = tmp_root / f"lcut_{c['index']:03d}.wav"
                if _extract_lcut_spill_audio(
                    c,
                    float(c["end_s"]),
                    tail_s,
                    wav_p,
                    total_gain_db=tot_gain,
                    limiter_limit=float(plan["auto_lufs"]["limiter_limit"]),
                    fade_type="out",
                    ffmpeg_bin=ffmpeg_bin,
                    is_cancelled_cb=is_cancelled_cb,
                ):
                    lcut_spills.append({"path": str(wav_p), "timeline_s": round(cursor_t + clip_dur, 3)})
            cursor_t += clip_dur

        # Step 2: Post-render per-clip LUFS measurement for accurate loudness comparison summary
        _emit(
            84,
            "verify_loudness",
            "正在汇总各段响度对比并准备无损合拼...",
            encoder=encoder,
            hw_accelerated=hw_accel,
            completed_clips=total_clips,
            current_clip="",
            eta_sec=1.5,
        )
        measured_after: dict[int, float | None] = {}
        with ThreadPoolExecutor(max_workers=min(plan["max_workers"], max(1, total_clips))) as ex:
            fut_after = {}
            for c, rc in zip(clips, ordered_rendered):
                if c["mute"]:
                    measured_after[c["index"]] = None
                    continue
                fut_after[ex.submit(measure_audio_lufs, rc["path"], ffmpeg_bin=ffmpeg_bin)] = c["index"]
            for fut in as_completed(fut_after):
                idx = fut_after[fut]
                try:
                    measured_after[idx] = fut.result()
                except Exception:
                    measured_after[idx] = None

        # Step 3: Master concat + optional ASS / watermark / BGM sidechain / L-cut audio mix
        _emit(
            90,
            "concat_master",
            "正在拼接成片并写入 +faststart 封装...",
            encoder=encoder,
            hw_accelerated=hw_accel,
            completed_clips=total_clips,
            current_clip=Path(plan["output_path"]).name,
            eta_sec=1.0,
        )
        final_path, master_enc = _assemble_master_output(
            ordered_rendered,
            lcut_spills,
            plan,
            tmp_dir=tmp_root,
            encoder=encoder,
            watermark_already_inline=(inline_wm is not None),
            ffmpeg_bin=ffmpeg_bin,
            is_cancelled_cb=is_cancelled_cb,
        )

        # Step 4: Probe final output & persist execution summary JSON
        final_info = FFmpegHelper.get_media_info(final_path)
        final_dur = round(float(final_info.get("duration") or cursor_t), 2)
        final_bytes = int(final_path.stat().st_size) if final_path.is_file() else 0
        final_mb = round(final_bytes / (1024 * 1024), 2)
        elapsed_total = round(max(0.01, time.monotonic() - t_start), 2)

        actual_encoders = {rc["encoder"] for rc in ordered_rendered}
        eff_encoder = encoder if encoder in actual_encoders else (next(iter(actual_encoders)) if actual_encoders else encoder)

        loudness_comparison = []
        for c, rc in zip(clips, ordered_rendered):
            idx = c["index"]
            loudness_comparison.append({
                "index": idx,
                "clip_id": c["id"],
                "source_name": c["source_name"],
                "role": c["role"],
                "muted": bool(c["mute"]),
                "duration_sec": rc["duration_sec"],
                "before_lufs": measured_before.get(idx),
                "auto_gain_db": auto_gains.get(idx, 0.0),
                "custom_gain_db": c["gain_db"],
                "total_gain_db": rc["total_gain_db"],
                "after_lufs": measured_after.get(idx),
            })

        summary = {
            "version": 1,
            "job_id": jid,
            "project_name": plan["project_name"],
            "project_dir": plan["project_dir"],
            "output_path": str(final_path.resolve()),
            "summary_path": plan["summary_path"],
            "created_at": _now_iso(),
            "elapsed_sec": elapsed_total,
            "encoder": eff_encoder,
            "master_encoder": master_enc,
            "hw_accelerated": eff_encoder != SW_FALLBACK_ENCODER,
            "resolution": f"{plan['width']}x{plan['height']}",
            "fps": plan["fps"],
            "duration_sec": final_dur,
            "file_size_bytes": final_bytes,
            "file_size_mb": final_mb,
            "auto_lufs_enabled": bool(plan["auto_lufs"]["enabled"]),
            "target_lufs": target_lufs,
            "color_enhance": plan["color"],
            "watermark_applied": bool(plan["watermark"].get("enabled") and plan["watermark"].get("path")),
            "watermark_path": plan["watermark"].get("path", ""),
            "watermark_warning": plan.get("watermark_warning", ""),
            "subtitles_applied": bool(plan["subtitles"].get("enabled")),
            "bgm_count": len(plan["bgm_tracks"]),
            "lcut_spill_count": len(lcut_spills),
            "clip_count": len(ordered_rendered),
            "loudness_comparison": loudness_comparison,
        }

        sum_p = Path(plan["summary_path"])
        sum_p.parent.mkdir(parents=True, exist_ok=True)
        tmp_sum = sum_p.with_name(f".{sum_p.name}.tmp")
        tmp_sum.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_sum.replace(sum_p)

        _emit(
            100,
            "completed",
            f"✅ 成片完成：{final_dur:.1f}s · {final_mb:.2f} MB · {eff_encoder} · 耗时 {elapsed_total:.1f}s",
            encoder=eff_encoder,
            hw_accelerated=(eff_encoder != SW_FALLBACK_ENCODER),
            completed_clips=total_clips,
            current_clip=final_path.name,
            duration_sec=final_dur,
            file_size_bytes=final_bytes,
            file_size_mb=final_mb,
            summary_path=str(sum_p.resolve()),
            target_lufs=target_lufs,
            loudness_comparison=loudness_comparison,
            eta_sec=0.0,
        )
        return summary
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


class StoryEditJobManager:
    """
    Manages background AI fast-edit render jobs with disk-backed persistence under
    `<data_dir>/story_edit_jobs/<job_id>.json` so MCP processes & GUI stay 100% in sync.
    """

    def __init__(
        self,
        data_dir: Path | str,
        *,
        on_progress: Callable[[dict], None] | None = None,
    ):
        self.data_dir = Path(data_dir)
        self.jobs_dir = self.data_dir / JOBS_SUBDIR
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.on_progress = on_progress
        self._lock = threading.Lock()
        self._jobs: dict[str, dict] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._cancel_events: dict[str, threading.Event] = {}

    def _job_file(self, job_id: str) -> Path:
        safe_id = sanitize_filename_part(job_id, fallback="job")
        return self.jobs_dir / f"{safe_id}.json"

    def _persist_job(self, snap: dict) -> None:
        try:
            self.jobs_dir.mkdir(parents=True, exist_ok=True)
            p = self._job_file(snap["job_id"])
            tmp = p.with_name(f".{p.name}.{uuid.uuid4().hex[:6]}.tmp")
            tmp.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(p)
        except Exception:
            pass

    def _prune_old_jobs(self) -> None:
        try:
            files = [f for f in self.jobs_dir.iterdir() if f.is_file() and f.suffix == ".json" and not f.name.startswith(".")]
            if len(files) <= MAX_PERSISTED_JOBS:
                return
            files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            for old in files[MAX_PERSISTED_JOBS:]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except Exception:
            pass

    def _emit_snapshot(self, snap: dict) -> None:
        self._persist_job(snap)
        if callable(self.on_progress):
            try:
                self.on_progress(copy.deepcopy(snap))
            except Exception:
                pass

    def submit_job(
        self,
        edit_plan: dict,
        *,
        global_rules: dict | None = None,
    ) -> dict:
        """
        Synchronously validates `edit_plan`, registers a new `job_id`, starts background
        high-speed rendering, and returns the initial job snapshot.
        """
        eff_rules = global_rules if global_rules is not None else load_global_edit_rules(self.data_dir)
        # Validate upfront so bad paths / videos/ overwrite attempts fail immediately
        validated = parse_edit_plan(edit_plan, global_rules=eff_rules, probe_media=True)
        enc_preview = detect_best_h264_encoder(prefer_hw=validated["hw_accel"])

        job_id = f"edit_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        snap = {
            "job_id": job_id,
            "status": "queued",
            "progress": 0,
            "stage": "queued",
            "message": f"已提交 AI 极速剪辑任务（{len(validated['clips'])} 段 · {enc_preview['encoder']}）",
            "project_name": validated["project_name"],
            "project_dir": validated["project_dir"],
            "output_path": validated["output_path"],
            "summary_path": validated["summary_path"],
            "encoder": enc_preview["encoder"],
            "hw_accelerated": bool(enc_preview["hw_accelerated"]),
            "total_clips": len(validated["clips"]),
            "completed_clips": 0,
            "current_clip": "",
            "elapsed_sec": 0.0,
            "eta_sec": None,
            "duration_sec": 0.0,
            "file_size_bytes": 0,
            "file_size_mb": 0.0,
            "target_lufs": None,
            "loudness_comparison": [],
            "error": "",
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }
        cancel_ev = threading.Event()
        with self._lock:
            self._jobs[job_id] = copy.deepcopy(snap)
            self._cancel_events[job_id] = cancel_ev
        self._emit_snapshot(snap)
        self._prune_old_jobs()

        def _worker():
            with self._lock:
                cur = self._jobs[job_id]
                cur["status"] = "running"
                cur["updated_at"] = _now_iso()
                s_run = copy.deepcopy(cur)
            self._emit_snapshot(s_run)

            def _on_prog(ev: dict):
                with self._lock:
                    cur = self._jobs[job_id]
                    cur.update(ev)
                    if cur.get("status") not in ("completed", "failed"):
                        cur["status"] = "running"
                    cur["updated_at"] = _now_iso()
                    s_copy = copy.deepcopy(cur)
                self._emit_snapshot(s_copy)

            try:
                summary = render_story_edit_plan(
                    edit_plan,
                    global_rules=eff_rules,
                    job_id=job_id,
                    progress_cb=_on_prog,
                    is_cancelled_cb=cancel_ev.is_set,
                )
                with self._lock:
                    cur = self._jobs[job_id]
                    cur.update({
                        "status": "completed",
                        "progress": 100,
                        "stage": "completed",
                        "message": (
                            f"✅ 成片完成：{summary['duration_sec']:.1f}s · {summary['file_size_mb']:.2f} MB · "
                            f"{summary['encoder']} · 耗时 {summary['elapsed_sec']:.1f}s"
                        ),
                        "encoder": summary["encoder"],
                        "hw_accelerated": summary["hw_accelerated"],
                        "output_path": summary["output_path"],
                        "summary_path": summary["summary_path"],
                        "duration_sec": summary["duration_sec"],
                        "file_size_bytes": summary["file_size_bytes"],
                        "file_size_mb": summary["file_size_mb"],
                        "elapsed_sec": summary["elapsed_sec"],
                        "eta_sec": 0.0,
                        "target_lufs": summary["target_lufs"],
                        "loudness_comparison": summary["loudness_comparison"],
                        "completed_clips": summary["clip_count"],
                        "error": "",
                        "updated_at": _now_iso(),
                    })
                    s_done = copy.deepcopy(cur)
                self._emit_snapshot(s_done)
            except Exception as exc:
                with self._lock:
                    cur = self._jobs[job_id]
                    cur.update({
                        "status": "failed",
                        "stage": "failed",
                        "error": str(exc),
                        "message": f"❌ 剪辑失败: {exc}",
                        "updated_at": _now_iso(),
                    })
                    s_fail = copy.deepcopy(cur)
                self._emit_snapshot(s_fail)

        th = threading.Thread(target=_worker, name=f"FlowCueEdit_{job_id}", daemon=True)
        with self._lock:
            self._threads[job_id] = th
        th.start()
        return copy.deepcopy(snap)

    def cancel_job(self, job_id: str) -> bool:
        with self._lock:
            ev = self._cancel_events.get(job_id)
        if ev is not None:
            ev.set()
            return True
        return False

    def get_job(self, job_id: str) -> dict | None:
        jid = str(job_id or "").strip()
        if not jid:
            return None
        with self._lock:
            mem = self._jobs.get(jid)
            if mem is not None:
                return copy.deepcopy(mem)
        p = self._job_file(jid)
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return None

    def get_latest_job_for_project(self, project_dir: str | Path) -> dict | None:
        target = str(Path(project_dir).resolve()).lower()
        cands: list[dict] = []
        with self._lock:
            for snap in self._jobs.values():
                pd = str(snap.get("project_dir") or "").strip()
                if pd and str(Path(pd).resolve()).lower() == target:
                    cands.append(copy.deepcopy(snap))
        if not cands and self.jobs_dir.is_dir():
            try:
                files = sorted(
                    [f for f in self.jobs_dir.iterdir() if f.is_file() and f.suffix == ".json" and not f.name.startswith(".")],
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                for f in files[:30]:
                    try:
                        data = json.loads(f.read_text(encoding="utf-8"))
                        pd = str(data.get("project_dir") or "").strip()
                        if pd and str(Path(pd).resolve()).lower() == target:
                            cands.append(data)
                            break
                    except Exception:
                        continue
            except OSError:
                pass
        if not cands:
            return None
        cands.sort(key=lambda x: str(x.get("updated_at") or x.get("created_at") or ""), reverse=True)
        return cands[0]

    def wait_for_job(self, job_id: str, timeout: float = 300.0) -> dict | None:
        """Waits for a job launched by this manager to reach a terminal state (helper for tests/sync)."""
        with self._lock:
            th = self._threads.get(job_id)
        if th is not None:
            th.join(timeout=timeout)
        return self.get_job(job_id)
