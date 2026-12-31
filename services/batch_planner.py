# -*- coding: utf-8 -*-
"""
拆批规划（纯数据逻辑，不依赖任何界面控件）。

以前「全局托管 → 分配」需要把项目管理页面逐个切换到每个项目（重建表格、刷新下拉框……）
才能调用 build_batches，项目一多界面就会卡住。现在拆批逻辑抽成纯函数：
  - 项目管理页的 build_batches() 直接调用它（保证两边结果完全一致）；
  - 全局托管在后台线程里对所有勾选项目调用它，界面全程不卡。
"""
import os
import re
import sys
from pathlib import Path

if os.environ.get("FLOWCUE_HEADLESS") == "1" and "PyQt6" not in sys.modules:
    class QThread:  # type: ignore[no-redef]
        def __init__(self, parent=None):
            pass
    def pyqtSignal(*_args, **_kwargs):  # type: ignore[no-redef]
        return None
else:
    from PyQt6.QtCore import QThread, pyqtSignal

from models.config_manager import ConfigManager
from models.project_model import ProjectModel, parse_image_index
from services.text_processor import TextProcessor

IMG_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
_PURE_IMG_INDEX_RE = re.compile(r'^(?:FC)?0*(\d+)$', re.IGNORECASE)
_OMNI_1_2_FALLBACK_POINTS = {
    3: 9, 4: 12, 5: 15, 6: 18, 7: 21, 8: 24, 9: 27, 10: 30,
    11: 36, 12: 42, 13: 48, 14: 54, 15: 60,
}
_OMNI_1_2_FALLBACK_POINTS_360P = {
    3: 3, 4: 4, 5: 5, 6: 6, 7: 7, 8: 8, 9: 9, 10: 10,
    11: 12, 12: 14, 13: 16, 14: 18, 15: 20,
}


def pack_optimal_subset(
    items: list,
    cost_fn,
    capacity: int,
    *,
    max_items: int = 0,
    order_key_fn=None,
) -> list:
    """
    精确 0/1 背包最优凑单算法：从 `items` 中选出总积分不超过 `capacity`
    （若 `max_items > 0` 同时满足件数 ≤ `max_items`）的子集，最大化积分利用率。
    同分平局优先策略：优先装入大积分任务（例如 30+18=48 优于 24+24=48 优于 18+15+15=48），
    避免大任务被留到最后难以匹配小积分账号；同消耗组合优先原始顺序靠前的任务。
    """
    try:
        cap = int(capacity or 0)
    except (TypeError, ValueError):
        return []
    if cap <= 0 or not items:
        return []
    try:
        limit_k = max(0, int(max_items or 0))
    except (TypeError, ValueError):
        limit_k = 0

    eligible = []
    for idx, it in enumerate(items):
        try:
            c = int(cost_fn(it))
        except (TypeError, ValueError):
            c = 0
        if 0 < c <= cap:
            okey = order_key_fn(it) if callable(order_key_fn) else idx
            eligible.append((idx, okey, c, it))
    if not eligible:
        return []

    # 按积分降序、原始顺序升序排列，天然保证拼接出的 costs 元组按降序排列且平局偏爱靠前任务
    eligible.sort(key=lambda x: (-x[2], x[1], x[0]))

    # 快路径 1：全部可装入且不超件数上限
    if sum(x[2] for x in eligible) <= cap and (limit_k <= 0 or len(eligible) <= limit_k):
        return [x[3] for x in eligible]

    # 快路径 2：超大额度账号（如 Pro 1000+ 分），先贪心装大任务直到剩余 <= 200 分，再对尾段跑精确 DP
    pre_picked = []
    rem_cap = cap
    rem_k = limit_k
    pool = eligible
    if rem_cap > 500:
        leftover = []
        for entry in eligible:
            c = entry[2]
            if rem_cap > 200 and c <= rem_cap and (rem_k == 0 or len(pre_picked) < rem_k):
                pre_picked.append(entry[3])
                rem_cap -= c
            else:
                leftover.append(entry)
        if rem_k > 0:
            rem_k = max(0, rem_k - len(pre_picked))
            if rem_k == 0:
                return pre_picked
        pool = [e for e in leftover if e[2] <= rem_cap]
        if not pool or rem_cap <= 0:
            return pre_picked

    # 按单价裁剪冗余副本：同价任务最多只需要 floor(rem_cap / c)（且不超过 rem_k）个即可达到最优
    pruned = []
    per_cost_cnt: dict[int, int] = {}
    for entry in pool:
        c = entry[2]
        max_need = rem_cap // c
        if rem_k > 0:
            max_need = min(max_need, rem_k)
        cur_n = per_cost_cnt.get(c, 0)
        if cur_n < max_need:
            per_cost_cnt[c] = cur_n + 1
            pruned.append(entry)

    if rem_k <= 0 or rem_k >= len(pruned):
        # 1D 精确 0/1 背包 DP：dp[w] = (costs_tuple_desc, pos_tuple)
        dp: list[tuple[tuple[int, ...], tuple[int, ...]] | None] = [None] * (rem_cap + 1)
        dp[0] = ((), ())
        for pos, (_idx, _okey, cost, _it) in enumerate(pruned):
            for w in range(rem_cap, cost - 1, -1):
                prev = dp[w - cost]
                if prev is None:
                    continue
                cand_costs = prev[0] + (cost,)
                cur = dp[w]
                if cur is None or cand_costs > cur[0]:
                    dp[w] = (cand_costs, prev[1] + (pos,))
        for w in range(rem_cap, 0, -1):
            if dp[w] is not None:
                return pre_picked + [pruned[p][3] for p in dp[w][1]]
        return pre_picked

    # 带件数上限的 2D 精确 0/1 背包 DP：dp[cnt][w] = (costs_tuple_desc, pos_tuple)
    k_cap = min(rem_k, len(pruned))
    dp2: list[list[tuple[tuple[int, ...], tuple[int, ...]] | None]] = [
        [None] * (rem_cap + 1) for _ in range(k_cap + 1)
    ]
    dp2[0][0] = ((), ())
    for pos, (_idx, _okey, cost, _it) in enumerate(pruned):
        for cnt in range(k_cap, 0, -1):
            prev_row = dp2[cnt - 1]
            cur_row = dp2[cnt]
            for w in range(rem_cap, cost - 1, -1):
                prev = prev_row[w - cost]
                if prev is None:
                    continue
                cand_costs = prev[0] + (cost,)
                cur = cur_row[w]
                if cur is None or cand_costs > cur[0]:
                    cur_row[w] = (cand_costs, prev[1] + (pos,))

    for w in range(rem_cap, 0, -1):
        best = None
        for cnt in range(1, k_cap + 1):
            cell = dp2[cnt][w]
            if cell is not None and (best is None or cell[0] > best[0]):
                best = cell
        if best is not None:
            return pre_picked + [pruned[p][3] for p in best[1]]
    return pre_picked


def list_project_images(project_path):
    downloads_dir = Path(project_path) / "downloads"
    if not downloads_dir.exists():
        return []
    try:
        imgs = [p for p in downloads_dir.iterdir() if p.is_file() and p.suffix.lower() in IMG_EXTENSIONS]
    except Exception:
        return []
    imgs.sort(key=lambda x: x.name)
    return imgs


def match_explicit_image(explicit_name, all_imgs):
    """在本地图片列表中匹配用户指定/表格导入的图片名（支持精确名、忽略大小写、无后缀名、纯序号如 1 / 01 / FC0001）。"""
    raw = str(explicit_name or "").strip().strip('"\'')
    if not raw or not all_imgs:
        return None
    clean_name = Path(raw.replace("\\", "/")).name.strip()
    if not clean_name:
        return None

    # 1. 精确文件名匹配
    for img in all_imgs:
        if img.name == clean_name:
            return img

    # 2. 忽略大小写完整文件名匹配
    low = clean_name.lower()
    for img in all_imgs:
        if img.name.lower() == low:
            return img

    # 3. 去扩展名（stem）匹配，例如导入 "FC0003" 或 "03" 匹配 "FC0003.jpg" / "03.png"
    target_stem = Path(clean_name).stem.lower()
    if target_stem:
        for img in all_imgs:
            if img.stem.lower() == target_stem:
                return img

    # 4. 序号等价匹配，例如导入 "3" / "03" / "FC3" / "03.jpg" 匹配 "FC0003.jpg" / "3.png"
    want_idx = parse_image_index(clean_name)
    if want_idx is None:
        m = _PURE_IMG_INDEX_RE.match(target_stem or clean_name)
        if m:
            want_idx = int(m.group(1))
    if want_idx is not None:
        for img in all_imgs:
            if parse_image_index(img.name) == want_idx:
                return img
        s1, s2 = str(want_idx), f"{want_idx:02d}"
        for img in all_imgs:
            st = img.stem
            if st in (s1, s2) or st.startswith((f"{s1}_", f"{s2}_", f"{s1}-", f"{s2}-")):
                return img

    return None


def resolve_reference_images(seg, all_imgs, downloads_dir):
    """解析分句素材模式 (VIDEO_REFERENCES) 的多参考图有序列表。

    优先读取 `seg["reference_images"]`（去重保序），通过 `match_explicit_image` 与本地 `downloads/` 对齐；
    若未显式配置 `reference_images`，自动回退到单张 `seg["image_name"]`。
    返回 (ref_names: list[str], ref_objs: list[dict])。
    """
    from models.project_model import ProjectModel

    downloads_dir = Path(downloads_dir)
    raw_names = ProjectModel.get_segment_reference_images(seg) if isinstance(seg, dict) else []
    ref_names = []
    seen = set()

    def _append_resolved(name_cand):
        matched = match_explicit_image(name_cand, all_imgs) if all_imgs else None
        if matched is not None and matched.is_file():
            r_name = matched.name
            r_path = str(matched.resolve())
        else:
            cand = downloads_dir / name_cand
            if not cand.is_file():
                return
            r_name = cand.name
            r_path = str(cand.resolve())
        low = r_name.lower()
        if low not in seen:
            seen.add(low)
            ref_names.append((r_name, r_path))

    for rn in raw_names:
        _append_resolved(rn)

    if not ref_names and isinstance(seg, dict):
        fallback_name = str(seg.get("image_name") or "").strip()
        if fallback_name:
            _append_resolved(fallback_name)

    names_out = [n for n, _p in ref_names]
    objs_out = [
        {"name": n, "displayName": n, "local_image_path": p, "path": p}
        for n, p in ref_names
    ]
    return names_out, objs_out


def resolve_image_name(idx, seg, all_imgs):
    """与 ProjectDetailWidget.resolve_segment_image_and_data 相同的匹配规则（只返回文件名）。"""
    if not all_imgs:
        return ""
    explicit = (seg.get("image_name") or "").strip() if isinstance(seg, dict) else ""
    if explicit:
        matched = match_explicit_image(explicit, all_imgs)
        if matched is not None:
            return matched.name
    if isinstance(seg, dict):
        from models.project_model import ProjectModel
        for ref_n in ProjectModel.get_segment_reference_images(seg):
            matched_r = match_explicit_image(ref_n, all_imgs)
            if matched_r is not None:
                return matched_r.name
    # Prefer stable segment_key base number (e.g. '11-后' -> 11, '12' -> 12) over shifted list index
    eff_num = idx + 1
    if isinstance(seg, dict):
        seg_key = str(seg.get("segment_key") or "").strip()
        km = re.match(r'^0*(\d+)', seg_key)
        if km:
            eff_num = int(km.group(1))
    s1, s2 = f"{eff_num}", f"{eff_num:02d}"
    for img in all_imgs:
        st = img.stem
        if st in (s1, s2) or st.startswith((f"{s1}_", f"{s2}_", f"{s1}-", f"{s2}-")):
            return img.name
    if len(all_imgs) == 1:
        return all_imgs[0].name
    return all_imgs[(eff_num - 1) % len(all_imgs)].name


def project_short_name(project_model, project_path):
    """项目序号 (如 01) + 用户项目名前 10 个字。"""
    pid = getattr(project_model, "project_id", "") or (Path(project_path).name if project_path else "")
    idx_val = getattr(project_model, "index", 0) if project_model else 0
    col1 = (getattr(project_model, "col1_name", "") or "").strip() if project_model else ""
    idx_str = f"{int(idx_val):02d}" if idx_val else "01"
    if pid:
        clean_pid = re.sub(r'-flow$', '', str(pid), flags=re.IGNORECASE)
        m = re.match(r'^(\d+)(?:[_\-\s]+(.*))?$', clean_pid)
        if m:
            idx_str = m.group(1).zfill(2)
            if not col1 and m.group(2):
                rest = m.group(2)
                col1 = rest.rsplit("_", 1)[0] if "_" in rest else rest
    if col1.startswith(f"{idx_str}_"):
        col1 = col1[len(idx_str) + 1:].strip()
    short_user = col1[:10]
    return f"{idx_str}_{short_user}" if short_user else idx_str


def compose_segment_final_prompt(
    seg: dict,
    template_content: str,
    motion_content: str,
    clean_text: str,
) -> str:
    """Renders the effective generation prompt for an oral segment while cleanly appending
    optional `rework_constraints` (English anti-glitch visual constraints) without altering
    original template presets, camera motions, or Spanish dialogue.
    """
    custom_p = str((seg or {}).get("custom_prompt") or "").strip()
    if custom_p:
        base_prompt = custom_p
    else:
        tpl_s = str(template_content or "{spanish_text}")
        mot_s = str(motion_content or "")
        base_prompt = tpl_s.replace("{spanish_text}", clean_text).replace("{camera_motion}", mot_s)
        base_prompt = re.sub(r" +", " ", base_prompt).strip()

    constraints = str((seg or {}).get("rework_constraints") or "").strip()
    if constraints and constraints not in base_prompt:
        sep = "\n" if "\n" in base_prompt else " "
        base_prompt = f"{base_prompt}{sep}{constraints}".strip()
    return base_prompt


def compute_project_batches(project_model, project_path, template_manager, config_manager,
                            global_tpl_id=None, global_motion_id=None, enable_end_frame=None,
                            short_name=None, resolve_images=True, copied_rows=None,
                            global_voice=None, global_voice_style=None):
    """
    按积分上限把项目未完成的分句拆成批次。
    返回 {"batches": [[task,...],...], "skipped": int, "error": str, "level": "warning"/"info"}
    """
    project_path = Path(project_path)
    segments = project_model.spanish_segments if project_model else []
    if not project_model:
        return {"batches": [], "skipped": 0, "error": "请先打开一个工程项目。"}
    if not segments:
        return {"batches": [], "skipped": 0, "error": "当前项目没有西文分句，无法生成任务。"}

    cm = config_manager
    tm = template_manager
    if global_tpl_id is None:
        global_tpl_id = project_model.selected_template_id or ""
        if global_tpl_id and tm and not tm.get_template(global_tpl_id):
            global_tpl_id = ""
    if global_motion_id is None:
        global_motion_id = project_model.selected_motion_id or ""
        if global_motion_id and tm and not tm.get_motion(global_motion_id):
            global_motion_id = ""
    if enable_end_frame is None:
        if project_model.enable_end_frame is not None:
            enable_end_frame = bool(project_model.enable_end_frame)
        else:
            enable_end_frame = bool(getattr(cm, "enable_end_frame", False)) if cm else False
    if short_name is None:
        short_name = project_short_name(project_model, project_path)
    if global_voice is None:
        global_voice = str(getattr(project_model, "selected_voice", "") or "").strip()
    else:
        global_voice = str(global_voice or "").strip()
    if global_voice_style is None:
        global_voice_style = str(getattr(project_model, "selected_voice_style", "") or "").strip()
    else:
        global_voice_style = str(global_voice_style or "").strip()

    videos_dir = project_path / "downloads" / "videos"

    from models.project_model import ProjectModel

    # 1. Check prompt template selection (allow if all pending segments already carry valid per-segment template_id)
    if not global_tpl_id:
        existing_vid_names: set[str] = set()
        if videos_dir.is_dir():
            try:
                for entry in videos_dir.iterdir():
                    if entry.is_file() and entry.stat().st_size > 0:
                        existing_vid_names.add(entry.name.lower())
            except OSError:
                pass
        has_pending_without_tpl = False
        for idx, seg in enumerate(segments):
            if ProjectModel.is_segment_completed_on_disk(seg, idx, existing_vid_names):
                continue
            seg_tpl_id = seg.get("template_id", "") if isinstance(seg, dict) else ""
            if not seg_tpl_id or (tm and not tm.get_template(seg_tpl_id)):
                has_pending_without_tpl = True
                break
        if has_pending_without_tpl:
            return {"batches": [], "skipped": 0, "error": "导出失败：请先选择提示词模板！"}

    all_imgs_cache = list_project_images(project_path)
    if resolve_images:
        for idx, seg in enumerate(segments):
            name = resolve_image_name(idx, seg, all_imgs_cache)
            if name:
                seg["image_name"] = name

    # 2. Check image material association for all segments
    missing_image_rows = [
        idx + 1
        for idx, seg in enumerate(segments)
        if not seg.get("image_name") and not ProjectModel.get_segment_reference_images(seg)
    ]
    if missing_image_rows:
        if len(missing_image_rows) == len(segments):
            return {"batches": [], "skipped": 0, "error": "导出失败：句段尚未关联图片素材，请先选择关联图片素材！"}
        rows_str = "、".join([f"第 {r} 句" for r in missing_image_rows[:5]])
        if len(missing_image_rows) > 5:
            rows_str += f" 等 {len(missing_image_rows)} 句"
        return {"batches": [], "skipped": 0, "error": f"导出失败：{rows_str} 尚未关联图片素材，请先选择关联图片素材！"}

    all_tasks = []
    skipped_copied_count = 0
    project_id_str = getattr(project_model, "project_id", "") or project_path.name
    downloads_dir = project_path / "downloads"

    default_mode = getattr(cm, "default_generation_mode", "VIDEO_FRAMES") if cm else "VIDEO_FRAMES"
    default_aspect = getattr(cm, "default_aspect_ratio", "9:16") if cm else "9:16"
    default_model = getattr(cm, "default_video_model", ConfigManager.DEFAULT_VIDEO_MODEL) if cm else ConfigManager.DEFAULT_VIDEO_MODEL
    task_interval = getattr(cm, "task_interval", 5) if cm else 5
    use_fixed_wait = bool(getattr(cm, "use_fixed_wait_interval", False)) if cm else False
    fixed_wait_interval = max(1, min(600, int(getattr(cm, "fixed_wait_interval", 20) or 20))) if cm else 20

    for idx, seg in enumerate(segments):
        # 严格依据本地磁盘是否存在已完成的 mp4 视频文件作为跳过标准
        seg_key = ProjectModel.get_segment_key(seg, idx)
        rep_count = ProjectModel.get_segment_repeat_count(seg)
        final_path_obj = (videos_dir / f"{seg_key}.mp4").resolve()
        if final_path_obj.exists() and final_path_obj.stat().st_size > 0:
            seg["copied"] = True
            seg["completed"] = True
            if copied_rows is not None:
                copied_rows.add(idx)
            skipped_copied_count += 1
            continue

        if rep_count <= 1:
            pending_copies = [(0, seg_key, final_path_obj)]
        else:
            pending_copies = []
            for r_idx in range(rep_count):
                rep_key = f"{seg_key}-{ProjectModel.repeat_suffix_for_index(r_idx)}"
                rep_path_obj = (videos_dir / f"{rep_key}.mp4").resolve()
                if not (rep_path_obj.exists() and rep_path_obj.stat().st_size > 0):
                    pending_copies.append((r_idx, rep_key, rep_path_obj))
            if not pending_copies:
                seg["copied"] = True
                seg["completed"] = True
                if copied_rows is not None:
                    copied_rows.add(idx)
                skipped_copied_count += 1
                continue

        seg["copied"] = False
        seg["completed"] = False
        if copied_rows is not None:
            copied_rows.discard(idx)

        text = TextProcessor.remove_punctuation(seg.get("text", ""))
        seg["text"] = text

        # Generate final prompt resolving segment override or global fallback + optional rework_constraints
        tpl = tm.get_template(seg.get("template_id", "") or global_tpl_id) if tm else None
        motion = tm.get_motion(seg.get("motion_id", "") or global_motion_id) if tm else None
        template_content = tpl["content"] if tpl else "{spanish_text}"
        motion_content = motion["content"] if motion else ""
        final_prompt = compose_segment_final_prompt(seg, template_content, motion_content, text)

        image_name = seg.get("image_name", "")
        if seg.get("mode_overridden") and seg.get("mode") in ("VIDEO_FRAMES", "VIDEO_REFERENCES"):
            mode = seg.get("mode")
        elif global_voice:
            # Google Flow 仅在素材模式 (Ingredients / VIDEO_REFERENCES) 下支持添加语音
            mode = "VIDEO_REFERENCES"
        else:
            mode = default_mode
        is_edge = (idx == 0 or idx == len(segments) - 1)
        if cm:
            duration = cm.get_duration_for_length(len(text), is_edge=is_edge, model=default_model)
            seg["duration"] = duration
        else:
            duration = seg.get("duration", 6)

        local_image_path = str((downloads_dir / image_name).resolve()) if image_name else ""
        eff_res = ConfigManager.resolve_segment_resolution(seg, idx, project_model=project_model, config_manager=cm)
        res_code = ConfigManager.to_flow_resolution_code(eff_res)

        end_name_resolved = ""
        end_path_resolved = ""
        if enable_end_frame:
            end_name = (seg.get("end_image_name") or "").strip()
            cand = downloads_dir / end_name if end_name else None
            if cand is not None and cand.is_file():
                end_name_resolved = end_name
                end_path_resolved = str(cand.resolve())

        ref_names_resolved = []
        ref_objs_resolved = []
        eff_mode_for_refs = "VIDEO_FRAMES" if end_path_resolved else mode
        if eff_mode_for_refs == "VIDEO_REFERENCES":
            ref_names_resolved, ref_objs_resolved = resolve_reference_images(seg, all_imgs_cache, downloads_dir)

        for r_idx, copy_key, copy_path_obj in pending_copies:
            task_dict = {
                "project_id": project_id_str,
                "project_short": short_name,
                "segment_index": idx + 1,
                "segment_no": copy_key,
                "prompt": final_prompt,
                "single_prompt": True,
                "mode": eff_mode_for_refs,
                "aspect_ratio": default_aspect,
                "model": default_model,
                "resolution": res_code,
                "interval": task_interval,
                "use_fixed_wait": use_fixed_wait,
                "fixed_wait_interval": fixed_wait_interval,
                "image_name": image_name,
                "local_image_path": local_image_path,
                "duration": duration,
                "download_path": str(copy_path_obj),
                "_raw_duration": duration,
                "_original_index": idx,
                "_repeat_index": r_idx,
                "_repeat_total": rep_count,
                "_text_len": len(text),
                "_mode_overridden": bool(seg.get("mode_overridden")),
                "_resolution_label": eff_res,
            }
            if global_voice:
                task_dict["voice_name"] = global_voice
                if global_voice_style:
                    task_dict["voice_style"] = global_voice_style
            if end_path_resolved:
                task_dict["end_image_name"] = end_name_resolved
                task_dict["end_local_image_path"] = end_path_resolved
            if eff_mode_for_refs == "VIDEO_REFERENCES" and ref_objs_resolved:
                task_dict["reference_images"] = [dict(ro) for ro in ref_objs_resolved]
                task_dict["image_name"] = ref_names_resolved[0]
                task_dict["local_image_path"] = ref_objs_resolved[0]["local_image_path"]
            all_tasks.append(task_dict)

    if not all_tasks:
        if skipped_copied_count > 0:
            return {"batches": [], "skipped": skipped_copied_count, "level": "info", "error": (
                f"所有 {skipped_copied_count} 个分句均已手动复制/生成过（已变绿标结）。\n"
                "已自动排除这些片段，没有需要新导出的任务！\n\n"
                "💡 如需重新导出，请在表格中双击对应句子的【秒数】列取消已完成标绿即可。")}
        return {"batches": [], "skipped": 0, "error": "当前项目没有可导出的有效分句。"}

    # Partition tasks using 0/1 Knapsack optimal subset packing to maximize points utilization per batch
    batches = []
    max_batch_points = cm.max_batch_points if cm else 50

    def get_task_points(task):
        dur = task.get("duration", task.get("_raw_duration", 6))
        m = task.get("model")
        res = task.get("resolution") or task.get("_resolution_label")
        if cm:
            return cm.get_points_for_duration(dur, model=m, resolution=res)
        if ConfigManager.is_free_video_model(m):
            return 0
        if ConfigManager.is_veo_3_1_lite_ultra_model(m):
            return 5
        if ConfigManager.is_veo_3_1_lite_model(m):
            return 10
        try:
            d_int = max(3, min(15, int(round(float(dur)))))
        except (TypeError, ValueError):
            d_int = 6
        if ConfigManager.is_360p_resolution(res):
            return _OMNI_1_2_FALLBACK_POINTS_360P.get(d_int, d_int if d_int <= 10 else 10 + (d_int - 10) * 2)
        return _OMNI_1_2_FALLBACK_POINTS.get(d_int, d_int * 3 if d_int <= 10 else 30 + (d_int - 10) * 6)

    paid_tasks = [t for t in all_tasks if get_task_points(t) > 0]
    free_tasks = [t for t in all_tasks if get_task_points(t) <= 0]

    remaining = list(paid_tasks)
    while remaining:
        picked = pack_optimal_subset(
            remaining,
            get_task_points,
            max_batch_points,
            order_key_fn=lambda t: t["_original_index"],
        )
        if not picked:
            # 单个分镜积分超过单批上限，按最大优先单独成批
            remaining.sort(key=lambda t: (-get_task_points(t), t["_original_index"]))
            picked = [remaining[0]]
        picked_ids = {id(t) for t in picked}
        remaining = [t for t in remaining if id(t) not in picked_ids]
        batches.append(picked)

    if free_tasks:
        max_sub = int(getattr(cm, "max_subtasks_per_batch", 10) or 0) if cm else 10
        free_chunk = max_sub if max_sub > 0 else 10
        for start_i in range(0, len(free_tasks), free_chunk):
            batches.append(free_tasks[start_i:start_i + free_chunk])

    # Sort tasks within each batch by their original chronological index + repeat order
    for batch in batches:
        batch.sort(key=lambda t: (t["_original_index"], t.get("_repeat_index", 0)))
    batches.sort(key=lambda b: (b[0]["_original_index"], b[0].get("_repeat_index", 0)) if b else (0, 0))
    for batch_idx, batch in enumerate(batches):
        for t in batch:
            t["batch_no"] = batch_idx + 1

    return {"batches": batches, "skipped": skipped_copied_count, "error": ""}


def _same_path(p1, p2) -> bool:
    if not p1 or not p2:
        return False
    try:
        import os
        return os.path.normcase(str(Path(p1).resolve())) == os.path.normcase(str(Path(p2).resolve()))
    except Exception:
        return str(p1) == str(p2)


def collect_workspace_all_tasks_json(
    project_items,
    template_manager,
    config_manager,
    open_project=None,
    fallback_tpl_id="",
    fallback_motion_id="",
    save_fallback_on_missing=False,
) -> dict:
    """
    收集当前项目管理页面下所有待导出项目的所有未完成分句任务，按项目列表顺序与分句时间顺序合并为一个列表。
    每个项目复用 compute_project_batches()，严格保持与单项目导出一致的路径、时长、首尾帧与去重逻辑。
    """
    tasks = []
    ready_projects = 0
    completed_projects = 0
    skipped_segments = 0
    missing_template_projects = []
    other_error_projects = []

    for path, label in (project_items or []):
        if not path:
            continue
        p_obj = Path(path)
        try:
            model = ProjectModel(p_obj)
            kwargs = {}
            if open_project and _same_path(open_project[0], p_obj):
                kwargs.update(open_project[1] or {})

            if "global_tpl_id" not in kwargs or not kwargs.get("global_tpl_id"):
                if not model.selected_template_id and fallback_tpl_id:
                    kwargs["global_tpl_id"] = fallback_tpl_id
                    if save_fallback_on_missing:
                        model.selected_template_id = fallback_tpl_id
            if "global_motion_id" not in kwargs or not kwargs.get("global_motion_id"):
                if not model.selected_motion_id and fallback_motion_id:
                    kwargs["global_motion_id"] = fallback_motion_id
                    if save_fallback_on_missing:
                        model.selected_motion_id = fallback_motion_id

            res = compute_project_batches(model, p_obj, template_manager, config_manager, **kwargs)
            try:
                model.save()
            except Exception:
                pass
        except Exception as e:
            other_error_projects.append((str(path), label or p_obj.name, f"读取失败：{e}"))
            continue

        err = res.get("error", "")
        if err:
            if res.get("level") == "info":
                completed_projects += 1
                skipped_segments += int(res.get("skipped", 0) or 0)
            elif "提示词模板" in err:
                missing_template_projects.append((str(path), label or p_obj.name, err))
            else:
                other_error_projects.append((str(path), label or p_obj.name, err))
            continue

        proj_tasks = [t for batch in (res.get("batches") or []) for t in batch]
        proj_tasks.sort(key=lambda t: (t.get("_original_index", 0), t.get("_repeat_index", 0)))
        for item in proj_tasks:
            c_item = {k: v for k, v in item.items() if not k.startswith("_")}
            c_item["single_prompt"] = True
            if "_raw_duration" in item:
                c_item["duration"] = item["_raw_duration"]
            tasks.append(c_item)
        ready_projects += 1
        skipped_segments += int(res.get("skipped", 0) or 0)

    return {
        "tasks": tasks,
        "ready_projects": ready_projects,
        "completed_projects": completed_projects,
        "skipped_segments": skipped_segments,
        "missing_template_projects": missing_template_projects,
        "other_error_projects": other_error_projects,
    }


class ProjectBatchPlannerThread(QThread):
    """后台线程：对多个项目执行拆批。结果: finished_signal(list[(path, label, result_dict)])"""
    finished_signal = pyqtSignal(list)
    progress_signal = pyqtSignal(int, int, str)

    def __init__(self, items, template_manager, config_manager, open_project=None, parent=None):
        """
        items: [(project_path, label), ...]
        open_project: (project_path, overrides_dict) —— 当前在项目管理中打开的项目，
                      用界面上的实时选择（统一模板 / 运镜 / 尾帧开关）覆盖磁盘上的值。
        """
        super().__init__(parent)
        self.items = list(items)
        self.tm = template_manager
        self.cm = config_manager
        self.open_project = open_project

    def run(self):
        out = []
        total = len(self.items)
        for n, (path, label) in enumerate(self.items, start=1):
            if self.isInterruptionRequested():
                break
            self.progress_signal.emit(n, total, label)
            try:
                model = ProjectModel(Path(path))
                kwargs = {}
                if self.open_project and str(self.open_project[0]) == str(path):
                    kwargs = dict(self.open_project[1] or {})
                res = compute_project_batches(model, path, self.tm, self.cm, **kwargs)
            except Exception as e:
                res = {"batches": [], "skipped": 0, "error": f"拆批异常：{e}"}
            out.append((str(path), label, res))
        self.finished_signal.emit(out)
