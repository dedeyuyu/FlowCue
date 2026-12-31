# -*- coding: utf-8 -*-
"""
services/duet_person_service.py — 人物图片第一层云端抓图 + Flow 批量/托管分发构建服务。

核心特性：
  1. 严格读取云端链接第一层图片（绝不进入子文件夹），支持 `.png/.jpg/.jpeg/.webp/.bmp/.gif`；
     支持 Google Drive 文件夹（先 gdown 浅层解析 + 公开页 HTML 兜底）、Google Drive 单文件与图片直链。
  2. 一键构建 100% 兼容 Flow 插件 `ui.js` 的任务 JSON（手动打开浏览器粘贴/闪电一键，或按 Flow 分组全局托管分批生成）。
  3. 自动设置 `download_path = "合拍/<YYYY-MM-DD>/<自定义名或01>.mp4"`，直落浏览器默认下载目录下的 `合拍/` 日期夹。
  4. 自动按模型（Omni 1.2 / Veo 3.1 / Ultra 0积分）计算单条积分并切分账号批次。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from models.config_manager import ConfigManager
from models.duet_person_model import (
    PERSON_IMAGE_EXTS,
    DuetPersonModel,
    clamp_duration_for_model,
    today_date_str,
)


def _safe_filename(name: str, fallback_ext: str = ".png") -> str:
    clean = re.sub(r'[<>:"/\\|?*\r\n\t]+', "_", str(name or "").strip())
    clean = clean.strip(" .")
    if not clean:
        clean = f"img_{uuid.uuid4().hex[:6]}{fallback_ext}"
    if not Path(clean).suffix:
        clean += fallback_ext
    return clean


def _extract_gdrive_folder_id(url: str) -> str:
    m = re.search(r"/folders/([a-zA-Z0-9_-]+)", str(url or ""))
    return m.group(1) if m else ""


def _extract_gdrive_file_id(url: str) -> str:
    for pat in (r"/file/d/([a-zA-Z0-9_-]+)", r"[?&]id=([a-zA-Z0-9_-]+)"):
        m = re.search(pat, str(url or ""))
        if m:
            return m.group(1)
    return ""


def _download_gdrive_file_direct(file_id: str, dest_path: Path, *, cookies_file: str | None = None, resource_key: str = "", authuser: str | None = None) -> bool:
    """使用共享 Google Drive 下载通道（支持公开与已配网盘 Cookie 的团队权限文件），失败时退回 gdown。"""
    from services.downloader import (
        _BROWSER_USER_AGENT,
        create_sanitized_gdown_cookies_temp,
        download_gdrive_file_with_session,
        get_default_gdrive_cookies_file,
        load_gdrive_cookies_into_session,
    )

    ck_path = get_default_gdrive_cookies_file() if cookies_file is None else str(cookies_file or "").strip()
    sess = requests.Session()
    sess.headers.update({"User-Agent": _BROWSER_USER_AGENT})
    tmp_ck = None
    try:
        ck_info = load_gdrive_cookies_into_session(sess, ck_path)
        has_ck = bool(ck_info.get("google_count", 0) > 0)
        ok, _res_path, _kind = download_gdrive_file_with_session(
            sess,
            file_id,
            output_dir=dest_path.parent,
            target_path=dest_path,
            resource_key=resource_key,
            authuser=authuser,
            has_cookies=has_ck,
        )
        if ok and dest_path.is_file() and dest_path.stat().st_size > 256:
            return True
        if has_ck:
            tmp_ck = create_sanitized_gdown_cookies_temp(ck_path)
        from services.ref_video_downloader import _safe_gdown_download
        res = _safe_gdown_download(
            id=file_id,
            output=str(dest_path),
            quiet=True,
            fuzzy=True,
            use_cookies=bool(tmp_ck),
            cookies_file=str(tmp_ck) if tmp_ck else None,
        )
        return bool(res) and dest_path.is_file() and dest_path.stat().st_size > 256
    except Exception:
        return False
    finally:
        try:
            sess.close()
        except Exception:
            pass
        if tmp_ck is not None:
            try:
                tmp_ck.unlink(missing_ok=True)
            except OSError:
                pass


def _list_gdrive_folder_first_level_images(folder_url: str, *, cookies_file: str | None = None) -> list[dict[str, str]]:
    """
    严格仅读取 Google Drive 文件夹第一层中的图片文件，完全忽略所有子文件夹！
    支持公开文件夹与已配置网盘 Cookie 的私有/团队权限文件夹（双引擎 embeddedfolderview + _DRIVE_ivd）。
    """
    from services.downloader import (
        _BROWSER_USER_AGENT,
        create_sanitized_gdown_cookies_temp,
        extract_gdrive_authuser,
        extract_gdrive_folder_id,
        extract_gdrive_resource_key,
        get_default_gdrive_cookies_file,
        list_gdrive_folder_files,
        load_gdrive_cookies_into_session,
        _safe_gdown_download_folder,
    )

    folder_id = extract_gdrive_folder_id(folder_url) or _extract_gdrive_folder_id(folder_url)
    rk = extract_gdrive_resource_key(folder_url)
    au = extract_gdrive_authuser(folder_url)
    ck_path = get_default_gdrive_cookies_file() if cookies_file is None else str(cookies_file or "").strip()

    results: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    tmp_ck = None

    if folder_id:
        sess = requests.Session()
        sess.headers.update({"User-Agent": _BROWSER_USER_AGENT})
        try:
            ck_info = load_gdrive_cookies_into_session(sess, ck_path)
            has_ck = bool(ck_info.get("google_count", 0) > 0)
            items, resolved_au = list_gdrive_folder_files(
                sess,
                folder_id,
                resource_key=rk,
                authuser=au,
                has_cookies=has_ck,
                recursive=False,
            )
            for item in items:
                fname = str(item.get("name") or "").strip()
                ext = Path(fname).suffix.lower()
                if ext not in PERSON_IMAGE_EXTS:
                    continue
                fid = str(item.get("id") or "").strip()
                if not fid or fid in seen_ids:
                    continue
                seen_ids.add(fid)
                results.append({
                    "id": fid,
                    "name": _safe_filename(fname, ext),
                    "resource_key": str(item.get("resource_key") or rk or ""),
                    "authuser": resolved_au or "",
                })
        except Exception:
            pass
        finally:
            try:
                sess.close()
            except Exception:
                pass

    if not results:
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
                fname = Path(rel).name
                ext = Path(fname).suffix.lower()
                if ext not in PERSON_IMAGE_EXTS:
                    continue
                fid = str(getattr(item, "id", "") or "").strip()
                if not fid or fid in seen_ids:
                    continue
                seen_ids.add(fid)
                results.append({"id": fid, "name": _safe_filename(fname, ext), "resource_key": rk, "authuser": au or ""})
        except Exception:
            pass
        finally:
            if tmp_ck is not None:
                try:
                    tmp_ck.unlink(missing_ok=True)
                except OSError:
                    pass

    results.sort(key=lambda x: [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", x["name"])])
    return results


def import_person_images_from_cloud_urls(
    person_model: DuetPersonModel,
    raw_urls: str | list[str],
    *,
    date_str: str | None = None,
    progress_cb=None,
    cancel_check=None,
) -> dict[str, Any]:
    """
    从云端链接（支持 Google Drive 文件夹只抓第一层图片 / Google Drive 单图 / 图片直链）
    下载人物图片到当日 `images/` 并自动创建人物反应任务。
    """
    ds = str(date_str or today_date_str()).strip()
    img_dir = person_model.day_images_dir(ds)
    if isinstance(raw_urls, str):
        urls = [ln.strip('"\'“” ') for ln in re.split(r"[\r\n]+", raw_urls) if ln.strip()]
    else:
        urls = [str(u or "").strip('"\'“” ') for u in (raw_urls or []) if str(u or "").strip()]

    downloaded_paths: list[Path] = []
    errors: list[str] = []

    for u_idx, url in enumerate(urls):
        if callable(cancel_check) and cancel_check():
            break
        if not url.lower().startswith(("http://", "https://")):
            errors.append(f"链接 #{u_idx + 1} 不是有效 HTTP(S) 链接")
            continue

        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        is_gdrive = host in ("drive.google.com", "docs.google.com") or host.endswith(".drive.google.com")

        if is_gdrive and "/folders/" in url.lower():
            if progress_cb:
                progress_cb(0, 0, "正在解析云盘文件夹第一层图片列表（忽略子文件夹）...")
            entries = _list_gdrive_folder_first_level_images(url)
            if not entries:
                errors.append(f"云盘文件夹第一层未找到公开图片文件（请检查分享权限或格式）: {url[:60]}")
                continue
            total = len(entries)
            for i, ent in enumerate(entries):
                if callable(cancel_check) and cancel_check():
                    break
                if progress_cb:
                    progress_cb(i + 1, total, f"下载第一层图片 ({i + 1}/{total}): {ent['name']}")
                dest = img_dir / ent["name"]
                if dest.exists():
                    dest = img_dir / f"{dest.stem}_{uuid.uuid4().hex[:4]}{dest.suffix}"
                if _download_gdrive_file_direct(
                    ent["id"],
                    dest,
                    resource_key=ent.get("resource_key", ""),
                    authuser=(ent.get("authuser") or None),
                ):
                    downloaded_paths.append(dest)
                else:
                    errors.append(f"下载失败: {ent['name']}")
        elif is_gdrive:
            fid = _extract_gdrive_file_id(url)
            if not fid:
                errors.append(f"未能解析 Google Drive 文件 ID: {url[:60]}")
                continue
            dest = img_dir / f"gdrive_{fid[:8]}.png"
            if progress_cb:
                progress_cb(u_idx + 1, len(urls), f"下载云盘图片: {fid[:8]}")
            if _download_gdrive_file_direct(fid, dest):
                # Detect real extension via Pillow
                try:
                    from PIL import Image
                    with Image.open(dest) as im:
                        fmt = (im.format or "PNG").lower()
                    ext_map = {"jpeg": ".jpg", "png": ".png", "webp": ".webp", "bmp": ".bmp", "gif": ".gif"}
                    real_ext = ext_map.get(fmt, ".png")
                    if dest.suffix.lower() != real_ext:
                        new_dest = dest.with_suffix(real_ext)
                        dest.replace(new_dest)
                        dest = new_dest
                    downloaded_paths.append(dest)
                except Exception:
                    dest.unlink(missing_ok=True)
                    errors.append(f"下载的内容不是有效图片: {url[:60]}")
            else:
                errors.append(f"下载失败: {url[:60]}")
        else:
            # Direct image URL
            fname = _safe_filename(Path(parsed.path).name or f"img_{u_idx + 1}.png", ".png")
            if Path(fname).suffix.lower() not in PERSON_IMAGE_EXTS:
                fname = f"{Path(fname).stem}.png"
            dest = img_dir / fname
            if dest.exists():
                dest = img_dir / f"{dest.stem}_{uuid.uuid4().hex[:4]}{dest.suffix}"
            try:
                if progress_cb:
                    progress_cb(u_idx + 1, len(urls), f"下载图片直链: {fname}")
                resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=25)
                if resp.status_code == 200 and resp.content:
                    dest.write_bytes(resp.content)
                    from PIL import Image
                    with Image.open(dest) as im:
                        im.verify()
                    downloaded_paths.append(dest)
                else:
                    errors.append(f"图片直链下载失败 (HTTP {resp.status_code}): {url[:60]}")
            except Exception as exc:
                dest.unlink(missing_ok=True)
                errors.append(f"图片直链异常: {exc}")

    added_tasks = person_model.add_image_tasks(downloaded_paths, date_str=ds, copy_into_day=False)
    return {
        "date": ds,
        "downloaded_count": len(downloaded_paths),
        "added_tasks_count": len(added_tasks),
        "added_tasks": added_tasks,
        "errors": errors,
    }


def collect_local_images_from_paths(paths: list[str | Path], *, first_level_only: bool = True) -> list[Path]:
    """从拖拽或选择的本地文件/文件夹收集人物图片列表。"""
    found: list[Path] = []
    seen: set[str] = set()
    for raw in paths or []:
        p = Path(raw)
        if p.is_file() and p.suffix.lower() in PERSON_IMAGE_EXTS:
            k = os.path.normcase(str(p.resolve()))
            if k not in seen:
                seen.add(k)
                found.append(p)
        elif p.is_dir():
            it = p.iterdir() if first_level_only else p.rglob("*")
            imgs = [x for x in it if x.is_file() and x.suffix.lower() in PERSON_IMAGE_EXTS]
            imgs.sort(key=lambda x: [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", x.name)])
            for x in imgs:
                k = os.path.normcase(str(x.resolve()))
                if k not in seen:
                    seen.add(k)
                    found.append(x)
    return found


# ── Flow 扩展任务构建与分批拆单（兼容手动模式 & 全局托管分批） ──────────────────

def calc_person_task_points(task: dict[str, Any], config_manager=None) -> int:
    model = ConfigManager.normalize_video_model(task.get("model") or "omni_1_2_flash", default="omni_1_2_flash")
    res = ConfigManager.normalize_video_resolution(task.get("resolution") or "720p", allow_empty=False, allow_head_rule=False, default="720p")
    dur = clamp_duration_for_model(model, int(task.get("duration") or 8))
    if config_manager is not None and hasattr(config_manager, "get_points_for_duration"):
        try:
            return int(config_manager.get_points_for_duration(dur, model=model, resolution=res))
        except Exception:
            pass
    if model == "veo_3_1_lite_low_priority":
        return 0
    if model == "veo_3_1_lite_ultra":
        return 5
    if model == "veo_3_1_lite":
        return 10
    # Omni 1.2 Flash
    if res == "360p":
        return dur if dur <= 10 else 10 + (dur - 10) * 2
    return dur * 3 if dur <= 10 else 30 + (dur - 10) * 6


def build_flow_payload_tasks(
    person_model: DuetPersonModel,
    *,
    date_str: str | None = None,
    only_pending: bool = True,
    task_ids: list[str] | None = None,
    config_manager=None,
) -> list[dict[str, Any]]:
    """
    将当日人物反应任务转换为 100% 兼容 Flow 浏览器插件 `ui.js` 的任务载荷数组。
    每个任务的 `download_path` 固定为 `合拍/<YYYY-MM-DD>/<任务名>.mp4`。
    """
    ds = str(date_str or today_date_str()).strip()
    day_data = person_model.load_day_data(ds)
    wanted = set(task_ids) if task_ids else None
    interval = int(getattr(config_manager, "task_interval", 5) if config_manager else 5)
    out: list[dict[str, Any]] = []

    for idx, t in enumerate(day_data["tasks"]):
        if wanted is not None and t.get("task_id") not in wanted:
            continue
        if only_pending and t.get("gen_status") == "done" and t.get("review_state") != "rework":
            continue
        img_p = str(t.get("image_path") or "").strip()
        if not img_p or not os.path.isfile(img_p):
            continue
        prompt = str(t.get("prompt") or "").strip()
        if not prompt:
            # Fallback to default silent natural reaction prompt
            prompt = (
                "Static medium close-up of the person quietly watching a video off-screen, "
                "natural attentive reaction, subtle realistic micro-expressions and gentle nodding, "
                "strictly silent, NO talking or speaking, keep exact face and outfit consistent."
            )
        model = ConfigManager.normalize_video_model(t.get("model") or "omni_1_2_flash", default="omni_1_2_flash")
        res_lbl = ConfigManager.normalize_video_resolution(t.get("resolution") or "720p", allow_empty=False, allow_head_rule=False, default="720p")
        res_code = ConfigManager.to_flow_resolution_code(res_lbl)
        dur = clamp_duration_for_model(model, int(t.get("duration") or 8))
        aspect = str(t.get("aspect_ratio") or "9:16")
        tname = str(t.get("name") or f"{idx + 1:02d}").strip()
        rel_dl = f"合拍/{ds}/{tname}.mp4"
        pts = calc_person_task_points(t, config_manager=config_manager)

        payload: dict[str, Any] = {
            "task_id": t["task_id"],
            "segment_index": idx + 1,
            "project_name": f"合拍_{ds}",
            "mode": "VIDEO_FRAMES",
            "model": model,
            "resolution": res_code,
            "_resolution_label": res_lbl,
            "duration": dur,
            "aspect_ratio": aspect,
            "interval": interval,
            "single_prompt": True,
            "prompt": prompt,
            "image_name": Path(img_p).name,
            "local_image_path": str(Path(img_p).resolve()),
            "download_path": rel_dl,
            "points": pts,
        }
        if t.get("seamless_loop_end_frame"):
            payload["end_image_name"] = Path(img_p).name
            payload["end_local_image_path"] = str(Path(img_p).resolve())
        out.append(payload)
    return out


def split_flow_tasks_into_batches(
    flow_tasks: list[dict[str, Any]],
    *,
    max_points_per_batch: int = 50,
    max_tasks_per_batch: int = 8,
) -> list[dict[str, Any]]:
    """
    按账号积分上限（默认 50 分）与单号任务上限自动拆批，兼容 0 积分 Ultra 模型与混选模型。
    """
    batches: list[dict[str, Any]] = []
    cur_tasks: list[dict[str, Any]] = []
    cur_pts = 0
    max_pts = max(0, int(max_points_per_batch or 50))
    max_cnt = max(1, int(max_tasks_per_batch or 8))

    for t in flow_tasks or []:
        tp = int(t.get("points") or 0)
        would_exceed_pts = (max_pts > 0 and cur_tasks and (cur_pts + tp) > max_pts)
        would_exceed_cnt = (len(cur_tasks) >= max_cnt)
        if would_exceed_pts or would_exceed_cnt:
            imgs = list(dict.fromkeys(x["local_image_path"] for x in cur_tasks if x.get("local_image_path")))
            batches.append({
                "batch_index": len(batches) + 1,
                "tasks": cur_tasks,
                "images": imgs,
                "points": cur_pts,
            })
            cur_tasks = []
            cur_pts = 0
        cur_tasks.append(t)
        cur_pts += tp

    if cur_tasks:
        imgs = list(dict.fromkeys(x["local_image_path"] for x in cur_tasks if x.get("local_image_path")))
        batches.append({
            "batch_index": len(batches) + 1,
            "tasks": cur_tasks,
            "images": imgs,
            "points": cur_pts,
        })
    return batches
