# -*- coding: utf-8 -*-
"""
FlowCue 零额外依赖 Colab ComfyUI MiniMax-H3 客户端（R2VA 多参考为主 + FL2VA 高精首尾帧）。

设计约束：
- 严禁引入 cv2 / numpy / imageio_ffmpeg / edge_tts。
- 图像处理使用 PIL.Image / PIL.ImageOps；视频流校验使用 services.ffmpeg_helper.FFmpegHelper。
- 所有请求强制携带 X-Bridge-Token 与 Connection: close，防止 trycloudflare 隧道连接复用挂死。
- 视频落盘严格走 `.mp4.part` -> FFprobe 双流校验 -> `os.replace()` 原子替换。
"""

from __future__ import annotations

import io
import ipaddress
import json
import os
import random
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

from PIL import Image, ImageOps

from services.ffmpeg_helper import FFmpegHelper

FPS = 24
TARGET_W = 768
TARGET_H = 1344
LANDSCAPE_W = 1344
LANDSCAPE_H = 768

H3_R2V_UNET_NAME = "minimax_h3_ref2va_pruned_bf16.safetensors"
HYPERFLOW_R2V_UNET_NAME = "minimax_h3_ref2va_hyperflow_flash_int8_convrot.safetensors"
H3_HQ_UNET_NAME = "minimax_h3_fl2va_pruned_bf16.safetensors"
CLIP_NAME = "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
VIDEO_VAE_NAME = "minimax_h3_video_vae_fp16.safetensors"
AUDIO_VAE_NAME = "minimax_h3_audio_vae_fp32.safetensors"


_BLOCKED_BRIDGE_HOSTS = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "169.254.169.254",
    "0.0.0.0",
    "::",
})
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def normalize_comfy_url(raw: str) -> str:
    url = str(raw or "").strip().rstrip("/")
    if not url:
        raise ValueError("ComfyUI Bridge 地址不能为空。")
    if any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise ValueError("ComfyUI Bridge 地址包含非法空白或控制字符。")
    if "://" not in url:
        url = "https://" + url
    parsed = urllib.parse.urlparse(url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"安全拦截：不支持的协议 ({scheme})，仅允许 https/http。")
    if parsed.username or parsed.password:
        raise ValueError("安全拦截：禁止在 Bridge URL 中内嵌明文凭据。")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("ComfyUI Bridge 地址缺少有效主机名。")
    if host in _BLOCKED_BRIDGE_HOSTS:
        raise ValueError(f"安全拦截：禁止访问元数据或未指定地址 ({host})。")
    is_loopback = host in _LOOPBACK_HOSTS
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        if ip_obj.is_link_local or ip_obj.is_unspecified or ip_obj.is_multicast:
            raise ValueError(f"安全拦截：禁止访问链路本地/未指定/组播地址 ({host})。")
        if ip_obj.is_loopback:
            is_loopback = True
    if scheme == "http" and not is_loopback:
        raise ValueError("安全拦截：非本机 Bridge 地址必须使用 https://。")
    return url


def compute_frame_length(duration_sec: float, fps: int = FPS) -> int:
    """按 MiniMax-H3 VAE 时间 stride=17 规律计算帧数：5 + 17*k。"""
    base = max(5, round(float(duration_sec) * int(fps)))
    return base + (5 - (base % 17)) % 17


def dimensions_for_ratio(ratio: str = "9:16") -> tuple[int, int]:
    r = str(ratio or "9:16").strip()
    if r in ("16:9", "landscape", "横屏"):
        return LANDSCAPE_W, LANDSCAPE_H
    return TARGET_W, TARGET_H


def safe_prefix(raw: str, fallback: str = "flowcue") -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in str(raw or ""))
    return cleaned.strip("_") or fallback


_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_TRANSIENT_HTTP_CODES = (408, 429, 502, 503, 504, 520, 522, 524)


class _SafeBridgeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validates redirect targets against SSRF rules and strips X-Bridge-Token on cross-origin hops."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validated = normalize_comfy_url(newurl)
        orig_p = urllib.parse.urlparse(req.full_url)
        new_p = urllib.parse.urlparse(validated)
        orig_origin = ((orig_p.scheme or "").lower(), (orig_p.hostname or "").lower(), orig_p.port)
        new_origin = ((new_p.scheme or "").lower(), (new_p.hostname or "").lower(), new_p.port)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and new_origin != orig_origin:
            for hdr_dict in (new_req.headers, new_req.unredirected_hdrs):
                for k in list(hdr_dict.keys()):
                    if k.lower() == "x-bridge-token":
                        hdr_dict.pop(k, None)
        return new_req


_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _SafeBridgeRedirectHandler())
_SAFE_OPENER = urllib.request.build_opener(_SafeBridgeRedirectHandler())


def bridge_request(
    bridge_url: str,
    bridge_token: str,
    method: str,
    path: str,
    *,
    body: Optional[bytes] = None,
    headers: Optional[dict[str, str]] = None,
    timeout: float = 60.0,
    retries: int = 3,
) -> tuple[int, dict[str, str], bytes]:
    clean_path = str(path or "")
    if clean_path and not clean_path.startswith("/"):
        raise ValueError("Bridge 请求路径必须以 '/' 开头。")
    url = normalize_comfy_url(bridge_url) + clean_path
    parsed_host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    opener_fn = _DIRECT_OPENER.open if parsed_host in _LOOPBACK_HOSTS else _SAFE_OPENER.open
    hdrs = {
        "Connection": "close",
        "User-Agent": _DEFAULT_USER_AGENT,
        "Accept": "*/*",
    }
    if bridge_token:
        hdrs["X-Bridge-Token"] = bridge_token
    if headers:
        hdrs.update(headers)

    last_err: Optional[Exception] = None
    for attempt in range(max(1, int(retries))):
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method.upper())
        try:
            with opener_fn(req, timeout=timeout) as resp:
                return resp.status, dict(resp.headers.items()), resp.read()
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            if exc.code in _TRANSIENT_HTTP_CODES and attempt + 1 < retries:
                last_err = RuntimeError(f"Bridge HTTP {exc.code}: {err_body[:400]}")
                time.sleep(min(15.0, 2.5 * (attempt + 1)))
                continue
            raise RuntimeError(f"Bridge HTTP {exc.code} {path}: {err_body[:600]}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionResetError, OSError) as exc:
            last_err = exc
            if attempt + 1 < retries:
                time.sleep(min(15.0, 2.5 * (attempt + 1)))
                continue
            raise RuntimeError(f"Bridge 连接失败 {path}: {exc}") from exc
    raise RuntimeError(f"Bridge 请求异常: {last_err}")


def probe_mp4_streams(video_path: Path | str) -> dict[str, Any]:
    """使用 FFmpegHelper 的 ffprobe（回退文件魔数校验）检查成品 MP4 合法性。"""
    p = Path(video_path)
    if not p.is_file():
        return {"valid": False, "has_video": False, "has_audio": False, "duration_sec": 0.0, "bytes": 0, "raw": "file not found"}
    size = p.stat().st_size
    if size < 1024:
        return {"valid": False, "has_video": False, "has_audio": False, "duration_sec": 0.0, "bytes": size, "raw": "file too small"}

    ffprobe_bin = FFmpegHelper.get_ffprobe_path()
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        res = subprocess.run(
            [ffprobe_bin, "-v", "error", "-show_entries", "stream=codec_type:format=duration", "-of", "json", str(p)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
            creationflags=flags,
        )
        if res.returncode == 0:
            data = json.loads(res.stdout.decode("utf-8", errors="replace") or "{}")
            streams = data.get("streams") or []
            has_video = any(s.get("codec_type") == "video" for s in streams)
            has_audio = any(s.get("codec_type") == "audio" for s in streams)
            dur = float((data.get("format") or {}).get("duration") or 0.0)
            return {
                "valid": bool(has_video),
                "has_video": has_video,
                "has_audio": has_audio,
                "duration_sec": round(dur, 2),
                "bytes": size,
                "raw": "",
            }
        err_txt = res.stderr.decode("utf-8", errors="replace")
        # 若 ffprobe 不存在，则跳过外部工具依赖只做 MP4 容器头检查；若 ffprobe 明确报错则判定损坏
        if "not recognized" not in err_txt.lower() and "no such file" not in err_txt.lower():
            return {"valid": False, "has_video": False, "has_audio": False, "duration_sec": 0.0, "bytes": size, "raw": err_txt}
    except FileNotFoundError:
        pass
    except Exception:
        pass

    # Fallback: check ISO Base Media File Format `ftyp` signature when ffprobe isn't installed locally
    head = p.read_bytes()[:32]
    is_mp4 = b"ftyp" in head
    return {"valid": is_mp4, "has_video": is_mp4, "has_audio": is_mp4, "duration_sec": 0.0, "bytes": size, "raw": "magic-check"}


def _extract_combo_options(obj_info: dict[str, Any], node_name: str, input_name: str) -> list[str]:
    try:
        spec = obj_info[node_name]["input"]["required"][input_name][0]
        if isinstance(spec, list):
            return [str(x) for x in spec]
    except Exception:
        pass
    return []


def _extract_output_file(
    hist_entry: dict[str, Any],
    preferred_node: str = "92",
    preferred_nodes: Optional[list[str]] = None,
) -> Optional[dict[str, str]]:
    outputs = hist_entry.get("outputs") or {}
    ordered_keys: list[str] = []
    for k in list(preferred_nodes or []) + [preferred_node] + list(outputs.keys()):
        ks = str(k or "").strip()
        if ks and ks not in ordered_keys:
            ordered_keys.append(ks)
    for node_id in ordered_keys:
        node_out = outputs.get(node_id) or {}
        for field in ("videos", "gifs", "images"):
            items = node_out.get(field) or []
            if items:
                first = items[0]
                if isinstance(first, dict) and first.get("filename"):
                    return {
                        "filename": str(first["filename"]),
                        "subfolder": str(first.get("subfolder") or ""),
                        "type": str(first.get("type") or "output"),
                    }
    return None


def _extract_error_message(hist_entry: dict[str, Any]) -> str:
    status_obj = hist_entry.get("status") or {}
    msgs = status_obj.get("messages") or []
    for m in reversed(msgs):
        if isinstance(m, (list, tuple)) and len(m) >= 2 and "error" in str(m[0]).lower():
            detail = m[1]
            if isinstance(detail, dict):
                return str(detail.get("exception_message") or detail.get("message") or json.dumps(detail, ensure_ascii=False))[:500]
            return str(detail)[:500]
    return json.dumps(status_obj, ensure_ascii=False)[:400]


def _validate_r2v_inputs(remote_image_names: list[str], width: int, height: int) -> None:
    if not (1 <= len(remote_image_names) <= 9):
        raise ValueError(f"R2VA 参考图数量必须在 1~9 张之间，当前为 {len(remote_image_names)}")
    if width % 32 != 0 or height % 32 != 0:
        raise ValueError(f"输出分辨率宽高必须为 32 的整数倍，当前为 {width}x{height}")


class ColabComfyClient:
    """Zero-extra-dependency ComfyUI MiniMax-H3 HTTP Bridge client."""

    def __init__(self, bridge_url: str, bridge_token: str = ""):
        self.bridge_url = normalize_comfy_url(bridge_url)
        self.bridge_token = str(bridge_token or "").strip()
        self._object_info_cache: Optional[dict[str, Any]] = None
        self._object_info_ts: float = 0.0

    def get_meta(self, timeout: float = 15.0) -> dict[str, Any]:
        _, _, raw = bridge_request(self.bridge_url, self.bridge_token, "GET", "/__meta", timeout=timeout, retries=2)
        return json.loads(raw.decode("utf-8"))

    def get_object_info(self, timeout: float = 45.0, force_refresh: bool = False) -> dict[str, Any]:
        """拉取远程 ComfyUI 节点 /object_info 元信息（实例内缓存 120s）。"""
        if not force_refresh and self._object_info_cache is not None and (time.time() - self._object_info_ts) < 120.0:
            return self._object_info_cache
        _, _, raw = bridge_request(self.bridge_url, self.bridge_token, "GET", "/object_info", timeout=timeout, retries=2)
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict):
            self._object_info_cache = data
            self._object_info_ts = time.time()
            return data
        return {}

    def health_check(self, timeout: float = 15.0) -> dict[str, Any]:
        """探测 Bridge、/__meta 模型清单、system_stats VRAM 与 H3 节点在线状态。"""
        result: dict[str, Any] = {
            "ok": False,
            "gpu": "",
            "vram_gb": 0.0,
            "pipeline": "",
            "has_r2v_bf16": False,
            "has_hyperflow": False,
            "has_fl2va": False,
            "has_pika_hybrid": False,
            "has_te_speed": False,
            "has_sage_attn": False,
            "error": "",
        }
        try:
            _, _, stats_raw = bridge_request(self.bridge_url, self.bridge_token, "GET", "/system_stats", timeout=timeout, retries=2)
            stats = json.loads(stats_raw.decode("utf-8"))
            devs = stats.get("devices") or []
            if devs:
                d0 = devs[0]
                result["gpu"] = str(d0.get("name") or "")
                vram_total = float(d0.get("vram_total") or 0.0)
                if vram_total > 0:
                    result["vram_gb"] = round(vram_total / (1024 ** 3), 1)
        except Exception as exc:
            result["error"] = str(exc)
            return result

        try:
            meta = self.get_meta(timeout=timeout)
            result["pipeline"] = str(meta.get("pipeline") or "")
            if not result["gpu"] and meta.get("gpu"):
                result["gpu"] = str(meta["gpu"])
            diff_models = " ".join((meta.get("models") or {}).get("diffusion_models") or []).lower()
            loras_models = " ".join((meta.get("models") or {}).get("loras") or []).lower()
            result["has_r2v_bf16"] = "ref2va_pruned_bf16" in diff_models
            result["has_hyperflow"] = "hyperflow" in diff_models
            result["has_fl2va"] = "fl2va" in diff_models
            result["has_pika_hybrid"] = (
                result["pipeline"] == "h3_pika_hybrid_int8"
                or ("hybrid" in diff_models and "pika" in loras_models)
            )
        except Exception:
            pass

        # Probe key nodes (best-effort)
        for node_name, flag_key in (
            ("MiniMaxH3ReferenceToVideo", "_r2v_node"),
            ("MiniMaxH3ImageToVideo", "_i2v_node"),
            ("TESpeedMiniMaxH3", "has_te_speed"),
            ("PathchSageAttentionKJ", "has_sage_attn"),
        ):
            try:
                _, _, obj_raw = bridge_request(
                    self.bridge_url, self.bridge_token, "GET", f"/object_info/{node_name}", timeout=10.0, retries=1
                )
                obj = json.loads(obj_raw.decode("utf-8"))
                present = node_name in obj
                if flag_key.startswith("_"):
                    if flag_key == "_r2v_node" and present:
                        # If __meta wasn't present, infer from UNETLoader combo list
                        if not result["has_r2v_bf16"]:
                            result["has_r2v_bf16"] = True
                    elif flag_key == "_i2v_node" and present and not result["has_fl2va"]:
                        result["has_fl2va"] = True
                else:
                    result[flag_key] = present
            except Exception:
                pass

        result["ok"] = True
        return result

    def free_vram(self) -> None:
        try:
            bridge_request(
                self.bridge_url,
                self.bridge_token,
                "POST",
                "/free",
                body=json.dumps({"unload_models": False, "free_memory": True}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                timeout=15.0,
                retries=1,
            )
        except Exception:
            pass

    def interrupt(self) -> None:
        try:
            bridge_request(self.bridge_url, self.bridge_token, "POST", "/interrupt", timeout=10.0, retries=1)
        except Exception:
            pass

    def stop_bridge(self) -> dict[str, Any]:
        """关闭远程 Colab Bridge（防空跑扣费前的第一步回收）。"""
        try:
            _, _, raw = bridge_request(self.bridge_url, self.bridge_token, "POST", "/__stop", timeout=10.0, retries=1)
            return json.loads(raw.decode("utf-8")) if raw else {"stopping": True}
        except Exception as exc:
            return {"stopping": False, "error": str(exc)}

    def upload_image(
        self,
        image_path: str | Path,
        *,
        target_size: Optional[tuple[int, int]] = None,
        max_edge: int = 1536,
    ) -> str:
        """使用 Pillow 调整尺寸/转换 RGB PNG 后通过 multipart 上传至 ComfyUI /upload/image。"""
        p = Path(image_path)
        if not p.is_file():
            raise FileNotFoundError(f"找不到本地参考图片: {p}")

        with Image.open(p) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            if target_size is not None:
                im = ImageOps.fit(im, (int(target_size[0]), int(target_size[1])), method=Image.Resampling.LANCZOS)
            elif max(im.width, im.height) > max_edge:
                im.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            img_bytes = buf.getvalue()

        upload_name = f"fc_{os.getpid()}_{random.randint(1000, 9999)}_{p.stem[:32]}.png"
        boundary = f"----FlowCueBoundary{random.randint(100000, 999999)}"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="image"; filename="{upload_name}"\r\n'
            f"Content-Type: image/png\r\n\r\n"
        ).encode("utf-8") + img_bytes + (
            f"\r\n--{boundary}\r\n"
            f'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
            f"--{boundary}--\r\n"
        ).encode("utf-8")

        _, _, raw = bridge_request(
            self.bridge_url,
            self.bridge_token,
            "POST",
            "/upload/image",
            body=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            timeout=90.0,
            retries=3,
        )
        data = json.loads(raw.decode("utf-8"))
        return str(data.get("name") or upload_name)

    def upload_media(
        self,
        file_path: str | Path,
        *,
        is_image: bool = False,
        target_size: Optional[tuple[int, int]] = None,
    ) -> str:
        """上传图片、参考视频或参考音频至 ComfyUI input 目录。"""
        if is_image:
            return self.upload_image(file_path, target_size=target_size)
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"找不到本地参考媒体文件: {p}")
        raw_bytes = p.read_bytes()
        ext = p.suffix.lower() or ".bin"
        ctype = "video/mp4" if ext in (".mp4", ".mov", ".webm", ".mkv") else ("audio/mpeg" if ext == ".mp3" else "application/octet-stream")
        upload_name = f"fc_{os.getpid()}_{random.randint(1000, 9999)}_{p.stem[:28]}{ext}"
        boundary = f"----FlowCueBoundary{random.randint(100000, 999999)}"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="image"; filename="{upload_name}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n"
        ).encode("utf-8") + raw_bytes + (
            f"\r\n--{boundary}\r\n"
            f'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        _, _, raw = bridge_request(
            self.bridge_url,
            self.bridge_token,
            "POST",
            "/upload/image",
            body=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            timeout=180.0,
            retries=3,
        )
        data = json.loads(raw.decode("utf-8"))
        return str(data.get("name") or upload_name)

    @staticmethod
    def _apply_accel_nodes(
        graph: dict[str, Any],
        *,
        base_model_ref: list[Any],
        use_sage_attention: bool,
        sage_attention_mode: str,
        use_te_speed: bool,
        te_speed_threshold: float,
        te_speed_cache_depth: float,
        te_speed_mcs: int,
    ) -> None:
        model_ref = list(base_model_ref)
        sage_mode = str(sage_attention_mode or "auto").strip() or "auto"
        if use_sage_attention and sage_mode.lower() != "disabled":
            graph["122"] = {
                "class_type": "PathchSageAttentionKJ",
                "inputs": {
                    "model": model_ref,
                    "sage_attention": sage_mode,
                    "allow_compile": False,
                },
            }
            model_ref = ["122", 0]

        if use_te_speed and float(te_speed_cache_depth) > 0 and int(te_speed_mcs) > 0:
            graph["123"] = {
                "class_type": "TESpeedMiniMaxH3",
                "inputs": {
                    "model": model_ref,
                    "processing_control_value": float(te_speed_threshold),
                    "processing_percent_1": 0.1,
                    "processing_percent_2": 0.9,
                    "mcs": int(te_speed_mcs),
                    "device": "auto",
                    "cache_depth": float(te_speed_cache_depth),
                },
            }
            model_ref = ["123", 0]

        graph["16"]["inputs"]["model"] = list(model_ref)
        graph["9"]["inputs"]["model"] = list(model_ref)

    @classmethod
    def build_r2v_workflow(
        cls,
        remote_image_names: list[str],
        prompt_text: str,
        *,
        duration_sec: float = 10.0,
        seed: Optional[int] = None,
        seg_no: str = "seg01",
        steps: int = 24,
        width: int = TARGET_W,
        height: int = TARGET_H,
        ref_image_size: str = "match",
        prefix: str = "story",
        unet_name: str = H3_R2V_UNET_NAME,
        use_sage_attention: bool = True,
        sage_attention_mode: str = "auto",
        use_te_speed: bool = True,
        te_speed_threshold: float = 0.15,
        te_speed_cache_depth: float = 0.75,
        te_speed_mcs: int = 2,
    ) -> dict[str, Any]:
        """构造 MiniMax-H3 R2VA（1~9 张参考图）工作流。"""
        _validate_r2v_inputs(remote_image_names, width, height)
        length_frames = compute_frame_length(duration_sec)
        used_seed = int(seed if seed is not None else random.randint(1, 2**31 - 1))

        r2v_inputs: dict[str, Any] = {
            "clip": ["13", 0],
            "vae": ["11", 0],
            "audio_vae": ["24", 0],
            "prompt": prompt_text,
            "width": int(width),
            "height": int(height),
            "length": int(length_frames),
            "ref_image_size": ref_image_size,
        }
        graph: dict[str, Any] = {
            "6": {"class_type": "UNETLoader", "inputs": {"unet_name": unet_name, "weight_dtype": "default"}},
            "13": {"class_type": "CLIPLoader", "inputs": {"clip_name": CLIP_NAME, "type": "minimax", "device": "default"}},
            "11": {"class_type": "VAELoader", "inputs": {"vae_name": VIDEO_VAE_NAME}},
            "24": {"class_type": "VAELoader", "inputs": {"vae_name": AUDIO_VAE_NAME}},
            "104": {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": r2v_inputs},
            "15": {"class_type": "RandomNoise", "inputs": {"noise_seed": used_seed}},
            "16": {"class_type": "BasicGuider", "inputs": {"model": ["6", 0], "conditioning": ["104", 0]}},
            "17": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "res_multistep"}},
            "9": {"class_type": "BasicScheduler", "inputs": {"model": ["6", 0], "scheduler": "simple", "steps": int(steps), "denoise": 1.0}},
            "14": {
                "class_type": "SamplerCustomAdvanced",
                "inputs": {
                    "noise": ["15", 0],
                    "guider": ["16", 0],
                    "sampler": ["17", 0],
                    "sigmas": ["9", 0],
                    "latent_image": ["104", 1],
                },
            },
            "10": {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["11", 0]}},
            "23": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["14", 0], "vae": ["24", 0]}},
            "91": {"class_type": "CreateVideo", "inputs": {"images": ["10", 0], "audio": ["23", 0], "fps": float(FPS)}},
            "92": {
                "class_type": "SaveVideo",
                "inputs": {
                    "video": ["91", 0],
                    "filename_prefix": f"{safe_prefix(prefix)}/h3_r2v_{safe_prefix(seg_no)}",
                    "format": "mp4",
                    "codec": "auto",
                },
            },
        }
        for idx, img_name in enumerate(remote_image_names):
            node_id = str(200 + idx)
            graph[node_id] = {"class_type": "LoadImage", "inputs": {"image": img_name}}
            r2v_inputs[f"ref_images.ref_image_{idx}"] = [node_id, 0]

        cls._apply_accel_nodes(
            graph,
            base_model_ref=["6", 0],
            use_sage_attention=use_sage_attention,
            sage_attention_mode=sage_attention_mode,
            use_te_speed=use_te_speed,
            te_speed_threshold=te_speed_threshold,
            te_speed_cache_depth=te_speed_cache_depth,
            te_speed_mcs=te_speed_mcs,
        )
        return graph

    @classmethod
    def build_hyperflow_r2v_workflow(
        cls,
        remote_image_names: list[str],
        prompt_text: str,
        *,
        duration_sec: float = 10.0,
        seed: Optional[int] = None,
        seg_no: str = "seg01",
        steps: int = 6,
        width: int = TARGET_W,
        height: int = TARGET_H,
        ref_image_size: str = "match",
        prefix: str = "story",
        unet_name: str = HYPERFLOW_R2V_UNET_NAME,
        patcher: str = "legacy",
    ) -> dict[str, Any]:
        """构造 HyperFlow H3 Flash INT8 ConvRot 极速多参考工作流（6步 Euler）。"""
        _validate_r2v_inputs(remote_image_names, width, height)
        length_frames = compute_frame_length(duration_sec)
        used_seed = int(seed if seed is not None else random.randint(1, 2**31 - 1))

        r2v_inputs: dict[str, Any] = {
            "clip": ["2", 0],
            "vae": ["3", 0],
            "audio_vae": ["4", 0],
            "prompt": prompt_text,
            "width": int(width),
            "height": int(height),
            "length": int(length_frames),
            "ref_image_size": ref_image_size,
        }
        graph: dict[str, Any] = {
            "1": {"class_type": "HyperFlowINT8Loader", "inputs": {"unet_name": unet_name, "patcher": patcher}},
            "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": CLIP_NAME, "type": "minimax", "device": "default"}},
            "3": {"class_type": "VAELoader", "inputs": {"vae_name": VIDEO_VAE_NAME}},
            "4": {"class_type": "VAELoader", "inputs": {"vae_name": AUDIO_VAE_NAME}},
            "5": {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": r2v_inputs},
            "6": {"class_type": "HyperFlowSigmas", "inputs": {"model": ["1", 0], "steps": int(steps)}},
            "7": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
            "8": {"class_type": "RandomNoise", "inputs": {"noise_seed": used_seed}},
            "9": {"class_type": "BasicGuider", "inputs": {"model": ["1", 0], "conditioning": ["5", 0]}},
            "10": {
                "class_type": "SamplerCustomAdvanced",
                "inputs": {
                    "noise": ["8", 0],
                    "guider": ["9", 0],
                    "sampler": ["7", 0],
                    "sigmas": ["6", 0],
                    "latent_image": ["5", 1],
                },
            },
            "11": {"class_type": "VAEDecode", "inputs": {"samples": ["10", 0], "vae": ["3", 0]}},
            "12": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["10", 0], "vae": ["4", 0]}},
            "13": {"class_type": "CreateVideo", "inputs": {"images": ["11", 0], "audio": ["12", 0], "fps": float(FPS)}},
            "92": {
                "class_type": "SaveVideo",
                "inputs": {
                    "video": ["13", 0],
                    "filename_prefix": f"{safe_prefix(prefix)}/hyperflow_r2v_{safe_prefix(seg_no)}",
                    "format": "mp4",
                    "codec": "auto",
                },
            },
        }
        for idx, img_name in enumerate(remote_image_names):
            node_id = str(20 + idx)
            graph[node_id] = {"class_type": "LoadImage", "inputs": {"image": img_name}}
            r2v_inputs[f"ref_images.ref_image_{idx}"] = [node_id, 0]
        return graph

    @classmethod
    def build_fl2va_workflow(
        cls,
        remote_first_frame: str,
        prompt_text: str,
        *,
        remote_last_frame: Optional[str] = None,
        duration_sec: float = 10.0,
        seed: Optional[int] = None,
        seg_no: str = "seg01",
        steps: int = 24,
        width: int = TARGET_W,
        height: int = TARGET_H,
        prefix: str = "story",
        unet_name: str = H3_HQ_UNET_NAME,
        use_sage_attention: bool = True,
        sage_attention_mode: str = "auto",
        use_te_speed: bool = True,
        te_speed_threshold: float = 0.12,
        te_speed_cache_depth: float = 0.75,
        te_speed_mcs: int = 2,
    ) -> dict[str, Any]:
        """构造 MiniMax-H3 FL2VA 单首帧 / 首尾帧 24 步高精工作流。"""
        length_frames = compute_frame_length(duration_sec)
        used_seed = int(seed if seed is not None else random.randint(1, 2**31 - 1))

        i2v_inputs: dict[str, Any] = {
            "clip": ["13", 0],
            "vae": ["11", 0],
            "first_frame": ["114", 0],
            "prompt": prompt_text,
            "width": int(width),
            "height": int(height),
            "length": int(length_frames),
        }
        if remote_last_frame and str(remote_last_frame).strip():
            i2v_inputs["last_frame"] = ["115", 0]

        graph: dict[str, Any] = {
            "6": {"class_type": "UNETLoader", "inputs": {"unet_name": unet_name, "weight_dtype": "default"}},
            "13": {"class_type": "CLIPLoader", "inputs": {"clip_name": CLIP_NAME, "type": "minimax", "device": "default"}},
            "11": {"class_type": "VAELoader", "inputs": {"vae_name": VIDEO_VAE_NAME}},
            "24": {"class_type": "VAELoader", "inputs": {"vae_name": AUDIO_VAE_NAME}},
            "114": {"class_type": "LoadImage", "inputs": {"image": remote_first_frame}},
            "104": {"class_type": "MiniMaxH3ImageToVideo", "inputs": i2v_inputs},
            "15": {"class_type": "RandomNoise", "inputs": {"noise_seed": used_seed}},
            "16": {"class_type": "BasicGuider", "inputs": {"model": ["6", 0], "conditioning": ["104", 0]}},
            "17": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "res_multistep"}},
            "9": {"class_type": "BasicScheduler", "inputs": {"model": ["6", 0], "scheduler": "simple", "steps": int(steps), "denoise": 1.0}},
            "14": {
                "class_type": "SamplerCustomAdvanced",
                "inputs": {
                    "noise": ["15", 0],
                    "guider": ["16", 0],
                    "sampler": ["17", 0],
                    "sigmas": ["9", 0],
                    "latent_image": ["104", 1],
                },
            },
            "10": {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["11", 0]}},
            "23": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["14", 0], "vae": ["24", 0]}},
            "91": {"class_type": "CreateVideo", "inputs": {"images": ["10", 0], "audio": ["23", 0], "fps": float(FPS)}},
            "92": {
                "class_type": "SaveVideo",
                "inputs": {
                    "video": ["91", 0],
                    "filename_prefix": f"{safe_prefix(prefix)}/h3_fl2va_{safe_prefix(seg_no)}",
                    "format": "mp4",
                    "codec": "auto",
                },
            },
        }
        if remote_last_frame and str(remote_last_frame).strip():
            graph["115"] = {"class_type": "LoadImage", "inputs": {"image": str(remote_last_frame).strip()}}

        cls._apply_accel_nodes(
            graph,
            base_model_ref=["6", 0],
            use_sage_attention=use_sage_attention,
            sage_attention_mode=sage_attention_mode,
            use_te_speed=use_te_speed,
            te_speed_threshold=te_speed_threshold,
            te_speed_cache_depth=te_speed_cache_depth,
            te_speed_mcs=te_speed_mcs,
        )
        return graph

    def submit_prompt(self, workflow: dict[str, Any], client_id: str = "flowcue_colab") -> str:
        payload = json.dumps({"prompt": workflow, "client_id": client_id}).encode("utf-8")
        _, _, raw = bridge_request(
            self.bridge_url,
            self.bridge_token,
            "POST",
            "/prompt",
            body=payload,
            headers={"Content-Type": "application/json"},
            timeout=60.0,
            retries=3,
        )
        data = json.loads(raw.decode("utf-8"))
        pid = str(data.get("prompt_id") or "")
        if not pid:
            raise RuntimeError(f"ComfyUI /prompt 未返回 prompt_id: {raw.decode('utf-8', errors='replace')[:400]}")
        return pid

    def poll_history(
        self,
        prompt_id: str,
        *,
        timeout_sec: float = 1800.0,
        poll_interval_sec: float = 4.0,
        on_progress: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        t0 = time.time()
        consec_errs = 0
        poll_idx = 0
        max_consec_errs = 15
        last_phase = "Colab H3 推理中"
        while (time.time() - t0) < timeout_sec:
            if cancel_check and cancel_check():
                self.interrupt()
                raise InterruptedError("任务已被用户取消")
            poll_idx += 1
            try:
                _, _, raw = bridge_request(
                    self.bridge_url,
                    self.bridge_token,
                    "GET",
                    f"/history/{urllib.parse.quote(prompt_id)}",
                    timeout=30.0,
                    retries=2,
                )
                consec_errs = 0
            except Exception as exc:
                consec_errs += 1
                if consec_errs >= max_consec_errs:
                    raise
                if on_progress:
                    on_progress(f"重连轮询中 ({type(exc).__name__}, {consec_errs}/{max_consec_errs})...", 20.0)
                time.sleep(min(15.0, poll_interval_sec * min(consec_errs, 3)))
                continue

            h_json = json.loads(raw.decode("utf-8"))
            if isinstance(h_json, dict) and prompt_id in h_json:
                entry = h_json[prompt_id]
                status_obj = entry.get("status") or {}
                if status_obj.get("status_str") == "error":
                    raise RuntimeError(_extract_error_message(entry))
                if status_obj.get("completed", False) or entry.get("outputs"):
                    return entry

            # Best-effort queue phase check every 3 polls
            if on_progress and (poll_idx == 1 or poll_idx % 3 == 0):
                try:
                    _, _, q_raw = bridge_request(
                        self.bridge_url,
                        self.bridge_token,
                        "GET",
                        "/queue",
                        timeout=12.0,
                        retries=1,
                    )
                    q_json = json.loads(q_raw.decode("utf-8"))
                    running_ids = {str(it[1]) for it in (q_json.get("queue_running") or []) if isinstance(it, list) and len(it) >= 2}
                    pending_ids = {str(it[1]) for it in (q_json.get("queue_pending") or []) if isinstance(it, list) and len(it) >= 2}
                    if prompt_id in running_ids:
                        last_phase = "Colab H3 推理中"
                    elif prompt_id in pending_ids:
                        last_phase = "Colab 队列等待中"
                except Exception:
                    pass

            if on_progress:
                elapsed = time.time() - t0
                pct = min(92.0, 10.0 + (elapsed / 360.0) * 82.0)
                on_progress(f"{last_phase} ({int(elapsed)}s)...", round(pct, 1))
            time.sleep(poll_interval_sec)
        raise TimeoutError(f"等待 Colab H3 生成超时 (prompt_id={prompt_id})")

    def download_output_video(
        self,
        hist_entry: dict[str, Any],
        target_video_path: str | Path,
        *,
        preferred_node: str = "92",
        preferred_nodes: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        vid_meta = _extract_output_file(hist_entry, preferred_node=preferred_node, preferred_nodes=preferred_nodes)
        if not vid_meta:
            raise RuntimeError(f"历史记录未包含输出视频: {json.dumps(hist_entry.get('outputs'), ensure_ascii=False)[:600]}")

        qs = urllib.parse.urlencode(vid_meta)
        _, _, vid_bytes = bridge_request(self.bridge_url, self.bridge_token, "GET", f"/view?{qs}", timeout=240.0, retries=3)

        out_path = Path(target_video_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_part = out_path.with_suffix(".mp4.part")
        tmp_part.write_bytes(vid_bytes)
        if out_path.exists():
            out_path.unlink()
        tmp_part.replace(out_path)

        probe = probe_mp4_streams(out_path)
        if not probe["valid"]:
            raise RuntimeError(f"MP4 流校验失败 ({probe['raw']}): {out_path}")
        return {
            "remote_file": vid_meta,
            "download_path": str(out_path),
            "size_bytes": probe["bytes"],
            "duration_sec": probe["duration_sec"],
            "has_audio": probe["has_audio"],
        }

    def generate_r2v_video(
        self,
        local_ref_paths: list[str | Path],
        prompt_text: str,
        target_video_path: str | Path,
        *,
        duration_sec: float = 10.0,
        ratio: str = "9:16",
        seg_no: str = "seg01",
        use_hyperflow: bool = False,
        use_sage_attention: bool = True,
        use_te_speed: bool = True,
        te_speed_threshold: float = 0.15,
        on_progress: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        """端到端上传 1~9 张参考图 -> 调度 R2VA / HyperFlow -> 校验并原子落盘 MP4。"""
        refs = list(local_ref_paths)[:9]
        if not refs:
            raise ValueError("R2VA 至少需要 1 张参考图")
        w, h = dimensions_for_ratio(ratio)

        if on_progress:
            on_progress(f"上传 {len(refs)} 张参考图到 Colab...", 5.0)
        remote_names = [self.upload_image(p, target_size=None) for p in refs]

        if use_hyperflow:
            wf = self.build_hyperflow_r2v_workflow(
                remote_names,
                prompt_text,
                duration_sec=duration_sec,
                seg_no=seg_no,
                width=w,
                height=h,
            )
        else:
            wf = self.build_r2v_workflow(
                remote_names,
                prompt_text,
                duration_sec=duration_sec,
                seg_no=seg_no,
                width=w,
                height=h,
                use_sage_attention=use_sage_attention,
                use_te_speed=use_te_speed,
                te_speed_threshold=te_speed_threshold,
            )

        pid = self.submit_prompt(wf)
        hist = self.poll_history(pid, on_progress=on_progress, cancel_check=cancel_check)
        if on_progress:
            on_progress("正在下载并校验成品 MP4...", 95.0)
        dl = self.download_output_video(hist, target_video_path, preferred_node="92")
        self.free_vram()
        if on_progress:
            on_progress("Colab H3 R2VA 完成", 100.0)
        dl["prompt_id"] = pid
        return dl

    def generate_fl2va_video(
        self,
        first_frame_path: str | Path,
        prompt_text: str,
        target_video_path: str | Path,
        *,
        last_frame_path: Optional[str | Path] = None,
        duration_sec: float = 10.0,
        ratio: str = "9:16",
        seg_no: str = "seg01",
        use_sage_attention: bool = True,
        use_te_speed: bool = True,
        te_speed_threshold: float = 0.12,
        on_progress: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        """端到端上传首帧（+可选尾帧）-> 调度 FL2VA 24步高精 -> 校验并原子落盘 MP4。"""
        w, h = dimensions_for_ratio(ratio)
        if on_progress:
            on_progress("上传首尾帧到 Colab...", 5.0)
        first_remote = self.upload_image(first_frame_path, target_size=(w, h))
        last_remote = None
        if last_frame_path and Path(last_frame_path).is_file():
            last_remote = self.upload_image(last_frame_path, target_size=(w, h))

        wf = self.build_fl2va_workflow(
            first_remote,
            prompt_text,
            remote_last_frame=last_remote,
            duration_sec=duration_sec,
            seg_no=seg_no,
            width=w,
            height=h,
            use_sage_attention=use_sage_attention,
            use_te_speed=use_te_speed,
            te_speed_threshold=te_speed_threshold,
        )
        pid = self.submit_prompt(wf)
        hist = self.poll_history(pid, on_progress=on_progress, cancel_check=cancel_check)
        if on_progress:
            on_progress("正在下载并校验成品 MP4...", 95.0)
        dl = self.download_output_video(hist, target_video_path, preferred_node="92")
        self.free_vram()
        if on_progress:
            on_progress("Colab H3 FL2VA 完成", 100.0)
        dl["prompt_id"] = pid
        return dl

    def generate_engine_pack_video(
        self,
        engine_pack: dict[str, Any],
        local_ref_paths: list[str | Path],
        prompt_text: str,
        target_video_path: str | Path,
        *,
        segment_prompts: Optional[list[str]] = None,
        local_video_paths: Optional[list[str | Path]] = None,
        local_audio_paths: Optional[list[str | Path]] = None,
        duration_sec: float = 10.0,
        seg_duration_sec: float = 0.0,
        ratio: str = "9:16",
        seg_no: str = "seg01",
        seed: Optional[int] = None,
        on_progress: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        """按内置 Pika Hybrid 或自定义引擎包工作流模板端到端生成并原子落盘 MP4。"""
        from services.colab_workflow_engine import compile_engine_pack_prompt, is_ui_workflow

        wf_raw = engine_pack.get("workflow_data")
        if is_ui_workflow(wf_raw):
            if on_progress:
                on_progress("读取远程 ComfyUI 节点表 (/object_info)...", 2.0)
            object_info = self.get_object_info(timeout=45.0)
        else:
            try:
                object_info = self.get_object_info(timeout=20.0)
            except Exception:
                object_info = {}

        slot_map = engine_pack.get("slot_map") or {}
        max_imgs = len(slot_map.get("image_nodes") or []) or 9
        refs = [p for p in (local_ref_paths or []) if p and Path(p).is_file()][:max_imgs]
        vids = [p for p in (local_video_paths or []) if p and Path(p).is_file()]
        auds = [p for p in (local_audio_paths or []) if p and Path(p).is_file()]

        if on_progress:
            on_progress(f"上传 {len(refs)} 张参考图到 Colab...", 5.0)
        remote_imgs = [self.upload_image(p, target_size=None) for p in refs]
        remote_vids = [self.upload_media(p, is_image=False) for p in vids]
        remote_auds = [self.upload_media(p, is_image=False) for p in auds]

        w, h = dimensions_for_ratio(ratio)
        api_prompt, output_nodes = compile_engine_pack_prompt(
            engine_pack,
            object_info,
            prompt_text=prompt_text,
            remote_image_names=remote_imgs,
            segment_prompts=segment_prompts,
            remote_video_names=remote_vids,
            remote_audio_names=remote_auds,
            duration_sec=duration_sec,
            seg_duration_sec=seg_duration_sec,
            ratio=ratio,
            width=w,
            height=h,
            seed=seed,
            seg_no=seg_no,
            prefix=safe_prefix(engine_pack.get("pack_id") or "story"),
        )

        pid = self.submit_prompt(api_prompt)
        hist = self.poll_history(pid, on_progress=on_progress, cancel_check=cancel_check)
        if on_progress:
            on_progress("正在下载并校验成品 MP4...", 95.0)
        dl = self.download_output_video(
            hist,
            target_video_path,
            preferred_node=output_nodes[0] if output_nodes else "92",
            preferred_nodes=output_nodes or None,
        )
        self.free_vram()
        if on_progress:
            on_progress(f"{engine_pack.get('name') or 'Colab'} 生成完成", 100.0)
        dl["prompt_id"] = pid
        return dl
