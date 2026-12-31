# -*- coding: utf-8 -*-
"""
models/duet_merge_model.py — 合拍编排项目模型与智能均衡分配引擎。

核心能力：
  1. 管理合拍任务清单（按用户输入标题数量决定输出视频数，支持从 Excel/表格两列/三列一键粘贴：`标题 | 电话 | 备注/文件名`）；
  2. 为每条合拍任务持久化：匹配的原视频、分配的一个或多个当日人物视频（单片内绝不重复）、选用的 48 套合拍模板、
     标题卡片（QPainter 预设 / AI HTML-SVG 创新 / 外部 PNG）+ 标题结束秒数、电话卡片 + 30 秒起始（短片自适应）与画面偏移微调；
  3. 提供本地一键智能配对与负载均衡算法（亦可由 AGY CLI AI 通过 MCP 深度语义配对并覆写）。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

from models.duet_person_model import today_date_str
from models.duet_viral_library import DuetViralLibraryModel
from services.duet_card_renderer import list_card_preset_names
from services.duet_engine import (
    find_template_by_name,
    load_all_templates,
    resolve_phone_start_sec,
    template_person_slot_count,
)
from services.reels_card_helper import _tokenize_spoken, compute_title_card_end_sec


def parse_pasted_title_phone_rows(raw_text: str) -> list[dict[str, str]]:
    """
    解析用户粘贴的批量任务清单（支持 Tab / `|` / 逗号分隔，或单列纯标题）：
      - 列 1：标题文案（必填）
      - 列 2：电话号码（可选）
      - 列 3：备注或自定义文件名（可选）
    自动忽略常见表头行（如“标题	电话”）。
    """
    rows: list[dict[str, str]] = []
    for raw_line in str(raw_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "\t" in line:
            parts = [p.strip() for p in line.split("\t")]
        elif "|" in line or "｜" in line:
            parts = [p.strip() for p in re.split(r"[|｜]", line)]
        else:
            parts = [line]

        title = parts[0].strip('"\' ') if len(parts) > 0 else ""
        phone = parts[1].strip('"\' ') if len(parts) > 1 else ""
        notes = parts[2].strip('"\' ') if len(parts) > 2 else ""
        if not title:
            continue
        # Skip header row
        if title.lower() in ("标题", "标题文案", "title", "文案") and phone.lower() in ("", "电话", "电话号码", "phone", "号码"):
            continue
        rows.append({"title_text": title, "phone_number": phone, "notes": notes})
    return rows


def _sanitize_output_stem(raw: str, fallback: str = "duet") -> str:
    clean = re.sub(r'[<>:"/\\|?*\r\n\t]+', "_", str(raw or "").strip())
    clean = re.sub(r"\s+", "_", clean).strip(" ._")
    return clean[:50] or fallback


class DuetMergeProjectModel:
    """管理合拍编排项目（按日或自定义项目持久化在 `<duet_workspace_dir>/merge_projects/`）。"""

    def __init__(self, workspace_root: str | Path, config_manager=None):
        self.workspace_root = Path(str(workspace_root))
        self.cm = config_manager
        self.projects_dir = self.workspace_root / "merge_projects"
        self.user_templates_path = self.workspace_root / "user_templates.json"
        self.user_card_presets_path = self.workspace_root / "user_card_presets.json"
        self.cards_cache_dir = self.workspace_root / "cards_cache"
        self.ensure_initialized()

    def set_workspace_root(self, workspace_root: str | Path) -> None:
        self.workspace_root = Path(str(workspace_root))
        self.projects_dir = self.workspace_root / "merge_projects"
        self.user_templates_path = self.workspace_root / "user_templates.json"
        self.user_card_presets_path = self.workspace_root / "user_card_presets.json"
        self.cards_cache_dir = self.workspace_root / "cards_cache"
        self.ensure_initialized()

    def ensure_initialized(self) -> None:
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self.cards_cache_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _write_json(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.replace(tmp, path)
        except OSError:
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.unlink(missing_ok=True)

    def _project_file(self, date_str: str | None = None) -> Path:
        ds = str(date_str or today_date_str()).strip()
        return self.projects_dir / f"duet_{ds}.json"

    def list_project_dates(self) -> list[str]:
        dates = {today_date_str()}
        if self.projects_dir.is_dir():
            for f in self.projects_dir.glob("duet_*.json"):
                m = re.match(r"^duet_(\d{4}-\d{2}-\d{2})\.json$", f.name)
                if m:
                    dates.add(m.group(1))
        return sorted(dates, reverse=True)

    def default_output_dir(self, date_str: str | None = None) -> Path:
        ds = str(date_str or today_date_str()).strip()
        return self.workspace_root / "exports" / ds

    def load_project(self, date_str: str | None = None) -> dict[str, Any]:
        ds = str(date_str or today_date_str()).strip()
        pf = self._project_file(ds)
        default_loop = getattr(self.cm, "duet_loop_mode", "pingpong") if self.cm else "pingpong"
        default_short_phone = getattr(self.cm, "duet_short_phone_rule", "adaptive_55") if self.cm else "adaptive_55"
        proj: dict[str, Any] = {
            "project_id": f"duet_{ds}",
            "date": ds,
            "person_date": ds,
            "aspect_ratio": "9:16",
            "out_w": 1080,
            "out_h": 1920,
            "loop_mode": default_loop,
            "short_phone_rule": default_short_phone,
            "encoder": "auto",
            "quality": 21,
            "concurrency": 2,
            "global_speed": 1.0,
            "max_3min": False,
            "volume": 1.0,
            "output_dir": str(self.default_output_dir(ds)),
            "tasks": [],
        }
        if pf.is_file():
            try:
                raw = json.loads(pf.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    proj.update(raw)
                    if not isinstance(proj.get("tasks"), list):
                        proj["tasks"] = []
            except Exception:
                pass
        return proj

    def save_project(self, proj: dict[str, Any], date_str: str | None = None) -> dict[str, Any]:
        ds = str(date_str or proj.get("date") or today_date_str()).strip()
        proj["date"] = ds
        proj["project_id"] = f"duet_{ds}"
        proj["updated_at"] = time.time()
        for i, t in enumerate(proj.get("tasks") or []):
            if isinstance(t, dict):
                t["index"] = i + 1
        self._write_json(self._project_file(ds), proj)
        return proj

    def make_empty_task(
        self,
        title_text: str,
        phone_number: str = "",
        *,
        notes: str = "",
        index: int = 1,
    ) -> dict[str, Any]:
        short_stem = _sanitize_output_stem(title_text[:18], f"duet_{index:02d}")
        return {
            "task_id": f"dm_{uuid.uuid4().hex[:8]}",
            "index": index,
            "title_text": str(title_text or "").strip(),
            "phone_number": str(phone_number or "").strip(),
            "output_name": f"{index:02d}_{short_stem}",
            "notes": str(notes or "").strip(),
            "viral_video_id": "",
            "viral_video_path": "",
            "viral_filename": "",
            "viral_duration": 0.0,
            "template_name": "常用·上1 / 下1",
            "person_videos": [],  # [{"person_id", "name", "video_path"}]
            "title_card_mode": "qpainter",  # "qpainter" | "html" | "image" | "none"
            "title_card_preset": "黄金强光贴纸 (El Resplandor Dorado)",
            "title_card_cfg": {},
            "title_card_html": "",
            "title_card_png": "",
            "title_end_sec": None,  # None -> auto align via opening words
            "phone_card_mode": "qpainter" if str(phone_number or "").strip() else "none",
            "phone_card_preset": "官方生态分层 (Ecosistema WhatsApp)",
            "phone_card_cfg": {},
            "phone_card_html": "",
            "phone_card_png": "",
            "phone_start_sec": 30.0,
            "adj": {},
            "match_reason": "",
            "status": "draft",
            "output_path": "",
            "error": "",
        }

    def add_tasks_from_rows(
        self,
        rows: list[dict[str, str]],
        *,
        date_str: str | None = None,
        replace: bool = False,
    ) -> dict[str, Any]:
        ds = str(date_str or today_date_str()).strip()
        proj = self.load_project(ds)
        if replace:
            proj["tasks"] = []
        base_idx = len(proj["tasks"])
        for offset, r in enumerate(rows or []):
            title = str(r.get("title_text") or "").strip()
            if not title:
                continue
            t = self.make_empty_task(
                title,
                str(r.get("phone_number") or "").strip(),
                notes=str(r.get("notes") or "").strip(),
                index=base_idx + offset + 1,
            )
            proj["tasks"].append(t)
        return self.save_project(proj, ds)

    def auto_plan_tasks_local(
        self,
        viral_lib: DuetViralLibraryModel,
        ready_persons: list[dict[str, Any]],
        *,
        date_str: str | None = None,
        only_unplanned: bool = False,
    ) -> dict[str, Any]:
        """
        本地一键智能配对与均衡分配：
          1. 根据标题文案对原视频库前 20 秒转写做词元重合度匹配（同分优先选历史使用次数更少的原视频）；
          2. 直接调用 `reels_card_helper.compute_title_card_end_sec()` 基于逐词时间戳算出标题精准结束秒数；
          3. 在当日人物池中均衡轮换分配（并混搭单人/双人/斜线/画中画模板），严格保证单片内不出现同一人物、
             同原片复用时换不同模板与不同人物；
          4. 为每条任务轮换精选标题卡片预设与电话卡片预设。
        """
        ds = str(date_str or today_date_str()).strip()
        proj = self.load_project(ds)
        tasks = proj.get("tasks") or []
        if not tasks:
            return {"ok": False, "planned": 0, "message": "当前暂无标题任务，请先添加或粘贴标题与电话清单。"}

        virals = viral_lib.list_videos() if viral_lib.is_configured() else []
        templates = load_all_templates(self.user_templates_path)

        # Curated diverse template pools by slot count
        one_person_tpls = [
            t["name"] for t in templates
            if template_person_slot_count(t) == 1
            and any(k in t["name"] for k in ("上1 / 下1", "斜线分屏（左低右高·主上人下", "斜线分屏（左高右低·主上人下", "上2/3 / 下1/3", "画中画·全屏背景 + 单小窗", "左1 / 右1"))
        ] or [t["name"] for t in templates if template_person_slot_count(t) == 1] or ["常用·上1 / 下1"]

        two_person_tpls = [
            t["name"] for t in templates
            if template_person_slot_count(t) == 2
            and any(k in t["name"] for k in ("上1 / 下2", "纵向三等分", "双小窗", "上2 / 下1"))
        ] or [t["name"] for t in templates if template_person_slot_count(t) == 2]

        title_presets = list_card_preset_names("title", self.user_card_presets_path)[:16] or ["黄金强光贴纸 (El Resplandor Dorado)"]
        phone_presets = list_card_preset_names("phone", self.user_card_presets_path)[:10] or ["官方生态分层 (Ecosistema WhatsApp)"]

        person_usage: dict[str, int] = {p["person_id"]: 0 for p in ready_persons}
        viral_session_usage: dict[str, int] = {}
        viral_used_combos: dict[str, set[tuple[str, ...]]] = {}
        planned_cnt = 0
        warnings: list[str] = []

        for idx, t in enumerate(tasks):
            if only_unplanned and t.get("viral_video_path") and t.get("person_videos"):
                continue

            title_txt = str(t.get("title_text") or "").strip()
            t_tokens = set(_tokenize_spoken(title_txt))

            # 1) Match viral video
            matched_v: dict[str, Any] | None = None
            best_score = -1.0
            if virals:
                for v in virals:
                    hay_txt = f"{v.get('title_summary') or ''} {v.get('opening_transcript') or ''} {v.get('filename') or ''}"
                    v_tokens = set(_tokenize_spoken(hay_txt))
                    overlap = (len(t_tokens & v_tokens) / float(max(1, len(t_tokens)))) if t_tokens else 0.0
                    # Penalize repeated usage in this batch to diversify
                    used_now = viral_session_usage.get(v["video_id"], 0)
                    total_used = int(v.get("use_count") or 0) + used_now * 2
                    score = overlap - total_used * 0.04
                    if score > best_score:
                        best_score = score
                        matched_v = v

            if matched_v is not None:
                v_full = viral_lib.get_video(matched_v["video_id"]) or matched_v
                t["viral_video_id"] = v_full["video_id"]
                t["viral_video_path"] = v_full["abs_path"]
                t["viral_filename"] = v_full["filename"]
                t["viral_duration"] = float(v_full.get("duration") or 0.0)
                viral_session_usage[v_full["video_id"]] = viral_session_usage.get(v_full["video_id"], 0) + 1

                # Compute exact title_end_sec from cached opening word timestamps
                end_sec, src_kind = compute_title_card_end_sec(
                    title_txt,
                    merged_words=v_full.get("opening_words") or [],
                    video_duration=t["viral_duration"],
                    fallback_sec=min(6.5, max(2.5, t["viral_duration"] * 0.18)) if t["viral_duration"] > 0 else 6.0,
                )
                t["title_end_sec"] = round(float(end_sec), 2)
                t["match_reason"] = f"匹配原视频 {v_full['filename']}（标题对齐来源: {src_kind}, 结束 {t['title_end_sec']}s）"
            else:
                warnings.append(f"第 {idx + 1} 条「{title_txt[:20]}」：原视频库为空，待手动选择原视频。")

            # 2) Pick template (mix 1-person and 2-person when >=2 persons available to prevent repetition)
            use_two = (len(ready_persons) >= 2 and bool(two_person_tpls) and (idx % 3 == 2))
            tpl_pool = two_person_tpls if use_two else one_person_tpls
            chosen_tpl_name = tpl_pool[idx % len(tpl_pool)]
            tpl_obj = find_template_by_name(chosen_tpl_name, templates)
            slots_needed = max(1, template_person_slot_count(tpl_obj)) if tpl_obj else 1
            if slots_needed > len(ready_persons):
                chosen_tpl_name = one_person_tpls[idx % len(one_person_tpls)]
                slots_needed = min(1, len(ready_persons))
            t["template_name"] = chosen_tpl_name

            # 3) Balanced non-repeating person assignment
            if ready_persons and slots_needed > 0:
                sorted_p = sorted(ready_persons, key=lambda p: (person_usage.get(p["person_id"], 0), p["name"]))
                picked_p: list[dict[str, Any]] = []
                vid_key = t.get("viral_video_id") or ""
                used_set = viral_used_combos.setdefault(vid_key, set())
                for cand in sorted_p:
                    if len(picked_p) >= slots_needed:
                        break
                    if any(x["person_id"] == cand["person_id"] for x in picked_p):
                        continue
                    picked_p.append(cand)
                combo_sig = tuple(sorted(p["person_id"] for p in picked_p))
                if vid_key and combo_sig in used_set and len(sorted_p) > slots_needed:
                    # Shift by 1 to avoid identical viral+person pair
                    alt = sorted_p[1 : 1 + slots_needed]
                    if len(alt) == slots_needed:
                        picked_p = alt
                        combo_sig = tuple(sorted(p["person_id"] for p in picked_p))
                if vid_key:
                    used_set.add(combo_sig)
                for p in picked_p:
                    person_usage[p["person_id"]] = person_usage.get(p["person_id"], 0) + 1
                t["person_videos"] = [
                    {"person_id": p["person_id"], "name": p["name"], "video_path": p["video_path"]}
                    for p in picked_p
                ]
            else:
                warnings.append(f"第 {idx + 1} 条：当日人物视频池为空，请先在环节二生成或引入人物视频。")

            # 4) Assign diverse title & phone card presets + adaptive phone start
            if not t.get("title_card_png") and t.get("title_card_mode") != "html":
                t["title_card_mode"] = "qpainter"
                t["title_card_preset"] = title_presets[idx % len(title_presets)]
            if str(t.get("phone_number") or "").strip():
                if not t.get("phone_card_png") and t.get("phone_card_mode") != "html":
                    t["phone_card_mode"] = "qpainter"
                    t["phone_card_preset"] = phone_presets[idx % len(phone_presets)]
                p_start = resolve_phone_start_sec(
                    float(t.get("viral_duration") or 0.0),
                    base_start=30.0,
                    short_rule=str(proj.get("short_phone_rule") or "adaptive_55"),
                )
                t["phone_start_sec"] = p_start
            else:
                t["phone_card_mode"] = "none"

            t["status"] = "planned" if (t.get("viral_video_path") and t.get("person_videos")) else "draft"
            planned_cnt += 1

        self.save_project(proj, ds)
        return {
            "ok": True,
            "date": ds,
            "planned": planned_cnt,
            "person_distribution": {
                next((p["name"] for p in ready_persons if p["person_id"] == pid), pid): cnt
                for pid, cnt in person_usage.items()
            },
            "warnings": warnings,
        }
