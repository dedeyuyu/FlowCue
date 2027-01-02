# -*- coding: utf-8 -*-
"""
Persistent configuration for FlowCue <-> Antigravity CLI (agy) automation.
Stored under %APPDATA%\\Flow口播工具\\agy_automation_config.json so upgrades never wipe settings.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

from services.file_lock import InterProcessFileLock, lock_path_for


AGY_CONFIG_FILENAME = "agy_automation_config.json"
AGY_CONFIG_VERSION = 11
MIN_CONCURRENCY = 1
MAX_CONCURRENCY = 5
DEFAULT_CONCURRENCY = 1
MIN_STAGE_TIMEOUT_SEC = 0
MAX_STAGE_TIMEOUT_SEC = 14400
DEFAULT_STAGE_TIMEOUT_SEC = 0  # 0 = 不限时 (wait until turn completes, matching `agy --print-timeout 0s`)

VALID_EFFORTS: tuple[str, ...] = ("", "none", "low", "medium", "high", "xhigh", "max")
MODEL_TOKEN_MAIN = "@main"
MODEL_TOKEN_LIGHT = "@light"
DEFAULT_LIGHT_MODEL = "gemini-helium-medium"
_MODEL_EFFORT_SUFFIX_RE = re.compile(r"^(.*)-(none|low|medium|high|xhigh|max)$", re.IGNORECASE)


def is_banned_low_tier_model(model_id: str) -> bool:
    """Rejects weak Hydrogen-tier models and Helium-Low; minimum floor is Gemini Helium (Medium)."""
    low = str(model_id or "").strip().lower()
    if not low:
        return False
    if "hydrogen" in low:
        return True
    if low in ("gemini-helium-low", "gemini-4-helium-low"):
        return True
    return False


def sanitize_model_id(model_id: str, *, fallback: str = DEFAULT_LIGHT_MODEL) -> str:
    """Upgrades any banned low-tier model ID to `fallback` (default: gemini-helium-medium)."""
    mid = str(model_id or "").strip()
    if not mid:
        return ""
    if is_banned_low_tier_model(mid):
        return fallback
    return mid

# Canonical ordered AI stages (Steps 2 ~ 17)
STAGE_ORDER: tuple[str, ...] = (
    "analyze_and_assets",
    "rework_assets",
    "analyze_and_keyframes",
    "generate_keyframes",
    "rework_keyframes",
    "plan_story_videos",
    "muse_sheet_submit",
    "muse_fast_skeleton",
    "rework_story_videos",
    "muse_compliance_rework",
    "plan_story_bgm",
    "edit_and_merge_video",
    "distill_atlas_card",
    "project_select_presets",
    "project_fix_segment_text",
    "reels_design_title_card",
    "quick_review_ai_audit",
    "quick_review_ai_rework",
    "duet_person_prompts",
    "duet_plan_and_cards",
)

# Per-stage recommended routing tier:
#   heavy    -> 主力重模型 (@main) + high
#   balanced -> 主力重模型 (@main) + medium
#   light    -> 轻量省额模型 (@light，最低保底 gemini-helium-medium) + medium
STAGE_ROUTING_DEFAULTS: dict[str, dict[str, str]] = {
    "analyze_and_assets": {"tier": "heavy", "model": MODEL_TOKEN_MAIN, "effort": "high"},
    "analyze_and_keyframes": {"tier": "heavy", "model": MODEL_TOKEN_MAIN, "effort": "high"},
    "generate_keyframes": {"tier": "heavy", "model": MODEL_TOKEN_MAIN, "effort": "high"},
    "plan_story_videos": {"tier": "heavy", "model": MODEL_TOKEN_MAIN, "effort": "high"},
    "distill_atlas_card": {"tier": "heavy", "model": MODEL_TOKEN_MAIN, "effort": "high"},

    "rework_assets": {"tier": "balanced", "model": MODEL_TOKEN_MAIN, "effort": "medium"},
    "rework_keyframes": {"tier": "balanced", "model": MODEL_TOKEN_MAIN, "effort": "medium"},
    "rework_story_videos": {"tier": "balanced", "model": MODEL_TOKEN_MAIN, "effort": "medium"},
    "plan_story_bgm": {"tier": "balanced", "model": MODEL_TOKEN_MAIN, "effort": "medium"},
    "edit_and_merge_video": {"tier": "balanced", "model": MODEL_TOKEN_MAIN, "effort": "medium"},
    "quick_review_ai_audit": {"tier": "balanced", "model": MODEL_TOKEN_MAIN, "effort": "medium"},
    "duet_person_prompts": {"tier": "balanced", "model": MODEL_TOKEN_MAIN, "effort": "medium"},

    "muse_sheet_submit": {"tier": "light", "model": MODEL_TOKEN_LIGHT, "effort": "medium"},
    "muse_fast_skeleton": {"tier": "light", "model": MODEL_TOKEN_LIGHT, "effort": "medium"},
    "muse_compliance_rework": {"tier": "light", "model": MODEL_TOKEN_LIGHT, "effort": "medium"},
    "project_select_presets": {"tier": "light", "model": MODEL_TOKEN_LIGHT, "effort": "medium"},
    "project_fix_segment_text": {"tier": "light", "model": MODEL_TOKEN_LIGHT, "effort": "medium"},
    "reels_design_title_card": {"tier": "light", "model": MODEL_TOKEN_LIGHT, "effort": "medium"},
    "quick_review_ai_rework": {"tier": "light", "model": MODEL_TOKEN_LIGHT, "effort": "medium"},
    "duet_plan_and_cards": {"tier": "light", "model": MODEL_TOKEN_LIGHT, "effort": "medium"},
}

# Default per-stage skill bindings (folder names under Antigravity skills dir)
DEFAULT_STAGE_SKILLS: dict[str, list[str]] = {
    "analyze_and_assets": [
        "StoryFlow-全流程总控",
        "StoryFlow-1-参考拆解与爆款剧本",
        "StoryFlow-2-FlowCue资产与服色档案",
    ],
    "rework_assets": [
        "StoryFlow-2-FlowCue资产与服色档案",
    ],
    "analyze_and_keyframes": [
        "StoryFlow-3D-短片分析与直出关键帧",
    ],
    "generate_keyframes": [
        "StoryFlow-2-FlowCue资产与服色档案",
        "StoryFlow-3-导演运镜分镜与关键帧",
    ],
    "rework_keyframes": [
        "StoryFlow-3-导演运镜分镜与关键帧",
    ],
    "plan_story_videos": [
        "StoryFlow-4-双引擎视频编排",
    ],
    "muse_sheet_submit": [],
    "muse_fast_skeleton": [],
    "rework_story_videos": [
        "StoryFlow-5-审片诊断与内置生图快修",
        "StoryFlow-4-双引擎视频编排",
    ],
    "muse_compliance_rework": [
        "StoryFlow-4-双引擎视频编排",
        "StoryFlow-5-审片诊断与内置生图快修",
    ],
    "plan_story_bgm": [
        "StoryFlow-BGM-剧本配乐策划",
    ],
    "edit_and_merge_video": [
        "StoryFlow-6-后期剪辑与统一配乐",
    ],
    "distill_atlas_card": [
        "创作图鉴提炼大师",
    ],
    "project_select_presets": [],
    "project_fix_segment_text": [],
    "reels_design_title_card": [],
    "quick_review_ai_audit": [
        "口播视频视觉质检",
    ],
    "quick_review_ai_rework": [
        "口播视频返修改词",
    ],
    "duet_person_prompts": [
        "合拍-1-人物反应词与预设规划",
    ],
    "duet_plan_and_cards": [
        "合拍-2-智能配对排版与卡片设计",
    ],
}


def get_default_stage_skills(stage: str | None = None) -> dict[str, list[str]] | list[str]:
    """Returns a fresh copy of default stage skill bindings (all stages or one stage)."""
    if stage is None:
        return {k: list(v) for k, v in DEFAULT_STAGE_SKILLS.items()}
    return list(DEFAULT_STAGE_SKILLS.get(str(stage or "").strip(), []))


def get_default_stage_models() -> dict[str, str]:
    """Returns a fresh copy of default per-stage model routing tokens (@main / @light / model id)."""
    return {
        k: str((STAGE_ROUTING_DEFAULTS.get(k) or {}).get("model") or MODEL_TOKEN_MAIN)
        for k in STAGE_ORDER
    }


def get_default_stage_efforts() -> dict[str, str]:
    """Returns a fresh copy of default per-stage reasoning effort levels (--effort)."""
    return {
        k: str((STAGE_ROUTING_DEFAULTS.get(k) or {}).get("effort") or "")
        for k in STAGE_ORDER
    }


def reconcile_model_and_effort(model_id: str, effort: str) -> tuple[str, str]:
    """Reconciles (model_id, effort) so `agy` CLI never fails with `--model ... conflicts with --effort=...`.

    - Orchestrator models reject `--effort` entirely -> strip effort.
    - Suffixed model IDs (e.g. `gemini-helium-high`, `claude-opus-5-5-high`) encode effort directly in the
      model ID; remap the suffix to match `effort` (clamping unsupported tiers & enforcing the Helium-Medium floor)
      and return `effort=""` so no redundant/conflicting `--effort` flag is passed.
    - Base model IDs without a suffix (e.g. `gemini-helium`) keep `--effort` (enforcing Helium-Medium floor).
    """
    m = str(model_id or "").strip()
    e = str(effort or "").strip().lower()
    if e not in VALID_EFFORTS:
        e = ""
    if not m:
        return "", e

    m = sanitize_model_id(m, fallback=DEFAULT_LIGHT_MODEL)
    if "orchestrator" in m.lower():
        return m, ""

    match = _MODEL_EFFORT_SUFFIX_RE.match(m)
    if match:
        base = match.group(1)
        if not e:
            return m, ""
        base_low = base.lower()
        supports_xhigh = any(k in base_low for k in ("neon", "helium", "hydrogen"))
        if base_low in ("gemini-helium", "gemini-4-helium") and e in ("none", "low"):
            target_e = "medium"
        elif e == "none":
            target_e = "low"
        elif e == "max":
            target_e = "xhigh" if supports_xhigh else "high"
        elif e == "xhigh" and not supports_xhigh:
            target_e = "high"
        else:
            target_e = e
        resolved_m = sanitize_model_id(f"{base}-{target_e}", fallback=DEFAULT_LIGHT_MODEL)
        return resolved_m, ""

    if m.lower() in ("gemini-helium", "gemini-4-helium") and e in ("none", "low"):
        e = "medium"
    return m, e


def resolve_stage_model_and_effort(stage: str, config: dict | None = None) -> tuple[str, str]:
    """Resolves the effective (model_id, effort) passed to `agy` for a given stage.

    - When `stage_routing_enabled` is False, always falls back to `(cfg['model'], cfg['effort'])`.
    - `@main` (or empty) resolves to `cfg['model']`.
    - `@light` resolves to `cfg['light_model']` (falling back to `cfg['model']` if empty).
    - Empty stage effort falls back to `cfg['effort']`.
    - Always reconciles model suffix vs `--effort` via `reconcile_model_and_effort()`.
    """
    cfg = normalize_agy_config(config) if isinstance(config, dict) else default_agy_config()
    main_m = str(cfg.get("model") or "").strip()
    main_e = str(cfg.get("effort") or "").strip().lower()
    if main_e not in VALID_EFFORTS:
        main_e = ""
    if not bool(cfg.get("stage_routing_enabled", True)):
        return reconcile_model_and_effort(main_m, main_e)

    stage_key = str(stage or "").strip()
    light_m = str(cfg.get("light_model") or "").strip()
    stage_models = cfg.get("stage_models") or {}
    stage_efforts = cfg.get("stage_efforts") or {}

    raw_m = str(stage_models.get(stage_key, MODEL_TOKEN_MAIN) or "").strip()
    if not raw_m or raw_m == MODEL_TOKEN_MAIN:
        eff_m = main_m
    elif raw_m == MODEL_TOKEN_LIGHT:
        eff_m = light_m or main_m
    else:
        eff_m = raw_m
    eff_m = sanitize_model_id(eff_m, fallback=DEFAULT_LIGHT_MODEL)

    raw_e = str(stage_efforts.get(stage_key, "") or "").strip().lower()
    if raw_e not in VALID_EFFORTS:
        raw_e = ""
    eff_e = raw_e if raw_e else main_e
    return reconcile_model_and_effort(eff_m, eff_e)


def default_agy_config() -> dict:
    return {
        "version": AGY_CONFIG_VERSION,
        "agy_cli_path": "",
        "model": "",
        "effort": "",
        "light_model": DEFAULT_LIGHT_MODEL,
        "stage_routing_enabled": True,
        "stage_models": get_default_stage_models(),
        "stage_efforts": get_default_stage_efforts(),
        "max_concurrency": DEFAULT_CONCURRENCY,
        "stage_timeout_sec": DEFAULT_STAGE_TIMEOUT_SEC,
        "auto_approve_permissions": True,
        "ref_download_cookies_file": "",
        "ref_download_proxy": "",
        "skills_dir": "",
        "extra_skill_paths": [],
        "stage_skills": get_default_stage_skills(),
    }


def _dedup_str_list(items, *, path_mode: bool = False) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    if not isinstance(items, (list, tuple)):
        return out
    for raw in items:
        s = str(raw or "").strip()
        if not s:
            continue
        key = os.path.normcase(os.path.normpath(s)) if path_mode else s.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
    return out


def normalize_agy_config(raw: dict | None) -> dict:
    cfg = default_agy_config()
    if not isinstance(raw, dict):
        return cfg

    try:
        raw_ver = int(raw.get("version", AGY_CONFIG_VERSION) or 1)
    except Exception:
        raw_ver = 1

    cfg["agy_cli_path"] = str(raw.get("agy_cli_path") or "").strip()
    cfg["model"] = sanitize_model_id(str(raw.get("model") or "").strip(), fallback=DEFAULT_LIGHT_MODEL)

    raw_eff = str(raw.get("effort") or "").strip().lower()
    cfg["effort"] = raw_eff if raw_eff in VALID_EFFORTS else ""

    if "light_model" in raw and not ("version" in raw and raw_ver < 10 and not str(raw.get("light_model") or "").strip()):
        cfg["light_model"] = sanitize_model_id(str(raw.get("light_model") or "").strip(), fallback=DEFAULT_LIGHT_MODEL)
    else:
        cfg["light_model"] = DEFAULT_LIGHT_MODEL

    cfg["stage_routing_enabled"] = bool(raw.get("stage_routing_enabled", True))

    stage_models = get_default_stage_models()
    raw_stage_models = raw.get("stage_models")
    if isinstance(raw_stage_models, dict):
        for st_key, st_val in raw_stage_models.items():
            k = str(st_key or "").strip()
            if not k:
                continue
            v = str(st_val or "").strip()
            if v and v not in (MODEL_TOKEN_MAIN, MODEL_TOKEN_LIGHT) and is_banned_low_tier_model(v):
                v = MODEL_TOKEN_LIGHT
            stage_models[k] = v or MODEL_TOKEN_MAIN
    cfg["stage_models"] = stage_models

    stage_efforts = get_default_stage_efforts()
    raw_stage_efforts = raw.get("stage_efforts")
    if isinstance(raw_stage_efforts, dict):
        for st_key, st_val in raw_stage_efforts.items():
            k = str(st_key or "").strip()
            if not k:
                continue
            v = str(st_val or "").strip().lower()
            if "version" in raw and raw_ver < 11 and v == "low":
                tier = (STAGE_ROUTING_DEFAULTS.get(k) or {}).get("tier")
                if tier == "light":
                    v = "medium"
            stage_efforts[k] = v if v in VALID_EFFORTS else ""
    cfg["stage_efforts"] = stage_efforts

    try:
        conc = int(raw.get("max_concurrency", DEFAULT_CONCURRENCY))
    except Exception:
        conc = DEFAULT_CONCURRENCY
    cfg["max_concurrency"] = max(MIN_CONCURRENCY, min(MAX_CONCURRENCY, conc))

    try:
        raw_to = raw.get("stage_timeout_sec", DEFAULT_STAGE_TIMEOUT_SEC)
        timeout = int(DEFAULT_STAGE_TIMEOUT_SEC if raw_to is None else raw_to)
    except Exception:
        timeout = DEFAULT_STAGE_TIMEOUT_SEC

    # v1.8.0 旧配置默认持久化了 1200s (20m0s)，极易在重型读图/写关键帧阶段被 agy 强行 print_timeout 截断；
    # 升级到 version>=2 时自动将旧默认值 1200 迁移为 0（不限时），用户显式设置的其他值保持不变。
    if "version" in raw and raw_ver < 2 and timeout == 1200:
        timeout = 0

    if timeout <= 0:
        cfg["stage_timeout_sec"] = 0
    else:
        cfg["stage_timeout_sec"] = max(120, min(MAX_STAGE_TIMEOUT_SEC, timeout))

    cfg["auto_approve_permissions"] = bool(raw.get("auto_approve_permissions", True))
    cfg["ref_download_cookies_file"] = str(raw.get("ref_download_cookies_file") or "").strip()
    cfg["ref_download_proxy"] = str(raw.get("ref_download_proxy") or "").strip()

    # Skills configuration (v3+)
    cfg["skills_dir"] = str(raw.get("skills_dir") or "").strip()
    cfg["extra_skill_paths"] = _dedup_str_list(raw.get("extra_skill_paths") or [], path_mode=True)

    stage_skills = get_default_stage_skills()
    raw_stage_skills = raw.get("stage_skills")
    if isinstance(raw_stage_skills, dict):
        for st_key, st_vals in raw_stage_skills.items():
            k = str(st_key or "").strip()
            if not k:
                continue
            if isinstance(st_vals, (list, tuple)):
                # Explicitly preserve empty lists [] when the user cleared all skills for a stage;
                # only auto-populate built-in quick_review_ai_audit skill when migrating from config v<=3.
                vals = _dedup_str_list(st_vals, path_mode=False)
                if k == "quick_review_ai_audit" and not vals and ("version" in raw and raw_ver < 4):
                    vals = get_default_stage_skills("quick_review_ai_audit")
                elif k == "quick_review_ai_rework" and not vals and ("version" in raw and raw_ver < 5):
                    vals = get_default_stage_skills("quick_review_ai_rework")
                elif k in ("plan_story_bgm", "edit_and_merge_video") and not vals and ("version" in raw and raw_ver < 6):
                    vals = get_default_stage_skills(k)
                elif k == "distill_atlas_card" and not vals and ("version" in raw and raw_ver < 7):
                    vals = get_default_stage_skills(k)
                elif k == "muse_compliance_rework" and not vals and ("version" in raw and raw_ver < 8):
                    vals = get_default_stage_skills(k)
                elif k == "analyze_and_keyframes" and not vals and ("version" in raw and raw_ver < 9):
                    vals = get_default_stage_skills(k)
                stage_skills[k] = vals
    cfg["stage_skills"] = stage_skills
    return cfg


def get_default_skills_dir() -> Path:
    """Returns Antigravity's standard global skills directory (~/.gemini/config/skills)."""
    return Path.home() / ".gemini" / "config" / "skills"


def get_bundled_skills_dir() -> Path:
    """Returns FlowCue's built-in bundled skills directory (`<app_root>/skills`)."""
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        cand = base / "skills"
        if cand.is_dir():
            return cand
        return Path(sys.executable).resolve().parent / "skills"
    return Path(__file__).resolve().parent.parent / "skills"


def resolve_skills_dir(config: dict | None = None) -> Path:
    """Returns the active skills root directory (user-configured or default Antigravity skills dir)."""
    raw_dir = str((config or {}).get("skills_dir") or "").strip() if isinstance(config, dict) else ""
    if raw_dir:
        try:
            return Path(raw_dir).expanduser()
        except Exception:
            pass
    return get_default_skills_dir()


def _parse_skill_frontmatter(skill_md: Path) -> tuple[str, str]:
    """Lightweight parser for SKILL.md YAML frontmatter (`name` and `description`). Zero external deps."""
    name = ""
    desc = ""
    try:
        raw = skill_md.read_bytes()[:12288].decode("utf-8", errors="replace").lstrip("\ufeff")
    except Exception:
        return "", ""

    m = re.match(r"^---\s*\r?\n(.*?)\r?\n---(?:\s*\r?\n|$)", raw, flags=re.DOTALL)
    if m:
        lines = m.group(1).splitlines()
        cur_key = ""
        cur_buf: list[str] = []

        def _flush():
            nonlocal name, desc
            if not cur_key:
                return
            val = " ".join(s.strip() for s in cur_buf if s.strip()).strip()
            if len(val) >= 2 and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
                val = val[1:-1].strip()
            if cur_key == "name" and val:
                name = val
            elif cur_key == "description" and val:
                desc = val

        for line in lines:
            km = re.match(r"^([A-Za-z0-9_\-]+)\s*:\s*(.*)$", line)
            if km and not line[:1].isspace():
                _flush()
                cur_key = km.group(1).strip().lower()
                rest = km.group(2).strip()
                cur_buf = [] if rest in ("|", ">", "|-", ">-") else [rest]
            elif cur_key and (line.startswith(" ") or line.startswith("\t")):
                cur_buf.append(line.strip())
        _flush()

    if not name:
        for line in raw.splitlines()[:20]:
            hm = re.match(r"^#\s+(.+?)\s*$", line.strip())
            if hm:
                name = hm.group(1).strip()
                break
    return name, desc


def _resolve_skill_file_from_path(raw_path: str | Path) -> tuple[Path, Path, bool]:
    """Given a skill folder or .md file path, returns (skill_md_path, skill_dir, exists)."""
    p = Path(str(raw_path or "").strip()).expanduser()
    try:
        if p.is_dir():
            for cand_name in ("SKILL.md", "skill.md"):
                cand = p / cand_name
                if cand.is_file():
                    return cand.resolve(), p.resolve(), True
            return (p / "SKILL.md"), p, False
        if p.is_file():
            rp = p.resolve()
            return rp, rp.parent, True
    except OSError:
        pass
    if p.suffix.lower() == ".md":
        return p, p.parent, False
    return (p / "SKILL.md"), p, False


def canonicalize_external_skill_path(raw_path: str | Path) -> str:
    """Normalizes a user-picked external skill folder or .md path into a stable ID string."""
    s = str(raw_path or "").strip()
    if not s:
        return ""
    p = Path(s).expanduser()
    try:
        if p.exists():
            rp = p.resolve()
            # If user selected <folder>/SKILL.md directly, keep the folder if SKILL.md is its canonical entry
            if rp.is_file() and rp.name.lower() == "skill.md":
                return str(rp.parent)
            return str(rp)
    except OSError:
        pass
    return s


def _skill_sort_key(entry: dict) -> tuple:
    src_rank = 0 if entry.get("source") == "skills_dir" else 1
    fname = str(entry.get("folder_name") or entry.get("name") or "")
    low = fname.lower()
    if low.startswith("storyflow-"):
        if "总控" in fname:
            return (src_rank, 0, 0, low)
        m = re.match(r"^storyflow-(\d+)", low)
        if m:
            return (src_rank, 0, int(m.group(1)), low)
        return (src_rank, 0, 99, low)
    return (src_rank, 1, 0, low)


def discover_available_skills(config: dict | None = None) -> list[dict]:
    """Scans the active Antigravity skills directory and merges configured external skill paths."""
    cfg = normalize_agy_config(config) if isinstance(config, dict) else default_agy_config()
    skills_root = resolve_skills_dir(cfg)

    entries: list[dict] = []
    seen_md_norm: set[str] = set()
    seen_ids_low: set[str] = set()

    def _scan_dir(scan_root: Path, source_tag: str):
        try:
            if not scan_root.is_dir():
                return
            for child in sorted(scan_root.iterdir(), key=lambda x: x.name.lower()):
                try:
                    if not child.is_dir() or child.name.startswith("."):
                        continue
                    if child.name.lower() in seen_ids_low:
                        continue
                    md_file = None
                    for cand_name in ("SKILL.md", "skill.md"):
                        cand = child / cand_name
                        if cand.is_file():
                            md_file = cand
                            break
                    if md_file is None:
                        continue
                    md_resolved = md_file.resolve()
                    norm_md = os.path.normcase(str(md_resolved))
                    if norm_md in seen_md_norm:
                        continue
                    seen_md_norm.add(norm_md)
                    seen_ids_low.add(child.name.lower())
                    pname, pdesc = _parse_skill_frontmatter(md_resolved)
                    entries.append({
                        "id": child.name,
                        "name": pname or child.name,
                        "folder_name": child.name,
                        "description": pdesc,
                        "skill_md_path": str(md_resolved),
                        "skill_dir": str(child.resolve()),
                        "source": source_tag,
                        "exists": True,
                    })
                except OSError:
                    continue
        except OSError:
            pass

    # 1. Scan Antigravity skills_dir subdirectories containing SKILL.md (highest priority)
    _scan_dir(skills_root, "skills_dir")

    # 1b. When using default global skills_dir, also discover FlowCue built-in bundled skills
    #     (lower priority so user's custom edits under ~/.gemini/config/skills always win)
    if not str(cfg.get("skills_dir") or "").strip():
        _scan_dir(get_bundled_skills_dir(), "bundled")

    # 2. Merge user-added external skill paths
    for ext_raw in cfg.get("extra_skill_paths") or []:
        ext_id = canonicalize_external_skill_path(ext_raw)
        if not ext_id:
            continue
        md_path, sdir, exists = _resolve_skill_file_from_path(ext_id)
        norm_md = os.path.normcase(str(md_path))
        if norm_md in seen_md_norm:
            continue
        seen_md_norm.add(norm_md)
        pname, pdesc = _parse_skill_frontmatter(md_path) if exists else ("", "")
        fallback_name = md_path.parent.name if md_path.name.lower() == "skill.md" else md_path.stem
        entries.append({
            "id": ext_id,
            "name": pname or fallback_name or ext_id,
            "folder_name": fallback_name or ext_id,
            "description": pdesc,
            "skill_md_path": str(md_path),
            "skill_dir": str(sdir),
            "source": "external",
            "exists": exists,
        })

    entries.sort(key=_skill_sort_key)
    return entries


def resolve_stage_skill_entries(stage: str, config: dict | None = None) -> list[dict]:
    """Resolves the ordered list of skill entry dicts configured for a given AI stage."""
    cfg = normalize_agy_config(config) if isinstance(config, dict) else default_agy_config()
    stage_key = str(stage or "").strip()
    raw_ids = list((cfg.get("stage_skills") or {}).get(stage_key, []))
    if not raw_ids:
        return []

    skills_root = resolve_skills_dir(cfg)
    discovered = discover_available_skills(cfg)

    by_id: dict[str, dict] = {}
    by_path: dict[str, dict] = {}
    for item in discovered:
        by_id[str(item["id"]).lower()] = item
        by_path[os.path.normcase(str(item["skill_md_path"]))] = item
        by_path[os.path.normcase(str(item["skill_dir"]))] = item

    resolved: list[dict] = []
    seen_md: set[str] = set()
    for raw_sid in raw_ids:
        sid = str(raw_sid or "").strip()
        if not sid:
            continue

        matched = by_id.get(sid.lower())
        if matched is None:
            canon = canonicalize_external_skill_path(sid)
            matched = by_path.get(os.path.normcase(canon))

        if matched is not None:
            entry = dict(matched)
        else:
            is_path_like = os.path.isabs(sid) or ("/" in sid) or ("\\" in sid) or sid.lower().endswith(".md")
            if is_path_like:
                md_path, sdir, exists = _resolve_skill_file_from_path(sid)
                pname, pdesc = _parse_skill_frontmatter(md_path) if exists else ("", "")
                fb = md_path.parent.name if md_path.name.lower() == "skill.md" else md_path.stem
                entry = {
                    "id": sid,
                    "name": pname or fb or sid,
                    "folder_name": fb or sid,
                    "description": pdesc,
                    "skill_md_path": str(md_path),
                    "skill_dir": str(sdir),
                    "source": "external",
                    "exists": exists,
                }
            else:
                sdir = skills_root / sid
                md_path, sdir_res, exists = _resolve_skill_file_from_path(sdir)
                src_tag = "skills_dir"
                if not exists:
                    bdir = get_bundled_skills_dir() / sid
                    b_md, b_sdir, b_exists = _resolve_skill_file_from_path(bdir)
                    if b_exists:
                        md_path, sdir_res, exists = b_md, b_sdir, True
                        src_tag = "bundled"
                pname, pdesc = _parse_skill_frontmatter(md_path) if exists else ("", "")
                entry = {
                    "id": sid,
                    "name": pname or sid,
                    "folder_name": sid,
                    "description": pdesc,
                    "skill_md_path": str(md_path),
                    "skill_dir": str(sdir_res),
                    "source": src_tag,
                    "exists": exists,
                }

        norm_md = os.path.normcase(str(entry["skill_md_path"]))
        if norm_md in seen_md:
            continue
        seen_md.add(norm_md)
        resolved.append(entry)

    return resolved


def import_skill_into_skills_dir(
    source_path: str | Path,
    config: dict | None = None,
    *,
    target_name: str = "",
    overwrite: bool = False,
) -> tuple[bool, str, str]:
    """Safely copies an external skill folder (containing SKILL.md) or single .md file
    into the configured Antigravity skills directory so both Antigravity and FlowCue discover it.

    Returns:
        (ok, skill_id_folder_name, message)
    """
    src = Path(str(source_path or "").strip()).expanduser()
    if not src.exists():
        return False, "", f"源路径不存在：{src}"

    skills_root = resolve_skills_dir(config)
    try:
        skills_root.mkdir(parents=True, exist_ok=True)
        skills_root_res = skills_root.resolve()
    except Exception as exc:
        return False, "", f"无法创建技能根目录 {skills_root}：{exc}"

    is_dir = src.is_dir()
    if is_dir:
        has_md = (src / "SKILL.md").is_file() or (src / "skill.md").is_file()
        if not has_md:
            return False, "", f"所选文件夹中未找到 SKILL.md：{src}"
        raw_name = str(target_name or src.name).strip()
    else:
        if src.suffix.lower() != ".md":
            return False, "", f"仅支持包含 SKILL.md 的技能文件夹或 .md 技能文件：{src.name}"
        raw_name = str(target_name or (src.parent.name if src.name.lower() == "skill.md" else src.stem)).strip()

    safe_name = re.sub(r'[<>:"/\\|?*\r\n\t]+', "_", raw_name).strip(" .")
    if not safe_name or safe_name in (".", ".."):
        return False, "", "技能目录名称无效，请重命名后再导入。"

    dest_dir = (skills_root_res / safe_name).resolve()
    try:
        dest_dir.relative_to(skills_root_res)
    except ValueError:
        return False, "", "目标技能路径越界，已拦截。"

    # If source is already located at destination, simply reuse it in-place
    try:
        src_res = src.resolve()
        if (is_dir and os.path.normcase(str(src_res)) == os.path.normcase(str(dest_dir))) or (
            not is_dir and os.path.normcase(str(src_res.parent)) == os.path.normcase(str(dest_dir))
        ):
            return True, safe_name, f"该技能已在 Antigravity 技能库中：{safe_name}"
    except OSError:
        pass

    if dest_dir.exists():
        if not overwrite:
            return False, safe_name, f"技能目录「{safe_name}」已存在于技能库中。"
        try:
            shutil.rmtree(dest_dir)
        except Exception as exc:
            return False, "", f"覆盖旧技能目录失败：{exc}"

    try:
        if is_dir:
            shutil.copytree(
                src,
                dest_dir,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git", ".DS_Store"),
            )
            if not (dest_dir / "SKILL.md").is_file() and (dest_dir / "skill.md").is_file():
                shutil.copy2(dest_dir / "skill.md", dest_dir / "SKILL.md")
        else:
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest_dir / "SKILL.md")
    except Exception as exc:
        return False, "", f"导入技能文件失败：{exc}"

    return True, safe_name, f"已成功导入技能「{safe_name}」至 {dest_dir}"


def get_agy_config_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / AGY_CONFIG_FILENAME


def load_agy_config(data_dir: str | Path) -> dict:
    path = get_agy_config_path(data_dir)
    if not path.is_file():
        return default_agy_config()
    try:
        with InterProcessFileLock(lock_path_for(path), timeout=5.0):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        normalized = normalize_agy_config(data)
        if isinstance(data, dict) and int(data.get("version") or 1) < AGY_CONFIG_VERSION and (
            normalized.get("stage_timeout_sec") != data.get("stage_timeout_sec")
            or normalized.get("light_model") != data.get("light_model")
            or normalized.get("model") != data.get("model")
            or normalized.get("stage_models") != data.get("stage_models")
            or normalized.get("stage_efforts") != data.get("stage_efforts")
        ):
            try:
                save_agy_config(data_dir, normalized)
            except Exception:
                pass
        return normalized
    except Exception:
        return default_agy_config()


def save_agy_config(data_dir: str | Path, config: dict) -> dict:
    path = get_agy_config_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = normalize_agy_config(config)
    with InterProcessFileLock(lock_path_for(path), timeout=10.0):
        tmp = path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(normalized, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    return normalized


_ALLOWED_AGY_BIN_NAMES = frozenset({
    "agy",
    "agy.exe",
    "agy.cmd",
    "antigravity",
    "antigravity.exe",
    "antigravity.cmd",
})


def _is_safe_agy_configured_path(cand: str) -> bool:
    if not cand:
        return False
    if any(ord(ch) < 32 for ch in cand):
        return False
    if cand.startswith(("\\\\", "//")):
        return False
    if not os.path.isabs(cand):
        return False
    if os.path.basename(cand).lower() not in _ALLOWED_AGY_BIN_NAMES:
        return False
    return os.path.isfile(cand)


def resolve_agy_binary(configured_path: str = "") -> str:
    """Locates the Antigravity CLI (`agy`) binary from user setting, PATH, or standard install locations."""
    cand_configured = str(configured_path or "").strip().strip('"')
    if cand_configured and _is_safe_agy_configured_path(cand_configured):
        return cand_configured

    # 1. Check PATH
    names = ("agy.exe", "agy.cmd", "agy") if sys.platform == "win32" else ("agy",)
    for name in names:
        hit = shutil.which(name)
        if hit and os.path.isfile(hit):
            return hit

    # 2. Check standard user install directories
    home = Path.home()
    local_appdata = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
    candidates = []
    if sys.platform == "win32":
        candidates.extend([
            local_appdata / "agy" / "bin" / "agy.exe",
            local_appdata / "agy" / "bin" / "agy.cmd",
            home / ".antigravity" / "bin" / "agy.exe",
            home / ".antigravity" / "bin" / "agy.cmd",
            local_appdata / "Antigravity" / "bin" / "agy.exe",
            local_appdata / "Antigravity" / "bin" / "agy.cmd",
            local_appdata / "Programs" / "Antigravity" / "bin" / "agy.exe",
            local_appdata / "Programs" / "Antigravity" / "bin" / "agy.cmd",
            local_appdata / "Programs" / "Antigravity" / "resources" / "app" / "bin" / "agy.cmd",
            home / ".local" / "bin" / "agy.exe",
        ])
    else:
        candidates.extend([
            home / ".antigravity" / "bin" / "agy",
            home / ".local" / "bin" / "agy",
            Path("/usr/local/bin/agy"),
            Path("/opt/homebrew/bin/agy"),
        ])

    for p in candidates:
        try:
            if p.is_file():
                return str(p)
        except Exception:
            continue

    return ""
