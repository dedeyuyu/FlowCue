# -*- coding: utf-8 -*-
"""
services/duet_card_renderer.py — 合拍双引擎透明卡片渲染器（QPainter 预设引擎 + HTML/CSS/SVG 自由创新引擎）。

支持三种卡片产出通道并统一输出 `1080×1920`（或自定义画布尺寸）RGBA 透明底 PNG：
  1. 引擎 A（QPainter 预设引擎）：复用 187 套 VideoTools 标题/电话预设 + 182 款离线字体，
     0.05s 出图，且可在 FlowCue 界面内实时可视化拖拽微调字号、位置与配色；
  2. 引擎 B（HTML/CSS/SVG 本地无头渲染）：供 AGY CLI AI 对照「📚 创作图鉴」自由创新设计复杂版式、
     渐变艺术字、SVG 电话/WhatsApp 图标、任意局部关键词高亮与毛玻璃底框，调用系统 Edge/Chrome
     `--headless=new --default-background-color=00000000` 离线 1 秒渲染无损透明 PNG；
  3. 引擎 C（外部透明 PNG / Canva 导出）：直接透传或按画布居中缩放落盘，与引擎 A/B 无缝混用。
"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from services.duet_engine import get_duet_assets_data_dir, get_duet_fonts_dir

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

_PHONE_PRESET_KEYWORDS = (
    "电话",
    "whatsapp",
    "ecosistema",
    "llamanos",
    "llámanos",
    "escríbeme",
    "phone",
    "cta",
    "牧师呼召",
    "翠绿信任盾牌",
)


# ── 卡片预设库读写 ─────────────────────────────────────────────────────────────

def load_builtin_card_presets() -> dict[str, dict[str, Any]]:
    p = get_duet_assets_data_dir() / "card_presets.json"
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


def load_all_card_presets(user_presets_path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    merged = copy.deepcopy(load_builtin_card_presets())
    if user_presets_path:
        up = Path(user_presets_path)
        if up.is_file():
            try:
                udata = json.loads(up.read_text(encoding="utf-8"))
                if isinstance(udata, dict):
                    for k, v in udata.items():
                        if isinstance(v, dict):
                            item = copy.deepcopy(v)
                            item["_is_user"] = True
                            merged[str(k)] = item
            except Exception:
                pass
    return merged


def save_user_card_preset(
    name: str,
    cfg: dict[str, Any],
    user_presets_path: str | Path,
    *,
    kind: str = "title",
) -> dict[str, dict[str, Any]]:
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("卡片预设名称不能为空")
    up = Path(user_presets_path)
    up.parent.mkdir(parents=True, exist_ok=True)
    existing: dict[str, Any] = {}
    if up.is_file():
        try:
            raw = json.loads(up.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                existing = raw
        except Exception:
            existing = {}
    item = copy.deepcopy(cfg)
    item["_kind"] = "phone" if kind == "phone" else "title"
    item["_is_user"] = True
    existing[clean_name] = item
    tmp = up.with_suffix(".tmp")
    tmp.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(up)
    return load_all_card_presets(up)


def infer_preset_kind(name: str, cfg: dict[str, Any]) -> str:
    explicit = str((cfg or {}).get("_kind") or "").strip().lower()
    if explicit in ("title", "phone"):
        return explicit
    low = str(name or "").lower()
    if any(kw in low for kw in _PHONE_PRESET_KEYWORDS):
        return "phone"
    if str((cfg or {}).get("icon") or "none").lower() != "none":
        return "phone"
    if str((cfg or {}).get("split") or "none").lower() == "horizontal":
        return "phone"
    if float((cfg or {}).get("time", 8.0) or 8.0) >= 25.0:
        return "phone"
    return "title"


def list_card_preset_names(
    kind: str = "all",
    user_presets_path: str | Path | None = None,
) -> list[str]:
    all_p = load_all_card_presets(user_presets_path)
    if kind in ("all", "", None):
        return list(all_p.keys())
    return [k for k, v in all_p.items() if infer_preset_kind(k, v) == kind]


def summarize_card_presets_for_ai(
    kind: str = "all",
    user_presets_path: str | Path | None = None,
    limit: int = 40,
) -> list[dict[str, Any]]:
    all_p = load_all_card_presets(user_presets_path)
    out = []
    for name, cfg in all_p.items():
        k = infer_preset_kind(name, cfg)
        if kind not in ("all", "", None) and k != kind:
            continue
        out.append({
            "name": name,
            "kind": k,
            "font_family": cfg.get("font_family", ""),
            "color": cfg.get("color", "#FFFFFF"),
            "hl_color": cfg.get("hl_color", "#FFD400"),
            "bg": bool(cfg.get("bg", False)),
            "bg_shape": cfg.get("bg_shape", "rounded"),
            "bg_color": cfg.get("bg_color", ""),
            "icon": cfg.get("icon", "none"),
            "split": cfg.get("split", "none"),
        })
        if len(out) >= limit:
            break
    return out


# ── 本地字体库枚举与 @font-face 自动注入 ──────────────────────────────────────

def list_bundled_font_files() -> list[Path]:
    fdir = get_duet_fonts_dir()
    if not fdir.is_dir():
        return []
    return sorted(
        [p for p in fdir.iterdir() if p.is_file() and p.suffix.lower() in (".ttf", ".otf")],
        key=lambda p: p.name.lower(),
    )


def _build_local_font_face_css(selected_families: list[str] | None = None) -> str:
    """为本地 `assets/duet_fonts/` 字体生成 `@font-face` CSS 规则，供 HTML 离线精准渲染。"""
    files = list_bundled_font_files()
    if not files:
        return ""
    want = {s.strip().lower() for s in (selected_families or []) if str(s or "").strip()}
    # Common high-impact families always registered if present
    default_core = {
        "oswald", "montserrat", "anton", "bebasneue", "bebas-neue", "roboto",
        "poppins", "playfairdisplay", "playfair-display", "lora", "merriweather",
        "nunito", "opensans", "firasans", "barlowcondensed", "passionone",
        "lilitaone", "titanone", "archivo", "dmsans", "teko", "rowdies",
    }
    rules: list[str] = []
    for fp in files:
        stem = fp.stem
        norm = re.sub(r"[^a-z0-9]+", "", stem.lower())
        base_fam = re.sub(r"[-_](regular|bold|black|semibold|extrabold|medium|light|thin|italic|variablefont.*|\d+)$", "", stem, flags=re.I)
        base_fam = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base_fam).replace("-", " ").replace("_", " ").strip()
        base_norm = re.sub(r"[^a-z0-9]+", "", base_fam.lower())
        if want and (norm not in want and base_norm not in want and not any(w in norm for w in want)):
            continue
        if not want and not any(c in norm for c in default_core):
            continue

        weight = "700"
        sl = stem.lower()
        if "black" in sl or "900" in sl:
            weight = "900"
        elif "extrabold" in sl or "800" in sl:
            weight = "800"
        elif "semibold" in sl or "600" in sl:
            weight = "600"
        elif "bold" in sl or "700" in sl:
            weight = "700"
        elif "medium" in sl or "500" in sl:
            weight = "500"
        elif "light" in sl or "300" in sl:
            weight = "300"
        elif "regular" in sl or "400" in sl:
            weight = "400"
        if "variablefont" in sl:
            weight = "100 900"

        style = "italic" if "italic" in sl else "normal"
        uri = fp.resolve().as_uri()
        fmt = "opentype" if fp.suffix.lower() == ".otf" else "truetype"
        fam_names = {base_fam, stem}
        for fn in fam_names:
            if not fn:
                continue
            rules.append(
                f"@font-face {{ font-family: '{fn}'; src: url('{uri}') format('{fmt}'); "
                f"font-weight: {weight}; font-style: {style}; font-display: block; }}"
            )
    return "\n".join(rules)


# ── 引擎 A：QPainter 卡片直接输出透明 PNG ─────────────────────────────────────

def render_qpainter_card_to_png(
    cfg: dict[str, Any],
    text: str,
    out_png_path: str | Path,
    *,
    split_y: int = 960,
    task_index: int = 0,
    canvas_wh: tuple[int, int] = (1080, 1920),
    preset_name: str = "",
    user_presets_path: str | Path | None = None,
) -> dict[str, Any]:
    """
    使用 QPainter 引擎渲染透明底 PNG（支持在 PyQt GUI 进程及独立 MCP 子进程调用）。
    """
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtGui import QGuiApplication

    app = QGuiApplication.instance()
    created_app = False
    if app is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication([])
        created_app = True

    from services.duet_qpainter_render import default_card, render_card_layer

    merged_cfg = default_card("phone" if float(cfg.get("time", 8.0) or 8.0) >= 25.0 else "title")
    if preset_name:
        presets = load_all_card_presets(user_presets_path)
        p_cfg = presets.get(preset_name)
        if isinstance(p_cfg, dict):
            merged_cfg.update({k: v for k, v in p_cfg.items() if not str(k).startswith("_")})
    if isinstance(cfg, dict):
        merged_cfg.update({k: v for k, v in cfg.items() if not str(k).startswith("_")})

    out_p = Path(out_png_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    qimg = render_card_layer(
        merged_cfg,
        str(text or ""),
        int(split_y),
        task_index=int(task_index),
        draw_guides=False,
        canvas_wh=canvas_wh,
    )
    ok = qimg.save(str(out_p), "PNG")
    if not ok or not out_p.is_file():
        raise RuntimeError(f"QPainter 卡片保存失败: {out_p}")
    return _verify_transparent_png(out_p, canvas_wh, engine="qpainter")


# ── 引擎 B：HTML/CSS/SVG 本地无头浏览器渲染透明 PNG ────────────────────────────

def find_chromium_headless_exe() -> str:
    """定位系统自带 Microsoft Edge 或 Google Chrome 可执行文件。"""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    for cmd in ("msedge", "chrome", "chromium", "google-chrome"):
        found = shutil.which(cmd)
        if found:
            return found
    return ""


def _verify_transparent_png(png_path: Path, expected_wh: tuple[int, int], *, engine: str) -> dict[str, Any]:
    with Image.open(png_path) as im:
        w, h = im.size
        rgba = im.convert("RGBA")
        if (w, h) != expected_wh:
            rgba = rgba.resize(expected_wh, Image.Resampling.LANCZOS)
            rgba.save(png_path, "PNG")
            w, h = expected_wh
        corners = [
            rgba.getpixel((0, 0))[3],
            rgba.getpixel((w - 1, 0))[3],
            rgba.getpixel((0, h - 1))[3],
            rgba.getpixel((w - 1, h - 1))[3],
        ]
        # Check non-empty alpha pixels exist
        bbox = rgba.getbbox()
    return {
        "ok": True,
        "engine": engine,
        "path": str(png_path.resolve()),
        "width": w,
        "height": h,
        "transparent_corners": all(a == 0 for a in corners),
        "has_content": bbox is not None,
        "content_bbox": list(bbox) if bbox else None,
    }


def render_html_card_to_png(
    html_content: str,
    out_png_path: str | Path,
    *,
    width: int = 1080,
    height: int = 1920,
    extra_css: str = "",
    font_families: list[str] | None = None,
    timeout_sec: int = 25,
) -> dict[str, Any]:
    """
    将 AI 设计的 HTML/CSS/SVG 标题卡片或电话卡片，通过本机 Edge/Chrome 无头模式
    离线渲染为指定尺寸（默认 1080×1920）RGBA 透明底 PNG。

    - 自动注入透明画布样式与 `assets/duet_fonts/` 本地 `@font-face`；
    - 支持传入完整 HTML 文档或仅 `<body>` 内部片段；
    - 输出后自动使用 Pillow 校验尺寸、RGBA 模式与四角透明通道。
    """
    browser_exe = find_chromium_headless_exe()
    if not browser_exe:
        raise RuntimeError("未检测到系统 Microsoft Edge 或 Google Chrome，无法执行 HTML/SVG 透明卡片渲染。")

    out_p = Path(out_png_path).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    font_css = _build_local_font_face_css(font_families)

    raw_html = str(html_content or "").strip()
    if not raw_html:
        raise ValueError("html_content 不能为空")

    base_css = f"""
{font_css}
html, body {{
  margin: 0 !important;
  padding: 0 !important;
  width: {width}px !important;
  height: {height}px !important;
  background: transparent !important;
  background-color: rgba(0, 0, 0, 0) !important;
  overflow: hidden !important;
  -webkit-font-smoothing: antialiased;
  box-sizing: border-box;
}}
*, *::before, *::after {{ box-sizing: border-box; }}
{extra_css}
"""

    if "<html" in raw_html.lower():
        if "</head>" in raw_html.lower():
            idx = raw_html.lower().index("</head>")
            full_html = raw_html[:idx] + f"<style>{base_css}</style>" + raw_html[idx:]
        else:
            full_html = f"<style>{base_css}</style>\n" + raw_html
    else:
        full_html = (
            "<!DOCTYPE html><html lang='es'><head><meta charset='utf-8'>"
            f"<style>{base_css}</style></head><body>{raw_html}</body></html>"
        )

    tmp_dir = Path(tempfile.mkdtemp(prefix="flowcue_duet_html_"))
    html_file = tmp_dir / "card.html"
    user_data_dir = tmp_dir / "profile"
    html_file.write_text(full_html, encoding="utf-8")

    try:
        cmd = [
            browser_exe,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--hide-scrollbars",
            "--disable-extensions",
            "--allow-file-access-from-files",
            "--default-background-color=00000000",
            "--force-device-scale-factor=1",
            f"--window-size={width},{height}",
            f"--user-data-dir={user_data_dir}",
            f"--screenshot={out_p}",
            html_file.as_uri(),
        ]
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout_sec,
            creationflags=_NO_WINDOW,
        )
        if res.returncode != 0 or not out_p.is_file() or out_p.stat().st_size < 100:
            err_tail = (res.stderr or res.stdout or "")[-500:]
            raise RuntimeError(f"无头浏览器渲染卡片失败 (code={res.returncode}): {err_tail}")

        # Verify RGBA & transparent corners
        meta = _verify_transparent_png(out_p, (width, height), engine="html_chromium")
        if not meta["transparent_corners"]:
            # Some Chromium builds ignore --default-background-color when RGB PNG is saved;
            # fallback check via chroma-key only if needed, otherwise report honestly.
            meta["warning"] = "四角 alpha 非 0，请检查 HTML 是否设置了不透明背景色"
        return meta
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ── 透明棋盘格验收拼图生成器 ──────────────────────────────────────────────────

def build_cards_contact_sheet(
    card_entries: list[dict[str, str]],
    out_sheet_path: str | Path,
    *,
    cell_w: int = 360,
    cell_h: int = 640,
    cols: int = 4,
) -> str:
    """将多张透明 PNG 卡片叠在灰白透明棋盘格上拼成验收图，便于 AI/用户一眼核对排版与透明度。"""
    valid = [e for e in (card_entries or []) if e.get("path") and os.path.isfile(e["path"])]
    if not valid:
        return ""
    cols = max(1, min(cols, len(valid)))
    rows = (len(valid) + cols - 1) // cols
    pad = 16
    hdr_h = 36
    total_w = cols * (cell_w + pad) + pad
    total_h = rows * (cell_h + hdr_h + pad) + pad
    canvas = Image.new("RGB", (total_w, total_h), (24, 28, 36))
    draw = ImageDraw.Draw(canvas)

    # Pre-build checkerboard tile
    checker = Image.new("RGB", (cell_w, cell_h), (218, 222, 228))
    cd = ImageDraw.Draw(checker)
    sq = 20
    for y in range(0, cell_h, sq):
        for x in range(0, cell_w, sq):
            if ((x // sq) + (y // sq)) % 2 == 1:
                cd.rectangle([x, y, x + sq - 1, y + sq - 1], fill=(186, 192, 200))

    for i, entry in enumerate(valid):
        r, c = divmod(i, cols)
        x0 = pad + c * (cell_w + pad)
        y0 = pad + r * (cell_h + hdr_h + pad)
        label = str(entry.get("label") or Path(entry["path"]).name)[:36]
        draw.text((x0 + 4, y0 + 8), f"#{i + 1} {label}", fill=(240, 244, 248))
        tile = checker.copy()
        try:
            with Image.open(entry["path"]) as im:
                rgba = im.convert("RGBA")
                rgba.thumbnail((cell_w, cell_h), Image.Resampling.LANCZOS)
                ox = (cell_w - rgba.width) // 2
                oy = (cell_h - rgba.height) // 2
                tile.paste(rgba, (ox, oy), rgba)
        except Exception:
            pass
        canvas.paste(tile, (x0, y0 + hdr_h))

    out_p = Path(out_sheet_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_p, format="JPEG", quality=88)
    return str(out_p.resolve())
