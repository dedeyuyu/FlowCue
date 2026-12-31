# -*- coding: utf-8 -*-
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from models.config_manager import ConfigManager

BATCH_VIDEO_EXTS = {".mp4", ".mov", ".webm", ".avi"}


class BatchProjectModel:
    def __init__(self, workspace_dir):
        self.workspace_dir = Path(workspace_dir)
        self.batch_dir = self.workspace_dir / "batch_projects"
        self.batch_dir.mkdir(parents=True, exist_ok=True)
        self.projects = []
        self.load_all()

    def load_all(self):
        self.projects = []
        for file in self.batch_dir.glob("*.json"):
            try:
                with open(file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        self.projects.append(data)
            except Exception as e:
                print(f"Error loading {file}: {e}")
        # Sort by created time
        self.projects.sort(key=lambda x: x.get("created_at", 0))

    @staticmethod
    def normalize_duration(value, default: int = 8) -> int:
        try:
            d = int(round(float(value)))
            return max(3, min(15, d))
        except (TypeError, ValueError):
            return max(3, min(15, int(default or 8)))

    @classmethod
    def normalize_item(cls, raw: dict, default_duration: int = 8) -> dict:
        if not isinstance(raw, dict):
            raw = {"path": str(raw or "")}
        path_val = str(raw.get("path") or raw.get("image_path") or raw.get("local_image_path") or "").strip()
        prompt_val = str(raw.get("prompt") or "")
        tpl_val = str(raw.get("template_id") or "").strip()
        dur_val = cls.normalize_duration(raw.get("duration", default_duration), default=default_duration)
        raw_model = str(raw.get("model") or "").strip()
        model_val = ConfigManager.normalize_video_model(raw_model, default="") if raw_model else ""
        raw_res = str(raw.get("resolution") or "").strip()
        res_val = ConfigManager.normalize_video_resolution(raw_res, allow_empty=True, allow_head_rule=False, default="") if raw_res else ""
        dl_val = str(raw.get("download_path") or raw.get("target_video_path") or "").strip()
        item = {
            "path": path_val,
            "prompt": prompt_val,
            "template_id": tpl_val,
            "duration": dur_val,
        }
        if model_val:
            item["model"] = model_val
        if res_val:
            item["resolution"] = res_val
        if dl_val:
            item["download_path"] = dl_val
        if raw.get("template_name"):
            item["template_name"] = str(raw.get("template_name")).strip()
        return item

    def next_default_task_name(self) -> str:
        def to_chinese_num(n):
            units = ["", "一", "二", "三", "四", "五", "六", "七", "八", "九"]
            if n < 10:
                return units[n]
            if n == 10:
                return "十"
            if n < 20:
                return "十" + units[n % 10]
            if n < 100:
                tens = units[n // 10] + "十"
                return tens if n % 10 == 0 else tens + units[n % 10]
            return str(n)

        max_idx = 0
        for p in self.projects:
            name = str(p.get("name", "") or "")
            if name.startswith("批量生成"):
                num_str = name.replace("批量生成", "", 1)
                if num_str.isdigit():
                    max_idx = max(max_idx, int(num_str))
                else:
                    for i in range(1, 100):
                        if num_str == to_chinese_num(i):
                            max_idx = max(max_idx, i)
                            break
        return f"批量生成{to_chinese_num(max_idx + 1)}"

    def get_project(self, project_id_or_name: str):
        key = str(project_id_or_name or "").strip()
        if not key:
            return None
        for p in self.projects:
            if str(p.get("id") or "").strip() == key:
                return p
        for p in self.projects:
            if str(p.get("name") or "").strip() == key:
                return p
        key_low = key.lower()
        for p in self.projects:
            if str(p.get("name") or "").strip().lower() == key_low:
                return p
        return None

    @staticmethod
    def resolve_item_model(project: dict, item: dict, default_model: str = ConfigManager.DEFAULT_VIDEO_MODEL) -> str:
        raw_item = str((item or {}).get("model") or "").strip()
        if raw_item:
            return ConfigManager.normalize_video_model(raw_item, default=default_model)
        raw_proj = str((project or {}).get("model") or "").strip()
        if raw_proj:
            return ConfigManager.normalize_video_model(raw_proj, default=default_model)
        return ConfigManager.normalize_video_model(default_model, default=ConfigManager.DEFAULT_VIDEO_MODEL)

    @staticmethod
    def resolve_item_resolution(project: dict, item: dict, index: int = 0, config_manager=None) -> str:
        proj_proxy = {
            "selected_resolution": (project or {}).get("resolution", ""),
            "head_720p_count": (project or {}).get("head_720p_count", ConfigManager.DEFAULT_HEAD_720P_COUNT),
        }
        return ConfigManager.resolve_segment_resolution(
            item if isinstance(item, dict) else {},
            seg_index=index,
            project_model=proj_proxy,
            config_manager=config_manager,
        )

    def resolve_item_download_path(
        self,
        project: dict,
        item: dict,
        *,
        batch_generate_dir: str = "",
        fallback_base_path: str = "",
        index: int = 0,
    ) -> Path:
        raw_img = str((item or {}).get("path") or "").strip()
        stem = Path(raw_img).stem if raw_img else f"task_{index + 1}"
        if not stem:
            stem = f"task_{index + 1}"
        file_name = f"{stem}.mp4"
        project_name = str((project or {}).get("name") or "批量任务").strip() or "批量任务"

        # 1) Per-item custom download_path (file .mp4 or directory)
        raw_item_dl = str((item or {}).get("download_path") or "").strip()
        if raw_item_dl:
            p = Path(raw_item_dl)
            if p.suffix.lower() == ".mp4":
                return p
            return p / file_name

        # 2) Per-project output_dir override
        raw_proj_out = str((project or {}).get("output_dir") or "").strip()
        if raw_proj_out:
            return Path(raw_proj_out) / file_name

        # 3) Dedicated Unified Settings「🚀 批量生成目录」
        raw_batch_dir = str(batch_generate_dir or "").strip()
        if raw_batch_dir:
            return Path(raw_batch_dir) / project_name / file_name

        # 4) Fallback to Project Manager base_path / Flow / <project_name>
        raw_fb = str(fallback_base_path or "").strip()
        if raw_fb:
            return Path(raw_fb) / "Flow" / project_name / file_name

        return self.workspace_dir / project_name / file_name

    def create_project(
        self,
        name,
        images,
        *,
        model: str = "",
        duration: int = 8,
        aspect_ratio: str = "9:16",
        resolution: str = "",
        head_720p_count: int = 3,
        points_cost: int = 50,
        images_per_block: int = 4,
        template_id: str = "",
        output_dir: str = "",
    ):
        pid = "batch-" + uuid.uuid4().hex[:8]
        norm_dur = self.normalize_duration(duration, default=8)
        norm_model = ConfigManager.normalize_video_model(model, default=ConfigManager.DEFAULT_VIDEO_MODEL)
        norm_res = ConfigManager.normalize_video_resolution(resolution, allow_empty=True, allow_head_rule=True, default="")
        norm_head_n = ConfigManager._clamp_int(head_720p_count, 0, 100, ConfigManager.DEFAULT_HEAD_720P_COUNT)
        valid_aspects = {a[0] for a in ConfigManager.SUPPORTED_ASPECT_RATIOS}
        norm_aspect = aspect_ratio if aspect_ratio in valid_aspects else ConfigManager.DEFAULT_BATCH_ASPECT_RATIO
        try:
            norm_pts = max(1, min(1000, int(points_cost)))
        except (TypeError, ValueError):
            norm_pts = 50
        norm_images = [self.normalize_item(it, default_duration=norm_dur) for it in (images or [])]
        project = {
            "id": pid,
            "name": str(name or "").strip() or self.next_default_task_name(),
            "created_at": time.time(),
            "images": norm_images,
            "template_id": str(template_id or "").strip(),
            "points_cost": norm_pts,
            "images_per_block": max(1, int(images_per_block or 4)),
            "duration": norm_dur,
            "aspect_ratio": norm_aspect,
            "model": norm_model,
            "resolution": norm_res,
            "head_720p_count": norm_head_n,
            "output_dir": str(output_dir or "").strip(),
        }
        self.projects.append(project)
        self.save_project(project)
        return project

    def save_project(self, project):
        file_path = self.batch_dir / f"{project['id']}.json"
        try:
            with open(file_path, "w", encoding="utf-8") as f:
                json.dump(project, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"Error saving {file_path}: {e}")

    def delete_project(self, project_id):
        file_path = self.batch_dir / f"{project_id}.json"
        if file_path.exists():
            file_path.unlink()
        self.projects = [p for p in self.projects if p["id"] != project_id]

    # ── Batch Generate 视频归位引擎（浏览器下载目录/Flow/<任务名>/ -> 批量生成目录/<任务名>/） ──
    @staticmethod
    def sanitize_flow_folder_name(name: str) -> str:
        """Mirrors extension ui.js sanitizePathName so Flow download subfolders always match."""
        s = str(name or "").strip()
        s = re.sub(r'[\\/:*?"<>|]+', "_", s).strip(" .")
        return s or "批量任务"

    @staticmethod
    def resolve_flow_source_root(browser_download_dir: str = "") -> Path:
        """Finds the `Flow` (case-insensitive) directory inside the configured browser download directory."""
        raw = str(browser_download_dir or "").strip()
        if raw:
            base = Path(raw)
        else:
            try:
                from services.video_checker import VideoChecker
                sys_dl = VideoChecker.get_system_downloads_dir()
                base = Path(sys_dl) if sys_dl else (Path.home() / "Downloads")
            except Exception:
                base = Path.home() / "Downloads"

        if base.name.lower() == "flow":
            return base
        if base.exists() and base.is_dir():
            try:
                for entry in base.iterdir():
                    if entry.is_dir() and entry.name.lower() == "flow":
                        return entry
            except OSError:
                pass
        return base / "Flow"

    def resolve_project_dest_dir(
        self,
        project: dict,
        *,
        batch_generate_dir: str = "",
        fallback_base_path: str = "",
    ) -> Path:
        project_name = str((project or {}).get("name") or "批量任务").strip() or "批量任务"
        raw_proj_out = str((project or {}).get("output_dir") or "").strip()
        if raw_proj_out:
            return Path(raw_proj_out)
        raw_batch_dir = str(batch_generate_dir or "").strip()
        if raw_batch_dir:
            return Path(raw_batch_dir) / project_name
        raw_fb = str(fallback_base_path or "").strip()
        if raw_fb:
            return Path(raw_fb) / project_name
        return self.workspace_dir / project_name

    @classmethod
    def _find_matching_flow_task_folders(cls, flow_root: Path, project_name: str) -> list[Path]:
        if not flow_root or not flow_root.exists() or not flow_root.is_dir():
            return []
        raw_name = str(project_name or "").strip()
        san_name = cls.sanitize_flow_folder_name(raw_name)
        targets = {raw_name.lower(), san_name.lower()}
        targets.discard("")
        hits: list[Path] = []
        try:
            for entry in flow_root.iterdir():
                if not entry.is_dir():
                    continue
                low = entry.name.strip().lower()
                if low in targets or cls.sanitize_flow_folder_name(entry.name).lower() == san_name.lower():
                    hits.append(entry)
        except OSError:
            pass
        return hits

    @staticmethod
    def _norm_key(p: Path) -> str:
        try:
            return os.path.normcase(str(p.resolve()))
        except OSError:
            return os.path.normcase(str(p))

    def scan_relocate_status(
        self,
        *,
        browser_download_dir: str = "",
        batch_generate_dir: str = "",
        fallback_base_path: str = "",
    ) -> dict:
        """Scans `<browser_download_dir>/Flow/<project_name>/` for all batch projects and plans
        moving videos into `<batch_generate_dir>/<project_name>/` (or per-item custom download_path).
        """
        flow_root = self.resolve_flow_source_root(browser_download_dir)
        project_reports = []
        total_items = 0
        already_total = 0
        pending_total = 0
        missing_total = 0

        for proj in self.projects:
            proj_name = str(proj.get("name") or "批量任务").strip() or "批量任务"
            images = proj.get("images") or []
            dest_dir = self.resolve_project_dest_dir(
                proj,
                batch_generate_dir=batch_generate_dir,
                fallback_base_path=fallback_base_path,
            )
            src_folders = self._find_matching_flow_task_folders(flow_root, proj_name)
            # Collect all valid video files inside matching Flow/<project_name>/ folder(s)
            src_videos: list[Path] = []
            for sf in src_folders:
                try:
                    for vf in sorted(sf.iterdir(), key=lambda x: x.name.lower()):
                        if vf.is_file() and vf.suffix.lower() in BATCH_VIDEO_EXTS:
                            try:
                                if vf.stat().st_size > 0:
                                    src_videos.append(vf)
                            except OSError:
                                pass
                except OSError:
                    pass

            used_src_keys: set[str] = set()
            pending_moves: list[dict] = []
            already_cnt = 0
            pending_cnt = 0
            missing_cnt = 0

            for idx, img in enumerate(images):
                dst_path = self.resolve_item_download_path(
                    proj,
                    img,
                    batch_generate_dir=batch_generate_dir,
                    fallback_base_path=fallback_base_path,
                    index=idx,
                )
                if dst_path.is_file() and dst_path.stat().st_size > 0:
                    already_cnt += 1
                    # If same file also exists in source folder with same target, mark source as already handled
                    continue

                stem = Path(str(img.get("path") or "")).stem or f"task_{idx + 1}"
                stem_low = stem.lower()
                matched_src = None
                # Pass 1: exact stem match (e.g. shot_01.mp4)
                for vf in src_videos:
                    vk = self._norm_key(vf)
                    if vk in used_src_keys:
                        continue
                    if vf.stem.lower() == stem_low:
                        matched_src = vf
                        break
                # Pass 2: ui.js lineIndex suffix match (e.g. shot_01-1.mp4 / shot_01_1.mp4)
                if matched_src is None:
                    for vf in src_videos:
                        vk = self._norm_key(vf)
                        if vk in used_src_keys:
                            continue
                        vstem = vf.stem.lower()
                        if vstem in (f"{stem_low}-1", f"{stem_low}_1"):
                            matched_src = vf
                            break

                if matched_src is not None:
                    if self._norm_key(matched_src) == self._norm_key(dst_path):
                        already_cnt += 1
                    else:
                        used_src_keys.add(self._norm_key(matched_src))
                        pending_moves.append({
                            "src": matched_src,
                            "dst": dst_path,
                            "name": dst_path.name,
                            "item_index": idx,
                        })
                        pending_cnt += 1
                else:
                    missing_cnt += 1

            # Pass 3: Any extra video files sitting inside Flow/<project_name>/ not yet in dest_dir
            for vf in src_videos:
                vk = self._norm_key(vf)
                if vk in used_src_keys:
                    continue
                extra_dst = dest_dir / vf.name
                if self._norm_key(vf) == self._norm_key(extra_dst):
                    continue
                if extra_dst.is_file() and extra_dst.stat().st_size > 0:
                    continue
                used_src_keys.add(vk)
                pending_moves.append({
                    "src": vf,
                    "dst": extra_dst,
                    "name": vf.name,
                    "item_index": -1,
                })
                pending_cnt += 1

            total_items += len(images)
            already_total += already_cnt
            pending_total += pending_cnt
            missing_total += missing_cnt
            project_reports.append({
                "project_id": proj.get("id", ""),
                "project_name": proj_name,
                "source_folder": str(src_folders[0]) if src_folders else str(flow_root / proj_name),
                "source_exists": bool(src_folders),
                "dest_folder": str(dest_dir),
                "total_items": len(images),
                "already_count": already_cnt,
                "pending_count": pending_cnt,
                "missing_count": missing_cnt,
                "pending_moves": pending_moves,
            })

        return {
            "browser_download_dir": str(flow_root.parent if flow_root.name.lower() == "flow" else flow_root),
            "flow_root": str(flow_root),
            "flow_root_exists": bool(flow_root.is_dir()),
            "batch_generate_dir": str(batch_generate_dir or "").strip(),
            "total_projects": len(self.projects),
            "total_items": total_items,
            "already_count": already_total,
            "pending_count": pending_total,
            "missing_count": missing_total,
            "projects_reports": project_reports,
        }

    @classmethod
    def relocate_videos(cls, report: dict) -> dict:
        """Executes planned moves from a single project report or a full scan_relocate_status() report."""
        if not isinstance(report, dict):
            return {"moved_count": 0, "skipped_count": 0, "errors": [], "moved_files": []}
        if "projects_reports" in report:
            moves = []
            for pr in (report.get("projects_reports") or []):
                moves.extend(pr.get("pending_moves") or [])
        else:
            moves = list(report.get("pending_moves") or [])

        moved = 0
        skipped = 0
        errors = []
        moved_files = []
        for mv in moves:
            src = Path(mv["src"])
            dst = Path(mv["dst"])
            if not src.is_file() or src.stat().st_size <= 0:
                skipped += 1
                continue
            if cls._norm_key(src) == cls._norm_key(dst):
                skipped += 1
                continue
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                final_dst = dst
                if final_dst.exists() and final_dst.stat().st_size > 0:
                    # Non-destructive: do not clobber an existing valid video
                    skipped += 1
                    continue
                shutil.move(str(src), str(final_dst))
                moved += 1
                moved_files.append({"src": str(src), "dst": str(final_dst)})
            except Exception as exc:
                errors.append(f"{src.name} -> {dst}: {exc}")

        return {
            "moved_count": moved,
            "skipped_count": skipped,
            "errors": errors,
            "moved_files": moved_files,
        }
