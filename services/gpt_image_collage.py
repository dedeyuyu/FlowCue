# -*- coding: utf-8 -*-
"""
🎨 GPT 生图参考图处理、URL 下载、自动拼图 (>3 张) 与尺寸提示词拼装服务。
复用并精简自 `D:\\Antigravity\\G生图\\app\\collage.py`，绝不修改用户原始参考图或外部文件。
"""
from __future__ import annotations

import hashlib
import ipaddress
import os
import socket
from pathlib import Path
from typing import Iterable, List, Tuple
from urllib.parse import urlparse

import requests

MAX_DIRECT_ATTACH = 10
MAX_SINGLE_BYTES = 15 * 1024 * 1024  # 15 MB
MAX_URL_DOWNLOAD_BYTES = 30 * 1024 * 1024  # 30 MB


class CorruptReferenceError(Exception):
    """参考图不存在、无法下载或文件已损坏。"""


def guess_image_ext(data: bytes) -> str | None:
    """根据魔数判断图片真实扩展名（.png / .jpg / .webp / .gif）。"""
    if not data:
        return None
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    return None


def ensure_png_if_webp(data: bytes) -> tuple[bytes, str, bool]:
    """
    检查 GPT 返回的图片真实字节是否为 WEBP（RIFF....WEBP）或非标准兼容格式：
    - 若为 WEBP（或魔数无法识别但 Pillow 可解码为 WEBP / 非 PNG·JPEG 格式），直接解码并无损重编码为真 PNG 字节，返回 `(png_bytes, ".png", True)`；
    - 避免生成 `.webp` 或伪 `.png` 导致 RunningHub H3 / 下游视频引擎无法识别；
    - 原生 PNG / JPEG 保持原字节零损透传，返回 `(data, ext, False)`。
    """
    ext = guess_image_ext(data)
    if ext in (".png", ".jpg"):
        return data, ext, False

    need_convert = (ext == ".webp")
    from io import BytesIO
    from PIL import Image, ImageOps

    try:
        with Image.open(BytesIO(data)) as im:
            fmt = str(im.format or "").upper()
            if fmt == "WEBP":
                need_convert = True
            elif not need_convert and fmt in ("PNG", "JPEG"):
                return data, (".png" if fmt == "PNG" else ".jpg"), False
            elif not need_convert:
                # 兜底将 AVIF / BMP / TIFF / GIF 等非 PNG/JPEG 同样转为真 PNG，确保 H3 100% 可识别
                need_convert = True
            if need_convert:
                im = ImageOps.exif_transpose(im)
                if im.mode in ("RGBA", "LA") or ("transparency" in im.info):
                    if im.mode not in ("RGBA", "LA"):
                        im = im.convert("RGBA")
                elif im.mode not in ("RGB", "L"):
                    im = im.convert("RGB")
                out = BytesIO()
                im.save(out, format="PNG")
                png_bytes = out.getvalue()
                if png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
                    raise ValueError("WEBP 转 PNG 输出异常：缺少标准 PNG 文件头")
                return png_bytes, ".png", True
    except Exception:
        if ext == ".webp":
            raise
    return data, (ext or ".png"), False


def _load_font(size: int):
    from PIL import ImageFont

    for f in (
        "C:/Windows/Fonts/msyhbd.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simsun.ttc",
    ):
        try:
            return ImageFont.truetype(f, size)
        except Exception:
            continue
    return ImageFont.load_default()


def verify_reference_images(paths: Iterable[Path]) -> None:
    """校验所有参考图存在且可被 Pillow 正常打开。"""
    from PIL import Image

    for raw_p in paths:
        p = Path(raw_p)
        if not p.is_file():
            raise CorruptReferenceError(f"参考图不存在：{p}")
        try:
            with Image.open(p) as im:
                im.verify()
        except Exception as exc:
            raise CorruptReferenceError(f"参考图损坏或无法读取：{p.name}") from exc


def _trim_outer_white(im, threshold: int = 246, margin: int = 12):
    """若图片四角均为纯白背景，自动裁去四周多余纯白留白并保留安全边距。"""
    from PIL import ImageOps

    w, h = im.size
    if w < 80 or h < 80:
        return im
    corners = [
        im.getpixel((0, 0)),
        im.getpixel((w - 1, 0)),
        im.getpixel((0, h - 1)),
        im.getpixel((w - 1, h - 1)),
    ]
    if not all(c[0] >= threshold and c[1] >= threshold and c[2] >= threshold for c in corners):
        return im

    gray = ImageOps.grayscale(im)
    mask = gray.point(lambda p: 255 if p < threshold else 0)
    bbox = mask.getbbox()
    if not bbox:
        return im

    x0, y0, x1, y1 = bbox
    box_w, box_h = x1 - x0, y1 - y0
    area_ratio = (box_w * box_h) / float(w * h)
    if area_ratio < 0.10 or area_ratio > 0.90 or box_w < 64 or box_h < 64:
        return im

    return im.crop((max(0, x0 - margin), max(0, y0 - margin), min(w, x1 + margin), min(h, y1 + margin)))


def make_collage(items: List[Tuple[int, Path]], out_file: Path) -> Path:
    """将多张参考图横向拼接为 1×N 清晰拼图，顶部黑底粗体白字标注 `图N 文件名`。"""
    from PIL import Image, ImageDraw

    if not items:
        raise ValueError("没有需要拼图的参考图")

    label_h, pad = 56, 4
    loaded = []
    for num, p in items:
        try:
            with Image.open(p) as raw:
                im = raw.convert("RGB")
        except Exception as exc:
            raise CorruptReferenceError(f"参考图损坏或打不开：{Path(p).name}") from exc
        im = _trim_outer_white(im)
        loaded.append((num, Path(p), im))

    target_h = max(im.height for _, _, im in loaded)
    cells = []
    canvas_w = 0
    for num, path, im in loaded:
        if im.height == target_h:
            resized = im
        else:
            aspect = im.width / max(1.0, float(im.height))
            new_w = max(48, int(round(target_h * aspect)))
            resized = im.resize((new_w, target_h), Image.Resampling.LANCZOS)
        cell_w = resized.width + 2 * pad
        cells.append((num, path, resized, cell_w))
        canvas_w += cell_w

    total_h = label_h + target_h + 2 * pad
    canvas = Image.new("RGB", (canvas_w, total_h), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    font = _load_font(34)

    x = 0
    for num, path, resized, cell_w in cells:
        draw.rectangle([x, 0, x + cell_w - 1, label_h - 1], fill=(12, 12, 14))
        label = f"图{num}  {path.stem}"
        while draw.textlength(label, font=font) > cell_w - 2 * pad - 8 and len(label) > 4:
            label = label[:-1]
        draw.text((x + pad + 4, (label_h - 42) // 2), label, fill=(255, 255, 255), font=font)
        canvas.paste(resized, (x + pad, label_h + pad))
        draw.rectangle([x, 0, x + cell_w - 1, total_h - 1], outline=(200, 200, 200), width=2)
        x += cell_w

    out_file.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_file, "JPEG", quality=92)
    return out_file


def compress_if_oversize(src: Path, tmp_dir: Path, max_bytes: int = MAX_SINGLE_BYTES) -> Path:
    """若单张参考图超过 15MB，输出压缩副本至 tmp_dir（绝不修改原图）。"""
    if src.stat().st_size <= max_bytes:
        return src

    from PIL import Image

    tmp_dir.mkdir(parents=True, exist_ok=True)
    dst = tmp_dir / f"{src.stem}_compressed.jpg"
    with Image.open(src) as raw:
        im = raw.convert("RGB")
    max_side = 2400
    for quality in (88, 80, 72, 60):
        work = im.copy()
        work.thumbnail((max_side, max_side))
        work.save(dst, "JPEG", quality=quality)
        if dst.stat().st_size <= max_bytes:
            return dst
        max_side = int(max_side * 0.8)
    return dst


def _validate_public_image_url(raw_url: str) -> None:
    """Blocks loopback, private, and cloud metadata addresses when fetching remote reference images (SSRF guard)."""
    parsed = urlparse(str(raw_url or "").strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise CorruptReferenceError(f"参考图链接格式无效：{raw_url}")
    host = parsed.hostname.strip().lower().strip("[]")
    if host in ("localhost", "0.0.0.0", "::", "127.0.0.1", "metadata.google.internal", "169.254.169.254"):
        raise CorruptReferenceError(f"安全拦截：禁止从本机/内网保留地址下载参考图 ({host})")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise CorruptReferenceError(f"安全拦截：禁止从私有或保留 IP 下载参考图 ({host})")
        return
    except ValueError:
        pass
    try:
        for _fam, _type, _proto, _canon, sockaddr in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(sockaddr[0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
                raise CorruptReferenceError(f"安全拦截：参考图域名解析至内网或保留地址 ({host})")
    except CorruptReferenceError:
        raise
    except OSError:
        pass


def resolve_reference_image_source(entry: str, tmp_dir: Path, idx: int) -> tuple[Path, str]:
    """解析单个参考图条目（支持本地文件路径或 http(s):// 图片链接），返回 (本地文件路径, 展示名)。"""
    raw = str(entry or "").strip()
    if not raw:
        raise CorruptReferenceError("参考图路径为空")

    if raw.lower().startswith(("http://", "https://")):
        _validate_public_image_url(raw)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        parsed = urlparse(raw)
        url_name = Path(parsed.path or "").name or f"ref_{idx}"
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
        try:
            from urllib.parse import urljoin
            with requests.Session() as sess:
                current_url = raw
                resp = None
                for _ in range(6):
                    _validate_public_image_url(current_url)
                    r = sess.get(
                        current_url,
                        stream=True,
                        timeout=(10, 25),
                        headers={"User-Agent": "Mozilla/5.0"},
                        allow_redirects=False,
                    )
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = (r.headers.get("Location") or "").strip()
                        r.close()
                        if not loc:
                            raise CorruptReferenceError(f"参考图重定向响应缺少 Location：{raw}")
                        current_url = urljoin(current_url, loc)
                        continue
                    resp = r
                    break
                if resp is None:
                    raise CorruptReferenceError(f"参考图重定向次数过多：{raw}")
                with resp:
                    resp.raise_for_status()
                    chunks = []
                    total = 0
                    for ch in resp.iter_content(chunk_size=65536):
                        if not ch:
                            continue
                        total += len(ch)
                        if total > MAX_URL_DOWNLOAD_BYTES:
                            raise CorruptReferenceError(f"参考图链接体积超过 30MB 限制：{raw}")
                        chunks.append(ch)
                    data = b"".join(chunks)
        except CorruptReferenceError:
            raise
        except Exception as exc:
            raise CorruptReferenceError(f"下载参考图失败 ({url_name}): {exc}") from exc

        ext = guess_image_ext(data)
        if not ext:
            from io import BytesIO
            from PIL import Image

            try:
                with Image.open(BytesIO(data)) as im:
                    fmt = (im.format or "PNG").lower()
                    ext = ".jpg" if fmt == "jpeg" else f".{fmt}"
            except Exception as exc:
                raise CorruptReferenceError(f"链接内容不是有效图片：{raw}") from exc

        out_path = tmp_dir / f"url_ref_{idx}_{digest}{ext}"
        out_path.write_bytes(data)
        verify_reference_images([out_path])
        return out_path, url_name

    p = Path(raw)
    verify_reference_images([p])
    return p, p.name


def prepare_gpt_upload_files(
    image_entries: Iterable[str],
    tmp_dir: Path,
    task_id: str,
    *,
    auto_collage_over_3: bool = True,
) -> tuple[List[Path], bool, List[Tuple[int, str]]]:
    """
    准备发送给 ChatGPT 的本地图片列表：
    - 支持 0 张、1~N 张本地图片或 URL 图片；
    - 当开启 `auto_collage_over_3` 且图片数量 > 3（或总数超过 10 张）时，自动横向拼接为一张 `图1 / 图2 ...` 拼图。
    返回：(实际待上传本地路径列表, 是否已拼图, [(图编号, 原文件名/链接名), ...])
    """
    clean_entries = [str(x).strip() for x in (image_entries or []) if str(x or "").strip()]
    if not clean_entries:
        return [], False, []

    tmp_path = Path(tmp_dir)
    resolved: List[Tuple[int, Path, str]] = []
    for idx, entry in enumerate(clean_entries, start=1):
        local_p, disp_name = resolve_reference_image_source(entry, tmp_path, idx)
        resolved.append((idx, local_p, disp_name))

    legend = [(num, disp) for num, _p, disp in resolved]
    use_collage = (bool(auto_collage_over_3) and len(resolved) > 3) or (len(resolved) > MAX_DIRECT_ATTACH)
    if use_collage:
        safe_id = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in str(task_id or "task"))[:48]
        collage_file = make_collage(
            [(num, p) for num, p, _disp in resolved],
            tmp_path / f"{safe_id}_gpt_collage.jpg",
        )
        return [collage_file], True, legend

    files = [compress_if_oversize(p, tmp_path) for _num, p, _disp in resolved]
    return files, False, legend


def build_gpt_final_prompt(
    prompt: str,
    size: str = "",
    *,
    ref_legend: List[Tuple[int, str]] | None = None,
    used_collage: bool = False,
) -> str:
    """组装最终发给 ChatGPT 的提示词：保留原提示词，按需附加拼图编号说明与尺寸比例要求。"""
    parts: List[str] = []
    if used_collage and ref_legend:
        lines = ["【参考图对应关系】"]
        for num, name in ref_legend:
            stem = os.path.splitext(str(name))[0] or str(name)
            lines.append(f"图{num} = {stem}（见拼图上方编号标识）")
        lines.append("（以上参考图已从左到右合并为一张参考图，请严格按图编号对应的角色/场景/样式生成。）")
        parts.append("\n".join(lines))

    base_prompt = str(prompt or "").strip()
    if base_prompt:
        parts.append(base_prompt)

    clean_size = str(size or "").strip()
    if clean_size and clean_size.lower() not in ("默认", "default", "不指定", "auto", "-", "无"):
        parts.append(f"【画面比例要求】请严格按照 {clean_size} 比例生成图片。")

    return "\n\n".join(parts)
