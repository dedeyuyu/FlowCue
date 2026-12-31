# -*- coding: utf-8 -*-
"""
Batch Reels transparent PNG Title Card & Phone Card helper:
  1. Extracts clean spoken title text from `title_brief` (prefers quoted text `"..."`/`“...”`/`「...」`/`«...»`;
     also supports pure unquoted titles while stripping remark lines).
  2. Aligns extracted title text against merged Gladia word timestamps (`merged_words`) or `.srt` cues
     to automatically compute exact `title_card_end_sec` (e.g. 6.5s / 7.0s / 3.0s).
  3. Resolves local Phone Card PNG from configured `reels_phone_cards_dir` by card name (start 30.0s -> end).
  4. Resolves Title Card PNG from explicit path or `reels_title_cards_dir`.
  5. Builds normalized FlowCue card overlay descriptors ready for Batch Reels / VideoKit injection.
"""
from __future__ import annotations

from datetime import datetime
import os
import re
import unicodedata
from pathlib import Path
from typing import Any

CARD_IMAGE_EXTENSIONS = (".png", ".webp", ".jpg", ".jpeg")
_DATE_FOLDER_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DASH_NORMALIZE_RE = re.compile(r"[—–－﹣]+")
_LEADING_INDEX_RE = re.compile(r"^(?:[A-Za-z]?\d{1,6}[\s_·.、\-]+)")
_EXPLICIT_BRIEF_TEMPLATE_RE = re.compile(
    r"^\s*([^\r\n,，:：]{2,40}?)\s*[,，]\s*(?:文案(?:内容)?修改为|标题(?:内容)?修改为|修改为|改成)\s*[:：]",
    re.IGNORECASE,
)
_NON_TEMPLATE_PART2_RE = re.compile(
    r"^(?:标题|正文|文案|字幕|视频|片段|第?\d+[集期段节]?|title|subtitle|part\s*\d+)$",
    re.IGNORECASE,
)

_QUOTED_PATTERNS = (
    re.compile(r"“([^”\r\n]{2,})”"),
    re.compile(r"「([^」\r\n]{2,})」"),
    re.compile(r"『([^』\r\n]{2,})』"),
    re.compile(r"«([^»\r\n]{2,})»"),
    re.compile(r'"([^"\r\n]{2,})"'),
)

_REMARK_LINE_PREFIX_RE = re.compile(
    r"^\s*(?:备注|设计备注|设计要求|设计|样式|风格|字体|配色|颜色|位置|排版|说明|要求|提示|卡片备注|note|notes|style|design|remark|hint)\s*[:：]",
    re.IGNORECASE,
)
_TITLE_PREFIX_RE = re.compile(r"^\s*(?:主?标题|标题文字|文案|title)\s*[:：]\s*", re.IGNORECASE)
_INLINE_REMARK_SPLIT_RE = re.compile(
    r"(?:\s*[|｜/]\s*|\s+)(?:备注|设计备注|设计要求|设计|样式|风格|字体|配色|要求|提示|note|style|design|remark)\s*[:：].*$",
    re.IGNORECASE,
)
_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
)


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def _tokenize_spoken(text: str) -> list[str]:
    """Tokenizes Latin/Cyrillic words (accent-folded) and CJK characters for robust alignment."""
    cleaned = _strip_accents(text).lower()
    # Keep apostrophe contractions merged (don't -> dont) for ASR consistency
    cleaned = cleaned.replace("'", "").replace("’", "")
    tokens: list[str] = []
    for m in re.finditer(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]|[a-z0-9\u0370-\u03ff\u0400-\u04ff]+", cleaned):
        tok = m.group(0)
        if tok:
            tokens.append(tok)
    return tokens


def extract_title_spoken_text(title_brief: str) -> str:
    """Extracts the spoken title text from `title_brief` (which may mix quoted title + design remarks,
    or be a pure title without quotes once remarks are moved into skills).
    """
    raw = str(title_brief or "").strip()
    if not raw:
        return ""

    # 1. Prefer explicitly quoted text (user convention: quotes mark the actual title vs remarks)
    quoted_hits: list[str] = []
    for pat in _QUOTED_PATTERNS:
        for m in pat.finditer(raw):
            seg = m.group(1).strip()
            if seg and not _REMARK_LINE_PREFIX_RE.match(seg):
                if seg not in quoted_hits:
                    quoted_hits.append(seg)
    if quoted_hits:
        return " ".join(quoted_hits).strip()

    # 2. Fallback for pure title (no quotes): strip remark lines and inline remark suffixes
    kept_lines: list[str] = []
    for raw_ln in raw.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        if _REMARK_LINE_PREFIX_RE.match(ln):
            continue
        ln = _TITLE_PREFIX_RE.sub("", ln).strip()
        ln = _INLINE_REMARK_SPLIT_RE.sub("", ln).strip()
        ln = ln.strip('"\'“”「」『』«» ')
        if ln:
            kept_lines.append(ln)
    return " ".join(kept_lines).strip()


def parse_srt_segments(srt_path: str | Path) -> list[dict]:
    """Parses a standard .srt file into [{'start': float, 'end': float, 'text': str}]."""
    p = Path(str(srt_path or "").strip())
    if not str(srt_path or "").strip() or not p.is_file():
        return []
    try:
        raw = p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return []

    blocks = re.split(r"\r?\n\s*\r?\n", raw.strip())
    cues: list[dict] = []
    for blk in blocks:
        lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
        if not lines:
            continue
        time_idx = -1
        tm = None
        for i, ln in enumerate(lines):
            m = _SRT_TIME_RE.search(ln)
            if m:
                time_idx = i
                tm = m
                break
        if tm is None:
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = tm.groups()
        start = int(h1) * 3600 + int(m1) * 60 + int(s1) + int(ms1.ljust(3, "0")) / 1000.0
        end = int(h2) * 3600 + int(m2) * 60 + int(s2) + int(ms2.ljust(3, "0")) / 1000.0
        txt = " ".join(lines[time_idx + 1 :]).strip()
        txt = re.sub(r"<[^>]+>", "", txt).strip()
        if txt:
            cues.append({"start": round(start, 3), "end": round(end, 3), "text": txt})
    return cues


def _align_title_tokens_in_words(title_tokens: list[str], word_items: list[dict]) -> tuple[float | None, float]:
    """Finds the best opening word-span matching `title_tokens` and returns (end_sec, confidence).
    Strongly prefers spans anchored near the start of the video (opening hook/title).
    """
    if not title_tokens or not word_items:
        return None, 0.0

    # Flatten word items into normalized token entries preserving word end timestamp
    flat: list[tuple[str, float, float]] = []
    for w in word_items:
        if not isinstance(w, dict):
            continue
        w_start = float(w.get("start") or 0.0)
        w_end = float(w.get("end") if w.get("end") is not None else w_start)
        if w_start > 60.0 and len(flat) >= max(45, len(title_tokens) * 3):
            break
        toks = _tokenize_spoken(str(w.get("word") or w.get("text") or ""))
        for t in toks:
            flat.append((t, w_start, w_end))

    if not flat:
        return None, 0.0

    n_title = len(title_tokens)
    max_search_end = min(len(flat), max(n_title * 3 + 12, 50))
    window = flat[:max_search_end]
    m_win = len(window)

    # Greedy / DP subsequence alignment starting near index 0..min(8, m_win-1)
    best_score = -1.0
    best_end_idx = -1
    best_match_ratio = 0.0

    max_start = min(8, m_win)
    for start_idx in range(max_start):
        t_pos = 0
        w_pos = start_idx
        matched = 0
        last_matched_w = -1
        # Allow small lookahead window for ASR insertions/deletions
        while t_pos < n_title and w_pos < m_win:
            target = title_tokens[t_pos]
            found_offset = -1
            # Search up to 3 words ahead in spoken transcript for target token
            for off in range(0, min(4, m_win - w_pos)):
                cand = window[w_pos + off][0]
                if cand == target or (len(cand) >= 4 and len(target) >= 4 and (cand.startswith(target[:4]) or target.startswith(cand[:4]))):
                    found_offset = off
                    break
            if found_offset >= 0:
                matched += 1
                last_matched_w = w_pos + found_offset
                w_pos = last_matched_w + 1
                t_pos += 1
            else:
                # Skip one unmatched title token (ASR dropped a word)
                t_pos += 1

        if matched <= 0 or last_matched_w < 0:
            continue
        ratio = matched / float(n_title)
        # Bonus if final token of title matched cleanly; slight penalty for late start or huge span stretch
        span_len = (last_matched_w - start_idx + 1)
        stretch_penalty = max(0.0, (span_len - n_title * 1.45) * 0.04)
        start_penalty = start_idx * 0.02
        end_bonus = 0.08 if window[last_matched_w][0] == title_tokens[-1] else 0.0
        score = ratio + end_bonus - stretch_penalty - start_penalty
        if score > best_score:
            best_score = score
            best_end_idx = last_matched_w
            best_match_ratio = ratio

    if best_end_idx >= 0 and best_match_ratio >= 0.55:
        return round(float(window[best_end_idx][2]), 2), best_match_ratio
    return None, best_match_ratio


def compute_title_card_end_sec(
    title_spoken_text: str,
    *,
    merged_words: list[dict] | None = None,
    srt_path: str | Path | None = None,
    segments: list[dict] | None = None,
    video_duration: float = 0.0,
    fallback_sec: float = 5.0,
    snap_cue_tolerance: float = 0.16,
) -> tuple[float, str]:
    """Computes the exact end timestamp (seconds) for the Title Card overlay (starting at 0.0s).
    Returns `(end_sec, source)` where source is `'merged_words'`, `'segments_words'`, `'srt_cue'`, or `'fallback'`.
    """
    title_tokens = _tokenize_spoken(title_spoken_text)

    def _clamp(sec: float) -> float:
        s = max(0.5, round(float(sec), 2))
        if video_duration and video_duration > 0.5:
            s = min(s, round(float(video_duration), 2))
        return s

    # Normalize live segments (from Batch Reels renderer) if provided
    live_cues: list[dict] = []
    live_words: list[dict] = []
    if isinstance(segments, list):
        for seg in segments[:40]:
            if not isinstance(seg, dict):
                continue
            s_start = float(seg.get("start") or 0.0)
            s_end = float(seg.get("end") if seg.get("end") is not None else s_start)
            txt = str(seg.get("edited_text") or seg.get("text") or "").strip()
            if txt or s_end > s_start:
                live_cues.append({"start": round(s_start, 3), "end": round(s_end, 3), "text": txt})
            seg_words = seg.get("words")
            if isinstance(seg_words, list):
                for w in seg_words:
                    if isinstance(w, dict) and str(w.get("word") or w.get("text") or "").strip():
                        live_words.append(w)

    cues = parse_srt_segments(srt_path) if srt_path else []
    snap_cues = live_cues or cues

    def _snap_to_cue_end(sec: float) -> float:
        """If `sec` lands within `snap_cue_tolerance` of a cue's end, snap cleanly to that cue end."""
        if not snap_cues or snap_cue_tolerance <= 0:
            return sec
        best_end = sec
        best_diff = snap_cue_tolerance + 1e-6
        for c in snap_cues[:25]:
            ce = float(c.get("end") or 0.0)
            diff = abs(ce - sec)
            if ce > 0.3 and diff <= best_diff:
                best_diff = diff
                best_end = ce
        return best_end

    if title_tokens and merged_words:
        end_w, _conf = _align_title_tokens_in_words(title_tokens, merged_words)
        if end_w is not None and end_w > 0.3:
            return _clamp(_snap_to_cue_end(end_w)), "merged_words"

    if title_tokens and live_words:
        end_lw, _conf = _align_title_tokens_in_words(title_tokens, live_words)
        if end_lw is not None and end_lw > 0.3:
            return _clamp(_snap_to_cue_end(end_lw)), "segments_words"

    align_cues = cues or live_cues
    if title_tokens and align_cues:
        # Build synthetic word stream from opening cues by interpolating token end times linearly within each cue
        pseudo_words: list[dict] = []
        for cue in align_cues[:25]:
            ctoks = _tokenize_spoken(cue["text"])
            if not ctoks:
                continue
            c_start = float(cue["start"])
            c_end = float(cue["end"])
            step = max(0.01, (c_end - c_start) / len(ctoks))
            for idx_t, tok in enumerate(ctoks):
                pseudo_words.append({
                    "word": tok,
                    "start": c_start + idx_t * step,
                    "end": c_end if idx_t == len(ctoks) - 1 else c_start + (idx_t + 1) * step,
                })
        end_s, _conf = _align_title_tokens_in_words(title_tokens, pseudo_words)
        if end_s is not None and end_s > 0.3:
            return _clamp(_snap_to_cue_end(end_s)), "srt_cue"

    # If title text is empty but SRT/live cues exist, use first cue end as sensible fallback
    if align_cues and not title_tokens:
        return _clamp(float(align_cues[0]["end"])), "srt_cue"

    return _clamp(fallback_sec), "fallback"


def _is_safe_local_card_path(p: Path) -> bool:
    s = str(p)
    if s.startswith(("\\\\", "//")):
        return False
    try:
        return p.exists() and p.is_file() and not p.is_symlink() and p.suffix.lower() in CARD_IMAGE_EXTENSIONS
    except OSError:
        return False


def _norm_key(name: str) -> str:
    return re.sub(r"[\s_\-]+", "", str(name or "").strip().lower())


def resolve_phone_card_file(
    phone_card_name: str,
    phone_cards_dir: str | Path = "",
    *,
    dir_cache: dict | None = None,
) -> str:
    """Resolves a local transparent PNG phone card file by exact/stem/normalized name inside `phone_cards_dir`."""
    raw = str(phone_card_name or "").strip().strip('"\'“”')
    if not raw:
        return ""

    # 1. Direct local file path
    if not raw.startswith(("\\\\", "//")):
        cand_direct = Path(raw)
        if cand_direct.is_absolute() and _is_safe_local_card_path(cand_direct):
            return str(cand_direct.resolve())

    dir_str = str(phone_cards_dir or "").strip()
    if not dir_str or dir_str.startswith(("\\\\", "//")):
        return ""
    base_dir = Path(dir_str)
    cache_key = ("phone_candidates", os.path.normcase(dir_str))
    if dir_cache is not None and cache_key in dir_cache:
        candidates = dir_cache[cache_key]
    else:
        if not base_dir.is_dir() or base_dir.is_symlink():
            if dir_cache is not None:
                dir_cache[cache_key] = []
            return ""

        # Scan top-level and 1-level child folders (skipping symlinks & hidden dirs)
        candidates = []
        try:
            for item in base_dir.iterdir():
                if item.is_symlink() or item.name.startswith("."):
                    continue
                if item.is_file() and item.suffix.lower() in CARD_IMAGE_EXTENSIONS:
                    candidates.append(item)
                elif item.is_dir():
                    try:
                        for sub in item.iterdir():
                            if not sub.is_symlink() and sub.is_file() and sub.suffix.lower() in CARD_IMAGE_EXTENSIONS:
                                candidates.append(sub)
                    except OSError:
                        pass
        except OSError:
            if dir_cache is not None:
                dir_cache[cache_key] = []
            return ""
        if dir_cache is not None:
            dir_cache[cache_key] = candidates

    if not candidates:
        return ""

    raw_low = raw.lower()
    raw_stem_low = Path(raw).stem.lower()
    raw_norm = _norm_key(Path(raw).stem)

    # Priority 1: exact filename match
    for c in candidates:
        if c.name.lower() == raw_low:
            return str(c.resolve())
    # Priority 2: exact stem match
    for c in candidates:
        if c.stem.lower() == raw_low or c.stem.lower() == raw_stem_low:
            return str(c.resolve())
    # Priority 3: normalized stem match (ignore spaces/underscores/hyphens)
    if raw_norm:
        for c in candidates:
            if _norm_key(c.stem) == raw_norm:
                return str(c.resolve())
    # Priority 4: unique substring match
    if len(raw_norm) >= 2:
        sub_hits = [c for c in candidates if raw_norm in _norm_key(c.stem)]
        if len(sub_hits) == 1:
            return str(sub_hits[0].resolve())
    return ""


def _normalize_template_dashes(text: str) -> str:
    s = _DASH_NORMALIZE_RE.sub("-", str(text or "").strip())
    s = re.sub(r"\s*-\s*", "-", s)
    return s.strip("- ")


def _strip_project_affixes(text: str) -> str:
    s = str(text or "").strip()
    s = re.sub(r"(?:[_-]?flow)$", "", s, flags=re.IGNORECASE).strip(" _-")
    for _ in range(2):
        nxt = _LEADING_INDEX_RE.sub("", s, count=1).strip()
        if nxt == s or not nxt:
            break
        s = nxt
    return s


def _clean_template_part2(seg: str) -> str:
    s = str(seg or "").strip()
    if "_" in s:
        s = s.split("_", 1)[0].strip()
    s = re.split(r"[:：]", s, maxsplit=1)[0].strip()
    s = re.sub(r"\s+\d{2,}$", "", s).strip()
    return s


def _extract_template_pair(raw_text: str) -> str:
    cleaned = _normalize_template_dashes(_strip_project_affixes(raw_text))
    if not cleaned or "-" not in cleaned:
        return ""
    parts = [p.strip() for p in cleaned.split("-") if p.strip()]
    if len(parts) < 2:
        return ""
    p0 = parts[0]
    if "_" in p0:
        sub = [x.strip() for x in p0.split("_") if x.strip()]
        p0 = sub[-1] if sub and re.fullmatch(r"\d+", sub[0]) else (sub[0] if sub else p0)
    p1 = _clean_template_part2(parts[1])
    if not p0 or not p1:
        return ""
    if re.fullmatch(r"\d+", p1) or _NON_TEMPLATE_PART2_RE.match(p1):
        return ""
    return f"{p0}-{p1}"


def extract_canva_template_name(
    project_id: str,
    *,
    col1_name: str = "",
    col7_notes: str = "",
    title_brief: str = "",
) -> str:
    """Infers the Canva template name (e.g. `小溪-黑框男` / `苏兰-神父`) from task name prefix `某某-某某`.

    Priority:
      1. Explicit legacy override in `title_brief` (`模板名,文案内容修改为：...`).
      2. `col1_name` prefix `某某-某某`.
      3. `project_id` (stripping leading index `01_` / `01 ` / `T000054-` and trailing `-flow`).
      4. Single-token `col1_name` paired with first role segment of `col7_notes` (when `col7_notes` has `-` and isn't a `标题:` line).
      5. Clean `col1_name` fallback.
    """
    brief_raw = str(title_brief or "").strip()
    if brief_raw:
        m_exp = _EXPLICIT_BRIEF_TEMPLATE_RE.match(brief_raw)
        if m_exp:
            explicit_tpl = _normalize_template_dashes(m_exp.group(1))
            if explicit_tpl:
                return explicit_tpl

    c1_raw = str(col1_name or "").strip()
    if c1_raw:
        hit = _extract_template_pair(c1_raw)
        if hit:
            return hit

    pid_stripped = _strip_project_affixes(project_id)
    if pid_stripped:
        first_seg = pid_stripped.split("_", 1)[0].strip()
        hit = _extract_template_pair(first_seg)
        if hit:
            return hit

    c1_clean = _normalize_template_dashes(_strip_project_affixes(c1_raw)) if c1_raw else ""
    c7_raw = str(col7_notes or "").strip()
    if c1_clean and "-" not in c1_clean and c7_raw:
        if not re.match(r"^(?:主?标题|文案|title)\s*[:：]", c7_raw, flags=re.IGNORECASE):
            c7_norm = _normalize_template_dashes(c7_raw)
            if "-" in c7_norm:
                p1 = _clean_template_part2(c7_norm.split("-", 1)[0])
                if p1 and len(p1) <= 18 and not re.fullmatch(r"\d+", p1) and not _NON_TEMPLATE_PART2_RE.match(p1):
                    return f"{c1_clean}-{p1}"

    if pid_stripped:
        hit = _extract_template_pair(pid_stripped)
        if hit:
            return hit

    if c1_clean and not re.fullmatch(r"\d+", c1_clean):
        return c1_clean
    return ""


def get_daily_title_cards_dir(title_cards_dir: str | Path = "", *, date_str: str = "") -> Path | None:
    """Returns `<title_cards_dir>/<YYYY-MM-DD>` (avoiding double nesting if path already ends in YYYY-MM-DD)."""
    tdir_str = str(title_cards_dir or "").strip()
    if not tdir_str or tdir_str.startswith(("\\\\", "//")):
        return None
    base = Path(tdir_str)
    if _DATE_FOLDER_RE.fullmatch(base.name):
        return base
    day = str(date_str or "").strip() or datetime.now().strftime("%Y-%m-%d")
    return base / day


def suggest_title_card_output_path(
    project_id: str,
    *,
    title_cards_dir: str | Path = "",
    project_dir: str | Path = "",
    date_str: str = "",
) -> Path:
    """Computes the canonical output PNG path for an AI-designed Canva title card.
    When `title_cards_dir` is set, outputs inside daily date subfolder `<title_cards_dir>/YYYY-MM-DD/<project_id>_title_card.png`.
    """
    safe_pid = re.sub(r'[<>:"/\\|?*]+', "_", str(project_id or "title").strip()).strip(" .") or "title"
    filename = f"{safe_pid}_title_card.png"
    daily_dir = get_daily_title_cards_dir(title_cards_dir, date_str=date_str)
    if daily_dir is not None:
        return daily_dir / filename
    pdir_str = str(project_dir or "").strip()
    if pdir_str:
        return Path(pdir_str) / "merged_output" / "cards" / filename
    return Path(filename)


def resolve_title_card_file(
    project_id: str,
    *,
    explicit_path: str = "",
    title_cards_dir: str | Path = "",
    project_dir: str | Path = "",
    dir_cache: dict | None = None,
) -> str:
    """Finds an existing title card PNG from explicit path, dated subfolders under `title_cards_dir` (newest first),
    root `title_cards_dir`, or project folder.
    """
    raw = str(explicit_path or "").strip()
    if raw and not raw.startswith(("\\\\", "//")):
        p = Path(raw)
        if _is_safe_local_card_path(p):
            return str(p.resolve())

    safe_pid = re.sub(r'[<>:"/\\|?*]+', "_", str(project_id or "").strip()).strip(" .")
    if not safe_pid:
        return ""
    search_dirs: list[Path] = []

    tdir_str = str(title_cards_dir or "").strip()
    if tdir_str and not tdir_str.startswith(("\\\\", "//")):
        tdirs_key = ("title_search_dirs", os.path.normcase(tdir_str))
        if dir_cache is not None and tdirs_key in dir_cache:
            search_dirs.extend(dir_cache[tdirs_key])
        else:
            tdirs: list[Path] = []
            tbase = Path(tdir_str)
            if tbase.is_dir() and not tbase.is_symlink():
                if _DATE_FOLDER_RE.fullmatch(tbase.name):
                    tdirs.append(tbase)
                else:
                    # 1. Today's date subfolder first, then other YYYY-MM-DD subfolders newest-first
                    today_dir = tbase / datetime.now().strftime("%Y-%m-%d")
                    dated_dirs: list[Path] = []
                    root_files_map: dict[str, Path] = {}
                    root_norm_files: dict[str, Path] = {}
                    try:
                        for sub in tbase.iterdir():
                            if sub.is_symlink():
                                continue
                            if sub.is_dir():
                                if _DATE_FOLDER_RE.fullmatch(sub.name):
                                    dated_dirs.append(sub)
                            elif dir_cache is not None and _is_safe_local_card_path(sub):
                                root_files_map[sub.name.lower()] = sub
                                fnorm = _norm_key(sub.stem)
                                if fnorm not in root_norm_files:
                                    root_norm_files[fnorm] = sub
                    except OSError:
                        pass
                    if dir_cache is not None:
                        dir_cache[("title_dir_files", os.path.normcase(str(tbase)))] = (
                            root_files_map,
                            root_norm_files,
                        )
                    dated_dirs.sort(key=lambda d: d.name, reverse=True)
                    if today_dir in dated_dirs:
                        dated_dirs.remove(today_dir)
                        tdirs.append(today_dir)
                    tdirs.extend(dated_dirs)
                    # 2. Root title_cards_dir (backward compatibility with legacy flat files)
                    tdirs.append(tbase)
            if dir_cache is not None:
                dir_cache[tdirs_key] = tdirs
            search_dirs.extend(tdirs)

    if project_dir:
        pcard = Path(str(project_dir)) / "merged_output" / "cards"
        if pcard.is_dir() and not pcard.is_symlink():
            search_dirs.append(pcard)

    pid_norm = _norm_key(safe_pid)
    for dp in search_dirs:
        dp_key = ("title_dir_files", os.path.normcase(str(dp)))
        if dir_cache is not None and dp_key in dir_cache:
            files_map, norm_files = dir_cache[dp_key]
        else:
            files_map = {}
            norm_files = {}
            try:
                for f in dp.iterdir():
                    if not _is_safe_local_card_path(f):
                        continue
                    files_map[f.name.lower()] = f
                    fnorm = _norm_key(f.stem)
                    if fnorm not in norm_files:
                        norm_files[fnorm] = f
            except OSError:
                pass
            if dir_cache is not None:
                dir_cache[dp_key] = (files_map, norm_files)

        for ext in CARD_IMAGE_EXTENSIONS:
            for stem_cand in (f"{safe_pid}_title_card", safe_pid):
                hit = files_map.get(f"{stem_cand}{ext}".lower())
                if hit is not None:
                    return str(hit.resolve())
        for nkey in (pid_norm, f"{pid_norm}titlecard"):
            hit = norm_files.get(nkey)
            if hit is not None:
                return str(hit.resolve())
    return ""


def build_reels_card_overlays(
    project_model: Any,
    *,
    title_cards_dir: str | Path = "",
    phone_cards_dir: str | Path = "",
    merged_words: list[dict] | None = None,
    srt_path: str | Path = "",
    video_duration: float = 0.0,
    dir_cache: dict | None = None,
) -> dict:
    """Computes full card status and normalized overlay descriptors (Title Card + Phone Card) for a project."""
    pid = str(getattr(project_model, "project_id", "") or "")
    pdir = getattr(project_model, "project_dir", "")
    title_brief = str(getattr(project_model, "title_brief", "") or "").strip()
    explicit_spoken = str(getattr(project_model, "title_spoken_text", "") or "").strip()
    spoken_text = explicit_spoken or extract_title_spoken_text(title_brief)

    title_png = resolve_title_card_file(
        pid,
        explicit_path=str(getattr(project_model, "title_card_path", "") or ""),
        title_cards_dir=title_cards_dir,
        project_dir=pdir,
        dir_cache=dir_cache,
    )
    explicit_end = getattr(project_model, "title_card_end_sec", None)
    if explicit_end is not None and float(explicit_end) > 0:
        title_end_sec = round(float(explicit_end), 2)
        if video_duration and video_duration > 0.5:
            title_end_sec = min(title_end_sec, round(float(video_duration), 2))
        align_source = "manual"
    else:
        title_end_sec, align_source = compute_title_card_end_sec(
            spoken_text,
            merged_words=merged_words,
            srt_path=srt_path,
            video_duration=video_duration,
        )

    phone_name = str(getattr(project_model, "phone_card_name", "") or "").strip()
    explicit_phone_path = str(getattr(project_model, "phone_card_path", "") or "").strip()
    phone_png = ""
    if explicit_phone_path and _is_safe_local_card_path(Path(explicit_phone_path)):
        phone_png = str(Path(explicit_phone_path).resolve())
    elif phone_name:
        phone_png = resolve_phone_card_file(phone_name, phone_cards_dir, dir_cache=dir_cache)
    if not phone_png and phone_cards_dir:
        phone_png = resolve_phone_card_for_task(
            pid,
            phone_cards_dir=phone_cards_dir,
            phone_card_name=phone_name,
            col1_name=str(getattr(project_model, "col1_name", "") or ""),
            col7_notes=str(getattr(project_model, "col7_notes", "") or ""),
            title_brief=title_brief,
            dir_cache=dir_cache,
        )

    raw_pstart = getattr(project_model, "phone_card_start_sec", 30.0)
    phone_start_sec = max(0.0, float(raw_pstart if raw_pstart is not None else 30.0))
    phone_end_sec = round(float(video_duration), 2) if (video_duration and video_duration > 0) else 0.0

    overlays: list[dict] = []
    if title_png and title_end_sec > 0.1:
        overlays.append({
            "id": "fc_title_card",
            "type": "image",
            "label": "🏷️ 标题卡片",
            "filePath": title_png,
            "startTime": 0.0,
            "endTime": title_end_sec,
            "fullFrame": True,
            "_flowcueCardKind": "title_card",
        })

    phone_active = bool(phone_png and (phone_end_sec <= 0 or phone_end_sec > phone_start_sec + 0.1))
    if phone_active:
        overlays.append({
            "id": "fc_phone_card",
            "type": "image",
            "label": f"📞 电话卡片({phone_name or Path(phone_png).stem})",
            "filePath": phone_png,
            "startTime": phone_start_sec,
            "endTime": phone_end_sec,  # 0 means "until end of video" when duration resolved in renderer
            "fullFrame": True,
            "_flowcueCardKind": "phone_card",
        })

    return {
        "project_id": pid,
        "title_brief": title_brief,
        "title_spoken_text": spoken_text,
        "title_card_path": title_png,
        "title_card_end_sec": title_end_sec,
        "title_card_align_source": align_source,
        "phone_card_name": phone_name,
        "phone_card_path": phone_png,
        "phone_card_start_sec": phone_start_sec,
        "phone_card_end_sec": phone_end_sec,
        "phone_card_skipped_short": bool(phone_png and phone_end_sec > 0 and phone_end_sec <= phone_start_sec + 0.1),
        "overlays": overlays,
    }


# ═══════════════════════════════════════════════════════════════════════════
# Pure-Software Batch Reels One-Click Auto-Configure Engine
#   1. Subtitle Preset matching by task name (`某某-某某` + longest-prefix fallback)
#   2. Dated Title Card PNG matching with duplicate sequence numbering (`名`, `名 2`/`名-2`, `名 3`/`名-3`)
#   3. Exact Title Card end timestamp alignment (0s -> spoken title end) + opening subtitle trim cutoff
#   4. Phone Card PNG matching (flat dir without date, shared across duplicate tasks, 30s -> end)
# ═══════════════════════════════════════════════════════════════════════════

_DATE_TAIL_RE = re.compile(r"20\d{2}[-_.]\d{2}[-_.]\d{2}$")
_CARD_SEQ_PAREN_RE = re.compile(r"^(?P<base>.+?)\s*[(\（](?P<num>[1-9]\d?)[)\）]$")
_CARD_SEQ_SPACE_RE = re.compile(r"^(?P<base>.+?)\s+(?P<num>[1-9]\d?)$")
_CARD_SEQ_DASH_RE = re.compile(r"^(?P<base>.+?)[-_](?P<num>[1-9]\d?)$")
_VIDEO_TAIL_RE = re.compile(r"(?:_成片)?(?:\.(?:mp4|mov|mkv|webm|avi|m4v|srt))+$", re.IGNORECASE)


def _clean_task_display_stem(raw_name: str) -> str:
    s = str(raw_name or "").strip()
    if not s:
        return ""
    s = _VIDEO_TAIL_RE.sub("", s).strip()
    return _normalize_template_dashes(_strip_project_affixes(s))


def _collect_task_match_queries(
    task_name: str,
    *,
    col1_name: str = "",
    col7_notes: str = "",
    title_brief: str = "",
) -> tuple[str, list[str]]:
    """Returns `(primary_template_name, ordered_query_strings)` for preset / card matching."""
    cleaned_name = _VIDEO_TAIL_RE.sub("", str(task_name or "").strip()).strip()
    tpl = extract_canva_template_name(
        cleaned_name,
        col1_name=col1_name,
        col7_notes=col7_notes,
        title_brief=title_brief,
    )
    c1_clean = _clean_task_display_stem(col1_name) if col1_name else ""
    full_clean = _clean_task_display_stem(cleaned_name)
    queries: list[str] = []
    for q in (tpl, c1_clean, full_clean):
        qs = str(q or "").strip()
        if qs and qs not in queries:
            queries.append(qs)
    return tpl, queries


def _match_best_candidate_key(
    queries: list[str],
    candidates: list[tuple[str, Any]],
    *,
    prefer_keyword: str = "",
) -> Any | None:
    """Matches task queries against `[(candidate_label, payload), ...]` using deterministic priority:
      1. Exact dash-normalized match (case-insensitive)
      2. Exact `_norm_key` match (ignores spaces / `-` / `_`)
      3. Longest candidate prefix match against task query (handles `小溪-光头男埃及` -> `小溪-光头男`)
      4. Unique query prefix match against candidate (handles `小溪-黑框男` -> `小溪-黑框男-字幕`)
      5. Unique query substring match (len >= 3)
    """
    if not queries or not candidates:
        return None

    prepared: list[tuple[str, str, str, Any]] = []
    for label, payload in candidates:
        lbl = str(label or "").strip()
        if not lbl:
            continue
        prepared.append((lbl, _normalize_template_dashes(lbl).lower(), _norm_key(lbl), payload))
    if not prepared:
        return None

    q_dash_list = [_normalize_template_dashes(q).lower() for q in queries if str(q or "").strip()]
    q_norm_list = [_norm_key(q) for q in queries if _norm_key(q)]

    # 1. Exact dash-normalized match
    for qd in q_dash_list:
        for _lbl, pd, _pn, payload in prepared:
            if pd == qd:
                return payload

    # 2. Exact _norm_key match
    for qn in q_norm_list:
        for _lbl, _pd, pn, payload in prepared:
            if pn and pn == qn:
                return payload

    # 3. Longest candidate prefix match against any task query
    prefix_hits: list[tuple[int, int, Any]] = []
    for q_idx, qn in enumerate(q_norm_list):
        if len(qn) < 2:
            continue
        for _lbl, pd, pn, payload in prepared:
            if len(pn) < 2:
                continue
            if qn.startswith(pn):
                has_dash_bonus = 1 if "-" in pd else 0
                prefix_hits.append((len(pn), has_dash_bonus * 10 - q_idx, payload))
    if prefix_hits:
        prefix_hits.sort(key=lambda x: (x[0], x[1]), reverse=True)
        top_len = prefix_hits[0][0]
        top_same_len = [x for x in prefix_hits if x[0] == top_len]
        # Deduplicate by payload identity/str
        unique_top: list[Any] = []
        seen_ids: set[str] = set()
        for _l, _b, pl in top_same_len:
            key = str(pl)
            if key not in seen_ids:
                seen_ids.add(key)
                unique_top.append(pl)
        if len(unique_top) == 1:
            return unique_top[0]

    # 4. Query prefix inside candidate (e.g. `小溪-黑框男` -> `小溪-黑框男-字幕`)
    for qn in q_norm_list:
        if len(qn) < 3:
            continue
        hits = [(lbl, payload) for lbl, _pd, pn, payload in prepared if pn.startswith(qn)]
        if len(hits) == 1:
            return hits[0][1]
        if len(hits) > 1 and prefer_keyword:
            kw_hits = [pl for lbl, pl in hits if prefer_keyword in lbl]
            if len(kw_hits) == 1:
                return kw_hits[0]

    # 5. Unique substring match (len >= 3)
    for qn in q_norm_list:
        if len(qn) < 3:
            continue
        hits = [payload for _lbl, _pd, pn, payload in prepared if qn in pn]
        if len(hits) == 1:
            return hits[0]

    # 6. Same operator prefix (`某某-`) + identical alphanumeric/CJK right-hand token set
    #    e.g. `舒冉-神父-020` <-> `舒冉-020神父`
    def _split_op_and_tokens(dash_str: str) -> tuple[str, set[str]]:
        if "-" not in dash_str:
            return "", set()
        op, rest = dash_str.split("-", 1)
        toks = set(re.findall(r"[a-z]+|\d+|[\u4e00-\u9fff]+", rest))
        return op.strip(), toks

    for qd in q_dash_list:
        q_op, q_toks = _split_op_and_tokens(qd)
        if not q_op or len(q_toks) < 2:
            continue
        tok_hits: list[Any] = []
        for _lbl, pd, _pn, payload in prepared:
            p_op, p_toks = _split_op_and_tokens(pd)
            if p_op == q_op and p_toks and p_toks.issubset(q_toks):
                tok_hits.append((len(p_toks), payload))
        if tok_hits:
            tok_hits.sort(key=lambda x: x[0], reverse=True)
            best_n = tok_hits[0][0]
            best_vals = list({str(pl): pl for n, pl in tok_hits if n == best_n}.values())
            if len(best_vals) == 1:
                return best_vals[0]

    return None


def match_subtitle_preset_for_task(
    task_name: str,
    available_presets: list[str],
    *,
    col1_name: str = "",
    col7_notes: str = "",
    title_brief: str = "",
) -> str:
    """Matches the best Batch Reels subtitle preset name for a task based on its `某某-某某` prefix."""
    clean_presets = [str(p or "").strip() for p in (available_presets or []) if str(p or "").strip()]
    if not clean_presets:
        return ""
    _tpl, queries = _collect_task_match_queries(
        task_name,
        col1_name=col1_name,
        col7_notes=col7_notes,
        title_brief=title_brief,
    )
    hit = _match_best_candidate_key(
        queries,
        [(p, p) for p in clean_presets],
        prefer_keyword="字幕",
    )
    return str(hit or "")


def _scan_flat_card_images(base_dir: Path, *, max_depth: int = 1) -> list[Path]:
    """Safely lists card image files inside `base_dir` (top level + optional 1-level subdirs, skipping symlinks)."""
    if not base_dir.is_dir() or base_dir.is_symlink():
        return []
    found: list[Path] = []
    try:
        for item in sorted(base_dir.iterdir(), key=lambda p: p.name.lower()):
            if item.is_symlink() or item.name.startswith("."):
                continue
            if item.is_file() and item.suffix.lower() in CARD_IMAGE_EXTENSIONS:
                found.append(item)
            elif max_depth >= 1 and item.is_dir():
                try:
                    for sub in sorted(item.iterdir(), key=lambda p: p.name.lower()):
                        if not sub.is_symlink() and sub.is_file() and sub.suffix.lower() in CARD_IMAGE_EXTENSIONS:
                            found.append(sub)
                except OSError:
                    pass
    except OSError:
        return []
    return found


def resolve_phone_card_for_task(
    task_name: str,
    *,
    phone_cards_dir: str | Path = "",
    phone_card_name: str = "",
    explicit_path: str = "",
    col1_name: str = "",
    col7_notes: str = "",
    title_brief: str = "",
    dir_cache: dict | None = None,
) -> str:
    """Resolves a shared Phone Card PNG (no date subfolder; reused across duplicate tasks of same template)."""
    raw_exp = str(explicit_path or "").strip()
    if raw_exp and not raw_exp.startswith(("\\\\", "//")):
        p = Path(raw_exp)
        if _is_safe_local_card_path(p):
            return str(p.resolve())

    if str(phone_card_name or "").strip():
        hit_named = resolve_phone_card_file(phone_card_name, phone_cards_dir, dir_cache=dir_cache)
        if hit_named:
            return hit_named

    dir_str = str(phone_cards_dir or "").strip()
    if not dir_str or dir_str.startswith(("\\\\", "//")):
        return ""
    cache_key = ("phone_flat_cands", os.path.normcase(dir_str))
    if dir_cache is not None and cache_key in dir_cache:
        cands = dir_cache[cache_key]
    else:
        base_dir = Path(dir_str)
        files = _scan_flat_card_images(base_dir, max_depth=1)
        cands = [(f.stem, str(f.resolve())) for f in files]
        if dir_cache is not None:
            dir_cache[cache_key] = cands
    if not cands:
        return ""

    _tpl, queries = _collect_task_match_queries(
        task_name,
        col1_name=col1_name,
        col7_notes=col7_notes,
        title_brief=title_brief,
    )
    if str(phone_card_name or "").strip():
        queries = [str(phone_card_name).strip()] + queries

    hit = _match_best_candidate_key(queries, cands, prefer_keyword="电话")
    return str(hit or "")


def parse_numbered_card_stem(stem: str, *, unnumbered_norm_bases: set[str] | None = None) -> tuple[str, int]:
    """Parses a title card filename stem into `(normalized_base_name, sequence_number)`.

    Examples:
      - `小溪-黑框男`        -> (`小溪-黑框男`, 1)
      - `小溪-黑框男 2`      -> (`小溪-黑框男`, 2)
      - `小溪-黑框男-2`      -> (`小溪-黑框男`, 2)
      - `小溪-黑框男_2`      -> (`小溪-黑框男`, 2)
      - `小溪-黑框男(2)`     -> (`小溪-黑框男`, 2)
      - `陈渺-男2号`         -> (`陈渺-男2号`, 1)
      - `陈渺-男2号 2`       -> (`陈渺-男2号`, 2)
      - `陈渺-男2号-2`       -> (`陈渺-男2号`, 2)
      - `苏兰-神父-2026-12-14` -> (`苏兰-神父-2026-12-14`, 1)
    """
    raw = str(stem or "").strip()
    if not raw:
        return "", 1
    if _DATE_TAIL_RE.search(raw):
        return _normalize_template_dashes(raw), 1

    m_par = _CARD_SEQ_PAREN_RE.match(raw)
    if m_par:
        base = _normalize_template_dashes(m_par.group("base"))
        num = int(m_par.group("num"))
        if base:
            return base, num

    m_sp = _CARD_SEQ_SPACE_RE.match(raw)
    if m_sp:
        base = _normalize_template_dashes(m_sp.group("base"))
        num = int(m_sp.group("num"))
        if base:
            return base, num

    m_dash = _CARD_SEQ_DASH_RE.match(raw)
    if m_dash:
        raw_base = m_dash.group("base").strip()
        base = _normalize_template_dashes(raw_base)
        num = int(m_dash.group("num"))
        if base:
            # If base already contains `-`/`_` (e.g. `小溪-黑框男` from `小溪-黑框男-2`),
            # or an unnumbered sibling card `base.png` exists in the same folder, treat trailing digit as sequence.
            has_sep_in_base = ("-" in base) or ("_" in raw_base)
            has_unnumbered = bool(unnumbered_norm_bases and _norm_key(base) in unnumbered_norm_bases)
            if has_sep_in_base or has_unnumbered:
                return base, num

    return _normalize_template_dashes(raw), 1


def _list_title_card_search_dirs(title_cards_dir: str | Path = "", *, date_str: str = "") -> list[Path]:
    """Returns ordered title card directories: today's YYYY-MM-DD -> other YYYY-MM-DD newest-first -> root."""
    tdir_str = str(title_cards_dir or "").strip()
    if not tdir_str or tdir_str.startswith(("\\\\", "//")):
        return []
    tbase = Path(tdir_str)
    if not tbase.is_dir() or tbase.is_symlink():
        return []
    if _DATE_FOLDER_RE.fullmatch(tbase.name):
        return [tbase]

    day = str(date_str or "").strip() or datetime.now().strftime("%Y-%m-%d")
    today_dir = tbase / day
    dated_dirs: list[Path] = []
    try:
        for sub in tbase.iterdir():
            if sub.is_dir() and not sub.is_symlink() and _DATE_FOLDER_RE.fullmatch(sub.name):
                dated_dirs.append(sub)
    except OSError:
        pass
    dated_dirs.sort(key=lambda d: d.name, reverse=True)
    search_dirs: list[Path] = []
    if today_dir in dated_dirs:
        dated_dirs.remove(today_dir)
        search_dirs.append(today_dir)
    search_dirs.extend(dated_dirs)
    search_dirs.append(tbase)
    return search_dirs


def _index_title_card_dir(dp: Path) -> dict[str, dict[str, Any]]:
    """Indexes images inside one directory by normalized base name -> {display_base, by_seq: {1: Path, 2: Path, ...}}."""
    files = _scan_flat_card_images(dp, max_depth=0)
    if not files:
        return {}

    # Pass 1: collect clearly unnumbered bases so single-token `Name-2` knows whether `Name.png` exists
    unnumbered_norms: set[str] = set()
    for f in files:
        st = f.stem.strip()
        if not (
            _CARD_SEQ_PAREN_RE.match(st)
            or _CARD_SEQ_SPACE_RE.match(st)
            or _CARD_SEQ_DASH_RE.match(st)
        ):
            nk = _norm_key(_normalize_template_dashes(st))
            if nk:
                unnumbered_norms.add(nk)

    catalog: dict[str, dict[str, Any]] = {}
    for f in files:
        base, seq = parse_numbered_card_stem(f.stem, unnumbered_norm_bases=unnumbered_norms)
        nk = _norm_key(base)
        if not nk:
            continue
        entry = catalog.setdefault(nk, {"display_base": base, "by_seq": {}})
        # Prefer PNG over JPG/WEBP if both exist for the same sequence slot
        existing = entry["by_seq"].get(seq)
        if existing is None or (existing.suffix.lower() != ".png" and f.suffix.lower() == ".png"):
            entry["by_seq"][seq] = f
        if seq == 1:
            entry["display_base"] = base
    return catalog


def resolve_title_cards_batch(
    task_descriptors: list[dict[str, Any]],
    *,
    title_cards_dir: str | Path = "",
    date_str: str = "",
) -> list[dict[str, Any]]:
    """Resolves Title Card PNG paths for an ordered list of tasks.

    For duplicate tasks sharing the same `某某-某某` template name:
      - 1st occurrence -> `某某-某某.png`
      - 2nd occurrence -> `某某-某某 2.png` / `某某-某某-2.png` / `某某-某某_2.png` / `某某-某某(2).png`
      - 3rd occurrence -> `某某-某某 3.png` / `某某-某某-3.png` / ...
    Never silently assigns card #1 to occurrence #2 when card #2 is missing.
    """
    search_dirs = _list_title_card_search_dirs(title_cards_dir, date_str=date_str)
    dir_catalogs: list[tuple[Path, dict[str, dict[str, Any]]]] = [
        (dp, _index_title_card_dir(dp)) for dp in search_dirs
    ]
    dir_catalogs = [(dp, cat) for dp, cat in dir_catalogs if cat]

    # Per (dir_key, base_norm) sequential occurrence counter
    occ_counter: dict[tuple[str, str], int] = {}
    used_paths: set[str] = set()
    results: list[dict[str, Any]] = []

    for desc in task_descriptors or []:
        task_name = str(desc.get("task_name") or desc.get("project_id") or desc.get("file_name") or "").strip()
        project_id = str(desc.get("project_id") or "").strip()
        project_dir = str(desc.get("project_dir") or "").strip()
        explicit_path = str(desc.get("explicit_title_card_path") or "").strip()
        col1_name = str(desc.get("col1_name") or "").strip()
        col7_notes = str(desc.get("col7_notes") or "").strip()
        title_brief = str(desc.get("title_brief") or "").strip()

        tpl_name, queries = _collect_task_match_queries(
            task_name or project_id,
            col1_name=col1_name,
            col7_notes=col7_notes,
            title_brief=title_brief,
        )

        # Priority 1: Explicit project-saved title_card_path
        if explicit_path and not explicit_path.startswith(("\\\\", "//")):
            ep = Path(explicit_path)
            if _is_safe_local_card_path(ep):
                resolved_ep = str(ep.resolve())
                used_paths.add(resolved_ep.lower())
                results.append({
                    "path": resolved_ep,
                    "match_mode": "explicit",
                    "template_name": tpl_name,
                    "occurrence": 1,
                    "warning": "",
                })
                continue

        # Priority 2: Exact project_id card file (`<project_id>_title_card.png` / `<project_id>.png`)
        pid_hit = ""
        if project_id:
            pid_hit = resolve_title_card_file(
                project_id,
                explicit_path="",
                title_cards_dir=title_cards_dir,
                project_dir=project_dir,
            )
            if pid_hit and pid_hit.lower() not in used_paths:
                used_paths.add(pid_hit.lower())
                results.append({
                    "path": pid_hit,
                    "match_mode": "project_id",
                    "template_name": tpl_name,
                    "occurrence": 1,
                    "warning": "",
                })
                continue

        # Priority 3: Dated folder template-name (`某某-某某`) + duplicate occurrence sequence (1, 2, 3...)
        matched_dir: Path | None = None
        matched_base_norm = ""
        matched_entry: dict[str, Any] | None = None
        for dp, cat in dir_catalogs:
            cands = [(entry["display_base"], nk) for nk, entry in cat.items()]
            hit_nk = _match_best_candidate_key(queries, cands)
            if hit_nk and hit_nk in cat:
                matched_dir = dp
                matched_base_norm = str(hit_nk)
                matched_entry = cat[hit_nk]
                break

        if matched_dir is not None and matched_entry is not None:
            dir_key = str(matched_dir.resolve()).lower()
            slot_key = (dir_key, matched_base_norm)
            occ = occ_counter.get(slot_key, 0) + 1
            occ_counter[slot_key] = occ
            display_base = str(matched_entry.get("display_base") or tpl_name)
            by_seq: dict[int, Path] = matched_entry.get("by_seq") or {}

            chosen_file: Path | None = by_seq.get(occ)
            while chosen_file is not None and _is_safe_local_card_path(chosen_file) and str(chosen_file.resolve()).lower() in used_paths:
                occ += 1
                occ_counter[slot_key] = occ
                chosen_file = by_seq.get(occ)
            if chosen_file is not None and _is_safe_local_card_path(chosen_file):
                resolved_path = str(chosen_file.resolve())
                used_paths.add(resolved_path.lower())
                results.append({
                    "path": resolved_path,
                    "match_mode": "template_seq",
                    "template_name": display_base,
                    "occurrence": occ,
                    "date_folder": matched_dir.name,
                    "warning": "",
                })
                continue

            # Occurrence slot missing: do NOT reuse #1 for duplicate #2/#3!
            if occ >= 2:
                warn = f"第 {occ} 个「{display_base}」在 {matched_dir.name} 中未找到序号 {occ} 的标题卡（如 {display_base} {occ}.png 或 {display_base}-{occ}.png）"
            else:
                warn = f"在 {matched_dir.name} 中未找到「{display_base}」主标题卡"
            results.append({
                "path": "",
                "match_mode": "missing_seq",
                "template_name": display_base,
                "occurrence": occ,
                "date_folder": matched_dir.name,
                "warning": warn,
            })
            continue

        # Not found anywhere
        results.append({
            "path": "",
            "match_mode": "none",
            "template_name": tpl_name,
            "occurrence": 0,
            "warning": f"未在标题卡片目录中找到匹配「{tpl_name or task_name}」的图片" if str(title_cards_dir or "").strip() else "未配置标题卡片目录",
        })

    return results


def plan_batch_reels_auto_configure(
    reels_tasks: list[dict[str, Any]],
    *,
    available_subtitle_presets: list[str] | None = None,
    project_lookup_by_video: dict[str, dict[str, Any]] | None = None,
    title_cards_dir: str | Path = "",
    phone_cards_dir: str | Path = "",
    date_str: str = "",
    apply_subtitle_preset: bool = True,
    apply_title_card: bool = True,
    trim_leading_subtitles: bool = True,
    apply_phone_card: bool = True,
    phone_card_start_sec: float = 30.0,
) -> dict[str, Any]:
    """Pure-software Batch Reels One-Click Auto-Configure planner.

    Computes deterministic per-task actions for every task currently loaded in Batch Reels:
      - `subtitle_preset`: matched from `available_subtitle_presets` using `某某-某某`
      - `title_card`: dated PNG matched with duplicate sequence numbering (`名`, `名 2`/`名-2`, `名 3`/`名-3`) + aligned `0s -> end_sec`
      - `trim_subtitle_before_sec`: exact cutoff to hide/delete opening subtitles during Title Card display
      - `phone_card`: shared PNG from flat `phone_cards_dir` (no date subfolder, reused across duplicates, `30s -> end`)
    """
    norm_lookup: dict[str, dict[str, Any]] = {}
    for k, v in (project_lookup_by_video or {}).items():
        nk = str(k or "").replace("\\", "/").strip().lower()
        if nk and isinstance(v, dict):
            norm_lookup[nk] = v

    # Enrich each live Reels task with linked FlowCue project metadata when available
    enriched_tasks: list[dict[str, Any]] = []
    title_descriptors: list[dict[str, Any]] = []
    for pos, rt in enumerate(reels_tasks or []):
        if not isinstance(rt, dict):
            continue
        video_path = str(rt.get("videoPath") or rt.get("bgPath") or rt.get("video_path") or "").strip()
        norm_vp = video_path.replace("\\", "/").strip().lower()
        linked = norm_lookup.get(norm_vp) or {}

        file_name = str(rt.get("fileName") or (Path(video_path).name if video_path else "")).strip()
        base_name = str(rt.get("baseName") or rt.get("customExportName") or "").strip()
        project_id = str(linked.get("project_id") or linked.get("project_name") or "").strip()
        project_dir = str(linked.get("project_dir") or "").strip()
        col1_name = str(linked.get("col1_name") or "").strip()
        col7_notes = str(linked.get("col7_notes") or "").strip()
        title_brief = str(linked.get("title_brief") or "").strip()
        explicit_spoken = str(linked.get("title_spoken_text") or "").strip()
        explicit_title_png = str(linked.get("title_card_path") or "").strip()
        explicit_title_end = linked.get("title_card_end_sec")
        phone_card_name = str(linked.get("phone_card_name") or "").strip()
        explicit_phone_png = str(linked.get("phone_card_path") or "").strip()
        srt_path = str(rt.get("srtPath") or linked.get("srt_path") or "").strip()
        merged_words = linked.get("words") if isinstance(linked.get("words"), list) else []
        live_segments = rt.get("segments") if isinstance(rt.get("segments"), list) else []

        duration = float(rt.get("duration") or linked.get("duration") or 0.0)
        if duration <= 0 and live_segments:
            try:
                duration = max(float(s.get("end") or 0.0) for s in live_segments if isinstance(s, dict))
            except Exception:
                duration = 0.0

        task_name = project_id or base_name or file_name or f"任务_{pos + 1}"
        tpl_name, _ = _collect_task_match_queries(
            task_name,
            col1_name=col1_name,
            col7_notes=col7_notes,
            title_brief=title_brief,
        )

        enriched_tasks.append({
            "task_index": int(rt.get("index", pos)),
            "task_id": str(rt.get("id") or ""),
            "task_name": task_name,
            "file_name": file_name,
            "video_path": video_path,
            "project_id": project_id,
            "project_dir": project_dir,
            "template_name": tpl_name,
            "col1_name": col1_name,
            "col7_notes": col7_notes,
            "title_brief": title_brief,
            "title_spoken_text": explicit_spoken or extract_title_spoken_text(title_brief),
            "explicit_title_end": explicit_title_end,
            "phone_card_name": phone_card_name,
            "explicit_phone_png": explicit_phone_png,
            "srt_path": srt_path,
            "merged_words": merged_words,
            "segments": live_segments,
            "duration": duration,
        })
        title_descriptors.append({
            "task_name": task_name,
            "file_name": file_name,
            "project_id": project_id,
            "project_dir": project_dir,
            "explicit_title_card_path": explicit_title_png,
            "col1_name": col1_name,
            "col7_notes": col7_notes,
            "title_brief": title_brief,
        })

    # Batch-resolve all title cards in exact task order (handles 1, 2, 3 duplicate sequence)
    title_matches = (
        resolve_title_cards_batch(
            title_descriptors,
            title_cards_dir=title_cards_dir,
            date_str=date_str,
        )
        if apply_title_card
        else [{"path": "", "match_mode": "disabled", "template_name": "", "occurrence": 0, "warning": ""} for _ in enriched_tasks]
    )

    plans: list[dict[str, Any]] = []
    stats = {
        "total_tasks": len(enriched_tasks),
        "subtitle_matched": 0,
        "title_card_matched": 0,
        "subtitle_trim_planned": 0,
        "phone_card_matched": 0,
        "phone_card_skipped_short": 0,
        "warnings_count": 0,
    }

    for et, tm in zip(enriched_tasks, title_matches):
        warnings: list[str] = []
        overlays: list[dict[str, Any]] = []

        # 1. Subtitle preset
        matched_sub_preset = ""
        if apply_subtitle_preset:
            matched_sub_preset = match_subtitle_preset_for_task(
                et["task_name"],
                available_subtitle_presets or [],
                col1_name=et["col1_name"],
                col7_notes=et["col7_notes"],
                title_brief=et["title_brief"],
            )
            if matched_sub_preset:
                stats["subtitle_matched"] += 1
            else:
                warnings.append(f"未匹配到字幕预设（基准名: {et['template_name'] or et['task_name']}）")

        # 2. Title card + aligned timeline (0s -> spoken title end) + opening subtitle cutoff
        title_png = str(tm.get("path") or "")
        title_end_sec = 0.0
        title_align_src = ""
        trim_cutoff_sec = 0.0

        if apply_title_card:
            if title_png:
                stats["title_card_matched"] += 1
                exp_end = et["explicit_title_end"]
                if exp_end is not None and float(exp_end) > 0:
                    title_end_sec = round(float(exp_end), 2)
                    if et["duration"] > 0.5:
                        title_end_sec = min(title_end_sec, round(float(et["duration"]), 2))
                    title_align_src = "manual"
                else:
                    title_end_sec, title_align_src = compute_title_card_end_sec(
                        et["title_spoken_text"],
                        merged_words=et["merged_words"],
                        srt_path=et["srt_path"],
                        segments=et["segments"],
                        video_duration=et["duration"],
                    )
                if title_end_sec > 0.1:
                    overlays.append({
                        "id": "fc_title_card",
                        "type": "image",
                        "label": f"🏷️ 标题卡片({Path(title_png).stem})",
                        "filePath": title_png,
                        "startTime": 0.0,
                        "endTime": title_end_sec,
                        "fullFrame": True,
                        "_flowcueCardKind": "title_card",
                    })
                    if trim_leading_subtitles:
                        trim_cutoff_sec = title_end_sec
                        stats["subtitle_trim_planned"] += 1
            elif tm.get("warning"):
                warnings.append(str(tm["warning"]))

        # 3. Phone card (flat dir, reused across duplicates, fixed 30.0s -> end)
        phone_png = ""
        phone_skipped_short = False
        p_start = max(0.0, float(phone_card_start_sec))
        p_end = round(float(et["duration"]), 2) if et["duration"] > 0 else 0.0

        if apply_phone_card:
            phone_png = resolve_phone_card_for_task(
                et["task_name"],
                phone_cards_dir=phone_cards_dir,
                phone_card_name=et["phone_card_name"],
                explicit_path=et["explicit_phone_png"],
                col1_name=et["col1_name"],
                col7_notes=et["col7_notes"],
                title_brief=et["title_brief"],
            )
            if phone_png:
                if p_end > 0 and p_end <= p_start + 0.1:
                    phone_skipped_short = True
                    stats["phone_card_skipped_short"] += 1
                else:
                    stats["phone_card_matched"] += 1
                    overlays.append({
                        "id": "fc_phone_card",
                        "type": "image",
                        "label": f"📞 电话卡片({Path(phone_png).stem})",
                        "filePath": phone_png,
                        "startTime": p_start,
                        "endTime": p_end,  # 0 = until video end
                        "fullFrame": True,
                        "_flowcueCardKind": "phone_card",
                    })
            else:
                warnings.append(
                    f"未匹配到电话卡片（基准名: {et['phone_card_name'] or et['template_name'] or et['task_name']}）"
                    if str(phone_cards_dir or "").strip()
                    else "未配置电话卡片目录"
                )

        if warnings:
            stats["warnings_count"] += 1

        plans.append({
            "taskIndex": et["task_index"],
            "taskId": et["task_id"],
            "taskName": et["task_name"],
            "templateName": et["template_name"],
            "videoPath": et["video_path"],
            "duration": et["duration"],
            "subtitlePreset": matched_sub_preset,
            "titleCardPath": title_png,
            "titleCardFileName": Path(title_png).name if title_png else "",
            "titleCardMatchMode": str(tm.get("match_mode") or ""),
            "titleCardOccurrence": int(tm.get("occurrence") or 0),
            "titleCardEndSec": title_end_sec,
            "titleCardAlignSource": title_align_src,
            "titleSpokenText": et["title_spoken_text"],
            "trimSubtitleBeforeSec": trim_cutoff_sec,
            "phoneCardPath": phone_png,
            "phoneCardFileName": Path(phone_png).name if phone_png else "",
            "phoneCardStartSec": p_start,
            "phoneCardEndSec": p_end,
            "phoneCardSkippedShort": phone_skipped_short,
            "overlays": overlays,
            "warnings": warnings,
        })

    return {
        "plans": plans,
        "stats": stats,
        "title_cards_dir": str(title_cards_dir or ""),
        "phone_cards_dir": str(phone_cards_dir or ""),
    }
