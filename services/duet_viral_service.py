# -*- coding: utf-8 -*-
"""
services/duet_viral_service.py — 合拍「原视频库」入库、三级防重预截帧下载与前 20 秒语音识别服务。

三大核心能力：
  1. 本地导入入库（默认复制，可选移动）：入库前自动抽取有效第 1 秒帧与库内查重（≥95% 跳过）。
  2. 云端链接三级防重入库（支持 Google Drive 文件/文件夹 + TikTok / YouTube / IG / FB / 抖音 / 视频直链）：
     - L1：URL / 平台 Video ID / GDrive File ID 精确秒筛（0 流量）；
     - L2：不先下载整片，直接拉取远程第 1 秒流帧（`yt-dlp -g` / Range 直链 → `ffmpeg -ss 1.0`），
       命中库内相似度 ≥95% 时立即跳过下载；
     - L3：不重复链接才执行完整下载并在临时目录落盘复核第 1 秒帧，确认不重复后规范化入库。
  3. 前 20 秒高速语音识别：FFmpeg 截取前 20 秒轻量 16kHz 单声道 MP3 → 复用 FlowCue 已配置
     Gladia / ElevenLabs 多 Key 并发识别（可选本地 Whisper 兜底），保存前 20 秒文案、初始标题
     与逐词时间戳，直接供合拍阶段计算标题卡片精准结束秒数。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageOps

from models.duet_viral_library import (
    VIDEO_EXTS,
    DuetViralLibraryModel,
    extract_effective_frame,
    is_near_solid_frame,
)
from services.duet_engine import get_ffmpeg, probe_info
from services.ref_video_downloader import (
    classify_ref_url,
    download_reference_video,
    extract_gdrive_file_id,
)

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _sanitize_stem(name: str, fallback: str = "viral") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\r\n\t]+', "_", str(name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned[:90] or fallback


def _unique_video_dest(root: Path, filename: str) -> Path:
    stem = _sanitize_stem(Path(filename).stem, "viral")
    ext = Path(filename).suffix.lower()
    if ext not in VIDEO_EXTS:
        ext = ".mp4"
    cand = root / f"{stem}{ext}"
    if not cand.exists():
        return cand
    k = 2
    while True:
        alt = root / f"{stem}_{k}{ext}"
        if not alt.exists():
            return alt
        k += 1


# ── 云端链接展开（支持 Google Drive 文件夹展开为单文件列表） ──────────────────

def expand_cloud_video_urls(raw_text_or_list: str | list[str]) -> list[dict[str, str]]:
    """将用户输入的一行或多行云端链接展开为待检查任务列表 [{'url', 'canonical_id', 'hint_name'}]"""
    if isinstance(raw_text_or_list, str):
        lines = [ln.strip() for ln in re.split(r"[\r\n]+", raw_text_or_list) if ln.strip()]
    else:
        lines = [str(x or "").strip() for x in (raw_text_or_list or []) if str(x or "").strip()]

    entries: list[dict[str, str]] = []
    seen_keys: set[str] = set()
    for raw in lines:
        url = raw.strip('"\'“” ')
        if not url.lower().startswith(("http://", "https://")):
            continue
        # Handle Google Drive folder URLs -> expand first-level video files
        if "drive.google.com" in url.lower() and "/folders/" in url.lower():
            folder_items = _list_gdrive_folder_videos_shallow(url)
            for fi in folder_items:
                ck = fi["canonical_id"]
                if ck not in seen_keys:
                    seen_keys.add(ck)
                    entries.append(fi)
            continue

        kind = classify_ref_url(url)
        cid = ""
        if kind == "gdrive":
            fid = extract_gdrive_file_id(url)
            if fid:
                cid = f"gdrive:{fid}"
        if not cid:
            cid = f"url:{url.lower()}"
        if cid in seen_keys:
            continue
        seen_keys.add(cid)
        entries.append({"url": url, "canonical_id": cid, "hint_name": ""})
    return entries


def _list_gdrive_folder_videos_shallow(folder_url: str, *, cookies_file: str | None = None) -> list[dict[str, str]]:
    """列举 Google Drive 文件夹第一层视频文件（不递归子文件夹，支持公开与已配网盘 Cookie 文件夹）。"""
    from services.downloader import (
        _BROWSER_USER_AGENT,
        _safe_gdown_download_folder,
        create_sanitized_gdown_cookies_temp,
        extract_gdrive_authuser,
        extract_gdrive_folder_id,
        extract_gdrive_resource_key,
        get_default_gdrive_cookies_file,
        list_gdrive_folder_files,
        load_gdrive_cookies_into_session,
    )

    out: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    ck_path = get_default_gdrive_cookies_file() if cookies_file is None else str(cookies_file or "").strip()
    folder_id = extract_gdrive_folder_id(folder_url)
    rk = extract_gdrive_resource_key(folder_url)
    au = extract_gdrive_authuser(folder_url)

    if folder_id:
        import requests
        sess = requests.Session()
        sess.headers.update({"User-Agent": _BROWSER_USER_AGENT})
        try:
            ck_info = load_gdrive_cookies_into_session(sess, ck_path)
            items, _ = list_gdrive_folder_files(
                sess,
                folder_id,
                resource_key=rk,
                authuser=au,
                has_cookies=bool(ck_info.get("google_count", 0) > 0),
                recursive=False,
            )
            for item in items:
                fname = str(item.get("name") or "").strip()
                ext = Path(fname).suffix.lower()
                if ext and ext not in VIDEO_EXTS:
                    continue
                fid = str(item.get("id") or "").strip()
                if not fid or fid in seen_ids:
                    continue
                seen_ids.add(fid)
                out.append({
                    "url": f"https://drive.google.com/file/d/{fid}/view",
                    "canonical_id": f"gdrive:{fid}",
                    "hint_name": fname or f"gdrive_{fid[:8]}.mp4",
                })
        except Exception:
            pass
        finally:
            try:
                sess.close()
            except Exception:
                pass

    if not out:
        tmp_ck = None
        try:
            tmp_ck = create_sanitized_gdown_cookies_temp(ck_path) if ck_path else None
            files = _safe_gdown_download_folder(
                url=folder_url,
                quiet=True,
                skip_download=True,
                use_cookies=bool(tmp_ck),
                cookies_file=str(tmp_ck) if tmp_ck else None,
            )
            for item in (files or []):
                rel = str(getattr(item, "path", "") or "").replace("\\", "/").strip("/")
                if "/" in rel:
                    continue
                ext = Path(rel).suffix.lower()
                if ext and ext not in VIDEO_EXTS:
                    continue
                fid = str(getattr(item, "id", "") or "").strip()
                if not fid or fid in seen_ids:
                    continue
                seen_ids.add(fid)
                out.append({
                    "url": f"https://drive.google.com/file/d/{fid}/view",
                    "canonical_id": f"gdrive:{fid}",
                    "hint_name": Path(rel).name if rel else f"gdrive_{fid[:8]}.mp4",
                })
        except Exception:
            pass
        finally:
            if tmp_ck is not None:
                try:
                    tmp_ck.unlink(missing_ok=True)
                except OSError:
                    pass
    return out


# ── L2 远程免全量下载预截第 1 秒帧 ────────────────────────────────────────────

def _ffmpeg_grab_remote_frame(stream_url: str, *, sec: float = 1.0, timeout_sec: int = 10, headers: dict[str, str] | None = None) -> Image.Image | None:
    """尝试仅拉取视频流前部字节抓取第 1 秒真实帧（超时自动放弃，不阻塞）。"""
    cmd = [get_ffmpeg(), "-hide_banner", "-loglevel", "error"]
    if headers:
        hdr_str = "".join(f"{k}: {v}\r\n" for k, v in headers.items() if k and v)
        if hdr_str:
            cmd += ["-headers", hdr_str]
    cmd += [
        "-ss", f"{max(0.0, sec):.2f}",
        "-i", stream_url,
        "-frames:v", "1",
        "-f", "image2pipe", "-vcodec", "png", "-",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=timeout_sec, creationflags=_NO_WINDOW)
        if res.returncode == 0 and res.stdout:
            with Image.open(BytesIO(res.stdout)) as im:
                return ImageOps.exif_transpose(im).convert("RGB")
    except Exception:
        pass
    return None


def _probe_remote_first_frame(
    url: str,
    *,
    cookies_file: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """
    在不下载整条视频的前提下，尽量探测：
      - canonical_id（例如 `tiktok:741234...` / `youtube:abc...` / `gdrive:...`）
      - title / hint_name
      - frame_img（第 1 秒真实远程帧；若无法流式截帧，返回 None，交由 L3 下载临时复核）
    """
    kind = classify_ref_url(url)
    info: dict[str, Any] = {
        "canonical_id": "",
        "hint_name": "",
        "frame_img": None,
        "probe_method": "none",
    }

    if kind == "gdrive":
        fid = extract_gdrive_file_id(url)
        if fid:
            info["canonical_id"] = f"gdrive:{fid}"
            direct = f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"
            im = _ffmpeg_grab_remote_frame(direct, sec=1.0, timeout_sec=9)
            if im is not None and not is_near_solid_frame(im):
                info["frame_img"] = im
                info["probe_method"] = "gdrive_stream_1s"
        return info

    if kind == "direct_media":
        im = _ffmpeg_grab_remote_frame(url, sec=1.0, timeout_sec=9)
        if im is not None and not is_near_solid_frame(im):
            info["frame_img"] = im
            info["probe_method"] = "direct_stream_1s"
        return info

    if kind in ("social", "generic_web"):
        try:
            import yt_dlp
            ydl_opts: dict[str, Any] = {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "noplaylist": True,
                "socket_timeout": 12,
                "format": "best[ext=mp4]/best",
            }
            if cookies_file and os.path.isfile(cookies_file):
                ydl_opts["cookiefile"] = cookies_file
            if proxy:
                ydl_opts["proxy"] = proxy
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                meta = ydl.extract_info(url, download=False)
            if isinstance(meta, dict):
                ext_key = str(meta.get("extractor_key") or meta.get("extractor") or "web").lower()
                vid_id = str(meta.get("id") or "").strip()
                if vid_id:
                    info["canonical_id"] = f"{ext_key}:{vid_id}"
                title = str(meta.get("title") or "").strip()
                if title:
                    info["hint_name"] = f"{_sanitize_stem(title, 'viral')}.mp4"
                stream_url = str(meta.get("url") or "").strip()
                http_hdrs = meta.get("http_headers") if isinstance(meta.get("http_headers"), dict) else None
                if stream_url:
                    im = _ffmpeg_grab_remote_frame(stream_url, sec=1.0, timeout_sec=10, headers=http_hdrs)
                    if im is not None and not is_near_solid_frame(im):
                        info["frame_img"] = im
                        info["probe_method"] = "ytdlp_stream_1s"
        except Exception:
            pass
    return info


# ── 三种原视频入库主入口 ──────────────────────────────────────────────────────

def import_local_videos_to_library(
    lib: DuetViralLibraryModel,
    file_paths: list[str | Path],
    *,
    move_files: bool = False,
    dedup_threshold: float = 0.95,
    progress_cb=None,
) -> dict[str, Any]:
    """将本地选中的视频复制（或移动）进原视频库，入库前自动执行第 1 秒首帧查重。"""
    root = lib.ensure_initialized()
    valid = [Path(p) for p in (file_paths or []) if Path(p).is_file() and Path(p).suffix.lower() in VIDEO_EXTS]
    imported: list[dict[str, Any]] = []
    skipped_dup: list[dict[str, Any]] = []
    errors: list[str] = []
    total = len(valid)

    for idx, src in enumerate(valid):
        if progress_cb:
            progress_cb(idx + 1, total, f"校验本地视频 ({idx + 1}/{total}): {src.name}")
        try:
            # Already inside library root? Just index it
            if src.resolve().parent == root.resolve():
                rec = lib.upsert_video_file(src)
                imported.append(rec)
                continue

            # Extract temporary 1s frame for duplicate check
            tmp_jpg = Path(tempfile.gettempdir()) / f"flowcue_duet_chk_{uuid.uuid4().hex[:8]}.jpg"
            try:
                ok_f, _sec, _dh, _hs = extract_effective_frame(src, tmp_jpg, preferred_sec=1.0)
                if ok_f and tmp_jpg.is_file():
                    with Image.open(tmp_jpg) as probe_im:
                        dup_item, sim = lib.find_visual_duplicate(probe_im, threshold=dedup_threshold)
                    if dup_item is not None:
                        skipped_dup.append({
                            "source": str(src),
                            "matched_video": dup_item.get("filename", ""),
                            "similarity": round(sim * 100, 1),
                        })
                        continue
            finally:
                tmp_jpg.unlink(missing_ok=True)

            dest = _unique_video_dest(root, src.name)
            if move_files:
                shutil.move(str(src), str(dest))
            else:
                shutil.copy2(str(src), str(dest))
            rec = lib.upsert_video_file(dest)
            imported.append(rec)
        except Exception as exc:
            errors.append(f"{src.name}: {exc}")

    return {
        "imported": imported,
        "skipped_duplicates": skipped_dup,
        "errors": errors,
        "imported_count": len(imported),
        "skipped_count": len(skipped_dup),
    }


def ingest_cloud_urls_to_library(
    lib: DuetViralLibraryModel,
    raw_urls: str | list[str],
    *,
    dedup_threshold: float = 0.95,
    cookies_file: str = "",
    proxy: str = "",
    progress_cb=None,
    cancel_check=None,
) -> dict[str, Any]:
    """
    批量处理云端链接入库（严格执行：先截 1 秒帧查重 ≥95%，不重复才下载入库！）。
    """
    root = lib.ensure_initialized()
    entries = expand_cloud_video_urls(raw_urls)
    imported: list[dict[str, Any]] = []
    skipped_dup: list[dict[str, Any]] = []
    errors: list[str] = []
    total = len(entries)

    for idx, item in enumerate(entries):
        if callable(cancel_check) and cancel_check():
            break
        url = item["url"]
        cid = item["canonical_id"]
        hint_name = item.get("hint_name") or ""
        short = url[:52] + ("..." if len(url) > 52 else "")

        if progress_cb:
            progress_cb(idx + 1, total, f"[{idx + 1}/{total}] 预检查重: {short}")

        # ── L1: 零流量 Canonical ID / URL 去重 ──
        dup_l1 = lib.find_by_canonical_source(cid, url)
        if dup_l1 is not None:
            skipped_dup.append({
                "url": url,
                "reason": "L1_URL_ID_MATCH",
                "matched_video": dup_l1.get("filename", ""),
                "similarity": 100.0,
            })
            continue

        # ── L2: 远程免全量下载截取第 1 秒帧查重 ──
        probe = _probe_remote_first_frame(url, cookies_file=cookies_file, proxy=proxy)
        if probe["canonical_id"]:
            cid = probe["canonical_id"]
            dup_l1b = lib.find_by_canonical_source(cid, url)
            if dup_l1b is not None:
                skipped_dup.append({
                    "url": url,
                    "reason": "L1_EXTRACTOR_ID_MATCH",
                    "matched_video": dup_l1b.get("filename", ""),
                    "similarity": 100.0,
                })
                continue
        if probe["hint_name"] and not hint_name:
            hint_name = probe["hint_name"]

        if probe["frame_img"] is not None:
            dup_l2, sim = lib.find_visual_duplicate(probe["frame_img"], threshold=dedup_threshold)
            if dup_l2 is not None:
                skipped_dup.append({
                    "url": url,
                    "reason": f"L2_{probe['probe_method']}",
                    "matched_video": dup_l2.get("filename", ""),
                    "similarity": round(sim * 100, 1),
                })
                continue

        # ── L3: 确认未重复 -> 完整下载至临时目录并做最终 1 秒帧复核 ──
        if progress_cb:
            progress_cb(idx + 1, total, f"[{idx + 1}/{total}] 未重复，正在下载: {hint_name or short}")
        tmp_dir = Path(tempfile.mkdtemp(prefix="flowcue_duet_dl_"))
        try:
            res = download_reference_video(
                url,
                tmp_dir,
                cookies_file=cookies_file,
                proxy=proxy,
                is_cancelled_cb=cancel_check,
            )
            if not res.get("ok") or not res.get("video_path") or not os.path.isfile(res["video_path"]):
                errors.append(f"{short}: {res.get('error') or '下载失败'}")
                continue
            dl_mp4 = Path(res["video_path"])

            # Final visual check if L2 couldn't stream-grab 1s frame (e.g. moov-at-end)
            if probe["frame_img"] is None:
                tmp_jpg = tmp_dir / "post_1s.jpg"
                ok_f, _sec, _dh, _hs = extract_effective_frame(dl_mp4, tmp_jpg, preferred_sec=1.0)
                if ok_f and tmp_jpg.is_file():
                    with Image.open(tmp_jpg) as post_im:
                        dup_l3, sim = lib.find_visual_duplicate(post_im, threshold=dedup_threshold)
                    if dup_l3 is not None:
                        skipped_dup.append({
                            "url": url,
                            "reason": "L3_POST_DOWNLOAD_FRAME_MATCH",
                            "matched_video": dup_l3.get("filename", ""),
                            "similarity": round(sim * 100, 1),
                        })
                        continue

            final_name = hint_name or f"viral_{uuid.uuid4().hex[:6]}.mp4"
            dest = _unique_video_dest(root, final_name)
            shutil.move(str(dl_mp4), str(dest))
            rec = lib.upsert_video_file(dest, source_url=url, source_canonical_id=cid)
            imported.append(rec)
        except Exception as exc:
            errors.append(f"{short}: {exc}")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    return {
        "total_urls": total,
        "imported": imported,
        "skipped_duplicates": skipped_dup,
        "errors": errors,
        "imported_count": len(imported),
        "skipped_count": len(skipped_dup),
    }


# ── 前 20 秒音频提取与高速语音识别（逐词时间戳缓存） ─────────────────────────

def _extract_opening_audio_mp3(video_path: str | Path, out_mp3: str | Path, *, clip_sec: float = 20.0) -> bool:
    cmd = [
        get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video_path),
        "-t", f"{max(3.0, float(clip_sec)):.2f}",
        "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k",
        str(out_mp3),
    ]
    res = subprocess.run(cmd, capture_output=True, timeout=45, creationflags=_NO_WINDOW)
    return res.returncode == 0 and Path(out_mp3).is_file() and Path(out_mp3).stat().st_size > 256


def transcribe_viral_opening_single(
    lib: DuetViralLibraryModel,
    video_id: str,
    config_manager,
    *,
    clip_sec: float = 20.0,
    language: str = "",
    cancel_check=None,
) -> dict[str, Any]:
    """
    对原视频库中的单条视频截取前 20 秒音频做语音识别（复用 Gladia / ElevenLabs；
    若未配置 API Key 则尝试本地 faster-whisper / whisper 兜底），落盘逐词时间戳与初始标题。
    """
    item = lib.get_video(video_id)
    if not item:
        return {"ok": False, "video_id": video_id, "error": "原视频不存在"}
    if not item.get("has_audio", True):
        lib.save_opening_asr(video_id, transcript="", words=[], status="no_audio", error="视频无音轨")
        return {"ok": True, "video_id": video_id, "status": "no_audio", "transcript": ""}

    vp = Path(item["abs_path"])
    if not vp.is_file():
        return {"ok": False, "video_id": video_id, "error": "视频文件丢失"}

    eff_lang = str(language or getattr(config_manager, "speech_language", "es") or "es").strip()
    tmp_dir = Path(tempfile.mkdtemp(prefix="flowcue_duet_asr_"))
    tmp_mp3 = tmp_dir / f"{video_id}_20s.mp3"
    try:
        if not _extract_opening_audio_mp3(vp, tmp_mp3, clip_sec=clip_sec):
            lib.save_opening_asr(video_id, transcript="", words=[], status="error", error="截取前20秒音频失败")
            return {"ok": False, "video_id": video_id, "error": "截取前20秒音频失败"}

        from services.speech_extractor import SpeechExtractor

        provider = str(getattr(config_manager, "speech_provider", "gladia") or "gladia").strip().lower()
        gladia_keys = list(getattr(config_manager, "gladia_api_keys", None) or [])
        if not gladia_keys and getattr(config_manager, "gladia_api_key", ""):
            gladia_keys = [config_manager.gladia_api_key]
        el_key = str(getattr(config_manager, "elevenlabs_api_key", "") or "").strip()

        asr_res: dict[str, Any] | None = None
        if provider == "elevenlabs" and el_key:
            asr_res = SpeechExtractor.extract_with_elevenlabs(
                vp, el_key, language=eff_lang, use_cache=False, prepared_audio_path=tmp_mp3
            )
        elif gladia_keys:
            for k in gladia_keys:
                asr_res = SpeechExtractor.extract_with_gladia(
                    vp, k, language=eff_lang, use_cache=False,
                    prepared_audio_path=tmp_mp3,
                    video_duration=min(float(item.get("duration") or clip_sec), clip_sec),
                    cancel_check=cancel_check,
                )
                if asr_res.get("success"):
                    break
        elif el_key:
            asr_res = SpeechExtractor.extract_with_elevenlabs(
                vp, el_key, language=eff_lang, use_cache=False, prepared_audio_path=tmp_mp3
            )
        else:
            # Optional local faster-whisper / openai-whisper fallback if installed
            asr_res = _try_local_whisper_fallback(tmp_mp3, language=eff_lang)

        if not asr_res or not asr_res.get("success"):
            err = (asr_res or {}).get("error") or "未配置 Gladia/ElevenLabs 语音 API Key（请在「统一设置 → 外观与口播规则」配置）"
            lib.save_opening_asr(video_id, transcript="", words=[], status="error", error=err)
            return {"ok": False, "video_id": video_id, "error": err}

        text = str(asr_res.get("text") or "").strip()
        words = list(asr_res.get("words") or [])
        updated = lib.save_opening_asr(
            video_id,
            transcript=text,
            words=words,
            language=eff_lang,
            status="done",
            error="",
        )
        return {
            "ok": True,
            "video_id": video_id,
            "transcript": text,
            "title_summary": (updated or {}).get("title_summary", ""),
            "word_count": len(words),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _try_local_whisper_fallback(audio_path: Path, *, language: str = "es") -> dict[str, Any]:
    try:
        from faster_whisper import WhisperModel
        model = WhisperModel("base", device="auto", compute_type="int8")
        lang_arg = None if not language or language == "auto" else language
        segs, _info = model.transcribe(str(audio_path), language=lang_arg, word_timestamps=True)
        texts: list[str] = []
        words: list[dict[str, Any]] = []
        for s in segs:
            t = str(getattr(s, "text", "") or "").strip()
            if t:
                texts.append(t)
            for w in (getattr(s, "words", None) or []):
                words.append({
                    "word": str(getattr(w, "word", "") or "").strip(),
                    "start": round(float(getattr(w, "start", 0.0) or 0.0), 3),
                    "end": round(float(getattr(w, "end", 0.0) or 0.0), 3),
                })
        return {"success": True, "text": " ".join(texts).strip(), "words": words, "error": ""}
    except Exception:
        pass
    try:
        import whisper
        model = whisper.load_model("base")
        lang_arg = None if not language or language == "auto" else language
        res = model.transcribe(str(audio_path), language=lang_arg, word_timestamps=True)
        words: list[dict[str, Any]] = []
        for seg in (res.get("segments") or []):
            for w in (seg.get("words") or []):
                words.append({
                    "word": str(w.get("word") or "").strip(),
                    "start": round(float(w.get("start") or 0.0), 3),
                    "end": round(float(w.get("end") or 0.0), 3),
                })
        return {"success": True, "text": str(res.get("text") or "").strip(), "words": words, "error": ""}
    except Exception:
        return {
            "success": False,
            "text": "",
            "words": [],
            "error": "未配置 Gladia/ElevenLabs 语音 API Key，且本地未安装 faster-whisper/whisper。",
        }


def transcribe_viral_opening_batch(
    lib: DuetViralLibraryModel,
    config_manager,
    *,
    video_ids: list[str] | None = None,
    only_pending: bool = True,
    max_workers: int = 4,
    clip_sec: float = 20.0,
    language: str = "",
    progress_cb=None,
    cancel_check=None,
) -> dict[str, Any]:
    """并发识别原视频库中待识别视频的前 20 秒文案与逐词时间戳。"""
    all_vids = lib.list_videos()
    if video_ids:
        wanted = set(video_ids)
        targets = [v for v in all_vids if v["video_id"] in wanted]
    elif only_pending:
        targets = [v for v in all_vids if str(v.get("asr_status") or "pending") in ("pending", "error")]
    else:
        targets = all_vids

    total = len(targets)
    if total == 0:
        return {"total": 0, "done": 0, "failed": 0, "errors": []}

    done_cnt = 0
    fail_cnt = 0
    errs: list[str] = []
    workers = max(1, min(int(max_workers or 4), total))

    with ThreadPoolExecutor(max_workers=workers) as ex:
        fut_map = {
            ex.submit(
                transcribe_viral_opening_single,
                lib,
                v["video_id"],
                config_manager,
                clip_sec=clip_sec,
                language=language,
                cancel_check=cancel_check,
            ): v
            for v in targets
        }
        finished = 0
        for fut in as_completed(fut_map):
            v = fut_map[fut]
            finished += 1
            try:
                r = fut.result()
                if r.get("ok"):
                    done_cnt += 1
                else:
                    fail_cnt += 1
                    errs.append(f"{v['filename']}: {r.get('error')}")
            except Exception as exc:
                fail_cnt += 1
                errs.append(f"{v['filename']}: {exc}")
            if progress_cb:
                progress_cb(finished, total, f"前20秒识别 ({finished}/{total}): {v['filename']}")

    return {"total": total, "done": done_cnt, "failed": fail_cnt, "errors": errs}
