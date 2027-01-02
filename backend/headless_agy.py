# -*- coding: utf-8 -*-
"""
Headless (Zero-PyQt6) Antigravity CLI (`agy`) Concurrency Queue Runner for FlowCue v3.0.
Reuses `models/agy_config.py` and `services/agy_stage_prompts.py` verbatim.
Pushes live job progress & log chunks over `UIEventBus` to React (/ws/ui).
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import uuid
from typing import Any

from backend.event_bus import UIEventBus
from models.agy_config import (
    MAX_CONCURRENCY,
    MIN_CONCURRENCY,
    load_agy_config,
    resolve_agy_binary,
    resolve_skills_dir,
    resolve_stage_skill_entries,
    save_agy_config,
)
from services.agy_stage_prompts import (
    STAGE_META,
    build_stage_prompt,
    get_stage_label,
)

_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_PROMPT_CLI_CHAR_LIMIT = 10000
_MAX_AUTO_RESUME_ON_TIMEOUT = 2
_RESUME_TIMEOUT_PROMPT = "上一步因超时中断，请保留已完成的磁盘文件与结果，检查进度后继续完成剩余步骤并通知 FlowCue 刷新。"


def _norm_project_key(project_name: str, project_dir: str = "", context: dict | None = None) -> str:
    ctx = context if isinstance(context, dict) else {}
    dedup = str(ctx.get("batch_dedup_key") or "").strip()
    if dedup:
        return f"dedup:{dedup.lower()}"
    if project_dir:
        return f"dir:{os.path.normcase(os.path.abspath(project_dir))}"
    return f"name:{str(project_name or '').strip().lower()}"


class HeadlessAgyRunner:
    """Thread-safe pure-Python AI job queue runner executing `agy --print --output-format stream-json`."""

    def __init__(self, data_dir: Path, event_bus: UIEventBus) -> None:
        self.data_dir = Path(data_dir)
        self.event_bus = event_bus
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._procs: dict[str, subprocess.Popen] = {}
        self._cancelled: set[str] = set()
        self._logs_dir = self.data_dir / "agy_logs"
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        self._config: dict[str, Any] = load_agy_config(self.data_dir)

    def get_config(self) -> dict[str, Any]:
        with self._lock:
            self._config = load_agy_config(self.data_dir)
            return dict(self._config)

    def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cur = load_agy_config(self.data_dir)
            cur.update(updates or {})
            saved = save_agy_config(self.data_dir, cur)
            self._config = dict(saved)
        self._publish_queue_state()
        return saved

    def max_concurrency(self) -> int:
        cfg = self.get_config()
        try:
            return max(MIN_CONCURRENCY, min(MAX_CONCURRENCY, int(cfg.get("max_concurrency") or 1)))
        except Exception:
            return 1

    def _job_snapshot(self, job: dict[str, Any]) -> dict[str, Any]:
        started = job.get("started_ts")
        finished = job.get("finished_ts")
        elapsed = 0.0
        if started:
            elapsed = max(0.0, (finished or time.time()) - started)
        return {
            "job_id": job["job_id"],
            "stage": job["stage"],
            "stage_label": job["stage_label"],
            "scope": job["scope"],
            "project_name": job["project_name"],
            "project_dir": job["project_dir"],
            "status": job["status"],
            "progress_text": job.get("progress_text") or "",
            "error": job.get("error") or "",
            "created_at": job["created_at"],
            "elapsed_sec": round(elapsed, 1),
            "log_path": str(self._logs_dir / f"{job['job_id']}.log"),
            "log_tail": list(job.get("_log_tail") or [])[-30:],
        }

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            jobs_list = [self._job_snapshot(self._jobs[jid]) for jid in reversed(self._order) if jid in self._jobs]
            running = sum(1 for j in jobs_list if j["status"] == "running")
            queued = sum(1 for j in jobs_list if j["status"] == "queued")
            cfg = dict(self._config)
        return {
            "running": running,
            "queued": queued,
            "max_concurrency": self.max_concurrency(),
            "model": str(cfg.get("model") or ""),
            "timeout_sec": int(cfg.get("stage_timeout_sec") or 0),
            "agy_binary": resolve_agy_binary(cfg.get("agy_cli_path") or "") or "",
            "jobs": jobs_list[:80],
        }

    def _publish_queue_state(self, event_type: str = "ai_queue_update", extra: dict[str, Any] | None = None) -> None:
        snap = self.get_snapshot()
        if extra:
            snap.update(extra)
        self.event_bus.publish_threadsafe(event_type, snap)

    def submit_stage(
        self,
        stage: str,
        project_name: str,
        *,
        project_dir: str = "",
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        st = str(stage or "").strip()
        meta = STAGE_META.get(st, {})
        scope = str(meta.get("scope") or "general")
        pkey = _norm_project_key(project_name, project_dir, context)
        with self._lock:
            for existing in self._jobs.values():
                if existing["status"] in ("queued", "running") and existing["stage"] == st and existing["project_key"] == pkey:
                    snap = self._job_snapshot(existing)
                    snap["already_queued"] = True
                    return snap

            jid = f"agy_{uuid.uuid4().hex[:10]}"
            job: dict[str, Any] = {
                "job_id": jid,
                "stage": st,
                "stage_label": get_stage_label(st),
                "scope": scope,
                "project_name": str(project_name or ""),
                "project_dir": str(project_dir or ""),
                "project_key": pkey,
                "context": dict(context or {}),
                "status": "queued",
                "progress_text": "排队等待执行...",
                "error": "",
                "created_at": datetime.now().strftime("%H:%M:%S"),
                "started_ts": None,
                "finished_ts": None,
                "_log_tail": deque(maxlen=120),
            }
            self._jobs[jid] = job
            self._order.append(jid)
            if len(self._order) > 150:
                old_id = self._order.pop(0)
                if old_id in self._jobs and self._jobs[old_id]["status"] not in ("queued", "running"):
                    self._jobs.pop(old_id, None)
            snap = self._job_snapshot(job)
            snap["already_queued"] = False

        self._pump_queue()
        self._publish_queue_state()
        return snap

    def cancel_job(self, job_id: str) -> bool:
        proc = None
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return False
            self._cancelled.add(job_id)
            if job["status"] == "queued":
                job["status"] = "cancelled"
                job["progress_text"] = "已取消"
                job["finished_ts"] = time.time()
            elif job["status"] == "running":
                job["progress_text"] = "正在停止..."
                proc = self._procs.get(job_id)
        if proc is not None:
            self._terminate_proc(proc)
        self._pump_queue()
        self._publish_queue_state()
        return True

    def stop_all(self) -> int:
        procs: list[subprocess.Popen] = []
        count = 0
        with self._lock:
            for jid, job in self._jobs.items():
                if job["status"] in ("queued", "running"):
                    self._cancelled.add(jid)
                    count += 1
                    if job["status"] == "queued":
                        job["status"] = "cancelled"
                        job["progress_text"] = "已全部停止"
                        job["finished_ts"] = time.time()
                    else:
                        p = self._procs.get(jid)
                        if p is not None:
                            procs.append(p)
        for p in procs:
            self._terminate_proc(p)
        self._publish_queue_state()
        return count

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen) -> None:
        try:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=5,
                    creationflags=_SUBPROCESS_FLAGS,
                )
            else:
                proc.terminate()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _pump_queue(self) -> None:
        to_start: list[dict[str, Any]] = []
        with self._lock:
            max_c = self.max_concurrency()
            running_jobs = [j for j in self._jobs.values() if j["status"] == "running"]
            busy_keys = {j["project_key"] for j in running_jobs}
            avail = max(0, max_c - len(running_jobs))
            if avail <= 0:
                return
            for jid in self._order:
                if avail <= 0:
                    break
                job = self._jobs.get(jid)
                if not job or job["status"] != "queued":
                    continue
                if job["project_key"] in busy_keys:
                    continue
                job["status"] = "running"
                job["started_ts"] = time.time()
                job["progress_text"] = "正在启动 Antigravity CLI..."
                busy_keys.add(job["project_key"])
                to_start.append(job)
                avail -= 1

        for job in to_start:
            t = threading.Thread(target=self._run_job_thread, args=(job,), daemon=True, name=f"AgyJob-{job['job_id']}")
            t.start()

    def retry_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            old = self._jobs.get(job_id)
            if not old:
                return None
            stage = old["stage"]
            project_name = old["project_name"]
            project_dir = old["project_dir"]
            context = dict(old.get("context") or {})
        return self.submit_stage(stage, project_name, project_dir=project_dir, context=context)

    def clear_finished_jobs(self) -> dict[str, int]:
        removed = 0
        deduped = 0
        with self._lock:
            keep_order: list[str] = []
            seen_queued: set[tuple[str, str]] = set()
            for jid in self._order:
                job = self._jobs.get(jid)
                if not job:
                    continue
                if job["status"] in ("done", "failed", "cancelled"):
                    self._jobs.pop(jid, None)
                    self._cancelled.discard(jid)
                    removed += 1
                    continue
                if job["status"] == "queued":
                    key = (job["stage"], job["project_key"])
                    if key in seen_queued:
                        self._jobs.pop(jid, None)
                        deduped += 1
                        continue
                    seen_queued.add(key)
                keep_order.append(jid)
            self._order = keep_order
        self._publish_queue_state()
        return {"removed": removed, "deduped": deduped}

    def get_job_log(self, job_id: str, max_bytes: int = 200_000) -> str:
        jid = str(job_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", jid):
            return ""
        try:
            logs_root = self._logs_dir.resolve()
            log_path = (logs_root / f"{jid}.log").resolve()
            if not log_path.is_relative_to(logs_root):
                return ""
        except (OSError, ValueError):
            return ""
        if not log_path.is_file():
            with self._lock:
                job = self._jobs.get(jid)
                if job:
                    return "\n".join(list(job.get("_log_tail") or []))
            return ""
        try:
            data = log_path.read_bytes()
            if len(data) > max_bytes:
                data = data[-max_bytes:]
            return data.decode("utf-8", errors="replace")
        except Exception:
            return ""

    def _run_job_thread(self, job: dict[str, Any]) -> None:
        jid = job["job_id"]
        cfg = self.get_config()
        agy_bin = resolve_agy_binary(cfg.get("agy_cli_path") or "")
        if not agy_bin:
            self._finish_job(jid, "failed", error="未找到 Antigravity CLI (`agy`)，请先安装或在 AI 配置中指定路径")
            return

        full_ctx = dict(job.get("context") or {})
        if job.get("project_name"):
            full_ctx.setdefault("project_name", job["project_name"])
        if job.get("project_dir"):
            full_ctx.setdefault("project_dir", job["project_dir"])
        full_ctx.setdefault("data_dir", str(self.data_dir))

        try:
            prompt_text = build_stage_prompt(job["stage"], full_ctx, agy_config=cfg)
        except Exception as exc:
            self._finish_job(jid, "failed", error=f"构建阶段提示词失败: {exc}")
            return

        # Long prompt -> write to temp prompt file and pass concise instruction
        prompt_file: Path | None = None
        cli_prompt = prompt_text
        if len(prompt_text) > _PROMPT_CLI_CHAR_LIMIT:
            prompt_file = self._logs_dir / f"{jid}_prompt.md"
            try:
                prompt_file.write_text(prompt_text, encoding="utf-8")
                cli_prompt = (
                    f"请立即读取完整任务指令文件 `{prompt_file}` 并严格按其中的全部要求执行完成后结束，"
                    "无需复述文件内容，直接调用工具落盘与写回结果。"
                )
            except Exception:
                prompt_file = None

        # Mount project parent / workspace / skills directories cleanly (never lock project_dir itself!)
        add_dir_args: list[str] = []
        added_dirs: set[str] = set()
        proj_dir_s = str(job.get("project_dir") or "").strip()
        proj_parent = str(Path(proj_dir_s).parent) if (proj_dir_s and os.path.isdir(proj_dir_s)) else ""
        roots_cand: list[str] = [
            str(full_ctx.get("projects_root_dir") or ""),
            proj_parent,
            str(full_ctx.get("story_root_dir") or ""),
            str(full_ctx.get("atlas_root_dir") or ""),
            str(self._logs_dir),
        ]
        try:
            sk_root = resolve_skills_dir(cfg)
            if sk_root and sk_root.is_dir():
                roots_cand.append(str(sk_root))
            for sk_e in resolve_stage_skill_entries(job["stage"], cfg) or []:
                s_dir = str((sk_e or {}).get("skill_dir") or "").strip()
                if s_dir and os.path.isdir(s_dir):
                    roots_cand.append(s_dir)
        except Exception:
            pass
        for cand_dir in roots_cand:
            d_str = str(cand_dir or "").strip()
            if d_str and os.path.isdir(d_str):
                norm_d = os.path.normcase(os.path.abspath(d_str))
                if norm_d not in added_dirs:
                    added_dirs.add(norm_d)
                    add_dir_args.extend(["--add-dir", d_str])

        timeout_sec = int(cfg.get("stage_timeout_sec") or 0)
        model = str(cfg.get("model") or "").strip()

        def _build_cmd(prompt_arg: str, *, resume_cid: str = "", force_unlimited: bool = False) -> list[str]:
            eff_to = 0 if force_unlimited else timeout_sec
            c = [
                agy_bin,
                "--output-format", "stream-json",
                "--mode", "accept-edits",
                "--print-timeout", f"{eff_to}s",
            ]
            if resume_cid:
                c.extend(["--resume", resume_cid])
            if bool(cfg.get("auto_approve_permissions", True)):
                c.append("--dangerously-skip-permissions")
            if model:
                c.extend(["--model", model])
            c.extend(add_dir_args)
            c.extend(["-p", prompt_arg])
            return c

        # CRITICAL on Windows: NEVER set cwd inside project_dir (avoids WinError 32 on folder rename!)
        cwd = (
            str(full_ctx["projects_root_dir"])
            if full_ctx.get("projects_root_dir") and os.path.isdir(str(full_ctx["projects_root_dir"]))
            else (proj_parent if (proj_parent and os.path.isdir(proj_parent)) else str(self.data_dir))
        )
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        log_path = self._logs_dir / f"{jid}.log"

        resume_cid = str(full_ctx.get("resume_conversation_id") or "").strip()
        current_prompt = _RESUME_TIMEOUT_PROMPT if resume_cid else cli_prompt
        force_unlimited = bool(resume_cid)
        last_rc = -1
        stream_err_streak = 0
        fuse_triggered = False

        try:
            with open(log_path, "w", encoding="utf-8", errors="replace") as lf:
                for attempt in range(_MAX_AUTO_RESUME_ON_TIMEOUT + 1):
                    if jid in self._cancelled:
                        break
                    cmd = _build_cmd(current_prompt, resume_cid=resume_cid, force_unlimited=force_unlimited)
                    if attempt > 0:
                        note = f"🔄 触发 print_timeout，自动断点续跑 ({attempt}/{_MAX_AUTO_RESUME_ON_TIMEOUT})..."
                        lf.write(note + "\n")
                        with self._lock:
                            job["_log_tail"].append(note)
                            job["progress_text"] = note
                        self._publish_queue_state()

                    proc = subprocess.Popen(
                        cmd,
                        cwd=cwd,
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=_SUBPROCESS_FLAGS,
                    )
                    with self._lock:
                        self._procs[jid] = proc
                    if jid in self._cancelled:
                        self._terminate_proc(proc)
                        self._finish_job(jid, "cancelled", error="用户已取消")
                        return

                    saw_timeout = False
                    last_pub = 0.0
                    assert proc.stdout is not None
                    for raw_line in proc.stdout:
                        line = raw_line.rstrip("\r\n")
                        if not line:
                            continue
                        lf.write(line + "\n")
                        lf.flush()
                        low = line.lower()
                        if "print_timeout" in low or "print-timeout" in low or "timed out waiting for print" in low:
                            saw_timeout = True
                        if any(k in low for k in ("stream idle timeout", "stream error", "connection reset by peer", "eof while reading")):
                            stream_err_streak += 1
                            if stream_err_streak >= 5:
                                fuse_triggered = True
                                self._terminate_proc(proc)
                                break
                        else:
                            stream_err_streak = 0

                        cid_hit = self._extract_conversation_id(line)
                        if cid_hit:
                            resume_cid = cid_hit

                        summary_line = self._summarize_stream_line(line)
                        if summary_line:
                            with self._lock:
                                job["_log_tail"].append(summary_line)
                                job["progress_text"] = summary_line[:160]
                            now = time.monotonic()
                            if now - last_pub >= 0.25:
                                last_pub = now
                                self._publish_queue_state()
                                self.event_bus.publish_threadsafe("ai_job_log", {"job_id": jid, "line": summary_line})
                        if jid in self._cancelled:
                            self._terminate_proc(proc)
                            break

                    last_rc = proc.wait(timeout=10)
                    if fuse_triggered or jid in self._cancelled or last_rc == 0:
                        break
                    if saw_timeout and resume_cid and attempt < _MAX_AUTO_RESUME_ON_TIMEOUT:
                        current_prompt = _RESUME_TIMEOUT_PROMPT
                        force_unlimited = True
                        continue
                    break

            if jid in self._cancelled:
                self._finish_job(jid, "cancelled", error="用户已取消")
            elif fuse_triggered:
                self._finish_job(jid, "failed", error="检测到流错误死循环熔断中止（连续 ≥5 次云端流异常）")
            elif last_rc == 0:
                self._finish_job(jid, "done")
            else:
                tail = " | ".join(list(job["_log_tail"])[-3:])
                self._finish_job(jid, "failed", error=f"agy 退出码 {last_rc}: {tail[:260]}")
        except Exception as exc:
            self._finish_job(jid, "failed", error=str(exc))
        finally:
            with self._lock:
                self._procs.pop(jid, None)
            if prompt_file and prompt_file.exists():
                try:
                    prompt_file.unlink()
                except OSError:
                    pass

    @staticmethod
    def _extract_conversation_id(line: str) -> str:
        s = line.strip()
        if not s.startswith("{"):
            return ""
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                for k in ("conversation_id", "conversationId", "session_id", "sessionId"):
                    v = obj.get(k)
                    if isinstance(v, str) and len(v) >= 8:
                        return v.strip()
        except Exception:
            pass
        return ""

    @staticmethod
    def _summarize_stream_line(line: str) -> str:
        s = line.strip()
        if not s:
            return ""
        if s.startswith("{"):
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    tool = obj.get("tool_name") or obj.get("tool") or ""
                    text = obj.get("text") or obj.get("message") or obj.get("content") or ""
                    if tool:
                        return f"🔧 调用工具: {tool}"
                    if isinstance(text, str) and text.strip():
                        return text.strip()[:160]
                    step_t = obj.get("step_type") or obj.get("type") or ""
                    if step_t:
                        return f"⚙️ {step_t}"
            except Exception:
                pass
        return s[:160]

    def _finish_job(self, jid: str, status: str, error: str = "") -> None:
        with self._lock:
            job = self._jobs.get(jid)
            if not job:
                return
            job["status"] = status
            job["error"] = str(error or "")
            job["finished_ts"] = time.time()
            job["progress_text"] = "✅ 执行完成" if status == "done" else (f"❌ {error[:120]}" if error else status)
            snap = self._job_snapshot(job)
        self._publish_queue_state("ai_job_finished", {"finished_job": snap})
        self._pump_queue()
