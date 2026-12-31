# -*- coding: utf-8 -*-
"""
MiniMax H3 (R2VA / FL2VA / HyperFlow) 只读提示词格式化器（FlowCue 零额外依赖版）。

从授权参考项目移植通用 H3-Context-IR 逻辑，剥离任何第三方 TTS 依赖，
并将 `@imageN_...` / `参考图N` / 中外对白引号安全转为 `<Picture N>` 与 `<d>[Lang] ...</d>` 标记。
若输入文本已经带有标准 H3 结构（如同时含有 `<Picture` 与 `integrated_multimodal_description:`）或选择 `passthrough` 模式，则直接透传。
"""

from __future__ import annotations

import json
import re

_BOILERPLATE_SUFFIX_RE = re.compile(
    r"严格保持参考图中的同一人物身份不变[\s\S]*?(?:无背景音乐。|$)",
    flags=re.MULTILINE,
)

_AT_IMAGE_RE = re.compile(
    r"@image(\d+)(?:_[A-Za-z0-9_\-\u4e00-\u9fff]+(?:\.[A-Za-z0-9]+)?)?"
)

_IGNORED_ENGLISH_CUES = {
    "subtle flickering of eyelashes",
    "no subtitles",
    "no watermark",
    "no bgm",
}

_LANG_MAP = {
    "es": "Spanish",
    "es-es": "Spanish",
    "es_es": "Spanish",
    "spanish": "Spanish",
    "en": "English",
    "en-us": "English",
    "english": "English",
    "zh": "Chinese",
    "zh-cn": "Chinese",
    "chinese": "Chinese",
    "fr": "French",
    "french": "French",
    "pt": "Portuguese",
    "portuguese": "Portuguese",
    "ro": "Romanian",
    "romanian": "Romanian",
    "el": "Greek",
    "greek": "Greek",
    "uk": "Ukrainian",
    "ukrainian": "Ukrainian",
    "ru": "Russian",
    "russian": "Russian",
    "sk": "Slovak",
    "sk-sk": "Slovak",
    "slovak": "Slovak",
}


def normalize_dialogue_language(lang: str) -> str:
    raw = str(lang or "Spanish").strip()
    return _LANG_MAP.get(raw.lower(), raw or "Spanish")


def convert_at_images_to_pictures(text: str) -> str:
    """将 `@imageN_...`（或 fallback `参考图N` / `图N`）转为 `<Picture N>` 标签。"""
    if not text:
        return ""
    out = _AT_IMAGE_RE.sub(lambda m: f"<Picture {int(m.group(1))}>", text)
    out = re.sub(r"(?:参考图|图)\s*(\d+)", lambda m: f"<Picture {int(m.group(1))}>", out)
    return out


def _clean_spoken_line(line: str) -> str:
    return re.sub(r"\s+", " ", (line or "").strip())


def extract_dialogues_by_language(
    raw_prompt: str,
    default_language: str = "Spanish",
) -> list[tuple[str, str]]:
    """无异常安全提取多语种对白列表 [(language, line), ...]。"""
    if not raw_prompt:
        return []
    def_lang = normalize_dialogue_language(default_language)
    results: list[tuple[str, str]] = []
    seen: set[str] = set()

    for m in re.finditer(r"<d>\s*(?:\[([^\]]+)\])?\s*(.*?)\s*</d>", raw_prompt, flags=re.IGNORECASE | re.DOTALL):
        lang = normalize_dialogue_language(m.group(1) or def_lang)
        line = _clean_spoken_line(m.group(2))
        if line and line.lower() not in _IGNORED_ENGLISH_CUES and line not in seen:
            seen.add(line)
            results.append((lang, line))
    if results:
        return results

    cue_re = re.compile(
        r"(?:(?:用|使用)?(?:西班牙语|英语|中文|法语|葡萄牙语)?(?:说|说道|喊道|低声说|祈祷|讲道)?|对白|台词)\s*[：:]\s*[“\"「]([^”\"」]+)[”\"」]"
    )
    for m in cue_re.finditer(raw_prompt):
        cand = _clean_spoken_line(m.group(1))
        if cand and cand.lower() not in _IGNORED_ENGLISH_CUES and cand not in seen:
            seen.add(cand)
            results.append((def_lang, cand))
    if results:
        return results

    for m in re.finditer(r"[“\"「]([^”\"」]+)[”\"」]", raw_prompt):
        raw_q = _clean_spoken_line(m.group(1))
        if not raw_q or raw_q.lower() in _IGNORED_ENGLISH_CUES:
            continue
        if re.search(r"[A-Za-zÁÉÍÓÚáéíóúñÑüÜ]", raw_q) and len(raw_q.split()) >= 2:
            if raw_q not in seen:
                seen.add(raw_q)
                results.append((def_lang, raw_q))
    return results


def _strip_boilerplate_and_inline_dialogue(raw_prompt: str, language: str) -> str:
    body = _BOILERPLATE_SUFFIX_RE.sub("", raw_prompt or "").strip()
    body = re.sub(r"【全局声音与字幕约束】[^\n]*\n?", "", body)
    body = re.sub(r"无字幕[，,、\s]*无水印[，,、\s]*无背景音乐[。.]?", "", body)
    body = convert_at_images_to_pictures(body)

    def _replace_cue(match: re.Match[str]) -> str:
        speaker_prefix = (match.group(1) or "").strip()
        quote_text = _clean_spoken_line(match.group(2))
        if not quote_text or quote_text.lower() in _IGNORED_ENGLISH_CUES:
            return ""
        return f"{speaker_prefix} <d>[{language}] {quote_text}</d>".strip()

    body = re.sub(
        r"((?:用|使用)?(?:西班牙语|英语|中文|法语|葡萄牙语)?(?:说|说道|喊道|低声说|祈祷|讲道)?|对白|台词)?\s*[：:]\s*[“\"「]([^”\"」]+)[”\"」]",
        _replace_cue,
        body,
    )

    def _replace_standalone_quote(match: re.Match[str]) -> str:
        inner = _clean_spoken_line(match.group(1))
        if not inner or inner.lower() in _IGNORED_ENGLISH_CUES:
            return ""
        if "<d>" in inner:
            return match.group(0)
        if re.search(r"[A-Za-zÁÉÍÓÚáéíóúñÑüÜ]", inner) and len(inner.split()) >= 2:
            return f"saying clearly: <d>[{language}] {inner}</d>"
        return match.group(0)

    body = re.sub(r"[“\"「]([^”\"」]+)[”\"」]", _replace_standalone_quote, body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    body = re.sub(r"[ \t]{2,}", " ", body).strip()
    return body


def _infer_ref_count(text: str, explicit_count: int) -> int:
    pics = [int(n) for n in re.findall(r"<Picture\s+(\d+)>", text)]
    max_pic = max(pics) if pics else 0
    return max(1, int(explicit_count or 1), max_pic)


def _infer_soundscape(raw_prompt: str, has_dialogue: bool) -> str:
    txt = raw_prompt or ""
    cues: list[str] = []
    if any(k in txt for k in ("雨", "暴雨", "rain", "lluvia")):
        cues.append("steady natural rainfall and wet ground splashes")
    if any(k in txt for k in ("海", "浪", "ocean", "sea", "playa", "mar")):
        cues.append("gentle coastal waves and sea breeze")
    if any(k in txt for k in ("风", "wind", "viento")):
        cues.append("subtle natural outdoor breeze")
    if any(k in txt for k in ("街", "广场", "车", "street", "plaza", "calle", "ciudad")):
        cues.append("authentic distant city street ambiance and natural footsteps")
    if any(k in txt for k in ("咖啡", "餐", "厨房", "屋", "室", "客厅", "店", "cafe", "cocina", "casa")):
        cues.append("subtle indoor room acoustics, natural clothing rustle, and light prop handling sounds")
    if not cues:
        cues.append("authentic live-action environmental acoustics with subtle natural footsteps and clothing movement")
    if has_dialogue:
        cues.insert(0, "clear, natural close-mic human voice presence matching lip movement and emotional delivery")
    return ", ".join(cues) + "."


def is_already_h3_formatted(prompt_text: str) -> bool:
    txt = str(prompt_text or "")
    return ("integrated_multimodal_description:" in txt and "<Picture " in txt)


def format_h3_r2v_prompt(
    raw_prompt: str,
    *,
    num_refs: int = 1,
    lang: str = "es",
    mode: str = "auto",
    soundscape: str = "",
) -> str:
    """将多参考分镜提示词格式化为 MiniMax H3 R2VA 输入格式。

    mode:
      - "passthrough": 直接透传（仅把 @imageN_xxx 转为 <Picture N> 若存在）。
      - "hyperflow_natural": 适合 HyperFlow Flash INT8 的简洁自然语言风格。
      - "sulphur3_json": 结构化 JSON（兼容扩展节点）。
      - "auto" / "h3_context_ir": 若已含 H3-Context-IR 则透传，否则转为标准 H3-Context-IR。
    """
    src = str(raw_prompt or "").strip()
    if not src:
        raise ValueError("任务提示词为空，无法格式化 H3 视频提示词。")

    norm_mode = str(mode or "auto").strip().lower()
    if norm_mode == "passthrough":
        return convert_at_images_to_pictures(src)
    if norm_mode == "auto" and is_already_h3_formatted(src):
        return src

    language = normalize_dialogue_language(lang)
    dialogues = extract_dialogues_by_language(src, default_language=language)
    body = _strip_boilerplate_and_inline_dialogue(src, language=language)
    count = _infer_ref_count(body, num_refs)
    pic_list = ", ".join(f"<Picture {i}>" for i in range(1, count + 1))
    env_sound = (soundscape or "").strip() or _infer_soundscape(src, has_dialogue=bool(dialogues))

    if norm_mode == "hyperflow_natural":
        speech_note = ""
        if dialogues and "<d>" not in body:
            joined = " ".join(f"<d>[{lg}] {line}</d>" for lg, line in dialogues)
            speech_note = f" Spoken dialogue: {joined}"
        return (
            f"Live-action 4K cinematic realism referencing {pic_list}. "
            f"{body}{speech_note} "
            f"Ambient audio: {env_sound} "
            "Strictly maintain identical character faces, clothing, spatial positions, lighting, and props from the reference pictures. "
            "Natural skin texture, stable motion, no subtitles, no watermark, no background music."
        ).strip()

    if norm_mode == "sulphur3_json":
        payload = {
            "subjects": f"Characters strictly matching identity, facial features, hair, and wardrobe shown in {pic_list}.",
            "environment": f"Real-world setting matching architectural layout, lighting, and props in {pic_list}.",
            "camera": "Cinematic live-action framing following the shot progression, steady natural camera movement, no jump cuts.",
            "temporal": body,
            "audio_context": {
                "dialogue": [{"language": lg, "text": line} for lg, line in dialogues],
                "soundscape": env_sound,
                "non_diegetic_music": "N/A",
            },
            "salient_details": "Natural skin pores, realistic fabric weave, accurate hand anatomy, zero subtitles, zero watermark.",
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    extra_dialogue_clause = ""
    if dialogues and "<d>" not in body:
        joined = " ".join(f"<d>[{lg}] {line}</d>" for lg, line in dialogues)
        extra_dialogue_clause = f" Spoken dialogue delivered clearly with natural lip synchronization: {joined}"

    return (
        f"For the target video, {pic_list} (from [Shot 1]) are fully referenced.\n\n"
        "integrated_multimodal_description: [Shot 1] Live-action, cinematic, ultra-sharp 4K digital cinema with crisp focus, "
        "natural realistic colors, authentic skin pores and fabric texture, and zero film grain or flicker. "
        f"Strictly preserve the exact character identities, hairstyles, wardrobes, props, and spatial environment layout established in {pic_list}. "
        f"{body}{extra_dialogue_clause} "
        "Keep natural human anatomy, realistic facial micro-expressions, and zero on-screen subtitles or watermarks.\n\n"
        f"overall_soundscape: {env_sound}\n\n"
        "non_diegetic_music: N/A"
    )


def format_h3_fl2va_prompt(
    raw_prompt: str,
    *,
    lang: str = "es",
    mode: str = "auto",
    soundscape: str = "",
) -> str:
    """为单首帧 / 首尾帧（FL2VA）模式格式化 H3 提示词。"""
    src = str(raw_prompt or "").strip()
    if not src:
        raise ValueError("任务提示词为空，无法格式化 H3 FL2VA 视频提示词。")
    norm_mode = str(mode or "auto").strip().lower()
    if norm_mode == "passthrough":
        return convert_at_images_to_pictures(src)
    if norm_mode == "auto" and is_already_h3_formatted(src):
        return src
    return format_h3_r2v_prompt(
        src,
        num_refs=1,
        lang=lang,
        mode="h3_context_ir" if norm_mode == "auto" else norm_mode,
        soundscape=soundscape,
    )
