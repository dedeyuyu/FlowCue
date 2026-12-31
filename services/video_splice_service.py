# -*- coding: utf-8 -*-
"""
Video splicing, breath-trimmed clip caching, and synchronized SRT export service for FlowCue.
Implements VideoKit's SHA-256 per-clip cut cache + FFmpeg seamless concatenation +
anti-flicker SRT subtitle generation + Batch Reels project manifest output.
Supports both single-task splicing and multi-task batch splicing + one-click send to Batch Reels.
"""
import os
import re
import sys
import json
import time
import uuid
import shutil
import difflib
import hashlib
import tempfile
import threading
import subprocess
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
if os.environ.get("FLOWCUE_HEADLESS") == "1" and "PyQt6" not in sys.modules:
    class QThread:  # type: ignore[no-redef]
        def __init__(self, parent=None):
            pass
    def pyqtSignal(*_args, **_kwargs):  # type: ignore[no-redef]
        return None
else:
    from PyQt6.QtCore import QThread, pyqtSignal

from services.ffmpeg_helper import FFmpegHelper, _SUBPROCESS_FLAGS


class VideoSpliceService:
    """Trims video segments using [cut_in, cut_out], caches each trimmed clip by SHA-256,
    concatenates into a final MP4, and generates synchronized SRT subtitles.
    """

    @staticmethod
    def _format_srt_timestamp(ms: int) -> str:
        ms = max(0, int(ms))
        hours = ms // 3600000
        ms %= 3600000
        minutes = ms // 60000
        ms %= 60000
        seconds = ms // 1000
        millis = ms % 1000
        return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"

    @staticmethod
    def write_srt_file(srt_items: list, srt_path: Path):
        """Writes sorted, anti-flicker SRT cues to disk."""
        if not srt_items:
            return
        items = sorted(srt_items, key=lambda x: x["start_ms"])
        # Anti-flicker overlap elimination (learned from VideoKit autoEdit.js)
        for i in range(1, len(items)):
            if items[i]["start_ms"] < items[i - 1]["end_ms"]:
                items[i - 1]["end_ms"] = items[i]["start_ms"]
                if items[i - 1]["end_ms"] <= items[i - 1]["start_ms"]:
                    items[i - 1]["end_ms"] = items[i - 1]["start_ms"] + 50
                    items[i]["start_ms"] = items[i - 1]["end_ms"]
                    if items[i]["end_ms"] <= items[i]["start_ms"]:
                        items[i]["end_ms"] = items[i]["start_ms"] + 50

        lines = []
        for idx, cue in enumerate(items, start=1):
            start_str = VideoSpliceService._format_srt_timestamp(cue["start_ms"])
            end_str = VideoSpliceService._format_srt_timestamp(cue["end_ms"])
            text = str(cue.get("text", "")).strip()
            if not text:
                continue
            lines.append(f"{idx}\n{start_str} --> {end_str}\n{text}\n")

        srt_path.parent.mkdir(parents=True, exist_ok=True)
        with open(srt_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))

    @staticmethod
    def parse_custom_srt_lines(custom_srt_text: str) -> list[str]:
        """将用户提供的自定义断行文本解析为非空字幕行列表（自动忽略空行、/// 分隔符以及 accidentally 粘贴的 SRT 时间轴行）。"""
        raw = str(custom_srt_text or "").strip()
        if not raw:
            return []
        raw_lines = [ln.strip() for ln in re.split(r"\r?\n|///", raw)]
        ts_re = re.compile(r"^\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3}\s*-->\s*\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3}")
        cleaned = []
        n = len(raw_lines)
        for i, ln in enumerate(raw_lines):
            if not ln:
                continue
            if ts_re.match(ln):
                continue
            # 若下一行是 SRT 时间戳行，且当前行是纯数字序号，则跳过该 SRT 序号行
            if ln.isdigit() and (i + 1 < n) and ts_re.match(raw_lines[i + 1]):
                continue
            cleaned.append(ln)
        return cleaned

    @staticmethod
    def _normalize_align_token(token: str) -> str:
        """归一化单词以用于断行文本与逐词时间轴对齐（去除重音符号、标点，并统一数字与西语/英语数字词）。"""
        t = str(token or "").strip().lower()
        if not t:
            return ""
        t = unicodedata.normalize("NFD", t)
        t = "".join(ch for ch in t if unicodedata.category(ch) != "Mn")
        t = re.sub(r"[^\w]+", "", t, flags=re.UNICODE)
        if not t:
            return ""
        try:
            from services.speech_extractor import SpeechExtractor
            norm_fn = getattr(SpeechExtractor, "normalize_number_token", None)
            if callable(norm_fn):
                t = norm_fn(t)
        except Exception:
            pass
        return t

    @classmethod
    def _tokenize_for_align(cls, text: str) -> list[str]:
        raw_toks = re.findall(r"[\w']+", str(text or ""), flags=re.UNICODE)
        out = [cls._normalize_align_token(t) for t in raw_toks]
        return [t for t in out if t]

    @classmethod
    def _synthesize_words_for_span(cls, text: str, start_sec: float, end_sec: float) -> list[dict]:
        """当某一段缺少语音识别逐词时间戳时，按字符比例在该段 [start_sec, end_sec] 内生成虚拟逐词时间轴。"""
        raw_words = [w.strip() for w in re.findall(r"\S+", str(text or "")) if w.strip()]
        if not raw_words:
            return []
        dur = max(0.05, float(end_sec) - float(start_sec))
        weights = [max(1, len(cls._normalize_align_token(w)) or len(w)) for w in raw_words]
        total_w = sum(weights) or len(raw_words)
        cursor = float(start_sec)
        synth = []
        for idx, (w_str, weight) in enumerate(zip(raw_words, weights)):
            w_dur = dur * (weight / total_w)
            w_end = float(end_sec) if idx == len(raw_words) - 1 else (cursor + w_dur)
            synth.append({
                "word": w_str,
                "start": round(cursor, 3),
                "end": round(max(cursor + 0.01, w_end), 3),
            })
            cursor = w_end
        return synth

    @classmethod
    def build_custom_srt_items(
        cls,
        custom_srt_text: str,
        timeline_words: list,
        default_srt_items: list,
        total_dur_ms: int,
    ) -> list[dict]:
        """根据用户提供的自定义断行文本 (custom_srt_text) 与全片逐词时间轴 (timeline_words)，
        精确对齐生成最终 SRT 字幕条目列表 [{"start_ms": int, "end_ms": int, "text": str}, ...]。
        """
        custom_lines = cls.parse_custom_srt_lines(custom_srt_text)
        if not custom_lines:
            return default_srt_items

        # 准备可用于对齐的完整逐词时间轴
        effective_words = [
            w for w in (timeline_words or [])
            if isinstance(w, dict) and str(w.get("word", "")).strip()
        ]
        if not effective_words and default_srt_items:
            for item in default_srt_items:
                s_sec = max(0.0, float(item.get("start_ms", 0)) / 1000.0)
                e_sec = max(s_sec + 0.05, float(item.get("end_ms", 0)) / 1000.0)
                effective_words.extend(cls._synthesize_words_for_span(item.get("text", ""), s_sec, e_sec))

        total_dur_ms = max(100, int(total_dur_ms or 0))
        if not effective_words:
            # 极端兜底：既无逐词时间轴也无默认分段时，按各行字符数均分总时长
            weights = [max(1, len(ln)) for ln in custom_lines]
            total_w = sum(weights) or len(custom_lines)
            cursor_ms = 0
            fallback_items = []
            for idx, (ln, weight) in enumerate(zip(custom_lines, weights)):
                span_ms = max(60, int(round(total_dur_ms * (weight / total_w))))
                end_ms = total_dur_ms if idx == len(custom_lines) - 1 else min(total_dur_ms, cursor_ms + span_ms)
                fallback_items.append({
                    "start_ms": cursor_ms,
                    "end_ms": max(cursor_ms + 50, end_ms),
                    "text": ln,
                })
                cursor_ms = end_ms
            return fallback_items

        # 1. 将每行自定义断行文本拆分为归一化 token，并记录每个 token 所属行号
        line_token_Ranges = []
        flat_custom_tokens = []
        for li, ln in enumerate(custom_lines):
            toks = cls._tokenize_for_align(ln)
            if not toks:
                toks = [cls._normalize_align_token(ln) or f"_line_{li}"]
            start_ci = len(flat_custom_tokens)
            flat_custom_tokens.extend(toks)
            end_ci = len(flat_custom_tokens) - 1
            line_token_Ranges.append((start_ci, end_ci))

        word_norm_tokens = [
            cls._normalize_align_token(w.get("word", "")) or f"_w_{wi}"
            for wi, w in enumerate(effective_words)
        ]

        M = len(flat_custom_tokens)
        N = len(word_norm_tokens)
        c_to_w_span = [None] * M

        matcher = difflib.SequenceMatcher(None, flat_custom_tokens, word_norm_tokens, autojunk=False)
        blocks = matcher.get_matching_blocks()

        prev_c = 0
        prev_w = 0
        for ci, wi, size in blocks:
            # 先对锚点块之间的未匹配区间做单调比例映射（含模糊相似度微调）
            c_gap = ci - prev_c
            w_gap = wi - prev_w
            if c_gap > 0:
                if w_gap > 0:
                    for k in range(c_gap):
                        w0 = prev_w + int(k * w_gap / c_gap)
                        w1 = prev_w + max(int(k * w_gap / c_gap), int((k + 1) * w_gap / c_gap) - 1)
                        w0 = min(max(0, w0), N - 1)
                        w1 = min(max(w0, w1), N - 1)
                        c_to_w_span[prev_c + k] = (w0, w1)
                else:
                    bound_w = min(max(0, prev_w if prev_w < N else N - 1), N - 1)
                    for k in range(c_gap):
                        c_to_w_span[prev_c + k] = (bound_w, bound_w)

            # 精确匹配块直接一一对应
            for k in range(size):
                c_to_w_span[ci + k] = (wi + k, wi + k)

            prev_c = ci + size
            prev_w = wi + size

        # 2. 汇总每行自定义断行文本的起止时间戳 (start_ms, end_ms)
        raw_cues = []
        for li, (c_start, c_end) in enumerate(line_token_Ranges):
            spans = [c_to_w_span[c] for c in range(c_start, c_end + 1) if c_to_w_span[c] is not None]
            if spans:
                w_first = min(s[0] for s in spans)
                w_last = max(s[1] for s in spans)
            else:
                w_first = min(N - 1, int(li * N / max(1, len(custom_lines))))
                w_last = w_first

            s_ms = int(round(float(effective_words[w_first].get("start", 0.0)) * 1000))
            e_ms = int(round(float(effective_words[w_last].get("end", 0.0)) * 1000))
            s_ms = max(0, min(total_dur_ms - 50, s_ms))
            e_ms = max(s_ms + 50, min(total_dur_ms, e_ms))
            raw_cues.append({
                "start_ms": s_ms,
                "end_ms": e_ms,
                "text": custom_lines[li],
                "_w_first": w_first,
                "_w_last": w_last,
            })

        # 3. 若连续多行落入同一时间窗口（例如某行单词在语音识别中被漏读），按字符长度平滑拆分该窗口
        i = 0
        L = len(raw_cues)
        while i < L:
            j = i + 1
            while j < L and raw_cues[j]["start_ms"] < raw_cues[j - 1]["end_ms"] and (
                raw_cues[j]["_w_first"] <= raw_cues[j - 1]["_w_last"]
            ):
                j += 1
            if j - i > 1:
                win_start = raw_cues[i]["start_ms"]
                win_end = max(c["end_ms"] for c in raw_cues[i:j])
                if win_end <= win_start + (j - i) * 50:
                    next_limit = raw_cues[j]["start_ms"] if j < L else total_dur_ms
                    win_end = max(win_start + (j - i) * 60, min(total_dur_ms, next_limit))
                span = max((j - i) * 50, win_end - win_start)
                weights = [max(1, len(raw_cues[k]["text"])) for k in range(i, j)]
                tot_w = sum(weights) or (j - i)
                cur = win_start
                for idx_k, k in enumerate(range(i, j)):
                    part = int(round(span * (weights[idx_k] / tot_w)))
                    nxt = win_end if k == j - 1 else min(win_end, cur + max(50, part))
                    raw_cues[k]["start_ms"] = cur
                    raw_cues[k]["end_ms"] = max(cur + 50, nxt)
                    cur = raw_cues[k]["end_ms"]
            i = j

        return [
            {
                "start_ms": c["start_ms"],
                "end_ms": c["end_ms"],
                "text": c["text"],
            }
            for c in raw_cues
        ]

    @staticmethod
    def _link_or_copy_clip(src: Path, dst: Path):
        """Creates an instant zero-I/O NTFS hardlink on same volume; falls back to shutil.copy2."""
        src = Path(src)
        dst = Path(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            if dst.exists():
                try:
                    if os.path.samefile(str(src), str(dst)):
                        return
                except Exception:
                    pass
                dst.unlink()
            os.link(str(src), str(dst))
            return
        except Exception:
            pass
        shutil.copy2(str(src), str(dst))

    @staticmethod
    def compute_clip_cache_signature(
        video_path: Path,
        cut_in: float,
        cut_out: float,
        target_width: int,
        target_height: int,
        fps: float,
        encoder: str = "libx264",
    ) -> str:
        stat = video_path.stat()
        enc_norm = str(encoder or "libx264").strip().lower()
        payload = {
            "v": 2 if enc_norm != "libx264" else 1,
            "path": str(video_path.resolve()),
            "size": stat.st_size,
            "mtime": int(stat.st_mtime),
            "in": round(float(cut_in), 3),
            "out": round(float(cut_out), 3),
            "w": int(target_width),
            "h": int(target_height),
            "fps": round(float(fps), 2),
        }
        if enc_norm != "libx264":
            payload["enc"] = enc_norm
        raw = json.dumps(payload, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    @classmethod
    def make_safe_output_stem(cls, proj_name: str, max_chars: int = 60) -> str:
        """Builds a short, Windows-safe merged output stem (<= max_chars including '_成片')."""
        raw = str(proj_name or "").strip() or "merged_output"
        # Strip illegal Windows filename characters
        raw = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw)
        # Preserve trailing -flow / _flow tag if present, then strip appended URL tails like _httpswww...
        tail_tag = ""
        m_tag = re.search(r"([-_]flow)$", raw, flags=re.IGNORECASE)
        if m_tag:
            tail_tag = m_tag.group(1)
            raw_no_tag = raw[: m_tag.start()]
        else:
            raw_no_tag = raw
        raw_no_tag = re.sub(r"[-_]?https?(?:www\.)?[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+$", "", raw_no_tag, flags=re.IGNORECASE)
        raw_no_tag = raw_no_tag.strip(" _-.") or "merged_output"

        suffix = "_成片"
        limit = max(12, int(max_chars or 60))
        body_budget = max(6, limit - len(suffix) - len(tail_tag))
        body = raw_no_tag[:body_budget].rstrip(" _-.") if len(raw_no_tag) > body_budget else raw_no_tag
        if not body:
            body = "merged"
        stem = f"{body}{tail_tag}{suffix}"
        if len(stem) > limit:
            stem = f"{body[: max(1, limit - len(suffix))]}{suffix}"
        return stem

    @classmethod
    def resolve_manifest_path(cls, merged_dir: Path, output_video_path: Path = None, proj_name: str = "") -> Path | None:
        """Finds 处理片段清单.json across both new short '_工程' dir and legacy '<name>-工程' dirs."""
        m_dir = Path(merged_dir)
        candidates: list[Path] = [
            m_dir / "_工程" / "处理片段" / "处理片段清单.json",
        ]
        if output_video_path is not None:
            out_stem = Path(output_video_path).stem
            candidates.append(m_dir / f"{out_stem}-工程" / "处理片段" / "处理片段清单.json")
        p_name = str(proj_name or "").strip()
        if p_name:
            candidates.append(m_dir / f"{p_name}_成片-工程" / "处理片段" / "处理片段清单.json")
            candidates.append(m_dir / f"{p_name}-工程" / "处理片段" / "处理片段清单.json")
        seen: set[str] = set()
        for cand in candidates:
            key = str(cand)
            if key in seen:
                continue
            seen.add(key)
            if cand.is_file():
                return cand
        return None

    @classmethod
    def _build_clip_vf_filter(
        cls,
        target_width: int,
        target_height: int,
        fps_int: int,
        src_width: int = 0,
        src_height: int = 0,
        src_fps: float = 0.0,
    ) -> str:
        """Skips redundant software scale/pad/fps resampling when source already matches target specs."""
        same_size = (
            int(src_width or 0) == int(target_width)
            and int(src_height or 0) == int(target_height)
            and int(target_width) % 2 == 0
            and int(target_height) % 2 == 0
        )
        same_fps = bool(src_fps and abs(float(src_fps) - float(fps_int)) <= 0.15)
        parts = ["setpts=PTS-STARTPTS"]
        if not same_size:
            parts.append(
                f"scale={target_width}:{target_height}:force_original_aspect_ratio=decrease,"
                f"pad={target_width}:{target_height}:(ow-iw)/2:(oh-ih)/2:black"
            )
        if not same_fps:
            parts.append(f"fps={fps_int}")
        parts.append("setsar=1")
        return ",".join(parts)

    @classmethod
    def trim_single_clip(
        cls,
        video_path: Path,
        cut_in: float,
        cut_out: float,
        out_clip_path: Path,
        target_width: int,
        target_height: int,
        fps: float = 30.0,
        has_audio: bool = True,
        is_cancelled_cb=None,
        src_width: int = 0,
        src_height: int = 0,
        src_fps: float = 0.0,
        encoder: str = None,
        ffmpeg_threads: int = 0,
        used_encoder_out: list = None,
    ) -> bool:
        """Trims a single clip to [cut_in, cut_out] and normalizes video/audio streams for seamless concat.

        Uses auto-detected hardware H.264 encoder (Intel QSV / Windows MF / NVENC / AMF) with
        automatic CPU `libx264 -preset veryfast` fallback, skips redundant scale/pad/fps filters
        when source already matches target dimensions/fps, and atomically moves temp files into place.
        """
        ffmpeg_bin = FFmpegHelper.get_ffmpeg_path()
        out_clip_path = Path(out_clip_path)
        out_clip_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_clip_path = out_clip_path.with_name(
            f"{out_clip_path.stem[:16]}.p{uuid.uuid4().hex[:6]}{out_clip_path.suffix}"
        )

        cut_in = max(0.0, float(cut_in))
        cut_out = max(cut_in + 0.1, float(cut_out))
        fps_int = int(round(fps)) if fps > 0 else 30
        target_width = max(2, int(target_width) - (int(target_width) % 2))
        target_height = max(2, int(target_height) - (int(target_height) % 2))

        vf_chain = cls._build_clip_vf_filter(
            target_width=target_width,
            target_height=target_height,
            fps_int=fps_int,
            src_width=src_width,
            src_height=src_height,
            src_fps=src_fps,
        )

        def _build_cmd(enc_name: str, force_cpu: bool = False) -> tuple[str, list[str]]:
            resolved_enc, enc_args = FFmpegHelper.build_h264_encode_args(
                enc_name,
                threads=ffmpeg_threads,
                force_cpu=force_cpu,
                cpu_preset="veryfast",
                crf=18,
            )
            cmd = [
                ffmpeg_bin,
                "-y", "-v", "error",
                "-ss", f"{cut_in:.3f}",
                "-to", f"{cut_out:.3f}",
                "-i", str(video_path),
            ]
            if has_audio:
                filter_complex = (
                    f"[0:v]{vf_chain}[v];"
                    f"[0:a]asetpts=PTS-STARTPTS,aformat=sample_rates=48000:channel_layouts=stereo[a]"
                )
            else:
                cmd.extend(["-f", "lavfi", "-i", "anullsrc=cl=stereo:r=48000"])
                filter_complex = (
                    f"[0:v]{vf_chain}[v];"
                    f"[1:a]asetpts=PTS-STARTPTS,aformat=sample_rates=48000:channel_layouts=stereo[a]"
                )

            cmd.extend([
                "-filter_complex", filter_complex,
                "-map", "[v]", "-map", "[a]",
                *enc_args,
                "-video_track_timescale", "90000",
                "-c:a", "aac", "-b:a", "192k",
                "-avoid_negative_ts", "make_zero",
                "-shortest",
                str(tmp_clip_path),
            ])
            return resolved_enc, cmd

        preferred_enc = str(encoder or "").strip().lower() or FFmpegHelper.get_preferred_h264_encoder()
        attempts = [(preferred_enc, preferred_enc == "libx264")]
        if preferred_enc != "libx264":
            attempts.append(("libx264", True))

        try:
            for attempt_enc, is_cpu in attempts:
                if tmp_clip_path.exists():
                    try:
                        tmp_clip_path.unlink()
                    except Exception:
                        pass
                resolved_enc, cmd = _build_cmd(attempt_enc, force_cpu=is_cpu)
                returncode, _out, _err, was_cancelled = FFmpegHelper.run_cancellable(
                    cmd, timeout=300, is_cancelled_cb=is_cancelled_cb,
                )
                if was_cancelled:
                    return False
                if returncode == 0 and tmp_clip_path.exists() and tmp_clip_path.stat().st_size > 512:
                    os.replace(str(tmp_clip_path), str(out_clip_path))
                    if isinstance(used_encoder_out, list):
                        used_encoder_out.append(resolved_enc)
                    return out_clip_path.exists() and out_clip_path.stat().st_size > 512
                if not is_cpu and FFmpegHelper.is_hardware_encoder(resolved_enc):
                    # Hardware encoder hiccuped on this clip -> seamlessly fall back to CPU libx264 veryfast
                    continue
            return False
        except Exception:
            return False
        finally:
            try:
                if tmp_clip_path.exists():
                    tmp_clip_path.unlink()
            except Exception:
                pass

    @classmethod
    def _compute_clip_parallelism(cls, total_clips: int, encoder: str, requested_workers: int = 0) -> tuple[int, int]:
        """Chooses optimal (clip_workers, ffmpeg_threads_per_proc) for mini-PC / desktop CPUs & iGPUs."""
        cpu_cnt = max(2, int(os.cpu_count() or 8))
        if requested_workers and int(requested_workers) > 0:
            w = max(1, min(int(requested_workers), max(1, total_clips)))
        elif FFmpegHelper.is_hardware_encoder(encoder):
            # Intel 12th-Gen QSV / Windows MF dual media engines thrive at 3 parallel encodes without CPU throttling
            w = min(3, max(1, total_clips))
        else:
            w = min(4, max(1, cpu_cnt // 4), max(1, total_clips))
        threads_per_proc = max(2, min(6, cpu_cnt // max(1, w)))
        return w, threads_per_proc

    @classmethod
    def splice_single_project_plan(
        cls,
        segments_plan: list,
        output_video_path: Path,
        project_path: Path = None,
        progress_cb=None,
        is_cancelled_cb=None,
        clip_workers: int = 0,
        ffmpeg_threads: int = 0,
    ) -> tuple[bool, dict]:
        """Executes parallel clip trim + SHA-256 cache reuse + hardlink staging + FFmpeg concat + SRT & manifest export."""
        def _emit_prog(pct: int, msg: str):
            if callable(progress_cb):
                progress_cb(pct, msg)

        def _cancelled() -> bool:
            return bool(callable(is_cancelled_cb) and is_cancelled_cb())

        try:
            output_video_path = Path(output_video_path)
            total = len(segments_plan)
            if total == 0:
                return False, {"error": "没有可合并的视频片段"}

            _emit_prog(2, "正在检测首个视频分辨率、帧率与硬件编码器...")
            first_path = Path(segments_plan[0]["video_path"])
            first_info = FFmpegHelper.get_media_info(first_path)
            target_w = first_info.get("width", 1080) or 1080
            target_h = first_info.get("height", 1920) or 1920
            target_w = max(2, int(target_w) - (int(target_w) % 2))
            target_h = max(2, int(target_h) - (int(target_h) % 2))
            fps = first_info.get("fps", 30.0) or 30.0

            preferred_enc = FFmpegHelper.get_preferred_h264_encoder()
            eff_workers, auto_threads = cls._compute_clip_parallelism(total, preferred_enc, requested_workers=clip_workers)
            eff_threads = int(ffmpeg_threads) if int(ffmpeg_threads or 0) > 0 else auto_threads
            enc_desc = FFmpegHelper.describe_encoder(preferred_enc)
            _emit_prog(4, f"⚡ 编码引擎: {enc_desc}（{eff_workers} 路并行裁切）")

            eng_dir = output_video_path.parent / "_工程"
            processed_clips_dir = eng_dir / "处理片段"
            cut_cache_dir = eng_dir / "裁切缓存"
            processed_clips_dir.mkdir(parents=True, exist_ok=True)
            cut_cache_dir.mkdir(parents=True, exist_ok=True)

            # Validate all source paths upfront before launching parallel workers
            for idx, item in enumerate(segments_plan):
                seq_num = item.get("seq_num", idx + 1)
                seg_label = str(item.get("seg_label") or f"{int(seq_num):02d}")
                vp = Path(item["video_path"])
                if not vp.exists():
                    return False, {"error": f"第 {seg_label} 段视频不存在: {vp.name}"}

            prog_lock = threading.Lock()
            completed_clips = [0]

            def _process_one_clip(idx: int, item: dict) -> dict:
                if _cancelled():
                    return {"ok": False, "cancelled": True, "error": "用户已取消合并任务"}

                seq_num = item.get("seq_num", idx + 1)
                seg_label = str(item.get("seg_label") or f"{int(seq_num):02d}")
                vp = Path(item["video_path"])
                media_info = first_info if (idx == 0 and vp == first_path) else FFmpegHelper.get_media_info(vp)
                vid_dur = float(item.get("video_duration", 0.0) or media_info.get("duration", 0.0) or 5.0)
                cut_in = max(0.0, float(item.get("cut_in", 0.0) or 0.0))
                cut_out = float(item.get("cut_out", 0.0) or 0.0)
                if cut_out <= cut_in + 0.05:
                    cut_out = vid_dur if vid_dur > cut_in else (cut_in + 5.0)
                if vid_dur > 0:
                    cut_out = min(vid_dur, cut_out)

                sig = cls.compute_clip_cache_signature(
                    vp, cut_in, cut_out, target_w, target_h, fps, encoder=preferred_enc
                )
                cached_clip_path = cut_cache_dir / f"{sig}.mp4"
                reused_cache = False
                used_enc_holder = []

                if cached_clip_path.exists() and cached_clip_path.stat().st_size > 512:
                    reused_cache = True
                    used_enc_holder.append(preferred_enc)
                else:
                    ok = cls.trim_single_clip(
                        video_path=vp,
                        cut_in=cut_in,
                        cut_out=cut_out,
                        out_clip_path=cached_clip_path,
                        target_width=target_w,
                        target_height=target_h,
                        fps=fps,
                        has_audio=media_info.get("has_audio", True),
                        is_cancelled_cb=is_cancelled_cb,
                        src_width=media_info.get("width", 0),
                        src_height=media_info.get("height", 0),
                        src_fps=media_info.get("fps", 0.0),
                        encoder=preferred_enc,
                        ffmpeg_threads=eff_threads,
                        used_encoder_out=used_enc_holder,
                    )
                    if not ok:
                        if _cancelled():
                            return {"ok": False, "cancelled": True, "error": "用户已取消合并任务"}
                        return {"ok": False, "cancelled": False, "error": f"第 {seg_label} 段视频 FFmpeg 裁切失败: {vp.name}"}

                proc_name = f"{idx + 1:03d}_{vp.stem}_{cut_in:.2f}-{cut_out:.2f}.mp4"
                proc_path = processed_clips_dir / proc_name
                cls._link_or_copy_clip(cached_clip_path, proc_path)

                actual_cut_dur = FFmpegHelper.get_media_duration(proc_path)
                if actual_cut_dur <= 0:
                    actual_cut_dur = max(0.1, cut_out - cut_in)

                with prog_lock:
                    completed_clips[0] += 1
                    done_n = completed_clips[0]
                    pct = 5 + int((done_n / total) * 75)
                    tag = "⚡ 复用裁切缓存" if reused_cache else "✂️ 已完成裁切"
                    _emit_prog(pct, f"{tag} ({done_n}/{total}): 第 {seg_label} 段 [{cut_in:.2f}s ~ {cut_out:.2f}s]")

                return {
                    "ok": True,
                    "idx": idx,
                    "seq_num": seq_num,
                    "vp": vp,
                    "cut_in": cut_in,
                    "cut_out": cut_out,
                    "sig": sig,
                    "reused_cache": reused_cache,
                    "proc_path": proc_path,
                    "actual_cut_dur": actual_cut_dur,
                    "used_encoder": used_enc_holder[0] if used_enc_holder else preferred_enc,
                    "item": item,
                }

            clip_results_by_idx = {}
            if eff_workers <= 1 or total <= 1:
                for idx, item in enumerate(segments_plan):
                    res_clip = _process_one_clip(idx, item)
                    if not res_clip.get("ok"):
                        return False, {"error": res_clip.get("error") or "裁切失败"}
                    clip_results_by_idx[idx] = res_clip
            else:
                clip_exec = ThreadPoolExecutor(max_workers=eff_workers)
                first_error = None
                try:
                    fut_map = {
                        clip_exec.submit(_process_one_clip, idx, item): idx
                        for idx, item in enumerate(segments_plan)
                    }
                    for fut in as_completed(fut_map):
                        if fut.cancelled():
                            continue
                        idx_k = fut_map[fut]
                        try:
                            res_clip = fut.result()
                        except Exception as exc:
                            res_clip = {"ok": False, "error": f"第 {idx_k + 1} 段裁切异常: {exc}"}
                        if not res_clip.get("ok"):
                            if first_error is None:
                                first_error = res_clip.get("error") or "裁切失败"
                            for other_f in fut_map:
                                other_f.cancel()
                        else:
                            clip_results_by_idx[idx_k] = res_clip
                finally:
                    try:
                        clip_exec.shutdown(wait=True, cancel_futures=True)
                    except TypeError:
                        clip_exec.shutdown(wait=True)
                if first_error is not None:
                    return False, {"error": first_error}

            trimmed_files = []
            processed_manifest_clips = []
            srt_items = []
            merged_words = []
            alignment_words = []
            timeline_cursor_ms = 0
            cache_hits = 0
            used_encoders = set()

            for idx in range(total):
                if _cancelled():
                    return False, {"error": "用户已取消合并任务"}
                cr = clip_results_by_idx[idx]
                item = cr["item"]
                seq_num = cr["seq_num"]
                vp = cr["vp"]
                cut_in = cr["cut_in"]
                cut_out = cr["cut_out"]
                sig = cr["sig"]
                reused_cache = cr["reused_cache"]
                proc_path = cr["proc_path"]
                actual_cut_dur = cr["actual_cut_dur"]
                used_encoders.add(cr.get("used_encoder") or preferred_enc)
                if reused_cache:
                    cache_hits += 1
                trimmed_files.append(proc_path)

                cut_dur_ms = max(50, int(round(actual_cut_dur * 1000)))

                seg_start_ms = timeline_cursor_ms
                seg_end_ms = seg_start_ms + cut_dur_ms

                script_text = str(item.get("text", "")).strip()
                raw_words = item.get("words", []) or []

                clip_words_in_range = []
                abs_clip_words = []
                for w in raw_words:
                    w_start = float(w.get("start", 0.0) or 0.0)
                    w_end = float(w.get("end", w_start) or w_start)
                    if w_end <= cut_in + 0.02 or w_start >= cut_out - 0.02:
                        continue
                    rel_start = max(0.0, w_start - cut_in)
                    rel_end = min(actual_cut_dur, max(rel_start + 0.02, w_end - cut_in))
                    abs_start_sec = (seg_start_ms / 1000.0) + rel_start
                    abs_end_sec = (seg_start_ms / 1000.0) + rel_end
                    clip_words_in_range.append({
                        "word": w.get("word", ""),
                        "start": round(rel_start, 3),
                        "end": round(rel_end, 3),
                    })
                    abs_w = {
                        "word": w.get("word", ""),
                        "start": round(abs_start_sec, 3),
                        "end": round(abs_end_sec, 3),
                    }
                    abs_clip_words.append(abs_w)
                    merged_words.append(abs_w)

                if script_text:
                    if clip_words_in_range:
                        cue_start_ms = seg_start_ms + int(round(clip_words_in_range[0]["start"] * 1000))
                        cue_end_ms = seg_start_ms + int(round(clip_words_in_range[-1]["end"] * 1000))
                        cue_start_ms = max(seg_start_ms, min(seg_end_ms - 50, cue_start_ms))
                        cue_end_ms = max(cue_start_ms + 50, min(seg_end_ms, cue_end_ms))
                        alignment_words.extend(abs_clip_words)
                    else:
                        cue_start_ms = seg_start_ms
                        cue_end_ms = seg_end_ms
                        alignment_words.extend(
                            cls._synthesize_words_for_span(
                                script_text,
                                seg_start_ms / 1000.0,
                                seg_end_ms / 1000.0,
                            )
                        )

                    srt_items.append({
                        "start_ms": cue_start_ms,
                        "end_ms": cue_end_ms,
                        "text": script_text,
                    })

                processed_manifest_clips.append({
                    "index": idx + 1,
                    "seq_num": seq_num,
                    "path": str(proc_path),
                    "source": str(vp),
                    "source_start": round(cut_in, 3),
                    "source_end": round(cut_out, 3),
                    "duration": round(actual_cut_dur, 3),
                    "script": script_text,
                    "word_timeline": clip_words_in_range,
                    "words": abs_clip_words,
                    "cache_signature": sig,
                    "reused_from_cache": reused_cache,
                })

                timeline_cursor_ms = seg_end_ms

            # Step 2: Concatenate all trimmed clips into output_video_path
            _emit_prog(85, f"🔗 正在无缝合并拼接 {len(trimmed_files)} 个视频片段...")
            output_video_path.parent.mkdir(parents=True, exist_ok=True)
            ffmpeg_bin = FFmpegHelper.get_ffmpeg_path()

            if len(trimmed_files) == 1:
                shutil.copy2(trimmed_files[0], output_video_path)
            else:
                # Each task gets its own unique concat list + temporary output file, so several
                # tasks can be spliced in parallel without temp filename collisions.
                with tempfile.NamedTemporaryFile(
                    mode="w", suffix=".txt", prefix="flowcue_concat_", delete=False, encoding="utf-8"
                ) as tf:
                    concat_list_path = Path(tf.name)
                    for clip_file in trimmed_files:
                        escaped_path = str(clip_file.resolve()).replace("'", "'\\''")
                        tf.write(f"file '{escaped_path}'\n")

                tmp_output_path = output_video_path.with_name(
                    f"_tmp_{uuid.uuid4().hex[:8]}{output_video_path.suffix}"
                )
                try:
                    rc_concat = -1
                    if len(used_encoders) <= 1:
                        cmd_concat = [
                            ffmpeg_bin,
                            "-y", "-v", "error",
                            "-f", "concat",
                            "-safe", "0",
                            "-i", str(concat_list_path),
                            "-c", "copy",
                            "-movflags", "+faststart",
                            str(tmp_output_path),
                        ]
                        rc_concat, _o, _e, was_cancelled = FFmpegHelper.run_cancellable(
                            cmd_concat, timeout=600, is_cancelled_cb=is_cancelled_cb,
                        )
                        if was_cancelled or _cancelled():
                            return False, {"error": "用户已取消合并任务"}
                    if rc_concat != 0 or not tmp_output_path.exists():
                        reenc_attempts = [(preferred_enc, preferred_enc == "libx264")]
                        if preferred_enc != "libx264":
                            reenc_attempts.append(("libx264", True))
                        rc_reenc = -1
                        err_reenc = b""
                        for r_enc, r_cpu in reenc_attempts:
                            if tmp_output_path.exists():
                                try:
                                    tmp_output_path.unlink()
                                except Exception:
                                    pass
                            _, enc_args = FFmpegHelper.build_h264_encode_args(
                                r_enc, threads=eff_threads, force_cpu=r_cpu, cpu_preset="veryfast", crf=18,
                            )
                            cmd_reenc = [
                                ffmpeg_bin,
                                "-y", "-v", "error",
                                "-f", "concat",
                                "-safe", "0",
                                "-i", str(concat_list_path),
                                *enc_args,
                                "-c:a", "aac", "-b:a", "192k",
                                "-movflags", "+faststart",
                                str(tmp_output_path),
                            ]
                            rc_reenc, _o2, err_reenc, was_cancelled = FFmpegHelper.run_cancellable(
                                cmd_reenc, timeout=900, is_cancelled_cb=is_cancelled_cb,
                            )
                            if was_cancelled or _cancelled():
                                return False, {"error": "用户已取消合并任务"}
                            if rc_reenc == 0 and tmp_output_path.exists():
                                break
                        if rc_reenc != 0 or not tmp_output_path.exists():
                            err_txt = (err_reenc or b"").decode("utf-8", errors="replace")[:300]
                            return False, {"error": f"FFmpeg 合并拼接失败: {err_txt}"}
                    try:
                        os.replace(str(tmp_output_path), str(output_video_path))
                    except Exception as e:
                        return False, {"error": f"无法写入成片（文件可能正被占用）: {output_video_path.name} ({e})"}
                finally:
                    try:
                        concat_list_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                    try:
                        tmp_output_path.unlink(missing_ok=True)
                    except Exception:
                        pass

            # Step 3: Write synchronized SRT and project manifest
            _emit_prog(95, "📝 正在生成同步 SRT 字幕与工程清单...")
            custom_srt_text = ""
            if project_path:
                try:
                    p_dir = Path(project_path)
                    if (p_dir / "metadata.json").is_file():
                        from models.project_model import ProjectModel
                        custom_srt_text = str(getattr(ProjectModel(p_dir), "custom_srt_text", "") or "").strip()
                except Exception:
                    custom_srt_text = ""

            if cls.parse_custom_srt_lines(custom_srt_text):
                final_srt_items = cls.build_custom_srt_items(
                    custom_srt_text=custom_srt_text,
                    timeline_words=alignment_words or merged_words,
                    default_srt_items=srt_items,
                    total_dur_ms=timeline_cursor_ms,
                )
            else:
                final_srt_items = srt_items

            srt_path = output_video_path.with_suffix(".srt")
            cls.write_srt_file(final_srt_items, srt_path)

            all_scripts = [c["text"] for c in final_srt_items if c.get("text")] or [
                c["script"] for c in processed_manifest_clips if c.get("script")
            ]
            with open(eng_dir / "文案.txt", "w", encoding="utf-8") as f:
                f.write("\n".join(all_scripts))

            manifest_path = processed_clips_dir / "处理片段清单.json"
            total_dur_sec = round(timeline_cursor_ms / 1000.0, 3)
            manifest_data = {
                "version": 1,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "output_path": str(output_video_path),
                "srt_path": str(srt_path),
                "cut_cache_dir": str(cut_cache_dir),
                "total_duration": total_dur_sec,
                "output_duration": total_dur_sec,
                "clips": processed_manifest_clips,
                "merged_words": merged_words,
                "custom_srt_text": custom_srt_text,
            }
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(manifest_data, f, ensure_ascii=False, indent=2)

            _emit_prog(100, "✅ 成片与同步字幕导出完成！")
            return True, {
                "video_path": str(output_video_path),
                "srt_path": str(srt_path),
                "manifest_path": str(manifest_path),
                "engineering_dir": str(eng_dir),
                "total_clips": len(trimmed_files),
                "cache_hits": cache_hits,
                "encoder": preferred_enc,
                "clip_workers": eff_workers,
                "total_duration": round(timeline_cursor_ms / 1000.0, 2),
                "merged_words": merged_words,
                "clips": processed_manifest_clips,
            }
        except Exception as e:
            return False, {"error": f"合并拼接异常: {str(e)}"}


class VideoSpliceWorker(QThread):
    """Background worker that trims all valid segments (with SHA-256 cut cache),
    concatenates them into the final MP4, and exports synchronized SRT + Reels manifest.
    """

    progress = pyqtSignal(int, str)
    finished = pyqtSignal(bool, dict)

    def __init__(self, segments_plan: list, output_video_path: str, project_path: str = "", parent=None):
        super().__init__(parent)
        self.segments_plan = segments_plan
        self.output_video_path = Path(output_video_path)
        self.project_path = Path(project_path) if project_path else self.output_video_path.parent
        self._cancelled = False

    def cancel(self):
        self._cancelled = True
        self.requestInterruption()

    def run(self):
        ok, res = VideoSpliceService.splice_single_project_plan(
            segments_plan=self.segments_plan,
            output_video_path=self.output_video_path,
            project_path=self.project_path,
            progress_cb=lambda pct, msg: self.progress.emit(pct, msg),
            is_cancelled_cb=lambda: self._cancelled or self.isInterruptionRequested(),
        )
        self.finished.emit(ok, res)


class BatchMultiProjectSpliceWorker(QThread):
    """Background worker that splices multiple selected FlowCue tasks (up to 4 in parallel,
    see `max_parallel_tasks`; 1 = one by one) and collects all spliced MP4 + SRT + word-timeline
    payloads (in the original task order) for one-click import into Batch Reels.
    """

    task_started = pyqtSignal(str)
    task_progress = pyqtSignal(str, int, str)
    task_finished = pyqtSignal(str, bool, dict)
    overall_progress = pyqtSignal(int, int, str)
    all_finished = pyqtSignal(int, int, list)

    MAX_PARALLEL_TASKS_LIMIT = 4

    def __init__(
        self,
        tasks_to_splice: list = None,
        reuse_existing_merged: bool = False,
        projects_list: list = None,
        base_storage_path=None,
        skip_already_merged: bool = False,
        parent=None,
        max_parallel_tasks: int = 4,
    ):
        """
        Args:
            tasks_to_splice: optional pre-built list of dicts
            projects_list: list of {"id": str, "path": Path/str} to build plan & splice automatically
            base_storage_path: base storage path for VideoChecker
            skip_already_merged / reuse_existing_merged: if True and output_video_path + .srt + manifest exist, reuse
            max_parallel_tasks: number of tasks spliced in parallel (并行线程数, clamped to 1..4)
        """
        super().__init__(parent)
        self.tasks_to_splice = tasks_to_splice or []
        self.projects_list = projects_list or []
        self.base_storage_path = base_storage_path
        self.reuse_existing_merged = bool(reuse_existing_merged or skip_already_merged)
        try:
            self.max_parallel_tasks = max(1, min(self.MAX_PARALLEL_TASKS_LIMIT, int(max_parallel_tasks or 1)))
        except (TypeError, ValueError):
            self.max_parallel_tasks = 1
        self._cancelled = False

    def _is_cancelled(self) -> bool:
        return bool(self._cancelled or self.isInterruptionRequested())

    def cancel(self):
        self._cancelled = True
        self.requestInterruption()

    def stop(self):
        self.cancel()
        self.wait(3000)

    def _build_task_item_from_project(self, p_info: dict) -> dict:
        from models.project_model import ProjectModel
        from services.video_checker import VideoChecker

        proj_id = str(p_info.get("id", ""))
        proj_path = Path(p_info.get("path", ""))
        model = ProjectModel(proj_path)
        report = VideoChecker.check_project_videos(model, proj_path, base_storage_path=self.base_storage_path)

        # Auto-relocate any pending videos found in download folder so splicing has all ready files
        if report.get("pending_count", 0) > 0:
            try:
                relocate_fn = getattr(VideoChecker, "relocate_found_videos", None)
                if callable(relocate_fn):
                    relocate_fn(report)
                else:
                    VideoChecker.relocate_videos(report, proj_path)
                report = VideoChecker.check_project_videos(model, proj_path, base_storage_path=self.base_storage_path)
            except Exception:
                pass

        segments = model.spanish_segments or []
        details = report.get("segments_detail", [])
        plan = []
        model_dirty = False

        for i, detail in enumerate(details):
            if not detail.get("found") or not detail.get("source_path"):
                continue
            seg = segments[i] if i < len(segments) else {}
            if seg.get("marked_for_deletion", False):
                continue
            vp = Path(str(detail["source_path"]))
            if not vp.exists():
                continue

            vid_dur = float(seg.get("video_duration", 0.0) or 0.0)
            if vid_dur <= 0:
                vid_dur = FFmpegHelper.get_media_duration(vp)
                seg["video_duration"] = round(vid_dur, 3)
                model_dirty = True

            cut_in = float(seg.get("cut_in", 0.0) or 0.0)
            cut_out = float(seg.get("cut_out", 0.0) or 0.0)
            if cut_out <= cut_in + 0.05:
                cut_in = 0.0
                cut_out = vid_dur if vid_dur > 0 else 5.0

            plan.append({
                "segment_index": i,
                "seq_num": detail.get("index", i + 1),
                "seg_label": str(detail.get("label") or f"{detail.get('index', i + 1):02d}"),
                "video_path": str(vp),
                "text": seg.get("text", ""),
                "cut_in": cut_in,
                "cut_out": cut_out,
                "video_duration": vid_dur,
                "words": seg.get("word_timings", []) or [],
            })

        if model_dirty:
            try:
                model.save()
            except Exception:
                pass

        output_dir = proj_path / "merged_output"
        output_dir.mkdir(parents=True, exist_ok=True)
        proj_name = model.project_id or proj_id or proj_path.name
        safe_stem = VideoSpliceService.make_safe_output_stem(proj_name, max_chars=60)
        output_video_path = output_dir / f"{safe_stem}.mp4"

        return {
            "project_id": proj_id or proj_name,
            "project_path": str(proj_path),
            "output_video_path": str(output_video_path),
            "segments_plan": plan,
        }

    def _splice_one(self, idx: int, raw_item: dict, total: int):
        """Splices a single task inside a pool thread (independent FFmpeg processes, per-project
        engineering/cache dirs and unique temp files, so up to 4 tasks can safely run in parallel).

        Returns:
            tuple: (ok: bool, payload: dict | None)
        """
        if self._is_cancelled():
            return False, None

        if "segments_plan" not in raw_item:
            proj_id = str(raw_item.get("id") or raw_item.get("project_id") or f"Task_{idx + 1}")
            self.task_started.emit(proj_id)
            self.task_progress.emit(proj_id, 0, "🎬 正在准备合并拼接（加载项目 / 归位视频）...")
            try:
                item = self._build_task_item_from_project(raw_item)
            except Exception as e:
                self.task_finished.emit(proj_id, False, {"error": f"加载项目失败: {e}"})
                return False, None
        else:
            item = raw_item
            proj_id = str(item.get("project_id", f"Task_{idx + 1}"))
            self.task_started.emit(proj_id)

        proj_path = Path(item.get("project_path", ""))
        out_video = Path(item.get("output_video_path", ""))
        plan = item.get("segments_plan", [])

        if not plan:
            self.task_finished.emit(proj_id, False, {"error": "没有可合并的有效视频片段"})
            return False, None

        # Check fast reuse if requested
        out_srt = out_video.with_suffix(".srt")
        manifest_path = VideoSpliceService.resolve_manifest_path(
            out_video.parent, output_video_path=out_video, proj_name=proj_id
        )
        if self.reuse_existing_merged and out_video.exists() and out_srt.exists() and manifest_path is not None and manifest_path.exists():
            try:
                with open(manifest_path, "r", encoding="utf-8") as f:
                    m_data = json.load(f)
                dur = float(m_data.get("total_duration") or m_data.get("output_duration") or 0.0)
                words = m_data.get("merged_words", [])
                clips = m_data.get("clips", [])

                # 若用户更新了该任务的自定义断行文本 (custom_srt_text)，即使复用已有成片也立即重新生成最新 SRT！
                cur_custom_srt = ""
                if proj_path and (proj_path / "metadata.json").is_file():
                    from models.project_model import ProjectModel
                    cur_custom_srt = str(getattr(ProjectModel(proj_path), "custom_srt_text", "") or "").strip()
                if m_data.get("custom_srt_text", "") != cur_custom_srt:
                    default_cues = []
                    cursor_ms = 0
                    for c in clips:
                        c_dur_ms = max(50, int(round(float(c.get("duration", 0.0) or 0.0) * 1000)))
                        txt = str(c.get("script", "")).strip()
                        if txt:
                            default_cues.append({
                                "start_ms": cursor_ms,
                                "end_ms": cursor_ms + c_dur_ms,
                                "text": txt,
                            })
                        cursor_ms += c_dur_ms
                    tot_ms = max(100, int(round(dur * 1000)) or cursor_ms)
                    if VideoSpliceService.parse_custom_srt_lines(cur_custom_srt):
                        new_cues = VideoSpliceService.build_custom_srt_items(
                            custom_srt_text=cur_custom_srt,
                            timeline_words=words,
                            default_srt_items=default_cues,
                            total_dur_ms=tot_ms,
                        )
                    else:
                        new_cues = default_cues
                    if new_cues:
                        VideoSpliceService.write_srt_file(new_cues, out_srt)
                        m_data["custom_srt_text"] = cur_custom_srt
                        with open(manifest_path, "w", encoding="utf-8") as fw:
                            json.dump(m_data, fw, ensure_ascii=False, indent=2)

                res = {
                    "project_name": proj_id,
                    "video_path": str(out_video),
                    "srt_path": str(out_srt),
                    "manifest_path": str(manifest_path),
                    "output_dir": str(out_video.parent),
                    "duration": dur,
                    "total_duration": dur,
                    "total_clips": len(clips) or len(plan),
                    "cache_hits": len(clips) or len(plan),
                    "words": words,
                    "merged_words": words,
                    "segments": clips,
                    "reused_full_video": True,
                    "reused_existing": True,
                }
                self.task_finished.emit(proj_id, True, res)
                return True, res
            except Exception:
                pass

        if self._is_cancelled():
            self.task_finished.emit(proj_id, False, {"error": "用户已取消合并任务"})
            return False, None

        active_task_workers = max(1, min(self.max_parallel_tasks, total))
        cpu_cnt = max(2, int(os.cpu_count() or 8))
        # Dynamically budget per-project clip workers & FFmpeg threads so multi-task splicing stays in the sweet spot (no CPU/QSV thrashing)
        per_proj_clip_workers = max(1, min(4, 6 // active_task_workers))
        per_proc_threads = max(2, min(6, cpu_cnt // max(1, active_task_workers * per_proj_clip_workers)))

        ok, res = VideoSpliceService.splice_single_project_plan(
            segments_plan=plan,
            output_video_path=out_video,
            project_path=proj_path,
            progress_cb=lambda pct, msg, pid=proj_id: self.task_progress.emit(pid, pct, msg),
            is_cancelled_cb=self._is_cancelled,
            clip_workers=per_proj_clip_workers,
            ffmpeg_threads=per_proc_threads,
        )

        if ok:
            payload = {
                "project_name": proj_id,
                "video_path": res.get("video_path", ""),
                "srt_path": res.get("srt_path", ""),
                "manifest_path": res.get("manifest_path", ""),
                "output_dir": str(out_video.parent),
                "duration": res.get("total_duration", 0.0),
                "total_duration": res.get("total_duration", 0.0),
                "total_clips": res.get("total_clips", 0),
                "cache_hits": res.get("cache_hits", 0),
                "words": res.get("merged_words", []),
                "merged_words": res.get("merged_words", []),
                "segments": res.get("clips", []),
            }
            self.task_finished.emit(proj_id, True, payload)
            return True, payload

        self.task_finished.emit(proj_id, False, res)
        return False, None

    def run(self):
        work_items = list(self.tasks_to_splice) if self.tasks_to_splice else list(self.projects_list)
        total = len(work_items)
        success_count = 0
        done_count = 0
        payload_by_index = {}

        if total == 0:
            self.overall_progress.emit(0, 0, "✅ 批量拼接完成：没有需要拼接的任务")
            self.all_finished.emit(0, 0, [])
            return

        workers = max(1, min(self.max_parallel_tasks, total))
        self.overall_progress.emit(
            0, total, f"🎬 正在合并拼接 {total} 个任务（并行线程数 {workers}）..."
        )

        executor = ThreadPoolExecutor(max_workers=workers)
        pending_cancelled = False
        try:
            fut_to_idx = {
                executor.submit(self._splice_one, idx, raw_item, total): idx
                for idx, raw_item in enumerate(work_items)
            }
            for fut in as_completed(fut_to_idx):
                if fut.cancelled():
                    continue
                idx = fut_to_idx[fut]
                try:
                    ok, payload = fut.result()
                except Exception as exc:
                    ok, payload = False, None
                    raw = work_items[idx] if idx < len(work_items) else {}
                    pid = str(raw.get("id") or raw.get("project_id") or f"Task_{idx + 1}")
                    self.task_finished.emit(pid, False, {"error": f"合并拼接异常: {exc}"})
                done_count += 1
                if ok and payload:
                    success_count += 1
                    payload_by_index[idx] = payload
                self.overall_progress.emit(
                    done_count, total,
                    f"🎬 已完成 {done_count}/{total} 个任务（成功 {success_count}，并行线程数 {workers}）",
                )
                if self._is_cancelled() and not pending_cancelled:
                    # Drop queued tasks; running ones abort quickly (their FFmpeg processes are killed)
                    pending_cancelled = True
                    for f in fut_to_idx:
                        f.cancel()
        finally:
            try:
                executor.shutdown(wait=True, cancel_futures=True)
            except TypeError:  # Python < 3.9
                executor.shutdown(wait=True)

        # Keep the original task order for the Batch Reels payload list
        completed_payloads = [payload_by_index[i] for i in sorted(payload_by_index)]
        success_count = len(completed_payloads)

        self.overall_progress.emit(
            total, total,
            f"✅ 批量拼接完成：成功 {success_count}/{total} 个任务"
        )
        self.all_finished.emit(success_count, total, completed_payloads)
