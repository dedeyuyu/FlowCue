# -*- coding: utf-8 -*-
"""
Colab 统一任务打包与任务包 JSON 导入/导出模块（零 GUI 纯 Python）。

支持来源：
1. 「项目管理」口播工作区（如「项目管理」「小孩」）：严格复用 `services.batch_planner.compute_project_batches`，
   确保提示词、运镜、素材图片匹配、时长、画面比例与目标落盘路径（`<project>/downloads/videos/<seg_key>.mp4`）与手动/托管模式 100% 一致。
2. 「🎬 故事视频」项目：可仅打包已标记为 Colab H3 的分镜，也可一键打包任意未完成分镜。
3. 可移植任务包 JSON (`flowcue_colab_bundle`)：支持导出备份/检视与导入续跑，自动按目标磁盘 `.mp4` 跳过已完成任务。
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

from models.colab_pool_model import _SECRET_PACK_KEYS

MIN_VALID_COLAB_VIDEO_BYTES = 10 * 1024
VALID_COLAB_MODES = ("AUTO", "R2VA_MULTI_REF", "FL2VA_FRAMES")


def is_colab_task_completed_on_disk(task: dict[str, Any]) -> bool:
    """检查任务对应的目标 `.mp4` 是否已落盘且达到有效最小体积。"""
    target = str((task or {}).get("target_video_path") or (task or {}).get("download_path") or "").strip()
    if not target:
        return False
    p = Path(target)
    try:
        return p.is_file() and p.stat().st_size >= MIN_VALID_COLAB_VIDEO_BYTES
    except OSError:
        return False


def _extract_image_path_list(raw: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()

    def _add(val: Any) -> None:
        if isinstance(val, dict):
            cand = str(val.get("local_image_path") or val.get("path") or "").strip()
        else:
            cand = str(val or "").strip()
        if not cand:
            return
        norm = cand.lower()
        if norm not in seen:
            seen.add(norm)
            paths.append(cand)

    for key in ("reference_images", "image_paths", "images"):
        items = raw.get(key)
        if isinstance(items, list):
            for it in items:
                _add(it)

    for key in ("local_image_path", "end_local_image_path"):
        if raw.get(key):
            _add(raw.get(key))

    return paths


def normalize_colab_task(raw: dict[str, Any]) -> dict[str, Any]:
    """将口播/故事/导入的任务字典标准化为 Colab 算力队列统一格式（自动剥离敏感字段）。"""
    src = dict(raw or {})
    for sk in _SECRET_PACK_KEYS:
        src.pop(sk, None)

    raw_mode = str(src.get("colab_mode") or "AUTO").strip().upper()
    if raw_mode not in VALID_COLAB_MODES:
        raw_mode = "AUTO"

    refs = _extract_image_path_list(src)
    local_img = str(src.get("local_image_path") or (refs[0] if refs else "")).strip()
    end_img = str(src.get("end_local_image_path") or "").strip()
    target_mp4 = str(src.get("target_video_path") or src.get("download_path") or "").strip()
    ratio = str(src.get("ratio") or src.get("aspect_ratio") or "9:16").strip() or "9:16"
    try:
        dur = float(src.get("duration") or 10.0)
    except (TypeError, ValueError):
        dur = 10.0
    try:
        seg_dur = float(src.get("seg_duration") or 0.0)
    except (TypeError, ValueError):
        seg_dur = 0.0
    try:
        attempts = max(0, int(src.get("attempts") or 0))
    except (TypeError, ValueError):
        attempts = 0

    seg_key = str(src.get("segment_key") or src.get("segment_no") or "").strip()
    seg_name = str(src.get("segment_name") or seg_key or src.get("task_id") or "seg").strip()

    task: dict[str, Any] = {
        "task_id": str(src.get("task_id") or f"colab_t_{uuid.uuid4().hex[:8]}").strip(),
        "source_type": str(src.get("source_type") or "oral").strip().lower() or "oral",
        "workspace_id": str(src.get("workspace_id") or "").strip(),
        "workspace_name": str(src.get("workspace_name") or "").strip(),
        "project_name": str(src.get("project_name") or src.get("project_short") or "").strip(),
        "project_path": str(src.get("project_path") or src.get("project_dir") or "").strip(),
        "segment_name": seg_name,
        "segment_key": seg_key,
        "colab_mode": raw_mode,
        "preferred_pack_id": str(src.get("preferred_pack_id") or "").strip(),
        "prompt": str(src.get("prompt") or "").strip(),
        "segment_prompts": [str(x) for x in (src.get("segment_prompts") or []) if str(x or "").strip()],
        "local_image_path": local_img,
        "end_local_image_path": end_img,
        "reference_images": refs,
        "reference_videos": [str(x).strip() for x in (src.get("reference_videos") or []) if str(x or "").strip()],
        "reference_audios": [str(x).strip() for x in (src.get("reference_audios") or []) if str(x or "").strip()],
        "duration": dur,
        "seg_duration": seg_dur,
        "ratio": ratio,
        "seed": src.get("seed"),
        "target_video_path": target_mp4,
        "status": str(src.get("status") or "待执行").strip() or "待执行",
        "attempts": attempts,
        "last_error": str(src.get("last_error") or "").strip(),
        "progress_msg": str(src.get("progress_msg") or "").strip(),
        "assigned_node_name": str(src.get("assigned_node_name") or "").strip(),
        "created_at": float(src.get("created_at") or time.time()),
    }
    return task


def pack_oral_projects_for_colab(
    project_items: list[tuple[str, str]],
    template_manager,
    config_manager,
    *,
    workspace_id: str = "",
    workspace_name: str = "",
    colab_mode: str = "AUTO",
    preferred_pack_id: str = "",
    skip_completed: bool = True,
    open_project: tuple[str, dict] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """
    将「项目管理」口播工作区（如「小孩」「项目管理」）中选中的项目打包为 Colab 任务列表。
    返回 `(tasks, errors)`。
    """
    from models.project_model import ProjectModel
    from services.batch_planner import compute_project_batches

    norm_mode = str(colab_mode or "AUTO").strip().upper()
    if norm_mode not in VALID_COLAB_MODES:
        norm_mode = "AUTO"

    tasks_out: list[dict[str, Any]] = []
    errors: list[str] = []

    for p_path_raw, label in (project_items or []):
        p_path = str(p_path_raw or "").strip()
        if not p_path:
            continue
        disp = str(label or Path(p_path).name).strip()
        kwargs = dict(open_project[1]) if (open_project and str(open_project[0]) == p_path) else {}
        try:
            res = compute_project_batches(ProjectModel(Path(p_path)), p_path, template_manager, config_manager, **kwargs)
        except Exception as exc:
            errors.append(f"{disp}：拆批异常（{exc}）")
            continue

        if res.get("error"):
            if res.get("level") != "info":
                errors.append(f"{disp}：{res['error']}")
            continue

        for batch in (res.get("batches") or []):
            for t in (batch or []):
                if not isinstance(t, dict):
                    continue
                target_mp4 = str(t.get("download_path") or t.get("target_video_path") or "").strip()
                if not target_mp4:
                    errors.append(f"{disp}：某分镜缺少目标视频路径")
                    continue
                seg_no = str(t.get("segment_no") or t.get("segment_index") or "01").strip()
                proj_short = str(t.get("project_short") or disp.split()[0] or Path(p_path).name).strip()
                prompt = str(t.get("prompt") or "").strip()
                if not prompt:
                    errors.append(f"{disp} / {seg_no}：提示词为空，已跳过")
                    continue

                refs = _extract_image_path_list(t)
                if not refs:
                    errors.append(f"{disp} / {seg_no}：缺少参考/首帧图片，已跳过")
                    continue

                task = normalize_colab_task({
                    "source_type": "oral",
                    "workspace_id": workspace_id,
                    "workspace_name": workspace_name,
                    "project_name": disp,
                    "project_path": p_path,
                    "segment_name": f"{proj_short}_{seg_no}",
                    "segment_key": seg_no,
                    "colab_mode": norm_mode,
                    "preferred_pack_id": preferred_pack_id,
                    "prompt": prompt,
                    "local_image_path": str(t.get("local_image_path") or refs[0]),
                    "end_local_image_path": str(t.get("end_local_image_path") or ""),
                    "reference_images": refs,
                    "duration": float(t.get("duration") or 10.0),
                    "ratio": str(t.get("aspect_ratio") or "9:16"),
                    "target_video_path": target_mp4,
                    "status": "待执行",
                })
                if skip_completed and is_colab_task_completed_on_disk(task):
                    continue
                tasks_out.append(task)

    return tasks_out, errors


def pack_story_projects_for_colab(
    story_projects: list[dict[str, Any]],
    *,
    only_colab_tagged: bool = False,
    skip_completed: bool = True,
    colab_mode: str = "AUTO",
    preferred_pack_id: str = "",
) -> tuple[list[dict[str, Any]], list[str]]:
    """
    将「🎬 故事视频」项目打包为 Colab 任务列表。
    - `only_colab_tagged=True`: 仅打包已设为 `colab_h3` 的分镜；
    - `only_colab_tagged=False`: 打包所选故事项目中的所有未完成分镜（默认，方便直接整包转交 Colab）。
    返回 `(tasks, errors)`。
    """
    from models.story_project_model import (
        build_colab_h3_tasks_payload,
        build_runninghub_tasks_payload,
    )

    norm_override = str(colab_mode or "AUTO").strip().upper()
    if norm_override not in VALID_COLAB_MODES:
        norm_override = "AUTO"

    errors: list[str] = []
    if not story_projects:
        return [], ["未选择任何故事项目"]

    if only_colab_tagged:
        payload = build_colab_h3_tasks_payload(story_projects, only_incomplete=skip_completed)
    else:
        payload = build_runninghub_tasks_payload(
            story_projects,
            only_incomplete=skip_completed,
            platform_filter=None,
        )

    raw_tasks = list((payload or {}).get("tasks") or [])
    tasks_out: list[dict[str, Any]] = []

    for rt in raw_tasks:
        if not isinstance(rt, dict):
            continue
        proj_name = str(rt.get("project_name") or "").strip()
        proj_dir = str(rt.get("project_dir") or "").strip()
        seg_name = str(rt.get("segment_name") or "").strip()
        prompt = str(rt.get("prompt") or "").strip()
        target_mp4 = str(rt.get("target_video_path") or "").strip()

        if not target_mp4:
            errors.append(f"{proj_name} / {seg_name}：缺少 target_video_path，已跳过")
            continue
        if not prompt:
            errors.append(f"{proj_name} / {seg_name}：提示词为空，已跳过")
            continue
        refs = _extract_image_path_list(rt)
        if not refs:
            errors.append(f"{proj_name} / {seg_name}：缺少参考图片，已跳过")
            continue

        if norm_override != "AUTO":
            eff_mode = norm_override
        else:
            seg_cm = str(rt.get("colab_mode") or "").strip().upper()
            eff_mode = seg_cm if seg_cm in ("R2VA_MULTI_REF", "FL2VA_FRAMES") else "AUTO"

        task = normalize_colab_task({
            "source_type": "story",
            "workspace_id": "story_video",
            "workspace_name": "故事视频",
            "project_name": proj_name,
            "project_path": proj_dir,
            "segment_name": seg_name,
            "segment_key": str(rt.get("clean_stem") or seg_name),
            "colab_mode": eff_mode,
            "preferred_pack_id": preferred_pack_id,
            "prompt": prompt,
            "local_image_path": refs[0],
            "reference_images": refs,
            "duration": float(rt.get("duration") or 10.0),
            "ratio": str(rt.get("aspect_ratio") or "9:16"),
            "target_video_path": target_mp4,
            "status": "待执行",
        })
        if skip_completed and is_colab_task_completed_on_disk(task):
            continue
        tasks_out.append(task)

    return tasks_out, errors


def export_colab_bundle_json(
    tasks: list[dict[str, Any]],
    out_path: Path | str,
    *,
    bundle_name: str = "",
) -> dict[str, Any]:
    """将 Colab 任务列表导出为便携 UTF-8 JSON 任务包文件 (`flowcue_colab_bundle`)。"""
    clean_tasks = [normalize_colab_task(t) for t in (tasks or []) if isinstance(t, dict)]
    payload = {
        "format": "flowcue_colab_bundle",
        "version": 1,
        "bundle_name": str(bundle_name or "FlowCue Colab 任务包").strip(),
        "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "task_count": len(clean_tasks),
        "tasks": clean_tasks,
    }
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    return payload


def import_colab_bundle_json(
    json_path: Path | str,
    *,
    skip_completed: bool = True,
) -> tuple[list[dict[str, Any]], int]:
    """
    导入 Colab 任务包 JSON（兼容 `{"format": "flowcue_colab_bundle", "tasks": [...]}` 或纯数组 `[...]`）。
    返回 `(imported_tasks, skipped_completed_count)`。
    """
    p = Path(json_path)
    data = json.loads(p.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        raw_tasks = data.get("tasks")
    elif isinstance(data, list):
        raw_tasks = data
    else:
        raise ValueError("无法识别的任务包 JSON 格式（应为包含 tasks 数组的对象或任务数组）。")
    if not isinstance(raw_tasks, list):
        raise ValueError("任务包 JSON 中的 tasks 字段必须是数组。")

    imported: list[dict[str, Any]] = []
    skipped_done = 0
    for rt in raw_tasks:
        if not isinstance(rt, dict):
            continue
        t = normalize_colab_task(rt)
        if not t.get("target_video_path") or not t.get("prompt"):
            continue
        if skip_completed and is_colab_task_completed_on_disk(t):
            skipped_done += 1
            continue
        t["status"] = "待执行"
        t["last_error"] = ""
        imported.append(t)
    return imported, skipped_done
