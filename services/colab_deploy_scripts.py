# -*- coding: utf-8 -*-
"""
Colab 一键部署格代码生成器（MiniMax-H3 R2VA / HyperFlow / FL2VA HQ + 8189 鉴权代理 + Cloudflared 隧道）。

安全与计费守则：
1. 严禁挂载 Google Drive（drive.mount），所有权重均直接拉取到 Colab 临时磁盘 /content/ComfyUI/models。
2. 强制生成或使用 32 位随机 X-Bridge-Token 鉴权头；默认只暴露 /__meta、/__stop 与代理路径。
3. 支持可选安装 TE-Speed-MiniMaxH3-OSS 与 ComfyUI-KJNodes + SageAttention 加速栈。
"""

from __future__ import annotations

import json
import secrets
from typing import Any, Optional, Tuple

SUPPORTED_DEPLOY_PROFILES = (
    "r2v_bf16",
    "r2v_hyperflow",
    "fl2va_hq",
    "all_in_one",
    "h3_pika_hybrid_int8",
)

DEPLOY_PROFILE_LABELS = {
    "r2v_bf16": "H3 R2VA 多参考主机 (Pruned BF16 · 主力推荐)",
    "r2v_hyperflow": "HyperFlow R2VA 极速版 (INT8 Flash · 省显存/快出片)",
    "fl2va_hq": "H3 FL2VA 首尾帧高精版 (单图/首尾帧唱歌对口型)",
    "all_in_one": "全能混合部署 (R2VA BF16 + HyperFlow + FL2VA · 需 >=130GB 磁盘)",
    "h3_pika_hybrid_int8": "H3 Hybrid INT8 + Pika LoRA 二采版 (多参考/7段续写 · 推荐G4/A100)",
}

_BLOCKED_EXTRA_PIPS = {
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
}


def normalize_deploy_profile(profile: str) -> str:
    raw = str(profile or "r2v_bf16").strip()
    p = raw.lower()
    if p in SUPPORTED_DEPLOY_PROFILES:
        return p
    if p.startswith("custom_"):
        return raw
    if "pika" in p or "hybrid" in p:
        return "h3_pika_hybrid_int8"
    if "hyperflow" in p:
        return "r2v_hyperflow"
    if "fl2va" in p or "hq" in p or "i2v" in p:
        return "fl2va_hq"
    if "all" in p or "both" in p:
        return "all_in_one"
    return "r2v_bf16"


_SHARED_BRIDGE_AND_TUNNEL_FOOTER = r'''
# 4. 启动 8189 X-Bridge-Token 反向代理与 cloudflared 隧道
subprocess.run(["pkill", "-f", "/content/cf_bridge.py"], stderr=subprocess.DEVNULL)
subprocess.run(["pkill", "-f", "/content/cloudflared"], stderr=subprocess.DEVNULL)
time.sleep(0.5)

bridge_script = r"""
import asyncio
import hmac
import os
import signal
from pathlib import Path
from aiohttp import web, ClientSession, ClientTimeout

TOKEN = os.environ["BRIDGE_TOKEN"]
TARGET = "http://127.0.0.1:8188"
MODEL_ROOT = Path("/content/ComfyUI/models")
CUSTOM_NODES_DIR = Path("/content/ComfyUI/custom_nodes")
PIPELINE_PROFILE = os.environ.get("EFFECTIVE_PROFILE", "r2v_bf16")
GPU_LABEL = os.environ.get("GPU_LABEL", "Colab GPU")


def authed(request):
    provided = request.headers.get("X-Bridge-Token") or ""
    return bool(TOKEN) and hmac.compare_digest(provided.encode("utf-8"), TOKEN.encode("utf-8"))


async def handle_meta(request):
    if not authed(request):
        return web.Response(status=403, text="Forbidden")
    models = {}
    for sub in ["diffusion_models", "text_encoders", "vae", "loras", "checkpoints"]:
        d = MODEL_ROOT / sub
        models[sub] = sorted(str(p.relative_to(d)) for p in d.rglob("*.safetensors")) if d.is_dir() else []
    cnodes = sorted(p.name for p in CUSTOM_NODES_DIR.iterdir() if p.is_dir() and not p.name.startswith(".")) if CUSTOM_NODES_DIR.is_dir() else []
    return web.json_response({"models": models, "custom_nodes": cnodes, "pipeline": PIPELINE_PROFILE, "gpu": GPU_LABEL})


async def handle_stop(request):
    if not authed(request):
        return web.Response(status=403, text="Forbidden")
    asyncio.get_event_loop().call_later(0.3, os.kill, os.getpid(), signal.SIGTERM)
    return web.json_response({"stopping": True})


async def handle_proxy(request):
    if not authed(request):
        return web.Response(status=403, text="Forbidden")
    url = TARGET + str(request.rel_url)
    skip_req = {"host", "content-length", "transfer-encoding", "x-bridge-token", "connection"}
    hdrs = {k: v for k, v in request.headers.items() if k.lower() not in skip_req}
    body = await request.read()
    async with request.app["client"].request(request.method, url, headers=hdrs, data=body) as resp:
        data = await resp.read()
        skip_resp = {"content-length", "transfer-encoding", "content-encoding", "connection"}
        rh = {k: v for k, v in resp.headers.items() if k.lower() not in skip_resp}
        return web.Response(status=resp.status, headers=rh, body=data)


async def on_startup(app):
    app["client"] = ClientSession(timeout=ClientTimeout(total=1200))


async def on_cleanup(app):
    await app["client"].close()


app = web.Application(client_max_size=128 * 1024 * 1024)
app.on_startup.append(on_startup)
app.on_cleanup.append(on_cleanup)
app.router.add_get("/__meta", handle_meta)
app.router.add_post("/__stop", handle_stop)
app.router.add_route("*", "/{tail:.*}", handle_proxy)
web.run_app(app, host="127.0.0.1", port=8189, print=None)
"""

Path("/content/cf_bridge.py").write_text(bridge_script, encoding="utf-8")
env = os.environ.copy()
env["BRIDGE_TOKEN"] = BRIDGE_TOKEN_VAL
env["EFFECTIVE_PROFILE"] = effective_profile
env["GPU_LABEL"] = gpu_label
bridge_log = open("/content/cf_bridge.log", "w", encoding="utf-8")
bridge_proc = subprocess.Popen(
    [sys.executable, "/content/cf_bridge.py"],
    env=env,
    stdout=bridge_log,
    stderr=subprocess.STDOUT,
    start_new_session=True,
)
for _ in range(30):
    if port_open(8189):
        break
    time.sleep(0.5)
if not port_open(8189):
    _fail_flowcue_deploy("cf_bridge failed to start:\n" + Path("/content/cf_bridge.log").read_text(encoding="utf-8"))

cf_bin = Path("/content/cloudflared")
if not cf_bin.is_file():
    run_cmd(["curl", "-sSL", "-o", str(cf_bin), "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"])
    cf_bin.chmod(0o755)

cf_log_path = Path("/content/cf.log")
cf_log_f = cf_log_path.open("w", encoding="utf-8")
tunnel_proc = subprocess.Popen(
    [str(cf_bin), "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", "http://127.0.0.1:8189"],
    stdout=cf_log_f,
    stderr=subprocess.STDOUT,
    start_new_session=True,
)

bridge_url = None
url_first_idx = None
for wait_i in range(60):
    txt = cf_log_path.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", txt)
    if m and not bridge_url:
        bridge_url = m.group(0)
        url_first_idx = wait_i
    if tunnel_proc.poll() is not None:
        _fail_flowcue_deploy(f"cloudflared exited early ({tunnel_proc.returncode}):\n{txt}")
    if bridge_url and ("Registered tunnel connection" in txt or (url_first_idx is not None and wait_i - url_first_idx >= 25)):
        break
    time.sleep(0.5)

if not bridge_url:
    _fail_flowcue_deploy("cloudflared tunnel URL not ready:\n" + cf_log_path.read_text(encoding="utf-8", errors="replace"))

print("BRIDGE_URL=" + bridge_url)
print("BRIDGE_TOKEN=" + BRIDGE_TOKEN_VAL)
print(f"FLOWCUE_COLAB_READY|BRIDGE_URL={bridge_url}|BRIDGE_TOKEN={BRIDGE_TOKEN_VAL}|PROFILE={effective_profile}|GPU={gpu_label}")
_notify_flowcue_parent({
    "type": "flowcue_colab_ready",
    "bridge_url": bridge_url,
    "bridge_token": BRIDGE_TOKEN_VAL,
    "profile": effective_profile,
    "gpu": gpu_label,
})
'''


def _generate_recipe_pack_deploy_cell(
    pack: dict[str, Any],
    *,
    token: str,
    hf_tok_clean: str,
    install_sage_attention: bool,
) -> str:
    pack_id = str(pack.get("pack_id") or "custom_pack")
    pack_name = str(pack.get("name") or pack_id)

    raw_repos = [
        (str(r.get("folder") or "").strip(), str(r.get("repo_url") or "").strip())
        for r in (pack.get("custom_nodes") or [])
        if isinstance(r, dict) and str(r.get("repo_url") or "").strip()
    ]
    if install_sage_attention and not any(f.lower() == "comfyui-kjnodes" for f, _ in raw_repos):
        raw_repos.append(("ComfyUI-KJNodes", "https://github.com/kijai/ComfyUI-KJNodes.git"))

    dedup_repos: list[tuple[str, str]] = []
    seen_folders: set[str] = set()
    for folder, url in raw_repos:
        fclean = folder or url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
        if fclean.lower() not in seen_folders:
            seen_folders.add(fclean.lower())
            dedup_repos.append((fclean, url))

    raw_models = [
        (
            str(m.get("subdir") or "diffusion_models").strip(),
            str(m.get("filename") or "").strip(),
            str(m.get("repo_id") or "").strip(),
            str(m.get("expected_path") or m.get("filename") or "").strip(),
        )
        for m in (pack.get("models") or [])
        if isinstance(m, dict) and str(m.get("filename") or "").strip()
    ]

    raw_pips: list[str] = []
    for p in (pack.get("pip_packages") or []):
        ps = str(p or "").strip()
        if ps and ps.lower() not in _BLOCKED_EXTRA_PIPS and ps not in raw_pips:
            raw_pips.append(ps)

    probe_nodes = [str(x).strip() for x in (pack.get("probe_nodes") or []) if str(x).strip()]
    install_text_compat = bool(pack.get("install_text_compat", False))

    header = f'''# @title FlowCue Colab 动态引擎包部署 ({pack_name} · {pack_id})
# 安全约定：严禁挂载 Google 云端硬盘；所有权重软链缓存至 /content/ComfyUI/models；关闭运行时后自动销毁。
import importlib.util
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
HF_TOKEN_VAL = {hf_tok_clean!r}
if HF_TOKEN_VAL:
    os.environ["HF_TOKEN"] = HF_TOKEN_VAL

BRIDGE_TOKEN_VAL = {token!r} or secrets.token_hex(16)
effective_profile = {pack_id!r}
ENABLE_SAGE_ATTN = {bool(install_sage_attention)!r}
INSTALL_TEXT_COMPAT = {install_text_compat!r}
CUSTOM_REPOS = {dedup_repos!r}
MODEL_SPECS = {raw_models!r}
EXTRA_PIPS = {raw_pips!r}
PROBE_NODES = {probe_nodes!r}

COMFY_ROOT = Path("/content/ComfyUI")
MODEL_ROOT = COMFY_ROOT / "models"
CUSTOM_NODES_ROOT = COMFY_ROOT / "custom_nodes"
OUTPUT_ROOT = Path("/content/ComfyUI_Outputs")
OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _notify_flowcue_parent(payload: dict) -> None:
    try:
        from IPython.display import Javascript, display
        js_payload = json.dumps(payload, ensure_ascii=False).replace("<", "\\\\u003c")
        js_code = (
            "(function(){{try{{var p=" + js_payload + ";"
            "var targets=[];if(window.parent&&window.parent!==window)targets.push(window.parent);"
            "if(window.top&&window.top!==window&&window.top!==window.parent)targets.push(window.top);"
            "targets.forEach(function(t){{try{{t.postMessage(p,'https://colab.research.google.com');}}catch(e){{}}}});"
            "}}catch(e){{}}}})();"
        )
        display(Javascript(js_code))
    except Exception:
        pass


def _fail_flowcue_deploy(message: str) -> None:
    clean = str(message or "Unknown deploy error").strip()
    print("FLOWCUE_COLAB_ERROR|" + clean.replace("\\n", " ")[:600])
    _notify_flowcue_parent({{
        "type": "flowcue_colab_error",
        "bridge_token": BRIDGE_TOKEN_VAL,
        "error": clean[:1200],
    }})
    raise RuntimeError(clean)


def run_cmd(cmd: list[str], cwd: str | None = None, check: bool = True) -> None:
    try:
        subprocess.run(cmd, cwd=cwd, check=check)
    except subprocess.CalledProcessError as exc:
        _fail_flowcue_deploy(f"命令执行失败 (exit={{exc.returncode}}): {{' '.join(map(str, cmd))}}")


gpu_label = "UNKNOWN_GPU"
try:
    gpu_label = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
        text=True,
    ).strip().replace("\\n", " / ")
    print("GPU_INFO=", gpu_label)
except Exception as exc:
    print("GPU_INFO_WARN=", repr(exc))

disk_free_gb = shutil.disk_usage("/content").free / (1024 ** 3)
print(f"EFFECTIVE_PROFILE={{effective_profile}} | DISK_FREE={{disk_free_gb:.1f}} GB")

# 1. 拉取最新 Comfy-Org/ComfyUI（支持最新 MiniMax H3 / BlockSparseAttention / sol_vae）
if not (COMFY_ROOT / "main.py").is_file():
    print("Cloning Comfy-Org/ComfyUI...")
    run_cmd(["git", "clone", "--depth", "1", "https://github.com/Comfy-Org/ComfyUI.git", str(COMFY_ROOT)])
    run_cmd([sys.executable, "-m", "pip", "install", "-q", "-r", str(COMFY_ROOT / "requirements.txt")])
else:
    h3_nodes_py = COMFY_ROOT / "comfy_extras" / "nodes_minimax_h3.py"
    if not h3_nodes_py.is_file():
        print("Updating ComfyUI...")
        run_cmd(["git", "pull", "--ff-only"], cwd=str(COMFY_ROOT), check=False)
        run_cmd([sys.executable, "-m", "pip", "install", "-q", "-r", str(COMFY_ROOT / "requirements.txt")], check=False)

base_pkgs = ["hf_transfer", "huggingface_hub", "aiohttp"] + list(EXTRA_PIPS)
missing_pkgs = [mod for mod in base_pkgs if importlib.util.find_spec(mod.split("[")[0].replace("-", "_")) is None]
if missing_pkgs:
    run_cmd([sys.executable, "-m", "pip", "install", "-q", *missing_pkgs])

# 2. 安装工作流自定义节点仓库 + 可选内置 Text 节点兼容层
CUSTOM_NODES_ROOT.mkdir(parents=True, exist_ok=True)
for folder_name, repo_url in CUSTOM_REPOS:
    node_dir = CUSTOM_NODES_ROOT / folder_name
    try:
        if not node_dir.is_dir():
            print(f"Cloning custom_node {{folder_name}}...")
            run_cmd(["git", "clone", "--depth", "1", repo_url, str(node_dir)])
        else:
            run_cmd(["git", "pull", "--ff-only"], cwd=str(node_dir), check=False)
        req_txt = node_dir / "requirements.txt"
        if req_txt.is_file():
            run_cmd([sys.executable, "-m", "pip", "install", "-q", "-r", str(req_txt)], check=False)
    except Exception as exc:
        print(f"CUSTOM_NODE_WARN={{folder_name}}:{{exc}}")

if INSTALL_TEXT_COMPAT:
    compat_dir = CUSTOM_NODES_ROOT / "comfyui_text_compat"
    compat_dir.mkdir(parents=True, exist_ok=True)
    compat_py = (
        "class SimpleTextNode:\\n"
        "    @classmethod\\n"
        "    def INPUT_TYPES(cls):\\n"
        "        return {{'required': {{'text': ('STRING', {{'multiline': True, 'default': ''}})}}}}\\n"
        "    RETURN_TYPES = ('STRING',)\\n"
        "    RETURN_NAMES = ('string',)\\n"
        "    FUNCTION = 'run'\\n"
        "    CATEGORY = 'utils'\\n"
        "    def run(self, text):\\n"
        "        return (text,)\\n\\n"
        "NODE_CLASS_MAPPINGS = {{'Text': SimpleTextNode}}\\n"
        "NODE_DISPLAY_NAME_MAPPINGS = {{'Text': 'Text'}}\\n"
    )
    (compat_dir / "__init__.py").write_text(compat_py, encoding="utf-8")
    print("TEXT_COMPAT_NODE=OK")

if ENABLE_SAGE_ATTN and importlib.util.find_spec("sageattention") is None:
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "sageattention"], check=False)

# 3. 通过 HfApi 自动定位路径 + os.symlink 省盘下载模型权重
from huggingface_hub import HfApi, hf_hub_download

api = HfApi(token=(HF_TOKEN_VAL or None))
for subdir, target_name, repo_id, expected_path in MODEL_SPECS:
    dest_dir = MODEL_ROOT / subdir
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / target_name
    if (dest_path.exists() or dest_path.is_symlink()) and dest_path.is_file() and dest_path.stat().st_size > 10 * 1024 * 1024:
        print(f"MODEL_OK={{subdir}}/{{target_name}} ({{dest_path.stat().st_size / (1024**3):.2f}} GB)")
        continue
    if not repo_id:
        print(f"MODEL_SKIP_NO_REPO={{subdir}}/{{target_name}} (未配置 repo_id，若本地已有权重可忽略)")
        continue
    print(f"Downloading {{subdir}}/{{target_name}} <-- {{repo_id}} ...")
    remote_path = expected_path or target_name
    try:
        repo_files = api.list_repo_files(repo_id=repo_id)
        if remote_path not in repo_files:
            matches = [f for f in repo_files if f.endswith(target_name)]
            if not matches:
                _fail_flowcue_deploy(f"在仓库 {{repo_id}} 中未找到 {{target_name}}")
            remote_path = matches[0]
            print(f"MODEL_AUTOLOCATED={{remote_path}}")
    except Exception as list_exc:
        print(f"REPO_LIST_WARN={{repo_id}}:{{list_exc}}")
    cached_file = hf_hub_download(repo_id=repo_id, filename=remote_path, token=(HF_TOKEN_VAL or None))
    if dest_path.exists() or dest_path.is_symlink():
        dest_path.unlink()
    os.symlink(cached_file, dest_path)
    print(f"MODEL_SAVED={{subdir}}/{{target_name}}")

# 3b. 启动或复用 ComfyUI (127.0.0.1:8188)
def probe_comfy_ready(timeout_sec: float = 12.0) -> bool:
    if not port_open(8188):
        return False
    try:
        with urllib.request.urlopen("http://127.0.0.1:8188/system_stats", timeout=timeout_sec) as r:
            if r.status != 200:
                return False
        for req_node in PROBE_NODES[:2]:
            with urllib.request.urlopen(f"http://127.0.0.1:8188/object_info/{{req_node}}", timeout=timeout_sec) as r2:
                if r2.status != 200 or req_node.encode("utf-8") not in r2.read():
                    return False
        return True
    except Exception:
        return False


if not probe_comfy_ready(15.0):
    subprocess.run(["pkill", "-TERM", "-f", "main.py.*8188"], stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    log_f = open("/content/comfyui_embed.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "main.py", "--listen", "127.0.0.1", "--port", "8188", "--output-directory", str(OUTPUT_ROOT)],
        cwd=str(COMFY_ROOT),
        stdout=log_f,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    globals()["H3_SERVER"] = proc
    ready = False
    for _ in range(180):
        if proc.poll() is not None:
            break
        if probe_comfy_ready(10.0):
            ready = True
            break
        time.sleep(1.0)
    if not ready:
        tail = Path("/content/comfyui_embed.log").read_text(encoding="utf-8", errors="replace")[-3000:]
        _fail_flowcue_deploy(f"ComfyUI 8188 failed to start:\\n{{tail}}")
print("COMFY_8188=OK")
'''
    return header + _SHARED_BRIDGE_AND_TUNNEL_FOOTER


def generate_colab_deploy_cell(
    profile: str = "r2v_bf16",
    *,
    bridge_token: str | None = None,
    install_te_speed: bool = True,
    install_sage_attention: bool = True,
    hf_token: str = "",
    custom_pack: Optional[dict[str, Any]] = None,
) -> Tuple[str, str]:
    """Generate a self-contained Python cell script for Google Colab & return (cell_code, bridge_token)."""
    norm_profile = normalize_deploy_profile(profile)
    token = (bridge_token or "").strip() or secrets.token_hex(16)
    hf_tok_clean = (hf_token or "").strip()

    recipe = custom_pack
    if recipe is None and norm_profile == "h3_pika_hybrid_int8":
        from services.colab_pika_workflow_data import get_pika_hybrid_engine_pack
        recipe = get_pika_hybrid_engine_pack(include_workflow=False)

    if recipe is not None or norm_profile.startswith("custom_"):
        if recipe is None:
            raise ValueError(f"未找到自定义引擎包配方: {norm_profile}")
        code = _generate_recipe_pack_deploy_cell(
            recipe,
            token=token,
            hf_tok_clean=hf_tok_clean,
            install_sage_attention=install_sage_attention,
        )
        return code, token

    cell_code = f'''# @title FlowCue Colab MiniMax-H3 一键算力节点部署 ({norm_profile})
# 安全约定：严禁挂载 Google 云端硬盘；所有权重拉取至 Colab 本地 /content/ComfyUI/models；关闭运行时后自动销毁。
import importlib.util
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
HF_TOKEN_VAL = {hf_tok_clean!r}
if HF_TOKEN_VAL:
    os.environ["HF_TOKEN"] = HF_TOKEN_VAL

BRIDGE_TOKEN_VAL = {token!r} or secrets.token_hex(16)
REQUESTED_PROFILE = {norm_profile!r}
ENABLE_TE_SPEED = {bool(install_te_speed)!r}
ENABLE_SAGE_ATTN = {bool(install_sage_attention)!r}

COMFY_ROOT = Path("/content/ComfyUI")
MODEL_ROOT = COMFY_ROOT / "models"
CUSTOM_NODES_ROOT = COMFY_ROOT / "custom_nodes"
OUTPUT_ROOT = Path("/content/ComfyUI_Outputs")
OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)

COMFY_H3_REPO = "Comfy-Org/MiniMax-H3"
HYPERFLOW_INT8_REPO = "BennyDaBall/HyperFlow-H3-Flash-INT8-ComfyUI"

SHARED_MODELS = [
    (COMFY_H3_REPO, "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"),
    (COMFY_H3_REPO, "vae/minimax_h3_video_vae_fp16.safetensors", "vae/minimax_h3_video_vae_fp16.safetensors"),
    (COMFY_H3_REPO, "vae/minimax_h3_audio_vae_fp32.safetensors", "vae/minimax_h3_audio_vae_fp32.safetensors"),
]
R2V_BF16_ITEM = (
    COMFY_H3_REPO,
    "diffusion_models/minimax_h3_ref2va_pruned_bf16.safetensors",
    "diffusion_models/minimax_h3_ref2va_pruned_bf16.safetensors",
)
HYPERFLOW_R2V_ITEM = (
    HYPERFLOW_INT8_REPO,
    "minimax_h3_ref2va_hyperflow_flash_int8_convrot.safetensors",
    "diffusion_models/minimax_h3_ref2va_hyperflow_flash_int8_convrot.safetensors",
)
FL2VA_HQ_ITEM = (
    COMFY_H3_REPO,
    "diffusion_models/minimax_h3_fl2va_pruned_bf16.safetensors",
    "diffusion_models/minimax_h3_fl2va_pruned_bf16.safetensors",
)

PROFILE_MODELS = {{
    "r2v_bf16": SHARED_MODELS + [R2V_BF16_ITEM],
    "r2v_hyperflow": SHARED_MODELS + [HYPERFLOW_R2V_ITEM],
    "fl2va_hq": SHARED_MODELS + [FL2VA_HQ_ITEM],
    "all_in_one": SHARED_MODELS + [R2V_BF16_ITEM, HYPERFLOW_R2V_ITEM, FL2VA_HQ_ITEM],
}}


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _notify_flowcue_parent(payload: dict) -> None:
    try:
        from IPython.display import Javascript, display
        js_payload = json.dumps(payload, ensure_ascii=False).replace("<", "\\\\u003c")
        js_code = (
            "(function(){{try{{var p=" + js_payload + ";"
            "var targets=[];if(window.parent&&window.parent!==window)targets.push(window.parent);"
            "if(window.top&&window.top!==window&&window.top!==window.parent)targets.push(window.top);"
            "targets.forEach(function(t){{try{{t.postMessage(p,'https://colab.research.google.com');}}catch(e){{}}}});"
            "}}catch(e){{}}}})();"
        )
        display(Javascript(js_code))
    except Exception:
        pass


def _fail_flowcue_deploy(message: str) -> None:
    clean = str(message or "Unknown deploy error").strip()
    print("FLOWCUE_COLAB_ERROR|" + clean.replace("\\n", " ")[:600])
    _notify_flowcue_parent({{
        "type": "flowcue_colab_error",
        "bridge_token": BRIDGE_TOKEN_VAL,
        "error": clean[:1200],
    }})
    raise RuntimeError(clean)


def run_cmd(cmd: list[str], cwd: str | None = None, check: bool = True) -> None:
    try:
        subprocess.run(cmd, cwd=cwd, check=check)
    except subprocess.CalledProcessError as exc:
        _fail_flowcue_deploy(f"命令执行失败 (exit={{exc.returncode}}): {{' '.join(map(str, cmd))}}")


# 0. 检查 GPU 与磁盘容量（若 all_in_one 空间不足则优雅降级 r2v_bf16 或 r2v_hyperflow）
gpu_label = "UNKNOWN_GPU"
try:
    gpu_label = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
        text=True,
    ).strip().replace("\\n", " / ")
    print("GPU_INFO=", gpu_label)
except Exception as exc:
    print("GPU_INFO_WARN=", repr(exc))


def _cached_gb(items: list[tuple[str, str, str]]) -> float:
    return sum(
        (MODEL_ROOT / local_rel).stat().st_size
        for _, _, local_rel in items
        if (MODEL_ROOT / local_rel).is_file()
    ) / (1024 ** 3)


disk_free_gb = shutil.disk_usage("/content").free / (1024 ** 3)
effective_profile = REQUESTED_PROFILE
if effective_profile == "all_in_one" and disk_free_gb < max(8.0, 120.0 - _cached_gb(PROFILE_MODELS["all_in_one"])):
    print(f"DISK_WARN=可用空间 {{disk_free_gb:.1f}} GB 不足以缓存全套权重，自动切换 r2v_bf16")
    effective_profile = "r2v_bf16"
if effective_profile in ("r2v_bf16", "fl2va_hq") and disk_free_gb < max(6.0, 62.0 - _cached_gb(PROFILE_MODELS[effective_profile])):
    print(f"DISK_WARN=可用空间 {{disk_free_gb:.1f}} GB 偏紧张，尝试自动降级 r2v_hyperflow")
    effective_profile = "r2v_hyperflow"

model_items = PROFILE_MODELS[effective_profile]
print(f"EFFECTIVE_PROFILE={{effective_profile}} | DISK_FREE={{disk_free_gb:.1f}} GB")

# 1. 拉取/更新最新 ComfyUI（含 MiniMaxH3ReferenceToVideo 与 MiniMaxH3ImageToVideo）
if not (COMFY_ROOT / "main.py").is_file():
    print("Cloning Comfy-Org/ComfyUI...")
    run_cmd(["git", "clone", "--depth", "1", "https://github.com/Comfy-Org/ComfyUI.git", str(COMFY_ROOT)])
    run_cmd([sys.executable, "-m", "pip", "install", "-q", "-r", str(COMFY_ROOT / "requirements.txt")])
else:
    h3_nodes_py = COMFY_ROOT / "comfy_extras" / "nodes_minimax_h3.py"
    needs_update = (
        not h3_nodes_py.is_file()
        or "MiniMaxH3ReferenceToVideo" not in h3_nodes_py.read_text(encoding="utf-8", errors="replace")
    )
    if needs_update:
        print("Updating ComfyUI for MiniMaxH3 nodes...")
        run_cmd(["git", "pull", "--ff-only"], cwd=str(COMFY_ROOT), check=False)
        run_cmd([sys.executable, "-m", "pip", "install", "-q", "-r", str(COMFY_ROOT / "requirements.txt")], check=False)

missing_pkgs = [mod for mod in ("hf_transfer", "huggingface_hub", "aiohttp") if importlib.util.find_spec(mod) is None]
if missing_pkgs:
    run_cmd([sys.executable, "-m", "pip", "install", "-q", *missing_pkgs])

# 1b. 按需安装 HyperFlow / TE-Speed / KJNodes(SageAttention) 自定义节点
CUSTOM_NODES_ROOT.mkdir(parents=True, exist_ok=True)
custom_repos: list[tuple[str, str]] = []
if effective_profile in ("r2v_hyperflow", "all_in_one"):
    custom_repos.extend([
        ("ComfyUI-HyperFlow-Flash", "https://github.com/Video-Rebirth/ComfyUI-HyperFlow-Flash.git"),
        ("comfyui_hyperflow_int8_nodes", "https://github.com/BennyDaBall930/comfyui_hyperflow_int8_nodes.git"),
    ])
if ENABLE_SAGE_ATTN:
    custom_repos.append(("ComfyUI-KJNodes", "https://github.com/kijai/ComfyUI-KJNodes.git"))
if ENABLE_TE_SPEED:
    custom_repos.append(("TE-Speed-MiniMaxH3-OSS", "https://github.com/HELPMEEADICE/TE-Speed-MiniMaxH3-OSS.git"))

for folder_name, repo_url in custom_repos:
    node_dir = CUSTOM_NODES_ROOT / folder_name
    try:
        if not node_dir.is_dir():
            print(f"Cloning custom_node {{folder_name}}...")
            run_cmd(["git", "clone", "--depth", "1", repo_url, str(node_dir)])
        else:
            run_cmd(["git", "pull", "--ff-only"], cwd=str(node_dir), check=False)
        req_txt = node_dir / "requirements.txt"
        if req_txt.is_file():
            run_cmd([sys.executable, "-m", "pip", "install", "-q", "-r", str(req_txt)], check=False)
    except Exception as exc:
        print(f"CUSTOM_NODE_WARN={{folder_name}}:{{exc}}")

if ENABLE_TE_SPEED:
    try:
        patch_py = CUSTOM_NODES_ROOT / "TE-Speed-MiniMaxH3-OSS" / "patch_model.py"
        if patch_py.is_file():
            subprocess.run([sys.executable, str(patch_py), "--comfy-ui", str(COMFY_ROOT)], check=False)
    except Exception as te_exc:
        print(f"TE_SPEED_WARN={{te_exc}}")

if ENABLE_SAGE_ATTN and importlib.util.find_spec("sageattention") is None:
    try:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "sageattention"], check=False)
    except Exception as sa_exc:
        print(f"SAGE_ATTN_WARN={{sa_exc}}")

# 2. 通过 HF Cache + os.symlink 省盘下载权重文件（避免临时盘双份拷贝爆盘）
from huggingface_hub import hf_hub_download

for repo_id, hf_filename, local_rel in model_items:
    dest = MODEL_ROOT / local_rel
    if (dest.exists() or dest.is_symlink()) and dest.is_file() and dest.stat().st_size > 10 * 1024 * 1024:
        print(f"MODEL_OK={{local_rel}} ({{dest.stat().st_size / (1024**3):.2f}} GB)")
        continue
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {{hf_filename}} from {{repo_id}} -> {{local_rel}} ...")
    try:
        cached_file = hf_hub_download(repo_id=repo_id, filename=hf_filename, token=(HF_TOKEN_VAL or None))
        if dest.exists() or dest.is_symlink():
            dest.unlink()
        os.symlink(cached_file, dest)
    except Exception as dl_exc:
        _fail_flowcue_deploy(f"模型权重下载失败 ({{repo_id}}/{{hf_filename}}): {{dl_exc}}")
    print(f"MODEL_SAVED={{local_rel}}")

# 3. 启动或复用 ComfyUI (127.0.0.1:8188)
required_node = "MiniMaxH3ImageToVideo" if effective_profile == "fl2va_hq" else "MiniMaxH3ReferenceToVideo"


def probe_comfy_ready(timeout_sec: float = 12.0) -> bool:
    if not port_open(8188):
        return False
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:8188/object_info/{{required_node}}", timeout=timeout_sec) as r:
            return r.status == 200 and required_node.encode("utf-8") in r.read()
    except Exception:
        return False


if not probe_comfy_ready(15.0):
    subprocess.run(["pkill", "-TERM", "-f", "main.py.*8188"], stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    log_f = open("/content/comfyui_embed.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "main.py", "--listen", "127.0.0.1", "--port", "8188", "--output-directory", str(OUTPUT_ROOT)],
        cwd=str(COMFY_ROOT),
        stdout=log_f,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    globals()["H3_SERVER"] = proc
    ready = False
    for _ in range(180):
        if proc.poll() is not None:
            break
        if probe_comfy_ready(10.0):
            ready = True
            break
        time.sleep(1.0)
    if not ready:
        tail = Path("/content/comfyui_embed.log").read_text(encoding="utf-8", errors="replace")[-3000:]
        _fail_flowcue_deploy(f"ComfyUI 8188 failed to start:\\n{{tail}}")
print("COMFY_8188=OK")

# 4. 启动 8189 X-Bridge-Token 反向代理与 cloudflared 隧道
subprocess.run(["pkill", "-f", "/content/cf_bridge.py"], stderr=subprocess.DEVNULL)
subprocess.run(["pkill", "-f", "/content/cloudflared"], stderr=subprocess.DEVNULL)
time.sleep(0.5)

bridge_script = r"""
import asyncio
import hmac
import os
import signal
from pathlib import Path
from aiohttp import web, ClientSession, ClientTimeout

TOKEN = os.environ["BRIDGE_TOKEN"]
TARGET = "http://127.0.0.1:8188"
MODEL_ROOT = Path("/content/ComfyUI/models")
CUSTOM_NODES_DIR = Path("/content/ComfyUI/custom_nodes")
PIPELINE_PROFILE = os.environ.get("EFFECTIVE_PROFILE", "r2v_bf16")
GPU_LABEL = os.environ.get("GPU_LABEL", "Colab GPU")


def authed(request):
    provided = request.headers.get("X-Bridge-Token") or ""
    return bool(TOKEN) and hmac.compare_digest(provided.encode("utf-8"), TOKEN.encode("utf-8"))


async def handle_meta(request):
    if not authed(request):
        return web.Response(status=403, text="Forbidden")
    models = {{}}
    for sub in ["diffusion_models", "text_encoders", "vae", "loras", "checkpoints"]:
        d = MODEL_ROOT / sub
        models[sub] = sorted(str(p.relative_to(d)) for p in d.rglob("*.safetensors")) if d.is_dir() else []
    cnodes = sorted(p.name for p in CUSTOM_NODES_DIR.iterdir() if p.is_dir() and not p.name.startswith(".")) if CUSTOM_NODES_DIR.is_dir() else []
    return web.json_response({{"models": models, "custom_nodes": cnodes, "pipeline": PIPELINE_PROFILE, "gpu": GPU_LABEL}})


async def handle_stop(request):
    if not authed(request):
        return web.Response(status=403, text="Forbidden")
    asyncio.get_event_loop().call_later(0.3, os.kill, os.getpid(), signal.SIGTERM)
    return web.json_response({{"stopping": True}})


async def handle_proxy(request):
    if not authed(request):
        return web.Response(status=403, text="Forbidden")
    url = TARGET + str(request.rel_url)
    skip_req = {{"host", "content-length", "transfer-encoding", "x-bridge-token", "connection"}}
    hdrs = {{k: v for k, v in request.headers.items() if k.lower() not in skip_req}}
    body = await request.read()
    async with request.app["client"].request(request.method, url, headers=hdrs, data=body) as resp:
        data = await resp.read()
        skip_resp = {{"content-length", "transfer-encoding", "content-encoding", "connection"}}
        rh = {{k: v for k, v in resp.headers.items() if k.lower() not in skip_resp}}
        return web.Response(status=resp.status, headers=rh, body=data)


async def on_startup(app):
    app["client"] = ClientSession(timeout=ClientTimeout(total=1200))


async def on_cleanup(app):
    await app["client"].close()


app = web.Application(client_max_size=128 * 1024 * 1024)
app.on_startup.append(on_startup)
app.on_cleanup.append(on_cleanup)
app.router.add_get("/__meta", handle_meta)
app.router.add_post("/__stop", handle_stop)
app.router.add_route("*", "/{{tail:.*}}", handle_proxy)
web.run_app(app, host="127.0.0.1", port=8189, print=None)
"""

Path("/content/cf_bridge.py").write_text(bridge_script, encoding="utf-8")
env = os.environ.copy()
env["BRIDGE_TOKEN"] = BRIDGE_TOKEN_VAL
env["EFFECTIVE_PROFILE"] = effective_profile
env["GPU_LABEL"] = gpu_label
bridge_log = open("/content/cf_bridge.log", "w", encoding="utf-8")
bridge_proc = subprocess.Popen(
    [sys.executable, "/content/cf_bridge.py"],
    env=env,
    stdout=bridge_log,
    stderr=subprocess.STDOUT,
    start_new_session=True,
)
for _ in range(30):
    if port_open(8189):
        break
    time.sleep(0.5)
if not port_open(8189):
    _fail_flowcue_deploy("cf_bridge failed to start:\\n" + Path("/content/cf_bridge.log").read_text(encoding="utf-8"))

cf_bin = Path("/content/cloudflared")
if not cf_bin.is_file():
    run_cmd(["curl", "-sSL", "-o", str(cf_bin), "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"])
    cf_bin.chmod(0o755)

cf_log_path = Path("/content/cf.log")
cf_log_f = cf_log_path.open("w", encoding="utf-8")
tunnel_proc = subprocess.Popen(
    [str(cf_bin), "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", "http://127.0.0.1:8189"],
    stdout=cf_log_f,
    stderr=subprocess.STDOUT,
    start_new_session=True,
)

bridge_url = None
url_first_idx = None
for wait_i in range(60):
    txt = cf_log_path.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"https://[a-z0-9-]+\\.trycloudflare\\.com", txt)
    if m and not bridge_url:
        bridge_url = m.group(0)
        url_first_idx = wait_i
    if tunnel_proc.poll() is not None:
        _fail_flowcue_deploy(f"cloudflared exited early ({{tunnel_proc.returncode}}):\\n{{txt}}")
    if bridge_url and ("Registered tunnel connection" in txt or (url_first_idx is not None and wait_i - url_first_idx >= 25)):
        break
    time.sleep(0.5)

if not bridge_url:
    _fail_flowcue_deploy("cloudflared tunnel URL not ready:\\n" + cf_log_path.read_text(encoding="utf-8", errors="replace"))

print("BRIDGE_URL=" + bridge_url)
print("BRIDGE_TOKEN=" + BRIDGE_TOKEN_VAL)
print(f"FLOWCUE_COLAB_READY|BRIDGE_URL={{bridge_url}}|BRIDGE_TOKEN={{BRIDGE_TOKEN_VAL}}|PROFILE={{effective_profile}}|GPU={{gpu_label}}")
_notify_flowcue_parent({{
    "type": "flowcue_colab_ready",
    "bridge_url": bridge_url,
    "bridge_token": BRIDGE_TOKEN_VAL,
    "profile": effective_profile,
    "gpu": gpu_label,
}})
'''
    return cell_code, token
