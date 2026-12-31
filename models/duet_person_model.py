# -*- coding: utf-8 -*-
"""
models/duet_person_model.py — 合拍「人物图片任务库（按天隔离）」与「人物反应预设库」数据模型。

核心规范：
  1. 按天建夹子（`YYYY-MM-DD`）：每天的人物任务独立存放，默认仅识别当天的人物库；
     支持从历史日期一键复制/引入到今日（同步图片、配置与已生成视频）。
  2. 每个图片即一条人物反应任务：支持自定义命名（未修改默认 `01`, `02`, `03`… 连续递增）、
     单条或统一设置 Flow 模型（默认 `omni_1_2_flash`，可选 `veo_3_1_lite` / `veo_3_1_lite_ultra` /
     `veo_3_1_lite_low_priority` 0积分）、分辨率（默认 `720p`，可选 `360p`）、时长（默认 8s）、
     画幅比例（默认 `9:16` / 可选 `16:9`）、首尾同图闭环开关、反应预设与自定义描述词。
  3. 下载路径默认复用浏览器默认下载目录下的 `合拍/<YYYY-MM-DD>/<任务名>.mp4`，
     无需像项目管理那样建 Flow/<任务名>/01.mp4 多层子夹。
"""
from __future__ import annotations

import copy
import datetime
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from models.config_manager import ConfigManager
from services.duet_engine import probe_info

PERSON_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
PERSON_VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv"}

DEFAULT_REACTION_PRESETS: list[dict[str, Any]] = [
    {
        "id": "rx_shock_awe",
        "name": "震撼屏息·微张嘴抬头反应",
        "category": "强烈震撼",
        "description": "适合神迹、惊人反转或不可思议的爆帖原片；人物静默观看、眼神聚焦、微微倒吸气并震撼摇头。",
        "prompt": (
            "Static handheld medium close-up of the person quietly watching a video off-screen. "
            "Natural realistic reaction: eyes widen in genuine astonishment, eyebrows lift, mouth opens slightly in silent awe, "
            "subtle slow nod and brief hand raised near chest or chin, then settles back into focused listening. "
            "Strictly silent reaction, closed or gently parted lips, NO speaking, NO talking, NO lip-syncing. "
            "Keep exact face, hair, clothing and background consistent, natural authentic lighting, raw smartphone realism."
        ),
    },
    {
        "id": "rx_moved_tears",
        "name": "感动共情·眼眶微湿点头",
        "category": "情感感动",
        "description": "适合感人见证、家庭温暖、祈祷回应类原片；表情柔和深情、轻按胸口缓慢点头。",
        "prompt": (
            "Static medium close-up of the person deeply moved while quietly watching a touching video off-screen. "
            "Warm empathetic micro-expressions: eyes soften and glisten subtly, gentle heartfelt nod, one hand lightly resting over heart, "
            "breathing calmly with a tender bittersweet smile. Strictly silent reaction, NO talking, NO speaking, lips stay relaxed and closed. "
            "Exact same face, outfit and room lighting, candid documentary realism, smooth steady camera."
        ),
    },
    {
        "id": "rx_curious_nod",
        "name": "专注倾听·赞同微笑点头",
        "category": "认同赞同",
        "description": "适合干货金句、正能量忠告、日常实用建议类原片；自然专注倾听、频频认同点头与温和微笑。",
        "prompt": (
            "Static medium close-up of the person attentively watching something interesting off-screen. "
            "Subtle authentic reactions: slight lean forward, attentive eye contact toward screen, eyebrows raise in realization, "
            "warm approving smile and calm rhythmic nodding in agreement. Strictly silent viewing, NO speaking or mouthing words. "
            "Preserve exact facial identity, clothes and background with natural ambient lighting and realistic skin texture."
        ),
    },
    {
        "id": "rx_disbelief_headshake",
        "name": "惊愕挑眉·难以置信轻摇头",
        "category": "反转质疑",
        "description": "适合猎奇事件、荒唐瞬间或争议爆料原片；先皱眉挑眉，随后难以置信地轻摇头。",
        "prompt": (
            "Static medium close-up of the person watching an unbelievable clip off-screen. "
            "Realistic candid reaction progression: furrowed brow and squinted curiosity, then sudden raised eyebrows in disbelief, "
            "slow incredulous head shake and subtle smirk while keeping eyes locked toward screen. "
            "Completely silent reaction, NO talking, NO speaking. Consistent identity, wardrobe, and natural indoor lighting."
        ),
    },
    {
        "id": "rx_joy_applause",
        "name": "惊喜开心·灿烂微笑轻鼓掌",
        "category": "喜悦振奋",
        "description": "适合逆袭成功、好消息降临、温暖奇迹结局原片；由专注转为惊喜大笑并轻拍手鼓掌。",
        "prompt": (
            "Static medium close-up of the person watching a joyful moment off-screen. "
            "Genuine uplifting reaction: eyes light up, warm radiant smile blossoms naturally, gentle celebratory nod and quiet clapping of hands, "
            "relaxed shoulders showing sincere happiness. Strictly silent reaction, NO talking, NO shouting. "
            "Keep exact face, clothing and setting intact, natural realistic camera."
        ),
    },
    {
        "id": "rx_deep_thought",
        "name": "凝神思考·托腮沉思微颔首",
        "category": "深度共鸣",
        "description": "适合哲理反思、人生醒悟、祈祷静思类原片；轻托下巴专注思索，片刻后若有所悟地点头。",
        "prompt": (
            "Static medium close-up of the person thoughtfully watching a meaningful video off-screen. "
            "Calm contemplative reaction: hand gently resting under chin, steady focused gaze, subtle blink and thoughtful furrow, "
            "followed by a slow knowing nod of quiet reflection. Strictly silent, closed lips, NO talking. "
            "Preserve identical appearance, outfit and natural lighting."
        ),
    },
    {
        "id": "rx_cover_mouth_gasp",
        "name": "瞬间惊呼·抬手捂嘴瞪大眼",
        "category": "高潮爆点",
        "description": "适合突发奇观、惊险救援、视觉冲击力极强的原片；快速瞪大双眼并抬手轻捂嘴。",
        "prompt": (
            "Static medium close-up of the person reacting to a shocking moment off-screen. "
            "Immediate natural physical reaction: eyes open wide, shoulders tense slightly, hand rises naturally to cover mouth in silent astonishment, "
            "holding steady gaze before slowly lowering hand with a stunned nod. Strictly silent reaction, NO speaking or talking. "
            "Maintain exact facial features, clothing and environment in authentic handheld smartphone look."
        ),
    },
    {
        "id": "rx_pray_peace",
        "name": "虔诚祈愿·合十低眉平静微笑",
        "category": "信仰祝福",
        "description": "适合西语祈祷祝福、恩典见证、心灵疗愈类原片；平静祥和、双手轻合十于胸前并温柔颔首。",
        "prompt": (
            "Static medium close-up of the person peacefully watching an inspiring spiritual message off-screen. "
            "Serene reverent reaction: calm gentle eyes, soft grateful smile, hands gently folded near chest in quiet appreciation, "
            "slow peaceful nod with tranquil breathing. Strictly silent, closed lips, NO speaking or chanting. "
            "Keep exact person likeness, outfit and warm natural ambient lighting unchanged."
        ),
    },
]

DUET_SUPPORTED_FLOW_MODELS = [
    ("omni_1_2_flash", "Omni 1.2 Flash（默认 · 3~15秒）"),
    ("veo_3_1_lite_low_priority", "Ultra 0积分免费模型 (Veo 3.1 Lite Lower Priority · 4/6/8秒)"),
    ("veo_3_1_lite", "Veo 3.1 - Lite (普通号 · 固定8秒 · 10分)"),
    ("veo_3_1_lite_ultra", "Veo 3.1 - Lite (Ultra号 · 4/6/8秒 · 5分)"),
]


def today_date_str() -> str:
    return datetime.date.today().strftime("%Y-%m-%d")


def sanitize_task_name(raw: str, fallback: str = "01") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\r\n\t]+', "_", str(raw or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned[:64] or fallback


def clamp_duration_for_model(model: str, duration: int) -> int:
    m = ConfigManager.normalize_video_model(model, default="omni_1_2_flash")
    d = int(round(float(duration or 8)))
    if m == "veo_3_1_lite":
        return 8
    if m in ("veo_3_1_lite_ultra", "veo_3_1_lite_low_priority"):
        if d <= 5:
            return 4
        if d <= 7:
            return 6
        return 8
    return max(3, min(15, d))


def resolve_browser_download_root(config_manager=None) -> Path:
    """获取浏览器默认下载根目录（与项目管理/批量生成共享同一配置，留空默认系统 Downloads）。"""
    raw = str(getattr(config_manager, "batch_browser_download_dir", "") or "").strip() if config_manager else ""
    if raw:
        return Path(raw)
    return Path.home() / "Downloads"


class DuetPersonModel:
    """按天管理合拍人物反应图片任务与反应词预设。"""

    def __init__(self, workspace_root: str | Path, config_manager=None):
        self.workspace_root = Path(str(workspace_root))
        self.cm = config_manager
        self.person_days_root = self.workspace_root / "person_days"
        self.presets_path = self.workspace_root / "reaction_presets.json"
        self.ensure_initialized()

    def set_workspace_root(self, workspace_root: str | Path) -> None:
        self.workspace_root = Path(str(workspace_root))
        self.person_days_root = self.workspace_root / "person_days"
        self.presets_path = self.workspace_root / "reaction_presets.json"
        self.ensure_initialized()

    def ensure_initialized(self) -> None:
        self.person_days_root.mkdir(parents=True, exist_ok=True)
        if not self.presets_path.is_file():
            self._write_json(self.presets_path, {"version": 1, "presets": copy.deepcopy(DEFAULT_REACTION_PRESETS)})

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

    # ── 反应词预设 CRUD ────────────────────────────────────────────────────────

    def list_presets(self) -> list[dict[str, Any]]:
        self.ensure_initialized()
        try:
            data = json.loads(self.presets_path.read_text(encoding="utf-8"))
            items = data.get("presets") if isinstance(data, dict) else data
            if isinstance(items, list) and items:
                return [x for x in items if isinstance(x, dict)]
        except Exception:
            pass
        return copy.deepcopy(DEFAULT_REACTION_PRESETS)

    def get_preset(self, preset_id_or_name: str) -> dict[str, Any] | None:
        key = str(preset_id_or_name or "").strip()
        if not key:
            return None
        for p in self.list_presets():
            if p.get("id") == key or p.get("name") == key:
                return dict(p)
        low = key.lower()
        for p in self.list_presets():
            if low == str(p.get("name") or "").strip().lower():
                return dict(p)
        return None

    def save_preset(
        self,
        *,
        name: str,
        prompt: str,
        preset_id: str = "",
        category: str = "自定义反应",
        description: str = "",
    ) -> dict[str, Any]:
        clean_name = str(name or "").strip()
        clean_prompt = str(prompt or "").strip()
        if not clean_name:
            raise ValueError("预设名称不能为空")
        if not clean_prompt:
            raise ValueError("预设提示词内容不能为空")
        presets = self.list_presets()
        pid = str(preset_id or "").strip() or f"rx_{uuid.uuid4().hex[:8]}"
        entry = {
            "id": pid,
            "name": clean_name,
            "category": str(category or "自定义反应").strip(),
            "description": str(description or "").strip(),
            "prompt": clean_prompt,
            "updated_at": time.time(),
        }
        updated = False
        for i, p in enumerate(presets):
            if p.get("id") == pid or p.get("name") == clean_name:
                entry["id"] = p.get("id") or pid
                presets[i] = entry
                updated = True
                break
        if not updated:
            presets.append(entry)
        self._write_json(self.presets_path, {"version": 1, "presets": presets})
        return entry

    def delete_preset(self, preset_id: str) -> bool:
        presets = self.list_presets()
        kept = [p for p in presets if p.get("id") != preset_id and p.get("name") != preset_id]
        if len(kept) == len(presets):
            return False
        self._write_json(self.presets_path, {"version": 1, "presets": kept})
        return True

    # ── 按天文件夹与视频定位 ───────────────────────────────────────────────────

    def day_dir(self, date_str: str | None = None) -> Path:
        ds = str(date_str or today_date_str()).strip()
        return self.person_days_root / ds

    def day_images_dir(self, date_str: str | None = None) -> Path:
        d = self.day_dir(date_str) / "images"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def day_videos_dir(self, date_str: str | None = None) -> Path:
        """浏览器默认下载路径下的 `合拍/<YYYY-MM-DD>/`（供 Flow 插件直落）。"""
        ds = str(date_str or today_date_str()).strip()
        return resolve_browser_download_root(self.cm) / "合拍" / ds

    def day_fallback_videos_dir(self, date_str: str | None = None) -> Path:
        """工作区内备用视频目录（如手动拖入视频或跨天引入）。"""
        return self.day_dir(date_str) / "videos"

    def list_available_dates(self) -> list[str]:
        dates: set[str] = {today_date_str()}
        if self.person_days_root.is_dir():
            for d in self.person_days_root.iterdir():
                if d.is_dir() and re.match(r"^\d{4}-\d{2}-\d{2}$", d.name):
                    dates.add(d.name)
        dl_duet = resolve_browser_download_root(self.cm) / "合拍"
        if dl_duet.is_dir():
            for d in dl_duet.iterdir():
                if d.is_dir() and re.match(r"^\d{4}-\d{2}-\d{2}$", d.name):
                    dates.add(d.name)
        return sorted(dates, reverse=True)

    def _tasks_file(self, date_str: str | None = None) -> Path:
        return self.day_dir(date_str) / "tasks.json"

    def load_day_data(self, date_str: str | None = None) -> dict[str, Any]:
        ds = str(date_str or today_date_str()).strip()
        tf = self._tasks_file(ds)
        default_model = getattr(self.cm, "duet_person_default_model", "omni_1_2_flash") if self.cm else "omni_1_2_flash"
        default_res = getattr(self.cm, "duet_person_default_resolution", "720p") if self.cm else "720p"
        default_dur = int(getattr(self.cm, "duet_person_default_duration", 8) if self.cm else 8)
        default_asp = getattr(self.cm, "duet_person_default_aspect", "9:16") if self.cm else "9:16"
        data: dict[str, Any] = {
            "date": ds,
            "default_model": default_model,
            "default_resolution": default_res,
            "default_duration": default_dur,
            "default_aspect": default_asp,
            "default_preset_id": "",
            "tasks": [],
        }
        if tf.is_file():
            try:
                raw = json.loads(tf.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data.update(raw)
                    if not isinstance(data.get("tasks"), list):
                        data["tasks"] = []
            except Exception:
                pass
        # Reconcile generated video status on disk
        for t in data["tasks"]:
            if isinstance(t, dict):
                self._refresh_task_video_status(t, ds)
        return data

    def save_day_data(self, day_data: dict[str, Any], date_str: str | None = None) -> dict[str, Any]:
        ds = str(date_str or day_data.get("date") or today_date_str()).strip()
        day_data["date"] = ds
        day_data["updated_at"] = time.time()
        tf = self._tasks_file(ds)
        self._write_json(tf, day_data)
        return day_data

    def _find_generated_video_for_task(self, task: dict[str, Any], date_str: str) -> str:
        """按优先级定位该任务生成的 .mp4：显式路径 -> 浏览器下载/合拍/YYYY-MM-DD/<name>.mp4 -> 工作区 videos/ -> 浏览器下载/合拍/<name>.mp4"""
        explicit = str(task.get("video_path") or "").strip()
        if explicit and os.path.isfile(explicit):
            return str(Path(explicit).resolve())

        tname = sanitize_task_name(str(task.get("name") or ""), "01")
        search_dirs = [
            self.day_videos_dir(date_str),
            self.day_fallback_videos_dir(date_str),
            resolve_browser_download_root(self.cm) / "合拍",
        ]
        for sdir in search_dirs:
            if not sdir.is_dir():
                continue
            cand = sdir / f"{tname}.mp4"
            if cand.is_file() and cand.stat().st_size > 4096:
                return str(cand.resolve())
            # Also match Chrome uniquified names like "01 (1).mp4" (newest wins)
            matches = sorted(
                [
                    f for f in sdir.iterdir()
                    if f.is_file()
                    and f.suffix.lower() in PERSON_VIDEO_EXTS
                    and (f.stem == tname or re.match(rf"^{re.escape(tname)}\s*\(\d+\)$", f.stem))
                    and f.stat().st_size > 4096
                ],
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            )
            if matches:
                return str(matches[0].resolve())
        return ""

    def _refresh_task_video_status(self, task: dict[str, Any], date_str: str) -> None:
        vp = self._find_generated_video_for_task(task, date_str)
        if vp:
            task["video_path"] = vp
            task["gen_status"] = "done"
            if not task.get("video_duration"):
                info = probe_info(vp)
                task["video_duration"] = round(float(info.get("duration") or 0.0), 2)
                task["video_width"] = int(info.get("width") or 0)
                task["video_height"] = int(info.get("height") or 0)
        else:
            task["video_path"] = ""
            task["gen_status"] = "pending"

    def _next_default_seq_name(self, tasks: list[dict[str, Any]]) -> str:
        used = {str(t.get("name") or "").strip().lower() for t in tasks if isinstance(t, dict)}
        max_num = 0
        for t in tasks:
            nm = str(t.get("name") or "").strip()
            if nm.isdigit():
                max_num = max(max_num, int(nm))
        n = max_num + 1
        while f"{n:02d}".lower() in used:
            n += 1
        return f"{n:02d}"

    def add_image_tasks(
        self,
        image_paths: list[str | Path],
        *,
        date_str: str | None = None,
        copy_into_day: bool = True,
        default_preset_id: str = "",
    ) -> list[dict[str, Any]]:
        """把本地图片（或刚下载的云盘第一层图片）添加为当天的人物反应任务，自动分配 01, 02, 03 命名。"""
        ds = str(date_str or today_date_str()).strip()
        day_data = self.load_day_data(ds)
        img_dir = self.day_images_dir(ds)
        tasks = day_data["tasks"]
        existing_img_resolved = {
            str(Path(t["image_path"]).resolve()).lower()
            for t in tasks
            if t.get("image_path") and os.path.isfile(t["image_path"])
        }

        preset_obj = self.get_preset(default_preset_id or day_data.get("default_preset_id", ""))
        added: list[dict[str, Any]] = []
        for raw_p in image_paths or []:
            src = Path(raw_p)
            if not src.is_file() or src.suffix.lower() not in PERSON_IMAGE_EXTS:
                continue
            if copy_into_day:
                if src.resolve().parent == img_dir.resolve():
                    dest = src.resolve()
                else:
                    dest = img_dir / src.name
                    if dest.exists():
                        dest = img_dir / f"{src.stem}_{uuid.uuid4().hex[:4]}{src.suffix.lower()}"
                    shutil.copy2(src, dest)
            else:
                dest = src.resolve()

            if str(dest.resolve()).lower() in existing_img_resolved:
                continue
            existing_img_resolved.add(str(dest.resolve()).lower())

            seq_name = self._next_default_seq_name(tasks)
            model = day_data.get("default_model", "omni_1_2_flash")
            dur = clamp_duration_for_model(model, int(day_data.get("default_duration", 8) or 8))
            item = {
                "task_id": f"pt_{uuid.uuid4().hex[:8]}",
                "name": seq_name,
                "custom_named": False,
                "image_path": str(dest.resolve()),
                "image_filename": dest.name,
                "preset_id": preset_obj["id"] if preset_obj else "",
                "prompt": preset_obj["prompt"] if preset_obj else "",
                "model": model,
                "resolution": day_data.get("default_resolution", "720p"),
                "duration": dur,
                "aspect_ratio": day_data.get("default_aspect", "9:16"),
                "seamless_loop_end_frame": False,
                "gen_status": "pending",
                "review_state": "",  # "" | "approved" | "rework"
                "video_path": "",
                "notes": "",
                "created_at": time.time(),
            }
            self._refresh_task_video_status(item, ds)
            tasks.append(item)
            added.append(item)

        self.save_day_data(day_data, ds)
        return added

    def update_tasks_bulk(
        self,
        updates: list[dict[str, Any]],
        *,
        date_str: str | None = None,
    ) -> dict[str, Any]:
        """批量更新当日人物任务（命名、预设、提示词、模型、分辨率、时长、画幅、闭环、审核状态）。"""
        ds = str(date_str or today_date_str()).strip()
        day_data = self.load_day_data(ds)
        tasks = day_data["tasks"]
        by_id = {str(t.get("task_id")): t for t in tasks}
        by_name = {str(t.get("name")): t for t in tasks}
        updated_cnt = 0
        errors: list[str] = []

        for upd in updates or []:
            if not isinstance(upd, dict):
                continue
            tid = str(upd.get("task_id") or "").strip()
            t = by_id.get(tid) or by_name.get(str(upd.get("name") or "").strip())
            if t is None and upd.get("index") is not None:
                try:
                    idx = int(upd["index"])
                    if 0 <= idx < len(tasks):
                        t = tasks[idx]
                except (TypeError, ValueError):
                    pass
            if t is None:
                errors.append(f"未找到人物任务: {tid or upd.get('name')}")
                continue

            if "new_name" in upd or ("name" in upd and tid):
                raw_nm = str(upd.get("new_name") if "new_name" in upd else upd.get("name") or "").strip()
                if raw_nm:
                    safe_nm = sanitize_task_name(raw_nm, t["name"])
                    # Ensure unique name within the same day
                    other_names = {
                        str(x.get("name") or "").strip().lower()
                        for x in tasks
                        if x.get("task_id") != t.get("task_id")
                    }
                    if safe_nm.lower() in other_names:
                        k = 2
                        while f"{safe_nm}_{k}".lower() in other_names:
                            k += 1
                        safe_nm = f"{safe_nm}_{k}"
                    t["name"] = safe_nm
                    t["custom_named"] = True

            if "preset_id" in upd:
                pid = str(upd.get("preset_id") or "").strip()
                t["preset_id"] = pid
                if pid and not str(upd.get("prompt") or "").strip():
                    pobj = self.get_preset(pid)
                    if pobj:
                        t["prompt"] = pobj["prompt"]
            if "prompt" in upd and upd["prompt"] is not None:
                t["prompt"] = str(upd["prompt"]).strip()
            if "model" in upd and str(upd["model"] or "").strip():
                t["model"] = ConfigManager.normalize_video_model(upd["model"], default="omni_1_2_flash")
            if "resolution" in upd and str(upd["resolution"] or "").strip():
                t["resolution"] = ConfigManager.normalize_video_resolution(
                    upd["resolution"], allow_empty=False, allow_head_rule=False, default="720p"
                )
            if "duration" in upd and upd["duration"] is not None:
                t["duration"] = clamp_duration_for_model(t.get("model", "omni_1_2_flash"), int(upd["duration"]))
            else:
                t["duration"] = clamp_duration_for_model(t.get("model", "omni_1_2_flash"), int(t.get("duration") or 8))
            if "aspect_ratio" in upd and str(upd["aspect_ratio"] or "").strip() in ("9:16", "16:9"):
                t["aspect_ratio"] = str(upd["aspect_ratio"]).strip()
            if "seamless_loop_end_frame" in upd:
                t["seamless_loop_end_frame"] = bool(upd["seamless_loop_end_frame"])
            if "review_state" in upd and str(upd["review_state"] or "") in ("", "approved", "rework"):
                t["review_state"] = str(upd["review_state"] or "")
            if "notes" in upd:
                t["notes"] = str(upd["notes"] or "")
            self._refresh_task_video_status(t, ds)
            updated_cnt += 1

        self.save_day_data(day_data, ds)
        return {"updated_count": updated_cnt, "errors": errors, "date": ds}

    def apply_uniform_settings(
        self,
        *,
        date_str: str | None = None,
        model: str | None = None,
        resolution: str | None = None,
        duration: int | None = None,
        aspect_ratio: str | None = None,
        preset_id: str | None = None,
        seamless_loop_end_frame: bool | None = None,
    ) -> int:
        """一键将当日全部人物任务统一设置为同一模型/分辨率/时长/画幅/预设。"""
        ds = str(date_str or today_date_str()).strip()
        day_data = self.load_day_data(ds)
        if model:
            day_data["default_model"] = ConfigManager.normalize_video_model(model, default="omni_1_2_flash")
        if resolution:
            day_data["default_resolution"] = ConfigManager.normalize_video_resolution(
                resolution, allow_empty=False, allow_head_rule=False, default="720p"
            )
        if duration is not None:
            day_data["default_duration"] = clamp_duration_for_model(day_data["default_model"], int(duration))
        if aspect_ratio in ("9:16", "16:9"):
            day_data["default_aspect"] = aspect_ratio
        preset_obj = self.get_preset(preset_id) if preset_id else None
        if preset_id is not None:
            day_data["default_preset_id"] = preset_obj["id"] if preset_obj else ""

        cnt = 0
        for t in day_data["tasks"]:
            if model:
                t["model"] = day_data["default_model"]
                t["duration"] = clamp_duration_for_model(t["model"], int(t.get("duration") or 8))
            if resolution:
                t["resolution"] = day_data["default_resolution"]
            if duration is not None:
                t["duration"] = clamp_duration_for_model(t.get("model", "omni_1_2_flash"), int(duration))
            if aspect_ratio in ("9:16", "16:9"):
                t["aspect_ratio"] = aspect_ratio
            if preset_obj is not None:
                t["preset_id"] = preset_obj["id"]
                t["prompt"] = preset_obj["prompt"]
            if seamless_loop_end_frame is not None:
                t["seamless_loop_end_frame"] = bool(seamless_loop_end_frame)
            cnt += 1
        self.save_day_data(day_data, ds)
        return cnt

    def delete_tasks(self, task_ids: list[str], *, date_str: str | None = None) -> int:
        ds = str(date_str or today_date_str()).strip()
        day_data = self.load_day_data(ds)
        kill = set(task_ids or [])
        before = len(day_data["tasks"])
        day_data["tasks"] = [t for t in day_data["tasks"] if t.get("task_id") not in kill]
        self.save_day_data(day_data, ds)
        return before - len(day_data["tasks"])

    def copy_tasks_from_date(
        self,
        source_date: str,
        *,
        task_ids: list[str] | None = None,
        target_date: str | None = None,
    ) -> dict[str, Any]:
        """将历史日期的优质人物任务（含图片与已生成 .mp4）一键复制到今日文件夹，立即可用于今日合拍。"""
        src_ds = str(source_date or "").strip()
        dst_ds = str(target_date or today_date_str()).strip()
        if not src_ds or src_ds == dst_ds:
            return {"copied": 0, "message": "来源日期与目标日期相同"}

        src_data = self.load_day_data(src_ds)
        dst_data = self.load_day_data(dst_ds)
        wanted = set(task_ids) if task_ids else None
        dst_img_dir = self.day_images_dir(dst_ds)
        dst_vid_dir = self.day_videos_dir(dst_ds)
        dst_vid_dir.mkdir(parents=True, exist_ok=True)

        copied = 0
        for st in src_data["tasks"]:
            if wanted is not None and st.get("task_id") not in wanted:
                continue
            nt = copy.deepcopy(st)
            nt["task_id"] = f"pt_{uuid.uuid4().hex[:8]}"
            # Ensure unique name in destination day
            used_names = {str(x.get("name") or "").strip().lower() for x in dst_data["tasks"]}
            orig_nm = str(nt.get("name") or "").strip()
            if not orig_nm or orig_nm.lower() in used_names:
                nt["name"] = self._next_default_seq_name(dst_data["tasks"])
            # Copy source image
            src_img = Path(str(st.get("image_path") or ""))
            if src_img.is_file():
                d_img = dst_img_dir / src_img.name
                if d_img.exists():
                    d_img = dst_img_dir / f"{src_img.stem}_{uuid.uuid4().hex[:4]}{src_img.suffix}"
                shutil.copy2(src_img, d_img)
                nt["image_path"] = str(d_img.resolve())
                nt["image_filename"] = d_img.name
            # Copy existing generated video into today's 合拍/<dst_ds>/<name>.mp4
            src_vid = Path(str(st.get("video_path") or ""))
            if src_vid.is_file():
                d_vid = dst_vid_dir / f"{nt['name']}.mp4"
                shutil.copy2(src_vid, d_vid)
                nt["video_path"] = str(d_vid.resolve())
                nt["gen_status"] = "done"
            else:
                nt["video_path"] = ""
                nt["gen_status"] = "pending"
            dst_data["tasks"].append(nt)
            copied += 1

        self.save_day_data(dst_data, dst_ds)
        return {"copied": copied, "source_date": src_ds, "target_date": dst_ds}

    def list_ready_person_videos(self, date_str: str | None = None, *, include_unreviewed: bool = True) -> list[dict[str, Any]]:
        """
        获取指定日期（默认今天）所有已生成就绪、可用于合拍的人物反应视频池。
        同时自动发现用户手动放进 `浏览器下载目录/合拍/<YYYY-MM-DD>/` 的独立 `.mp4` 文件！
        """
        ds = str(date_str or today_date_str()).strip()
        day_data = self.load_day_data(ds)
        pool: list[dict[str, Any]] = []
        seen_paths: set[str] = set()

        for t in day_data["tasks"]:
            if t.get("review_state") == "rework":
                continue
            if not include_unreviewed and t.get("review_state") != "approved":
                continue
            vp = str(t.get("video_path") or "").strip()
            if not vp or not os.path.isfile(vp):
                continue
            norm = os.path.normcase(os.path.abspath(vp))
            seen_paths.add(norm)
            pool.append({
                "person_id": t["task_id"],
                "name": t["name"],
                "video_path": str(Path(vp).resolve()),
                "image_path": t.get("image_path", ""),
                "duration": float(t.get("video_duration") or 0.0),
                "width": int(t.get("video_width") or 0),
                "height": int(t.get("video_height") or 0),
                "review_state": t.get("review_state") or "",
                "prompt": t.get("prompt") or "",
            })

        # Also scan standalone videos placed directly into 合拍/<YYYY-MM-DD>/ (e.g. moved manually from yesterday)
        for vdir in (self.day_videos_dir(ds), self.day_fallback_videos_dir(ds)):
            if not vdir.is_dir():
                continue
            for vf in sorted(vdir.iterdir(), key=lambda p: p.name.lower()):
                if not vf.is_file() or vf.suffix.lower() not in PERSON_VIDEO_EXTS:
                    continue
                if vf.stat().st_size < 4096:
                    continue
                norm = os.path.normcase(str(vf.resolve()))
                if norm in seen_paths:
                    continue
                seen_paths.add(norm)
                info = probe_info(str(vf))
                pool.append({
                    "person_id": f"file_{vf.stem}",
                    "name": vf.stem,
                    "video_path": str(vf.resolve()),
                    "image_path": "",
                    "duration": round(float(info.get("duration") or 0.0), 2),
                    "width": int(info.get("width") or 0),
                    "height": int(info.get("height") or 0),
                    "review_state": "approved",
                    "prompt": "",
                })
        return pool
