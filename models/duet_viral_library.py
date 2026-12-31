# -*- coding: utf-8 -*-
"""
models/duet_viral_library.py — 合拍「原视频库（爆帖素材库）」数据模型与首帧指纹查重引擎。

核心职责：
  1. 在 `<duet_viral_library_dir>/.duet_viral_meta/` 下维护自包含的增量索引 `viral_index.json`、
     有效首帧截图 `frames/<video_id>_1s.jpg` 与前 20 秒逐词转写 `asr/<video_id>.json`。
  2. 提供抗二次压缩与防黑屏开头误杀的「有效首帧抽帧 + 多维视觉相似度比对（默认阈值 95%）」。
  3. 为 AI / MCP 提供极简紧凑索引（含前 20 秒文案摘要、时长、分辨率、首帧路径、历史使用次数），
     支撑根据用户输入标题精准语义匹配原视频，以及直接复用逐词时间戳推导标题卡片结束秒数。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, ImageStat

from services.duet_engine import get_ffmpeg, probe_info

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv"}
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


# ── 首帧视觉指纹与相似度比对 ──────────────────────────────────────────────────

def is_near_solid_frame(img: Image.Image, std_threshold: float = 10.5) -> bool:
    """检测纯黑/纯白淡入等无信息纯色帧，避免不同视频因黑屏开头被误判 95%+ 重复。"""
    gray = img.convert("L").resize((64, 64), Image.Resampling.BILINEAR)
    stddev = ImageStat.Stat(gray).stddev
    return float(stddev[0] if stddev else 0.0) < std_threshold


def compute_dhash_hex(img: Image.Image, hash_size: int = 8) -> str:
    """计算 64-bit 差异感知哈希 (dHash) 十六进制串（抗分辨率/码率变化）。"""
    w = hash_size + 1
    raw = img.convert("L").resize((w, hash_size), Image.Resampling.BILINEAR).tobytes()
    bits = 0
    for y in range(hash_size):
        row_off = y * w
        for x in range(hash_size):
            bits = (bits << 1) | (1 if raw[row_off + x + 1] > raw[row_off + x] else 0)
    return f"{bits:0{(hash_size * hash_size) // 4}x}"


def dhash_similarity(h1: str, h2: str) -> float:
    if not h1 or not h2 or len(h1) != len(h2):
        return 0.0
    try:
        x = int(h1, 16) ^ int(h2, 16)
        dist = x.bit_count()
        total = len(h1) * 4
        return max(0.0, 1.0 - dist / float(total))
    except Exception:
        return 0.0


def _group_hist_bins(hist256: list[int], bins: int) -> list[int]:
    step = 256 // bins
    return [sum(hist256[i * step:(i + 1) * step]) for i in range(bins)]


def compute_hsv_hist(img: Image.Image) -> list[float]:
    """计算轻量 32-bin HSV 归一化色彩直方图（16 H + 8 S + 8 V），用于快速色彩分布核验。"""
    h_ch, s_ch, v_ch = img.convert("HSV").resize((96, 96), Image.Resampling.BILINEAR).split()
    vec = (
        _group_hist_bins(h_ch.histogram(), 16)
        + _group_hist_bins(s_ch.histogram(), 8)
        + _group_hist_bins(v_ch.histogram(), 8)
    )
    total = float(sum(vec))
    if total > 0:
        return [round(float(v) / total, 5) for v in vec]
    return [0.0 for _ in vec]


def hist_intersection(v1: list[float], v2: list[float]) -> float:
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    return float(sum(min(float(a), float(b)) for a, b in zip(v1, v2)))


def compute_image_similarity(img_a: Image.Image, img_b: Image.Image) -> float:
    """
    综合视觉相似度（0.0 ~ 1.0）：
    结合 64-bit dHash、128×128 灰度结构相关性（抗压缩与亮度微漂）与 HSV 直方图交集。
    同视频二次压制/缩放通常 >= 0.96；不同视频通常 < 0.65。
    """
    if is_near_solid_frame(img_a) and is_near_solid_frame(img_b):
        # 两者都是纯黑/纯白无信息画面，绝不按高相似误杀
        return 0.0

    # 1) dHash similarity
    dh_sim = dhash_similarity(compute_dhash_hex(img_a), compute_dhash_hex(img_b))

    # 2) Structural luminance similarity (128x128 normalized cross-correlation + L1)
    ba = img_a.convert("L").resize((128, 128), Image.Resampling.BILINEAR).tobytes()
    bb = img_b.convert("L").resize((128, 128), Image.Resampling.BILINEAR).tobytes()
    n = len(ba)
    if n == 0 or n != len(bb):
        return 0.0
    sum_abs = 0
    sum_a = 0
    sum_b = 0
    for pa, pb in zip(ba, bb):
        sum_abs += abs(pa - pb)
        sum_a += pa
        sum_b += pb
    l1_sim = max(0.0, 1.0 - (sum_abs / float(n)) / 255.0)
    mean_a = sum_a / float(n)
    mean_b = sum_b / float(n)
    num = 0.0
    da2 = 0.0
    db2 = 0.0
    for pa, pb in zip(ba, bb):
        da = pa - mean_a
        db = pb - mean_b
        num += da * db
        da2 += da * da
        db2 += db * db
    denom = math.sqrt(da2) * math.sqrt(db2)
    ncc_sim = max(0.0, num / denom) if denom > 1e-6 else 0.0

    # 3) HSV color histogram intersection
    h_sim = hist_intersection(compute_hsv_hist(img_a), compute_hsv_hist(img_b))

    # Weighted score: structural NCC + L1 + dHash + HSV
    score = 0.42 * ncc_sim + 0.25 * l1_sim + 0.20 * dh_sim + 0.13 * h_sim
    return round(max(0.0, min(1.0, score)), 4)


def extract_effective_frame(
    video_path: str | Path,
    out_jpg: str | Path,
    *,
    preferred_sec: float = 1.0,
    duration_hint: float = 0.0,
) -> tuple[bool, float, str, list[float]]:
    """
    抽取视频第 1 秒（若 1 秒为黑屏/纯色淡入则顺延至首个清晰有效帧）的高清 JPG 缩略图与指纹。
    返回 (ok, sampled_sec, dhash_hex, hsv_hist)。
    """
    vp = str(video_path)
    out_p = Path(out_jpg)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    dur = float(duration_hint or 0.0)
    if dur <= 0:
        dur = float(probe_info(vp).get("duration") or 0.0)

    # Candidate timestamps: start at 1.0s (clamped to video length), fallback to 1.8s / 2.8s / 0.3s if black
    candidates: list[float] = []
    if dur > 0:
        t0 = min(preferred_sec, max(0.0, dur * 0.45)) if dur < preferred_sec + 0.2 else preferred_sec
        candidates.append(round(t0, 2))
        for alt in (1.8, 2.8, 4.0, 0.3, 0.0):
            if alt < max(0.1, dur - 0.1) and round(alt, 2) not in candidates:
                candidates.append(round(alt, 2))
    else:
        candidates = [preferred_sec, 0.2, 0.0]

    best_img: Image.Image | None = None
    best_sec = candidates[0]
    for sec in candidates:
        cmd = [
            get_ffmpeg(), "-hide_banner", "-loglevel", "error",
            "-ss", f"{max(0.0, sec):.3f}", "-i", vp,
            "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-",
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=20, creationflags=_NO_WINDOW)
            if res.returncode != 0 or not res.stdout:
                continue
            from io import BytesIO
            with Image.open(BytesIO(res.stdout)) as raw_im:
                im = ImageOps.exif_transpose(raw_im).convert("RGB")
            if best_img is None:
                best_img = im
                best_sec = sec
            if not is_near_solid_frame(im):
                best_img = im
                best_sec = sec
                break
        except Exception:
            continue

    if best_img is None:
        return False, 0.0, "", []

    save_im = best_img.copy()
    save_im.thumbnail((720, 1280), Image.Resampling.LANCZOS)
    save_im.save(out_p, format="JPEG", quality=86)
    return True, best_sec, compute_dhash_hex(best_img), compute_hsv_hist(best_img)


def extract_opening_title_guess(transcript: str, words: list[dict[str, Any]] | None = None, max_sec: float = 15.0) -> str:
    """从前 20 秒转写与逐词时间戳中截取前 ~15 秒完整开篇句作为初始标题摘要。"""
    if words:
        kept = [str(w.get("word") or w.get("text") or "").strip() for w in words if float(w.get("start") or 0.0) <= max_sec]
        text = " ".join(k for k in kept if k).strip()
    else:
        text = str(transcript or "").strip()
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    # Prefer cutting cleanly at the first strong sentence boundary after >= 25 chars
    m = re.search(r"^(.{20,160}?[.!?。！？])(?:\s|$)", text)
    if m:
        return m.group(1).strip()
    return text[:160].strip()


# ── 原视频库模型 ──────────────────────────────────────────────────────────────

class DuetViralLibraryModel:
    """管理「原视频库」本地索引、首帧指纹查重与前 20 秒文案缓存。"""

    META_DIR_NAME = ".duet_viral_meta"
    INDEX_FILE_NAME = "viral_index.json"

    def __init__(self, root_dir: str | Path = ""):
        self.root_dir: Path | None = Path(str(root_dir).strip()) if str(root_dir or "").strip() else None
        self._items: list[dict[str, Any]] = []
        self._last_load_stat: tuple[int, int] | None = None
        if self.is_configured():
            self.load()

    def set_root_dir(self, root_dir: str | Path) -> None:
        raw = str(root_dir or "").strip()
        self.root_dir = Path(raw) if raw else None
        self._items = []
        self._last_load_stat = None
        if self.is_configured():
            self.load()

    def is_configured(self) -> bool:
        return self.root_dir is not None and bool(str(self.root_dir).strip())

    def _require_root(self) -> Path:
        if not self.is_configured() or self.root_dir is None:
            raise ValueError("尚未配置「🎞️ 合拍原视频库目录」，请先在「⚙️ 统一设置 -> 📁 目录路径」完成配置。")
        return self.root_dir

    @property
    def meta_dir(self) -> Path:
        return self._require_root() / self.META_DIR_NAME

    @property
    def frames_dir(self) -> Path:
        return self.meta_dir / "frames"

    @property
    def asr_dir(self) -> Path:
        return self.meta_dir / "asr"

    @property
    def index_path(self) -> Path:
        return self.meta_dir / self.INDEX_FILE_NAME

    def ensure_initialized(self) -> Path:
        root = self._require_root()
        root.mkdir(parents=True, exist_ok=True)
        self.frames_dir.mkdir(parents=True, exist_ok=True)
        self.asr_dir.mkdir(parents=True, exist_ok=True)
        return root

    def load(self, force: bool = False) -> list[dict[str, Any]]:
        if not self.is_configured():
            self._items = []
            self._last_load_stat = None
            return []
        ip = self.index_path
        if not ip.is_file():
            self._items = []
            self._last_load_stat = None
            return []
        try:
            st = ip.stat()
            sig = (int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), int(st.st_size))
        except OSError:
            sig = None
        if not force and sig is not None and sig == self._last_load_stat:
            return self._items
        try:
            data = json.loads(ip.read_text(encoding="utf-8"))
            items = data.get("videos") if isinstance(data, dict) else data
            self._items = [x for x in (items or []) if isinstance(x, dict)]
            self._last_load_stat = sig
        except Exception:
            self._items = []
            self._last_load_stat = None
        return self._items

    def save(self) -> None:
        self.ensure_initialized()
        payload = {
            "version": 1,
            "updated_at": time.time(),
            "videos": self._items,
        }
        tmp = self.index_path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.replace(tmp, self.index_path)
        except OSError:
            self.index_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.unlink(missing_ok=True)
        try:
            st = self.index_path.stat()
            self._last_load_stat = (int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), int(st.st_size))
        except OSError:
            self._last_load_stat = None

    def list_videos(self, *, query: str = "", asr_status: str = "") -> list[dict[str, Any]]:
        self.load()
        q = str(query or "").strip().lower()
        st_f = str(asr_status or "").strip().lower()
        root = self.root_dir
        out: list[dict[str, Any]] = []
        for it in self._items:
            rel = str(it.get("rel_path") or it.get("filename") or "")
            abs_p = (root / rel) if root else Path(str(it.get("abs_path") or ""))
            if not abs_p.is_file():
                continue
            item = dict(it)
            item["abs_path"] = str(abs_p.resolve())
            fp = str(item.get("frame_rel_path") or "")
            if fp and root and (root / fp).is_file():
                item["frame_abs_path"] = str((root / fp).resolve())
            else:
                item["frame_abs_path"] = ""
            if st_f and str(item.get("asr_status") or "pending").lower() != st_f:
                continue
            if q:
                hay = " ".join([
                    str(item.get("filename") or ""),
                    str(item.get("title_summary") or ""),
                    str(item.get("opening_transcript") or ""),
                    str(item.get("tags") or ""),
                ]).lower()
                if q not in hay:
                    continue
            out.append(item)
        out.sort(key=lambda x: float(x.get("added_at") or 0.0), reverse=True)
        return out

    def get_video(self, video_id_or_name: str) -> dict[str, Any] | None:
        key = str(video_id_or_name or "").strip()
        if not key:
            return None
        for it in self.list_videos():
            if it.get("video_id") == key or it.get("filename") == key or it.get("abs_path") == key:
                # Hydrate opening_words from sidecar ASR JSON if present
                asr_file = self.asr_dir / f"{it['video_id']}.json"
                if asr_file.is_file() and not it.get("opening_words"):
                    try:
                        asr_data = json.loads(asr_file.read_text(encoding="utf-8"))
                        it["opening_words"] = asr_data.get("words") or []
                    except Exception:
                        pass
                return it
        return None

    def find_by_canonical_source(self, canonical_id: str, source_url: str = "") -> dict[str, Any] | None:
        cid = str(canonical_id or "").strip().lower()
        surl = str(source_url or "").strip().lower()
        for it in self.list_videos():
            if cid and str(it.get("source_canonical_id") or "").strip().lower() == cid:
                return it
            if surl and str(it.get("source_url") or "").strip().lower() == surl:
                return it
        return None

    def find_visual_duplicate(
        self,
        probe_img: Image.Image,
        *,
        threshold: float = 0.95,
    ) -> tuple[dict[str, Any] | None, float]:
        """
        将待查重的首帧图像与库中所有原视频有效首帧比对：
        - 先用 dHash + HSV 直方图做高速粗筛（排除明显无关项）
        - 再对候选帧读取磁盘 JPG 做全量结构+色彩精确打分
        返回 (命中的已有原视频条目或 None, 最高相似度 0~1)。
        """
        if is_near_solid_frame(probe_img):
            return None, 0.0
        p_dhash = compute_dhash_hex(probe_img)
        p_hist = compute_hsv_hist(probe_img)
        best_item: dict[str, Any] | None = None
        best_score = 0.0
        for it in self.list_videos():
            # Fast pre-filter: if both dHash and HSV are very far apart, skip disk read
            dh = dhash_similarity(p_dhash, str(it.get("dhash") or ""))
            hs = hist_intersection(p_hist, list(it.get("hsv_hist") or []))
            if dh < 0.72 and hs < 0.72:
                continue
            fp = str(it.get("frame_abs_path") or "")
            if not fp or not os.path.isfile(fp):
                continue
            try:
                with Image.open(fp) as ref_im:
                    score = compute_image_similarity(probe_img, ref_im)
            except Exception:
                continue
            if score > best_score:
                best_score = score
                best_item = it
            if score >= threshold:
                return it, score
        return (best_item if best_score >= threshold else None), best_score

    def upsert_video_file(
        self,
        video_path: str | Path,
        *,
        source_url: str = "",
        source_canonical_id: str = "",
        force_reprobe: bool = False,
    ) -> dict[str, Any]:
        """为原视频库中的某个视频文件建立或刷新索引记录与第 1 秒首帧。"""
        root = self.ensure_initialized()
        vp = Path(video_path).resolve()
        if not vp.is_file():
            raise FileNotFoundError(f"原视频文件不存在: {vp}")
        try:
            rel_path = str(vp.relative_to(root.resolve())).replace("\\", "/")
        except ValueError:
            rel_path = vp.name

        st = vp.stat()
        self.load()
        existing = next(
            (x for x in self._items if str(x.get("rel_path") or "") == rel_path or str(x.get("filename") or "") == vp.name),
            None,
        )
        if (
            existing is not None
            and not force_reprobe
            and int(existing.get("file_size") or 0) == st.st_size
            and int(existing.get("mtime_ns") or 0) == int(getattr(st, "st_mtime_ns", 0))
            and existing.get("frame_rel_path")
            and (root / existing["frame_rel_path"]).is_file()
        ):
            if source_url and not existing.get("source_url"):
                existing["source_url"] = source_url
                existing["source_canonical_id"] = source_canonical_id or existing.get("source_canonical_id", "")
                self.save()
            return dict(existing)

        vid = str(existing.get("video_id")) if existing else f"v_{uuid.uuid4().hex[:10]}"
        info = probe_info(str(vp))
        frame_rel = f"{self.META_DIR_NAME}/frames/{vid}_1s.jpg"
        frame_abs = root / frame_rel
        ok_f, sampled_sec, dhash_hex, hsv_hist = extract_effective_frame(
            vp, frame_abs, preferred_sec=1.0, duration_hint=float(info.get("duration") or 0.0)
        )

        now = time.time()
        rec: dict[str, Any] = dict(existing or {})
        rec.update({
            "video_id": vid,
            "filename": vp.name,
            "rel_path": rel_path,
            "file_size": st.st_size,
            "mtime_ns": int(getattr(st, "st_mtime_ns", 0)),
            "duration": round(float(info.get("duration") or 0.0), 3),
            "width": int(info.get("width") or 0),
            "height": int(info.get("height") or 0),
            "fps": float(info.get("fps") or 30.0),
            "has_audio": bool(info.get("has_audio", False)),
            "frame_rel_path": frame_rel if ok_f else "",
            "frame_sec": round(sampled_sec, 2),
            "dhash": dhash_hex,
            "hsv_hist": hsv_hist,
            "source_url": source_url or str(rec.get("source_url") or ""),
            "source_canonical_id": source_canonical_id or str(rec.get("source_canonical_id") or ""),
            "opening_transcript": str(rec.get("opening_transcript") or ""),
            "title_summary": str(rec.get("title_summary") or ""),
            "asr_status": rec.get("asr_status") or ("pending" if info.get("has_audio") else "no_audio"),
            "asr_language": str(rec.get("asr_language") or ""),
            "asr_error": str(rec.get("asr_error") or ""),
            "use_count": int(rec.get("use_count") or 0),
            "added_at": float(rec.get("added_at") or now),
            "updated_at": now,
        })
        if existing is None:
            self._items.append(rec)
        else:
            existing.clear()
            existing.update(rec)
        self.save()
        out = dict(rec)
        out["abs_path"] = str(vp)
        out["frame_abs_path"] = str(frame_abs.resolve()) if ok_f else ""
        return out

    def save_opening_asr(
        self,
        video_id: str,
        *,
        transcript: str,
        words: list[dict[str, Any]],
        language: str = "",
        title_summary: str = "",
        status: str = "done",
        error: str = "",
    ) -> dict[str, Any] | None:
        self.ensure_initialized()
        self.load()
        target = next((x for x in self._items if x.get("video_id") == video_id), None)
        if target is None:
            return None
        clean_text = str(transcript or "").strip()
        summary = str(title_summary or "").strip() or extract_opening_title_guess(clean_text, words, max_sec=15.0)
        target["opening_transcript"] = clean_text
        if summary and (not target.get("title_summary") or status == "done"):
            target["title_summary"] = summary
        target["asr_status"] = status
        target["asr_language"] = str(language or "")
        target["asr_error"] = str(error or "")
        target["updated_at"] = time.time()

        # Persist full word-level timestamps in sidecar file to keep viral_index.json super fast
        asr_file = self.asr_dir / f"{video_id}.json"
        asr_payload = {
            "video_id": video_id,
            "transcript": clean_text,
            "title_summary": target["title_summary"],
            "language": language,
            "words": list(words or []),
            "updated_at": target["updated_at"],
        }
        asr_file.write_text(json.dumps(asr_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        self.save()
        return dict(target)

    def update_title_summary(self, video_id: str, title_summary: str) -> bool:
        self.load()
        target = next((x for x in self._items if x.get("video_id") == video_id), None)
        if target is None:
            return False
        target["title_summary"] = str(title_summary or "").strip()
        target["updated_at"] = time.time()
        self.save()
        return True

    def increment_use_count(self, video_ids: list[str]) -> None:
        if not video_ids:
            return
        self.load()
        changed = False
        for vid in video_ids:
            target = next((x for x in self._items if x.get("video_id") == vid), None)
            if target is not None:
                target["use_count"] = int(target.get("use_count") or 0) + 1
                changed = True
        if changed:
            self.save()

    def remove_video(self, video_id: str, *, delete_file: bool = False) -> bool:
        self.load()
        target = next((x for x in self._items if x.get("video_id") == video_id), None)
        if target is None:
            return False
        root = self.root_dir
        if delete_file and root:
            vp = root / str(target.get("rel_path") or "")
            if vp.is_file():
                try:
                    vp.unlink()
                except OSError:
                    pass
        if root and target.get("frame_rel_path"):
            (root / target["frame_rel_path"]).unlink(missing_ok=True)
        (self.asr_dir / f"{video_id}.json").unlink(missing_ok=True)
        self._items = [x for x in self._items if x.get("video_id") != video_id]
        self.save()
        return True

    def scan_folder(self, *, progress_cb=None) -> dict[str, Any]:
        """扫描原视频库根目录，增量入库新增视频并剔除磁盘上已不存在的陈旧记录。"""
        root = self.ensure_initialized()
        self.load()
        found_files: list[Path] = []
        for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_file() and entry.suffix.lower() in VIDEO_EXTS:
                found_files.append(entry)

        existing_rels = {str(x.get("rel_path") or "") for x in self._items}
        added = 0
        kept_rels = set()
        total = len(found_files)
        for i, vf in enumerate(found_files):
            rel = vf.name
            kept_rels.add(rel)
            is_new = rel not in existing_rels
            if progress_cb:
                progress_cb(i + 1, total, f"扫描原视频 ({i + 1}/{total}): {vf.name}")
            self.upsert_video_file(vf)
            if is_new:
                added += 1

        # Prune missing files from index
        self.load()
        before_cnt = len(self._items)
        self._items = [x for x in self._items if (root / str(x.get("rel_path") or "")).is_file()]
        pruned = before_cnt - len(self._items)
        if pruned > 0:
            self.save()
        return {"total": len(self._items), "added": added, "pruned": pruned}

    def build_ai_compact_index(self, *, query: str = "", limit: int = 300) -> list[dict[str, Any]]:
        """供 AGY CLI / MCP 使用的紧凑原视频清单（不含大体积逐词数组）。"""
        videos = self.list_videos(query=query)[:limit]
        return [
            {
                "video_id": v["video_id"],
                "filename": v["filename"],
                "abs_path": v["abs_path"],
                "duration": v["duration"],
                "resolution": f"{v['width']}x{v['height']}",
                "has_audio": v["has_audio"],
                "frame_abs_path": v["frame_abs_path"],
                "title_summary": v.get("title_summary") or "",
                "opening_transcript": (v.get("opening_transcript") or "")[:360],
                "asr_status": v.get("asr_status") or "pending",
                "use_count": int(v.get("use_count") or 0),
            }
            for v in videos
        ]
