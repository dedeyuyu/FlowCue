# -*- coding: utf-8 -*-
"""
RunningHub Story Video Download, Relocation, and FFmpeg Merging Service.
"""

import ipaddress
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
if os.environ.get("FLOWCUE_HEADLESS") == "1" and "PyQt6" not in sys.modules:
    class QThread:  # type: ignore[no-redef]
        def __init__(self, parent=None):
            pass
    def pyqtSignal(*_args, **_kwargs):  # type: ignore[no-redef]
        return None
else:
    from PyQt6.QtCore import QThread, pyqtSignal

from models.story_project_model import (
    MIN_VALID_VIDEO_BYTES,
    RUNNINGHUB_INTL_ORIGIN,
    build_clean_video_stem,
    sanitize_filename_part,
)
from services.ffmpeg_helper import FFmpegHelper, _SUBPROCESS_FLAGS


def _parse_content_range_total(header_val: str) -> int:
    m = re.search(r"/(\d+)\s*$", str(header_val or "").strip())
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return 0
    return 0


MAX_STORY_VIDEO_BYTES = 500 * 1024 * 1024  # 500 MB safety ceiling


def _is_blocked_metadata_host(hostname: str, *, allow_loopback: bool = False) -> bool:
    """Blocks cloud metadata, link-local, private LAN (RFC1918), loopback (unless explicitly allowed for tests),
    reserved, and unspecified addresses (SSRF guard)."""
    host = (hostname or "").strip().lower().strip("[]")
    if not host:
        return True
    if host in ("0.0.0.0", "::", "metadata.google.internal", "169.254.169.254"):
        return True
    if not allow_loopback and host in ("localhost", "127.0.0.1", "::1"):
        return True

    def _bad_ip(ip_obj) -> bool:
        if ip_obj.is_link_local or ip_obj.is_unspecified or ip_obj.is_multicast or ip_obj.is_reserved:
            return True
        if ip_obj.is_loopback:
            return not allow_loopback
        if ip_obj.is_private:
            return True
        return False

    try:
        ip = ipaddress.ip_address(host)
        return _bad_ip(ip)
    except ValueError:
        pass
    try:
        for _fam, _type, _proto, _canon, sockaddr in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(sockaddr[0])
            if _bad_ip(ip):
                return True
    except OSError:
        pass
    return False


def _resolve_download_headers(raw_url: str) -> dict[str, str]:
    """根据视频 CDN 域名返回匹配的 Referer/Origin 请求头（兼容 RunningHub、PixVerse 与 Dola）。"""
    host = (urlparse(str(raw_url or "")).hostname or "").strip().lower()
    headers = {
        "Connection": "close",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
    }
    if host == "pixverse.ai" or host.endswith(".pixverse.ai") or host.endswith(".pixverse.video"):
        headers["Referer"] = "https://app.pixverse.ai/"
    elif any(
        host == d or host.endswith(f".{d}")
        for d in ("dola.com", "ibyteimg.com", "byteimg.com", "tiktokcdn.com", "ciciai.com", "volces.com")
    ):
        headers["Referer"] = "https://www.dola.com/"
    else:
        headers["Referer"] = f"{RUNNINGHUB_INTL_ORIGIN}/"
        headers["Origin"] = RUNNINGHUB_INTL_ORIGIN
    return headers


def download_story_video(
    url: str,
    target_path: Path,
    timeout: int = 45,
    max_retries: int = 4,
    progress_cb=None,
    allow_loopback: bool = False,
) -> tuple[bool, str]:
    """
    Streams a generated RunningHub / PixVerse / Dola video URL to a temporary `.part` file with
    HTTP Range resume + multi-attempt retry, verifies completeness & >= 10 KB,
    and atomically moves it into `target_path`.
    """
    raw_url = str(url or "").strip()
    if not raw_url:
        return False, "视频下载链接为空"
    parsed = urlparse(raw_url)
    if parsed.scheme.lower() not in ("https", "http") or not parsed.netloc:
        return False, f"非法视频链接: {raw_url[:80]}"
    if _is_blocked_metadata_host(parsed.hostname or "", allow_loopback=allow_loopback):
        return False, f"安全拦截：拒绝访问受限地址 ({parsed.hostname})"

    target_path = Path(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_part = target_path.with_name(f".{target_path.stem}_{uuid.uuid4().hex[:8]}.mp4.part")

    base_headers = _resolve_download_headers(raw_url)

    attempts = max(1, int(max_retries))
    backoffs = [2, 4, 8]
    last_err = "下载失败"
    expected_total = 0

    try:
        for attempt in range(1, attempts + 1):
            existing_bytes = tmp_part.stat().st_size if tmp_part.is_file() else 0
            req_headers = dict(base_headers)
            if existing_bytes > 0:
                req_headers["Range"] = f"bytes={existing_bytes}-"

            sess = requests.Session()
            try:
                # 逐跳校验重定向目标，防止通过 302 跳转探测云元数据或内网地址
                current_url = raw_url
                resp = None
                for _ in range(6):
                    p_hop = urlparse(current_url)
                    if p_hop.scheme.lower() not in ("https", "http") or not p_hop.netloc:
                        return False, f"安全拦截：重定向目标链接非法 ({current_url[:80]})"
                    if _is_blocked_metadata_host(p_hop.hostname or "", allow_loopback=allow_loopback):
                        return False, f"安全拦截：重定向目标地址受限 ({p_hop.hostname})"
                    r_hop = sess.get(
                        current_url,
                        stream=True,
                        timeout=(20, max(10, int(timeout))),
                        headers=req_headers,
                        allow_redirects=False,
                    )
                    if r_hop.status_code in (301, 302, 303, 307, 308):
                        loc = (r_hop.headers.get("Location") or "").strip()
                        r_hop.close()
                        if not loc:
                            return False, "视频下载重定向缺少 Location 响应头"
                        current_url = urljoin(current_url, loc)
                        continue
                    resp = r_hop
                    break
                if resp is None:
                    return False, "视频下载重定向次数过多"
                with resp:
                    if resp.status_code == 416 and existing_bytes >= MIN_VALID_VIDEO_BYTES:
                        os.replace(str(tmp_part), str(target_path))
                        return True, str(target_path.resolve())

                    if resp.status_code >= 400:
                        last_err = f"HTTP {resp.status_code}"
                        if resp.status_code in (401, 403, 404, 410):
                            return False, last_err
                        if attempt < attempts:
                            time.sleep(backoffs[min(attempt - 1, len(backoffs) - 1)])
                        continue

                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if any(ctype.startswith(p) for p in ("text/", "application/xml", "application/json", "application/xhtml")):
                        return False, f"非视频响应类型 ({ctype})"

                    if resp.status_code == 206 and existing_bytes > 0:
                        mode = "ab"
                        written = existing_bytes
                        cr_total = _parse_content_range_total(resp.headers.get("Content-Range", ""))
                        if cr_total > 0:
                            expected_total = cr_total
                        else:
                            try:
                                cl = int(resp.headers.get("Content-Length") or 0)
                                if cl > 0:
                                    expected_total = existing_bytes + cl
                            except ValueError:
                                pass
                    else:
                        mode = "wb"
                        written = 0
                        try:
                            cl = int(resp.headers.get("Content-Length") or 0)
                            if cl > 0:
                                expected_total = cl
                        except ValueError:
                            expected_total = 0

                    with open(tmp_part, mode) as f:
                        for chunk in resp.iter_content(chunk_size=16384):
                            if chunk:
                                written += len(chunk)
                                if written > MAX_STORY_VIDEO_BYTES:
                                    return False, "视频体积超过 500MB 安全限制"
                                f.write(chunk)
                                if progress_cb:
                                    try:
                                        progress_cb(written, expected_total, attempt)
                                    except Exception:
                                        pass

                if expected_total > 0 and written < expected_total:
                    last_err = f"下载未完成 ({written}/{expected_total} bytes)"
                    if attempt < attempts:
                        time.sleep(backoffs[min(attempt - 1, len(backoffs) - 1)])
                    continue

                if written < MIN_VALID_VIDEO_BYTES or not tmp_part.is_file():
                    last_err = f"下载文件过小 ({written} bytes)，可能未完整生成"
                    if attempt < attempts:
                        time.sleep(backoffs[min(attempt - 1, len(backoffs) - 1)])
                    continue

                os.replace(str(tmp_part), str(target_path))
                return True, str(target_path.resolve())
            except Exception as e:
                last_err = f"下载异常: {e}"
                if attempt < attempts:
                    time.sleep(backoffs[min(attempt - 1, len(backoffs) - 1)])
            finally:
                try:
                    sess.close()
                except Exception:
                    pass
        return False, last_err
    finally:
        if tmp_part.exists():
            try:
                tmp_part.unlink()
            except OSError:
                pass


class StoryVideoDownloadThread(QThread):
    progress_signal = pyqtSignal(str, int, int, int)  # (task_id, written, total, attempt)
    finished_signal = pyqtSignal(str, bool, str)  # (task_id, ok, msg_or_path)

    def __init__(self, task_id: str, url: str, target_path: Path, parent=None):
        super().__init__(parent)
        self.task_id = str(task_id)
        self.url = str(url)
        self.target_path = Path(target_path)

    def run(self):
        last_emit_ts = 0.0

        def on_prog(written: int, total: int, attempt: int):
            nonlocal last_emit_ts
            now = time.monotonic()
            if (now - last_emit_ts) >= 0.4 or (total > 0 and written >= total):
                last_emit_ts = now
                self.progress_signal.emit(self.task_id, int(written), int(total), int(attempt))

        try:
            try:
                ok, msg = download_story_video(self.url, self.target_path, progress_cb=on_prog)
            except TypeError:
                ok, msg = download_story_video(self.url, self.target_path)
        except Exception as exc:
            ok, msg = False, f"下载线程异常: {exc}"
        self.finished_signal.emit(self.task_id, ok, msg)


def _match_downloaded_mp4(candidate_dir: Path, safe_seg: str) -> Path | None:
    if not candidate_dir or not candidate_dir.is_dir():
        return None
    exact = candidate_dir / f"{safe_seg}.mp4"
    if exact.is_file() and exact.stat().st_size >= MIN_VALID_VIDEO_BYTES:
        return exact
    # Also allow Chrome conflictAction uniquify pattern: "<seg_name> (1).mp4"
    dup_re = re.compile(rf"^{re.escape(safe_seg)}(?:\s*\(\d+\))?\.mp4$", re.IGNORECASE)
    matches = []
    try:
        for f in candidate_dir.iterdir():
            if f.is_file() and f.suffix.lower() == ".mp4" and dup_re.match(f.name):
                if f.stat().st_size >= MIN_VALID_VIDEO_BYTES:
                    matches.append(f)
    except OSError:
        return None
    if matches:
        matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return matches[0]
    return None


def _norm_folder_key(name: str) -> str:
    return re.sub(r"[\s_\-]+", "_", str(name or "").strip().lower()).strip("_")


def _collect_project_adopt_dirs(project: dict, search_dirs: list[Path], *, allow_flat_root: bool = True) -> list[Path]:
    proj_dir = Path(project["dir"])
    raw_name = str(project.get("name") or proj_dir.name).strip()
    safe_proj = sanitize_filename_part(raw_name, "StoryProject")
    folder_names: list[str] = []
    for n in (raw_name, proj_dir.name, safe_proj):
        s = str(n or "").strip()
        if s and s not in folder_names:
            folder_names.append(s)
    wanted_keys = {_norm_folder_key(n) for n in folder_names if _norm_folder_key(n)}

    candidate_dirs: list[Path] = []
    seen: set[str] = set()

    def _add_dir(p: Path):
        if not p or not p.is_dir():
            return
        try:
            key = str(p.resolve()).lower()
        except OSError:
            key = str(p).lower()
        if key not in seen:
            seen.add(key)
            candidate_dirs.append(p)

    for raw_d in (search_dirs or []):
        d = Path(raw_d)
        if not d.is_dir():
            continue
        # 1) 精确项目名 / 清洗项目名子目录（含直接任务目录 & FlowCue_Story / RunningHub-MiniMax-H3 / Flow 嵌套目录）
        for base_parent in (
            d,
            d / "FlowCue_Story",
            d / "RunningHub-MiniMax-H3",
            d / "Flow",
        ):
            if not base_parent.is_dir():
                continue
            for pfn in folder_names:
                _add_dir(base_parent / pfn)
                _add_dir(base_parent / pfn / "videos")
            # 2) 宽松大小写/空白/标点归一化匹配一级子目录，兼容系统清洗名略有差异
            try:
                for child in base_parent.iterdir():
                    if not child.is_dir():
                        continue
                    ckey = _norm_folder_key(child.name)
                    csafe = _norm_folder_key(sanitize_filename_part(child.name, ""))
                    if ckey in wanted_keys or (csafe and csafe in wanted_keys):
                        _add_dir(child)
                        _add_dir(child / "videos")
            except OSError:
                pass
        if allow_flat_root:
            _add_dir(d)
    _add_dir(proj_dir)
    return candidate_dirs


def adopt_downloaded_videos_for_project(
    project: dict,
    search_dirs: list[Path],
    *,
    allow_flat_root: bool = True,
) -> tuple[int, list[str]]:
    """
    Scans explicitly provided download folders (plus the project folder / segment folders)
    for `<task_name>/<seg>.mp4`, `<task_name>/videos/<seg>.mp4`,
    `FlowCue_Story/<task_name>/<seg>.mp4`, `RunningHub-MiniMax-H3/<task_name>/<seg>.mp4`, etc.
    and relocates them into `<project_dir>/videos/<clean_stem>.mp4`.
    Returns `(moved_count, moved_names)`.
    """
    proj_dir = Path(project["dir"])
    videos_dir = proj_dir / "videos"
    videos_dir.mkdir(parents=True, exist_ok=True)

    candidate_dirs = _collect_project_adopt_dirs(project, search_dirs, allow_flat_root=allow_flat_root)

    moved = 0
    names = []
    for seg in project.get("segments") or []:
        if seg.get("completed"):
            continue
        seg_name = seg.get("name") or ""
        seg_idx = int(seg.get("index", 1))
        clean_stem = seg.get("clean_stem") or build_clean_video_stem(seg_name, seg_idx)
        safe_seg = sanitize_filename_part(seg_name, seg_name)
        target = videos_dir / f"{clean_stem}.mp4"
        legacy_target = videos_dir / f"{seg_name}.mp4"
        if (target.is_file() and target.stat().st_size >= MIN_VALID_VIDEO_BYTES) or (
            legacy_target.is_file() and legacy_target.stat().st_size >= MIN_VALID_VIDEO_BYTES
        ):
            continue

        found = None
        seg_dir = Path(seg.get("dir") or "")
        search_order = ([seg_dir] if seg_dir.is_dir() else []) + candidate_dirs
        candidate_stems = []
        for st in (clean_stem, seg_name, safe_seg):
            if st and st not in candidate_stems:
                candidate_stems.append(st)
        for cd in search_order:
            for st in candidate_stems:
                found = _match_downloaded_mp4(cd, st)
                if found:
                    break
            if found:
                break

        if found:
            shutil.move(str(found), str(target))
            try:
                from models.story_edit_notes import mark_project_segment_reworked
                mark_project_segment_reworked(proj_dir, seg_name, str(project.get("name") or proj_dir.name))
            except Exception:
                pass
            moved += 1
            names.append(target.name)

    return moved, names


def adopt_downloaded_videos_for_projects(
    projects: list[dict],
    search_dirs: list[Path],
    *,
    allow_flat_root: bool = False,
) -> dict:
    """
    Batch-adopts downloaded videos across multiple story projects from a fixed root directory
    where each task has its own subfolder (`<root>/<task_name>/*.mp4`).
    By default `allow_flat_root=False` so multi-task adoption strictly isolates videos by task folder name.
    """
    total_moved = 0
    projects_touched: list[dict] = []
    all_names: list[str] = []
    proj_list = list(projects or [])
    effective_flat = bool(allow_flat_root) and len(proj_list) <= 1
    for proj in proj_list:
        if not isinstance(proj, dict) or not proj.get("dir"):
            continue
        moved, names = adopt_downloaded_videos_for_project(
            proj,
            search_dirs,
            allow_flat_root=effective_flat,
        )
        if moved > 0:
            total_moved += moved
            all_names.extend(names)
            projects_touched.append({
                "project_name": str(proj.get("name") or Path(proj["dir"]).name),
                "moved": moved,
                "names": names,
            })
    return {
        "total_moved": total_moved,
        "projects_touched": projects_touched,
        "all_names": all_names,
    }


def merge_story_videos(
    video_paths: list[Path],
    output_path: Path,
    progress_cb=None,
) -> tuple[bool, str]:
    """
    Merges ordered segment MP4 files into a single story video via FFmpeg.
    Tries lossless stream-copy concat first; falls back to uniform H.264/AAC re-encode on mismatch.
    """
    valid_paths = [Path(p) for p in (video_paths or []) if Path(p).is_file() and Path(p).stat().st_size >= MIN_VALID_VIDEO_BYTES]
    if not valid_paths:
        return False, "没有可合并的有效 MP4 视频片段"

    ffmpeg = FFmpegHelper.get_ffmpeg_path()
    if not ffmpeg:
        return False, "未找到 FFmpeg，无法合并视频，请在安装目录放置/修复 FFmpeg 运行时"

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = output_path.with_name(f".merge_tmp_{uuid.uuid4().hex[:8]}.mp4")

    if len(valid_paths) == 1:
        try:
            shutil.copy2(str(valid_paths[0]), str(tmp_out))
            os.replace(str(tmp_out), str(output_path))
            return True, str(output_path.resolve())
        except Exception as e:
            return False, f"复制单段视频失败: {e}"
        finally:
            if tmp_out.exists():
                try:
                    tmp_out.unlink()
                except OSError:
                    pass

    list_file = None
    try:
        fd, list_name = tempfile.mkstemp(prefix="story_concat_", suffix=".txt", dir=str(output_path.parent))
        os.close(fd)
        list_file = Path(list_name)
        lines = []
        for vp in valid_paths:
            escaped = str(vp.resolve()).replace("\\", "/").replace("'", "'\\''")
            lines.append(f"file '{escaped}'")
        list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        if progress_cb:
            progress_cb(f"正在快速拼接 {len(valid_paths)} 个片段 (stream copy)...")

        cmd_copy = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(list_file),
            "-c", "copy", "-movflags", "+faststart",
            str(tmp_out),
        ]
        res_copy = subprocess.run(
            cmd_copy,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_SUBPROCESS_FLAGS,
        )
        if res_copy.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size >= MIN_VALID_VIDEO_BYTES:
            os.replace(str(tmp_out), str(output_path))
            return True, str(output_path.resolve())

        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except OSError:
                pass

        preferred_enc = FFmpegHelper.get_preferred_h264_encoder()
        if progress_cb:
            progress_cb(f"片段编码参数不一致，正在使用 {FFmpegHelper.describe_encoder(preferred_enc)} 重编码合并...")

        enc_attempts = [(preferred_enc, preferred_enc == "libx264")]
        if preferred_enc != "libx264":
            enc_attempts.append(("libx264", True))

        res_enc = None
        for enc_name, is_cpu in enc_attempts:
            if tmp_out.exists():
                try:
                    tmp_out.unlink()
                except OSError:
                    pass
            _, enc_args = FFmpegHelper.build_h264_encode_args(
                enc_name, force_cpu=is_cpu, cpu_preset="veryfast", crf=18,
            )
            cmd_reencode = [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(list_file),
                *enc_args,
                "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
                "-movflags", "+faststart",
                str(tmp_out),
            ]
            res_enc = subprocess.run(
                cmd_reencode,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_SUBPROCESS_FLAGS,
            )
            if res_enc.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size >= MIN_VALID_VIDEO_BYTES:
                os.replace(str(tmp_out), str(output_path))
                return True, str(output_path.resolve())

        err_msg = ((res_enc.stderr if res_enc else "") or res_copy.stderr or "FFmpeg 返回未知错误").strip()
        return False, f"FFmpeg 合并失败: {err_msg[:300]}"
    except Exception as e:
        return False, f"合并异常: {e}"
    finally:
        if list_file and list_file.exists():
            try:
                list_file.unlink()
            except OSError:
                pass
        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except OSError:
                pass


class StoryVideoMergeThread(QThread):
    progress_signal = pyqtSignal(str)
    finished_signal = pyqtSignal(bool, str)

    def __init__(self, video_paths: list[Path], output_path: Path, parent=None):
        super().__init__(parent)
        self.video_paths = list(video_paths)
        self.output_path = Path(output_path)

    def run(self):
        ok, msg = merge_story_videos(
            self.video_paths,
            self.output_path,
            progress_cb=lambda m: self.progress_signal.emit(m),
        )
        self.finished_signal.emit(ok, msg)
