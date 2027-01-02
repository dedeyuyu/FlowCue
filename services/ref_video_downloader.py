# -*- coding: utf-8 -*-
"""
Reference video pre-download and FFmpeg normalization service for FlowCue v1.8.0.
Supports:
  - Local video files
  - Google Drive file links (via direct download + gdown fallback)
  - Facebook / Instagram / TikTok / YouTube / social links (via yt-dlp + FlowCue built-in FFmpeg)
  - Direct .mp4 / .mov / .m3u8 media URLs (via FlowCue built-in FFmpeg / requests)

Outputs a verified H.264/AAC MP4 at <target_dir>/ref_video.mp4 so downstream
StoryFlow-1 shot extraction (OpenCV / PySceneDetect / FFmpeg) is 100% reliable.
"""
from __future__ import annotations

import ipaddress
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urljoin, urlparse

from services.ffmpeg_helper import FFmpegHelper

_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_DIRECT_VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".flv", ".m3u8", ".ts")
_LOCAL_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".flv", ".ts", ".wmv"}
_SOCIAL_HOST_KEYWORDS = (
    "facebook.com",
    "fb.watch",
    "fb.com",
    "instagram.com",
    "instagr.am",
    "tiktok.com",
    "vm.tiktok.com",
    "vt.tiktok.com",
    "youtube.com",
    "youtu.be",
    "douyin.com",
    "iesdouyin.com",
    "x.com",
    "twitter.com",
    "vimeo.com",
    "bilibili.com",
)


class DownloadCancelledError(RuntimeError):
    """Raised when a user cancels an active reference video download."""


def classify_ref_url(ref_url: str) -> str:
    """Classifies a reference video path/URL into local / gdrive / direct_media / social / generic_web / empty."""
    raw = str(ref_url or "").strip().strip('"').strip("'")
    if not raw:
        return "empty"

    # Windows drive path or UNC or existing local file
    if re.match(r"^[A-Za-z]:[\\/]", raw) or raw.startswith("\\\\") or raw.startswith("/"):
        return "local"
    if not raw.lower().startswith(("http://", "https://")):
        if os.path.exists(raw):
            return "local"
        return "empty"

    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    path_lower = (parsed.path or "").lower()

    if (
        host in {"drive.google.com", "docs.google.com", "drive.usercontent.google.com"}
        or host.endswith(".drive.google.com")
        or host.endswith(".docs.google.com")
    ):
        return "gdrive"

    for kw in _SOCIAL_HOST_KEYWORDS:
        if host == kw or host.endswith("." + kw):
            return "social"

    if any(path_lower.endswith(ext) for ext in _DIRECT_VIDEO_EXTS):
        return "direct_media"

    return "generic_web"


def extract_gdrive_file_id(url: str) -> str:
    """Extracts Google Drive file ID from common Google URL variants only."""
    text = str(url or "").strip()
    if not text:
        return ""
    host = ""
    try:
        from urllib.parse import urlsplit
        host = (urlsplit(text).hostname or "").lower()
    except Exception:
        host = ""
    if host and not (
        host.endswith("google.com")
        or host.endswith("googleusercontent.com")
        or host.endswith("googleapis.com")
    ):
        return ""
    for pat in (
        r"/file/d/([a-zA-Z0-9_-]+)",
        r"/d/([a-zA-Z0-9_-]+)",
        r"[?&]id=([a-zA-Z0-9_-]+)",
    ):
        m = re.search(pat, text)
        if m:
            return m.group(1)
    return ""


def _is_html_file(path: Path) -> bool:
    """Detects accidentally downloaded HTML login/error pages instead of binary video."""
    try:
        with open(path, "rb") as f:
            head = f.read(512).lstrip().lower()
        return head.startswith((b"<!doctype html", b"<html", b"<head", b"<?xml"))
    except Exception:
        return False


def _probe_video_health(video_path: Path) -> dict:
    """Checks media info via FFprobe AND verifies OpenCV can decode at least 1 frame."""
    result = {
        "valid": False,
        "opencv_ok": False,
        "duration": 0.0,
        "width": 0,
        "height": 0,
        "fps": 0.0,
        "has_audio": False,
        "size_bytes": 0,
    }
    if not video_path.is_file():
        return result
    try:
        size = video_path.stat().st_size
        result["size_bytes"] = size
        if size < 4096 or _is_html_file(video_path):
            return result
    except Exception:
        return result

    info = FFmpegHelper.get_media_info(video_path)
    dur = float(info.get("duration") or 0.0)
    w = int(info.get("width") or 0)
    h = int(info.get("height") or 0)
    result["duration"] = round(dur, 3)
    result["width"] = w
    result["height"] = h
    result["fps"] = float(info.get("fps") or 0.0)
    result["has_audio"] = bool(info.get("has_audio", False))

    opencv_ok = False
    try:
        import cv2
        cap = cv2.VideoCapture(str(video_path))
        if cap.isOpened():
            ok, frame = cap.read()
            if ok and frame is not None and getattr(frame, "size", 0) > 0:
                opencv_ok = True
        cap.release()
    except Exception:
        # If OpenCV is unavailable in a minimal test environment, trust ffprobe duration
        opencv_ok = dur > 0.2

    result["opencv_ok"] = opencv_ok
    result["valid"] = (dur > 0.2) and (w > 0) and (h > 0) and opencv_ok
    return result


def _transcode_to_standard_mp4(src_path: Path, dst_mp4: Path, *, progress_cb=None) -> tuple[bool, str]:
    """Transcodes or remuxes any video into a clean H.264 + AAC +faststart MP4 via FlowCue FFmpeg."""
    ffmpeg_bin = FFmpegHelper.get_ffmpeg_path()
    dst_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = dst_mp4.parent / f".norm_{uuid.uuid4().hex[:8]}.mp4"

    if progress_cb:
        progress_cb("🎬 正在使用 FlowCue 内置 FFmpeg 规范化封装 MP4...")

    cmd = [
        ffmpeg_bin,
        "-y",
        "-i", str(src_path),
        "-map", "0:v:0",
        "-map", "0:a:0?",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "21",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        str(tmp_out),
    ]
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=600,
            creationflags=_SUBPROCESS_FLAGS,
        )
        if res.returncode != 0 or not tmp_out.is_file() or tmp_out.stat().st_size < 4096:
            err_tail = (res.stderr or b"").decode("utf-8", errors="replace")[-400:]
            try:
                if tmp_out.exists():
                    tmp_out.unlink()
            except Exception:
                pass
            return False, f"FFmpeg 规范化转码失败: {err_tail.strip()}"

        os.replace(tmp_out, dst_mp4)
        return True, ""
    except Exception as e:
        try:
            if tmp_out.exists():
                tmp_out.unlink()
        except Exception:
            pass
        return False, f"FFmpeg 转码异常: {e}"


def verify_and_normalize_video(src_path: Path, target_mp4: Path, *, progress_cb=None) -> dict:
    """Ensures src_path becomes a valid, OpenCV-readable MP4 at target_mp4."""
    health = _probe_video_health(src_path)
    normalized = False

    if health["valid"] and src_path.suffix.lower() == ".mp4":
        if src_path.resolve() != target_mp4.resolve():
            target_mp4.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_path, target_mp4)
        final_health = _probe_video_health(target_mp4)
        return {
            "ok": final_health["valid"],
            "normalized": False,
            **final_health,
            "error": "" if final_health["valid"] else "复制后的 MP4 校验未通过",
        }

    # Not .mp4 or failed OpenCV check (e.g., AV1, WebM, broken moov) -> normalize with FFmpeg
    ok, err = _transcode_to_standard_mp4(src_path, target_mp4, progress_cb=progress_cb)
    if not ok:
        return {
            "ok": False,
            "normalized": False,
            "duration": 0.0,
            "width": 0,
            "height": 0,
            "fps": 0.0,
            "has_audio": False,
            "size_bytes": 0,
            "error": err,
        }

    normalized = True
    final_health = _probe_video_health(target_mp4)
    return {
        "ok": final_health["valid"],
        "normalized": normalized,
        **final_health,
        "error": "" if final_health["valid"] else "FFmpeg 规范化后视频仍无法读取",
    }


def _parse_gdrive_confirm_form(html_text: str, base_url: str) -> tuple[str, dict] | None:
    """Parses Google Drive's virus-scan warning `<form id="download-form">` (drive.usercontent.google.com)
    and extracts the target action URL + all hidden inputs (id, export, confirm, uuid, at, etc.)."""
    if not html_text:
        return None
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html_text, "html.parser")
        form = soup.find("form", id="download-form")
        if form is None:
            for cand in soup.find_all("form"):
                act = str(cand.get("action") or "")
                if "usercontent.google.com" in act or "/download" in act or "/uc" in act:
                    form = cand
                    break
        if form is not None:
            action = urljoin(base_url, str(form.get("action") or base_url))
            params: dict[str, str] = {}
            for inp in form.find_all("input"):
                itype = str(inp.get("type") or "").strip().lower()
                if itype in ("submit", "button", "image", "reset"):
                    continue
                name = str(inp.get("name") or "").strip()
                if name:
                    params[name] = str(inp.get("value") or "")
            if params or action != base_url:
                return action, params
    except Exception:
        pass

    # Regex fallback if BeautifulSoup parsing fails
    m_form = re.search(
        r'<form[^>]+id=["\']download-form["\'][^>]*action=["\']([^"\']+)["\'][^>]*>(.*?)</form>',
        html_text,
        re.IGNORECASE | re.DOTALL,
    )
    if not m_form:
        m_form = re.search(
            r'<form[^>]+action=["\']([^"\']+)["\'][^>]*id=["\']download-form["\'][^>]*>(.*?)</form>',
            html_text,
            re.IGNORECASE | re.DOTALL,
        )
    if m_form:
        action = urljoin(base_url, m_form.group(1))
        body = m_form.group(2)
        params = {}
        for inp_tag in re.findall(r"<input\b[^>]+>", body, re.IGNORECASE):
            if re.search(r'type=["\'](?:submit|button)["\']', inp_tag, re.IGNORECASE):
                continue
            m_name = re.search(r'name=["\']([^"\']+)["\']', inp_tag, re.IGNORECASE)
            m_val = re.search(r'value=["\']([^"\']*)["\']', inp_tag, re.IGNORECASE)
            if m_name:
                params[m_name.group(1)] = m_val.group(1) if m_val else ""
        if params or action:
            return action, params

    m_conf = re.search(r"confirm=([a-zA-Z0-9_-]+)", html_text)
    if m_conf:
        params = {"confirm": m_conf.group(1)}
        m_uuid = re.search(r"uuid=([a-zA-Z0-9_-]+)", html_text)
        if m_uuid:
            params["uuid"] = m_uuid.group(1)
        return base_url, params
    return None


def _detect_gdrive_html_error(html_text: str, final_url: str = "") -> str:
    """Classifies common Google Drive HTML error pages into clear Chinese hints."""
    low = (html_text or "").lower()
    url_low = (final_url or "").lower()
    if "accounts.google.com" in url_low or "servicelogin" in url_low or "sign in to continue" in low:
        return "Google Drive 链接需要登录权限，请确认已开启「知道链接的任何人均可查看」。"
    if any(k in low for k in ("you need access", "request access", "需要访问权限", "需要存取權")):
        return "Google Drive 文件无访问权限，请先将该文件设为「知道链接的任何人均可查看」。"
    if any(k in low for k in ("too many users have viewed or downloaded", "quota exceeded", "超出配额", "超過配額")):
        return "Google Drive 文件已触发当日下载配额限制，请稍后重试或转存到自己的云盘后再分享链接。"
    if "sorry, the file you have requested does not exist" in low or "page not found" in low:
        return "Google Drive 文件不存在或已被删除，请核对链接。"
    return ""


def _safe_gdown_download(**kwargs):
    """Version-safe wrapper around gdown.download (compatible with gdown 4.x / 5.x / 6.x).
    Filters removed kwargs (such as `fuzzy` removed in gdown 6.x) and guards sys.stderr=None
    in PyInstaller windowed (`runw.exe`) builds."""
    import gdown
    import inspect
    import io

    sig = inspect.signature(gdown.download)
    params = sig.parameters
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    filtered = kwargs if has_var_kw else {k: v for k, v in kwargs.items() if k in params}

    orig_stderr = sys.stderr
    orig_stdout = sys.stdout
    try:
        if sys.stderr is None:
            sys.stderr = io.StringIO()
        if sys.stdout is None:
            sys.stdout = io.StringIO()
        return gdown.download(**filtered)
    finally:
        sys.stderr = orig_stderr
        sys.stdout = orig_stdout


def _extract_ext_from_cd(content_disposition: str, default_ext: str = ".mp4") -> str:
    """Extracts a safe video file extension from HTTP Content-Disposition header."""
    cd = str(content_disposition or "")
    if not cd:
        return default_ext
    m = re.search(r"filename\*=UTF-8''([^;\s]+)", cd, re.IGNORECASE)
    if not m:
        m = re.search(r'filename="([^"]+)"', cd, re.IGNORECASE)
    if not m:
        m = re.search(r"filename=([^;\s]+)", cd, re.IGNORECASE)
    if m:
        from urllib.parse import unquote
        ext = Path(unquote(m.group(1)).strip().strip('"')).suffix.lower()
        if ext in _LOCAL_VIDEO_EXTS:
            return ext
    return default_ext


def _download_gdrive(
    url: str,
    tmp_dir: Path,
    *,
    proxy: str = "",
    cookies_file: str = "",
    progress_cb=None,
    is_cancelled_cb=None,
) -> tuple[Path | None, str]:
    """Downloads a Google Drive file into tmp_dir using:
    1) Direct HTTP streaming (with full drive.usercontent.google.com `<form id="download-form">` virus-scan bypass),
    2) Version-safe gdown fallback (compatible with gdown 4.x / 5.x / 6.x),
    3) yt-dlp fallback (supports authenticated cookies.txt & preview stream fallback)."""
    if is_cancelled_cb and is_cancelled_cb():
        raise DownloadCancelledError("下载已取消")

    file_id = extract_gdrive_file_id(url)
    direct_html_hint = ""
    direct_err = ""

    from services.downloader import (
        create_sanitized_gdown_cookies_temp,
        extract_gdrive_authuser,
        extract_gdrive_resource_key,
        get_default_gdrive_cookies_file,
        load_gdrive_cookies_into_session,
        summarize_gdrive_cookies_file,
    )

    eff_cookies_file = str(cookies_file or "").strip()
    if not eff_cookies_file or not summarize_gdrive_cookies_file(eff_cookies_file).get("google_count"):
        default_gd_ck = get_default_gdrive_cookies_file()
        if default_gd_ck and os.path.isfile(default_gd_ck):
            eff_cookies_file = default_gd_ck

    rk = extract_gdrive_resource_key(url)
    au = extract_gdrive_authuser(url)
    sanitized_gdown_ck = None

    # Attempt 1: direct requests stream for public or cookie-authenticated file ID (handles modern drive.usercontent confirm form!)
    if file_id:
        if progress_cb:
            progress_cb("📥 正在从 Google Drive 拉取参考视频...")
        try:
            import time as _time
            import requests

            with requests.Session() as session:
                if proxy:
                    session.proxies = {"http": proxy, "https": proxy}
                session.headers.update({
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                })
                ck_info = load_gdrive_cookies_into_session(session, eff_cookies_file)
                has_gd_ck = bool(ck_info.get("google_count", 0) > 0)
                base_params = {"id": file_id, "export": "download"}
                if rk:
                    base_params["resourcekey"] = rk
                if au is not None:
                    base_params["authuser"] = au
                dl_url = "https://drive.google.com/uc" if has_gd_ck else "https://drive.usercontent.google.com/download"
                resp = session.get(
                    dl_url,
                    params=base_params,
                    stream=True,
                    timeout=(20, 180),
                )
                ct = (resp.headers.get("Content-Type") or "").lower()
                if resp.status_code == 200 and "text/html" in ct:
                    html_body = resp.text[:65536]
                    resp.close()
                    parsed_form = _parse_gdrive_confirm_form(html_body, resp.url or dl_url)
                    if parsed_form:
                        form_action, form_params = parsed_form
                        if "id" not in form_params:
                            form_params["id"] = file_id
                        if "export" not in form_params:
                            form_params["export"] = "download"
                        if "confirm" not in form_params:
                            form_params["confirm"] = "t"
                        if progress_cb:
                            progress_cb("📥 检测到 Google Drive 大文件确认页，正在自动确认并开始直连下载...")
                        resp = session.get(form_action, params=form_params, stream=True, timeout=(20, 180))
                        ct = (resp.headers.get("Content-Type") or "").lower()
                    else:
                        # Secondary direct attempt with explicit confirm=t on drive.usercontent
                        direct_html_hint = _detect_gdrive_html_error(html_body, resp.url or "")
                        if not direct_html_hint:
                            resp = session.get(
                                dl_url,
                                params={"id": file_id, "export": "download", "confirm": "t"},
                                stream=True,
                                timeout=(20, 180),
                            )
                            ct = (resp.headers.get("Content-Type") or "").lower()

                if resp.status_code == 200 and "text/html" not in ct:
                    ext = _extract_ext_from_cd(resp.headers.get("Content-Disposition", ""), default_ext=".mp4")
                    out_file = tmp_dir / f"gdrive_raw{ext}"
                    total = int(resp.headers.get("Content-Length") or 0)
                    written = 0
                    last_report_pct = -1
                    last_report_ts = _time.monotonic()
                    with open(out_file, "wb") as f:
                        for chunk in resp.iter_content(262144):
                            if is_cancelled_cb and is_cancelled_cb():
                                resp.close()
                                raise DownloadCancelledError("下载已取消")
                            if chunk:
                                f.write(chunk)
                                written += len(chunk)
                                if progress_cb:
                                    now = _time.monotonic()
                                    if total > 0:
                                        pct = min(99, int(written * 100 / total))
                                        if pct >= last_report_pct + 5 or (now - last_report_ts) >= 3.0:
                                            last_report_pct = pct
                                            last_report_ts = now
                                            progress_cb(
                                                f"📥 Google Drive 下载中... {pct}% "
                                                f"({written / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB)"
                                            )
                                    elif (now - last_report_ts) >= 3.0:
                                        last_report_ts = now
                                        progress_cb(f"📥 Google Drive 下载中... {written / (1024 * 1024):.1f} MB")
                    resp.close()
                    if out_file.is_file() and out_file.stat().st_size > 4096 and not _is_html_file(out_file):
                        if progress_cb:
                            progress_cb(f"✅ Google Drive 直连下载完成 ({out_file.stat().st_size / (1024 * 1024):.1f} MB)")
                        return out_file, ""
                    direct_err = "直连返回内容非有效视频文件"
                else:
                    if "text/html" in ct:
                        direct_html_hint = direct_html_hint or _detect_gdrive_html_error(resp.text[:32768], resp.url or "")
                    else:
                        direct_err = f"HTTP {resp.status_code}"
                    resp.close()
        except DownloadCancelledError:
            raise
        except Exception as e:
            direct_err = str(e)

    # Attempt 2: version-safe gdown fallback (compatible with gdown 4.x / 5.x / 6.x)
    if progress_cb:
        progress_cb("📥 正在使用 gdown 通道下载 Google Drive 视频...")
    gdown_err = ""
    try:
        import threading
        import time as _time

        gdown_out = str(tmp_dir / "gdrive_gdown.mp4")
        cancel_ev = threading.Event()
        last_g_ts = [_time.monotonic()]
        last_g_pct = [-1]

        def _gdown_progress(downloaded: int, total: int | None):
            if is_cancelled_cb and is_cancelled_cb():
                cancel_ev.set()
                return
            if not progress_cb:
                return
            now = _time.monotonic()
            if total and total > 0:
                pct = min(99, int(downloaded * 100 / total))
                if pct >= last_g_pct[0] + 5 or (now - last_g_ts[0]) >= 3.0:
                    last_g_pct[0] = pct
                    last_g_ts[0] = now
                    progress_cb(
                        f"📥 gdown 下载中... {pct}% "
                        f"({downloaded / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB)"
                    )
            elif (now - last_g_ts[0]) >= 3.0:
                last_g_ts[0] = now
                progress_cb(f"📥 gdown 下载中... {downloaded / (1024 * 1024):.1f} MB")

        sanitized_gdown_ck = create_sanitized_gdown_cookies_temp(eff_cookies_file) if eff_cookies_file else None
        res = _safe_gdown_download(
            url=url if not file_id else None,
            id=file_id or None,
            output=gdown_out,
            quiet=True,
            fuzzy=True,  # auto-dropped on gdown 6.x
            proxy=proxy or None,
            use_cookies=bool(sanitized_gdown_ck),
            cookies_file=(str(sanitized_gdown_ck) if sanitized_gdown_ck else None),
            progress=_gdown_progress,
            retries=2,
            cancel=cancel_ev,
        )
        if cancel_ev.is_set() or (is_cancelled_cb and is_cancelled_cb()):
            raise DownloadCancelledError("下载已取消")
        if res and os.path.isfile(str(res)):
            p = Path(str(res))
            if p.stat().st_size > 4096 and not _is_html_file(p):
                return p, ""
            gdown_err = "gdown 返回的是网页而非视频文件"
        else:
            gdown_err = "gdown 未返回有效文件"
    except DownloadCancelledError:
        raise
    except Exception as e:
        gdown_err = str(e)
    finally:
        if sanitized_gdown_ck is not None:
            try:
                sanitized_gdown_ck.unlink(missing_ok=True)
            except OSError:
                pass

    # Attempt 3: yt-dlp fallback (handles Google Drive preview streams / authenticated cookies.txt)
    if progress_cb:
        progress_cb("📥 正在尝试备用 yt-dlp 通道拉取 Google Drive 视频...")
    yt_path, yt_err = _download_with_ytdlp(
        url,
        tmp_dir,
        cookies_file=eff_cookies_file or cookies_file,
        proxy=proxy,
        progress_cb=progress_cb,
        is_cancelled_cb=is_cancelled_cb,
    )
    if yt_path and yt_path.is_file() and yt_path.stat().st_size > 4096 and not _is_html_file(yt_path):
        return yt_path, ""

    if direct_html_hint:
        return None, direct_html_hint
    detail = " | ".join(x for x in (direct_err, gdown_err, yt_err) if x)
    return None, (
        "Google Drive 下载失败，请确认链接有效且已开启「知道链接的任何人均可查看」权限"
        + (f"。\n详细原因: {detail[:320]}" if detail else "。")
    )


MAX_DIRECT_REF_VIDEO_BYTES = 1024 * 1024 * 1024  # 1 GB safety ceiling


def _validate_public_video_url(raw_url: str) -> tuple[bool, str]:
    """Blocks non-HTTP(S), CLI flag-like strings, loopback, private LAN, and metadata addresses (SSRF guard)."""
    s = str(raw_url or "").strip()
    if not s or s.startswith("-") or any(ch in s for ch in ("\x00", "\r", "\n")):
        return False, "参考视频链接格式非法"
    parsed = urlparse(s)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return False, f"仅允许 http/https 参考视频链接: {s[:80]}"
    host = parsed.hostname.strip().lower().strip("[]")
    if host in ("localhost", "0.0.0.0", "::", "127.0.0.1", "metadata.google.internal", "169.254.169.254"):
        return False, f"安全拦截：禁止访问本机或云元数据地址 ({host})"
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return False, f"安全拦截：禁止访问私有或保留 IP ({host})"
        return True, ""
    except ValueError:
        pass
    try:
        for _fam, _type, _proto, _canon, sockaddr in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(sockaddr[0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
                return False, f"安全拦截：参考视频域名解析至内网或保留地址 ({host})"
    except OSError:
        pass
    return True, ""


def _download_direct_media(url: str, tmp_dir: Path, *, proxy: str = "", progress_cb=None, is_cancelled_cb=None) -> tuple[Path | None, str]:
    """Downloads a direct .mp4/.m3u8 media URL via FFmpeg or requests."""
    if is_cancelled_cb and is_cancelled_cb():
        raise DownloadCancelledError("下载已取消")

    ok_url, url_err = _validate_public_video_url(url)
    if not ok_url:
        return None, url_err

    out_mp4 = tmp_dir / "direct_media.mp4"
    lower = url.lower()

    if ".m3u8" in lower:
        if progress_cb:
            progress_cb("📥 正在使用内置 FFmpeg 拉取流媒体参考视频...")
        ffmpeg_bin = FFmpegHelper.get_ffmpeg_path()
        # 严格限制协议白名单（显式排除 file/concat/data/pipe 等本地读盘协议），防止恶意 m3u8 播放列表读取本机文件
        cmd = [
            ffmpeg_bin,
            "-y",
            "-protocol_whitelist", "https,http,tcp,tls,crypto",
            "-i", url,
            "-c", "copy",
            "-movflags", "+faststart",
            str(out_mp4),
        ]
        env = os.environ.copy()
        if proxy:
            env["http_proxy"] = proxy
            env["https_proxy"] = proxy
        res = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300,
            env=env, creationflags=_SUBPROCESS_FLAGS,
        )
        if res.returncode == 0 and out_mp4.is_file() and out_mp4.stat().st_size > 4096:
            return out_mp4, ""
        return None, f"FFmpeg 拉流失败: {(res.stderr or b'').decode('utf-8', errors='replace')[-300:]}"

    # Regular direct video file via requests (with hop-by-hop redirect SSRF validation)
    if progress_cb:
        progress_cb("📥 正在下载直链参考视频...")
    try:
        import requests
        with requests.Session() as session:
            if proxy:
                session.proxies = {"http": proxy, "https": proxy}
            session.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            current_url = url
            resp = None
            for _ in range(6):
                ok_hop, hop_err = _validate_public_video_url(current_url)
                if not ok_hop:
                    return None, hop_err
                r_hop = session.get(current_url, stream=True, timeout=(15, 120), allow_redirects=False)
                if r_hop.status_code in (301, 302, 303, 307, 308):
                    loc = (r_hop.headers.get("Location") or "").strip()
                    r_hop.close()
                    if not loc:
                        return None, "直链下载重定向缺少 Location 响应头"
                    current_url = urljoin(current_url, loc)
                    continue
                resp = r_hop
                break
            if resp is None:
                return None, "直链下载重定向次数过多"
            with resp:
                if resp.status_code != 200:
                    return None, f"直链下载失败: HTTP {resp.status_code}"
                total = int(resp.headers.get("Content-Length") or 0)
                if total > MAX_DIRECT_REF_VIDEO_BYTES:
                    return None, "参考视频体积超过 1GB 安全限制"
                written = 0
                with open(out_mp4, "wb") as f:
                    for chunk in resp.iter_content(65536):
                        if is_cancelled_cb and is_cancelled_cb():
                            raise DownloadCancelledError("下载已取消")
                        if chunk:
                            written += len(chunk)
                            if written > MAX_DIRECT_REF_VIDEO_BYTES:
                                return None, "参考视频体积超过 1GB 安全限制"
                            f.write(chunk)
                            if progress_cb and total > 0 and written % (1024 * 1024) < 65536:
                                pct = min(99, int(written * 100 / total))
                                progress_cb(f"📥 下载中... {pct}%")
        if out_mp4.is_file() and out_mp4.stat().st_size > 4096 and not _is_html_file(out_mp4):
            return out_mp4, ""
        return None, "直链下载返回内容无效（可能是防盗链或 HTML 页面）"
    except DownloadCancelledError:
        raise
    except Exception as e:
        return None, f"直链下载异常: {e}"


def _download_with_ytdlp(
    url: str,
    tmp_dir: Path,
    *,
    cookies_file: str = "",
    proxy: str = "",
    progress_cb=None,
    is_cancelled_cb=None,
) -> tuple[Path | None, str]:
    """Downloads Facebook / Instagram / TikTok / YouTube video via yt-dlp + FlowCue built-in FFmpeg."""
    ok_url, url_err = _validate_public_video_url(url)
    if not ok_url:
        return None, url_err
    try:
        import yt_dlp
    except ImportError:
        return None, "当前环境缺少 yt-dlp 依赖，无法解析 Facebook/Instagram/TikTok 链接，请执行 pip install yt-dlp。"

    if progress_cb:
        progress_cb("📥 正在通过 yt-dlp + 内置 FFmpeg 解析社媒参考视频...")

    ffmpeg_path = FFmpegHelper.get_ffmpeg_path()
    ffmpeg_loc = None
    if ffmpeg_path and os.path.isfile(ffmpeg_path):
        ffmpeg_loc = str(Path(ffmpeg_path).parent)

    last_pct = {"val": -1}

    def _hook(d: dict):
        if is_cancelled_cb and is_cancelled_cb():
            raise DownloadCancelledError("下载已取消")
        status = d.get("status")
        if status == "downloading" and progress_cb:
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            if total > 0:
                pct = min(99, int(done * 100 / total))
                if pct - last_pct["val"] >= 5:
                    last_pct["val"] = pct
                    progress_cb(f"📥 正在下载参考视频... {pct}%")
        elif status == "finished" and progress_cb:
            progress_cb("🎬 视频流下载完成，正在通过 FFmpeg 合流封装...")

    ydl_opts = {
        "outtmpl": str(tmp_dir / "social_ref.%(ext)s"),
        "format": "bv*[vcodec^=avc1]+ba[ext=m4a]/bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/best",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 30,
        "retries": 3,
        "progress_hooks": [_hook],
    }
    if ffmpeg_loc:
        ydl_opts["ffmpeg_location"] = ffmpeg_loc
    if cookies_file and os.path.isfile(cookies_file):
        ydl_opts["cookiefile"] = cookies_file
    if proxy:
        ydl_opts["proxy"] = proxy

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if not info:
                return None, "yt-dlp 未能解析到有效视频信息。"
    except DownloadCancelledError:
        raise
    except Exception as e:
        msg = str(e)
        low = msg.lower()
        if any(k in low for k in ("login", "cookie", "sign in", "private", "registered users", "rate-limit")):
            return None, (
                f"社媒视频需要登录权限或受访问限制，请先在「🤖 AI引擎」设置中配置 cookies.txt 后重试。\n"
                f"原始错误: {msg[:260]}"
            )
        return None, f"yt-dlp 下载失败: {msg[:320]}"

    # Find largest downloaded media file in tmp_dir
    media_files = [
        p for p in tmp_dir.iterdir()
        if p.is_file() and not p.name.endswith((".part", ".ytdl", ".json", ".txt", ".jpg", ".webp"))
    ]
    if not media_files:
        return None, "yt-dlp 执行完成但未产出任何视频文件。"
    media_files.sort(key=lambda p: p.stat().st_size, reverse=True)
    return media_files[0], ""


def download_reference_video(
    ref_url: str,
    target_dir: str | Path,
    *,
    output_filename: str = "ref_video.mp4",
    cookies_file: str = "",
    proxy: str = "",
    force: bool = False,
    progress_cb=None,
    is_cancelled_cb=None,
) -> dict:
    """Downloads (or copies) and FFmpeg-normalizes a reference video into target_dir/ref_video.mp4.

    Returns:
        dict with keys: ok, video_path, source_type, reused, normalized,
                        duration, width, height, fps, has_audio, size_bytes, error
    """
    target_dir_path = Path(target_dir)
    target_dir_path.mkdir(parents=True, exist_ok=True)
    target_mp4 = target_dir_path / output_filename
    source_type = classify_ref_url(ref_url)

    def _err(msg: str) -> dict:
        return {
            "ok": False,
            "video_path": "",
            "source_type": source_type,
            "reused": False,
            "normalized": False,
            "duration": 0.0,
            "width": 0,
            "height": 0,
            "fps": 0.0,
            "has_audio": False,
            "size_bytes": 0,
            "error": msg,
        }

    # Reuse already-verified local ref_video.mp4 unless force=True
    if not force and target_mp4.is_file():
        existing = _probe_video_health(target_mp4)
        if existing["valid"]:
            if progress_cb:
                progress_cb(f"✅ 已复用本地参考视频: {target_mp4.name} ({existing['duration']:.1f}s)")
            return {
                "ok": True,
                "video_path": str(target_mp4),
                "source_type": source_type or "local",
                "reused": True,
                "normalized": False,
                **existing,
                "error": "",
            }

    if source_type == "empty":
        return _err("参考视频链接为空或格式无效。")

    raw_clean = str(ref_url or "").strip().strip('"').strip("'")
    tmp_dir = Path(tempfile.mkdtemp(prefix="flowcue_refdl_"))
    try:
        downloaded: Path | None = None
        dl_err = ""

        if source_type == "local":
            src_local = Path(raw_clean)
            if not src_local.is_file():
                return _err(f"本地参考视频文件不存在: {src_local}")
            downloaded = src_local
        elif source_type == "gdrive":
            downloaded, dl_err = _download_gdrive(
                raw_clean, tmp_dir, proxy=proxy, cookies_file=cookies_file,
                progress_cb=progress_cb, is_cancelled_cb=is_cancelled_cb,
            )
        elif source_type == "direct_media":
            downloaded, dl_err = _download_direct_media(
                raw_clean, tmp_dir, proxy=proxy,
                progress_cb=progress_cb, is_cancelled_cb=is_cancelled_cb,
            )
            if not downloaded:
                # Fallback to yt-dlp for URLs that look like direct media but need extractor
                downloaded, dl_err = _download_with_ytdlp(
                    raw_clean, tmp_dir, cookies_file=cookies_file, proxy=proxy,
                    progress_cb=progress_cb, is_cancelled_cb=is_cancelled_cb,
                )
        else:
            # social (Facebook / Instagram / TikTok / YouTube) or generic_web
            downloaded, dl_err = _download_with_ytdlp(
                raw_clean, tmp_dir, cookies_file=cookies_file, proxy=proxy,
                progress_cb=progress_cb, is_cancelled_cb=is_cancelled_cb,
            )

        if not downloaded or not downloaded.is_file():
            return _err(dl_err or "参考视频下载失败，未获得本地视频文件。")

        norm = verify_and_normalize_video(downloaded, target_mp4, progress_cb=progress_cb)
        if not norm.get("ok"):
            return _err(norm.get("error") or "视频校验与规范化失败。")

        if progress_cb:
            progress_cb(
                f"✅ 参考视频已就绪: {target_mp4.name} "
                f"({norm['width']}x{norm['height']}, {norm['duration']:.1f}s)"
            )
        return {
            "ok": True,
            "video_path": str(target_mp4),
            "source_type": source_type,
            "reused": False,
            **norm,
        }
    except DownloadCancelledError as ce:
        return _err(str(ce))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
