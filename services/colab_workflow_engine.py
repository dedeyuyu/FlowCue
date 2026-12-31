# -*- coding: utf-8 -*-
"""
通用 ComfyUI 工作流引擎：
1. 网页版 UI JSON -> ComfyUI API Prompt JSON 无损转换 (`ui_to_api_prompt`)，支持 Reroute / SetNode / GetNode / 节点静音。
2. 静态解析 ComfyUI JSON 与静态提取 Colab `.ipynb`（严禁执行任意代码，自动剥离 Google Drive / Sheets）。
3. 运行期参数编译 (`compile_engine_pack_prompt`)：按槽位映射注入提示词、参考图/视频/音频、分辨率、时长与种子。
"""

from __future__ import annotations

import ast
import base64
import copy
import gzip
import json
import re
import secrets
import zlib
import lzma
from pathlib import Path
from typing import Any, Optional

UI_ONLY_TYPES = {"Note", "MarkdownNote", "忽略多组孤海", "SetNode", "GetNode", "Reroute"}
_IGNORED_WIDGET_NAMES = {"upload", "audioUI", "choose video to upload", "videopreview"}

_FILTERED_PIP_PACKAGES = {
    "gspread",
    "google-auth",
    "google-auth-oauthlib",
    "google-auth-httplib2",
    "google-api-python-client",
    "google-colab",
    "huggingface_hub",
    "hf_transfer",
    "requests",
    "aiohttp",
    "tqdm",
    "-q",
    "--quiet",
    "-u",
    "--upgrade",
    "-r",
}

KNOWN_HF_MODELS: dict[str, dict[str, str]] = {
    "minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors": {
        "subdir": "diffusion_models",
        "filename": "minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors",
        "repo_id": "smhfacct/Minimax-H3-fl2va-ref2va-hybrid-models",
        "expected_path": "minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors",
    },
    "pika_h3_flex_ref2va_v1_avg_rank_55_bf16.safetensors": {
        "subdir": "loras",
        "filename": "pika_h3_flex_ref2va_v1_avg_rank_55_bf16.safetensors",
        "repo_id": "Kijai/MiniMax-H3_comfy",
        "expected_path": "loras/Pika/pika_h3_flex_ref2va_v1_avg_rank_55_bf16.safetensors",
    },
    "minimax_h3_ref2va_pruned_bf16.safetensors": {
        "subdir": "diffusion_models",
        "filename": "minimax_h3_ref2va_pruned_bf16.safetensors",
        "repo_id": "Comfy-Org/MiniMax-H3",
        "expected_path": "diffusion_models/minimax_h3_ref2va_pruned_bf16.safetensors",
    },
    "minimax_h3_fl2va_pruned_bf16.safetensors": {
        "subdir": "diffusion_models",
        "filename": "minimax_h3_fl2va_pruned_bf16.safetensors",
        "repo_id": "Comfy-Org/MiniMax-H3",
        "expected_path": "diffusion_models/minimax_h3_fl2va_pruned_bf16.safetensors",
    },
    "minimax_h3_ref2va_hyperflow_flash_int8_convrot.safetensors": {
        "subdir": "diffusion_models",
        "filename": "minimax_h3_ref2va_hyperflow_flash_int8_convrot.safetensors",
        "repo_id": "BennyDaBall/HyperFlow-H3-Flash-INT8-ComfyUI",
        "expected_path": "minimax_h3_ref2va_hyperflow_flash_int8_convrot.safetensors",
    },
    "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors": {
        "subdir": "text_encoders",
        "filename": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
        "repo_id": "Comfy-Org/MiniMax-H3",
        "expected_path": "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
    },
    "minimax_h3_video_vae_fp16.safetensors": {
        "subdir": "vae",
        "filename": "minimax_h3_video_vae_fp16.safetensors",
        "repo_id": "Comfy-Org/MiniMax-H3",
        "expected_path": "vae/minimax_h3_video_vae_fp16.safetensors",
    },
    "minimax_h3_audio_vae_fp32.safetensors": {
        "subdir": "vae",
        "filename": "minimax_h3_audio_vae_fp32.safetensors",
        "repo_id": "Comfy-Org/MiniMax-H3",
        "expected_path": "vae/minimax_h3_audio_vae_fp32.safetensors",
    },
    "minimax_h3_sol_vae_int8_convrot.safetensors": {
        "subdir": "vae",
        "filename": "minimax_h3_sol_vae_int8_convrot.safetensors",
        "repo_id": "Comfy-Org/MiniMax-H3",
        "expected_path": "vae/minimax_h3_sol_vae_int8_convrot.safetensors",
    },
}

KNOWN_NODE_REPOS: dict[str, dict[str, str]] = {
    "SetNode": {"folder": "ComfyUI-KJNodes", "repo_url": "https://github.com/kijai/ComfyUI-KJNodes.git"},
    "GetNode": {"folder": "ComfyUI-KJNodes", "repo_url": "https://github.com/kijai/ComfyUI-KJNodes.git"},
    "LazySwitchKJ": {"folder": "ComfyUI-KJNodes", "repo_url": "https://github.com/kijai/ComfyUI-KJNodes.git"},
    "PathchSageAttentionKJ": {"folder": "ComfyUI-KJNodes", "repo_url": "https://github.com/kijai/ComfyUI-KJNodes.git"},
    "MiniMaxH3VideoExtender": {"folder": "ComfyUI-Minimax-H3-Extender", "repo_url": "https://github.com/pmhaidn/ComfyUI-Minimax-H3-Extender.git"},
    "MiniMaxH3VideoMerge": {"folder": "ComfyUI-Minimax-H3-Extender", "repo_url": "https://github.com/pmhaidn/ComfyUI-Minimax-H3-Extender.git"},
    "MiniMaxH3MotionContextTrim": {"folder": "ComfyUI-H3-Motion-Context", "repo_url": "https://github.com/NikoDemon80/ComfyUI-H3-Motion-Context.git"},
    "MiniMaxH3AudioLatentControlT8": {"folder": "comfyui-minimax-h3-audio-T8", "repo_url": "https://github.com/T8mars/comfyui-minimax-h3-audio-T8.git"},
    "MiniMaxH3AVDecodeT8": {"folder": "comfyui-minimax-h3-audio-T8", "repo_url": "https://github.com/T8mars/comfyui-minimax-h3-audio-T8.git"},
    "VHS_VideoCombine": {"folder": "ComfyUI-VideoHelperSuite", "repo_url": "https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite.git"},
    "VHS_LoadVideo": {"folder": "ComfyUI-VideoHelperSuite", "repo_url": "https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite.git"},
    "ComfyMathExpression": {"folder": "Goohaitools-comfyui", "repo_url": "https://github.com/goohai/Goohaitools-comfyui.git"},
    "ComfySwitchNode": {"folder": "Goohaitools-comfyui", "repo_url": "https://github.com/goohai/Goohaitools-comfyui.git"},
    "ResolutionSelector": {"folder": "ComfyUI-ResolutionSelector", "repo_url": "https://github.com/Zerohackz/ComfyUI-ResolutionSelector.git"},
    "HyperFlowINT8Loader": {"folder": "comfyui_hyperflow_int8_nodes", "repo_url": "https://github.com/BennyDaBall930/comfyui_hyperflow_int8_nodes.git"},
    "HyperFlowSigmas": {"folder": "ComfyUI-HyperFlow-Flash", "repo_url": "https://github.com/Video-Rebirth/ComfyUI-HyperFlow-Flash.git"},
    "TESpeedMiniMaxH3": {"folder": "TE-Speed-MiniMaxH3-OSS", "repo_url": "https://github.com/HELPMEEADICE/TE-Speed-MiniMaxH3-OSS.git"},
}


def is_ui_workflow(wf: Any) -> bool:
    return isinstance(wf, dict) and isinstance(wf.get("nodes"), list) and isinstance(wf.get("links"), list)


def is_api_workflow(wf: Any) -> bool:
    if not isinstance(wf, dict) or not wf or is_ui_workflow(wf):
        return False
    valid_nodes = [
        v for v in wf.values()
        if isinstance(v, dict) and isinstance(v.get("class_type"), str) and isinstance(v.get("inputs"), dict)
    ]
    return len(valid_nodes) > 0 and len(valid_nodes) >= len(wf) // 2


def compute_h3_frame_length(duration_sec: float, fps: int = 24) -> int:
    """按 MiniMax-H3 VAE 时间 stride=17 规律计算帧数：5 + 17*k。"""
    base = max(5, round(float(duration_sec) * int(fps)))
    return base + (5 - (base % 17)) % 17


def _safe_prefix(raw: str, fallback: str = "flowcue") -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in str(raw or ""))
    return cleaned.strip("_") or fallback


def ui_to_api_prompt(
    ui_wf: dict[str, Any],
    object_info: dict[str, Any],
    muted_node_ids: set[str] | list[str] | tuple[str, ...] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """根据 ComfyUI 实时 `/object_info` 将网页版 UI JSON 无损转为 API Prompt JSON。"""
    muted = {str(x) for x in (muted_node_ids or [])}
    nodes = ui_wf.get("nodes") or []
    links = ui_wf.get("links") or []

    nodes_by_id = {n["id"]: n for n in nodes if isinstance(n, dict) and "id" in n}
    links_by_id: dict[Any, tuple[Any, Any]] = {}
    for lk in links:
        if isinstance(lk, (list, tuple)) and len(lk) >= 3:
            links_by_id[lk[0]] = (lk[1], lk[2])

    set_node_sources: dict[Any, Optional[tuple[Any, Any]]] = {}
    for n in nodes:
        if isinstance(n, dict) and n.get("type") == "SetNode":
            var_name = (n.get("widgets_values") or [None])[0]
            if n.get("mode", 0) in (2, 4) or str(n.get("id")) in muted:
                set_node_sources[var_name] = None
                continue
            inputs = n.get("inputs") or []
            in_link = inputs[0].get("link") if inputs and isinstance(inputs[0], dict) else None
            set_node_sources[var_name] = links_by_id.get(in_link) if in_link is not None else None

    def resolve_source(src_id: Any, src_slot: Any, depth: int = 0) -> Optional[list[Any]]:
        if depth > 30 or src_id is None:
            return None
        node = nodes_by_id.get(src_id)
        if not node:
            return None
        if node.get("mode", 0) in (2, 4) or str(src_id) in muted:
            return None
        ntype = str(node.get("type") or "")
        if ntype == "Reroute":
            inputs = node.get("inputs") or []
            in_link = inputs[0].get("link") if inputs and isinstance(inputs[0], dict) else None
            if in_link is None or in_link not in links_by_id:
                return None
            return resolve_source(*links_by_id[in_link], depth + 1)
        if ntype == "GetNode":
            var_name = (node.get("widgets_values") or [None])[0]
            src = set_node_sources.get(var_name)
            if not src:
                return None
            return resolve_source(src[0], src[1], depth + 1)
        if ntype == "SetNode":
            inputs = node.get("inputs") or []
            in_link = inputs[0].get("link") if inputs and isinstance(inputs[0], dict) else None
            if in_link is None or in_link not in links_by_id:
                return None
            return resolve_source(*links_by_id[in_link], depth + 1)
        return [str(src_id), int(src_slot)]

    missing_types: set[str] = set()
    api_prompt: dict[str, Any] = {}

    for n in nodes:
        if not isinstance(n, dict) or "id" not in n or "type" not in n:
            continue
        ntype = str(n["type"])
        nid = str(n["id"])
        if ntype in UI_ONLY_TYPES or n.get("mode", 0) in (2, 4) or nid in muted:
            continue
        if ntype not in object_info:
            missing_types.add(ntype)
            continue

        info = object_info[ntype] or {}
        input_defs = info.get("input", {}) if isinstance(info, dict) else {}
        ordered_specs: dict[str, Any] = {}
        for section in ("required", "optional"):
            sec_dict = input_defs.get(section, {})
            if isinstance(sec_dict, dict):
                for k, v in sec_dict.items():
                    ordered_specs[k] = v

        node_inputs: dict[str, Any] = {}
        linked_names: set[str] = set()
        widget_input_names: list[str] = []
        for inp in (n.get("inputs") or []):
            if not isinstance(inp, dict):
                continue
            iname = inp.get("name")
            if not iname:
                continue
            if inp.get("widget") is not None:
                widget_input_names.append(str(iname))
            lk_id = inp.get("link")
            if lk_id is not None and lk_id in links_by_id:
                resolved = resolve_source(*links_by_id[lk_id])
                if resolved is not None:
                    node_inputs[str(iname)] = resolved
                    linked_names.add(str(iname))

        wvals = n.get("widgets_values")
        if isinstance(wvals, dict):
            for k, v in wvals.items():
                if k in ordered_specs and k not in linked_names:
                    node_inputs[k] = v
        elif isinstance(wvals, list):
            w_idx = 0
            candidate_names = widget_input_names if widget_input_names else list(ordered_specs.keys())
            for name in candidate_names:
                if w_idx >= len(wvals):
                    break
                spec = ordered_specs.get(name)
                if name in _IGNORED_WIDGET_NAMES:
                    w_idx += 1
                    continue
                val = wvals[w_idx]
                w_idx += 1
                if name not in linked_names:
                    node_inputs[name] = val
                if spec and isinstance(spec, list) and len(spec) >= 2 and isinstance(spec[1], dict):
                    if spec[1].get("control_after_generate") or name in ("seed", "noise_seed"):
                        if w_idx < len(wvals) and wvals[w_idx] in ("fixed", "increment", "decrement", "randomize"):
                            w_idx += 1

        api_prompt[nid] = {
            "class_type": ntype,
            "inputs": node_inputs,
        }

    return api_prompt, sorted(missing_types)


def prune_api_workflow_muted_nodes(
    api_wf: dict[str, Any],
    muted_node_ids: set[str] | list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """对 ComfyUI API JSON 裁剪静音节点并清理指向被静音节点的悬空连线。"""
    muted = {str(x) for x in (muted_node_ids or [])}
    out: dict[str, Any] = {}
    for nid, node in api_wf.items():
        if str(nid) in muted or not isinstance(node, dict) or "class_type" not in node:
            continue
        node_cp = copy.deepcopy(node)
        inputs = node_cp.get("inputs")
        if isinstance(inputs, dict):
            cleaned_inputs = {}
            for k, v in inputs.items():
                if isinstance(v, list) and len(v) == 2 and str(v[0]) in muted:
                    continue
                cleaned_inputs[k] = v
            node_cp["inputs"] = cleaned_inputs
        out[str(nid)] = node_cp
    return out


def _extract_leading_index(text: str, default: int = 9999) -> int:
    m = re.search(r"(\d+)", str(text or ""))
    return int(m.group(1)) if m else default


def _guess_model_subdir_from_node(class_type: str, input_key: str = "") -> str:
    ct = str(class_type or "").lower()
    ik = str(input_key or "").lower()
    if "lora" in ct or "lora" in ik:
        return "loras"
    if "clip" in ct or "clip" in ik or "text_encoder" in ik:
        return "text_encoders"
    if "vae" in ct or "vae" in ik:
        return "vae"
    if "checkpoint" in ct or "ckpt" in ik:
        return "checkpoints"
    return "diffusion_models"


def _make_model_entry(filename: str, subdir_hint: str = "diffusion_models") -> dict[str, str]:
    fname = Path(str(filename or "").replace("\\", "/")).name.strip()
    known = KNOWN_HF_MODELS.get(fname)
    if known:
        return dict(known)
    return {
        "subdir": subdir_hint or "diffusion_models",
        "filename": fname,
        "repo_id": "",
        "expected_path": fname,
    }


def _dedup_models(items: list[dict[str, Any]]) -> list[dict[str, str]]:
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, str]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        fn = str(it.get("filename") or "").strip()
        if not fn or fn.lower() in ("none", "null"):
            continue
        sd = str(it.get("subdir") or "diffusion_models").strip()
        key = (sd, fn)
        if key in seen:
            continue
        seen.add(key)
        base = KNOWN_HF_MODELS.get(fn, {})
        out.append({
            "subdir": sd or base.get("subdir", "diffusion_models"),
            "filename": fn,
            "repo_id": str(it.get("repo_id") or base.get("repo_id") or "").strip(),
            "expected_path": str(it.get("expected_path") or base.get("expected_path") or fn).strip(),
        })
    return out


def _dedup_repos(items: list[dict[str, Any]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        folder = str(it.get("folder") or "").strip()
        url = str(it.get("repo_url") or "").strip()
        if not url:
            continue
        if not folder:
            folder = Path(url.rstrip("/")).stem
        key = folder.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append({"folder": folder, "repo_url": url})
    return out


def analyze_comfy_workflow(wf_data: dict[str, Any], *, name: str = "") -> dict[str, Any]:
    """静态分析 ComfyUI UI JSON 或 API JSON，自动提取模型/插件/可配置节点槽位映射。"""
    ui_mode = is_ui_workflow(wf_data)
    api_mode = is_api_workflow(wf_data)
    if not ui_mode and not api_mode:
        raise ValueError("无法识别的 ComfyUI 工作流 JSON 格式（既不是网页版 UI JSON，也不是 API JSON）。")

    models_raw: list[dict[str, str]] = []
    repos_raw: list[dict[str, str]] = []
    nodes_summary: list[dict[str, str]] = []

    prompt_cands: list[tuple[int, dict[str, str]]] = []
    image_cands: list[tuple[int, dict[str, str]]] = []
    video_cands: list[tuple[int, dict[str, str]]] = []
    audio_cands: list[tuple[int, dict[str, str]]] = []
    seed_nodes: list[dict[str, str]] = []
    output_cands: list[tuple[int, str]] = []

    duration_node: Optional[dict[str, str]] = None
    seg_duration_node: Optional[dict[str, str]] = None
    aspect_ratio_node: Optional[dict[str, str]] = None
    width_node: Optional[dict[str, str]] = None
    height_node: Optional[dict[str, str]] = None
    prefix_node: Optional[dict[str, str]] = None

    install_text_compat = False
    probe_nodes: list[str] = []
    node_types_seen: set[str] = set()
    link_count = 0

    if ui_mode:
        nodes = wf_data.get("nodes") or []
        links = wf_data.get("links") or []
        link_count = len(links)
        nodes_by_id = {n.get("id"): n for n in nodes if isinstance(n, dict)}
        # Build link target map: link_id -> target_node_id
        link_targets: dict[Any, Any] = {}
        for lk in links:
            if isinstance(lk, (list, tuple)) and len(lk) >= 4:
                link_targets[lk[0]] = lk[3]

        def _downstream_set_label(node_dict: dict[str, Any]) -> str:
            for out in (node_dict.get("outputs") or []):
                if not isinstance(out, dict):
                    continue
                for lid in (out.get("links") or []):
                    tid = link_targets.get(lid)
                    tnode = nodes_by_id.get(tid)
                    if isinstance(tnode, dict) and tnode.get("type") == "SetNode":
                        wv = tnode.get("widgets_values") or []
                        if wv and isinstance(wv[0], str):
                            return wv[0]
            return ""

        for n in nodes:
            if not isinstance(n, dict):
                continue
            nid = str(n.get("id"))
            ntype = str(n.get("type") or "")
            title = str(n.get("title") or "")
            if not ntype:
                continue
            node_types_seen.add(ntype)
            if ntype == "Text":
                install_text_compat = True
            if ntype in KNOWN_NODE_REPOS:
                repos_raw.append(KNOWN_NODE_REPOS[ntype])

            wv = n.get("widgets_values")
            if ntype not in UI_ONLY_TYPES:
                nodes_summary.append({"node_id": nid, "class_type": ntype, "title": title})

            # Detect models
            if ntype in ("UNETLoader", "HyperFlowINT8Loader", "CLIPLoader", "DualCLIPLoader", "VAELoader", "LoraLoader", "LoraLoaderModelOnly", "CheckpointLoaderSimple"):
                if isinstance(wv, list) and wv:
                    for item in wv[:2]:
                        if isinstance(item, str) and item.endswith((".safetensors", ".ckpt", ".pt", ".gguf", ".bin")):
                            models_raw.append(_make_model_entry(item, _guess_model_subdir_from_node(ntype)))
                elif isinstance(wv, dict):
                    for k, v in wv.items():
                        if isinstance(v, str) and v.endswith((".safetensors", ".ckpt", ".pt", ".gguf", ".bin")):
                            models_raw.append(_make_model_entry(v, _guess_model_subdir_from_node(ntype, k)))

            # Slots
            if ntype == "LoadImage":
                lbl = _downstream_set_label(n) or title or f"参考图({nid})"
                idx = _extract_leading_index(_downstream_set_label(n) or title, 10000 + _extract_leading_index(nid, 999))
                image_cands.append((idx, {"node_id": nid, "input_key": "image", "label": lbl}))
            elif ntype in ("VHS_LoadVideo", "LoadVideo"):
                lbl = _downstream_set_label(n) or title or f"参考视频({nid})"
                idx = _extract_leading_index(_downstream_set_label(n) or title, 10000 + _extract_leading_index(nid, 999))
                video_cands.append((idx, {"node_id": nid, "input_key": "video", "label": lbl}))
            elif ntype == "LoadAudio":
                lbl = _downstream_set_label(n) or title or f"参考音频({nid})"
                idx = _extract_leading_index(_downstream_set_label(n) or title, 10000 + _extract_leading_index(nid, 999))
                audio_cands.append((idx, {"node_id": nid, "input_key": "audio", "label": lbl}))
            elif ntype in ("Text", "CLIPTextEncode"):
                if "负" not in title and "negative" not in title.lower():
                    idx = _extract_leading_index(title, 10000 + _extract_leading_index(nid, 999))
                    prompt_cands.append((idx, {"node_id": nid, "input_key": "text", "label": title or f"提示词({nid})"}))
            elif ntype == "PrimitiveString":
                if any(k in title for k in ("文件名", "前缀", "prefix")) and prefix_node is None:
                    prefix_node = {"node_id": nid, "input_key": "value"}
                elif any(k in title for k in ("提示词", "prompt")) and "后缀" not in title:
                    idx = _extract_leading_index(title, 10000 + _extract_leading_index(nid, 999))
                    prompt_cands.append((idx, {"node_id": nid, "input_key": "value", "label": title}))
            elif ntype in ("PrimitiveFloat", "PrimitiveInt"):
                if ("总时长" in title or "duration" in title.lower()) and duration_node is None:
                    duration_node = {"node_id": nid, "input_key": "value", "unit": "seconds"}
                elif "分段" in title and seg_duration_node is None:
                    seg_duration_node = {"node_id": nid, "input_key": "value"}
            elif ntype == "ResolutionSelector" and aspect_ratio_node is None:
                aspect_ratio_node = {"node_id": nid, "input_key": "aspect_ratio"}
            elif ntype in ("RandomNoise", "KSampler", "KSamplerAdvanced"):
                seed_key = "noise_seed" if ntype in ("RandomNoise", "KSamplerAdvanced") else "seed"
                seed_nodes.append({"node_id": nid, "input_key": seed_key})
            elif ntype in ("VHS_VideoCombine", "SaveVideo"):
                score = 0
                if any(k in title for k in ("二采", "高清", "精修", "720", "final")):
                    score = -100
                elif any(k in title for k in ("一采", "草稿")):
                    score = 50
                output_cands.append((score, nid))

        node_count = len(nodes)
    else:
        for nid, node in wf_data.items():
            if not isinstance(node, dict) or "class_type" not in node:
                continue
            ntype = str(node.get("class_type") or "")
            inputs = node.get("inputs") or {}
            title = str((node.get("_meta") or {}).get("title") or "")
            node_types_seen.add(ntype)
            if ntype == "Text":
                install_text_compat = True
            if ntype in KNOWN_NODE_REPOS:
                repos_raw.append(KNOWN_NODE_REPOS[ntype])
            nodes_summary.append({"node_id": str(nid), "class_type": ntype, "title": title})

            for k, v in inputs.items():
                if isinstance(v, str) and v.endswith((".safetensors", ".ckpt", ".pt", ".gguf", ".bin")):
                    models_raw.append(_make_model_entry(v, _guess_model_subdir_from_node(ntype, k)))

            if ntype == "LoadImage":
                image_cands.append((_extract_leading_index(title or str(nid), 999), {"node_id": str(nid), "input_key": "image", "label": title or f"参考图({nid})"}))
            elif ntype in ("VHS_LoadVideo", "LoadVideo"):
                video_cands.append((_extract_leading_index(title or str(nid), 999), {"node_id": str(nid), "input_key": "video", "label": title or f"参考视频({nid})"}))
            elif ntype == "LoadAudio":
                audio_cands.append((_extract_leading_index(title or str(nid), 999), {"node_id": str(nid), "input_key": "audio", "label": title or f"参考音频({nid})"}))
            elif ntype in ("Text", "CLIPTextEncode"):
                if "text" in inputs and isinstance(inputs.get("text"), str) and "negative" not in title.lower() and "负" not in title:
                    prompt_cands.append((_extract_leading_index(title or str(nid), 999), {"node_id": str(nid), "input_key": "text", "label": title or f"提示词({nid})"}))
            elif ntype in ("MiniMaxH3ReferenceToVideo", "MiniMaxH3ImageToVideo"):
                if not prompt_cands and isinstance(inputs.get("prompt"), str):
                    prompt_cands.append((1, {"node_id": str(nid), "input_key": "prompt", "label": title or ntype}))
                if duration_node is None and "length" in inputs and not isinstance(inputs.get("length"), list):
                    duration_node = {"node_id": str(nid), "input_key": "length", "unit": "frames"}
                if width_node is None and "width" in inputs and not isinstance(inputs.get("width"), list):
                    width_node = {"node_id": str(nid), "input_key": "width"}
                if height_node is None and "height" in inputs and not isinstance(inputs.get("height"), list):
                    height_node = {"node_id": str(nid), "input_key": "height"}
            elif ntype == "ResolutionSelector" and aspect_ratio_node is None:
                aspect_ratio_node = {"node_id": str(nid), "input_key": "aspect_ratio"}
            elif ntype in ("RandomNoise", "KSampler", "KSamplerAdvanced"):
                seed_key = "noise_seed" if "noise_seed" in inputs or ntype != "KSampler" else "seed"
                seed_nodes.append({"node_id": str(nid), "input_key": seed_key})
            elif ntype in ("VHS_VideoCombine", "SaveVideo"):
                score = -100 if any(k in title for k in ("二采", "高清", "720", "final")) else 0
                output_cands.append((score, str(nid)))
                if prefix_node is None and "filename_prefix" in inputs and not isinstance(inputs.get("filename_prefix"), list):
                    prefix_node = {"node_id": str(nid), "input_key": "filename_prefix"}

        node_count = len(nodes_summary)

    # Fallback: if no standalone Text node mapped yet, check MiniMaxH3 nodes
    if not prompt_cands:
        for s in nodes_summary:
            if s["class_type"] in ("MiniMaxH3ReferenceToVideo", "MiniMaxH3ImageToVideo"):
                prompt_cands.append((1, {"node_id": s["node_id"], "input_key": "prompt", "label": s["title"] or s["class_type"]}))
                if duration_node is None:
                    duration_node = {"node_id": s["node_id"], "input_key": "length", "unit": "frames"}
                if width_node is None:
                    width_node = {"node_id": s["node_id"], "input_key": "width"}
                if height_node is None:
                    height_node = {"node_id": s["node_id"], "input_key": "height"}
                break

    prompt_cands.sort(key=lambda x: x[0])
    image_cands.sort(key=lambda x: x[0])
    video_cands.sort(key=lambda x: x[0])
    audio_cands.sort(key=lambda x: x[0])
    output_cands.sort(key=lambda x: x[0])

    for cand_probe in ("MiniMaxH3ReferenceToVideo", "MiniMaxH3ImageToVideo", "ResolutionSelector", "VHS_VideoCombine", "SaveVideo", "KSampler", "SamplerCustomAdvanced"):
        if cand_probe in node_types_seen:
            probe_nodes.append(cand_probe)
    if install_text_compat and "Text" not in probe_nodes:
        probe_nodes.append("Text")

    supported_modes = ["R2VA_MULTI_REF"]
    if "MiniMaxH3ImageToVideo" in node_types_seen or any("hybrid" in m["filename"].lower() for m in models_raw):
        supported_modes.append("FL2VA_FRAMES")
    if len(supported_modes) == 1 and "R2VA_MULTI_REF" in supported_modes:
        # Custom packs work for FL2VA frames as long as they accept image slots
        if image_cands:
            supported_modes.append("FL2VA_FRAMES")

    return {
        "name": str(name or "").strip() or "自定义 ComfyUI 工作流",
        "is_builtin": False,
        "recommended_gpu": "G4" if any("hybrid" in m["filename"].lower() or "int8" in m["filename"].lower() for m in models_raw) else "A100",
        "supported_modes": supported_modes,
        "prompt_mode": "passthrough",
        "workflow_format": "ui" if ui_mode else "api",
        "workflow_data": copy.deepcopy(wf_data),
        "models": _dedup_models(models_raw),
        "custom_nodes": _dedup_repos(repos_raw),
        "pip_packages": [],
        "install_text_compat": install_text_compat,
        "probe_nodes": probe_nodes[:4],
        "slot_map": {
            "prompt_nodes": [x[1] for x in prompt_cands],
            "image_nodes": [x[1] for x in image_cands],
            "video_nodes": [x[1] for x in video_cands],
            "audio_nodes": [x[1] for x in audio_cands],
            "duration_node": duration_node,
            "seg_duration_node": seg_duration_node,
            "aspect_ratio_node": aspect_ratio_node,
            "width_node": width_node,
            "height_node": height_node,
            "seed_nodes": seed_nodes,
            "prefix_node": prefix_node,
            "output_nodes": [x[1] for x in output_cands],
        },
        "nodes_summary": nodes_summary,
        "node_count": node_count,
        "link_count": link_count,
    }


def _try_decode_embedded_workflow(raw_b64: str) -> Optional[dict[str, Any]]:
    cleaned = re.sub(r"\s+", "", str(raw_b64 or ""))
    if len(cleaned) < 40:
        return None
    try:
        blob = base64.b64decode(cleaned)
    except Exception:
        return None
    for decoder in (
        lzma.decompress,
        zlib.decompress,
        gzip.decompress,
        lambda b: b,
    ):
        try:
            obj = json.loads(decoder(blob).decode("utf-8"))
            if is_ui_workflow(obj) or is_api_workflow(obj):
                return obj
        except Exception:
            continue
    return None


def _strip_ipython_magics(src: str) -> str:
    kept: list[str] = []
    for line in src.splitlines():
        s = line.lstrip()
        if s.startswith("!") or s.startswith("%") or s.startswith("?"):
            kept.append("")
        else:
            kept.append(line)
    return "\n".join(kept)


def extract_engine_pack_from_ipynb(ipynb_path_or_dict: str | Path | dict[str, Any], *, name: str = "") -> dict[str, Any]:
    """
    纯静态安全解析 Colab `.ipynb` 笔记本（绝不执行任何代码）：
    - 自动提取内嵌 ComfyUI 工作流（LZMA/zlib/gzip+Base64 或直写 JSON）
    - 自动提取 Git 插件仓库 (`REPOS`)、HuggingFace 模型清单 (`MODEL_SPECS`)、额外 pip 依赖与槽位节点 ID
    - 自动剥离 Google Drive / Google Sheets 鉴权与表格同步代码。
    """
    if isinstance(ipynb_path_or_dict, (str, Path)):
        p = Path(ipynb_path_or_dict)
        nb = json.loads(p.read_text(encoding="utf-8"))
        default_name = p.stem
    elif isinstance(ipynb_path_or_dict, dict):
        nb = ipynb_path_or_dict
        default_name = "Colab 导入工作流"
    else:
        raise ValueError("无效的 .ipynb 输入类型")

    cells = nb.get("cells")
    if not isinstance(cells, list):
        raise ValueError("无效的 Jupyter Notebook 文件：缺少 cells 字段。")

    meta_colab = (nb.get("metadata") or {}).get("colab") or {}
    nb_gpu = str(meta_colab.get("gpuType") or "").strip().upper()
    if nb_gpu not in ("G4", "A100", "H100", "L4", "T4"):
        nb_gpu = ""

    extracted_wf: Optional[dict[str, Any]] = None
    explicit_repos: list[dict[str, str]] = []
    explicit_models: list[dict[str, str]] = []
    extra_pips: list[str] = []
    explicit_slots: dict[str, Any] = {}
    install_text_compat = False
    stripped_drive_or_sheets = False
    output_node_pairs: list[tuple[int, str]] = []

    for cell in cells:
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        raw_src = cell.get("source") or ""
        src = "".join(raw_src) if isinstance(raw_src, list) else str(raw_src)
        if not src.strip():
            continue

        if any(k in src for k in ("google.colab", "gspread", "drive_service", "drive.mount", "sheets.google")):
            stripped_drive_or_sheets = True
        if "comfyui_text_compat" in src or "SimpleTextNode" in src:
            install_text_compat = True

        # Extract pip install packages (static regex, filtering Drive/Sheets/builtin libs)
        for m in re.finditer(r"pip\s+install\s+([^\n\"';]+)", src):
            tokens = m.group(1).strip().split()
            for tok in tokens:
                tok_clean = tok.strip("\"'`,")
                if not tok_clean or tok_clean.startswith("-") or "/" in tok_clean or tok_clean.endswith(".txt"):
                    continue
                pkg_base = re.split(r"[=<>!~\[]", tok_clean)[0].lower()
                if pkg_base in _FILTERED_PIP_PACKAGES:
                    continue
                if pkg_base not in extra_pips and re.fullmatch(r"[A-Za-z0-9_.\-\[\]=<>!~]+", tok_clean):
                    extra_pips.append(tok_clean)

        # Extract output priority from find_node_videos(outputs, "364") etc.
        for line in src.splitlines():
            m_out = re.search(r"find_node_videos\s*\(\s*outputs\s*,\s*[\"'](\d+)[\"']\s*\)", line)
            if m_out:
                nid = m_out.group(1)
                low_line = line.lower()
                # Also look backwards briefly via simple score
                score = 0
                if "409" == nid:
                    score = 20
                if "364" == nid or "pass2" in low_line or "二采" in line:
                    score = -10
                output_node_pairs.append((score, nid))

        # Parse Python AST safely for assignments
        cleaned_src = _strip_ipython_magics(src)
        try:
            tree = ast.parse(cleaned_src)
        except SyntaxError:
            tree = None

        if tree is not None:
            for node in ast.walk(tree):
                if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                    continue
                tgt = node.targets[0]
                if not isinstance(tgt, ast.Name):
                    continue
                var = tgt.id
                try:
                    val = ast.literal_eval(node.value)
                except Exception:
                    continue

                if isinstance(val, str) and ("B64" in var.upper() or "WORKFLOW" in var.upper()):
                    cand_wf = _try_decode_embedded_workflow(val)
                    if cand_wf is not None:
                        extracted_wf = cand_wf
                elif isinstance(val, dict) and (is_ui_workflow(val) or is_api_workflow(val)):
                    extracted_wf = val
                elif var.upper() == "REPOS" and isinstance(val, (list, tuple)):
                    for item in val:
                        if isinstance(item, (list, tuple)) and len(item) >= 2:
                            explicit_repos.append({"folder": str(item[0]).strip(), "repo_url": str(item[1]).strip()})
                        elif isinstance(item, str) and "http" in item:
                            explicit_repos.append({"folder": Path(item.rstrip("/")).stem, "repo_url": item.strip()})
                elif var.upper() in ("MODEL_SPECS", "MODELS") and isinstance(val, (list, tuple)):
                    for item in val:
                        if isinstance(item, (list, tuple)) and len(item) >= 4:
                            explicit_models.append({
                                "subdir": str(item[0]).strip(),
                                "filename": str(item[1]).strip(),
                                "repo_id": str(item[2]).strip(),
                                "expected_path": str(item[3]).strip(),
                            })
                        elif isinstance(item, (list, tuple)) and len(item) == 3:
                            # (repo_id, hf_filename, local_rel)
                            local_rel = str(item[2]).strip()
                            subdir = local_rel.split("/", 1)[0] if "/" in local_rel else "diffusion_models"
                            fname = Path(local_rel).name
                            explicit_models.append({
                                "subdir": subdir,
                                "filename": fname,
                                "repo_id": str(item[0]).strip(),
                                "expected_path": str(item[1]).strip(),
                            })
                elif var.upper() in ("PROMPT_NODES", "IMAGE_NODES", "VIDEO_NODES", "AUDIO_NODES") and isinstance(val, dict):
                    ordered = sorted(val.items(), key=lambda kv: _extract_leading_index(str(kv[0]), 999))
                    if var.upper() == "PROMPT_NODES":
                        explicit_slots["prompt_nodes"] = [
                            {"node_id": str(nid), "input_key": "text", "label": str(k)} for k, nid in ordered
                        ]
                    elif var.upper() == "IMAGE_NODES":
                        explicit_slots["image_nodes"] = [
                            {"node_id": str(nid), "input_key": "image", "label": str(k)} for k, nid in ordered
                        ]
                    elif var.upper() == "VIDEO_NODES":
                        explicit_slots["video_nodes"] = [
                            {"node_id": str(nid), "input_key": "video", "label": str(k)} for k, nid in ordered
                        ]
                    elif var.upper() == "AUDIO_NODES":
                        explicit_slots["audio_nodes"] = [
                            {"node_id": str(nid), "input_key": "audio", "label": str(k)} for k, nid in ordered
                        ]

        # Regex fallback for long LZMA/B64 assignment inside strings if AST didn't fire
        if extracted_wf is None:
            for m_b64 in re.finditer(r"[A-Z0-9_]*B64\s*=\s*[\"']([A-Za-z0-9+/=\s]{80,})[\"']", src):
                cand_wf = _try_decode_embedded_workflow(m_b64.group(1))
                if cand_wf is not None:
                    extracted_wf = cand_wf
                    break

        # Inline JSON fallback (e.g. WORKFLOW_DATA = {...} or json.loads(r'''{...}'''))
        if extracted_wf is None and (('\"nodes\"' in src and '\"links\"' in src) or ('\"class_type\"' in src and '\"inputs\"' in src)):
            decoder = json.JSONDecoder()
            for m_obj in re.finditer(r"(?:=\s*|json\.loads\s*\(\s*(?:r|u)?(?:\"\"\"|'''|\"|'))(\{)", src):
                try:
                    cand_wf, _ = decoder.raw_decode(src, m_obj.start(1))
                    if is_ui_workflow(cand_wf) or is_api_workflow(cand_wf):
                        extracted_wf = cand_wf
                        break
                except Exception:
                    continue

    if extracted_wf is None:
        raise ValueError("未能从该 .ipynb 中提取到内嵌 ComfyUI 工作流 JSON（请直接从 ComfyUI 网页导出工作流 .json 导入）。")

    pack = analyze_comfy_workflow(extracted_wf, name=(name or default_name))
    if nb_gpu:
        pack["recommended_gpu"] = nb_gpu
    if install_text_compat:
        pack["install_text_compat"] = True
        if "Text" not in pack["probe_nodes"]:
            pack["probe_nodes"].append("Text")
    if explicit_repos:
        pack["custom_nodes"] = _dedup_repos(explicit_repos + pack["custom_nodes"])
    if explicit_models:
        pack["models"] = _dedup_models(explicit_models + pack["models"])
    if extra_pips:
        pack["pip_packages"] = extra_pips

    slot_map = pack["slot_map"]
    for skey in ("prompt_nodes", "image_nodes", "video_nodes", "audio_nodes"):
        if explicit_slots.get(skey):
            slot_map[skey] = explicit_slots[skey]

    if output_node_pairs:
        # Preserve unique IDs, prioritizing pass2/364 first
        seen_out: set[str] = set()
        ordered_outs: list[str] = []
        # Detect pass2_links vs pass1_links blocks if present
        pass2_ids: list[str] = []
        pass1_ids: list[str] = []
        for cell in cells:
            csrc = "".join(cell.get("source") or "")
            lines = csrc.splitlines()
            for idx_ln, ln in enumerate(lines):
                m_fn = re.search(r"find_node_videos\s*\(\s*outputs\s*,\s*[\"'](\d+)[\"']", ln)
                if not m_fn:
                    continue
                nid_fn = m_fn.group(1)
                ctx_prev = lines[idx_ln - 1].lower() if idx_ln > 0 else ""
                ctx_cur = ln.lower()
                if "pass2" in ctx_cur or "二采" in ln or ("pass2_links" in ctx_prev and "pass1" not in ctx_cur):
                    pass2_ids.append(nid_fn)
                elif "pass1" in ctx_cur or "一采" in ln or ("pass1_links" in ctx_prev and "pass2" not in ctx_cur):
                    pass1_ids.append(nid_fn)
        for nid in pass2_ids + [x[1] for x in sorted(output_node_pairs, key=lambda t: t[0])] + pass1_ids + (slot_map.get("output_nodes") or []):
            if nid not in seen_out:
                seen_out.add(nid)
                ordered_outs.append(nid)
        slot_map["output_nodes"] = ordered_outs

    pack["extract_summary"] = {
        "stripped_drive_or_sheets": stripped_drive_or_sheets,
        "node_count": pack["node_count"],
        "link_count": pack["link_count"],
        "model_count": len(pack["models"]),
        "repo_count": len(pack["custom_nodes"]),
        "output_nodes": list(slot_map.get("output_nodes") or []),
        "recommended_gpu": pack["recommended_gpu"],
    }
    return pack


def _match_aspect_ratio_option(
    object_info: dict[str, Any],
    node_class_type: str,
    input_key: str,
    ratio: str,
) -> str:
    """从 ComfyUI /object_info 动态匹配画面比例枚举选项（例如把 '9:16' 匹配为 '9:16 (Portrait)'）。"""
    r_clean = str(ratio or "9:16").strip()
    is_land = r_clean in ("16:9", "landscape", "横屏") or r_clean.startswith("16:9")
    target_token = "16:9" if is_land else "9:16"
    try:
        info = object_info.get(node_class_type) or {}
        inp = info.get("input") or {}
        spec = (inp.get("required") or {}).get(input_key) or (inp.get("optional") or {}).get(input_key)
        if isinstance(spec, list) and spec and isinstance(spec[0], list):
            choices = [str(c) for c in spec[0]]
            for ch in choices:
                if ch.strip().startswith(target_token):
                    return ch
            for ch in choices:
                if target_token in ch:
                    return ch
    except Exception:
        pass
    if is_land:
        return "16:9 (Widescreen)" if node_class_type == "ResolutionSelector" else "16:9"
    return "9:16 (Portrait)" if node_class_type == "ResolutionSelector" else "9:16"


def _assign_node_input(
    api_prompt: dict[str, Any],
    node_id: str,
    preferred_key: str,
    value: Any,
    fallback_keys: tuple[str, ...] = (),
) -> bool:
    nid = str(node_id or "").strip()
    if not nid or nid not in api_prompt:
        return False
    node_obj = api_prompt[nid]
    inputs = node_obj.setdefault("inputs", {})
    if preferred_key and (preferred_key in inputs or not fallback_keys):
        inputs[preferred_key] = value
        return True
    for fk in fallback_keys:
        if fk in inputs:
            inputs[fk] = value
            return True
    if preferred_key:
        inputs[preferred_key] = value
        return True
    return False


def compile_engine_pack_prompt(
    engine_pack: dict[str, Any],
    object_info: dict[str, Any],
    *,
    prompt_text: str = "",
    remote_image_names: Optional[list[str]] = None,
    segment_prompts: Optional[list[str]] = None,
    remote_video_names: Optional[list[str]] = None,
    remote_audio_names: Optional[list[str]] = None,
    duration_sec: float = 10.0,
    seg_duration_sec: float = 0.0,
    ratio: str = "9:16",
    width: int = 768,
    height: int = 1344,
    seed: Optional[int] = None,
    seg_no: str = "seg01",
    prefix: str = "story",
) -> tuple[dict[str, Any], list[str]]:
    """
    将引擎包工作流模板与运行期任务参数编译为可执行 ComfyUI API Prompt JSON：
    - 自动将未用到的参考图/参考视频/参考音频槽位节点静音剔除；
    - 按 `slot_map` 写入提示词、多段提示词、参考素材、总时长、分段时长、宽高比、随机种子与输出前缀。
    """
    wf = engine_pack.get("workflow_data")
    if not wf:
        raise ValueError(f"引擎包「{engine_pack.get('name') or engine_pack.get('pack_id')}」缺少工作流 JSON 数据。")

    slot_map = engine_pack.get("slot_map") or {}
    img_slots = list(slot_map.get("image_nodes") or [])
    vid_slots = list(slot_map.get("video_nodes") or [])
    aud_slots = list(slot_map.get("audio_nodes") or [])
    prompt_slots = list(slot_map.get("prompt_nodes") or [])

    imgs = [str(x).strip() for x in (remote_image_names or []) if str(x or "").strip()]
    vids = [str(x).strip() for x in (remote_video_names or []) if str(x or "").strip()]
    auds = [str(x).strip() for x in (remote_audio_names or []) if str(x or "").strip()]

    muted_ids: set[str] = set()
    for idx, slot in enumerate(img_slots):
        if idx >= len(imgs) and slot.get("node_id"):
            muted_ids.add(str(slot["node_id"]))
    for idx, slot in enumerate(vid_slots):
        if idx >= len(vids) and slot.get("node_id"):
            muted_ids.add(str(slot["node_id"]))
    for idx, slot in enumerate(aud_slots):
        if idx >= len(auds) and slot.get("node_id"):
            muted_ids.add(str(slot["node_id"]))

    if is_ui_workflow(wf):
        api_prompt, missing = ui_to_api_prompt(wf, object_info or {}, muted_node_ids=muted_ids)
        if missing:
            raise RuntimeError(f"远程 Colab ComfyUI 缺少工作流所需节点类型：{', '.join(missing)}")
    elif is_api_workflow(wf):
        api_prompt = prune_api_workflow_muted_nodes(wf, muted_ids)
    else:
        raise ValueError("引擎包中的 workflow_data 格式无效。")

    # 1. Media assignments
    for idx, fname in enumerate(imgs[: len(img_slots)]):
        slot = img_slots[idx]
        _assign_node_input(api_prompt, str(slot["node_id"]), str(slot.get("input_key") or "image"), fname, ("image",))
    for idx, fname in enumerate(vids[: len(vid_slots)]):
        slot = vid_slots[idx]
        _assign_node_input(api_prompt, str(slot["node_id"]), str(slot.get("input_key") or "video"), fname, ("video",))
    for idx, fname in enumerate(auds[: len(aud_slots)]):
        slot = aud_slots[idx]
        _assign_node_input(api_prompt, str(slot["node_id"]), str(slot.get("input_key") or "audio"), fname, ("audio",))

    # 2. Prompts (single or multi-segment)
    seg_list: list[str] = []
    if segment_prompts:
        seg_list = [str(p or "").strip() for p in segment_prompts if str(p or "").strip()]
    elif "\n===SEG===\n" in str(prompt_text or ""):
        seg_list = [p.strip() for p in str(prompt_text).split("\n===SEG===\n") if p.strip()]
    elif str(prompt_text or "").strip():
        seg_list = [str(prompt_text).strip()]

    for idx, ptxt in enumerate(seg_list[: len(prompt_slots)]):
        slot = prompt_slots[idx]
        _assign_node_input(
            api_prompt,
            str(slot["node_id"]),
            str(slot.get("input_key") or "text"),
            ptxt,
            ("text", "prompt", "string", "value"),
        )

    # 3. Duration & segment duration
    dur_slot = slot_map.get("duration_node")
    if isinstance(dur_slot, dict) and dur_slot.get("node_id"):
        unit = str(dur_slot.get("unit") or "seconds").lower()
        dur_val: Any = compute_h3_frame_length(duration_sec) if unit == "frames" else float(duration_sec)
        _assign_node_input(api_prompt, str(dur_slot["node_id"]), str(dur_slot.get("input_key") or "value"), dur_val, ("value", "length"))

    seg_dur_slot = slot_map.get("seg_duration_node")
    if isinstance(seg_dur_slot, dict) and seg_dur_slot.get("node_id"):
        _assign_node_input(api_prompt, str(seg_dur_slot["node_id"]), str(seg_dur_slot.get("input_key") or "value"), float(seg_duration_sec), ("value",))

    # 4. Aspect ratio & dimensions
    ar_slot = slot_map.get("aspect_ratio_node")
    if isinstance(ar_slot, dict) and ar_slot.get("node_id"):
        ar_nid = str(ar_slot["node_id"])
        ar_key = str(ar_slot.get("input_key") or "aspect_ratio")
        if ar_nid in api_prompt:
            ctype = str(api_prompt[ar_nid].get("class_type") or "")
            matched_ar = _match_aspect_ratio_option(object_info or {}, ctype, ar_key, ratio)
            _assign_node_input(api_prompt, ar_nid, ar_key, matched_ar, ("aspect_ratio",))

    w_slot = slot_map.get("width_node")
    if isinstance(w_slot, dict) and w_slot.get("node_id"):
        _assign_node_input(api_prompt, str(w_slot["node_id"]), str(w_slot.get("input_key") or "width"), int(width), ("width",))
    h_slot = slot_map.get("height_node")
    if isinstance(h_slot, dict) and h_slot.get("node_id"):
        _assign_node_input(api_prompt, str(h_slot["node_id"]), str(h_slot.get("input_key") or "height"), int(height), ("height",))

    # 5. Distinct seeds per seed node
    base_seed = int(seed if seed is not None else (secrets.randbelow(2_000_000_000) + 1))
    for idx, sslot in enumerate(slot_map.get("seed_nodes") or []):
        if isinstance(sslot, dict) and sslot.get("node_id"):
            _assign_node_input(
                api_prompt,
                str(sslot["node_id"]),
                str(sslot.get("input_key") or "noise_seed"),
                base_seed + idx * 1000,
                ("noise_seed", "seed"),
            )

    # 6. Output filename prefix
    px_slot = slot_map.get("prefix_node")
    if isinstance(px_slot, dict) and px_slot.get("node_id"):
        _assign_node_input(
            api_prompt,
            str(px_slot["node_id"]),
            str(px_slot.get("input_key") or "value"),
            f"{_safe_prefix(prefix)}_{_safe_prefix(seg_no)}",
            ("value", "filename_prefix"),
        )

    output_nodes = [str(x) for x in (slot_map.get("output_nodes") or []) if str(x).strip()]
    return api_prompt, output_nodes
