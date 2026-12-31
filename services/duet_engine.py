# -*- coding: utf-8 -*-
"""
services/duet_engine.py — FlowCue 合拍（制作合成）视频渲染与模板几何核心引擎。

从 VideoTools 成熟合拍内核独立移植并升级：
  1. 完整继承 48 套合拍排版模板（上下/左右/斜线多边形/多格/画中画）与自定义模板读写；
  2. 统一使用 FlowCue 内置 FFmpegHelper，彻底解耦外部软件路径；
  3. 升级人物反应视频循环模式：
     - pingpong（默认）：预生成单周期“正放+倒放”无缝往复缓存片段，彻底消除 10s 循环跳帧；
     - direct：经典 `-stream_loop` 直接循环（适合首尾同图闭环生成的无缝视频）；
     - crossfade：单周期首尾 0.25s 叠化循环缓存；
  4. 新增短原视频电话卡片自适应起始秒数规则（默认 >=30s 原样 30s，<35s 时按规则自适应或隐藏）；
  5. 支持原视频保留声音、人物反应全部静音、多路并发与 GPU 硬件编码（NVENC/AMF/QSV/CPU）。
"""
from __future__ import annotations

import copy
import datetime
import hashlib
import json
import math
import os
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Any

from services.ffmpeg_helper import FFmpegHelper

REF_W = 1080
REF_H = 1920
CANVAS_W = 1080
CANVAS_H = 1920

ASPECT_RATIOS = [
    ("9:16", "9:16 竖屏 (1080×1920)", 1080, 1920),
    ("3:4", "3:4 竖屏 (1080×1440)", 1080, 1440),
    ("1:1", "1:1 方屏 (1080×1080)", 1080, 1080),
    ("4:3", "4:3 横屏 (1440×1080)", 1440, 1080),
    ("16:9", "16:9 横屏 (1920×1080)", 1920, 1080),
]

ASPECT_RESOLUTIONS = {
    "9:16": [
        ("1080 × 1920（1080P 推荐）", 1080, 1920),
        ("720 × 1280（720P 快速）", 720, 1280),
        ("1440 × 2560（2K 高清）", 1440, 2560),
        ("2160 × 3840（4K 超清）", 2160, 3840),
    ],
    "3:4": [
        ("1080 × 1440（1080P 推荐）", 1080, 1440),
        ("720 × 960（720P 快速）", 720, 960),
        ("1440 × 1920（2K 高清）", 1440, 1920),
        ("2160 × 2880（4K 超清）", 2160, 2880),
    ],
    "1:1": [
        ("1080 × 1080（1080P 推荐）", 1080, 1080),
        ("720 × 720（720P 快速）", 720, 720),
        ("1440 × 1440（2K 高清）", 1440, 1440),
        ("2160 × 2160（4K 超清）", 2160, 2160),
    ],
    "4:3": [
        ("1440 × 1080（1080P 推荐）", 1440, 1080),
        ("960 × 720（720P 快速）", 960, 720),
        ("1920 × 1440（2K 高清）", 1920, 1440),
        ("2880 × 2160（4K 超清）", 2880, 2160),
    ],
    "16:9": [
        ("1920 × 1080（1080P 推荐）", 1920, 1080),
        ("1280 × 720（720P 快速）", 1280, 720),
        ("2560 × 1440（2K 高清）", 2560, 1440),
        ("3840 × 2160（4K 超清）", 3840, 2160),
    ],
}

_ASPECT_MAP = {k: (w, h) for k, _, w, h in ASPECT_RATIOS}
_CURRENT_ASPECT = "9:16"
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_CACHE_ROOT = ""
_LOOP_CACHE_GUARD = threading.Lock()
_LOOP_KEY_LOCKS: dict[str, threading.Lock] = {}

LOOP_MODES = [
    ("pingpong", "往复循环 (Ping-Pong · 零跳帧推荐)"),
    ("direct", "直接循环 (适合首尾同图闭环视频)"),
    ("crossfade", "柔和叠化循环 (0.25s 过渡)"),
]

SHORT_PHONE_RULES = [
    ("adaptive_55", "自适应：不足35秒时从55%进度(且至少留5秒)起显示"),
    ("last_8s", "末尾模式：不足35秒时在最后8秒显示"),
    ("hide", "隐藏：原视频短于30秒时不显示电话卡"),
]


# ── 资源与路径解析 ──────────────────────────────────────────────────────────────

def get_bundle_root() -> Path:
    if hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_duet_assets_data_dir() -> Path:
    return get_bundle_root() / "assets" / "duet_data"


def get_duet_fonts_dir() -> Path:
    return get_bundle_root() / "assets" / "duet_fonts"


def set_cache_root(path: str | Path) -> None:
    global _CACHE_ROOT
    _CACHE_ROOT = str(path or "").strip()


def get_cache_dir() -> str:
    if _CACHE_ROOT:
        d = Path(_CACHE_ROOT)
    else:
        d = get_bundle_root() / "Output" / "_duet_cache"
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


def get_ffmpeg() -> str:
    return FFmpegHelper.get_ffmpeg_path()


def get_ffprobe() -> str:
    return FFmpegHelper.get_ffprobe_path()


def set_canvas_aspect(aspect: str) -> tuple[int, int]:
    global _CURRENT_ASPECT, CANVAS_W, CANVAS_H
    if aspect not in _ASPECT_MAP:
        aspect = "9:16"
    _CURRENT_ASPECT = aspect
    CANVAS_W, CANVAS_H = _ASPECT_MAP[aspect]
    return CANVAS_W, CANVAS_H


def get_canvas_aspect(tpl: dict | None = None) -> str:
    if isinstance(tpl, dict):
        a = tpl.get("aspect")
        if a in _ASPECT_MAP:
            return a
    return _CURRENT_ASPECT


def get_canvas_size(tpl: dict | None = None) -> tuple[int, int]:
    return _ASPECT_MAP.get(get_canvas_aspect(tpl), (1080, 1920))


# ── 模板库读写（内置 48 套 + 用户自定义模板合并） ─────────────────────────────

def load_builtin_templates() -> list[dict[str, Any]]:
    p = get_duet_assets_data_dir() / "templates.json"
    if not p.is_file():
        return [template_from_cells(f"{cat}·{name}", cells) for cat, name, cells in LAYOUT_PRESETS]
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, list) and data:
            return data
    except Exception:
        pass
    return [template_from_cells(f"{cat}·{name}", cells) for cat, name, cells in LAYOUT_PRESETS]


def load_all_templates(user_templates_path: str | Path | None = None) -> list[dict[str, Any]]:
    """合并内置 48 套模板与用户自定义模板（同名时用户模板覆盖内置模板）。"""
    merged: list[dict[str, Any]] = []
    by_name: dict[str, int] = {}
    for tpl in load_builtin_templates():
        if not isinstance(tpl, dict) or not tpl.get("name"):
            continue
        nm = str(tpl["name"]).strip()
        by_name[nm] = len(merged)
        merged.append(copy.deepcopy(tpl))

    if user_templates_path:
        up = Path(user_templates_path)
        if up.is_file():
            try:
                udata = json.loads(up.read_text(encoding="utf-8"))
                if isinstance(udata, list):
                    for tpl in udata:
                        if not isinstance(tpl, dict) or not tpl.get("name"):
                            continue
                        nm = str(tpl["name"]).strip()
                        tpl_copy = copy.deepcopy(tpl)
                        tpl_copy["_is_user"] = True
                        if nm in by_name:
                            merged[by_name[nm]] = tpl_copy
                        else:
                            by_name[nm] = len(merged)
                            merged.append(tpl_copy)
            except Exception:
                pass
    return merged


def save_user_template(tpl: dict[str, Any], user_templates_path: str | Path) -> list[dict[str, Any]]:
    up = Path(user_templates_path)
    up.parent.mkdir(parents=True, exist_ok=True)
    existing: list[dict[str, Any]] = []
    if up.is_file():
        try:
            raw = json.loads(up.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                existing = [x for x in raw if isinstance(x, dict)]
        except Exception:
            existing = []
    nm = str(tpl.get("name") or "").strip()
    if not nm:
        raise ValueError("模板名称不能为空")
    clean_tpl = copy.deepcopy(tpl)
    clean_tpl["name"] = nm
    clean_tpl.pop("_is_user", None)
    replaced = False
    for idx, item in enumerate(existing):
        if str(item.get("name") or "").strip() == nm:
            existing[idx] = clean_tpl
            replaced = True
            break
    if not replaced:
        existing.append(clean_tpl)
    tmp = up.with_suffix(".tmp")
    tmp.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(up)
    return load_all_templates(up)


def delete_user_template(name: str, user_templates_path: str | Path) -> list[dict[str, Any]]:
    up = Path(user_templates_path)
    if not up.is_file():
        return load_all_templates(up)
    try:
        raw = json.loads(up.read_text(encoding="utf-8"))
        existing = [x for x in raw if isinstance(x, dict) and str(x.get("name") or "").strip() != name.strip()]
        tmp = up.with_suffix(".tmp")
        tmp.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(up)
    except Exception:
        pass
    return load_all_templates(up)


def find_template_by_name(name: str, templates: list[dict[str, Any]]) -> dict[str, Any] | None:
    key = str(name or "").strip()
    if not key or not templates:
        return None
    for t in templates:
        if str(t.get("name") or "").strip() == key:
            return t
    key_low = key.lower()
    for t in templates:
        if key_low in str(t.get("name") or "").strip().lower():
            return t
    return None


def template_person_slot_count(tpl: dict[str, Any]) -> int:
    """返回模板需要的人物视频槽位数量（不含主视频 viral）。"""
    srcs = sources_used(tpl)
    return sum(1 for s in srcs if s != "viral")


def summarize_templates_for_ai(templates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """供 MCP / AI 浏览的轻量模板摘要清单。"""
    out = []
    for t in templates:
        srcs = sources_used(t)
        p_cnt = sum(1 for s in srcs if s != "viral")
        cells = tpl_cells(t)
        has_diag = tpl_diag_ys(cells) is not None
        has_pip = any(c.get("pip") for c in cells)
        kind = "斜线分屏" if has_diag else ("画中画" if has_pip else "平行/多格分屏")
        out.append({
            "name": t.get("name", ""),
            "kind": kind,
            "person_slots": p_cnt,
            "sources": srcs,
            "split_y": layout_split_y(t),
            "is_user": bool(t.get("_is_user")),
        })
    return out


# ── 短原视频电话卡起始秒数推导 ──────────────────────────────────────────────

def resolve_phone_start_sec(
    viral_duration: float,
    base_start: float = 30.0,
    short_rule: str = "adaptive_55",
) -> float | None:
    """根据原视频总时长与兜底规则，推导电话卡片实际开始显示秒数（None 表示本条隐藏）。"""
    dur = float(viral_duration or 0.0)
    base = max(0.0, float(base_start if base_start is not None else 30.0))
    if dur <= 0.5:
        return base
    if dur >= base + 3.0 or base == 0.0:
        return round(base, 2)
    rule = str(short_rule or "adaptive_55").strip().lower()
    if rule == "hide":
        return None
    if rule == "last_8s":
        return round(max(1.0, dur - 8.0), 2)
    # Default: adaptive_55 -> 55% progress while ensuring at least last 5s visible
    cand = min(dur * 0.55, max(1.0, dur - 5.0))
    return round(max(1.0, cand), 2)


# ── 探测与抽帧 ─────────────────────────────────────────────────────────────────

def probe_info(path: str) -> dict[str, Any]:
    """返回 {'duration': float, 'width': int, 'height': int, 'has_audio': bool, 'fps': float}"""
    cmd = [
        get_ffprobe(), "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    res = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8",
        errors="ignore", creationflags=_NO_WINDOW,
    )
    info: dict[str, Any] = {"duration": 0.0, "width": 0, "height": 0, "has_audio": False, "fps": 30.0}
    try:
        data = json.loads(res.stdout or "{}")
    except Exception:
        return info
    try:
        info["duration"] = float(data.get("format", {}).get("duration", 0) or 0)
    except Exception:
        pass
    for s in data.get("streams", []):
        if s.get("codec_type") == "video" and not info["width"]:
            w, h = int(s.get("width", 0)), int(s.get("height", 0))
            rot = 0
            try:
                rot = int(s.get("tags", {}).get("rotate", 0))
            except Exception:
                pass
            for sd in s.get("side_data_list", []) or []:
                if "rotation" in sd:
                    try:
                        rot = int(sd["rotation"])
                    except Exception:
                        pass
            if abs(rot) % 180 == 90:
                w, h = h, w
            info["width"], info["height"] = w, h
            fr = str(s.get("avg_frame_rate") or s.get("r_frame_rate") or "30/1")
            if "/" in fr:
                try:
                    num, den = fr.split("/", 1)
                    if float(den) > 0:
                        fps_v = float(num) / float(den)
                        if 5.0 <= fps_v <= 120.0:
                            info["fps"] = round(fps_v, 3)
                except Exception:
                    pass
        elif s.get("codec_type") == "audio":
            info["has_audio"] = True
    return info


def extract_frame_png(path: str, t: float = 0.0) -> bytes:
    """抽取 t 秒处的一帧，返回 PNG 字节（失败返回 b''）。"""
    cmd = [
        get_ffmpeg(), "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.0, t):.3f}", "-i", str(path),
        "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, creationflags=_NO_WINDOW, timeout=30)
        if res.returncode == 0 and res.stdout:
            return res.stdout
        if t > 0:
            dur = probe_info(path).get("duration", 0.0)
            if dur > 0.1 and t >= dur:
                t_mod = t % dur
                res2 = subprocess.run(
                    [
                        get_ffmpeg(), "-hide_banner", "-loglevel", "error",
                        "-ss", f"{max(0.0, t_mod):.3f}", "-i", str(path),
                        "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-",
                    ],
                    capture_output=True, creationflags=_NO_WINDOW, timeout=30,
                )
                if res2.returncode == 0 and res2.stdout:
                    return res2.stdout
            return extract_frame_png(path, 0.0)
    except Exception:
        pass
    return b""


# ── 人物视频平滑循环源预生成（Ping-Pong / Crossfade 缓存） ─────────────────────

def prepare_person_loop_source(
    person_vid: str,
    loop_mode: str = "pingpong",
    cache_dir: str | Path | None = None,
) -> tuple[str, float]:
    """
    为人物反应视频准备循环播放基片，返回 (实际用于 stream_loop 的视频路径, 单周期时长)。
    - direct: 直接返回原视频路径（零开销）。
    - pingpong: 生成“正放 + 倒放(去首尾重复帧)”的 2 倍周期静音缓存 MP4，再交由 stream_loop，彻底杜绝循环跳帧！
    - crossfade: 生成首尾 0.25s 叠化闭环静音缓存 MP4。
    """
    mode = str(loop_mode or "pingpong").strip().lower()
    p_path = Path(person_vid)
    if not p_path.is_file():
        return str(person_vid), 0.0
    p_info = probe_info(str(p_path))
    p_dur = float(p_info.get("duration") or 0.0)
    if mode == "direct" or p_dur <= 0.8:
        return str(p_path), p_dur

    c_root = Path(cache_dir) if cache_dir else Path(get_cache_dir()) / "_loop_cycles"
    c_root.mkdir(parents=True, exist_ok=True)
    st = p_path.stat()
    sig = hashlib.md5(f"{p_path.resolve()}|{st.st_size}|{st.st_mtime_ns}|{mode}".encode("utf-8")).hexdigest()[:12]
    out_mp4 = c_root / f"{p_path.stem}_{mode}_{sig}.mp4"

    with _LOOP_CACHE_GUARD:
        key_lock = _LOOP_KEY_LOCKS.setdefault(sig, threading.Lock())

    with key_lock:
        if out_mp4.is_file() and out_mp4.stat().st_size > 4096:
            cached_dur = probe_info(str(out_mp4)).get("duration") or (p_dur * 2.0 if mode == "pingpong" else max(0.5, p_dur - 0.25))
            return str(out_mp4), float(cached_dur)

        tmp_mp4 = out_mp4.with_suffix(f".{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp.mp4")
        if mode == "pingpong":
            # Forward + Reverse (trimming 0.04s from both ends of reverse avoids double-frame freeze at turnaround)
            trim_s = 0.04 if p_dur > 0.5 else 0.0
            trim_e = max(trim_s + 0.2, p_dur - 0.04) if p_dur > 0.5 else p_dur
            fc = (
                "[0:v]fps=30,format=yuv420p,split=2[f][r];"
                f"[r]trim=start={trim_s:.3f}:end={trim_e:.3f},setpts=PTS-STARTPTS,reverse[rb];"
                "[f][rb]concat=n=2:v=1:a=0[v]"
            )
        else:  # crossfade
            xf = min(0.30, max(0.10, p_dur * 0.12))
            fc = (
                f"[0:v]fps=30,format=yuv420p,split=2[a][b];"
                f"[a]trim=start=0:end={p_dur - xf:.3f},setpts=PTS-STARTPTS[body];"
                f"[b]trim=start={p_dur - xf:.3f}:end={p_dur:.3f},setpts=PTS-STARTPTS[tail];"
                f"[body]split=2[head][rest];"
                f"[head]trim=start=0:end={xf:.3f},setpts=PTS-STARTPTS[h0];"
                f"[rest]trim=start={xf:.3f},setpts=PTS-STARTPTS[r0];"
                f"[tail][h0]xfade=transition=fade:duration={xf:.3f}:offset=0[seam];"
                f"[seam][r0]concat=n=2:v=1:a=0[v]"
            )

        cmd = [
            get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(p_path),
            "-filter_complex", fc,
            "-map", "[v]", "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(tmp_mp4),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore", creationflags=_NO_WINDOW)
        if res.returncode == 0 and tmp_mp4.is_file() and tmp_mp4.stat().st_size > 4096:
            try:
                os.replace(tmp_mp4, out_mp4)
            except OSError:
                if not out_mp4.is_file():
                    return str(tmp_mp4), float(probe_info(str(tmp_mp4)).get("duration") or p_dur)
            new_dur = float(probe_info(str(out_mp4)).get("duration") or (p_dur * 2.0 if mode == "pingpong" else p_dur))
            return str(out_mp4), new_dur
        try:
            if tmp_mp4.exists():
                tmp_mp4.unlink()
        except Exception:
            pass
    # Graceful fallback to direct clip
    return str(p_path), p_dur


def _atempo_chain(speed: float) -> str:
    parts = []
    s = speed
    while s > 2.0:
        parts.append("atempo=2.0")
        s /= 2.0
    while s < 0.5:
        parts.append("atempo=0.5")
        s /= 0.5
    parts.append(f"atempo={s:.4f}")
    return ",".join(parts)


# ── 模板几何（100% 兼容 VideoTools 格式） ──────────────────────────────────────

def default_template(name: str = "默认上下分屏") -> dict[str, Any]:
    return {
        "name": name,
        "order": "viral_top",
        "split": 0.5,
        "top": {"fill": "cover", "ox": 0, "oy": 0},
        "bottom": {"fill": "cover", "ox": 0, "oy": 0},
    }


SOURCES = ["viral", "person"] + [f"person{i}" for i in range(2, 13)]
SRC_LABELS = {
    "viral": "原视频",
    "person": "人物视频1",
    **{f"person{i}": f"人物视频{i}" for i in range(2, 13)},
}
FILL_MODES = [
    ("cover", "铺满格子（超出裁切）"),
    ("width", "等宽对齐（宽=格子宽）"),
    ("height", "等高对齐（高=格子高）"),
    ("contain", "完整显示（留黑边）"),
]
ROTATE_MODES = [
    (0, "不旋转 (0°)"),
    (90, "顺时针 90° (向右转)"),
    (180, "旋转 180° (上下颠倒)"),
    (270, "逆时针 90° (向左转)"),
]


def cell_rotation(cell: dict | None = None, adj: dict | None = None) -> int:
    r1 = int((cell or {}).get("rotate", 0) or 0)
    r2 = int((adj or {}).get("rotate", 0) or 0)
    return int(round((r1 + r2) / 90.0) * 90) % 360


def make_cell(src, x, y, w, h, fill="cover", pip=False, border=0, poly=None, rotate=0) -> dict[str, Any]:
    c: dict[str, Any] = {
        "src": src, "x": x, "y": y, "w": w, "h": h,
        "fill": fill, "ox": 0, "oy": 0, "pip": pip, "border": border,
    }
    if rotate:
        c["rotate"] = int(rotate) % 360
    if poly:
        c["poly"] = [[float(px), float(py)] for px, py in poly]
    return c


def make_diag_cells(top_src="viral", bot_src="person", y_left=0.745, y_right=0.255, fill="cover") -> list[dict[str, Any]]:
    yl = max(0.05, min(0.95, float(y_left)))
    yr = max(0.05, min(0.95, float(y_right)))
    h_top = max(yl, yr)
    y_bot = min(yl, yr)
    poly_top = [[0.0, 0.0], [1.0, 0.0], [1.0, yr], [0.0, yl]]
    poly_bot = [[0.0, yl], [1.0, yr], [1.0, 1.0], [0.0, 1.0]]
    return [
        make_cell(top_src, 0.0, 0.0, 1.0, h_top, fill=fill, poly=poly_top),
        make_cell(bot_src, 0.0, y_bot, 1.0, 1.0 - y_bot, fill=fill, poly=poly_bot),
    ]


def tpl_diag_ys(cells: list) -> tuple[float, float] | None:
    if not cells or len(cells) < 2:
        return None
    c0, c1 = cells[0], cells[1]
    if c0.get("pip") or c1.get("pip"):
        return None
    p0, p1 = c0.get("poly"), c1.get("poly")
    if not p0 or not p1 or len(p0) != 4 or len(p1) != 4:
        return None
    try:
        yl0, yr0 = float(p0[3][1]), float(p0[2][1])
        yl1, yr1 = float(p1[0][1]), float(p1[1][1])
        if abs(yl0 - yl1) < 0.01 and abs(yr0 - yr1) < 0.01:
            return (yl0, yr0)
    except Exception:
        pass
    return None


def set_tpl_diag_ys(cells: list, y_left: float, y_right: float) -> bool:
    if not cells or len(cells) < 2:
        return False
    yl = max(0.05, min(0.95, float(y_left)))
    yr = max(0.05, min(0.95, float(y_right)))
    c0, c1 = cells[0], cells[1]
    h_top = max(yl, yr)
    y_bot = min(yl, yr)
    c0["x"], c0["y"], c0["w"], c0["h"] = 0.0, 0.0, 1.0, h_top
    c0["poly"] = [[0.0, 0.0], [1.0, 0.0], [1.0, yr], [0.0, yl]]
    c1["x"], c1["y"], c1["w"], c1["h"] = 0.0, y_bot, 1.0, 1.0 - y_bot
    c1["poly"] = [[0.0, yl], [1.0, yr], [1.0, 1.0], [0.0, 1.0]]
    return True


def cell_poly_px(cell: dict, tpl: dict | None = None):
    poly = cell.get("poly") if cell else None
    if not poly or len(poly) < 3:
        return None
    cw, ch = get_canvas_size(tpl)
    return [(float(pt[0]) * cw, float(pt[1]) * ch) for pt in poly]


def cell_label_rect_px(cell: dict, tpl: dict | None = None) -> tuple:
    x, y, w, h = cell_rect_px(cell, tpl)
    poly = cell.get("poly")
    if not poly or len(poly) != 4:
        return x, y, w, h
    cw, ch = get_canvas_size(tpl)
    try:
        if abs(float(poly[0][1])) < 1e-3 and abs(float(poly[1][1])) < 1e-3:
            yl, yr = float(poly[3][1]), float(poly[2][1])
            cx = (0.36 if yl >= yr else 0.64) * cw
            cy = ((yl + yr) * 0.25) * ch
        else:
            yl, yr = float(poly[0][1]), float(poly[1][1])
            cx = (0.64 if yl >= yr else 0.36) * cw
            cy = (0.5 + (yl + yr) * 0.25) * ch
        bw, bh = w * 0.55, max(80.0, h * 0.42)
        return cx - bw / 2, cy - bh / 2, bw, bh
    except Exception:
        return x, y, w, h


def auto_assign_cell_sources(cells: list, viral_idx: int | None = None) -> list:
    if not cells:
        return cells
    if viral_idx is None:
        viral_idx = next((i for i, c in enumerate(cells) if c.get("src") == "viral"), 0)
    viral_idx = max(0, min(len(cells) - 1, int(viral_idx)))
    person_srcs = [s for s in SOURCES if s != "viral"]
    p_idx = 0
    for i, c in enumerate(cells):
        if i == viral_idx:
            c["src"] = "viral"
        else:
            c["src"] = person_srcs[p_idx % len(person_srcs)]
            p_idx += 1
    return cells


def make_row_grid_cells(row_cols: list, row_heights: list | None = None, viral_index: int = 0, fill: str = "cover") -> list:
    rows = [max(1, int(c)) for c in (row_cols or [1, 1]) if int(c) >= 1]
    if not rows:
        rows = [1, 1]
    n_rows = len(rows)
    if row_heights and len(row_heights) == n_rows and sum(row_heights) > 0:
        total_h = float(sum(row_heights))
        hs = [float(h) / total_h for h in row_heights]
    else:
        if n_rows >= 3 and rows[0] == 1:
            rem = 0.5 / (n_rows - 1)
            hs = [0.5] + [rem] * (n_rows - 1)
        else:
            hs = [1.0 / n_rows] * n_rows
    cells = []
    y = 0.0
    for r_i, (n_col, rh) in enumerate(zip(rows, hs)):
        if r_i == n_rows - 1:
            rh = max(0.05, 1.0 - y)
        cw = 1.0 / n_col
        for c_i in range(n_col):
            cx = c_i * cw
            w = (1.0 - cx) if c_i == n_col - 1 else cw
            cells.append(make_cell("person", round(cx, 6), round(y, 6), round(w, 6), round(rh, 6), fill=fill))
        y += rh
    return auto_assign_cell_sources(cells, viral_idx=viral_index)


def snap_and_fill_cells(cells: list, tol: float = 0.035) -> list:
    rect_cells = [c for c in (cells or []) if not c.get("pip") and not c.get("poly")]
    if not rect_cells:
        return cells
    T = 1.0 / 3.0
    std_targets = [0.0, 0.25, T, 0.5, 2.0 * T, 0.75, 1.0]

    def snap_1d(vals: list) -> dict:
        sorted_v = sorted(vals)
        groups = []
        for v in sorted_v:
            if not groups or abs(v - groups[-1][-1]) > tol:
                groups.append([v])
            else:
                groups[-1].append(v)
        mapping = {}
        for g in groups:
            avg = sum(g) / len(g)
            best_t = avg
            best_d = tol
            if abs(avg - 0.0) <= tol * 1.3:
                best_t = 0.0
            elif abs(avg - 1.0) <= tol * 1.3:
                best_t = 1.0
            else:
                for t in std_targets:
                    d = abs(avg - t)
                    if d <= best_d:
                        best_d = d
                        best_t = t
            for v in g:
                mapping[v] = round(max(0.0, min(1.0, best_t)), 6)
        return mapping

    xs, ys = [], []
    for c in rect_cells:
        x1, y1 = float(c.get("x", 0)), float(c.get("y", 0))
        x2, y2 = x1 + float(c.get("w", 0.5)), y1 + float(c.get("h", 0.5))
        xs.extend([x1, x2])
        ys.extend([y1, y2])
    map_x = snap_1d(xs)
    map_y = snap_1d(ys)
    for c in rect_cells:
        x1, y1 = float(c.get("x", 0)), float(c.get("y", 0))
        x2, y2 = x1 + float(c.get("w", 0.5)), y1 + float(c.get("h", 0.5))
        nx1, nx2 = map_x.get(x1, x1), map_x.get(x2, x2)
        ny1, ny2 = map_y.get(y1, y1), map_y.get(y2, y2)
        if nx2 - nx1 >= 0.05:
            c["x"], c["w"] = round(nx1, 6), round(nx2 - nx1, 6)
        if ny2 - ny1 >= 0.05:
            c["y"], c["h"] = round(ny1, 6), round(ny2 - ny1, 6)
    return cells


def _layout_presets():
    T = 1.0 / 3
    pw, m = 0.28, 0.03
    py = 1 - 0.12 - pw
    full = make_cell("viral", 0, 0, 1, 1)
    pip = lambda src, x, y=py, w=pw: make_cell(src, x, y, w, w, pip=True, border=6)
    return [
        ("平行分屏", "上1 / 下1", [make_cell("viral", 0, 0, 1, 0.5), make_cell("person", 0, 0.5, 1, 0.5)]),
        ("平行分屏", "左1 / 右1", [make_cell("viral", 0, 0, 0.5, 1), make_cell("person", 0.5, 0, 0.5, 1)]),
        ("平行分屏", "左右分屏（居中，底部留白）", [make_cell("viral", 0, 0.2, 0.5, 0.5625), make_cell("person", 0.5, 0.2, 0.5, 0.5625)]),
        ("平行分屏", "上1/3 / 下2/3", [make_cell("viral", 0, 0, 1, T), make_cell("person", 0, T, 1, 1 - T)]),
        ("平行分屏", "上2/3 / 下1/3", [make_cell("viral", 0, 0, 1, 2 * T), make_cell("person", 0, 2 * T, 1, T)]),
        ("平行分屏", "纵向三等分（上中下）", [make_cell("viral", 0, 0, 1, T), make_cell("person", 0, T, 1, T), make_cell("person2", 0, 2 * T, 1, T)]),
        ("平行分屏", "上1 / 下2", [make_cell("viral", 0, 0, 1, 0.5), make_cell("person", 0, 0.5, 0.5, 0.5), make_cell("person2", 0.5, 0.5, 0.5, 0.5)]),
        ("平行分屏", "上2 / 下1", [make_cell("person", 0, 0, 0.5, 0.5), make_cell("person2", 0.5, 0, 0.5, 0.5), make_cell("viral", 0, 0.5, 1, 0.5)]),
        ("平行分屏", "上1 / 下3", [make_cell("viral", 0, 0, 1, 0.5), make_cell("person", 0, 0.5, T, 0.5), make_cell("person2", T, 0.5, T, 0.5), make_cell("person3", 2 * T, 0.5, T, 0.5)]),
        ("平行分屏", "上1 / 下4（田字底）", [make_cell("viral", 0, 0, 1, 0.5), make_cell("person", 0, 0.5, 0.5, 0.25), make_cell("person2", 0.5, 0.5, 0.5, 0.25), make_cell("person3", 0, 0.75, 0.5, 0.25), make_cell("person4", 0.5, 0.75, 0.5, 0.25)]),
        ("平行分屏", "四宫格（2×2）", make_row_grid_cells([2, 2], [0.5, 0.5], viral_index=0)),
        ("不平行/斜线", "斜线分屏（左低右高·主上人下）", make_diag_cells("viral", "person", 0.745, 0.255)),
        ("不平行/斜线", "斜线分屏（左低右高·人上主下）", make_diag_cells("person", "viral", 0.745, 0.255)),
        ("不平行/斜线", "斜线分屏（左高右低·主上人下）", make_diag_cells("viral", "person", 0.255, 0.745)),
        ("不平行/斜线", "斜线分屏（左高右低·人上主下）", make_diag_cells("person", "viral", 0.255, 0.745)),
        ("画中画", "全屏背景 + 单小窗", [full, pip("person", 1 - m - pw)]),
        ("画中画", "全屏背景 + 双小窗", [full, pip("person", m), pip("person2", 1 - m - pw)]),
    ]


LAYOUT_PRESETS = _layout_presets()


def template_from_cells(name: str, cells: list) -> dict[str, Any]:
    tpl: dict[str, Any] = {"name": name, "cells": copy.deepcopy(cells)}
    if tpl_diag_ys(cells) is not None:
        tpl["divider"] = {"width": 8, "color": "#000000"}
    return tpl


def tpl_cells(tpl: dict) -> list[dict[str, Any]]:
    if tpl.get("cells"):
        return tpl["cells"]
    _, ch = get_canvas_size(tpl)
    split_px = max(50, min(ch - 50, int(round(ch * float(tpl.get("split", 0.5))))))
    s = split_px / ch
    top_src, bot_src = ("person", "viral") if tpl.get("order", "person_top") == "person_top" else ("viral", "person")
    out = []
    for src, y, h, key in ((top_src, 0.0, s, "top"), (bot_src, s, 1 - s, "bottom")):
        b = tpl.get(key, {}) or {}
        cell = make_cell(src, 0.0, y, 1.0, h, fill=b.get("fill", "width"), rotate=int(b.get("rotate", 0) or 0))
        cell["ox"], cell["oy"] = int(b.get("ox", 0)), int(b.get("oy", 0))
        if b.get("ref_size"):
            cell["ref_size"] = list(b["ref_size"])
        out.append(cell)
    return out


def _ev(v: float) -> int:
    return int(round(v / 2.0)) * 2


def cell_rect_px(cell: dict, tpl: dict | None = None) -> tuple[int, int, int, int]:
    cw, ch = get_canvas_size(tpl)
    x1 = max(0, min(cw, _ev(float(cell["x"]) * cw)))
    y1 = max(0, min(ch, _ev(float(cell["y"]) * ch)))
    x2 = max(0, min(cw, _ev((float(cell["x"]) + float(cell["w"])) * cw)))
    y2 = max(0, min(ch, _ev((float(cell["y"]) + float(cell["h"])) * ch)))
    return x1, y1, max(2, x2 - x1), max(2, y2 - y1)


def ordered_cells(tpl: dict) -> list[tuple[int, dict[str, Any]]]:
    cells = list(enumerate(tpl_cells(tpl)))
    return [x for x in cells if not x[1].get("pip")] + [x for x in cells if x[1].get("pip")]


def sources_used(tpl: dict) -> list[str]:
    used = {c.get("src") for c in tpl_cells(tpl)}
    return [s for s in SOURCES if s in used]


def layout_split_y(tpl: dict) -> int:
    cw, ch = get_canvas_size(tpl)
    cells = [c for c in tpl_cells(tpl) if not c.get("pip")]
    diag = tpl_diag_ys(cells)
    if diag is not None:
        return int(round((diag[0] + diag[1]) * 0.5 * ch))
    rects = [cell_rect_px(c, tpl) for c in cells]
    ys = sorted({y + h for _, y, _, h in rects if 0 < y + h < ch})
    for y in ys:
        span = sum(w for _, cy, w, rh in rects if abs((cy + rh) - y) <= 2)
        if span >= cw - 4:
            return y
    if ys:
        return ys[0]
    return int(round(ch * float(tpl.get("split") or 0.5)))


def box_layout(tpl: dict) -> dict[str, Any]:
    return {"split_y": layout_split_y(tpl), "cells": tpl_cells(tpl)}


def tpl_bg_color(tpl: dict | None) -> str:
    c = str((tpl or {}).get("bg_color") or "#000000").strip()
    return c if c.startswith("#") and len(c) in (4, 7) else "#000000"


def tpl_divider(tpl: dict | None) -> tuple[int, str]:
    d = (tpl or {}).get("divider") or {}
    try:
        w = max(0, int(d.get("width", 0) or 0))
    except Exception:
        w = 0
    c = str(d.get("color") or "#FFFFFF")
    return w, (c if c.startswith("#") else "#FFFFFF")


def divider_lines(tpl: dict) -> list[tuple[float, float, float, float]]:
    wd, _ = tpl_divider(tpl)
    if wd <= 0:
        return []
    cw, ch = get_canvas_size(tpl)
    cells = [c for c in tpl_cells(tpl) if not c.get("pip")]
    diag = tpl_diag_ys(cells)
    if diag is not None:
        return [(0.0, diag[0] * ch, float(cw), diag[1] * ch)]
    return []


def divider_rects(tpl: dict) -> list[tuple[int, int, int, int]]:
    wd, _ = tpl_divider(tpl)
    if wd <= 0:
        return []
    cw, ch = get_canvas_size(tpl)
    cells = [c for c in tpl_cells(tpl) if not c.get("pip") and not c.get("poly")]
    rects = [cell_rect_px(c, tpl) for c in cells]
    half = wd / 2.0
    raw = []
    for i, (ax, ay, aw, ah) in enumerate(rects):
        for j, (bx, by, bw, bh) in enumerate(rects):
            if i == j:
                continue
            if abs(ax + aw - bx) <= 3:
                y0, y1 = max(ay, by), min(ay + ah, by + bh)
                if y1 - y0 > 2:
                    x = (ax + aw + bx) / 2.0
                    raw.append((x - half, y0, wd, y1 - y0))
            if abs(ay + ah - by) <= 3:
                x0, x1 = max(ax, bx), min(ax + aw, bx + bw)
                if x1 - x0 > 2:
                    y = (ay + ah + by) / 2.0
                    raw.append((x0, y - half, x1 - x0, wd))
    out, seen = [], set()
    for x, y, w, h in raw:
        x1, y1 = max(0, int(round(x))), max(0, int(round(y)))
        x2, y2 = min(cw, int(round(x + w))), min(ch, int(round(y + h)))
        if x2 - x1 < 1 or y2 - y1 < 1:
            continue
        key = (x1, y1, x2 - x1, y2 - y1)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _ff_color(hexc: str) -> str:
    h = (hexc or "#000000").lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return "0x" + (h.upper() if len(h) == 6 else "000000")


def _even(v: float) -> int:
    v = int(round(v))
    return max(2, v - (v % 2))


def place_in_cell(
    src_w: int,
    src_h: int,
    cw: int,
    ch: int,
    cell: dict,
    adj: dict | None = None,
    tpl: dict | None = None,
    already_rotated: bool = False,
) -> tuple[int, int, int, int]:
    adj = adj or {}
    canv_w, canv_h = get_canvas_size(tpl)
    if src_w <= 0 or src_h <= 0:
        src_w, src_h = canv_w, canv_h
    rot = cell_rotation(cell, adj)
    if not already_rotated and rot in (90, 270):
        src_w, src_h = src_h, src_w
    ref = cell.get("ref_size")
    if isinstance(ref, (list, tuple)) and len(ref) == 2 and ref[0] > 0 and ref[1] > 0:
        ref_w, ref_h = float(ref[0]), float(ref[1])
    else:
        ref_w, ref_h = float(REF_W), float(REF_H)
    is_adapted = (abs(ref_w - canv_w) > 1 or abs(ref_h - canv_h) > 1)

    fill = cell.get("fill", "cover")
    sx, sy = cw / src_w, ch / src_h
    s = {"width": sx, "height": sy, "contain": min(sx, sy)}.get(fill, max(sx, sy))
    if (is_adapted or rot in (90, 270)) and fill in ("width", "height") and s < max(sx, sy):
        s = max(sx, sy)
    s *= float(adj.get("scale", 100)) / 100.0
    sw, sh = _even(src_w * s), _even(src_h * s)

    ox_raw = float(cell.get("ox", 0)) * (canv_w / ref_w)
    oy_raw = float(cell.get("oy", 0)) * (canv_h / ref_h)
    bx = (cw - sw) / 2.0 + ox_raw
    by = (ch - sh) / 2.0 + oy_raw
    if is_adapted and fill != "contain":
        if sw >= cw:
            bx = max(float(cw - sw), min(0.0, bx))
        if sh >= ch:
            by = max(float(ch - sh), min(0.0, by))
    x = bx + int(adj.get("dx", 0))
    y = by + int(adj.get("dy", 0))
    return sw, sh, int(round(x)), int(round(y))


def task_source(task: dict, src: str):
    if src == "viral":
        p = task.get("viral")
        if not p:
            return None
        return p, task.get("v_w", 0), task.get("v_h", 0), bool(task.get("v_audio"))
    if src == "person":
        p = task.get("cache") or task.get("person")
        if not p:
            return None
        return p, task.get("p_w", 0), task.get("p_h", 0), bool(task.get("p_audio"))
    try:
        k = int(src.replace("person", "")) - 2
    except ValueError:
        return None
    ex = task.get("extra") or []
    if 0 <= k < len(ex) and (ex[k].get("cache") or ex[k].get("person")):
        e = ex[k]
        return e.get("cache") or e.get("person"), e.get("w", 0), e.get("h", 0), bool(e.get("audio"))
    return None


def task_source_meta(task: dict, src: str):
    if src == "viral":
        p = task.get("viral")
        if not p:
            return None
        return {
            "path": p,
            "w": task.get("v_w", 0),
            "h": task.get("v_h", 0),
            "audio": bool(task.get("v_audio")),
            "raw_audio": bool(task.get("v_audio")),
            "dur": float(task.get("v_dur") or task.get("duration") or 0),
            "need_loop_align": False,
        }
    if src == "person":
        raw_p = task.get("person")
        cache_p = task.get("cache") or raw_p
        if not cache_p:
            return None
        is_pre_aligned = bool(
            cache_p and raw_p
            and os.path.normcase(os.path.abspath(cache_p)) != os.path.normcase(os.path.abspath(raw_p))
        )
        return {
            "path": cache_p,
            "raw_path": raw_p or cache_p,
            "w": task.get("p_w", 0),
            "h": task.get("p_h", 0),
            "audio": bool(task.get("p_audio")),
            "raw_audio": bool(task.get("p_raw_audio", task.get("p_audio", False))),
            "dur": float(task.get("p_dur") or 0),
            "need_loop_align": not is_pre_aligned and not bool(task.get("skip_align", False)),
        }
    try:
        k = int(src.replace("person", "")) - 2
    except ValueError:
        return None
    ex = task.get("extra") or []
    if 0 <= k < len(ex) and (ex[k].get("cache") or ex[k].get("person")):
        e = ex[k]
        raw_p = e.get("person")
        cache_p = e.get("cache") or raw_p
        is_pre_aligned = bool(
            cache_p and raw_p
            and os.path.normcase(os.path.abspath(cache_p)) != os.path.normcase(os.path.abspath(raw_p))
        )
        return {
            "path": cache_p,
            "raw_path": raw_p or cache_p,
            "w": e.get("w", 0),
            "h": e.get("h", 0),
            "audio": bool(e.get("audio")),
            "raw_audio": bool(e.get("raw_audio", e.get("audio", False))),
            "dur": float(e.get("dur") or 0),
            "need_loop_align": not is_pre_aligned and not bool(task.get("skip_align", False)),
        }
    return None


# ── 编码器探测与多边形遮罩 ─────────────────────────────────────────────────────

ENCODERS = {
    "auto": "auto",
    "cpu": "libx264",
    "nvenc": "h264_nvenc",
    "amf": "h264_amf",
    "qsv": "h264_qsv",
}

_DETECTED_ENCODER: str | None = None


def detect_best_duet_encoder() -> str:
    global _DETECTED_ENCODER
    if _DETECTED_ENCODER is not None:
        return _DETECTED_ENCODER
    try:
        from services.story_edit_engine import detect_best_h264_encoder
        best = str(detect_best_h264_encoder() or "libx264").lower()
        for k, v in ENCODERS.items():
            if v == best:
                _DETECTED_ENCODER = k
                return k
    except Exception:
        pass
    _DETECTED_ENCODER = "cpu"
    return "cpu"


def _encoder_args(enc_key: str, q: int) -> list[str]:
    key = enc_key if enc_key != "auto" else detect_best_duet_encoder()
    if key == "nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", str(q), "-b:v", "0"]
    if key == "amf":
        return ["-c:v", "h264_amf", "-quality", "balanced", "-rc", "cqp", "-qp_i", str(q), "-qp_p", str(q)]
    if key == "qsv":
        return ["-c:v", "h264_qsv", "-global_quality", str(q)]
    return ["-c:v", "libx264", "-preset", "medium", "-crf", str(q)]


def _ensure_cell_mask_png(cell: dict, x: int, y: int, w: int, h: int, tpl: dict | None = None) -> str:
    pts = cell_poly_px(cell, tpl)
    if not pts:
        return ""
    key_str = f"{w}x{h}:{x},{y}:" + ";".join(f"{px:.2f},{py:.2f}" for px, py in pts)
    digest = hashlib.md5(key_str.encode("utf-8")).hexdigest()[:12]
    mask_dir = os.path.join(get_cache_dir(), "_masks")
    os.makedirs(mask_dir, exist_ok=True)
    out_p = os.path.join(mask_dir, f"cell_mask_{w}x{h}_{digest}.png")
    if os.path.isfile(out_p) and os.path.getsize(out_p) > 0:
        return out_p
    from PyQt6.QtCore import Qt, QPointF
    from PyQt6.QtGui import QImage, QPainter, QColor, QPolygonF, QPen
    img = QImage(w, h, QImage.Format.Format_Grayscale8)
    img.fill(0)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor(255, 255, 255), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(QColor(255, 255, 255))
    poly = QPolygonF([QPointF(px - x, py - y) for px, py in pts])
    p.drawPolygon(poly)
    p.end()
    tmp_p = f"{out_p}.{os.getpid()}.tmp.png"
    img.save(tmp_p, "PNG")
    try:
        os.replace(tmp_p, out_p)
    except Exception:
        if os.path.exists(tmp_p):
            try:
                os.remove(tmp_p)
            except Exception:
                pass
    return out_p


def _ensure_diag_divider_png(tpl: dict) -> str:
    lines = divider_lines(tpl)
    wd, col_hex = tpl_divider(tpl)
    if not lines or wd <= 0:
        return ""
    cw, ch = get_canvas_size(tpl)
    key_str = f"{cw}x{ch}:{wd}:{col_hex}:" + ";".join(
        f"{x1:.2f},{y1:.2f},{x2:.2f},{y2:.2f}" for x1, y1, x2, y2 in lines
    )
    digest = hashlib.md5(key_str.encode("utf-8")).hexdigest()[:12]
    mask_dir = os.path.join(get_cache_dir(), "_masks")
    os.makedirs(mask_dir, exist_ok=True)
    out_p = os.path.join(mask_dir, f"diag_div_{digest}.png")
    if os.path.isfile(out_p) and os.path.getsize(out_p) > 0:
        return out_p
    from PyQt6.QtCore import Qt, QPointF
    from PyQt6.QtGui import QImage, QPainter, QColor, QPen
    img = QImage(cw, ch, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(col_hex), float(wd), Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap, Qt.PenJoinStyle.MiterJoin)
    p.setPen(pen)
    for x1, y1, x2, y2 in lines:
        p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
    p.end()
    tmp_p = f"{out_p}.{os.getpid()}.tmp.png"
    img.save(tmp_p, "PNG")
    try:
        os.replace(tmp_p, out_p)
    except Exception:
        if os.path.exists(tmp_p):
            try:
                os.remove(tmp_p)
            except Exception:
                pass
    return out_p


# ── 构建合拍最终渲染 FFmpeg 命令 ────────────────────────────────────────────────

def build_render_cmd(
    task: dict,
    tpl: dict,
    out_path: str,
    *,
    title_png: str = "",
    title_end: float = 0.0,
    phone_png: str = "",
    phone_start: float | None = 30.0,
    wm_png: str = "",
    global_speed: float = 1.0,
    max_3min: bool = False,
    mute_viral: bool = False,
    volume: float = 1.0,
    person_speed: float | None = None,
    mute_person: bool = True,
    loop_mode: str = "pingpong",
    out_w: int = 1080,
    out_h: int = 1920,
    quality: int = 21,
    enc_key: str = "auto",
) -> list[str]:
    """
    构建合拍最终 FFmpeg 渲染命令：
    - 以原视频 (`viral`) 时长为基准；
    - 原视频默认保留声音，人物反应视频默认静音；
    - 人物反应视频按 `loop_mode` (`pingpong`/`direct`/`crossfade`) 平滑循环并精准裁齐原视频时长；
    - 标题卡片 `between(t,0,title_end)`；电话卡片 `gte(t,phone_start)`（若 `phone_start is None` 则跳过）。
    """
    D = float(task.get("duration") or task.get("v_dur") or 0.0)
    if D <= 0.1 and task.get("viral"):
        D = float(probe_info(task["viral"]).get("duration") or 10.0)
    adj = task.get("adj", {}) or {}
    p_speed = max(0.1, float(person_speed if person_speed is not None else task.get("person_speed", 1.0)))
    p_mute = bool(mute_person)
    canv_w, canv_h = get_canvas_size(tpl)
    cells = [(i, cl) for i, cl in ordered_cells(tpl) if task_source(task, cl.get("src"))]

    cmd = [get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error"]
    src_idx, src_info, src_meta = {}, {}, {}
    for _, cl in cells:
        sname = cl["src"]
        if sname not in src_idx:
            meta = task_source_meta(task, sname)
            if not meta:
                continue
            in_path = meta["path"]
            in_dur = float(meta["dur"] or 0.0)
            if sname != "viral" and meta["need_loop_align"]:
                # Prepare smooth pingpong/crossfade cycle clip for person reaction videos
                eff_loop_mode = str(task.get("loop_mode") or loop_mode or "pingpong").strip().lower()
                in_path, cycle_dur = prepare_person_loop_source(in_path, loop_mode=eff_loop_mode)
                if cycle_dur > 0:
                    in_dur = cycle_dur
                meta["path"] = in_path
                meta["dur"] = in_dur
                if eff_loop_mode != "direct":
                    meta["audio"] = False
                    meta["raw_audio"] = False
            elif in_dur <= 0:
                in_dur = float(probe_info(in_path).get("duration") or 0.0)
                meta["dur"] = in_dur

            src_idx[sname] = len(src_idx)
            src_info[sname] = (in_path, meta["w"], meta["h"], meta["audio"])
            src_meta[sname] = meta

            if meta["need_loop_align"]:
                eff_dur = (in_dur / p_speed) if in_dur > 0 else D
                loops = max(1, math.ceil(D / eff_dur)) if eff_dur > 0 else 1
                if loops > 1:
                    cmd += ["-stream_loop", str(loops - 1)]
            cmd += ["-i", in_path]

    idx = len(src_idx)
    title_idx = phone_idx = None
    if title_png and os.path.isfile(title_png) and float(title_end or 0.0) > 0.05:
        cmd += ["-loop", "1", "-t", f"{D:.3f}", "-i", title_png]
        title_idx = idx
        idx += 1
    if phone_png and os.path.isfile(phone_png) and phone_start is not None and float(phone_start) < D:
        cmd += ["-loop", "1", "-t", f"{D:.3f}", "-i", phone_png]
        phone_idx = idx
        idx += 1

    wm_idx = None
    if wm_png and os.path.isfile(wm_png):
        cmd += ["-loop", "1", "-t", f"{D:.3f}", "-i", wm_png]
        wm_idx = idx
        idx += 1

    cell_mask_idx = {}
    for k, (_ci, cl) in enumerate(cells):
        if cl.get("poly"):
            x, y, w, h = cell_rect_px(cl, tpl)
            mp = _ensure_cell_mask_png(cl, x, y, w, h, tpl)
            if mp and os.path.isfile(mp):
                cmd += ["-loop", "1", "-t", f"{D:.3f}", "-i", mp]
                cell_mask_idx[k] = idx
                idx += 1

    diag_div_idx = None
    diag_div_png = _ensure_diag_divider_png(tpl)
    if diag_div_png and os.path.isfile(diag_div_png):
        cmd += ["-loop", "1", "-t", f"{D:.3f}", "-i", diag_div_png]
        diag_div_idx = idx
        idx += 1

    fc = [f"color=c={_ff_color(tpl_bg_color(tpl))}:s={canv_w}x{canv_h}:r=30:d={D:.3f}[base]"]
    labels = {}
    for sname, si in src_idx.items():
        meta = src_meta[sname]
        base_v = f"{si}:v"
        if meta["need_loop_align"]:
            vf_parts = []
            if abs(p_speed - 1.0) > 1e-3:
                vf_parts.append(f"setpts=PTS/{p_speed:.4f}")
            vf_parts.append(f"trim=duration={D:.3f},setpts=PTS-STARTPTS")
            base_v = f"palign_v{si}"
            fc.append(f"[{si}:v]{','.join(vf_parts)}[{base_v}]")
        n = sum(1 for _, cl in cells if cl["src"] == sname)
        if n == 1:
            labels[sname] = [base_v]
        else:
            outs = [f"src{si}_{j}" for j in range(n)]
            fc.append(f"[{base_v}]split={n}" + "".join(f"[{o}]" for o in outs))
            labels[sname] = outs

    last = "base"
    div_rects = divider_rects(tpl)
    div_color = _ff_color(tpl_divider(tpl)[1])
    div_done = (not div_rects) and (diag_div_idx is None)

    def _add_dividers(src_label):
        cur = src_label
        if div_rects:
            chain = ",".join(
                f"drawbox=x={x}:y={y}:w={w}:h={h}:color={div_color}@1:t=fill"
                for x, y, w, h in div_rects
            )
            fc.append(f"[{cur}]{chain}[dv_r]")
            cur = "dv_r"
        if diag_div_idx is not None:
            fc.append(f"[{cur}][{diag_div_idx}:v]overlay=0:0[dv_d]")
            cur = "dv_d"
        return cur

    for k, (_ci, cl) in enumerate(cells):
        if not div_done and cl.get("pip"):
            last = _add_dividers(last)
            div_done = True
        x, y, w, h = cell_rect_px(cl, tpl)
        info = src_info[cl["src"]]
        c_adj = adj.get(cl["src"])
        rot = cell_rotation(cl, c_adj)
        sw, sh, ox, oy = place_in_cell(info[1], info[2], w, h, cl, c_adj, tpl)
        lab = labels[cl["src"]].pop(0)
        b = int(cl.get("border", 0) or 0)
        if b > 0 and k not in cell_mask_idx:
            fc.append(f"color=c=white:s={w + 2 * b}x{h + 2 * b}:r=30:d={D:.3f}[bd{k}]")
            fc.append(f"[{last}][bd{k}]overlay={x - b}:{y - b}[lb{k}]")
            last = f"lb{k}"
        fc.append(f"color=c=black:s={w}x{h}:r=30:d={D:.3f}[box{k}]")
        rot_f = {90: "transpose=1,", 180: "hflip,vflip,", 270: "transpose=2,"}.get(rot, "")
        fc.append(f"[{lab}]{rot_f}scale={sw}:{sh},setsar=1[sv{k}]")
        if k in cell_mask_idx:
            m_idx = cell_mask_idx[k]
            fc.append(f"[box{k}][sv{k}]overlay=x={ox}:y={oy}:eof_action=repeat,format=yuva420p[cb_raw{k}]")
            fc.append(f"[{m_idx}:v]format=gray[msk{k}]")
            fc.append(f"[cb_raw{k}][msk{k}]alphamerge[cb{k}]")
        else:
            fc.append(f"[box{k}][sv{k}]overlay=x={ox}:y={oy}:eof_action=repeat[cb{k}]")
        fc.append(f"[{last}][cb{k}]overlay={x}:{y}[l{k}]")
        last = f"l{k}"
    if not div_done:
        last = _add_dividers(last)

    if title_idx is not None:
        fc.append(f"[{last}][{title_idx}:v]overlay=0:0:enable='between(t,0,{float(title_end):.3f})'[s3]")
        last = "s3"
    if phone_idx is not None:
        fc.append(f"[{last}][{phone_idx}:v]overlay=0:0:enable='gte(t,{float(phone_start):.3f})'[s4]")
        last = "s4"
    if wm_idx is not None:
        fc.append(f"[{last}][{wm_idx}:v]overlay=0:0[s5]")
        last = "s5"
    fc.append(f"[{last}]scale={out_w}:{out_h},format=yuv420p[outv]")

    audio_srcs = []
    if "viral" in src_idx and src_info["viral"][3] and not mute_viral:
        audio_srcs.append(f"[{src_idx['viral']}:a]")
    for sname, si in src_idx.items():
        if sname == "viral":
            continue
        meta = src_meta[sname]
        if (not p_mute) and meta["raw_audio"]:
            if meta["need_loop_align"]:
                af_parts = []
                if abs(p_speed - 1.0) > 1e-3:
                    af_parts.append(_atempo_chain(p_speed))
                af_parts.append(f"atrim=duration={D:.3f},asetpts=PTS-STARTPTS")
                pa_lbl = f"palign_a{si}"
                fc.append(f"[{si}:a]{','.join(af_parts)}[{pa_lbl}]")
                audio_srcs.append(f"[{pa_lbl}]")
            elif src_info[sname][3]:
                audio_srcs.append(f"[{si}:a]")

    amap = None
    if len(audio_srcs) >= 2:
        fc.append("".join(audio_srcs) + f"amix=inputs={len(audio_srcs)}:duration=longest:normalize=0,volume={volume:.2f}[outa]")
        amap = "[outa]"
    elif len(audio_srcs) == 1:
        fc.append(f"{audio_srcs[0]}volume={volume:.2f}[outa]")
        amap = "[outa]"

    final_v = "outv"
    final_a = amap.strip("[]") if amap else None

    speed = max(0.1, float(global_speed))
    if max_3min and D > 180.0:
        req_speed = D / 179.5
        if req_speed > speed:
            speed = req_speed

    if abs(speed - 1.0) > 1e-3:
        fc.append(f"[{final_v}]setpts=PTS/{speed:.4f}[speedv]")
        final_v = "speedv"
        if final_a:
            af = _atempo_chain(speed)
            fc.append(f"[{final_a}]{af}[speeda]")
            final_a = "speeda"

    cmd += ["-filter_complex", ";".join(fc), "-map", f"[{final_v}]"]
    if final_a:
        cmd += ["-map", f"[{final_a}]", "-c:a", "aac", "-b:a", "192k"]
    else:
        cmd += ["-an"]
    cmd += _encoder_args(enc_key, quality)

    out_duration = D / speed
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    cmd += ["-t", f"{out_duration:.3f}", "-movflags", "+faststart", os.path.abspath(out_path)]
    return cmd


def run_render_cmd(cmd: list[str]) -> tuple[int, str]:
    res = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8",
        errors="ignore", creationflags=_NO_WINDOW,
    )
    return res.returncode, res.stderr
