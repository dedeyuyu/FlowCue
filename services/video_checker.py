# -*- coding: utf-8 -*-
import os
import re
import shutil
import sys
from pathlib import Path

_CACHED_SYSTEM_DOWNLOADS = None
_CACHED_SYSTEM_DOWNLOADS_SET = False


class VideoChecker:
    """Service to check generated video completeness and relocate video files,
    strictly scoped to specific project directories and identifiers.
    """

    @staticmethod
    def get_system_downloads_dir() -> Path | None:
        """Resolves the OS Downloads directory once (cached in-process).
        Honors `FLOWCUE_SYSTEM_DOWNLOADS_DIR` env override for deterministic testing.
        """
        env_dir = str(os.environ.get("FLOWCUE_SYSTEM_DOWNLOADS_DIR") or "").strip()
        if env_dir:
            return Path(env_dir)

        global _CACHED_SYSTEM_DOWNLOADS, _CACHED_SYSTEM_DOWNLOADS_SET
        if _CACHED_SYSTEM_DOWNLOADS_SET:
            return _CACHED_SYSTEM_DOWNLOADS

        resolved: Path | None = None
        if sys.platform == "win32":
            try:
                import winreg

                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
                ) as key:
                    val, _ = winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")
                    if val:
                        expanded = os.path.expandvars(str(val).strip())
                        if expanded:
                            resolved = Path(expanded)
            except Exception:
                resolved = None

        if resolved is None:
            try:
                resolved = Path.home() / "Downloads"
            except Exception:
                resolved = None

        _CACHED_SYSTEM_DOWNLOADS = resolved
        _CACHED_SYSTEM_DOWNLOADS_SET = True
        return resolved

    @staticmethod
    def get_candidate_flow_roots(base_storage_path=None, extra_flow_roots=None) -> list[Path]:
        """Returns ordered, deduplicated existing `Flow` root directories:
        1) `{base_storage_path}/Flow` (Priority 1: same-workspace / manual browser setting)
        2) Any caller-provided `extra_flow_roots`
        3) System `Downloads/Flow` (Priority 2: zero-setup browser default download folder)
        """
        candidates: list[Path] = []
        if base_storage_path:
            candidates.append(Path(base_storage_path) / "Flow")
        for er in (extra_flow_roots or []):
            if er:
                candidates.append(Path(er))

        env_override = str(os.environ.get("FLOWCUE_SYSTEM_DOWNLOADS_DIR") or "").strip()
        sys_dl = VideoChecker.get_system_downloads_dir()
        if sys_dl:
            candidates.append(sys_dl / "Flow")
        if not env_override:
            try:
                candidates.append(Path.home() / "Downloads" / "Flow")
            except Exception:
                pass

        unique_roots: list[Path] = []
        seen: set[str] = set()
        for cand in candidates:
            try:
                if not cand.exists() or not cand.is_dir():
                    continue
                norm_key = os.path.normcase(str(cand.resolve()))
            except OSError:
                continue
            if norm_key not in seen:
                seen.add(norm_key)
                unique_roots.append(cand)
        return unique_roots

    @staticmethod
    def get_file_size_str(filepath):
        try:
            size_bytes = os.path.getsize(filepath)
            if size_bytes < 1024 * 1024:
                return f"{size_bytes / 1024:.1f} KB"
            return f"{size_bytes / (1024 * 1024):.2f} MB"
        except Exception:
            return "未知"

    @staticmethod
    def parse_repeat_variant_stem(stem: str) -> tuple[str, str] | None:
        """Parses repeat variant stems like '01-a', '11-后-b' -> ('01', 'a'), ('11-后', 'b')."""
        s = str(stem or "").strip()
        m = re.match(r"^(.+)-([a-zA-Z])$", s)
        if not m:
            return None
        base = m.group(1).strip()
        if not base or base.endswith("-"):
            return None
        return base, m.group(2).lower()

    @staticmethod
    def is_matching_video_file(filename, seq_num):
        """Strictly checks if a video filename matches a segment key or index (e.g. 11, '11', '11-前', '11-后', '01-a').
        Ensures digit, sub-segment, and repeat-variant boundaries so '01-a.mp4' NEVER falsely matches finalized '01.mp4'.
        """
        ext = Path(filename).suffix.lower()
        if ext not in ['.mp4', '.mov', '.webm', '.avi']:
            return False

        stem = Path(filename).stem.strip()
        if isinstance(seq_num, int):
            key_str = f"{seq_num:02d}"
        else:
            key_str = str(seq_num or "").strip()
        if not key_str:
            return False

        # Case 0: Repeat variant key like '01-a', '11-后-b'
        rep_key = VideoChecker.parse_repeat_variant_stem(key_str)
        if rep_key is not None:
            r_base, r_letter = rep_key
            if stem.lower() == f"{r_base}-{r_letter}".lower():
                return True
            rep_file = VideoChecker.parse_repeat_variant_stem(stem)
            if rep_file is None or rep_file[1] != r_letter:
                return False
            return VideoChecker.is_matching_video_file(f"{rep_file[0]}{ext}", r_base)

        # Plain keys MUST NOT match repeat variant files (e.g. '01-a.mp4' != finalized '01.mp4')
        if VideoChecker.parse_repeat_variant_stem(stem) is not None:
            return False

        # Case A: Sub-segment key like '11-前', '11-后', '03-前', '11-后2'
        sub_m = re.match(r'^0*(\d+)[_\-](前|后)(\d*)$', key_str)
        if sub_m:
            if stem.lower() == key_str.lower():
                return True
            num_str, dir_ch, ord_str = sub_m.group(1), sub_m.group(2), sub_m.group(3)
            pattern = re.compile(
                rf'(?:^|[_\-\s\(\[])0*{re.escape(num_str)}[_\-]{re.escape(dir_ch)}{re.escape(ord_str)}(?=[_\-\s\.\)\]]|$)',
                re.IGNORECASE,
            )
            return bool(pattern.search(stem))

        # Case B: Normal numeric segment key like 11, '11', '01'
        if key_str.isdigit():
            # Strictly exclude any sub-segment file (e.g. '11-前.mp4', '11-后.mp4', '11-后2.mp4')
            if re.search(r'[_\-](?:前|后)\d*(?=[_\-\s\.\)\]]|$)', stem):
                return False
            seq_int = int(key_str)
            # Exact match: "01", "1"
            if stem == f"{seq_int:02d}" or stem == str(seq_int):
                return True
            # Boundary regex match:
            pattern = re.compile(rf'(?:^|[_\-\s\(\[])0*{seq_int}(?=[_\-\s\.\)\]]|$)', re.IGNORECASE)
            return bool(pattern.search(stem))

        # Case C: Any other custom string key
        return stem.lower() == key_str.lower()

    @staticmethod
    def find_project_folders(search_dir, project_id, index, col1_name, prelisted_entries=None):
        """Finds subdirectories in search_dir that specifically belong to this project."""
        if prelisted_entries is None and (not search_dir or not search_dir.exists() or not search_dir.is_dir()):
            return []

        idx_prefix = f"{index:02d}_"
        pid_lower = str(project_id or "").lower()
        pid_no_flow = pid_lower[:-5] if pid_lower.endswith("-flow") else pid_lower
        col1_lower = str(col1_name or "").strip().lower()
        matched = []

        try:
            entries = (
                prelisted_entries
                if prelisted_entries is not None
                else [entry for entry in search_dir.iterdir() if entry.is_dir()]
            )
            # Pass 1: exact match on project_id or project_id without -flow suffix
            for entry in entries:
                name_lower = entry.name.lower()
                if name_lower == pid_lower or name_lower == pid_no_flow:
                    matched.append(entry)

            # Pass 2: match exact {index:02d}_{col1_name}... prefix when no exact directory name match exists
            if not matched and col1_lower:
                for entry in entries:
                    name_lower = entry.name.lower()
                    if not name_lower.startswith(idx_prefix):
                        continue
                    rest = name_lower[len(idx_prefix):]
                    if rest.endswith("-flow"):
                        rest = rest[:-5]
                    if rest == col1_lower or rest.startswith(f"{col1_lower}_"):
                        matched.append(entry)
        except Exception as e:
            print(f"Error finding project folders in {search_dir}: {e}")

        return matched

    @staticmethod
    def check_project_videos(
        project_model,
        project_path,
        base_storage_path=None,
        custom_search_dir=None,
        extra_flow_roots=None,
        prelisted_flow_roots=None,
    ):
        """Scans disk for generated video files STRICTLY scoped to:
        1. Post-relocation path (Project internal): {project_path}/downloads/videos/
        2. Pre-relocation paths (Priority order):
           a) `{base_storage_path}/Flow/{project_id}/` (or `custom_search_dir` if explicitly specified)
           b) System `Downloads/Flow/{project_id}/` (and any `extra_flow_roots`)
        """
        if not project_model or not project_model.spanish_segments:
            return {
                "project_id": getattr(project_model, "project_id", Path(project_path).name),
                "project_name": getattr(project_model, "col1_name", Path(project_path).name),
                "project_path": str(project_path),
                "total_segments": 0,
                "found_count": 0,
                "already_count": 0,
                "pending_count": 0,
                "missing_count": 0,
                "completion_rate": 0.0,
                "segments_detail": [],
                "post_relocate_dir": str(Path(project_path) / "downloads" / "videos"),
                "pre_relocate_dir": ""
            }

        segments = project_model.spanish_segments
        total_segments = len(segments)
        project_id = project_model.project_id
        index = getattr(project_model, "index", 1)
        col1_name = getattr(project_model, "col1_name", "")
        project_path_obj = Path(project_path)
        
        # 1. Post-relocation directory inside project folder
        post_relocate_dir = project_path_obj / "downloads" / "videos"
        post_relocate_dir.mkdir(parents=True, exist_ok=True)

        # 2. Pre-relocation directory (Flow download folder under base_storage_path first, then system Downloads/Flow)
        pre_relocate_search_dirs = []
        seen_pre_dirs: set[str] = set()

        def _add_pre_dir(d: Path) -> None:
            try:
                if not d.exists() or not d.is_dir():
                    return
                rk = os.path.normcase(str(d.resolve()))
            except OSError:
                return
            if rk not in seen_pre_dirs:
                seen_pre_dirs.add(rk)
                pre_relocate_search_dirs.append(d)

        if custom_search_dir:
            _add_pre_dir(Path(custom_search_dir))
            pre_relocate_display_str = str(pre_relocate_search_dirs[0]) if pre_relocate_search_dirs else str(custom_search_dir)
        else:
            # Determine base storage path if not explicitly provided
            if not base_storage_path:
                base_storage_path = project_path_obj.parent
            else:
                base_storage_path = Path(base_storage_path)

            for flow_base in VideoChecker.get_candidate_flow_roots(
                base_storage_path,
                extra_flow_roots=extra_flow_roots,
            ):
                root_key = os.path.normcase(str(flow_base))
                if prelisted_flow_roots is not None and root_key in prelisted_flow_roots:
                    entries = prelisted_flow_roots[root_key]
                    matched_subfolders = VideoChecker.find_project_folders(
                        flow_base,
                        project_id,
                        index,
                        col1_name,
                        prelisted_entries=entries,
                    )
                    for sf in matched_subfolders:
                        _add_pre_dir(sf)
                    pid_low = str(project_id or "").lower()
                    for entry in entries:
                        if entry.name.lower() == pid_low:
                            _add_pre_dir(entry)
                            break
                else:
                    matched_subfolders = VideoChecker.find_project_folders(flow_base, project_id, index, col1_name)
                    for sf in matched_subfolders:
                        _add_pre_dir(sf)
                    direct_proj_flow = flow_base / project_id
                    _add_pre_dir(direct_proj_flow)

            if pre_relocate_search_dirs:
                pre_relocate_display_str = " | ".join(str(p) for p in pre_relocate_search_dirs)
            else:
                pre_relocate_display_str = str(Path(base_storage_path or project_path_obj.parent) / "Flow" / project_id)

        # 3. Match segment files STRICTLY inside Post-relocation vs Pre-relocation
        segments_detail = []
        already_count = 0
        pending_count = 0
        missing_count = 0

        # Pre-scan post_relocate_dir and pre_relocate_search_dirs once to avoid O(N_segments * N_files) disk I/O
        post_files_by_lower = {}
        post_entries = []
        try:
            if post_relocate_dir.is_dir():
                for entry in post_relocate_dir.iterdir():
                    try:
                        if entry.is_file():
                            post_files_by_lower[entry.name.lower()] = entry
                            post_entries.append(entry)
                    except OSError:
                        pass
        except OSError:
            pass

        pre_dir_caches = []
        for p_dir in pre_relocate_search_dirs:
            try:
                if p_dir.is_dir():
                    by_lower = {}
                    entries = []
                    for entry in p_dir.iterdir():
                        try:
                            if entry.is_file():
                                by_lower[entry.name.lower()] = entry
                                entries.append(entry)
                        except OSError:
                            pass
                    pre_dir_caches.append((p_dir, by_lower, entries))
            except OSError:
                pass

        from models.project_model import ProjectModel

        def _locate_key_file(match_key: str):
            dl_name = f"{match_key}.mp4"
            dl_low = dl_name.lower()
            if dl_low in post_files_by_lower:
                return post_files_by_lower[dl_low], True
            for entry in post_entries:
                if VideoChecker.is_matching_video_file(entry.name, match_key):
                    return entry, True
            for _p_dir, by_lower, entries in pre_dir_caches:
                if dl_low in by_lower:
                    return by_lower[dl_low], False
                for entry in entries:
                    if VideoChecker.is_matching_video_file(entry.name, match_key):
                        return entry, False
            return None, False

        def _discover_variant_keys(base_key: str) -> list[str]:
            found_letters: set[str] = set()
            all_entries = list(post_entries)
            for _p_dir, _bl, entries in pre_dir_caches:
                all_entries.extend(entries)
            for entry in all_entries:
                rep_info = VideoChecker.parse_repeat_variant_stem(entry.stem)
                if rep_info is None:
                    continue
                r_base, r_letter = rep_info
                if VideoChecker.is_matching_video_file(f"{r_base}{entry.suffix}", base_key):
                    found_letters.add(r_letter)
            return [f"{base_key}-{lt}" for lt in sorted(found_letters)]

        for idx, seg in enumerate(segments):
            seq_num = idx + 1
            seg_key = ProjectModel.get_segment_key(seg, idx)
            rep_count = ProjectModel.get_segment_repeat_count(seg)
            text = seg.get("text", "")

            # If finalized plain file already exists in post_relocate_dir, treat segment as finalized single file
            final_found, final_in_target = _locate_key_file(seg_key)
            if final_found is not None and final_in_target:
                check_keys = [seg_key]
            else:
                disk_variant_keys = _discover_variant_keys(seg_key)
                if rep_count > 1 or disk_variant_keys:
                    expected_keys = [
                        f"{seg_key}-{ProjectModel.repeat_suffix_for_index(r)}"
                        for r in range(rep_count)
                    ] if rep_count > 1 else []
                    seen_k = set()
                    check_keys = []
                    for ck in expected_keys + disk_variant_keys:
                        ck_l = ck.lower()
                        if ck_l not in seen_k:
                            seen_k.add(ck_l)
                            check_keys.append(ck)
                else:
                    check_keys = [seg_key]

            for c_key in check_keys:
                download_name = f"{c_key}.mp4"
                target_path = post_relocate_dir / download_name
                found_file, is_already_in_target = _locate_key_file(c_key)

                if found_file:
                    file_size = VideoChecker.get_file_size_str(found_file)
                    if is_already_in_target:
                        already_count += 1
                        status_text = "✅ 已归位"
                    else:
                        pending_count += 1
                        status_text = "⚠️ 待归位"

                    segments_detail.append({
                        "index": seq_num,
                        "segment_key": c_key,
                        "label": c_key,
                        "text": text,
                        "download_name": download_name,
                        "found": True,
                        "already_in_target": is_already_in_target,
                        "status_text": status_text,
                        "source_path": found_file,
                        "target_path": target_path,
                        "file_size": file_size
                    })
                else:
                    missing_count += 1
                    segments_detail.append({
                        "index": seq_num,
                        "segment_key": c_key,
                        "label": c_key,
                        "text": text,
                        "download_name": download_name,
                        "found": False,
                        "already_in_target": False,
                        "status_text": "❌ 缺失",
                        "source_path": None,
                        "target_path": target_path,
                        "file_size": "-"
                    })

        found_count = already_count + pending_count
        effective_total = max(total_segments, len(segments_detail))
        completion_rate = (found_count / effective_total * 100.0) if effective_total > 0 else 0.0

        return {
            "project_id": project_id,
            "project_name": col1_name or project_id,
            "project_path": str(project_path),
            "total_segments": effective_total,
            "found_count": found_count,
            "already_count": already_count,
            "pending_count": pending_count,
            "missing_count": missing_count,
            "completion_rate": completion_rate,
            "segments_detail": segments_detail,
            "post_relocate_dir": str(post_relocate_dir),
            "pre_relocate_dir": pre_relocate_display_str
        }

    @staticmethod
    def check_all_projects(projects_list, base_storage_path):
        """Scans ALL projects in projects_list and generates a consolidated batch report."""
        from models.project_model import ProjectModel

        projects_reports = []
        total_projects = len(projects_list)
        fully_complete_count = 0
        pending_count_total = 0
        missing_count_total = 0

        # Pre-list candidate Flow roots once to avoid repeated iterdir() per project
        prelisted_flow_roots: dict[str, list[Path]] = {}
        try:
            for flow_base in VideoChecker.get_candidate_flow_roots(base_storage_path):
                root_key = os.path.normcase(str(flow_base))
                if root_key in prelisted_flow_roots:
                    continue
                if flow_base.exists() and flow_base.is_dir():
                    try:
                        prelisted_flow_roots[root_key] = [
                            entry for entry in flow_base.iterdir() if entry.is_dir()
                        ]
                    except OSError:
                        prelisted_flow_roots[root_key] = []
                else:
                    prelisted_flow_roots[root_key] = []
        except Exception:
            prelisted_flow_roots = {}

        for proj in projects_list:
            proj_path = proj.get("path")
            if not proj_path or not Path(proj_path).exists():
                continue
                
            proj_model = ProjectModel(proj_path)
            report = VideoChecker.check_project_videos(
                proj_model,
                proj_path,
                base_storage_path=base_storage_path,
                prelisted_flow_roots=prelisted_flow_roots,
            )
            projects_reports.append(report)

            if report["completion_rate"] >= 100.0 and report["pending_count"] == 0:
                fully_complete_count += 1
            
            pending_count_total += report["pending_count"]
            missing_count_total += report["missing_count"]

        return {
            "total_projects": total_projects,
            "fully_complete_count": fully_complete_count,
            "pending_count_total": pending_count_total,
            "missing_count_total": missing_count_total,
            "projects_reports": projects_reports,
            "base_storage_path": str(base_storage_path) if base_storage_path else ""
        }

    @staticmethod
    def relocate_found_videos(report):
        """Relocates (moves) all pending videos from pre-relocation directory (e.g. BaseDir/Flow/01_project-flow)
        into the project's target videos folder.
        """
        details = report.get("segments_detail", [])
        moved_count = 0
        already_count = 0
        error_msgs = []
        touched_src_dirs: set[Path] = set()

        for item in details:
            if not item.get("found") or not item.get("source_path"):
                continue

            src = Path(item["source_path"])
            dst = Path(item["target_path"])

            if src.resolve() == dst.resolve() or item.get("already_in_target"):
                already_count += 1
                continue

            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
                touched_src_dirs.add(src.parent)
                item["source_path"] = dst
                item["already_in_target"] = True
                item["status_text"] = "✅ 已归位"
                moved_count += 1
            except Exception as e:
                error_msgs.append(f"移动 {src.name} 失败: {e}")

        # Clean up empty temporary Flow/{project_id} subfolders after relocation
        for d in touched_src_dirs:
            try:
                if d.is_dir() and d.parent.name.lower() == "flow":
                    d.rmdir()
            except OSError:
                pass

        # Update summary counters in report
        if moved_count > 0:
            report["already_count"] = report.get("already_count", 0) + moved_count
            report["pending_count"] = max(0, report.get("pending_count", 0) - moved_count)

        return {
            "moved_count": moved_count,
            "already_count": already_count,
            "errors": error_msgs
        }

    @staticmethod
    def relocate_batch_videos(batch_report):
        """Relocates pending videos for ALL projects in batch_report."""
        total_moved = 0
        total_already = 0
        all_errors = []

        for proj_report in batch_report.get("projects_reports", []):
            if proj_report.get("pending_count", 0) > 0:
                res = VideoChecker.relocate_found_videos(proj_report)
                total_moved += res["moved_count"]
                total_already += res["already_count"]
                all_errors.extend(res["errors"])

        # Update batch summary
        if total_moved > 0:
            batch_report["pending_count_total"] = max(0, batch_report.get("pending_count_total", 0) - total_moved)
            # Re-evaluate fully complete count
            fc_count = 0
            for r in batch_report.get("projects_reports", []):
                if r["completion_rate"] >= 100.0 and r["pending_count"] == 0:
                    fc_count += 1
            batch_report["fully_complete_count"] = fc_count

        return {
            "moved_count": total_moved,
            "already_count": total_already,
            "errors": all_errors
        }

    @staticmethod
    def delete_segment_video_files(project_model, project_path, segment_indices, base_storage_path=None, extra_flow_roots=None):
        """Deletes video files on disk for specific segment indices and resets their metadata."""
        if not project_model or not project_path or not segment_indices:
            return {"deleted_count": 0, "errors": []}

        project_path_obj = Path(project_path)
        post_relocate_dir = project_path_obj / "downloads" / "videos"
        
        # Determine pre-relocate search directories
        pre_relocate_search_dirs = []
        seen_pre_dirs: set[str] = set()
        if not base_storage_path:
            base_storage_path = project_path_obj.parent
        else:
            base_storage_path = Path(base_storage_path)

        project_id = getattr(project_model, "project_id", project_path_obj.name)
        index = getattr(project_model, "index", 1)
        col1_name = getattr(project_model, "col1_name", "")

        for flow_base in VideoChecker.get_candidate_flow_roots(
            base_storage_path,
            extra_flow_roots=extra_flow_roots,
        ):
            matched_subfolders = VideoChecker.find_project_folders(flow_base, project_id, index, col1_name)
            for sf in matched_subfolders:
                rk = os.path.normcase(str(sf.resolve()))
                if rk not in seen_pre_dirs:
                    seen_pre_dirs.add(rk)
                    pre_relocate_search_dirs.append(sf)
            direct_proj_flow = flow_base / project_id
            if direct_proj_flow.exists() and direct_proj_flow.is_dir():
                rk = os.path.normcase(str(direct_proj_flow.resolve()))
                if rk not in seen_pre_dirs:
                    seen_pre_dirs.add(rk)
                    pre_relocate_search_dirs.append(direct_proj_flow)

        ws_flow_base = base_storage_path / "Flow"
        if not pre_relocate_search_dirs and ws_flow_base.exists() and ws_flow_base.is_dir():
            pre_relocate_search_dirs.append(ws_flow_base)

        deleted_files_count = 0
        error_msgs = []
        segments = project_model.spanish_segments if project_model else []

        from models.project_model import ProjectModel

        for idx in segment_indices:
            if idx < 0 or idx >= len(segments):
                continue
            
            seg_key = ProjectModel.get_segment_key(segments[idx], idx)
            files_to_delete = set()

            def _entry_matches_seg_or_variant(entry_obj: Path, base_k: str) -> bool:
                if VideoChecker.is_matching_video_file(entry_obj.name, base_k):
                    return True
                rep_i = VideoChecker.parse_repeat_variant_stem(entry_obj.stem)
                if rep_i is not None:
                    return VideoChecker.is_matching_video_file(f"{rep_i[0]}{entry_obj.suffix}", base_k)
                return False

            # 1. Look in post-relocate directory
            if post_relocate_dir.exists():
                try:
                    for entry in post_relocate_dir.iterdir():
                        if entry.is_file() and _entry_matches_seg_or_variant(entry, seg_key):
                            files_to_delete.add(entry)
                except Exception as e:
                    error_msgs.append(f"扫描目录 {post_relocate_dir} 失败: {e}")

            # 2. Look in pre-relocate directories
            for p_dir in pre_relocate_search_dirs:
                if p_dir.exists() and p_dir.is_dir():
                    try:
                        for entry in p_dir.iterdir():
                            if entry.is_file() and _entry_matches_seg_or_variant(entry, seg_key):
                                files_to_delete.add(entry)
                    except Exception as e:
                        error_msgs.append(f"扫描目录 {p_dir} 失败: {e}")

            # 3. Delete files
            for file_path in files_to_delete:
                try:
                    if file_path.exists():
                        file_path.unlink()
                        deleted_files_count += 1
                except Exception as e:
                    error_msgs.append(f"删除文件 {file_path.name} 失败: {e}")

            # 4. Reset segment metadata
            seg = segments[idx]
            seg["marked_for_deletion"] = False
            seg["checked"] = False
            seg["auto_checked"] = False
            seg["mismatch_flagged"] = False
            seg["extracted_text"] = ""
            seg["similarity_score"] = 0
            seg["extraction_engine"] = ""
            seg["copied"] = False
            seg["completed"] = False

        try:
            project_model.save()
        except Exception as e:
            error_msgs.append(f"保存元数据失败: {e}")

        return {
            "deleted_count": deleted_files_count,
            "errors": error_msgs
        }

