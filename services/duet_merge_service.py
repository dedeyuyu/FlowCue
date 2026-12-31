# -*- coding: utf-8 -*-
"""
services/duet_merge_service.py — 合拍卡片渲染落盘、实时合成静帧预览与并发 FFmpeg 批量导出引擎。
"""
from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from models.duet_merge_model import DuetMergeProjectModel, _sanitize_output_stem
from models.duet_viral_library import DuetViralLibraryModel
from services.duet_card_renderer import (
    load_all_card_presets,
    render_html_card_to_png,
    render_qpainter_card_to_png,
)
from services.duet_engine import (
    build_render_cmd,
    extract_frame_png,
    find_template_by_name,
    get_canvas_size,
    layout_split_y,
    load_all_templates,
    probe_info,
    resolve_phone_start_sec,
    run_render_cmd,
    set_cache_root,
    set_canvas_aspect,
)


def _card_cache_key(prefix: str, payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return f"{prefix}_{hashlib.md5(raw.encode('utf-8')).hexdigest()[:12]}.png"


def ensure_task_card_pngs(
    task: dict[str, Any],
    merge_model: DuetMergeProjectModel,
    tpl: dict[str, Any],
    *,
    canvas_wh: tuple[int, int] = (1080, 1920),
    force_rerender: bool = False,
) -> tuple[str, str]:
    """
    确保单条合拍任务的标题卡 PNG 与电话卡 PNG 已渲染就绪，返回 `(title_png, phone_png)`。
    - 相同电话号码 + 相同预设/HTML 自动命中本地缓存，避免重复渲染！
    - 支持三种来源：`qpainter`（187 预设 + 微调 JSON）、`html`（AI 自由创新 HTML/SVG）、`image`（Canva/外部 PNG）。
    """
    cards_dir = merge_model.cards_cache_dir
    cards_dir.mkdir(parents=True, exist_ok=True)
    split_y = layout_split_y(tpl)
    t_idx = int(task.get("index") or 1) - 1

    # 1) Title Card PNG
    title_png = ""
    t_mode = str(task.get("title_card_mode") or "qpainter").strip().lower()
    t_text = str(task.get("title_text") or "").strip()
    if t_mode == "image":
        cand = str(task.get("title_card_png") or "").strip()
        if cand and os.path.isfile(cand):
            title_png = str(Path(cand).resolve())
    elif t_mode == "html" and str(task.get("title_card_html") or "").strip():
        existing = str(task.get("title_card_png") or "").strip()
        if not force_rerender and existing and os.path.isfile(existing):
            title_png = str(Path(existing).resolve())
        else:
            fn = _card_cache_key("title_html", {
                "html": task["title_card_html"],
                "wh": list(canvas_wh),
            })
            out_p = cards_dir / fn
            if force_rerender or not out_p.is_file():
                render_html_card_to_png(task["title_card_html"], out_p, width=canvas_wh[0], height=canvas_wh[1])
            title_png = str(out_p.resolve())
            task["title_card_png"] = title_png
    elif t_mode == "qpainter" and t_text:
        preset = str(task.get("title_card_preset") or "").strip()
        cfg = dict(task.get("title_card_cfg") or {})
        fn = _card_cache_key("title_qp", {
            "text": t_text,
            "preset": preset,
            "cfg": cfg,
            "split_y": split_y,
            "wh": list(canvas_wh),
        })
        out_p = cards_dir / fn
        if force_rerender or not out_p.is_file():
            render_qpainter_card_to_png(
                cfg,
                t_text,
                out_p,
                split_y=split_y,
                task_index=t_idx,
                canvas_wh=canvas_wh,
                preset_name=preset,
                user_presets_path=merge_model.user_card_presets_path,
            )
        title_png = str(out_p.resolve())
        task["title_card_png"] = title_png

    # 2) Phone Card PNG
    phone_png = ""
    p_mode = str(task.get("phone_card_mode") or "none").strip().lower()
    p_text = str(task.get("phone_number") or "").strip()
    if p_mode == "image":
        cand = str(task.get("phone_card_png") or "").strip()
        if cand and os.path.isfile(cand):
            phone_png = str(Path(cand).resolve())
    elif p_mode == "html" and str(task.get("phone_card_html") or "").strip():
        existing = str(task.get("phone_card_png") or "").strip()
        if not force_rerender and existing and os.path.isfile(existing):
            phone_png = str(Path(existing).resolve())
        else:
            fn = _card_cache_key("phone_html", {
                "html": task["phone_card_html"],
                "wh": list(canvas_wh),
            })
            out_p = cards_dir / fn
            if force_rerender or not out_p.is_file():
                render_html_card_to_png(task["phone_card_html"], out_p, width=canvas_wh[0], height=canvas_wh[1])
            phone_png = str(out_p.resolve())
            task["phone_card_png"] = phone_png
    elif p_mode == "qpainter" and p_text:
        preset = str(task.get("phone_card_preset") or "").strip()
        cfg = dict(task.get("phone_card_cfg") or {})
        # Default phone card position slightly lower if not explicitly set
        cfg.setdefault("time", 30.0)
        if "snap_split" not in cfg and "pos_y" not in cfg:
            cfg["snap_split"] = False
            cfg["pos_x"] = canvas_wh[0] // 2
            cfg["pos_y"] = int(canvas_wh[1] * 0.78)
        fn = _card_cache_key("phone_qp", {
            "text": p_text,
            "preset": preset,
            "cfg": cfg,
            "split_y": split_y,
            "wh": list(canvas_wh),
        })
        out_p = cards_dir / fn
        if force_rerender or not out_p.is_file():
            render_qpainter_card_to_png(
                cfg,
                p_text,
                out_p,
                split_y=split_y,
                task_index=t_idx,
                canvas_wh=canvas_wh,
                preset_name=preset,
                user_presets_path=merge_model.user_card_presets_path,
            )
        phone_png = str(out_p.resolve())
        task["phone_card_png"] = phone_png

    return title_png, phone_png


def build_engine_task_dict(task: dict[str, Any]) -> dict[str, Any]:
    """把 DuetMergeProjectModel 的单条任务转为 `duet_engine.build_render_cmd` 所需的标准 task 字典。"""
    viral_p = str(task.get("viral_video_path") or "").strip()
    if not viral_p or not os.path.isfile(viral_p):
        raise FileNotFoundError(f"原视频不存在: {viral_p}")
    v_info = probe_info(viral_p)
    v_dur = float(v_info.get("duration") or task.get("viral_duration") or 0.0)
    if v_dur <= 0.2:
        raise ValueError(f"无法读取原视频有效时长: {Path(viral_p).name}")

    persons = [
        p for p in (task.get("person_videos") or [])
        if isinstance(p, dict) and p.get("video_path") and os.path.isfile(p["video_path"])
    ]
    if not persons:
        raise FileNotFoundError("该合拍任务尚未分配有效的人物反应视频。")

    p0_path = str(Path(persons[0]["video_path"]).resolve())
    p0_info = probe_info(p0_path)
    extra = []
    for pe in persons[1:]:
        ep = str(Path(pe["video_path"]).resolve())
        ei = probe_info(ep)
        extra.append({
            "person": ep,
            "w": ei["width"],
            "h": ei["height"],
            "audio": False,
            "raw_audio": False,
            "dur": ei["duration"],
        })

    return {
        "viral": str(Path(viral_p).resolve()),
        "v_w": v_info["width"],
        "v_h": v_info["height"],
        "v_audio": bool(v_info["has_audio"]),
        "v_dur": v_dur,
        "duration": v_dur,
        "person": p0_path,
        "p_w": p0_info["width"],
        "p_h": p0_info["height"],
        "p_audio": False,
        "p_raw_audio": False,
        "p_dur": p0_info["duration"],
        "extra": extra,
        "adj": dict(task.get("adj") or {}),
        "mute_person": True,
        "person_speed": 1.0,
    }


def render_merge_task_preview_qimage(
    task: dict[str, Any],
    merge_model: DuetMergeProjectModel,
    *,
    show_card: str = "title",  # "title" | "phone" | "both" | "none"
    scale: float = 0.45,
):
    """生成带真实视频首帧 + 分屏模板 + 标题/电话卡片叠加的实时预览 QImage。"""
    from PyQt6.QtGui import QImage
    from services.duet_qpainter_render import compose_preview

    templates = load_all_templates(merge_model.user_templates_path)
    tpl = find_template_by_name(str(task.get("template_name") or ""), templates) or templates[0]
    cw, ch = get_canvas_size(tpl)

    frames: dict[str, QImage] = {}
    viral_p = str(task.get("viral_video_path") or "").strip()
    if viral_p and os.path.isfile(viral_p):
        raw = extract_frame_png(viral_p, 1.0)
        if raw:
            im = QImage()
            im.loadFromData(raw, "PNG")
            if not im.isNull():
                frames["viral"] = im

    for idx, pe in enumerate(task.get("person_videos") or []):
        vp = str((pe or {}).get("video_path") or "").strip()
        if vp and os.path.isfile(vp):
            src_key = "person" if idx == 0 else f"person{idx + 1}"
            raw = extract_frame_png(vp, 0.5)
            if raw:
                im = QImage()
                im.loadFromData(raw, "PNG")
                if not im.isNull():
                    frames[src_key] = im

    overlays: list[QImage] = []
    if show_card != "none":
        try:
            title_png, phone_png = ensure_task_card_pngs(task, merge_model, tpl, canvas_wh=(cw, ch))
            if show_card in ("title", "both") and title_png and os.path.isfile(title_png):
                overlays.append(QImage(title_png))
            if show_card in ("phone", "both") and phone_png and os.path.isfile(phone_png):
                overlays.append(QImage(phone_png))
        except Exception:
            pass

    return compose_preview(
        tpl,
        frames=frames,
        adj=task.get("adj") or {},
        overlays=overlays,
        show_split=False,
        scale=scale,
    )


def export_single_merge_task(
    task: dict[str, Any],
    proj: dict[str, Any],
    merge_model: DuetMergeProjectModel,
    *,
    force_rerender_cards: bool = False,
) -> dict[str, Any]:
    """渲染导出单条合拍成片 MP4，严格遵循原片基准时长、原片留声、人物静音循环、标题与电话卡时间窗。"""
    set_cache_root(merge_model.workspace_root / "_render_cache")
    aspect = str(proj.get("aspect_ratio") or "9:16")
    set_canvas_aspect(aspect)
    templates = load_all_templates(merge_model.user_templates_path)
    tpl = find_template_by_name(str(task.get("template_name") or ""), templates) or templates[0]
    cw, ch = get_canvas_size(tpl)

    eng_task = build_engine_task_dict(task)
    v_dur = float(eng_task["duration"])

    title_png, phone_png = ensure_task_card_pngs(
        task, merge_model, tpl, canvas_wh=(cw, ch), force_rerender=force_rerender_cards
    )

    title_end = task.get("title_end_sec")
    if title_end is None:
        title_end = min(6.5, max(2.0, v_dur * 0.18))
    title_end_f = max(0.5, min(v_dur, float(title_end)))

    raw_pstart = task.get("phone_start_sec", 30.0)
    if raw_pstart is None:
        phone_start_f = None
    else:
        phone_start_f = resolve_phone_start_sec(
            v_dur,
            base_start=float(raw_pstart),
            short_rule=str(proj.get("short_phone_rule") or "adaptive_55"),
        )

    out_dir = Path(str(proj.get("output_dir") or merge_model.default_output_dir(proj.get("date"))))
    out_dir.mkdir(parents=True, exist_ok=True)
    idx = int(task.get("index") or 1)
    stem = _sanitize_output_stem(str(task.get("output_name") or ""), f"{idx:02d}_duet")
    out_mp4 = out_dir / f"{stem}.mp4"

    cmd = build_render_cmd(
        eng_task,
        tpl,
        str(out_mp4),
        title_png=title_png,
        title_end=title_end_f,
        phone_png=phone_png,
        phone_start=phone_start_f,
        global_speed=float(proj.get("global_speed", 1.0) or 1.0),
        max_3min=bool(proj.get("max_3min", False)),
        mute_viral=False,
        volume=float(proj.get("volume", 1.0) or 1.0),
        mute_person=True,
        loop_mode=str(proj.get("loop_mode") or "pingpong"),
        out_w=int(proj.get("out_w") or cw),
        out_h=int(proj.get("out_h") or ch),
        quality=int(proj.get("quality") or 21),
        enc_key=str(proj.get("encoder") or "auto"),
    )
    rc, stderr = run_render_cmd(cmd)
    if rc != 0 or not out_mp4.is_file() or out_mp4.stat().st_size < 4096:
        err = (stderr or "FFmpeg 渲染失败")[-600:].strip()
        task["status"] = "error"
        task["error"] = err
        return {"ok": False, "task_id": task["task_id"], "error": err}

    task["status"] = "done"
    task["error"] = ""
    task["output_path"] = str(out_mp4.resolve())
    return {
        "ok": True,
        "task_id": task["task_id"],
        "output_path": str(out_mp4.resolve()),
        "duration": round(v_dur, 2),
        "title_end_sec": round(title_end_f, 2),
        "phone_start_sec": phone_start_f,
    }


def export_merge_project_batch(
    merge_model: DuetMergeProjectModel,
    viral_lib: DuetViralLibraryModel | None = None,
    *,
    date_str: str | None = None,
    task_ids: list[str] | None = None,
    concurrency: int | None = None,
    progress_cb=None,
    cancel_check=None,
) -> dict[str, Any]:
    """并发批量导出合拍成片（默认 2 路并发，最高 4 路，支持 GPU 硬编）。"""
    proj = merge_model.load_project(date_str)
    tasks = proj.get("tasks") or []
    wanted = set(task_ids) if task_ids else None
    targets = [
        t for t in tasks
        if (wanted is None or t.get("task_id") in wanted)
        and t.get("viral_video_path")
        and t.get("person_videos")
    ]
    total = len(targets)
    if total == 0:
        return {"total": 0, "done": 0, "failed": 0, "outputs": [], "errors": ["没有已配好原视频与人物视频的可导出任务。"]}

    # Pre-render cards on main/caller thread first (QPainter QImage is safest before worker pool)
    templates = load_all_templates(merge_model.user_templates_path)
    set_canvas_aspect(str(proj.get("aspect_ratio") or "9:16"))
    for i, t in enumerate(targets):
        if callable(cancel_check) and cancel_check():
            break
        tpl = find_template_by_name(str(t.get("template_name") or ""), templates) or templates[0]
        cw, ch = get_canvas_size(tpl)
        try:
            ensure_task_card_pngs(t, merge_model, tpl, canvas_wh=(cw, ch))
        except Exception as exc:
            t["error"] = f"制卡失败: {exc}"

    workers = max(1, min(4, int(concurrency or proj.get("concurrency") or 2)))
    done_outputs: list[str] = []
    used_viral_ids: list[str] = []
    errors: list[str] = []
    finished = 0

    with ThreadPoolExecutor(max_workers=workers) as ex:
        fut_map = {}
        for t in targets:
            if callable(cancel_check) and cancel_check():
                break
            fut = ex.submit(export_single_merge_task, t, proj, merge_model, force_rerender_cards=False)
            fut_map[fut] = t
        for fut in as_completed(fut_map):
            t = fut_map[fut]
            finished += 1
            try:
                r = fut.result()
                if r.get("ok"):
                    done_outputs.append(r["output_path"])
                    if t.get("viral_video_id"):
                        used_viral_ids.append(t["viral_video_id"])
                else:
                    errors.append(f"#{t.get('index')} {t.get('output_name')}: {r.get('error')}")
            except Exception as exc:
                t["status"] = "error"
                t["error"] = str(exc)
                errors.append(f"#{t.get('index')} {t.get('output_name')}: {exc}")
            if progress_cb:
                progress_cb(finished, total, f"导出合拍 ({finished}/{total}): {t.get('output_name')}")

    merge_model.save_project(proj, date_str)
    if viral_lib is not None and used_viral_ids:
        try:
            viral_lib.increment_use_count(used_viral_ids)
        except Exception:
            pass

    return {
        "total": total,
        "done": len(done_outputs),
        "failed": len(errors),
        "outputs": done_outputs,
        "errors": errors,
        "output_dir": str(proj.get("output_dir") or ""),
    }
