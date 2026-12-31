# -*- coding: utf-8 -*-
"""
Google Colab 多账号 GPU 算力池持久化模型 (.colab_pool.json)。

隐私与计费护栏：
1. 严禁存储任何 Google 账号密码、Cookie 或登录凭据。
2. `bridge_token` 仅保留在运行时内存中，落盘保存时强制剥离（不写入 .colab_pool.json）。
3. 支持两类算力节点：
   - `browser_profile`: 绑定「浏览器管理」中已登录好的 Colab Ultra / Pro+ / Pro / Free 分身，自动选 GPU、一键部署、自动停机断开运行时。
   - `manual_tunnel`: 用户在任意终端/浏览器手动跑完部署脚本后粘贴 trycloudflare 隧道 URL + Token 即插即用。
"""

from __future__ import annotations

import copy
import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

ACCOUNT_TIERS = ("Ultra", "Pro+", "Pro", "Free")
GPU_TYPES = ("G4", "A100", "H100", "L4", "T4")
DEPLOY_PROFILES = (
    "r2v_bf16",
    "r2v_hyperflow",
    "fl2va_hq",
    "all_in_one",
    "h3_pika_hybrid_int8",
)
NODE_STATES = ("offline", "booting", "deploying", "ready", "busy", "draining", "error")

BUILTIN_DEPLOY_LABELS = {
    "r2v_bf16": "H3 R2VA 多参考主机 (Pruned BF16 · 主力推荐)",
    "r2v_hyperflow": "HyperFlow R2VA 极速版 (INT8 Flash · 省显存/快出片)",
    "fl2va_hq": "H3 FL2VA 首尾帧高精版 (单图/首尾帧唱歌对口型)",
    "all_in_one": "全能混合部署 (R2VA BF16 + HyperFlow + FL2VA · 需 >=130GB 磁盘)",
    "h3_pika_hybrid_int8": "H3 Hybrid INT8 + Pika LoRA 二采版 (多参考/7段续写 · 推荐G4/A100)",
}

_BUILTIN_PACK_SUMMARIES = {
    "r2v_bf16": {"recommended_gpu": "A100", "supported_modes": ["R2VA_MULTI_REF"], "prompt_mode": "auto"},
    "r2v_hyperflow": {"recommended_gpu": "L4", "supported_modes": ["R2VA_MULTI_REF"], "prompt_mode": "hyperflow_natural"},
    "fl2va_hq": {"recommended_gpu": "A100", "supported_modes": ["FL2VA_FRAMES"], "prompt_mode": "auto"},
    "all_in_one": {"recommended_gpu": "A100", "supported_modes": ["R2VA_MULTI_REF", "FL2VA_FRAMES"], "prompt_mode": "auto"},
}

_SECRET_PACK_KEYS = {"bridge_token", "hf_token", "api_key", "token", "password", "secret"}

_SAFE_QUEUE_TASK_KEYS = (
    "task_id",
    "source_type",
    "workspace_id",
    "workspace_name",
    "project_name",
    "project_path",
    "segment_name",
    "segment_key",
    "colab_mode",
    "preferred_pack_id",
    "prompt",
    "segment_prompts",
    "local_image_path",
    "end_local_image_path",
    "reference_images",
    "reference_videos",
    "reference_audios",
    "duration",
    "seg_duration",
    "ratio",
    "seed",
    "target_video_path",
    "status",
    "attempts",
    "last_error",
    "progress_msg",
    "assigned_node_name",
    "created_at",
)

DEFAULT_COLAB_SETTINGS = {
    "enable_te_speed": False,
    "te_speed_thresh": 0.15,
    "enable_sage_attention": False,
    "auto_shutdown_on_complete": False,
    "idle_shutdown_minutes": 15,
    "max_concurrent_nodes": 2,
    "default_colab_mode": "AUTO",
    "prompt_format_mode": "auto",
}


def redact_bridge_token(token: str) -> str:
    tok = str(token or "").strip()
    if len(tok) <= 6:
        return "***" if tok else ""
    return tok[:3] + "..." + tok[-3:]


def _resolve_pool_dir(workspace_or_cm) -> Path:
    if isinstance(workspace_or_cm, (str, Path)):
        return Path(workspace_or_cm)
    for attr in ("workspace_dir", "config_dir"):
        val = getattr(workspace_or_cm, attr, None)
        if val:
            return Path(val)
    cfg_path = getattr(workspace_or_cm, "config_path", None)
    if cfg_path:
        return Path(cfg_path).parent
    return Path.cwd()


def _default_node(raw: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    src = dict(raw or {})
    source_type = str(src.get("source_type") or "browser_profile").strip().lower()
    if source_type not in ("browser_profile", "manual_tunnel"):
        source_type = "browser_profile"

    tier = str(src.get("account_tier") or "Pro").strip()
    if tier not in ACCOUNT_TIERS:
        tier = "Pro"

    gpu = str(src.get("preferred_gpu") or "A100").strip()
    if gpu not in GPU_TYPES:
        gpu = "A100"

    raw_dprof = str(src.get("deploy_profile") or "r2v_bf16").strip()
    low_dprof = raw_dprof.lower()
    if low_dprof in DEPLOY_PROFILES:
        dprof = low_dprof
    elif low_dprof.startswith("custom_"):
        dprof = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in raw_dprof)
    else:
        dprof = "r2v_bf16"

    return {
        "node_id": str(src.get("node_id") or f"colab_{uuid.uuid4().hex[:8]}"),
        "name": str(src.get("name") or "Colab 算力节点").strip(),
        "source_type": source_type,
        "profile_id": str(src.get("profile_id") or "").strip(),
        "account_tier": tier,
        "preferred_gpu": gpu,
        "deploy_profile": dprof,
        "bridge_url": str(src.get("bridge_url") or "").strip().rstrip("/"),
        "enabled": bool(src.get("enabled", True)),
        "colab_notebook_url": str(src.get("colab_notebook_url") or "https://colab.research.google.com/#create=true").strip(),
        # Runtime-only fields (never persisted as secrets/live states)
        "bridge_token": str(src.get("bridge_token") or "").strip(),
        "state": str(src.get("state") or "offline").strip(),
        "client_id": str(src.get("client_id") or "").strip(),
        "gpu_name": str(src.get("gpu_name") or "").strip(),
        "vram_gb": float(src.get("vram_gb") or 0.0),
        "last_heartbeat": float(src.get("last_heartbeat") or 0.0),
        "tasks_completed": int(src.get("tasks_completed") or 0),
        "last_error": str(src.get("last_error") or "").strip(),
        "has_r2v_bf16": bool(src.get("has_r2v_bf16", False)),
        "has_hyperflow": bool(src.get("has_hyperflow", False)),
        "has_fl2va": bool(src.get("has_fl2va", False)),
        "has_pika_hybrid": bool(src.get("has_pika_hybrid", False)),
        "detected_pipeline": str(src.get("detected_pipeline") or "").strip(),
    }


class ColabPoolModel:
    """线程安全的 Colab 多节点算力池与配置模型。"""

    FILENAME = ".colab_pool.json"
    QUEUE_FILENAME = ".colab_task_queue.json"
    PACKS_DIRNAME = ".colab_engine_packs"

    def __init__(self, workspace_or_cm):
        self.base_dir = _resolve_pool_dir(workspace_or_cm)
        self.file_path = self.base_dir / self.FILENAME
        self.queue_file_path = self.base_dir / self.QUEUE_FILENAME
        self.packs_dir = self.base_dir / self.PACKS_DIRNAME
        self._lock = threading.RLock()
        self.settings: dict[str, Any] = dict(DEFAULT_COLAB_SETTINGS)
        self.runtime_hf_token: str = ""
        self.nodes: list[dict[str, Any]] = []
        self.load()

    def load(self) -> None:
        with self._lock:
            if not self.file_path.is_file():
                return
            try:
                data = json.loads(self.file_path.read_text(encoding="utf-8"))
            except Exception:
                return
            raw_settings = data.get("settings") or {}
            merged = dict(DEFAULT_COLAB_SETTINGS)
            for k in DEFAULT_COLAB_SETTINGS:
                if k in raw_settings:
                    merged[k] = raw_settings[k]
            self.settings = merged

            loaded_nodes: list[dict[str, Any]] = []
            for item in (data.get("nodes") or []):
                n = _default_node(item)
                n["bridge_token"] = ""
                n["state"] = "offline"
                n["client_id"] = ""
                loaded_nodes.append(n)
            self.nodes = loaded_nodes

    def save(self) -> None:
        with self._lock:
            self.base_dir.mkdir(parents=True, exist_ok=True)
            persisted_nodes = []
            for n in self.nodes:
                persisted_nodes.append({
                    "node_id": n["node_id"],
                    "name": n["name"],
                    "source_type": n["source_type"],
                    "profile_id": n["profile_id"],
                    "account_tier": n["account_tier"],
                    "preferred_gpu": n["preferred_gpu"],
                    "deploy_profile": n["deploy_profile"],
                    "bridge_url": n["bridge_url"],
                    "enabled": bool(n.get("enabled", True)),
                    "colab_notebook_url": n.get("colab_notebook_url", "https://colab.research.google.com/#create=true"),
                    "tasks_completed": int(n.get("tasks_completed") or 0),
                })
            payload = {
                "version": 1,
                "updated_at": time.time(),
                "settings": dict(self.settings),
                "nodes": persisted_nodes,
            }
            tmp_path = self.file_path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_path.replace(self.file_path)

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            s = dict(self.settings)
            s["hf_token"] = self.runtime_hf_token
            return s

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if "hf_token" in patch:
                self.runtime_hf_token = str(patch.get("hf_token") or "").strip()
            for k in DEFAULT_COLAB_SETTINGS:
                if k in patch:
                    self.settings[k] = patch[k]
            self.save()
            return self.get_settings()

    def list_nodes(self) -> list[dict[str, Any]]:
        with self._lock:
            return [copy.deepcopy(n) for n in self.nodes]

    def get_node(self, node_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            for n in self.nodes:
                if n["node_id"] == node_id:
                    return copy.deepcopy(n)
        return None

    def find_by_profile(self, profile_id: str) -> Optional[dict[str, Any]]:
        pid = str(profile_id or "").strip()
        if not pid:
            return None
        with self._lock:
            for n in self.nodes:
                if n.get("profile_id") == pid:
                    return copy.deepcopy(n)
        return None

    def upsert_node(self, node_data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            nid = str(node_data.get("node_id") or "").strip()
            existing_idx = next((i for i, n in enumerate(self.nodes) if n["node_id"] == nid), -1)
            if existing_idx >= 0:
                merged = dict(self.nodes[existing_idx])
                merged.update(node_data)
                clean = _default_node(merged)
                self.nodes[existing_idx] = clean
            else:
                clean = _default_node(node_data)
                self.nodes.append(clean)
            self.save()
            return copy.deepcopy(clean)

    def update_runtime(self, node_id: str, **fields) -> Optional[dict[str, Any]]:
        with self._lock:
            for n in self.nodes:
                if n["node_id"] == node_id:
                    for k, v in fields.items():
                        n[k] = v
                    return copy.deepcopy(n)
        return None

    def remove_node(self, node_id: str) -> bool:
        with self._lock:
            before = len(self.nodes)
            self.nodes = [n for n in self.nodes if n["node_id"] != node_id]
            if len(self.nodes) != before:
                self.save()
                return True
        return False

    def summary(self) -> dict[str, int]:
        with self._lock:
            total = len(self.nodes)
            ready = sum(1 for n in self.nodes if n["enabled"] and n["state"] == "ready")
            busy = sum(1 for n in self.nodes if n["enabled"] and n["state"] == "busy")
            booting = sum(1 for n in self.nodes if n["enabled"] and n["state"] in ("booting", "deploying"))
            return {"total": total, "ready": ready, "busy": busy, "booting": booting, "online": ready + busy}

    # ── 持久化任务队列 (.colab_task_queue.json) ───────────────────────────
    @staticmethod
    def _sanitize_queue_task(raw: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k in _SAFE_QUEUE_TASK_KEYS:
            if k in raw:
                val = raw[k]
                if isinstance(val, (str, int, float, bool)) or val is None:
                    out[k] = val
                elif isinstance(val, (list, dict)):
                    try:
                        out[k] = json.loads(json.dumps(val, ensure_ascii=False))
                    except Exception:
                        out[k] = list(val) if isinstance(val, list) else {}
                else:
                    out[k] = str(val)
        for sk in _SECRET_PACK_KEYS:
            out.pop(sk, None)
        return out

    def load_task_queue(self) -> list[dict[str, Any]]:
        with self._lock:
            if not self.queue_file_path.is_file():
                return []
            try:
                data = json.loads(self.queue_file_path.read_text(encoding="utf-8"))
            except Exception:
                return []
            raw_tasks = data.get("tasks") if isinstance(data, dict) else (data if isinstance(data, list) else [])
            if not isinstance(raw_tasks, list):
                return []
            return [self._sanitize_queue_task(t) for t in raw_tasks if isinstance(t, dict)]

    def save_task_queue(self, tasks: list[dict[str, Any]]) -> None:
        with self._lock:
            self.base_dir.mkdir(parents=True, exist_ok=True)
            safe_tasks = [self._sanitize_queue_task(t) for t in (tasks or []) if isinstance(t, dict)]
            payload = {
                "version": 1,
                "updated_at": time.time(),
                "tasks": safe_tasks,
            }
            tmp_path = self.queue_file_path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_path.replace(self.queue_file_path)

    # ── 内置与自定义引擎包管理 (.colab_engine_packs/*.json) ───────────────────
    @staticmethod
    def _sanitize_pack_id(pack_id: str) -> str:
        cleaned = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in str(pack_id or "").strip())
        return cleaned.strip("_")

    def _pack_file_path(self, pack_id: str) -> Path:
        return self.packs_dir / f"{self._sanitize_pack_id(pack_id)}.json"

    def _load_custom_pack_file(self, path: Path, *, include_workflow: bool = True) -> Optional[dict[str, Any]]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        for sk in _SECRET_PACK_KEYS:
            data.pop(sk, None)
        data["is_builtin"] = False
        if not include_workflow:
            data = dict(data)
            data.pop("workflow_data", None)
        return data

    def list_engine_packs(self, include_builtin: bool = True) -> list[dict[str, Any]]:
        with self._lock:
            packs: list[dict[str, Any]] = []
            if include_builtin:
                for pid in DEPLOY_PROFILES:
                    if pid == "h3_pika_hybrid_int8":
                        from services.colab_pika_workflow_data import get_pika_hybrid_engine_pack
                        packs.append(get_pika_hybrid_engine_pack(include_workflow=False))
                    else:
                        meta = _BUILTIN_PACK_SUMMARIES.get(pid, {})
                        packs.append({
                            "pack_id": pid,
                            "name": BUILTIN_DEPLOY_LABELS.get(pid, pid),
                            "is_builtin": True,
                            "recommended_gpu": meta.get("recommended_gpu", "A100"),
                            "supported_modes": list(meta.get("supported_modes", ["R2VA_MULTI_REF"])),
                            "prompt_mode": meta.get("prompt_mode", "auto"),
                            "workflow_format": "builtin",
                            "models": [],
                            "custom_nodes": [],
                            "slot_map": {},
                        })

            if self.packs_dir.is_dir():
                custom_items: list[dict[str, Any]] = []
                for fp in sorted(self.packs_dir.glob("*.json")):
                    loaded = self._load_custom_pack_file(fp, include_workflow=False)
                    if loaded and loaded.get("pack_id"):
                        custom_items.append(loaded)
                custom_items.sort(key=lambda x: float(x.get("updated_at") or 0.0), reverse=True)
                packs.extend(custom_items)
            return packs

    def get_engine_pack(self, pack_id: str, include_workflow: bool = True) -> Optional[dict[str, Any]]:
        pid = str(pack_id or "").strip()
        if not pid:
            return None
        with self._lock:
            if pid == "h3_pika_hybrid_int8":
                from services.colab_pika_workflow_data import get_pika_hybrid_engine_pack
                return get_pika_hybrid_engine_pack(include_workflow=include_workflow)
            if pid in DEPLOY_PROFILES:
                meta = _BUILTIN_PACK_SUMMARIES.get(pid, {})
                return {
                    "pack_id": pid,
                    "name": BUILTIN_DEPLOY_LABELS.get(pid, pid),
                    "is_builtin": True,
                    "recommended_gpu": meta.get("recommended_gpu", "A100"),
                    "supported_modes": list(meta.get("supported_modes", ["R2VA_MULTI_REF"])),
                    "prompt_mode": meta.get("prompt_mode", "auto"),
                    "workflow_format": "builtin",
                    "models": [],
                    "custom_nodes": [],
                    "slot_map": {},
                }
            fp = self._pack_file_path(pid)
            if fp.is_file():
                return self._load_custom_pack_file(fp, include_workflow=include_workflow)
        return None

    def save_custom_engine_pack(self, pack_data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            src = copy.deepcopy(dict(pack_data or {}))
            for sk in _SECRET_PACK_KEYS:
                src.pop(sk, None)
            raw_id = self._sanitize_pack_id(str(src.get("pack_id") or ""))
            if not raw_id or raw_id in DEPLOY_PROFILES or not raw_id.lower().startswith("custom_"):
                raw_id = f"custom_{uuid.uuid4().hex[:8]}"
            src["pack_id"] = raw_id
            src["is_builtin"] = False
            src["name"] = str(src.get("name") or "自定义工作流引擎包").strip()
            gpu = str(src.get("recommended_gpu") or "A100").strip().upper()
            src["recommended_gpu"] = gpu if gpu in GPU_TYPES else "A100"
            src["updated_at"] = time.time()
            src.setdefault("created_at", src["updated_at"])

            self.packs_dir.mkdir(parents=True, exist_ok=True)
            fp = self._pack_file_path(raw_id)
            tmp = fp.with_suffix(".tmp")
            tmp.write_text(json.dumps(src, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(fp)
            return copy.deepcopy(src)

    def delete_custom_engine_pack(self, pack_id: str) -> bool:
        pid = str(pack_id or "").strip()
        if not pid or pid in DEPLOY_PROFILES:
            return False
        with self._lock:
            fp = self._pack_file_path(pid)
            existed = False
            if fp.is_file():
                fp.unlink()
                existed = True
            changed_nodes = False
            for n in self.nodes:
                if n.get("deploy_profile") == pid:
                    n["deploy_profile"] = "r2v_bf16"
                    changed_nodes = True
            if changed_nodes:
                self.save()
            return existed

    def get_profile_label(self, pack_id: str) -> str:
        pid = str(pack_id or "r2v_bf16").strip()
        if pid in BUILTIN_DEPLOY_LABELS:
            return BUILTIN_DEPLOY_LABELS[pid]
        p = self.get_engine_pack(pid, include_workflow=False)
        if p and p.get("name"):
            return str(p["name"])
        return pid
